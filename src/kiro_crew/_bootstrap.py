"""Console-script entry that self-heals a stale editable install.

``kirocrew`` is often run from a git checkout (``pip install -e .``). A plain
``git pull`` never re-runs dependency resolution, so a commit that adds a
runtime dependency leaves every subsequent CLI invocation dying at import
time with a raw ``ModuleNotFoundError`` traceback — for a state the tool can
repair itself. Release installs are unaffected (pip resolves
``install_requires`` at install time) and ``kirocrew update`` already re-runs
``pip install -e .``; this closes the git-pull gap.

This module is the console-script entry point
(``kirocrew = kiro_crew._bootstrap:main``). It imports the real CLI and, on
``ModuleNotFoundError`` from a source checkout, installs the checkout's
declared dependencies once and retries the import in-process. A failed import
is side-effect-free (Python evicts the failing module from ``sys.modules``),
so the retry needs no re-exec — which also sidesteps the POSIX/Windows
``execv`` divergence. HOW the install runs is
:func:`kiro_crew.dep_sync.sync_or_reinstall`'s decision: an editable
reinstall where pip can replace the console script, and a dependency-only
install where it cannot — which on Windows is always, since this process was
launched through the very ``kirocrew.exe`` a reinstall would have to rewrite.
That is why the heal now runs there instead of printing a manual one-liner: a
dependency install never touches that wrapper, and a missing dependency is
precisely what brought us here.

Everything imported here MUST be stdlib: this module runs BEFORE the
package's dependencies are known to exist. ``kiro_crew.dep_sync`` is the one
package import it makes, and counts as stdlib for this purpose because it is
required to stay stdlib-only — it imports nothing else, so it cannot raise the
very error being healed, and a test asserts that. Output MUST stay
ASCII-only — it prints before ``platform_compat.ensure_utf8_console()`` has
run, so non-ASCII would UnicodeEncodeError on Windows cp1252 pipes.
"""

from __future__ import annotations

import builtins
import codecs
import contextlib
import errno
import gc
import importlib
import io
import os
import select
import subprocess
import sys
from pathlib import Path
from typing import Callable, NoReturn, TextIO, TypeVar

# Module scope, not function-local: these are the only package imports this file
# can safely make at import time. dep_sync, desktop_stdio, pythonpath_anchor and
# stdlib_shadow import the standard library only (each asserted by a test) and
# `version_line` needs nothing beyond the package itself (`kiro_crew.__init__` imports only the standard library), so
# none can raise the ModuleNotFoundError this file exists to heal.
from kiro_crew import dep_sync, version_line
from kiro_crew.desktop_stdio import redirect_desktop_stdio
from kiro_crew.inherited_signal_ignores import kept_across_exec, release_inherited_ignores
from kiro_crew.pythonpath_anchor import anchor_pythonpath
from kiro_crew.stdlib_shadow import refuse_if_stdlib_shadowed

_PIP_TIMEOUT_SECS = 300
_CMDLINE = "/proc/self/cmdline"
_T = TypeVar("_T")


def _import_cli() -> Callable[[], None]:
    """Import what runs this command line (separated so tests can stub the failure).

    A plain gateway start comes from its own module, without the other commands.
    """
    if sys.argv[1:2] == ["gateway"]:
        from kiro_crew.gateway_entry import slim_gateway

        gateway = slim_gateway(sys.argv[1:])
        if gateway is not None:
            return gateway
    from kiro_crew.cli import main as cli_main

    return cli_main


def _source_checkout_root() -> Path | None:
    """Repo root when running from an editable/source install, else ``None``.

    An editable install resolves ``kiro_crew`` inside ``<repo>/src/``; a wheel
    install resolves it inside ``site-packages``. Only the former has our
    ``setup.cfg`` two levels up.
    """
    root = Path(__file__).resolve().parents[2]
    if (root / "setup.cfg").is_file() and (root / "src" / "kiro_crew").is_dir():
        return root
    return None


