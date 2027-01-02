"""launchd LaunchAgent generation and control for macOS.

The plist lives at ``~/Library/LaunchAgents/dev.kirocrew.gateway.plist``
and is bootstrapped into the ``gui/<uid>`` domain with
``launchctl bootstrap``. It keeps the gateway continuously
running. Dev Fleet's restart is launchd-owned: SIGTERM first, then SIGKILL only
after the finite ``ExitTimeOut`` if cooperative shutdown does not finish.
"""

from __future__ import annotations

import logging
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.gateway_shutdown_budget import TOTAL_SHUTDOWN_BUDGET_SECS
from kiro_crew.platform.wheel_engine_layout import managed_venv_layout
from kiro_crew.pod import launchd as _pod_launchd
from kiro_crew.service import running_gateway
from kiro_crew.service.common import (
    LAUNCHD_LABEL,
    kirocrew_bin,
    launchd_live_program,
    service_environment,
    service_exec_path,
    toolbox_launcher_for,
)
from kiro_crew.subprocess_utf8 import UTF8_TEXT

log = logging.getLogger(__name__)

PLIST_DIR = Path.home() / "Library" / "LaunchAgents"
PLIST_PATH = PLIST_DIR / f"{LAUNCHD_LABEL}.plist"
LOG_DIR = Path.home() / "Library" / "Logs" / "KiroCrew"
STDOUT_LOG = LOG_DIR / "gateway.log"
STDERR_LOG = LOG_DIR / "gateway.err"
#: See :func:`kiro_crew.service.common.launchd_live_program` for why the agent
#: runs a generated launcher rather than the resolved binary.
LIVE_PROGRAM = Path(launchd_live_program())
APP_ROOTS = (Path("/Applications"), Path.home() / "Applications")


def family_app_bundles(roots: tuple[Path, ...] = APP_ROOTS) -> tuple[Path, ...]:
    from kiro_crew import release_channel
    from kiro_crew.edition import is_lts

    if is_lts():
        name = "KiroCrew LTS.app"  # brand-ok -- product name
    elif release_channel.channel() == "nightly":
        name = "KiroCrew Nightly.app"
    else:
        name = "KiroCrew.app"
    return tuple(root / name for root in roots)


APP_BUNDLES = family_app_bundles()
APP_BUNDLE_ID_SUFFIX = ".kiro.crew"
APP_SERVICE_SHIM_KEY = "KiroCrewServiceShim"
APP_GATEWAY_SHIM = (
    'const { spawn } = require("child_process");'
    " const env = { ...process.env };"
    " delete env.ELECTRON_RUN_AS_NODE;"
    " const [program, ...args] = process.argv.slice(1);"
    ' const child = spawn(program, args, { stdio: "inherit", env });'
    ' const forwarded = ["SIGTERM", "SIGINT", "SIGHUP"];'
    " for (const sig of forwarded) process.on(sig, () => { child.kill(sig); });"
    ' child.on("error", (err) => {'
    " process.stderr.write(`kirocrew: could not start ${program}: ${err.message}\\n`);"
    " process.exit(127); });"
    ' child.on("exit", (code, signal) => {'
    " if (signal) {"
    " for (const sig of forwarded) process.removeAllListeners(sig);"
    ' const signum = require("os").constants.signals[signal] || 0;'
    " setTimeout(() => process.exit(128 + signum), 1000);"
    " process.kill(process.pid, signal); return; }"
    " process.exit(code === null ? 1 : code); });"
)


def _xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def render_plist(*, headless: bool = False) -> str:
    """Render the launchd LaunchAgent plist contents.

    ``headless`` adds ``--headless`` to ``ProgramArguments``, so every start by
    launchd serves no dashboard and binds loopback (``dashboard/headless.py``).
    The arguments are the only place the mode is kept:
    :func:`kiro_crew.service.controller.installed_headless` reads them back.

    ``ProgramArguments[0]`` is the :data:`LIVE_PROGRAM` launcher, not the
    resolved binary, so the agent can be repointed at another checkout (with its
    own working directory and PATH) without rewriting — and re-bootstrapping —
    the plist. :func:`install` renders a pass-through launcher aimed at
    :func:`kirocrew_bin` by default.
    """
    bin_path = _xml_escape(str(LIVE_PROGRAM))
    home_str = str(Path.home())
    out_log = _xml_escape(str(STDOUT_LOG))
    err_log = _xml_escape(str(STDERR_LOG))
    env_entries = "".join(
        f"        <key>{_xml_escape(key)}</key>\n"
        f"        <string>{_xml_escape(value)}</string>\n"
        for key, value in service_environment(home_str).items()
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "    <key>Label</key>\n"
        f"    <string>{LAUNCHD_LABEL}</string>\n"
        "    <key>ProgramArguments</key>\n"
        "    <array>\n"
        f"        <string>{bin_path}</string>\n"
        "        <string>gateway</string>\n"
        # A background service must never open a browser. launchd starts this on
        # login, on every KeepAlive respawn, and on every `kickstart` — which is
        # what Dev Fleet's Restart button runs — so without this the user gets a
        # new dashboard tab each time. The surface they are already using (a
        # browser tab or the Electron window) reconnects on its own.
        "        <string>--no-open</string>\n"
        + ("        <string>--headless</string>\n" if headless else "")
        + "    </array>\n"
        "    <key>RunAtLoad</key>\n"
        "    <true/>\n"
        "    <key>KeepAlive</key>\n"
        "    <true/>\n"
        "    <key>ExitTimeOut</key>\n"
        f"    <integer>{TOTAL_SHUTDOWN_BUDGET_SECS}</integer>\n"
        "    <key>EnvironmentVariables</key>\n"
        "    <dict>\n"
        f"{env_entries}"
        "    </dict>\n"
        f"    <key>StandardOutPath</key>\n"
        f"    <string>{out_log}</string>\n"
        f"    <key>StandardErrorPath</key>\n"
        f"    <string>{err_log}</string>\n"
        "</dict>\n"
        "</plist>\n"
    )


