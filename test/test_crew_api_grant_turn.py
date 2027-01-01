"""``POST /v1/responses`` and ``GET /v1/models`` for an app credential of local
authorization: a turn with a Bot of its grant, on a session that belongs to the grant.

The route harness is ``test_crew_api_responses``'s: a stand-in for ``_run_chat`` that
writes rows to the slot the route made. Token auth is stood in for by a middleware
that sets what ``crew_api_auth`` sets for a verified credential.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_crew_api_responses import (  # noqa: F401 -- the autouse fixture registers by import
    OWNER,
    _contract_error,
    _hermetic_home,
    _Turn,
    _valid,
)

from kiro_crew.dashboard import crew_api_grant_turn, crew_api_instance
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.chat_regenerate import PERSON_REQUEST_META_KEY
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY
from kiro_crew.dashboard.crew_api_conversations import OWNER as OWNER_CALLER
from kiro_crew.dashboard.crew_api_conversations import Caller
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.local_authorization import LocalCredential
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.testing.wait import async_wait_until, await_until

PATH = "/v1/responses"
GRANT = "grt_0123456789abcdef"
OTHER_GRANT = "grt_fedcba9876543210"
BOT = "reviewer"
ROSTER = {BOT: "member-1", "writer": "member-2"}
ASK = {"model": BOT, "input": "hello from the app"}
CHAT = "responses:write bots:chat"
AS_OWNER = {"X-Test-User": OWNER}


def _as_grant(grant_id: str = GRANT, scopes: str = CHAT) -> dict[str, str]:
    return {
        "Authorization": f"Bearer test.{grant_id}.{scopes.replace(' ', '+')}",
        "X-Test-Grant": grant_id,
        "X-Test-Scopes": scopes,
    }


def _credential(grant_id: str, scopes: str) -> LocalCredential:
    return LocalCredential(
        client_id="notely-desktop",
        grant_id=grant_id,
        scopes=frozenset(scopes.split()),
        namespace="default",
    )


def _verify(token: str, **_expired_ok: bool) -> LocalCredential:
    """The credential of an :func:`_as_grant` token, as local authorization reads one."""
    _test, grant_id, scopes = token.split(".")
    return _credential(grant_id, scopes.replace("+", " "))


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stands in for token auth: the owner, or a verified app credential."""
    grant_id = request.headers.get("X-Test-Grant")
    if grant_id is None:
        request["user"] = request.headers.get("X-Test-User", "")
        request["app"] = ""
        return await handler(request)
    request["user"] = f"app:{grant_id}"
    request["app"] = f"local-grant:{grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = _credential(grant_id, request.headers["X-Test-Scopes"])
    return await handler(request)


