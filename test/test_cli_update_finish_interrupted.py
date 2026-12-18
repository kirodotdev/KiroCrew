"""``kirocrew update`` finishes an update that stopped after its reset.

Every "nothing to pull" exit decides from git state alone, so once the reset has moved
the checkout, an update stopped before its install and dashboard build finished looked
done to every later run. The update now records itself as in progress in the
checkout's git directory before the reset and clears the record only when the install
and the build succeed; a later run that finds the record finishes the update.

Real git against a local origin; only the steps after the reset (frontend build,
release install, node, kiro-cli, the memory snapshot) are stubbed.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cli_server
from kiro_crew.frontend import FrontendBuildResult
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
# The record's and the lock's names in the checkout's git directory, pinned here so the
# fixture needs no import of the module that adds them.
_MARKER_NAME = "kirocrew-update-pending"
_LOCK_NAME = "kirocrew-update-lock"
_FINISHING = "The last update stopped before its install and dashboard build finished."
_UP_TO_DATE = "✅ Already up to date!"
_UPDATED = "✅ Kiro Crew updated!"
_RUNNING = "Another kirocrew update is running on this checkout."
_LOCK_ERROR = "Could not lock this checkout for the update"

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="links and FIFOs are POSIX here")


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *_IDENTITY, *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
        errors="replace",
    )
    return out.stdout.strip()


def _commit(repo: Path, name: str, text: str | None = None) -> str:
    (repo / name).write_text(text if text is not None else f"{name}\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _git_dir_file(proj: Path, name: str) -> Path:
    return Path(_git(proj, "rev-parse", "--path-format=absolute", "--git-path", name))


class _Steps:
    """The post-reset steps, stubbed: what the build does next, and what was called."""

    def __init__(self) -> None:
        self.build_next: object = "built"
        self.install_rc = 0
        self.builds = 0
        self.installs = 0
        self.snapshots = 0
        self.on_build = None

    def build(self, proj: Path) -> FrontendBuildResult:
        self.builds += 1
        if self.on_build is not None:
            self.on_build(proj)
        action = self.build_next
        if isinstance(action, BaseException) or (
            isinstance(action, type) and issubclass(action, BaseException)
        ):
            raise action
        return FrontendBuildResult(action)  # type: ignore[arg-type]

    def install(self, release: object) -> int:
        self.installs += 1
        return self.install_rc

    def snapshot(self) -> None:
        self.snapshots += 1


@pytest.fixture
def crew(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    """A clone one commit behind its origin (``a.txt``; origin added ``b.txt``)."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _commit(work, "a.txt", "a\n")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    proj = tmp_path / "crew"
    _git(tmp_path, "clone", "-q", "--branch", "main", "--", bare.as_uri(), str(proj))
    target = _commit(work, "b.txt")
    _git(work, "push", "-q", bare.as_uri(), "main")

    steps = _Steps()
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setattr(
        "kiro_crew.platform.update_capability.running_from_checkout", lambda root, **kw: True
    )
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.update_blocked_reason", lambda url: ""
    )
    monkeypatch.setattr("kiro_crew.cli._ensure_node", lambda *a: None)
    monkeypatch.setattr("kiro_crew.crewmate_harness.kiro_cli_runs_anywhere", lambda cfg: False)
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_bundle.kas_bundle_route", lambda: False)
    monkeypatch.setattr(cli_server, "_snapshot_memory_or_exit", steps.snapshot)
    monkeypatch.setattr(cli_server, "_refresh_agent_config", lambda proj: None)
    monkeypatch.setattr(cli_server, "_revalidate_gateway_update_check", lambda: None)
    monkeypatch.setattr(cli_server, "build_frontend_sync", steps.build)
    monkeypatch.setattr(cli_server.release_apply, "apply_release", steps.install)

    def push(name: str) -> str:
        oid = _commit(work, name)
        _git(work, "push", "-q", bare.as_uri(), "main")
        return oid

    return SimpleNamespace(
        proj=proj,
        work=work,
        target=target,
        steps=steps,
        push=push,
        marker=_git_dir_file(proj, _MARKER_NAME),
        lock=_git_dir_file(proj, _LOCK_NAME),
    )


def _interrupt(crew: SimpleNamespace) -> None:
    """Run an update whose dashboard build is interrupted after the reset."""
    crew.steps.build_next = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        cli_server._update()
    crew.steps.build_next = "built"


def _reset_counts(steps: _Steps) -> None:
    steps.builds = steps.installs = steps.snapshots = 0


