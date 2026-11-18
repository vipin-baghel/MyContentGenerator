# MyContentGenerator

Turns motivational quotes into upload-ready Instagram posts (images) and
reels (9:16 video, always under a minute). Sibling of MyManhuaGenerator:
same split, same operator, same machine.

**[prd.md](prd.md) is the specification.** When code and PRD disagree, that
is a bug in one of them — say which, do not silently pick a side.
**[USAGE.md](USAGE.md) is the operator guide.** Keep it in step with the CLI.

## Commands

```bash
.venv/Scripts/python.exe -m pytest              # offline; ~1 min (one test renders a real reel with FFmpeg)
.venv/Scripts/python.exe -m ruff check .        # lint
.venv/Scripts/python.exe -m ruff format .       # format
bash scripts/check.sh                           # ruff + format check + import boundaries + pytest
```

There is no CI. `bash scripts/check.sh` is the check, run before a commit.
Every text file is LF.

## The invariants

1. **`mcg_content` and `mcg_produce` never import each other** (`.importlinter`).
   They communicate only through `pieces/<id>/piece.json`
   (`mcg_core.models.piece`). Anything production needs goes in that contract.
   `mcg-content` runs with no FFmpeg/ComfyUI/Kokoro; `mcg-produce` runs with no
   `claude`/`agy`. Shared code (layout, gates, text rules) lives in `mcg_core`.
   `mcg_web` imports `mcg_core` and neither half: every action is a CLI run as a
   subprocess (`mcg_web.jobs`), so each is reproducible from a terminal. Its
   pages never write; the only write it makes itself is an operator's edit to a
   piece's words (never the quote), followed by `mcg-content gates`.
2. **A locked quote is never reworded.** After `provide` or `select`, the
   LLM never writes the quote: `plan` inserts it, split at clause boundaries
   by `mcg_core.text.split_clauses`, which never changes a word. The verbatim
   gate (`mcg_core.gates.verbatim`) holds every slot to it; nothing "repairs"
   a failed verbatim gate by asking a model. Upper-case styling applies to
   hooks and CTAs only, never the quote.
3. **C:\AI is used in place.** ComfyUI (`C:\AI\comfyui\ComfyUI_windows_portable`)
   and Kokoro (`C:\AI\kokoro`) are shared with MyManhuaGenerator. Never copy,
   move, rename, delete or update anything there. Images come back over the
   websocket (`SaveImageWebsocket`), so nothing lands in ComfyUI's `output/`;
   the managed server logs to `.mcg/comfyui.log`. A ComfyUI this project did
   not start is never stopped. Adding *new* model files is allowed only
   through an explicit operator command (`models add`, PRD 2.4, not built).
4. **Reels are always under 60 s** (`config.REEL_HARD_CAP_S` = 59). Planned
   with 4 s headroom; at render time over-length tightens, then speeds the
   voice by at most +0.1, then fails. Never export a reel of 60 s or more.
5. **Text is drawn by Pillow, never by the diffusion model.** The renderer
   uses the same `mcg_core.layout` lines the text_fit gate measured.

## Layout

```
packages/mcg-core/      config, text rules, layout, gates, styles, history, models (batch, piece), infra (ported)
packages/mcg-content/   Stage 1: providers/llm (claude_cli, antigravity_cli — ported), sourcing, plan, CLI
packages/mcg-produce/   Stages 2–4: comfyui (server, client, workflows/), images, tts, typography,
                        post, kenburns, reel, export, runner, doctor, CLI
packages/mcg-web/       operator UI (FastAPI + Jinja): library, jobs (subprocess supervisor), app (routes)
tests/                  offline; FakeProvider / FakeRenderer / FakeVoice stand in for the real tools
```

Ported from MyManhuaGenerator (copied, not imported): the LLM backends, the
`infra` modules, the ComfyUI managed server, Ken Burns. Both LLM backends
are login-billed CLIs; there is no per-token backend here.

## Facts measured on this machine (RTX 3050 Laptop, 4 GB)

- Z-Image Turbo, ~1 MP: ~25 s/image warm, ~90 s for a run's first image,
  ~55 s for the managed ComfyUI to start. No `--lowvram`.
- `am_michael` at speed 0.95: 148 wpm (`content.reel.words_per_minute` 145).
- A 25 s reel renders in ~40 s once images and voice exist. Keep text
  layers on the `yuva420p` + `loop` filter path: the naive RGBA overlay
  costs 6x.
- agy 1.4.4 refuses `--effort` beside its model ids, which carry the effort
  (`gemini-3.8-flash-medium`); `mcg_content.llm.resolved_model` maps it.

Run the UI: `.venv/Scripts/mcg-web.exe serve` → http://127.0.0.1:8090.

## Not built yet

`mcg-produce models list/add/verify` (PRD 2.4), music bed, word-level
captions, carousel polish.
