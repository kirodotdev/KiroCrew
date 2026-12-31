"""Policy-only update provider seam for enterprise self-update.

Abstracts *how* Kiro Crew checks for and applies updates behind a single
operator-supplied :class:`CommandProvider`.

**Trust placement (security-critical).** A command provider runs unsandboxed
shell code AS THE GATEWAY. Its commands therefore live in exactly ONE place: the
keystone-protected ``security_policy.json`` (surfaced as ``UpdatePins`` via
:func:`~kiro_crew.platform.governance.active_update_pins`), which a
prompt-injected agent shell can neither read nor write. ``config.json`` and
environment variables are agent-writable / process-inherited, so they cannot
reach this seam at all — there is no config or env path into it.

**Selection is by PRESENCE, not by a mechanism name.** There is no mechanism
enum any more. :func:`resolve_provider` returns a :class:`CommandProvider` when
the policy pins define a check or apply command, and ``None`` otherwise (the
ungoverned default, where the gateway keeps its built-in update behaviour).
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import sys
import tempfile
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import IO, Any, Awaitable, Callable, Coroutine, Protocol, runtime_checkable

from kiro_crew import platform_compat, update_ownership
from kiro_crew.edition_locks import locked_off
from kiro_crew.gateway_shutdown_budget import (
    UPDATE_INSTALLER_KILL_REAP_SECS,
    UPDATE_INSTALLER_TERM_GRACE_SECS,
)
from kiro_crew.platform_compat import (
    IS_POSIX,
    trusted_system_bin,
    trusted_system_path,
)

logger = logging.getLogger(__name__)


#: Ceiling on how much of an update command's output is kept. A version string
#: is tens of bytes and an error summary is logged truncated anyway.
_MAX_CAPTURED_OUTPUT = 64 * 1024


async def _wait_and_read(
    proc: asyncio.subprocess.Process, out: IO[bytes], err: IO[bytes], *, timeout: float
) -> tuple[bytes, bytes]:
    """Wait for *proc* to exit, for at most *timeout*, then read its stdout and stderr.

    The command writes stdout to *out* and stderr to *err*, unlinked temporary
    files, not pipes. So the wait ends when the
    command exits, whatever it left running: a process it started (``sleep 30 &``,
    an installer helper) can go on writing to the same file, and is never ended by
    a pipe that closed under it (``SIGPIPE``). The exit status stays the verdict.
    Keeps the first :data:`_MAX_CAPTURED_OUTPUT` bytes of each; ``os.pread`` leaves
    the file offset alone, so a leftover's own writes are not moved. The files
    themselves are not capped: their space is freed once the command and whatever
    it left close them.
    The read runs off the event loop, like the file's creation and close
    (:func:`_open_sink`, :func:`_close_sink`), so a stalled temp filesystem cannot
    stall the gateway.
    """
    await asyncio.wait_for(proc.wait(), timeout=timeout)
    return await asyncio.to_thread(lambda: (_read_head(out), _read_head(err)))


def _read_head(sink: IO[bytes]) -> bytes:
    """The first :data:`_MAX_CAPTURED_OUTPUT` bytes of *sink*.

    ``os.pread`` where there is one, so a leftover still writing keeps its offset.
    Windows has none, and never runs an update command (``_shell_exec_args``), so a
    plain seek and read serves its tests.
    """
    if hasattr(os, "pread"):
        return os.pread(sink.fileno(), _MAX_CAPTURED_OUTPUT, 0)
    sink.seek(0)
    return sink.read(_MAX_CAPTURED_OUTPUT)


async def _open_sink() -> IO[bytes]:
    """An unlinked temporary file for one of a command's streams, made off the event loop."""
    return await asyncio.to_thread(tempfile.TemporaryFile)


async def _close_sink(sink: IO[bytes] | None) -> None:
    if sink is not None:
        await asyncio.to_thread(sink.close)


async def _kill_and_reap(proc: asyncio.subprocess.Process) -> None:
    """Delegate to :func:`kiro_crew.platform_compat.kill_and_reap`.

    Kept as a module-level seam rather than a bare re-export so the
    module-local ceiling below keeps bounding the reap: existing callers
    (including function-local imports elsewhere) and tests resolve both
    names on THIS module.
    """
    # Module-object attribute lookup happens at call time, so tests patching
    # ``kiro_crew.platform_compat.kill_process_tree_async`` (inside the shared
    # helper) still intercept the tree kill.
    await platform_compat.kill_and_reap(proc, timeout=_REAP_TIMEOUT_SECS)


