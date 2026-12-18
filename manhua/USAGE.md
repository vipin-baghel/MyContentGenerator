> Historical Manhua reference imported with the engine. For current installation, shared settings and launch commands see the [unified usage guide](../USAGE.md).

# Using `mnp-story`

How to take a one-line premise and get a story worth spending $50 of production on.

This covers Stage 1 — the part that writes the story — and, in §13, what
`mnp-produce` (voice, art, assembly) can do so far: it narrates, illustrates
(free placeholder cards, or Replicate, fal.ai or your own ComfyUI — none of the
three yet run live), renders and merges a story, with optional burned-in captions
and AI motion clips. `mnp-web`, the local web UI specified in
[prd.md §12](prd.md), can now start an outline or a full story from a form (each
reviewed and confirmed before anything is spent), buy the prose of an outline you
have read or the next part of a story, follow a run live, stop and resume it, keep
`--config` presets, read what the runs wrote, edit a scene's text, regenerate a
chapter and re-run the consistency audit — see §11, "`mnp-web`". It cannot
produce a story yet. This guide stays a
terminal guide: the screens drive exactly these commands, so nothing here becomes
a legacy path, and everything the browser does can be done from a shell.

**The one habit that matters:** run `outline` first, read it, and reroll until the
blueprint is good. It costs about **$0.58 and 2 minutes**. The prose of a 3h story
costs about **$31 and 2¾ hours**. Almost every bad story is visible in the outline,
and the outline is about 50× cheaper to throw away. When it reads well,
`generate --resume` into the same folder writes the story from the very outline you
read, and shows the price of the prose before it spends anything.

---

## 1. Setup

### Install

```bash
.venv/Scripts/python.exe -m pip install -e packages/mnp-core -e packages/mnp-story
```

That puts `mnp-story` on the path. Everything below assumes
`.venv/Scripts/mnp-story` (or just `mnp-story` with the venv activated). Without
installing, every command also works as:

```bash
PYTHONPATH="packages/mnp-core/src;packages/mnp-story/src" \
  .venv/Scripts/python.exe -m mnp_story.cli ...
```

Check it works — this makes no API calls and costs nothing:

```bash
mnp-story estimate --duration 3h
```

`estimate` builds no backend, so it does not check the program the default
backend runs. That is the Claude Code CLI, which must be installed, logged in and
recent enough for the model (`claude update`); `mnp-story providers` checks that
it is found, also for free (§1, "Choose a backend").

### Populate the protected-names list

The packaged `protected_names.txt` **ships empty on purpose** — the repo may not
contain franchise names — and `mnp-story` refuses to start with an empty one. An
empty list is a disabled gate that still reads like protection, which is worse
than no gate.

So write your list to `config/protected_names.local.txt`, which is gitignored and
found automatically:

```text
title: Some Published Series
character: Some Protagonist Name
place: Some Signature Location
```

Put in the titles, protagonists, and signature proper nouns of the published works
you actually risk colliding with in your niche — one per line. Save it as UTF-8; a
byte-order mark is ignored, here and in the allowlist and banned-phrases lists.

List each name once: hyphenation and spacing variants match it ("Tae-mun",
"Taemun" and "Tae Mun" are one entry), though a one-letter piece is never joined
(`F-rank` is not `Frank`). Besides the cast and power-system names, the
blueprint's prose — setting, rules, hook, logline, the cost of power and the
cast's descriptions — is searched too, so a protected place named there rerolls
the blueprint.

Nothing scans this repository for those names automatically — there is no CI, and
your list is gitignored — so if you change code, prompts or fixtures, search the
tracked files for your list's entries yourself before committing.

When you pass no `--protected-names`, the list is looked for in this order:

1. `$MNP_PROTECTED_NAMES` — works from `.env` too;
2. `config/protected_names.local.txt`, beside your working directory or the package;
3. the packaged `config/protected_names.txt`.

An empty file does not shadow a populated one further down. A path you pass
explicitly is used exactly as given and never falls back — if it is missing, the
command stops (exit 2) rather than quietly using a different list. The same holds
for `--banned-phrases` and a preset's `quality.banned_phrases_file`, in every
command that reads them, `--dry-run` included. Which commands read a key is its
`read_by` in `mnp-story schema --json`: `quality.banned_phrases_file` is read by
`generate` alone, and a preset's `originality.protected_names_file` by `outline`
and `generate` — so `estimate --config p.yaml` (and, for the banned-phrases file,
`outline --dry-run --config p.yaml`) passes a preset naming a missing file that
`generate` then refuses.

`generate`, `outline` and `regen-chapter` refuse to start with no list (unless
`--no-name-gate`), each one's `--dry-run` too — so a web server with no
`--protected-names` and no list its children can find refuses every
regeneration. `validate` does not: it
runs without the name gate, reports it as **not checked**, and the verdict drops
to `pass_with_warnings`, never `pass` — as it does for `generate --no-name-gate`,
which says so on its console (`not checked`) and in `run.finish.not_checked`.

Names match as whole words, and trailing punctuation or a possessive does not hide
one (`Name.`, `Name's`); an entry that itself holds a possessive (`The Warden's
Ember Codex`) matches as written. In running text — narration, image prompts,
cliffhangers — a **one-word** entry matches only where it is written with a
capital, as a name is, so a character entry that is also an ordinary word no
longer hits the lowercase noun ("slick with weed."); it still hits the name at
the start of a sentence, a rare false positive that costs a warning. Entries of
several words, titles, the premise and blueprint names match in any case. Do not
allowlist a one-word entry to silence the noun: that clears the name too.

**Never add genre vocabulary.** "hunter", "gate", "dungeon", "guild", "system",
"rank", "tower", "monarch" are the furniture of the genre, not protected
expression. Adding them makes the gate fire on every viable story, and a gate that
always fires gets switched off.

To run without one — deliberately, for a throwaway draft:

```bash
mnp-story generate -p "..." --no-name-gate
```

False positives go in `protected_names.allowlist.txt` rather than getting deleted
from the main list. The allowlist applies everywhere the list does: the blueprint
check, the chapter plans, and the gate over the finished script.

A protected name in a chapter plan's title or cliffhanger is repaired at the
chapter outline, before any prose: both are copied into the script word for word,
and no prose rewrite can change either. If the name survives that one repair the
run stops there (exit 5), checkpointed — allowlist the entry if it is a false
positive, then `--resume`.

### Choose a backend

| | `claude_cli` (default) | `antigravity_cli` | `anthropic` |
| --- | --- | --- | --- |
| Setup | the Claude Code CLI, installed, logged in and current; `CLAUDE_BINARY` if it is not on `PATH` | the Antigravity CLI (`agy`), installed and signed in; `ANTIGRAVITY_BINARY` if it is not on `PATH` | `pip install 'mnp-story[anthropic]'` and `ANTHROPIC_API_KEY` (or `ant auth login`) |
| Default model | Opus 5.5 at effort `high` | `gemini-3.8-flash-high` | Opus 5.5 at effort `high` |
| 3h story | ~$31, ~2h 48m (measured basis) | priced as `claude_cli` (never measured; agy reports no cost) | ~$27, ~2h 40m (derived, never measured) |
| Good for | everything, today | running on an Antigravity plan; not yet proven on a whole story | trying the Claude API directly; not yet proven on a whole story |
| Bills | your Claude Code login (plan or account), never an API key | your Antigravity login, never a Gemini or Google API key | per token, to your Anthropic API credentials |

**Each run uses exactly one billing path.** `claude_cli` always bills your Claude
Code login, never an API key: an `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or
`ANTHROPIC_BASE_URL` in `.env` or the environment is withheld from the `claude`
process, and the run logs one notice naming it. Claude Code's own routing
settings (`CLAUDE_CODE_USE_BEDROCK`, `_USE_VERTEX`, `_USE_GATEWAY`, proxies) are
passed through, and only the variables of a Claude Code session the run was
started from are dropped, so a run started inside one behaves like one from a
plain shell. Each call runs from an empty temporary folder with no MCP servers,
no built-in tools and no saved session, so nothing of this repository or your
own Claude Code setup reaches the story prompt. To bill the key, pass `--provider
anthropic`. If the CLI is not logged in, the run stops (exit 4) and tells you to
run `claude` and log in, or to use `--provider anthropic`. The web's New story
form asks which, every time (§11).

To see which backends this machine can use, and what each bills — free, no
network, each built exactly as a run builds it:

```bash
mnp-story providers          # --json for a program
```

`claude_cli` shows ready once the `claude` CLI is found; whether it is logged in
is known only at the first call. Either Claude Code's own `claude.exe` or an npm
install's `claude.cmd` works — `CLAUDE_BINARY` points at one that is not on
`PATH`. If a `.cmd` ever cannot take a call's command line (cmd.exe stops at
8,191 characters; the longest a pass builds is about 4,400), the run refuses
before spending anything and asks you to point `CLAUDE_BINARY` at the native
`claude.exe` (Claude Code's installer puts it in `~/.local/bin`). A `.cmd` whose
own path, or the temp folder's, holds a character cmd.exe acts on (`% ^ & | < >
!`) is refused already by the dry run and shown not ready by `mnp-story
providers`.

Every pass runs on **Claude Opus 5.5 at effort `high`** by default — the first
configuration to pass every gate on a real run (§8).

The CLI backend pays for Claude Code's own ~24,700-token system prompt on every
call, and a fresh invocation pays full cache *creation* each time. The `anthropic`
backend calls the Claude API directly and carries none of it. It is opt-in —
`--provider anthropic` on the command line, or `llm.provider: anthropic` in a
preset — and it has **not been measured on a live run**: `estimate` and the dry
run price it from the `claude_cli` measurements (0.85× the cost, 0.95× the time),
flag the figure as a rough guide, and report `"measured": false` in JSON. Quote a
`claude_cli` figure when the number matters.

It needs the SDK, which the default install leaves out:

```bash
pip install 'mnp-story[anthropic]'
```

and credentials: `ANTHROPIC_API_KEY` in `.env` (copy `.env.example` and fill it
in) or the environment, or a profile from `ant auth login`, which the SDK finds by
itself.

```ini
ANTHROPIC_API_KEY=sk-ant-...
```

Without either, every command that would call it — `generate`, `outline`,
`audit`, `regen-chapter`, and each one's `--dry-run` — stops with exit 2 and says
which is missing, before anything is spent (`estimate` builds nothing, so it
prices it regardless). The API reports tokens, not dollars, so this backend
prices each call from its own table: a model it has no price for (allowed only
by `--allow-unknown-model`) would book every call at $0, and so is refused under
any `--max-cost`, dry run included — with no ceiling it may run, each call
counted as one of unknown cost. A call cut off mid-reply (`--timeout`, a dropped
connection) is booked at the prompt it had sent, a floor, and still counted as
one of unknown cost, and the rest of its price is assumed against the ceiling
(§6). It
takes `--effort` exactly as `claude_cli` does, and pins `high` when you name none:
the API's own default on Opus 5.5 is `medium`, which is not what the estimates
were measured at. `--timeout` bounds each whole call, and is a hard deadline: a
reply that stalls, or only sends keep-alive pings, is cut off at it (time the
machine spent asleep counts). The default 900 s suits `high`, and `xhigh` wants
`--timeout 1800`. An account out of credit is exit 10. The web's environment
panel and New story form ask `mnp-story providers`, so a login profile shows as
ready there too.

**`antigravity_cli`** (`--provider antigravity_cli`, or `llm.provider:
antigravity_cli` in a preset) shells out to the Antigravity CLI, `agy`, and bills
the plan its login is on. Like `claude_cli` it needs no key and no SDK, and it
never uses one: `GEMINI_API_KEY` and `GOOGLE_API_KEY` are withheld from the `agy`
process, with one notice naming whichever is set. Each call runs in an empty
temporary folder as a custom agent written there for that call, with none of
agy's own tools and none of its system prompt — only the one tool that returns
the structured reply — and the prompt goes to agy on stdin, so no chapter's
prompt ever meets a command-line limit.

Every pass defaults to **`gemini-3.8-flash-high`** on it (the thinking level is
part of the model id; `--effort` is passed through only when you name one).
`--model` takes any model `agy models` lists — `claude-sonnet-4-6`,
`claude-opus-4-6-thinking`, `gpt-oss-120b-medium` and the other Gemini levels are
known; anything else needs `--allow-unknown-model`. agy reports each call's
tokens but **not its cost**, so `mnp-story` cannot know what a run spent on it:
every call is counted as one of unknown cost, and `--max-cost` assumes each
stage's measured `claude_cli` price for it (§6) — a ceiling still stops the run,
on an assumed figure. `estimate` and the dry runs price it at the `claude_cli`
figures and say `"measured": false`. No whole story has been written on it yet.
If agy is missing, `mnp-story providers` says so and every paid command's dry
run refuses (exit 2); a login it refuses is exit 4, with what to do.

To check it against the real API — one small call on Opus 5.5 at effort `low`,
about a cent:

```bash
RUN_LIVE_TESTS=1 .venv/Scripts/python.exe -m pytest tests/test_llm_live.py -k claude_api -s
```

Without `-k claude_api` the file makes one call per backend: a Claude Code CLI
call on Haiku as well (about four cents), which fails where the `claude` CLI is
not installed.

`.env` is read from the working directory or up to four folders above it at
startup — no further, so a parent project's secrets are never picked up. A real
environment variable always wins over the file, and a missing file is not an error —
the default backend needs no key at all.

---

## 2. The workflow

```text
estimate  →  outline  →  [read + reroll]  →  generate --resume  →  [read]  →  validate
  free        $0.58          repeat         ~$31 more (3h),       the         free
                                            asks first            real
                                                                  review
```

`generate --resume` into the outline's folder keeps the blueprint and arc outline
you read and buys everything after them: the chapter plans and the prose. A plain
`generate` (no outline first) buys all of it, ~$31 for 3h.

### Step 1 — `estimate`: decide the shape

```bash
mnp-story estimate --duration 3h
```

```text
target             3h 00m 00s
narration          2h 58m 11s
assembly overhead  +109s  (padding + title cards, less crossfades)
projected final    3h 00m 00s

chapters           15
scenes             720  (48/chapter)
words              26,728  (1,782/chapter)
```

Note the overhead is **positive**: assembly pads every scene and adds a title card
per chapter, and that outweighs what crossfades give back. The narration is
therefore planned *shorter* than the target.

| `--duration` | chapters | scenes | words |
| --- | --- | --- | --- |
| `2h` | 10 | 480 | 17,818 |
| `3h` | 15 | 720 | 26,728 |
| `4h` | 20 | 960 | 35,637 |

`--chapter-length` (default `12m`) changes how that splits. Shorter chapters mean
more cliffhangers and more upload units; longer ones mean fewer, heavier episodes.

`estimate` prices the run as well, and takes every flag that moves the price with
the meaning `generate` gives it: `--parts`, `--through-part`, `--arcs`,
`--no-audit`, `--no-originality-audit`, `--model`, `--audit-model`, `--effort`,
`--provider`, `--allow-unknown-model` and `--chapter-workers` (above 1 adds the
reconciliation audit, §6) — and `--config`, the preset `generate`
reads, so a preset's price is its own. So it quotes the run you are about to buy —
`--duration 3h --parts 3 --through-part 1` is ~$32 for part one's prose, not the
~$94 of the whole story — and refuses what `generate` would refuse (an unknown
model, a mistyped effort, a disabled backend, a value out of range). The arc
count is a range the outline picks from; the low end is shown, and the high end
too when it moves the rounded figure, because that is the one `generate`'s spend
prompt quotes.

**Some plans are refused before any call** — by `estimate`, both dry runs,
`generate` and `outline` alike (exit 2, `this plan cannot be delivered as
bundles: ...`), because a bundle could not hold what the model would be asked
for, and finding out after the prose is bought is the expensive way:

- `--wpm` outside 100–200;
- a chapter asked for more than 72 scenes — `--chapter-length` above 18m at 150
  wpm, or 13m at 200;
- a part that can reach more than 40 chapters once the arc outline takes its 25%
  latitude (`--duration 6h --chapter-length 11m` is refused), or more than 2,000
  scenes (`--duration 6h --wpm 200`);
- a whole story over 96 chapters (next section).

`--arcs` must run upward from at least 1 (`5-8`, or `6`), as `story.arcs` in a
preset must; `8-5` or `0-3` is refused (exit 2), not quietly clamped, and so is
`5-`, which is half a range, not `5-5`. An upward range is still fitted to the
chapter budget.

A value of the wrong type or out of range — in a flag or a preset — is refused
the same way, naming it: `--max-gate-rounds: Input should be less than or equal to
5 (got 99)`, or `story.parts: Input should be a valid integer (got '3')` for a
quoted number in a file. A preset giving a setting under both its names
(`story.target_duration_s` and `story.duration`) is refused only when they mean
different things: `7200` and `2h` agree.

### Longer stories, told in parts

A single video has a practical ceiling — `--duration` is capped at 6h. To go
beyond it, tell one story across several videos:

```bash
mnp-story generate -p "..." --duration 3h --parts 3 -o stories/tidecaller/
```

That is **one 9-hour story delivered as three 3-hour videos**, not three
separate stories. `--duration` is the length of one part; `--parts` says how many.

| | per part | whole story |
| --- | --- | --- |
| `--duration 3h --parts 3` | 3h, 15 chapters, 26,728 words | 9h, 45 chapters, 80,184 words |
| `--duration 4h --parts 2` | 4h, 20 chapters, 35,637 words | 8h, 40 chapters, 71,274 words |

**How long a story can be.** An arc outline holds at most 12 arcs of 8 chapters, so
a whole story is at most 96 chapters: 3h parts stop at 6 parts, 4h at 4, 6h at 3,
and `--parts` is at most 12. The refusal names the most parts that fit. Each
part's split is held to what one bundle holds (2–40 chapters, 2,000 scenes); an
outline that splits outside that is repaired before any prose is bought.

**What keeps the quality intact across the split:**

- **The blueprint and arc outline are generated once, for the whole story.** The
  trajectory is planned end to end before any prose exists, exactly as it is for
  a single part.
- **Cuts land on arc boundaries, never mid-arc.** An arc payoff is a designed act
  break; a chapter count running out is not. Chapter counts per part therefore
  come out slightly uneven, which is the right trade.
- **Continuity runs through everything.** One continuity ledger, one scene-id
  sequence, one cast. Part 2 chapter 1 is written against the record part 1
  produced, exactly as chapter 16 would be in a single long story.
- **Every part but the last ends on a cliffhanger.** The "no hook needed" rule
  applies only to the story's final chapter, so each video pulls into the next.
- **Thread closure is judged on what is owed by now.** A question the outline
  holds until part 3 is not a failure in part 1 — `quality_report.json` records
  it as `deferred_to_a_later_part`.
- **Every part must answer at least one question.** A part that closes nothing is
  three hours of setup, so the outline validator rejects it and the prompt asks
  for the spread up front. Repairing it costs $0.23; discovering it after the
  prose costs the prose.
- **Each part's `continuity.json` is the record as that part left it**, not the
  finished story's. Otherwise part 1 ships with part 3's answers in it, and
  `validate` would see its open questions already closed and pass a structural
  gate it should fail.

Each part is a **complete bundle**, so production is one run per part and never
learns that parts exist:

```text
stories/tidecaller/
├── story.json        ← index: which part holds which arcs
├── part_01/          ← a complete bundle, exactly as §9 describes
├── part_02/
└── part_03/
```

```bash
mnp-produce run --story stories/tidecaller/part_01/
```

`validate` takes either a single part or the story root, in which case it checks
every part in order and exits non-zero if any of them fails:

```bash
mnp-story validate stories/tidecaller/          # all three parts
mnp-story validate stories/tidecaller/part_02/  # just one
```

`bundle.json` carries `part.number`, `part.of`, and a shared `part.story_id`, and
that — never a folder's name — is what makes a folder a part: `validate`, `show`
and `mnp-web`'s Library all find a story's parts by it, so a part in a renamed
folder is still found. A copy of a part left inside the story folder (Explorer's
`part_01 - Copy`, a `backup_part_01`) claims the same part, and `validate` refuses
the story (exit 12, naming both folders) until the copy is moved out, rather than
guess which is real; a single video or another story's bundle parked there is left
alone and listed (`note`, or `ignored` under `--json`), and a part `story.json`
lists as written that no bundle claims is named too (`missing_parts`). Every part
is checked before any is re-stamped, so a failure in part two leaves part one as
it was; and a scene id found in two parts is refused, as a duplicate within one
part always was.

### Buying one part at a time

Prose is nearly the whole bill, so you rarely want to pay for nine hours of it
before reading three. `--through-part` plans the entire story and writes only
up to the part you name:

```bash
# plans all 3 parts, writes part 1 only
mnp-story generate -p "..." --duration 3h --parts 3 --through-part 1 -o stories/x/

