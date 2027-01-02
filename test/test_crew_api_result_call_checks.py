"""Around the result call of a ``json_schema`` turn: who may still approve it, where its
confirm check runs, and what a Regenerate of the turn sends again."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from test_acp_tool_identity import _stub_state
from test_conductor_own_child_approval import _event as _child_event
from test_conductor_own_child_approval import _state as _child_state
from test_crew_api_app_credential import CHALLENGE, CLIENT, ISSUER, REDIRECT, VERIFIER
from test_crew_api_responses_json_schema import (  # noqa: F401 -- a fixture among them
    FORMAT,
    _approval_turn,
    _call,
    _nobody_must_ask,
)
from test_crew_api_unattended import (  # noqa: F401 -- fixtures but for the first two
    APP,
    _grant,
    app,
    audit,
    clock,
    preview,
    store,
)

from kiro_crew.apps import crew_api_grant
from kiro_crew.dashboard import chat_runner, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_structured_output as structured
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard.chat_turn import tool_approval
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY
from kiro_crew.permission_floor import ApprovalWithdrawn

FORMAT_READ = structured.parse_format(FORMAT)


BOT, OTHER_BOT = "reviewer", "writer"
ROSTER = {BOT: "member-1", OTHER_BOT: "member-2"}
OWNER = "U_HOST_OWNER"


class _Withdrawing:
    """A transport that reads *withdraw_if* last, as the ACP client does. *before* runs
    right before that the first time, once every check off the loop is over."""

    def __init__(self, before: Callable[[], Any] = lambda: None) -> None:
        self.before = before
        self.approved: list[str] = []

    async def approve_tool(self, request_id: str, *, withdraw_if: Any = None) -> bool:
        before, self.before = self.before, lambda: None
        before()
        if withdraw_if is not None and withdraw_if():
            raise ApprovalWithdrawn
        self.approved.append(request_id)
        return True


class _Grants:
    """Real grants of each kind in one real record, and what may happen to them."""

    def __init__(self, record: Any, now: Any, switch: dict[str, bool]) -> None:
        self.store, self.clock, self.preview = record, now, switch
        self.id, self.refresh_token = "", ""

    def local(self) -> crew_api_grant_turn.GrantTurn:
        scopes = ["responses:write", "bots:chat"]
        ask = {
            "response_type": "code",
            "client_id": CLIENT,
            "client_name": "Notely",
            "redirect_uri": REDIRECT,
            "scope": " ".join(scopes),
            "state": "xyz",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
        }
        bots = [BOT, OTHER_BOT]
        request_id = str(self.store.authorize(ask, bots=bots)[1]["request_id"])
        self.store.decide(request_id, True, scopes, bots=bots, identities=ROSTER, caller=OWNER)
        self.clock.now += la.POLL_INTERVAL_SECS
        _, location = self.store.authorize({**ask, "request_id": request_id}, bots=bots)
        code = parse_qs(urlsplit(location).query)["code"][0]
        tokens = self.store.exchange_code(CLIENT, code, REDIRECT, VERIFIER, ISSUER)
        self.id, self.refresh_token = tokens["grant_id"], tokens["refresh_token"]
        return crew_api_grant_turn.GrantTurn(self.id, ROSTER[BOT], "read")

    def installed(self) -> crew_api_grant_turn.GrantTurn:
        self.id = _grant(self.store)
        return crew_api_grant_turn.GrantTurn(self.id, ROSTER[BOT], "read")

    def remote(self) -> la.LocalCredential:
        terms = entry.EntryTerms(
            "Phone", ["responses:write"], [], {}, kind=la.KIND_OWNER_REMOTE, days=1
        )
        view, client_id, _secret = entry.create(self.store, terms, caller=OWNER)
        self.id = view["grant_id"]
        return la.LocalCredential(
            client_id=client_id,
            grant_id=self.id,
            scopes=frozenset(terms.scopes),
            namespace=la.NAMESPACE,
            kind=la.KIND_OWNER_REMOTE,
            expires_at=view["expires_at"],
        )

    def edit(self, **fields: Any) -> None:
        """Write *fields* into the grant's record."""
        with la._LOCK:
            state = self.store._load()
            state["grants"][self.id].update(fields)
            self.store._save(state, self.clock())

    def nothing(self) -> None:
        pass

    def pause(self) -> None:
        self.store.update(self.id, pause=True, bots=None, caller=OWNER)

    def revoke(self) -> None:
        self.store.revoke_grant(self.id, caller=OWNER)

    def run_out(self) -> None:
        self.clock.now += la.REFRESH_MAX_SECS + 1

    def bot_taken(self) -> None:
        self.store.update(self.id, pause=False, bots=[OTHER_BOT], caller=OWNER)

    def other_bot_taken(self) -> None:
        self.store.update(self.id, pause=False, bots=[BOT], caller=OWNER)

    def scope_taken(self) -> None:
        self.edit(scopes=["bots:chat"])

    def folder_taken(self) -> None:
        self.edit(workspace_roots=[{"path": "/elsewhere"}])

    def preview_off(self) -> None:
        self.preview["on"] = False

    def app_written(self) -> None:
        crew_api_grant.after_record_write(APP, True)

    def app_being_written(self) -> None:
        crew_api_grant.record_writer_began(APP)

    def renew(self) -> None:
        entry.renew(self.store, self.id, 1, caller=OWNER)

    def refresh(self) -> None:
        self.store.refresh(CLIENT, self.refresh_token, "", ISSUER)

    def rate_limit(self) -> None:
        self.store.update(self.id, pause=False, bots=None, rate_limit=5, caller=OWNER)


