"""Tests for per-session / per-task memory accounting.

The load-bearing behaviours here are the ones a naive implementation gets wrong:
a multiplexed runtime must be counted ONCE in the total (co-tenants share a pid),
an unsampled row must read as unknown rather than zero, and an untitled session
must stay distinguishable from every other untitled session.
"""

from __future__ import annotations

import pytest

from kiro_crew import resource_status as sm_rs
from kiro_crew.dashboard import session_memory as sm
from kiro_crew.testing.synthetic_credentials import github_classic


class _FakeSlot:
    def __init__(self, title: str) -> None:
        self.display_title = title


class _FakeSessions:
    """Stands in for SessionManager: only ``runtime_pids()`` is consumed."""

    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def runtime_pids(self) -> list[dict[str, object]]:
        return self._rows


class _FakeSubagents:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def task_memory_rows(self) -> list[dict[str, object]]:
        return self._rows


def _row(
    key: str,
    pid: int | None,
    *,
    owns: bool = True,
    created: float = 1000.0,
    sid: str | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "key": key,
        "agent": "kirocrew",
        "pid": pid,
        "owns_runtime": owns,
        "created_at": created,
        "prompts": 3,
    }
    if sid is not None:
        row["sid"] = sid
    return row


# ── session_title ──────────────────────────────────────────────────────────


def test_title_uses_the_slot_display_title() -> None:
    out = sm.session_title("dashboard:chat-69", lambda k: _FakeSlot("Windows testing issue found"))
    assert out == {
        "title": "Windows testing issue found",
        "slot_key": "chat-69",
        "untitled": False,
    }


def test_untitled_session_is_flagged_and_keeps_its_slot_key() -> None:
    """Without the slot key every untitled session renders identically."""
    out = sm.session_title("dashboard:chat-70", lambda k: _FakeSlot(sm.NEW_SESSION_TITLE))
    assert out["untitled"] is True
    assert out["slot_key"] == "chat-70"


def test_missing_slot_falls_back_instead_of_raising() -> None:
    """A session can outlive its dashboard slot; that must not break the page."""
    out = sm.session_title("dashboard:chat-71", lambda k: None)
    assert out["title"] == sm.NEW_SESSION_TITLE
    assert out["untitled"] is True


def test_a_credential_in_a_title_is_redacted_at_the_output_boundary() -> None:
    """Load-bearing, not belt-and-braces: chat_handlers.py:2645 assigns a
    client-supplied body["title"] to slot.title with no scan, so a title can reach
    this serializer unredacted. running_agents_for redacts task text in the same
    payload; titles must not be treated more loosely."""
    token = github_classic(seed=320)
    leaky = f"Debug {token} rotation"
    out = sm.session_title("dashboard:chat-9", lambda k: _FakeSlot(leaky))

    assert token not in str(out["title"])
    assert out["title"] == "Debug [REDACTED: credential] rotation"


def test_redaction_does_not_mangle_an_ordinary_title() -> None:
    out = sm.session_title("dashboard:chat-9", lambda k: _FakeSlot("Windows testing issue found"))
    assert out["title"] == "Windows testing issue found"


def test_untitled_is_decided_before_redaction() -> None:
    """The untitled flag compares against the NEW_SESSION_TITLE sentinel; deciding
    it after redaction would break if the sentinel ever contained a matched
    pattern."""
    out = sm.session_title("dashboard:chat-9", lambda k: _FakeSlot(sm.NEW_SESSION_TITLE))
    assert out["untitled"] is True


@pytest.mark.parametrize(
    ("key", "expected"),
    [(sm.BACKGROUND_KEY, "Background"), ("slack:C123", "slack:C123")],
)
def test_non_dashboard_sessions_keep_a_readable_name(key: str, expected: str) -> None:
    assert sm.session_title(key, lambda k: None)["title"] == expected


# ── history ring ───────────────────────────────────────────────────────────


def test_history_is_bounded_and_ordered_oldest_first() -> None:
    sampler = sm.SessionMemorySampler(history_len=3)
    for i in range(5):
        sampler.record_total(float(i), now=float(i))
    assert [p["mb"] for p in sampler.series()] == [2.0, 3.0, 4.0]


# ── cpu baseline ───────────────────────────────────────────────────────────


def test_first_cpu_sample_reports_unknown_not_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """CPU is a rate: one observation cannot produce one, and reporting 0.0 would
    claim the session is idle."""
    monkeypatch.setattr(sm.sys, "platform", "linux")
    # ``**kw`` because the sampler hands the subtree it already walked over as
    # ``pids=`` rather than letting the CPU reading enumerate the tree again.
    monkeypatch.setattr(sm, "_subtree_cpu_jiffies", lambda pid, **kw: 100)
    sampler = sm.SessionMemorySampler()
    assert sampler._cpu_cores(42, 10.0) is None


def test_second_cpu_sample_uses_the_delta(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sm.sys, "platform", "linux")
    jiffies = iter([100, 100 + sm._CLK_TCK * 2])
    monkeypatch.setattr(sm, "_subtree_cpu_jiffies", lambda pid, **kw: next(jiffies))
    sampler = sm.SessionMemorySampler()
    sampler._cpu_cores(42, 10.0)
    # 2 core-seconds of CPU over 4 wall seconds = 0.5 cores.
    assert sampler._cpu_cores(42, 14.0) == pytest.approx(0.5)


def test_dead_pid_baselines_are_pruned() -> None:
    sampler = sm.SessionMemorySampler()
    sampler._cpu_prev = {1: (0, 0.0), 2: (0, 0.0)}
    sampler._prune_cpu_baselines({2})
    assert set(sampler._cpu_prev) == {2}


# ── sample() ───────────────────────────────────────────────────────────────


@pytest.fixture()
def stub_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sm.sys, "platform", "linux")
    monkeypatch.setattr(
        sm, "_get_rss_tree_mb", lambda pid, **kw: {7: 3238.0, 8: 843.0}.get(pid, 0.0)
    )
    monkeypatch.setattr(sm, "_iter_descendant_pids", lambda pid, **kw: [pid, pid + 100, pid + 200])
    monkeypatch.setattr(sm, "process_matches", lambda pid, needles: True)
    monkeypatch.setattr(sm, "_subtree_cpu_jiffies", lambda pid, **kw: 0)
    # The poll builds the host's parent map once; keep that off real /proc too.
    monkeypatch.setattr(sm, "proc_child_map", lambda: {})
    monkeypatch.setattr(sm, "_get_static_system_info", lambda: {"mem_total_gb": 124.0})


