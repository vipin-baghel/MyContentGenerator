"""The YAML config layer. PRD sections 3.2 and 3.5.

Precedence, highest first: **CLI flag → config file → package default.**
Secrets come from the environment instead (`mnp_core.infra.env`), because a
key in a file that gets committed is a different kind of problem.

The shape here is deliberately narrow. A config layer that can set anything
becomes a second, undocumented API for the tool, and every flag then has two
places to look when it misbehaves. Only settings an operator would plausibly
want to fix across runs are here; one-shot choices like `--premise`,
`--output` and `--resume` stay on the command line where they belong.

Unknown keys are an error, not a shrug. A config file is written once and
read for months, and `chapter_lenght: 12m` silently doing nothing is the kind
of bug that gets discovered from an invoice.

So is a value of the wrong type or out of range (PRD 3.5). Only the key names
used to be checked, so `max_gate_rounds: "2"` passed every pre-flight and
raised a `TypeError` once a part's prose had been bought. Every value is
parsed into a typed block (`StoryBlock` and the rest) when the file is read,
strictly — a quoted number is refused, not coerced — and a flag typed on the
command line is held to the same ranges (`check_values`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from mnp_core.infra.errors import ConfigError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from mnp_story.duration import MAX_PARTS, WPM_RANGE, parse_duration
from mnp_story.gates import GATE_POLICIES
from mnp_story.providers.llm.claude_cli import EFFORT_LEVELS

#: Every setting the file may carry, by block. A flag absent from here is
#: deliberately command-line only.
SCHEMA: dict[str, set[str]] = {
    "story": {
        "target_duration_s",
        "duration",
        "parts",
        "chapter_length",
        "words_per_minute",
        "arcs",
        "max_principal",
    },
    "llm": {"provider", "model", "audit_model", "timeout_s", "effort", "max_cost"},
    "quality": {
        "on_gate_failure",
        "max_gate_rounds",
        "max_total_regenerations",
        "duration_tolerance",
        "banned_phrases_file",
    },
    "originality": {"protected_names_file", "name_gate", "audit", "premise_audit"},
}

#: Keys that mean another key, and are read as it: an alias -> the key it
#: stands for. `target_duration_s` is the name PRD 3.2 gives the duration;
#: `premise_audit` is the old name for the blueprint's originality audit,
#: which it switched off while sounding like the premise guard.
ALIASES: dict[tuple[str, str], tuple[str, str]] = {
    ("story", "target_duration_s"): ("story", "duration"),
    ("originality", "premise_audit"): ("originality", "audit"),
}

#: Which flag each key sets: parameter name -> (block, key). Every command
#: that takes `--config` resolves its flags through this table, and
#: `mnp-story schema` publishes the same table, so a key cannot be offered to a
#: consumer without being honoured, or honoured without being published.
FLAG_KEYS: dict[str, tuple[str, str]] = {
    "duration": ("story", "duration"),
    "parts": ("story", "parts"),
    "chapter_length": ("story", "chapter_length"),
    "wpm": ("story", "words_per_minute"),
    "arcs": ("story", "arcs"),
    "max_principal": ("story", "max_principal"),
    "provider": ("llm", "provider"),
    "model": ("llm", "model"),
    "audit_model": ("llm", "audit_model"),
    "timeout": ("llm", "timeout_s"),
    "effort": ("llm", "effort"),
    "max_cost": ("llm", "max_cost"),
    "gate_failure": ("quality", "on_gate_failure"),
    "max_gate_rounds": ("quality", "max_gate_rounds"),
    "max_regenerations": ("quality", "max_total_regenerations"),
    "duration_tolerance": ("quality", "duration_tolerance"),
    "banned_phrases": ("quality", "banned_phrases_file"),
    "protected_names": ("originality", "protected_names_file"),
}

#: Keys that turn a `--no-*` flag on by being `false` in the file.
NEGATING_KEYS: dict[str, tuple[str, str]] = {
    "no_name_gate": ("originality", "name_gate"),
    "no_originality_audit": ("originality", "audit"),
}

#: Keys an operator reaches for that cannot be set, and why — said instead of
#: a spelling suggestion that would steer them to a different setting.
NOT_SETTABLE: dict[tuple[str, str], str] = {
    ("originality", "premise_guard"): (
        "the premise guard always runs, before any call, and has no switch; "
        "originality.audit switches off the blueprint's originality audit"
    ),
}


def unhonoured_keys() -> set[tuple[str, str]]:
    """Keys a file may carry that nothing reads. Empty, and kept so.

    Published by `mnp-story schema`, so a form built from it would not
    offer a setting that changes nothing. An alias is honoured when the key
    it stands for is.
    """
    honoured = set(FLAG_KEYS.values()) | set(NEGATING_KEYS.values())
    honoured |= {alias for alias, key in ALIASES.items() if key in honoured}
    return {(block, key) for block, keys in SCHEMA.items() for key in keys} - honoured


# -- the typed blocks (PRD 3.5) ---------------------------------------------------


class _Block(BaseModel):
    """Strict: YAML `"2"` is a string, and a string is not a count."""

    model_config = ConfigDict(extra="forbid", strict=True)


def _a_duration(value: object) -> object:
    """`3h`, `210m`, `1h30m`, or a number of seconds."""
    if value is None:
        return value
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("a duration is written like 3h, 210m or 1h30m, or is seconds")
    try:
        parse_duration(value)
    except ConfigError as exc:
        raise ValueError(str(exc)) from None
    return value


def _an_arc_range(value: object) -> object:
    """`5-8`, `6`, or PRD 3.2's `[5, 8]` — as the `5-8` the runner reads."""
    if value is None:
        return value
    if type(value) is int:
        low = high = value
    elif isinstance(value, list):
        if not 1 <= len(value) <= 2 or not all(type(v) is int for v in value):
            raise ValueError("an arc range is one or two whole numbers")
        low, high = value[0], value[-1]
    elif isinstance(value, str):
        first, dash, second = value.strip().partition("-")
        try:
            # A dash with nothing after it is half a range, not a single
            # count: `5-` was read as `5-5`.
            if dash and not second.strip():
                raise ValueError
            low, high = int(first), int(second or first)
        except ValueError:
            raise ValueError("an arc range is written like 5-8 or [5, 8]") from None
    else:
        raise ValueError("an arc range is written like 5-8 or [5, 8]")
    if not 1 <= low <= high:
        raise ValueError("an arc range runs upward from at least 1")
    return f"{low}-{high}"


