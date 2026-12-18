"""The web side of production (PRD 12.5): the Settings screen's narration
choice, kept in `produce.yaml` and checked by mnp-produce; the Produce
screen's review — mnp-produce's own free pre-flight — and its confirmed
start, run by the supervisor with a pinned copy of the settings; and the Run
screen's handling of a production. Every mnp-produce here is the stub."""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from tests.test_web_edit import solo
from tests.test_web_runs import BASE, POLL, _reap, finished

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
def workspace(tmp_path) -> Path:
    return (tmp_path / "ws").resolve()


@pytest.fixture
def client(stories, workspace, stub_program, produce_program):
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        produce_program=produce_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def produce_calls(tmp_path) -> list[list[str]]:
    log = tmp_path / "produce_invocations.jsonl"
    if not log.exists():
        return []
    return [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]


def post(client, url: str, **data):
    return client.post(url, data=data, headers=OWN, follow_redirects=False)


# -- Settings: narration -------------------------------------------------------------------


class TestNarrationSetting:
    def test_both_providers_are_offered_with_what_each_bills(self, client) -> None:
        page = client.get("/settings")
        assert page.status_code == 200
        text = words(page)
        assert "Narration" in text and "Kokoro (local)" in text and "ElevenLabs" in text
        assert "Bills nothing: it runs on this machine" in text
        assert "Not ready" in text, "ElevenLabs with no key, said so"
        panel = page.text.split('id="images-h"')[0]
        radios = re.findall(r'type="radio" name="provider" value="(\w+)"', panel)
        assert radios == ["elevenlabs", "kokoro"]
        assert re.search(r'value="elevenlabs" checked', page.text), "mnp-produce's default"
        assert '<option value="af_heart" selected>' in page.text

    def test_saving_kokoro_writes_produce_yaml(self, client, workspace, tmp_path) -> None:
        response = post(client, "/settings/narration", provider="kokoro", voice="bf_emma")
        assert response.status_code == 303
        assert response.headers["location"] == "/settings?saved=narration"
        data = yaml.safe_load((workspace / "produce.yaml").read_text(encoding="utf-8"))
        assert data["tts"] == {"provider": "kokoro", "kokoro": {"voice": "bf_emma"}}
        checked = [a for a in produce_calls(tmp_path) if a[0] == "config"]
        assert checked, "mnp-produce checked it before it was kept"
        page = client.get("/settings?saved=narration")
        assert "Saved." in words(page)
        assert re.search(r'value="kokoro" checked', page.text)
        assert '<option value="bf_emma" selected>' in page.text
        assert not list(workspace.glob(".produce-*.yaml")), "the candidate is gone"

    def test_other_keys_in_the_file_are_kept(self, client, workspace) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "produce.yaml").write_text(
            "kenburns:\n  mode: in\ntts:\n  lead_in_ms: 200\n", encoding="utf-8"
        )
        post(client, "/settings/narration", provider="kokoro", voice="af_heart")
        data = yaml.safe_load((workspace / "produce.yaml").read_text(encoding="utf-8"))
        assert data["kenburns"] == {"mode": "in"}
        assert data["tts"]["lead_in_ms"] == 200 and data["tts"]["provider"] == "kokoro"

    def test_an_unknown_provider_or_voice_is_refused_and_nothing_written(
        self, client, workspace
    ) -> None:
        for data in ({"provider": "azure"}, {"provider": "kokoro", "voice": "nobody"}):
            response = post(client, "/settings/narration", **data)
            assert response.status_code == 422, data
            assert "nothing was saved" in words(response)
        assert not (workspace / "produce.yaml").exists()

    def test_what_mnp_produce_refuses_is_not_saved(self, client, workspace) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        wrong_side = "".join(["story:", chr(10), "  duration: 1h", chr(10)])
        (workspace / "produce.yaml").write_text(wrong_side, encoding="utf-8")
        response = post(client, "/settings/narration", provider="kokoro")
        assert response.status_code == 422
        text = words(response)
        assert "nothing was saved" in text and "mnp-story's, not production's" in text
        assert (workspace / "produce.yaml").read_text(encoding="utf-8") == wrong_side

    def test_a_file_that_does_not_read_is_never_overwritten(self, client, workspace) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        broken = chr(10).join(["tts:", "  provider: elevenlabs", "broken: [", ""])
        (workspace / "produce.yaml").write_text(broken, encoding="utf-8")
        response = post(client, "/settings/narration", provider="kokoro")
        assert response.status_code == 422
        text = words(response)
        assert "nothing was saved" in text and "could not be read" in text
        assert (workspace / "produce.yaml").read_text(encoding="utf-8") == broken

    def test_without_mnp_produce_there_is_nothing_to_choose(self, stories, workspace) -> None:
        app = create_app(load_settings(stories_root=stories, workspace=workspace))
        with TestClient(app, base_url=BASE) as c:
            page = c.get("/settings")
            assert "is not installed, so there is nothing to choose" in words(page)
            response = c.post("/settings/narration", data={"provider": "kokoro"}, headers=OWN)
            assert response.status_code == 409
        assert not (workspace / "produce.yaml").exists()


