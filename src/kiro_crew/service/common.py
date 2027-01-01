"""Platform detection and shared service constants."""

from __future__ import annotations

import enum
import os
import shlex
import shutil
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath
from typing import TYPE_CHECKING

from kiro_crew.config import loader
from kiro_crew.config.paths import CONFIG_DIR_NAME, _is_unsafe_home

if TYPE_CHECKING:
    from kiro_crew.platform.wheel_engine_layout import ManagedVenvLayout

SERVICE_NAME = "kirocrew"  # systemd unit name (without .service)
LAUNCHD_LABEL = "dev.kirocrew.gateway"  # launchd Label


# The NAME of the environment variable kiro-cli reads its model credential
# from — not the credential. This holds a variable name, is safe to print, and
# appears verbatim in operator-facing output. Keep key/secret/token/credential
# words OUT of the identifier: taint analysis classifies sources by identifier
# name, so a credential-sounding name here marks every string this flows into as
# a cleartext credential and flags the operator message as a disclosure.
_AUTH_ENV_VAR = "KIRO_API_KEY"


def _has_control_character(value: str) -> bool:
    """True when *value* holds a C0 control character or DEL."""
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def inheritable_path_entry(entry: str) -> bool:
    """True when an inherited ``PATH`` entry may be written into a service definition.

    The entry must be absolute: a relative one names a directory relative to the
    working directory of whichever process searches it, so a checkout's
    ``node_modules/.bin`` could shadow a configured tool. It must hold no control
    character either: no service definition can carry one, and the renderers
    refuse the whole value.
    """
    return entry.startswith("/") and not _has_control_character(entry)


def systemd_quote(value: str) -> str:
    """Double-quote a value for a systemd unit token.

    systemd splits unquoted ``ExecStart`` / ``Environment=`` tokens on
    whitespace, so paths and environment values containing spaces must be
    quoted.  Percent signs are doubled because systemd performs specifier
    expansion even inside quotes, and backslashes / quotes use C-style escapes.

    Control characters are rejected rather than escaped: a newline would end
    the physical value and let the remainder be parsed as fresh unit directives.
    """
    if _has_control_character(value):
        raise ValueError(
            "refusing to render a systemd unit value containing a control "
            "character (possible unit-file injection): " + repr(value)
        )
    escaped = value.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def session_runtime_dir() -> str:
    """The per-user runtime directory ``systemctl --user`` resolves against.

    ``XDG_RUNTIME_DIR`` when the caller has one, else systemd's conventional
    ``/run/user/<uid>``. ``os.getuid`` is absent on Windows; every caller is
    Linux-only at runtime, but the ``getattr`` keeps this module importable there.
    """
    explicit = os.environ.get("XDG_RUNTIME_DIR")
    if explicit:
        return explicit
    uid = getattr(os, "getuid", lambda: -1)()
    return f"/run/user/{uid}"


def systemctl_user_env() -> dict[str, str]:
    """Environment for ``systemctl --user``, with the session-bus pointers
    backfilled when absent.

    ``systemctl --user`` finds the per-user instance through ``XDG_RUNTIME_DIR``
    + ``DBUS_SESSION_BUS_ADDRESS``. A gateway started by a systemd SYSTEM unit
    inherits neither, so a bare ``systemctl --user`` fails with "Failed to
    connect to bus" even while the bus and the unit are up. Every
    ``systemctl --user`` this codebase spawns reads a bus failure as a verdict
    about the host, so each one resolves its environment here.

    Only ever ADDS: an explicitly-set value wins. The bus is named only when its
    socket exists, so a stopped ``systemd --user`` gets systemctl's own diagnostic.
    """
    env = {**os.environ}
    runtime_dir = session_runtime_dir()
    if not env.get("DBUS_SESSION_BUS_ADDRESS"):
        sock = os.path.join(runtime_dir, "bus")
        if os.path.exists(sock):
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={sock}"
    env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
    return env


def launchd_live_program() -> "os.PathLike[str]":
    """Stable path the launchd agent's ``ProgramArguments[0]`` points at.

    The indirection lets the running gateway be repointed at another checkout
    (Dev Fleet's "Make live") without rewriting the plist. launchd re-reads a
    plist only on ``bootout`` + ``bootstrap``, and ``bootout`` kills the process
    that would run the ``bootstrap``; rewriting THIS file plus a restart avoids that.

    It is a launcher SCRIPT, not a symlink, because a cutover must also move the
    working directory and put the target venv first on ``PATH`` (as the systemd
    drop-in does); a symlink would leave PATH-resolved subprocesses on the OLD install.
    """
    return (
        Path.home() / "Library" / "Application Support" / "KiroCrew"
        / "live-gateway"
    )


def kirocrew_bin() -> str:
    """Return the resolved kirocrew executable path, or fall back to sys.argv[0].

    Used by both the systemd unit and the launchd plist as ``ExecStart`` /
    ``ProgramArguments``. Resolution order:

    1. ``KIROCREW_SERVICE_BIN`` if set — an operator override for a launcher
       the resolver can't discover (a wrapper script, an off-PATH venv entry
       point). Made absolute: the service manager has no meaningful working
       directory, so a relative path would fail to start.
    2. The ``kirocrew`` console script beside the running interpreter.
       ``~/.local/bin/kirocrew`` is a shared name another install may repoint
       later, which would switch the service's install on its next restart.
       Skipped inside a linked git worktree or an AppImage runtime mount, which
       are reaped out from under a persisted path.
    3. ``shutil.which("kirocrew")`` — the installed console script, for an
       install whose console script does not sit beside its interpreter.
       Skipped inside an AppImage runtime mount, like source 2.
    4. ``sys.argv[0]`` — for development installs where ``kirocrew`` isn't on
       the global PATH. Returned even inside an AppImage runtime mount, so a
       caller can name it; ``service install`` refuses such a program.
    """
    override = os.environ.get("KIROCREW_SERVICE_BIN", "").strip()
    if override:
        return os.path.abspath(override)
    # No automatic source may name a versioned tree in a persisted ExecStart:
    # a later update's prune can remove it after this process exits.
    from kiro_crew.platform.tree_liveness import through_stable_link

    layout = _service_account_layout()
    launcher = _install_launcher()
    stable = through_stable_link(launcher, layout)
    if stable == launcher or profile_follows_link(stable, launcher, layout):
        return stable
    return launcher


