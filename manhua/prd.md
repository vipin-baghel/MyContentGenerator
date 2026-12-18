> Historical Manhua reference imported with the engine. For current installation, shared settings and launch commands see the [unified usage guide](../USAGE.md).

# Product & Technical Requirements Document

**Project:** Automated AI Long-Form Manhwa Story Video Pipeline
**Project name:** `MyManhuaGenerator`
**Package prefix:** `mnp`, from the original codename *ManhuaNarratorPipe*. Kept deliberately: renaming ninety modules, five distributions, four console scripts and the import-linter contracts buys nothing the repository name does not already give.
**Revision:** 2026-10-22
**Status:** Stage 1 (`mnp-story`), the web module (`mnp-web`) and Stages 2–4 (`mnp-produce`: narration, images through four providers, motion clips, assembly) implemented; consistency QA, the `regen-*` commands and the `mnp` wrapper not built
**Target environment:** Python 3.10+, FFmpeg 6.0+, CLI execution, Windows / macOS / Linux

---

## 1. Overview

### 1.1 Summary

A command-line system that turns a one-line premise into a complete, upload-ready long-form story video — two to four hours of wholly AI-invented narrative in the manhwa style, with AI-written narration, AI voiceover, AI-generated artwork whose recurring characters stay visually consistent across the entire runtime, and slow Ken Burns camera motion.

The story is not an adaptation. Nothing is ingested from an existing manhwa, novel, or anime; the premise is a seed, and everything from the world to the cast to the ending is generated (§6.2.1).

The video is built and delivered as **chapters**: each chapter is a standalone, publishable 10–15 minute MP4, and the pipeline merges them into the full-length file. The operator can ship the merged video, the chapter series, or both.

The system is **two programs**, not one (§4.2). Story generation is cheap, fast, and iterated on; production is expensive, slow, and run once. They communicate through a directory on disk.

A local web module (§12) sits over both as an operator surface. It is built — every screen, Produce included (§12's status) — and it drives the same two programs as subprocesses — so the command line below stays the contract, not a legacy path.

```
$ mnp-story generate --premise "F-rank hunter gets a 100x multiplier system" \
                     --duration 3h -o stories/hundredfold/

  Story bible ......... done   (hook locked, 4 characters, 7-tier ladder)
  Originality ......... pass   (tropes_only)
  Arc outline ......... done   (8 arcs, escalation E→Sovereign)
  Chapter outline ..... done   (15 chapters, ~12m each)
  Script .............. done   (15/15 chapters, 26,728 words)
  Continuity audit .... done   (3 contradictions found and fixed)
  Quality gates ....... pass   (repetition 0.7% · 31/31 threads closed)

[OK] stories/hundredfold/  —  $31 · 2h 48m · read transcript.txt

$ mnp-produce run --story stories/hundredfold/ -o projects/hundredfold_run1/

  Narration ........... done   (720 clips, 2h 58m 11s)
  Characters .......... done   (5 principal, 9 recurring, 21 sheets)
  Images .............. done   (720 scenes, mean consistency 0.86)
  Chapters ............ done   (15 files, 04_output/chapters/)
  Merge ............... done

[OK] projects/hundredfold_run1/04_output/final_video.mp4
     3h 00m 04s · 1920x1080 · 4.92 GB · 15 chapters · $50.59
```

### 1.2 Problem statement

Long-form story videos (2–4 hours) substantially outperform short recaps on watch-time-driven recommendation, and the format is dominated by channels producing one such video every week or two by hand. Hand-producing four hours takes 60–100 hours of work, so cadence — not idea supply — is the binding constraint.

Automation at ten minutes is a scripting exercise. Automation at four hours is a different problem, because three things that are free at short length become the entire difficulty:

- **Narrative coherence.** 36,000 words generated piecewise will contradict itself unless continuity is tracked as explicit state.
- **Escalation.** Progression-fantasy audiences leave when stakes plateau. Escalation has to be planned and verified, not hoped for.
- **Repetition.** LLM prose reuses phrasing and set-pieces. Tolerable across 45 scenes, unbearable across 900.

This document treats all three as engineering requirements with measurable gates, not as prompt-writing advice.

### 1.3 Goals

| ID | Goal | Measure of success |
| --- | --- | --- |
| G1 | End-to-end automation from premise to merged long-form MP4 | Zero manual steps in the default path |
| G2 | Hit a requested runtime | Final merged duration within ±7% of `--duration` (§3.4) |
| G3 | Narrative consistency | Zero unresolved contradictions in the final audit; every tracked thread resolved **in the prose**, evidenced by a resolving scene id (§6.8) |
| G4 | Sustained escalation | Protagonist tier non-decreasing across chapters and strictly increasing at least once per arc, verified against both plan and prose (§6.8) |
| G5 | Prose variety | Within each part's narration (each bundle — the whole script of a single-part story): no 5-gram repeated more than 3×; repetition ratio below 1.5% (§6.8) |
| G6 | Visually consistent recurring characters | ≥90% of scenes containing a principal character score at or above `characters.qa.min_similarity` against that character's **active variant** |
| G7 | Chapter chunks are independently publishable | Each chapter MP4 opens with a hook, ends on a cliffhanger, and is correctly loudness-normalised standalone |
| G8 | Resumable at scale | A failure at hour five of a seven-hour run resumes without repeating completed chapters |
| G9 | Cheap iteration on the expensive decision | A complete, reviewable story costs under $6 and lands before any production spend. *Status: not met by the default configuration — a 3 h story is ~$31 on Opus 5.5 at effort `high` (§6.9, NFR14). The iteration now happens one step earlier: the reviewable blueprint and arc outline cost ~$0.58, and `generate --resume` buys the prose of the one the operator approved* |
| G10 | Cost-transparent before spend | Estimate shown and confirmed before the first paid call; hard `--max-cost` abort, which counts a call of unknown cost at an assumed price rather than as free (§10.5) |
| G11 | Provider-swappable | LLM, TTS, and image backends selectable by config, no code edits |

### 1.4 Non-goals

- **No hosted or multi-tenant service.** A local web UI is in scope and specified in §12; it binds to loopback, serves one operator, and drives the same CLI entry points. What is excluded is anything with accounts, tenancy, or a public endpoint. *(This was previously "No GUI, web UI, or hosted service. CLI only." The CLI remains the contract and everything stays reachable from a shell — §12 is a surface over it, not a replacement, and NFR21 requires every web-started run to be reproducible from a terminal.)*
- No automatic upload to YouTube (§16).
- **No background music, music bed, or ducking.** Final audio is narration only, loudness-normalised (§9.4). The operator scores the video downstream if they want music, which keeps licence liability and mix decisions out of the pipeline.
- **No adaptation, recap, or retelling of any existing work.** Every story is invented by the LLM from the operator's premise. The pipeline has no mode that ingests, summarises, or follows the plot of a published manhwa, novel, anime, or game, and none will be added. Enforcement is specified in §6.2.1; residual risk is tracked in §15.
- No video-to-video or lip sync. Stills plus camera motion — and, by the operator's decision (2026-10-22), optional AI motion clips: a few chosen scenes open on seconds of image-to-video animation of their own still (`--motion`, off by default, paid; §9.2).
- No burned-in subtitles in the default path (optional flag, §9.6).
- No multi-language localisation within a run (one voice, one language).
- No real-time or interactive generation.

### 1.5 Primary user

A solo content operator running the pipeline unattended on their own workstation, typically overnight. Comfortable with a terminal and a `.env` file; expected to read a generated transcript and hand-edit a JSON file, but not to read Python.

The web module of §12 widens this to an operator who would rather not assemble a fifteen-flag command line, without changing who the system is for: it runs on their machine, against their keys, and spends their money. It is not a step toward a product for strangers.

---

## 2. Environment & Dependencies

### 2.1 Runtime prerequisites

`mnp-story` requires Python, network access, and the program its LLM backend runs. The default backend, `claude_cli` (§4.8), shells out to the **Claude Code CLI**: it must be installed, logged in, and new enough for the model asked for — on `PATH`, or named by `CLAUDE_BINARY`. A missing binary is a `ConfigError` naming `CLAUDE_BINARY` and a CLI too old for the model one naming `claude update`, both exit 2; the first is raised when a paid command or its `--dry-run` builds the backend, so `estimate`, which builds none, does not detect it (`mnp-story providers` does, free). `--provider antigravity_cli` needs the Antigravity CLI (`agy`), installed and signed in — on `PATH`, or named by `ANTIGRAVITY_BINARY` — and nothing else. `--provider anthropic` needs the `[anthropic]` extra and API credentials instead (§2.2, §4.8). The table below applies to `mnp-produce`.

| Requirement | Minimum | Recommended | Notes |
| --- | --- | --- | --- |
| Python | 3.10 | 3.12 | Both packages |
| FFmpeg / FFprobe | 6.0 | 7.x | **`mnp-produce` only.** On `PATH`, or set via `FFMPEG_BINARY` |
| Disk free | 60 GB | **150 GB** | A four-hour run peaks near 45 GB with `--keep-work` (§13.1) |
| RAM | 8 GB | 16 GB | Peak during parallel scene renders |
| CPU | 4 cores | 8+ cores | Render time scales close to linearly |
| Network | Required | | Unless all providers are local (ComfyUI + local TTS) |

`mnp-produce` **must** hard-fail at startup with an actionable message if FFmpeg or FFprobe cannot be executed, and **must** abort if free disk is below the estimated requirement for the bundle.

### 2.2 Python dependencies

Dependencies are declared **per package** (§4.3), not in one flat file. This is a functional requirement, not tidiness: installing only the story half must not pull the media stack.

**`mnp-core`** — schemas and cross-cutting infrastructure.

```
pydantic>=2.6            # config, script schema, bundle manifest, ledger
python-dotenv>=1.0       # declared, unused: mnp_core.infra.env parses .env itself
tenacity>=8.2            # retry/backoff for all network calls
httpx>=0.27              # declared for production's HTTP providers; nothing imports it yet
rich>=13.7               # console progress + log formatting
typer>=0.12              # shared CLI primitives
```

**`mnp-story`** — Stage 1. No media dependencies, no FFmpeg requirement.

```
mnp-core
regex>=2024.5            # declared; the §6.8 gates use the stdlib `re`
PyYAML>=6.0              # --config presets (§3.2)

# optional: the default backend (claude_cli) needs no SDK, only the Claude Code CLI (§2.1)
anthropic>=1             # extra: [anthropic], for --provider anthropic (§4.8)
openai>=1.40             # extra: [openai]  (no backend uses it yet)
```

A bare `pip install mnp-story` (with `mnp-core`, below) needs no extra: the default `claude_cli` backend shells out to the Claude Code CLI (§2.1) and needs no SDK and no key. `--provider anthropic` needs the `[anthropic]` extra; without it every command that builds the backend — every paid command's `--dry-run` included — refuses with a `ConfigError` (exit 2) naming `pip install 'mnp-story[anthropic]'`, before anything is spent.

**`mnp-produce`** — Stages 2–4.

```
mnp-core
PyYAML>=6.0              # --config files and the packaged defaults.yaml (§3.3)
pillow>=10.2
mutagen>=1.47            # fast MP3 duration read (fallback: ffprobe)
kokoro-onnx>=0.4        # extra: [kokoro] — local, free TTS (§7): Kokoro-82M on ONNX Runtime
soundfile>=0.12          #   (the PyTorch `kokoro` needs Python < 3.13 and torch)
replicate>=0.34          # extra: [replicate]
moviepy>=1.0.3           # extra: [moviepy] — optional assembly backend (§9.1)

# extra: [qa] — character-consistency scoring
open-clip-torch>=2.24
numpy>=1.26
```

ElevenLabs is called over HTTP with `mnp-core`'s `httpx` as §7.1 specifies it, not
through its SDK, so `call_with_retry` stays the one retry policy and every attempt is
booked — the reason the story side's `anthropic` backend runs with its SDK's own
retries off.

**`mnp-cli`** — `mnp-story`, `mnp-produce`. Not built (§11.4).

**`mnp-web`** — the operator UI of §12: `mnp-core` and nothing else from this repository, with the dependencies listed in §12.8. It drives `mnp-story` (and, once built, `mnp-produce`) as subprocesses, so those are installed beside it, not under it.

**Dev (workspace root):** `pytest>=8.0`, `pytest-mock>=3.12`, `ruff>=0.5`, `import-linter>=2.0` (enforces §4.4), `httpx2>=2.0` (Starlette's `TestClient`, for the `mnp-web` route tests).

Install patterns. Each package requires its siblings by bare name and nothing maps those names to `packages/*`, so the local packages a package needs are named in the same command — otherwise pip looks for `mnp-core` on the package index:

```bash
pip install -e packages/mnp-core -e packages/mnp-story                     # laptop: story only, no FFmpeg
pip install -e packages/mnp-core -e "packages/mnp-produce[qa]"             # GPU box: production only (not built)
pip install -e packages/mnp-core -e packages/mnp-story -e packages/mnp-web # story and the operator UI
```

Everything, the `mnp` wrapper included, is the same with `-e packages/mnp-produce -e packages/mnp-cli` added — once those exist.

---

## 3. Configuration

Precedence, highest first: CLI flags → config file (`--config`) → package defaults. Secrets come from the environment / `.env` instead (§3.1), and so does `$MNP_PROTECTED_NAMES` (§6.2.1); a key in a file that gets committed is a different kind of problem.

Each package owns its own config namespace. `mnp-story` reads `story`, `originality`, `llm`, and `quality`, and nothing else: its defaults live in code, and any other block — `cost`, `concurrency`, a production block — is an unknown block and refused. `mnp-produce` is to read `tts`, `image`, `characters`, `video`, `chapters`, `kenburns`, `transitions`, `audio`, and the shared `project`, `cost`, `retry`, `concurrency` of §3.4 (not built). A key from the other package's namespace is a validation error, not a silent ignore — it is almost always a sign the operator set it on the wrong side.

### 3.1 Secrets — `.env`

```ini
# --provider anthropic only; never the claude_cli backend's
ANTHROPIC_API_KEY=
ELEVENLABS_API_KEY=
ELEVENLABS_VOICE_ID=
IMAGE_API_KEY=
COMFYUI_BASE_URL=http://127.0.0.1:8188
FFMPEG_BINARY=
FFPROBE_BINARY=
# the claude CLI the default backend runs, when it is not on PATH
CLAUDE_BINARY=
```

`.env` is found in the working directory or up to four directories above it (`mnp_core.infra.env.find_env_file`), no further, so a parent project's secrets are never wandered into. `--provider anthropic` also takes `ANTHROPIC_AUTH_TOKEN` in place of the key, and `ANTHROPIC_BASE_URL`, both resolved by the SDK (§4.8). No backend reads an `OPENAI_API_KEY` (the `[openai]` extra of §2.2 has no backend yet), and console verbosity is the `--log-level` flag, not an environment variable.

Secrets are never logged. A redaction filter strips any resolved secret value from every log record before emission.

**One run, one way to pay.** Every `mnp-story` run bills exactly one account, the one its backend (`--provider`, `llm.provider`) names. `claude_cli`, the default, bills only the operator's Claude Code login: `load_env` puts a `.env`'s `ANTHROPIC_API_KEY` into the environment for the `anthropic` backend, and the Claude Code CLI bills such a key in preference to the login when it inherits one — so the `claude` child runs with `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `ANTHROPIC_BASE_URL` removed (`claude_cli.WITHHELD`, applied by `child_env`) — the last, set for the API key's gateway, would otherwise receive the login's own credentials — and a run that finds any of them set logs once, naming it, that it is not used (a log record, never stdout). `antigravity_cli` bills only the operator's Antigravity login: `GEMINI_API_KEY` and `GOOGLE_API_KEY`, which agy would run on in preference to the login, are withheld from the `agy` child (`antigravity_cli.WITHHELD`), with the same once-per-process notice. `anthropic` bills only the API credentials the SDK resolves (§4.8). Which backends can be built on this machine, and what each bills, is `mnp-story providers` (`--json` for a program): free, no network, each backend built exactly as a run builds it. The web module makes the choice explicit on every run it starts (§12.5).

### 3.2 Story-side config — `mnp-story --config`

The file `generate`, `outline` and `estimate` read with `--config` (a preset, in §12's terms). Every key it may carry is below, with its default and the flag it sets; the defaults live in code (`mnp_story.runner`, `mnp_story.cli`), not in a shipped file. The shape is deliberately narrow — only settings an operator would fix across runs; one-shot choices like `--premise`, `--output` and `--resume` stay on the command line — and it is one table, `mnp_story.config.FLAG_KEYS`, that all three commands resolve their flags through and `mnp-story schema --json` publishes (each key with `read_by` and `alias_of`), so no key can be offered without being honoured. `estimate` reads the keys that move the price (`story.*` but `max_principal`, `llm.provider`, `model`, `audit_model`, `effort`, `originality.audit`); `outline` those plus `llm.timeout_s`, `llm.max_cost`, `originality.protected_names_file` and `originality.name_gate`; `generate` all of them.

```yaml
story:
  duration: 3h                           # one PART's runtime; --duration. Alias: target_duration_s
  parts: 1                               # videos the story is told across; --parts
  chapter_length: 12m                    # --chapter-length
  words_per_minute: 150                  # narration rate for all duration math; --wpm
  arcs: 5-8                              # also [5, 8] or 6; runs upward from 1; --arcs
  max_principal: 5                       # cast cap (§8.2); --max-principal

originality:                             # §6.2.1
  protected_names_file: ""               # empty = discover; --protected-names
  name_gate: true                        # false = --no-name-gate
  audit: true                            # the blueprint's LLM originality audit;
                                         # false = --no-originality-audit. Alias: premise_audit

llm:
  provider: claude_cli                   # claude_cli | antigravity_cli | anthropic (the last two not yet measured; §4.8); --provider
  model: claude-opus-5-5                 # every pass; --model. The default: first configuration to pass every gate
  audit_model: ""                        # both audits (originality, consistency); --audit-model. Empty = model
  timeout_s: 900                         # per call; --timeout. outline's default is 300
  effort: high                           # low | medium | high | xhigh | max, on both backends; always pinned,
                                         # never inherited from the operator's Claude Code setting
                                         # nor left to the API's default (medium on Opus 5.5); --effort
  max_cost: 0                            # USD ceiling, 0 = unlimited; --max-cost (§10.5)

quality:
  on_gate_failure: regenerate            # regenerate | warn | fail; --gate-failure
  max_gate_rounds: 3                     # §6.8 convergence bound; --max-gate-rounds
  max_total_regenerations: null          # hard ceiling across all gates; null = 0.55 per
                                         # chapter of the whole story, at least 6; --max-regenerations
  duration_tolerance: 0.07               # ±7%, the duration gate (G2); --duration-tolerance
  banned_phrases_file: ""                # empty = the packaged list; --banned-phrases
```

**The premise guard has no switch.** It always runs, before any call (§6.2.1). `originality.premise_guard` is refused with that explanation rather than a spelling suggestion, and `originality.audit` — once spelt `premise_audit`, which switched off the audit while sounding like the guard — is the key that switches off the blueprint's audit. An alias and its key both given and disagreeing is refused.

**What an earlier draft of this section configured, and where it lives now.** These are fixed in code rather than settable, and a file that names them is refused as carrying unknown keys: the per-pass `llm.model_profiles` (one `model` for every pass, `audit_model` for the two audits; the provider's price table and `KNOWN_MODELS` are per model, §4.8); `story.chapter_min_s`/`chapter_max_s` and the per-part and per-chapter limits, which are the plan bounds of §3.4, derived from the contract; `story.structure.*` (every rule there is always on); `story.cast.max_recurring` (15), `max_minor` (40), `quality.ngram_size` (5), `max_ngram_repeats` (3), `max_repetition_ratio` (0.015), `max_sentence_opener_share` (0.06), `words_per_scene` (25–50) and `scene_length_cv_fraction` (0.70), all in `mnp_story.gates.GateConfig`; `llm.ledger_token_budget` (6,000, §6.6); `quality.max_bible_regenerations` (2, §6.2.1); `concurrency.chapter_workers`, which is the `--chapter-workers` flag only (§6.9); `story.assembly_overhead_s`, computed by `mnp_story.duration` from the production defaults (§3.4) and recorded in the bundle; `originality.allowlist_file` (the allowlist is the packaged `config/protected_names.allowlist.txt`, §6.2.1). `llm.max_output_tokens`, `temperature` and `prompt_caching` are not keys either: the current models reject a sampling temperature, the `anthropic` backend sizes its own output ceiling and always makes its system prompt a cache breakpoint (§4.8), and `claude_cli` accepts none of them (NFR15, §13). `story.source` and `language` have one value each and no key.

### 3.3 Production-side defaults — `mnp_produce/defaults.yaml`

```yaml
tts:
  provider: "elevenlabs"                 # elevenlabs | kokoro (local, free); --tts-provider
  send_context: true                     # previous_text / next_text (§7.1)
  lead_in_ms: 120
  tail_out_ms: 350
  elevenlabs:
    model_id: "eleven_multilingual_v2"
    voice_settings: { stability: 0.5, similarity_boost: 0.75, style: 0.0,
                      use_speaker_boost: true }
    output_format: "mp3_44100_128"
    usd_per_1k_chars: 0.20               # what `estimate` prices; the plan is the bill
  kokoro:
    voice: "af_heart"                    # `mnp-produce voices --tts-provider kokoro`
    speed: 1.0
    lang: "en-us"                        # en-us | en-gb | …, as espeak-ng names it
    model_dir: ""                        # empty = $MNP_LOCAL_AI_DIR/kokoro, else the user cache

image:
  provider: "placeholder"                # placeholder (free cards) | replicate | fal |
                                         # comfyui | manual (the operator's own tool, e.g.
                                         # Google Flow: requests out, images in); novita
                                         # not built. The web's Settings chooses it (§12.5).
  model: "sd_xl_base_1.0"
  width: 1344                            # SDXL-native 16:9
  height: 768
  steps: 30
  cfg_scale: 6.5
  seed_salt: ""                          # change to reroll a whole bundle (§8.7)
  scenes_per_image: 1                    # >1 holds one image across N scenes (§8.7)
  style_suffix: >-
    korean manhwa style, webtoon panel art, sharp cel shading,
    dramatic rim lighting, high detail line art, bold ink outlines,
    desaturated cool palette, cinematic composition, 16:9
  # The default describes the style rather than naming a commercial title as a
  # style trigger. Naming a published work here is possible but is the
  # operator's decision and their risk (§6.2.1).
  negative_prompt: >-
    text, watermark, signature, speech bubble, panel border, logo,
    lowres, blurry, jpeg artifacts, extra limbs, deformed hands,
    bad anatomy, western comic style, 3d render, photorealistic
  replicate:                             # REPLICATE_API_TOKEN; booked per GPU second
    text_model: "stability-ai/sdxl:<version>"            # sheets, cast-less scenes
    reference_model: "lucataco/ip_adapter-sdxl-face:<version>"  # one reference
    scheduler: "K_EULER"
    usd_per_second: 0.000975             # each prediction's metrics.predict_time
    estimate_text_s: 4                   # estimate only
    estimate_reference_s: 24
    poll_s: 2
    timeout_s: 600
  fal:                                   # FAL_KEY; booked per image at list price
    text_endpoint: "fal-ai/flux-pro/kontext/text-to-image"
    reference_endpoint: "fal-ai/flux-pro/kontext"           # one reference
    multi_reference_endpoint: "fal-ai/flux-pro/kontext/max/multi"
    guidance_scale: 3.5
    safety_tolerance: "2"
    usd_per_image: 0.04
    usd_per_multi_image: 0.08
    poll_s: 2
    timeout_s: 600
  comfyui:                               # comfyui-install's, or the operator's own; free
    base_url: "http://127.0.0.1:8188"
    checkpoint: "Counterfeit-V3.0_fix_fp16.safetensors"  # SD1.5; what comfyui-install fetches
    install_dir: ""                      # empty = $MNP_LOCAL_AI_DIR/comfyui, else the
                                         # user cache: one install shared by projects
    autostart: true                      # start that install when needed, stop it after
    sampler: "dpmpp_2m"
    scheduler: "karras"
    ipadapter_preset: "PLUS FACE (portraits)"   # ComfyUI_IPAdapter_plus
    max_pixels: 458752                   # rendered at most this, then resized
    positive_suffix: ""                  # a checkpoint's own quality tags (SDXL's need some)
    negative_suffix: ""                  # and its own negative prompt
    # SDXL (Animagine XL 4.0 Opt) was tried as the default and put back: better
    # portraits, but its tag-trained encoder lost more of each scene's action.
    poll_s: 1
    timeout_s: 900

characters:
  enabled: true
  views:                                 # tier caps live story-side (§3.2, §8.2)
    principal: ["bust", "body"]
    recurring: ["bust"]
    minor: []
  reference_mode: "ip_adapter"           # ip_adapter | seed_lock | prompt_only
  sheet: { width: 1024, height: 1024, steps: 45, cfg_scale: 7.0 }
  conditioning:
    ip_adapter_model: "ip-adapter-plus-face_sdxl"
    weight: 0.55
    weight_multi_character: 0.40
    max_refs_per_scene: 2
  qa:
    enabled: true
    min_similarity: 0.78
    max_retries: 2
    sample_rate: 1.0                     # <1.0 scores a random subset (§8.6)
    max_retry_share: 0.15                # run-wide retry ceiling
    on_fail: "warn"                      # warn | placeholder | fail

video:
  width: 1920
  height: 1080
  fps: 30
  codec: "libx264"
  preset: "medium"
  crf: 21
  pixel_format: "yuv420p"
  audio_codec: "aac"
  audio_bitrate: "192k"
  audio_sample_rate: 48000

chapters:
  emit_standalone: true
  merge: true
  title_cards: true
  title_card_s: 3.5
  cleanup_scene_clips: true              # delete 05_work scene MP4s per chapter

kenburns:
  mode: "alternate"                      # in | out | alternate | random
  zoom_end: 1.18
  climax_zoom_multiplier: 1.25           # capped at 1.6
  supersample_width: 5760
  drift_px: 40

transitions:
  type: "crossfade"                      # none | crossfade
  duration_s: 0.4

audio:
  loudness_target_lufs: -14.0
  true_peak_dbtp: -1.5
  loudness_range: 11.0
```

### 3.4 Production defaults and the duration model

These blocks are `mnp-produce`'s (not built yet); `mnp-story` reads none of them, and refuses a config file that names one as an unknown block (§3). The story side's one concurrency setting, arc-parallel chapter writing (§6.9), is the `--chapter-workers` flag and has no config key.

```yaml
project:
  story_root: "stories"
  project_root: "projects"
  slug_max_len: 40

cost:
  max_usd: 0.0                           # 0 = unlimited; --max-cost overrides
  confirm_above_usd: 5.0

retry:
  max_attempts: 5
  initial_wait_s: 2
  max_wait_s: 60
  multiplier: 2
  jitter_s: 1

concurrency:
  tts_workers: 4
  character_workers: 2
  image_workers: 4
  render_workers: 4
  qa_workers: 1
```

**Duration model.** The finished file is not the narration length. Assembly adds title cards and removes crossfade overlap, and both must be in the arithmetic or G2 is measured against the wrong number.

```
narration_s   = total_words / words_per_minute * 60
padding_s     = total_scenes * (lead_in_ms + tail_out_ms) / 1000
titlecard_s   = chapter_count * title_card_s                   if title_cards else 0
crossfade_s   = -(scenes_per_chapter - 1) * chapter_count * transitions.duration_s
                                                               if crossfade else 0

final_s       = narration_s + padding_s + titlecard_s + crossfade_s
assembly_overhead_s = padding_s + titlecard_s + crossfade_s
```

The story side plans `narration_s = target_duration_s - assembly_overhead_s`, estimating the overhead from the production defaults (`mnp_story.duration.assembly_overhead_s`) because title-card and transition settings are production config it cannot see. The estimate and the resulting `estimated_final_s` are recorded in the bundle. `mnp-produce` recomputes the overhead from actual config at startup and emits a WARNING if the projected final duration falls outside `duration_tolerance`, naming the flags that would correct it. G2 is asserted by `mnp-produce` on the finished file.

Planning quantities, at defaults:

| `--duration` | Narration words | Chapters | Scenes/chapter | Total scenes | Overhead | Final |
| --- | --- | --- | --- | --- | --- | --- |
| 2 h | 17,818 | 10 | 48 | 480 | +73 s | 2 h 00 m |
| 3 h | 26,728 | 15 | 48 | 720 | +109 s | 3 h 00 m |
| 4 h | 35,637 | 20 | 48 | 960 | +145 s | 4 h 00 m |

**The overhead is positive, and that is easy to get backwards.** Per-scene padding of 0.47 s looks negligible until it is multiplied by 720 scenes, at which point it is 5.6 minutes and outweighs the 4.7 minutes the crossfades give back. The finished file therefore runs about two minutes *longer* than its narration, and narration must be planned *short* of the requested runtime. A sign error here is invisible in every intermediate number and surfaces only as a finished video that misses its target by minutes.

A ~1,800-word chapter is deliberately sized to sit well inside a single high-quality LLM response. Chapter size is the main lever on story quality: larger chapters degrade prose, smaller ones fragment continuity and multiply API calls.

**Stories longer than one video are told in parts.** `story.duration` (`target_duration_s`) is one part's runtime and `story.parts` says how many, so 3 h × 3 parts is a single nine-hour story delivered as three videos. The `[600, 21600]` bound stays where it is: it exists because one video has a practical ceiling, and parts are how a longer story gets past it rather than a reason to raise it.

The split is a delivery decision, not a story one, and the design follows from that:

- **The blueprint and arc outline are generated once, covering every part.** The trajectory is planned end to end before any prose exists, so the arc ladder, stakes curve, and thread deadlines span the whole story exactly as they would for a single part.
- **Cuts land on arc boundaries.** An arc payoff is a designed act break; a chapter count running out is not. Per-part chapter counts therefore come out slightly uneven, which is the cheaper error — a part running one chapter long is a far smaller problem than a part that ends mid-arc.
- **Continuity is a property of the story, not of the file.** One continuity ledger, one scene-id sequence, one cast, carried straight through. Part 2's first chapter is written against the record part 1 produced, exactly as chapter 16 of a single long story would be.
- **Every part but the last ends on a cliffhanger.** The final-chapter exemption applies to the story's last chapter, not each part's, so each video pulls into the next — in the chapter outline (§6.4) and in §6.8's cliffhanger gate alike, which judges a non-final part's last chapter.
- **Thread closure is scoped to what is owed by then** (§6.8). A question the outline holds until part 3 is not part 1's failure; scoping it is what keeps every part but the last from being unshippable by construction.

Each part writes a **complete bundle** under `part_NN/`, plus a `story.json` index at the story root. `mnp-produce` therefore runs once per part and never learns that parts exist — `bundle.json.part` carries `number`, `of`, and a `story_id` shared across the set, so parts can be grouped without parsing directory names — and are: `validate`, `show` and the web module's Library find a story's parts by their manifests (`mnp_core.models.parts.find_parts`), never by folder name. Two bundles claiming the same part of the same story (a copy left beside the parts) are refused — a `BundleError`, exit 12 — rather than one chosen; a single video or another story's bundle beside them is left alone and reported; and a scene id found in two parts is refused as a duplicate within one part is.

| `--duration` × `--parts` | Chapters | Words | Delivered as |
| --- | --- | --- | --- |
| 3 h × 1 | 15 | 26,728 | one 3 h video |
| 3 h × 3 | 45 | 80,184 | three 3 h videos |
| 4 h × 2 | 40 | 71,274 | two 4 h videos |

Arc count is raised to fit before the outline is paid for: each part needs an arc of its own, and `Arc.chapter_count` caps at 8, so a 45-chapter story cannot be five arcs however `--arcs` is written. It is also capped at 12, the most arcs an outline holds.

**Plan bounds, derived from the contract.** A plan whose accepted output could break the bundle contract or the outline model is refused before any call — by `estimate`, both dry runs, `generate` and `outline` (`mnp_story.duration.check_plan`, a `ConfigError`, exit 2) — because finding out when the first bundle is built means after that part's prose is bought. Every bound is read from the models (`field_bound`), never copied:

| Bound | Value | From |
| --- | --- | --- |
| words per minute | 100–200 | `Plan.words_per_minute` |
| scenes a chapter is asked for | at most 72 | 0.6 × `Chapter.scenes`' 120 (the hidden-bound rule of §6.4.1): `--chapter-length` above 18 m at 150 wpm, or 13 m at 200 |
| chapters in one part | 2–40, after the outline's 25% chapter-count tolerance | `Plan.chapter_count` / `Script.chapters` |
| scenes in one part | 20–2,000, every draft at its ceiling | `Plan.total_scenes` |
| chapters in the whole story | at most 96 | `Outline.arcs` (12) × `Arc.chapter_count` (8): 3 h parts stop at 6 parts, 4 h at 4, 6 h at 3 |
| scene ids in the whole story | at most 9,999 | the four-digit `scene_id` (§5.3) |
| parts | 1–12 | the outline's arc cap: each part needs an arc |

A chapter's draft may hold at most `scene_ceiling` scenes — the tightest of the contract's per-chapter limit, twice the target, a part's scene cap shared over the most chapters a part can hold, and the id space shared over the most chapters the story can hold — and a plan is refused unless that ceiling leaves at least 10% over the target, so an honestly long draft is never the one that breaks a bundle. A resume is judged against its checkpoint's actual outline split rather than the tolerance, and the outline being already bought, only for what cannot fit (`check_plan(held=True)`): no 10% headroom, only a ceiling at or above the target, parts of 2–40 chapters and the id space — an earlier build accepted plans without the headroom (six hours at 200 wpm), and a run whose outline fits is never stranded. Each draft is still held to `scene_ceiling`.

### 3.5 Config validation

Parsed into Pydantic models at startup; failures abort before any API call, naming the offending field path.

**Story side** (`mnp_story.config`; every failure a `ConfigError`, exit 2, a JSON error under `--json`):

- **Unknown blocks and keys are refused**, with the nearest real spelling suggested — never an alias, and never for a key that names something that cannot be set (`originality.premise_guard` gets its own explanation). `chapter_lenght: 12m` silently doing nothing is discovered from an invoice.
- **Values are parsed strictly into typed blocks** (`StoryBlock`, `LLMBlock`, `QualityBlock`, `OriginalityBlock`): a quoted number is a string, not a count, and is refused rather than coerced, and every problem in the file is named at once as `block.key` (`story.parts: Input should be a valid integer (got '3')`). Only key names used to be checked, so `max_gate_rounds: "2"` passed every pre-flight and raised a `TypeError` after a part's prose had been bought.
- Ranges: `story.duration` a duration (`3h`, `210m`, `1h30m`, or seconds) in `[600, 21600]` (10 min – 6 h); `story.chapter_length` a duration; `story.parts` in `[1, 12]`; `story.words_per_minute` in `[100, 200]`; `story.arcs` `[lo, hi]`, `"lo-hi"` or an integer, running upward from at least 1 (`--arcs` follows the same rule: `8-5` or `0-3` is refused, not clamped, and so is `5-`, half a range, once read as `5-5`); `story.max_principal` ≥ 1; `llm.timeout_s` > 0; `llm.max_cost` ≥ 0; `llm.effort` one of the levels; `quality.on_gate_failure` one of `regenerate | warn | fail`; `quality.max_gate_rounds` in `[0, 5]` — 0 gates once and rewrites nothing, which the test suite relies on; `quality.max_total_regenerations` `null` (sized to the story, §6.8) or an integer ≥ 0 — a fixed upper bound would sit below the default of a long story: 25 for 45 chapters; `quality.duration_tolerance` in `(0, 1)`.
- **A flag typed on the command line is held to the same ranges** (`config.check_values`), named as the flag: `--max-gate-rounds 99` and `--max-cost -1` used to be taken as given. `validate` holds its `--max-principal` and `--duration-tolerance` to them too: `--max-principal 0` or `--duration-tolerance 1` is refused there as by `generate`.
- The plan the settings describe must fit the contract (§3.4's plan bounds).
- Each model id is checked against a known-models list shipped with the package (`KNOWN_MODELS`); an unrecognised id aborts unless `--allow-unknown-model` — by `estimate`, `outline`, `generate` and `audit` alike.
- The backend must be enabled (§4.8) and resolvable (`provider resolved` in the pre-flight's checks).
- `originality.protected_names_file`, when set, must exist, in every command that reads it (`outline` and `generate`; `read_by` in `schema --json`), `--dry-run` included; so must `quality.banned_phrases_file`, in the one command that reads it, `generate`. A command that does not read a key does not check it: `estimate --config` passes a preset whose lists are missing, which `generate` then refuses for free. When the names list is blank it is discovered (§6.2.1), and `generate` or `outline` with `name_gate` true still aborts if discovery finds no entries anywhere. An empty list is a silently disabled gate and is treated as a config error; the error names every path tried, and names `--no-name-gate`, which is the CLI equivalent of `name_gate: false` and the only way to proceed without one. An escape hatch an operator cannot reach is not an escape hatch. `validate` and `audit`'s gate report do not refuse: they report the name gate as not checked and degrade the verdict (§4.5).
- An alias and the key it stands for (`story.target_duration_s` / `duration`, `originality.premise_audit` / `audit`), both given and disagreeing, are refused. They are compared as the setting reads them, so two spellings of one duration (`target_duration_s: 7200`, `duration: 2h`) agree.

**Production side:**

- `video.width / video.height` must equal 16/9 (±0.001) unless `--allow-non-16-9`.
- `kenburns.zoom_end` in `(1.0, 1.6]`; `zoom_end * climax_zoom_multiplier` is clamped to 1.6.
- `characters.conditioning.max_refs_per_scene <= provider.max_reference_images`.
- `characters.qa.min_similarity` in `[0.0, 1.0)`; `sample_rate` in `(0, 1]`; `max_retry_share` in `[0, 1]`.
- `audio.loudness_target_lufs` in `[-24, -9]`; `true_peak_dbtp <= 0`.
- If `reference_mode == "ip_adapter"`, the image provider must declare `supports_reference_images`; otherwise abort naming the usable fallbacks.
- If `characters.qa.enabled` but the `[qa]` extra is absent: WARN and continue with QA disabled. A missing optional dependency never fails a run.
- **Disk pre-check:** estimated intermediate size for the bundle must fit in free space with 20% headroom, else abort with the figure required.

**Web module (§12):** `mnp_web.settings.WebSettings`, eleven keys, each read from an `MNP_WEB_<KEY>` environment variable (a `.env` included, §3.1) and the first six also from a `mnp-web serve` flag: `stories_root` (`stories`), `host` (`127.0.0.1`), `port` (8080), `workspace` (`.mnp-web`), `max_concurrent_runs` (1), `protected_names` (none), `require_max_cost` (true), `max_cost_margin` (0.5), `confirm_above_usd` (0), `auth_username` (`operator`) and `auth_password` (none; `MNP_WEB_AUTH_PASSWORD`, never a flag, which a shell's history would keep). The two paths are resolved once, at startup, against the server's working directory — so a server started from another directory uses another workspace, whose job index, presets and pinned copies are not this one's.

- `web.stories_root` must exist and be a directory. Every output path an operator submits resolves under it; one that escapes is rejected rather than clamped, because a clamped path writes somewhere the operator did not ask for.
- `web.host` defaults to `127.0.0.1`. Any non-loopback value — from `--host` or `MNP_WEB_HOST` — requires authentication to be configured, else `ConfigError`; every loopback address (`localhost`, `127.0.0.0/8`, `::1`) is exempt. A password of nothing but whitespace is refused on any host. This process holds API keys and spawns billable jobs.
- `web.max_concurrent_runs` in `[1, 4]`, default 1. These runs are IO-bound on a paid API; running two mostly doubles the bill rather than the throughput.
- `web.require_max_cost` defaults true: a run started from a browser must carry a ceiling (§12.6). `web.max_cost_margin` in `[0, 5]`, default 0.5: the ceiling a review suggests is the estimate plus this fraction of it.
- `web.confirm_above_usd` ≥ 0, default 0: the estimate above which a run needs the operator's explicit confirmation. 0 means every paid run, a $0 one included; a run with no price to compare always needs it.
- `web.protected_names` (`mnp-web serve --protected-names`, `MNP_WEB_PROTECTED_NAMES`), if set, must be a file, else `ConfigError`. Every `mnp-story` the server runs is given it as `MNP_PROTECTED_NAMES`, which its own discovery reads first (§6.2.1); unset, a child finds a list the way a shell in the server's working directory would, and the server says so at startup. Only that a list is configured is ever shown — never its path, which is neither on a page nor in a run's `argv.json`.

---

## 4. System Architecture

### 4.1 Pipeline

```
 premise + --duration
        │
        ▼
╔════════════════════════════════════════════════════════════════╗
║ mnp-story — STAGE 1, THE STORY ENGINE  (§6)                    ║
║                                                                ║
║  1a  Story Bible ........ world, power system, cast,           ║
║                           hook + tension ──► story_bible.json  ║
║      1a′ Originality ..... premise guard, name gate, audit     ║
║  1b  Arc Outline ........ 5–8 arcs, escalation ladder,         ║
║                           thread open/close ──► outline.json   ║
║  1c  Chapter Outline .... N chapters, beats, cliffhangers      ║
║                                                                ║
║      ┌──────── per chapter, in order ─────────┐                ║
║      │ 1d  Generate scenes (narration+prompts)│                ║
║      │ 1e  Update continuity ledger  ─► chapter update         ║
║      │ 1f  Adversarial contradiction audit    │                ║
║      │       └── contradictions? regenerate ──┘                ║
║      └────────────────────────────────────────┘                ║
║                                                                ║
║  1g  Deterministic quality gates (§6.8), bounded regeneration  ║
║  1h  Assemble + hash + stamp ──► STORY BUNDLE                  ║
╚═══════════════════════════════╤════════════════════════════════╝
                                │
                    ░░ THE BOUNDARY — a directory ░░
                    ░░ human reads transcript.txt ░░
                    ░░ and decides to spend money ░░
                                │
        ┌───────────────────────┴────────────────────┐
        ▼                                            ▼
┌─────────────────────┐   ┌──────────────────────────────────────┐
│ STAGE 2 — TTS       │   │ STAGE 3 — CHARACTERS & IMAGES        │
│ per scene,          │   │  3a ref sheets per cast tier,        │
│ grouped by chapter  │   │     including appearance variants    │
│ ──► 02_audio/ch_NN/ │   │  3b scene images, ref-conditioned    │
│                     │   │  3c consistency QA + retry           │
└──────────┬──────────┘   └──────────────────┬───────────────────┘
           └───────────────┬──────────────────┘
                           ▼
        ╔══════════════════════════════════════════╗
        ║ STAGE 4 — ASSEMBLY (§9)                  ║
        ║  4a per-scene Ken Burns clips            ║
        ║  4b title card + concat ──► chapter MP4  ║
        ║  4c measure loudness across ALL chapters ║
        ║  4d apply one common gain to every       ║
        ║      chapter  ──► 04_output/chapters/    ║
        ║  4e merge chapters ──► final_video.mp4   ║
        ╚══════════════════╤═══════════════════════╝
                           ▼
        04_output/final_video.mp4  +  chapters/*.mp4
        04_output/metadata.json  (with YouTube chapter markers)
```

**Ordering constraints.** Stage 1 is strictly sequential across chapters — chapter N depends on the ledger produced by chapter N−1. Stages 2 and 3 are independent of each other and may run concurrently (`--parallel-stages`). Within Stage 3, step 3a is a hard barrier before 3b. Stage 4 may begin on chapter K as soon as that chapter's audio and images are complete, so assembly overlaps generation in `--pipeline` mode.

### 4.2 The story/production boundary

Stage 1 and Stages 2–4 are **separately installable, separately runnable programs** communicating through a directory on disk. This is the most important structural decision in the system, and it exists because the two halves differ on every axis that governs how they are operated:

| | Story side (Stage 1) | Production side (Stages 2–4) |
| --- | --- | --- |
| Cost per run | ~$0.58 an outline; ~$31 a 3 h story (measured basis, §6.9) | ~$50–70 |
| Wall clock | ~2 min an outline; ~2 h 48 min a 3 h story | 6–7 h |
| Expected re-runs | Many — the operator rerolls until the story is good | One, ideally |
| Third-party deps | One LLM SDK | TTS + image SDKs, Pillow, FFmpeg, optionally torch |
| Output review | Read a 27,000-word text file | Watch three hours of video |
| Determinism | Non-deterministic | Deterministic given identical inputs |
| Dominant failure | Dull prose, weak escalation | Failed asset, render error, quota |

A cost asymmetry, where the cheap side is the one requiring iteration, is what the boundary buys: the operator burns a cheap step repeatedly to find a story worth producing, then spends $50 once. The boundary sits at the exact point where a human reads text and decides whether to commit money. *Measured, the asymmetry sits one step earlier than first drawn: on the default configuration (Opus 5.5 at effort `high`) a 3 h story is ~$31, about half its production, not a tenth — so the rerolled step is the blueprint and arc outline (~$0.58, about 50× cheaper than the prose), and `generate --resume` then buys the prose of the one outline the operator approved (§6.9). The original 10–14× figure was a pre-measurement projection for the `anthropic` backend as first written (Appendix C).*

### 4.3 Package architecture

A monorepo of five installable packages: the core, the two halves, a thin wrapper over both, and the web module. The tree below is the code as it stands; `mnp-produce` and `mnp-cli` are drawn as planned, since neither is built (each holds only an empty `__init__.py`).

```
MyManhuaGenerator/
│
├── packages/mnp-core/                  ← schemas + cross-cutting infrastructure
│   └── mnp_core/
│       models/     script.py  bundle.py  parts.py  results.py
│       infra/      env.py  files.py  logs.py  redaction.py  retry.py
│                   costs.py  errors.py  hashing.py  help_text.py
│       deps: pydantic, httpx, tenacity, rich, python-dotenv, typer
│
├── packages/mnp-story/                 ← STAGE 1 ONLY
│   └── mnp_story/
│       bible.py         # 1a, and the originality audit (its prompt inline)
│       originality.py   # 1a′ premise guard, name gate, audit handler
│       outline.py       # 1b arc outline
│       chapters.py      # 1c chapter plans + 1d prose, chapter assembly
│       ledger.py        # 1e continuity state, the record's rendered view
│       appearance.py    # §8.3 looks a bundle carries, scene maps
│       compaction.py    # 1e′ merged view of the oldest record (§6.6)
│       audit.py         # 1f adversarial contradiction check
│       reconcile.py     # 1f′ reconciliation audit of parallel arcs (§6.9)
│       gates.py         # 1g deterministic quality gates
│       gate_inputs.py   # 1g evidence: bible + outline + ledger + plans
│       bundle.py        # 1h hash → stamp → write (write_story)
│       runner.py        # the run, both write paths; state.py its checkpoint
│       generate.py      # the one generate-validate-repair loop
│       models.py  schemas.py  duration.py  estimate.py  config.py
│       validate.py  recheck.py  regen.py  checkpoint_view.py  heartbeat.py
│       providers/llm/   base.py  claude_cli.py  antigravity_cli.py  anthropic_sdk.py  readiness.py
│       prompts/         bible_system.md  outline_system.md
│                        chapter_outline_system.md  chapter_system.md
│                        ledger_system.md  audit_system.md
│                        compaction_system.md  reconcile_system.md
│       config/          protected_names.txt  protected_names.allowlist.txt
│                        banned_phrases.txt
│       cli.py           → console script: mnp-story
│
├── packages/mnp-produce/               ← STAGES 2, 3, 4. Not built; as planned:
│   └── mnp_produce/
│       bundle_reader.py # validate on ingest; refuse a bundle that fails
│       tts.py           # Stage 2
│       characters.py    # Stage 3a reference sheets + variants
│       images.py        # Stage 3b scene images
│       assembly.py      # Stage 4
│       providers/tts/   base.py  elevenlabs.py
│       providers/image/ base.py  placeholder.py  replicate.py  fal.py  comfyui.py  http.py
│       providers/video/ fal.py   # motion clips (image to video)
│       motion.py        # motion clips: which scenes move, and making them
│       ancillary.py     # thumbnail.jpg, characters.md
│       media/           ffmpeg.py  probe.py  kenburns.py
│                        audio.py  titlecard.py
│       qa/              consistency.py  embeddings.py
│       prompts/         character_sheet.md.j2
│       cli.py           → console script: mnp-produce
│
├── packages/mnp-cli/                   ← thin composition, ~100 lines. Not built.
│   └── mnp_cli/main.py                 → console script: mnp
│
└── packages/mnp-web/                   ← operator UI (§12). Built.
    └── mnp_web/                        FastAPI + HTMX. Imports mnp-core only;
        app.py  runs.py  jobs.py        drives the two halves as subprocesses.
        routes/  templates/  static/    → console script: mnp-web
```

**Why `mnp-core` holds both schemas and infrastructure.** A separate dependency-free contract package would only pay off if something outside this repo needed to validate a bundle without installing the rest — speculative today. The models live in their own subpackage, which imports from `infra/` only `errors`, `files` and `hashing` (`models.bundle`, `models.parts`) — three stdlib-only modules — so splitting them out later is mechanical if those three move with them.

### 4.4 Dependency rules

```
        mnp-core
        ↗       ↖
  mnp-story    mnp-produce          mnp-story ✗──✗ mnp-produce
        ↖       ↗                    (never, in either direction)
         mnp-cli

         mnp-web ──► mnp-core only; the halves are subprocesses (§12.3)
```

1. `mnp-story` and `mnp-produce` may import `mnp-core`. Neither may import the other, directly or transitively.
2. `mnp-core` imports neither. It must never contain story logic or media logic.
3. `mnp-cli` is the only module that *imports* both, and must remain a composition of two subprocess-equivalent calls. Logic accumulating there is a boundary violation in disguise — it belongs in one of the two packages or in `mnp-core`.
4. `mnp-web` may import `mnp-core` and neither half. It drives them as subprocesses and reads the bundles they write, which keeps the two dependency trees from meeting inside one process (§12.3).
5. Enforced by `import-linter` with a `layers` contract (`.importlinter`), which `bash scripts/check.sh` runs locally with ruff and the test suite. There is no CI: a violating import is caught when that check is run, so it is run before every commit.

The rules exist because the failure mode is gradual. A single `from mnp_produce.media import probe` inside the story package is harmless in isolation and fatal to the property that makes the split worth having.

### 4.5 The story bundle contract

```
stories/hundredfold_20260919_1104/
  bundle.json                # manifest: version, provenance, verdict, content hashes
  script.json                # ◄── THE CONTRACT. mnp-produce reads this and bundle.json.
  transcript.txt             # human review artifact
  story_bible.json           # ─┐
  outline.json               #  ├─ story-side internals. Shipped for provenance
  continuity.json            #  │  and debugging. mnp-produce never reads them.
  quality_report.json        #  │
  originality_report.json    # ─┘
  .work/                     # regeneration state; not required for production
```

**`script.json` is deliberately denormalised and self-sufficient.** It carries everything `mnp-produce` needs and nothing it does not:

| Block | Contents | Consumed by |
| --- | --- | --- |
| `bundle_id`, `schema_version`, `title` | Identity and provenance | logging, metadata |
| `plan` | Duration arithmetic, scene and chapter counts | estimates, G2 |
| **`style`** | `visual_identity`, optional `genre_tags`, `narration_voice` | `visual_identity`: §8.4 sheet prompts, §8.5 scene prompts. `genre_tags` is reserved — `mnp-story` writes `[]`, no prompt and no hash reads it; `narration_voice` is informational |
| `characters[]` | `character_id`, `name`, `tier`, `appearance`, `identity_cue`, `variants[]` — at most four of the character's looks, chosen at assembly from those begun by the bundle's last chapter, ids story-wide (§8.3) | §8.2 tiers, §8.4 sheets, §8.5 prompts |
| `chapters[]` | `chapter_id`, `title`, `cliffhanger`, `scenes[]` | §9.3 title cards, chapter markers |
| `chapters[].scenes[]` | `scene_id`, `narration`, `image_prompt`, `characters_in_scene`, `character_variants` (the look each character in the scene is drawn in, computed, §8.3), `beat_index`, `emphasis` | Stages 2, 3, 4 |

**Contract invariants.**

- `mnp-produce` must run with no LLM SDK installed, no LLM API key, no knowledge of the premise, and no access to the bible, outline, or ledger.
- **`mnp-produce` never reads `story_bible.json`.** Any production need for a field not in `script.json` is a contract defect, fixed by extending the schema — never by reaching into the bible. `style.visual_identity` exists precisely so that §8.4 and §8.5 never have to.
- What production reads is `script.json` and `bundle.json` (`BundleManifest`), never the bible, outline or ledger. The manifest carries what a script cannot carry about itself: the per-artifact hashes behind §10.4's invalidation, the `gates.quality` verdict behind §11.3's refusal, `validated_at` and `manifest_hash` for staleness (below), `gates.originality` (§6.2.1), and the provenance `run.json` records.
- Scene ordering is the array order within a chapter. `scene_id` is an identity, not an index (§5.2).

**`bundle.json`:**

```json
{
  "bundle_version": 1,
  "bundle_id": "hundredfold_20260919_1104",
  "generated_by": "mnp-story 1.0.0",
  "generated_at": "2026-09-19T11:04:22Z",
  "generator_models": { "bible": "claude-opus-5", "chapter": "claude-sonnet-5" },
  "validated_at": "2026-09-19T11:31:08Z",
  "validator": "mnp-story validate 1.0.0",
  "gates": { "quality": "pass", "originality": "tropes_only" },
  "plan": {
    "target_duration_s": 10800, "words_per_minute": 150,
    "total_words": 26728, "chapter_count": 15, "total_scenes": 720,
    "estimated_narration_s": 10691, "assembly_overhead_s": 109,
    "estimated_final_s": 10800
  },
  "hashes": {
    "script": "sha256:9f21…",
    "style":  "sha256:71ae…",
    "scenes": { "0001": "sha256:a1b2…", "0002": "sha256:c3d4…" },
    "audio":  { "0001": "sha256:5e0c…", "0002": "sha256:17d9…" },
    "images": { "0001": "sha256:b8a4…", "0002": "sha256:0f3e…" },
    "characters": {
      "noh_kiyan": { "v1": "sha256:4d10…", "v2": "sha256:88fc…" },
      "seo_danbi": { "v1": "sha256:2b7e…" }
    }
  },
  "spend": { "total_usd": 19.53, "calls": 49, "failed_calls": 0,
             "unknown_cost_calls": 0, "by_stage": { "chapter": 13.67, "…": 0 } },
  "gate_settings": { "policy": "regenerate", "max_principal": 5, "max_recurring": 15,
                     "max_minor": 40, "duration_tolerance": 0.07,
                     "banned_phrases_file": null, "banned_phrases_sha256": null,
                     "banned_phrases": 24, "protected_names": 70 },
  "manifest_hash": "sha256:54f2…"
}
```

A part of a multi-part story also carries `"part": { "number": 2, "of": 3, "story_id": "hundredfold", "title": "…", "prior_scene_ids": ["0001-0241"] }` — `prior_scene_ids` being the earlier parts' scene ids as compressed runs, so a part copied away from its siblings still validates the closures that cite them — and its `bundle_id` is `<story_id>_part_NN` (§5.3). `gates.originality` is `not_checked` when the originality audit did not run (`--no-originality-audit`).

**`gate_settings` is what the verdict was judged under**: the soft-gate policy, the cast caps, the duration tolerance, the banned-phrases list's path as typed when relative (`/` separators), else its file name — never an absolute path (NFR12) — and the sha256 of its phrases (both null for the packaged list) — and how many phrases and protected names were checked. In `bundle.json` it is what the latest stamp was reached under; the run's own, which `validate` defaults to, is the copy in `quality_report.json`, which only the run writes — so re-validating an untouched bundle reproduces the run's verdict, and a flag overrides a setting for that one validation, never for the ones after it; a recorded setting this machine cannot honour (no banned-phrases list with the recorded content at the recorded relative path under the working directory, nor of the recorded name in the working directory, beside the bundle or at its story root, and none given with `--banned-phrases`) falls back — to the packaged list — and is listed under `not_checked`. A list of that name whose phrases hash differently never stands in for the run's. A bundle stamped before the hash was recorded holds the list's resolved path, used while it is still a file. **`manifest_hash`** seals the manifest: the content hash of every field but itself, written by every writer.

**`spend` is provenance, and optional.** What the story's paid calls cost — `CostTracker.summary()`, cumulative across a resume, since the resumed run folds the checkpoint's spend in before it writes. Production never reads it; it is here because the only other record was the resume checkpoint (`.work/story_state.json`), which is internal and versioned for resuming, and a consumer that needs a figure extends the contract rather than parsing internals (§12.5's Library is the one that asked). It is written for a single-part story only. In a story told in parts no call belongs to one part, so the story-wide figure is recorded once, in `story.json` — the index a multi-part story writes beside its `part_NN/` bundles, modelled as `mnp_core.models.bundle.StoryIndex` — and each part's `spend` is null rather than a copy that would count twice when the parts are added up. `outline` records its spend in `plan.json` (`costs`), with `parts` and `story_chapter_count`, since every other figure there is one part's. A bundle written before any of this has no `spend`, and still loads. `story.json`'s per-part `gates` is the verdict when the index was written; `validate` re-stamps the part's `bundle.json` and not the index, so the part's own `gates.quality` is the current one.

**Hash granularity is the whole point.** A single whole-bundle hash would mean that fixing one typo in one narration line invalidates 720 images and roughly $25 — making the review-and-edit workflow the boundary exists to enable economically irrational, so operators would stop editing. Hashes are therefore computed per produced artifact:

- a scene's **audio** hash (`hashes.audio`) covers `narration`
- a scene's **image** hash (`hashes.images`) covers `image_prompt + characters_in_scene + character_variants`
- a **scene** hash (`hashes.scenes`) covers both — `narration + image_prompt + characters_in_scene + character_variants` — and is the clip's
- a character-variant hash covers `appearance + identity_cue` (the variant's cue, else the character's). `v1` is the base look written twice — the character's `appearance` and `v1`'s — and its hash covers both while they differ, so a hand edit to either stales `v1`'s sheets; equal, it is the hash a character with no declared variants has always had
- the style hash covers `style.visual_identity`

The audio and image halves exist because §10.4 regenerates a narration edit's audio and clip but not its image, which one hash over both could not express. A manifest written before the split carries only `hashes.scenes`; a change there invalidates both halves, and `validate` says it cannot tell which changed until the bundle has been validated once.

All hashes are computed over a canonical JSON serialisation (sorted keys, no whitespace, UTF-8, NFC-normalised strings) so that reformatting the file by hand does not invalidate anything. §10.4 maps each hash change to the minimum set of assets to regenerate.

**Hand-editing is a supported, first-class workflow.** The operator is expected to open `script.json` and fix a line, rename a character, or cut a scene — in an editor, or a scene at a time on the web module's Edit screen (§12.5), which writes only `script.json` (and a copy of the validated one under `.work/edits/`) and leaves the re-stamp to `validate`. `mnp-story validate <bundle>` re-runs every deterministic gate (§6.8), re-checks the originality name gate (§6.2.1) — or, with no protected-names list found, reports it as not checked and degrades the verdict to `pass_with_warnings` — recomputes all hashes, and re-stamps `validated_at`. It rewrites `script.json` (the re-derived plan counts), `transcript.txt`, `validation_report.json` and `bundle.json`, and never `quality_report.json` or `story.json`, which keep the run's verdict — except that `--renumber` re-points the scene ids cited in `continuity.json`, `.work/*.audit.json` and `quality_report.json`'s findings (§5.3), leaving the verdict there as the run wrote it. It judges the bundle under the run's `gate_settings` as `quality_report.json` records them (the built-in defaults for a report written before they were recorded); a flag overrides one for that validation only, and `bundle.json.gate_settings` records what each stamp was reached under. It never rewrites an existing `bundle_id`. This is mandatory, not advisory: hand edits can silently produce a duplicate `scene_id`, a dangling `characters_in_scene` reference, or a variant used before its `from_chapter`. Catching that in 200 ms beats discovering it four hours into TTS.

`mnp-produce` re-validates on ingest regardless, and **refuses a bundle whose content no longer matches its stamp** — the signature of an edit that was never re-validated. Staleness is decided by content, and the clock is only the fast path: a contract file no newer than `validated_at` is trusted without being read; a newer `script.json` is stale only if its canonical hash is no longer `hashes.script`, and a newer `bundle.json` only if it no longer matches its own `manifest_hash`. Deciding by mtime alone, as this section first specified, refused every unedited bundle moved the way §4.6 moves them — `cp -r`, `scp` without `-p`, a git checkout — on the machine without `mnp-story` to re-validate it. A manifest sealed before `manifest_hash` existed still falls back to its mtime until it is validated once (`mnp_core.models.bundle.validation_problem`). A contract file that is missing is stale too: the stamp vouches for nothing on disk. It also **refuses a bundle whose verdict is `fail`** (`bundle.json.gates.quality`, which `validate` keeps current), whatever exit code produced it (§11.3).

### 4.6 Deployment topology

Because the bundle is an ordinary directory containing no absolute paths, the two halves need not run on the same machine:

```
laptop                              GPU workstation
──────                              ───────────────
mnp-story generate …  ──► bundle ──► mnp-produce run --story bundle/
(1 SDK, 30s install)    (zip/scp)    (ComfyUI local, no image API spend)
```

`--image-provider comfyui` against a local GPU removes roughly $24 of a four-hour run's ~$72 (Appendix C), and the GPU box is rarely the machine the operator writes on.

### 4.7 Where the decomposition stops

TTS, character generation, image generation, and assembly stay in one package and are **not** split further. They share the scene loop, the chapter checkpoint model, and the resume and invalidation logic; separating them would triple the state-synchronisation surface while delivering no review benefit, because there is no useful human review step over 720 MP3 files. Stage selection within `mnp-produce` is a flag (`--only tts,images`), not a package boundary.

The boundary earns its complexity exactly once — where a human reads text and decides whether to spend $50. Every additional boundary would pay the cost without collecting that return.

### 4.8 Core result types and provider protocols

Defined in `mnp_core/models/results.py`. These carry the accounting that NFR13 and §10.5 depend on; a provider that returns a bare payload makes cost tracking unimplementable.

```python
@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0  # prompt-cache reads, billed differently
    cache_write_tokens: int = 0  # prompt-cache writes, billed at a premium
    cost_usd: float = 0.0
    latency_ms: int = 0
    model: str = ""
    partial: bool = False  # cost is a floor: a call cut off mid-reply
    # Usage + Usage sums every field


@dataclass(frozen=True)
class LLMResult:
    data: dict  # parsed, schema-validated payload
    usage: Usage
    raw_text: str = ""  # the reply as received; not persisted


@dataclass(frozen=True)
class AudioResult:
    path: Path
    duration_s: float
    bytes_written: int
    chars_billed: int
    cost_usd: float


@dataclass(frozen=True)
class ImageSpec:
    width: int
    height: int
    steps: int
    cfg_scale: float
    seed: int
    model: str


@dataclass(frozen=True)
class ReferenceImage:
    character_id: str
    variant_id: str
    path: Path
    weight: float


@dataclass(frozen=True)
class ImageResult:
    path: Path
    width: int
    height: int
    seed: int
    model: str
    refs_applied: list[str]  # character_ids actually conditioned on
    cost_usd: float
```

```python
class LLMProvider(Protocol):
    name: str

    def complete_json(
        self,
        system: str,
        user: str,
        schema: dict,
        model: str,
        cache_prefix: str | None = None,
        max_output_tokens: int | None = None,  # None: the backend's ceiling
        temperature: float | None = None,  # accepted, never sent
    ) -> LLMResult: ...


class TTSProvider(Protocol):
    name: str

    def synthesize(
        self, text: str, out_path: Path, prev_text: str | None, next_text: str | None
    ) -> AudioResult: ...
    def remaining_quota_chars(self) -> int | None: ...  # None if unknowable


class ImageProvider(Protocol):
    name: str
    supports_reference_images: bool
    max_reference_images: int

    def generate(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out_path: Path,
        references: Sequence[ReferenceImage] = (),
    ) -> ImageResult: ...
```

A provider receiving non-empty `references` while declaring `supports_reference_images = False` must raise `ConfigError`, never silently drop them. Silently ignored conditioning ships an inconsistent four-hour video with a fully green log.

A call that fails is not free, so a provider that raises attaches what the call was billed, when it knows, as `ProviderError.usage`; `None` means it could not say (a timeout), never that nothing was spent. §10.5 books both.

**Three LLM backends.** `claude_cli`, the default, shells out to the Claude Code CLI (`claude -p --json-schema`) and needs no SDK and no key; the CLI reports each call's cost. It bills only the Claude Code login: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `ANTHROPIC_BASE_URL` are withheld from the `claude` child, as are Claude Code's own session variables (`mnp_core.infra.env.is_claude_session_var`, a denylist of what a running session hands its children; every routing or config variable such as `CLAUDE_CODE_USE_BEDROCK` is kept, the rule the web module's children follow too), so a call started inside a Claude Code session behaves as one from a plain shell (§3.1). Each call runs from an empty temporary directory with no MCP server (`--strict-mcp-config`), no built-in tool (`--tools ""`; `--allowed-tools` only pre-approves tools, and with it alone the model tried 246 tool calls across 528 story calls) and no saved session (`--no-session-persistence`, unless sessions are chained), its system prompt passed as `--append-system-prompt-file`, a file in that directory, never on the command line. An npm install's `claude.cmd` runs through cmd.exe, whose command line stops at 8,191 characters; the longest a pass builds measures ~4,400, a binary whose path, or whose temp folder's path, holds a character cmd.exe would act on is refused when the backend is built (`shim_path_problem`), so every free pre-flight and `providers --json` say so, and a command line past the limit or holding such a character is refused again before each call (`ConfigError`, naming `CLAUDE_BINARY` and the native `claude.exe`). A missing or refused login is a `ProviderAuthError` (exit 4) that says to run `claude` and log in, or to use `--provider anthropic`. `anthropic` (`--provider anthropic`, `llm.provider: anthropic`) calls the Claude API through the Anthropic SDK (`mnp_story.providers.llm.anthropic_sdk`). It needs the `[anthropic]` extra (`anthropic>=1`) and credentials the SDK resolves — `ANTHROPIC_API_KEY` (or `ANTHROPIC_AUTH_TOKEN`) from the environment or `.env`, or an `ant auth login` profile — and checks both when it is built, so every paid command's `--dry-run` refuses (exit 2) what the run would. In exchange it carries none of Claude Code's ~24,700-token system prompt. Its request, for every call:

- **Structured output through `output_config.format`** (a JSON schema; the reply's text block is the JSON). No tool and no forced `tool_choice`, and no `temperature`, `top_p` or `top_k` — all 400s on Opus 5.5 / Opus 5 / Sonnet 5. The schema is the relaxed one `claude_cli` gets (§6.4.1), fitted to the structured-outputs grammar on a copy: unsupported keywords dropped, `const` sent as a one-value `enum`, every object closed.
- **`output_config.effort` always**, on every model that takes it (Opus 5.5, Opus 5, Sonnet 5, Fable 5.1): the run's `--effort`, `high` by default, because Opus 5.5's own default is `medium`. Haiku 4.5 takes none and is sent none.
- **Adaptive thinking** (`thinking: {"type": "adaptive"}`) on those models; never `disabled` or `budget_tokens`, which Opus 5.5 rejects. None on Haiku 4.5.
- **Streamed**, with `max_tokens` 64,000 (128,000 at `xhigh` and `max`, within the model's ceiling): a chapter's JSON is under 10k tokens and the rest of its output is reasoning, which an 8,000-token cap cut off. `--timeout` bounds the whole streamed call: the stream is read on a thread of its own and cut off at the deadline whatever it is doing — a reply that only pings (the SDK drops pings) or stalls included — raising `ProviderTimeout` with the prompt the stream counted as a floor; time a machine spent asleep counts toward it (one attempt, repeated by count, §10.2).
- **The system prompt is a cache breakpoint** (`cache_control: ephemeral`): every pass's system prompt is a packaged file, the same on every call of that pass, and the per-call material is in the user message after it.
- **No SDK retries** (`max_retries=0`): `call_with_retry` is the one policy (§10.2), and `call_counted` books every attempt it makes. The SDK's typed errors map onto it: 400 and other 4xx permanent, 401/403 `ProviderAuthError`, 404 a `ConfigError` naming the model, 429 `ProviderRateLimit` with `Retry-After`, 408/409/5xx/529 retryable, 402 and a `billing_error` `ProviderQuotaExceeded` (exit 10); an error event mid-stream by its `error.type`. A transport error while the stream is read, which the SDK lets through unwrapped (its HTTP library's `ReadTimeout`, `ReadError`, `RemoteProtocolError`), is a `ProviderTimeout` (a timeout) or `ProviderServerError` (the rest), with the same floor. An HTTP error answer carries a known zero cost, a 402 included; an unknown model (404) is a configuration error, refused and never booked as a call. A timeout, a dropped connection or a mid-stream error after `message_start` carries the prompt the stream counted — input, cache writes and reads — as a floor (`Usage.partial`): booked, so the ceiling counts it, and still counted as a call of unknown cost, since the output generated so far arrives only in `message_delta`, at the end. One before any event carries none.
- **The price table is the bill.** The API reports tokens, not dollars, so a model with no `PRICES` row — reachable only under `--allow-unknown-model` — would book every call at $0 and no ceiling could trip. Every paid command, and its `--dry-run`, refuses such a model under any `--max-cost` (exit 2), the web's mandatory ceiling included; with no ceiling it may run, each call counted as of unknown cost.
- **No server-side refusal fallbacks.** A fallback would change which model wrote a chapter, and a checkpoint pins the model of every pass it holds. `stop_reason: refusal` is a permanent `ProviderError` naming the category; `max_tokens` a `ProviderBadResponse` (its JSON is cut off); both, and a reply that is not a JSON object, carry the paid call's usage.

The API reports tokens, not dollars, so its cost is the provider's price table: a row for every `KNOWN_MODELS` id at list (input, output, and a per-model cache-read rate; five-minute cache writes at 1.25× input), so no model is booked at $0. **It has not been measured on a live run.** `estimate` prices it from the `claude_cli` measurements by a derived factor — 0.85× the cost, 0.95× the time (`estimate.BACKEND_FACTORS`, whose comment carries the arithmetic) — and reports `measured: false`. One live smoke test (`tests/test_llm_live.py`, `RUN_LIVE_TESTS=1`) makes a single small structured call.

`antigravity_cli` (`--provider antigravity_cli`, `llm.provider: antigravity_cli`; `mnp_story.providers.llm.antigravity_cli`) shells out to the Antigravity CLI, `agy`, and like `claude_cli` needs no SDK and no key; it bills the Antigravity login alone (§3.1). agy has no flag that turns its tools off, and its default agent carries some sixty — shell, file writes, web search, a browser — so every call writes a custom agent into its own empty temporary directory (`.agents/agents/mnpstory.md`, selected with `--agent`) with `excludeDefaultComponents: true`, which drops the default tools and system prompt, and `tools: [finish]`, the one tool through which agy returns a `--json-schema` reply (without it the reply came back as prose, several turns long). The pass's system prompt is that agent's body (its H1 headings demoted, so it stays one section); the prompt is one `stream-json` message on stdin, never on the command line; the relaxed schema (§6.4.1) is a file in the directory. The call runs with `--sandbox`, `--disable-slash-commands` and `--print-timeout` at `--timeout`, the process given 30 s past it. Its default model is `gemini-3.8-flash-high` (`runner.default_model_for`: each backend's own default, every pass alike); `antigravity_cli.MODELS` extends `KNOWN_MODELS` as a typo guard, and `--effort` is passed only when given — nothing is pinned, since a Gemini model id carries its thinking level. agy reports tokens and no cost, so every call's `Usage` is marked `partial` at $0: counted as a call of unknown cost, assumed at its stage's measured price against `--max-cost` (§10.5), never booked as free. agy's `AGY_ERROR` line on stderr maps onto the retry policy (401/403 `ProviderAuthError` saying to run `agy` and sign in; 429 or `RESOURCE_EXHAUSTED` `ProviderRateLimit`; 5xx or `retryable` `ProviderServerError`; an unknown model a `ConfigError`); agy refusing its own input before any request, and a refused login, are a known $0. A result with no structured output is `ProviderTimeout` when agy's own deadline ended the turn, else `ProviderBadResponse`, the text never scraped for JSON. **It has not been measured on a live run**: `estimate` prices it at the `claude_cli` figures (`BACKEND_FACTORS` 1.0, 1.0) and reports `measured: false`.

A registered backend can be **disabled**: every command refuses it with a `ConfigError` before anything is built, priced or spent (`mnp_story.providers.llm.base.DISABLED_PROVIDERS`, checked by `check_provider`, which `get_provider` and `estimate` both call), `schema --json` lists it `enabled: false` with the reason, and no web screen offers it. None is disabled today. `anthropic` was, until it was rebuilt: it had been written for models that are gone — the current ones returned 400 for its `temperature` and forced `tool_choice`, its 8,000-token cap truncated a chapter whose thinking cannot be switched off, and it sent no effort.

---

## 5. Directory Structure

Two independent trees, owned by two programs. Neither writes into the other.

### 5.1 Story workspace — owned by `mnp-story`

```
stories/
  hundredfold_20260919_1104/        # a story bundle (§4.5)
    bundle.json
    script.json                     # THE CONTRACT
    transcript.txt
    story_bible.json
    outline.json
    continuity.json                 # final ledger state (phrase counts of 2+ only, §6.6)
    quality_report.json
    originality_report.json
    .work/                          # regeneration state; not part of the contract
      story_state.json              # the checkpoint: every chapter as generated,
                                    # each chapter's folded ledger update (the
                                    # record is rebuilt from them), spend, budget,
                                    # compaction's digests (§6.6), reconciliation (§6.9)
      ch_01.plan.json               # 1c chapter plan (the escalation gate's
                                    # planned tiers)
      ch_01.audit.json              # 1f findings + resolution
```

`script.json` is assembled from the checkpoint's chapters by `mnp_story.bundle.write_story` once the §6.8 gate rounds have run, whatever their verdict: a bundle that fails a structural gate is still written, since it was paid for and is worth inspecting, and its `bundle.json` records `fail` so production refuses it (§6.8, §11.3). `.work/` is dot-prefixed to signal that a bundle copied without it is still valid and produceable — only regeneration needs it.

### 5.2 Production project — owned by `mnp-produce`

```
projects/
  hundredfold_run1_20260919_1402/
    run.json                        # production state (§5.4)
    config.resolved.yaml            # effective config, secrets redacted
    source_bundle.json              # copy of the consumed bundle.json
    01_script/
      script.json                   # verbatim copy of the consumed contract
    02_audio/
      ch_01/ scene_0001.mp3 scene_0002.mp3 …
    03_images/
      _characters/
        manifest.json
        noh_kiyan/
          v1_bust.jpg  v1_body.jpg  v1.npy
          v2_bust.jpg  v2_body.jpg  v2.npy
        seo_danbi/
          v1_bust.jpg  v1.npy
      ch_01/ scene_0001.jpg scene_0002.jpg …
    04_output/
      final_video.mp4
      chapters/
        ch_01_the_nested_gate.mp4
        ch_02_system_awakening.mp4
      metadata.json
      chapters.txt                  # paste-ready "00:00 Chapter 1 — …"
      transcript.txt
      captions.srt                  # full-length
      captions/ch_01.srt …          # per-chapter, zero-based
      characters.md                 # cast sheet + consistency stats
      thumbnail.jpg
    05_work/                        # intermediates; pruned per chapter
      ch_01/ scene_0001.mp4 …  scene_concat.txt
      ch_01.mp4                     # pre-loudness chapter render
      chapter_audio_concat.txt      # ← lists 05_work/ch_NN.mp4   (§9.4 measure)
      final_merge.txt               # ← lists 04_output/chapters/ (§9.5 merge)
      all_audio.wav
      loudnorm_pass1.json
    06_state/
      ch_01.json  ch_02.json  …     # per-scene status + source hashes (§5.4)
    logs/
      run.log
      ffmpeg/ch_01_scene_0001.log …
```

The two concat manifests are deliberately distinct files. `chapter_audio_concat.txt` lists the **pre-loudness** chapter renders and is consumed only by the audio-only measurement pass; `final_merge.txt` lists the **post-loudness** published chapters and is consumed only by the final merge. Using one filename for both silently corrupts whichever step runs second.

One story bundle may be produced many times — different voices, styles, or image providers — each into its own project directory. The bundle is read-only to `mnp-produce`.

### 5.3 Naming rules

- **`scene_id` is an identity, not an index.** It is allocated once, at generation, as a four-digit sequential number, and is **never reassigned**. Scene *order* is array position within the chapter; nothing infers order from the id.
  - Deleting a scene leaves a permanent gap in the numbering. This is correct and expected.
  - Inserting a scene between `0097` and `0098` gives it a letter suffix: `0097a`, then `0097b`. Pattern: `^[0-9]{4}[a-z]?$`.
  - The web module's Edit screen (§12.5) adds a scene right after any other with the next suffix of that scene's number that no scene of the story holds or has held — `0097` → `0097a`, after `0097a` → `0097b`, placed by array position — skipping every id in any part's script, stamp (`hashes.scenes`), recorded earlier parts (`prior_scene_ids`) or kept validated copies, and every id a promised answer cites, so a stale citation of a cut scene never lands on a new one.
  - A §6.8 gate rewrite keeps its chapter's ids in order. Fewer scenes leave gaps; more take the unused numbers before the next chapter's first id, then letter suffixes on the last. It never takes an id another chapter holds, in its own part or the next.
  - Renumbering is available only via `mnp-story validate --renumber`, which warns that it changes every downstream scene hash and therefore discards the corresponding audio, images, and clips. On a story root it renumbers every part as one sequence — part N continuing from part N−1's last id, every part loaded before any is written — and re-points `continuity.json` closure citations, `.work/*.audit.json` and `quality_report.json` findings in the same restamp; a citation of a deleted scene is cleared, not left to land on another scene, so the closure gate reports it. It is refused on one part of a multi-part story, and while `story.json` lists parts not yet written.

  This rule exists because globally sequential ids plus hand-editing would otherwise cascade: inserting one scene in chapter 3 would renumber 650 scenes, change every hash, and invalidate the entire production — exactly the outcome per-artifact hashing exists to prevent.
- Files are grouped into `ch_NN/` directories so no directory holds 960 entries.
- Chapter ids are zero-padded to 2 (`ch_01`), or 3 beyond 99 chapters.
- Chapter output filenames append a slug of the chapter title: `ch_03_the_sealing_gate_raid.mp4`.
- `character_id` is a lowercase slug, unique per bundle, max 32 chars. Variants are `v1`, `v2`, … in first-appearance order across the whole story, never reassigned; a bundle may carry a subset of them.
- `_characters/` is underscore-prefixed so scene globs never collide with reference sheets.
- Bundle slug derives from the premise. Project directory defaults to `{bundle_id}_run{N}_{timestamp}`, where N is the next unused run index for that bundle.
- A part's `bundle_id` is `<story_id>_part_NN`, `story_id` being the story folder's name. Every derived `bundle_id` fits the contract's 80 characters: a longer name is cut and given an 8-hex hash suffix, keeping `_part_NN` visible. An existing bundle's id is never rewritten, so a part written as `part_01` keeps that id.
- **A bundle folder must be portable** — creatable on every platform the bundle may travel to (§4.6): no Windows reserved device name (`CON`, `PRN`, `AUX`, `NUL`, `CONIN$`, `CONOUT$`, `COM1`–`COM9`, `LPT1`–`LPT9`, `COM¹²³`, `LPT¹²³`, with or without an extension), no trailing dot or space, none of `<>:"/\|?*` or a control character, in any component of `-o`. `mnp-story` refuses such a name in the free pre-flight of `generate` and `outline` (exit 2), and `mnp-web` refuses the same set.
- Collision with an existing directory aborts unless `--resume` or `--force`. On the story side the collision is a finished bundle (`script.json` at the root or in a `part_*/`); `--force` without `--resume` then also deletes the previous story's `mnp-story` files the new run will not write over — part folders beyond the new scope, root bundle files when the story becomes multi-part, `story.json` when it becomes single, old validation reports and `.work` sidecars — once the new story is written, and not before: the list is kept in the checkpoint (`force_cleanup`), so a run that fails, stops at its ceiling or is interrupted leaves the previous story whole, and the resume that finishes it removes them then. They are listed first by the dry run as `removes` and named in the confirmation prompt, and with no terminal `--yes` is required. Files it did not write are left alone: nothing in a root that is not an mnp-story bundle, checkpoint or story index, no part folder whose `bundle.json` does not name this story, and nothing reached through a link out of `-o`. A new run replaces a checkpoint already in `-o` at its own first save; a failure before then leaves that checkpoint untouched, and a checkpoint holding paid chapters is not replaced from a script without `--yes`.

### 5.4 State files

Neither program reads the other's state. Production splits its own to avoid write amplification — at 960 scenes, rewriting one monolithic file after every scene means writing megabytes hundreds of times. The story side does not: it writes once per pass and per chapter, not per scene, so it keeps one checkpoint, rewritten whole each time (about 1 MB after ten chapters, growing some 115 KB a chapter, so negligible at fifteen to twenty chapters and a few megabytes rewritten a hundred-odd times at the plan's 96-chapter maximum).

**Story side:** `.work/story_state.json` (the passes held, every chapter written, each chapter's folded ledger update, costs, regeneration counters, what the run was confirmed for, compaction's cached digests of the oldest record — §6.6 — and which arcs a parallel run has reconciled — §6.9 — and every `regen-chapter` on the story, §11.2) written atomically after every pass and every chapter; the per-chapter record is rebuilt from the updates rather than kept as snapshots.

**One writer per story folder.** `.work/writer.lock`, in the folder that holds (or will hold) the story's checkpoint — the story's root, for one part of a story in parts, found by its manifest and never its folder name (`mnp_core.infra.lock.lock_root`) — is an operating-system lock (`msvcrt.locking` on Windows, `fcntl.flock` elsewhere), not a pid file: the OS releases it when its holder dies, however it dies, so a crashed run never strands its story. Every writer of a story takes it, non-blocking, before it reads what it will replace and holds it until it ends: `generate` (a resume included), `outline`, `regen-chapter` and `validate` — never under `--dry-run`, and never `audit`, `show` or `estimate`, which write no bundle — and `mnp-web`'s Edit screen around each save (§12.5). The holder writes `{pid, command, since}` into the file — the command, never its arguments — so a refusal and `show --what checkpoint` can name it; a release removes the file. A second writer is refused (§10.4).

**Production side:** `run.json` (run metadata, consumed bundle, stage statuses, chapter rollups, costs, errors) written atomically per chapter transition; `06_state/ch_NN.json` (per-scene asset status plus **the bundle hash each asset was produced from**, which drives §10.4) written atomically per scene.

### 5.5 Web module workspace — owned by `mnp-web`

A third tree, and a deliberately small one (§12.4). It holds only what cannot be recovered by reading a bundle.

```
.mnp-web/
  jobs.db                           # SQLite job index: run id, argv, pid,
                                    # exit status, timings, log path
  server.lock                       # held by the one server using this tree
  presets/
    <name>.yaml                     # --config presets the Presets screen edits (§12.5)
  configs/
    <name>-<sha>.yaml               # the pinned copy a run was reviewed and started with;
                                    # keep while any run started from it may be resumed
  runs/
    r_20260924_2104_a3f1/
      events.jsonl                  # the child's stderr: its --log-json stream, as emitted
      stdout.log                    # the child's stdout: the human report
      argv.json                     # exactly what was invoked, for reproduction
```

A preset is operator input, and a pinned copy is part of what a run was confirmed with: a resume passes the same `--config` path, so deleting `configs/` makes every later resume of a preset-started run fail its pre-flight. Neither can be recovered from a bundle, which is why both live here.

Everything else the UI shows is read live from the story workspace. The job index deliberately does **not** mirror story state: `script.json` may be edited by hand between runs (§4.5), and a second copy of the same facts starts disagreeing at that moment.

`events.jsonl` is retained after a run so a reopened page can backfill the progress stream rather than showing an empty log for a run that already finished, and so a failure stays diagnosable after the browser is gone. It was first specified as `stdout.jsonl`, which named the wrong stream: `--log-json` writes to **stderr**, and stdout carries the report (§12.7). Both streams go straight to these files rather than through pipes, so a child keeps logging after the server that started it has gone. A line in `events.jsonl` that is not JSON — a traceback, a torn last write — is kept verbatim and wrapped as an `output` record when read. `argv.json` is what makes a web-started run reproducible from a shell, which is the property that keeps the web module a convenience rather than a dependency: the argv, the working directory, a shell-ready command line, and the environment the server gave the child: the fixed variables it sets (`PYTHONIOENCODING`, `PYTHONUTF8`, `PYTHONUNBUFFERED`, `NO_COLOR`), with their values, which a shell reproduction needs and none of which is a secret; and, by name only, the variables it removed and those its settings supplied (`unset`, `from_settings`). The argv is exact; the command line is built from the redacted argv, so a secret in any option shows as `[REDACTED]` there (and is rebuilt that way whenever it is served, for files written before this rule). A premise or a regeneration's notes shaped like a secret never get that far: the web refuses them before any pre-flight (`launch.SECRET_CHECKED`), since the run would send them to a model and write them into the bundle and its checkpoint while every page showed them redacted — the Edit screen's rule for what it writes, held to every free text a run is handed.

```json
{
  "run_id": "hundredfold_run1_20260919_1402",
  "created_at": "2026-09-19T14:02:11Z",
  "updated_at": "2026-09-19T20:43:31Z",
  "source_bundle": {
    "bundle_id": "hundredfold_20260919_1104",
    "script_hash": "sha256:9f21…",
    "generated_by": "mnp-story 1.0.0",
    "validated_at": "2026-09-19T11:31:08Z"
  },
  "config_hash": "sha256:3f9a…",
  "duration_projection": {
    "estimated_final_s": 10804, "target_s": 10800, "delta_pct": 0.04
  },
  "stages": {
    "tts":        { "status": "done" },
    "characters": { "status": "done" },
    "images":     { "status": "partial", "scenes_done": 714, "scenes_failed": 6 },
    "assembly":   { "status": "pending" }
  },
  "chapters": [
    { "chapter_id": "ch_01", "title": "The Nested Gate",
      "scene_range": ["0001", "0048"], "audio": "done", "images": "done",
      "render": "done", "duration_s": 731.4,
      "output": "04_output/chapters/ch_01_the_nested_gate.mp4" }
  ],
  "characters": {
    "noh_kiyan": { "tier": "principal", "scene_count": 402,
      "variants": [
        { "variant_id": "v1", "from_chapter": "ch_01", "seed": 4417902,
          "views": { "bust": "…", "body": "…" } },
        { "variant_id": "v2", "from_chapter": "ch_07", "seed": 4417902,
          "views": { "bust": "…", "body": "…" } }
      ],
      "consistency": { "mean": 0.86, "min": 0.74, "below_threshold": 9 } }
  },
  "costs": { "tts_chars": 162400, "tts_usd": 32.48,
             "image_count": 741, "image_usd": 18.11, "total_usd": 50.59 },
  "errors": []
}
```

---

## 6. Stage 1 — The Story Engine (`mnp-story`)

This stage determines whether the output is worth hours of a viewer's time. Everything downstream is faithful execution of what it decides.

All outputs in this section are written **inside the bundle directory** — `<bundle>/story_bible.json`, `<bundle>/.work/story_state.json`, and so on (§5.1). The `01_script/…` layout belongs to the production project and is never written by `mnp-story`.

### 6.1 Why multi-pass

A single call cannot produce 36,000 coherent words, and iterative "write the next chapter" prompting fails in three specific, reproducible ways:

1. **Drift** — established facts mutate. A character killed in chapter 4 reappears in chapter 11.
2. **Unearned climax** — with no fixed destination, the model escalates at random and the finale does not land.
3. **Repetition** — the same phrasings, beats, and set-pieces recur because the model has no memory of having used them.

The engine attacks each directly: an **arc outline that fixes every climax and tier before a word of prose** (fixes #2), a **structured continuity ledger** carried into every call plus an adversarial audit (fixes #1), and **deterministic post-hoc gates with bounded regeneration** (fixes #3).

### 6.2 Pass 1a — Story Bible

One call on the strongest configured model. Output `<bundle>/story_bible.json`.

```json
{
  "schema_version": 1,
  "title": "The Hundredfold Ledger",
  "logline": "A discarded hunter awakens a ledger that multiplies every gain a hundredfold, and every loss with it.",
  "hook": "Every hunter the guild wrote off came back smaller. He came back with a balance sheet.",
  "central_conflict": "His multiplier can make him the fastest-climbing hunter the city has seen, but it turns every mistake into a catastrophe a hundred times worse.",
  "narration_voice": "Third person past tense, terse, urgent. Short declaratives at climaxes. No rhetorical questions.",
  "world": {
    "setting": "Modern Seoul, fifteen years after the Gates opened",
    "rules": [
      "A Gate cleared below its rank reopens one size larger",
      "A ledger is bound to one body for life and cannot be traded"
    ],
    "visual_identity": "rain-slick neon, brutalist guild towers, cold blue mana light"
  },
  "power_system": {
    "name": "The Ledger",
    "tiers": ["Unlisted", "Opened Line", "Standing Balance", "Collateralized",
              "Leveraged", "Underwritten", "Zero-Sum Reserve"],
    "cost_of_power": "Every gain is multiplied a hundredfold, and so is every loss"
  },
  "characters": [
    { "name": "Noh Kiyan",
      "role": "protagonist",
      "appearance": "Late-teens Korean man, lean and wiry, messy jet-black hair over dark grey eyes, pale skin, a thin scar through the left eyebrow, worn black hunter's jacket with a frayed collar.",
      "identity_cue": "Noh Kiyan, black-haired young hunter in a worn black jacket",
      "want": "To climb fast enough that no guild can write him off again",
      "flaw": "Trusts the rush of a multiplied gain over his own judgement" }
  ],
  "tone_guardrails": ["no comedy undercut in arc climaxes", "no deus ex machina rescues"]
}
```

Note the fields that are **not** here. There is no `ending`, no `themes`, no
`factions`, and no `character_id` — the first by design (below), the rest
because nothing downstream consumed them and every field is a way for
structured output to fail (§6.4.1). `character_id` and cast `tier` are derived
after parsing.

**The bible's job is immersion, not resolution.** `hook` is the highest-leverage field: a concrete, physical image that implies a question, because these videos are lost or won in the first thirty seconds. `cost_of_power` is the second: a ladder with a price is a ladder the story can charge, repeatedly, and that recurring threat is what sustains attention across hours. `world.rules` are written to be specific enough to be *broken*, so later passes have something to violate and the audit has something to check against.

`power_system.tiers` is an **ordered list** and becomes the machine-checkable escalation ladder used by the G4 gate. `narration_voice` and `tone_guardrails` are injected into every chapter call to hold register steady across 36,000 words, and `narration_voice` is copied into the contract's `style` block so the operator can pick a matching TTS voice.

**The bible does not script an ending, and this is deliberate.** An earlier design fixed the finale here, on the reasoning that a known destination prevents drift. That was traded away for two reasons. The first is quality: a blueprint that already knows how it ends tends to produce chapters that march toward it, and the genre lives on the feeling that the outcome is genuinely open. The bible's job is to load the story with pressure — a hook, a cost, a rule that can be broken — and leave the answer unwritten. The second is mechanical: every field in this pass is a field the provider's structured output can fail on, and the ending block was six of them.

**The anti-drift anchor still exists; it moved one pass later.** The arc outline (§6.3) fixes every arc's climax, payoff, and tier before a single word of prose is written, and the final arc's `tier_end` is the escalation target. The destination is still decided up front — by the outline rather than the bible — so the protection against an unearned climax is retained while the bible stays small and open.

#### 6.2.1 Originality enforcement

The story is invented here, from the premise, and from nothing else. The pipeline never ingests a source text — there is no field, flag, or code path that accepts one. That structural fact is the primary protection; the checks below defend against the model reproducing a work it memorised during training.

**The distinction that makes this tractable.** Copyright protects *expression*, not ideas. Genre furniture is not protectable and must not be flagged: a weak hunter who gains a levelling system, monsters emerging from portals, a guild ranking ladder, a hidden dungeon — these are the genre, and a gate that rejected them would reject every viable story. What must be blocked is specific expression: named characters, named places and artefacts, distinctive plot sequences, and signature lines from an identifiable work.

**1. Premise guard** (deterministic, pre-flight, free). Before the bible call, the premise is matched against the protected-names list and against intent patterns (`recap of`, `explained`, `full story of`, `summary of`, `season \d+ of`, `chapter \d+ of`, `retelling of`, `retell the story of`). Each needs its "of": recap, summary or retell on their own ("a spy who must recap every mission", "a summary execution", "a bard who can retell any story into reality") are trope language and pass (AC20). A hit **aborts** with `ConfigError`, naming the match. A premise of the form `recap <some listed title>` never reaches an API. So does a premise longer than `script.json` can carry (500 characters, Appendix A): the contract first sees it at bundle write, after every paid call, and shortening it afterwards changes the fingerprint `--resume` checks. The guard runs in `generate --dry-run` too.

**2. Bible system prompt constraints.** `prompts/bible_system.md` states that the story is invented — not an adaptation, a recap or a retelling — and must not use, adapt or lightly rename character names, place names, artefact names, organisation names, techniques or ranks from any existing manhwa, manhua, manga, anime, novel, film, or game; that genre conventions and tropes are encouraged; and that if the premise resembles a known work, the model must deliberately diverge in cast, setting specifics and the power system's mechanism — never by deciding an ending, which the blueprint leaves open (§6.2): neither this prompt nor a reroll's avoid-instructions ask for one. It does not name plot sequences or lines of dialogue, and no later pass — where those are written — carries an originality instruction of its own. This is instruction, not enforcement — hence layers 1, 3, and 4.

**3. Name collision gate** (deterministic, free). Every proper noun the bible produces — `characters[].name`, faction ids and names, place names, artefact names, `power_system.name` and its tier labels — is checked against the protected-names list. Places and artefacts have no field of their own, so the bible's prose — `logline`, `hook`, `central_conflict`, `world.setting`, `world.rules`, `cost_of_power` and each character's `appearance`, `identity_cue`, `want` and `flaw` (`StoryBible.running_text`) — is searched as running text with the same matcher and allowlist; a hit there is a collision like any other. Style strings (`visual_identity`, `narration_voice`) and `tone_guardrails` are not searched. A hit **regenerates the bible** with the collided names supplied as a ban list, up to twice (fixed in code, `generate_bible(max_regenerations=2)`; there is no config key), then fails with `StoryStructureError`. The same gate runs again over the assembled script in §6.8 to catch names introduced mid-story.

**Where the list is found.** The packaged `config/protected_names.txt` ships **empty**, because criterion 21 forbids the repository from containing franchise names — so "populate it" and "do not commit it" are the same instruction, and a correctly configured machine still failed the documented one-line command until `--protected-names` was passed by hand. When no path is given, the list is therefore discovered, most specific first:

1. `$MNP_PROTECTED_NAMES` (read like any other setting, so it works from `.env`);
2. `config/protected_names.local.txt`, relative to the working directory and beside the packaged list — gitignored, so both constraints hold at once;
3. the packaged `config/protected_names.txt`.

A file that exists but holds no entries does not shadow a populated one later in the order: a blank file left by half-finished setup would otherwise disable the gate while looking configured. A path given **explicitly** is used exactly as given and never falls back — silently substituting a different list is how an operator comes to believe a gate ran. When nothing is found the error names every location it tried.

**Protected-names list format**, shipped seeded and operator-maintained:

```text
# One entry per line. Blank lines and # comments ignored. UTF-8; a byte-order mark
# (Notepad writes one) is ignored, as in the allowlist and banned_phrases.txt.
# Optional type prefix, informational only: title: | character: | place: | artefact:
# Entries are matched as whole normalised token sequences, never as substrings.
title: SOME_FRANCHISE_TITLE
character: SOME_PROTAGONIST_NAME
place: SOME_SIGNATURE_LOCATION
```

Normalisation before comparison: NFKD, casefold, strip diacritics, collapse internal punctuation and whitespace, drop hyphens and apostrophes, and strip punctuation from each token, so `Name.` still matches. Hyphenation and spacing variants of an entry match it — `Tae-mun Varn`, `Taemun Varn` and `Tae Mun Varn` are one name (§14.1) — while a hyphenated compound still names its first word (`Ashborne-forged`). A match that joins tokens never joins a one-letter token (`F-rank` is not `Frank`), which applies to variants of an entry listed without that hyphen: an entry listed with a hyphen matches its own spelling, even when one part is a single letter (`Q-Ranger`, `Zed-9 Unit`), and in running text a spacing variant needs every written word in it capitalised (`ash borne` is two words). The text is searched as written and with trailing possessives dropped, and the hits merged, so `Name's` matches `Name` and an entry that itself holds a possessive (`The Warden's Ember Codex`) still matches where the text writes it. Matching is on whole normalised token sequences so that a generic word inside a protected phrase never matches alone. **In running text — narration, image prompts, chapter and plan cliffhangers — a one-word entry matches only a word written with a capital**, as a name is (sentence starts included): folded, a one-word character name that is also an ordinary word matched the lowercase noun (`slick with weed.`), and the allowlist cannot help without clearing the name itself. An entry of several words matches in any case everywhere, and titles, the premise and blueprint names are matched in any case: Title Case carries no signal, an operator may type a premise in lower case, and blueprint fields are proper nouns by construction. There is one matcher (`mnp_story.gates.find_names`), used by the blueprint check, the chapter-plan check (§6.4) and the script-level gate (§6.8 gate 3) alike, and `config/protected_names.allowlist.txt` holds confirmed false positives and is checked first by all three. Generic genre vocabulary must never be added to the list; the allowlist exists so an over-broad entry can be neutralised without deleting it — and since matching is case-insensitive, a single-word entry that is also an ordinary word will hit ordinary prose and belongs there.

**4. Originality audit** (LLM, one call). The bible's logline, cast, power system, hook, and central conflict are presented with the question: *does this closely track a specific existing published work? Name it and cite the specific overlaps, or state that it does not.*

```json
{
  "verdict": "diverges",
  "closest_known_work": "generic progression-fantasy dungeon genre",
  "overlap_type": "tropes_only",
  "specific_overlaps": [],
  "risk": "low"
}
```

`overlap_type` is one of `none`, `tropes_only`, `structural`, `specific_expression`. `tropes_only` passes silently — that is the genre working as intended. `specific_expression` regenerates the bible once with the cited overlaps as avoid-instructions, then **fails the run** rather than spending $50 rendering it.

`structural` **regenerates the bible once, with the cited resemblances as avoid-instructions, and then proceeds with a warning if it recurs.** This is a revision: it previously logged a WARNING and continued, on the correct reasoning that copyright protects expression and not shape. In practice that reasoning covered too much. A measured run on the premise *"a cartographer who can walk into any map he draws"* returned `structural` citing four concrete plot elements — a disgraced-cartographer protagonist, a parent trapped in a place reachable only by a precisely rendered hand-drawn map, the map object's physical integrity being load-bearing for the hidden world, and the trap-street conceit — against a named 2022 novel. That is not "same broad shape"; it is a finding the operator should have had acted on before $18 of prose was bought on top of it. A blueprint reroll is ~$0.25 and the second attempt is told exactly what to diverge from, so the reroll is always worth taking.

It stays non-fatal, because the classification is a judgement call and aborting would deny the operator the read-through that criterion 26 makes the last line of defence. A recurrence is recorded in `originality_report.json` and in `bundle.json.gates.originality`, which is the same mechanism the quality verdict uses, so `mnp-produce` can surface it before anything is rendered.

The audit is a single cheap call on the bible rather than a pass over 36,000 words. The bible is where a derivative story is decided; if the cast, world, and power system are genuinely invented, the chapters cannot retell someone else's plot.

**Results** go to `<bundle>/originality_report.json` and into `bundle.json.gates.originality`, which is `not_checked` when the audit did not run. The report's `name_gate.result` is `not_run` when no names were checked (no list, under `--no-name-gate`), never a pass. The report and `characters.md` each carry a line stating the story is AI-generated and was not adapted from a source work.

**Art style is separate and is the operator's call.** Visual style is not protected the way a character or plot is, and the default `image.style_suffix` describes the aesthetic rather than naming a commercial title. The name gate is deliberately **not** applied to style strings, because doing so would prevent describing a genre that has essentially one name.

**What this does not do.** These checks reduce a real risk; they do not eliminate it and are not legal advice. A model can produce an infringing passage no blocklist anticipates, and "the AI wrote it" is not a defence for what an operator publishes. The human read-through (criterion 26) is the last line, and §15 tracks the residual risk as High.

### 6.3 Pass 1b — Arc Outline

One call. Output `<bundle>/outline.json`.

```json
{
  "arcs": [
    { "arc_id": "arc_1", "title": "The Nested Gate",
      "goal": "Survive the dungeon that kills the party",
      "antagonist": "The Statues of the Sunken Reliquary",
      "escalation": "A D-rank clear becomes an S-rank death trap",
      "climax": "Kiyan accepts the System's contract as the last survivor",
      "payoff": "He walks out alive and re-ranked",
      "tier_start": "E", "tier_end": "D",
      "stakes_start": 2, "stakes_end": 4,
      "chapter_count": 2 }
  ],
  "thread_registry": [
    { "thread_id": "what_is_the_system", "label": "what the system is",
      "question": "What is the System, and why did it choose him?",
      "importance": "major", "opened_in_arc": 1, "must_close_by_arc": 6 }
  ]
}
```

`arc_id` and `thread_id` are derived (`Outline.finalise`), never asked for (§6.4.1); a thread's arcs are 1-based positions, since an integer cannot be misformatted. The tier ladder is the bible's `power_system.tiers`, not repeated here. An arc carries no duration and no list of who it introduces: its length is its `chapter_count`, and the words follow from the plan (§3.4).

Validated immediately, before spending anything on chapters:

- Arc count within `story.arcs` (the range after it is fitted to the chapter budget, as `outline` and `estimate` fit it; a resumed checkpoint's outline is not re-judged).
- Every `tier_start` and `tier_end` is one of the bible's tiers, spelled exactly. `tier_end` of arc N equals `tier_start` of arc N+1, and every arc strictly increases the tier — always: no setting turns this off (§3.2).
- The final arc's `tier_end` is the story's escalation target, and must be strictly higher than the first arc's `tier_start`. Because the bible no longer scripts an ending (§6.2), this is where the trajectory is pinned.
- `stakes_end > stakes_start` for every arc (integer 1–10).
- The registry holds at least one thread, and every thread's `opened_in_arc` and `must_close_by_arc` name arcs that exist, the deadline no earlier than the opening.
- The arcs' `chapter_count`s sum to within 25% of the story's planned chapter count (`duration.CHAPTER_COUNT_TOLERANCE`, §3.4).
- In a story told in parts, every part's arcs hold at least one thread's `must_close_by_arc`: each part is a whole video and must answer a question it raised (`outline._part_payoff_problems`).

- Each part's split — the chapters its arcs hold, cut on arc boundaries (§3.4) — fits one bundle: 2–40 chapters, and within the part's scene cap at every draft's ceiling (§3.4's plan bounds, `duration.plan_problems` with the actual split).

A failure triggers one repair round-trip listing the specific violations, then aborts: an outline that still fails schema validation after its repair is a `StoryGenerationError` (exit 5), and one that parses but still breaks a rule above a `StoryStructureError` (exit 11) — either before any chapter is bought. Catching a broken escalation ladder here costs one LLM call; catching it after generation costs the whole run.

**The cast is closed at the bible.** An arc's `antagonist` who is not a cast member is described by role, never given a personal name. No later pass can draw a person the bible does not contain, and a name invented here travels through the chapter plans into the prose, where assembly drops it from `characters_in_scene` while the narration keeps it.

### 6.4 Pass 1c — Chapter Outline

One call per arc, parallelisable across arcs since each depends only on the bible and its own arc record.

```json
{
  "chapters": [
    { "chapter_id": "ch_03", "arc_id": "arc_2", "title": "The Sealing Gate Raid",
      "summary": "Kiyan is trapped in a Sealing Gate with a C-rank party that will not follow him.",
      "beats": [
        "Cold open: the gate seals behind them",
        "The party leader refuses to let Kiyan lead",
        "First echo binding, performed in secret",
        "Turn: the boss is a Sovereign fragment",
        "Cliffhanger: the fragment speaks his name"
      ],
      "cliffhanger": "The fragment speaks his name before the cut",
      "characters_present": ["Noh Kiyan", "Min Seol"],
      "tier_at_chapter": "C" }
  ]
}
```

`chapter_id` and the chapter's word target are derived — position gives the first, the duration plan's uniform `words_per_chapter` the second — and `characters_present` names cast members as the bible spells them. There are no hook or cliffhanger flags: the opening is the arc's first beat (below) and the scene emphasis of §6.5, and the cliffhanger is the field itself.

Validation: the arc gets exactly its `chapter_count` plans; every chapter but the story's last — a non-final part's last chapter included — has a non-empty `cliffhanger` when required; a plan's `title` and `cliffhanger` hold no protected name (the script gate's own list, matcher and allowlist, §6.2.1), because both are copied into `script.json` verbatim and no prose rewrite reaches them — found here, a name costs one repair of this call; a name that survives it stops the run (`StoryGenerationError`, checkpointed and resumable), where before it shipped on a title card; `characters_present` is always supplied and resolves against the bible — a name outside the cast is sent back for repair with the cast listed and an instruction to refer to anyone else by role, and a name that only shares a word with cast members (a surname two of them carry) is sent back asking for the exact spelling instead, since "by role" would write a cast member out. A name resolves exactly, case-insensitively, by a unique first name, by a unique run of the cast name's words — a surname, or the name without a leading title — or by a close spelling; at assembly a short form two cast members share is settled by the chapter's own planned cast. The bible is asked for names without titles, but a titled one still resolves; `tier_at_chapter` lies between the arc's `tier_start` and `tier_end` and never falls from one plan to the next within the arc (a step back is raised to the plan before it), and the arc's last chapter sits at `tier_end` — clamped and logged rather than regenerated, because §6.8 gate 1 holds the arc to that rung, and a last chapter planned short would be told it does not cross and fail the gate after its prose is paid for.

**Thread obligations are derived, not asked for.** The plan carries no `threads_touched` / `threads_to_close`: the registry already holds every deadline, so the questions whose `must_close_by_arc` is this arc are handed to 1c as beats the arc must contain, and — while the ledger still holds them open — to every 1d call in that arc (§6.5). The arc that opens the story is also given the bible's hook, and asked to plan the first chapter's first beat as that hook. §6.3's arc-level `threads_opened` / `threads_closed` are superseded the same way: the registry is the one place thread bookkeeping lives.

### 6.4.1 Schema design for structured output

Two constraints shape every schema this stage sends to a provider, both learned
from failures rather than predicted.

**A schema the model cannot satisfy fails as a timeout, not an error.** The
provider enforces structured output by re-prompting itself until the reply
validates, giving up after about five internal attempts. An unsatisfiable
schema therefore produces no diagnostic — just three minutes of silence and
`error_max_structured_output_retries`. The specific defect that caused this was
a schema generator stripping every key named `title` to remove Pydantic's
auto-generated annotation, which also deleted the bible's `title` *field* from
`properties` while leaving it in `required`; with `additionalProperties: false`
that is impossible to satisfy. Schema generation must therefore be
`properties`-aware, and a test (`find_dangling_required`, in the offline suite
`scripts/check.sh` runs) asserts that every `required` entry resolves to a real
property, for every model that is prompted.

**Value constraints belong in validation, not in the prompt schema.** Every
`minLength`, `maxLength`, and `pattern` sent to the provider is one more thing
its internal loop can miss, and a miss costs the entire generation rather than
one field. The schema handed to a model therefore carries structure, types,
enums, and field descriptions only; Pydantic applies generous bounds
afterwards, where a violation is visible, cheap, and repairable with a targeted
follow-up. Bounds are set to catch runaway output, not to enforce style —
style is the quality gates' job (§6.8).

**A bound the model cannot see must be stated or roomy.** Every bound stripped
from the prompt either has its target stated in the field description (a count,
or a length in characters or words) at no more than 0.6 of the bound, repeats a
value bounded where it is created, or has a measured maximum at no more than 0.6
of it. A test walks every prompted model and fails a bound with none of the three —
each earlier hidden-bound failure (facts at 10, injuries at 6) was found by a paid
run. Story-side bounds on anything copied into `script.json` sit inside the
contract's, floor and ceiling alike, and a test builds a script from a bible and
drafts at every story-side extreme to prove it.

**Derive identifiers, never ask for them.** `character_id`, `arc_id`, and
`thread_id` are all regex-shaped, all mechanically derivable, and all a way for
a whole generation to fail for no benefit. The model supplies names; the
pipeline slugifies. Arc references in the thread registry are 1-based integers
for the same reason: an integer cannot be misformatted.

### 6.5 Pass 1d — Chapter Scene Generation

One call per chapter, **strictly in order**. This is the volume pass (10–20 calls).

| Prompt component | Purpose | Approx. tokens |
| --- | --- | --- |
| Story bible (compressed) | World and its rules, power system and the cost of power, cast — no ending, which the bible does not script (§6.2) | 2,000 |
| Narration voice + tone guardrails | Register consistency | 300 |
| Current arc record | The arc's goal and climax | 300 |
| The story's opening (`ch_01` only) | The bible's hook, with the instruction to open scene 1 on it: the most gripping, specific image or question, within the normal scene band below — never a later part's first chapter, which continues the story | 100 |
| This chapter's outline | Beats to hit | 400 |
| Threads owed by this arc | Registry questions due in this arc and still open; the arc's last chapter is told to answer them on the page | 100 |
| **Continuity ledger** | Everything established so far (§6.6) | ≤6,000 |
| Verbatim tail of previous chapter | Last 2 scenes, for a seamless handoff | 300 |
| Anti-repetition ban list | Phrases already overused | 400 |

The bible, voice block, and tone guardrails form a stable prefix and **must** be sent as a cached prompt prefix (`cache_prefix`) to a backend that supports one. Across 20 chapters this is the difference between paying for ~46k input tokens once versus twenty times, and was to be most of why NFR14 is achievable. The arc record is appended after the cached prefix because it changes at arc boundaries. *The default `claude_cli` backend discards `cache_prefix` — each call is a fresh `claude -p` from an empty directory — which is part of why NFR14 is waived for it (§13).*

**Output** — one chapter, kept in `<bundle>/.work/story_state.json` until the bundle is written:

```json
{
  "chapter_id": "ch_03",
  "title": "The Sealing Gate Raid",
  "scenes": [
    { "scene_id": "0097",
      "narration": "The gate behind them turned red. Not the slow bleed of a closing rift — the instant, arterial red of a door deciding it was now a wall.",
      "image_prompt": "Noh Kiyan, black-haired young hunter in a worn black jacket, turning to look at a crimson dungeon gate sealing shut behind a frozen raid party, red light across their faces, wide shot, low angle",
      "characters_in_scene": ["noh_kiyan"],
      "beat_index": 0,
      "emphasis": "hook" }
  ]
}
```

**Narration constraints:** no scene numbers, speaker labels, sound-effect text, emoji, markdown, or parentheticals. Written to be *spoken* — numbers spelled out, abbreviations expanded. 25–50 words per scene, using the whole range (§6.8 gate 8). The story's first scene keeps that band: it opens on the bible's hook, and what holds a viewer there is the hook's quality, not a shorter word count (AC14).

**Scene count.** A draft holding more scenes than the plan's `scene_ceiling` (§3.4) is sent back for repair inside the one generate-validate-repair loop, and when the target is above 0.6 of the ceiling the prompt states it (`never more than N`), per the hidden-bound rule of §6.4.1. The same ceiling holds for gate rewrites and for the arc-parallel path, so no accepted draft can overflow a part's bundle or the story's scene ids.

**Image prompt constraints:** visual nouns and adjectives only; subject, action, setting, camera angle, lighting. Characters are referenced by `identity_cue`, never by restating their full `appearance` — identity is carried by the reference image and by text the pipeline injects at generation time (§8.5). Restating 60 words of appearance in every prompt crowds out the action and lighting tokens.

**Variant selection is computed, never asked.** The model is not shown `character_variants` and never chooses a look: which look a scene draws follows from where the scene sits and where each change happened, which the record knows exactly (§6.6), and a guess that picked a look before its chapter is a script the contract refuses. `mnp_story.appearance.variant_maps` fills every scene's map at bundle assembly (`bundle.build_script`), from the record as the bundle's last chapter left it and the looks the bundle carries (§8.3) — so a gate rewrite that adds or drops a change moves every map after it — and the checkpoint's chapters carry none. What the prose *is* shown is the look: the cast block gives each character on the page the cue of their current look, and, for one whose look an earlier chapter changed for good, that look in full with the chapter it began in (`ledger.current_looks`). A look still the blueprint's is carried by its cue alone, as before — sixty words of appearance per character crowd out the shot and invite image prompts that restate it.

### 6.6 Pass 1e — The Continuity Ledger

The ledger is the pipeline's memory. It is structured state, not a prose summary, because structure is what makes contradiction detection mechanical. No per-chapter snapshot is written — a snapshot carries the whole phrase count, half a megabyte after ten chapters — and nothing is **pruned**: the §6.8 escalation and thread gates read the whole series, the tier series as `chapter_tiers`. Each chapter's extracted update, exactly as it was folded in, is kept in `.work/story_state.json` (`chapter_updates`); folding is deterministic, so the record as it stood before any chapter, and after any part, can be rebuilt from them, and a gate rewrite (§6.8) can replace one chapter's contribution without disturbing any other's.

```json
{
  "through_chapter": "ch_03",
  "protagonist_tier": "C",
  "chapter_tiers": { "ch_01": "E", "ch_02": "D", "ch_03": "C" },
  "character_states": {
    "Noh Kiyan": {
      "name": "Noh Kiyan",
      "alive": true, "tier": "C", "location": "Sealing Gate interior",
      "injuries": ["cracked ribs, ch_03"],
      "abilities": ["echo binding (secret, ch_03)", "100x multiplier (secret, ch_01)"],
      "knows": ["the System is not a guild artefact"]
    }
  },
  "appearances": {
    "Noh Kiyan": [
      { "variant_id": "v2", "from_chapter": "ch_03", "scene_id": "0104",
        "appearance_delta": "a jagged scar across the left cheek",
        "appearance": "<the whole look from scene 0104 on>",
        "identity_cue": "Noh Kiyan, scarred black-haired hunter in a worn jacket" }
    ]
  },
  "established_facts": [
    { "fact": "Sealing Gates cannot be exited until the boss dies", "chapter": "ch_03" }
  ],
  "threads": {
    "what_is_the_system": {
      "thread_id": "what_is_the_system", "label": "what the system is",
      "question": "What is the System, and why did it choose him?",
      "status": "open", "last_touched": "ch_03",
      "resolved_in_chapter": "", "resolved_by_scene_id": "" }
  },
  "thread_aliases": { "what_the_system_is": "what_is_the_system" },
  "deaths": { "Baek Toha": "ch_02" },
  "timeline": [ "ch_03: 4 hours inside the gate" ],
  "used_set_pieces": ["gate seals behind party", "secret ability used unseen"],
  "phrase_usage": { "the air grew heavy": 2 }
}
```

The record is keyed by the cast's names, as extraction reports them and `chapters.cast_name` folds them, not by `character_id`; `chapter_tiers` is the protagonist's tier at the end of each chapter, the series the escalation gate reads; a thread's deadline is not repeated here but read from `outline.json`'s registry (`gate_inputs`), and `thread_aliases` maps the other names extraction has used for a thread onto its id. A character's state is the three lists below and nothing else — no relationships. `continuity.json` is this record (`Ledger.model_dump`). A bundle's `continuity.json` keeps `phrase_usage` entries counted two or more times only — the only counts ever read (the ban list of §6.5) — while the checkpoint keeps the full table the live ledger counts from (§13.1's size).

The ledger is produced by an extraction call (on the ledger pass's model — `llm.model`, like every pass) that reads **the generated chapter text**, not the chapter plan. That distinction is what makes thread closure verifiable against prose (§6.8): `status: "closed"` may only be set together with a `resolved_by_scene_id` that exists in that chapter, and the extraction prompt states that a thread the chapter merely mentions is not closed.

**Character state carries forward.** Extraction is shown each living character's recorded state and reports only what the chapter changed: injuries, abilities and knowledge it adds, and under `no_longer` — copied from the record — what it heals, removes or disproves. The merge keeps everything else, so an injury a chapter does not mention is still recorded. A prompt shows up to 40 items of each list as written; past that the oldest are merged by compaction (below) or, where no compaction covers them, held back from the prompt with a warning — never dropped from the record, which keeps up to 240 a list (`MAX_RECORD_ITEMS`), oldest dropped past that and reported as a capacity notice. Extraction is shown the newest 40 as written, so a `no_longer` still quotes a real item, and told how many older ones carry forward. Names are folded to the cast's spelling first, so a short form joins the character's record instead of starting a second one. Per-arc records from parallel generation (§6.9) merge the same way.

Deterministic validation after extraction: a character marked dead cannot receive a state change, a change of look included; `tier` cannot decrease — the protagonist's, and every character's recorded tier where both the recorded and the new tier are rungs of the power ladder: the recorded tier is kept and a correction reported (a tier off the ladder, a rank of another kind, is taken as given); a change of look's `scene_id` must be a scene of the chapter just generated — one that is not is a correction, recorded from the chapter's last scene; `resolved_by_scene_id` must resolve to a real scene in the chapter just generated; a fact that restates the claim of an unresolved major contradiction (§6.7) — sharing a five-word run with it — is dropped and reported. Extraction is shown those claims too, so a claim the audit rejected never enters the record every later chapter is written and audited against.

**Looks are introduced here, from the prose** (§8.3). Extraction is shown each living cast member's current look and reports, under `appearance_changes`, a change to how someone looks that the chapter shows *and that lasts* — a scar, a lost eye, grey hair, a coat worn from then on; never blood that washes off, a torn sleeve, a bruise that fades or a disguise for one scene — with the scene it happens in, a short `appearance_delta`, the whole `appearance` from that scene on (the current look with the change applied, everything else kept) and a short `identity_cue` for the new look. Their lengths are asked for inside the contract's `Variant` bounds (15, 80 and 20 words against 200, 900 and 250 characters; §6.4.1). The variant's id and the chapter it starts in are derived, never asked: the record's `appearances` holds each cast member's later looks in story order — `v2`, `v3`, … — every change, never folded, the blueprint's `v1` not repeated there; which of them a bundle carries is decided at assembly (§8.3). A change for anyone outside the cast is dropped and reported: only a cast member has a portrait to redraw. A change with no cue keeps the previous look's. Being folded from each chapter's update like everything else, the looks are rebuilt with every gate rewrite, which swaps exactly its chapter's changes. The record's render shows each character's six newest changes of look, and counts the older ones, so the audit holds later chapters to them; the budget check measures the same bounded view, since no compaction merges a look.

**A planned crossing is checked where it is written.** When a chapter's plan crosses a rung but the extracted tier did not rise at all, the chapter gets one targeted rewrite — told the rung it must reach and name — counted against `quality.max_total_regenerations`. It happens before the chapter is checkpointed, the rewrite is re-audited and re-extracted, extraction runs into a copy so the discarded draft leaves nothing in the record, and it is skipped under `on_gate_failure` `warn` or `fail`, which buy no repair (§6.8). The prose reading is still what is recorded. Gate-driven rewrites (§6.8) are re-audited and re-extracted the same way, and replace their draft's contribution to the record. A crossing that stays missed must not outlive its chapter: on a chapter whose plan holds its tier, an extracted tier that only repeats a record already below the plan is the record lagging, not the prose — that chapter was told it is at the planned tier throughout — so the plan is recorded.

**The prompt carries the whole record while it fits.** Every chapter and every audit is given the full record — every established fact, every list item as written, the timeline (elapsed story time, chapter by chapter) and every used set-piece — while it is within `ledger.LEDGER_TOKEN_BUDGET` (6,000 tokens, the §6.5 allowance; fixed, not a config key, §3.2) and no character's list shows more than 40 items; the budget check measures all of it whole. Past the budget the timeline and the used set-pieces each take at most a tenth of it (`ledger.BOUNDED_SHARE`): the newest that fit are shown, the prompt says how many are held back, and the chapter warning names them. A measured ten-chapter story held 76 facts, about 4,200 tokens; a second passed the budget by chapter nine (its later chapters saw the newest 64 of 71 facts), and its protagonist's `knows` list passed the 40-item cap in chapter eight, so either limit can bite within ten chapters. Past either, the record is compacted.

**Compaction** (`mnp_story.compaction`). Before a chapter's prompt — a first draft sequentially or in a parallel arc, a gate rewrite, a reconciliation rewrite (§6.9), and the reconciliation audit's own prompt — the record it is written against is checked; if it overflows, one compaction pass runs (an LLM call on the ledger pass's model, through the generate-validate-repair loop, booked under stage `compaction`), at most once per chapter boundary.

- **What it merges.** The oldest `established_facts`, from the first up to however many should bring the rendered record back to 70% of the budget (`COMPACTION_TARGET`), never the newest chapter's; and, for a living character whose list shows more than 40 items, that list's oldest items, keeping the newest 16 as written. It asks for fewer, denser lines — who, what, where and which rule kept, names and numbers kept — at most about three in ten for facts (each up to 40 words) and eight for a list, and each merged line lists, under `replaces`, the numbered lines it stands for. A reply that leaves any line out of every merged line, or merges nothing, is repaired; the chapters a merged fact draws on are derived from those numbers, never asked. Earlier merged facts are carried as they are and only newer facts merged, until the merged lines themselves take 30% of the budget, when they are merged again with the rest.
- **What it never touches.** A character's tier, whether they are alive, where they are; `threads`; `deaths`; `protagonist_tier`; the variant timeline (`appearances`); the phrase counts. Those are precisely the facts whose loss produces visible contradictions, and they are small. The prompt never shows them to the pass.
- **A derived view, never the record.** The stored record stays the sum of the chapters' updates: nothing is removed from `chapter_updates`, `continuity.json` keeps every fact as written, and the record rebuilds exactly as before. A compaction produces digests, cached in the checkpoint (`StoryState.digests`) under the hash of exactly the facts, or the list items, each covers. A render shows a digest in place of what it covers only while the record, as written, does not fit and those facts are unchanged — so a resume, or a gate rewrite whose record before it is unchanged, reuses it; a rewrite that changes a covered fact no longer matches it, and the next prompt that needs one compacts again; and the record before an early chapter that fits is shown whole even though a digest of it exists. A merged line is marked in the prompt (`[merged ch_01-ch_04] …`, a list's `[earlier, merged: …]`), which also says that a merged line stands for several facts — or a list's several earlier items, explained as a fact merge is — and that a detail it leaves out may still be established. Digests reach the checkpoint the moment they are made, so a chapter that fails after a compaction does not lose it. A list's digest also records each item it covers, hashed: once the list holds the record's 240-item bound and every addition drops its oldest item, the digest still stands for what of it the list holds, so the list is compacted again only once growth refills it — matched by its exact prefix alone, it never matched again, and a paid compaction re-merged some 224 items before every chapter. `mnp-story audit` shows the run's digests where they still match, and never makes one.
- **The fallback.** A compaction the ceiling refuses (checked before the call, §10.5), that fails — its attempts booked like any failed call — or that cannot bring the record under the budget leaves the bounded view: the newest lines that fit, the prompt saying how many earlier ones are held back and from which chapters, a list's oldest items held back with `[N earlier not shown]`, a warning logged, and a chapter warning naming what the prompt could not show and why. A list over 40 with nothing compacting it is held back the same way; this replaces the drop from the record it used to be, so a capacity notice now means only the record's own 240-item bound.
- **Reported.** Each pass emits a `progress` event with stage `compaction` (§12.7): `through`, `tokens_before`, `tokens_after`, `budget`, `facts_merged`/`facts_into`, `items_merged`/`items_into`, `compacted` (false, with `reason`, when it was refused or failed), and `chapter_id` or `arc_id` for the prompt it served; `run.finish` carries `compactions` (this invocation's) and `quality_report.json` `compactions` (story-wide). Priced in the estimate as derived, not measured (Appendix C).

### 6.7 Pass 1f — Adversarial Consistency Audit

After each chapter, a separate call with an explicitly adversarial brief: *find contradictions between this chapter and established continuity; report nothing if there are none.*

```json
{
  "contradictions": [
    { "severity": "major", "scene_id": "0104",
      "claim": "Baek Toha shouts a warning",
      "conflicts_with": "baek_toha died in ch_02",
      "suggested_fix": "Replace with Min Seol, present and alive" }
  ],
  "continuity_warnings": [
    "Kiyan's ribs were cracked in scene 0099 but he fights unimpeded in 0112"
  ]
}
```

- **`major`** — a dead character acts, a tier regresses, a hard world rule breaks, a stated fact reverses → regenerate the chapter with the contradiction list appended, up to 2 attempts, counted against `quality.max_total_regenerations`. Still failing after 2, record it in `quality_report.json` and continue with a WARNING: one flagged scene is a better outcome than stalling a run.
- **`minor` / warnings** — logged and reported, no regeneration: each minor finding on the prose that ships is a chapter warning (`ch_NN: minor contradiction …`) and an entry of `quality_report.json` `minor_contradictions` (§6.8).
- Under `quality.on_gate_failure` `warn` or `fail` a major is not rewritten either (§6.8): it is reported in `unresolved_contradictions`, with the warning `… reported, not rewritten under --gate-failure warn` (or `fail`).

**World rules outrank the record.** The record is extracted from earlier prose by another model and can be wrong. Where a record entry conflicts with a world rule, the rule stands: a chapter that agrees with the rule is not a contradiction, the suggested fix must never ask it to repeat the record's error, and the record/rule conflict is reported as a warning instead. A chapter accepted with unresolved majors hands them to 1e (§6.6), so the rejected claim is never recorded as a fact.

The audit runs against the ledger, not the full prior text, so its cost stays flat as the story grows.

**It checks the world rules as well as the record**, and that is why it runs on chapter one too. A chapter can break a hard world rule without contradicting anything written before it, and chapter one is the chapter that establishes the world every later chapter is composed against — a rule broken there propagates silently through the whole story. The call is skipped only when there is nothing at all to check against: no record *and* no stated rules.

### 6.8 Pass 1g — Deterministic Quality Gates

Run over the assembled script, entirely offline. No LLM, no cost, fully unit-testable. This is what makes G3–G5 real rather than aspirational.

Gates are evaluated in the fixed order below. **All gates re-run from scratch after any regeneration**, so a chapter rewritten to fix pacing cannot smuggle in a repetition failure.

| # | Gate | Check | Threshold | On failure |
| --- | --- | --- | --- | --- |
| 1 | **Escalation** | Tier series from the continuity record's per-chapter tiers (`chapter_tiers`, rebuilt from `StoryState.chapter_updates`), cross-checked against each chapter's `tier_at_chapter` | Non-decreasing; strictly increases ≥once per arc, measured from the tier recorded for the chapter before the arc's first, or from the first in-scope arc's `tier_start` when none precedes it (so a one-chapter arc is checked too, the opening one included); final matches the `tier_end` of the last arc in scope — the outline's last `tier_end` for the final part or a single-part story, the part's own last arc for an earlier part, as thread closure is scoped; plan and prose agree — where a chapter's plan climbs a rung (`tier_at_chapter` above the tier planned before it), the recorded tier rises in that chapter or already stands at the target, so prose that crosses a chapter early, or climbs part of the way, agrees, and prose that stays flat through a planned crossing does not (`the plan crosses from X to Y here, but the prose never rises`; §6.6's crossing repair has had its one rewrite by then) | **Fail the run** — structural |
| 2 | **Thread closure** | Every `thread_registry` entry has `status: closed`, a `resolved_in_chapter` at or before its `must_close_by_arc`, and a `resolved_by_scene_id` that exists. Without a registry — a bundle validated without its `outline.json` — what was promised, and by when, is unknown, so the gate is **not run**: listed under `not_checked`, degrading a clean verdict to `pass_with_warnings`, never failed | 100% | **Fail the run** — structural |
| 3 | **Name collision** | The script's title, every chapter title and cliffhanger, every scene's narration and image prompt, and the cast, against the protected-names list with the allowlist honoured (§6.2.1). With no list the gate is **not run** — omitted from the results and listed under `GateReport.not_run` — never passed, and a clean verdict degrades to `pass_with_warnings`; `generate` reports it (`not checked` on the console, `run.finish.not_checked`) | 0 hits | Regenerate offending chapters with names banned. A title or cliffhanger hit names no chapter a rewrite could fix — those are copied from the plan, and repaired in §6.4 — so here it is reported only |
| 4 | **Banned phrases** | Match against `banned_phrases.txt`, on whole words only, within each part's narration (each bundle) | 0 | Regenerate with the phrases banned |
| 5 | **Repetition** | 5-gram occurrence counts across all of one part's narration (each bundle; the whole script of a single-part story) — a phrase is counted within the part, never across parts | No 5-gram >3×; ratio <1.5%, judged only from 5,000 5-grams (`min_ngrams_for_ratio`; below that the ratio is not judged, below) | Regenerate worst-offending chapters with the phrases banned — for each over-count 5-gram, only as many chapters as it takes to bring it under the limit, most occurrences first |
| 6 | **Duration** | Planned narration seconds from word count vs `plan.target_duration_s − plan.assembly_overhead_s` (§3.4) — not `estimated_narration_s`, which the bundle writer and `validate` re-derive from the prose, so comparing against it compared the script with itself | Within `duration_tolerance` | Regenerate chapters off their planned length (`words_per_chapter`) toward it. A gap from the part's chapter count alone — arc-boundary splits and the §6.3 chapter tolerance move it by design — is reported, not rewritten, since a rewrite cannot change it |
| 7 | **Sentence openers** | Distribution of sentence-initial words within each part's narration (each bundle), judged only from 200 sentences (below that not judged, below) | No opener >6% | Warn; regenerate above 10% — the dominant opener is addressed to the chapters using it most, only as many as it takes to bring its share to 10% (each counted as brought to the 6% share), at most three a round (`gates.MAX_OPENER_REWRITES`), each rewrite told which word to open fewer sentences with |
| 8 | **Pacing variance** | Coefficient of variation of scene word counts | ≥70% of the CV a uniform spread over `words_per_scene` would give (0.135 at the `[25, 50]` default) | Warn |
| 9 | **Cliffhangers** | Every chapter but the story's last has a non-empty cliffhanger — a non-final part's last chapter included (`GateInputs.story_continues`, set by the run from the arcs in scope and by `validate` from `bundle.json.part`); the `last_exempt` stat says whether the bundle's last chapter was exempt | 100% | Warn |
| 10 | **Cast discipline** | Tier counts vs the cast caps (`max_principal`, and 15 recurring / 40 minor) | Within caps | **Demote, then promote** (in `generate`, before the gate rounds and the bundle; `StoryRunner._discipline_cast`). Demote: each tier over its cap is ranked by scene appearances across the story written so far (`characters_in_scene`), the most-seen keep their place up to the cap, the rest move down one tier — principal to recurring, recurring to minor, a cascade taking one further — ties going to the blueprint's order. Promote, whether the gate failed or not, on the tiers that leaves (`gates.plan_promotions`): a character seen in at least `gates.PROMOTION_SHARE` of the scenes counted — 25% for principal, 5% for recurring — moves up into that tier while it has room under its cap, the most-seen first, ties to the blueprint's order; a tier at its cap takes one in only in place of its least-seen member, and only when the candidate is seen more than `DISPLACE_FACTOR` (2) times as often, that member moving down one tier — so no cap is ever exceeded, and a tier already over one is never made fuller. A character may climb two tiers, reported once. The protagonist is never moved, up or down. Then the gates run again. Under every policy (it rewrites no prose and costs nothing). Each move is a warning and a `quality_report.json` entry (`cast_demotions`, `cast_promotions`), recorded in the checkpoint with the new tier on the blueprint, so later parts and resumes carry it, and a part an earlier invocation delivered keeps the tiers it was drawn with. The tier is a contract field production reads (§8.2), so the warning says what production draws instead. A minor tier over its cap has nowhere to go and stays a warning. `validate` reports the gate and never moves a tier: it notes, on the bundle's own scene counts, whom gate 10 would promote (`cast_promotable`, §11.2) |

**Convergence is bounded.** Gate-driven regeneration terminates on the first of:

- `quality.max_gate_rounds` complete gate passes (default 3), or
- `quality.max_total_regenerations` chapter regenerations across the whole run, shared with §6.7's contradiction regenerations, §6.6's crossing repairs and §6.9's reconciliation rewrites. The default is 0.55 per chapter of the whole story, rounded up, never fewer than 6: the rate the measured per-chapter cost figures (Appendix C, and `mnp-story estimate`) already carry — six and five regenerations over the two measured ten-chapter runs — so the repairs a quote prices in are repairs the run may make. A flat 6 is spent by chapter eleven at that rate. In a multi-part story each part's gate rounds may bring the spend only to that part's cumulative share of the budget, so an early part's polish cannot take a later part's crossing repairs — while a later part is still unwritten. Arc-parallel writing (§6.9) writes every part before gating any, so there the share does not apply.

**A gate rewrite is a chapter.** It is written through the same per-chapter path as a first draft (§6.5–6.7): from the record as it stood before that chapter — never the record at the end of the part — with the previous chapter's closing scenes, across a part boundary too, the threads its arc still owes, and the facts, deaths and closures the replaced draft established, since the chapters after it were written against that draft. It is audited and extracted, and the record is rebuilt from the per-chapter updates with its contribution in place of the draft's, so `continuity.json`, the closure citations and the tier series describe the prose that ships. It is discarded, and the draft kept, if it leaves more unresolved contradictions than the draft, makes a structural gate worse, makes any later chapter's update raise a correction it did not raise before, or takes back a death or a closure the draft put on the story's record — the later chapters need not restate a death, and an answer due in a later part is on no gate of this one — or a change of look the draft introduced, when a later chapter was written with it (every later chapter sequentially; the later chapters of its own arc in parallel) — nor, then, one that adds or drops a look ahead of a later chapter's: looks take their ids from their place, so every later look of that character would move to another id (a later part nothing rewrites then disagrees with the checkpoint), and the later look, extracted without the new change, would drop it from there on. The last chapter written may drop or add one: nothing was composed against it yet. A regeneration (§11.2) is also discarded when its record would change the looks another part with a bundle is drawn with, since it leaves every other part byte for byte. A rewrite is told to keep the draft's changes of look as it is told to keep its deaths. It keeps its chapter's scene ids (§5.3): a shorter rewrite leaves gaps, a longer one takes the free numbers before the next chapter's first id and then letter suffixes. Sequentially, each part's gate rounds run as soon as its prose exists and before the next part is written. Every rewrite is checkpointed with the budget as it lands; the rounds stop without raising at the `--max-cost` ceiling (§10.5); and a rewrite that fails is a warning, never a lost bundle. A part whose rounds the ceiling or a provider failure stopped is not recorded as gated, so the resume runs them again. `mnp-story regen-chapter` (§11.2) is a gate rewrite the operator asks for, written, judged and spliced exactly so, with the operator's notes first in its prompt.

On exhaustion, **structural gates 1 and 2 still fail the run** — they are correctness, not polish, and a story whose protagonist de-levels or whose central mystery is never answered is not shippable. Every other gate degrades to a warning, the failures are recorded in `quality_report.json` — with `regeneration_budget` giving the budget used, its size, and every repair it or the ceiling refused — and `bundle.json.gates.quality` becomes `pass_with_warnings`. The report also carries, story-wide in every part as `warnings` is, `unresolved_contradictions` — each major contradiction a chapter was accepted with, as `chapter_id`, `scene_id`, `claim`, `conflicts_with` and `suggested_fix`, since the audit files under `.work/` may not travel with a bundle — `minor_contradictions`, each minor finding on a chapter's shipped prose in the same shape with its `severity` (reported, never regenerated, §6.7) — and `audited_chapters`, the chapters whose shipped prose the consistency audit read, so that an empty list under `--no-audit` is not read as a clean audit, `cast_demotions`, gate 10's demotions (`character_id`, `name`, `from_tier`, `to_tier`, `scenes`, `cap`, and `displaced_by` — the promoted character's id — on a member a promotion took the place of), and `cast_promotions`, its promotions (`character_id`, `name`, `from_tier`, `to_tier`, `scenes` of `of_scenes` counted, `share` — the share at which `to_tier` is earned — `cap`, and `displaced`, whoever it took the place of). Those story-wide sections are what was known when the part's report was written: a part kept from an earlier `--through-part` invocation is never rewritten (§10.4), so its report keeps the warnings and audited chapters of the call that wrote it, and only a single invocation gives every part the whole story's. The report also records `gates_not_run` (why a clean report is not a bare pass) and `gate_settings` (§4.5). A rule a gate skipped because its sample is too small — gate 5's ratio under 5,000 5-grams, gate 7 under 200 sentences — is listed in that gate's `not_judged` (in `quality_report.json`, `validation_report.json`, every `--json` gate entry and `run.finish.not_judged`, and as a `not judged` line on every console). It never degrades the verdict and is not `not_checked`: a sample floor is the rule working as designed, not missing evidence — or every short part would be `pass_with_warnings`. Its `verdict` is judged under the run's `on_gate_failure` policy, as `bundle.json`'s is; `validate` leaves the file as the run wrote it — its `gate_settings` are the defaults every later `validate` judges under — but for `--renumber`, which re-points the scene ids its findings cite (`minor_contradictions`' included) and nothing else. `mnp-produce` surfaces that state in its pre-run confirmation so the operator knowingly chooses to spend money on a flawed script.

`quality.on_gate_failure` (`--gate-failure`) selects `regenerate` (default), `warn` (report only), or `fail` (any gate failure fails, including the soft ones). **`warn` and `fail` buy no repair at all** (`runner.NO_REPAIR_POLICIES`, asked through `StoryRunner.repairs` everywhere a repair is bought): no gate-round rewrite, no crossing repair (§6.6), no audit-contradiction rewrite (§6.7), no reconciliation rewrite (§6.9) — and in `regen-chapter` (§11.2) none inside the chapter. Their pre-flights offer none (`repairs.max_regenerations` 0, beside `repairs.gate_failure`), and say that the price, which carries the rewrites a measured run spent whatever the policy, overstates them. `fail` used to buy every repair `regenerate` does and only then stamp the verdict. Under `fail`, **the run stops after the first part that fails its gates**: that part's bundle is written, for inspection, and stamped `fail`; no later part's prose is written; `generate` exits 11; and `StoryResult.gate_stop` / `run.finish.gate_stop` say where (`{part, withheld, reason}`: the part, the parts in scope it left unwritten, and a sentence — null when it withheld nothing, a failing last part in scope included), with a `stopped` line on the console. The failing part is not recorded in `parts_gated`, so `generate --resume --gate-failure regenerate` gates and repairs it under that policy before writing the parts after it; fixed by hand and validated instead, its own `bundle.json` verdict is what a resume under `fail` judges it by. Structural gates fail under every policy.

The repetition gate matters more than its row position suggests. Across 36,000 words a model will reach for the same atmospheric phrase dozens of times, and that is the single most reliable signal to a viewer that they are watching machine output.

**The pacing threshold is derived, not chosen.** A uniform distribution over `[lo, hi]` has a coefficient of variation fixed by the band alone — 0.116 for a 30–45 word scene, whatever the prompt asks for. An independently chosen threshold above that number cannot be met by any distribution over the band except a two-point split at its extremes, which is a metronome with two beats instead of one. Gate 8 therefore asks for a fraction of the band's own uniform CV, which reads as "use most of the range you were given" and stays satisfiable however the band is configured. `words_per_scene` and `min_scene_length_cv` are a single setting in two halves; changing one alone re-creates the contradiction.

### 6.9 Concurrency and review gates

Chapter generation is sequential by construction, which makes Stage 1 a long pole in *latency*, and the per-chapter passes — prose, ledger, audit — are ~95% of its *cost*. Measured on the defaults (Opus 5.5 at effort `high` via `claude_cli`, two 10-chapter 2-part stories: $19.53 over 49 calls in 1 h 52 min, and $22.25 over 49 calls in about the same time), a chapter averages about 11 minutes including its ledger, audit and rewrites; `mnp-story estimate` quotes a 3 h story (15 chapters) at about **$31 and 2 h 48 min**, a 4 h one at about $42 and 3 h 45 min, and 3 h × 3 parts at about $94 and 8 h 24 min. Those figures come from `mnp_story.estimate`'s measured tables, the average of the two runs' per-pass costs, which quote runs that went wrong in the ordinary ways; an earlier table measured on two untroubled chapters ran 2–3× low. The two runs sat about ±7% either side of their average, so a run can land above the quoted high end, which covers the arc range and not that variance. Two lines are not measured, and every rendering says so (`basis` on each `--json` line): ledger compaction (§6.6), priced from token arithmetic — three calls in a 15-chapter story, eighteen in 45, from the live run that crossed the budget after chapter nine and whose protagonist's `knows` passed the forty a prompt shows in chapter eight: the facts due about every third chapter after, a list about every fourth, one call when both fall due at once — and, with `--chapter-workers` above 1, the reconciliation audit below, priced at the measured audit call.

`--chapter-workers` above 1 enables **arc-parallel generation**: chapters in different arcs generate concurrently, each arc from the blueprint, the outline and its own arc's record only, since the arcs before it are not written yet. This roughly halves Stage 1 wall clock at the cost of weaker cross-arc continuity. **Default is 1**; raise it for drafts, leave it at 1 for a final run. Under `--gate-failure fail` the parallel path writes, reconciles and gates **one part at a time** — that part's arcs in parallel, the next part only if it passed — so it stops after the first failing part exactly as the sequential path does, rather than buying every part's prose before gating any.

**The reconciliation audit** (`mnp_story.reconcile`, `StoryRunner._reconcile_arcs`) repairs what it can of that afterwards. Once every arc is written and the per-arc records are merged (`_merge_ledgers`), and before any part is gated, each arc after the first has its contribution to the record — per chapter, the facts it established, its deaths, the questions it answered and the scenes that answer them, what it changed about each character, the looks it changed, and who is on its pages (computed from the scenes' cast) — audited against the merged record of every arc before it, in story order, so an arc is checked against its predecessors as any reconciliation rewrite left them. One adversarial call per arc, on the audit pass's model, through the generate-validate-repair loop, booked under stage `reconcile`, with the ceiling checked before each (§10.5); the earlier arcs' record is compacted for that prompt when it overflows (§6.6). It reads the record, not the prose: an arc's prose is tens of thousands of tokens, and a contradiction in what was established is what later chapters and the gates inherit. Findings come in the per-chapter audit's shape — `major` or `minor`, with the chapter, echoed from the prompt's headings, and the scene where a line cites one; a finding naming no chapter is placed by its scene, since a scene id is unique in the story.

- **A major finding** gets its chapter rewritten through the per-chapter path (§6.5–6.7), with the contradiction as a standing fix and the draft's own record to keep — less anything a finding disputes, so it is never told to keep the contradiction — from the record as it stood before that chapter in story order: the earlier arcs, then its own arc up to it. It keeps its scene ids, is audited and extracted, counts against `quality.max_total_regenerations`, and is spliced in as a gate rewrite is — discarded, and the draft kept, if it leaves more contradictions than the draft had (its own audit's, plus the findings), makes a structural gate worse, makes a later chapter of its arc no longer fit, or takes back a death, a closure or a look (§6.8). `warn` and `fail` never rewrite (§6.8); the ceiling and an exhausted budget leave it unresolved.
- **What stays unresolved**, the minor findings and the warnings go in the chapter warnings (`<chapter>: reconciliation with the earlier arcs: …`), and a re-check of an arc replaces them rather than repeating them.
- **What was checked is recorded.** `StoryState.reconciled` keeps, per arc, the hash of every chapter update from the story's first arc through it as they stood when checked, what it was checked against, the chapters rewritten and the findings left unresolved: a resume skips an arc whose record and predecessors are unchanged and checks one again whose are not — and prices that check (`work_left` counts a stale key as owed; the pre-flight lists the arcs as `stale_reconciliation`). Arcs in a part an earlier invocation delivered are left as they are. `quality_report.json` and `run.finish` carry `reconciliation` — `arcs` checked, `not_reconciled` with why (the ceiling, a failure, `--no-audit`, a run before this existed, or a later rewrite — a gate round, a regeneration — of its chapters or an earlier arc's that changed the record it was checked on), `rewritten`, `unresolved` — and null for a story written one chapter at a time, so a report never implies a check that did not run, or ran on a record that no longer ships: an arc counts as checked only while its stored key still matches the record.
- **The ceiling stops it without raising** — every chapter is already bought — and a part holding an arc it did not reach is not recorded as gated, so the resume after a raise reconciles and gates it. A provider failure stops it the same way. `--no-audit` skips it and says so.

It is a repair after the fact, not the continuity a sequential run has: a later arc's prose was still written without the earlier arcs' record, and what the audit does not flag stays. Looks (§8.3) are record state too: an arc is written with the looks its own record holds, so a scar an earlier arc gave someone is not in a later arc's prompt. The merge lays each character's looks end to end in arc order, which is story order, and derives their ids again (each arc numbered its own first change `v2`), folding nothing — every change is kept, as in a sequential record, and only past `v99` (`MAX_RECORDED_LOOKS`) are the newest left out (`ledger.merge_looks`); the bundle's variants and scene maps are computed from that merged record, which looks it carries chosen as §8.3 chooses them. Each look is copied whole, never rebased: a later arc's extraction was shown the blueprint's look, so its recorded look is the blueprint plus its own change, and from that change on it replaces the earlier arcs' latest — a scar arc 1 gave the lead is gone from the look arc 2 records when it takes his eye. So the reconciliation audit is shown, for each character whose look the arc under review changes, both whole looks — the earlier arcs' latest and the arc's own — and a lasting change missing from the later one is a major finding; its rewrite extracts the look again against the merged record as it stood before the chapter, which holds the scar. Where no reconciliation ran (`--no-audit`, the ceiling, a failure), the merged look stands as the later arc recorded it.

Two review points, both cheap relative to what follows:

- `mnp-story outline` — bible, originality audit and arc outline only, three calls, roughly **$0.58 and 2 minutes**. Reading `story_bible.json` catches a premise the model misread before anything else is spent.
- `mnp-story generate` — the complete bundle through the quality gates, roughly **$31** for a 3 h story. Reading `transcript.txt` catches a weak story before committing $50 of TTS and images.

Both leave a bundle that `mnp-story generate --resume` continues. `outline` writes a checkpoint (`.work/story_state.json`) after the blueprint, after the arc outline, and on any stop, holding the blueprint, the originality report, the outline, the spend, the models of those two passes and an agreement that covers only them; `generate --resume -o <that folder>`, with the same premise and plan, continues from the reviewed blueprint and arc outline without buying either again, and — because the outline's agreement covers only what it bought — prices the prose and asks before spending it (§10.4). `outline` refuses a folder whose checkpoint already holds written chapters, since replacing it would strand paid prose.

---

## 7. Stage 2 — Text-to-Speech

### 7.1 Request specification

`POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}` with `xi-api-key`, `Accept: audio/mpeg`, `output_format=mp3_44100_128`.

```json
{
  "text": "<scene narration>",
  "model_id": "eleven_multilingual_v2",
  "voice_settings": { "stability": 0.5, "similarity_boost": 0.75,
                      "style": 0.0, "use_speaker_boost": true },
  "previous_text": "<narration of the previous scene>",
  "next_text": "<narration of the next scene>"
}
```

`previous_text` / `next_text` give the model prosodic context so 900 clips do not sound like 900 separate reads. **They cross chapter boundaries** — narration is continuous even though the files are not, so chapter 4's first clip receives chapter 3's last narration.

**Billing caveat.** Context fields are believed not to count toward billed characters, but the cost model in Appendix C leans on that. The implementation must **measure** it: on the first run, compare `chars_billed` derived from the provider's quota endpoint before and after a known request, and log the result. If context is billed, it raises TTS spend by roughly 2× and `tts.send_context: false` is the escape hatch. Do not ship the cost estimate as fact until this is verified once.

### 7.2 Processing rules

- **Output:** `02_audio/ch_NN/scene_NNNN.mp3`.
- **Chunking:** narration over 2,400 characters splits on sentence boundaries and concatenates. Scenes at spec length never hit this.
- **Preprocessing:** normalise smart quotes and dashes, strip emoji, collapse whitespace. Log the diff at DEBUG.
- **Duration:** `ffprobe` authoritative; `mutagen` as a fast path, falling back on a >100 ms discrepancy.
- **Validation:** reject zero bytes, under 0.4 s, or an implied speaking rate outside 90–260 wpm. Retryable.
- **Idempotency:** skipped when the file exists, validates, and the recorded scene hash matches.
- **Concurrency:** `tts_workers` (default 4). A 429 backs off the whole pool, not just the failing request.

### 7.3 Quota management at scale

A four-hour video is roughly **216,000 characters** — enough to exhaust a monthly plan in a single run.

- `validate` and the pre-run estimate query the subscription endpoint and **compare remaining quota against the projected character count**, aborting before the first call if it will not fit.
- Quota is re-checked at every chapter boundary. Exhaustion raises `ProviderQuotaExceeded` and stops cleanly **at a chapter boundary**, fully resumable, rather than failing 400 scenes deep.
- If `remaining_quota_chars()` returns `None` (provider cannot report), log a WARNING and proceed; the check is best-effort, not a hard dependency.

---

## 8. Stage 3 — Characters & Images

### 8.1 Why this is harder at four hours

A ten-minute video has one cast in one state. A four-hour story has a cast that grows arc by arc and characters whose appearance legitimately changes — a protagonist who awakens, changes outfit, or takes a permanent scar *should* look different in chapter 15 than chapter 1. A naive one-reference-per-character system either fights that change or loses identity entirely.

Two mechanisms handle it: **cast tiers** (spend reference budget where it shows) and **appearance variants** (identity persists while appearance evolves).

### 8.2 Cast tiers — owned by the story side

| Tier | Cap | Reference views | Conditioned | Rationale |
| --- | --- | --- | --- | --- |
| `principal` | 5 | bust + body | Yes | On screen for hundreds of scenes; identity failures are glaring |
| `recurring` | 15 | bust | Yes | Dozens of scenes; one reference suffices |
| `minor` | 40 | none | No | A handful of scenes; described inline in the prompt |

**Tier assignment happens entirely in `mnp-story`** and arrives in the contract as `characters[].tier`. The bible proposes tiers (the protagonist and antagonists principal, everyone else recurring); after chapter generation, gate 10 counts them against the caps and, where a tier is over its cap, demotes its least-seen members by actual scene counts until it fits, and then promotes by share of the scenes within the caps (§6.8) — the protagonist never moves either way. Caps are `--max-principal` (`story.max_principal`, default 5) and 15 recurring / 40 minor.

**Promotion is by share of scenes, within the caps.** A character on screen in at least 25% of the scenes counted so far earns principal, at least 5% recurring (`gates.PROMOTION_SHARE`); the count is story-wide, every written chapter of every part. The reasoning: the bible's tiers are a guess made before a word of prose — everyone but the protagonist and antagonists starts recurring — and the tier decides what production spends on a character, so a companion the story keeps in half its scenes, or a minor character used 200 times, would otherwise be drawn from one bust, or none, with no consistency QA. A share rather than a count, so the rule means the same in a one-hour part and a nine-hour story. Promotion never exceeds a cap: into a full tier a candidate goes only in place of its least-seen member, and only when seen more than `DISPLACE_FACTOR` (2) times as often, because two characters of nearly equal screen time would otherwise swap tiers back and forth from one part to the next as the counts drift — every swap changing what production draws, while a delivered part keeps the tiers it was drawn with. The displaced member moves down one tier and is reported as a demotion with `displaced_by`. `validate` only notes what it would promote, on the bundle's own counts (`cast_promotable`), and never moves a tier.

`mnp-produce` **reads** `tier` and does not reassign it. Its only permitted deviation is downgrading a tier when a provider limit makes the configured view set impossible, which is logged. Tier is a story fact — how important a character is — not a production setting, and splitting ownership across the boundary would let the two halves disagree about who matters.

### 8.3 Appearance variants

A variant is a new visual state of the same character — a *look* — effective from a given chapter.

```json
{ "character_id": "noh_kiyan",
  "appearance": "<full base appearance>",
  "variants": [
    { "variant_id": "v1", "from_chapter": "ch_01",
      "appearance": "<full base appearance>" },
    { "variant_id": "v2", "from_chapter": "ch_07",
      "appearance_delta": "ash-marked violet eyes, long grey sovereign's coat, scar gone",
      "appearance": "<base with the delta applied>",
      "identity_cue": "Noh Kiyan, violet-eyed hunter in a long grey coat" }
  ] }
```

What `mnp-story` builds:

- **`v1` is the blueprint's look**, for every character: the bible's `appearance`, from the story's first chapter (`ch_01`), with no cue of its own (the character's stands). It is the character's own `appearance` written a second time, so that production reads every look from `variants`; a hand edit should change both, `validate` notes a `v1` that no longer matches, and `v1`'s hash covers both copies (§4.5).
- **Later looks are introduced by the ledger, from the prose** (§6.6): a chapter that shows a permanent, visible change — a scar, a lost eye, grey hair, a uniform worn from then on — yields one, with the scene it happens in, a short `appearance_delta`, the whole resulting `appearance` and a cue. The bible declares none. The record keeps every one, in story order, and nothing is folded: each takes the id of its place in the story — the character's first change `v2`, the next `v3`, and so on, story-wide and never reassigned — and its `from_chapter`, both **derived**, never asked for. (Ids run to `v99`; a change past that is reported and not recorded, so later scenes stay in an earlier look, never a later one.)
- **A bundle carries at most four looks per character** (the contract's bound, `Character.variants`), chosen at assembly and never by a model (`mnp_story.appearance.select_looks`). If the blueprint's look and every look begun by the bundle's last chapter fit, it carries them all — a bundle whose cast changes little is exactly what it always was. Otherwise, if the looks in force during the bundle fit — the one in force at its first scene and those begun inside it — it carries those. A character in no scene of the bundle carries only the latest look begun by its end. Otherwise it carries the look in force at its first scene and up to three more, chosen to draw the character least behind the story — fewer when fewer draw it no further behind, so a character seen in only a few scenes may carry two — counted over the scenes of this bundle the character is in, where a scene's lag is how many changes the drawn look is behind the look the story has reached: first the sum of the squared lags, so no stretch is left far behind to save short lags elsewhere; then the sum of the lags; then the number of scenes behind; then the fewest looks; then the later ones. A scene is therefore drawn *behind* the story when its look was not carried — never ahead of it. A look is never drawn before the change that makes it: the old rule, which folded a fifth change into the fourth look from where the fourth began, drew every scene from there on in a transformation that had not happened yet. A carried look that skips others carries, as its `appearance_delta`, every change since the carried look before it (cut to the contract's bound); its hash covers only its appearance and cue, so the same look draws on the same reference sheets in every part. The choice depends only on the bundle's own chapters and the record up to its end, so it is deterministic, and a delivered part is never changed by the parts written after it; everything that compares a bundle on disk with what the checkpoint would write builds each part the same way, from its own chapters and record. A checkpoint an earlier build folded is refolded from the chapters' updates when it is resumed — no model call — and the fold's warnings leave it. `quality_report.json` `looks` (and `generate`'s `run.finish.looks_carried`) says, for each character whose looks were chosen, which looks are carried and dropped and how many scenes are drawn behind, and by how much at most.
- **Every scene's `character_variants` is computed at bundle assembly**, never asked of a model (`mnp_story.appearance.variant_maps`): for each character in `characters_in_scene`, the latest look *the bundle carries* that has begun by that scene — one begun in an earlier chapter, or earlier in this one, so a scar taken in scene twelve is not drawn in scene three. No scene can select a look before its `from_chapter`, which the contract refuses at parse time. Every character in a scene has an entry, `v1` included when it is carried. A bundle written before looks existed carries none; writing one of its parts again (`regen-chapter`, §11.2) gives every scene with a cast member its entry, which changes that scene's image hash though nothing drawn changes — a one-time migration the regeneration's pre-flight counts.
- **A part's bundle carries its own choice of looks** under the rule above, from the looks begun up to its last chapter — the looks run through the parts as the ledger and the cast do — so a later part's `v1`, and any look an earlier part introduced, has a `from_chapter` the bundle does not hold. The contract permits that; it asks only that no scene uses a look before its chapter, and that a character's ids are unique. A later part may skip ids, and may omit `v1` once no scene of it draws the blueprint's look. An id means the same look in every part that carries it. An earlier part carries no look a later part introduced.
- The prose is shown the look: each character on a chapter's page with the cue of their current look, and one whose look has changed with that look in full (§6.5), so narration and image prompts follow what production will draw.
- `validate` re-derives nothing about looks — they come from the record, not the prose — and a hand edit that points a scene at another look is legal while the contract accepts it (a flashback drawn in the old look). It reports, as `variant_notes` and never in the verdict, a scene that shows a character with several looks and names none, a scene drawn in a look an earlier chapter already replaced, and a `v1` whose appearance differs from its character's. `--renumber` re-points the scene each change happened at in `continuity.json`.

What `mnp-produce` does with them:

- **All variants of a character share that character's seed** (§8.7). This preserves facial identity across an outfit or state change; only the delta text and the conditioning image differ.
- Each variant gets its own reference sheet set and its own embedding.
- A scene's `character_variants` map selects which sheet conditions that scene; it is scene-precise, where `Character.variant_for(chapter_id)` gives only the look a chapter ends in, so production reads the map and falls back to `variant_for` only for a scene that names none. A scene that selects a variant begun in a later chapter never reaches production: the contract refuses it at parse time (`Script`, Appendix A), so `mnp-produce`'s loader refuses that bundle (§11.3) rather than correcting it.
- Consistency QA (§8.6) scores against **the active variant's** embedding, never v1's. Scoring a chapter-15 protagonist against their chapter-1 portrait would fail every frame for the wrong reason.

### 8.4 Step 3a — Reference sheets

Per character per variant, one image per configured view, square at 1024², plain background, even lighting.

```python
sheet_prompt = ", ".join(
    filter(
        None,
        [
            weighted(f"{view}, {SHEET_FRAME}", 1.1),  # framing first
            # view: "upper body portrait, head and shoulders, facing camera, neutral expression"
            # SHEET_FRAME: "solo, single character, plain light grey background, simple background"
            f"{character.name}, {variant.appearance}",
            config.characters.sheet.style,  # a character-design style, not the scenes'
        ],
    )
)
```

A sheet carries neither the story's `visual_identity` nor `image.style_suffix`: drawn with them (the first version of this spec), a live SD1.5 sheet came out as a full scene of the story's setting — rope bridges, masts — and every scene conditioned on it inherited that background. Nor does it say "character reference sheet", which SD1.5 draws as a multi-view turnaround. `weighted` is `(text:w)` emphasis for a provider that reads it (`prompt_weights`: ComfyUI), the plain text otherwise.

The sheet negative prompt extends the global one with `dynamic pose, action scene, motion blur, background detail, scenery, landscape, outdoors, building, trees, water, ropes, multiple characters, crowd, cropped head, multiple views, turnaround, monochrome, greyscale`.

Validation is stricter than for scene images, because one bad sheet degrades every scene that character appears in — potentially 400 of them:

- All §8.7 checks (decode, dimensions, flat-colour rejection).
- **Single-subject check:** with `[qa]` present, a face count other than 1 on a bust view fails; otherwise a centre-mass variance heuristic.
- On rejection, the entire view set for that variant regenerates with a new derived seed, keeping views mutually consistent.

A 5-principal / 9-recurring cast with two variants on the protagonist is `5×2 + 1×2 + 9×1 = 21` sheets — under 2% of total image spend.

### 8.5 Step 3b — Scene images

```python
identity_block = "; ".join(
    look(c, scene).identity_cue  # the look's cue, else the character's
    if c in referenced  # its bust sheet conditions this scene: the sheet carries the look
    else f"{c.name}: {look(c, scene).appearance}"  # drawn from text alone: the whole look
    for c in scene_characters  # look: scene.character_variants, else c.variant_for (§8.3)
)
full_prompt = ", ".join(
    filter(
        None,
        [
            weighted(scene.image_prompt, 1.2),  # what the scene shows, first and strongest
            identity_block,
            weighted(script.style.visual_identity, 0.6),  # from the CONTRACT (§4.5)
            config.image.style_suffix,
        ],
    )
)
```

On SD1.5, the first version of this prompt — every character's whole appearance, the setting at full weight — buried the scene's action under some 100 words of description, and the setting's nouns drew the same masts and ropes into every frame of a live test; the cue for a referenced character and the weighting fixed both. How a prompt is built is versioned (`config.IMAGE_PROMPT_RULES`, in the `image` hash), so changing these rules redraws what they drew.

**Images made by the operator (`manual`).** A tool with no API — Google Flow, reached only through a subscription's web page — joins as requests and an inbox: an image not yet in `03_images/inbox/` under its name (`sheet__<character>__<look>_<view>`, `<chapter>__scene_<id>`) is not a failure but a request (`ImagePending`), collected across the whole stage — portraits first, each scene naming the portraits to attach, made or still to be made — and written to `REQUESTS.md` and `requests.json`; the run then stops before motion and assembly, spending nothing (`run.finish.waiting_for_images`, `requests`). The next run imports what has arrived (checked as any drawn image, re-encoded as JPEG), asks again for the rest, and clears the list once every image is in.

Reference conditioning by `characters.reference_mode`:

| Mode | Mechanism |
| --- | --- |
| `ip_adapter` | Bust view of each present character's active variant at `conditioning.weight`; two characters drop to `weight_multi_character`. **Default.** |
| `seed_lock` | No image conditioning; scene seed derived from the character seed. Weaker but provider-agnostic. |
| `prompt_only` | Textual `identity_block` alone. Debugging and A/B measurement. |

Selection rules: only characters in `characters_in_scene` contribute references — an absent character's reference bleeds their features into whoever is on screen. Ordered by prominence, truncated to `max_refs_per_scene` (default 2) with the reduction logged. Scenes with an empty cast use no references at all, so landscapes and monster shots are not constrained by a character latent.

**Weight guidance:** 0.55 is a deliberate midpoint. Below ~0.35 identity does not hold; above ~0.75 the reference's neutral pose and flat lighting leak in and every frame becomes a portrait. With ComfyUI the reference also starts late (`image.comfyui.ipadapter_start_at`, 0.3): the first 30% of the steps, where the composition forms, follow the prompt alone, so the sheet sets the face and not the pose.

### 8.6 Step 3c — Consistency QA

Each image with applied references is embedded and compared by cosine similarity against the active variant's bust embedding. Below `qa.min_similarity` (default 0.78), regenerate with a new seed up to `qa.max_retries`, keeping the **best-scoring** attempt rather than the last.

`qa.on_fail`: `warn` (default — keep best, log, list in summary), `placeholder` (§10.3), or `fail`.

**Sampling.** `qa.sample_rate < 1.0` scores a random subset to estimate the distribution cheaply; any scene that *is* scored and fails still retries. Full scoring is the default because embedding is cheap relative to generation.

**Cost ceiling.** Retries are capped run-wide at `qa.max_retry_share` of scene count (default 15%). Beyond that the stage continues in report-only mode with a prominent WARNING — sustained failure means a bad reference sheet or a mis-tuned threshold, and 200 extra generations will fix neither.

**Threshold calibration.** 0.78 is a starting point for CLIP ViT-B/32 on stylised art, not a law. Wide shots score lower than close-ups because the subject occupies less of the frame; implementations may relax the threshold for prompts with wide-shot cues and **must** log the adjustment rather than hide it. `validate` reports the observed distribution from the last run.

### 8.7 Sizing, seeds, and image reuse

- Scenes at `image.width × height` (1344×768, SDXL-native 16:9); sheets at 1024². Scene images off 16:9 by more than 1% are centre-cropped — never letterboxed, never stretched. Sheets stay square.
- Supersampling to `kenburns.supersample_width` happens at assembly, not on save. Stored as JPEG q92.
- Reject and retry: short edge under 512 px, flat-colour images (NSFW-filter blanks), decode failures.

**Seeds derive from the bundle, not the run:**

```
character_seed = sha256(bundle_id + "|" + character_id + "|" + seed_salt) mod 2**31
scene_seed     = sha256(bundle_id + "|" + scene_id     + "|" + seed_salt) mod 2**31
retry_seed(n)  = sha256(<base seed> + "|retry|" + str(n))         mod 2**31
```

Deriving from `bundle_id` rather than a run id means **producing the same bundle twice yields the same cast and the same images** — which is what makes "one bundle, many productions" (§5.2) usable for A/B testing a voice or an image provider without the artwork changing underneath. Deriving per-id rather than from a sequential RNG means inserting or deleting a scene never shifts any other scene's seed. `image.seed_salt` deliberately rerolls the whole look of a bundle; `--reuse-seeds` regenerates from the seeds recorded in `run.json`, including retry seeds, for exact reproduction.

**`image.scenes_per_image > 1`** holds one image across N consecutive scenes, with the Ken Burns move continuing across the whole span rather than restarting. At `2` this halves image cost and generation time on a four-hour video — roughly $12 and 40 minutes — at the cost of a more static feel. Only adjacent scenes sharing the same `characters_in_scene` and the same `beat_index` are eligible; a beat change always forces a new image.

### 8.8 Regeneration workflow

```bash
# One bad scene
mnp-produce regen-image --project <dir> --scenes 0417 --seed random

# A whole chapter's images
mnp-produce regen-image --project <dir> --chapters ch_07

# A character's look is wrong — review before committing to 400 regenerations
mnp-produce regen-character --project <dir> --characters noh_kiyan --variant v2 \
                            --seed random
mnp-produce regen-character --project <dir> --characters noh_kiyan --variant v2 \
                            --approve
mnp-produce run --project <dir> --resume
```

`regen-character` without `--approve` generates the sheets and stops. Reviewing two images for a few cents before regenerating 400 is the highest-leverage manual step in the pipeline; at four-hour scale the difference is roughly $10 and an hour per mistake.

---

## 9. Stage 4 — Assembly & Chapter Rendering

### 9.1 Backend

FFmpeg via `subprocess` is primary. MoviePy is available as `--backend moviepy` but is not the default: its frame-by-frame resize for Ken Burns is an order of magnitude slower — at 960 clips that is hours, not minutes — and its concat path re-encodes unnecessarily.

### 9.2 Step 4a — Per-scene clips

`clip_duration = audio_duration + lead_in + tail_out`, rounded up to a whole frame (`ceil(d*fps)/fps`). Frame alignment is not optional at this scale: 960 concatenations of sub-frame-misaligned clips accumulate audible, then visible, A/V drift.

Ken Burns chain (zoom-in variant):

```
scale=5760:-2:flags=lanczos,
zoompan=z='min(1+(0.18*on/(D-1)),1.18)':
        x='iw/2-(iw/zoom/2)+{dx}':y='ih/2-(ih/zoom/2)+{dy}':
        d={D}:s=1920x1080:fps=30,
setsar=1,format=yuv420p
```

Supersampling to 5760 px before `zoompan` is required — `zoompan` computes crop geometry in integer pixels, and at native resolution that quantisation produces visible stepping on slow zooms.

Modes: `in`, `out`, `alternate` (default — odd scenes in, even out), `random`. Scenes with `emphasis: "climax"` multiply `zoom_end` by `kenburns.climax_zoom_multiplier`, clamped to 1.6.

**Long-form variety.** Four hours of identical slow pushes is numbing in a way ten minutes is not. `alternate` is the default for this reason, and the drift vector varies per scene, derived from the scene seed so it is reproducible.

**Motion clips (optional, paid).** With `motion.enabled` (`--motion`), a stage between the scene images and assembly animates a few scenes' stills through an image-to-video model on fal.ai's queue (`motion.endpoint`, default LTX Video 0.9.8 distilled: about 5 s at $0.02 a second; `motion.image_field` and `motion.inputs` sent as the endpoint names them). Which scenes move is a rule, not a choice per run (`motion.motion_scenes`): each chapter's climax scenes and/or its opener (`motion.select`), at most `per_chapter` a chapter and `max_clips` a story, chosen over the whole story whatever chapters a run covers — and never a scene whose image is held across several (§8.7). A clip is booked at `motion.usd_per_clip`, keyed by its image's source hash and the motion settings' (`config_hashes()["motion"]`), and a failed one is a warning: the scene falls back to Ken Burns. In 4a such a scene plays its clip first — at the output rate, cropped to the frame, cut at the scene's length — then continues on the clip's last frame under a push from zoom 1.0, so the cut lands on the same picture; frames and encoding are the scene's as always, so the chapter still concatenates by copy.

### 9.3 Step 4b — Title card and chapter render

When `chapters.title_cards`, a `title_card_s` card (default 3.5 s) is rendered first: chapter number, title, and a darkened still from that chapter's highest-variance image, with short fades. It is encoded with parameters identical to the scene clips so the chapter concat stays a stream copy.

```bash
ffmpeg -y -f concat -safe 0 -i 05_work/ch_03/scene_concat.txt -c copy 05_work/ch_03.mp4
```

`scene_concat.txt` lists the title card followed by every scene clip for that chapter. Stream copy is valid only because all inputs were encoded identically; the implementation must assert that before choosing the copy path. With `transitions.type: crossfade`, an `xfade`/`acrossfade` chain re-encodes the chapter and shortens it by `(n−1) × duration_s`, which §3.4's duration model already accounts for.

Title cards do real work at this length — they give the viewer a sense of progress through four hours and make each standalone chapter feel like an episode rather than a fragment.

### 9.4 Step 4c/4d — Global loudness across chapters

Chapters must be individually correct *and* mutually consistent. Normalising each independently achieves the first and breaks the second: an audible level jump at every chapter boundary in the merged file.

Measure globally, apply uniformly:

1. Concatenate **audio only** from all pre-loudness chapter renders listed in `05_work/chapter_audio_concat.txt` into `05_work/all_audio.wav`. Cheap; no video touched.
2. Run `loudnorm` pass 1 over that full-length audio for `measured_I`, `measured_TP`, `measured_LRA`, `measured_thresh`, `offset`. Store in `05_work/loudnorm_pass1.json`.
3. Apply pass 2 with **those same measured values** to every chapter individually, stream-copying video, writing to `04_output/chapters/`.

Each chapter then lands on target standalone, and relative dynamics across the whole story survive because every chapter received an identical correction.

Single-pass per-chapter `loudnorm` is explicitly forbidden: it behaves as a dynamic normaliser and audibly pumps across a twelve-minute track. `loudnorm` prints its JSON to **stderr**, not stdout — implementations must capture the right stream.

`--no-loudnorm` skips 4c/4d and copies the pre-loudness renders straight to `04_output/chapters/`.

### 9.5 Step 4e — Merge

```bash
ffmpeg -y -f concat -safe 0 -i 05_work/final_merge.txt -c copy \
  -movflags +faststart 04_output/final_video.mp4
```

`final_merge.txt` lists the **post-loudness** chapters in `04_output/chapters/`. It is a different file from `chapter_audio_concat.txt` (§5.2).

- `+faststart` requires a second pass over a 5 GB file; budget 1–3 minutes of pure I/O.
- MP4 handles four hours fine. Beyond roughly six hours or 16 GB, `--container mkv` avoids player edge cases.
- `chapters.merge: false` skips this for operators publishing only the chapter series.

Final audio is narration only — no music is mixed, looped, ducked, or faded anywhere in the pipeline (§1.4).

### 9.6 Ancillary outputs

- `captions.srt` (full-length) and `captions/ch_NN.srt` (per chapter, zero-based) — timings exact by construction from frame-aligned clip durations, offset by the title card where present. No forced alignment needed.
- `chapters.txt` — paste-ready YouTube chapter list. Mandatory for long-form; a four-hour video without chapter markers is substantially less watchable.
- `metadata.json` — title, description with chapter markers, tag list (its source is not yet specified: the contract's `style.genre_tags` is reserved and always written empty, §4.5).
- `transcript.txt`; `characters.md` (cast sheet with reference images, appearance text, consistency stats, and the AI-generated provenance line from §6.2.1).
- `thumbnail.jpg` — 1280×720, from the highest-Laplacian-variance candidate among scenes featuring the protagonist that scored at or above `qa.min_similarity`. Leading with an off-model protagonist is the worst available choice. Until consistency QA exists every image of the protagonist is a candidate, and `characters.md` says the choice was made by sharpness alone.
- `--burn-subs` (`chapters.burn_subs`) burns captions per chapter, forcing a video re-encode at step 4d (or a pass of its own under `--no-loudnorm`). FFmpeg runs in the captions folder and names the `.srt` relative to it, so no Windows path has to survive the `subtitles` filter's escaping.

### 9.7 Output verification

Asserted on every chapter and on the merged file:

1. Exists, non-trivial size.
2. `ffprobe` reports exactly one H.264 video stream at the configured resolution and exactly one AAC audio stream. More than one audio stream means the mux is wrong.
3. Duration within 0.5 s of expected per chapter, and within 2 s cumulative for the merge.
4. Audio is not digital silence (`volumedetect` mean above −60 dB).
5. Unless `--no-loudnorm`, integrated loudness within ±1 LUFS of target.
6. **Merged-file spot checks:** decode one second at ten evenly spaced timestamps including both ends. A concat defect in a four-hour file frequently manifests only in the back half, and a header-only check would miss it.

A failed assertion is an error, not a warning.

---

## 10. Error Handling, Retries & Resumability

### 10.1 Exception hierarchy

Defined in `mnp_core/infra/errors.py`; shared by both programs.

```
MnpError
├── ConfigError               # bad config/secret/missing extra          → exit 2
├── DependencyError           # ffmpeg/ffprobe missing                   → exit 3
├── DiskSpaceError            # insufficient free space                  → exit 8
├── BudgetExceededError       # --max-cost tripped                       → exit 9
├── BundleError               # malformed, unvalidated, or version-newer → exit 12
├── ProviderError
│   ├── ProviderAuthError     # 401/403 — never retried                  → exit 4
│   ├── ProviderRateLimit     # 429 — retryable, honours Retry-After
│   ├── ProviderServerError   # 5xx — retryable
│   ├── ProviderTimeout       # retryable
│   ├── ProviderQuotaExceeded # TTS characters exhausted; API billing    → exit 10
│   └── ProviderBadResponse   # malformed payload — retryable once
├── StoryGenerationError      # schema invalid after repair              → exit 5
├── StoryStructureError       # escalation/thread/name gate failed       → exit 11
├── AssetValidationError      # bad audio/image/reference sheet          → exit 6
└── RenderError               # ffmpeg non-zero exit                     → exit 7
```

Exit 0 success, 1 unexpected, 130 on SIGINT. Every ending of an `mnp-story` command is reported, not only the `MnpError`s: Ctrl-C and any unexpected exception (a pydantic `ValidationError`, a `TypeError`, an `OSError`) are caught at the command boundary and reported as `run.error` under `--log-json` and as the JSON error object under `--json` — `{"error": "KeyboardInterrupt", "exit_code": 130}`, or the exception's class name with exit 1 — carrying the spend so far once a run has begun; plain mode keeps the traceback for a genuine bug. The spend reaches the checkpoint too (§10.5), so a resume's ceiling counts it.

### 10.2 Retry policy

```python
retry(
    retry=retry_if_exception_type(
        (ProviderRateLimit, ProviderServerError, ProviderTimeout, ProviderBadResponse)
    ),
    wait=wait_exponential_jitter(initial=2, max=60, jitter=1),
    stop=stop_after_attempt(5),
    before_sleep=log_retry,
    reraise=True,
)
```

Five attempts, counted, and no wall-clock limit on them: the only clock a retry policy has is `time.monotonic`, which on Windows counts time the machine spent asleep, and a deadline measured on it ended a live run on its first failure after a laptop slept through one call. At the 900 s chapter timeout a call that hangs every time stops the run after about 75 minutes, and `--resume` continues it from the checkpoint with every finished chapter kept. The same clock makes `subprocess` report a Claude Code call that finished during a sleep as timed out; `claude_cli` reads the result envelope such a call has already printed as the finished call it is, since a process killed mid-generation prints none.

`ProviderAuthError`, `ConfigError`, `ProviderQuotaExceeded`, `BundleError`, and `BudgetExceededError` are never retried. `ProviderBadResponse` is retried **once**, whatever `max_attempts` says: a payload that comes back malformed twice is almost always deterministic — a CLI output-format change, a truncating response — and each repeat is a paid call. The retry policy itself treats it as transient, so the cap is enforced by the caller that books the spend (`mnp_story.generate.call_counted`), which re-raises the second one as a permanent `ProviderError`. `Retry-After` overrides computed backoff: it is the whole wait before the next attempt, never added to the backoff, and nothing is slept after the last attempt; a missing, zero, negative or non-finite value falls back to the backoff (`mnp_core.infra.retry.wait_retry_after_or`). Timeouts, for `mnp-produce`'s HTTP providers (not built): connect 10 s, read 120 s, write 30 s. The story side's one HTTP client, the `anthropic` backend's SDK client, is given `--timeout` for every phase alike, and that same `--timeout` bounds the whole streamed call (§4.8); `claude_cli` makes no HTTP call of its own. Partial downloads write to `*.part` and rename atomically, so a retry never sees a half-written asset.

### 10.3 Partial-failure policy

Thresholds are **per chapter**, not per run. At 960 scenes a run-wide 20% tolerance would permit 190 broken scenes; per-chapter scoping localises damage and keeps the failure legible.

- A failed scene is marked `failed` and the chapter continues.
- A chapter exceeding 20% failed scenes aborts and is marked `failed`; the run continues with remaining chapters. A chapter that cannot be built is a gap the operator can fix and resume — not a reason to discard six hours of completed work.
- More than 25% of chapters failing aborts the run as systemic.
- Placeholder policy for tolerated failures: missing image → previous scene's image, re-cropped with a stronger zoom (a gradient card if it is the chapter's first scene); missing audio → drop the scene and remove its caption cue.
- **Reference sheet failure is not tolerated.** A principal or recurring character whose sheet cannot be produced after `retry.max_attempts` aborts Stage 3 regardless of thresholds, because it silently degrades every scene that character appears in. `--allow-missing-refs` downgrades this to a WARNING with a `prompt_only` fallback for that character, recorded in `run.json` and the summary.
- Consistency-QA failure is governed by `qa.on_fail`, not by this policy.

### 10.4 Resumability and invalidation

Resumability is load-bearing, not a convenience: a four-hour production spans 5–9 hours and will hit a transient failure.

```bash
mnp-story   generate --premise "..." -o stories/<bundle>/ --resume
mnp-produce run --story stories/<bundle>/ --project projects/<dir> --resume
```

**Story side.** Load `.work/story_state.json`, which carries the blueprint, the outline, the chapter plans (checkpointed an arc at a time), every finished chapter, and the ledger as it stood after the last of them; regenerate only what is missing — a pass, an arc's plans, a chapter. State is written on every run, not only when `--resume` is passed — a run that was never checkpointed cannot be resumed after the fact — and `--resume` requires `-o/--output`, because the default bundle directory carries a timestamp and a second invocation would look somewhere the first never wrote. A stopped or failed run always leaves a checkpoint, spend-only if its first pass failed, and `outline` writes one too (§6.9).

Resuming refuses outright when the run’s identity has changed. A fingerprint over the premise, duration, words per minute, chapter count, part count and arc range is stored with the state, and the model of each pass the checkpoint holds (blueprint, outline, chapter plans, chapters, audits) is recorded beside it and checked for those passes only; passes the checkpoint has not run take the models of the run that continues it, which is what lets `generate` continue an `outline` that chose only the first two. Checkpoints from earlier builds, fingerprinted over every model with or without the part count, are accepted and re-pinned. A refusal names the cause and the flag that puts it back: the setting that changed, from the identity a checkpoint records; for a pass held at another model, `--audit-model` for the consistency audit and `--model` for the rest; and for a checkpoint that predates both records, the candidates — the models among them, since its fingerprint covered them. A mismatch is a `ConfigError`, not a silent restart, because continuing half-written chapters under a different intention produces a story assembled out of two and nothing downstream could detect it; the same checks (`mnp_story.state.open_checkpoint`) run in `generate --dry-run --resume`, which fails as `ResumeRefused` rather than listing the checkpoint as checked. Budgets and timeouts are deliberately outside the fingerprint: raising `--max-cost` and resuming is the documented recovery from a budget stop, so it must not invalidate work already paid for.

**A resume is confirmed for what it adds.** The checkpoint records what its run was confirmed for (`StoryState.agreed`: scope `outline` or `prose`, `through_part`, whether the audit runs, and the ceiling), written from the run's own parameters and widened when a resume is confirmed. A resume within that agreement skips the cost confirmation, as before. One beyond it — chapters outside the agreed parts, the audit turned back on, the prose after an `outline`, or anything from a checkpoint that predates agreements — is priced for only what the checkpoint does not hold and confirmed like a new run; on a non-interactive stdin it is refused (exit 2) unless `--yes` is given, as every paid run with nobody at a terminal is (§11.2) — a new run there used to proceed as if `--yes` had been given. A resume that names no `--max-cost` (flag or `llm.max_cost`) runs under the checkpoint's ceiling, and the prompt and dry run warn when that ceiling will stop the run before the quoted price. Raising `--max-regenerations` or `--max-gate-rounds` on a resume is not part of the agreement; extra rewrites are bounded by the ceiling.

A part whose §6.8 gate rounds finished in an earlier invocation is recorded as gated, with its verdict, and a resume leaves it exactly as it is: not re-gated, not rewritten, and its bundle neither rewritten nor re-stamped — so `--through-part 2 --resume` after reading, and perhaps editing, part one does not revert the edit or re-spend on part one. Such a part is reported by its own `bundle.json.gates.quality`, which `validate` keeps current; only one whose bundle never reached the disk is gated again, offline, and written. Only a whole part is ever recorded: one the ceiling stopped partway is `partial` in `story.json`, has no bundle, and is gated when a resume finishes it; one whose rounds the ceiling or a provider failure cut short is not recorded, so the resume runs them again — unless its bundle was edited since that invocation wrote it (its chapters differ from the checkpoint's), in which case the resume keeps it exactly as a recorded part is kept, runs none of its rounds, and says so in a warning: rewriting it from the checkpoint silently reverted every hand edit, the web module's Edit screen's included, and re-stamped the reverted text. Later parts continue from the checkpoint's copy of an earlier part, never from an edit to its bundle, and a resume that buys prose on top of an edited part says so in a warning. The record as each part left it is rebuilt from the per-chapter updates (§6.6) rather than remembered. **Two writers are refused.** Every writer of a story holds its writer lock (§5.4) from before it reads the checkpoint to its end, so a second — a terminal `generate --resume` while a run `mnp-web` started is writing, a `validate` while a regeneration rewrites the part, the Edit screen saving under either — is refused at its start, exit 2, `StoryLocked`, naming the holder (`lock`: `path`, `held`, `pid`, `command`, `since`, `this_process`, under `--json` and on `run.error`), before any checkpoint write or paid call. Two writers used to each write `.work/story_state.json` over the other's — paid chapters lost — and each hold its own `--max-cost` against the same prior spend. Dry runs take no lock; they and `show --what checkpoint` report who holds it. Resuming also refuses to switch between sequential and parallel writing (`--chapter-workers`), because the two keep different records and neither can continue the other; the refusal names the setting to resume with. A checkpoint from before per-chapter updates were kept still loads: a part it had gated is adopted as gated, and a chapter it holds is never gate-rewritten, since the record around it cannot be rebuilt.

**Production side.** Load `run.json`, `config.resolved.yaml`, and every `06_state/ch_NN.json`; re-read the bundle and compare hashes item by item against those recorded per asset; compare the config hash separately; re-validate every `done` artifact on disk; execute only pending, failed, and invalidated work.

*Bundle hash changes* — the operator edited `script.json` and re-validated. The first two rows read the per-scene halves of §4.5: `hashes.audio` for narration, `hashes.images` for the image inputs, and `hashes.scenes`, over both, for the clip.

| Hash changed | Invalidates |
| --- | --- |
| a scene's narration (`hashes.audio`) | that scene's audio and its clip |
| a scene's `image_prompt`, `characters_in_scene`, or `character_variants` (`hashes.images`) | that scene's image and its clip |
| a scene's `hashes.scenes`, in a manifest written before the audio/image split | that scene's audio, image and clip — it cannot tell the halves apart |
| a character-variant hash | that variant's sheets, every scene whose `character_variants` selects that variant, and those clips |
| the style hash | all sheets, all scene images, all clips |
| a scene added | that scene's audio, image, clip; that chapter's concat and render. No other scene is touched, because ids are never reassigned (§5.3) |
| a scene removed | that chapter's concat and render; the orphaned assets are deleted |
| `bundle_id` differs | nothing is reused — a different story needs a new project |

*Config changes:*

| Changed | Invalidates |
| --- | --- |
| `tts.*`, voice id | all audio and all clips |
| `image.model`, `image.style_suffix`, `image.seed_salt` | all sheets, all scene images, all clips |
| `characters.conditioning.*` | all ref-conditioned scene images and their clips |
| `characters.qa.*` | nothing — scores recompute, images are kept |
| `kenburns.*`, `video.*`, `transitions.*`, `chapters.title_cards` | clips and chapter renders only; no regeneration spend |
| `audio.*` | the 4c/4d loudness pass only |

`--force` is required whenever a change invalidates completed work.

**Checkpoint granularity:** chapter-level in `run.json`, scene-level in `06_state/ch_NN.json`. Worst-case loss from a hard kill is one chapter's bookkeeping, with the underlying assets still on disk and revalidated on resume.

### 10.5 Budget enforcement

Each program tracks its own running cost from the `Usage` and `*Result` objects of §4.8 and enforces its own `--max-cost`. **Every attempt is booked, not only the one that succeeds.** A `ProviderError` carries the `Usage` of the call that failed when the provider reported one — the CLI's error envelopes carry `total_cost_usd`, and a success envelope with no usable payload is a whole paid call — and is booked under `<stage>_failed`. A failure that could not say what it cost, a timeout above all, is counted as a call of unknown cost (`unknown_cost_calls`), so a total is never presented as more complete than it is. A failure known to have sent nothing — a missing or refused login, a plan's usage or spend limit, a command line the CLI's parser refused, a connection that was never made (refused, no DNS, a proxy failure) — carries a $0 `Usage` and is booked as a known $0, never assumed against `--max-cost`; a timeout, or a failure after the request may have been sent, stays of unknown cost. Counting only successes under-counted exactly when a run was misbehaving.

**A call of unknown cost is not free to the ceiling.** Such a call is also assumed to have cost the measured price of one call of its stage (`mnp-story`'s `estimate.assumed_call_usd`, at the backend's factor; the average measured call, about $0.39, for a stage the tables do not name; for a floor, what the call lacks of that price), kept apart as `assumed_usd`. The ceiling counts reported plus assumed spend, so a run whose calls keep timing out stops at `--max-cost` like any other. The figures are Opus 5.5 at effort `high`, so a cheaper model is over-assumed — the ceiling stops sooner, never later. The checkpoint keeps the assumed figure and a resume restores it; a resume's projection compares spent + assumed + the remaining estimate with the ceiling. `total_usd` and the bundle's `spend` stay exactly what providers reported; `assumed_usd` is reported beside them, never inside them (§12.7). On exceeding the ceiling:

- `mnp-story` checks the ceiling before every planning pass — the blueprint, the arc outline, each arc's chapter plans, which are checkpointed an arc at a time — and before and after every chapter, raising `BudgetExceededError` at the first of them past it (`the blueprint`, `the arc outline`, `the chapter plans for arc_N`, or a chapter boundary), so a resume at an unchanged ceiling, or a parallel arc that starts after it tripped, buys nothing. A failed attempt reaches the checkpoint the moment it fails (`CostTracker.on_failure` writes the spend and repair budget into the last good checkpoint), and again whenever a run stops, so a resume's ceiling counts it; a resume without `--max-cost` runs under the checkpointed ceiling (§10.4). The §6.8 gate rounds stop instead of raising: every chapter is already paid for, and the bundle is written with the skipped rewrites recorded and `run.finish` reporting `ceiling_reached`. That holds for the last part; in a story of several parts written sequentially, the next part's first chapter then meets the ceiling and raises — exit 9, no bundle yet — and the resume after a raise finishes the stopped part's rounds before continuing. `ceiling_reached` reports this invocation's stop, never one restored from the checkpoint. Two passes check it before their call and, past it, do without rather than raise: a ledger compaction (§6.6) is not made, and the chapter is written against the bounded record, with a warning; and the reconciliation audit of parallel arcs (§6.9) stops, the arcs it did not reach recorded under `not_reconciled` and their parts left ungated, so the resume after a raise reconciles and gates them. Both calls are booked like any other, failed attempts included. `outline` checks after the blueprint and keeps `story_bible.json` if it stops there. `audit` checks between chapters and, rather than raising, reports the chapters it did not read (`not_audited`) alongside the ones it did, exiting 9 unless it found a contradiction (11).
- `mnp-produce` raises it at the next chapter boundary.
- `mnp run --max-cost X` splits the ceiling: the story half is capped at `min(X, cost.confirm_above_usd × 2)` and the production half receives the remainder. The split is printed before either half starts, because a single number spanning two programs is otherwise ambiguous.

Stopping mid-chapter would leave a half-narrated chapter harder to reason about than a missing one.

### 10.6 Logging and run summaries

- `rich` console at `--log-level` (`DEBUG`, `INFO`, `WARNING`, `ERROR`; no environment variable sets it), with nested progress: overall → stage → chapter → scene. At 960 scenes a flat progress bar is useless.
- DEBUG file log; per-invocation FFmpeg logs, last 20 lines echoed on failure.
- Secret redaction filter on every record.
- Structured `extra` fields: `stage`, `chapter_id`, `scene_id`, `provider`, `attempt`, `latency_ms`, `cost_usd`. `--log-json` switches the file handler to JSON lines.
- **Heartbeat:** during long stages, emit elapsed, completed/total, throughput, and projected finish at least every 5 minutes (NFR18). Forty minutes of silence during image generation is indistinguishable from a hang. *Built for `mnp-story` (`mnp_story.heartbeat`): `generate`, `outline`, `audit` and `regen-chapter` emit a `heartbeat` event at least every 60 s from `run.start` to the terminal event and never after it — one per call in flight, else one for the run — carrying the stage, detail and `progress` position fields, `in_call` and `call_s` (seconds into the call in flight), `stage_s`, `elapsed_s`, `remaining_s`, `projected_finish` (UTC) and `pace`, and the spend. The projection starts from the measured seconds per pass the estimate uses and is corrected by the run's own pace. A dim `heartbeat` line goes to the console. The web module shows it and flags a possible stall past five minutes of silence (§12.5).*

Each program prints its own summary; `mnp` prints both plus a combined total.

`mnp-story generate`:

```
Story complete: hundredfold_20260919_1104
  Title:       "The Hundredfold Hunter" — 8 arcs, 15 chapters, 26,728 words
  Cast:        5 principal, 9 recurring, 12 minor (2 variants on noh_kiyan)
  Quality:     PASS — repetition 0.7% · 31/31 threads closed · 15/15 cliffhangers
               escalation E→Sovereign, strictly increasing in all 8 arcs
               3 contradictions found and fixed · 2 chapter regenerations of 6
               1 warning (ch_09 pacing variance 0.12, floor 0.135)
  Originality: PASS — tropes_only, closest match "generic dungeon progression genre"
  Duration:    narration 2h 58m 11s → projected final 3h 00m 00s (target 3h, +0.0%)
  Bundle:      stories/hundredfold_20260919_1104/   ← read transcript.txt
  Wall clock:  2h 48m       Est. cost: $31
```

`mnp-produce run`:

```
Production complete: hundredfold_run1_20260919_1402
  Source:      hundredfold_20260919_1104 (mnp-story 1.0.0, gates pass)
  Cast:        21 sheets from 14 conditioned characters
  Consistency: noh_kiyan  mean 0.86  min 0.74  (402 scenes, 9 below threshold)
               seo_danbi  mean 0.88  min 0.81  (118 scenes, 0 below threshold)
  Chapters:    15 rendered  ──  04_output/chapters/
  Duration:    3h 00m 04s   (target 3h 00m, +0.0%)  ·  −14.0 LUFS, −1.5 dBTP
  Output:      04_output/final_video.mp4  (4.92 GB)
  Wall clock:  6h 03m  (tts 1h 52m · chars 4m · images 2h 58m · assembly 1h 09m)
  Est. cost:   $50.59  (tts $32.48 · images $18.11)
  Warnings:    1  — 6 scenes below consistency threshold, best attempt kept
```

---

## 11. CLI Specification

Three console entry points for the pipeline — `mnp-story`, `mnp-produce` and the `mnp` wrapper, matching three of the packages of §4.3; of them only `mnp-story` is built. A fourth, `mnp-web`, is the web module of §12, which drives the others as subprocesses — so anything the CLI does not print, it cannot see.

### 11.1 The primary workflow

```bash
# 1a — cheap and fast; reroll freely until the blueprint is good    (~$0.58, 2 min)
mnp-story outline  --premise "F-rank hunter gets a 100x multiplier system" \
                   --duration 3h -o stories/hundredfold/

# read story_bible.json and outline.json · or reroll

# 1b — the prose of the outline you read; shows its price and asks  (~$31, 2 h 46 min)
mnp-story generate --premise "F-rank hunter gets a 100x multiplier system" \
                   --duration 3h -o stories/hundredfold/ --resume

# read stories/hundredfold/transcript.txt · edit script.json by hand

mnp-story validate stories/hundredfold/     # re-run gates, recompute hashes

# 2 — expensive and slow; run once                     (~$51, 6 h; not built)
mnp-produce run --story stories/hundredfold/ -o projects/hundredfold_run1/

# 3 — convenience: both, with a confirmation gate between them      (not built)
mnp run --premise "..." --duration 3h
```

Stage 1 figures are `mnp-story estimate`'s, measured on the defaults (§6.9); a `generate` without an outline first buys the blueprint and outline too, ~$31 in all for 3 h.

### 11.2 `mnp-story`

```
Usage: mnp-story [OPTIONS] COMMAND [ARGS]

Commands:
  outline          Bible + arc outline only, for review (~$0.58, 2 min).
  generate         Full script through the quality gates; writes a bundle
                   (~$31 for 3 h; ~$31 continuing an outline with --resume).
  validate         Re-run all deterministic gates on a bundle, recompute hashes,
                   re-stamp the manifest. REQUIRED after hand-editing script.json.
  regen-chapter    Write one chapter again against the record before it, as a
                   gate rewrite is written; re-gates and re-stamps its part
                   (~$1.97 a chapter).
  audit            Re-run the consistency audit (paid); also re-runs the
                   deterministic gates as a report, unstamped. No regeneration.
  show             Print the bible, outline, cast, threads, gates, a chapter,
                   the closures, or what the checkpoint holds.
  estimate         Cost and time estimate for a premise and duration. No API calls.
  providers        Which LLM backends can be used now, and what each bills.
                   No API calls.
  schema           Every command, option and config key, for a supervising program.
```

`generate` options: `-p/--premise`, `--premise-file`, `-o/--output`, `--duration`, `--parts`, `--through-part`, `--chapter-length`, `--wpm`, `--arcs`, `--provider`, `--model`, `--audit-model`, `--max-principal`, `--allow-unknown-model`, `--chapter-workers`, `--config`, `--protected-names`, `--no-name-gate`, `--banned-phrases`, `--no-audit`, `--no-originality-audit`, `--resume`, `--force`, `--gate-failure`, `--max-regenerations`, `--max-gate-rounds`, `--duration-tolerance`, `--timeout`, `--effort`, `--max-cost`, `--dry-run`, `--json` (with `--dry-run` only), `-y/--yes`, `--log-level`, `--log-json`.

`outline` options: `-p/--premise`, `--premise-file`, `-o/--output`, `--duration`, `--parts`, `--chapter-length`, `--wpm`, `--arcs`, `--provider`, `--model`, `--audit-model`, `--protected-names`, `--no-name-gate`, `--no-originality-audit`, `--allow-unknown-model`, `--timeout`, `--effort`, `--max-cost`, `--config`, `--dry-run`, `-y/--yes`, `--json`, `--log-json`, `--log-level`.

**Every paid command asks first, and with nobody at a terminal spends nothing without `--yes`.** `generate`, `outline`, `audit` and `regen-chapter` show the price they are about to spend — the high end, as `confirmation_uses` names it — and what the run destroys besides money (files `--force` deletes, a checkpoint of paid chapters replaced, a hand edit a regenerated chapter replaces), and wait for a yes at a terminal; on a non-interactive stdin they refuse, exit 2, naming `--yes` — a JSON error under `--json`, a `run.error` under `--log-json` — before any call or any checkpoint is written. A new run there used to proceed as if `--yes` had been given, so a script meaning to price a run, or a wrapper that forgot a flag, bought one unasked. `--dry-run` asks nothing, and a `generate --resume` within what its run agreed to is not asked at all (§10.4); every pre-flight's `confirmation.required` says whether the run will ask. Under `--json` the price and `Continue?` go to stderr, so stdout stays the payload; with `--json` and `--log-json` together both streams are a program's, so nothing is printed and a terminal is refused too (exit 2, naming `--yes`). A supervisor (§12.6) passes `--yes` once its own confirmation has admitted the run.

`validate` options: `--protected-names`, `--banned-phrases` (an explicit path that does not exist is refused, exit 2), `--duration-tolerance`, `--max-principal`, `--gate-failure` (each defaulting to the run's setting, as `quality_report.json.gate_settings` records it, and applying to that validation only, §4.5; the first two held to the ranges of their config keys, §3.5), `--strict` (`--gate-failure fail`; combined with another policy, exit 2), `--renumber` (opt-in scene renumbering; warns that it discards downstream assets; on a story root it renumbers across parts, and is refused on one part of a multi-part story or while parts are unwritten, §5.3), `--dry-run` (report without re-stamping), `--json`, `--log-level`. It never moves a tier: gate 10's promotions on the bundle's own scene counts are only noted (`cast_promotable`, under `--json`, in `validation_report.json` and as a `cast` line on the console; never in the verdict, §8.2). A missing or malformed `bundle.json`, a `bundle_id` that does not match, or a newer `bundle_version` is a `BundleError` (exit 12), from `validate`, `audit` and `show` alike; so is a story root whose parts cannot be told apart (§3.4) or share a scene id. On a story root every part is checked before any is re-stamped, and what was found beside the parts and left alone is reported (`ignored`, `missing_parts` under `--json`).

`audit` options: `--chapters`, `--provider`, `--model`, `--allow-unknown-model`, `--timeout`, `--effort`, `--max-cost` (checked between chapters; `--timeout` and `--max-cost` held to the ranges of their config keys, §3.5 — `--max-cost` at least 0, `--timeout` above 0 — as `generate` holds them, and so by `regen-chapter`, dry runs included, exit 2), `--dry-run` (a free pre-flight: the bundle read and checked, the chapters it would audit and those with nothing to audit against, the price at the measured audit call, the gates, and that it writes nothing — §12.7 item 16), `-y/--yes`, `--json`, `--log-json`, `--log-level`. It sends the heartbeat of §10.6 like `generate`. It winds the record back in story order across parts — changes of look (§8.3) included, by the chapter each began in — rebuilds character states from the story's checkpoint or leaves them out and says so in the prompt, and re-runs the deterministic gates first, free, under the bundle's recorded settings: reported (`gates` under `--json`, `gate_verdict` on `run.finish`), not stamped, and not in the exit code, which stays the audit's. `validate` is what re-stamps.

`regen-chapter <bundle> --chapter ch_NN` writes one chapter again. `<bundle>` is the story's folder, the part holding the chapter, or a single bundle. Options: `--chapter` (required), `--notes` or `--notes-file` (what to change and why, UTF-8, a byte-order mark dropped; both at once, or more than 2,000 characters, is exit 2), `--provider`, `--effort`, `--timeout` (900), `--allow-unknown-model`, `--protected-names`, `--no-name-gate`, `--banned-phrases` (defaulting to the run's recorded list, as `validate`'s do), `--max-cost`, `--dry-run`, `--json` (with `--dry-run` only), `-y/--yes`, `--log-level`, `--log-json`. **It is a gate rewrite the operator asked for** (§6.8): written through the same per-chapter path, from the record as it stood before the chapter in story order — across parts, and in a parallel story the earlier arcs then its own — with the previous chapter's closing scenes, the threads its arc owes, the part's gate findings for it, and the facts, deaths, closures and changes of look the replaced draft put on the record, since later chapters were written against it; the notes come first in the prompt, under a heading saying the operator asked for the chapter again. It is audited (when its run audits) and extracted, its update replaces the draft's and the record is refolded, and it keeps its chapter's scene ids (§5.3). **It is discarded, and the draft kept, exactly when a gate rewrite would be** — more unresolved contradictions, a structural gate made worse, a later chapter's update raising a new correction, a death, a closure or a change of look taken back that later chapters were written with, or a look added or dropped ahead of a later chapter's, which moves every later look to another id — and, since every other part is left byte for byte, when its record would write another part with a bundle otherwise: a look it adds, drops or rewords reaching a later part, which would then disagree with the checkpoint and never draw the change. No flag keeps it anyway: those chapters were written against the draft. A discarded one exits 5 (`StoryGenerationError`), its bundle untouched, its spend booked and recorded with the reason. A kept one is written into the checkpoint first; then its part is re-gated under the run's recorded gate settings, its bundle written again under the id it carries and re-stamped as `generate` stamps one (exit 11 if a structural gate fails), and `story.json`'s entry for it updated; every other part is left byte for byte. A later written part is checked with a free `validate --dry-run` before and after, and one whose verdict moved — its `continuity.json` still cites the scene the replaced draft answered in — is named, with every promised answer whose citing scene moved. It needs the story's checkpoint with each chapter's record update, and refuses (exit 2, in the free pre-flight) a story with none, a chapter not written, a part not written in full, a `--force` run's unfinished checkpoint, a checkpoint whose run settings it cannot read, and a part whose bundle holds hand edits outside the chapter — to its other chapters, or outside the chapters to the title, the style block, a character or a look (compared with what the checkpoint would write; `plan`, which `validate` re-derives, and `premise`, which the rewrite carries over as it carries the bundle's id, are not compared, and a character from a bundle written before looks existed reads as carrying its v1) — validated or not, which rewriting from the checkpoint would revert (a hand edit to the chapter itself is what the replacement replaces, said first). A part written before looks existed is brought up to §8.3's explicit per-scene maps, `v1` where nothing changed: the image hash of every scene with a cast member changes though nothing drawn does, a one-time migration the pre-flight counts (`rekeys_images`). A part that carries only some of a character's looks (§8.3: `span` or `selected`) has them chosen over all its chapters, so a kept replacement can change which looks it carries and what its other chapters draw; the pre-flight names such characters (`looks_selected`), since nothing before the chapter exists can count it, and `run.finish` counts what the rewrite changed against the script it replaced — `rekeyed_images` (every scene of the part's other chapters whose image hash changed), `looks_redrawn` (those now drawn in another look) and `looks_carried_changed` (each character whose carried looks changed, `was` and `now`) — with the same facts on the console and the web's review and Run screens. **Money.** Priced as one chapter — prose, ledger, the audit when its run audits, and a compaction when the record before it is due one (§6.6) — at the measured per-chapter figures, and confirmed as every paid command is (above). It is its own agreement: `--max-cost` is this invocation's, checked against its price before the call, and a price above it is refused (exit 9); a chapter is not stopped halfway, so its repairs inside the chapter (an audit rewrite, a crossing repair; up to two) can take the spend past it — to the worst case the pre-flight reports, `repairs.worst_case_usd`, every repair taken. They come from an allowance of its own, never the story's regeneration budget, which it neither draws on nor adds to — and none at all when the story's run recorded `--gate-failure warn` or `fail`, which buy no repair (§6.8; the pre-flight's `repairs.max_regenerations` is then 0, and its worst case one chapter with no repair); its spend is added to the checkpoint's and the bundle's (`spend`), a failed call's at once. Each regeneration — kept, discarded, or failed on a provider error — is recorded in the checkpoint (`StoryState.regenerated`: chapter, time, kept, reason, spend, notes) and every bundle it writes reports them (`quality_report.json` `regenerated`). `--dry-run --json` is its pre-flight (§12.7 item 16); `--log-json` streams `run.start`, `progress` (`chapter`, then `gates`), `spend`, `heartbeat` and `run.finish`/`run.error` with `command: "regen-chapter"`.

`show` options: `--what bible|outline|cast|threads|gates|chapter|closures|checkpoint` (`gates` is the verdict the bundle is stamped with and the report behind it, read from disk and never re-run; `closures` is each promised answer the continuity record closes and the scene it cites — the citations the thread closure gate checks — per bundle, or per part of a story root; `cast` gives each character's `variants` as every look the record holds — the last written part's `continuity.json`, which holds them all, so more than the four a script carries — each with the `parts` whose `script.json` carries it (`[]` for a look no part draws; §8.3), falling back to the looks the last part's script carries when there is no record, and `[]` where there is no script yet; `checkpoint` is what the story's `.work/story_state.json` holds — whose it is, what it was agreed for, what a resume would buy and whether it would ask, the settings to resume it with, and whether the bundles in the folder agree with it — read from its content and never its file time, `exists: false` where there is none and `readable: false` with the `problem` for one that will not read, §12.7 item 17; it reads no bundle through `validate`'s checks, reporting one it cannot read instead), `--chapter ch_NN` (with `--what chapter`; on a story root it finds the part holding it), `--json`. Nothing it does writes. Every view applies `validate`'s checks to each bundle it reads (above; exit 12). `bible`, `cast`, `outline` and `threads` also read a folder that holds no bundle — an `outline` written for review — and on a story root the first part's files, since every part carries the whole story's blueprint and outline. A file the view needs that is absent is a usage error naming it (exit 2); one that cannot be read or parsed is a `BundleError`.

`estimate` options: `--duration`, `--parts`, `--through-part`, `--chapter-length`, `--wpm`, `--arcs`, `--provider`, `--model`, `--audit-model`, `--effort`, `--no-audit`, `--no-originality-audit`, `--allow-unknown-model`, `--chapter-workers` (above 1 adds the reconciliation audit, §6.9), `--config`, `--json` — every `generate` option that moves the price, declared once and shared, and the `--config` file `generate` reads, so the free command quotes the run `generate` would buy and refuses what it would refuse, the plan bounds of §3.4 and the typed config checks of §3.5 included.

`generate`, `outline` and `estimate` resolve their flags through the one flag-to-key table (§3.2); `--arcs` must run upward from at least 1, as `story.arcs` must. `outline` and `audit` refuse a model id this pipeline has never run against unless `--allow-unknown-model`, as `generate` and `estimate` do. `generate` and `outline` refuse a non-portable `-o` (§5.3) in the free pre-flight, and an unreadable `--premise-file` is a `ConfigError` (exit 2), not a traceback. `--premise` and `--premise-file` together are refused (exit 2) rather than the file silently winning, and a byte-order mark in the file is not part of the premise. `--log-level` is one of `DEBUG`, `INFO`, `WARNING`, `ERROR` in any case, published as the option's choices, and anything else is a usage error (exit 2).

`generate --resume` refuses (exit 2) when `--output` holds no `.work/story_state.json`: a resume skips the cost confirmation only for what its run was confirmed for (§10.4), and with no checkpoint there is no such run. A resume beyond its agreement — the next part, the audit turned back on, the prose after an `outline`, a checkpoint that predates agreements — is priced for what it adds and confirmed, and refused (exit 2) with no terminal unless `--yes`. A resume with no `--max-cost` inherits the checkpoint's ceiling. `--force` without `--resume` deletes the previous story's `mnp-story` files the new run will not write over only once the new story is written, never before: the list is kept in the checkpoint (`StoryState.force_cleanup`), so a run that fails, stops at its ceiling or is interrupted leaves the previous story whole, and the resume that finishes it removes them then (§5.3). `outline` refuses a folder whose checkpoint holds written chapters. `generate` and `outline` refuse (exit 2, their dry runs and the web module included) an `-o` that is an existing file, or that lies inside another story — under a folder holding a `bundle.json`, `script.json`, `story.json`, an outline's `story_bible.json` or `outline.json`, or a run's checkpoint (`mnp_core.models.parts.enclosing_story`): a story written there is one the Library never finds and the outer story reads as a stray part. `--provider anthropic` (or `llm.provider: anthropic`) runs on the Claude API instead of the Claude Code CLI (§4.8); both dry runs refuse it (exit 2) without the `[anthropic]` extra or credentials, and `estimate` prices it as derived, not measured (`measured: false`).

`estimate`, `generate --dry-run`, `outline` (with or without `--dry-run`), `validate`, `audit` (with or without `--dry-run`), `regen-chapter --dry-run` and `show` take `--json`; `generate`, `outline`, `audit` and `regen-chapter` take `--log-json`, and every paid command has a free `--dry-run`. Every `--json` payload is the whole of stdout and carries a `schema_version`; `--log-json` additionally turns on the run event stream and makes stderr JSON lines to the last line, errors included — a flag Click itself rejects (`--parts abc`, an unknown option) among them. Both are specified in §12.7 and exist for any supervising process, not only the web module.

`mnp-story` never reads TTS, image, or FFmpeg configuration and does not require FFmpeg.

### 11.3 `mnp-produce`

```
Usage: mnp-produce [OPTIONS] COMMAND [ARGS]

Commands:
  run              Stages 2–4 against a story bundle.
  chapters         List chapters with status, duration, and cost.
  render-chapter   Build one chapter MP4 from existing assets.
  merge            Merge existing chapter MP4s into the final video.
  regen-character  Re-generate reference sheets, with a review gate (§8.8).
  regen-image      Re-generate images for selected scenes or chapters.
  regen-audio      Re-generate audio for selected scenes or chapters.
  characters       Print the cast, tiers, variants, refs, and consistency scores.
  validate         Check config, secrets, ffmpeg, provider reachability, reference
                   support, TTS quota, free disk, and bundle integrity.
  voices           List the TTS provider's voices (Kokoro's locally; ElevenLabs asked).
  kokoro-download  Fetch Kokoro's model files (about 340 MB) once. Free.
  comfyui-install  Install a ComfyUI of production's own (Windows, NVIDIA): the
                   portable build, IPAdapter nodes, an SD1.5 checkpoint, ~6.8 GB. Free.
  comfyui-status   What of that install is in place. Free; reads files only.
  estimate         Cost / time / disk estimate for a bundle. No API calls.
```

*Built so far:* `run`, `validate`, `estimate`, `voices`, `providers`, `config`,
`kokoro-download`, `comfyui-install` and `comfyui-status`. The two installs take
`--log-json` (an install's events: `run.start`, `progress` in MB, a `heartbeat` after
60 s of silence, `run.finish` or `run.error`), which is how the web's Settings
buttons run them as jobs (§12.5). Every command's failure is a `run.error` under
`--log-json`. A managed ComfyUI is started by a production that needs it and stopped
when its images are drawn (`image.comfyui.autostart`).
`run` narrates, draws (`placeholder`, `replicate`, `fal` or `comfyui`), makes
motion clips when asked, renders and merges, with `--burn-subs`, the thumbnail and
`characters.md`; consistency QA, `--container mkv`, `--pipeline` and
`--parallel-stages` are not yet built, nor are `chapters`, `render-chapter`, `merge`,
`regen-*` and `characters`. No image or motion provider has yet made a live call.
A paid run asks first, and with no terminal needs `--yes`; a run that costs nothing
(Kokoro and placeholder art) proceeds.

`run` requires `--story PATH`. It refuses a bundle that fails schema validation, whose `bundle_version` exceeds the reader's, whose content no longer matches its stamp — a `script.json` whose hash is no longer `hashes.script`, or a `bundle.json` that no longer matches its `manifest_hash`, the mtime only a fast path (§4.5) — the signature of an edit that was never re-validated, or whose verdict, `bundle.json.gates.quality`, is `fail`: that is what the verdict is recorded there for, so production refuses an unshippable story without consulting an exit code a shell script may have dropped. All four raise `BundleError`; a `pass_with_warnings` is taken, and stated in the confirmation (§12.5).

| Flag | Default | Description |
| --- | --- | --- |
| `--story PATH` | — | **Required.** Path to a validated story bundle. |
| `-o, --output PATH` | derived | Project dir; defaults to `projects/{bundle_id}_run{N}_{timestamp}`. |
| `--project PATH` | — | Existing project, for `--resume` and `regen-*`. |
| `--no-timestamp` | off | Omit the timestamp suffix. |
| `--config PATH` | — | YAML overriding defaults. |
| `--resume` | off | Continue an existing project. |
| `--force` | off | Proceed through invalidations. |
| `--only STAGES` | all | `tts,characters,images,assembly`. |
| `--skip STAGES` | none | Comma list to bypass. |
| `--chapters SPEC` | all | Ranges, e.g. `1-3,7`. |
| `--scenes SPEC` | all | Scene id list or ranges. |
| `--pipeline` | off | Assemble chapter K while K+1 is still being produced. |
| `--parallel-stages` | off | Run TTS and Stage 3 concurrently. |
| `--voice-id TEXT` | env | Override the TTS voice. |
| `--no-tts-context` | off | Drop `previous_text`/`next_text` (§7.1). |
| `--tts-provider TEXT` | config | `elevenlabs \| kokoro`. |
| `--image-provider TEXT` | config | `placeholder \| replicate \| fal \| comfyui \| manual`; `novita` not built. |
| `--scenes-per-image INT` | 1 | Hold one image across N scenes (§8.7). |
| `--seed-salt TEXT` | "" | Reroll every image in the bundle (§8.7). |
| `--reference-mode MODE` | ip_adapter | `ip_adapter \| seed_lock \| prompt_only`. |
| `--character-weight FLOAT` | 0.55 | IP-Adapter identity strength. |
| `--no-characters` | off | Disable the character system entirely. |
| `--no-consistency-qa` | off | Condition on refs but skip scoring. |
| `--min-similarity FLOAT` | 0.78 | Consistency QA threshold. |
| `--qa-sample-rate FLOAT` | 1.0 | Fraction of scenes scored. |
| `--allow-missing-refs` | off | Downgrade a failed sheet to a warning. |
| `--review-characters` | off | Stop after reference sheets for manual review. |
| `--no-title-cards` | off | Omit chapter title cards. |
| `--no-merge` / `--chapters-only` | off | Emit chapters only; skip the merged file. |
| `--container FMT` | mp4 | `mp4 \| mkv`. |
| `--zoom FLOAT` | 1.18 | Ken Burns end zoom. |
| `--kenburns MODE` | alternate | `in \| out \| alternate \| random`. |
| `--transitions MODE` | crossfade | `none \| crossfade`. |
| `--burn-subs` | off | Burn captions into the picture. |
| `--motion` | off | AI motion clips for the scenes `motion.select` chooses (paid, `FAL_KEY`). |
| `--no-loudnorm` | off | Skip the loudness pass. |
| `--max-cost FLOAT` | 0 | Hard USD ceiling; 0 = unlimited. |
| `--reuse-seeds` | off | Regenerate from the seeds recorded in `run.json`. |
| `--allow-non-16-9` | off | Bypass the aspect-ratio invariant. |
| `--backend NAME` | ffmpeg | `ffmpeg \| moviepy`. |
| `--keep-work` | off | Preserve `05_work` after success. |
| `--dry-run` | off | Plan and estimate only; zero API calls. |
| `--yes` | off | Skip the pre-run confirmation. |
| `--log-level LEVEL` | INFO | Console verbosity. |
| `--log-json` | off | JSON-lines file log. |

Unless `--yes`, `run` prints estimated cost, TTS characters against remaining quota, estimated disk, estimated wall clock, projected final duration against target, and the bundle's gate status — including `pass_with_warnings` — and requires confirmation before the first paid call.

### 11.4 `mnp`

*Not built.* `packages/mnp-cli` declares the `mnp` console script and holds no command yet; it waits on `mnp-produce`.

```
Usage: mnp [OPTIONS] COMMAND [ARGS]

Commands:
  run              mnp-story generate, then mnp-produce run.
  estimate         Combined cost / time / disk estimate.
```

`mnp run` pauses between the halves and prints the story summary, gate results, the path to `transcript.txt`, and the production estimate, then asks for confirmation. `--yes` skips the pause; `--story-only` stops after Stage 1 and prints the bundle path. This is the only component aware of both halves and must stay a composition of two calls (§4.4).

---

## 12. The Web Module (`mnp-web`)

**Status: every screen built — the run backend, Library, Story, New story, Run, Runs, Presets, Edit, Produce and Settings.** (The Produce screen's history below begins when it was a placeholder; it now reviews and starts productions, and Settings chooses narration, the image provider and the video's finish.) The **Edit** screen came last and is described at the end of this paragraph; the screens that spend money came before it. **New story** (`/new`) is generated from `schema --json` for `outline` and for `generate` (a switch: outline only, or the full story): the LLM backend as radio buttons above everything else (one billing path per run, §12.6), premise, duration, parts and a folder name up front, every other option under a collapsed Advanced section, typed from the schema with its default as the placeholder — an untouched input is not sent, so a preset and the CLI's defaults apply — and a test fails if any parameter of either command is neither on the form nor in the small set the web sets itself (`forms.MANAGED`: `--json`, `--log-json`, `--yes`, `--dry-run`, `--resume`). Beside it, a live estimate from `estimate --json`, given the chosen preset (from `outline --dry-run --json` for an outline, and `generate --dry-run --resume --json` for a continuation, which prices only what the checkpoint does not hold). Submitting runs the free pre-flight and shows a **review** (§12.6) behind a one-time token; only its confirmation, which states the ceiling it will spend up to, starts the run, through the same `launch.start_run` as `POST /api/runs`. **Run** (`/runs/<id>`) is rendered from the event file — progress by pass, spend against the ceiling, warnings, and at the end the verdict and the story — and follows the SSE stream live, with Stop (confirmed first) and a resume that goes through the same review — also offered, from the Library and Story screens, for an unfinished run the server has no job for; **Runs** (`/runs`) lists every job. A run is given a pinned copy of any preset it was reviewed with, so a preset edited while the run waits in the queue changes nothing it was confirmed with. **Presets** (`/presets`) are `--config` files in the workspace, which `outline`, `estimate` and `generate` all read, edited through a form built from `config.keys` and saved only after the CLI has loaded them. Every continuation `generate --resume` can make of a folder — an unfinished run, the prose of an outline (**Buy the prose**), the next part or the rest of a `--through-part` story (**Buy part N**, **buy the rest**) — is offered from the Library, Story and Run screens and goes through the New story form with the folder fixed, filled in from `show --what checkpoint`'s `resume_flags` — and, for options the checkpoint does not record, from the run that planned it — and priced by that resume's own pre-flight; one the CLI says needs confirming always does. The Run screen shows the CLI's heartbeat and flags a possible stall. Building these found two more gaps of the kind §12.7 lists (items 9 and 10), reviewing them an eleventh, and a later sweep two more (items 12 and 13), all closed in the CLI first. `packages/mnp-web/` has its `web` settings with the §3.5 refusals, the application factory, `mnp-web serve`, vendored HTMX, and the import-linter contract of §12.3 — and the backend of §12.4 and §12.6: the job index, the supervisor (spawn, queue, stop the whole process tree, re-adopt across a restart, never auto-resume), the SSE progress stream, redaction (§10.6), and JSON routes for runs and for the free commands, with every option checked against `schema --json`. The two screens that only read came before the ones that spend. The **Library** (`/`) lists every story under the stories root — a single video, a story in parts, an outline, a run in progress or interrupted, and anything that will not read, as a row saying why — with its current verdict, running time, parts, chapters, words and spend; the environment the server runs in is the **Settings** screen's (`/settings`), the tab after Produce. The **Story** screen (`/story/<path>`) shows one story, one part at a time: the gate report in plain language (`reports.py`: every gate `mnp_story.gates` emits, failed, passed, and not checked as its own category), the transcript in a reading column with chapter anchors, the blueprint, cast, outline and threads (through `show --json`, cached against the files' mtimes), the originality report and the audit's continuity notes. Both only read: nothing on either page writes to a bundle, and neither runs `validate`. The verdict shown is always `bundle.json`'s, because `validate` re-stamps it and leaves `quality_report.json` and `story.json` as the run wrote them; which detail file describes the current stamp is decided from the timestamps, and an older one is labelled as older. Building the Library found one more gap of the kind §12.7 lists: spend was recorded only in the resume checkpoint, so it is now in the bundle contract (§4.5). The CLI support the module depends on (§12.7) *is* built — writing this section is what identified those gaps, and they were closed before anything came to depend on a workaround. The **Edit** screen (`/story/<path>/edit`, `routes/edit.py` over `edits.py`) is the hand-edit workflow of §4.5 in a browser, one part at a time: every chapter and scene in array order, the scene id, each chapter's title and cliffhanger edited from its heading, a scene's cast and looks changed and a scene added each on a page of its own, and each scene's narration and image prompt editable within the contract's own bounds, read from `mnp_core.models.script`'s field metadata rather than copied. A scene saves on its own, and only `script.json` is written — only the fields that changed, the whole result checked against the contract's `Script` model, serialised exactly as `mnp-story` writes it, through a temporary file created beside it under a random name (never one a bundle could already hold as a link) and moved over it — plus `.work/edits/`, where the validated `script.json` is copied before the first edit after a validation (the ten newest kept, and the first ever kept besides, the script as the run wrote it), so **Discard** puts it back byte for byte and the bundle is its stamp again with no re-validation. Discard ends at Validate, which stamps the edits — a failing verdict included — so after a validation **Restore** puts back the newest kept copy that differs from the script (a cut scene comes back), as an edit that then needs validating; the Validate page names that copy, and after exit 11 offers it first. Every form — save, cut, add, cast, chapter, discard, restore and validate — carries the sha256 of the `script.json` it was drawn from: a file that has changed since — another tab, a hand edit, a run — is refused with a 409 that shows the scene as it is now beside what was typed, the bytes are compared again just before the file is replaced, and a Validate over a change the page never showed says the change was stamped too. A write the filesystem refuses (read-only, held open by another program) is a 409 that keeps what was typed. A confirmed cut removes a scene, its id never reused, and is refused below the contract's floors (scenes per chapter and per script); its dialog names any promised answer the continuity record says the scene gives, this part's or a later one's (`show --what closures`, §12.7 item 14). Nothing is edited or validated while a run is active on the story, and no run starts while an edit or a validation holds the bundle (`Supervisor.hold`); a later `generate --resume` keeps an edited bundle as it is (§10.4's resume rule). **Validate** runs `mnp-story validate <bundle> --json` — free, and the only thing that re-stamps — and shows its answer in words: the verdict (exit 11 with the edits kept and `fail` stamped), what production must make again (MP3s and images, scene by scene), the plan counts it re-derived, the gate report from the `validation_report.json` it just wrote, and — for a part of a story in parts — what a free `validate --dry-run` of the whole story says of every other part whose verdict would now differ from its stamp, since a cut here can fail a later part's promised answers without a byte of it changing. It is offered only where `mnp-story` can run, and never for a bundle from a newer `mnp-story`; the screen says whether the server gives its children a protected-names list (`web.protected_names`, §3.5), without which the name gate is reported not checked. A field holding what looks like a secret is shown redacted and never offered for editing, text the redactor would change is refused, and typed text far past the contract's bound is not shown back. The **Produce** screen (`/produce`, `routes/produce.py`) is a placeholder: it says `mnp-produce` is not built and whether it is installed, lists every bundle that would be ready to produce today — its contract read through `mnp_core`'s loader, its stamp trusted only when `validation_problem` finds nothing (by content, so a copied bundle is ready once its `bundle.json` carries `manifest_hash`, and an edited one is not), its verdict `pass` or `pass_with_warnings` (§11.3) — and every one that would not, with why and the way on (the reason for a stale stamp told the same way on every screen, `library.stale_reason`), notes a part whose earlier parts have lost or gained a scene since it was stamped, and says what the screen will do once Stages 2–4 exist; it starts nothing, writes nothing, and needs neither program (NFR20). A review of the Edit screen then closed what it found: a resume that silently rewrote a part edited here (the story side now keeps an edited bundle, §10.4), writes that followed a planted `script.json.part` link out of the stories root (every bundle writer, `mnp_core.infra.files.write_text`), a redactor pattern quadratic in one unbroken token — a megabyte of typed text echoed back held a worker for minutes — and request bodies of any size (256 KB now, `413`). A hardening pass then held every route to §12.6 by enumerating them (§12.9), and closed what it found: FastAPI's own answer to a malformed request quoted the offending value back, a secret included; `/api/validate` would run `validate` — which rewrites every part's contract files — on a bundle holding a link out of the stories root, and `/api/show` would have `mnp-story` read through one; and a story path or preset name that Windows reads as a device was refused only because it happened not to be a folder. Then every label a checkpoint puts on a story — whose it is, whether a run stopped, what continuing it buys, the title of a run in progress, when it was last saved — came to be read from `show --what checkpoint` (§12.7 item 17) instead of file times, the continuation forms filled from its `resume_flags`, and a story whose checkpoint cannot be read (no `mnp-story`, NFR20) offered no continuation rather than a guess; and the Story and Edit screens gained **Regenerate this chapter…** and **Re-run the consistency audit…** (§12.5), admitted as every paid run is (§12.6): their own pre-flight on a review, `max_cost` required, the one-time confirmation that becomes `--yes`, and what the run does to the folder — for a regeneration, the chapter's hand edits it replaces and the chapter itself, as its pre-flight fingerprints it, so a second review of a chapter another regeneration has replaced is reviewed again — checked again at the confirmation. Then the story side gained one writer per story folder (§5.4, §10.4), gate 10's promotion (§8.2) and `--gate-failure fail`'s stop after the first failing part (§6.8), and the screens followed: the Edit screen takes the story's writer lock around each write, and a save or a Validate while another writer holds it — a terminal `mnp-story`, another server — is a 409 naming the holder (`edits.LockedElsewhere`; `StoryCLI` answers the CLI's own `StoryLocked` with a 409 too); a run whose dry run reports a writer other than this server or its jobs is refused before a review offers it (`launch.refuse_foreign_writer`, §12.4); the Story screen's gate report and cast cards say whom gate 10 promoted, and the Edit screen's Validate result whom `validate` would (`cast_promotable`); a review under `--gate-failure warn` or `fail` says plainly that the policy buys no rewrite; and the Run screen says where `fail` stopped (`run.finish.gate_stop`).

### 12.1 What it is for

The CLI is a good tool for the person who wrote it and a poor one for everybody else. A three-hour story is a nearly three-hour run with fifteen flags, an exit code that carries a verdict, and a gate report that rewards knowing what `pass_with_warnings` implies. The operator's actual loop is short — write a premise, look at what came back, decide whether to pay for the next stage — and almost all of the difficulty is in the apparatus around that loop rather than in the loop itself.

So the web module is **a surface over the existing programs, not a new program**. Its job is to make the review points of §6.9 easy to reach: read the blueprint before buying prose, read the transcript before buying audio, look at a character sheet before four hundred images are conditioned on it. Every one of those is already possible from a shell. None of them is pleasant.

It is explicitly **not** an attempt to run the pipeline in a browser. The work still happens in `mnp-story` and `mnp-produce` processes, writing the same bundles to the same directories, and a bundle produced through the web module is byte-identical to one produced from a shell.

### 12.2 Why FastAPI, and why server-rendered

FastAPI with Jinja2 templates and **HTMX** for partial updates. Server-rendered HTML, no build step, no second language.

The reasoning is the workload. This application is a form, a progress stream, a text reader, and a gallery. It has one user. Its screens change when the server has new information, not when the user manipulates client state. A single-page framework would add a toolchain, a duplicated set of TypeScript types for the bundle schema, and a second place for the contract to drift — in exchange for interactivity this application does not need. HTMX swaps a fragment of server-rendered HTML on an event, which covers every interaction here.

FastAPI specifically, rather than Flask or Django: the codebase is already Pydantic-first, and the bundle models in `mnp_core.models` become request and response models directly. It also has first-class async, which matters for §12.4 — holding hundreds of idle SSE connections is the one genuinely concurrent thing this application does.

### 12.3 Where it sits, and the boundary it must not break

```
        mnp-core
        ↗       ↖
  mnp-story    mnp-produce        mnp-story ✗──✗ mnp-produce
        ↖       ↗
         mnp-cli
                                  mnp-web ──► mnp-core only
         mnp-web ····► subprocess: mnp-story, mnp-produce
```

**`mnp-web` imports `mnp-core` and nothing else from this repo.** It does not import `mnp_story` or `mnp_produce`; it *invokes* them as subprocesses and reads the bundles they write. This is a stricter rule than the one `mnp-cli` lives under (§4.4 rule 3), and it is deliberate:

- **It preserves separate installability.** Importing both halves would drag the LLM SDK, the TTS and image SDKs, Pillow, and optionally torch into one process. The property §4.2 exists to protect — that the cheap iterative half installs and runs without the expensive one — would survive in the packaging and die in practice, because the web module would be the thing everyone actually installs.
- **It gives process isolation for free.** A four-hour render that exhausts memory kills a worker process, not the server holding the operator's session.
- **It keeps the contract honest.** The web module consumes exactly what any other consumer consumes: the CLI surface of §11 and the bundle contract of §4.5. If something is awkward to drive from the web module, that is a real defect in the CLI surface, and fixing it there fixes it for everyone.

Enforced by an `import-linter` contract in `.importlinter`, alongside the existing four, which `bash scripts/check.sh` runs locally (there is no CI).

The consequence to accept: `mnp-web` cannot reuse story-side Python helpers. Where it needs a computation the story side already does — a cost estimate, a duration plan — it calls the CLI for it rather than reimplementing (§12.7). **A calculation duplicated in the web module is a boundary violation in disguise**, exactly as accumulated logic in `mnp-cli` is.

### 12.4 Runs are long, so the request is not the run

The central design constraint, and the one that decides the architecture:

| | Stage 1 | Stages 2–4 |
| --- | --- | --- |
| Wall clock | ~2 min an outline; ~2 h 48 min a 3 h story, ~8 h 24 min for 3 h × 3 (measured basis, §6.9) | 6–8 h |
| Failure is | expected, cheap | expensive |
| Resumable | yes, per chapter | yes, per artifact |

No HTTP request may span that. So:

1. **`POST /api/runs` starts a job and returns immediately** with a run id. It never blocks on the pipeline. (Every JSON route is under `/api`; the screens own `/runs` and `/runs/{id}`.)
2. **A supervisor process** owns the child `mnp-story` / `mnp-produce` process, one per run, with a bounded concurrent-run limit (default 1 — these runs are IO-bound on a paid API and running two at once mostly doubles the bill, not the throughput).
3. **`GET /api/runs/{id}/events` is a Server-Sent Events stream** of progress. One-directional is all progress needs, it survives proxies that break WebSockets, and browsers reconnect it automatically.
4. **Closing the browser does not stop the run.** The run is a process and a directory, not a session. Reopening the page re-attaches to the stream and backfills from the log.

**The filesystem is the database.** Bundles are already self-describing (`bundle.json` carries provenance, hashes and the gate verdict) and runs are already checkpointed (`.work/story_state.json`). The web module therefore keeps a deliberately thin job index — run id, command line, pid, exit status, start and end time, log path — in SQLite, and derives everything else by reading the bundle. Duplicating story state into a second store would create two sources of truth that disagree the first time someone edits `script.json` by hand, which is a supported workflow (§4.5).

A run interrupted by a server restart is **not** silently resumed. The job index records it as `interrupted`, the bundle is intact and checkpointed, and the UI offers the `--resume` that the operator would have typed. Automatically resuming a run that spends money is not a decision software should make on its own.

**One writer per story, whoever started it.** The supervisor's `conflict` and `hold` see only this server's own runs and Edit saves. What keeps out a `mnp-story` in a terminal, or a run another server started, is the story's writer lock (§5.4): every child that writes takes it itself, the Edit screen takes it around each write, and a run whose free pre-flight reports the lock held (`lock`, §12.7 item 17) by anyone but this server or one of its own jobs is refused — `409 StoryLocked`, naming the holder, nothing spent — before a review offers it (`launch.refuse_foreign_writer`, in `launch.prepare`). A child started anyway would be refused at its start, exit 2.

### 12.5 Screens

| Screen | Contents |
| --- | --- |
| **New story** | The LLM backend first, as radio buttons: each says what it bills — the Claude Code login, or per token to the Anthropic API credentials — and whether `mnp-story providers --json` says it can be used now, the one pre-selected being the chosen preset's `llm.provider` as mnp-story reads it (`estimate --json --config`) until the operator picks another, else the CLI default (`claude_cli`); the login-billed backends (`billing: "login"` in `providers --json`) are shown and a per-token one is folded under "Other backend…", opened when it is the one checked; a continuation pre-selects the backend its checkpoint's `resume_flags` or the run that planned it used; the one checked is always sent as `--provider`. Then premise, duration, parts. Live cost and time estimate as the form changes (§12.7). Advanced flags collapsed by default — the defaults are the recommendation, and a form that opens with fifteen inputs is the CLI with worse ergonomics. Also the way into every continuation of a folder `generate --resume` can make — the prose of an outline, the next part or the rest of a `--through-part` story, an unfinished run: the folder fixed, filled in with the settings the checkpoint records (`show --what checkpoint`'s `resume_flags`, §12.7 item 17 — so a run started in a shell resumes as it was started) and, when this server started the run that planned it, the rest of that run's request, and priced by that resume's own pre-flight. |
| **Run** | Live progress by pass — the reconciliation audit of a parallel run a pass of its own where it ran, a ledger compaction a note under the chapters it runs within (§12.7 item 15) — elapsed time, running spend against the ceiling, streamed warnings — counted apart from the story's own warnings, which the run reports when it finishes and the Story screen's continuity notes list — and the CLI's heartbeat — the pass and the chapter or arc in flight, the time into the current call, the projected finish and pace — with a possible-stall warning after five minutes of silence (NFR18). A stop button, which terminates the child process; the checkpoint is what makes that safe. A resume after a stop or failure (or starting again, for a run that stopped before its first checkpoint — by when the checkpoint says it was saved, never its file's time; neither, for one another run that can replace or continue its checkpoint — an `outline` or a `generate` — has since taken over), and the continuation a finished run leaves: Buy the prose after an outline, Buy part N after a `--through-part` run. A `regen-chapter` or `audit` run that stopped or failed once it had started offers neither, since neither command resumes: start it again from the Story or Edit screen. One of either that ends non-zero after reporting its outcome (an audit that found contradictions, one its ceiling stopped) is said in its outcome's words, never as a crash. A finished `regen-chapter` says whether the new chapter was kept — the part's re-stamped verdict, the scenes and words it moved, any promised answer or later part it touched — or discarded and why; a finished `audit` gives its verdict, its counts from `run.finish` and every chapter's findings from the report it printed under `--json`, kept with the run. A `generate` that `--gate-failure fail` stopped says so from `run.finish.gate_stop` (§6.8): the part that failed its gates, the parts it left unwritten, and the ways on — fix the part by hand and validate it, regenerate a chapter, or resume with `--gate-failure regenerate`; a run that stopped nothing, or predates the field, says nothing of it. |
| **Story** | Gate report with each finding in plain language — with `validate`'s notes on looks (§8.3), every `regen-chapter` kept or discarded (§11.2), the reconciliation of parallel arcs (§6.9), gate 10's demotions and promotions and what production then draws (§6.8, §8.2) — a promoted character's cast card says so too — and `validate`'s note of whom gate 10 would promote on the bundle's own counts (`cast_promotable`), the looks the bundle carries for a character who changed more often than a bundle holds (§8.3) and the ledger's compactions (§6.6), each only where the report records it — `transcript.txt` in a readable column, the blueprint, the cast with every look the record holds and the parts that draw each (from the last part written, whose `continuity.json` holds them all; one no part draws is said so), the arc outline, the originality report, and what `generate --resume` would do in this folder. From it (and from each chapter heading of the Edit screen), **Regenerate this chapter…** — per chapter in the transcript and the outline — and **Re-run the consistency audit…** (all chapters of a part, or chosen ones) start `regen-chapter` and `audit` the way §12.6 starts any paid run: the command's own `--dry-run --json` on a review that states the price, what it rewrites (a regeneration's `replaces_edits` said plainly: the chapter's hand edits — counted against the checkpoint's copy, validated or not — are replaced), the later parts it may touch, the most it can spend with every repair taken, any priced pass no measured run has made, and the mandatory ceiling, then the one confirmation. A chapter whose part the checkpoint view says holds hand edits elsewhere is not offered, and the page says why; notes or a premise holding what looks like a secret are refused before any pre-flight; and a regeneration needs a protected-names list the server's children can find (`web.protected_names`, §3.5), since `regen-chapter`, its dry run included, refuses to start without one unless `--no-name-gate`, which the form does not offer. The Continuity tab shows the latest audit of the part this server ran, from its report, never recomputed. The decision point of §4.2 is this screen, and it should read like something written for a person rather than a serialised model. |
| **Edit** | The hand-edit workflow of §4.5, one part at a time, within the contract's own bounds: per-scene narration and image-prompt editing; a scene's cast from the script's characters, each in a look the contract allows at that chapter (`Character.variants_at`), a character new to the scene defaulting to the look the nearest earlier scene draws them in (copied, never derived) — unless a newer look has begun since in an earlier chapter, or the nearest is an earlier part's in a look this part does not carry, when it defaults to the latest look begun by the scene's chapter (`Character.variant_for`, what production falls back to and what `validate` would otherwise note the copy against), the page saying which; a scene added after any other, its id the next letter suffix of the one it follows that no scene of the story holds or has held (any part, stamp, kept copy, recorded earlier part, or promised answer's citation — §5.3), `plan.total_scenes` following it; a chapter's title and cliffhanger, a blank cliffhanger the chapter owes (gate 9) asked about first with what `validate` will then report; a confirmed cut that leaves the id gap, naming any promised answer it would leave unanswered; Discard back to the validated copy kept before the first edit, and after a validation — which Discard does not reach past — Restore of the version from before the last edits; then `validate` — which is what re-stamps the bundle and stops a forgotten re-check from becoming a stale render — shown as its verdict, what production makes again, its notes on looks, whom gate 10 would promote (`cast_promotable`), the gate report, and for a part what the other parts' verdicts would now be. Writes only `script.json` and `.work/edits/`, each save under the story's writer lock (§5.4); refuses a file that changed since the page read it, anything while a run is active on the story, and a save or Validate while another writer — a terminal `mnp-story`, another server — holds the lock (a 409 naming it). Not edited there: a character's name, appearance or looks, and which scene a promised answer cites. |
| **Produce** | Whether `mnp-produce` is installed and which TTS provider narrates (the Settings choice), every bundle ready to produce (contract reads, stamp current by content, verdict `pass` or `pass_with_warnings`) and every one not, with why. A ready bundle offers **Review production…**: `mnp-produce run --dry-run --json`'s own checks, price, time, disk, running time and project, read and never recomputed, on a page that starts nothing; one explicit confirmation — a ceiling required when the production costs money, `--yes` passed only then, the digest of what the review showed checked again so a changed price, provider, project or setting gets a fresh review — starts it through the supervisor as a `produce` job (`--log-json`, the pinned settings copy, the reviewed project path), followed on the Run screen. A production that stopped or failed offers a review of resuming its own project (`--resume`), never mnp-story's resume. Placeholder art is said plainly until a real image provider exists. The list itself starts no process. |
| **Settings** | The environment the server runs in, read-only, on the tab after Produce: the stories root, whether `mnp-story` and `mnp-produce` are installed, each LLM backend's readiness and what it bills — `providers --json`'s answer (§12.7 item 18), never a key in the server's environment, a backend the CLI marks disabled shown disabled with its reason — and the concurrent-run and cost-ceiling settings, all read-only. Three production settings are chosen here: **narration** — the active TTS provider (ElevenLabs, or Kokoro on this machine) and Kokoro's voice; **images** — the active image provider (`placeholder`, `replicate`, `fal`, `comfyui`; only those `providers --json` marks `built`), with ComfyUI's checkpoint and address; and **video** — `chapters.burn_subs` and `motion.enabled`, with a motion clip's price and whether `FAL_KEY` is set. Each is offered from `mnp-produce providers --json`, `config --json` and `voices --json` with what it bills and whether it is ready — and, for a provider mnp-produce can make ready itself (`install` in that answer: Kokoro's model, a managed ComfyUI), a button that runs that command as a job (`POST /settings/install`, the command read from the answer and held to `programs.INSTALL_COMMANDS`, one of each at a time) — kept in `<workspace>/produce.yaml` (other keys there kept), checked by `mnp-produce config --json` before the file is replaced, and given as a content-pinned copy to every production this server starts. Served with either half uninstalled (NFR20), then offering no choice. |
| **Library** | Every bundle found under the stories root, with its verdict, duration, spend and part structure, and what `generate --resume` would do in each folder. Every run the module is supervising, from the moment it starts and before its folder holds anything, with the spend its checkpoint records (`show --what checkpoint`'s `spend`, which covers a run started in a shell too) and, for a run this server supervises, what its events have reported since — the events alone before a checkpoint exists — until its bundle records one; a `generate --resume` writing the prose of the outline in its folder is titled by that outline. Whose each checkpoint is and what continuing it buys is `show --what checkpoint`'s answer (§12.7 item 17), asked for every story that has one — in parallel, cached until the checkpoint or a bundle beside it changes — and never the files' times: an outline's own checkpoint, a later run's beside the outline's files (titled by the blueprint its checkpoint holds), a single video's finished bundle beside the checkpoint of a later run that stopped (a `--force` rerun), which is then offered its resume; with `mnp-story` not installed (NFR20) no process starts, and the row says the checkpoint could not be read and offers no continuation rather than guess; a folder holding both a story in parts and a root bundle is reported as two stories, with no single verdict; a story's parts are the bundles whose manifests say so, found as `mnp-story validate` finds them (§3.4), so a folder named `part_02` holding another story's bundle is not part two, and a part claimed by two folders withholds the verdict and every offer to edit or produce. The environment is the Settings screen's, not this one's. Each story that is one folder under the root and has no run on it offers **Archive** — the folder moved whole into the archive, nothing in it changed — and **Delete…**, a page that says what goes (its kind, verdict, spend, how many files and how large, its checkpoint) and deletes the folder only once its name is typed. Neither is offered for a part, nor acts on one: a story is archived or deleted whole. |
| **Archive** | Stories taken out of the Library and kept: each folder moved whole into `.archive/` under the stories root, which, being hidden, no screen lists and no story address names, so an archived story is never offered a continuation, an edit or a run. Each is listed with what it is (title, kind, verdict, parts, spend), where it came from and when it was archived, with **Restore** — back to where it was, refused while a folder of that name is there — and **Delete…**, confirmed by its name typed as in the Library. Archiving, restoring and deleting are refused while a run this server supervises is on the folder or any other writer holds the story's lock (§5.4), and for a folder that is reached through a link or holds one, since moving or removing through it could reach outside the root. A deletion first moves the folder into the archive's hidden trash, so a file held open by another program fails it before anything is gone. |
| **Runs** | Every job — the newest 500, saying so when there are more — with its status, command, story, start, duration and verdict. |
| **Presets** | `--config` files kept in the workspace, which `outline`, `estimate` and `generate` read: every honoured key, typed from its flag, saying which commands read it when not all do, an alias listed rather than offered, checked by the CLI before it is saved. |

**The gate report is the screen that justifies the module.** `quality_report.json` is a precise document that presumes its reader knows what each gate measures. The same information as "scene lengths are too uniform in chapters 4 and 7 — the narration will sound metronomic" is the same check, read by someone who has not memorised §6.8.

### 12.6 Spending money from a browser

A form that starts an $80 job is a different object from a form that starts a search, and the module is built accordingly.

- **Localhost by default.** Binds `127.0.0.1`. A non-loopback host — set by `--host`, or by `MNP_WEB_HOST`, a `.env` included — refuses to start unless authentication is configured, and a password of nothing but whitespace is not configured: it is refused at startup, on any host. Authentication is HTTP Basic on every route, as `web.auth_username` (default `operator`, `MNP_WEB_AUTH_USERNAME`) with `MNP_WEB_AUTH_PASSWORD`. The server speaks plain HTTP only — no TLS setting exists — so on a non-loopback bind the password crosses the network base64-encoded on every request, and every page with it; expose it only on a trusted network, or behind a proxy that terminates TLS. A tool that holds API keys and spawns processes is not something to bind to `0.0.0.0` by accident. Loopback is not a boundary against the operator's own browser, though: any page it has open can send requests here. So a request that changes anything is refused when a browser says another page sent it — a `Sec-Fetch-Site` other than `same-origin` or `none`, or an `Origin` that is not the host it was sent to (`app.CrossSiteGuard`). A client that sends neither header — curl, a script, the JSON API's intended caller — is not a page another site can drive, and is let through; current browsers send at least one of them on every cross-site request that changes something. On loopback a request addressed to any name but a loopback one — a DNS-rebinding page — is refused outright. Nor may another page frame the module's own and borrow the operator's clicks: every response carries `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors 'none'`.
- **Confirmation carries the number.** The CLI has `_confirm_spend`; the web equivalent shows the estimate and requires an explicit confirmation for anything above a configurable threshold — and always for a resume whose pre-flight says `confirmation.required`, since the CLI itself would ask (§10.4). `--yes` has no web equivalent by design: no request may set it, and the server passes it itself, to a run it has admitted — by the operator's confirmation, or at or under the threshold by the standing one they configured — whose pre-flight says the CLI would ask (`confirmation.required`, `launch.cli_asks`), since the CLI spends nothing without it with nobody at a terminal (§11.2). That pre-flight alone decides it: a resume within its agreement, which the CLI does not ask about, gets none, even when the operator confirmed it on a review. In the screens that confirmation is a review page built from the CLI's own pre-flight (plan, price and the end it quotes, checks run and not run, what it writes and what `--force` deletes first, what a resume keeps and why it needs confirming, the repair budget, the ceiling), and a one-time token: the token is spent before the run is started, so a reload, Back or a double click reaches the run it started and never a second one — a second press while the first is still starting says so and follows it. Reviews are held in memory (`mnp_web.reviews`): an unconfirmed review expires after two hours, a spent token is remembered for 24, at most 500 are kept (the oldest dropped first), and a restart forgets them all; past any of these the same reload is a `410` saying the review has expired, and never a second run. A ceiling changed on the page, or a price that rose since it was drawn, is shown again rather than started.
- **One billing path per run, chosen explicitly.** Each run bills exactly one account (§3.1): the New story form asks which backend — `claude_cli`, the Claude Code login (the default), `antigravity_cli`, the Antigravity login, or `anthropic`, per token to the Anthropic API credentials, folded under "Other backend…" so it is never chosen by accident — as radio buttons, each with what it bills and whether `mnp-story providers --json` says it can be used now, and always sends the choice as `--provider`. Regenerate this chapter… and Re-run the consistency audit… ask the same question, defaulting to the backend of the run that wrote the story where this server started it, else the CLI default, and always send it. Every review — a new story, a regeneration, an audit — names the backend its pre-flight priced (`estimate.backend`) and what it bills. Whether a backend can be used is that command's answer (`mnp_web.backends`, asked through `build_free`, cached briefly), never a key found in the server's environment: a key is no use without the SDK, and the API backend may take a token or a login profile instead.
- **`max_cost` is mandatory in the web module** while `web.require_max_cost` is true, its default (§3.5); an operator who sets it false lets browser and API runs start with no ceiling, and the review stops asking for one. The ceiling defaults to the estimate plus a margin (`web.max_cost_margin`, 50%) — on a resume, what the checkpoint has already spent plus the remaining estimate and its margin, since the CLI's ceiling counts that spend. The CLI's ceiling also counts calls of unknown cost at an assumed price (`assumed_usd`, §10.5), which a pre-flight's `ceiling` reports beside `spent_usd`. On the CLI an unbounded run is a defensible choice for an operator watching the output. In a browser, with the tab closed, it is not.
- **Paths are not free text.** Output directories resolve under a configured stories root, and a path that escapes it is rejected. An output directory must also be a name every platform can create (§5.3), and no output may point into the module's own workspace, nor inside another story under the root (a bundle, a part of one, a story index, an outline, a run's checkpoint — the rule `mnp-story`'s pre-flight applies too, §11.2). A story named in a URL is resolved the same way, through every link, and a segment Windows reads as something other than a folder of that name — a device (`nul`, `con.txt`), an alternate data stream (`solo:x`), a name it shortens by a trailing dot or space — is refused outright, as is a preset named for a device; nor is a bundle holding a link out of the stories root handed to `mnp-story`, whose `validate` would read and rewrite files through it. The premise is operator input that reaches a model prompt; the output directory is operator input that reaches the filesystem, and only the second is a traversal risk.
- **One writer per story, checked before the review.** A run on a story another writer holds — a `generate` in a terminal, a run of another server — would write its checkpoint over the other's and hold its own ceiling against the same spend. The pre-flight's `lock` names the holder, and `launch.refuse_foreign_writer` refuses the run (`409 StoryLocked`) before any review offers it, unless the holder is this server or one of its own jobs (that is `BundleBusy` or `BundleHeld`, §12.4).
- **Secrets are never rendered.** Keys come from the environment (§3.1). The web module reports whether a backend can be used — `mnp-story providers --json`'s answer, which names no secret and no path to one — never what with, and the redaction of §10.6 applies to everything streamed to a browser: every value a template prints (one choke point, the template environment's `finalize`), every JSON answer, and FastAPI's own refusal of a malformed request, which otherwise quotes the offending value back.

### 12.7 What the CLI exposes for it

The subprocess boundary of §12.3 means the web module can only see what the CLI prints. Three gaps were identified while writing this section and closed before anything depended on a workaround; a review of the result found four more, starting the web module found an eighth, building the New story and Run screens two more, reviewing them an eleventh, a later bug sweep a twelfth and a thirteenth, the Edit screen a fourteenth, building ledger compaction and the reconciliation audit a fifteenth, building `regen-chapter` a sixteenth and a seventeenth, and offering the billing choice explicitly an eighteenth; all closed the same way. **All of them are built.**

**1. The event stream.** `--log-json` now carries progress, not only warnings. `on_progress` went to `console.print` alone, so the flag's one consumer could not follow a run without parsing Rich output. Progress is now also emitted as structured records on the `mnp.events` logger, which `--log-json` turns on; the level sits on that logger, so ordinary module logging keeps whatever verbosity `--log-level` asked for. `generate`, `outline`, `audit` and `regen-chapter` all take it, and every `run.*` event names its `command`.

| Event | When | Carries |
| --- | --- | --- |
| `run.start` | before the first paid call | bundle, provider, models, `effort`, `max_cost`. `generate` and `outline`: premise, chapters (the whole story), `chapters_per_part`, parts; `generate` also `through_part`, `resume`, `ceiling_inherited` (the ceiling is the checkpoint's, not one named here), `estimate_usd` (the high end of what this invocation buys: all of it for a new run, what the checkpoint does not hold for a resume) and `removes` (the files `--force` deletes once the story is written; `run.finish` carries `removed`, the ones that went). `audit`: `chapters`, the list asked for with `--chapters`, or null for all, and `estimate_usd`. `regen-chapter`: `chapter_id`, `part` of `parts`, `story` (the root), `notes` as received, and `estimate_usd` |
| `heartbeat` | at least every 60 s while `generate`, `outline`, `audit` or `regen-chapter` runs, from `run.start` to the terminal event and never after (item 12) | `stage`, `detail`, the `progress` position fields, `in_call`, `call_s`, `stage_s`, `elapsed_s`, `remaining_s`, `projected_finish`, `pace`, and the spend |
| `progress` | every pass boundary, every part's gates (one part or several); for `audit`, every chapter | `stage`, `detail`, the spend so far, and where the pass is as fields (item 10): `index` of `total` with `arc_id` or `chapter_id`, `part` of `parts`, a gate `round` of `rounds`, and on a chapter `done` of `in_scope`. Two stages are new (item 15): `compaction` — after each ledger compaction, or its refusal or failure (§6.6): `through`, `tokens_before`, `tokens_after`, `budget`, `facts_merged`, `facts_into`, `items_merged`, `items_into`, `compacted` (false with a `reason` when none was made), and `chapter_id` or `arc_id` for the prompt it served; it annotates the chapter it runs in, and the heartbeat goes on saying that chapter — and `reconcile`, before each arc's reconciliation audit (`arc_id`, `index` of `total`) and each rewrite it sends for (`arc_id`, `chapter_id`), parallel runs only (§6.9) |
| `spend` | after every paid call, failed ones included | `stage`, `max_cost` and the spend so far — what the Run screen's spend against the ceiling (§12.5) is drawn from between passes |
| `run.finish` | after the bundle is written | spend and **`exit_code`** always. `generate`: verdict, chapters, words, parts, pending parts, regenerations, warnings, `ceiling_reached` (this invocation's), `skipped_repairs`, `not_checked` (the gates that did not run, which is why a clean report can still be `pass_with_warnings`), `not_judged` (rules a gate skipped for a sample too small, §6.8; never in the verdict), `cast_demotions` (gate 10's, §6.8; `displaced_by` on a member a promotion took the place of), `cast_promotions` (gate 10's promotions, §6.8, §8.2: `character_id`, `name`, `from_tier`, `to_tier`, `scenes`, `of_scenes`, `share`, `cap`, `displaced`), `gate_stop` (where `--gate-failure fail` stopped the prose, §6.8: `part`, `withheld`, `reason`; null when it stopped nothing), `looks` (every look after the blueprint's the record holds, §8.3), `looks_carried` (per part, each character whose looks were chosen, as its `quality_report.json` `looks`, §8.3), `compactions` (the ledger compactions this invocation made, §6.6) and `reconciliation` (`arcs`, `not_reconciled`, `rewritten`, `unresolved` as `quality_report.json` records them; null for a sequential run, §6.9). `outline`: title, arcs, chapters, parts, warnings. `audit`: verdict, `audited`, `skipped`, `not_audited`, contradictions, `minor_contradictions` (a count; never in the verdict or the exit code), warnings, and `gate_verdict`, the deterministic gates' verdict (reported, not stamped). `regen-chapter`: `outcome` (`kept` or `discarded`), `reason` (why it was discarded, else null), `verdict` (the part's, as its bundle now carries it), `not_checked`, `scene_ids`, `scenes_added`, `scenes_removed`, `words` (`was`, `now`), `closures` (each promised answer whose citing scene moved: `thread_id`, `label`, `was`, `now`), `later_parts` (each later written part: `part`, `bundle`, `was` and `now`, `validate --dry-run`'s verdict before and after, `changed`, `findings`, `problem`), `warnings`, `skipped_repairs`, `ceiling_reached`, and `story_spent_usd`, the whole story's spend with this one's; its exit code is 5 when discarded, 11 when the part it rewrote fails a structural gate |
| `run.error` | a run that did not finish, **including one refused before `run.start`**, Ctrl-C (exit 130) and any unexpected exception (exit 1) | error type (`UsageError` for a bad flag, `KeyboardInterrupt`, `StoryLocked` for a story another writer holds — with its `lock`, §5.4 — or the exception's class), detail, `exit_code`, spend so far |

Spend is always `spent_usd`, `calls`, `failed_calls`, `unknown_cost_calls` and `assumed_usd` — the price the ceiling assumes for those calls, never part of `spent_usd` (§10.5) — on `progress`, `spend` and `heartbeat` as well as the terminal events; every pre-flight's `ceiling` carries `assumed_usd` beside `spent_usd` too, and a resume's projection compares spent + assumed + the remaining high end with the ceiling: carried only at the end, a multi-hour run's spend was invisible until it was over, and the web module could have shown it only by computing it. Warnings and errors share the stream, and under `--log-json` nothing else does: a failure is a `run.error` record and the closing exit-11 explanation a JSON log record, never a Rich line, so the stream parses to its last line. `run.start` is emitted before the bible pass so a supervisor records what it started even if the run dies immediately; `exit_code` appears in the payload so nothing has to map a verdict back onto one.

**2. `estimate --json` prices the form.** The plan and the price in one object, including `story_*` totals for single-part stories so a consumer reads one field rather than branching on the part count. `estimate` takes every option that moves the price, declared once and shared with `generate` (§11.2), so §12.5's live estimate asks for exactly the run it will start; it once took only the duration, and quoted the whole story's price (about $94 today) for a `--through-part 1` run costing about $32. The `estimate` object carries `backend`, `model`, `models`, `effort`, a `measured` flag so a cost shown to a person can say when it is extrapolated, the `scope` it priced (`through_part`, `chapters_priced`, `audit`, `originality_audit`, and `remaining_only`, true on a resume, which prices only what the checkpoint does not hold — a finished story prices $0), both ends of the arc range as `low` and `high`, and `confirmation_uses: "high"`, the end §12.6's confirmation must quote because it is the one the CLI's prompt quotes. `estimate` reads `--config` too, so a preset's price is its own.

**3. `show --json` and `validate --json`.** `validate` reports every gate rather than only the failures — each with its `stats`, the figures `validation_report.json` records beside it — keeps `not_checked` as its own category — a gate that could not run is neither a pass nor a failure, and flattening the three into two is how a report overstates what it checked — and prints the payload *before* exiting 11, since exiting with nothing on stdout tells a caller nothing. `not_checked` holds every reason a gate did not run — missing evidence, the name gate with no list, a recorded setting not honoured here — and each bundle also carries `degraded` (a bare pass lowered because of them), `gate_settings`, `content` (`changed_scenes`, `changed_audio`, `changed_images`, `hashes_split`, `added_scenes`, `removed_scenes`, `changed_variants`, `style_changed`), `variant_notes` (§8.3; notes, never the verdict), and under `--renumber` `relinked` and `cleared_citations`. `show` wraps every view, `{"schema_version": …, "bible" | "outline" | "cast" | "threads" | "gates" | "chapter" | "closures": …}`: printed bare, the outline carried no version and the bible's was its own model's. `gates` is one entry per bundle, the stamped verdict and the report behind it read from disk, with `stale` saying why the stamp cannot be trusted (a missing `script.json` included); `chapter` (`--chapter ch_NN`) finds the part holding it on a story root; `closures` is one entry per bundle — `bundle`, `part`, `closures` (`thread_id`, `label`, `scene_id`, `chapter`) and a `problem` when `continuity.json` does not parse — so the Edit screen names the promised answer a cut would leave citing a scene that is gone, from the story side's own reading of its record rather than a copy of it.

**4. `generate --dry-run --json`.** The whole pre-flight as one object: the same `plan` and `estimate` as `estimate --json`, what it would write and what already there it would overwrite (item 11), `resume` and the checkpoint a resume starts from, the repair budget against the repairs priced in, the ceiling verdict against the high end, the list of `checks` that ran and passed, and `not_checked`, the guards this invocation never ran — the checkpoint without `--resume`, the protected-names list under `--no-name-gate` — which are never listed as passed. `checkpoint` is listed only after the real checks a resume makes (`open_checkpoint`: identity, the models of held passes, the write mode) have passed, and a checkpoint the resume would refuse fails the pre-flight (`ResumeRefused`, exit 2); `bundle contract`, the plan bounds of §3.4 — against the checkpoint's own outline for a resume — follows it. `removes` lists the files `--force` would delete first (item 13), and `confirmation` (`required`, `usd`, `calls`, `reason`) says whether the run will ask: always for a new run, and for a resume only when it buys beyond its run's agreement, with why. `--json` without `--dry-run` is refused; a real run's machine-readable form is the event stream.

**5. `outline --json` and `audit --json`.** The web module's first paid action is the outline review, and its only view of a re-audit was Rich. `outline` reports the blueprint's summary, the arcs with their part, the part split, the threads with the part they close in, and the spend; `audit` reports `verdict` (`clean`, `contradictions`, or `incomplete` when `--max-cost` stopped it), each chapter's major contradictions (`contradictions`), its minor ones (`minor_contradictions`, beside them, with a top-level count — never in the verdict or the exit code) and warnings, `skipped`, `not_audited`, the spend, and `gates` (`verdict`, `gates`, `not_checked`, `degraded`): the deterministic gates, re-run free under the bundle's recorded settings and reported, never stamped.

**6. Failures are JSON too.** A command that fails under `--json` prints `{"schema_version", "error", "detail", "exit_code"}` on stdout and still exits non-zero, so a caller never has to tell "no output" from "no answer". That includes a flag Click rejects before the command runs — a wrong type, an unknown option — which is a `UsageError` there and a `run.error` under `--log-json`; without either flag Click's own usage message is kept for the person reading it. It includes every other ending too (§10.1): Ctrl-C is `{"error": "KeyboardInterrupt", "exit_code": 130}`, an unexpected exception its class name with exit 1, and an unreadable `--premise-file` a `ConfigError`. Once a run has begun, an error object from `generate`, `outline` or `audit` also carries the spend fields.

**7. What the CLI refuses, it refuses everywhere.** A disabled backend (§4.8; none is, today), an unknown model and a mistyped effort are refused by `estimate` exactly as by `generate` — and an unknown model by `outline` and `audit` too, each with `--allow-unknown-model` — and so are a plan the contract cannot hold (§3.4), a config value of the wrong type or out of range (§3.5), and a downward `--arcs` range. A non-portable `-o` name (§5.3) is refused by both paid commands, dry runs included. `--resume` with no checkpoint is refused rather than quietly starting — and paying for — a new story without the confirmation (§11.2). A form that offered a choice the CLI would reject, or a resume button pointed at the wrong directory, would otherwise spend first and explain later.

**8. `schema --json`: the CLI describes itself.** Every command with its cost (`free`, `paid`, or `paid, free under --dry-run`) and every parameter — flags, type (`string`, `integer`, `number`, `boolean`, `path`, `choice`), choices, default, whether it is required or positional, and, on every command that reads `--config` (`estimate`, `outline`, `generate`), the config key it maps to — plus every key a `--config` file may carry, each with `read_by` (the commands that read it) and `alias_of` (for a key that is another name for one), the defaults (provider, model per pass, effort), the providers with any disabled one's reason, the known models and the effort levels. `config.read_by` lists the three commands. Every key is honoured; the `honoured: false` marking once carried by keys nothing read has nothing left to mark. It is built from the Click definitions and from the one flag-to-key table all three commands resolve through (`mnp_story.config.FLAG_KEYS`), so the web module's forms can offer every flag and setting the CLI has without a hand-copied list, and a flag added to the CLI reaches the form without a change to `mnp-web`. Plain `schema` prints the same facts for a person — each key's flag, `alias_of` and `read_by`, the defaults, the providers and the known models included.

**9. `outline --dry-run --json`.** The browser's first paid action is an outline, and every paid run there is reviewed before it is confirmed (§12.6), but only `generate` had a pre-flight: the review for the cheapest, most frequent run would have had no price, no checks and no list of what it writes — or would have had to compute them. `outline --dry-run` now runs every guard `outline` runs before its first call, plus the premise guard the bible pass would, and prices the run from the estimate module, in the shape of `generate`'s payload (`"command": "outline"` says which): the same `plan`, an `estimate` whose `low` and `high` differ only in `arcs`, `writes` (the checkpoint `.work/story_state.json` last), `ceiling`, `checks` (premise, output directory, config, arc range, duration, bundle contract, models, protected names, provider, effort, provider resolved, checkpoint, premise guard) and `not_checked` — with `repairs: null`, since an outline writes no prose, `replaces`, the files already in `-o` it would overwrite, since `outline` has no collision guard (`checkpoint_replaced` when one is a checkpoint), `removes: []`, and `confirmation.required` — `false` when this item was written, because `outline` asked for no confirmation, and `true` since every paid command asks (§11.2, item 16). A human rendering carries the same facts. `schema --json` now calls `outline` "paid, free under --dry-run".

**10. Where a run is, and what it has spent, as it goes.** The Run screen shows "chapter 3 of 10" and spend against the ceiling live, and could only have read the first out of `detail`, which is prose, and the second at pass boundaries — a chapter is three calls and ten minutes, the stretch a ceiling is most likely to be crossed in. `progress` now carries the position as fields, the parallel path reports each chapter as the sequential one does (it said "parallel" once and then nothing), and a `spend` event follows every billed call (`CostTracker.on_call`, whose listener is called one call at a time, so parallel workers never report a running total lower than one already sent). The position is where a chapter sits in the story, which is not progress under `--through-part`, on a resume or with parallel workers, so a chapter also carries `done` of `in_scope`, this invocation's own count; and the gates are reported for every part, a single one included, so a supervisor never finishes a run with that pass still "to come". The terminal's progress line carries the same running total.

**11. What a pre-flight says about the folder it writes into.** A review page states what a run will overwrite and what a resume starts from, and could otherwise have learned neither without reading story-side files. `generate --dry-run --json` now reports `replaces`, the files already in `-o` the run writes over — an earlier `outline`'s blueprint and arc outline, since the collision guard refuses only a finished bundle, and an unfinished run's checkpoint, which a run without `--resume` starts over on top of (`checkpoint_replaced`). On a resume it reports `checkpoint` — `chapters_written`, `spent_usd`, `calls`, whether it holds the `blueprint` and the `outline`, how many `chapter_plans`, what the run was `agreed` for (`scope`, `through_part`, `audit`, `max_cost`; null for a checkpoint written before agreements) and whether the ceiling is `ceiling_inherited` — and the `ceiling` carries `spent_usd`, because `--max-cost` counts the checkpoint's spend: after a run stopped at its ceiling, resuming at the same figure stops before the first chapter, and the projection, which compares `spent_usd` plus the remaining high end with the ceiling, says `over`. `writes` names each part folder the run writes — `part_01/` … through `--through-part`, then `story.json`; never a `part_NN` placeholder, which a review showed as it was — and `keeps` the written parts a resume leaves exactly as they are (gated by an earlier call, §10.4). Both dry runs echo `premise` as the process received it: every console script turns off Click's Windows argument expansion (`~`, `$VAR`, `%VAR%`, globs), which put an environment variable's value into the prompt and the bundle while the review and `argv.json` showed the literal text. The human rendering carries the same facts.

**12. A heartbeat.** A chapter's prose is one silent call of eight to ten minutes, and the stream said nothing between the `progress` before it and whatever came after: a supervisor could not tell a slow call from a hung one, and nothing said when a run would finish (NFR18). `generate` and `outline` now emit a `heartbeat` event at least every 60 s (§10.6), and so do `audit` and `regen-chapter`, — where the run is, how long the call in flight has been going, the spend, and a projected finish — and the Run screen draws it and warns of a stall past five minutes of silence.

**13. What a resume buys, and what `--force` deletes.** A review had no way to say that `generate --resume` would buy more than its run was confirmed for, or that `--force` would delete an earlier story's files. The dry run now reports `confirmation` and `removes` (item 4), prices a resume at what it adds (item 2's `remaining_only`), and `run.start` carries `ceiling_inherited`, `estimate_usd` and `removes` (`run.finish` then `removed`). A web confirmation carries what the review showed the run doing to its folder (`effects_digest`), and a folder changed since is reviewed again, never started on; a `/resume` with nothing to resume is refused unless asked for with `again`. A resume that buys no chapter is not therefore free: the dry run names the parts written but never recorded as gated, whose gate rounds it runs again (`pending_gates`: `parts`, `rewrites_left`, `up_to_usd`, not in the price), and the arcs whose reconciliation a later rewrite made stale (`stale_reconciliation`, priced under `reconcile`), and a review says "no paid call" only while there are neither.

**14. Which scene answers what.** The Edit screen's cut dialog could only warn in general that a cut might leave a promised answer citing a scene that is gone — which fails validation on thread closure and cannot be repaired on that screen — because which scene answers which thread is in `continuity.json`, the story side's record, which the web may not parse. `show --what closures` reports it: per bundle, or per part of a story root, each closed thread's `thread_id`, `label`, the `scene_id` it cites and the `chapter`, read from the record and never re-run, with a `problem` when the record does not parse. A later part's record is asked too, since its answers may cite an earlier part's scenes.

**15. Compaction and reconciliation, as they happen and as they are priced.** Two passes a run makes only sometimes — ledger compaction (§6.6) and, with parallel arcs, the reconciliation audit (§6.9) — are reported as `progress` stages `compaction` and `reconcile` (the table above), with `run.finish` carrying `compactions` and `reconciliation`. The Run screen shows a compaction as a note under the chapters, since it runs inside the chapter it serves, and the reconciliation as a pass of its own where it ran, between the chapters and the gates; a pass a run never made is not listed as "not run here". Neither is measured yet, so every estimate line carries `basis` — `measured`, `derived` (compaction, from token arithmetic) or `approximated` (reconciliation, at the measured audit call) — and the human renderings say which lines are unmeasured; `estimate` takes `--chapter-workers`, which moves the price, and `scope.chapter_workers` echoes it.

**16. A pre-flight for every paid command.** The review page of §12.6 is built from the CLI's own pre-flight, and `audit` had none — the web could start one only unpriced, confirmed on trust — while `regen-chapter` did not exist. Both now have `--dry-run --json`, in the shape of `generate`'s: `estimate` (the same `backend`, `model`, `models`, `effort`, `measured`, `scope`, `low`, `high`, `confirmation_uses`), `confirmation` (`required`, `usd`, `calls`, `reason`), `ceiling` (`max_cost`, `projection`, `compared_with`, `spent_usd` — 0 for both: neither counts a checkpoint's spend), `writes`, `keeps`, `replaces`, `removes`, `checkpoint_replaced`, `checkpoint_replaced_chapters`, `resume`, `checks` and `not_checked`, with `"command"` saying which. `audit --dry-run` adds `title`, `chapters` (the ones a call is bought for), `skipped` (nothing to audit them against), `gates` (as `audit --json` reports them), `repairs: null`, `checkpoint: null` and `writes: []` — an audit writes nothing. `regen-chapter --dry-run` adds `story` (the root), `chapter` (`chapter_id`, `title`, `arc_id`, `part`, `parts`, `index` of `total`, `scene_ids`, `words`, `slot`, every scene id the replacement may take in order, and `fingerprint`, the chapter as the checkpoint holds it — prose, record update and regenerations — hashed, which the web's effects digest carries so a review of a chapter another regeneration has replaced is reviewed again), `notes` as received, `replaces_edits` (a hand edit to the chapter itself, which the replacement replaces), `later_parts` (the written parts after it, checked afterwards), `rekeys_images` (scenes of the part's other chapters whose image hash a part written before looks existed re-keys, §8.3), `looks_selected` (characters whose looks the part carries only some of, chosen over its chapters, which the replacement may change), `gate_policy`, `plan`, `checkpoint` (as `generate --resume`'s pre-flight reports one), `repairs` (`max_regenerations`, its own allowance of 2, `priced_in`, and `worst_case_usd`/`worst_case_calls`, every repair taken — what `--max-cost`, checked against the price, does not stop) and `estimate.scope.compaction` (whether a compaction is due before its prompt, and priced). `outline`, `audit` and `regen-chapter` carry `pending_gates: null` and `stale_reconciliation: []` (item 13), so every pre-flight has one shape. Every paid command's `confirmation.required` is true whenever it would spend — `outline`'s too, since it now asks — and the web passes `--yes` for a run it admits that the CLI would ask about (§12.6). `schema --json` calls `audit` and `regen-chapter` "paid, free under --dry-run".

**17. What a checkpoint holds, read from the checkpoint.** The web may not parse `.work/story_state.json`, so the Library told an outline's own checkpoint from a later run's, and an unfinished run from a finished one, by comparing file times — and a copy that keeps no times (`cp -r`, a zip, some sync tools) mislabelled every folder at once. `show <folder> --what checkpoint --json` answers from the content: `{"schema_version": 2, "checkpoint": {…}}`, every key always present — `path`, `exists`, `readable`, `problem`; `state_version`, `updated_at`, `stage`; `kind` (`outline`, an outline's own, agreed for the blueprint and arc outline only; `prose`; or `unknown` for a checkpoint from before agreements) and `agreed` (`scope`, `through_part`, `audit`, `max_cost`); `holds` (`blueprint`, `title`, `outline`, `arcs`, `story_chapters`, `chapter_plans`, `chapters_written`, `held_passes`, `parts_gated`, `parts_delivered`, `force_cleanup`, `compactions`); `parts` (each `number`, `arcs`, `chapters`, `written`, `status` — `written`, `partial` or `planned` — `gated`, `delivered`, `agreed`); `spend`; `identity` (what the resume fingerprint compares) and `resume_flags` — the `generate` options a resume of it must be given, named as `schema --json` names them: `premise`, `duration`, `parts`, `chapter_length` (one that plans the recorded chapter count), `wpm`, `arcs`, `chapter_workers`, `through_part`, `no_audit`, `model`, `audit_model`; `models` per held pass and `write_mode`; `resume` — `as_agreed`, a resume within its agreement (`through_part`, `audit`, `work_left` counted as the run counts it, `buys_anything`, `needs_confirmation`, `reason` from `agreement_gap`), null for an outline's, and `next`, the step beyond (the prose after an outline, the next part after a `--through-part` run), null when there is none; `continuation` — `resume` (an unfinished run: work left in its agreement, a written part it would still gate or write, or a `--force` cleanup owed), `prose`, `part`, or null; `folder` — each written part's bundle compared with the checkpoint's chapters as a bundle carries them, and with what the checkpoint would write outside them — the title, the style block, each character and its looks (`present`, `matches_checkpoint`, false for either kind of edit, `edited_chapters`, `edited_fields`, `problem`), `consistent` (every part it records as delivered has a bundle that matches), `newer_than_bundles` (its own `updated_at` against the bundles' `generated_at`, times written inside the files), and `outline_files` (`story_bible.json` and `outline.json` beside it: `matches`, `differs`, `absent` or `unreadable`); `regenerated`, every `regen-chapter` it records; and `lock`, who is writing the story now — the writer lock's read-only probe (§5.4): `path`, `held`, `pid`, `command`, `since`, `this_process` — whether or not a checkpoint exists. No checkpoint is `exists: false`, not an error. The dry runs of `generate`, `outline` and `regen-chapter` carry the same `lock`, and their human renderings, like this one's, a `writing` line naming the holder. The human rendering carries the same facts. The web reads it for every label that depends on a checkpoint — the Library, Story, New story and Run screens (`mnp_web.checkpoints`) — and fills a continuation's form from `resume_flags`; nothing there compares file times.

**18. Which backend can be used, and what it bills.** The New story form offers the billing choice explicitly (§12.6), and could otherwise have judged a backend only by finding a key in the server's own environment — wrong both ways: the `anthropic` backend may take `ANTHROPIC_AUTH_TOKEN` or an `ant auth login` profile, a key is no use without the SDK, and `claude_cli` never uses a key at all (§3.1). `mnp-story providers --json` answers it, free and with no network call, by building each registered backend exactly as a run does (`claude_cli` and `antigravity_cli` find their binaries; `anthropic` imports the SDK and resolves credentials, sending nothing): `{"schema_version", "default", "providers": [{"name", "label", "bills", "billing", "default", "enabled", "ready", "detail", "credentials"}]}`, `billing` being `login` (a CLI billed to the plan it is signed in with: `claude_cli`, `antigravity_cli`) or `per_token` (`anthropic`), the default first, `detail` in the module's own words (`mnp_story.providers.llm.readiness`) and never an exception's text, which for a profile that will not load can carry the path of the file holding it; `credentials` is a sentence saying what the backend does with the other billing path's credentials when they are in `.env` or the environment (`claude_cli`'s built from `claude_cli.WITHHELD`, so it names exactly what the child is denied), or null; the web shows it, with a fixed note only for an answer that lacks it. `claude_cli`'s `ready` means the CLI was found; whether it is logged in is known only at the first call (§4.8); a `claude.cmd` whose path or temp folder holds a cmd.exe metacharacter is not ready (§4.8). The plain rendering carries the same facts; `schema --json` calls the command `free`.

Each `--json` payload carries a `schema_version` — currently 2, bumped when `estimate`'s single figure became `low`/`high` and `show` began wrapping — and each is the whole of stdout: written with `json.dumps` rather than Rich, which highlights, wraps to the terminal width, and emits ANSI when it believes it is talking to a terminal — all three fatal to a parser, and all three invisible until a human runs the command to see what it produces. Human and JSON renderings are built from the same facts, so neither can quietly carry less than the other.

None of these is web-specific. Each also serves a shell script, which is the test of whether it belongs in the CLI at all.

### 12.8 Package layout

```
packages/mnp-web/
  mnp_web/
    app.py              # FastAPI application factory
    runs.py             # supervisor: spawn, stream, reap, stop
    jobs.py             # SQLite job index — thin, see §12.4
    events.py           # the run's event file: tail, parse, SSE
    storycli.py         # the free `--json` commands, run and read
    commands.py         # a request checked against `schema --json`, then argv
    launch.py           # §12.6: pre-flight, ceiling, confirmation, submit
    forms.py            # the New story form, generated from `schema --json`
    reviews.py          # reviews awaiting confirmation, one-time tokens
    progress.py         # a run's event file → progress by pass, spend, warnings
    presets.py          # `--config` presets: editor, CLI check, storage, pinned copies
    library.py          # discover and summarise bundles under the stories root
    checkpoints.py      # `show --what checkpoint`, read and applied to labels (§12.7 item 17)
    outcomes.py         # what a regen-chapter or audit run reported, from its run.finish
    reports.py          # quality_report.json → prose a person can act on
    edits.py            # the Edit screen's reads and writes: a scene's text or cast, a
                        # scene added or cut, a chapter's title and cliffhanger, the
                        # ids a scene added may not take, the fingerprint, the
                        # validated copies in .work/edits/
    views.py            # template filters, URLs, the transcript reader
    programs.py         # where mnp-story and mnp-produce are, and whether they run
    cli.py              # the console script: `mnp-web serve`
    routes/             stories.py runs.py (JSON, under /api)  library.py story.py new.py
                        run_screens.py presets.py edit.py rework.py (Regenerate this
                        chapter, Re-run the audit) produce.py (review and start a
                        production) settings.py (narration, images, video)
    templates/          Jinja2, HTMX-driven partials
    static/             app.css, vendored htmx + SSE extension, run.js (the live Run screen),
                        edit.js (a save the server did not answer, said on its card)
    settings.py         # pydantic-settings; binds host, root, limits
  deps: fastapi, uvicorn, jinja2, sse-starlette, pydantic-settings, python-multipart, psutil, pyyaml, mnp-core
```

Console script: `mnp-web serve --host 127.0.0.1 --port 8080 --stories-root stories/`.

### 12.9 Testing

Same rule as everywhere else: **offline**. The web tests never start a real run. The supervisor is tested against a stub child process that emits a recorded progress stream, which is exactly what makes requirement 1 of §12.7 worth having — a stable event contract is testable, and parsed Rich output is not. Route tests use FastAPI's `TestClient` against fixture bundles. A hardening pass enumerates every route — through the included routers, which `app.routes` alone does not list — and holds each to §12.6: every method that is not a read refused from another site and, with a password configured, without it, with nothing changed; no GET that changes anything in the stories root or the workspace; the anti-framing headers on every answer; every path parameter refused for traversal, links out, drive and UNC paths and Windows device names; and no planted secret on any page or in any answer. A route, or a kind of path parameter, the pass does not know how to exercise fails it until it does; so does a mount it does not know, whose routes it walks into; and every state-changing route is shown reached from the module's own pages, so a refusal counted above is the guard's and not a path the pass got wrong. Request sizes are held there too: a body past the limit is `413` before it is parsed, an over-long path a `4xx`, and a long unbroken token on a page is rendered in linear time. The boundary contract is enforced by `import-linter`, not by a test, and both run in `bash scripts/check.sh`, locally; there is no CI.

---

## 13. Non-Functional Requirements

| ID | Requirement |
| --- | --- |
| NFR1 | A three-hour video completes in under 8 hours wall clock end to end on an 8-core workstation at default concurrency; a four-hour video in under 11 hours. *Status: not yet measurable — `mnp-produce` is not built. Stage 1 alone is now ~2 h 48 min for a three-hour story and ~3 h 45 min for four on the default configuration (§6.9), against the 35–50 minutes this budget assumed, which leaves production about 5 and 7 hours.* |
| NFR2 | Peak RSS under 3 GB in either program. Assembly streams; no stage holds all scenes, frames, or narration in memory at once. |
| NFR3 | Peak disk for a four-hour production stays under 60 GB with `chapters.cleanup_scene_clips` on, and the run aborts up front when free space is insufficient. |
| NFR4 | No secret appears in stdout, any log, `config.resolved.yaml`, or any output artifact. |
| NFR5 | Adding an image provider requires one module plus one registry line. |
| NFR6 | Cross-platform: `pathlib` everywhere, no shell interpolation, FFmpeg invoked as an argv list, never `shell=True`. |
| NFR7 | Ctrl-C leaves state consistent and resumable; in-flight `*.part` files are cleaned. Worst-case loss is one chapter's bookkeeping. |
| NFR8 | Unit coverage ≥70% on non-provider modules; providers covered by recorded-fixture tests. |
| NFR9 | `mnp-story` installs and runs with no media dependencies and no FFmpeg on the machine. |
| NFR10 | `mnp-produce` completes a run with all LLM SDKs uninstalled and no LLM API key present. The production half must have no path that calls a language model. |
| NFR11 | No import crosses between `mnp-story` and `mnp-produce` in either direction, enforced by `import-linter` in `bash scripts/check.sh`, run locally before a commit (there is no CI). |
| NFR12 | A story bundle is portable: generated on one machine and produced on another, with no absolute paths inside the bundle and no dependency on the generating machine's config. |
| NFR13 | Every billable call returns structured usage (§4.8); running cost is always derivable from state files without re-querying a provider. |
| NFR14 | Stage 1 cost for a four-hour story stays under $8 with prompt caching enabled. *Status: waived for the default configuration. Every pass runs on Opus 5.5 at effort `high` through `claude_cli` because it is the first configuration to pass every gate on a real run; measured on it, `mnp-story estimate --duration 4h` quotes ~$42 (a 3 h story ~$31), and `claude_cli` pays Claude Code's ~24,700-token system prompt as fresh cache creation on every call, which alone approaches $8 at Sonnet rates (Appendix C). The $8 target was projected for the `anthropic` backend as first written; rebuilt (§4.8), it is still unmeasured, and `estimate` derives it at 0.85× the CLI's cost — about $36 for four hours on the defaults, which does not meet the target either.* |
| NFR15 | No single LLM call exceeds `llm.max_output_tokens` (8,000); chapter size is bounded so prose quality does not degrade as story length grows. *Status: the first half is not met and is waived for the default; the second is met another way. `claude_cli` accepts no output cap (the provider discards `max_output_tokens`), there is no `llm.max_output_tokens` key (§3.2), and at effort `high` most of a chapter call's output is reasoning — an 8,000-token cap truncates a chapter, which is why the rebuilt `anthropic` backend asks for 64,000 (128,000 at `xhigh` and `max`, §4.8). Chapter size is bounded by the plan instead: at most 72 scenes asked of a chapter and a draft held to its scene ceiling (§3.4, §6.5), with the chapter's JSON under 10k tokens.* |
| NFR16 | The `[qa]` extra is genuinely optional: without it the pipeline runs end to end with conditioning intact and only scoring disabled. No `torch` import at module scope on the default path. |
| NFR17 | The CLIP model loads at most once per run and is released before assembly begins. |
| NFR18 | Progress is observable: no stage goes longer than 5 minutes without a heartbeat carrying completion count and projected finish. *Status: met for `mnp-story` — `generate`, `outline`, `audit` and `regen-chapter` emit a `heartbeat` event at least every 60 s with the position and a projected finish (§10.6), and the web module flags a run silent for more than five minutes as possibly stalled. Not yet built for `mnp-produce`.* |
| NFR19 | Progress and completion are machine-readable: under `--log-json`, every event a supervising process needs — stage transitions, per-pass progress, warnings, terminal outcome — appears in the stream as structured records. No consumer has to parse formatted terminal output (§12.7). |
| NFR20 | `mnp-web` imports `mnp-core` and neither half, enforced by `import-linter` in `bash scripts/check.sh` (§12.3). It must complete a Stage 1 run with `mnp-produce` uninstalled, and serve the library and produce screens with `mnp-story` uninstalled. *Status: met — tested in a fresh interpreter in which neither half can be imported, neither console script can be found and no process may start: the Library, Produce and Story screens are served, and say what is missing.* |
| NFR21 | Closing the browser never stops a run, and no run started from the web module is unreproducible from a shell: `argv.json` records exactly what was invoked (§5.5). |

### 13.1 Resource model

Per hour of finished video, approximately:

| Resource | Per hour | Four-hour run |
| --- | --- | --- |
| Scenes / images | 240 | 960 |
| TTS characters | 54,000 | 216,000 |
| Scene clip MP4s | 2.9 GB | 11.5 GB (pruned per chapter) |
| Chapter MP4s | 1.2 GB | 4.9 GB |
| Final merged MP4 | 1.2 GB | 4.9 GB |
| Images + audio | 0.5 GB | 2.0 GB |
| **Peak disk with pruning** | | **~14 GB** |
| **Peak disk with `--keep-work`** | | **~45 GB** |

Story bundles are text. A measured one-hour part (five chapters) is 0.3–0.4 MB with its `continuity.json` keeping only the phrases counted twice or more (§6.6), and a part grows by roughly 65 KB a chapter, so a four-hour part is about 1.5 MB. The checkpoint beside it (`.work/story_state.json`, §5.4), which keeps the whole phrase table, is about 1 MB after ten chapters and is not needed to produce.

---

## 14. Testing & Acceptance

### 14.1 Test layers

**Unit** — duration model including title cards and crossfades (§3.4), scene-id allocation and suffixing, slug generation, config precedence and namespace rejection, Ken Burns expressions per mode, concat manifest construction for both manifests, SRT timing with title-card offset, frame alignment, canonical-JSON hashing stability under reformatting, secret redaction, range parsing, loudnorm pass-2 argument construction from a pass-1 fixture.

**Story-engine unit** — every §6.8 gate against fixture scripts with known defects: a repeated 5-gram, a tier regression, a thread closed in the plan but never resolved in prose, a missing cliffhanger, uniform scene lengths, an over-long chapter. Each must be detected and produce the correct action under each `on_gate_failure` mode. Plus **convergence**: a fixture that fails a soft gate on every round must stop at `max_gate_rounds`, degrade to `pass_with_warnings`, and never exceed `max_total_regenerations`; a fixture failing a structural gate must fail the run even after the budget is spent.

**Ledger unit** — a dead character never receives a state change; tier never decreases; nothing is pruned from the record, and every fact reaches the prompt while under budget; a recorded injury survives a chapter that does not mention it; `status: closed` without a valid `resolved_by_scene_id` is rejected.

**Originality unit** — the premise guard against a blocked premise and against a pure-trope premise (the false-positive case matters as much as the true-positive one); the name gate against romanisation, spacing, hyphenation, and diacritic variants of the same entry, and against a generic word appearing inside a protected phrase (must not match); allowlist precedence; each `overlap_type` branch of the audit handler with a stubbed auditor.

**Character-system unit** — tier demotion from actual scene counts, and promotion by share of scenes within the caps — never past a cap, never the protagonist, a full tier entered only by displacing a member seen less than half as often — on the story side (§8.2); looks introduced by the ledger, derived ids, computed scene maps and the four-look selection — never ahead, optimal, stable across parts (§8.3); `mnp-produce` never rewriting tier; variant activation by chapter, including a bundle whose scene selects a not-yet-active variant being refused at load; reference selection and weight reduction; the QA decision table under each `on_fail`. Scoring against a stub embedder — no test downloads a model.

**Provider (fixtures)** — recorded responses via `httpx.MockTransport`: happy path, 429-then-success, 500 exhausting retries, 401, TTS quota exhausted mid-run, `remaining_quota_chars()` returning `None`, truncated audio, non-16:9 image, blank image, malformed JSON then successful repair, dangling character reference, and a provider declaring no reference support while `ip_adapter` is configured (must raise `ConfigError` before any paid call).

**Media integration** — a 2-chapter × 3-scene fixture with checked-in tiny JPEGs and one-second MP3s, through real FFmpeg. Asserts §9.7 on both chapters and the merge, including the multi-timestamp spot check, exactly one audio stream, and that the two concat manifests are distinct files with distinct contents.

**Boundary and contract** — the tests that keep §4's split real:

- `import-linter` layers contract, run by `bash scripts/check.sh` (NFR11).
- A golden bundle fixture; `mnp-produce` must consume it with every LLM SDK uninstalled, no LLM key present, and no `claude` executable reachable — a subprocess to one refused, as the fresh-interpreter test of NFR20 refuses `Popen` — since the default story backend needs neither an SDK nor a key (NFR10).
- Schema round-trip: every field `mnp-produce` reads is present in the published `script.json` schema or in `bundle.json`'s `BundleManifest` (§4.5). A production code path reaching outside the contract — in particular for `story_bible.json` — is a test failure, not a runtime surprise.
- `bundle_version` newer than the reader raises `BundleError` rather than partially parsing.
- Tamper detection: edit one narration line without re-validating; `mnp-produce run` refuses on the content check (§4.5). Copy an unedited bundle with `cp -r`; it is accepted.
- **Hash granularity:** edit one narration line, re-validate, resume — exactly one MP3 and one clip regenerate, image count unchanged.
- **Scene insertion:** insert `0097a`, re-validate, resume — one audio, one image, one clip, one chapter re-render; every other scene's assets untouched by mtime.
- Determinism: produce the same bundle into two projects; the image seeds and reference sheets are identical.
- Portability (NFR12): generate under one absolute path, move the directory, produce from the new location.

**Scale (synthetic)** — a 500-scene run with all providers stubbed and one-frame assets, asserting NFR2, NFR7 (kill and resume at a chapter boundary), bounded state-file write amplification, and no O(n²) behaviour in manifest or ledger handling. The only practical way to catch scale regressions without spending $50 per test.

**Web module (§12.9)** — offline, and never starting a real run. The supervisor is driven by a stub child that replays a recorded `--log-json` stream, which is the whole point of NFR19: a stable event contract is testable and parsed terminal output is not. Covered: a child that exits non-zero surfaces its stderr rather than a blank failure; a child killed mid-run is recorded `interrupted` and offers `--resume` rather than taking it; a server restart with a live pid does not orphan or double-adopt the process; SSE reconnection backfills from `events.jsonl` without duplicating events; an output path escaping `stories_root` is rejected; a non-loopback `host` without authentication aborts at startup. Route tests use `TestClient` against fixture bundles.

**Dependency-absence** — the suite re-run without the `[qa]` extra (NFR16); a `mnp-story`-only install with no FFmpeg on `PATH` (NFR9); the web module served with each half uninstalled in turn (NFR20).

**End-to-end (manual, gated)** — live-API run behind `RUN_LIVE_TESTS=1`, never part of the offline suite `scripts/check.sh` runs.

**There is no CI.** Every layer above that is automated runs locally, in `bash scripts/check.sh` — ruff (lint and format check), import-linter and the offline pytest suite — which is what to run before a commit; nothing runs it for you.

### 14.2 Acceptance criteria

**Install and run**

1. `pip install -e packages/mnp-core -e packages/mnp-story` then `mnp-story estimate` succeeds on a machine with no FFmpeg.
2. `pip install -e packages/mnp-core -e "packages/mnp-produce[qa]"` then `mnp-produce validate` passes with only `.env` filled in.
3. `mnp-story generate --premise "..." --duration 3h -o stories/x/` produces a complete bundle; `mnp-produce run --story stories/x/` produces `final_video.mp4` plus `chapters/*.mp4`.

**Output**

4. Final merged duration within ±7% of the requested duration, with title cards and crossfades accounted for (G2).
5. 1920×1080, 30 fps, H.264 + AAC, exactly one audio stream; plays in VLC, Chrome, and YouTube Studio without a re-encode warning.
6. Decoding one second at ten evenly spaced timestamps across the merged file succeeds everywhere, including the final second.
7. Integrated loudness within ±1 LUFS of −14 and true peak at or below −1.5 dBTP, on the merged file **and** each chapter independently.
8. Every scene shows smooth camera motion with no stepping or jitter at 100% zoom.

**Story quality**

9. `story_bible.json` contains a populated `hook` that is concrete and specific, and contains **no** scripted ending (§6.2).
10. Protagonist tier is non-decreasing across all chapters, strictly increases at least once per arc, and ends at the `tier_end` of the last arc in scope — the outline's final `tier_end` for the last part or a single-part story, the part's own last arc for an earlier part — verified from the record's per-chapter tier series (`chapter_tiers` in `continuity.json`, §6.6) and agreeing with each chapter's `tier_at_chapter` (G4).
11. Every `thread_registry` entry is closed by its `must_close_by_arc` **with a `resolved_by_scene_id` that exists in the narration** (G3).
12. Within each part's narration (each bundle; the full narration of a single-part story), no 5-gram appears more than three times, and the repetition ratio is below 1.5% wherever the part holds the 5,000 5-grams it is judged from (G5).
13. Zero occurrences of any entry in `banned_phrases.txt`.
14. Every chapter but the story's last — a non-final part's last chapter included — has a non-empty cliffhanger, and chapter 1 scene 1 (the story's first chapter, never a later part's) opens on the bible's hook: the most gripping, specific image or question, within the normal 25–50-word scene band of §6.5. The hook's quality, not a word limit, is the criterion — a hook cut short to fit a count is worse than a full one that grips. It is asked of the prompt (§6.5); no gate checks it, so the read-through of criterion 27 judges it.
15. `quality_report.json` reports zero unresolved major contradictions.
16. A fixture that fails a soft gate every round terminates at `max_gate_rounds`, emits `pass_with_warnings`, and never exceeds `max_total_regenerations`.

**Originality**

17. `mnp-story generate --premise "recap of <listed title>"` aborts with `ConfigError` and makes zero outbound API calls, verified by a blocking mock transport.
18. No proper noun in the assembled script matches the protected-names list under normalised comparison.
19. `originality_report.json` has `overlap_type` of `none` or `tropes_only`; a seeded fixture bible with `specific_expression` fails the run rather than proceeding.
20. A pure-trope premise passes every originality layer without a warning — the gate must not block the genre it exists to serve.
21. No example, fixture, prompt template, or default config value in the repository contains a character, place, artefact, or organisation name from an existing published work. This is a **manual check**, not an automated one: there is no CI, the packaged `protected_names.txt` ships empty (criterion 21 itself forbids it to hold the names), and the populated list lives in the gitignored `protected_names.local.txt`, so the repository holds nothing a scan could run against. Before a commit, search the tracked files for every entry of your local list (`git grep -i -F -f config/protected_names.local.txt`, after stripping comments and type prefixes) and expect nothing.

**Character consistency**

22. `03_images/_characters/` contains one sheet set per character per variant, plus a self-sufficient `manifest.json`.
23. Mean consistency per principal character at or above threshold, with no more than 10% of their scenes below it (G6).
24. Scenes are scored against the **active variant**, verifiable in `run.json`; a post-variant scene is not scored against v1.
25. `regen-character --characters <id> --variant v2` regenerates only that variant's sheets, and a following `--resume` regenerates only scenes from `from_chapter` onward.

**Human review — the authoritative gates**

26. A reviewer reading the full `transcript.txt` finds no continuity error: no dead character acting, no unexplained location jump, no contradicted world rule. The audit pass is a proxy for this.
27. A reviewer watching the first, middle, and last chapters finds each independently comprehensible and ending on a hook that would plausibly retain a viewer.
28. A reviewer shown a principal's reference sheet and ten stills sampled across the full runtime identifies the same character in at least nine.

**Scale and operations**

29. Killing `mnp-produce` during chapter 8 of 15 and resuming completes without regenerating chapters 1–7, verified by unchanged mtimes.
30. Deleting one scene's MP3 and resuming regenerates exactly that file.
31. `--max-cost 10` on a production estimated at $51 stops at a chapter boundary with `BudgetExceededError`, exit 9, and a resumable project.
32. A TTS quota shortfall is detected before the first synthesis call, not after 400 scenes.
33. Insufficient free disk aborts at startup with the required figure.
34. `--dry-run` makes zero outbound requests, verified by a blocking mock transport.
35. `grep` for each secret across all artifacts of both programs returns nothing.
36. `--chapters-only` produces 15 standalone chapter files and no merged file.
37. With the `[qa]` extra uninstalled, the run completes, the summary states QA was skipped, and conditioning is still applied.

---

## 15. Risks & Mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| **Story drifts or contradicts itself over 36,000 words** | Critical | Trajectory pinned by the arc outline before any prose (§6.3); structured ledger in every prompt (§6.6); adversarial per-chapter audit with regeneration (§6.7); human read-through as criterion 26 |
| **Prose repetition makes the output obviously machine-written** | Critical | Deterministic n-gram and banned-phrase gates with bounded regeneration (§6.8); `phrase_usage` tracked in the ledger and fed forward as a ban list |
| **Stakes plateau and viewers drop off** | High | Machine-checkable escalation ladder from the power system's ordered tiers; per-arc stakes validated before a single chapter is written (§6.3); gate 1 checks plan against prose |
| **A thread is declared closed in the plan but never resolved in the prose** | High | Closure evidence comes from the ledger extraction that reads the generated text, requiring a `resolved_by_scene_id` (§6.6, §6.8 gate 2) |
| **Gate-driven regeneration loops and burns money** | High | Hard bounds: `max_gate_rounds` and `max_total_regenerations`, shared with contradiction regeneration; soft gates degrade to `pass_with_warnings` (§6.8) |
| **Cost surprise — a run costs $72, a mistake costs it twice** | High | The §4.2 boundary itself; `outline` (~$0.58) and `generate` (~$31 for 3 h, measured) review points, the second continuing the first so the approved outline is the one written; estimates quoted from a measured run, never a clean one; a resume confirmed for anything beyond what its run agreed to (§10.4); `--max-cost` hard stops, checked before every planning pass and every chapter, with an explicit split in `mnp run`; `regen-character` review gate |
| **TTS quota exhausted mid-run** | High | Quota checked before the first call and at every chapter boundary; clean stop at a boundary, resumable (§7.3) |
| **TTS context fields turn out to be billed** | Medium | Cost model flags the assumption; implementation measures it on first run and logs the result; `--no-tts-context` escape hatch (§7.1) |
| **A seven-hour production fails at hour six** | High | Chapter-level checkpointing, split state files, on-disk revalidation on resume, per-chapter failure isolation (§10.3, §10.4) |
| **Disk exhaustion mid-render** | High | Up-front pre-check with 20% headroom; per-chapter scene-clip pruning; `DiskSpaceError` carrying the required figure |
| **Hand-editing the script invalidates everything** | High — would kill the review workflow | Per-artifact hashes over canonical JSON; scene ids never reassigned (§5.3); insertion uses letter suffixes; tested by criteria in §14.1 |
| Character appearance legitimately changes and breaks identity or QA | High | Appearance variants sharing the character seed; QA scored against the active variant (§8.3) |
| A bad reference sheet poisons 400 scenes | High | Stricter 3a validation with single-subject check; 3a failure aborts rather than degrading quietly; `regen-character` review gate |
| Conditioning silently not applied | High — green log, broken video | Capability flag raising `ConfigError` rather than a silent drop; `refs_applied` recorded per scene; `prompt_only` as an A/B control |
| A/V drift across 960 concatenations | High | Every clip frame-aligned; stream-copy concat with asserted-identical parameters; per-chapter and cumulative duration assertions; multi-timestamp decode check (§9.7) |
| Chapter-to-chapter loudness jumps in the merged file | Medium | One global measurement applied uniformly (§9.4); per-chapter loudness asserted independently |
| Four hours of identical Ken Burns motion is numbing | Medium | `alternate` default, per-scene drift vectors, emphasis-driven zoom variation, chapter title cards for structure |
| Ledger grows until it dominates prompt cost | Medium | Token budget: the record is rendered whole under it; above it, or past forty items of a list, the oldest are compacted into merged lines — a cached view keyed by what it covers, never the record (§6.6) — and only where no compaction covers them is the prompt cut to the newest that fit, with a warning. A merged line is a summary, and a detail it leaves out is no longer in the prompt |
| Arc-parallel generation weakens cross-arc continuity | Medium | Off by default (`--chapter-workers 1`); documented trade-off. The reconciliation audit (§6.9) checks each arc's record against the arcs before it once all are written and rewrites a chapter that contradicts them, but it reads the record, not the prose, and repairs after the fact what a sequential run never writes |
| Image provider NSFW filter blanks combat scenes | Medium | Flat-colour detection triggers retry with a softened prompt; tuned negative prompt; falls back to §10.3 |
| `[qa]` extra drags in multi-GB torch | Medium | Optional extra, lazy import, no-op shim, dependency-absence test run |
| CLIP cosine is a weak proxy on stylised art | Medium | Threshold documented as calibratable; distribution reported by `validate`; blind review (criterion 28) is authoritative |
| **Generated story reproduces a memorised copyrighted work** | High (legal) | Four layers in §6.2.1, two of them deterministic and free; structurally, no code path ingests a source text. Residual risk remains: criterion 26's read-through is the last line, and the operator is responsible for what they publish |
| A blocklist cannot anticipate every memorised work | Medium (legal) | Operator-maintained list expected to grow; the LLM audit covers works absent from it; tropes deliberately not flagged so the gate stays usable rather than switched off |
| MoviePy churn breaking the fallback backend | Low | FFmpeg is primary; MoviePy pinned behind an extra and covered by integration tests |
| **A browser makes spending easy** | High | The CLI's friction is partly load-bearing: fifteen flags and a confirmation prompt are a speed bump in front of $80. §12.6 replaces it deliberately rather than removing it — mandatory `max_cost`, no `--yes` equivalent, estimate shown on the confirmation, loopback-only by default |
| The web module becomes where the logic lives | Medium | §12.3 forbids importing either half, so there is no gradual path to it: a computation duplicated in `mnp-web` is visible as duplication, not as a convenient import. Enforced by `import-linter` (NFR20) |
| A supervised child outlives or is orphaned by the server | Medium | The job index records pid and status; a restart adopts nothing it cannot verify and marks the rest `interrupted`, offering `--resume` rather than taking it (§12.4). Runs are checkpointed, so the worst case is one chapter |
| The web module drifts from the CLI it wraps | Medium | It only sees what the CLI prints (§12.7), so drift cannot become two behaviours — but it reads that output tolerantly, to serve older `mnp-story` builds, so a renamed or missing field shows as missing content or a quietly absent guard (an effects line, an outcome panel), not as an error. Forms and option checks are generated from `schema --json`, and the free commands' views are tested against the real CLI; not every field the web reads — the event stream's among them — is, so a contract test over those is the remaining mitigation. NFR21 keeps every web-started run reproducible from a shell via `argv.json` |

---

## 16. Roadmap

Ordered by expected value, not commitment.

| Horizon | Feature |
| --- | --- |
| Next | Word-level caption timing via forced alignment (`whisperx`) for styled animated subtitles |
| Next | Multi-voice narration: a distinct voice for dialogue lines inside the narration |
| Next | Prompt-pack iteration harness — generate N bibles from one premise against varied system prompts and score them, since prompt quality dominates story quality |
| Later | YouTube Data API upload: merged video plus the chapter series as a playlist, markers and thumbnails from `metadata.json` |
| Later | Series mode: a persistent cast library and story bible reused across bundles, so season 2 matches season 1 |
| Later | Retention-aware pacing: shorter scenes and tighter cliffhangers in opening chapters, where drop-off is steepest |
| Eventually | Character LoRA training from approved reference sheets — stronger identity than IP-Adapter for a cast reused across many hours |
| Eventually | 9:16 vertical cut-downs auto-extracted from the highest-emphasis beats, for Shorts |
| Eventually | Face-region scoring instead of whole-image CLIP cosine, removing the wide-shot penalty (§8.6) |
| Eventually | Per-scene and per-character regeneration from the web module's story screen (§12.5), which the CLI can already do by hand |

Background music is intentionally absent. Re-adding it is a product decision, not deferred work — the pipeline delivers a finished narration track an operator can score downstream.

---

## Appendix A — JSON Schema (abridged) for `script.json`

The complete contract between `mnp-story` and `mnp-produce`. Anything `mnp-produce` needs must appear here.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "LongFormStoryScript",
  "type": "object",
  "required": ["bundle_id", "title", "plan", "style", "characters", "chapters"],
  "additionalProperties": false,
  "properties": {
    "schema_version": { "type": "integer", "const": 1, "default": 1 },
    "bundle_id": { "type": "string", "minLength": 3, "maxLength": 80 },
    "title":     { "type": "string", "minLength": 10, "maxLength": 100 },
    "premise":   { "type": ["string", "null"], "maxLength": 500,
                   "description": "Provenance only; production must not depend on it." },

    "plan": {
      "type": "object",
      "required": ["target_duration_s", "words_per_minute", "chapter_count",
                   "total_scenes", "total_words", "estimated_narration_s",
                   "estimated_final_s"],
      "additionalProperties": false,
      "properties": {
        "target_duration_s":     { "type": "integer", "minimum": 600, "maximum": 21600 },
        "words_per_minute":      { "type": "integer", "minimum": 100, "maximum": 200 },
        "chapter_count":         { "type": "integer", "minimum": 2,   "maximum": 40 },
        "total_scenes":          { "type": "integer", "minimum": 20,  "maximum": 2000 },
        "total_words":           { "type": "integer", "minimum": 1 },
        "estimated_narration_s": { "type": "number",  "minimum": 1 },
        "assembly_overhead_s":   { "type": "number",  "default": 0 },
        "estimated_final_s":     { "type": "number",  "minimum": 60 }
      }
    },

    "style": {
      "type": "object",
      "required": ["visual_identity"],
      "additionalProperties": false,
      "description": "Everything mnp-produce needs about look and voice. Exists so that no production code path reads story_bible.json.",
      "properties": {
        "visual_identity": { "type": "string", "minLength": 10, "maxLength": 700 },
        "genre_tags":      { "type": "array", "items": { "type": "string" },
                             "maxItems": 8, "default": [],
                             "description": "Reserved: mnp-story writes [] and no prompt reads it." },
        "narration_voice": { "type": ["string", "null"], "maxLength": 800,
                             "description": "Informational: helps the operator pick a TTS voice." }
      }
    },

    "characters": {
      "type": "array", "minItems": 1, "maxItems": 60,
      "items": {
        "type": "object",
        "required": ["character_id", "name", "tier", "appearance", "identity_cue"],
        "additionalProperties": false,
        "properties": {
          "character_id": { "type": "string", "pattern": "^[a-z][a-z0-9_]{0,31}$" },
          "name":         { "type": "string", "minLength": 2, "maxLength": 120 },
          "tier":         { "enum": ["principal", "recurring", "minor"] },
          "role":         { "enum": ["protagonist", "ally", "rival",
                                     "antagonist", "supporting", null] },
          "appearance":   { "type": "string", "minLength": 20,  "maxLength": 900 },
          "identity_cue": { "type": "string", "minLength": 3,   "maxLength": 250 },
          "variants": {
            "type": "array", "maxItems": 4, "default": [],
            "description": "At most four of the character's looks, ids story-wide in first-appearance order; v1 the base look from ch_01 when carried (§8.3).",
            "items": {
              "type": "object",
              "required": ["variant_id", "from_chapter", "appearance"],
              "additionalProperties": false,
              "properties": {
                "variant_id":       { "type": "string", "pattern": "^v[0-9]{1,2}$" },
                "from_chapter":     { "type": "string", "pattern": "^ch_[0-9]{2,3}$" },
                "appearance_delta": { "type": ["string", "null"], "maxLength": 200 },
                "appearance":       { "type": "string", "minLength": 20,
                                      "maxLength": 900 },
                "identity_cue":     { "type": ["string", "null"], "minLength": 3,
                                      "maxLength": 250 }
              }
            }
          }
        }
      }
    },

    "chapters": {
      "type": "array", "minItems": 2, "maxItems": 40,
      "items": {
        "type": "object",
        "required": ["chapter_id", "title", "scenes"],
        "additionalProperties": false,
        "properties": {
          "chapter_id":  { "type": "string", "pattern": "^ch_[0-9]{2,3}$" },
          "arc_id":      { "type": ["string", "null"], "pattern": "^arc_[0-9]{1,2}$" },
          "title":       { "type": "string", "minLength": 3, "maxLength": 200 },
          "cliffhanger": { "type": ["string", "null"], "maxLength": 400 },
          "scenes": {
            "type": "array", "minItems": 5, "maxItems": 120,
            "items": {
              "type": "object",
              "required": ["scene_id", "narration", "image_prompt"],
              "additionalProperties": false,
              "properties": {
                "scene_id":     { "type": "string", "pattern": "^[0-9]{4}[a-z]?$" },
                "narration":    { "type": "string", "minLength": 10, "maxLength": 600 },
                "image_prompt": { "type": "string", "minLength": 20, "maxLength": 500 },
                "characters_in_scene": {
                  "type": "array", "maxItems": 4, "default": [],
                  "items": { "type": "string", "pattern": "^[a-z][a-z0-9_]{0,31}$" }
                },
                "character_variants": {
                  "type": "object", "default": {},
                  "description": "The look each character in the scene is drawn in. Computed by mnp-story, never asked of a model (§8.3).",
                  "additionalProperties": { "type": "string",
                                            "pattern": "^v[0-9]{1,2}$" }
                },
                "beat_index":      { "type": "integer", "minimum": 0, "default": 0 },
                "duration_hint_s": { "type": ["number", "null"], "minimum": 0.5,
                                     "maximum": 60,
                                     "description": "Reserved: mnp-story never writes it and no rule reads it; a clip is timed from its measured audio (§9.2)." },
                "emphasis": { "enum": ["hook", "build", "climax", "resolution", null] }
              }
            }
          }
        }
      }
    }
  }
}
```

The model is `mnp_core.models.script.Script`, the one definition of the contract; this schema transcribes its fields and bounds. Every object refuses unknown keys, and strings are stripped of surrounding whitespace before their bounds are checked. A key with a `default`, or one that may be `null`, may be absent: `mnp-story` omits a null one. The word and narration floors are deliberately `1`: scale is pinned by `target_duration_s` and `total_scenes`, and whether the words project to the runtime is the duration gate's question, not the schema's.

Enforced by Pydantic validators rather than JSON Schema, and as fatal as a bound: unique `character_id`s, and unique `variant_id`s within a character; unique `chapter_id`s in ascending order; globally unique `scene_id`s (unique, **not** contiguous — §5.3); referential integrity between `characters_in_scene` and `characters[].character_id`, and a `character_variants` key only for a character in `characters_in_scene`, naming one of that character's `variants`; variant activation against `from_chapter` — a scene may not select a variant that begins in a later chapter, so a bundle that does is refused at load (§11.3); and `plan.chapter_count` and `plan.total_scenes` equal to the chapters and scenes present. The stylistic targets — words per scene, pacing, repetition — and the escalation and thread-closure invariants are not the contract's: they are the deterministic gates of §6.8, which `generate` and `validate` run over `outline.json`, `continuity.json` and the `.work` plans, none of which `script.json` carries.

## Appendix B — Reference FFmpeg commands

**Probe audio duration**
```bash
ffprobe -v error -show_entries format=duration -of csv=p=0 \
  02_audio/ch_03/scene_0097.mp3
```

**Per-scene Ken Burns render (zoom in; 14.2 s → 426 frames at 30 fps)**
```bash
ffmpeg -y -loop 1 -i 03_images/ch_03/scene_0097.jpg \
       -i 02_audio/ch_03/scene_0097.mp3 \
  -filter_complex "\
[0:v]scale=5760:-2:flags=lanczos,\
zoompan=z='min(1+(0.18*on/(426-1)),1.18)':\
x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=426:s=1920x1080:fps=30,\
setsar=1,format=yuv420p[v];\
[1:a]adelay=120|120,aresample=48000,aformat=channel_layouts=stereo,\
apad=pad_dur=0.35[a]" \
  -map "[v]" -map "[a]" -t 14.2 \
  -c:v libx264 -preset medium -crf 21 -pix_fmt yuv420p -r 30 \
  -c:a aac -b:a 192k -ar 48000 -shortest -movflags +faststart \
  05_work/ch_03/scene_0097.mp4
```

**Chapter title card (3.5 s over a darkened chapter still)**
```bash
ffmpeg -y -loop 1 -t 3.5 -i 03_images/ch_03/scene_0101.jpg \
       -f lavfi -t 3.5 -i anullsrc=channel_layout=stereo:sample_rate=48000 \
  -filter_complex "\
[0:v]scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,\
eq=brightness=-0.35,\
drawtext=fontfile=assets/fonts/title.ttf:text='CHAPTER 3':\
fontsize=54:fontcolor=white@0.85:x=(w-tw)/2:y=h/2-90,\
drawtext=fontfile=assets/fonts/title.ttf:text='The Sealing Gate Raid':\
fontsize=86:fontcolor=white:x=(w-tw)/2:y=h/2,\
fade=t=in:st=0:d=0.5,fade=t=out:st=3.0:d=0.5,setsar=1,format=yuv420p[v]" \
  -map "[v]" -map 1:a \
  -c:v libx264 -preset medium -crf 21 -pix_fmt yuv420p -r 30 \
  -c:a aac -b:a 192k -ar 48000 05_work/ch_03/title.mp4
```

**Title card + scenes → chapter (stream copy)**
```bash
ffmpeg -y -f concat -safe 0 -i 05_work/ch_03/scene_concat.txt -c copy \
  05_work/ch_03.mp4
```

**Global loudness measurement across all chapters (audio only)**
```bash
# chapter_audio_concat.txt lists the PRE-loudness renders: 05_work/ch_NN.mp4
ffmpeg -y -f concat -safe 0 -i 05_work/chapter_audio_concat.txt \
  -vn -c:a pcm_s16le 05_work/all_audio.wav
ffmpeg -hide_banner -i 05_work/all_audio.wav \
  -af "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json" \
  -f null - 2> 05_work/loudnorm_pass1.log
```

**Apply the same measured correction to each chapter (video stream-copied)**
```bash
ffmpeg -y -i 05_work/ch_03.mp4 \
  -af "loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=-19.4:measured_TP=-3.1:\
measured_LRA=7.2:measured_thresh=-29.8:offset=0.3:linear=true" \
  -map 0:v -map 0:a -c:v copy -c:a aac -b:a 192k -ar 48000 \
  -movflags +faststart 04_output/chapters/ch_03_the_sealing_gate_raid.mp4
```

**Merge chapters into the final video**
```bash
# final_merge.txt lists the POST-loudness chapters: 04_output/chapters/*.mp4
ffmpeg -y -f concat -safe 0 -i 05_work/final_merge.txt -c copy \
  -movflags +faststart 04_output/final_video.mp4
```

**Verify the merged file decodes across its whole length**
```bash
for t in 0 1080 2160 3240 4320 5400 6480 7560 8640 10680; do
  ffmpeg -v error -ss "$t" -i 04_output/final_video.mp4 -t 1 -f null - \
    || echo "DECODE FAILURE at ${t}s"
done
ffprobe -v error -select_streams a -show_entries stream=index,codec_name \
  -of csv=p=0 04_output/final_video.mp4
```

## Appendix C — Cost, time, and disk model

Indicative only. No pricing file is read: `mnp-story`'s rates are in code — the `anthropic` backend's per-model `PRICES` table, which is the bill (§4.8), and `estimate`'s measured and derived per-pass tables (`MEASURED_USD`, `DERIVED_USD`, §6.9) — and `mnp-produce`'s are not built. Assumes a 5-principal / 9-recurring cast with two variants, `scenes_per_image: 1`, and prompt caching on.

### Cost

| Component | 2 h | 3 h | 4 h |
| --- | --- | --- | --- |
| Bible + arc/chapter outline | $0.60 | $0.70 | $0.80 |
| Originality audit | $0.10 | $0.10 | $0.10 |
| Chapter generation (cached) | $1.40 | $2.10 | $2.80 |
| Ledger + consistency audit | $0.70 | $1.05 | $1.40 |
| Bounded regeneration (≈15%) | $0.40 | $0.60 | $0.75 |
| Ledger compaction (§6.6; 1 / 3 / 6 calls, derived) | $0.24 | $0.72 | $1.44 |
| Reconciliation audit (§6.9; `--chapter-workers` above 1 only) | $0.28 an arc after the first | same | same |
| **`mnp-story` subtotal** (without reconciliation) | **$3.44** | **$5.27** | **$7.29** |
| TTS (108k / 162k / 216k chars @ ~$0.20/1k) | $21.60 | $32.40 | $43.20 |
| Reference sheets (~21 images) | $0.53 | $0.53 | $0.53 |
| Scene images (480 / 720 / 960 @ ~$0.025) | $12.00 | $18.00 | $24.00 |
| QA retries (capped at 15%) | $1.80 | $2.70 | $3.60 |
| **`mnp-produce` subtotal** | **$35.93** | **$53.63** | **$71.33** |
| **Total** | **~$39** | **~$59** | **~$78** |

The two passes added since are priced as `estimate` prices them on the default `claude_cli` backend, and neither is measured — compaction has made one live call, a list compaction in an unfinished 3 h run, at $0.30 against the derived $0.24, which is one call and not a measure; reconciliation has never run live: ledger compaction from token arithmetic (Opus 5.5 list rates, the measured average call's input side, ~6,000 output tokens: $0.24 and about 60 s a call), its count from the live run that crossed the record's budget after chapter nine and a compaction bringing it back to 70% of it — due about every third chapter after — and whose protagonist's `knows` passed the forty a prompt shows in chapter eight, a list compacted about every fourth chapter after, one call when both fall due at once; and the reconciliation audit at the measured per-chapter audit call. `--json` marks each such line with its `basis`.

TTS dominates at roughly 55% of spend, and the figure assumes context fields are unbilled — verify per §7.1 before relying on it. Two levers move the total materially: a better per-character TTS rate, and `--image-provider comfyui` against a local GPU, which removes the image lines and leaves roughly $25 / $35 / $47.

**The story-engine figures are a pre-measurement projection for the `anthropic` backend as first written** (§4.8, §11.2). They are not what a run costs today on either backend: the rebuilt `anthropic` backend has not been measured, and `estimate` derives it from the `claude_cli` measurements at 0.85× the cost and 0.95× the time. The default `claude_cli` backend adds Claude Code's own ~24,700-token system prompt to every call, and a fresh `claude -p` invocation pays full cache *creation* each time. Measured: $0.0356 per haiku call fresh, versus $0.0033 with `--resume`. Across the ~56 calls a three-hour story makes, that overhead is roughly $5–8 — comparable to the entire Stage 1 budget. For `claude_cli`, quote the measured figures `mnp-story estimate` prints (about $31 for a three-hour story on the defaults; USAGE §8), never the `mnp-story` subtotal above.

`--scenes-per-image 2` halves scene-image cost — about $12 on a four-hour run — and cuts roughly 40 minutes, at the cost of a more static feel.

### Wall clock (8-core workstation, default concurrency)

| Stage | 3 h video | Notes |
| --- | --- | --- |
| `mnp-story` | ~2 h 48 min | Sequential by design; ~15 chapter calls plus ledger and audit, and three ledger compactions. Measured basis on the default Opus 5.5 at effort `high` (§6.9), compaction's three minutes derived; first projected at 35–50 min |
| TTS | 1.5–2 h | 720 calls at 4 workers |
| Character sheets | 4–8 min | ~21 images |
| Scene images | 2.5–3.5 h | 720 images at 4 workers; the long pole |
| Assembly | 1–1.5 h | 720 encodes, 15 concats, loudness, merge |
| **Total** | **~8–10 h** | Production 5–7 h of it, projected (not built). `--parallel-stages` overlaps TTS with images, saving 1–1.5 h |

### Disk

| | 2 h | 3 h | 4 h |
| --- | --- | --- | --- |
| Peak with per-chapter pruning | ~8 GB | ~11 GB | ~14 GB |
| Peak with `--keep-work` | ~23 GB | ~34 GB | ~45 GB |
| Final deliverables (merged + chapters) | 4.9 GB | 7.3 GB | 9.8 GB |

The merged file and the chapter set together duplicate the full runtime on disk. `--no-merge`, or deleting the chapters after merging, reclaims half.