@pytest.fixture
def grants(monkeypatch) -> Mock:
    """The grant store: grant ``GRANT`` may run ``BOT``, with memory setting ``read``."""
    names = ["bots_a_turn_may_run", "memory_setting", "holds_scope", "verify", "grant"]
    store = Mock(spec=[*names, "_working_grant"])
    store._working_grant.return_value = {"kind": "local", "status": "active"}
    store.verify.side_effect = _verify
    store.holds_scope.return_value = True
    store.grant.return_value = {"status": "active"}
    store.bots_a_turn_may_run.side_effect = lambda grant_id, now_is: (
        [BOT] if grant_id in (GRANT, OTHER_GRANT) else []
    )
    store.memory_setting.return_value = "read"
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    # ``test_crew_api_result_agents.py`` reads the agents' specs.
    can_answer = AsyncMock(return_value=frozenset())
    monkeypatch.setattr(crew_api_instance, "without_result_tool_off_loop", can_answer)
    monkeypatch.setattr(responses, "without_result_tool_off_loop", can_answer)
    return store


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch, grants):
    audit = Mock(spec=["log_api_access", "log_tool_invocation"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    monkeypatch.setattr(responses, "sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = OWNER

    async def _models() -> list[dict[str, Any]]:
        return [{"id": BOT}, {"id": "writer"}]

    async def _signed_in(*_args: Any, **_kwargs: Any) -> bool:
        return False  # this harness does not sign in through kiro-cli

    monkeypatch.setattr(responses, "usable_models_off_loop", _models)
    monkeypatch.setattr(responses, "rerun_signs_in_via_kiro_cli", _signed_in)
    turn = _Turn()
    monkeypatch.setattr(responses, "_run_chat", turn)
    app = web.Application(middlewares=[_identity])
    app["state"] = state
    crew_api.register(app)
    async with TestClient(TestServer(app)) as test_client:
        test_client.state = state
        test_client.audit = audit
        test_client.turn = turn
        test_client.grants = grants
        yield test_client


async def _ask(client, body: Any = None, headers: dict[str, str] | None = None):
    response = await client.post(
        PATH,
        json=ASK if body is None else body,
        headers=_as_grant() if headers is None else headers,
    )
    return response, await response.json()


# ── a grant's turn ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_runs_a_turn_with_a_bot_of_its_grant(client) -> None:
    response, body = await _ask(client)

    assert response.status == 200, body
    _valid("Response", body)
    assert (body["status"], body["model"]) == ("completed", BOT)
    assert body["output"][0]["content"][0]["text"] == "Done."
    # The session is the grant's: its name, its owner and its memory mode say so.
    (entered,) = client.turn.entered
    slot = entered["slot"]
    assert slot.key == "resp-g-" + body["id"].removeprefix("resp_")
    assert (slot._app, slot.agent, slot.memory_mode) == (f"local-grant:{GRANT}", BOT, "incognito")
    assert (slot.workspace, slot._workspace_from_bot) == ("default", False)
    assert [key for key in client.state._slots if key.startswith("resp-")] == []
    # At its admission, at its lease's first check and before its answer: one same question.
    asked = [call.args for call in client.grants.bots_a_turn_may_run.call_args_list]
    assert asked and all(args == (GRANT, ROSTER) for args in asked)
    # The turn's record and its conversation are the grant's, and nobody else's.
    record = await asyncio.to_thread(client.app[STORE_KEY].load, body["id"])
    assert record["created_by_grant"] == GRANT
    conversations = client.app[responses.CONVERSATIONS_KEY]
    conversation_id = body["conversation"]["id"]
    assert conversations.load(conversation_id, Caller(GRANT)) is not None
    assert conversations.load(conversation_id, OWNER_CALLER) is None
    assert conversations.load(conversation_id, Caller(OTHER_GRANT)) is None


@pytest.mark.asyncio
async def test_the_audit_row_names_the_grant_and_the_bots_member_and_no_text(client) -> None:
    response, body = await _ask(client)

    assert response.status == 200, body
    (row,) = [
        call.kwargs
        for call in client.audit.log_api_access.call_args_list
        if call.kwargs.get("operation") == responses.OPERATION
    ]
    assert (row["caller"], row["outcome"], row["source"]) == (f"app:{GRANT}", "allowed", "crew_api")
    slot_key = "resp-g-" + body["id"].removeprefix("resp_")
    assert row["resources"] == (
        f"response={body['id']} slot={slot_key} model={BOT} grant={GRANT} member=member-1"
    )
    assert "hello from the app" not in json.dumps(row)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setting", "mode"),
    [("read", "incognito"), ("none", "temporary"), ("read_write", "persistent")],
)
async def test_the_session_runs_in_the_mode_the_grants_memory_setting_names(
    client, setting, mode
) -> None:
    client.grants.memory_setting.return_value = setting

    response, body = await _ask(client)

    assert response.status == 200, body
    assert client.turn.entered[0]["slot"].memory_mode == mode


@pytest.mark.asyncio
async def test_the_owners_turn_is_as_it_was(client) -> None:
    response, body = await _ask(client, {"model": "writer", "input": "hi"}, AS_OWNER)

    assert response.status == 200, body
    slot = client.turn.entered[0]["slot"]
    assert slot.key == "resp-" + body["id"].removeprefix("resp_")
    assert (slot._app, slot.memory_mode) == ("", "persistent")
    assert slot._workspace_from_bot is True
    record = await asyncio.to_thread(client.app[STORE_KEY].load, body["id"])
    assert record["created_by_grant"] is None
    client.grants.bots_a_turn_may_run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [False, True], ids=["grant", "owner"])
async def test_only_the_owners_request_row_and_turn_carry_the_persons_authority(
    client, owner
) -> None:
    """A first turn of one message is plain text: the owner's row is unmarked as
    before, and an app's is marked injected, because the row is all a session reopened
    from History keeps of who wrote it. A second turn's row holds the earlier one and is
    marked as context: the owner's also keeps a person's authority, an app's never."""
    headers, body = (AS_OWNER, {"model": "writer", "input": "hi"}) if owner else (None, ASK)
    first, first_body = await _ask(client, body, headers)
    assert first.status == 200, first_body
    (single,) = [m for m in client.turn.entered[-1]["slot"].messages if m["role"] == "user"]
    apps = {TEXT_INJECTED_META_KEY, "cardOrigin", COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY}
    marks = {*apps, PERSON_REQUEST_META_KEY} & set(single.get("meta") or {})
    assert marks == (set() if owner else apps)
    assert all(single["meta"][key] is True for key in marks)
    if owner:  # no meta was passed, as before: at most the row id ``append`` mints
        assert set(single.get("meta") or {}) <= {"mid"}
    conversation = {**body, "conversation": first_body["conversation"]["id"]}

    again, again_body = await _ask(client, conversation, headers)

    assert again.status == 200, again_body
    entered = client.turn.entered[-1]
    (row,) = [m for m in entered["slot"].messages if m["role"] == "user"]
    assert row["meta"][TEXT_INJECTED_META_KEY] is True
    assert (PERSON_REQUEST_META_KEY in row["meta"]) is owner
    assert entered["kwargs"]["_directive_user_origin"] is owner


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/input_items", "/cancel", "?stream=true"])
async def test_a_conversationless_grant_turn_is_private_and_replays(client, monkeypatch, suffix):
    conversations = client.app[responses.CONVERSATIONS_KEY]
    monkeypatch.setattr(conversations, "create", Mock(side_effect=OSError("cannot create")))
    headers = {**_as_grant(), "Idempotency-Key": "conversationless"}
    response, body = await _ask(client, headers=headers)
    assert response.status == 200
    assert "conversation" not in body
    replay, replayed = await _ask(client, headers=headers)
    assert replay.status == 200 and replayed == body
    assert len(client.turn.entered) == 1
    read = await (client.post if suffix == "/cancel" else client.get)(
        f"{PATH}/{body['id']}{suffix}", headers=AS_OWNER
    )
    _contract_error(read, await read.json(), 404, "not_found")
    for caller in (AS_OWNER, _as_grant(OTHER_GRANT)):
        refused, refused_body = await _ask(
            client, {**ASK, "previous_response_id": body["id"]}, caller
        )
        _contract_error(refused, refused_body, 404, "not_found")
    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_an_owners_conversationless_kept_turn_still_reads(client, monkeypatch):
    conversations = client.app[responses.CONVERSATIONS_KEY]
    monkeypatch.setattr(conversations, "create", Mock(side_effect=OSError("cannot create")))
    response, body = await _ask(client, headers=AS_OWNER)
    assert response.status == 200 and "conversation" not in body
    read = await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)
    assert read.status == 200 and await read.json() == body
    items = await client.get(f"{PATH}/{body['id']}/input_items", headers=AS_OWNER)
    assert items.status == 200
    assert (await items.json())["data"][0]["content"][0]["text"] == ASK["input"]


