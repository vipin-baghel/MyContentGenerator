"""Integration checks use empty libraries and never submit a paid job."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from mnp_story.providers.llm.codex_cli import StoryCodex
from mnp_web.runs import ProgramMissing

from mcg_core.codex import Codex
from mcg_core.models.results import LLMResult, Usage
from mcg_web.app import Settings
from mcg_web.jobs import JobRefused
from mcg_web.studio import create_studio


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = create_studio(Settings(tmp_path / "batches", tmp_path / ".mcg"))
    with TestClient(app, base_url="http://127.0.0.1:8090", follow_redirects=False) as client:
        yield client


def test_navigation(studio):
    home = studio.get("/")
    assert home.status_code == 200
    assert 'href="/static/app.css"' in home.text and 'class="topbar"' in home.text
    assert 'href="/instagram/" aria-current="page"' in studio.get("/instagram/").text
    assert 'href="/instagram/"' in home.text and 'href="/manhua/"' in home.text
    assert 'href="/instagram/new"' in studio.get("/instagram/").text
    assert studio.get("/instagram/static/style.css").status_code == 200
    stories = studio.get("/manhua/")
    assert 'href="/new"' in stories.text and 'href="/manhua/"' in stories.text
    assert studio.get("/static/app.css").status_code == 200
    assert studio.get("/runs").status_code == 200
    assert studio.get("/instagram/jobs").status_code == 200
    assert (
        studio.post("/instagram/new/provided").headers["location"].startswith("/instagram/new?")
    )
    assert studio.get("/", headers={"host": "untrusted.invalid"}).status_code == 403
    assert (
        studio.post(
            "/instagram/new/provided", headers={"origin": "https://example.org"}
        ).status_code
        == 403
    )


def test_shared_production_guard(studio, monkeypatch, tmp_path):
    state = studio.app.state
    jobs = state.instagram.state.jobs
    supervisor = state.supervisor
    assert jobs.production_lock is supervisor.production_lock
    monkeypatch.setattr(
        supervisor.index, "active", lambda: [SimpleNamespace(command="produce")]
    )
    with pytest.raises(JobRefused, match="Manhua"):
        jobs.start("mcg-produce", ["run"])
    monkeypatch.setattr(jobs, "active", lambda: [SimpleNamespace(program="mcg-produce")])
    with pytest.raises(ProgramMissing, match="Instagram"):
        supervisor.submit("produce", [], bundle=tmp_path, request={}, program=["stub"])


def test_codex_story_schema():
    from mnp_story.models import StoryBible
    from mnp_story.providers.llm.codex_cli import _strict_schema
    from mnp_story.schemas import json_schema_for

    original = json_schema_for(StoryBible)
    strict = _strict_schema(original)
    assert "schema_version" in strict["required"]
    assert "default" in original["properties"]["schema_version"]

    def check(node):
        assert "default" not in node
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert node["required"] == list(node["properties"])
            for child in node["properties"].values():
                check(child)
        if "items" in node:
            check(node["items"])
        for option in node.get("anyOf", []):
            check(option)

    check(strict)


def test_story_codex(monkeypatch):
    monkeypatch.setattr(Codex, "__init__", lambda *args: None)

    def reply(self, *, model, **kwargs):
        assert model == "codex-default"
        return LLMResult({"title": "Sky"}, Usage(input_tokens=7, partial=True))

    monkeypatch.setattr(Codex, "complete_json", reply)
    result = StoryCodex().complete_json(model="claude-opus-5-5", system="", user="", schema={})
    assert result.data["title"] == "Sky"
    assert result.usage.input_tokens == 7 and result.usage.partial


def test_preview_flows_are_isolated(studio, tmp_path):
    """Exercise both real CLI subprocesses without confirming a writing run."""
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (config / "protected_names.local.txt").write_text("A Private Test Name\n", encoding="utf8")
    response = studio.post(
        "/instagram/new/provided",
        data={"quotes": "Follow the morning light.", "name": "morning", "formats": "post"},
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/instagram/batch/morning")
    assert studio.get(response.headers["location"]).status_code == 200
    review = studio.post(
        "/new/review",
        data={
            "command": "outline",
            "premise": "A mapmaker charts the dreams of a city.",
            "provider": "codex_cli",
            "output": "mapmaker",
        },
    )
    assert review.status_code == 303
    assert review.headers["location"].startswith("/review/")
    assert "codex_cli" in studio.get(review.headers["location"]).text
    assert not list((tmp_path / "stories").iterdir())


def test_required_model_groups(studio, monkeypatch):
    from mcg_web import app as instagram

    real = instagram.run_now

    def run_now(program, args, cwd, **kwargs):
        if args[0] == "models":
            return real(program, args, cwd, **kwargs)
        return (0, "[]" if args[0] in {"doctor", "providers"} else "")

    monkeypatch.setattr(instagram, "run_now", run_now)
    settings = studio.app.state.settings
    settings_file = settings.workspace / "produce.yaml"
    settings_file.write_text("tts: {provider: kokoro}\nimage: {provider: placeholder}\n")
    page = studio.get("/instagram/settings").text
    assert page.count("<h3>Kokoro</h3>") == 1
    assert page.count("<h3>Z-Image Turbo</h3>") == 1
    for role in (
        "Image generator",
        "Text encoder",
        "Image decoder",
        "Speech engine",
        "Voice data",
    ):
        assert page.count(f"<strong>{role}</strong>") == 1
    assert page.count(">4 GB VRAM</span>") == 1
    assert ">CPU</span>" in page
    guide = page.split('<details class="model-guide">')[1].split("</details>")[0]
    assert "Publisher estimate" in guide and "17.281 GB" in guide and "16.0 GB" in guide
    assert "/settings/models/" not in guide
    assert "Counterfeit" not in page
    assert studio.post("/instagram/settings/models/counterfeit").status_code == 400

    settings_file.write_text("tts: {provider: kokoro}\nimage: {provider: comfyui}\n")
    page = studio.get("/instagram/settings").text
    assert page.count("<h3>SD 1.5</h3>") == 1
    assert page.count(">4 GB VRAM</span>") == 2
    assert page.count("<h3>Kokoro</h3>") == 1


def test_model_folder(studio, tmp_path, monkeypatch):
    from mnp_produce.localdirs import tool_dir

    from mcg_core.config import comfyui_dir, kokoro_dir, load_config
    from mcg_core.model_root import saved_root

    root = tmp_path / "User models"
    url = "/instagram/settings/model-folder"
    for invalid in ("", "relative", str(tmp_path / "file.txt")):
        (tmp_path / "file.txt").touch()
        assert "err=" in studio.post(url, data={"folder": invalid}).headers["location"]
        assert saved_root() is None
    response = studio.post(url, data={"folder": str(root)})
    assert response.status_code == 303
    assert response.headers["location"].startswith("/instagram/settings?msg=")
    assert saved_root() == root and root.is_dir()
    assert studio.app.state.settings.child_env["MNP_LOCAL_AI_DIR"] == str(root)
    assert studio.app.state.produce_cli.env["MNP_LOCAL_AI_DIR"] == str(root)
    assert tool_dir("kokoro") == kokoro_dir(load_config()) == root / "kokoro"
    assert comfyui_dir(load_config()) == tool_dir("comfyui") / "ComfyUI_windows_portable"
    voice = root / "kokoro" / "voices-v1.0.bin"
    voice.parent.mkdir()
    voice.write_bytes(b"old")
    page = studio.get("/instagram/settings")
    assert page.status_code == 200
    assert str(voice) in page.text and 'value="' + str(root) + '"' in page.text
    assert "size mismatch" in page.text
    monkeypatch.setattr(
        studio.app.state.instagram.state.jobs, "other_production_active", lambda: True
    )
    assert "err=" in studio.post(url, data={"folder": str(tmp_path)}).headers["location"]
    assert saved_root() == root and voice.read_bytes() == b"old"


def test_voice_defaults_and_previews_are_independent(studio, monkeypatch, tmp_path):
    from pathlib import Path

    from mnp_web.produce_settings import read_settings

    from mcg_core.config import load_config

    def run(program, args, cwd):
        assert program == "mcg-produce" and args[0] == "voices"
        if "--preview" not in args:
            return 0, "  am_michael  (default)\n  af_bella\n  bm_george\n"
        Path(args[args.index("--output") + 1]).write_bytes(args[2].encode())
        return 0, ""

    monkeypatch.setattr("mcg_web.app.run_now", run)
    root = "/instagram/settings/voices/"
    folder = tmp_path / ".mnp-web"
    for target, voice in (("instagram", "af_bella"), ("manhua", "bm_george")):
        url = root + target
        response = studio.post(url + "/preview", data={"voice": voice})
        assert response.headers["content-type"] == "audio/wav"
        assert response.content == voice.encode()
        assert studio.post(url + "/save", data={"voice": "../bad"}).status_code == 400
    assert load_config().tts.voice == "am_michael"
    assert not read_settings(folder)
    assert studio.post(root + "instagram/save", data={"voice": "af_bella"}).is_success
    assert not read_settings(folder)
    assert studio.post(root + "manhua/save", data={"voice": "bm_george"}).is_success
    assert load_config().tts.voice == "af_bella"
    tts = read_settings(folder)["tts"]
    assert tts["provider"] == "kokoro"
    assert tts["kokoro"]["voice"] == "bm_george"
