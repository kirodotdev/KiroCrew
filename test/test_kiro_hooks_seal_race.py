"""A mode an agent toggles during a spawn never launches a sandbox with the hooks folder unsealed.

``namespace_argv`` decides whether the spawn may start and what the plan seals from one
pass over the hooks spellings (``sandbox_seals._materialize_kiro_hooks_dirs``), and the
plan takes that answer as it is. So every spawn under a toggle either refuses or seals
the folder a reader reads. Each case drives the real ``sandbox.namespace_argv`` and reads
the plan it rendered; every mode change is a real ``chmod`` on a folder in the test's tree.

Only the hooks seal may depend on the toggled folder: the kiro agents trees live
elsewhere, and a refusal counts only when it is the hooks refusal. Another ceiling
refusing first would hide whether the hooks folder was sealed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
from kiro_crew import sandbox, sandbox_launcher, sandbox_plan

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only"),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes"),
]

_REAL_RESOLVED_KIRO_HOOKS_DIR = agent_mod.resolved_kiro_hooks_dir

#: Each layout: the folder a reader reads, and the folder an agent of this uid toggles.
LAYOUTS = ("configured", "stow", "kiro_home", "kiro_home_link", "default")

#: When the folder is made unsearchable, and when it is given back, relative to the pass
#: that decides the spawn: ``decision`` is a walk of that pass, ``decided`` its return,
#: ``plan`` the plan host's return. ``between-the-walks`` takes the folder away after each
#: walk of that pass and gives it back before the next, so any other lookup the pass
#: makes (a ``Path.resolve``, a settings read) meets it unsearchable.
TOGGLES = {
    "whole-spawn": ("before", "after"),
    "during-the-decision": ("decision", "after"),
    "after-the-decision": ("decided", "plan"),
    "back-before-the-plan": ("decision", "decided"),
    "between-the-walks": ("walked", "decision"),
}

_DOC = json.dumps(
    {
        "version": "v1",
        "hooks": [
            {"name": "g", "trigger": "PreToolUse", "action": {"type": "command", "command": "true"}}
        ],
    }
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = (tmp_path / "home").resolve()
    (home / ".kiro").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_agents_dir_override", lambda: tmp_path / "kiro-agents")
    monkeypatch.setattr(paths, "_mate_agents_dir_override", lambda: tmp_path / "kiro-mates")
    yield home
    for folder in sorted(home.rglob("*"), key=lambda p: len(p.parts)):
        if folder.is_dir() and not folder.is_symlink():
            folder.chmod(0o700)


def _layout(home: Path, monkeypatch: pytest.MonkeyPatch, layout: str) -> tuple[Path, Path]:
    from kiro_crew.config import config_path

    if layout == "configured":
        reader, blocked = home / "my" / "hooks", home / "my"
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"agent": {"kiro_hooks_dir": "~/my/hooks"}}), encoding="utf-8")
        monkeypatch.setattr(agent_mod, "resolved_kiro_hooks_dir", _REAL_RESOLVED_KIRO_HOOKS_DIR)
    elif layout == "stow":
        reader, blocked = home / "dot" / "kiro" / "hooks", home / "dot" / "kiro"
        reader.mkdir(parents=True)
        (home / ".kiro" / "hooks").symlink_to(reader, target_is_directory=True)
    elif layout == "kiro_home":
        reader, blocked = home / "kh" / "hooks", home / "kh"
        monkeypatch.setenv("KIRO_HOME", str(home / "kh"))
    elif layout == "kiro_home_link":
        # ``KIRO_HOME`` reached through a link in a folder that holds nothing else.
        reader, blocked = home / "real" / "kh" / "hooks", home / "x"
        reader.mkdir(parents=True)
        blocked.mkdir()
        (blocked / "kl").symlink_to(home / "real" / "kh", target_is_directory=True)
        monkeypatch.setenv("KIRO_HOME", str(blocked / "kl"))
    else:
        reader, blocked = home / ".kiro" / "hooks", home / ".kiro"
    reader.mkdir(parents=True, exist_ok=True)
    (reader / "gate.json").write_text(_DOC, encoding="utf-8")
    return reader, blocked


def _spawn(monkeypatch: pytest.MonkeyPatch) -> tuple[str, dict | None]:
    """One real ``namespace_argv``: ``("refused", None)`` or ``("planned", payload)``.

    ``refused`` is the hooks refusal only; any other ceiling refusing fails the test,
    since the hooks seal is then never reached.
    """
    captured: list[object] = []
    real_render = sandbox_launcher.render_namespace_launcher

    def render(plan: object) -> str:
        captured.append(plan)
        return real_render(plan)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(sandbox_launcher, "render_namespace_launcher", render)
        try:
            argv = sandbox.namespace_argv(["true"], "standard")
        except sandbox.SandboxHooksDirUnreadable:
            return "refused", None
    # The launcher script lands in the per-test data home's run folder, removed with it.
    assert argv
    return "planned", sandbox_plan.namespace_payload(captured[-1])  # type: ignore[arg-type]


def _arm(
    monkeypatch: pytest.MonkeyPatch, blocked: Path, off: str, on: str
) -> Callable[[str], None]:
    """Wrap the decision and the plan host so *blocked* goes off at *off* and back at *on*."""
    from kiro_crew import kiro_hooks_dir

    def at(point: str) -> None:
        if point == off:
            blocked.chmod(0)
        if point == on:
            blocked.chmod(0o700)

    real_decide = sandbox._materialize_kiro_hooks_dirs
    real_walk = kiro_hooks_dir._walk
    real_host = sandbox._live_plan_host
    deciding = [False]

    def decide(**kwargs: object) -> object:
        deciding[0] = True
        try:
            return real_decide(**kwargs)  # type: ignore[arg-type]
        finally:
            deciding[0] = False
            at("decided")

    def walk(path: str) -> object:
        if not deciding[0]:
            return real_walk(path)
        at("decision")
        try:
            return real_walk(path)
        finally:
            at("walked")

    def host(*args: object, **kwargs: object) -> object:
        try:
            return real_host(*args, **kwargs)  # type: ignore[arg-type]
        finally:
            at("plan")

    monkeypatch.setattr(sandbox, "_materialize_kiro_hooks_dirs", decide)
    monkeypatch.setattr(kiro_hooks_dir, "_walk", walk)
    monkeypatch.setattr(sandbox, "_live_plan_host", host)
    return at


@pytest.mark.parametrize("toggle", list(TOGGLES))
@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_toggle_at_any_point_of_the_spawn_refuses_or_seals(
    home: Path, monkeypatch: pytest.MonkeyPatch, layout: str, toggle: str
) -> None:
    reader, blocked = _layout(home, monkeypatch, layout)
    outcome, payload = _spawn(monkeypatch)
    assert outcome == "planned" and payload is not None
    assert str(reader) in payload["readonly_dirs"]  # the control: nothing toggled, sealed

    off, on = TOGGLES[toggle]
    at = _arm(monkeypatch, blocked, off, on)
    at("before")
    try:
        outcome, payload = _spawn(monkeypatch)
    finally:
        blocked.chmod(0o700)
    if toggle == "whole-spawn":
        assert outcome == "refused"
    assert outcome == "refused" or str(reader) in payload["readonly_dirs"]  # type: ignore[index]


_LOOP = """
import os, sys
path = sys.argv[1]
sys.stdout.write("ready\\n")
sys.stdout.flush()
while True:
    os.chmod(path, 0)
    os.chmod(path, 0o700)