@pytest.mark.asyncio
async def test_sample_reports_per_session_rows(stub_proc: None) -> None:
    sessions = _FakeSessions([_row("dashboard:a", 7), _row(sm.BACKGROUND_KEY, 8, owns=False)])
    out = await sm.SessionMemorySampler().sample(
        sessions, None, get_slot=lambda k: _FakeSlot("Ported CR")
    )

    rows = {r["key"]: r for r in out["sessions"]}  # type: ignore[union-attr]
    assert rows["dashboard:a"]["rss_mb"] == 3238.0
    assert rows["dashboard:a"]["title"] == "Ported CR"
    assert rows["dashboard:a"]["procs"] == 3
    assert rows["dashboard:a"]["mcp"] == 3
    # A co-tenant of a multiplexed runtime must be labelled, not presented as
    # exclusively owning the measurement.
    assert rows[sm.BACKGROUND_KEY]["owns_runtime"] is False


@pytest.mark.asyncio
async def test_shared_runtime_is_counted_once_in_the_total(stub_proc: None) -> None:
    """Two sessions on ONE runtime report the same pid. Summing per row would
    double a shared runtime into the host total."""
    sessions = _FakeSessions([_row("dashboard:a", 7), _row("dashboard:b", 7, owns=False)])
    out = await sm.SessionMemorySampler().sample(sessions, None)

    totals = out["totals"]
    assert totals["rss_mb"] == 3238.0  # type: ignore[index]
    assert totals["runtimes"] == 1  # type: ignore[index]


@pytest.mark.asyncio
async def test_co_tenants_split_the_shared_runtime_measurement(stub_proc: None) -> None:
    """A ``shared`` row must show its SPLIT of the runtime, not the whole thing.

    The full figure on every co-tenant would count N times the memory that exists.
    An even split is an attribution, not a measurement (/proc cannot see per-session
    usage in one interpreter), so the row keeps its ``shared`` badge.
    """
    sessions = _FakeSessions(
        [
            _row("dashboard:a", 7),
            _row("dashboard:b", 7, owns=False),
            _row("dashboard:c", 7, owns=False),
        ]
    )
    out = await sm.SessionMemorySampler().sample(sessions, None)

    rows = {r["key"]: r for r in out["sessions"]}  # type: ignore[union-attr]
    for key in ("dashboard:a", "dashboard:b", "dashboard:c"):
        assert rows[key]["rss_mb"] == pytest.approx(3238.0 / 3), f"{key} not split"
    # The TOTAL is a measurement, so it stays whole: the runtime really does
    # occupy 3238 MB regardless of how many sessions claim it.
    assert out["totals"]["rss_mb"] == 3238.0  # type: ignore[index]


@pytest.mark.asyncio
async def test_co_tenant_rows_carry_the_sharer_count(stub_proc: None) -> None:
    """Every row on a shared runtime says how many sessions are on it.

    ``owns_runtime`` is false only on the joiners, so it cannot tell the founder is
    shared too.
    """
    sessions = _FakeSessions(
        [
            _row("dashboard:a", 7),
            _row("dashboard:b", 7, owns=False),
            _row("dashboard:solo", 9),
        ]
    )
    out = await sm.SessionMemorySampler().sample(sessions, None)

    rows = {r["key"]: r for r in out["sessions"]}  # type: ignore[union-attr]
    assert rows["dashboard:a"]["sharers"] == 2  # the FOUNDER is on a shared runtime too
    assert rows["dashboard:b"]["sharers"] == 2
    assert rows["dashboard:solo"]["sharers"] == 1


@pytest.mark.asyncio
async def test_procs_and_mcp_stay_the_runtimes_own_totals(stub_proc: None) -> None:
    """``procs`` and ``mcp`` are counts, so they stay whole on co-tenant rows; rss/cpu split.

    A fraction of a process describes nothing; ``sharers`` lets an aggregate count the
    runtime once.
    """
    sessions = _FakeSessions(
        [
            _row("dashboard:a", 7),
            _row("dashboard:b", 7, owns=False),
        ]
    )
    out = await sm.SessionMemorySampler().sample(sessions, None)

    rows = {r["key"]: r for r in out["sessions"]}  # type: ignore[union-attr]
    for key in ("dashboard:a", "dashboard:b"):
        assert rows[key]["procs"] == 3, f"{key} procs divided"
        assert rows[key]["mcp"] == 3, f"{key} mcp divided"
        # The measurements ARE divided, which is what makes the pair asymmetric
        # and worth pinning together.
        assert rows[key]["rss_mb"] == pytest.approx(3238.0 / 2)


@pytest.mark.asyncio
async def test_an_exclusive_runtime_is_never_divided(stub_proc: None) -> None:
    """One row on a pid means no sharers -- the figure must pass through intact."""
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    out = await sm.SessionMemorySampler().sample(sessions, None)

    rows = {r["key"]: r for r in out["sessions"]}  # type: ignore[union-attr]
    assert rows["dashboard:a"]["rss_mb"] == 3238.0


@pytest.mark.asyncio
async def test_session_without_a_pid_yields_unknown_not_zero(stub_proc: None) -> None:
    sessions = _FakeSessions([_row("dashboard:a", None)])
    out = await sm.SessionMemorySampler().sample(sessions, None)

    row = out["sessions"][0]  # type: ignore[index]
    assert row["rss_mb"] is None
    assert row["procs"] is None
    assert out["totals"]["rss_mb"] == 0.0  # type: ignore[index]


@pytest.mark.asyncio
async def test_host_percentage_is_relative_to_physical_memory(stub_proc: None) -> None:
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    out = await sm.SessionMemorySampler().sample(sessions, None)

    totals = out["totals"]
    assert totals["host_mb"] == pytest.approx(126976.0)  # type: ignore[index]
    assert totals["host_pct"] == pytest.approx(2.55, abs=0.01)  # type: ignore[index]
    # The number sums per-process RSS, so shared pages are counted more than
    # once; consumers must be able to say so.
    assert totals["rss_is_upper_bound"] is True  # type: ignore[index]


