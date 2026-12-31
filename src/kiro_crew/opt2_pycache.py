"""The opt-2 bytecode the chat MCP servers load, kept inside the installed package.

The 7 chat MCP servers run as ``<python> -s -OO -X no_debug_ranges -X
pycache_prefix=<cache> -P -m kiro_crew mcp-<x>``
(``agent_parts.kirocrew_launcher._kirocrew_mcp_invocation``) once the cache is complete
(:func:`ready_cache_dir`). ``-OO`` drops docstrings and asserts, about 31 MB per chat.
It needs ``.opt-2.pyc`` files, which no install ships; with none, every start would
compile each module it imports from source (seconds more for the first call, less than half the saving), so until the cache is complete
the servers keep the plain console-script launch. With ``pycache_prefix`` set, Python
reads and writes bytecode ONLY under that directory, never in a ``__pycache__``
beside a source file.

A ``.opt-2.pyc`` in the prefix is code every later chat's servers run, so the prefix
sits inside the ``kiro_crew`` package directory itself: ``<package>/.pycache-opt2/
<version>-py<XY>``. Writing there takes exactly the rights that editing the installed
``kiro_crew`` sources takes. Every sandbox mode seals that directory read-only for a
packaged install (``sandbox_tiers.install_root_targets_for``: a Linux read-only bind,
a Seatbelt write and link deny), the same classification the listing relay trusts
(``mcp_listing_gateway._package_tree_is_sealed``). The rest of a venv is NOT sealed
(sandboxed provisioning installs into ``site-packages``), so no other spot in it would
do. :func:`cache_dir` is ``None``, and the servers keep their plain launch, when:

* the package is not sealed: an editable or source checkout, whose tree an agent may
  write (and whose sources it could edit anyway);
* the gateway cannot write the package directory (a root-owned install), so the cache
  could never be filled.

The gateway fills it, outside the sandbox, after it is ready (:func:`refresh`): once per
``<version>-py<XY>`` directory, in the background at low CPU and I/O priority, about
20 s on 8 cores and about 140 MB on disk. The compile (``opt2_fill.py``) never follows
a link, since ``site-packages`` is agent-writable and the cache is agent-readable. It
runs in its own process group, which a timeout, an error and the gateway's exit path
(:func:`stop_fill`) kill whole. A ``.complete`` file inside the directory, written
before the directory is renamed into place, records what it was compiled from; a
later start refills only when that differs. Other versions' directories are deleted.

The same fill then records the dataclass methods and patterns the servers' boot compiles,
into one more file there (:mod:`kiro_crew.helper_codegen`) the servers answer those
compiles from.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, MutableMapping
from pathlib import Path

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.background_compile import BackgroundCompile, log_tail

logger = logging.getLogger(__name__)

#: The directory inside the package that holds one cache per version.
LEAF = ".pycache-opt2"

#: The servers' ``-X`` option and the fill's environment variable for one compile mode:
#: code objects without column ranges. That is about 0.5 MB less per server; a traceback
#: keeps its line numbers and loses only the ``^^^`` carets under them. The fill takes
#: the variable because a ``spawn`` worker (macOS) inherits the environment, not ``-X``.
NO_DEBUG_RANGES = "no_debug_ranges"
_NO_DEBUG_RANGES_ENV = "PYTHONNODEBUGRANGES"

#: The compile script, run by path (it imports nothing from this package).
_FILL_SCRIPT = Path(__file__).with_name("opt2_fill.py")

#: Upper bound on one fill; a normal one takes about 20 s.
_FILL_TIMEOUT_SECS = 240

#: The recorder of the servers' dataclass methods and patterns, and its bound; it takes
#: about 2 s.
_CODEGEN_MODULE = "kiro_crew.helper_codegen_record"
_CODEGEN_TIMEOUT_SECS = 60

_STAGING = ".fill-"
_COMPLETE = ".complete"

#: The compile's child, one at a time.
_compile = BackgroundCompile("opt-2 bytecode fill")

#: This process's launch decision (:func:`ready_cache_dir`), made once.
_UNDECIDED = object()
_ready: object = _UNDECIDED


def _package_dir() -> str:
    from kiro_crew import sandbox_tiers  # noqa: PLC0415  package init imports the launcher

    return sandbox_tiers._gateway_package_dir()


def cache_dir() -> Path | None:
    """Where this install's cache lives, or ``None`` when it may not have one (above)."""
    from kiro_crew import __version__  # noqa: PLC0415  package init imports the launcher
    from kiro_crew import sandbox_tiers  # noqa: PLC0415  same

    package = _package_dir()
    try:
        sealed = bool(sandbox_tiers.install_root_targets_for(package))
    except Exception:  # noqa: BLE001 - a classification that cannot be had is "not sealed"
        sealed = False
    if not sealed or not os.access(package, os.W_OK):
        return None
    version = re.sub(r"[^A-Za-z0-9._-]", "_", __version__)
    return Path(package) / LEAF / f"{version}-py{sys.version_info[0]}{sys.version_info[1]}"


