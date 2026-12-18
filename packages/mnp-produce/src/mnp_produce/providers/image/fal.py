"""fal.ai over HTTP: FLUX Kontext. PRD 4.8, 8.4, 8.5.

    POST https://queue.fal.run/{endpoint}        Authorization: Key $FAL_KEY
    {"prompt", "seed", "aspect_ratio", "guidance_scale", "num_images": 1,
     "output_format": "jpeg", "safety_tolerance", ["image_url" | "image_urls"]}

answers `request_id`, `status_url`, `response_url` and `cancel_url`; the
status is polled every `poll_s` until `COMPLETED`, and the result fetched
from `response_url` — always the URLs the queue returned, never built here
(the queue serves them under the app's owner and name, not the endpoint).

Three endpoints (`image.fal`), by how many references a draw carries:

- none — every reference sheet, and a scene with no conditioned cast —
  `text_endpoint` (Kontext text-to-image);
- one — `reference_endpoint` (Kontext), the bust sheet as `image_url`;
- two or more — `multi_reference_endpoint` (Kontext max/multi), as
  `image_urls`.

Kontext edits from its reference rather than conditioning a sampler, so a
referenced prompt begins by saying the reference is the character to keep.
It takes no negative prompt, no step count and no reference weight; size is
an aspect ratio, the one of its list nearest the size asked for, and
`check_image` crops what is off 16:9.

fal reports no cost per request: a draw is booked at `usd_per_image`, or
`usd_per_multi_image` for the max/multi endpoint — fal's list prices. A
request that never completes is cancelled after `timeout_s` worth of polls
and booked as of unknown cost.
"""

from __future__ import annotations

import base64
import contextlib
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from mnp_core.infra.errors import ConfigError, ProviderBadResponse, ProviderError
from mnp_core.models.results import ImageResult, ImageSpec, ReferenceImage, Usage

from mnp_produce.config import ProduceConfig
from mnp_produce.providers.image.base import check_references, register
from mnp_produce.providers.image.http import (
    TIMEOUT,
    data_uri,
    download,
    error_for,
    polls,
    save_image,
    transport_error,
)
from mnp_produce.providers.readiness import IMAGE_KEYS, MAX_REFERENCES

QUEUE = "https://queue.fal.run"
KEY = IMAGE_KEYS["fal"]
NAME = "fal.ai"
#: Kontext's aspect ratios, as fal names them.
ASPECT_RATIOS = ("21:9", "16:9", "4:3", "3:2", "1:1", "2:3", "3:4", "9:16", "9:21")
ONE_REFERENCE = (
    "Keep the character from the reference image exactly — the same face, hair and "
    "outfit — and draw them in this new scene: "
)
REFERENCES = (
    "Keep each character from the reference images exactly — the same faces, hair and "
    "outfits — and draw them together in this new scene: "
)


def aspect_ratio(width: int, height: int) -> str:
    """The Kontext aspect ratio nearest `width` x `height`."""
    wanted = width / height

    def distance(ratio: str) -> float:
        w, h = ratio.split(":")
        return abs(int(w) / int(h) - wanted)

    return min(ASPECT_RATIOS, key=distance)


