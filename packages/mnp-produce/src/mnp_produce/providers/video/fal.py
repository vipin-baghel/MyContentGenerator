"""AI motion clips through fal.ai's queue: a still in, a few seconds of video
out. The image provider's queue (`FalProvider.submit`, `result`, `fetch`) does
the talking, so both share one error mapping and one way of polling.

    POST https://queue.fal.run/{motion.endpoint}     Authorization: Key $FAL_KEY
    {<motion.inputs>, "prompt", "seed", <motion.image_field>: <the still>}

and the output's `video.url` is fetched. The still goes as a data URI, its
longest edge at most `STILL_EDGE`. Every image-to-video model on fal names its
inputs its own way (LTX `num_frames`, Wan `duration` and `start_image_url`,
Hailuo `duration` as a string), so `motion.inputs` is sent exactly as the
config gives it, and `motion.image_field` names where the still goes.

fal reports no cost: a clip is booked at `motion.usd_per_clip`, the model's
list price for the clip the inputs ask for.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from mnp_core.infra.errors import ConfigError, ProviderBadResponse, ProviderError
from mnp_core.infra.files import write_bytes
from mnp_core.models.results import Usage

from mnp_produce.config import ProduceConfig
from mnp_produce.providers.image.fal import KEY, FalProvider
from mnp_produce.providers.image.http import data_uri

STILL_EDGE = 1280


@dataclass(frozen=True)
class MotionResult:
    path: Path
    model: str
    cost_usd: float


@dataclass
class FalMotionProvider:
    key: str
    config: ProduceConfig
    client: httpx.Client | None = field(default=None, repr=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    name: str = "fal"

    def __post_init__(self) -> None:
        self.queue = FalProvider(
            key=self.key, config=self.config, client=self.client, sleep=self.sleep
        )

    def animate(self, still: Path, prompt: str, seed: int, out: Path) -> MotionResult:
        block = self.config.motion
        body: dict = {
            **block.inputs,
            "prompt": prompt,
            "seed": seed,
            block.image_field: data_uri(still, STILL_EDGE),
        }
        usage = Usage(cost_usd=block.usd_per_clip, model=block.endpoint)
        result = self.queue.result(
            self.queue.submit(block.endpoint, body),
            usage,
            poll_s=block.poll_s,
            timeout_s=block.timeout_s,
        )
        video = result.get("video")
        url = video.get("url") if isinstance(video, dict) else None
        if not isinstance(url, str) or not url.startswith(("http", "data:")):
            raise ProviderBadResponse(
                f"fal.ai {block.endpoint} completed with no video", usage=usage
            )
        try:
            data = self.queue.fetch(url)
        except ProviderError as exc:
            exc.usage = usage  # the clip was billed whatever became of its file
            raise
        out.parent.mkdir(parents=True, exist_ok=True)
        write_bytes(out, data)
        return MotionResult(path=out, model=block.endpoint, cost_usd=block.usd_per_clip)


def get_motion_provider(config: ProduceConfig) -> FalMotionProvider:
    key = os.environ.get(KEY, "").strip()
    if not key:
        raise ConfigError(f"motion clips through fal.ai need {KEY}: add it to .env")
    return FalMotionProvider(key=key, config=config)


__all__ = ["FalMotionProvider", "MotionResult", "get_motion_provider"]
