"""``KIROCREW_NO_LIMITS`` lifts the memory and concurrency limits for a measuring run.

``1`` lifts every one; a comma list lifts the ones it names. With the start burst
lifted, a burst of chats lands on ONE process, which is what the measuring run needs
to see. The share rule (one known person) is not a limit and stays.
"""

from __future__ import annotations

import asyncio
import itertools
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.runtime_ownership as ro
from kiro_crew import limits_off
from kiro_crew.acp.chat_runtime_sharing import chat_runtime_cap
from kiro_crew.agent_budget import AgentBudget
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.mark.parametrize("raw", ["1", "all", "ALL", " on "])
def test_the_switch_lifts_every_limit(monkeypatch, raw):
    monkeypatch.setenv(limits_off.ENV, raw)
    assert all(limits_off.lifted(name) for name in limits_off.NAMES)


def test_a_list_lifts_only_what_it_names(monkeypatch):
    monkeypatch.setenv(limits_off.ENV, "agent_budget, session_cap")
    assert limits_off.lifted(limits_off.AGENT_BUDGET)
    assert limits_off.lifted(limits_off.SESSION_CAP)
    assert not limits_off.lifted(limits_off.MEMORY_GATE)
    monkeypatch.delenv(limits_off.ENV)
    assert not any(limits_off.lifted(name) for name in limits_off.NAMES)


def test_a_zero_cap_is_no_cap():
    assert chat_runtime_cap(sharing_enabled=True, configured=0) == limits_off.UNLIMITED
    assert chat_runtime_cap(sharing_enabled=False, configured=0) == 1


def test_the_session_cap_and_the_agent_budget_lift(monkeypatch):
    monkeypatch.setenv(limits_off.ENV, "session_cap,agent_budget")
    assert chat_runtime_cap(sharing_enabled=True, configured=10) == limits_off.UNLIMITED
    # Sharing off is not a limit: one process per session stays.
    assert chat_runtime_cap(sharing_enabled=False, configured=10) == 1
    assert AgentBudget(read_free=lambda: 0).enabled is False


class _Runtime:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


def test_no_start_waits_for_a_place_and_a_burst_spreads_over_engines(monkeypatch):
    """No chat start waits for another (the start-place budget is lifted by default;
    ``KIROCREW_START_LIMITS=1`` turns it back on). The start burst stays: it makes
    no start wait, it sends the next start to a new engine, since 25 at once on one
    node thread took 50 s to connect their MCP servers."""
    monkeypatch.delenv(limits_off.START_LIMITS_ENV, raising=False)
    monkeypatch.delenv(limits_off.ENV, raising=False)
    assert limits_off.START_OFF_BY_DEFAULT == {limits_off.START_PLACES}
    assert ro.start_burst() == ro.START_BURST
    assert ro.burst_processes() == limits_off.UNLIMITED
    monkeypatch.setattr(ro, "_now", lambda: 1000.0)
    ro._reset_for_tests()
    counter = itertools.count(1)

    async def spawn():
        return _Runtime(next(counter))

    async def burst():
        return await asyncio.gather(
            *(
                ro.RUNTIME_OWNERSHIP.acquire("k", f"dashboard:chat-{i}-1", spawn, cap=64)
                for i in range(ro.START_BURST * 8)
            )
        )

    try:
        placed = asyncio.run(burst())
        # Nobody waited for a place: the burst founded one engine per START_BURST
        # starts instead of piling every start onto one engine's node thread.
        assert len({id(a.runtime) for a in placed}) == 8
    finally:
        ro._reset_for_tests()
    monkeypatch.setenv(limits_off.START_LIMITS_ENV, "1")
    assert ro.burst_processes() != limits_off.UNLIMITED


def test_a_lifted_sub_agent_queue_never_staggers(monkeypatch):
    from kiro_crew.subagent_manager.admission.pump import _PumpMixin

    monkeypatch.setenv(limits_off.ENV, "subagent_queue")
    pump = SimpleNamespace(_manager=None)
    assert _PumpMixin._should_stagger_queue_impl(pump, 0.0) == (False, True)


