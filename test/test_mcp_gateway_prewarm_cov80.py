"""``mcp_gateway.prewarm`` — the hot-key store's observation/eviction logic and
the prewarm pass itself.

``test_mcp_gateway_prewarm.py`` covers only ``flush``'s platform seam. Everything
else in this module is unobserved, and it is the part that decides WHICH backends
get warmed:

* the warm-pool hit tally (``record_outcome`` / ``hit_stats``), including the
  no-registers-yet rate, since a divide there would crash the stats frame;
* ``record``'s repeat path and its RAM ceiling — the in-memory prune is the only
  thing bounding ``_entries`` between flushes;
* ``load``: absent file, unreadable file, corrupt JSON, non-list records, records
  that are not dicts, a corrupt register, a TTL-expired key, restored totals and
  malformed totals, and the load-time cap;
* ``top_register_payloads`` ordering (hits, then recency), one slot per server
  across its builds, and its ``count <= 0`` guard;
* ``prewarm_from_payloads``: the empty/limit guards, a malformed payload being
  skipped, ``acquire`` returning ``None`` (which must NOT be counted as warmed),
  ``acquire`` raising, the pin, and the unreserve callback;
* ``_Prewarmer.run_pass`` unpinning a backend when no key is left to warm.

No sleeps and no real time dependence: every ``last_seen`` is written explicitly.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_mcp_gateway_bluegreen import _make_mock_backend

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import hazards
from kiro_crew.mcp_gateway.daemon.warm_pool import _Prewarmer
from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey
from kiro_crew.mcp_gateway.prewarm import (
    HOT_KEYS_FILENAME,
    HotKeyStore,
    default_hot_keys_path,
    prewarm_from_payloads,
)
from kiro_crew.mcp_gateway.resource_holder import RESOURCE_HOLDER_FIELD

pytestmark = pytest.mark.xdist_group("mcp_gateway")


def _register(server: str = "test-mcp", agent: str = "test-agent") -> dict[str, Any]:
    """A payload complete enough for ``PoolKey.from_register``; anything less is
    silently dropped by ``record`` and would make the assertions vacuous. It asks
    for the pool, as only a pooled key is ever prewarmed."""
    return {
        "type": "register",
        "stub_uuid": "stub-1",
        "poolable": True,
        "server_name": server,
        "agent_name": agent,
        "command_args_hash": "a" * 64,
        "effective_env_hash": "b" * 64,
        "work_dir": "/tmp",
        "binary_version": "deadbeef",
        "os_uid": 1000,
        "sandbox_mode": "standard",
        "autoapprove_set_hash": "c" * 64,
        "approval_mode": "interactive",
        "trust_all_tools": False,
        "config_snapshot_hash": "d" * 64,
    }


def _build(server: str, version: str) -> dict[str, Any]:
    """``server``'s register payload for one build of its binary."""
    return {**_register(server=server), "binary_version": version}


def _write(path: Path, records: Any, totals: Any = None) -> None:
    body: dict[str, Any] = {"version": 1, "keys": records}
    if totals is not None:
        body["totals"] = totals
    path.write_text(json.dumps(body), encoding="utf-8")


