"""push_guard.py's ``--squash`` on a git older than ``git hook run``.

Below git 2.36 there is no ``git hook run``, so ``--squash`` starts each message hook
itself, as that command does. These tests force that path on any git by replacing
``_git_version``, and hold it to what ``git hook run`` gives the same hook. A version
``git version`` does not name sends the squash down the path every git has.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import push_guard_helpers
import pytest
from push_guard_helpers import (
    _PG,
    PUSH_GUARD,
    WindowsSys,
    _feature,
    _fixture_git_env,
    _git,
    _inprocess,
    _install_hooks,
    _land_on_main,
    _load_push_guard,
    _rev,
    _write_message,
)
from spawn_test_helpers import unblocked_signals

from kiro_crew import platform_compat
from kiro_crew.testing.wait import default_timeout, wait_until

# pytest resolves a fixture in the requesting test's module, so each shared
# fixture this module uses is bound here by name.
_no_inherited_git_c = push_guard_helpers._no_inherited_git_c
_repo_pair_template = push_guard_helpers._repo_pair_template
repo_pair = push_guard_helpers.repo_pair

#: The version the forced path reads: below git hook run, so the guard starts the hooks.
OLD_GIT = (2, 35)

LINES = "".join(f"line {i}\n" for i in range(1, 21))


def _real_git() -> str | None:
    """The git binary itself, asked once of the git on PATH, at import: before any test
    redirects XDG config, changes directory or replaces PATH.

    git names its own exec path, which holds the binary (``git`` or ``git.exe``). A
    version-manager shim (mise, asdf) on PATH leads to that binary but cannot start
    once PATH is replaced, so the owned PATH links the binary instead. None when no git
    answers or its exec path holds none.
    """
    found = shutil.which("git")
    if found is None:
        return None
    try:
        exec_path = subprocess.run(
            [found, "--exec-path"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return shutil.which("git", path=exec_path) if exec_path else None


REAL_GIT = _real_git()


def _host_git() -> tuple[int, int]:
    if REAL_GIT is None:
        return (0, 0)
    out = subprocess.run(
        [REAL_GIT, "version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    ).stdout
    match = re.search(r"git version (\d+)\.(\d+)", out)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def _edit(text: str, old: str, new: str) -> str:
    assert old in text, old
    return text.replace(old, new, 1)


_RECORDING_HOOK = """\
{{
  printf 'cwd=%s\\n' "$(pwd -P)"
  printf 'argv0=%s\\n' "$0"
  printf 'argc=%s\\n' "$#"
  if IFS= read -r line; then printf 'stdin=%s\\n' "$line"; else printf 'stdin=eof\\n'; fi
  printf 'GIT_PREFIX=%s\\n' "${{GIT_PREFIX-unset}}"
  printf 'GIT_EXEC_PATH=%s\\n' "${{GIT_EXEC_PATH-unset}}"
  printf 'PATH1=%s\\n' "${{PATH%%:*}}"
  printf 'GIT_EDITOR=%s\\n' "${{GIT_EDITOR-unset}}"
  printf 'GIT_INDEX_FILE=%s\\n' "${{GIT_INDEX_FILE-unset}}"
  printf 'GIT_DIR=%s\\n' "${{GIT_DIR-unset}}"
}} > {record}
echo hook-stdout
echo hook-stderr >&2
"""

#: Runs push_guard.py's main() with ``_git_version`` replaced, in a child of its own,
#: so the test owns the guard's stdin and both its output streams.
_DRIVER = """\
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("push_guard_driven", sys.argv[1])
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
if sys.argv[2] != "-":
    forced = tuple(int(part) for part in sys.argv[2].split("."))
    guard._git_version = lambda: forced
