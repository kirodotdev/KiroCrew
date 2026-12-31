"""``kirocrew service``, ``kirocrew sandbox`` and ``kirocrew logs``: the installed service unit.

``_service_cmd`` and ``_sandbox_cmd`` hand install, uninstall and status to
:mod:`kiro_crew.service.controller` and audit each change; ``_logs_cmd`` tails the gateway log
from the journal, the launchd log or the data home's ``gateway.log`` (``_tail_log_file`` follows
that file where no ``tail`` runs).

Split out of ``kiro_crew.cli_server``, which stays the import path and the patch target: every
name here is reached as ``kiro_crew.cli_server.<name>``, and a patch through that facade
reaches this module (``kiro_crew._facade_mirror``). Nothing here imports the facade, so these
commands run without the session, context, task-runner and vector-memory modules the facade's
``gateway`` and ``run`` commands import.
"""

from __future__ import annotations

import argparse
import codecs
import io
import os
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.config.loader import config_dir
from kiro_crew.port_resolution import resolve_client_port
from kiro_crew.sel import sel
from kiro_crew.service import controller as service_controller
from kiro_crew.service import linux as svc_linux
from kiro_crew.service import macos as svc_macos
from kiro_crew.service.common import SERVICE_NAME, Platform, current_platform
from kiro_crew.subprocess_utf8 import UTF8_TEXT


def _service_cmd(args: argparse.Namespace) -> int:
    """Dispatch ``kirocrew service {install,uninstall,status,disable,enable}``.

    Wraps :mod:`kiro_crew.service.controller` so that platform detection
    and the underlying systemctl/launchctl calls live there. The CLI
    layer only handles argument parsing, audit logging, and exit codes.
    """
    action = getattr(args, "service_action", None)
    if action == "install":
        # True / False for --headless / --no-headless, None for neither (keep).
        headless = getattr(args, "headless", None)
        rc = service_controller.install_service(headless=headless)
        sel().log_api_access(
            caller="cli",
            operation="service_install",
            outcome="allowed" if rc == 0 else "error",
            source="cli",
            resources=f"rc={rc} headless={'keep' if headless is None else int(headless)}",
        )
        return rc
    if action == "uninstall":
        rc = service_controller.uninstall_service()
        sel().log_api_access(
            caller="cli",
            operation="service_uninstall",
            outcome="allowed" if rc == 0 else "error",
            source="cli",
            resources=f"rc={rc}",
        )
        return rc
    if action == "status":
        rc = service_controller.service_status()
        sel().log_api_access(
            caller="cli",
            operation="service_status",
            outcome="allowed" if rc == 0 else "error",
            source="cli",
            resources=f"rc={rc}",
        )
        return rc
    if action in ("disable", "enable"):
        if action == "disable":
            from kiro_crew import kept_grants

            # The mark reaches a running gateway only when it uses this data home.
            # That is proven live, by this user's gateway on the port this home
            # records (``port_in_this_home``), never from the environment: sudo,
            # another KIROCREW_HOME and a home set in the unit's overrides file all
            # fail the proof. A missed mark would let its grants come back. It
            # must also be the process the service runs (its main pid or
            # launcher), so a foreground gateway of this home cannot vouch for a
            # service that runs on another data home.
            # Every installed definition is also read for the home it runs on
            # (unit file, drop-ins, overrides file or plist), never from this
            # shell's environment: disable acts on every scope, and a scope that
            # is crash-looping has no listener to prove even while another scope
            # is up. One that cannot be read, or runs on another home, is
            # refused, so a crash-looping unit can still be disabled from its
            # own home.
            refusal = service_controller.unit_home_refusal(config_dir())
            if refusal is None and service_controller.is_service_up():
                if not (
                    kept_grants.port_in_this_home(resolve_client_port(None))
                    and kept_grants.port_is_the_service(resolve_client_port(None))
                ):
                    refusal = (
                        f"❌ Could not confirm the running service uses this data home "
                        f"({config_dir()}), so a stop from here would leave its kept YOLO and "
                        "chat trust on. Run kirocrew service disable as the account the "
                        "service runs as, without sudo, with the KIROCREW_HOME it uses. "
                        "Nothing was stopped."
                    )
            if refusal:
                print(refusal, file=sys.stderr)
                sel().log_api_access(
                    caller="cli",
                    operation="service_disable",
                    outcome="denied",
                    source="cli",
                    resources="rc=1 reason=home_unconfirmed",
                )
                return 1
            earlier = (kept_grants.kept_dir() / kept_grants.USER_STOP_FILE).exists()
            marked = kept_grants.mark_user_stop("service_disable")
            begun: list[bool] = []
            try:
                rc, stop_ran = service_controller.disable_service(lambda: begun.append(True))
            except BaseException:
                # Ctrl+C before any stop was sent (the sudo prompt): the gateway
                # runs on. Once a stop was sent it may still land, so keep it.
                if marked and not earlier and not begun:
                    kept_grants.withdraw_user_stop()
                raise
            # Keep a new mark only when a stop ended a running gateway, whatever
            # the exit code; a refused disable or stop, or a unit that was
            # already stopped, leaves the gateway as it was.
            if marked and not earlier and not stop_ran:
                kept_grants.withdraw_user_stop()
            elif stop_ran:
                # A gateway started by hand can hold this home's lock while the
                # unit crash-loops in ``activating``: the stop "ran" but ended
                # nothing the mark is for. Take back a mark this call wrote and
                # exit 1 naming the holder, as ``kirocrew stop`` does.
                from kiro_crew import cli_server_stop

                try:
                    cli_server_stop._refuse_if_gateway_outlived_service_stop()
                except SystemExit:
                    if marked and not earlier:
                        kept_grants.withdraw_user_stop()
                    # The unit was disabled and stopped, so record it before
                    # the exit, as ``_stop`` writes its row before this check.
                    sel().log_api_access(
                        caller="cli",
                        operation="service_disable",
                        outcome="error",
                        source="cli",
                        resources=f"rc={rc} reason=gateway_outlived_service_stop",
                    )
                    raise
        else:
            rc = service_controller.enable_service()
        sel().log_api_access(
            caller="cli",
            operation=f"service_{action}",
            outcome="allowed" if rc == 0 else "error",
            source="cli",
            resources=f"rc={rc}",
        )
        return rc
    print("Usage: kirocrew service {install|uninstall|status|disable|enable}", file=sys.stderr)
    return 2


