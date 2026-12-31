"""A resource subscription, its conversation's address and the setter's right are one row.

The address (``SubscriptionMeta.to``) and the right (``SubscriptionMeta.grant``) are
written by the subscribe commit that writes the subscription, removed by the unsubscribe
that removes it, and read by a wake from the copy its charge returns. These tests take each pair of operations that can overlap and
check that no order of them lends a right to a subscription it was not signed for.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
    SubscriptionMeta,
)
from kiro_crew.mcp_gateway.resource_subscriptions import ResourceSubscriptionService
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

SESSION = "dashboard:own"
SERVER = "fake"
URI = "crux://reviews/CR-1"
DAY = "2026-12-27"


@pytest.fixture(autouse=True)
def _no_active_service() -> Any:
    rs._UNRETIRED.clear()
    yield
    rs.set_active_service(None)
    rs._UNRETIRED.clear()


class _Holder:
    """A live holder whose server accepts every subscribe."""

    def __init__(self, uris: tuple[str, ...] = ()) -> None:
        self._uris = list(uris)
        self.paused_reason = ""
        self.paused_code = ""

    @property
    def uris(self) -> list[str]:
        return list(self._uris)

    async def subscribe(self, uri: str) -> dict[str, Any]:
        if uri not in self._uris:
            self._uris.append(uri)
        return {"jsonrpc": "2.0", "id": "x", "result": {}}

    async def unsubscribe(self, uri: str) -> None:
        if uri in self._uris:
            self._uris.remove(uri)

    async def close(self) -> None:
        pass


def _service(
    tmp_path: Path, *, paused: bool = False
) -> tuple[ResourceSubscriptionService, ResourceSubscriptionStore]:
    store = ResourceSubscriptionStore(tmp_path / "subscriptions.json")
    settings = McpResourceSubscriptionsConfig(enabled=True)
    service = ResourceSubscriptionService(
        store=store, socket_path=lambda: None, sink=rs.RecordingSink(), settings=lambda: settings
    )
    record = HolderRecord(
        session_key=SESSION,
        channel_id="",
        server=SERVER,
        register={"server_name": SERVER},
        initialize={"method": "initialize"},
        uris=[],
        paused_uris={URI: "the server refused"} if paused else {},
    )
    store.put(record)
    service._records[record.key] = record
    service._holders[record.key] = _Holder()  # type: ignore[assignment]
    service._started = True
    return service, store


INBOX = 'wakes:["own","dashboard_own","2026-12-27T00:00:00"]'


def _signer(
    grant: str, gate: asyncio.Event | None = None, entered: Any = None, to: str = INBOX
) -> Any:
    async def bind(sub_id: str) -> tuple[str, str]:
        if entered is not None:
            entered.set()
        if gate is not None:
            await gate.wait()
        return to, (f"{grant}:{sub_id}" if grant else "")

    return bind


def _waiting(lock: asyncio.Lock) -> bool:
    """Whether a task waits for *lock*: the overlap a test sets up, seen, not slept for."""
    return bool(getattr(lock, "_waiters", None))


def _stored(store: ResourceSubscriptionStore) -> SubscriptionMeta | None:
    (record,) = store.load()
    return record.subscriptions.get(URI)


@pytest.mark.asyncio
async def test_a_subscribe_writes_its_right_in_the_same_write_as_the_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, store = _service(tmp_path)
    writes: list[dict[str, Any]] = []
    put = store.put

    def recorded(record: HolderRecord, **kw: Any) -> None:
        writes.append(record.to_json()["subscriptions"].get(URI) or {})
        put(record, **kw)

    monkeypatch.setattr(store, "put", recorded)
    await service.subscribe(SESSION, SERVER, URI, instruction="read", bind_for=_signer("g"))
    meta = _stored(store)
    assert meta is not None and (meta.grant, meta.to) == (f"g:{meta.id}", INBOX)
    # One write holds all three: no reader sees the subscription without its address
    # and its right.
    assert writes == [meta.to_json()]
    await service.close()


@pytest.mark.asyncio
async def test_subscribe_and_re_subscribe_overlap_and_the_last_commit_s_right_stands(
    tmp_path: Path,
) -> None:
    """Pair subscribe / re-subscribe: serialized; each commit writes its own right."""
    service, store = _service(tmp_path)
    gate, entered = asyncio.Event(), asyncio.Event()
    first = asyncio.create_task(
        service.subscribe(
            SESSION, SERVER, URI, instruction="a", bind_for=_signer("g1", gate, entered)
        )
    )
    await async_wait_until(entered.is_set, describe=lambda: "the first commit to sign")
    second = asyncio.create_task(
        service.subscribe(SESSION, SERVER, URI, instruction="b", bind_for=_signer("g2"))
    )
    await async_wait_until(lambda: _waiting(service._lock), describe=lambda: "the second call")
    gate.set()
    await await_until(asyncio.gather(first, second), what="both subscribes")
    meta = service.subscription(SESSION, SERVER, URI)
    assert meta is not None
    assert (meta.instruction, meta.grant) == ("b", f"g2:{meta.id}")
    assert _stored(store) == meta
    await service.close()


@pytest.mark.asyncio
async def test_a_re_subscribe_without_a_right_keeps_the_id_and_drops_the_old_right(
    tmp_path: Path,
) -> None:
    """The id stays across a re-subscribe, so a right from before must not: the commit
    writes the new call's right, here none, in place of the old one."""
    service, store = _service(tmp_path)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("g1"))
    first = service.subscription(SESSION, SERVER, URI)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer(""))
    again = service.subscription(SESSION, SERVER, URI)
    assert first is not None and again is not None and again.id == first.id
    assert again.grant == ""
    assert "grant" not in json.loads(store.path.read_text())["holders"][0]["subscriptions"][URI]
    await service.subscribe(SESSION, SERVER, URI, instruction="a")  # no binder: CLI, switch off
    last = service.subscription(SESSION, SERVER, URI)
    # The right goes; the address stays, so no wake loses the one place it may go.
    assert last is not None and (last.grant, last.to) == ("", INBOX)
    raw = json.loads(store.path.read_text())["holders"][0]["subscriptions"][URI]
    assert "grant" not in raw and raw["to"] == INBOX
    await service.close()