# -- A1-A4: the marker's life -------------------------------------------------------


def test_an_interrupted_build_is_finished_by_the_next_run_with_nothing_to_pull(crew, capsys):
    _interrupt(crew)
    assert _git(crew.proj, "rev-parse", "HEAD") == crew.target
    assert crew.marker.is_file()
    capsys.readouterr()
    _reset_counts(crew.steps)

    cli_server._update()

    out = capsys.readouterr().out
    assert _FINISHING in out
    assert _UPDATED in out
    assert _UP_TO_DATE not in out
    assert (crew.steps.builds, crew.steps.installs) == (1, 1)
    assert not crew.marker.exists()


def test_a_failed_build_is_finished_by_the_next_run(crew, capsys):
    crew.steps.build_next = "failed"
    with pytest.raises(SystemExit) as stop:
        cli_server._update()
    assert stop.value.code == 1
    assert crew.marker.is_file()
    crew.steps.build_next = "built"
    capsys.readouterr()

    cli_server._update()

    out = capsys.readouterr().out
    assert _FINISHING in out and _UPDATED in out
    assert not crew.marker.exists()


def test_a_failed_install_is_finished_by_the_next_run(crew, capsys):
    crew.steps.install_rc = 1
    with pytest.raises(SystemExit) as stop:
        cli_server._update()
    assert stop.value.code == 1
    assert crew.marker.is_file()
    crew.steps.install_rc = 0
    capsys.readouterr()

    cli_server._update()

    out = capsys.readouterr().out
    assert _FINISHING in out and _UPDATED in out
    assert not crew.marker.exists()


def test_a_finished_update_leaves_no_marker_and_the_next_run_is_up_to_date(crew, capsys):
    cli_server._update()
    assert _UPDATED in capsys.readouterr().out
    assert not crew.marker.exists()
    _reset_counts(crew.steps)

    cli_server._update()

    out = capsys.readouterr().out
    assert _UP_TO_DATE in out
    assert _FINISHING not in out
    assert (crew.steps.builds, crew.steps.installs) == (0, 0)


# -- A5: with no marker, every "nothing to pull" exit is what it always was ------------


def _answer_after_commit_and_rebase(crew: SimpleNamespace, monkeypatch) -> None:
    """Commit the edited file at the prompt, rebase onto origin, answer y (E3)."""

    def _input(prompt: str = "") -> str:
        _git(crew.proj, "commit", "-q", "-am", "local edit")
        _git(crew.proj, "rebase", "-q", crew.target)
        return "y"

    monkeypatch.setattr("builtins.input", _input)


