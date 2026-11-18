"""Production, offline: no ComfyUI, no GPU, no Kokoro model. FFmpeg is used
for real where present (`media` tests skip without it)."""

from __future__ import annotations

import json
import shutil
import struct
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from helpers import plan_reply
from PIL import Image

from mcg_content import plan as planning
from mcg_content import sourcing
from mcg_content.llm import LLMSession
from mcg_core import text
from mcg_core.batchdir import BatchDir
from mcg_core.history import History
from mcg_core.infra.errors import GateError, ProviderError
from mcg_core.models.piece import list_pieces, read_piece
from mcg_core.models.results import AudioResult
from mcg_core.styles import load_styles
from mcg_produce import reel as reel_mod
from mcg_produce.assets import AssetCache
from mcg_produce.comfyui import client as client_mod
from mcg_produce.comfyui.workflows import load_workflows, missing_models
from mcg_produce.images import gradient, image_path, image_slots
from mcg_produce.post import render_post
from mcg_produce.runner import produce
from mcg_produce.tts import speech_text
from mcg_produce.typography import contrast, draw_text_layer, luminance

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
QUOTE = "Discipline is choosing what you want most over what you want now."


# -- workflows ----------------------------------------------------------------


def test_packaged_workflows_bind_and_force_websocket_output():
    workflows = load_workflows()
    assert {"zimage_turbo", "sd15"} <= set(workflows)
    wf = workflows["zimage_turbo"]
    graph = wf.build(prompt="a hill", negative="text", seed=7, width=912, height=1136)
    assert graph["27"]["inputs"]["text"] == "a hill"
    assert graph["3"]["inputs"]["seed"] == 7
    assert graph["13"]["inputs"]["width"] == 912
    assert graph[wf.output_node]["class_type"] == "SaveImageWebsocket"
    assert wf.graph["27"]["inputs"]["text"] == ""  # the template is never mutated


def test_user_workflow_with_save_image_output_becomes_websocket(tmp_path):
    folder = tmp_path / "config" / "workflows"
    folder.mkdir(parents=True)
    (folder / "mine.api.json").write_text(
        json.dumps(
            {
                "1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
                "2": {"class_type": "EmptyLatentImage", "inputs": {"width": 1, "height": 1}},
                "3": {"class_type": "KSampler", "inputs": {"seed": 0}},
                "9": {
                    "class_type": "SaveImage",
                    "inputs": {"images": ["8", 0], "filename_prefix": "x"},
                },
            }
        )
    )
    (folder / "mine.yaml").write_text(
        "id: mine\ntemplate: mine.api.json\nbind:\n"
        "  prompt: {node: '1', input: text}\n  seed: {node: '3', input: seed}\n"
        "  width: {node: '2', input: width}\n  height: {node: '2', input: height}\n"
        "output_node: '9'\nmodels: [checkpoints/nope.safetensors]\n"
    )
    wf = load_workflows()["mine"]
    graph = wf.build(prompt="p", negative="", seed=1, width=64, height=64)
    assert graph["9"] == {"class_type": "SaveImageWebsocket", "inputs": {"images": ["8", 0]}}
    assert missing_models(wf, tmp_path) == [
        tmp_path / "ComfyUI" / "models" / "checkpoints/nope.safetensors"
    ]


def test_render_size_keeps_aspect_under_the_pixel_cap():
    wf = load_workflows()["zimage_turbo"]
    w, h = wf.render_size(1080, 1920, 1_048_576)
    assert w % 16 == 0 and h % 16 == 0
    assert w * h <= 1_048_576
    assert abs(w / h - 1080 / 1920) < 0.02


# -- the websocket protocol ---------------------------------------------------


class FakeSocket:
    def __init__(self, frames):
        self.frames = list(frames)

    def recv(self):
        return self.frames.pop(0)

    def close(self):
        pass


def _png_frame(payload: bytes) -> bytes:
    return struct.pack(">II", 1, 2) + payload


def test_receive_takes_only_the_output_nodes_image():
    client = client_mod.ComfyUIClient("http://127.0.0.1:1")
    msg = lambda kind, **data: json.dumps({"type": kind, "data": data})  # noqa: E731
    frames = [
        msg("executing", node="3", prompt_id="p"),
        _png_frame(b"preview"),
        msg("executing", node="9", prompt_id="p"),
        _png_frame(b"final"),
        msg("executing", node=None, prompt_id="p"),
    ]
    assert client._receive(FakeSocket(frames), "p", "9") == b"final"


