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
from kiro_crew.testing.wait import async_wait_until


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


def _remote(session: str = SESSION) -> HolderRecord:
    return HolderRecord(
        session_key=session,
        channel_id="",
        server=SERVER,
        register={},
        initialize={},
        transport="http",
        url="https://files.example/mcp",
        agent="agent-a",
        uris=[URI],
    )


def test_remote_records_outlive_a_build_that_rewrites_the_store_without_them(tmp_path):
    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    store.put(_remote())
    store.put(_stdio())
    main = json.loads(store.path.read_text())
    assert [h["server"] for h in main["holders"]] == ["local-docs"]
    # A build that predates remote records rewrites the store from what it reads.
    main["holders"].append(_stdio("dashboard:other").to_json())
    store.path.write_text(json.dumps(main))
    assert {(r.session_key, r.server) for r in store.load()} == {
        (SESSION, "local-docs"),
        ("dashboard:other", "local-docs"),
        (SESSION, SERVER),
    }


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
        await asyncio.wait_for(asked.wait(), 5)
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
        removed = await asyncio.wait_for(
            service.unsubscribe(SESSION, "local-docs", "file:///notes.md"), 5
        )
        assert removed and unsubscribed == [] and closed == [True]
    finally:
        await service.close()


def test_a_reason_names_the_session_s_own_server_on_a_shared_link():
    from types import SimpleNamespace

    holder = SimpleNamespace(_link_server="files", target=SimpleNamespace(server="docs"))
    own = rh.RemoteResourceHolder._own(holder, "'files' refused the subscribe")  # type: ignore[arg-type]
    assert own == "'docs' refused the subscribe"