@pytest.mark.parametrize("exit_", ["e1", "e2-ahead", "e2-diff-timeout", "e3"])
def test_nothing_to_pull_without_a_marker_is_unchanged(crew, capsys, monkeypatch, exit_):
    if exit_ == "e3":
        (crew.proj / "a.txt").write_text("edited\n", encoding="utf-8")
        _answer_after_commit_and_rebase(crew, monkeypatch)
    else:
        _git(crew.proj, "pull", "-q", "--ff-only")
    if exit_ == "e2-ahead":
        _commit(crew.proj, "c.txt")
    if exit_ == "e2-diff-timeout":
        real_run = subprocess.run

        def _run(argv, *args, **kwargs):
            if list(argv[:2]) == ["git", "diff"] and "--quiet" in argv:
                raise subprocess.TimeoutExpired(argv, 10)
            return real_run(argv, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", _run)

    cli_server._update()

    out = capsys.readouterr().out
    ahead = " (1 local commit(s) ahead of origin/main)" if exit_ in ("e2-ahead", "e3") else ""
    assert out.endswith(f"\n{_UP_TO_DATE}{ahead}\n"), out
    for new_text in (_FINISHING, _RUNNING, _LOCK_ERROR, "in-progress record", "record this update"):
        assert new_text not in out
    assert (crew.steps.builds, crew.steps.installs) == (0, 0)
    assert not os.path.lexists(crew.marker)
    assert not os.path.lexists(crew.lock), "a no-op run touched the lock"


# -- A6, A7, A20: a marker meets a later state of the checkout ------------------------


def _assert_finish_refused(crew: SimpleNamespace, capsys, changed: str) -> str:
    """Run an update over a marker; it must refuse to finish and keep the marker."""
    capsys.readouterr()
    _reset_counts(crew.steps)

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    out = capsys.readouterr().out
    assert stop.value.code == 1
    assert _FINISHING in out
    assert f"Not finishing it: 1 tracked file differs from {crew.target[:12]}" in out
    assert f"\n      {changed}\n" in out
    assert str(crew.marker) in out
    assert (crew.steps.builds, crew.steps.installs) == (0, 0)
    assert crew.marker.is_file()
    return out


def test_a_marker_with_a_local_commit_ahead_refuses_to_run_that_commit(crew, capsys):
    _interrupt(crew)
    head = _commit(crew.proj, "c.txt")

    out = _assert_finish_refused(crew, capsys, "c.txt")

    assert f"It was updating to {crew.target[:12]}; this checkout is now at {head[:12]}." in out


def test_a_planted_marker_over_an_edited_tracked_file_runs_nothing(crew, capsys):
    """An agent edits a build script and plants the marker in an up-to-date checkout."""
    from kiro_crew.platform import update_pending

    _git(crew.proj, "pull", "-q", "--ff-only")
    (crew.proj / "a.txt").write_text("agent edit\n", encoding="utf-8")
    update_pending.write(crew.marker, crew.target)

    _assert_finish_refused(crew, capsys, "a.txt")


def test_a_marker_over_untracked_files_only_still_finishes(crew, capsys):
    _interrupt(crew)
    (crew.proj / "notes.txt").write_text("mine\n", encoding="utf-8")
    capsys.readouterr()

    cli_server._update()

    assert _UPDATED in capsys.readouterr().out
    assert not crew.marker.exists()


def test_a_marker_and_a_new_origin_commit_update_to_it_and_rewrite_the_marker(crew, capsys):
    from kiro_crew.platform import update_pending

    _interrupt(crew)
    newer = crew.push("c.txt")
    seen: list[str] = []
    crew.steps.on_build = lambda proj: seen.append(update_pending.read_target(crew.marker))

    cli_server._update()

    assert _git(crew.proj, "rev-parse", "HEAD") == newer
    assert seen == [newer], "the marker did not name the new target before the reset"
    assert _UPDATED in capsys.readouterr().out
    assert not crew.marker.exists()


def test_a_marker_at_the_re_checked_exit_refuses_the_local_commit(crew, capsys, monkeypatch):
    _interrupt(crew)
    crew.target = crew.push("c.txt")
    (crew.proj / "a.txt").write_text("edited\n", encoding="utf-8")
    _answer_after_commit_and_rebase(crew, monkeypatch)

    out = _assert_finish_refused(crew, capsys, "a.txt")

    assert "You have uncommitted changes" in out, "the run did not reach the prompt (E3)"
    assert _UP_TO_DATE not in out


# -- A8: a refusal before the reset writes no marker ----------------------------------


@pytest.mark.parametrize("refusal", ["diverged", "dirty-no", "untracked", "floor"])
def test_a_refusal_before_the_reset_leaves_no_marker(crew, monkeypatch, refusal):
    if refusal == "diverged":
        _commit(crew.proj, "c.txt")
    elif refusal == "dirty-no":
        (crew.proj / "a.txt").write_text("edited\n", encoding="utf-8")
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    elif refusal == "untracked":
        (crew.proj / "b.txt").write_text("mine\n", encoding="utf-8")
    else:
        monkeypatch.setattr(
            "kiro_crew.dep_sync.incoming_python_floor_breach", lambda *a, **kw: "needs 9.9"
        )

    with pytest.raises(SystemExit):
        cli_server._update()

    assert not os.path.lexists(crew.marker)
    assert crew.steps.snapshots == 0


# -- The order on the reset path: lock, snapshot, marker, reset -------------------------


def test_an_interrupt_right_after_the_reset_leaves_the_marker(crew, capsys, monkeypatch):
    real_run = subprocess.run

    def _run(argv, *args, **kwargs):
        result = real_run(argv, *args, **kwargs)
        if list(argv[:3]) == ["git", "reset", "--hard"]:
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(subprocess, "run", _run)
    with pytest.raises(KeyboardInterrupt):
        cli_server._update()
    monkeypatch.setattr(subprocess, "run", real_run)

    assert _git(crew.proj, "rev-parse", "HEAD") == crew.target
    assert crew.marker.is_file(), "the reset moved HEAD with no record of the update"
    assert crew.steps.builds == 0
    capsys.readouterr()

    cli_server._update()

    out = capsys.readouterr().out
    assert _FINISHING in out and _UPDATED in out


def test_a_snapshot_that_stops_the_update_leaves_no_marker(crew, monkeypatch):
    seen: list[bool] = []

    def _snapshot() -> None:
        seen.append(os.path.lexists(crew.marker))
        raise SystemExit(1)

    monkeypatch.setattr(cli_server, "_snapshot_memory_or_exit", _snapshot)
    head = _git(crew.proj, "rev-parse", "HEAD")

    with pytest.raises(SystemExit):
        cli_server._update()

    assert seen == [False], "the marker was written before the snapshot"
    assert not os.path.lexists(crew.marker)
    assert _git(crew.proj, "rev-parse", "HEAD") == head


def test_a_marker_gone_once_the_lock_is_held_is_not_finished_again(crew, capsys, monkeypatch):
    from kiro_crew.platform import update_pending

    _interrupt(crew)
    capsys.readouterr()
    _reset_counts(crew.steps)
    real_acquire = update_pending.UpdateHold.acquire

    def _acquire(self, path):
        # Another run finished the update and removed the marker while this one
        # was on its way to the lock.
        if crew.marker.exists():
            crew.marker.unlink()
        return real_acquire(self, path)

    monkeypatch.setattr(update_pending.UpdateHold, "acquire", _acquire)

    cli_server._update()

    out = capsys.readouterr().out
    assert out.endswith(f"\n{_UP_TO_DATE}\n"), out
    assert _FINISHING not in out
    assert (crew.steps.builds, crew.steps.installs) == (0, 0)


# -- A9, A19: the lock ---------------------------------------------------------------


def test_a_held_lock_refuses_a_finish_and_changes_nothing(crew, capsys):
    from kiro_crew.platform import update_pending

    _interrupt(crew)
    before = crew.marker.read_bytes()
    capsys.readouterr()
    _reset_counts(crew.steps)
    with update_pending.UpdateHold() as other:
        other.acquire(crew.lock)
        with pytest.raises(SystemExit) as stop:
            cli_server._update()

    assert stop.value.code == 1
    assert _RUNNING in capsys.readouterr().out
    assert crew.marker.read_bytes() == before
    assert (crew.steps.builds, crew.steps.installs) == (0, 0)


def test_a_held_lock_refuses_an_update_before_its_snapshot(crew, capsys):
    from kiro_crew.platform import update_pending

    head = _git(crew.proj, "rev-parse", "HEAD")
    with update_pending.UpdateHold() as other:
        other.acquire(crew.lock)
        with pytest.raises(SystemExit) as stop:
            cli_server._update()

    assert stop.value.code == 1
    assert _RUNNING in capsys.readouterr().out
    assert _git(crew.proj, "rev-parse", "HEAD") == head
    assert crew.steps.snapshots == 0
    assert not os.path.lexists(crew.marker)


def test_a_held_lock_does_not_touch_a_no_op_run(crew, capsys):
    from kiro_crew.platform import update_pending

    _git(crew.proj, "pull", "-q", "--ff-only")
    with update_pending.UpdateHold() as other:
        other.acquire(crew.lock)
        cli_server._update()

    out = capsys.readouterr().out
    assert _UP_TO_DATE in out
    assert _RUNNING not in out


def test_a_lock_that_cannot_be_taken_refuses_a_finish_and_warns_an_update(crew, capsys):
    _interrupt(crew)
    crew.lock.unlink()
    crew.lock.mkdir()
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        cli_server._update()
    assert stop.value.code == 1
    assert _LOCK_ERROR in capsys.readouterr().out
    assert crew.marker.is_file()

    crew.marker.unlink()
    crew.push("c.txt")
    cli_server._update()

    out = capsys.readouterr().out
    assert f"{_LOCK_ERROR}" in out and "continuing without it" in out
    assert _UPDATED in out


# -- A10, A11: what the marker says, and when it cannot be written -------------------


@pytest.mark.parametrize(
    "content", [b"not json", b"{}", b""], ids=["text", "empty-object", "empty"]
)
def test_a_marker_whose_content_is_unreadable_still_finishes(crew, capsys, content):
    _git(crew.proj, "pull", "-q", "--ff-only")
    crew.marker.write_bytes(content)

    cli_server._update()

    out = capsys.readouterr().out
    assert _FINISHING in out and _UPDATED in out
    assert "It was updating to" not in out
    assert not crew.marker.exists()


def test_a_marker_that_cannot_be_written_does_not_stop_the_update(crew, capsys, monkeypatch):
    from kiro_crew.platform import update_pending

    def _refuse(path, target):
        raise OSError("disk full")

    monkeypatch.setattr(update_pending, "write", _refuse)

    cli_server._update()

    out = capsys.readouterr().out
    assert "Could not record this update as in progress (disk full)" in out
    assert _UPDATED in out


def test_a_marker_that_cannot_be_removed_keeps_the_update_successful(crew, capsys, monkeypatch):
    from kiro_crew.platform import update_pending

    def _refuse(path):
        raise OSError("read-only")

    monkeypatch.setattr(update_pending, "remove", _refuse)

    cli_server._update()

    out = capsys.readouterr().out
    assert "Could not clear the in-progress record (read-only)" in out
    assert _UPDATED in out
    assert crew.marker.is_file()


def test_the_relative_git_path_answer_is_read_against_the_checkout_not_the_cwd(
    crew, monkeypatch, tmp_path
):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    _interrupt(crew)

    assert crew.marker.is_file(), "the marker is not in the checkout's git directory"
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("answer", ["", "one\ntwo\n"], ids=["empty", "two-lines"])
def test_an_unusable_git_path_answer_does_not_stop_the_update(
    crew, capsys, monkeypatch, tmp_path, answer
):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    real_run = subprocess.run
    names = (_MARKER_NAME, _LOCK_NAME)

    def _run(argv, *args, **kwargs):
        if "--git-path" in list(argv) and list(argv)[-1] in names:
            return subprocess.CompletedProcess(argv, 0, stdout=answer, stderr="")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _run)

    cli_server._update()

    out = capsys.readouterr().out
    assert "Could not record this update as in progress" in out
    assert "continuing without it" in out
    assert _UPDATED in out
    assert list(cwd.iterdir()) == []
    assert not os.path.lexists(crew.marker)


