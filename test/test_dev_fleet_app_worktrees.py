"""Dev Fleet worktree discovery, prune verdicts and removal guards.

Covers ``git worktree list --porcelain`` parsing, the merged / prunable verdicts,
the squash-safe removal race guard, the pod HOME reclamation a removal performs, and
the upstream-remote resolution the sync and the verdicts share.
"""

from __future__ import annotations

import sys
import textwrap
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from dev_fleet_app_helpers import _reset_shutdown_admission_state  # noqa: F401 - fixture
from dev_fleet_app_helpers import _sweep_staged_sync_tempdirs  # noqa: F401 - fixture
from dev_fleet_app_helpers import _venv_maps_to_the_synced_checkout  # noqa: F401 - fixture
from dev_fleet_host_fixtures import backend_pointer_fixture  # noqa: F401 - fixture
from dev_fleet_pod_cli_helpers import _pod_cli_reads_the_runtime  # noqa: F401 - fixture

import kiro_crew.apps.builtins.dev_fleet.server as mod
from kiro_crew import gateway_lock
from kiro_crew.apps.builtins.dev_fleet import fleet_state as fleet_state_mod
from kiro_crew.apps.builtins.dev_fleet import pod_cli as pod_cli_mod
from kiro_crew.apps.builtins.dev_fleet import repository as repository_mod
from kiro_crew.apps.builtins.dev_fleet import runtime as runtime_mod
from kiro_crew.apps.builtins.dev_fleet import worktree_ops as worktree_ops_mod
from kiro_crew.pod import runtime as pinned_rt
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import async_wait_until

# Removal and the fleet payload run in the backend: their pointer reads go to Kiro
# Crew's route, which names nothing live or staged unless a test says so.
pytestmark = pytest.mark.usefixtures("backend_pointer")


# --- worktree porcelain parsing ---
def test_parse_worktree_porcelain_basic():
    from kiro_crew.apps.builtins.dev_fleet.server import _parse_worktree_porcelain

    raw = textwrap.dedent("""\
        worktree /home/user/kirocrew
        HEAD abc1234567890abcdef1234567890abcdef123456
        branch refs/heads/main

        worktree /home/user/kirocrew-wt-feature-x
        HEAD def4567890abcdef1234567890abcdef12345678
        branch refs/heads/feature-x

        worktree /home/user/kirocrew-wt-detached
        HEAD 1234567890abcdef1234567890abcdef12345678
        detached

    """)
    entries = _parse_worktree_porcelain(raw)
    assert len(entries) == 3
    assert entries[0]["path"] == "/home/user/kirocrew"
    assert entries[0]["branch"] == "main"
    assert entries[1]["path"] == "/home/user/kirocrew-wt-feature-x"
    assert entries[1]["branch"] == "feature-x"
    assert entries[2]["branch"] is None  # detached


def test_parse_worktree_porcelain_empty():
    from kiro_crew.apps.builtins.dev_fleet.server import _parse_worktree_porcelain

    assert _parse_worktree_porcelain("") == []


def test_parse_worktree_porcelain_captures_locked():
    """`locked` marks a tree git will refuse to remove.

    It matters that this is parsed rather than discovered from git's stderr:
    `worktree remove` reports the lock LAST, after any pre-removal cleanup has
    already run, so a removal path that only learns about it from the failure
    has already destroyed whatever it cleaned.
    """
    from kiro_crew.apps.builtins.dev_fleet.server import _parse_worktree_porcelain

    raw = textwrap.dedent("""\
        worktree /home/user/kirocrew
        HEAD abc1234567890abcdef1234567890abcdef123456
        branch refs/heads/main

        worktree /home/user/kirocrew-wt-held
        HEAD def4567890abcdef1234567890abcdef12345678
        branch refs/heads/held
        locked keeping this for the repro

        worktree /home/user/kirocrew-wt-bare-lock
        HEAD def4567890abcdef1234567890abcdef12345678
        detached
        locked
    """)
    entries = _parse_worktree_porcelain(raw)
    assert len(entries) == 3
    assert "locked" not in entries[0]
    assert entries[1]["locked"] == "keeping this for the repro"
    # a bare `locked` line still marks the tree, with a placeholder reason
    assert entries[2]["locked"] == "unknown"


def test_parse_worktree_porcelain_captures_prunable():
    """`prunable` marks a record whose checkout directory is gone."""
    from kiro_crew.apps.builtins.dev_fleet.server import _parse_worktree_porcelain

    raw = textwrap.dedent("""\
        worktree /home/user/kirocrew
        HEAD abc1234567890abcdef1234567890abcdef123456
        branch refs/heads/main

        worktree /home/user/kirocrew-wt-deleted
        HEAD def4567890abcdef1234567890abcdef12345678
        branch refs/heads/gone
        prunable gitdir file points to non-existent location

        worktree /home/user/kirocrew-wt-bare-flag
        HEAD def4567890abcdef1234567890abcdef12345678
        detached
        prunable

    """)
    entries = _parse_worktree_porcelain(raw)
    assert len(entries) == 3
    assert "prunable" not in entries[0]
    assert entries[1]["prunable"] == "gitdir file points to non-existent location"
    # A bare `prunable` line (no reason) must still register as prunable.
    assert entries[2]["prunable"] == "unknown"


