"""Stage 2, narration (PRD 7): text preparation, the ElevenLabs request and
its errors over a mock transport, the narrator's skips, context, validation,
quota and budget rules over a fake provider, and one real Kokoro synthesis
where its model is downloaded. Nothing here reaches the network."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from tests.conftest import make_script
from tests.test_web_edit import stamp_bundle

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    BudgetExceededError,
    ProviderAuthError,
    ProviderError,
    ProviderQuotaExceeded,
    ProviderRateLimit,
    ProviderServerError,
)
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.results import AudioResult
from mnp_produce import tts as tts_module
from mnp_produce.bundle_reader import read_bundle
from mnp_produce.config import load_config
from mnp_produce.media.probe import Tools
from mnp_produce.project import Layout
from mnp_produce.providers.tts import elevenlabs
from mnp_produce.providers.tts.kokoro import default_model_dir, missing_files
from mnp_produce.state import fresh_chapters
from mnp_produce.tts import Narrator, check_clip, chunks, speakable

FAST = RetryConfig(max_attempts=3, initial_wait_s=0, max_wait_s=0, jitter_s=0)
TOOLS = Tools(ffmpeg="ffmpeg", ffprobe="ffprobe", version="test")


# -- text --------------------------------------------------------------------------------


class TestText:
    def test_speakable(self) -> None:
        lq, rq, dash, dots, nbsp = (chr(c) for c in (0x201C, 0x201D, 0x2014, 0x2026, 0xA0))
        emoji = chr(0x1F600)
        text = f"{lq}Run,{rq} she said {dash} and then{dots} {emoji}  gone{nbsp}now"
        assert speakable(text) == '"Run," she said - and then... gone now'

    def test_long_narration_is_cut_on_sentences(self) -> None:
        sentence = "The tide came in over the old sea wall and nobody moved. "
        text = sentence * 60
        pieces = chunks(text.strip(), 500)
        assert all(len(p) <= 500 for p in pieces)
        assert all(p.endswith(".") for p in pieces)
        assert " ".join(pieces) == text.strip()
        assert chunks("short", 500) == ["short"]

    def test_a_clip_is_checked(self, tmp_path) -> None:
        path = tmp_path / "a.mp3"
        path.write_bytes(b"x" * 10)
        words = "one two three four five six seven eight nine ten"
        check_clip(AudioResult(path, 4.0, 10, 0), words)  # 150 wpm
        with pytest.raises(Exception, match="too short"):
            check_clip(AudioResult(path, 0.2, 10, 0), "hi")
        with pytest.raises(Exception, match="words a minute"):
            check_clip(AudioResult(path, 0.5, 10, 0), words)  # 1200 wpm
        with pytest.raises(Exception, match="no audio"):
            check_clip(AudioResult(tmp_path / "none.mp3", 4.0, 0, 0), words)


# -- ElevenLabs over a mock transport -------------------------------------------------------


def provider_with(handler, monkeypatch, **config_flags) -> elevenlabs.ElevenLabsProvider:
    monkeypatch.setattr(
        elevenlabs, "probe", lambda tools, path: type("I", (), {"duration_s": 3.5})()
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = load_config(flags=config_flags)
    return elevenlabs.ElevenLabsProvider(
        api_key="k-secret", voice="voice123", config=cfg, tools=TOOLS, client=client
    )


class TestElevenLabs:
    def test_the_request_is_the_prds(self, tmp_path, monkeypatch) -> None:
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["headers"] = dict(request.headers)
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, content=b"ID3mp3", headers={"character-cost": "42"})

        provider = provider_with(handler, monkeypatch)
        result = provider.synthesize("Hello there.", tmp_path / "a.mp3", "Before.", "After.")
        assert seen["url"].startswith(
            "https://api.elevenlabs.io/v1/text-to-speech/voice123?output_format=mp3_44100_128"
        )
        assert seen["headers"]["xi-api-key"] == "k-secret"
        assert seen["headers"]["accept"] == "audio/mpeg"
        body = seen["body"]
        assert body["text"] == "Hello there."
        assert body["model_id"] == "eleven_multilingual_v2"
        assert body["previous_text"] == "Before." and body["next_text"] == "After."
        assert body["voice_settings"]["stability"] == 0.5
        assert (tmp_path / "a.mp3").read_bytes() == b"ID3mp3"
        assert result.chars_billed == 42
        assert result.cost_usd == pytest.approx(42 / 1000 * 0.20)
        assert not list(tmp_path.glob("*.part")) and len(list(tmp_path.iterdir())) == 1

    def test_no_context_when_switched_off(self, tmp_path, monkeypatch) -> None:
        bodies = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, content=b"x")

        provider = provider_with(handler, monkeypatch, no_tts_context=True)
        provider.synthesize("Hi.", tmp_path / "a.mp3", "Before.", "After.")
        assert "previous_text" not in bodies[0] and "next_text" not in bodies[0]

    @pytest.mark.parametrize(
        ("status", "detail", "expected"),
        [
            (401, {"status": "invalid_api_key"}, ProviderAuthError),
            (403, {"status": "forbidden"}, ProviderAuthError),
            (402, {"status": "payment_required"}, ProviderQuotaExceeded),
            (401, {"status": "quota_exceeded"}, ProviderQuotaExceeded),
            (429, {"status": "too_many_requests"}, ProviderRateLimit),
            (503, {"status": "unavailable"}, ProviderServerError),
            (400, {"status": "bad_text"}, ProviderError),
        ],
    )
    def test_errors_map_onto_the_retry_policy(
        self, tmp_path, monkeypatch, status, detail, expected
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={"detail": detail}, headers={"retry-after": "7"})

        provider = provider_with(handler, monkeypatch)
        with pytest.raises(expected) as caught:
            provider.synthesize("Hi.", tmp_path / "a.mp3", None, None)
        assert type(caught.value) is expected
        assert caught.value.usage is not None and caught.value.usage.cost_usd == 0
        if expected is ProviderRateLimit:
            assert caught.value.retry_after_s == 7.0
        assert not (tmp_path / "a.mp3").exists()

    def test_the_key_is_never_in_an_error(self, tmp_path, monkeypatch) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"detail": "bad key"})

        provider = provider_with(handler, monkeypatch)
        with pytest.raises(ProviderAuthError) as caught:
            provider.synthesize("Hi.", tmp_path / "a.mp3", None, None)
        assert "k-secret" not in str(caught.value)

    def test_remaining_quota(self, monkeypatch) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/user/subscription"
            return httpx.Response(
                200, json={"character_limit": 100_000, "character_count": 30_500}
            )

        assert provider_with(handler, monkeypatch).remaining_quota_chars() == 69_500

    def test_an_unreadable_quota_is_none(self, monkeypatch) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="oops")

        assert provider_with(handler, monkeypatch).remaining_quota_chars() is None


# -- the narrator, over a fake provider -----------------------------------------------------


@dataclass
class FakeTTS:
    """Writes a few bytes and reports a duration implying 150 wpm."""

    name: str = "fake"
    takes_context: bool = True
    max_workers: int = 2
    quota: int | None = None
    #: Keyed by the clip's file stem (`scene_0001`): the fixture's scenes share
    #: one narration, so the text cannot tell them apart.
    fail: dict[str, list[Exception]] = field(default_factory=dict)
    durations: dict[str, list[float]] = field(default_factory=dict)
    calls: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    def synthesize(self, text, out_path, prev_text, next_text) -> AudioResult:
        self.calls.append((out_path.stem, prev_text, next_text))
        queued = self.fail.get(out_path.stem)
        if queued:
            raise queued.pop(0)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"mp3")
        seconds = len(text.split()) / 150 * 60
        override = self.durations.get(out_path.stem)
        if override:
            seconds = override.pop(0)
        return AudioResult(out_path, seconds, 3, len(text), cost_usd=len(text) / 1000 * 0.2)

    def remaining_quota_chars(self):
        return self.quota


@pytest.fixture
def setup(tmp_path):
    bundle = read_bundle(stamp_bundle(tmp_path / "stories" / "tale", make_script()))
    layout = Layout(tmp_path / "project")
    for directory in layout.directories():
        directory.mkdir(parents=True, exist_ok=True)
    return bundle, layout, fresh_chapters(bundle.script)


def narrator(setup, provider, costs=None, **flags) -> Narrator:
    bundle, layout, _ = setup
    return Narrator(
        provider,
        tools=TOOLS,
        layout=layout,
        script=bundle.script,
        manifest=bundle.manifest,
        config=load_config(flags=flags),
        costs=costs or CostTracker(),
        retry=FAST,
    )


class TestNarrator:
    def test_every_scene_is_spoken_and_recorded(self, setup) -> None:
        bundle, layout, states = setup
        fake = FakeTTS()
        costs = CostTracker()
        result = narrator(setup, fake, costs).run(list(bundle.script.chapters), states)
        scenes = bundle.script.scenes
        assert result.spoken == len(scenes) and not result.failed
        first = scenes[0]
        audio = states["ch_01"].scenes[first.scene_id].audio
        assert audio.status == "done"
        assert audio.source_hash == bundle.manifest.hashes.audio[first.scene_id]
        assert audio.meta["duration_s"] > 0
        assert layout.chapter_state("ch_01").is_file()
        assert costs.total_usd == pytest.approx(
            sum(len(speakable(s.narration)) for s in scenes) / 1000 * 0.2
        )

    def test_context_crosses_chapter_boundaries(self, setup) -> None:
        bundle, _, states = setup
        fake = FakeTTS(max_workers=1)
        narrator(setup, fake).run(list(bundle.script.chapters), states)
        last_of_one = bundle.script.chapters[0].scenes[-1]
        first_of_two = bundle.script.chapters[1].scenes[0]
        call = next(c for c in fake.calls if c[0] == f"scene_{first_of_two.scene_id}")
        assert call[1] == speakable(last_of_one.narration)
        assert fake.calls[0][1] is None, "the story's first scene has nothing before it"

    def test_a_current_scene_is_skipped_and_an_edited_one_spoken_again(self, setup) -> None:
        bundle, _, states = setup
        chapters = list(bundle.script.chapters)
        narrator(setup, FakeTTS()).run(chapters, states)
        again = FakeTTS()
        result = narrator(setup, again).run(chapters, states)
        assert result.spoken == 0 and result.skipped == len(bundle.script.scenes)
        first = bundle.script.scenes[0].scene_id
        states["ch_01"].scenes[first].audio.source_hash = "sha256:an-older-narration"
        result = narrator(setup, FakeTTS()).run(chapters, states)
        assert result.spoken == 1

    def test_a_bad_clip_is_made_again_then_failed(self, setup) -> None:
        bundle, _, states = setup
        scene = bundle.script.scenes[0]
        key = f"scene_{scene.scene_id}"
        fake = FakeTTS(durations={key: [0.1, 0.1, 0.1, 0.1, 0.1]})
        result = narrator(setup, fake).run([bundle.script.chapters[0]], states)
        assert result.failed == [scene.scene_id]
        audio = states["ch_01"].scenes[scene.scene_id].audio
        assert audio.status == "failed" and "too short" in audio.error
        recovered = FakeTTS(durations={key: [0.1]})
        assert narrator(setup, recovered).run([bundle.script.chapters[0]], states).spoken == 1

    def test_a_provider_failure_is_booked_and_the_chapter_goes_on(self, setup) -> None:
        bundle, _, states = setup
        scene = bundle.script.scenes[1]
        key = f"scene_{scene.scene_id}"
        fake = FakeTTS(fail={key: [ProviderError("refused")]})
        costs = CostTracker()
        result = narrator(setup, fake, costs).run([bundle.script.chapters[0]], states)
        assert result.failed == [scene.scene_id]
        assert result.spoken == len(bundle.script.chapters[0].scenes) - 1
        assert costs.failed_calls == 1

    def test_a_rate_limit_backs_the_pool_off_and_is_retried(self, setup) -> None:
        bundle, _, states = setup
        scene = bundle.script.scenes[0]
        key = f"scene_{scene.scene_id}"
        fake = FakeTTS(fail={key: [ProviderRateLimit("slow down", retry_after_s=0.01)]})
        n = narrator(setup, fake)
        result = n.run([bundle.script.chapters[0]], states)
        assert not result.failed
        assert n.pool._until > 0

    def test_too_little_quota_refuses_before_the_first_call(self, setup) -> None:
        bundle, _, states = setup
        fake = FakeTTS(quota=10)
        with pytest.raises(ProviderQuotaExceeded, match="characters left"):
            narrator(setup, fake).run(list(bundle.script.chapters), states)
        assert fake.calls == []

    def test_the_ceiling_stops_at_a_chapter_boundary(self, setup) -> None:
        bundle, _, states = setup
        costs = CostTracker(max_usd=0.001)
        with pytest.raises(BudgetExceededError, match="before ch_02"):
            narrator(setup, FakeTTS(), costs).run(list(bundle.script.chapters), states)
        assert all(s.audio.status == "done" for s in states["ch_01"].scenes.values())
        assert all(s.audio.status == "pending" for s in states["ch_02"].scenes.values())

    def test_selected_scenes_only(self, setup) -> None:
        bundle, _, states = setup
        wanted = {bundle.script.scenes[0].scene_id}
        result = narrator(setup, FakeTTS()).run(
            list(bundle.script.chapters), states, scenes=wanted
        )
        assert result.spoken == 1


# -- Kokoro, for real ------------------------------------------------------------------------


def _kokoro_on_this_machine() -> Path:
    """Where this machine keeps Kokoro's model: the user cache, or the shared
    local AI folder the repository's `.env` names (`MNP_LOCAL_AI_DIR`), read
    here rather than loaded so no test sees it in the environment."""
    env = Path(__file__).resolve().parents[1] / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("MNP_LOCAL_AI_DIR="):
                shared = Path(line.split("=", 1)[1].strip().strip('"')) / "kokoro"
                if not missing_files(shared):
                    return shared
    return default_model_dir()


KOKORO_DIR = _kokoro_on_this_machine()
KOKORO_READY = not missing_files(KOKORO_DIR)


@pytest.mark.media
@pytest.mark.skipif(not KOKORO_READY, reason="Kokoro's model is not downloaded")
def test_kokoro_speaks(tmp_path) -> None:
    from mnp_produce.media.probe import find_tools
    from mnp_produce.providers.tts.base import get_tts_provider

    cfg = tmp_path / "k.yaml"
    cfg.write_text(
        f"tts: {{kokoro: {{model_dir: '{KOKORO_DIR.as_posix()}'}}}}\n", encoding="utf-8"
    )
    provider = get_tts_provider("kokoro", config=load_config(cfg), tools=find_tools())
    assert "af_heart" in provider.voices()
    text = "The lanterns along the quay went out one by one, and the harbour held its breath."
    result = provider.synthesize(text, tmp_path / "k.mp3", None, None)
    check_clip(result, text)
    assert 2.0 < result.duration_s < 12.0 and result.cost_usd == 0


def test_kokoro_without_its_model_says_how_to_get_it(tmp_path) -> None:
    from mnp_core.infra.errors import ConfigError
    from mnp_produce.providers.tts.base import get_tts_provider

    cfg = load_config()
    cfg.tts.kokoro.model_dir = str(tmp_path / "empty")
    with pytest.raises(ConfigError, match="kokoro-download"):
        get_tts_provider("kokoro", config=cfg, tools=TOOLS)


def test_tts_module_names_its_stage() -> None:
    assert tts_module.STAGE == "tts"
    assert isinstance(Path(), Path)
