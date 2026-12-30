"""``Idempotency-Key`` on the Public POST routes (``crew_api_idempotency``).

Two layers. The first serves :func:`run_once` from a route of this file's own, whose
work counts its runs and can be held open by the test, so the order of two requests
is the test's choice and nothing sleeps. The clock is the store's own, injected. The
second sends the header to the real routes: ``POST /v1/responses`` over the stand-in
turn of ``test_crew_api_responses.py``, the two conversation routes, and
``POST /v1/crew/artifacts`` for the owner and for two grants.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from test_crew_api_responses import (  # noqa: F401 -- fixtures
    AS_OWNER,
    ASK,
    PATH,
    _hermetic_home,
    client,
)

from kiro_crew import artifacts as artifacts_mod
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard import crew_api_artifacts as arts
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import crew_api_scopes
from kiro_crew.dashboard.crew_api_errors import contract_error
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY as RESPONSES_KEY
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.testing.wait import (
    async_wait_until,
    await_until,
    default_timeout,
    until_parked,
)

KEY = "retry-7f3a"
THING = "/things/{thing_id}"


#: Where the tests' clocks start: a moment in 2023. Files are stamped from the clock here,
#: and a volume that stores no date before 1980 cannot hold a stamp from a clock in 1970.
_START = 1_700_000_000.0


class _Clock:
    def __init__(self) -> None:
        self.now = _START + 1_000_000.0

    def __call__(self) -> float:
        return self.now


class _Work:
    """The route's work: counts its runs, answers ``self.status``, may be held open."""

    def __init__(self) -> None:
        self.runs = 0
        self.status = 200
        self.started = asyncio.Event()
        self.release: asyncio.Event | None = None
        self.result_id: str | None = None
        self.raises: BaseException | None = None
        self.keeps_first = False

    async def __call__(self, request: web.Request) -> web.StreamResponse:
        self.runs += 1
        n = self.runs
        if self.keeps_first:
            await idem.keep_first(request)
        if self.result_id is not None:
            idem.note_result(request, f"{self.result_id}{n}", stream=False)
        self.started.set()
        if self.release is not None:
            await self.release.wait()
        if self.raises is not None:
            raise self.raises
        return web.json_response({"id": f"thing_{n}", "secret": "BODY-TEXT"}, status=self.status)


async def _replay(request: web.Request, result_id: str, stream: bool) -> web.StreamResponse | None:
    if result_id.startswith("gone"):
        return None
    return web.json_response({"id": result_id, "stream": stream})


@web.middleware
async def _identity(request: web.Request, handler):
    request["user"] = request.headers.get("X-Test-User", "U_OWNER")
    if grant := request.headers.get("X-Test-Grant"):
        request["user"] = f"app:{grant}"
        request[CREDENTIAL_KEY] = SimpleNamespace(grant_id=grant)
    return await handler(request)


