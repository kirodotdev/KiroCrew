"""``kirocrew service install`` on Linux, and the AppArmor profiles it attaches.

Writes the unit and the operator-editable overrides file as root, refuses a host
that systemd did not boot, one where SELinux proves the system unit cannot start
(:func:`selinux_refusal`, whose remedy embeds a rendered user unit) and one whose
account already has our unit enabled or running in its own manager
(:func:`user_unit_refusal`, which prints the cleanup and disables nothing) and one
whose data home a gateway started by hand already serves
(:mod:`kiro_crew.service.running_gateway`), enables and starts the service (:func:`install`), turns linger on for the unit's account
(:func:`enable_service_account_linger`), and installs or removes the userns
AppArmor profiles for the service and for a directly launched app. Imports
:mod:`kiro_crew.service.linux_unit` and :mod:`kiro_crew.service.linux_systemctl`.

Part of the :mod:`kiro_crew.service.linux` family: callers and tests reach every name
through that facade, which keeps the module's patch seams whole
(:mod:`kiro_crew._facade_mirror`). In the docstrings and comments below, "this module"
means that family and "the module docstring" means the facade's, which carries the
systemd 219 commitment and the sudo scope.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
from pathlib import Path

from kiro_crew.platform_compat import trusted_system_bin
from kiro_crew.service import apparmor, running_gateway, selinux
from kiro_crew.service.common import SERVICE_NAME, kirocrew_bin, service_attach_path
from kiro_crew.service.linux_systemctl import (
    ServiceInstallError,
    _loaded_property,
    _privilege_prefix,
    _require_privilege,
    _sudo_run,
    _systemctl,
    _unit_state,
    _UnitState,
    user_unit_cleanup,
)
from kiro_crew.service.linux_unit import (
    _ENV_FILE_TEMPLATE,
    _SYSTEMD_BOOTED_DIR,
    ENV_DIR,
    ENV_FILE_PATH,
    UNIT_PATH,
    USER_UNIT_SUBDIR,
    _current_uid,
    _current_user,
    _home_for_user,
    _linger_enabled,
    _unit_program,
    render_unit,
)

# The family logs under the facade's name, the one log filters and caplog read.
log = logging.getLogger("kiro_crew.service.linux")


def _sudo_install_stdin(contents: str, dest: Path, mode: str) -> subprocess.CompletedProcess[str]:
    """Run ``install -m <mode> -o root -g root /dev/stdin <dest>`` as root, with
    *contents* as UTF-8 on a pipe.

    Root reads the bytes from the pipe, never from a path on its command line.
    A user-owned temp file named there could be renamed over by any process of
    the same account between the write and the copy, so root would install
    bytes this module never rendered.
    """
    # Strict first: a path byte that is not UTF-8 raises here, before anything
    # runs. Past this check ``errors="replace"`` only touches the diagnostics.
    contents.encode("utf-8")
    return subprocess.run(
        [
            *_privilege_prefix(),
            "install",
            "-m",
            mode,
            "-o",
            "root",
            "-g",
            "root",
            "/dev/stdin",
            str(dest),
        ],
        input=contents,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _write_unit_via_sudo(contents: str) -> subprocess.CompletedProcess[str]:
    """Write the unit file at ``UNIT_PATH`` via ``sudo install``.

    ``sudo install -m 0644 -o root -g root`` places it with the correct
    ownership and mode in a single step, reading the text from a pipe
    (:func:`_sudo_install_stdin`), so a SIGINT or crash mid-write never leaves
    a partly written staging file behind.
    """
    return _sudo_install_stdin(contents, UNIT_PATH, "0644")


def _install_file_via_sudo(contents: str, dest: Path, mode: str = "0644") -> None:
    """Place ``contents`` at ``dest`` as root, like the unit write.

    Same escalation path as the unit file — no second mechanism, and no kirocrew
    or LLM-influenced code runs under sudo; only ``install`` is invoked, and it
    reads the bytes from a pipe rather than a path the user can write.
    """
    res = _sudo_install_stdin(contents, dest, mode)
    if res.returncode != 0:
        raise ServiceInstallError((res.stderr or res.stdout).strip())


def _sudo_capture(*argv: str) -> tuple[int, str]:
    """Run one privileged command, returning ``(rc, combined output)``.

    Needed for the AppArmor enforcement check: it must run under sudo (an
    unconfined user cannot aa_change_onexec into a named profile, and aa-exec
    does not fail loudly when it cannot transition) AND its exit code is the
    answer rather than an error, so it cannot use the raising helper.

    The check runs a trusted ``python3`` as root on the ``sudo kirocrew service
    install`` path, so it starts from the fixed root-owned directory
    ``/`` rather than the operator's working directory, and with every
    ``PYTHON*`` variable removed from the environment it inherits. The probe
    also passes ``-I``; these two keep the same guarantee should any other
    child in the chain read the working directory or those variables.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    res = _sudo_run(*argv, cwd=_PROBE_CWD, env=env)
    return (res.returncode, (res.stderr or "") + (res.stdout or ""))


