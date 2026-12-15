"""Fixtures, markers and the sync harness shared by test_dev_fleet_app.py and its parts.

The parts are the ``test_dev_fleet_app_<topic>.py`` modules, split by behaviour. An
autouse fixture applies only in a module that imports it by name, so every one of
them imports the four autouse fixtures below.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

import kiro_crew.apps.builtins.dev_fleet.server as mod
from kiro_crew.apps.builtins.dev_fleet import repository as repository_mod
from kiro_crew.apps.builtins.dev_fleet import runtime as runtime_mod
from kiro_crew.apps.builtins.dev_fleet import worktree_ops as worktree_ops_mod

# These Dev Fleet make-live / cancel / sync / build tests assert POSIX-only
# behaviour that has no Windows equivalent: os.geteuid, the ``.venv/bin`` layout
# (vs ``.venv\\Scripts\\kirocrew.exe``) and ``/``-rooted trusted-binary paths. The
# production code is correct on Windows; only these fixtures/assertions are
# POSIX-shaped, so they are skipped under the reduced-scope backend CI that runs on
# Windows.
_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX-only Dev Fleet make-live/cancel/sync semantics",
)


@pytest.fixture(autouse=True)
def _venv_maps_to_the_synced_checkout():
    """Answer the sync's foreign-venv guard with "it maps", for tests not about it.

    Both install paths now refuse a venv that serves a DIFFERENT checkout, and
    answering that question RUNS the target interpreter — which every sync test
    here points at a path that does not exist. Stubbing both halves keeps an
    unrelated assertion from turning into an unrunnable-interpreter refusal. The
    guard's own behaviour is asserted by
    ``test_sync_refuses_a_venv_that_serves_another_checkout``, which patches it
    back to a refusal, and the logic behind it lives in ``test/test_dep_sync.py``.
    """
    from kiro_crew import dep_sync

    with (
        patch.object(dep_sync, "installed_package_origin", return_value="<stubbed>"),
        patch.object(dep_sync, "venv_not_mapped_to", return_value=None),
    ):
        yield


def _steps_json_path_from_cmd(cmd):
    """The steps-JSON file path from a runner command.

    ``cmd`` is ``[python, -I, -c, <bootstrap>, <snapshot>, <snapshot-sha256>,
    <steps_json>, <repo>, --reserved, <codes>, ...]``. The steps file is the
    SECOND positional after the snapshot path (the snapshot ends in
    ``sync_runner.py``; the argv-pinned snapshot digest sits between them).
    """
    for i, tok in enumerate(cmd):
        if isinstance(tok, str) and tok.endswith("sync_runner.py"):
            return cmd[i + 2]
    raise AssertionError("sync_runner.py snapshot not found in command — shape changed")


def _sync_steps_from_cmd(cmd):
    """Pull the structured step list back out of the runner invocation.

    The runner is not a ``-c <script>`` string; it is a snapshot of
    sync_runner.py run BY PATH, and the steps travel as a JSON FILE whose path
    is the runner's first positional argument. Read that file so the assertions
    bite on the real step list rather than on source text.
    """
    import json as _json

    steps_json_path = _steps_json_path_from_cmd(cmd)
    with open(steps_json_path, encoding="utf-8") as fh:
        return _json.load(fh)


def _install_step(steps):
    """The 'pip install' step dict from a decoded step list.

    Both branches (editable reinstall and dependency-only substitute) label
    their install step 'pip install'; the argv is what differs between them.
    """
    for st in steps:
        if st["label"] == "pip install":
            return st
    raise AssertionError("no 'pip install' step found in the step list")


def _reap_cleanup_paths(cleanup_paths) -> None:
    """Remove what the sync registered for the run's cleanup, in order.

    Mirrors the real run's cleanup loop: unlink each entry and fall back to
    rmdir, which only succeeds once the directory is empty -- so the order the
    sync registered them in (files before their directory) is what makes the
    directory go too.
    """
    for path in cleanup_paths or []:
        try:
            os.unlink(path)
        except OSError:
            try:
                os.rmdir(path)
            except OSError:
                pass


def _start_run_stub(rid: str) -> AsyncMock:
    """A stand-in for ``_start_run`` that still honours ``cleanup_paths``.

    The sync stages its runner snapshot, steps file and preflight snapshot into
    private mkdtemp directories and hands them to ``_start_run`` for removal
    when the run ends. A bare ``AsyncMock`` swallows that kwarg, so every sync
    driven through one leaves those directories behind in the temp root. Use
    this in any test that does not need to read the staged files afterwards;
    a test that does must reap them itself once it has read them.
    """

    def _run(label, cmd, **kw):
        _reap_cleanup_paths(kw.get("cleanup_paths"))
        return rid

    return AsyncMock(side_effect=_run)


#: Temp-directory prefixes the dev-fleet sync stages and ``_start_run``'s finally owns.
_STAGED_SYNC_PREFIXES = (
    "kirocrew-sync-runner-",
    "kirocrew-npm-preflight-",
    "kirocrew-dep-sync-",
)


@pytest.fixture(autouse=True)
def _sweep_staged_sync_tempdirs():
    """Backstop for sync snapshots left by a test that stubbed ``_start_run`` itself.

    ``_sync_start_locked`` stages three kinds of snapshot into the temp root -- the
    runner source plus its steps JSON, the npm preflight, and the dependency-only
    ``dep_sync`` copy -- and registers each one in the ``cleanup_paths`` list that
    ``runtime._start_run``'s ``finally`` unlinks. Stubbing ``_start_run`` stubs out
    the ONLY cleanup.

    Two mechanisms cover that, and this is the second. :func:`_start_run_stub` is
    the exact one and is preferred: it honours ``cleanup_paths``, so it removes
    precisely what the sync registered. It is only usable where the test does not
    need the staged files AFTER the call, and several tests here read the steps JSON
    out of the staged directory, so they must keep it alive across the stubbed run.
    Those reach the leak through their own inline ``AsyncMock``, and a per-test call
    they must each remember is how this came back: MEASURED with
    ``KIROCREW_TMP_PER_TEST=1``, eleven directories outlived one run of this file,
    named after six tests.

    Sweeping is sound HERE in a way a general temp sweep is not (see the residue
    rules in testing-conventions): it runs after the test has finished reading, it is
    confined to THIS run's own redirected temp base, it matches only prefixes this app
    owns, and it removes only entries absent before the test -- so a concurrent run's
    directory, which lives under its own base, can never be a candidate.
    """
    base = Path(tempfile.gettempdir())

    def staged() -> set[Path]:
        try:
            return {
                p for p in base.iterdir() if p.is_dir() and p.name.startswith(_STAGED_SYNC_PREFIXES)
            }
        except OSError:
            return set()

    before = staged()
    yield
    for path in staged() - before:
        shutil.rmtree(path, ignore_errors=True)


def _cleanup_sync_tempdirs(mock_start):
    """Delete the snapshot dirs a stubbed _start_run would have cleaned up.

    Stubbing ``_start_run`` also stubs out its ``finally`` cleanup, so the
    snapshot dirs the sync stages (the runner snapshot + steps file, the
    preflight snapshot, and the dependency-only path's dep_sync snapshot) would
    outlive the test. Remove exactly what it registered, file before directory.
    """
    if not getattr(mock_start, "call_args", None):
        return
    _reap_cleanup_paths(mock_start.call_args.kwargs.get("cleanup_paths"))


#: The main checkout the sync tests run against. Pinned rather than ambient so the
#: sync's refusal path (no checkout discovered) cannot decide their outcome.
_SYNC_REPO = "/fake/main-checkout"


#: cleanup_paths captured from the last ``_run_sync``. The harness stubs
#: ``_start_run``, so a test cannot see what the sync registered for removal any
#: other way, and asserting on it is how a leaked snapshot gets caught. The list
#: is updated in place, so a module that imports it by name reads the latest run.
_LAST_CLEANUP_PATHS: list[str] = []


async def _run_sync(mod, locked, *, prepare=None):
    """Drive _sync_start_locked with the probe stubbed.

    Returns ``(result, cmd, steps)``: the result dict, the runner command handed
    to ``_start_run`` (``None`` when the sync refused), and the decoded step
    dicts read from the steps JSON file BEFORE the harness deletes it (``None``
    on a refusal). The runner is a snapshot of sync_runner.py run by path with
    the step list in a JSON file, so assertions inspect ``cmd`` and ``steps``
    rather than script source text.

    MAIN_REPO is pinned because the sync refuses outright when no checkout was
    discovered, and these tests are about the sync's own behaviour: leaving it
    ambient makes them pass or fail on whether the HOST running them happens to
    sit in a Kiro Crew checkout. Assertions that quote the repo path must use
    ``_SYNC_REPO`` rather than reading ``mod.MAIN_REPO``.

    The venv-origin guard is answered by the module's autouse fixture; a test
    about that guard patches it back to a refusal. *prepare* replaces the identity
    stand-in for each step's spawn preparation.
    """
    repository_mod._UPSTREAM_REMOTE = "origin"
    worktree_ops_mod._SYNC_RID = None
    with (
        patch.object(repository_mod, "MAIN_REPO", _SYNC_REPO),
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value="main"),
        patch.object(worktree_ops_mod, "_venv_python", return_value=Path("/fake/.venv/bin/python")),
        patch.object(runtime_mod, "_trusted_bin", side_effect=lambda n: f"/usr/bin/{n}"),
        patch.object(worktree_ops_mod, "locked_console_scripts", return_value=locked),
        patch(
            "kiro_crew.apps.builtins.dev_fleet.worktree_ops.sandboxed_argv_async",
            side_effect=prepare or (lambda cmd, *, mode, env=None: (cmd, env or {}, None)),
        ),
        patch.object(
            runtime_mod, "_start_run", new_callable=AsyncMock, return_value="run-123"
        ) as mock_start,
    ):
        async with mod._SYNC_LOCK:
            result = await mod._sync_start_locked()
    repository_mod._UPSTREAM_REMOTE = None
    cmd = mock_start.call_args[0][1] if mock_start.call_args else None
    # Decode the steps BEFORE cleanup deletes the staged JSON file — inside
    # try/finally so a malformed file or a changed command shape cannot leave
    # the staged directories behind (the finally owns cleanup either way).
    _LAST_CLEANUP_PATHS[:] = list(
        (mock_start.call_args.kwargs.get("cleanup_paths") or []) if mock_start.call_args else []
    )
    try:
        steps = _sync_steps_from_cmd(cmd) if cmd else None
    finally:
        # Stubbing _start_run also stubs out its `finally` cleanup, so anything
        # the sync staged for removal (the runner snapshot + steps file, and
        # the dependency-only path's dep_sync snapshot) would outlive the test.
        _cleanup_sync_tempdirs(mock_start)
    return result, cmd, steps


@pytest.fixture(autouse=True)
def _reset_shutdown_admission_state():
    """``_SHUTDOWN_IN_PROGRESS`` is set by ``dev_fleet_cleanup`` and never cleared
    in production (the process exits).  In-process pytest leaks the latched True
    state into later tests that call ``_start_run`` directly, causing them to
    raise RuntimeError instead of running normally.  Reset both the flag and the
    lock around every test to mirror a fresh gateway process."""
    runtime_mod._SHUTDOWN_IN_PROGRESS = False
    runtime_mod._SHUTDOWN_ADMISSION_LOCK = asyncio.Lock()
    yield
    runtime_mod._SHUTDOWN_IN_PROGRESS = False
    runtime_mod._SHUTDOWN_ADMISSION_LOCK = asyncio.Lock()


def _pass_hook_scan_through(monkeypatch) -> None:
    """Run the backend SDK's git hook-name scan unwrapped, as on a host with no sandbox.

    The scan is real (its git check, its listing, its refusals); only the OS sandbox
    around each listing git is left out, at the chokepoint the SDK reads at call time,
    so a test that stubs the step preparation can still reach its steps on a runner
    with no sandbox backend. The steps' own preparation is NOT reached by this.
    """
    from kiro_crew import sandbox

    def _unwrapped(argv, mode="standard", *, env=None, **_kw):
        return list(argv), dict(env if env is not None else os.environ), None

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _unwrapped)


async def _sync_step_argvs(monkeypatch) -> list:
    """Run _sync with every spawn stubbed; return each step's argv, in order."""
    captured: list = []
    _pass_hook_scan_through(monkeypatch)

    async def fake_sandbox(argv, *, mode, env=None, **kw):
        captured.append(list(argv))
        return list(argv), dict(env or {}), None

    with (
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value=mod.BASE_BRANCH),
        patch.object(worktree_ops_mod, "_venv_python", return_value=Path("/fake/.venv/bin/python")),
        patch.object(runtime_mod, "_trusted_bin", side_effect=lambda n: f"/usr/bin/{n}"),
        patch.object(worktree_ops_mod, "sandboxed_argv_async", fake_sandbox),
        patch.object(runtime_mod, "_start_run", new_callable=AsyncMock, return_value="rid-steps"),
    ):
        worktree_ops_mod._SYNC_RID = None
        res = await mod._sync()
    assert res["ok"] is True
    return captured