# -- A12: the finish re-reads the repo-named driver config ----------------------------


def test_a_driver_planted_after_the_first_check_refuses_the_finish(crew, capsys, monkeypatch):
    _interrupt(crew)
    capsys.readouterr()
    _reset_counts(crew.steps)
    calls = []

    def _reason(*args, **kwargs):
        calls.append(1)
        return "" if len(calls) == 1 else "core.fsmonitor is set"

    monkeypatch.setattr("kiro_crew.platform.update_governance.repo_exec_config_reason", _reason)

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 1
    out = capsys.readouterr().out
    assert "Update refused: core.fsmonitor is set" in out
    assert (crew.steps.builds, crew.steps.installs) == (0, 0)
    assert crew.marker.is_file()


# -- A14: planted entries at the marker and lock names --------------------------------


@posix_only
@pytest.mark.parametrize("kind", ["link-dev-zero", "link-outside", "fifo", "directory"])
def test_a_planted_marker_finishes_without_reading_or_writing_through_it(
    crew, capsys, tmp_path, kind
):
    _git(crew.proj, "pull", "-q", "--ff-only")
    outside = tmp_path / "outside.txt"
    outside.write_text("keep\n", encoding="utf-8")
    if kind == "link-dev-zero":
        crew.marker.symlink_to("/dev/zero")
    elif kind == "link-outside":
        crew.marker.symlink_to(outside)
    elif kind == "fifo":
        os.mkfifo(crew.marker)
    else:
        crew.marker.mkdir()

    cli_server._update()

    out = capsys.readouterr().out
    assert _FINISHING in out and _UPDATED in out
    assert "It was updating to" not in out
    assert outside.read_text(encoding="utf-8") == "keep\n"
    if kind == "directory":
        assert "Could not clear the in-progress record" in out
    else:
        assert not os.path.lexists(crew.marker)


