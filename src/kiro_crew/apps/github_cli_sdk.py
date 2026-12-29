"""``ctx.github_cli``: the gateway runs an app's own ``gh`` commands with the person's login.

An app that reads or writes GitHub through the ``gh`` CLI must not hold the person's
GitHub credential. The owner's ruling on that reach (D5, option A, "the gateway runs gh
for the app, with an allowlist of verbs") is: the gateway runs ``gh`` for the app, only
the commands the built-in copy already ran, audits every call, shows the grant at
install, and never hands the token to the app. So this seam (App Kit level 32):

* is a declared grant: ``permissions.githubCli``, a list of command ids from the frozen
  catalog (:mod:`kiro_crew.apps.github_cli_commands`), shown at the trust prompt and in
  the CLI's install summary. Each id is an entry of the ``githubCli`` grant family: an
  install approves what it declares, and an update that adds one holds it back until the
  owner approves it on the app's page. ``ctx.github_cli`` is ``None`` without a declared
  command.
* is checked by the host on every call: the live manifest must still declare the
  command, the approved set must hold it, and the owner's enable must stand, read from
  the sandbox-sealed marker (``host_exec_grants.host_exec_granted``). Any of them
  unreadable refuses.
* runs only an argv that matches one of the app's approved commands exactly
  (``github_cli_commands.match``): the subcommand, the endpoint shape, every flag and
  every value the catalog freezes. A ``--hostname`` (or a ``pin_host``) must name
  ``github.com`` or a GitHub Enterprise host the operator listed in
  ``dashboard.github_hosts``; with neither, the call is pinned to ``github.com``.
* spawns through ``github_runner.run_gh``, the chokepoint every packaged ``gh`` caller
  uses: the trusted binary, the minimal gh-scoped environment and a bounded timeout. The
  app passes no environment and no binary, and nothing of the environment comes back.
* hands back the exit code and the output with every credential the active policy
  recognizes replaced (``app_redaction.redacted_for_app``: ``platform.redact_via_context``
  under ``always_scan``, the pass a sandboxed child's output takes), so a token ``gh``
  itself printed never reaches the app.

Every refusal writes one Security Event Log denial row, and every admitted call one
``invoked`` row before the spawn (audit-or-deny: an unwritable log refuses the call)
and one outcome row, each with the app as the caller (``app:<name>``), source
``app_context`` and the matched command id as the resource, never an argument value
or the input. Nothing here names an app, and nothing holds per-caller state.
"""

from __future__ import annotations

import functools
import logging
import math
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from kiro_crew.apps import github_cli_commands as commands
from kiro_crew.apps import github_cli_ownership as ownership

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions``, and the grant family that stores it.
PERMISSION = commands.GRANT_FAMILY

#: ``refused`` when the live manifest declares no command, or cannot be read.
NOT_DECLARED = "not_declared"
#: ``refused`` when the owner's enable marker is absent, or the grant cannot be read.
NOT_ENABLED = "not_enabled"
#: ``refused`` when the argv matches no command the app declares.
COMMAND_NOT_ALLOWED = "command_not_allowed"
#: ``refused`` when the argv matches a declared command the owner has not approved.
COMMAND_NOT_APPROVED = "command_not_approved"
#: ``refused`` when ``--hostname`` or ``pin_host`` names a host the operator did not list.
HOST_NOT_ALLOWED = "host_not_allowed"
#: ``refused`` for an argv, input or timeout of the wrong type or size.
INVALID_ARGUMENTS = "invalid_arguments"

#: ``error`` when no trusted ``gh`` is installed on the gateway host.
GH_UNAVAILABLE = "gh_unavailable"
#: ``error`` when the Security Event Log could not take the ``invoked`` row.
AUDIT_UNAVAILABLE = "audit_unavailable"
#: ``error`` when ``gh`` did not finish within the timeout.
TIMED_OUT = "timeout"
#: ``error`` when ``gh`` could not be started.
NOT_STARTED = "not_started"
#: ``error`` when ``gh`` wrote output that is not UTF-8.
UNDECODABLE_OUTPUT = "undecodable_output"

#: The longest a call may run, in seconds; a longer timeout is cut to it.
MAX_TIMEOUT_SECS = 600.0
#: The most stdin a write may carry, in UTF-8 bytes.
MAX_INPUT_BYTES = 1024 * 1024

#: The host every ``gh`` reaches without an Enterprise listing.
GITHUB_COM = "github.com"


