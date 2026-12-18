"""JSON Schemas for structured output, derived from the Pydantic models.

Single source of truth on purpose. A hand-written schema sent to the model
would drift from the model that parses the reply, and the drift surfaces as a
confusing validation failure several passes downstream rather than at the
point of the mistake.

Five transforms are applied to Pydantic's output before it reaches a provider
(the last two are `DERIVED` fields dropped and `ASKED` fields required — see
`mnp_story.models`):

* **`$ref`/`$defs` are inlined.** Provider support for JSON Schema references
  is inconsistent, and a silently-ignored `$ref` degrades into an
  unconstrained object.
* **Annotation noise is dropped.** Pydantic emits a `title` for every field and
  copies model docstrings into `description`; both are developer-facing and
  cost prompt tokens.
* **Value constraints are stripped by default.** See `_CONSTRAINT_KEYS`.

**The walkers are `properties`-aware, and must stay that way.** Inside a
`properties` object the keys are arbitrary user field names, not schema
keywords. Filtering blindly by key name deletes a field called `title`,
`pattern`, or `minimum` while leaving it in `required` — which, with
`additionalProperties: false`, produces a schema no model can satisfy. That
exact bug cost five internal provider retries and a three-minute timeout
before it was found, so `test_schemas.py` asserts every `required` entry
resolves to a real property.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from pydantic import BaseModel

#: Schema *annotations* that add nothing for a generating model. Only ever
#: removed from schema nodes, never from inside a `properties` map.
_NOISE_KEYS = frozenset({"title", "$defs", "definitions"})

#: Validation keywords stripped from the schema handed to a model.
#:
#: A provider that enforces structured output re-prompts itself until the reply
#: validates and gives up after a handful of attempts. Each length bound, item
#: count, and regex is one more thing that can miss, and a miss costs the whole
#: generation rather than one field. So the model is asked for the right
#: *shape* and Pydantic enforces the rest, where a violation is visible, cheap,
#: and repairable with a targeted follow-up.
_CONSTRAINT_KEYS = frozenset(
    {
        "minLength",
        "maxLength",
        "pattern",
        "minItems",
        "maxItems",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
    }
)

#: Keys whose values are a map of field name to schema.
_PROPERTY_MAPS = frozenset({"properties", "patternProperties", "$defs", "definitions"})


def json_schema_for(model: type[BaseModel], *, relax: bool = True) -> dict[str, Any]:
    """Return a self-contained JSON Schema for a Pydantic model.

    `relax` (the default) strips value constraints while keeping structure,
    types, enums, and field descriptions. Pass `relax=False` for the strict
    schema — useful in tests and documentation, not for prompting.
    """
    raw = model.model_json_schema()
    defs = raw.get("$defs") or raw.get("definitions") or {}
    schema = _walk(_inline(raw, defs, seen=frozenset()), relax=relax)
    return schema


def _inline(node: Any, defs: dict[str, Any], *, seen: frozenset[str]) -> Any:
    """Replace every `$ref` with the definition it points at.

    A ref already being expanded on this branch collapses to a bare object
    rather than recursing. None of the story models are recursive today; this
    keeps that from becoming a hang if one ever is.
    """
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/"):
            name = ref.rsplit("/", 1)[-1]
            if name in seen:
                return {"type": "object"}
            target = defs.get(name)
            if target is None:
                return {"type": "object"}
            merged = _inline(copy.deepcopy(target), defs, seen=seen | {name})
            # Sibling keys alongside a $ref (e.g. a field-level description)
            # take precedence over the referenced definition's own.
            siblings = {k: v for k, v in node.items() if k != "$ref"}
            if siblings:
                merged = {**merged, **_inline(siblings, defs, seen=seen)}
            return merged
        return {k: _inline(v, defs, seen=seen) for k, v in node.items()}
    if isinstance(node, list):
        return [_inline(v, defs, seen=seen) for v in node]
    return node


def _walk(node: Any, *, relax: bool, is_schema: bool = True) -> Any:
    """Clean a schema tree, never mistaking a field name for a keyword.

    `is_schema` is False while walking the values of a `properties` map, where
    keys are user field names and must be preserved verbatim.
    """
    if isinstance(node, list):
        return [_walk(v, relax=relax, is_schema=is_schema) for v in node]
    if not isinstance(node, dict):
        return node

    if not is_schema:
        # A field-name -> schema map. Keep every key; clean every value.
        return {k: _walk(v, relax=relax, is_schema=True) for k, v in node.items()}

    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key in _NOISE_KEYS:
            continue
        if relax and key in _CONSTRAINT_KEYS:
            continue
        cleaned[key] = _walk(value, relax=relax, is_schema=key not in _PROPERTY_MAPS)

    if cleaned.get("type") == "object":
        # Model docstrings land here and are developer notes, not guidance.
        cleaned.pop("description", None)
        cleaned.setdefault("additionalProperties", False)
        _drop_derived(cleaned)
        _require_asked(cleaned)

    return cleaned


def _drop_derived(schema: dict[str, Any]) -> None:
    """Remove fields the pipeline fills in, so the model is never asked.

    "Derive identifiers, never ask for them" is a prompt rule everywhere else
    in this package, but `ThreadState` carried three derived fields —
    `thread_id`, `last_touched`, `resolved_in_chapter` — straight into the
    prompted schema. They went unnoticed while the ledger prompt showed no
    threads: with nothing to echo, the model left them blank. Seeding the
    outline's registry gave it threads to copy, it filled `last_touched` with
    a phrase, and the 20-character bound killed the call after two repair
    attempts.

    Removing a property must also remove it from `required`, or the schema
    becomes unsatisfiable — the exact failure `find_dangling_required` exists
    to catch, and the one that once cost a three-minute silent timeout.
    """
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return

    derived = {
        name
        for name, field in properties.items()
        if isinstance(field, dict) and field.pop("derived", None) is True
    }
    if not derived:
        return

    for name in derived:
        properties.pop(name, None)
    if isinstance(schema.get("required"), list):
        schema["required"] = [r for r in schema["required"] if r not in derived]


def _require_asked(schema: dict[str, Any]) -> None:
    """Mark fields the model must always supply as `required`.

    A Pydantic default is for parsing — it lets a hand-edited bundle omit the
    field — but it also leaves the field out of `required` and puts a
    `default` in the schema, which together tell a generating model the field
    may be skipped. So both are rewritten for the fields marked `asked`.
    """
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return

    asked = [
        name
        for name, field in properties.items()
        if isinstance(field, dict) and field.pop("asked", None) is True
    ]
    if not asked:
        return

    required = schema.setdefault("required", [])
    for name in asked:
        properties[name].pop("default", None)
        if name not in required:
            required.append(name)


def schema_token_estimate(schema: dict[str, Any]) -> int:
    """Rough token cost of shipping a schema, for budgeting prompt size."""
    return len(json.dumps(schema, separators=(",", ":"))) // 4


def find_dangling_required(schema: Any, path: str = "$") -> list[str]:
    """Every `required` entry with no matching property, recursively.

    An unsatisfiable schema is the worst failure mode available here: the
    provider does not reject it, it retries until it gives up, so the symptom
    is a slow timeout rather than an error naming the problem.
    """
    problems: list[str] = []
    if isinstance(schema, dict):
        required = schema.get("required")
        properties = schema.get("properties")
        if isinstance(required, list) and isinstance(properties, dict):
            problems += [
                f"{path}.required[{name!r}] has no property"
                for name in required
                if name not in properties
            ]
        for key, value in schema.items():
            if key == "properties" and isinstance(value, dict):
                for name, sub in value.items():
                    problems += find_dangling_required(sub, f"{path}.{name}")
            elif key != "required":
                problems += find_dangling_required(value, f"{path}.{key}")
    elif isinstance(schema, list):
        for i, item in enumerate(schema):
            problems += find_dangling_required(item, f"{path}[{i}]")
    return problems