def test_receive_maps_out_of_memory():
    client = client_mod.ComfyUIClient("http://127.0.0.1:1")
    frames = [
        json.dumps(
            {
                "type": "execution_error",
                "data": {
                    "prompt_id": "p",
                    "node_type": "KSampler",
                    "exception_message": "CUDA out of memory. Tried to allocate",
                },
            }
        )
    ]
    with pytest.raises(client_mod.OutOfMemory):
        client._receive(FakeSocket(frames), "p", "9")


def test_receive_without_an_image_is_a_bad_response():
    client = client_mod.ComfyUIClient("http://127.0.0.1:1")
    frames = [json.dumps({"type": "executing", "data": {"node": None, "prompt_id": "p"}})]
    with pytest.raises(ProviderError):
        client._receive(FakeSocket(frames), "p", "9")


# -- typography ---------------------------------------------------------------


def test_contrast_math():
    white = float(luminance(np.array([[[255, 255, 255]]], dtype=np.uint8))[0, 0])
    black = float(luminance(np.array([[[0, 0, 0]]], dtype=np.uint8))[0, 0])
    assert round(contrast(white, black), 1) == 21.0


def test_scrim_is_added_until_white_text_reads_on_a_bright_image(config):
    from mcg_core import layout

    style = load_styles()["lone_figure_landscape"]
    background = Image.new("RGB", (1080, 1350), (235, 225, 200))
    box = layout.post_text_box((1080, 1350))
    fitted = layout.fit_text(
        QUOTE, layout.font_path(config, "quote"), box.w, box.h, max_px=96, min_px=44
    )
    _, report = draw_text_layer(
        (1080, 1350), box, fitted, style=style, config=config, background=background
    )
    assert report.contrast >= 4.5
    assert report.scrim_opacity > 0 or report.flipped


def test_speech_text_changes_a_copy_only():
    assert speech_text("Work & rest — 100% 🔥") == "Work and rest, 100 percent"


# -- a batch, produced with fakes ---------------------------------------------


class FakeVoice:
    """Writes a modulated tone as long as the words would take at 150 wpm."""

    def __init__(self, config):
        self.config = config
        self.calls = []

    def speak(self, text_, out, *, voice=None, speed=None, pad=True):
        self.calls.append((text_, speed))
        seconds = text.word_count(text_) / 150 * 60 / (speed or 1) + 0.45
        rate = 24000
        out.parent.mkdir(parents=True, exist_ok=True)
        t = np.arange(int(rate * seconds)) / rate
        tone = 0.2 * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
        sf.write(str(out), tone.astype(np.float32), rate)
        return AudioResult(out, seconds, out.stat().st_size, 0)


class FakeRenderer:
    """Draws gradients for every slot; never touches ComfyUI."""

    def __init__(self, config, styles):
        self.config, self.styles = config, styles
        self.timings, self.server_state, self.closed = [], "", False

    def draw(self, piece, piece_dir, slot, cache, *, force=False):
        out = image_path(piece_dir, slot.slot)
        out.parent.mkdir(parents=True, exist_ok=True)
        gradient(slot.size, ["#334455", "#99AABB"], slot.seed).save(out)
        return out

    def close(self):
        self.closed = True


def planned_batch(
    tmp_path, config, fake_provider, *, formats=("post", "reel"), framing="light"
):
    batch, _ = sourcing.provide(
        tmp_path / "b",
        [sourcing.split_attribution(QUOTE + " — Someone Wise")],
        config=config,
        formats=list(formats),
        framing=framing,
    )
    session = LLMSession(
        provider=fake_provider([plan_reply(framing=framing, formats=formats)]),
        model="m",
        backend="fake",
        usage_file=None,
    )
    planning.plan_batch(
        batch, config=config, styles=load_styles(), session=session, forced_style="stoic_marble"
    )
    return batch


def test_image_slots_cover_every_subject(tmp_path, config, fake_provider):
    batch = planned_batch(tmp_path, config, fake_provider)
    piece = read_piece(list_pieces(batch.path)[0])
    slots = [s.slot for s in image_slots(piece, config)]
    assert slots[0] == "post.1"
    assert all(s.startswith("reel.b") for s in slots[1:])
    assert "reel.b4" not in slots  # the CTA reuses the image before it


