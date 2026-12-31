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
from collections.abc import Callable
from pathlib import Path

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


def render_live_program(target_bin: str, *, working_dir: str | None = None,
                        path_prefix: "list[str] | None" = None) -> str:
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
    lines.append(f"exec {_sh_quote(target_bin)} \"$@\"")
    return "\n".join(lines) + "\n"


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
    import shlex

    if LIVE_PROGRAM.is_symlink():
        return False
    try:
        text = LIVE_PROGRAM.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    exec_lines = [line for line in text.splitlines() if line.startswith("exec ")]
    if len(exec_lines) != 1:
        return False
    try:
        argv = shlex.split(exec_lines[0])
    except ValueError:
        return False
    if len(argv) != 3 or argv[2] != "$@" or render_live_program(argv[1]) != text:
        return False
    if not os.path.isabs(argv[1]):
        return False
    # Not service_exec_path: the version folder this launcher names is usually
    # already gone, which is the failure this heal exists for.
    if os.environ.get("KIROCREW_SERVICE_BIN", "").strip():
        return False
    # Compared as text only, on purpose: a gateway start looks into no folder but the
    # installer's. Resolving paths to compare them would look at the disk for every
    # launcher, so one that spells the folder another way (a symlinked home) stays.
    # Only the program every version ships: an update brings no other file of that folder.
    stable: str | None = argv[1]
    if Path(argv[1]) == managed_venv_layout().legacy / "bin" / "kirocrew":
        # In place on purpose, as the Toolbox check below: a few lookups, only in the
        # installer's folder and the link beside it, which the service starts from.
        stable = _legacy_through_link(argv[1])
    if stable == argv[1]:
        if only_dead and _is_executable_file(Path(argv[1])):
            return False
        stable = toolbox_launcher_for(argv[1])
    if stable is None:
        return False
    write_live_program(render_live_program(stable))
    log.warning(
        "Repointed the launchd launcher at %s from %s to %s: an update leaves the old "
        "program behind or removes it, and the agent %s would not run the new version.",
        LIVE_PROGRAM, argv[1], stable, LAUNCHD_LABEL,
    )
    return True


#: How long :func:`install` waits for a ``bootout`` to take effect before it
#: bootstraps the new plist. ``bootout`` returns before launchd has finished
#: unloading the job, and a ``bootstrap`` of a label that is still loaded fails.
#: launchd lets a busy gateway take the plist's ``ExitTimeOut`` before it kills
#: it, so the window covers that budget plus one second for the unload itself.
_BOOTOUT_SETTLE_SECS = float(TOTAL_SHUTDOWN_BUDGET_SECS) + 1.0
_BOOTOUT_POLL_SECS = 0.2
#: How long ``service enable`` waits for a loaded agent to show a ``pid``.
_START_SETTLE_SECS = 2.0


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


def _bootout_each(*, wait: bool) -> tuple[list[str], list[str]]:
    """``bootout`` the agent from every domain that holds it.

    Returns ``(domains that accepted, domains that refused)``: a bootout one
    domain accepted already ended a gateway, whatever another refused. Each
    refusal is logged. With ``wait``, polls until the label has left the domain,
    because ``bootout`` is asynchronous. A domain that holds no job is neither.
    """
    # Every domain that holds the job, not only the first: after an SSH install
    # and a later desktop login, ``gui/<uid>`` can hold a pid-less copy while
    # ``user/<uid>`` runs the gateway.
    booted: list[str] = []
    refused: list[str] = []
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
            booted.append(domain)
            continue
        # A missing domain (gui/<uid> with nobody at the desktop) holds no job:
        # move on to the next one rather than calling it a refusal.
        # A refusal is logged and the walk goes on: a bootout another domain
        # accepted still stopped a gateway, which disable's user-stop mark must
        # keep (it reads the first value).
        if not (_pod_launchd._service_absent(res) or _domain_unavailable(res)):
            log.warning(
                "launchctl bootout %s refused (rc=%s): %s",
                target, res.returncode, (res.stderr or res.stdout).strip(),
            )
            refused.append(domain)
    return booted, refused