def test_a_lifted_process_cap_sets_no_scope_task_ceiling(monkeypatch):
    from kiro_crew import sandbox_cgroup

    assert sandbox_cgroup._cgroup_limits_from_config(rl=None)[0] != limits_off.UNLIMITED
    monkeypatch.setenv(limits_off.ENV, "process_cap")
    assert sandbox_cgroup._cgroup_limits_from_config(rl=None)[0] == limits_off.UNLIMITED


def test_the_start_gates_lift(monkeypatch):
    """``start_gates`` widens the session/new gate, the ``_bg`` gate, the cold-start
    permits and the runtime spawn admission: a burst on one process is otherwise
    queued at 8 starts on a 32-core host, about 13 a minute."""
    from kiro_crew import cold_start_sizing, session_start_sizing
    from kiro_crew.acp import runtime_start

    agent = SimpleNamespace(
        session_start_concurrency="auto",
        cold_start_concurrency="auto",
        runtime_spawn_concurrency=2,
    )
    monkeypatch.delenv(limits_off.ENV, raising=False)
    assert cold_start_sizing.cached_runtime_spawn_concurrency(agent) == 2
    assert session_start_sizing.cached_session_start_concurrency(4) == 4
    monkeypatch.setenv(limits_off.ENV, "start_gates")
    assert session_start_sizing.effective_session_start_concurrency("auto") == limits_off.UNLIMITED
    assert session_start_sizing.cached_session_start_concurrency(4) == limits_off.UNLIMITED
    assert cold_start_sizing.cached_cold_start_concurrency(agent) == limits_off.UNLIMITED
    assert cold_start_sizing.cached_runtime_spawn_concurrency(agent) == limits_off.UNLIMITED

    async def bg_width():
        return (await runtime_start.bg_runtime_session_start_gate()).limit

    assert asyncio.run(bg_width()) == limits_off.UNLIMITED


def test_the_memory_only_limits_are_lifted_unless_turned_back_on(monkeypatch):
    """Mechanism audit: a limit that only kept a host's memory and that sharing made
    redundant stays in the code, lifted by default; ``KIROCREW_MEMORY_GUARDS=1``
    turns it back on, and ``KIROCREW_NO_LIMITS`` reaches the rest."""
    monkeypatch.delenv(limits_off.ENV, raising=False)
    monkeypatch.delenv(limits_off.MEMORY_GUARDS_ENV, raising=False)
    assert limits_off.OFF_BY_DEFAULT == {
        limits_off.MEMORY_GATE,
        limits_off.TASK_STEPS,
        limits_off.LEDGER_ITEMS,
        limits_off.SESSIONS_PER_CREATOR,
        limits_off.LIVE_SLOTS,
        limits_off.HOST_MEMORY,
        limits_off.PARENT_PLACES,
    }
    assert all(limits_off.lifted(name) for name in limits_off.OFF_BY_DEFAULT)
    kept = limits_off.NAMES - limits_off.OFF_BY_DEFAULT - limits_off.START_OFF_BY_DEFAULT
    assert not any(limits_off.lifted(name) for name in kept)
    monkeypatch.setenv(limits_off.MEMORY_GUARDS_ENV, "1")
    assert not any(limits_off.lifted(name) for name in limits_off.NAMES)
    monkeypatch.setenv(limits_off.ENV, "task_steps,background_turns")
    assert limits_off.lifted(limits_off.TASK_STEPS)
    assert limits_off.lifted(limits_off.BACKGROUND_TURNS)
    assert not limits_off.lifted(limits_off.MEMORY_GATE)