@pytest.mark.asyncio
async def test_discover_worktrees_drops_prunable():
    """A `rm -rf`'d worktree must not appear in the fleet.

    git keeps reporting the admin record until `git worktree prune` runs, so
    without this filter the ghost row survives every refresh.
    """
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    stdout = textwrap.dedent("""\
        worktree /home/user/kirocrew
        HEAD abc1234567890abcdef1234567890abcdef123456
        branch refs/heads/main

        worktree /home/user/kirocrew-wt-alive
        HEAD def4567890abcdef1234567890abcdef12345678
        branch refs/heads/alive

        worktree /home/user/kirocrew-wt-deleted
        HEAD 1234567890abcdef1234567890abcdef12345678
        branch refs/heads/deleted
        prunable gitdir file points to non-existent location

    """)
    with patch.object(runtime_mod, "_run_cmd", new=AsyncMock(return_value=(0, stdout, ""))):
        entries = await mod._discover_worktrees()
    paths = [e["path"] for e in entries]
    assert paths == ["/home/user/kirocrew", "/home/user/kirocrew-wt-alive"]
    assert entries[0]["is_main"] is True
    assert entries[1]["is_main"] is False


@pytest.mark.asyncio
async def test_discover_worktrees_keeps_prunable_main():
    """The primary checkout anchors is_main and is never filtered out."""
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    stdout = textwrap.dedent("""\
        worktree /home/user/kirocrew
        HEAD abc1234567890abcdef1234567890abcdef123456
        branch refs/heads/main
        prunable gitdir file points to non-existent location

        worktree /home/user/kirocrew-wt-alive
        HEAD def4567890abcdef1234567890abcdef12345678
        branch refs/heads/alive

    """)
    with patch.object(runtime_mod, "_run_cmd", new=AsyncMock(return_value=(0, stdout, ""))):
        entries = await mod._discover_worktrees()
    assert [e["path"] for e in entries] == [
        "/home/user/kirocrew",
        "/home/user/kirocrew-wt-alive",
    ]
    assert entries[0]["is_main"] is True


# --- PR status ---
def test_pr_status_merged():
    from kiro_crew.apps.builtins.dev_fleet.server import _is_pr_merged

    assert _is_pr_merged({"state": "MERGED", "number": 42}) is True
    assert _is_pr_merged({"state": "OPEN", "number": 42}) is False
    assert _is_pr_merged(None) is False
    assert _is_pr_merged({}) is False


# --- shipped detection (git cherry parsing) ---
@pytest.mark.asyncio
async def test_git_ahead_counts_plus_lines():
    from kiro_crew.apps.builtins.dev_fleet.server import _git_ahead

    cherry_output = "+ abc1234\n+ def5678\n- ghi9012\n"
    with patch(
        "kiro_crew.apps.builtins.dev_fleet.repository._git", new_callable=AsyncMock
    ) as mock_git:
        mock_git.return_value = cherry_output
        result = await _git_ahead("/fake/path")
    assert result == 2


@pytest.mark.asyncio
async def test_git_ahead_returns_none_on_failure():
    from kiro_crew.apps.builtins.dev_fleet.server import _git_ahead

    with patch(
        "kiro_crew.apps.builtins.dev_fleet.repository._git", new_callable=AsyncMock
    ) as mock_git:
        mock_git.return_value = None
        result = await _git_ahead("/fake/path")
    assert result is None


# --- prunable verdict ---
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ahead, head",
    [
        pytest.param(3, "a" * 40, id="clean"),
        # a squash merge leaves git cherry non-empty (ahead>0)
        pytest.param(5, "b" * 40, id="squash_sim"),
    ],
)
async def test_prunable_merged(ahead, head):
    """PR merged + clean -> ok:true whatever the ahead count (squash-safe)."""
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    with (
        patch.object(
            fleet_state_mod,
            "_pr_status_cached",
            new_callable=AsyncMock,
            return_value={"state": "MERGED"},
        ),
        patch.object(
            repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=ahead
        ),
        patch.object(repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=False),
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value=head),
        patch.object(
            fleet_state_mod, "_fetch_pr_head_oid", new_callable=AsyncMock, return_value=head
        ),
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    ):
        v = await mod._prunable("/fake/path", "feat-branch")
    assert v["ok"] is True
    assert v["code"] == "merged"


@pytest.mark.asyncio
async def test_prunable_merged_dirty_rejected():
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    with (
        patch.object(
            fleet_state_mod,
            "_pr_status_cached",
            new_callable=AsyncMock,
            return_value={"state": "MERGED"},
        ),
        patch.object(repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=3),
        patch.object(repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=True),
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    ):
        v = await mod._prunable("/fake/path", "feat-branch")
    assert v["ok"] is False
    assert v["code"] == "merged_dirty"


@pytest.mark.asyncio
async def test_prunable_active_unmerged():
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    with (
        patch.object(
            fleet_state_mod,
            "_pr_status_cached",
            new_callable=AsyncMock,
            return_value={"state": "OPEN"},
        ),
        patch.object(repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=5),
        patch.object(repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=False),
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    ):
        v = await mod._prunable("/fake/path", "feat-branch")
    assert v["ok"] is False
    assert v["code"] == "active"