def _plist_payload(path: Path) -> dict[str, object] | None:
    try:
        payload = plistlib.loads(path.read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    except Exception as exc:
        # plistlib's XML parser exposes ExpatError without re-exporting its type.
        # Avoid importing the unsafe low-level XML module; malformed local plist
        # input fails closed, while an unrelated parser failure still surfaces.
        if (type(exc).__module__, type(exc).__name__) == (
            "xml.parsers.expat",
            "ExpatError",
        ):
            return None
        raise
    return payload if isinstance(payload, dict) else None


def _launchctl_print_value(printed: str, key: str) -> str | None:
    prefix = f"{key} = "
    for line in printed.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped[len(prefix):].strip()
    return None


def loaded_restart_contract_current(printed: str) -> bool:
    """Return whether the loaded launchd job has the expected restart contract."""
    timeout = _launchctl_print_value(printed, "exit timeout")
    properties = _launchctl_print_value(printed, "properties")
    if timeout is None or properties is None:
        return False
    try:
        parsed_timeout = int(timeout)
    except ValueError:
        return False
    flags = {part.strip().lower() for part in properties.split("|")}
    return "keepalive" in flags and parsed_timeout == TOTAL_SHUTDOWN_BUDGET_SECS


def restart_contract_current(path: Path | None = None) -> bool:
    """Return whether *path* has the expected graceful-restart contract."""
    payload = _plist_payload(path or PLIST_PATH)
    if payload is None:
        return False
    timeout = payload.get("ExitTimeOut")
    return (
        payload.get("KeepAlive") is True
        and type(timeout) is int
        and timeout == TOTAL_SHUTDOWN_BUDGET_SECS
    )


class ServiceInstallError(RuntimeError):
    """Raised when LaunchAgent install can't proceed without manual user action."""


def _write_plist_atomic(contents: str) -> None:
    """Write the plist atomically.

    Via :func:`kiro_crew.atomic_write.atomic_write` (same-directory temp file,
    then ``os.replace``), so a SIGINT or crash never leaves a partial XML
    document that ``launchctl load`` would reject. ``fsync`` is off.

    ``mode=0o600`` must be explicit: without it the umask decides, which is
    world-readable under a common ``022``. launchd loads the agent as the owning
    user, so nobody else needs to read it.
    """
    atomic_write(PLIST_PATH, contents, mode=0o600)


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *args],
        capture_output=True,
        # launchctl writes labels and plist paths as UTF-8 whatever the locale.
        **UTF8_TEXT,
        check=False,
    )


def _sh_quote(raw: str) -> str:
    """POSIX single-quote *raw* for the generated launcher script."""
    return "'" + raw.replace("'", "'\\''") + "'"


def service_app_executable() -> str | None:
    for bundle in APP_BUNDLES:
        info = _plist_payload(bundle / "Contents" / "Info.plist")
        if info is None:
            continue
        identifier = info.get("CFBundleIdentifier")
        if not isinstance(identifier, str) or not identifier.endswith(APP_BUNDLE_ID_SUFFIX):
            continue
        if info.get(APP_SERVICE_SHIM_KEY) is not True:
            continue
        if not (bundle / "Contents" / "Frameworks" / "Electron Framework.framework").is_dir():
            continue
        name = info.get("CFBundleExecutable")
        if not isinstance(name, str) or not name or "/" in name:
            continue
        executable = bundle / "Contents" / "MacOS" / name
        if _is_executable_file(executable) and _runs_on_this_mac(executable):
            return str(executable)
    return None


_MACHO_CPU_TYPES = {"arm64": 0x0100000C, "x86_64": 0x01000007}
_ROSETTA_RUNTIME = Path("/Library/Apple/usr/libexec/oah/libRosettaRuntime")


def _sysctl_is_one(name: bytes) -> bool:
    import ctypes

    from kiro_crew.platform_compat_proctable import _darwin_sysctl_handle

    libc = _darwin_sysctl_handle()
    if libc is None:
        return False
    value = ctypes.c_int(0)
    size = ctypes.c_size_t(ctypes.sizeof(value))
    try:
        result = libc.sysctlbyname(name, ctypes.byref(value), ctypes.byref(size), None, 0)
    except (OSError, ValueError, ctypes.ArgumentError):
        return False
    return result == 0 and value.value == 1


