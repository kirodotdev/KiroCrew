"""A project folder git refused gets its worktree once its owner fixes it.

The harness, fixtures and fakes are ``test_slack_code_channel_workspace``'s,
imported by name so its tests are not collected twice.
"""

from __future__ import annotations

import asyncio
import subprocess

import pytest
import test_slack_code_channel_workspace as _ws
from code_channel_tree_helpers import channel_tree

from kiro_crew.slack.code_channels.workspace import git_ops, service, skips

Harness = _ws.Harness
FakeBinding = _ws.FakeBinding
_git = _ws._git
# Fixtures, by name: pytest finds a fixture through the module's namespace.
_no_sandbox = _ws._no_sandbox
_feature_on = _ws._feature_on
audits = _ws.audits


def _init(folder):
    _git("init", "-q", "-b", "main", cwd=folder)


def _commit(folder):
    ident = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    _git(*ident, "commit", "-q", "--allow-empty", "-m", "first", cwd=folder)


@pytest.fixture
def bound(tmp_path, audits):
    """``(harness, clock, binding, folder)`` bound to a plain folder and re-checked once."""
    folder = tmp_path / "proj"
    folder.mkdir()
    h = Harness(tmp_path)
    clock = [1000.0]
    h.svc._clock = lambda: clock[0]
    binding = FakeBinding("C1", project_dir=str(folder))
    for _ in range(2):
        assert h.run(h.svc.ensure(binding)).worktree_skipped == "not_a_repo"
    return h, clock, binding, folder


def test_a_fixed_folder_gets_its_worktree_on_a_later_turn(bound):
    h, clock, binding, folder = bound
    _init(folder)
    clock[0] += skips.RECHECK_SECS
    # No commit to branch from yet: binding now would settle on a refusal for good.
    assert h.run(h.svc.ensure(binding)).worktree_skipped == "not_a_repo"
    _commit(folder)
    assert h.run(h.svc.ensure(binding)).worktree == ""  # inside the interval
    clock[0] += skips.RECHECK_SECS
    rec = h.run(h.svc.ensure(binding))
    assert channel_tree(rec).is_dir() and rec.worktree_skipped == ""
    assert h.projects == [("chat-1", rec.worktree)]


def test_a_restart_checks_the_folder_again_at_once(bound):
    h, _clock, binding, folder = bound
    _init(folder)
    _commit(folder)
    restarted = service.WorkspaceService(lambda: None, store=h.store)
    assert channel_tree(h.run(restarted.ensure(binding))).is_dir()


def test_a_turn_during_the_recovering_bind_waits_for_its_worktree(bound):
    h, clock, binding, folder = bound
    _init(folder)
    _commit(folder)
    clock[0] += skips.RECHECK_SECS
    real_bind, real_outdated = h.svc._bind, h.svc._skip_outdated

    async def scenario():
        started, decided, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def held(b):
            started.set()
            await asyncio.wait_for(release.wait(), 30)
            return await real_bind(b)

        async def outdated(record, b):
            answer = await real_outdated(record, b)
            decided.set()
            return answer

        async def reached(signal, what):
            try:
                return await asyncio.wait_for(signal, 30)
            except asyncio.TimeoutError:
                pytest.fail(f"timed out waiting for {what}")

        h.svc._bind = held
        tasks = [asyncio.ensure_future(h.svc.ensure(binding))]  # the sweep
        try:
            await reached(started.wait(), "the sweep to start the recovering bind")
            h.svc._skip_outdated = outdated
            tasks.append(asyncio.ensure_future(h.svc.ensure(binding)))  # inside the interval
            await reached(decided.wait(), "the turn to decide on the stored refusal")
            release.set()
            return await reached(asyncio.gather(*tasks), "the sweep and the turn to finish")
        finally:
            release.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    for rec in h.run(scenario()):
        assert channel_tree(rec).is_dir()


def test_an_unfixed_folder_costs_one_probe_per_interval(bound, audits, monkeypatch):
    h, clock, binding, _folder = bound
    probes: list[str] = []
    real = git_ops.toplevel_or_refusal
    monkeypatch.setattr(
        git_ops, "toplevel_or_refusal", lambda path: probes.append(path) or real(path)
    )
    rows = len(audits)
    for _ in range(3):
        clock[0] += skips.RECHECK_SECS
        h.run(h.svc.ensure(binding))
        h.run(h.svc.ensure(binding))
    assert len(probes) == 3 and len(audits) == rows  # probed, never bound again


def test_a_changed_refusal_replaces_the_stored_reason(bound, monkeypatch):
    h, clock, binding, _folder = bound
    monkeypatch.setattr(
        git_ops, "toplevel_or_refusal", lambda path: (None, "git_dubious_ownership", "fatal: x")
    )
    clock[0] += skips.RECHECK_SECS
    assert h.run(h.svc.ensure(binding)).worktree_skipped == "git_dubious_ownership"
    assert h.store.get("T1", "C1").worktree_skipped == "git_dubious_ownership"


@pytest.mark.parametrize("reason", sorted(skips._GIT_REFUSALS))
def test_every_git_refusal_is_checked_again(bound, reason):
    h, clock, binding, folder = bound
    stored = h.store.get("T1", "C1")
    stored.worktree_skipped = reason
    h.store.put(stored)
    _init(folder)
    _commit(folder)
    clock[0] += skips.RECHECK_SECS
    assert channel_tree(h.run(h.svc.ensure(binding))).is_dir()


def test_a_session_moved_to_another_project_is_left_there(bound, tmp_path):
    h, clock, binding, folder = bound
    _init(folder)
    _commit(folder)
    clock[0] += skips.RECHECK_SECS
    current = [str(tmp_path / "picked")]

    async def project_of(_key):
        return current[0]

    h.svc._project_of = project_of
    assert h.run(h.svc.ensure(binding)).worktree == "" and h.projects == []
    current[0] = str(folder)  # back in the folder: due at once
    assert channel_tree(h.run(h.svc.ensure(binding))).is_dir()


@pytest.mark.parametrize(
    "exc", [subprocess.TimeoutExpired(["git"], 1), OSError("x"), git_ops.SandboxUnavailable("x")]
)
def test_a_probe_that_fails_keeps_the_stored_answer(bound, tmp_path, monkeypatch, exc):
    h, clock, binding, folder = bound

    def fail(_path):
        raise exc

    monkeypatch.setattr(git_ops, "toplevel_or_refusal", fail)
    clock[0] += skips.RECHECK_SECS
    assert h.run(h.svc.ensure(binding)).worktree_skipped == "not_a_repo"
    assert not skips._refusal_changed(str(tmp_path / "gone"), "not_a_repo")
