"""Shared fixtures. Every test is offline: no LLM CLI, no ComfyUI, no GPU."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mcg_core.config import Config, parse_config
from mcg_core.models.results import LLMResult, Usage


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Each test runs in an empty folder, so no `config/mcg.yaml`, history or
    batch from the repository is picked up."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MCG_LOCAL_AI_DIR", raising=False)
    return tmp_path


@pytest.fixture
def config() -> Config:
    return parse_config({})


class FakeProvider:
    """An `LLMProvider` that replays canned replies, one per call, and
    records every request."""

    name = "fake"

    def __init__(self, replies: list[dict] | None = None, by_label=None) -> None:
        self.replies = list(replies or [])
        self.by_label = by_label
        self.requests: list[dict] = []

    def complete_json(self, *, system, user, schema, model, **_):
        self.requests.append({"system": system, "user": user, "schema": schema, "model": model})
        if self.by_label is not None:
            data = self.by_label(user)
        else:
            if not self.replies:
                raise AssertionError("FakeProvider ran out of replies")
            data = self.replies.pop(0)
        return LLMResult(data=data, usage=Usage(input_tokens=10, output_tokens=20, model=model))


@pytest.fixture
def fake_provider():
    return FakeProvider


def live() -> bool:
    return os.environ.get("RUN_LIVE_TESTS") == "1"
