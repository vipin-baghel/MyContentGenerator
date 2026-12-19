"""The web module: pages read, POSTs act, the locked quote cannot be edited.

Short commands (`provide`, `gates`, `show`) run for real as subprocesses,
offline; the ones that would ask an LLM CLI, ComfyUI or Kokoro are answered
by a stub."""

from __future__ import annotations

import json
import os
import warnings
from pathlib import Path

import pytest
from helpers import plan_reply

from mcg_content import plan as planning
from mcg_content import sourcing
from mcg_content.llm import LLMSession
from mcg_core.models.piece import list_pieces, read_piece
from mcg_core.styles import load_styles
from mcg_web import app as web_app
from mcg_web import jobs as jobs_mod
from mcg_web.jobs import Job, JobManager, JobRefused

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

QUOTE = "Discipline is choosing what you want most over what you want now."

CANNED = {
    ("mcg-content", "providers"): json.dumps(
        [
            {
                "name": "claude_cli",
                "label": "Claude Code login",
                "bills": "your login",
                "ready": True,
                "default": True,
                "detail": "ok",
                "enabled": True,
                "billing": "login",
                "credentials": None,
            }
        ]
    ),
    ("mcg-produce", "voices"): "  am_michael  (default)\n  bm_george\n",
    ("mcg-produce", "doctor"): json.dumps(
        [{"name": "ffmpeg", "ok": True, "detail": "x", "required": True}]
    ),
    ("mcg-produce", "models"): json.dumps(
        [
            dict(
                key="voices",
                required=True,
                group="kokoro",
                size=28214398,
                state="missing",
                path="voices-v1.0.bin",
                url="https://example.org",
            )
        ]
    ),
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    real = jobs_mod.run_now

    def run_now(program, args, cwd, timeout=120.0):
        canned = CANNED.get((program, args[0]))
        if canned is not None:
            return 0, canned
        return real(program, args, cwd, timeout)

    monkeypatch.setattr(web_app, "run_now", run_now)
    settings = web_app.Settings(Path("batches"), Path(".mcg"), cwd=tmp_path)
    app = web_app.create_app(settings)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield TestClient(app, follow_redirects=False)


def test_shared_theme_and_navigation(client):
    assert ".brand-mark" in client.get("/static/app.css").text
    for path in ("/", "/new", "/settings", "/jobs"):
        page = client.get(path).text
        assert 'href="/static/app.css"' in page
        assert 'class="topbar"' in page and 'href="#main"' in page
        assert f'href="{path}" aria-current="page"' in page


def test_background_styles(client, tmp_path):
    folder = tmp_path / "config" / "styles"
    folder.mkdir(parents=True)
    (folder / "custom.yaml").write_text("id: custom\nlabel: Soft light\nkind: gradient\n")
    page = client.get("/settings").text.split('id="background-styles"')[1]
    cards, details = page.split('<details class="style-details">')
    assert "Simple backgrounds" in cards and "AI-generated scenes" in cards
    assert "Soft light" in cards and "Any theme" in cards
    assert "City night rain" in cards and "Neon lights" in cards and "Ambition" in cards
    assert "city_night_rain" not in cards and "city_night_rain" in details
    assert "Z-Image Turbo" in details and "SD 1.5" in details


def planned(tmp_path, config, fake_provider, name="b1"):
    batch, _ = sourcing.provide(
        tmp_path / "batches" / name,
        [sourcing.split_attribution(QUOTE)],
        config=config,
        formats=["post", "reel"],
        framing="light",
    )
    session = LLMSession(
        provider=fake_provider([plan_reply()]), model="m", backend="fake", usage_file=None
    )
    planning.plan_batch(batch, config=config, styles=load_styles(), session=session)
    return batch


def snapshot(root: Path) -> dict[str, float]:
    return {
        str(p): p.stat().st_mtime
        for p in root.rglob("*")
        if p.is_file() and ".mcg" not in p.parts
    }


def test_pages_render_and_never_write(client, tmp_path, config, fake_provider):
    batch = planned(tmp_path, config, fake_provider)
    piece_id = read_piece(list_pieces(batch.path)[0]).piece_id
    before = snapshot(tmp_path)
    for url in ["/", "/new", "/batch/b1", f"/batch/b1/piece/{piece_id}", "/jobs", "/settings"]:
        response = client.get(url)
        assert response.status_code == 200, url
        assert response.headers["x-frame-options"] == "DENY"
    assert snapshot(tmp_path) == before
    page = client.get(f"/batch/b1/piece/{piece_id}").text
    assert QUOTE in page
    assert "beat_b2_vo" not in page  # the quote beat offers no text field


def test_unknown_batch_and_traversal_are_404(client, tmp_path, config, fake_provider):
    planned(tmp_path, config, fake_provider)
    (tmp_path / "secret.txt").write_text("no")
    assert client.get("/batch/nope").status_code == 404
    assert client.get("/batch/%2E%2E").status_code == 404  # ".." itself is normalised away
    assert client.get("/media/b1/%2E%2E/%2E%2E/secret.txt").status_code == 404
    assert client.get("/media/b1/batch.json").status_code == 404  # not a media type
    assert client.get("/media/b1/selection.json").status_code == 404


def test_cross_origin_post_is_refused(client):
    response = client.post(
        "/new/provided", data={"quotes": QUOTE}, headers={"Origin": "http://evil.example"}
    )
    assert response.status_code == 403


def test_provided_batch_from_the_form(client, tmp_path):
    response = client.post(
        "/new/provided",
        data={
            "quotes": f"{QUOTE}\nKeep going. — Marcus Aurelius\n",
            "name": "Mine",
            "formats": ["post"],
            "framing": "none",
        },
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/batch/mine")
    selection = json.loads((tmp_path / "batches" / "mine" / "selection.json").read_text())
    assert [q["text"] for q in selection["quotes"]] == [QUOTE, "Keep going."]
    assert selection["quotes"][1]["attribution"] == "Marcus Aurelius"
    assert selection["quotes"][0]["formats"] == ["post"]
    page = client.get("/batch/mine").text
    assert "Keep going." in page and "ready to plan" in page


def test_saving_words_never_touches_the_quote(client, tmp_path, config, fake_provider):
    batch = planned(tmp_path, config, fake_provider)
    path = list_pieces(batch.path)[0]
    piece = read_piece(path)
    response = client.post(
        f"/batch/b1/piece/{piece.piece_id}/save",
        data={
            "post_caption": "A new caption.",
            "reel_hashtags": "grit #focus grit",
            "beat_b1_on_screen": "New hook",
            "beat_b2_vo": "Something else entirely",  # the quote beat: ignored
            "beat_b2_on_screen": "Something else entirely",
        },
    )
    assert response.status_code == 303
    assert "gates" in response.headers["location"]
    after = read_piece(path)
    assert after.post.caption == "A new caption."
    assert after.reel.hashtags == ["#grit", "#focus"]
    assert after.reel.beats[0].on_screen == "New hook"
    assert after.reel.beats[1].vo == piece.reel.beats[1].vo
    assert after.quote == piece.quote
    assert after.provenance.edits[-1].by == "operator"
    assert after.provenance.gates in ("pass", "warn")


def test_regen_refuses_a_bad_slot(client, tmp_path, config, fake_provider):
    batch = planned(tmp_path, config, fake_provider)
    piece_id = read_piece(list_pieces(batch.path)[0]).piece_id
    response = client.post(f"/batch/b1/piece/{piece_id}/regen", data={"slot": "../x"})
    assert "unknown%20image%20slot" in response.headers["location"]


def test_job_runs_and_records_its_command(tmp_path, config, fake_provider):
    planned(tmp_path, config, fake_provider)
    manager = JobManager(tmp_path / ".mcg", tmp_path)
    job = manager.start(
        "mcg-content", ["show", str(tmp_path / "batches" / "b1")], batch="b1", label="show"
    )
    done = manager.wait(job.id, timeout=60)
    assert done.status == "done" and done.exit_code == 0
    assert "p01-discipline" in manager.tail(job.id)
    assert done.command_line.startswith("mcg-content show")


def test_one_run_per_batch_and_one_production_at_a_time(tmp_path):
    manager = JobManager(tmp_path / ".mcg", tmp_path)
    running = Job(id="abc123", program="mcg-produce", args=["run"], batch="b1", pid=os.getpid())
    folder = manager.root / running.id
    folder.mkdir(parents=True)
    (folder / "job.json").write_text(json.dumps(running.__dict__))
    with pytest.raises(JobRefused, match="already going"):
        manager.start("mcg-content", ["plan", "x"], batch="b1")
    with pytest.raises(JobRefused, match="one GPU"):
        manager.start("mcg-produce", ["run"], batch="b2")


def test_a_job_cut_off_by_a_restart_is_marked_lost(tmp_path):
    root = tmp_path / ".mcg" / "jobs" / "dead01"
    root.mkdir(parents=True)
    job = Job(id="dead01", program="mcg-content", args=["plan"], batch="b1", pid=999999)
    (root / "job.json").write_text(json.dumps(job.__dict__))
    manager = JobManager(tmp_path / ".mcg", tmp_path)
    assert manager.get("dead01").status == "lost"


def test_model_download(client, monkeypatch):
    from types import SimpleNamespace

    assert "/settings/models/voices" in client.get("/settings").text
    calls = []

    def start(program, args, **kwargs):
        calls.append((program, args))
        return SimpleNamespace(id="download")

    monkeypatch.setattr(client.app.state.jobs, "start", start)
    assert client.post("/settings/models/unknown").status_code == 400
    assert client.post("/settings/models/voices").status_code == 303
    assert calls == [("mcg-produce", ["models", "--download", "voices"])]


def test_inline_download(client, monkeypatch):
    jobs = client.app.state.jobs
    job = Job(id="abc123", program="mcg-produce", args=["models", "--download", "voices"])
    headers = {"accept": "application/json"}

    def start(*args, **kwargs):
        jobs._save(job)
        return job

    monkeypatch.setattr(jobs, "start", start)
    response = client.post("/settings/models/voices", headers=headers)
    assert response.json() == {"job": job.id}
    assert 'data-job="abc123"' in client.get("/settings").text
    jobs.log_path(job.id).write_text("50% (500/1000 bytes)\n100% (1000/1000 bytes)\n")
    job.status = "done"
    jobs._save(job)
    stream = client.get("/jobs/abc123/events").text
    assert "50% (500/1000 bytes)" in stream
    assert '"status": "done"' in stream
    models = json.loads(CANNED["mcg-produce", "models"])
    models[0]["state"] = "present"
    monkeypatch.setitem(CANNED, ("mcg-produce", "models"), json.dumps(models))
    updated = client.get("/settings").text
    assert "Installed" in updated and "/settings/models/voices" not in updated