def _sandbox_cmd(args: argparse.Namespace) -> int:
    """Dispatch ``kirocrew sandbox {install-profile,remove-profile,status}``.

    Mirrors :func:`_service_cmd`: platform detection and the privileged calls
    live in :mod:`kiro_crew.service.controller`, and this layer only parses
    arguments, writes the audit record, and returns an exit code.

    Installing an AppArmor profile is a privileged, security-relevant change to
    the host, so it is audited exactly like a service install.
    """
    action = getattr(args, "sandbox_action", None)
    path = getattr(args, "path", None)
    if action == "install-profile":
        rc = service_controller.install_launcher_profile(path)
        sel().log_api_access(
            caller="cli",
            operation="sandbox_profile_install",
            outcome="allowed" if rc == 0 else "error",
            source="cli",
            resources=f"rc={rc} path={path or '$APPIMAGE'}",
        )
        return rc
    if action == "remove-profile":
        rc = service_controller.remove_launcher_profile()
        sel().log_api_access(
            caller="cli",
            operation="sandbox_profile_remove",
            outcome="allowed" if rc == 0 else "error",
            source="cli",
            resources=f"rc={rc}",
        )
        return rc
    if action == "status":
        # Read-only, so no audit record — it changes nothing and is expected to
        # be polled by the desktop app on every launch.
        return service_controller.sandbox_profile_status(path)
    print(
        "Usage: kirocrew sandbox {install-profile|remove-profile|status}",
        file=sys.stderr,
    )
    return 2