def _host_cpu_types() -> set[int]:
    import platform

    if _sysctl_is_one(b"hw.optional.arm64") or _sysctl_is_one(b"sysctl.proc_translated"):
        types = {_MACHO_CPU_TYPES["arm64"]}
        if _ROSETTA_RUNTIME.is_file():
            types.add(_MACHO_CPU_TYPES["x86_64"])
        return types
    native = _MACHO_CPU_TYPES.get(platform.machine())
    return {native} if native is not None else set()


def _runs_on_this_mac(executable: Path) -> bool:
    import struct

    try:
        with executable.open("rb") as handle:
            head = handle.read(8)
            magic = head[:4]
            if magic == b"\xcf\xfa\xed\xfe" and len(head) == 8:
                cpu_types = [struct.unpack("<i", head[4:8])[0]]
            elif magic in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf") and len(head) == 8:
                size = 20 if magic == b"\xca\xfe\xba\xbe" else 32
                count = struct.unpack(">I", head[4:8])[0]
                table = handle.read(size * min(count, 32))
                cpu_types = [
                    struct.unpack(">i", table[i : i + 4])[0]
                    for i in range(0, len(table) - size + 1, size)
                ]
            elif magic in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
                return False
            else:
                return True
    except OSError:
        return False
    return not _host_cpu_types().isdisjoint(cpu_types)


def render_live_program(target_bin: str, *, working_dir: str | None = None,
                        path_prefix: "list[str] | None" = None,
                        app_executable: str | None = None) -> str:
    """Render the launcher the agent executes (see LIVE_PROGRAM).

    With no *working_dir* this is a pass-through to *target_bin* — what a plain
    ``service install`` needs. Dev Fleet's cutover supplies the target checkout's
    directory and venv-first PATH so the whole process tree, including anything
    that re-invokes ``kirocrew`` by name, resolves to the checkout that is now
    live. Without that, PATH-resolved subprocesses would keep hitting the old
    install while the gateway ran the new one.

    ``exec "$@"`` forwarding matters: the plist passes ``gateway`` as argv[1], so
    the launcher must hand its own arguments through unchanged.
    """
    lines = [
        "#!/bin/sh",
        "# Generated by KiroCrew (service install / Dev Fleet make-live).",
        "# Rewritten atomically on every change - do not edit by hand.",
    ]
    if working_dir:
        lines.append(f"cd {_sh_quote(working_dir)} || exit 1")
    if path_prefix:
        lines.append(f"PATH={_sh_quote(':'.join(path_prefix))}")
        lines.append("export PATH")
    if app_executable:
        lines += [
            f"if [ -x {_sh_quote(app_executable)} ]"
            f" && ELECTRON_RUN_AS_NODE=1 {_sh_quote(app_executable)} -e 0; then",
            "    ELECTRON_RUN_AS_NODE=1",
            "    export ELECTRON_RUN_AS_NODE",
            f"    exec {_sh_quote(app_executable)} -e {_sh_quote(APP_GATEWAY_SHIM)}"
            f" {_sh_quote(target_bin)} \"$@\"",
            "fi",
        ]
    lines.append(f"exec {_sh_quote(target_bin)} \"$@\"")
    return "\n".join(lines) + "\n"


def _app_hop(text: str) -> str | None:
    import shlex

    for line in text.splitlines():
        if line.startswith("if [ -x "):
            try:
                words = shlex.split(line)
            except ValueError:
                return None
            return words[3] if len(words) > 3 else None
    return None


class _Launcher(NamedTuple):
    target_bin: str
    working_dir: str | None
    path_prefix: list[str] | None
    app_executable: str | None


def _parse_launcher(text: str) -> _Launcher | None:
    import shlex

    lines = text.splitlines()
    exec_lines = [line for line in lines if line.startswith("exec ")]
    if len(exec_lines) != 1:
        return None
    try:
        argv = shlex.split(exec_lines[0])
        cd = [shlex.split(line) for line in lines if line.startswith("cd ")]
        path = [shlex.split(line) for line in lines if line.startswith("PATH=")]
    except ValueError:
        return None
    if len(argv) != 3 or argv[2] != "$@" or len(cd) > 1 or len(path) > 1:
        return None
    working_dir = cd[0][1] if cd and len(cd[0]) > 1 else None
    path_prefix = path[0][0][len("PATH="):].split(":") if path and path[0] else None
    app = _app_hop(text)
    for candidate in (None, app) if app else (None,):
        parsed = _Launcher(argv[1], working_dir, path_prefix, candidate)
        rendered = render_live_program(
            parsed.target_bin,
            working_dir=parsed.working_dir,
            path_prefix=parsed.path_prefix,
            app_executable=parsed.app_executable,
        )
        if rendered == text:
            return parsed
    return None


def _plain_launcher(text: str) -> "tuple[str, str | None] | None":
    parsed = _parse_launcher(text)
    if parsed is None or parsed.working_dir or parsed.path_prefix:
        return None
    return parsed.target_bin, parsed.app_executable


