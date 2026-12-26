"""A background turn of a local grant that works in a folder of its grant: it stops when
the owner takes that folder away, at once and at its lease, and runs on otherwise.

The grant store and token auth are the real ones; the turn itself is a stand-in.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
import test_crew_api_grant_turn as harness
import test_crew_api_responses_background_grant_store as grant_store
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    ASK,
    BOT,
    PATH,
    ROSTER,
    _hermetic_home,
)
from test_local_authorization import ISSUER, REDIRECT, SUBJECT, VERIFIER

from kiro_crew import session_mounts
from kiro_crew.dashboard import crew_api_app_turn, crew_api_conversations, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY

IDENTITY = "test_crew_api_grant_turn._identity"
# The route client, token auth and grant store of the grant store test.
client = grant_store.client
clock = grant_store.clock
grants = grant_store.grants
_real_token_auth = grant_store._real_token_auth


@pytest.fixture
def folders(tmp_path_factory) -> tuple[str, str]:
    """Two real folders outside the data home, the first with a ``sub`` to work in."""
    base = os.path.realpath(tmp_path_factory.mktemp("work"))
    a, b = os.path.join(base, "proj-a"), os.path.join(base, "proj-b")
    os.makedirs(os.path.join(a, "sub"))
    os.mkdir(b)
    return a, b


@pytest.fixture(autouse=True)
def _owner_or_app(_real_token_auth, _floor_monkeypatch) -> None:
    """The owner's requests name their user; an app's go through token auth itself."""
    token_auth = harness._identity

    async def identity(request: Any, handler: Any) -> Any:
        user = request.headers.get("X-Test-User")
        if user is None:
            return await token_auth(request, handler)
        request["user"], request["app"] = user, ""
        return await handler(request)

    identity.__middleware_version__ = 1  # type: ignore[attr-defined]
    _floor_monkeypatch.setattr(IDENTITY, identity)


@pytest.fixture
def app(client, grants, clock, folders) -> SimpleNamespace:
    """An app whose grant gives both folders, and its running turns' stand-in stop."""
    ask = {**grant_store.GRANT_ASK, "scope": " ".join(grant_store.SCOPES)}
    _created, view = grants.authorize(ask, [BOT], list(folders))
    request_id = view["request_id"]
    grants.decide(
        request_id,
        True,
        grant_store.SCOPES,
        bots=[BOT],
        identities=ROSTER,
        workspace_roots=list(folders),
        caller=SUBJECT,
    )
    clock.now += la.POLL_INTERVAL_SECS
    _redirect, location = grants.authorize({**ask, "request_id": request_id}, [BOT], list(folders))
    (code,) = parse_qs(urlsplit(location).query)["code"]
    tokens = grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)

    async def _stop_turn(key: str, **_kwargs: Any) -> str:
        for entered in client.turn.entered:
            if entered["slot"].key in key:
                entered["slot"].task.cancel()
        return "soft"

    client.state.sessions.stop_turn = _stop_turn
    client.state.sessions.compaction_in_flight = lambda _key: False
    client.turn.release = asyncio.Event()  # the turn is held until a test lets it go
    return SimpleNamespace(
        grant_id=tokens["grant_id"], headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )


async def _start(client, app, workdir: str | None) -> str:
    """Start a background turn in a new conversation that works in *workdir*."""
    body: dict[str, Any] = {**ASK, "background": True}
    if workdir is not None:
        made = await client.post(
            "/v1/conversations", json={"crew": {"workdir": workdir}}, headers=app.headers
        )
        assert made.status == 200, await made.text()
        body["conversation"] = (await made.json())["id"]
    started = await client.post(PATH, json=body, headers=app.headers)
    answer = await started.json()
    assert (started.status, answer.get("status")) == (200, "queued"), answer
    return answer["id"]


async def _keep_folders(client, app, kept: list[str]) -> int:
    changed = await client.patch(
        f"/v1/crew/owner/grants/{app.grant_id}", json={"workspace_roots": kept}, headers=AS_OWNER
    )
    return changed.status


async def _read(client, app, response_id: str) -> dict[str, Any]:
    read = await client.get(f"{PATH}/{response_id}", headers=app.headers)
    assert read.status == 200, await read.text()
    return await read.json()


async def _next_end(client, app) -> tuple[str, str]:
    page = await client.get(
        "/v1/crew/events", params={"since": "0", "wait": "30"}, headers=app.headers
    )
    (event,) = [e for e in (await page.json())["events"] if e["type"].startswith("response.")]
    return event["type"], event["response"]


@pytest.mark.asyncio
async def test_only_the_turn_working_in_the_folder_taken_away_stops(client, app, folders) -> None:
    a, b = folders
    os.mkdir(os.path.join(b, "sub"))
    in_a = await _start(client, app, os.path.join(a, "sub"))
    in_b = await _start(client, app, os.path.join(b, "sub"))
    in_none = await _start(client, app, None)

    assert await _keep_folders(client, app, [b]) == 200

    assert await _next_end(client, app) == ("response.incomplete", in_a)
    ended = await _read(client, app, in_a)
    assert ended["incomplete_details"] == {"reason": "grant_unverified"}
    for running in (in_b, in_none):
        assert (await _read(client, app, running))["status"] == "in_progress"
    client.turn.release.set()


