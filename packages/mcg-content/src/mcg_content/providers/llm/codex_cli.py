"""Structured writing with the locally authenticated Codex CLI."""

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from mcg_content.providers.llm.base import register
from mcg_core.infra.errors import (
    ConfigError,
    ProviderBadResponse,
    ProviderError,
    ProviderTimeout,
)
from mcg_core.models.results import LLMResult, Usage


@register("codex_cli")
class Codex:
    name = "codex_cli"

    def __init__(self, timeout_s=180, effort=None):
        override = os.environ.get("CODEX_BINARY")
        self.binary = shutil.which(override or "codex")
        if (
            os.name == "nt"
            and not override
            and (not self.binary or self.binary.lower().endswith(".cmd"))
        ):
            # Prefer the native VS Code CLI over a potentially stale npm shim.
            extensions = Path.home() / ".vscode" / "extensions"
            candidates = extensions.glob("openai.chatgpt-*-win32-*/bin/windows-*/codex.exe")
            latest = max(candidates, key=lambda path: path.stat().st_mtime, default=None)
            if latest:
                self.binary = str(latest)
        if not self.binary:
            raise ConfigError("codex not found on PATH")
        # Prefer the native npm binary so timeouts terminate the actual process.
        if os.name == "nt" and self.binary.lower().endswith(".cmd"):
            modules = (
                Path(self.binary).parent / "node_modules/@openai/codex/node_modules/@openai"
            )
            native = next(modules.glob("codex-win32-*/vendor/*/codex/codex.exe"), None)
            if native:
                self.binary = str(native)
        self.timeout = timeout_s
        self.effort = effort

    def complete_json(self, *, system, user, schema, model, **kwargs):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "schema.json").write_text(json.dumps(schema), encoding="utf8")
            args = [
                self.binary,
                "exec",
                "--ephemeral",
                "--ignore-user-config",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--json",
                "--output-schema",
                "schema.json",
                "--output-last-message",
                "answer.json",
            ]
            if model and model != "codex-default":
                if not all(ch.isascii() and (ch.isalnum() or ch in "._-/") for ch in model):
                    raise ConfigError("Invalid Codex model name")
                args.extend(["--model", model])
            if self.effort:
                level = (
                    self.effort if self.effort in ("low", "medium", "high", "xhigh") else "high"
                )
                args.extend(["-c", f'model_reasoning_effort="{level}"'])
            started = time.monotonic()
            try:
                proc = subprocess.run(
                    [*args, "-"],
                    cwd=root,
                    input=f"Do not use tools.\n{system}\n\n{user}",
                    capture_output=True,
                    encoding="utf8",
                    errors="replace",
                    timeout=self.timeout,
                    env={
                        k: v
                        for k, v in os.environ.items()
                        if k not in ("OPENAI_API_KEY", "CODEX_API_KEY")
                    },
                )
            except subprocess.TimeoutExpired as exc:
                raise ProviderTimeout("Codex timed out") from exc
            except OSError as exc:
                raise ProviderError(f"Cannot start Codex: {exc}") from exc
            if proc.returncode:
                raise ProviderError(
                    f"Codex exited with {proc.returncode}. Check codex login status."
                )
            try:
                raw = (root / "answer.json").read_text(encoding="utf8")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError
            except (ValueError, OSError) as exc:
                raise ProviderBadResponse("Expected a JSON object from Codex") from exc
            counts = {}
            for line in proc.stdout.splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == "turn.completed":
                    counts = event.get("usage") or {}
            usage = Usage(
                model=model,
                partial=True,
                latency_ms=int((time.monotonic() - started) * 1000),
                input_tokens=counts.get("input_tokens", 0),
                output_tokens=counts.get("output_tokens", 0),
                cached_input_tokens=counts.get("cached_input_tokens", 0),
            )
            return LLMResult(data, usage, raw)