# -- Settings: images ----------------------------------------------------------------------


def images_panel(page) -> str:
    return page.text.split('id="images-h"')[1].split("</section>")[0]


class TestImagesSetting:
    def test_every_built_provider_is_offered_with_what_it_bills(self, client) -> None:
        page = client.get("/settings")
        panel = images_panel(page)
        radios = re.findall(r'type="radio" name="provider" value="(\w+)"', panel)
        assert radios == ["placeholder", "replicate", "fal", "comfyui", "manual"], (
            "novita is not"
        )
        assert re.search(r'value="placeholder" checked', panel), "mnp-produce's default"
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", panel)).split())
        assert "fal.ai (FLUX Kontext)" in text and "FAL_KEY not set" in text
        assert 'name="checkpoint"' in panel and 'name="base_url"' in panel

    def test_choosing_comfyui_writes_its_checkpoint(self, client, workspace, tmp_path) -> None:
        response = post(
            client,
            "/settings/images",
            provider="comfyui",
            checkpoint=" anime_sd15.safetensors ",
            base_url="http://127.0.0.1:8188",
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/settings?saved=images"
        data = yaml.safe_load((workspace / "produce.yaml").read_text(encoding="utf-8"))
        assert data["image"] == {
            "provider": "comfyui",
            "comfyui": {
                "checkpoint": "anime_sd15.safetensors",
                "base_url": "http://127.0.0.1:8188",
            },
        }
        assert any(a[0] == "config" for a in produce_calls(tmp_path))
        panel = images_panel(client.get("/settings?saved=images"))
        assert re.search(r'value="comfyui" checked', panel)
        assert 'value="anime_sd15.safetensors"' in panel

    def test_narration_and_images_keep_each_other(self, client, workspace) -> None:
        post(client, "/settings/narration", provider="kokoro", voice="bf_emma")
        post(client, "/settings/images", provider="fal")
        data = yaml.safe_load((workspace / "produce.yaml").read_text(encoding="utf-8"))
        assert data["tts"]["provider"] == "kokoro" and data["image"]["provider"] == "fal"
        assert "comfyui" not in data["image"], "an untouched field is not written"

    @pytest.mark.parametrize(
        "data",
        [
            {"provider": "novita"},
            {"provider": "azure"},
            {"provider": "comfyui", "checkpoint": "a" * 301},
            {"provider": "comfyui", "checkpoint": "one" + chr(10) + "two"},
        ],
    )
    def test_what_is_not_offered_is_refused(self, client, workspace, data) -> None:
        response = post(client, "/settings/images", **data)
        assert response.status_code == 422
        assert "nothing was saved" in words(response)
        assert not (workspace / "produce.yaml").exists()

    def test_an_address_mnp_produce_refuses_is_not_saved(self, client, workspace) -> None:
        response = post(client, "/settings/images", provider="comfyui", base_url="ftp://x")
        assert response.status_code == 422
        assert "mnp-produce refused it" in words(response)
        assert not (workspace / "produce.yaml").exists()


# -- Settings: video -----------------------------------------------------------------------


def video_panel(page) -> str:
    return page.text.split('id="video-h"')[1].split("</section>")[0]


class TestVideoSetting:
    def test_both_switches_are_offered_off_with_what_motion_costs(self, client) -> None:
        panel = video_panel(client.get("/settings"))
        assert 'name="burn_subs"' in panel and 'name="motion"' in panel
        assert " checked" not in panel, "both off by mnp-produce's defaults"
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", panel)).split())
        assert "about $0.10 a clip" in text
        assert "fal-ai/ltxv-13b-098-distilled/image-to-video" in text
        assert "Not ready" in text and "FAL_KEY not set" in text

    def test_ticking_both_writes_both(self, client, workspace, tmp_path) -> None:
        response = post(client, "/settings/video", sent="video", burn_subs="on", motion="on")
        assert response.status_code == 303
        assert response.headers["location"] == "/settings?saved=video"
        data = yaml.safe_load((workspace / "produce.yaml").read_text(encoding="utf-8"))
        assert data == {"chapters": {"burn_subs": True}, "motion": {"enabled": True}}
        assert any(a[0] == "config" for a in produce_calls(tmp_path))
        panel = video_panel(client.get("/settings?saved=video"))
        assert panel.count(" checked") == 2

    def test_an_unticked_box_is_off(self, client, workspace) -> None:
        post(client, "/settings/video", sent="video", burn_subs="on", motion="on")
        post(client, "/settings/video", sent="video", burn_subs="on")
        data = yaml.safe_load((workspace / "produce.yaml").read_text(encoding="utf-8"))
        assert data["chapters"]["burn_subs"] is True and data["motion"]["enabled"] is False

    def test_a_post_that_is_not_the_panels_changes_nothing(self, client, workspace) -> None:
        response = post(client, "/settings/video", motion="on")
        assert response.status_code == 422
        assert not (workspace / "produce.yaml").exists()

    def test_the_other_panels_keys_are_kept(self, client, workspace) -> None:
        post(client, "/settings/narration", provider="kokoro", voice="bf_emma")
        post(client, "/settings/video", sent="video", motion="on")
        data = yaml.safe_load((workspace / "produce.yaml").read_text(encoding="utf-8"))
        assert data["tts"]["provider"] == "kokoro" and data["motion"]["enabled"] is True


# -- Settings: one-click installs ----------------------------------------------------------


class TestInstallButtons:
    def test_a_provider_mnp_produce_can_install_offers_its_button(self, client) -> None:
        page = client.get("/settings")
        panel = images_panel(page)
        assert 'action="/settings/install"' in panel
        assert 'name="provider" value="comfyui"' in panel
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", panel)).split())
        assert "Install ComfyUI" in text and "about 6.8 GB" in text
        narration = page.text.split('id="narration-h"')[1].split("</section>")[0]
        assert "/settings/install" not in narration, "Kokoro's model is already here"

    def test_kokoro_without_its_model_offers_the_download(self, client, monkeypatch) -> None:
        monkeypatch.setenv("MNP_PRODUCE_STUB_NO_KOKORO_MODEL", "1")
        client.app.state.produce_cli.forget()
        narration = client.get("/settings").text.split('id="narration-h"')[1]
        narration = narration.split("</section>")[0]
        assert "Download Kokoro" in html.unescape(narration)
        assert 'name="provider" value="kokoro"' in narration

    def test_the_button_starts_the_install_as_a_job(self, client, tmp_path) -> None:
        response = post(client, "/settings/install", provider="comfyui")
        assert response.status_code == 303
        run_id = response.headers["location"].rsplit("/", 1)[1]
        job = finished(client, run_id)
        assert job["status"] == "succeeded" and job["command"] == "comfyui-install"
        argv = [a for a in produce_calls(tmp_path) if a[0] == "comfyui-install"]
        assert argv and "--log-json" in argv[0]
        page = client.get(f"/runs/{run_id}")
        text = words(page)
        assert "mnp-produce comfyui-install" in text
        assert "Downloading ComfyUI" in text and "Back to Settings" in text

    def test_a_second_click_opens_the_install_running(self, client, monkeypatch) -> None:
        monkeypatch.setenv("MNP_PRODUCE_STUB_DELAY", "3")
        first = post(client, "/settings/install", provider="comfyui")
        run_id = first.headers["location"].rsplit("/", 1)[1]
        second = post(client, "/settings/install", provider="comfyui")
        assert second.headers["location"] == f"/runs/{run_id}"
        assert "follow it" in words(client.get("/settings"))
        finished(client, run_id)

    @pytest.mark.parametrize("provider", ["kokoro", "placeholder", "azure", ""])
    def test_nothing_to_install_starts_nothing(self, client, tmp_path, provider) -> None:
        response = post(client, "/settings/install", provider=provider)
        assert response.status_code == 422
        assert "nothing was started" in words(response)
        assert not [a for a in produce_calls(tmp_path) if a[0].endswith("-install")]

    def test_an_install_is_never_resumed_as_a_story_run(self, client) -> None:
        response = post(client, "/settings/install", provider="comfyui")
        run_id = response.headers["location"].rsplit("/", 1)[1]
        finished(client, run_id)
        again = post(client, f"/runs/{run_id}/resume")
        assert again.status_code == 409
        assert "started again from the Settings screen" in words(again)

    def test_without_mnp_produce_nothing_is_started(self, stories, workspace) -> None:
        app = create_app(load_settings(stories_root=stories, workspace=workspace))
        with TestClient(app, base_url=BASE) as c:
            response = c.post("/settings/install", data={"provider": "comfyui"}, headers=OWN)
            assert response.status_code == 409


# -- Produce: review and start ------------------------------------------------------------


class TestProduceScreen:
    def test_a_ready_bundle_offers_a_review(self, client, stories, workspace) -> None:
        solo(stories)
        page = client.get("/produce")
        assert page.status_code == 200
        assert 'href="/produce/review?story=solo"' in page.text
        assert "narration by mnp-produce's default provider" in words(page)
        post(client, "/settings/narration", provider="kokoro", voice="af_heart")
        assert "narration by kokoro" in words(client.get("/produce"))

    def test_the_review_is_the_dry_run_and_writes_nothing(
        self, client, stories, tmp_path
    ) -> None:
        solo(stories)
        post(client, "/settings/narration", provider="kokoro", voice="af_heart")
        before = sorted(p.as_posix() for p in tmp_path.rglob("*") if "ws" not in p.parts)
        page = client.get("/produce/review?story=solo")
        assert page.status_code == 200, page.text
        text = words(page)
        assert "Produce" in text and "Checks" in text and "kokoro" in text
        assert "nothing is billed" in text
        assert 'name="digest"' in page.text and 'name="confirm"' in page.text
        calls = [a for a in produce_calls(tmp_path) if a[0] == "run"]
        assert calls and "--dry-run" in calls[-1] and "--config" in calls[-1]
        after = sorted(
            p.as_posix()
            for p in tmp_path.rglob("*")
            if "ws" not in p.parts and p.name != "produce_invocations.jsonl"
        )
        assert [p for p in after if p not in before] == []

    def test_a_bare_review_goes_back_and_a_non_bundle_is_404(self, client, stories) -> None:
        assert client.get("/produce/review", follow_redirects=False).status_code == 303
        (stories / "empty").mkdir()
        assert client.get("/produce/review?story=empty").status_code == 404
        assert client.get("/produce/review?story=../outside").status_code == 404

    def _review(self, client, rel="solo") -> dict:
        page = client.get(f"/produce/review?story={rel}")
        assert page.status_code == 200, page.text
        fields = dict(
            re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', page.text)
        )
        return {k: html.unescape(v) for k, v in fields.items()}

    def test_a_production_waiting_for_images_says_what_to_do(
        self, client, stories, monkeypatch
    ) -> None:
        """The `manual` image provider: the run stops, nothing spent, with a
        list of images to make; the Run screen says so and where it is."""
        monkeypatch.setenv("MNP_PRODUCE_STUB_WAITING", "1")
        solo(stories)
        post(client, "/settings/narration", provider="kokoro", voice="af_heart")
        response = post(client, "/produce/start", confirm="on", **self._review(client))
        run_id = response.headers["location"].rsplit("/", 1)[1]
        assert finished(client, run_id)["status"] == "succeeded"
        text = words(client.get(f"/runs/{run_id}"))
        assert "Waiting for 28 image(s)" in text and "REQUESTS.md" in text
        assert "Nothing was spent" in text

    def test_a_free_production_starts_with_the_pinned_settings(
        self, client, stories, workspace, tmp_path
    ) -> None:
        solo(stories)
        post(client, "/settings/narration", provider="kokoro", voice="af_heart")
        fields = self._review(client)
        response = post(client, "/produce/start", confirm="on", **fields)
        assert response.status_code == 303, response.text
        run_id = response.headers["location"].rsplit("/", 1)[1]
        job = finished(client, run_id)
        assert job["status"] == "succeeded", job
        assert job["command"] == "produce"
        argv = json.loads((workspace / "runs" / run_id / "argv.json").read_text())["argv"]
        assert argv[0].endswith("python.exe") or "python" in argv[0]
        assert argv[1].endswith("stub_mnp_produce.py")
        args = argv[2:]
        assert args[0] == "run" and "--log-json" in args and "--yes" not in args
        pin = Path(args[args.index("--config") + 1])
        assert pin.parent == workspace / "configs" and pin.name.startswith("produce-")
        assert args[args.index("-o") + 1] == fields["project"]
        page = client.get(f"/runs/{run_id}")
        assert page.status_code == 200
        text = words(page)
        assert "mnp-produce run" in text and "mnp-story produce" not in text
        assert "Narration" in text and "Chapter renders" in text

    def test_a_paid_production_needs_a_ceiling_then_gets_yes(
        self, client, stories, workspace, monkeypatch
    ) -> None:
        monkeypatch.setenv("MNP_PRODUCE_STUB_PAID", "1")
        solo(stories)
        fields = self._review(client)
        page = client.get("/produce/review?story=solo")
        assert "Spend about $1.50" in words(page)
        refused = post(client, "/produce/start", confirm="on", **fields)
        assert refused.status_code == 422
        assert "needs a ceiling" in words(refused)
        response = post(client, "/produce/start", confirm="on", max_cost="3", **fields)
        assert response.status_code == 303, response.text
        run_id = response.headers["location"].rsplit("/", 1)[1]
        finished(client, run_id)
        args = json.loads((workspace / "runs" / run_id / "argv.json").read_text())["argv"]
        assert "--yes" in args
        assert args[args.index("--max-cost") + 1] == "3"

    def test_unconfirmed_nothing_starts(self, client, stories, workspace) -> None:
        solo(stories)
        post(client, "/settings/narration", provider="kokoro", voice="af_heart")
        fields = self._review(client)
        response = post(client, "/produce/start", **fields)
        assert response.status_code == 422
        assert "Tick the confirmation" in words(response)
        assert not (workspace / "runs").exists() or not list((workspace / "runs").iterdir())

    def test_a_change_since_the_review_gets_a_fresh_review(self, client, stories, workspace):
        solo(stories)
        post(client, "/settings/narration", provider="kokoro", voice="af_heart")
        fields = self._review(client)
        post(client, "/settings/narration", provider="kokoro", voice="am_adam")
        response = post(client, "/produce/start", confirm="on", **fields)
        assert response.status_code == 409
        assert "changed since the review" in words(response)

    def test_a_failing_check_cannot_start(self, client, stories) -> None:
        solo(stories)
        page = client.get("/produce/review?story=solo")
        assert "cannot start" in words(page), "ElevenLabs with no key fails its check"
        assert 'name="confirm"' not in page.text

    def test_a_failed_production_offers_a_resume_of_its_project(
        self, client, stories, workspace, monkeypatch
    ) -> None:
        solo(stories)
        post(client, "/settings/narration", provider="kokoro", voice="af_heart")
        monkeypatch.setenv("MNP_PRODUCE_STUB_FAIL", "1")
        fields = self._review(client)
        response = post(client, "/produce/start", confirm="on", **fields)
        run_id = response.headers["location"].rsplit("/", 1)[1]
        job = finished(client, run_id)
        assert job["status"] == "failed"
        page = client.get(f"/runs/{run_id}")
        link = re.search(r'href="(/produce/review\?story=solo&amp;project=[^"]+)"', page.text)
        assert link, words(page)
        refused = post(client, f"/runs/{run_id}/resume")
        assert refused.status_code == 409
        assert "from the Produce screen" in words(refused)
        monkeypatch.delenv("MNP_PRODUCE_STUB_FAIL")
        review = client.get(html.unescape(link.group(1)))
        assert "continues this production" in words(review)
        fields = dict(
            re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', review.text)
        )
        fields = {k: html.unescape(v) for k, v in fields.items()}
        again = post(client, "/produce/start", confirm="on", **fields)
        assert again.status_code == 303
        second = again.headers["location"].rsplit("/", 1)[1]
        assert finished(client, second)["status"] == "succeeded"
        args = json.loads((workspace / "runs" / second / "argv.json").read_text())["argv"]
        assert "--resume" in args