# Where the privileged enforcement probe starts. Root-owned and not writable by
# an ordinary user, unlike whatever directory the operator ran the install from.
_PROBE_CWD = "/"


def _sudo_run_checked(*argv: str) -> None:
    """Run one privileged command, raising on a non-zero exit."""
    res = _sudo_run(*argv)
    if res.returncode != 0:
        raise ServiceInstallError((res.stderr or res.stdout).strip())


def _seed_env_file() -> None:
    """Create the operator-editable overrides file if it does not already exist.

    Create-if-absent is the whole contract: a re-install must never clobber an
    operator's edits (the value they set here is precisely what survives a
    re-install, unlike the baked ``Environment=`` snapshot). Best-effort — the
    unit references it with ``EnvironmentFile=-`` so a seeding failure is
    non-fatal and simply leaves the baked defaults in force, and install() must
    proceed to daemon-reload/restart regardless.

    Existence is probed through a PRIVILEGED ``test -e``, never
    ``Path.exists()``: a pre-existing root-owned ``/etc/kirocrew`` with a
    restrictive mode makes ``Path.exists()`` raise ``PermissionError`` under the
    invoking (non-root) user on Python 3.12, which would abort the install. The
    whole body is wrapped so any unexpected error degrades to a warning.
    """
    try:
        # rc 0 => the file already exists (privileged stat sees through a
        # root-only directory); leave whatever is there untouched.
        if _sudo_run("test", "-e", str(ENV_FILE_PATH)).returncode == 0:
            return
        _sudo_run("mkdir", "-p", str(ENV_DIR))
        # 0644: readable so an operator can inspect it, root-owned so an
        # unprivileged process cannot rewrite the service's environment.
        _install_file_via_sudo(_ENV_FILE_TEMPLATE, ENV_FILE_PATH, mode="0644")
    except (ServiceInstallError, OSError):
        log.warning("Could not seed %s; the service uses baked defaults", ENV_FILE_PATH)


def _env_file_is_untouched_seed() -> bool:
    """True only when the overrides file still holds our exact seed template.

    Uninstall uses this to decide whether the file is ours to delete. Any
    difference — an operator edit, a file they pre-provisioned before install,
    or an unreadable file — returns False so their configuration is left intact.
    """
    try:
        return ENV_FILE_PATH.read_text(encoding="utf-8") == _ENV_FILE_TEMPLATE
    except (OSError, UnicodeDecodeError):
        # Not UTF-8 means an operator wrote it (our seed is ASCII): theirs to keep.
        return False


