"""Start this process's own interpreter on a pinned Python file, and stop its tree (level 87).

:func:`spawn_python` is for an app backend that drives a long run with a Python program
of its own: it writes the program to a private folder, hashes what it wrote, and starts
it with this interpreter, streaming the child's output itself. The start goes through
``kiro_crew.sandbox.create_subprocess_limited`` under the ``tool`` or ``build``
resource-limit profile, as :func:`~kiro_crew.apps.backend_sdk.limited_spawn.spawn_limited`
does, and the ``Process`` it returns is one ``kill_and_reap(proc, tree=True)`` takes.

**Only this interpreter, only the pinned bytes at the start.** The argv is fixed but for
the caller's three values: ``sys.executable``, ``-I``, ``-c`` and :data:`_BOOTSTRAP`, then
the file made absolute in this process, its SHA-256 and the arguments. The bootstrap reads
the file once, hashes and compiles that same buffer, and on a mismatch writes one line to
stderr and exits with status 1 before any of it runs. Otherwise it sets ``sys.argv`` to
``[script, *args]``, registers a new module named ``__main__`` as
``sys.modules['__main__']``, with ``__file__`` the absolute file and ``__spec__``
``None``, and runs the bytes in that module, as ``python -I file.py`` runs a file: the
``if __name__ == "__main__":`` guard holds, a traceback names the file, and a top-level
function or class pickles, so ``multiprocessing`` works under every start method. A file
rewritten between the caller's hash and the start does not start, and ``-I`` keeps the
working directory, the file's folder, the user site and every ``PYTHON*`` variable out of
the child's imports. Everything after ``-c <code>`` is ``sys.argv``, so no argument is read
as an option.

**What the hash covers.** The hash covers the bytes the child starts from. A file the
program reads later is read from disk, as its imports are: its own file, or a
``multiprocessing`` child under spawn or forkserver that re-runs it.

**At the calling process's own confinement.** The child is not prepared through the
sandbox chokepoint and no plan is issued for it: it is this process's own interpreter,
running where this process runs. In a spawned app backend that is the backend's own
confinement (the sandbox, the cgroup scope and the resource profile the gateway starts the
backend under, which a child inherits); in any other process it is that process's own.
The shim only lowers a limit, never raises one above this process's; no descriptor,
executable, interpreter flag or creation flag is offered; and what runs is code the caller
could run with ``exec`` in its own process. No ``src/kiro_crew`` module calls it.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from collections.abc import Sequence

from kiro_crew import platform_compat, sandbox
from kiro_crew.apps.backend_sdk import limited_spawn, spawn

#: The child's whole program: read the file once, check its SHA-256, run those bytes in
#: the module registered as ``sys.modules['__main__']``. A module literal; nothing is ever
#: interpolated into it. ``__spec__`` is ``None``, as under ``python file.py``, so a
#: ``multiprocessing`` child under spawn or forkserver runs the file again by its path and
#: finds the program's functions; a spec named ``__main__`` would leave that child its own
#: empty ``__main__``, where they cannot be unpickled.
_BOOTSTRAP = (
    "import hashlib, sys, types\n"
    "path, digest = sys.argv[1], sys.argv[2]\n"
    "with open(path, 'rb') as fh:\n"
    "    raw = fh.read()\n"
    "if hashlib.sha256(raw).hexdigest() != digest:\n"
    "    sys.stderr.write('spawn_python: ' + path + ' does not match its sha256; '\n"
    "                     'nothing of it ran\\n')\n"
    "    sys.stderr.flush()\n"
    "    raise SystemExit(1)\n"
    "code = compile(raw, path, 'exec')\n"
    "main = types.ModuleType('__main__')\n"
    "main.__file__ = path\n"
    "main.__spec__ = None\n"
    "sys.modules['__main__'] = main\n"
    "sys.argv = [path] + sys.argv[3:]\n"
    "exec(code, main.__dict__)\n"
)

#: A SHA-256 as ``hashlib``'s ``hexdigest()`` writes it, the only spelling the bootstrap
#: compares equal.
_SHA256 = re.compile(r"[0-9a-f]{64}")

_PIPE = asyncio.subprocess.PIPE
_DEVNULL = asyncio.subprocess.DEVNULL
_STDOUT = asyncio.subprocess.STDOUT


def _checked_script(script: object) -> str:
    """*script* as an absolute path, resolved against this process's working directory."""
    if not isinstance(script, (str, os.PathLike)):
        raise TypeError(f"script must be a str or a path, not {type(script).__name__}")
    path = os.fspath(script)
    if not isinstance(path, str):
        raise TypeError("script must be a str or os.PathLike[str] path")
    if not path or "\x00" in path:
        raise ValueError("script must be a non-empty path with no NUL")
    return os.path.abspath(path)