# ── what starts no turn ──────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scopes", "wanted"),
    [("responses:write", "needs bots:chat"), ("bots:chat", "needs responses:write")],
)
async def test_a_credential_without_both_scopes_starts_no_turn(client, scopes, wanted) -> None:
    response, body = await _ask(client, headers=_as_grant(scopes=scopes))

    error = _contract_error(response, body, 403, "insufficient_scope")
    assert error["message"] == wanted
    assert client.turn.entered == []
    client.grants.bots_a_turn_may_run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["writer", "kirocrew", "nobody"])
async def test_a_bot_outside_the_grant_reads_as_a_name_nobody_has(client, model) -> None:
    """``writer`` is another Bot of the owner's and the owner's catalog lists it."""
    refused, refused_body = await _ask(client, {**ASK, "model": model})
    unknown, unknown_body = await _ask(client, {"model": "nobody", "input": "hi"}, AS_OWNER)

    error = _contract_error(refused, refused_body, 404, "model_not_found")
    assert error["message"] == unknown_body["error"]["message"]
    assert unknown.status == 404 and client.turn.entered == []


@pytest.mark.asyncio
async def test_a_bot_made_again_under_the_same_name_is_out_of_the_grant(client) -> None:
    """The store answers by member id: a name it does not list is not run."""
    client.grants.bots_a_turn_may_run.side_effect = None
    client.grants.bots_a_turn_may_run.return_value = []

    response, body = await _ask(client)

    _contract_error(response, body, 404, "model_not_found")
    assert client.turn.entered == []


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["roster", "record", "memory"])
async def test_a_roster_or_a_grant_record_that_cannot_be_read_starts_no_turn(
    client, monkeypatch, broken
) -> None:
    def _unreadable(*_args: Any) -> Any:
        raise OSError("unreadable")

    if broken == "roster":
        monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", _unreadable)
    elif broken == "record":
        client.grants.bots_a_turn_may_run.side_effect = _unreadable
    else:
        client.grants.memory_setting.side_effect = _unreadable

    response, body = await _ask(client)

    _contract_error(response, body, 503, "instance_unavailable")
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_request_too_large_to_keep_is_not_run_for_a_grant(client, monkeypatch) -> None:
    """Kept or not, the owner's runs; a grant's turn that is not kept could not be
    stopped when its grant is revoked."""
    monkeypatch.setattr(responses, "MAX_REQUEST_BYTES", 4)

    response, body = await _ask(client)
    owners, owners_body = await _ask(client, {"model": "writer", "input": "hello"}, AS_OWNER)

    _contract_error(response, body, 413, "payload_too_large")
    assert owners.status == 200, owners_body
    assert [entry["slot"]._app for entry in client.turn.entered] == [""]