def _logs_cmd(args: argparse.Namespace) -> None:
    """Tail gateway logs from the most appropriate source.

    Order of preference:
      1. the USER journal (``journalctl --user``) when the per-user unit — the
         SELinux remedy's gateway — is the one running, or the only one installed
      2. systemd journal (if the system service is installed on Linux, or still
         runs after its unit file was removed)
      3. launchd stdout file (macOS)
      4. ``~/.kiro/crew/gateway.log`` (foreground gateway)
    """
    follow = bool(getattr(args, "follow", False))
    lines = int(getattr(args, "lines", 100))
    plat = current_platform()
    unit = f"{SERVICE_NAME}.service"

    # Audit before any os.execvp branch — the exec replaces this process
    # so a post-exec audit call would never run.
    sel().log_api_access(
        caller="cli",
        operation="logs",
        outcome="allowed",
        source="cli",
        resources=f"follow={follow} lines={lines} platform={plat.value}",
    )

    # A unit of ours the manager still runs after its file was removed and the
    # manager reloaded (LoadState=not-found) counts in its scope, so its journal
    # is read exactly as while the file is in place.
    system_unit = plat == Platform.SYSTEMD and (
        svc_linux.UNIT_PATH.exists() or svc_linux.system_unit_runs_without_unit_file()
    )
    user_unit = plat == Platform.SYSTEMD and (
        svc_linux.user_unit_installed() or svc_linux.user_unit_active()
    )
    # A gateway running as the per-user unit (what the SELinux refusal hands the
    # operator) logs to the account's OWN journal, which the system-scope arm
    # below never opens — and that arm always execs or exits once the system unit
    # counts, so on a host where a stopped system unit was left beside the
    # running user unit it would tail the dead unit's journal. The user journal
    # therefore goes first whenever its unit is the running one (or the only
    # one). `journalctl --user` reads it without privilege, so there is no sudo
    # rung here: an empty probe means the user journal holds nothing readable
    # (no persistent journal, or none for this unit yet), and the next source is
    # the honest fallback rather than a password prompt. `--quiet` matters: a
    # journal with no matching entries prints `-- No entries --` on STDOUT with
    # exit 0 (systemd 252), which would pass the emptiness check and exec a tail
    # of nothing; quiet suppresses that notice so an empty journal reads empty.
    scopes: list[list[str]] = []
    if user_unit and (not system_unit or svc_linux.user_unit_active()):
        scopes.append(["--user"])
    if system_unit:
        scopes.append([])
    for scope in scopes:
        # Try journalctl unprivileged first — for the system journal it works
        # if the user is in the `systemd-journal` or `adm` group. Only fall
        # back to sudo journalctl if the unprivileged probe returns no rows.
        # Without this fall-through, `kirocrew logs` would hang on hosts
        # without passwordless sudo, which is a surprising failure mode for a
        # read-only log-viewer.
        base = ["journalctl", *scope, "--no-pager", "-u", unit, "-n", str(lines)]
        try:
            probe = subprocess.run(
                ["journalctl", *scope, "--quiet", "-u", unit, "-n", "1", "--no-pager"],
                capture_output=True,
                check=False,
                **UTF8_TEXT,
            )
        except FileNotFoundError:
            # A host can carry `systemctl` without `journalctl` (a slim
            # container). No journal is readable there, with sudo or without,
            # so the log file is the next source.
            break
        if probe.returncode == 0 and probe.stdout.strip():
            if follow:
                base.append("-f")
            os.execvp("journalctl", base)
        if scope:
            continue  # the user journal has no sudo rung
        # Refuse to invoke sudo without a TTY: in non-interactive
        # contexts (cron, piped scripts, systemd ExecStartPre) the sudo
        # password prompt would block forever with no way to cancel.
        if not sys.stdin.isatty():
            print(
                "👻 Insufficient permissions to read the journal without sudo, "
                "and stdin is not a TTY so sudo can't prompt.\n"
                "   Add your user to the `systemd-journal` or `adm` group, or run:\n"
                f"   sudo journalctl -u {unit} -f",
                file=sys.stderr,
            )
            sys.exit(1)
        # Fall back to sudo journalctl. `--no-pager` prevents the pager
        # (`less`) from taking over after exec, which behaves badly in
        # piped/non-interactive contexts.
        sudo_cmd = ["sudo", *base]
        if follow:
            sudo_cmd.append("-f")
        os.execvp("sudo", sudo_cmd)

    # Both guards mirror checks the systemd arm above already makes on its own
    # branch. current_platform() returns LAUNCHD for any macOS host whether or
    # not the agent is installed, so without PLIST_PATH this arm captures `logs`
    # even when the gateway runs in the foreground; and a 0-byte STDOUT_LOG from
    # an install that never started the agent still satisfies exists().
    #
    # Either miss is silent and total: this arm os.execvp()s, so there is no
    # fall-through to the config_dir() log below and `kirocrew logs` exits 0
    # having printed nothing.
    if (
        plat == Platform.LAUNCHD
        and svc_macos.PLIST_PATH.exists()
        and svc_macos.STDOUT_LOG.exists()
        and svc_macos.STDOUT_LOG.stat().st_size > 0
    ):
        cmd = ["tail", "-n", str(lines)]
        if follow:
            cmd.append("-f")
        cmd.append(str(svc_macos.STDOUT_LOG))
        os.execvp("tail", cmd)

    fallback = config_dir() / "gateway.log"
    if not fallback.exists():
        print(
            "👻 No gateway logs found. Either install the service "
            "(`kirocrew service install`) or start the gateway "
            "(`kirocrew gateway`).",
            file=sys.stderr,
        )
        sys.exit(1)
    if plat == Platform.UNSUPPORTED:
        try:
            _tail_log_file(fallback, lines, follow)
        except OSError as exc:
            print(
                f"Unable to read gateway log: {exc}. "
                "Check file access or retry `kirocrew logs` if the log is rotating.",
                file=sys.stderr,
            )
            sys.exit(1)
        return
    cmd = ["tail", "-n", str(lines)]
    if follow:
        cmd.append("-F")  # by name: the gateway renames this file when it rotates it
    cmd.append(str(fallback))
    os.execvp("tail", cmd)


