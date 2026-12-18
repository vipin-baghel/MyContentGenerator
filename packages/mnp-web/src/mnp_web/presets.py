"""Config presets: `--config` files, kept in the workspace. PRD 3.2, 12.5.

A preset is the YAML file `mnp-story --config` reads — `generate`, `outline`
and `estimate` all do (`schema --json`'s `config.read_by`) — stored as
`<workspace>/presets/<name>.yaml` and offered on the New story form, for an
outline and a full story alike, and passed to the live estimate. The
editor is generated from `schema --json`'s `config.keys`: only the keys the
CLI honours are offered — each typed from the flag it maps to, so a preset
can hold nothing a flag could not, and each saying which commands read it —
and the keys it accepts but never reads are listed with that said, rather
than offered as settings that change nothing. A key that is another name
for one (`alias_of`) is listed, not offered: a file setting both to
different values is refused.

A preset is checked by the CLI before it is saved: written to a pending file
beside the others, run through `generate --dry-run --json --config`, and
moved into place only if that passes. The dry run loads the file with the
same code a real run does, so an unknown key, an unparseable duration or a
disabled backend is refused in the CLI's words, and a preset that is on disk
is one a run can start with.

Names are `[a-z0-9][a-z0-9_-]*`, so a name is never a path; every path is
also resolved and checked to be inside the presets directory.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from mnp_core.infra.redaction import Redactor

from mnp_web import forms
from mnp_web.commands import Roots, name_problem

#: What the check's dry run is told the story is about: generic, so the
#: premise guard has nothing to object to and the check is about the file.
CHECK_PREMISE = "a preset check: a courier crosses a flooded city at night"

_TRUE, _FALSE = ("true", "on", "yes", "1"), ("false", "off", "no", "0")


class PresetError(Exception):
    """A preset request refused: a bad name, a missing preset, a bad value."""

    def __init__(self, detail: str, *, problems: list[str] | None = None, status: int = 422):
        super().__init__(detail)
        self.detail = detail
        self.problems = problems or [detail]
        self.status = status


@dataclass(frozen=True)
class Key:
    """One honoured config key, with the input its flag implies."""

    block: str
    key: str
    #: `story.duration`: also the form field's name.
    path: str
    param: str
    flag: str
    negates: bool
    field: forms.Field
    #: The commands that read it (`schema --json`'s `read_by`); empty when
    #: the schema does not say.
    read_by: tuple[str, ...] = ()


@dataclass
class Editor:
    keys: list[Key]
    #: `(path, why)` for keys a file may carry that nothing reads.
    unhonoured: list[tuple[str, str]]
    #: `(path, the key it is another name for)`: accepted in a file, not
    #: offered — setting both to different values is refused.
    aliases: list[tuple[str, str]] = field(default_factory=list)
    #: The commands that read a config file at all.
    readers: tuple[str, ...] = ()

    def read_by_note(self, key: Key) -> str:
        """Which commands read `key`, when not every one that reads a file
        does: `quality.*` shapes a full story, not an outline or a price."""
        if not key.read_by or set(self.readers) <= set(key.read_by):
            return ""
        return "Read by " + " and ".join(key.read_by) + " only."

    def blocks(self) -> list[tuple[str, list[Key]]]:
        order: list[str] = []
        for k in self.keys:
            if k.block not in order:
                order.append(k.block)
        return [(b, [k for k in self.keys if k.block == b]) for b in order]


def editor(schema: dict) -> Editor:
    """The preset editor, from `config.keys` and `generate`'s parameters."""
    params = {p["name"]: p for p in forms.command_params(schema, "generate")}
    config = schema.get("config") or {}
    keys: list[Key] = []
    unhonoured: list[tuple[str, str]] = []
    aliases: list[tuple[str, str]] = []
    for entry in config.get("keys") or []:
        path = str(entry.get("path") or f"{entry.get('block')}.{entry.get('key')}")
        param = params.get(entry.get("param") or "")
        if entry.get("alias_of"):
            aliases.append((path, str(entry["alias_of"])))
            continue
        if not entry.get("honoured") or param is None:
            unhonoured.append(
                (
                    path,
                    "the CLI accepts it in a file, but nothing reads it: "
                    "setting it changes nothing",
                )
            )
            continue
        negates = bool(entry.get("negates"))
        base = forms.field_for(schema, param, [])
        if negates:
            flag = str(entry.get("flag") or base.flag)
            field_ = forms.Field(
                name=path,
                flag=flag,
                title=str(entry.get("key")).replace("_", " ").capitalize(),
                widget="tristate",
                help=f"false is {flag}. {base.help}".strip(),
                choices=(("", "not set (on)"), ("true", "on"), ("false", f"off — {flag}")),
                config_key=path,
            )
        else:
            field_ = forms.Field(
                name=path,
                flag=base.flag,
                title=str(entry.get("key")).replace("_", " ").capitalize(),
                widget=base.widget,
                help=base.help,
                placeholder=base.placeholder,
                choices=base.choices,
                disabled=base.disabled,
                suggestions=base.suggestions,
                config_key=path,
            )
        keys.append(
            Key(
                block=str(entry.get("block")),
                key=str(entry.get("key")),
                path=path,
                param=param["name"],
                flag=field_.flag,
                negates=negates,
                field=field_,
                read_by=tuple(str(c) for c in entry.get("read_by") or ()),
            )
        )
    return Editor(
        keys,
        unhonoured,
        aliases=aliases,
        readers=tuple(str(c) for c in config.get("read_by") or ()),
    )