@pytest.fixture
def grants(store, clock, app, preview, monkeypatch) -> _Grants:  # noqa: F811
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda _cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    monkeypatch.setattr(crew_api_grant, "ticked_bot_names", lambda _name, _now_is: [BOT])
    monkeypatch.setattr(entry, "sel", lambda: Mock(spec=["log_api_access"]))
    return _Grants(store, clock, preview)


@pytest.fixture
def rows(_nobody_must_ask, monkeypatch) -> list[str]:  # noqa: F811
    """The outcome of each audit row of a result call."""
    written: list[str] = []

    def _log(*_args: Any, outcome: str, **_kwargs: Any) -> None:
        written.append(outcome)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_tool_invocation=_log))
    return written


async def _answer(grant: Any, before: Callable[[], Any]) -> tuple[str, list[str]]:
    """What the result call of a turn of *grant* is answered, and what was approved."""
    turn, _client = _approval_turn(result=False)
    structured.attach(turn.slot, FORMAT_READ, grant)
    turn.client = _Withdrawing(before)
    return await structured.approve_result_call(turn, _call(), False, {}), turn.client.approved


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("local", "pause"),
        ("local", "revoke"),
        ("local", "run_out"),
        ("local", "bot_taken"),
        ("local", "scope_taken"),
        ("installed", "pause"),
        ("installed", "preview_off"),
        ("installed", "app_being_written"),
        ("remote", "pause"),
        ("remote", "revoke"),
        ("remote", "run_out"),
    ],
)
async def test_what_ends_the_grants_turn_takes_the_approval_back(
    grants, rows, kind, change
) -> None:
    grant = getattr(grants, kind)()
    # With nothing changed, the same call is approved.
    assert await _answer(grant, grants.nothing) == ("approved", ["req-1"])
    rows.clear()
    assert await _answer(grant, getattr(grants, change)) == ("", [])
    assert rows == ["auto_approved", "auto_approve_declined"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "change"), [("local", "refresh"), ("local", "rate_limit"), ("remote", "renew")]
)
async def test_a_write_that_changes_no_turn_leaves_the_approval(
    grants, rows, monkeypatch, kind, change
) -> None:
    """The last check reads no file: it runs under the transport's write lock."""
    grant = getattr(grants, kind)()

    def _no_read() -> Any:
        raise AssertionError("the grant record was read")

    def _change() -> None:
        getattr(grants, change)()
        monkeypatch.setattr(grants.store, "_read", _no_read)

    assert await _answer(grant, _change) == ("approved", ["req-1"])
    assert rows == ["auto_approved"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("local", "other_bot_taken"),
        # This turn works in no folder.
        ("local", "folder_taken"),
        ("installed", "app_written"),
    ],
)
async def test_an_approval_taken_back_is_sent_again_when_the_turn_may_still_run(
    grants, rows, kind, change
) -> None:
    grant = getattr(grants, kind)()
    assert await _answer(grant, getattr(grants, change)) == ("approved", ["req-1"])
    assert rows == ["auto_approved"]