sys.exit(guard.main(sys.argv[3:]))
"""

#: (the version the guard reads, or None for this git's own) per way the hooks start.
RUNNERS = {
    "git hook run": None,
    "the guard": OLD_GIT,
}

needs_hook_run = pytest.mark.skipif(
    _host_git() < _PG._HOOK_RUN_GIT, reason="the reference run needs git hook run (git 2.36)"
)


def _runner_param(name: str):
    marks = [needs_hook_run] if RUNNERS[name] is None else []
    return pytest.param(RUNNERS[name], id=name, marks=marks)


RUNNER_PARAMS = [_runner_param(name) for name in RUNNERS]


def _owned_path(tmp_path: Path, *dirs: Path) -> str:
    """A PATH the test owns: ``dirs``, then a directory holding only this git.

    No ``.`` entry and no host command of a hook's name can be on it, so a hook name git
    looks up on PATH finds only what the test put there.
    """
    own = tmp_path / "owned-bin"
    if not own.exists():
        own.mkdir()
        (own / "git").symlink_to(_which_git())
    return os.pathsep.join([*(str(d) for d in dirs), str(own)])


#: The one interpreter a module's hook cases run through: it loads push_guard.py once, then
#: forks a process per case, which takes the case's working directory, environment, stdin
#: and output files at fds 0, 1 and 2 (the guard sends a hook's output to its fd 2) and the
#: git version the case forces, and runs main(). Requests and replies travel on private
#: copies of the pipes; the server's fds 0 and 1 point at the null device.
_GUARD_SERVER = r"""
import importlib.util, json, os, sys, traceback