def _install_launcher() -> str:
    """The launcher :func:`kirocrew_bin` names, before the stable link is applied."""
    running = _running_install_bin()
    if running is not None:
        return running
    # Every PATH match, not only the first: a bundled launcher early on PATH must
    # not hide a lasting one later.
    # An unset PATH is the platform default, as for `which`; an empty one is nothing.
    search = os.environ.get("PATH", os.defpath)
    for entry in search.split(os.pathsep) if search else []:
        # An empty entry in a non-empty PATH is the working directory, as for `which`.
        found = shutil.which("kirocrew", path=entry or os.curdir)
        if not found:
            continue
        # Absolute: systemd refuses a relative ExecStart, and a PATH entry may be
        # one. Joined, not normalized: a `..` after a link must keep its meaning.
        if not os.path.isabs(found):
            found = os.path.join(os.getcwd(), found)
        if not _in_mount(found):
            return found
    return os.path.realpath(sys.argv[0])


def _account_can_run(uid: int, program: str) -> bool:
    """Can account *uid* run *program* and its interpreter, by the mode bits of both and of
    every folder on the way? ``os.access`` answers for this process, which is root. ACLs are
    not read. "No" too when a third account owns one of them: it could replace what runs.
    """
    import pwd  # Unix-only; lazy so this module still imports on Windows.

    from kiro_crew.platform_compat import traversed_components
    from kiro_crew.service import selinux

    if not os.path.isfile(program):  # a FIFO would hold the read below
        return False
    interpreter = selinux._interpreter_of(os.path.realpath(program))
    if interpreter == "/bin/sh":  # pip's launcher in a long path: sh starts the venv's Python
        interpreter = os.path.join(os.path.dirname(os.path.realpath(program)), "python3")
    try:
        entry = pwd.getpwuid(uid)
        groups = os.getgrouplist(entry.pw_name, entry.pw_gid)
        for file in filter(None, (program, interpreter)):
            walked = traversed_components(file)
            if walked is None:
                return False
            for path in walked:
                info, need = os.stat(path), 0o5 if path == walked[-1] else 0o1
                shift = 6 if info.st_uid == uid else 3 if info.st_gid in groups else 0
                third = info.st_uid not in (0, uid)
                if third or info.st_mode >> shift & need != need:
                    return False
    except (KeyError, OSError):
        return False
    return True


def profile_follows_link(stable: str, launcher: str, layout: "ManagedVenvLayout | None") -> bool:
    """Can the service of a ``sudo -H`` install, whose ``SUDO_USER`` layout is *layout*,
    start *stable* (the running *launcher*, named through the stable link) and keep
    its AppArmor profile on every launcher the link can lead to?

    Those are the update trees' and the installer venv's own, wherever a symlink
    puts it. One that does not exist counts too: a later run of the installer
    creates it and points the link at it. True on a host that needs no profile, when
    neither path can have one, and for an install that is not under ``sudo -H``
    (*layout* is ``None``). On every host "no" when the account cannot run *stable*
    (:func:`_account_can_run`), and when it is refused and *launcher* is not.

    One answer for the unit and the profile: on "no" :func:`kirocrew_bin` names the
    running launcher and :func:`apparmor.service_attachment` keeps its exact path.
    The unattended update then waits for a new ``service install``, unless the link
    already led to a newer version when the service was installed.
    """
    if layout is None:
        return True
    from kiro_crew.service import apparmor, linux  # circular import: both import this module

    uid = linux._current_uid(os.environ.get("SUDO_USER", "").strip())
    if uid is None:
        return True
    resolved, _problem = apparmor.validate_exec_path(stable, expected_uid=uid)
    if not _account_can_run(uid, stable):
        return False
    if resolved is None and apparmor.validate_exec_path(launcher, expected_uid=uid)[0] is not None:
        return False
    if not apparmor.should_install()[0]:
        return True
    if os.environ.get("KIROCREW_SERVICE_BIN", "").strip() or not layout.stable_link_is_ours():
        return False  # the unit does not name the link
    if resolved is None:
        return True  # neither gets a profile
    attachment = apparmor.layout_attachment(resolved, layout, uid)
    installed = os.path.realpath(layout.legacy / "bin" / "kirocrew")
    return attachment != str(resolved) and apparmor.attachment_covers(attachment, installed)


def _service_account_layout() -> "ManagedVenvLayout | None":
    """The ``SUDO_USER`` account's managed-venv layout when this process acts for
    that account from another home, else ``None`` (this process's own is right).

    ``sudo -H kirocrew service install`` runs the user's own install with root's
    ``HOME`` and without ``KIROCREW_HOME``, so this process's layout is one beside
    root's data home, which holds none of the trees the unit and its AppArmor
    profile name. A ``KIROCREW_HOME`` of ``~`` or ``~/...`` is read from the
    account's home, as the service reads it. An explicit ``KIROCREW_VENV`` still
    wins, and so does this process's own layout when it runs from one of its trees.
    """
    account = os.environ.get("SUDO_USER", "").strip()
    if (
        account in ("", "root")
        or not sys.platform.startswith("linux")
        or os.environ.get("KIROCREW_VENV", "").strip()
    ):
        return None
    from kiro_crew.platform.wheel_engine_layout import (
        ManagedVenvLayout,
        running_from_managed_venv,
    )
    from kiro_crew.service import linux  # circular import: linux imports this module at load

    if running_from_managed_venv():
        return None
    legacy = Path(f"{_service_data_home(linux._home_for_user(account))}-venv")
    return ManagedVenvLayout(legacy=legacy, stable_link=legacy.with_name(f"{legacy.name}-current"))


