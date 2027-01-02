"""A session that belongs to a local grant: its turn takes no auto-approval, and it
runs as a Bot only when the grant may run that Bot.

Each test stamps the grant's claim on a slot the way ``crew_api_auth`` stamps it on a
request; the route that creates such a session has ``test_crew_api_grant_turn.py``. The approval harness is the one
``test_card_turn_untrusted.py`` uses; the Bot harness is the one
``test_app_session_bot_identity.py`` uses.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from chat_agent_selection_helpers import _finished, _turn_state
from chat_runner_coverage_helpers import (
    _complete,
    _permission,
    _runner_state,
    _set_stream,
    _settle,
    _slot,
)
from chat_test_helpers import drain_background_tasks
from test_app_session_bot_identity import PRIVATE_BOT, _add_bots, _assert_nothing_of_a_bot

from kiro_crew.dashboard import (
    card_send,
    chat_runner,
    crew_api_app_turn,
    crew_api_auth,
    crew_api_grant_engine,
    crewmate_approval,
)
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import (
    slot_ownership,
)
from kiro_crew.dashboard.chat_turn import app_agent_binding
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.state_parts.dashboard_services import approval_timeout_for

GRANT = "grt_0123456789abcdef"
CLAIM = f"{crew_api_auth.APP_CREDENTIAL_APP_PREFIX}{GRANT}"
_LS = json.dumps({"command": "ls -la"})
#: Two values to tell the windows apart; nothing waits on either.
_UNATTENDED_WINDOW = 180
_ATTENDED_WINDOW = 7200


def test_the_claim_on_a_request_and_on_a_session_is_one_prefix():
    assert crew_api_auth.APP_CREDENTIAL_APP_PREFIX == crew_api_app_turn.LOCAL_GRANT_APP_PREFIX


@pytest.mark.parametrize(
    ("owner", "grant"),
    [(CLAIM, GRANT), ("notely", ""), ("", ""), (None, "")],
)
def test_only_a_local_grants_session_names_a_grant(owner, grant):
    assert crew_api_app_turn.grant_of(SimpleNamespace(_app=owner)) == grant


ROSTER = {PRIVATE_BOT: "member-1", "writer": "member-2"}


def _bindings(name: str = PRIVATE_BOT, kind: str = "member", execution=None) -> SimpleNamespace:
    return SimpleNamespace(selection_kind=kind, resolved_alias=name, execution_context=execution)


@pytest.fixture
def may_run(monkeypatch) -> Mock:
    """The grant store, answering which Bots a grant may run a turn with."""
    store = Mock(spec=["bots_a_turn_may_run"])
    store.bots_a_turn_may_run.return_value = [PRIVATE_BOT]
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return store


@pytest.fixture
def roster(monkeypatch) -> None:
    monkeypatch.setattr(la, "bot_identities", lambda config: dict(ROSTER))


@pytest.mark.asyncio
async def test_a_grants_session_may_run_a_bot_the_grant_may_run(may_run, roster):
    slot = SimpleNamespace(_app=CLAIM, key="resp-g-0123")

    assert await crew_api_app_turn.runs_listed_bot(slot, _bindings(), object()) is True
    may_run.bots_a_turn_may_run.assert_called_once_with(GRANT, ROSTER)
    # A record of the same member keeps the answer.
    recorded = _bindings(execution=SimpleNamespace(member_id="member-1"))
    assert await crew_api_app_turn.runs_listed_bot(slot, recorded, object()) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bindings",
    [
        _bindings("writer"),
        _bindings(kind="template"),
        _bindings(""),
        _bindings(execution=SimpleNamespace(member_id="member-2")),
        None,
    ],
    ids=["another-bot", "a-template", "no-name", "a-record-of-another-member", "no-bindings"],
)
async def test_a_grants_session_may_run_nothing_else(may_run, roster, bindings):
    slot = SimpleNamespace(_app=CLAIM, key="resp-g-0123")

    assert await crew_api_app_turn.runs_listed_bot(slot, bindings, object()) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["notely", ""])
async def test_a_session_of_no_grant_is_never_answered_yes(may_run, roster, owner):
    slot = SimpleNamespace(_app=owner, key="resp-0123")

    assert await crew_api_app_turn.runs_listed_bot(slot, _bindings(), object()) is False
    may_run.bots_a_turn_may_run.assert_not_called()


@pytest.mark.asyncio
async def test_a_grant_record_or_a_config_that_cannot_be_read_gives_no_bot(may_run, roster):
    slot = SimpleNamespace(_app=CLAIM, key="resp-g-0123")

    assert await crew_api_app_turn.runs_listed_bot(slot, _bindings(), None) is False
    may_run.bots_a_turn_may_run.side_effect = OSError("unreadable")
    assert await crew_api_app_turn.runs_listed_bot(slot, _bindings(), object()) is False


def test_the_bot_identity_refusal_stands_unless_the_grant_may_run_the_bot(monkeypatch):
    monkeypatch.setattr(slot_ownership, "sel", lambda: MagicMock())
    slot = MagicMock(_app=CLAIM, key="resp-1", agent=PRIVATE_BOT)
    bindings = _bindings()
    # A Bot on a store of its own: what ``selects_bot_identity`` calls a Bot's own.
    bindings.kiro_agent = "kirocrew"
    bindings.memory_store_name = "member-reviewer"

    assert app_agent_binding._refuse_app_bot_turn(slot, bindings, granted=True) is False
    slot.append.assert_not_called()
    assert app_agent_binding._refuse_app_bot_turn(slot, bindings) is True
    assert slot.append.call_args.args[1] == app_agent_binding.LOCAL_GRANT_TURN_REFUSAL


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_a_grants_turn_runs_as_a_bot_only_when_the_grant_lists_it(
    tmp_path, monkeypatch, may_run, listed
):
    """Through turn admission, on a real Bot record: the listed Bot's turn starts and
    answers; with the Bot out of the grant's range the same turn is refused."""
    await asyncio.to_thread(_add_bots, monkeypatch)
    may_run.bots_a_turn_may_run.return_value = [PRIVATE_BOT] if listed else []
    monkeypatch.setattr(crew_api_grant_engine, "refuse_turn", AsyncMock(return_value=False))
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("resp-g-1", agent=PRIVATE_BOT, app=CLAIM)
    monkeypatch.setattr(slot_ownership, "sel", lambda: MagicMock())

    await _finished(chat_runner._run_chat(state, slot, "hi"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")

    refusals = [m["content"] for m in slot.messages if m["role"] == "error"]
    answers = [m["content"] for m in slot.messages if m["role"] == "assistant"]
    if listed:
        assert (refusals, answers) == ([], ["The task is complete."])
        state.sessions.get_or_create.assert_awaited()
    else:
        assert (refusals, answers) == ([app_agent_binding.LOCAL_GRANT_TURN_REFUSAL], [])
        await _assert_nothing_of_a_bot(state, slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [CLAIM, "shop"], ids=["local-grant", "installed-app"])
async def test_a_grants_session_cannot_fall_back_to_a_template(
    tmp_path, monkeypatch, may_run, owner, caplog
):
    """A deleted Bot's same-named template cannot inherit the grant's turn."""
    from kiro_crew.config.loader import KiroCrewConfig

    await asyncio.to_thread(_add_bots, monkeypatch)
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    del cfg.agents[PRIVATE_BOT]
    await asyncio.to_thread(cfg.save)
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("resp-g-1", agent=PRIVATE_BOT, app=owner)
    monkeypatch.setattr(slot_ownership, "sel", lambda: MagicMock())
    # Isolate identity admission: engine availability must not hide a template turn.
    monkeypatch.setattr(crew_api_grant_engine, "refuse_turn", AsyncMock(return_value=False))

    await _finished(chat_runner._run_chat(state, slot, "hi"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")

    refusals = [m["content"] for m in slot.messages if m["role"] == "error"]
    answers = [m["content"] for m in slot.messages if m["role"] == "assistant"]
    if owner == CLAIM:
        await _assert_nothing_of_a_bot(state, slot)
        assert (refusals, answers) == ([app_agent_binding.LOCAL_GRANT_TURN_REFUSAL], [])
        assert "does not select a Bot its local grant may run" in caplog.text
        assert "selects a Bot's own memory store" not in caplog.text
    else:
        assert (refusals, answers) == ([], ["The task is complete."])
        state.sessions.get_or_create.assert_awaited_once()
    may_run.bots_a_turn_may_run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("paused", [False, True])
async def test_a_turn_let_in_before_the_owners_pause_does_not_run(tmp_path, monkeypatch, paused):
    """The real grant store and turn admission together: the request passed token auth
    while its grant was active, and the owner pauses the grant before the turn is
    admitted. Left active, the same turn runs."""
    from test_local_authorization import ASK, ISSUER, REDIRECT, SUBJECT, VERIFIER, Clock

    from kiro_crew.config.loader import KiroCrewConfig

    await asyncio.to_thread(_add_bots, monkeypatch)
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    clock = Clock()
    store = la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32, clock)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    member_ids = la.bot_identities(await asyncio.to_thread(KiroCrewConfig.load))
    scopes = ["responses:write", "bots:chat"]
    query = {**ASK, "scope": " ".join(scopes)}
    _, view = store.authorize(query, bots=[PRIVATE_BOT])
    request_id = str(view["request_id"])
    store.decide(
        request_id, True, scopes, bots=[PRIVATE_BOT], identities=member_ids, caller=SUBJECT
    )
    clock.now += la.POLL_INTERVAL_SECS
    _, location = store.authorize({**query, "request_id": request_id}, bots=[PRIVATE_BOT])
    code = location.split("code=")[1].split("&")[0]
    tokens = store.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    grant_id = tokens["grant_id"]
    # Token auth lets the request in: the grant is active.
    assert store.verify(tokens["access_token"]).paused is False
    monkeypatch.setattr(crew_api_grant_engine, "refuse_turn", AsyncMock(return_value=False))
    state = _turn_state(tmp_path, monkeypatch)
    claim = f"{crew_api_auth.APP_CREDENTIAL_APP_PREFIX}{grant_id}"
    slot = state.get_or_create_slot("resp-g-1", agent=PRIVATE_BOT, app=claim)
    monkeypatch.setattr(slot_ownership, "sel", lambda: MagicMock())
    if paused:
        _, newly_paused = store.update(grant_id, pause=True, bots=None, caller=SUBJECT)
        assert newly_paused is True

    await _finished(chat_runner._run_chat(state, slot, "hi"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")

    refusals = [m["content"] for m in slot.messages if m["role"] == "error"]
    answers = [m["content"] for m in slot.messages if m["role"] == "assistant"]
    if paused:
        assert (refusals, answers) == ([app_agent_binding.LOCAL_GRANT_TURN_REFUSAL], [])
        await _assert_nothing_of_a_bot(state, slot)
    else:
        assert (refusals, answers) == ([], ["The task is complete."])


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/clear", "/workflow", "  /agent kiro_default"])
async def test_an_apps_text_that_reads_as_a_command_runs_none(tmp_path, monkeypatch, text):
    """The text is judged as a turn, which this grant's session is refused: a command
    would have answered before admission and left no refusal."""
    await asyncio.to_thread(_add_bots, monkeypatch)
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("resp-1", agent=PRIVATE_BOT, app=CLAIM)
    monkeypatch.setattr(slot_ownership, "sel", lambda: MagicMock())

    await _finished(chat_runner._run_chat(state, slot, text), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")

    assert slot.agent == PRIVATE_BOT
    refusals = [m["content"] for m in slot.messages if m["role"] == "error"]
    assert refusals == [app_agent_binding.LOCAL_GRANT_TURN_REFUSAL]


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [CLAIM, ""], ids=["local-grant", "owners-session"])
async def test_an_apps_text_carries_none_of_the_persons_authority(
    tmp_path, monkeypatch, may_run, owner
):
    """Whatever the dispatch says, a grant's turn is not the person's: it is the app's
    in the session's log, arms no loop and passes no person-only directive gate, and
    its text attaches no picture and starts no sign-in. The owner's session keeps all
    of it for the same call."""
    from kiro_crew.directive_origin import USER_ORIGIN_DIRECTIVES, user_origin_gate_admits

    await asyncio.to_thread(_add_bots, monkeypatch)
    monkeypatch.setattr(crew_api_grant_engine, "refuse_turn", AsyncMock(return_value=False))
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("resp-g-1", agent=PRIVATE_BOT, app=owner)
    monkeypatch.setattr(slot_ownership, "sel", lambda: MagicMock())
    opened = []
    real_open = chat_runner._turn_open

    async def _open(turn):
        flow = await real_open(turn)
        # The turn's end clears the slot's marks, so they are read as it opened.
        opened.append((turn, turn.slot._turn_user_sent, turn.slot._turn_owner_sent))
        return flow

    monkeypatch.setattr(chat_runner, "_turn_open", _open)
    claims = {"_directive_user_origin": True, "_directive_owner_origin": True}
    claims["_directive_channel_origin"] = False

    await _finished(chat_runner._run_chat(state, slot, "hi", **claims), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")

    ((turn, user_sent, owner_sent),) = opened
    person = owner == ""
    assert [m["content"] for m in slot.messages if m["role"] == "assistant"] == [
        "The task is complete."
    ]
    assert turn._crew_log_actor == ("user" if person else "app")
    assert (turn._directive_user_origin, turn._directive_owner_origin) == (person, person)
    assert (user_sent, owner_sent) == (person, person)
    # What ``session_directive_apply`` reads: ``self_arm_ok`` and the person-only gate.
    kind = sorted(USER_ORIGIN_DIRECTIVES)[0]
    key = effective_session_key(slot)
    admits = user_origin_gate_admits(kind, key, producer_is_user_facing=turn._directive_user_origin)
    assert admits is person
    assert (turn._text_injected, turn._message_is_typed) == (not person, person)


@pytest.mark.asyncio
async def test_a_grants_session_does_not_run_as_a_bot(tmp_path, monkeypatch):
    """Fail closed: with no grant record to read, a grant's session starts no Bot's turn."""
    await asyncio.to_thread(_add_bots, monkeypatch)
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("resp-1", agent=PRIVATE_BOT, app=CLAIM)
    monkeypatch.setattr(slot_ownership, "sel", lambda: MagicMock())

    await _finished(chat_runner._run_chat(state, slot, "hi"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")

    await _assert_nothing_of_a_bot(state, slot)
    assert not [m for m in slot.messages if m["role"] == "assistant"]
    refusals = [m["content"] for m in slot.messages if m["role"] == "error"]
    assert refusals == [app_agent_binding.LOCAL_GRANT_TURN_REFUSAL]


def test_a_grants_session_waits_for_an_approval_as_an_attended_one_does():
    state = SimpleNamespace()
    state._BACKGROUND_APPROVAL_TIMEOUT_SECS = _UNATTENDED_WINDOW
    state._APPROVAL_TIMEOUT = _ATTENDED_WINDOW
    grants = SimpleNamespace(unattended=True, _app=CLAIM)
    installed = SimpleNamespace(unattended=True, _app="notely")

    assert approval_timeout_for(state, grants) == float(_ATTENDED_WINDOW)
    assert approval_timeout_for(state, installed) == float(_UNATTENDED_WINDOW)


def test_a_grants_session_is_not_seeded_with_a_bots_profile_permissions(monkeypatch):
    monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda config, execution: "bot")
    seed = Mock()
    monkeypatch.setattr("kiro_crew.dashboard.handlers.members._seed_member_approval", seed)
    config = SimpleNamespace(agents={"bot": SimpleNamespace(approval_mode="trust")})

    grants = SimpleNamespace(_member_approval_seeded=False, _app=CLAIM)
    assert crewmate_approval.seed_for_turn(object(), grants, config, object()) is False
    seed.assert_not_called()
    # The control: the same Bot's own session is seeded.
    owners = SimpleNamespace(_member_approval_seeded=False, _app="")
    assert crewmate_approval.seed_for_turn(object(), owners, config, object()) is True
    seed.assert_called_once()


async def _one_permission_turn(state, client, slot) -> Mock:
    """One turn with one permission request; returns the spy on the card-turn mark."""
    _set_stream(client, [_permission(tool_input=_LS), _complete()])
    with (
        # Which engine the session runs on, its rule files and its projection are
        # test_crew_api_grant_engine's. Here the double stands for a KAS session
        # that was projected while its key was bound.
        patch.object(crew_api_grant_engine, "engine_refusal", return_value=""),
        patch.object(crew_api_grant_engine, "rule_file_refusal", return_value=""),
        patch.object(crew_api_grant_engine, "_session_held", return_value=True),
        patch.object(card_send, "card_turn", wraps=card_send.card_turn) as marked,
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch.object(chat_runner, "_name_grant_refusal_off_loop", new=AsyncMock(return_value=None)),
        patch.object(chat_runner, "_name_grant_refusal_for", new=AsyncMock(return_value=None)),
    ):
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)
    return marked


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "trust_reads", "trusted_pattern", "yolo"])
async def test_a_turn_on_a_grants_session_takes_no_auto_approval(
    tmp_path, monkeypatch, may_run, mode
):
    await asyncio.to_thread(_add_bots, monkeypatch)
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot.agent = PRIVATE_BOT
    slot._app = CLAIM
    if mode == "trust":
        slot._trust = True
    elif mode == "trust_reads":
        slot._trust_reads = True
    elif mode == "trusted_pattern":
        slot._trusted_patterns = {"ls*"}
    else:
        state.is_yolo_active = MagicMock(return_value=True)

    marked = await _one_permission_turn(state, client, slot)

    client.approve_tool.assert_not_awaited()
    assert len([m for m in slot.messages if m.get("role") == "permission"]) == 1
    # The session stores no policy a subagent would read as auto-approval.
    assert state.sessions.set_approval_policy.call_args.args[1] == ""
    # The session is marked as a card's is while the turn runs, which the spawn gate reads.
    # An app is not a chat's outside sender.
    marked.assert_called_once_with(effective_session_key(slot), outside_sender=False)


@pytest.mark.asyncio
async def test_the_same_turn_on_the_owners_session_is_auto_approved(tmp_path):
    """The control: without it the test above would pass for any reason."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._trust = True

    marked = await _one_permission_turn(state, client, slot)

    client.approve_tool.assert_awaited_once_with("req-cov-1")
    assert state.sessions.set_approval_policy.call_args.args[1] == "auto"
    marked.assert_not_called()


@pytest.mark.asyncio
async def test_the_owners_dashboard_still_lists_and_stops_a_grants_session(tmp_path, monkeypatch):
    """A grant's turn is another caller's on the Crew API routes only. Its session is
    a dashboard session of the owner's gateway: the owner's slot list names it and the
    owner's Stop ends its turn."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from test_app_token_stop_source import (
        _dashboard_state,
        _fences,
        _running,
        _stop_lines,
        _wire_route,
    )

    from kiro_crew.dashboard.chat_handlers import api_chat_slots

    key = crew_api_app_turn.GRANT_SLOT_PREFIX + "0" * 32
    state = _dashboard_state(tmp_path)
    slot = _running(state.get_or_create_slot(key, app=CLAIM))
    slot._dashboard_card_exempt = True  # as ``POST /v1/responses`` marks it
    lines = _fences(monkeypatch, state, events=[])
    app = _wire_route(state, app_name="")  # a caller with no app scope

    @web.middleware
    async def _the_owner(request, handler):
        request["user"] = "local-app"  # the owner, with no owner id configured
        return await handler(request)

    app.middlewares.append(_the_owner)
    app.router.add_get("/api/chat/slots", api_chat_slots)
    async with TestClient(TestServer(app)) as client:
        listed = await client.get("/api/chat/slots")
        rows = await listed.json()
        stopped = await client.post(f"/api/chat/slots/{key}/stop")
        answer = await stopped.json()

    assert listed.status == 200
    assert [(row["key"], row["running"]) for row in rows] == [(key, True)]
    assert (stopped.status, answer) == (200, {"ok": True})
    (line,) = _stop_lines(lines)
    assert (line["metadata"]["slot"], line["metadata"]["via"]) == (key, "dashboard")
