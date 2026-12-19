# Using MyContentGenerator

One local server hosts Instagram and Manhua. Start at the chooser and switch workflows using the brand link. Each library and run history is independent.

The launcher and all four workspaces follow your system color scheme. The top bar highlights the current screen. On a phone, swipe the navigation row to reach more screens. In Instagram Settings, use the section links to jump to local models, machine checks, writers, voices or background styles. Open a run to see its log and expand **Terminal command** to copy the command.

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
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\mcg-produce.exe doctor        # checks the model folder, ComfyUI, Kokoro, FFmpeg, fonts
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

Open [the chooser](http://127.0.0.1:8090). Use a second activated terminal for CLI commands while the server runs. Press Ctrl+C in the server terminal to stop it.

## Kids Stories workflow

Open [Kids Stories](http://127.0.0.1:8090/kids/).

1. Under **Plan the story**, choose a **Target video length** of 30, 60 or 90 seconds or 2, 3, 5 or 10 minutes. Choose **Video orientation** for landscape (16:9), portrait (9:16) or square (1:1). Defaults are 2 minutes and landscape.
2. Choose a fox, rabbit or bear and a style (Adventure, Mystery, Comedy or Bedtime). Enter an idea and choose **Draft with Codex**. This uses your Codex account. You can also skip drafting and paste your own title and story.
3. Under **Review the story**, edit the full text. Only the story text is spoken. Expand **Improve this story** to give revision notes and select **Revise with Codex**. This sends your title, text and notes to Codex. Expand **Compare with previous draft** to check changes. The word count and reading time use about 130 words per minute. Changing the length updates the word goal. Draft again or edit the story to match it. Production adjusts speech tempo between 85% and 120% of the recorded pace. A large mismatch will change the final runtime to keep the full narration.
4. Under **Produce the video**, choose an English narrator and use **Preview voice**. **Generate story video** builds the animation locally from the approved text. Mention locations and actions naturally. For example, ?Pip hopped to the pond. She waved.? produces a hop and a wave beside the water. The renderer recognizes a meadow, forest, pond and moonlit hill, with walking, hopping, waving, dancing, resting and sleeping. Other details may only be heard in the narration.
5. Open **Storybooks** to play the MP4 or download the video, WAV narration, story text and scene images. Install Kokoro under [Local models](http://127.0.0.1:8090/instagram/settings#local-models) and ensure FFmpeg is available. Keep `kids-stories/` and `.mcg/kids/` together when backing up.

## Podcast workflow

Open [Podcast](http://127.0.0.1:8090/podcast/). Enter a topic, select a target of 1, 3, 5 or 10 minutes and choose **Draft with Codex**. This sends the topic to your signed-in Codex CLI and uses your account allowance. Timing is approximate. Review the draft for accuracy and edit it before rendering.

Alternatively, paste an English script directly in **Conversation**. Use one turn per line with the speaker's name followed by a colon. For example,

```text
Alex: How do you remember a good idea on a walk?
Sam: I record a ten-second voice memo before I forget.
Alex: What happens to the memo when you get home?
```

Enter an episode title. Choose distinct voices in order of first appearance. **Generate episode** uses local Kokoro and FFmpeg. Follow progress, play the result or download the MP3 and transcript. Return to **Episodes** to reopen a run. If voices are missing, install Kokoro under [Local models](http://127.0.0.1:8090/instagram/settings) and refresh. Keep `podcasts/` and `.mcg/podcast/` together when backing up episodes and their job records.

## Manhua workflow

1. Select **Manhua** on the [chooser](http://127.0.0.1:8090/). The [story library](http://127.0.0.1:8090/manhua/) starts empty on a new setup.
2. For a fresh clone, supply your private protected-name list in `config/protected_names.local.txt`, one name per line. The list stays outside Git. The local migration retained this file. Check writer availability with `mnp-story providers --json`.
3. Select **New story**, enter a premise and choose a writer. Start with an outline if you want to review the direction before generating chapters. Review the estimate and confirm only when ready. Codex uses your CLI login. Its estimates use fallback figures and are not a provider invoice.
4. Follow **Runs**. Open a story to inspect chapters, edit scenes and validate. **Presets** stores reusable writing settings.
5. In [Manhua Settings](http://127.0.0.1:8090/settings), select narration and image providers. For local production use Kokoro and ComfyUI. The default Manhua checkpoint corresponds to the `counterfeit` download under [Local models](http://127.0.0.1:8090/instagram/settings). Placeholder cards are also available. Check for paid services before confirming production.
6. Open **Produce**, select a validated story, review the output and cost, then confirm. The unified server prevents concurrent media jobs across workspaces. Independent CLI processes are outside that guard.
7. Open [Outputs](http://127.0.0.1:8090/outputs), choose a project and select a video or chapter to play. Download videos, captions, the thumbnail, transcript, chapter markers, character notes and metadata as available. Refresh after rendering. If a project is missing, check that its files are directly under `projects/<project>/04_output/` or its `chapters/` and `captions/` folders. Custom output roots are outside this view.

Preview a story plan from PowerShell without generating a story or calling a writer.

```powershell
mnp-story generate --premise "A mapmaker charts the dreams of a city." --provider codex_cli --dry-run --json
```

The Manhua story generator accepts a minimum of 10 minutes per part. For a short test, use a 10-minute duration and a 5-minute chapter length. Check the plan with `--dry-run` first. To resume an interrupted writing run, repeat its original command with `--resume` and the same output directory.

Stories live under `stories/`, media projects under `projects/` and local Manhua settings, presets and run logs under `.mnp-web/`. Back up these folders and the private name list separately. Until you save a model folder, the unified server uses the Instagram AI root for Manhua unless `MNP_LOCAL_AI_DIR` overrides it. Configure optional provider credentials locally. The migration does not copy old credentials, stories or output files.

## Instagram workflow

Choose [Instagram](http://127.0.0.1:8090/instagram/). **New batch** has two tabs:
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

To choose narration, open [Voices](http://127.0.0.1:8090/instagram/settings#voice-list) after installing both Kokoro files. Select a voice in the Instagram or Manhua card, then press **Preview**. The sample runs locally and may take a few seconds. Listen again with the audio controls or try another voice. Previewing leaves both defaults unchanged.

- **Use for Instagram** sets the default for newly planned reels. Existing reels keep their voice. The local preference in `.mcg/instagram-voice.txt` overrides `tts.voice` for the default configuration. Explicit CLI config files keep their own settings.
- **Use for Manhua** selects Kokoro and saves the voice in `.mnp-web/produce.yaml` for future productions. You can also preview voices and switch providers under **Manhua Settings** > **Narration**.

The **4 GB VRAM** label refers to the bundled Instagram workflows tested on an RTX 3050 Laptop. Kokoro runs on the CPU. Disk sizes in the table below do not predict GPU memory use. Expand **Compare image models for GPUs above 4 GB** for optional workflows, published peak memory figures and links to the benchmark configurations. These alternatives require separate integration.

1. Install ComfyUI Portable separately for generated images. The default root is `C:\AI\comfyui\ComfyUI_windows_portable`. Check for `python_embeded\python.exe`, `ComfyUI\main.py` and `ComfyUI\custom_nodes\websocket_image_save.py`. Keep its embedded Python separate from the project's environment.
2. Open [Settings](http://127.0.0.1:8090/instagram/settings) → **Local models**. Each group appears once. Download each missing component in the group. Instagram uses `comfyui.workflow` and includes Kokoro when `content.formats` contains `reel`. Manhua adds matching shared files for local ComfyUI and Kokoro when those providers are selected. Placeholder images require no checkpoint. After changing providers, use **Check again**.
3. Watch the percentage and transferred size beside the file. After verification, **Installed**, the installed file count and machine checks update automatically. Reopening Settings reconnects to an active download. If a download fails, read the error and choose **Retry**. The **Runs** page still holds the full log. Run `mcg-produce doctor` for installation, workflow, voice, font and FFmpeg checks.

| Group | Download keys | Approximate total |
| --- | --- | --- |
| `zimage_turbo` (default) | `zimage`, `qwen`, `vae` | 12.17 GB |
| `sd15` (alternative) | `counterfeit` | 2.13 GB |
| `kokoro` | `kokoro`, `voices` | 354 MB |

The **Model download folder** field at the top of [Local models](http://127.0.0.1:8090/instagram/settings) accepts an absolute local folder such as `D:\AI Models`. Choose the parent folder that holds both tools. Click **Save folder** before downloading. The app creates the folder if needed and checks the new location immediately. Wait for any production or installation jobs to finish before changing it.

| Files | Location under the saved folder |
| --- | --- |
| ComfyUI image weights | `comfyui\ComfyUI_windows_portable\ComfyUI\models\` |
| Kokoro model and voices | `kokoro\` |

Existing files are never moved. Choose the original parent again to reuse them. If you already have ComfyUI running, restart it from the matching installation before generating. The preference is saved locally in `.mcg/model-root.txt`. It takes precedence over environment and per-tool paths for the unified app and default CLI runs from this project. An explicit Instagram `--config` file uses its own paths.

The CLI lists the full catalog, including inactive alternatives. Its `required` flag reflects Instagram defaults only. Run a download command only for a missing key.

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

Open [Instagram background styles](http://127.0.0.1:8090/instagram/settings#background-styles) to browse simple backgrounds and AI-generated scenes. Each built-in style describes the look and suggests themes. The planner chooses styles automatically. Expand **Image models and technical details** to see the preset IDs and workflows.

Style presets live in `packages/mcg-core/src/mcg_core/data/styles/`. To add
your own, drop a YAML file in `config/styles/`. Include an optional `description` for the style card. `mcg-produce styles` lists the presets and `mcg-produce styles --json` returns the catalog used by Settings.
