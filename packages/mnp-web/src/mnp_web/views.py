"""Presentation helpers for the screens: template filters, URLs, the transcript.

Formatting only. Nothing here decides anything about a story; the numbers it
formats are the ones the bundle carries.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from mnp_core.models.bundle import Spend

from mnp_web.reports import fmt_seconds, verdict_title


def fmt_when(value: datetime | None) -> str:
    """`2026-09-25 15:14 UTC`. Stored stamps are UTC; shown as UTC, labelled."""
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def fmt_stamp(value: str | None) -> str:
    """A job index timestamp (`2026-09-25T13:22:07Z`) as `fmt_when` shows one."""
    if not value:
        return "—"
    try:
        return fmt_when(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        return value


def fmt_usd(value: float | int | None) -> str:
    if value is None:
        return "—"
    return f"${value:,.2f}"


def fmt_spend(spend: Spend | None, assumed_usd: float | None = None) -> str:
    """`$19.53 over 49 calls`, saying when part of it is unknowable — and,
    when the record says it (a checkpoint's `assumed_usd`; a bundle's spend
    never carries it), the price the ceiling assumed for those calls."""
    if spend is None:
        return "unknown"
    calls = "call" if spend.calls == 1 else "calls"
    text = f"{fmt_usd(spend.total_usd)} over {spend.calls:,} {calls}"
    if spend.unknown_cost_calls and assumed_usd:
        text += (
            f" ({spend.unknown_cost_calls} of unknown cost, so this is a floor; the "
            f"ceiling assumes about {fmt_usd(assumed_usd)} for them and counts it too)"
        )
    elif spend.unknown_cost_calls:
        text += f" ({spend.unknown_cost_calls} of unknown cost, so this is a floor)"
    elif assumed_usd:
        text += (
            f" (and about {fmt_usd(assumed_usd)} assumed for calls of unknown cost, "
            "which the ceiling counts)"
        )
    return text


def fmt_number(value: int | float | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.0f}"


def fmt_duration(value: float | int | None) -> str:
    return "—" if value is None else fmt_seconds(value)


def verdict_class(verdict: str | None) -> str:
    """A CSS class. The label is always text too, never colour alone."""
    return {
        "pass": "v-pass",
        "pass_with_warnings": "v-warn",
        "fail": "v-fail",
        # An audit's verdict (`audit` run.finish).
        "clean": "v-pass",
        "incomplete": "v-warn",
        "contradictions": "v-fail",
    }.get(verdict or "", "v-none")


def story_url(rel: str, *, part: int | None = None, section: str | None = None) -> str:
    """The Story screen for a story, relative to the stories root."""
    query = {k: v for k, v in (("part", part), ("section", section)) if v is not None}
    base = "/story/" + quote(rel, safe="/")
    return base + (f"?{urlencode(query)}" if query else "")


def edit_url(
    rel: str, *, part: int | None = None, action: str = "", **query: str | int | None
) -> str:
    """The Edit screen for a story (`action` empty), or one of its actions:
    `scene/<id>`, `scene/<id>/delete`, `scene/<id>/insert`, `scene/<id>/cast`,
    `chapter/<ch>`, `discard`, `restore`, `validate`."""
    base = "/story/" + quote(rel, safe="/") + "/edit"
    if action:
        base += "/" + quote(action, safe="/")
    wanted = {"part": part, **query}
    wanted = {k: v for k, v in wanted.items() if v is not None and v != ""}
    return base + (f"?{urlencode(wanted)}" if wanted else "")


def archive_url(rel: str) -> str:
    """Where a story is archived from (a POST)."""
    return "/story/" + quote(rel, safe="/") + "/archive"


def delete_url(rel: str) -> str:
    """A story's deletion: what it removes, and the confirmation."""
    return "/story/" + quote(rel, safe="/") + "/delete"


def manage_offered(story) -> bool:
    """Whether the Library offers Archive and Delete for a story: a folder
    that is one story, under the root — not a link out of it, nor a run's
    folder with nothing in it yet. Whether a run holds it now is the
    caller's to say; the routes refuse it either way."""
    return not story.linked_out and story.kind != "run_only"


def edit_offered(story) -> bool:
    """Whether a story has a bundle the Edit screen can open."""
    from mnp_web.edits import offers_edit

    return offers_edit(story)


def validate_offered(story) -> list:
    """`(part number or None, bundle)` for each bundle of `story` whose script
    does not load but which the Edit screen can validate (`edits.offers_validate`)."""
    from mnp_web.edits import offers_validate

    return offers_validate(story)


def regen_offered(story) -> bool:
    """Whether "Regenerate this chapter…" is offered (`rework.regen_offered`)."""
    from mnp_web.routes.rework import regen_offered as offered

    return offered(story)


