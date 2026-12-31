"""``subprocess.run`` whose timeout also returns the call on Windows, or ends the tree.

On a timeout CPython's Windows ``subprocess.run`` kills only the direct child and
then reads its pipes with no bound. A process that child started (the real
``git.exe`` behind Git for Windows' ``cmd\\git.exe``, a ``.cmd`` shim's child, a
process pytest or a generator started) still holds the pipes, so the call waits
until it exits and it keeps running. :func:`run` instead ends the
whole tree with ``taskkill /T /F`` by absolute path, collects what was written
within :data:`DRAIN_SECS`, and raises the same ``TimeoutExpired``.

The prepare-pr scripts cannot import ``kiro_crew``, so this is their copy of
``platform_compat_kill.run_killing_tree_on_timeout``'s Windows arm. On POSIX,
with no timeout, with no pipe, or when ``subprocess.run`` is a test's stand-in,
it IS ``subprocess.run``: the POSIX timeout arm never reads the pipes.

A caller that runs long commands side by side passes ``tree=True``: then the whole tree
ends on POSIX too, and :func:`end_all` ends every such call from another thread.
"""

import os
import subprocess
import sys

IS_WINDOWS = sys.platform == "win32"
# How long the pipes are read once the tree was killed.
DRAIN_SECS = 5.0
_STDLIB_RUN = subprocess.run
# The ``tree=True`` calls that are running, and whether end_all() was called.
_live: set[subprocess.Popen] = set()
_ended = False
# Literals, never a path built from the environment: a bare name is searched in
# the current directory first on Windows, and that directory is the checkout.
_TASKKILL_CANDIDATES = (
    "C:\\Windows\\System32\\taskkill.exe",
    "C:\\Windows\\Sysnative\\taskkill.exe",
    "C:\\WINNT\\System32\\taskkill.exe",
)


def system_dir():
    """The Windows system directory, from ``GetSystemDirectoryW``; None elsewhere."""
    try:
        # Deferred: only this Windows lookup needs it, and a minimal Python can lack it.
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        size = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)  # type: ignore[attr-defined]
    except (AttributeError, ImportError, OSError):
        return None
    return buf.value if 0 < size < 260 else None


def taskkill():
    """taskkill.exe by absolute path, or None."""
    found = system_dir()
    candidates = ((os.path.join(found, "taskkill.exe"),) if found else ()) + _TASKKILL_CANDIDATES
    return next((c for c in candidates if os.path.isfile(c)), None)


def _descendants(pid):
    """The processes ``pid`` started, and theirs, from ``ps``; [] without one."""
    try:
        listing = _STDLIB_RUN(
            ["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=DRAIN_SECS
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    children: dict[int, list[int]] = {}
    for line in listing.splitlines():
        child, parent = (int(word) for word in line.split())
        children.setdefault(parent, []).append(child)
    found, todo = [], [pid]
    while todo:
        below = children.get(todo.pop(), [])
        found += below
        todo += below
    return found


def _kill_posix_tree(proc):
    # Not a process group: a caller that kills this script's own group must still reach
    # every child.
    below = _descendants(proc.pid)
    proc.kill()
    if below:
        try:
            # Its exit code only says that one of them had ended already.
            argv = ["kill", "-KILL", *map(str, below)]
            _STDLIB_RUN(argv, capture_output=True, timeout=DRAIN_SECS)
        except (OSError, subprocess.SubprocessError):
            pass


def end_all():
    """End every running ``tree=True`` call, and let no other one start."""
    global _ended
    _ended = True
    for proc in list(_live):
        kill_tree(proc)


def kill_tree(proc):
    """End ``proc`` and what it started; the direct kill when taskkill fails."""
    if not IS_WINDOWS:
        _kill_posix_tree(proc)
        return
    taskkill_exe = taskkill()
    if taskkill_exe is not None:
        try:
            done = _STDLIB_RUN(
                [taskkill_exe, "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=DRAIN_SECS,
            )
            if done.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run(args, tree=False, **kwargs):
    """``subprocess.run(args, **kwargs)``, bounded by its timeout on Windows too, and with
    ``tree`` ending everything the command started on every system."""
    timeout = kwargs.get("timeout")
    capture = kwargs.get("capture_output", False)
    piped = capture or subprocess.PIPE in (kwargs.get("stdout"), kwargs.get("stderr"))
    plain = not (IS_WINDOWS or tree) or not piped or timeout is None
    if plain or subprocess.run is not _STDLIB_RUN:
        return subprocess.run(args, **kwargs)
    if tree and _ended:
        raise OSError("stopped")
    del kwargs["timeout"]
    stdin_input = kwargs.pop("input", None)
    check = kwargs.pop("check", False)
    if kwargs.pop("capture_output", False):
        if kwargs.get("stdout") is not None or kwargs.get("stderr") is not None:
            raise ValueError("stdout and stderr arguments may not be used with capture_output.")
        kwargs["stdout"] = kwargs["stderr"] = subprocess.PIPE
    if stdin_input is not None:
        kwargs["stdin"] = subprocess.PIPE
    proc = subprocess.Popen(args, **kwargs)
    if tree:
        _live.add(proc)
        if _ended:  # end_all() ran while this one was starting
            kill_tree(proc)
    try:
        stdout, stderr = proc.communicate(stdin_input, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        kill_tree(proc)
        try:
            exc.stdout, exc.stderr = proc.communicate(timeout=DRAIN_SECS)
        except subprocess.TimeoutExpired:
            # Something outside the tree still holds a pipe; its reader thread
            # closes it when the read ends.
            pass
        proc.poll()
        raise
    except BaseException:
        # Any other interruption (a Ctrl-C) ends the whole tree too, or a
        # grandchild keeps running.
        kill_tree(proc)
        raise
    finally:
        _live.discard(proc)
    retcode = proc.wait()
    if check and retcode:
        raise subprocess.CalledProcessError(retcode, proc.args, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(proc.args, retcode, stdout, stderr)
