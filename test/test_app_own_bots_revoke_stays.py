"""A grant the owner revoked comes back only when the App is turned on.

Approving a permission on an App that is already on runs the same enable as turning it on.
It never makes a grant, and says so where what was approved needs one.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from test_app_own_bots_unattended_consent import _isolated_home  # noqa: F401 - autouse fixture
from test_app_own_bots_unattended_consent import (
    APP,
    BOTS,
    CHATS,
    _approved_before_the_range_existed,
    _install,
    _source,
)

from kiro_crew.apps import crew_api_grant, manager
from kiro_crew.dashboard import crew_api_unattended as cu
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed

_OTHER: dict[str, Any] = {"agentTools": []}
_ENTRY: dict[str, Any] = {"crewApi": [BOTS]}


def _grants() -> list[tuple[str, str]]:
    return [
        (g["grant_id"], g["status"])
        for g in la.gateway_local_authorization().grants()
        if g["status"] != "revoked"
    ]


@pytest.mark.parametrize(
    ("app_on", "consent", "made"),
    [
        (True, None, True),  # the owner presses enable again
        (True, _OTHER, False),  # approves an agent tool
        (True, {"events": []}, False),  # approves another family
        (True, {}, False),
        (True, _ENTRY, False),  # approves the Bots' own entry
        (False, None, True),  # turns the App on
        (False, _OTHER, True),
    ],
)
def test_after_a_revoke(tmp_path, app_on, consent, made) -> None:
    _install(tmp_path)
    if consent == _ENTRY:
        _approved_before_the_range_existed()
    if not app_on:
        assert manager.disable_app(APP).ok
    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    assert la.gateway_local_authorization().revoke_grant(grant_id, caller="owner")

    done = manager.enable_app(APP, grants_consent=consent)

    assert bool(_grants()) is made
    assert done.ok, done.error
    # Only a consent naming a Crew API entry waits for the grant.
    waits = not made and consent == _ENTRY
    assert done.notice == ("approval_not_in_effect" if waits else "")
    if waits:
        assert "Turn the app off and on again in Library." in done.warnings[-1]
        # Turning it on brings all of these back, so each is named.
        assert f"all of these: responses:write, {CHATS}, {BOTS}." in done.warnings[-1]


@pytest.mark.parametrize("consent", [None, _OTHER, _ENTRY])
def test_a_pause_outlives_every_approval(tmp_path, consent) -> None:
    _install(tmp_path)
    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    assert la.gateway_local_authorization().update(grant_id, pause=True, bots=None, caller="owner")
    paused = _grants()

    done = manager.enable_app(APP, grants_consent=consent)

    assert done.ok, done.error
    assert _grants() == paused == [(grant_id, "paused")]


def test_only_enabling_again_brings_the_revoked_access_back(tmp_path) -> None:
    _install(tmp_path)
    _approved_before_the_range_existed()
    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    assert la.gateway_local_authorization().revoke_grant(grant_id, caller="owner")
    assert manager.enable_app(APP, grants_consent=_ENTRY).notice == "approval_not_in_effect"
    assert _grants() == []

    assert manager.disable_app(APP).ok
    assert manager.enable_app(APP).ok

    (grant,) = [g for g in la.gateway_local_authorization().grants() if g["status"] != "revoked"]
    assert grant["scopes"] == ["responses:write"]
    row = manager.get_app(APP)
    assert row is not None
    # The App's page lists all that came back.
    assert row["crewApiGrant"] == {"approved": ["responses:write", CHATS, BOTS], "staged": []}


def test_an_update_that_drops_and_adds_a_scope_gives_nothing_back(tmp_path) -> None:
    tool = "turns.unattended:execute_bash"
    _install(tmp_path, chats=(tool,), members=False)
    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    assert la.gateway_local_authorization().revoke_grant(grant_id, caller="owner")
    for version, scopes in (("1.1.0", ()), ("1.2.0", ("responses:write",))):
        done = manager.update_app(
            _source(tmp_path, version, scopes=scopes, chats=(tool,), members=False)
        )
        assert done.ok, done.error

    done = manager.enable_app(APP, grants_consent={"crewApi": ["responses:write"]})

    # No grant, so nothing of the App's runs unasked.
    assert _grants() == []
    assert done.notice == "approval_not_in_effect"
    assert done.approval_held == done.warnings[-1]

    assert manager.disable_app(APP).ok
    assert manager.enable_app(APP).ok
    ((grant_id, _status),) = _grants()
    event = SimpleNamespace(mcp_identity_trusted=True, tool_name="execute_bash", mcp_server_name="")
    assert cu.listed_call(grant_id, event) is not None


def test_an_approval_that_cannot_be_read_back_advises_nothing(tmp_path, monkeypatch) -> None:
    _install(tmp_path)
    _approved_before_the_range_existed()
    grant_id = crew_api_grant.installed_grant_id(APP)
    assert grant_id is not None
    assert la.gateway_local_authorization().revoke_grant(grant_id, caller="owner")
    monkeypatch.setattr(crew_api_grant, "_approved_now", lambda _name: None)

    done = manager.enable_app(APP, grants_consent=_ENTRY)

    assert done.notice == "approval_not_in_effect"
    assert done.warnings[-1].endswith("They are not in effect.")


_TOOL: dict[str, Any] = {"agentTools": []}
_UPDATE_BUSY = "They may not all be in effect yet."
_NAMED = "Turn the app off and on again in Library."


@pytest.mark.parametrize(
    ("app_on", "grant", "consent", "busy", "said"),
    [
        (True, "there", _ENTRY, False, ""),
        (True, "there", _ENTRY, True, _UPDATE_BUSY),
        (True, "there", _TOOL, True, ""),
        (True, "revoked", _ENTRY, False, _NAMED),
        (True, "revoked", _ENTRY, True, _NAMED),
        (True, "revoked", _TOOL, True, ""),
        (False, "revoked", _ENTRY, False, ""),
        (False, "revoked", _ENTRY, True, "The app is still off."),
    ],
)
def test_who_is_told_what(tmp_path, monkeypatch, app_on, grant, consent, busy, said) -> None:
    _install(tmp_path)
    _approved_before_the_range_existed()
    if not app_on:
        assert manager.disable_app(APP).ok
    if grant == "revoked":
        grant_id = crew_api_grant.installed_grant_id(APP)
        assert grant_id is not None
        assert la.gateway_local_authorization().revoke_grant(grant_id, caller="owner")
    if busy:
        monkeypatch.setattr(installed, "turn_on", Mock(side_effect=la.RecordBusy("busy")))

    done = manager.enable_app(APP, grants_consent=consent)

    heard = " ".join([done.error, *done.warnings])
    if said:
        assert said in heard
    else:
        assert done.ok, done.error
        assert "off and on" not in heard and "still off" not in heard