def test_a_lifted_task_step_cap_leaves_an_explicit_setting(monkeypatch):
    from kiro_crew.taskrunner_parts.run_inputs import _clamp_parallel_steps

    monkeypatch.delenv(limits_off.MEMORY_GUARDS_ENV, raising=False)
    assert _clamp_parallel_steps(0, None) == limits_off.UNLIMITED
    assert _clamp_parallel_steps(5, None) == 5


@pytest.mark.parametrize("backend", ["kiro", "claude", "codex"])
def test_a_backend_that_does_not_share_keeps_mains_limits(monkeypatch, backend):
    """The default lifts follow a sharing backend by positive identity."""
    from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KIRO

    ids = {"kiro": ACP_BACKEND_KIRO, "claude": ACP_BACKEND_CLAUDE, "codex": ACP_BACKEND_CODEX}
    monkeypatch.delenv(limits_off.ENV, raising=False)
    monkeypatch.delenv(limits_off.MEMORY_GUARDS_ENV, raising=False)
    monkeypatch.delenv(limits_off.START_LIMITS_ENV, raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ids[backend])
    for name in (*limits_off.OFF_BY_DEFAULT, *limits_off.START_OFF_BY_DEFAULT):
        assert not limits_off.lifted(name), name
    # The explicit switch still lifts them for a measurement.
    monkeypatch.setenv(limits_off.ENV, "1")
    assert all(limits_off.lifted(n) for n in limits_off.OFF_BY_DEFAULT)


def test_a_sharing_backend_keeps_the_default_lifts(monkeypatch):
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    monkeypatch.delenv(limits_off.ENV, raising=False)
    monkeypatch.delenv(limits_off.MEMORY_GUARDS_ENV, raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    assert all(limits_off.lifted(n) for n in limits_off.OFF_BY_DEFAULT)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: False)
    assert not any(limits_off.lifted(n) for n in limits_off.OFF_BY_DEFAULT)


def test_the_running_agent_budget_stays_finite_by_default(monkeypatch):
    """Even on a sharing backend, the global running-agent budget is a finite
    count unless a measurement run lifts it by name."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, "KIROCREW_NO_AGENT_BUDGET"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    assert not limits_off.lifted(limits_off.AGENT_BUDGET)
    # Finite because the machine is: no fixed count stands in for it.
    budget = AgentBudget(read_free=lambda: 10**9, read_machine=lambda: 2032)
    assert budget.enabled and budget.limit() == 2032
    monkeypatch.setenv(limits_off.ENV, limits_off.AGENT_BUDGET)
    assert AgentBudget(read_free=lambda: 0).enabled is False


def test_a_limit_the_user_set_is_not_lifted_by_default(monkeypatch, tmp_path):
    """A default lift never overrides a value the owner wrote in config.json."""
    import json

    from kiro_crew.config.loader import _invalidate_config_cache

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    (home / "config.json").write_text(json.dumps({"session": {}}), encoding="utf-8")
    _invalidate_config_cache()
    assert limits_off.lifted_unless_set(limits_off.SESSIONS_PER_CREATOR, "session.max_per_creator")
    (home / "config.json").write_text(
        json.dumps({"session": {"max_per_creator": 12}}), encoding="utf-8"
    )
    _invalidate_config_cache()
    assert not limits_off.lifted_unless_set(
        limits_off.SESSIONS_PER_CREATOR, "session.max_per_creator"
    )
    # The measurement switch still lifts it.
    monkeypatch.setenv(limits_off.ENV, limits_off.SESSIONS_PER_CREATOR)
    assert limits_off.lifted_unless_set(limits_off.SESSIONS_PER_CREATOR, "session.max_per_creator")
    _invalidate_config_cache()


def test_the_per_creator_cap_the_user_set_refuses(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.dashboard.state_parts import slot_directory

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    (home / "config.json").write_text(
        json.dumps({"session": {"max_per_creator": 12}}), encoding="utf-8"
    )
    _invalidate_config_cache()
    state = SimpleNamespace(creator_slot_count=lambda key: 12)
    assert slot_directory.creator_slot_cap_refusal(state, "conductor-1") is not None
    _invalidate_config_cache()


#: Every memory-only cap a stored value can hold back (``lifted_unless_set``).
_STORED_CAPS = (
    (limits_off.SESSIONS_PER_CREATOR, "session.max_per_creator"),
    (limits_off.MEMORY_GATE, "agent.spawn_min_memory_gb"),
)


def _write_home(monkeypatch, tmp_path, body):
    import json

    from kiro_crew.config.loader import _invalidate_config_cache

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    (home / "config.json").write_text(json.dumps(body), encoding="utf-8")
    _invalidate_config_cache()


def _full_default_set() -> dict:
    """What an upgraded home holds: the whole default set written out."""
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    return {
        "session": dataclasses.asdict(cfg.session),
        "agent": {"spawn_min_memory_gb": cfg.agent.spawn_min_memory_gb},
    }


def test_a_stored_default_is_lifted_on_a_shared_engine(monkeypatch, tmp_path):
    """A real conductor of 100: ``work_dispatch`` refused at 50 live sessions,
    because every home on disk stores ``session.max_per_creator: 50``, the shipped
    default. A stored value equal to the default is not the owner's choice."""
    from kiro_crew.config.loader import _invalidate_config_cache

    _write_home(monkeypatch, tmp_path, _full_default_set())
    try:
        for name, key in _STORED_CAPS:
            assert limits_off.lifted_unless_set(name, key), key
    finally:
        _invalidate_config_cache()


