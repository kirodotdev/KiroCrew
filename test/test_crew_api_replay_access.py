"""What a retried ``Idempotency-Key`` answers an app whose access went meanwhile.

The requests run on the real routes behind the real token auth, under a real grant record.
Each withdrawal is made on that record after the retry was let in: as the row of the replay is
written, and between two writes of a streamed one. The result stays kept, so the same key
answers it once the owner gives the access back, and no retry runs the request again.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import test_crew_api_open_request_scopes as _open
from test_crew_api_app_credential import _bearer, _grant
from test_crew_api_installed_grant_routes import OWNER, _tok
from test_crew_api_response_withdrawal import _change

from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard import crew_api_response_reads as reads
from kiro_crew.dashboard import crew_api_response_stream as events_of
from kiro_crew.dashboard import local_authorization as la

_hermetic_home = _open._hermetic_home
_a_real_install_of_each_app = _open._a_real_install_of_each_app
audit = _open.audit
clear_nonces = _open.clear_nonces
clock = _open.clock
enabled = _open.enabled
real = _open.real
rows = _open.rows
store = _open.store
grant_id = _open.grant_id

PATH, ASKED = _open.PATH, _open.ASKED
CONVERSATIONS = "/v1/conversations"
KEY = {"Idempotency-Key": "retry-1"}
LOST = sorted(_open.REFUSED)


def _once_after(monkeypatch, module: Any, name: str, change: Any) -> None:
    """Make *change* once, in a thread as the owner's routes do, after *module*'s *name*."""
    real_call, made = getattr(module, name), []

    async def _then(*args: Any, **kwargs: Any) -> Any:
        answer = await real_call(*args, **kwargs)
        if not made:
            made.append(True)
            await asyncio.to_thread(change)
        return answer

    monkeypatch.setattr(module, name, _then)


async def _retry(real, path: str, token: str, body: Any) -> tuple[int, dict[str, Any]]:
    answer = await real.post(path, headers={**_bearer(token), **KEY}, json=body)
    return answer.status, await answer.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["", "revoked", "paused"])
async def test_a_kept_result_is_judged_as_it_leaves(
    real, store, clock, monkeypatch, grant_id, lost
) -> None:
    token = _grant(store, clock, scope="responses:write conversations:read")["access_token"]
    grant = store.verify(token).grant_id

    def change() -> None:
        if lost == "revoked":
            assert store.revoke_grant(grant, caller=OWNER)
        elif lost == "paused":
            assert store.update(grant, pause=True, bots=None, caller=OWNER)

    first = await _retry(real, CONVERSATIONS, token, {})
    assert first[0] == 200, first
    with monkeypatch.context() as patch:
        _once_after(patch, idempotency, "_audit", change)
        status, body = await _retry(real, CONVERSATIONS, token, {})
    if not lost:
        assert (status, body) == first
        return
    refused = {"revoked": (401, "token_revoked"), "paused": (403, "grant_paused")}[lost]
    assert (status, body["error"]["code"]) == refused
    assert first[1]["id"] not in json.dumps(body)
    if lost == "paused":
        assert store.resume(grant, caller=OWNER)
        assert await _retry(real, CONVERSATIONS, token, {}) == first


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", LOST)
async def test_a_kept_turn_is_judged_as_it_leaves(real, store, monkeypatch, grant_id, lost) -> None:
    token = _tok(store)
    first = await _retry(real, PATH, token, ASKED)
    assert first[0] == 200, first
    with monkeypatch.context() as patch:
        _once_after(patch, idempotency, "_audit", lambda: _change(lost, patch, store, grant_id))
        status, body = await _retry(real, PATH, token, ASKED)
    assert status in (401, 403, 404)
    assert body["error"]["code"] == _open.REFUSED[lost]
    assert first[1]["id"] not in json.dumps(body)
    if lost in ("only_this_bot", "bot_deleted"):  # given back as the patch ends
        assert await _retry(real, PATH, token, ASKED) == first
    assert len(real.turn.entered) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,after",
    [
        ("body", "_audit"),
        ("turn", "_audit"),
        ("stream", "_audit"),
        ("turn", "_find"),
        ("stream", "_find"),
    ],
)
async def test_a_token_that_only_ran_out_is_answered_the_kept_result(
    real, store, clock, monkeypatch, grant_id, kind, after
) -> None:
    if kind == "body":
        path, asked = CONVERSATIONS, {}
        token = _grant(store, clock, scope="responses:write conversations:read")["access_token"]
    else:
        path, asked, token = PATH, {**ASKED, "stream": kind == "stream"}, _tok(store)

    async def send() -> tuple[int, str]:
        answer = await real.post(path, headers={**_bearer(token), **KEY}, json=asked)
        return answer.status, await answer.text()

    def run_out() -> None:
        clock.now += la.ACCESS_TTL_SECS + 1

    first = await send()
    assert first[0] == 200, first
    with monkeypatch.context() as patch:
        module = reads if kind == "stream" or after == "_find" else idempotency
        _once_after(patch, module, after, run_out)
        assert await send() == first
    assert store.verify(token) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", LOST)
async def test_a_streamed_retry_is_judged_as_it_starts(
    real, store, monkeypatch, grant_id, lost
) -> None:
    token = _tok(store)
    asked = {**ASKED, "stream": True}
    first = await real.post(PATH, headers={**_bearer(token), **KEY}, json=asked)
    made = _open._events(await first.text())[0]["response"]["id"]
    with monkeypatch.context() as patch:
        _once_after(patch, reads, "_audit", lambda: _change(lost, patch, store, grant_id))
        status, body = await _retry(real, PATH, token, asked)
    assert status in (401, 403, 404)
    assert body["error"]["code"] == _open.REFUSED[lost]
    assert made not in json.dumps(body)
    assert len(real.turn.entered) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["app_off", "bots_chat", "responses_write", "revoked"])
async def test_a_streamed_retry_stops_at_the_write_after_the_withdrawal(
    real, store, audit, monkeypatch, grant_id, lost
) -> None:
    headers = {**_bearer(_tok(store)), **KEY}
    asked = {**ASKED, "stream": True}
    first = _open._events(await (await real.post(PATH, headers=headers, json=asked)).text())
    assert first[-1]["type"] == "response.completed"
    with monkeypatch.context() as patch:
        # One event a write: this asks where the stream stops.
        patch.setattr(events_of, "WRITE_BYTES", 1)
        patch.setattr(idempotency, "sel", lambda: audit)
        _once_after(
            patch, reads, "write_sse_or_abort", lambda: _change(lost, patch, store, grant_id)
        )
        got = _open._events(await (await real.post(PATH, headers=headers, json=asked)).text())
    assert got[0] == first[0]
    assert [(e["type"], e.get("code"), e["sequence_number"]) for e in got[1:]] == [
        ("error", _open.REFUSED[lost], first[1]["sequence_number"])
    ]
    seen = [call.kwargs for call in audit.log_api_access.call_args_list]
    assert [row for row in seen if row["operation"] == idempotency.OPERATION] == []
    assert len(real.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_long_streamed_retry_is_judged_once_per_bounded_write(
    real, store, monkeypatch, grant_id
) -> None:
    real.turn.rows = [("chunk", _open._line(n), None) for n in range(600)]
    headers = {**_bearer(_tok(store)), **KEY}
    asked = {**ASKED, "stream": True}
    first = _open._events(await (await real.post(PATH, headers=headers, json=asked)).text())
    sent: list[int] = []
    judged: list[int] = []
    write, refusal = reads.write_sse_or_abort, reads.app_credential_refusal_for

    async def _write(request: Any, resp: Any, data: bytes) -> None:
        sent.append(len(data))
        await write(request, resp, data)

    async def _refusal(*args: Any, **kwargs: Any) -> Any:
        judged.append(len(sent))
        return await refusal(*args, **kwargs)

    monkeypatch.setattr(reads, "write_sse_or_abort", _write)
    monkeypatch.setattr(reads, "app_credential_refusal_for", _refusal)
    again = _open._events(await (await real.post(PATH, headers=headers, json=asked)).text())
    assert again == first
    # Once after the turn is read, then once before each write.
    assert judged == [0, *range(len(sent))]
    assert 4 <= len(sent) < len(first) / 10
