"""``GET /v1/crew/approvals`` and ``GET /v1/crew/approvals/{approval_id}``: the tool
approvals of the turns ``POST /v1/responses`` runs, read only.

The routes run around the same stand-in for ``_run_chat`` as ``test_crew_api_responses.py``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import yaml
from test_crew_api_approvals import _background
from test_crew_api_approvals import _cancel as _end_tasks
from test_crew_api_approvals import _native, _serve, _state
from test_crew_api_response_cancel import _running
from test_crew_api_responses import _hermetic_home  # noqa: F401  (autouse: its own data home)
from test_crew_api_responses import AS_OWNER, CALLERS, SPEC_DIR, _ask, _valid
from test_crew_api_responses import client as _responses_client
from test_crew_api_turn_end_stall import _held

from kiro_crew.dashboard import crew_api_approval_records as approval_records
from kiro_crew.dashboard import crew_api_public_approvals as public
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK, STORE_KEY
from kiro_crew.testing.wait import await_until

client = _responses_client  # the route fixture of the POST tests
PATHS = yaml.safe_load((SPEC_DIR / "crew-public.yaml").read_text(encoding="utf-8"))["paths"]
LIST = PATHS[public.LIST_PATH]["get"]
READ = PATHS[public.READ_PATH]["get"]
OWNER_ROUTE = "/v1/crew/owner/approvals"
UNKNOWN = "apr_" + "0" * 32


async def _get(client, path: str, headers: dict[str, str] | None = None, **params: str):
    response = await client.get(
        path, params=params, headers=AS_OWNER if headers is None else headers
    )
    return response, await response.json()


async def _listed(client, **params: str) -> list[dict[str, Any]]:
    response, body = await _get(client, public.LIST_PATH, **params)
    assert response.status == 200, body
    _valid("ApprovalList", body)
    for row in body["data"]:
        _valid("Approval", row)
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    return body["data"]


async def _one(client, approval_id: str) -> dict[str, Any]:
    response, body = await _get(client, f"{public.LIST_PATH}/{approval_id}")
    assert response.status == 200, body
    _valid("Approval", body)
    return body


async def _refused(client, path: str, status: int, code: str, operation: Any, **params: str):
    response, body = await _get(client, path, **params)
    assert response.status == status, body
    assert str(status) in operation["responses"]
    _valid("Error", body)
    assert body["error"]["code"] == code
    assert body["error"]["request_id"] == response.headers["X-Request-Id"]


async def _missing(client, approval_id: str) -> None:
    await _refused(client, f"{public.LIST_PATH}/{approval_id}", 404, "not_found", READ)


async def _owner_reads(client, approval_id: str) -> tuple[str, Any]:
    response, body = await _get(client, f"{OWNER_ROUTE}/{approval_id}")
    assert response.status == 200, body
    return body["state"], body["expired_reason"]


async def _decide(client, approval_id: str, decision: str) -> None:
    answered = await client.post(
        f"{OWNER_ROUTE}/{approval_id}/decision", json={"decision": decision}, headers=AS_OWNER
    )
    assert answered.status == 200, await answered.text()


# -- what is listed --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_approval_a_turn_waits_on_is_listed_and_read(client) -> None:
    running = await _running(client)
    _native(client.state, "rid", slot_key=running.slot.key, tool_purpose="Publish it")
    (row,) = await _listed(client)
    conversation = client.app[STORE_KEY].live[running.id]["response"]["conversation"]["id"]
    assert row == {
        "id": row["id"],
        "object": "approval",
        "conversation": conversation,
        "response": running.id,
        "tool": "shell",
        "reason": "Publish it",
        "state": "pending",
        "created_at": row["created_at"],
        "decided_at": None,
        "expired_reason": None,
        "decided_by": None,
        "answerable_by_you": True,
    }
    assert row["id"].startswith("apr_")
    assert await _one(client, row["id"]) == row
    await _decide(client, row["id"], "deny")
    await running.release()


@pytest.mark.asyncio
async def test_a_running_turns_approval_is_read_while_a_write_hangs(client) -> None:
    running = await _running(client)
    _native(client.state, "rid", slot_key=running.slot.key)
    with _held(RETENTION_LOCK):
        (row,) = await await_until(asyncio.ensure_future(_listed(client)))
        assert await await_until(asyncio.ensure_future(_one(client, row["id"]))) == row
        await await_until(asyncio.ensure_future(_missing(client, UNKNOWN)))
    await _decide(client, row["id"], "deny")
    await running.release()


@pytest.mark.asyncio
async def test_an_approval_raised_outside_a_conversation_is_on_the_owner_route_only(
    client,
) -> None:
    chat = _native(client.state, "rid")  # a dashboard chat's own prompt
    background = await _background(client.state, "rid-bg")
    try:
        assert await _listed(client) == []
        response, body = await _get(client, OWNER_ROUTE)
        elsewhere = [row["id"] for row in body["data"]]
        assert len(elsewhere) == 2
        for approval_id in elsewhere:
            await _missing(client, approval_id)
            assert await _owner_reads(client, approval_id) == ("pending", None)
    finally:
        chat.cancel()
        await _end_tasks(background)


@pytest.mark.asyncio
@pytest.mark.parametrize(("decision", "state"), [("allow", "allowed"), ("deny", "denied")])
async def test_an_answered_approval_reads_its_answer_also_after_the_turn_ended(
    client, decision, state
) -> None:
    running = await _running(client)
    _native(client.state, "rid", slot_key=running.slot.key)
    (waiting,) = await _listed(client)
    await _decide(client, waiting["id"], decision)
    assert await _listed(client) == []
    answered = await _one(client, waiting["id"])
    assert answered == {
        **waiting,
        "state": state,
        "decided_at": answered["decided_at"],
        # Who answered is not said here; the Owner route says it.
        "decided_by": {"kind": "owner"},
        "answerable_by_you": False,
    }
    assert answered["decided_at"] is not None
    turn = await running.release()
    assert client.app[STORE_KEY].live == {}
    # Now found through the turn's kept record.
    assert await _one(client, waiting["id"]) == answered
    assert await _listed(client, state=state, conversation=turn["conversation"]["id"]) == [answered]


@pytest.mark.asyncio
async def test_an_approval_the_cancel_ended_reads_turn_cancelled(client) -> None:
    running = await _running(client)
    _native(client.state, "rid", slot_key=running.slot.key)
    (waiting,) = await _listed(client)
    cancelled = await client.post(f"/v1/responses/{running.id}/cancel", headers=AS_OWNER)
    assert (await cancelled.json())["status"] == "cancelled"
    await running.answer()
    read = await _one(client, waiting["id"])
    assert (read["state"], read["expired_reason"], read["decided_by"]) == (
        "expired",
        "turn_cancelled",
        None,
    )
    assert read["answerable_by_you"] is False
    assert await _listed(client, state="expired") == [read]


@pytest.mark.asyncio
async def test_the_approval_of_a_turn_that_is_not_kept_is_on_the_owner_route_only(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(responses, "MAX_REQUEST_BYTES", 1)
    slot, asking = await _running_unkept(client)
    future = _native(client.state, "rid", slot_key=slot.key)
    try:
        assert await _listed(client) == []
        response, body = await _get(client, OWNER_ROUTE)
        (row,) = body["data"]
        await _missing(client, row["id"])
        assert await _owner_reads(client, row["id"]) == ("pending", None)
    finally:
        future.cancel()
        client.turn.release.set()
        await await_until(asking, what="the answer")


async def _running_unkept(client) -> tuple[Any, "asyncio.Future[Any]"]:
    """A turn too large to keep, held until released: its session and its request."""
    client.turn.release = asyncio.Event()
    client.turn.started = asyncio.Event()
    asking = asyncio.ensure_future(_ask(client))
    await await_until(client.turn.started, what="the turn to start")
    return client.turn.entered[-1]["slot"], asking


@pytest.mark.asyncio
async def test_a_background_request_that_names_the_turns_session_is_not_the_turns(
    client,
) -> None:
    """A subagent's request is shown in its parent's session and carries its name."""
    running = await _running(client)
    background = await _background(client.state, "rid-bg", slot=running.slot.key)
    try:
        assert await _listed(client) == []
        response, body = await _get(client, OWNER_ROUTE)
        (row,) = body["data"]
        assert row["conversation"] == running.slot.key
        await _missing(client, row["id"])
        assert await _owner_reads(client, row["id"]) == ("pending", None)
    finally:
        await _end_tasks(background)
    await running.release()


@pytest.mark.asyncio
async def test_after_a_restart_approvals_from_before_it_read_on_the_owner_route_only(
    client, tmp_path, monkeypatch
) -> None:
    # One turn that ended and was kept, its approval allowed.
    ended = await _running(client)
    _native(client.state, "rid", slot_key=ended.slot.key)
    (allowed,) = await _listed(client)
    await _decide(client, allowed["id"], "allow")
    await ended.release()
    assert (await _one(client, allowed["id"]))["state"] == "allowed"
    # One turn still running, its approval waiting.
    running = await _running(client)
    _native(client.state, "rid", slot_key=running.slot.key)
    (waiting,) = await _listed(client)
    # The next gateway process, on the same data home.
    async with _serve(_state(tmp_path, monkeypatch)) as restarted:
        assert await _owner_reads(restarted, allowed["id"]) == ("allowed", None)
        assert await _owner_reads(restarted, waiting["id"]) == ("expired", "gateway_restart")
        for approval_id in (allowed["id"], waiting["id"]):
            await _missing(restarted, approval_id)
        for state in ("pending", "allowed", "expired"):
            assert await _listed(restarted, state=state) == []
    await _decide(client, waiting["id"], "deny")
    await running.release()


# -- the list's parameters -------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_list_is_paged_oldest_first_and_filtered(client) -> None:
    running = await _running(client)
    for request_id in ("rid-1", "rid-2", "rid-3"):
        _native(client.state, request_id, slot_key=running.slot.key)
    rows = await _listed(client)
    assert len(rows) == 3
    conversation = rows[0]["conversation"]
    response, page = await _get(client, public.LIST_PATH, limit="2")
    assert page["data"] == rows[:2]
    assert (page["first_id"], page["last_id"], page["has_more"]) == (
        rows[0]["id"],
        rows[1]["id"],
        True,
    )
    response, rest = await _get(client, public.LIST_PATH, limit="2", after=rows[1]["id"])
    assert (rest["data"], rest["has_more"]) == (rows[2:], False)
    assert await _listed(client, conversation=conversation) == rows
    assert await _listed(client, conversation="conv_" + "0" * 32) == []
    assert await _listed(client, state="denied") == []
    for row in rows:
        await _decide(client, row["id"], "deny")
    assert [row["id"] for row in await _listed(client, state="denied")] == [
        row["id"] for row in rows
    ]
    await running.release()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"state": "waiting"},
        {"limit": "0"},
        {"limit": "101"},
        {"limit": "ten"},
        {"limit": "1" * 10},
        {"after": UNKNOWN},
    ],
)
async def test_a_query_value_the_contract_does_not_allow_is_an_invalid_request(
    client, params
) -> None:
    await _refused(client, public.LIST_PATH, 400, "invalid_request", LIST, **params)


@pytest.mark.asyncio
@pytest.mark.parametrize("approval_id", [UNKNOWN, "nope", "resp_" + "0" * 32])
async def test_an_id_that_names_no_approval_is_not_found(client, approval_id) -> None:
    await _missing(client, approval_id)


# -- who may call them, and what they leave alone --------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
async def test_only_the_machine_owner_reads_and_nothing_is_read_for_another(
    client, monkeypatch, caller
) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    reads: list[Any] = []
    monkeypatch.setattr(approval_records, "load", reads.append)
    for path in (public.LIST_PATH, f"{public.LIST_PATH}/{UNKNOWN}"):
        response, body = await _get(client, path, headers=caller)
        assert response.status == 403, body
        _valid("Error", body)
        assert body["error"]["code"] == "owner_only"
    assert reads == []


@pytest.mark.asyncio
async def test_a_read_answers_no_approval(client) -> None:
    running = await _running(client)
    future = _native(client.state, "rid", slot_key=running.slot.key)
    (waiting,) = await _listed(client)
    for _ in range(2):
        assert await _listed(client) == [waiting]
        assert await _one(client, waiting["id"]) == waiting
    assert not future.done()
    assert await _owner_reads(client, waiting["id"]) == ("pending", None)
    await _decide(client, waiting["id"], "deny")
    await running.release()


@pytest.mark.asyncio
async def test_records_that_cannot_be_read_are_unavailable(client, monkeypatch) -> None:
    running = await _running(client)
    _native(client.state, "rid", slot_key=running.slot.key)
    (waiting,) = await _listed(client)
    await _decide(client, waiting["id"], "deny")
    await running.release()
    store = client.app[STORE_KEY]

    def _unreadable(*_args: Any) -> Any:
        raise OSError("the record cannot be read")

    with monkeypatch.context() as patched:
        # The turn's own record, read to find its conversation.
        patched.setattr(store, "load", _unreadable)
        await _refused(client, public.LIST_PATH, 503, "instance_unavailable", LIST, state="denied")
        await _refused(
            client, f"{public.LIST_PATH}/{waiting['id']}", 503, "instance_unavailable", READ
        )
    with monkeypatch.context() as patched:
        # The approval records, written before the answer leaves.
        patched.setattr(approval_records, "save", _unreadable)
        _native(client.state, "rid-new")
        await _refused(client, public.LIST_PATH, 503, "instance_unavailable", LIST)
    assert (await _one(client, waiting["id"]))["state"] == "denied"


# -- the contract ----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [LIST, READ], ids=["list", "read"])
async def test_the_spec_says_what_is_served_and_what_is_not(client, operation) -> None:
    assert operation["x-crew-status"] == "available"
    assert operation["x-crew-available-to"] == ["owner", "app"]
    assert operation["x-crew-stability"] == "preview"
    mark = operation["x-crew-not-served-yet"]
    assert set(mark) == {"response-headers"}
    running = await _running(client)
    _native(client.state, "rid", slot_key=running.slot.key)
    (waiting,) = await _listed(client)
    path = public.LIST_PATH if operation is LIST else f"{public.LIST_PATH}/{waiting['id']}"
    response, _body = await _get(client, path)
    declared = set(operation["responses"]["200"]["headers"])
    sent = {name for name in declared if name in response.headers}
    assert declared - sent == set(mark["response-headers"])
    assert mark["response-headers"] == sorted(mark["response-headers"])
    await _decide(client, waiting["id"], "deny")
    await running.release()


def test_the_decision_route_serves_only_the_embed_page() -> None:
    # Its handler and cases: crew_api_embed_decision, test_crew_api_embed.py.
    decision = PATHS["/v1/crew/approvals/{approval_id}/decision"]["post"]
    assert (decision["x-crew-status"], decision["x-crew-available-to"]) == ("available", ["embed"])


@pytest.mark.parametrize(
    ("path", "operation"),
    [
        (public.LIST_PATH, "crew_api.public_approvals.list.resolve"),
        (public.READ_PATH, "crew_api.public_approvals.resolve"),
    ],
)
def test_the_routes_are_registered_as_the_owners_preview_routes(path, operation) -> None:
    assert OWNER_ONLY_PUBLIC_ROUTES[path] == operation
    access = route_access.ROUTES["GET", path]
    assert (access.action, access.tier) == (operation, route_access.PREVIEW)