def _user_scope_remedy(*, headless: bool = False) -> str:
    """The commands that stand up a working per-user unit on this host.

    Shared by :func:`selinux_refusal` and :func:`selinux_start_failure_hint` so
    the operator gets the same verified sequence either way.

    **Every path and account is spelled out, none taken from the pasting
    shell.** A user unit has no ``User=``: it runs as whichever manager loads
    it. ``service install`` runs under ``sudo``, so ``~`` and ``$USER`` in the
    reader's shell would name root, and the unit would run agent tools as root,
    the invariant :func:`install` enforces by refusing ``User=root``.

    Both paths go through :func:`shlex.quote` because the lines are pasted
    verbatim: a home with a space would word-split and put the unit somewhere
    systemd never reads.
    """
    unit_body = render_unit(user_scope=True, headless=headless)
    user = _current_user()
    home = _home_for_user(user) if user else str(Path.home())
    account = user or "<the service account>"
    unit_dir = shlex.quote(str(Path(home) / USER_UNIT_SUBDIR))
    unit_file = shlex.quote(str(Path(home) / USER_UNIT_SUBDIR / UNIT_PATH.name))
    return (
        f"   Run the next four commands AS {account} — a user unit carries no\n"
        f"   User=, so it runs as whichever account's manager loads it. Loading it\n"
        f"   from a root shell (the shell you are probably in, since `service\n"
        f"   install` needs sudo) would run the agent as ROOT, which this installer\n"
        f"   otherwise refuses outright. `sudo -u {account}` is NOT enough — it\n"
        f"   creates no session, so `systemctl --user` cannot reach that account's\n"
        f"   manager. Get a real session first, e.g. `machinectl shell {account}@`,\n"
        f"   or just log in as {account}.\n"
        f"\n"
        f"     mkdir -p {unit_dir}\n"
        f"     cat > {unit_file} <<'KIROCREW_UNIT'\n"
        f"{unit_body}"
        f"KIROCREW_UNIT\n"
        f"     systemctl --user daemon-reload\n"
        f"     systemctl --user enable --now {SERVICE_NAME}.service\n"
        f"\n"
        f"   Then, back in a root shell — this one step needs privilege, and takes\n"
        f"   the account name explicitly so it cannot land on the wrong user:\n"
        f"\n"
        f"     loginctl enable-linger {shlex.quote(account)}\n"
        f"\n"
        f"   Manage it with `systemctl --user status|restart {SERVICE_NAME}` and\n"
        f"   `journalctl --user -u {SERVICE_NAME} -f`. `kirocrew service "
        f"status|uninstall`\n"
        f"   report and remove it as the user scope — run them as {account}, not\n"
        f"   under sudo, since a root shell cannot reach that account's manager."
    )


def selinux_refusal(reason: str, *, headless: bool = False) -> str:
    """Operator-facing refusal for a system unit SELinux proves cannot start.

    A refusal rather than a warning because everything after this point is
    destructive to no purpose: install would write the unit, ``enable`` it, fail
    at the first ``systemctl restart``, and leave a unit enabled that crash-loops
    at every boot until it exhausts ``StartLimitBurst``. Stopping before the
    first write leaves the host exactly as it was found.

    The remedy embeds a ready-to-paste user unit rendered by :func:`render_unit`,
    not prose describing one: the operator's working unit then carries the same
    ``ExecStart`` and the same baked environment as the unit we would have
    installed, and cannot drift from it as this module changes.
    """
    return (
        f"Refusing to install a system service that cannot start on this host.\n"
        f"   {reason}.\n"
        f"\n"
        f"   This is SELinux type enforcement, not a broken file. The binary is\n"
        f"   perfectly ordinary — it exists, it is executable, and `test -x` on\n"
        f"   it succeeds; the policy's execute check is the only thing that\n"
        f"   fails, and nothing short of asking the policy reveals it. A unit at\n"
        f"   {UNIT_PATH} would fail every start with\n"
        f"   status=203/EXEC until it hit its restart limit.\n"
        f"\n"
        f"   A per-user unit is not subject to this: the per-user systemd manager\n"
        f"   does not run in PID 1's domain, so it is allowed to execute a binary\n"
        f"   under $HOME.\n"
        f"\n"
        f"{_user_scope_remedy(headless=headless)}\n"
        f"\n"
        f"   Installing kirocrew outside $HOME (onto a system-labelled path such\n"
        f"   as /usr/local/bin) also resolves it. Relocating only the LAUNCHER\n"
        f"   does not: whatever systemd execs still runs in PID 1's domain, so\n"
        f"   the next execve of the binary under $HOME is denied identically."
    )