# ── whose conversation ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_continues_its_own_conversation_and_no_other_callers(client) -> None:
    first, first_body = await _ask(client)
    owners, owners_body = await _ask(client, {"model": "writer", "input": "hi"}, AS_OWNER)
    assert (first.status, owners.status) == (200, 200), (first_body, owners_body)
    mine = first_body["conversation"]["id"]

    again, again_body = await _ask(client, {**ASK, "conversation": mine})
    by_turn, by_turn_body = await _ask(client, {**ASK, "previous_response_id": first_body["id"]})
    assert (again.status, by_turn.status) == (200, 200), (again_body, by_turn_body)
    assert again_body["conversation"]["id"] == by_turn_body["conversation"]["id"] == mine

    entered = len(client.turn.entered)
    refusals = [
        # Another grant, and the owner, name this grant's conversation and turn.
        await _ask(client, {**ASK, "conversation": mine}, _as_grant(OTHER_GRANT)),
        await _ask(
            client, {**ASK, "previous_response_id": first_body["id"]}, _as_grant(OTHER_GRANT)
        ),
        await _ask(client, {"model": "writer", "input": "hi", "conversation": mine}, AS_OWNER),
        # This grant names the owner's.
        await _ask(client, {**ASK, "conversation": owners_body["conversation"]["id"]}),
        await _ask(client, {**ASK, "previous_response_id": owners_body["id"]}),
    ]
    for refused, refused_body in refusals:
        _contract_error(refused, refused_body, 404, "not_found")
    assert len(client.turn.entered) == entered


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slot_owner", "caller", "found"),
    [
        ("", OWNER_CALLER, True),
        (f"local-grant:{GRANT}", Caller(GRANT), True),
        ("", Caller(GRANT), False),
        (f"local-grant:{GRANT}", OWNER_CALLER, False),
        (f"local-grant:{OTHER_GRANT}", Caller(GRANT), False),
    ],
)
async def test_a_running_turn_is_named_only_by_the_caller_that_started_it(
    slot_owner, caller, found
) -> None:
    response_id = "resp_" + "0" * 32
    running = {
        "slot": SimpleNamespace(_app=slot_owner),
        "response": {"conversation": {"id": "conv_" + "1" * 32}},
    }
    store = SimpleNamespace(live={response_id: running})
    conversations = SimpleNamespace(kept_turn=lambda _store, _id, _caller: None)

    if found:
        named = await responses._conversation_of({}, store, conversations, response_id, caller)
        assert named == "conv_" + "1" * 32
    else:
        with pytest.raises(responses.Refusal) as refused:
            await responses._conversation_of({}, store, conversations, response_id, caller)
        assert (refused.value.status, refused.value.code) == (404, "not_found")


