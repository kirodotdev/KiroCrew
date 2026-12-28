"""SSM Session Manager primitives for the cloud launcher.

Two kinds of SSM interaction:

1. **Run a command on the instance and read its output** — ``send-command`` +
   poll ``get-command-invocation``. Goes through the :mod:`cloud.aws` chokepoint
   (captured output), so it is unit-testable by mocking ``run_aws``.
2. **Open a long-lived port-forward tunnel** — ``start-session`` with the
   ``AWS-StartPortForwardingSession`` document. This is a streaming child
   process, so it is spawned directly with ``subprocess.Popen`` (not through the
   capture-only chokepoint). The argv builders are testable (the CLI head is
   resolved via the deploy engine's shared resolver).

Requires the ``session-manager-plugin`` on the client for #2 (bundled by the
launcher prerequisites); #1 needs only the ``aws`` CLI.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from kiro_crew import github_runner, platform_compat, terminal_safe
from kiro_crew.cloud import aws
from kiro_crew.cloud.ssm_forward_stdout import start_stdout_drain

# The Fargate task readiness read lives in ``ssm_task_exec``, served here for the
# callers and tests that read it from this module; its stderr cap bounds
# :func:`resolve_ssm_target`'s quote too.
from kiro_crew.cloud.ssm_task_exec import (  # noqa: F401 - re-exported
    _MAX_AWS_ERROR_CHARS,
    TaskExecReadiness,
    task_exec_readiness,
)
from kiro_crew.dashboard.urls import SSM_PORT_FORWARD_DOC
from kiro_crew.deploy.engine import (
    AwsToolLeftOff,
    aws_spawn_env,
    aws_tool_left_off,
    resolve_aws_bin,
    resolve_aws_tool_bin,
    resolve_aws_tool_bin_with_refusals,
)
from kiro_crew.instances.validation import (
    SsmTargetUnresolvedError,
    split_ecs_target,
    ssm_target_matches,
)
from kiro_crew.sandbox import without_python_env

logger = logging.getLogger(__name__)

# How long to wait for a send-command invocation to finish, and the poll gap.
_CMD_TOTAL_WAIT = 180
_CMD_POLL_INTERVAL = 3

#: How long kill_port_forward waits for the forward's process group to empty
#: after the SIGTERM it sends to members that outlived the wrapper, and after
#: the SIGKILL that follows when they do not exit.
_GROUP_TERM_GRACE_SECS = 2.0
_GROUP_KILL_WAIT_SECS = 5.0
#: Poll cadence of that wait.
_GROUP_EMPTY_POLL_SECS = 0.05

# Indirection so tests can patch out the poll sleep.
_sleep = time.sleep
_monotonic = time.monotonic

_SESSION_MANAGER_PLUGIN = "session-manager-plugin"
_SESSION_MANAGER_PLUGIN_DOC_URL = (
    "https://docs.aws.amazon.com/systems-manager/latest/userguide/"
    "session-manager-working-with-install-plugin.html"
)
#: The plugin release this module installs and each package's sha256, keyed by
#: its download directory. A copy of ``SSM_PLUGIN_VERSION`` / ``SSM_SHA256_*`` in
#: ``packaging/pins/aws-tools.env``, which the wheel does not ship;
#: ``test/test_installer_tool_pins.py`` keeps the two equal.
_SSM_PLUGIN_VERSION = "1.2.896.0"
_SSM_PLUGIN_SHA256 = {
    "mac": "d9d960f04acb5ba419e0a12f769f9af4f3263e098b9b63e2de659189c138341a",
    "mac_arm64": "b95139a76cb473654d92185c200ac65205244b20f96aeb240b53837ba4973084",
    "linux_64bit": "89a4a07fcb92169bdd2f07c2531acd11b84857338172e7638964aaa08fd5f0e3",
    "linux_arm64": "edb766755393202e1193f8d2578c356a5ce409182e618b302da4e9c253d05895",
    "ubuntu_64bit": "53f51fcc67314a4bf85888a38a3967cd41f8d0f28a60a9469a63acf935ba713e",
    "ubuntu_arm64": "914eeca87b18b55356c58be197080f73742b3ca60d3823f0a45670dc9056aa9c",
}

# Valid Unix username shape for the `sudo -u <run_as>` target. Anchored with
# ``\Z``, not ``$``: ``$`` also matches just before a trailing newline, so the
# ``$`` form accepted ``"ec2-user\n"`` — and ``run_as`` IS interpolated into the
# command string :func:`_wrap_remote_command` builds, where a newline begins a
# second shell line. No caller threads user input into ``run_as`` today (each
# passes the default, or a registry value already bounded with ``\Z`` by
# ``validation.validate_ssm_run_as``), so this was latent, not exploitable. It is
# fixed here because :func:`run_command`'s docstring promises the injection
# surface stays closed "if a caller ever threads user input through", and under
# ``$`` that promise did not hold.
_USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\Z")


@dataclass
class CommandResult:
    """Outcome of an SSM send-command run."""

    status: str  # Success | Failed | TimedOut | ...
    stdout: str
    stderr: str
    exit_code: int

    @property
    def ok(self) -> bool:
        return self.status == "Success" and self.exit_code == 0


@dataclass
class PluginInstallResult:
    """Outcome of installing the local AWS Session Manager plugin."""

    ok: bool
    message: str = ""


def run_command(
    instance_id: str,
    command: str,
    profile: str = "",
    region: str = "",
    *,
    run_as: str = "ec2-user",
    total_wait: int = _CMD_TOTAL_WAIT,
    poll_secs: float = _CMD_POLL_INTERVAL,
    start_within: int = 0,
    cancelled: Optional[Callable[[], bool]] = None,
) -> CommandResult:
    """Run a shell ``command`` on the instance via SSM and return its output.

    Uses ``AWS-RunShellScript``; wraps the command in ``sudo -u <run_as> -i`` so
    it runs as the KiroCrew user with a login shell (PATH, home). Blocks until
    the invocation completes or ``total_wait`` elapses, reading the invocation every
    *poll_secs* (at least one second). With *start_within* (at least 30), SSM drops a
    command that has not started running that many seconds after it was sent
    (``--timeout-seconds``), so a command the caller stopped waiting for never runs late. The time
    each read takes counts toward ``total_wait`` too. A *cancelled* that answers true stops
    the wait between reads with status ``Cancelled``; the command itself is left to the
    caller's teardown.

    ``run_as`` is charset-validated (Unix username shape) even though every
    caller uses the default today — this is the SSM command chokepoint, so the
    injection surface stays closed if a caller ever threads user input through.
    """
    if not _USERNAME_RE.match(run_as):
        raise aws.AWSError(f"invalid run_as user: {run_as!r}", action="ssm:SendCommand")
    wrapped = _wrap_remote_command(command, run_as)
    send = _send_command(instance_id, wrapped, profile, region, start_within)
    command_id = ""
    if isinstance(send, dict):
        command_id = send.get("Command", {}).get("CommandId", "")
    if not command_id:
        raise aws.AWSError("ssm send-command returned no CommandId", action="ssm:SendCommand")

    deadline = total_wait
    waited = 0.0
    while True:
        read_started = _monotonic()
        rc, out, err = aws.run_aws(
            [
                "ssm",
                "get-command-invocation",
                "--command-id",
                command_id,
                "--instance-id",
                instance_id,
                "--output",
                "json",
            ],
            profile,
            region,
        )
        if rc == 0:
            try:
                inv = json.loads(out or "{}")
            except json.JSONDecodeError:
                inv = {}
            status = inv.get("Status", "")
            if status in ("Success", "Failed", "Cancelled", "TimedOut"):
                raw_code = inv.get("ResponseCode", -1)
                try:
                    exit_code = int(raw_code)
                except (TypeError, ValueError):
                    exit_code = -1
                return CommandResult(
                    status=status,
                    stdout=inv.get("StandardOutputContent", ""),
                    stderr=inv.get("StandardErrorContent", ""),
                    exit_code=exit_code,
                )
        # "InvocationDoesNotExist" briefly after send — keep polling.
        waited += max(0.0, _monotonic() - read_started)
        if waited >= deadline:
            return CommandResult(status="TimedOut", stdout="", stderr=err, exit_code=-1)
        if cancelled is not None and cancelled():
            return CommandResult(status="Cancelled", stdout="", stderr="", exit_code=-1)
        interval = max(1.0, float(poll_secs))
        _sleep(interval)
        waited += interval


def build_port_forward_argv(
    target: str,
    remote_port: int,
    local_port: int,
    profile: str = "",
    region: str = "",
    document: str = "",
) -> list[str]:
    """Build the ``aws ssm start-session`` port-forward argv (testable).

    *target* is an EC2/SSM-managed instance id (``i-…``/``mi-…``) or an ECS task
    target (``ecs:<cluster>_<taskId>_<runtimeId>``) for the Fargate lane — hence
    "target" rather than "instance id". Both lanes use the SAME argv and the SAME
    ``AWS-StartPortForwardingSession`` document, which forwards to a port on the
    target itself; only the ``--target`` value differs. There is deliberately no
    branch here, so the EC2 argv cannot drift while the Fargate one is changed.

    Note this document takes no ``host`` parameter: the destination is the target,
    never a host the caller names, so the tunnel cannot be pointed at a third
    machine the target happens to be able to reach.

    *document* names a custom Session document whose ``portNumber`` is fixed (a
    Shared Crew owner scoping IAM to one port); it then takes ``localPortNumber``
    alone. Empty is the AWS-managed document above.

    The CLI head is resolved absolutely through the deploy engine's shared
    resolver so a GUI-launched gateway's minimal PATH still finds it.
    """
    argv = [
        resolve_aws_bin(),
        "ssm",
        "start-session",
        "--target",
        target,
        "--document-name",
        document or SSM_PORT_FORWARD_DOC,
        "--parameters",
        (
            f"localPortNumber={local_port}"
            if document
            else f"portNumber={remote_port},localPortNumber={local_port}"
        ),
    ]
    if region:
        argv += ["--region", region]
    if profile:
        argv += ["--profile", profile]
    return argv


def session_manager_plugin_installed() -> bool:
    """True when the local AWS Session Manager plugin is available.

    Resolved through the deploy engine's shared resolver, not a bare
    ``shutil.which``: the plugin's own installers target ``/usr/local/bin`` (and
    the Homebrew cask the brew prefix), neither of which is on the minimal
    launchd ``PATH`` a Finder/Dock-launched gateway inherits — so a bare probe
    reports "not installed" for a plugin that IS installed, and
    :func:`require_session_manager_plugin` would refuse every SSM tunnel before
    one is attempted. Same resolution the ``start-session`` argv head already
    uses, so probe and spawn agree.
    """
    return shutil.which(resolve_aws_tool_bin(_SESSION_MANAGER_PLUGIN)) is not None


def session_manager_plugin_left_off() -> Optional[AwsToolLeftOff]:
    """The accepted plugin that the ``aws`` and ``ssh`` children cannot find by name, or None.

    :func:`session_manager_plugin_installed` answers only whether the provenance check
    accepted a file. A child looks the plugin up by name on the PATH the deploy
    engine gives it, which leaves out a fallback dir the directory check refuses or
    that holds another refused tool, so an accepted plugin there is still not found.
    This reports that case and changes nothing about what is accepted, offered or
    started: the checks that turn Launch on and start a connect read
    :func:`session_manager_plugin_installed` as before.
    """
    return aws_tool_left_off(_SESSION_MANAGER_PLUGIN)


def left_off_step(folder: str) -> str:
    """What the administrator changes about *folder*, a plugin folder left off the child
    PATH, as the words after "ask the administrator ... to": no command, since changing
    the folder's owner or mode is the administrator's call."""
    # The strict policy refuses on root alone changing a file and on links, never on other accounts.
    if github_runner.strict_provider_bins():
        return (
            f"make {folder}, every folder above it and the aws and session-manager-plugin in "
            "it changeable only by root, with no symbolic links."
        )
    return f"stop other accounts from changing {folder} and the programs in it."


def session_manager_plugin_left_off_message(left_off: AwsToolLeftOff) -> str:
    """The sentence for *left_off*: the administrator's step, the failure, the check's reason."""
    step = left_off_step(f"the folder {left_off.directory}")
    return (
        f"Ask the administrator of the computer that runs the gateway to {step} Until then, "
        "Session Manager connects fail: the aws and ssh programs the gateway starts never "
        f"look in that folder for session-manager-plugin at {left_off.path}, because the "
        f"gateway leaves it off their PATH. What the folder check found: {left_off.reason}."
    )


@dataclass(frozen=True)
class PluginRefusal:
    """A Session Manager plugin (or ``aws`` CLI) that is installed but failed the provenance check.

    ``path`` is the candidate the resolver found and ``reason`` the check's own
    words. ``remedy_command`` is a copy-pasteable fix when one is known for this
    install, else "".

    ``code`` names the kind of refusal so a caller can say it in its own words
    (see :data:`_REFUSAL_CODES`), "" for a reason no code covers. For an
    ``other_owner`` refusal, ``owner_uid`` is the owning account's uid and
    ``owner`` its login name on this host, "" when it has none.

    ``refused_components`` lists every file and folder the check refuses on the
    way to the candidate as ``(path, reason)``, in the order the check reads them,
    so the first is the one ``reason`` names. Empty unless ``reason`` is a
    third-account ownership refusal from that walk (see :func:`_refused_components`).

    ``other_copies`` lists the other candidates the same walk refused, as
    ``(path, reason)`` in the order the resolver found them.
    """

    path: str
    reason: str
    remedy_command: str
    code: str = ""
    owner: str = ""
    owner_uid: Optional[int] = None
    refused_components: tuple[tuple[str, str], ...] = ()
    other_copies: tuple[tuple[str, str], ...] = ()


def session_manager_plugin_refusal() -> Optional[PluginRefusal]:
    """Why an installed plugin is not used, or None when there is nothing to explain.

    None when the resolver accepted a plugin, and None when it found none at all
    (the "not installed" case, whose remedy is the install command). Otherwise the
    first refused candidate with a known fix, else the refused link AWS's install
    puts in ``/usr/local/bin`` (:data:`_AWS_PKG_PLUGIN_LINK`), else the first
    refused candidate: reporting that as "not installed" would send the user to an
    install command that reinstalls the same refused file.

    Reads the same walk :func:`session_manager_plugin_installed` performs and
    changes nothing about what is accepted.
    """
    return _tool_refusal(_SESSION_MANAGER_PLUGIN, _plugin_ownership_remedy, list_components=True)


def aws_cli_refusal() -> Optional[PluginRefusal]:
    """Why an installed ``aws`` CLI is not used, or None when there is nothing to explain.

    The same reading as :func:`session_manager_plugin_refusal`, for the CLI, so a
    found but refused ``aws`` is not reported as missing with an install link that
    puts the same refused file back. ``remedy_command`` is always "": the ownership
    command is known to clear a refusal only inside AWS's plugin install tree.
    """
    return _tool_refusal("aws", lambda _candidate, _reason: "", list_components=True)


def _tool_refusal(
    name: str, remedy_for: Callable[[str, str], str], *, list_components: bool = False
) -> Optional[PluginRefusal]:
    """The candidate for *name* to report, or None (accepted or absent): the first
    refused one *remedy_for* has a fix for, else AWS's plugin link, else the first
    refused one. With *list_components*, it carries every component the check
    refuses on its way and the other refused candidates."""
    resolved, refusals = resolve_aws_tool_bin_with_refusals(name)
    if os.path.isabs(resolved) or not refusals:
        return None
    # Prefer the link AWS's install puts in a later dir over a refused copy in an
    # earlier one (a second account's Homebrew): an install puts that link back, and
    # once its refusal is cleared the resolver uses it.
    remedies = [(r, remedy_for(r.path, r.reason)) for r in refusals]
    aws_link = next(((r, m) for r, m in remedies if _is_aws_pkg_link(r.path)), remedies[0])
    first, remedy = next(((r, m) for r, m in remedies if m), aws_link)
    code, owner_uid = _classify_refusal(first.reason)
    # With a remedy, name the resolved file: the candidate is often a link from a
    # bin directory, and the command targets the folder the real file sits in.
    return PluginRefusal(
        path=os.path.realpath(first.path) if remedy else first.path,
        reason=first.reason,
        remedy_command=remedy,
        code=code,
        owner=_account_name(owner_uid) if owner_uid is not None else "",
        owner_uid=owner_uid,
        # Walked from the resolver's own candidate, so the bin folder holding the
        # link is read too, not only the folders of the file it points at.
        refused_components=(
            _refused_components(first.path, first.reason) if list_components else ()
        ),
        other_copies=(
            tuple((r.path, r.reason) for r in refusals if r is not first) if list_components else ()
        ),
    )


def _refused_components(candidate: str, reason: str) -> tuple[tuple[str, str], ...]:
    """Every file and folder on the way to *candidate* the provenance check refuses.

    The check stops at the first component it refuses, so a user who clears that
    one meets the next on the next try. This asks the check's own per-component
    rule (:func:`github_runner.check_provider_path_component`, relaxed policy) about
    every component the check's walk reads, in the check's order: the file, then
    its folders from the root. It changes nothing about what is accepted.

    Only when *reason* is that rule's third-account ownership refusal (code
    ``other_owner``). Every other refusal lists nothing, as when the walk cannot
    be read: the root-gateway, Windows and strict-policy refusals come before
    that walk or from another one, and a world-writable component stays on the
    one-reason message.
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or _classify_refusal(reason)[0] != "other_owner":
        return ()
    walk = platform_compat.traversed_components_and_links(candidate)
    if walk is None:
        return ()
    components = walk[0]
    labelled = [(components[-1], "executable")]
    labelled += [(parent, "executable parent") for parent in components[:-1]]
    refused: list[tuple[str, str]] = []
    for component, label in labelled:
        try:
            github_runner.check_provider_path_component(
                component, label=label, uid=geteuid(), strict=False
            )
        except ValueError as exc:
            # A link target's folder names are printed: one line, no live controls.
            refused.append((terminal_safe.safe_terminal_line(str(component)), str(exc)))
    return tuple(refused)


