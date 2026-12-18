"""Whether each LLM backend can be built right now, and what it bills.

`mcg-content providers` reports this for free, with no network call, so
mcg-web never works it out itself. The answer is reached by building each
backend exactly as a run does: `claude_cli` and `antigravity_cli` resolve
their binaries. A backend that builds is `ready`; one that does not says why
in this module's own words, never the exception's text.
"""

from __future__ import annotations

from mcg_content.providers.llm import base
from mcg_core.infra.errors import ConfigError

#: The backend every command uses unless told otherwise.
DEFAULT_PROVIDER = "claude_cli"

LABELS = {
    "codex_cli": "Codex CLI",
    "claude_cli": "Claude Code login",
    "antigravity_cli": "Antigravity login",
}
BILLS = {
    "codex_cli": "your Codex CLI account",
    "claude_cli": (
        "your Claude Code login: the plan or account the `claude` CLI is signed in with"
    ),
    "antigravity_cli": (
        "your Antigravity login: the plan or account the `agy` CLI is signed in with"
    ),
}


def _claude_cli_credentials() -> str:
    from mcg_content.providers.llm import claude_cli

    return claude_cli.credentials_note()


def _antigravity_credentials() -> str:
    from mcg_content.providers.llm import antigravity_cli

    return antigravity_cli.credentials_note()


CREDENTIALS = {
    "claude_cli": _claude_cli_credentials,
    "antigravity_cli": _antigravity_credentials,
}

_READY = {
    "codex_cli": "Codex found. Check authentication with codex login status.",
    "claude_cli": (
        "the Claude Code CLI was found; whether it is logged in is known only at the first call"
    ),
    "antigravity_cli": (
        "the Antigravity CLI (agy) was found; whether it is signed in is known only "
        "at the first call"
    ),
}

_NOT_FOUND = {
    "codex_cli": "Install Codex CLI and run codex login.",
    "claude_cli": (
        "the claude CLI was not found on PATH (or where CLAUDE_BINARY points): "
        "install Claude Code and log in"
    ),
    "antigravity_cli": (
        "agy, the Antigravity CLI, was not found on PATH (or where ANTIGRAVITY_BINARY "
        "points): install it and sign in"
    ),
}
_SHIM = (
    "the claude CLI found is a .cmd or .bat that Windows runs through cmd.exe, "
    "and its path or the temp folder's holds a character cmd.exe would act on: "
    "point CLAUDE_BINARY at the native claude.exe"
)


def _why_not(name: str, exc: ConfigError) -> str:
    text = str(exc)
    if name in _NOT_FOUND and "not found" in text:
        return _NOT_FOUND[name]
    if name == "claude_cli" and "cmd.exe would act on" in text:
        return _SHIM
    return f"mcg-content cannot build the {name!r} backend here"


def readiness(name: str) -> dict:
    """One backend: whether it is enabled, whether it builds now, and why not."""
    base.available_providers()  # registers every backend
    credentials = CREDENTIALS.get(name)
    entry = {
        "name": name,
        "label": LABELS.get(name, name),
        "bills": BILLS.get(name),
        "billing": "login",
        "credentials": credentials() if credentials else None,
        "default": name == DEFAULT_PROVIDER,
        "enabled": name not in base.DISABLED_PROVIDERS,
        "ready": False,
        "detail": "",
    }
    reason = base.DISABLED_PROVIDERS.get(name)
    if reason:
        entry["detail"] = f"disabled: {reason}"
        return entry
    factory = base._REGISTRY.get(name)
    if factory is None:
        entry["detail"] = f"no backend named {name!r} is registered"
        return entry
    try:
        factory()
    except ConfigError as exc:
        entry["detail"] = _why_not(name, exc)
        return entry
    except Exception:
        entry["detail"] = f"mcg-content cannot build the {name!r} backend here"
        return entry
    entry["ready"] = True
    entry["detail"] = _READY.get(name, "mcg-content can build it")
    return entry


def describe_providers() -> list[dict]:
    """Every registered backend, the default first."""
    names = base.available_providers()
    names.sort(key=lambda n: (n != DEFAULT_PROVIDER, n))
    return [readiness(n) for n in names]


__all__ = [
    "BILLS",
    "CREDENTIALS",
    "DEFAULT_PROVIDER",
    "LABELS",
    "describe_providers",
    "readiness",
]