def user_unit_refusal(state: _UnitState) -> str:
    """Operator-facing refusal when the account's own manager has our unit enabled
    or running (:attr:`_UnitState.starts_gateway`), with the cleanup that takes it
    out (:func:`user_unit_cleanup`).

    A refusal rather than a warning for the same reason :func:`selinux_refusal`
    is one: writing the system unit would leave two units of ours enabled for one
    data home, and `service install` reporting success while the user unit still
    runs is what hides the contention until the next boot. Nothing is disabled
    here: the user unit may be the gateway the operator chose on a host where the
    system unit cannot start. The text never offers `kirocrew service uninstall`
    as the way to keep the user unit: that verb removes our unit in both scopes.
    """
    state_words = f"{state.active} ({state.sub})" if state.sub else state.active
    enabled = "enabled" if state.enabled else "not enabled"
    where = f" from {state.fragment}" if state.fragment else ""
    cleanup = "".join(f"     {line}\n" for line in user_unit_cleanup(state).splitlines())
    return (
        f"Refusing to install the system service while this account's own systemd\n"
        f"   manager holds {SERVICE_NAME}.service{where}: {state_words}, {enabled}.\n"
        f"\n"
        f"   Both units would start a gateway for the same data home, and only one\n"
        f"   can hold the gateway lock: the unit that starts second exits with the\n"
        f"   live-holder refusal, and a user unit written by an older build or by\n"
        f"   hand restarts into it every RestartSec for as long as the other gateway\n"
        f"   runs. Nothing was written, and the user unit was not touched.\n"
        f"\n"
        f"   To run the gateway as the system service instead, take the user unit\n"
        f"   out first, as this account (not under sudo), then re-run\n"
        f"   `kirocrew service install`:\n"
        f"\n"
        f"{cleanup}"
        f"\n"
        f"   To keep the user unit instead, leave the system unit alone: `kirocrew\n"
        f"   service status|restart` already reach the user unit as the user scope.\n"
        f"   (`kirocrew service uninstall` removes our unit in BOTH scopes, so it is\n"
        f"   not the way to keep one of them.)"
    )


def _running_gateway_refusal(user: str) -> str | None:
    """Refusal text when a gateway outside the system unit holds the lock of the
    data home the unit would use (:func:`running_gateway.refusal`), else ``None``.

    Nothing is refused when the overrides file or a drop-in changes a home variable, the
    account, the command or the mounts the unit sees, or cannot be read: its home is unknown.
    """
    # On disk too: systemd loads no drop-in for a unit that is not installed yet.
    sources = [str(ENV_FILE_PATH), *map(str, Path(f"{UNIT_PATH}.d").glob("*.conf"))]
    sources += (_loaded_property("DropInPaths", user=False) or "").split()
    moves_home = r"^(?!\s*[#;]).*\b(KIROCREW_)?HOME\b"
    moves_home += r"|^\s*(Environment\s*=\s*$|ProtectHome\s*=\s*tmpfs|(EnvironmentFile|User"
    moves_home += r"|ExecStart|Root\w+|Bind\w*Paths|MountImages|TemporaryFileSystem)\s*=)"
    for source in sources:
        try:
            text = Path(source).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        except OSError:
            return None
        if re.search(moves_home, text, re.MULTILINE):
            return None
    return running_gateway.refusal(
        _home_for_user(user), running_gateway.in_system_unit, account=user
    )