@pytest.mark.asyncio
async def test_a_record_written_at_each_send_leaves_the_call_to_the_owner(grants, rows) -> None:
    sent: list[str] = []

    class _Busy:
        async def approve_tool(self, request_id: str, *, withdraw_if: Any = None) -> bool:
            sent.append(request_id)
            grants.app_written()
            assert withdraw_if()
            raise ApprovalWithdrawn

    turn, _client = _approval_turn(result=False)
    structured.attach(turn.slot, FORMAT_READ, grants.installed())
    turn.client = _Busy()
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""
    assert sent == ["req-1", "req-1"]
    assert rows == ["auto_approved", "auto_approve_declined"]


@pytest.mark.asyncio
@pytest.mark.parametrize("roster", [{}, {BOT: "member-9"}])
async def test_a_bot_deleted_while_the_audit_row_is_written_has_no_call_approved(
    grants, _nobody_must_ask, monkeypatch, roster  # noqa: F811
) -> None:
    """The grant's record says nothing of it, so the roster is read after the row."""
    grant = grants.local()
    written: list[str] = []

    def _log(*_args: Any, outcome: str, **_kwargs: Any) -> None:
        written.append(outcome)
        monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda _cfg: dict(roster))

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_tool_invocation=_log))
    assert await _answer(grant, grants.nothing) == ("", [])
    assert written == ["auto_approved", "auto_approve_declined"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["bot_taken", "run_out", "unreadable"])
async def test_a_grant_that_ended_before_the_check_approves_nothing(
    grants, rows, monkeypatch, change
) -> None:
    grant = grants.local()
    if change == "unreadable":
        monkeypatch.setattr(grants.store, "_read", Mock(side_effect=OSError("disk")))
    else:
        getattr(grants, change)()
    assert await _answer(grant, grants.nothing) == ("", [])
    assert rows == []


@pytest.mark.asyncio
async def test_the_owners_own_turn_reads_no_grant(rows, monkeypatch) -> None:
    monkeypatch.setattr(la, "gateway_local_authorization", Mock(side_effect=AssertionError))
    assert await _answer(None, lambda: None) == ("approved", ["req-1"])
    assert rows == ["auto_approved"]


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["confirm check", "audit row"])
async def test_a_request_answered_meanwhile_has_no_call_to_approve(
    _nobody_must_ask, monkeypatch, when  # noqa: F811
) -> None:
    turn, _client = _approval_turn()
    turn.client = _Withdrawing()
    written: list[str] = []

    def _confirms(*_args: Any) -> bool:
        if when == "confirm check":
            structured.detach(turn.slot)
        return False

    def _log(*_args: Any, outcome: str, **_kwargs: Any) -> None:
        written.append(outcome)
        structured.detach(turn.slot)

    monkeypatch.setattr(chat_runner, "_operator_confirms_call", _confirms)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_tool_invocation=_log))
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""
    assert turn.client.approved == []
    assert written == (
        [] if when == "confirm check" else ["auto_approved", "auto_approve_declined"]
    )


@pytest.mark.asyncio
async def test_a_transport_that_cannot_take_it_back_leaves_a_grants_call_to_the_owner(
    _nobody_must_ask,  # noqa: F811
) -> None:
    turn, client = _approval_turn(result=False)
    grant = crew_api_grant_turn.GrantTurn("grt_1", ROSTER[BOT], "read")
    structured.attach(turn.slot, FORMAT_READ, grant)
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""
    assert client.approved == []


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["result call", "own child", "approve for me"])
async def test_the_confirm_check_runs_off_the_loop(
    _nobody_must_ask, monkeypatch, who  # noqa: F811
) -> None:
    """It reads the config files on every call after a degraded config load."""
    from kiro_crew.agent_sdk import kas_approve_for_me
    from kiro_crew.dashboard import approve_for_me

    threads: list[int] = []

    def _confirms(*_args: Any) -> bool:
        threads.append(threading.get_ident())
        return False

    monkeypatch.setattr(chat_runner, "_operator_confirms_call", _confirms)
    if who == "result call":
        turn, client = _approval_turn()
        turn.client = client
        assert await structured.approve_result_call(turn, _call(), False, {}) == "approved"
    elif who == "own child":
        names = tool_approval._conductor_own_child_call.__globals__
        monkeypatch.setitem(names, "_targets_own_child", lambda *_args: True)
        monkeypatch.setitem(names, "_conductor_own_child_verbs_enabled", lambda: True)
        slot = SimpleNamespace(agent="kirocrew-conductor")
        allowed = tool_approval._conductor_own_child_call(None, slot, _call())
        assert (await allowed if asyncio.iscoroutine(allowed) else allowed) is True
    else:
        monkeypatch.setattr(kas_approve_for_me, "engine_supported", lambda: True)
        monkeypatch.setattr(approve_for_me, "owner_allows", lambda *_args: True)
        allowed = tool_approval._approve_for_me_allows(None, "dashboard:1", _call())
        assert (await allowed if asyncio.iscoroutine(allowed) else allowed) is True
    assert len(threads) == 1
    assert threads[0] != threading.get_ident()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["nothing", "child released", "caller changed"])