#: Ceiling on waiting for a killed updater tree. A descendant that ignores the
#: signal must not turn cleanup into a hang while the gateway is shutting down.
#: Mirrors the shared default so the updater's bound stays independently
#: patchable without touching every other reap site.
_REAP_TIMEOUT_SECS = 10

#: One run of the policy's ``apply_command``, its exit included: a command still
#: running past it is stopped and the apply reported failed.
_APPLY_TIMEOUT_SECS = 600


#: How long an installer stopped by its route's TIMEOUT (not by shutdown) gets
#: to roll back after SIGTERM. No shutdown cap applies there, and the rollback
#: deletes the half-built tree before moving the old one back, which is slow on
#: a network home directory; the shutdown arm keeps the shorter
#: ``UPDATE_INSTALLER_TERM_GRACE_SECS``.
INSTALLER_TIMEOUT_TERM_GRACE_SECS = 60.0


async def _stop_installer(proc: asyncio.subprocess.Process, *, grace: float | None = None) -> None:
    """Stop an in-flight update installer so its own rollback can run.

    An installer that replaces the install in place moves the old tree aside
    first and restores it from a TERM trap if it is interrupted. SIGKILL skips
    that trap and leaves no install at all, so the group gets SIGTERM and
    *grace* seconds to finish, then SIGKILL. The cancellation (shutdown) arm of
    every apply route uses the default, :data:`UPDATE_INSTALLER_TERM_GRACE_SECS`
    read at call time (as :func:`_start_installer` reads it), so this module's
    binding is the one seam for it; the timeout arm passes
    :data:`INSTALLER_TIMEOUT_TERM_GRACE_SECS`. The check command keeps
    :func:`_kill_and_reap`, since it changes nothing.
    """
    if grace is None:
        grace = UPDATE_INSTALLER_TERM_GRACE_SECS
    await platform_compat.terminate_and_reap(
        proc, grace=grace, reap_timeout=UPDATE_INSTALLER_KILL_REAP_SECS
    )


async def _start_installer(
    spawn: Coroutine[Any, Any, asyncio.subprocess.Process],
    *,
    stop: Callable[[asyncio.subprocess.Process], Awaitable[None]] | None = None,
) -> asyncio.subprocess.Process:
    """Start an update child so a cancel that lands during the start still stops it.

    The stop is :func:`_stop_installer`'s graceful TERM, or *stop* for a child with
    no TERM trap to honour.
    """
    start = asyncio.ensure_future(spawn)
    try:
        return await asyncio.shield(start)
    except asyncio.CancelledError:
        if start.done() and start.cancelled():
            raise
    loop = asyncio.get_running_loop()
    deadline = loop.time() + UPDATE_INSTALLER_TERM_GRACE_SECS
    while not start.done():
        remaining = deadline - loop.time()
        if remaining <= 0:
            start.cancel()
            logger.warning("Update: cancelled while the update child was still starting")
            raise asyncio.CancelledError
        try:
            await asyncio.wait({start}, timeout=remaining)
        except asyncio.CancelledError:
            pass
    if start.cancelled():
        raise asyncio.CancelledError
    error = start.exception()
    if error is not None:
        logger.warning("Update: cancelled; the update child failed to start: %s", error)
        raise asyncio.CancelledError
    if stop is not None:
        await stop(start.result())
        raise asyncio.CancelledError
    grace = max(0.0, deadline - loop.time())
    if grace == 0.0:
        logger.warning(
            "CommandProvider.apply: cancelled; the update child finished starting after "
            "the TERM grace ran out, so it is killed without a graceful stop"
        )
    await _stop_installer(start.result(), grace=grace)
    raise asyncio.CancelledError


