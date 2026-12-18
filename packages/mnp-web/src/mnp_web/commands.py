"""A request, checked against the CLI's own description, then argv. PRD 12.3, 12.6.

A request is `{command, options}`, with options keyed by the parameter names
`mnp-story schema --json` publishes. Every option is checked against that
schema — known names only, the declared type, the declared choices, required
parameters present — and turned into an argv *list*. There is no shell and no
string the operator typed is ever interpreted as a command line, so the only
thing a request can do is choose among the options the CLI already has.

Nothing here knows what an option means to the story side. The one exception
is where an option reaches the filesystem: `output` and `bundle` must resolve
under the stories root, and every other path under the stories root or the
web workspace. A path that escapes is rejected, never clamped (PRD 3.5): a
clamped path writes somewhere the operator did not ask for.
"""

from __future__ import annotations

import difflib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.models.parts import enclosing_story

#: Options mnp-web sets itself and a request may not: `--json` and
#: `--log-json` decide what the streams are, which is this module's business,
#: and `--yes` is only ever the result of the web's own admission of a run
#: (`launch.start_run`, step 7). There is no web equivalent of `--yes` (PRD 12.6).
WEB_MANAGED = frozenset({"as_json", "log_json", "yes"})

#: Paths that name a bundle. These, and only these, must be under the stories
#: root itself; the root is not a bundle.
BUNDLE_PARAMS = frozenset({"output", "bundle"})
#: Paths a run creates, which must therefore be names every platform can make.
CREATED_PARAMS = frozenset({"output"})

_INTEGER = re.compile(r"^[+-]?\d+$")
#: The longest path a request may name. Far past any real bundle path, short
#: of what Windows refuses to resolve at all.
MAX_PATH_CHARS = 1024
_TRUE, _FALSE = ("true", "1", "yes", "on"), ("false", "0", "no", "off")


class RequestError(Exception):
    """A request refused before anything ran. Becomes a JSON error response."""

    def __init__(
        self,
        error: str,
        detail: str,
        *,
        status: int = 422,
        problems: list[str] | None = None,
        **extra: object,
    ) -> None:
        super().__init__(f"{error}: {detail}")
        self.error = error
        self.detail = detail
        self.status = status
        self.problems = problems or []
        self.extra = extra

    def as_dict(self) -> dict:
        out: dict = {"error": self.error, "detail": self.detail}
        if self.problems:
            out["problems"] = self.problems
        out.update(self.extra)
        return out


#: Names Windows reserves for devices, with or without an extension: `nul`
#: or `con.txt` is accepted by `mkdir` and then holds nothing (PRD 12.6).
RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{port}{n}" for port in ("COM", "LPT") for n in (*"123456789", "¹", "²", "³")}
)
#: Characters no Windows file name may hold, besides the control characters.
_UNPORTABLE = frozenset('<>:"/\\|?*')


def name_problem(part: str) -> str | None:
    """Why `part` cannot be a file or folder name on every platform, or None.

    What Windows refuses or silently changes: a device name (`nul`, `con.txt`),
    a trailing dot or space (`draft..` becomes `draft`), `<>:"/\\|?*` and the
    control characters. A story folder written on Linux is read on Windows
    too, so the rule is the same everywhere. Not a story-side calculation: it
    is the web's own check that a path it passes on can exist.
    """
    if part in ("", ".", ".."):
        return None
    bad = sorted({ch for ch in part if ch in _UNPORTABLE or ord(ch) < 32})
    if bad:
        shown = ", ".join(repr(ch) for ch in bad)
        return f"{part!r} holds {shown}, which a folder name cannot"
    if part[-1] in ". ":
        return (
            f"{part!r} ends in {'a dot' if part[-1] == '.' else 'a space'}, which Windows drops"
        )
    if part.split(".")[0].rstrip(" ").upper() in RESERVED_NAMES:
        return f"{part!r} is a name Windows keeps for a device, so no folder can have it"
    return None