def refused_components_to_name(refusal: PluginRefusal) -> tuple[tuple[str, str], ...]:
    """``refusal.refused_components``, or () when the only one is the path the
    refusal already shows with that reason. A folder's reason has no path, and a
    link shown in place of the file it points at names neither, so those are named."""
    components = refusal.refused_components
    if components == ((refusal.path, refusal.reason),):
        return ()
    return components


def _refused_list(refusal: PluginRefusal) -> str:
    """One sentence naming every refused component with its path, or ""."""
    named = "; ".join(f"{path}: {reason}" for path, reason in refused_components_to_name(refusal))
    return f" The ownership check refuses each of these: {named}." if named else ""


def refused_components_sentence(candidate: str, reason: str) -> str:
    """:func:`_refused_list` for a refusal known only by *candidate* and *reason*."""
    components = _refused_components(candidate, reason)
    return _refused_list(PluginRefusal(candidate, reason, "", refused_components=components))


def _other_copies(refusal: PluginRefusal) -> str:
    """One sentence naming the other refused copies with their reasons, or ""."""
    if not refusal.other_copies:
        return ""
    named = "; ".join(f"{path}: {reason}" for path, reason in refusal.other_copies)
    return f" The check also refuses: {named}."


#: The provenance check's POSIX refusals, each matched against its whole wording
#: and named by a stable code the dashboard renders in the reader's language.
#: ``other_owner``: a component belongs to an account that is neither root nor
#: the gateway user. ``world_writable``: any account can change a component.
#: ``root_gateway``: the gateway runs as root, which runs no provider program.
#: ``strict_policy``: the strict policy's own refusals (not root-owned, writable
#: by the gateway user, reached through a link). Any other reason, Windows ACL
#: refusals included, has no code and is shown as written.
_REFUSAL_CODES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "other_owner",
        re.compile(
            r"\A(?:executable|executable parent) is owned by another user \(uid (?P<uid>\d+)\)\Z"
        ),
    ),
    ("world_writable", re.compile(r"\A(?:executable|executable parent) is world-writable\Z")),
    ("root_gateway", re.compile(r"\Aprovider execution is disabled for a root gateway\Z")),
    (
        "strict_policy",
        re.compile(
            r"\A(?:(?:executable|executable parent) is (?:not root-owned|writable by the gateway user)"
            r"|path must be canonical and contain no symlinks)\Z"
        ),
    ),
)


