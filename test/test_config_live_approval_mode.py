"""``agent.approval_mode`` and ``agent.dangerously_skip_permissions`` apply with no restart.

Every reader of the configured approval mode reads the value in force when it decides:
each channel dispatcher at each turn, the Slack turn, the sub-agent fallback through
the manager's applier and a model's workflow start. The declared standing grant is
armed when the key turns on and cleared when it turns off. The ``--approval`` flag a
launch gave still wins, and a degraded ``agent`` section keeps the value in force.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import approval_mode_live as aml
from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange, ConfigDeferred
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart
from kiro_crew.safety_override import reset_singleton, safety_override

_SRC = Path(aml.__file__).resolve().parent

_PATHS = ("agent.approval_mode", "agent.dangerously_skip_permissions")

#: Every channel dispatcher a gateway builds with the transport's approval source.
_DISPATCHERS = (
    "kiro_crew.discord.transport_dispatch:DiscordDispatcher",
    "kiro_crew.feishu.transport_dispatch:FeishuDispatcher",
    "kiro_crew.imessage.transport_dispatch:IMessageDispatcher",
    "kiro_crew.teams.transport_dispatch:TeamsDispatcher",
    "kiro_crew.telegram.transport_dispatch:TelegramDispatcher",
    "kiro_crew.webex.transport_dispatch:WebexDispatcher",
    "kiro_crew.wecom.transport_dispatch:WeComDispatcher",
    "kiro_crew.weixin.transport_dispatch:WeixinDispatcher",
    "kiro_crew.whatsapp.transport_dispatch:WhatsAppDispatcher",
)

#: The only places a field of the two keys may be read off an ``agent`` section, each
#: with why its value is the one in force. Every other reader calls
#: ``approval_mode_live``.
_ALLOWED_READERS = {
    "kiro_crew.subagent_parts.manager:__init__": "seeds the fallback; apply_limits follows",
    "kiro_crew.dashboard.server_runtime.safety_grants:_apply_startup_yolo": (
        "arms the boot grant from the boot read; follow_declared_grant takes each change"
    ),
    "kiro_crew.mcp_gateway.launch_resolve:rewrite_kwargs": (
        "wire ballast in the stub args (pool.py), written from the config of each rebuild"
    ),
    "kiro_crew.doctor_checks.services:_doctor_configuration": "prints a fresh load",
}


@pytest.fixture(autouse=True)
def _fresh_override():
    reset_singleton()
    yield
    reset_singleton()


def _config(**agent: object) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    for name, value in agent.items():
        setattr(cfg.agent, name, value)
    return cfg


def _adopt(cfg: KiroCrewConfig) -> None:
    """Make *cfg* the watcher's snapshot, as a reload that adopted it would."""
    live.watch().prime(cfg)


def _orch(cli_mode: str | None = None, boot_mode: str = "auto") -> SimpleNamespace:
    return SimpleNamespace(_approval_mode=cli_mode, _cfg=_config(approval_mode=boot_mode))


def test_neither_setting_needs_a_restart() -> None:
    for path in _PATHS:
        assert not requires_restart(path), path


def test_every_channel_dispatcher_reads_its_mode_at_each_turn() -> None:
    for spec in _DISPATCHERS:
        module, name = spec.split(":")
        cls = getattr(importlib.import_module(module), name)
        assert isinstance(inspect.getattr_static(cls, "approval_mode"), aml.LiveApprovalMode), spec


def test_a_dispatcher_takes_a_new_approval_mode_at_its_next_turn() -> None:
    class _Dispatcher:
        approval_mode = aml.LiveApprovalMode()

        def __init__(self, approval_mode: aml.ApprovalModeSource) -> None:
            self.approval_mode = approval_mode

    orch = _orch(boot_mode="interactive")
    dispatcher = _Dispatcher(lambda: aml.transport_approval_mode(orch))
    _adopt(_config(approval_mode="interactive"))
    assert dispatcher.approval_mode == "interactive"

    _adopt(_config(approval_mode="auto"))
    assert dispatcher.approval_mode == "auto"

    dispatcher.approval_mode = "interactive"  # a fixed mode stays fixed
    _adopt(_config(approval_mode="auto"))
    assert dispatcher.approval_mode == "interactive"


def test_a_slack_turn_takes_the_new_mode() -> None:
    from kiro_crew.slack.events_queue import _configured_approval_mode

    orch = _orch(boot_mode="auto")
    _adopt(_config(approval_mode="interactive"))
    assert _configured_approval_mode(orch) == "interactive"
    _adopt(_config(approval_mode="auto"))
    assert _configured_approval_mode(orch) == "auto"


