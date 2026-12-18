"""What the HTTP image providers share. PRD 4.8, 10.2.

Each is called with `httpx`, not a vendor SDK, so `call_with_retry` (through
`Illustrator._draw`) is the one retry policy and no request is retried where
nobody books it.

- **Errors** map onto the retry policy as ElevenLabs' do: 401/403
  `ProviderAuthError`, 402 or a billing refusal `ProviderQuotaExceeded`, 429
  `ProviderRateLimit` with its `Retry-After`, 5xx `ProviderServerError`, a
  timeout `ProviderTimeout`, any other 4xx a permanent `ProviderError`. An
  HTTP error answer bills nothing.
- **References** travel as data URIs: a JPEG with its longest edge at most
  `REFERENCE_EDGE`, which keeps a sheet near Replicate's recommended 256 KB.
  Every conditioning model here looks at the reference far smaller (an
  IP-Adapter at 224 px).
- **A job that never finishes** is polled a counted number of times
  (`polls`), never against a clock — the machine sleeping inside a call must
  not read as a timeout (CLAUDE.md "Retry is a count") — then cancelled and
  raised as a permanent `ProviderError` of unknown cost: resubmitting a
  stuck job is another billed one.
- **Results** are decoded, optionally resized, and written as JPEG through
  `write_bytes`, so a retry never sees half an image.
"""

from __future__ import annotations

import base64
import io
import math
from pathlib import Path

import httpx
from mnp_core.infra.errors import (
    ProviderAuthError,
    ProviderBadResponse,
    ProviderError,
    ProviderQuotaExceeded,
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
)
from mnp_core.infra.files import write_bytes
from mnp_core.models.results import Usage
from PIL import Image

#: Connect 10 s, write 60 s (a request carries references), read 120 s.
TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=60.0, pool=10.0)
REFERENCE_EDGE = 768
JPEG_QUALITY = 92
_QUOTA_WORDS = ("insufficient", "payment", "billing", "credit", "balance", "exhausted")


def retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers.get("retry-after", ""))
    except ValueError:
        return None


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    if isinstance(body, dict):
        for key in ("detail", "error", "message", "title"):
            if body.get(key):
                return str(body[key])[:300]
    return str(body)[:300]


def error_for(provider: str, response: httpx.Response, *, key_name: str = "") -> ProviderError:
    """The `ProviderError` an HTTP error answer is, billed nothing."""
    status = response.status_code
    text = _detail(response)
    message = f"{provider} answered {status}: {text}"
    lowered = text.lower()
    if status == 402 or (status in (400, 403) and any(w in lowered for w in _QUOTA_WORDS)):
        exc: ProviderError = ProviderQuotaExceeded(message)
    elif status in (401, 403):
        hint = f" — check {key_name}" if key_name else ""
        exc = ProviderAuthError(message + hint)
    elif status == 429:
        exc = ProviderRateLimit(message, retry_after_s=retry_after(response))
    elif status >= 500:
        exc = ProviderServerError(message)
    else:
        exc = ProviderError(message)
    exc.usage = Usage(model=provider)
    return exc


def transport_error(provider: str, exc: httpx.HTTPError) -> ProviderError:
    """A request that got no answer. Its cost is unknown (the request may
    have reached the provider), so no usage is attached."""
    if isinstance(exc, httpx.TimeoutException):
        return ProviderTimeout(f"{provider} did not answer in time: {exc}")
    return ProviderServerError(f"{provider} could not be reached: {exc}")


def polls(timeout_s: float, poll_s: float) -> int:
    """How many times a job is asked about before it is given up on."""
    return max(1, math.ceil(timeout_s / poll_s))


def reference_jpeg(path: Path, edge: int = REFERENCE_EDGE) -> bytes:
    """`path` as a JPEG whose longest edge is at most `edge`."""
    with Image.open(path) as opened:
        image = opened.convert("RGB")
    image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


def data_uri(path: Path, edge: int = REFERENCE_EDGE) -> str:
    encoded = base64.b64encode(reference_jpeg(path, edge)).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def save_image(
    provider: str, data: bytes, out_path: Path, size: tuple[int, int] | None = None
) -> tuple[int, int]:
    """Decode `data`, resize it to `size` when given, and write it as JPEG.
    Bytes that are not an image are a `ProviderBadResponse` (retried once)."""
    try:
        with Image.open(io.BytesIO(data)) as opened:
            image = opened.convert("RGB")
    except OSError as exc:
        raise ProviderBadResponse(
            f"{provider} returned something that is not an image"
        ) from exc
    if size is not None and image.size != size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=JPEG_QUALITY)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_bytes(out_path, buffer.getvalue())
    return image.size


def download(
    provider: str, client: httpx.Client, url: str, headers: dict[str, str] | None = None
) -> bytes:
    try:
        response = client.get(url, headers=headers or {}, follow_redirects=True)
    except httpx.HTTPError as exc:
        raise transport_error(provider, exc) from exc
    if response.status_code != 200:
        raise error_for(provider, response)
    return response.content


__all__ = [
    "REFERENCE_EDGE",
    "TIMEOUT",
    "data_uri",
    "download",
    "error_for",
    "polls",
    "reference_jpeg",
    "save_image",
    "transport_error",
]