@pytest_asyncio.fixture
async def api(tmp_path: Path, monkeypatch):
    audit = Mock(spec=["log_api_access"])
    monkeypatch.setattr(idem, "sel", lambda: audit)
    clock = _Clock()
    store = idem.IdempotencyStore(directory=tmp_path / "idem", clock=clock)
    work = _Work()
    kind: dict[str, Any] = {"result": idem.BODY}

    async def handler(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        if "judge" in kind:
            request[crew_api_scopes.JUDGE_AGAIN_KEY] = kind["judge"]
        replay = (kind.get("replay") or _replay) if kind["result"] == idem.TURN else None
        return await idem.run_once(
            request, body, lambda: work(request), result=kind["result"], replay=replay
        )

    app = web.Application(middlewares=[_identity])
    app[idem.STORE_KEY] = store
    app.router.add_post(THING, handler)
    async with TestClient(TestServer(app)) as test_client:
        test_client.audit, test_client.clock, test_client.store = audit, clock, store
        test_client.work, test_client.kind = work, kind
        test_client.directory = tmp_path / "idem"
        try:
            yield test_client
        finally:
            # A test that failed while it held the work open must not hold the server.
            if work.release is not None:
                work.release.set()


async def _post(api, body: Any = None, key: str | None = KEY, thing: str = "t1", **headers):
    sent = dict(headers)
    if key is not None:
        sent[idem.HEADER] = key
    response = await api.post(
        f"/things/{thing}", json={"n": 1} if body is None else body, headers=sent
    )
    return response, await response.json()


def _rows(api) -> list[dict[str, Any]]:
    return [call.kwargs for call in api.audit.log_api_access.call_args_list]


def _code(body: Any) -> str:
    return body["error"]["code"]


# ── one key, one run ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_same_key_and_body_answer_the_first_result_and_run_once(api) -> None:
    first, body = await _post(api)
    again, replayed = await _post(api)
    assert (first.status, again.status) == (200, 200)
    assert replayed == body == {"id": "thing_1", "secret": "BODY-TEXT"}
    assert again.headers["Content-Type"].startswith("application/json")
    assert api.work.runs == 1
    (row,) = _rows(api)
    assert (row["operation"], row["outcome"], row["error"]) == (idem.OPERATION, "allowed", "")
    assert "first_request=req_" in row["resources"] and KEY not in row["resources"]


@pytest.mark.asyncio
async def test_a_body_with_its_keys_in_another_order_asks_for_the_same(api) -> None:
    await _post(api, {"a": 1, "b": [1, 2]})
    response = await api.post(
        "/things/t1", data='{ "b": [1, 2],  "a": 1 }', headers={idem.HEADER: KEY}
    )
    assert response.status == 200 and api.work.runs == 1


@pytest.mark.asyncio
async def test_without_the_header_every_request_runs(api) -> None:
    await _post(api, key=None)
    await _post(api, key=None)
    assert api.work.runs == 2
    assert _rows(api) == []


@pytest.mark.asyncio
async def test_the_same_key_with_another_body_or_path_is_422_and_does_not_run(api) -> None:
    await _post(api, {"n": 1})
    response, body = await _post(api, {"n": 2})
    assert (response.status, _code(body)) == (422, "idempotency_key_reused")
    assert body["error"]["type"] == "invalid_request_error"
    response, body = await _post(api, {"n": 1}, thing="t2")
    assert (response.status, _code(body)) == (422, "idempotency_key_reused")
    assert api.work.runs == 1
    assert [row["error"] for row in _rows(api)] == ["idempotency-key-reused"] * 2


@pytest.mark.asyncio
async def test_a_key_expires_after_24_hours_and_then_runs_again(api) -> None:
    await _post(api)
    api.clock.now += idem.TTL_SECS - 1
    await _post(api)
    assert api.work.runs == 1
    api.clock.now += 1
    _response, body = await _post(api, {"n": 2})
    assert body["id"] == "thing_2" and api.work.runs == 2


# ── two requests at once ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_two_requests_at_once_run_the_work_once(api) -> None:
    api.work.release = asyncio.Event()
    refused = asyncio.Event()
    loop = asyncio.get_running_loop()
    # The audit row is written from a worker thread: signal the loop from there.
    api.audit.log_api_access.side_effect = lambda **_kw: loop.call_soon_threadsafe(refused.set)

    async def release_after_the_refusal() -> None:
        await await_until(refused, what="the refusal's audit row")
        api.work.release.set()

    answers = await await_until(
        asyncio.gather(_post(api), _post(api), release_after_the_refusal()), what="both requests"
    )
    statuses = sorted(response.status for response, _body in answers[:2])
    assert statuses == [200, 409]
    (busy,) = [body for response, body in answers[:2] if response.status == 409]
    assert _code(busy) == "idempotency_key_in_use" and "response_id" not in busy["error"]
    assert api.work.runs == 1
    _response, body = await _post(api)
    assert body["id"] == "thing_1" and api.work.runs == 1


@pytest.mark.asyncio
async def test_a_retry_while_the_first_runs_is_409_with_retry_after(api) -> None:
    api.work.release = asyncio.Event()
    first = asyncio.ensure_future(_post(api))
    await await_until(api.work.started, what="the work started")
    response, body = await _post(api)
    assert (response.status, _code(body)) == (409, "idempotency_key_in_use")
    assert body["error"]["type"] == "conflict_error"
    assert response.headers["Retry-After"] == str(idem.IN_USE_RETRY_AFTER_SECS)
    assert _rows(api)[-1]["error"] == "idempotency-key-in-use"
    api.work.release.set()
    done, _body = await await_until(first, what="the first request")
    assert done.status == 200 and api.work.runs == 1


@pytest.mark.asyncio
async def test_another_body_while_the_first_runs_is_422_not_409(api) -> None:
    api.work.release = asyncio.Event()
    first = asyncio.ensure_future(_post(api, {"n": 1}))
    await await_until(api.work.started, what="the work started")
    response, body = await _post(api, {"n": 2})
    assert (response.status, _code(body)) == (422, "idempotency_key_reused")
    api.work.release.set()
    await await_until(first, what="the first request")
    assert api.work.runs == 1


@pytest.mark.asyncio
async def test_the_running_turns_id_goes_to_the_same_caller_and_request_only(api) -> None:
    api.kind["result"] = idem.TURN
    api.work.result_id = "resp_"
    api.work.release = asyncio.Event()
    first = asyncio.ensure_future(_post(api))
    await await_until(api.work.started, what="the work started")
    response, body = await _post(api)
    assert (response.status, _code(body)) == (409, "idempotency_key_in_use")
    assert body["error"]["response_id"] == "resp_1"
    response, body = await _post(api, {"n": 2})
    assert (response.status, _code(body)) == (422, "idempotency_key_reused")
    assert "response_id" not in body["error"]
    api.work.release.set()
    await await_until(first, what="the first request")


@pytest.mark.asyncio
async def test_another_grant_never_gets_the_running_turns_id(api) -> None:
    api.kind["result"] = idem.TURN
    api.work.result_id = "resp_"
    api.work.release = asyncio.Event()
    first = asyncio.ensure_future(_post(api, **{"X-Test-Grant": "g-a"}))
    await await_until(api.work.started, what="the work started")
    api.work.started.clear()
    second = asyncio.ensure_future(_post(api, **{"X-Test-Grant": "g-b"}))
    await await_until(api.work.started, what="the work started")
    assert api.work.runs == 2  # another grant's key is a new key: it runs
    api.work.release.set()
    _, body_a = await await_until(first, what="the first request")
    _, body_b = await await_until(second, what="the second request")
    assert (body_a["id"], body_b["id"]) == ("thing_1", "thing_2")


@pytest.mark.asyncio
async def test_a_request_refused_with_its_key_held_leaves_the_key_to_the_next(api) -> None:
    """The owner takes the access away while the request waits for its key. One that comes
    at the same time is told to retry, and that retry runs: the refusal is no result."""
    judging, answer_now = asyncio.Event(), asyncio.Event()
    refusals = [contract_error(403, "grant_paused", "paused", "req_1"), None]

    async def _judge() -> web.Response | None:
        judging.set()
        await answer_now.wait()
        return refusals.pop(0)

    api.kind["judge"] = _judge
    first = asyncio.ensure_future(_post(api))
    try:
        await await_until(judging, what="the judgement")
        waiter, said = await _post(api)
        assert (waiter.status, _code(said)) == (409, "idempotency_key_in_use")
    finally:
        answer_now.set()
    refused, body = await await_until(first, what="the first request")
    assert (refused.status, _code(body)) == (403, "grant_paused")
    assert (api.work.runs, api.store.claims, list(api.directory.rglob("*.json"))) == (0, {}, [])
    retried, body = await _post(api)
    assert (retried.status, body["id"], api.work.runs) == (200, "thing_1", 1)


# ── whose a key is ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_each_grant_and_each_person_has_keys_of_its_own(api) -> None:
    answers = [
        await _post(api, **{"X-Test-Grant": "g-a"}),
        await _post(api, **{"X-Test-Grant": "g-b"}),
        await _post(api),
        await _post(api, **{"X-Test-User": "U_TEAMMATE"}),
    ]
    assert [body["id"] for _response, body in answers] == [f"thing_{n}" for n in range(1, 5)]
    assert api.work.runs == 4
    # And each finds its own again.
    _response, body = await _post(api, **{"X-Test-Grant": "g-b"})
    assert body["id"] == "thing_2" and api.work.runs == 4


# ── what is kept ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 404, 409, 429, 500, 503])
async def test_an_answer_that_is_not_2xx_is_not_kept(api, status) -> None:
    api.work.status = status
    first, _body = await _post(api)
    assert first.status == status
    api.work.status = 200
    _response, body = await _post(api)
    assert body["id"] == "thing_2" and api.work.runs == 2


@pytest.mark.asyncio
async def test_work_that_raises_leaves_no_claim(api) -> None:
    api.work.raises = RuntimeError("boom")
    response = await api.post("/things/t1", json={"n": 1}, headers={idem.HEADER: KEY})
    assert response.status == 500
    assert api.store.claims == {}
    api.work.raises = None
    _response, body = await _post(api)
    assert body["id"] == "thing_2"


@pytest.mark.asyncio
async def test_a_kept_result_survives_a_new_store_on_the_same_directory(api) -> None:
    await _post(api)
    api.server.app[idem.STORE_KEY] = idem.IdempotencyStore(directory=api.directory, clock=api.clock)
    _response, body = await _post(api)
    assert body["id"] == "thing_1" and api.work.runs == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["answers", "refuses", "raises a refusal", "fails"])
