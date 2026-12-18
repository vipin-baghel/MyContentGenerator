"""A local ComfyUI server over its HTTP API. PRD 4.8, 8.4, 8.5. Free.

    POST /upload/image   multipart image=<sheet>, overwrite=true, type=input
    POST /prompt         {"prompt": <API-format graph>, "client_id": …}
    GET  /history/{id}   {} until done, then {id: {"status", "outputs", …}}
    GET  /view           ?filename=&subfolder=&type=output

The graph is built here (`graph`), never read from a file the operator
edits, so what a draw was made from is exactly what the image hash covers:

    CheckpointLoaderSimple -> [IPAdapterUnifiedLoader -> IPAdapterAdvanced x refs]
      -> KSampler(CLIPTextEncode +, CLIPTextEncode -, EmptyLatentImage)
      -> VAEDecode -> SaveImage

One `IPAdapterAdvanced` per reference, chained, each at its reference's
weight: the unified loader's `ipadapter_preset` (ComfyUI_IPAdapter_plus;
`PLUS FACE (portraits)` by default) picks the adapter and the CLIP vision
model. A draw with no reference has no IPAdapter node at all, so a server
without the custom nodes still draws sheets.

It renders at most `max_pixels` (sides multiples of 64, the aspect kept —
an SD1.5 checkpoint on a 4 GB GPU duplicates anatomy far past 512 px) and
resizes the result to the size asked for. One draw at a time
(`max_workers` 1): the server has one GPU and runs its queue in order, so a
wider pool would only start each draw's poll count before its turn.

A server that does not answer is a `DependencyError` (exit 3) naming
`image.comfyui.base_url`, not a provider failure: every draw would fail the
same way — unless `comfyui-install` installed one here and `base_url` is this
machine's (`autostart`): then the first draw starts it (`ManagedServer`) and
`close()`, which the run calls when its images are drawn, stops it. A graph
the server refuses (a checkpoint it does not have, nodes it lacks) is a
`ConfigError` with its own reasons, for the same cause. A draw
that fails while running (out of GPU memory, say) is a `ProviderError` for
that image alone. Nothing here costs anything.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from mnp_core.infra.errors import (
    ConfigError,
    DependencyError,
    ProviderBadResponse,
    ProviderError,
)
from mnp_core.models.results import ImageResult, ImageSpec, ReferenceImage, Usage

from mnp_produce.config import ProduceConfig
from mnp_produce.providers.image.base import check_references, register
from mnp_produce.providers.image.comfyui_setup import ManagedServer
from mnp_produce.providers.image.http import (
    TIMEOUT,
    error_for,
    polls,
    reference_jpeg,
    save_image,
)
from mnp_produce.providers.readiness import MAX_REFERENCES

NAME = "ComfyUI"
#: Every side a multiple of this, as SD latents need.
SIDE_STEP = 64
SAVE_NODE = "9"


def _joined(text: str, suffix: str) -> str:
    """`text`, then the checkpoint's own `suffix` when there is one."""
    suffix = " ".join(suffix.split())
    return f"{text}, {suffix}" if suffix and text else (text or suffix)


def render_size(width: int, height: int, max_pixels: int) -> tuple[int, int]:
    """The size a `width` x `height` draw is rendered at: the aspect kept,
    at most `max_pixels`, each side a multiple of `SIDE_STEP` (at least one
    step), and never larger than asked."""
    scale = 1.0 if width * height <= max_pixels else math.sqrt(max_pixels / (width * height))

    def side(value: int) -> int:
        return max(SIDE_STEP, int(value * scale) // SIDE_STEP * SIDE_STEP)

    return side(width), side(height)


def graph(
    *,
    checkpoint: str,
    prompt: str,
    negative: str,
    width: int,
    height: int,
    steps: int,
    cfg: float,
    seed: int,
    sampler: str,
    scheduler: str,
    preset: str,
    references: Sequence[tuple[str, float]] = (),
    weight_type: str = "linear",
    start_at: float = 0.0,
    end_at: float = 1.0,
) -> dict:
    """The API-format graph of one draw; `references` are (uploaded name,
    weight) pairs."""
    nodes: dict[str, dict] = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
    }
    model: list = ["1", 0]
    if references:
        nodes["10"] = {
            "class_type": "IPAdapterUnifiedLoader",
            "inputs": {"model": ["1", 0], "preset": preset},
        }
        model = ["10", 0]
        for n, (name, weight) in enumerate(references):
            load, apply = f"2{n}", f"3{n}"
            nodes[load] = {"class_type": "LoadImage", "inputs": {"image": name}}
            nodes[apply] = {
                "class_type": "IPAdapterAdvanced",
                "inputs": {
                    "model": model,
                    "ipadapter": ["10", 1],
                    "image": [load, 0],
                    "weight": weight,
                    "weight_type": weight_type,
                    "combine_embeds": "concat",
                    "start_at": start_at,
                    "end_at": end_at,
                    "embeds_scaling": "V only",
                },
            }
            model = [apply, 0]
    nodes.update(
        {
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
            "5": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": negative, "clip": ["1", 1]},
            },
            "6": {
                "class_type": "EmptyLatentImage",
                "inputs": {"width": width, "height": height, "batch_size": 1},
            },
            "7": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": seed,
                    "steps": steps,
                    "cfg": cfg,
                    "sampler_name": sampler,
                    "scheduler": scheduler,
                    "denoise": 1.0,
                    "model": model,
                    "positive": ["4", 0],
                    "negative": ["5", 0],
                    "latent_image": ["6", 0],
                },
            },
            "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["1", 2]}},
            SAVE_NODE: {
                "class_type": "SaveImage",
                "inputs": {"filename_prefix": "mnp", "images": ["8", 0]},
            },
        }
    )
    return nodes