def test_a_stored_value_that_differs_from_the_default_is_kept(monkeypatch, tmp_path):
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    cfg = KiroCrewConfig()
    body = {
        "session": {"max_per_creator": cfg.session.max_per_creator + 7},
        "agent": {"spawn_min_memory_gb": cfg.agent.spawn_min_memory_gb + 1.5},
    }
    _write_home(monkeypatch, tmp_path, body)
    try:
        for name, key in _STORED_CAPS:
            assert not limits_off.lifted_unless_set(name, key), key
        # The one switch back to main keeps the caps at the default too.
        _write_home(monkeypatch, tmp_path, _full_default_set())
        monkeypatch.setattr(limits_off, "_shares", lambda: False)
        for name, key in _STORED_CAPS:
            assert not limits_off.lifted_unless_set(name, key), key
    finally:
        _invalidate_config_cache()


#: The config.json main (768950a72a) writes for a new home: its whole default set.
_MAIN_CONFIG = Path(__file__).parent / "fixtures" / "config_main_768950a72a.json"
#: Caps whose default this branch changed, read as a number on a shared engine.
_NUMBER_CAPS = ("agent.chat_runtime_sharing_max_sessions",)


def _dig(doc: dict, dotted_key: str) -> object:
    node: object = doc
    for part in dotted_key.split("."):
        assert isinstance(node, dict) and part in node, dotted_key
        node = node[part]
    return node


def test_every_stored_cap_key_is_in_the_table():
    """Each key a lifted cap reads through ``lifted_unless_set`` is covered here."""
    import re

    src = Path(limits_off.__file__).parent
    found = set()
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"lifted_unless_set\(\s*limits_off\.(\w+),\s*(\"[^\"]+\"|\w+)", text):
            found.add(m.group(1))
    assert found == {"SESSIONS_PER_CREATOR", "MEMORY_GATE"}, found
    assert {name for name, _ in _STORED_CAPS} == {
        limits_off.SESSIONS_PER_CREATOR,
        limits_off.MEMORY_GATE,
    }