# read stories/x/part_01/transcript.txt, then:
mnp-story generate -p "..." --duration 3h --parts 3 --through-part 2 -o stories/x/ --resume
mnp-story generate -p "..." --duration 3h --parts 3 -o stories/x/ --resume   # the rest
```

The blueprint, arc outline and every chapter plan still cover the whole story
on the first call — planning the trajectory end to end is what stops later
parts drifting, and it is the cheap half anyway. Only the prose is bought
incrementally.

Each of those resume lines buys prose the first call was not confirmed for, so
it shows the price of what it adds — part 2's prose, or every remaining part's —
and asks before spending. With nobody at the terminal (a script, a cron job) it
exits 2 instead; pass `--yes` to say the purchase is meant. A resume that only
finishes what was already agreed, such as a part the ceiling interrupted, is not
asked again.

A resume without `--max-cost` runs under the ceiling the first call was given —
the prompt and `--dry-run` say so (`ceiling_inherited`) — and a ceiling sized for
part 1 will stop part 2 early. Name a higher one on the resume line to raise it.

Part 2 resumes against the continuity record part 1 produced, with scene
numbering continuing unbroken, so the result is identical to generating all
parts in one go: a single call also gates each part before writing the next,
so part 2 is always written against the part-1 prose that ships. `story.json`
marks unwritten parts as `"status": "planned"` with no bundle, and the run
tells you the exact command to continue with. A part the ceiling stopped partway
is `"status": "partial"`, also with no bundle: it is gated and bundled only once a
resume has bought the rest of it.

**A part the earlier call finished is left exactly as it is.** It is not
re-gated or rewritten, and `part_01/` is neither rewritten nor re-stamped, so
edits you made to `part_01/script.json` between the calls survive (re-`validate`
it yourself). The run reports that part as its `bundle.json` says, so the verdict
your `validate` stamped is the one you see. The same holds for any `--resume` of a
finished part — and of a part whose gate rounds a ceiling cut short, once you have
edited its bundle (§6).

**Later parts are written from the checkpoint, not from your edit.** Part 2
continues from the continuity record and the closing scenes of part 1 as they were
generated. If you changed who lives or what was answered in `part_01/script.json`,
part 2 does not know; the run warns `part 1: part_01/script.json differs from the
checkpoint's copy ...` when it buys prose on top of an edited part.

**Arc count is raised automatically when it has to be.** Each part needs an arc
of its own, and an arc holds at most 8 chapters — so a 3-part 45-chapter story
cannot be told in 5 arcs however `--arcs` is written. The floor is applied before
the outline call rather than discovered from a rejected one.

### Step 2 — `outline`: buy the blueprint, not the book

```bash
mnp-story outline \
  --premise "a tide-caller who can revive the drowned, at one year of her life each" \
  --duration 3h \
  -o stories/tidecaller/
```

Three calls — the blueprint, its originality audit and the arc outline — about
**$0.58** and **2 minutes**. You get the story bible and the arc outline printed
to the terminal and written to the bundle, with a checkpoint
(`.work/story_state.json`) that `generate --resume` continues from.

`outline` takes `--config` (the preset `generate` reads), `--audit-model` for the
originality audit, and `--allow-unknown-model`; like `generate`, it refuses a
model this pipeline has never run against unless that flag is given. It refuses a
folder whose checkpoint already holds written chapters (exit 2): replacing that
checkpoint would strand prose you paid for. Like every command that spends, it
shows its price and asks first (`About to spend roughly $0.58 over 3 calls ...
Continue?`); with nobody at the terminal it spends nothing unless you pass
`--yes` (exit 2 otherwise). `--dry-run` prices it for free.

**This is the review gate the whole architecture exists for.** Read it properly.
See §4 for what to look for.

### Step 3 — `generate --resume`: write the story you read

```bash
mnp-story generate \
  --premise "a tide-caller who can revive the drowned, at one year of her life each" \
  --duration 3h \
  -o stories/tidecaller/ --resume
```

`--resume` into the outline's folder continues its checkpoint: the blueprint and
arc outline you reviewed are kept and not bought again, and the run buys the
chapter plans and the prose. Because the outline was confirmed for itself only,
it first shows the price of the rest — about $31 for 3h — and asks (exit 2 with
nobody at the terminal, unless `--yes`). Give it the same premise, duration,
parts, chapter length, words per minute and arc range the outline was planned
with — and, if you set `--model` for the outline, the same model — or it refuses
before any call, naming what changed and its value then and now (a checkpoint
written before this record can only list the candidates); `--dry-run --resume`
checks that for free.
The passes the outline did not run (chapter plans, prose, ledger, audit) take
this run's models.

A plain `generate` there, without `--resume`, starts over from the premise and
writes a new blueprint and outline over the ones you read — `--dry-run` lists
them under `replaces`, with `checkpoint_replaced`. Without an outline first,
`generate` buys everything: for a 3h story ~56 calls, ~$31, ~2h 48m on the
defaults. Leave it running. It checkpoints after every chapter (§6).

`generate` also takes `--audit-model` (the model for both audits) and
`--duration-tolerance` (how far a part's projected narration may miss its
target before the duration gate fails it; default 0.07).

### Step 4 — read `transcript.txt`

```bash
cat stories/tidecaller/transcript.txt
```

Chapter headings and narration, nothing else. This is the artifact that decides
whether to spend $50 on production. The gate report tells you what is
*mechanically* wrong; only reading tells you whether it is any good.

---

## 3. Writing a premise that produces a good story

The premise is one line, and the entire 27,000-word story is derived from it. It is
by far the highest-leverage input you control.

### The four things a good premise carries

**1. A price, not just a power.** The single strongest predictor of an interesting
bible. A power with no cost gives the model nothing to escalate against, and it
writes a competence fantasy that flatlines by chapter four.

- Weak: `a low-ranked fighter discovers he can copy any technique`
- Strong: `a low-ranked fighter can copy any technique, but forgets a memory of his own for each one`

**2. A ladder to climb.** The escalation gate is structural — it fails the run if
the protagonist does not climb. The premise should imply a series of steps, not a
single transformation.

- Weak: `a woman wakes up with godlike power`
- Strong: `a woman inherits one dead god's authority at a time, and each one wants something different`

**3. A question worth waiting for.** Threads are registered in the outline and must
be closed in the prose. A premise with a built-in mystery gives the model real
threads instead of invented filler ones.

- Weak: `a courier delivers packages in a dangerous city`
- Strong: `a courier delivers packages she is forbidden to open, until one of them is addressed to her`

**4. Concrete nouns.** "a salt-bleached coast", "a debt ledger", "a drowned
harbour" give the visual identity something to work with — and that string is what
every image prompt in production is built against. Abstract premises produce
generic art.

### Shape

One sentence. Roughly 10–25 words. A protagonist, a specific power or situation,
and its cost. No genre labels ("a dark fantasy manhwa about…") — the pipeline
already knows what it is making; spend the words on the story.

A premise whose hero transforms a step at a time — a hand turning to iron, finger
by finger — is fine, but a bundle carries four looks per character: past four in
one part, some of those scenes are drawn a change behind the prose (never ahead).
Fewer, larger changes draw exactly.

The hard ceiling is 500 characters, because `script.json` carries the premise and
refuses a longer one. It is checked before any paid call, `--dry-run` included —
a `--premise-file` holding a paragraph fails there, not at bundle write after the
whole run is bought. Give `-p` or `--premise-file`, not both (exit 2); a file saved
with a byte-order mark (Notepad's UTF-8) reads as if it had none.

### What not to write

**Never a retelling.** The whole originality design exists because the output must
be AI-generated, not an adaptation of anyone's work. Two guards run before a single
paid call:

- **Intent.** Phrasings that ask for an adaptation — "a recap of…", "a retelling
  of…", "an adaptation of…", "based on the manhwa…" (or manga, manhua, anime,
  novel, game, series) — are refused outright, whatever they refer to; "based on"
  followed by anything else is not. The words on their own are fine — "a
  spy who must recap every mission" or "a scribe whose summary decides who lives"
  pass; only "a recap of…", "a summary of…", "a retelling of…", "retell the story
  of…" and their kind are refused.
- **Names.** A premise naming anything on your protected list is refused.

```text
ConfigError: premise looks like a request to adapt an existing work (matched
'recap of'). This pipeline invents stories and has no mode that retells one.
```

`--no-name-gate` does **not** disable the intent check — that one is not optional.
Every bundle also carries `originality_report.json` with an explicit provenance
statement and the audit's overlap verdict.

### Reroll cheaply

If the outline is flat, change the premise and run `outline` again. Each attempt is
$0.58. Five attempts is under $3 — about a tenth of one 3h story's prose.

---

## 4. Reading the outline before you spend

`mnp-story outline` prints, and writes to the bundle:

| File | What to check |
| --- | --- |
| `story_bible.json` | hook, world rules, power system, cast |
| `outline.json` | arcs, tier ladder, stakes curve, thread registry |
| `originality_report.json` | overlap verdict and provenance |
| `plan.json` | the plan and what the outline cost — nothing to judge |
| `.work/story_state.json` | the checkpoint `generate --resume` continues — not for reading |

```bash
mnp-story show stories/tidecaller/ --what cast
mnp-story show stories/tidecaller/ --what threads
```

`show` reads an outline folder as it is. On a story in parts it reads the first
part's blueprint and outline — every part carries the whole story's. Pointed at a
bundle it applies `validate`'s checks first, so a bundle from a newer mnp-story,
or one whose `bundle.json` is missing, broken or names another bundle, is exit 12
from every view.

**Six things worth rejecting an outline over:**

1. **The hook is a premise restatement.** If `hook` just paraphrases what you typed,
   the model found nothing in it. Change the premise, not the seed. The bible's
   hook is what the video opens on: chapter 1's first scene is written on it, within
   the normal 25–50-word scene, so a concrete, strange hook is worth more than a
   short one.
2. **The power has no cost.** Check `power_system.cost_of_power`. If it is vague
   ("it is tiring"), the story has no engine.
3. **The tier ladder is not continuous.** Each arc's `tier_end` should be the next
   arc's `tier_start`. A gap means the escalation gate will have to be argued with
   later.
4. **The stakes curve is flat.** `stakes_start`→`stakes_end` should rise across the
   whole outline, roughly 2 → 10. A story that starts at 7 has nowhere to go.
5. **Threads all close in the last arc.** Staggered `must_close_by_arc` deadlines
   are what makes a three-hour story feel like it is paying off continuously.
   Everything landing at once is a finale, not a story.
6. **Cast bloat.** More than about five principals and nobody is anybody. The cast
   discipline gate caps it at 5 principal / 15 recurring / 40 minor, and `generate`
   demotes whoever the prose shows least to fit (§5) — so a blueprint with six
   principals ships one of them as recurring, drawn from a bust sheet only. It
   also promotes, within those caps, a recurring character the prose keeps in a
   quarter of the scenes (a minor one in 5%), so the blueprint's tiers are a
   starting point, not the last word.

**The cast is fixed here.** Every named person in the story is in
`story_bible.json`. Anyone else — a rival, a clerk, an arc's antagonist who is not
a cast member — appears by role, and a chapter plan whose `characters_present`
lists someone outside the cast is repaired before any prose is bought. A name that
appears only in a plan's summary or beats is not checked there. Short forms are
matched to the cast: a first name, a surname only one cast member has, or a name
with its title dropped ("Selka Durrow" for "Magistrate Selka Durrow"). A `dropped
unknown names` warning means the prose named someone anyway: that person has no
reference portrait and will not be drawn. When the log adds that the name "shares a
name with" a cast member, check it: it is either a short form two of them answer to
(a shared surname) — a cast member missing from those frames, worth adding to
`characters_in_scene` by hand — or a relation the prose invented. If a side
character needs a name, the premise needs them in the cast.

**`--arcs`** controls the number of movements (default `5-8`). More arcs means more
escalation steps and shorter arcs; fewer means longer, slower arcs. It must run
upward from at least 1, and is then fitted to the chapter budget — you cannot have
more arcs than chapters, nor more than the 12 an outline holds. The outline is held
to the range: an outline with too few or too many arcs is sent back for one repair,
and if it is still out of range the run stops (exit 11) before any chapter is
bought. A resumed outline is not checked again.

---

## 5. Reading the gate report

`generate` ends with a verdict:

```text
Every Drowned Sailor She Revives Costs Her a Year of Her Life
  2 arcs · 2 chapters · 1,782 words
  gates      fail
    thread_closure: thread 'the_brother_s_reckoning' is still 'open'
  continuity 0 chapter(s) flagged, 1 regeneration(s)
```

Two classes of gate, and the difference decides what you do next.

### Structural — these fail the run (exit code 11)

| Gate | Means |
| --- | --- |
| `escalation` | The protagonist de-levelled, an arc ended on the tier it opened on, the story — or this part — did not end on the tier the outline planned for its last arc (a rung above fails too), or a chapter's plan climbs a rung while the prose never rises (`the plan crosses from X to Y here, but the prose never rises`). Prose that crosses a chapter early, or climbs only part of the way, still agrees with its plan. Each arc's last chapter is planned at the arc's end tier, so prose that follows its plan lands there. A planned crossing the prose misses is rewritten once, per chapter, before the gates run, from the shared regeneration budget. `--gate-failure warn` or `fail` skips that rewrite (neither buys a repair, below), and so does a budget already spent; the crossing still missed then **fails the run (exit 11)** under every policy, since this gate is structural and gate rounds never rewrite for a structural gate. With a small `--max-regenerations`, or under `warn` or `fail`, expect exit 11 where the prose lags its plan. |
| `thread_closure` | A registered question due by now was never answered **in the prose**, with a scene id proving it. Each chapter is told which registered questions its arc owes, and the arc's last chapter is told to answer them on the page. In a multi-part story, questions due in a later part are reported as `deferred_to_a_later_part`, not failed. |

A structural failure is not shippable. The bundle is still written — it cost real
money and is worth reading — but `bundle.json.gates.quality` records `fail`, so
`mnp-produce` will refuse it independently of the exit code.

**These are usually real.** Thread closure failing normally means the story genuinely
does not answer its own questions. Fix the outline (staggered deadlines, fewer
threads) and regenerate, or close the thread by hand and re-`validate`.

### Soft — these warn and degrade (exit code 0)

| Gate | Threshold | Usually means |
| --- | --- | --- |
| `repetition` | within the part: no 5-gram more than 3×; ratio < 1.5%, judged only from 5,000 five-word phrases (`not judged` below that) | the model found a phrase it likes |
| `banned_phrases` | 0 of 24 known AI tells in the part, matched as whole words | "little did she know", etc. |
| `name_collision` | 0 hits on your protected list, allowlist honoured, in the script's title, chapter titles, cliffhangers, narration, image prompts and cast | a name drifted in mid-story. With no list found it is **not checked**, and the verdict is at best `pass_with_warnings` |
| `duration` | within 7% of target | chapters ran long or short — or the arc split gave this part more or fewer chapters than planned, which is reported but not rewritten |
| `sentence_openers` | no opener over 6% of the part's sentences | one word starts too many sentences; above 10% the chapters using it most are rewritten (up to three a round), each told which word to vary. Under 200 sentences it is not judged, and the report says so (`not judged`) |
| `pacing_variance` | CV ≥ 0.135 | every scene the same length |
| `cliffhangers` | every chapter but the story's last — an earlier part's last chapter included | a chapter plan omitted its hook |
| `cast_discipline` | 5 / 15 / 40 per tier | too many named characters — `generate` demotes the least-seen to fit (below); `validate` only reports |

Soft failures drive up to `--max-gate-rounds` (3) rounds of targeted regeneration,
then degrade to warnings and the verdict becomes `pass_with_warnings`. Stalling a
two-hour run over a pacing statistic is worse than shipping a known blemish.
Only as many chapters are rewritten as it takes: a phrase one over its limit
rewrites the chapter holding the most copies, not every chapter it appears in.

The repetition, banned-phrase and opener limits apply **within each part** — each
part is its own bundle and video, and a phrase is counted within the part, never
across a whole story told in parts.

**`not judged` is not `not checked`.** A rule whose sample is too small to mean
anything — the repetition ratio under 5,000 five-word phrases, the opener share
under 200 sentences — is skipped and listed as `not judged` (a console line, the
gate's `not_judged` in both reports and every `--json` gate entry, and
`run.finish.not_judged`). That is the rule working as designed on a short part,
not missing evidence, so it never lowers the verdict; `not checked` (a gate whose
evidence is absent) does.

A gate rewrite is treated like any other chapter. It is written from the
continuity record as it stood *before* that chapter, with the end of the chapter
before it and the questions its arc still owes; it is audited, read back into the
record, and told what the replaced draft established, since the chapters after it
were written against that draft. The record is then rebuilt with the rewrite's
contribution in place of the draft's, so `continuity.json` and the closure
citations describe the prose that ships. A rewrite that would leave a new
contradiction, break a structural gate, no longer fit a later chapter, or take back
a death or an answer the draft had put on the record is discarded
(`ch_NN: gate rewrite discarded, ...`) and the draft kept; one that
fails outright is a warning, never a lost bundle. A rewrite longer than its draft
takes letter-suffixed scene ids (`0048a`) rather than the next chapter's.

In a multi-part story each part's gate rounds may spend only that part's share of
the regeneration budget, so part one's polish cannot starve part three's repairs.
The share applies only while later parts are still unwritten; with
`--chapter-workers` above 1 every part is written before any is gated, so it does
not (except under `--gate-failure fail`, below).

**`--gate-failure`: what a failing gate buys.** `regenerate`, the default, spends
the regeneration budget on the rewrites above. `warn` and `fail` **buy no repair at
all** — no gate-round rewrite, no missed-crossing repair, no rewrite of an audit's
major contradiction, no reconciliation rewrite: the gates report and nothing is
rewritten. `warn` then writes every part as drafted, its soft failures warnings.
`fail` fails on any gate, soft ones included, and **stops after the first part that
fails its gates**: that part's bundle is written — for inspection — and stamped
`fail`, no later part's prose is written, and `generate` exits 11. Both renderings
say where: a console line

```text
  stopped    --gate-failure fail: part 1 failed its gates, so no later part's prose was written (part(s) 2 left unwritten)
```

and `run.finish.gate_stop` (`part`, `withheld`, `reason`; null when it stopped
nothing — a single-part story, or a failing last part, has nothing to withhold and
just exits 11). To go on, fix that part: by hand and `mnp-story validate`
(§7), with `mnp-story regen-chapter` (§7), or by letting a resume repair it —

```bash
mnp-story generate ... -o stories/x/ --resume --gate-failure regenerate
```

— which gates it again under that policy, with its rewrites, before writing the parts
after it: a part `fail` stopped at is not recorded as gated, so the resume does not
treat it as delivered. One you fixed by hand and validated is judged by its own
`bundle.json` verdict. The dry run says what the policy buys:

```text
repairs  none: --gate-failure fail buys no rewrite; the figures price in about
17, so the run should cost less, and the first part to fail its gates stops it
```

(`repairs.max_regenerations` 0 and `repairs.gate_failure` under `--json`). The price
is still the measured one, which carries the rewrites an ordinary run spends, so a
run that buys none should cost less than it. With `--chapter-workers` above 1,
`fail` writes, reconciles and gates **one part at a time** — that part's arcs in
parallel — so it stops at the first failing part too, rather than buying every
part before gating any.

`quality_report.json` has the full detail including per-gate stats, and
`regeneration_budget` records the budget used, its size, and every repair it or
the `--max-cost` ceiling refused.

**A cast over its caps is fixed without a rewrite.** No prose rewrite can change a
tier, so when `cast_discipline` fails, `generate` ranks the tier that is over its
cap by how many scenes each member appears in (`characters_in_scene`, across the
story written so far), keeps the most-seen up to the cap, and moves the rest down
one tier — principal to recurring, recurring to minor — before the gate rounds and
before the bundle is written; then it runs the gates again. The protagonist is
never demoted. It happens under every `--gate-failure` policy (it costs nothing
and rewrites no prose), with `--chapter-workers` too, and once: the new tier goes
into `story_bible.json`, `script.json` and the checkpoint, so every later part
and resume carries it. You see it three ways:

```text
  cast       1 demoted to fit the tier caps: Varo Kest (principal -> recurring, 2 scenes)
  warn cast: Varo Kest demoted from principal to recurring — 2 scene(s), among the least seen of a tier over its cap of 2; production draws a recurring character from one bust reference sheet, with no full-body sheet
```

and `quality_report.json`'s `cast_demotions` (`character_id`, `name`,
`from_tier`, `to_tier`, `scenes`, `cap`). Read it as a production change, not a
statistic: the tier decides the reference art (PRD §8.2) — a principal gets a
bust and a full-body sheet, a recurring character one bust, a minor one none.
Want someone kept principal? Raise `--max-principal`, or edit `tier` in
`script.json` and `validate` — which reports the cast gate and never moves a tier.

**A character the story keeps on screen is promoted, within the caps.** The
blueprint makes everyone but the protagonist and the antagonists recurring, before a
word of prose; the tier decides the reference art, so a companion in a third of the
scenes would otherwise be drawn from one bust. After any demotion, `generate` counts
each character's scenes across the story written so far — every part — and moves up
one seen in at least **25%** of them to principal, and one seen in at least **5%**
to recurring (`PROMOTION_SHARE`), the most-seen first, while the tier has room under
its cap. A tier at its cap takes one in only in place of its least-seen member, and
only when the newcomer is seen **more than twice** as often; that member moves down
one tier. No cap is ever exceeded, the protagonist is never moved, and it happens
under every `--gate-failure` policy, before the gate rounds, once — later parts and
resumes carry the new tier, and a part already delivered keeps the tiers it was
drawn with. You see it as:

```text
  cast       1 promoted by their share of the scenes: Ilsa Moro (recurring -> principal, 30 of 100 scenes, in place of Varo Kest)
  warn cast: Ilsa Moro promoted from recurring to principal — 30 of 100 scene(s) (30%), at least the 25% a principal character is seen in, in place of Varo Kest, the principal tier being at its cap of 2; production draws a principal character from a bust and a full-body reference sheet, every image of them conditioned on both
  warn cast: Varo Kest demoted from principal to recurring — 10 scene(s), the least seen of a tier at its cap of 2, in favour of Ilsa Moro, seen more than 2 times as often; production draws a recurring character from one bust reference sheet, with no full-body sheet
```

and `quality_report.json`'s `cast_promotions` (`character_id`, `name`,
`from_tier`, `to_tier`, `scenes` of `of_scenes`, `share` — the share the tier is
earned at — `cap`, and `displaced`, the ids it took the place of), with the member
it displaced in `cast_demotions` carrying `displaced_by`; `run.finish` carries both.
`validate` never promotes: it notes whom gate 10 would promote on the bundle's own
scenes — `cast_promotable` under `--json` and in `validation_report.json`, and a
console line such as

```text
  cast      Ilsa Moro is recurring but in 30 of this bundle's 100 scenes, at least the 25% at which gate 10 promotes to principal; validate changes no tier
```

— a note, never the verdict. One part counts only its own scenes, so it can note a
promotion the run, counting the whole story, did not make.

### Continuity warnings

The per-chapter audit checks each chapter against the continuity ledger **and the
world rules**. Major contradictions trigger a rewrite (up to
`--max-regenerations`, shared across the whole run by every kind of rewrite).
The default is sized to the story — 0.55 per chapter of the whole story, rounded
up, never fewer than 6 — which is the rate the cost figures already carry, so a
45-chapter story gets 25 rather than running dry by chapter eleven. `--dry-run`
prints both numbers. Minor ones are reported as warnings — read them; they are
often the most useful line in the output. They appear as `ch_NN: minor
contradiction …` lines and in `quality_report.json` `minor_contradictions`, and
`mnp-story audit` lists them (`minor ch_NN: …`; `minor_contradictions` under
`--json`); they never cost a rewrite or move the verdict. Under `--gate-failure
warn` or `fail` a major contradiction is reported (`… reported, not rewritten under
--gate-failure warn`) and never rewritten either.

Where the record and a world rule disagree, the rule wins: the record is itself
extracted by a model and can be wrong. A contradiction still unresolved after its
rewrites is kept out of the record, so later chapters are not audited against it;
a `ch_NN ledger: dropped fact ...` warning means a fact restating it was removed.

Every chapter and every audit is given the whole record — every fact established
so far, the elapsed story time chapter by chapter, and every set-piece already
used — while it fits 6,000 tokens (past it, the time line and the set-pieces each
keep to a tenth of the budget, newest first, the rest counted). One measured ten-chapter story held 76 facts
in about 4,200; another passed 6,000 by chapter nine, so a story can pass it within
its first ten chapters.

**Past that, the record is compacted.** Before the next chapter's prompt, one
extra call (on the ledger pass's model) merges the oldest facts into fewer,
denser ones — who, what, where and which rule kept — until the record should sit
at about 70% of the budget; the newest chapter's facts are never merged. The
prompt marks what it merged (`[merged ch_01-ch_04] …`), so the audit reads a
summary as one. A character's list past the 40 items a prompt shows is merged the
same way (`knows: [earlier, merged: …]`), keeping the newest 16 as written; a
permanent injury or a secret ability is never dropped from it. Each merged line
names the lines it replaces, and a reply that loses one is sent back.
`continuity.json` still holds every fact and item as written — compaction is only
how the oldest are shown, cached in `.work/` against exactly what it covers, so a
resume reuses it and a gate rewrite that changes one of those facts has the
record compacted afresh. A list at the record's own bound (240 items), whose
oldest item goes at every addition, keeps its merged view for what it still
holds and is compacted again only once it has grown past forty again. On the
console each one is a `compaction` line
(`record through ch_09: ~6,270 -> ~4,100 tokens against 6,000; 31 facts merged
into 9`); `quality_report.json` counts them (`compactions`).

When a compaction cannot run — the `--max-cost` ceiling is reached, or the call
fails — the chapter is shown the newest facts that fit instead, with a line saying
how many earlier ones were held back, and a warning names what it could not see:
`ch_NN: written against a record past its prompt budget: the oldest 12
established line(s) (ch_01 to ch_02) not shown (compaction failed: …)`. The log
says `ledger through ch_NN is ~N tokens, over the 6000-token prompt budget`.

A character's injuries, abilities and knowledge carry forward from chapter to
chapter: extraction reports only what a chapter adds or takes away, so an injury
nobody mentions is still on the record — past 40, too: the record keeps them all
(up to 240 a list), and only the prompt merges or holds back the oldest.
`ch_NN ledger: <name>: no_longer '...' matches nothing recorded` means extraction
tried to clear something it misquoted, and the item is still there — check
`continuity.json` if the prose healed it.

**Looks change, and the record keeps them.** When a chapter changes how a cast
member looks for good — a scar, a lost eye, grey hair, a coat worn from then on,
never blood that washes off or a disguise for one scene — extraction reports it
with the scene it happens in, and it becomes a new *look* (appearance variant,
PRD §8.3): `v2`, then `v3`, and so on — the record keeps every one, never folded,
each with the id of its place in the story. Every later chapter is shown that look
and its cue, so the prose and image prompts follow what production will draw; the
record the prompt shows lists each character's six newest changes and counts the
rest. The warnings it can raise:

- `ch_NN ledger: <name>'s change of look cites scene '0999', which is not in ch_NN;
  recorded from its last scene, 0120` — kept, from the chapter's end, so it is
  never drawn before it happens.
- `ch_NN ledger: <name>: a change of look in ch_NN (...) is past the 98 later
  looks a variant id can name, so it is not recorded; later scenes stay in v99` —
  ids run to `v99`; no story reaches it (a story is at most 96 chapters).
- `ch_NN ledger: dropped a change of look for '...', who is not in the cast` —
  only a cast member has a reference portrait to redraw.

A gate rewrite that would take back a change later chapters were written with is
discarded, as one taking back a death is — and so is one that adds or drops a look
ahead of a later chapter's, however many looks the character has had, since every
later look would move to another id.

**A bundle carries at most four looks per character.** Which ones is decided when
the bundle is written, for its own chapters: all of them when the blueprint's and
every look begun by the part's end fit; else the ones in force during the part;
for a character in none of the part's scenes, only the latest look begun by its
end; else the look in force at its first scene and up to three more, chosen to
leave the character least far behind the story (squared lag first, so no stretch
lags far) — fewer when fewer leave it no further behind, so a character seen in a
handful of scenes may carry two. A scene
whose look was not carried is drawn in the carried look before it — *behind* the
story, never ahead: the old rule folded a fifth change into the fourth look from
where the fourth began, which drew every scene from there on in a transformation
that had not happened yet. A carried look that skips others says every skipped
change in its `appearance_delta`. `generate` says so, a line per character:

```
  looks      maren_suth: 8 looks recorded, part 1 carries v1 v3 v5 v7; 163 of 255 scenes drawn up to 1 change behind
```

and so do the part's `quality_report.json` (`looks`: `rule`, `recorded`, `carried`,
`dropped`, `scenes`, `behind`, `most_behind`, `changes_behind`) and `run.finish`
(`looks_carried`, with each entry's `part`). A part's choice depends only on its
own chapters and the record up to its end, so the parts written after it never
change it. A checkpoint an earlier build folded is refolded from the chapters'
updates when it is resumed — no call, nothing bought — and the fold's warnings go.

---

## 6. When a run is interrupted

Every run checkpoints to `.work/story_state.json` after the blueprint, the outline,
each arc's chapter plans, and **every finished chapter** — whether or not you asked
for it — and records the spend of a failed call the moment it fails. `outline`
checkpoints too, after the blueprint and after the arc outline.

```bash
mnp-story generate -p "same premise" -o stories/tidecaller/ --resume
```

It picks up at the first unwritten chapter with the ledger, scene numbering, budget,
and prior spend restored. Nothing already paid for is bought twice — gate-round
rewrites included, which are checkpointed as they land.

Five rules:

- **`--resume` requires `-o/--output`.** Without it the bundle directory is
  timestamped, so a second run would look somewhere the first never wrote.
- **It requires a checkpoint there.** A resume skips the cost prompt for what its
  run was confirmed for; with no `.work/story_state.json` there is no such run,
  and a mistyped `-o` would buy a whole new story unasked. It exits 2 naming the
  path it looked for. Drop `--resume` to start fresh — with the prompt.
- **It asks before buying more than was agreed.** The checkpoint records what the
  run was confirmed for: the parts, whether the audit runs, and the ceiling. A
  resume within that is not asked. One that buys beyond it — the next part, every
  remaining part, the audit turned back on, the prose after an `outline`, or
  anything from a checkpoint written before this was recorded — is priced for
  what it adds and asked, like a new run; with nobody at the terminal it exits 2
  unless `--yes` is given. So does a new run with nobody at the terminal: every
  command that spends — `generate`, `outline`, `audit`, `regen-chapter` — shows
  its price and asks, and a script, a cron job or a pipe has to say `--yes`
  (it used to proceed unasked). What a run would destroy besides money —
  `--force` deleting a previous story's files, starting over on a checkpoint
  that holds paid chapters — is named in the prompt and in the refusal.
- **It never loses another run's checkpoint to a failed start.** A new run
  replaces the checkpoint in `-o` at its own first save, as the prompt and the
  dry run say (`checkpoint_replaced`, `checkpoint_replaced_chapters`). Until then
  a failure or a Ctrl-C leaves that checkpoint exactly as it was, so a restart
  that forgot `--resume` and failed on its first call can still be resumed; the
  same holds for `outline`.
- **It refuses if the run changed.** A fingerprint over premise, duration, wpm,
  chapter count, part count and arc range is stored with the state, and so is the
  model of each pass the checkpoint already holds. Change any of them and resume
  refuses rather than splicing two different stories together; passes the
  checkpoint has not run yet take this run's models. `--dry-run --resume` runs
  the same check and fails the same way (`ResumeRefused`, exit 2). (Checkpoints
  from earlier builds, fingerprinted over every model with or without the part
  count, still resume, and are re-pinned from then on.)
  Budgets and timeouts are deliberately *outside* the fingerprint — raising
  `--max-cost` and resuming is the intended recovery from a budget stop.
  The checkpoint's spend counts against the new ceiling, so raise it above what
  has been spent: `--dry-run --resume` says how much that is. A resume that
  names no `--max-cost` (flag or `llm.max_cost`) runs under the ceiling the run
  was given (`checkpoint.ceiling_inherited` in the dry run); name a higher one to
  raise it.
- **Resume in the mode you started in.** A run written with `--chapter-workers 1`
  keeps one record for the story, a parallel run one per arc, and neither can be
  continued as the other; resume refuses and names the setting to use.

Forgetting `--resume` is not refused: a half-finished directory is not a
collision, so the run starts over from the premise and checkpoints over the
chapters that were there. `--dry-run` says so first (`replaces
.work/story_state.json`, and `checkpoint_replaced` under `--json`).

Set a ceiling on a run you are not watching:

```bash
mnp-story generate -p "..." -o stories/x/ --max-cost 15
```

It stops at a pass or chapter boundary, not mid-chapter, and tells you to raise the
ceiling and resume. The ceiling is checked before every planning pass (the
blueprint, the arc outline, each arc's chapter plans) and before and after every
chapter, so a resume at the same ceiling stops at once rather than buying one more
call. In
the gate rounds it stops the remaining rewrites instead of raising — the chapters
are already paid for — and the bundle is written with the skip recorded; the run
says so on its own line (`ceiling  the --max-cost ceiling stopped the gate
rounds`) and `run.finish` carries `ceiling_reached`. Both describe this call only:
a resume that finishes under a raised ceiling does not report an earlier stop.

That is the whole story for the last part. When the ceiling stops an **earlier**
part's rounds, the next part's first chapter then meets the same ceiling, so the
run exits 9 and writes no bundle yet. Raise the ceiling and `--resume`: the part
whose rounds were cut short is not counted as finished, so the resume buys its
skipped rewrites first, then writes and bundles the rest. The one exception is a
part whose bundle you have **edited** since (by hand, or on `mnp-web`'s Edit
screen): the resume keeps it exactly as it is, runs none of its rounds — what
they would rewrite is no longer what ships — and warns `part N: … was edited
after an earlier run wrote it, so it is kept as it is`.

The ceiling counts **failed attempts too**. An error that still reports what it
cost, or a paid reply with nothing usable in it, is booked at that cost (stage
`<pass>_failed` in the cost summary). A call killed by `--timeout` cannot say
what it spent, so it is counted as a call *of unknown cost* and assumed to have
cost the measured price of one call of its pass (about $1.45 for a chapter's
prose, $0.39 for a pass the tables do not name; less for the anthropic backend).
The ceiling counts that assumption, and the totals read `$12.40 over 31 calls plus
about $1.45 assumed for 1 call(s) of unknown cost` rather than pretending it was
free. The figures are Opus 5.5 at effort high, so a cheaper model is over-assumed,
and the ceiling stops sooner, never later. The assumed figure is kept apart
(`assumed_usd` in every `--json` spend and pre-flight ceiling); the spend recorded
in the bundle stays what was actually reported. A failure that certainly sent
nothing — not logged in, a usage or spend limit, a refused command line, a
connection never made — is booked as $0, not assumed. A checkpoint from before
assumed spend was recorded has each call of unknown cost it holds assumed at the
measured average call (about $0.39). A malformed reply is retried once, not five times: a shape that comes back wrong
twice comes back wrong again, and each repeat is a paid call. A failed attempt is
on the checkpoint as soon as it fails, so a resume's ceiling counts it even when
the run died before its next save.

`outline` checks the ceiling after the blueprint, and keeps `story_bible.json` if
it stops there. `audit --max-cost` checks it between chapters (§7).

### Writing arcs in parallel

`--chapter-workers N` writes N arcs at once. Chapters *within* an arc stay
sequential; what runs concurrently is whole arcs.

```bash
mnp-story generate -p "..." --duration 2h --chapter-workers 2 -o stories/x/
```

**This makes the story slightly worse, on purpose.** Sequentially, chapter N is
written against the record chapter N−1 produced, and that is the whole mechanism
holding 36,000 words together. In parallel, arc 3 starts before arc 2 exists, so
it gets the blueprint, the outline and its own arc's record — and nothing else.
Each chapter's audit reads only its own arc's record, and the gates check
escalation and thread closure rather than contradictions. The same goes for
looks: an arc is written with the looks its own record holds, so a scar arc 2 gave
someone is not in arc 3's prompt. The records are merged in story order at the
end and every scene's look is computed from the merged record — but a look arc 3
records is whole, the blueprint's plus its own change, so where arc 3 changes the
same character (takes his eye) its look drops arc 2's scar from there on. The
reconciliation below is shown both whole looks and flags that; unreconciled, the
merged look stands as arc 3 recorded it.

**So every arc after the first is reconciled afterwards.** Once all arcs are
written, and before any part is gated, each arc's contribution to the record —
per chapter, its facts, deaths, answered questions, what it changed about each
character, its changes of look, and who is on its pages — is audited against the
record of every arc before it: one extra call per arc (a `reconcile` line on the
console). A major contradiction ("the guild was founded in the north" where arc 1
founded it in the south) gets its chapter rewritten, from the record as it stood
before that chapter in story order — the earlier arcs included — and never told to
keep the contradicting fact; the rewrite spends from `--max-regenerations`, is
audited like any rewrite, and is discarded if it makes things worse. Minor findings
and what no rewrite fixed are warnings (`ch_07: reconciliation with the earlier
arcs: …`). `quality_report.json`'s `reconciliation` says which arcs were checked,
which were not and why, which chapters were rewritten and what stayed unresolved;
it is `null` for a sequential run, which has nothing to reconcile. `--no-audit`
skips it too, and says so there. The `--max-cost` ceiling stops it without
raising, and the resume after a raise reconciles the arcs it did not reach.

It reads the record, not the prose, and repairs after the fact what a sequential
run never writes — so it narrows the gap, it does not close it. Roughly halves
wall clock. Use it for drafts you intend to read and throw away; leave it at 1 for
anything you intend to produce.

It is checkpointed per chapter like the sequential path, so `--resume` picks up
where it stopped and re-buys nothing, and `--max-cost` and `--through-part` mean
the same thing here as anywhere else. Its parts are gated once every arc has
landed, and a gate rewrite is given the earlier arcs' record too — except under
`--gate-failure fail`, which writes, reconciles and gates one part at a time and
stops at the first that fails (§5).

### One writer per story

Only one program writes a story folder at a time: `generate` (a resume included),
`outline`, `regen-chapter` and `validate` each take the story's lock,
`.work/writer.lock` in the story's root (for one part of a story in parts, the
story's root), before they read anything they will write over, and hold it until
they end — and so do the runs `mnp-web` starts and its Edit screen's saves. A second
writer — a resume typed in a terminal while a run the browser started is going, a
`validate` while a regeneration rewrites the part — is refused at once, **exit 2**,
nothing written or spent, naming the holder (`StoryLocked`):

```text
error: stories/x is being written by mnp-story generate (pid 4812, since 2026-10-10T09:14:03+00:00). One writer at a time per story folder: wait for it to finish, or stop it, and try again. Nothing was written or spent.
```

(under `--json`, the error carries `lock`: `path`, `held`, `pid`, `command`,
`since`, `this_process`). Two writers used to write the checkpoint over each other,
losing paid chapters. To see who is writing without being refused, ask
`mnp-story show stories/x --what checkpoint` or any `--dry-run` of `generate`,
`outline` or `regen-chapter`: each prints a `writing` line naming the holder, and
carries `lock` under `--json`. It is an operating-system lock, so a run that
crashed or was killed holds nothing — there is never a stale lock to delete. Dry
runs, `audit`, `show` and `estimate` never take it and are never refused by it.

---

## 7. Editing by hand

Editing `script.json` is a supported workflow, not a hack. But an edit leaves three
things stale — the gate verdict, the per-artifact hashes, and `validated_at` — and
`mnp-produce` refuses a bundle whose `script.json` no longer matches the hash
`bundle.json` recorded for it. (It decides by content: a bundle copied with
`cp -r` or `scp`, every mtime new, still loads — provided it was written or
validated by this version, so its `bundle.json` carries `manifest_hash`. An older
bundle, `stories/lamplighter_opus_high` included, falls back to file times and
needs one `validate` first; see §9.)

```bash
# edit stories/tidecaller/script.json
mnp-story validate stories/tidecaller/
```

(Or edit a scene at a time on `mnp-web`'s Edit screen and press **Validate** there;
§11. The same screens re-run the audit and regenerate a chapter, below, each
reviewed with its price first.)

Free, offline, and it tells you exactly what your edit costs — here, nine words cut
from one narration line of a part:

```text
  gates      pass
  scenes    1 changed (0003) — 1 MP3(s) to re-record (0003), no image
  plan      total_words: 9024 -> 9015
  plan      estimated_narration_s: 3609.6 -> 3606.0
  plan      estimated_final_s: 3645.9 -> 3642.3
```

That granularity is the point: change one narration line and exactly one MP3 is
re-recorded and no image redrawn, not 720; change one `image_prompt` and exactly
one image is redrawn. A scene you add or delete gets its own `added` or `removed`
line. Change `style.visual_identity` and every image is stale — `validate` says so.
A bundle written before per-scene audio and image hashes existed cannot tell the
halves apart, and says so (`one narration and one image each`) until it has been
validated once.

`validate` rewrites `script.json` (its derived counts re-computed), `transcript.txt`,
`validation_report.json` and `bundle.json` — and, without `--renumber`, nothing
else: never `quality_report.json` or `story.json`, which keep the run's verdict.
`--renumber` also re-points the scene ids cited in `continuity.json`, in
`.work/*.audit.json` and in `quality_report.json`'s findings (the verdict there is
left as the run wrote it). It judges the bundle under the gate settings the run
gated it under, which the run records in `quality_report.json` (`gate_settings`:
the gate policy, the cast caps, the duration tolerance, the banned-phrases list;
a bundle from before that record is judged under the built-in defaults) — so an
untouched bundle keeps the run's verdict. `--strict`, `--gate-failure`,
`--max-principal`, `--duration-tolerance`, `--banned-phrases` and
`--protected-names` override one **for that validation only** (`--max-principal`
and `--duration-tolerance` held to the ranges `generate` holds them to: `--max-principal` at least 1,
`--duration-tolerance` above 0 and below 1): `bundle.json`
records what each stamp was reached under, but the next plain `validate` goes back
to the run's settings, so one `validate --strict` in a script does not make every
later check strict. A custom banned-phrases list is recorded by content hash and
by the path you typed when it was relative (`config/lists/house.txt`; an absolute
path by file name only); validate — and the web's Validate, and `regen-chapter` —
re-uses it when that relative path under the working directory, or a file of that
name in the working directory, beside the bundle or at the story root, holds the
same phrases —
otherwise the packaged list is checked and the setting is listed as not checked
(pass `--banned-phrases` to choose the list yourself). Use `--dry-run` to see the
report without re-stamping.

**Looks, by hand.** Each character in `script.json` carries `variants`: `v1` is the
blueprint's appearance (the same text as the character's own `appearance`, from
`ch_01`), then any later look with the chapter it begins in; each scene's
`character_variants` names the look each character in it is drawn in. Both were
computed by the run; `validate` recomputes neither. Pointing a scene at another
look is legal as long as the look has begun by that scene's chapter — a flashback
drawn in the old look, say — and `validate` re-stamps it and redraws only that
scene's image, with a `look` note (`scene 0120 (ch_05): noh_kiyan is drawn as v1,
though v2 has applied since ch_03`) in case it was a slip. A look used before its
chapter is refused outright, as the contract has always refused it. To change a
character's first look, edit `appearance` and `v1`'s together: production draws
every look from `variants`, and `validate` notes a `v1` that no longer matches (its
reference art is marked stale either way). A scene that shows a character with
several looks and names none is noted too.

`validate` cannot tell you that the line you rewrote contradicts chapter four.
`audit` can — it re-runs the per-chapter consistency audit against the record as
it stood before each chapter, and **never regenerates**:

```bash
mnp-story audit stories/tidecaller/ --chapters ch_07 --dry-run   # free: what, and the price
mnp-story audit stories/tidecaller/ --chapters ch_07     # ~$0.28 a chapter; asks first
mnp-story audit stories/tidecaller/ --max-cost 2 --json --yes
```

`--dry-run` reads the bundle, finds the chapters it would audit (and any with
nothing to audit against yet), prices them at the measured $0.28 a chapter, runs
the gates, and spends nothing; with `--json` that is one object, the pre-flight a
review page is built from. The audit itself shows the price and asks; with nobody
at the terminal it needs `--yes`. It sends a heartbeat under `--log-json`, like
`generate`. It exits 11 on a contradiction. `--max-cost` must be at least 0 and
`--timeout` above 0 — `audit` and `regen-chapter` refuse anything else with exit
2, as `generate` does, even under `--dry-run`. `--max-cost` is checked between chapters; when it
stops the audit with nothing contradicting so far it exits 9, prints what it did
read, and names the chapters left (`not_audited`) for a re-run with `--chapters`.
A contradiction found outranks the stop — raising the ceiling cannot un-find it.

The record is wound back in story order, across parts: part 2's first chapter is
audited against what part 1 established, not as an opening chapter. Character
states and set pieces are rebuilt as they stood before the chapter from the
story's checkpoint; when the checkpoint is missing or predates per-chapter
updates they are left out, and the prompt says so, so their absence is not read
as a contradiction. Changes of look carry their chapter, so they are wound back
too: chapter two is never audited against a scar from chapter five. `audit` also re-runs the deterministic gates first, for free,
under the bundle's recorded settings, and reports them beside the audit (`gates`);
it does not stamp them, and its exit code is the audit's — `validate` is what
re-stamps. Like `generate`, `audit` refuses a model this pipeline has never run
against unless `--allow-unknown-model` is given.

**Scene ids are identities, not indices.** Deleting a scene leaves a permanent gap;
inserting one gets a letter suffix (`0097a`). Do not renumber — every downstream
asset is keyed on those ids. `validate --renumber` exists for a story nothing has
been produced from: on a story root it renumbers every part as one sequence and
re-points the continuity citations and audit findings in the same pass; a closure
that cited a deleted scene is cleared, so the closure gate reports it rather than
it landing on another scene. It is refused on one part of a multi-part story and
while parts are still unwritten.

### Writing one chapter again: `regen-chapter`

When a chapter needs more than a line fixed, have it written again rather than
rewriting it by hand:

```bash
mnp-story regen-chapter stories/tidecaller/ --chapter ch_07 --dry-run \
  --notes "The duel ends too easily: make the tide-caller pay for the win."
