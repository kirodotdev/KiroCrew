"""``limits_off``: which memory and concurrency limits the runtime fabric lifts.

The runtime fabric switch is the only switch: no environment variable lifts or
restores a limit. With the switch off every limit reads as main's (main has no
``limits_off``: a name main enforces stays in force, a fabric-only one reads lifted).
"""

from __future__ import annotations

import asyncio
import itertools
from pathlib import Path
from types import SimpleNamespace

import pytest
from runtime_fabric_fakes import LiveRuntime

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import limits_off
from kiro_crew.acp.chat_runtime_sharing_fabric import chat_runtime_cap
from kiro_crew.agent_budget import AgentBudget

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``); the
#: off cases put the switch back off themselves.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: Environment variable names that no limit reads.
_UNREAD_ENV = (
    "KIROCREW_NO_LIMITS",
    "KIROCREW_MEMORY_GUARDS",
    "KIROCREW_START_LIMITS",
    "KIROCREW_NO_AGENT_BUDGET",
    "KIROCREW_NO_HIBERNATE",
)
_ON_VALUES = ("1", "all", ",".join(sorted(limits_off.OFF_BY_DEFAULT)))


def _answers() -> tuple:
    from kiro_crew import session_idle_clock

    kas = SimpleNamespace(
        provider=SimpleNamespace(is_kas_backend=True, memory_mode="persistent", _client=None)
    )
    return (
        {name: limits_off.lifted(name) for name in sorted(limits_off.OFF_BY_DEFAULT)},
        limits_off.lifted_unless_set(limits_off.SESSIONS_PER_CREATOR, "session.max_per_creator"),
        AgentBudget(read_free=lambda: 0).enabled,
        session_idle_clock.hibernate_limit(kas, 10**6),
    )


@pytest.mark.parametrize("fabric", ["off", "on"])
@pytest.mark.parametrize("raw", _ON_VALUES)
def test_no_environment_variable_changes_a_limit(monkeypatch, fabric, raw):
    """Each of those names, set to an on value, changes no answer."""
    if fabric == "off":
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    for env in _UNREAD_ENV:
        monkeypatch.delenv(env, raising=False)
    plain = _answers()
    for env in _UNREAD_ENV:
        monkeypatch.setenv(env, raw)
        assert _answers() == plain, env
        monkeypatch.delenv(env)


def test_off_every_limit_reads_as_main(monkeypatch):
    """Off, main's value: every limit is in force, no raised default applies, and no
    config is read to decide it."""
    from kiro_crew.config import live

    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)

    def no_read(*_a, **_k):
        raise AssertionError("config read with the runtime fabric off")

    monkeypatch.setattr(live, "adopted", no_read)
    monkeypatch.setattr(limits_off, "_stored", no_read)
    for name in limits_off.OFF_BY_DEFAULT:
        assert limits_off.lifted(name) is False, name
        assert limits_off.gateway_lifted(name) is False, name
    # MAIN_BASE value: KiroCrewConfig().session.max_per_creator
    assert limits_off.unless_unshared("session.max_per_creator", 10**6, 50) == 50
    assert limits_off.shares_processes() is False
    assert limits_off._default_backend() is None
    assert limits_off._backend_refusal("kas") is None
    assert limits_off.refused_by_structure("kas", unknown_ready=False) is False
    assert AgentBudget(read_free=lambda: 0).enabled is False


