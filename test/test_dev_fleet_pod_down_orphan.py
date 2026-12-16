"""Regression coverage for agent ``pod down`` after a worktree directory is gone."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kiro_crew.apps.builtins.dev_fleet import pod_cli
from kiro_crew.apps.builtins.dev_fleet import repository as repository_mod
from kiro_crew.apps.builtins.dev_fleet import runtime as runtime_mod
from kiro_crew.apps.builtins.dev_fleet import worktree_ops

NAME = "kc-wt-11919"
NOT_FOUND = f"worktree not found: {NAME}"


def _missing_worktree():
    return patch.object(
        repository_mod, "_find_worktree", new_callable=AsyncMock, return_value=(None, NOT_FOUND)
    )


def _retained(recorded):
    return patch.object(
        repository_mod,
        "_find_retained_worktree_path",
        new_callable=AsyncMock,
        return_value=(recorded, None if recorded else NOT_FOUND),
    )


def _report(outcome, *, pin="pinned", refused=None, had_home=None, error=None):
    return pod_cli.DownReport(
        outcome=outcome, pin=pin, refused=refused, had_home=had_home, error=error
    )


@pytest.mark.asyncio
async def test_down_reclaims_a_retained_prunable_worktree_through_pod_down(tmp_path):
    """A retained record attributes a missing checkout to this repository.

    The record is the expected checkout, and ``--expect-missing`` makes the CLI refuse
    while anything is back at it, both checked under the pod's name lock.
    """
    recorded = str(tmp_path / NAME)
    down = AsyncMock(return_value=_report("reclaimed", had_home=True))
    run_cmd = AsyncMock()

    with (
        _missing_worktree(),
        _retained(recorded),
        patch.object(runtime_mod, "_POD_AVAILABLE", True),
        patch.object(pod_cli, "down", down),
        patch.object(runtime_mod, "_run_cmd", run_cmd),
    ):
        result = await worktree_ops._pod_down(NAME)

    assert result == {"ok": True, "error": None}
    down.assert_awaited_once_with(  # flake-ok: the product's bound, passed through, not a wait
        NAME, recorded, expect_missing=True, timeout=worktree_ops._POD_DOWN_TIMEOUT_SECS
    )
    run_cmd.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_down_refuses_without_a_retained_record_or_pods(tmp_path, available):
    """No git record for the name means nothing ties it to this repository, and a host
    that runs no pods has none to reclaim."""
    down = AsyncMock()

    with (
        _missing_worktree(),
        _retained(None if available else str(tmp_path / NAME)),
        patch.object(runtime_mod, "_POD_AVAILABLE", available),
        patch.object(pod_cli, "down", down),
    ):
        result = await worktree_ops._pod_down(NAME)

    assert result == {"ok": False, "error": NOT_FOUND}
    down.assert_not_awaited()


#: Each ``pod down`` answer that is not ``stopped`` or ``reclaimed``: a pin for another
#: checkout, none, or one that cannot be read; the checkout back on disk; a new pod
#: holding the name; and a stop that did not complete.
_REFUSALS = [
    _report("failed", refused="expect_checkout", error="pinned to /foreign/checkout"),
    _report("failed", pin="absent", refused="expect_checkout", error="no checkout pin"),
    _report("failed", pin="unset", refused="expect_checkout", error="no CHECKOUT in the pin"),
    _report("failed", pin="unreadable", refused="expect_checkout", error="cannot read the pin"),
    _report("failed", refused="expect_missing", error="the checkout is back on disk"),
    _report("handed_over", error="a new pod claimed the name"),
    _report("failed", error="the HOME survived the stop"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("report", _REFUSALS)
async def test_down_refuses_every_answer_but_a_reclaim(tmp_path, report):
    with (
        _missing_worktree(),
        _retained(str(tmp_path / NAME)),
        patch.object(runtime_mod, "_POD_AVAILABLE", True),
        patch.object(pod_cli, "down", AsyncMock(return_value=report)),
    ):
        result = await worktree_ops._pod_down(NAME)

    assert result == {
        "ok": False,
        "error": f"pod {NAME!r} was not reclaimed: pod down ended {report.outcome}: {report.error}",
    }


@pytest.mark.asyncio
async def test_down_refuses_a_teardown_that_gave_no_answer(tmp_path):
    with (
        _missing_worktree(),
        _retained(str(tmp_path / NAME)),
        patch.object(runtime_mod, "_POD_AVAILABLE", True),
        patch.object(
            pod_cli, "down", AsyncMock(side_effect=pod_cli.PodCliError("pod down exited -1"))
        ),
    ):
        result = await worktree_ops._pod_down(NAME)

    assert result == {"ok": False, "error": "cannot reclaim pod: pod down exited -1"}


@pytest.mark.asyncio
async def test_up_still_refuses_a_missing_worktree():
    run_cmd = AsyncMock()

    with _missing_worktree(), patch.object(runtime_mod, "_run_cmd", run_cmd):
        result = await worktree_ops._pod_up(NAME)

    assert result == {"ok": False, "error": NOT_FOUND}
    run_cmd.assert_not_awaited()


@pytest.mark.asyncio
async def test_find_retained_worktree_path_keeps_prunable_entries():
    raw = """\
worktree /repo/main
HEAD aaa
branch refs/heads/main

worktree /repo/kc-wt-live
HEAD bbb
branch refs/heads/live

worktree /repo/kc-wt-11919
HEAD ccc
branch refs/heads/orphan
prunable missing checkout

"""
    with (
        patch.object(repository_mod, "_repo", return_value="/repo"),
        patch.object(runtime_mod, "_run_cmd", new=AsyncMock(return_value=(0, raw, ""))),
    ):
        retained, error = await repository_mod._find_retained_worktree_path(NAME)
        live, live_error = await repository_mod._find_retained_worktree_path("kc-wt-live")
        missing, missing_error = await repository_mod._find_retained_worktree_path("absent")

    assert (retained, error) == ("/repo/kc-wt-11919", None)
    assert (live, live_error) == ("/repo/kc-wt-live", None)
    assert missing is None
    assert missing_error == "worktree not found: absent"
