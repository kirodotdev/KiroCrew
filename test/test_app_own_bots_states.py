"""Every state of the owner's approval for an App's own Bots, in one table.

``test/fixtures/app_own_bots_states.json`` lists the App row of each: whether the approvals
could be read, whether the Bots' part was never approved or approved, and whether an update
since added a tool. This file pins that the gateway sends those rows and
what each press stores; ``website/src/test/ownBotsStates.test.tsx`` reads the same table and
pins what the page lists, which buttons work and what they send.

Two rules hold in every cell. A tool is listed exactly when it runs unasked. While the
approvals cannot be read nothing is offered, and nothing changes. An approval's audit row says "partial" exactly while
the page still shows something waiting."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_app_own_bots_unattended_consent import (  # noqa: F401 - the fixture is autouse
    _OWNER,
    APP,
    BOTS,
    CHATS,
    _approved_before_the_range_existed,
    _install,
    _isolated_home,
    _post,
    _row,
    _source,
)

from kiro_crew.apps import crew_api_grant, manager, permissions_waiting_note, protected_app_state
from kiro_crew.apps.permissions_waiting_note import waiting_permissions
from kiro_crew.dashboard import crew_api_unattended as cu
from kiro_crew.dashboard import local_authorization as la

TABLE = json.loads(
    (Path(__file__).parent / "fixtures" / "app_own_bots_states.json").read_text(encoding="utf-8")
)
CASES = TABLE["cases"]
NEW_CHATS = CHATS.replace("fs_read", "fs_write")


def _id(case: dict[str, Any]) -> str:
    return f"{case['read']}-{case['bots_part']}-{case['new_tool']}"


def _reach(tmp_path: Path, case: dict[str, Any]) -> None:
    """Bring the App to *case* the way an owner does, with every record readable."""
    _install(tmp_path)
    if case["bots_part"] == "never":
        _approved_before_the_range_existed()
    if case["new_tool"] != "none":
        assert manager.update_app(_source(tmp_path, "2.0.0", chats=(CHATS, NEW_CHATS))).ok
    if case["new_tool"] == "chats_only":
        assert manager.enable_app(APP, grants_consent={"crewApi": [NEW_CHATS]}).ok


def _break(broken: pytest.MonkeyPatch, case: dict[str, Any]) -> None:
    def _unreadable(*_a: Any, **_kw: Any) -> Any:
        raise OSError("busy")

    if case["read"] == "approvals_unreadable":
        broken.setattr(protected_app_state, "read_grants_text", _unreadable)


_ALL_ENTRIES = permissions_waiting_note.waiting_entries


def _crew_api_only(*args: Any) -> dict[str, list[str]]:
    return {f: e for f, e in _ALL_ENTRIES(*args).items() if f == "crewApi"}


def test_the_table_has_every_combination() -> None:
    seen = {(c["read"], c["bots_part"], c["new_tool"]) for c in CASES}
    assert len(seen) == len(CASES) == 2 * 2 * 3


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_the_row_offers_only_what_the_owner_had_approved(tmp_path, monkeypatch, case) -> None:
    _reach(tmp_path, case)
    with monkeypatch.context() as broken:
        _break(broken, case)
        row = _row()
        members = (manager.get_app(APP) or {})["membersGrant"]
        waiting = waiting_permissions(APP)
    assert row == case["row"]
    # The app list, the bell note and the audit row agree with the page, unread records too.
    shown = {"crewApi": sorted(row["staged"]), "members": ["ownBots"] * members["staged"]}
    assert waiting == {family: entries for family, entries in shown.items() if entries}
    if "unknown" in row:
        assert row["staged"] == []


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_the_row_lists_a_tool_exactly_when_it_runs_unasked(tmp_path, monkeypatch, case) -> None:
    _reach(tmp_path, case)
    with monkeypatch.context() as broken:
        _break(broken, case)
        approved = _row()["approved"]
        grant_id = crew_api_grant.installed_grant_id(APP)
        assert grant_id is not None
        for tool in ("fs_read", "fs_write"):
            event = SimpleNamespace(mcp_identity_trusted=True, tool_name=tool, mcp_server_name="")
            chats = cu.listed_call(grant_id, event) is not None
            bots = cu.listed_call(grant_id, event, own_bots=True) is not None
            assert chats is (crew_api_grant.UNATTENDED_ENTRY_PREFIX + tool in approved)
            assert bots is (crew_api_grant.OWN_BOTS_ENTRY_PREFIX + tool in approved)
    # Off, or with its Crew API grant ended, nothing runs: the card says when a listed
    # tool counts, whatever the row holds.
    if case["read"] == "readable":
        assert manager.disable_app(APP).ok
        event = SimpleNamespace(mcp_identity_trusted=True, tool_name="fs_read", mcp_server_name="")
        assert cu.listed_call(grant_id, event) is None
        assert cu.listed_call(grant_id, event, own_bots=True) is None
        assert manager.enable_app(APP).ok
        assert cu.listed_call(grant_id, event) is not None
        assert la.gateway_local_authorization().revoke_grant(grant_id, caller="owner")
        assert cu.listed_call(grant_id, event) is None
        assert cu.listed_call(grant_id, event, own_bots=True) is None


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_an_approval_stores_what_it_showed_and_nothing_else(tmp_path, monkeypatch, case) -> None:
    _reach(tmp_path, case)
    before = _row()
    audited: list[str] = []

    def _log(**row: Any) -> None:
        if row.get("operation") == "grants_approved":
            audited.append(row["outcome"])

    monkeypatch.setattr(manager, "sel", lambda: SimpleNamespace(log_api_access=_log))
    with monkeypatch.context() as broken:
        _break(broken, case)
        shown = _row()
        # Where nothing is offered, what a page loaded earlier could still send.
        sent = shown["staged"] or before["staged"] or [BOTS]
        body = {"grantsConsent": {"crewApi": sent}}
        status, _ = asyncio.run(_post(broken, body, _OWNER))
    after = _row()
    expected = case["audit"].get("approve_waiting")
    assert audited == ([] if expected is None else [expected])
    if audited:
        assert audited == ["partial" if after["staged"] else "success"]
        assert bool(waiting_permissions(APP)) is bool(after["staged"])

    if "unknown" in shown:
        assert (status, expected) == (400, None)
        assert after == before
    else:
        assert status == 200
        assert set(after["approved"]) == {*before["approved"], *sent}
        assert after["staged"] == [e for e in before["staged"] if e not in sent]


def test_a_failed_read_neither_rings_nor_removes_the_bell_note(tmp_path, monkeypatch) -> None:
    case = {"read": "approvals_unreadable", "bots_part": "approved", "new_tool": "waiting"}
    _reach(tmp_path, case)
    pushed: list[Any] = []
    removed: list[str] = []

    async def _dismiss(*, source: str, key: str) -> tuple[bool, bool]:
        removed.append(key)
        return True, True

    note = {"source": "system", "key": permissions_waiting_note._key(APP)}
    state = SimpleNamespace(
        _notification_log=[note],
        notification_bus=SimpleNamespace(push=pushed.append),
        dismiss_notification=_dismiss,
    )
    # Alone, so nothing else waits while the record is unread.
    monkeypatch.setattr(permissions_waiting_note, "waiting_entries", _crew_api_only)
    with monkeypatch.context() as broken:
        _break(broken, case)
        before = asyncio.run(permissions_waiting_note.snapshot(APP))
        assert waiting_permissions(APP) == {}
        assert asyncio.run(permissions_waiting_note.publish(state, APP)) is False
    assert (before, removed) == (None, [])
    # Readable again: what waited all along is not a new request.
    assert waiting_permissions(APP) == {"crewApi": sorted(_row()["staged"])} != {"crewApi": []}
    assert asyncio.run(permissions_waiting_note.publish(state, APP, before)) is False
    assert (pushed, removed) == ([], [])
    # Off, the App has nothing to approve, so a failed read keeps no note.
    assert manager.disable_app(APP).ok
    with monkeypatch.context() as broken:
        _break(broken, case)
        assert asyncio.run(permissions_waiting_note.publish(state, APP)) is False
    assert removed == [note["key"]]