def selinux_start_failure_hint() -> str:
    """SELinux context to append when the unit was written but would not start.

    The pre-flight checks only the file systemd ``execve``s, so a
    ``KIROCREW_SERVICE_BIN`` wrapper that later runs a binary under ``$HOME``
    passes it and still fails (exit 126, not ``203/EXEC``). Rather than guess at
    a wrapper's contents (see :mod:`kiro_crew.service.selinux`), SELinux is
    named here, where the unit has actually failed.

    Only the HYPOTHESIS and the command that settles it, NOT the remedy
    :func:`selinux_refusal` prints: this fires on every failed restart on every
    enforcing host, so a port conflict must not get a pasteable unit for a
    denial nobody observed. Empty when SELinux is not enforcing.
    """
    if not selinux.is_enforcing():
        return ""
    return (
        f"\n\nSELinux is enforcing here, which is one common cause of a unit that\n"
        f"   installs and then will not start. This is a hypothesis, not a finding:\n"
        f"   the pre-flight found no proven denial for {kirocrew_bin()}, but it only\n"
        f"   checks the file systemd execs and the interpreter its shebang names, so\n"
        f"   if that file is a wrapper, whatever IT runs is not covered. Settle it\n"
        f"   with:\n"
        f"\n"
        f"     sudo ausearch -m avc -ts recent\n"
        f"\n"
        f"   An `avc: denied {{ execute }}` naming the gateway binary means no system\n"
        f"   unit can work on this host. The per-user remedy is in\n"
        f'   docs/guides/install.md, "SELinux-enforcing hosts with kirocrew under\n'
        f'   $HOME". No such denial means this failure is something else.'
    )


