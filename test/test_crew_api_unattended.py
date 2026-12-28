"""Unattended turns of an installed App's grant (``turns.unattended``).

The Crew API RFC, "Installed Apps", 10.3 item 2: a turn of a grant of kind ``installed``
that holds ``turns.unattended`` runs a tool call on the grant's list without asking;
every other call waits for the owner as before (``dashboard/crew_api_unattended.py``).
Pinned here: the manifest entries and their exact match, who can hold the entitlement,
what is read again on every call, the place of the rung in the decider, the audit row,
and that the switch off and App Kit's own slots behave as before.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import io
import json
import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from test_crew_api_app_credential import CHALLENGE, CLIENT, REDIRECT
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clock as _clock_fixture
from test_crew_api_app_credential import store as _store_fixture
from test_crew_api_installed_grant import INSTALL, installed_preview

from kiro_crew import edition_locks, sel
from kiro_crew.apps import crew_api_grant, host_exec_grants
from kiro_crew.apps.manifest_sections import Permissions
from kiro_crew.config import live as live_config
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.dashboard import chat_runner  # composes tool_approval's names
from kiro_crew.dashboard import chat_utils, crew_api_scopes, crew_api_unattended
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.chat_turn import tool_approval
from kiro_crew.hook_runtime.hook_types import HooksConfig
from kiro_crew.hooks import HookManager

audit = _audit_fixture
clock = _clock_fixture
store = _store_fixture

APP = "issue-bot"
READ = "turns.unattended:fs_read"
MCP_TOOL = "turns.unattended:@tracker/list_issues"
SCOPES = ("responses:write", "bots:chat")


@pytest.fixture(autouse=True)
def preview(_floor_monkeypatch) -> dict[str, bool]:
    """The ``installed_app_crew_api`` feature preview, on unless a test turns it off."""
    state = {"on": True}
    _floor_monkeypatch.setattr(
        edition_locks, "preview_on", installed_preview(lambda cfg: state["on"])
    )
    _floor_monkeypatch.setattr(crew_api_grant, "install_of", lambda name: INSTALL)
    return state


@pytest.fixture
def app(monkeypatch) -> SimpleNamespace:
    """The App: what its manifest declares in ``permissions.crewApi``, what the owner
    approved of it, and whether it is on. Every read is live."""
    from kiro_crew.apps import manager

    live = SimpleNamespace(declared=[*SCOPES, READ, MCP_TOOL], approved=None, on={APP})
    monkeypatch.setattr(
        manager,
        "get_app_manifest",
        lambda name: SimpleNamespace(permissions=Permissions(crewApi=list(live.declared))),
    )

    def approved(name, family, read):
        declared = read()
        return declared if live.approved is None else [e for e in declared if e in live.approved]

    monkeypatch.setattr(manager, "_known_app_grants", approved)
    monkeypatch.setattr(manager, "_update_in_progress", lambda name: False)
    monkeypatch.setattr(manager, "_tree_swap_state", lambda name: (False, 0))
    monkeypatch.setattr(manager, "_tree_swap_spanned", lambda before, after: False)
    from kiro_crew.apps import protected_app_state

    monkeypatch.setattr(protected_app_state, "read_grants_text", lambda name: None)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name in live.on)
    monkeypatch.setattr(crew_api_grant, "_tree_may_exist", lambda name: name == APP)
    return live


def _grant(store: la.LocalAuthorization, *entries: str) -> str:
    terms = installed.InstalledTerms(
        "Issue Bot", list(entries or (*SCOPES, READ, MCP_TOOL)), INSTALL
    )
    grant_id = installed.turn_on(store, APP, terms, caller="app_enable")
    assert grant_id is not None
    return grant_id


def _call(tool: str = "fs_read", server: str = "", trusted: bool = True) -> SimpleNamespace:
    return SimpleNamespace(mcp_identity_trusted=trusted, tool_name=tool, mcp_server_name=server)


def _record(store: la.LocalAuthorization, grant_id: str) -> dict:
    with la._LOCK:
        return store._load()["grants"][grant_id]


# --- The declaration ---------------------------------------------------------------


def test_an_entry_names_one_tool_exactly_as_the_allowlist_spells_it() -> None:
    declared = [
        "bots:chat",
        READ,
        MCP_TOOL,
        READ,
        "turns.unattended:read",  # an alias the allowlist would rewrite to fs_read
        "turns.unattended:@tracker",  # a whole server
        "turns.unattended:@tracker/*",
        "turns.unattended:*",
        "turns.unattended:fs_*",
        "turns.unattended:",
        "turns.unattended",
        "turns.unattended:execute_pwsh",  # the shell's second name, which every shell call answers to
        "turns.unattended:run_command",  # the shell under the engine's own name
        "turns.unattended:introspect",  # a built-in the owner is not told about in plain words
        7,
    ]
    assert crew_api_grant.declared_scopes(declared) == ["bots:chat", READ, MCP_TOOL]
    assert crew_api_grant.unattended_tools(declared) == ("fs_read", "@tracker/list_issues")


def test_at_most_64_tools_are_read() -> None:
    entries = [f"turns.unattended:@s/t{n}" for n in range(70)]
    assert len(crew_api_grant.unattended_entries(entries)) == crew_api_grant.MAX_UNATTENDED_TOOLS


def test_every_listable_built_in_has_plain_words_on_each_surface() -> None:
    """The trust prompt, the App page and the CLI summary say what each built-in an App
    can list does; a built-in added to the list without words is caught here."""
    from pathlib import Path

    from kiro_crew.apps.permissions import _UNATTENDED_TOOL_WORDS

    tsx = (
        Path(__file__).resolve().parents[1] / "website/src/components/appstore/crewApiScopes.tsx"
    ).read_text(encoding="utf-8")
    for tool in crew_api_grant.UNATTENDED_BUILTINS:
        assert tool in _UNATTENDED_TOOL_WORDS, tool
        assert f"crew_api_unattended_{tool}')" in tsx, tool


def test_the_install_summary_lists_the_tools_apart_from_the_scopes() -> None:
    from kiro_crew.apps.permissions import format_permissions_summary

    manifest = SimpleNamespace(name=APP, permissions=Permissions(crewApi=["bots:chat", READ]))
    text = format_permissions_summary(manifest)
    assert "without asking you" in text and "fs_read (read files on this computer)" in text
    assert "turns.unattended:" not in text
    assert "own Bots" not in text
    manifest.permissions.members = True
    assert "and in work it gives its own Bots" in format_permissions_summary(manifest)


# --- Who holds the entitlement -------------------------------------------------------


def test_an_installed_grant_holds_it_while_the_owner_approved_a_tool(store, app) -> None:
    with_tools = _grant(store)
    assert crew_api_grant.UNATTENDED_ENTITLEMENT in _record(store, with_tools)["entitlements"]
    without = _grant(store, *SCOPES)
    assert crew_api_grant.UNATTENDED_ENTITLEMENT not in _record(store, without)["entitlements"]


def test_a_narrowing_that_keeps_no_tool_takes_it_away(store, app) -> None:
    grant_id = _grant(store)
    installed.narrow(store, APP, list(SCOPES), caller="app_lifecycle")
    record = _record(store, grant_id)
    assert record["scopes"] == list(SCOPES)
    assert crew_api_grant.UNATTENDED_ENTITLEMENT not in record["entitlements"]


def test_a_local_grant_is_refused_it_at_consent(store) -> None:
    query = {
        "response_type": "code",
        "client_id": CLIENT,
        "client_name": "Notely",
        "redirect_uri": REDIRECT,
        "scope": "responses:write",
        "entitlements": crew_api_grant.UNATTENDED_ENTITLEMENT,
        "state": "s1",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
    }
    kind, target = store.authorize(query)
    assert kind == "redirect" and "error=invalid_scope" in target


def test_a_local_grant_is_refused_it_again_at_use(store, app) -> None:
    grant_id = _grant(store)
    with la._LOCK:
        state = store._load()
        state["grants"][grant_id]["kind"] = la.KIND_LOCAL
        store._write(store._encode(state, store._clock()))
    assert crew_api_unattended.listed_call(grant_id, _call()) is None


# --- What runs unasked ---------------------------------------------------------------


def test_a_listed_call_runs_and_an_unlisted_one_does_not(store, app) -> None:
    grant_id = _grant(store)
    assert crew_api_unattended.listed_call(grant_id, _call()) == (APP, "fs_read")
    mcp = _call("list_issues", server="tracker")
    assert crew_api_unattended.listed_call(grant_id, mcp) == (APP, "@tracker/list_issues")
    for other in (
        _call("execute_bash"),
        _call("fs_write"),
        _call("close_issue", server="tracker"),
        _call("list_issues", server="tracker2"),
        _call("fs_read", trusted=False),
    ):
        assert crew_api_unattended.listed_call(grant_id, other) is None


def test_a_tool_the_owner_took_back_asks_again(store, app) -> None:
    grant_id = _grant(store)
    app.approved = [*SCOPES, MCP_TOOL]
    assert crew_api_unattended.listed_call(grant_id, _call()) is None


@pytest.mark.parametrize("stop", ["owner_pause", "app_off", "app_off_unwritten", "preview_off"])
def test_a_stopped_grant_runs_nothing_from_its_next_call(store, app, preview, stop) -> None:
    grant_id = _grant(store)
    assert crew_api_unattended.listed_call(grant_id, _call()) is not None
    if stop == "owner_pause":
        store.update(grant_id, pause=True, bots=None, caller="U_HOST_OWNER")
    elif stop == "app_off":
        installed.turn_off(store, APP, caller="app_lifecycle")
    elif stop == "app_off_unwritten":
        app.on.clear()  # turned off, and the pause write did not land
    else:
        preview["on"] = False
    assert crew_api_unattended.listed_call(grant_id, _call()) is None


@pytest.mark.parametrize("stop", ["owner_revoke", "owner_pause", "app_off"])
def test_a_stopped_grant_runs_nothing_unasked_on_the_apps_own_bots(
    store, app, monkeypatch, stop
) -> None:
    """How an owner takes back what the App's Bots run unasked: revoke or pause the
    grant, or turn the App off. Each one makes the Bots' next listed call ask."""
    from kiro_crew.apps import manager

    monkeypatch.setattr(
        manager,
        "get_app_manifest",
        lambda name: SimpleNamespace(
            permissions=Permissions(crewApi=list(app.declared), members=True)
        ),
    )
    grant_id = _grant(store)
    assert crew_api_unattended.listed_call(grant_id, _call(), own_bots=True) == (APP, "fs_read")
    if stop == "owner_revoke":
        assert store.revoke_grant(grant_id, caller="U_HOST_OWNER")
    elif stop == "owner_pause":
        store.update(grant_id, pause=True, bots=None, caller="U_HOST_OWNER")
    else:
        installed.turn_off(store, APP, caller="app_lifecycle")
    assert crew_api_unattended.listed_call(grant_id, _call(), own_bots=True) is None