@dataclass(frozen=True)
class UpdateCheckResult:
    """Result of an update availability check."""

    available: bool = False
    remote_version: str = ""
    error: str = ""


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class UpdateProvider(Protocol):
    """Documents the contract an operator-supplied provider must satisfy.

    This Protocol has exactly one implementation in-tree
    (:class:`CommandProvider`); it is kept purely as living documentation of the
    check/apply contract an enterprise's command provider is expected to honour.
    Implementations must be safe for concurrent use (the gateway may call
    ``check()`` from multiple coroutines on boot).
    """

    async def check(self) -> UpdateCheckResult:
        """Check whether an update is available.

        Returns :class:`UpdateCheckResult` with ``available=True`` when a newer
        version exists. On transient errors, ``error`` is set and ``available``
        is False — callers must not treat an errored check as "up to date".
        """
        ...

    async def apply(self) -> bool:
        """Apply the update. Returns True on success.

        On failure returns False (the existing install is left intact).
        The caller is responsible for restarting the process after a
        successful apply.
        """
        ...


# ---------------------------------------------------------------------------
# Platform helpers
# ---------------------------------------------------------------------------

# Canonical machine name mapping — covers the values platform.machine() returns
# on each OS+arch combination we support.
_MACHINE_ALIASES: dict[str, str] = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "x64": "x86_64",
    "aarch64": "arm64",
    "arm64": "arm64",
}


def _current_platform_key() -> str:
    """Return the normalized platform key for the running host.

    Format: ``{sys.platform}-{machine}`` where machine is one of
    ``x86_64`` or ``arm64``.  Examples: ``linux-x86_64``, ``darwin-arm64``,
    ``win32-x86_64``.

    Falls back to the raw ``platform.machine()`` value (lowercased) when the
    architecture is unrecognized, so an operator can still target exotic
    hardware by using the raw key in ``platform_commands``.
    """
    raw_machine = platform.machine().lower()
    normalized = _MACHINE_ALIASES.get(raw_machine, raw_machine)
    return f"{sys.platform}-{normalized}"


#: ``CommandProvider.check()``'s error on a platform that refuses every update
#: command. Nothing ran, so callers report a deferral, not a failed check.
ERR_REFUSED_ON_PLATFORM = "update commands do not run on Windows"


def commands_refused_here() -> bool:
    """True on Windows, where every update command is refused (:func:`_shell_exec_args`)."""
    return sys.platform == "win32"


def _shell_exec_args(command: str) -> list[str] | None:
    """Return the argv for running *command* in the platform's shell, or None.

    POSIX: ``[<trusted sh>, "-c", command]``. Windows: ``None`` — see below.

    The shell binary is resolved through :func:`trusted_system_bin` (fixed
    system directories) rather than as a bare ``"sh"`` argv name, because a
    gateway's ``PATH`` can lead with an agent-writable directory (a worktree venv
    ``bin``, ``~/.local/bin``): a bare name would let a planted ``~/.local/bin/sh``
    shim run with the gateway's credentials.

    Returns ``None`` (fail CLOSED) when no trusted shell is found — the caller
    must treat that as "cannot run" rather than falling back to a bare name,
    because the bare-name fallback is exactly the agent-writable-PATH hole this
    resolution exists to close.

    **Windows is refused outright**, and that is a deliberate restriction rather
    than a gap: pinning the shell alone does not make the CHILD's lookup safe,
    and the second hop cannot be closed on Windows today.
    :func:`platform_compat.trusted_system_path` returns ``None`` there (Windows
    helpers live beside their install rather than on a search path), so
    :func:`_trusted_path_env` has no trusted ``PATH`` to substitute, and
    ``cmd.exe`` additionally resolves a bare command word from the working
    directory first. A command provider that runs unsandboxed code as the gateway
    must not rely on a lookup an agent can influence, so the Windows lane stays
    closed until it has a trusted lookup and a trusted working directory.
    """
    if commands_refused_here():
        return None
    shell = trusted_system_bin("sh")
    return [shell, "-c", command] if shell else None