def install(*, headless: bool = False) -> apparmor.ProfileOutcome:
    """Write the unit file and enable+start the service. Idempotent.

    ``headless`` renders the unit that starts the gateway with ``--headless``
    (:func:`render_unit`), and the unit the SELinux refusal prints.

    Calls ``sudo`` to write the unit and run ``systemctl``; its password prompt
    appears on the user's terminal. No kirocrew / LLM / agent code runs under
    sudo (the module docstring lists every escalated program).

    Raises :class:`ServiceInstallError` with a human-readable message, which
    the CLI prints instead of a CalledProcessError. A host without
    ``/run/systemd/system`` is refused before the first ``sudo``.

    Returns the AppArmor profile outcome. The profile is installed BEFORE the
    unit starts: the kernel applies it at the launcher's ``execve()``, so a later
    load would leave the first gateway unprofiled and agent spawns failing
    closed until the next restart.
    """
    # Asked before anything else, so the refusal comes with no sudo prompt and
    # nothing written. `systemctl` on PATH is all that makes the platform
    # SYSTEMD, and a container whose PID 1 is something else still ships it;
    # without a system manager the unit written below could never start, and
    # the first point that notices is `daemon-reload`, after the root-owned
    # unit and overrides file are already in place.
    if not _SYSTEMD_BOOTED_DIR.is_dir():
        raise ServiceInstallError(
            f"systemd is not running as this host's init system (no {_SYSTEMD_BOOTED_DIR}),\n"
            "   so a system unit could never start here. This is typical of a container\n"
            "   whose PID 1 is something else, or of WSL without systemd. Nothing was\n"
            "   written. Run `kirocrew gateway` under this host's own supervisor or boot\n"
            "   script instead, with KIROCREW_SUPERVISED=1 in its environment for the\n"
            "   automatic loop-stall budget of a managed service."
        )

    # Fail early and cleanly if we cannot escalate: without this the first
    # `sudo` call raises FileNotFoundError, which controller.install_service
    # does not catch, so the CLI prints a traceback instead of the reason.
    _require_privilege()

    user = _current_user()
    if not user:
        raise ServiceInstallError(
            "Could not determine current user (USER and LOGNAME both unset, and "
            "this process's uid has no passwd entry). Set $USER and re-run."
        )
    # Never render a root-run agent. The gateway imports MCP / LLM / agent code,
    # and the module invariant is that it runs as the invoking human, never
    # root. When invoked as bare root (a root login, `sudo` with no SUDO_USER,
    # or uid 0 with USER and LOGNAME unset) `user` resolves to "root"; refuse
    # rather than write a `User=root` unit that would run untrusted tools with
    # host-wide root. The operator picks a real account via `sudo -u <user>` /
    # `SUDO_USER` / `$USER`.
    if user == "root":
        raise ServiceInstallError(
            "Refusing to install a service that runs the agent as root. The "
            "gateway runs untrusted tools and must run as a normal user. Re-run "
            "as that user (e.g. via their login, or `sudo -u <user> kirocrew "
            "service install`), or set $USER to a non-root account."
        )

    # An AppImage runs from a per-launch mount under /tmp that is removed when
    # the app exits, so a unit naming it fails 203/EXEC from then on, and another
    # account could recreate the folder for systemd to run as this user.
    # Deferred: the facade serves every module-level name of this family.
    from kiro_crew.service.common import _in_mount, service_exec_path

    # Looked up once: the unit below is rendered from this same answer, and the
    # check reads the program render_unit writes to ExecStart.
    bin_path = kirocrew_bin()
    program = _unit_program(service_exec_path(bin_path), _current_uid(user))
    if _in_mount(program):
        raise ServiceInstallError(
            f"Refusing to install a service that runs {program}: it is inside the\n"
            "   AppImage's temporary mount, which goes away when the app exits.\n"
            "   Nothing was written. Install the kirocrew CLI to a lasting place\n"
            "   (see the install guide) and run its `service install`, or set\n"
            "   KIROCREW_SERVICE_BIN to a kirocrew launcher outside that mount."
        )

    # Last gate before anything is written: on an SELinux-enforcing host whose
    # kirocrew lives under $HOME, PID 1's domain is denied execute on the binary
    # this unit would name, so the unit can never start. Everything below
    # would still "succeed" up to the first `systemctl restart`, leaving an
    # enabled unit crash-looping at 203/EXEC on every boot. Fires only on a
    # proven policy denial and fails open on every indeterminate answer, so a
    # host without SELinux, or in permissive mode, is unaffected.
    blocked, selinux_reason = selinux.blocks_system_unit(bin_path)
    if not blocked and program != bin_path:  # the launcher the stable link leads to now
        blocked, selinux_reason = selinux.blocks_system_unit(program)
    if blocked:
        raise ServiceInstallError(selinux_refusal(selinux_reason, headless=headless))

    # The account's own manager may already run our unit (the SELinux remedy
    # above, an older build, a hand install). Enabled or running, it would start
    # a second gateway for the same data home beside the system unit written
    # below, and the two would contend for the gateway lock whenever both run: the
    # loser exits with the live-holder refusal, and a user unit without this
    # build's `RestartPreventExitStatus=` relaunches into it every `RestartSec`.
    # Asked with an unprivileged `show` (no sudo, nothing written), reported and
    # never disabled from here: it may be the gateway the operator means to run.
    # An unreachable user scope (a root shell, no session bus) or a user unit
    # that is disabled and stopped changes nothing.
    user_state = _unit_state(user=True)
    if user_state.starts_gateway:
        raise ServiceInstallError(user_unit_refusal(user_state))

    refusal = _running_gateway_refusal(user)
    if refusal is not None:
        raise ServiceInstallError(refusal)

    needs_profile, profile_reason = apparmor.should_install()
    skipped = None if needs_profile else apparmor.skipped_outcome(profile_reason)
    # A later failure raises before the outcome is returned, so each error carries
    # the blocked-parser warning: the operator still has it to fix afterwards.
    blocked_note = f"\n{skipped.message}" if skipped and not skipped.ok else ""

    def _unit_snapshot() -> object:
        try:
            st = UNIT_PATH.lstat()  # never followed: a link's target may be a stalled mount
        except FileNotFoundError:
            return None
        except OSError:
            return object()  # cannot look: never "unchanged"
        if UNIT_PATH.is_symlink():
            return object()  # `sudo install` may write past a link: never "unchanged"
        return (st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_gid, st.st_ctime_ns)

    # A Ctrl+C here (the first sudo prompt) is a cancel, not a crash, when the unit is no link
    # and its inode, mode, owner and ctime are as before; otherwise it is raised unchanged.
    unit_before = _unit_snapshot()
    try:
        write_res = _write_unit_via_sudo(render_unit(headless=headless, bin_path=bin_path))
    except KeyboardInterrupt:
        if _unit_snapshot() == unit_before:
            raise ServiceInstallError("Cancelled: nothing was installed or changed.") from None
        raise
    if write_res.returncode != 0:
        # Only where should_install() says yes: on any other answer, a kernel list that cannot
        # be read included, the normal install would add no profile either.
        uid = _current_uid(user) if needs_profile else None
        advice = uid and apparmor.without_sudo_advice(service_attach_path(bin_path), uid)
        raise ServiceInstallError(
            "Failed to write the unit file. The sudo step is required because "
            f"{UNIT_PATH} is owned by root.\n"
            f"   sudo install said: {(write_res.stderr or write_res.stdout).strip()}\n"
            + (
                advice
                or "   Without sudo rights, keep `kirocrew gateway` running under tmux or\n"
                "   screen instead, or ask an administrator for sudo access."
            )
            + blocked_note
        )

    # Seed the operator-editable overrides file (create-if-absent), so a later
    # `KIROCREW_PORT=...` edit + restart works without re-installing.
    _seed_env_file()

    # Before daemon-reload/enable/restart: a path-attached profile applies at the
    # kernel's own execve() time, so it must already be loaded or the first
    # gateway process (and everything it forks) comes up unprofiled.
    profile_outcome = install_apparmor_profile(_current_uid(user)) if skipped is None else skipped

    reload_res = _systemctl("daemon-reload")
    if reload_res.returncode != 0:
        raise ServiceInstallError(
            f"`sudo systemctl daemon-reload` failed: "
            f"{(reload_res.stderr or reload_res.stdout).strip()}" + blocked_note
        )

    enable_res = _systemctl("enable", f"{SERVICE_NAME}.service")
    if enable_res.returncode != 0:
        raise ServiceInstallError(
            f"`sudo systemctl enable` failed: "
            f"{(enable_res.stderr or enable_res.stdout).strip()}" + blocked_note
        )

    # Clear the unit's failed state and start counter first (best-effort): an
    # install that repairs a unit which just crash-looped would otherwise hit
    # `StartLimitBurst` and fail with "Start request repeated too quickly".
    _systemctl("reset-failed", f"{SERVICE_NAME}.service")

    # Use restart (not start) so re-running install picks up a unit-file
    # change without manual intervention.
    restart_res = _systemctl("restart", f"{SERVICE_NAME}.service")
    if restart_res.returncode != 0:
        raise ServiceInstallError(
            f"`sudo systemctl restart` failed: "
            f"{(restart_res.stderr or restart_res.stdout).strip()}\n"
            f"Run `sudo journalctl -u {SERVICE_NAME}.service -n 50` for details."
            # The pre-flight only proves denials for the file systemd itself
            # execs, so a wrapper's delegated binary can still be denied and land
            # here. Name SELinux where the unit has actually failed rather than
            # leave the operator with only a journalctl command.
            + selinux_start_failure_hint() + blocked_note
        )

    return profile_outcome