spec = importlib.util.spec_from_file_location("push_guard_served", sys.argv[1])
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
requests = os.fdopen(os.dup(0), "r", encoding="utf-8")
replies = os.fdopen(os.dup(1), "w", encoding="utf-8")
null = os.open(os.devnull, os.O_RDWR)
os.dup2(null, 0)
os.dup2(null, 1)
for line in requests:
    req = json.loads(line)
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            requests.close()
            replies.close()
            for fd, path, flags in (
                (0, req["stdin"], os.O_RDONLY),
                (1, req["stdout"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC),
                (2, req["stderr"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC),
            ):
                target = os.open(path, flags, 0o600)
                os.dup2(target, fd)
                os.close(target)
            os.chdir(req["cwd"])
            os.environ.clear()
            os.environ.update(req["env"])
            if req["version"] is not None:
                forced = tuple(req["version"])
                guard._git_version = lambda: forced
            code = guard.main(req["argv"])
        except BaseException:
            traceback.print_exc()
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(code if isinstance(code, int) else 1)
    _, status = os.waitpid(pid, 0)
    reply = {"id": req["id"], "returncode": os.waitstatus_to_exitcode(status)}
    replies.write(json.dumps(reply) + "\n")
    replies.flush()
"""


class _GuardChild:
    """The module's one push_guard.py interpreter (_GUARD_SERVER), started on first use."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._replies: queue.Queue[str] = queue.Queue()
        self._next_id = 0

    def _start(self) -> None:
        self._errors = tempfile.TemporaryFile()
        with unblocked_signals():
            self._proc = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-B", "-c", _GUARD_SERVER, PUSH_GUARD],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._errors,
                text=True,
                encoding="utf-8",
                start_new_session=True,
            )
        self._replies = queue.Queue()
        replies, stdout = self._replies, self._proc.stdout
        assert stdout is not None

        def pump() -> None:
            for line in stdout:
                replies.put(line)
            replies.put("")  # end of file: the server is gone

        threading.Thread(target=pump, daemon=True).start()

    def run(
        self, argv: list[str], *, cwd: str, env: dict[str, str], stdin: bytes, version, files: Path
    ) -> tuple[int, str, str]:
        """Run ``push_guard.py argv`` as its own process would; (rc, stdout, stderr)."""
        if self._proc is None:
            self._start()
        assert self._proc is not None and self._proc.stdin is not None
        self._next_id += 1
        case = files / f"guard-case-{self._next_id}"
        case.mkdir()
        (case / "stdin").write_bytes(stdin)
        request = {
            "id": self._next_id,
            "argv": argv,
            "cwd": cwd,
            "env": env,
            "version": version,
            "stdin": str(case / "stdin"),
            "stdout": str(case / "stdout"),
            "stderr": str(case / "stderr"),
        }
        self._proc.stdin.write(json.dumps(request) + "\n")
        self._proc.stdin.flush()
        try:
            line = self._replies.get(timeout=default_timeout())  # flake-ok: default_timeout()
        except queue.Empty:
            self.close(kill=True)
            raise AssertionError(f"push_guard.py gave no verdict for {argv}") from None
        if not line:
            self.close()
            raise AssertionError(f"the push_guard.py child exited during {argv}")
        reply = json.loads(line)
        assert reply["id"] == self._next_id, reply
        read = lambda name: (case / name).read_bytes().decode("utf-8", "replace")  # noqa: E731
        return reply["returncode"], read("stdout"), read("stderr")

    def close(self, kill: bool = False) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if kill:
            platform_compat.kill_process_tree(proc.pid, platform_compat.SIGKILL)
        elif proc.stdin is not None:
            proc.stdin.close()
        try:
            proc.wait(timeout=default_timeout())
        finally:
            if proc.poll() is None:
                platform_compat.kill_process_tree(proc.pid, platform_compat.SIGKILL)
                proc.wait(timeout=default_timeout())
            self._errors.close()


@pytest.fixture(scope="module")
def guard_child():
    child = _GuardChild()
    yield child
    child.close()


def _squash_driven(
    guard_child: _GuardChild,
    cwd: str,
    tmp_path: Path,
    version: tuple[int, int] | None,
    path_dirs: tuple[Path, ...] = (),
) -> tuple[int, str, str]:
    """``--squash`` in a process of its own, its stdin fed a line the hooks must never read,
    on a PATH of ``path_dirs`` and this git (_owned_path)."""
    env = {**os.environ, "PATH": _owned_path(tmp_path, *path_dirs)}
    return guard_child.run(
        ["--base", "main", "--squash"],
        cwd=cwd,
        env=env,
        stdin=b"from-the-caller\n",
        version=list(version) if version is not None else None,
        files=tmp_path,
    )


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="the guard starts hooks itself on POSIX")
# One worker runs every case, through the one guard_child its module starts there.
@pytest.mark.xdist_group(name="push_guard_old_git_hook_cases")
class TestMessageHooksBelowHookRun:
    """``--squash`` with no git hook run: each message hook starts as that command starts it."""

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_hook_sees_what_git_hook_run_gives_it(
        self, repo_pair, guard_child, tmp_path, version
    ):
        """Directory, ``$0``, arguments, stdin, environment and where its output goes."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        git_dir = Path(_git(clone_dir, "rev-parse", "--absolute-git-dir"))
        record = tmp_path / "record.txt"
        hook = git_dir / "hooks" / "commit-msg"
        hook.parent.mkdir(exist_ok=True)
        body = _RECORDING_HOOK.format(record=shlex.quote(str(record)))
        hook.write_text("#!/bin/sh\n" + body, newline="\n")
        hook.chmod(0o755)
        _write_message(clone_dir)
        sub = Path(clone_dir, "sub")
        sub.mkdir()

        rc, stdout, stderr = _squash_driven(guard_child, str(sub), tmp_path, version)
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        seen = dict(line.split("=", 1) for line in record.read_text().splitlines())
        exec_path = _git(clone_dir, "--exec-path")
        index = seen.pop("GIT_INDEX_FILE")
        assert re.fullmatch(re.escape(str(git_dir)) + r"/push_guard-squash-\d+\.index", index)
        assert seen == {
            "cwd": os.path.realpath(clone_dir),
            "argv0": ".git/hooks/commit-msg",
            "argc": "1",
            "stdin": "eof",
            "GIT_PREFIX": "sub/",
            "GIT_EXEC_PATH": exec_path,
            "PATH1": exec_path,
            "GIT_EDITOR": ":",
            # A .git directory: git exports no GIT_DIR (the linked worktree case below does).
            "GIT_DIR": "unset",
        }
        assert "hook-stdout" in stderr and "hook-stderr" in stderr
        assert "hook-stdout" not in stdout and "hook-stderr" not in stdout

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_hook_file_that_is_not_executable_is_not_run(
        self, repo_pair, guard_child, tmp_path, version
    ):
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        hooks = _install_hooks(clone_dir, tmp_path, commit_msg='echo "Tag: ran" >> "$1"\n')
        (hooks / "commit-msg").chmod(0o644)
        _write_message(clone_dir)
        rc, stdout, stderr = _squash_driven(guard_child, clone_dir, tmp_path, version)
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        assert "Tag: ran" not in _git(clone_dir, "log", "-1", "--format=%B")

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_hook_with_no_interpreter_line_runs_under_sh(
        self, repo_pair, guard_child, tmp_path, version
    ):
        """git hands a file the kernel will not execute to the shell; so does the guard."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        hooks = tmp_path / "hooks"
        hooks.mkdir()
        hook = hooks / "commit-msg"
        hook.write_text('printf "\\nTag: from sh\\n" >> "$1"\n', newline="\n")
        hook.chmod(0o755)
        _git(clone_dir, "config", "core.hooksPath", str(hooks))
        _write_message(clone_dir)
        rc, stdout, stderr = _squash_driven(guard_child, clone_dir, tmp_path, version)
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        assert "Tag: from sh" in _git(clone_dir, "log", "-1", "--format=%B")

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_rejecting_hook_refuses_with_its_exit_code(
        self, repo_pair, guard_child, tmp_path, version
    ):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        _install_hooks(clone_dir, tmp_path, prepare_commit_msg="echo no-ticket >&2\nexit 3\n")
        _write_message(clone_dir)
        rc, _, stderr = _squash_driven(guard_child, clone_dir, tmp_path, version)
        assert rc == 40, stderr
        assert "prepare-commit-msg hook rejected the squash message (exit 3)" in stderr
        assert "no-ticket" in stderr
        assert _rev(clone_dir, "HEAD") == head

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_hook_in_a_linked_worktree_gets_the_git_dir_git_exports(
        self, repo_pair, guard_child, tmp_path, version
    ):
        """A worktree whose ``.git`` is a file: git exports GIT_DIR to the hook, and so does
        the guard, with the same directory."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        _git(clone_dir, "checkout", "-q", "main")
        linked = str(tmp_path / "linked")
        _git(clone_dir, "worktree", "add", "-q", linked, "feature/x")
        record = tmp_path / "git-dir.txt"
        _install_hooks(
            clone_dir,
            tmp_path,
            commit_msg=f'printf "%s\\n" "${{GIT_DIR-unset}}" > {shlex.quote(str(record))}\n',
        )
        _write_message(linked)
        rc, stdout, stderr = _squash_driven(guard_child, linked, tmp_path, version)
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        assert record.read_text().strip() == _git(linked, "rev-parse", "--absolute-git-dir")

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_hooks_path_of_dot_is_refused_as_git_refuses_it(
        self, repo_pair, guard_child, tmp_path, version
    ):
        """With ``core.hooksPath=.`` git names the hook with no slash and looks that name up
        on PATH, so the file at the top of the worktree never runs and the squash is
        refused; the guard looks it up the same way."""
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        mark = tmp_path / "hook-ran"
        hook = Path(clone_dir, "commit-msg")
        hook.write_text(f"#!/bin/sh\necho ran > {shlex.quote(str(mark))}\n", newline="\n")
        hook.chmod(0o755)
        _git(clone_dir, "config", "core.hooksPath", ".")
        _write_message(clone_dir)
        rc, _, stderr = _squash_driven(guard_child, clone_dir, tmp_path, version)
        assert rc == 40 and "commit-msg hook rejected the squash message" in stderr, stderr
        assert not mark.exists()
        assert _rev(clone_dir, "HEAD") == head

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_hook_found_on_path_with_no_interpreter_line_runs_from_there(
        self, repo_pair, guard_child, tmp_path, version
    ):
        """With ``core.hooksPath=.`` git looks the hook's name up on PATH; a file found there
        with no ``#!`` line goes to the shell by the path found. The file of that name at
        the top of the worktree never runs, on either path."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        at_top, on_path = tmp_path / "top-ran", tmp_path / "path-ran"
        top_hook = Path(clone_dir, "commit-msg")
        top_hook.write_text(f"#!/bin/sh\necho ran > {shlex.quote(str(at_top))}\n", newline="\n")
        top_hook.chmod(0o755)
        path_dir = tmp_path / "on-path"
        path_dir.mkdir()
        path_hook = path_dir / "commit-msg"
        path_hook.write_text(f"echo ran > {shlex.quote(str(on_path))}\n", newline="\n")
        path_hook.chmod(0o755)
        _git(clone_dir, "config", "core.hooksPath", ".")
        _write_message(clone_dir)
        rc, stdout, stderr = _squash_driven(guard_child, clone_dir, tmp_path, version, (path_dir,))
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        assert on_path.exists() and not at_top.exists()

    @pytest.mark.parametrize("spelling", ["sub/..", "../<repo>"])
    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_hooks_path_with_a_slash_runs_the_file_it_names(
        self, repo_pair, guard_child, tmp_path, version, spelling
    ):
        """A core.hooksPath that resolves to the top of the worktree but keeps a slash
        (``sub/..``, ``../<repo>``) names a path git runs as it is, with that path as
        ``$0``; it is never looked up on PATH."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        Path(clone_dir, "sub").mkdir()
        hooks_path = spelling.replace("<repo>", Path(clone_dir).name)
        record = tmp_path / "argv0.txt"
        hook = Path(clone_dir, "commit-msg")
        hook.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$0" > {shlex.quote(str(record))}\n', newline="\n"
        )
        hook.chmod(0o755)
        _git(clone_dir, "config", "core.hooksPath", hooks_path)
        _write_message(clone_dir)
        rc, stdout, stderr = _squash_driven(guard_child, clone_dir, tmp_path, version)
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        assert record.read_text().strip() == hooks_path + "/commit-msg"

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_an_empty_path_entry_finds_the_hook_at_the_top_by_its_bare_name(
        self, repo_pair, guard_child, tmp_path, version
    ):
        """With ``core.hooksPath=.`` and an empty PATH entry, git's PATH lookup finds the
        hook in the top directory, where it runs, and leaves ``$0`` the bare name."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        record = tmp_path / "argv0.txt"
        hook = Path(clone_dir, "commit-msg")
        hook.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$0" > {shlex.quote(str(record))}\n', newline="\n"
        )
        hook.chmod(0o755)
        _git(clone_dir, "config", "core.hooksPath", ".")
        _write_message(clone_dir)
        env = {**os.environ, "PATH": os.pathsep + _owned_path(tmp_path)}
        rc, stdout, stderr = guard_child.run(
            ["--base", "main", "--squash"],
            cwd=clone_dir,
            env=env,
            stdin=b"",
            version=list(version) if version is not None else None,
            files=tmp_path,
        )
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        assert record.read_text().strip() == "commit-msg"

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_bare_name_hook_with_no_interpreter_line_never_runs_a_later_path_entry(
        self, repo_pair, guard_child, tmp_path, version
    ):
        """With ``core.hooksPath=.`` and an empty PATH entry, git finds the hook at the top
        and, when it has no ``#!`` line, runs that same file with the shell. A file of the
        hook's name on a later PATH entry never runs in its place."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        at_top, later = tmp_path / "top-ran", tmp_path / "later-ran"
        top_hook = Path(clone_dir, "commit-msg")
        top_hook.write_text(f"echo ran > {shlex.quote(str(at_top))}\n", newline="\n")
        top_hook.chmod(0o755)
        later_dir = tmp_path / "later"
        later_dir.mkdir()
        later_hook = later_dir / "commit-msg"
        later_hook.write_text(f"#!/bin/sh\necho ran > {shlex.quote(str(later))}\n", newline="\n")
        later_hook.chmod(0o755)
        _git(clone_dir, "config", "core.hooksPath", ".")
        _write_message(clone_dir)
        path = os.pathsep.join(["", _owned_path(tmp_path), str(later_dir)])
        rc, stdout, stderr = guard_child.run(
            ["--base", "main", "--squash"],
            cwd=clone_dir,
            env={**os.environ, "PATH": path},
            stdin=b"",
            version=list(version) if version is not None else None,
            files=tmp_path,
        )
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        assert at_top.exists() and not later.exists()

    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_bare_name_hook_that_cannot_start_is_refused_not_found_further_along_path(
        self, repo_pair, guard_child, tmp_path, version
    ):
        """A hook git finds by its bare name whose ``#!`` interpreter does not exist cannot
        start, so the squash is refused; a file of that name on a later PATH entry never
        runs instead."""
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        later = tmp_path / "later-ran"
        top_hook = Path(clone_dir, "commit-msg")
        top_hook.write_text(f"#!{tmp_path / 'no-such-shell'}\nexit 0\n", newline="\n")
        top_hook.chmod(0o755)
        later_dir = tmp_path / "later"
        later_dir.mkdir()
        later_hook = later_dir / "commit-msg"
        later_hook.write_text(f"#!/bin/sh\necho ran > {shlex.quote(str(later))}\n", newline="\n")
        later_hook.chmod(0o755)
        _git(clone_dir, "config", "core.hooksPath", ".")
        _write_message(clone_dir)
        path = os.pathsep.join(["", _owned_path(tmp_path), str(later_dir)])
        rc, _, stderr = guard_child.run(
            ["--base", "main", "--squash"],
            cwd=clone_dir,
            env={**os.environ, "PATH": path},
            stdin=b"",
            version=list(version) if version is not None else None,
            files=tmp_path,
        )
        assert rc == 40 and "commit-msg hook rejected the squash message" in stderr, stderr
        assert not later.exists()
        assert _rev(clone_dir, "HEAD") == head

    def test_a_hook_stopped_at_its_bound_refuses_and_its_background_child_outlives_it(
        self, repo_pair, tmp_path, monkeypatch
    ):
        """A hook that waits on a child it started: at the bound the guard stops the hook
        alone, as it stops every child, and refuses the squash. The child it started in the
        background still runs, as it does when a stopped `git hook run` stops its hook."""
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        mark = tmp_path / "child-pid"
        # An interpreter by absolute path that waits until it is signalled: no `sleep` from PATH.
        waiter = " ".join(
            shlex.quote(a) for a in (sys.executable, "-c", "import signal; signal.pause()")
        )
        _install_hooks(
            clone_dir,
            tmp_path,
            commit_msg=f"{waiter} &\necho $! > {shlex.quote(str(mark))}\nwait\n",
        )
        _write_message(clone_dir)
        monkeypatch.setenv("PATH", _owned_path(tmp_path))
        overrides = {"HOOK_TIMEOUT_S": 5, "_git_version": lambda: OLD_GIT}
        try:
            rc, _, stderr = _inprocess(
                monkeypatch, clone_dir, extra_args=["--squash"], overrides=overrides
            )
            assert rc == 40, stderr
            assert "commit-msg hook rejected the squash message (timed out)" in stderr, stderr
            child = _planted_pid(mark)
            assert child is not None, "the hook never started its child"
            assert not _gone(child), f"the hook's child {child} was stopped with the hook"
        finally:
            _stop_planted(mark)
        assert _rev(clone_dir, "HEAD") == head

    @pytest.mark.parametrize("change", ["installs commit-msg", "moves core.hooksPath"])
    @pytest.mark.parametrize("version", RUNNER_PARAMS)
    def test_a_hook_is_found_right_before_it_runs(
        self, repo_pair, guard_child, tmp_path, version, change
    ):
        """Each ``git hook run`` finds its hook as it starts, so the commit-msg a
        prepare-commit-msg hook installs, or the one under the core.hooksPath it moves to,
        is the one that runs, on both paths."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        hooks = tmp_path / "hooks"
        tag = '#!/bin/sh\nprintf "\\nTag: {}\\n" >> "$1"\n'
        if change == "installs commit-msg":
            staged = tmp_path / "staged-commit-msg"
            staged.write_text(tag.format("installed"), newline="\n")
            staged.chmod(0o755)
            copy = "import shutil, sys; shutil.copy(sys.argv[1], sys.argv[2])"
            argv = (sys.executable, "-c", copy, str(staged), str(hooks / "commit-msg"))
            _install_hooks(
                clone_dir,
                tmp_path,
                prepare_commit_msg=" ".join(shlex.quote(a) for a in argv) + "\n",
            )
            want, unwanted = "Tag: installed", None
        else:
            moved = tmp_path / "moved-hooks"
            moved.mkdir()
            (moved / "commit-msg").write_text(tag.format("moved"), newline="\n")
            (moved / "commit-msg").chmod(0o755)
            _install_hooks(
                clone_dir,
                tmp_path,
                prepare_commit_msg=f"git config core.hooksPath {shlex.quote(str(moved))}\n",
                commit_msg='printf "\\nTag: stale\\n" >> "$1"\n',
            )
            want, unwanted = "Tag: moved", "Tag: stale"
        _write_message(clone_dir)
        rc, stdout, stderr = _squash_driven(guard_child, clone_dir, tmp_path, version)
        assert rc == 0, f"stdout: {stdout}\nstderr: {stderr}"
        message = _git(clone_dir, "log", "-1", "--format=%B")
        assert want in message, message
        assert unwanted is None or unwanted not in message, message

    def test_the_way_out_of_a_moved_base_conflict_works_with_a_message_hook(
        self, repo_pair, tmp_path, monkeypatch
    ):
        """A moved base that conflicts has one way out: rebase onto the fresh base, then
        --squash. Below git 2.36 that squash runs the repository's commit-msg hook, and the
        squashed commit sits on the fresh base, which needs no merge check on any git."""
        clone_dir, _ = repo_pair
        _land_on_main(clone_dir, {"a.txt": LINES}, "feat: base")
        _feature(clone_dir, {"a.txt": _edit(LINES, "line 5\n", "ours\n")})
        _land_on_main(clone_dir, {"a.txt": _edit(LINES, "line 5\n", "theirs\n")}, "feat: up")
        _git(clone_dir, "checkout", "-q", "feature/x")
        _install_hooks(clone_dir, tmp_path, commit_msg='printf "\\nChange-Id: I123\\n" >> "$1"\n')
        old = {"_git_version": lambda: OLD_GIT}
        rebase = subprocess.run(
            ["git", "rebase", "-q", "refs/remotes/origin/main"],
            cwd=clone_dir,
            capture_output=True,
            env=_fixture_git_env(),
            timeout=default_timeout(),
        )
        assert rebase.returncode != 0, "the rebase was expected to stop on the conflict"
        Path(clone_dir, "a.txt").write_text(_edit(LINES, "line 5\n", "both\n"))
        _git(clone_dir, "add", "a.txt")
        _git(clone_dir, "-c", "core.editor=true", "rebase", "--continue")
        _write_message(clone_dir)
        rc, stdout, stderr = _inprocess(
            monkeypatch, clone_dir, extra_args=["--squash", "--", "a.txt"], overrides=old
        )
        assert rc == 0 and "SQUASHED" in stdout, stderr
        assert "Change-Id: I123" in _git(clone_dir, "log", "-1", "--format=%B")
        rc, stdout, stderr = _inprocess(
            monkeypatch, clone_dir, extra_args=["--require-single-on-base"], overrides=old
        )
        assert rc == 0 and "SAFE TO PUSH" in stdout, stderr

    def test_an_interrupt_during_a_hook_the_guard_started_leaves_no_files(
        self, repo_pair, tmp_path
    ):
        """SIGTERM while the guard's own hook child runs: refused, branch and git dir clean."""
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        mark = tmp_path / "hook-started"
        waiter = (
            "import os, signal, sys; "
            "signal.signal(signal.SIGTERM, signal.SIG_DFL); "
            "open(sys.argv[1] + '.tmp', 'w').close(); "
            "os.replace(sys.argv[1] + '.tmp', sys.argv[1]); "
            "signal.pause()"
        )
        _install_hooks(
            clone_dir,
            tmp_path,
            commit_msg="exec "
            + " ".join(shlex.quote(a) for a in (sys.executable, "-c", waiter, str(mark)))
            + "\n",
        )
        _write_message(clone_dir)
        driver = tmp_path / "driver.py"
        driver.write_text(_DRIVER, encoding="utf-8")
        with unblocked_signals():
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    str(driver),
                    PUSH_GUARD,
                    "2.35",
                    "--base",
                    "main",
                    "--squash",
                ],
                cwd=clone_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        try:
            wait_until(
                lambda: mark.exists() or proc.poll() is not None,
                describe=lambda: f"hook mark {mark} absent, guard exit {proc.poll()}",
            )
            assert mark.exists(), "the hook never started"
            os.killpg(proc.pid, signal.SIGTERM)
            _, err = proc.communicate(timeout=default_timeout())
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=default_timeout())
        assert proc.returncode == 40 and b"interrupted" in err, err
        assert _rev(clone_dir, "HEAD") == head
        git_dir = Path(_git(clone_dir, "rev-parse", "--absolute-git-dir"))
        assert not list(git_dir.glob("push_guard-squash-*"))