def adopt_app_launch() -> bool:
    if LIVE_PROGRAM.is_symlink():
        return False
    try:
        text = LIVE_PROGRAM.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    parsed = _parse_launcher(text)
    if parsed is None:
        return False
    if not _runs_as_launchd_job(via_app=parsed.app_executable is not None):
        return False
    target = parsed.target_bin
    app = service_app_executable()
    if app == parsed.app_executable:
        return False
    current = parsed.app_executable
    if (
        app is None
        and current is not None
        and any(
            Path(current).is_relative_to(bundle) and not _bundle_fully_read(bundle, current)
            for bundle in APP_BUNDLES
        )
    ):
        return False
    write_live_program(
        render_live_program(
            target,
            working_dir=parsed.working_dir,
            path_prefix=parsed.path_prefix,
            app_executable=app,
        )
    )
    if app is None:
        log.warning(
            "Pointed the launchd launcher at %s directly instead of through %s: no "
            "usable app of this install's family was found. Applies from the next "
            "start of %s.",
            target, parsed.app_executable, LAUNCHD_LABEL,
        )
        return True
    log.warning(
        "Pointed the launchd launcher at %s through %s, so macOS folder access "
        "granted to the app covers the gateway from the next start of %s.",
        target, app, LAUNCHD_LABEL,
    )
    return True


def _bundle_fully_read(bundle: Path, executable: str) -> bool:
    info = _plist_payload(bundle / "Contents" / "Info.plist")
    return info is not None and Path(executable).is_file()


def _runs_as_launchd_job(*, via_app: bool) -> bool:
    from kiro_crew.service import gateway_identity

    pids = gateway_identity._launchd_pids(selected=False)
    if os.getpid() in pids or (via_app and os.getppid() in pids):
        return True
    return any(pid > 1 and gateway_identity.is_this_gateway(pid) for pid in pids)


def write_live_program(contents: str, path: Path | None = None) -> None:
    """Write the live-gateway launcher atomically and make it executable.

    *path* defaults to :data:`LIVE_PROGRAM`; Dev Fleet passes the path it reports
    as the live program, so writer and reader agree on the file.

    Atomic because the agent may be kickstarted at any moment and would exec a
    truncated script. ``atomic_write`` sets *mode* before any content is
    written, so the file never appears without its exec bit or with a wider mode.
    ``0o700``, not ``0o755``: launchd runs the agent as the owning user.
    """
    dest = path or LIVE_PROGRAM
    dest.parent.mkdir(parents=True, exist_ok=True)
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- launchd EXECUTES this file as the ProgramArguments entry, so the exec bit is required and the rule's suggested 0o644 would stop the agent from spawning at all. 0o700 is the tightest mode that still works: owner-only, in the owner's own application-support directory, and the agent runs as that same user.  # noqa: E501
    atomic_write(dest, contents, mode=0o700)


def _repairer_bin() -> str:
    """The executable of the install performing the repair.

    ``KIROCREW_SERVICE_BIN``, else the ``kirocrew`` console script beside the
    running interpreter. No ``PATH`` fallback: an unrelated ``kirocrew`` earlier
    on ``PATH`` would be baked in, and the gateway would come back as a
    different install than the one that repaired it.

    Raises ``OSError`` when neither resolves to an executable file. Refusing
    writes nothing, so a later run can still repair; a wrong target would leave
    launchd unable to spawn the agent and, since the file then exists, suppress
    every later repair. The caller logs the reason.
    """
    override = os.environ.get("KIROCREW_SERVICE_BIN", "").strip()
    if override:
        resolved = kirocrew_bin()
        if not _is_executable_file(Path(resolved)):
            raise OSError(
                f"refusing to restore the launchd launcher: KIROCREW_SERVICE_BIN "
                f"resolves to {resolved!r}, which is not an executable file."
            )
        return resolved
    sibling = Path(sys.executable).parent / (
        "kirocrew.exe" if os.name == "nt" else "kirocrew"
    )
    if _is_executable_file(sibling):
        # The launcher persists this path, so it names a stable launcher rather
        # than the versioned tree the interpreter runs from.
        from kiro_crew.platform.tree_liveness import through_stable_link

        return service_exec_path(_legacy_through_link(through_stable_link(str(sibling))))
    raise OSError(
        "refusing to restore the launchd launcher: no kirocrew console script "
        f"beside the running interpreter ({sys.executable}). PATH is not "
        "consulted, because an unrelated kirocrew ahead of this install on PATH "
        "would be persisted into the agent. Set KIROCREW_SERVICE_BIN to the "
        "intended executable, or install so the console script sits beside the "
        "interpreter."
    )