def ready_cache_dir() -> Path | None:
    """:func:`cache_dir` when its fill completed, else ``None``.

    Decided once per process, so every spec this gateway writes and every
    first-party comparison it makes agree on one launch form.
    shortcut: a cache that completes while the gateway runs is first used after its
    next start; switch the live specs over if that wait ever matters.
    """
    global _ready
    if _ready is _UNDECIDED:
        target = cache_dir()
        _ready = target if target is not None and (target / _COMPLETE).is_file() else None
    return _ready  # type: ignore[return-value]


#: Carries the gateway's launch decision to the MCP gateway daemon it spawns, so both
#: build the same argv for a chat server (the daemon checks a spawn against it).
LAUNCH_ENV = "KIROCREW_OPT2_LAUNCH"


def launch_decision() -> str:
    """This process's decision as text: the cache path, or ``""`` for the plain launch."""
    ready = ready_cache_dir()
    return "" if ready is None else str(ready)


def hand_launch_decision(env: MutableMapping[str, str]) -> None:
    """Set :data:`LAUNCH_ENV` in *env* to this process's decision."""
    env[LAUNCH_ENV] = launch_decision()


def launch_drifted(pong: Mapping[str, object]) -> bool:
    """Whether a running gatewayd (its ping reply) expects the other launch form.

    The manager then replaces it instead of adopting it: the opt-2 cache completed
    between two gateway runs, and the old daemon's spawn check would refuse every
    chat server the new specs start. A daemon that predates the field always
    expects the plain launch.
    """
    return pong.get("opt2_launch", "") != launch_decision()


def adopt_launch_decision(value: str | None) -> None:
    """gatewayd start: take the gateway's decision instead of making its own.

    A value is honored only when it names this install's own :func:`cache_dir`, so
    the variable can switch the cache off but never point it anywhere else. With no
    value (a daemon the gateway did not start), the daemon decides for itself.
    """
    global _ready
    if value is None:
        return
    target = cache_dir()
    _ready = target if value and target is not None and value == str(target) else None


def refresh(python: str) -> None:
    """Fill :func:`cache_dir` with *python* unless it is already complete; drop the rest.

    Gateway only, past readiness, on a worker thread: blocks for the fill, at most
    :data:`_FILL_TIMEOUT_SECS`. Never raises.
    """
    target = cache_dir()
    if target is None:
        return
    root = target.parent
    try:
        root.mkdir(mode=0o755, exist_ok=True)
        if root.is_symlink() or not root.is_dir():
            logger.warning("opt-2 bytecode: %s is not a directory; servers run uncached", root)
            return
        _delete_other_entries(root, keep=target.name)
        fingerprint = _fingerprint(python, target)
        if _recorded(target) == fingerprint:
            return
        _fill(python, target, fingerprint)
    except (OSError, subprocess.SubprocessError):
        logger.warning("opt-2 bytecode fill failed; servers run uncached", exc_info=True)
    with contextlib.suppress(OSError):
        _delete_other_entries(root, keep=target.name)


def stop_fill() -> None:
    """Kill a running compile and refuse any later one (:meth:`BackgroundCompile.stop`)."""
    _compile.stop()


def _delete_other_entries(root: Path, keep: str) -> None:
    """Remove every entry of *root* but *keep*, never following a link out of it."""
    for entry in os.scandir(root):
        if entry.name == keep:
            continue
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.unlink(entry.path)


def _recorded(target: Path) -> str | None:
    try:
        return json.loads((target / _COMPLETE).read_text(encoding="utf-8")).get("fingerprint")
    except (OSError, ValueError, AttributeError):
        return None


