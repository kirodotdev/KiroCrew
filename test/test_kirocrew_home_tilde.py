"""``KIROCREW_HOME=~/crew`` names a folder in the home, for every reader of the variable.

A service unit, a ``.env`` line and a Dockerfile hand the ``~`` over as written. A reader
that keeps it makes a folder named ``~`` in the working directory, and the gateway, its
broker and the stubs then look for each other in different places.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "builtin_skills"


def _skill_script(relative: str) -> Path:
    path = SKILLS / relative
    spec = importlib.util.spec_from_file_location(f"tilde_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(path.parent))
        spec.loader.exec_module(module)
    return module.data_home()


def _broker_cli() -> Path:
    from kiro_crew.mcp_gateway.daemon import cli

    return cli._default_cli_socket_path()


def _launch() -> Path:
    from kiro_crew.mcp_gateway.daemon import launch

    return Path(launch._resolve_once_home())


def _approvals() -> Path:
    from kiro_crew.mcp_gateway import launch_approval

    return launch_approval.approvals_path()


def _overlay() -> Path:
    from kiro_crew.mcp_gateway import rewriter_overlay

    return rewriter_overlay.runtime_dir()


def _stub() -> Path:
    from kiro_crew.mcp_gateway import stub

    return stub._crew_home()


def _notebook() -> Path:
    from kiro_crew import md_notebook_state

    return md_notebook_state._crew_home()


def _broker_log() -> Path:
    from kiro_crew.mcp_gateway.manager import GatewayManager

    return GatewayManager._gatewayd_log_path()


def _watch_state() -> Path:
    from kiro_crew import irq

    return irq._state_dir()


@pytest.mark.parametrize(
    "read",
    [
        _broker_cli,
        _launch,
        _approvals,
        _overlay,
        _stub,
        _notebook,
        _broker_log,
        _watch_state,
        lambda: _skill_script("pipeline-conductor/scripts/credit_spend.py"),
        lambda: _skill_script("pipeline-conductor/scripts/fleet_probe_sessions.py"),
        lambda: _skill_script("security-conductor/scripts/ledger.py"),
    ],
    ids=[
        "broker-cli",
        "broker-launch",
        "launch-approvals",
        "overlay",
        "stub",
        "notebook",
        "broker-log",
        "watch-state",
        "credit-spend",
        "fleet-probe",
        "security-ledger",
    ],
)
def test_a_tilde_is_the_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, read: Callable[[], Path]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("KIROCREW_HOME", "~/crew")
    crew = tmp_path / "crew"
    found = read()
    assert found == crew or crew in found.parents