def test_mains_code_asks_one_entry_for_named_limits_and_off_reads_nothing(monkeypatch):
    """``edition_locks.limit_lifted``: off, False without asking ``limits_off``; on, its
    answer. Each name main's code passes is a limit with a mark for graduation."""
    import re

    import kiro_crew
    from kiro_crew.edition_locks import limit_lifted

    monkeypatch.setattr(limits_off, "_default_backend", lambda: "kas")
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    with limits_off.arriving("claude"):
        assert limit_lifted(limits_off.HOST_MEMORY) is False
        assert limit_lifted(limits_off.HOST_MEMORY, gateway=True) is True
    src = Path(kiro_crew.__file__).parent
    asked = {
        name
        for path in src.rglob("*.py")
        for name in re.findall(r'\blimit_lifted\("(\w+)"', path.read_text(encoding="utf-8"))
    }
    assert asked and asked <= limits_off.OFF_BY_DEFAULT
    assert not limits_off.DELETED_AT_GRADUATION & limits_off.KEPT_AT_GRADUATION
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    monkeypatch.setattr(limits_off, "lifted", None)
    assert not any(limit_lifted(name) for name in asked)


def test_a_disabled_budget_records_nothing(monkeypatch):
    """Off the budget's ``note_*`` writers return at once: no parent link, no throttle
    hold, no timer, no park mark."""
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    budget = AgentBudget(read_free=lambda: 0)
    assert budget.enabled is False
    budget.note_parent("subagent:a", "chat-1-1")
    budget.note_throttle(key="chat-1-1", retry_after=5.0)
    budget.note_in_tool("chat-1-1", True)
    assert budget._parents == {}
    assert not budget.throttle_held() and budget._hold_handle is None
    assert budget._in_tool == {}


def test_a_zero_cap_is_no_cap():
    assert chat_runtime_cap(sharing_enabled=True, configured=0) == limits_off.UNLIMITED
    assert chat_runtime_cap(sharing_enabled=False, configured=0) == 1


def test_no_start_waits_for_a_place_and_a_burst_spreads_over_engines(monkeypatch):
    """No chat start waits for another where chats share (the start-place budget is
    lifted there). The start burst stays: it makes no start wait, it sends the next
    start to a new engine, since 25 at once on one node thread took 50 s to connect
    their MCP servers."""
    assert rof.start_burst() == rof.START_BURST
    assert rof.burst_processes() == limits_off.UNLIMITED
    monkeypatch.setattr(rof, "_now", lambda: 1000.0)
    ro._reset_for_tests()
    counter = itertools.count(1)

    async def spawn():
        return LiveRuntime(next(counter))

    async def burst():
        return await asyncio.gather(
            *(
                ro.table().acquire("k", f"dashboard:chat-{i}-1", spawn, cap=64)
                for i in range(rof.START_BURST * 8)
            )
        )

    try:
        placed = asyncio.run(burst())
        # Nobody waited for a place: the burst founded one engine per START_BURST
        # starts instead of piling every start onto one engine's node thread.
        assert len({id(a.runtime) for a in placed}) == 8
    finally:
        ro._reset_for_tests()
    monkeypatch.setattr(limits_off, "_shares", lambda: False)
    assert rof.burst_processes() != limits_off.UNLIMITED


def test_the_start_gates_keep_their_widths(monkeypatch):
    """The session/new gate, the cold-start permits and the runtime spawn admission are
    not lifted by default: their configured widths hold."""
    from kiro_crew import cold_start_sizing, session_start_sizing

    agent = SimpleNamespace(
        session_start_concurrency="auto",
        cold_start_concurrency="auto",
        runtime_spawn_concurrency=2,
    )
    assert cold_start_sizing.cached_runtime_spawn_concurrency(agent) == 2
    assert session_start_sizing.cached_session_start_concurrency(4) == 4


def test_the_memory_only_limits_are_lifted_where_chats_share(monkeypatch):
    """Mechanism audit: a limit that only kept a host's memory and that sharing made
    redundant stays in the code, lifted where chats share; where they do not, every
    limit is in force."""
    assert limits_off.OFF_BY_DEFAULT == {
        limits_off.MEMORY_GATE,
        limits_off.TASK_STEPS,
        limits_off.LEDGER_ITEMS,
        limits_off.SESSIONS_PER_CREATOR,
        limits_off.LIVE_SLOTS,
        limits_off.HOST_MEMORY,
        limits_off.PARENT_PLACES,
        limits_off.START_PLACES,
    }
    assert all(limits_off.lifted(name) for name in limits_off.OFF_BY_DEFAULT)
    monkeypatch.setattr(limits_off, "_shares", lambda: False)
    monkeypatch.setattr(limits_off, "_refused_by_structure", lambda: False)
    assert not any(limits_off.lifted(name) for name in limits_off.OFF_BY_DEFAULT)


