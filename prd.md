# Product & Technical Requirements Document

**Project:** Instagram, Manhua, Podcast and Kids Stories creation studio
**Project name:** `MyContentGenerator`
**Packages:** `mcg-*` for the unified launcher and Instagram, `mnp-*` for Manhua.
**Revision:** 2026-12-19 (rev. 16) - Story review, runtime and orientation for Kids Stories.

### Unified application requirements

- One `mcg-web serve` process serves a chooser at `/`, Instagram at `/instagram/` and the Manhua library at `/manhua/`. Manhua retains native routes including `/new`, `/settings` and `/runs`. Instagram routes in the sections below are relative to `/instagram`.
- Kids Stories at `/kids/` accepts an English story or a Codex premise for ages 4 to 8. Draft one coherent story with an opening hook, character choices and a payoff in Adventure, Mystery, Comedy or Bedtime style. Review and edit the full story before explicit production. Allow optional Codex revision with feedback and comparison to the previous draft. Offer targets from 30 seconds to 10 minutes (default 2 minutes) and a live estimate at 130 words per minute. Derive a variable sequence of settings and movements locally from the approved text with no manual scene fields or second writer call. Keep the selected cartoon animal and firefly throughout.
- Render H.264/AAC at 15 fps in landscape (1280 x 720, default), portrait (720 x 1280) or square (720 x 720). Adjust recorded tempo within 0.85 to 1.2 times normal and align frames to actual narration without cutting words. Verify edited text drives animation, playback, seeking and downloads of video, WAV, text and all scene PNGs. Keep `kids-stories/` and `.mcg/kids/` outside Git. Custom characters and arbitrary settings remain deferred.
- Podcast at `/podcast/` accepts an editable Codex topic draft or a pasted English script. Validate exactly two speakers and distinct Kokoro voices. Render only on explicit submission. The local worker preserves turn order, omits speaker labels from speech and encodes a mono MP3 with FFmpeg. Episodes must support progress, playback, MP3 and transcript downloads and reopening after restart. Store private files in `podcasts/` and jobs in `.mcg/podcast/`. Solo shows and publishing are deferred.
- All four workflows install from this repository into one Python 3.13 environment. All source packages, prompts, templates, static assets and tests are local. The shared Codex client lives in `mcg_core`. The Manhua adapter sends a strict copy of the response schema to Codex, including every nested property in the required fields. Each workflow keeps its own validation and usage accounting.
- Manhua Outputs (`/outputs`) lists existing deliverables from `projects/<project>/04_output/` without requiring a run record. Users can seek through merged and chapter videos and download videos, captions, thumbnail, transcript, chapter markers, character notes and metadata. Work files and linked paths are excluded.
- Manhua supports premise, outline, chapters, review, validation, editing, rendering, archive and recovery. Its supervisor owns the server lifespan. All production managers must reject competing cross-workspace media jobs. All use the same local AI root by default. Each workspace retains its own settings and logs.
- Fresh migration starts with empty libraries. Exclude old stories, render outputs, job databases and credentials. Preserve the private protected-name list and selected local presets outside Git. No runtime path may depend on the source checkout.
- Acceptance requires working navigation, independent storage, access to local assets and the writer CLIs, a no-spend story preflight, and regression checks for all four workflows. Verify real rendering separately with installed models. See [Manhua engine reference](manhua/prd.md) for the original domain requirements. The sections below describe Instagram unless stated otherwise.

**Status:** Planning, posts, reels, web UI and per-file downloads are implemented. Production requires separately installed ComfyUI and model files. M0 measurements are historical. See [README](README.md) and [usage guide](USAGE.md) for current operation.
**Target environment:** Windows 11, Python 3.13.x in `.venv`, FFmpeg 6.0+ (9.0.2 here), NVIDIA GPU (RTX 3050 Laptop, **4 GB VRAM**, here), CLI + local web UI

---

## 1. Overview

### 1.1 Summary

A local system that turns motivational quotes into ready-to-upload Instagram content. It makes two kinds of piece:

- **Posts**: a single image or a carousel. An AI-generated background has the quote typeset on it, with a caption, hashtags and alt text.
- **Reels**: a 9:16 vertical video, **always under 60 s** (15–55 s target, 59 s hard cap). It has an AI voiceover, AI-generated visuals with camera motion, animated on-screen text, a cover image and a caption.

The quotes come from one of two places, chosen per batch:

| Mode | Name | What the operator does |
| --- | --- | --- |
| **A** | **Provided** | Types or pastes the exact quotes or phrases to use. The text is locked: it appears in the image, the reel's on-screen text and the voiceover word for word. |
| **B** | **Suggested** | Gives a theme, a tone and a count. Codex, Claude or Antigravity writes candidate quotes. The operator picks, and may edit, the ones to produce. Picked text is then locked exactly as in Mode A. |

The whole pipeline runs on the operator's own machine:

| Job | Tool | Where it lives | Billing |
| --- | --- | --- | --- |
| Quote suggestions, captions, reel scripts, image prompts | **Codex CLI** (`codex`), **Claude Code CLI** (`claude`) or **Antigravity CLI** (`agy`) | on `PATH` | The operator's existing login. No API key. |
| Voiceover | **Kokoro-82M** (ONNX) | `C:\AI\kokoro` | Free, local |
| Images and reel visuals | **ComfyUI** (portable) | `C:\AI\comfyui` | Free, local |
| Typography, assembly, encoding | Pillow + **FFmpeg** | this repo / `PATH` | Free, local |

**Shared assets.** Production reads models in place. Only explicit downloads add missing files (section 2.4).

```
$ mcg-content suggest --theme "discipline over motivation" --tone stoic --count 12 \
                      -o batches/2026-w44-discipline/

  Candidates ........ 12 written (claude_cli · claude-sonnet-5-5)
  History check ..... 1 near-duplicate of a quote used on 2026-10-03 (flagged)

[OK] batches/2026-w44-discipline/candidates.json — pick with `mcg-content select` or the web UI

$ mcg-content select batches/2026-w44-discipline/ --pick 2,5,7,11 --formats post,reel
$ mcg-content plan   batches/2026-w44-discipline/

  Plans ............. 4 pieces · 4 posts · 4 reels (scripts 22–31 s)
  Gates ............. pass (verbatim 4/4 · caption length · hashtags · text fit)

$ mcg-produce run --batch batches/2026-w44-discipline/

  ComfyUI ........... reused (http://127.0.0.1:8188, already running)
  Images ............ 4 post backgrounds · 19 reel beats
  Voiceover ......... 4 reels · am_michael · 1m 47s total
  Posts ............. 4 × 1080x1350 JPEG
  Reels ............. 4 × 1080x1920 H.264 · -14 LUFS

[OK] batches/2026-w44-discipline/export/  —  8 pieces ready to upload
```

### 1.2 Problem statement

Motivational accounts live on how often they post: often one post and one reel a day. A post takes 20–40 minutes by hand: find a quote, find or make an image, typeset it, write a caption, pick hashtags. A reel takes 1–2 hours: script it, record or synthesise a voiceover, source footage, edit, caption, export. The ideas are cheap and the production is the bottleneck.

Generic automation has its own failures, and this PRD treats them as requirements rather than polish:

- **Wrong words.** When the operator chose a quote, an LLM that "improves" it, or a diffusion model that misspells it inside an image, ruins the piece. Exact wording has to be guaranteed by construction (§6.4, §7.3).
- **Sameness.** Fifty posts on the same stock "sunrise over mountains" with the same centred white serif text look like spam. Visual variety and repetition across the account's history must be managed (§6.6, §7.2).
- **Misattribution.** Motivational content is full of quotes credited to people who never said them. The system must never put a real person's name on a generated line (§6.3).
- **Unreadable text.** Text over busy AI imagery, or under Instagram's own UI, fails silently. Legibility and safe zones are checked, not hoped for (§7.3, §8.5).

### 1.3 Goals

| ID | Goal | Measure of success |
| --- | --- | --- |
| G1 | Quote to upload-ready post and reel with no manual editing | Zero manual steps after the quote is chosen, in the default path |
| G2 | Exact wording | 100% of locked quotes appear character-for-character in the post image text, reel on-screen text and reel voiceover script. This is a deterministic gate (§6.7) |
| G3 | Both quote sources | Mode A (provided) and Mode B (suggested, then selected) both reach production through the same contract |
| G4 | Local and free past the LLM | Images, voice and video need no network and no paid API. The LLM bills only the operator's Codex, Claude Code or Antigravity login |
| G5 | Instagram-native output | Posts at 4:5 (1080×1350) by default, reels at 9:16 (1080×1920, H.264/AAC, 30 fps, -14 LUFS), text inside the platform's safe zones |
| G6 | Legible text | Every text block passes the contrast check (§7.3) and fits its box at or above the minimum font size |
| G7 | Variety across the account | No quote is produced twice unless the operator asks. No two pieces in a batch share a visual style preset unless the batch has fewer presets than pieces (§6.6) |
| G8 | Fast iteration | One post background, one reel beat image or one voiceover line can be regenerated alone, without redoing the piece |
| G9 | Practical on this machine | A 25 s, 5-beat reel produces end to end in ≤ 6 min and a post in ≤ 1.5 min on the RTX 3050 / 4 GB, measured in M0 (§16) |
| G10 | Provider-swappable | LLM backend, image workflow and voice selectable by config or flag, with no code edits |