def _service_data_home(home: str) -> Path:
    """The data home the installed service resolves when its ``HOME`` is *home*.

    ``config_dir()``'s rule for the ``KIROCREW_HOME`` the service is given
    (:func:`_service_crew_home`): one that leads to a system directory is ignored,
    like an unset one, and the default data home is used.
    """
    crew_home = _service_crew_home()
    if crew_home:
        in_home = crew_home == "~" or crew_home.startswith("~/")
        expanded = home + crew_home[1:] if in_home else os.path.expanduser(crew_home)
        # realpath, not resolve(): that raises on a symlink loop.
        override = Path(os.path.realpath(expanded))
        if not _is_unsafe_home(override):
            return override
    return Path(home, CONFIG_DIR_NAME)


def service_venv_layout() -> "ManagedVenvLayout":
    """The managed-venv layout the installed service's program belongs to.

    The one layout the unit's ``ExecStart`` and ``PATH``, its AppArmor attachment
    and the status check of a loaded unit read, so they never disagree. This
    process's own, except as :func:`_service_account_layout` says.
    """
    from kiro_crew.platform import wheel_engine

    return _service_account_layout() or wheel_engine.managed_venv_layout()


def _in_mount(path: str) -> bool:
    """Whether *path*, as written or resolved, is inside an AppImage runtime mount."""
    from kiro_crew.config.paths import _in_ephemeral_tree

    return _in_ephemeral_tree(Path(path)) or _in_ephemeral_tree(Path(os.path.realpath(path)))


def service_exec_path(bin_path: str) -> str:
    """The program a service definition runs for *bin_path* (a
    :func:`kirocrew_bin` result): the unit's ``ExecStart``, the launchd
    launcher's ``exec`` target.

    *bin_path* itself, except that a path in a Toolbox tool-version dir is named
    through the Toolbox launcher (:func:`toolbox_launcher_for`), which runs
    whatever version is current: Toolbox removes old version dirs on later
    updates, and the service would then fail to start. ``KIROCREW_SERVICE_BIN``
    is used as given at install. The service does not keep that variable, so a
    later heal at gateway start (``macos._repoint_versioned_launcher``) still
    replaces a target inside a managed-update version folder: the next update
    removes that folder.

    Only the program the manager starts moves. The launcher itself is a
    dispatcher every Toolbox tool shares, so the AppArmor profile is never
    attached to it: :func:`service_attach_path` names the file to attach to.

    The launcher is used only when the version's own ``bin/<name>`` script, the
    file it execs and the profile attaches to, is there too; otherwise
    *bin_path* is kept, so the program started and the attach point never part.
    """
    if os.environ.get("KIROCREW_SERVICE_BIN", "").strip():
        return bin_path
    launcher = toolbox_launcher_for(bin_path)
    if launcher is None or _toolbox_version_script(bin_path) is None:
        return bin_path
    return launcher


def service_attach_path(bin_path: str) -> str:
    """The file the service's path-attached AppArmor profile is attached to.

    *bin_path* (a :func:`kirocrew_bin` result) when the service runs it
    directly. When :func:`service_exec_path` starts the Toolbox launcher
    instead, the launcher never execs *bin_path*: it execs the version's own
    ``<version>/bin/<name>`` script, which then runs the interpreter. So that
    script is the attach point; the kernel applies the profile at its
    ``execve()``, and every exec under it inherits the profile while no other
    profile attaches. :func:`kiro_crew.service.apparmor.service_attachment`
    widens it to every version of this tool.
    """
    if service_exec_path(bin_path) == bin_path:
        return bin_path
    return _toolbox_version_script(bin_path) or bin_path


def _toolbox_version_script(path: str) -> str | None:
    """The version's own ``bin/<name>`` script for a *path* inside a Toolbox
    tool-version dir, when it is an executable file, else ``None``."""
    found = _toolbox_version_parts(path)
    if found is None:
        return None
    version_root, name = found
    script = PurePath(version_root, "bin", name)
    try:
        if os.path.isfile(script) and os.access(script, os.X_OK):
            return str(script)
    except (OSError, ValueError):
        return None
    return None


def _toolbox_version_parts(path: str) -> "tuple[PurePath, str] | None":
    """``(<home>/.toolbox/tools/<tool>/<version>, <name>)`` for a *path* inside
    a Toolbox tool-version dir, else ``None``. *path* is read as given."""
    parts = PurePath(path).parts
    for i in range(len(parts) - 4):
        if parts[i : i + 2] == (".toolbox", "tools"):
            return PurePath(*parts[: i + 4]), parts[-1]
    return None


def toolbox_launcher_for(path: str) -> str | None:
    """The Toolbox launcher for *path* when it lies in a tool-version dir, else ``None``.

    Toolbox installs each version under ``<home>/.toolbox/tools/<tool>/<version>/``
    and puts one launcher per command in ``<home>/.toolbox/bin``. *path* is read
    as given, not resolved, so the home spelling is kept. ``None`` also when that
    launcher is not an executable file, so the caller keeps *path*.
    """
    found = _toolbox_version_parts(path)
    if found is None:
        return None
    version_root, name = found
    launcher = PurePath(*version_root.parts[:-3], "bin", name)
    try:
        if os.path.isfile(launcher) and os.access(launcher, os.X_OK):
            return str(launcher)
    except (OSError, ValueError):
        return None
    return None


def _running_install_bin() -> str | None:
    """The console script beside ``sys.executable``, or ``None``.

    The interpreter's ``bin/`` directory is used as-is, not resolved: a venv's
    ``bin/python3`` is a symlink to the base interpreter, and resolving it
    would leave the venv entirely.
    """
    from kiro_crew.config.paths import _in_ephemeral_tree, _in_linked_git_worktree

    sibling = Path(sys.executable).parent / (
        "kirocrew.exe" if os.name == "nt" else "kirocrew"
    )
    try:
        if not (sibling.is_file() and os.access(sibling, os.X_OK)):
            return None
        resolved = sibling.resolve()
    except OSError:
        return None
    if _in_linked_git_worktree(resolved) or _in_ephemeral_tree(resolved):
        return None
    return str(sibling)