def _legacy_through_link(bin_path: str) -> str:
    """*bin_path* named through ``crew-venv-current`` when it lies in the installer's venv.

    The installer installs into the fixed legacy ``crew-venv``; an in-app update
    installs the next version beside it and repoints only the link, so a launcher
    that execs the legacy tree keeps starting the version the installer put there.
    macOS has no AppArmor profile pinned to the program, so the launcher may
    follow the link whenever the link names a tree of the managed layout that
    holds the same executable and an interpreter. ``KIROCREW_SERVICE_BIN`` is used as given, and a
    path outside the legacy tree is returned unchanged.
    """
    if os.environ.get("KIROCREW_SERVICE_BIN", "").strip():
        return bin_path
    layout = managed_venv_layout()
    try:
        legacy = Path(os.path.realpath(layout.legacy))
        resolved = Path(os.path.realpath(bin_path))
    except (OSError, ValueError):
        return bin_path
    if not resolved.is_relative_to(legacy):
        return bin_path
    through = layout.stable_link / resolved.relative_to(legacy)
    # The executable check comes first: it answers False for a cyclic link, on
    # which `is_managed_tree` raises RuntimeError before Python 3.13. A real
    # directory at the link's name resolves to that same name, and an update never
    # repoints it. The program starts the `bin/python3` beside it.
    if not (
        _is_executable_file(through)
        and os.path.basename(os.path.realpath(layout.stable_link)) != layout.stable_link.name
        and layout.is_managed_tree(layout.stable_link)
        and _is_executable_file(layout.stable_link / "bin" / "python3")
    ):
        return bin_path
    return str(through)