"""


@pytest.mark.xdist_group(name="subprocess_spawn")
@pytest.mark.parametrize("layout", LAYOUTS)
def test_no_spawn_under_a_chmod_loop_launches_the_folder_unsealed(
    home: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    reader, blocked = _layout(home, monkeypatch, layout)
    outcomes = {"refused": 0, "sealed": 0, "unsealed": 0, "failed": 0}
    loop = subprocess.Popen(
        [sys.executable, "-c", _LOOP, str(blocked)],
        stdout=subprocess.PIPE,
        cwd=home,
        start_new_session=True,
    )
    try:
        assert loop.stdout is not None and loop.stdout.readline() == b"ready\n"
        for _ in range(40):
            try:
                outcome, payload = _spawn(monkeypatch)
            except PermissionError:
                # The plan's own lookup under ``KIRO_HOME`` (the kiro MCP registry's pins)
                # met the folder unsearchable: that spawn starts nothing.
                outcomes["failed"] += 1
                continue
            if outcome == "refused":
                outcomes["refused"] += 1
            elif str(reader) in payload["readonly_dirs"]:  # type: ignore[index]
                outcomes["sealed"] += 1
            else:
                outcomes["unsealed"] += 1
    finally:
        loop.kill()
        loop.wait(timeout=10)
        blocked.chmod(0o700)
    assert outcomes["unsealed"] == 0, outcomes


@pytest.mark.parametrize("layout", LAYOUTS)
def test_one_walker_guards_the_hooks_seal(
    home: Path, monkeypatch: pytest.MonkeyPatch, layout: str
) -> None:
    """The plan's rename guards for a hooks folder come from the hooks walk alone."""
    from kiro_crew import kiro_hooks_dir, sandbox_workspace

    assert sandbox_workspace._MAX_LINK_HOPS is kiro_hooks_dir._MAX_LINK_HOPS
    reader, _blocked = _layout(home, monkeypatch, layout)
    walked: list[str] = []
    real_entries = sandbox._resolution_entries

    def recording(path: str) -> list[str]:
        walked.append(path)
        return real_entries(path)

    monkeypatch.setattr(sandbox, "_resolution_entries", recording)
    outcome, payload = _spawn(monkeypatch)
    assert outcome == "planned" and payload is not None
    assert str(reader) in payload["readonly_dirs"]
    seal = sandbox._materialize_kiro_hooks_dirs(create=False)
    assert walked and not set(walked) & set(seal.targets)
