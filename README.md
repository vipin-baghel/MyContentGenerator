# MyContentGenerator

Choose **Instagram** for quote posts and reels, **Manhua** for illustrated video chapters, **Podcast** for two-host audio episodes or **Kids Stories** for narrated cartoons. All four run from one local web server and one Python 3.13 environment. Writing uses your selected provider account. Manhua also supports optional paid media services. Review the selected providers before generating.

## Start the app

For a new checkout, follow [one-time setup](USAGE.md#one-time-setup) first. For an existing installation, run these commands in PowerShell from the repository root.

```powershell
. .\.venv\Scripts\Activate.ps1
python -V
mcg-web serve
```

Open [MyContentGenerator](http://127.0.0.1:8090/). The launcher and all four workspaces follow your system light or dark theme. Select the MyContentGenerator logo to switch workspaces. For an existing Instagram-only installation, activate its environment and run `python -m pip install -r requirements.txt` once before starting the server.

[Preview Kokoro voices](http://127.0.0.1:8090/instagram/settings#voice-list) and save separate defaults for new Instagram reels and Manhua productions. Browse [Instagram background styles](http://127.0.0.1:8090/instagram/settings#background-styles) to see which looks use a local image model.

| Workspace | Start here | Progress | Configuration |
| --- | --- | --- | --- |
| Instagram | [Batches](http://127.0.0.1:8090/instagram/) | [Batch runs](http://127.0.0.1:8090/instagram/jobs) | [Local models](http://127.0.0.1:8090/instagram/settings) |
| Manhua | [Stories](http://127.0.0.1:8090/manhua/) | [Story runs](http://127.0.0.1:8090/runs) | [Media providers](http://127.0.0.1:8090/settings) |
| Podcast | [New episode](http://127.0.0.1:8090/podcast/) | [Episodes](http://127.0.0.1:8090/podcast/#episodes) | [Local models](http://127.0.0.1:8090/instagram/settings#local-models) |
| Kids Stories | [New story](http://127.0.0.1:8090/kids/) | [Storybooks](http://127.0.0.1:8090/kids/#library) | [Local models](http://127.0.0.1:8090/instagram/settings#local-models) |

### Kids Stories

Open [Kids Stories](http://127.0.0.1:8090/kids/), choose a target length and orientation, then draft with Codex or paste the full story. Review the text and select a narrator. The studio plans the animation from your final text and renders locally with Kokoro and FFmpeg. See the [Kids Stories walkthrough](USAGE.md#kids-stories-workflow).

### Podcast

Open [Podcast](http://127.0.0.1:8090/podcast/) to draft a conversation with Codex or paste your own script. Choose two local Kokoro voices and render an MP3. See the [podcast walkthrough](USAGE.md#podcast-workflow).

### Manhua

Start from a premise, review the outline, develop chapters, validate the story and review production before rendering. Watch completed videos and download files in [Outputs](http://127.0.0.1:8090/outputs). The story library, production projects and job records stay separate from Instagram batches. See [the Manhua walkthrough](USAGE.md#manhua-workflow). The original repository is not required.

## Instagram

### What it makes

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
| Run the app | Windows 11, 64-bit Python 3.13.x and the packages in `requirements.txt` installed in `.venv` |
| Suggest quotes or plan | A signed-in writer. Select **Codex CLI** or pass `--provider codex_cli`. Claude Code is the default. |
| Generate backgrounds | ComfyUI Portable with SaveImageWebsocket, NVIDIA GPU (tested with 4 GB VRAM) and the selected workflow's weights |
| Narrate and assemble reels | Kokoro model and voices, FFmpeg and FFprobe on PATH |

Set **Model download folder** at the top of **Local models** to choose a shared location for all four workspaces. Saving changes where they look for files and leaves existing files in place.

Track each download directly in **Local models**. The progress bar changes to **Installed** after verification, and failed downloads offer **Retry** on the same page.

The **Local models** page marks the bundled 4 GB image workflows and CPU narration. Expand the comparison for higher-memory alternatives. The page groups the files required by your configured Instagram and Manhua workflows and hides unused alternatives. Install ComfyUI Portable separately. See [local models](USAGE.md#local-models) for paths, file sizes and download commands.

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
packages/mnp-*/         Manhua story, media, command and web packages
manhua/                 Manhua regression suite and historical reference guides
packages/mcg-core/      shared Codex client, models, config, layout, infra, C:\AI path resolution
packages/mcg-content/   LLM providers (codex_cli, claude_cli, antigravity_cli), suggest/select/plan, gates
packages/mcg-produce/   ComfyUI client + workflows, Kokoro TTS, typography, post/reel assembly, podcast rendering, export
packages/mcg-web/       FastAPI + Jinja operator UI
config/                 example settings and local overrides
kids-stories/           private cartoon videos, narration, scene images and scripts (gitignored)
podcasts/               local episode audio, scripts and voice assignments (gitignored)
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
python -m pytest -m "not live"
lint-imports --config manhua/.importlinter
Push-Location manhua
python -m pytest -m "not live"
Pop-Location
```

## License

Private project — all rights reserved.