def _trusted_path_env() -> dict[str, str] | None:
    """The gateway environment with ``PATH`` narrowed to trusted system dirs.

    Pinning the shell binary is not sufficient on its own: the shell then
    resolves the operator's own command words (``my-updater check``) through
    ``PATH``, and a gateway's ``PATH`` can lead with agent-writable directories
    (a worktree venv ``bin``, ``~/.local/bin``). Narrowing ``PATH`` for the child
    closes that second hop.

    Consequence for operators, and why it is the right default: a command whose
    binary does NOT live in a system directory must be written as an ABSOLUTE
    path in the policy (``/opt/acme/bin/acme-pkg update kirocrew``). An
    execution-authorizing command naming its binary absolutely is the posture we
    want anyway, since it also removes any ambiguity about which binary runs.

    Only ``PATH`` is replaced; the rest of the environment is left alone, so a
    command can still read the proxy, locale and credential-helper variables its
    package manager needs.

    Returns ``None`` (fail CLOSED) when there is no trusted ``PATH`` to
    substitute. Passing the inherited ``PATH`` through instead would leave the
    child's lookup agent-influenceable, which is the whole hole this closes.
    """
    trusted = trusted_system_path()
    if not trusted:
        return None
    env = dict(os.environ)
    env["PATH"] = trusted
    # Narrowing PATH is not enough on its own: the loader variables below make an
    # interpreter execute agent-writable code no matter which binary was resolved.
    # PYTHONPATH plus a planted ``sitecustomize.py`` runs on EVERY Python start,
    # and the LD_*/DYLD_* family does the same for any dynamically linked binary,
    # so an update command that happens to be a Python or shell wrapper would
    # execute that code as the gateway. Dropped rather than sanitised: an update
    # command has no business inheriting an interpreter search path.
    for var in _INJECTABLE_LOADER_VARS:
        env.pop(var, None)
    # Exported shell FUNCTIONS are the same threat carrying an open-ended name:
    # bash imports ``BASH_FUNC_<name>%%`` (4.3+) or ``BASH_FUNC_<name>()`` (the
    # patched-4.2 form), and the resulting function shadows that command word
    # outright -- beating the narrowed PATH above rather than competing in it.
    # Matched by PREFIX because the suffix is version-specific, so neither form
    # can be missed and no future one has to be enumerated.
    for var in [k for k in env if k.startswith("BASH_FUNC_")]:
        env.pop(var, None)
    return env


#: Environment variables that make an interpreter, a dynamic linker, or the
#: shell itself load code from a caller-controlled path. Removed from every
#: update-command child. ``SHELLOPTS``/``PS4`` are the shell's own pair: the
#: command runs via ``[<sh>, "-c", ...]`` and where that ``sh`` is bash,
#: ``SHELLOPTS=xtrace`` enables tracing while ``PS4`` is expanded with command
#: substitution, so a payload there runs before the command does.
_INJECTABLE_LOADER_VARS: tuple[str, ...] = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSTARTUP",
    "PYTHONEXECUTABLE",
    "PYTHONUSERBASE",
    "PYTHONWARNINGS",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "LD_AUDIT",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH",
    "DYLD_FRAMEWORK_PATH",
    "BASH_ENV",
    "ENV",
    "SHELLOPTS",
    "PS4",
    "IFS",
)


#: How much of a command's own output one log line carries.
_LOGGED_OUTPUT_CHARS = 300


def _redacted_output(data: bytes) -> str:
    """*data* decoded, redacted and stripped, still whole: callers cut it after.

    Redaction goes through the CONTEXT, not `security.redact` directly: an
    update command's output is prime territory for a host-specific credential
    shape (an internal registry cookie, an SSO token in a fetch URL), and those
    live in a loaded companion's regexes rather than in the OSS baseline. The
    `_log_` spelling is the one that cannot raise -- see its docstring.

    Redact BEFORE truncating. Slicing first can cut a credential in half, and
    half a token does not match the redactors' patterns (an AWS key needs its
    full 20 chars to match), so the surviving fragment would reach gateway.log
    and /api/logs verbatim. A cap is for log volume, so it belongs last.

    The log line's own shape pass (``log_redaction.redact_log_shapes``) runs here
    too, unconditionally and on the whole output: a bare ``Bearer <token>``
    matches only with its scheme in view, and a cut can keep the value and drop
    the scheme.
    """
    from kiro_crew.log_redaction import redact_log_shapes
    from kiro_crew.platform.context import redact_log_via_context

    text = redact_log_via_context((data or b"").decode(errors="replace"))
    return redact_log_shapes(text).strip()