@posix_only
def test_a_marker_write_replaces_a_planted_link_and_leaves_its_target(crew, capsys, tmp_path):
    from kiro_crew.platform import update_pending

    outside = tmp_path / "outside.txt"
    outside.write_text("keep\n", encoding="utf-8")
    crew.marker.symlink_to(outside)
    crew.steps.build_next = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        cli_server._update()

    assert outside.read_text(encoding="utf-8") == "keep\n"
    assert crew.marker.is_file() and not crew.marker.is_symlink()
    assert update_pending.read_target(crew.marker) == crew.target


@posix_only
@pytest.mark.parametrize("target", ["missing", "a-file"])
def test_a_planted_lock_link_is_a_lock_error_and_its_target_is_left_alone(
    crew, capsys, tmp_path, target
):
    _interrupt(crew)
    outside = tmp_path / "outside-lock"
    if target == "a-file":
        outside.write_text("keep\n", encoding="utf-8")
    crew.lock.unlink()
    crew.lock.symlink_to(outside)
    capsys.readouterr()

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 1
    assert _LOCK_ERROR in capsys.readouterr().out
    assert crew.marker.is_file()

    crew.marker.unlink()
    crew.push("c.txt")
    cli_server._update()
    out = capsys.readouterr().out
    assert "continuing without it" in out and _UPDATED in out
    if target == "a-file":
        assert outside.read_text(encoding="utf-8") == "keep\n"
    else:
        assert not os.path.lexists(outside)


