"""What the command-line layer prints: secrets, stdout under `--json`, ranges, help.

Four drifts between what the CLI promised and what it printed:

* **A secret in an error (NFR4).** Only the log handler redacted, so the
  `run.error` event was clean while the `--json` error object on stdout and
  the plain error line on stderr carried the exception's text — a key a
  provider echoed back in an error, a path, a premise — exactly as raised.
* **`--json` at a terminal.** `outline` and `audit` ask before they spend,
  and `--json` silences the console, so the price went unshown while
  `Continue? [y/N]: ` was written to stdout ahead of the payload, which is
  meant to be the whole of stdout.
* **Ranges (PRD 3.5).** `audit` and `regen-chapter` never held their flags to
  the ranges `generate` does: `audit --dry-run --json --max-cost -1` exited 0.
* **Help.** Rich read `[default: ...]` in an option's help as a tag and
  dropped it; `validate --help` stated the superseded mtime rule; `outline
  --help` said "roughly a dollar"; and the human price lines lacked the
  `chapter_workers` fact the payload carries.
"""

from __future__ import annotations

import json

import pytest
from tests.test_cli_json import CLEAN, Queued, inject
from tests.test_parts import provider as parts_provider
from tests.test_yes_required import outline_argv
from typer.testing import CliRunner

from mnp_core.infra.logs import enable_events
from mnp_core.infra.redaction import MARKER
from mnp_story.cli import app
from mnp_story.estimate import estimate_outline

cli = CliRunner()

#: Collected by name (`*_API_KEY`), and shaped like no known key, so only the
#: environment-based redaction can catch it.
SECRET = "plantedvalue0123456789"
WIDE = {"COLUMNS": "250", "TERMINAL_WIDTH": "250"}


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


@pytest.fixture
def secret(monkeypatch) -> str:
    monkeypatch.setenv("MNP_FIXTEST_API_KEY", SECRET)
    return SECRET


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def flat(text: str) -> str:
    return " ".join(text.split())


