"""A stand-in for `mnp-story`, for the mnp-web supervisor tests. PRD 12.9.

It speaks the CLI's contract and nothing else: the free `--json` commands print
one object on stdout (an error object and a non-zero exit on refusal), and a
run replays a recorded `--log-json` stream on stderr with small delays. That
is the whole point of NFR19 — a stable event contract is testable without a
model, a key or a cent — and it keeps every web test offline by construction:
this file cannot call anything.

    schema --json           the real schema, from $MNP_STUB_SCHEMA
    providers --json        each backend's readiness in the CLI's shape:
                            claude_cli ready, anthropic without credentials,
                            changed by $MNP_STUB_PROVIDERS (`STUB_PROVIDERS`)
    estimate --json         a canned price ($MNP_STUB_HIGH_USD, default 2.5;
                            marked unmeasured when $MNP_STUB_UNMEASURED is set)
    generate --dry-run --json
                            a canned pre-flight; refuses like the CLI for a
                            `stub:refuse` premise, for --resume with no
                            checkpoint, for an output holding script.json
                            without --force or --resume, for a --config
                            file containing the word "refused", and with a
                            ResumeRefused for a --resume whose premise is not
                            the checkpoint's `premise` (when it records one).
                            A resume is priced for what is left
                            ($MNP_STUB_RESUME_USD, default the high price),
                            reports the checkpoint's facts, inherits its
                            agreed ceiling when it names none, and says in
                            `confirmation` whether it buys beyond what its
                            run agreed (`agreed` in the checkpoint, as the
                            CLI records it). Under --force it lists `removes`.
    outline --dry-run --json
                            the same for an outline ($MNP_STUB_OUTLINE_USD,
                            default 0.57), refusing a `stub:refuse` premise
                            and a folder whose checkpoint holds chapters
    audit --dry-run --json  the audit's pre-flight: the chapters asked for
                            (--chapters), else the bundle script's, else four,
                            at $MNP_STUB_AUDIT_USD (default 1.12), nothing
                            written; refusing a chapter the script lacks
    regen-chapter --dry-run --json
                            one chapter at $MNP_STUB_REGEN_USD (default 1.97),
                            refusing a bundle named *nocheckpoint* as the CLI
                            refuses a story with no checkpoint, notes past
                            2,000 characters, and a part whose other chapters
                            were edited since its stamp; `replaces_edits`
                            names the chapter when only it was
    validate --json         pass, or fail with exit 11 for a bundle named *broken*
                            (or with $MNP_STUB_VALIDATE_FAIL set), in the CLI's
                            full shape: every gate, not_checked, gate_settings,
                            content and plan_drift. Without --dry-run, a real
                            bundle is re-stamped as validate does it — hashes,
                            validated_at, the verdict, validation_report.json —
                            through mnp_core alone, and `content` says what
                            changed against the old stamp. $MNP_STUB_VALIDATE
                            names a JSON file whose fields replace the entry's.
                            A story root (part_NN/ bundles) is answered part by
                            part, as the CLI does; $MNP_STUB_VALIDATE_PARTS is
                            JSON giving a part folder's verdict
                            ({"part_02": "fail"}), which fails its
                            thread_closure.
    show --json             a wrapped view: for `--what bible`, the bundle's own
                            story_bible.json when it has one; for `--what
                            closures`, the closed threads of its continuity.json;
                            for `--what cast`, the blueprint's characters with
                            every look its continuity.json records (else the
                            looks its script.json carries), each with the parts
                            that carry it, in the CLI's shape;
                            for `--what checkpoint`, the view of the folder's
                            checkpoint in the CLI's one shape (`checkpoint_view`
                            below says what it derives, and a `view` key in the
                            checkpoint overrides any of it)

`validate` reports `variant_notes` as the CLI does — through the story side's
own `appearance.variant_notes`, imported only for a script whose cast carries
looks — in its answer and in validation_report.json.

A run (`generate`, `outline`, `audit`, `regen-chapter`) picks its behaviour
from the premise, or from $MNP_STUB_SCENARIO when there is none:

    stub:ok          replay the recorded stream, exit 0: for `outline`
                     tests/fixtures/outline_events.jsonl, for any other run
                     tests/fixtures/story_events.jsonl — both recorded from
                     a real in-process run (`tests/test_story_events_fixture`
                     records them again, and fails when they fall behind)
    stub:hang        replay up to the first chapter, then block until killed
    stub:grandchild  also start a grandchild that writes its pid to
                     <output>/grandchild.pid, then block until killed
    stub:error       a run.error (ProviderError, exit 4)
    stub:crash       a traceback on stderr, no terminal event, exit 3
    stub:structure   run.finish with verdict fail, exit 11
    stub:secret      log $MNP_STUB_SECRET_NAME's value, as JSON and as raw text

With $MNP_STUB_RELEASE set, `stub:ok` stops after its first event until that
file exists, so a test can decide when a run ends rather than race it. The
recorded stream carries `heartbeat` events, as a real run does every minute.

With $MNP_STUB_WRITES set, a successful `outline` writes what the real one
does into its folder — the blueprint, arc outline, plan.json and the
checkpoint (`agreed.scope: outline`) `generate --resume` continues. With
$MNP_STUB_PENDING_PARTS set ("2,3"), `generate`'s run.finish reports those
parts as still planned, as a `--through-part` run does.

`regen-chapter` and `audit` runs end as those commands do. A regeneration
keeps its chapter — rewriting the chapter's narration in script.json, the
transcript and the stamp, as the CLI writes its part again — and reports
`outcome: kept` (exit 0); with $MNP_STUB_REGEN_DISCARD set it is discarded
with that reason, the bundle untouched (exit 5). An audit reports `clean`
(exit 0), or with $MNP_STUB_AUDIT_FINDINGS set (a JSON object: chapter id ->
list of contradiction texts) `contradictions` (exit 11), and under --json
prints its report on stdout as the CLI does.

A paid run without `--yes` asks "Continue?" exactly when the real one does —
every `outline`, `audit` and `regen-chapter`, and a `generate` that is a new
run or a resume beyond what its run agreed — when stdin is a terminal, and
aborts on end-of-file; with no terminal it is refused (exit 2), as the CLI
refuses it. So a supervisor that hands its child something that looks like
a console, or forgets `--yes`, fails here as it would for real.

Every invocation is appended to $MNP_STUB_LOG, when set, with its argv, cwd and
the environment variables the tests check.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
STREAM = HERE / "story_events.jsonl"
#: What a real `outline --log-json` writes: no chapters, and its own finish.
OUTLINE_STREAM = HERE / "outline_events.jsonl"
DELAY = float(os.environ.get("MNP_STUB_DELAY", "0.005"))
#: A hung stub still ends eventually, so a test bug cannot leave it forever.
HANG_LIMIT_S = 60.0
WATCHED_ENV = (
    "NO_COLOR",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_BINARY",
    "CLAUDE_EFFORT",
)


def parse(argv: list[str]) -> tuple[str, dict, list[str]]:
    command, opts, positional = "", {}, []
    for arg in argv:
        if arg.startswith("--"):
            key, sep, value = arg[2:].partition("=")
            opts[key] = value if sep else True
        elif arg.startswith("-") and len(arg) == 2:
            opts[arg[1:]] = True
        elif not command:
            command = arg
        else:
            positional.append(arg)
    return command, opts, positional


def log_invocation(argv: list[str]) -> None:
    target = os.environ.get("MNP_STUB_LOG")
    if not target:
        return
    entry = {
        "argv": argv,
        "cwd": os.getcwd(),
        "pid": os.getpid(),
        "env": {k: os.environ.get(k) for k in WATCHED_ENV},
    }
    append_line(target, json.dumps(entry))


def append_line(target: str, line: str) -> None:
    """One whole line appended to `target`, under a lock.

    Several stubs run at once (the Story screen asks for its `show` views in
    parallel), and on Windows an append is a seek to the end and then a
    write: two processes could land on the same end, and a line was lost or
    torn, which a reader then failed to parse."""
    data = (line + "\n").encode("utf-8")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0))
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            try:
                os.write(fd, data)
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            os.write(fd, data)
    finally:
        os.close(fd)


def say(payload: dict, code: int = 0) -> None:
    print(json.dumps(payload, indent=2))
    sys.exit(code)


def refuse(detail: str, error: str = "UsageError", code: int = 2) -> None:
    say({"schema_version": 2, "error": error, "detail": detail, "exit_code": code}, code)


#: `providers --json`'s entries, in the CLI's shape: the Claude Code CLI found,
#: no Claude API credentials, and each backend's `credentials` sentence (what
#: it does with Claude API credentials in .env or the environment).
#: $MNP_STUB_PROVIDERS (a JSON object: backend -> fields) replaces any of it;
#: a backend the schema file publishes as disabled is reported disabled, as
#: the CLI reports it.
STUB_PROVIDERS = {
    "claude_cli": {
        "label": "Claude Code login",
        "bills": "your Claude Code login: the plan or account the `claude` CLI is "
        "signed in with",
        "default": True,
        "billing": "login",
        "ready": True,
        "detail": "the Claude Code CLI was found; whether it is logged in is known only "
        "at the first call",
        "credentials": "It does not use ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or "
        "ANTHROPIC_BASE_URL, even when one is set in .env or the environment: mnp-story "
        "leaves them out of the claude CLI's environment, so a run on it bills the Claude "
        "Code login alone. They are used only by a run on the anthropic backend.",
    },
    "codex_cli": {
        "label": "Codex CLI",
        "bills": "your Codex CLI account",
        "default": False,
        "billing": "login",
        "ready": True,
        "detail": "Codex found.",
        "credentials": None,
    },
    "antigravity_cli": {
        "label": "Antigravity login",
        "bills": "your Antigravity login: the plan or account the `agy` CLI is signed in with",
        "default": False,
        "billing": "login",
        "ready": True,
        "detail": "the Antigravity CLI (agy) was found; whether it is signed in is known "
        "only at the first call",
        "credentials": "It does not use GEMINI_API_KEY or GOOGLE_API_KEY, even when one is "
        "set in .env or the environment: mnp-story leaves them out of agy's environment, "
        "so a run on it bills the Antigravity login alone.",
    },
    "anthropic": {
        "label": "Anthropic API",
        "bills": "per token, to your Anthropic API credentials (ANTHROPIC_API_KEY, "
        "ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile)",
        "default": False,
        "billing": "per_token",
        "ready": False,
        "detail": "no Claude API credentials were found: set ANTHROPIC_API_KEY (in the "
        "environment or .env), or run `ant auth login`",
        "credentials": "It uses the Claude API credentials the Anthropic SDK resolves "
        "(ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile), never "
        "the Claude Code login.",
    },
}


def providers_payload() -> dict:
    replaced = json.loads(os.environ.get("MNP_STUB_PROVIDERS") or "{}")
    try:
        schema = json.loads(Path(os.environ["MNP_STUB_SCHEMA"]).read_text(encoding="utf-8"))
    except (KeyError, OSError, ValueError):
        schema = {}
    refused = {
        p.get("name"): p.get("reason")
        for p in schema.get("providers") or []
        if isinstance(p, dict) and not p.get("enabled", True)
    }
    entries = []
    for name, fields in STUB_PROVIDERS.items():
        entry = {"name": name, **fields, "enabled": True, **replaced.get(name, {})}
        if name in refused:
            entry.update(enabled=False, ready=False, detail=f"disabled: {refused[name]}")
        entries.append(entry)
    return {"schema_version": 2, "default": "claude_cli", "providers": entries}


def price(usd: float, calls: int, arcs: int, lines: list[tuple]) -> dict:
    """A priced end, its lines each with a `basis` as the CLI's carry: a
    line given as `(pass, calls, usd, basis)` keeps its basis, else it is
    `measured`."""
    return {
        "usd": usd,
        "calls": calls,
        "seconds": calls * 150,
        "wall_clock": f"{calls * 150 // 60}m",
        "arcs": arcs,
        "regenerations": 3,
        "lines": [
            {
                "pass": line[0],
                "calls": line[1],
                "usd": line[2],
                "seconds": line[1] * 60,
                "basis": line[3] if len(line) > 3 else "measured",
            }
            for line in lines
        ],
    }


def plan_payload(opts: dict) -> dict:
    parts = int(opts.get("parts", 1) or 1)
    return {
        "target_duration_s": 3600,
        "estimated_final_s": 3600.0,
        "chapter_count": 5,
        "total_scenes": 240,
        "total_words": 8900,
        "words_per_minute": 150,
        "parts": parts,
        "story_duration_s": 3600 * parts,
        "story_chapter_count": 5 * parts,
        "story_words": 8900 * parts,
    }


def estimate_payload(opts: dict | None = None) -> dict:
    high = float(os.environ.get("MNP_STUB_HIGH_USD", "2.5"))
    lines: list[tuple] = [
        ("bible", 1, 0.2),
        ("outline", 1, 0.24),
        ("chapter", 5, round(high - 0.44, 2)),
    ]
    if os.environ.get("MNP_STUB_UNMEASURED_LINES"):
        # The two passes no measured run has made (`estimate.BASIS`).
        lines += [("compaction", 2, 0.48, "derived"), ("reconcile", 7, 1.96, "approximated")]
    payload = {
        "schema_version": 2,
        "plan": plan_payload(opts or {}),
        "estimate": {
            # The flag, else the --config file's `llm.provider`, as the CLI
            # resolves it.
            "backend": str(
                (opts or {}).get("provider") or config_provider(opts or {}) or "claude_cli"
            ),
            "model": "claude-opus-5-5",
            "models": {"bible": "claude-opus-5-5", "chapter": "claude-opus-5-5"},
            "effort": "high",
            "measured": not os.environ.get("MNP_STUB_UNMEASURED"),
            "scope": {
                "through_part": None,
                "chapters_priced": 5,
                "audit": True,
                "originality_audit": True,
                "remaining_only": False,
            },
            "low": price(round(high / 2, 2), 20, 5, lines),
            "high": price(high, 23, 8, lines),
            "confirmation_uses": "high",
        },
    }
    secret = os.environ.get("MNP_STUB_ECHO_SECRET")
    if secret:
        payload["note"] = f"priced with key {os.environ.get(secret, '')}"
    return payload


def config_ceiling(opts: dict) -> float:
    """`llm.max_cost` from a `--config` file: the flag's fallback, as in the CLI."""
    config = opts.get("config")
    if not isinstance(config, str):
        return 0.0
    import yaml

    document = yaml.safe_load(Path(config).read_text(encoding="utf-8")) or {}
    return float((document.get("llm") or {}).get("max_cost") or 0.0)


