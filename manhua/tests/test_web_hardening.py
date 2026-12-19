"""Every route, held to the rules PRD 12.6 sets for all of them.

The pass enumerates `app.routes`, so a route added later is held to them too —
and a path parameter or a state-changing route this file does not know how to
exercise fails it until it does:

* every method that is not a read is refused from another site (403) and,
  with a password configured, without it (401) — and nothing changes;
* no GET changes anything, in the stories root, outside it or in the
  workspace, and none starts a run;
* every response carries the anti-framing headers, refusals included;
* every path parameter is checked: traversal, links out of the stories root,
  UNC and drive paths, Windows device names and the names Windows shortens —
  nothing outside is read or written, and nothing inside changes;
* every value a template prints passes the redactor, and so does every JSON
  answer, FastAPI's own refusals of a malformed request included.

Driven over the stub child, started as the server runs (`with TestClient`),
with a finished run, a review and a preset to point the parameters at.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount, Route
from tests.test_web_edit import fingerprint, saga, solo
from tests.test_web_runs import POLL, _reap, finished, run_body, start, stub_calls, stub_runs
from tests.test_web_screens import _link, in_progress, malformed, outline_only, single

from mnp_core.infra.redaction import MARKER
from mnp_web import app as app_module
from mnp_web.app import create_app
from mnp_web.jobs import JobIndex
from mnp_web.routes.story import SECTIONS
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"
EVIL = "https://evil.example"
NEW_LINE = "The lanterns along the quay went out one by one, and the harbour held its breath."
OUTSIDE_MARK = "OUTSIDE-THE-ROOT-MARK"
PASSWORD = "correct-horse-battery"
#: What the Redactor knows from the environment, and what it catches by shape.
ENV_SECRET = "hunter2webhardening9f3a"
SHAPE_SECRET = "sk-ant-api03-HARDENINGabcdefghijklmnopqrstuv0123"

#: How other sites' pages tell a server who sent a request.
CROSS_SITE = (
    {"Sec-Fetch-Site": "cross-site"},
    {"Origin": EVIL},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "same-site", "Origin": "http://localhost:3000"},
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_") or name.startswith("MNP_STUB_VALIDATE"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


def assert_unframeable(response) -> None:
    assert response.headers.get("x-frame-options") == "DENY", response.request.url
    assert response.headers.get("content-security-policy") == "frame-ancestors 'none'", (
        response.request.url
    )


# -- the world the routes are pointed at ------------------------------------------------


@dataclass
class World:
    tmp: Path
    stories: Path
    workspace: Path
    outside: Path
    client: TestClient
    run_id: str = ""
    token: str = ""
    preset: str = "fast"
    responses: list = field(default_factory=list)

    def call(self, method: str, url: str, **kw):
        """Every request goes through here, so every answer is checked for
        the anti-framing headers — refusals, errors and redirects too."""
        kw.setdefault("follow_redirects", False)
        response = self.client.request(method, url, **kw)
        assert_unframeable(response)
        self.responses.append(response)
        return response

    def params(self) -> dict[str, str]:
        return {
            "story_path": "solo",
            "scene_id": "0003",
            "chapter_id": "ch_01",
            "run_id": self.run_id,
            "token": self.token,
            "name": self.preset,
        }

    def state(self) -> dict:
        """Everything a request could change: the stories root and the story
        outside it, file by file and folder by folder; the workspace's files
        (not SQLite's transient -wal/-shm, which a read opens and removes, nor
        the lock the running server holds); the job index row by row; and how
        many runs the stub was asked to do."""
        return {
            "stories": tree(self.stories),
            "outside": tree(self.outside),
            "workspace": {
                k: v
                for k, v in tree(self.workspace, dirs=False, skip=("server.lock",)).items()
                if not Path(k).name.startswith("jobs.db")
            },
            "jobs": [
                j.as_dict() for j in JobIndex(self.workspace / "jobs.db").list(limit=1000)
            ],
            "runs": len(stub_runs(self.tmp)),
        }


def tree(root: Path, *, dirs: bool = True, skip: tuple[str, ...] = ()) -> dict:
    """mtime, size and content of everything under `root`. A folder's mtime
    moves when anything is created or removed in it, even for a moment."""
    out = {}
    if not root.exists():
        return out
    for path in sorted([root, *root.rglob("*")]):
        if (path.is_dir() and not dirs) or path.name in skip:
            continue
        stat = path.stat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        out[str(path)] = (path.is_dir(), stat.st_mtime_ns, stat.st_size, digest)
    return out


def checkpointed(path: Path) -> Path:
    """A story's checkpoint beside its bundle: what a regeneration needs."""
    (path / ".work").mkdir(parents=True, exist_ok=True)
    (path / ".work" / "story_state.json").write_text(
        json.dumps({"agreed": {"scope": "prose"}, "bible": {"title": "t"}, "chapters": [{}]}),
        encoding="utf-8",
    )
    return path