def _self_heal(missing: str) -> bool:
    """Bring this venv up to the checkout's declared dependencies. ``True`` on success.

    The repo path is derived from this module's own ``__file__`` -- never user or
    agent input -- and the argv is built by :mod:`kiro_crew.dep_sync`, which picks
    the editable reinstall where it can run and a dependency-only install where it
    cannot. Windows is the case where it cannot: pip cannot replace the running
    ``kirocrew.exe`` this very process was launched through, and a reinstall that
    dies on it has already deleted the editable ``.pth``. Installing only the
    declared requirements never touches that wrapper, which is why the heal can run
    there at all -- it is exactly the missing dependency that brought us here.
    """
    root = _source_checkout_root()
    if root is None:
        return False
    print(
        f"kirocrew: missing dependency {missing!r} - your checkout added "
        "dependencies since the last install. Installing the declared "
        "requirements to catch up...",
        file=sys.stderr,
    )

    def _emit(message: str, error: bool) -> None:
        # This module's output must stay ASCII (see the module docstring): it
        # prints before ensure_utf8_console(), and these messages carry pip's
        # output and filesystem paths, neither of which is ASCII by nature.
        print(message.encode("ascii", "replace").decode("ascii"), file=sys.stderr)

    try:
        rc = dep_sync.sync_or_reinstall(
            root, Path(sys.executable), _emit, timeout=_PIP_TIMEOUT_SECS
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return rc == 0


def reexec_in_utf8_mode() -> None:
    """Restart this interpreter in Python UTF-8 mode under a legacy POSIX locale.

    CPython decodes argv, file names and the environment with the locale codec
    it saw at startup, so the ``PYTHONUTF8=1`` that ``ensure_utf8_console()``
    sets reaches only children and exec successors. A restart already runs in
    UTF-8 mode (``reexec_python_module``); this gives the first lifetime the
    same mode. ``C``, ``POSIX`` and unset locales already get UTF-8 mode from
    CPython (PEP 540) and macOS file names are always UTF-8, so only a named
    non-UTF-8 codeset on another POSIX system (Linux in practice) takes the
    exec, which keeps the PID. Windows never takes it (see the ``execv``
    divergence above). A stdio MCP server (``mcp-<name>``) never takes it: the
    package import may already have answered its first requests on stdin
    (``kiro_crew.mcp_relay_first``), and its gateway starts it with
    ``PYTHONUTF8=1``. ``PYTHONUTF8=1`` already in
    the environment ends it, so it cannot loop. An explicit ``-X utf8=0`` or
    ``PYTHONUTF8=0`` is overridden; a restart already overrides
    ``PYTHONUTF8=0``. Prints nothing; a failed exec, or an argv this codec
    cannot hand back, leaves this process running as it was started.
    """
    if os.name == "nt" or sys.flags.utf8_mode or getattr(sys, "frozen", False):
        return
    if not sys.executable or sys.argv[1:2] and sys.argv[1].startswith("mcp-"):
        return
    if codecs.lookup(sys.getfilesystemencoding()).name == "utf-8":
        return
    if os.environ.get("PYTHONUTF8") == "1":
        return
    os.environ["PYTHONUTF8"] = "1"
    try:
        argv = [os.fsencode(sys.executable), b"-X", b"utf8", *_argv_bytes()]
        with kept_across_exec():
            os.execv(sys.executable, argv)
    except (OSError, UnicodeError):
        return


def _argv_bytes() -> list[bytes]:
    """This process's arguments after the interpreter, as the bytes it was given.

    Read from ``/proc/self/cmdline``, not ``sys.orig_argv``: under a codec such
    as EUC-JP some byte sequences decode to text that does not encode back. A
    read that does not give one entry per ``sys.orig_argv`` argument is not
    used. Raises ``UnicodeError`` when the fallback cannot encode an argument.
    """
    expected = len(sys.orig_argv) - 1
    try:
        with open(_CMDLINE, "rb") as cmdline:
            raw = cmdline.read()
    except OSError:
        raw = b""
    if raw.endswith(b"\0"):
        args = raw[:-1].split(b"\0")[1:]
        if len(args) == expected:
            return args
    return [os.fsencode(arg) for arg in sys.orig_argv[1:]]


def prepare_gateway_imports() -> None:
    """Make this process's imports the gateway's: from the boot image, with no cyclic GC.

    The gateway's import graph is about 150,000 objects that all survive, and the cyclic
    collector spends 0.2 s of a start in gen-2 passes over them. The start turns GC back
    on, after freezing that heap, once the saved chats are back
    (slack/gateway_runtime/saved_chats_barrier.py). The boot image also drops docstrings,
    which the gateway never reads (kiro_crew.docstring_drop).
    """
    gc.disable()
    from kiro_crew.boot_image import install

    install()


def main() -> None:
    """Import the real CLI, self-healing a stale editable install once."""
    # Before anything below can spawn (the self-heal runs pip): a SIGTERM
    # ignore this process inherited must not reach its children.
    release_inherited_ignores()
    # Before anything reads argv or the environment: under a legacy locale the
    # process restarts itself in UTF-8 mode here.
    reexec_in_utf8_mode()
    # Before anything changes directory or spawns: a child started elsewhere must
    # find what a relative PYTHONPATH named here.
    anchor_pythonpath()
    # Windows desktop: aim stdout/stderr at the shell's launch log before
    # anything below prints or raises (no-op otherwise).
    redirect_desktop_stdio()
    # A stdlib name resolving from the launch directory, PYTHONPATH or a
    # site-packages tree is refused here, before `--version` and before the
    # CLI import: nothing that loads it can be trusted to fail in a readable way.
    refuse_if_stdlib_shadowed()
    if sys.argv[1:2] == ["gateway"]:
        prepare_gateway_imports()
    # Fast-path for bare `--version`: skip importing `kiro_crew.cli` (~250ms
    # of module-scope imports `--version` never uses) on the console-script
    # path. Mirrored by the `__main__` guard for `python -m`; only the bare
    # form fast-paths so `artifact show --version N` keeps its argparse
    # semantics.
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        run_cli(lambda: print(version_line()))
        return
    # The stdio MCP servers the gateway launches skip the full CLI import
    # (kiro_crew.mcp_entry; its module scope is stdlib-only). slim_server
    # returns None for any other argv, which then takes the CLI path below.
    # It does every import before the server reads stdin, so a missing
    # dependency heals and retries here exactly as the CLI import does.
    from kiro_crew.mcp_entry import slim_server

    server = _load_healing(lambda: slim_server(sys.argv[1:]))
    if server is not None:
        server()
        return
    # The CLI import below reads KIROCREW_PORT with int(); imported late, as slim starts need none.
    from kiro_crew.port_env import refuse_unusable_port

    run_cli(refuse_unusable_port)
    cli_main = _load_healing(_import_cli)
    run_cli(cli_main)


def run_cli(cli_main: Callable[[], None]) -> None:
    """Run *cli_main*; a write to a stream whose reader has gone ends it quietly with status 141."""
    if sys.stdout is None:
        if sys.platform == "win32":  # pythonw: no stdout, so no reader to leave
            cli_main()
        else:
            _run_with_stdout_closed(cli_main)
        return
    try:
        try:
            cli_main()
        except SystemExit:
            sys.stdout.flush()
            _spare_exit_a_gone_stderr()
            raise
        sys.stdout.flush()
        _spare_exit_a_gone_stderr()
    except OSError as exc:
        if not _reader_gone(exc):
            raise
        if not _reader_left(sys.stdout):
            if not _spare_exit_a_gone_stderr():
                raise
            raise SystemExit(141) from None
        # The Python docs' SIGPIPE recipe, no signal handler: stdout's buffer drains to os.devnull.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        try:
            if isinstance(exc.__context__, SystemExit) and isinstance(exc.__context__.code, str):
                print(exc.__context__.code, file=sys.stderr)  # as the exit would have shown it
            if sys.stderr is not None:
                sys.stderr.flush()
        except OSError as err:
            if _reader_gone(err):  # its reader may have left too (2>&1)
                _spare_exit_a_gone_stderr()
        os.close(devnull)
        raise SystemExit(141) from None  # 128 + SIGPIPE (a literal: Windows has no signal.SIGPIPE)


class _ClosedStdout(io.TextIOBase):
    """Stands in for a stdout closed before the start, and notes whether anything was printed."""

    lost = False

    @property
    def buffer(self) -> _ClosedStdout:
        return self  # bytes are lost just as text is

    def write(self, data: str | bytes) -> int:
        self.lost = self.lost or bool(data)
        return len(data)


def _refuse_to_ask(prompt: object = "") -> NoReturn:
    """``input`` while stdout is closed: nobody saw the question, so no answer is read."""
    raise SystemExit("kirocrew: stdout is closed, so the question cannot be shown")


def _run_with_stdout_closed(cli_main: Callable[[], None]) -> None:
    """Run *cli_main* under ``>&-``: a success that lost its output ends with status 1."""
    stdout = _ClosedStdout()
    sys.stdout = stdout
    ask = builtins.input
    builtins.input = _refuse_to_ask
    try:
        run_cli(cli_main)
    except SystemExit as exc:
        if not stdout.lost or exc.code not in (None, 0):
            raise
    finally:
        sys.stdout = None  # type: ignore[assignment]  # as CPython set it
        builtins.input = ask
    if stdout.lost:
        raise SystemExit("kirocrew: stdout is closed, so the output was lost")


def _spare_exit_a_gone_stderr() -> bool:
    """Point stderr at os.devnull if its reader left, and say if so.

    CPython flushes stderr as it exits, and replaces the exit status with 120 when that fails."""
    if not _reader_left(sys.stderr):
        return False
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, sys.stderr.fileno())
    os.close(devnull)
    return True


