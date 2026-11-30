"""Lifecycle tests for the Notes git subprocess boundary."""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.apps.builtins.md_notebook import git_ops


@pytest.mark.asyncio
async def test_run_git_tree_kills_and_reaps_after_a_timeout(monkeypatch) -> None:
    """A timed-out Git tree is cleaned through the bounded shared primitive."""
    communicate = MagicMock(return_value=_communicate_result())
    proc = SimpleNamespace(communicate=communicate)
    spawn = AsyncMock(return_value=proc)
    reap = AsyncMock()
    monkeypatch.setattr(git_ops.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(git_ops.platform_compat, "kill_and_reap", reap)
    monkeypatch.setattr(git_ops, "_git_bin", lambda: "git")

    async def _timeout(awaitable, timeout):
        assert timeout == 7
        # wait_for owns and cancels this first communicate coroutine on a real
        # timeout. Close it here so the test injects that state without a clock.
        awaitable.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(git_ops.asyncio, "wait_for", _timeout)

    with pytest.raises(git_ops.GitError, match="git status timed out after 7s"):
        await git_ops.run_git(["status"], timeout=7)

    reap.assert_awaited_once_with(proc)
    assert communicate.call_count == 1
    spawn_kwargs = spawn.await_args.kwargs
    assert spawn_kwargs["start_new_session"] is git_ops.platform_compat.IS_POSIX
    assert spawn_kwargs["creationflags"] == git_ops.platform_compat.CREATE_NEW_PROCESS_GROUP


async def _communicate_result() -> tuple[bytes, bytes]:
    """Coroutine closed by the deterministic wait_for timeout double."""
    return b"", b""


# ---------------------------------------------------------------------------
# The failure message names the CAUSE, not only the symptom git repeats
# ---------------------------------------------------------------------------

#: git's access-rights boilerplate, emitted for every fetch/push failure, with
#: an SSH transport diagnosis printed ABOVE it. A remote reachable only through
#: a ``ProxyCommand``/host alias in ``~/.ssh/config`` fails exactly this way when
#: the sandbox falls back to ``ssh -F /dev/null`` and discards that config.
_SSH_RESOLVE_FAILURE = (
    "ssh: Could not resolve hostname git.example.com: Name or service not known\n"
    "fatal: Could not read from remote repository.\n"
    "\n"
    "Please make sure you have the correct access rights\n"
    "and the repository exists.\n"
)


def test_a_transport_cause_outside_the_tail_reaches_the_message():
    """The hostname that failed to resolve must survive into ``GitError``.

    A last-3-lines tail keeps only the access-rights boilerplate, so the one line
    naming the real cause is dropped and the operator is sent to check
    credentials for a host that never resolved.
    """
    detail = git_ops._failure_detail(_SSH_RESOLVE_FAILURE)

    assert "Could not resolve hostname git.example.com" in detail
    # The tail git always prints is still carried -- the cause is added, not swapped for.
    assert "correct access rights" in detail


def test_the_tail_alone_is_unchanged_when_it_already_carries_the_cause():
    """A cause inside the tail must not be repeated, and other failures are untouched."""
    short = "fatal: ambiguous argument 'HEAD': unknown revision\n"

    assert git_ops._failure_detail(short) == short.strip()
    # Nothing is prepended, so the message is byte-identical to this helper's
    # own ``" ".join(stderr.strip().splitlines()[-3:])`` tail.
    plain = "error: cannot lock ref 'refs/heads/main'\n" * 5
    assert git_ops._failure_detail(plain) == " ".join(plain.strip().splitlines()[-3:])


def test_the_tail_is_preserved_including_blank_lines_and_indentation():
    """With no transport cause outside the tail, the tail is not dropped or re-stripped.

    No line is filtered and no indentation is stripped: when no out-of-tail
    cause is prepended, the result is exactly this helper's own
    ``" ".join(stderr.strip().splitlines()[-3:])``.
    """
    raw = (
        "fatal: Could not read from remote repository.\n"
        "remote: Repository not found.\n"
        "\n"
        "    Please make sure you have the correct access rights\n"
        "    and the repository exists.\n"
    )
    expected = " ".join(raw.strip().splitlines()[-3:])

    assert git_ops._failure_detail(raw) == expected
    # The blank line is not dropped (it stays as an empty tail element) and the
    # leading indentation is not stripped.
    assert "" in raw.strip().splitlines()[-3:]
    assert "    Please make sure you have the correct access rights" in git_ops._failure_detail(raw)
    assert "    and the repository exists." in git_ops._failure_detail(raw)


def test_gits_own_boilerplate_is_not_treated_as_a_transport_cause():
    """``Could not read from remote repository`` is git's symptom, not a cause.

    It must never be prepended, or a failure whose real diagnosis is missing
    would lead with the very symptom the access-rights tail already carries.
    """
    # The boilerplate line sits ABOVE the tail; a cause-matcher that recognised
    # it would prepend it, duplicating the symptom. It must not.
    only_boilerplate = (
        "fatal: Could not read from remote repository.\n"
        "remote: Repository not found.\n"
        "fatal: repository 'https://example.com/x.git/' not found\n"
        "Please make sure you have the correct access rights\n"
        "and the repository exists.\n"
    )
    detail = git_ops._failure_detail(only_boilerplate)

    # No lead is prepended: the result is exactly the last three lines.
    assert detail == " ".join(only_boilerplate.strip().splitlines()[-3:])
    assert "Could not read from remote repository" not in detail


def test_an_unprefixed_transport_phrase_is_also_recognised():
    """Some transports relay the diagnosis without ssh's ``prog:`` prefix."""
    unprefixed = (
        "git@git.example.com: Permission denied (publickey).\n"
        "fatal: Could not read from remote repository.\n"
        "Please make sure you have the correct access rights\n"
        "and the repository exists.\n"
    )

    detail = git_ops._failure_detail(unprefixed)

    assert "Permission denied (publickey)" in detail


def test_an_ssh_refusal_is_recognised_in_any_method_order():
    """The server lists its auth methods in its own order; a local error has no list."""
    tail = (
        "fatal: Could not read from remote repository.\n"
        "Please make sure you have the correct access rights\n"
        "and the repository exists.\n"
    )
    refusal = "git@git.example.com: Permission denied (keyboard-interactive,publickey).\n"
    local = "error: open('/x'): Permission denied (os error 13)\n"

    assert "(keyboard-interactive,publickey)" in git_ops._failure_detail(refusal + tail)
    # Method names are case-sensitive and a server may define its own.
    assert "(publickey,SecurID)" in git_ops._failure_detail(
        "git@host: Permission denied (publickey,SecurID).\n" + tail
    )
    assert git_ops._failure_detail(local + tail) == " ".join(tail.strip().splitlines())


def test_empty_stderr_does_not_raise_inside_the_message_builder():
    """A git failure with no stderr must still produce a message, not an IndexError."""
    assert git_ops._failure_detail("") == ""
    assert git_ops._failure_detail("\n\n") == ""


@pytest.mark.asyncio
async def test_run_git_reports_the_transport_cause_on_a_failed_fetch(monkeypatch) -> None:
    """End to end through ``run_git``: the raised ``GitError`` names the cause."""
    proc = SimpleNamespace(
        communicate=MagicMock(return_value=_stderr_result(_SSH_RESOLVE_FAILURE)),
        returncode=128,
    )
    monkeypatch.setattr(git_ops.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    monkeypatch.setattr(git_ops, "_git_bin", lambda: "git")

    with pytest.raises(git_ops.GitError) as excinfo:
        await git_ops.run_git(["fetch", "--prune", "origin"])

    assert "Could not resolve hostname git.example.com" in str(excinfo.value)
    assert "failed (128)" in str(excinfo.value)


async def _stderr_result(text: str) -> tuple[bytes, bytes]:
    """A communicate() result whose stderr is *text* and whose exit code is non-zero."""
    return b"", text.encode()


@pytest.mark.asyncio
async def test_run_git_tree_kills_and_reaps_on_cancellation(monkeypatch) -> None:
    """A shutdown that cancels run_git reaps the detached child BEFORE propagating.

    The child is session-detached, so if cancellation propagated without the
    reap the ``git merge`` would keep rewriting the working tree after
    ``vault_write_lock`` releases and a restarted writer would overlap it. The
    reap must run and be awaited, and the original ``CancelledError`` must still
    propagate so the caller's cancellation semantics are unchanged.
    """
    communicate = MagicMock(return_value=_communicate_result())
    proc = SimpleNamespace(communicate=communicate)
    spawn = AsyncMock(return_value=proc)
    reap = AsyncMock()
    monkeypatch.setattr(git_ops.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(git_ops.platform_compat, "kill_and_reap", reap)
    monkeypatch.setattr(git_ops, "_git_bin", lambda: "git")

    async def _cancelled(awaitable, timeout):
        # wait_for owns and cancels the communicate coroutine when the task is
        # cancelled. Close it here, then surface the cancellation run_git must
        # handle without a real event-loop shutdown.
        awaitable.close()
        raise asyncio.CancelledError

    monkeypatch.setattr(git_ops.asyncio, "wait_for", _cancelled)

    with pytest.raises(asyncio.CancelledError):
        await git_ops.run_git(["merge", "--no-edit", "FETCH_HEAD"], timeout=7)

    reap.assert_awaited_once_with(proc)
    assert communicate.call_count == 1


@pytest.mark.asyncio
async def test_sync_reaps_stale_tmp_packs_when_the_fetch_times_out(monkeypatch, tmp_path) -> None:
    """A fetch killed by its timeout leaves its partial ``tmp_pack_*`` in the vault.

    The auto-sync loop runs ``sync`` on a timer, so each killed fetch would add one
    orphan forever. The reap must run on the timeout path and still let the
    ``GitError`` through; a pack younger than the threshold may belong to a live
    fetch and is left alone.
    """
    from kiro_crew.git_tmp_packs import TMP_PACK_MAX_AGE_S

    vault = tmp_path / "vault"
    pack_dir = vault / ".git" / "objects" / "pack"
    pack_dir.mkdir(parents=True)
    now = time.time()
    stale = pack_dir / "tmp_pack_killed"
    stale.write_bytes(b"\0" * 8)
    os.utime(stale, (now - 10 * TMP_PACK_MAX_AGE_S, now - 10 * TMP_PACK_MAX_AGE_S))
    live = pack_dir / "tmp_pack_inflight"
    live.write_bytes(b"\0" * 8)

    async def fake_run_git(args, cwd=None, **kwargs):
        if args[0] == "fetch":
            raise git_ops.GitError(f"git fetch timed out after {kwargs.get('timeout')}s")
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return 0, "main\n", ""
        if args[:2] == ["config", "--get-all"] and args[2] == "remote.origin.url":
            return 0, "https://example.invalid/notes.git\n", ""
        if args[0] == "config":
            return 1, "", ""
        return 0, "", ""

    monkeypatch.setattr(git_ops, "run_git", fake_run_git)

    with pytest.raises(git_ops.GitError, match="git fetch timed out"):
        await git_ops.sync(str(vault), branch="main", notes_only=True)

    assert not stale.exists(), "a timed-out fetch must not skip the reap"
    assert live.exists(), "a pack younger than the threshold may be a live fetch"