def test_a_lifted_task_step_cap_leaves_an_explicit_setting(monkeypatch):
    from kiro_crew.taskrunner_parts.run_inputs import _clamp_parallel_steps

    assert _clamp_parallel_steps(0, None) == limits_off.UNLIMITED
    assert _clamp_parallel_steps(5, None) == 5


@pytest.mark.parametrize("backend", ["kiro", "claude", "codex"])
def test_a_backend_that_does_not_share_keeps_mains_limits(monkeypatch, backend):
    """The default lifts follow a sharing backend by positive identity."""
    from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KIRO

    ids = {"kiro": ACP_BACKEND_KIRO, "claude": ACP_BACKEND_CLAUDE, "codex": ACP_BACKEND_CODEX}
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ids[backend])
    for name in limits_off.OFF_BY_DEFAULT:
        assert not limits_off.lifted(name), name


def test_a_sharing_backend_keeps_the_default_lifts(monkeypatch):
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    assert all(limits_off.lifted(n) for n in limits_off.OFF_BY_DEFAULT)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: False)
    assert not any(limits_off.lifted(n) for n in limits_off.OFF_BY_DEFAULT)


def test_the_running_agent_budget_stays_finite_by_default(monkeypatch):
    """Even on a sharing backend, the global running-agent budget is a finite
    count."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    # Finite because the machine is: no fixed count stands in for it.
    budget = AgentBudget(read_free=lambda: 10**9, read_machine=lambda: 2032)
    assert budget.enabled and budget.limit() == 2032


def test_a_limit_the_user_set_is_not_lifted_by_default(monkeypatch, tmp_path):
    """A default lift never overrides a value the owner wrote in config.json."""
    import json

    from kiro_crew.config.loader import _invalidate_config_cache

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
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
    _invalidate_config_cache()


def test_the_per_creator_cap_the_user_set_refuses(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.dashboard.state_parts import slot_directory

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    (home / "config.json").write_text(
        json.dumps({"session": {"max_per_creator": 12}}), encoding="utf-8"
    )
    _invalidate_config_cache()
    state = SimpleNamespace(creator_slot_count=lambda key: 12)
    assert slot_directory.creator_slot_cap_refusal(state, "conductor-1") is not None
    _invalidate_config_cache()


#: Every memory-only cap a stored value can hold back (``lifted_unless_set``).
_STORED_CAPS = ((limits_off.SESSIONS_PER_CREATOR, "session.max_per_creator"),)
#: The spawn floor yields to a value too, judged on the floor the gate prices from.
_FLOOR_KEY = "agent.spawn_min_memory_gb"


def _floor_lifted(floor_gb: float | None = None) -> bool:
    """Whether the spawn gate lifts its floor: *floor_gb*, else the loaded config's."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.subagent_manager.admission import gate_execution

    if floor_gb is None:
        floor_gb = KiroCrewConfig.load().agent.spawn_min_memory_gb
    return gate_execution.floor_lifted(None, floor_gb)  # type: ignore[arg-type]


