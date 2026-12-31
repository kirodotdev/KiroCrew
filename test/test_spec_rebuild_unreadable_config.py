from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from agent_helpers import _pinned_kiro_cli_version  # noqa: F401
from aiohttp import web
from mcp_merge_helpers import DEFAULT_MANAGED_MCPS, bundled_defaults

from conftest import requires_symlinks
from kiro_crew import agent, mcp_discovery
from kiro_crew.config import live, loosening_provenance
from kiro_crew.config.loader import KiroCrewConfig, config_path
from kiro_crew.dashboard.server import _register_config_watch

# Case 1: agent.json cannot be read during a rebuild (run as a non-root user).
_MODEL, _RESOURCE = "team-model-from-agent-json", "file:///opt/team/steering.md"
_OVERRIDES = json.dumps({"model": _MODEL, "resources": [_RESOURCE]})


def _with_overrides(agents_dir: Path) -> set[tuple[str, str]]:
    found = set()
    for path in agents_dir.glob("kirocrew*.json"):
        spec = json.loads(path.read_text(encoding="utf-8"))
        if spec.get("model") == _MODEL:
            found.add((path.name, "model"))
        if _RESOURCE in (spec.get("resources") or []):
            found.add((path.name, "resources"))
    return found


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes")
@pytest.mark.parametrize(
    "damage", [None, "mode-000", "torn"], ids=["control", "agent-json-mode-000", "agent-json-torn"]
)
def test_an_unreadable_agent_json_does_not_erase_its_overrides(tmp_path, held_flag, damage):
    cfg_dir = bundled_defaults(tmp_path)
    (tmp_path / "kiro_agents").mkdir()
    crew_config = tmp_path / "mc_config.json"
    crew_config.write_text(json.dumps({"agent": {"kiro_hooks_autoimport": False}}))
    home = tmp_path / "kirocrew_home"
    home.mkdir()
    overrides = home / "agent.json"
    overrides.write_text(_OVERRIDES, encoding="utf-8")
    with ExitStack() as stack:
        for each in (
            patch.multiple(
                "kiro_crew.agent",
                KIRO_AGENTS_DIR=tmp_path / "kiro_agents",
                _BUNDLED_CFG_DIR=cfg_dir,
                _KIROCREW_BIN="/usr/bin/kirocrew",
                _MANAGED_MCP_SERVERS=DEFAULT_MANAGED_MCPS,
                _KIRO_MCP_JSON=tmp_path / "fake_kiro_mcp.json",
                _CC_MCP_JSON=tmp_path / "fake_cc_mcp.json",
            ),
            patch("kiro_crew.agent._user_dir", lambda: home),
            patch("kiro_crew.agent._prompt_path", return_value=cfg_dir / "prompt.md"),
            patch("kiro_crew.agent._shipped_defaults", return_value=cfg_dir / "defaults.json"),
            patch("kiro_crew.agent._project_dir", return_value=None),
            patch("kiro_crew.agent._all_skill_paths", return_value=[]),
            patch("kiro_crew.agent.shutil.which", side_effect=lambda c, **kw: c),
            patch("kiro_crew.agent._mc_config_path", return_value=crew_config),
        ):
            stack.enter_context(each)
        agents_dir = held_flag.kiro_agents_dir_path()
        held_flag.rebuild_agent_config()
        held_flag.rebuild_agent_config()
        before = _with_overrides(agents_dir)
        assert len(before) >= 8

        if damage == "mode-000":
            overrides.chmod(0)
        elif damage == "torn":
            overrides.write_text(_OVERRIDES[:-1], encoding="utf-8")  # saved halfway
        try:
            held_flag.rebuild_agent_config()  # the rebuild at gateway start
        except held_flag.CrewConfigUnreadable:
            pass  # refusing to rebuild is fine; erasing is not
        assert before == _with_overrides(agents_dir)
        overrides.chmod(0o644)
        overrides.write_text(_OVERRIDES, encoding="utf-8")

        # Readable again; everything that could repair the specs runs.
        held_flag.ensure_agent_materialized("kirocrew")
        held_flag.retry_held_conductor_specs()
        lost = sorted(before - _with_overrides(agents_dir))
    assert lost == [], f"{len(lost)} overrides erased: {lost}"