def _classify_refusal(reason: str) -> tuple[str, Optional[int]]:
    """``(code, owner uid)`` for a provenance-check *reason*; ``("", None)`` when no
    code covers it. The uid is set only for ``other_owner``."""
    for code, pattern in _REFUSAL_CODES:
        match = pattern.match(reason)
        if match is not None:
            uid = match.groupdict().get("uid")
            return code, int(uid) if uid is not None else None
    return "", None


def _account_name(uid: int) -> str:
    """The login name of *uid* on this host, or "" when it has none.

    AWS's macOS package stamps its tree with the packager's uid, which usually
    names no account here; the caller then shows the uid instead.
    """
    try:
        import pwd
    except ImportError:
        return ""
    try:
        return pwd.getpwuid(uid).pw_name
    except (KeyError, OverflowError):
        return ""


#: Where AWS's own macOS and Linux packages install the plugin. The macOS ``.pkg``
#: stamps this tree with the packager's uid rather than root, which the
#: provenance check refuses as "owned by another user". Only meaningful on POSIX:
#: :func:`_plugin_ownership_remedy` returns "" where there is no ``geteuid``.
_AWS_PKG_PLUGIN_PREFIX = os.path.join(os.sep, "usr", "local", "sessionmanagerplugin")


#: The link into that tree that Kiro Crew's own install and AWS's Linux packages
#: create. A Homebrew cask's link into the same tree sits in the brew prefix instead.
_AWS_PKG_PLUGIN_LINK = os.path.join(os.sep, "usr", "local", "bin", _SESSION_MANAGER_PLUGIN)


def _inside_aws_pkg_tree(path: str) -> bool:
    """True when *path* resolves to a file inside :data:`_AWS_PKG_PLUGIN_PREFIX`."""
    try:
        prefix = Path(os.path.realpath(_AWS_PKG_PLUGIN_PREFIX))
        real = Path(os.path.realpath(path))
    except OSError:
        return False
    return prefix in real.parents


def _is_aws_pkg_link(path: str) -> bool:
    """True when *path* is :data:`_AWS_PKG_PLUGIN_LINK` and resolves into AWS's tree."""
    return path == _AWS_PKG_PLUGIN_LINK and _inside_aws_pkg_tree(path)


def _aws_tree_other_owned(candidate: str, reason: str) -> bool:
    """True when a third account owns part of AWS's install tree that *candidate* resolves into.

    That is: *reason* is the provenance check's third-account ownership refusal
    (code ``other_owner`` in :data:`_REFUSAL_CODES`, the only refusal a root-owned
    tree clears: a root gateway, the strict policy and a world-writable component
    are refused for reasons ``chown`` does not touch), the candidate resolves
    inside :data:`_AWS_PKG_PLUGIN_PREFIX`, and some directory or file on the way
    from that prefix to the binary is owned by an account that is neither root
    nor the gateway user: exactly the state a stock AWS ``.pkg`` install leaves.
    """
    if _classify_refusal(reason)[0] != "other_owner":
        return False
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return False
    try:
        prefix = Path(os.path.realpath(_AWS_PKG_PLUGIN_PREFIX))
        real = Path(os.path.realpath(candidate))
    except OSError:
        return False
    if prefix not in real.parents:
        return False
    allowed = {0, geteuid()}
    chain = [prefix, *[p for p in reversed(real.parents) if prefix in p.parents], real]
    try:
        return any(component.stat().st_uid not in allowed for component in chain)
    except OSError:
        return False


def _plugin_ownership_remedy(candidate: str, reason: str) -> str:
    """``sudo chown -R root:<group> <prefix>`` when that alone clears the refusal.

    Offered for :func:`_aws_tree_other_owned` only when every file and folder the
    check refuses on the way (:func:`_refused_components`) is the prefix or inside
    it, refused for its owner: a folder outside it, such as the ``/usr/local/bin``
    that holds the link, stays refused after the command. Anything else returns ""
    and the caller shows the step instead, rather than a command that would not fix it.
    """
    if not _aws_tree_other_owned(candidate, reason):
        return ""
    prefix = Path(os.path.realpath(_AWS_PKG_PLUGIN_PREFIX))
    for path, why in _refused_components(candidate, reason):
        inside = Path(path) == prefix or prefix in Path(path).parents
        if not inside or _classify_refusal(why)[0] != "other_owner":
            return ""
    group = "wheel" if platform.system() == "Darwin" else "root"
    return f"sudo chown -R root:{group} {_AWS_PKG_PLUGIN_PREFIX}"


