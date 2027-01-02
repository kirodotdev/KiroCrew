"""How the Linux service reaches systemd, and what one scope says about its unit.

Privilege escalation (:func:`_privilege_prefix`, :func:`_sudo_run`), ``systemctl``
against the system manager or the calling account's own (:func:`_systemctl`), and
the state one scope reports for ``kirocrew.service`` (:class:`_UnitState`,
:func:`_unit_state`, :func:`_stale_unit_lines`). Every ``systemctl`` call and every sudo
argv prefix of the family comes from here; ``linux_install._write_unit_via_sudo`` and
the account queries in :mod:`kiro_crew.service.linux_unit` spawn their own children.
Imports only :mod:`kiro_crew.service.linux_unit`.

Part of the :mod:`kiro_crew.service.linux` family: callers and tests reach every name
through that facade, which keeps the module's patch seams whole
(:mod:`kiro_crew._facade_mirror`). In the docstrings and comments below, "this module"
means that family and "the module docstring" means the facade's, which carries the
systemd 219 commitment and the sudo scope.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from kiro_crew.gateway_lock import LIVE_HOLDER_EXIT_CODE
from kiro_crew.service.common import SERVICE_NAME, systemctl_user_env, systemd_quote
from kiro_crew.service.linux_unit import (
    START_LIMIT_BURST,
    START_LIMIT_INTERVAL_SECS,
    UNIT_PATH,
    _current_user,
    _home_for_user,
)
from kiro_crew.subprocess_utf8 import UTF8_TEXT


class ServiceInstallError(RuntimeError):
    """Raised when service install can't proceed without manual user action."""


# An exception's dotted name is what a traceback shows: keep the facade's.
ServiceInstallError.__module__ = "kiro_crew.service.linux"


def _privilege_prefix() -> list[str]:
    """Return the argv prefix that runs a command with root privilege.

    Empty when the caller is already root (``euid == 0``) — a minimal
    container or a ``root`` login often has no ``sudo`` binary at all, so
    invoking ``sudo`` there would raise ``FileNotFoundError`` for a privilege
    the process already holds. When not root, ``sudo`` is required to write the
    root-owned unit and drive ``systemctl``; if it is missing we cannot proceed,
    and the caller must surface a clear :class:`ServiceInstallError` rather than
    let a raw ``FileNotFoundError`` escape ``controller.install_service`` (which
    only catches ``ServiceInstallError``). ``_require_privilege`` enforces that.
    """
    # getattr: os.geteuid does not exist on Windows, where this module is
    # imported (via controller) even though these functions never run there.
    # Default 1000 (a non-root euid) keeps the "needs sudo" branch on any
    # platform lacking geteuid, which is the safe assumption.
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and geteuid() == 0:
        return []
    return ["sudo"]


def _require_privilege() -> None:
    """Raise a clean error if privilege escalation is needed but unavailable.

    Called by every write/control action before it shells out, so a Linux host
    without ``sudo`` (and not already root) fails on the friendly
    ``ServiceInstallError`` path the CLI prints, instead of an uncaught
    ``FileNotFoundError`` traceback.

    Scoped to Linux: this is the systemd module, and in production the
    controller only dispatches here on Linux (macOS uses launchd). The check
    exists specifically for the Linux-host-without-sudo case, so on any other
    platform it is a no-op — which also keeps these functions callable in
    cross-platform unit tests that mock the subprocess layer on a host with no
    ``sudo`` binary.
    """
    if not sys.platform.startswith("linux"):
        return
    # Ask :func:`_privilege_prefix` rather than re-reading ``os.geteuid``: a
    # non-empty prefix IS "this call will shell out through sudo", so the two
    # functions cannot drift into disagreeing about whether escalation is needed.
    if _privilege_prefix() and shutil.which("sudo") is None:
        raise ServiceInstallError(
            "This action needs root to manage the system service at "
            f"{UNIT_PATH}, but 'sudo' was not found. Re-run as root, or install "
            "sudo (e.g. 'yum install sudo' / 'apt-get install sudo')."
        )