def _fingerprint(python: str, target: Path) -> str:
    """What a cache is compiled from: the versions, the interpreter, the package
    tree's newest ``.py`` mtime and file count, and the compile mode."""
    package = _package_dir()
    newest, count = 0, 0
    for dirpath, dirs, files in os.walk(package):
        dirs[:] = [d for d in dirs if d != LEAF]
        for name in files:
            if name.endswith(".py"):
                with contextlib.suppress(OSError):
                    newest = max(newest, os.stat(os.path.join(dirpath, name)).st_mtime_ns)
                    count += 1
    try:
        interpreter = os.stat(python).st_mtime_ns
    except OSError:
        interpreter = 0
    return f"{target.name}|{python}|{interpreter}|{package}|{newest}|{count}|{NO_DEBUG_RANGES}"


def _fill(python: str, target: Path, fingerprint: str) -> None:
    root = target.parent
    staging = root / f"{_STAGING}{os.getpid()}"
    log = root / f"{_STAGING}{os.getpid()}.log"
    try:
        # Private before the compiler writes into it: under a loose umask (0002) its
        # bytecode is group-writable, and the recorder imports from it below.
        shutil.rmtree(staging, ignore_errors=True)  # a leftover from a reused pid
        staging.mkdir(mode=0o700)
        returncode = _compile.run(
            [python, "-s", "-P", str(_FILL_SCRIPT), _package_dir()],
            env={
                **os.environ,
                "PYTHONPYCACHEPREFIX": str(staging),
                _NO_DEBUG_RANGES_ENV: "1",
            },
            cwd=str(root),  # anything it leaves (a core file) is in the cache root
            log=log,
            timeout=_FILL_TIMEOUT_SECS,
        )
        if returncode != 0:
            # The script exits 0 even when a file does not compile, so this is a
            # timeout, a stop, a signal or a crash: record nothing; the next start
            # fills again.
            if not _compile.stopping:  # the gateway's own exit ended it
                logger.warning(
                    "opt-2 bytecode fill ended with %s; not recorded: %s",
                    "a timeout" if returncode is None else f"exit {returncode}",
                    log_tail(log),
                )
            return
        staging.mkdir(exist_ok=True)
        _record_codegen(python, staging, root)
        if _compile.stopping:  # the gateway's exit ended the recording: fill again next start
            return
        # Readable by the servers; only its owner may swap what they load (helper-codegen.bin).
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- a directory the servers must list, writable by its owner only
        os.chmod(staging, 0o755)
        (staging / _COMPLETE).write_text(json.dumps({"fingerprint": fingerprint}), encoding="utf-8")
        if target.exists():  # an outdated cache: swap it out
            rename_with_retry(target, root / f"{_STAGING}{os.getpid()}-old")
        rename_with_retry(staging, target)
        logger.info("opt-2 bytecode ready at %s (%s)", target, log_tail(log) or "nothing skipped")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        with contextlib.suppress(OSError):
            os.unlink(log)


def _record_codegen(python: str, staging: Path, root: Path) -> None:
    """Add the servers' compiled dataclass methods and patterns (:mod:`kiro_crew.helper_codegen`).

    Run with the servers' own flags, over the bytecode just compiled, which it never
    writes to: only the fill's own compile, which never reads through a link, adds
    bytecode. A recording that fails leaves no file: the servers then compile that
    text themselves, as before.
    """
    from kiro_crew import platform_compat  # noqa: PLC0415  the fill only
    from kiro_crew.helper_codegen import FILE_NAME  # noqa: PLC0415  same

    log = root / f"{_STAGING}{os.getpid()}-codegen.log"
    try:
        # The servers' own launch (``kirocrew_launcher``), so a user-site install
        # resolves the same package.
        argv = platform_compat.isolated_python_argv(
            "-B",  # it reads the bytecode just compiled, never adds to it
            "-OO",
            "-X",
            NO_DEBUG_RANGES,
            "-X",
            f"pycache_prefix={staging}",
            "-P",
            "-m",
            _CODEGEN_MODULE,
            str(staging / FILE_NAME),
            executable=python,
        )
        returncode = _compile.run(
            argv,
            env=dict(os.environ),
            cwd=str(root),
            log=log,
            timeout=_CODEGEN_TIMEOUT_SECS,
        )
        if returncode != 0 and not _compile.stopping:
            logger.warning("chat servers' codegen not recorded (%s): %s", returncode, log_tail(log))
    except (OSError, subprocess.SubprocessError):
        logger.warning("chat servers' codegen not recorded", exc_info=True)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(log)
        for leftover in staging.glob(f"{FILE_NAME}.*.tmp"):  # a recorder that died writing
            with contextlib.suppress(OSError):
                os.unlink(leftover)
