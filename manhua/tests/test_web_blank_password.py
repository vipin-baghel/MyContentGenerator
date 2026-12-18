"""A password of only whitespace is not a password. PRD 3.5, 12.6.

`MNP_WEB_AUTH_PASSWORD=" "` counted as authentication, so a non-loopback bind
started behind a credential of one space. It is refused at startup, on any
host, by name; an empty value is still simply unset.
"""

from __future__ import annotations

import os

import pytest

from mnp_core.infra.errors import ConfigError
from mnp_web.app import create_app
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


@pytest.mark.parametrize("blank", [" ", "   ", "\t", " \n "])
def test_a_whitespace_password_does_not_open_a_public_bind(blank, tmp_path, monkeypatch):
    monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", blank)
    settings = load_settings(host="0.0.0.0", stories_root=tmp_path)
    assert not settings.auth_enabled
    with pytest.raises(ConfigError, match="nothing but whitespace"):
        settings.check()
    with pytest.raises(ConfigError, match="nothing but whitespace"):
        create_app(settings)


def test_nor_is_it_quietly_ignored_on_loopback(tmp_path, monkeypatch):
    monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", "  ")
    with pytest.raises(ConfigError, match="nothing but whitespace"):
        load_settings(stories_root=tmp_path).check()


def test_an_empty_password_is_still_unset(tmp_path, monkeypatch):
    monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", "")
    load_settings(stories_root=tmp_path).check()  # loopback: allowed
    with pytest.raises(ConfigError, match="without authentication"):
        load_settings(host="192.168.1.20", stories_root=tmp_path).check()


def test_a_password_with_spaces_in_it_is_a_password(tmp_path, monkeypatch):
    monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", " correct horse ")
    settings = load_settings(host="0.0.0.0", stories_root=tmp_path)
    settings.check()
    assert settings.auth_enabled
