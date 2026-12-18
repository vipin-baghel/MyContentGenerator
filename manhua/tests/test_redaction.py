"""Secret redaction. PRD 3.1, 10.6, 14.1 ("secret redaction"), NFR4.

The filter learns secrets by value, because a key reaches a log by being
interpolated into a message or echoed back by a provider, and neither
mentions the variable it came from.
"""

from __future__ import annotations

import io
import json
import logging

import pytest

from mnp_core.infra.logs import JsonFormatter, enable_events
from mnp_core.infra.redaction import (
    MARKER,
    RedactingFilter,
    Redactor,
    is_secret_name,
    secret_values,
)

KEY = "sk-ant-api03-FAKEFAKEFAKEFAKEFAKE0123"


class TestWhatCountsAsASecret:
    @pytest.mark.parametrize(
        "name",
        [
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "ELEVENLABS_API_KEY",
            "ELEVENLABS_VOICE_ID",
            "IMAGE_API_KEY",
            # The image providers' keys: fal.ai's ends in no secret suffix.
            "FAL_KEY",
            "REPLICATE_API_TOKEN",
            "MNP_WEB_AUTH_PASSWORD",
            "GITHUB_TOKEN",
            "CLAUDE_CODE_OAUTH_TOKEN",
            "SOME_SERVICE_SECRET",
            "AWS_SECRET_ACCESS_KEY",
            "db_password",
            # Credentials mnp-web passes to `claude` (programs.py) that no
            # older suffix caught: a leak in a child's stderr reached the
            # browser as written.
            "AWS_BEARER_TOKEN_BEDROCK",
            "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
            "ANTHROPIC_CUSTOM_HEADERS",
            "ANTHROPIC_AUTH_TOKEN",
            "AWS_SESSION_TOKEN",
        ],
    )
    def test_secret_names(self, name: str) -> None:
        assert is_secret_name(name)

    def test_a_header_block_is_redacted_header_by_header(self) -> None:
        """An error echoes one header's value, not the whole block."""
        headers = "Authorization: Bearer abc123def456ghi\nX-Team: nightshift-ops"
        redactor = Redactor.from_env({"ANTHROPIC_CUSTOM_HEADERS": headers})
        assert redactor.redact("sent Bearer abc123def456ghi") == f"sent {MARKER}"
        assert "nightshift-ops" not in redactor.redact("team nightshift-ops refused")

    @pytest.mark.parametrize(
        "name",
        ["LOG_LEVEL", "FFMPEG_BINARY", "COMFYUI_BASE_URL", "PATH", "MAX_THINKING_TOKENS"],
    )
    def test_settings_are_not_secrets(self, name: str) -> None:
        assert not is_secret_name(name)

    def test_values_are_collected_by_name_and_short_ones_ignored(self) -> None:
        found = secret_values(
            {
                "ANTHROPIC_API_KEY": KEY,
                "MNP_WEB_AUTH_PASSWORD": "hunter22",
                "EMPTY_TOKEN": "",
                "TINY_TOKEN": "abc",
                "LOG_LEVEL": "INFO",
            }
        )
        assert found == [KEY, "hunter22"]


#: A megabyte of each: the shapes that make a regex backtrack.
_LONG_TOKENS = {
    "letters": lambda: "a" * 1_000_000,
    "dotted": lambda: "a." * 500_000,
    "schemes": lambda: "a://" * 250_000,
    "user": lambda: "x://" + "b" * 1_000_000,
    "password": lambda: "x://u:" + "p" * 1_000_000,
    "scheme-chars": lambda: "ab1+-" * 200_000,
}