# -- the form ------------------------------------------------------------------------


@dataclass
class Posted:
    #: The YAML document: `{block: {key: value}}`, touched keys only.
    document: dict
    values: dict[str, str]
    problems: list[str] = field(default_factory=list)


def read_preset_form(schema: dict, data: Mapping[str, object], roots: Roots) -> Posted:
    """A posted editor as a YAML document, typed from each key's flag."""
    edit = editor(schema)
    params = {p["name"]: p for p in forms.command_params(schema, "generate")}
    values = {k: v for k, v in data.items() if isinstance(v, str)}
    document: dict[str, dict] = {}
    problems: list[str] = []
    for key in edit.keys:
        raw = data.get(key.path)
        text = raw.strip() if isinstance(raw, str) else ""
        if not text:
            continue
        try:
            value = _typed(key, params[key.param], text, roots)
        except ValueError as exc:
            problems.append(f"{key.path}: {exc}")
            continue
        document.setdefault(key.block, {})[key.key] = value
    return Posted(document, values, problems)


def _typed(key: Key, param: dict, text: str, roots: Roots) -> object:
    widget = key.field.widget
    if widget == "tristate" or param.get("type") == "boolean":
        if text.lower() in _TRUE:
            return True
        if text.lower() in _FALSE:
            return False
        raise ValueError(f"is on or off, not {text!r}")
    if widget == "integer":
        try:
            return int(text)
        except ValueError:
            raise ValueError(f"is a whole number ({key.flag}), not {text!r}") from None
    if widget == "number":
        try:
            return float(text)
        except ValueError:
            raise ValueError(f"is a number ({key.flag}), not {text!r}") from None
    if widget == "select":
        allowed = [v for v, _ in key.field.choices if v]
        refused = dict(key.field.disabled)
        if text in refused:
            raise ValueError(f"{text!r} is disabled: {refused[text]}")
        if text not in allowed:
            raise ValueError(f"must be one of {', '.join(allowed)}, not {text!r}")
        return text
    if widget == "path":
        # Written resolved: the CLI reads a relative path from its own
        # working directory, not the stories root this form means.
        return str(roots.resolve(key.param, text))
    return text


def values_of(document: dict) -> dict[str, str]:
    """A stored document as the editor's input values."""
    out: dict[str, str] = {}
    for block, keys in document.items():
        if not isinstance(keys, dict):
            continue
        for key, value in keys.items():
            if isinstance(value, bool):
                out[f"{block}.{key}"] = "true" if value else "false"
            elif value is not None:
                out[f"{block}.{key}"] = str(value)
    return out


def settings_of(document: dict) -> list[tuple[str, str]]:
    """`(path, value)` for a list page."""
    return sorted(values_of(document).items())


# -- on disk --------------------------------------------------------------------------


def check_name(name: str) -> str:
    cleaned = (name or "").strip().lower()
    if not forms.PRESET_NAME.match(cleaned):
        raise PresetError(
            f"a preset name is 1-40 lowercase letters, digits, '_' or '-', starting with a "
            f"letter or digit — not {name!r}"
        )
    if cleaned == "new":
        raise PresetError("'new' is not a preset name: it is the page that makes one")
    if name_problem(cleaned) is not None:
        # The only problem `PRESET_NAME` leaves possible: `nul.yaml` is the
        # null device on Windows, which takes a save and keeps nothing.
        raise PresetError(
            f"{name!r} is a name Windows keeps for a device, so no preset file can have it"
        )
    return cleaned


