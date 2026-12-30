"""The strict ``desktop_app_text`` scope: the text of the window a fast desktop run works in.

A yes given for what is heard near the Mac (``desktop_text``) was never a yes to what its
apps show, so neither scope stands for the other, and a record written before this one
existed reads as no.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT as ENDPOINT
from kiro_crew.decisions import consent, gate

POINT = "computer.task"


@pytest.fixture
def keystone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    return path


def _saved(**scopes: Any) -> dict:
    return consent.save_enabled(True, endpoint=ENDPOINT, **scopes)


def test_the_point_needs_its_own_scope() -> None:
    assert gate.POINT_SCOPE_KEYS[POINT] == "desktop_app_text"
    assert gate.POINT_SCOPE_KEYS["voice.addressed"] == "desktop_text"


@pytest.mark.parametrize("value", [None, False, "true", 1, [True]])
def test_only_a_literal_true_is_a_yes(keystone: Path, value: Any) -> None:
    keystone.write_text(
        json.dumps({"enabled": True, "endpoint": ENDPOINT, "desktop_app_text": value}),
        encoding="utf-8",
    )
    assert consent.consented_desktop_app_text() is False


def test_a_yes_to_what_is_heard_is_not_a_yes_to_the_window(keystone: Path) -> None:
    state = _saved(desktop_text=True)
    assert consent.consented_desktop_text(state) is True
    assert consent.consented_desktop_app_text(state) is False
    assert gate._scope_consented(POINT, state) is False
    assert gate._scope_consented("voice.addressed", state) is True


def test_a_yes_to_the_window_is_not_a_yes_to_what_is_heard(keystone: Path) -> None:
    state = _saved(desktop_app_text=True)
    assert gate._scope_consented(POINT, state) is True
    assert gate._scope_consented("voice.addressed", state) is False


def test_a_save_that_does_not_name_it_keeps_it_and_turning_off_clears_it(keystone: Path) -> None:
    _saved(desktop_app_text=True)
    kept = _saved(desktop_app_text=consent.KEEP_DESKTOP_APP_TEXT)
    assert consent.consented_desktop_app_text(kept) is True
    consent.save_enabled(False, endpoint=ENDPOINT)
    again = _saved(desktop_app_text=consent.KEEP_DESKTOP_APP_TEXT)
    assert consent.consented_desktop_app_text(again) is False


@pytest.mark.parametrize("bad", ["true", 1, None])
def test_a_save_takes_only_a_bool(keystone: Path, bad: Any) -> None:
    with pytest.raises(ValueError, match="desktop_app_text"):
        _saved(desktop_app_text=bad)


def _older_build_moves_it(path: Path, endpoint: str) -> None:
    """It keeps the keys it does not know, and writes every address it knows."""
    state = json.loads(path.read_text(encoding="utf-8"))
    state[consent.STATE_KEY_ENDPOINT] = state[consent.STATE_KEY_GRANTED_ENDPOINT] = endpoint
    path.write_text(json.dumps(state), encoding="utf-8")


def test_a_yes_stands_only_for_the_address_it_was_given_for(keystone: Path) -> None:
    other = "https://other.example/v1"
    assert consent.consented_desktop_app_text(_saved(desktop_app_text=True)) is True
    _older_build_moves_it(keystone, other)
    assert consent.consented_desktop_app_text() is False
    # Neither a save that keeps it nor the picker's transfer makes it one for the new address.
    kept = consent.save_enabled(
        True, endpoint=other, desktop_app_text=consent.KEEP_DESKTOP_APP_TEXT
    )
    assert consent.consented_desktop_app_text(kept) is False
    _saved(desktop_app_text=True)
    _older_build_moves_it(keystone, other)
    assert consent.rebind_if_enabled("http://127.0.0.1:8104/v1/systemone")
    assert consent.consented_desktop_app_text() is False
    # Back at the first address the old yes would match again. The card showed it as off.
    assert consent.rebind_if_enabled(ENDPOINT)
    assert consent.consented_desktop_app_text() is False


def test_the_pickers_own_transfer_takes_a_standing_yes_along(keystone: Path) -> None:
    _saved(desktop_app_text=True)
    assert consent.rebind_if_enabled("http://127.0.0.1:8104/v1/systemone")
    assert consent.consented_desktop_app_text() is True


def test_a_yes_without_an_address_is_none(keystone: Path) -> None:
    state = _saved(desktop_app_text=True)
    del state[consent.STATE_KEY_DESKTOP_APP_ENDPOINT]
    assert consent.consented_desktop_app_text(state) is False