_CLI_CONNECT_RETRY = "rerun `kirocrew cloud connect`"


def session_manager_plugin_install_hint(retry: str = _CLI_CONNECT_RETRY) -> str:
    """Human-readable install hint for the local SSM plugin prerequisite.

    *retry* is the step after the install, in the words of the surface that
    shows the hint: a CLI command, or the dashboard's Connect button.
    """
    return (
        "session-manager-plugin is not installed locally. Install the AWS "
        f"Session Manager plugin, then {retry}: "
        f"{_SESSION_MANAGER_PLUGIN_DOC_URL}"
    )


#: The next step for a refused ``aws`` CLI or plugin with no fix command, by
#: refusal code. A root gateway and the strict policy are not cleared by an
#: ownership change, and another account's file must not be made trusted: the
#: step for it is a copy from AWS, in folders only root or this account own. A
#: file any account can change may have been changed, so it must not be made to
#: pass either: it is uninstalled before its folders are secured, and installed
#: again after.
REFUSAL_NEXT_STEP = {
    "other_owner": (
        "Install a copy with AWS's own installer, then rerun. That copy runs only if "
        "it and every folder above it belong to root or to the account the gateway "
        "runs as. If a folder such as /usr/local/bin belongs to the other account, an "
        "administrator must make root its owner first (see the Remote Crew on EC2 guide)."
    ),
    "world_writable": (
        "Uninstall it, have an administrator remove other accounts' write access from "
        "the folders above it after looking at what they hold (see the Remote Crew on "
        "EC2 guide), then install it again with AWS's own installer and rerun. Do not "
        "make it pass by changing its permissions: any account on this computer can "
        "change it or a folder above it, and it may have been changed since it was "
        "installed. A copy runs only if it and every folder above it belong to root or "
        "to the account the gateway runs as, and neither it nor a folder above it is "
        "writable by every account, except a folder with the sticky bit."
    ),
    "root_gateway": "Start the gateway from a regular account instead of root, then rerun.",
    "strict_policy": (
        "Under the strict check, a program in /usr/local/bin is used only if its path there "
        "goes through no symbolic link, and only root can change it and every folder above "
        "it. An administrator of the computer that runs the gateway has to set that up; then "
        "rerun."
    ),
    "": "Fix the file's ownership or permissions so the check passes, then rerun.",
}


def session_manager_plugin_unavailable_message(retry: str = _CLI_CONNECT_RETRY) -> str:
    """Why the plugin cannot be used: the refusal when one was found, else the install hint.

    A plugin that is installed but refused by the provenance check is not "not
    installed", and the install hint would hide the reason. The message then
    names the file, the check's reason, for an ownership refusal every file and
    folder the check refuses on the way and, when one is known, the command that
    clears it.
    Changes nothing about what is accepted. *retry* goes to the install hint.
    """
    refusal = session_manager_plugin_refusal()
    if refusal is None:
        return session_manager_plugin_install_hint(retry)
    message = (
        f"session-manager-plugin is installed at {refusal.path} but was refused: "
        f"{refusal.reason}.{_refused_list(refusal)}{_other_copies(refusal)}"
    )
    if refusal.remedy_command:
        # Making the tree root-owned turns whatever binary is in it into an
        # accepted credential receiver, so the user confirms it is AWS's first.
        return (
            f"{message} Reinstalling does not change its ownership. "
            "If you did not install it from AWS yourself, or are not sure, "
            "reinstall it from AWS first. Then make its install directory root-owned "
            f"and rerun: {refusal.remedy_command}"
        )
    return f"{message} {REFUSAL_NEXT_STEP.get(refusal.code, REFUSAL_NEXT_STEP[''])}"


def refusal_next_step(reason: str) -> str:
    """The step that clears a provenance refusal, worded for its *reason*."""
    code, _owner_uid = _classify_refusal(reason)
    return REFUSAL_NEXT_STEP.get(code, REFUSAL_NEXT_STEP[""])


def reinstall_cannot_clear_refusal() -> bool:
    """True when a plugin refused inside AWS's install tree gets no install over it.

    Three refusals there: one with a known fix, which reinstalling cannot clear
    (the installer rewrites the same file and leaves its ownership as it was);
    one because any account can change the file or a folder above it, whose step
    is to uninstall it first, and whether a reinstall of the same version
    rewrites the file and its mode is not known (``dnf install`` of an installed
    version does nothing); and any refusal of :data:`_AWS_PKG_PLUGIN_LINK`, which
    the install puts back in the same folder. A refused copy elsewhere (a
    second account's Homebrew, or its link into AWS's tree) can still be
    shadowed by a fresh AWS install, so the install offer stays for it, except
    a link into a tree a third account owns (:func:`_aws_tree_other_owned`).
    """
    refusal = session_manager_plugin_refusal()
    return refusal is not None and _install_cannot_clear(refusal)


def _install_cannot_clear(refusal: PluginRefusal) -> bool:
    """The rule of :func:`reinstall_cannot_clear_refusal`, for *refusal*."""
    if refusal.remedy_command or _is_aws_pkg_link(refusal.path):
        return True
    # Also when the ownership command is held back for a refused folder outside the tree.
    if _aws_tree_other_owned(refusal.path, refusal.reason):
        return True
    return refusal.code == "world_writable" and _inside_aws_pkg_tree(refusal.path)


def session_manager_plugin_install_command() -> str:
    """A copy-pasteable install command for THIS host, or "" if none fits.

    The plugin has to exist on the machine running the gateway, and only this
    process knows what that machine is — a browser showing the dashboard cannot
    tell (it may be a remote gateway on Linux while the user is on a Mac). So the
    remedy is resolved here and handed to callers rather than hardcoded in the UI,
    where a single macOS/Homebrew line would be wrong for every Linux host.

    Outside Homebrew (which checks its own cask's sha256), packages come from
    AWS's public distribution bucket at the pinned release, the same artifacts
    :func:`install_session_manager_plugin` uses, and each line checks the
    package's sha256 before its ``sudo`` step. Returns "" when the
    platform has no one-liner (Windows, or Linux with neither ``dpkg`` nor
    ``dnf``/``yum``); callers then fall back to the doc URL.
    """
    system = platform.system()
    arch = _normalized_arch()

    if system == "Darwin":
        # Homebrew's cask is the public homebrew/cask one and installs AWS's own
        # package, so prefer it when brew is actually present — it is shorter and
        # keeps the plugin upgradable. Otherwise fall back to AWS's pkg directly,
        # which needs no package manager at all. That pkg puts nothing on PATH, so
        # the line makes the link AWS's guide names and replaces nothing. It leaves the
        # owner of AWS's files alone: where the provenance check refuses it, the row
        # says so and offers that step, which is the user's to take. The strict check
        # refuses every link: there the line stays AWS's installer alone.
        if shutil.which("brew"):
            return "brew install --cask session-manager-plugin"
        packed = f"{_AWS_PKG_PLUGIN_PREFIX}/bin/{_SESSION_MANAGER_PLUGIN}"
        link = (
            " && { [ -d /usr/local/bin ] || sudo /bin/mkdir -p -m 755 /usr/local/bin; } && "
            f"{{ [ {_AWS_PKG_PLUGIN_LINK} -ef {packed} ] || "
            f"sudo /bin/ln -s {packed} /usr/local/bin/; }}"
        )
        return _verified_install_one_liner(
            "mac_arm64" if arch == "arm64" else "mac",
            "session-manager-plugin.pkg",
            "shasum -a 256 -c",
            'sudo installer -pkg "$p" -target /'
            + ("" if github_runner.strict_provider_bins() else link),
        )

    if system == "Linux":
        if shutil.which("dpkg"):
            return _verified_install_one_liner(
                "ubuntu_arm64" if arch == "arm64" else "ubuntu_64bit",
                "session-manager-plugin.deb",
                "sha256sum -c",
                'sudo dpkg -i "$p"',
            )
        installer = shutil.which("dnf") or shutil.which("yum")
        if installer:
            return _verified_install_one_liner(
                "linux_arm64" if arch == "arm64" else "linux_64bit",
                "session-manager-plugin.rpm",
                "sha256sum -c",
                f'sudo {Path(installer).name} install -y "$p"',
            )

    return ""