def service_environment(home: str) -> "dict[str, str]":
    """Build the environment baked into the installed service.

    launchd and systemd start a service with a minimal, non-login environment,
    so everything the gateway relies on is captured at install time. One source
    for the plist ``EnvironmentVariables`` and the unit ``Environment=`` lines,
    so the two managers cannot drift.

    Keys:

    * ``HOME`` / ``PATH`` — always set; ``PATH`` per :func:`service_path`.
    * ``LANG`` / ``LC_ALL`` — a fixed UTF-8 locale, so a subprocess reading a
      non-ASCII file does not fail under ``US-ASCII`` (launchd sets no locale).
      Not the installer's own: a ``LANG=C`` install would bake a non-UTF-8
      ``LC_ALL`` that also blocks PEP 538 coercion, and a UTF-8-named installer
      locale may not exist on the host. ``C.UTF-8`` on Linux; macOS BSD libc
      has no ``C.UTF-8``, so Darwin uses ``en_US.UTF-8``.
    * ``KIROCREW_KIRO_BIN`` — only when the installer sets it, made absolute.
      The readiness ``whoami`` probe's real-home fallback keys off it; dropping
      it would leave the gateway not signed in.
    * ``KIROCREW_NODE_BIN_DIR``: only when the installer sets it to one
      absolute dir. It puts that Node ahead of nvm's on the MCP search path
      (:mod:`kiro_crew.env_node_pins`); a relative value or one carrying a
      ``:`` would add PATH entries nobody named, so it is dropped.
    * ``KIROCREW_PORT`` / ``KIROCREW_HOME`` — only when the installer sets
      them, so the service binds the same port and runs the same crew.
    """
    utf8_locale = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
    env = {
        "HOME": home,
        "PATH": service_path(home),
        "LANG": utf8_locale,
        "LC_ALL": utf8_locale,
        # Cross-platform marker for runtime policies that differ in a managed
        # background service. Older definitions without it are diagnosed by
        # ``kirocrew doctor`` and regenerated with ``kirocrew service install``.
        "KIROCREW_SERVICE_MANAGED": "1",
    }
    kiro_bin = os.environ.get("KIROCREW_KIRO_BIN", "").strip()
    if kiro_bin:
        env["KIROCREW_KIRO_BIN"] = os.path.abspath(kiro_bin)
    # Deferred for the reason _mise_shims_dir gives; the one check the MCP search
    # path applies to the same variable, so the two cannot drift apart.
    from kiro_crew.env import _validated_bin_dir

    node_bin = _validated_bin_dir(os.environ.get("KIROCREW_NODE_BIN_DIR", ""))
    if node_bin:
        env["KIROCREW_NODE_BIN_DIR"] = node_bin
    # KIROCREW_PORT is the only input DASHBOARD_PORT reads, so without it the
    # service can only bind the default 5476. Captured from the installer:
    # `KIROCREW_PORT=5477 kirocrew service install` bakes 5477 into the unit.
    # Not validated here: `cli.py`'s main() already rejects a bad value before
    # any subcommand runs, and a second check would drift from it. Rejecting
    # (not dropping) matters: a dropped value would install the default port.
    port = os.environ.get("KIROCREW_PORT", "").strip()
    if port:
        env["KIROCREW_PORT"] = port
    crew_home = _service_crew_home()
    if crew_home:
        env["KIROCREW_HOME"] = crew_home
    return env


def _service_crew_home() -> str:
    """The ``KIROCREW_HOME`` baked into the installed service, or ``""`` for none.

    Without it the service resolves the default ``~/.kiro/crew`` and silently
    starts a new, empty crew beside the one the installer uses. Made absolute
    because the service runs from a different cwd. A leading ``~`` stays as typed:
    ``config_dir()`` expands it against the baked ``HOME``, and expanding it here
    would name root's home under ``sudo -H``. Unstripped, because ``config_dir()``
    resolves the raw value: a trimmed copy would name a different directory from
    the installer's own. Not normalized either: ``abspath()`` collapses ``..``
    before symlinks resolve, so it could name another directory than
    ``config_dir()``'s ``resolve()``. A pod's home is throwaway (``pod down``
    deletes it), so it is never baked.
    """
    crew_home = os.environ.get("KIROCREW_HOME", "")
    if not crew_home or os.environ.get("KIROCREW_POD"):
        return ""
    if crew_home.startswith("~") or os.path.isabs(crew_home):
        return crew_home
    return os.path.join(os.getcwd(), crew_home)


def service_dotenv(
    environ: "Mapping[str, str] | None" = None, plat: "Platform | None" = None
) -> "tuple[Path, str]":
    """The ``.env`` the installed service reads, and the account to edit it as.

    ``sudo kirocrew service install`` on systemd runs the unit as ``SUDO_USER``
    with that account's passwd home (``linux_unit._current_user`` and
    ``_home_for_user``), while this process's home is root's under ``sudo -H``,
    so :func:`loader.env_path` would name a file the service never reads. In
    every other case it is that file and the account is ``""``: no ``sudo``,
    launchd (whose plist bakes this process's home), or ``KIROCREW_HOME`` set
    (its own caveat applies).
    """
    source = os.environ if environ is None else environ
    account = source.get("SUDO_USER", "").strip()
    if (
        account in ("", "root")
        or _home_override_is_set(environ)
        or (plat or current_platform()) is not Platform.SYSTEMD
    ):
        return loader.env_path(), ""
    from kiro_crew.service import linux  # circular import: linux imports this module at load

    return Path(linux._home_for_user(account), CONFIG_DIR_NAME, ".env"), account