@pytest.mark.parametrize(
    ("cli_mode", "expected"), [("interactive", "interactive"), ("yolo", "auto")]
)
def test_the_launch_flag_still_wins(cli_mode: str, expected: str) -> None:
    _adopt(_config(approval_mode="auto" if expected == "interactive" else "interactive"))
    assert aml.transport_approval_mode(_orch(cli_mode=cli_mode)) == expected


def test_a_degraded_agent_section_keeps_the_boot_mode() -> None:
    degraded = KiroCrewConfig(_degraded_sections=frozenset({"agent"}))
    assert degraded.agent.approval_mode == "auto"  # the section loaded as defaults
    _adopt(degraded)
    assert aml.transport_approval_mode(_orch(boot_mode="interactive")) == "interactive"


def test_the_subagent_fallback_follows_the_setting() -> None:
    from kiro_crew.subagent import SubagentManager

    assert "agent.approval_mode" in SubagentManager.LIVE_CONFIG_PATHS
    mgr = SubagentManager(
        sessions=MagicMock(),
        ctx_builder=MagicMock(),
        max_concurrent=4,
        default_turn_limit=100,
        default_timeout=1800,  # flake-ok: a sub-agent run's budget, not a wait
        stall_idle_secs=300,
    )
    mgr._global_approval_mode = "interactive"
    mgr.apply_limits(_config(approval_mode="auto"), max_concurrent=4)
    assert mgr._global_approval_mode == "auto"


async def _workflow_start_asks(boot_config: KiroCrewConfig | None = None) -> bool:
    """Whether a model's workflow start asks first under the mode in force now."""
    from kiro_crew.dashboard.handlers import workflow_start_ask as ask_mod
    from kiro_crew.dashboard.workflow_step_mode import RunLaunch

    state = SimpleNamespace(
        gateway_approval_mode="",
        boot_config=boot_config,
        subagents=SimpleNamespace(),
        is_yolo_active=lambda: False,
    )
    request = {"internal_auth": True}
    req = SimpleNamespace(
        get=request.get,
        app={"state": state},
        headers={"X-Session-Key": "dashboard:chat-1"},
        path="/api/workflows/run",
    )
    arrival = ask_mod.Arrival(RunLaunch(state, "dashboard:chat-1"), withheld=False)
    with (
        patch.object(ask_mod, "_audit", AsyncMock()),
        patch.object(ask_mod, "_rung", lambda *a: ""),
    ):
        response = await ask_mod.model_start_refusal(req, "probe", {"source": "x"}, arrival)
    return response is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(("configured", "asks"), [("interactive", True), ("auto", False)])
async def test_a_model_workflow_start_follows_the_setting(configured: str, asks: bool) -> None:
    _adopt(_config(approval_mode=configured))
    assert await _workflow_start_asks(_config(approval_mode="auto")) is asks


@pytest.mark.asyncio
async def test_a_degraded_agent_section_keeps_a_workflow_start_asking() -> None:
    # The degraded section holds the default ``auto``, which never asks; the start
    # keeps the boot copy's mode, as every other reader does.
    _adopt(KiroCrewConfig(_degraded_sections=frozenset({"agent"})))
    assert await _workflow_start_asks(_config(approval_mode="interactive"))


def _apply_grant(declared: bool, launch_mode: str | None = None) -> None:
    with patch("kiro_crew.safety_override.sel"):
        aml.apply_declared_grant(declared, launch_mode)


def test_turning_the_declared_grant_on_arms_it_and_off_clears_it() -> None:
    _apply_grant(True)
    so = safety_override()
    assert so.is_declared and so.is_permanent

    _apply_grant(False)
    assert not so.is_active()


def test_clearing_the_key_under_a_yolo_launch_keeps_the_launch_grant() -> None:
    _apply_grant(True, "yolo")
    _apply_grant(False, "yolo")
    so = safety_override()
    assert so.is_active() and so.is_cli_launch


def test_a_refused_launch_grant_still_clears_the_withdrawn_key_grant() -> None:
    """The key's grant ends first; the launch's own grant is armed after, or not at all."""
    from kiro_crew.safety_override_records import ActivationResult

    _apply_grant(True, "yolo")
    so = safety_override()
    assert so.is_declared
    refused = ActivationResult(active=False, ttl=0, source="cli", activated_at_iso="")
    with patch("kiro_crew.safety_override.grant_declared_yolo", return_value=refused):
        _apply_grant(False, "yolo")
    assert not so.is_declared
    assert not so.is_active()


