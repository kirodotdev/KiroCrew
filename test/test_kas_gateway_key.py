"""The organization's model gateway as KAS reports it, and the owner's gateway key.

KAS pushes the gateway on ``_kiro/governance/state``; Crew keeps what a local KAS
reported and hands KAS the key with ``_kiro/gateway/setKey`` (``removeKey`` to remove
it), to every local KAS process that lists the method. The dashboard reads the state
and writes the key through ``/api/gateway-key``, owner only, refused through the relay,
and only for the HTTPS gateway URL KAS reported. No key is kept, logged, returned or
recorded.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.acp import _frame_record
from kiro_crew.acp import kas_gateway_key as gk
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.dashboard.handlers import gateway_key as handlers

_URL = "https://gateway.example.com/v1"
_KEY = "sk-gateway-" + "k" * 32
_LISTS_BOTH = {"_meta": {"kiro": {"extensionMethods": [gk.METHOD_SET_KEY, gk.METHOD_REMOVE_KEY]}}}


@pytest.fixture(autouse=True)
def _fresh():
    gk.reset_for_tests()
    yield
    gk.reset_for_tests()


def _push(state: str = "enforced", url: str = _URL, key: object = None, **extra) -> dict:
    gateway: dict = {"state": state, "url": url, **extra}
    if key is not None:
        gateway["key"] = key
    return {"gateway": gateway}


class _Runtime:
    """An initialized local KAS runtime whose ``_send_and_await`` is recorded."""

    def __init__(self, *, caps=_LISTS_BOTH, remote=False, error: Exception | None = None):
        self._agent_capabilities = caps
        self._initialized = True
        self.is_cloud_sandbox = remote
        self.sent: list[tuple[str, dict]] = []
        self._error = error
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive

    async def _send_and_await(self, method, params, timeout, *, translate=True):
        self.sent.append((method, dict(params)))
        if self._error is not None:
            raise self._error
        return {}


def _refusal(error_type: str | None = None) -> AcpRuntimeError:
    exc = AcpRuntimeError("RPC error")
    data = {"errorType": error_type} if error_type else {}
    exc.rpc_error = {"code": -32000, "message": "refused", "data": data}
    return exc


async def _noted(runtime, params) -> None:
    gk.note_push(runtime, params)


# ── the push ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("params", "expect"),
    [
        ({}, gk.DISABLED),
        ({"gateway": "x"}, gk.UNKNOWN),
        ({"gateway": {"state": "disabled"}}, gk.DISABLED),
        ({"gateway": {"state": "later"}}, gk.UNKNOWN),
        ({"gateway": {"state": "enforced"}}, gk.UNKNOWN),
        ({"gateway": {"state": "enforced", "url": ""}}, gk.UNKNOWN),
    ],
    ids=["no-field", "not-a-map", "disabled", "unknown-state", "no-url", "empty-url"],
)
def test_a_push_reads_as_disabled_or_unknown(params, expect):
    assert gk.parse_gateway(params) == expect


def test_a_grace_push_keeps_its_date_and_key_state():
    status = gk.parse_gateway(
        _push(
            "grace",
            enforcedDate="2027-01-15",
            key={"stored": True, "updatedBy": "user", "updatedAt": "2026-12-03T00:00:00Z"},
        )
    )
    assert status == gk.GatewayStatus(
        "grace", _URL, "2027-01-15", gk.KeyState(True, "user", "2026-12-03T00:00:00Z")
    )
    assert status.uses_gateway is True


@pytest.mark.parametrize(
    ("key", "expect"),
    [
        ({"stored": False}, gk.KeyState(False)),
        ({"stored": True}, gk.KeyState(True, "admin", "")),
        ({"stored": True, "updatedBy": "robot"}, gk.KeyState(True, "admin", "")),
        ({"stored": "yes"}, None),
    ],
    ids=["none", "no-writer", "unknown-writer", "unreadable"],
)
def test_the_key_state_never_holds_a_key(key, expect):
    assert gk.parse_gateway(_push(key=key)).key == expect


@pytest.mark.asyncio
async def test_a_local_push_is_kept_and_a_cloud_sandboxs_is_not():
    remote, local = _Runtime(remote=True), _Runtime()
    await _noted(remote, _push(key={"stored": True}))
    assert gk.current_status() is None
    await _noted(local, _push(key={"stored": False}))
    snap = gk.snapshot()
    assert snap["state"] == "enforced" and snap["url"] == _URL
    assert snap["key"] == {"stored": False, "updatedBy": "", "updatedAt": ""}
    assert snap["canEnterKey"] is True


@pytest.mark.asyncio
async def test_a_disabled_gateway_shows_no_url_and_no_key_entry():
    await _noted(_Runtime(), {"gateway": {"state": "disabled", "url": _URL}})
    snap = gk.snapshot()
    assert snap == {
        "state": "disabled",
        "url": "",
        "enforcedDate": "",
        "key": None,
        "canEnterKey": False,
        "insecureUrl": False,
    }


@pytest.mark.asyncio
async def test_an_older_kas_without_the_field_never_hides_the_gateway():
    aware, older = _Runtime(), _Runtime()
    await _noted(aware, _push())
    await _noted(older, {"policyState": "in-force"})
    assert gk.snapshot()["url"] == _URL


@pytest.mark.asyncio
async def test_the_newest_live_gateway_aware_push_wins():
    first, second = _Runtime(), _Runtime()
    await _noted(first, _push(url="https://old.example.com"))
    await _noted(second, _push())
    assert gk.snapshot()["url"] == _URL
    second.alive = False
    assert gk.snapshot()["url"] == "https://old.example.com"


@pytest.mark.asyncio
async def test_the_gateway_stays_shown_after_its_agent_ends():
    rt = _Runtime()
    await _noted(rt, _push())
    rt.alive = False
    snap = gk.snapshot()
    assert snap["url"] == _URL and snap["canEnterKey"] is False


@pytest.mark.asyncio
async def test_a_plain_http_gateway_takes_no_key_and_says_why():
    rt = _Runtime()
    await _noted(rt, _push(url="http://gateway.example.com"))
    snap = gk.snapshot()
    assert snap["canEnterKey"] is False and snap["insecureUrl"] is True


def test_a_runtime_whose_sandbox_answer_is_unreadable_counts_as_remote():
    assert gk._is_remote(SimpleNamespace()) is True
    assert gk._is_remote(SimpleNamespace(is_cloud_sandbox=False)) is False


def test_before_any_push_the_state_is_none():
    assert gk.snapshot()["state"] == gk.STATE_NONE


@pytest.mark.asyncio
async def test_a_bad_push_never_raises_into_the_reader():
    class _Boom:
        @property
        def is_cloud_sandbox(self):
            raise RuntimeError("boom")

    gk.note_push(_Boom(), _push())
    assert gk.current_status() is None


@pytest.mark.asyncio
async def test_the_log_names_a_digest_not_the_url(caplog):
    caplog.set_level(logging.INFO, logger=gk.__name__)
    await _noted(_Runtime(), _push())
    assert gk.url_digest(_URL) in caplog.text
    assert _URL not in caplog.text


@pytest.mark.asyncio
async def test_the_reader_loop_notes_a_kas_push_and_still_routes_it():
    from acp_runtime_helpers import _drain, _feed, _make_runtime, _start_reader, _stop_reader

    rt, reader, _ = _make_runtime()
    rt._agent_capabilities = _LISTS_BOTH
    task = await _start_reader(rt)
    try:
        _feed(
            reader,
            {"jsonrpc": "2.0", "method": gk.METHOD_GOVERNANCE_STATE, "params": _push()},
        )
        await _drain(reader)
    finally:
        await _stop_reader(task)
    assert gk.snapshot()["url"] == _URL


@pytest.mark.asyncio
async def test_an_engine_that_takes_no_gateway_key_is_not_read():
    from acp_runtime_helpers import _drain, _feed, _make_runtime, _start_reader, _stop_reader

    rt, reader, _ = _make_runtime()
    task = await _start_reader(rt)
    try:
        _feed(
            reader,
            {"jsonrpc": "2.0", "method": gk.METHOD_GOVERNANCE_STATE, "params": _push()},
        )
        await _drain(reader)
    finally:
        await _stop_reader(task)
    assert gk.current_status() is None


# ── key writes ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_set_key_reaches_every_local_kas_that_lists_it():
    first, second, remote, unlisted = (
        _Runtime(),
        _Runtime(),
        _Runtime(remote=True),
        _Runtime(caps={}),
    )
    for rt in (first, second, remote, unlisted):
        await _noted(rt, _push(key={"stored": False}))
    await gk.set_key(_URL, _KEY)
    assert first.sent == second.sent == [(gk.METHOD_SET_KEY, {"url": _URL, "key": _KEY})]
    assert remote.sent == unlisted.sent == []
    assert gk.snapshot()["key"]["stored"] is True


@pytest.mark.asyncio
async def test_remove_key_reaches_every_local_kas():
    first, second = _Runtime(), _Runtime()
    for rt in (first, second):
        await _noted(rt, _push(key={"stored": True}))
    await gk.remove_key(_URL)
    assert first.sent == second.sent == [(gk.METHOD_REMOVE_KEY, {"url": _URL})]
    assert gk.snapshot()["key"] == {"stored": False, "updatedBy": "", "updatedAt": ""}


@pytest.mark.asyncio
async def test_a_dead_runtime_is_skipped_and_none_left_is_no_agent():
    rt = _Runtime()
    await _noted(rt, _push())
    rt.alive = False
    with pytest.raises(gk.KeyWriteError) as caught:
        await gk.set_key(_URL, _KEY)
    assert caught.value.reason == gk.REASON_NO_AGENT
    assert rt.sent == []


@pytest.mark.asyncio
async def test_one_answering_process_is_enough():
    good, bad = _Runtime(), _Runtime(error=asyncio.TimeoutError())
    for rt in (bad, good):
        await _noted(rt, _push())
    await gk.set_key(_URL, _KEY)
    assert good.sent and bad.sent


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (_refusal(gk.ERROR_KEY_FILE_UNREADABLE), gk.REASON_KEY_FILE_UNREADABLE),
        (_refusal(gk.ERROR_KEY_FILE_UNWRITABLE), gk.REASON_KEY_FILE_UNWRITABLE),
        (_refusal(), gk.REASON_REFUSED),
        (asyncio.TimeoutError(), gk.REASON_FAILED),
    ],
    ids=["unreadable", "unwritable", "refused", "timeout"],
)
@pytest.mark.asyncio
async def test_a_failed_write_names_its_reason_and_not_the_key(error, reason, caplog):
    rt = _Runtime(error=error)
    await _noted(rt, _push())
    with pytest.raises(gk.KeyWriteError) as caught:
        await gk.set_key(_URL, _KEY)
    assert caught.value.reason == reason
    assert _KEY not in str(caught.value) and _KEY not in caplog.text
    assert _URL not in caplog.text


@pytest.mark.asyncio
async def test_the_processes_are_written_at_once_and_a_hung_one_is_bounded(monkeypatch):
    """A process that never answers is cut at the bound; the one that answered counts."""
    from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, FALLBACK_TIMEOUT_SECS

    # A bound of one poll interval: an answer that needs no wait lands first, since
    # its step is scheduled before the bound's timer; a hung one is cut.
    monkeypatch.setattr(gk, "REQUEST_TIMEOUT_SECS", 0)
    monkeypatch.setattr(gk, "_SEND_BOUND_SLACK_SECS", DEFAULT_INTERVAL_SECS)
    started: list[str] = []

    class _Hung(_Runtime):
        async def _send_and_await(self, method, params, timeout, *, translate=True):
            started.append("hung")
            await asyncio.Event().wait()

    hung, good = _Hung(), _Runtime()
    for rt in (hung, good):
        await _noted(rt, _push())
    await asyncio.wait_for(gk.set_key(_URL, _KEY), FALLBACK_TIMEOUT_SECS)
    assert started == ["hung"] and good.sent


@pytest.mark.asyncio
async def test_a_write_from_another_loop_runs_on_the_runtimes_loop():
    rt = _Runtime()
    await _noted(rt, _push())
    loops: list[asyncio.AbstractEventLoop] = []
    original = rt._send_and_await

    async def _recording(method, params, timeout, *, translate=True):
        loops.append(asyncio.get_running_loop())
        return await original(method, params, timeout, translate=translate)

    rt._send_and_await = _recording
    runtime_loop = asyncio.get_running_loop()
    await asyncio.to_thread(asyncio.run, gk.set_key(_URL, _KEY))
    assert loops == [runtime_loop]


def test_the_recorder_drops_the_key_from_a_written_set_key():
    frame = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": gk.METHOD_SET_KEY,
        "params": {"url": _URL, "key": _KEY},
    }
    line = _frame_record._frame_line(json.dumps(frame).encode())
    assert _KEY.encode() not in line
    assert json.loads(line)["params"]["key"] == "[gateway key not recorded]"


# ── the chat error's key-entry kind ──────────────────────────────────────────


def _gateway_frame(error_type: str) -> dict:
    return {
        "code": -32000,
        "message": "Enter your gateway key to use Kiro through your organization\u2019s gateway.",
        "data": {
            "errorType": error_type,
            "retryErrorType": "CLIENT_ERROR",
            "errorSource": "gateway",
        },
    }


@pytest.mark.parametrize(
    ("error_type", "needed"),
    [
        ("GatewayKeyMissingError", True),
        ("GatewayKeyRejectedError", True),
        ("GatewayError", False),
        ("GatewayConfigurationError", False),
    ],
)
def test_only_a_missing_or_rejected_key_offers_key_entry(error_type, needed):
    from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta

    with pytest.raises(AcpError) as caught:
        _raise_acp_error(_gateway_frame(error_type), None, backend="kas")
    assert caught.value.gateway_key_needed is needed
    meta = _terminal_error_meta(caught.value)
    assert (meta == {"kind": "gateway_key"}) is needed


# ── the routes ────────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def client(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    monkeypatch.setattr(handlers, "_relayed", lambda request: False)
    monkeypatch.setattr(handlers, "_audit", lambda *args: None)
    app = web.Application()
    handlers.register(app)
    test_client = TestClient(TestServer(app))
    await test_client.start_server()
    yield test_client
    await test_client.close()


@pytest.mark.asyncio
async def test_the_status_read_carries_no_key(client):
    rt = _Runtime()
    await _noted(rt, _push(key={"stored": True, "updatedBy": "user"}))
    resp = await client.get(handlers.GATEWAY_KEY_PATH)
    assert resp.status == 200
    body = await resp.json()
    assert body["url"] == _URL and body["key"]["stored"] is True and body["canEnterKey"] is True
    assert "key" not in body["key"] and body["relayed"] is False


@pytest.mark.asyncio
async def test_through_the_relay_the_read_offers_no_key_entry(client, monkeypatch):
    rt = _Runtime()
    await _noted(rt, _push())
    monkeypatch.setattr(handlers, "_relayed", lambda request: True)
    body = await (await client.get(handlers.GATEWAY_KEY_PATH)).json()
    assert body["canEnterKey"] is False and body["relayed"] is True


def test_a_shared_crew_teammate_does_not_get_the_owners_key_routes():
    from kiro_crew.shared_crew.teammate_access import is_owner_only_for_teammates

    for method in ("GET", "PUT", "DELETE"):
        request = SimpleNamespace(path=handlers.GATEWAY_KEY_PATH, method=method, headers={})
        assert is_owner_only_for_teammates(request) is True


@pytest.mark.asyncio
async def test_put_hands_kas_the_trimmed_key(client):
    rt = _Runtime()
    await _noted(rt, _push(key={"stored": False}))
    resp = await client.put(handlers.GATEWAY_KEY_PATH, json={"url": _URL, "key": f"  {_KEY}\n"})
    assert resp.status == 200
    body = await resp.text()
    assert _KEY not in body
    assert rt.sent == [(gk.METHOD_SET_KEY, {"url": _URL, "key": _KEY})]


@pytest.mark.asyncio
async def test_delete_asks_kas_to_remove_the_key(client):
    rt = _Runtime()
    await _noted(rt, _push(key={"stored": True}))
    resp = await client.delete(handlers.GATEWAY_KEY_PATH, json={"url": _URL})
    assert resp.status == 200
    assert rt.sent == [(gk.METHOD_REMOVE_KEY, {"url": _URL})]


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"url": _URL}, 400, "invalid_body"),
        ({"url": _URL, "key": "   "}, 400, "invalid_body"),
        ({"url": _URL, "key": "a\nb"}, 400, "invalid_body"),
        ({"url": _URL, "key": "k" * 9000}, 400, "invalid_body"),
        ({"key": _KEY}, 400, "invalid_body"),
        ({"url": "https://other.example.com", "key": _KEY}, 409, "url_changed"),
    ],
    ids=["no-key", "blank-key", "control-char", "too-long", "no-url", "other-url"],
)
@pytest.mark.asyncio
async def test_a_bad_put_is_refused_before_kas_sees_it(client, body, status, code):
    rt = _Runtime()
    await _noted(rt, _push())
    resp = await client.put(handlers.GATEWAY_KEY_PATH, json=body)
    assert resp.status == status and (await resp.json())["code"] == code
    assert rt.sent == []


@pytest.mark.asyncio
async def test_a_key_never_goes_to_a_plain_http_gateway(client):
    rt = _Runtime()
    await _noted(rt, _push(url="http://gateway.example.com"))
    resp = await client.put(
        handlers.GATEWAY_KEY_PATH, json={"url": "http://gateway.example.com", "key": _KEY}
    )
    assert resp.status == 409 and (await resp.json())["code"] == "insecure_url"
    assert rt.sent == []


@pytest.mark.asyncio
async def test_no_gateway_reported_is_url_changed(client):
    resp = await client.put(handlers.GATEWAY_KEY_PATH, json={"url": _URL, "key": _KEY})
    assert resp.status == 409


@pytest.mark.asyncio
async def test_no_live_kas_is_503(client):
    rt = _Runtime()
    await _noted(rt, _push())
    rt.alive = False
    resp = await client.put(handlers.GATEWAY_KEY_PATH, json={"url": _URL, "key": _KEY})
    assert resp.status == 503 and (await resp.json())["code"] == gk.REASON_NO_AGENT


@pytest.mark.asyncio
async def test_a_relayed_write_is_refused(client, monkeypatch):
    rt = _Runtime()
    await _noted(rt, _push())
    monkeypatch.setattr(handlers, "_relayed", lambda request: True)
    for call in (client.put, client.delete):
        resp = await call(handlers.GATEWAY_KEY_PATH, json={"url": _URL, "key": _KEY})
        assert resp.status == 403 and (await resp.json())["code"] == "enter_key_on_this_computer"
    assert rt.sent == []


@pytest.mark.asyncio
async def test_a_non_owner_reads_and_writes_nothing(client, monkeypatch):
    rt = _Runtime()
    await _noted(rt, _push())
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: False,
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared_access.sel", MagicMock(), raising=False
    )
    for call in (client.get, client.put, client.delete):
        resp = await call(handlers.GATEWAY_KEY_PATH, json={"url": _URL, "key": _KEY})
        assert resp.status in (401, 403)
    assert rt.sent == []


def test_the_audit_record_names_a_digest_not_the_url_or_key(monkeypatch):
    recorded: list[dict] = []
    fake = SimpleNamespace(log_api_access=lambda **kwargs: recorded.append(kwargs))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: fake)
    handlers._audit(SimpleNamespace(get=lambda _k: "owner"), "gateway.key.set", _URL, "allowed")
    assert recorded and recorded[0]["resources"] == f"url_digest={gk.url_digest(_URL)}"
    assert _URL not in repr(recorded)
