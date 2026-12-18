# MyContentGenerator

Turn motivational quotes into Instagram posts and reels. Provide exact quotes or request suggestions from Codex, Claude Code or Antigravity. Planning uses your signed-in writer account and may consume paid usage. ComfyUI, Kokoro and FFmpeg render media locally. You choose what to publish.

## Start the app

For a new checkout, follow [one-time setup](USAGE.md#one-time-setup) first. For an existing installation, run these commands in PowerShell from the repository root.

```powershell
. .\.venv\Scripts\Activate.ps1
python -V
mcg-web serve
```

Expect Python **3.13.x**. Open [Settings](http://127.0.0.1:8090/settings) to check writers and download missing models. Open [New batch](http://127.0.0.1:8090/new), supply or select quotes, then plan, review and produce. Follow progress under **Runs**.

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

## Requirements by task

| Task | What you need |
| --- | --- |
| Run the app | Windows 11, 64-bit Python 3.13.x and all four packages in `.venv` |
| Suggest quotes or plan | A signed-in writer. Select **Codex CLI** or pass `--provider codex_cli`. Claude Code is the default. |
| Generate backgrounds | ComfyUI Portable with SaveImageWebsocket, NVIDIA GPU (tested with 4 GB VRAM) and the selected workflow's weights |
| Narrate and assemble reels | Kokoro model and voices, FFmpeg and FFprobe on PATH |

Install ComfyUI Portable separately. See [local models](USAGE.md#local-models) for paths, file sizes and download commands.

## Try a post with Codex

Use a new folder for each batch. You can complete planning before installing the media tools.

```powershell
mcg-content provide --quote "Start small. Come back tomorrow." --formats post -o batches/first-post
mcg-content plan batches/first-post --provider codex_cli
mcg-content show batches/first-post
mcg-produce run --batch batches/first-post
```

See [USAGE.md](USAGE.md) for writer selection, suggested quotes, reels and regeneration. The [PRD](prd.md) also describes planned features.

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
packages/mcg-content/   LLM providers (codex_cli, claude_cli, antigravity_cli), suggest/select/plan, gates
packages/mcg-produce/   ComfyUI client + workflows, Kokoro TTS, typography, post/reel assembly, export
packages/mcg-web/       FastAPI + Jinja operator UI
config/                 example settings and local overrides
batches/                one folder per batch (gitignored)
tests/                  offline test suite
```

## Production behavior

- **Verbatim quotes** — locked text is written by code, never echoed by the LLM; a deterministic gate enforces it.
- **No misattribution** — suggested quotes never carry a real person's name.
- **Legibility** — contrast ≥ 4.5:1 enforced with automatic scrims; text kept inside Instagram safe zones.
- **Model downloads** preserve existing files. Settings shows each destination before download.
- **Resumable** — assets are content-hashed; reruns redo only what changed.

## Development

With the environment activated, install development tools and run the project checks.

```powershell
python -m pip install --group dev
python -m ruff check .
python -m ruff format --check .
lint-imports --config .importlinter
python -m pytest
```

## License

Private project — all rights reserved.