# --- removal race guard (squash-safe: OID comparison) ---
@pytest.mark.asyncio
async def test_remove_refuses_when_branch_oid_diverged():
    """Squash-safe race guard: branch OID != PR headRefOid -> refuse removal."""
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    full_head = "a" * 40
    cache = AsyncMock(return_value={"state": "MERGED"})
    git = AsyncMock(return_value=full_head)
    with (
        patch.object(
            repository_mod,
            "_find_worktree",
            new_callable=AsyncMock,
            return_value=({"path": "/fake/wt", "branch": "feat-x", "is_main": False}, None),
        ),
        patch.object(repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=False),
        patch.object(fleet_state_mod, "_pr_status_cached", cache),
        patch.object(repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=3),
        patch.object(repository_mod, "_git", git),
        patch.object(
            fleet_state_mod, "_fetch_pr_head_oid", new_callable=AsyncMock, return_value="b" * 40
        ),
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    ):
        result = await mod._worktree_remove("feat-x", force=False)
    assert result["ok"] is False
    assert "OID diverged" in result["error"]
    git.assert_any_await("/fake/wt", "rev-parse", "HEAD")
    cache.assert_awaited_once_with("feat-x", full_head)


@pytest.mark.asyncio
async def test_remove_succeeds_when_oid_matches():
    """Squash-safe race guard passes when OIDs match."""
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    with (
        patch.object(
            repository_mod,
            "_find_worktree",
            new_callable=AsyncMock,
            return_value=({"path": "/fake/wt", "branch": "feat-x", "is_main": False}, None),
        ),
        patch.object(repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=False),
        patch.object(
            fleet_state_mod,
            "_pr_status_cached",
            new_callable=AsyncMock,
            return_value={"state": "MERGED"},
        ),
        patch.object(repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=3),
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value="aaa1111"),
        patch.object(
            fleet_state_mod, "_fetch_pr_head_oid", new_callable=AsyncMock, return_value="aaa1111"
        ),
        patch.object(runtime_mod, "_load_cfg", return_value=None),
        patch.object(runtime_mod, "_POD_AVAILABLE", False),
        patch.object(runtime_mod, "_run_cmd", new_callable=AsyncMock, return_value=(0, "", "")),
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    ):
        result = await mod._worktree_remove("feat-x", force=False)
    assert result["ok"] is True


# --- session bus graceful degradation ---
@pytest.mark.asyncio
async def test_remove_proceeds_when_session_bus_absent():
    """An absent backend is checked off-loop and leaves no live pod to protect."""
    import kiro_crew.apps.builtins.dev_fleet.server as mod
    from kiro_crew.pod.runtime import PodBackendAbsent

    event_loop_thread = threading.get_ident()
    backend_threads: list[int] = []

    def absent_backend() -> None:
        backend_threads.append(threading.get_ident())
        raise PodBackendAbsent("no session bus")

    with (
        patch.object(
            repository_mod,
            "_find_worktree",
            new_callable=AsyncMock,
            return_value=({"path": "/fake/wt", "branch": "feat-x", "is_main": False}, None),
        ),
        patch.object(repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=False),
        patch.object(
            fleet_state_mod,
            "_pr_status_cached",
            new_callable=AsyncMock,
            return_value={"state": "MERGED"},
        ),
        patch.object(repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=1),
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value="aaa1111"),
        patch.object(
            fleet_state_mod, "_fetch_pr_head_oid", new_callable=AsyncMock, return_value="aaa1111"
        ),
        patch.object(runtime_mod, "_load_cfg", return_value=object()),
        patch.object(runtime_mod, "_POD_AVAILABLE", True),
        patch.object(pinned_rt, "require_backend", side_effect=absent_backend),
        patch.object(runtime_mod, "_run_cmd", new_callable=AsyncMock, return_value=(0, "", "")),
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    ):
        result = await mod._worktree_remove("feat-x", force=False)
    assert result["ok"] is True
    assert len(backend_threads) == 2
    assert all(thread != event_loop_thread for thread in backend_threads)


@pytest.mark.asyncio
async def test_remove_refuses_stale_explicit_bus_address(monkeypatch):
    """A stale explicit bus address must never authorize worktree removal."""
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    detail = "Failed to connect to bus: No such file or directory"
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/4242/stale-bus")
    with (
        patch.object(
            repository_mod,
            "_find_worktree",
            new_callable=AsyncMock,
            return_value=({"path": "/fake/wt", "branch": "feat-x", "is_main": False}, None),
        ),
        patch.object(repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=False),
        patch.object(
            fleet_state_mod,
            "_pr_status_cached",
            new_callable=AsyncMock,
            return_value={"state": "MERGED"},
        ),
        patch.object(repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=1),
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value="aaa1111"),
        patch.object(
            fleet_state_mod, "_fetch_pr_head_oid", new_callable=AsyncMock, return_value="aaa1111"
        ),
        patch.object(runtime_mod, "_load_cfg", return_value=object()),
        patch.object(runtime_mod, "_POD_AVAILABLE", True),
        patch.object(pinned_rt, "IS_MACOS", False),
        patch.object(pinned_rt, "IS_WINDOWS", False),
        patch.object(pinned_rt, "IS_LINUX", True),
        patch.object(pinned_rt.shutil, "which", return_value="/usr/bin/systemctl"),
        patch.object(
            pinned_rt.platform_compat,
            "trusted_system_bin",
            return_value="/usr/bin/systemctl",
        ),
        patch.object(
            pinned_rt,
            "_run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr=detail),
        ),
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    ):
        result = await mod._worktree_remove("feat-x", force=False)
    assert result["ok"] is False
    assert "cannot verify pod backend" in result["error"]
    assert detail in result["error"]


