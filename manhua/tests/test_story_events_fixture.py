"""The web's stub replays streams `mnp-story` really writes. PRD 12.9, 14.1.

The supervisor and the Run screen are tested against
`tests/fixtures/stub_mnp_story.py`, which replays a recorded `--log-json`
stream. That stream was once written by hand and fell behind the CLI field by
field (`estimate_usd`, `ceiling_inherited`, `not_checked`, `removed`,
`assumed_usd`, `not_judged`, ...), so every web test passed against events no
real run emits. Now both fixtures are recorded from a real in-process run —
`generate --log-json` and `outline --log-json` over the scripted provider the
runner tests use — and this file fails the moment a real run's event types,
or any event's field names, differ from the recording.

To record them again after a change to the events (no network, no spend):

    .venv/Scripts/python.exe -m tests.test_story_events_fixture

and then run `tests/test_web_*.py`: a web test that read a recorded value
reads the new one.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from tests.test_bible import AUDIT_CLEAN, bible_payload
from tests.test_runner import AUDIT_OK, ScriptedProvider, outline_payload, prose
from typer.testing import CliRunner

from mnp_core.infra.logs import enable_events
from mnp_core.models.results import LLMResult, Usage

FIXTURES = Path(__file__).parent / "fixtures"
#: What the stub replays for `generate` (and for any run without its own).
GENERATE_STREAM = FIXTURES / "story_events.jsonl"
#: What it replays for `outline`.
OUTLINE_STREAM = FIXTURES / "outline_events.jsonl"
#: The folder every recorded path is rewritten to, as the stub's tests use.
BUNDLE = "stories/x"
PREMISE = "a courier in a drowned city finds a key that opens doors onto yesterday"
#: Two one-chapter arcs, one part: the shape of the stream the web tests read.
SHAPE = ("--duration", "20m", "--chapter-length", "10m", "--arcs", "2-2", "--max-cost", "20")
#: And no gate rounds, so the prose calls are the ones scripted here.
COMMAND_FLAGS = {"generate": ("--max-gate-rounds", "0"), "outline": ()}
#: A price per pass in the measured run's proportions (`estimate.MEASURED_USD`),
#: so the recorded spend reads like a run's rather than $0.01 a call.
STAGE_USD = {
    "bible": 0.2012,
    "originality": 0.14,
    "outline": 0.2321,
    "chapter_outline": 0.0844,
    "prose": 1.3702,
    "ledger": 0.2398,
    "audit": 0.2322,
}
CONTRADICTION = "the key is lost in the canal, then turned in a lock two scenes later"
ARCS = ("The Drowned Quarter", "Doors Onto Yesterday")
CHAPTERS = (("The Flooded Stair", "E"), ("Yesterday's Door", "D"))


def _outline() -> dict:
    payload = outline_payload(arcs=2)
    for arc, title in zip(payload["arcs"], ARCS, strict=True):
        arc["title"] = title
    return payload


def _plans(title: str, tier: str) -> dict:
    return {
        "chapters": [
            {
                "title": title,
                "summary": "The key opens a door onto yesterday, and it costs her a day.",
                "beats": ["the stair floods", "the lock turns", "yesterday answers"],
                "cliffhanger": "Someone on the far side says her name",
                "characters_present": ["Noh Kiyan"],
                "tier_at_chapter": tier,
            }
        ]
    }


def _ledger(user: str) -> dict:
    """ch_02 answers the story's one major question, with the scene that does."""
    if "CHAPTER ch_02:" in user:
        return {
            "protagonist_tier": "",
            "established_facts": ["Every door the key opens closes a day behind it"],
            "threads": [
                {"label": "what it wants", "status": "closed", "resolved_by_scene_id": "0020"}
            ],
        }
    return {"protagonist_tier": "", "established_facts": ["The canal locks answer the key"]}


class Recording(ScriptedProvider):
    """The runner tests' scripted provider, priced by pass, with a heartbeat
    while the arc outline and every chapter's prose are in flight.

    The beat is driven, not timed (`Heartbeat.beat`, as `test_heartbeat`
    drives it), so the recording holds the same events however fast the
    machine is; the timer itself is pushed out of reach (`record`)."""

    def complete_json(self, *, system, user, schema, model, **kw) -> LLMResult:
        stage = self._classify(system, schema)
        if stage in ("outline", "prose"):
            from mnp_story import cli

            assert cli._MODE.heartbeat is not None, "every paid command has a heartbeat"
            cli._MODE.heartbeat.beat()
        result = super().complete_json(system=system, user=user, schema=schema, model=model)
        usage = Usage(
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            cost_usd=STAGE_USD[stage],
            model=model,
        )
        return LLMResult(data=result.data, usage=usage)


