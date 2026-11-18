# MyContentGenerator

Turn motivational quotes into ready-to-upload Instagram **posts** and **reels**, entirely on your own machine.

Quotes come from you (typed verbatim) or are suggested by Claude Code / Antigravity. Images come from ComfyUI, the voiceover from Kokoro, and video assembly from FFmpeg — all local and free. The only billed step is the LLM, which runs on your existing `claude` or `agy` login. No API keys.

## What it makes

- **Posts** — a single image or carousel: AI-generated background, typeset quote, caption, hashtags, alt text. Default 1080×1350 (4:5).
- **Reels** — a 9:16 vertical video (1080×1920, H.264/AAC, 30 fps, −14 LUFS), always **under 60 s** (15–55 s target, 59 s hard cap). AI voiceover, Ken Burns motion over AI stills, animated on-screen text, cover image, captions.

## How it works

Two quote modes, chosen per batch:

| Mode | What you do |
| --- | --- |
| **A — Provided** | Type or paste exact quotes. The text is locked and appears word-for-word in the image, reel text and voiceover. |
| **B — Suggested** | Give a theme, tone and count. The LLM writes candidates (never attributed to real people); you pick, edit and lock them. |

```
quotes → plan (captions, scripts, image prompts) → produce (images, voice, video) → export/
```

The pipeline is split into two halves that never import each other:

- **`mcg-content`** — words: suggest, select, plan, deterministic gates (verbatim quote check, caption length, text fit, history duplicates).
- **`mcg-produce`** — media: ComfyUI images, Kokoro voice, Pillow typography, FFmpeg reels, export.
- **`mcg-web`** — a loopback-only web UI (port 8090) that drives both as subprocesses.
- **`mcg-core`** — shared models, config, layout engine, infra.

They communicate only through `piece.json` — the contract you can review and edit before any GPU time is spent.

## Requirements

- Windows 11, Python 3.12+
- NVIDIA GPU, 4 GB VRAM floor (tested on RTX 3050 Laptop)
- FFmpeg/FFprobe with libass on `PATH`
- `claude` and/or `agy` CLI on `PATH` (logged in)
- Existing installs under `C:\AI`: ComfyUI portable and Kokoro model files — **used in place, never copied or modified**

## Setup

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e packages/mcg-core -e packages/mcg-content -e packages/mcg-produce -e packages/mcg-web
.venv\Scripts\mcg-produce.exe doctor        # checks C:\AI, ComfyUI, Kokoro, FFmpeg, fonts
.venv\Scripts\mcg-content.exe providers     # checks the claude and agy CLIs
```

`doctor` should show every line as `ok`.

## Usage

### Web UI (easiest)

```powershell
.venv\Scripts\mcg-web.exe serve    # open http://127.0.0.1:8090
```

New batch → pick or provide quotes → Plan → Produce. Live run logs, per-piece pages with reel preview, caption copy, single-image redraw and re-voice.

### CLI

```powershell
# Mode B: suggest → select → plan → produce
mcg-content suggest --theme "discipline over motivation" --tone stoic --count 12 -o batches/w44
mcg-content select  batches/w44 --pick 2,5,7,11 --formats post,reel
mcg-content plan    batches/w44
mcg-produce run     --batch batches/w44

# Mode A: provide → plan → produce
mcg-content provide --file my_quotes.txt -o batches/w44-mine
mcg-content plan    batches/w44-mine --framing none
mcg-produce run     --batch batches/w44-mine
```

### Fixing one thing

```powershell
mcg-produce regen --batch batches/w44 --piece p01-... --slot reel.b2      # new seed
mcg-produce regen --batch batches/w44 --piece p01-... --slot post.1 --prompt "a lighthouse in a storm"
mcg-produce regen --batch batches/w44 --piece p01-... --voice bm_george
```

Only what changed is redone. See **[USAGE.md](USAGE.md)** for the full walkthrough and **[prd.md](prd.md)** for the complete product & technical spec.

## Configuration

Copy `config/mcg.example.yaml` to `config/mcg.yaml`. Key settings: brand handle, TTS voice (`am_michael` default), LLM provider/model, reel target length (15–55 s), post size, ComfyUI workflow (`zimage_turbo` default, `sd15` fallback). Style presets live in `packages/mcg-core/src/mcg_core/data/styles/` — add your own YAML in `config/styles/`.

## Output

Each piece exports to `batches/<batch>/export/<piece>/`:

```
post_01.jpg  reel.mp4  reel_cover.jpg  caption_post.txt  caption_reel.txt  alt_text.txt  captions.srt
```

Nothing is uploaded automatically — export is upload-ready for Instagram.

## Project layout

```
packages/mcg-core/      models, config, layout, infra, C:\AI path resolution
packages/mcg-content/   LLM providers (claude_cli, antigravity_cli), suggest/select/plan, gates
packages/mcg-produce/   ComfyUI client + workflows, Kokoro TTS, typography, post/reel assembly, export
packages/mcg-web/       FastAPI + Jinja operator UI
config/                 defaults, style presets, palettes, fonts
batches/                one folder per batch (gitignored)
tests/                  offline test suite
```

## Guarantees

- **Verbatim quotes** — locked text is written by code, never echoed by the LLM; a deterministic gate enforces it.
- **No misattribution** — suggested quotes never carry a real person's name.
- **Legibility** — contrast ≥ 4.5:1 enforced with automatic scrims; text kept inside Instagram safe zones.
- **`C:\AI` untouched** — read-only except explicitly confirmed `mcg-produce models add`.
- **Resumable** — assets are content-hashed; reruns redo only what changed.

## License

Private project — all rights reserved.