def _tail_log_file(path: Path, lines: int, follow: bool) -> None:
    """Follow the log by name, allowing the writer to rotate it during reads.

    Log text can quote values another process chose, so it reaches the terminal through
    ``streamed_terminal_text``: control codes other than colour are dropped, and a code
    the end of a read cuts off waits for the next read.
    """
    from kiro_crew.terminal_safe import streamed_terminal_text

    identity: tuple[int, int] | None = None
    offset = 0
    first = True
    held = ""
    decoder = io.IncrementalNewlineDecoder(
        codecs.getincrementaldecoder("utf-8")(errors="replace"), translate=True
    )
    try:
        while True:
            try:
                fd = platform_compat.open_file_for_shared_read(path)
            except FileNotFoundError:
                if not follow:
                    raise
            else:
                with os.fdopen(fd, "rb") as log:
                    info = os.fstat(log.fileno())
                    current_identity = (info.st_dev, info.st_ino)
                    if current_identity != identity or info.st_size < offset:
                        offset = 0
                        decoder.reset()
                        held = ""
                    if first:
                        data = b"".join(deque(log, maxlen=abs(lines)))
                        first = False
                    else:
                        log.seek(offset)
                        data = log.read()
                    offset = log.tell()
                    identity = current_identity
                # Close before output or sleep can block. Rotation after open
                # is picked up by name on the next poll, without a retry loop.
                shown, held = streamed_terminal_text(
                    held, decoder.decode(data, final=not follow), end=not follow
                )
                sys.stdout.write(shown)
                sys.stdout.flush()
            if not follow:
                return
            time.sleep(0.2)
    except KeyboardInterrupt:
        return