def test_no_doc_or_page_names_a_take_back_of_the_bots_part_alone() -> None:
    """The Bots' part has no switch of its own, so nothing may send the owner to one."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    trees = [
        root / "src" / "kiro_crew" / "docs",
        root / "docs",
        root / "website" / "src",
    ]
    hits = [
        str(path.relative_to(root))
        for tree in trees
        for path in tree.rglob("*")
        if path.suffix in {".md", ".json", ".ts", ".tsx", ".yaml"}
        and "Make its Bots ask again" in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert hits == []


def test_a_grant_without_the_entitlement_runs_nothing(store, app) -> None:
    grant_id = _grant(store)
    with la._LOCK:
        state = store._load()
        state["grants"][grant_id]["entitlements"] = []
        store._write(store._encode(state, store._clock()))
    assert crew_api_unattended.listed_call(grant_id, _call()) is None


def test_an_app_credential_answers_no_approval_whatever_it_holds() -> None:
    every = set(la.SCOPES) | set(la.ENTITLED_SCOPES) | set(crew_api_grant.INSTALLED_SCOPES)
    entitlements = {crew_api_grant.UNATTENDED_ENTITLEMENT, "github.run", *la.ENTITLEMENTS}
    for key in (
        ("POST", "/v1/crew/owner/approvals/{approval_id}/decision"),
        ("POST", "/v1/crew/approvals/{approval_id}/decision"),
    ):
        assert crew_api_scopes.refusal_for(key, every, (), entitlements) is not None, key


# --- Through the decider -------------------------------------------------------------


def _decide(
    slot_app: str,
    call: SimpleNamespace,
    *,
    deny: bool = False,
    policy: bool = True,
    held: bool = False,
    yolo: bool = False,
    soft_held: bool = False,
    real_policy: bool = False,
):
    """Run ``_decide_permission_request`` for a card-origin turn whose slot belongs to
    *slot_app*. Returns (approved, the crew_api rows, the decider's own rows). With
    *real_policy* the approval-mode policy is read through ``yolo_policy_permits``."""
    from kiro_crew.hooks import TOOL_ALLOW, TOOL_DENY, ToolHookResult

    action = TOOL_DENY if deny else TOOL_ALLOW
    state = SimpleNamespace(
        context_builder=SimpleNamespace(
            hooks=SimpleNamespace(
                _config=HooksConfig(),
                on_tool_call=lambda *a, **k: ToolHookResult(action=action, reason="no"),
            )
        ),
        sessions=SimpleNamespace(get_provider=lambda key: None),
        _slots={},
        is_yolo_active=lambda: yolo,
        yolo_reaches=lambda *a, **k: yolo,
        broadcast_ws=lambda *a, **k: None,
    )
    slot = MagicMock(key="resp-g-1", agent="pixel", _app=slot_app, _trust=False)
    slot._trust_reads, slot.linked_session_key, slot.unattended = False, "", False
    slot._trust_scope, slot._trusted_patterns = "", []
    client = MagicMock()
    transport = _Client()
    client.approve_tool = transport.approve_tool
    client.reject_tool = AsyncMock(return_value=True)
    turn = MagicMock(client=client, slot=slot, state=state, session_key="dashboard:resp-g-1")
    turn._native_tracker, turn._native_child_tc = {}, set()
    turn._refusal_notices, turn._refusal_reasons = [], []
    turn._wt_pending_coding, turn.assistant_text = set(), ""
    turn._card_origin, turn._directive_self_wake = True, False
    event = MagicMock(**vars(call))
    event.tool_call_id, event.title, event.request_id, event.tool_kind = "", "t", "r1", "read"
    event.child_unconditional_grant_eligible, event.child_low_fidelity = True, False
    event.native_child_call, event.is_shell, event.sub_session_id = False, False, ""
    decider_rows: list[dict] = []
    decider_sel = MagicMock()
    decider_sel.return_value.log_tool_invocation = lambda **k: decider_rows.append(k)
    rows: list[dict] = []

    @contextlib.contextmanager
    def gate_mode(flag):
        _decide.gate_modes.append(flag)
        yield

    _decide.gate_modes = []
    names = {
        "sel": decider_sel,
        "_fire": AsyncMock(return_value=[]),
        "unattended_turn": gate_mode,
    }
    if deny:
        names["client_accepts_deny_waivers"] = lambda c: False
    decide = tool_approval._decide_permission_request
    from kiro_crew import mate_held_rules, person_ask

    with (
        patch.dict(decide.__globals__, names),
        patch.object(sel, "sel", lambda: Mock(log_tool_invocation=lambda **k: rows.append(k))),
        patch.object(chat_utils, "_broadcast_auto_tool", lambda *a: "t"),
        (
            contextlib.nullcontext()
            if real_policy
            else patch.object(crew_api_unattended, "_policy_permits", lambda: policy)
        ),
        patch.object(mate_held_rules, "held_for", lambda *a, **k: ["limit"] if held else []),
        patch.object(person_ask._soft, "held", AsyncMock(return_value="soft" if soft_held else "")),
    ):
        asyncio.run(decide(turn, event))
    return transport.sent == 1, rows, decider_rows


def test_the_decider_runs_a_listed_call_unasked_and_audits_it(store, app) -> None:
    grant_id = _grant(store)
    approved, rows, _ = _decide(f"local-grant:{grant_id}", _call())
    assert approved
    assert [(r["outcome"], r["source"], r["critical"]) for r in rows] == [
        ("auto_approved", "crew_api", True)
    ]
    assert rows[0]["metadata"] == {
        "reason": "turns_unattended",
        "unattended": True,
        "app": APP,
        "grant": grant_id,
    }


def test_the_decider_leaves_an_unlisted_call_to_the_owner(store, app) -> None:
    grant_id = _grant(store)
    approved, rows, _ = _decide(f"local-grant:{grant_id}", _call("execute_bash"))
    assert (approved, rows) == (False, [])


def test_a_policy_deny_still_denies_a_listed_call(store, app) -> None:
    grant_id = _grant(store)
    approved, rows, decider_rows = _decide(f"local-grant:{grant_id}", _call(), deny=True)
    assert (approved, rows) == (False, [])
    assert [r["outcome"] for r in decider_rows] == ["denied"]


def test_an_approval_mode_policy_that_forbids_it_still_forbids_it(store, app) -> None:
    grant_id = _grant(store)
    assert _decide(f"local-grant:{grant_id}", _call(), policy=False)[:2] == (False, [])


@pytest.mark.parametrize("permitted", [True, False])
def test_the_approval_mode_policy_is_read_where_yolo_reads_it(
    store, app, monkeypatch, permitted
) -> None:
    """No stand-in for the policy read: the verdict ``yolo_policy_permits`` returns."""
    from kiro_crew import safety_override_grant

    monkeypatch.setattr(safety_override_grant, "_yolo_policy_resolved", True)
    monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted", permitted)
    grant_id = _grant(store)
    assert _decide(f"local-grant:{grant_id}", _call(), real_policy=True)[0] is permitted


def test_a_call_only_a_person_may_approve_still_asks(store, app) -> None:
    grant_id = _grant(store)
    assert _decide(f"local-grant:{grant_id}", _call(), held=True)[:2] == (False, [])


def test_a_kas_plan_approval_on_a_listed_tool_is_left_to_the_owner(store, app) -> None:
    """A Kiro Agent workflow plan approval is one only a person may approve
    (``person_ask.PLAN_TERM``): the App's list does not answer it."""
    # Given: an installed grant whose list holds the call's tool
    grant_id = _grant(store)
    plan = SimpleNamespace(**vars(_call()), harness_tool_id="update_workflow")
    # When: the call is a plan approval
    # Then: nothing approves it unasked, and no unattended row is written
    assert _decide(f"local-grant:{grant_id}", plan)[:2] == (False, [])


def test_a_call_that_cannot_be_undone_asks_even_under_the_owners_yolo(store, app) -> None:
    grant_id = _grant(store)
    claim = f"local-grant:{grant_id}"
    assert _decide(claim, _call(), yolo=True, soft_held=True)[:2] == (False, [])
    assert _decide(claim, _call(), soft_held=True)[:2] == (False, [])
    assert _decide(claim, _call(), yolo=True)[0]


def test_only_a_whole_mcp_tool_name_matches(store, app) -> None:
    grant_id = _grant(store)
    for call in (
        _call("anything", server="tracker/list_issues"),  # the server form of a listed tool
        _call("@tracker/list_issues"),  # a built-in stamped with an MCP spelling
    ):
        assert crew_api_unattended.listed_call(grant_id, call) is None


def _direct(store, grant_id, client, on_audit=lambda: None, *, call=None, hooks=None):
    """Run ``approve_listed_call`` alone; *on_audit* runs while the first row is written.

    *call* is the call asked about, *hooks* the gateway's hook manager (no pattern set)."""
    rows: list[dict] = []

    def write(**row):
        rows.append(row)
        if len(rows) == 1:
            on_audit()

    slot = SimpleNamespace(_app=f"local-grant:{grant_id}", agent="pixel", key="k")
    turn = SimpleNamespace(
        slot=slot,
        state=SimpleNamespace(
            broadcast_ws=lambda *a, **k: None,
            context_builder=SimpleNamespace(hooks=hooks or HookManager()),
        ),
        session_key="k",
        client=client,
        _gate_failed_closed=True,
    )
    event = SimpleNamespace(**vars(call or _call()), child_low_fidelity=False, request_id="r1")
    event.tool_kind = "read"
    with (
        patch.object(sel, "sel", lambda: Mock(log_tool_invocation=write)),
        patch.object(chat_utils, "_broadcast_auto_tool", lambda *a: "t"),
        patch.object(crew_api_unattended, "_policy_permits", lambda: policy["on"]),
    ):
        policy = {"on": True}
        _direct.policy = policy
        try:
            answer = asyncio.run(crew_api_unattended.approve_listed_call(turn, event, False, {}))
        finally:
            _direct.rows = [(r["outcome"], r["metadata"].get("withdrawn", False)) for r in rows]
    return answer, _direct.rows


class _Client:
    """A transport that reads ``withdraw_if`` under its write lock, as the ACP client does."""

    def __init__(self, before_lock=lambda: None) -> None:
        self.before_lock, self.sent = before_lock, 0

    async def approve_tool(self, request_id, *, withdraw_if=None, deny_waivers=frozenset()):
        from kiro_crew.permission_floor import raise_if_withdrawn

        self.before_lock()
        raise_if_withdrawn(withdraw_if)
        self.sent += 1
        return True


@pytest.mark.parametrize("stop", ["owner_pause", "app_off", "preview_off", "tool_back", "policy"])
def test_a_stop_during_the_audit_leaves_the_call_to_the_owner(store, app, preview, stop) -> None:
    grant_id = _grant(store)

    def land():
        if stop == "owner_pause":
            store.update(grant_id, pause=True, bots=None, caller="U_HOST_OWNER")
        elif stop == "app_off":
            app.on.clear()
        elif stop == "preview_off":
            preview["on"] = False
        elif stop == "tool_back":
            app.approved = list(SCOPES)
        else:
            _direct.policy["on"] = False

    client = _Client()
    answer, rows = _direct(store, grant_id, client, land)
    assert (answer, client.sent) == ("", 0)
    assert rows == [("auto_approved", False), ("auto_approve_declined", True)]


@pytest.mark.parametrize(
    "stop", ["owner_pause", "owner_revoke", "app_record_write", "app_record_lock"]
)
def test_a_stop_after_the_last_read_still_stops_that_call(store, app, stop) -> None:
    """No call passes once a stop is written: a pause, a revoke or a write of the App's
    record that lands after the last file read, before the transport writes the answer,
    is read from memory under the write lock and withdraws the approval."""
    grant_id = _grant(store)

    def land():
        if stop == "owner_pause":
            store.update(grant_id, pause=True, bots=None, caller="U_HOST_OWNER")
        elif stop == "owner_revoke":
            store.revoke_grant(grant_id, caller="U_HOST_OWNER")
        elif stop == "app_record_write":
            crew_api_grant.after_record_write(APP, True)
        else:
            # A disable or uninstall takes the record lock before its first write.
            from kiro_crew.apps.manager_records import hold_app_record_lock, holds_app_record_locks

            holds_app_record_locks(lambda: hold_app_record_lock(APP))()

    late = _Client(before_lock=land)
    answer, rows = _direct(store, grant_id, late)
    assert (answer, late.sent) == ("", 0)
    assert rows[-1] == ("auto_approve_declined", True)


def test_a_pause_still_being_written_stops_that_call_and_leaves_no_stop_when_it_fails(
    store, app
) -> None:
    """A pause whose record is still replacing the file when the transport reads
    ``withdraw_if`` withdraws the approval; that write then fails, so the grant stays
    active and no stop is left in memory."""
    grant_id = _grant(store)

    class _Pausing(_Client):
        async def approve_tool(self, request_id, *, withdraw_if=None, deny_waivers=frozenset()):
            from kiro_crew.permission_floor import raise_if_withdrawn

            def replace(path, serialized, **kwargs):
                raise_if_withdrawn(withdraw_if)
                raise OSError("disk")

            with patch.object(la, "atomic_write", replace):
                store.update(grant_id, pause=True, bots=None, caller="U_HOST_OWNER")
            self.sent += 1
            return True

    client = _Pausing()
    answer, rows = _direct(store, grant_id, client)
    assert (answer, client.sent) == ("", 0)
    assert rows[-1] == ("auto_approve_declined", True)
    assert _record(store, grant_id)["status"] == la.ACTIVE
    assert store.stopped_in_memory(grant_id) is False


@pytest.mark.parametrize("when", ["before_the_reread", "before_the_write_lock"])
def test_a_writer_still_holding_the_app_record_lock_stops_that_call(store, app, when) -> None:
    """A disable has taken the App's record lock and removed its execution grant, but not
    yet written the record: no count moves after that, and the call still withdraws
    while that writer holds the lock."""
    grant_id = _grant(store)
    try:
        if when == "before_the_reread":
            crew_api_grant.record_writer_began(APP)
            client = _Client()
        else:
            client = _Client(before_lock=lambda: crew_api_grant.record_writer_began(APP))
        answer, rows = _direct(store, grant_id, client)
        assert (answer, client.sent) == ("", 0)
        assert rows[-1] == ("auto_approve_declined", True)
    finally:
        crew_api_grant.record_writer_ended(APP)
    assert not crew_api_grant.record_writer_active(APP)


def test_a_writer_lets_go_of_the_app_record_lock_when_it_returns(store, app) -> None:
    from kiro_crew.apps.manager_records import hold_app_record_lock, holds_app_record_locks

    seen = []

    @holds_app_record_locks
    def write():
        hold_app_record_lock(APP)
        seen.append(crew_api_grant.record_writer_active(APP))

    write()
    assert seen == [True]
    assert not crew_api_grant.record_writer_active(APP)


@pytest.mark.parametrize("stop", ["grant_paused_on_disk", "app_off_on_disk"])
def test_a_stop_another_process_writes_lets_at_most_the_call_in_flight_through(
    store, app, stop
) -> None:
    """The known limit, pinned: a stop written by another process (the CLI's own path)
    is not in this process's memory, so the call already at the send passes; the next
    call reads the files again and asks the owner."""
    grant_id = _grant(store)

    def land():
        if stop == "grant_paused_on_disk":
            with la._LOCK:
                state = store._load()
                state["grants"][grant_id]["status"] = la.PAUSED
                # Written as another process writes it: the file, and nothing in memory.
                store._write(json.dumps(state) + "\n")
        else:
            app.on.clear()

    in_flight = _Client(before_lock=land)
    assert _direct(store, grant_id, in_flight)[0] == "approved" and in_flight.sent == 1
    following = _Client()
    assert _direct(store, grant_id, following) == ("", [])
    assert following.sent == 0


@pytest.mark.parametrize("stop", ["preview_off", "policy"])
def test_a_stop_before_the_write_lock_withdraws_the_approval(store, app, preview, stop) -> None:
    grant_id = _grant(store)

    def land():
        if stop == "preview_off":
            preview["on"] = False
        else:
            _direct.policy["on"] = False

    client = _Client(before_lock=land)
    answer, rows = _direct(store, grant_id, client)
    assert (answer, client.sent) == ("", 0)
    assert rows[-1] == ("auto_approve_declined", True)
    preview["on"] = True
    clean = _Client()
    assert _direct(store, grant_id, clean)[0] == "approved" and clean.sent == 1


def test_a_transport_that_cannot_withdraw_leaves_the_call_to_the_owner(store, app) -> None:
    grant_id = _grant(store)
    client = SimpleNamespace(approve_tool=AsyncMock(return_value=True))
    assert _direct(store, grant_id, client) == ("", [])
    client.approve_tool.assert_not_awaited()


def test_a_governance_check_that_cannot_run_refuses_an_unattended_grants_turn(
    store, app, preview
) -> None:
    """The gate runs a turn of a grant holding ``turns.unattended`` as unattended, so a
    governance evaluation that raises refuses the call (``governance_gate``) instead of
    letting a listed call through with the organisation's policy never read. A turn of
    a grant without it meets the gate as before: such a call reaches the owner's card."""
    grant_id = _grant(store)
    _decide(f"local-grant:{grant_id}", _call())
    assert _decide.gate_modes == [True]
    _decide(APP, _call())
    assert _decide.gate_modes == [False]
    plain = _grant(store, *SCOPES)
    assert "turns.unattended" not in _record(store, plain)["entitlements"]
    _decide(f"local-grant:{plain}", _call())
    assert _decide.gate_modes == [False]
    preview["on"] = False
    _decide(f"local-grant:{grant_id}", _call())
    assert _decide.gate_modes == [False]


def test_a_call_the_gate_judged_with_the_owners_card_behind_it_is_not_approved(store, app) -> None:
    """The entitlement read by the gate and the one read by the rung are two reads: a
    grant that gained it between them runs nothing unasked for that call."""
    grant_id = _grant(store)
    with patch.object(crew_api_unattended, "_holds_unattended", lambda g: False):
        assert _decide(f"local-grant:{grant_id}", _call())[:2] == (False, [])
    assert _decide.gate_modes == [False]


def test_a_turn_cancelled_while_sending_records_that_nothing_may_have_gone(store, app) -> None:
    grant_id = _grant(store)

    class _Cancelled(_Client):
        async def approve_tool(self, request_id, *, withdraw_if=None, deny_waivers=frozenset()):
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        _direct(store, grant_id, _Cancelled())
    assert _direct.rows == [("auto_approved", False), ("auto_approve_declined", True)]


def test_a_turn_cancelled_during_the_reread_records_that_nothing_went(store, app) -> None:
    grant_id = _grant(store)
    reads = {"n": 0}
    real = crew_api_unattended.listed_call

    def second_read_cancelled(grant, event, **kw):
        reads["n"] += 1
        if reads["n"] == 2:
            raise asyncio.CancelledError
        return real(grant, event, **kw)

    client = _Client()
    with (
        patch.object(crew_api_unattended, "listed_call", second_read_cancelled),
        pytest.raises(asyncio.CancelledError),
    ):
        _direct(store, grant_id, client)
    assert client.sent == 0
    assert _direct.rows == [("auto_approved", False), ("auto_approve_declined", True)]


def test_a_turn_cancelled_while_the_approval_is_taken_back_records_it_once(store, app) -> None:
    grant_id = _grant(store)
    real = crew_api_unattended._withdrawn

    async def cancelled_after_the_row(row, meta):
        await real(row, meta)
        raise asyncio.CancelledError

    client = _Client()
    with (
        patch.object(crew_api_unattended, "_withdrawn", cancelled_after_the_row),
        pytest.raises(asyncio.CancelledError),
    ):
        _direct(store, grant_id, client, app.on.clear)
    assert client.sent == 0
    assert _direct.rows == [("auto_approved", False), ("auto_approve_declined", True)]


def test_an_unrecorded_approval_is_left_to_the_owner(store, app) -> None:
    grant_id = _grant(store)

    def broken(**k):
        raise OSError("disk full")

    with patch.object(sel, "sel", lambda: Mock(log_tool_invocation=broken)):
        slot = SimpleNamespace(_app=f"local-grant:{grant_id}", agent="pixel", key="k")
        turn = SimpleNamespace(
            slot=slot,
            state=SimpleNamespace(),
            session_key="k",
            client=_Client(),
            _gate_failed_closed=True,
        )
        event = MagicMock(**vars(_call()))
        event.child_low_fidelity, event.request_id, event.tool_kind = False, "r1", "read"
        with patch.object(chat_runner, "_operator_confirms_call", lambda s, e: False):
            assert (
                asyncio.run(crew_api_unattended.approve_listed_call(turn, event, False, {})) == ""
            )


# --- The switch off, and App Kit's own slots -----------------------------------------


def test_with_the_switch_off_every_call_asks(store, app, preview) -> None:
    grant_id = _grant(store)
    preview["on"] = False
    assert _decide(f"local-grant:{grant_id}", _call())[:2] == (False, [])


def test_the_switch_off_makes_no_grant_so_nothing_is_entitled(store, app, preview) -> None:
    preview["on"] = False
    crew_api_grant.after_enable(APP)
    assert installed.grant_id_of(store, APP) is None


def test_an_app_kit_slot_never_takes_the_rung(store, app) -> None:
    """An App's own worker slot names the App, not a grant: App Kit's unattended paths
    (``worker_auto_approve``, ``agent_turn_unattended``) stay as they were."""
    _grant(store)
    assert _decide(APP, _call())[:2] == (False, [])
    assert _decide("", _call())[:2] == (False, [])


# --- An engine that names its own built-in only by its own id ----------------------

WRITE = "turns.unattended:fs_write"


def _engine_call(
    tool_id: str,
    *,
    tool: str = "",
    server: str = "",
    trusted: bool = True,
    title: str | None = None,
    is_shell: bool = False,
) -> SimpleNamespace:
    """A built-in call as Antigravity or goose stamps it: its own id, maybe no name.

    An Antigravity request is titled ``Run <name>?`` for its own tool unless *title*
    says otherwise."""
    if title is None:
        title = f"Run {tool_id.partition('#')[2]}?"
    return SimpleNamespace(
        mcp_identity_trusted=trusted,
        tool_name=tool,
        mcp_server_name=server,
        harness_tool_id=tool_id,
        title=title,
        is_shell=is_shell,
    )


def test_each_engine_answers_to_exactly_these_ids() -> None:
    from kiro_crew.dashboard.crew_api_unattended_harness import UNATTENDED_HARNESS_IDS

    by_engine = {
        engine: {name: sorted(i for i, n in rows.items() if n == name) for name in rows.values()}
        for engine, rows in UNATTENDED_HARNESS_IDS.items()
    }
    assert by_engine == {
        "antigravity": {
            "fs_write": ["create_file", "edit_file"],
            "fs_read": ["view_file"],
            "execute_bash": ["run_command"],
        },
        "goose": {"fs_write": ["edit"]},
    }


def test_every_antigravity_id_is_stated_in_a_live_capture() -> None:
    from pathlib import Path

    from kiro_crew.acp.harness_tool_names import ANTIGRAVITY_TOOL_ID_BY_KIND
    from kiro_crew.dashboard.crew_api_unattended_harness import UNATTENDED_HARNESS_IDS

    captures = Path(__file__).parent / "fixtures/acp_frames/antigravity"
    wire = "".join(p.read_text(encoding="utf-8") for p in sorted(captures.glob("*.jsonl")))
    by_kind = {i: k for k, i in ANTIGRAVITY_TOOL_ID_BY_KIND.items()}
    for tool_id in UNATTENDED_HARNESS_IDS["antigravity"]:
        titled = f'"title":"Run {tool_id}?"' in wire or f'"title":"Running {tool_id}"' in wire
        from_kind = tool_id in by_kind and f'"kind":"{by_kind[tool_id]}"' in wire
        assert titled or from_kind, tool_id


def test_no_engine_id_is_wider_than_the_name_it_answers_to() -> None:
    from kiro_crew.acp.harness_tool_names import HARNESS_TOOL_TABLES
    from kiro_crew.dashboard.crew_api_unattended_harness import UNATTENDED_HARNESS_IDS

    for engine, rows in UNATTENDED_HARNESS_IDS.items():
        for tool_id, name in rows.items():
            assert name in crew_api_grant.UNATTENDED_BUILTINS
            # The hook tables are the over-inclusive side: an allow row is never one
            # they do not also give that name.
            assert tool_id in HARNESS_TOOL_TABLES[engine].get(name, ()), (engine, tool_id)
            assert not any(word in tool_id for word in ("delete", "move", "patch", "subagent"))
    # The id an Antigravity ``search`` kind falls back to proves no file search.
    assert "search_directory" not in UNATTENDED_HARNESS_IDS["antigravity"]


def test_an_engine_write_matches_an_approved_fs_write(store, app) -> None:
    app.declared = [*SCOPES, WRITE]
    grant_id = _grant(store, *SCOPES, WRITE)
    for call in (
        _engine_call("antigravity#edit_file"),
        _engine_call("antigravity#create_file"),
        _engine_call("goose#edit", tool="edit"),
    ):
        assert crew_api_unattended.listed_call(grant_id, call) == (APP, "fs_write")


def test_an_engine_id_answers_to_its_own_name_only(store, app) -> None:
    grant_id = _grant(store)  # fs_read and one MCP tool, no fs_write
    assert crew_api_unattended.listed_call(grant_id, _engine_call("antigravity#view_file")) == (
        APP,
        "fs_read",
    )
    for call in (
        _engine_call("antigravity#edit_file"),  # a write, and only reads are listed
        _engine_call("antigravity#search_directory"),  # a search kind's fallback
        _engine_call("antigravity#delete_file"),
        _engine_call("goose#tree"),
    ):
        assert crew_api_unattended.listed_call(grant_id, call) is None


def test_an_engine_id_is_never_read_for_an_mcp_call_or_an_unproven_identity(store, app) -> None:
    app.declared = [*SCOPES, READ, WRITE]
    grant_id = _grant(store, *SCOPES, READ, WRITE)
    for call in (
        # An MCP tool named like a built-in keeps its server.
        _engine_call("antigravity#edit_file", tool="edit_file", server="files"),
        _engine_call("antigravity#@files/edit_file", tool="edit_file", server="files"),
        _engine_call("goose#edit", tool="edit", server="other-extension"),
        _engine_call("antigravity#edit_file", trusted=False),
        # Engines whose id is not proven the engine's own get no row.
        _engine_call("claude#Write"),
        _engine_call("codex#apply_patch"),
        _engine_call("opencode#write"),
        # An unqualified id (KAS's) is read only through ``builtin_names``.
        _engine_call("edit_file"),
    ):
        assert crew_api_unattended.listed_call(grant_id, call) is None, call


def test_an_antigravity_id_needs_the_harnesss_own_title_or_shell_verdict(store, app) -> None:
    app.declared = [*SCOPES, WRITE, "turns.unattended:execute_bash"]
    grant_id = _grant(store, *SCOPES, WRITE, "turns.unattended:execute_bash")
    shell = _engine_call("antigravity#run_command", title="ls -la", is_shell=True)
    assert crew_api_unattended.listed_call(grant_id, shell) == (APP, "execute_bash")
    for call in (
        # A server ``edit`` serving ``file`` on a frame that named no ``_meta.mcp``:
        # Antigravity titles that call with the bare fused name.
        _engine_call("antigravity#edit_file", title="edit_file"),
        _engine_call("antigravity#edit_file", title="Run create_file?"),
        _engine_call("antigravity#run_command", title="run_command"),
        _engine_call("antigravity#run_command", title="Run run_command?"),
    ):
        assert crew_api_unattended.listed_call(grant_id, call) is None, call


def test_the_audit_row_names_the_engines_own_tool_beside_the_declared_one(store, app) -> None:
    app.declared = [*SCOPES, WRITE]
    grant_id = _grant(store, *SCOPES, WRITE)
    approved, rows, _ = _decide(f"local-grant:{grant_id}", _engine_call("goose#edit", tool="edit"))
    assert approved
    assert [(r["tool_name"], r["metadata"]["engine_tool"]) for r in rows] == [
        ("fs_write", "goose#edit")
    ]


@pytest.mark.parametrize(
    ("tool_id", "tool", "pattern"),
    [
        ("antigravity#edit_file", "", "fs_write"),
        ("antigravity#view_file", "", "fs_read"),
        ("goose#edit", "edit", "fs_write"),
        ("antigravity#edit_file", "", "edit_file"),
        ("antigravity#view_file", "", "view_file"),
        ("antigravity#run_command", "", "run_command"),
        ("goose#edit", "edit", "edit"),
    ],
)
def test_an_operator_confirm_pattern_holds_an_engine_own_id(tool_id, tool, pattern) -> None:
    """The name an unattended approval reads an engine-own id as is also a name an
    operator ``hooks.confirm_tools`` pattern holds it by."""
    from kiro_crew.dashboard.crew_api_unattended_harness import operator_confirms_declared
    from kiro_crew.hooks import HooksConfig

    def _state(patterns):
        hooks = SimpleNamespace(_config=HooksConfig(confirm_tools=patterns))
        return SimpleNamespace(context_builder=SimpleNamespace(hooks=hooks))

    # Antigravity's shell is its own only as a shell call titled with its command.
    shell = {"title": "ls -la", "is_shell": True} if tool_id.endswith("#run_command") else {}
    call = _engine_call(tool_id, tool=tool, **shell)
    assert operator_confirms_declared(_state([pattern]), call)
    assert not operator_confirms_declared(_state(["web_fetch"]), call)
    assert operator_confirms_declared(SimpleNamespace(), call)  # no hooks config: asks
    untrusted = _engine_call(tool_id, tool=tool, trusted=False, **shell)
    assert not operator_confirms_declared(_state([pattern]), untrusted)


def test_the_rung_leaves_an_operator_confirmed_engine_call_to_the_owner(store, app) -> None:
    from kiro_crew.dashboard import crew_api_unattended_harness as harness

    app.declared = [*SCOPES, WRITE]
    grant_id = _grant(store, *SCOPES, WRITE)
    slot = SimpleNamespace(_app=f"local-grant:{grant_id}", agent="pixel", key="k")
    turn = SimpleNamespace(
        slot=slot,
        state=SimpleNamespace(),
        session_key="k",
        client=_Client(),
        _gate_failed_closed=True,
    )
    event = SimpleNamespace(
        **vars(_engine_call("goose#edit", tool="edit")), child_low_fidelity=False, request_id="r1"
    )
    seen = []
    with (
        patch.object(chat_runner, "_operator_confirms_call", lambda s, e: False),
        patch.object(harness, "operator_confirms_declared", lambda s, e: seen.append(e) or True),
    ):
        assert asyncio.run(crew_api_unattended.approve_listed_call(turn, event, False, {})) == ""
    assert seen == [event]


# --- An operator confirm pattern that lands while a call is being approved -----------

#: A listed call and the ``hooks.confirm_tools`` pattern that names it.
CONFIRMED = [
    pytest.param(_call("fs_write"), "fs_write", id="built-in"),
    pytest.param(_call("list_issues", server="tracker"), "@tracker/*", id="mcp"),
    # Antigravity's id reaches the pattern only through the name it stands for.
    pytest.param(_engine_call("antigravity#edit_file"), "fs_write", id="engine-own-id"),
]


def _confirms(hooks: HookManager, *patterns: str):
    """What installs *patterns* in *hooks*, as the config watcher does on a reload."""
    return lambda: hooks.reload(HooksConfig(confirm_tools=list(patterns)))


def _writing_grant(store, app) -> str:
    app.declared = [*SCOPES, WRITE, MCP_TOOL]
    return _grant(store, *SCOPES, WRITE, MCP_TOOL)


@pytest.mark.parametrize(("call", "pattern"), CONFIRMED)
def test_a_confirm_pattern_that_lands_during_the_audit_asks_the_owner(
    store, app, call, pattern
) -> None:
    grant_id, hooks, reached = _writing_grant(store, app), HookManager(), []
    client = _Client(before_lock=lambda: reached.append("transport"))
    answer, rows = _direct(
        store, grant_id, client, _confirms(hooks, pattern), call=call, hooks=hooks
    )
    assert (answer, client.sent) == ("", 0)
    assert rows == [("auto_approved", False), ("auto_approve_declined", True)]
    assert reached == []  # the reread after the row holds it, before any approval is sent


@pytest.mark.parametrize(("call", "pattern"), CONFIRMED)
def test_a_confirm_pattern_that_lands_after_the_last_read_asks_the_owner(
    store, app, call, pattern
) -> None:
    grant_id, hooks = _writing_grant(store, app), HookManager()
    client = _Client(before_lock=_confirms(hooks, pattern))
    answer, rows = _direct(store, grant_id, client, call=call, hooks=hooks)
    assert (answer, client.sent) == ("", 0)
    assert rows == [("auto_approved", False), ("auto_approve_declined", True)]


@pytest.mark.parametrize("when", ["during_the_audit", "before_the_write_lock"])
@pytest.mark.parametrize(("call", "pattern"), CONFIRMED)
def test_a_confirm_pattern_for_another_tool_lets_the_call_through(
    store, app, call, pattern, when
) -> None:
    grant_id, hooks = _writing_grant(store, app), HookManager()
    land, nothing = _confirms(hooks, "web_fetch", "@other/*"), lambda: None
    on_audit, before_lock = (land, nothing) if when == "during_the_audit" else (nothing, land)
    client = _Client(before_lock=before_lock)
    answer, rows = _direct(store, grant_id, client, on_audit, call=call, hooks=hooks)
    assert (answer, client.sent, rows) == ("approved", 1, [("auto_approved", False)])


def test_a_confirm_list_that_cannot_be_matched_under_the_lock_asks_the_owner(store, app) -> None:
    grant_id, hooks = _grant(store), HookManager()
    broken = SimpleNamespace(confirm_tools_unknown=False, confirm_tools=[None])
    client = _Client(before_lock=lambda: hooks.reload(broken))
    answer, rows = _direct(store, grant_id, client, hooks=hooks)
    assert (answer, client.sent) == ("", 0)
    assert rows == [("auto_approved", False), ("auto_approve_declined", True)]


def _torn_overlay(monkeypatch, tmp_path, text: str) -> None:
    """The watcher rides out a torn ``config.local.json``: it keeps the settings it had,
    flags them degraded, and builds no hooks config, so only the file shows *text*."""
    home = tmp_path / "kirocrew-home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.local.json").write_text(text, encoding="utf-8")
    degraded = frozenset({DEGRADED_WHOLE_CONFIG})
    live_config.watch().prime(replace(KiroCrewConfig(), _degraded_sections=degraded))


