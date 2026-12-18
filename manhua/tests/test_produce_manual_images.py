"""The `manual` image provider: images the operator makes in their own tool
(Google Flow, …). A run asks for every image it lacks — `REQUESTS.md` and
`requests.json` in `03_images/inbox/` — and stops before assembly, spending
nothing; the next run imports what was saved there under the names asked."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest
from PIL import Image
from tests.conftest import make_script
from tests.test_produce_images_run import production, small
from tests.test_web_edit import stamp_bundle

from mnp_core.infra.errors import AssetValidationError, MnpError
from mnp_core.models.results import ImageSpec, ReferenceImage
from mnp_produce.bundle_reader import read_bundle
from mnp_produce.project import Layout
from mnp_produce.providers.image import manual
from mnp_produce.providers.readiness import image_readiness
from mnp_produce.state import load_chapter, load_run

SCENE = ImageSpec(1344, 768, 30, 6.5, 7, "m")


@pytest.fixture
def world(tmp_path):
    bundle = read_bundle(stamp_bundle(tmp_path / "stories" / "tale", make_script()))
    return bundle, Layout(tmp_path / "project")


def picture(path: Path, size=(1344, 768)) -> Path:
    """A noisy image, so `check_image` takes it for a picture, not a blank."""
    rng = random.Random(str(path))
    image = Image.frombytes("RGB", size, rng.randbytes(size[0] * size[1] * 3))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return path


class TestTheProvider:
    def test_a_missing_image_is_a_request_naming_what_to_make(self, tmp_path) -> None:
        out = tmp_path / "project" / "03_images" / "ch_01" / "scene_0004.jpg"
        sheet = tmp_path / "project" / "03_images" / "inbox" / "sheet__hero__v1_bust.png"
        with pytest.raises(manual.ImagePending) as asked:
            manual.ManualProvider().generate(
                "a duel at dawn",
                "blurry",
                SCENE,
                out,
                [ReferenceImage("hero", "v1", sheet, 0.5)],
            )
        request = asked.value.request
        assert request["file"] == "ch_01__scene_0004"
        assert request["prompt"] == "a duel at dawn" and request["avoid"] == "blurry"
        assert request["aspect_ratio"] == "16:9"
        (attach,) = request["attach"]
        assert attach == {
            "character_id": "hero",
            "variant_id": "v1",
            "file": "sheet__hero__v1_bust",
            "ready": False,
        }
        assert not isinstance(asked.value, AssetValidationError), "not a failure"

    def test_a_supplied_image_is_imported_as_jpeg(self, tmp_path) -> None:
        images = tmp_path / "project" / "03_images"
        picture(images / "inbox" / "ch_01__scene_0004.webp")
        out = images / "ch_01" / "scene_0004.jpg"
        result = manual.ManualProvider().generate("x", "", SCENE, out)
        assert result.cost_usd == 0 and result.model == "manual"
        with Image.open(out) as saved:
            assert saved.format == "JPEG" and saved.size == (1344, 768)

    def test_a_sheet_is_asked_for_by_character_and_look(self, tmp_path) -> None:
        out = tmp_path / "p" / "03_images" / "_characters" / "odessa" / "v2_body.jpg"
        assert manual.request_name(out) == "sheet__odessa__v2_body"

    def test_a_file_that_is_not_an_image_is_refused(self, tmp_path) -> None:
        images = tmp_path / "project" / "03_images"
        (images / "inbox").mkdir(parents=True)
        (images / "inbox" / "ch_01__scene_0001.png").write_bytes(b"not an image")
        with pytest.raises(AssetValidationError, match="does not decode"):
            manual.ManualProvider().generate(
                "x", "", SCENE, images / "ch_01" / "scene_0001.jpg"
            )

    def test_outside_a_project_it_says_so(self, tmp_path) -> None:
        with pytest.raises(MnpError, match="03_images"):
            manual.ManualProvider().generate("x", "", SCENE, tmp_path / "loose.jpg")

    def test_it_is_always_ready_and_free(self) -> None:
        found = image_readiness("manual")
        assert found.ready and "REQUESTS.md" in found.detail
        assert found.label.startswith("Manual")


class TestTheRoundTrip:
    def test_a_run_asks_for_everything_then_imports_it(self, world, tmp_path, monkeypatch):
        bundle, layout = world
        cfg = small(tmp_path, "image: {width: 1344, height: 768, provider: manual}\n")
        summary = production(world, cfg, ("tts", "characters", "images"), monkeypatch).execute()
        assert summary.waiting_for_images > 0 and summary.images == 0
        requests_md = layout.images / "inbox" / "REQUESTS.md"
        assert summary.requests == requests_md and requests_md.is_file()
        doc = json.loads(
            (layout.images / "inbox" / "requests.json").read_text(encoding="utf-8")
        )
        files = [r["file"] for r in doc["requests"]]
        kinds = [r["kind"] for r in doc["requests"]]
        assert kinds == sorted(kinds, key=lambda k: k != "sheet"), "portraits first"
        groups = sum(len(c.scenes) for c in bundle.script.chapters)
        assert kinds.count("scene") == groups
        # A scene with a character names the portrait still to be made.
        attached = [a for r in doc["requests"] for a in r["attach"]]
        assert attached and all(a["file"] in files and not a["ready"] for a in attached)
        text = requests_md.read_text(encoding="utf-8")
        assert "## 1. Character portraits" in text and "the image you made for 1" in text
        state = load_run(layout.run_json)
        assert state.stages["images"] == "pending"

        # The operator makes every image and runs again.
        for request in doc["requests"]:
            size = (1024, 1024) if request["kind"] == "sheet" else (1600, 900)
            picture(layout.images / "inbox" / f"{request['file']}.png", size)
        again = production(
            world, cfg, ("tts", "characters", "images"), monkeypatch, resume=True
        ).execute()
        assert again.waiting_for_images == 0
        assert again.images == groups and again.sheets > 0
        assert not requests_md.exists(), "the old list is gone once every image is in"
        chapter = bundle.script.chapters[0]
        saved = load_chapter(layout.chapter_state(chapter.chapter_id), chapter.chapter_id)
        first = saved.scenes[chapter.scenes[0].scene_id].image
        assert first.status == "done" and first.meta["provider"] == "manual"
        with Image.open(layout.root / first.path) as image:
            # Centre-cropped to the configured shape (1344x768), never stretched.
            assert image.size == (1575, 900)
        assert load_run(layout.run_json).stages["images"] == "done"

    def test_what_is_still_missing_is_asked_again(self, world, tmp_path, monkeypatch):
        _, layout = world
        cfg = small(tmp_path, "image: {width: 1344, height: 768, provider: manual}\n")
        production(world, cfg, ("tts", "characters", "images"), monkeypatch).execute()
        doc = json.loads(
            (layout.images / "inbox" / "requests.json").read_text(encoding="utf-8")
        )
        sheets = [r for r in doc["requests"] if r["kind"] == "sheet"]
        for request in sheets:
            picture(layout.images / "inbox" / f"{request['file']}.png", (1024, 1024))
        again = production(
            world, cfg, ("tts", "characters", "images"), monkeypatch, resume=True
        ).execute()
        assert again.waiting_for_images == len(doc["requests"]) - len(sheets)
        later = json.loads(
            (layout.images / "inbox" / "requests.json").read_text(encoding="utf-8")
        )
        assert all(r["kind"] == "scene" for r in later["requests"])
        # The portraits are in now: scenes attach their imported files.
        attached = [a for r in later["requests"] for a in r["attach"]]
        assert attached and all(a["ready"] and Path(a["file"]).is_file() for a in attached)