@dataclass(frozen=True)
class GithubCliResult:
    """What :meth:`GithubCliSDK.run` answered.

    ``refused`` is ``""`` when the call was admitted, ``error`` is ``""`` when ``gh`` ran
    to an exit code. ``stdout`` and ``stderr`` are redacted. ``command`` is the matched
    command id, ``branch_prefix`` the approved branch prefix the call was judged by.
    """

    returncode: int = -1
    stdout: str = ""
    stderr: str = ""
    command: str = ""
    refused: str = ""
    error: str = ""
    branch_prefix: str = ""

    @property
    def ok(self) -> bool:
        """Whether ``gh`` ran and exited 0."""
        return not self.refused and not self.error and self.returncode == 0


def _audit_target(command: str, host: str) -> str:
    return f"{command} host={host}" if host else command


def _operation(app_name: str) -> str:
    """The row's operation, the one ``github_runner`` derives from ``app:<name>``."""
    return f"{app_name.replace('-', '_')}.gh_run"


def _audit_denied(
    app_name: str, *, resource: str, reason: str, source: str = "app_context"
) -> None:
    """One denial row for one refusal. Best effort: the refusal stands either way."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=_operation(app_name),
            outcome="denied",
            source=source,
            resources=resource[:200],
            error=reason,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.warning("app %s: a gh refusal could not be audited", app_name, exc_info=True)


def _granted(app_name: str) -> tuple[str, frozenset[str], frozenset[str]]:
    """``(refusal, declared, approved)`` for *app_name* now. Blocking; fails closed.

    The live manifest first, then the owner's sealed enable marker, then the approved
    set, each read fresh.
    """
    try:
        from kiro_crew.apps import host_exec_grants
        from kiro_crew.apps.manager import get_app_manifest, staged_app_grants

        manifest = get_app_manifest(app_name)
        declared = (
            commands.declared_commands(getattr(manifest.permissions, PERMISSION, None))
            if manifest is not None
            else []
        )
        if not declared:
            return NOT_DECLARED, frozenset(), frozenset()
        if not host_exec_grants.host_exec_granted(app_name):
            return NOT_ENABLED, frozenset(declared), frozenset()
        approved = frozenset(staged_app_grants(app_name, PERMISSION, lambda: declared))
        return "", frozenset(declared), approved & frozenset(declared)
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.warning("app %s: the gh grant could not be read", app_name)
        return NOT_ENABLED, frozenset(), frozenset()


def _listed_hosts() -> frozenset[str]:
    """``github.com`` and the operator's GitHub Enterprise hosts. Blocking.

    The config loader stores ``dashboard.github_hosts`` lowercased, so the caller lowers
    only its own side.
    """
    from kiro_crew.dashboard.source_providers.hosts import github_hosts_blocking

    try:
        listed = frozenset(h for h in github_hosts_blocking() if isinstance(h, str) and h)
    except Exception:  # noqa: BLE001 - an unreadable list adds no host
        logger.warning("the GitHub Enterprise host list could not be read", exc_info=True)
        listed = frozenset()
    return listed | {GITHUB_COM}


def _valid_args(args: object) -> bool:
    return (
        isinstance(args, (list, tuple))
        and 0 < len(args) <= commands.MAX_ARGS
        and all(
            isinstance(a, str) and "\x00" not in a and len(a) <= commands.MAX_ARG_CHARS
            for a in args
        )
    )


def _redacted(text: str | None) -> str:
    from kiro_crew.apps.app_redaction import redacted_for_app

    return redacted_for_app(text) if text else ""


class _Refused(Exception):
    """A call :meth:`GithubCliSDK._admit` does not let in: the reason, and the command
    its audit row and result name."""

    def __init__(self, reason: str, resource: str = "", command: str = "") -> None:
        super().__init__(reason)
        self.reason, self.resource, self.command = reason, resource, command


@dataclass(frozen=True)
class _Admitted:
    """A call the app may make by its approval alone, before any read of a pull request."""

    matched: commands.GhMatch
    host: str
    branch_prefix: str


class GithubCliSDK:
    """``ctx.github_cli`` for one app, whose name the gateway gave its context.

    *audit_source* is every audit row's source: ``app_context`` for ``ctx.github_cli``,
    ``crew_api`` for the Crew API route that runs a command for an installed App.
    *ask_again* is given the question why the call may not be made now, asked once more
    after the gateway's own read of a pull request, and returns its answer; that route
    adds whether the credential it let in still works. *on_denied* is given the write of
    each ``denied`` row, which that route holds until its answer stands. Blocking.
    """

    def __init__(
        self,
        app_name: str,
        *,
        audit_source: str = "app_context",
        ask_again: Callable[[Callable[[], str]], str] = lambda why: why(),
        on_denied: Callable[[Callable[[], None]], None] = lambda write: write(),
    ) -> None:
        self._app = app_name
        self._source = audit_source
        self._ask_again = ask_again
        self._on_denied = on_denied

    def _denied(self, *, resource: str, reason: str) -> None:
        self._on_denied(
            functools.partial(
                _audit_denied, self._app, resource=resource, reason=reason, source=self._source
            )
        )

    @property
    def app_name(self) -> str:
        return self._app

    def commands(self) -> tuple[str, ...]:
        """The command ids this app may run now, in the catalog's order. Blocking.

        Empty when the app may not run ``gh`` at all.
        """
        refused, declared, approved = _granted(self._app)
        if refused:
            return ()
        return tuple(c for c in commands.COMMAND_IDS if c in approved and c in declared)

    def run(
        self,
        args: Sequence[str],
        *,
        timeout: float = 45.0,
        input_text: str | None = None,
        pin_host: str = "",
        command_id: str = "",
    ) -> GithubCliResult:
        """Run ``gh <args>`` for this app with the person's ``gh`` login. Blocking.

        *args* is the argv after ``gh`` (``["api", "repos/o/r/pulls/1"]``). It must match
        one of the app's approved commands exactly. *input_text* is stdin, accepted only
        by, and required for, a command that reads ``--input -``. *pin_host* sets ``GH_HOST`` for an argv
        with no ``--hostname``; either must name ``github.com`` or a host in
        ``dashboard.github_hosts`` (either is lowercased first), and with neither ``GH_HOST``
        is ``github.com``.
        *timeout* is cut to :data:`MAX_TIMEOUT_SECS`. With *command_id* the argv must
        match that one command, which the app must declare: one it does not declare is
        :data:`COMMAND_NOT_ALLOWED`, and an argv that is not that command's
        :data:`INVALID_ARGUMENTS`.

        Never raises for a refusal or a failed run: ``refused`` and ``error`` say why.
        Call it off the event loop (``asyncio.to_thread``); it reads the grant and spawns.
        """
        try:
            admitted = self._admit(
                args,
                timeout=timeout,
                input_text=input_text,
                pin_host=pin_host,
                command_id=command_id,
            )
        except _Refused as no:
            self._denied(resource=no.resource, reason=no.reason)
            return GithubCliResult(command=no.command, refused=no.reason)
        matched, host, prefix = admitted.matched, admitted.host, admitted.branch_prefix
        command = matched.command
        call_timeout = min(float(timeout), MAX_TIMEOUT_SECS)
        if command.id in ownership.OWNED_PULL_COMMANDS or command.id == ownership.EDIT_PULL:
            # A pull request write runs only on the app's own pull request (an edit only
            # once the app has an approved prefix), which the gateway checks itself,
            # reading the pull request with its own fixed argv.
            refusal = ownership.ownership_refusal(
                matched,
                input_text,
                prefix,
                lambda argv: self._read(command.id, argv, host, call_timeout),
            ) or self._ask_again(
                # The read took as long as GitHub did: what let the call in is asked again.
                lambda: self._refusal_since(
                    GithubCliResult(command=command.id, branch_prefix=prefix),
                    args,
                    timeout=timeout,
                    input_text=input_text,
                    pin_host=pin_host,
                    command_id=command_id,
                )
            )
            if refusal:
                self._denied(resource=command.id, reason=refusal)
                return GithubCliResult(command=command.id, refused=refusal, branch_prefix=prefix)
        # gh runs the argv the check accepted (``matched.args``), never the app's own.
        result = self._spawn(command.id, list(matched.args), host, call_timeout, input_text)
        return replace(result, branch_prefix=prefix)

    def _admit(
        self,
        args: Sequence[str],
        *,
        timeout: float,
        input_text: str | None,
        pin_host: str,
        command_id: str,
    ) -> _Admitted:
        """The call as the app may make it now, or :class:`_Refused`. Blocking."""
        if (
            not _valid_args(args)
            or not isinstance(pin_host, str)
            or not isinstance(timeout, (int, float))
            or isinstance(timeout, bool)
            or not math.isfinite(timeout)
            or timeout <= 0
            or (input_text is not None and not isinstance(input_text, str))
            or not isinstance(command_id, str)
        ):
            raise _Refused(INVALID_ARGUMENTS)
        refused, declared, approved = _granted(self._app)
        if refused:
            raise _Refused(refused)
        if command_id and command_id not in declared:
            raise _Refused(COMMAND_NOT_ALLOWED)
        matched = commands.match(args, [command_id] if command_id else declared)
        if matched is None:
            reason = INVALID_ARGUMENTS if command_id else COMMAND_NOT_ALLOWED
            raise _Refused(reason, command_id, command_id)
        command, hostname = matched.command, matched.hostname
        if command.id not in approved:
            raise _Refused(COMMAND_NOT_APPROVED, command.id, command.id)
        # A command reads stdin exactly when it was given some: with no input, gh's
        # ``--input -`` would read the gateway's own stdin.
        if (input_text is None) == command.reads_stdin or (
            input_text is not None and len(input_text.encode("utf-8")) > MAX_INPUT_BYTES
        ):
            raise _Refused(INVALID_ARGUMENTS, command.id, command.id)
        # Every call names its host: with neither spelling it is github.com, never the
        # default host gh would otherwise pick from its own login or environment.
        host = hostname or pin_host.lower() or GITHUB_COM
        if (
            not pin_host.isascii()
            or (hostname and pin_host and hostname != pin_host.lower())
            or host not in _listed_hosts()
        ):
            raise _Refused(HOST_NOT_ALLOWED, command.id, command.id)
        prefix = ownership.approved_branch_prefix(approved)
        return _Admitted(matched, host, prefix)

    def _refusal_since(
        self,
        result: GithubCliResult,
        args: Sequence[str],
        *,
        timeout: float = 45.0,
        input_text: str | None = None,
        pin_host: str = "",
        command_id: str = "",
    ) -> str:
        """Why the app may not make the call that *result* answered now, by its approval
        as it is now; ``""`` while it may. Reads no pull request, so an approved branch
        prefix that changed since leaves the ownership unverified. Blocking."""
        try:
            now = self._admit(
                args,
                timeout=timeout,
                input_text=input_text,
                pin_host=pin_host,
                command_id=command_id,
            )
        except _Refused as no:
            return no.reason
        if now.matched.command.id in ownership.OWNED_PULL_COMMANDS and not now.branch_prefix:
            return ownership.BRANCH_PREFIX_MISSING
        owned = now.matched.command.id in {*ownership.OWNED_PULL_COMMANDS, ownership.EDIT_PULL}
        if owned and now.branch_prefix and now.branch_prefix != result.branch_prefix:
            return ownership.OWNERSHIP_UNVERIFIED
        return ""

    def _read(
        self, command: str, args: list[str], host: str, timeout: float
    ) -> tuple[int, str] | None:
        """Run one of the ownership check's own reads; ``None`` when it could not run.

        Through the same chokepoint and audit as the app's call, recorded under the
        write's command id, so the log shows the gateway's read before the write.
        """
        from kiro_crew import github_runner

        try:
            proc = github_runner.run_gh(
                [github_runner.resolve_gh(), *args],
                timeout=timeout,
                audit_caller=f"app:{self._app}",
                pin_host=host,
                audit_source=self._source,
                audit_target=f"{command} ownership read host={host}",
            )
        except (github_runner.SetupError, subprocess.TimeoutExpired, OSError):
            return None
        return proc.returncode, proc.stdout or ""

    def _spawn(
        self, command: str, args: list[str], host: str, timeout: float, input_text: str | None
    ) -> GithubCliResult:
        from kiro_crew import github_runner

        target = _audit_target(command, host)
        try:
            executable = github_runner.resolve_gh()
        except github_runner.SetupError:
            self._denied(resource=target, reason=GH_UNAVAILABLE)
            return GithubCliResult(command=command, error=GH_UNAVAILABLE)
        try:
            proc = github_runner.run_gh(
                [executable, *args],
                timeout=timeout,
                input_text=input_text,
                audit_caller=f"app:{self._app}",
                pin_host=host,
                audit_source=self._source,
                audit_target=target,
            )
        except subprocess.TimeoutExpired:
            return GithubCliResult(command=command, error=TIMED_OUT)
        except OSError:
            return GithubCliResult(command=command, error=NOT_STARTED)
        except github_runner.SetupError as exc:
            # Raised before the spawn when the log refused the invoked row, and after it
            # when the output was not UTF-8; the cause tells the two apart.
            undecodable = isinstance(exc.__cause__, UnicodeDecodeError)
            return GithubCliResult(
                command=command, error=UNDECODABLE_OUTPUT if undecodable else AUDIT_UNAVAILABLE
            )
        return GithubCliResult(
            returncode=proc.returncode,
            stdout=_redacted(proc.stdout),
            stderr=_redacted(proc.stderr),
            command=command,
        )


__all__ = [
    "AUDIT_UNAVAILABLE",
    "COMMAND_NOT_ALLOWED",
    "COMMAND_NOT_APPROVED",
    "GH_UNAVAILABLE",
    "GITHUB_COM",
    "HOST_NOT_ALLOWED",
    "INVALID_ARGUMENTS",
    "MAX_INPUT_BYTES",
    "MAX_TIMEOUT_SECS",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_STARTED",
    "PERMISSION",
    "TIMED_OUT",
    "UNDECODABLE_OUTPUT",
    "GithubCliResult",
    "GithubCliSDK",
]