@contextlib.contextmanager
def _file_reads(monkeypatch):
    """Every path opened or looked up while this is entered."""
    seen: list[str] = []

    def recorded(real):
        def call(path, *args, **kwargs):
            seen.append(str(path))
            return real(path, *args, **kwargs)

        return call

    with monkeypatch.context() as patched:
        for module, name in ((builtins, "open"), (io, "open"), (os, "open"), (os, "stat")):
            patched.setattr(module, name, recorded(getattr(module, name)))
        yield seen


@pytest.mark.parametrize("degraded", [False, True])
@pytest.mark.parametrize(("call", "pattern"), CONFIRMED)
def test_the_check_under_the_write_lock_reads_no_file(
    store, app, monkeypatch, tmp_path, call, pattern, degraded
) -> None:
    grant_id, hooks = _writing_grant(store, app), HookManager(HooksConfig(confirm_tools=["x"]))
    if degraded:
        # No file names the confirm list, so the call is approved after reading them.
        _torn_overlay(monkeypatch, tmp_path, '{"skills": {},}')
    full: list[str] = []
    locked: list[str] = []

    class _Watched(_Client):
        async def approve_tool(self, request_id, *, withdraw_if=None, deny_waivers=frozenset()):
            state = SimpleNamespace(context_builder=SimpleNamespace(hooks=hooks))
            with _file_reads(monkeypatch) as seen:
                assert chat_runner._operator_confirms_call(state, call) is False
            full.extend(seen)
            with _file_reads(monkeypatch) as seen:
                assert withdraw_if() is False
                hooks.reload(HooksConfig(confirm_tools=[pattern]))
                assert withdraw_if() is True
            locked.extend(seen)
            return await super().approve_tool(request_id, withdraw_if=withdraw_if)

    client = _Watched()
    answer, _rows = _direct(store, grant_id, client, call=call, hooks=hooks)
    assert (answer, client.sent) == ("", 0)
    assert locked == []
    # The check off the loop does read the files then, so the recorder sees such a read.
    assert any(path.endswith("config.local.json") for path in full) is degraded