async def test_a_record_kept_first_is_replaced_removed_or_left(tmp_path, end) -> None:
    store = idem.IdempotencyStore(directory=tmp_path)
    app = {idem.STORE_KEY: store}
    runs = 0

    async def _ask() -> web.StreamResponse:
        request = make_mocked_request("POST", "/x", headers={idem.HEADER: KEY}, app=app)
        request["user"] = "U1"

        async def _work() -> web.StreamResponse:
            nonlocal runs
            runs += 1
            await idem.keep_first(request)
            assert len(list(tmp_path.rglob("*.json"))) == 1
            if end == "refuses":
                return web.json_response({}, status=409)
            if end == "raises a refusal":
                raise web.HTTPForbidden
            if end == "fails":
                raise RuntimeError
            return web.json_response({"done": True})

        return await idem.run_once(request, {}, _work)

    for _ in range(2):
        try:
            last = await _ask()
        except (web.HTTPForbidden, RuntimeError):
            last = None
    kept = len(list(tmp_path.rglob("*.json")))
    if end in ("refuses", "raises a refusal"):
        assert (runs, kept) == (2, 0)
    else:
        assert (runs, kept) == (1, 1)
        if end == "fails":
            assert last.status == 404
            assert json.loads(last.body)["error"]["code"] == "idempotency_result_gone"
        else:
            assert json.loads(last.body) == {"done": True}
    assert store.claims == {}