def _log_check_reason(returncode: int | None, stderr: bytes) -> None:
    """Log what a check that offers no update wrote on stderr, if anything.

    Stderr is the command's only way to say why (updates paused, a version
    withheld, the update service unreachable), and the verdict carries none of
    it. Logged on every such check, not once per run: checks are hours apart,
    and a once-only line can rotate out of gateway.log before a person looks.
    """
    reason = _redacted_output(stderr)[:_LOGGED_OUTPUT_CHARS]
    if reason:
        logger.info("CommandProvider.check: no update (rc=%s): %s", returncode, reason)


# ---------------------------------------------------------------------------
# Command provider (the one operator-supplied implementation)
# ---------------------------------------------------------------------------


@dataclass
class CommandProvider:
    """Runs operator-configured shell commands for check and apply.

    Security: commands come ONLY from the keystone-protected
    ``security_policy.json`` (via ``UpdatePins``), never from environment
    variables, config.json, or feed data. The operator who controls that file
    already has full host access.

    ``check_command`` must exit 0 and print the available version to stdout
    when an update is available, or exit non-zero when up to date.

    ``apply_command`` must exit 0 on success; a non-zero exit means the apply
    failed and the existing install is intact.

    **Platform-aware commands.** The top-level ``check_command``/``apply_command``
    are the default for all platforms. ``platform_commands`` allows per-platform
    overrides keyed by ``{sys.platform}-{machine}`` (e.g. ``linux-x86_64``,
    ``darwin-arm64``, ``win32-x86_64``). When the current platform key matches
    an entry, its ``check_command``/``apply_command`` values override the
    top-level defaults for that field only.

    On POSIX systems commands run via a trusted ``sh -c`` with a trusted-only
    ``PATH``. Windows is not supported yet and both verbs refuse there: the
    child's command lookup cannot be made trustworthy on Windows today (see
    :func:`_shell_exec_args`), so ``win32-*`` keys in ``platform_commands`` are
    accepted by the schema but never reached.
    """

    check_command: str = ""
    apply_command: str = ""
    platform_commands: dict[str, dict[str, str]] = dataclass_field(default_factory=dict)

    def _resolve_command(self, field: str) -> str:
        """Resolve the effective command for *field* on this platform.

        Checks ``platform_commands[current_key][field]`` first, then falls back
        to the top-level attribute.
        """
        key = _current_platform_key()
        overrides = self.platform_commands.get(key, {})
        if overrides and overrides.get(field):
            return overrides[field]
        return getattr(self, field, "")

    def can_apply(self) -> bool:
        """True when an ``apply_command`` is configured AND can run here.

        The dashboard's check path uses this to decide whether to offer an
        Update button at all: a provider configured with only a
        ``check_command`` can report availability but cannot act, and a button
        that can only fail would contradict the honesty contract the check
        cache carries. The runnability half matters on Windows, where
        :func:`_shell_exec_args` refuses every command — a configured
        ``apply_command`` there must not render a button whose only possible
        outcome is ``policy_update_failed``.

        NOTE: True means the PROVIDER can apply. It does NOT imply a git
        checkout — callers that git-reset must gate on
        :func:`resolve_provider` first, as both existing callers do.
        """
        cmd = self._resolve_command("apply_command")
        return bool(cmd) and _shell_exec_args(cmd) is not None

    async def check(self) -> UpdateCheckResult:
        """Run check_command. Exit 0 + non-empty stdout version = available."""
        cmd = self._resolve_command("check_command")
        if not cmd:
            refused = commands_refused_here()
            reason = ERR_REFUSED_ON_PLATFORM if refused else "no check_command configured"
            return UpdateCheckResult(error=reason)

        argv = _shell_exec_args(cmd)
        if argv is None:
            if commands_refused_here():
                return UpdateCheckResult(error=ERR_REFUSED_ON_PLATFORM)
            return UpdateCheckResult(error="no trusted shell found")
        env = _trusted_path_env()
        if env is None:
            return UpdateCheckResult(error="no trusted PATH for the update command")

        proc: asyncio.subprocess.Process | None = None
        out: IO[bytes] | None = None
        err: IO[bytes] | None = None
        try:
            out = await _open_sink()
            err = await _open_sink()
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=out,
                stderr=err,
                env=env,
                # Own session so the whole pipeline is one killable group and
                # cannot signal back into the gateway's group.
                start_new_session=IS_POSIX,
                # Root, not the gateway's cwd: a relative command word
                # (``./update.sh``) would otherwise resolve inside whatever
                # directory the gateway was launched from, which can be an
                # agent-writable checkout. Operator commands name absolute paths.
                cwd="/",
            )
            stdout, stderr = await _wait_and_read(proc, out, err, timeout=60)
        except asyncio.CancelledError:
            if proc is not None:
                await _kill_and_reap(proc)
            raise
        except asyncio.TimeoutError:
            if proc is not None:
                await _kill_and_reap(proc)
            return UpdateCheckResult(error="check_command timed out")
        except OSError:
            # OSError, not just FileNotFoundError: fd or process exhaustion
            # raises a different OSError, and a manual update must get an error
            # verdict back rather than an exception escaping the provider.
            return UpdateCheckResult(error="could not start check_command")
        finally:
            await _close_sink(out)
            await _close_sink(err)

        if proc.returncode != 0:
            # Non-zero = no update available (not an error)
            _log_check_reason(proc.returncode, stderr)
            return UpdateCheckResult(available=False)

        version = (stdout or b"").decode(errors="replace").strip()
        # An exit-0 check that prints NO version is a broken command, not an
        # available update. Returning available=True with remote_version=''
        # would make apply() run and the gateway restart to the SAME version,
        # forever — an infinite update-restart loop. Fail the check instead.
        if not version:
            _log_check_reason(0, stderr)
            return UpdateCheckResult(error="check_command produced no version")
        # Sanitize: version should be a short string, no shell metacharacters
        if len(version) > 128:
            version = version[:128]
        return UpdateCheckResult(available=True, remote_version=version)

    @update_ownership.owning(update_ownership.Step.POLICY_APPLY)
    async def apply(self) -> bool:
        """Run apply_command. Exit 0 = success.

        The command can rewrite the install in place, so the call owns a missing
        bundle while it runs (``update_ownership``).
        """
        cmd = self._resolve_command("apply_command")
        if not cmd:
            logger.warning("CommandProvider.apply: no apply_command configured")
            return False

        argv = _shell_exec_args(cmd)
        if argv is None:
            refused = commands_refused_here()
            reason = ERR_REFUSED_ON_PLATFORM if refused else "no trusted shell found"
            logger.error("CommandProvider.apply: %s — refusing to run", reason)
            return False
        env = _trusted_path_env()
        if env is None:
            logger.error("CommandProvider.apply: no trusted PATH — refusing to run")
            return False

        logger.info("CommandProvider.apply: running apply command")
        proc: asyncio.subprocess.Process | None = None
        out: IO[bytes] | None = None
        err: IO[bytes] | None = None
        try:
            out = await _open_sink()
            err = await _open_sink()
            proc = await _start_installer(
                asyncio.create_subprocess_exec(
                    *argv,
                    stdout=out,
                    stderr=err,
                    env=env,
                    # Own session so the whole pipeline is one killable group and
                    # cannot signal back into the gateway's group.
                    start_new_session=IS_POSIX,
                    # Root, not the gateway's cwd: a relative command word
                    # (``./update.sh``) would otherwise resolve inside whatever
                    # directory the gateway was launched from, which can be an
                    # agent-writable checkout. Operator commands name absolute paths.
                    cwd="/",
                )
            )
            stdout, stderr = await _wait_and_read(proc, out, err, timeout=_APPLY_TIMEOUT_SECS)
        except asyncio.CancelledError:
            if proc is not None:
                await _stop_installer(proc)
            logger.warning("CommandProvider.apply: cancelled — update child stopped")
            raise
        except asyncio.TimeoutError:
            if proc is not None:
                await _stop_installer(proc, grace=INSTALLER_TIMEOUT_TERM_GRACE_SECS)
            logger.error("CommandProvider.apply: timed out (%ds)", _APPLY_TIMEOUT_SECS)
            return False
        except OSError:
            # OSError, not just FileNotFoundError (see check() above).
            logger.exception("CommandProvider.apply: could not start the command")
            return False
        finally:
            await _close_sink(out)
            await _close_sink(err)

        if proc.returncode != 0:
            # Redact credentials AND token-bearing URLs before logging stderr,
            # so neither an inline token nor a presigned/token URL enters the
            # persistent ring buffer or the /api/logs dashboard stream.
            logger.error(
                "CommandProvider.apply: failed (rc=%d): %s",
                proc.returncode,
                _redacted_output(stderr)[:500],
            )
            return False

        if len(stdout) >= _MAX_CAPTURED_OUTPUT:
            # Only the first 64 KiB is kept, so its end may not be the output's
            # end, and the cap can cut a credential in half where no redactor
            # matches.
            logger.info(
                "CommandProvider.apply: succeeded; its output reached %d KiB and is not logged",
                _MAX_CAPTURED_OUTPUT // 1024,
            )
        elif said := _redacted_output(stdout)[-_LOGGED_OUTPUT_CHARS:]:
            # The end of an install's output is where it says what it installed.
            logger.info("CommandProvider.apply: succeeded; its output ends: %s", said)
        else:
            logger.info("CommandProvider.apply: succeeded")
        return True


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


