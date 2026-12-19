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


def test_podcast_draft_and_render(studio, monkeypatch, tmp_path):
    import json

    from mcg_web.jobs import Job

    assert 'href="/podcast/"' in studio.get("/").text
    monkeypatch.setattr("mcg_web.app.run_now", lambda *args: (0, " af_heart\n am_michael\n"))
    script = "Alex: Ready?\nSam: Yes.\nAlex: Let's go."
    monkeypatch.setattr(Codex, "__init__", lambda self: None)
    monkeypatch.setattr(
        Codex, "complete_json", lambda self, **kw: SimpleNamespace(data={"script": script})
    )
    page = studio.post("/podcast/draft", data={"topic": "A walk", "minutes": 1})
    assert "Alex: Ready?" in page.text
    assert not (tmp_path / "podcasts").exists()
    jobs = studio.app.state.podcast_jobs

    def start(program, args, batch, label):
        assert program == "mcg-podcast" and args == [batch]
        folder = tmp_path / "podcasts" / batch
        episode = json.loads((folder / "episode.json").read_text())
        assert episode["turns"] == [[0, "Ready?"], [1, "Yes."], [0, "Let's go."]]
        assert episode["voices"] == ["af_heart", "am_michael"]
        (folder / "episode.mp3").write_bytes(b"recording")
        job = Job("abc", program, args, batch=batch, label=label, status="done")
        jobs._save(job)
        return job

    monkeypatch.setattr(jobs, "start", start)
    form = dict(title="A walk", script=script, first="af_heart", second="am_michael")
    submit = "/podcast/render"
    for bad in ("Sam: Alone", "Missing label", script + "\nPat: Hi"):
        assert 'role="alert"' in studio.post(submit, data={**form, "script": bad}).text
    assert (
        "different installed" in studio.post(submit, data={**form, "first": "am_michael"}).text
    )
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "other_production_active", lambda: True)
        assert "Production is busy" in studio.post(submit, data=form).text
    response = studio.post(submit, data=form)
    assert response.status_code == 303
    url = response.headers["location"]
    assert url in studio.get("/podcast/").text
    assert "Download MP3" in studio.get(url).text
    assert studio.get(url + "/episode.mp3", headers={"Range": "bytes=1-3"}).content == b"eco"
    assert studio.get(url + "/transcript.txt").text.splitlines() == script.splitlines()
    assert studio.get(url + "/episode.json").status_code == 404


def test_podcast_blocks_other_production(studio, monkeypatch):
    state = studio.app.state
    podcast = state.podcast_jobs
    instagram = state.instagram.state.jobs
    assert podcast.production_lock is instagram.production_lock
    monkeypatch.setattr(podcast, "active", lambda: [object()])
    assert state.supervisor.other_production_active()
    with pytest.raises(JobRefused, match="Podcast"):
        instagram.start("mcg-produce", ["run"])