def test_mains_default_is_one_of_each_caps_shipped_defaults():
    """A later default change cannot reopen the ``creator_slot_cap_reached`` refusal of
    the next test: main's stored value is today's default or the old default of a row
    that retires it once (``config.superseded_defaults``)."""
    import json

    from kiro_crew.config import superseded_defaults as SD
    from kiro_crew.config.loader import KiroCrewConfig

    main = json.loads(_MAIN_CONFIG.read_text(encoding="utf-8"))
    cfg = KiroCrewConfig()
    rows = {e.dotted_key: e for e in SD.SUPERSEDED_DEFAULTS if e.auto_adopt}
    for key in [k for _, k in _STORED_CAPS] + list(_NUMBER_CAPS):
        section, field = key.split(".")
        value = _dig(main, key)
        today = getattr(getattr(cfg, section), field)
        assert value == today or (rows[key].old_default, rows[key].new_default) == (
            value,
            today,
        ), key


def test_a_home_main_wrote_has_every_cap_lifted(monkeypatch, tmp_path):
    """A conductor of a fleet: ``work_dispatch`` refused 20 times with
    ``creator_slot_cap_reached ... limit is 50``. Its home stores main's defaults, 10
    and 50, which are today's defaults too, so with the runtime fabric on they read as
    no choice: the caps lift and a shared engine serves 64. Nothing is rewritten."""
    import json

    from kiro_crew.acp.chat_runtime_sharing import chat_runtime_cap
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
    from kiro_crew.config.sections_defaults import FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS

    main = json.loads(_MAIN_CONFIG.read_text(encoding="utf-8"))
    assert _dig(main, "session.max_per_creator") == 50
    _write_home(monkeypatch, tmp_path, main)
    try:
        cfg = KiroCrewConfig.load()
        for name, key in _STORED_CAPS:
            assert limits_off.lifted_unless_set(name, key), key
        shown = cfg.agent.chat_runtime_sharing_max_sessions
        assert shown == 10
        assert (
            chat_runtime_cap(sharing_enabled=True, configured=shown)
            == FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS
        )
        assert cfg.session.max_per_creator == 50
        stored = json.loads((tmp_path / "home" / "config.json").read_text(encoding="utf-8"))
        assert stored["agent"]["chat_runtime_sharing_max_sessions"] == 10
        assert stored["session"]["max_per_creator"] == 50
    finally:
        _invalidate_config_cache()


def test_under_the_memory_guards_a_main_home_runs_as_a_fresh_one(monkeypatch, tmp_path):
    """``KIROCREW_MEMORY_GUARDS=1`` holds the per-creator cap but not the raised engine
    width: a main home under the guards reads as a fresh one, 64 sessions an engine."""
    import json

    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    _write_home(monkeypatch, tmp_path, json.loads(_MAIN_CONFIG.read_text(encoding="utf-8")))
    monkeypatch.setenv(limits_off.MEMORY_GUARDS_ENV, "1")
    try:
        cfg = KiroCrewConfig.load()
        assert cfg.agent.chat_runtime_sharing_max_sessions == 10
        assert chat_runtime_cap(sharing_enabled=True, configured=10) == 64
        assert cfg.session.max_per_creator == 50
        assert not limits_off.lifted_unless_set(
            limits_off.SESSIONS_PER_CREATOR, "session.max_per_creator"
        )
    finally:
        _invalidate_config_cache()


def _first_start(monkeypatch, tmp_path, agent: dict, local: dict | None = None):
    """Main's home with *agent* merged into its agent section (and *local* as
    ``config.local.json``), loaded once with the real sharing decision: the stored
    config afterwards and the config."""
    import json

    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    real_shares = limits_off._shares
    main = json.loads(_MAIN_CONFIG.read_text(encoding="utf-8"))
    main["agent"].pop("acp_backend", None)
    main["agent"].update(agent)
    _write_home(monkeypatch, tmp_path, main)
    monkeypatch.setattr(limits_off, "_shares", real_shares)
    if local is not None:
        (tmp_path / "home" / "config.local.json").write_text(json.dumps(local), encoding="utf-8")
    try:
        cfg = KiroCrewConfig.load()
        stored = json.loads((tmp_path / "home" / "config.json").read_text(encoding="utf-8"))
        return stored, cfg
    finally:
        _invalidate_config_cache()