def parse_arc_range(value: str) -> tuple[int, int]:
    """An `--arcs` flag as `(low, high)`, held to the rule a file's is.

    The flag used to be split on its own: `--arcs 8-5` was quietly clamped to
    `5-5` while `arcs: 8-5` in a preset was refused. Raises `ValueError`.
    """
    low, _, high = _an_arc_range(value).partition("-")
    return int(low), int(high)


def _one_of(value: object, choices: tuple[str, ...], *, blank: bool = False) -> object:
    if value is None or (blank and value == ""):
        return value
    if value not in choices:
        raise ValueError(f"must be one of {', '.join(choices)}")
    return value


class StoryBlock(_Block):
    #: Typed by their validators, which say what the value should look like
    #: rather than listing every member of a union it failed.
    duration: Any = None
    parts: int | None = Field(default=None, ge=1, le=MAX_PARTS)
    chapter_length: Any = None
    words_per_minute: int | None = Field(default=None, ge=WPM_RANGE[0], le=WPM_RANGE[1])
    arcs: Any = None
    max_principal: int | None = Field(default=None, ge=1)

    @field_validator("duration", "chapter_length")
    @classmethod
    def check_duration(cls, value: object) -> object:
        return _a_duration(value)

    @field_validator("arcs")
    @classmethod
    def check_arcs(cls, value: object) -> object:
        return _an_arc_range(value)


class LLMBlock(_Block):
    provider: str | None = None
    model: str | None = None
    audit_model: str | None = None
    timeout_s: float | None = Field(default=None, gt=0)
    effort: str | None = None
    max_cost: float | None = Field(default=None, ge=0)

    @field_validator("effort")
    @classmethod
    def check_effort(cls, value: object) -> object:
        return _one_of(value, EFFORT_LEVELS, blank=True)