def regen_blocked(story, chapter_id: str) -> str:
    """Why a regeneration of `chapter_id` is refused for hand edits elsewhere
    in its part, from the story's checkpoint view (`rework.regen_blocked`)."""
    from mnp_web.routes.rework import regen_blocked as blocked

    return blocked(story, chapter_id)


def audit_offered(story) -> bool:
    """Whether "Re-run the consistency audit…" is offered (`rework.audit_offered`)."""
    from mnp_web.routes.rework import audit_offered as offered

    return offered(story)


def regen_url(rel: str, chapter: str) -> str:
    """The form that regenerates `chapter` of the story at `rel`."""
    return "/story/" + quote(rel, safe="/") + "/regenerate?" + urlencode({"chapter": chapter})


def audit_url(rel: str, *, part: int | None = None) -> str:
    """The form that re-runs the consistency audit on a bundle of `rel`."""
    return "/story/" + quote(rel, safe="/") + "/audit" + (f"?part={part}" if part else "")


def stale_reason(bundle):
    """Why a bundle's stamp no longer vouches for it (`library.stale_reason`)."""
    from mnp_web.library import stale_reason as reason

    return reason(bundle)


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def shell_arg(value: str | Path, *, windows: bool | None = None) -> str:
    """A path as one argument in a command the page offers to copy.

    A stories root under `C:\\Users\\...\\My Github` holds a space, and pasted
    bare it is two arguments. Windows' shells take double quotes (`cmd`,
    PowerShell); POSIX ones get `shlex.quote`, where double quotes would
    still expand `$`.
    """
    text = str(value)
    if windows if windows is not None else os.name == "nt":
        return subprocess.list2cmdline([text])
    return shlex.quote(text)


FILTERS = {
    "when": fmt_when,
    "stamp": fmt_stamp,
    "usd": fmt_usd,
    "spend": fmt_spend,
    "number": fmt_number,
    "duration": fmt_duration,
    "verdict_class": verdict_class,
    "verdict_title": verdict_title,
    "shell_arg": shell_arg,
}

GLOBALS = {
    "story_url": story_url,
    "edit_url": edit_url,
    "edit_offered": edit_offered,
    "validate_offered": validate_offered,
    "stale_reason": stale_reason,
    "plural": plural,
    "regen_offered": regen_offered,
    "regen_blocked": regen_blocked,
    "audit_offered": audit_offered,
    "regen_url": regen_url,
    "audit_url": audit_url,
    "archive_url": archive_url,
    "delete_url": delete_url,
    "manage_offered": manage_offered,
}


# -- the transcript ---------------------------------------------------------------


@dataclass(frozen=True)
class Block:
    #: `heading`, `para` or `cliffhanger`.
    kind: str
    text: str
    anchor: str | None = None


@dataclass
class Transcript:
    title: str = ""
    blocks: list[Block] = field(default_factory=list)

    @property
    def chapters(self) -> list[Block]:
        return [b for b in self.blocks if b.kind == "heading"]


_RULE = re.compile(r"^([=\-])\1{2,}$")
_CHAPTER_HEAD = re.compile(r"^CH\s*(\d+)\b", re.IGNORECASE)
_CLIFF = re.compile(r"^\[cliffhanger:\s*(.*)\]$", re.S)


def parse_transcript(text: str) -> Transcript:
    """`transcript.txt`, as blocks a template can set in a readable column.

    The file is what `mnp-story` writes for review: a title underlined with
    `=`, then each chapter as a heading underlined with `-`, its narration a
    paragraph per scene, and the plan's cliffhanger in brackets. A heading is
    recognised by its underline, so an edited file still reads; each gets an
    anchor named for its chapter (`ch_03`) so a link can land on it.
    """
    chunks = [c.strip() for c in re.split(r"\n\s*\n", text.strip()) if c.strip()]
    out = Transcript()
    seen: set[str] = set()
    i = 0
    while i < len(chunks):
        chunk = chunks[i]
        underline = chunks[i + 1] if i + 1 < len(chunks) else ""
        rule = _RULE.match(underline)
        if rule and rule.group(1) == "=" and not out.title and not out.blocks:
            out.title = chunk
            i += 2
            continue
        if rule and rule.group(1) == "-":
            match = _CHAPTER_HEAD.match(chunk)
            anchor = f"ch_{match.group(1)}" if match else f"chapter-{len(out.chapters) + 1}"
            while anchor in seen:
                anchor += "-"
            seen.add(anchor)
            out.blocks.append(Block("heading", chunk, anchor))
            i += 2
            continue
        cliff = _CLIFF.match(chunk)
        if cliff:
            out.blocks.append(Block("cliffhanger", cliff.group(1).strip()))
        else:
            out.blocks.append(Block("para", chunk))
        i += 1
    return out


__all__ = [
    "FILTERS",
    "GLOBALS",
    "Transcript",
    "edit_url",
    "fmt_spend",
    "fmt_when",
    "parse_transcript",
    "shell_arg",
    "story_url",
]
