"""The Library groups a story's parts by manifest, as `mnp-story validate` does.

It grouped them by folder name: a `part_02` whose `part.story_id` is another
story's was listed as this story's part two, shown Pass and Ready to produce,
while the CLI failed it. Both now read the parts through
`mnp_core.models.parts.find_parts`: a stranger in a part folder is not a part
(and a written part no bundle claims is missing), a part claimed by two folders
withholds the verdict and every offer to edit or produce, and a part in a
renamed folder is still found.
"""

from __future__ import annotations

import shutil

import pytest
from tests.test_story_root_parts_by_manifest import _restamp_part
from tests.test_web_screens import multi

from mnp_web.edits import locate, offers_edit
from mnp_web.library import Library
from mnp_web.routes.produce import candidates


@pytest.fixture
def stories(tmp_path):
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


def _story(stories, path):
    return Library(stories).story(path)


class TestAStrangerInAPartFolder:
    def test_it_is_not_part_two_and_the_story_has_no_verdict(self, stories) -> None:
        saga = multi(stories)
        _restamp_part(saga / "part_02", story_id="another_story")
        story = _story(stories, saga)
        assert story.verdict is None, "part two is missing, so no verdict stands for it"
        part = story.part(2)
        assert part is not None and part.bundle is None and part.state == "missing"
        problems = " ".join(story.problems)
        assert "part_02/ is not a part of this story" in problems
        assert "another story (another_story)" in problems
        assert "part 2 is listed as written but no bundle of this story here claims it" in (
            problems
        )

    def test_produce_does_not_call_it_ready(self, stories) -> None:
        saga = multi(stories)
        _restamp_part(saga / "part_02", story_id="another_story")
        judged = {c.part: c for c in candidates([_story(stories, saga)], {})}
        assert not judged[2].ready


class TestAPartClaimedTwice:
    def test_the_verdict_is_withheld_and_nothing_is_offered(self, stories) -> None:
        saga = multi(stories)
        shutil.copytree(saga / "part_01", saga / "part_01 - Copy")
        story = _story(stories, saga)
        assert story.part_conflicts
        assert "claimed by more than one folder" in story.part_conflicts[0]
        assert story.verdict is None
        assert not offers_edit(story)
        assert locate(story, 1).refusal
        assert not any(c.ready for c in candidates([story], {}))

    def test_the_library_page_says_why(self, stories, tmp_path) -> None:
        from fastapi.testclient import TestClient

        from mnp_web.app import create_app
        from mnp_web.settings import load_settings

        saga = multi(stories)
        shutil.copytree(saga / "part_01", saga / "part_01 - Copy")
        app = create_app(load_settings(stories_root=stories, workspace=tmp_path / "ws"))
        page = TestClient(app, base_url="http://127.0.0.1:8080").get("/")
        assert page.status_code == 200
        assert "claimed by more than one folder" in " ".join(page.text.split())


class TestARenamedPart:
    def test_it_is_found_by_its_manifest(self, stories) -> None:
        saga = multi(stories)
        (saga / "part_02").rename(saga / "the_second_video")
        story = _story(stories, saga)
        part = story.part(2)
        assert part is not None and part.bundle is not None
        assert part.bundle.rel == "saga/the_second_video"
        assert not story.part_conflicts
        judged = {c.part: c for c in candidates([story], {})}
        assert judged[2].rel == "saga/the_second_video"