@pytest.mark.asyncio
async def test_remove_still_fails_on_non_pod_exceptions():
    """Non-PodError exceptions (e.g. OSError, TimeoutError) still refuse removal."""
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    with (
        patch.object(
            repository_mod,
            "_find_worktree",
            new_callable=AsyncMock,
            return_value=({"path": "/fake/wt", "branch": "feat-x", "is_main": False}, None),
        ),
        patch.object(repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=False),
        patch.object(
            fleet_state_mod,
            "_pr_status_cached",
            new_callable=AsyncMock,
            return_value={"state": "MERGED"},
        ),
        patch.object(repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=1),
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value="aaa1111"),
        patch.object(
            fleet_state_mod, "_fetch_pr_head_oid", new_callable=AsyncMock, return_value="aaa1111"
        ),
        patch.object(runtime_mod, "_load_cfg", return_value=object()),
        patch.object(runtime_mod, "_POD_AVAILABLE", True),
        patch.object(pinned_rt, "require_backend", return_value=None),
        patch.object(pinned_rt, "active_names", side_effect=OSError("disk on fire")),
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    ):
        result = await mod._worktree_remove("feat-x", force=False)
    assert result["ok"] is False
    assert "cannot verify pod state" in result["error"]


# --- the pod a removal stops, and the HOME it reclaims ---
class _Pods:
    """``pod_cli.listing`` as one host answers it: the running pods and the homes left behind.

    *orphans* is the ``--orphans`` rows, or ``None`` for a pod root that ``pod ls --json
    --orphans`` refused to list. Every call is recorded, with the flags it asked for.
    """

    def __init__(self, running=(), orphans=()):
        self.running = set(running)
        self.orphans = orphans
        self.calls: list[dict] = []

    async def __call__(self, *, orphans: bool = False, usage: bool = False):
        self.calls.append({"orphans": orphans, "usage": usage})
        rows = None if not orphans or self.orphans is None else tuple(self.orphans)
        return pod_cli_mod.PodListing({n: {"name": n} for n in sorted(self.running)}, rows)


def _orphan(unused=True, name="feat-x"):
    return {"name": name, "home": f"/pods/{name}", "age": 5, "unused": unused}


def _report(outcome, *, pin="pinned", refused=None, had_home=None, error=None):
    return pod_cli_mod.DownReport(
        outcome=outcome, pin=pin, refused=refused, had_home=had_home, error=error
    )


def _pin_refusal(pin):
    """``pod down --json --expect-checkout``'s refusal on the pin, before anything stopped."""
    return _report(
        "failed", pin=pin, refused="expect_checkout", error=f"the pin is {pin}, not /fake/wt"
    )


def _down(pods, report):
    """A ``pod_cli.down`` answering *report*; a done one leaves *pods* without the name."""

    async def down(name, expected_checkout, *, expect_missing=False, timeout):
        if report.done:
            pods.running.discard(name)
        return report

    return AsyncMock(side_effect=down)


def _remove_stubs(pod_root, **extra):
    """The guard stack every ``_worktree_remove`` pod-path test needs.

    *pod_root* is the test's own ``tmp_path``: ``pod status --json`` names the HOME
    under it, so nothing a test creates there outlives it. By default no pod runs, no
    home is left behind, and a ``pod down`` fails the test.

    Returns the context managers so each test only states the pod-state patches
    it is actually about. A key present in *extra* REPLACES the default of the
    same name rather than stacking a second patch on the same attribute, so a
    test that overrides ``backend`` gets exactly one ``require_backend`` patch.
    """
    base = {
        "find": patch.object(
            repository_mod,
            "_find_worktree",
            new_callable=AsyncMock,
            return_value=({"path": "/fake/wt", "branch": "feat-x", "is_main": False}, None),
        ),
        "dirty": patch.object(
            repository_mod, "_real_dirty", new_callable=AsyncMock, return_value=False
        ),
        "pr": patch.object(
            fleet_state_mod,
            "_pr_status_cached",
            new_callable=AsyncMock,
            return_value={"state": "MERGED"},
        ),
        "own": patch.object(
            repository_mod, "_own_commits_count", new_callable=AsyncMock, return_value=1
        ),
        "git": patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value="aaa1111"),
        "head": patch.object(
            fleet_state_mod, "_fetch_pr_head_oid", new_callable=AsyncMock, return_value="aaa1111"
        ),
        "cfg": patch.object(
            runtime_mod,
            "_load_cfg",
            return_value=SimpleNamespace(pod_root=pod_root, home_dir=lambda n: pod_root / n),
        ),
        "avail": patch.object(runtime_mod, "_POD_AVAILABLE", True),
        "backend": patch.object(pinned_rt, "require_backend", return_value=None),
        "listing": patch.object(pod_cli_mod, "listing", _Pods()),
        "down": patch.object(
            pod_cli_mod, "down", AsyncMock(side_effect=AssertionError("unexpected pod down"))
        ),
        "run": patch.object(
            runtime_mod, "_run_cmd", new_callable=AsyncMock, return_value=(0, "", "")
        ),
        "upstream": patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
    }
    base.update(extra)
    return list(base.values())