# ── revoking ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_running_turn_of_a_grant_is_among_the_turns_its_revocation_stops(client) -> None:
    """``crew_api_response_cancel.stop_turns_of_grant`` finds a grant's turns by the
    owner of the running turn's session: the route's turn is found, the owner's is not."""
    from kiro_crew.dashboard.crew_api_app_turn import grant_of

    client.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(_ask(client))
    owners = asyncio.ensure_future(_ask(client, {"model": "writer", "input": "hi"}, AS_OWNER))
    live = client.app[STORE_KEY].live
    await async_wait_until(
        lambda: len(live) == 2, describe=lambda: f"{len(live)} of 2 turns are running"
    )
    try:
        assert sorted(grant_of(entry["slot"]) for entry in live.values()) == ["", GRANT]
    finally:
        client.turn.release.set()
        await await_until(asyncio.gather(asking, owners), what="both turns to end")


@pytest.mark.asyncio
async def test_a_grants_running_turn_is_not_read_by_the_owners_route(client) -> None:
    """Its record will be the grant's, which the owner's read does not serve; the
    running turn is no different. The owner's own running turn is the control."""
    client.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(_ask(client))
    owners = asyncio.ensure_future(_ask(client, {"model": "writer", "input": "hi"}, AS_OWNER))
    live = client.app[STORE_KEY].live
    await async_wait_until(
        lambda: len(live) == 2, describe=lambda: f"{len(live)} of 2 turns are running"
    )
    try:
        seen = {}
        for response_id, entry in list(live.items()):
            for path in (f"{PATH}/{response_id}", f"{PATH}/{response_id}/input_items"):
                read = await client.get(path, headers=AS_OWNER)
                seen.setdefault(entry["slot"]._app or "", []).append(read.status)
        assert seen == {"": [200, 200], f"local-grant:{GRANT}": [404, 404]}
        # Nor is it stopped there: the answer is 404 and the turn runs on.
        (theirs,) = [key for key, entry in live.items() if entry["slot"]._app]
        cancelled = await client.post(f"{PATH}/{theirs}/cancel", headers=AS_OWNER)
        assert cancelled.status == 404
        assert theirs in live and not live[theirs]["slot"].task.done()
    finally:
        client.turn.release.set()
        await await_until(asyncio.gather(asking, owners), what="both turns to end")


@pytest.mark.asyncio
async def test_a_running_conversation_is_busy_to_its_own_caller_and_absent_to_others(
    client,
) -> None:
    """Whether a turn runs in it is not told to another caller: a delete and a turn
    asked for in it are 404, where the caller's own running conversation is 409."""
    client.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(_ask(client))
    owners = asyncio.ensure_future(_ask(client, {"model": "writer", "input": "hi"}, AS_OWNER))
    live = client.app[STORE_KEY].live
    await async_wait_until(
        lambda: len(live) == 2, describe=lambda: f"{len(live)} of 2 turns are running"
    )
    try:
        seen = {}
        for entry in list(live.values()):
            conversation = entry["response"]["conversation"]["id"]
            deleted = await client.delete(f"/v1/conversations/{conversation}", headers=AS_OWNER)
            seen[entry["slot"]._app or ""] = (
                deleted.status,
                (await deleted.json())["error"]["code"],
            )
        assert seen == {
            "": (409, "response_in_progress"),
            f"local-grant:{GRANT}": (404, "not_found"),
        }
        # A turn asked for in it is answered the same way: busy to its own caller,
        # absent to every other one.
        by_slot = {
            entry["slot"]._app or "": entry["response"]["conversation"]["id"]
            for entry in live.values()
        }
        theirs, mine = by_slot[f"local-grant:{GRANT}"], by_slot[""]
        asked = [
            await _ask(
                client, {"model": "writer", "input": "hi", "conversation": theirs}, AS_OWNER
            ),
            await _ask(client, {**ASK, "conversation": theirs}, _as_grant(OTHER_GRANT)),
            await _ask(client, {**ASK, "conversation": mine}),
            await _ask(client, {**ASK, "conversation": theirs}),
            await _ask(client, {"model": "writer", "input": "hi", "conversation": mine}, AS_OWNER),
        ]
        assert [(r.status, b["error"]["code"]) for r, b in asked] == [
            (404, "not_found"),
            (404, "not_found"),
            (404, "not_found"),
            (409, "response_in_progress"),
            (409, "response_in_progress"),
        ]
        assert len(live) == 2
    finally:
        client.turn.release.set()
        await await_until(asyncio.gather(asking, owners), what="both turns to end")