def test_podcast_worker_preserves_turn_order(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    import soundfile as sf

    from mcg_produce import podcast

    episode = {
        "title": "Walk",
        "voices": ["first", "second"],
        "turns": [[0, "Hello."], [1, "Hi."], [0, "Let's go."]],
    }
    (tmp_path / "episode.json").write_text(json.dumps(episode))
    spoken = []

    def speak(self, text, clip, *, voice, pad):
        spoken.append((voice, text))
        sf.write(clip, [0.1, 0.2], podcast.SAMPLE_RATE)

    def encode(tools, args, *, what):
        assert sf.info(args[1]).frames == 3 * (2 + int(0.32 * podcast.SAMPLE_RATE))
        Path(args[-1]).write_bytes(b"encoded")

    monkeypatch.setattr(podcast.Voice, "speak", speak)
    monkeypatch.setattr(podcast, "find_tools", lambda: None)
    monkeypatch.setattr(podcast, "run_ffmpeg", encode)
    podcast.render(tmp_path)
    assert spoken == [("first", "Hello."), ("second", "Hi."), ("first", "Let's go.")]
    assert (tmp_path / "episode.mp3").read_bytes() == b"encoded"


def test_kids_story_first(studio, monkeypatch, tmp_path):
    import json

    from mcg_web.jobs import Job

    monkeypatch.setattr("mcg_web.app.run_now", lambda *args: (0, " af_heart\n"))
    assert 'href="/kids/"' in studio.get("/").text
    page = studio.get("/kids/").text
    assert page.count('name="text"') == 1
    assert 'name="place"' not in page and 'name="action"' not in page

    calls = []

    def write(self, **kw):
        calls.append(kw)
        return SimpleNamespace(data={"title": "The lantern", "text": "Pip danced by the pond."})

    monkeypatch.setattr(Codex, "__init__", lambda self: None)
    monkeypatch.setattr(Codex, "complete_json", write)
    settings = dict(hero="Bear", seconds=30, orientation="portrait", style="Mystery")
    draft = studio.post("/kids/draft", data=dict(idea="A lost light", **settings))
    assert "Pip danced by the pond." in draft.text
    assert 'value="portrait" selected' in draft.text
    assert "65 spoken words" in calls[0]["system"] and "clues" in calls[0]["system"]
    assert not (tmp_path / "kids-stories").exists()
    jobs = studio.app.state.kids_jobs
    text = "Pip hopped into the forest. He waved. He danced by the pond. He slept."

    def start(program, args, batch, label):
        assert program == "mcg-kids" and args == [batch]
        folder = tmp_path / "kids-stories" / batch
        payload = json.loads((folder / "story.json").read_text())
        assert payload["orientation"] == "portrait" and payload["seconds"] == 30
        assert [s["place"] for s in payload["scenes"]] == ["Forest", "Forest", "Pond", "Pond"]
        assert [s["action"] for s in payload["scenes"]] == ["Hop", "Wave", "Dance", "Sleep"]
        (folder / "story.mp4").write_bytes(b"cartoon")
        (folder / "scene-11.png").write_bytes(b"preview")
        job = Job("abcd", program, args, batch=batch, label=label, status="done")
        jobs._save(job)
        return job

    monkeypatch.setattr(jobs, "start", start)
    form = dict(title="The lantern", voice="af_heart", text=text, **settings)
    for change in [
        dict(seconds=0),
        dict(orientation="x"),
        dict(hero="other"),
        dict(voice="missing"),
        dict(text=" "),
    ]:
        assert 'role="alert"' in studio.post("/kids/render", data={**form, **change}).text
    with monkeypatch.context() as patch:
        patch.setattr(studio.app.state.podcast_jobs, "active", lambda: [object()])
        assert "Production is busy" in studio.post("/kids/render", data=form).text
    response = studio.post("/kids/render", data=form)
    assert len(calls) == 1
    revision = studio.post(
        "/kids/revise", data={**form, "feedback": "Make the ending funnier."}
    )
    assert "Compare with previous draft" in revision.text and text in revision.text
    assert "Make the ending funnier." in calls[-1]["user"] and text in calls[-1]["user"]
    url = response.headers["location"]
    assert url in studio.get("/kids/").text
    assert "Download video" in studio.get(url).text
    assert studio.get(url + "/story.mp4", headers={"Range": "bytes=1-3"}).content == b"art"
    assert studio.get(url + "/scene-11.png").content == b"preview"
    assert studio.get(url + "/story.json").status_code == 404
    assert text in studio.get(url + "/story.txt").text


def test_kids_animation():
    from mcg_produce.kids import SIZES
    from mcg_produce.storybook import frame, landscape
    from mcg_web.kids import HEROES, LOCATIONS, MOVEMENTS, plan

    assert len(plan("Pip hopped.")) == 1
    assert len(plan("Pip hopped. Pip waved. " * 5)) == 10
    for size in SIZES.values():
        for place in LOCATIONS:
            background = landscape(place, size)
            for hero in HEROES:
                for action in MOVEMENTS:
                    start = frame(background, hero, action, 0, 0)
                    end = frame(background, hero, action, 0.45, 0.9)
                    assert start.size == size
                    assert start != end