def test_an_ad_hoc_grant_survives_the_key_turning_off() -> None:
    so = safety_override()
    with patch("kiro_crew.safety_override.sel"):
        assert so.activate("dashboard").active
    _apply_grant(False)
    assert so.is_active() and not so.is_declared


def test_the_declared_grant_follows_a_reload() -> None:
    sub = aml.follow_declared_grant()
    callback = sub.callback()
    assert callback is not None
    on = _config(dangerously_skip_permissions=True)
    with patch("kiro_crew.safety_override.sel"):
        asyncio.run(callback(ConfigChange(old=None, new=on, changed=frozenset(_PATHS[1:]))))
    assert safety_override().is_declared

    degraded = KiroCrewConfig(_degraded_sections=frozenset({"agent"}))
    with pytest.raises(ConfigDeferred):
        callback(ConfigChange(old=on, new=degraded, changed=frozenset(_PATHS[1:])))
    assert safety_override().is_declared


def _gateway(approval_mode: str | None = None, **modes: bool):
    """A Slack-less orchestrator built as ``kirocrew gateway`` builds one."""
    from kiro_crew.slack.gateway import GatewayOrchestrator

    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        return GatewayOrchestrator(
            cfg, no_crons=True, no_open=True, approval_mode=approval_mode, **modes
        )


def _turn_the_key(old: bool, new: bool) -> None:
    change = ConfigChange(
        old=_config(dangerously_skip_permissions=old),
        new=_config(dangerously_skip_permissions=new),
        changed=frozenset({aml.DECLARED_GRANT_PATH}),
    )
    with patch("kiro_crew.safety_override.sel"):
        asyncio.run(live.watch()._dispatch(change))


@pytest.mark.parametrize("modes", [{"no_dashboard": True}, {"headless": True}, {}])
def test_every_gateway_mode_clears_the_declared_grant_when_the_key_turns_off(
    modes: dict[str, bool],
) -> None:
    """``--slack-only`` runs no ``_apply_startup_yolo``; its Slack boot arms the grant."""
    from kiro_crew.slack.handler import set_yolo_mode

    gateway = _gateway(**modes)
    with patch("kiro_crew.safety_override.sel"):
        set_yolo_mode(True)
    assert safety_override().is_declared

    _turn_the_key(True, False)
    assert not safety_override().is_active()
    _turn_the_key(False, True)
    assert safety_override().is_declared
    assert gateway._config_subs


def test_a_slack_only_yolo_launch_puts_back_no_grant_its_boot_never_armed() -> None:
    from kiro_crew.slack.handler import set_yolo_mode

    gateway = _gateway("yolo", no_dashboard=True)
    with patch("kiro_crew.safety_override.sel"):
        set_yolo_mode(True)

    _turn_the_key(True, False)
    assert not safety_override().is_active()
    assert gateway._config_subs


def _agent_names(fn: ast.AST) -> set[str]:
    """Names a function binds from an ``.agent`` attribute (``agent = cfg.agent``)."""
    names: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Attribute):
            if node.value.attr == "agent":
                names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def _readers(tree: ast.Module) -> list[tuple[str, int]]:
    """``(function or "<module>", line)`` of each read of the two keys off a section."""
    found: list[tuple[str, int]] = []
    keys = {path.split(".", 1)[1] for path in _PATHS}

    def visit(node: ast.AST, scope: str, agent_names: set[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, child.name, _agent_names(child))
                continue
            if isinstance(child, ast.Attribute) and child.attr in keys:
                owner = child.value
                if (isinstance(owner, ast.Attribute) and owner.attr == "agent") or (
                    isinstance(owner, ast.Name) and owner.id in agent_names
                ):
                    found.append((scope, child.lineno))
            visit(child, scope, agent_names)

    visit(tree, "<module>", set())
    return found


def test_every_reader_of_approval_mode_reads_the_live_value() -> None:
    """No module-level or boot copy of either key: each reader is listed with its reason."""
    seen: set[str] = set()
    stray: list[str] = []
    for path in sorted(_SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if not any(path_.split(".", 1)[1] in text for path_ in _PATHS):
            continue
        rel = path.relative_to(_SRC.parent).with_suffix("")
        module = ".".join(rel.parts)
        if module.startswith("kiro_crew.config."):
            continue  # the loader builds the section; nothing there decides on it
        for scope, line in _readers(ast.parse(text)):
            key = f"{module}:{scope}"
            if key in _ALLOWED_READERS:
                seen.add(key)
            else:
                stray.append(f"{key} (line {line})")
    assert not stray, f"read the live value through approval_mode_live: {stray}"
    assert seen == set(_ALLOWED_READERS), set(_ALLOWED_READERS) - seen