def enable_service_account_linger() -> tuple[bool, str] | None:
    """Turn linger on for the system unit's account; ``(ok, line to print)`` or ``None``.

    Agent runtime scopes live under that account's ``user@<uid>.service`` (the unit
    bakes its ``/run/user/<uid>`` bus), which logind stops at its last logout unless
    linger is on. ``None`` when there is nothing to do: linger reported on, no trusted
    ``loginctl``, an unresolved uid (the unit then bakes no user bus), or no per-user
    manager unit for linger to keep (the test ``kirocrew doctor`` reports by). An
    account logind does not track (no session, no linger) reads as unknown and is
    acted on. The call names the numeric uid, which resolves where root's name lookup
    may not. Runs on every install, a re-install too; a failure only warns and never
    changes the install outcome. ``loginctl`` comes from fixed system directories,
    never ``PATH``, like the probe's.
    """
    user = _current_user()
    uid = _current_uid(user)
    loginctl = trusted_system_bin("loginctl")
    if uid is None or loginctl is None or _linger_enabled(str(uid)) is True:
        return None
    # circular import: pod.runtime imports kiro_crew.service, whose __init__ loads this module.
    from kiro_crew.pod.runtime import user_manager_unit

    if user_manager_unit(uid) is None:
        return None
    res = _sudo_run(loginctl, "enable-linger", str(uid))
    if res.returncode == 0:
        return True, (
            f"linger turned on for {user}, so agent runtimes keep running after its last "
            f"logout. To turn it off: sudo loginctl disable-linger {uid}"
        )
    detail = (res.stderr or res.stdout).strip() or f"exit {res.returncode}"
    return False, (
        f"could not turn linger on for {user} ({detail}): until it is on, agent runtimes "
        f"stop at its last logout and later ones start without their memory and "
        f"fork-count ceilings. Run: sudo loginctl enable-linger {uid}"
    )