class QualityBlock(_Block):
    on_gate_failure: str | None = None
    #: PRD 3.5 says [1, 5]; 0 is kept, and means the gates run once and
    #: nothing is rewritten for them — a setting the test suite relies on.
    max_gate_rounds: int | None = Field(default=None, ge=0, le=5)
    #: `null` sizes it to the story (PRD 6.8).
    max_total_regenerations: int | None = Field(default=None, ge=0)
    duration_tolerance: float | None = Field(default=None, gt=0, lt=1)
    banned_phrases_file: str | None = None

    @field_validator("on_gate_failure")
    @classmethod
    def check_policy(cls, value: object) -> object:
        return _one_of(value, GATE_POLICIES)


class OriginalityBlock(_Block):
    protected_names_file: str | None = None
    name_gate: bool | None = None
    audit: bool | None = None


BLOCKS: dict[str, type[_Block]] = {
    "story": StoryBlock,
    "llm": LLMBlock,
    "quality": QualityBlock,
    "originality": OriginalityBlock,
}


@dataclass
class Config:
    """Settings read from a file, typed and ready to be overridden by flags.

    Aliases are already folded into the keys they stand for.
    """

    story: dict[str, Any] = field(default_factory=dict)
    llm: dict[str, Any] = field(default_factory=dict)
    quality: dict[str, Any] = field(default_factory=dict)
    originality: dict[str, Any] = field(default_factory=dict)
    source: Path | None = None

    def get(self, block: str, key: str, default: Any = None) -> Any:
        block, key = ALIASES.get((block, key), (block, key))
        return getattr(self, block, {}).get(key, default)

    def pick(self, given: Any, *, on_cli: bool, block: str, key: str) -> Any:
        """Resolve one setting across the precedence chain.

        `on_cli` has to come from Click's parameter source, not from
        comparing the value to its default. Those look equivalent and are
        not: an operator typing `--parts 1` against a file saying `parts: 3`
        is deliberately overriding it, and value-comparison silently lets the
        file win because `1` happens to be the default. Ignoring a flag
        somebody just typed is the one failure this whole chain exists to
        prevent.
        """
        if on_cli:
            return given
        from_file = self.get(block, key)
        return given if from_file is None else from_file

    def negates(self, name: str) -> bool:
        """Whether the file turns the `--no-*` flag `name` on (`key: false`)."""
        return self.get(*NEGATING_KEYS[name]) is False


