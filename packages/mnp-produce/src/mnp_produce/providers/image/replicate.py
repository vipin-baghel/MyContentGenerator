"""Replicate over HTTP: SDXL, and SDXL + IP-Adapter for referenced scenes.
PRD 4.8, 8.4, 8.5.

    POST https://api.replicate.com/v1/predictions
    Authorization: Bearer $REPLICATE_API_TOKEN     Prefer: wait=60
    {"version": "owner/name:version", "input": {...}}

then `GET urls.get` every `poll_s` until `succeeded`, `failed` or
`canceled`, and the first output URL fetched with the same token.

Two models (`image.replicate`):

- `text_model` (SDXL, `stability-ai/sdxl`) draws every image with no
  reference — each reference sheet, and a scene with no conditioned cast —
  at the size asked for (`width`, `height`, `guidance_scale`, `scheduler`,
  no refiner, no watermark).
- `reference_model` (`lucataco/ip_adapter-sdxl-face`, IP-Adapter Plus Face)
  draws a referenced scene from **one** bust sheet (`image`) at the
  reference's weight (`scale`). It takes no size: it draws a 1024 square,
  which `check_image` centre-crops to 16:9 (1024x576) — the price of
  conditioning on this model. Another model put here must take the same
  inputs (`chigozienri/ip_adapter-sdxl` does).

What a prediction costs is booked from its own `metrics.predict_time` times
`usd_per_second`, the rate of the hardware both models run on — a failed
prediction too, since Replicate bills the time it ran. A prediction that
never finishes is cancelled after `timeout_s` worth of polls and booked as of
unknown cost.
"""

from __future__ import annotations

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
    data_uri,
    download,
    error_for,
    polls,
    save_image,
    transport_error,
)
from mnp_produce.providers.readiness import IMAGE_KEYS, MAX_REFERENCES

API = "https://api.replicate.com"
KEY = IMAGE_KEYS["replicate"]
NAME = "Replicate"
#: Replicate holds a create request open this long, at most, for the result.
WAIT_S = 60
TIMEOUT = httpx.Timeout(connect=10.0, read=WAIT_S + 30.0, write=60.0, pool=10.0)
TERMINAL = ("succeeded", "failed", "canceled")


def _short(model: str) -> str:
    """`owner/name` of `owner/name:version`, what a draw is recorded under."""
    return model.split(":", 1)[0]


@dataclass
class ReplicateProvider:
    token: str
    config: ProduceConfig
    client: httpx.Client | None = field(default=None, repr=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    base_url: str = API
    name: str = "replicate"
    supports_reference_images: bool = True
    max_reference_images: int = MAX_REFERENCES["replicate"]

    def __post_init__(self) -> None:
        self._client = self.client or httpx.Client(timeout=TIMEOUT)

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def generate(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out_path: Path,
        references: Sequence[ReferenceImage] = (),
    ) -> ImageResult:
        check_references(self, references)
        block = self.config.image.replicate
        if references:
            ref = references[0]
            model = block.reference_model
            inputs: dict = {
                "image": data_uri(ref.path),
                "prompt": prompt,
                "negative_prompt": negative,
                "scale": ref.weight,
                "num_outputs": 1,
                "num_inference_steps": spec.steps,
                "seed": spec.seed,
            }
        else:
            model = block.text_model
            inputs = {
                "prompt": prompt,
                "negative_prompt": negative,
                "width": spec.width,
                "height": spec.height,
                "num_outputs": 1,
                "scheduler": block.scheduler,
                "num_inference_steps": spec.steps,
                "guidance_scale": spec.cfg_scale,
                "seed": spec.seed,
                "refine": "no_refiner",
                "apply_watermark": False,
            }
        prediction = self._finish(self._create(model, inputs))
        usage = Usage(cost_usd=self._cost(prediction), model=_short(model))
        if prediction.get("status") != "succeeded":
            error = str(prediction.get("error") or "no reason given")[:300]
            raise ProviderError(
                f"Replicate prediction {prediction.get('id')} {prediction.get('status')}: "
                f"{error}",
                usage=usage,
            )
        output = prediction.get("output")
        url = output[0] if isinstance(output, list) and output else output
        if not isinstance(url, str) or not url.startswith("http"):
            raise ProviderBadResponse(
                f"Replicate prediction {prediction.get('id')} succeeded with no image URL",
                usage=usage,
            )
        try:
            width, height = save_image(
                NAME, download(NAME, self._client, url, self._headers), out_path
            )
        except ProviderError as exc:
            exc.usage = usage  # the prediction was billed whatever became of its file
            raise
        return ImageResult(
            path=out_path,
            width=width,
            height=height,
            seed=spec.seed,
            model=_short(model),
            refs_applied=[r.character_id for r in references],
            cost_usd=usage.cost_usd,
        )

    # -- the prediction ---------------------------------------------------------------

    def _create(self, model: str, inputs: dict) -> dict:
        try:
            response = self._client.post(
                f"{self.base_url}/v1/predictions",
                headers={**self._headers, "Prefer": f"wait={WAIT_S}"},
                json={"version": model, "input": inputs},
            )
        except httpx.HTTPError as exc:
            raise transport_error(NAME, exc) from exc
        if response.status_code not in (200, 201, 202):
            raise error_for(NAME, response, key_name=KEY)
        return self._json(response)

    def _finish(self, prediction: dict) -> dict:
        block = self.config.image.replicate
        url = (prediction.get("urls") or {}).get("get") or (
            f"{self.base_url}/v1/predictions/{prediction.get('id')}"
        )
        for _ in range(polls(block.timeout_s, block.poll_s)):
            if prediction.get("status") in TERMINAL:
                return prediction
            self.sleep(block.poll_s)
            try:
                response = self._client.get(url, headers=self._headers)
            except httpx.HTTPError as exc:
                raise transport_error(NAME, exc) from exc
            if response.status_code != 200:
                raise error_for(NAME, response, key_name=KEY)
            prediction = self._json(response)
        if prediction.get("status") in TERMINAL:
            return prediction
        self._cancel(prediction)
        raise ProviderError(
            f"Replicate prediction {prediction.get('id')} did not finish in "
            f"{block.timeout_s:.0f} s of polling; cancelled"
        )

    def _cancel(self, prediction: dict) -> None:
        url = (prediction.get("urls") or {}).get("cancel") or (
            f"{self.base_url}/v1/predictions/{prediction.get('id')}/cancel"
        )
        with contextlib.suppress(httpx.HTTPError):
            self._client.post(url, headers=self._headers)

    def _cost(self, prediction: dict) -> float:
        metrics = prediction.get("metrics") or {}
        try:
            seconds = float(metrics.get("predict_time") or 0.0)
        except (TypeError, ValueError):
            seconds = 0.0
        return seconds * self.config.image.replicate.usd_per_second

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderBadResponse("Replicate answered with something not JSON") from exc
        if not isinstance(body, dict):
            raise ProviderBadResponse("Replicate answered with something not a prediction")
        return body


@register("replicate")
def _factory(*, config: ProduceConfig, **_: object) -> ReplicateProvider:
    token = os.environ.get(KEY, "").strip()
    if not token:
        raise ConfigError(f"Replicate needs {KEY}: add it to .env or the environment")
    return ReplicateProvider(token=token, config=config)


__all__ = ["API", "ReplicateProvider"]
