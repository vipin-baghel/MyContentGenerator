"""Stage 3: reference sheets and scene images. PRD 8.

**3a, sheets** (PRD 8.4): for every character of a conditioned tier, one
square image per configured view (`characters.views`: principal bust + body,
recurring bust, minor none) for every look the bundle carries. Every look of
a character shares the character's seed — the face stays across an outfit
change; only the look's text differs. A rejected sheet redraws the whole view
set of that look with a new derived seed, keeping the views mutually
consistent. A sheet that cannot be produced stops Stage 3 (PRD 10.3), unless
`--allow-missing-refs`, which falls back to the prompt alone for that
character and says so.

**3b, scene images** (PRD 8.5): one image per image group (`plan.image_groups`),
seeded by its first scene (PRD 8.7):

    image_prompt, "Name: <look's appearance>; …", style.visual_identity, style_suffix

conditioned (`reference_mode: ip_adapter`) on the bust sheet of each character
in the scene, in the look the scene names (`character_variants`, else
`Character.variant_for` its chapter), ordered by prominence and cut to
`max_refs_per_scene` — never on an absent character, whose features would
bleed into whoever is on screen, and never for a scene with no cast.
`seed_lock` conditions on nothing and seeds the scene from its first
character's seed; `prompt_only` uses the text alone.

Every image is checked (PRD 8.7): it decodes, its short edge is at least 512,
it is not one flat colour (a safety filter's blank); a scene image off 16:9 by
more than 1% is centre-cropped, never stretched; JPEG at quality 92. A
rejected image is drawn again with `retry_seed(n)`.

Consistency QA (3c) needs the `[qa]` extra; without it the stage says so and
goes on (PRD 3.5).
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    BAD_RESPONSE_ATTEMPTS,
    AssetValidationError,
    ProviderBadResponse,
    ProviderError,
)
from mnp_core.infra.files import write_text
from mnp_core.infra.retry import RetryConfig, call_with_retry
from mnp_core.models.bundle import BundleManifest
from mnp_core.models.results import ImageSpec, ReferenceImage, Usage
from mnp_core.models.script import Chapter, Character, Scene, Script
from PIL import Image, ImageOps, ImageStat

from mnp_produce.config import ProduceConfig, config_hashes
from mnp_produce.plan import image_groups
from mnp_produce.project import Layout
from mnp_produce.providers.image.base import ImageProvider
from mnp_produce.providers.image.manual import ImagePending, inbox_of
from mnp_produce.seeds import character_seed, retry_seed, scene_seed
from mnp_produce.state import ChapterState, save_chapter

MIN_EDGE = 512
FLAT_STDDEV = 3.0
ASPECT_SLACK = 0.01
JPEG_QUALITY = 92
VIEW_TEXT = {
    "bust": "upper body portrait, head and shoulders, facing camera, neutral expression",
    "body": "full body, standing, facing camera, neutral pose",
}
#: Not "character reference sheet": SD1.5 reads it as a multi-view turnaround
#: and draws the character two or three times.
SHEET_FRAME = "solo, single character, plain light grey background, simple background"
SHEET_NEGATIVE = (
    "dynamic pose, action scene, motion blur, background detail, scenery, landscape, "
    "outdoors, building, trees, water, ropes, multiple characters, crowd, cropped head, "
    "multiple views, turnaround, monochrome, greyscale"
)
#: Emphasis for a provider that reads prompt weights (`prompt_weights`):
#: what the scene shows above everything, the story's setting text below the
#: rest — its nouns otherwise draw the same scenery into every frame.
ACTION_WEIGHT = 1.2
SETTING_WEIGHT = 0.6
FRAME_WEIGHT = 1.1
TIER_ORDER = {"principal": 0, "recurring": 1, "minor": 2}

Progress = Callable[[str, dict], None]


def _quiet(event: str, fields: dict) -> None:
    del event, fields


def _key(*parts: object) -> str:
    text = json.dumps(parts, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_image(path: Path, *, aspect: float | None) -> None:
    """Refuse what PRD 8.7 refuses; crop a scene image to its aspect."""
    try:
        with Image.open(path) as opened:
            image = opened.convert("RGB")
    except OSError as exc:
        raise AssetValidationError(f"{path.name} does not decode: {exc}") from exc
    w, h = image.size
    if min(w, h) < MIN_EDGE:
        raise AssetValidationError(
            f"{path.name}: {w}x{h} is under {MIN_EDGE} px on its short edge"
        )
    if max(ImageStat.Stat(image.resize((64, 64))).stddev) < FLAT_STDDEV:
        raise AssetValidationError(f"{path.name} is one flat colour (a filtered blank?)")
    if aspect is not None and abs(w / h - aspect) / aspect > ASPECT_SLACK:
        width = min(w, round(h * aspect))
        height = min(h, round(width / aspect))
        image = ImageOps.fit(image, (width, height))
        image.save(path, "JPEG", quality=JPEG_QUALITY)


def look_of(character: Character, scene: Scene, chapter_id: str) -> tuple[str, str]:
    """`(variant_id, appearance)` the scene draws `character` in (PRD 8.3)."""
    variant_id = scene.character_variants.get(character.character_id)
    if variant_id:
        for variant in character.variants:
            if variant.variant_id == variant_id:
                return variant.variant_id, variant.appearance
    chosen = character.variant_for(chapter_id)
    if chosen is not None:
        return chosen.variant_id, chosen.appearance
    return "v1", character.appearance


def _weighted(text: str, weight: float, on: bool) -> str:
    """`(text:weight)` for a provider that reads weights; `text` otherwise.
    Parentheses inside are escaped so they stay text."""
    text = text.strip().rstrip(".")
    if not on or not text or weight == 1.0:
        return text
    escaped = text.replace("(", r"\(").replace(")", r"\)")
    return f"({escaped}:{weight:g})"


def cue_of(character: Character, scene: Scene, chapter_id: str) -> str:
    """The short identity cue of the look `scene` draws `character` in."""
    variant_id = look_of(character, scene, chapter_id)[0]
    for variant in character.variants:
        if variant.variant_id == variant_id and variant.identity_cue:
            return variant.identity_cue
    return character.identity_cue


def scene_prompt(
    script: Script,
    scene: Scene,
    chapter_id: str,
    config: ProduceConfig,
    *,
    referenced: frozenset[str] | set[str] = frozenset(),
    weighted: bool = False,
) -> str:
    """PRD 8.5: what the scene shows first, then who is in it, the story's
    setting, the style. A character whose reference sheet conditions the
    scene (`referenced`) is named by its short identity cue — the sheet
    carries the look, and a paragraph of appearance per character crowded
    the action out of the prompt; one drawn from text alone keeps its whole
    look."""
    identity = "; ".join(
        cue_of(script.character(cid), scene, chapter_id)
        if cid in referenced
        else f"{script.character(cid).name}: "
        f"{look_of(script.character(cid), scene, chapter_id)[1].rstrip('.')}"
        for cid in scene.characters_in_scene
    )
    parts = [
        _weighted(scene.image_prompt, ACTION_WEIGHT, weighted),
        identity,
        _weighted(script.style.visual_identity, SETTING_WEIGHT, weighted),
        config.image.style_suffix,
    ]
    return ", ".join(p.strip() for p in parts if p and p.strip())


def sheet_prompt(
    script: Script,
    character: Character,
    appearance: str,
    view: str,
    config: ProduceConfig,
    *,
    weighted: bool = False,
) -> str:
    """PRD 8.4: the framing first, on a plain background, then who, then the
    sheet style. Not the story's setting text nor the scene style suffix: a
    sheet drawn with them came out as a scene, and every scene conditioned on
    it inherited its background."""
    del script  # the sheet carries no setting
    parts = [
        _weighted(f"{VIEW_TEXT[view]}, {SHEET_FRAME}", FRAME_WEIGHT, weighted),
        f"{character.name}, {appearance.rstrip('.')}",
        config.characters.sheet.style,
    ]
    return ", ".join(p.strip() for p in parts if p and p.strip())


@dataclass
class Sheet:
    character_id: str
    variant_id: str
    view: str
    path: Path
    seed: int
    source: str
    #: Asked of the operator and not supplied yet (the `manual` provider):
    #: `path` is where it is expected, so scenes can name it as theirs.
    pending: bool = False


@dataclass
class ImagesResult:
    sheets: int = 0
    drawn: int = 0
    skipped: int = 0
    failed: list[str] = field(default_factory=list)
    missing_refs: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: Requests for images the operator has not supplied (`manual`).
    pending: list[dict] = field(default_factory=list)


class Illustrator:
    """Stage 3 over a run."""

    def __init__(
        self,
        provider: ImageProvider,
        *,
        layout: Layout,
        script: Script,
        manifest: BundleManifest,
        config: ProduceConfig,
        costs: CostTracker,
        allow_missing_refs: bool = False,
        progress: Progress = _quiet,
    ) -> None:
        self.provider = provider
        self.layout = layout
        self.script = script
        self.manifest = manifest
        self.config = config
        self.costs = costs
        self.allow_missing_refs = allow_missing_refs
        self.progress = progress
        hashes = config_hashes(config)
        self.image_hash = hashes["image"]
        self.conditioning_hash = hashes["conditioning"]
        #: (character_id, variant_id, view) -> its sheet.
        self.sheets: dict[tuple[str, str, str], Sheet] = {}
        self.prompt_only: set[str] = set()
        self._book = threading.Lock()
        self.retry = RetryConfig(
            max_attempts=config.retry.max_attempts,
            initial_wait_s=config.retry.initial_wait_s,
            max_wait_s=config.retry.max_wait_s,
            jitter_s=config.retry.jitter_s,
        )
        #: Whether the provider reads `(text:weight)` emphasis (ComfyUI does).
        self.weighted = bool(getattr(provider, "prompt_weights", False))
        #: Draws at once: the pool's size, held to what the provider can
        #: usefully run (a local server with one GPU: one).
        self.workers = max(
            1,
            min(
                config.concurrency.image_workers,
                getattr(provider, "max_workers", None) or config.concurrency.image_workers,
            ),
        )

    def _generate(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out: Path,
        refs: list[ReferenceImage],
        stage: str,
    ):
        """One draw through the retry policy (PRD 10.2): a rate limit, a 5xx
        or a timeout is tried again, every failed attempt booked, and a reply
        that is not an image only once more (`BAD_RESPONSE_ATTEMPTS`)."""
        bad = 0

        def attempt():
            nonlocal bad
            try:
                return self.provider.generate(prompt, negative, spec, out, refs)
            except ProviderError as exc:
                with self._book:
                    self.costs.add_failure(exc.usage, stage=stage)
                if isinstance(exc, ProviderBadResponse):
                    bad += 1
                    if bad >= BAD_RESPONSE_ATTEMPTS:
                        raise ProviderError(str(exc), usage=exc.usage) from exc
                raise

        return call_with_retry(attempt, self.retry)

    # -- drawing, checked and booked ------------------------------------------------

    def _draw(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out: Path,
        refs: list[ReferenceImage],
        *,
        aspect: float | None,
        stage: str,
    ) -> int:
        """Draw `out`, retried with derived seeds; the seed that held."""
        last: Exception | None = None
        seed = spec.seed
        for attempt in range(self.config.retry.max_attempts):
            result = self._generate(prompt, negative, spec, out, refs, stage)
            with self._book:
                self.costs.add(Usage(cost_usd=result.cost_usd, model=result.model), stage=stage)
            try:
                check_image(out, aspect=aspect)
                return seed
            except AssetValidationError as exc:
                last = exc
                seed = retry_seed(spec.seed, attempt + 1)
                spec = ImageSpec(
                    spec.width, spec.height, spec.steps, spec.cfg_scale, seed, spec.model
                )
        raise AssetValidationError(f"{out.name}: still rejected after retries: {last}")

    # -- 3a ---------------------------------------------------------------------------

    def _manifest_path(self) -> Path:
        return self.layout.characters / "manifest.json"

    def _known_sheets(self) -> dict[str, dict]:
        try:
            return json.loads(self._manifest_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def draw_sheets(self, result: ImagesResult) -> None:
        cfg = self.config
        if not cfg.characters.enabled or cfg.characters.reference_mode == "prompt_only":
            return
        known = self._known_sheets()
        record: dict[str, dict] = {}
        for character in self.script.characters:
            views = list(getattr(cfg.characters.views, character.tier))
            if not views:
                continue
            looks = character.variants or []
            pairs = [(v.variant_id, v.appearance) for v in looks] or [
                ("v1", character.appearance)
            ]
            base = character_seed(
                self.script.bundle_id, character.character_id, cfg.image.seed_salt
            )
            for variant_id, appearance in pairs:
                look_hash = (
                    self.manifest.hashes.characters.get(character.character_id, {}).get(
                        variant_id
                    )
                    if self.manifest.hashes.characters
                    else None
                )
                source = _key(look_hash, appearance, self.image_hash, views)
                try:
                    drawn = self._draw_look(
                        character, variant_id, appearance, views, base, source, known, result
                    )
                except (AssetValidationError, ProviderError) as exc:
                    if not self.allow_missing_refs:
                        raise
                    self.prompt_only.add(character.character_id)
                    result.missing_refs.append(character.character_id)
                    result.warnings.append(
                        f"{character.character_id} {variant_id}: no reference sheet ({exc}); "
                        "drawn from the prompt alone (--allow-missing-refs)"
                    )
                    continue
                for view, item in drawn.items():
                    self.sheets[(character.character_id, variant_id, view)] = item
                    if item.pending:
                        continue  # recorded once it is supplied
                    record[f"{character.character_id}/{variant_id}/{view}"] = {
                        "path": item.path.relative_to(self.layout.root).as_posix(),
                        "seed": item.seed,
                        "source": item.source,
                    }
        write_text(self._manifest_path(), json.dumps(record, indent=2) + "\n")

    def _draw_look(
        self,
        character: Character,
        variant_id: str,
        appearance: str,
        views: list[str],
        base: int,
        source: str,
        known: dict[str, dict],
        result: ImagesResult,
    ) -> dict[str, Sheet]:
        """One look's view set: reused when current, else drawn, all views with
        one seed, a rejection redrawing the set with the next derived seed."""
        sheet = self.config.characters.sheet
        negative = f"{self.config.image.negative_prompt}, {SHEET_NEGATIVE}"
        out: dict[str, Sheet] = {}
        current = all(
            known.get(f"{character.character_id}/{variant_id}/{view}", {}).get("source")
            == source
            and self.layout.sheet_path(character.character_id, variant_id, view).is_file()
            for view in views
        )
        if current:
            for view in views:
                entry = known[f"{character.character_id}/{variant_id}/{view}"]
                out[view] = Sheet(
                    character.character_id,
                    variant_id,
                    view,
                    self.layout.sheet_path(character.character_id, variant_id, view),
                    int(entry["seed"]),
                    source,
                )
            return out
        seed = base
        for attempt in range(self.config.retry.max_attempts):
            waiting = False
            try:
                for view in views:
                    path = self.layout.sheet_path(character.character_id, variant_id, view)
                    spec = ImageSpec(
                        sheet.width,
                        sheet.height,
                        sheet.steps,
                        sheet.cfg_scale,
                        seed,
                        self.config.image.model,
                    )
                    prompt = sheet_prompt(
                        self.script,
                        character,
                        appearance,
                        view,
                        self.config,
                        weighted=self.weighted,
                    )
                    try:
                        self._draw(
                            prompt, negative, spec, path, [], aspect=None, stage="characters"
                        )
                    except ImagePending as asked:
                        # Asked of the operator: every view is asked for at
                        # once, and scenes name the portrait it will be.
                        result.pending.append(asked.request)
                        expected = inbox_of(path) / f"{asked.request['file']}.png"
                        out[view] = Sheet(
                            character.character_id,
                            variant_id,
                            view,
                            expected,
                            seed,
                            source,
                            pending=True,
                        )
                        waiting = True
                        continue
                    out[view] = Sheet(
                        character.character_id, variant_id, view, path, seed, source
                    )
                if waiting:
                    return out
                result.sheets += len(views)
                self.progress(
                    "sheet", {"character_id": character.character_id, "variant_id": variant_id}
                )
                return out
            except AssetValidationError:
                # The whole view set again, with a new seed, so the views agree.
                seed = retry_seed(base, attempt + 1)
                out.clear()
        raise AssetValidationError(
            f"{character.character_id} {variant_id}: no acceptable reference sheet"
        )

    # -- 3b ---------------------------------------------------------------------------

    def references(self, scene: Scene, chapter_id: str) -> list[ReferenceImage]:
        cfg = self.config.characters
        if (
            not cfg.enabled
            or cfg.reference_mode != "ip_adapter"
            or not scene.characters_in_scene
        ):
            return []
        present = [self.script.character(cid) for cid in scene.characters_in_scene]
        ranked = sorted(
            (c for c in present if c.character_id not in self.prompt_only),
            key=lambda c: (
                TIER_ORDER.get(c.tier, 3),
                scene.characters_in_scene.index(c.character_id),
            ),
        )
        refs = []
        for character in ranked:
            variant_id = look_of(character, scene, chapter_id)[0]
            sheet = self.sheets.get((character.character_id, variant_id, "bust"))
            if sheet is None:
                continue
            refs.append(ReferenceImage(character.character_id, variant_id, sheet.path, 0.0))
        # The most prominent first, cut to what the settings and the provider
        # allow (a provider that takes one reference gets the lead's).
        refs = refs[
            : min(cfg.conditioning.max_refs_per_scene, self.provider.max_reference_images)
        ]
        weight = (
            cfg.conditioning.weight
            if len(refs) <= 1
            else cfg.conditioning.weight_multi_character
        )
        return [ReferenceImage(r.character_id, r.variant_id, r.path, weight) for r in refs]

    def _seed(self, scene: Scene) -> int:
        cfg = self.config
        base = scene_seed(self.script.bundle_id, scene.scene_id, cfg.image.seed_salt)
        if cfg.characters.reference_mode == "seed_lock" and scene.characters_in_scene:
            lead = character_seed(
                self.script.bundle_id, scene.characters_in_scene[0], cfg.image.seed_salt
            )
            return retry_seed(lead, base % 1000 + 1000)
        return base

    def draw_chapter(
        self, chapter: Chapter, state: ChapterState, result: ImagesResult, *, scenes=None
    ) -> None:
        cfg = self.config
        aspect = cfg.image.width / cfg.image.height
        groups = image_groups(chapter, cfg.image.scenes_per_image)
        lock = threading.Lock()

        def one(group) -> None:
            lead = group.lead
            if scenes is not None and not any(s.scene_id in scenes for s in group.scenes):
                return
            refs = self.references(lead, chapter.chapter_id)
            used = [
                (
                    r.character_id,
                    r.variant_id,
                    self.sheets[(r.character_id, r.variant_id, "bust")].source,
                )
                for r in refs
            ]
            source = _key(
                self.manifest.hashes.images.get(lead.scene_id),
                [s.scene_id for s in group.scenes],
                self.image_hash,
                self.conditioning_hash if refs else None,
                used,
            )
            out = self.layout.image_path(chapter.chapter_id, lead.scene_id)
            asset = state.scenes[lead.scene_id].image
            if asset.status == "done" and asset.source_hash == source and out.is_file():
                with lock:
                    result.skipped += 1
                return
            spec = ImageSpec(
                cfg.image.width,
                cfg.image.height,
                cfg.image.steps,
                cfg.image.cfg_scale,
                self._seed(lead),
                cfg.image.model,
            )
            prompt = scene_prompt(
                self.script,
                lead,
                chapter.chapter_id,
                cfg,
                referenced={r.character_id for r in refs},
                weighted=self.weighted,
            )
            try:
                seed = self._draw(
                    prompt,
                    cfg.image.negative_prompt,
                    spec,
                    out,
                    refs,
                    aspect=aspect,
                    stage="images",
                )
            except ImagePending as asked:
                # Not a failure: the operator makes it (`manual`), and the
                # next run imports it.
                with lock:
                    result.pending.append(asked.request)
                    for s in group.scenes:
                        state.scenes[s.scene_id].image.status = "pending"
                        state.scenes[s.scene_id].image.error = None
                return
            except (AssetValidationError, ProviderError) as exc:
                with lock:
                    for s in group.scenes:
                        state.scenes[s.scene_id].image.status = "failed"
                        state.scenes[s.scene_id].image.error = str(exc)[:500]
                    result.failed.extend(s.scene_id for s in group.scenes)
                return
            rel = out.relative_to(self.layout.root).as_posix()
            with lock:
                for s in group.scenes:
                    image = state.scenes[s.scene_id].image
                    image.status = "done"
                    image.path = rel
                    image.source_hash = source
                    image.error = None
                    image.meta = {
                        "seed": seed,
                        "refs": [r.character_id for r in refs],
                        "held_by": lead.scene_id,
                        "provider": self.provider.name,
                    }
                result.drawn += 1
                save_chapter(self.layout.chapter_state(chapter.chapter_id), state)
            self.progress(
                "image", {"chapter_id": chapter.chapter_id, "scene_id": lead.scene_id}
            )

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            list(pool.map(one, groups))
        save_chapter(self.layout.chapter_state(chapter.chapter_id), state)


__all__ = [
    "Illustrator",
    "ImagesResult",
    "check_image",
    "look_of",
    "scene_prompt",
    "sheet_prompt",
]