@pytest.mark.asyncio
async def test_an_unsubscribe_removes_the_right_with_the_subscription(tmp_path: Path) -> None:
    """Pair subscribe / unsubscribe: one write each; the right never outlives it."""
    service, store = _service(tmp_path)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("g1"))
    sub_id = service.subscription(SESSION, SERVER, URI).id  # type: ignore[union-attr]
    assert await service.unsubscribe(SESSION, SERVER, URI) is True
    assert service.subscription(SESSION, SERVER, URI) is None
    assert "g1" not in (store.path.read_text() if store.path.exists() else "")
    # Unsubscribed first: the wake's charge finds nothing (pair unsubscribe / wake).
    assert await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=48) is None
    await service.close()


@pytest.mark.asyncio
async def test_a_charge_hands_back_the_right_it_was_charged_under_whatever_commits_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair re-subscribe / wake: the charge and the read of the right are one locked step,
    so a re-subscribe that commits during the charge's write waits for it."""
    service, store = _service(tmp_path)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("g1"))
    sub_id = service.subscription(SESSION, SERVER, URI).id  # type: ignore[union-attr]
    entered, release = threading.Event(), threading.Event()
    put = store.put

    def held_once(record: HolderRecord, **kw: Any) -> None:
        if not entered.is_set():
            entered.set()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "the test did not release the write"
        put(record, **kw)

    monkeypatch.setattr(store, "put", held_once)
    charge = asyncio.create_task(
        service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=48)
    )
    await async_wait_until(entered.is_set, describe=lambda: "the charge's write to start")
    resub = asyncio.create_task(
        service.subscribe(SESSION, SERVER, URI, instruction="b", bind_for=_signer("g2"))
    )
    # The re-subscribe's commit waits for the charge's lock.
    await async_wait_until(
        lambda: _waiting(service._write_lock), describe=lambda: "the re-subscribe commit"
    )
    release.set()
    charged = await await_until(charge, what="the charge")
    await await_until(resub, what="the re-subscribe")
    assert charged is not None
    count, meta = charged
    assert (count, meta.instruction, meta.grant) == (1, "a", f"g1:{sub_id}")
    now = service.subscription(SESSION, SERVER, URI)
    assert now is not None and (now.id, now.instruction, now.grant) == (sub_id, "b", f"g2:{sub_id}")
    # Re-subscribe first: the next charge carries the new right.
    again = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=48)
    assert again is not None and again[1].grant == f"g2:{sub_id}" and again[0] == 2
    await service.close()


