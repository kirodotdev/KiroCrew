"""The crew-home directory that puts this install's ``kirocrew`` ahead of ``~/.local/bin``.

:func:`kiro_crew.env.augmented_path` lists :func:`own_kirocrew_dirs` first on
every agent PATH. The gateway refreshes the one entry inside it on every start
(``agent.refresh_own_kirocrew_link``) and the sandbox seals the directory
read-only (``sandbox_leaves``, ``sandbox_precreate``, ``security.paths_lists``).
The entry is a ``kirocrew`` symlink on POSIX, or a forwarder script where the
launcher cannot run through a link (:mod:`kiro_crew.env_own_kirocrew_posix`). On
Windows it is a ``kirocrew.exe``
console launcher (:func:`windows_exe`), so an agent's arguments reach Python
without cmd.exe parsing them, or the ``kirocrew.cmd`` forwarder
(:func:`windows_forwarder`) while a new launcher is proved off the start path,
and for good when none can be written or the one written does not run. A
``kirocrew.cmd`` an install that knows only the ``.cmd`` writes beside the
launcher is what the launcher runs (:data:`_BOOTSTRAP`). A ``kirocrew.exe.refused``
marker beside them records a launcher Windows would not start.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import subprocess
import sys
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config.paths import peek_data_home
from kiro_crew.platform_compat_files import _SHARING_VIOLATION_WINERRORS

logger = logging.getLogger(__name__)

#: The crew-home directory holding ONE entry, which runs the install this
#: gateway runs.
OWN_KIROCREW_DIR = "kirocrew-bin"

#: The entry's name on Windows when a console launcher can be written. This
#: install's gateway leaves it or :data:`WINDOWS_FORWARDER_NAME`, never both:
#: PATHEXT puts ``.exe`` ahead of ``.cmd``, so a stale ``.exe`` would win over a
#: new ``.cmd``. An install that knows only the ``.cmd`` still writes one beside
#: it, so the launcher runs a ``.cmd`` it finds there (:data:`_BOOTSTRAP`).
WINDOWS_EXE_NAME = "kirocrew.exe"

#: The fallback entry's name on Windows. PATH order outranks PATHEXT order across
#: directories, so this ``.cmd`` wins over a ``kirocrew.exe`` in any later entry.
WINDOWS_FORWARDER_NAME = "kirocrew.cmd"


def own_kirocrew_dirs(validate: Callable[[str], str | None]) -> list[str]:
    """The directory whose only entry is this install's ``kirocrew``, ahead of ``~/.local/bin``.

    An agent shelling out to ``kirocrew`` must reach its own gateway's CLI. A
    stale launcher in ``~/.local/bin`` would otherwise win, and an old CLI saves
    ``config.json`` with a schema lacking member identity, which bricks every
    crewmate. The interpreter dir cannot move forward instead: it also holds
    ``python``/``pip`` (see :func:`kiro_crew.env.augmented_path`).

    *validate* is ``env._validated_bin_dir``. Nothing is created here; a missing
    directory or a dangling link is skipped by every PATH lookup.
    """
    try:
        root = peek_data_home() / OWN_KIROCREW_DIR
    except Exception:
        logger.debug("could not resolve the own-kirocrew directory", exc_info=True)
        return []
    value = validate(str(root))
    # A link or junction at the NAME would put whatever directory it points at
    # ahead of ``~/.local/bin``; only the real, sealed directory is listed.
    if value is None or platform_compat.is_link_or_junction(value):
        return []
    return [value]


#: Characters a forwarder line cannot carry: a quote or line break ends the
#: quoted path (neither is a legal Windows path character), and ``!`` is
#: removed by cmd's delayed expansion when a caller turns it on (``cmd /V:ON``).
_UNQUOTABLE = frozenset('"\r\n\0!')


def windows_forwarder(target: str) -> bytes | None:
    """The fallback ``kirocrew.cmd`` body that runs *target* with the caller's arguments.

    One line, ``@"<target>" %*``: ``%*`` passes the arguments cmd.exe parsed, and
    cmd.exe parses them before this file runs, so an unquoted ``&``, ``|`` or
    ``^`` in an argument splits or drops it, and ``%NAME%`` expands even inside
    quotes (``kirocrew doctor`` says so on the launcher row); :func:`windows_exe`
    is the entry without this limit. The batch file's
    exit code is the target's, including when the target is itself a ``.cmd``
    (control passes to it and does not return). ``%`` in the
    path is doubled so cmd does not expand it as a variable; ``^``, ``&`` and the
    other metacharacters are inert inside the quotes.

    ASCII only: cmd decodes a batch file in whatever code page the calling
    console has at that moment, and an agent shell may have switched it (``chcp
    65001``), so a non-ASCII byte names a different path from one call to the
    next. Returns ``None`` for a target this cannot write so that every console
    reads it the same way; the caller then writes no forwarder.
    """
    if not target.isascii() or any(ch in _UNQUOTABLE for ch in target):
        return None
    return f'@"{target.replace("%", "%%")}" %*\r\n'.encode("ascii")


def forwarder_target(path: str) -> str | None:
    """The launcher a ``kirocrew.cmd`` written by :func:`windows_forwarder` runs, else ``None``.

    ``os.path.realpath`` follows the POSIX link to the install it names, but not a
    batch file, so a caller asking which install an agent's ``kirocrew`` belongs
    to reads the forwarder's one line instead. Anything that is not a file of
    exactly that shape answers ``None``.
    """
    if os.path.basename(path).lower() != WINDOWS_FORWARDER_NAME:
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(4096)
        line = raw.decode("ascii")
    except (OSError, UnicodeDecodeError):
        return None
    if not (line.startswith('@"') and line.endswith('" %*\r\n')) or line.count("\n") != 1:
        return None
    return line[2 : -len('" %*\r\n')].replace("%%", "%")


#: The ``__main__.py`` of :func:`windows_exe`: the packaged launcher's environment
#: rule (drop ``PYTHONPATH``/``PYTHONHOME``, keep every other variable, so never
#: ``-E``/``-I`` on the CLI interpreter), its child's exit code, and Ctrl+C left to
#: that child. Windows exit codes are unsigned 32-bit; ``sys.exit`` takes a C long.
#: The child is the ``kirocrew.cmd`` beside the launcher when one is there. This
#: install's gateway never leaves one beside a current launcher, so it was written
#: later: by an install that knows only the ``.cmd``, or by this one just before
#: removing it. Either way it names the install whose gateway wrote last. Its name
#: comes from the launcher's own (``sys.argv[0]``, which the stub passes), so the
#: staged copy :func:`replace_windows_exe` proves has none and runs its own child.
_BOOTSTRAP = """\
import os, signal, subprocess, sys
os.environ.pop("PYTHONPATH", None)
os.environ.pop("PYTHONHOME", None)
signal.signal(signal.SIGINT, signal.SIG_IGN)
cmd = os.path.splitext(sys.argv[0])[0] + ".cmd"
code = subprocess.call(([cmd] if os.path.isfile(cmd) else {argv!r}) + sys.argv[1:])
sys.exit(code - (1 << 32) if code >= 1 << 31 else code)
"""

#: A fixed zip timestamp, so the same install always yields the same bytes and
#: the launcher is rewritten only when it would change.
_ZIP_DATE_TIME = (2020, 1, 1, 0, 0, 0)

#: Bound on the ``--version`` run that proves a new launcher works.
_PROBE_TIMEOUT_SECONDS = 60

#: Suffix of a launcher renamed aside because Windows was running it.
_SET_ASIDE_SUFFIX = ".deleteme"

#: Beside the entry: which launcher Windows would not start, for this version.
_REFUSED_NAME = "kirocrew.exe.refused"


def windows_exe_stub() -> bytes | None:
    """pip's console launcher stub from THIS interpreter's prefix, else ``None``.

    Read from ``<sys.prefix>\\Lib\\site-packages``, then from the shared
    ``site-packages`` that prefix's ``pipx_shared.pth`` names by absolute path (pipx
    makes its venvs without pip and reaches a shared pip that way), never through
    ``sys.path``, so a ``pip`` package in the working directory or on ``PYTHONPATH``
    cannot become the binary every agent's ``kirocrew`` runs.
    """
    name = "t64-arm.exe" if platform_compat.is_windows_on_arm() else "t64.exe"
    site_packages = Path(sys.prefix, "Lib", "site-packages")
    for root in (site_packages, *_pipx_shared_dirs(site_packages)):
        try:
            return Path(root, "pip", "_vendor", "distlib", name).read_bytes()
        except (OSError, ValueError):
            continue
    return None


def _pipx_shared_dirs(site_packages: Path) -> list[Path]:
    """The absolute directories *site_packages*'s ``pipx_shared.pth`` names.

    Only that file, the one pipx writes, and only absolute lines: a relative line
    would resolve against the working directory. An ``import`` line is skipped,
    never run.
    """
    try:
        lines = (site_packages / "pipx_shared.pth").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return []
    dirs: list[Path] = []
    for line in lines:
        if not line.strip() or line.startswith(("#", "import ", "import\t")):
            continue
        path = Path(line.rstrip())
        if path.is_absolute():
            dirs.append(path)
    return dirs


def windows_exe(stub: bytes, interpreter: str, child_argv: list[str]) -> bytes:
    """A ``kirocrew.exe`` that runs *child_argv* plus the caller's arguments.

    pip's layout (``distlib.scripts``): the stub, a ``#!`` line, then a zip whose
    ``__main__.py`` is :data:`_BOOTSTRAP`. The stub runs ``<#! command> "<its own
    path>" <its command line, unparsed>``, so no shell parses an argument; the
    bootstrap, under ``-I -S`` so nothing on PATH or in the caller's environment
    reaches it, passes them as a list to *child_argv*, or to the ``kirocrew.cmd``
    beside the launcher when one is there.
    """
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        info = zipfile.ZipInfo("__main__.py", date_time=_ZIP_DATE_TIME)
        archive.writestr(info, _BOOTSTRAP.format(argv=child_argv))
    return stub + f'#!"{interpreter}" -I -S\n'.encode() + stream.getvalue()


def exe_interpreter(path: str) -> str | None:
    """The interpreter a :func:`windows_exe` launcher at *path* runs, else ``None``.

    Like :func:`forwarder_target`, for a caller asking which install an agent's
    ``kirocrew`` belongs to: the stub's ``#!`` line, the last one before the zip.
    """
    if os.path.basename(path).lower() != WINDOWS_EXE_NAME:
        return None
    try:
        with zipfile.ZipFile(path) as archive:
            start = min(info.header_offset for info in archive.infolist())
        with open(path, "rb") as handle:
            head = handle.read(start)
    except (OSError, zipfile.BadZipFile, ValueError):
        return None
    line = head[head.rfind(b"#!") + 2 :].split(b"\n", 1)[0].decode("utf-8", "replace")
    if not line.startswith('"') or '"' not in line[1:] or "<launcher_dir>" in line:
        return None  # not ours: the Windows bundle's bin\\kirocrew.exe has this shape
    return line[1:].split('"', 1)[0]


def windows_exe_payload() -> bytes | None:
    """This install's :func:`windows_exe` bytes, or ``None`` with no stub."""
    stub = windows_exe_stub()
    if stub is None:
        return None
    interpreter = sys.executable
    child = platform_compat.isolated_python_argv("-P", "-m", "kiro_crew", executable=interpreter)
    return windows_exe(stub, interpreter, child)


