"""Whether each LLM backend can be built right now, and what it bills.

`mnp-story providers` reports this, for free and with no network call, so a
supervising program (mnp-web, PRD 12.3) never works it out itself — a key
in the environment is not a backend that works: the SDK may be missing, or
the credentials may come from `ANTHROPIC_AUTH_TOKEN` or an `ant auth login`
profile instead.

The answer is reached by building each backend exactly as a run does — the
registered factory, with its defaults — which is what every `--dry-run`
already does: `claude_cli` resolves its binary, `anthropic` imports the SDK
and builds a client, which resolves the credentials and sends nothing. A
backend that builds is `ready`; one that does not says why in words of this
module's own, never the exception's text, which for a login profile that
will not load can carry the path of the file holding it.
"""

from __future__ import annotations

from mnp_core.infra.errors import ConfigError

from mnp_story.providers.llm import base

#: The backend every command uses unless told otherwise.
DEFAULT_PROVIDER = "claude_cli"

#: What each backend is called on a screen, and what a run on it bills.
LABELS = {
    "codex_cli": "Codex CLI",
    "claude_cli": "Claude Code login",
    "antigravity_cli": "Antigravity login",
    "anthropic": "Anthropic API",
}
BILLS = {
    "codex_cli": "your Codex CLI account",
    "claude_cli": (
        "your Claude Code login: the plan or account the `claude` CLI is signed in with"
    ),
    "antigravity_cli": (
        "your Antigravity login: the plan or account the `agy` CLI is signed in with"
    ),
    "anthropic": (
        "per token, to your Anthropic API credentials (ANTHROPIC_API_KEY, "
        "ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile)"
    ),
}

#: How each backend is paid: `login` — the plan or account a CLI is signed in
#: with — or `per_token`, to API credentials. `providers --json` carries it as
#: `billing`, which the web groups its backend choice by: login-billed ones up
#: front, per-token ones under "Other backend…".
BILLING = {
    "codex_cli": "login",
    "claude_cli": "login",
    "antigravity_cli": "login",
    "anthropic": "per_token",
}


def _claude_cli_credentials() -> str:
    from mnp_story.providers.llm import claude_cli

    return claude_cli.credentials_note()


def _antigravity_credentials() -> str:
    from mnp_story.providers.llm import antigravity_cli

    return antigravity_cli.credentials_note()


def _anthropic_credentials() -> str:
    return (
        "It never uses the Claude Code login: a run on it bills only the Claude "
        "API credentials the Anthropic SDK finds (ANTHROPIC_API_KEY, "
        "ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile)."
    )


#: What a backend does with the other billing path's credentials when they
#: are in `.env` or the environment — a key there reads like the account a
#: run will bill. Each a function, so the sentence is built from its
#: backend's own record of what it withholds (`claude_cli.WITHHELD`), never
#: copied. `providers --json` carries it as `credentials`, null for a backend
#: with nothing to say.
CREDENTIALS = {
    "claude_cli": _claude_cli_credentials,
    "antigravity_cli": _antigravity_credentials,
    "anthropic": _anthropic_credentials,
}

#: What a backend that built says.
_READY = {
    "codex_cli": "Codex found. Check authentication with codex login status.",
    "claude_cli": (
        "the Claude Code CLI was found; whether it is logged in is known only at the first call"
    ),
    "antigravity_cli": (
        "the Antigravity CLI (agy) was found; whether it is signed in is known only "
        "at the first call"
    ),
    "anthropic": "the Anthropic SDK is installed and Claude API credentials were found",
}

#: Why a backend did not build, by what refused it. Fixed words: the
#: exception's own text is never repeated.
_NOT_FOUND = {
    "codex_cli": "Install Codex and run codex login.",
    "claude_cli": (
        "the claude CLI was not found on PATH (or where CLAUDE_BINARY points): "
        "install Claude Code and log in"
    ),
    "antigravity_cli": (
        "agy, the Antigravity CLI, was not found on PATH (or where ANTIGRAVITY_BINARY "
        "points): install it and sign in"
    ),
}
#: A `claude.cmd` / `.bat` whose path, or the temp folder's, holds a
#: character cmd.exe acts on (`claude_cli.shim_path_problem`).
_SHIM = {
    "claude_cli": (
        "the claude CLI found is a .cmd or .bat that Windows runs through cmd.exe, "
        "and its path or the temp folder's holds a character cmd.exe would act on: "
        "point CLAUDE_BINARY at the native claude.exe"
    ),
}
_NO_SDK = "the Anthropic SDK is not installed: pip install 'mnp-story[anthropic]'"
_OLD_SDK = (
    "the installed Anthropic SDK is older than 1.0: pip install -U 'mnp-story[anthropic]'"
)
_NO_CREDENTIALS = (
    "no Claude API credentials were found: set ANTHROPIC_API_KEY (in the "
    "environment or .env), or run `ant auth login`"
)
_BAD_PROFILE = (
    "Claude API credentials were found but would not load: run `ant auth login` "
    "again, or set ANTHROPIC_API_KEY"
)


def _why_not(name: str, exc: ConfigError) -> str:
    """Why `name` did not build, in this module's words."""
    text = str(exc)
    if name == "anthropic":
        if "SDK, which is not installed" in text:
            return _NO_SDK
        if "1.0 or newer" in text:
            return _OLD_SDK
        if "found no Claude API credentials" in text:
            return _NO_CREDENTIALS
        if "could not load Claude API credentials" in text:
            return _BAD_PROFILE
    if name in _NOT_FOUND and "not found" in text:
        return _NOT_FOUND[name]
    if name in _SHIM and "cmd.exe would act on" in text:
        return _SHIM[name]
    return f"mnp-story cannot build the {name!r} backend here"


def readiness(name: str) -> dict:
    """One backend: whether it is enabled, whether it builds now, and why not."""
    # Registered on import, so every backend is known whoever asked first.
    from mnp_story.providers.llm import (  # noqa: F401
        anthropic_sdk,
        antigravity_cli,
        claude_cli,
        codex_cli,
    )

    credentials = CREDENTIALS.get(name)
    entry = {
        "name": name,
        "label": LABELS.get(name, name),
        "bills": BILLS.get(name),
        "billing": BILLING.get(name),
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
        # The factory itself, not `get_provider`: the same construction, but
        # the one name a test's no-live-calls guard replaces.
        factory()
    except ConfigError as exc:
        entry["detail"] = _why_not(name, exc)
        return entry
    except Exception:  # an SDK that raises something else while building
        entry["detail"] = f"mnp-story cannot build the {name!r} backend here"
        return entry
    entry["ready"] = True
    entry["detail"] = _READY.get(name, "mnp-story can build it")
    return entry


def describe_providers() -> list[dict]:
    """Every registered backend, the default first."""
    from mnp_story.providers.llm import (  # noqa: F401
        anthropic_sdk,
        antigravity_cli,
        claude_cli,
        codex_cli,
    )

    names = base.available_providers()
    names.sort(key=lambda n: (n != DEFAULT_PROVIDER, n))
    return [readiness(n) for n in names]


__all__ = [
    "BILLING",
    "BILLS",
    "CREDENTIALS",
    "DEFAULT_PROVIDER",
    "LABELS",
    "describe_providers",
    "readiness",
]