def api_key_will_be_dropped(environ: "Mapping[str, str] | None" = None) -> bool:
    """Return whether an API-key credential is set but invisible to the service.

    Deliberately the ONLY function that touches the credential, and it returns a
    bool rather than any string built from it. The message is assembled
    separately in :func:`headless_auth_warning` from a constant name and a path,
    so no value read here can reach a print, a log, or a return value — the
    no-disclosure property is structural rather than something a reader has to
    verify by following the formatting.

    True when the installer's environment defines a non-blank ``KIRO_API_KEY``
    that ``.env`` does not already carry. Only the presence of the NAME is
    inspected in ``.env``; its value is never read.
    """
    source = os.environ if environ is None else environ
    if not source.get(_AUTH_ENV_VAR, "").strip():
        return False
    try:
        names = _names_defined_in_env_file(service_dotenv(environ)[0])
    except loader.EnvFileWideEncodingError:
        # The gateway reads a wide file as unset, so the key is dropped.
        return True
    return _AUTH_ENV_VAR not in names


def headless_auth_warning(environ: "Mapping[str, str] | None" = None) -> str:
    """Return a warning when API-key auth will not survive ``service install``.

    The readiness probe forwards ``KIRO_API_KEY`` to ``whoami`` only from the
    GATEWAY's environment, and the service starts with a minimal one, so a key
    exported in the installing shell is lost. Unless a ``kiro-cli login`` store
    under the baked ``HOME`` covers it, the dashboard then asks for a sign-in.

    The key is NOT added to :func:`service_environment`: the unit in
    ``/etc/systemd/system`` and the ``0644`` override file are readable by every
    local user. ``~/.kiro/crew/.env`` is the supported home:
    ``load_credentials()`` reads every key from it at boot and enforces ``0600``.

    The returned text is built only from the variable NAME and the ``.env``
    path, never the value (see :func:`api_key_will_be_dropped`). Empty when
    there is nothing to warn about.
    """
    if not api_key_will_be_dropped(environ):
        return ""
    dotenv, account = service_dotenv(environ)
    try:
        _names_defined_in_env_file(dotenv)
    except loader.EnvFileWideEncodingError as exc:
        # Appending UTF-8 after a UTF-16/UTF-32 mark leaves a file the gateway
        # still reads as unset, so the re-save is the only step to give.
        return _with_crew_home_caveat(
            [
                f"Note: {_AUTH_ENV_VAR} is set in this shell but the service will not",
                "   inherit it, and the .env it would read the key from cannot be read:",
                "",
                f"     {loader.undecodable_env_message(dotenv, exc)}",
                "",
                f"   Then add {_AUTH_ENV_VAR} to it (0600) and restart the service:",
                f"     {restart_command_hint()}",
            ],
            environ,
            account,
        )
    # The append must never CREATE the file: under a 022 umask a fresh .env is
    # 0644 until load_credentials() next tightens it. Pre-create and chmod first,
    # which also repairs an already-loose file.
    #
    # shlex.quote because the line is pasted verbatim: an unquoted path with a
    # space word-splits, and the redirect would land the key in a different
    # 0644 file that load_credentials() never tightens.
    #
    # One && chain, so nothing is appended when the chmod fails, and the echo ends
    # a last line written without a newline, which the key would otherwise join.
    target = shlex.quote(str(dotenv))
    remedy = (
        f"touch {target} && chmod 600 {target} && echo >> {target} &&\n"
        f"       printf '%s\\n' \"{_AUTH_ENV_VAR}=${_AUTH_ENV_VAR}\" >> {target}"
    )
    lines = [
        f"Note: {_AUTH_ENV_VAR} is set in this shell but the service will not",
        "   inherit it, so unless kiro-cli has a login credential store to fall",
        "   back on, the dashboard will report a signed-out state. Add it",
        f"   to {dotenv} (0600) and restart the service:",
        "",
        f"     {remedy}",
        f"     {restart_command_hint()}",
    ]
    return _with_crew_home_caveat(lines, environ, account)


def _with_crew_home_caveat(
    lines: "list[str]", environ: "Mapping[str, str] | None", account: str = ""
) -> str:
    """Join a warning's lines, adding the caveat on whose ``.env`` it is when one applies.

    *account* is :func:`service_dotenv`'s: the file is in that account's home,
    so its remedy runs as that account, or root would own a file the service
    cannot read.

    Not named ``*home_no*``: CodeQL's private-data name heuristic reads that as a
    home phone number and flags every printed warning built here as sensitive.

    The ``.env`` named above lives under this shell's ``KIROCREW_HOME``. The
    service runs that home only when its definition was installed from a shell
    with the same value and no override file (Linux ``/etc/kirocrew``) sets
    another, which neither install nor doctor can see from here.
    """
    if account:
        lines += [
            "",
            f"   Run the lines that write the file as {account}, not under sudo, so",
            "   the file is owned by the account the service runs as.",
        ]
    if _home_override_is_set(environ):
        lines.append("")
        lines.append("   KIROCREW_HOME is set here, but a service installed from a shell")
        lines.append("   with another value, or whose override file sets its own, runs a")
        lines.append("   different home, so confirm that path is the home it starts with.")
    return "\n".join(lines)


def _home_override_is_set(environ: "Mapping[str, str] | None" = None) -> bool:
    """Whether the installer overrides the crew home.

    The service bakes that home, but a unit from another shell or an override
    file can still name a different one, so the ``.env`` path is unconfirmed.
    """
    source = os.environ if environ is None else environ
    return bool(source.get("KIROCREW_HOME", "").strip())