# ── GET /v1/models ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_is_listed_the_bots_it_may_run_a_turn_with(client) -> None:
    listed = await client.get("/v1/models", headers=_as_grant())
    body = await listed.json()

    assert listed.status == 200, body
    assert [(row["id"], row["crew"]["kind"]) for row in body["data"]] == [(BOT, "bot")]


@pytest.mark.asyncio
async def test_an_app_without_bots_chat_is_listed_none(client) -> None:
    listed = await client.get("/v1/models", headers=_as_grant(scopes="responses:write bots:read"))

    assert (listed.status, (await listed.json())["data"]) == (200, [])
    client.grants.bots_a_turn_may_run.assert_not_called()


@pytest.mark.asyncio
async def test_a_roster_that_cannot_be_read_lists_nothing_and_says_so(client) -> None:
    client.grants.bots_a_turn_may_run.side_effect = OSError("unreadable")

    for path in ("/v1/models", "/v1/crew/capabilities"):
        listed = await client.get(path, headers=_as_grant())

        assert listed.status == 503, path
        assert (await listed.json())["error"]["code"] == "instance_unavailable"


@pytest.mark.asyncio
async def test_capabilities_names_the_bots_an_app_may_run_a_turn_with(client) -> None:
    told = await client.get("/v1/crew/capabilities", headers=_as_grant())
    without = await client.get(
        "/v1/crew/capabilities", headers=_as_grant(scopes="responses:write bots:read")
    )

    assert list((await told.json())["agents"]) == [BOT]
    assert (await without.json())["agents"] == {}


# ── Idempotency-Key on a grant's turn ────────────────────────────────────────

KEY = "retry-7f3a"


def _keyed(headers: dict[str, str]) -> dict[str, str]:
    return {**headers, "Idempotency-Key": KEY}


@pytest.mark.asyncio
async def test_a_grants_retry_with_the_same_key_and_body_answers_its_first_turn(client) -> None:
    first, one = await _ask(client, headers=_keyed(_as_grant()))
    again, two = await _ask(client, headers=_keyed(_as_grant()))

    assert (first.status, again.status) == (200, 200)
    assert two["id"] == one["id"] and two["status"] == "completed"
    assert len(client.turn.entered) == 1

    other, refused = await _ask(client, {**ASK, "input": "other"}, _keyed(_as_grant()))
    assert (other.status, refused["error"]["code"]) == (422, "idempotency_key_reused")
    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_grants_streamed_turn_is_streamed_again_to_that_grant_alone(client) -> None:
    def events(text: str) -> list[dict[str, Any]]:
        return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]

    body = {**ASK, "stream": True}
    first = await client.post(PATH, json=body, headers=_keyed(_as_grant()))
    told = events(await first.text())
    again = await client.post(PATH, json=body, headers=_keyed(_as_grant()))

    assert again.content_type == "text/event-stream"
    replayed = events(await again.text())
    assert replayed[0]["response"]["id"] == told[0]["response"]["id"]
    assert replayed[-1]["type"] == told[-1]["type"] == "response.completed"
    assert len(client.turn.entered) == 1
    # Another grant's same key is a key never sent: its own turn runs.
    theirs = await client.post(PATH, json=body, headers=_keyed(_as_grant(OTHER_GRANT)))
    assert events(await theirs.text())[0]["response"]["id"] != told[0]["response"]["id"]
    assert len(client.turn.entered) == 2


@pytest.mark.asyncio
async def test_a_grants_retry_while_its_turn_runs_is_409(client) -> None:
    client.turn.release = asyncio.Event()
    first = asyncio.ensure_future(_ask(client, headers=_keyed(_as_grant())))
    try:
        await await_until(client.turn.started, what="the turn started")
        busy, refused = await _ask(client, headers=_keyed(_as_grant()))
        assert (busy.status, refused["error"]["code"]) == (409, "idempotency_key_in_use")
        # Another grant's same key is a key never sent: nothing of this turn is told.
        client.turn.release.set()
        _, theirs = await _ask(client, headers=_keyed(_as_grant(OTHER_GRANT)))
    finally:
        client.turn.release.set()
    _, mine = await await_until(first, what="the first request")
    assert refused["error"]["response_id"] == mine["id"] != theirs["id"]
    assert len(client.turn.entered) == 2