### 1.4 Non-goals (v1)

- **No automatic upload or scheduling to Instagram.** Output is an export folder the operator uploads by hand. The Instagram Graph API is a roadmap item (§17).
- **No paid image, video or TTS APIs.** Everything past the LLM runs on ComfyUI and Kokoro under `C:\AI`. (The Manhwa project's fal/Replicate/ElevenLabs providers are deliberately not ported.)
- **No installer for ComfyUI or Kokoro themselves.** Both already exist under `C:\AI` and are used as they are. Extra *models* for ComfyUI can be added to the existing install, but only by an explicit operator command, never automatically during a run (§2.4).
- **No music in the default path.** Instagram's in-app audio library is where licensed music comes from. An optional, operator-supplied local music bed is P1 (§8.6).
- **No AI video generation: no image-to-video, talking avatars, lip sync or video-to-video.** Reels are ComfyUI stills with Ken Burns zoom and pan, by the operator's decision (§8.4). AI-animated clips are a future item (§17).
- **No verification of famous-quote attribution.** Mode A takes the operator's attribution as given. Mode B never attributes to a real person (§6.3).
- **No multi-account, analytics or engagement tracking.**
- **No hosted service.** The web UI binds to loopback and serves one operator, exactly as `mnp-web` does.

### 1.5 Primary user

The same solo operator as MyManhuaGenerator. They run the system on their own workstation and are comfortable with a terminal, a YAML file and a browser. They produce content in **batches**, typically a week's worth in one sitting, and review everything before it goes out.

---

## 2. Environment & Dependencies

### 2.1 Runtime prerequisites

| Requirement | Needed by | Notes |
| --- | --- | --- |
| Python 3.13.x | all | Use a project-local `.venv`. Kokoro uses `kokoro-onnx` and ONNX Runtime. |
| Codex CLI (`codex`) | `mcg-content` | Optional writer. Sign in with `codex login`. Windows prefers the native VS Code executable over an npm wrapper. |
| Claude Code CLI (`claude`) | `mcg-content` | Default LLM backend. Installed and logged in. On `PATH`, or `CLAUDE_BINARY`. 2.1.282 here |
| Antigravity CLI (`agy`) | `mcg-content` | Alternate backend. Installed and signed in. On `PATH`, or `ANTIGRAVITY_BINARY`. 1.4.4 here |
| ComfyUI portable | `mcg-produce` | `C:\AI\comfyui\ComfyUI_windows_portable` (installed separately). Started by this project if not already running (§7.1) |
| Kokoro model files | `mcg-produce` | `C:\AI\kokoro\kokoro-v1.0.onnx`, `C:\AI\kokoro\voices-v1.0.bin` |
| FFmpeg / FFprobe with libass | `mcg-produce` | On `PATH`, or `FFMPEG_BINARY` / `FFPROBE_BINARY`. The gyan.dev full build here includes libass |
| NVIDIA GPU | `mcg-produce` | 4 GB VRAM is the design floor. Every default must fit it (§13.1) |
| Disk | `mcg-produce` | ~200 MB per batch of 8 pieces with work files kept. Negligible beside the Manhwa project |

Use `mcg-content providers` for writer discovery and `mcg-produce doctor` for media checks. CLI discovery does not verify login. Unused workflows can be missing. Python 3.13.x is pinned in `.python-version` and project metadata. Keep the base interpreter that supplies `.venv`, including `.runtime/python313` when used. ComfyUI uses its own embedded Python.

### 2.2 Python packages

Declared per package (§4.3), so the content half installs without the media stack:

```
mcg-core        pydantic>=2.6, PyYAML>=6.0, tenacity>=8.2, httpx>=0.27, rich>=13.7, typer>=0.12
mcg-content     mcg-core                         # no SDK: all writers use CLIs
mcg-produce     mcg-core, pillow>=10.2, kokoro-onnx>=0.4, soundfile>=0.12, numpy>=1.26,
                websocket-client>=1.7            # ComfyUI's /ws, for SaveImageWebsocket
mcg-web         mcg-core, fastapi, uvicorn, jinja2, sse-starlette   # as mnp-web
dev             pytest, pytest-mock, ruff, import-linter, httpx2
```

### 2.3 The `C:\AI` rule

ComfyUI and Kokoro are shared with MyManhuaGenerator and live at `C:\AI`. This project **uses them where they are**:

1. **Never copy, move, rename or delete** anything under `C:\AI`. There is no `comfyui-install` and no `kokoro-download` command, unlike `mnp-produce`, and ComfyUI's and Kokoro's existing files are never replaced or updated.
2. **Add files only on request.** Settings and the CLI can download missing ComfyUI and Kokoro weights. Production never initiates downloads.
3. **Read Kokoro's files in place.** `kokoro-onnx` opens `C:\AI\kokoro\*.onnx|.bin` read-only.
4. **Leave ComfyUI's own output folder alone.** Generated images come back over the websocket through the `SaveImageWebsocket` node, which must be available in `custom_nodes`, or through `PreviewImage`'s temp folder as a fallback. They are written only into this project's batch folder. Nothing accumulates in `C:\AI\...\ComfyUI\output`.
5. **Unavoidable writes are named and contained.** Uploading an input image to ComfyUI writes it into ComfyUI's `input/` folder. Only image-to-image does this (P1), and it uploads only into `input/mcg/`. The managed server's log goes to this project's workspace (`.mcg/comfyui.log`), not into `C:\AI`.
6. **Never stop a ComfyUI this project did not start.** If something already answers on the configured port (MyManhuaGenerator's managed server, or the operator's own), it is reused and left running.

The paths are configuration, not code (§3.2). `C:\AI` is the default for `local_ai_dir`, and the ComfyUI and Kokoro paths derive from it.

### 2.4 Local models

**Model download folder.** Display the effective root above the model inventory. Save an absolute local folder in the Git-ignored `.mcg/model-root.txt` and apply it to both applications for inventory, downloads, diagnostics and subsequent production. Derive the ComfyUI Portable and Kokoro subfolders under that root. Reject invalid paths and changes during media jobs. Leave existing model files untouched. Without a saved preference, retain the configured paths and defaults.

Label the bundled Instagram image workflows with their tested 4 GB GPU capacity and Kokoro with its CPU requirement. Keep higher-memory alternatives in a separate expandable comparison with sources. Distinguish measured peaks from estimates, identify precision and benchmark hardware where available, and exclude comparison entries from the required download list.

`mcg-produce models` returns JSON with each file's key, group, URL, target path, byte count and state. The CLI includes an Instagram `required` flag for the configured workflow and output formats. **Settings > Local models** groups only required entries, adding matching local Manhua checkpoint and speech files. Shared files appear once. The download route rechecks eligibility. **Check again** refreshes it. Inventory checks size. A size mismatch requires manual review.

| Group | Download keys | Approximate total |
| --- | --- | --- |
| Z-Image Turbo (default) | `zimage`, `qwen`, `vae` | 12.17 GB |
| SD 1.5 (alternative) | `counterfeit` | 2.13 GB |
| Kokoro narration | `kokoro`, `voices` | 354 MB |

Select **Download** for a missing file or run `mcg-produce models --download voices` with the desired key. The UI submits one production job at a time. Settings displays live byte counts and percentage beside the file, reconnects on reopening and disables competing downloads and folder changes. After successful verification and installation, update the file status, total installed count, diagnostics and voices without navigating away. Show failures with an inline retry control. Keep full logs in Runs.

The fixed catalog in `mcg_produce/models.py` determines sources and destinations. The downloader checks disk space, stages a temporary file, checks byte count for every file and validates SHA-256 for image weights. It publishes the file without replacing existing targets. Image weights go under `ComfyUI/models` in the portable install and voice files in the configured Kokoro directory.

Install ComfyUI Portable and the required websocket node separately. Re-hashing existing files and a persistent installation ledger remain future enhancements.

---

## 3. Configuration

Precedence, highest first: CLI flags, then the `--config` file, then the package defaults. Secrets and binary paths come from the environment or `.env`. Each package owns its own namespace, and a key from the other side's namespace is refused, as in the Manhwa project.

### 3.1 Environment — `.env`

```ini
CODEX_BINARY=                  # optional executable override
CLAUDE_BINARY=                 # when claude is not on PATH
ANTIGRAVITY_BINARY=            # when agy is not on PATH
MCG_LOCAL_AI_DIR=C:\AI         # the shared local AI folder; default C:\AI
COMFYUI_BASE_URL=http://127.0.0.1:8188
FFMPEG_BINARY=
FFPROBE_BINARY=
```

**One run, one way to pay.** As in MyManhuaGenerator (its PRD §3.1), the `claude` child runs with `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `ANTHROPIC_BASE_URL` withheld, and the `agy` child with `GEMINI_API_KEY` and `GOOGLE_API_KEY` withheld. A run bills only the login of the backend it names.

**Codex.** Select `codex_cli` for `suggest`, `more` and `plan`. The provider uses `codex exec` in an ephemeral session with a read-only sandbox, temporary working directory and JSON output schema. It ignores user configuration and removes `OPENAI_API_KEY` and `CODEX_API_KEY` from the child environment. `codex-default` uses the CLI default, as do inherited Claude or Gemini model names. Use `--model` to request a specific Codex model.

### 3.2 Defaults and overrides

Defaults live in `mcg_core/config.py`. Copy `config/mcg.example.yaml` to `config/mcg.yaml` for local overrides.

```yaml
llm:                                     # mcg-content
  provider: claude_cli                   # claude_cli | antigravity_cli | codex_cli; --provider
  model: claude-sonnet-5-5               # --model; on agy, a Claude id means gemini-3.8-flash-<effort>:
                                         # agy 1.4.4 names the effort in the model id and refuses --effort
  effort: medium                         # low | medium | high | xhigh | max; always pinned
  timeout_s: 300

content:                                 # mcg-content
  language: en
  candidates: 12                         # Mode B default count; --count (1–50)
  formats: [post, reel]                  # per piece; --formats
  caption:
    max_chars: 2200                      # Instagram's limit
    max_hashtags: 5                      # configurable; confirm the platform's current cap (Q6)
    cta: "Follow {handle} for daily discipline."
  reel:
    target_s: 25                         # --reel-length; 15–55
    max_s: 59                            # hard cap: every reel is under 1 minute (§8.2)
    framing: light                       # none | light | full (§6.4)
    words_per_minute: 145                # am_michael at 0.95 measured 148 wpm (M0); a little under is safe
  history:
    near_duplicate_threshold: 0.85       # normalised token similarity (§6.6)

brand:                                   # both sides
  handle: "@yourhandle"                  # Q1: deferred; placeholder until branding is decided
  watermark: { enabled: true, position: bottom_center, opacity: 0.7 }
  fonts:                                 # local TTF/OTF files; licensing is the operator's
    quote: "config/fonts/PlayfairDisplay-Bold.ttf"
    body: "config/fonts/Inter-SemiBold.ttf"
    accent: "config/fonts/Anton-Regular.ttf"
  palettes: config/palettes.yaml

paths:                                   # mcg-produce
  local_ai_dir: "C:\\AI"                 # $MCG_LOCAL_AI_DIR
  comfyui_dir: ""                        # empty = <local_ai_dir>\comfyui\ComfyUI_windows_portable
  kokoro_dir: ""                         # empty = <local_ai_dir>\kokoro

comfyui:                                 # mcg-produce
  base_url: "http://127.0.0.1:8188"
  autostart: true                        # start <comfyui_dir> if nothing answers (§7.1)
  launch_args: []                        # M0: not needed on the 4 GB card for Z-Image Turbo
  workflow: zimage_turbo                 # zimage_turbo | sd15 | <a registered workflow> (§7.2)
  max_pixels: 1048576                    # rendered at most this, then resized up (§7.2)
  timeout_s: 600

tts:                                     # mcg-produce
  voice: am_michael                      # deep male, confirmed (Q2); `mcg-produce voices`
  speed: 0.95
  lang: en-us
  lead_in_ms: 150
  tail_out_ms: 300

post:
  size: [1080, 1350]                     # 4:5 | [1080,1080] | [1080,1440] (3:4 grid)
  format: jpeg                           # jpeg (q=92) | png
  carousel_max_slides: 10

reel:
  size: [1080, 1920]
  fps: 30
  crf: 20
  audio: { codec: aac, bitrate: 192k, sample_rate: 48000,
           loudness_lufs: -14.0, true_peak_dbtp: -1.5 }
  kenburns: { zoom_end: 1.12, drift_px: 30, supersample_width: 3240 }
  transition: { type: crossfade, duration_s: 0.3 }
  captions: { style: phrase, max_words_on_screen: 6 }   # phrase | word (P1)
  safe_zone: { top: 250, bottom: 420, left: 60, right: 140 }   # px at 1080x1920
  music: { enabled: false, folder: "", duck_db: -18 }   # P1, §8.6
```

### 3.3 Style presets — `config/styles/*.yaml`

A **style preset** is one coherent visual look: the image prompt template, negative prompt, palette, type treatment and motion feel. Presets keep the account consistent and varied at once. Each piece draws one, and a batch spreads across them (§6.6).

```yaml
# config/styles/stoic_marble.yaml
id: stoic_marble
label: "Stoic marble"
prompt: >-
  {subject}, classical marble statue, dramatic chiaroscuro lighting,
  dark background, cinematic, shallow depth of field, film grain, high detail
negative: "text, letters, words, watermark, logo, signature, frame, blurry, lowres"
subjects_hint: "statues, columns, stone, ancient architecture"
palette: mono_warm
type: { font: quote, case: sentence, align: center, scrim: radial }
motion: { kenburns: slow_in }
moods: [stoic, calm, serious]
```

Shipped presets (v1): `stoic_marble`, `dark_gym`, `lone_figure_landscape`, `sunrise_minimal`, `city_night_rain`, `ocean_storm`, `abstract_gradient` (no diffusion, drawn by Pillow), `paper_texture` (minimal, typographic). The operator adds more by dropping a YAML file in `config/styles/`.

### 3.4 Config validation

The rules follow MyManhuaGenerator's: Pydantic models, strict types, unknown keys refused with the nearest spelling suggested, and every problem named at once before any call. In addition:

- Every font file named must exist and load.
- `paths.*` must exist. `comfyui_dir` must contain `python_embeded\python.exe` and `ComfyUI\main.py`, and `kokoro_dir` both model files. A missing path names the expected location under `C:\AI` and says the project will not create it.
- The workflow's model files must exist under `<comfyui_dir>\ComfyUI\models\…` (§7.2). This is checked by `doctor` and before any production run.
- `reel.safe_zone` must leave a text area of at least 600×800 px.
- `reel.target_s` must be in 15–55, and `reel.max_s` in `[target_s, 59]`. A config or flag that asks for a reel of 60 s or more is refused. `content.caption.max_hashtags` must be in 0–30.

---

## 4. System Architecture

### 4.1 Pipeline

```
   Mode A: quotes typed/pasted          Mode B: theme + tone + count
              │                                      │
              │                       ┌──────────────▼──────────────┐
              │                       │ 1a  SUGGEST (LLM)            │
              │                       │     candidates.json          │
              │                       └──────────────┬──────────────┘
              │                       ┌──────────────▼──────────────┐
              │                       │ 1b  SELECT (operator)        │
              │                       │     pick · edit · reroll     │
              │                       └──────────────┬──────────────┘
              └──────────────┬───────────────────────┘
                             ▼
╔══════════════════════════════════════════════════════════════════╗
║ mcg-content — STAGE 1: WORDS  (§6)                               ║
║  1c  LOCK ........ selection.json: verbatim text, attribution    ║
║  1d  PLAN (LLM) .. per piece: post layout + caption + hashtags;   ║
║                    reel script (beats, VO lines, on-screen text, ║
║                    image prompts), style preset, cover text      ║
║  1e  GATES ....... verbatim · lengths · text fit · history       ║
║  1f  BUNDLE ...... pieces/<id>/piece.json  (the contract)        ║
╚═══════════════════════════════╤══════════════════════════════════╝
                    ░░ THE BOUNDARY — piece.json on disk ░░
                    ░░ operator reviews, edits if wanted ░░
╔═══════════════════════════════▼══════════════════════════════════╗
║ mcg-produce — STAGES 2–4: MEDIA  (§7, §8)                        ║
║  2  IMAGES  (ComfyUI @ C:\AI) . post backgrounds, reel beats      ║
║  3  VOICE   (Kokoro @ C:\AI) .. one WAV per reel beat             ║
║  4a POST    (Pillow) .......... typeset, scrim, watermark, export ║
║  4b REEL    (FFmpeg) .......... motion, text, captions, VO, mix   ║
║  4c EXPORT ................... export/<piece>/ + caption.txt     ║
╚══════════════════════════════════════════════════════════════════╝
```

Stages 2 and 3 run concurrently. The GPU does images while the CPU does voice. ComfyUI's queue is serial, so there is one image worker and no parallel GPU work (§13.1).

### 4.2 The boundary, inherited

As in MyManhuaGenerator, **`mcg_content` and `mcg_produce` never import each other**. `.importlinter` enforces this and `scripts/check.sh` runs it. They communicate only through `piece.json`.

- `mcg-content` carries no media dependency and runs with no FFmpeg, ComfyUI or Kokoro present.
- `mcg-produce` carries no LLM code and runs with no `codex`, `claude` or `agy` present. Everything production needs (every word on screen, every VO line, every prompt) is in `piece.json`.
- `mcg_web` imports `mcg_core` and neither half. It runs both as subprocesses.
- Shared code lives in `mcg_core`.

The boundary is also the **review point**. After `plan`, the operator can read every word that will be published and edit `piece.json` before a GPU minute is spent.

### 4.3 Packages

```
packages/mcg-core/      models (piece.json, batch, history), infra (env, retry, redaction,
                        hashing, files, events), paths (C:\AI resolution)
packages/mcg-content/   providers/llm (claude_cli, antigravity_cli, codex_cli), suggest, select,
                        plan, gates, history, CLI
packages/mcg-produce/   comfyui (client, managed server, workflows/), tts (kokoro),
                        typography, post, reel (timeline, kenburns, captions, mix),
                        export, doctor, CLI
packages/mcg-web/       operator UI (§12)
tests/                  all tests, offline
```

### 4.4 What is ported from MyManhuaGenerator

The code is **copied and adapted, not imported across repositories**. The two projects must evolve independently.

| From `mnp_*` | To `mcg_*` | Changes |
| --- | --- | --- |
| `mnp_story.providers.llm.claude_cli`, `antigravity_cli`, `base`, `readiness` | `mcg_content.providers.llm` | Same isolation: empty temp dir, no tools, no MCP, schema-constrained output, credentials withheld |
| `mnp_core.infra` (retry, redaction, env, files, hashing, costs) | `mcg_core.infra` | Cost tracking becomes token/call accounting. Every backend is login-billed |
| `mnp_produce.providers.tts.kokoro` | `mcg_produce.tts.kokoro` | Download command removed. Model dir defaults to `C:\AI\kokoro` |
| `mnp_produce.providers.image.comfyui`, `comfyui_setup.ManagedServer`, `downloads` | `mcg_produce.comfyui`, `mcg_produce.models` | ComfyUI installer removed. The verified-download code is kept for the model downloader (§2.4). Graph-in-code becomes workflow templates (§7.2). Websocket output. Log moved out of `C:\AI` |
| `mnp_produce.media.kenburns`, `probe` | `mcg_produce.reel` | Vertical frame, shorter moves |
| `mnp_web` run backend (jobs, supervisor, SSE, redaction, frame guard) | `mcg_web` | New screens (§12) |

### 4.5 Provider protocols

```python
class LLMProvider(Protocol):
    name: str

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict,
        model: str,
        effort: str,
        timeout_s: float,
    ) -> LLMResult: ...


class ImageWorkflow(Protocol):
    id: str
    models: list[ModelFile]  # checked by doctor; fetched only by the model downloader
    max_reference_images: int  # 0 for text-to-image only

    def render(
        self,
        *,
        prompt: str,
        negative: str,
        width: int,
        height: int,
        seed: int,
        refs: list[Path] = (),
    ) -> ImageResult: ...


class TTSProvider(Protocol):
    name: str

    def voices(self) -> list[str]: ...
    def speak(
        self, *, text: str, voice: str, speed: float, lang: str, out: Path
    ) -> AudioResult: ...
```

`LLMResult`, `Usage`, `ImageResult` and `AudioResult` keep the Manhwa shapes, so the ported code and tests carry over.

---

## 5. Directory Structure

### 5.1 Workspace

```
MyContentGenerator/
├── config/            mcg.example.yaml, mcg.yaml, styles/*.yaml, fonts/
├── batches/           one folder per batch (gitignored)
│   └── 2026-w44-discipline/
│       ├── batch.json            mode, theme, tone, formats, backend, created_at
│       ├── request.json          Mode A: the quotes as typed · Mode B: the brief
│       ├── candidates.json       Mode B only: every candidate from every round
│       ├── selection.json        the locked quotes (§6.4)
│       ├── pieces/
│       │   └── p01-discipline-is-choosing/
│       │       ├── piece.json            THE CONTRACT (§5.2)
│       │       ├── work/                 images/, audio/, ass/, hashes.json, logs
│       │       ├── post/                 slide_01.jpg … , cover crop previews
│       │       └── reel/                 reel.mp4, cover.jpg, captions.srt
│       ├── export/                       what gets uploaded (§8.7)
│       └── run_summary.json
├── history.jsonl      every quote ever produced, append-only (§6.6)
└── .mcg/              web job index, run logs, comfyui.log (gitignored)
```

### 5.2 The contract — `piece.json` (abridged)

```json
{
  "schema_version": 1,
  "piece_id": "p01-discipline-is-choosing",
  "batch_id": "2026-w44-discipline",
  "quote": {
    "text": "Discipline is choosing what you want most over what you want now.",
    "attribution": null,
    "source": "suggested",
    "locked_sha256": "…"
  },
  "style_preset": "stoic_marble",
  "post": {
    "kind": "single",
    "size": [1080, 1350],
    "slides": [
      { "role": "quote", "text": "<quote.text>", "image_prompt": "…", "seed": 81344120,
        "layout": { "align": "center", "emphasis": ["most", "now"] } }
    ],
    "caption": "…", "hashtags": ["#discipline", "#stoicism", "…"],
    "alt_text": "…"
  },
  "reel": {
    "target_s": 25,
    "voice": "am_michael",
    "beats": [
      { "id": "b1", "role": "hook",  "vo": "Most people quit at the exact moment it gets hard.",
        "on_screen": "Most people quit here.", "image_prompt": "…", "seed": 220193 },
      { "id": "b2", "role": "body",  "vo": "…", "on_screen": "…", "image_prompt": "…", "seed": 9921 },
      { "id": "b4", "role": "quote", "vo": "<quote.text>", "on_screen": "<quote.text>",
        "image_prompt": "…", "seed": 4410 },
      { "id": "b5", "role": "cta",   "vo": "Save this for the hard days.",
        "on_screen": "Save this.", "image_prompt": null, "seed": null }
    ],
    "cover": { "text": "Discipline > motivation", "from_beat": "b4" },
    "caption": "…", "hashtags": ["…"]
  },
  "provenance": { "backend": "claude_cli", "model": "claude-sonnet-5-5",
                  "planned_at": "2026-10-27T10:12:00Z", "gates": "pass" }
}
```

A piece may have `post`, `reel` or both, per `--formats`. In the stored file, the `<quote.text>` placeholders are the literal locked text. They are shown abbreviated here only. The verbatim gate (§6.7) compares them against `quote.text` byte for byte after Unicode normalisation (NFC, with straight and curly quotes and apostrophes treated as equal).

### 5.3 Naming

- A batch id defaults to `<ISO year>-w<week>-<theme-slug>`, or is set with `-o`.
- A piece id is `p<NN>-<first 4 words of the quote, slugged>`.
- Seeds are derived from `piece_id + slot + seed_salt`, so reruns reproduce. Changing `seed_salt`, or `--reroll` on one slot, redraws.

---

## 6. Stage 1 — Words (`mcg-content`)

### 6.1 Commands at a glance

```
mcg-content provide  --quote "…" [--quote "…"] [--file quotes.txt] [--attribution "…"] -o <batch>
mcg-content suggest  --theme "…" [--tone stoic] [--audience "…"] [--count 12] [--avoid "…"] -o <batch>
mcg-content more     <batch> [--like 3,7] [--count 6] [--note "shorter, less cliché"]
mcg-content select   <batch> --pick 2,5,7 [--edit 5="…"] [--formats post,reel]
mcg-content plan     <batch> [--piece <id>] [--provider antigravity_cli] [--reel-length 30]
mcg-content gates    <batch>                      # re-run the gates after a hand edit; free
mcg-content show     <batch> [--what candidates|selection|piece] [--json]
mcg-content providers [--json]                    # which backends work now; free, no network
mcg-content schema --json                         # every flag and key, for mcg-web
```

### 6.2 Mode A — Provided (`provide`)

The operator supplies the exact text.

- **Input:** repeated `--quote`, or `--file` with one quote per line (blank lines and `#` comments ignored, UTF-8 with or without a BOM). The web UI takes a textarea, one quote per line.
- **Optional attribution** per quote: a `— Name` suffix on the line, or `--attribution`. It is stored exactly as given and rendered under the quote in a smaller type.
- **No LLM call.** `provide` writes `request.json` and `selection.json` directly. The quotes are locked at this point (§6.4).
- **Checks, free and immediate:** empty or whitespace-only lines are refused. A quote over 280 characters gets a warning ("long for a single image; consider a carousel"). Duplicates within the batch are refused. Matches against `history.jsonl` are flagged, not refused (§6.6).

### 6.3 Mode B — Suggested (`suggest`, `more`, `select`)

The LLM writes candidates and the operator chooses.

**`suggest`** makes one LLM call per batch, structured output, returning `--count` candidates. Each candidate carries:

| Field | Purpose |
| --- | --- |
| `text` | The quote or phrase, 4–40 words |
| `angle` | One line on why it lands (for the operator, never published) |
| `tone` | Tags: `stoic`, `aggressive`, `gentle`, `spiritual`, `gym`, `business`, … |
| `fits` | `post`, `reel` or both. Short punchy lines suit posts, and lines with a turn suit reels |
| `cliche_risk` | `low | medium | high`, the model's own estimate |
| `resembles_known` | Free text if the model thinks the line paraphrases a famous quote, else null |

The prompt contains the theme, tone, audience, `--avoid` terms, the batch's earlier candidates, and the last 200 quotes from `history.jsonl`, so suggestions do not repeat the account.

**Attribution rule (hard):** generated candidates **never** carry an attribution, and the schema has no attribution field for them. A candidate whose text contains an em-dash-name pattern or "said" plus a proper name is stripped and flagged. If the operator wants to post a real person's real quote, that is Mode A, and on their judgement.

**`more`** makes another round, optionally steered by `--like` (candidate numbers to riff on) and `--note`. Candidates accumulate in `candidates.json` with a round number and are never overwritten, so nothing the operator saw is lost.

**`select`** has the operator pick candidates by number. `--edit N="…"` replaces a candidate's text with the operator's wording before locking. In the web UI this is a checkbox grid with inline edit (§12). The picked set becomes `selection.json` with `source: suggested` (or `suggested_edited`).

### 6.4 Locking

`selection.json` is the point of no return for wording. Each locked quote stores its exact text and a SHA-256 of its NFC form. From here:

- **No LLM output may alter a locked quote.** The plan prompt passes the quote as a fixed field, and the plan schema asks the model for *everything around it*, never for the quote itself. `plan` then writes the locked text into every slot that needs it (post quote slide, reel quote beat `vo` and `on_screen`). The model never echoes it, so it cannot misquote it.
- **Reel framing** (`content.reel.framing`, `--framing`) controls how much the LLM writes around the quote:
  - `none`: the reel is the quote alone, split across beats at clause boundaries by deterministic code, not the LLM. VO and on-screen text are only the quote. CTA is optional.
  - `light` (default): a 1-beat hook, the quote, and a 1-beat CTA. About 15–25 s.
  - `full`: hook, 1–3 body beats that build to the quote, the quote, and a CTA. About 25–50 s, never past the 59 s cap (§8.2).
- **Long quotes** are split across beats (reel) or slides (carousel) at clause or sentence boundaries by deterministic code. The words and their order never change.

### 6.5 Planning (`plan`)

One LLM call per piece (parallel, `--workers`, default 3), structured output against `mcg_core.models.piece_plan` JSON Schema. The model writes:

- **Post:** single or carousel decision (carousel only if the quote is over 25 words, or `--carousel` is set), image prompt subject per slide (filled into the style preset's template), words to emphasise, caption (hook line, 2–4 lines of body, CTA, hashtags), alt text.
- **Reel:** per beat, the `vo` (spoken), the `on_screen` text (shorter than the VO, at most `max_words_on_screen` words per caption chunk) and an image prompt subject. Plus cover text (at most 5 words) and a caption.
- **Style preset choice** from the presets that match the quote's tone, constrained by the batch spread (§6.6). The model picks, and the code enforces the spread.

The planner sizes reel beats with `words_per_minute` so the script lands within ±20% of `reel.target_s` before any audio exists. Stage 3 measures the real durations (§8.2).

### 6.6 History and variety

`history.jsonl` gets one line per produced piece: normalised quote text, its hash, the batch, the date, the style preset and the formats. Appended by `mcg-produce` on export, not on plan, so planned-but-abandoned pieces do not count.

- **Repeat check:** at `provide`, `suggest` and `select`, a quote whose normalised token similarity to any history entry is at or above `near_duplicate_threshold` is flagged with the date it was used. It is never silently dropped. The operator can proceed.
- **Style spread:** within a batch, style presets are assigned so no preset repeats until every eligible preset has been used once. Across batches, the last 7 pieces' presets are de-prioritised.

### 6.7 Gates (deterministic, free)

Run at the end of `plan`, and again by `mcg-content gates` after a hand edit, and by `mcg-produce` before it starts.

| Gate | Rule | On failure |
| --- | --- | --- |
| **verbatim** | Every slot that should hold the locked quote equals it exactly (§5.2) | **Fail.** Never auto-repaired by an LLM. `plan` rewrites the slot from `selection.json` and logs that it did |
| caption_length | caption + hashtags ≤ `max_chars` | Re-plan the caption once, then fail |
| hashtags | count ≤ `max_hashtags`, each `#[\w]+`, no duplicates | Trim to the cap, warn |
| on_screen_length | each reel chunk ≤ `max_words_on_screen` words | Re-split deterministically |
| reel_duration_estimate | estimated runtime within ±20% of target, **and** at most `max_s − 4` s (headroom for TTS running slower than the estimate) | Over the cap: re-plan with fewer or shorter beats, then fail. Off target only: re-plan once, then warn |
| attribution | no attribution on a `suggested` quote | Strip, warn |
| banned_phrases | caption, hook and CTA contain no phrase from `config/banned_phrases.txt` ("in today's fast-paced world", "unlock your potential", …) | Re-plan once, then warn |
| text_fit (pre-check) | Typography dry-run (§7.3): every text block fits at ≥ min font size in the chosen layout | Switch to carousel or more beats, then fail |

The text_fit gate runs the produce side's layout code without rendering pixels, which breaks the boundary. Resolution: the layout engine (`mcg_core.layout`, pure Python + Pillow font metrics) lives in `mcg_core`, so both halves use it without importing each other.

---

## 7. Stage 2 — Images (ComfyUI at `C:\AI`)

### 7.1 Server lifecycle

1. GET `<base_url>/system_stats`. If it answers, **reuse** the server and never stop it.
2. If nothing answers and `autostart` is true, start `<comfyui_dir>\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --disable-auto-launch --listen 127.0.0.1 --port 8188 <launch_args>`, with stdout and stderr to `.mcg/comfyui.log`. Poll `/system_stats` up to a bounded count. Stop the whole process tree when the images stage ends.
3. If autostart is false, or the start fails, the error names the path tried, the log file and `run_nvidia_gpu.bat` as the manual alternative.

A lock file in `.mcg/` stops two `mcg-produce` runs from both trying to start a server. MyManhuaGenerator's managed server, if running, is just "something answers".

### 7.2 Workflows

Image generation is driven by **API-format workflow templates** (JSON exported from ComfyUI's "Save (API)"), with a small binding file naming which node inputs take the prompt, negative, seed, width, height and (P1) reference image. The output node is replaced at load time with `SaveImageWebsocket`, so nothing is written to ComfyUI's output folder (§2.3).

```yaml
# packages/mcg-produce/src/mcg_produce/workflows/zimage_turbo.yaml
id: zimage_turbo
template: zimage_turbo.api.json
bind:
  prompt:   { node: "6",  input: "text" }
  negative: { node: "7",  input: "text" }        # Z-Image Turbo runs at cfg 1; kept for parity
  seed:     { node: "3",  input: "seed" }
  width:    { node: "5",  input: "width" }
  height:   { node: "5",  input: "height" }
output_node: "9"
models:                                          # checked under <comfyui_dir>\ComfyUI\models
  - diffusion_models/z_image_turbo_int8_convrot.safetensors
  - text_encoders/qwen_3_4b_fp8_mixed.safetensors
  - vae/ae.safetensors
```

**Shipped workflows (v1)** use only models already present in `C:\AI`:

| Workflow | Models (already present) | Use |
| --- | --- | --- |
| `zimage_turbo` (default) | Z-Image Turbo int8, Qwen3-4B fp8 text encoder, `ae` VAE | Photoreal and cinematic backgrounds. Few steps. Strong prompt adherence |
| `sd15` (fallback) | `Counterfeit-V3.0_fix_fp16` (SD1.5) | Illustrated or anime looks. Measured at ~16 s per 30-step image on this GPU (from `comfyui.log`) |
| `gradient` | none (Pillow) | `abstract_gradient` preset. No GPU |

**Bring your own workflow:** the operator drops `<id>.api.json` + `<id>.yaml` in `config/workflows/` and sets `comfyui.workflow: <id>`, or sets one per style preset (`workflow:` key). `doctor` validates the bindings and the model files.

**Sizing on 4 GB.** Images render at the target aspect, capped at `max_pixels`, then are resized with Lanczos to the output size: post 1080×1350 renders as ~912×1140, and reel 1080×1920 as ~768×1365. If ComfyUI reports out-of-memory, the image is retried once at 75% of the pixel count, then the piece (not the batch) fails with the error. **Measured (M0, RTX 3050 Laptop, 4 GB):** Z-Image Turbo at ~1 MP (912×1136, 768×1360) runs without `--lowvram`: ~25 s per image warm, ~90 s for the first image of a run (model load), and ~55 s for the managed server to start. Nothing is written to ComfyUI's `output/` (verified: its entry count is unchanged across a run).

**No text in images.** Every preset's negative prompt excludes text, and positive prompts describe scenes, never words. All quote text is drawn by the typography stage (§7.3). Diffusion models misspell, and Mode A forbids misspelling.

### 7.3 Typography (Pillow, deterministic)

Shared by posts and reel cover/text frames. Lives in `mcg_core.layout` (metrics) and `mcg_produce.typography` (pixels).

- **Fit:** text is wrapped by measured width, not character count, and shrunk from the preset's max size down to the minimum (post 44 px, reel 54 px at 1080 width) until it fits the text box. If it does not fit at the minimum, the text_fit gate fails (§6.7).
- **Balanced wrapping:** line breaks minimise raggedness and never leave a single word on the last line (no widows), within the fit constraint.
- **Emphasis:** words listed in `layout.emphasis` are drawn in the accent colour or accent font. Their spelling and order are untouched.
- **Legibility:** the text box's background region is measured. If the WCAG contrast ratio of text against the region's 90th-percentile luminance is below 4.5:1, a scrim is added (the preset's `scrim`: radial, gradient-bottom or box), stepping opacity until the ratio passes, up to 0.75. If it still fails, the text colour is inverted.
- **Safe zones:** posts keep text inside the central 1080×1080 (so the profile grid's crop never cuts it) unless the preset says otherwise. Reels keep text inside `reel.safe_zone`.
- **Watermark:** the brand handle at `brand.watermark.position`, small, at the configured opacity, inside safe zones.
- **Attribution** (Mode A, when given): under the quote, body font, 60% of the quote's size, prefixed with "— ".

---

## 8. Stages 3–4 — Voice, Posts and Reels

### 8.1 Voice — Kokoro at `C:\AI\kokoro`

- `kokoro-onnx` loads `C:\AI\kokoro\kokoro-v1.0.onnx` and `voices-v1.0.bin`, read-only, once per process. *Measured (M0): loads in ~1.5 s; 54 voices; `am_michael` at speed 0.95 speaks 148 wpm; synthesis runs on the CPU at roughly real time, in parallel with the GPU's image work.*
- **One WAV per beat** (24 kHz mono), with `lead_in_ms` and `tail_out_ms` of silence. The beat's measured duration drives the timeline (§8.2).
- **Text normalisation before speech, not on screen:** numbers to words, "&" to "and", and stripped emoji. The on-screen text stays as written. The VO text in `piece.json` is unchanged too: normalisation is applied to a copy, so the verbatim gate still compares against the original.
- **Instagram background styles** groups simple backgrounds and AI-generated scenes. Show readable names, optional descriptions and suggested themes for built-in and custom presets. Keep IDs and workflows in an expandable section. This guide leaves automatic style selection unchanged.
- **Voices** in Instagram Settings shows separate Instagram and Manhua selectors, current defaults and local playback controls. Manhua Settings also offers a Kokoro preview. Generate a temporary WAV using the selected workspace's model directory, speed and language. Reject unavailable voices. Playback must leave settings unchanged and use no paid service.
- Saving one workspace must leave the other unchanged after reload. Instagram stores its local default in `.mcg/instagram-voice.txt` for new plans, preserving existing reel assignments and explicit config files. Saving Manhua from the shared selector activates Kokoro through the validated production settings file. Existing production snapshots remain unchanged.
- `mcg-produce voices [--sample "text"]` lists the voices in `voices-v1.0.bin` and, with `--sample`, writes one WAV per voice into `.mcg/voices/` for auditioning. The default is `am_michael` (deep male, confirmed in Q2). `am_onyx`, `am_fenrir`, `bm_george` and `bm_lewis` are alternatives a batch or piece can choose (`--voice`).
- Per-beat retry once on failure, then the reel fails with the beat named.

### 8.2 Reel timeline

```
beat_duration = max(vo_duration, min_beat_s)       # min_beat_s = 1.6 (hook), 1.2 otherwise
beat_start(i)  = Σ beat_duration(j < i)
clip_length(i) = beat_duration(i) + crossfade_s     (the last: + end_hold_s)
reel_duration  = Σ beat_duration + end_hold_s (0.8)
```

**The under-a-minute cap is hard.** If the measured `reel_duration` exceeds `max_s` (59 s), `mcg-produce` first tightens the timeline (end hold to 0.3 s, beat padding to its minimum, crossfades kept). If it is still over, it raises the voice speed in 0.05 steps up to `speed + 0.1`. If it is still over, the reel **fails** with its measured length and suggests `--framing light`, fewer body beats or a shorter quote. It never exports a reel of 60 s or more, and never cuts words.

Below the cap, a measured duration more than 25% over `target_s` only warns.

### 8.3 Reel visuals (default: stills + motion, FFmpeg)

- Each beat with an `image_prompt` gets one ComfyUI still (§7.2). A CTA beat without one reuses the previous beat's image, darkened with a blur.
- **Ken Burns** per beat: slow zoom in or out, plus a small drift, alternating direction beat to beat. The image is supersampled to `supersample_width` before `zoompan` so motion does not shimmer (ported from Manhwa). The quote beat always gets the slowest move.
- **Transitions:** crossfade `duration_s` between beats. A hard cut is allowed on the hook-to-body boundary when the preset says so.
- **Finish:** optional film grain and vignette per preset. Built: the grain is baked into each still (numpy) and the vignette into a static frame layer with the watermark, because FFmpeg's temporal `noise` and per-frame `vignette` doubled a clip's render time. Text layers are converted to `yuva420p` once and repeated with the `loop` filter, then overlaid in yuv420. That cut a 6 s clip from ~18 s to ~3 s. A 25 s reel renders in ~40 s once its images and voice exist.

### 8.4 Reel motion: Ken Burns only (decided)

**Operator decision, 2026-10-27: the zoom effect is enough for now.** v1 reels animate every beat with Ken Burns (§8.3) and nothing else. There is no image-to-video stage, no video model, and no `reel.motion` choice to make. AI-animated clips are a future item (§17).

To keep that door open cheaply, the timeline treats a beat's visual as "a still plus a move" behind one function (`reel.visual_for(beat)`). A later image-to-video clip would slot in there, without changing the timeline, text or audio code.

### 8.5 Reel text and captions

- On-screen text is drawn by Pillow onto transparent PNG layers (the same `mcg_core.layout` lines the text_fit gate checked, emphasis and scrim included) and composited by FFmpeg with a 0.15 s alpha fade-in. *Built this way rather than as ASS subtitles, so the rendered text is exactly the text the gate measured.*
- `captions.style: phrase` (v1): each beat's `on_screen` text appears as a block of at most `max_words_on_screen` words, fading in over 120 ms at the beat start and holding until the beat ends.
- `captions.style: word` (P1): word-by-word highlight. It needs word timings, which `kokoro-onnx` does not return. Options are character-proportional estimates (cheap, imprecise) or forced alignment (accurate, adds a model). Decided in M0.
- The **quote beat** shows the full locked quote, revealed line by line in time with the VO's clause boundaries (estimated proportionally within the beat).
- `captions.srt` with the VO text is written beside the reel for accessibility. Instagram can also auto-caption.
- All text stays inside `reel.safe_zone`.

### 8.6 Reel audio

- VO beats are concatenated on the timeline, normalised to `-14 LUFS` integrated and `-1.5 dBTP` with two-pass `loudnorm`, and encoded AAC 192k at 48 kHz.
- **Music bed (P1, off by default):** if `reel.music.enabled` and `folder` points at the operator's own royalty-free tracks, one track is chosen (not repeated within a batch), looped or trimmed to length, faded at both ends, and ducked under the VO with `sidechaincompress` to `duck_db`. Licensing is the operator's responsibility. The default expectation is that music is added in the Instagram app, which licenses it.

### 8.7 Posts and export

**Post** = ComfyUI background (or gradient) + typography (§7.3) → JPEG q=92 (or PNG), sRGB, no EXIF beyond colour profile. A carousel has the hook slide first, the quote slide (or quote split across slides), and a CTA slide last, all sharing one style preset and palette with consistent text placement.

**Reel** = 1080×1920, 30 fps, H.264 High, `yuv420p`, CRF 20, `+faststart`, AAC 48 kHz. Verified with ffprobe after render: dimensions, fps, codec, duration within ±0.2 s of the timeline, audio present, and loudness within ±1 LU of target.

**Cover** = the cover beat's still with the cover text in the accent font, 1080×1920, with the cover text inside the central 1080×1440 (the profile grid's 3:4 crop).

**Export folder**, one per piece, flat and upload-ready:

```
export/p01-discipline-is-choosing/
    post_01.jpg [post_02.jpg …]
    reel.mp4
    reel_cover.jpg
    caption_post.txt      caption + blank line + hashtags, ready to paste
    caption_reel.txt
    alt_text.txt
```

On export, the piece is appended to `history.jsonl` (§6.6).

### 8.8 Regeneration

Every asset is keyed by a hash of its inputs (prompt, seed, workflow, size, voice, text), as in Manhwa's `config_hashes`, so a rerun redoes only what changed.

```
mcg-produce regen --batch <b> --piece p01 --slot post.1      # one post background, new seed
mcg-produce regen --batch <b> --piece p01 --slot reel.b2     # one beat image, new seed
mcg-produce regen --batch <b> --piece p01 --voice bm_george  # re-voice the reel
mcg-produce run   --batch <b> --piece p01                    # rebuild after hand-editing piece.json
```

`--prompt "…"` on `regen` overrides a slot's image prompt for that redraw and writes it back into `piece.json`. That is the one write `mcg-produce` makes to the contract, and it is recorded in `provenance.edits`.

---

## 9. Error Handling & Resumability

- **Exceptions** follow the Manhwa hierarchy (`ConfigError`, `DependencyError`, `ProviderError`, `ProviderBadResponse`, `AssetValidationError`, `BundleError`) with the same exit codes, so `mcg-web` can reuse its run-outcome translation.
- **Retry:** network and subprocess calls go through `call_with_retry` (tenacity). LLM calls retry on transport errors and schema-invalid replies (up to 2 repairs). ComfyUI calls retry on connection errors, not on execution errors, which are reported with the node and message.
- **Partial failure:** a failed piece never fails the batch. `run_summary.json` lists each piece as `done | failed (reason) | skipped`. The process exits non-zero if any piece failed, so a script notices.
- **Resume:** `mcg-produce run` on a batch skips every asset whose hash matches. An interrupted batch is simply run again.
- **Missing local tools:** a missing ComfyUI, Kokoro file or model is a `DependencyError` naming the expected `C:\AI` path and stating that this project does not install it. It is raised at startup (`doctor` checks), never midway.

---

## 10. Cost & Usage Accounting

Codex, Claude Code and Antigravity use the selected CLI account. Calls record usage in `usage.jsonl`. Review totals with `mcg-content show <batch> --what usage`. Codex records token counts when available and marks cost information as partial. The `llm.max_calls` limit defaults to 60 per command.

Expected call counts: `suggest` 1, `more` 1, `plan` 1 per piece plus ≤ 2 repairs. A typical 7-piece week is about 10–20 calls.

---

## 11. CLI Specification

### 11.1 Primary workflow

```bash
# Mode B: suggest → select → plan → produce
mcg-content suggest --theme "discipline over motivation" --tone stoic --count 12 -o batches/w44
mcg-content select  batches/w44 --pick 2,5,7,11 --formats post,reel
mcg-content plan    batches/w44
#   read pieces/*/piece.json, edit any wording around the quotes if wanted
mcg-produce run     --batch batches/w44

# Mode A: provide → plan → produce
mcg-content provide --file my_quotes.txt --formats reel -o batches/w44-mine
mcg-content plan    batches/w44-mine --framing none
mcg-produce run     --batch batches/w44-mine
```

### 11.2 `mcg-produce`

```
mcg-produce run     --batch <b> [--piece <id>] [--only post|reel] [--workflow <id>] [--voice <v>]
mcg-produce regen   --batch <b> --piece <id> (--slot <slot> [--prompt "…"] | --voice <v>)
mcg-produce models  [--download KEY]     # inventory or one download
mcg-produce voices  [--sample "text"]
mcg-produce doctor  [--json]                                     # free; checks §2.1 and §2.3
mcg-produce styles [--json]                                      # list presets and workflows
```

### 11.3 Exit codes

As MyManhuaGenerator: 0 success, 1 a piece failed, 2 config, 3 dependency, 4 provider, 12 bundle/contract, 130 interrupted.

---

## 12. Web Module (`mcg-web`)

*Built (M4): `mcg-web serve`, port 8090, every screen below. Job records are JSON files under `.mcg/jobs/` (not SQLite). One run per batch and one `mcg-produce` run at a time server-wide. A POST with a foreign `Origin` is refused.* Same posture as `mnp-web`: FastAPI, server-rendered Jinja, loopback by default, runs `mcg-content` and `mcg-produce` as subprocesses, SSE progress, job index in SQLite, secrets redacted, no GET writes. Ported run backend (§4.4).

### 12.1 Screens

The launcher, Instagram and Manhua use the same Manhua stylesheet for system light and dark themes, navigation, typography, panels, tables and form controls. Instagram adds styles for media previews and workflow-specific controls. Provide visible keyboard focus, a skip link and active navigation. Keep wide tables scrollable within the page on phones. Instagram Settings links directly to each section. The screen paths below are relative to the Instagram mount at `/instagram`.

| Screen | What it does |
| --- | --- |
| **Library** (`/`) | Batches, newest first. Each shows mode, theme, piece count, status, and thumbnails of finished posts and reel covers |
| **New batch** (`/new`) | A tab switch between **Provided** (textarea, one quote per line, optional `— attribution`; formats; framing) and **Suggested** (theme, tone, audience, avoid list, count; backend radio: Codex / Claude Code / Antigravity, with readiness from `providers --json`) |
| **Pick** (`/batch/<id>/pick`) | Mode B. Candidate cards in a grid with text, tone tags, fit, cliché risk, a "resembles" warning and a history-duplicate warning. Checkbox to select, click-to-edit the text, **More like these** (`more --like`), **More, with a note**. **Lock selection** writes `selection.json` |
| **Plan review** (`/batch/<id>`) | Per piece: the locked quote (read-only, padlock icon), caption, hashtags, reel beats as a table (VO / on-screen / image prompt), style preset dropdown. Editable fields re-run `gates` on save. **Produce** starts `mcg-produce run` |
| **Piece** (`/batch/<id>/<piece>`) | The rendered post (carousel pager) and reel player with safe-zone overlay toggle. **Redraw** per image slot (optional new prompt), **Re-voice** with a voice dropdown, **Copy caption**, **Open export folder** |
| **Runs** (`/jobs`, `/jobs/<id>`) | Job history, logs, stop control and download progress |
| **Settings** (`/settings`) | Model inventory and downloads, media diagnostics, writer discovery, voices, styles and workflows |

### 12.2 Rules carried over

- Every run the web starts is reproducible from a terminal. `argv.json` holds the pasteable command line.
- Locked quote text is never an editable field anywhere after `select` or `provide`. Changing a quote means a new selection.
- The web never writes into `C:\AI`, and nor does anything it runs.

---

## 13. Non-Functional Requirements

| ID | Requirement |
| --- | --- |
| NFR1 | **4 GB VRAM floor.** Every shipped workflow and default fits the RTX 3050 Laptop (4 GB). Larger cards just run faster |
| NFR2 | **`C:\AI` is read-only to this project** except the contained writes listed in §2.3 and 2.4. A test asserts the tree's file listing and mtimes are unchanged across a full offline run with a stub server pointed at a temp copy |
| NFR3 | Post produced in ≤ 1.5 min, 25 s reel in ≤ 6 min, on this machine, warm ComfyUI. *Measured: post ≈ one image (~25 s) + typesetting; 25 s reel with 6 images ≈ 2.5 min images + ~40 s render. A 2-piece batch from cold (server start, model load) took 6 min.* |
| NFR4 | 7-piece batch (7 posts + 7 reels) produced unattended in ≤ 45 min |
| NFR5 | `mcg-content` installs and runs without FFmpeg, ComfyUI, Kokoro or a GPU. `mcg-produce` without `codex`, `claude` or `agy` |
| NFR6 | No network calls from `mcg-produce` other than to ComfyUI on loopback |
| NFR7 | Deterministic re-render: the same `piece.json`, seeds and workflow give byte-identical typography and the same images (subject to ComfyUI's own determinism) |
| NFR8 | All tests offline: stub LLM CLI, stub ComfyUI HTTP/WS server, Kokoro faked behind the protocol, FFmpeg used for real where present (skipped otherwise) |
| NFR9 | Secrets and the `.env` never appear in logs, events, `argv.json` or the web UI (ported redaction) |
| NFR10 | Every text file LF, `ruff check`, `ruff format --check`, import-linter and pytest via `bash scripts/check.sh`. No CI, as in the sibling project |

### 13.1 GPU and concurrency model

One GPU and one ComfyUI queue. Images are submitted one at a time (`image_workers: 1`), voice runs in parallel on the CPU (`tts_workers: 2`), and FFmpeg renders run after a piece's assets exist (`render_workers: 2`, CPU). With `autostart`, the server stays up for the whole batch, not per piece, so model load is paid once.

---

## 14. Testing & Acceptance

### 14.1 Test layers

- **Unit:** layout and fit, wrapping, contrast and scrim, verbatim gate (including Unicode and quote-mark cases), timeline arithmetic, seed derivation, history similarity, workflow binding.
- **Contract:** `piece.json` schema round-trip. Plan output from recorded LLM replies (fixtures recorded from real `claude_cli` and `agy` runs, as in Manhwa).
- **Provider:** `codex_cli`, `claude_cli` and `antigravity_cli` against stub binaries. ComfyUI client against a stub HTTP+WS server that returns a PNG over the websocket. Kokoro behind the protocol.
- **Render:** posts compared against golden PNGs (typography only, over flat backgrounds). Reels checked with ffprobe for shape, duration and loudness.
- **Boundary:** import-linter contracts. A test that `mcg-content` imports with Pillow absent. The NFR2 `C:\AI` immutability test.
- **Web:** route tests with the stub children, and no-write-on-GET snapshots.

### 14.2 Acceptance criteria (v1)

1. Mode A: 5 quotes from a file → 5 posts + 5 reels exported. Every quote appears exactly in each post image (checked by the render log of drawn strings), each reel's on-screen text and each reel's VO script.
2. Mode B: `suggest --count 12` → 12 candidates, none attributed. `more --like` adds a round without losing the first. `select` with one edit locks the edited text. Production follows as in (1).
3. Codex, Claude Code and Antigravity each complete (1) and (2) when selected through the CLI and the web UI.
4. After a full batch, `C:\AI` is unchanged apart from §2.3 and 2.4's contained writes, and nothing is new in ComfyUI's `output/`.
5. With ComfyUI not running, `run` starts it from `C:\AI`, produces, and stops it. With ComfyUI already running, `run` reuses it and leaves it running.
6. Every reel is 1080×1920, 30 fps, H.264/AAC, -14 ±1 LUFS, with all text inside the safe zone. Every post is 1080×1350 (or the configured size) with text inside the central square.
7. Contrast ≥ 4.5:1 on every text block across 20 pieces spanning all presets.
8. Regenerating one beat image changes only that image and re-renders only that reel.
9. Settings and the CLI identify missing files and size mismatches. Downloads reject unknown keys, failed validation and attempts to replace existing files. Production never downloads automatically.
10. NFR3 timings met, or the measured figures are written into this PRD with the gap.
11. No exported reel is 60 s or longer. A piece planned past the cap is re-planned or fails, and is never exported over it.

---

## 15. Risks & Mitigations

| Risk | Likelihood | Mitigation |
| --- | --- | --- |
| Z-Image Turbo too slow or out of memory on 4 GB | Medium | M0 measures first. `sd15` fallback works today. `max_pixels` and OOM step-down (§7.2). Bundled SD 1.5 checkpoint (§2.4) |
| Ken Burns-only reels look static beside competitors' animated ones | Medium | Varied moves per beat, animated text, crossfades, grain and vignette per preset. The `visual_for` seam (§8.4) leaves room for AI clips later |
| Download changes a shared file | Low | Fixed catalog, temporary staging, validation and refusal to overwrite |
| Reels run over the 59 s cap | Low | Plan-time estimate with 4 s headroom. Measured hard cap with tighten, then speed, then fail (§8.2). Never exported over |
| AI imagery looks generic or repetitive | High | Style presets, batch spread, history de-prioritisation, per-slot redraw, bring-your-own workflow |
| LLM output clichéd ("rise and grind") | High | Banned-phrase list, cliché-risk field, history in the prompt, operator selection in Mode B |
| Misattributed or plagiarised quotes | Medium | No attribution on generated lines. `resembles_known` flag. Mode A attribution is the operator's |
| Kokoro voice sounds flat for "hype" content | Medium | Voice audition, per-batch voice choice, `speed`. Phrase-level pauses through punctuation in VO lines. Revisit if not acceptable after M3 |
| Text rendered inside images by the diffusion model | Medium | Negative prompts. Scene-only positive prompts. Redraw. (P2: OCR check) |
| Instagram spec changes (sizes, hashtag cap, safe zones) | Medium | All in config, not code (§3.2) |
| Font licensing | Low | Operator supplies fonts. Defaults are SIL OFL families (Playfair Display, Inter, Anton) |
| Collision with MyManhuaGenerator over ComfyUI | Low | Reuse-if-running. Never stop a server this project did not start. Start lock in `.mcg/` |

---

## 16. Roadmap / Milestones

| Milestone | Scope | Exit |
| --- | --- | --- |
| **M0: Spikes** — *done 2026-10-27* | (a) Z-Image Turbo via the API with `SaveImageWebsocket` on 4 GB: ~25 s per image warm, no `--lowvram` (§7.2). (b) `am_michael` at 0.95: 148 wpm (§8.1). (c) Captions: phrase-level with line-by-line quote reveal timed by word position (§8.5). (d), (e) `models.yaml` and upscaler comparison: deferred during M0. (f) Ken Burns: ~3 s per 6 s clip at 3240 supersampling once overlays were optimised (§8.3) | Numbers written into §7.2, §8.1, §8.3, NFR3 |
| **M1: Words** | `mcg-core`, ported LLM backends, `provide`, `suggest`, `more`, `select`, `plan`, gates, history, `show`, `providers`, `schema` | Acceptance 2 and 3 on the content side; boundary tests pass |
| **M2: Posts** | ComfyUI client + managed server, workflows, typography, post export, `doctor`, model inventory and downloads, `regen` for posts | Acceptance 1 (posts), 4, 5, 7, 9 |
| **M3: Reels** | Kokoro, timeline, Ken Burns, ASS text, loudness, cover, reel export, `regen` for beats and voice | Acceptance 1 (reels), 6, 8, 10 |
| **M4: Web** | All §12 screens on the ported backend | Every CLI flow doable from the browser |
| **M5: P1 extras** | Carousels polish, music bed, word-level captions, bring-your-own workflow UI | Per feature |

---

## 17. Future (post-v1)

- Upload and schedule through the Instagram Graph API (business/creator account, an access token in `.env`). That would be the first outward-facing action, behind an explicit confirmation per piece.
- Content calendar: plan N weeks of themes, one batch per week.
- Hindi and other languages: Kokoro ships Hindi voices (`hf_*`, `hm_*`), but fonts, wrapping and VO normalisation would need work.
- AI-animated reel clips through a ComfyUI image-to-video model (for example Wan 2.2 TI2V-5B or LTX-Video 2B, quantised for 4 GB) added with the model downloader. Deferred by the operator on 2026-10-27: Ken Burns is enough for now. It would plug into `reel.visual_for` (§8.4). It needs a feasibility measurement on this GPU, and probably a custom node, which would widen the model downloader's write scope.
- OCR check that generated images contain no stray text.
- Character or brand-mascot consistency across posts through IP-Adapter (already installed for SD1.5).
- Repurposing: the same batch exported as YouTube Shorts or TikTok (same 9:16 output, different caption rules).

---

## 18. Open Questions for the Operator

| # | Question | Answer / default |
| --- | --- | --- |
| Q1 | Instagram handle, and brand fonts and colours? | **Deferred** (operator, 2026-10-27). `@yourhandle` placeholder, the OFL fonts listed in §3.2 and neutral palettes until decided. All are config, so nothing waits on it |
| Q2 | Preferred voice? | **Answered:** deep male, `am_michael` at speed 0.95 |
| Q3 | Default reel length and framing? | **Answered in part:** every reel under 1 minute (59 s hard cap). Default target 25 s, `light` framing |
| Q4 | May the app add files to the shared AI installation? | Yes. Only operator-requested downloads of missing ComfyUI and Kokoro catalog files (section 2.4). |
| Q5 | Default post shape: 4:5 (1080×1350) or 3:4 (1080×1440, matching the current profile grid)? | 4:5, with text kept in the central square so either crop works |
| Q6 | Hashtag count per post? | 5. Configurable up to 30 |
| Q7 | Which writer is the default? | Claude Code with `claude-sonnet-5-5` at medium effort. Codex uses `codex-default`. Antigravity maps the default to Gemini Flash at the configured effort. |
| Q8 | Typical batch size, and how often? | 7 pieces, weekly |