@pytest.mark.asyncio
async def test_taking_away_a_folder_no_turn_works_in_stops_nothing(client, app, folders) -> None:
    a, _b = folders
    in_a = await _start(client, app, os.path.join(a, "sub"))
    assert await _keep_folders(client, app, [a]) == 200
    assert (await _read(client, app, in_a))["status"] == "in_progress"
    client.turn.release.set()
    assert await _next_end(client, app) == ("response.completed", in_a)


@pytest.mark.asyncio
async def test_a_folder_the_owner_tries_to_add_stops_nothing(client, app, folders) -> None:
    a, b = folders
    in_a = await _start(client, app, os.path.join(a, "sub"))
    # The route only takes folders away: one more is refused and changes nothing.
    more = os.path.join(os.path.dirname(a), "proj-c")
    assert await _keep_folders(client, app, [a, b, more]) == 403
    assert await _keep_folders(client, app, [a, b]) == 200
    assert (await _read(client, app, in_a))["status"] == "in_progress"
    client.turn.release.set()
    assert await _next_end(client, app) == ("response.completed", in_a)


@pytest.mark.asyncio
async def test_the_lease_stops_a_turn_whose_folder_was_taken_away(
    client, app, grants, folders, monkeypatch
) -> None:
    """The folder goes with no sweep, as from another process: the next check stops it."""
    a, b = folders
    due = asyncio.Event()
    judged = asyncio.Event()
    may_continue = backgrounds._may_continue

    def _judge(turn: Any) -> bool:
        answer = may_continue(turn)
        loop.call_soon_threadsafe(judged.set)
        return answer

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(backgrounds, "_may_continue", _judge)
    monkeypatch.setattr(backgrounds, "asyncio", _LeaseClock(due))
    in_a = await _start(client, app, os.path.join(a, "sub"))
    await asyncio.wait_for(judged.wait(), 30)
    assert (await _read(client, app, in_a))["status"] == "in_progress"

    grants.update(app.grant_id, pause=False, bots=None, workspace_roots=[b], caller=SUBJECT)
    due.set()

    assert await _next_end(client, app) == ("response.incomplete", in_a)
    ended = await _read(client, app, in_a)
    assert ended["incomplete_details"] == {"reason": "grant_unverified"}


class _LeaseClock:
    """``asyncio`` for the lease's module, whose five-minute sleep ends when *due* is set."""

    def __init__(self, due: asyncio.Event) -> None:
        self._due = due

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def sleep(self, _secs: float) -> None:
        await self._due.wait()
        self._due.clear()


@pytest.mark.asyncio
async def test_a_turn_whose_folder_goes_before_it_starts_is_stopped(
    client, app, grants, folders, monkeypatch
) -> None:
    """Taken away after the request was let in and before its turn is among the running
    ones: no sweep sees that turn, and its lease's first check stops it."""
    a, b = folders
    engine_refusal = responses._engine_refusal

    async def _taken_meanwhile(*args: Any) -> Any:
        grants.update(app.grant_id, pause=False, bots=None, workspace_roots=[b], caller=SUBJECT)
        return await engine_refusal(*args)

    monkeypatch.setattr(responses, "_engine_refusal", _taken_meanwhile)
    in_a = await _start(client, app, os.path.join(a, "sub"))
    assert await _next_end(client, app) == ("response.incomplete", in_a)


@pytest.mark.asyncio
async def test_a_queued_turn_is_not_started_once_its_folder_is_gone(
    app, grants, folders, monkeypatch
) -> None:
    """The turn's own admission, asked just before its engine starts."""
    a, b = folders
    monkeypatch.setattr(la, "bot_identities", lambda config: dict(ROSTER))
    slot = SimpleNamespace(key="resp-g-queued", _app=f"local-grant:{app.grant_id}")
    member = SimpleNamespace(selection_kind="member", resolved_alias=BOT, execution_context=None)
    key = responses.session_key_for(slot.key, "")
    session_mounts.bind(key, session_mounts.check_workspace(os.path.join(a, "sub"), [a, b]))
    try:
        assert await crew_api_app_turn.runs_listed_bot(slot, member, object()) is True
        grants.update(app.grant_id, pause=False, bots=None, workspace_roots=[a], caller=SUBJECT)
        assert await crew_api_app_turn.runs_listed_bot(slot, member, object()) is True
        grants.update(app.grant_id, pause=False, bots=None, workspace_roots=[], caller=SUBJECT)
        assert await crew_api_app_turn.runs_listed_bot(slot, member, object()) is False
    finally:
        session_mounts.unbind(key)