# Case 2: config.json briefly does not parse (a lost comma) when a rebuild runs.
_CHAT, _SMALL, _EXTRACT = "chat-model-large", "chat-model-small", "extract-model"
_PINS = {"kirocrew-heartbeat": _SMALL, "kirocrew-knowledge": _EXTRACT}
_WHOLE = json.dumps(
    {
        "agent": {"model": _CHAT, "role_models": {"background": _SMALL}},
        "knowledge": {"extraction_model": _EXTRACT},
    },
    indent=2,
)
_TORN = _WHOLE.replace(f'"model": "{_CHAT}",', f'"model": "{_CHAT}"', 1)


def _spec_models() -> dict[str, str]:
    folder = agent.kiro_agents_dir_path()
    return {n: json.loads((folder / f"{n}.json").read_text("utf-8"))["model"] for n in _PINS}


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [_WHOLE, _TORN], ids=["control", "torn-config-json"])
async def test_a_rebuild_while_config_json_is_torn_keeps_the_pins(tmp_path, monkeypatch, text):
    # Hosts without the sandbox's endorsed copy (macOS, Windows, Linux without
    # user namespaces) read config.json straight from disk.
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", tmp_path / "agents")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(_WHOLE, encoding="utf-8")
    live.reset_for_tests()
    boot = KiroCrewConfig.load()
    agent.rebuild_agent_config()
    agent.rebuild_agent_config()
    state = types.SimpleNamespace(
        workflow_service=None,
        channel_manager=None,
        set_dynamic_cards_enabled=MagicMock(),
        push_refresh=MagicMock(),
        notify=MagicMock(),
        sessions=MagicMock(),
        _slots={},
        _agent_folder_signatures={},
        _background_tasks=set(),
    )
    _register_config_watch(web.Application(), state, boot)
    watch = live.watch()
    watch.tear_reporter = None
    watch.prime(boot, watch._current_fingerprint())
    assert _spec_models() == _PINS
    try:
        config_path().write_text(text, encoding="utf-8")
        await watch.refresh_now()
        # The live settings keep the saved pins while the file is torn...
        assert live.snapshot().agent.resolve_model("background") == _SMALL
        try:
            await asyncio.to_thread(mcp_discovery.sync_discovered_servers)  # any spec rebuild
        except agent.CrewConfigUnreadable:
            pass  # refusing to rebuild is fine; writing "auto" over the pins is not
        # ...and so should the specs the rebuild writes.
        assert _spec_models() == _PINS
    finally:
        live.reset_for_tests()


def test_the_model_readers_keep_the_pins_in_force_while_config_json_is_torn(monkeypatch):
    # The readers a spec's model is taken from read the settings in force, so a
    # spec written during the tear by any path still carries the saved pins.
    from kiro_crew.agent_materialization.service_agents import knowledge_agent_model

    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(_WHOLE, encoding="utf-8")
    live.reset_for_tests()
    try:
        live.watch().prime(KiroCrewConfig.load())
        config_path().write_text(_TORN, encoding="utf-8")
        assert agent._background_agent_model() == _SMALL
        assert knowledge_agent_model() == _EXTRACT
    finally:
        live.reset_for_tests()