def test_below_hook_run_windows_squashes_when_no_message_hook_exists(repo_pair, monkeypatch):
    """The Windows refusal (test_push_guard_squash) is for a hook that exists; with none,
    there is nothing to start and the squash goes ahead."""
    clone_dir, _ = repo_pair
    _feature(clone_dir)
    _write_message(clone_dir)
    rc, stdout, stderr = _inprocess(
        monkeypatch,
        clone_dir,
        extra_args=["--squash"],
        overrides={"_git_version": lambda: OLD_GIT, "sys": WindowsSys()},
    )
    assert rc == 0 and "SQUASHED" in stdout, stderr


@pytest.mark.parametrize("hook", ["prepare-commit-msg", "commit-msg"])
def test_below_hook_run_windows_refuses_for_a_message_hook_with_only_an_exe(
    repo_pair, tmp_path, monkeypatch, hook
):
    """Git for Windows runs ``<hook>.exe`` when ``<hook>`` is absent, so that file is a
    message hook too, and the squash is refused rather than made without it."""
    clone_dir, _ = repo_pair
    head = _feature(clone_dir)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    exe = hooks / (hook + ".exe")
    exe.write_bytes(b"MZ")
    exe.chmod(0o755)
    _git(clone_dir, "config", "core.hooksPath", str(hooks))
    _write_message(clone_dir)
    rc, _, stderr = _inprocess(
        monkeypatch,
        clone_dir,
        extra_args=["--squash"],
        overrides={"_git_version": lambda: OLD_GIT, "sys": WindowsSys()},
    )
    assert rc == 40 and "on Windows" in stderr and "needs git 2.36" in stderr, stderr
    assert _rev(clone_dir, "HEAD") == head