def session_manager_plugin_can_install() -> bool:
    """True when :func:`install_session_manager_plugin` has an install plan for this host."""
    return _session_manager_plugin_install_plan(Path()) is not None


def session_manager_plugin_next_step(rerun: str) -> list[str]:
    """The lines that tell the user how to get a usable plugin by hand, then what to rerun."""
    refusal = session_manager_plugin_refusal()
    if refusal is not None and refusal.remedy_command:
        # A reinstall rewrites the same refused file; only its fix command clears it.
        return [f"Run this command, then rerun `{rerun}`:", f"  {refusal.remedy_command}"]
    if refusal is not None and _install_cannot_clear(refusal):
        # The install left a copy a second install cannot clear: no install command.
        return [f"Clear the plugin's refusal, then rerun `{rerun}`."]
    command = session_manager_plugin_install_command()
    if not command:
        return [
            f"Install it from AWS's page, then rerun `{rerun}`: {_SESSION_MANAGER_PLUGIN_DOC_URL}"
        ]
    return [
        f"Install it with this command, then rerun `{rerun}`:",
        f"  {command}",
    ]


def install_session_manager_plugin() -> PluginInstallResult:
    """Install the local AWS Session Manager plugin for SSM port-forwarding."""
    if session_manager_plugin_installed():
        return PluginInstallResult(ok=True, message="session-manager-plugin already installed")
    if reinstall_cannot_clear_refusal():
        # Refused inside AWS's own install tree in a way an install over it does not
        # clear, or may not: the message names the step that does.
        return PluginInstallResult(ok=False, message=session_manager_plugin_unavailable_message())

    import tempfile

    with tempfile.TemporaryDirectory(prefix="kirocrew-ssm-plugin-") as tmp:
        tmpdir = Path(tmp)
        plan = _session_manager_plugin_install_plan(tmpdir)
        if plan is None:
            return PluginInstallResult(ok=False, message=session_manager_plugin_install_hint())
        url, sha256, package_path, commands = plan
        try:
            _download_file(url, package_path, sha256)
        except Exception as exc:
            return PluginInstallResult(
                ok=False,
                message=(
                    f"Could not download session-manager-plugin package: {exc}. "
                    f"See {_SESSION_MANAGER_PLUGIN_DOC_URL}"
                ),
            )

        for argv in commands:
            rc, _out, err = _run_install_command(argv)
            if rc != 0 and _sudo_cannot_prompt():
                return PluginInstallResult(
                    ok=False,
                    message=(
                        "Installing it needs your admin password, and with no terminal "
                        "sudo cannot ask for it."
                    ),
                )
            if rc != 0:
                return PluginInstallResult(ok=False, message=_install_error(argv, err))

    if session_manager_plugin_installed():
        return PluginInstallResult(ok=True, message="session-manager-plugin installed")
    if session_manager_plugin_refusal() is not None:
        # The install ran, but what the resolver finds is still refused.
        return PluginInstallResult(ok=False, message=session_manager_plugin_unavailable_message())
    return PluginInstallResult(
        ok=False,
        message=(
            "session-manager-plugin installer completed, but the binary was not found on PATH. "
            f"See {_SESSION_MANAGER_PLUGIN_DOC_URL}"
        ),
    )


def require_session_manager_plugin() -> None:
    """Fail fast before starting an SSM port-forward without the local plugin."""
    if not session_manager_plugin_installed():
        raise aws.AWSError(session_manager_plugin_unavailable_message(), action="ssm:StartSession")


def open_port_forward(
    target: str,
    remote_port: int,
    local_port: int,
    profile: str = "",
    region: str = "",
    *,
    capture_stdout: bool = False,
) -> subprocess.Popen:
    """Spawn a background SSM port-forward. Returns the live child process.

    *target* is an EC2/SSM-managed instance id, which is what all three callers
    here pass: the dashboard tunnel, the device-code callback tunnel and the
    token hand-over's short forward (``ssm_handout.take``). The Fargate lane
    shares :func:`build_port_forward_argv` but not this function -- the
    instances layer spawns and supervises its own child, whose stdio and teardown
    are documented where that child lives rather than described from here. Only
    one thing is claimed about the three, and a test pins it: the human-action
    gate below is reached from this function alone, so it covers these forwards
    and no Fargate forward.

    The caller owns the process (terminate it to close the tunnel). Not routed
    through :func:`cloud.aws.run_aws` because the session streams for its whole
    lifetime rather than returning captured output.

    stderr goes to DEVNULL. stdout goes to DEVNULL too UNLESS *capture_stdout*,
    in which case it is piped AND drained from spawn for the child's whole life
    (:mod:`~kiro_crew.cloud.ssm_forward_stdout`): the plugin logs a line per
    connection, and a pipe nobody reads blocks the writer once the OS buffer
    fills. The drain keeps the notice the plugin prints when a forward is closed,
    so a caller can name the cause instead of a bare exit code, and records when
    the plugin reports that it opened *local_port* (``port_opened``): the plugin
    binds only after its session handshake, so until then a listener on the port
    may be another process's.

    The child gets :func:`~kiro_crew.deploy.engine.aws_spawn_env` rather than a
    bare inherited env: the ``aws`` head is resolved absolutely, but the CLI then
    looks ``session-manager-plugin`` up by name on its OWN ``PATH``, which under a
    GUI-launched gateway is the minimal launchd one. The resolved head is
    handed over so the widening is withheld when it is a bare name — a bare name
    means provenance REFUSED the candidate in those dirs, and widening would put
    it back within ``execvp``'s reach.
    """
    # Streaming child — bypasses the run_aws chokepoint, so carry the same
    # human-action guard here (opening a tunnel to the box is a sensitive,
    # human-only action, not something an agent session may do).
    aws.assert_human_action("ssm:StartSession")
    require_session_manager_plugin()
    argv = build_port_forward_argv(target, remote_port, local_port, profile, region)
    logger.info(
        "opening SSM port-forward %s: local %d -> remote %d", target, local_port, remote_port
    )
    proc = subprocess.Popen(  # noqa: S603 — fixed argv, no shell
        argv,
        stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        # aws-cli v1 is Python: the gateway's PYTHONPATH/PYTHONHOME would make it
        # import the gateway's packages instead.
        env=without_python_env(aws_spawn_env(argv[0])),
    )
    # Read while the wrapper is un-reaped, so the id names its group and no one
    # else's: kill_port_forward needs it after the wrapper exits, when
    # ``os.getpgid`` of the reaped pid names nothing.
    with contextlib.suppress(AttributeError):  # a Popen stand-in without a __dict__
        proc.ssm_pgid = _spawned_group(proc)  # type: ignore[attr-defined]
        proc.ssm_start_time = _spawned_start_time(proc)  # type: ignore[attr-defined]
        proc.ssm_local_port = local_port  # type: ignore[attr-defined]
    if capture_stdout:
        start_stdout_drain(proc, local_port)
    return proc


def _spawned_group(proc: subprocess.Popen) -> Optional[int]:
    """The process group a just-spawned forward leads, or ``None``.

    Kept only when the wrapper leads its own group (``pgid == pid``, which
    ``start_new_session=True`` makes it), so the id names a group this forward
    owns. POSIX only: Windows has no process groups and reaps the tree through
    ``taskkill /T`` instead.
    """
    pid = getattr(proc, "pid", None)
    if not platform_compat.IS_POSIX or type(pid) is not int or pid <= 1:
        return None
    # No poll() here: nothing has waited on the child yet, so even a wrapper
    # that already exited is an un-reaped zombie whose pid still names it.
    return pid if platform_compat.pgroup_of(pid) == pid else None


def _spawned_start_time(proc: subprocess.Popen) -> Optional[str]:
    """The creation identity of a just-spawned forward's wrapper, or ``None``.

    Windows only: it is the identity :func:`_reap_windows_survivors` pins to drain
    the wrapper's descendants once the wrapper has exited, when ``taskkill /T``
    cannot walk them. POSIX records the group instead.
    """
    pid = getattr(proc, "pid", None)
    if os.name != "nt" or type(pid) is not int or pid <= 1:
        return None
    return platform_compat.process_start_time(pid)


