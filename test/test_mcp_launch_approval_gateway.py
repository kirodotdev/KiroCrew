"""The gateway start runs the approval pass whose results gatewayd enforces at spawn.

A gateway start runs the rewrite and the target filter on one worker thread off
the event loop, persists the pass's launch state only after readiness is
signalled, rewrites with the inputs the toggle resolves with, and serves a warm
boot over unchanged approvals from the rewrite cache. Seeding a stub name routes
it without approving its launch, re-approving a running server keeps its
declared env forwarded at gatewayd's next cold spawn, and gatewayd's resolvable
target stems agree with the store's target-stem codec. A suite-wide guard checks
that every test module naming gatewayd's spawn, target-env or declared-env seams
sets ``ENFORCE_LAUNCH_APPROVAL`` or is listed as exempt.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import json
import os
import shlex
import sys
import threading
from pathlib import Path

import pytest
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    _approval_module,
    _approvals_for,
    _declare,
    _next_boot_rewrite,
    _pool_key,
    _rewrite,
    _targets_running,
    _toggle_on,
    _write_agent,
    toggle_home_fixture,
)
from source_corpus import repo_root, texts_with

from kiro_crew.mcp_gateway import rewriter

#: Opts this module out of the conftest fixture that approves every gatewayd launch.
ENFORCE_LAUNCH_APPROVAL = True


_GATEWAY_LAUNCH_FIXTURE_EXEMPTIONS = frozenset(
    {
        "test_adaptive_controller.py",
        "test_mcp_folder_scope.py",
        "test_mcp_gateway_cluster_fixes.py",
        "test_mcp_gateway_control_plane_repair.py",
        "test_mcp_gateway_shutdown_and_env.py",
        "test_mcp_gateway_spawn_gate.py",
        "test_mcp_gateway_stub_session_token.py",
        "test_mcp_gatewayd_coverage.py",
        "test_mcp_gatewayd_coverage_acquire_respawn.py",
        "test_runloop_integration.py",
    }
)


def test_gateway_spawn_and_env_tests_choose_launch_approval_fixture():
    def sensitive(name: str) -> bool:
        return "spawn" in name or name == "env_target_resolver" or name.startswith("_declared_env")

    words = (
        "mcp_gateway",
        "gatewayd",
        ["spawn", "declared_env", "env_target_resolver"],
    )
    offenders = []
    for path, text in texts_with(*words, under="test"):
        if path.parent != repo_root() / "test" or not path.name.startswith("test_"):
            continue
        tree = ast.parse(text)
        module_aliases = set()
        imported_symbols = set()
        enforced = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "kiro_crew.mcp_gateway":
                module_aliases.update(
                    alias.asname or alias.name for alias in node.names if alias.name == "gatewayd"
                )
            elif (
                isinstance(node, ast.ImportFrom) and node.module == "kiro_crew.mcp_gateway.gatewayd"
            ):
                imported_symbols.update(alias.name for alias in node.names if sensitive(alias.name))
            elif isinstance(node, ast.Assign):
                enforced = enforced or any(
                    isinstance(target, ast.Name)
                    and target.id == "ENFORCE_LAUNCH_APPROVAL"
                    and isinstance(node.value, ast.Constant)
                    and node.value.value is True
                    for target in node.targets
                )
        imported_symbols.update(
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in module_aliases
            and sensitive(node.attr)
        )
        if (
            imported_symbols
            and not enforced
            and path.name not in _GATEWAY_LAUNCH_FIXTURE_EXEMPTIONS
        ):
            offenders.append(path.name)
    assert offenders == []


def test_gatewayd_stems_share_the_approval_store_codec():
    mod = _approval_module()
    assert mod is not None
    codec = getattr(mod, "target_env_stem", None)
    assert codec is not None, "launch_approval must define the single target-stem codec"
    from kiro_crew.mcp_gateway import gatewayd

    env = {
        "KIROCREW_MCP_TARGET_SRV": "x",
        "MC_MCP_TARGET_OLD__abc": "x",
        "KIROCREW_MCP_TARGET_": "x",
        "OTHER": "x",
    }
    assert gatewayd.resolvable_target_stems(env) == ["OLD", "SRV"]
    assert [codec(k) for k in env] == ["SRV", "OLD", None, None]


def test_boot_persists_launch_state_only_after_process_readiness(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.slack import gateway as gw

    cfg = KiroCrewConfig()
    cfg.mcp_gateway.stub_servers = ["srv"]
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    order: list[str] = []

    async def _start() -> bool:
        order.append("bind")
        return True

    manager = MagicMock()
    manager.start = AsyncMock(side_effect=_start)

    def _save(_approvals) -> bool:
        order.append("persist")
        return True

    async def _run() -> None:
        await orch._init_mcp_gateway()
        assert order == ["bind"]
        persist = next(
            task
            for task in orch._background_tasks
            if task.get_name() == "mcp-launch-approval-persist"
        )
        orch._mcp_launch_approval_ready.set()
        # The persist task is released by the readiness event set above. The ceiling only names a hang.
        _done, pending = await asyncio.wait({persist}, timeout=30.0)
        assert not pending, "persist task did not finish after readiness was signalled"
        persist.result()

    with (
        patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
        patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
        patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
        patch("kiro_crew.slack.gateway.save_pass", side_effect=_save),
    ):
        asyncio.run(_run())

    assert order == ["bind", "persist"]


def test_gateway_rewrite_and_target_filter_share_a_maintenance_worker(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.slack import gateway as gw

    cfg = KiroCrewConfig()
    cfg.mcp_gateway.stub_servers = ["srv"]
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    manager = MagicMock()
    manager.start = AsyncMock(return_value=False)
    event_loop_thread = threading.get_ident()
    calls: list[tuple[str, int]] = []

    def _rewrite(**_kwargs):
        calls.append(("rewrite", threading.get_ident()))
        return None, {}

    def _filter(target_env, _approvals):
        calls.append(("filter", threading.get_ident()))
        return target_env, []

    with (
        patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
        patch("kiro_crew.slack.gateway.rewrite_agents", side_effect=_rewrite),
        patch("kiro_crew.slack.gateway.filter_target_env", side_effect=_filter),
        patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
    ):
        asyncio.run(orch._init_mcp_gateway())

    assert [name for name, _thread in calls] == ["rewrite", "filter"]
    assert calls[0][1] == calls[1][1]
    assert calls[0][1] != event_loop_thread


def test_gateway_start_derives_its_rewrite_inputs_off_the_loop(tmp_path):
    """The per-chat check behind the inputs reads every declaration: not on the loop."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mcp_gateway.launch_resolve import rewrite_kwargs
    from kiro_crew.slack import gateway as gw

    cfg = KiroCrewConfig()
    cfg.mcp_gateway.stub_servers = ["srv"]
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    manager = MagicMock()
    manager.start = AsyncMock(return_value=False)
    event_loop_thread = threading.get_ident()
    threads: list[int] = []

    def _inputs(*args):
        threads.append(threading.get_ident())
        return rewrite_kwargs(*args)

    with (
        patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
        patch("kiro_crew.slack.gateway.rewrite_kwargs", side_effect=_inputs),
        patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})),
        patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
    ):
        asyncio.run(orch._init_mcp_gateway())

    assert len(threads) == 1
    assert threads[0] != event_loop_thread


