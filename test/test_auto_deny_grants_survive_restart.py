"""A gateway restart keeps a denied server's other tools granted before the probe.

``hooks.auto_deny_tools: ["@playwright/browser_tabs"]`` withholds the whole
``@playwright`` grant, and the spec holds one exact grant per tool the probe cache
lists. The cache is in memory, so the rebuild at boot found no list and wrote the
spec with no playwright grant: every chat started while the server was still
starting asked for approval on each ``browser_navigate`` call, on both backends,
also on the first restart after the rule was added. The last successful probe's
tool names now outlive the restart (``mcp_tool_names_store``), and the user-server
sync grants from them, each judged again, while the denied tool stays refused.
"""

from __future__ import annotations

import json

import pytest
from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge
from windows_sim import read_sharing_violation, read_text_sharing_violation

from kiro_crew import mcp_discovery_probe_state as probe_state
from kiro_crew.mcp_discovery_server_info import McpServerInfo
from kiro_crew.platform import governance, operator_deny_grants

_DENY = ["@playwright/browser_tabs"]
_TOOLS = ["browser_tabs", "browser_navigate", "browser_click"]
_KEPT = ["@playwright/browser_navigate", "@playwright/browser_click"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A Crew home, no cached probe for the server, and helpers to drive them."""
    from kiro_crew.config import live

    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(live, "snapshot", lambda: None)
    probe_state._probe_cache.pop("playwright", None)
    binary = tmp_path / "playwright-mcp"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    cfg_dir = bundled_defaults(tmp_path)

    class World:
        entry = {"command": str(binary)}

        @staticmethod
        def hooks(hooks: dict) -> None:
            (home / "config.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")

        @staticmethod
        def probe(status: str = "ok", tools: list[str] | None = None) -> None:
            server = McpServerInfo(name="playwright", command=str(binary))
            server.status = status
            server.tools = list(_TOOLS if tools is None else tools)
            probe_state._cache_probe(server)

        @staticmethod
        def restart() -> None:
            probe_state._probe_cache.pop("playwright", None)

        @staticmethod
        def rebuild() -> list[str]:
            spec = run_install_mcp_merge(
                tmp_path, cfg_dir, cc_servers={}, kiro_servers={"playwright": World.entry}
            )
            return [t for t in spec.get("allowedTools", []) if "playwright" in t]

    World.hooks({})
    yield World
    World.restart()


def test_the_first_restart_after_adding_a_deny_keeps_the_other_tools(world) -> None:
    world.probe()
    assert world.rebuild() == ["@playwright"]

    world.hooks({"auto_deny_tools": _DENY})
    world.restart()
    assert world.rebuild() == _KEPT
    assert not governance.may_skip_gate_now("@playwright/browser_tabs")
    # Rebuilt from the real list once the probe answers again.
    assert "playwright" in operator_deny_grants._UNLISTED


def test_a_tool_a_new_deny_names_gets_no_grant(world) -> None:
    world.probe()
    world.hooks({"auto_deny_tools": [*_DENY, "browser_click"]})
    world.restart()
    assert world.rebuild() == ["@playwright/browser_navigate"]


def test_a_server_never_probed_still_gets_no_grant(world) -> None:
    world.hooks({"auto_deny_tools": _DENY})
    assert world.rebuild() == []


def test_a_failed_probe_keeps_the_last_good_list(world) -> None:
    world.probe()
    world.restart()
    world.probe(status="error", tools=[])
    world.hooks({"auto_deny_tools": _DENY})
    world.restart()
    assert world.rebuild() == _KEPT


def test_a_server_the_ceiling_withholds_gets_no_grant(world, monkeypatch) -> None:
    world.probe()
    world.hooks({"auto_deny_tools": _DENY})
    world.restart()
    monkeypatch.setattr(governance, "_policy_may_skip_gate_now", lambda ref: False)
    assert world.rebuild() == []


def test_a_mount_only_server_gets_no_grant(world, tmp_path, monkeypatch) -> None:
    from kiro_crew import template_mcp_additions as tma

    world.probe()
    world.hooks({"auto_deny_tools": _DENY})
    world.restart()
    monkeypatch.setattr(tma, "config_dir", lambda: tmp_path / "record_home")
    tma.add_addition(
        "kirocrew",
        "playwright",
        world.entry,
        approved_by="owner",
        card_id="card-1",
        mount_only=True,
    )
    assert world.rebuild() == []


def test_a_spec_s_own_server_grant_does_not_read_the_store(world) -> None:
    """A server whose whole grant only the spec itself holds keeps its documented
    limit: only the user-server sync reads the names."""
    from kiro_crew.agent_materialization.auto_approve import final_ceiling_pass

    world.probe()
    world.hooks({"auto_deny_tools": _DENY})
    world.restart()
    config = {"tools": ["@playwright"], "allowedTools": ["@playwright"]}
    final_ceiling_pass(config)
    assert config["allowedTools"] == []


def test_the_store_reads_a_damaged_file_as_empty(world) -> None:
    from kiro_crew import mcp_tool_names_store as store

    store.store_path().write_text("{not json", encoding="utf-8")
    assert store.remembered_tool_names("playwright") == []
    store.store_path().write_text(
        json.dumps({"servers": {"playwright": ["ok", 7, "", "x" * 129], "bad": "x"}}),
        encoding="utf-8",
    )
    assert store.remembered_tool_names("playwright") == ["ok"]
    assert store.remembered_tool_names("bad") == []


def test_a_store_that_cannot_be_read_is_not_written_over(world, monkeypatch) -> None:
    from kiro_crew import atomic_write
    from kiro_crew import mcp_tool_names_store as store

    store.record_tool_names("a", ["t"])
    store.record_tool_names("b", ["u"])
    path = store.store_path()
    before = path.read_bytes()
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    # Held open by another program for longer than the read retry waits.
    with (
        read_sharing_violation(match=str(path), times=10_000),
        read_text_sharing_violation(match=str(path), times=10_000),
    ):
        store.record_tool_names("c", ["v"])
    assert path.read_bytes() == before
    # Once the hold ends, the list lands beside the other servers'.
    store.record_tool_names("c", ["v"])
    assert [store.remembered_tool_names(s) for s in "abc"] == [["t"], ["u"], ["v"]]


def test_the_store_keeps_the_newest_servers_within_its_bound(world, monkeypatch) -> None:
    from kiro_crew import mcp_tool_names_store as store

    monkeypatch.setattr(store, "_MAX_SERVERS", 2)
    for name in ("a", "b", "c"):
        store.record_tool_names(name, ["t"])
    assert store.remembered_tool_names("a") == []
    assert store.remembered_tool_names("c") == ["t"]


def test_a_server_name_past_the_name_bound_is_remembered_under_its_bounded_name(world) -> None:
    from kiro_crew import mcp_tool_names_store as store

    long_name = "s" * (store._NAME_MAX_CHARS + 20)
    store.record_tool_names(long_name, ["t"])
    assert store.remembered_tool_names(long_name) == ["t"]


def test_a_probe_on_an_event_loop_records_off_the_loop(world, monkeypatch) -> None:
    """A remote probe caches on the gateway loop; the store's I/O runs on a worker."""
    import asyncio
    import threading

    from kiro_crew import mcp_tool_names_store as store

    seen: list[tuple[object, object]] = []

    async def main() -> object:
        loop = asyncio.get_running_loop()
        done = asyncio.Event()

        def fake(server, tools, path=None):
            seen.append((threading.current_thread(), path))
            loop.call_soon_threadsafe(done.set)

        monkeypatch.setattr(store, "record_tool_names", fake)
        world.probe()
        # A ceiling that only names a hang: the worker sets the event within ms.
        await asyncio.wait_for(done.wait(), timeout=60)
        return threading.current_thread()

    loop_thread = asyncio.run(main())
    assert len(seen) == 1
    assert seen[0][0] is not loop_thread
    assert seen[0][1] == store.store_path()


def test_the_store_never_writes_past_what_it_reads(world, monkeypatch) -> None:
    from kiro_crew import mcp_tool_names_store as store

    monkeypatch.setattr(store, "_STORE_MAX_BYTES", 90)
    store.record_tool_names("a", ["t" * 40])
    store.record_tool_names("b", ["u" * 40])
    assert store.store_path().stat().st_size <= 90
    assert store.remembered_tool_names("b") == ["u" * 40]
    assert store.remembered_tool_names("a") == []
