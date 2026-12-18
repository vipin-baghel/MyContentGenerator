"""Web module settings. PRD 3.5 ("Web module"), 12.6, 12.8.

The `web` namespace belongs to this package alone (PRD 3): mnp-story rejects it
in its own config, and this module never reads story or production config.

Precedence, highest first: `mnp-web serve` flags, then `MNP_WEB_*` environment
variables. The nearest `.env` is already in the environment by the time these
load — `mnp_core.infra.env.load_env` runs at CLI startup — so pydantic-settings
is deliberately not pointed at the file itself. A second reader of `.env` would
be a second precedence chain (CLAUDE.md).
"""

from __future__ import annotations

import ipaddress
from pathlib import Path

from mnp_core.infra.errors import ConfigError
from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict


def is_loopback(host: str) -> bool:
    """True for an address only this machine can reach."""
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class WebSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MNP_WEB_", extra="forbid")

    #: 127.0.0.1 unless deliberately exposed. This process holds API keys and
    #: spawns billable jobs, so anything else requires authentication.
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)
    #: Every bundle the UI lists or writes lives under this directory, and an
    #: output path that escapes it is rejected rather than clamped.
    stories_root: Path = Path("stories")
    #: The web module's own small tree (PRD 5.5): the job index and each run's
    #: recorded argv and event stream. Nothing here duplicates story state.
    workspace: Path = Path(".mnp-web")
    #: Runs are IO-bound on a paid API; a second concurrent run mostly
    #: doubles the bill rather than the throughput.
    max_concurrent_runs: int = Field(default=1, ge=1, le=4)
    #: A run started from a browser must carry a cost ceiling (PRD 12.6).
    require_max_cost: bool = True
    #: The default ceiling is the estimate plus this fraction of it.
    max_cost_margin: float = Field(default=0.5, ge=0.0, le=5.0)
    #: Estimated spend above which a run needs an explicit confirmation.
    #: Zero confirms every paid run. There is no web equivalent of `--yes`.
    confirm_above_usd: float = Field(default=0.0, ge=0.0)
    #: HTTP Basic credentials. The password comes from the environment only
    #: (`MNP_WEB_AUTH_PASSWORD`), never from a flag that shells record.
    auth_username: str = "operator"
    auth_password: SecretStr | None = None
    #: The protected-names list every `mnp-story` this server runs is given,
    #: as `MNP_PROTECTED_NAMES` (`child_env`). Unset, mnp-story looks for one
    #: from the server's working directory, as a shell there would — so a
    #: server started anywhere else validated with no name gate (reported as
    #: not checked) and refused every new story. The path is never shown on a
    #: page, nor recorded in a run's `argv.json`: only that a list is set.
    protected_names: Path | None = None
    local_ai_dir: Path | None = None

    @property
    def auth_enabled(self) -> bool:
        """Whether a password is set. One of only spaces is not a password:
        a stray `MNP_WEB_AUTH_PASSWORD=" "` opened a non-loopback bind behind
        a credential anyone guesses (`check` refuses it by name)."""
        return bool(self.auth_password and self.auth_password.get_secret_value().strip())

    @property
    def blank_password(self) -> bool:
        """A password was given that holds nothing but whitespace."""
        value = self.auth_password.get_secret_value() if self.auth_password else ""
        return bool(value) and not value.strip()

    @property
    def child_env(self) -> dict[str, str]:
        """What every child is given besides the inherited environment."""
        env = {}
        if self.local_ai_dir:
            env["MNP_LOCAL_AI_DIR"] = str(self.local_ai_dir)
        if self.protected_names:
            env["MNP_PROTECTED_NAMES"] = str(self.protected_names)
        return env

    def check(self) -> None:
        """The startup refusals of PRD 3.5. Raised as ConfigError, exit 2."""
        if not self.stories_root.is_dir():
            raise ConfigError(
                f"web.stories_root {str(self.stories_root)!r} is not an existing "
                "directory. Create it, or pass --stories-root."
            )
        if self.blank_password:
            # On any host: honoured on loopback, it would be a password of
            # spaces; ignored there, a setting that quietly means nothing.
            raise ConfigError(
                "MNP_WEB_AUTH_PASSWORD is set to nothing but whitespace, which is not a "
                "password. Set a real one, or leave it unset, which only a loopback "
                "bind allows."
            )
        if not is_loopback(self.host) and not self.auth_enabled:
            raise ConfigError(
                f"refusing to bind {self.host!r} without authentication: this "
                "server holds API keys and starts billable runs. Set "
                "MNP_WEB_AUTH_PASSWORD, or keep the default 127.0.0.1."
            )
        if self.protected_names is not None and not self.protected_names.is_file():
            raise ConfigError(
                f"web.protected_names {str(self.protected_names)!r} is not a file. Point "
                "--protected-names (or MNP_WEB_PROTECTED_NAMES) at your protected-names "
                "list, or leave it unset."
            )


def load_settings(**overrides: object) -> WebSettings:
    """Build settings from the environment plus explicit overrides.

    Paths resolve against the current directory once, here, so nothing later
    depends on where the server happened to be started from.
    """
    given = {k: v for k, v in overrides.items() if v is not None}
    try:
        settings = WebSettings(**given)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'web'}: {e['msg']}" for e in exc.errors()
        )
        raise ConfigError(f"invalid web settings: {problems}") from exc
    return settings.model_copy(
        update={
            "stories_root": settings.stories_root.expanduser().resolve(),
            "workspace": settings.workspace.expanduser().resolve(),
            # Absolute, so a child started from any directory finds it.
            "protected_names": (
                settings.protected_names.expanduser().resolve()
                if settings.protected_names is not None
                else None
            ),
        }
    )