mnp-story regen-chapter stories/tidecaller/ --chapter ch_07 \
  --notes "The duel ends too easily: make the tide-caller pay for the win."
```

It is **a gate rewrite you asked for**. The chapter is written through the same
path the gate rounds use: against the continuity record as it stood before it —
across parts too — with the closing scenes of the chapter before it, the threads
its arc still owes, and what the replaced draft established that later chapters
were written against (facts, deaths, answers, changes of look), which it is told
to keep. `--notes` (or `--notes-file`, UTF-8, at most 2,000 characters) is what you
want changed; the prompt shows it first. Without notes it is simply a fresh draft
of the same plan. The new chapter is audited (when the run audited), read back
into the record, and keeps its scene ids: a longer one takes letter suffixes
(`0084a`), a shorter one leaves a gap.

**It can be discarded.** Exactly as a gate rewrite would be: if the new chapter
leaves more unresolved contradictions than the draft, makes a structural gate
worse, breaks a later chapter's record, takes back a death, an answer or a change
of look that later chapters were written with, or adds or drops a look ahead of
a later chapter's (every later look would move to another id), it is thrown
away and the draft stands — `discarded: <why>`, exit 5, the bundle untouched. In
a story in parts it is discarded too when it would change the looks another
part is drawn with — a new scar reaching part 2, whose bundle is left exactly as
it is and would then disagree with the checkpoint. There is no
`--keep-anyway`: those later chapters were written against the draft, and keeping
the new one would leave them contradicting the story. Reword the notes and try
again, or edit by hand.

**Kept, its part is written again and re-stamped** — the gates re-run under the
settings the run used, `script.json`, `transcript.txt`, `continuity.json` and the
reports rewritten, `validated_at` new — exactly as `generate` would have written
it, and nothing else is touched. In a story in parts only that part's folder and
its line in `story.json` change. A later part whose record still cites a scene the
old chapter answered in is named, with what a free `validate` of it would now say:

```text
  answers    question for part 1: 0024 -> 0021
  later      part 2: was pass, now fail (thread_closure: ...) — its record was
             written against the replaced draft; `mnp-story validate stories/x`
             re-checks it
```

What it needs: the story's checkpoint (`.work/story_state.json`) — a bundle copied
without it cannot have a chapter regenerated — a chapter that is written, in a
part written in full, and a protected-names list (or `--no-name-gate`), dry run
included. Hand edits to the *other* chapters of that part, or anywhere outside
its chapters — the title, the style block, a character's appearance or a look —
are refused (regenerating rewrites the part from the checkpoint and would revert
them), validated or not: the part is compared with the copy the checkpoint
keeps, not with its last stamp. So regenerate first and edit after; a hand edit
to the chapter itself is what the new chapter replaces, and the prompt says so
first. A part written before looks existed is brought up to them: every scene
names its cast's look, v1 where nothing changed, which changes the image hash of
scenes in its other chapters though nothing they draw changes — the dry run
counts them (`rekeys_images`), and production would redraw them once. And where
a part carries only some of a character's looks (more changes than a bundle
holds, above), they are chosen over all its chapters, so the new chapter can
change which — and what the part's *other* chapters draw. The dry run names such
characters (`looks_selected`, and a `looks` line) since no count can be made
before the chapter exists; afterwards `run.finish` counts every scene of the
other chapters whose image hash changed (`rekeyed_images`), those now drawn in
another look (`looks_redrawn`), and each character whose carried looks changed
(`looks_carried_changed`), and the console says so (`redrawn`, `looks`).

**What it costs.** One chapter: about **$1.97** on the defaults (prose $1.45,
ledger $0.24, audit $0.28), plus a ledger compaction (~$0.24) when the record
before it has outgrown its prompt budget — the dry run says whether. It shows the
price and asks; with nobody at the terminal pass `--yes`. `--max-cost` is this
regeneration's alone (not the story's past spend), checked against its price
before the first call: a price above it is refused. A chapter is not stopped
halfway, so its repairs inside the chapter — up to two, from an allowance of its
own, never the story's regeneration budget: an audit rewrite is another draft and
audit, a missed-crossing repair a draft, audit and extraction — can take the
spend past the ceiling, to about **$5.67** with every one taken (the dry run's
`repairs.worst_case_usd`). The price carries the repairs an ordinary chapter
makes, not every one allowed. A story written under `--gate-failure warn` or `fail`
keeps that policy here: it buys no repair inside the chapter (the dry run's
`max_regenerations` is 0, and its worst case the one chapter).
The spend is added to the story's (`bundle.json` or `story.json`, and the
checkpoint), and the checkpoint and `quality_report.json` list every regeneration,
kept or discarded (`regenerated`).

---

## 8. Cost and time

On the defaults — `claude_cli`, every pass on Opus 5.5 at effort `high`:

| Target | Chapters | Calls | Cost | Time |
| --- | --- | --- | --- | --- |
| `outline` only | — | 3 | **$0.58** | 2 min |
| `generate 1h` | 5 | 23 | **$11** | 59 min |
| `generate 1h --parts 2` | 10 | 39 | **$21** | 1 h 53 min |
| `generate 3h` | 15 | 56 | **$31–32** | 2 h 48 min |
| `generate 4h` | 20 | 74 | **$42** | 3 h 45 min |
| `generate 3h --parts 2` | 30 | 109 | **$63** | 5 h 36 min |
| `generate 3h --parts 3` | 45 | 162 | **$94** | 8 h 24 min |
| `generate 3h --chapter-workers 2` | 15 | 60 | **$33–34** | 2 h 52 min* |
| `regen-chapter` (one chapter) | 1 | 3 | **$1.97** (up to $5.67) | 10 min 40 s |
| `audit` | per chapter | 1 | **$0.28** | 1 min |

Each row includes the ledger compactions its length calls for (§5): none for five
chapters, one for ten, three for fifteen, six for twenty, eleven for thirty and
eighteen for forty-five — the record's facts after chapter nine and about every
third, a character's list past what a prompt shows also after chapter nine and
about every fourth, one call where both fall due together. The parallel row adds a
reconciliation audit per arc after the first (four to seven here). *Its time is
the sum of the calls, as for every row; the workers overlap them, which is the
point of the flag. A regeneration's price is one chapter; "up to" is every repair
its own allowance permits taken (the dry run's `repairs.worst_case_usd`), which
its `--max-cost` does not stop (§7).

Measured on two 10-chapter two-part runs of the same shape on these defaults:
the first **$19.53 over 49 calls in 1 h 52 min**, including six regenerations,
with both parts passing every gate; the second **$22.25 over 49 calls** in about
the same time, including five. The per-pass figures are their average, and the
rest of the table scales from them. Parts cost close to linearly — the blueprint
and outline are bought once, but prose is per chapter and prose is nearly all of
the bill. Run `outline` before committing to a multi-part story; it plans the
whole arc structure, so a bad nine-hour trajectory is visible for the price of
a three-hour one.

**These figures hold for the defaults only.** Another `--model` or `--effort`
still prints them, marked as a rough guide (`measured: false` in `--json`).

The call counts are clean-run counts; the costs are not. Every schema repair and
every gate-, contradiction- or missed-crossing regeneration is one more call: each
measured ten-chapter run made 49 calls against the 38 this table counts for it
before compaction, which those runs predate (39 with it).
Their cost is what the per-pass figures below are averaged from, so the dollar
column already carries an ordinary run's repairs. A regeneration rewrites a whole
chapter, so it costs roughly what a chapter's prose, audit and ledger passes cost
in the table below.

Per pass:

| Pass | Cost | Frequency |
| --- | --- | --- |
| bible + originality audit | $0.35 | once |
| arc outline | $0.23 | once |
| chapter outline | $0.12 | per arc |
| **chapter prose** | **$1.45** | **per chapter** |
| ledger extraction | $0.24 | per chapter |
| consistency audit | $0.28 | per chapter |
| ledger compaction *(derived)* | $0.24 | once the record outgrows its budget — after chapter nine, then about every third — or a character's list outgrows a prompt's forty: after chapter nine too, then about every fourth |
| reconciliation audit *(approximated)* | $0.28 | per arc after the first, `--chapter-workers` above 1 only |

These are averages over two real runs, so the prose figure already includes the
regenerations an ordinary run spends — budget for them rather than hoping. The
last two lines are not measured: no measured run has compacted or reconciled.
Compaction is priced from token arithmetic (Opus 5.5 list rates, the measured
average call's input, ~6,000 tokens out), and its count from the run that
crossed the budget after chapter nine and whose protagonist's `knows` passed
forty in chapter eight; the reconciliation audit at the measured audit call. `estimate` and the dry run say so on an `unmeasured` line, and
`--json` marks every line with its `basis` (`measured`, `derived`,
`approximated`).
An earlier version of this table was measured on two clean chapters and ran
2–3x low, which is the wrong direction to be wrong in.

**A run can land above the quoted high end.** The two measured runs came in
about ±7% either side of their average — same shape, same defaults, $19.53 and
$22.25. The low–high range `estimate` reports covers the arc count the outline
may choose, not that run-to-run variance in what a chapter costs, which is why
the web's suggested ceiling is the high estimate plus 50% rather than the
estimate itself.

Chapter prose dominates both. The chapter itself — 48 scenes of narration plus
image prompts — is under 10k tokens of JSON; the rest of a call's output is
reasoning, which is why effort moves wall clock more than anything else. On the
defaults a chapter averages ~11 minutes including its ledger, audit and rewrites.
`--timeout` defaults to 900 s here, not the 300 s used elsewhere; that is room
enough up to `high`, but an `xhigh` call already sits at the limit and needs
`--timeout 1800`.

### Effort: the biggest lever on wall clock

Effort defaults to **`high`** on `claude_cli`, pinned on every call. It has to
be: left unset, the CLI applies whatever your own Claude Code is set to
(`effortLevel` in `~/.claude/settings.json`) — the empty working directory keeps
project settings out, not user settings — and an `xhigh` chosen for interactive
work made every story call four times slower.

Measured on one real chapter prompt (Sonnet 5), identical inputs:

| `--effort` | chapter call | words (target 1,782) | cost |
| --- | --- | --- | --- |
| `xhigh` (what an unpinned run inherited) | ~15 min | on target | ~$0.95 |
| `high` | 8 min | 1,782 | $0.78 |
| `medium` | 3.6 min | 1,429 (−20%) | $0.36 |

```bash
mnp-story generate -p "..." --duration 1h --parts 2 --effort medium -o stories/x/
```

**`high` keeps the length at about twice the speed of `xhigh`.** `medium` is 4×
faster and writes short: a full two-part run at `medium` came in 20% under
length, part 2 at 44 minutes of a requested hour. The duration gate now catches
that and regenerates the short chapters, which spends back much of the time
saved. Override with `--effort` or `llm.effort` in YAML; it applies on both
backends (`claude_cli`'s `--effort`, the API's `output_config.effort`), and a
value the backend does not accept is refused before anything runs — by
`estimate` as well as `generate`.

---

## 9. What the bundle contains

```text
stories/tidecaller/
├── script.json              ← the contract; with bundle.json, all mnp-produce reads
├── transcript.txt           ← narration only; this is what you review
├── bundle.json              ← manifest: per-scene audio, image and clip hashes,
│                              gate verdict and the gate settings behind it,
│                              validated_at, spend, a manifest_hash seal, and
│                              for a part its number and the earlier parts'
│                              scene ids
├── validation_report.json   ← written by validate: the check behind its stamp
├── story_bible.json         ← world, cast, power system
├── outline.json             ← arcs, thread registry
├── continuity.json          ← the ledger as of the last chapter (phrase counts
│                              of 2+ only; the checkpoint keeps every count)
├── quality_report.json      ← every gate, its stats and findings; the repairs;
│                              contradictions a chapter shipped with, minor
│                              ones, and which chapters the audit read
├── originality_report.json  ← provenance statement and audit verdict
└── .work/
    ├── story_state.json     ← resume checkpoint
    ├── ch_NN.plan.json      ← per-chapter plans
    └── ch_NN.audit.json     ← per-chapter audit findings