def _chat_models() -> set[str]:
    folder = agent.kiro_agents_dir_path()
    names = ("kirocrew-guest", "kirocrew-dashboard-manager")
    return {json.loads((folder / f"{n}.json").read_text("utf-8"))["model"] for n in names}


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes")
@pytest.mark.parametrize("damage", ["torn", "mode-000"])
def test_a_process_started_on_a_torn_config_json_keeps_the_pins(tmp_path, monkeypatch, damage):
    # No earlier settings to keep: the specs on disk carry the only copy of the pins.
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", tmp_path / "agents")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(_WHOLE, encoding="utf-8")
    live.reset_for_tests()
    try:
        agent.rebuild_agent_config()
        assert _spec_models() == _PINS
        assert _chat_models() == {_CHAT}
        if damage == "torn":
            config_path().write_text(_TORN, encoding="utf-8")
        else:
            config_path().chmod(0)
        live.reset_for_tests()
        try:
            agent.rebuild_agent_config()
        except agent.CrewConfigUnreadable:
            pass
        finally:
            config_path().chmod(0o600)
        assert _spec_models() == _PINS
        assert _chat_models() == {_CHAT}
    finally:
        live.reset_for_tests()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
@pytest.mark.timeout(20)
def test_an_agent_json_that_is_not_a_plain_file_holds_the_build(tmp_path):
    fifo = tmp_path / "agent.json"
    os.mkfifo(fifo)
    with pytest.raises(agent.CrewConfigUnreadable):
        agent._load_crew_config(fifo)


@requires_symlinks
def test_an_agent_json_link_whose_target_is_gone_holds_the_build(tmp_path):
    link = tmp_path / "agent.json"
    link.symlink_to(tmp_path / "unmounted" / "agent.json")
    with pytest.raises(agent.CrewConfigUnreadable):
        agent._load_crew_config(link)


@requires_symlinks
def test_an_agent_json_link_into_a_folder_it_cannot_enter_holds_the_build(tmp_path):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root ignores modes")
    locked = tmp_path / "locked"
    locked.mkdir()
    link = tmp_path / "agent.json"
    link.symlink_to(locked / "agent.json")
    locked.chmod(0)
    try:
        with pytest.raises(agent.CrewConfigUnreadable):
            agent._load_crew_config(link)
    finally:
        locked.chmod(0o700)


@requires_symlinks
def test_an_overlay_link_whose_target_is_gone_follows_the_settings_in_force(monkeypatch):
    # The watcher adopts such a load, so a model changed meanwhile must reach the specs.
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    from kiro_crew.config.loader_locations import config_local_path

    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(_WHOLE, encoding="utf-8")
    live.reset_for_tests()
    try:
        config_local_path().symlink_to(config_path().parent / "unmounted" / "config.local.json")
        assert not agent._config_settings_unknown()
    finally:
        config_local_path().unlink(missing_ok=True)
        live.reset_for_tests()


@pytest.mark.parametrize(
    "text", ["[" * 100000, '{"n": ' + "9" * 5000 + "}"], ids=["deep", "digits"]
)
def test_json_the_decoder_refuses_by_its_limits_holds_the_build(tmp_path, text):
    # The interpreter's default digit limit, whatever ``PYTHONINTMAXSTRDIGITS`` says.
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4_300)
    try:
        path = tmp_path / "agent.json"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(agent.CrewConfigUnreadable):
            agent._load_crew_config(path)
    finally:
        sys.set_int_max_str_digits(previous)


@pytest.mark.parametrize("damage", ["", '{"model": "x",}'], ids=["empty", "trailing-comma"])
def test_a_torn_agent_json_does_not_hold_a_healthy_specs_refresh(
    held_flag, tmp_path, damage, monkeypatch
):
    # The refresh of a spec that parses never reads agent.json, so a torn agent.json
    # must not keep a managed server's command at a venv that is gone.
    from agent_helpers import _run_install

    cfg_dir = bundled_defaults(tmp_path)
    spec = tmp_path / "kiro_agents" / "kirocrew.json"
    spec.parent.mkdir()
    stale = {"command": "/old/venv/bin/kirocrew", "args": ["mcp-core"]}
    spec.write_text(
        json.dumps(
            {"name": "kirocrew", "description": "mine", "mcpServers": {"kirocrew-core": stale}}
        )
    )
    home = tmp_path / "kirocrew_home"
    home.mkdir()
    (home / "agent.json").write_text(damage, encoding="utf-8")

    refiltered = []
    refilter = agent._refilter_kept_owned_specs
    monkeypatch.setattr(
        agent, "_refilter_kept_owned_specs", lambda **kw: refiltered.append(1) or refilter(**kw)
    )

    _run_install(tmp_path, cfg_dir)

    rebuilt = json.loads(spec.read_text(encoding="utf-8"))
    assert rebuilt["description"] == "mine"
    # The specs built from agent.json were kept; their grants still owe the ceiling.
    assert refiltered
    assert rebuilt["mcpServers"]["kirocrew-core"]["command"] == "/usr/bin/kirocrew"


