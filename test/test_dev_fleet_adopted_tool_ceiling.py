"""What an adopted Dev Fleet 1.0.x lists while this release's wheel copy is 1.1.3.

An adopted record's ``agentTools`` are listed only where a declaration equals one of the
wheel copy's, route included (``app_agent_tools._within_wheel_copy``). The 1.1.3 copy
changed four of the eight declarations its 1.0.x copies carried: ``pod_up`` and
``pod_restart`` (their replies carry no credential), ``pod_down`` (a longer wait) and
``pod_api`` (reads only). So a host that adopted 1.0.x keeps the other four until it
takes the 1.1.3 update. ``fixtures/dev_fleet_1_0_4_agent_tools.json`` holds the block the
1.0.4 copy shipped, unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.apps import app_agent_tools
from kiro_crew.apps.manifest import AppManifest

_SHIPPED = Path(__file__).resolve().parent.parent / (
    "src/kiro_crew/apps/builtins/dev_fleet/app.json"
)
_ADOPTED_1_0 = Path(__file__).resolve().parent / "fixtures" / "dev_fleet_1_0_4_agent_tools.json"


@pytest.fixture(autouse=True)
def _fresh_wheel_read():
    """The shipped copy is read fresh, before and after: the read is cached per process."""
    app_agent_tools.shipped_tools.cache_clear()
    yield
    app_agent_tools.shipped_tools.cache_clear()


def _adopted_1_0_tools() -> list[app_agent_tools.DeclaredTool]:
    adopted = json.loads(_ADOPTED_1_0.read_text(encoding="utf-8"))
    manifest = json.loads(_SHIPPED.read_text(encoding="utf-8"))
    manifest.update(version=adopted["version"], agentTools=adopted["agentTools"])
    block = AppManifest.from_dict(manifest).agentTools
    return [
        app_agent_tools.DeclaredTool(app="dev-fleet", route=block.route, decl=decl)
        for decl in block.tools
    ]


def test_the_fixture_is_a_1_0_block_of_the_same_eight_tools() -> None:
    adopted = _adopted_1_0_tools()
    shipped = [t for t in app_agent_tools.shipped_tools() if t.app == "dev-fleet"]
    assert json.loads(_ADOPTED_1_0.read_text(encoding="utf-8"))["version"].startswith("1.0.")
    assert sorted(t.name for t in adopted) == sorted(t.name for t in shipped)
    assert len(adopted) == 8


def test_an_adopted_1_0_lists_the_four_tools_the_1_1_copy_declares_alike() -> None:
    kept = app_agent_tools._within_wheel_copy("dev-fleet", _adopted_1_0_tools())
    assert sorted(t.name for t in kept) == [
        "pod_ls",
        "pod_provision_start",
        "pod_provision_status",
        "pod_status",
    ]


def test_the_1_1_update_lists_all_eight_again() -> None:
    shipped = [t for t in app_agent_tools.shipped_tools() if t.app == "dev-fleet"]
    assert app_agent_tools._within_wheel_copy("dev-fleet", list(shipped)) == shipped
