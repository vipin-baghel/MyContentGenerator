# Using MyContentGenerator

Make Instagram posts and reels from motivational quotes, on this machine.
Words come from Claude Code or Antigravity (billed to your login). Images
come from ComfyUI and the voice from Kokoro, both at `C:\AI`. Video is made
with FFmpeg.

## Setup (once)

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e packages/mcg-core -e packages/mcg-content -e packages/mcg-produce
.venv\Scripts\mcg-produce.exe doctor        # checks C:\AI, ComfyUI, Kokoro, FFmpeg, fonts
.venv\Scripts\mcg-content.exe providers     # checks the claude and agy CLIs
```

`doctor` should show every line as `ok`. Nothing under `C:\AI` is ever
copied, moved or changed. If ComfyUI isn't running, it is started from
there for the run and stopped afterwards. If it is already running (for
example from MyManhuaGenerator), it is used and left running.

## The web UI

```powershell
.venv\Scripts\python.exe -m pip install -e packages/mcg-web     # once
.venv\Scripts\mcg-web.exe serve                                 # then open http://127.0.0.1:8090
```

Everything below can be done from the browser. **New batch** has two tabs:
your own quotes, or suggestions for a theme. On a suggested batch you tick
candidates (and can reword them) and lock them. Then **Plan** and **Produce**.
On each piece's page you can play the reel (with Instagram's UI zones
overlaid), copy the captions, edit any words except the quote, redraw one
image, or re-voice the reel.

Runs happen in the background, and their logs stream live under **Runs**.
Each run shows the exact command, so you can repeat it in a terminal. Only
one run per batch and one production at a time can go at once (there is one
GPU). The server only listens on this machine (127.0.0.1).

## The workflow

There are three steps: **get quotes → plan → produce**. Each batch lives in
its own folder under `batches/`.

### 1a. Your own quotes (Mode A)

```powershell
mcg-content provide --quote "Discipline is choosing what you want most over what you want now." `
                    --quote "The pain of discipline weighs ounces; the pain of regret weighs tons — Jim Rohn" `
                    -o batches/w44-mine
mcg-content provide --file my_quotes.txt -o batches/w44-mine      # one quote per line
```

Each quote is locked exactly as typed, and appears word for word in the
image, the reel's text and the voiceover. A trailing `— Name` (em or en
dash) becomes the attribution, shown under the quote.

### 1b. Suggested quotes (Mode B)

```powershell
mcg-content suggest --theme "discipline over motivation" --tone stoic --count 12 -o batches/w44
mcg-content more    batches/w44 --like 3,7 --note "shorter, punchier"      # another round
mcg-content select  batches/w44 --pick 2,5,7 --edit '5=Your own wording of candidate 5'
```

Suggested lines are never attributed to anyone. Lines similar to quotes
already posted (`history.jsonl`) are flagged. They are never dropped.

### 2. Plan

```powershell
mcg-content plan batches/w44                       # captions, hashtags, reel script, image prompts
mcg-content plan batches/w44 --framing full        # hook + 1–3 build-up lines + quote + CTA
mcg-content show batches/w44                        # one line per piece
```

`--framing`: `none` (the quote alone), `light` (hook, quote, CTA: the
default) or `full`. `--reel-length 15–55` sets the target, and no reel ever
reaches 60 s.

Review `batches/w44/pieces/*/piece.json` now if you like. You can edit any
caption, hashtag, line or image subject (but not the quote). Then run
`mcg-content gates batches/w44` to re-check it.

### 3. Produce

```powershell
mcg-produce run --batch batches/w44
```

The upload-ready files land in `batches/w44/export/<piece>/`: `post_01.jpg`,
`reel.mp4`, `reel_cover.jpg`, `caption_post.txt`, `caption_reel.txt`,
`alt_text.txt` and `captions.srt`.

Typical time on the RTX 3050: about 1 minute to start ComfyUI and load the
model, then about 25 s per image. A reel with 6 images takes about 3 minutes
in total.

### Fixing one thing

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
| `llm.provider` / `llm.model` | `claude_cli` / `claude-sonnet-5-5` | `--provider antigravity_cli` uses agy |
| `content.caption.max_hashtags` | `5` | |
| `content.reel.target_s` | `25` | 15–55 |
| `comfyui.workflow` | `zimage_turbo` | `sd15` for an illustrated look |
| `post.size` | `[1080, 1350]` | `[1080, 1080]`, `[1080, 1440]` |

Style presets live in `packages/mcg-core/src/mcg_core/data/styles/`. To add
your own, drop a YAML file in `config/styles/`. `mcg-produce styles` lists
them.
