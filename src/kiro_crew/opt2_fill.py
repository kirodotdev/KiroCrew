"""The opt-2 compile ``opt2_pycache`` runs, as a standalone script (stdlib only).

usage: ``python -s -P opt2_fill.py <package dir>``, with ``PYTHONPYCACHEPREFIX``
naming the staging directory. The roots are this interpreter's stdlib and
site-packages (``sysconfig``) plus the given package directory.

It runs outside the sandbox, over trees a sandboxed agent may write
(``site-packages``), so it never follows a link:
* the walk does not descend into linked directories, and a linked file is skipped;
* each file is opened with ``O_NOFOLLOW``;
* the file opened must be the regular file its path's real path names, and that real
  path must lie inside the real path of the root it was found under.
Anything else is skipped and named on stderr, never read. A file that does not
compile is left uncached. The exit status is 0 unless the process is killed.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import importlib.util
import os
import stat
import sys
import sysconfig

# Test suites and GUI toolkits: no chat server imports them.
_SKIP_DIRS = frozenset(
    {"test", "tests", "idlelib", "tkinter", "turtledemo", "lib2to3", ".pycache-opt2", "__pycache__"}
)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
#: A FIFO planted under a ``.py`` name must not block the open waiting for a writer.
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _sources(root: str) -> list[str]:
    """Every ``.py`` under *root* that is not a link, reached without entering a link."""
    out = []
    for dirpath, dirs, files in os.walk(root):  # followlinks=False
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.endswith(".dist-info")]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                if os.path.islink(path):
                    print(f"opt2-fill: skipped link {path}", file=sys.stderr)
                    continue
                out.append(path)
    return out


def _read(path: str, real_root: str) -> tuple[bytes, os.stat_result] | str:
    """The bytes of *path* and its stat, or why it was skipped."""
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
    except OSError as exc:
        return f"{path}: {exc.strerror}"
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode):
            return f"{path}: not a regular file"
        real = os.path.realpath(path)
        if not _inside(real, real_root):
            return f"{path}: resolves outside {real_root}"
        try:
            rst = os.stat(real)
        except OSError as exc:
            return f"{path}: {exc.strerror}"
        if (rst.st_dev, rst.st_ino) != (st.st_dev, st.st_ino):
            return f"{path}: changed while it was opened"
        return stream.read(), st


def _compile(job: tuple[str, str]) -> str | None:
    """Compile one source into its opt-2 cache path; return a skip reason or ``None``."""
    path, real_root = job
    got = _read(path, real_root)
    if isinstance(got, str):
        return got
    source, st = got
    # One bad file never ends the fill: anything raised here (a syntax error, a
    # RecursionError or MemoryError from a pathological source, a write error)
    # leaves that file uncached and the rest of the fill goes on.
    try:
        code = compile(source, path, "exec", dont_inherit=True, optimize=2)
        from importlib import _bootstrap_external  # noqa: PLC0415  private, stable on 3.12

        data = _bootstrap_external._code_to_timestamp_pyc(  # type: ignore[attr-defined]
            code, int(st.st_mtime), st.st_size
        )
        target = importlib.util.cache_from_source(path, optimization=2)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        temp = f"{target}.{os.getpid()}.tmp"
        with open(temp, "wb") as out:
            out.write(data)
        os.replace(temp, target)  # rename-ok: a fresh temp in a staging dir only this fill uses
    except (SyntaxError, ValueError):
        return None  # does not compile: left uncached, as Python itself would
    except Exception as exc:  # noqa: BLE001 - see above
        return f"{path}: {type(exc).__name__}"
    return None


def main(extra_roots: list[str]) -> int:
    if not sys.pycache_prefix:
        print("opt2-fill: PYTHONPYCACHEPREFIX is not set", file=sys.stderr)
        return 2
    if hasattr(os, "nice"):
        os.nice(10)
    names = ("stdlib", "platstdlib", "purelib", "platlib")
    roots = [sysconfig.get_path(n) for n in names] + extra_roots
    found: dict[str, str] = {}
    for root in dict.fromkeys(r for r in roots if r and os.path.isdir(r)):
        real_root = os.path.realpath(root)
        for path in _sources(root):
            found.setdefault(path, real_root)
    jobs = list(found.items())
    workers = max(1, (os.cpu_count() or 2) // 2)
    pool: concurrent.futures.ProcessPoolExecutor | None = None
    try:
        pool = concurrent.futures.ProcessPoolExecutor(max_workers=workers)
    except OSError as exc:
        # On Linux its locks are files in /dev/shm, which can be read-only, full or missing.
        print(f"opt2-fill: no worker processes, compiling in this one: {exc}", file=sys.stderr)
    with pool or contextlib.nullcontext():
        results = pool.map(_compile, jobs, chunksize=64) if pool else map(_compile, jobs)
        for reason in results:
            if reason is not None:
                print(f"opt2-fill: skipped {reason}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
