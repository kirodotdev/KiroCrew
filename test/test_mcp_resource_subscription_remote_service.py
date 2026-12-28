"""The subscription service around remote holders: where remote records are kept,
the dormant-record reviver, the restart-gated switch, and the service's close.

Split from ``test_mcp_resource_subscription_remote.py`` (whose fixtures and
helpers it uses) to keep each file under the line cap.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import pytest_asyncio
from fake_streamable_http_mcp_server import FakeStreamableHttpServer
from test_mcp_resource_subscription_remote import (
    SERVER,
    SESSION,
    URI,
    URI2,
    _service,
    _subscribed,
    _Vault,
)

from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.mcp_gateway import resource_holder_http as rh
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
)
from kiro_crew.mcp_gateway.resource_subscriptions import (
    REFUSED_REMOTE_DISABLED,
    RecordingSink,
    SubscribeRefused,
)
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest_asyncio.fixture
async def server():
    fake = await FakeStreamableHttpServer().start()
    yield fake
    await fake.stop()


@pytest.fixture(autouse=True)
def _no_leftover_links():
    yield
    assert not rh._LINKS, "a remote link outlived its holders"


def _stdio(session: str = SESSION) -> HolderRecord:
    return HolderRecord(
        session_key=session,
        channel_id="",
        server="local-docs",
        register={"server": "local-docs"},
        initialize={"protocolVersion": "2025-06-18"},
        uris=["file:///notes.md"],
    )


def _remote(session: str = SESSION, server: str = SERVER) -> HolderRecord:
    return HolderRecord(
        session_key=session,
        channel_id="",
        server=server,
        register={},
        initialize={},
        transport="http",
        url="https://files.example/mcp",
        agent="agent-a",
        uris=[URI],
    )


def _base_build_put(path: Any, record: HolderRecord) -> None:
    """What a build that predates remote records does on a stdio put: it reads the
    rows it can parse (a remote row has no register or initialize) and rewrites."""
    doc = json.loads(path.read_text()) if path.exists() else {"version": 1, "holders": []}
    kept = [h for h in doc["holders"] if "register" in h and "initialize" in h]
    kept = [h for h in kept if (h["session_key"], h["server"]) != record.key]
    path.write_text(json.dumps({"version": 1, "holders": [*kept, record.to_json()]}))


def test_a_stdio_write_by_an_older_build_keeps_the_remote_records(tmp_path):
    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    store.put(_remote())
    store.put(_stdio())
    _base_build_put(store.path, _stdio("dashboard:other"))  # rolled back, then upgraded
    assert {(r.session_key, r.server) for r in store.load()} == {
        (SESSION, "local-docs"),
        ("dashboard:other", "local-docs"),
        (SESSION, SERVER),
    }


def test_a_change_to_one_transport_writes_only_its_file(tmp_path, monkeypatch):
    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    store.put(_stdio())
    store.put(_remote())
    written: list[str] = []
    real = store._write_file
    monkeypatch.setattr(
        store, "_write_file", lambda path, records: (written.append(path.name), real(path, records))
    )
    store.put(_remote(server="docs"))
    assert written == ["remote-subscriptions.json"]
    written.clear()
    assert store.remove(SESSION, "local-docs") == 1
    assert written == ["subscriptions.json"]


def test_a_stdio_and_a_remote_row_under_one_name_keep_both_and_say_so(tmp_path):
    from kiro_crew.mcp_gateway.resource_subscription_store import StoreUnreadable

    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    store.put(_remote(server="local-docs"))
    _base_build_put(store.path, _stdio())  # the same session and server, as stdio
    before = (store.path.read_text(), store.remote_path.read_text())
    with pytest.raises(StoreUnreadable, match="both a stdio subscription and a remote one"):
        store.put(_stdio("dashboard:other"))
    assert (store.path.read_text(), store.remote_path.read_text()) == before


def test_a_first_remote_record_is_the_last_write(tmp_path, monkeypatch):
    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    written: list[str] = []
    real = store._write_file

    def full_disk(path, records):
        written.append(path.name)
        if path.name == "subscriptions.json":
            raise OSError(28, "No space left on device")
        real(path, records)

    monkeypatch.setattr(store, "_write_file", full_disk)
    with pytest.raises(OSError):
        store.put(_remote())
    # The refused put left nothing a restart would restore.
    assert written == ["subscriptions.json"]
    assert not store.remote_path.exists()


def _clash(tmp_path: Any) -> ResourceSubscriptionStore:
    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    store.put(_remote(server="local-docs"))
    _base_build_put(store.path, _stdio())  # the same session and server, as stdio
    return store


def test_an_offline_removal_resolves_a_clash_by_id(tmp_path):
    from kiro_crew.mcp_gateway.resource_subscription_store import SubscriptionMeta

    store = _clash(tmp_path)
    remote = store._files()[1][0]
    remote.subscriptions[URI] = SubscriptionMeta(id="sub-remote")
    store._write_file(store.remote_path, [remote])
    assert store.remove_subscription("sub-remote")
    assert [(r.session_key, r.server, r.remote) for r in store.load()] == [
        (SESSION, "local-docs", False)
    ]


def test_retiring_a_session_resolves_a_clash(tmp_path):
    store = _clash(tmp_path)
    assert store.remove(SESSION, "local-docs") == 1
    assert store.load() == []


def test_automations_marks_a_clash_unreadable_rather_than_hide_a_row(tmp_path):
    from kiro_crew import automations_inventory as inventory

    store = _clash(tmp_path)
    with pytest.raises(Exception, match="both a stdio subscription and a remote one"):
        inventory._resource_rows(
            store.path.read_bytes(), True, remote_raw=store.remote_path.read_bytes()
        )


def test_a_saved_key_never_moves_between_the_files_in_one_put(tmp_path):
    from kiro_crew.mcp_gateway.resource_subscription_store import StoreUnreadable

    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    store.put(_remote(server="local-docs"))
    before = store.remote_path.read_text()
    with pytest.raises(StoreUnreadable, match="another transport"):
        store.put(_stdio())  # the same session and server name, now stdio
    assert store.remote_path.read_text() == before and store.load()[0].remote


def test_an_offline_removal_drops_a_shadowed_copy_first(tmp_path):
    from kiro_crew.mcp_gateway.resource_subscription_store import SubscriptionMeta

    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    record = _remote()
    record.subscriptions[URI] = SubscriptionMeta(id="sub-1")
    store.put(record)
    # A move cut short: the stdio file still holds the remote row it moved out.
    store._write_file(store.path, [record])
    assert store.remove_subscription("sub-1")
    assert store.load() == []  # nothing comes back on a restart


def test_a_cut_holder_delivers_nothing_before_its_pause_is_saved(tmp_path):
    from types import SimpleNamespace

    service = rs.ResourceSubscriptionService(
        store=ResourceSubscriptionStore(tmp_path / "subscriptions.json"),
        socket_path=lambda: None,
        sink=RecordingSink(),
        settings=lambda: McpResourceSubscriptionsConfig(enabled=True),
    )
    record = _remote()
    service._records[record.key] = record
    service._holders[record.key] = SimpleNamespace(cut_reason="")  # type: ignore[assignment]
    assert not service.paused(SESSION, SERVER, URI)
    service._holders[record.key].cut_reason = "tools switched off"  # type: ignore[attr-defined]
    assert service.paused(SESSION, SERVER, URI)


@pytest.mark.asyncio
async def test_one_stalled_restore_check_holds_up_no_other(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway.resource_remote_admission import _dormant_keys

    monkeypatch.setattr(rs, "RESTORE_CHECK_SECS", 0.05)  # flake-ok: the bound under test
    stalled = asyncio.Event()

    async def check(record: HolderRecord) -> bool:
        if record.session_key == "dashboard:stalled":
            await stalled.wait()  # a checkout on a filesystem that does not answer
        return True

    service = SimpleNamespace(_remote_still_admitted=check, _remote_off=lambda _s: "")
    dormant = await _dormant_keys(
        service,  # type: ignore[arg-type]
        [_remote("dashboard:stalled"), _remote()],
        McpResourceSubscriptionsConfig(enabled=True, remote_enabled=True),
    )
    assert list(dormant) == [("dashboard:stalled", SERVER)]
    assert "could not be checked" in dormant[("dashboard:stalled", SERVER)]


@pytest.mark.asyncio
async def test_a_stalled_restore_check_is_asked_once_across_passes(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway.resource_remote_admission import _dormant_keys

    monkeypatch.setattr(rs, "RESTORE_CHECK_SECS", 0.05)  # flake-ok: the bound under test
    stalled, asked = asyncio.Event(), []

    async def check(record: HolderRecord) -> bool:
        asked.append(record.key)
        await stalled.wait()  # a read blocked on a checkout that does not answer
        return True

    service = SimpleNamespace(_remote_still_admitted=check, _remote_off=lambda _s: "")
    settings = McpResourceSubscriptionsConfig(enabled=True, remote_enabled=True)
    records = [_remote()]  # the service's own record, the same one on every pass
    for _ in range(3):  # three reviver passes while it stays stalled
        dormant = await _dormant_keys(service, records, settings)  # type: ignore[arg-type]
        assert (SESSION, SERVER) in dormant
    assert asked == [(SESSION, SERVER)]  # one read in flight, never a second worker
    stalled.set()
    assert await _dormant_keys(service, records, settings) == {}  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_an_answer_from_before_a_pass_is_asked_again(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway.resource_remote_admission import _dormant_keys

    monkeypatch.setattr(rs, "RESTORE_CHECK_SECS", 0.05)  # flake-ok: the bound under test
    slow, asked = asyncio.Event(), []
    off = "'remote' has tools switched off for this session; it resumes once they are on again"

    async def check(record: HolderRecord) -> "bool | str":
        asked.append(record.key)
        if len(asked) == 1:
            await slow.wait()  # slower than one pass's bound
            return True
        return off  # the tools were switched off while the reviver slept

    service = SimpleNamespace(_remote_still_admitted=check, _remote_off=lambda _s: "")
    settings = McpResourceSubscriptionsConfig(enabled=True, remote_enabled=True)
    records = [_remote()]
    assert await _dormant_keys(service, records, settings)  # type: ignore[arg-type]
    slow.set()  # it answers True while the reviver sleeps
    pending = service._restore_checks[(SESSION, SERVER)][1]
    await await_until(pending)
    # That True predates the switch-off: the pass asks again and keeps it dormant.
    assert await _dormant_keys(service, records, settings) == {(SESSION, SERVER): off}  # type: ignore[arg-type]
    assert len(asked) == 2


def test_a_slow_restore_check_gets_a_longer_wait_up_to_the_cap(monkeypatch):
    from kiro_crew.mcp_gateway import resource_remote_admission as ra

    monkeypatch.setattr(rs, "RESTORE_CHECK_SECS", 10.0)  # flake-ok: arithmetic, no wait
    assert ra._check_bound(0.0) == 10.0  # flake-ok: arithmetic, no wait (base bound)
    assert ra._check_bound(15.0) == 30.0  # flake-ok: arithmetic, twice the last time
    assert ra._check_bound(45.0) == ra.RESTORE_CHECK_MAX_SECS == 60.0


@pytest.mark.asyncio
async def test_checking_one_record_keeps_another_s_check_time(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway.resource_remote_admission import _dormant_keys

    monkeypatch.setattr(rs, "RESTORE_CHECK_SECS", 0.05)  # flake-ok: the bound under test
    slow = asyncio.Event()
    a, b = _remote("dashboard:a"), _remote("dashboard:b")

    async def check(record: HolderRecord) -> bool:
        if record is b:
            await slow.wait()  # slower than one pass's bound
        return True

    service = SimpleNamespace(
        _remote_still_admitted=check, _remote_off=lambda _s: "", _records={a.key: a, b.key: b}
    )
    settings = McpResourceSubscriptionsConfig(enabled=True, remote_enabled=True)
    assert await _dormant_keys(service, [b], settings)  # type: ignore[arg-type]
    slow.set()
    await await_until(service._restore_checks[b.key][1])
    assert b.key in service._restore_check_took
    # The reviver checks one record at a time: a's check leaves b's time alone.
    assert await _dormant_keys(service, [a], settings) == {}  # type: ignore[arg-type]
    assert b.key in service._restore_check_took
    del service._records[b.key]  # b removed: its time goes with it
    await _dormant_keys(service, [a], settings)  # type: ignore[arg-type]
    assert b.key not in service._restore_check_took


@pytest.mark.asyncio
async def test_records_past_the_read_cap_wait_for_a_slot(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway import resource_remote_admission as ra

    monkeypatch.setattr(ra, "RESTORE_READS_MAX", 2)

    async def check(_record: HolderRecord) -> bool:
        return True  # healthy and fast

    service = SimpleNamespace(_remote_still_admitted=check, _remote_off=lambda _s: "")
    settings = McpResourceSubscriptionsConfig(enabled=True, remote_enabled=True)
    records = [_remote(f"dashboard:s{i}") for i in range(5)]
    # A restart with more records than slots: each waits its turn, none is left dormant.
    assert await ra._dormant_keys(service, records, settings) == {}  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_stalled_restore_checks_never_take_more_than_their_bound(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway import resource_remote_admission as ra

    monkeypatch.setattr(rs, "RESTORE_CHECK_SECS", 0.05)  # flake-ok: the bound under test
    monkeypatch.setattr(ra, "RESTORE_READS_MAX", 2)
    stalled, asked = asyncio.Event(), []

    async def check(record: HolderRecord) -> bool:
        asked.append(record.key)
        await stalled.wait()  # a read blocked on a checkout that does not answer
        return True

    service = SimpleNamespace(_remote_still_admitted=check, _remote_off=lambda _s: "")
    settings = McpResourceSubscriptionsConfig(enabled=True, remote_enabled=True)
    records = [_remote(f"dashboard:s{i}") for i in range(3)]
    assert len(await ra._dormant_keys(service, records, settings)) == 3  # type: ignore[arg-type]
    assert len(asked) == 2
    service._restore_checks.clear()  # their records were removed: the reads still run
    others = [_remote(f"dashboard:t{i}") for i in range(2)]
    assert len(await ra._dormant_keys(service, others, settings)) == 2  # type: ignore[arg-type]
    assert len(asked) == 2  # no worker past the bound while the stalled reads run
    stalled.set()
    await async_wait_until(lambda: not service._restore_reads)
    assert await ra._dormant_keys(service, others, settings) == {}  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_restore_check_that_failed_with_a_timeout_is_asked_again():
    from types import SimpleNamespace

    from kiro_crew.mcp_gateway.resource_remote_admission import _dormant_keys

    answers = [TimeoutError("ETIMEDOUT on a network checkout"), True]

    async def check(_record: HolderRecord) -> bool:
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    service = SimpleNamespace(_remote_still_admitted=check, _remote_off=lambda _s: "")
    settings = McpResourceSubscriptionsConfig(enabled=True, remote_enabled=True)
    records = [_remote()]
    assert await _dormant_keys(service, records, settings)  # type: ignore[arg-type]
    # The failure was consumed: the next pass asks again and resumes it.
    assert await _dormant_keys(service, records, settings) == {}  # type: ignore[arg-type]
    assert answers == []


@pytest.mark.asyncio
async def test_removing_a_subscription_drops_its_restore_check(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()
    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url}, still_admitted=False)
    await service2.start()
    try:
        (record,) = service2.records(SESSION)
        service2._restore_checks[record.key] = (record, asyncio.get_running_loop().create_future())
        assert await service2.unsubscribe(SESSION, SERVER, URI)
        assert service2._restore_checks == {}
    finally:
        await service2.close()


def test_a_helper_sign_in_is_named_for_a_checkout_that_is_not_utf_8():
    from kiro_crew.mcp_gateway.resource_holder_entry import sign_in_key

    path = b"/work/caf\xe9".decode("utf-8", "surrogateescape")
    key = sign_in_key("https://files.example/mcp", "agent-a", path, ("print-token",))
    assert key.startswith("helper:")
    assert key == sign_in_key("https://files.example/mcp", "agent-a", path, ("print-token",))
    assert sign_in_key("https://files.example/mcp", "a", "/w", ("p",)) == (
        "helper:" + __import__("hashlib").sha256("a\x00/w\x00p".encode()).hexdigest()[:16]
    )


@pytest.mark.asyncio
async def test_the_reviver_asks_its_check_outside_the_service_lock(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()
    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url}, still_admitted=False)
    await service2.start()
    try:
        asked, release = asyncio.Event(), asyncio.Event()

        async def slow(_record: HolderRecord) -> bool:
            asked.set()
            await release.wait()  # a stalled checkout read
            return True

        service2._remote_still_admitted = slow
        revive = asyncio.ensure_future(service2.revive_dormant())
        await await_until(asked)
        # Another session's change is not held up behind the slow read.
        assert not service2._lock.locked()
        release.set()
        assert await revive == 1
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_remote_switch_turned_on_after_start_waits_for_a_restart(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    await service.close()
    settings: dict[str, Any] = {"remote_enabled": False}
    service2 = _service(tmp_path, RecordingSink(), vault, {"url": server.url})
    service2._settings = lambda: McpResourceSubscriptionsConfig(enabled=True, **settings)
    await service2.start()
    try:
        settings["remote_enabled"] = True  # turned on in Settings, no restart
        assert await service2.revive_dormant() == 0
        (record,) = service2.records(SESSION)
        assert record.dormant_reason == rs._REMOTE_NOT_YET
        with pytest.raises(SubscribeRefused) as refused:
            await _subscribed(service2, uri=URI2)
        assert refused.value.code == REFUSED_REMOTE_DISABLED
        assert server.calls.count("initialize") == 1  # the first service's only
    finally:
        await service2.close()


@pytest.mark.asyncio
async def test_a_close_cancelled_part_way_still_closes_the_service(tmp_path, server):
    sink, vault = RecordingSink(), _Vault()
    service = _service(tmp_path, sink, vault, {"url": server.url})
    await service.start()
    await _subscribed(service)
    closing = asyncio.ensure_future(service.close())
    await asyncio.sleep(0)  # the close is under way
    closing.cancel()
    await asyncio.gather(closing, return_exceptions=True)
    assert service._closing is not None
    await asyncio.shield(service._closing)
    assert service.closed and not service._holders
    await async_wait_until(lambda: not rh._LINKS)


@pytest.mark.asyncio
async def test_removing_a_stdio_holder_s_last_uri_waits_for_no_reply(tmp_path):
    store = ResourceSubscriptionStore(tmp_path / "store" / "subscriptions.json")
    record = _stdio()
    store.put(record)
    service = rs.ResourceSubscriptionService(
        store=store,
        socket_path=lambda: None,
        sink=RecordingSink(),
        settings=lambda: McpResourceSubscriptionsConfig(enabled=True),
    )
    unsubscribed: list[str] = []
    closed: list[bool] = []

    class _Holder:
        uris = list(record.uris)

        async def unsubscribe(self, uri: str) -> None:
            unsubscribed.append(uri)
            await asyncio.Event().wait()  # a backend that never answers

        async def close(self) -> None:
            closed.append(True)

    service._records[record.key] = record
    service._holders[record.key] = _Holder()  # type: ignore[assignment]
    service._started = True
    try:
        # A wait for that reply would show as an unsubscribe sent to the holder.
        removed = await service.unsubscribe(SESSION, "local-docs", "file:///notes.md")
        assert removed and unsubscribed == [] and closed == [True]
    finally:
        await service.close()


def test_a_reason_names_the_session_s_own_server_on_a_shared_link():
    from types import SimpleNamespace

    holder = SimpleNamespace(_link_server="files", target=SimpleNamespace(server="docs"))
    own = rh.RemoteResourceHolder._own(holder, "'files' refused the subscribe")  # type: ignore[arg-type]
    assert own == "'docs' refused the subscribe"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("remote_only", "code"),
    [(True, rs.REFUSED_SERVER_NOT_ATTACHED), (False, rs.REFUSED_GATEWAY_UNAVAILABLE)],
)
async def test_with_no_broker_a_name_matching_no_url_entry_is_not_attached(
    tmp_path, remote_only, code
):
    service = _service(tmp_path, RecordingSink(), _Vault(), None)
    service._remote_only = remote_only
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await service.subscribe(SESSION, "local-docs", URI, instruction="read it")
        assert refused.value.code == code
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pending", "code"),
    [
        (frozenset({"local-docs"}), rs.REFUSED_GATEWAY_UNAVAILABLE),  # a broker may still serve it
        (frozenset({"other"}), rs.REFUSED_SERVER_NOT_ATTACHED),  # routed, but not this name
        (frozenset(), rs.REFUSED_SERVER_NOT_ATTACHED),  # no stdio server routed at all
    ],
)
async def test_remote_only_refuses_a_routed_stdio_server_as_retryable(tmp_path, pending, code):
    service = _service(tmp_path, RecordingSink(), _Vault(), None)
    service._remote_only, service._pending_stdio = True, pending
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await service.subscribe(SESSION, "local-docs", URI, instruction="read it")
        assert refused.value.code == code
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("remote_only", [True, False])
async def test_a_session_not_live_is_retryable_not_a_missing_server(tmp_path, remote_only):
    service = _service(tmp_path, RecordingSink(), _Vault(), None)

    async def idle(_session_key: str, _server: str):
        raise rh.SessionNotLive(SESSION)

    service._remote_entry = idle
    service._remote_only = remote_only
    await service.start()
    try:
        with pytest.raises(SubscribeRefused) as refused:
            await service.subscribe(SESSION, SERVER, URI, instruction="read it")
        assert refused.value.code == rs.REFUSED_GATEWAY_UNAVAILABLE
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_remote_only_service_reports_its_unstarted_stdio_records(tmp_path):
    service = _service(tmp_path, RecordingSink(), _Vault(), None)
    service._remote_only = True
    service._store.put(
        HolderRecord(
            session_key=SESSION,
            channel_id="c",
            server="local-docs",
            register={},
            initialize={},
            uris=[URI],
        )
    )
    await service.start()
    try:
        assert list(service.dormant_reasons()) == [(SESSION, "local-docs")]
    finally:
        await service.close()