class _Held:
    """Holds the first call of a store method in its worker thread until released."""

    def __init__(self, real: Any) -> None:
        self.real, self.calls = real, 0
        self.entered, self.release = threading.Event(), threading.Event()
        self.left = threading.Event()

    def __call__(self, *args: Any) -> Any:
        self.calls += 1
        if self.calls > 1:
            return self.real(*args)
        self.entered.set()
        assert self.release.wait(default_timeout()), "the held call was never released"
        try:
            return self.real(*args)
        finally:
            self.left.set()


async def _cancel_while_held(store: idem.IdempotencyStore, held: _Held, ask: Any) -> Any:
    """Cancel a request during its held store call, retry it, then let the call go.

    With the lock given back early the retry ends first and the held call lands on its
    record. Kept, the retry waits for the lock, so the call is let go for it to go on.
    """
    first = asyncio.ensure_future(ask())
    await async_wait_until(held.entered.is_set)
    first.cancel()
    # A second cancel, as a stop that lost patience sends, must not give the lock back.
    await asyncio.sleep(0)
    first.cancel()
    second = asyncio.ensure_future(ask())
    parked = asyncio.ensure_future(until_parked(store.lock))
    await asyncio.wait({second, parked}, return_when=asyncio.FIRST_COMPLETED)
    parked.cancel()
    held.release.set()
    await async_wait_until(held.left.is_set)
    with pytest.raises(asyncio.CancelledError):
        await first
    return await await_until(second, what="the retry")


def _asker(directory: Path, *, keeps_first: bool) -> tuple[idem.IdempotencyStore, list[int], Any]:
    """A store, the runs its work made, and a request with :data:`KEY` to it."""
    store = idem.IdempotencyStore(directory=directory)
    app = {idem.STORE_KEY: store}
    runs: list[int] = []

    async def ask() -> web.StreamResponse:
        request = make_mocked_request("POST", "/x", headers={idem.HEADER: KEY}, app=app)
        request["user"] = "U1"

        async def work() -> web.StreamResponse:
            if keeps_first:
                await idem.keep_first(request)
            runs.append(len(runs) + 1)
            return web.json_response({"run": runs[-1]}, status=202)

        return await idem.run_once(request, {}, work)

    return store, runs, ask


@pytest.mark.asyncio
async def test_a_retry_after_a_cancelled_first_save_keeps_its_own_result(tmp_path) -> None:
    store, runs, ask = _asker(tmp_path, keeps_first=True)
    held = store.save = _Held(store.save)
    second = await _cancel_while_held(store, held, ask)
    third = await ask()
    assert (second.status, json.loads(second.body)) == (202, {"run": 1})
    assert (third.status, json.loads(third.body)) == (202, {"run": 1})
    assert runs == [1]
    assert store.claims == {}


@pytest.mark.asyncio
async def test_a_save_cancelled_before_the_work_leaves_the_key_free(tmp_path) -> None:
    store, runs, ask = _asker(tmp_path, keeps_first=True)
    held = store.save = _Held(store.save)
    first = asyncio.ensure_future(ask())
    await async_wait_until(held.entered.is_set)
    first.cancel()
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    await async_wait_until(held.left.is_set)
    assert (runs, list(tmp_path.rglob("*.json")), store.claims) == ([], [], {})
    assert store._counts == {idem._digest("user:U1"): 0}


@pytest.mark.asyncio
async def test_a_result_save_that_is_cancelled_still_stops_a_second_run(tmp_path) -> None:
    store, runs, ask = _asker(tmp_path, keeps_first=False)
    held = store.save = _Held(store.save)
    second = await _cancel_while_held(store, held, ask)
    assert json.loads(second.body) == {"run": 1}
    assert runs == [1]
    assert store.claims == {}


def test_a_sweep_leaves_out_a_caller_whose_folder_cannot_be_read(tmp_path, monkeypatch) -> None:
    clock = _Clock()
    store = idem.IdempotencyStore(directory=tmp_path, clock=clock)
    record = dict.fromkeys(idem._FIELDS) | {"created_at": clock.now, "kind": idem.BODY}
    callers = [letter * 64 for letter in "abc"]
    for caller in callers:
        store.save(caller, "f" * 64, record)
    clock.now += idem.TTL_SECS + 1
    ages = store._ages

    def unreadable(caller: str) -> Any:
        if caller == callers[1]:
            raise PermissionError
        return ages(caller)

    monkeypatch.setattr(store, "_ages", unreadable)

    assert store.sweep() == 2

    assert store._counts == {callers[0]: 0, callers[1]: 1, callers[2]: 0}
    assert [path.parent.name for path in tmp_path.rglob("*.json")] == [callers[1]]


@pytest.mark.asyncio
async def test_the_disk_holds_no_key_and_no_request_body(api) -> None:
    await _post(api, {"prompt": "REQUEST-TEXT"}, **{"X-Test-Grant": "g-a"})
    (path,) = list(api.directory.rglob("*.json"))
    text = path.read_text(encoding="utf-8")
    assert KEY not in text and "REQUEST-TEXT" not in text and "g-a" not in text
    assert path.parent.name == idem._digest("grant:g-a")
    assert path.stem == idem._digest(KEY)