@pytest.mark.asyncio
async def test_a_subscribe_that_resumes_a_paused_uri_writes_its_right(tmp_path: Path) -> None:
    """Pair pause / subscribe: the commit that clears the pause carries the new right."""
    service, store = _service(tmp_path, paused=True)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("g1"))
    meta = _stored(store)
    assert meta is not None and meta.grant == f"g1:{meta.id}"
    assert not service.paused(SESSION, SERVER, URI)
    await service.close()


@pytest.mark.asyncio
async def test_after_a_stop_a_charge_lends_nothing(tmp_path: Path) -> None:
    """Pair stop / wake: a charge after the service closed answers None."""
    service, _store = _service(tmp_path)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("g1"))
    sub_id = service.subscription(SESSION, SERVER, URI).id  # type: ignore[union-attr]
    await service.close()
    assert await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=48) is None


@pytest.mark.asyncio
async def test_a_record_with_no_address_is_bound_once_and_a_subscribe_rebinds_it(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    await service.subscribe(SESSION, SERVER, URI, instruction="a")
    sub_id = service.subscription(SESSION, SERVER, URI).id  # type: ignore[union-attr]
    assert await service.bind_address(SESSION, SERVER, URI, sub_id, "first") == "first"
    assert await service.bind_address(SESSION, SERVER, URI, sub_id, "second") == "first"
    assert _stored(store).to == "first"  # type: ignore[union-attr]
    assert await service.bind_address(SESSION, SERVER, URI, "rs-other", "x") is None
    # A subscribe from the chat, now in a new conversation, writes the new address.
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("", to="new"))
    assert _stored(store).to == "new"  # type: ignore[union-attr]
    await service.subscribe(SESSION, SERVER, URI, instruction="a")  # no binder keeps it
    assert _stored(store).to == "new"  # type: ignore[union-attr]
    await service.close()


# -- old and newer builds ------------------------------------------------------


def test_a_record_written_before_rights_were_stored_loads_with_none() -> None:
    meta = SubscriptionMeta.from_json({"id": "rs1", "instruction": "a", "wakes": 2})
    assert meta is not None and (meta.grant, meta.to, meta.wakes) == ("", "", 2)
    assert "grant" not in meta.to_json() and "to" not in meta.to_json()


def test_a_field_this_build_does_not_know_keeps_the_subscription() -> None:
    """What an older build does with this build's ``grant``: the subscription stays, and
    a rewrite drops only what it does not know."""
    raw = {"id": "rs1", "instruction": "a", "grant": "w1:1:x", "to": INBOX, "later": [1]}
    meta = SubscriptionMeta.from_json(raw)
    assert meta is not None
    assert (meta.id, meta.instruction, meta.grant, meta.to) == ("rs1", "a", "w1:1:x", INBOX)
    assert "later" not in meta.to_json()
    bad = SubscriptionMeta.from_json({"id": "rs1", "grant": 7, "to": 8})
    assert bad is not None and (bad.grant, bad.to) == ("", "")


