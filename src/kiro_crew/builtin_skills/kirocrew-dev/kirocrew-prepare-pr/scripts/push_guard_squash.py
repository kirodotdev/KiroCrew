"""``--squash``: one commit of HEAD's tree on the base, through the message hooks.

It finds the default message file and the branch being squashed, decides whether git
or the guard itself starts the repository's hooks, applies the commit message cleanup
and the ``prepare-commit-msg``/``commit-msg`` hooks, writes the commit with ``commit-tree`` and
moves the branch onto it in one compare-and-swap. New work on how the squash commit is
made goes here.

Loaded by ``push_guard.py``, which rebinds every function defined here onto its own
globals, so the code runs as if it were written there and a name a test replaces on
``push_guard.py`` reaches it. This module therefore defines functions only: no module
state, no class, and nothing its functions read at import time.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from push_guard import (
        _HOOK_RUN_GIT,
        _HOOK_SHELL,
        _MESSAGE_PREFIX,
        HOOK_TIMEOUT_S,
        ChildResult,
        Refused,
        _ask,
        _changed,
        _commit_info,
        _git_paths,
        _head_ref,
        _interactive,
        _move_ref,
        _outcome,
        _refuse_unrecorded,
        _sha,
        _top,
        _unlink,
        _write_git_file,
        child_env,
        err,
        run_child,
    )
    from push_guard_record import _unrecorded, record_built


def squash_message_path(git_dir, branch):
    """Where --squash reads the message for ``branch`` (``/`` becomes ``-``)."""
    return os.path.join(git_dir, _MESSAGE_PREFIX + branch.replace("/", "-") + ".txt")


def _branch_ref():
    """refs/heads/<b> that HEAD points at (refuses a detached HEAD)."""
    ref = _head_ref()
    if not ref.startswith("refs/heads/"):
        err("REFUSED: HEAD is detached; check out your feature branch first.")
        raise Refused()
    return ref


def _git_version():
    """(major, minor) of this git, read from its own ``git version`` line.

    (0, 0) when no such line names a version: that reads as older than every floor, so
    each caller takes the path every git has, and a refusal naming the version quotes the
    raw output instead (_hooks_runnable). The line is matched whole, so a wrapper that
    prints its own version first is not read as git's.
    """
    match = re.search(r"(?m)^git version (\d+)\.(\d+)", _ask(["git", "version"])[1])
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def _hooks_runnable():
    """True when this git runs the message hooks by name; False when the guard runs them.

    ``git hook run`` arrived in git 2.36. Below it, and on a git whose version cannot be
    read (0.0), the guard starts each hook itself, as that command would (_run_hook_file).
    Not on Windows: a hook there is a ``#!`` script that only git's own launcher can
    start, so it refuses when one exists.
    """
    version = _git_version()
    if version >= _HOOK_RUN_GIT:
        return True
    if sys.platform == "win32" and any(os.path.exists(path) for path in _hook_files()):
        which = (
            "git {}.{}".format(*version)
            if version != (0, 0)
            else "this git ({!r} names no version)".format(_ask(["git", "version"])[1])
        )
        err(
            "REFUSED: {} cannot run the repository's commit message hooks for a squash on "
            "Windows (git hook run needs git {}.{} or later). Upgrade git and re-run.".format(
                which, *_HOOK_RUN_GIT
            )
        )
        raise Refused()
    return False


def _hook_files():
    """The files Git for Windows would run as prepare-commit-msg and commit-msg, named
    from this directory: each hook's path and, after it, that path plus ``.exe``.

    --git-path resolves through core.hooksPath, so each names the hook git would
    run, wherever the hooks live. A Windows git that finds no file at the path runs
    the ``.exe`` beside it instead (find_hook's STRIP_EXTENSION), so either one is a hook.
    """
    paths = _git_paths("hooks/prepare-commit-msg", "hooks/commit-msg")
    return [name for path in paths for name in (path, path + ".exe")]


def _hook_file_env(env, git_dir, top):
    """``env`` plus what git adds for a hook it runs: GIT_EXEC_PATH, GIT_PREFIX, its exec
    path first on PATH, and GIT_DIR when the worktree's ``.git`` is a file (a linked
    worktree, a submodule), where git exports the directory that file names."""
    exec_path = _ask(["git", "--exec-path"])[1]
    prefix = _ask(["git", "rev-parse", "--show-prefix"], raw=True)[1]
    path = os.environ.get("PATH", os.defpath)
    added = dict(
        GIT_EXEC_PATH=exec_path,
        GIT_PREFIX=os.fsdecode(prefix.rstrip(b"\n")),
        PATH=exec_path + os.pathsep + path,
    )
    if not os.path.isdir(os.path.join(top, ".git")):
        added["GIT_DIR"] = git_dir
    return dict(env, **added)


def _hook_path(top, hook):
    """The hook file named as git names it from the top of the worktree, where it runs.

    Taken whole from git, never rebuilt: ``core.hooksPath=sub/..`` names
    ``sub/../commit-msg``, a path git runs as it is, and ``.`` names a bare
    ``commit-msg``, which git looks up on PATH (_run_hook_file).
    """
    out = _ask(["git", "-C", top, "rev-parse", "--git-path", "hooks/" + hook], raw=True)[1]
    return os.fsdecode(out.rstrip(b"\n"))


def _run_hook_file(path, hook_args, env, top):
    """Run the hook file ``path`` as ``git hook run`` does, on a git that has no such command.

    From the top of the worktree, with ``$0`` as git names it there (_hook_path), stdin
    from the null device and its output on stderr (run_child's ``hook``). A name with no
    slash (``core.hooksPath=.``) is looked up on PATH first, as git's own launcher looks it
    up, so a file with no ``#!`` line goes to the shell by the name found. An empty PATH
    entry finds it in the top directory and leaves ``$0`` the bare name, as git does.
    A name git finds nowhere on PATH is not started (127), as git refuses it.
    """
    argv0 = executable = path
    if not os.path.dirname(path):
        found = _locate_in_path(path, env.get("PATH", ""), top)
        if not found:
            return ChildResult(127, b"", "{}: not found on PATH".format(path).encode(), False)
        # git execs the name it found, so a bare name is the hook's $0.
        argv0 = executable = found
    argv = [argv0, *hook_args]
    if not os.path.dirname(executable):
        argv, executable = _exec_bare_name_argv(argv), None
    return run_child(
        argv,
        child_env(probe=False, extra=env),
        HOOK_TIMEOUT_S,
        cwd=top,
        hook=True,
        executable=executable,
    )


def _exec_bare_name_argv(argv):
    """A command that execs ``argv[0]``, a name with no slash, as that very name.

    Popen looks such a name up on PATH again and, when exec fails at one entry (a file
    with no ``#!`` line), tries the next, so a file of the same name further along PATH
    could run in the hook's place. git execs the name it found and nothing else, and
    gives the shell a file the kernel will not execute. The interpreter execs in place,
    so the hook keeps its pid, with SIGPIPE and SIGXFSZ at their defaults as Popen leaves them.
    """
    code = (
        "import errno, os, signal, sys\n"
        "shell, argv = sys.argv[1], sys.argv[2:]\n"
        "for sig in (signal.SIGPIPE, signal.SIGXFSZ):\n"
        "    signal.signal(sig, signal.SIG_DFL)\n"
        "try:\n"
        "    os.execv(argv[0], argv)\n"
        "except OSError as exc:\n"
        "    if exc.errno != errno.ENOEXEC:\n"
        "        sys.stderr.write('{}: {}\\n'.format(argv[0], exc.strerror))\n"
        "        sys.exit(127)\n"
        "os.execv(shell, [shell, *argv])\n"
    )
    return [sys.executable, "-I", "-S", "-c", code, _HOOK_SHELL, *argv]


def _locate_in_path(name, path, top):
    """``name`` as git's launcher finds a command with no slash (run-command.c, locate_in_PATH).

    The first ``path`` entry holding a regular file of that name with its owner's execute
    bit, spelled as git spells it: an empty entry is the working directory, ``top``, and
    gives the bare name. None when no entry has one.
    """
    for entry in path.split(os.pathsep):
        found = os.path.join(entry, name) if entry else name
        try:
            mode = os.stat(os.path.join(top, found)).st_mode
        except OSError:
            continue
        if stat.S_ISREG(mode) and mode & stat.S_IXUSR:
            return found
    return None


def _stripspace(data, comments):
    args = ["git", "stripspace"] + (["--strip-comments"] if comments else [])
    return _ask(args, raw=True, input=data)[1]


def _cleanup_mode():
    rc, mode = _ask(["git", "config", "--get", "commit.cleanup"], answers=(0, 1))
    mode = mode if rc == 0 and mode else "default"
    if mode not in ("default", "strip", "whitespace", "verbatim", "scissors"):
        err("REFUSED: commit.cleanup is {!r}, which git commit rejects too.".format(mode))
        raise Refused()
    return mode


def _squash_message_file(git_dir):
    """The guard's own copy of the squash message while it is hooked and committed."""
    return os.path.join(git_dir, "push_guard-squash-{}.msg".format(os.getpid()))


def _hook_message(git_dir, message, tree):
    """``message`` (bytes) through the message hooks and cleaned as ``git commit -F`` does.

    prepare-commit-msg (source ``message``) and commit-msg run on it with an
    index of the squash's tree and GIT_EDITOR=":", as for any commit; then
    commit.cleanup applies (comments are stripped only when it is ``strip``).
    Returns the final bytes, or raises Refused (a hook rejected it, or it is
    empty).
    """
    mode = _cleanup_mode()
    text = message if mode == "verbatim" else _stripspace(message, comments=False)
    if not text.strip():
        err("REFUSED: the squash message is empty.")
        raise Refused()
    path = _squash_message_file(git_dir)
    index = os.path.join(git_dir, "push_guard-squash-{}.index".format(os.getpid()))
    _write_git_file(path, text)
    try:
        by_name = _hooks_runnable()
        env: "dict[str, str]" = {}
        top = "" if by_name else _top()
        for hook, hook_args in (("prepare-commit-msg", [path, "message"]), ("commit-msg", [path])):
            hook_file = ""
            if not by_name:
                # Found right before it runs, as each `git hook run` finds it: the hook
                # before it may have installed it or moved core.hooksPath. Only an
                # executable file is a hook, as git decides.
                hook_file = _hook_path(top, hook)
                if not os.access(os.path.join(top, hook_file), os.X_OK):
                    continue
            if not env:
                env = {"GIT_INDEX_FILE": index}
                _ask(["git", "read-tree", tree], env=env)
                env["GIT_EDITOR"] = ":"
                if not by_name:
                    env = _hook_file_env(env, git_dir, top)
            if by_name:
                res = _interactive(
                    ["git", "hook", "run", "--ignore-missing", hook, "--", *hook_args], env
                )
            else:
                res = _run_hook_file(hook_file, hook_args, env, top)
            if res.err:
                # Only a hook, or git, that could not be started reports here.
                err(res.err.decode("utf-8", "replace").rstrip())
            if res.timed_out or res.rc != 0:
                err(
                    "REFUSED: the {} hook rejected the squash message ({}); its "
                    "output is above. Nothing was moved.".format(hook, _outcome(res))
                )
                raise Refused()
        with open(path, "rb") as handle:
            hooked = handle.read()
    except OSError as exc:
        err("REFUSED: cannot read the hooked squash message: {}".format(exc))
        raise Refused()
    finally:
        _unlink(path)
        _unlink(index)
    final = hooked if mode == "verbatim" else _stripspace(hooked, comments=mode == "strip")
    if not final.strip():
        err("REFUSED: the squash message is empty after its hooks and commit.cleanup.")
        raise Refused()
    return final


def _squash(base, ref, pre, pinned, ahead, git_dir, message, vouched):
    """Squash the branch to one commit of ``pre``'s tree on ``pinned``; return its sha.

    ``pre``, ``pinned`` and ``ahead`` (the commits between them) are what the
    history checks vetted.  Every path the squash changes must be accounted
    for (_unrecorded) or named (``vouched``).  The commit object is made by
    ``commit-tree`` from ``pre``'s tree (never an index), signed when
    commit.gpgSign asks, with the message through the message hooks.  It is
    recorded first; then the branch moves exactly once, by compare-and-swap
    from ``pre`` to the new commit, so an interrupt anywhere leaves it at one
    or the other.
    Why: references/rationale.md.
    """
    if pre == pinned:
        err("REFUSED: HEAD is origin/{} itself — there is nothing to squash.".format(base))
        raise Refused()
    tree = _commit_info(pre)[0]
    if tree == _commit_info(pinned)[0]:
        err(
            "REFUSED: the branch changes nothing against origin/{}; nothing to squash.".format(base)
        )
        raise Refused()
    changed = _changed(pinned, tree)
    unknown = _unrecorded(git_dir, ref, changed, ahead, pinned, pre, vouched)
    if unknown:
        _refuse_unrecorded(unknown, "the branch", git_dir, base, "squash")
    if _sha(ref) != pre:
        err("REFUSED: {} moved while the guard ran; re-run.".format(ref))
        raise Refused()

    text = _hook_message(git_dir, message, tree)
    rc, sign = _ask(["git", "config", "--bool", "commit.gpgSign"], answers=(0, 1))
    argv = ["git", "commit-tree", tree, "-p", pinned]
    if rc == 0 and sign == "true":
        argv.append("-S")
    path = _squash_message_file(git_dir)
    _write_git_file(path, text)
    try:
        res = _interactive(argv + ["-F", path])
    finally:
        _unlink(path)
    squashed = res.out.decode("ascii", "replace").strip()
    if res.timed_out or res.rc != 0 or not squashed:
        err(
            "REFUSED: git commit-tree failed ({}); its output is above. Nothing was moved.".format(
                _outcome(res)
            )
        )
        raise Refused()

    record_built(git_dir, squashed, changed)
    now = _move_ref(ref, squashed, pre, "push_guard: squash onto origin/" + base)
    if now != squashed:
        err(
            "REFUSED: {} could not be moved from {} to the squash (it is now {}); "
            "it was left alone, and the squash commit {} is unreferenced.".format(
                ref, pre[:12], now[:12], squashed[:12]
            )
        )
        raise Refused()
    rc, still = _ask(["git", "symbolic-ref", "--quiet", "HEAD"], answers=(0, 1))
    if rc != 0 or still != ref:
        err(
            "WARNING: HEAD moved to {} during the squash; your branch {} was "
            "updated — check it out.".format(still or "a detached commit", ref)
        )
    print("before squash:   " + pre[:12])
    print("HEAD:            " + squashed[:12])
    return squashed


def _read_message(path):
    """The message bytes (a UTF-8 BOM dropped), or raises Refused naming the file and the fix."""
    remedy = "Write the message (subject line first) to {} and re-run.".format(path)
    try:
        with open(path, "rb") as handle:
            message = handle.read()
    except OSError as exc:
        err("REFUSED: cannot read the squash message ({}). {}".format(exc, remedy))
        raise Refused()
    if message.startswith(b"\xef\xbb\xbf"):
        message = message[3:]
    if not message.strip():
        err("REFUSED: the squash message {} is empty. {}".format(path, remedy))
        raise Refused()
    return message
