"""`bundle.json` — the manifest wrapping the contract. PRD section 4.5.

Also owns bundle loading, which is where mnp-produce refuses input it cannot
trust: a version it does not understand, a schema that does not validate, or
an edit that was never re-validated.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mnp_core.infra.errors import BundleError
from mnp_core.infra.files import write_text
from mnp_core.infra.hashing import (
    audio_hash,
    content_hash,
    image_hash,
    scene_hash,
    style_hash,
    variant_hash,
)
from mnp_core.models.script import SCENE_ID_RE, Script

BUNDLE_VERSION = 1

#: Files whose mtime must not postdate `validated_at`. Editing any of them
#: without re-running `mnp-story validate` leaves stale hashes in the manifest.
#: The mtime is only the fast path: a file whose content still matches its
#: stamp is not stale however its mtime moved (`validation_problem`).
CONTRACT_FILES = ("script.json", "bundle.json")

#: Absorbs filesystem timestamp granularity. A real edit-and-forget is minutes
#: or hours stale, never milliseconds.
_MTIME_SLACK = timedelta(seconds=1)


class BundleHashes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script: str
    style: str
    #: Per scene, over everything that decides its clip: narration and image
    #: inputs together. Kept as it always was, so a reader of an older
    #: bundle and of a newer one compares the same thing.
    scenes: dict[str, str] = Field(default_factory=dict)
    characters: dict[str, dict[str, str]] = Field(default_factory=dict)
    #: Per scene, what decides its MP3 alone (`audio_hash`) and its image
    #: alone (`image_hash`). PRD 10.4 maps a narration edit to the audio and
    #: an image-prompt edit to the image; one combined hash could not say
    #: which. Empty in a bundle written before the split, which still loads.
    audio: dict[str, str] = Field(default_factory=dict)
    images: dict[str, str] = Field(default_factory=dict)


class BundlePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_duration_s: int
    words_per_minute: int
    total_words: int
    chapter_count: int
    total_scenes: int
    estimated_narration_s: float
    assembly_overhead_s: float
    estimated_final_s: float


class BundleGates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quality: Literal["pass", "pass_with_warnings", "fail"] = "pass"
    #: The blueprint originality audit's overlap type, or `not_checked` when
    #: the audit did not run (`--no-originality-audit`). A skipped audit used
    #: to be recorded as `tropes_only` — a verdict meaning it ran and found
    #: only genre furniture — which is the claim of a check that never
    #: happened (PRD 6.2.1).
    originality: Literal[
        "none", "tropes_only", "structural", "specific_expression", "not_checked"
    ] = "tropes_only"


class BundlePart(BaseModel):
    """Where this bundle sits in a story told across several videos.

    A single-part story carries `1 of 1`, which is what every bundle written
    before parts existed means, so nothing downstream has to special-case it.
    """

    model_config = ConfigDict(extra="forbid")

    number: int = Field(default=1, ge=1)
    of: int = Field(default=1, ge=1)
    #: The story this part belongs to. Shared by every part, so production can
    #: group them without parsing directory names.
    story_id: str = ""
    title: str = ""
    #: Every scene id the earlier parts held when this part was last stamped,
    #: as runs (`0001-0241`, `0097a`; `compress_scene_ids`). A thread closed
    #: in part one is cited by a scene in part one's script, and a part
    #: copied away from its siblings — to produce it on another machine (PRD
    #: 4.6) — had nothing to check that citation against, so `validate`
    #: called every earlier closure dangling and stamped a clean part `fail`.
    #: Empty for part one, a single-part story, and a part written before
    #: this was recorded.
    prior_scene_ids: list[str] = Field(default_factory=list)

    @property
    def is_only(self) -> bool:
        return self.of == 1

    @property
    def is_last(self) -> bool:
        return self.number >= self.of


class GateSettings(BaseModel):
    """The gate settings a bundle's verdict was reached under.

    Recorded so `validate` of an unedited bundle reproduces its verdict: it
    used to rebuild every threshold from defaults, so a story that failed
    `cast_discipline` under `--max-principal 1` was re-stamped `pass`. Plain
    values, not the story side's own config type — this module imports
    neither half.
    """

    model_config = ConfigDict(extra="forbid")

    #: `regenerate`, `warn` or `fail` (`--gate-failure`); only `fail`
    #: changes a verdict.
    policy: str = "regenerate"
    max_principal: int = 5
    max_recurring: int = 15
    max_minor: int = 40
    duration_tolerance: float = 0.07
    #: The banned-phrases list as the run was given it, with `/` separators:
    #: a relative path as typed, or only the file name of an absolute one;
    #: None for the packaged list. Never an absolute path: a bundle carries
    #: none (NFR12), and the generating machine's folders mean nothing on
    #: another. A bundle written before this recorded the resolved path, and
    #: still loads.
    banned_phrases_file: str | None = None
    #: The content hash of that list (`sha256:<hex>` over its phrases, one a
    #: line), so `validate` re-uses a list only when it is the same list.
    #: None for the packaged list and for a bundle recorded before it.
    banned_phrases_sha256: str | None = None
    #: How many phrases that list held.
    banned_phrases: int = 0
    #: How many protected names the name gate checked. 0 means the gate did
    #: not run — no list was found, or it was disabled.
    protected_names: int = 0


class Spend(BaseModel):
    """What a story's paid calls cost, as the run that wrote it recorded. NFR13.

    Provenance, like `generated_by`: nothing in production reads it. It is
    recorded because the one place it otherwise lived was the story side's
    resume checkpoint (`.work/story_state.json`), which is internal and
    versioned for resuming — a consumer that wanted the figure (the web
    module's library, PRD 12.5) would have had to parse it, and the rule is
    to extend the contract rather than reach into internals.

    Cumulative across invocations: a resumed run folds the checkpoint's
    spend into its own before it writes, so this is the whole story's cost
    so far, not the last command's. Exactly `CostTracker.summary()`.
    """

    model_config = ConfigDict(extra="forbid")

    total_usd: float = Field(ge=0)
    calls: int = Field(ge=0)
    #: Calls that raised, whatever they cost. Included in `calls`.
    failed_calls: int = 0
    #: Failed calls whose cost nobody reported (a timeout). Non-zero means
    #: `total_usd` is a floor, not the bill.
    unknown_cost_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    by_stage: dict[str, float] = Field(default_factory=dict)
    by_model: dict[str, float] = Field(default_factory=dict)


class BundleManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bundle_version: int = BUNDLE_VERSION
    bundle_id: str
    part: BundlePart = Field(default_factory=BundlePart)
    generated_by: str
    generated_at: datetime
    generator_models: dict[str, str] = Field(default_factory=dict)
    validated_at: datetime | None = None
    validator: str | None = None
    gates: BundleGates = Field(default_factory=BundleGates)
    plan: BundlePlan
    hashes: BundleHashes
    #: The story's spend when this bundle was written. None for a bundle
    #: written before spend was recorded, and for each part of a multi-part
    #: story: the spend there is story-wide — no call is attributed to one
    #: part — so it is recorded once, in `story.json`, rather than repeated in
    #: every part where adding the parts up would count it twice.
    spend: Spend | None = None
    #: The gate settings `gates.quality` was stamped under. None in a bundle
    #: written before they were recorded; `validate` then uses its defaults.
    gate_settings: GateSettings | None = None
    #: sha256 of this manifest with this field blank, taken when it was
    #: stamped (`seal_manifest`). What lets a copied bundle — every mtime
    #: reset by `cp -r` or `scp` — be told from an edited one by content
    #: rather than by clock (`validation_problem`). None before it existed.
    manifest_hash: str | None = None


def manifest_digest(manifest: BundleManifest) -> str:
    """The content hash `manifest_hash` records: every field but itself."""
    return content_hash(manifest.model_dump(mode="json", exclude={"manifest_hash"}))


def seal_manifest(manifest: BundleManifest) -> BundleManifest:
    """A copy of `manifest` carrying its own digest. Call last, just before
    writing: any change after it reads as an edit."""
    return manifest.model_copy(update={"manifest_hash": manifest_digest(manifest)})


def compress_scene_ids(ids) -> list[str]:
    """Scene ids as runs: `["0001", "0002", "0003", "0003a"]` -> `["0001-0003",
    "0003a"]`. Order is kept; a suffixed id is always its own entry."""
    out: list[str] = []
    start = prev = None

    def close() -> None:
        if start is not None:
            out.append(f"{start:04d}" if start == prev else f"{start:04d}-{prev:04d}")

    for scene_id in ids:
        plain = len(scene_id) == 4 and scene_id.isdigit()
        number = int(scene_id) if plain else None
        if plain and prev is not None and number == prev + 1:
            prev = number
            continue
        close()
        start = prev = None
        if plain:
            start = prev = number
        else:
            out.append(scene_id)
    close()
    return out


def expand_scene_ids(runs) -> list[str]:
    """The inverse of `compress_scene_ids`. An entry that is neither an id
    nor a run of ids is skipped: it is provenance, and a hand-mangled one
    must not make a bundle unreadable."""
    out: list[str] = []
    for entry in runs or ():
        entry = str(entry).strip()
        if "-" in entry:
            lo, _, hi = entry.partition("-")
            if lo.isdigit() and hi.isdigit() and int(lo) <= int(hi):
                out.extend(f"{n:04d}" for n in range(int(lo), int(hi) + 1))
            continue
        if SCENE_ID_RE.match(entry):
            out.append(entry)
    return out


#: The index a multi-part story writes beside its `part_NN/` bundles.
STORY_INDEX = "story.json"


class StoryIndexPart(BaseModel):
    """One part as `story.json` lists it. Deliberately loose: the writer runs
    after the whole story is paid for, and a strict type here would turn an
    odd value into a lost run (CLAUDE.md, story-side bounds)."""

    model_config = ConfigDict(extra="forbid")

    number: int = Field(ge=1)
    #: The part's directory, relative to the story, or None until written.
    bundle: str | None = None
    #: `written`, `partial` (a ceiling stopped it partway) or `planned`.
    status: str = "written"
    title: str = ""
    arcs: list[str] = Field(default_factory=list)
    chapters: list[str] = Field(default_factory=list)
    words: int = 0
    #: The verdict when this index was written. `validate` re-stamps each
    #: part's `bundle.json` and not this file, so the current verdict is the
    #: part's `bundle.json.gates.quality`; this one can be stale.
    gates: str | None = None


class StoryIndex(BaseModel):
    """`story.json`: a story told across several videos (PRD 3.4).

    Written by the story side only when a story has more than one part; a
    single-part story is one bundle and needs no index. Production never
    reads it — each part is a complete bundle — so this is for people and for
    the web module's library.
    """

    model_config = ConfigDict(extra="forbid")

    story_id: str
    title: str
    premise: str = ""
    parts: list[StoryIndexPart] = Field(default_factory=list)
    total_words: int = 0
    generated_by: str
    generated_at: datetime
    #: The whole story's spend so far, every part and every invocation. None
    #: in an index written before spend was recorded.
    spend: Spend | None = None


def compute_hashes(script: Script) -> BundleHashes:
    """Derive every per-artifact hash from a script.

    Granularity is the point: a scene hash covers only what determines that
    scene's MP3 and JPEG, and the audio and image hashes split it, so
    editing one narration line re-records one MP3 and re-buys no image.
    """
    characters: dict[str, dict[str, str]] = {}
    for character in script.characters:
        per_variant = {"v1": variant_hash(character)}
        for variant in character.variants:
            appearance = variant.appearance
            if variant.variant_id == "v1" and appearance != character.appearance:
                # A declared v1 is the base look written twice (PRD 8.3):
                # the character's `appearance` and v1's. An edit to either
                # must stale v1's reference art, or fixing the character's
                # look by hand changed a hash nothing reads. Equal, v1 hashes
                # as a base with no variants always has.
                appearance = f"{appearance}\n{character.appearance}"
            merged = {
                "appearance": appearance,
                "identity_cue": variant.identity_cue or character.identity_cue,
            }
            per_variant[variant.variant_id] = variant_hash(merged)
        characters[character.character_id] = per_variant

    return BundleHashes(
        script=_script_hash(script),
        style=style_hash(script.style),
        scenes={s.scene_id: scene_hash(s) for s in script.scenes},
        characters=characters,
        audio={s.scene_id: audio_hash(s) for s in script.scenes},
        images={s.scene_id: image_hash(s) for s in script.scenes},
    )


def _script_hash(script: Script) -> str:
    return content_hash(script.model_dump(mode="json", exclude_none=True))


def read_manifest(
    path: Path, *, reader_version: int = BUNDLE_VERSION, program: str = "mnp-produce"
) -> BundleManifest:
    """`bundle.json`, vetted: present, well-formed, and a version this reader
    understands. Raises `BundleError` otherwise, never a parser's exception.

    Its own function so a tool that must load a script `load_bundle` would
    refuse — `validate`, repairing the plan counts an edit put out of step —
    still applies every check on the manifest rather than skipping them.
    """
    path = Path(path)
    manifest_path = path / "bundle.json"
    if not manifest_path.is_file():
        raise BundleError(f"{path}: missing {manifest_path.name}")
    try:
        manifest = BundleManifest.model_validate_json(manifest_path.read_text("utf-8"))
    except Exception as exc:
        raise BundleError(
            f"{manifest_path}: malformed manifest — {describe_error(exc)}"
        ) from exc
    if manifest.bundle_version > reader_version:
        raise BundleError(
            f"{path}: bundle_version {manifest.bundle_version} is newer than this "
            f"reader supports ({reader_version}). Upgrade {program}."
        )
    return manifest


def describe_error(exc: Exception) -> str:
    """A parse failure in words, never echoing the input.

    `str(ValidationError)` quotes each bad value, cut in the middle when it
    is long (`input_value='A lamplighter story. Not...d-3-horses-XYZ-7781
    end'`), and a secret pasted into a premise then survives as a fragment
    no redactor recognises — in the CLI's log as well as on the web's
    Library. Where and what is wrong is enough to fix it.
    """
    if isinstance(exc, ValidationError):
        errors = exc.errors(include_input=False, include_url=False)
        shown = [
            f"{'.'.join(str(p) for p in e.get('loc', ())) or 'document'}: {e.get('msg')}"
            for e in errors[:5]
        ]
        more = len(errors) - len(shown)
        return (
            f"{len(errors)} validation error(s) for {exc.title}: "
            + "; ".join(shown)
            + (f"; and {more} more" if more > 0 else "")
        )
    return str(exc)


def check_bundle_id(path: Path, manifest: BundleManifest, script: Script) -> None:
    """The manifest and the script must describe the same bundle."""
    if script.bundle_id != manifest.bundle_id:
        raise BundleError(
            f"{path}: bundle_id mismatch — manifest says {manifest.bundle_id!r}, "
            f"script says {script.bundle_id!r}"
        )


def load_bundle(
    path: Path,
    *,
    reader_version: int = BUNDLE_VERSION,
    require_validated: bool = True,
) -> tuple[BundleManifest, Script]:
    """Load and vet a bundle. Raises BundleError on anything untrustworthy.

    `require_validated` is True for production and False for story-side tooling
    that is about to run validation itself.
    """
    path = Path(path)
    script_path = path / "script.json"

    for required in (path / "bundle.json", script_path):
        if not required.is_file():
            raise BundleError(f"{path}: missing {required.name}")

    manifest = read_manifest(path, reader_version=reader_version)

    try:
        script = Script.model_validate_json(script_path.read_text("utf-8"))
    except Exception as exc:
        raise BundleError(
            f"{script_path}: failed contract validation — {describe_error(exc)}"
        ) from exc

    check_bundle_id(path, manifest, script)

    if require_validated:
        _assert_validated(path, manifest)

    return manifest, script


def _assert_validated(path: Path, manifest: BundleManifest) -> None:
    """Refuse a bundle edited after its last validation.

    Stale hashes are worse than no hashes: resume would compare against numbers
    that describe a previous version of the text and conclude nothing changed.
    """
    problem = validation_problem(path, manifest)
    if problem is not None:
        raise BundleError(problem)


def validation_problem(path: Path, manifest: BundleManifest) -> str | None:
    """Why this bundle's stamp cannot be trusted, or None when it can.

    The check `load_bundle` refuses on, as a value, so a reader that only
    reports — the web module's library — applies the same rule as production
    rather than a copy of it.

    **Staleness is decided by content; the clock is only the fast path.** A
    contract file no newer than the stamp is trusted without reading it. One
    that is newer is read: `script.json` is stale only if its canonical hash
    is no longer the manifest's `hashes.script`, and `bundle.json` only if it
    no longer matches its own `manifest_hash`. Deciding by mtime alone
    refused every unedited bundle copied the way PRD 4.6 moves them — `cp -r`,
    `scp` without `-p`, a git checkout — and the machine that refused it is
    the one without `mnp-story` to re-validate. A manifest sealed before
    `manifest_hash` existed still falls back to its mtime. A contract file
    that is missing is a problem too: there is nothing for the stamp to
    vouch for.
    """
    path = Path(path)
    if manifest.validated_at is None:
        return f"{path}: never validated. Run `mnp-story validate {path}` first."

    validated_at = manifest.validated_at
    if validated_at.tzinfo is None:
        validated_at = validated_at.replace(tzinfo=UTC)

    for name in CONTRACT_FILES:
        candidate = path / name
        if not candidate.is_file():
            # A stamp vouches for its contract files; with one gone it vouches
            # for nothing. Skipped, a bundle with no `script.json` read as a
            # trustworthy pass (`show --what gates`: `stale: null`).
            return (
                f"{path}: {name} is missing, so the stamp vouches for nothing on disk. "
                f"Restore {name} from a copy of the bundle."
            )
        mtime = datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC)
        if mtime <= validated_at.astimezone(UTC) + _MTIME_SLACK:
            continue
        if _content_matches(candidate, manifest):
            continue
        return (
            f"{path}: {name} was modified at {mtime.isoformat()} but the bundle "
            f"was last validated at {validated_at.isoformat()}, and its content "
            "is no longer what was validated. "
            f"Run `mnp-story validate {path}` to re-check and re-hash."
        )
    return None


def _content_matches(candidate: Path, manifest: BundleManifest) -> bool:
    """Whether a contract file newer than the stamp still holds what was stamped."""
    try:
        if candidate.name == "script.json":
            script = Script.model_validate_json(candidate.read_text("utf-8"))
            return _script_hash(script) == manifest.hashes.script
        if candidate.name == "bundle.json":
            return bool(manifest.manifest_hash) and (
                manifest_digest(manifest) == manifest.manifest_hash
            )
    except Exception:
        return False
    return False


def write_bundle(path: Path, manifest: BundleManifest, script: Script) -> None:
    """Write manifest and contract atomically-ish, script first.

    Script is written before the manifest so that a crash between the two
    leaves a bundle whose manifest is older than its script — which the
    validation check above catches loudly, rather than a manifest promising
    hashes for a script that was never written. The manifest is sealed on
    the way out (`seal_manifest`).
    """
    path.mkdir(parents=True, exist_ok=True)
    _write_json(path / "script.json", script.model_dump(mode="json", exclude_none=True))
    _write_json(path / "bundle.json", seal_manifest(manifest).model_dump(mode="json"))


def _write_json(target: Path, payload: object) -> None:
    # Through a temporary file created under a random name, never one a
    # bundle could already hold as a link (`mnp_core.infra.files`).
    write_text(target, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