async def _remove_with(tmp_path, pods, down=None, **extra):
    """``_worktree_remove("feat-x")`` against *pods*, with *down* as ``pod_cli.down``."""
    stubs = {"listing": patch.object(pod_cli_mod, "listing", pods), **extra}
    if down is not None:
        stubs["down"] = patch.object(pod_cli_mod, "down", down)
    with ExitStack() as stack:
        for cm in _remove_stubs(tmp_path, **stubs):
            stack.enter_context(cm)
        return await mod._worktree_remove("feat-x", force=False)


def _down_args(down):
    """The ``(name, checkout, expect_missing, timeout)`` of each ``pod down`` *down* ran."""
    return [
        (c.args[0], c.args[1], c.kwargs.get("expect_missing", False), c.kwargs["timeout"])
        for c in down.await_args_list
    ]


@pytest.mark.asyncio
async def test_remove_stops_an_active_pod_through_one_pod_down(tmp_path):
    """A running pod is stopped by ``pod down --json --expect-checkout <this checkout>``.

    The CLI compares the pin and tears down in one hold of the name lock, so the
    worktree path is the expected checkout. Reported as a stop, never as a reclaim.
    """
    pods = _Pods(running={"feat-x"})
    down = _down(pods, _report("stopped", had_home=True))
    result = await _remove_with(tmp_path, pods, down)

    assert result["ok"] is True, result
    assert (result["stopped_pod"], result["reclaimed_pod_home"]) == (True, False)
    assert _down_args(down) == [
        ("feat-x", "/fake/wt", False, worktree_ops_mod._POD_DOWN_TIMEOUT_SECS)
    ]
    assert pods.calls[0] == {"orphans": True, "usage": False}