@pytest.mark.asyncio
async def test_a_body_too_large_to_keep_is_answered_and_runs_again(api, monkeypatch) -> None:
    monkeypatch.setattr(idem, "MAX_BODY_BYTES", 8)
    await _post(api)
    await _post(api)
    assert api.work.runs == 2


@pytest.mark.asyncio
async def test_a_turn_no_longer_kept_is_404_gone_and_not_run_again(api) -> None:
    api.kind["result"] = idem.TURN
    api.work.result_id = "gone"
    await _post(api)
    response, body = await _post(api)
    assert (response.status, _code(body)) == (404, "idempotency_result_gone")
    assert body["error"]["type"] == "not_found_error"
    assert api.work.runs == 1
    assert _rows(api)[-1]["error"] == "idempotency-result-gone"


@pytest.mark.asyncio
async def test_a_kept_turn_whose_record_cannot_be_read_is_503_not_gone(api) -> None:
    api.kind["result"] = idem.TURN
    api.work.result_id = "resp_"

    async def unreadable(_request, _result_id, _stream):
        raise idem.ResultUnreadable

    await _post(api)
    api.kind["replay"] = unreadable
    response, body = await _post(api)
    del api.kind["replay"]
    assert (response.status, _code(body)) == (503, "instance_unavailable")
    assert _rows(api)[-1]["error"] == "idempotency-result-unreadable"
    # The key keeps its result: once the record reads again it is answered.
    response, body = await _post(api)
    assert (response.status, body["id"]) == (200, "resp_1")
    assert api.work.runs == 1


@pytest.mark.asyncio
async def test_a_result_whose_file_cannot_be_written_is_answered_from_memory(api) -> None:
    def refuse(*_args, **_kwargs):
        raise PermissionError("read-only")

    api.store.save = refuse  # type: ignore[method-assign]
    await _post(api)
    _response, body = await _post(api)
    assert body["id"] == "thing_1" and api.work.runs == 1
    assert api.store.claims == {} and list(api.directory.rglob("*.json")) == []
    api.clock.now += idem.TTL_SECS
    _response, body = await _post(api)
    assert body["id"] == "thing_2"