def test_the_right_lives_where_events_db_does_hidden_from_every_sandbox_and_file_tool() -> None:
    """A turn cannot write an old right back into ``subscriptions.json``: the directory is
    masked from every sandboxed process and refused to the agent's file tools, as the
    Event store's is."""
    from kiro_crew.mcp_gateway.resource_subscription_store import STORE_DIR_LEAF
    from kiro_crew.sandbox_leaves import _CREW_HIDDEN_LEAVES
    from kiro_crew.security.paths_lists import _CREW_SECRET_LEAVES

    for leaf in (STORE_DIR_LEAF, "events"):
        assert leaf in _CREW_HIDDEN_LEAVES
        assert leaf in _CREW_SECRET_LEAVES


@pytest.mark.asyncio
async def test_one_owed_window_is_charged_once_across_a_retry_and_a_restart(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("g"))
    sub_id = service.subscription(SESSION, SERVER, URI).id  # type: ignore[union-attr]
    first = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=2, window="w1")
    again = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=2, window="w1")
    assert first is not None and again is not None and (first[0], again[0]) == (1, 1)
    # The window is in the same record as the count, so a restart reads it back.
    stored = _stored(store)
    assert stored is not None and (stored.wakes, stored.charged_window) == (1, f"{DAY}:w1")
    # A re-subscribe keeps it; the next window is charged.
    await service.subscribe(SESSION, SERVER, URI, instruction="b", bind_for=_signer("g"))
    assert _stored(store).charged_window == f"{DAY}:w1"  # type: ignore[union-attr]
    nxt = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=2, window="w2")
    assert nxt is not None and nxt[0] == 2
    # No window (the direct path, the switch off): every charge counts, as on main.
    assert await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=2) == (
        0,
        service.subscription(SESSION, SERVER, URI),
    )
    await service.close()


@pytest.mark.asyncio
async def test_a_window_retried_after_midnight_is_charged_to_the_new_day(tmp_path: Path) -> None:
    service, _store = _service(tmp_path)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("g"))
    sub_id = service.subscription(SESSION, SERVER, URI).id  # type: ignore[union-attr]
    first = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=1, window="w1")
    later = "2026-12-28"
    retry = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=later, limit=1, window="w1")
    assert first is not None and retry is not None and (first[0], retry[0]) == (1, 1)
    assert retry[1].wake_day == later  # counted against the new day's limit
    nxt = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=later, limit=1, window="w2")
    assert nxt is not None and nxt[0] == 0  # the new day's one wake is spent
    meta = service.subscription(SESSION, SERVER, URI)
    assert meta is not None and meta.charged_window == f"{later}:w1"
    await service.close()


@pytest.mark.asyncio
async def test_a_direct_wake_on_a_new_day_never_makes_yesterday_s_window_free(
    tmp_path: Path,
) -> None:
    """Charged on day 1 and not sent; a direct wake on day 2; the retry on day 2, with a
    limit of one, is refused: one wake that day."""
    service, _store = _service(tmp_path)
    await service.subscribe(SESSION, SERVER, URI, instruction="a", bind_for=_signer("g"))
    sub_id = service.subscription(SESSION, SERVER, URI).id  # type: ignore[union-attr]
    day2 = "2026-12-28"
    one = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=DAY, limit=1, window="w1")
    direct = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=day2, limit=1)
    retry = await service.charge_wake(SESSION, SERVER, URI, sub_id, day=day2, limit=1, window="w1")
    assert one is not None and direct is not None and retry is not None
    assert (one[0], direct[0], retry[0]) == (1, 1, 0)
    meta = service.subscription(SESSION, SERVER, URI)
    assert meta is not None and (meta.wakes, meta.charged_window) == (1, f"{DAY}:w1")
    await service.close()