def kill_port_forward(proc: Optional[subprocess.Popen]) -> None:
    """Tear down a port-forward child AND its ``session-manager-plugin`` child.

    :func:`open_port_forward` uses ``start_new_session=True``, so the ``aws``
    wrapper is a process-group leader and the plugin (which actually holds the
    forwarded local port) is in the same group. ``proc.terminate()`` signals ONLY
    the wrapper — the plugin would survive and keep the port bound. On POSIX we
    therefore signal the whole group (``killpg``); if that's unavailable (or the
    group is already gone) fall back to the single-process kill. Both the
    dashboard tunnel (``connect``) and the login callback tunnel (``login``) go
    through this so neither leaves an orphaned plugin/port behind.

    WINDOWS has no ``os.killpg``/``os.getpgid`` (and silently ignores
    ``start_new_session``), so the group signal is not merely unavailable there --
    it can never succeed, and the fallback ``proc.terminate()`` kills ONLY the
    wrapper, leaving the plugin holding the forwarded port exactly as this
    function exists to prevent. Windows therefore gets its own tree kill via
    ``taskkill /T``, which walks the child chain the way a process group does on
    POSIX.

    The wrapper's exit is not the forward's end: ``session-manager-plugin`` can
    outlive it -- exiting on its own first, or dying on SIGTERM while the plugin
    does not -- still in the group and still holding the port. ``os.getpgid`` of
    the reaped wrapper names nothing, so on POSIX the group recorded at spawn
    (``ssm_pgid``, see :func:`open_port_forward`) is what gets signalled, and
    any member it still has after the wrapper is gone is sent SIGTERM, then
    SIGKILL, each followed by a bounded wait for the group to empty. Only that
    one group is signalled, so another forward's plugin is never touched. On
    Windows ``taskkill /T`` cannot walk a tree whose root has exited, so every
    teardown ends with :func:`_reap_windows_survivors`, which drains what the
    exited wrapper still anchors through the creation time recorded at spawn
    (``ssm_start_time``). It also runs after a tree kill that succeeded, since
    the wrapper can exit between ``poll()`` and ``taskkill``.
    """
    if proc is None:
        return
    pgid = _recorded_group(proc)
    if proc.poll() is not None:
        _reap_group_survivors(pgid, term_sent=False)
        _reap_windows_survivors(proc)
        return
    group_term_sent = False

    def _signal_group(sig: int) -> bool:
        nonlocal group_term_sent
        if pgid is not None:
            try:
                platform_compat.kill_process_group(pgid, sig)
            except (OSError, ValueError):
                return False
            group_term_sent = group_term_sent or sig == platform_compat.SIGTERM
            return True
        try:
            group = platform_compat.pgroup_of(proc.pid)
            return group is not None and platform_compat.kill_process_group(group, sig)
        except (OSError, AttributeError, ValueError):
            return False

    def _kill_tree_windows() -> bool:
        """``taskkill /T /F`` the wrapper and every process below it.

        /T includes the child tree, /F is forceful (the plugin does not handle a
        graceful console event). Returns False so the caller can still fall back
        if taskkill is missing or refuses.
        """
        # getattr, not proc.pid: this helper accepts any Popen-LIKE object, and the
        # POSIX branch already tolerates one without a pid (its `_signal_group`
        # catches AttributeError and falls back to terminate()). Without the same
        # tolerance here, a caller passing a lightweight stand-in works on Linux
        # and raises on Windows.
        pid = getattr(proc, "pid", None)
        if pid is None:
            return False
        # Resolved from the fixed system directories, never a bare argv name:
        # CreateProcess searches the calling image's directory and the CWD before
        # PATH, and a gateway PATH can legitimately lead with agent-writable
        # directories -- so `["taskkill", ...]` lets a planted shim run with this
        # process's privileges on the teardown path. `platform_compat` already
        # resolves the SAME binary this way at both of its own taskkill sites.
        # ``None`` means unavailable, which is the case this helper already
        # returns False for so the caller escalates.
        taskkill_bin = platform_compat.trusted_system_bin("taskkill")
        if taskkill_bin is None:
            return False
        try:
            subprocess.run(
                [taskkill_bin, "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        # taskkill returns non-zero when the pid already exited, which is the
        # desired end state, so success is judged by the process being gone.
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return False
        return True

    if os.name == "nt":
        if _kill_tree_windows():
            _reap_windows_survivors(proc)
            return
        # Fall through: better a parent-only kill than nothing.

    try:
        if not _signal_group(platform_compat.SIGTERM):
            proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        # Signal numbers come from platform_compat, not `signal`: Windows has no
        # `signal.SIGKILL`, so naming it here raises AttributeError while
        # evaluating the call argument — inside this handler's own try, which
        # swallows it — and `proc.kill()` would never run. That silently turns
        # the escalation into a no-op on the one platform that reaches it via
        # the taskkill fall-through, leaving the plugin holding the port.
        try:
            if not _signal_group(platform_compat.SIGKILL):
                proc.kill()
        except Exception:
            pass
        # Reap the killed wrapper: an un-reaped zombie stays a member of its
        # group, so the survivor check below would read the group as populated.
        with contextlib.suppress(Exception):
            proc.wait(timeout=5)
    _reap_group_survivors(pgid, term_sent=group_term_sent)
    _reap_windows_survivors(proc)


def _reap_windows_survivors(proc: subprocess.Popen) -> None:
    """End what an exited wrapper left running, on Windows.

    The drain is :func:`platform_compat.kill_process_tree_pinned` against the
    wrapper's creation time recorded at spawn: it opens the exited wrapper's
    process object, which *proc* still holds, ends the descendants it anchors and
    confirms their exit. When the identity was unreadable at spawn, cannot be
    pinned, or the drain does not complete, one WARNING names the forwarded port
    the plugin may still hold. One without the spawn record is left alone.
    """
    pid = getattr(proc, "pid", None)
    if os.name != "nt" or type(pid) is not int or pid <= 1 or not hasattr(proc, "ssm_start_time"):
        return
    token = proc.ssm_start_time
    drained = False
    if isinstance(token, str) and token:
        with contextlib.suppress(OSError):
            drained = platform_compat.kill_process_tree_pinned(pid, token, platform_compat.SIGKILL)
    if not drained:
        logger.warning(
            "session-manager-plugin under aws wrapper pid %d could not be ended or"
            " identified; forwarded port %s may still be held",
            pid,
            getattr(proc, "ssm_local_port", "unknown"),
        )


def _recorded_group(proc: subprocess.Popen) -> Optional[int]:
    """The group :func:`open_port_forward` recorded on *proc*, if it is usable.

    A Popen-like object that did not come from :func:`open_port_forward` has no
    record and gets ``None``, which leaves it the pid-resolved group signal.
    """
    pgid = getattr(proc, "ssm_pgid", None)
    return pgid if type(pgid) is int and pgid > 1 else None


def _wait_group_empty(pgid: int, timeout: float) -> bool:
    """Poll until process group *pgid* has no member, for at most *timeout* s."""
    deadline = time.monotonic() + timeout
    while platform_compat.pgroup_exists(pgid):
        if time.monotonic() >= deadline:
            return False
        _sleep(_GROUP_EMPTY_POLL_SECS)
    return True


def _reap_group_survivors(pgid: Optional[int], *, term_sent: bool) -> None:
    """Signal what is left of the forward's recorded group once the wrapper is gone.

    Reached after the wrapper has exited. A member still in the group is the
    plugin (or its own child) holding the forwarded port, so the group gets
    SIGTERM unless this teardown already sent it one, then SIGKILL, each followed
    by a bounded wait for the group to empty. The id was read at spawn while the
    wrapper was un-reaped, and a group id is not reused while any member lives,
    so a non-empty group with this id is still this forward's.
    """
    if pgid is None or not platform_compat.pgroup_exists(pgid):
        return
    signals = [(platform_compat.SIGKILL, _GROUP_KILL_WAIT_SECS)]
    if not term_sent:
        signals.insert(0, (platform_compat.SIGTERM, _GROUP_TERM_GRACE_SECS))
    for sig, wait_secs in signals:
        try:
            platform_compat.kill_process_group(pgid, sig)
        except (OSError, ValueError):  # the group emptied, or a member is unsignalable
            return
        if _wait_group_empty(pgid, wait_secs):
            return
    logger.warning(
        "session-manager-plugin group %d survived SIGKILL; its forwarded port may still be held",
        pgid,
    )


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    """True if nothing is already listening on ``host:port``.

    Pre-tunnel guard: if a port is already occupied by an unrelated process,
    the SSM child will fail to bind, but a probe against the port would still
    succeed against that foreign listener — so we must refuse before minting a
    token or spawning, rather than send the dashboard JWT to a stranger.

    The socket family follows *host* (``AF_INET6`` for an address with a
    ``:``), so ``host="::1"`` probes the IPv6 loopback. A host with no IPv6
    stack has nothing listening there, so it reads as free.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
    except OSError as exc:
        if family == socket.AF_INET6 and exc.errno in _NO_IPV6_ERRNOS:
            return True
        raise
    with sock:
        sock.settimeout(1.0)
        # connect_ex == 0 means something already accepted -> port is occupied.
        return sock.connect_ex((host, port)) != 0


#: Errnos that mean this host has no usable IPv6 loopback, so nothing can
#: listen on ``[::1]`` and there is nothing to guard there.
#: Windows reports the WSA spellings of the same errors.
_NO_IPV6_ERRNOS = frozenset(
    code
    for name in ("EAFNOSUPPORT", "EPROTONOSUPPORT", "EADDRNOTAVAIL")
    for code in (getattr(errno, name, None), getattr(errno, "WSA" + name, None))
    if code is not None
)


def hold_loopback_port(port: int, host: str = "::1") -> socket.socket | None:
    """Bind *host*:*port* WITHOUT listening, so no other process can bind it.

    The sign-in callback URL says ``localhost``, which a client may try on
    ``[::1]`` before ``127.0.0.1``, while the SSM tunnel binds IPv4 only. This
    hold keeps a stranger off ``[::1]`` at that port. It never listens, so a
    client that tries ``[::1]`` first is refused and falls back to IPv4.

    Returns the bound socket (the caller closes it), or ``None`` when the host
    has no IPv6 loopback. Raises ``OSError`` (``EADDRINUSE``) when another
    process already holds the address.
    """
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError as exc:
        if exc.errno in _NO_IPV6_ERRNOS:
            return None
        raise
    try:
        # No SO_REUSEADDR: without it on both sockets, nobody can bind beside us.
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:  # Windows: stop a SO_REUSEADDR bind taking it
            sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        if exc.errno in _NO_IPV6_ERRNOS:
            return None
        raise
    return sock


def wait_for_local_port(
    port: int,
    host: str = "127.0.0.1",
    timeout: float = 30.0,
    proc: Optional[subprocess.Popen] = None,
    *,
    opened: Optional[threading.Event] = None,
) -> bool:
    """Poll until ``host:port`` accepts a TCP connection (tunnel is up).

    When ``proc`` is given, stop early if the child has exited: a listener that
    only appears after the SSM port-forward died is not our tunnel, and
    returning true for it would expose the dashboard token to that process.

    When ``opened`` is given, the port is probed only once it is set. A forward's
    plugin binds its port after its session handshake, so until it reports the
    port open (:func:`~kiro_crew.cloud.ssm_forward_stdout.port_opened`), a
    listener answering there may be another process's, even while the child runs.
    """
    deadline_iters = int(timeout / 0.5)
    for _ in range(max(1, deadline_iters)):
        if proc is not None and proc.poll() is not None:
            return False  # the SSM child exited — any listener here is not ours
        if opened is None or opened.is_set():
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(1.0)
                if sock.connect_ex((host, port)) == 0:
                    return True
        _sleep(0.5)
    return False


#: :func:`managed_node_ping_status` answer when the read succeeded and SSM lists
#: no managed node with that id in the account and region it was asked about.
NODE_NOT_REGISTERED = "NotRegistered"


def managed_node_ping_status(instance_id: str, profile: str = "", region: str = "") -> str | None:
    """What SSM reports for *instance_id*, from one ``describe-instance-information`` read.

    Returns the node's ``PingStatus`` (``Online``, ``ConnectionLost``,
    ``Inactive``), :data:`NODE_NOT_REGISTERED` when the read succeeded but SSM
    lists no node with that id, or ``None`` when the read itself failed
    (credentials, an IAM denial, a bad region) or printed nothing, so nothing is
    known about the node. The not-registered answer is what an id looks like once SSM has
    dropped the node, as it does for a terminated instance; it is also what an id
    looks like before its agent first registers, or from the wrong account or region,
    so callers word it as any of these.
    """
    rc, out, _err = aws.run_aws(
        [
            "ssm",
            "describe-instance-information",
            "--filters",
            f"Key=InstanceIds,Values={instance_id}",
            "--query",
            "InstanceInformationList[0].PingStatus",
            "--output",
            "text",
        ],
        profile,
        region,
    )
    if rc != 0:
        return None
    value = out.strip()
    # `--output text` prints a JMESPath null (an empty list's [0]) as "None".
    # Only that literal is evidence of an empty list; an empty stdout says
    # nothing, so it is unknown like a failed read.
    if value == "None":
        return NODE_NOT_REGISTERED
    return value or None


def instance_is_managed(instance_id: str, profile: str = "", region: str = "") -> bool:
    """True if SSM reports the instance as a managed, online node (Agent up)."""
    return managed_node_ping_status(instance_id, profile, region) == "Online"


def resolve_ssm_target(kind: str, name: str, profile: str = "", region: str = "") -> str:
    """The instance id an ``asg:``/``param:`` ``ssm_target`` names now, from one read.

    *kind* and *name* are what :func:`~kiro_crew.instances.validation.split_ssm_resolver`
    returns. ``asg`` reads the group (``autoscaling:DescribeAutoScalingGroups``) and
    takes its one ``InService`` instance; ``param`` reads the parameter's value
    (``ssm:GetParameter``, never decrypted). Both are read-only, and the answer is
    never stored. Raises :class:`SsmTargetUnresolvedError` when the read fails or
    does not name exactly one EC2 or managed-instance id. The message never quotes a
    parameter's value: whatever the row points at is printed back nowhere.
    """
    if kind == "asg":
        rc, out, err = aws.run_aws(
            [
                "autoscaling",
                "describe-auto-scaling-groups",
                "--auto-scaling-group-names",
                name,
                "--query",
                "AutoScalingGroups[0].Instances[?LifecycleState==`InService`].InstanceId",
                "--output",
                "json",
            ],
            profile,
            region,
        )
        if rc != 0:
            raise SsmTargetUnresolvedError(
                f"could not read Auto Scaling group {name!r}: "
                f"{err.strip()[:_MAX_AWS_ERROR_CHARS]!r}"
            )
        # An unknown group is an empty group list, whose [0] the CLI prints as null.
        if out.strip() == "null":
            raise SsmTargetUnresolvedError(
                f"there is no Auto Scaling group named {name!r} in this AWS account and region"
            )
        try:
            ids = json.loads(out)
        except ValueError:
            ids = None
        if not isinstance(ids, list):
            raise SsmTargetUnresolvedError(
                f"could not read the instances of Auto Scaling group {name!r}"
            )
        if len(ids) != 1:
            # Several is what a rolling replacement looks like for a moment: the
            # forward is not built until one is left, rather than built to a guess.
            raise SsmTargetUnresolvedError(
                f"Auto Scaling group {name!r} has {len(ids)} InService instances; "
                f"this crew connects to the group once it has exactly one"
            )
        target = ids[0] if isinstance(ids[0], str) else ""
        source = f"Auto Scaling group {name!r}"
    else:
        rc, out, err = aws.run_aws(
            [
                "ssm",
                "get-parameter",
                "--name",
                name,
                "--query",
                "Parameter.Value",
                "--output",
                "text",
            ],
            profile,
            region,
        )
        if rc != 0:
            raise SsmTargetUnresolvedError(
                f"could not read SSM parameter {name!r}: {err.strip()[:_MAX_AWS_ERROR_CHARS]!r}"
            )
        target = out.strip()
        source = f"SSM parameter {name!r}"
    if not ssm_target_matches(target) or split_ecs_target(target) is not None:
        raise SsmTargetUnresolvedError(
            f"{source} does not name an EC2 instance id (i-...) or managed-instance id (mi-...)"
        )
    return target


# --- small helpers ---------------------------------------------------------


#: A wrapped line longer than this carries the script gzipped. SSM refuses a
#: ``send-command`` whose parameters and document together pass 97 KB
#: (``MaxDocumentSizeExceeded``), and a pod verb's script, which carries the host job,
#: is longer than that as plain Base64.
PLAIN_WRAP_MAX = 64 * 1024


def _wrap_remote_command(command: str, run_as: str) -> str:
    """Wrap a (possibly multi-line) script for reliable execution over SSM.

    SSM's ``AWS-RunShellScript`` mangles multi-line command strings (it strips
    the newlines, gluing statements together — ``set +eKIRO=...`` — which breaks
    any real script). To be newline- and quoting-proof we base64-encode the
    whole script and decode+run it on the box under ``sudo -u <run_as> -i bash``.
    A line longer than :data:`PLAIN_WRAP_MAX` gzips the script first and the box
    ``gunzip``\\ s it.
    """
    import base64
    import gzip

    data = command.encode("utf-8")
    b64 = base64.b64encode(data).decode("ascii")
    unpack = "base64 -d"
    if len(b64) > PLAIN_WRAP_MAX:
        b64 = base64.b64encode(gzip.compress(data, mtime=0)).decode("ascii")
        unpack = "base64 -d | gunzip"
    # Single-line, no embedded newlines: SSM can't mangle it.
    return f"echo {b64} | {unpack} | sudo -u {run_as} -i bash"


def _session_manager_plugin_install_plan(
    tmpdir: Path,
) -> tuple[str, str, Path, list[list[str]]] | None:
    """Return (download_url, sha256, package_path, install_commands) for this platform."""
    system = platform.system()
    arch = _normalized_arch()
    if system == "Darwin":
        package_path = tmpdir / "session-manager-plugin.pkg"
        url, sha256 = _plugin_artifact("mac_arm64" if arch == "arm64" else "mac", package_path.name)
        return (
            url,
            sha256,
            package_path,
            [
                ["sudo", "installer", "-pkg", str(package_path), "-target", "/"],
                ["sudo", "mkdir", "-p", "/usr/local/bin"],
                [
                    "sudo",
                    "ln",
                    "-sf",
                    "/usr/local/sessionmanagerplugin/bin/session-manager-plugin",
                    "/usr/local/bin/session-manager-plugin",
                ],
            ],
        )

    if system != "Linux":
        return None

    if shutil.which("dpkg"):
        package_path = tmpdir / "session-manager-plugin.deb"
        url, sha256 = _plugin_artifact(
            "ubuntu_arm64" if arch == "arm64" else "ubuntu_64bit", package_path.name
        )
        return url, sha256, package_path, [["sudo", "dpkg", "-i", str(package_path)]]

    if shutil.which("rpm"):
        package_path = tmpdir / "session-manager-plugin.rpm"
        url, sha256 = _plugin_artifact(
            "linux_arm64" if arch == "arm64" else "linux_64bit", package_path.name
        )
        # sudo looks a bare name up through its own secure_path but runs an absolute
        # path as given, so the path handed to it comes from the fixed system folders,
        # never from PATH: a dnf in ~/.local/bin would otherwise run as root.
        trusted_bin = platform_compat.trusted_system_bin
        installer = trusted_bin("dnf") or trusted_bin("yum")
        if installer:
            commands = [["sudo", installer, "install", "-y", str(package_path)]]
        else:
            commands = [["sudo", "rpm", "-Uvh", str(package_path)]]
        return url, sha256, package_path, commands

    return None


def _plugin_artifact(url_arch: str, filename: str) -> tuple[str, str]:
    """The pinned release's download URL for one plugin package, and its sha256."""
    url = (
        f"https://s3.amazonaws.com/session-manager-downloads/plugin/{_SSM_PLUGIN_VERSION}/"
        f"{url_arch}/{filename}"
    )
    return url, _SSM_PLUGIN_SHA256[url_arch]