def replace_windows_exe(exe: Path, payload: bytes) -> None:
    """Make *payload* the *exe* entry once it runs, then remove the ``kirocrew.cmd``.

    Blocking, so the gateway runs it off its start path while that ``.cmd``
    serves. The bytes are proved under a staged name first; a write error or a
    launcher that does not print this install's ``--version`` line (blocked by
    application control or antivirus, say) leaves the ``.cmd``. A launcher
    Windows refuses to start is recorded in :data:`_REFUSED_NAME` beside *exe*,
    keyed by this version and *payload*, and is not staged or run again until
    either changes. A start that fails because another process holds the staged
    file (a scanner or indexer) is no refusal: nothing is recorded, and the next
    start tries again. Never raises.
    """
    from kiro_crew import version_line  # noqa: PLC0415  import cycle

    refused = exe.with_name(_REFUSED_NAME)
    key = hashlib.sha256(version_line().encode() + b"\n" + payload).hexdigest()
    try:
        refused_before = refused.read_text(encoding="ascii") == key
    except (OSError, ValueError):
        refused_before = False
    if refused_before:
        logger.info("Not starting %s: %s records this version's launcher as refused", exe, refused)
        return
    staged = exe.with_name(f".kirocrew.{uuid.uuid4().hex}.exe")
    try:
        staged.write_bytes(payload)
        try:
            proved = _prints_this_version(staged)
        except OSError as exc:
            logger.warning("Could not start %s: %s", staged, exc)
            if getattr(exc, "winerror", None) not in _SHARING_VIOLATION_WINERRORS:
                refused.write_text(key, encoding="ascii")
            return
        if not proved:
            return
        try:
            replace_with_retry(staged, exe)
        except PermissionError:
            remove_entry(exe)
            replace_with_retry(staged, exe)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not write %s: %s", exe, exc)
        return
    finally:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            logger.debug("%s is still open; a later start removes it", staged)
    logger.info("Wrote this install's kirocrew launcher for agent shells: %s", exe)
    try:
        remove_entry(exe.with_name(WINDOWS_FORWARDER_NAME))
    except OSError as exc:
        logger.warning("Could not remove the kirocrew.cmd beside %s: %s", exe, exc)