class TestRedactor:
    def test_every_occurrence_is_replaced(self) -> None:
        r = Redactor(["hunter22"])
        assert r.redact("a hunter22 b hunter22") == f"a {MARKER} b {MARKER}"

    def test_the_json_escaped_form_is_caught_too(self) -> None:
        """A secret with a quote or backslash appears escaped in a JSON line."""
        secret = 'pa"ss\\word99'
        line = json.dumps({"message": f"bad credential {secret}"})
        assert secret not in json.loads(Redactor([secret]).redact(line))["message"]
        assert MARKER in Redactor([secret]).redact(line)

    def test_a_key_shape_is_caught_without_the_environment(self) -> None:
        assert Redactor().redact(f"x-api-key: {KEY}") == f"x-api-key: {MARKER}"

    def test_a_url_password_is_caught_and_the_user_kept(self) -> None:
        out = Redactor().redact("connecting to http://operator:s3cretpw@127.0.0.1:8188/")
        assert out == f"connecting to http://operator:{MARKER}@127.0.0.1:8188/"

    @pytest.mark.parametrize(
        "text",
        [
            "foo_https://u:pw123@h",
            "xhttps://u:pw123@h",
            "db=postgres://admin:pw123@db:5432/x",
            "see (ftp://a:pw123@c)",
        ],
    )
    def test_a_url_password_anywhere_in_a_token(self, text: str) -> None:
        out = Redactor().redact(text)
        assert "pw123" not in out and MARKER in out

    @pytest.mark.parametrize("shape", sorted(_LONG_TOKENS))
    def test_a_long_unbroken_token_takes_linear_time(self, shape: str) -> None:
        """Every value a page prints goes through `redact`. The URL pattern
        was quadratic in a run of letters: 40,000 characters took 1.3 s, and
        the megabyte a refused save echoed back held a worker for about
        fourteen minutes. A megabyte now takes well under a second."""
        import time

        token = _LONG_TOKENS[shape]()
        redactor = Redactor(["hunter22", "correct-horse-battery"])
        started = time.perf_counter()
        redactor.redact(token)
        assert time.perf_counter() - started < 1.0

    def test_ordinary_text_is_untouched(self) -> None:
        text = "a risk-averse desk-lamp maker sk-short at 127.0.0.1:8080 INFO"
        assert Redactor(["hunter22"]).redact(text) == text

    def test_short_values_are_never_redacted(self) -> None:
        assert Redactor(["abc"]).redact("abc abc") == "abc abc"

    def test_nested_values(self) -> None:
        r = Redactor(["hunter22"])
        assert r.redact_obj({"a": ["hunter22", 3, {"b": "x hunter22"}], "n": None}) == {
            "a": [MARKER, 3, {"b": f"x {MARKER}"}],
            "n": None,
        }


class TestFilter:
    def run(self, *, message: str, args=(), extra=None, exc_info=None) -> str:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        handler.addFilter(RedactingFilter(Redactor([KEY, "hunter22"])))
        logger = logging.getLogger("test.redaction")
        logger.propagate = False
        logger.handlers = [handler]
        try:
            logger.warning(message, *args, extra=extra or {}, exc_info=exc_info)
        finally:
            logger.handlers = []
        return stream.getvalue()

    def test_message_and_args(self) -> None:
        out = self.run(message="auth failed with %s", args=("hunter22",))
        assert "hunter22" not in out and MARKER in out

    def test_extra_fields(self) -> None:
        out = self.run(message="provider said", extra={"response": {"key": KEY}})
        assert KEY not in out
        assert json.loads(out)["response"] == {"key": MARKER}

    def test_tracebacks(self) -> None:
        try:
            raise RuntimeError(f"bad key {KEY}")
        except RuntimeError as exc:
            out = self.run(message="boom", exc_info=exc)
        assert KEY not in out
        assert "RuntimeError" in json.loads(out)["error"]

    def test_a_plain_formatter_still_prints_the_cleaned_traceback(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(RedactingFilter(Redactor([KEY])))
        logger = logging.getLogger("test.redaction.plain")
        logger.propagate, logger.handlers = False, [handler]
        try:
            try:
                raise ValueError(KEY)
            except ValueError:
                logger.exception("failed")
        finally:
            logger.handlers = []
        assert KEY not in stream.getvalue()
        assert "ValueError" in stream.getvalue()


class TestTheCLIInstallsIt:
    """PRD 10.6: the filter is on every record mnp-story writes."""

    def test_a_secret_in_the_environment_never_reaches_stderr(self, monkeypatch, capsys):
        from mnp_story.cli import _setup_logging

        monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key-but-long-enough")
        try:
            _setup_logging("WARNING", as_json=True)
            logging.getLogger("mnp_story.providers").warning(
                "provider rejected not-a-real-key-but-long-enough"
            )
            err = capsys.readouterr().err
        finally:
            enable_events(False)
            logging.basicConfig(force=True, handlers=[logging.NullHandler()])
        assert "not-a-real-key-but-long-enough" not in err
        assert MARKER in err