@pytest.mark.asyncio
async def test_a_key_of_one_grant_is_not_another_grants_or_the_owners(client) -> None:
    _, mine = await _ask(client, headers=_keyed(_as_grant()))
    _, theirs = await _ask(client, headers=_keyed(_as_grant(OTHER_GRANT)))
    _, owners = await _ask(client, headers=_keyed(AS_OWNER))
    _, mine_again = await _ask(client, headers=_keyed(_as_grant()))
    _, owners_again = await _ask(client, headers=_keyed(AS_OWNER))

    assert len({mine["id"], theirs["id"], owners["id"]}) == 3
    assert (mine_again["id"], owners_again["id"]) == (mine["id"], owners["id"])
    assert len(client.turn.entered) == 3


@pytest.mark.asyncio
async def test_a_kept_result_that_names_another_callers_turn_is_gone_to_this_one(client) -> None:
    from kiro_crew.dashboard.crew_api_response_reads import replay_turn

    _, mine = await _ask(client, headers=_as_grant())
    _, owners = await _ask(client, headers=AS_OWNER)
    app = client.server.app

    def asking(credential: Any) -> Any:
        request = MagicMock()
        request.app = app
        request.path = PATH
        request.headers = _as_grant(OTHER_GRANT)
        request.get = {CREDENTIAL_KEY: credential, "user": "x"}.get
        return request

    other = SimpleNamespace(grant_id=OTHER_GRANT)
    assert await replay_turn(asking(other), mine["id"], False) is None
    assert await replay_turn(asking(other), owners["id"], False) is None
    assert await replay_turn(asking(None), mine["id"], False) is None


# ── the instance stream ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_conversation_an_app_starts_is_announced_to_the_owner_alone(client) -> None:
    from kiro_crew.dashboard.crew_api_instance_events import CONVERSATION_CREATED, OWNER_STREAM

    _, body = await _ask(client)

    log = client.app[responses.CONVERSATIONS_KEY].instance
    told = log.events_after(OWNER_STREAM, 0, 10)["events"]
    assert [(e["type"], e["conversation"]) for e in told] == [
        (CONVERSATION_CREATED, body["conversation"]["id"])
    ]
    # Nothing is written to the grant's own stream.
    assert log.events_after(GRANT, 0, 10)["events"] == []
    assert {p.name.split(".")[0] for p in log.directory.iterdir()} == {OWNER_STREAM}


# ── a paused grant ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_pausing_a_grant_stops_the_turn_the_route_started_for_it(client) -> None:
    view = {
        "grant_id": GRANT,
        "kind": "local",
        "namespace": "default",
        "client_id": "notely-desktop",
        "client_name": "Notely",
        "scopes": CHAT.split(),
        "bots": {"mode": "selected", "ids": [BOT]},
        "entitlements": [],
        "workspace_roots": [],
        "memory": "read",
        "chat_titles": None,
        "status": "paused",
        "pause": {"by": "user", "at": 1},
        "created_at": 1,
        "expires_at": 2,
    }
    client.grants.update = Mock(return_value=(view, True))
    client.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(_ask(client))
    live = client.app[STORE_KEY].live
    try:
        await async_wait_until(lambda: len(live) == 1, describe=lambda: "no turn is running")
        (running,) = live.values()

        async def _stop_turn(_key: str, **_kwargs: Any) -> str:
            # What the engine does with a stop: the turn's task ends.
            running["slot"].task.cancel()
            return "soft"

        client.state.sessions.stop_turn = _stop_turn
        client.state.sessions.compaction_in_flight = lambda _key: False
        paused = await client.patch(
            f"/v1/crew/owner/grants/{GRANT}", json={"status": "paused"}, headers=AS_OWNER
        )
        assert paused.status == 200
        _, stopped = await await_until(asking, what="the grant's turn to end")
    finally:
        client.turn.release.set()
    assert stopped["status"] == "cancelled"
    assert live == {}
