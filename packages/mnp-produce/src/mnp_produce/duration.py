"""The finished file is not the narration length. PRD 3.4.

    narration_s = total_words / words_per_minute * 60
    padding_s   = total_scenes * (lead_in_ms + tail_out_ms) / 1000
    titlecard_s = chapter_count * title_card_s                     if title cards
    crossfade_s = -sum(scenes_in_chapter - 1) * transitions.duration_s   if crossfade

    final_s     = narration_s + padding_s + titlecard_s + crossfade_s

The story side planned its narration against an overhead it estimated from
the production defaults, since title cards and transitions are settings it
cannot see. This recomputes the overhead from the config the run will
actually use, so a projected final duration outside the story's tolerance
is warned about before anything is spent, with the settings that would
correct it (PRD 3.4). G2 itself is asserted on the finished file.

The overhead is positive at the defaults — 0.47 s of padding a scene
outweighs what crossfades give back — and a sign error here is invisible in
every intermediate number.
"""

from __future__ import annotations

from dataclasses import dataclass

from mnp_core.models.script import Script

from mnp_produce.config import ProduceConfig

#: The tolerance the story side gates on unless its bundle recorded another.
DEFAULT_TOLERANCE = 0.07


@dataclass(frozen=True)
class Projection:
    narration_s: float
    padding_s: float
    titlecard_s: float
    crossfade_s: float
    target_s: float
    tolerance: float

    @property
    def overhead_s(self) -> float:
        return self.padding_s + self.titlecard_s + self.crossfade_s

    @property
    def final_s(self) -> float:
        return self.narration_s + self.overhead_s

    @property
    def delta(self) -> float:
        """How far the projection is from the target, as a fraction of it."""
        return (self.final_s - self.target_s) / self.target_s if self.target_s else 0.0

    @property
    def within(self) -> bool:
        return abs(self.delta) <= self.tolerance

    def advice(self) -> str:
        """What would bring an out-of-tolerance projection back, or ""."""
        if self.within:
            return ""
        if self.delta > 0:
            levers = []
            if self.titlecard_s:
                levers.append("--no-title-cards")
            if self.padding_s:
                levers.append("a shorter tts.lead_in_ms / tts.tail_out_ms")
            if self.crossfade_s == 0:
                levers.append("--transitions crossfade")
            how = ", ".join(levers) or "a shorter story"
            return f"it runs long: {how} would shorten it"
        levers = []
        if self.crossfade_s:
            levers.append("--transitions none")
        if self.titlecard_s == 0:
            levers.append("title cards (remove --no-title-cards)")
        how = ", ".join(levers) or "a longer story"
        return f"it runs short: {how} would lengthen it"


def project(
    script: Script, config: ProduceConfig, *, tolerance: float | None = None
) -> Projection:
    wpm = script.plan.words_per_minute
    words = script.total_words
    scenes = sum(len(c.scenes) for c in script.chapters)
    chapters = len(script.chapters)
    padding = scenes * (config.tts.lead_in_ms + config.tts.tail_out_ms) / 1000
    titles = chapters * config.chapters.title_card_s if config.chapters.title_cards else 0.0
    crossfade = 0.0
    if config.transitions.type == "crossfade":
        crossfade = -sum(len(c.scenes) - 1 for c in script.chapters) * (
            config.transitions.duration_s
        )
    return Projection(
        narration_s=words / wpm * 60,
        padding_s=padding,
        titlecard_s=titles,
        crossfade_s=crossfade,
        target_s=float(script.plan.target_duration_s),
        tolerance=DEFAULT_TOLERANCE if tolerance is None else tolerance,
    )


__all__ = ["DEFAULT_TOLERANCE", "Projection", "project"]