def test_the_spawn_floor_lifts_only_at_its_shipped_default(monkeypatch):
    """The gate prices the floor from ``KiroCrewConfig.load()`` and the lift is judged
    on that same number: a floor set wherever the gate reads it (a patched load, a
    ``config.local.json``) is the owner's and keeps the floor. An unreadable config
    (``None``) keeps it too, and so do a backend that does not share and the switch
    off."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
    from kiro_crew.subagent_manager.admission import gate_execution

    default = KiroCrewConfig().agent.spawn_min_memory_gb
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    monkeypatch.setattr(limits_off, "_stored", lambda dotted_key: False)
    assert _floor_lifted(default) is True
    assert _floor_lifted(default + 2.0) is False
    assert _floor_lifted(default / 2) is False
    assert gate_execution.floor_lifted(None, None) is False  # type: ignore[arg-type]
    monkeypatch.setattr(limits_off, "_shares", lambda: False)
    assert _floor_lifted(default) is False
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    assert _floor_lifted(default) is False


def _write_home(monkeypatch, tmp_path, body):
    import json

    from kiro_crew.config.loader import _invalidate_config_cache

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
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
        assert _floor_lifted(), _FLOOR_KEY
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
        assert not _floor_lifted(), _FLOOR_KEY
        # The one switch back to main keeps the caps at the default too.
        _write_home(monkeypatch, tmp_path, _full_default_set())
        monkeypatch.setattr(limits_off, "_shares", lambda: False)
        for name, key in _STORED_CAPS:
            assert not limits_off.lifted_unless_set(name, key), key
        assert not _floor_lifted(), _FLOOR_KEY
    finally:
        _invalidate_config_cache()


def _main_config() -> dict:
    """What main (MAIN_BASE) stores in a new home's config.json, the keys that decide a
    cap or whether chats share an engine."""
    return {
        "agent": {
            "chat_runtime_sharing_harnesses": {
                "claude": False,
                "codex": False,
                "deepseek": False,
                "goose": False,
                "kas": True,
            },
            "chat_runtime_sharing_max_sessions": 10,
            "spawn_min_memory_gb": 2.0,
        },
        "session": {"max_per_creator": 50},
        "dashboard": {"feature_previews": {}},
    }


#: Caps whose default this branch changed, read as a number on a shared engine.
_NUMBER_CAPS = ("agent.chat_runtime_sharing_max_sessions",)


def _dig(doc: dict, dotted_key: str) -> object:
    node: object = doc
    for part in dotted_key.split("."):
        assert isinstance(node, dict) and part in node, dotted_key
        node = node[part]
    return node


def test_every_stored_cap_key_is_in_the_table():
    """Each key a lifted cap reads through ``lifted_unless_set`` is covered here. The
    spawn floor is not one: the gate judges the floor it prices from
    (``gate_execution.floor_lifted``)."""
    import re

    src = Path(limits_off.__file__).parent
    found = set()
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"lifted_unless_set\(\s*limits_off\.(\w+),\s*(\"[^\"]+\"|\w+)", text):
            found.add(m.group(1))
    assert found == {"SESSIONS_PER_CREATOR"}, found
    assert {name for name, _ in _STORED_CAPS} == {limits_off.SESSIONS_PER_CREATOR}


def test_mains_default_is_one_of_each_caps_shipped_defaults():
    """A later default change cannot reopen the ``creator_slot_cap_reached`` refusal of
    the next test: main's stored value is today's default or the old default of a row
    that retires it once (``config.superseded_defaults``)."""

    from kiro_crew.config import superseded_defaults as SD
    from kiro_crew.config.loader import KiroCrewConfig

    main = _main_config()
    cfg = KiroCrewConfig()
    rows = {e.dotted_key: e for e in SD.SUPERSEDED_DEFAULTS if e.auto_adopt}
    for key in [k for _, k in _STORED_CAPS] + [_FLOOR_KEY] + list(_NUMBER_CAPS):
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

    from kiro_crew.acp.chat_runtime_sharing_fabric import chat_runtime_cap
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
    from kiro_crew.config.sections_defaults import FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS

    main = _main_config()
    assert _dig(main, "session.max_per_creator") == 50
    _write_home(monkeypatch, tmp_path, main)
    try:
        cfg = KiroCrewConfig.load()
        for name, key in _STORED_CAPS:
            assert limits_off.lifted_unless_set(name, key), key
        assert _floor_lifted(cfg.agent.spawn_min_memory_gb), _FLOOR_KEY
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


def _first_start(monkeypatch, tmp_path, agent: dict, local: dict | None = None):
    """Main's home with *agent* merged into its agent section (and *local* as
    ``config.local.json``), loaded once with the real sharing decision: the stored
    config afterwards and the config."""
    import json

    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    real_shares = limits_off._shares
    main = _main_config()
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
        # Main's loader reads a stored "kiro", an unknown pick and a malformed one as
        # KAS (``config.loader_builders``, the floor), so each such home's chats share.
        ({"acp_backend": "kiro"}, None, True),
        ({"acp_backend": "no-such-harness"}, None, True),
        ({"acp_backend": "claude"}, None, False),
        (
            {"acp_backend": "codex", "chat_runtime_sharing_harnesses": {"codex": True}},
            None,
            False,
        ),
        (_OFF, None, False),
        ({"acp_backend": []}, None, True),
        ({"acp_backend": {}}, None, True),
        ({"acp_backend": 5}, None, True),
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

    from kiro_crew.acp.chat_runtime_sharing_fabric import chat_runtime_cap
    from kiro_crew.config.loader import _invalidate_config_cache

    main = _main_config()
    main["session"]["max_per_creator"] = 51
    main["agent"]["spawn_min_memory_gb"] = 3.5
    main["agent"]["chat_runtime_sharing_max_sessions"] = 12
    _write_home(monkeypatch, tmp_path, main)
    try:
        for name, key in _STORED_CAPS:
            assert not limits_off.lifted_unless_set(name, key), key
        assert not _floor_lifted(), _FLOOR_KEY
        assert chat_runtime_cap(sharing_enabled=True, configured=12) == 12
    finally:
        _invalidate_config_cache()


def test_an_owner_number_is_read_from_the_live_snapshot_not_the_file(monkeypatch):
    """With the runtime fabric on, whether the owner stored a number comes from the
    live watcher's snapshot: the seat check, the create caps (``creator_slot_cap_refusal``),
    the per-engine session cap (``chat_runtime_cap``) and the memory floor run on the
    gateway loop and read no config file there. A live edit is seen at the next
    snapshot the watcher publishes. The floor's lift reads no file at all: it judges
    the floor the gate priced from, here the snapshot's."""
    import dataclasses

    from kiro_crew.config import live, loader_pipeline
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections_defaults import FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS
    from kiro_crew.dashboard.state_parts import slot_directory

    reads: list[str] = []

    def no_read():
        reads.append("read_config_document")
        raise AssertionError("config file read")

    monkeypatch.setattr(loader_pipeline, "read_config_document", no_read)
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    base = KiroCrewConfig()
    state = SimpleNamespace(creator_slot_count=lambda key: 10**6)

    def answers() -> tuple:
        floor = live.snapshot().agent.spawn_min_memory_gb  # type: ignore[union-attr]
        return (
            [limits_off.lifted_unless_set(name, key) for name, key in _STORED_CAPS]
            + [_floor_lifted(floor)],
            slot_directory.creator_slot_cap_refusal(state, "conductor-1") is None,
            chat_runtime_cap(
                sharing_enabled=True, configured=base.agent.chat_runtime_sharing_max_sessions
            ),
        )

    live.watch().prime(base)
    lifted = answers()
    edited = dataclasses.replace(
        base,
        session=dataclasses.replace(base.session, max_per_creator=12),
        agent=dataclasses.replace(
            base.agent, spawn_min_memory_gb=base.agent.spawn_min_memory_gb + 1.5
        ),
    )
    live.watch().prime(edited)
    kept = answers()
    assert reads == []
    assert lifted == ([True, True], True, FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS)
    assert kept[:2] == ([False, False], False)