@pytest.mark.asyncio
async def test_tasks_are_passed_through_and_history_records_the_total(stub_proc: None) -> None:
    tasks = [{"id": "t1", "task": "aspect-review", "rss_mb": 1940.0, "sampled": True}]
    sampler = sm.SessionMemorySampler()
    out = await sampler.sample(_FakeSessions([_row("dashboard:a", 7)]), _FakeSubagents(tasks))

    assert out["tasks"] == tasks
    assert [p["mb"] for p in out["history"]] == [3238.0]  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_a_dying_pid_does_not_fail_the_whole_page(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(pid: int, **kw: object) -> float:
        raise OSError("vanished")

    monkeypatch.setattr(sm, "_get_rss_tree_mb", boom)
    out = await sm.SessionMemorySampler().sample(_FakeSessions([_row("dashboard:a", 7)]), None)

    assert out["sessions"][0]["rss_mb"] is None  # type: ignore[index]


class _RuntimeStub:
    def __init__(self, pid: int) -> None:
        self.pid = pid


class _ClientShapedProvider:
    """AcpProvider shape: the runtime hangs off an inner client."""

    def __init__(self, pid: int) -> None:
        self._client = _RuntimeStub.__new__(_RuntimeStub)
        self._client._runtime = _RuntimeStub(pid)  # type: ignore[attr-defined]


class _SelfShapedProvider:
    """AcpSessionProvider shape (session.py:1331): ``_runtime`` on the provider."""

    def __init__(self, pid: int, *, owns: bool) -> None:
        self._runtime = _RuntimeStub(pid)
        self._owns_runtime = owns


def _manager():
    from unittest.mock import MagicMock

    from kiro_crew.session import SessionManager

    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    return SessionManager(cfg=cfg, provider_factory=None)


def test_runtime_pids_resolves_both_provider_shapes() -> None:
    """A provider that stores ``_runtime`` on ITSELF must still report its pid.

    Only AcpProvider nests the runtime under ``_client``; AcpSessionProvider (the
    task-runner path) holds it directly.
    """
    from kiro_crew.session import _Session

    mgr = _manager()
    mgr._sessions["dashboard:nested"] = _Session(provider=_ClientShapedProvider(4242))
    mgr._sessions["taskrunner:flat"] = _Session(provider=_SelfShapedProvider(5353, owns=False))

    rows = {r["key"]: r for r in mgr.runtime_pids()}

    assert rows["dashboard:nested"]["pid"] == 4242
    assert rows["taskrunner:flat"]["pid"] == 5353, "flat provider shape lost its pid"
    # The flat shape also carries the co-tenancy flag, so it must not be
    # presented as exclusively owning the measurement.
    assert rows["taskrunner:flat"]["owns_runtime"] is False


def test_runtime_pids_reports_unknown_when_there_is_no_runtime() -> None:
    """A non-ACP provider has no runtime at all -- that is unknown, not a crash."""
    from kiro_crew.session import _Session

    mgr = _manager()
    mgr._sessions["dashboard:plain"] = _Session(provider=object())

    rows = {r["key"]: r for r in mgr.runtime_pids()}
    assert rows["dashboard:plain"]["pid"] is None
    # Absent attribute means no shared runtime -- exclusive by construction.
    assert rows["dashboard:plain"]["owns_runtime"] is True


def test_runtime_pids_names_the_servers_a_harness_starts_from_its_own_config() -> None:
    """A runtime's row carries the names its harness reported for its last spawn and
    how many more it left out; a provider with no runtime carries none."""
    from types import SimpleNamespace

    from kiro_crew.acp.harness import harness_for
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.types import ACP_BACKEND_CODEX
    from kiro_crew.session import _Session

    harness = harness_for(ACP_BACKEND_CODEX)
    harness.config_mcp_server_names = ("github", "fetch")
    harness.config_mcp_servers_unnamed = 4
    runtime = AcpRuntime.__new__(AcpRuntime)
    runtime._pid = None
    runtime._acp_backend = ACP_BACKEND_CODEX
    runtime._harness_resolved = harness
    mgr = _manager()
    mgr._sessions["dashboard:codex"] = _Session(provider=SimpleNamespace(_runtime=runtime))
    mgr._sessions["dashboard:plain"] = _Session(provider=object())

    rows = {r["key"]: r for r in mgr.runtime_pids()}
    assert rows["dashboard:codex"]["config_mcp"] == ["github", "fetch"]
    assert rows["dashboard:codex"]["config_mcp_more"] == 4
    assert rows["dashboard:plain"]["config_mcp"] == []
    assert rows["dashboard:plain"]["config_mcp_more"] == 0


@pytest.mark.asyncio
async def test_background_session_records_the_agent_it_runs_as() -> None:
    """``_bg`` must carry its agent, not read as agent-less.

    The ``_Session`` record, not only the provider factory, gets the agent name, or
    the memory card's Agent column shows an em-dash.
    """
    from unittest.mock import MagicMock

    from kiro_crew.session import BACKGROUND_AGENT, BACKGROUND_KEY, SessionManager

    factory_saw: list[str] = []

    class _StartableProvider(_ClientShapedProvider):
        async def start(self) -> None:
            return None

    def factory(key: str, agent: str = "", **_: object) -> object:
        factory_saw.append(agent)
        return _StartableProvider(9191)

    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    mgr = SessionManager(cfg=cfg, provider_factory=factory)
    await mgr._ensure_background()

    row = {r["key"]: r for r in mgr.runtime_pids()}[BACKGROUND_KEY]
    assert row["agent"] == BACKGROUND_AGENT, "background session lost its agent"
    assert factory_saw == [BACKGROUND_AGENT]


class _FakeRuntime:
    """Stands in for AcpRuntime: only pid / is_alive / _spawn_monotonic are read."""

    def __init__(self, pid: int, *, alive: bool = True, spawn: float | None = None) -> None:
        self._pid = pid
        self._alive = alive
        if spawn is not None:
            self._spawn_monotonic = spawn

    @property
    def pid(self) -> int:
        return self._pid

    def is_alive(self) -> bool:
        return self._alive


def test_runtime_pids_includes_runtimes_held_only_on_the_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_bg_runtime`` and companion runtimes are real trees, not rounding error.

    Both live only as SessionManager attributes, outside ``_sessions``; skipping them
    understates "Kiro Crew Used" by 200-400 MB per runtime.
    """
    import types

    # Both clocks the projection reads are pinned through the facade, so the age is
    # exact and no pause between the stamp and the read can move it.
    wall, monotonic = 1_000_000.0, 5_000.0
    clock = types.SimpleNamespace(time=lambda: wall, monotonic=lambda: monotonic)
    monkeypatch.setattr("kiro_crew.session_allocation.time", clock)

    mgr = _manager()
    mgr._bg_runtime = _FakeRuntime(4711, spawn=monotonic - 90.0)
    mgr._subagent_runtimes = {"dashboard:parent": _FakeRuntime(4712)}

    rows = {r["key"]: r for r in mgr.runtime_pids()}

    assert rows["Background runtime"]["pid"] == 4711
    assert rows["Subagent runtime (dashboard:parent)"]["pid"] == 4712
    # The row IS the runtime -- no session co-tenant claims its pid, so there is
    # nothing to divide it between.
    assert rows["Background runtime"]["owns_runtime"] is True
    # _spawn_monotonic is monotonic; it must be projected onto the wall clock so
    # the consumer's `now - created_at` yields a real age.
    created = rows["Background runtime"]["created_at"]
    assert isinstance(created, float)
    assert created == wall - 90.0
    # A runtime with no spawn stamp reads as unknown uptime, never as "just now".
    assert rows["Subagent runtime (dashboard:parent)"]["created_at"] is None


def test_runtime_pids_skips_dead_manager_runtimes() -> None:
    """A dead runtime must not be counted -- it should be reaped, not displayed."""
    mgr = _manager()
    mgr._bg_runtime = _FakeRuntime(4711, alive=False)

    keys = {r["key"] for r in mgr.runtime_pids()}
    assert "Background runtime" not in keys


# ── credits / turns (slot_spend — unified aggregator in usage_spend.py) ────


def test_slot_spend_sums_credits_and_counts_turns(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    """A slot with shard rows gets summed credits and a turns count."""
    import json as _json
    from datetime import datetime, timezone
    from pathlib import Path

    from kiro_crew.dashboard.handlers import usage

    tmp = Path(str(tmp_path))
    now = datetime.now(timezone.utc)
    shard = tmp / now.strftime("%Y-%m-%d.jsonl")
    rows = [
        {"_type": "tokens", "ts": now.isoformat(), "slot": "chat-1-999", "credits": 5.5},
        {"_type": "tokens", "ts": now.isoformat(), "slot": "chat-1-999", "credits": 3.2},
        {"_type": "tokens", "ts": now.isoformat(), "slot": "slack:C123", "credits": 10.0},
    ]
    shard.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")

    monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp)
    monkeypatch.setattr(usage, "is_session_slot", lambda s: True)
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE", {})
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE_SIG", ())

    result = usage.slot_spend()
    # Bare chat keys are normalized to their full session key form.
    assert result["dashboard:chat-1-999"]["credits"] == pytest.approx(8.7)
    assert result["dashboard:chat-1-999"]["turns"] == 2
    # Non-dashboard keys pass through unchanged.
    assert result["slack:C123"]["credits"] == pytest.approx(10.0)
    assert result["slack:C123"]["turns"] == 1


def test_slot_spend_returns_empty_for_no_shards(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    """A slot with no rows means credits=None and turns=None in the payload."""
    from pathlib import Path

    from kiro_crew.dashboard.handlers import usage

    tmp = Path(str(tmp_path))
    tmp.mkdir(exist_ok=True)

    monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp)
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE", {})
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE_SIG", ())

    result = usage.slot_spend()
    assert result == {}


def test_slot_spend_drops_nan_and_infinity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    """NaN/Infinity in a shard row must not poison the slot total."""
    import json as _json
    from datetime import datetime, timezone
    from pathlib import Path

    from kiro_crew.dashboard.handlers import usage

    tmp = Path(str(tmp_path))
    now = datetime.now(timezone.utc)
    shard = tmp / now.strftime("%Y-%m-%d.jsonl")
    rows = [
        {"_type": "tokens", "ts": now.isoformat(), "slot": "chat-5-111", "credits": float("nan")},
        {"_type": "tokens", "ts": now.isoformat(), "slot": "chat-5-111", "credits": float("inf")},
        {"_type": "tokens", "ts": now.isoformat(), "slot": "chat-5-111", "credits": 7.0},
    ]
    shard.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")

    monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp)
    monkeypatch.setattr(usage, "is_session_slot", lambda s: True)
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE", {})
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE_SIG", ())

    result = usage.slot_spend()
    # Only the valid row (7.0) survives
    assert result["dashboard:chat-5-111"]["credits"] == pytest.approx(7.0)
    assert result["dashboard:chat-5-111"]["turns"] == 1


def test_slot_spend_cache_expires_as_the_cutoff_moves(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    """A row aging past the cutoff drops out even when no shard file changes.

    The cache is keyed on shard size + mtime, but the result also depends on
    ``cutoff = now - days*86400``, which moves continuously. On an idle machine
    nothing writes a shard, so without a time component in the cache key a row
    that has aged out keeps being counted -- the number goes silently wrong.
    """
    import json as _json
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    from kiro_crew.dashboard.handlers import usage

    tmp = Path(str(tmp_path))
    real_now = datetime.now(timezone.utc)
    # 30s inside the 7-day window, so a small clock advance takes it outside.
    row_ts = real_now - timedelta(days=usage.SPEND_WINDOW_DAYS) + timedelta(seconds=30)
    shard = tmp / real_now.strftime("%Y-%m-%d.jsonl")
    shard.write_text(
        _json.dumps(
            {
                "_type": "tokens",
                "ts": row_ts.isoformat(),
                "slot": "chat-9-777",
                "credits": 4.0,
            }
        )
        + "\n",
    )

    # Pin the shard SET so this exercises the cache key alone; otherwise a clock
    # advance across midnight could invalidate it by changing which files match.
    monkeypatch.setattr(usage, "_shards_in_window", lambda days: [shard])
    monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp)
    monkeypatch.setattr(usage, "is_session_slot", lambda s: True)
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE", {})
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE_SIG", ())
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE_AT", 0.0)

    clock = {"t": real_now.timestamp()}
    monkeypatch.setattr(usage.time, "time", lambda: clock["t"])

    first = usage.slot_spend()
    assert first["dashboard:chat-9-777"]["credits"] == pytest.approx(4.0)

    # Advance past the TTL. The row is now older than the window; the shard file
    # is untouched, so the signature is identical.
    clock["t"] += usage._SLOT_SPEND_TTL_S + 1
    second = usage.slot_spend()
    assert (
        "dashboard:chat-9-777" not in second
    ), "row aged past the cutoff but the cache still served it"


def test_slot_spend_excludes_non_session_slots(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    """A non-session slot must not appear in the mapping."""
    import json as _json
    from datetime import datetime, timezone
    from pathlib import Path

    from kiro_crew.dashboard.handlers import usage

    tmp = Path(str(tmp_path))
    now = datetime.now(timezone.utc)
    shard = tmp / now.strftime("%Y-%m-%d.jsonl")
    rows = [
        {"_type": "tokens", "ts": now.isoformat(), "slot": "internal:pool-0", "credits": 50.0},
        {"_type": "tokens", "ts": now.isoformat(), "slot": "chat-9-222", "credits": 2.0},
    ]
    shard.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")

    monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp)
    monkeypatch.setattr(usage, "is_session_slot", lambda s: s.startswith("chat-"))
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE", {})
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE_SIG", ())

    result = usage.slot_spend()
    assert "internal:pool-0" not in result
    assert "dashboard:chat-9-222" in result


def test_slot_spend_cache_invalidates_on_shard_growth(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    """Cache returns the same object when shards unchanged, recomputes on growth."""
    import json as _json
    from datetime import datetime, timezone
    from pathlib import Path

    from kiro_crew.dashboard.handlers import usage

    tmp = Path(str(tmp_path))
    now = datetime.now(timezone.utc)
    shard = tmp / now.strftime("%Y-%m-%d.jsonl")
    shard.write_text(
        _json.dumps(
            {"_type": "tokens", "ts": now.isoformat(), "slot": "chat-7-333", "credits": 1.0}
        )
        + "\n"
    )

    monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp)
    monkeypatch.setattr(usage, "is_session_slot", lambda s: True)
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE", {})
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE_SIG", ())

    first = usage.slot_spend()
    second = usage.slot_spend()
    assert first is second, "cache should return same object on unchanged shards"

    # Append a new row -> shard grows
    with shard.open("a") as fh:
        fh.write(
            _json.dumps(
                {"_type": "tokens", "ts": now.isoformat(), "slot": "chat-7-333", "credits": 2.0}
            )
            + "\n"
        )

    third = usage.slot_spend()
    assert third is not first, "cache should invalidate after shard growth"
    assert third["dashboard:chat-7-333"]["credits"] == pytest.approx(3.0)
    assert third["dashboard:chat-7-333"]["turns"] == 2


# ── Sessions table and Spend tab share the same window ─────────────────────


def test_slot_spend_window_matches_cost_breakdown_window() -> None:
    """The Sessions table and the Spend tab MUST use the same window.

    Regression pin: the old code used _CREDITS_WINDOW_DAYS=14 in session_memory
    while cost_breakdown defaulted to 7. A turn aged 8-14 days was counted by
    Sessions but not Spend, making the two disagree.
    """
    # Both use the same constant; this pinning test catches any drift.
    import inspect

    from kiro_crew.dashboard.handlers import usage

    sig = inspect.signature(usage.cost_breakdown)
    cost_default = sig.parameters["days"].default
    assert cost_default == usage.SPEND_WINDOW_DAYS
    # slot_spend also uses the same default
    sig2 = inspect.signature(usage.slot_spend)
    assert sig2.parameters["days"].default == usage.SPEND_WINDOW_DAYS


def test_slot_spend_applies_per_row_timestamp_cutoff(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    """A row inside the boundary shard but older than the cutoff is NOT counted.

    Filtering by shard-file date alone would count a row timestamped before the
    cutoff: a shard named for one day can hold rows from an earlier day, outside
    the per-row cutoff.
    """
    import json as _json
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    from kiro_crew.dashboard.handlers import usage

    tmp = Path(str(tmp_path))
    now = datetime.now(timezone.utc)
    # Create a shard with today's date (will be picked up by _shards_in_window)
    shard = tmp / now.strftime("%Y-%m-%d.jsonl")

    # One recent row (should be counted) and one old row (should NOT be counted)
    recent_ts = now.isoformat()
    old_ts = (now - timedelta(days=usage.SPEND_WINDOW_DAYS + 1)).isoformat()
    rows = [
        {"_type": "tokens", "ts": recent_ts, "slot": "chat-1-999", "credits": 5.0},
        {"_type": "tokens", "ts": old_ts, "slot": "chat-1-999", "credits": 100.0},
    ]
    shard.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")

    monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp)
    monkeypatch.setattr(usage, "is_session_slot", lambda s: True)
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE", {})
    monkeypatch.setattr(usage, "_SLOT_SPEND_CACHE_SIG", ())

    result = usage.slot_spend()
    # Only the recent row is counted; the 100-credit old row is excluded.
    assert result["dashboard:chat-1-999"]["credits"] == pytest.approx(5.0)
    assert result["dashboard:chat-1-999"]["turns"] == 1


# ── lineage: who opened whom ───────────────────────────────────────────────


def tree_cap() -> int:
    from kiro_crew.crew_log.session_tree import TREE_UNIT_CAP

    return TREE_UNIT_CAP


def _crew_log_with_parent(
    monkeypatch: pytest.MonkeyPatch, tmp_path, *, creator_running: bool
) -> None:
    """A creator log and a child log whose session/opened cites it."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIROCREW_CREW_LOG", "1")

    def opened(handle: CrewLog, slot: str, parent: dict[str, str] | None = None) -> None:
        data: dict[str, object] = {
            "agent": "kirocrew",
            "slot": slot,
            "model": "opus",
            "cwd": "/w",
            "owner": "raymond",
            "resumed": False,
        }
        if parent is not None:
            data["parent"] = parent
        handle.append("session/opened", data, src="gateway")

    if creator_running:
        creator = CrewLog.create(
            lg.KIND_SESSION, "p-sid", owner="raymond", agent="kirocrew", slot="p"
        )
        opened(creator, "p")
    child = CrewLog.create(lg.KIND_SESSION, "c-sid", owner="raymond", agent="kirocrew", slot="c")
    opened(child, "c", parent={"slot": "p", "sid": "p-sid"})