@dataclass(frozen=True)
class Roots:
    """Where a request's paths may point."""

    stories_root: Path
    workspace: Path

    def resolve(self, name: str, raw: str) -> Path:
        """Relative to the stories root; absolute must already be inside.

        A bundle is never the workspace or inside it, which is the server's
        own tree (`jobs.db`, run logs, presets) and which the Library never
        lists; and a folder a run will create (`output`) must be one every
        platform can create (`name_problem`), checked before the pre-flight
        so a name the CLI's own check might pass is not found out after the
        first paid pass writes into it.
        """
        given = Path(raw)
        path = given if given.is_absolute() else self.stories_root / given
        resolved = path.resolve()
        allowed = (
            (self.stories_root,)
            if name in BUNDLE_PARAMS
            else (self.stories_root, self.workspace)
        )
        if name in BUNDLE_PARAMS and resolved == self.stories_root:
            raise ValueError(
                f"{name} {raw!r} is the stories root itself; name a directory inside it"
            )
        root = next((r for r in allowed if resolved.is_relative_to(r)), None)
        if root is None:
            where = " or ".join(str(r) for r in allowed)
            raise ValueError(f"{name} {raw!r} resolves to {resolved}, outside {where}")
        if name in BUNDLE_PARAMS:
            workspace = self.workspace.resolve()
            if resolved == workspace or resolved.is_relative_to(workspace):
                raise ValueError(
                    f"{name} {raw!r} is inside the mnp-web workspace, which holds the "
                    "server's own files, not stories; name another directory"
                )
        if name in CREATED_PARAMS:
            parts = list(resolved.relative_to(root).parts)
            if not given.is_absolute():
                # As typed too: a platform whose resolve() tidies a name
                # (`draft..` into `draft`) would otherwise hide the problem.
                parts += re.split(r"[\\/]", raw)
            for part in parts:
                problem = name_problem(part)
                if problem:
                    raise ValueError(f"{name} {raw!r}: {problem}")
            # Not inside another story: a run into `lamp/part_03` or
            # `solo/sub` left the Library a phantom part or the wrong
            # blueprint, and the story it wrote was never listed, since a
            # story's inside is not walked. mnp-story's pre-flight refuses
            # the same, by the same rule (`mnp_core.models.parts`).
            outer = enclosing_story(resolved, stop=root)
            if outer is not None:
                where = outer.folder.relative_to(root.resolve()).as_posix()
                raise ValueError(
                    f"{name} {raw!r} is inside {where}/, which is {outer.what} (it holds "
                    f"{outer.marker}): a story is not written inside another story or one "
                    "of its parts — choose a folder beside it"
                )
        return resolved


@dataclass(frozen=True)
class Built:
    """A validated invocation: what to run, and what it touches."""

    command: str
    #: The schema's word for it: `free`, `paid`, `paid, free under --dry-run`.
    cost: str
    #: Whether *this* invocation spends money.
    paid: bool
    #: Everything after the program: `[command, *arguments, *options]`.
    args: list[str]
    #: The request's options, typed and with paths resolved. Kept so a resume
    #: rebuilds from what was asked, not by editing a command line.
    options: dict = field(default_factory=dict)
    #: The bundle directory it writes or reads, if any.
    bundle: Path | None = None


def command_spec(schema: dict, command: str) -> dict:
    for spec in schema.get("commands", []):
        if spec.get("name") == command:
            return spec
    known = [c.get("name") for c in schema.get("commands", [])]
    raise RequestError(
        "UnknownCommand",
        f"mnp-story has no command {command!r}; it has {', '.join(map(str, known))}",
    )


def has_param(spec: dict, name: str) -> bool:
    return any(p.get("name") == name for p in spec.get("params", []))


def is_paid(spec: dict, options: dict) -> bool:
    """From the schema's `cost`. Unknown wording counts as paid: when in doubt,
    ask for the ceiling and the confirmation."""
    cost = str(spec.get("cost") or "paid")
    if cost == "free":
        return False
    return not ("free under --dry-run" in cost and options.get("dry_run") is True)


def build(
    schema: dict,
    command: str,
    options: dict,
    *,
    roots: Roots,
    reserved: frozenset[str] = WEB_MANAGED,
    managed: dict | None = None,
) -> Built:
    """Check `options` against `command`'s schema and build its argv.

    `reserved` are names a request may not set; `managed` are the values
    mnp-web sets itself, each added only if the command has the parameter —
    `--log-json` goes to every command that takes it and no other.
    """
    spec = command_spec(schema, command)
    params = {p["name"]: p for p in spec.get("params", [])}
    problems: list[str] = []
    values: dict[str, object] = {}
    #: Given, valid or not: a bad value is one problem, not also a missing one.
    given: set[str] = set()

    for name, raw in options.items():
        if name in reserved:
            problems.append(f"{name!r} is set by mnp-web, not by a request")
            continue
        param = params.get(name)
        if param is None:
            close = difflib.get_close_matches(name, list(params), n=1)
            hint = f" (did you mean {close[0]!r}?)" if close else ""
            problems.append(f"{command} has no option {name!r}{hint}")
            continue
        if raw is None or raw == "":
            continue
        given.add(name)
        try:
            values[name] = _typed(schema, param, raw, roots)
        except ValueError as exc:
            problems.append(str(exc))

    for name, param in params.items():
        if param.get("required") and name not in given and name not in (managed or {}):
            problems.append(f"{command} needs {_label(param)}")

    if problems:
        raise RequestError(
            "InvalidRequest",
            f"{command}: " + "; ".join(problems),
            problems=problems,
        )

    for name, value in (managed or {}).items():
        if name in params:
            values[name] = value

    args = [command]
    ordered = [params[n] for n in params if n in values]
    for param in ordered:
        if param.get("kind") == "argument":
            args += [_text(v) for v in _many(param, values[param["name"]])]
    for param in ordered:
        if param.get("kind") != "argument":
            args += _option_args(param, values[param["name"]])

    bundle = values.get("output") or values.get("bundle")
    return Built(
        command=command,
        cost=str(spec.get("cost") or "paid"),
        paid=is_paid(spec, values),
        args=args,
        options={k: _plain(v) for k, v in values.items()},
        bundle=bundle if isinstance(bundle, Path) else None,
    )