def _prints_this_version(launcher: Path) -> bool:
    """Whether *launcher* ``--version`` exits 0 printing this install's version line.

    Output goes to a temporary file, not a pipe, so a grandchild that outlives a
    timed-out launcher holds no pipe the run would wait on past its bound.
    """
    from kiro_crew import version_line  # noqa: PLC0415  import cycle

    with tempfile.TemporaryFile() as out:
        probe = subprocess.run(
            [str(launcher), "--version"],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.DEVNULL,
            timeout=_PROBE_TIMEOUT_SECONDS,
            creationflags=platform_compat._SUBPROCESS_NO_WINDOW,
            check=False,
        )
        out.seek(0)
        printed = out.read().decode("utf-8", "replace")
    if probe.returncode == 0 and printed.strip() == version_line():
        return True
    logger.warning(
        "Not using %s: --version exited %s printing %r", launcher, probe.returncode, printed
    )
    return False


def remove_entry(path: Path) -> None:
    """Remove *path*; a launcher Windows is running is renamed aside instead.

    Windows can rename a running image but not delete or replace it.
    :func:`remove_set_aside` deletes it on a later start.
    """
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        aside = path.with_name(f".{path.name}.{uuid.uuid4().hex}{_SET_ASIDE_SUFFIX}")
        replace_with_retry(path, aside)


def remove_set_aside(directory: Path) -> None:
    """Best-effort: delete the launchers :func:`remove_entry` renamed aside.

    Also a launcher :func:`replace_windows_exe` staged when the gateway exited
    mid-run. Both names start with ``.kirocrew.``; the live entries do not.
    """
    for leftover in directory.glob(".kirocrew.*"):
        try:
            leftover.unlink()
        except OSError:
            logger.debug("%s is still running", leftover)
