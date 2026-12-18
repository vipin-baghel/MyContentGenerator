"""The New story form, generated from `mnp-story schema --json`. PRD 12.5, 12.7 item 8.

Every option `generate` or `outline` has is an input here, typed from the
schema — `integer`, `number`, `boolean`, `choice`, `path`, `string` — with the
schema's default as the placeholder and its help beside it. Nothing is
hand-copied: an option the CLI gains appears on the form (under "Other
options" until someone gives it a group), and one it loses disappears.

Four inputs are up front, because they are the ones every story sets:
premise, duration, parts and the output folder. The rest sit in a collapsed
"Advanced" section (PRD 12.5: the defaults are the recommendation). An input
left untouched is **not sent**, so a `--config` preset and the CLI's own
defaults apply rather than a copy of them frozen into the form.

The one exception is the LLM backend (`BACKEND`): which account a run bills
is chosen deliberately, as radio buttons above the rest, each described and
marked with whether mnp-story can use it now (`providers --json`), and the
one checked is always sent.

A handful of options are the web's to set, never a field: `MANAGED`, each
with the reason. `tests/test_web_new.py` fails if a parameter of `generate`
or `outline` is neither on the form nor in that set.

Nothing here knows what an option means to the story side. Where a value
reaches the filesystem — the output folder, a preset — this module keeps it
inside the stories root or the workspace; everything else is passed on as
typed and checked by `commands.build` against the same schema.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mnp_web.commands import name_problem
from mnp_web.library import MAX_DEPTH

#: Parameters the web sets itself, with why. Never form fields.
MANAGED: dict[str, str] = {
    "as_json": "the web reads the pre-flight as JSON itself",
    "log_json": "every run started here streams its events (--log-json) to the Run screen",
    "yes": (
        "this server sets --yes itself once the review page's confirmation (or the "
        "standing one under confirm_above_usd) admits a run the CLI would ask about; "
        "there is no web equivalent"
    ),
    "dry_run": "the review page runs the free pre-flight (--dry-run) itself",
    "resume": (
        "a resume is reviewed from the Run screen of the run it continues, or from the "
        "Library and Story screens: an unfinished run started elsewhere, the prose of "
        "an outline, the next part of a story bought a part at a time"
    ),
}

#: The commands the form starts, and what the switch calls them.
MODES: dict[str, str] = {
    "outline": "Outline only — review before buying prose",
    "generate": "Full story",
}
DEFAULT_MODE = "outline"

#: Up front, in this order: what every story sets.
UP_FRONT = ("premise", "duration", "parts", "output")

#: The LLM backend: which account a run bills, chosen on its own near the top
#: as one of a set of radio buttons, never left to a default in a collapsed
#: section. A run uses exactly one — the Claude Code login (`claude_cli`) or
#: the Anthropic API credentials (`anthropic`) — and the chosen one is always
#: sent, so what the form shows checked is what bills, a preset's
#: `llm.provider` included.
BACKEND = "provider"
#: The hidden control beside it: the backend the page pre-selected on its
#: own (from the preset, or the CLI default), empty once the operator or the
#: run continued chose one. A posted backend equal to it was left untouched,
#: so it follows the preset chosen since (`routes.new.backend_choice`).
BACKEND_AUTO = f"{BACKEND}_auto"

#: The Advanced section, grouped. A parameter in none of these goes under
#: "Other options", so a new CLI flag is still offered.
GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "shape",
        "Story shape",
        ("premise_file", "through_part", "chapter_length", "wpm", "arcs", "max_principal"),
    ),
    (
        "model",
        "Model, effort and cost",
        (
            "model",
            "audit_model",
            "effort",
            "allow_unknown_model",
            "timeout",
            "max_cost",
        ),
    ),
    (
        "quality",
        "Quality gates and repairs",
        (
            "no_audit",
            "gate_failure",
            "max_regenerations",
            "max_gate_rounds",
            "duration_tolerance",
            "banned_phrases",
        ),
    ),
    (
        "originality",
        "Originality and names",
        ("protected_names", "no_name_gate", "no_originality_audit"),
    ),
    ("control", "Run control", ("chapter_workers", "force", "log_level")),
    ("preset", "Config preset", ("config",)),
)
OTHER_GROUP = ("other", "Other options")

#: Form fields that are not options. `resume_of` names the unfinished run a
#: resume continues (`routes.new`), and becomes `--resume` there.
FORM_CONTROLS = frozenset(
    {"command", "action", "from_story", "review", "resume_of", BACKEND_AUTO}
)

#: A folder under the stories root: up to three name segments, no `..`, no
#: drive, no backslash. Relative, and resolved under the root by
#: `commands.build`, which rejects anything that still escapes.
_FOLDER = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}(/[A-Za-z0-9][A-Za-z0-9._-]{0,79}){0,2}$"
)
_TRUE = ("on", "true", "1", "yes")


@dataclass(frozen=True)
class Field:
    """One input, as the schema describes its parameter."""

    name: str
    #: `--chapter-length`: the flag it becomes.
    flag: str
    title: str
    #: textarea, text, integer, number, checkbox, tristate, select, path,
    #: preset, lines, backend (radio buttons).
    widget: str
    help: str = ""
    placeholder: str = ""
    #: `(value, label)` for a select; the first is always "" = the default.
    choices: tuple[tuple[str, str], ...] = ()
    #: `(value, reason)`: choices the CLI publishes as refused. Shown, never offered.
    disabled: tuple[tuple[str, str], ...] = ()
    #: For a free-text input with known values (models).
    suggestions: tuple[str, ...] = ()
    config_key: str | None = None
    required: bool = False


@dataclass
class Group:
    key: str
    title: str
    fields: list[Field] = field(default_factory=list)


@dataclass
class Form:
    """The whole form for one command."""

    command: str
    up_front: list[Field]
    groups: list[Group]
    #: `(name, why)` for the parameters the web sets itself.
    managed: list[tuple[str, str]]
    #: The backend choice (`BACKEND`), shown on its own; None when the
    #: command takes no `--provider`.
    backend: Field | None = None

    @property
    def fields(self) -> list[Field]:
        backend = [self.backend] if self.backend is not None else []
        return backend + self.up_front + [f for g in self.groups for f in g.fields]

    def field(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)


# -- building ------------------------------------------------------------------


def command_params(schema: dict, command: str) -> list[dict]:
    for spec in schema.get("commands", []):
        if spec.get("name") == command:
            return list(spec.get("params", []))
    return []


def build_form(schema: dict, command: str, *, presets: list[str] = ()) -> Form:
    """The form for `command`, from the schema alone (plus the preset names)."""
    params = {p["name"]: p for p in command_params(schema, command)}
    offered = {n: p for n, p in params.items() if n not in MANAGED}
    up_front = [field_for(schema, offered[n], presets) for n in UP_FRONT if n in offered]
    backend = backend_field(schema, offered[BACKEND]) if BACKEND in offered else None
    placed = {*UP_FRONT, BACKEND}
    groups: list[Group] = []
    for key, title, names in GROUPS:
        group = Group(key, title)
        for name in names:
            if name in offered:
                group.fields.append(field_for(schema, offered[name], presets))
                placed.add(name)
        if group.fields:
            groups.append(group)
    rest = [p for n, p in offered.items() if n not in placed]
    if rest:
        groups.append(Group(*OTHER_GROUP, [field_for(schema, p, presets) for p in rest]))
    managed = [(n, MANAGED[n]) for n in params if n in MANAGED]
    return Form(command, up_front, groups, managed, backend=backend)


def backend_field(schema: dict, param: dict) -> Field:
    """The backend choice: every backend the CLI offers as a radio button,
    the ones it refuses listed with the reason and never offered. The
    placeholder is the CLI's default backend, the one checked until another
    is chosen."""
    select = field_for(schema, param, [])
    default = str((schema.get("defaults") or {}).get("provider") or "")
    offered = sorted((c for c in select.choices if c[0]), key=lambda c: c[0] != default)
    return Field(
        name=select.name,
        flag=select.flag,
        title="LLM backend — which account pays",
        widget="backend",
        help=select.help,
        placeholder=default,
        choices=tuple(offered),
        disabled=select.disabled,
        config_key=select.config_key,
    )


def _long_flag(param: dict) -> str:
    flags = param.get("flags") or []
    return next((f for f in flags if f.startswith("--")), flags[0] if flags else param["name"])


def _title(name: str) -> str:
    return name.replace("_", " ").capitalize()


def field_for(schema: dict, param: dict, presets: list[str]) -> Field:
    name = param["name"]
    kind = param.get("type", "string")
    default = param.get("default")
    help_text = (param.get("help") or "").strip()
    common = dict(
        name=name,
        flag=_long_flag(param),
        title=_title(name),
        help=help_text,
        config_key=param.get("config_key"),
        required=bool(param.get("required")),
    )
    if name == "premise":
        return Field(
            widget="textarea", placeholder="One line: who, what power, and its price.", **common
        )
    if name == "output":
        return Field(
            widget="text", placeholder="a folder name under the stories root", **common
        )
    if name == "config":
        choices = (("", "none — the CLI's defaults"), *((p, p) for p in presets))
        return Field(widget="preset", choices=choices, **common)
    if param.get("multiple"):
        return Field(widget="lines", placeholder="one per line", **common)
    if kind == "boolean":
        # A checkbox can say "on" or nothing, which is exactly "set" or "not
        # sent" for a flag that defaults off. One that defaulted on would need
        # a third state to be left untouched.
        if default in (False, None):
            return Field(widget="checkbox", **common)
        return Field(
            widget="tristate",
            choices=(("", f"default ({_shown(default)})"), ("true", "on"), ("false", "off")),
            **common,
        )
    if kind == "choice":
        disabled = dict(param.get("disabled_choices") or {})
        if name == "provider":
            for provider in schema.get("providers", []):
                if not provider.get("enabled", True):
                    disabled.setdefault(
                        provider.get("name"), provider.get("reason") or "disabled"
                    )
        placeholder = _placeholder(schema, param)
        choices = (("", f"default ({placeholder})" if placeholder else "default"),)
        choices += tuple((c, c) for c in param.get("choices") or [] if c not in disabled)
        return Field(
            widget="select",
            choices=choices,
            disabled=tuple(disabled.items()),
            placeholder=placeholder,
            **common,
        )
    widget = {"integer": "integer", "number": "number", "path": "path"}.get(kind, "text")
    suggestions: tuple[str, ...] = ()
    if name in ("model", "audit_model"):
        suggestions = tuple(schema.get("known_models") or ())
    return Field(
        widget=widget,
        placeholder=_placeholder(schema, param),
        suggestions=suggestions,
        **common,
    )


def _shown(value: object) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


def _placeholder(schema: dict, param: dict) -> str:
    """The schema default, or where the CLI says the default comes from."""
    default = param.get("default")
    defaults = schema.get("defaults") or {}
    name = param["name"]
    if name == "model" and not default:
        return f"{defaults.get('model', '')} (the default for every pass)".strip()
    if name == "audit_model" and not default:
        audit = (defaults.get("models") or {}).get("audit") or defaults.get("model") or ""
        return f"{audit} (default)".strip()
    if name == "effort" and not default:
        return (
            f"{defaults.get('effort')} on {defaults.get('provider')}"
            if defaults.get("effort")
            else ""
        )
    if default in (None, ""):
        return ""
    if isinstance(default, float) and default == 0.0 and name == "max_cost":
        return "0 = unlimited"
    return _shown(default)


# -- reading a submitted form -----------------------------------------------------------


@dataclass
class Submitted:
    """A posted form, as options for `commands.build` and as values to show again."""

    command: str
    #: Only what was touched, keyed by parameter name.
    options: dict
    #: Every posted value, as posted, to fill the form in again.
    values: dict[str, str]
    #: Problems found before the CLI is asked: shown on the form.
    problems: list[str] = field(default_factory=list)


def mode_of(value: object) -> str:
    return value if isinstance(value, str) and value in MODES else DEFAULT_MODE


def read_form(
    schema: dict,
    data: Mapping[str, object],
    *,
    presets_dir: Path,
    stories_root: Path,
) -> Submitted:
    """The options a posted form asks for. Untouched inputs are not sent."""
    command = mode_of(data.get("command"))
    form = build_form(schema, command, presets=list_presets(presets_dir))
    values = {k: str(v) for k, v in data.items() if isinstance(v, str)}
    options: dict = {}
    problems: list[str] = []
    known = {f.name for f in form.fields}

    for f in form.fields:
        raw = data.get(f.name)
        text = raw.strip() if isinstance(raw, str) else ""
        if f.widget == "checkbox":
            if text.lower() in _TRUE:
                options[f.name] = True
            continue
        if f.widget == "tristate":
            if text in ("true", "false"):
                options[f.name] = text == "true"
            continue
        if not text:
            continue
        if f.widget == "preset":
            path = preset_path(presets_dir, text)
            if path is None or not path.is_file():
                problems.append(f"there is no preset named {text!r}")
            else:
                options[f.name] = str(path)
            continue
        if f.name == "output":
            # A continuation's folder already exists, and may have been
            # named in a shell: held to what can exist, not to what this
            # form would create (`folder_problem`).
            continues = text == str(data.get("resume_of") or "").strip()
            problem = folder_problem(text, existing=continues)
            if problem:
                problems.append(problem)
            else:
                options[f.name] = text
            continue
        if f.widget == "lines":
            options[f.name] = [line.strip() for line in text.splitlines() if line.strip()]
            continue
        # Kept as text: `commands.build` types it against the schema and says
        # what is wrong in the schema's words.
        options[f.name] = text

    # A value typed into the other mode's field and then switched away from.
    other = [
        name
        for name, raw in data.items()
        if name not in known
        and name not in FORM_CONTROLS
        and isinstance(raw, str)
        and raw.strip()
        and name not in MANAGED
    ]
    what = "an outline" if command == "outline" else "a full story"
    for name in other:
        problems.append(f"{name!r} does not apply to {what} — clear it, or switch back")

    if (
        "output" in known
        and "output" not in options
        and not any("output" in p for p in problems)
    ):
        premise = options.get("premise")
        suggestion = suggest_folder(premise if isinstance(premise, str) else "", stories_root)
        options["output"] = suggestion
        values["output_suggested"] = suggestion
    return Submitted(command, options, values, problems)


def form_values(schema: dict, command: str, options: Mapping[str, object]) -> dict[str, str]:
    """A request's options (`argv.json`'s, typed) as `command`'s form values:
    what a continuation of that run is filled in with. Only the form's own
    inputs; a preset (`config`) is the caller's to name, since a run is
    given a pinned copy and the form offers names."""
    form = build_form(schema, command)
    values: dict[str, str] = {}
    for f in form.fields:
        raw = options.get(f.name)
        if raw is None or f.widget == "preset":
            continue
        if f.widget == "checkbox":
            if raw is True:
                values[f.name] = "on"
        elif f.widget == "tristate":
            if isinstance(raw, bool):
                values[f.name] = "true" if raw else "false"
        elif f.widget == "lines" and isinstance(raw, list):
            values[f.name] = "\n".join(str(v) for v in raw)
        elif not isinstance(raw, (dict, list)):
            values[f.name] = str(raw)
    return values


def folder_problem(text: str, *, existing: bool = False) -> str | None:
    """Why `text` is not a folder name under the stories root, or None.

    A folder this form creates is held to plain ASCII names. `existing` is a
    continuation's folder (`resume_of`), which is already there — written
    from a shell, or renamed — and is held only to what the CLI and
    `commands.name_problem` refuse, plus what the Library can list: no
    hidden segment, at most `MAX_DEPTH` levels. Held to the ASCII rule, a
    story in "The Drowned Courier" was listed with a continuation whose form
    refused its own folder, with nothing on any screen able to continue it.
    `_resume_problem` then holds it to the story it continues.
    """
    cleaned = text.strip().strip("/")
    if ".." in cleaned.split("/") or "\\" in cleaned or ":" in cleaned or text.startswith("/"):
        return f"output {text!r} must be a folder under the stories root, not a path"
    if existing:
        segments = cleaned.split("/")
        if len(segments) > MAX_DEPTH or any(not s or s.startswith(".") for s in segments):
            return (
                f"output {text!r} must be a folder the Library lists: at most "
                f"{MAX_DEPTH} levels deep, none hidden"
            )
    elif not _FOLDER.match(cleaned):
        return (
            f"output {text!r} must be a folder name — letters, digits, '.', '_' or '-', "
            "at most three levels deep"
        )
    for part in cleaned.split("/"):
        problem = name_problem(part)
        if problem:
            return f"output {text!r}: {problem}"
    return None


def suggest_folder(premise: str, stories_root: Path) -> str:
    """A folder name for a premise: its first words, not yet taken under the root.

    A suggestion, shown and editable, not the CLI's own default (which
    carries a timestamp and sits under the server's working directory).
    """
    words = re.findall(r"[a-z0-9]+", premise.lower())
    base = "_".join(words[:6])[:40].strip("_") or "story"
    if name_problem(base):
        base = f"{base}_story"  # "aux" or "con" alone: a device name on Windows
    candidate, n = base, 2
    while (stories_root / candidate).exists():
        candidate = f"{base}_{n}"
        n += 1
    return candidate


# -- presets on disk -------------------------------------------------------------------

#: A preset's name: its file is `<workspace>/presets/<name>.yaml`.
PRESET_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
PRESET_SUFFIX = ".yaml"


def presets_dir(workspace: Path) -> Path:
    return workspace / "presets"


def preset_path(directory: Path, name: str) -> Path | None:
    """The file for a preset name, or None for a name that is not one.

    Only names matching `PRESET_NAME` — no separators, no dots — so the path
    cannot leave the presets directory; checked again after resolving. Nor a
    Windows device name (`nul`, `com1`): `nul.yaml` is the null device there,
    which takes a save and keeps nothing.
    """
    if not PRESET_NAME.match(name or "") or name_problem(name) is not None:
        return None
    path = (directory / f"{name}{PRESET_SUFFIX}").resolve()
    if path.parent != directory.resolve():
        return None
    return path


def list_presets(directory: Path) -> list[str]:
    """Preset names, sorted. Reading only: a page view never creates the directory."""
    if not directory.is_dir():
        return []
    return sorted(
        p.stem
        for p in directory.glob(f"*{PRESET_SUFFIX}")
        if p.is_file() and PRESET_NAME.match(p.stem)
    )


__all__ = [
    "BACKEND",
    "BACKEND_AUTO",
    "DEFAULT_MODE",
    "GROUPS",
    "MANAGED",
    "MODES",
    "UP_FRONT",
    "Field",
    "Form",
    "Group",
    "Submitted",
    "backend_field",
    "build_form",
    "command_params",
    "field_for",
    "folder_problem",
    "form_values",
    "list_presets",
    "mode_of",
    "preset_path",
    "presets_dir",
    "read_form",
    "suggest_folder",
]