@dataclass
class FalProvider:
    key: str
    config: ProduceConfig
    client: httpx.Client | None = field(default=None, repr=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    queue_url: str = QUEUE
    name: str = "fal"
    supports_reference_images: bool = True
    max_reference_images: int = MAX_REFERENCES["fal"]

    def __post_init__(self) -> None:
        self._client = self.client or httpx.Client(timeout=TIMEOUT)

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Key {self.key}"}

    def generate(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out_path: Path,
        references: Sequence[ReferenceImage] = (),
    ) -> ImageResult:
        del negative  # Kontext takes none
        check_references(self, references)
        block = self.config.image.fal
        body: dict = {
            "prompt": prompt,
            "seed": spec.seed,
            "aspect_ratio": aspect_ratio(spec.width, spec.height),
            "guidance_scale": block.guidance_scale,
            "num_images": 1,
            "output_format": "jpeg",
            "safety_tolerance": block.safety_tolerance,
        }
        price = block.usd_per_image
        if not references:
            endpoint = block.text_endpoint
        elif len(references) == 1:
            endpoint = block.reference_endpoint
            body["prompt"] = ONE_REFERENCE + prompt
            body["image_url"] = data_uri(references[0].path)
        else:
            endpoint = block.multi_reference_endpoint
            body["prompt"] = REFERENCES + prompt
            body["image_urls"] = [data_uri(r.path) for r in references]
            price = block.usd_per_multi_image
        usage = Usage(cost_usd=price, model=endpoint)
        result = self.result(self.submit(endpoint, body), usage)
        images = result.get("images")
        url = images[0].get("url") if isinstance(images, list) and images else None
        if not isinstance(url, str) or not url.startswith(("http", "data:")):
            raise ProviderBadResponse(f"fal.ai {endpoint} completed with no image", usage=usage)
        try:
            width, height = save_image(NAME, self.fetch(url), out_path)
        except ProviderError as exc:
            exc.usage = usage  # the image was billed whatever became of its file
            raise
        return ImageResult(
            path=out_path,
            width=width,
            height=height,
            seed=int(result.get("seed") or spec.seed),
            model=endpoint,
            refs_applied=[r.character_id for r in references],
            cost_usd=price,
        )

    # -- the queue (the motion clips' provider queues through these too) ----------------

    def submit(self, endpoint: str, body: dict) -> dict:
        try:
            response = self._client.post(
                f"{self.queue_url}/{endpoint}", headers=self._headers, json=body
            )
        except httpx.HTTPError as exc:
            raise transport_error(NAME, exc) from exc
        if response.status_code not in (200, 201, 202):
            raise error_for(NAME, response, key_name=KEY)
        request = self._json(response)
        for needed in ("status_url", "response_url"):
            if not isinstance(request.get(needed), str):
                raise ProviderBadResponse(f"fal.ai queued a request with no {needed}")
        return request

    def result(
        self,
        request: dict,
        usage: Usage,
        *,
        poll_s: float | None = None,
        timeout_s: float | None = None,
    ) -> dict:
        """The completed request's output, polled every `poll_s` for at most
        `timeout_s` worth of polls (the image block's, unless given)."""
        block = self.config.image.fal
        poll_s = poll_s or block.poll_s
        timeout_s = timeout_s or block.timeout_s
        for _ in range(polls(timeout_s, poll_s)):
            status = self._get(request["status_url"])
            if status.get("status") == "COMPLETED":
                if status.get("error"):
                    raise ProviderError(
                        f"fal.ai request {request.get('request_id')} failed: "
                        f"{str(status['error'])[:300]}",
                        usage=Usage(model=usage.model),
                    )
                return self._get(request["response_url"], usage=usage)
            self.sleep(poll_s)
        self._cancel(request)
        raise ProviderError(
            f"fal.ai request {request.get('request_id')} did not complete in "
            f"{timeout_s:.0f} s of polling; cancelled"
        )

    def _get(self, url: str, *, usage: Usage | None = None) -> dict:
        try:
            response = self._client.get(url, headers=self._headers)
        except httpx.HTTPError as exc:
            raise transport_error(NAME, exc) from exc
        if response.status_code not in (200, 202):
            exc = error_for(NAME, response, key_name=KEY)
            if usage is not None and response.status_code < 500:
                # The result of a completed request is what fal refused to
                # hand over: the model ran. A 5xx is retried and booked as is.
                exc.usage = usage
            raise exc
        return self._json(response)

    def _cancel(self, request: dict) -> None:
        url = request.get("cancel_url")
        if not isinstance(url, str):
            return
        with contextlib.suppress(httpx.HTTPError):
            self._client.put(url, headers=self._headers)

    def fetch(self, url: str) -> bytes:
        if url.startswith("data:"):
            try:
                return base64.b64decode(url.split(",", 1)[1])
            except (IndexError, ValueError) as exc:
                raise ProviderBadResponse("fal.ai returned an unreadable data URI") from exc
        # fal's media URLs are public: no key is sent off fal's API.
        return download(NAME, self._client, url)

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderBadResponse("fal.ai answered with something not JSON") from exc
        if not isinstance(body, dict):
            raise ProviderBadResponse("fal.ai answered with something not an object")
        return body


@register("fal")
def _factory(*, config: ProduceConfig, **_: object) -> FalProvider:
    key = os.environ.get(KEY, "").strip()
    if not key:
        raise ConfigError(f"fal.ai needs {KEY}: add it to .env or the environment")
    return FalProvider(key=key, config=config)


__all__ = ["ASPECT_RATIOS", "KEY", "QUEUE", "FalProvider", "aspect_ratio"]