def test_post_renders_with_text_inside_the_square(tmp_path, config, fake_provider):
    batch = planned_batch(tmp_path, config, fake_provider, formats=("post",))
    path = list_pieces(batch.path)[0]
    piece = read_piece(path)
    renderer = FakeRenderer(config, load_styles())
    for slot in image_slots(piece, config):
        renderer.draw(piece, path.parent, slot, AssetCache(path.parent))
    slides = render_post(piece, path.parent, load_styles()["stoic_marble"], config)
    image = Image.open(slides[0].path)
    assert image.size == (1080, 1350)
    assert slides[0].report.contrast >= 4.5
    assert " ".join(slides[0].report.lines) == QUOTE


def test_timeline_and_cap(tmp_path, config, fake_provider):
    batch = planned_batch(tmp_path, config, fake_provider, formats=("reel",))
    path = list_pieces(batch.path)[0]
    piece = read_piece(path)
    voice = FakeVoice(config)
    timings, total, speed, hold = reel_mod.fit_under_cap(
        piece, path.parent, voice, config, AssetCache(path.parent)
    )
    assert speed == config.tts.speed and hold == config.reel.end_hold_s
    assert timings[0].start_s == 0
    assert timings[1].start_s == pytest.approx(timings[0].dur_s)
    assert total == pytest.approx(sum(t.dur_s for t in timings) + hold)

    # A reel that cannot get under the cap even sped up fails, never exports.
    piece.reel.beats[0].vo = "word " * 200
    with pytest.raises(GateError, match="cap"):
        reel_mod.fit_under_cap(piece, path.parent, voice, config, AssetCache(path.parent))


def test_cap_tightens_then_speeds_up(tmp_path, config, fake_provider):
    batch = planned_batch(tmp_path, config, fake_provider, formats=("reel",))
    path = list_pieces(batch.path)[0]
    piece = read_piece(path)
    piece.reel.beats[0].vo = "word " * 128  # ~52 s at 150 wpm: over 59 with the rest
    voice = FakeVoice(config)
    _, total, speed, hold = reel_mod.fit_under_cap(
        piece, path.parent, voice, config, AssetCache(path.parent)
    )
    assert total <= config.reel.max_s
    assert hold == reel_mod.TIGHT_END_HOLD_S
    assert speed > config.tts.speed


@pytest.mark.media
@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg")
def test_produce_a_batch_end_to_end(tmp_path, config, fake_provider):
    batch = planned_batch(tmp_path, config, fake_provider)
    lines = []
    produced = produce(
        BatchDir(batch.path),
        config=config,
        styles=load_styles(),
        progress=lines.append,
        renderer=FakeRenderer(config, load_styles()),
        voice=FakeVoice(config),
    )
    outcome = produced.pieces[0]
    assert outcome.status == "done", outcome.reason
    export = Path(outcome.export)
    names = sorted(p.name for p in export.iterdir())
    assert names == [
        "alt_text.txt",
        "caption_post.txt",
        "caption_reel.txt",
        "captions.srt",
        "post_01.jpg",
        "reel.mp4",
        "reel_cover.jpg",
    ]
    assert outcome.reel_s < 60
    assert "#discipline" in (export / "caption_reel.txt").read_text()
    entries = History("history.jsonl").entries()
    assert [e.piece_id for e in entries] == [outcome.piece_id]

    # A second run redraws nothing and adds no second history entry.
    produce(
        BatchDir(batch.path),
        config=config,
        styles=load_styles(),
        progress=lines.append,
        renderer=FakeRenderer(config, load_styles()),
        voice=FakeVoice(config),
    )
    assert len(History("history.jsonl").entries()) == 1
    summary = json.loads((batch.path / "run_summary.json").read_text())
    assert summary["pieces"][0]["status"] == "done"


def test_a_piece_failing_its_gates_is_skipped_not_fatal(tmp_path, config, fake_provider):
    batch = planned_batch(tmp_path, config, fake_provider, formats=("post",))
    path = list_pieces(batch.path)[0]
    raw = json.loads(path.read_text())
    raw["post"]["slides"][0]["text"] = "Discipline is choosing."
    path.write_text(json.dumps(raw))
    produced = produce(
        BatchDir(batch.path),
        config=config,
        styles=load_styles(),
        progress=lambda _: None,
        renderer=FakeRenderer(config, load_styles()),
        voice=FakeVoice(config),
    )
    assert produced.pieces[0].status == "skipped"
    assert (
        "verbatim" in produced.pieces[0].reason or "locked quote" in produced.pieces[0].reason
    )