class TestPathAndDefault:
    def test_path_property_reports_the_file_it_was_built_with(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        assert store.path == tmp_path / "hot-keys.json"

    def test_default_path_is_the_socket_sibling(self, tmp_path: Path) -> None:
        assert default_hot_keys_path(tmp_path / "gateway.sock") == (tmp_path / HOT_KEYS_FILENAME)


class TestHitTally:
    def test_no_registers_yet_reports_a_zero_rate(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        assert store.hit_stats() == {
            "warm_pool_hits": 0,
            "warm_pool_misses": 0,
            "warm_pool_hit_rate_pct": 0,
        }

    def test_hits_and_misses_are_tallied_separately(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        store.record_outcome(hit=True)
        store.record_outcome(hit=True)
        store.record_outcome(hit=False)
        stats = store.hit_stats()
        assert stats["warm_pool_hits"] == 2
        assert stats["warm_pool_misses"] == 1
        assert stats["warm_pool_hit_rate_pct"] == 67

    def test_an_outcome_marks_the_store_dirty_so_it_is_persisted(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        store.record_outcome(hit=False)
        assert store.flush() is True
        payload = json.loads((tmp_path / "hot-keys.json").read_text(encoding="utf-8"))
        assert payload["totals"] == {"hits": 0, "misses": 1}


class TestRecord:
    def test_a_repeat_register_bumps_the_existing_entry(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        store.record(_register())
        store.record(_register())
        store.flush()
        payload = json.loads((tmp_path / "hot-keys.json").read_text(encoding="utf-8"))
        assert len(payload["keys"]) == 1
        assert payload["keys"][0]["hits"] == 2

    def test_a_malformed_payload_is_dropped_not_raised(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        store.record({"type": "register"})  # nothing PoolKey can parse
        assert store.flush() is False, "a dropped payload must not dirty the store"

    def test_crossing_the_high_water_mark_prunes_in_memory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The flush slice bounds only the FILE, so without the in-memory prune
        ``_entries`` grows with every distinct key the daemon ever sees."""
        import kiro_crew.mcp_gateway.prewarm as prewarm_mod

        monkeypatch.setattr(prewarm_mod, "_MAX_TRACKED_KEYS", 3)
        monkeypatch.setattr(prewarm_mod, "_PRUNE_HIGH_WATER", 5)
        store = HotKeyStore(tmp_path / "hot-keys.json")
        for i in range(7):
            store.record(_register(server=f"srv-{i}"))
        store.flush()
        payload = json.loads((tmp_path / "hot-keys.json").read_text(encoding="utf-8"))
        assert len(payload["keys"]) <= 3

    def test_the_prune_drops_ttl_stale_keys_before_cold_ones(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.mcp_gateway.prewarm as prewarm_mod

        monkeypatch.setattr(prewarm_mod, "_MAX_TRACKED_KEYS", 2)
        monkeypatch.setattr(prewarm_mod, "_PRUNE_HIGH_WATER", 3)
        store = HotKeyStore(tmp_path / "hot-keys.json")
        for i in range(3):
            store.record(_register(server=f"srv-{i}"))
        # Age one entry past the TTL, then trip the prune with a fourth key.
        entries = list(store._entries.values())
        entries[0].last_seen = time.time() - (prewarm_mod._MAX_KEY_AGE_SECS + 60)
        stale_register = entries[0].register
        store.record(_register(server="srv-fresh"))
        remaining = [e.register for e in store._entries.values()]
        assert stale_register not in remaining


class TestTopRegisterPayloads:
    def test_zero_or_negative_count_returns_nothing(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        store.record(_register())
        assert store.top_register_payloads(0) == []
        assert store.top_register_payloads(-1) == []

    def test_hottest_first_then_most_recent(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        store.record(_register(server="cold"))
        store.record(_register(server="hot"))
        store.record(_register(server="hot"))
        top = store.top_register_payloads(2)
        assert [r["server_name"] for r in top] == ["hot", "cold"]

    def test_a_key_served_privately_gives_its_slot_to_a_pooled_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A hot key whose launch retreated to private backends, or one registered
        without ``poolable``, would take a warm slot no stub attaches to."""
        monkeypatch.setattr(hazards, "_sink", hazards.HazardLedger(hazards.ledger_path(tmp_path)))
        retreated = _register(server="retreated")
        key = PoolKey.from_register(retreated)
        hazards.record_observed(
            "retreated",
            hazards.HAZARD_UNROUTABLE_SERVER_REQUEST,
            hazards.launch_identity(
                key.command_args_hash, key.effective_env_hash, key.binary_version
            ),
        )
        store = HotKeyStore(tmp_path / "hot-keys.json")
        for _ in range(3):
            store.record(retreated)
            store.record({**_register(server="private"), "poolable": False})
        store.record(_register(server="pooled"))
        assert [r["server_name"] for r in store.top_register_payloads(1)] == ["pooled"]

    def test_a_key_saved_as_private_is_picked_once_it_registers_pooled(
        self, tmp_path: Path
    ) -> None:
        """An older build saved private registers too, and ``poolable`` is not a
        key dimension: the same key registering pooled must replace that payload."""
        target = tmp_path / "hot-keys.json"
        legacy = {**_register(), "poolable": False}
        _write(target, [{"register": legacy, "hits": 5, "last_seen": time.time()}])
        store = HotKeyStore(target)
        store.load()
        store.record(_register())
        assert [r.get("poolable") for r in store.top_register_payloads(1)] == [True]

    def test_the_count_is_a_ceiling(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "hot-keys.json")
        store.record(_register(server="a"))
        store.record(_register(server="b"))
        assert len(store.top_register_payloads(1)) == 1

    @pytest.mark.parametrize("newest_first", [False, True], ids=["oldest-first", "newest-first"])
    def test_an_upgraded_server_takes_one_slot_on_the_build_it_registers_now(
        self, tmp_path: Path, newest_first: bool
    ) -> None:
        """An upgrade re-keys a server by ``binary_version``. Its builds share one
        slot: their hits add up and the payload is the build seen last, so the
        superseded build is not warmed and its slot goes to the next server. Both
        record orders: ``flush`` writes the hottest first, so a reload can put
        either build first."""
        target = tmp_path / "hot-keys.json"
        now = time.time()
        builds = [
            {"register": _build("a", "1"), "hits": 5, "last_seen": now - 300},
            {"register": _build("a", "2"), "hits": 2, "last_seen": now - 10},
        ]
        if newest_first:
            builds.reverse()
        _write(target, [*builds, {"register": _build("b", "1"), "hits": 3, "last_seen": now - 100}])
        store = HotKeyStore(target)
        store.load()
        top = store.top_register_payloads(2)
        assert [(r["server_name"], r["binary_version"]) for r in top] == [("a", "2"), ("b", "1")]

    def test_an_expired_build_adds_no_hits_to_its_server(self, tmp_path: Path) -> None:
        """``flush`` and ``load`` drop a key past the TTL, but the live store keeps
        it until the in-memory prune. Its hits must not lift its server above a
        hotter one for the rest of the daemon's run."""
        import kiro_crew.mcp_gateway.prewarm as prewarm_mod

        store = HotKeyStore(tmp_path / "hot-keys.json")
        for _ in range(10):
            store.record(_build("a", "1"))
        store.record(_build("a", "2"))
        for _ in range(5):
            store.record(_build("b", "1"))
        now = time.time()
        expired = now - (prewarm_mod._MAX_KEY_AGE_SECS + 60)
        for entry in store._entries.values():
            old = entry.register["binary_version"] == "1" and entry.register["server_name"] == "a"
            entry.last_seen = expired if old else now - 10
        top = store.top_register_payloads(2)
        assert [(r["server_name"], r["binary_version"]) for r in top] == [("b", "1"), ("a", "2")]

    @pytest.mark.parametrize("old_entry", [True, False], ids=["old-entry", "no-old-entry"])
    def test_a_resource_holders_register_of_the_older_build_is_not_recorded(
        self, tmp_path: Path, old_entry: bool
    ) -> None:
        """A resource holder replays the Register its session's stub was accepted
        with, an older build after an upgrade. It is not recorded, so it neither
        makes that build the one seen last nor creates an entry for it, whether or
        not the store still holds one (one expired by the TTL is gone)."""
        target = tmp_path / "hot-keys.json"
        now = time.time()
        records = [{"register": _build("a", "2"), "hits": 2, "last_seen": now - 10}]
        if old_entry:
            records.insert(0, {"register": _build("a", "1"), "hits": 5, "last_seen": now - 300})
        _write(target, records)
        store = HotKeyStore(target)
        store.load()
        store.record({**_build("a", "1"), RESOURCE_HOLDER_FIELD: True})
        assert len(store._entries) == len(records)
        assert [r["binary_version"] for r in store.top_register_payloads(1)] == ["2"]

    def test_a_saved_resource_holders_register_is_not_loaded(self, tmp_path: Path) -> None:
        """A file can hold a key whose saved payload is a resource holder's
        Register of an older build, dated after the newest build. ``load`` skips it
        as ``record`` would, so it cannot take the server's slot."""
        target = tmp_path / "hot-keys.json"
        now = time.time()
        holder = {**_build("a", "1"), RESOURCE_HOLDER_FIELD: True}
        _write(
            target,
            [
                {"register": _build("a", "2"), "hits": 2, "last_seen": now - 10},
                {"register": holder, "hits": 5, "last_seen": now - 5},
            ],
        )
        store = HotKeyStore(target)
        store.load()
        assert [r["binary_version"] for r in store.top_register_payloads(5)] == ["2"]

    def test_a_newest_build_served_privately_does_not_fall_back_to_the_older_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``a``'s newest build registered pooled, then its launch retreated to
        private copies. No stub registers the older build any more, so warming it
        would only hold a process nobody attaches to."""
        monkeypatch.setattr(hazards, "_sink", hazards.HazardLedger(hazards.ledger_path(tmp_path)))
        key = PoolKey.from_register(_build("a", "2"))
        hazards.record_observed(
            "a",
            hazards.HAZARD_UNROUTABLE_SERVER_REQUEST,
            hazards.launch_identity(
                key.command_args_hash, key.effective_env_hash, key.binary_version
            ),
        )
        target = tmp_path / "hot-keys.json"
        now = time.time()
        _write(
            target,
            [
                {"register": _build("a", "1"), "hits": 5, "last_seen": now - 300},
                {"register": _build("a", "2"), "hits": 1, "last_seen": now - 10},
                {"register": _build("b", "1"), "hits": 1, "last_seen": now - 100},
            ],
        )
        store = HotKeyStore(target)
        store.load()
        assert [r["server_name"] for r in store.top_register_payloads(1)] == ["b"]


class TestLoad:
    def test_a_missing_file_yields_an_empty_store(self, tmp_path: Path) -> None:
        store = HotKeyStore(tmp_path / "absent.json")
        store.load()
        assert store.top_register_payloads(5) == []

    def test_an_unreadable_path_is_logged_not_raised(self, tmp_path: Path) -> None:
        """A directory in the file's place raises ``IsADirectoryError`` (an OSError
        that is not ``FileNotFoundError``) — the branch that must degrade."""
        target = tmp_path / "hot-keys.json"
        target.mkdir()
        store = HotKeyStore(target)
        store.load()
        assert store.top_register_payloads(5) == []

    def test_corrupt_json_yields_an_empty_store(self, tmp_path: Path) -> None:
        target = tmp_path / "hot-keys.json"
        target.write_text("{not json", encoding="utf-8")
        store = HotKeyStore(target)
        store.load()
        assert store.top_register_payloads(5) == []

    def test_a_dict_without_a_keys_member_is_treated_as_corrupt(self, tmp_path: Path) -> None:
        target = tmp_path / "hot-keys.json"
        target.write_text(json.dumps({"version": 1}), encoding="utf-8")
        store = HotKeyStore(target)
        store.load()
        assert store.top_register_payloads(5) == []

    def test_a_bare_list_file_is_accepted(self, tmp_path: Path) -> None:
        target = tmp_path / "hot-keys.json"
        target.write_text(
            json.dumps([{"register": _register(), "hits": 4, "last_seen": time.time()}]),
            encoding="utf-8",
        )
        store = HotKeyStore(target)
        store.load()
        assert len(store.top_register_payloads(5)) == 1

    def test_records_that_are_not_a_list_are_ignored(self, tmp_path: Path) -> None:
        target = tmp_path / "hot-keys.json"
        _write(target, {"not": "a list"})
        store = HotKeyStore(target)
        store.load()
        assert store.top_register_payloads(5) == []

    @pytest.mark.parametrize(
        "record",
        [
            "a string, not a dict",
            {"register": "not a dict"},
            {"register": {"type": "register"}},  # PoolKey cannot parse it
            {"register": _register(), "hits": "not a number", "last_seen": 0.0},
        ],
    )
    def test_a_corrupt_record_is_skipped_not_raised(self, tmp_path: Path, record: Any) -> None:
        target = tmp_path / "hot-keys.json"
        _write(target, [record])
        store = HotKeyStore(target)
        store.load()
        assert store.top_register_payloads(5) == []

    def test_a_ttl_expired_key_is_not_loaded(self, tmp_path: Path) -> None:
        import kiro_crew.mcp_gateway.prewarm as prewarm_mod

        target = tmp_path / "hot-keys.json"
        stale = time.time() - (prewarm_mod._MAX_KEY_AGE_SECS + 3600)
        _write(target, [{"register": _register(), "hits": 9, "last_seen": stale}])
        store = HotKeyStore(target)
        store.load()
        assert store.top_register_payloads(5) == []

    def test_totals_are_restored(self, tmp_path: Path) -> None:
        target = tmp_path / "hot-keys.json"
        _write(
            target,
            [{"register": _register(), "hits": 2, "last_seen": time.time()}],
            totals={"hits": 7, "misses": 3},
        )
        store = HotKeyStore(target)
        store.load()
        assert store.hit_stats()["warm_pool_hits"] == 7
        assert store.hit_stats()["warm_pool_misses"] == 3
        assert store.hit_stats()["warm_pool_hit_rate_pct"] == 70

    def test_malformed_totals_reset_to_zero_rather_than_raising(self, tmp_path: Path) -> None:
        target = tmp_path / "hot-keys.json"
        _write(target, [], totals={"hits": "seven", "misses": None})
        store = HotKeyStore(target)
        store.load()
        assert store.hit_stats()["warm_pool_hits"] == 0
        assert store.hit_stats()["warm_pool_misses"] == 0

    def test_negative_persisted_totals_are_clamped(self, tmp_path: Path) -> None:
        target = tmp_path / "hot-keys.json"
        _write(target, [], totals={"hits": -5, "misses": -1})
        store = HotKeyStore(target)
        store.load()
        assert store.hit_stats()["warm_pool_hits"] == 0

    def test_a_bloated_file_is_capped_at_load(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.mcp_gateway.prewarm as prewarm_mod

        monkeypatch.setattr(prewarm_mod, "_MAX_TRACKED_KEYS", 2)
        now = time.time()
        target = tmp_path / "hot-keys.json"
        _write(
            target,
            [
                {"register": _register(server=f"s{i}"), "hits": i + 1, "last_seen": now}
                for i in range(6)
            ],
        )
        store = HotKeyStore(target)
        store.load()
        assert len(store.top_register_payloads(99)) == 2


class _FakeBackend:
    def __init__(self) -> None:
        self.pinned = False


class TestPrewarmFromPayloads:
    @pytest.mark.asyncio
    async def test_no_payloads_warms_nothing(self) -> None:
        async def _acquire(_key: PoolKey) -> Any:
            raise AssertionError("acquire must not be called")

        assert await prewarm_from_payloads([], _acquire, limit=3) == 0

    @pytest.mark.asyncio
    async def test_a_non_positive_limit_warms_nothing(self) -> None:
        async def _acquire(_key: PoolKey) -> Any:
            raise AssertionError("acquire must not be called")

        assert await prewarm_from_payloads([_register()], _acquire, limit=0) == 0

    @pytest.mark.asyncio
    async def test_a_warmed_backend_is_pinned_and_unreserved(self) -> None:
        backend = _FakeBackend()
        seen: list[str] = []
        unreserved: list[str] = []

        async def _acquire(key: PoolKey) -> Any:
            seen.append(key.server_name)
            return backend

        warmed = await prewarm_from_payloads(
            [_register(server="warm-me")],
            _acquire,
            limit=5,
            unreserve=lambda key: unreserved.append(key.server_name),
        )
        assert warmed == 1
        assert seen == ["warm-me"]
        assert unreserved == ["warm-me"]
        assert backend.pinned is True

    @pytest.mark.asyncio
    async def test_the_limit_caps_how_many_are_warmed(self) -> None:
        calls: list[str] = []

        async def _acquire(key: PoolKey) -> Any:
            calls.append(key.server_name)
            return _FakeBackend()

        warmed = await prewarm_from_payloads(
            [_register(server="a"), _register(server="b"), _register(server="c")],
            _acquire,
            limit=2,
        )
        assert warmed == 2
        assert calls == ["a", "b"]

    @pytest.mark.asyncio
    async def test_a_malformed_payload_is_skipped(self) -> None:
        async def _acquire(_key: PoolKey) -> Any:
            return _FakeBackend()

        warmed = await prewarm_from_payloads(
            [{"type": "register"}, _register(server="ok")], _acquire, limit=5
        )
        assert warmed == 1

    @pytest.mark.asyncio
    async def test_acquire_returning_none_is_not_counted_as_warmed(self) -> None:
        """Counting it would overstate the live warm set in the reported total."""

        async def _acquire(_key: PoolKey) -> Any:
            return None

        assert await prewarm_from_payloads([_register()], _acquire, limit=5) == 0

    @pytest.mark.asyncio
    async def test_one_spawn_failure_does_not_abort_the_pass(self) -> None:
        async def _acquire(key: PoolKey) -> Any:
            if key.server_name == "boom":
                raise RuntimeError("spawn failed")
            return _FakeBackend()

        warmed = await prewarm_from_payloads(
            [_register(server="boom"), _register(server="fine")], _acquire, limit=5
        )
        assert warmed == 1

    @pytest.mark.asyncio
    async def test_a_backend_that_cannot_be_pinned_is_still_warmed(self) -> None:
        """A test double / resolver may return an object with no ``pinned``
        attribute; that must not abort the pass."""

        class _NoPin:
            __slots__ = ()

        async def _acquire(_key: PoolKey) -> Any:
            return _NoPin()

        assert await prewarm_from_payloads([_register()], _acquire, limit=5) == 1


class TestPrewarmPass:
    @pytest.mark.asyncio
    async def test_a_pass_with_no_key_left_to_warm_still_unpins(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The only hot key's launch retreated to private copies, so the pass has
        nothing to warm. Its backend must lose the pin anyway: the idle and LRU
        sweeps skip a pinned backend, and no stub attaches to it any more."""
        monkeypatch.setattr(hazards, "_sink", hazards.HazardLedger(hazards.ledger_path(tmp_path)))
        register = _register(server="browser")
        key = PoolKey.from_register(register)
        hazards.record_observed(
            "browser",
            hazards.HAZARD_SINGLE_PAGE_BROWSER,
            hazards.launch_identity(
                key.command_args_hash, key.effective_env_hash, key.binary_version
            ),
        )
        store = HotKeyStore(tmp_path / "hot-keys.json")
        store.record(register)
        assert store.top_register_payloads(1) == []
        backend = _FakeBackend()
        backend.pinned = True

        async def _snapshot() -> list[tuple[PoolKey, Any]]:
            return [(key, backend)]

        pool: Any = SimpleNamespace(snapshot=_snapshot)
        admission: Any = SimpleNamespace(gate=SimpleNamespace(queued=0))
        no_resolver: Any = None  # nothing is warmed, so nothing is resolved
        await _Prewarmer(pool, no_resolver, admission, store, 1).run_pass()
        assert backend.pinned is False

    @pytest.mark.asyncio
    async def test_after_an_upgrade_the_pin_moves_and_the_older_build_idles_out(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``prewarm_count=1``: build 1 of ``a`` was warmed and pinned, then ``a``
        was upgraded and a chat attached to build 2. The next pass pins build 2,
        so the idle sweep reaps build 1 and frees its process."""
        old_key = PoolKey.from_register(_build("a", "1"))
        new_key = PoolKey.from_register(_build("a", "2"))
        pool = BackendPool(max_backends=4)
        old = _make_mock_backend(old_key)
        old.pinned = True
        old.last_used_at = time.monotonic() - 3600
        new = _make_mock_backend(new_key)
        await pool.add(old_key, old)
        await pool.add(new_key, new)
        await new.attach_stub("chat-on-build-2")
        now = time.time()
        target = tmp_path / "hot-keys.json"
        _write(
            target,
            [
                {"register": _build("a", "1"), "hits": 5, "last_seen": now - 300},
                {"register": _build("a", "2"), "hits": 1, "last_seen": now - 10},
            ],
        )
        store = HotKeyStore(target)
        store.load()

        async def _reuse(pool_: BackendPool, key: PoolKey, _resolver: Any, **_kw: Any) -> Any:
            return await pool_.get(key), False

        monkeypatch.setattr(gw, "_acquire_backend", _reuse)
        admission: Any = SimpleNamespace(gate=SimpleNamespace(queued=0))
        await _Prewarmer(pool, None, admission, store, 1).run_pass()

        assert (old.pinned, new.pinned) == (False, True)
        assert await pool.evict_idle(300) == 1
        assert await pool.get(old_key) is None
        old.stdin.close.assert_called()