@pytest.mark.parametrize("spec_text", ["{not json", '{"name": "kirocrew", "mcpServers": null}'])
def test_a_torn_agent_json_still_holds_a_rebuild_from_defaults(held_flag, tmp_path, spec_text):
    # A spec the refresh cannot use is rebuilt from agent.json: that still holds.
    from agent_helpers import _run_install

    cfg_dir = bundled_defaults(tmp_path)
    spec = tmp_path / "kiro_agents" / "kirocrew.json"
    spec.parent.mkdir()
    spec.write_text(spec_text, encoding="utf-8")
    home = tmp_path / "kirocrew_home"
    home.mkdir()
    (home / "agent.json").write_text("", encoding="utf-8")

    with pytest.raises(agent.CrewConfigUnreadable):
        _run_install(tmp_path, cfg_dir)
    assert spec.read_text(encoding="utf-8") == spec_text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes")
def test_a_torn_agent_json_beside_an_unreadable_spec_still_refilters_the_kept_specs(
    held_flag, tmp_path, monkeypatch
):
    # The main spec's read fails first, so the skip sees no unreadable config; the
    # specs built from the torn agent.json were kept and still owe the ceiling.
    from agent_helpers import _run_install

    cfg_dir = bundled_defaults(tmp_path)
    spec = tmp_path / "kiro_agents" / "kirocrew.json"
    spec.parent.mkdir()
    spec.write_text(json.dumps({"name": "kirocrew", "mcpServers": {}}))
    spec.chmod(0)
    home = tmp_path / "kirocrew_home"
    home.mkdir()
    (home / "agent.json").write_text("", encoding="utf-8")
    refiltered = []
    refilter = agent._refilter_kept_owned_specs
    monkeypatch.setattr(
        agent, "_refilter_kept_owned_specs", lambda **kw: refiltered.append(1) or refilter(**kw)
    )
    try:
        _run_install(tmp_path, cfg_dir)
    except agent.CrewConfigUnreadable:
        pass  # the rebuild fails, as before; the kept grants are still narrowed
    finally:
        spec.chmod(0o600)
    assert refiltered


def test_a_save_landing_between_two_installers_still_refilters_the_kept_specs(
    held_flag, tmp_path, monkeypatch
):
    # The research install reads agent.json mid-save and keeps its spec; the save
    # finishes before the dashboard-author install reads it, so that one succeeds.
    from agent_helpers import _run_install

    cfg_dir = bundled_defaults(tmp_path)

    def torn_mid_save():
        raise agent.CrewConfigUnreadable(tmp_path / "kirocrew_home" / "agent.json")

    monkeypatch.setattr(agent.service_agents, "_install_research_agent", torn_mid_save)
    refiltered = []
    refilter = agent._refilter_kept_owned_specs
    monkeypatch.setattr(
        agent, "_refilter_kept_owned_specs", lambda **kw: refiltered.append(1) or refilter(**kw)
    )

    _run_install(tmp_path, cfg_dir)

    assert refiltered