```

`script.json` is deliberately denormalised — it carries the cast and the visual
style so production never opens `story_bible.json`. Every character's looks are
in it (`variants`: at most four per character, chosen for the part's own chapters
from the looks begun by its end — `v1` the blueprint's while it is drawn or
everything fits, then permanent changes the story made, ids story-wide) and every
scene names the look each character in it is drawn in (`character_variants`: the
latest carried look begun by it). A later part may carry an earlier part's look,
skip ids, or carry no `v1`. `continuity.json` holds every look as the record kept
it (`appearances`, with the scene each change happened at), and `mnp-story show
<bundle> --what cast` prints them under each character, saying which parts draw
each and marking one no part draws.

A bundle is judged stale by its content, not its clock, so one copied with `cp -r`,
`scp` or a git checkout — every mtime new — still loads, provided it was written
or validated by this version (its `bundle.json` carries `manifest_hash`). An older
bundle falls back to the mtime rule until it has been validated once.

A bundle copied without `.work/` is still valid for production; it just cannot be
resumed, and `validate` loses the chapter-to-arc mapping, so it lists the per-arc
half of the escalation check under `not_checked` and stamps `pass_with_warnings`
rather than passing it silently. Copied without its `outline.json`, it has no
thread registry — no record of which questions the story promised, or by which
part — so thread closure is not checked at all: listed under `not_checked`, and
the verdict `pass_with_warnings`, never a failure for a question raised in passing
or one a later part answers. A part copied away from its siblings still checks
its closures, against the earlier parts' scene ids its `bundle.json` records. An
earlier part copied that way is
still scoped by the `arc_id`s in its `script.json`, so thread closure and the final
tier are judged against its own arcs. A single-part story, or a story's last part,
always answers to the whole outline: deleting an arc's chapters from its
`script.json` fails the gates rather than shrinking what they check.

---

## 10. Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success (including `pass_with_warnings`) |
| 1 | Unexpected error — a bug; reported as `run.error` under `--log-json` and as the JSON error under `--json` |
| 2 | Config or usage error — bad flag, a config value or flag of the wrong type or out of range (named as `block.key` or `--flag`), a downward `--arcs` range, a plan a bundle cannot hold, a folder name not every platform can create, an `-o` that is a file or inside another story, an unreadable `--premise-file` or one given with `-p`, a `--log-level` other than `DEBUG`, `INFO`, `WARNING` or `ERROR`, `show` of a folder that is not there or without the file its view reads, no protected-names list found (`generate`, `outline`, `regen-chapter`, dry runs included) or an explicit names or banned-phrases path that does not exist, directory collision, `--resume` with no checkpoint or a checkpoint that does not match (`ResumeRefused`), any paid run with nobody at the terminal and no `--yes`, an `outline` over a checkpoint holding chapters, a `regen-chapter` the story cannot give (no checkpoint, a chapter not written, a part not written in full, hand edits elsewhere in its part, `--notes` over 2,000 characters), a refused `--renumber`, `--provider anthropic` without the `[anthropic]` extra or credentials (or a model id the API does not know), or a `claude` CLI too old for (or unaware of) the chosen model (run `claude update`, then `--resume`), or a story another program is writing (`StoryLocked`: `generate`, `outline`, `regen-chapter` and `validate` take one writer per story folder, §6) |
| 4 | Provider error: refused outright (bad request, auth — for `claude_cli`, a Claude Code CLI that is not logged in: run `claude` and log in, or use `--provider anthropic` — a model the API rejects; not retried), or a transient failure — overload, rate limit, timeout — that used up its retries (`--resume` once the provider recovers); a `.cmd` `claude` whose command line cmd.exe cannot take is refused before the call, exit 2 |
| 5 | Model output still failed schema validation, or a pass's own checks, after its repair round-trips — the arc outline still failing schema validation after its repair included; for `regen-chapter`, the new chapter was discarded and the draft stands |
| 10 | The provider says the account cannot pay: on `--provider anthropic`, a `billing_error` or HTTP 402 (`ProviderQuotaExceeded`) — add credit, then `--resume`. Not retried |
| 9 | `--max-cost` ceiling exceeded — raise it and `--resume` (for `audit`, re-run the `not_audited` chapters; for `regen-chapter`, its price is above the ceiling, and nothing was started) |
| 11 | Structural gate failed — or, under `--gate-failure fail`, any gate, and a story in parts stops after that part (§5); the bundle was written but is not shippable (for `audit`, a contradiction). Also an arc outline that parsed but still breaks a structural rule after its repair — tier ladder, arc count, threads, chapter total — before any chapter is bought |
| 12 | A bundle that cannot be trusted — `bundle.json` missing or malformed, a `bundle_id` that does not match, a newer `bundle_version`, a contract violation, a story root whose parts cannot be told apart (two folders claiming one part, parts of two stories and no `story.json`) or whose parts share a scene id — from `validate`, `audit` or `show` |
| 130 | Interrupted (Ctrl-C) — reported as `run.error` with the spend so far; `--resume` continues |

In a script, treat **11 as "read it before you ship it"**, not as a crash. The
bundle is intact and `bundle.json.gates.quality` says `fail`.

---

## 11. Driving it from a script

Every command that reports something takes `--json`, and the payload is the whole
of stdout — safe to pipe straight into `jq`. At a terminal without `--yes`,
`outline --json` and `audit --json` show the price and ask `Continue?` on stderr,
so stdout stays parseable; with `--log-json` as well they refuse (exit 2) and ask
you to pass `--yes`. Error output is redacted in every form — the JSON error
object, the plain line, `run.error`, even a bug's traceback — so a key in the
environment never reaches it.

```bash
mnp-story estimate --duration 3h --parts 3 --through-part 1 --json | jq '.estimate.high.usd'
mnp-story generate -p "..." -o stories/x/ --dry-run --json          | jq '.ceiling'
mnp-story outline  -p "..." -o stories/x/ --json                    | jq '.outline.arcs'
mnp-story validate stories/x/ --json                                | jq '.bundles[].verdict'
mnp-story audit    stories/x/ --dry-run --json                      | jq '.estimate.high.usd'
mnp-story audit    stories/x/ --json --yes                          | jq '.not_audited'
mnp-story regen-chapter stories/x/ --chapter ch_03 --dry-run --json | jq '.confirmation'
mnp-story show     stories/x/ --what cast --json
mnp-story show     stories/x/ --what gates --json                   | jq '.gates[].verdict'
mnp-story show     stories/x/ --what checkpoint --json              | jq '.checkpoint.continuation'
mnp-story schema   --json                                          | jq '.commands[].name'
mnp-story providers --json                                         | jq '.providers[] | {name, ready}'
```

A script that means to spend says so: every command that spends refuses, with
nobody at a terminal, unless it is given `--yes` (exit 2, naming it), and its
`--dry-run` is free.

Each payload carries a `schema_version`, currently **2**: version 1's
`estimate.usd` was the low end of a range whose high end the spend prompt quotes,
and `show --what bible|outline` printed the stored model bare.

- **`estimate --json`** — `plan`, and an `estimate` with `backend`, `model` (null
  when passes differ), `models`, `effort`, `measured`, `scope` (`through_part`,
  `chapters_priced`, `audit`, `originality_audit`, `remaining_only`), `low` and
  `high` (each `usd`, `calls`, `seconds`, `wall_clock`, `arcs`, `regenerations`,
  `lines`), and `confirmation_uses: "high"` — the end `generate`'s prompt quotes.
- **`generate --dry-run --json`** — the whole pre-flight: the same `plan` and
  `estimate` as `estimate --json` for the same flags, `premise` (as this process
  received it — compare it with what you sent), `writes` (the folder, or for a
  story in parts each part folder the run writes — `part_01/`, `part_02/`, … through
  `--through-part` — then `story.json`), `keeps` (the written parts a resume leaves
  exactly as they are, gated by an earlier call; `[]` otherwise), `replaces` (files
  already in `-o` the run would overwrite — an earlier outline's blueprint, or an
  unfinished run's checkpoint, which sets `checkpoint_replaced`, and
  `checkpoint_replaced_chapters`, the paid chapters in it), `removes` (the files
  `--force` deletes once the new story is written: the previous story's, which
  this run does not write over; on a resume, the ones such a run still owes; `[]`
  otherwise), `resume`, `confirmation` (`required`, `usd`, `calls`,
  `reason`: true for every new run, and for a resume only when it buys beyond its
  run's agreement, with the reason), and on a resume `checkpoint`
  (`chapters_written`, `spent_usd`, `calls`, `blueprint`, `outline`,
  `chapter_plans`, `agreed` — null for a checkpoint written before agreements were
  recorded — and `ceiling_inherited`), `repairs` (`max_regenerations` — 0 under
  `--gate-failure warn` or `fail`, which buy none — `priced_in`, and
  `gate_failure`), `lock` (who is writing the story now: `path`, `held`, `pid`,
  `command`, `since`, `this_process` — `outline` and `regen-chapter`'s dry runs
  carry it too), `pending_gates` (on a resume, the parts written in full whose
  gate rounds were cut short and run again: `parts`, `rewrites_left` and
  `up_to_usd` — not in the price, since a round rewrites only a chapter a quality
  gate fails; null when there are none), `stale_reconciliation` (the arcs a
  parallel resume checks again because a later rewrite changed the record they
  were checked on — in the price, under `reconcile`), `ceiling` (`max_cost`, `projection: under|over`, and `spent_usd`,
  what a resume's checkpoint has already spent against it), `checks`, every guard
  that ran and passed, and `not_checked`, the ones this invocation never ran (the
  checkpoint without `--resume`, protected names under `--no-name-gate`). On a
  resume the estimate prices only what the checkpoint does not hold
  (`scope.remaining_only`; a finished story prices $0), and the projection compares
  `spent_usd` plus that high end with the ceiling. A checkpoint the resume would
  refuse fails the pre-flight (`ResumeRefused`, exit 2) rather than being listed
  as checked. `--json` without `--dry-run` is refused: a real run's
  machine-readable form is `--log-json`.
- **`outline --dry-run --json`** — the same pre-flight for an outline, in the same
  shape (`"command": "outline"` says which): every guard `outline` runs before its
  first call plus the premise guard (`checks`: premise, output directory, config,
  arc range, duration, bundle contract, models, protected names, provider, effort,
  provider resolved, checkpoint, premise guard), the `plan`, the outline's price
  from the same estimate module (one figure; `low` and `high` differ only in
  `arcs`), `premise` as received, `writes` — the checkpoint `.work/story_state.json`
  last — and `replaces`,
  the outline files already in `-o` that the run would overwrite, because
  `outline` has no collision guard (`checkpoint_replaced` when one of them is a
  checkpoint). `confirmation.required` is true (it asks, like every paid
  command), `removes` is `[]`, and `repairs` is null: an outline writes no prose.
- **`audit --dry-run --json`** — the audit's pre-flight, in the same shape
  (`"command": "audit"`): `title`, `chapters` (the ones a call is bought for),
  `skipped` (nothing to audit them against yet), the `estimate` at the measured
  audit call, `confirmation` (required whenever a call is bought), `ceiling`,
  `gates` (as `audit --json` reports them), `writes: []` — an audit writes
  nothing — and `checks`.
- **`regen-chapter --dry-run --json`** — a regeneration's pre-flight, in the same
  shape (`"command": "regen-chapter"`): `bundle` (the part it rewrites) and `story`
  (the root), `chapter` (`chapter_id`, `title`, `arc_id`, `part` of `parts`,
  `index` of `total`, `scene_ids`, `words`, and `slot`, every id the new chapter
  may take, and `fingerprint`, the chapter as the checkpoint holds it, hashed:
  mnp-web reviews again a regeneration whose chapter changed since it was shown),
  `notes` as received, the `plan`, the `estimate` of one chapter
  (`scope.compaction` true when a compaction is due and priced), `confirmation`,
  `writes` (the part folder, `story.json` for a story in parts, the checkpoint),
  `keeps` (every other part), `replaces`, `replaces_edits` (a hand edit to the
  chapter itself, which it replaces), `checkpoint` (as a resume's pre-flight
  reports it), `repairs` (`max_regenerations`: its own allowance, 2, or 0 when the
  story's run recorded `--gate-failure warn` or `fail`; `priced_in`;
  `worst_case_usd` and `worst_case_calls`, every repair taken — what the ceiling,
  checked against the price, does not stop), `ceiling` (against its own spend,
  `spent_usd` 0), `gate_policy`, `later_parts`, `rekeys_images` (scenes of the
  part's other chapters whose image hash a part written before looks existed
  would re-key), `looks_selected` (characters whose looks the part carries only
  some of, which the new chapter may change), `checks` and `not_checked`. `outline` and `audit` carry
  `pending_gates: null` and `stale_reconciliation: []` too, one shape for all.
- **`outline --json`** — `bundle`, `plan`, `bible` (title, hook, tiers, cost of
  power, cast, originality verdict, warnings), `outline` (arcs with their part,
  the part split, threads with the part they close in), and the spend.
- **`audit --json`** — `verdict` (`clean`, `contradictions`, or `incomplete` when
  the ceiling stopped it), each audited chapter's major contradictions
  (`contradictions`), its minor ones (`minor_contradictions`) and warnings, a
  top-level `minor_contradictions` count (minors never move the verdict or the
  exit code), `skipped`, `not_audited`, the spend, and `gates` (`verdict`, `gates`,
  `not_checked`, `degraded`): the deterministic gates, re-run and reported, not
  stamped.
- **`validate --json`** reports **every** gate, not only the failures, each with the
  `stats` `validation_report.json` records for it, keeps
  `not_checked` separate from both — a gate that could not run is neither a pass
  nor a failure: missing evidence, the name gate with no list, a recorded setting
  this machine cannot honour — and prints the payload before exiting 11, so a
  failing run still tells you why. Each bundle also carries `degraded` (a bare
  pass lowered because something was not checked), `gate_settings` (what it was
  judged under), `content` (`changed_scenes`, `changed_audio`, `changed_images`,
  `hashes_split`, `added_scenes`, `removed_scenes`, `changed_variants`,
  `style_changed`), `variant_notes` (scenes whose choice of look production would
  guess at or that may be a slip — notes, never part of the verdict),
  `cast_promotable` (whom gate 10 would promote on the bundle's own scenes, in
  `cast_promotions`' shape — a note, never the verdict; §5), and under
  `--renumber` `relinked` and `cleared_citations`. On
  a story root the payload also carries `ignored` (each folder beside the parts
  that is not one of them, with `path` and `reason`) and `missing_parts` (parts
  `story.json` lists as written that no bundle claims — which keeps the story's
  `verdict` from a bare `pass`).
- **`show --json`** wraps what it shows: `{"schema_version": 2, "bible": {...}}`,
  and likewise `outline`, `cast` (each character with its `variants`: every look
  the latest part's `continuity.json` records, `v1` first, each with `parts`, the
  parts whose `script.json` carries it — `[]` for a look no part draws; the
  script's own looks when there is no `continuity.json`, and `[]` before any
  prose), `threads`,
  `gates` (one entry per bundle: the
  stamped verdict and the report behind it, read from disk, never re-run, and
  `stale`, why the stamp cannot be trusted — a missing `script.json` included),
  `chapter` (with `--chapter ch_NN`; on a story root it finds the part) and
  `closures` (one entry per bundle, or per part of a story root: each promised
  answer `continuity.json` closes — `thread_id`, `label`, the `scene_id` it cites,
  `chapter` — and a `problem` when the record does not parse; the citations the
  thread closure gate checks, so a cut that would leave one dangling can be named
  before it is made) and `checkpoint` (below).
- **`show --what checkpoint --json`** — what the story's `.work/story_state.json`
  holds, read from its content and never its file times, so a folder copied
  without them reads the same: `exists`, `readable` and `problem` (no checkpoint
  is `exists: false`, not an error); `kind` — `outline` (an outline's own, agreed
  for the blueprint and arc outline only), `prose`, or `unknown` — and `agreed`;
  `holds` (the passes, `chapter_plans`, `chapters_written`, `parts_gated`,
  `parts_delivered`, a `force_cleanup` still owed); `parts` (each `status`
  `written`, `partial` or `planned`, `gated`, `delivered`); `spend`; `identity` and
  `resume_flags` — the exact `generate` options a resume must be given
  (`premise`, `duration`, `parts`, `chapter_length`, `wpm`, `arcs`,
  `chapter_workers`, `through_part`, `no_audit`, `model`, `audit_model`); the
  `models` of each held pass; `resume` — `as_agreed` (what a resume within its
  agreement buys, counted as the run counts it) and `next` (the prose after an
  outline, or the next part), each with `work_left`, `buys_anything`,
  `needs_confirmation` and `reason`; `continuation` (`resume`, `prose`, `part`,
  or null); `folder` (each part's bundle against the checkpoint:
  `matches_checkpoint`, `edited_chapters`; `consistent`; `newer_than_bundles`,
  by the times written inside the files; `outline_files`); `regenerated`; and
  `lock`, who is writing the story now (§6), with or without a checkpoint.
- **`schema --json`** describes the CLI itself: every command with its `cost`, and
  every parameter's `flags`, `type`, `choices`, `default` and — on every command
  that reads `--config` (`estimate`, `outline`, `generate`) — the `config_key` it
  maps to; every key a `--config` file may carry, with `alias_of` for a key that
  is another name for one and `read_by`, the commands that read it; the defaults;
  the providers (a disabled one with its `reason`); the known models and effort
  levels. Every key is honoured. Build a form or a wrapper from this rather than
  from `--help`, and it keeps up with the CLI by itself. Plain `mnp-story schema`
  prints the same facts for reading.
- **`providers --json`** — which LLM backends this machine can use, each built as
  a run builds it and nothing sent: `default`, and per backend `name`, `label`,
  `bills` (what a run on it bills), `default`, `enabled`, `ready` and `detail`
  (why not, in plain words; never a secret or a path to one). `claude_cli` is
  ready once the CLI is found — a missing login shows only at the first call.

Spend is reported the same way everywhere: `spent_usd`, `calls`, `failed_calls`,
`unknown_cost_calls` — calls, such as timeouts, whose cost nobody could say — and
`assumed_usd`, what the ceiling assumes those calls cost (not included in
`spent_usd`). Every pre-flight's `ceiling` carries `assumed_usd` beside
`spent_usd`, and a resume's projection counts both.

Each gate entry in a `--json` report also carries `not_judged`: rules skipped
because the sample is too small (the repetition ratio under 5,000 five-word
phrases, the opener share under 200 sentences). Informational only — they never
affect the verdict, unlike `not_checked` — and `run.finish.not_judged` lists them
for a run.

A command that fails under `--json` still prints one object, and still exits
non-zero: `{"schema_version": 2, "error": "ConfigError", "detail": "...",
"exit_code": 2}`, with the spend fields as well once a run has begun. A bad flag
is `"error": "UsageError"` — one Click rejects before the command runs (`--parts
abc`, a mistyped option) included. Ctrl-C prints `"error": "KeyboardInterrupt"`
with `exit_code` 130, and any other unexpected error its class name with 1.
Without `--json` or `--log-json` you get Click's usage message instead.

### Following a long run

`--log-json` turns stderr into one JSON object per line, and that stream carries
progress as well as warnings. `generate`, `outline`, `audit` and `regen-chapter`
take it:

```bash
mnp-story generate -p "..." --duration 3h -o stories/x/ --yes --log-json \
  2> >(jq -r 'select(.event=="progress") | "\(.stage)\t\(.detail)"')