def _sudo_run(
    *args: str,
    input_text: str | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    prompt: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a command with root privilege, capturing output.

    Prepends ``sudo`` only when the caller is not already root (see
    :func:`_privilege_prefix`). Sudo prompts for a password on first use;
    subsequent calls within the cached ticket window run silently. All call
    sites (``install``, ``uninstall``, ``stop``) are interactive user commands
    invoked from a TTY, so the prompt is allowed by default. ``prompt=False``
    (``sudo -n``) is for an optional step: it fails at once where sudo would ask.

    A missing ``sudo`` is turned into a synthetic non-zero result rather than a
    raised ``FileNotFoundError``, so best-effort callers (``restart``, ``stop``)
    degrade to "did not run" instead of crashing. The raising entry points
    (``install`` / ``uninstall``) call :func:`_require_privilege` first, so they
    surface the precise reason before reaching here.
    """
    prefix = _privilege_prefix()
    if prefix and not prompt:
        prefix = [*prefix, "-n"]
    try:
        return subprocess.run(
            [*prefix, *args],
            input=input_text,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,  # subprocess-encoding: locale -- sudo and coreutils write in the locale
            check=False,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(
            args=list(args), returncode=127, stdout="", stderr="sudo: command not found"
        )


def _systemctl(
    *args: str, sudo: bool = True, user: bool = False, prompt: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run ``systemctl`` against one scope: the system manager, or with
    ``user=True`` the calling account's own manager (``systemctl --user``).

    A user-scope call never goes through sudo, whatever ``sudo`` says: under
    ``sudo`` the process is root, and ``systemctl --user`` there addresses ROOT's
    manager, not the account whose unit this module cares about. Callers gate on
    :func:`_user_scope_unreachable_reason` before spawning for exactly that case.

    It runs with :func:`systemctl_user_env` — the one resolver every
    ``systemctl --user`` in this codebase spawns with — so a shell that inherited
    no login-session variables (a gateway started from a system unit, and every
    shell it spawns) still finds the account's bus when its socket exists, and a
    "not reachable" reading names a host condition, not a missing variable.

    ``prompt=False`` keeps a system-scope call from asking for a password
    (see :func:`_sudo_run`).
    """
    if user:
        return subprocess.run(
            ["systemctl", "--user", *args],
            capture_output=True,
            check=False,
            env=systemctl_user_env(),
            **UTF8_TEXT,
        )
    if sudo:
        return _sudo_run("systemctl", *args, prompt=prompt)
    return subprocess.run(["systemctl", *args], capture_output=True, check=False, **UTF8_TEXT)


def _user_scope_unreachable_reason() -> str | None:
    """Why this process cannot see the service account's user manager, or ``None``.

    Decided from the process's own identity, never from a spawned command's
    output: a root process whose ``SUDO_USER`` names a human is a ``sudo`` shell,
    and ``systemctl --user`` from it would answer for root's (usually absent)
    manager while the human's unit runs on unseen — the one answer worse than
    "unreachable". ``service install`` is documented to run under sudo, so this is
    the shell an operator is most likely to type ``service status`` into.

    Every other failure to reach the user bus — no session, a stripped
    environment, a sandbox — is left to ``systemctl`` itself, whose exit status
    and diagnostic :func:`_unit_state` reports verbatim as "not reachable".
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() != 0:
        return None
    account = _current_user()
    if not account or account == "root":
        return None
    return (
        f"this is a root shell, and the user scope belongs to {account}'s own "
        f"session; run `systemctl --user status {SERVICE_NAME}.service` as {account}"
    )


# ``ActiveState`` values under which the unit has no process. Everything else
# (``active``, ``activating``, ``deactivating``, ``reloading``, and any value a
# newer systemd adds, or an empty one) is treated as "may still be running".
_STOPPED_STATES = frozenset({"inactive", "failed"})

# ``ActiveState`` values under which the unit is UP — the process is running and
# the manager is not between a crash and the next attempt. Exactly the states
# ``systemctl is-active`` exits 0 for, so the `service status` exit code keeps
# the meaning the base gave it while reading both scopes.
_UP_STATES = frozenset({"active", "reloading"})

# ``UnitFileState`` values under which the manager starts the unit on its own at
# the next boot or login: ``systemctl enable``, and ``--runtime`` enablement,
# which lasts until the next reboot. ``static``, ``linked``, ``indirect`` and
# ``disabled`` all wait to be started.
_ENABLED_UNIT_FILE_STATES = frozenset({"enabled", "enabled-runtime"})


@dataclass(frozen=True)
class _UnitState:
    """What one systemd scope says about ``kirocrew.service``.

    ``load`` is systemd's ``LoadState``, or ``None`` when the scope could not be
    queried (``error`` says why). ``unit_id`` is the canonical ``Id`` (another
    unit's name when ours is an alias); ``fragment`` is that unit's file, which
    :func:`_owned_unit` decides ownership from. ``result`` is the ``Result`` of the
    last run, which tells a crash loop's ``activating (auto-restart)`` from a slow start.

    :attr:`running` (a process ``stop``/``restart`` must reach, including a unit
    the manager is still retrying) and :attr:`up` (the gateway runs now) differ
    on purpose: a ``203/EXEC`` crash loop is ``running`` but not ``up``.
    ``unit_file`` is the ``UnitFileState``, which says whether the manager will
    start the unit again on its own (:attr:`enabled`); empty when the scope did
    not report the property.
    """

    scope: str
    load: str | None
    active: str = ""
    sub: str = ""
    fragment: str = ""
    unit_id: str = ""
    error: str = ""
    result: str = ""
    started: str = ""
    unit_file: str = ""

    @property
    def reachable(self) -> bool:
        return self.load is not None

    @property
    def installed(self) -> bool:
        """The manager knows a unit by this name (any load state but not-found)."""
        return self.load is not None and self.load != "not-found"

    @property
    def running(self) -> bool:
        """The unit has, or may still have, a process: any ``ActiveState`` but
        ``inactive`` / ``failed``. ``activating`` covers a crash-looping unit
        sitting in its auto-restart backoff — the state the reporter's ``203/EXEC``
        loop spends nearly all its time in, which ``is-active`` answers non-zero
        for — and ``deactivating`` / ``reloading`` a unit mid-transition. Load
        state says nothing here: a unit masked or made unparseable at runtime
        keeps running until it is stopped. This is the REACH predicate; see
        :attr:`up` for health.
        """
        return self.load is not None and self.active not in _STOPPED_STATES

    @property
    def up(self) -> bool:
        """The gateway is running right now: ``ActiveState`` is ``active`` (or
        ``reloading``), the states ``systemctl is-active`` exits 0 for. A unit in
        ``activating`` — crash-looping through ``auto-restart``, or still
        starting — is not up, and neither is ``failed``. This is the HEALTH
        predicate the `service status` exit code follows; :attr:`running` is
        the wider one ``stop`` / ``restart`` select scopes by.
        """
        return self.load is not None and self.active in _UP_STATES

    @property
    def is_alias(self) -> bool:
        """The name resolves to a different canonical unit."""
        return bool(self.unit_id) and self.unit_id != f"{SERVICE_NAME}.service"

    @property
    def ours(self) -> bool:
        """The unit the name resolves to IS ``kirocrew.service`` — the one guard
        every verb that acts on the name shares, and it fails CLOSED: the manager
        must have reported that exact canonical ``Id``. ``systemctl show <name>``
        on an alias answers for the unit the alias points at, and so would
        ``stop``, ``restart``, ``disable`` and the unlink: an operator who declared
        ``Alias=kirocrew.service`` on their own unit has not made that unit this
        gateway; and an answer with no ``Id`` at all has verified nothing, so it
        is not acted on either. :func:`uninstall` refuses such a unit whole;
        :func:`stop`, :func:`restart`, :func:`is_active` and :func:`is_up` do not
        select or count it, so nothing this module runs ever lands on another
        unit.
        """
        return self.load is not None and self.unit_id == f"{SERVICE_NAME}.service"

    @property
    def acts_on(self) -> bool:
        """Selected by ``stop`` / ``restart`` and counted by ``is_active``: the
        unit is running (:attr:`running`) and it is ours (:attr:`ours`)."""
        return self.running and self.ours

    @property
    def enabled(self) -> bool:
        """The manager starts the unit on its own at the next login (and, unless
        the enablement is ``--runtime``, at every boot)."""
        return self.unit_file in _ENABLED_UNIT_FILE_STATES

    @property
    def starts_gateway(self) -> bool:
        """A unit of ours that runs a gateway now (:attr:`running`, under any load
        state: a unit kept running after a runtime mask or after its file was
        removed holds the lock all the same) or that a LOADED definition will
        start at the next boot or login (:attr:`enabled`): the unit that would
        contend for the gateway lock with a unit of ours in the other scope. A
        unit that is disabled and stopped waits to be started and contends with
        nothing; a stopped mask, an alias and an unreachable scope answer False.
        """
        return self.ours and (self.running or (self.load == "loaded" and self.enabled))

    @property
    def runs_without_unit_file(self) -> bool:
        """Our unit is ``not-found`` (its file was removed and the manager
        reloaded) and the manager still counts it as running (:attr:`acts_on`),
        with an ``ActiveState`` reported: any state but ``inactive`` or
        ``failed``, so a crash loop waiting to restart counts too, with no
        process at that moment. :func:`status` names that state and says the
        unit file is gone, never ``not installed``."""
        return self.load == "not-found" and bool(self.active) and self.acts_on

    def headline(self) -> str:
        """One line naming the scope and its state — never a bare ``inactive``
        standing in for "no unit here"."""
        if not self.reachable:
            return f"{self.scope} scope: not reachable from this shell ({self.error})"
        if self.runs_without_unit_file:
            return (
                f"{self.scope} scope: {self.active} ({self.sub}), "
                f"its unit file is gone (load state {self.load})"
            )
        if not self.installed:
            return f"{self.scope} scope: not installed"
        alias = f", an alias of {self.unit_id}" if self.is_alias else ""
        return f"{self.scope} scope: {self.active} ({self.sub}){alias}"


_SHOW_PROPERTIES = (
    "Id",
    "LoadState",
    "ActiveState",
    "SubState",
    "FragmentPath",
    "Result",
    "ExecMainStartTimestampMonotonic",
    "UnitFileState",
)


def _unit_state(*, user: bool) -> _UnitState:
    """Query one scope for the unit's load / active state and unit file.

    ``systemctl show`` rather than ``is-active`` or ``status`` because it is the
    one query that separates "no unit in this scope" (``LoadState=not-found``)
    from "a unit that is stopped" (``loaded`` + ``inactive``): ``is-active``
    answers ``inactive`` to both, which is what turns a running user-scope
    gateway into a dead system unit in a report that asks only one scope.
    Properties are parsed as ``Key=value`` lines rather than read with
    ``--value``, which the systemd 219 the module docstring commits to does not
    have.

    A scope is unreachable when ``systemctl`` exits non-zero without printing a
    ``LoadState`` — no bus, no session, a sandbox — and the diagnostic is carried
    as the reason; nothing here classifies stderr text.
    """
    scope = "user" if user else "system"
    if user:
        reason = _user_scope_unreachable_reason()
        if reason is not None:
            return _UnitState(scope, None, error=reason)
    argv: list[str] = ["show"]
    for prop in _SHOW_PROPERTIES:
        argv += ["-p", prop]
    res = _systemctl(*argv, f"{SERVICE_NAME}.service", sudo=False, user=user)
    props: dict[str, str] = {}
    for line in (res.stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key.strip()] = value.strip()
    load = props.get("LoadState")
    if load is None:
        detail = (res.stderr or res.stdout or "").strip().splitlines()
        return _UnitState(
            scope,
            None,
            error=detail[0] if detail else f"systemctl exited {res.returncode} without output",
        )
    return _UnitState(
        scope,
        load,
        active=props.get("ActiveState", ""),
        sub=props.get("SubState", ""),
        fragment=props.get("FragmentPath", ""),
        unit_id=props.get("Id", ""),
        result=props.get("Result", ""),
        started=props.get("ExecMainStartTimestampMonotonic", ""),
        unit_file=props.get("UnitFileState", ""),
    )


def _loaded_property(name: str, *, user: bool) -> str | None:
    """The value of property *name* the scope's manager has LOADED for our unit
    -- the merged unit, drop-ins included, as of the last daemon-reload -- or
    ``None`` when ``systemctl`` answered with no such property line.

    ``--all`` so an unset property still prints as ``<name>=`` (empty) rather
    than being omitted, which keeps "not set" apart from "this systemctl did not
    answer".

    ``[unprintable]`` is not a value either, and answers ``None`` like a missing
    line: it is what ``--all`` prints for a property whose type this
    ``systemctl`` cannot print. systemd v237 to v241 print it for the
    ``(aiai)`` exit-status lists such as ``RestartPreventExitStatus``, whatever
    the unit sets.
    """
    res = _systemctl(
        "show",
        "--all",
        "-p",
        name,
        f"{SERVICE_NAME}.service",
        sudo=False,
        user=user,
    )
    for line in (res.stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            value = value.strip()
            return None if value == "[unprintable]" else value
    return None


def _loaded_restart_prevent(*, user: bool) -> str | None:
    """The LOADED ``RestartPreventExitStatus`` of our unit (:func:`_loaded_property`)."""
    return _loaded_property("RestartPreventExitStatus", user=user)


def _restart_policy_line(state: _UnitState) -> str | None:
    """One line saying the LOADED unit's ``Restart=`` is not ``always``, with the
    remedy, or ``None`` when there is nothing to say.

    A unit written before ``render_unit`` emitted ``Restart=always`` carries
    ``Restart=on-failure``, which never relaunches a gateway that exits 0 (a
    SIGTERM from outside systemd ends it with 0), so such an exit leaves the
    host with no gateway. Advisory, unlike :func:`_stale_unit_lines`: a host can
    run on such a unit for good, so ``kirocrew doctor`` warns without counting it
    as an issue. Same reading as :func:`_stale_unit_line`: the manager's loaded
    value, read-only, a loaded unit of ours only, and no claim when ``systemctl``
    did not print the property.
    """
    if state.load != "loaded" or not state.ours:
        return None
    user = state.scope == "user"
    value = _loaded_property("Restart", user=user)
    if not value or value == "always":
        return None
    remedy = _unit_remedy(state, "`Restart=always`")
    if state.scope == "system":
        remedy += (
            f", or add a drop-in under /etc/systemd/system/{SERVICE_NAME}.service.d/ "
            "with `Restart=always` under [Service] and run `sudo systemctl daemon-reload`"
        )
    drop_ins = _loaded_property("DropInPaths", user=user)
    if drop_ins:
        reload = "systemctl --user daemon-reload" if user else "sudo systemctl daemon-reload"
        remedy = (
            f"if one of the loaded drop-ins ({drop_ins}) sets `Restart=`, change it there "
            f"to `Restart=always` and run `{reload}`; otherwise {remedy}"
        )
    return (
        f"the loaded unit has `Restart={value}`, which does not relaunch the gateway "
        f"after every exit (this build's unit carries `Restart=always`): {remedy}."
    )


def _stale_unit_line(state: _UnitState) -> str | None:
    """One line saying the LOADED unit does not exempt
    :data:`LIVE_HOLDER_EXIT_CODE` from ``Restart=``, with the command that fixes
    it, or ``None`` when there is nothing to say.

    ``service install`` writes the unit once and no upgrade re-renders it, so a
    unit written before the exemption existed keeps relaunching into the
    live-holder refusal. The manager's loaded value is what is asked, not the
    file on disk: it is what systemd acts on, it includes drop-ins, and a file
    edited without a daemon-reload still reads as missing. Read-only on purpose:
    no sudo, no rewrite, no reload. Only a loaded unit that is ours
    (:attr:`_UnitState.ours`) is asked; a property ``systemctl`` did not report
    makes no claim.
    """
    if state.load != "loaded" or not state.ours:
        return None
    value = _loaded_restart_prevent(user=state.scope == "user")
    if value is None or str(LIVE_HOLDER_EXIT_CODE) in value.split():
        return None
    directive = f"RestartPreventExitStatus={LIVE_HOLDER_EXIT_CODE}"
    return (
        f"the loaded unit lacks `{directive}`, which this build's unit carries "
        f"(no upgrade re-renders an installed unit): {_unit_remedy(state, 'it')}."
    )


def _unit_remedy(state: _UnitState, what: str) -> str:
    """How to bring *what* into the scope's loaded unit: a re-install for the
    system unit, a hand edit and a ``daemon-reload`` (never sudo) for the
    per-user one, which ``service install`` does not write. The re-install is
    not prefixed with ``sudo``: it asks for sudo itself, and a root ``HOME``
    finds no stable link, so the unit would name the installer's venv again
    (:func:`_exec_start_line`)."""
    if state.scope == "system":
        return (
            "re-run `kirocrew service install` without `sudo` (it asks for sudo itself) "
            "to re-render it"
        )
    where = f" in {state.fragment}" if state.fragment else ""
    return f"add {what} under [Service]{where}, then run `systemctl --user daemon-reload`"


def user_unit_cleanup(state: _UnitState) -> str:
    """The commands that take the per-user unit *state* describes out of the
    account's manager for good, one per line, for the operator to run as that
    account: stop it, disable it, then either move its file aside or mask the
    name, and reload the manager.

    Never run here: `service install` and `kirocrew doctor` only report the unit
    (:attr:`_UnitState.starts_gateway`), because it may be the gateway the operator
    runs on purpose on a host where the system unit cannot start. ``stop`` and
    ``disable`` are two commands, not ``disable --now``: systemd 219, which the
    module docstring commits to, has no ``--now``, and a unit that is running but
    not enabled has no link for ``disable`` to remove, so ``stop`` must be its own
    step. A unit file under the account's home (the only place Kiro Crew writes a
    user unit, and where a hand install usually puts one) is moved: the one the
    manager LOADED (its ``FragmentPath``), to the account's home, outside every
    unit directory, spelled out rather than as ``~`` (the same reason
    :func:`linux_install._user_scope_remedy` gives), with ``mv -i`` so an earlier
    backup is never overwritten unasked. A unit file anywhere else
    (``/etc/systemd/user``, ``/usr/lib/systemd/user``, a transient unit under
    ``/run``), or a unit with no ``FragmentPath``, is one the account cannot move
    and whose global enablement ``systemctl --user disable`` cannot undo, so the
    account-scoped step is ``systemctl --user mask``: it writes the mask under the
    account's own unit directory, needs no root, and keeps the manager from
    starting that name again; the file itself is left where its owner put it. A
    masked unit is not ``loaded``, so the install then proceeds. The mask lies at
    the installer's own user-unit path, so a later `kirocrew service uninstall`
    run as the account unlinks it and a globally installed unit may start again at
    the next login; that verb's job is to remove our units, not to keep a mask.
    Every line is a
    command and nothing else, because the block is pasted verbatim; both paths go
    through :func:`shlex.quote`.
    """
    unit = f"{SERVICE_NAME}.service"
    lines = [f"systemctl --user stop {unit}", f"systemctl --user disable {unit}"]
    user = _current_user()
    # PurePosixPath, not Path: these are systemd paths pasted into a Linux shell,
    # and the suite runs on Windows too, where Path would join with backslashes.
    home = PurePosixPath(_home_for_user(user) if user else str(Path.home()))
    # A service account whose home is `/` owns no unit directory under it.
    under_home = (
        bool(state.fragment)
        and home != PurePosixPath("/")
        and PurePosixPath(state.fragment).is_relative_to(home)
    )
    if under_home:
        backup = shlex.quote(str(home / f"{unit}.user-unit.bak"))
        lines.append(f"mv -i {shlex.quote(state.fragment)} {backup}")
    else:
        lines.append(f"systemctl --user mask {unit}")
    lines.append("systemctl --user daemon-reload")
    return "\n".join(lines)


def _loaded_start_limit(*, user: bool) -> tuple[str, str] | None:
    """The start-rate cap the scope's manager has LOADED for our unit, as
    ``(burst, interval)`` the way ``systemctl show`` prints them, or ``None``
    when it did not print both.

    The interval has two spellings: systemd 219 names it ``StartLimitInterval``
    and prints raw microseconds (``10000000``); later releases name it
    ``StartLimitIntervalUSec`` and print a span (``10s``, ``5min``).
    """
    res = _systemctl(
        "show",
        "--all",
        "-p",
        "StartLimitBurst",
        "-p",
        "StartLimitIntervalUSec",
        "-p",
        "StartLimitInterval",
        f"{SERVICE_NAME}.service",
        sudo=False,
        user=user,
    )
    props: dict[str, str] = {}
    for line in (res.stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key.strip()] = value.strip()
    burst = props.get("StartLimitBurst")
    interval = props.get("StartLimitIntervalUSec") or props.get("StartLimitInterval")
    if not burst or not interval:
        return None
    return burst, interval


#: The unit's interval in both spellings ``systemctl show`` prints (see
#: :func:`_loaded_start_limit`): a span on systemd >= 230 (300s is ``5min``),
#: microseconds on 219.
_UNIT_INTERVAL_SHOWN = frozenset({"5min", str(START_LIMIT_INTERVAL_SECS * 1_000_000)})


def _start_limit_line(state: _UnitState) -> str | None:
    """One line saying the LOADED unit caps restarts differently from this
    build's unit, naming both caps and the remedy, or ``None``.

    A unit written before v0.10.0 carries ``StartLimit*`` under ``[Unit]``
    only, which systemd 219 does not read there: it keeps its own 5 starts in
    10 seconds, which ``RestartSec=10`` never reaches, so a gateway that fails
    at boot restarts without end. Same reading as :func:`_stale_unit_line`: the
    manager's loaded values, read-only, a loaded unit of ours only, and no
    claim when ``systemctl`` did not print them.
    """
    if state.load != "loaded" or not state.ours:
        return None
    loaded = _loaded_start_limit(user=state.scope == "user")
    if loaded is None:
        return None
    burst, interval = loaded
    if burst == str(START_LIMIT_BURST) and interval in _UNIT_INTERVAL_SHOWN:
        return None
    shown = f"{int(interval) / 1_000_000:g}s" if interval.isdigit() else interval
    directives = (
        f"`StartLimitBurst={START_LIMIT_BURST}` and "
        f"`StartLimitInterval={START_LIMIT_INTERVAL_SECS}`"
    )
    return (
        f"the loaded unit caps restarts at {burst} starts in {shown}, not this build's "
        f"{START_LIMIT_BURST} in {START_LIMIT_INTERVAL_SECS}s (no upgrade re-renders an "
        f"installed unit): {_unit_remedy(state, directives)}."
    )


def _loaded_program(state: _UnitState) -> str:
    """The program the scope's LOADED ``ExecStart`` starts, as ``systemctl``
    printed it, or ``""`` when it printed none (:func:`_loaded_property`)."""
    loaded = _loaded_property("ExecStart", user=state.scope == "user") or ""
    # Printed as `{ path=<program> ; argv[]=<program> <args> ; ... }`.
    return loaded.partition("path=")[2].partition(" ;")[0].strip()


def _exec_start_line(state: _UnitState) -> str | None:
    """One line saying the LOADED unit starts the installer's venv while an
    in-app update installed a newer tree, with the command that points the unit
    at it, or ``None``.

    The installer installs into the fixed legacy ``crew-venv`` and points
    ``crew-venv-current`` at it. An update installs the next version beside it
    and repoints only the link, so a unit whose program lies in the legacy tree
    keeps starting the version the installer put there. The remedy runs the
    linked tree's own ``service install``, which writes its path through the
    link. Same reading as :func:`_stale_unit_line`: the manager's loaded value,
    read-only, a loaded unit of ours only, and no claim when ``systemctl``
    printed no program, when the link names the legacy tree itself, or when an
    install under ``sudo`` would not name the link (:func:`profile_follows_link`).
    """
    if state.load != "loaded" or not state.ours:
        return None
    from kiro_crew.service.common import (
        _service_account_layout,
        profile_follows_link,
        service_venv_layout,
    )

    program = _loaded_program(state)
    if not program:
        return None
    layout = service_venv_layout()
    legacy = Path(os.path.realpath(layout.legacy))
    linked = Path(os.path.realpath(layout.stable_link))
    resolved = Path(os.path.realpath(program))
    if linked == legacy or not resolved.is_relative_to(legacy):
        return None
    stable = layout.stable_link / resolved.relative_to(legacy)
    if not (layout.stable_link_is_ours() and stable.is_file()):
        return None
    if not profile_follows_link(str(stable), program, _service_account_layout()):
        return None
    # Pasted verbatim: shell-quoted for the command, systemd-quoted for the unit value.
    if state.scope == "system":
        # Not `sudo`: it drops an operator's KIROCREW_HOME and KIROCREW_VENV, and
        # the re-render would then not know the install's layout.
        pasted = shlex.quote(str(stable))
        remedy = f"run `{pasted} service install`, which asks for sudo itself"
    else:
        where = f" in {state.fragment}" if state.fragment else ""
        pasted = systemd_quote(str(stable))
        remedy = (
            f"point `ExecStart=`{where} at `{pasted}`, then run `systemctl --user daemon-reload`"
        )
    return (
        f"the loaded unit starts `{program}` from the installer's venv, which in-app "
        f"updates never change, so every service start runs the version installed "
        f"there, not `{linked.name}`: {remedy}."
    )


def _toolbox_version_line(state: _UnitState) -> str | None:
    """One line saying the LOADED unit starts a program inside a Toolbox
    tool-version dir while this build's unit would start the Toolbox launcher,
    with the remedy, or ``None``.

    A unit written before ``service install`` named the launcher still starts
    the version dir it was installed from, and a later Toolbox update removes
    that dir: the next start fails with ``203/EXEC``. The program is read as
    printed, so a dir already removed is still named. Same reading as
    :func:`_stale_unit_line`, and no claim unless a re-install from here would
    write that launcher (:func:`kiro_crew.service.common.service_exec_path`):
    otherwise this build's own unit names the version dir too.
    """
    if state.load != "loaded" or not state.ours:
        return None
    # Deferred: the facade serves every module-level name of this family.
    from kiro_crew.service.common import (
        kirocrew_bin,
        service_exec_path,
        toolbox_launcher_for,
        user_restart_command_hint,
    )

    program = _loaded_program(state)
    launcher = toolbox_launcher_for(program)
    if launcher is None or service_exec_path(kirocrew_bin()) != launcher:
        return None
    if state.scope == "system":
        remedy = _unit_remedy(state, "it")
    else:
        where = f" in {state.fragment}" if state.fragment else ""
        remedy = (
            f"point `ExecStart=`{where} at `{systemd_quote(launcher)}`, then run "
            f"`systemctl --user daemon-reload`, `systemctl --user reset-failed "
            f"{SERVICE_NAME}.service` and `{user_restart_command_hint()}`"
        )
    return (
        f"the loaded unit starts `{program}` from a Toolbox version folder, which a "
        f"later Toolbox update removes, and the service then fails to start: {remedy}."
    )


def _stale_unit_lines(state: _UnitState) -> list[str]:
    """Every way the scope's LOADED unit lags this build's: :func:`_stale_unit_line`,
    :func:`_start_limit_line`, :func:`_exec_start_line` and
    :func:`_toolbox_version_line`, each when it has something to say."""
    lines = (
        _stale_unit_line(state),
        _start_limit_line(state),
        _exec_start_line(state),
        _toolbox_version_line(state),
    )
    return [line for line in lines if line is not None]