@dataclass
class ComfyUIProvider:
    config: ProduceConfig
    client: httpx.Client | None = field(default=None, repr=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    name: str = "comfyui"
    supports_reference_images: bool = True
    max_reference_images: int = MAX_REFERENCES["comfyui"]
    max_workers: int = 1
    #: CLIPTextEncode reads `(text:weight)` emphasis.
    prompt_weights: bool = True

    def __post_init__(self) -> None:
        self._client = self.client or httpx.Client(timeout=TIMEOUT)
        self._client_id = uuid.uuid4().hex
        self.server = ManagedServer(self.config)
        self._answered = False

    def _answers(self) -> bool:
        try:
            response = self._client.get(self._base + "/system_stats", timeout=5.0)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    def _ensure_server(self) -> None:
        """Start the managed install when nothing answers and it may be."""
        if self._answered:
            return
        if not self._answers() and self.server.available():
            self.server.start(self._answers, self.sleep)
        self._answered = True

    def close(self) -> None:
        """Stop a server this provider started; one it found running is left."""
        self.server.stop()

    @property
    def _base(self) -> str:
        return self.config.image.comfyui.base_url.rstrip("/")

    def generate(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out_path: Path,
        references: Sequence[ReferenceImage] = (),
    ) -> ImageResult:
        check_references(self, references)
        block = self.config.image.comfyui
        self._ensure_server()
        if not block.checkpoint.strip():
            raise ConfigError(
                "ComfyUI needs image.comfyui.checkpoint: a file in its models/checkpoints"
            )
        uploaded = [(self._upload(r.path), r.weight) for r in references]
        width, height = render_size(spec.width, spec.height, block.max_pixels)
        nodes = graph(
            checkpoint=block.checkpoint,
            prompt=_joined(prompt, block.positive_suffix),
            negative=_joined(negative, block.negative_suffix),
            width=width,
            height=height,
            steps=spec.steps,
            cfg=spec.cfg_scale,
            seed=spec.seed,
            sampler=block.sampler,
            scheduler=block.scheduler,
            preset=block.ipadapter_preset,
            references=uploaded,
            weight_type=block.ipadapter_weight_type,
            start_at=block.ipadapter_start_at,
            end_at=block.ipadapter_end_at,
        )
        prompt_id = self._queue(nodes)
        entry = self._history(prompt_id)
        image = self._output(entry, prompt_id)
        data = self._request("GET", "/view", params=image).content
        size = save_image(NAME, data, out_path, (spec.width, spec.height))
        return ImageResult(
            path=out_path,
            width=size[0],
            height=size[1],
            seed=spec.seed,
            model=block.checkpoint,
            refs_applied=[r.character_id for r in references],
            cost_usd=0.0,
        )

    # -- the server --------------------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        try:
            response = self._client.request(method, self._base + path, **kwargs)  # type: ignore[arg-type]
        except httpx.ConnectError as exc:
            raise DependencyError(
                f"ComfyUI is not answering at {self._base}: start it, or set "
                "image.comfyui.base_url"
            ) from exc
        except httpx.TimeoutException as exc:
            raise ProviderError(f"ComfyUI did not answer {path} in time: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"ComfyUI could not be asked {path}: {exc}") from exc
        if response.status_code != 200:
            raise error_for(NAME, response)
        return response

    def _upload(self, path: Path) -> str:
        data = reference_jpeg(path)
        # Named by content: the same sheet uploaded twice is one file.
        name = f"mnp_{hashlib.sha256(data).hexdigest()[:16]}.jpg"
        response = self._request(
            "POST",
            "/upload/image",
            files={"image": (name, data, "image/jpeg")},
            data={"overwrite": "true", "type": "input"},
        )
        body = self._json(response)
        stored = body.get("name")
        if not isinstance(stored, str) or not stored:
            raise ProviderBadResponse("ComfyUI stored an upload under no name")
        subfolder = body.get("subfolder") or ""
        return f"{subfolder}/{stored}" if subfolder else stored

    def _queue(self, nodes: dict) -> str:
        try:
            response = self._client.post(
                self._base + "/prompt", json={"prompt": nodes, "client_id": self._client_id}
            )
        except httpx.ConnectError as exc:
            raise DependencyError(
                f"ComfyUI is not answering at {self._base}: start it, or set "
                "image.comfyui.base_url"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"ComfyUI could not be given the graph: {exc}") from exc
        if response.status_code == 400:
            raise ConfigError(f"ComfyUI refused the graph: {_refusal(response)}")
        if response.status_code != 200:
            raise error_for(NAME, response)
        prompt_id = self._json(response).get("prompt_id")
        if not isinstance(prompt_id, str) or not prompt_id:
            raise ProviderBadResponse("ComfyUI queued the graph under no prompt_id")
        return prompt_id

    def _history(self, prompt_id: str) -> dict:
        block = self.config.image.comfyui
        for _ in range(polls(block.timeout_s, block.poll_s)):
            body = self._json(self._request("GET", f"/history/{prompt_id}"))
            entry = body.get(prompt_id)
            if isinstance(entry, dict):
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    raise ProviderError(
                        f"ComfyUI failed the draw: {_execution_error(status)}",
                        usage=Usage(model="comfyui"),
                    )
                if status.get("completed") or entry.get("outputs"):
                    return entry
            self.sleep(block.poll_s)
        with contextlib.suppress(httpx.HTTPError):
            self._client.post(self._base + "/interrupt", json={"prompt_id": prompt_id})
        raise ProviderError(
            f"ComfyUI did not finish prompt {prompt_id} in {block.timeout_s:.0f} s of "
            "polling; interrupted",
            usage=Usage(model="comfyui"),
        )

    @staticmethod
    def _output(entry: dict, prompt_id: str) -> dict:
        outputs = entry.get("outputs") or {}
        images = (outputs.get(SAVE_NODE) or {}).get("images") or []
        if not images or not isinstance(images[0], dict) or not images[0].get("filename"):
            raise ProviderBadResponse(
                f"ComfyUI finished prompt {prompt_id} with no saved image",
                usage=Usage(model="comfyui"),
            )
        first = images[0]
        return {
            "filename": first["filename"],
            "subfolder": first.get("subfolder") or "",
            "type": first.get("type") or "output",
        }

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderBadResponse("ComfyUI answered with something not JSON") from exc
        if not isinstance(body, dict):
            raise ProviderBadResponse("ComfyUI answered with something not an object")
        return body


def _refusal(response: httpx.Response) -> str:
    """ComfyUI's reasons for refusing a graph: its error and each node's."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    reasons = []
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        reasons.append(str(error.get("message") or error.get("type") or error))
    elif error:
        reasons.append(str(error))
    for node, found in (
        (body.get("node_errors") or {}).items() if isinstance(body, dict) else ()
    ):
        for item in (found or {}).get("errors", []):
            detail = item.get("details") or item.get("message") or ""
            reasons.append(f"node {node} ({found.get('class_type', '?')}): {detail}")
    return "; ".join(reasons)[:600] or "no reason given"


def _execution_error(status: dict) -> str:
    for message in status.get("messages") or []:
        if (
            isinstance(message, list)
            and len(message) == 2
            and message[0] in ("execution_error", "execution_interrupted")
        ):
            data = message[1] or {}
            if message[0] == "execution_interrupted":
                return "interrupted"
            return (
                f"{data.get('node_type', 'a node')}: "
                f"{str(data.get('exception_message', '')).strip()[:400]}"
            )
    return "no reason given"


@register("comfyui")
def _factory(*, config: ProduceConfig, **_: object) -> ComfyUIProvider:
    return ComfyUIProvider(config=config)


__all__ = ["ComfyUIProvider", "graph", "render_size"]