def _verified_install_one_liner(url_arch: str, filename: str, check: str, install: str) -> str:
    """A shell line that downloads one pinned package, checks its sha256, then runs *install*.

    The package goes to a private ``mktemp -d`` dir (0700, owner-only), never a
    predictable /tmp path: on a shared host a local user could preplant or swap
    that file and have the root install step run their package. *install* names
    the file ``"$p"`` and runs only when *check* (``sha256sum -c`` or
    ``shasum -a 256 -c``) accepts it. The dir is removed either way, and the
    line exits with the status of the step that ended it, so a failed ``sudo``
    reads as a failure. The subshell keeps that ``exit`` from closing the
    user's own shell.
    """
    url, sha256 = _plugin_artifact(url_arch, filename)
    return (
        f'(d="$(mktemp -d)"; p="$d/{filename}"; '
        f'curl -fsSL -o "$p" "{url}" && echo "{sha256}  $p" | {check} && {install}; '
        's=$?; rm -rf "$d"; exit "$s")'
    )


def _normalized_arch() -> str:
    machine = platform.machine().lower()
    return "arm64" if machine in ("arm64", "aarch64") else "x86_64"


def _download_file(url: str, dest: Path, sha256: str) -> None:
    """Download a package file using stdlib HTTPS; raise unless it matches *sha256*."""
    import urllib.request

    # URLs come only from the fixed per-platform install plan (hardcoded
    # https://s3.amazonaws.com/session-manager-downloads/...), never from user
    # input; the scheme check keeps file:// et al. out even if that changes.
    if not url.startswith("https://"):
        raise ValueError(f"refusing non-HTTPS download URL: {url}")
    with urllib.request.urlopen(url, timeout=120) as response, dest.open("wb") as fh:  # nosemgrep
        shutil.copyfileobj(response, fh)
    got = hashlib.sha256(dest.read_bytes()).hexdigest()
    if got != sha256:
        raise ValueError(
            f"checksum mismatch for {url} (sha256 {got}, pinned {sha256}); refusing to install it"
        )