```

| Event | When |
| --- | --- |
| `run.start` | before the first paid call — so a crash still leaves a record of what began. For `generate` and `outline`, `chapters` is the whole story and `chapters_per_part` one video's; for `audit`, `chapters` is the list you passed to `--chapters`, or null; for `regen-chapter`, `chapter_id`, `part` of `parts`, `story` and `notes`. `audit` and `regen-chapter` carry `estimate_usd` too. `generate` also carries `ceiling_inherited` (the ceiling is the checkpoint's), `estimate_usd` (the high end of what this invocation buys) and `removes` (what `--force` deletes once the story is written; `run.finish` says what went, as `removed`) |
| `heartbeat` | at least every 60 s while `generate`, `outline`, `audit` or `regen-chapter` runs, and never after `run.finish` or `run.error` — one per call in flight, else one for the run: `stage`, `detail` and the `progress` position fields, `in_call` and `call_s` (seconds into the call in flight), `stage_s`, `elapsed_s`, `remaining_s`, `projected_finish` (UTC) and `pace`, and the spend so far. A chapter's prose is one silent call of eight to ten minutes; this is what tells a slow call from a hung one |
| `progress` | every pass boundary (`audit`: every chapter), and every part's gates: `stage`, `detail`, the spend so far, and where the pass is as fields — `index` of `total` with `arc_id` or `chapter_id`, `part` of `parts`, a gate `round` of `rounds` — so nothing has to parse `detail`. A chapter also carries `done` of `in_scope`: how far this invocation is through the chapters it writes, which is the progress to draw — `index` is the place in the story, and under `--through-part`, on a resume or with parallel workers it is not. Stage `compaction` follows each ledger compaction (`through`, `tokens_before`, `tokens_after`, `budget`, `facts_merged`, `facts_into`, `items_merged`, `items_into`, `chapter_id` or `arc_id`, and `compacted` — false, with `reason`, when the ceiling refused it or it failed); it happens inside a chapter, so the heartbeat goes on naming the chapter. Stage `reconcile` (parallel runs only) comes before each arc's reconciliation audit (`arc_id`, `index` of `total`) and each rewrite it asks for (`arc_id`, `chapter_id`) |
| `spend` | after every paid call, failed ones included: `stage`, `max_cost`, and the running spend — a chapter is three calls and ten minutes, so this is what keeps the total against `--max-cost` current between passes |
| `run.finish` | spend, calls, and the `exit_code` about to be used, plus per command — `generate`: verdict, chapters, words, parts, `pending_parts`, regenerations, warnings, `ceiling_reached` (this call's), `skipped_repairs`, `not_checked` (why a clean report is not a bare pass), `not_judged` (rules skipped for a sample too small; never in the verdict), `cast_demotions` and `cast_promotions` (as `quality_report.json` records them), `gate_stop` (where `--gate-failure fail` stopped: `part`, `withheld`, `reason`; null when it stopped nothing), `looks` (every look after the blueprint's the record holds: `character_id`, `name`, `variant_id`, `from_chapter`, `scene_id`, `appearance_delta`), `looks_carried` (per part, each character whose looks outnumber the four a bundle carries, as its `quality_report.json` `looks` records it, with `part`), `compactions` (how many this call made) and `reconciliation` (`arcs`, `not_reconciled`, `rewritten`, `unresolved`, as `quality_report.json` records it; `null` for a sequential run); `outline`: title, arcs, chapters, parts, warnings; `audit`: verdict, `audited`, `skipped`, `not_audited`, contradictions, `minor_contradictions` (a count), warnings, `gate_verdict`; `regen-chapter`: `outcome` (`kept` or `discarded`), `reason`, `verdict` (the part's, as its bundle now carries it), `not_checked`, `scene_ids`, `scenes_added`, `scenes_removed`, `words` (`was`, `now`), `closures` (each answer whose citing scene moved: `thread_id`, `label`, `was`, `now`), `later_parts` (`part`, `bundle`, `was`, `now`, `changed`, `findings`, `problem`), `warnings`, `skipped_repairs`, `ceiling_reached` and `story_spent_usd` |
| `run.error` | error type, detail, `exit_code`, and what had been spent — including a bad flag or a failed pre-flight before `run.start`, Ctrl-C (exit 130) and any unexpected error (exit 1) |

Without `--log-json` the terminal's progress lines carry the same running total
(`$2.31 spent (+$1.45 assumed) of $20.00`, the part in brackets only while calls
of unknown cost are assumed) once anything has been spent, and a dim `heartbeat`
line, which adds the same `(+$X assumed)`, says where a quiet run is and when it should finish.

Every `run.*` event names its `command`. Warnings and errors share the stream, and
nothing else does: an error, or the closing exit-11 explanation, is a JSON record
too, never a Rich line. Without `--log-json` none of this is emitted and you get
the ordinary terminal output, so there is no cost to a human run.

A line such as `ch_03 ledger attempt 1 failed schema validation: established_facts:
...` means one paid repair call, and names the field and the rule it broke — the
place to look if the same one keeps appearing.

Secrets never reach that stream: every log record passes a redaction filter that
replaces the value of `ANTHROPIC_API_KEY`, any `*_API_KEY`, `*_TOKEN`, `*_SECRET`,
`*_PASSWORD` or `*_PASSPHRASE` variable, `AWS_BEARER_TOKEN_BEDROCK`, each header in
`ANTHROPIC_CUSTOM_HEADERS`, and anything shaped like an `sk-...` key, with `[REDACTED]`.

### `mnp-web`: the same commands, from a server

```bash
.venv/Scripts/python.exe -m pip install -e packages/mnp-web
mnp-web serve --stories-root stories/            # http://127.0.0.1:8080
```

It is a supervisor over `mnp-story`, not a second implementation: it runs the
commands above as subprocesses and reads what they print and the bundles they
write.

**Archiving and deleting a story.** Each story in the Library offers **Archive**
and **Delete…** beside **Edit**. Archive moves the whole folder, every file in it,
into `.archive/` under the stories root. That folder is hidden, so the story leaves
the Library and no screen offers it a resume, an edit or a run. The **Archive** tab
(`/archive`) lists what is there, where each came from and when. **Restore** puts a
story back where it was, and is refused while a folder of that name is there.
**Delete…** opens a page that says what goes — kind, verdict, spend, how many files
and how large, the checkpoint — and deletes only once you type the folder's name.
Archived stories are deleted the same way. Nothing can be undone after a delete.
All of these act on a whole story only, never one `part_NN/`. They are refused
while a run is on the story or a terminal `mnp-story` holds its writer lock, and
for a folder that is reached through a link or holds one. A file another program
holds open stops a delete before anything is removed.

**Starting a story from the browser.** **New story** (`/new`) first asks which
LLM backend pays — radio buttons, one per run: `claude_cli` (the default)
bills your Claude Code login and `antigravity_cli` your Antigravity login, both
shown; `anthropic`, which bills per token to your Anthropic API credentials,
waits folded under **Other backend…**, opened only when it is the one chosen. Each says whether `mnp-story providers` reports it usable now. With
a preset chosen, the backend its `llm.provider` sets is pre-selected (asked of
`mnp-story`, which reads the preset) until you pick another; a continuation
pre-selects the backend the run it continues used. The choice is always sent as
`--provider`, and every review — a new story, a regeneration, an audit — names the backend and
what it bills. Then it asks for a premise, the duration of one part, the number of parts and a folder name under the stories
root (left empty, one is suggested from the premise; it is never a path). A switch
chooses **Outline only** — the blueprint and arc outline, $0.58 as measured (§8),
the habit this guide recommends — or **Full story**. Every other option of `outline`
or `generate` is under **Advanced**, grouped (story shape; model, effort and cost;
quality gates and repairs; originality and names; run control; config preset),
each typed from `mnp-story schema --json` with the CLI's default as its placeholder
and its `--help` text beside it. An option left empty is **not sent**, so the CLI's
default — or a preset's — applies. Only `--json`, `--log-json`, `--yes`,
`--dry-run` and `--resume` are not on the form: the server sets those itself, and
the form says why. The output folder must be a name every platform can create: a
Windows device name (`nul`, `con.txt`, `conin$`, `com¹`), a name ending in a dot or
a space, or one holding `<>:"/\|?*` or a control character is refused — by the web
and by `mnp-story` itself — and so is anything inside the `mnp-web` workspace. The
estimate beside the form follows it as you type: `estimate --json` for a full
story (given the chosen preset: `estimate` reads `--config`),
`outline --dry-run --json` for an outline (which needs the premise), and
`generate --dry-run --resume --json` when the form continues a folder, which
prices only what its checkpoint does not hold — each with the low-high price,
calls and time, whether the
figures were measured on this backend, model and effort or extrapolated, and the
ceiling the server will suggest. Without JavaScript, the **Estimate** button does
the same.