class TestNoSecretInAnyRendering:
    """A path holding the key is refused; every rendering of the refusal is clean."""

    def missing(self, tmp_path, secret) -> str:
        return str(tmp_path / f"story-{secret}")

    def test_the_json_error_object(self, tmp_path, secret) -> None:
        argv = ["audit", self.missing(tmp_path, secret), "--dry-run", "--json"]
        result = cli.invoke(app, argv)
        assert result.exit_code != 0
        assert secret not in result.stdout and secret not in result.stderr
        body = json.loads(result.stdout)
        assert MARKER in body["detail"] and MARKER in body["bundle"]

    def test_the_plain_line(self, tmp_path, secret) -> None:
        result = cli.invoke(app, ["audit", self.missing(tmp_path, secret), "--dry-run"])
        assert result.exit_code != 0
        assert secret not in result.output
        # Escaped, so Rich does not read the marker as a tag and drop it.
        assert MARKER in result.stderr

    def test_the_run_error_event(self, tmp_path, secret) -> None:
        result = cli.invoke(
            app, ["audit", self.missing(tmp_path, secret), "--dry-run", "--log-json"]
        )
        assert result.exit_code != 0
        assert secret not in result.output
        last = json.loads(result.stderr.splitlines()[-1])
        assert last["event"] == "run.error" and MARKER in last["detail"]

    def test_a_usage_refusal(self, tmp_path, secret) -> None:
        """`regen-chapter`'s own refusal, naming the folder, as a JSON error."""
        result = cli.invoke(
            app,
            [
                "regen-chapter",
                self.missing(tmp_path, secret),
                "--chapter",
                "ch_01",
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2
        assert secret not in result.output
        assert MARKER in json.loads(result.stdout)["detail"]

    def test_an_unexpected_error_under_json(self, story_bundle, secret, monkeypatch) -> None:
        def boom(*a, **k):
            raise TypeError(f"cannot handle {secret}")

        monkeypatch.setattr("mnp_story.cli.plan_audit", boom)
        result = cli.invoke(app, ["audit", str(story_bundle), "--dry-run", "--json"])
        assert result.exit_code == 1
        assert secret not in result.output
        assert MARKER in json.loads(result.stdout)["detail"]

    def test_an_unexpected_errors_traceback(self, story_bundle, secret, monkeypatch) -> None:
        """A person still gets the traceback of a genuine bug — cleaned."""

        def boom(*a, **k):
            raise TypeError(f"cannot handle {secret}")

        monkeypatch.setattr("mnp_story.cli.plan_audit", boom)
        result = cli.invoke(app, ["audit", str(story_bundle), "--dry-run"])
        assert result.exit_code == 1
        assert secret not in result.output
        assert "Traceback" in result.stderr and "TypeError" in result.stderr
        assert MARKER in result.stderr

    def test_a_bug_with_no_secret_is_raised_as_it_was(self, story_bundle, monkeypatch) -> None:
        def boom(*a, **k):
            raise TypeError("an ordinary bug")

        monkeypatch.setattr("mnp_story.cli.plan_audit", boom)
        result = cli.invoke(app, ["audit", str(story_bundle), "--dry-run"])
        assert isinstance(result.exception, TypeError)


class TestJsonAtATerminal:
    """The bill and `Continue?` go to stderr; stdout is the payload alone."""

    @pytest.fixture(autouse=True)
    def _terminal(self, monkeypatch):
        monkeypatch.setattr("mnp_story.cli._interactive", lambda: True)

    def test_audit_declined(self, story_bundle, monkeypatch) -> None:
        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        result = cli.invoke(app, ["audit", str(story_bundle), "--json"], input="n\n")
        assert result.exit_code == 0, result.output
        # CliRunner echoes the typed answer to stdout, as a terminal would show
        # it; the prompt and the bill are not there.
        assert result.stdout.strip() == "n"
        assert "Continue?" in result.stderr
        assert "About to spend roughly $0.56" in result.stderr
        assert provider.calls == 0

    @pytest.fixture
    def yes_on_stderr(self, monkeypatch):
        import typer

        asked: list[dict] = []
        monkeypatch.setattr(typer, "confirm", lambda *a, **k: asked.append(k) or True)
        return asked

    def test_audit_confirmed(self, story_bundle, monkeypatch, yes_on_stderr) -> None:
        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        result = cli.invoke(app, ["audit", str(story_bundle), "--json"])
        assert result.exit_code == 0, result.output
        assert [k.get("err") for k in yes_on_stderr] == [True]
        assert "About to spend" in result.stderr
        json.loads(result.stdout)  # the whole of stdout
        assert provider.calls == 2

    def test_outline_confirmed(self, tmp_path, monkeypatch, names, yes_on_stderr) -> None:
        inject(monkeypatch, parts_provider())
        argv = [*outline_argv(tmp_path / "o", names), "--json"]
        result = cli.invoke(app, argv)
        assert result.exit_code in (0, 11), result.output
        assert [k.get("err") for k in yes_on_stderr] == [True]
        assert "About to spend" in result.stderr
        json.loads(result.stdout)

    def test_without_json_it_is_asked_on_stdout_as_before(
        self, story_bundle, monkeypatch
    ) -> None:
        inject(monkeypatch, Queued(CLEAN))
        result = cli.invoke(app, ["audit", str(story_bundle)], input="n\n")
        assert result.exit_code == 0
        assert "Continue?" in result.stdout and "About to spend" in result.stdout

    def test_json_and_log_json_leave_nowhere_to_ask(self, story_bundle, monkeypatch) -> None:
        import typer

        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        asked = []
        monkeypatch.setattr(typer, "confirm", lambda *a, **k: asked.append(k) or True)
        result = cli.invoke(app, ["audit", str(story_bundle), "--json", "--log-json"])
        assert result.exit_code == 2
        assert not asked and provider.calls == 0
        assert "--yes" in json.loads(result.stdout)["detail"]
        for line in result.stderr.splitlines():
            json.loads(line)  # stderr stays one object per line


class TestFlagsHeldToTheirRanges:
    @pytest.mark.parametrize(("flag", "value"), [("--max-cost", "-1"), ("--timeout", "0")])
    def test_audit(self, story_bundle, monkeypatch, flag, value) -> None:
        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        result = cli.invoke(
            app, ["audit", str(story_bundle), "--dry-run", "--json", flag, value]
        )
        assert result.exit_code == 2, result.output
        body = json.loads(result.stdout)
        assert body["error"] == "ConfigError" and flag in body["detail"]
        assert provider.calls == 0

    @pytest.mark.parametrize(("flag", "value"), [("--max-cost", "-1"), ("--timeout", "0")])
    def test_regen_chapter(self, story_bundle, flag, value) -> None:
        result = cli.invoke(
            app,
            [
                "regen-chapter",
                str(story_bundle),
                "--chapter",
                "ch_01",
                "--dry-run",
                "--json",
                flag,
                value,
            ],
        )
        assert result.exit_code == 2, result.output
        body = json.loads(result.stdout)
        assert body["error"] == "ConfigError" and flag in body["detail"]

    def test_a_ceiling_of_zero_is_still_unlimited(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN))
        result = cli.invoke(
            app, ["audit", str(story_bundle), "--dry-run", "--json", "--max-cost", "0"]
        )
        assert result.exit_code == 0, result.output


class TestHelpSaysWhatIsTrue:
    def help(self, *argv: str) -> str:
        result = cli.invoke(app, [*argv, "--help"], env=WIDE)
        assert result.exit_code == 0, result.output
        return flat(result.output)

    def test_a_bracketed_default_is_shown(self) -> None:
        text = self.help("validate")
        assert "[default: the run's setting, else 0.07]" in text
        assert "[default: the run's setting, else 5]" in text
        assert "[default: the run's, else the packaged one]" in self.help("regen-chapter")
        assert "[default: 0.55 per chapter, rounded up, at least 6]" in self.help("generate")

    def test_and_mnp_web_serve_too(self) -> None:
        from mnp_web.cli import app as web

        result = cli.invoke(web, ["serve", "--help"], env=WIDE)
        assert result.exit_code == 0, result.output
        text = flat(result.output)
        assert "[default: 8080]" in text and "[default: .mnp-web]" in text

    def test_schema_publishes_the_help_unescaped(self) -> None:
        doc = json.loads(cli.invoke(app, ["schema", "--json"]).stdout)
        validate = next(c for c in doc["commands"] if c["name"] == "validate")
        tolerance = next(p for p in validate["params"] if p["name"] == "duration_tolerance")
        assert tolerance["help"].endswith("[default: the run's setting, else 0.07]")
        assert "\\[" not in json.dumps(doc)

    def test_validate_states_the_content_rule(self) -> None:
        text = self.help("validate")
        assert "newer than its `validated_at`" not in text
        assert "no longer matches the hash" in text

    def test_outline_quotes_the_estimate(self) -> None:
        text = self.help("outline")
        assert "roughly a dollar" not in text
        assert f"about ${estimate_outline().usd:.2f}" in text

    def test_the_human_price_names_the_workers(self, monkeypatch) -> None:
        many = cli.invoke(app, ["estimate", "--duration", "3h", "--chapter-workers", "2"])
        assert many.exit_code == 0, many.output
        said = flat(many.output)
        assert "workers 2 arcs written at once" in said
        assert "reconciliation audit" in said
        one = flat(cli.invoke(app, ["estimate", "--duration", "3h"]).output)
        assert "workers 1: arcs written in order" in one
