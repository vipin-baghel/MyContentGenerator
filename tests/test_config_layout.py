from __future__ import annotations

from pathlib import Path

import pytest

from mcg_core import layout
from mcg_core.config import (
    comfyui_dir,
    kokoro_dir,
    load_config,
    parse_config,
    with_overrides,
)
from mcg_core.infra.errors import ConfigError
from mcg_core.styles import load_styles, spread


def test_defaults_are_valid_and_point_at_c_ai(config):
    assert config.llm.provider == "claude_cli"
    assert config.tts.voice == "am_michael"
    assert config.reel.max_s == 59
    assert comfyui_dir(config) == Path(r"C:\AI") / "comfyui" / "ComfyUI_windows_portable"
    assert kokoro_dir(config) == Path(r"C:\AI") / "kokoro"


def test_local_ai_dir_from_environment(monkeypatch):
    monkeypatch.setenv("MCG_LOCAL_AI_DIR", r"D:\Models")
    assert kokoro_dir(parse_config({})) == Path(r"D:\Models") / "kokoro"


def test_unknown_key_is_refused_with_a_suggestion():
    with pytest.raises(ConfigError, match=r"did you mean 'tts\.voice'"):
        parse_config({"tts": {"voise": "x"}})


def test_quoted_number_is_refused_not_coerced():
    with pytest.raises(ConfigError, match=r"content\.candidates"):
        parse_config({"content": {"candidates": "12"}})


def test_reel_of_a_minute_or_more_is_refused():
    with pytest.raises(ConfigError):
        parse_config({"reel": {"max_s": 60}})
    with pytest.raises(ConfigError):
        parse_config({"content": {"reel": {"target_s": 58}}})


def test_flag_override_is_held_to_the_same_ranges(config):
    assert with_overrides(config, {"content.reel.target_s": 30}).content.reel.target_s == 30
    with pytest.raises(ConfigError):
        with_overrides(config, {"content.reel.target_s": 90})


def test_load_config_finds_config_mcg_yaml(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "mcg.yaml").write_text(
        "brand:\n  handle: '@me'\npost:\n  size: [1080, 1080]\n"
    )
    config = load_config()
    assert config.brand.handle == "@me"
    assert config.post.size == (1080, 1080)


def test_packaged_styles_load():
    styles = load_styles()
    assert {"stoic_marble", "dark_gym", "abstract_gradient"} <= set(styles)
    assert styles["stoic_marble"].render_prompt("a statue.").startswith("a statue, classical")


def test_user_style_overrides_packaged(tmp_path):
    folder = tmp_path / "config" / "styles"
    folder.mkdir(parents=True)
    (folder / "dark_gym.yaml").write_text("id: dark_gym\nlabel: Mine\nmoods: [x]\n")
    assert load_styles()["dark_gym"].label == "Mine"


def test_spread_uses_every_preset_before_repeating():
    picks = spread(5, ["a", "b", "c"], preferred=["b", "b", None, None, None])
    assert picks == ["b", "a", "c", "a", "b"]


def test_spread_offers_recent_presets_last():
    assert spread(2, ["a", "b", "c"], recent=["a"]) == ["b", "c"]


def test_fit_text_wraps_balanced_and_shrinks(config):
    font = layout.font_path(config, "quote")
    fitted = layout.fit_text(
        "Discipline is choosing what you want most over what you want now.",
        font,
        888,
        800,
        max_px=96,
        min_px=44,
    )
    assert fitted is not None
    assert (
        " ".join(fitted.lines)
        == "Discipline is choosing what you want most over what you want now."
    )
    assert fitted.width <= 888 and fitted.height <= 800
    assert len(fitted.lines[-1].split()) >= 2  # no widow


def test_fit_text_gives_up_below_minimum(config):
    font = layout.font_path(config, "quote")
    long = "word " * 200
    assert layout.fit_text(long, font, 400, 300, max_px=60, min_px=40) is None


def test_reel_text_box_sits_inside_the_safe_zone(config):
    box = layout.reel_text_box(config)
    z = config.reel.safe_zone
    assert box.x >= z.left and box.x + box.w <= 1080 - z.right
    assert box.y >= z.top and box.y + box.h <= 1920 - z.bottom


def test_post_text_box_sits_inside_the_central_square(config):
    box = layout.post_text_box((1080, 1350))
    assert box.y >= (1350 - 1080) // 2
    assert box.y + box.h <= (1350 + 1080) // 2