@posix_only
def test_a_planted_lock_fifo_is_a_lock_error(crew, capsys):
    _interrupt(crew)
    crew.lock.unlink()
    os.mkfifo(crew.lock)
    capsys.readouterr()

    with pytest.raises(SystemExit) as stop:
        cli_server._update()

    assert stop.value.code == 1
    assert _LOCK_ERROR in capsys.readouterr().out
    assert crew.marker.is_file()


# -- A16, A17: a finish that fails, a skipped build -----------------------------------


def test_a_finish_that_fails_keeps_the_marker_for_the_next_run(crew, capsys):
    _interrupt(crew)
    crew.steps.build_next = "failed"
    with pytest.raises(SystemExit) as stop:
        cli_server._update()
    assert stop.value.code == 1
    assert crew.marker.is_file()
    crew.steps.build_next = "built"
    capsys.readouterr()

    cli_server._update()

    assert _UPDATED in capsys.readouterr().out
    assert not crew.marker.exists()


def test_a_skipped_build_counts_as_finished(crew, capsys):
    crew.steps.build_next = "skipped"

    cli_server._update()

    assert _UPDATED in capsys.readouterr().out
    assert not crew.marker.exists()


# -- A18: a linked worktree keeps its own marker --------------------------------------


def test_a_linked_worktree_keeps_its_marker_in_its_own_git_directory(
    crew, capsys, monkeypatch, tmp_path
):
    _git(crew.proj, "pull", "-q", "--ff-only")
    tree = tmp_path / "tree"
    _git(crew.proj, "worktree", "add", "-q", "--detach", str(tree), "HEAD~1")
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tree))
    _interrupt(crew)

    own = _git_dir_file(tree, _MARKER_NAME)
    assert own.is_file()
    assert "worktrees" in own.parts
    assert not os.path.lexists(crew.marker)

    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(crew.proj))
    capsys.readouterr()
    cli_server._update()
    out = capsys.readouterr().out
    assert _UP_TO_DATE in out and _FINISHING not in out


# -- A15: the release-tag exit -------------------------------------------------------


@pytest.fixture
def release_crew(crew, monkeypatch, tmp_path: Path) -> SimpleNamespace:
    """A depth-1 clone of release tag ``v0.13.0-rc.5``; origin also has ``v0.13.1``."""
    work = tmp_path / "rwork"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _commit(work, "fork.txt")
    _git(work, "checkout", "-q", "-b", "release")
    _commit(work, "rc5.txt")
    _git(work, "tag", "-a", "v0.13.0-rc.5", "-m", "v0.13.0-rc.5")
    v0131 = _commit(work, "v0131.txt")
    _git(work, "tag", "-a", "v0.13.1", "-m", "v0.13.1")
    _git(work, "checkout", "-q", "main")
    _commit(work, "main0.txt")
    bare = tmp_path / "rorigin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    proj = tmp_path / "rcrew"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--depth",
        "1",
        "--branch",
        "v0.13.0-rc.5",
        "--",
        bare.as_uri(),
        str(proj),
    )
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    return SimpleNamespace(
        proj=proj,
        v0131=v0131,
        steps=crew.steps,
        marker=_git_dir_file(proj, _MARKER_NAME),
    )


def test_a_release_update_interrupted_after_its_reset_is_finished_by_the_next_one(
    release_crew, capsys
):
    release_crew.steps.build_next = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        cli_server._update(release="0.13.1")
    assert _git(release_crew.proj, "rev-parse", "HEAD") == release_crew.v0131
    assert release_crew.marker.is_file()
    release_crew.steps.build_next = "built"
    capsys.readouterr()
    _reset_counts(release_crew.steps)

    cli_server._update(release="0.13.1")

    out = capsys.readouterr().out
    assert _FINISHING in out and _UPDATED in out
    assert "already on release" not in out
    assert (release_crew.steps.builds, release_crew.steps.installs) == (1, 1)
    assert not release_crew.marker.exists()

    cli_server._update(release="0.13.1")
    assert "already on release v0.13.1" in capsys.readouterr().out