def build_free(
    schema: dict,
    command: str,
    options: dict,
    *,
    roots: Roots,
    reserved: frozenset[str] = WEB_MANAGED,
    managed: dict | None = None,
) -> Built:
    """`build`, for an invocation that must spend nothing: refused unless the
    schema says this one is free.

    Every call the web makes without a confirmation — a price, a pre-flight,
    a preset check, a view — is built here. A managed `dry_run` is added only
    when the command has the parameter, so against an mnp-story whose
    command has no `--dry-run` the same request is the paid run itself;
    checking the result, not the intention, is what keeps that from being
    started by a page load.
    """
    built = build(schema, command, options, roots=roots, reserved=reserved, managed=managed)
    if built.paid:
        if (managed or {}).get("dry_run"):
            detail = (
                f"this mnp-story's {command} has no free --dry-run, so it cannot be "
                "priced or checked without running it; upgrade mnp-story"
            )
        else:
            detail = f"{command} as asked would spend money; start it as a run"
        raise RequestError("NotFree", detail)
    return built


# -- types -------------------------------------------------------------------


def _label(param: dict) -> str:
    flags = param.get("flags") or []
    long = next((f for f in flags if f.startswith("--")), None)
    return long or param.get("name", "?")


def _many(param: dict, value: object) -> list:
    return list(value) if param.get("multiple") else [value]


def _typed(schema: dict, param: dict, raw: object, roots: Roots) -> object:
    if param.get("multiple"):
        if not isinstance(raw, list):
            raise ValueError(f"{_label(param)} takes a list")
        return [_one(schema, param, item, roots) for item in raw]
    return _one(schema, param, raw, roots)


def _one(schema: dict, param: dict, raw: object, roots: Roots) -> object:
    kind = param.get("type", "string")
    label = _label(param)
    if isinstance(raw, str) and "\x00" in raw:
        raise ValueError(f"{label} contains a NUL character")

    if kind == "boolean":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and raw.strip().lower() in _TRUE + _FALSE:
            return raw.strip().lower() in _TRUE
        raise ValueError(f"{label} is a boolean, not {raw!r}")

    if kind == "integer":
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and _INTEGER.match(raw.strip()):
            return int(raw.strip())
        raise ValueError(f"{label} is an integer, not {raw!r}")

    if kind == "number":
        value: float | None = None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            value = float(raw)
        elif isinstance(raw, str):
            try:
                value = float(raw.strip())
            except ValueError:
                value = None
        if value is None or not math.isfinite(value):
            raise ValueError(f"{label} is a number, not {raw!r}")
        return value

    if not isinstance(raw, str):
        raise ValueError(f"{label} is a {kind}, not {raw!r}")

    if kind == "choice":
        disabled = param.get("disabled_choices") or {}
        if param.get("name") == "provider":
            for provider in schema.get("providers", []):
                if provider.get("name") == raw and not provider.get("enabled", True):
                    disabled = {**disabled, raw: provider.get("reason") or "disabled"}
        if raw in disabled:
            raise ValueError(f"{label} {raw!r} is disabled: {disabled[raw]}")
        choices = param.get("choices") or []
        if raw not in choices:
            raise ValueError(f"{label} must be one of {', '.join(choices)}, not {raw!r}")
        return raw

    if kind == "path":
        # Refused before it is resolved: Windows cannot resolve or list a path
        # this long at all (`ValueError: scandir: path too long`), and a check
        # that met one after resolving it answered 500.
        if len(raw) > MAX_PATH_CHARS:
            raise ValueError(
                f"{label} is {len(raw):,} characters, longer than any path this server "
                f"accepts ({MAX_PATH_CHARS:,})"
            )
        try:
            return roots.resolve(param.get("name", ""), raw)
        except OSError as exc:
            raise ValueError(
                f"{label} {raw!r} cannot be resolved here: {exc.strerror}"
            ) from exc

    return raw


def _text(value: object) -> str:
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _plain(value: object) -> object:
    """JSON-safe: a resolved path is recorded as the string that was passed."""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _option_args(param: dict, value: object) -> list[str]:
    """`--flag=value`, never `--flag value`: a value that starts with a dash
    (a premise can) is then never mistaken for an option."""
    flags = param.get("flags") or []
    flag = next((f for f in flags if f.startswith("--")), flags[0] if flags else None)
    if flag is None:
        return []
    if param.get("type") == "boolean":
        return [flag] if value else []
    return [f"{flag}={_text(v)}" for v in _many(param, value)]


__all__ = [
    "BUNDLE_PARAMS",
    "CREATED_PARAMS",
    "RESERVED_NAMES",
    "WEB_MANAGED",
    "Built",
    "RequestError",
    "Roots",
    "build",
    "build_free",
    "command_spec",
    "has_param",
    "is_paid",
    "name_problem",
]