def _reader_gone(exc: OSError) -> bool:
    # Windows reports a write to a pipe its reader closed as EINVAL, naming no file.
    return isinstance(exc, BrokenPipeError) or (
        sys.platform == "win32" and exc.errno == errno.EINVAL and exc.filename is None
    )


def _reader_left(stream: TextIO) -> bool:
    # A write to another pipe breaks alike, so ask the stream: its flush hands a reader still there
    # what is buffered, and fails too if it left, else poll() tells. Windows' EINVAL is a catch-all,
    # so there a no-byte write tells (a reader still there may take it as the end; we are ending).
    try:
        if sys.platform == "win32":
            import msvcrt

            import _winapi

            with contextlib.suppress(OSError):
                stream.flush()
                if stream is not sys.stdout:  # stderr: delivered, or nothing left to fail at exit
                    return False
            _winapi.WriteFile(msvcrt.get_osfhandle(stream.fileno()), b"")
            return False
        stream.flush()
        poller = select.poll()
        poller.register(stream, select.POLLOUT)
    except (AttributeError, OSError, TypeError, ValueError) as exc:  # the stream has no fd
        return isinstance(exc, OSError) and _reader_gone(exc)
    return any(ev & (select.POLLERR | select.POLLHUP) for _, ev in poller.poll(0))


