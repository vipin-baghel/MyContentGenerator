"""Cost, wall clock and disk for producing a bundle. No API calls. PRD 11.3,
Appendix C.

Nothing here is measured yet: production has never run. Every figure carries
its `basis` — `config` where it is the operator's own rate (an ElevenLabs
price per thousand characters, an image provider's price per image) times a
count read from the bundle, `projected` where it is Appendix C's projection —
so no page calls the total measured. Replace the projections once a run has
made them, as the story side did.

Seconds per unit, from Appendix C's 3-hour projections: ElevenLabs 720 calls
at 4 workers in about 1.5-2 h (some 30 s a call); scene images 720 at 4
workers in 2.5-3.5 h (about 60 s an image); assembly 720 encodes in 1-1.5 h
at 4 workers (about 25 s a clip). Kokoro and the placeholder images run on
this machine and are guessed small. A paid image is priced by its provider's
own block: Replicate at its GPU rate times the model page's seconds per
prediction, fal at its list price per image (the max/multi endpoint's for a
scene referencing two or more characters); ComfyUI is free, one draw at a
time, guessed at 20 s on a small GPU. Disk per hour of finished video:
Appendix C's 3 h column (7.3 GB of deliverables, 11 GB peak with per-chapter
pruning, 34 GB with `--keep-work`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from mnp_core.models.script import Script

from mnp_produce.config import ProduceConfig
from mnp_produce.duration import Projection, project
from mnp_produce.plan import image_groups

#: Seconds per unit of work, per worker (Appendix C; see the module docstring).
SECONDS = {
    "tts.elevenlabs": 30.0,
    "tts.kokoro": 6.0,
    "image.placeholder": 0.3,
    "image.replicate": 30.0,
    "image.fal": 15.0,
    "image.comfyui": 20.0,
    # Made by the operator, outside the run: the run itself only imports.
    "image.manual": 0.1,
    # fal's LTX page: "approximately 1m" a clip.
    "motion": 60.0,
    "clip": 25.0,
    "chapter": 40.0,
    "merge": 180.0,
}
#: Whether consistency QA exists to redraw an off-model image (PRD 8.6).
QA_BUILT = False
#: Bytes per second of finished video.
GB = 1024**3
DISK_PER_S = {
    "deliverables": 7.3 * GB / 10800,
    "peak": 11.0 * GB / 10800,
    "keep_work": 34.0 * GB / 10800,
}
#: Headroom the disk pre-check keeps above the estimate (PRD 3.5).
DISK_HEADROOM = 0.20


@dataclass(frozen=True)
class Line:
    stage: str
    count: int
    unit: str
    usd: float
    basis: str  # "config" | "projected" | "free"
    note: str = ""


@dataclass
class Estimate:
    tts_provider: str
    image_provider: str
    chars: int
    scenes: int
    scene_images: int
    sheets: int
    lines: list[Line] = field(default_factory=list)
    seconds: dict[str, float] = field(default_factory=dict)
    disk_bytes: dict[str, int] = field(default_factory=dict)
    duration: Projection | None = None

    @property
    def total_usd(self) -> float:
        return sum(line.usd for line in self.lines)

    @property
    def total_s(self) -> float:
        return sum(self.seconds.values())

    @property
    def disk_needed(self) -> int:
        """What the disk pre-check requires free, headroom included."""
        return int(self.disk_bytes.get("peak", 0) * (1 + DISK_HEADROOM))

    def as_dict(self) -> dict:
        d = self.duration
        return {
            "tts_provider": self.tts_provider,
            "image_provider": self.image_provider,
            "chars": self.chars,
            "scenes": self.scenes,
            "scene_images": self.scene_images,
            "sheets": self.sheets,
            "lines": [asdict(line) for line in self.lines],
            "total_usd": round(self.total_usd, 2),
            "seconds": {k: round(v) for k, v in self.seconds.items()},
            "total_s": round(self.total_s),
            "disk_bytes": self.disk_bytes,
            "disk_needed_bytes": self.disk_needed,
            "measured": False,
            "duration": None
            if d is None
            else {
                "narration_s": round(d.narration_s, 1),
                "overhead_s": round(d.overhead_s, 1),
                "final_s": round(d.final_s, 1),
                "target_s": d.target_s,
                "delta": round(d.delta, 4),
                "tolerance": d.tolerance,
                "within": d.within,
                "advice": d.advice(),
            },
        }


def sheet_count(script: Script, config: ProduceConfig) -> int:
    """Reference sheets: one per configured view of each conditioned tier, for
    every look the bundle carries (PRD 8.4)."""
    if not config.characters.enabled:
        return 0
    views = config.characters.views
    total = 0
    for character in script.characters:
        per = len(getattr(views, character.tier))
        total += per * max(1, len(character.variants))
    return total


def reference_counts(script: Script, config: ProduceConfig) -> tuple[int, int, int]:
    """Scene images drawn with no reference, with one, and with two or more,
    by the rule `Illustrator.references` draws by: the cast present whose
    tier has a bust sheet, cut to `max_refs_per_scene` and to what the
    provider takes."""
    from mnp_produce.providers.readiness import MAX_REFERENCES

    chars = config.characters
    conditioned = chars.enabled and chars.reference_mode == "ip_adapter"
    cap = min(
        chars.conditioning.max_refs_per_scene, MAX_REFERENCES.get(config.image.provider, 0)
    )
    busts = {
        c.character_id for c in script.characters if "bust" in getattr(chars.views, c.tier)
    }
    counts = [0, 0, 0]
    for chapter in script.chapters:
        for group in image_groups(chapter, config.image.scenes_per_image):
            refs = (
                min(cap, sum(1 for cid in group.lead.characters_in_scene if cid in busts))
                if conditioned
                else 0
            )
            counts[min(refs, 2)] += 1
    return counts[0], counts[1], counts[2]


def image_prices(config: ProduceConfig) -> tuple[float, float, float, str]:
    """`(no reference, one, two or more, basis)`: what one image costs."""
    image = config.image
    if image.provider == "replicate":
        block = image.replicate
        text = block.usd_per_second * block.estimate_text_s
        ref = block.usd_per_second * block.estimate_reference_s
        return text, ref, ref, "config"
    if image.provider == "fal":
        block = image.fal
        return block.usd_per_image, block.usd_per_image, block.usd_per_multi_image, "config"
    return 0.0, 0.0, 0.0, "free"


def estimate(
    script: Script,
    config: ProduceConfig,
    *,
    tolerance: float | None = None,
    keep_work: bool = False,
) -> Estimate:
    chars = sum(len(s.narration) for s in script.scenes)
    scenes = sum(len(c.scenes) for c in script.chapters)
    images = sum(len(image_groups(c, config.image.scenes_per_image)) for c in script.chapters)
    sheets = sheet_count(script, config)
    tts = config.tts.provider
    image = config.image.provider
    found = Estimate(tts, image, chars, scenes, images, sheets)

    if tts == "elevenlabs":
        rate = config.tts.elevenlabs.usd_per_1k_chars
        note = (
            "context fields (previous/next text) are assumed unbilled; unverified (PRD 7.1)"
            if config.tts.send_context
            else ""
        )
        found.lines.append(
            Line("tts", chars, "characters", chars / 1000 * rate, "config", note)
        )
    else:
        found.lines.append(Line("tts", chars, "characters", 0.0, "free"))

    text_usd, one_usd, multi_usd, basis = image_prices(config)
    paid_images = basis != "free"
    found.lines.append(Line("sheets", sheets, "images", sheets * text_usd, basis))
    plain, single, multi = reference_counts(script, config)
    images_usd = plain * text_usd + single * one_usd + multi * multi_usd
    note = (
        f"{single + multi} referencing a character's sheet, {multi} of them two or more"
        if paid_images and single + multi
        else ""
    )
    found.lines.append(Line("images", images, "images", images_usd, basis, note))
    qa = config.characters.qa
    # Consistency QA (PRD 8.6) is not built, so it redraws nothing: pricing
    # its retries would quote money no run can spend.
    if QA_BUILT and paid_images and config.characters.enabled and qa.enabled:
        retries = int(images * qa.max_retry_share)
        per_image = images_usd / images if images else 0.0
        found.lines.append(
            Line(
                "qa_retries",
                retries,
                "images",
                retries * per_image,
                "config",
                f"at most {qa.max_retry_share:.0%} of scene images, the run-wide cap",
            )
        )

    from mnp_produce.motion import motion_scenes

    clips = sum(len(v) for v in motion_scenes(script, config).values())
    if clips:
        found.lines.append(
            Line(
                "motion",
                clips,
                "clips",
                clips * config.motion.usd_per_clip,
                "config",
                f"{config.motion.endpoint}, about {config.motion.clip_s:g} s each",
            )
        )

    workers = config.concurrency
    tts_s = SECONDS[f"tts.{tts}"] * scenes / (workers.tts_workers if tts == "elevenlabs" else 1)
    image_unit = SECONDS.get(f"image.{image}", 60.0)
    image_workers = 1 if image == "comfyui" else workers.image_workers
    found.seconds = {
        "tts": tts_s,
        "characters": image_unit
        * sheets
        / (1 if image == "comfyui" else workers.character_workers),
        "images": image_unit * images / image_workers,
        "motion": SECONDS["motion"] * clips / workers.image_workers,
        "assembly": SECONDS["clip"] * scenes / workers.render_workers
        + SECONDS["chapter"] * len(script.chapters)
        + (SECONDS["merge"] if config.chapters.merge else 0.0),
    }

    projection = project(script, config, tolerance=tolerance)
    found.duration = projection
    final = projection.final_s
    deliverables = DISK_PER_S["deliverables"] * final
    if not config.chapters.merge:
        deliverables /= 2
    found.disk_bytes = {
        "deliverables": int(deliverables),
        "peak": int(DISK_PER_S["keep_work" if keep_work else "peak"] * final),
    }
    return found


__all__ = [
    "DISK_HEADROOM",
    "Estimate",
    "Line",
    "estimate",
    "image_prices",
    "reference_counts",
    "sheet_count",
]
