"""The user's hooks directory (``~/.kiro/hooks``) is read-only to every agent.

kiro-cli loads its ``*.json`` hooks and Crew fires them on its permission path, so an
agent that could delete or rewrite one would turn the person's own ``PreToolUse`` gate
off. The agent's file tools are refused there and both launchers seal it read-only,
beside the agents tree; an absent directory is created so the seal has one to bind.
Reads stay open.
"""

from __future__ import annotations

import os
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
from kiro_crew.security import is_sensitive_path, is_sensitive_write_path

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


@pytest.fixture
def hooks_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a data home and a ``~/.kiro``, read where the sandbox reads them."""
    home = tmp_path / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: home / ".kiro" / "agents")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    return home


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_the_hooks_directory_is_sealed_beside_the_agents_tree(
    hooks_home: Path, backend: str
) -> None:
    hooks = str(hooks_home / ".kiro" / "hooks")
    request = SandboxRequest(tier="standard", backend=backend)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert hooks in plan.readonly
    assert str(hooks_home / ".kiro" / "agents") in plan.readonly
    if backend == BACKEND_SEATBELT:
        profile = sandbox_seatbelt.render_seatbelt_profile(plan)
        assert f'(deny file-write* (subpath "{hooks}"))' in profile


@_POSIX_ONLY
def test_an_absent_hooks_directory_is_created_once_for_the_seal(hooks_home: Path) -> None:
    hooks = hooks_home / ".kiro" / "hooks"
    assert sandbox._materialize_kiro_hooks_dirs() == [str(hooks)]
    assert hooks.is_dir()
    assert (hooks.stat().st_mode & 0o777) == 0o700
    assert sandbox._materialize_kiro_hooks_dirs() == []


@_POSIX_ONLY
@pytest.mark.parametrize("suffix", ["", "/"], ids=["plain-link", "trailing-slash-link"])
def test_a_dangling_hooks_link_gets_its_referent_created_for_the_seal(
    hooks_home: Path, suffix: str
) -> None:
    hooks = hooks_home / ".kiro" / "hooks"
    (hooks_home / "dotfiles").mkdir()
    referent = hooks_home / "dotfiles" / "hooks"
    link_value = str(referent) + suffix
    os.symlink(link_value, hooks)  # a Path would drop the trailing slash
    assert sandbox._materialize_kiro_hooks_dirs() == [str(referent)]
    assert referent.is_dir() and not referent.is_symlink()
    assert (referent.stat().st_mode & 0o777) == 0o700
    assert hooks.is_symlink()
    assert os.readlink(hooks) == link_value
    assert str(referent) in sandbox._resolved_kiro_hooks_targets()
    assert sandbox._materialize_kiro_hooks_dirs() == []


def test_the_file_tools_may_read_but_not_write_a_hook() -> None:
    hook = str(Path.home() / ".kiro" / "hooks" / "guard.json")
    assert is_sensitive_write_path(hook)
    assert is_sensitive_write_path("~/.kiro/hooks/guard.json")
    assert not is_sensitive_path(hook)