**What confirmation means.** Submitting the form spends nothing: it runs the free
pre-flight (`generate --dry-run --json` or `outline --dry-run --json`) and shows a
**review** — the plan, the price and which end of it the confirmation quotes (the
high end, as the CLI's prompt does), the checks that passed and the ones that did
not run, what it will write and which files already there it replaces, the files
`--force` deletes once the new story is written, what a resume keeps and why the CLI
wants it confirmed, the repair budget — or, under `--gate-failure warn` or `fail`,
that the policy buys no rewrite (and, under `fail`, that the first part to fail
its gates stops the run) — and the exact flags it will pass. The
ceiling field is prefilled with the ceiling you typed, else the chosen preset's
`llm.max_cost` (the run is always given `--max-cost`, which overrides the file),
else the high estimate plus `MNP_WEB_MAX_COST_MARGIN` (50%) — on a resume, what
the checkpoint has already spent plus that — and a checkpoint's own ceiling that
would stop the resume is not prefilled; the server requires one, and 0 does not
mean unlimited there. The run starts only when you tick "Start this run with a
ceiling of $X" and press Start. The page says what the ceiling is: the CLI checks
it before each planning pass and between chapters, not call by call (§6), so the
chapter in progress — one per parallel worker — can finish past it. That
confirmation — or, for a run priced at or under `MNP_WEB_CONFIRM_ABOVE_USD` when
it is above its default of 0 (at 0 every paid run is confirmed by hand), the
standing one that setting is — is the only thing that ever becomes `--yes`, which
the server passes to every run it admits that the CLI would ask about (with
nobody at a terminal the CLI spends nothing without it); a request can never set
it. Whether it is passed is the pre-flight's `confirmation.required` alone: a
confirmed resume within its agreement starts without `--yes`, since the CLI does
not ask about it. It is good for one run:
reloading the page, pressing Back or clicking twice lands on the run it started,
never a second — a second press while the first is still starting the run says so
and follows it there. If the price rose since the page was drawn, or you changed
the ceiling, the review is shown again with the new figure instead of starting.

**Buy the prose.** On an outline in the Library, on its Story screen, or on the Run
screen of the outline run, **Buy the prose** opens the full-story form as a resume
of that folder (`generate --resume -o <outline folder>`), filled in with the
premise and settings it was planned with — the premise, running time, parts,
chapter length, words per minute, arc range and model exactly as its checkpoint
records them (`mnp-story show --what checkpoint`'s `resume_flags`), wherever the
outline was run, and anything else (a preset, the provider, the timeout) from the
outline run's request when this server started it. The review prices only the chapter plans and prose, says the
blueprint and arc outline you reviewed are kept and not bought again, and asks for
its own confirmation. An outline written before `outline` kept a checkpoint cannot
be continued, and still opens a full story in a new folder, saying why. For a story
bought with `--through-part`, the Library row, the Story screen (and the planned
part's tab) and the Run screen of its last run offer **Buy part N** and **buy the
rest**, reviewed at the price of what they add. Both are resumes beyond what the
earlier run was confirmed for, so they always need the review's confirmation,
whatever `MNP_WEB_CONFIRM_ABOVE_USD` says. When `mnp-story` refuses a new story
because the folder holds a finished bundle, the form offers that folder's
continuation instead.

**The Run screen** (`/runs/<id>`) shows the command, the story, status, start,
elapsed and end times, progress by pass (blueprint, arc outline, chapter plans arc
by arc, chapter *n* of *m*, gate rounds), spend against the ceiling call by call,
and the warnings and errors it logged ("in the event stream"), then the verdict
with a link to the story — and how many warnings the story itself carries, as
`run.finish` reports them: its continuity notes, read on the Story screen's
Continuity tab, which are not the logged lines. A `generate` that
`--gate-failure fail` stopped says so (from `run.finish.gate_stop`): **Stopped at
part N**, the parts it left unwritten, and the ways on — fix that part on the Edit
screen and validate it, regenerate a chapter, or resume with `--gate-failure
regenerate`. While the
run goes it shows `mnp-story`'s heartbeat — the pass and the chapter or arc in
flight, the time into the current call, the projected finish and the pace — and
after more than five minutes with no event at all (NFR18) it says the run may be
stalled. In a story in parts, the chapter count between parts is what this run
has written so far. It is rendered from the run's event log, so it is complete
without JavaScript (it reloads itself every minute while the run goes); with it,
the page follows the event stream live and picks up where it left off after a
dropped connection. **Stop** asks first, then stops the whole process tree. A run
that stopped, failed or was interrupted after its first checkpoint offers **Review
a resume**, which is a new run with `--resume` and the same options, through the
same review and confirmation; one that ended before its first checkpoint offers
**Review starting it again** (the same request from the beginning); a run another
`outline` or `generate` has since run over offers neither, and names that run — a
regeneration or an audit on the folder since changes nothing here. A
`regen-chapter` or `audit` run that stopped or failed once it had started offers
neither too, since neither command resumes: start it again from the Story or
Edit screen. One that ended non-zero with its outcome reported — an audit that
found contradictions (exit 11), or one its ceiling stopped (exit 9) — says so in
the audit's own words, not as a crash. The review shows what
the checkpoint has already spent, which the ceiling counts, so the suggestion —
what it has spent plus what is left and the margin — is prefilled. A finished
outline run offers **Buy the prose**, and a finished run that left parts planned
offers **Buy part N** and **buy the rest**. An unfinished run this server has no
record of (one started in a shell: a folder with a checkpoint and no bundle, a
story in parts whose last run stopped partway through, or a single video beside
whose bundle a later `--force` run stopped) is resumed from its Library
row or Story screen instead: **Review a resume** there opens the full-story form
fixed to that folder, filled in from its checkpoint — the premise and every
setting its run was started with, and the last part it agreed to buy as
Through part — so a run started in a shell resumes as it was started;
`mnp-story` checks them again and refuses a resume that differs before its first
call. Started
into such a folder *without* resuming, a run would start over on top of the
checkpoint, and its review says so. **Runs** (`/runs`) lists the newest 500 runs,
newest first, with status, command, story, start, duration and verdict, and says
so when there are more. Closing the tab
stops nothing.

**Presets** (`/presets`) are `--config` files kept in the workspace
(`presets/<name>.yaml`) — `generate`, `outline` and `estimate` all read them:
create, edit and delete them there. The editor offers every key the CLI honours,
each typed like its flag and saying which commands read it when not all do
(`quality.*` are read by `generate` only); a key that is another name for one
(`story.target_duration_s`, `originality.premise_audit`) is listed, not offered.
A preset is saved only after `mnp-story generate --dry-run --json --config
<file>` has loaded it as a run would, so one it would refuse — an unknown key, a
value of the wrong type, a bad duration, a disabled backend — is never saved, and
the refusal names each `block.key`, one to a line, as the preset's (never the
temporary file it was checked as). Creating one never replaces another of the
same name, and saving an edit is refused if the file changed after the editor
opened it (in another tab, say): reopen it and edit again. **Use for a new story**
opens the form in its default mode, outline, with the preset chosen; choose one
under Advanced for either mode, and anything typed on the form overrides it. The
live estimate and the review both use it. A run is given a copy of
the preset as it was reviewed (`<workspace>/configs/<name>-<hash>.yaml`), not the
preset itself, so editing or deleting a preset later — while the run waits in the
queue, or before a resume — changes nothing it was confirmed with, and `argv.json`
still reproduces it.

**Editing a scene.** The **Edit** screen (`/story/<path>/edit` — **Edit** on a
Library row, **Edit the narration** on the Story screen, **Edit part N's
narration** on a part's tab) is §7's hand edit in a browser, one part at a time.
It lists every chapter and scene in order: the scene id and who is in it (with the
look each is drawn in, for a character with more than one — or `no look named`),
and each scene's narration and image prompt (folded under **Image prompt**) in a
box you can change — 10 to 600 characters of narration and 20 to 500 of prompt,
the contract's own bounds. Each scene saves on its own (**Save scene 0003**): only
that scene's changed fields are rewritten in `script.json`, the way `mnp-story`
writes the file, and nothing else in the bundle is touched — `transcript.txt`, the
Story screen and the gate report keep showing the validated text until you
validate. Empty text (an emptied box included), a control character, text past
the bounds and anything shaped like a key or password are refused, with what you
typed kept; a field that already holds something key-shaped is shown redacted and
is not editable here; text far past the bounds is not shown back — the page says
how long it was. **Cut this scene…**, confirmed, removes a scene and leaves its id
as a gap; a chapter already at the contract's minimum of five scenes (or a script
at twenty) keeps them. When the continuity record says the scene answers a
promised question — this part's, or a later part's, which may cite an earlier
part's scenes — the dialog names it (from `mnp-story show --what closures`): cut,
that answer cites a scene that is gone, and validation fails on thread closure
until it is answered again by hand — a scene added in its place does not take the
answer over.

**Add a scene after 0003…** opens a page for a new scene right after that one: its
narration and image prompt (the same bounds) and who is in it. Its id is the next
letter of the scene it follows that no scene of the story holds or has ever held —
`0003a`, then `0003b` (after `0003a` too: the letter is the number's, the place
the array's) — never one in another part, in a validated copy kept in
`.work/edits/`, among the earlier parts' ids a part's `bundle.json` records, or
cited by a promised answer (a scene cut by hand leaves its id there); with all
twenty-six taken it says so. The page names the id before you add it. It is drawn
in the beat of the scene it follows, and `plan.total_scenes` goes up with it, as
the contract checks; `validate` re-derives the rest. A chapter at the contract's
120 scenes, or a script at 2,000, takes no more.

**Change who is in it…** opens a page listing every character of the script: tick
who is in the scene (at most four, the contract's bound) and choose the look each
is drawn in — only the looks begun by the scene's chapter are offered (the
contract's own rule; a later one is listed as not offered), and a bundle written
before looks were recorded offers none. The look shown chosen is what the scene
already names; for someone new to the scene, the look the nearest earlier scene
draws them in — an earlier part's too — copied, unless a newer look has begun
since in an earlier chapter (that scene may be chapters back): then, and with no
earlier scene naming one, the latest look begun by the scene's chapter (the look
the chapter ends in, `Character.variant_for`), which is what production falls
back to — as it is when the nearest earlier scene is an earlier part's, in a look
this part does not carry. The page says which rule chose it. A
character the scene shows with no look named keeps "none named" unless you choose
one, so an unchanged form writes nothing. Whoever stays keeps their place in the
list. The image prompt is not changed: if it names someone you take out, edit it
too. A cast change redraws the scene's image and keeps its MP3. A character's own
appearance and looks are not edited here (§7, "Looks, by hand").

**Edit the title and cliffhanger…**, under each chapter's heading, changes both —
3 to 200 characters of title, at most 400 of cliffhanger. Every chapter but the
story's last owes a cliffhanger — a part's last too, when the story goes on — and
the form says so beside the box: emptied, it is refused until you tick **Leave it
without a cliffhanger**, and validate then reports the chapter under Chapter
endings (a soft check: at best pass with warnings, `fail` under `--strict` or a
run's `--gate-failure fail`). The story's last chapter owes none. A title or
cliffhanger changes no scene's MP3 or image; the banner names the chapter as
edited, and Validate says only text outside the scenes changed.

A save the filesystem refuses — `script.json` read-only, or held open by an
editor, a sync client or a virus scanner — is refused with what you typed kept;
one the server never answers is marked on its card as not saved.

The **banner** above the scenes says whether `script.json` is still what was last
validated. After an edit it counts the scenes edited since the last validation
(scenes added and cut said apart) and the chapters whose title or cliffhanger
changed, and says the bundle cannot be produced until it is validated —
`mnp-produce` refuses a script its stamp no longer describes — and each edited scene
says what production would make again: a narration edit re-records its MP3 and keeps
its image; an image-prompt edit redraws its image and keeps its MP3; either way the
scene's clip is made again, and a cut re-renders its chapter (a bundle stamped
before per-scene audio and image hashes cannot tell the two apart until it has been
validated once, and says so). The count compares `mnp_core`'s hashes of the file with
`bundle.json`'s, the check production refuses on.

**Undo.** Before the first edit after a validation the validated `script.json` is
copied into the bundle's `.work/edits/` (the ten newest copies are kept, and the
first one ever kept — the script as the run wrote it — besides). **Discard
unvalidated edits…** puts it back byte for byte, and the bundle is then exactly what
was stamped: no re-validation needed. Edits made outside the screen leave no copy to
go back to, and the banner says so. **Discard ends at Validate**, which stamps your
edits whatever the verdict — a failing one included. After that, **Restore the
version from before the last edits…** puts back the newest kept copy that differs
from the script (named on the page: `.work/edits/script.<UTC time>.json`); a cut
scene comes back. It is an edit like any other — the script it replaces is kept, so
Discard undoes it — and the bundle then needs validating. After a validation that
exits 11 the Validate page offers it first. By hand it is the same thing: copy that
file over `script.json`, then `mnp-story validate`.

**Validate** runs `mnp-story validate <bundle> --json` — free and offline — which is
what re-stamps. Its page shows the verdict; "exited 11" when the verdict is `fail` —
a structural check failed, or a soft one under a policy that fails soft checks too
(the run's recorded `--gate-failure fail`) — in which case the bundle *was*
re-stamped with your edits in it and now records `fail`, which `mnp-produce`
refuses; what production must make again — MP3s to re-record and images to redraw,
by scene id — and scenes cut or added; the plan counts it re-derived; its notes on
looks (`variant_notes`: a scene drawn in a look an earlier chapter replaced, one
showing a character with several looks and naming none, a `v1` that no longer
matches its character — notes, never the verdict), each with a link to that
scene's cast, and shown again on the scene's card until the next validation; whom
gate 10 would promote on this bundle's own scenes (`cast_promotable`, a note that
moves no tier and no verdict, §5); the whole gate report in words; and the way back to the version from before the edits
(above). For
a part of a story in parts it also runs a free `mnp-story validate <story>
--dry-run --json`, which re-stamps nothing, and lists every other part whose verdict
would now differ from its stamp — a cut here can fail a later part whose promised
answers cite the scene, without a byte of that part changing — each with its own
**Validate part N**. A part whose earlier parts have lost or gained a scene since it
was stamped says so on its Edit tab, its Story screen and the Produce screen, until
it is validated again. Validate is offered only when `mnp-story` is installed beside
the server (otherwise the screen says an edit cannot be validated there).
`mnp-story` runs from the directory `mnp-web serve` was started in, so it finds the
protected-names list and `.env` the way a shell there would — unless the server was
given one: `mnp-web serve --protected-names <file>` (or `MNP_WEB_PROTECTED_NAMES`)
hands every `mnp-story` it runs that list as `MNP_PROTECTED_NAMES`, wherever the
server was started; `MNP_PROTECTED_NAMES` in the server's own environment does the
same. With neither, the server says so when it starts, and the Edit screen says
whether a list is configured (never where it is). With no list found the name gate is
not checked and a clean verdict is `pass_with_warnings`, which the page explains.

Every form — save, cut, add, cast, chapter, discard, restore and validate — carries
a fingerprint of the `script.json` it was drawn from. If the file has changed since —
in another tab, in an editor, by a run — any of them but validate is refused and the
scene or chapter is shown as it reads now beside what you typed (or, on the add and
cast pages, with what you typed and chose kept): reload and edit again. (The file is
checked again just before it is replaced, so only the rename itself is unguarded.)
Validate goes ahead, since it only checks and stamps what is on disk, and says the
change it stamped was one the page never showed. Nothing is edited or validated
while a run is active on the story, and no run starts while an edit or a validation
is under way. Each save takes the story's writer lock (§6) around the write, so a
save or a Validate while another program is writing the story — `mnp-story` in a
terminal, a run another server started — is refused (409) with who is writing,
and nothing is changed. A run in progress, an outline, a bundle from a newer `mnp-story`, a
folder holding two stories, a part `story.json` does not list as finished, and a
bundle that will not read are shown with the reason and no editor — though a bundle
whose `bundle.json` reads and is a version this `mnp-story` knows can be validated,
which repairs the plan counts a hand edit put out of step and says what else is
wrong; the Library row and the Story screen link to it. A later `generate --resume`
leaves an edited bundle exactly as it is, so your edits survive it — a part whose
gate rounds a ceiling or a provider failure cut short included: once edited, its
rounds are not run again (§6) — but it writes the parts after it from its
checkpoint's copy rather than from your edit, and says so.

**Regenerate a chapter.** **Regenerate this chapter…** — under each chapter
heading of the Story screen's transcript, beside each written chapter of its arc
on the Outline tab, in each chapter heading of the Edit screen, and as
**Regenerate a chapter…** at the top of the Story screen — is §7's
`regen-chapter` from a browser. It is offered for a written bundle whose story
keeps its checkpoint (`.work/story_state.json`), and never while a run is going
on the story. Its page names the chapter and says what happens: written again from
its plan against the record as it stood before it, your notes first in the prompt
(at most 2,000 characters — the bound is read from `regen-chapter`'s own help, and
longer notes are refused before anything runs), audited and folded in its draft's
place with its scene ids kept, its part re-gated and re-stamped. The page asks
which backend to bill, the same radio buttons as New story, pre-selecting the one
the run that wrote the story used when this server started that run (its
`--provider`, or its preset's), else the default — and says which; the choice is
always sent. **Review the
price…** runs the free `regen-chapter <story> --chapter ch_NN --dry-run --json` and
opens a review: the price ($1.97 as measured, §8) and calls, the chapter and its
scenes, the notes as received, what it writes and leaves as it is, the later parts
it is checked against afterwards, its own repair allowance, when the new chapter
is discarded, and — plainly, at the top — **"Your hand edits to ch_NN are
replaced"** when that chapter differs from the copy `mnp-story` keeps in its
checkpoint: edited by hand since it was written, validated or not (validating an
edit does not protect it here). The price section says, besides the price, the
most it can spend with every repair taken, and names any pass no measured run has
made; a part written before looks existed says how many scene images writing it
again re-keys, and a part that carries only some of a character's looks says the
new chapter may change what its other chapters draw — the Run screen then counts
the scenes it did. The ceiling is required and is this regeneration's own: its price
is held to it before the call (a price above it is refused), and its repairs
inside the chapter can spend past it, up to that most; the suggestion is the price
plus the margin, never the story's spend. A refusal `mnp-story` gives — no
checkpoint, no protected-names list the server's children can find
(`serve --protected-names`), other chapters of the part or anything outside its
chapters edited by hand, a chapter not written — is shown on the form in its
words, and nothing is spent; the Story screen offers no **Regenerate this
chapter…** on a chapter whose part its checkpoint view says holds such edits, and
says why instead. Notes holding what looks like a secret are refused before
anything is priced. Only the review's confirmation starts it, with `--yes`, and
it is held to what the review showed: a hand edit made to the chapter while the
review sat open, the chapter replaced since by a regeneration confirmed from
another tab, or anything else the pre-flight now says differently about the
folder, opens a fresh review instead. The Run screen then says **Kept** — the part's new
verdict, scenes added or given back, the words before and after, any promised
answer whose citing scene moved, any later part whose verdict would change, with a
link to the new chapter — or **Discarded** with the reason (exit 5; the chapter as
it stood is kept and its bundle untouched). The Story screen reads the rewritten
bundle: the new chapter in the transcript, its part's re-stamped verdict, and the
regeneration in the gate report with the notes it was given. No run starts while
the Edit screen is saving or validating that story, and nothing is edited while it
runs.

**Re-run the consistency audit.** **Re-run the consistency audit…** at the top of
the Story screen and on its Continuity tab is `mnp-story audit` (§7) from a
browser, one bundle — one part — at a time: every chapter, or only the ones you
tick (after editing one, audit just that one). The page asks which backend to
bill, the same radio buttons as New story, pre-selecting the one the run that
wrote the story used when this server started that run (its `--provider`, or its
preset's), else the default — and says which; the choice is always sent.
**Review the price…** runs the free
`audit <bundle> --dry-run --json` and reviews the chapters it reads and any it
skips, the deterministic gates as the bundle stands (reported, never stamped), the
price and the required ceiling (checked between chapters: the chapter being read
can finish past it). It writes nothing to the bundle, so the server runs it with
`--json` as well and keeps its report — every chapter's contradictions, with what
each conflicts with and the suggested fix, and its continuity notes — in the run's
folder. The Run screen shows the verdict (**Clean**, **Contradictions** — exit 11
— or **Incomplete**, stopped at its ceiling), the counts from `run.finish` and
every finding; the story's Continuity tab shows the latest audit of that part run
from this server, which read the chapters as they were then. An audit run in a
shell writes nothing a screen could find, so it is not shown there. Nothing is
regenerated: fix what it found on the Edit screen, or regenerate the chapter, then
validate.

**What the checkpoint says.** Whose checkpoint a folder holds (an outline's, or
a prose run's), whether a run there stopped before it finished, what continuing
it buys and with which settings, and when it was last saved are
`mnp-story show <folder> --what checkpoint --json`'s answer (§11) — read from the
checkpoint itself, never from file times, so a story copied with `cp -r`, a zip
or a sync tool is labelled exactly as the original. The Library asks it for every
story with a checkpoint, in parallel on the first view and cached until the
checkpoint or a bundle beside it changes. With `mnp-story` not installed no
process is started. When it is installed but cannot answer, the failure is not
cached, so the next view asks again. Either way each such story says **its
checkpoint could not be read**, and offers no resume, prose or next part rather
than guess.

Three screens only read — nothing on them writes to a bundle, and none runs
`validate`, which re-stamps:

- **Library** (`/`): every story under `--stories-root` (nested up to three levels
  deep) — a single video, a story in parts, an `outline` bundle, a run in progress
  or interrupted, and anything that will not read, as a row saying what is wrong.
  Each shows its verdict, projected running time against the target, parts,
  chapters, words, spend and dates (the environment is on **Settings**, below).
  An outline folder carries the checkpoint `outline` writes; one
  whose checkpoint is a prose run's is a run in progress or interrupted —
  titled by the blueprint its checkpoint holds, with its spend so far, and the
  blueprint beside it named as an earlier outline run's unless it is that very
  blueprint (a `generate --resume` of the outline). A folder with a checkpoint
  and no file at all says whose it is. A folder holding both a story in parts and
  a single bundle at its root is listed as two stories, with no single verdict. A
  row offers what `generate --resume` would do there, as the checkpoint says it —
  **Review a resume** (with what the checkpoint holds and how many chapters are
  left), **Buy the prose**, or **Buy part N** — and says its checkpoint could not
  be read when it could not. An outline with no checkpoint at all (written before
  `outline` kept one) offers **Buy the prose** as a new story from the premise in
  its `plan.json`, and says so when that records none. A single video whose
  checkpoint is a later run's that stopped — a `--force` rerun — is a run to
  resume, as a story in parts is. A run this server is supervising has a row from
  the moment it starts, before its folder holds anything; a `generate --resume`
  writing the prose of the outline in its folder is titled by that outline and says
  so, once it has saved its checkpoint.
- **Story** (`/story/<path under the root>`): one story, one part at a time, in
  tabs — the **gate report** in plain language (what failed, what could not be
  checked, what passed, `validate`'s notes on looks, the repairs the run made,
  every chapter written again with `regen-chapter` — kept or discarded and why,
  with the notes it was given — any contradiction it shipped with, the
  reconciliation of arcs written side by side — the arcs checked, any not checked
  and why, the chapters rewritten, the findings left — who the cast-size check
  moved down or up a tier and what production then draws for them, and whom
  `validate` notes it would promote, which looks the
  part carries for a character who changed more often than a bundle holds, and
  how often the continuity record was compacted), the **transcript** in a reading
  column with chapter links, the **blueprint**, the **cast** — each character with
  every look the record holds, `v1` the blueprint's and each later one with the
  chapter (and part) it begins in, its change, its cue and the parts that draw it
  (one no part draws marked "recorded, not drawn"), read from the story's last
  written part, and a demotion or promotion said on the card — the **outline** with its threads and their
  deadlines and each arc's written chapters, the **originality** report, and the
  audit's **continuity** notes for that part, with the latest audit of it run from
  this server. Each chapter of the transcript and the outline links to
  **Regenerate this chapter…**, and the page to **Re-run the consistency audit…**
  (above). A record a bundle predates is left out rather than shown as none.
  Every tab is an ordinary link; HTMX only saves the reload.
- **Produce** (`/produce`): produce a validated bundle from the browser (§13). It says
  whether `mnp-produce` is installed and who narrates, and lists every bundle as
  production finds it. A ready bundle's **Review production…** shows `mnp-produce`'s own
  checks, price, time, disk and project; one confirmation starts it (a ceiling is
  required when it costs money), and the Run screen follows it. A production that
  stopped or failed offers a review of resuming its project. Narration, images and
  the video's finish are chosen on **Settings**: ElevenLabs or Kokoro (and Kokoro's
  voice); the image provider (and ComfyUI's checkpoint); burned-in captions and
  motion clips. **Ready to produce** — each part of a story in parts is its
  own bundle — means what `mnp-produce run --story <bundle>` will take: the
  contract reads, the stamp still describes the files (decided by content: one
  edited since its validation is not ready, and one merely copied with `cp -r` is —
  once its `bundle.json` carries `manifest_hash`, §7), and `bundle.json`'s verdict
  is pass or pass with warnings. Why a stamp no longer vouches for a bundle is told
  the same way here and on every other screen — never validated, `script.json`
  edited since, or a `bundle.json` newer than a stamp too old to tell a copy from an
  edit. **Not ready**
  gives each of the others with why — edited since its validation, never
  validated, failed, planned and not written, an outline, a run in progress, a run
  active on it now, unreadable — and a link to the Edit screen where validating is
  the way on. It also says what the screen will do once Stages 2–4 exist: an
  estimate and a confirmation, progress stage by stage, and the character sheets
  for you to review before any scene image is drawn from them. It starts nothing and
  needs neither program installed.
- **Settings** (`/settings`, the tab after Produce): the environment the server
  runs in, read-only — the stories root, which programs are installed, whether each
  backend can be used (`mnp-story providers`' answer, with what each bills, never
  with what it is configured; an `ANTHROPIC_API_KEY` there is said to be the
  `anthropic` backend's alone), how many runs may go at once, and whether every run
  must carry a cost ceiling. A backend `mnp-story` refuses is shown as disabled,
  with its reason, whatever keys are set. Change these with `mnp-web serve`'s flags,
  `MNP_WEB_*` variables, or the installed programs and their logins.

The verdict on each is always the one `bundle.json` carries now. After a hand edit
and a `validate`, `quality_report.json` and `story.json` still say what the run
found, so they are never shown as current; the gate detail comes from
`validation_report.json` when that is the check behind the stamp, and detail older
than the stamp is labelled as such. A script edited since its last validation gets
a banner, since `mnp-produce` will refuse it. The blueprint, cast and outline are
`mnp-story show --json`, cached until the files change; without `mnp-story`
installed those tabs say so and the rest still reads.

**Spend** is shown where the bundle records it: `bundle.json` for one video,
`story.json` for a story in parts (once — no call belongs to one part), `plan.json`
for an outline. A bundle written before spend was recorded says "not recorded".
Before a run has written its bundle, the Library and Story screens show what its
checkpoint records it has spent so far, and — when this server is running it —
what it has reported spending since, from its own event stream (a resume counts
what its checkpoint had spent).

What the screens are built on, and the rest of the backend, as JSON routes — all
under `/api`, so the screens own `/new`, `/runs`, `/runs/<id>` and `/presets`:

- `POST /api/runs` with `{"command", "options", "confirm", "confirm_usd",
  "confirm_effects"}` — options
  keyed by the parameter names in `mnp-story schema --json`, and checked against it
  (unknown names, wrong types, bad choices and a disabled provider are refused
  before anything runs). It returns at once; the run is a process, not the request.
  The review page's confirmation starts a run through the same function.
- **What a browser-started run must carry:** an output directory under
  `--stories-root` (a path that escapes it is rejected, never clamped), a
  `max_cost` above 0, and `"confirm": true` — every paid run needs it unless its
  priced high end is at or under a `MNP_WEB_CONFIRM_ABOVE_USD` set above its
  default of 0 (`audit` and
  `regen-chapter` are priced by their own `--dry-run --json` now, as `generate`
  and `outline` are; only a command with no pre-flight always needs it) — and so
  does a resume whose pre-flight says `confirmation.required`, whatever the
  threshold. A priced confirmation carries
  its number: the `428` answer quotes `confirmation_usd`, send it back as
  `confirm_usd`, and a run that now costs more than that — the options changed —
  is asked again. A confirmation covers what the run does to its folder too: the
  `428` also carries `effects` (the files `--force` deletes once the new story is
  written, the files it writes over, a checkpoint it replaces and the paid
  chapters in it) and their `effects_digest`. A run that deletes files or
  replaces a checkpoint must send that digest back as `confirm_effects` (`428
  EffectsUnconfirmed` until it does), and one whose folder has changed since —
  `428 EffectsChanged`, with the new facts — is not started; the review page does
  the same, opening a fresh review that says what changed. A confirmed request
  — or one admitted under `MNP_WEB_CONFIRM_ABOVE_USD`, the standing confirmation
  that setting is — is the only thing that becomes `--yes`.
  Every paid command is pre-flighted with its own `--dry-run --json` first, so the
  CLI's own refusals come back before anything is spent — among them a story
  another program is writing: when the pre-flight's `lock` names a holder other
  than this server or one of its runs, the run is `409 StoryLocked`, naming it
  (one of this server's own runs is `409 BundleBusy`). The output folder must
  be a name every platform can create and must not be inside the workspace (see
  New story above); a run whose folder holds a link out of the stories root is
  `409 LinkedOut`, since it would read or write through it; an over-long command
  line is `422 CommandTooLong`. For a `regen-chapter` the `428`'s `effects` also
  carry `replaces_edits` — the chapter's hand edits it replaces — and such a run
  needs `confirm_effects` too. An `audit` is run with `--json` as well, so its
  report is kept as the run's `stdout.log`.
- **Only its own pages can change anything.** A request that is not a read and
  comes from another site (`Origin`, `Sec-Fetch-Site`) is refused with `403`, and
  on loopback a request addressed to any name but `localhost`, `127.0.0.1` or
  `[::1]` is refused outright — a page you have open elsewhere cannot start, stop
  or resume a run. curl and scripts send neither header and are unaffected. Nor
  can such a page show this server's pages inside a frame and trick you into
  clicking them: every response carries `X-Frame-Options: DENY` and
  `Content-Security-Policy: frame-ancestors 'none'`.
- `GET /api/runs`, `GET /api/runs/{id}` (each run with `resume_offer` —
  `"resume"`, `"again"` or null — and `superseded_by`), `POST /api/runs/{id}/stop`
  (the whole process tree, `claude` included; `409 NotStoppable`, recording
  nothing, for a run whose process was never recorded), `POST
  /api/runs/{id}/resume` (a new run with `--resume` when the run left a
  checkpoint; when it left none — `resume_offer: "again"` — it is refused, `409
  NothingToResume`, unless the body says `"again": true`, since that buys the
  story over from the beginning at the full price, and the `428` then says so;
  `409 NotResumable` when a later run has taken over; nothing for a
  succeeded run — buy the next part with `POST /api/runs` and the whole request
  that planned the story, `--resume` added:
  `{"command": "generate", "options": {"premise": ..., "duration": ..., "parts":
  ..., "resume": true, "through_part": N, "output": ..., "max_cost": ...},
  "confirm": true, "confirm_usd": ...}`, every planning setting — premise, duration, parts, chapter
  length, words a minute, arcs, a model given to it — as the run that planned
  it, or mnp-story refuses it, free), and `GET
  /api/runs/{id}/events`, the `--log-json` stream as Server-Sent Events, replayed
  from the start, from `Last-Event-ID`, or from `?after=N`.
- `GET /api/schema`, and `POST /api/estimate`, `/api/dry-run` (`"command":
  "generate"` by default, or `"outline"`), `/api/validate`, `GET /api/show` — the
  free commands, answered directly. `/api/validate` and `/api/show` refuse a
  bundle holding a link out of the stories root (`409 LinkedOut`) — `validate`
  rewrites every part's contract files — and `/api/validate` on a bundle a run is
  writing is `409 BundleBusy`. A request FastAPI cannot parse is `422
  InvalidRequest`, naming each field and never quoting its value (a screen's
  address with a bad value, `/story/x?part=0`, gets the same as a page); so is a path
  longer than 1,024 characters. A request body over 256 KB, on any route, is `413
  TooLarge` before any of it is parsed. The `web` block
  of an estimate or dry run carries `suggested_max_cost` (on a resume, `spent_usd` plus
  `confirmation_usd` × (1 + margin)), `spent_usd`, `beyond_agreement` and
  `confirmation_required`.

Runs outlive the server: stopping or restarting `mnp-web` never stops one. On
startup it re-attaches to any run still going, and records one that ended while it
was down as finished (from its last event) or `interrupted` — with a resume
offered, never taken. A run that was still queued is marked `interrupted` too and
not started: that would be spending money nobody is watching.

Everything it keeps is in `--workspace` (default `.mnp-web/`, like
`--stories-root`'s `stories/` resolved against the folder the server is started
from — start it from another folder and it keeps another history, with none of
these runs, presets or pinned copies): `jobs.db`, the
presets (`presets/`) and the pinned copies runs were given (`configs/` — keep
them while any run started from one may still be resumed), and one directory per
run holding `argv.json` (the argv, working directory and a shell-ready
`command_line` — paste it into cmd.exe on Windows, or sh elsewhere, to rerun the
same thing; not PowerShell, which parses a line its own way. The `command_line`
has any secret the server knows — a key in a preset's model, say — replaced by
`[REDACTED]`; put it back when you paste. A premise or a regeneration's notes
holding what looks like a secret is refused before anything is priced: the run
would send it to the model and write it into the bundle and its checkpoint. `argv` is exact; its `env` says what
the child was given — the four fixed variables the server always sets
(`PYTHONIOENCODING`, `PYTHONUTF8`, `PYTHONUNBUFFERED`, `NO_COLOR`) with their
values, which are no secret and which a reproduction needs, and the rest by name
only, never a value — `from_settings` among it: `MNP_PROTECTED_NAMES`
when the server has a list, which a shell reproduction must set too),
`events.jsonl` (the child's stderr) and `stdout.log`. One server per workspace; a
second is refused. Settings come from flags or `MNP_WEB_*` variables:
`MNP_WEB_MAX_CONCURRENT_RUNS` (1-4, default 1; extras queue),
`MNP_WEB_REQUIRE_MAX_COST`, `MNP_WEB_MAX_COST_MARGIN`, `MNP_WEB_CONFIRM_ABOVE_USD`,
`MNP_WEB_PROTECTED_NAMES` (`--protected-names`: a file, or the server refuses to
start; given to every `mnp-story` it runs as `MNP_PROTECTED_NAMES`), and
`MNP_WEB_AUTH_PASSWORD`, which any `--host` but loopback requires (one of nothing
but spaces is refused at startup, on any host). With a password set the browser
asks for an HTTP Basic login: the username is `operator`, changeable with
`MNP_WEB_AUTH_USERNAME`. The server speaks plain HTTP only, so that password
crosses the network unencrypted — expose it only on a network you trust.

---

## 12. Troubleshooting

**`no protected names found`** — expected on a first run. The error lists every
path it tried; write your list to `config/protected_names.local.txt` (§1) or pass
`--no-name-gate`.

**`originality audit: structural resemblance to ...`** — the blueprint is rerolled
once with those resemblances named. If the warning repeats, the run continues and
`bundle.json.gates.originality` says `structural`: shape is not expression, so this
is your call, not the tool's. Read `originality_report.json` before you publish. If
the resemblance looks real, change the premise rather than the names — the audit is
describing the story's structure, which renaming does not touch.

**`already holds a finished bundle`** — `generate` will not overwrite a completed
story. Use `--resume` to continue an interrupted run (or buy the next part of a
`--through-part` story), `--force` to overwrite, or a different `-o`. `--force`
without `--resume` also deletes the previous story's `mnp-story` files the new run
will not write over — part folders of that story beyond the new part count, the
root bundle files when the story becomes one in parts, `story.json` when it
becomes a single video, old validation reports and `.work` sidecars — but only
once the new story is written: a run that fails, stops at its ceiling or is
interrupted first leaves the previous story whole, and the `--resume` that
finishes it deletes them then. `--dry-run --force` lists them under `removes`,
the prompt names them, and with nobody at the terminal `--yes` is required.
Files it did not write are left alone: nothing in a folder that is not an
mnp-story bundle, checkpoint or story index, no part folder of another story,
and nothing reached through a link out of `-o`.

**`--output ... is inside ...`** — `generate` and `outline` (and their dry runs,
and `mnp-web`'s form) refuse an `-o` inside another story: a folder under one that
holds a `bundle.json` or `script.json` (a bundle, or a part of a story in parts),
a `story.json`, an outline's `story_bible.json` or `outline.json`, or a run's
`.work/story_state.json`. A story written there is one nothing finds again — the
Library never looks inside a story, and the outer story gains a phantom part. Pick
a folder beside it; `-o` pointing at the story folder itself (to `--resume` or
`--force` it) is fine. An `-o` that is an existing file is refused the same way.

**`this resume buys more than its run was confirmed for`** — a resume from a
script or cron job is buying something the first run was not confirmed for (the
next part, the prose after an outline, a checkpoint from an older build). Run it at
a terminal to be asked, or pass `--yes` to confirm it.

**`Possibly stalled`** on the Run screen — no event for more than five minutes.
`mnp-story` sends a heartbeat every minute, so this means the process is gone or
the machine slept; an `mnp-story` older than the heartbeat is silent during a long
call anyway, and the banner says so. Stop the run and review a resume if it does
not recover.

**A pass times out** — chapter prose needs room. `--timeout 900` is the default for
`generate`; raise it further on a slow connection rather than lowering the chapter
size. Each call gets five attempts, so at 900 s one that hangs every time stops the
run after about 75 minutes (exit 4); `--resume` continues it with every finished
chapter kept. On the default `claude_cli` backend a machine that sleeps mid-run
costs nothing extra: a call that finished while it slept is kept, and one that
did not is retried. On `--provider anthropic` the `--timeout` clock counts the
time asleep, so a call the machine slept through is cut off when it wakes and
retried as one of its five attempts.

**`thread_closure` fails on a short test run** — expected and correct. A 2-chapter
run of a story planned for 15 has not reached its thread deadlines. Judge gates on
full-length runs.

**The story is competent but boring** — this is a premise problem, not a settings
problem. Go back to §3, add a price to the power, and reroll the outline.

---

## 13. Producing the video (`mnp-produce`)

`mnp-produce` turns a validated bundle into narrated, illustrated chapter videos and
one merged file. It narrates, draws, renders and merges for real. The image
provider is yours to choose (below): the free **placeholder** — a titled card per
scene, with the characters' reference sheets composited — is enough to hear the
story, check its pacing, captions and chapter markers, and see where every scene
falls, for nothing; Replicate, fal.ai and a ComfyUI server of your own draw real
art. **None of the three has yet made a live call from this project**, so their
prices are the vendors' list prices, not measured runs.

### Set it up

```powershell
pip install -e packages/mnp-core -e "packages/mnp-produce[kokoro]"
winget install Gyan.FFmpeg                 # FFmpeg 6 or newer, on PATH
mnp-produce kokoro-download                # Kokoro's model, ~340 MB, once (or Settings' button)
```

**Local AI tools live outside the project, shared.** Set `MNP_LOCAL_AI_DIR` in `.env`
(for example `MNP_LOCAL_AI_DIR=C:\AI`) and the managed ComfyUI goes in `C:\AI\comfyui`
and Kokoro's model in `C:\AI\kokoro`, where any other project can use the same files:
point another tool at that ComfyUI, or list its `models` folders in that tool's own
ComfyUI `extra_model_paths.yaml`. A short path without spaces is best: ComfyUI's portable
build nests deeply, and Windows paths stop at 260 characters. Unset, both go in the user
cache (`%LOCALAPPDATA%\mnp-produce`); `image.comfyui.install_dir` and
`tts.kokoro.model_dir` override either for one tool. Moving them later is a folder move
and a changed line in `.env`.

Narration comes from one of two providers, chosen with `--tts-provider` (or
`tts.provider` in a `--config` file):

- **Kokoro** runs on your machine: free, no key, about 5–6 seconds a scene on a
  12-core laptop CPU. `mnp-produce voices --tts-provider kokoro` lists its voices;
  set one with `tts.kokoro.voice` (default `af_heart`).
- **ElevenLabs** is the PRD's default: better and paid by the character. It needs
  `ELEVENLABS_API_KEY` and a voice (`ELEVENLABS_VOICE_ID` or `--voice-id`) in `.env`;
  `mnp-produce voices` lists the voices your key can use. `estimate` prices it at
  `tts.elevenlabs.usd_per_1k_chars` (0.20 by default) — set your plan's rate.

Images come from one of four providers, chosen with `--image-provider` (or
`image.provider`, or the web's **Settings**). Each draws a reference sheet per
character look first, then every scene conditioned on the sheets of the characters
in it:

- **`placeholder`** (the default): free titled cards, drawn on this machine.
- **`replicate`**: SDXL for the sheets and for scenes with nobody in them, and SDXL +
  IP-Adapter Plus Face for scenes with a character, conditioned on **one** sheet — the
  most prominent character's. Needs `REPLICATE_API_TOKEN`. Billed per GPU second: each
  prediction is booked at its own `predict_time` × `image.replicate.usd_per_second`
  ($0.000975, the L40S rate) — about $0.004 a sheet and $0.023 a referenced scene by
  the model pages' timings. The IP-Adapter model draws a 1024 square, which is cropped
  to 16:9 (1024x576); production upscales it in the Ken Burns pass.
- **`fal`**: FLUX Kontext — text-to-image for the sheets, Kontext with one sheet, or
  Kontext max/multi with two or more. Needs `FAL_KEY`. Booked at fal's list prices:
  $0.04 an image, $0.08 with two or more characters (`image.fal.usd_per_image`,
  `usd_per_multi_image`).
- **`comfyui`**: ComfyUI on your own GPU, free. **One click installs it**: Settings'
  **Install ComfyUI** button (or `mnp-produce comfyui-install`) downloads the latest
  Windows portable build for NVIDIA (it carries its own Python and PyTorch), the
  ComfyUI_IPAdapter_plus nodes, an SD1.5 anime checkpoint (Counterfeit-V3.0, the
  default `image.comfyui.checkpoint`) and the IP-Adapter Plus Face model with its image
  encoder — about 6.8 GB downloaded, some 9 GB on disk once unpacked, into the
  `comfyui\` folder of your shared local AI folder (below). Every file is checked against
  its published SHA-256;
  a download that breaks resumes, and running it again finishes an install that
  stopped. Windows with an NVIDIA GPU only. You never start it: a production that
  needs it starts it and stops it when the images are drawn (`image.comfyui.autostart`;
  its output in `comfyui.log` beside it). `mnp-produce comfyui-status` says what is
  installed. Your own server elsewhere works too — set `image.comfyui.base_url` and a
  `checkpoint` it has. SD1.5 renders at most `max_pixels` (896x512 at 16:9) and is
  upscaled; about 17 seconds an image on a 4 GB GPU. An SDXL anime checkpoint
  (Animagine XL 4.0 Opt, whose Open RAIL++-M licence permits commercial use of what it
  draws) was tried as the default and put back: its portraits were better, but,
  trained on tags rather than sentences, it lost more of each scene's action than SD1.5,
  at about a minute an image. To use it anyway, put its files in ComfyUI's models
  folders (`SDXL_MODELS` in `comfyui_setup.py` lists them) and set `checkpoint:
  animagine-xl-4.0-opt.safetensors`, `sampler: euler_ancestral`, `scheduler: normal`,
  `max_pixels: 1048576` and its quality tags as `positive_suffix`; a scene with characters uses the IPAdapter nodes (`ipadapter_preset`,
  default `PLUS FACE (portraits)`). One image at a time; a server that does not answer
  (and is not the managed install) stops the run (exit 3) naming the address.

- **`manual`**: you make the images yourself, in any tool — Google Flow (its Nano
  Banana image models read whole sentences and take reference images), a web app, a
  hand. Flow has no API a subscription reaches, so this is how it joins: a run narrates,
  then lists every image it needs in `03_images\inbox\REQUESTS.md` (and `requests.json`)
  — the file name to save it under, the prompt, the shape (1:1 portraits, 16:9 scenes)
  and, for each scene, the character portraits to attach — and stops before the video,
  spending nothing. Make the portraits first, then the scenes with them attached; save
  each in that `inbox` folder under its name (`.png`, `.jpg` or `.webp`), and run the
  production again (`--resume --project <it>`, or the Produce screen): it imports what
  is there, centre-cropping anything off 16:9, asks again for anything still missing,
  and goes on to the video. A list is cleared once every image is in.

`mnp-produce providers` says which are ready (a key set, a checkpoint chosen) without
calling anything — and, for one an install of its own would make ready, which command
does it: on the web's Settings screen that is a button (**Download Kokoro's model**,
**Install ComfyUI**), run as a job the Run screen follows, which you can stop and start
again. Changing provider redraws every image of a production already
begun, which `--resume` refuses without `--force`.

### Check, price, produce

```powershell
mnp-produce validate --story stories/tidecaller/part_01 --tts-provider kokoro
mnp-produce estimate --story stories/tidecaller/part_01 --tts-provider kokoro
mnp-produce run      --story stories/tidecaller/part_01 --tts-provider kokoro
```

`validate` checks the bundle (its contract, that its stamp still describes it, a
verdict other than `fail`), the config, FFmpeg, the providers and free disk, and
names every problem at once. `estimate` gives cost, time and disk with no call;
every time figure is labelled projected. A story told in parts is produced one part
at a time: give `--story` a `part_NN` folder.

`run` writes a project under `projects/` (`-o` to choose): narration in `02_audio/`,
reference sheets and scene images in `03_images/`, and in `04_output/` the
loudness-normalised chapters, `final_video.mp4`, `captions.srt` (and one per
chapter), `chapters.txt` (paste-ready YouTube markers), `metadata.json`,
`transcript.txt`, `thumbnail.jpg` (1280x720, the sharpest scene image showing the
protagonist) and `characters.md` (the cast with each look's appearance and reference
sheets, and the line saying the story is AI-generated). A run that costs money shows its price and asks first; with no
terminal it needs `--yes`. A free run (Kokoro and placeholder art) just goes.

Measured on chapter 1 of a real bundle (48 scenes, 9 min 33 s of video) on a
12-core laptop: narration about 4.5 minutes with Kokoro, images a second, and the
1080p render about 7.5 minutes — about 12 minutes in all, for $0.

### Finishing the video

- **Burned-in captions**, `--burn-subs` (`chapters.burn_subs`): every published chapter
  shows its narration as captions (`chapters.subtitle_font_size`, 18 by default). Free,
  but the loudness pass then re-encodes the picture instead of copying it, which takes
  about as long as the chapter's render did. The `.srt` files are written either way.
- **AI motion clips**, `--motion` (`motion.enabled`): a few scenes open on a few seconds
  of animation made from their image, then continue on the clip's last frame under Ken
  Burns. **Paid**, through fal.ai (`FAL_KEY`): the default model is LTX Video 0.9.8
  distilled, about 5 seconds a clip at $0.02 a second — $0.10 a clip
  (`motion.usd_per_clip`), about a minute each. Which scenes move is `motion.select`
  (`climax`, the climax scenes, and/or `opener`, each chapter's first), at most
  `motion.per_chapter` (1) a chapter and `motion.max_clips` a run; a scene whose image
  is held across several scenes never moves. `estimate` lists them as their own line.
  Another fal model is a config change: `motion.endpoint`, `motion.image_field`
  (`start_image_url` for Wan) and `motion.inputs`, sent as they are. A clip that fails
  is a warning, and its scene moves under Ken Burns as every other does.

### Narrowing and resuming

`--chapters 1-3` (or `ch_04`) and `--scenes 0004-0010` narrow a run; `--only
tts,images` and `--skip assembly` choose stages (`tts`, `characters`, `images`,
`motion`, `assembly`). Loudness is measured across the
whole story, so publishing and the merge wait until every chapter is rendered: a
run of one chapter leaves its render in `05_work/` and says so.

`run --resume --project <dir>` continues a project and redoes nothing whose source
is unchanged: an edited narration remakes that scene's audio and clip, an edited
image prompt its image and clip, nothing else. A config change that would remake
finished work (another voice, another seed salt) is refused without `--force`.
`--review-characters` stops after the reference sheets so you can look at them
before every scene is drawn from them.

### From the browser

`mnp-web`'s **Settings** tab chooses, for every production it starts, who narrates
(ElevenLabs or Kokoro, and Kokoro's voice), who draws (the image provider, and
ComfyUI's checkpoint and address) and how the video is finished (burned-in captions,
motion clips); they are kept in `produce.yaml` in the server's workspace, which you can
also pass to a shell run with `--config`. The **Produce** tab
lists the bundles ready to produce; **Review production…** shows the price, checks,
time, disk and project before anything starts, and one confirmation starts it.

---

## Known limits

- **No real image or motion provider has run live from this project.**
  Replicate, fal.ai, ComfyUI and the motion clips are built and tested against the
  vendors' documented APIs over recorded replies; their prices are list prices.
  Consistency QA is not built, so the thumbnail is chosen by sharpness alone and
  `characters.md` reports no consistency figures; nor are the `regen-*` commands or
  `mnp run` (both halves chained).
- **Nothing checks that chapter 1 opens on the hook.** The first scene is asked
  to open on the blueprint's hook (§4); no gate verifies it, so read it.
- **The longest verified end-to-end runs are 10 chapters in two 1h parts** —
  two of them on the defaults, $19.53 and $22.25, each over 49 calls in about
  two hours, neither failing a gate (courier_of_secrets finished
  `pass_with_warnings`). No single live run has yet
  written a 15-chapter part or a 3h story; the larger figures in §8 are scaled
  from those runs' averaged per-pass costs.
- **`generate --resume` continues an outline only in its own folder, planned the
  same way.** Change the premise, duration, parts, chapter length, words per
  minute, arc range or the outline's model and the resume refuses; a plain
  `generate` there starts over and writes its own blueprint and outline over the
  ones you read (`--dry-run` lists them under `replaces`). An outline written
  before `outline` kept a checkpoint cannot be continued at all.
- **A resume without `--max-cost` inherits its run's ceiling**, which may be too
  low for what a wider resume adds (the next part, say). The prompt and the dry
  run warn, and the run stops at the ceiling rather than overspending.
- **Compaction and the reconciliation audit are not measured.** Compaction has
  made one live call (a list compaction in the iron_shadow run, $0.30);
  reconciliation has run offline only. Both are priced from token arithmetic
  (compaction) or the measured audit call (reconciliation), marked `unmeasured`
  wherever a price is shown. A merged fact is a summary: a detail it leaves out is no longer in the
  prompt, though `continuity.json` keeps it (§5).
- **Reconciliation reads the record, not the prose.** An arc written in parallel
  is checked against the arcs before it by what it established; a contradiction
  its extraction did not record is not seen (§6, "Writing arcs in parallel").
- **A look changed in a parallel arc is not seen by the arcs beside it.** With
  `--chapter-workers` above 1 each arc is written from its own record, so an arc
  does not know a scar an earlier arc gave someone until the records are merged
  (in story order) at the end. A look it records is whole — the blueprint's plus
  its own change — so where it changes the same character, it drops the earlier
  scar from there on: the reconciliation audit is shown both whole looks and
  flags that, and its rewrite of the chapter extracts the look again against the
  merged record. With the audit off, stopped at the ceiling or failed, the merged
  look stands as written — check a later arc's looks by hand (§6, "Writing arcs in
  parallel").
- **A reconciliation a later rewrite made stale is not reported as done.** A gate
  round or a regeneration of an earlier arc's chapter after the check can put on
  the record what the later arc was checked against; `quality_report.json` then
  lists the arc under `not_reconciled` with why, and a resume of an unshipped
  part checks it again, priced for it.
- **A bundle carries four looks per character.** A character who changes more
  often within one part is drawn behind the story where a look was not carried —
  never ahead of it — and `generate` and `quality_report.json` say by how much.
  More looks per bundle would be one line in the contract; that is not decided.
- **`regen-chapter` rewrites a part from the checkpoint.** It refuses a part whose
  other chapters, title, style block, characters or looks you edited by hand —
  validated or not — (regenerating would revert them), so regenerate before
  editing; in a story in parts it discards a new chapter whose looks would reach
  a later part, which it leaves exactly as it is; it cannot regenerate a chapter of a part not yet
  written in full, or of a bundle copied without its story's `.work/`. A later
  part it leaves citing a scene the old chapter answered in is named, not
  rewritten: `validate` re-checks it, and a regeneration that keeps the answer in
  the same scene fixes it. A regeneration of a parallel story's chapter does not
  re-run the reconciliation audit.
- **`mnp-web` edits what a scene says and shows, and a chapter's title and
  cliffhanger — not the cast itself.** Its Edit screen changes a scene's narration,
  image prompt, cast and looks, adds a scene after any other and cuts one, but
  does not rename a character, change a character's appearance or looks (`v1` and
  later), move a scene to another chapter, add one before a chapter's first scene
  (add it after the previous chapter's last and it joins that chapter), or change
  which scene a promised answer cites — `continuity.json` is mnp-story's, so a cut
  a closure cites is undone by Discard or Restore, not re-pointed. Those are hand
  edits to `script.json` (§7).
- **`mnp-web` shows only the audits it ran.** An audit writes nothing to the
  bundle, so the Story screen's latest audit is the latest one run from that
  server, kept with the run; one run in a shell leaves nothing there to show.
- **Without `mnp-story` beside it, `mnp-web` offers no continuation.** What a
  checkpoint holds is `mnp-story show --what checkpoint`'s to say; with it not
  installed the Library says each checkpoint could not be read, and offers no
  resume, prose or next part.
- **`validate` rewrites `script.json`, `transcript.txt`, `validation_report.json`
  and `bundle.json`** — a note you added to `transcript.txt` is overwritten —
  and with `--renumber` also re-points the scene ids cited in `continuity.json`,
  `.work/*.audit.json` and `quality_report.json`'s findings.
  `quality_report.json` and `story.json` keep the verdict the run found; read the
  current one from `bundle.json` (the web screens do). A part kept from an earlier
  `--through-part` call likewise keeps the report it was written with, so its
  story-wide sections (warnings, `audited_chapters`) cover only what was known
  then.