def config_provider(opts: dict) -> str:
    """`llm.provider` from a `--config` file: the flag's fallback, as in the CLI."""
    config = opts.get("config")
    if not isinstance(config, str):
        return ""
    import yaml

    try:
        document = yaml.safe_load(Path(config).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ""
    llm = document.get("llm") if isinstance(document, dict) else None
    return str((llm or {}).get("provider") or "") if isinstance(llm, dict) else ""


def read_state(output: Path) -> dict | None:
    try:
        state = json.loads((output / ".work" / "story_state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def checkpoint_facts(state: dict | None, *, ceiling_inherited: bool = False) -> dict | None:
    """What `generate --dry-run --resume` reports of the checkpoint it continues."""
    if state is None:
        return None
    costs = state.get("costs") or {}
    return {
        "chapters_written": len(state.get("chapters") or []),
        "spent_usd": float(costs.get("total_usd", 0.0)),
        # What the ceiling assumes its calls of unknown cost cost, as the CLI
        # reports it beside `spent_usd` (0 for a checkpoint without it).
        "assumed_usd": float(costs.get("assumed_usd") or 0.0),
        "calls": int(costs.get("calls", 0)),
        "blueprint": state.get("bible") is not None,
        "outline": state.get("outline") is not None,
        "chapter_plans": len(state.get("plans") or []),
        "agreed": state.get("agreed"),
        "ceiling_inherited": ceiling_inherited,
    }


def through_part(opts: dict) -> int | None:
    value = opts.get("through-part")
    return int(value) if isinstance(value, str) and value else None


def agreement_gap(state: dict | None, opts: dict) -> str | None:
    """Why a resume buys beyond what its run agreed, as `runner.agreement_gap`
    says it — or None when it stays within."""
    if state is None:
        return None
    agreed = state.get("agreed")
    if not isinstance(agreed, dict):
        return "its checkpoint predates the record of what its run was confirmed for"
    if agreed.get("scope") == "outline":
        return "the prose, after an outline confirmed for the outline only"
    agreed_through = agreed.get("through_part")
    asked = through_part(opts)
    if agreed_through is not None and (asked is None or asked > agreed_through):
        return f"prose past part {agreed_through}, the last part its run agreed to"
    if agreed.get("audit") is False and opts.get("no-audit") is not True:
        return "the consistency audit, which its run agreed to leave off"
    return None


def resume_price(opts: dict, state: dict | None) -> dict:
    """The estimate of what a resume still buys: only what is left."""
    high = float(
        os.environ.get("MNP_STUB_RESUME_USD") or os.environ.get("MNP_STUB_HIGH_USD") or "2.5"
    )
    parts = int(opts.get("parts", 1) or 1)
    scope = through_part(opts) or parts
    written = len((state or {}).get("chapters") or [])
    payload = estimate_payload(opts)
    lines = [("chapter", 5, round(high, 2))]
    payload["estimate"].update(
        low=price(round(high / 2, 2), 10, 5, lines), high=price(high, 12, 8, lines)
    )
    payload["estimate"]["scope"].update(
        chapters_priced=max(0, 5 * scope - written),
        through_part=through_part(opts),
        remaining_only=True,
    )
    return payload


def dry_run_fields(opts: dict, output: Path, *, command: str) -> dict:
    named = isinstance(opts.get("max-cost"), str)
    ceiling = float(opts["max-cost"]) if named else config_ceiling(opts)
    resume = opts.get("resume") is True
    state = read_state(output) if resume else None
    inherited = False
    if resume and not ceiling and isinstance((state or {}).get("agreed"), dict):
        ceiling = float(state["agreed"].get("max_cost") or 0.0)
        inherited = bool(ceiling)
    checkpoint = checkpoint_facts(state, ceiling_inherited=inherited) if resume else None
    spent = (checkpoint or {}).get("spent_usd", 0.0)
    assumed = (checkpoint or {}).get("assumed_usd", 0.0)
    return {
        "dry_run": True,
        "command": command,
        "bundle": str(output),
        "resume": resume,
        "checkpoint": checkpoint,
        "checkpoint_replaced": False,
        "removes": [],
        "ceiling": {
            "max_cost": ceiling or None,
            # The ceiling counts what was assumed for calls of unknown cost too.
            "projection": (
                None if not ceiling else "over" if spent + assumed >= ceiling else "under"
            ),
            "compared_with": "high",
            "spent_usd": spent,
            "assumed_usd": assumed,
        },
        "checks": ["premise", "output directory", "config"],
        "not_checked": [] if opts.get("resume") is True else ["checkpoint"],
        "exit_code": 0,
    }


def small_preflight(
    opts: dict,
    bundle: Path,
    *,
    command: str,
    usd: float,
    calls: int,
    chapters: list[str] | None,
) -> dict:
    """`audit --dry-run --json` or `regen-chapter --dry-run --json`, in the
    shape the CLI prints them: a priced pre-flight that asks, writes into a
    bundle that exists, and resumes nothing."""
    payload = estimate_payload(opts)
    lines: list[tuple] = [(command, calls, usd)]
    if os.environ.get("MNP_STUB_UNMEASURED_LINES"):
        # A compaction due before the chapter's prompt (`estimate.BASIS`).
        lines.append(("compaction", 1, 0.24, "derived"))
    payload["estimate"].update(
        low=price(usd, calls, 0, lines), high=price(usd, calls, 0, lines), measured=True
    )
    payload["estimate"]["scope"]["chapters_priced"] = len(chapters or [None])
    payload.update(dry_run_fields(opts, bundle, command=command))
    payload.update(
        writes=[],
        keeps=[],
        replaces=[],
        repairs=None,
        not_checked=[],
        confirmation={"required": True, "usd": usd, "calls": calls, "reason": None},
    )
    if chapters is not None:
        payload.update(chapters=chapters, skipped=[])
    ceiling = payload["ceiling"]
    if ceiling["max_cost"]:
        ceiling["projection"] = "over" if usd > ceiling["max_cost"] else "under"
    return payload


def read_json(path: Path) -> dict | None:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def script_title(bundle: Path) -> str:
    return str((read_json(bundle / "script.json") or {}).get("title") or "")


def script_chapters(bundle: Path) -> list[dict]:
    script = read_json(bundle / "script.json") or {}
    return [c for c in script.get("chapters") or [] if isinstance(c, dict)]


def audit_chapters(bundle: Path, opts: dict) -> list[str]:
    """The chapters `audit` buys a call for: those asked for (refusing one
    the script lacks, as `plan_audit` does), else every one its script has —
    or four, for a bundle that is only a name."""
    have = [c.get("chapter_id") for c in script_chapters(bundle)]
    asked = opts.get("chapters")
    wanted = (
        [c.strip() for c in asked.split(",") if c.strip()] if isinstance(asked, str) else []
    )
    if wanted and have:
        unknown = sorted(set(wanted) - set(have))
        if unknown:
            refuse(f"{bundle}: no such chapter(s): {unknown}", error="BundleError", code=12)
        return [c for c in have if c in wanted]
    return wanted or have or ["ch_01", "ch_02", "ch_03", "ch_04"]


def gates_json(broken: bool) -> dict:
    """A gate run as `audit` reports it (`_gates_json`)."""
    results = gate_results(broken)
    return {
        "verdict": "fail" if broken else "pass",
        "gates": [
            {k: g[k] for k in ("name", "passed", "severity", "findings", "stats")}
            for g in results
        ],
        "not_checked": [],
        "degraded": False,
    }


#: `regen.MAX_NOTES`: the most of `--notes` that reaches the prompt.
MAX_NOTES = 2000


def regen_target(bundle: Path, chapter: str) -> tuple[Path, Path, int, int, dict]:
    """`(story root, part folder, part number, parts, chapter)` for a
    regeneration, found by the part scripts' chapters, as `regen.locate`
    finds them by the checkpoint's plans. Refuses what it refuses."""
    root = story_root_of(bundle)
    if "nocheckpoint" in str(root) or (
        root.is_dir() and not (root / ".work" / "story_state.json").is_file()
    ):
        refuse(
            f"regen-chapter needs the checkpoint its story's run left, "
            f"{root / '.work' / 'story_state.json'}, and there is none. A chapter is "
            "written again against the record that checkpoint keeps, each chapter's "
            "update, so a bundle copied without its story's .work/ cannot have one "
            "regenerated.",
            error="ConfigError",
        )
    parts = sorted(p for p in root.glob("part_*") if (p / "bundle.json").is_file())
    folders = parts or [root]
    for number, folder in enumerate(folders, start=1):
        for found in script_chapters(folder):
            if found.get("chapter_id") == chapter:
                return root, folder, number, len(folders), found
    if not script_chapters(folders[0]):
        # A bundle that is only a name, as older tests pass.
        return root, root, 1, 1, {"chapter_id": chapter, "title": "", "scenes": []}
    refuse(f"{chapter} is not a chapter this story has written.", error="ConfigError")
    raise AssertionError  # refuse exits


def bundle_edits(folder: Path) -> tuple[list[str], list[str]]:
    """`(edited chapters, edited fields)` of the part at `folder`, against the
    checkpoint — as `regen.locate` asks `StoryRunner.edited_chapters` and
    `edited_fields`: a hand edit counts whether or not it was validated since.

    A real checkpoint (one a CLI run wrote, with its run's `identity`) is
    answered by the CLI's own checkpoint view, so a validated edit still
    counts here, as it does there. A stub-sized one has no chapters to
    compare, and the stamp's scene hashes stand in for them."""
    root = story_root_of(folder)
    state = read_json(root / ".work" / "story_state.json") or {}
    if isinstance(state.get("identity"), dict) and state["identity"]:
        from mnp_story.checkpoint_view import describe_checkpoint

        seen = describe_checkpoint(root)
        for entry in (seen.get("folder") or {}).get("bundles") or []:
            if entry.get("bundle") and Path(entry["bundle"]).resolve() == folder.resolve():
                return list(entry.get("edited_chapters") or []), list(
                    entry.get("edited_fields") or []
                )
        return [], []
    return edited_chapters(folder), []


def edited_chapters(folder: Path) -> list[str]:
    """The chapters whose scenes differ from the stamp's hashes: the stand-in
    `bundle_edits` uses for a stub-sized checkpoint, which holds no chapters.
    The CLI compares with the checkpoint's chapters, never the stamp."""
    from mnp_core.models.bundle import BundleManifest, compute_hashes
    from mnp_core.models.script import Script

    try:
        manifest = BundleManifest.model_validate_json(
            (folder / "bundle.json").read_text(encoding="utf-8")
        )
        script = Script.model_validate_json(
            (folder / "script.json").read_text(encoding="utf-8")
        )
    except Exception:
        return []
    now = compute_hashes(script).scenes
    was = manifest.hashes.scenes
    return [
        c.chapter_id
        for c in script.chapters
        if any(now.get(s.scene_id) != was.get(s.scene_id) for s in c.scenes)
    ]


def regen_preflight(opts: dict, bundle: Path) -> dict:
    """`regen-chapter --dry-run --json`, in the CLI's shape (`_RegenDryRun`)."""
    notes = opts.get("notes") if isinstance(opts.get("notes"), str) else ""
    notes = notes.strip()
    if len(notes) > MAX_NOTES:
        refuse(
            f"--notes is {len(notes):,} characters, and at most {MAX_NOTES:,} reach the "
            "prompt. Say what to change in fewer words."
        )
    chapter = opts.get("chapter") if isinstance(opts.get("chapter"), str) else "ch_01"
    root, folder, number, parts, found = regen_target(bundle, chapter)
    edited, outside = bundle_edits(folder) if (folder / "bundle.json").is_file() else ([], [])
    elsewhere = [c for c in edited if c != chapter]
    if elsewhere:
        refuse(
            f"{folder / 'script.json'} holds edits the checkpoint does not — "
            f"{', '.join(elsewhere)} — and regen-chapter writes the part again from the "
            f"checkpoint with only {chapter} replaced, which would revert them. Regenerate "
            f"a chapter before editing its part's others, or keep the edits and leave "
            f"{chapter} as it is.",
            error="ConfigError",
        )
    if outside:
        refuse(
            f"{folder / 'script.json'} holds edits outside its chapters that the "
            f"checkpoint does not — {'; '.join(outside)} — and regen-chapter writes the "
            "part again from the checkpoint, which would revert them.",
            error="ConfigError",
        )
    usd = float(os.environ.get("MNP_STUB_REGEN_USD", "1.97"))
    named = opts.get("max-cost")
    if isinstance(named, str) and float(named) and usd > float(named):
        refuse(
            f"regen-chapter {chapter} is priced at ${usd:.2f}, above the "
            f"${float(named):.2f} ceiling, and a chapter is not stopped halfway, so it is "
            "not started. Raise --max-cost.",
            error="BudgetExceededError",
            code=9,
        )
    payload = small_preflight(
        opts, bundle, command="regen-chapter", usd=usd, calls=3, chapters=None
    )
    state_path = root / ".work" / "story_state.json"
    # The policy the story's run recorded (`--gate-failure`), which the
    # regeneration keeps: under `warn` or `fail` it buys no repair.
    regen_policy = os.environ.get("MNP_STUB_REGEN_POLICY", "regenerate")
    scenes = [s for s in found.get("scenes") or [] if isinstance(s, dict)]
    others = sorted(p for p in root.glob("part_*") if (p / "bundle.json").is_file())
    payload.update(
        bundle=str(folder),
        story=str(root),
        chapter={
            "chapter_id": chapter,
            "title": found.get("title") or "",
            "arc_id": found.get("arc_id"),
            "part": number,
            "parts": parts,
            "index": 1,
            "total": 1,
            "scene_ids": [s.get("scene_id") for s in scenes] or ["0001"],
            "words": sum(len(str(s.get("narration") or "").split()) for s in scenes),
            "slot": [s.get("scene_id") for s in scenes],
            # The chapter as it stands, hashed (`RegenTarget.fingerprint`): a
            # kept regeneration rewrites it, so a second review of the same
            # regeneration is of a chapter that is gone.
            "fingerprint": hashlib.sha256(
                json.dumps(found, sort_keys=True).encode("utf-8")
            ).hexdigest(),
        },
        notes=notes or None,
        writes=[
            f"{folder}/",
            *([str(root / "story.json")] if parts > 1 else []),
            str(state_path),
        ],
        keeps=[f"{p}/" for p in others if p != folder],
        replaces=[
            *(
                str(folder / n)
                for n in ("script.json", "bundle.json", "transcript.txt", "quality_report.json")
                if (folder / n).is_file()
            ),
            str(state_path),
        ],
        replaces_edits=[chapter] if chapter in edited else [],
        checkpoint=checkpoint_facts(read_state(root)),
        repairs={
            # None under a recorded `warn` or `fail`, as the CLI's.
            "max_regenerations": 0 if regen_policy in ("warn", "fail") else 2,
            "priced_in": 1,
            "worst_case_usd": float(os.environ.get("MNP_STUB_REGEN_WORST_USD", "5.67")),
            "worst_case_calls": 8,
        },
        later_parts=list(range(number + 1, parts + 1)),
        rekeys_images=int(os.environ.get("MNP_STUB_REKEYS", "0")),
        looks_selected=[
            c for c in os.environ.get("MNP_STUB_LOOKS_SELECTED", "").split(",") if c
        ],
        gate_policy=regen_policy,
    )
    # Its own agreement: the checkpoint's spend is not counted.
    payload["ceiling"].update(spent_usd=0.0, assumed_usd=0.0)
    return payload


def typed_config(opts: dict) -> None:
    """Refuse a --config file holding "badvalues", as the CLI names every
    problem of a typed config file: `<file>: block.key: ...; block.key: ...`."""
    config = opts.get("config")
    if isinstance(config, str) and "badvalues" in Path(config).read_text(encoding="utf-8"):
        refuse(
            f"{config}: story.parts: Input should be a valid integer (got '3'); "
            "llm.max_cost: Input should be a valid number (got 'five dollars')",
            error="ConfigError",
        )


def emit(record: dict) -> None:
    sys.stderr.write(json.dumps(record, ensure_ascii=False) + "\n")
    sys.stderr.flush()
    time.sleep(DELAY)


def event(name: str, **fields) -> dict:
    return {"level": "INFO", "logger": "mnp.events", "message": name, "event": name, **fields}


def hang() -> None:
    deadline = time.monotonic() + HANG_LIMIT_S
    while time.monotonic() < deadline:
        time.sleep(0.05)
    sys.exit(97)


def wait_for(path: Path) -> None:
    deadline = time.monotonic() + HANG_LIMIT_S
    while not path.exists():
        if time.monotonic() > deadline:
            sys.exit(98)
        time.sleep(0.02)


#: The commands that spend, and so ask first (`_confirm_spend`).
PAID = ("generate", "outline", "audit", "regen-chapter")


def confirm_spend(command: str, opts: dict, bundle: Path | None) -> None:
    """`mnp-story`'s `_confirm_spend`: a prompt only when stdin is a
    terminal, and `typer.confirm`'s Abort on end-of-file; with no terminal a
    refusal (exit 2) naming `--yes`. A `generate --resume` is asked only when
    it buys beyond what its run agreed."""
    if command not in PAID or opts.get("yes") is True or opts.get("y") is True:
        return
    gap = None
    if command == "generate" and opts.get("resume") is True:
        gap = agreement_gap(read_state(bundle) if bundle else None, opts)
        if gap is None:
            return
    # Under --json the bill and the question go to stderr, stdout being the
    # report; with --log-json too, nowhere, and a terminal is refused.
    say = sys.stderr if opts.get("json") is True else sys.stdout
    both = opts.get("json") is True and opts.get("log-json") is True
    if not both:
        print("About to spend roughly $2.50 over 23 calls, taking about 58m 36s.", file=say)
    if both and sys.stdin.isatty():
        refuse(
            "this run spends about $2.50 over 23 calls, and --json with --log-json "
            "leaves no stream to ask on. Pass --yes to confirm it."
        )
    if not sys.stdin.isatty():
        if gap is not None:
            refuse(
                f"this resume buys more than its run was confirmed for — {gap} — and there "
                "is nobody here to confirm it. Pass --yes to confirm it."
            )
        refuse(
            "this run spends about $2.50 over 23 calls, and there is nobody here to "
            "confirm it. Pass --yes to confirm it, or run it at a terminal to be asked; "
            "--dry-run prices it for nothing."
        )
    say.write("Continue? [y/N]: ")
    say.flush()
    answer = sys.stdin.readline()
    if not answer:
        sys.stderr.write("\nAborted!\n")
        sys.exit(1)
    if answer.strip().lower() not in ("y", "yes"):
        print("nothing spent", file=say)
        sys.exit(0)


def run(command: str, opts: dict, positional: list[str]) -> None:
    premise = opts.get("premise") if isinstance(opts.get("premise"), str) else ""
    scenario = (
        premise
        if premise.startswith("stub:")
        else os.environ.get("MNP_STUB_SCENARIO", "stub:ok")
    )
    output = opts.get("output") or (positional[0] if positional else None)
    bundle = Path(output) if isinstance(output, str) else None
    confirm_spend(command, opts, bundle)
    if opts.get("json") is not True:
        # Under --json stdout is the report and nothing else, as in the CLI.
        print(f"premise  {premise}")
        print(f"plan     {command} into {bundle}")
        sys.stdout.flush()

    stream = OUTLINE_STREAM if command == "outline" else STREAM
    records = [json.loads(line) for line in stream.read_text(encoding="utf-8").splitlines()]
    for record in records:
        if "command" in record:
            record["command"] = command
        if "bundle" in record:
            record["bundle"] = str(bundle)

    if scenario == "stub:crash":
        emit(records[0])
        sys.stderr.write(
            "Traceback (most recent call last):\n"
            '  File "stub_mnp_story.py", line 1, in <module>\n'
            "RuntimeError: the stub fell over on purpose\n"
        )
        sys.exit(3)

    if scenario == "stub:error":
        for record in records[:3]:
            emit(record)
        emit(
            event(
                "run.error",
                command=command,
                error="ProviderError",
                detail="claude CLI exited 1: overloaded",
                exit_code=4,
                **spend_fields(0.41, 2),
            )
        )
        sys.exit(4)

    if scenario in ("stub:hang", "stub:grandchild"):
        for record in records[:5]:
            emit(record)
        if scenario == "stub:grandchild" and bundle is not None:
            bundle.mkdir(parents=True, exist_ok=True)
            pidfile = bundle / "grandchild.pid"
            code = (
                "import os, sys, time; "
                "open(sys.argv[1] + '.part', 'w').write(str(os.getpid())); "
                "os.replace(sys.argv[1] + '.part', sys.argv[1]); "
                "time.sleep(60)"
            )
            subprocess.Popen([sys.executable, "-c", code, str(pidfile)])
            deadline = time.monotonic() + 20
            while not pidfile.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            emit(event("progress", stage="chapter", detail="grandchild started"))
        hang()

    if scenario == "stub:secret":
        name = os.environ.get("MNP_STUB_SECRET_NAME", "ANTHROPIC_API_KEY")
        value = os.environ.get(name, "")
        emit(records[0])
        emit(
            {
                "level": "WARNING",
                "logger": "mnp_story.providers",
                "message": f"provider said: invalid x-api-key {value}",
                "key": value,
            }
        )
        sys.stderr.write(f"raw line with {value} in it\n")
        emit(records[-1])
        sys.exit(0)

    if command == "regen-chapter" and bundle is not None:
        finish_regen(bundle, opts, scenario)
    if command == "audit" and bundle is not None:
        finish_audit(bundle, opts)

    if scenario == "stub:structure":
        for record in records[:-1]:
            emit(record)
        finish = dict(records[-1], verdict="fail", exit_code=11)
        emit(finish)
        emit(
            {
                "level": "ERROR",
                "logger": "mnp_story.cli",
                "message": "StoryStructureError: structural gates failed (thread_closure)",
                "error": "StoryStructureError",
                "exit_code": 11,
            }
        )
        sys.exit(11)

    pending = [int(p) for p in os.environ.get("MNP_STUB_PENDING_PARTS", "").split(",") if p]
    if pending and command == "generate":
        finish = records[-1]
        finish.update(parts=[1], pending_parts=pending)
    release = os.environ.get("MNP_STUB_RELEASE")
    for number, record in enumerate(records):
        emit(record)
        if number == 0 and release:
            wait_for(Path(release))
    if command == "outline" and bundle is not None and os.environ.get("MNP_STUB_WRITES"):
        write_outline(bundle, opts, premise)
    sys.exit(0)


def spend_fields(usd: float, calls: int) -> dict:
    return {
        "spent_usd": usd,
        "calls": calls,
        "failed_calls": 0,
        "unknown_cost_calls": 0,
        "assumed_usd": 0.0,
    }


def finish_regen(given: Path, opts: dict, scenario: str) -> None:
    """A regeneration's stream and outcome, as `regen-chapter --log-json`
    ends: kept — the chapter written again into its part, which is re-stamped
    — or discarded, with its bundle untouched (exit 5)."""
    chapter = opts.get("chapter") if isinstance(opts.get("chapter"), str) else "ch_01"
    notes = (opts.get("notes") if isinstance(opts.get("notes"), str) else "").strip()
    root, folder, number, parts, found = regen_target(given, chapter)
    usd = float(os.environ.get("MNP_STUB_REGEN_USD", "1.97"))
    where = {"bundle": str(folder), "story": str(root), "chapter_id": chapter}
    emit(
        event(
            "run.start",
            command="regen-chapter",
            **where,
            part=number,
            parts=parts,
            notes=notes or None,
            estimate_usd=usd,
        )
    )
    emit(
        event(
            "progress",
            stage="chapter",
            detail=f"{chapter}: {found.get('title') or 'written again'}",
            chapter_id=chapter,
            index=1,
            total=1,
            **spend_fields(0.92, 2),
        )
    )
    emit(event("progress", stage="gates", detail=f"part {number}", part=number, parts=parts))
    manifest = read_json(folder / "bundle.json") or {}
    was = str((manifest.get("gates") or {}).get("quality") or "pass")
    old_ids = [s.get("scene_id") for s in found.get("scenes") or [] if isinstance(s, dict)]
    words = sum(len(str(s.get("narration") or "").split()) for s in found.get("scenes") or [])
    facts = {
        **where,
        "part": number,
        "parts": parts,
        "not_checked": [],
        # Rules the re-gate left unjudged for a sample too small, as the CLI
        # carries them ($MNP_STUB_NOT_JUDGED: a JSON list).
        "not_judged": json.loads(os.environ.get("MNP_STUB_NOT_JUDGED") or "[]"),
        "scene_ids": old_ids,
        "scenes_added": [],
        "scenes_removed": [],
        "closures": [],
        "warnings": [],
        "skipped_repairs": [],
        "rekeyed_images": int(os.environ.get("MNP_STUB_REDRAWN", "0")),
        "looks_redrawn": int(os.environ.get("MNP_STUB_REDRAWN", "0")),
        "looks_carried_changed": [],
        "ceiling_reached": False,
        "story_spent_usd": 6.4,
        "story_assumed_usd": float(os.environ.get("MNP_STUB_STORY_ASSUMED") or 0.0),
    }
    discard = os.environ.get("MNP_STUB_REGEN_DISCARD")
    if discard:
        emit(
            event(
                "run.finish",
                command="regen-chapter",
                **facts,
                outcome="discarded",
                reason=discard,
                verdict=was,
                words={"was": words, "now": None},
                later_parts=[],
                **spend_fields(1.84, 3),
                exit_code=5,
            )
        )
        emit(
            {
                "level": "ERROR",
                "logger": "mnp_story.cli",
                "message": f"StoryGenerationError: {chapter}'s replacement was discarded: "
                f"{discard}. The draft stands, and its bundle was not touched.",
                "error": "StoryGenerationError",
                "exit_code": 5,
            }
        )
        sys.exit(5)
    verdict = "fail" if scenario == "stub:structure" else "pass"
    rewrite_chapter(folder, chapter, notes, verdict)
    code = 11 if verdict == "fail" else 0
    emit(
        event(
            "run.finish",
            command="regen-chapter",
            **facts,
            outcome="kept",
            reason=None,
            verdict=verdict,
            words={"was": words, "now": words + 2},
            later_parts=[
                {"part": n, "was": "pass", "now": "pass", "changed": False, "findings": []}
                for n in range(number + 1, parts + 1)
            ],
            **spend_fields(1.84, 3),
            exit_code=code,
        )
    )
    sys.exit(code)


#: What the stub's regeneration puts at the head of the chapter's first scene.
REWRITTEN = "Written again: "


def rewrite_chapter(folder: Path, chapter: str, notes: str, verdict: str) -> None:
    """The kept replacement: the chapter's first scene rewritten, and its part
    written again as `regen-chapter` writes it — script, transcript, the
    quality report's record of regenerations — and re-stamped."""
    from datetime import datetime, timezone

    if not (folder / "script.json").is_file():
        return
    script = read_json(folder / "script.json") or {}
    for found in script.get("chapters") or []:
        if found.get("chapter_id") == chapter and found.get("scenes"):
            first = found["scenes"][0]
            first["narration"] = (REWRITTEN + first["narration"])[:600]
    (folder / "script.json").write_text(
        json.dumps(script, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    try:
        from mnp_core.models.script import Script
        from mnp_story.bundle import render_transcript

        text = render_transcript(Script.model_validate(script))
        (folder / "transcript.txt").write_text(text, encoding="utf-8")
    except Exception:
        pass
    # The part's quality report is written again with it, its record of
    # regenerations one longer.
    quality = read_json(folder / "quality_report.json") or {"verdict": verdict}
    if quality is not None:
        quality.setdefault("regenerated", []).append(
            {
                "chapter_id": chapter,
                "at": datetime.now(timezone.utc).isoformat(),
                "kept": True,
                "reason": "",
                "spent_usd": 1.84,
                "notes": notes,
            }
        )
        (folder / "quality_report.json").write_text(json.dumps(quality, indent=2), "utf-8")
    stamp(folder, verdict, gate_results(verdict == "fail"))


def finish_audit(bundle: Path, opts: dict) -> None:
    """An audit's stream and outcome, as `audit --log-json` ends, and its
    report on stdout under --json. Clean (exit 0), or the contradictions
    $MNP_STUB_AUDIT_FINDINGS names (exit 11); warnings from
    $MNP_STUB_AUDIT_WARNINGS, the same shape."""
    chapters = audit_chapters(bundle, opts)
    found = json.loads(os.environ.get("MNP_STUB_AUDIT_FINDINGS") or "{}")
    notes = json.loads(os.environ.get("MNP_STUB_AUDIT_WARNINGS") or "{}")
    asked = opts.get("chapters") if isinstance(opts.get("chapters"), str) else None
    emit(
        event(
            "run.start",
            command="audit",
            bundle=str(bundle),
            chapters=[c for c in (asked or "").split(",") if c] or None,
            estimate_usd=float(os.environ.get("MNP_STUB_AUDIT_USD", "1.12")),
        )
    )
    for index, chapter in enumerate(chapters, start=1):
        emit(
            event(
                "progress",
                stage="audit",
                detail=f"{chapter}: audited",
                chapter_id=chapter,
                index=index,
                total=len(chapters),
                **spend_fields(round(0.28 * index, 2), index),
            )
        )
    reports = [
        {
            "chapter_id": chapter,
            "clean": not found.get(chapter),
            "contradictions": [
                {
                    "severity": "major",
                    "scene_id": "",
                    "claim": claim,
                    "conflicts_with": "the record says otherwise",
                    "suggested_fix": "",
                }
                for claim in found.get(chapter) or []
            ],
            "warnings": list(notes.get(chapter) or []),
        }
        for chapter in chapters
    ]
    majors = sum(len(r["contradictions"]) for r in reports)
    warned = sum(len(r["warnings"]) for r in reports)
    verdict, code = ("contradictions", 11) if majors else ("clean", 0)
    spent = spend_fields(round(0.28 * len(chapters), 2), len(chapters))
    emit(
        event(
            "run.finish",
            command="audit",
            bundle=str(bundle),
            verdict=verdict,
            audited=chapters,
            skipped=[],
            not_audited=[],
            contradictions=majors,
            warnings=warned,
            gate_verdict="pass",
            **spent,
            exit_code=code,
        )
    )
    if opts.get("json") is True:
        print(
            json.dumps(
                {
                    "schema_version": 2,
                    "bundle": str(bundle),
                    "title": script_title(bundle),
                    "verdict": verdict,
                    "gates": gates_json(False),
                    "chapters": reports,
                    "skipped": [],
                    "not_audited": [],
                    "contradictions": majors,
                    "warnings": warned,
                    **spent,
                    "exit_code": code,
                },
                indent=2,
            )
        )
    sys.exit(code)


def write_outline(bundle: Path, opts: dict, premise: str) -> None:
    """What `mnp-story outline` leaves: its files, then — as it saves after
    each pass and writes the files after the last save — its checkpoint,
    no newer than them."""
    parts = int(opts.get("parts", 1) or 1)
    work = bundle / ".work"
    work.mkdir(parents=True, exist_ok=True)
    ceiling = float(opts["max-cost"]) if isinstance(opts.get("max-cost"), str) else 0.0
    (work / "story_state.json").write_text(
        json.dumps(
            {
                "state_version": 2,
                "premise": premise,
                "stage": "outline",
                "bible": {"title": "The Drowned Courier"},
                "outline": {"arcs": []},
                "costs": {"total_usd": 0.57, "calls": 3},
                "agreed": {
                    "scope": "outline",
                    "through_part": None,
                    "audit": False,
                    "max_cost": ceiling,
                },
                # What its identity records, as `show --what checkpoint`
                # gives it back: the settings the outline was run with.
                "view": {
                    "resume_flags": {
                        "duration": str(opts.get("duration") or "1h"),
                        "parts": parts,
                        "chapter_length": str(opts.get("chapter-length") or "12m"),
                        "wpm": int(opts.get("wpm") or 150),
                        "arcs": str(opts.get("arcs") or "4-8"),
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (bundle / "story_bible.json").write_text(
        json.dumps({"title": "The Drowned Courier"}), encoding="utf-8"
    )
    (bundle / "outline.json").write_text(json.dumps({"arcs": []}), encoding="utf-8")
    (bundle / "originality_report.json").write_text("{}", encoding="utf-8")
    (bundle / "plan.json").write_text(
        json.dumps(
            {
                "premise": premise,
                "target_duration_s": 3600,
                "words_per_minute": 150,
                "chapter_count": 5,
                "parts": parts,
                "story_chapter_count": 5 * parts,
                "costs": {"total_usd": 0.57, "calls": 3},
            }
        ),
        encoding="utf-8",
    )


#: What `validate` checks, in evaluation order, with the stats a passing gate
#: carries in validation_report.json (the --json payload leaves them out).
GATES = (
    (
        "escalation",
        "structural",
        {
            "start": "E",
            "end": "D",
            "expected_end": "D",
            "unmeasured_arcs": [],
            "per_arc_checked": True,
        },
    ),
    ("thread_closure", "structural", {"closed": 1}),
    ("name_collision", "soft", {"checked": 3}),
    ("banned_phrases", "soft", {"hits": 0}),
    ("repetition", "soft", {"total_ngrams": 900, "ratio_applied": False}),
    ("duration", "soft", {"actual_s": 100, "target_s": 104, "delta": -0.04}),
    ("sentence_openers", "soft", {"sentences": 300, "worst_share": 0.06}),
    ("pacing_variance", "soft", {"cv": 0.41, "floor": 0.25, "mean_words": 37}),
    ("cliffhangers", "soft", {"with_cliffhanger": 3, "last_exempt": True}),
    ("cast_discipline", "soft", {"principal": 1, "recurring": 1, "minor": 0}),
)

GATE_SETTINGS = {
    "policy": "regenerate",
    "max_principal": 5,
    "max_recurring": 15,
    "max_minor": 40,
    "duration_tolerance": 0.07,
    "banned_phrases_file": None,
    "banned_phrases": 24,
    "protected_names": 3,
}


def gate_results(broken: bool) -> list[dict]:
    out = []
    for name, severity, stats in GATES:
        failed = broken and name == "escalation"
        out.append(
            {
                "name": name,
                "severity": severity,
                "passed": not failed,
                "stats": stats,
                "findings": ["[ch_02] tier regresses from E in ch_01 to F"] if failed else [],
            }
        )
    return out


def look_notes(bundle: Path) -> list[str]:
    """`validate`'s `variant_notes` for a bundle's script, from the story
    side's own function — imported only when the cast carries looks, which
    keeps every other stub call as quick as it was. Empty for anything that
    does not load."""
    try:
        data = json.loads((bundle / "script.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not any(c.get("variants") for c in data.get("characters") or [] if isinstance(c, dict)):
        return []
    from mnp_core.models.script import Script
    from mnp_story.appearance import variant_notes

    try:
        return variant_notes(Script.model_validate(data))
    except Exception:
        return []


def cast_view(folder: Path) -> list[dict]:
    """`show --what cast`: the blueprint's characters, each with every look
    — for a story root, the first part's blueprint and the last part's
    looks, as the CLI reads them: the record's (`continuity.json`) when it
    is there, else the last script's, each with the parts whose script
    carries it (`parts`)."""
    parts = sorted(p for p in folder.glob("part_*") if (p / "bundle.json").is_file())
    blueprint = parts[0] if parts else folder
    looks_from = parts[-1] if parts else folder
    try:
        bible = json.loads((blueprint / "story_bible.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        bible = {}
    try:
        script = json.loads((looks_from / "script.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        script = {}
    carried: dict[str, dict[str, list[int]]] = {}
    newest: dict[str, dict[str, dict]] = {}
    readers = parts or [folder]
    if not parts and folder.name.startswith("part_"):  # read with its siblings
        readers = sorted(
            p for p in folder.parent.glob("part_*") if (p / "bundle.json").is_file()
        ) or [folder]

    def number_of(where: Path, fallback: int) -> int:
        try:
            manifest = json.loads((where / "bundle.json").read_text(encoding="utf-8"))
            return int(manifest["part"]["number"])
        except (OSError, ValueError, KeyError, TypeError):
            return fallback

    for index, where in enumerate(readers, start=1):
        number = number_of(where, index)
        try:
            mine = json.loads((where / "script.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for c in mine.get("characters") or []:
            if not isinstance(c, dict):
                continue
            for look in c.get("variants") or []:
                carried.setdefault(c.get("character_id"), {}).setdefault(
                    look.get("variant_id"), []
                ).append(number)
                newest.setdefault(c.get("character_id"), {})[look.get("variant_id")] = {
                    k: v for k, v in look.items() if v is not None
                }
    looks = {
        c.get("character_id"): [
            {
                **{k: v for k, v in look.items() if v is not None},
                "parts": carried.get(c.get("character_id"), {}).get(look.get("variant_id"), []),
            }
            for look in c.get("variants") or []
        ]
        for c in script.get("characters") or []
        if isinstance(c, dict)
    }
    try:
        record = json.loads((looks_from / "continuity.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if script and isinstance(record, dict):
        recorded = record.get("appearances") or {}
        for c in bible.get("characters") or []:
            if not isinstance(c, dict):
                continue
            cid = c.get("character_id")
            mine = carried.get(cid, {})
            first = newest.get(cid, {}).get("v1") or {
                "variant_id": "v1",
                "from_chapter": "ch_01",
                "appearance": c.get("appearance"),
            }
            entries = [{**first, "parts": mine.get("v1", [])}]
            for look in recorded.get(c.get("name")) or []:
                entry = {
                    "variant_id": look.get("variant_id"),
                    "from_chapter": look.get("from_chapter"),
                    "appearance": look.get("appearance"),
                }
                for key in ("appearance_delta", "identity_cue"):
                    if look.get(key):
                        entry[key] = look[key]
                entries.append({**entry, "parts": mine.get(look.get("variant_id"), [])})
            looks[cid] = entries
    return [
        {
            "character_id": c.get("character_id"),
            "name": c.get("name"),
            "role": c.get("role"),
            "tier": c.get("tier"),
            "want": c.get("want"),
            "flaw": c.get("flaw"),
            "appearance": c.get("appearance"),
            "identity_cue": c.get("identity_cue"),
            "variants": looks.get(c.get("character_id"), []),
        }
        for c in bible.get("characters") or []
        if isinstance(c, dict)
    ]


#: Every key `show --what checkpoint` answers with, as the CLI's
#: `checkpoint_view.EMPTY`: one shape, whatever the folder.
CHECKPOINT_KEYS = {
    "path": None,
    "exists": False,
    "readable": False,
    "problem": None,
    "state_version": None,
    "updated_at": None,
    "stage": None,
    "kind": None,
    "agreed": None,
    "holds": None,
    "parts": [],
    "spend": None,
    "identity": None,
    "resume_flags": None,
    "models": {},
    "write_mode": None,
    "resume": None,
    "continuation": None,
    "folder": None,
    "regenerated": [],
    "lock": None,
}


def story_root_of(folder: Path) -> Path:
    """A part's story root (by its manifest's `part.of`), else the folder."""
    try:
        manifest = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return folder
    part = manifest.get("part") if isinstance(manifest, dict) else None
    return folder.parent if isinstance(part, dict) and (part.get("of") or 1) > 1 else folder


def same_file(path: Path, held: object) -> str:
    """`matches`, `differs`, `absent` or `unreadable`, as the CLI compares an
    outline file with the one its checkpoint holds."""
    if not path.is_file():
        return "absent"
    try:
        on_disk = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unreadable"
    return "matches" if held is not None and on_disk == held else "differs"


def checkpoint_view(folder: Path) -> dict:
    """`show --what checkpoint`: the view of the checkpoint governing `folder`.

    A real checkpoint — one a CLI run wrote, with its run's `identity` — is
    answered by the CLI's own `checkpoint_view.describe_checkpoint`. The
    stub-sized ones the tests write are read for what they say: whose it is
    from `agreed.scope` (`unknown` without one); what it holds from `bible`,
    `outline`, `plans`, `chapters`, `parts_gated`; the spend from `costs`;
    `updated_at` from the state's own, else the file's mtime (the real one
    is always the state's); the resume flags from `premise`, and the part
    count from story.json (else `parts`). And `continuation`, as the CLI
    decides it: `prose` for an outline's; `resume` when a resume within its
    agreement still has work — plans not written, no bundle yet beside a
    run's blueprint, or a part in its scope not written; `part` when a story
    bought a part at a time has a planned part past its agreement. A `view`
    object in the checkpoint replaces any of that, key by key
    (`resume_flags` merged)."""
    from datetime import datetime, timezone

    root = story_root_of(folder)
    path = root / ".work" / "story_state.json"
    out = {**CHECKPOINT_KEYS, "path": str(path), "exists": path.is_file()}
    if not out["exists"]:
        return out
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out["problem"] = f"it cannot be read: {exc}"
        return out
    if not isinstance(state, dict):
        out["problem"] = "it cannot be read: not an object"
        return out
    if isinstance(state.get("identity"), dict) and state["identity"] and "view" not in state:
        from mnp_story.checkpoint_view import describe_checkpoint

        return describe_checkpoint(folder)
    agreed = state.get("agreed") if isinstance(state.get("agreed"), dict) else None
    kind = agreed.get("scope") if agreed else "unknown"
    bible, outline = state.get("bible"), state.get("outline")
    chapters = [c for c in state.get("chapters") or [] if isinstance(c, dict)]
    written = [c.get("chapter_id") or f"ch_{i:02d}" for i, c in enumerate(chapters, 1)]
    plans = state.get("plans") or []
    costs = state.get("costs") or {}
    saved = (
        state.get("updated_at")
        or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    )
    bundled = (root / "script.json").is_file() or any(root.glob("part_*/script.json"))
    through = agreed.get("through_part") if agreed else None
    index = read_json(root / "story.json") or {}
    listed = [p for p in index.get("parts") or [] if isinstance(p, dict)]
    in_scope = [p for p in listed if through is None or (p.get("number") or 0) <= through]
    beyond = [
        p
        for p in listed
        if through is not None
        and (p.get("number") or 0) > through
        and p.get("status") == "planned"
    ]
    left = max(len(plans) - len(chapters), 0)
    unfinished = (
        bool(left)
        or (not bundled and (bible is not None or bool(chapters)))
        or any(p.get("status") != "written" for p in in_scope)
    )
    if kind == "outline":
        continuation = "prose"
    elif unfinished:
        continuation = "resume"
    elif beyond:
        continuation = "part"
    else:
        continuation = None

    def work(*, through_part, chapters_left: int, asks: bool, reason: str | None) -> dict:
        return {
            "through_part": through_part,
            "audit": True,
            "work_left": {"chapter": chapters_left, "ledger": chapters_left},
            "buys_anything": bool(chapters_left),
            "needs_confirmation": asks,
            "reason": reason,
        }

    if kind == "outline":
        resume = {
            "as_agreed": None,
            "next": work(
                through_part=None,
                chapters_left=5,
                asks=True,
                reason="the prose, after an outline confirmed for the outline only",
            ),
        }
    else:
        resume = {
            "as_agreed": work(
                through_part=through,
                chapters_left=(left or 5) if continuation == "resume" else 0,
                asks=False,
                reason=None,
            ),
            "next": work(
                through_part=(through or 0) + 1,
                chapters_left=5,
                asks=True,
                reason=f"prose past part {through}, the last part its run agreed to",
            )
            if continuation == "part"
            else None,
        }
    out.update(
        readable=True,
        state_version=state.get("state_version", 2),
        updated_at=saved,
        stage=state.get("stage"),
        kind=kind,
        agreed=agreed,
        holds={
            "blueprint": bible is not None,
            "title": bible.get("title") if isinstance(bible, dict) else None,
            "outline": outline is not None,
            "arcs": len((outline or {}).get("arcs") or []) if isinstance(outline, dict) else 0,
            "story_chapters": len(plans),
            "chapter_plans": len(plans),
            "chapters_written": written,
            "held_passes": [],
            "parts_gated": state.get("parts_gated") or {},
            "parts_delivered": [],
            "force_cleanup": None,
            "compactions": 0,
        },
        spend={
            "spent_usd": float(costs.get("total_usd", 0.0)),
            "calls": int(costs.get("calls", 0)),
            "failed_calls": 0,
            "unknown_cost_calls": 0,
            "assumed_usd": float(costs.get("assumed_usd") or 0.0),
        },
        resume_flags=(
            {
                "premise": str(state.get("premise") or ""),
                "duration": "1h",
                "parts": len(listed) or int(state.get("parts") or 1),
                "chapter_length": "12m",
                "wpm": 150,
                "arcs": "4-8",
                "chapter_workers": 1,
                "through_part": (through or 0) if kind == "prose" else 0,
                "no_audit": None,
                "model": "claude-opus-5-5",
                "audit_model": None,
            }
            if bible is not None or chapters or state.get("premise")
            else None
        ),
        resume=resume,
        continuation=continuation,
        folder={
            "bundles": [],
            "consistent": True,
            "newer_than_bundles": None,
            "outline_files": {
                "story_bible.json": same_file(root / "story_bible.json", bible),
                "outline.json": same_file(root / "outline.json", outline),
            },
            "problem": None,
        },
    )
    override = state.get("view")
    if isinstance(override, dict):
        for key, value in override.items():
            if key == "resume_flags" and isinstance(value, dict) and out["resume_flags"]:
                out["resume_flags"] = {**out["resume_flags"], **value}
            else:
                out[key] = value
    return out


def stamp(
    bundle: Path, verdict: str, gates: list[dict], notes: list[str] | None = None
) -> dict | None:
    """Re-stamp a real bundle as `validate` does, through mnp_core alone, and
    say what changed against the old stamp. None when there is no bundle
    here to stamp (the paths older tests pass are only names)."""
    if not ((bundle / "bundle.json").is_file() and (bundle / "script.json").is_file()):
        return None
    from datetime import datetime, timezone

    from mnp_core.models.bundle import (
        BundleManifest,
        BundlePlan,
        compute_hashes,
        seal_manifest,
    )
    from mnp_core.models.script import Script

    try:
        manifest = BundleManifest.model_validate_json(
            (bundle / "bundle.json").read_text(encoding="utf-8")
        )
        script = Script.model_validate_json(
            (bundle / "script.json").read_text(encoding="utf-8")
        )
    except Exception:
        return None
    old, new = manifest.hashes, compute_hashes(script)
    split = bool(old.audio and old.images)
    changed = [s for s in new.scenes if s in old.scenes and old.scenes[s] != new.scenes[s]]
    content = {
        "unchanged": new.script == old.script,
        "changed_scenes": changed,
        "changed_audio": [s for s in changed if not split or old.audio.get(s) != new.audio[s]],
        "changed_images": [
            s for s in changed if not split or old.images.get(s) != new.images[s]
        ],
        "hashes_split": split,
        "added_scenes": [s for s in new.scenes if s not in old.scenes],
        "removed_scenes": [s for s in old.scenes if s not in new.scenes],
        "changed_variants": [],
        "style_changed": old.style != new.style,
    }
    now = datetime.now(timezone.utc)
    manifest = manifest.model_copy(
        update={
            "hashes": new,
            "plan": BundlePlan(**script.plan.model_dump()),
            "validated_at": now,
            "validator": "mnp-story stub",
            "gates": manifest.gates.model_copy(update={"quality": verdict}),
        }
    )
    (bundle / "validation_report.json").write_text(
        json.dumps(
            {
                "validated_at": now.isoformat(),
                "validator": "mnp-story stub",
                "verdict": verdict,
                "gates": gates,
                "gates_not_run": [],
                "gate_settings": GATE_SETTINGS,
                **{k: v for k, v in content.items() if k not in ("unchanged", "hashes_split")},
                "variant_notes": list(notes or []),
                "plan_drift": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (bundle / "bundle.json").write_text(
        json.dumps(seal_manifest(manifest).model_dump(mode="json"), indent=2), encoding="utf-8"
    )
    return content


def validate(opts: dict, positional: list[str]) -> None:
    bundle = positional[0] if positional else ""
    root = Path(bundle) if bundle else None
    parts = (
        sorted(
            p
            for p in root.iterdir()
            if re.fullmatch(r"part_\d+", p.name) and (p / "bundle.json").is_file()
        )
        if root is not None and root.is_dir()
        else []
    )
    if not parts:
        entry, code = validate_one(opts, bundle)
        entries = [entry]
    else:
        answers = [validate_one(opts, str(p)) for p in parts]
        entries = [e for e, _ in answers]
        code = max(c for _, c in answers)
    worst = "fail" if any(e["verdict"] == "fail" for e in entries) else entries[0]["verdict"]
    say(
        {
            "schema_version": 2,
            "verdict": worst,
            "dry_run": opts.get("dry-run") is True,
            "bundles": entries,
            "exit_code": code,
        },
        code,
    )


def validate_one(opts: dict, bundle: str) -> tuple[dict, int]:
    broken = "broken" in bundle or bool(os.environ.get("MNP_STUB_VALIDATE_FAIL"))
    dry_run = opts.get("dry-run") is True
    verdict = "fail" if broken else "pass"
    gates = gate_results(broken)
    by_part = json.loads(os.environ.get("MNP_STUB_VALIDATE_PARTS") or "{}")
    if Path(bundle).name in by_part:
        verdict = by_part[Path(bundle).name]
        for gate in gates:
            if verdict == "fail" and gate["name"] == "thread_closure":
                gate["passed"] = False
                gate["findings"] = ["[the_blackout] closed by 0005, which no part has"]
    entry = {
        "path": bundle,
        "title": "",
        "verdict": verdict,
        "restamped": not dry_run,
        "gates": [{k: g[k] for k in ("name", "passed", "severity", "findings")} for g in gates],
        "not_checked": [],
        "degraded": False,
        "gate_settings": GATE_SETTINGS,
        "content": {
            "unchanged": True,
            "changed_scenes": [],
            "changed_audio": [],
            "changed_images": [],
            "hashes_split": True,
            "added_scenes": [],
            "removed_scenes": [],
            "changed_variants": [],
            "style_changed": False,
        },
        "renumbered": [],
        "relinked": {},
        "cleared_citations": [],
        "variant_notes": look_notes(Path(bundle)) if bundle else [],
        # Gate 10's promotions on the bundle's own counts: noted, never applied.
        "cast_promotable": [],
        "plan_drift": [],
    }
    override = os.environ.get("MNP_STUB_VALIDATE")
    replaced = json.loads(Path(override).read_text(encoding="utf-8")) if override else {}
    if "variant_notes" in replaced:
        entry["variant_notes"] = replaced["variant_notes"]
    if not dry_run:
        content = stamp(Path(bundle), verdict, gates, entry["variant_notes"])
        if content is not None:
            entry["content"] = content
    entry.update(replaced)
    return entry, 11 if entry["verdict"] == "fail" else 0


def main() -> None:
    argv = sys.argv[1:]
    log_invocation(argv)
    command, opts, positional = parse(argv)
    as_json = opts.get("json") is True

    if command == "schema":
        say(json.loads(Path(os.environ["MNP_STUB_SCHEMA"]).read_text(encoding="utf-8")))
    if command == "providers":
        say(providers_payload())
    if command == "estimate":
        if opts.get("duration") == "abc":
            refuse("cannot parse duration 'abc'", error="ConfigError")
        typed_config(opts)
        say(estimate_payload(opts))
    if command == "validate":
        validate(opts, positional)
    if command == "show":
        what = opts.get("what", "bible")
        view: dict = {"title": "The Drowned Courier"}
        if what == "bible" and positional:
            # The blueprint as the bundle holds it, when it holds one: what
            # the real view is read from, so text planted there reaches the
            # page through the CLI's answer.
            try:
                found = json.loads(
                    (Path(positional[0]) / "story_bible.json").read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                found = None
            if isinstance(found, dict):
                view = found
        if what == "closures" and positional:
            # The closed threads the bundle's continuity.json records, in the
            # CLI's shape: one entry per bundle.
            try:
                record = json.loads(
                    (Path(positional[0]) / "continuity.json").read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                record = {}
            threads = record.get("threads") if isinstance(record, dict) else None
            closures = [
                {
                    "thread_id": key,
                    "label": t.get("label", key),
                    "scene_id": t.get("resolved_by_scene_id"),
                    "chapter": t.get("resolved_in_chapter", ""),
                }
                for key, t in (threads or {}).items()
                if isinstance(t, dict)
                and t.get("status") == "closed"
                and t.get("resolved_by_scene_id")
            ]
            view = [
                {"bundle": positional[0], "part": None, "closures": closures, "problem": None}
            ]
        if what == "cast" and positional:
            view = cast_view(Path(positional[0]))
        if what == "checkpoint" and positional:
            if not Path(positional[0]).is_dir():
                refuse(f"there is no folder at {positional[0]}")
            view = checkpoint_view(Path(positional[0]))
        say({"schema_version": 2, what: view})
    if command == "generate" and opts.get("dry-run") is True:
        premise = opts.get("premise", "")
        output = Path(str(opts.get("output", "")))
        if not premise:
            refuse("give --premise or --premise-file")
        if premise == "stub:refuse":
            refuse(f"{output} already holds a finished bundle. Use --resume or --force.")
        resume = opts.get("resume") is True
        if resume and not (output / ".work" / "story_state.json").is_file():
            refuse(f"--resume found no checkpoint at {output / '.work' / 'story_state.json'}")
        finished = (output / "script.json").is_file() or any(output.glob("part_*/script.json"))
        if finished and not (opts.get("force") is True or resume):
            refuse(f"{output} already holds a finished bundle. Use --resume or --force.")
        config = opts.get("config")
        if isinstance(config, str) and "refused" in Path(config).read_text(encoding="utf-8"):
            refuse(f"{config}: the stub refuses this config", error="ConfigError")
        typed_config(opts)
        state_file = output / ".work" / "story_state.json"
        held = read_state(output) if resume else None
        if resume and held and held.get("premise") and held["premise"] != premise:
            refuse(
                f"{state_file} belongs to a different run — the premise, duration, part "
                "count, model set, or arc range has changed since it was written.",
                error="ResumeRefused",
            )
        payload = resume_price(opts, held) if resume else estimate_payload(opts)
        payload.update(dry_run_fields(opts, output, command="generate"))
        # As the CLI offers them: `warn` and `fail` buy no repair
        # (`runner.NO_REPAIR_POLICIES`), so none is offered as possible.
        policy = str(opts.get("gate-failure") or "regenerate")
        payload["repairs"] = {
            "max_regenerations": 0 if policy in ("warn", "fail") else 6,
            "priced_in": 3,
            "gate_failure": policy,
        }
        # As the CLI names them: each part folder this run writes, and the
        # parts an earlier call gated, which a resume keeps as they are.
        parts = int(opts.get("parts", 1) or 1)
        gated = (held or {}).get("parts_gated") or {}
        kept = sorted(int(n) for n in gated) if parts > 1 else []
        last = int(opts.get("through-part", 0) or 0) or parts
        payload["writes"] = (
            [f"{output}/part_{n:02d}/" for n in range(1, last + 1) if n not in kept]
            + [f"{output}/story.json"]
            if parts > 1
            else [f"{output}/"]
        )
        payload["keeps"] = [f"{output}/part_{n:02d}/" for n in kept]
        payload["premise"] = premise
        payload["replaces"] = (
            []
            if resume
            else [
                str(p)
                for p in (
                    *(output / n for n in ("script.json", "story_bible.json", "outline.json")),
                    state_file,
                )
                if p.is_file()
            ]
        )
        payload["checkpoint_replaced"] = str(state_file) in payload["replaces"]
        if opts.get("force") is True and not resume:
            # The earlier story's files this one does not write over: its
            # part folders when this is one video, its validation report.
            single = int(opts.get("parts", 1) or 1) == 1
            candidates = [*(sorted(output.glob("part_*/*")) if single else [])]
            candidates.append(output / "validation_report.json")
            payload["removes"] = [str(p) for p in candidates if p.is_file()]
        gap = agreement_gap(held, opts) if resume else None
        high = payload["estimate"]["high"]
        ceiling = payload["ceiling"]
        if ceiling["max_cost"]:
            # Spent, assumed and what is left, as the CLI compares them.
            counted = ceiling["spent_usd"] + ceiling["assumed_usd"]
            over = counted >= ceiling["max_cost"] or counted + high["usd"] > ceiling["max_cost"]
            ceiling["projection"] = "over" if over else "under"
        payload["confirmation"] = {
            "required": not resume or gap is not None,
            "usd": high["usd"],
            "calls": high["calls"],
            "reason": gap,
        }
        say(payload)
    if command == "outline" and opts.get("dry-run") is True:
        premise = opts.get("premise", "")
        output = Path(str(opts.get("output", "")))
        if not premise:
            refuse("give --premise or --premise-file")
        if premise == "stub:refuse":
            refuse("no protected names found", error="ConfigError")
        typed_config(opts)
        state_file = output / ".work" / "story_state.json"
        written = len((read_state(output) or {}).get("chapters") or [])
        if written:
            refuse(
                f"{state_file} holds a run with {written} chapter(s) written; an outline "
                "here would replace its checkpoint and they could no longer be resumed."
            )
        usd = float(os.environ.get("MNP_STUB_OUTLINE_USD", "0.57"))
        lines = [("bible", 1, 0.2), ("originality", 1, 0.13), ("outline", 1, 0.24)]
        payload = estimate_payload(opts)
        payload["estimate"].update(
            low=price(usd, 3, 5, lines), high=price(usd, 3, 8, lines), measured=True
        )
        payload["estimate"]["scope"]["chapters_priced"] = 0
        payload.update(dry_run_fields(opts, output, command="outline"))
        payload["repairs"] = None
        payload["writes"] = [
            *(str(output / n) for n in ("story_bible.json", "outline.json")),
            str(state_file),
        ]
        payload["replaces"] = [p for p in payload["writes"] if Path(p).is_file()]
        payload["checkpoint_replaced"] = state_file.is_file()
        # `outline` asks, as every paid command does.
        payload["confirmation"] = {"required": True, "usd": usd, "calls": 3, "reason": None}
        say(payload)
    if command == "audit" and opts.get("dry-run") is True:
        bundle = Path(positional[0] if positional else "")
        usd = float(os.environ.get("MNP_STUB_AUDIT_USD", "1.12"))
        chapters = audit_chapters(bundle, opts)
        payload = small_preflight(
            opts, bundle, command="audit", usd=usd, calls=len(chapters), chapters=chapters
        )
        payload.update(title=script_title(bundle), gates=gates_json(False))
        say(payload)
    if command == "regen-chapter" and opts.get("dry-run") is True:
        say(regen_preflight(opts, Path(positional[0] if positional else "")))
    if command in ("generate", "regen-chapter") and as_json:
        refuse("--json reports a --dry-run; follow a real run with --log-json")
    if command in PAID:
        run(command, opts, positional)
    refuse(f"No such command {command!r}.")


if __name__ == "__main__":
    main()