def test_an_installed_apps_own_folder_is_not_asked_of_its_grant(monkeypatch) -> None:
    """An App's work folder is no entry of its grant: it goes only with the grant."""
    store = SimpleNamespace(
        holds_scope=lambda _id, _scope: True,
        bots_a_turn_may_run=lambda _id, _now: [BOT],
        workspace_roots=lambda _id: (),
        _working_grant=lambda _id: {"kind": la.KIND_INSTALLED},
    )
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    workspace = session_mounts.SessionWorkspace(("/work/apps/x",), "/work/apps/x/sub")
    turn = crew_api_grant_turn.GrantTurn("grt_x", ROSTER[BOT], "read", workspace)
    assert crew_api_grant_turn.may_continue(turn) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("asked", ["missing", "full"])
async def test_a_refused_conversation_in_a_folder_taken_away_says_only_that(
    client, app, folders, monkeypatch, asked, taken
) -> None:
    """The folder is taken away while its path is looked at, or the places are counted."""
    a, b = folders
    kept = {
        "missing": (400, "mount_not_found"),
        "full": (403, "conversation_limit_reached"),
    }[asked]
    loop = asyncio.get_running_loop()

    def _take() -> None:
        if taken:
            changed = asyncio.run_coroutine_threadsafe(_keep_folders(client, app, [b]), loop)
            assert changed.result(30) == 200

    if asked == "missing":
        workdir = os.path.join(a, "missing")
        pinned = session_mounts._pinned_directory

        def _looked_at(*args: Any) -> Any:
            monkeypatch.setattr(session_mounts, "_pinned_directory", pinned)
            _take()
            return pinned(*args)

        monkeypatch.setattr(session_mounts, "_pinned_directory", _looked_at)
    else:
        workdir = os.path.join(a, "sub")

        def _full(*_args: Any) -> None:
            _take()

        monkeypatch.setattr(crew_api_conversations, "_create_within_limit", _full)
    answer = await client.post(
        "/v1/conversations", json={"crew": {"workdir": workdir}}, headers=app.headers
    )
    body = await answer.json()
    expected = (403, "mount_outside_grant") if taken else kept
    assert (answer.status, body["error"]["code"]) == expected, body


@pytest.mark.asyncio
@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("background", [True, False])
async def test_a_turn_refused_for_another_reason_is_judged_by_its_folder_too(
    client, app, folders, monkeypatch, background, taken
) -> None:
    """The gateway is full, and by then the turn's folder is not in the grant."""
    a, b = folders
    made = await client.post(
        "/v1/conversations", json={"crew": {"workdir": os.path.join(a, "sub")}}, headers=app.headers
    )
    asked = {**ASK, "background": background, "conversation": (await made.json())["id"]}
    loop = asyncio.get_running_loop()
    continued = responses._continued

    def _taken_then_full(*args: Any) -> str:
        if taken:
            changed = asyncio.run_coroutine_threadsafe(_keep_folders(client, app, [b]), loop)
            assert changed.result(30) == 200
        return continued(*args)

    monkeypatch.setattr(responses, "_continued", _taken_then_full)
    monkeypatch.setattr(responses, "MAX_LIVE_SLOTS", 0)
    answer = await client.post(PATH, json=asked, headers=app.headers)
    body = await answer.json()
    expected = (403, "workspace_not_granted") if taken else (429, "concurrency_limit")
    assert (answer.status, body["error"]["code"]) == expected, body
    assert client.turn.entered == []
    assert client.app[CONVERSATIONS_KEY].claim(asked["conversation"])


@pytest.mark.asyncio
@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("background", [True, False])
async def test_what_is_wrong_with_a_turns_folder_is_told_only_while_it_is_given(
    client, app, folders, monkeypatch, background, taken
) -> None:
    """The turn's folder is gone from the disk, and then from the grant."""
    a, b = folders
    workdir = os.path.join(a, "sub")
    made = await client.post(
        "/v1/conversations", json={"crew": {"workdir": workdir}}, headers=app.headers
    )
    asked = {**ASK, "background": background, "conversation": (await made.json())["id"]}
    os.rmdir(workdir)
    loop = asyncio.get_running_loop()
    recheck = session_mounts.recheck

    def _looked_at_then_taken(*args: Any) -> Any:
        try:
            return recheck(*args)
        finally:
            if taken:
                changed = asyncio.run_coroutine_threadsafe(_keep_folders(client, app, [b]), loop)
                assert changed.result(30) == 200

    monkeypatch.setattr(session_mounts, "recheck", _looked_at_then_taken)
    answer = await client.post(PATH, json=asked, headers=app.headers)
    body = await answer.json()
    expected = (403, "workspace_not_granted") if taken else (409, "mount_not_found")
    assert (answer.status, body["error"]["code"]) == expected, body
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_a_folder_never_given_is_judged_once(client, app, folders, monkeypatch) -> None:
    """The refusal is already the one the last check would give, with its audit row."""
    outside = os.path.join(os.path.dirname(folders[0]), "outside")
    os.makedirs(outside)
    again = AsyncMock()
    monkeypatch.setattr(crew_api_conversations, "refused_again", again)
    answer = await client.post(
        "/v1/conversations", json={"crew": {"workdir": outside}}, headers=app.headers
    )
    assert (answer.status, (await answer.json())["error"]["code"]) == (403, "mount_outside_grant")
    again.assert_not_awaited()