def _load_healing(load: Callable[[], _T]) -> _T:
    """Run *load*; on a missing dependency heal the install once and retry."""
    try:
        return load()
    except ModuleNotFoundError as exc:
        if not _self_heal(exc.name or str(exc)):
            # A heal that ran printed dep-sync's own lines first, and a refusal or
            # the held-script timeout among them names the step that fits its case:
            # a venv rebuild for a Python floor, a stop before the reinstall while
            # the console script is held. This line defers to such a step, and
            # names the reinstall only for a failure that names none.
            print(
                f"kirocrew: cannot start - {exc}.\n"
                "Your installed dependencies are older than your checkout. "
                "Fix with the step a dep-sync line above names; with none named, "
                "stop the gateway and run: pip install -e <path to your Kiro Crew checkout>",
                file=sys.stderr,
            )
            raise SystemExit(1) from exc
        # Import-system finder caches are per-directory-mtime; a package
        # installed after interpreter start can stay invisible on
        # coarse-mtime filesystems without an explicit invalidation.
        importlib.invalidate_caches()
        try:
            loaded = load()
        except ModuleNotFoundError as exc2:  # heal ran but did not cover it
            print(
                f"kirocrew: still failing after reinstall - {exc2}. "
                "Check `pip install -e .` output for errors.",
                file=sys.stderr,
            )
            raise SystemExit(1) from exc2
        print("kirocrew: dependencies restored.", file=sys.stderr)
        return loaded