def test_a_torn_edit_naming_the_list_during_the_audit_asks_the_owner(
    store, app, monkeypatch, tmp_path
) -> None:
    grant_id, reached = _grant(store), []
    client = _Client(before_lock=lambda: reached.append("transport"))
    torn = '{"hooks": {"confirm_tools": ["fs_read"]},}'
    answer, rows = _direct(
        store, grant_id, client, lambda: _torn_overlay(monkeypatch, tmp_path, torn)
    )
    assert (answer, client.sent, reached) == ("", 0, [])
    assert rows == [("auto_approved", False), ("auto_approve_declined", True)]


def test_a_torn_edit_after_the_last_read_lets_at_most_the_call_in_flight_through(
    store, app, monkeypatch, tmp_path
) -> None:
    """The known limit, pinned: only the file shows a torn edit's pattern, and no file is
    read under the write lock, so the call at the send passes and the next one asks."""
    grant_id = _grant(store)
    torn = '{"hooks": {"confirm_tools": ["fs_read"]},}'
    in_flight = _Client(before_lock=lambda: _torn_overlay(monkeypatch, tmp_path, torn))
    assert _direct(store, grant_id, in_flight)[0] == "approved" and in_flight.sent == 1
    following = _Client()
    assert _direct(store, grant_id, following) == ("", [])
    assert following.sent == 0
