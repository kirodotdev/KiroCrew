"""An agent spec that links out of the sealed kiro agents tree.

The tree's read-only seal covers its names, not what a link there points to, and
kiro-cli (``*.json``) and KAS (``*.md``) follow the link when they load a spec, so the
file a spec link reaches outside the tree is sealed read-only too, with the same scan
the hooks folder uses (``test_sandbox_kiro_hook_links.py`` covers each link shape).
A dangling link is logged. No session is refused.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from kiro_crew import agent, sandbox, sandbox_seatbelt
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    SandboxRequest,
    plan_confinement,
)

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The kiro agents tree under a throwaway home, read where the sandbox reads it."""
    home = (tmp_path / "home").resolve()
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    (home / ".kiro" / "agents").mkdir()
    (home / "dotfiles").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: home / ".kiro" / "agents")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    return home / ".kiro" / "agents"


def _plans() -> tuple[object, object, str]:
    ns_request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    ns_host = sandbox._live_plan_host(ns_request)
    sb_request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    profile = sandbox_seatbelt.render_seatbelt_profile(
        plan_confinement(sb_request, sandbox._live_plan_host(sb_request))
    )
    return plan_confinement(ns_request, ns_host), ns_host, profile


@_POSIX_ONLY
@pytest.mark.parametrize("name", ["mine.json", "mine.md", "Mine.JSON"])
def test_an_agent_spec_linked_outside_the_tree_seals_the_file_it_reaches(
    agents: Path, name: str
) -> None:
    target = agents.parents[1] / "dotfiles" / name
    target.write_text("{}", encoding="utf-8")
    (agents / name).symlink_to(target)
    plan, host, profile = _plans()
    assert str(target) in plan.readonly  # Linux seal
    # Its folder cannot be moved aside to free the sealed name for a planted spec.
    assert str(target.parent) in host.project_ancestor_guards
    assert f'(deny file-write* (literal "{target}"))' in profile  # Seatbelt seal


@_POSIX_ONLY
def test_a_link_on_the_way_to_the_outside_spec_is_pinned(agents: Path) -> None:
    home = agents.parents[1]
    real = home / "dotfiles" / "mine.json"
    real.write_text("{}", encoding="utf-8")
    way = home / "linked-mine.json"
    way.symlink_to(real)
    (agents / "mine.json").symlink_to(way)
    plan, host, profile = _plans()
    assert str(real) in plan.readonly
    assert str(way) in host.project_ancestor_guards  # cannot be re-pointed
    assert f'(deny file-write* (literal "{way}"))' in profile


@_POSIX_ONLY
def test_a_linked_file_that_is_not_a_spec_seals_nothing(agents: Path) -> None:
    """kiro-cli loads only specs from the tree, so the person's other files stay writable."""
    target = agents.parents[1] / "dotfiles" / "notes.sh"
    target.write_text("echo hi", encoding="utf-8")
    (agents / "notes.sh").symlink_to(target)
    plan, _, profile = _plans()
    assert str(target) not in plan.readonly
    assert str(target) not in profile


@_POSIX_ONLY
def test_a_spec_linked_inside_the_tree_adds_nothing(agents: Path) -> None:
    (agents / "real.json").write_text("{}", encoding="utf-8")
    (agents / "alias.json").symlink_to("real.json")
    _, host, _ = _plans()
    assert not [t for t in host.project_mcp_targets if t.startswith(str(agents))]


@_POSIX_ONLY
def test_a_dangling_spec_link_warns_and_the_spawn_goes_ahead(
    agents: Path, caplog: pytest.LogCaptureFixture
) -> None:
    missing = agents.parents[1] / "dotfiles" / "gone.json"
    (agents / "gone.json").symlink_to(missing)
    with caplog.at_level(logging.WARNING):
        plan, _, profile = _plans()
    # Listed for both; the Linux launcher binds only a file that exists at spawn.
    assert str(missing) in plan.readonly
    assert f'(deny file-write* (literal "{missing}"))' in profile  # Seatbelt denies creating it
    assert any(
        "does not exist" in r.getMessage() and str(agents / "gone.json") in r.getMessage()
        for r in caplog.records
    )


@_POSIX_ONLY
def test_a_link_on_the_way_from_a_spec_to_dev_null_is_pinned(agents: Path) -> None:
    """A spec turned off through a dotfiles link: the link is the agent's way in."""
    middle = agents.parents[1] / "dotfiles" / "mine.json"
    middle.symlink_to("/dev/null")
    (agents / "mine.json").symlink_to(middle)
    plan, host, profile = _plans()
    assert str(middle) in host.project_ancestor_guards  # Linux pins the link itself
    assert f'(deny file-write* (literal "{middle}"))' in profile
    assert "/dev/null" not in plan.readonly
    assert '"/dev/null"' not in profile


@_POSIX_ONLY
def test_a_folder_a_spec_link_climbs_out_of_is_guarded(agents: Path) -> None:
    """``~/dotfiles/work/../mine.json``: swapping ``work`` for a link would redirect the spec."""
    dotfiles = agents.parents[1] / "dotfiles"
    (dotfiles / "work").mkdir()
    real = dotfiles / "mine.json"
    real.write_text("{}", encoding="utf-8")
    (agents / "mine.json").symlink_to(f"{dotfiles}/work/../mine.json")
    plan, host, profile = _plans()
    assert str(real) in plan.readonly
    assert str(dotfiles / "work") in host.project_ancestor_guards
    assert f'(deny file-write* (literal "{dotfiles / "work"}"))' in profile
