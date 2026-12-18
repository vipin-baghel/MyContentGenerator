"""ElevenLabs over HTTP. PRD 7.1, 7.3, 10.2.

    POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=…
    xi-api-key: …    Accept: audio/mpeg
    {"text", "model_id", "voice_settings", "previous_text", "next_text"}

Called with `httpx`, not the ElevenLabs SDK, so `call_with_retry` is the one
retry policy and no request is retried where nobody books it. Timeouts are
PRD 10.2's: connect 10 s, read 120 s, write 30 s. The reply is written under
a fresh temporary name and renamed, so a retry never sees half an MP3.

Errors map onto the retry policy: 401/403 `ProviderAuthError` (never retried),
429 `ProviderRateLimit` with its `Retry-After`, 5xx `ProviderServerError`, a
quota or payment refusal `ProviderQuotaExceeded` (exit 10, stopping at the
next chapter boundary, PRD 7.3), any other 4xx a permanent `ProviderError`.
An HTTP error answer bills nothing.

What a clip costs is not reported per request in dollars: a plan bills
characters. `cost_usd` is the characters billed at `usd_per_1k_chars`, the
operator's own rate, and is booked as such.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from mnp_core.infra.errors import (
    ConfigError,
    ProviderAuthError,
    ProviderError,
    ProviderQuotaExceeded,
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
)
from mnp_core.infra.files import write_bytes
from mnp_core.models.results import AudioResult, Usage

from mnp_produce.config import ProduceConfig
from mnp_produce.media.probe import Tools, probe
from mnp_produce.providers.readiness import voice_id as resolve_voice
from mnp_produce.providers.tts.base import register

API = "https://api.elevenlabs.io"
TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
_QUOTA_WORDS = ("quota_exceeded", "insufficient", "payment", "credits", "limit_reached")


@dataclass
class ElevenLabsProvider:
    api_key: str
    voice: str
    config: ProduceConfig
    tools: Tools
    name: str = "elevenlabs"
    takes_context: bool = True
    base_url: str = API
    client: httpx.Client | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.max_workers = self.config.concurrency.tts_workers
        self._client = self.client or httpx.Client(timeout=TIMEOUT)

    # -- the call -----------------------------------------------------------------

    def synthesize(
        self, text: str, out_path: Path, prev_text: str | None, next_text: str | None
    ) -> AudioResult:
        el = self.config.tts.elevenlabs
        body: dict = {
            "text": text,
            "model_id": el.model_id,
            "voice_settings": el.voice_settings.model_dump(mode="json"),
        }
        if self.config.tts.send_context:
            if prev_text:
                body["previous_text"] = prev_text
            if next_text:
                body["next_text"] = next_text
        try:
            response = self._client.post(
                f"{self.base_url}/v1/text-to-speech/{self.voice}",
                params={"output_format": el.output_format},
                headers={"xi-api-key": self.api_key, "Accept": "audio/mpeg"},
                json=body,
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeout(f"ElevenLabs did not answer in time: {exc}") from exc
        except httpx.TransportError as exc:
            raise ProviderServerError(f"ElevenLabs could not be reached: {exc}") from exc
        if response.status_code != 200:
            raise self._error(response)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # A fresh temporary name beside the target, then a rename: a retry
        # never sees half an MP3 (PRD 10.2).
        write_bytes(out_path, response.content)
        chars = int(response.headers.get("character-cost") or len(text))
        cost = chars / 1000 * el.usd_per_1k_chars
        return AudioResult(
            path=out_path,
            duration_s=probe(self.tools, out_path).duration_s,
            bytes_written=len(response.content),
            chars_billed=chars,
            cost_usd=cost,
        )

    def remaining_quota_chars(self) -> int | None:
        try:
            response = self._client.get(
                f"{self.base_url}/v1/user/subscription",
                headers={"xi-api-key": self.api_key},
            )
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            if response.status_code in (401, 403):
                raise self._error(response)
            return None
        data = response.json()
        try:
            return int(data["character_limit"]) - int(data["character_count"])
        except (KeyError, TypeError, ValueError):
            return None

    # -- errors ---------------------------------------------------------------------

    def _error(self, response: httpx.Response) -> ProviderError:
        status = response.status_code
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text[:300]
        text = str(detail)[:300]
        message = f"ElevenLabs answered {status}: {text}"
        nothing = Usage(model="elevenlabs")
        lowered = text.lower()
        if status in (401, 403) and not any(w in lowered for w in _QUOTA_WORDS):
            exc: ProviderError = ProviderAuthError(
                message + " — check ELEVENLABS_API_KEY and the voice id"
            )
        elif status == 402 or any(w in lowered for w in _QUOTA_WORDS):
            exc = ProviderQuotaExceeded(message)
        elif status == 429:
            exc = ProviderRateLimit(message, retry_after_s=_retry_after(response))
        elif status >= 500:
            exc = ProviderServerError(message)
        else:
            exc = ProviderError(message)
        exc.usage = nothing
        return exc


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers.get("retry-after", ""))
    except ValueError:
        return None


def list_voices() -> list[str]:
    """`<voice_id>  <name>` for each voice the key can use (`mnp-produce voices`)."""
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not key:
        raise ConfigError("ELEVENLABS_API_KEY is not set: add it to .env or the environment")
    try:
        response = httpx.get(f"{API}/v1/voices", headers={"xi-api-key": key}, timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        raise ProviderServerError(f"ElevenLabs could not be reached: {exc}") from exc
    if response.status_code != 200:
        raise ProviderAuthError(f"ElevenLabs answered {response.status_code} listing voices")
    return [
        f"{v.get('voice_id', '')}  {v.get('name', '')}"
        for v in response.json().get("voices", [])
    ]


@register("elevenlabs")
def _factory(*, config: ProduceConfig, tools: Tools, voice: str | None = None):
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    chosen = resolve_voice(voice)
    if not key or not chosen:
        raise ConfigError(
            "ElevenLabs needs ELEVENLABS_API_KEY and a voice "
            "(ELEVENLABS_VOICE_ID or --voice-id)"
        )
    return ElevenLabsProvider(api_key=key, voice=chosen, config=config, tools=tools)


__all__ = ["API", "ElevenLabsProvider"]
