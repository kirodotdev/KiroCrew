"""The make-live cutover's test seams, for the tests that drive Kiro Crew's cutover.

The cutover is Kiro Crew's (:mod:`kiro_crew.gateway_cutover`), reached here through
``gateway_cutover_facade``, which patches a name every owner reads. ``_stub_make_live``
registers the worktree a test makes live, and the cutover's target check accepts exactly
the registered paths. Plain module, never collected.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import gateway_cutover_facade as cutover_mod
import pytest

from kiro_crew.gateway_cutover import host_tools
from kiro_crew.gateway_cutover import target as cutover_target_mod
from kiro_crew.service import gateway_identity


def simulate_live_platform(monkeypatch, platform: str) -> None:
    """Pin the platform the make-live code and ``live_target`` both see.

    ``cutover_mod.sys`` is replaced by a mock, but ``live_target`` keeps its own
    ``sys`` binding, and ``live_target.target_bin`` picks ``.venv/Scripts/kirocrew.exe``
    or ``.venv/bin/kirocrew`` from it. Patching only ``cutover_mod`` leaves a simulated
    Linux or macOS checkout validated against the host layout, which a Windows host
    rejects. The namespace copies the real ``sys`` attributes (``argv``, ``stderr``)
    and overrides only ``platform``; the real ``sys`` module is never mutated.
    """
    monkeypatch.setattr(cutover_mod, "sys", MagicMock(platform=platform))
    real = cutover_mod.live_target.sys
    namespace = SimpleNamespace(
        **{k: getattr(real, k) for k in dir(real) if not k.startswith("__")}
    )
    namespace.platform = platform
    monkeypatch.setattr(cutover_mod.live_target, "sys", namespace)


@pytest.fixture(autouse=True)
def _reset_make_live_committed_latch():
    """``_MAKE_LIVE_COMMITTED`` is a process-local latch: once a real cutover
    schedules a restart it refuses all further cutovers for the process's life.
    In-process pytest would leak that latched state into later tests, so reset
    it around every test to mirror a fresh gateway process."""
    cutover_mod._MAKE_LIVE_COMMITTED = False
    cutover_mod._RESTORE_RESTART_PENDING = False
    yield
    cutover_mod._MAKE_LIVE_COMMITTED = False
    cutover_mod._RESTORE_RESTART_PENDING = False


def _target_check(*known: Path):
    """A stand-in for ``target.verify_cutover_target`` that knows exactly *known*.

    A path that resolves to one of them is a target, and any other path is
    ``unknown_path``, as a path the repository's worktree list does not name is. The
    paths resolve off the event loop, as the check's own walk does.
    """

    def _select(path: str) -> Path | None:
        want = Path(path).resolve()
        return next((wt for wt in known if wt.resolve() == want), None)

    async def _check(path: str) -> tuple[Path | None, str, str]:
        if not path or "\x00" in path:
            return None, "unknown_path", f"invalid path: {path!r}"
        try:
            found = await asyncio.get_running_loop().run_in_executor(None, _select, path)
        except (OSError, ValueError, RuntimeError):
            return None, "unknown_path", f"invalid path: {path!r}"
        if found is None:
            return None, "unknown_path", f"path is not a known worktree: {path!r}"
        return found, "", ""

    return _check


@pytest.fixture(autouse=True)
def _cutover_targets_the_stubbed_worktree(_floor_monkeypatch):
    """Answer the cutover's target check from the worktree ``_stub_make_live`` names.

    Core's cutover asks the gateway's own check (``target.verify_cutover_target``),
    which runs the trusted git against the checkout the gateway runs from. These tests
    shape their targets through ``_stub_make_live``, which hands the check its
    worktree; until a test does, the check knows no path. The check itself is pinned
    by ``test_gateway_cutover_target.py``.
    """
    _floor_monkeypatch.setattr(cutover_target_mod, "verify_cutover_target", _target_check())


def _mk_make_live_wt(tmp_path, *, venv: bool = False, dist: bool = False, venv_exec: bool = True):
    """Build a fake worktree dir with optional .venv/bin/kirocrew and built dist.

    When ``venv`` is set the fake ``.venv/bin/kirocrew`` is created **executable**
    (``venv_exec=True``, the realistic provisioned state that passes the make-live
    exec-bit gate); pass ``venv_exec=False`` to simulate a present-but-non-executable
    binary (the ``venv_not_executable`` case)."""
    wt = tmp_path / "kirocrew-wt-feat"
    wt.mkdir(parents=True, exist_ok=True)
    if venv:
        vb = wt / ".venv" / "bin"
        vb.mkdir(parents=True, exist_ok=True)
        kcbin = vb / "kirocrew"
        kcbin.write_text("#!/bin/sh\n")
        kcbin.chmod(0o755 if venv_exec else 0o644)
    if dist:
        dd = wt / "src" / "kiro_crew" / "static" / "dist"
        dd.mkdir(parents=True, exist_ok=True)
        (dd / "index.html").write_text("<html></html>")
    return wt


def _assert_sandboxed(path, what: str, sandbox_root) -> None:
    """Fail loudly when a host-mutating make-live seam resolves outside the sandbox.

    The seams below decide WHERE the cutover writes and WHAT it executes. If one is
    left unpatched the production code is correct and does exactly what it is told —
    against the developer's own machine: it rewrites the live gateway's systemd
    drop-in to point at a pytest tmpdir and restarts the unit, which then fails
    203/EXEC on every boot once the tmpdir is reaped. Asserting containment here
    makes the next missed seam fail inside the test instead of taking down the host.

    *sandbox_root* is THIS test's own directory, not a generic temp root. The
    distinction is the whole strength of the check: "somewhere under the system temp
    dir" is satisfied by any tmp path at all, whereas "inside the tree this test
    built" is satisfied only by the redirect actually taking effect. It also stops the
    assertion depending on where ``tempfile`` happens to be rooted, which the suite's
    isolation floor now controls.
    """
    resolved = Path(path).resolve()
    root = Path(sandbox_root).resolve()
    assert root == resolved or root in resolved.parents, (
        f"{what} resolved OUTSIDE the temp sandbox: {resolved}. A test that reaches "
        f"the cutover path must never touch a real host path."
    )
    assert (
        Path.home() / ".config"
    ).resolve() not in resolved.parents, (
        f"{what} resolved inside the real user config dir: {resolved}"
    )


def _stub_make_live(
    monkeypatch,
    wt,
    *,
    live=None,
    in_pod=False,
    unit_status="ok",
    platform="linux",
    pointer_dir=None,
):
    """Wire the make-live seams: *wt* is a known target, pod/live/unit state
    fixed. ``unit_status`` stubs _live_user_unit_status so tests never depend on
    the host's real systemd --user state.

    ``pointer_dir`` isolates the live-target pointer: when set (a tmp_path
    sub-directory), ``live_target.pointer_path`` returns a file inside it so no
    test ever reads or writes the real data home. Every test that reaches the
    cutover path MUST pass this.

    The service-definition and command seams are isolated **unconditionally**,
    because forgetting them is not a test failure — it is a live-host outage.
    ``_dropin_path`` otherwise resolves ``$XDG_CONFIG_HOME``/``~/.config`` and
    ``host_tools.run_tool`` otherwise runs the real ``systemctl --user``, so a test reaching
    the cutover path would repoint and restart the developer's own gateway at a
    tmpdir. Both are redirected under *wt*'s parent and containment-asserted; a
    test that needs to observe or shape them re-patches after this call, which
    wins because it is applied later.

    ``platform`` pins the service backend (default systemd). Without it these
    assertions silently follow the HOST's platform: the same test would check a
    systemd drop-in on Linux and a launchd agent on macOS. Pinning keeps every
    systemd expectation deterministic everywhere, and the launchd twins pin
    ``"darwin"`` explicitly.
    """
    simulate_live_platform(monkeypatch, platform)
    tool = "/usr/bin/systemctl" if platform == "linux" else "/bin/launchctl"
    monkeypatch.setattr(cutover_mod, "shutil", MagicMock(which=MagicMock(return_value=tool)))
    monkeypatch.setattr(cutover_target_mod, "verify_cutover_target", _target_check(Path(str(wt))))
    monkeypatch.setattr(cutover_mod, "_live_worktree_path", AsyncMock(return_value=live))
    monkeypatch.setattr(cutover_mod, "_in_pod", lambda: in_pod)
    monkeypatch.setattr(cutover_mod, "_live_user_unit_status", AsyncMock(return_value=unit_status))
    # It asks the host's own service manager.
    monkeypatch.setattr(gateway_identity, "restart_hits_another_gateway", lambda: False)
    sandbox_root = Path(wt).parent
    sandbox_dropin = (
        sandbox_root / "_systemd" / f"{cutover_mod._live_gateway_unit()}.d" / "make-live.conf"
    )
    _assert_sandboxed(sandbox_dropin, "_dropin_path", sandbox_root)
    monkeypatch.setattr(cutover_mod, "_dropin_path", lambda: sandbox_dropin)
    monkeypatch.setattr(host_tools, "run_tool", AsyncMock(return_value=(0, "", "")))
    # Prove the redirect actually took: a rename of the production symbol would
    # otherwise leave the real path live while every test still looked green.
    _assert_sandboxed(cutover_mod._dropin_path(), "patched _dropin_path()", sandbox_root)
    if pointer_dir is not None:
        pointer_dir.mkdir(parents=True, exist_ok=True)
        ptr_file = pointer_dir / "live_target.json"
        monkeypatch.setattr(cutover_mod.live_target, "pointer_path", lambda: ptr_file)
    if platform == "darwin":
        monkeypatch.setattr(
            cutover_mod.gateway_service, "restart_contract_current", lambda _path: True
        )
        monkeypatch.setattr(
            cutover_mod.gateway_service, "loaded_restart_contract_current", lambda _out: True
        )


def _checkout(root: Path) -> Path:
    """A directory ``live_target.validate`` accepts: an executable venv entry point
    and ``src/kiro_crew``."""
    kcbin = root / ".venv" / "bin" / "kirocrew"
    kcbin.parent.mkdir(parents=True)
    kcbin.write_text("#!/bin/sh\n")
    kcbin.chmod(0o755)
    (root / "src" / "kiro_crew").mkdir(parents=True)
    return root