#: Each ``pod down`` answer on the active path that is not ``stopped`` or ``reclaimed``,
#: and the refusal it becomes. A pin refusal refuses here whatever the pin is: a running
#: pod this checkout cannot be shown to own is never stopped.
_ACTIVE_REFUSALS = [
    (
        _pin_refusal("pinned"),
        "refusing pod shutdown: pod down ended failed: the pin is pinned, not /fake/wt",
    ),
    (
        _pin_refusal("absent"),
        "refusing pod shutdown: pod down ended failed: the pin is absent, not /fake/wt",
    ),
    (
        _pin_refusal("unset"),
        "refusing pod shutdown: pod down ended failed: the pin is unset, not /fake/wt",
    ),
    (
        _pin_refusal("unreadable"),
        "refusing pod shutdown: pod down ended failed: the pin is unreadable, not /fake/wt",
    ),
    (
        _report("handed_over", error="a new pod claimed the name"),
        "refusing removal: pod down ended handed_over: a new pod claimed the name",
    ),
    (
        _report("failed", error="the unit did not stop"),
        "pod shutdown failed: pod down ended failed: the unit did not stop",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("report", "error"), _ACTIVE_REFUSALS)
async def test_remove_of_an_active_pod_refuses_every_answer_but_a_stop(tmp_path, report, error):
    pods = _Pods(running={"feat-x"})
    result = await _remove_with(tmp_path, pods, _down(pods, report))

    assert result == {"ok": False, "error": error}


@pytest.mark.asyncio
async def test_remove_refuses_a_pod_still_listed_after_its_stop(tmp_path):
    """The CLI's answer is not the proof: the pod must be gone from ``pod ls`` too."""
    pods = _Pods(running={"feat-x"})
    down = AsyncMock(return_value=_report("stopped", had_home=True))
    result = await _remove_with(tmp_path, pods, down)

    assert result == {"ok": False, "error": "pod still active after shutdown"}


@pytest.mark.asyncio
async def test_remove_refuses_when_the_stop_cannot_be_verified(tmp_path):
    pods = _Pods(running={"feat-x"})

    async def listing(*, orphans=False, usage=False):
        if pods.calls:
            raise pod_cli_mod.PodCliError("pod ls timed out")
        return await pods(orphans=orphans, usage=usage)

    result = await _remove_with(tmp_path, listing, _down(pods, _report("stopped")))

    assert result == {"ok": False, "error": "cannot verify pod shutdown: pod ls timed out"}


@pytest.mark.asyncio
async def test_remove_refuses_when_pod_down_gives_no_answer(tmp_path):
    """A teardown that DIES mid-flight (a stop that timed out against a still-activating
    unit) is the state in which removing the checkout is unsafe, on both paths."""
    down = AsyncMock(side_effect=pod_cli_mod.PodCliError("pod down exited -1"))
    for pods in (_Pods(running={"feat-x"}), _Pods(orphans=[_orphan()])):
        result = await _remove_with(tmp_path, pods, down)
        assert result == {"ok": False, "error": "cannot verify pod state: pod down exited -1"}


@pytest.mark.asyncio
async def test_remove_leaves_a_home_the_listing_does_not_name_alone(tmp_path):
    """No ``--orphans`` row for this name: nothing of it is left behind, so no ``pod down``.

    Covers the HOME that does not exist at all and the name ``pod ls`` leaves out (a link,
    a macOS name mid-``up`` whose plist marks it installed).
    """
    result = await _remove_with(tmp_path, _Pods(orphans=[_orphan(name="other-wt")]))

    assert result["ok"] is True, result
    assert (result["stopped_pod"], result["reclaimed_pod_home"]) == (False, False)


@pytest.mark.skipif(sys.platform != "linux", reason="only systemd judges a HOME by its use")
@pytest.mark.asyncio
async def test_remove_refuses_while_a_gateway_outside_the_unit_serves_the_home(tmp_path):
    """No unit runs the pod, so the HOME is left behind, and a gateway still holds it.

    That gateway may serve from this checkout, so the checkout stays. ``unused`` is the
    pinned Kiro Crew's own judgment of the real HOME, as ``pod ls --orphans`` makes it.
    """
    from kiro_crew.pod import home_liveness

    home = tmp_path / "feat-x"
    home.mkdir()
    pods = _Pods()

    async def listing(*, orphans=False, usage=False):
        pods.orphans = [_orphan(unused=home in home_liveness.unused([home]))]
        return await pods(orphans=orphans, usage=usage)

    with gateway_lock.GatewayLock(home):  # stands in for a gateway run outside the unit
        result = await _remove_with(tmp_path, listing)

    assert result == {
        "ok": False,
        "error": (
            "refusing removal: the HOME of pod 'feat-x' is still in use outside its unit "
            "(a gateway started by hand?); stop it, then retry"
        ),
    }
    assert home.is_dir()


@pytest.mark.asyncio
async def test_remove_refuses_a_listed_home_something_still_uses(tmp_path):
    """A row with ``unused`` false refuses without a ``pod down``, on every platform."""
    result = await _remove_with(tmp_path, _Pods(orphans=[_orphan(unused=False)]))

    assert result["ok"] is False
    assert "HOME of pod 'feat-x' is still in use outside its unit" in result["error"]


#: Each ``pod down`` answer for a listed, unused HOME, and what the removal does: go on
#: (with what it reports), or refuse. A pin refusal for a pin that is not this checkout's
#: leaves the HOME and goes on: the listing already saw nothing using it.
_LISTED_TEARDOWNS = [
    (_report("reclaimed", had_home=True), {"stopped_pod": False, "reclaimed_pod_home": True}),
    (_report("reclaimed", had_home=False), {"stopped_pod": False, "reclaimed_pod_home": False}),
    (_report("stopped", had_home=True), {"stopped_pod": True, "reclaimed_pod_home": False}),
    (_pin_refusal("absent"), {"stopped_pod": False, "reclaimed_pod_home": False}),
    (_pin_refusal("unset"), {"stopped_pod": False, "reclaimed_pod_home": False}),
    (_pin_refusal("pinned"), {"stopped_pod": False, "reclaimed_pod_home": False}),
    (_pin_refusal("unreadable"), "pod home reclaim failed: pod down ended failed: the pin is"),
    (
        _report("failed", error="isolated HOME /pods/feat-x is in use"),
        "pod home reclaim failed: pod down ended failed: isolated HOME /pods/feat-x is in use",
    ),
    (
        _report("handed_over", error="a new pod claimed the name"),
        "pod home reclaim failed: pod down ended handed_over: a new pod claimed the name",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("report", "want"), _LISTED_TEARDOWNS)
async def test_remove_of_a_listed_home_maps_each_pod_down_answer(tmp_path, caplog, report, want):
    pods = _Pods(orphans=[_orphan()])
    down = _down(pods, report)
    with caplog.at_level("WARNING"):
        result = await _remove_with(tmp_path, pods, down)

    assert _down_args(down) == [
        ("feat-x", "/fake/wt", False, worktree_ops_mod._POD_DOWN_TIMEOUT_SECS)
    ]
    if isinstance(want, str):
        assert result["ok"] is False
        assert result["error"].startswith(want), result
        return
    assert result["ok"] is True, result
    assert {k: result[k] for k in want} == want
    left = report.refused == "expect_checkout"
    assert ("left a pod HOME named 'feat-x' in place" in caplog.text) is left


@pytest.mark.asyncio
async def test_remove_with_unlistable_homes_goes_on_when_no_home_is_there(tmp_path, caplog):
    """``pod ls --orphans`` refused: a HOME that is not there needs no proof and no stop.

    The warning names the commands that list and sweep the homes left behind.
    """
    pods = _Pods(orphans=None)
    with caplog.at_level("WARNING"):
        result = await _remove_with(tmp_path, pods)

    assert result["ok"] is True, result
    assert (result["stopped_pod"], result["reclaimed_pod_home"]) == (False, False)
    assert "kirocrew pod ls --orphans" in caplog.text
    assert "kirocrew pod prune" in caplog.text


_UNLISTED = (
    "refusing removal: the pod homes could not be listed, so whether the HOME of pod "
    "'feat-x' is still in use is not proven (pod down ended failed: "
)
_UNLISTED_REMEDY = (
    "); fix the pod root, or run `kirocrew pod ls --orphans` and `kirocrew pod prune`, "
    "then retry"
)


#: With the homes unlistable, a HOME that is there goes on only when the CLI reclaimed it
#: behind its own in-use proof. Every pin refusal refuses: the CLI refuses on the pin
#: before it looks at the HOME's use, so nothing proved the HOME unused.
_UNLISTED_TEARDOWNS = [
    (_report("reclaimed", had_home=True), {"stopped_pod": False, "reclaimed_pod_home": True}),
    (_report("reclaimed", had_home=False), {"stopped_pod": False, "reclaimed_pod_home": False}),
    (_pin_refusal("absent"), f"{_UNLISTED}the pin is absent, not /fake/wt{_UNLISTED_REMEDY}"),
    (_pin_refusal("unset"), f"{_UNLISTED}the pin is unset, not /fake/wt{_UNLISTED_REMEDY}"),
    (_pin_refusal("pinned"), f"{_UNLISTED}the pin is pinned, not /fake/wt{_UNLISTED_REMEDY}"),
    (
        _pin_refusal("unreadable"),
        f"{_UNLISTED}the pin is unreadable, not /fake/wt{_UNLISTED_REMEDY}",
    ),
    (
        _report("failed", error="isolated HOME /pods/feat-x is in use"),
        f"{_UNLISTED}isolated HOME /pods/feat-x is in use{_UNLISTED_REMEDY}",
    ),
    (
        _report("handed_over", error="a new pod claimed the name"),
        "refusing removal: the pod homes could not be listed, so whether the HOME of pod "
        "'feat-x' is still in use is not proven (pod down ended handed_over: a new pod "
        f"claimed the name{_UNLISTED_REMEDY}",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("report", "want"), _UNLISTED_TEARDOWNS)
async def test_remove_with_unlistable_homes_reclaims_only_behind_the_clis_proof(
    tmp_path, report, want
):
    (tmp_path / "feat-x").mkdir()
    pods = _Pods(orphans=None)
    down = _down(pods, report)
    result = await _remove_with(tmp_path, pods, down)

    assert _down_args(down) == [
        ("feat-x", "/fake/wt", False, worktree_ops_mod._POD_DOWN_TIMEOUT_SECS)
    ]
    if isinstance(want, str):
        assert result == {"ok": False, "error": want}
        return
    assert result["ok"] is True, result
    assert {k: result[k] for k in want} == want


@pytest.mark.asyncio
async def test_remove_with_unlistable_homes_treats_an_unnamed_home_as_present(tmp_path):
    """The HOME looked at is the one ``pod status --json`` names; when it names none, the
    HOME is there until the CLI shows otherwise."""
    for home in ("", None):
        status = {"backend_present": True, "status": "down", "home": home}
        down = AsyncMock(return_value=_report("reclaimed", had_home=False))
        result = await _remove_with(
            tmp_path,
            _Pods(orphans=None),
            down,
            status=patch.object(pod_cli_mod, "status", AsyncMock(return_value=status)),
        )
        assert result["ok"] is True, result
        down.assert_awaited_once()


def test_a_pod_home_is_absent_only_when_nothing_at_all_is_there(tmp_path):
    """A link counts as present wherever it points, and "could not look" is not "gone"."""
    assert worktree_ops_mod._home_absent(str(tmp_path / "missing")) is True
    assert worktree_ops_mod._home_absent(str(tmp_path / "missing" / "deeper")) is True
    (tmp_path / "file").write_text("x")
    assert worktree_ops_mod._home_absent(str(tmp_path / "file" / "under")) is True
    assert worktree_ops_mod._home_absent(str(tmp_path)) is False
    assert worktree_ops_mod._home_absent(str(tmp_path / "file")) is False
    for unknown in ("", None, 7, f"{tmp_path}/a\0b"):
        assert worktree_ops_mod._home_absent(unknown) is False, unknown


def test_a_dangling_link_at_the_pod_home_is_present(tmp_path):
    target = tmp_path / "nowhere"
    target.mkdir()
    make_dir_link(tmp_path / "feat-x", target)
    target.rmdir()
    assert worktree_ops_mod._home_absent(str(tmp_path / "feat-x")) is False


@pytest.mark.asyncio
async def test_remove_names_the_home_it_cannot_reclaim(tmp_path, caplog):
    """Backend absent: the HOME is unprovable, so it is NAMED, not silently skipped.

    Reclaiming here would risk deleting a live gateway's HOME, so the residue
    stays -- but at a level the operator sees, carrying the path and the verb
    that reclaims it.
    """
    from kiro_crew.pod.runtime import PodBackendAbsent

    with ExitStack() as stack:
        for cm in _remove_stubs(
            tmp_path,
            backend=patch.object(
                pinned_rt, "require_backend", side_effect=PodBackendAbsent("no session bus")
            ),
            unit=patch.object(pinned_rt, "unit_state", return_value=("inactive", 0)),
            home=patch.object(pinned_rt, "pod_home", return_value=Path("/pods/feat-x")),
        ):
            stack.enter_context(cm)
        with caplog.at_level("WARNING"):
            result = await mod._worktree_remove("feat-x", force=False)

    assert result["ok"] is True
    assert "/pods/feat-x" in caplog.text
    assert "pod down feat-x" in caplog.text


#: The pinned CLI's refusal of ``pod status`` on macOS with no ``launchctl`` (NOTE-3).
_NO_LAUNCHCTL = "pod: pods need `launchctl`, which was not found on PATH."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error"),
    [
        (
            pod_cli_mod.PodCliError(_NO_LAUNCHCTL, refused=True),
            f"cannot verify pod backend: {_NO_LAUNCHCTL}",
        ),
        (
            {"backend_present": False, "status": "up"},
            "pod backend reported absent but unit is active \u2014 refusing",
        ),
    ],
)
async def test_remove_refuses_a_backend_that_cannot_rule_out_a_pod(tmp_path, status, error):
    run = AsyncMock(return_value=(0, "", ""))
    with ExitStack() as stack:
        for cm in _remove_stubs(
            tmp_path,
            run=patch.object(runtime_mod, "_run_cmd", run),
            status=patch.object(pod_cli_mod, "status", AsyncMock(side_effect=[status])),
        ):
            stack.enter_context(cm)
        result = await mod._worktree_remove("feat-x", force=False)

    assert result == {"ok": False, "error": error}
    assert not [c for c in run.await_args_list if "remove" in c.args[0]]


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["remove", "prune", "reaper"])
async def test_a_worktree_no_pod_can_have_is_removed_past_the_pod_gates(tmp_path, via):
    """No pod has a name ``pod up`` refuses, as the stub's status does both. A pod name's refused
    status still refuses (``test_remove_refuses_a_backend_that_cannot_rule_out_a_pod``)."""
    names = ["w" * 62, "a b"]
    run = AsyncMock(return_value=(0, "", ""))
    found = AsyncMock(side_effect=lambda n: ({"path": f"/wt/{n}", "branch": n}, None))
    rows = {"candidates": [{"name": n, "code": "merged"} for n in names]}
    with ExitStack() as stack:
        for cm in _remove_stubs(
            tmp_path,
            run=patch.object(runtime_mod, "_run_cmd", run),
            find=patch.object(repository_mod, "_find_worktree", found),
            rows=patch.object(worktree_ops_mod, "_prune_candidates", AsyncMock(return_value=rows)),
            ok=patch.object(worktree_ops_mod, "_prunable", AsyncMock(return_value={"ok": True})),
            state=patch.dict(mod._PRUNE_STATE),
        ):
            stack.enter_context(cm)
        if via == "remove":
            results = [await mod._worktree_remove(n, force=False) for n in names]
            assert [r["ok"] for r in results] == [True, True], results
        elif via == "reaper":
            assert await mod._auto_prune_once() == {"removed": names, "failed": [], "error": None}
        else:
            assert await mod._prune_run(names) == {"ok": True, "total": 2}
            await async_wait_until(lambda: not mod._PRUNE_STATE["running"])
            done = {"status": "done", "error": None}
            assert (await mod._prune_status())["items"] == dict.fromkeys(names, done)
    assert not [c for c in run.await_args_list if "pod" in c.args[0]]


# --- _upstream_remote fallback + override ---
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cmd_result, remote",
    [
        pytest.param((1, "", "not configured"), "origin", id="fallback_to_origin"),
        pytest.param((0, "kirocrew\n", ""), "kirocrew", id="reads_config"),
    ],
)
async def test_upstream_remote(cmd_result, remote):
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    repository_mod._UPSTREAM_REMOTE = None
    with patch.object(runtime_mod, "_run_cmd", new_callable=AsyncMock, return_value=cmd_result):
        result = await mod._upstream_remote()
    assert result == remote
    repository_mod._UPSTREAM_REMOTE = None