def _is_executable_file(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def ensure_live_program(*, restore_missing: bool = True) -> bool:
    """Restore a missing launcher without touching the plist. True if written.

    With ``restore_missing`` False a missing launcher is left missing, and only
    the Toolbox repoint below can write.

    The plist's ``ProgramArguments[0]`` runs the launcher under Application
    Support; without it launchd exits the agent ``EX_CONFIG`` and stops retrying,
    silently. ``install`` would also restore it, but rewriting the plist drops
    operator-added ``EnvironmentVariables`` (e.g. ``KIROCREW_PORT``).

    Acts only when the installed plist runs the launcher; otherwise the file
    would be a script nothing runs. The restored launcher targets the running
    install: a Dev Fleet cutover's worktree and PATH were in the lost file, and
    Make live can re-target it. Callers do the platform check.

    An existing plain launcher (no Dev Fleet cutover) that execs a Toolbox
    tool-version dir is repointed at the Toolbox launcher instead
    (:func:`_repoint_versioned_launcher`): a later Toolbox update removes that
    dir, and the agent would then have nothing to run. One on the installer's venv
    is named through the link.
    """
    if LIVE_PROGRAM.exists():
        return _repoint_versioned_launcher()
    if not restore_missing:
        return False
    # Reuses the module's own payload reader rather than parsing again: it already
    # fails closed on the cases that matter here — unreadable, not a plist, a
    # malformed-XML plist (an unescaped `&` in a hand-added value is the usual
    # way), and a non-dict root. That matters because this runs on the gateway
    # startup path, where anything escaping a check that only decides whether to
    # rewrite a launcher becomes a crash loop under KeepAlive.
    payload = _plist_payload(PLIST_PATH)
    if payload is None:
        return False
    # ProgramArguments carries no type guarantee either, so validate before indexing.
    argv = payload.get("ProgramArguments")
    if not isinstance(argv, list) or not argv or str(argv[0]) != str(LIVE_PROGRAM):
        # No agent, or one that execs something else — not a launcher of ours.
        return False
    write_live_program(render_live_program(_repairer_bin()))
    log.warning(
        "Restored the missing launchd launcher at %s -- the agent %s was loaded "
        "with nothing to execute. It now targets this install; use Dev Fleet's "
        "Make live to point it at a different checkout.",
        LIVE_PROGRAM, LAUNCHD_LABEL,
    )
    return True


def repair_dead_launcher() -> bool:
    """Repoint a launcher whose program is gone or lies in the installer's venv. True if written.

    For ``kirocrew restart``, which kickstarts the loaded agent: once an update
    removed the version folder the launcher names, launchd never starts a
    gateway that could heal it (:func:`ensure_live_program`), so the restart
    heals it first. Only when the installed plist runs the launcher and the
    launcher's program cannot be executed or lies in the installer's venv; the rewrite itself is
    :func:`_repoint_versioned_launcher`'s, so no launcher, a missing Toolbox
    launcher, a pin or a Dev Fleet cutover writes nothing and
    :func:`launcher_notes` names the command instead.
    """
    payload = _plist_payload(PLIST_PATH)
    argv = payload.get("ProgramArguments") if payload else None
    if not isinstance(argv, list) or not argv or str(argv[0]) != str(LIVE_PROGRAM):
        return False
    return _repoint_versioned_launcher(only_dead=True)


def _repoint_versioned_launcher(*, only_dead: bool = False) -> bool:
    """Rewrite a plain launcher that execs a Toolbox version dir or the installer's venv.

    True if written. A launcher on the installer's venv, which an older ``service
    install`` wrote, is named through the link (:func:`_legacy_through_link`).

    Only a launcher that is byte-for-byte what :func:`render_live_program`
    writes for one target is touched, so a Dev Fleet cutover (``cd`` and
    ``PATH`` lines) or a hand-edited file is left alone. A launcher an older
    ``service install`` wrote this way is rewritten when a gateway of a build
    with this heal starts. launchd itself keeps starting the build the launcher
    names, which has no heal, so on its own this fires only when that newer
    build starts another way (by hand, or an in-app restart); an existing Mac
    install is otherwise fixed by one more ``kirocrew service install``. That
    includes a target an operator pinned with ``KIROCREW_SERVICE_BIN`` at
    install: a pin inside a managed-update version folder breaks at the next
    update anyway. A pin to anything else but the installer's own program is left alone.

    With ``only_dead`` a Toolbox launcher is rewritten only when its program cannot be
    executed. A symlinked launcher and a relative target are never rewritten.
    """
    if LIVE_PROGRAM.is_symlink():
        return False
    try:
        text = LIVE_PROGRAM.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    parsed = _plain_launcher(text)
    if parsed is None:
        return False
    target, app = parsed
    if not os.path.isabs(target):
        return False
    # Not service_exec_path: the version folder this launcher names is usually
    # already gone, which is the failure this heal exists for.
    if os.environ.get("KIROCREW_SERVICE_BIN", "").strip():
        return False
    # Compared as text only, on purpose: a gateway start looks into no folder but the
    # installer's. Resolving paths to compare them would look at the disk for every
    # launcher, so one that spells the folder another way (a symlinked home) stays.
    # Only the program every version ships: an update brings no other file of that folder.
    stable: str | None = target
    if Path(target) == managed_venv_layout().legacy / "bin" / "kirocrew":
        # In place on purpose, as the Toolbox check below: a few lookups, only in the
        # installer's folder and the link beside it, which the service starts from.
        stable = _legacy_through_link(target)
    if stable == target:
        if only_dead and _is_executable_file(Path(target)):
            return False
        stable = toolbox_launcher_for(target)
    if stable is None:
        return False
    write_live_program(render_live_program(stable, app_executable=app))
    log.warning(
        "Repointed the launchd launcher at %s from %s to %s: an update leaves the old "
        "program behind or removes it, and the agent %s would not run the new version.",
        LIVE_PROGRAM, target, stable, LAUNCHD_LABEL,
    )
    return True


#: How long :func:`install` waits for a ``bootout`` to take effect before it
#: bootstraps the new plist. ``bootout`` returns before launchd has finished
#: unloading the job, and a ``bootstrap`` of a label that is still loaded fails.
_BOOTOUT_SETTLE_SECS = 10.0
_BOOTOUT_POLL_SECS = 0.2


def _uid() -> int:
    # ``os.getuid`` is absent on Windows; the guard keeps the module importable
    # there (the test suite imports it on every platform), as in restart().
    return getattr(os, "getuid", lambda: -1)()


def _legacy_domains() -> tuple[str, ...]:
    """Domains a legacy ``load -w`` install may hold the agent in.

    ``gui/<uid>`` for an install from a normal login session, ``user/<uid>``
    for one from SSH. Searched so an agent installed by an older version is
    still found, stopped and reinstalled cleanly.
    """
    return (_pod_launchd.domain(), f"user/{_uid()}")


def _bootout(*, wait: bool) -> bool:
    """``bootout`` the agent from whichever domain holds it.

    Returns True when launchd accepted the bootout, False when the agent was
    not loaded in any searched domain or launchd refused (the refusal is
    logged). With ``wait``, polls until the label has left the domain, because
    ``bootout`` is asynchronous.
    """
    for domain in _legacy_domains():
        target = f"{domain}/{LAUNCHD_LABEL}"
        res = _launchctl("bootout", target)
        if res.returncode == 0:
            if wait:
                deadline = time.monotonic() + _BOOTOUT_SETTLE_SECS
                while time.monotonic() < deadline:
                    if _pod_launchd._service_absent(_launchctl("print", target)):
                        break
                    time.sleep(_BOOTOUT_POLL_SECS)
            return True
        # A missing domain (gui/<uid> with nobody at the desktop) holds no job:
        # move on to the next one rather than calling it a refusal.
        if not (_pod_launchd._service_absent(res) or _domain_unavailable(res)):
            log.warning(
                "launchctl bootout %s refused (rc=%s): %s",
                target, res.returncode, (res.stderr or res.stdout).strip(),
            )
            return False
    return False


def _agent_runs(pid: int) -> bool:
    """Whether *pid*, or a non-Python launcher above it, is the loaded agent's process.

    Asked of launchd whether or not the plist is there, as :func:`install` boots
    out a job without one. Also True when launchd gives no clear answer, so that
    an install is refused only for a gateway known to be outside the agent.
    """
    for domain in _legacy_domains():
        res = _launchctl("print", f"{domain}/{LAUNCHD_LABEL}")
        if res.returncode == 0:
            job = _launchctl_print_value(res.stdout or "", "pid")
            if job in (str(pid), str(platform_compat.get_ppid(pid))):
                return True
            if job and job.isdigit() and platform_compat.is_exec_supervisor_of(int(job), pid):
                return True
        elif not (_pod_launchd._service_absent(res) or _domain_unavailable(res)):
            return True
    return False


def install(*, headless: bool = False) -> None:
    """Write the plist and bootstrap the agent into ``gui/<uid>``.

    ``headless`` writes the plist that starts the gateway with ``--headless``
    (:func:`render_plist`).

    Idempotent: boots out a loaded agent first (from either domain a legacy
    ``load -w`` used) so the new plist takes effect. Also rewrites
    :data:`LIVE_PROGRAM`, which the plist executes, so re-running ``service
    install`` repairs a deleted application-support directory.

    The domain is explicit so an SSH install lands where ``restart`` and ``stop``
    address it. Without ``gui/<uid>`` (SSH, nobody at the desktop) it falls back
    to ``user/<uid>`` and logs that. ``enable`` clears a persistent disabled
    override that a legacy ``unload -w`` wrote.

    Raises :class:`ServiceInstallError` with a readable message if ``launchctl
    bootstrap`` fails, and before anything is written when a gateway launchd does
    not run already serves the data home; the CLI prints it.
    """
    refusal = running_gateway.refusal(str(Path.home()), _agent_runs)
    if refusal is not None:
        raise ServiceInstallError(refusal)
    PLIST_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # Write the launcher BEFORE loading: a loaded agent whose Program does not
    # exist fails to spawn and KeepAlive would retry it in a tight loop.
    target = service_exec_path(_legacy_through_link(kirocrew_bin()))
    write_live_program(render_live_program(target, app_executable=service_app_executable()))
    # Boot out whatever launchd still holds, plist or not: a job whose plist is
    # gone (an earlier uninstall launchd refused, or a hand-deleted file) is
    # still loaded, and bootstrapping over it fails with "5: Input/output error".
    _bootout(wait=True)
    _write_plist_atomic(render_plist(headless=headless))
    domain = _pod_launchd.domain()
    load_res = _bootstrap_into(domain)
    if load_res.returncode != 0 and _domain_unavailable(load_res):
        # Bootstrapping into gui/<uid> from SSH while nobody is logged in at
        # the desktop answers "125: Domain does not support specified action".
        # The user/<uid> domain exists whenever the user does, and stop and
        # uninstall search it, so the install still succeeds there.
        fallback = f"user/{_uid()}"
        log.warning(
            "launchd domain %s is unavailable (no desktop login); "
            "bootstrapping %s into %s instead",
            domain, LAUNCHD_LABEL, fallback,
        )
        domain = fallback
        load_res = _bootstrap_into(domain)
    if load_res.returncode != 0:
        reason = (load_res.stderr or load_res.stdout).strip()
        raise ServiceInstallError(
            f"`launchctl bootstrap {domain}` failed: {reason}\n"
            f"   Plist: {PLIST_PATH}\n"
            f"   Tail the agent logs at {STDOUT_LOG} / {STDERR_LOG} for details."
        )
    log.info("Bootstrapped %s into launchd domain %s", LAUNCHD_LABEL, domain)


def _bootstrap_into(domain: str) -> subprocess.CompletedProcess[str]:
    """``enable`` then ``bootstrap`` the plist into ``domain``."""
    _launchctl("enable", f"{domain}/{LAUNCHD_LABEL}")
    return _launchctl("bootstrap", domain, str(PLIST_PATH))


def _domain_unavailable(res: subprocess.CompletedProcess[str]) -> bool:
    """True when launchd refused the bootstrap because the domain is absent.

    launchctl reports this as error 125, "Domain does not support specified
    action", which is what ``gui/<uid>`` answers with nobody at the desktop.
    """
    text = f"{res.stderr or ''}\n{res.stdout or ''}".lower()
    return res.returncode == 125 or "125: domain does not support" in text


def uninstall() -> str | None:
    """Boot out and remove the plist and the live-gateway launcher. Idempotent.

    Returns the launchd domain that still holds the agent when no bootout was
    accepted, else None, so the caller can report a teardown that did not stop
    it. The files are removed either way.
    """
    accepted = False
    if PLIST_PATH.exists():
        accepted = _bootout(wait=False)
        PLIST_PATH.unlink()
    # Drop the launcher too: leaving it behind would make a later `status` look
    # like a partially installed service.
    try:
        LIVE_PROGRAM.unlink()
    except OSError:
        pass
    # An accepted bootout is asynchronous, so probing after it would race the
    # job's exit. Without one (refused, never loaded, or no plist left by an
    # earlier refused run) ask launchd directly.
    return None if accepted else _loaded_domain()


def _loaded_domain() -> str | None:
    """The domain where ``launchctl print`` finds the agent, else None.

    Unlike :func:`is_loaded` it does not read the plist, so it still sees a job
    whose plist is gone, and only a definite answer (exit 0) counts as loaded.
    """
    for domain in _legacy_domains():
        if _launchctl("print", f"{domain}/{LAUNCHD_LABEL}").returncode == 0:
            return domain
    return None


def _listed_pid(stdout: str) -> bool | None:
    """Whether a ``launchctl list <label>`` dict names a numeric ``"PID"``.

    A running job's dict carries ``"PID" = <int>;``; a loaded job that is not
    running (crashed, or throttled by ``KeepAlive``) carries no ``"PID"`` line
    and keeps its ``"LastExitStatus"``. ``None`` when there is no ``"PID"`` line.
    """
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith('"PID"'):
            return "=" in line and line.split("=")[-1].strip().rstrip(";").isdigit()
    return None


def is_active() -> bool:
    """Return True if launchd reports the agent loaded with a PID, or loaded with none."""
    res = _launchctl("list", LAUNCHD_LABEL)
    if res.returncode != 0:
        return False
    # An unloaded agent returns nonzero. A loaded agent with no "PID" line is
    # treated as active, so stop and restart never skip a loaded job.
    pid = _listed_pid(res.stdout)
    return True if pid is None else pid


def is_up() -> bool:
    """True only when launchd reports the agent RUNNING, with a numeric PID.

    The health predicate behind the ``kirocrew service status`` exit code, the
    macOS half of :func:`kiro_crew.service.linux.is_up`. Unlike
    :func:`is_active`, a loaded agent with no ``"PID"`` line reads as down.
    """
    res = _launchctl("list", LAUNCHD_LABEL)
    return res.returncode == 0 and _listed_pid(res.stdout) is True


def stop() -> bool:
    """Stop the agent without triggering its ``KeepAlive`` restart.

    Dev Fleet restarts by signalling the job so ``KeepAlive`` respawns it;
    operator stop boots the job out of its domain, so there is nothing left for
    ``KeepAlive`` to respawn, while the plist and its enabled state stay in
    place for the next login. Returns True only when launchd accepted the
    bootout, so no caller reports a stop that was refused.
    """
    if not PLIST_PATH.exists():
        return False
    return _bootout(wait=False)


def is_loaded() -> bool:
    """True when launchd holds the agent in a domain :func:`install` uses.

    Probes ``launchctl print <domain>/<label>`` over ``gui/<uid>`` then
    ``user/<uid>``, naming each domain, so the answer is the same from SSH as
    from the desktop. :func:`is_active` reads the caller's domain instead and
    from SSH misses a ``gui/<uid>`` job, which is why the restart path gates on
    this. Only a definite "not found" (or ``125`` from a missing domain) counts
    as absent; any other answer is treated as loaded so a managed agent is
    never replaced by a foreground gateway on a flaky probe.
    """
    if not PLIST_PATH.exists():
        return False
    for domain in _legacy_domains():
        res = _launchctl("print", f"{domain}/{LAUNCHD_LABEL}")
        if not (_pod_launchd._service_absent(res) or _domain_unavailable(res)):
            return True
    return False


def restart() -> bool:
    """Restart the running agent. Returns True iff the restart was accepted.

    ``launchctl kickstart -k <domain>/<label>``: launchd does the kill and the
    respawn itself, so this is safe from inside the process being restarted.
    Tries ``gui/<uid>`` then ``user/<uid>``, the domains :func:`install` uses.

    Not ``unload`` + ``load``: from the gateway, ``unload`` SIGTERMs the caller
    before ``load`` runs, leaving the agent down. ``launchctl restart`` is
    deprecated and acts like ``stop``, and ``KeepAlive`` respawns the loaded job
    without re-reading anything.

    False when the plist is absent or the kickstart is rejected.
    """
    if not PLIST_PATH.exists():
        return False
    for domain in _legacy_domains():
        res = _launchctl("kickstart", "-k", f"{domain}/{LAUNCHD_LABEL}")
        if res.returncode == 0:
            return True
        if not (_pod_launchd._service_absent(res) or _domain_unavailable(res)):
            return False
    return False


def status() -> str:
    """Return a human-readable status block from launchctl.

    Followed by :func:`launcher_notes`, so a job that keeps failing to start
    says why and what to run.
    """
    res = _launchctl("list", LAUNCHD_LABEL)
    if res.returncode != 0:
        block = f"kirocrew service is not loaded ({res.stderr.strip() or 'no entry'})\n"
    else:
        block = res.stdout
    notes = "".join(f"⚠  {note}\n" for note in launcher_notes())
    if notes and block and not block.endswith("\n"):
        block += "\n"
    return block + notes


def launcher_notes() -> list[str]:
    """One line when the installed agent's launcher cannot start the gateway,
    naming the command that rewrites it; empty otherwise.

    A launcher an older ``service install`` wrote can ``exec`` a program inside a
    version folder that a later update removed. launchd then fails every start
    (exit 126) and keeps retrying, and the gateway that would heal the launcher
    (:func:`ensure_live_program`) never runs. Read-only: ``kirocrew doctor`` and
    :func:`status` repeat the line, and only the command it names rewrites.
    """
    from kiro_crew.gateway_restart import _Inconclusive, _launcher_target

    payload = _plist_payload(PLIST_PATH)
    argv = payload.get("ProgramArguments") if payload else None
    if not isinstance(argv, list) or not argv or str(argv[0]) != str(LIVE_PROGRAM):
        return []
    command = "kirocrew service install"
    if "--headless" in argv[1:]:
        command += " --headless"
    if not LIVE_PROGRAM.exists():
        return [f"The service's launcher {LIVE_PROGRAM} is missing. Run `{command}`."]
    try:
        target = _launcher_target(LIVE_PROGRAM)
    except (_Inconclusive, OSError, ValueError):
        # ValueError: an ``exec`` line shlex cannot split (an unterminated quote).
        return []
    if _is_executable_file(Path(target)):
        return []
    why = "can't be run" if os.path.exists(target) else "no longer exists"
    return [f"The service runs {target}, which {why}. Run `{command}`."]