def read_preset(
    directory: Path, name: str, *, redactor: Redactor | None = None
) -> tuple[dict, str | None]:
    """`(document, problem)`. Raises PresetError(404) for a preset that is not there.

    A YAML error quotes the line it failed on, which may hold a key: the
    problem is redacted before it is cut to length, never after."""
    path = forms.preset_path(directory, name)
    if path is None or not path.is_file():
        raise PresetError(f"there is no preset named {name!r}", status=404)
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        text = redactor.redact(str(exc)) if redactor is not None else str(exc)
        return {}, f"{path.name} could not be read: {' '.join(text.split())[:200]}"
    if not isinstance(loaded, dict):
        return {}, f"{path.name} is not a mapping of blocks"
    return loaded, None


def version_of(path: Path) -> str:
    """A preset file's version, for an editor to carry: its content's hash.
    "" for a file that is not there."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


#: Held while a checked preset is put in place. The CLI's check takes about a
#: second, and the answer to "is this name free?" or "is this still the file
#: the editor opened?" must still be true when the file lands.
_PLACING = threading.Lock()


def save_preset(
    directory: Path,
    name: str,
    document: dict,
    *,
    check: Callable[[Path], dict],
    replace: bool,
    version: str | None = None,
) -> tuple[Path, dict]:
    """Check `document` with the CLI, then put it in place. Returns the path
    and the CLI's pre-flight payload. Nothing is kept if the check fails.

    A create never replaces a preset, even one made by another tab while this
    one was being checked; an edit given the `version` its editor opened
    (`version_of`) never replaces a file that has changed since. Both are
    asked before the check, so the usual refusal costs nothing, and again,
    under `_PLACING`, as the file is put in place.
    """
    name = check_name(name)
    final = forms.preset_path(directory, name)
    assert final is not None  # check_name admitted it
    _may_place(final, name, replace=replace, version=version)
    directory.mkdir(parents=True, exist_ok=True)
    # Not a `*.yaml` name, so it is never listed as a preset while it waits.
    pending = directory / f".pending-{secrets.token_hex(6)}.yaml.check"
    text = (
        f"# mnp-story --config preset {name!r}, written by mnp-web.\n"
        + yaml.safe_dump(
            document, sort_keys=False, allow_unicode=True, default_flow_style=False
        )
        if document
        else f"# mnp-story --config preset {name!r}: every setting at its default.\n"
    )
    pending.write_text(text, encoding="utf-8")
    try:
        payload = check(pending)
        with _PLACING:
            if replace:
                _may_place(final, name, replace=True, version=version)
                os.replace(pending, final)
            else:
                _claim(pending, final, name)
    finally:
        pending.unlink(missing_ok=True)
    return final, payload


#: `block.key: ...`: one problem of several, as the CLI joins them with "; ".
_KEY_PROBLEM = re.compile(r"^[a-z_]+\.[a-z_]+: ")


def refusal_lines(detail: str, checked: Path, name: str) -> list[str]:
    """The CLI's refusal of the pending file `checked` (`save_preset`), as the
    editor says it: about the preset `name`, never the temporary file's path
    in the workspace (`...presets/.pending-408a4bdce481.yaml.check: ...`),
    which is a name the operator never chose and a path a page need not show.
    Each of the file's problems on its own line, as the CLI joins them."""
    forms_of_path = {str(checked), checked.as_posix()}
    with contextlib.suppress(OSError):
        forms_of_path |= {str(checked.resolve()), checked.resolve().as_posix()}
    for shown in sorted(forms_of_path, key=len, reverse=True):
        if detail.startswith(shown + ": "):
            rest = detail[len(shown) + 2 :]
            pieces = rest.split("; ")
            if len(pieces) > 1 and all(_KEY_PROBLEM.match(p) for p in pieces):
                return pieces
            return [rest]
    for shown in sorted(forms_of_path, key=len, reverse=True):
        detail = detail.replace(shown, f"the preset “{name}”")
    return [detail]