_OFF = {"chat_runtime_sharing_harnesses": {"kas": False}}


@pytest.mark.parametrize(
    ("agent", "local", "shares"),
    [
        ({}, None, True),
        ({"acp_backend": ""}, None, True),
        ({"acp_backend": "kas"}, None, True),
        ({"acp_backend": "kiro"}, None, False),
        ({"acp_backend": "no-such-harness"}, None, False),
        ({"acp_backend": "claude"}, None, False),
        (
            {"acp_backend": "codex", "chat_runtime_sharing_harnesses": {"codex": True}},
            None,
            False,
        ),
        (_OFF, None, False),
        ({"acp_backend": []}, None, False),
        ({"acp_backend": {}}, None, False),
        ({"acp_backend": 5}, None, False),
        ({"acp_backend": "claude"}, {"agent": {"acp_backend": "kas"}}, True),
        ({"acp_backend": "kas"}, {"agent": {"acp_backend": "claude"}}, False),
        (_OFF, {"agent": {"chat_runtime_sharing_harnesses": {"kas": True}}}, True),
        ({}, {"agent": {"chat_runtime_sharing_harnesses": {"kas": False}}}, False),
        (_OFF, {"agent": {"chat_runtime_sharing_harnesses": None}}, True),
        (_OFF, {"agent": {"chat_runtime_sharing_harnesses": "x"}}, True),
        (_OFF, {"agent": {"chat_runtime_sharing_harnesses": []}}, True),
    ],
    ids=[
        "no choice",
        "empty choice",
        "KAS",
        "Kiro CLI pick",
        "unservable pick",
        "claude",
        "codex shared by preview",
        "sharing off",
        "malformed backend list",
        "malformed backend object",
        "malformed backend number",
        "local kas over claude",
        "local claude over kas",
        "local switch on over off",
        "local switch off",
        "local switch map null over off",
        "local switch map string over off",
        "local switch map list over off",
    ],
)
def test_every_main_written_home_reads_the_fabric_numbers_where_chats_share(
    monkeypatch, tmp_path, agent, local, shares
):
    """Whatever harness, switch, overlay or malformed value the home holds, main's 10 and
    50 stay stored and shown. Where chats share, the fabric's numbers run; where they do
    not, a chat keeps its own process and each creator 50 sessions."""
    from kiro_crew.dashboard.state_parts.slot_directory import max_slots_per_creator

    stored, cfg = _first_start(monkeypatch, tmp_path, agent, local)
    assert stored["agent"]["chat_runtime_sharing_max_sessions"] == 10
    assert stored["session"]["max_per_creator"] == 50
    assert (cfg.agent.chat_runtime_sharing_max_sessions, cfg.session.max_per_creator) == (10, 50)
    assert limits_off.shares_processes() is shares
    lifted = limits_off.lifted_unless_set(
        limits_off.SESSIONS_PER_CREATOR, "session.max_per_creator"
    )
    assert lifted is shares
    if shares:
        assert chat_runtime_cap(sharing_enabled=True, configured=10) == 64
    else:
        assert max_slots_per_creator() == 50


def test_a_value_no_release_shipped_is_kept(monkeypatch, tmp_path):
    import json

    from kiro_crew.acp.chat_runtime_sharing import chat_runtime_cap
    from kiro_crew.config.loader import _invalidate_config_cache

    main = json.loads(_MAIN_CONFIG.read_text(encoding="utf-8"))
    main["session"]["max_per_creator"] = 51
    main["agent"]["spawn_min_memory_gb"] = 3.5
    main["agent"]["chat_runtime_sharing_max_sessions"] = 12
    _write_home(monkeypatch, tmp_path, main)
    try:
        for name, key in _STORED_CAPS:
            assert not limits_off.lifted_unless_set(name, key), key
        assert chat_runtime_cap(sharing_enabled=True, configured=12) == 12
    finally:
        _invalidate_config_cache()