def provider() -> Recording:
    return Recording(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[_outline()],
        chapter_outline=[_plans(*CHAPTERS[0]), _plans(*CHAPTERS[1])],
        prose=[prose()],
        # The first extraction is not the schema's shape, and is repaired.
        ledger=[{"protagonist_tier": "", "established_facts": "the canal"}, _ledger],
        # ch_01's first draft contradicts itself, and is written again.
        audit=[
            {
                "contradictions": [
                    {
                        "severity": "major",
                        "scene_id": "0006",
                        "claim": CONTRADICTION,
                        "conflicts_with": "scene 0004 drops the key into the canal",
                        "suggested_fix": "Have her fish the key out before the lock",
                    }
                ],
                "continuity_warnings": [],
            },
            AUDIT_OK,
        ],
    )


def _normalise(value, folder: str):
    """Every path of the temporary folder made `stories/x`."""
    if isinstance(value, str):
        return value.replace(folder, BUNDLE)
    if isinstance(value, list):
        return [_normalise(v, folder) for v in value]
    if isinstance(value, dict):
        return {k: _normalise(v, folder) for k, v in value.items()}
    return value


def record(command: str) -> list[dict]:
    """A real `mnp-story <command> --log-json`, in process: every line of its
    stderr, parsed — each must be JSON."""
    from mnp_story import heartbeat
    from mnp_story.cli import app

    with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as patch:
        out = Path(tmp) / "x"
        names = Path(tmp) / "names.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        scripted = provider()
        patch.setattr("mnp_story.cli.get_provider", lambda name, **kw: scripted)
        patch.setattr(heartbeat, "HEARTBEAT_S", 24 * 3600.0)
        try:
            result = CliRunner().invoke(
                app,
                [
                    command,
                    "-p",
                    PREMISE,
                    "-o",
                    str(out),
                    "--protected-names",
                    str(names),
                    *SHAPE,
                    *COMMAND_FLAGS[command],
                    "--yes",
                    "--log-json",
                ],
            )
        finally:
            enable_events(False)
        assert result.exit_code == 0, result.output
        records = [json.loads(line) for line in result.stderr.splitlines() if line.strip()]
        return [_normalise(r, str(out)) for r in records]


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def shape(records: list[dict]) -> dict[str, list[str]]:
    """Each event type and the union of its records' field names; plain log
    lines under `log`, by logger."""
    fields: dict[str, set[str]] = {}
    for r in records:
        name = r.get("event") or f"log:{r.get('logger')}:{r.get('level')}"
        fields.setdefault(name, set()).update(r)
    return {name: sorted(keys) for name, keys in sorted(fields.items())}


@pytest.fixture(scope="module")
def recorded() -> dict[str, list[dict]]:
    return {"generate": record("generate"), "outline": record("outline")}


@pytest.mark.parametrize(
    ("command", "fixture"), [("generate", GENERATE_STREAM), ("outline", OUTLINE_STREAM)]
)
class TestTheFixtureIsARealStream:
    def test_the_same_event_types(self, recorded, command, fixture) -> None:
        assert list(shape(read(fixture))) == list(shape(recorded[command])), (
            f"{fixture.name} has fallen behind a real `{command} --log-json`: "
            "record it again (see this file's docstring)"
        )

    @pytest.mark.parametrize("event", ["run.start", "run.finish", "spend", "heartbeat"])
    def test_the_same_fields(self, recorded, command, fixture, event) -> None:
        real = shape(recorded[command])
        assert event in real, f"a real `{command}` run emits no {event}"
        assert shape(read(fixture)).get(event) == real[event], (
            f"{fixture.name}'s {event} fields differ from a real `{command}` run's: "
            "record it again (see this file's docstring)"
        )

    def test_every_event_has_the_same_fields(self, recorded, command, fixture) -> None:
        assert shape(read(fixture)) == shape(recorded[command])

    def test_it_ends_the_way_a_run_ends(self, command, fixture) -> None:
        records = read(fixture)
        assert records[0]["event"] == "run.start"
        assert records[-1]["event"] == "run.finish"
        assert records[-1]["exit_code"] == 0
        assert all(r["command"] == command for r in records if "command" in r)


def test_the_recording_is_what_the_web_tests_read() -> None:
    """What the stream holds that the Run screen's tests rely on, so a
    re-recording that lost it fails here rather than as a puzzle there."""
    records = read(GENERATE_STREAM)
    events = [r.get("event") for r in records]
    assert events.count("heartbeat") >= 2
    assert any(CONTRADICTION in r.get("message", "") for r in records)
    assert all(r.get("bundle", BUNDLE) == BUNDLE for r in records)
    assert records[-1]["chapters"] == 2


def write() -> None:
    """Record both fixtures again."""
    for command, path in (("generate", GENERATE_STREAM), ("outline", OUTLINE_STREAM)):
        records = record(command)
        path.write_bytes(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8")
        )
        print(f"{path}: {len(records)} records")


if __name__ == "__main__":
    write()