async def apply_policy_update() -> bool | None:
    """Run the policy-defined update, or ``None`` when no provider is configured.

    The single seam every MANUAL update entry point shares with the unattended
    boot check. Without it, `POST /api/update` and `kirocrew update` would run
    the built-in git/CDN update on a host whose administrator selected a
    different package manager, which is exactly the bypass this policy exists to
    prevent -- and a bypass an authenticated operator could trigger by accident.

    ``None`` means "no policy provider, carry on with the built-in path".
    ``True``/``False`` is the provider's own apply verdict, and the caller must
    NOT fall back to the built-in path on ``False``: a configured provider owns
    the update, and its failure is a failure, not a reason to run the mechanism
    the operator excluded.
    """
    provider = resolve_provider()
    if provider is None:
        return None
    return await provider.apply()


def resolve_provider() -> CommandProvider | None:
    """Resolve the operator-supplied command provider, or ``None``.

    **Trust placement (security-critical).** A command provider executes
    unsandboxed shell code AS THE GATEWAY, so its commands are read ONLY from the
    keystone-protected ``security_policy.json`` (via ``UpdatePins``), which a
    prompt-injected agent shell cannot write. There is no ``config.json`` or
    environment path into this seam.

    **Presence is the selection.** When the active pins define a ``check_command``
    or an ``apply_command`` (top-level or per-platform), a
    :class:`CommandProvider` is returned; otherwise ``None`` — the ungoverned
    default, where the gateway keeps its built-in update behaviour.

    Always ``None`` in an LTS build: managed update commands are off there
    whatever the policy pins (RFC LTS edition, Red "Managed update
    commands").
    """
    if locked_off():
        return None
    try:
        from kiro_crew.platform.governance import active_update_pins

        pins = active_update_pins()
    except Exception:
        logger.debug("Reading update pins from policy failed", exc_info=True)
        return None

    check_command = getattr(pins, "check_command", "") or ""
    apply_command = getattr(pins, "apply_command", "") or ""
    platform_commands = {
        k: dict(v) for k, v in (getattr(pins, "platform_commands", {}) or {}).items()
    }
    # A policy may define commands ONLY per platform (an operator whose package
    # manager exists on some hosts and not others, with no sensible default).
    # Ignoring that shape here would silently fall through to the built-in
    # updater and bypass the administrator-selected package manager, so any
    # per-platform command counts as presence too. Whether the CURRENT platform
    # has one is CommandProvider's decision, and it refuses when it does not.
    has_platform_command = any(
        entry.get("check_command") or entry.get("apply_command")
        for entry in platform_commands.values()
    )
    if check_command or apply_command or has_platform_command:
        return CommandProvider(
            check_command=check_command,
            apply_command=apply_command,
            platform_commands=platform_commands,
        )
    return None


__all__ = [
    "ERR_REFUSED_ON_PLATFORM",
    "UpdateCheckResult",
    "UpdateProvider",
    "CommandProvider",
    "apply_policy_update",
    "commands_refused_here",
    "resolve_provider",
    "_current_platform_key",
    "_kill_and_reap",
    "_wait_and_read",
    "_shell_exec_args",
    "_trusted_path_env",
]
