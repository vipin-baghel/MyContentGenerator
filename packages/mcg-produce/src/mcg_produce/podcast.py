"""Local two-voice rendering worker for the podcast workspace."""

import json
import sys
import textwrap
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf

from mcg_core.config import load_config
from mcg_produce.media import find_tools, run_ffmpeg
from mcg_produce.tts import SAMPLE_RATE, Voice


def render(folder: Path):
    episode = json.loads((folder / "episode.json").read_text(encoding="utf8"))
    tools = find_tools()
    voice = Voice(load_config())
    turns = episode["turns"]
    with TemporaryDirectory(dir=folder) as tmp:
        clip = Path(tmp) / "turn.wav"
        mix = Path(tmp) / "mix.wav"
        mp3 = Path(tmp) / "episode.mp3"
        with sf.SoundFile(mix, "w", SAMPLE_RATE, 1, subtype="PCM_16") as audio:
            for number, (speaker, text) in enumerate(turns, 1):
                print(f"Recording turn {number} of {len(turns)}", flush=True)
                for chunk in textwrap.wrap(text, 350):
                    voice.speak(chunk, clip, voice=episode["voices"][speaker], pad=False)
                    samples, rate = sf.read(clip)
                    if rate != SAMPLE_RATE:
                        raise ValueError("Unexpected speech sample rate")
                    audio.write(samples)
                audio.write(np.zeros(int(SAMPLE_RATE * 0.32)))
        print("Encoding MP3", flush=True)
        run_ffmpeg(
            tools,
            [
                "-i",
                str(mix),
                "-af",
                "loudnorm=I=-19:TP=-1.5:LRA=11",
                "-ar",
                "24000",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "96k",
                "-metadata",
                "title=" + episode["title"],
                str(mp3),
            ],
            what="encoding podcast",
        )
        mp3.replace(folder / "episode.mp3")


if __name__ == "__main__":
    render(Path("podcasts") / sys.argv[1])