class TestGitVersion:
    @pytest.mark.parametrize(
        ("printed", "read"),
        [
            ("git version 2.34.1", (2, 34)),
            ("git version 2.39.3 (Apple Git-145)", (2, 39)),
            ("git version 2.47.1.windows.2", (2, 47)),
            ("hub version 2.14.2\ngit version 2.25.1", (2, 25)),
            ("wrapper git version 3.0\ngit version 2.34.1", (2, 34)),
        ],
    )
    def test_the_version_is_read_from_the_git_version_line(self, printed, read):
        guard = _load_push_guard()
        guard.run = lambda args, **_kw: (0, printed, "")
        assert guard._git_version() == read

    @pytest.mark.parametrize("printed", ["git version", "hub version 2.14.2", "", "2.34.1"])
    def test_a_line_that_names_no_version_reads_as_older_than_every_floor(self, printed):
        """(0, 0), so the squash takes the path every git has (the guard's own runner)."""
        guard = _load_push_guard()
        guard.run = lambda args, **_kw: (0, printed, "")
        assert guard._git_version() == (0, 0)


def _unreadable_version_git(tmp_path: Path) -> list[str]:
    """A git whose ``git version`` names no version; every other command is the real git."""
    fake = tmp_path / "fake_git.py"
    fake.write_text(
        "import subprocess, sys\n"
        "if sys.argv[1:2] == ['version']:\n"
        "    print('git version (built from a tree with no tag)')\n"
        "    sys.exit(0)\n"
        "sys.exit(subprocess.call([{!r}] + sys.argv[1:]))\n".format(_which_git()),
        encoding="utf-8",
    )
    return [sys.executable, str(fake)]


