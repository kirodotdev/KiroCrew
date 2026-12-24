"""The server's sealed-secret store: round trip, context binding, key sources."""

from __future__ import annotations

import base64
import os
import stat

import pytest

from kiro_crew.kirocrew_server.secret_box import (
    KEY_DIR,
    KEY_ENV,
    KEY_FILE,
    SecretBox,
    SecretBoxError,
    hint,
)


def test_round_trip_and_key_file_is_reused(tmp_path):
    box = SecretBox.for_home(tmp_path, environ={})
    sealed = box.seal("kiro-api-key-value", "member-kiro-key:m-1")
    assert "kiro-api-key-value" not in sealed
    again = SecretBox.for_home(tmp_path, environ={})
    assert again.open(sealed, "member-kiro-key:m-1") == "kiro-api-key-value"
    key_path = tmp_path / KEY_DIR / KEY_FILE
    assert len(key_path.read_bytes()) == 32
    if os.name == "posix":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


def test_context_binds_the_value(tmp_path):
    box = SecretBox.for_home(tmp_path, environ={})
    sealed = box.seal("secret", "member-kiro-key:m-1")
    with pytest.raises(SecretBoxError):
        box.open(sealed, "member-kiro-key:m-2")


def test_another_key_does_not_open(tmp_path):
    sealed = SecretBox.for_home(tmp_path / "a", environ={}).seal("secret", "c")
    with pytest.raises(SecretBoxError) as info:
        SecretBox.for_home(tmp_path / "b", environ={}).open(sealed, "c")
    assert "secret" not in str(info.value).replace("this server's key", "")


def test_env_reference_key_wins_over_the_file(tmp_path, monkeypatch):
    key = base64.b64encode(bytes(range(32))).decode()
    monkeypatch.setenv("PCS_TEST_BOX_KEY", key)
    box = SecretBox.for_home(tmp_path, environ={KEY_ENV: "env:PCS_TEST_BOX_KEY"})
    sealed = box.seal("v", "c")
    assert SecretBox(bytes(range(32))).open(sealed, "c") == "v"
    assert not (tmp_path / KEY_DIR / KEY_FILE).exists()


@pytest.mark.parametrize("value", ["", "x" * 16385])
def test_refuses_empty_and_oversized(tmp_path, value):
    with pytest.raises(SecretBoxError):
        SecretBox.for_home(tmp_path, environ={}).seal(value, "c")


@pytest.mark.parametrize("sealed", ["", "v2.abc", "v1.!!!", "v1." + "A" * 8])
def test_garbage_does_not_open(tmp_path, sealed):
    with pytest.raises(SecretBoxError):
        SecretBox.for_home(tmp_path, environ={}).open(sealed, "c")


def test_hint_shows_at_most_four_characters():
    assert hint("abcdefghijklmnop") == "…mnop"
    assert hint("short") == "…"
