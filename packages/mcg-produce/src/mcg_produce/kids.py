"""Render a narrated story-driven cartoon on the CPU."""

import json
import math
import subprocess
import sys
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf

from mcg_core.config import load_config
from mcg_produce.media import find_tools, run_ffmpeg
from mcg_produce.storybook import SIZE, frame, landscape
from mcg_produce.tts import SAMPLE_RATE, Voice

FPS = 15
SIZES = {"landscape": SIZE, "portrait": (720, 1280), "square": (720, 720)}


def fit_audio(tools, audio, destination, lengths, seconds):
    """Keep a natural reading speed and never cut the end of a story."""
    total = sum(lengths)
    tempo = min(1.2, max(0.85, total / (seconds * FPS)))
    adjusted = audio.with_name("paced.wav")
    run_ffmpeg(
        tools,
        ["-i", str(audio), "-af", f"atempo={tempo}", "-ar", str(SAMPLE_RATE), str(adjusted)],
        what="pacing narration",
    )
    samples, rate = sf.read(adjusted)
    per_frame = rate // FPS
    frames = math.ceil(len(samples) / per_frame)
    if 0 <= seconds * FPS - frames <= 3:
        frames = seconds * FPS
    sf.write(destination, np.pad(samples, (0, frames * per_frame - len(samples))), rate)
    boundaries = [0]
    elapsed = 0
    for count in lengths:
        elapsed += count
        boundaries.append(round(elapsed * frames / total))
    return [b - a for a, b in pairwise(boundaries)]


def render(folder: Path):
    story = json.loads((folder / "story.json").read_text(encoding="utf8"))
    tools = find_tools()
    voice = Voice(load_config())
    lengths = []
    size = SIZES[story.get("orientation", "landscape")]
    total = len(story["scenes"])
    with TemporaryDirectory(dir=folder) as tmp:
        wav = Path(tmp) / "line.wav"
        audio = Path(tmp) / "narration.wav"
        with sf.SoundFile(audio, "w", SAMPLE_RATE, 1, subtype="PCM_16") as track:
            for i, scene in enumerate(story["scenes"], 1):
                print(f"Recording scene {i} of {total}", flush=True)
                voice.speak(scene["text"], wav, voice=story["voice"])
                samples, rate = sf.read(wav)
                if rate != SAMPLE_RATE:
                    raise ValueError("Unexpected narration rate")
                count = math.ceil(len(samples) * FPS / rate)
                track.write(samples)
                track.write(np.zeros(count * (rate // FPS) - len(samples)))
                lengths.append(count)
        narration = folder / "narration.wav"
        lengths = fit_audio(tools, audio, narration, lengths, story["seconds"])
        output = Path(tmp) / "story.mp4"
        args = [
            tools.ffmpeg,
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pixel_format",
            "rgb24",
            "-video_size",
            f"{size[0]}x{size[1]}",
            "-framerate",
            str(FPS),
            "-i",
            "pipe:0",
            "-i",
            str(narration),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(output),
        ]
        with subprocess.Popen(args, stdin=subprocess.PIPE) as encoder:
            with encoder.stdin as pipe:
                for i, (scene, count) in enumerate(
                    zip(story["scenes"], lengths, strict=True), 1
                ):
                    print(f"Animating scene {i} of {total}", flush=True)
                    background = landscape(scene["place"], size)
                    for n in range(count):
                        image = frame(
                            background,
                            story["hero"],
                            scene["action"],
                            n / FPS,
                            n / max(1, count - 1),
                        )
                        if n == count // 2:
                            image.save(folder / f"scene-{i}.png")
                        pipe.write(image.tobytes())
            if encoder.wait():
                raise RuntimeError("Video encoding failed")
        output.replace(folder / "story.mp4")


if __name__ == "__main__":
    render(Path("kids-stories") / sys.argv[1])
