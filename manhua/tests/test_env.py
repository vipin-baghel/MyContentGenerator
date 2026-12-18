"""`.env` loading. PRD section 3.1.

The PRD puts `.env` between the real environment and the package defaults, and
the Anthropic provider's own "not set" error tells the operator to put the key
there. Nothing was reading it, so that instruction pointed at a file with no
effect — the same shape of bug as an error message naming a flag that does not
exist.
"""

from __future__ import annotations

import pytest

from mnp_core.infra.env import find_env_file, load_env


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    def write(text: str, *, at=None):
        target = (at or tmp_path) / ".env"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        return target

    return write


class TestFinding:
    def test_no_file_is_not_an_error(self, tmp_path, monkeypatch) -> None:
        """Most runs need no keys: the default backend has none."""
        monkeypatch.chdir(tmp_path)
        assert find_env_file() is None
        assert load_env() == {}

    def test_found_in_the_working_directory(self, env_file, tmp_path) -> None:
        env_file("ANTHROPIC_API_KEY=abc")
        assert find_env_file() == tmp_path / ".env"

    def test_found_in_a_parent(self, env_file, tmp_path, monkeypatch) -> None:
        """Run from a package directory, keys live at the repository root."""
        env_file("ANTHROPIC_API_KEY=abc")
        deep = tmp_path / "packages" / "mnp-story"
        deep.mkdir(parents=True)
        monkeypatch.chdir(deep)
        assert find_env_file() == tmp_path / ".env"


class TestPrecedence:
    def test_a_real_environment_variable_wins(self, env_file, monkeypatch) -> None:
        """`.env` is a workstation convenience, not an override.

        A CI job or a shell export said something deliberately; a file found by
        walking up the tree must not quietly countermand it.
        """
        monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-shell")
        env_file("ANTHROPIC_API_KEY=from-the-file")
        assert load_env() == {}, "nothing was introduced"
        import os

        assert os.environ["ANTHROPIC_API_KEY"] == "from-the-shell"

    def test_an_unset_variable_is_filled(self, env_file, monkeypatch) -> None:
        monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
        env_file("ELEVENLABS_API_KEY=from-the-file")
        assert load_env() == {"ELEVENLABS_API_KEY": "from-the-file"}


class TestParsing:
    def _load(self, env_file, text: str, monkeypatch) -> dict:
        for key in ("A", "B", "QUOTED", "EMPTY", "URL"):
            monkeypatch.delenv(key, raising=False)
        env_file(text)
        return load_env()

    def test_comments_and_blanks_are_skipped(self, env_file, monkeypatch) -> None:
        text = "# a comment\n\nA=1\n   \n# another\nB=2\n"
        assert self._load(env_file, text, monkeypatch) == {"A": "1", "B": "2"}

    def test_quotes_are_stripped(self, env_file, monkeypatch) -> None:
        text = 'QUOTED="has spaces"\n'
        assert self._load(env_file, text, monkeypatch)["QUOTED"] == "has spaces"

    def test_an_export_prefix_is_tolerated(self, env_file, monkeypatch) -> None:
        """Copied straight out of a shell profile, which people do."""
        assert self._load(env_file, "export A=1\n", monkeypatch) == {"A": "1"}

    def test_an_empty_value_is_kept(self, env_file, monkeypatch) -> None:
        """The PRD's template ships every key present and blank."""
        assert self._load(env_file, "EMPTY=\n", monkeypatch) == {"EMPTY": ""}

    def test_a_value_containing_equals_survives(self, env_file, monkeypatch) -> None:
        text = "URL=http://host:8188/?a=b\n"
        assert self._load(env_file, text, monkeypatch)["URL"] == "http://host:8188/?a=b"

    def test_a_malformed_line_is_warned_about_not_dropped_silently(
        self, env_file, monkeypatch, caplog
    ) -> None:
        """Silently skipping a line that looks fine to a human is the failure."""
        with caplog.at_level("WARNING"):
            loaded = self._load(env_file, "A=1\nthis line has no equals\nB=2\n", monkeypatch)
        assert loaded == {"A": "1", "B": "2"}
        assert "no '='" in caplog.text


def test_secrets_are_never_logged(env_file, monkeypatch, caplog) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with caplog.at_level("DEBUG"):
        env_file("ANTHROPIC_API_KEY=sk-super-secret-value\n")
        load_env()
    assert "sk-super-secret-value" not in caplog.text
    assert "ANTHROPIC_API_KEY" in caplog.text, "the name is safe and useful"
