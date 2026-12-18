"""A secret is redacted in every form escaping gives it. PRD 3.1, 10.6, 12.6.

A human-chosen password or token often holds a quote, a backslash, `&`, `%`
or `!`. Quoted for a cmd.exe line, echoed through `repr()` in a refusal, or
escaped for HTML, it is no longer a substring of the text it was put in —
and it went out whole and recoverable, through a run's pasteable command
line, its JSON and its Run page. Every outlet is checked here with such a
value; nothing here can spend (the child is the stub).
"""

from __future__ import annotations

import html
import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import BASE, POLL, _reap, finished

from mnp_core.infra.redaction import MARKER, Redactor, escaped_forms
from mnp_web.app import create_app
from mnp_web.runs import command_line
from mnp_web.settings import load_settings

BS = "\\"
#: A password a person chose: a quote, a backslash, and cmd.exe's `&` and `!`.
SECRET = "Tr0ub&dor!9" + '"' + "q" + BS + "z"
#: Enough of it to recognise in any escaped form, and in none of the markers.
CORE = "Tr0ub"

TRICKY = [
    SECRET,
    "zqSECRETvalue" + '"' + "42" + BS + "x",
    "it's" + BS + 'a"pw9',
    "endsX" + BS,
    "pl ain'q7",
    "50%off^now<>|",
]


def _leaks(secret: str, text: str) -> bool:
    return secret[:5] in text


class TestTheForms:
    @pytest.mark.parametrize("secret", TRICKY)
    def test_every_way_this_project_escapes_text(self, secret):
        redactor = Redactor([secret])
        shown = {
            "cmd.exe line": _cmd_line(["C:/p/mnp-story.exe", f"--premise=a key {secret} here"]),
            "cmd.exe line, at the end": _cmd_line(
                ["C:/p/mnp-story.exe", f"--premise=a {secret}"]
            ),
            "cmd.exe line, alone": _cmd_line(["C:/p/mnp-story.exe", secret]),
            "sh line": shlex.join(["mnp-story", f"--premise=a key {secret} here"]),
            "repr": repr(f"x {secret} y"),
            "repr beside a quote": repr(f"x' {secret}"),
            "repr beside a double quote": repr(f'x" {secret}'),
            "json": json.dumps({"a": f"k {secret}"}),
            "json, unicode": json.dumps({"a": secret}, ensure_ascii=False),
            "html": html.escape(f"p {secret}"),
            "markupsafe": _markupsafe(f"p {secret}"),
        }
        for where, text in shown.items():
            clean = redactor.redact(text)
            assert not _leaks(secret, clean), f"{where}: {clean}"
            assert MARKER in clean, where

    def test_ordinary_text_is_left_alone(self):
        redactor = Redactor(TRICKY)
        text = 'A courier said "fifty & a half" at 50% (a\\b) — nothing secret here.'
        for form in (
            text,
            repr(text),
            json.dumps(text),
            html.escape(text),
            _cmd_line(["p", text]),
        ):
            assert redactor.redact(form) == form

    def test_every_form_is_at_least_the_secret_s_length(self):
        for secret in TRICKY:
            assert all(len(form) >= len(secret) for form in escaped_forms(secret))


def _cmd_line(argv: list[str]) -> str:
    """`runs.command_line`'s Windows form, on any platform."""
    program, *args = argv
    import re

    rest = re.sub(r'([()%!^"<>&|])', r"^\1", subprocess.list2cmdline(args))
    return f'"{program}" {rest}'


def _markupsafe(text: str) -> str:
    from markupsafe import escape

    return str(escape(text))


# -- every outlet --------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MNP_TEST_TOKEN", SECRET)


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def client(stories, tmp_path, stub_program):
    workspace = (tmp_path / "ws").resolve()
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def _run(client, **options) -> dict:
    response = client.post(
        "/api/runs",
        json={
            "command": "generate",
            "options": {"output": "x", "max_cost": 5, **options},
            "confirm": True,
            "confirm_usd": 2.5,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


class TestEveryOutlet:
    def test_the_command_line_offered_for_pasting(self, client):
        """`invocation.command_line` of `POST /api/runs` and `GET /api/runs/{id}`,
        and the Run page's "Run it again from a shell". In the model, not the
        premise: a premise holding one is refused (`launch.SECRET_CHECKED`)."""
        job = _run(client, premise="a courier crosses the canal", model=f"m-{SECRET}")
        assert not _leaks(SECRET, json.dumps(job))
        assert MARKER in job["invocation"]["command_line"]
        done = finished(client, job["run_id"])
        detail = client.get(f"/api/runs/{done['run_id']}")
        assert not _leaks(SECRET, detail.text)
        page = client.get(f"/runs/{done['run_id']}")
        assert "Run it again from a shell" in page.text
        assert not _leaks(SECRET, page.text)
        assert not _leaks(SECRET, client.get("/api/runs").text)
        assert not _leaks(SECRET, client.get(f"/runs/{done['run_id']}/live").text)

        # On disk the argv is exact — it is the invocation — and the line
        # built for pasting is already redacted.
        record = json.loads(Path(done["argv_path"]).read_text(encoding="utf-8"))
        assert any(SECRET in arg for arg in record["argv"])
        assert not _leaks(SECRET, record["command_line"] or "")

    def test_a_line_written_before_the_fix_is_rebuilt_when_shown(self, client):
        job = finished(
            client, _run(client, premise="a key again", model=f"m-{SECRET}")["run_id"]
        )
        path = Path(job["argv_path"])
        record = json.loads(path.read_text(encoding="utf-8"))
        record["command_line"] = command_line(record["argv"]) or _cmd_line(record["argv"])
        path.write_text(json.dumps(record), encoding="utf-8")
        assert not _leaks(SECRET, client.get(f"/api/runs/{job['run_id']}").text)
        assert not _leaks(SECRET, client.get(f"/runs/{job['run_id']}").text)

    def test_a_refusal_that_echoes_the_value(self, client):
        """`commands._one` quotes a refused value with `repr()`."""
        response = client.post(
            "/api/runs",
            json={
                "command": "generate",
                "options": {"premise": "p", "output": "x", "max_cost": 5, "force": SECRET},
                "confirm": True,
            },
        )
        assert response.status_code == 422
        assert "is a boolean" in response.text
        assert not _leaks(SECRET, response.text)

    def test_the_event_stream(self, client, monkeypatch):
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:secret")
        monkeypatch.setenv("MNP_STUB_SECRET_NAME", "MNP_TEST_TOKEN")
        job = finished(client, _run(client, premise="a plain premise")["run_id"])
        written = Path(job["events_path"]).read_text(encoding="utf-8")
        assert CORE in written, "the child really did write it"
        stream = client.get(f"/api/runs/{job['run_id']}/events").text
        assert not _leaks(SECRET, stream) and MARKER in stream
        assert not _leaks(SECRET, client.get(f"/runs/{job['run_id']}").text)
