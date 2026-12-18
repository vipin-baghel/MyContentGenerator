"""An alias and the key it stands for agree when their values mean the same.

`story: {target_duration_s: 7200, duration: 2h}` was refused as disagreeing
("7200 against '2h'"): the two spellings were compared as written. They are
compared as the setting reads them now, and a real disagreement is still
refused.
"""

from __future__ import annotations

import pytest

from mnp_core.infra.errors import ConfigError
from mnp_story.config import load_config


def _preset(tmp_path, body: str):
    path = tmp_path / "preset.yaml"
    path.write_text(body, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "body",
    [
        "story:\n  target_duration_s: 7200\n  duration: 2h\n",
        "story:\n  target_duration_s: 2h\n  duration: 120m\n",
        "story:\n  target_duration_s: '7200'\n  duration: 7200\n",
    ],
)
def test_the_same_duration_twice_is_accepted(tmp_path, body) -> None:
    settings = load_config(_preset(tmp_path, body))
    assert settings.get("story", "duration") is not None


def test_a_real_disagreement_is_still_refused(tmp_path) -> None:
    with pytest.raises(ConfigError, match="disagree"):
        load_config(_preset(tmp_path, "story:\n  target_duration_s: 7200\n  duration: 3h\n"))


def test_the_boolean_alias_still_compares_as_written(tmp_path) -> None:
    load_config(_preset(tmp_path, "originality:\n  premise_audit: false\n  audit: false\n"))
    with pytest.raises(ConfigError, match="disagree"):
        load_config(_preset(tmp_path, "originality:\n  premise_audit: false\n  audit: true\n"))