def _sudo_cannot_prompt() -> bool:
    """True when ``sudo`` needs a password and has no terminal to ask for it on.

    sudo asks on the controlling terminal, not on stdin, so a piped or closed
    stdin inside a terminal still gets its prompt. With no terminal,
    ``sudo -n true`` says whether it runs without asking (root, NOPASSWD, a
    cached ticket). A host with no ``sudo`` is left to the install step, which
    names the missing binary.
    """
    try:
        with open("/dev/tty", "rb"):
            return False
    except OSError:
        pass
    try:
        probe = subprocess.run(  # noqa: S603 — fixed argv
            ["sudo", "-n", "true"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError:
        return False
    return probe.returncode != 0


def _run_install_command(argv: list[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, check=False)  # noqa: S603 — fixed platform plan
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    return proc.returncode, "", ""


def _install_error(argv: list[str], err: str) -> str:
    command = " ".join(argv)
    detail = err.strip().splitlines()[-1] if err.strip() else "installer returned non-zero"
    return f"`{command}` failed: {detail}"


#: The longest ``--parameters`` value passed on a Windows command line. Windows refuses
#: a command line over 32,767 characters, and a pod verb's script (the host job inside
#: it) is longer; above this the parameters go in a file the CLI reads (``file://``).
#: Linux and macOS take an argument this long, so they pass it inline as before.
INLINE_PARAMETERS_MAX = 8000
#: Whether this gateway's command line is the short Windows one.
SHORT_COMMAND_LINE = os.name == "nt"


def _send_command(
    instance_id: str, wrapped: str, profile: str, region: str, start_within: int = 0
) -> Any:
    """``ssm send-command`` of *wrapped*, its parameters inline or, when too long for a
    Windows command line, from a file; with *start_within*, its ``--timeout-seconds``.

    The file is this user's alone (``mkstemp`` in a folder of its own), shown to the
    sandboxed CLI and deleted once the call returns.
    """
    base = [
        "ssm",
        "send-command",
        "--instance-ids",
        instance_id,
        "--document-name",
        "AWS-RunShellScript",
        *(["--timeout-seconds", str(max(30, int(start_within)))] if start_within else []),
        "--parameters",
    ]
    inline = f"commands={_json_str_list([wrapped])}"
    if not SHORT_COMMAND_LINE or len(inline) <= INLINE_PARAMETERS_MAX:
        return aws.checked_json([*base, inline], profile, region, action="ssm:SendCommand")
    folder = tempfile.mkdtemp(prefix="kchp-ssm-")
    try:
        fd, path = tempfile.mkstemp(suffix=".json", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"commands": [wrapped]}, handle)
        return aws.checked_json(
            [*base, "file://" + path],
            profile,
            region,
            action="ssm:SendCommand",
            visible_dirs=(folder,),
        )
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _json_str_list(items: list[str]) -> str:
    """Render a JSON array of strings for the --parameters commands=[...] form."""
    return json.dumps(items)
