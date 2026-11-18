"""Exception hierarchy and exit codes. PRD section 9 (ported from MyManhuaGenerator).

Shared by both halves of the pipeline so that exit codes mean the same thing
whichever program produced them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcg_core.models.results import Usage


class McgError(Exception):
    """Root of every error the pipeline raises deliberately."""

    exit_code: int = 1


class ConfigError(McgError):
    """Bad configuration, missing secret, or a missing optional dependency."""

    exit_code = 2


class DependencyError(McgError):
    """An external binary (ffmpeg, ffprobe) is missing or not executable."""

    exit_code = 3


class DiskSpaceError(McgError):
    """Not enough free disk for the estimated run."""

    exit_code = 8


class BudgetExceededError(McgError):
    """The configured USD ceiling would be exceeded."""

    exit_code = 9


class BundleError(McgError):
    """A batch or piece.json is malformed, or newer than this reader."""

    exit_code = 12


class ProviderError(McgError):
    """Base for anything a provider raises.

    `usage` is what the failed call was billed, when the provider said. A
    failure is not free: the CLI's error envelopes carry `total_cost_usd`,
    and a success envelope with no usable payload is a whole paid call. None
    means the provider could not say — a timeout killed mid-generation — not
    that nothing was spent.
    """

    exit_code = 4

    def __init__(self, message: str = "", *, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class ProviderAuthError(ProviderError):
    """401/403. Never retried — retrying a bad credential is a retry storm."""

    exit_code = 4


class ProviderRateLimit(ProviderError):
    """429. Retryable; honours Retry-After when present."""

    def __init__(
        self,
        message: str = "",
        retry_after_s: float | None = None,
        *,
        usage: Usage | None = None,
    ) -> None:
        super().__init__(message, usage=usage)
        self.retry_after_s = retry_after_s


class ProviderServerError(ProviderError):
    """5xx. Retryable."""


class ProviderTimeout(ProviderError):
    """Connect/read timeout. Retryable."""


class ProviderQuotaExceeded(ProviderError):
    """A hard account quota (e.g. TTS characters) is exhausted. Never retried."""

    exit_code = 10


class ProviderBadResponse(ProviderError):
    """Malformed or unusable payload. Retryable once.

    Once, not `max_attempts` times: a shape that comes back wrong twice is
    usually deterministic — a CLI output-format change, a truncating
    response — and every repeat is a paid call. `call_with_retry` treats it
    like any transient failure, so the cap is enforced by the caller that
    books the spend (`mcg_content.llm.call_json`).
    """


#: Bad responses allowed per logical call before it stops: the first, and the
#: one retry PRD 10.1 promises.
BAD_RESPONSE_ATTEMPTS = 2


class ContentGenerationError(McgError):
    """Model output failed schema validation even after the repair round-trip."""

    exit_code = 5


class GateError(McgError):
    """A deterministic gate failed (PRD 6.7): verbatim, length, text fit, reel cap."""

    exit_code = 11


class AssetValidationError(McgError):
    """A generated audio file, image, or reference sheet failed validation."""

    exit_code = 6


class RenderError(McgError):
    """FFmpeg exited non-zero."""

    exit_code = 7


#: Exceptions that a retry decorator may act on. Everything else is terminal.
RETRYABLE: tuple[type[McgError], ...] = (
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
    ProviderBadResponse,
)


def exit_code_for(exc: BaseException) -> int:
    """Map an exception to a process exit code.

    0 success, 1 unexpected, 130 SIGINT; everything else comes from the class.
    """
    if isinstance(exc, KeyboardInterrupt):
        return 130
    if isinstance(exc, McgError):
        return exc.exit_code
    return 1