@pytest.mark.asyncio
async def test_in_memory_results_expire_once_and_keep_the_count_true(api, monkeypatch) -> None:
    def refuse(*_args, **_kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(idem, "MAX_KEYS_PER_CALLER", 2)
    api.store.save = refuse  # type: ignore[method-assign]
    start = api.clock.now
    await _post(api, key="k1")
    api.clock.now = start + 100
    await _post(api, key="k2")
    api.clock.now = start + idem.TTL_SECS  # k1 is over, k2 is not
    assert (await _post(api, key="k3"))[0].status == 200
    # k1 again is a new key, and k2 and k3 still fill the limit.
    response, body = await _post(api, key="k1")
    assert (response.status, _code(body)) == (429, "rate_limited")
    assert api.work.runs == 3
    assert set(api.store.unwritten) == {
        (idem._digest("user:U_OWNER"), idem._digest(k)) for k in ("k2", "k3")
    }
    # Once every result is over, a sweep leaves none behind and counts none.
    api.clock.now = start + 3 * idem.TTL_SECS
    api.store._swept_at = None
    api.store.sweep()
    assert api.store.unwritten == {}
    assert api.store._counts[idem._digest("user:U_OWNER")] == 0


@pytest.mark.asyncio
async def test_running_claims_count_toward_the_per_caller_limit(api, monkeypatch) -> None:
    monkeypatch.setattr(idem, "MAX_KEYS_PER_CALLER", 1)
    api.work.release = asyncio.Event()
    first = asyncio.ensure_future(_post(api, key="k1"))
    try:
        await await_until(api.work.started, what="the work started")
        response, body = await _post(api, key="k2")
        assert (response.status, _code(body)) == (429, "rate_limited")
    finally:
        api.work.release.set()
    await await_until(first, what="the first request")
    assert api.work.runs == 1


@pytest.mark.asyncio
async def test_a_running_key_kept_first_counts_once(api) -> None:
    assert idem.MAX_KEYS_PER_CALLER == 10_000
    kept = api.directory / idem._digest("user:U_OWNER")
    kept.mkdir(parents=True)
    for n in range(9_998):
        path = kept / f"{n:064x}{idem._SUFFIX}"
        path.touch()
        os.utime(path, (api.clock.now, api.clock.now))
    release = api.work.release = asyncio.Event()
    api.work.keeps_first = True
    running = asyncio.ensure_future(_post(api, key="k-9999"))
    try:
        await await_until(api.work.started, what="the work started")
        assert len(list(kept.iterdir())) == 9_999
        api.work.release = None  # only the first request is held
        assert (await _post(api, key="k-10000"))[0].status == 200
        response, body = await _post(api, key="k-10001")
        assert (response.status, _code(body)) == (429, "rate_limited")
    finally:
        release.set()
    await await_until(running, what="the running request")
    # The end of the running request frees nothing: its key stays kept.
    assert (await _post(api, key="k-10001"))[0].status == 429
    assert api.work.runs == 2


@pytest.mark.asyncio
async def test_a_key_whose_last_write_failed_counts_once(api) -> None:
    caller = idem._digest("user:U_OWNER")
    kept = api.directory / caller
    kept.mkdir(parents=True)
    for n in range(9_998):
        path = kept / f"{n:064x}{idem._SUFFIX}"
        path.touch()
        os.utime(path, (api.clock.now, api.clock.now))
    real, saves = api.store.save, []

    def _first_only(*args: Any) -> None:
        saves.append(args)
        if len(saves) == 2:
            raise OSError("disk")
        real(*args)

    api.store.save = _first_only
    api.work.keeps_first = True
    _response, first = await _post(api, key="k-9999")
    assert list(api.store.unwritten) == [(caller, idem._digest("k-9999"))]
    assert len(list(kept.iterdir())) == 9_999
    # Counted as it goes, and counted again from the directory.
    assert api.store._counts[caller] == 9_999 == api.store._recount(caller)
    api.work.keeps_first = False
    assert (await _post(api, key="k-10000"))[0].status == 200
    response, body = await _post(api, key="k-10001")
    assert (response.status, _code(body)) == (429, "rate_limited")
    assert (await _post(api, key="k-9999"))[1] == first
    # Its time is up once, too.
    api.clock.now += idem.TTL_SECS
    assert api.store.load(caller, idem._digest("k-9999")) is None
    assert api.store._counts[caller] == 9_999


@pytest.mark.asyncio
async def test_an_ordinary_request_does_not_read_the_callers_directory(api, monkeypatch) -> None:
    await _post(api, key="k1")
    reads = []
    real = api.store._ages
    monkeypatch.setattr(api.store, "_ages", lambda caller: reads.append(caller) or real(caller))
    api.store._swept_at = api.clock.now  # no sweep is due
    for n in range(5):
        await _post(api, key=f"k-{n}")
    assert reads == []
    assert api.store._counts[idem._digest("user:U_OWNER")] == 6


@pytest.mark.asyncio
async def test_a_turn_that_left_no_id_is_gone_too(api) -> None:
    api.kind["result"] = idem.TURN
    await _post(api)
    response, body = await _post(api)
    assert (response.status, _code(body)) == (404, "idempotency_result_gone")
    assert api.work.runs == 1


# ── refusals ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["", "x" * 256, "with space", "caf\u00e9"])
async def test_a_key_outside_the_allowed_set_is_400_and_nothing_runs(api, key) -> None:
    response = await api.post(
        "/things/t1", json={"n": 1}, headers={idem.HEADER: key.encode("utf-8").decode("latin-1")}
    )
    body = await response.json()
    assert (response.status, _code(body)) == (400, "invalid_request")
    assert api.work.runs == 0
    assert _rows(api)[-1]["error"] == "idempotency-key-invalid"


@pytest.mark.asyncio
async def test_a_key_sent_twice_is_400(api) -> None:
    response = await api.post(
        "/things/t1", json={"n": 1}, headers=[(idem.HEADER, "a"), (idem.HEADER, "b")]
    )
    assert response.status == 400 and api.work.runs == 0


@pytest.mark.asyncio
async def test_a_key_of_255_characters_is_taken(api) -> None:
    response, _body = await _post(api, key="k" * idem.KEY_MAX)
    assert response.status == 200


@pytest.mark.asyncio
async def test_past_the_per_caller_limit_a_new_key_is_429_until_the_oldest_expires(
    api, monkeypatch
) -> None:
    monkeypatch.setattr(idem, "MAX_KEYS_PER_CALLER", 2)
    await _post(api, key="k1")
    api.clock.now += 100
    await _post(api, key="k2")
    response, body = await _post(api, key="k3")
    assert (response.status, _code(body)) == (429, "rate_limited")
    wait = int(response.headers["Retry-After"])
    assert wait == body["error"]["retry_after"] == idem.TTL_SECS - 100 + 1
    assert _rows(api)[-1]["error"] == "idempotency-key-limit"
    # A kept key is still answered, and another caller is not limited.
    assert (await _post(api, key="k1"))[0].status == 200
    assert (await _post(api, key="k3", **{"X-Test-Grant": "g-a"}))[0].status == 200
    api.clock.now += wait
    assert (await _post(api, key="k3"))[0].status == 200


def test_the_audit_row_never_holds_the_key() -> None:
    assert idem._AUDIT_KEY_CHARS < len(idem._digest(KEY))


# ── the real routes ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_post_responses_runs_one_turn_per_key(client) -> None:  # noqa: F811
    headers = {**AS_OWNER, idem.HEADER: KEY}
    first = await client.post(PATH, json=ASK, headers=headers)
    again = await client.post(PATH, json=ASK, headers=headers)
    one, two = await first.json(), await again.json()
    assert (first.status, again.status) == (200, 200)
    assert two["id"] == one["id"] and two["status"] == "completed"
    assert len(client.turn.entered) == 1
    assert again.headers["X-Request-Id"] != first.headers["X-Request-Id"]
    other = await client.post(PATH, json={**ASK, "input": "other"}, headers=headers)
    assert (other.status, _code(await other.json())) == (422, "idempotency_key_reused")
    assert len(client.turn.entered) == 1


def _events(text: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]


@pytest.mark.asyncio
async def test_a_streamed_turn_is_streamed_again_with_its_own_id(client) -> None:  # noqa: F811
    headers = {**AS_OWNER, idem.HEADER: KEY}
    body = {**ASK, "stream": True}
    first = _events(await (await client.post(PATH, json=body, headers=headers)).text())
    again = await client.post(PATH, json=body, headers=headers)
    assert again.content_type == "text/event-stream"
    replayed = _events(await again.text())
    assert replayed[0]["response"]["id"] == first[0]["response"]["id"]
    assert replayed[-1]["type"] == first[-1]["type"] == "response.completed"
    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_retry_while_the_turn_runs_gets_its_response_id(client) -> None:  # noqa: F811
    headers = {**AS_OWNER, idem.HEADER: KEY}
    client.turn.release = asyncio.Event()
    first = asyncio.ensure_future(client.post(PATH, json=ASK, headers=headers))
    try:
        await await_until(client.turn.started, what="the turn started")
        busy = await client.post(PATH, json=ASK, headers=headers)
        error = (await busy.json())["error"]
        assert (busy.status, error["code"]) == (409, "idempotency_key_in_use")
        other = await client.post(PATH, json={**ASK, "input": "other"}, headers=headers)
        assert "response_id" not in (await other.json())["error"]
        # The turn the id names can be read while it runs.
        read = await client.get(f"{PATH}/{error['response_id']}", headers=AS_OWNER)
        assert (read.status, (await read.json())["status"]) == (200, "in_progress")
    finally:
        client.turn.release.set()
    done = await await_until(first, what="the first request")
    assert (await done.json())["id"] == error["response_id"]


@pytest.mark.asyncio
async def test_a_turn_whose_record_is_gone_is_not_run_again(client) -> None:  # noqa: F811
    headers = {**AS_OWNER, idem.HEADER: KEY}
    first = await (await client.post(PATH, json=ASK, headers=headers)).json()
    client.server.app[RESPONSES_KEY].discard(first["id"])
    again = await client.post(PATH, json=ASK, headers=headers)
    assert (again.status, _code(await again.json())) == (404, "idempotency_result_gone")
    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_turn_record_that_cannot_be_read_is_503_and_keeps_the_key(
    client, monkeypatch  # noqa: F811
) -> None:
    headers = {**AS_OWNER, idem.HEADER: KEY}
    first = await (await client.post(PATH, json=ASK, headers=headers)).json()
    store = client.server.app[RESPONSES_KEY]
    real = store.load

    def unreadable(_response_id):
        raise PermissionError("held by another process")

    monkeypatch.setattr(store, "load", unreadable)
    again = await client.post(PATH, json=ASK, headers=headers)
    assert (again.status, _code(await again.json())) == (503, "instance_unavailable")
    monkeypatch.setattr(store, "load", real)
    after = await (await client.post(PATH, json=ASK, headers=headers)).json()
    assert after["id"] == first["id"] and len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_the_routes_own_checks_answer_first_and_use_no_key(client) -> None:  # noqa: F811
    headers = {**AS_OWNER, idem.HEADER: KEY}
    too_large = {**ASK, "input": "x" * (responses._MAX_PROMPT_BYTES + 1)}
    refused = await client.post(PATH, json=too_large, headers=headers)
    assert (refused.status, _code(await refused.json())) == (413, "payload_too_large")
    unknown = await client.post(PATH, json={**ASK, "model": "nobody"}, headers=headers)
    assert (unknown.status, _code(await unknown.json())) == (404, "model_not_found")
    # Neither used the key: a valid request with it runs.
    ran = await client.post(PATH, json=ASK, headers=headers)
    assert ran.status == 200 and len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_caller_the_route_refuses_never_reaches_a_key(client) -> None:  # noqa: F811
    headers = {**AS_OWNER, idem.HEADER: KEY}
    await client.post(PATH, json=ASK, headers=headers)
    store: idem.IdempotencyStore = client.server.app[idem.STORE_KEY]
    loads = Mock(side_effect=store.load)
    store.load = loads  # type: ignore[method-assign]
    refused = await client.post(
        PATH, json=ASK, headers={"X-Test-User": "U_SOMEONE_ELSE", idem.HEADER: KEY}
    )
    assert refused.status == 403 and loads.call_count == 0


@pytest.mark.asyncio
async def test_post_conversations_creates_one_per_key(client) -> None:  # noqa: F811
    headers = {**AS_OWNER, idem.HEADER: KEY}
    body = {"metadata": {"k": "v"}}
    one = await (await client.post("/v1/conversations", json=body, headers=headers)).json()
    two = await (await client.post("/v1/conversations", json=body, headers=headers)).json()
    assert one["id"] == two["id"]
    listed = await (await client.get("/v1/conversations", headers=AS_OWNER)).json()
    assert [row["id"] for row in listed["data"]] == [one["id"]]


@pytest.mark.asyncio
async def test_post_conversation_metadata_is_replaced_once_per_key(client) -> None:  # noqa: F811
    made = await (await client.post("/v1/conversations", json={}, headers=AS_OWNER)).json()
    path = f"/v1/conversations/{made['id']}"
    headers = {**AS_OWNER, idem.HEADER: KEY}
    await client.post(path, json={"metadata": {"k": "1"}}, headers=headers)
    await client.post(path, json={"metadata": {"k": "2"}}, headers=AS_OWNER)
    again = await (await client.post(path, json={"metadata": {"k": "1"}}, headers=headers)).json()
    # The first answer again; the later change without a key stands.
    assert again["metadata"] == {"k": "1"}
    now = await (await client.get(path, headers=AS_OWNER)).json()
    assert now["metadata"] == {"k": "2"}


# ── POST /v1/crew/artifacts, for the owner and for two grants ─────────────────


@pytest.fixture
def library(tmp_path: Path, monkeypatch) -> ArtifactStore:
    lib = ArtifactStore(tmp_path / "artifacts")
    monkeypatch.setattr(artifacts_mod, "get_default_store", lambda: lib)
    monkeypatch.setattr(arts, "sel", lambda: Mock(spec=["log_api_access"]))
    monkeypatch.setattr(idem, "sel", lambda: Mock(spec=["log_api_access"]))
    return lib


def _artifact_request(
    store: idem.IdempotencyStore,
    grant: str | None,
    scopes: str,
    *,
    path: str = arts.PATH,
    body: Any = None,
    match: dict[str, str] | None = None,
    key: str = KEY,
) -> web.Request:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id="U_HOST_OWNER", _slots={})
    app[idem.STORE_KEY] = store
    sent = {"name": "Notes", "content": "the notes"} if body is None else body
    data = json.dumps(sent).encode()
    headers = {"Content-Length": str(len(data)), idem.HEADER: key}
    request = make_mocked_request("POST", path, headers=headers, app=app, match_info=match or {})
    request._read_bytes = data
    request["app"] = ""
    request["user"] = "U_HOST_OWNER"
    if grant is not None:
        request["user"] = f"app:{grant}"
        request["app"] = f"local-grant:{grant}"
        request["is_dashboard_user"] = False
        request[CREDENTIAL_KEY] = SimpleNamespace(
            grant_id=grant, scopes=frozenset(scopes.split()), client_id="app"
        )
    return request