@pytest.mark.asyncio
async def test_resolve_base_branch_clears_cached_upstream_remote():
    """Re-resolving the base branch replaces the stale cached upstream remote.

    F2 (GPT 5.6): ``_UPSTREAM_REMOTE`` latches on first resolution and is derived
    from the remote the base was resolved against, while ``_rebase_locked`` re-resolves
    the base. A base that moves from a guess to a stated default must NOT keep the
    remote derived from the old resolution, or the worktree is rebased onto a
    ``<stale-remote>/<new-base>`` with no undo. ``_resolve_base_branch`` therefore drops
    the stale value and re-seeds the cache with the remote THIS resolution used, so
    later reads and sync target the resolved remote rather than a stale or wrong one.
    """
    import kiro_crew.apps.builtins.dev_fleet.server as mod

    # Save every module global this test mutates: _resolve_base_branch writes
    # BASE_BRANCH and _BASE_BRANCH_POSITIVE, which other tests read at their default.
    _saved_base = repository_mod.BASE_BRANCH
    _saved_positive = repository_mod._BASE_BRANCH_POSITIVE
    # A stale remote cached against a prior base.
    repository_mod._UPSTREAM_REMOTE = "fork"

    # Drive tier-1 resolution: origin advertises HEAD -> trunk (live ls-remote).
    async def fake_git(_repo, *args, **kwargs):
        if args[:1] == ("remote",):
            return "origin\nfork"
        if args[:1] == ("ls-remote",) and args[-1] == "HEAD":
            return "ref: refs/heads/trunk\tHEAD\n<sha>\tHEAD\n"
        return ""

    try:
        with (
            patch.object(repository_mod, "_repo", return_value="/fake/repo"),
            patch.object(repository_mod, "_git", new=AsyncMock(side_effect=fake_git)),
        ):
            await mod._resolve_base_branch()

        # The stale 'fork' is gone; the cache now holds the remote this resolution used.
        assert repository_mod._UPSTREAM_REMOTE == "origin"
        assert repository_mod.BASE_BRANCH == "trunk"
        assert repository_mod._BASE_BRANCH_POSITIVE is True
    finally:
        repository_mod.BASE_BRANCH = _saved_base
        repository_mod._BASE_BRANCH_POSITIVE = _saved_positive
        repository_mod._UPSTREAM_REMOTE = None