def test_a_worker_install_on_a_half_saved_agent_json_is_held_and_refiltered(
    held_flag, tmp_path, monkeypatch
):
    # The save starts after the dashboard-author install read agent.json whole.
    from agent_helpers import _run_install

    cfg_dir = bundled_defaults(tmp_path)

    def torn_mid_save():
        raise agent.CrewConfigUnreadable(tmp_path / "kirocrew_home" / "agent.json")

    monkeypatch.setattr(agent.worker_agent, "_install_worker_agent", torn_mid_save)
    monkeypatch.setattr(agent, "_conductor_installers_held", False)
    refiltered = []
    refilter = agent._refilter_kept_owned_specs
    monkeypatch.setattr(
        agent, "_refilter_kept_owned_specs", lambda **kw: refiltered.append(1) or refilter(**kw)
    )

    _run_install(tmp_path, cfg_dir)

    assert refiltered
    assert held_flag._conductor_spec_held


def test_a_torn_agent_json_refilters_the_kept_mate_specs(held_flag, tmp_path, monkeypatch):
    # The mate installers are built from agent.json and keep their specs, which live
    # in the mate specs folder; their grants still owe the ceiling.
    from agent_helpers import _run_install

    from kiro_crew.agent_files import MATE_WORKER_AGENT_FILENAME
    from kiro_crew.config import paths

    mates = tmp_path / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths, "_mate_agents_dir_override", lambda: mates)
    kept = mates / MATE_WORKER_AGENT_FILENAME
    kept.write_text(
        json.dumps({"name": "kirocrew-mate-worker", "allowedTools": ["@revoked/tool", "fs_read"]})
    )
    cfg_dir = bundled_defaults(tmp_path)
    spec = tmp_path / "kiro_agents" / "kirocrew.json"
    spec.parent.mkdir()
    spec.write_text(json.dumps({"name": "kirocrew", "mcpServers": {}}))
    home = tmp_path / "kirocrew_home"
    home.mkdir()
    (home / "agent.json").write_text("", encoding="utf-8")
    passes = agent.fork_refresh._apply_governance_passes

    def ceiling_revokes(config, *, source):
        passes(config, source=source)
        tools = config.get("allowedTools") or []
        config["allowedTools"] = [t for t in tools if t != "@revoked/tool"]

    monkeypatch.setattr(agent.fork_refresh, "_apply_governance_passes", ceiling_revokes)

    _run_install(tmp_path, cfg_dir)

    assert "@revoked/tool" not in json.loads(kept.read_text())["allowedTools"]


def test_a_mate_specs_folder_that_cannot_be_searched_does_not_stop_the_pass(tmp_path, monkeypatch):
    # The other repairs after the re-filter still run; the pass reports the hold.
    real = os.stat

    def refuse(path, *a, **k):
        if str(path) == str(tmp_path):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **k)

    monkeypatch.setattr(os, "stat", refuse)
    assert (
        agent._refilter_kept_specs(("x.json",), source="t", reason="r", directory=tmp_path) is False
    )


def _spec_writer_env(tmp_path, monkeypatch):
    from kiro_crew.agent_materialization import auto_approve
    from kiro_crew.apps import bridges_mcp_config

    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path)
    monkeypatch.setattr(bridges_mcp_config, "_mcp_json_path", lambda: tmp_path / "kirocrew.json")
    monkeypatch.setattr(auto_approve, "govern_spec", lambda config, **kwargs: None)
    return auto_approve


def _record_spec_writer_locks(monkeypatch, auto_approve, events):
    import contextlib

    from kiro_crew.apps import bridges

    @contextlib.contextmanager
    def agents_lock(agents_dir):
        events.append("agents")
        yield
        events.append("/agents")

    @contextlib.contextmanager
    def mcp_lock(**kwargs):
        events.append("mcp")
        yield
        events.append("/mcp")

    monkeypatch.setattr(agent, "agents_spec_lock", agents_lock)
    monkeypatch.setattr(bridges, "_mcp_lock", mcp_lock)
    monkeypatch.setattr(agent, "_atomic_json_write", lambda path, config: events.append("write"))