def load_config(path: Path | None) -> Config:
    """Read a config file, or return an empty one.

    A path that was asked for and does not exist is an error; no path at all
    is not. Silently running with defaults because a filename was mistyped is
    how a run ends up costing what the config was written to prevent.
    """
    if path is None:
        return Config()

    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: not valid YAML — {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: cannot be read — {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping of blocks, got {type(raw).__name__}")

    _reject_unknown(path, raw)
    blocks = _typed(path, _canonical(path, raw))
    return Config(**blocks, source=path)


def _canonical(path: Path, raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each block with its aliases folded into the keys they stand for.

    Both spellings at once is refused unless they agree: which one wins is
    exactly the question a file should never leave open.
    """
    out: dict[str, dict[str, Any]] = {b: dict(raw.get(b) or {}) for b in SCHEMA}
    for (block, alias), (_, key) in ALIASES.items():
        values = out[block]
        if alias not in values:
            continue
        value = values.pop(alias)
        if key in values and _meaning(key, values[key]) != _meaning(key, value):
            raise ConfigError(
                f"{path}: {block}.{alias} and {block}.{key} are the same setting and "
                f"disagree ({value!r} against {values[key]!r}); keep one"
            )
        values[key] = value
    return out


#: Keys whose value is a duration, compared as the seconds it parses to.
_DURATION_KEYS = frozenset({"duration", "chapter_length"})


def _meaning(key: str, value: object) -> object:
    """A value as the setting reads it, for telling whether two spellings agree.

    Compared as written, `target_duration_s: 7200` and `duration: 2h` were
    refused as disagreeing. A duration is compared as the seconds it parses
    to; anything else, or a duration that does not parse (the typed check
    says so next), as it is.
    """
    if key in _DURATION_KEYS and not isinstance(value, bool):
        try:
            return parse_duration(value)
        except (ConfigError, TypeError, ValueError):
            pass
    return value


def _typed(path: Path, blocks: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Every value checked against its declared type and range, all at once."""
    problems: list[str] = []
    typed: dict[str, dict[str, Any]] = {}
    for block, values in blocks.items():
        try:
            parsed = BLOCKS[block].model_validate(values)
        except ValidationError as exc:
            problems += [_problem(block, error) for error in exc.errors()]
            continue
        typed[block] = parsed.model_dump(exclude_unset=True)
    if problems:
        raise ConfigError(f"{path}: " + "; ".join(problems))
    return typed


def _problem(block: str, error: dict) -> str:
    where = ".".join(str(p) for p in (block, *error["loc"][:1]))
    message = str(error["msg"]).removeprefix("Value error, ")
    return f"{where}: {message} (got {error.get('input')!r})"


def check_values(values: Mapping[str, Any]) -> None:
    """Hold settings resolved from flags to the ranges the file is held to.

    `values` is keyed by flag parameter name (`FLAG_KEYS`). A file's values
    were checked when it was read, so what fails here was typed on the
    command line, and is named as the flag: `--max-gate-rounds 99` used to
    be taken as given.
    """
    by_block: dict[str, dict[str, Any]] = {}
    flag_of: dict[tuple[str, str], str] = {}
    for name, value in values.items():
        if name not in FLAG_KEYS or value is None:
            continue
        block, key = FLAG_KEYS[name]
        # A path flag arrives as a `Path` where the file holds a string.
        by_block.setdefault(block, {})[key] = str(value) if isinstance(value, Path) else value
        flag_of[(block, key)] = name
    problems: list[str] = []
    for block, given in by_block.items():
        try:
            BLOCKS[block].model_validate(given, strict=False)
        except ValidationError as exc:
            for error in exc.errors():
                key = str(error["loc"][0]) if error["loc"] else ""
                flag = "--" + flag_of.get((block, key), key).replace("_", "-")
                message = str(error["msg"]).removeprefix("Value error, ")
                problems.append(f"{flag}: {message} (got {error.get('input')!r})")
    if problems:
        raise ConfigError("; ".join(problems))


def _reject_unknown(path: Path, raw: dict[str, Any]) -> None:
    """A typo must not read as a default.

    `chapter_lenght: 12m` quietly doing nothing is discovered from an
    invoice, so every key is checked against the schema and the nearest
    legitimate spelling is suggested — never an old alias, and never for a
    key that names something that cannot be set.
    """
    from difflib import get_close_matches

    problems: list[str] = []
    for block, values in raw.items():
        if block not in SCHEMA:
            near = get_close_matches(block, SCHEMA, n=1)
            hint = f"; did you mean {near[0]!r}?" if near else ""
            problems.append(f"unknown block {block!r}{hint}")
            continue
        if values is None:
            continue
        if not isinstance(values, dict):
            problems.append(f"block {block!r} must be a mapping")
            continue
        current = [k for k in SCHEMA[block] if (block, k) not in ALIASES]
        for key in values:
            if key in SCHEMA[block]:
                continue
            if (block, key) in NOT_SETTABLE:
                problems.append(f"unknown key {block}.{key}: {NOT_SETTABLE[(block, key)]}")
                continue
            near = get_close_matches(str(key), current, n=1)
            hint = f"; did you mean {near[0]!r}?" if near else ""
            problems.append(f"unknown key {block}.{key}{hint}")

    if problems:
        raise ConfigError(
            f"{path}: " + "; ".join(problems) + ". Known blocks: " + ", ".join(sorted(SCHEMA))
        )


__all__ = [
    "ALIASES",
    "BLOCKS",
    "FLAG_KEYS",
    "NEGATING_KEYS",
    "NOT_SETTABLE",
    "SCHEMA",
    "Config",
    "check_values",
    "load_config",
    "unhonoured_keys",
]
