import hashlib
from pathlib import Path

import httpx
import pytest

from mcg_content.llm import build_provider, resolved_model
from mcg_core import codex as codex_cli
from mcg_core.config import Config, with_overrides
from mcg_core.infra.errors import McgError
from mcg_produce import models


def test_codex(monkeypatch):
    config = with_overrides(Config(), {"llm.provider": "codex_cli"})
    monkeypatch.setattr(codex_cli.shutil, "which", lambda name: "codex")

    def run(args, **kwargs):
        assert "--model" not in args
        assert "read-only" in args
        assert "hello" in kwargs["input"]
        assert (Path(kwargs["cwd"]) / "schema.json").exists()
        (Path(kwargs["cwd"]) / "answer.json").write_text('{"ok":true}')
        return codex_cli.subprocess.CompletedProcess(
            args, 0, stdout='{"type":"turn.completed","usage":{"input_tokens":42}}'
        )

    monkeypatch.setattr(codex_cli.subprocess, "run", run)
    result = build_provider(config).complete_json(
        system="write", user="hello", schema={}, model=resolved_model(config)
    )
    assert result.data == {"ok": True}
    assert result.usage.input_tokens == 42


def test_models(tmp_path, monkeypatch):
    config = with_overrides(Config(), {"paths.local_ai_dir": str(tmp_path)})
    assert len(list(models.inventory(config))) == 6
    item = models.Model("kokoro", "test.bin", 3, hashlib.sha256(b"abc").hexdigest())
    monkeypatch.setattr(models, "CATALOG", {"test": item})
    body = b"xyz"

    def response(method, url, **kwargs):
        return httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=body))
        ).stream(method, url)

    monkeypatch.setattr(models.httpx, "stream", response)
    with pytest.raises(McgError):
        models.download(config, "test")
    assert not list(tmp_path.rglob("*.part"))
    assert next(models.inventory(config))["state"] == "missing"
    body = b"abc"
    models.download(config, "test")
    assert next(models.inventory(config))["state"] == "present"
    item.path(config).write_bytes(b"original")
    assert next(models.inventory(config))["state"] == "size mismatch"
    with pytest.raises(McgError):
        models.download(config, "test")
    assert item.path(config).read_bytes() == b"original"


def test_post_only_sd15_inventory():
    config = with_overrides(Config(), {"content.formats": ["post"], "comfyui.workflow": "sd15"})
    assert [m["key"] for m in models.inventory(config) if m["required"]] == ["counterfeit"]
