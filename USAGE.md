# Using MyContentGenerator

Make Instagram posts and reels from motivational quotes, on this machine.
Words come from Codex, Claude Code or Antigravity (billed to your login). Images
come from ComfyUI and the voice from Kokoro, both at `C:\AI`. Video is made
with FFmpeg.

## One-time setup

Run PowerShell from the repository root. If `.venv` already works, skip to [the web UI](#the-web-ui). A fresh checkout needs 64-bit Python 3.13 installed alongside any other Python versions. The local `.runtime` folder is excluded from Git. Keep it if your environment uses it. Select `.venv\Scripts\python.exe` as your IDE interpreter.

```powershell
# Create once with Python 3.13. Keep .runtime if it supplies the interpreter.
if (Test-Path .runtime\python313\python.exe) {
    .\.runtime\python313\python.exe -m venv .venv
} else {
    py -3.13 -m venv .venv
}
. .\.venv\Scripts\Activate.ps1
.venv\Scripts\python.exe -m pip install -e packages/mcg-core -e packages/mcg-content -e packages/mcg-produce -e packages/mcg-web
.venv\Scripts\mcg-produce.exe doctor        # checks C:\AI, ComfyUI, Kokoro, FFmpeg, fonts
.venv\Scripts\mcg-content.exe providers     # checks the codex, claude and agy CLIs
```

Planning works even if media checks fail. Check the requirements for the format and workflow you want. An unused image workflow can remain missing.

## The web UI

In each new PowerShell session, activate the project environment before running the CLI examples.

```powershell
. .\.venv\Scripts\Activate.ps1
python -V
mcg-web serve
```

Open [the library](http://127.0.0.1:8090). Use a second activated terminal for CLI commands while the server runs. Press Ctrl+C in the server terminal to stop it.

**New batch** has two tabs:
your own quotes, or suggestions for a theme. On a suggested batch you tick
candidates (and can reword them) and lock them. Then **Plan** and **Produce**.
On each piece's page you can play the reel (with Instagram's UI zones
overlaid), copy the captions, edit any words except the quote, redraw one
image, or re-voice the reel.

Runs happen in the background, and their logs stream live under **Runs**.
Each run shows the exact command, so you can repeat it in a terminal. Only
one run per batch and one production at a time can go at once (there is one
GPU). The server only listens on this machine (127.0.0.1).

## Choose a writer

Run `mcg-content providers` to check CLI discovery. A ready result confirms discovery, not authentication. Use `codex login status` to check Codex and `codex login` to sign in if needed.

Choose **Codex CLI** under **Written by** when suggesting and planning. In the CLI, specify `--provider codex_cli` on each writing command. To use Codex for CLI commands without that flag, edit the existing `llm` section of `config/mcg.yaml`.

```yaml
llm:
  provider: codex_cli
  model: codex-default
  effort: medium
```

`codex-default` uses the CLI's built-in model choice. Use `--model` for a specific model. The provider ignores user configuration for writing calls and uses your existing login. On Windows it prefers the VS Code extension's native executable over an npm wrapper. Set `CODEX_BINARY` to a full executable path to override discovery.

## Local models

1. Install ComfyUI Portable separately for generated images. The default root is `C:\AI\comfyui\ComfyUI_windows_portable`. Check for `python_embeded\python.exe`, `ComfyUI\main.py` and `ComfyUI\custom_nodes\websocket_image_save.py`. Keep its embedded Python separate from the project's environment.
2. Open [Settings](http://127.0.0.1:8090/settings) → **Local models**. Choose the workflow configured in `comfyui.workflow`. Download each missing file in that group, one at a time. Add both Kokoro files for narration.
3. Follow progress under **Runs**. Return to Settings and click **Check again**. Run `mcg-produce doctor` for installation, workflow, voice, font and FFmpeg checks.

| Group | Download keys | Approximate total |
| --- | --- | --- |
| `zimage_turbo` (default) | `zimage`, `qwen`, `vae` | 12.17 GB |
| `sd15` (alternative) | `counterfeit` | 2.13 GB |
| `kokoro` | `kokoro`, `voices` | 354 MB |

Image weights go under `ComfyUI\models` inside the portable installation. Voice files go to `C:\AI\kokoro`. For another location set `paths.local_ai_dir`, or set `paths.comfyui_dir` and `paths.kokoro_dir` individually before downloading.

The CLI offers the same inventory and downloads. Run a download command only for a missing key.

```powershell
mcg-produce models | ConvertFrom-Json | Format-Table key, group, state, path
mcg-produce models --download voices
mcg-produce doctor
```

Inventory checks file sizes. Downloads validate size and also check SHA-256 for image weights. Existing files are preserved. For a size mismatch, verify the path and move the suspect file aside before retrying. The app reuses an existing ComfyUI server and stops only a server it started itself.

## The workflow

There are three steps: **get quotes → plan → produce**. Each batch lives in
its own folder under `batches/`.

### 1a. Your own quotes (Mode A)

```powershell
mcg-content provide --quote "Discipline is choosing what you want most over what you want now." `
                    --quote "The pain of discipline weighs ounces; the pain of regret weighs tons — Jim Rohn" `
                    -o batches/w44-mine
# Alternative input from a file
mcg-content provide --file my_quotes.txt -o batches/from-file      # one quote per line
```

Each quote is locked exactly as typed, and appears word for word in the
image, the reel's text and the voiceover. A trailing `— Name` (em or en
dash) becomes the attribution, shown under the quote.

### 1b. Suggested quotes (Mode B)

```powershell
mcg-content suggest --provider codex_cli --theme "discipline over motivation" --tone stoic --count 12 -o batches/w44
mcg-content more    batches/w44 --provider codex_cli --like 3,7 --note "shorter, punchier"      # another round
mcg-content select  batches/w44 --pick 2,5,7 --edit '5=Your own wording of candidate 5'
```

Suggested lines are never attributed to anyone. Lines similar to quotes
already posted (`history.jsonl`) are flagged. They are never dropped.

### 2. Plan

```powershell
mcg-content plan batches/w44 --provider codex_cli --framing light
mcg-content show batches/w44                        # one line per piece
```

For provided quotes, substitute `batches/w44-mine` for `batches/w44` from here onward. Planning skips existing plans. Use `--force` only when you intend to replace them, as this can overwrite manual edits and consume writer usage.

Choose `--framing` from `none` (the quote alone), `light` (hook, quote, CTA: the
default) or `full`. `--reel-length 15–55` sets the target, and no reel ever
reaches 60 s.

Review `batches/w44/pieces/*/piece.json` now if you like. You can edit any
caption, hashtag, line or image subject (but not the quote). Then run
`mcg-content gates batches/w44` to re-check it.

### 3. Produce

```powershell
mcg-produce run --batch batches/w44
```

Each export replaces the piece’s previous export folder. Keep manual edits elsewhere. Depending on the selected formats, the files land in `batches/w44/export/<piece>/`: `post_01.jpg`,
`reel.mp4`, `reel_cover.jpg`, `caption_post.txt`, `caption_reel.txt`,
`alt_text.txt` and `captions.srt`.

Typical time on the RTX 3050: about 1 minute to start ComfyUI and load the
model, then about 25 s per image. A reel with 6 images takes about 3 minutes
in total.

### Fixing one thing

Replace `p01-...` with the piece ID from `mcg-content show batches/w44`. Choose a slot that exists in its plan.

```powershell
mcg-produce regen --batch batches/w44 --piece p01-... --slot reel.b2                 # new seed
mcg-produce regen --batch batches/w44 --piece p01-... --slot post.1 --prompt "a lighthouse in a storm"
mcg-produce regen --batch batches/w44 --piece p01-... --voice bm_george
```

Only what changed is redone.

## Settings

Copy `config/mcg.example.yaml` to `config/mcg.yaml` and edit it. It's picked
up automatically. The most useful keys:

| Key | Default | |
| --- | --- | --- |
| `brand.handle` | `@yourhandle` | watermark and CTA |
| `tts.voice` / `tts.speed` | `am_michael` / `0.95` | `mcg-produce voices --sample "Hello" --filter am_,bm_` writes samples to `.mcg/voices/` |
| `llm.provider` / `llm.model` | `claude_cli` / `claude-sonnet-5-5` | `codex_cli` for Codex or `antigravity_cli` for agy |
| `content.caption.max_hashtags` | `5` | |
| `content.reel.target_s` | `25` | 15–55 |
| `comfyui.workflow` | `zimage_turbo` | `sd15` for an illustrated look |
| `post.size` | `[1080, 1350]` | `[1080, 1080]`, `[1080, 1440]` |

Style presets live in `packages/mcg-core/src/mcg_core/data/styles/`. To add
your own, drop a YAML file in `config/styles/`. `mcg-produce styles` lists
them.