def _may_place(final: Path, name: str, *, replace: bool, version: str | None) -> None:
    """Refuse what would lose somebody's preset: a create over an existing
    one, an edit of one that is gone or has changed since it was opened."""
    if not replace:
        if final.exists():
            raise PresetError(
                f"a preset named {name!r} already exists; edit it instead", status=409
            )
        return
    if not final.exists():
        raise PresetError(f"there is no preset named {name!r}", status=404)
    if version is not None and version_of(final) != version:
        raise PresetError(
            f"preset {name!r} was changed after this page was opened — in another tab or "
            "window — so saving would lose that change. Nothing was saved: open it "
            "again to see it, then make your changes there.",
            status=409,
        )


def _claim(pending: Path, final: Path, name: str) -> None:
    """Put a new preset in place only if the name is still free.

    A hard link either creates `final` or fails because it exists, in one
    step, whoever else is writing; `os.replace` would overwrite. Where the
    filesystem has no hard links, the check under `_PLACING` is what holds.
    """
    taken = PresetError(
        f"a preset named {name!r} was saved by someone else while this one was being "
        "checked; nothing was overwritten. Choose another name, or edit that one.",
        status=409,
    )
    try:
        os.link(pending, final)
    except FileExistsError:
        raise taken from None
    except OSError:
        if final.exists():
            raise taken from None
        os.replace(pending, final)


def delete_preset(directory: Path, name: str) -> None:
    path = forms.preset_path(directory, name)
    if path is None or not path.is_file():
        raise PresetError(f"there is no preset named {name!r}", status=404)
    path.unlink()


# -- pinned copies ------------------------------------------------------------------


def pins_dir(workspace: Path) -> Path:
    """Where the copies a run is started with are kept: `<workspace>/configs/`."""
    return workspace / "configs"


def pin(path: Path, workspace: Path) -> Path:
    """An unchanging copy of the preset at `path`, for a run to be given.

    A preset is a file anyone can edit or delete from the Presets page, and
    the CLI reads `--config` when the process starts — which, behind a
    queue, can be an hour after the review priced it. Given the preset's own
    path, the run that spends the confirmed ceiling would be whatever the
    file said by then, `argv.json` would not reproduce it, and a resume
    would load a different file or none. So a run is given this copy, named
    by its content (`<name>-<sha256[:12]>.yaml`): written once, never
    edited, never deleted by anything here, and outside the presets
    directory, so no preset route can reach it.
    """
    data = path.read_bytes()
    target = pins_dir(workspace) / f"{path.stem}-{hashlib.sha256(data).hexdigest()[:12]}.yaml"
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        pending = target.with_name(f".{target.name}.{secrets.token_hex(4)}.part")
        pending.write_bytes(data)
        os.replace(pending, target)
    return target


def pinned_preset(workspace: Path, given: object) -> tuple[str | None, bool]:
    """Which preset a run's `config` was, and whether it still reads the same.

    `(name, True)` when `given` is a pinned copy (`pin`) of a preset that
    still holds exactly what the copy holds — choosing it again pins the
    very same file — or a preset's own path; `(name, False)` when the preset
    has been edited or deleted since; `(None, False)` for anything else (a
    config file that was never a preset).
    """
    if not isinstance(given, str) or not given:
        return None, False
    path = Path(given)
    directory = forms.presets_dir(workspace)
    try:
        if path.parent.resolve() == directory.resolve():
            if not forms.PRESET_NAME.match(path.stem):
                return None, False
            return path.stem, path.is_file()
        if path.parent.resolve() != pins_dir(workspace).resolve():
            return None, False
    except OSError:
        return None, False
    name, _, digest = path.stem.rpartition("-")
    if not forms.PRESET_NAME.match(name) or len(digest) != 12:
        return None, False
    current = forms.preset_path(directory, name)
    try:
        same = (
            current is not None
            and current.is_file()
            and hashlib.sha256(current.read_bytes()).hexdigest()[:12] == digest
        )
    except OSError:
        same = False
    return name, same


__all__ = [
    "CHECK_PREMISE",
    "Editor",
    "Key",
    "PresetError",
    "check_name",
    "delete_preset",
    "editor",
    "pin",
    "pinned_preset",
    "pins_dir",
    "read_preset",
    "read_preset_form",
    "refusal_lines",
    "save_preset",
    "settings_of",
    "values_of",
    "version_of",
]
