"""``ctx.chat_slots.revoke_trust``: an app takes auto-approval off its own slot, and only that.

An app that stops its worker (a paused crew, a disabled app) must make the worker's
session ask again before the next tool call runs, and reached
``chat_utils_slots.revoke_slot_trust`` by private name to do it (App Kit seam level 24).
What these tests pin is that the seam only ever removes: it clears the trust of the
app's own live slot and of the slots sharing its session, drops the session's cached
auto policy, grants nothing, touches no other session, and leaves a record of the
revoke under the app.

The real revoke runs against a fake registry; only the security event log is replaced.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused, ChatSlotSDK

APP = "slot-probe"
KEY = f"{APP}-crew-1"


class _Slot:
    def __init__(self, key: str = KEY, app: str | None = APP, *, trust: bool = True) -> None:
        self.key = key
        if app is not None:
            self._app = app
        self._trust = trust
        self._trust_reads = True
        self._trust_scope = "app:slot-probe:grant:w:autoapprove"
        self.linked_session_key = ""


class _Sessions:
    def __init__(self) -> None:
        self.policies: dict[str, str] = {}

    def set_approval_policy(self, key: str, policy: str) -> None:
        self.policies[key] = policy


class _State:
    def __init__(self, *slots: _Slot) -> None:
        self._slots = {slot.key: slot for slot in slots}
        self.sessions = _Sessions()

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)


class _Sel:
    def __init__(self, *, fail: bool = False) -> None:
        self.rows: list[dict[str, Any]] = []
        self.fail = fail

    def log_api_access(self, **row: Any) -> None:
        if self.fail:
            raise OSError("audit log unwritable")
        self.rows.append(row)


@pytest.fixture
def audit(monkeypatch):
    recorder = _Sel()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    monkeypatch.setattr("kiro_crew.dashboard.slot_ownership.sel", lambda: recorder)
    return recorder


def test_a_revoke_clears_the_slot_its_session_siblings_and_the_cached_policy(audit):
    slot = _Slot()
    alias = _Slot("alias", None)
    alias.linked_session_key = f"dashboard:{KEY}"
    bystander = _Slot("chat-2-2", None)
    state = _State(slot, alias, bystander)
    state.sessions.policies[f"dashboard:{KEY}"] = "auto"
    assert ChatSlotSDK(APP).revoke_trust(state, slot) is True
    assert (slot._trust, alias._trust, bystander._trust) == (False, False, True)
    assert state.sessions.policies == {f"dashboard:{KEY}": ""}
    assert audit.rows == [
        {
            "caller": f"app:{APP}",
            "operation": "mode_change:normal",
            "outcome": "disabled",
            "resources": KEY,
        }
    ]


def test_a_revoke_grants_nothing_and_leaves_read_trust_and_a_scoped_grant(audit):
    slot = _Slot()
    ChatSlotSDK(APP).revoke_trust(_State(slot), slot)
    assert slot._trust_reads is True
    assert slot._trust_scope == "app:slot-probe:grant:w:autoapprove"


def test_a_slot_without_trust_still_drops_the_cached_policy_and_records_nothing(audit):
    slot = _Slot(trust=False)
    state = _State(slot)
    state.sessions.policies[f"dashboard:{KEY}"] = "auto"
    assert ChatSlotSDK(APP).revoke_trust(state, slot) is False
    assert state.sessions.policies == {f"dashboard:{KEY}": ""}
    assert audit.rows == []


def test_a_failed_record_never_keeps_the_trust(monkeypatch):
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel(fail=True))
    slot = _Slot()
    assert ChatSlotSDK(APP).revoke_trust(_State(slot), slot) is True
    assert slot._trust is False


def test_a_slot_linked_to_a_session_it_does_not_own_is_refused_untouched(audit, monkeypatch):
    denials: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.audit_app_slot_denial",
        lambda app, op, name, reason: denials.append((app, op, name)),
    )
    slot = _Slot()
    slot.linked_session_key = "slack:1700000000.000100"
    state = _State(slot)
    state.sessions.policies["slack:1700000000.000100"] = "auto"
    with pytest.raises(ChatSlotRefused, match="may not control this session"):
        ChatSlotSDK(APP).revoke_trust(state, slot)
    assert slot._trust is True
    assert state.sessions.policies == {"slack:1700000000.000100": "auto"}
    assert denials == [(APP, "chat_mode", KEY)]


@pytest.mark.parametrize("owner", [None, "", f"{APP}-tools", "another"])
def test_a_slot_the_app_does_not_own_is_refused_untouched(audit, owner):
    slot = _Slot(app=owner)
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).revoke_trust(_State(slot), slot)
    assert slot._trust is True


def test_a_kept_slot_object_is_refused_once_another_slot_holds_its_key(audit):
    kept = _Slot()
    current = _Slot()
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).revoke_trust(_State(current), kept)
    assert (kept._trust, current._trust) == (True, True)