@pytest.mark.asyncio
async def test_a_created_session_names_its_live_creator_as_parent(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _crew_log_with_parent(monkeypatch, tmp_path, creator_running=True)
    sessions = _FakeSessions([_row("dashboard:p", 7), _row("dashboard:c", 8)])
    out = await sm.SessionMemorySampler().sample(sessions, None)

    rows = {r["key"]: r for r in out["sessions"]}  # type: ignore[union-attr]
    # The child cites its creator; ``key`` is the creator's LIVE row, which is
    # the edge the table nests on -- the same edge a task row carries. The
    # entry's ``parent.sid`` stays in the log: the wire carries the slot only.
    assert rows["dashboard:c"]["parent"] == {"slot": "p", "key": "dashboard:p"}
    assert rows["dashboard:p"]["parent"] is None
    # Two logs, far inside the cap: nothing went unread; the cap rides along so
    # the page can say "N+" when something does.
    assert out["totals"]["lineage_over_cap"] is False  # type: ignore[index]
    assert out["totals"]["lineage_cap"] == tree_cap()  # type: ignore[index]


@pytest.mark.asyncio
async def test_a_channel_bound_creator_is_found_through_its_slot_alias(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # A slot bound to a Slack or cron conversation runs under its
    # linked_session_key while its crew log -- and any child citing it -- carries
    # the dashboard slot key. The alias the handler supplies for spend is the
    # same bridge, so the child nests under the bound row instead of staying a
    # root with an absent creator.
    _crew_log_with_parent(monkeypatch, tmp_path, creator_running=True)
    sessions = _FakeSessions([_row("slack:C1:1.2", 7), _row("dashboard:c", 8)])
    out = await sm.SessionMemorySampler().sample(
        sessions, None, spend_slot_by_session={"slack:C1:1.2": "p"}
    )
    rows = {r["key"]: r for r in out["sessions"]}  # type: ignore[union-attr]
    assert rows["dashboard:c"]["parent"] == {"slot": "p", "key": "slack:C1:1.2"}
    assert rows["slack:C1:1.2"]["parent"] is None


@pytest.mark.asyncio
async def test_a_creator_that_is_not_running_leaves_the_child_a_root_with_its_citation(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _crew_log_with_parent(monkeypatch, tmp_path, creator_running=False)
    sessions = _FakeSessions([_row("dashboard:c", 8)])
    out = await sm.SessionMemorySampler().sample(sessions, None)

    [row] = out["sessions"]  # type: ignore[misc]
    assert row["parent"] == {"slot": "p", "key": None}


@pytest.mark.asyncio
async def test_a_closed_creator_is_named_by_the_title_it_had_on_an_earlier_sample(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """The creator is sampled live once, then closes -- the child names it.

    No disk read: the title is the one the earlier sample already resolved (and
    redacted) through ``session_title``, remembered in memory.
    """
    _crew_log_with_parent(monkeypatch, tmp_path, creator_running=True)
    titles = {"p": "Release conductor", "c": "Worker"}
    get_slot = lambda k: _FakeSlot(titles[k])  # noqa: E731
    sampler = sm.SessionMemorySampler()

    await sampler.sample(
        _FakeSessions([_row("dashboard:p", 7), _row("dashboard:c", 8)]), None, get_slot=get_slot
    )
    out = await sampler.sample(_FakeSessions([_row("dashboard:c", 8)]), None, get_slot=get_slot)

    [row] = out["sessions"]  # type: ignore[misc]
    assert row["parent"] == {"slot": "p", "key": None, "title": "Release conductor"}


@pytest.mark.asyncio
async def test_an_untitled_creator_is_not_named_after_it_closes(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _crew_log_with_parent(monkeypatch, tmp_path, creator_running=True)
    get_slot = lambda k: _FakeSlot(sm.NEW_SESSION_TITLE)  # noqa: E731
    sampler = sm.SessionMemorySampler()

    await sampler.sample(
        _FakeSessions([_row("dashboard:p", 7), _row("dashboard:c", 8)]), None, get_slot=get_slot
    )
    out = await sampler.sample(_FakeSessions([_row("dashboard:c", 8)]), None, get_slot=get_slot)

    [row] = out["sessions"]  # type: ignore[misc]
    assert row["parent"] == {"slot": "p", "key": None}


@pytest.mark.asyncio
async def test_logs_past_the_scan_cap_are_counted_on_the_payload_not_dropped_silently(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # The cap is the scanner's count bound (a-bound rule). Past it a log is
    # neither read nor cached, and the payload says how many, on every sample.
    # The live rows' own logs are admitted first, so what goes unread is a
    # closed session's log and every row on screen still folds.
    from kiro_crew.crew_log import session_tree as tree_mod

    _crew_log_with_parent(monkeypatch, tmp_path, creator_running=True)
    # A third, closed session's log sorts first in the store: with a cap of two
    # it is what goes unread, because the live rows name their own units.
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog

    closed = CrewLog.create(
        lg.KIND_SESSION, "a-closed", owner="raymond", agent="kirocrew", slot="z"
    )
    closed.append(
        "session/opened",
        {
            "agent": "kirocrew",
            "slot": "z",
            "model": "opus",
            "cwd": "/w",
            "owner": "raymond",
            "resumed": False,
        },
        src="gateway",
    )
    monkeypatch.setattr(tree_mod, "TREE_UNIT_CAP", 2)
    sessions = _FakeSessions(
        [_row("dashboard:p", 7, sid="p-sid"), _row("dashboard:c", 8, sid="c-sid")]
    )
    out = await sm.SessionMemorySampler().sample(sessions, None)
    assert out["totals"]["lineage_over_cap"] is True  # type: ignore[index]
    assert out["totals"]["lineage_cap"] == 2  # type: ignore[index]
    # Both rows on screen fold, closed log or not: the child still nests.
    rows = {r["key"]: r for r in out["sessions"]}  # type: ignore[union-attr]
    assert rows["dashboard:c"]["parent"] == {"slot": "p", "key": "dashboard:p"}
    assert rows["dashboard:p"]["parent"] is None
    assert all("log_skipped" not in r for r in out["sessions"])  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_without_a_crew_log_root_every_session_is_a_root(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    sessions = _FakeSessions([_row("dashboard:a", 7), _row("slack:C1:1.2", 9)])
    out = await sm.SessionMemorySampler().sample(sessions, None)
    assert [r["parent"] for r in out["sessions"]] == [None, None]  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_with_the_crew_log_off_no_scan_runs_and_no_row_has_a_parent(
    stub_proc: None, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # The store is optional and this module is on the boot path: with the flag
    # off the scanner is never built, so the storage package is never loaded
    # on its account (the launch-level pin is test_crew_log_emit_redaction_and_flag's).
    _crew_log_with_parent(monkeypatch, tmp_path, creator_running=True)
    monkeypatch.setenv("KIROCREW_CREW_LOG", "0")
    sampler = sm.SessionMemorySampler()
    sessions = _FakeSessions([_row("dashboard:p", 7), _row("dashboard:c", 8)])
    out = await sampler.sample(sessions, None)
    assert [r["parent"] for r in out["sessions"]] == [None, None]  # type: ignore[union-attr]
    assert out["totals"]["lineage_over_cap"] is False  # type: ignore[index]
    assert out["totals"]["lineage_cap"] == 0  # type: ignore[index]
    assert sampler._tree is None


# ── slice ownership SLI on the payload ──


@pytest.mark.asyncio
async def test_the_payload_publishes_the_slice_ownership_sli(stub_proc: None) -> None:
    """The SLI rides this poll rather than a second one, so it must be on the
    payload the page already reads."""
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    out = await sm.SessionMemorySampler().sample(sessions, None)

    sli = out["totals"]["slice_ownership"]  # type: ignore[index]
    assert set(sli) == {
        "unowned_alive",
        "owned_dead",
        "owned_alive",
        "readable",
        # `confirmed` is the alarm; `healthy` is its negation, kept so a reader
        # of the older shape is not broken by the addition.
        "confirmed",
        "healthy",
    }


@pytest.mark.asyncio
async def test_every_claim_source_reaches_the_ownership_probe(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    """A claim source missing here reads as a LEAKED process.

    The union must carry the session rows plus the warm pool plus in-flight
    spawns plus companion runtimes -- the same four the sweep protects with.
    Dropping one turns a well-owned runtime into a false alarm, which is how an
    SLI whose whole point is "non-zero means investigate" becomes noise.
    """
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    sessions._pool_pids = lambda: {101}  # type: ignore[attr-defined]
    sessions._in_flight_pids = lambda: {102}  # type: ignore[attr-defined]
    sessions._companion_runtime_pids = lambda: {103}  # type: ignore[attr-defined]
    seen: dict[str, object] = {}

    def _probe(claimed, **_kw):
        seen["claimed"] = set(claimed)
        return sm_rs.SliceOwnership(
            unowned_alive=0, owned_dead=0, owned_alive=len(set(claimed)), readable=True
        )

    monkeypatch.setattr(sm_rs, "slice_ownership", _probe)
    await sm.SessionMemorySampler().sample(sessions, None)

    assert seen["claimed"] == {7, 101, 102, 103}


@pytest.mark.asyncio
async def test_a_failing_claim_source_does_not_fail_the_poll(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    """An unreadable claim source is skipped, not fatal: the whole System page
    must not go dark because one pid accessor raised."""

    def _boom() -> set[int]:
        raise RuntimeError("pool lock held")

    sessions = _FakeSessions([_row("dashboard:a", 7)])
    sessions._pool_pids = _boom  # type: ignore[attr-defined]
    seen: dict[str, object] = {}

    def _probe(claimed, **_kw):
        seen["claimed"] = set(claimed)
        return sm_rs.SliceOwnership(unowned_alive=0, owned_dead=0, owned_alive=0, readable=True)

    monkeypatch.setattr(sm_rs, "slice_ownership", _probe)
    out = await sm.SessionMemorySampler().sample(sessions, None)

    assert seen["claimed"] == {7}  # the row's own pid survived the failure
    assert out["totals"]["slice_ownership"]["readable"] is True  # type: ignore[index]


def test_the_claim_union_matches_the_sweeps_own_sources() -> None:
    """The SLI and the periodic sweep must draw claims from the SAME sources.

    A source only the sweep reads would report a well-owned runtime as a leak. Read
    from ``_active_pids``'s source, so a new source must also join ``_CLAIM_SOURCES``.
    """
    import inspect
    import re

    from kiro_crew import session_cleanup

    body = inspect.getsource(session_cleanup.SessionCleanup._active_pids)
    sweep_sources = set(re.findall(r"_owner\.(_\w+)\(\)", body))
    # ``collect_active_pids`` is the sweep's per-session provider scan; the SLI
    # covers that ground through ``runtime_pids()`` rows instead, so it is the one
    # source that is legitimately reached differently.
    assert "collect_active_pids" in body
    assert sweep_sources == set(
        sm._CLAIM_SOURCES
    ), f"sweep reads {sorted(sweep_sources)}, SLI reads {sorted(sm._CLAIM_SOURCES)}"


# ── the ownership SLI's single-sample reading is transient ──


@pytest.mark.asyncio
async def test_a_single_non_zero_ownership_reading_is_not_yet_an_alarm(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    """The claim set and the slice are read at different instants, so ordinary
    churn produces a one-sample fault.

    A session spawning or exiting between the two reads looks leaked or stale, so a
    single non-zero reading is suspected, not confirmed.
    """
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    monkeypatch.setattr(
        sm_rs,
        "slice_ownership",
        lambda claimed, **_kw: sm_rs.SliceOwnership(
            unowned_alive=1, owned_dead=0, owned_alive=1, readable=True
        ),
    )
    sampler = sm.SessionMemorySampler()
    out = await sampler.sample(sessions, None)

    sli = out["totals"]["slice_ownership"]  # type: ignore[index]
    assert sli["unowned_alive"] == 1  # the count is reported as measured
    assert sli["confirmed"] is False  # but not yet an alarm
    assert sli["healthy"] is True


@pytest.mark.asyncio
async def test_a_fault_that_persists_across_samples_is_confirmed(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    """A leak does not heal, so it survives the next poll. Churn does not."""
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    monkeypatch.setattr(
        sm_rs,
        "slice_ownership",
        lambda claimed, **_kw: sm_rs.SliceOwnership(
            unowned_alive=1, owned_dead=0, owned_alive=1, readable=True
        ),
    )
    sampler = sm.SessionMemorySampler()
    await sampler.sample(sessions, None)
    out = await sampler.sample(sessions, None)

    sli = out["totals"]["slice_ownership"]  # type: ignore[index]
    assert sli["confirmed"] is True
    assert sli["healthy"] is False


@pytest.mark.asyncio
async def test_a_clean_reading_clears_the_suspicion(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    """Churn's one-sample fault must not accumulate across unrelated polls into a
    confirmation it never earned."""
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    readings = iter(
        [
            sm_rs.SliceOwnership(unowned_alive=1, owned_dead=0, owned_alive=1, readable=True),
            sm_rs.SliceOwnership(unowned_alive=0, owned_dead=0, owned_alive=1, readable=True),
            sm_rs.SliceOwnership(unowned_alive=1, owned_dead=0, owned_alive=1, readable=True),
        ]
    )
    monkeypatch.setattr(sm_rs, "slice_ownership", lambda claimed, **_kw: next(readings))
    sampler = sm.SessionMemorySampler()
    await sampler.sample(sessions, None)
    await sampler.sample(sessions, None)
    out = await sampler.sample(sessions, None)

    assert out["totals"]["slice_ownership"]["confirmed"] is False  # type: ignore[index]


@pytest.mark.asyncio
async def test_an_unreadable_slice_is_never_confirmed_healthy_or_faulted(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    """A slice that cannot be enumerated has not been shown clean OR faulted, so
    it must not accumulate a confirmation from repeated unreadable polls."""
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    monkeypatch.setattr(
        sm_rs, "slice_ownership", lambda claimed, **_kw: sm_rs.UNREADABLE_SLICE_OWNERSHIP
    )
    sampler = sm.SessionMemorySampler()
    await sampler.sample(sessions, None)
    out = await sampler.sample(sessions, None)

    sli = out["totals"]["slice_ownership"]  # type: ignore[index]
    assert sli["readable"] is False
    assert sli["confirmed"] is False
    assert sli["healthy"] is False


# ── macOS columns and the whole-product breakdown ──────────────────────────


def test_macos_counts_procs_and_stubs_and_times_cpu_from_the_libproc_map(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On macOS the parent map comes from libproc's child lists, so the Procs,
    MCP stubs, CPU and memory figures are all measured over that one walked tree
    instead of the counts reading as unknown."""
    monkeypatch.setattr(sm.sys, "platform", "darwin")
    children = {7: [107, 207]}
    sizes = {7: 600, 107: 200, 207: 100}
    monkeypatch.setattr(sm, "_pid_memory_bytes", lambda pid: sizes[pid] * 1024 * 1024)
    argv = {107: ["python3.12", "-m", sm._STUB_MARKER], 207: ["node", "server.js"]}
    monkeypatch.setattr(sm, "darwin_process_argv", lambda pid: argv.get(pid, ["kiro-cli"]))
    nanos = iter([1_000_000_000, 0, 0, 3_000_000_000, 0, 0])
    monkeypatch.setattr(sm, "proc_cpu_nanos_for_pid", lambda pid: next(nanos))
    sampler = sm.SessionMemorySampler()

    first = sampler._sample_pid(7, 100.0, children=children)
    second = sampler._sample_pid(7, 102.0, children=children)

    # The memory total is summed over the same walked tree as the counts.
    assert first["rss_mb"] == 900.0
    assert first["procs"] == 3
    assert first["mcp"] == 1
    assert first["cpu_cores"] is None  # the first sample only seeds the baseline
    assert second["cpu_cores"] == pytest.approx(1.0)


def test_without_a_parent_map_the_columns_stay_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sm.sys, "platform", "win32")
    monkeypatch.setattr(sm, "_get_rss_tree_mb", lambda pid, **kw: 900.0)

    out = sm.SessionMemorySampler()._sample_pid(7, 100.0, children=None)

    assert out["rss_mb"] == 900.0
    assert out["procs"] is None
    assert out["mcp"] is None
    assert out["cpu_cores"] is None


@pytest.mark.asyncio
async def test_the_breakdown_rides_the_payload_and_adds_the_rest_of_the_product(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    """The footer total covers the warm pool and the gateway's own processes,
    while ``rss_mb`` keeps meaning the sessions' total."""
    gateway = sm.os.getpid()
    monkeypatch.setattr(
        sm, "proc_child_map", lambda: {1: [gateway], gateway: [7, 50, 60], 60: [61]}
    )
    sizes = {gateway: 1000, 50: 400, 60: 30, 61: 20}
    monkeypatch.setattr(sm, "_pid_memory_bytes", lambda pid: sizes.get(pid, 0) * 1024 * 1024)
    sessions = _FakeSessions([_row("dashboard:a", 7)])
    sessions._pool_pids = lambda: {50}  # type: ignore[attr-defined]

    out = await sm.SessionMemorySampler().sample(sessions, None, breakdown=True)

    totals = out["totals"]
    assert totals["rss_mb"] == 3238.0  # type: ignore[index]
    breakdown = totals["breakdown"]  # type: ignore[index]
    parts = {c["id"]: c for c in breakdown["categories"]}
    assert parts["sessions"]["mb"] == 3238.0
    assert parts["warm_pool"]["mb"] == 400.0
    assert parts["gateway"]["mb"] == 1000.0
    assert parts["gateway_helpers"]["mb"] == 50.0
    assert parts["gateway_helpers"]["procs"] == 2
    assert breakdown["total_mb"] == 3238.0 + 400.0 + 1000.0 + 50.0
    assert breakdown["host_pct"] == pytest.approx(
        breakdown["total_mb"] / (124.0 * 1024) * 100, abs=0.01
    )


@pytest.mark.asyncio
async def test_a_failed_breakdown_leaves_the_page_with_the_sessions_total(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    def _boom(*_a: object, **_kw: object) -> dict[str, object]:
        raise RuntimeError("process table vanished")

    monkeypatch.setattr(sm.memory_breakdown, "build", _boom)
    out = await sm.SessionMemorySampler().sample(
        _FakeSessions([_row("dashboard:a", 7)]), None, breakdown=True
    )

    assert out["totals"]["breakdown"] is None  # type: ignore[index]
    assert out["totals"]["rss_mb"] == 3238.0  # type: ignore[index]


@pytest.mark.asyncio
async def test_a_caller_that_does_not_ask_for_the_breakdown_does_not_pay_for_it(
    monkeypatch: pytest.MonkeyPatch, stub_proc: None
) -> None:
    """The agent-scope route reads session rows only; walking every process the
    product runs on its behalf would be cost with no reader."""

    def _never(*_a: object, **_kw: object) -> dict[str, object]:
        raise AssertionError("the breakdown was measured for a caller that did not ask")

    monkeypatch.setattr(sm.memory_breakdown, "build", _never)
    out = await sm.SessionMemorySampler().sample(_FakeSessions([_row("dashboard:a", 7)]), None)

    assert out["totals"]["breakdown"] is None  # type: ignore[index]


def test_the_macos_parent_map_walks_the_kernels_child_lists_from_launchd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One unreadable child list costs that process's subtree, not the map."""
    lists = {1: [10, 20], 10: [11], 11: [], 20: None}
    monkeypatch.setattr(sm, "darwin_child_pids", lambda pid: lists.get(pid, []))

    assert sm._darwin_child_map() == {1: [10, 20], 10: [11]}


def test_without_launchds_child_list_there_is_no_macos_map(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sm, "darwin_child_pids", lambda pid: None)

    assert sm._darwin_child_map() is None