def test_the_toggle_resolves_with_the_inputs_the_gateway_start_rewrites_with(tmp_path):
    """One derivation of the rewrite inputs, or the click approves a different launch."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.slack import gateway as gw

    resolve = importlib.import_module("kiro_crew.mcp_gateway.launch_resolve")
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.stub_servers = ["srv"]
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    manager = MagicMock()
    manager.start = AsyncMock(return_value=False)
    with (
        patch("kiro_crew.slack.gateway.is_gateway_supported", return_value=True),
        patch("kiro_crew.slack.gateway.rewrite_agents", return_value=(None, {})) as rw,
        patch("kiro_crew.slack.gateway.GatewayManager", return_value=manager),
    ):
        asyncio.run(orch._init_mcp_gateway())

    called = {k: v for k, v in rw.call_args.kwargs.items() if k != "approvals"}
    assert called == resolve.rewrite_kwargs(cfg, frozenset({"srv"}))


def test_seeding_routes_the_name_without_approving_its_launch(tmp_path, toggle_home):
    from kiro_crew.mcp_gateway import verdict_cache as vc
    from kiro_crew.mcp_gateway.seed import SeedPlan, apply_seed

    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    assert apply_seed(SeedPlan(add_stub=("srv",)), {}, vc.VerdictCache(vc.cache_path(tmp_path)))

    target_env, approvals = _next_boot_rewrite(tmp_path, toggle_home)
    assert _targets_running(target_env, _APPROVED_CMD) == []
    assert approvals.refused == {"SRV": _approval_module().REFUSED_UNAPPROVED}
    assert _approval_module().load_approvals().approved == {}


def test_a_warm_boot_with_approvals_is_served_from_the_rewrite_cache(tmp_path):
    mod = _approval_module()
    assert mod is not None
    store = tmp_path / "approvals.json"
    approvals = _approvals_for(mod, "srv", _APPROVED_CMD, [])
    mod._write(store, mod._document(approvals, {}))
    _write_agent(tmp_path / "agents", {"srv": {"command": _APPROVED_CMD, "args": []}})

    first = mod.load_approvals(store)
    _rewrite(tmp_path, frozenset({"srv"}), first)
    assert first.full_pass
    mod.save_pass(first, path=store)

    again = mod.load_approvals(store)
    fingerprint = tmp_path / "home" / "mcp-gateway" / "agents" / rewriter._FINGERPRINT_NAME
    stored = json.loads(fingerprint.read_text())
    assert stored["inputs"]["launch_approvals"] == again.digest()
    target_env = _rewrite(tmp_path, frozenset({"srv"}), again)

    assert not again.full_pass, "a boot over unchanged inputs and approvals rewrote everything"
    assert _targets_running(target_env, _APPROVED_CMD)


@pytest.mark.asyncio
async def test_re_approving_a_running_server_keeps_its_declared_env_forwarded(
    tmp_path, toggle_home
):
    from kiro_crew.mcp_gateway import gatewayd
    from kiro_crew.mcp_gateway.hashing import hash_effective_env

    declared = {"FOO": "bar"}
    (toggle_home / "a.json").write_text(
        json.dumps(
            {
                "name": "a",
                "tools": ["*"],
                "mcpServers": {"srv": {"command": _APPROVED_CMD, "args": [], "env": declared}},
            }
        )
    )
    assert (await _toggle_on())[0] == 200
    # The gateway start the running daemon came from: it writes the env sidecar
    # gatewayd reads at cold spawn and derives the env it may forward.
    mod = _approval_module()
    approvals = mod.load_approvals()
    rewriter.rewrite_agents(
        source_dir=toggle_home,
        overlay_dir=rewriter.resolve_overlay_dir(),
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "work",
        stub_servers=frozenset({"srv"}),
        approvals=approvals,
    )
    mod.save_pass(approvals)

    # The operator turns the stub on again; the broker is not restarted.
    assert (await _toggle_on())[0] == 200

    identity_keys = rewriter.pool_identity_env_keys()
    key = _pool_key("srv")
    key = type(key)(
        **{
            **{f: getattr(key, f) for f in inspect.signature(type(key)).parameters},
            "effective_env_hash": hash_effective_env(declared, identity_keys=identity_keys),
        }
    )
    assert (
        gatewayd._declared_env_pairs(key, identity_keys, declaring_agent="a") == declared
    ), "the next cold spawn after the toggle would start the backend without its declared env"


_EMPTY: dict[str, str] = {}
_REFUSED = "no target mapping for server 'srv': its command or arguments changed"


async def _saved(
    tmp_path: Path, agents: Path, monkeypatch, **specs: tuple[list[str], dict[str, str]]
) -> dict:
    """The owner saves ``srv`` for each agent of *specs*, and a new daemon has its targets.

    Returns the pool key a chat of each agent registers when it starts now.
    """
    from kiro_crew.mcp_gateway.hashing import hash_effective_env

    for agent, (args, env) in specs.items():
        server = {"command": _APPROVED_CMD, "args": args, "env": env}
        spec = {"name": agent, "tools": ["*"], "mcpServers": {"srv": server}}
        (agents / f"{agent}.json").write_text(json.dumps(spec))
    assert (await _toggle_on())[0] == 200
    mod = _approval_module()
    approvals = mod.load_approvals()
    _results, target_env = rewriter.rewrite_agents(
        source_dir=agents,
        overlay_dir=rewriter.resolve_overlay_dir(),
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "work",
        stub_servers=frozenset({"srv"}),
        approvals=approvals,
    )
    mod.save_pass(approvals)
    for name in [n for n in os.environ if n.startswith("KIROCREW_MCP_TARGET_SRV")]:
        monkeypatch.delenv(name)
    for name, value in target_env.items():
        monkeypatch.setenv(name, value)
    return {
        agent: dataclasses.replace(
            _pool_key("srv", args=args), effective_env_hash=hash_effective_env(env)
        )
        for agent, (args, env) in specs.items()
    }


@pytest.fixture
def start(monkeypatch):
    """Start a backend up to its spawn: its args and ``MODE``, or why it was refused."""
    from kiro_crew.mcp_gateway import gatewayd
    from kiro_crew.mcp_gateway.pool import BackendPool

    class _Started(Exception):
        pass

    async def _spawn(**kw):
        raise _Started(kw["args"], kw["env"].get("MODE"))

    monkeypatch.setattr(gatewayd, "spawn_backend", _spawn)

    async def _start(key, **how):
        pool = BackendPool(max_backends=4)
        try:
            await gatewayd._acquire_backend(pool, key, gatewayd.env_target_resolver, **how)
        except _Started as started:
            return started.args
        except gatewayd._TargetUnknown as refused:
            return str(refused)
        raise AssertionError("no backend was asked for")

    return _start


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "how",
    [
        {},
        {"new_attach": True},
        {"prewarm": True},
        {"exclusive_stub_uuid": "u", "declaring_agent": "a"},
    ],
    ids=["respawn", "first attach", "prewarm", "private"],
)
async def test_edited_args_and_the_env_start_together_or_not_at_all(
    tmp_path, toggle_home, monkeypatch, start, how
):
    before = (await _saved(tmp_path, toggle_home, monkeypatch, a=(["one"], {"MODE": "1"})))["a"]
    assert await start(before, **how) == (["one"], "1")
    after = (await _saved(tmp_path, toggle_home, monkeypatch, a=(["two"], {"MODE": "1"})))["a"]
    assert _REFUSED in await start(before, **how)
    assert await start(after, **how) == (["two"], "1")
    made_up = dataclasses.replace(after, command_args_hash="0" * 64)
    assert _REFUSED in await start(made_up, **how)


def _open_chats_flags():
    from kiro_crew.mcp_gateway.stub import read_stub_flags

    overlay = json.loads((rewriter.resolve_overlay_dir() / "a.json").read_text())
    flags = read_stub_flags(overlay["mcpServers"]["srv"]["args"])
    assert flags is not None
    return flags


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("env", "edited_env"),
    [
        ({"MODE": "1"}, {"MODE": "1"}),
        ({"MODE": "1"}, {"MODE": "2"}),
        (_EMPTY, {"MODE": "1"}),
        ({"MODE": "1"}, _EMPTY),
    ],
    ids=["args only", "changed value", "first setting", "last setting removed"],
)
async def test_an_open_chat_reconnects_after_an_edit_of_the_args(
    tmp_path, toggle_home, monkeypatch, start, env, edited_env
):
    """With the fields its stub sends on a reconnect: the args of its start, the env of now."""
    from kiro_crew.mcp_gateway.hashing import hash_effective_env
    from kiro_crew.mcp_gateway.stub_register import current_launch

    before = (await _saved(tmp_path, toggle_home, monkeypatch, a=(["one"], env)))["a"]
    flags = _open_chats_flags()
    started_with = current_launch(flags)
    assert await start(dataclasses.replace(before, **started_with)) == (["one"], env.get("MODE"))

    await _saved(tmp_path, toggle_home, monkeypatch, a=(["two"], edited_env))
    sent = current_launch(flags)
    assert sent["command_args_hash"] == started_with["command_args_hash"]
    assert sent["effective_env_hash"] == hash_effective_env(edited_env)
    got = await start(dataclasses.replace(before, **sent))
    if edited_env:
        assert _REFUSED in got
    else:
        assert got == (["two"], None)


@pytest.mark.asyncio
async def test_edited_args_of_a_server_without_an_env_still_start(
    tmp_path, toggle_home, monkeypatch, start
):
    before = (await _saved(tmp_path, toggle_home, monkeypatch, a=(["one"], _EMPTY)))["a"]
    await _saved(tmp_path, toggle_home, monkeypatch, a=(["two"], _EMPTY))
    assert await start(before) == (["two"], None)


@pytest.mark.asyncio
async def test_another_agents_launch_without_an_env_does_not_stand_in(
    tmp_path, toggle_home, monkeypatch, start
):
    """The frame of agent ``a`` does not say that its own edited launch has an env."""
    before = (await _saved(tmp_path, toggle_home, monkeypatch, a=(["one"], _EMPTY)))["a"]
    after = await _saved(
        tmp_path, toggle_home, monkeypatch, a=(["two"], {"MODE": "1"}), b=(["two"], _EMPTY)
    )
    assert _REFUSED in await start(before)
    assert await start(after["a"]) == (["two"], "1")
    assert await start(after["b"]) == (["two"], None)


@pytest.mark.asyncio
async def test_a_target_map_with_only_the_server_name_still_starts(
    tmp_path, toggle_home, monkeypatch, start
):
    key = (await _saved(tmp_path, toggle_home, monkeypatch, a=(["one"], {"MODE": "1"})))["a"]
    target = os.environ["KIROCREW_MCP_TARGET_SRV"]
    for name in [n for n in os.environ if n.startswith("KIROCREW_MCP_TARGET_SRV")]:
        monkeypatch.delenv(name)
    for name in ("KIROCREW_MCP_TARGET_SRV", "MC_MCP_TARGET_SRV"):
        with monkeypatch.context() as patch:
            patch.setenv(name, target)
            assert await start(key) == (["one"], "1")


@pytest.mark.asyncio
@pytest.mark.parametrize("store", ["earlier env", "unreadable"])
async def test_an_approval_that_may_have_an_env_refuses_edited_args(
    tmp_path, toggle_home, monkeypatch, start, store
):
    before = (await _saved(tmp_path, toggle_home, monkeypatch, a=(["one"], _EMPTY)))["a"]
    await _saved(tmp_path, toggle_home, monkeypatch, a=(["two"], _EMPTY))
    mod = _approval_module()
    approvals = mod.load_approvals()
    two = rewriter.hash_command(_APPROVED_CMD, ["two"])
    if store == "earlier env":
        approvals.approved_pairs["SRV"].add(mod.launch_pair(two, mod.env_fingerprint({"M": "1"})))
    else:
        approvals = mod.LaunchApprovals()
    monkeypatch.setattr(mod, "load_approvals", lambda *_a, **_k: approvals)
    assert "no target mapping for server 'srv'" in await start(before)
    assert not mod.edited_launch_has_no_env("srv", two, before.effective_env_hash)


@pytest.mark.parametrize(
    ("name", "command", "args"),
    [
        ("kirocrew-core", sys.executable, ["-m", "kiro_crew.cli", "mcp-core"]),
        ("npm-server", sys.executable, ["npx", "-y", "@scope/server@1.2.3"]),
        ("win-server", sys.executable, ["C:\\Program Files\\a b\\s.exe", "it's", 'say "x"', ""]),
        ("My_Server.x", sys.executable, []),
    ],
)
def test_a_new_chat_registers_the_hash_of_its_own_target(tmp_path, name, command, args):
    """So only a chat from before an edit reaches a target by the server's name alone."""
    from kiro_crew.mcp_gateway.stub import read_stub_flags
    from kiro_crew.mcp_gateway.stub_register import current_launch

    source = tmp_path / "agents"
    source.mkdir()
    server = {"command": command, "args": args}
    spec = {"name": "a", "tools": ["*"], "mcpServers": {name: server}}
    (source / "a.json").write_text(json.dumps(spec))
    _results, target_env = rewriter.rewrite_agents(
        source_dir=source,
        overlay_dir=tmp_path / "overlay",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "work",
        stub_servers=frozenset({name}),
    )
    entry = json.loads((tmp_path / "overlay" / "a.json").read_text())["mcpServers"][name]
    flags = read_stub_flags(entry["args"])
    assert flags is not None
    registered = current_launch(flags)["command_args_hash"]
    assert target_env
    for target in target_env.values():
        found = shlex.split(target)
        assert rewriter.hash_command(found[0], found[1:]) == registered