def _agent_runs(pid: int) -> bool:
    """Whether *pid*, or the launcher that spawned it, is the loaded agent's process.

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
    target = service_exec_path(_legacy_through_link(kirocrew_bin()))
    # Boot out whatever launchd still holds, plist or not: a job whose plist is
    # gone (an earlier uninstall launchd refused, or a hand-deleted file) is
    # still loaded, and bootstrapping over it fails with "5: Input/output error".
    _accepted, refused = _bootout_each(wait=True)
    if refused:
        # The old job still serves the home: a new plist bootstrapped beside it
        # could not take the gateway lock, and the install would read as done.
        held = ", ".join(f"{d}/{LAUNCHD_LABEL}" for d in refused)
        raise ServiceInstallError(
            f"launchd refused to boot out the running agent ({held}), so nothing new "
            "was installed.\n"
            + "".join(f"   Run by hand: launchctl bootout {d}/{LAUNCHD_LABEL}\n" for d in refused)
            + f"   Then run kirocrew service install {'--headless' if headless else '--no-headless'}"
            " again."
        )
    # Write the launcher BEFORE loading, but only once the old job is gone: a loaded
    # agent whose Program does not exist fails to spawn and KeepAlive would retry it
    # in a tight loop, and a job still running would respawn into the new launcher.
    write_live_program(render_live_program(target))
    _write_plist_atomic(render_plist(headless=headless))
    domain, load_res = _bootstrap()
    if load_res.returncode != 0:
        reason = (load_res.stderr or load_res.stdout).strip()
        raise ServiceInstallError(
            f"`launchctl bootstrap {domain}` failed: {reason}\n"
            f"   Plist: {PLIST_PATH}\n"
            f"   Tail the agent logs at {STDOUT_LOG} / {STDERR_LOG} for details."
        )
    log.info("Bootstrapped %s into launchd domain %s", LAUNCHD_LABEL, domain)


def _bootstrap() -> tuple[str, subprocess.CompletedProcess[str]]:
    """Clear the disabled override in every domain, then bootstrap the plist
    into ``gui/<uid>``, or ``user/<uid>`` when there is no desktop login.

    Every domain is enabled, not only the one bootstrapped into: a label left
    disabled by ``kirocrew service disable`` refuses ``bootstrap`` with
    "5: Input/output error", and a ``gui/<uid>`` override left in place would
    keep the agent from loading at the next login after an SSH install. With
    nobody at the desktop ``gui/<uid>`` does not exist and cannot be cleared;
    that is logged. Returns the domain tried last and launchd's answer.
    """
    for target in _legacy_domains():
        res = _launchctl("enable", f"{target}/{LAUNCHD_LABEL}")
        if res.returncode != 0 and _domain_unavailable(res):
            # No desktop login: launchd cannot clear a gui/<uid> override now,
            # so one left by `service disable` still blocks the next login.
            log.warning(
                "launchd domain %s is unavailable (no desktop login), so a disabled "
                "override there was not cleared; if %s does not load at the next "
                "desktop login, run `kirocrew service enable` from that session",
                target, LAUNCHD_LABEL,
            )
        elif res.returncode != 0:
            # Not fatal here: the bootstrap below reports its own failure, and
            # this line keeps the cause visible behind a generic error 5.
            log.warning(
                "launchctl enable %s/%s refused (rc=%s): %s",
                target, LAUNCHD_LABEL, res.returncode, (res.stderr or res.stdout).strip(),
            )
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
    return domain, load_res


def _bootstrap_into(domain: str) -> subprocess.CompletedProcess[str]:
    """``bootstrap`` the plist into ``domain``; :func:`_bootstrap` has already
    cleared the disabled override there."""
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

    Returns the launchd domain that still holds the agent when a bootout was
    refused or none was accepted, else None, so the caller can report a teardown that did not stop
    it. The files are removed either way.
    """
    accepted: list[str] = []
    refused: list[str] = []
    if PLIST_PATH.exists():
        accepted, refused = _bootout_each(wait=False)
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
    # A domain that refused still holds the job: name it, not whichever domain
    # a probe finds first (``gui/<uid>`` may be a copy that is still leaving).
    if refused:
        return refused[0]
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
    bootout, so no caller reports a stop that was refused. The bootout is
    waited out, so a ``service enable`` right after it bootstraps instead of
    taking a job that is still leaving for a loaded one. A bootout one domain
    accepted counts as a stop even when another refused it (the gateway is
    gone, so the caller must not go looking for it); the refusal is printed
    with the command that finishes the job.
    """
    if not PLIST_PATH.exists():
        return False
    accepted, refused = _bootout_each(wait=True)
    for domain in refused:
        print(
            f"Warning: launchd refused to boot out {domain}/{LAUNCHD_LABEL}. "
            f"Run: launchctl bootout {domain}/{LAUNCHD_LABEL}",
            file=sys.stderr,
        )
    return bool(accepted)


def disable(on_stop: Callable[[], None] | None = None) -> tuple[bool, list[str], bool] | None:
    """Keep the plist installed but stop the agent loading at login, and stop it
    now: ``launchctl disable`` in every domain, then ``bootout``.

    ``None`` when no plist is installed. Otherwise ``(stopped, skipped,
    booted_out)``.
    ``stopped`` is False when launchd refused the disable in a domain that
    exists (logged; the agent is left running), or when the agent still reads
    as loaded after the bootout settled: :func:`is_loaded` counts only a
    definite "not found" as gone, so a refused bootout or a failed probe is not
    reported as a stop. ``skipped`` names each domain that does not exist (no
    desktop login), where the disable was not recorded: launchd still loads the
    agent there at the next desktop login, so the caller must not report a
    lasting stop. ``booted_out`` is True only when launchd accepted the
    ``bootout``, False when none ran (a refused or unrecorded disable) or it was
    refused. The bootout is waited out, so an ``enable`` right after it never
    sees a job that is still leaving. *on_stop* is called just before the
    ``bootout``, so a caller still knows a stop began when a raise cuts it short.
    """
    if not PLIST_PATH.exists():
        return None
    accepted = False
    skipped: list[str] = []
    for domain in _legacy_domains():
        res = _launchctl("disable", f"{domain}/{LAUNCHD_LABEL}")
        if res.returncode == 0:
            accepted = True
        elif _domain_unavailable(res):
            skipped.append(domain)
        else:
            log.warning(
                "launchctl disable %s/%s refused (rc=%s): %s",
                domain, LAUNCHD_LABEL, res.returncode, (res.stderr or res.stdout).strip(),
            )
            return False, skipped, False
    if not accepted:
        return False, skipped, False
    if on_stop is not None:
        # Before the bootout and its settle wait, so a Ctrl+C there still
        # counts as a begun stop. shortcut: also fires for a job that is not
        # loaded, keeping the mark only if that bootout is interrupted.
        on_stop()
    accepted_out, _refused = _bootout_each(wait=True)
    return not is_loaded(), skipped, bool(accepted_out)


def enable() -> tuple[bool, list[str]] | None:
    """Undo :func:`disable`: clear the override and bootstrap the agent unless it
    is already loaded. ``None`` when no plist is installed. Otherwise
    ``(loaded, skipped)``: ``loaded`` is False when launchd refused to clear the
    override in a domain that exists (logged), or when a ``print`` probe
    answered neither loaded nor "not found", else whether the agent runs
    afterwards (:func:`_running_in`). ``skipped`` names each domain that does not exist (no desktop
    login), where a disabled override, if one was recorded, is still in place."""
    if not PLIST_PATH.exists():
        return None
    skipped: list[str] = []
    for domain in _legacy_domains():
        res = _launchctl("enable", f"{domain}/{LAUNCHD_LABEL}")
        if res.returncode == 0:
            continue
        if _domain_unavailable(res):
            skipped.append(domain)
            continue
        log.warning(
            "launchctl enable %s/%s refused (rc=%s): %s",
            domain, LAUNCHD_LABEL, res.returncode, (res.stderr or res.stdout).strip(),
        )
        return False, skipped
    # A strict probe, unlike is_loaded(): only a definite answer counts either
    # way, so an indeterminate one is a failure rather than a start nobody ran.
    indeterminate = False
    loaded: list[tuple[str, subprocess.CompletedProcess[str]]] = []
    for domain in _legacy_domains():
        res = _launchctl("print", f"{domain}/{LAUNCHD_LABEL}")
        if res.returncode == 0:
            loaded.append((domain, res))
        elif not (_pod_launchd._service_absent(res) or _domain_unavailable(res)):
            indeterminate = True
    if loaded:
        # A pid-less gui/<uid> copy beside a running user/<uid> job is running.
        for domain, res in loaded:
            if (_launchctl_print_value(res.stdout or "", "pid") or "").isdigit():
                return True, skipped
        return _running_in(*loaded[0]), skipped
    if indeterminate:
        return False, skipped
    domain, load_res = _bootstrap()
    return load_res.returncode == 0 and _running_in(domain), skipped


def _running_in(domain: str, printed: subprocess.CompletedProcess[str] | None = None) -> bool:
    """Whether launchd runs the agent in ``domain``: its ``launchctl print``
    names a numeric ``pid``. A loaded job whose program exits at once has none.
    Re-read for :data:`_START_SETTLE_SECS`, since launchd spawns a job it has
    just bootstrapped asynchronously; ``printed`` is a read already made."""
    deadline = time.monotonic() + _START_SETTLE_SECS
    res = printed or _launchctl("print", f"{domain}/{LAUNCHD_LABEL}")
    while True:
        pid = _launchctl_print_value(res.stdout or "", "pid") if res.returncode == 0 else None
        if pid is not None and pid.isdigit():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_BOOTOUT_POLL_SECS)
        res = _launchctl("print", f"{domain}/{LAUNCHD_LABEL}")


def _disabled_in(domain: str) -> bool | None:
    """Whether ``launchctl print-disabled <domain>`` lists our label as disabled;
    ``None`` when launchd did not answer. Newer macOS prints ``=> disabled`` /
    ``=> enabled``, older ``=> true`` / ``=> false``; an unlisted label is enabled."""
    res = _launchctl("print-disabled", domain)
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        name, sep, value = line.strip().partition("=>")
        if sep and name.strip() == f'"{LAUNCHD_LABEL}"':
            return value.strip() in ("disabled", "true")
    return False


def _login_start_line() -> str:
    """One line saying whether the agent loads at the next login, or empty when
    no plist is installed."""
    if not PLIST_PATH.exists():
        return ""
    disabled = _disabled_in(_pod_launchd.domain())
    if disabled is None:
        return "Starts at the next login: unknown (launchctl print-disabled did not answer)\n"
    if disabled:
        return "Starts at the next login: no (disabled). To turn it back on: kirocrew service enable\n"
    return "Starts at the next login: yes. To keep it stopped: kirocrew service disable\n"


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


def is_running() -> bool:
    """True when launchd runs the agent with a pid in a domain :func:`install` uses.

    Each domain is named, as in :func:`is_loaded`, so SSH sees a ``gui/<uid>``
    job that :func:`is_up`'s caller-domain ``list`` misses. A job printed with no
    ``pid`` (crash-looping, throttled) is not running. Any other answer than a
    print or a definite absence counts as running, so the data-home proof
    ``service disable`` asks for fails closed.
    """
    if not PLIST_PATH.exists():
        return False
    for domain in _legacy_domains():
        res = _launchctl("print", f"{domain}/{LAUNCHD_LABEL}")
        if _pod_launchd._service_absent(res) or _domain_unavailable(res):
            continue
        if res.returncode != 0 or _launchctl_print_value(res.stdout, "pid") is not None:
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
    line = _login_start_line()
    if (notes or line) and block and not block.endswith("\n"):
        block += "\n"
    return block + line + notes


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
