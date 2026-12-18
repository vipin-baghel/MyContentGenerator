"""Archive, restore and delete a story from the web (`mnp_web.archive`,
`routes/archive.py`): whole story folders only, never under a run or another
writer, never through a link, and a deletion only once its name is typed."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from tests.test_web_edit import saga, solo
from tests.test_web_runs import BASE, _reap
from tests.test_web_screens import _link

from mnp_web import archive
from mnp_web.app import create_app
from mnp_web.settings import load_settings

OWN = {"Origin": BASE, "Sec-Fetch-Site": "same-origin"}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def client(stories, tmp_path, stub_program):
    workspace = (tmp_path / "ws").resolve()
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace), program=stub_program
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def post(client, url: str, **data):
    return client.post(url, data=data, headers=OWN, follow_redirects=False)


def words(response) -> str:
    import html

    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def files(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


class TestArchive:
    def test_archived_leaves_the_library_whole_and_is_listed(self, client, stories) -> None:
        story = solo(stories)
        (story / ".work").mkdir()
        (story / ".work" / "story_state.json").write_text("{}", encoding="utf-8")
        before = files(story)
        assert "Archive" in words(client.get("/"))

        response = post(client, "/story/solo/archive")
        assert response.status_code == 303
        assert response.headers["location"] == "/?archived=solo"
        assert not story.exists()
        kept = stories / archive.ARCHIVE_DIR / "solo"
        assert files(kept) == before, "every file, the checkpoint included, as it was"

        library = client.get("/?archived=solo")
        assert "/story/solo" not in library.text
        assert "Archived solo" in words(library)
        listed = client.get("/archive")
        assert listed.status_code == 200
        text = words(listed)
        assert "from solo" in text and "Restore" in text
        record = json.loads((kept.parent / archive.INDEX_FILE).read_text(encoding="utf-8"))
        assert record["entries"]["solo"]["from"] == "solo"
        # Nothing names it as a story any more: no screen, no paid action.
        assert client.get("/story/solo").status_code == 404
        assert client.get(f"/story/{archive.ARCHIVE_DIR}/solo").status_code == 404

    def test_restore_puts_it_back_where_it_was(self, client, stories) -> None:
        (stories / "drafts").mkdir()
        story = solo(stories / "drafts", "noir")
        before = files(story)
        assert post(client, "/story/drafts/noir/archive").status_code == 303
        (stories / "drafts").rmdir()  # its folder went too: made again
        response = post(client, "/archive/restore", entry="noir")
        assert response.status_code == 303
        assert response.headers["location"] == "/?restored=drafts%2Fnoir"
        assert files(story) == before
        assert "Restored drafts/noir" in words(client.get(response.headers["location"]))
        assert "Nothing archived" in words(client.get("/archive"))

    def test_a_second_of_one_name_is_kept_beside_the_first(self, client, stories) -> None:
        solo(stories)
        post(client, "/story/solo/archive")
        solo(stories)
        post(client, "/story/solo/archive")
        aroot = stories / archive.ARCHIVE_DIR
        assert (aroot / "solo").is_dir() and (aroot / "solo-2").is_dir()
        assert "kept as solo-2" in words(client.get("/archive"))

    def test_restore_never_overwrites(self, client, stories) -> None:
        solo(stories)
        post(client, "/story/solo/archive")
        newer = solo(stories)
        before = files(newer)
        assert "Restore is refused" in words(client.get("/archive"))
        response = post(client, "/archive/restore", entry="solo")
        assert response.status_code == 409
        assert "was not restored over it" in words(response)
        assert files(newer) == before
        assert (stories / archive.ARCHIVE_DIR / "solo").is_dir()

    def test_a_part_is_never_archived_alone(self, client, stories) -> None:
        saga(stories)
        response = post(client, "/story/saga/part_01/archive")
        assert response.status_code == 400
        assert "Archive or delete saga instead" in words(response)
        assert (stories / "saga" / "part_01" / "script.json").is_file()

    def test_a_story_holding_a_link_is_not_moved(self, client, stories, tmp_path) -> None:
        story = solo(stories)
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        _link(outside, story / "notes", directory=True)
        response = post(client, "/story/solo/archive")
        assert response.status_code == 409
        assert "holds a link (notes)" in words(response)
        assert story.is_dir()

    def test_not_under_a_run(self, client, stories, monkeypatch) -> None:
        story = solo(stories)
        job = SimpleNamespace(run_id="r_busy", status="running", bundle=str(story))
        monkeypatch.setattr(client.app.state.supervisor, "conflict", lambda path: job)
        response = post(client, "/story/solo/archive")
        assert response.status_code == 409
        assert "Run r_busy is running on this story" in words(response)
        assert story.is_dir()

    def test_not_while_another_writer_holds_the_story(self, client, stories, monkeypatch):
        story = solo(stories)
        held = {
            "path": str(story / ".work" / "writer.lock"),
            "held": True,
            "pid": 4242,
            "command": "generate",
            "since": "2026-10-21T09:00:00+00:00",
            "this_process": False,
        }
        monkeypatch.setattr("mnp_web.edits.probe_lock", lambda folder: held)
        response = post(client, "/story/solo/archive")
        assert response.status_code == 409
        text = words(response)
        assert "generate (pid 4242" in text and "it was not archived" in text
        assert story.is_dir()


class TestDelete:
    def test_the_page_says_what_goes_and_asks_for_the_name(self, client, stories) -> None:
        solo(stories)
        page = client.get("/story/solo/delete")
        assert page.status_code == 200
        text = words(page)
        assert "This cannot be undone" in text
        assert "Type the folder name, solo" in text
        assert "Archive it instead" in text
        assert re.search(r"\d+ files?, ", text)

    @pytest.mark.parametrize("typed", ["", "Solo", "sol", "solo/"])
    def test_nothing_goes_without_the_name(self, client, stories, typed) -> None:
        story = solo(stories)
        response = post(client, "/story/solo/delete", confirm_name=typed)
        assert response.status_code == 400
        assert "Nothing was deleted" in words(response)
        assert story.is_dir()

    def test_deleted_with_the_name(self, client, stories) -> None:
        story = solo(stories)
        response = post(client, "/story/solo/delete", confirm_name="solo")
        assert response.status_code == 303
        assert response.headers["location"] == "/?deleted=solo"
        assert not story.exists()
        aroot = stories / archive.ARCHIVE_DIR
        assert not [p for p in aroot.iterdir() if p.name.startswith(archive.TRASH_PREFIX)]
        assert "Deleted solo" in words(client.get("/?deleted=solo"))

    def test_a_whole_story_in_parts(self, client, stories) -> None:
        saga(stories)
        assert post(client, "/story/saga/delete", confirm_name="saga").status_code == 303
        assert not (stories / "saga").exists()

    def test_a_part_alone_is_refused(self, client, stories) -> None:
        saga(stories)
        response = post(client, "/story/saga/part_02/delete", confirm_name="part_02")
        assert response.status_code == 400
        assert (stories / "saga" / "part_02").is_dir()

    def test_through_a_link_nothing_outside_is_touched(self, client, stories, tmp_path):
        target = solo(tmp_path, "outside")
        before = files(target)
        _link(target, stories / "linked", directory=True)
        for url in ("/story/linked/delete", "/story/linked/archive"):
            response = post(client, url, confirm_name="linked")
            assert response.status_code == 404, url
        assert files(target) == before

    def test_a_link_inside_is_refused_and_nothing_goes(self, client, stories, tmp_path):
        story = solo(stories)
        outside = solo(tmp_path, "outside")
        before = files(outside)
        _link(outside, story / "part_09", directory=True)
        page = client.get("/story/solo/delete")
        assert "holds a link" in words(page)
        assert 'name="confirm_name"' not in page.text
        response = post(client, "/story/solo/delete", confirm_name="solo")
        assert response.status_code == 409
        assert story.is_dir() and files(outside) == before

    def test_not_under_a_run(self, client, stories, monkeypatch) -> None:
        story = solo(stories)
        job = SimpleNamespace(run_id="r_busy", status="running", bundle=str(story))
        monkeypatch.setattr(client.app.state.supervisor, "conflict", lambda path: job)
        assert "cannot be deleted now" in words(client.get("/story/solo/delete"))
        response = post(client, "/story/solo/delete", confirm_name="solo")
        assert response.status_code == 409
        assert story.is_dir()

    def test_a_file_held_open_leaves_the_story_whole(self, client, stories, monkeypatch):
        """The rename into the trash is what fails first: nothing is gone."""
        story = solo(stories)
        before = files(story)

        def refused(src, dst):
            raise PermissionError(13, "The process cannot access the file")

        monkeypatch.setattr(archive.os, "rename", refused)
        response = post(client, "/story/solo/delete", confirm_name="solo")
        assert response.status_code == 409
        assert "nothing was changed" in words(response)
        assert files(story) == before


class TestDeleteArchived:
    def test_confirmed_by_name(self, client, stories) -> None:
        solo(stories)
        post(client, "/story/solo/archive")
        page = client.get("/archive/delete?entry=solo")
        assert page.status_code == 200
        assert "From the archive" in words(page)
        assert (
            post(client, "/archive/delete", entry="solo", confirm_name="x").status_code == 400
        )
        assert (stories / archive.ARCHIVE_DIR / "solo").is_dir()
        response = post(client, "/archive/delete", entry="solo", confirm_name="solo")
        assert response.status_code == 303
        assert response.headers["location"] == "/archive?deleted=solo"
        assert not (stories / archive.ARCHIVE_DIR / "solo").exists()
        record = json.loads(
            (stories / archive.ARCHIVE_DIR / archive.INDEX_FILE).read_text(encoding="utf-8")
        )
        assert "solo" not in record["entries"]

    @pytest.mark.parametrize(
        "entry",
        ["", "..", "../solo", "solo/../..", ".trash-x", archive.INDEX_FILE, "NUL", "a:b"],
    )
    def test_only_an_entry_is_named(self, client, stories, entry) -> None:
        story = solo(stories)
        post(client, "/story/solo/archive")
        before = files(stories)
        for method, url, data in (
            ("GET", f"/archive/delete?entry={entry}", None),
            ("POST", "/archive/delete", {"entry": entry, "confirm_name": entry}),
            ("POST", "/archive/restore", {"entry": entry}),
        ):
            response = client.request(
                method, url, data=data, headers=OWN, follow_redirects=False
            )
            assert response.status_code == 404, (method, url, entry)
        assert files(stories) == before
        assert not story.exists()

    def test_an_unrecorded_folder_is_listed_and_restored_by_its_name(
        self, client, stories
    ) -> None:
        aroot = stories / archive.ARCHIVE_DIR
        aroot.mkdir()
        solo(aroot, "loose")
        assert "from loose" in words(client.get("/archive"))
        assert post(client, "/archive/restore", entry="loose").status_code == 303
        assert (stories / "loose" / "script.json").is_file()


class TestTheRecord:
    def test_a_recorded_origin_that_leaves_the_root_is_ignored(self, client, stories) -> None:
        aroot = stories / archive.ARCHIVE_DIR
        aroot.mkdir()
        solo(aroot, "odd")
        (aroot / archive.INDEX_FILE).write_text(
            json.dumps({"entries": {"odd": {"from": "../../escaped"}}}), encoding="utf-8"
        )
        assert post(client, "/archive/restore", entry="odd").status_code == 303
        assert (stories / "odd" / "script.json").is_file()
        assert not (stories.parent.parent / "escaped").exists()