def _checked_args(args: object) -> list[str]:
    if isinstance(args, (str, bytes)) or not isinstance(args, (list, tuple)):
        raise TypeError("args must be a list or tuple of str")
    if not all(type(arg) is str for arg in args):
        raise TypeError("every entry of args must be a str")
    if any("\x00" in arg for arg in args):
        raise ValueError("an entry of args may not hold NUL")
    return list(args)


def _checked_sha256(sha256: object) -> str:
    if type(sha256) is not str:
        raise TypeError(f"sha256 must be a str, not {type(sha256).__name__}")
    digest = str(sha256)
    if not _SHA256.fullmatch(digest):
        raise ValueError("sha256 must be 64 lowercase hexadecimal digits, as hexdigest() writes it")
    return digest


def _child_env(env: object) -> dict[str, str]:
    """A copy of *env*, or ``minimal_env()`` when it is ``None``."""
    if env is None:
        return spawn.minimal_env()
    # The long-lived child's own check, so both starts accept the same environments.
    # Imported here: its module loads the long-lived child host, which this start does
    # not use.
    from kiro_crew.apps.backend_sdk.children import _checked_env

    return dict(_checked_env(env) or {})


async def spawn_python(
    script: str | os.PathLike[str],
    args: Sequence[str],
    *,
    sha256: str,
    env: dict[str, str] | None = None,
    profile: str = sandbox.RLIMIT_PROFILE_TOOL,
    stdin: int | None = _DEVNULL,
    stdout: int | None = None,
    stderr: int | None = None,
    cwd: str | os.PathLike[str] | None = None,
    start_new_session: bool = True,
) -> asyncio.subprocess.Process:
    """Start this interpreter on *script* with *args*, only if its SHA-256 is *sha256*.

    *script* is a ``str`` or a path, made absolute against this process's working
    directory before anything starts, so *cwd* never changes which file is named.
    *args* is a list or tuple of ``str``, the rest of the child's ``sys.argv``. *sha256*
    is 64 lowercase hexadecimal digits, as ``hexdigest()`` writes them: the child reads
    the file once and runs it only when those bytes hash to it, and otherwise exits with
    status 1 and one line on stderr, none of the file run. *env* is a dict of ``str`` to
    ``str``, checked as ``start_sandboxed_child`` checks it, or ``None`` for
    ``minimal_env()``, never this process's whole environment. *profile*, *stdin*,
    *stdout*, *stderr*, *cwd* and *start_new_session* are checked and forwarded as
    :func:`~kiro_crew.apps.backend_sdk.limited_spawn.spawn_limited` forwards them. Every
    argument is checked before anything starts, and nothing starts on any refusal.

    The child runs at the calling process's own confinement: in a spawned app backend,
    the backend's; in any other process, that process's own. No ``src/kiro_crew`` module
    calls it. The child is registered with its start id, so
    ``kill_and_reap(proc, tree=True)`` takes the returned ``Process``.
    """
    checked_script = _checked_script(script)
    checked_args = _checked_args(args)
    checked_sha256 = _checked_sha256(sha256)
    checked_env = _child_env(env)
    checked_profile = limited_spawn._checked_profile(profile)
    checked_stdin = limited_spawn._checked_stdio("stdin", stdin, (_DEVNULL, _PIPE, None))
    checked_stdout = limited_spawn._checked_stdio("stdout", stdout, (None, _PIPE, _DEVNULL))
    checked_stderr = limited_spawn._checked_stdio(
        "stderr", stderr, (None, _PIPE, _DEVNULL, _STDOUT)
    )
    checked_cwd = limited_spawn._checked_cwd(cwd)
    if type(start_new_session) is not bool:
        raise TypeError("start_new_session must be a bool")
    if not sys.executable:
        raise RuntimeError("this process has no interpreter path to start")
    proc = await sandbox.create_subprocess_limited(
        sys.executable,
        "-I",
        "-c",
        _BOOTSTRAP,
        checked_script,
        checked_sha256,
        *checked_args,
        profile=checked_profile,
        env=checked_env,
        stdin=checked_stdin,
        stdout=checked_stdout,
        stderr=checked_stderr,
        cwd=checked_cwd,
        start_new_session=start_new_session and platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP if start_new_session else 0,
    )
    limited_spawn._record_spawned(proc)
    return proc


__all__ = ["spawn_python"]