def test_an_installers_write_runs_under_the_locks_the_refilter_takes(tmp_path, monkeypatch):
    # The re-filter reads, filters and writes under the same two locks, so no
    # installer's write lands between its read and its write.
    auto_approve = _spec_writer_env(tmp_path, monkeypatch)
    events = []
    _record_spec_writer_locks(monkeypatch, auto_approve, events)

    auto_approve.write_governed_spec(tmp_path / "kirocrew-team-lead.json", {}, source="t")

    assert events == ["agents", "mcp", "write", "/mcp", "/agents"]


def test_an_installer_reads_the_ceiling_under_the_locks_too(tmp_path, monkeypatch):
    # A ceiling read before the locks could restore a grant a re-filter just removed.
    auto_approve = _spec_writer_env(tmp_path, monkeypatch)
    events = []
    _record_spec_writer_locks(monkeypatch, auto_approve, events)
    monkeypatch.setattr(
        auto_approve, "govern_spec", lambda config, **kwargs: events.append("govern")
    )

    auto_approve.write_governed_spec(tmp_path / "kirocrew-team-lead.json", {}, source="t")

    assert events == ["agents", "mcp", "govern", "write", "/mcp", "/agents"]


def test_one_lock_refusal_ends_the_pass(tmp_path, monkeypatch):
    # A stuck lock is waited out once, not once for every kept spec.
    import contextlib

    from kiro_crew.agent_materialization import auto_approve

    for name in ("a.json", "b.json", "c.json"):
        (tmp_path / name).write_text("{}")
    tries = []

    @contextlib.contextmanager
    def refused():
        tries.append(1)
        raise OSError(11, "lock still held")
        yield  # pragma: no cover

    monkeypatch.setattr(auto_approve, "spec_writer_locks", refused)
    assert (
        agent._refilter_kept_specs(
            ("a.json", "b.json", "c.json"), source="t", reason="r", directory=tmp_path
        )
        is False
    )
    assert tries == [1]


def test_a_kept_spec_that_cannot_be_looked_up_holds_the_pass(tmp_path, monkeypatch):
    # A permission error on the spec is not "no spec": the pass reports a hold.
    real = os.lstat

    def refuse(path, *a, **k):
        if str(path).endswith("kept.json"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **k)

    monkeypatch.setattr(os, "lstat", refuse)
    assert (
        agent._refilter_kept_specs(("kept.json",), source="t", reason="r", directory=tmp_path)
        is False
    )


def test_a_held_installer_names_its_own_reason(held_flag, tmp_path, monkeypatch):
    # The pass after a held install says why the spec was kept, not "unreadable config".
    from agent_helpers import _run_install

    cfg_dir = bundled_defaults(tmp_path)

    def torn_mid_save():
        raise agent.CrewConfigUnreadable(tmp_path / "kirocrew_home" / "agent.json")

    monkeypatch.setattr(agent.service_agents, "_install_research_agent", torn_mid_save)
    reasons = []
    refilter = agent._refilter_kept_owned_specs

    def record(reason="the crew config could not be read, so it was not rebuilt"):
        reasons.append(reason)
        return refilter(reason=reason)

    monkeypatch.setattr(agent, "_refilter_kept_owned_specs", record)

    _run_install(tmp_path, cfg_dir)

    assert reasons == ["an installer kept it, so it was not rebuilt"]


def test_a_governed_write_inside_an_installers_locks_does_not_wait_on_itself(tmp_path, monkeypatch):
    # The worker holds both writer locks, the conductor installers the agent-spec lock
    # alone, around their governed write.
    import threading

    auto_approve = _spec_writer_env(tmp_path, monkeypatch)
    done = []

    def installers():
        with auto_approve.spec_writer_locks():
            auto_approve.write_governed_spec(tmp_path / "w.json", {}, source="worker")
        with agent.agents_spec_lock(tmp_path):
            auto_approve.write_governed_spec(tmp_path / "c.json", {}, source="conductor")
        done.append(True)

    worker = threading.Thread(target=installers, daemon=True)
    worker.start()
    worker.join(20)

    assert done == [True]