@pytest.mark.asyncio
async def test_post_artifacts_creates_one_per_key_and_grant(tmp_path, library) -> None:
    store = idem.IdempotencyStore(directory=tmp_path / "idem")
    made = []
    for grant in ["g-a", "g-a", "g-b", None]:
        response = await arts.api_artifact_create(
            _artifact_request(store, grant, "artifacts:write")
        )
        assert response.status == 201, response.body
        made.append(json.loads(response.body)["id"])
    assert made[0] == made[1] and len(set(made)) == 3
    assert len(library.list()) == 3


@pytest.mark.asyncio
async def test_a_grant_that_lost_its_scope_is_refused_not_replayed(tmp_path, library) -> None:
    store = idem.IdempotencyStore(directory=tmp_path / "idem")
    first = await arts.api_artifact_create(_artifact_request(store, "g-a", "artifacts:write"))
    assert first.status == 201
    again = await arts.api_artifact_create(_artifact_request(store, "g-a", "artifacts:read"))
    assert (again.status, json.loads(again.body)["error"]["code"]) == (403, "insufficient_scope")


@pytest.mark.asyncio
async def test_post_artifact_comments_adds_one_per_key(tmp_path, library) -> None:
    from kiro_crew.dashboard import crew_api_artifact_comments as comments

    store = idem.IdempotencyStore(directory=tmp_path / "idem")
    made = await arts.api_artifact_create(_artifact_request(store, "g-a", "artifacts:write"))
    art = json.loads(made.body)["id"]
    path = f"{arts.PATH}/{art}/comments"
    sent = []
    for text in ["looks good", "looks good"]:
        response = await comments.api_artifact_comments_create(
            _artifact_request(
                store,
                "g-a",
                "artifacts:write",
                path=path,
                body={"text": text},
                match={"artifact_id": art},
                key="comment-1",
            )
        )
        assert response.status == 201, response.body
        sent.append(json.loads(response.body)["id"])
    assert sent[0] == sent[1]
    assert len(library.list_comments(art)) == 1
    other = await comments.api_artifact_comments_create(
        _artifact_request(
            store,
            "g-a",
            "artifacts:write",
            path=path,
            body={"text": "another"},
            match={"artifact_id": art},
            key="comment-1",
        )
    )
    assert (other.status, json.loads(other.body)["error"]["code"]) == (
        422,
        "idempotency_key_reused",
    )
