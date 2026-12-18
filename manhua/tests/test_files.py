"""Replacing a bundle file while another process reads it. `mnp_core.infra.files`.

On Windows a file open for reading cannot be replaced, and `mnp-web` reads
bundles while `mnp-story` writes them. A writer that died on that would lose
the verdict of a paid run, so every bundle writer retries the move briefly.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from mnp_core.infra import files


def _flaky_replace(monkeypatch, failures: int) -> list[Path]:
    """`Path.replace` raising PermissionError `failures` times, then working."""
    real = Path.replace
    calls: list[Path] = []

    def replace(self, target):
        calls.append(Path(target))
        if len(calls) <= failures:
            raise PermissionError(13, "The process cannot access the file")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    return calls


def test_a_briefly_held_target_is_replaced(tmp_path, monkeypatch) -> None:
    source, target = tmp_path / "a.part", tmp_path / "a"
    source.write_text("new", encoding="utf-8")
    target.write_text("old", encoding="utf-8")
    calls = _flaky_replace(monkeypatch, failures=2)
    files.replace(source, target, wait_s=0)
    assert target.read_text(encoding="utf-8") == "new"
    assert len(calls) == 3


def test_a_target_that_stays_held_is_a_real_failure(tmp_path, monkeypatch) -> None:
    source, target = tmp_path / "a.part", tmp_path / "a"
    source.write_text("new", encoding="utf-8")
    calls = _flaky_replace(monkeypatch, failures=100)
    with pytest.raises(PermissionError):
        files.replace(source, target, attempts=3, wait_s=0)
    assert len(calls) == 3


@pytest.mark.parametrize(
    "writer",
    [
        "mnp_story.bundle:_write_text",
        "mnp_story.validate:_write_text",
        "mnp_core.models.bundle:_write_json",
        "mnp_story.cli:_write_json",
        "mnp_story.state:_write_atomic",
    ],
)
def test_every_bundle_writer_retries(tmp_path, monkeypatch, writer) -> None:
    import importlib

    module, name = writer.split(":")
    write = getattr(importlib.import_module(module), name)
    monkeypatch.setattr(files, "REPLACE_WAIT_S", 0)
    monkeypatch.setattr(files.time, "sleep", lambda _s: None)
    target = tmp_path / "bundle.json"
    target.write_text("{}", encoding="utf-8")
    calls = _flaky_replace(monkeypatch, failures=1)
    write(target, {"x": 1} if name == "_write_json" else '{"x": 1}')
    assert '"x": 1' in target.read_text(encoding="utf-8")
    assert len(calls) == 2


@pytest.mark.skipif(os.name != "nt", reason="the lock is Windows' behaviour")
def test_a_real_reader_on_windows(tmp_path) -> None:
    """The premise itself: a replace onto an open file fails on Windows, and
    the retry outlasts a reader that lets go."""
    source, target = tmp_path / "a.part", tmp_path / "a"
    target.write_text("old", encoding="utf-8")
    source.write_text("new", encoding="utf-8")
    reader = target.open(encoding="utf-8")
    with pytest.raises(PermissionError):
        source.replace(target)
    threading.Timer(0.15, reader.close).start()
    files.replace(source, target)
    assert target.read_text(encoding="utf-8") == "new"


# -- a link at a guessable name is never written through ------------------------------

WRITERS = [
    "mnp_story.bundle:_write_text",
    "mnp_story.validate:_write_text",
    "mnp_core.models.bundle:_write_json",
    "mnp_story.cli:_write_json",
    "mnp_story.state:_write_atomic",
    "mnp_core.infra.files:write_text",
]


def _writer(spec: str):
    import importlib

    module, name = spec.split(":")
    write = getattr(importlib.import_module(module), name)
    return (
        (lambda t: write(t, {"x": 1}))
        if name == "_write_json"
        else (lambda t: write(t, '{"x": 1}'))
    )


def _plant(kind: str, link: Path, victim: Path) -> None:
    try:
        if kind == "symlink":
            os.symlink(victim, link)
        else:
            os.link(victim, link)
    except (OSError, NotImplementedError):
        pytest.skip(f"cannot create a {kind} here")


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
@pytest.mark.parametrize("writer", WRITERS)
def test_a_planted_part_file_is_never_written_through(tmp_path, writer, kind) -> None:
    """A bundle arrives as a tar or a git checkout, which keep links. A
    `script.json.part` linking to a file outside the stories root was written
    through by the first save — the operator's file overwritten with the
    script — and the rename left `script.json` itself a link to it. A hard
    link needs no privilege on Windows, and nothing that resolves paths can
    see one. The temporary file is created under a random name instead."""
    victim = tmp_path / "outside" / "victim.txt"
    victim.parent.mkdir()
    victim.write_text("the operator's own file", encoding="utf-8")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    target = bundle / "script.json"
    target.write_text("{}", encoding="utf-8")
    _plant(kind, bundle / "script.json.part", victim)

    _writer(writer)(target)

    assert victim.read_text(encoding="utf-8") == "the operator's own file"
    assert '"x": 1' in target.read_text(encoding="utf-8")
    assert not target.is_symlink()
    assert not os.path.samefile(target, victim)
    # Nothing else is left beside it: the planted link, and the target.
    assert sorted(p.name for p in bundle.iterdir()) == ["script.json", "script.json.part"]


def test_the_bytes_are_what_write_text_writes(tmp_path) -> None:
    """Text mode as `Path.write_text` opens it, so a bundle written through
    the temporary file is byte for byte what every writer wrote before."""
    text = 'a\n"b" — c\n'
    files.write_text(tmp_path / "new", text)
    (tmp_path / "old").write_text(text, encoding="utf-8")
    assert (tmp_path / "new").read_bytes() == (tmp_path / "old").read_bytes()


def test_a_failed_write_leaves_no_temporary_file(tmp_path, monkeypatch) -> None:
    target = tmp_path / "script.json"
    target.write_text("old", encoding="utf-8")
    _flaky_replace(monkeypatch, failures=100)
    monkeypatch.setattr(files.time, "sleep", lambda _s: None)
    with pytest.raises(PermissionError):
        files.write_text(target, "new")
    assert target.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["script.json"]