def install_apparmor_profile(expected_uid: int | None) -> apparmor.ProfileOutcome:
    """Install the userns AppArmor profile when this host needs one.

    NOT fatal: running without the profile is the status quo, while aborting
    an install over a hardening step is a regression.

    Attaches the profile to ``service_attach_path(kirocrew_bin())``: the script
    ``ExecStart`` runs, or, when ``ExecStart`` starts the Toolbox launcher, the
    version script that launcher execs. Not ``AppArmorProfile=`` (see
    ``apparmor.py``).

    ``expected_uid`` is the uid of the account the SERVICE runs as, not the
    installer's (which may be root under ``sudo``). When it is ``None`` the
    install is SKIPPED: :func:`apparmor._substitutable_by_others` would read
    ``None`` as the caller's uid, root under ``sudo``, so a root-owned shared
    launcher would pass and the path-keyed userns grant would reach every
    account. Re-running the install once the account resolves recovers.
    """
    if expected_uid is None:
        return apparmor.ProfileOutcome(
            False,
            "AppArmor profile not installed: the service account's uid could not "
            "be resolved, and without it the ownership check that keeps this "
            "path-keyed userns grant scoped to that account cannot run — the "
            "fallback would be the installer's own uid (root, under `sudo "
            "kirocrew service install`), which would accept a root-owned shared "
            "launcher and hand the grant to every account on this host. The "
            "service was installed without the profile; re-run `kirocrew "
            "service install` once the account resolves.",
            ok=False,
        )
    # uid/gid, not sys.executable: the verification drops privilege back to the
    # invoking user inside the profile and runs a TRUSTED system python, because
    # the venv interpreter is user-writable and must never execute under sudo.
    return apparmor.install(
        _install_file_via_sudo,
        _sudo_run_checked,
        _sudo_capture,
        os.getuid(),
        os.getgid(),
        exec_path=service_attach_path(kirocrew_bin()),
        expected_uid=expected_uid,
    )


def remove_apparmor_profile() -> apparmor.ProfileOutcome:
    """Unload and delete the profile so uninstall leaves the host as it was."""
    return apparmor.uninstall(_sudo_run_checked)


def install_launcher_profile(exec_path: str | None = None) -> apparmor.ProfileOutcome:
    """Attach the userns profile to a directly launched app (AppImage/desktop).

    Same three privileged helpers as the service path — one escalation mechanism
    for both profiles, and still nothing but ``install`` / ``apparmor_parser`` /
    ``aa-exec`` running under sudo. No kirocrew or LLM-influenced code does.

    Unlike the service profile this is NOT reached from ``service install``: a
    direct launch has no unit to hang it off, so the user (or the desktop app,
    which surfaces the exact command) invokes it explicitly.
    """
    return apparmor.install_launcher(
        _install_file_via_sudo,
        _sudo_run_checked,
        _sudo_capture,
        os.getuid(),
        os.getgid(),
        exec_path,
    )


def remove_launcher_profile() -> apparmor.ProfileOutcome:
    """Unload and delete the launcher profile, leaving the host as it was found."""
    return apparmor.uninstall_launcher(_sudo_run_checked)