def build_world(
    tmp_path: Path, monkeypatch, stub_program, produce_program=None, **settings
) -> tuple:
    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    output = tmp_path / "projects" / "solo" / "04_output"
    output.mkdir(parents=True)
    (output / "final_video.mp4").write_bytes(b"sample")
    workspace = (tmp_path / "ws").resolve()
    outside = solo(tmp_path, "outside")
    data = json.loads((outside / "script.json").read_text(encoding="utf-8"))
    data["premise"] = f"{OUTSIDE_MARK} premise"
    (outside / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    checkpointed(solo(stories))
    saga(stories)
    outline_only(stories, monkeypatch)
    in_progress(stories)
    malformed(stories)
    _link(outside, stories / "linked", directory=True)
    evil = saga(stories, "evil")
    shutil.rmtree(evil / "part_01")
    _link(outside, evil / "part_01", directory=True)
    (workspace / "presets").mkdir(parents=True)
    (workspace / "presets" / "fast.yaml").write_text("story:\n  duration: 1h\n", "utf-8")
    # A story already archived, for the archive's own routes to act on.
    single(stories / ".archive" / "old")

    app = create_app(
        load_settings(stories_root=stories, workspace=workspace, **settings),
        program=stub_program,
        produce_program=produce_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    return stories, workspace, outside, app


@pytest.fixture
def world(tmp_path, monkeypatch, stub_program, produce_program):
    stories, workspace, outside, app = build_world(
        tmp_path, monkeypatch, stub_program, produce_program
    )
    with TestClient(app, base_url=BASE) as client:
        found = World(tmp_path, stories, workspace, outside, client)
        found.run_id = finished(client, start(client, output="runs-here")["run_id"])["run_id"]
        review = client.post(
            "/new/review",
            data={"command": "outline", "premise": "a lamplighter's debt", "output": "fresh"},
            follow_redirects=False,
        )
        assert review.status_code == 303, review.text
        found.token = review.headers["location"].rsplit("/", 1)[1]
        yield found
    _reap(workspace, stories)


#: The mounts this file knows are safe to leave out of the route walk: the
#: static files, which only read.
KNOWN_MOUNTS = {"/static"}


def _flat(found, prefix: str = "", mounts: list | None = None):
    for route in found:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            # FastAPI 0.14x keeps an included router whole in `app.routes`,
            # so a loop over it alone sees only the routes added to the app
            # itself: a test that iterated it that way checked `/healthz`.
            context = getattr(route, "include_context", None)
            yield from _flat(
                inner.routes, prefix + (getattr(context, "prefix", "") or ""), mounts
            )
        elif isinstance(route, Mount):
            # Walked into when it holds routes (a sub-application); a mount
            # of static files holds none. Either way it is recorded, so a new
            # mount fails `routes` until this file knows what it is.
            if mounts is not None:
                mounts.append(prefix + route.path)
            yield from _flat(route.routes or [], prefix + route.path, mounts)
        else:
            assert isinstance(route, (APIRoute, Route)), route
            yield prefix + route.path, set(route.methods or ())


def routes(app) -> list[tuple[str, set[str]]]:
    """`(path template, methods)` of every route, one entry per path — those
    inside a mounted sub-application included. Fails if the enumeration no
    longer finds what it must, so a change in how FastAPI keeps routes cannot
    empty every test here; and fails for a mount this file does not know,
    whose routes the middleware guards but no check here would exercise."""
    merged: dict[str, set[str]] = {}
    mounts: list[str] = []
    for path, methods in _flat(app.routes, mounts=mounts):
        merged.setdefault(path, set()).update(methods)
    for must in ("/", "/api/runs", "/story/{story_path:path}/edit/scene/{scene_id}"):
        assert must in merged, f"route enumeration lost {must}"
    assert set(mounts) == KNOWN_MOUNTS, (
        f"mounts {sorted(set(mounts) - KNOWN_MOUNTS)}: walk into them here, or say why "
        "they need no walking"
    )
    return sorted(merged.items())


_PARAM = re.compile(r"\{(\w+)(?::\w+)?\}")


def fill(template: str, values: dict[str, str]) -> str:
    """A route's path with its parameters filled. A parameter this file does
    not know fails here: a new kind of path parameter needs a line in
    `World.params` and in `HOSTILE` before it can ship."""

    def one(match: re.Match) -> str:
        name = match.group(1)
        assert name in values, f"no sample value for path parameter {name!r} in {template}"
        return values[name]

    return _PARAM.sub(one, template)


def state_changing(app) -> list[tuple[str, str]]:
    return sorted(
        (path, method)
        for path, methods in routes(app)
        for method in methods
        if method not in ("GET", "HEAD", "OPTIONS")
    )


def bodies(world: World) -> dict[str, dict]:
    """For each state-changing route, a request that would change something
    if it were let through — so that "nothing changed" means something."""
    solo_fp = fingerprint(world.stories / "solo")
    return {
        "/new": {"data": {"command": "outline", "premise": "p", "output": "made-here"}},
        "/new/estimate": {"data": {"command": "outline", "premise": "p", "output": "made"}},
        "/new/review": {"data": {"command": "outline", "premise": "p", "output": "made"}},
        "/review/{token}": {"data": {"confirm": "on", "max_cost": "5"}},
        "/runs/{run_id}/stop": {},
        "/runs/{run_id}/resume": {},
        "/presets": {"data": {"name": "made", "story.duration": "1h"}},
        "/presets/{name}": {"data": {"story.duration": "2h", "version": ""}},
        "/presets/{name}/delete": {},
        "/story/{story_path:path}/edit/scene/{scene_id}": {
            "data": {"narration": NEW_LINE, "fingerprint": solo_fp}
        },
        "/story/{story_path:path}/edit/scene/{scene_id}/delete": {
            "data": {"confirm": "yes", "fingerprint": solo_fp}
        },
        "/story/{story_path:path}/edit/scene/{scene_id}/insert": {
            "data": {
                "narration": NEW_LINE,
                "image_prompt": "a lamplighter on a sea wall at dusk, fog, amber light",
                "cast": ["noh_kiyan"],
                "fingerprint": solo_fp,
            }
        },
        "/story/{story_path:path}/edit/scene/{scene_id}/cast": {
            "data": {
                "cast": ["noh_kiyan", "seo_danbi"],
                "cast_sent": "1",
                "fingerprint": solo_fp,
            }
        },
        "/story/{story_path:path}/edit/chapter/{chapter_id}": {
            "data": {
                "title": "A title changed from the page",
                "cliffhanger": "A cliffhanger changed from the page",
                "fingerprint": solo_fp,
            }
        },
        "/story/{story_path:path}/edit/discard": {
            "data": {"confirm": "yes", "fingerprint": solo_fp}
        },
        "/story/{story_path:path}/edit/restore": {
            "data": {"confirm": "yes", "fingerprint": solo_fp}
        },
        "/story/{story_path:path}/edit/validate": {},
        "/story/{story_path:path}/regenerate": {
            "data": {"chapter": "ch_01", "notes": "Let the ferryman lie about the toll."}
        },
        "/story/{story_path:path}/audit": {"data": {"scope": "all"}},
        "/api/runs": {"json": run_body(output="made-by-api")},
        "/api/runs/{run_id}/stop": {},
        "/api/runs/{run_id}/resume": {"json": {"confirm": True, "confirm_usd": 2.5}},
        "/api/estimate": {"json": {"options": {"duration": "1h"}}},
        "/api/dry-run": {"json": {"options": {"premise": "p", "output": "made"}}},
        "/api/validate": {"json": {"options": {"bundle": "solo"}}},
        "/story/{story_path:path}/archive": {},
        "/story/{story_path:path}/delete": {"data": {"confirm_name": "solo"}},
        # `solo`, which the archive route above put there; `old`, already in it.
        "/archive/restore": {"data": {"entry": "solo"}},
        "/archive/delete": {"data": {"entry": "old", "confirm_name": "old"}},
        "/settings/narration": {"data": {"provider": "kokoro", "voice": "af_heart"}},
        "/settings/images": {"data": {"provider": "comfyui", "checkpoint": "a.safetensors"}},
        "/settings/video": {"data": {"sent": "video", "burn_subs": "on"}},
        # The stub's ComfyUI is not installed: one click starts its install.
        "/settings/install": {"data": {"provider": "comfyui"}},
        # A free production of `solo`: what the review would have posted.
        "/produce/start": {"data": produce_start_body(world)},
    }


def produce_start_body(world: World) -> dict:
    """What `/produce/review?story=solo` would post, with the confirmation."""
    page = world.client.get("/produce/review?story=solo")
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', page.text))
    body = {k: html.unescape(v) for k, v in fields.items()}
    return {"story": "solo", **body, "confirm": "on"}


def _in_order(path_method: tuple[str, str]) -> int:
    """When `test_every_state_changing_route_is_reached` sends each request:
    what moves or removes a story after everything that acts on it — the
    archive, then its restore, then deletions, deleting the story last."""
    path = path_method[0]
    if path == "/story/{story_path:path}/delete":
        return 4
    if "delete" in path:
        return 3
    if path == "/archive/restore":
        return 2
    if path == "/story/{story_path:path}/archive":
        return 1
    return 0


def get_urls(world: World) -> list[str]:
    """Every GET route at least once, and each over every kind of story."""
    urls = []
    for path, methods in routes(world.client.app):
        if "GET" in methods:
            urls.append(fill(path, world.params()))
    kinds = ("solo", "saga", "saga/part_01", "draft", "running", "broken", "evil")
    for rel in kinds:
        for section in SECTIONS:
            urls.append(f"/story/{rel}?section={section}")
        urls += [f"/story/{rel}?part=2", f"/story/{rel}/edit", f"/story/{rel}/edit?part=2"]
    urls += [
        "/story/solo/edit?saved=0003&cut=0004&discarded=1",
        "/api/show?bundle=solo&what=bible",
        "/api/show?bundle=saga&what=cast",
        "/api/runs?status=succeeded",
        f"/api/runs/{world.run_id}/events",
        "/new?command=generate",
        "/archive/delete?entry=old",
        "/produce/review?story=solo",
        "/settings?saved=narration",
        "/settings?saved=images",
        "/settings?saved=video",
        "/?archived=solo",
        "/new?from=draft",
        "/new?from=draft&part=1",
        "/new?resume=running",
        "/new?config=fast",
        f"/new?review={world.token}",
        "/presets/new",
        "/runs?status=failed",
    ]
    return list(dict.fromkeys(urls))


# -- the rules ---------------------------------------------------------------------------


class TestTheModel:
    def test_only_get_and_post_are_routed(self, world) -> None:
        """The guard reads GET, HEAD and OPTIONS as reads and everything else
        as a change: that is only true while every route that changes
        anything is a POST and every GET is a read (held below)."""
        for path, methods in routes(world.client.app):
            assert methods <= {"GET", "HEAD", "POST"}, (path, methods)

    def test_every_state_changing_route_has_a_body_here(self, world) -> None:
        known = bodies(world)
        changing = {path for path, _ in state_changing(world.client.app)}
        for path in changing:
            assert path in known, f"{path}: add a request that would change something"
        # And no body for a route that is gone: a stale entry is a check that
        # quietly stopped checking anything.
        assert set(known) <= changing, sorted(set(known) - changing)

    def test_every_state_changing_route_is_reached(self, world) -> None:
        """The control for every refusal below: from its own pages, with its
        body, each route answers — something other than 404 or 405 — so a
        403 or 401 there is the guard's, not a path this file got wrong.
        Archiving, restoring and deletions go last (`_in_order`), so nothing
        they move or remove is asked for after."""
        known = bodies(world)
        own = {"Origin": BASE, "Sec-Fetch-Site": "same-origin"}
        order = sorted(state_changing(world.client.app), key=_in_order)
        for path, method in order:
            url = fill(path, world.params())
            response = world.call(method, url, headers=own, **known[path])
            assert response.status_code not in (404, 405), (method, url, response.status_code)

    def test_a_mount_this_file_does_not_know_fails_the_walk(self, world) -> None:
        from fastapi import FastAPI

        app = world.client.app
        inner = FastAPI()

        @inner.post("/write")
        def write() -> dict:  # pragma: no cover - never called
            return {}

        app.mount("/zz-media", inner)
        try:
            with pytest.raises(AssertionError, match="zz-media"):
                routes(app)
            found = dict(_flat(app.routes, mounts=[]))
            assert "/zz-media/write" in found, "a sub-application's routes are walked"
        finally:
            app.router.routes.pop()


class TestFromAnotherSite:
    def test_every_state_changing_route_is_refused_and_nothing_changes(self, world) -> None:
        before = world.state()
        calls = len(stub_calls(world.tmp))
        known = bodies(world)
        for path, method in state_changing(world.client.app):
            url = fill(path, world.params())
            for headers in CROSS_SITE:
                response = world.call(method, url, headers=headers, **known[path])
                assert response.status_code == 403, (method, url, headers)
                assert response.json()["error"] == "CrossSiteRefused"
        assert world.state() == before
        assert len(stub_calls(world.tmp)) == calls, "not even a free pre-flight ran"

    def test_the_same_requests_from_its_own_pages_do_act(self, world) -> None:
        """The control: had the guard let them through, these would have changed
        the tree — so its silence above is the guard's, not the request's."""
        solo_script = world.stories / "solo" / "script.json"
        before = solo_script.read_bytes()
        known = bodies(world)
        path = "/story/{story_path:path}/edit/scene/{scene_id}"
        own = {"Origin": BASE, "Sec-Fetch-Site": "same-origin"}
        saved = world.call("POST", fill(path, world.params()), headers=own, **known[path])
        assert saved.status_code == 303
        assert solo_script.read_bytes() != before
        deleted = world.call("POST", "/presets/fast/delete", headers=own)
        assert deleted.status_code == 303
        assert not (world.workspace / "presets" / "fast.yaml").exists()

    def test_a_rebound_host_is_refused_for_every_route(self, world) -> None:
        before = world.state()
        for path, methods in routes(world.client.app):
            for method in methods - {"HEAD"}:
                url = fill(path, world.params())
                response = world.call(method, url, headers={"Host": "evil.example:8080"})
                assert response.status_code == 403, (method, url)
        assert world.state() == before


class TestWithAPassword:
    @pytest.fixture
    def guarded(self, tmp_path, monkeypatch, stub_program):
        stories, workspace, outside, app = build_world(
            tmp_path, monkeypatch, stub_program, auth_password=PASSWORD
        )
        with TestClient(app, base_url=BASE) as client:
            yield World(tmp_path, stories, workspace, outside, client, run_id="r_x", token="t")
        _reap(workspace, stories)

    def test_every_route_needs_it_and_nothing_changes_without(self, guarded) -> None:
        world = guarded
        before = world.state()
        calls = len(stub_calls(world.tmp))
        known = bodies(world)
        wrong = {"Authorization": "Basic " + base64.b64encode(b"operator:nope").decode()}
        for path, methods in routes(world.client.app):
            url = fill(path, world.params())
            for method in methods - {"HEAD"}:
                body = known.get(path, {}) if method == "POST" else {}
                for headers in ({}, wrong):
                    response = world.call(method, url, headers=headers, **body)
                    assert response.status_code == 401, (method, url)
        assert world.call("GET", "/static/app.css").status_code == 401
        assert world.state() == before
        assert len(stub_calls(world.tmp)) == calls

    def test_another_site_is_refused_before_the_password_is_asked(self, guarded) -> None:
        """A 401 would have the browser prompt for this server's password on a
        page that is not this server's."""
        for path, method in state_changing(guarded.client.app):
            url = fill(path, guarded.params())
            assert guarded.call(method, url, headers=CROSS_SITE[0]).status_code == 403

    def test_the_password_lets_the_operator_in(self, guarded) -> None:
        right = {
            "Authorization": "Basic "
            + base64.b64encode(f"operator:{PASSWORD}".encode()).decode()
        }
        for url in ("/", "/produce", "/story/solo", "/story/solo/edit", "/presets", "/runs"):
            assert guarded.call("GET", url, headers=right).status_code == 200, url


class TestReads:
    def test_no_get_changes_anything(self, world) -> None:
        before = world.state()
        for url in get_urls(world):
            for headers in ({}, {"HX-Request": "true", "HX-Target": "story-body"}):
                response = world.call("GET", url, headers=headers)
                assert response.status_code < 500, (url, response.text[:300])
        assert world.state() == before

    def test_every_get_route_was_reached_for_real(self, world) -> None:
        """Not a 404 for a missing sample: each GET route answers its sample."""
        for path, methods in routes(world.client.app):
            if "GET" not in methods:
                continue
            url = fill(path, world.params())
            if path == "/api/show":
                url += "?bundle=solo&what=bible"
            if path == "/archive/delete":
                url += "?entry=old"
            if path == "/outputs/file":
                url += "?project=solo&name=final_video.mp4"
            status = world.call("GET", url).status_code
            assert status in (200, 303), (url, status)

    def test_every_answer_is_unframeable(self, world) -> None:
        """Pages, JSON, static files, redirects and every kind of refusal."""
        for url in get_urls(world):
            world.call("GET", url)
        for url in ("/static/app.css", "/static/htmx.min.js", "/nope", "/story/nothing"):
            world.call("GET", url)
        world.call("POST", "/api/runs", json={"command": "generate", "nope": 1})
        world.call("PUT", "/api/runs")
        world.call("POST", "/story/solo/edit/scene/0003", data={})
        assert len(world.responses) > 100


# -- path parameters -----------------------------------------------------------------------

#: What a path parameter must never reach: out of the root by `..`, a
#: drive or UNC path, an absolute path, a device, a stream, a name Windows
#: shortens, a NUL, and — for a story — links out of the root.
HOSTILE = (
    "..",
    "../outside",
    "../../outside",
    "solo/../../outside",
    "solo/../..",
    "C:/Windows",
    "C:\\Windows",
    "c:outside",
    "C:",
    "//server/share/x",
    "\\\\server\\share\\x",
    "\\\\?\\C:\\Windows",
    "/etc/passwd",
    "NUL",
    "con",
    "COM1",
    "lpt1.txt",
    "CONIN$",
    "solo/NUL",
    "solo/con.json",
    "solo.",
    "solo ",
    "solo:stream",
    "solo::$DATA",
    "solo\x00",
    ".",
    "solo/.work",
    "linked",
    "linked/part_01",
    "~",
    "%USERPROFILE%",
)


def hostile_values(world: World) -> list[str]:
    absolute = str(world.outside)
    return [*HOSTILE, absolute, absolute.replace("\\", "/"), "../ws", "../ws/presets"]


def encoded(value: str) -> str:
    """Every byte escaped, dots too: the client must not tidy `..` away, and
    the server decodes it back into exactly this value."""
    return quote(value, safe="").replace(".", "%2E")


class TestPathParameters:
    def test_nothing_outside_is_reached_and_nothing_inside_changes(self, world) -> None:
        before = world.state()
        known = bodies(world)
        leaks = (OUTSIDE_MARK, str(world.outside), str(world.outside).replace("\\", "/"))
        count = 0
        for path, methods in routes(world.client.app):
            names = _PARAM.findall(path)
            for name in names:
                for value in hostile_values(world):
                    params = {**world.params(), name: encoded(value)}
                    url = fill(path, params)
                    for method in methods - {"HEAD"}:
                        body = known.get(path, {}) if method == "POST" else {}
                        if (
                            name == "story_path"
                            and method == "POST"
                            and "fingerprint" in str(body)
                        ):
                            # The fingerprint of the story outside: were the
                            # path to reach it, the save would be accepted.
                            body = {
                                "data": {
                                    **body["data"],
                                    "fingerprint": fingerprint(world.outside),
                                }
                            }
                        response = world.call(method, url, **body)
                        count += 1
                        assert response.status_code >= 400, (method, name, value, url)
                        for leak in leaks:
                            # A refusal may name what was asked for; never
                            # anything found by following it.
                            if leak not in value:
                                assert leak not in response.text, (method, name, value, leak)
        assert count > 500
        assert world.state() == before

    def test_the_story_path_policy_itself(self, world) -> None:
        from mnp_web.commands import Roots
        from mnp_web.library import resolve_story_path, windows_alias

        roots = Roots(world.stories, world.workspace)
        assert resolve_story_path(roots, "solo") == world.stories / "solo"
        for value in hostile_values(world):
            assert resolve_story_path(roots, value) is None, value
        for name in ("NUL", "con.txt", "Com1", "lpt9.json", "conin$", "a:b", "x.", "x "):
            assert windows_alias(name), name
        for name in ("solo", "part_01", ".work", "con-man", "nullable", "a.b", "..", "."):
            assert not windows_alias(name), name


class TestNamesWindowsKeeps:
    def test_a_preset_is_never_named_for_a_device(self, world) -> None:
        """`nul.yaml` is the null device on Windows: a save there is accepted
        and keeps nothing. Refused before mnp-story checks anything."""
        from mnp_web import forms

        presets = world.workspace / "presets"
        before = world.state()
        calls = len(stub_calls(world.tmp))
        for name in ("nul", "con", "com1", "lpt9", "aux", "prn"):
            response = world.call(
                "POST", "/presets", data={"name": name, "story.duration": "1h"}
            )
            assert response.status_code == 422, name
            assert "a name Windows keeps for a device" in response.text, name
            assert forms.preset_path(presets, name) is None, name
            assert world.call("GET", f"/presets/{name}").status_code == 404, name
        assert world.state() == before
        assert len(stub_calls(world.tmp)) == calls


# -- links a command would follow -----------------------------------------------------------


class TestLinksTheCLIWouldFollow:
    def test_validate_is_refused_through_a_link(self, world, tmp_path) -> None:
        """validate rewrites every part's contract files: a script.json that
        is a link out of the root would be read and written through."""
        story = world.stories / "saga"
        target = tmp_path / "elsewhere.json"
        target.write_bytes((story / "part_02" / "script.json").read_bytes())
        (story / "part_02" / "script.json").unlink()
        try:
            os.symlink(target, story / "part_02" / "script.json")
        except (OSError, NotImplementedError):
            pytest.skip("cannot create a file link here")
        before = target.read_bytes()
        calls = len(stub_calls(world.tmp))
        for bundle in ("saga", "saga/part_02"):
            response = world.call("POST", "/api/validate", json={"options": {"bundle": bundle}})
            assert response.status_code == 409, response.text
            assert response.json()["error"] == "LinkedOut"
        assert target.read_bytes() == before
        assert len(stub_calls(world.tmp)) == calls, "mnp-story was never asked"

    def test_validate_and_show_refuse_a_part_that_links_out(self, world) -> None:
        calls = len(stub_calls(world.tmp))
        validate = world.call("POST", "/api/validate", json={"options": {"bundle": "evil"}})
        assert validate.status_code == 409 and "part_01" in validate.json()["detail"]
        show = world.call("GET", "/api/show?bundle=evil&what=bible")
        assert show.status_code == 409 and OUTSIDE_MARK not in show.text
        assert len(stub_calls(world.tmp)) == calls


# -- redaction --------------------------------------------------------------------------------


def plant(world_root: Path, tmp_path: Path, monkeypatch) -> None:
    """A secret in every place a page reads text from."""
    both = f"{ENV_SECRET} {SHAPE_SECRET}"
    full = checkpointed(single(world_root, "full", premise=f"A lamplighter's debt. {both}"))
    data = json.loads((full / "script.json").read_text(encoding="utf-8"))
    data["title"] = f"Keeper {ENV_SECRET}"
    chapter = data["chapters"][0]
    chapter["title"] = f"The toll {SHAPE_SECRET}"
    chapter["cliffhanger"] = f"The gate reads {both}"
    chapter["scenes"][0]["narration"] = f"The ledger read {both} in a careful hand."
    chapter["scenes"][1]["image_prompt"] = f"a ledger page that reads {both}, lamplight"
    data["characters"][0]["appearance"] += f" A tattoo reads {ENV_SECRET}."
    (full / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    with (full / "transcript.txt").open("a", encoding="utf-8") as out:
        out.write(f"\n\nThe transcript says {both}.\n")
    quality = json.loads((full / "quality_report.json").read_text(encoding="utf-8"))
    quality["warnings"] = [f"[ch_01] a warning quoting {both}"]
    for gate in quality["gates"]:
        if gate["name"] == "banned_phrases":
            gate.update(passed=False, findings=[f"[ch_01] banned phrase {both}"])
    (full / "quality_report.json").write_text(json.dumps(quality), encoding="utf-8")
    bible = json.loads((full / "story_bible.json").read_text(encoding="utf-8"))
    bible["hook"] = f"A hook with {both}"
    (full / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")

    index = world_root / "saga" / "story.json"
    story = json.loads(index.read_text(encoding="utf-8"))
    story.update(title=f"Saga {ENV_SECRET}", premise=f"Saga premise {both}")
    index.write_text(json.dumps(story), encoding="utf-8")

    plan = world_root / "draft" / "plan.json"
    outline = json.loads(plan.read_text(encoding="utf-8"))
    outline["premise"] = f"Draft premise {both}"
    plan.write_text(json.dumps(outline), encoding="utf-8")


class TestRedaction:
    @pytest.fixture
    def secret_world(self, tmp_path, monkeypatch, stub_program):
        monkeypatch.setenv("MNP_TEST_API_KEY", ENV_SECRET)
        monkeypatch.setenv("MNP_STUB_SECRET_NAME", "MNP_TEST_API_KEY")
        stories, workspace, outside, app = build_world(tmp_path, monkeypatch, stub_program)
        plant(stories, tmp_path, monkeypatch)
        (workspace / "presets" / "keyed.yaml").write_text(
            f"llm:\n  model: {SHAPE_SECRET}\nstory:\n  duration: 1h\n", "utf-8"
        )
        with TestClient(app, base_url=BASE) as client:
            world = World(tmp_path, stories, workspace, outside, client)
            monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:secret")
            # Planted in the model, not the premise: a premise holding one is
            # refused before anything runs (`launch.SECRET_CHECKED`).
            job = start(
                client, premise="a story that mentions a key", output="leaky", model=ENV_SECRET
            )
            world.run_id = finished(client, job["run_id"])["run_id"]
            monkeypatch.delenv("MNP_STUB_SCENARIO")
            review = client.post(
                "/new/review",
                data={
                    "command": "outline",
                    "premise": "a premise with nothing to hide",
                    "model": SHAPE_SECRET,
                    "output": "fresh",
                },
                follow_redirects=False,
            )
            assert review.status_code == 303, review.text
            world.token = review.headers["location"].rsplit("/", 1)[1]
            world.preset = "keyed"
            yield world
        _reap(workspace, stories)

    def test_no_page_and_no_answer_ever_carries_a_secret(self, secret_world) -> None:
        world = secret_world
        # The child really did write it: the redaction is what keeps it out.
        events = JobIndex(world.workspace / "jobs.db").get(world.run_id).events_path
        assert ENV_SECRET in Path(events).read_text(encoding="utf-8")

        urls = [
            *get_urls(world),
            "/story/full",
            *(f"/story/full?section={s}" for s in SECTIONS),
            "/story/full/edit",
            "/story/full/edit/scene/0001/cast",
            "/story/full/edit/scene/0001/insert",
            "/story/full/regenerate?chapter=ch_01",
            "/story/full/audit",
            "/presets/keyed",
        ]
        for url in dict.fromkeys(urls):
            world.call("GET", url)
            world.call("GET", url, headers={"HX-Request": "true", "HX-Target": "story-body"})
        # What a form echoes back when it is refused or redrawn.
        both = f"{ENV_SECRET} {SHAPE_SECRET}"
        world.call("POST", "/new", data={"command": "outline", "premise": both})
        world.call("POST", "/new/estimate", data={"command": "outline", "premise": both})
        world.call(
            "POST", "/new/review", data={"command": "outline", "premise": both, "output": "a:b"}
        )
        world.call("POST", "/presets", data={"name": "x y", "llm.model": both})
        world.call(
            "POST",
            "/story/full/edit/scene/0005",
            data={"narration": f"A line {both}.", "fingerprint": "stale"},
        )
        world.call(
            "POST",
            "/story/full/edit/scene/0005/insert",
            data={
                "narration": f"A new line {both}.",
                "image_prompt": f"a prompt that reads {both}, lamplight",
                "fingerprint": "stale",
            },
        )
        for headers in ({}, {"HX-Request": "true"}):
            world.call(
                "POST",
                "/story/full/edit/chapter/ch_01",
                data={"title": f"A title {both}", "fingerprint": "stale"},
                headers=headers,
            )
        # A regeneration's notes shaped like a secret are refused before any
        # pre-flight (`launch.SECRET_CHECKED`), and the refusal shows them
        # back redacted; plain notes open a review, as does an audit.
        refused = world.call(
            "POST",
            "/story/full/regenerate",
            data={"chapter": "ch_01", "notes": f"Rewrite: {both}"},
        )
        assert refused.status_code == 422, refused.text[:300]
        for url, data in (
            ("/story/full/regenerate", {"chapter": "ch_01", "notes": "Rewrite it plainly."}),
            ("/story/full/audit", {"scope": "all"}),
        ):
            opened = world.call("POST", url, data=data)
            assert opened.status_code == 303, (url, opened.text[:300])
            world.call("GET", opened.headers["location"])
        # FastAPI's own refusals of a malformed request quote the input.
        world.call("POST", "/api/estimate", json={"options": {}, "extra": both})
        world.call("POST", "/api/runs", json={"command": "generate", "confirm_usd": both})
        world.call("POST", f"/story/full/edit/validate?part={SHAPE_SECRET}")
        world.call("GET", f"/api/runs?limit={ENV_SECRET}")

        shown = 0
        for response in world.responses:
            text = response.text
            for secret in (ENV_SECRET, SHAPE_SECRET):
                assert secret not in text, (response.request.method, response.request.url)
            shown += MARKER in text
        assert shown >= 20, "the secrets were planted where the pages read them"

    def test_every_template_is_rendered_through_the_redactor(self, secret_world) -> None:
        templates = secret_world.client.app.state.templates
        finalize = templates.env.finalize
        assert finalize is not None
        assert finalize(f"x {SHAPE_SECRET}") == f"x {MARKER}"
        # Every template this module ships loads from that one environment.
        folder = Path(app_module.TEMPLATES_DIR)
        names = [p.relative_to(folder).as_posix() for p in folder.rglob("*.html")]
        assert names
        for name in names:
            assert templates.env.get_template(name).environment is templates.env

    def test_no_route_renders_html_any_other_way(self) -> None:
        """One choke point: every page is `state.templates.TemplateResponse`,
        and nothing builds an `HTMLResponse` or a second `Jinja2Templates`."""
        source = Path(app_module.__file__).parent
        for path in source.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert "HTMLResponse(" not in text, path
            assert "Jinja2Templates(" not in text or path.name == "app.py", path
            for call in re.findall(r"(\S+)\.TemplateResponse\(", text):
                assert call.endswith("state.templates"), (path, call)


# -- sizes ------------------------------------------------------------------------------------


class TestSizes:
    def test_a_body_past_the_limit_is_refused_before_it_is_parsed(self, world) -> None:
        """FastAPI reads a JSON body whole and Starlette parses a form field
        of up to a megabyte: a 20 MB body was read and parsed before anything
        looked at it."""
        from mnp_web.app import MAX_BODY_BYTES

        before = world.state()
        huge = "a" * (MAX_BODY_BYTES + 1)
        refused = world.call("POST", "/api/validate", json={"options": {"bundle": huge}})
        assert refused.status_code == 413 and refused.json()["error"] == "TooLarge"
        form = world.call(
            "POST",
            "/story/solo/edit/scene/0003",
            data={"narration": huge, "fingerprint": fingerprint(world.stories / "solo")},
        )
        assert form.status_code == 413
        assert world.state() == before

    def test_a_streamed_body_past_the_limit_is_refused_too(self, world) -> None:
        """No Content-Length to go by: counted as it arrives."""
        from mnp_web.app import MAX_BODY_BYTES

        def chunks():
            for _ in range(MAX_BODY_BYTES // 8192 + 2):
                yield b"a" * 8192

        response = world.call(
            "POST",
            "/api/validate",
            content=chunks(),
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 413

    def test_an_over_long_bundle_path_is_a_refusal_not_a_crash(self, world) -> None:
        """40,000 characters passed every check and then crashed `iterdir` on
        Windows ('path too long'): a 500."""
        calls = len(stub_calls(world.tmp))
        response = world.call(
            "POST", "/api/validate", json={"options": {"bundle": "a" * 40_000}}
        )
        assert 400 <= response.status_code < 500, response.text[:300]
        assert "longer than any path" in response.text
        assert len(stub_calls(world.tmp)) == calls

    def test_a_long_token_typed_into_a_scene_is_refused_quickly_and_not_echoed(
        self, world
    ) -> None:
        """Under the body limit, still far past the contract's 600: refused at
        once, with its length said rather than the text shown back through the
        redactor, whose URL pattern was quadratic in such a token."""
        import time

        token = "q" * 200_000
        started = time.perf_counter()
        response = world.call(
            "POST",
            "/story/solo/edit/scene/0003",
            data={"narration": token, "fingerprint": fingerprint(world.stories / "solo")},
            headers={"HX-Request": "true"},
        )
        assert time.perf_counter() - started < 5
        assert response.status_code == 422
        assert token[:1000] not in response.text
        assert "200,000 characters" in response.text

    def test_a_long_unbroken_title_in_a_planted_bundle_does_not_stall_the_library(
        self, world
    ) -> None:
        """Every value a page prints goes through the redactor, whose URL
        pattern was quadratic in one unbroken token: a story.json title of
        40,000 letters took 1.4 s on the Library, a megabyte many minutes."""
        import time

        index = world.stories / "saga" / "story.json"
        story = json.loads(index.read_text(encoding="utf-8"))
        story["title"] = "t" * 200_000
        index.write_text(json.dumps(story), encoding="utf-8")
        for url in ("/", "/story/saga", "/produce"):
            started = time.perf_counter()
            assert world.call("GET", url).status_code == 200, url
            assert time.perf_counter() - started < 5, url