def _names_defined_in_env_file(path: Path) -> "set[str]":
    """Return the variable names a ``.env`` file assigns a NON-BLANK value.

    Reads the file through ``load_credentials()``'s own parser
    (``loader.parse_env_lines``: last assignment wins), including its skip of a
    blank value: a bare ``NAME=`` never reaches ``os.environ``, so it counts as
    absent, also after an earlier non-blank assignment of the same name.

    Values are checked for emptiness and otherwise discarded. An unreadable or
    absent file yields an empty set, so the caller warns (the safe direction).
    A UTF-16 or UTF-32 file raises
    :class:`~kiro_crew.config.loader.EnvFileWideEncodingError` instead, because
    its remedy is a re-save, not an append.
    """
    try:
        raw = loader.read_env_text(path, encoding="utf-8")
    except loader.EnvFileWideEncodingError:
        raise
    except (OSError, UnicodeDecodeError):
        return set()
    # The final map, as load_credentials() reads it: a later ``NAME=`` overrides
    # an earlier value, and that blank value never reaches ``os.environ``.
    return {name for name, value in loader.parse_env_lines(raw).items() if value}


def service_path(home: str) -> str:
    """Build the PATH for the gateway's service environment.

    Snapshots the installer's ``$PATH`` so the gateway's subprocesses resolve
    as they did in the installing shell, with ``~/.local/bin`` and the POSIX
    defaults prepended and duplicates removed in order.

    On Linux and macOS the mise shims dir (:func:`_mise_shims_dir`) follows
    ``~/.local/bin``, ahead of the system dirs: the unit or plist keeps this
    PATH until the next install, so a Node mise installs later is found only
    through the shims; without them ``#!/usr/bin/env node`` runs the system
    Node. That is also the order ``mise activate`` gives a shell.

    nvm bin dirs on the installer's ``$PATH`` (:func:`_nvm_bin_dirs`) follow the
    shims for the same reason: nvm has no shims, so the versioned bin dir the
    installing shell resolved ``node`` from is the only way the service finds
    that Node instead of an older one in ``/usr/local/bin`` or ``/usr/bin``. On
    macOS ``/opt/homebrew/bin`` follows them: the MCP search path
    (:func:`kiro_crew.env.augmented_path`) puts a fixed guess this PATH lacks
    right after the nearest higher-ranked one it lists, here the shims, which is
    ahead of the nvm dir, so without that entry a Homebrew ``node`` still wins.

    Under ``sudo`` the installer's PATH is sudo's ``secure_path``: it names no
    nvm dir, and it may name root's own dirs. On Linux, entries under root's home
    are dropped when *home* is another account's (:func:`_without_root_home`),
    and when no nvm dir is left :func:`_sudo_user_nvm_bin_dirs` reads the
    ``SUDO_USER`` account's nvm install from *home*. A LaunchAgent belongs to the
    account that installs it, so macOS has no such case.

    An entry names a versioned install tree only where ``ExecStart`` does too
    (:func:`_persistable_path_entry`): the next update replaces that tree.

    An installer entry that is not absolute, or that holds a control character,
    is dropped (:func:`inheritable_path_entry`), as the cutover's ``PATH`` drops it.
    So is one inside an AppImage runtime mount: the mount goes away when the app
    exits, and another account could then recreate the folder.

    The installer's ``$PATH`` is split on the host's ``os.pathsep``: on Windows
    a ``:`` split cuts ``C:\\x;C:\\y`` into ``\\x;C``, a UNC-looking piece.
    """
    env_path = [
        _persistable_path_entry(p, home)
        for p in os.environ.get("PATH", "").split(os.pathsep)
        if inheritable_path_entry(p)
    ]
    required = [f"{home}/.local/bin"]
    linux, darwin = sys.platform.startswith("linux"), sys.platform == "darwin"
    if linux:
        env_path = _without_root_home(env_path, home)
    if (linux or darwin) and (shims := _mise_shims_dir(home)):
        required.append(shims)
    if linux:
        required += _nvm_bin_dirs(env_path) or _sudo_user_nvm_bin_dirs(home)
    elif darwin and (nvm_dirs := _nvm_bin_dirs(env_path)):
        required += [*nvm_dirs, "/opt/homebrew/bin"]
    required += [
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    # dict.fromkeys dedupes on first occurrence and preserves insertion order,
    # so the required prefixes keep their precedence over the installer's $PATH.
    # Every entry, the required ones too: mise's dir comes from the environment.
    return ":".join(e for e in dict.fromkeys(required + env_path) if not _in_mount(e))


def _persistable_path_entry(entry: str, home: str) -> str:
    """*entry* as the service PATH may persist it.

    A managed-venv dir (``crew-venv-<version>/bin``) is named through
    ``crew-venv-current``, unless the unit would not name its launcher through that
    link (:func:`profile_follows_link`). A Toolbox tool-version dir under
    ``~/.toolbox/tools/`` is replaced by ``~/.toolbox/bin``, which reaches
    every tool across updates; the next update removes that version.
    """
    from kiro_crew.platform.tree_liveness import through_stable_link

    toolbox_tools = PurePosixPath(home, ".toolbox", "tools")
    if PurePosixPath(entry).is_relative_to(toolbox_tools):
        return str(PurePosixPath(home, ".toolbox", "bin"))
    layout = _service_account_layout()
    stable = through_stable_link(entry, layout)
    if stable == entry or profile_follows_link(f"{stable}/kirocrew", f"{entry}/kirocrew", layout):
        return stable
    return entry


def _mise_shims_dir(home: str) -> str | None:
    """mise's shims dir for *home*, or ``None`` when it is not one absolute dir.

    The data dir comes from :func:`kiro_crew.env.mise_data_dir` (``MISE_DATA_DIR``,
    then ``XDG_DATA_HOME``, then ``~/.local/share/mise``), read from the
    installer's environment like the rest of this PATH. A relative value, or one
    carrying a PATH separator, is refused: the service has no meaningful cwd, and
    a ``:`` would split into extra PATH entries.
    """
    # Deferred: kiro_crew.env pulls in heavier optional imports than this module.
    from kiro_crew.env import mise_data_dir

    shims = os.path.join(mise_data_dir(home), "shims")
    if ":" in shims or "\0" in shims or not os.path.isabs(shims):
        return None
    return shims


def _nvm_bin_dirs(env_path: list[str]) -> list[str]:
    """nvm's versioned Node bin dirs among *env_path*, in their PATH order.

    Read from the installer's PATH rather than ``$NVM_BIN``: nvm exports that
    variable only in shells that source ``nvm.sh``, and ``sudo`` typically drops
    it, while the PATH entry is what actually resolved ``node`` for the
    installer. An entry matches only as an absolute
    ``<root>/versions/node/<version>/bin``, where ``<root>`` is one nvm itself
    installs to: a dir named ``.nvm`` (the default) or ``nvm`` (the
    ``$XDG_CONFIG_HOME/nvm`` default), or the installer's ``$NVM_DIR``. So an
    unrelated dir is never promoted ahead of the system dirs.
    """
    nvm_dir = os.environ.get("NVM_DIR", "")
    nvm_root = PurePosixPath(nvm_dir) if nvm_dir.startswith("/") else None
    dirs = []
    for p in env_path:
        path = PurePosixPath(p)
        parts = path.parts
        if not (p.startswith("/") and len(parts) >= 6
                and parts[-4:-2] == ("versions", "node") and parts[-1] == "bin"):
            continue
        root = path.parents[3]
        if root.name in (".nvm", "nvm") or root == nvm_root:
            dirs.append(p)
    return dirs


def _root_home() -> str:
    """Root's home from its passwd entry, else ``/root``."""
    try:
        import pwd  # Unix-only; lazy so this module still imports on Windows.

        return pwd.getpwuid(0).pw_dir or "/root"
    except Exception:
        return "/root"


def _without_root_home(env_path: list[str], home: str) -> list[str]:
    """*env_path* without entries under root's home, when *home* is not root's.

    ``sudo kirocrew service install`` runs as root but the unit runs as
    ``SUDO_USER``, which cannot use root's ``~/.local/bin`` and the like.
    """
    root_home = PurePosixPath(_root_home())
    if root_home == PurePosixPath("/") or PurePosixPath(home) == root_home:
        return env_path
    return [p for p in env_path if not PurePosixPath(p).is_relative_to(root_home)]


# How many alias files one lookup follows: ``default`` -> ``lts/*`` -> ``lts/jod``
# is nvm's longest chain; the cap also ends an alias loop.
_NVM_ALIAS_HOPS = 4


def _sudo_user_nvm_bin_dirs(home: str) -> list[str]:
    """The ``SUDO_USER`` account's nvm Node bin dir under *home*, as a list.

    For a ``sudo`` install, whose PATH names no nvm dir. Reads files only and
    runs nothing from *home* (no ``nvm.sh``, no login shell), because this runs
    as root. Roots are ``~/.nvm`` then ``~/.config/nvm``; the installer's
    ``NVM_DIR`` and ``XDG_CONFIG_HOME`` are root's, so they are not used. The
    first root with an installed version gives the version ``alias/default``
    names (:func:`_nvm_alias_version`), else its newest version. Empty when not
    under ``sudo`` for another account, or when no version holds ``node``.
    """
    if os.environ.get("SUDO_USER", "").strip() in ("", "root"):
        return []
    # Deferred for the reason _mise_shims_dir gives.
    from kiro_crew.env import _has_node, _node_version_key

    for root in (Path(home, ".nvm"), Path(home, ".config", "nvm")):
        versions = root / "versions" / "node"
        try:
            installed = sorted(
                (
                    p.name
                    for p in versions.iterdir()
                    if _node_version_key(p.name)[0] and _has_node(p / "bin")
                ),
                key=_node_version_key,
                reverse=True,
            )
        except OSError:
            continue
        if installed:
            alias = _nvm_alias_version(root, installed)
            if alias == "system":
                return []  # the account chose the system Node over nvm's
            return [str(versions / (alias or installed[0]) / "bin")]
    return []


def _nvm_alias_version(root: Path, installed: list[str]) -> str | None:
    """The installed version nvm's ``default`` alias under *root* names, or ``None``.

    An alias names a version (``v22.22.2``), a version prefix (``22``), ``node``
    / ``stable`` (the newest), ``system`` (returned as is: the account chose the
    system Node), or another alias file (``lts/*`` -> ``lts/jod``).
    *installed* is newest first, so a prefix picks its newest match.
    """
    value = "default"
    # One read past the last alias file: it finds no file, so the value it holds is final.
    for _ in range(_NVM_ALIAS_HOPS + 1):
        if ".." in PurePosixPath(value).parts or value.startswith("/"):
            return None
        target = _read_nvm_alias(root / "alias" / value)
        if target is None:
            break
        value = target
    else:
        return None
    if value == "default":
        return None
    if value == "system":
        return "system"
    if value in ("node", "stable"):
        return installed[0]
    prefix = value[1:] if value[:1] == "v" else value
    return next((v for v in installed if v[1:] == prefix or v[1:].startswith(prefix + ".")), None)


def _read_nvm_alias(path: Path) -> str | None:
    """First line of the alias file *path*, or ``None`` when it is not a plain file.

    Opened without following a symlink and without blocking, then checked to be
    a regular file: this runs as root on a file another account controls, so a
    FIFO there must not hang the install.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        raw = os.read(fd, 256)
    except OSError:
        return None
    finally:
        os.close(fd)
    lines = raw.decode("utf-8", "replace").strip().splitlines()
    return lines[0].strip() if lines else None


class Platform(enum.Enum):
    """Supported service-management platforms."""

    # System-level systemd. Unit lives at /etc/systemd/system/, write
    # and control commands require sudo. The name reflects the privilege
    # model: a user-level (~/.config/systemd/user/) variant doesn't work
    # on older systemd (e.g. 219), so we don't ship one.
    SYSTEMD = "systemd"
    LAUNCHD = "launchd"
    UNSUPPORTED = "unsupported"


def current_platform() -> Platform:
    """Return the platform whose service manager we should target.

    Linux with systemctl on PATH → SYSTEMD.
    macOS with launchctl on PATH → LAUNCHD.
    Anything else → UNSUPPORTED.
    """
    if sys.platform.startswith("linux") and shutil.which("systemctl"):
        return Platform.SYSTEMD
    if sys.platform == "darwin" and shutil.which("launchctl"):
        return Platform.LAUNCHD
    return Platform.UNSUPPORTED


def restart_command_hint() -> str:
    """Return the shell command that actually restarts the installed gateway.

    The scopes are not interchangeable, so the wrong one is a dead end:

    * ``SYSTEMD`` with ONLY the **system** unit file
      (:data:`kiro_crew.service.linux.UNIT_PATH`) — ``systemctl --user`` fails
      on AL2 and addresses the wrong manager elsewhere: ``sudo systemctl
      restart kirocrew``.
    * ``SYSTEMD`` with ONLY the **per-user** unit file
      (:func:`kiro_crew.service.linux.user_unit_file_path`, the SELinux
      remedy's) — the system command answers ``Unit kirocrew.service not
      found``: ``systemctl --user restart kirocrew``.
    * Anything else — launchd, unsupported, neither file (a foreground
      gateway), or BOTH files (which says nothing about which scope runs) —
      ``kirocrew restart``, which reads both managers.

    Decided by two stats, never by spawning ``systemctl``, because it runs in
    the gateway's update path and at install time. Under ``sudo -H`` the user
    file resolves against root's home and is not found, so the answer is the
    CLI. A stat can still block on a disconnected network home, so the async
    update-failure handler calls this through ``asyncio.to_thread``, never on
    the event loop. The paths live in the Linux module (its tests patch
    ``UNIT_PATH``), imported at call time because it imports this module.
    """
    if current_platform() is Platform.SYSTEMD:
        from kiro_crew.service import (  # circular import: linux imports this module at load
            linux,
        )

        system_present = linux.UNIT_PATH.is_file()
        user_present = linux.user_unit_file_path().is_file()
        if system_present and not user_present:
            return system_restart_command_hint()
        if user_present and not system_present:
            return user_restart_command_hint()
    return "kirocrew restart"


def system_restart_command_hint() -> str:
    """The command that restarts the SYSTEM systemd unit by hand — the string
    :func:`restart_command_hint` answers on a systemd host, spelled once.

    Unconditional on purpose: :mod:`kiro_crew.service.linux` only ever drives
    systemd, so its report must not become ``kirocrew restart`` just because the
    process building it (a test on another platform) is not on a systemd host.
    """
    return f"sudo systemctl restart {SERVICE_NAME}"


def user_restart_command_hint() -> str:
    """The command that restarts the PER-USER systemd unit by hand.

    The SELinux remedy's unit lives in the calling account's own manager; under
    ``sudo`` the command would address root's and fail with ``Unit
    kirocrew.service not found``. Spelled once so the restart report and the
    remedy text cannot drift.
    """
    return f"systemctl --user restart {SERVICE_NAME}"


# The three ways one scope's restart fails (:attr:`ScopeRestart.kind`), kept
# apart because each has its own remedy. REFUSED: the manager did not run it
# (no privilege, unreachable bus); rerun with the right privilege or shell.
# NOT_UP: it ran and the gateway is not up; read the journal. UNCONFIRMED: the
# manager stopped answering mid-restart, so the unit's health is unknown.
RESTART_REFUSED = "refused"
RESTART_NOT_UP = "not-up"
RESTART_UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True)
class ScopeRestart:
    """One scope's outcome from a service restart, for the CLI to print.

    ``scope`` names the manager (``system`` / ``user`` on Linux, ``launchd`` on
    macOS). ``ok`` is the whole verdict: the manager ran the restart AND the
    unit was up once its start had had time to fail. When False, ``reason``
    says what happened in the manager's own words and the unit's real state,
    ``kind`` is one of :data:`RESTART_REFUSED` / :data:`RESTART_NOT_UP` /
    :data:`RESTART_UNCONFIRMED`, and ``hint`` is the command for THAT kind and
    THAT scope: the restart to run by hand, the journal to read, or the status
    to check.
    """

    scope: str
    ok: bool
    reason: str = ""
    kind: str = ""
    hint: str = ""


@dataclass(frozen=True)
class RestartReport:
    """What a service restart did, one :class:`ScopeRestart` per scope acted on.

    Empty ``outcomes`` means no scope had a running unit, so nothing was
    restarted and the caller falls back to its foreground-gateway path — read
    :attr:`attempted`, because an attempted restart that failed must NOT take
    that path (it would spawn an unmanaged gateway beside an installed unit).
    The report is truthy exactly when :attr:`ok` — a report is the answer to
    "did the restart take?" first, so the callers that ask only that
    (``if restart_service():``) read it as the bool it replaces — and the
    failure path reads :attr:`restarted` and :attr:`failures` for what to tell
    the operator, per scope: with a unit running in BOTH scopes (a stale
    crash-looping system unit beside the working per-user one) one scope
    restarts and the other does not, and "the gateway was not restarted" would
    be false for the gateway the operator uses.
    """

    outcomes: tuple[ScopeRestart, ...] = ()

    @property
    def attempted(self) -> bool:
        return bool(self.outcomes)

    @property
    def ok(self) -> bool:
        """At least one scope was restarted and every one of them came back up."""
        return bool(self.outcomes) and all(o.ok for o in self.outcomes)

    @property
    def restarted(self) -> tuple[ScopeRestart, ...]:
        """The scopes whose unit the manager restarted and that stayed up."""
        return tuple(o for o in self.outcomes if o.ok)

    @property
    def failures(self) -> tuple[ScopeRestart, ...]:
        return tuple(o for o in self.outcomes if not o.ok)

    def __bool__(self) -> bool:
        return self.ok