async def test_an_own_child_call_is_judged_again_after_the_confirm_check(
    monkeypatch, change
) -> None:
    state = _child_state()
    caller = state._slots["cond"]

    def _confirms(*_args: Any) -> bool:
        if change == "child released":
            state._slots["w-cond"]._created_by = ""
        elif change == "caller changed":
            caller.agent = "kirocrew"
        return False

    monkeypatch.setattr(chat_runner, "_operator_confirms_call", _confirms)
    names = tool_approval._conductor_own_child_call.__globals__
    monkeypatch.setitem(names, "_conductor_own_child_verbs_enabled", lambda: True)
    allowed = await tool_approval._conductor_own_child_call(state, caller, _child_event())
    assert allowed is (change == "nothing")


@pytest.mark.asyncio
@pytest.mark.parametrize("turned_off", [False, True])
async def test_approve_for_me_is_judged_after_the_wait_with_no_profile_read_on_the_loop(
    monkeypatch, turned_off
) -> None:
    from kiro_crew.agent_sdk import kas_approve_for_me
    from kiro_crew.dashboard import approve_for_me
    from kiro_crew.platform.governance_profiles import ProfileStore

    mode = {"on": True}
    walks: list[int] = []
    walk = ProfileStore._ensure_fresh

    def _walk(profiles: Any) -> bool:
        walks.append(threading.get_ident())
        return walk(profiles)

    def _confirms(*_args: Any) -> bool:
        mode["on"] = not turned_off
        return False

    def _owner_allows(_state: Any, session_key: str) -> bool:
        return not approve_for_me.profile_binds(session_key) and mode["on"]

    monkeypatch.setattr(ProfileStore, "_ensure_fresh", _walk)
    monkeypatch.setattr(chat_runner, "_operator_confirms_call", _confirms)
    monkeypatch.setattr(kas_approve_for_me, "engine_supported", lambda: True)
    monkeypatch.setattr(approve_for_me, "owner_allows", _owner_allows)
    allowed = await tool_approval._approve_for_me_allows(None, "dashboard:1", _call())
    assert allowed is not turned_off
    assert walks
    assert threading.get_ident() not in walks


async def _regenerate(tmp_path, content: str, *, injected: bool = True) -> tuple[int, Any, list]:
    """``(status, answer, prompts)`` of a Regenerate of the reply to a row of *content*."""
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("resp-1")
    slot._titled = True
    slot.append(
        "user", content, "msg msg-u", meta={TEXT_INJECTED_META_KEY: True} if injected else None
    )
    slot.append("assistant", "Done.", "msg msg-a")
    prompts: list[str] = []

    async def _ran(_state: Any, _slot: Any, prompt: str, **_kwargs: Any) -> None:
        prompts.append(prompt)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", _ran):
        async with TestClient(TestServer(_make_app(state))) as client:
            response = await client.post("/api/chat/slots/resp-1/regenerate")
            answer = await response.json()
            if slot.task is not None:
                await slot.task
    return response.status, answer, prompts


@pytest.mark.asyncio
async def test_a_regenerate_sends_the_request_without_the_line_that_names_the_tool(
    tmp_path,
) -> None:
    line = "\n\n" + structured.instruction(FORMAT_READ)
    status, answer, prompts = await _regenerate(tmp_path, "Review this change." + line)
    assert status == 200, answer
    assert prompts == ["Review this change."]


@pytest.mark.asyncio
async def test_a_typed_message_that_quotes_the_line_is_sent_as_it_is(tmp_path) -> None:
    typed = "What does this mean?\n\n" + structured.instruction(FORMAT_READ)
    status, answer, prompts = await _regenerate(tmp_path, typed, injected=False)
    assert status == 200, answer
    assert prompts == [typed]


@pytest.mark.asyncio
async def test_the_reply_to_the_second_attempt_is_not_regenerated(tmp_path) -> None:
    status, answer, prompts = await _regenerate(tmp_path, structured.NUDGE)
    assert (status, answer["code"]) == (400, "automated_turn_reply")
    assert prompts == []