class TestAnUnreadableVersionTakesThePathEveryGitHas:
    """A version read as 0.0 sends the squash down the guard's own runner, which every git
    has, and a refusal that names the version quotes git's own words."""

    @pytest.mark.skipif(not platform_compat.IS_POSIX, reason="the guard starts hooks on POSIX")
    def test_the_squash_starts_the_message_hooks_itself(self, repo_pair, tmp_path, monkeypatch):
        """Not read as git 0.0, which is older than every floor: the hook still runs."""
        clone_dir, _ = repo_pair
        _feature(clone_dir)
        _install_hooks(clone_dir, tmp_path, commit_msg='printf "\\nTag: hooked\\n" >> "$1"\n')
        _write_message(clone_dir)
        rc, stdout, stderr = _inprocess(
            monkeypatch, clone_dir, _unreadable_version_git(tmp_path), extra_args=["--squash"]
        )
        assert rc == 0 and "SQUASHED" in stdout, f"stdout: {stdout}\nstderr: {stderr}"
        assert "Tag: hooked" in _git(clone_dir, "log", "-1", "--format=%B")

    def test_on_windows_a_message_hook_refuses_quoting_the_unread_version(
        self, repo_pair, tmp_path, monkeypatch
    ):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        _install_hooks(clone_dir, tmp_path, commit_msg="exit 0\n")
        _write_message(clone_dir)
        rc, _, stderr = _inprocess(
            monkeypatch,
            clone_dir,
            _unreadable_version_git(tmp_path),
            extra_args=["--squash"],
            overrides={"sys": WindowsSys()},
        )
        unread = "'git version (built from a tree with no tag)' names no version"
        assert rc == 40 and unread in stderr, stderr
        assert "on Windows" in stderr and "needs git 2.36" in stderr
        assert _rev(clone_dir, "HEAD") == head


def _which_git() -> str:
    """REAL_GIT, or a skip naming the missing capability."""
    if REAL_GIT is None:
        pytest.skip("no git binary in the exec path of a git on PATH")
    return REAL_GIT


def _gone(pid: int) -> bool:
    """No process has ``pid``, or it has exited and only waits to be reaped."""
    return not platform_compat.pid_exists(pid) or bool(platform_compat.pid_is_zombie(pid))


def _planted_pid(mark: Path) -> int | None:
    """The PID a hook wrote to ``mark``, or None when it wrote none (yet)."""
    try:
        return int(mark.read_text())
    except (OSError, ValueError):
        return None


def _stop_planted(mark: Path) -> None:
    """Stop the child whose PID a hook wrote to ``mark``, whatever the test found, and wait
    until it is gone."""
    child = _planted_pid(mark)
    if child is None or _gone(child):
        return
    os.kill(child, signal.SIGKILL)
    wait_until(lambda: _gone(child), describe=lambda: f"the planted child {child} still runs")
