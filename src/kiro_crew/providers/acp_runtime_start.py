"""Start an ``AcpProvider`` session on a shared ``AcpRuntime``.

The cold start of a runtime-backed session: spawn, resume past a stale native session
lock or fall back to a fresh session with history replay, the configured model pin, the
startup telemetry, the session identity the runtime is handed, and the start-time check
for an MCP server that gave the session no tools.

Each function here whose first parameter is ``self`` is an ``AcpProvider`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_client``,
``_defer_replay_sid_promotion``, ``_history_replay_needed``, ``_resume_refused_sid``,
``_shared_scratch``, ``kas_memory_mode``, ``start_phases``.

Instance fields read: ``_accepts_elicitation``, ``_child_fidelity_aware``, ``_crew_agent``,
``background_qos``,
``_harness_pin``, ``_keepalive_routed``, ``_on_gate_acquired``, ``_on_gate_queued``,
``_tool_search``, ``focus_resume``, ``kas_memory_new_mode``, ``member_context``, ``memory_mode``,
``hosts_other_sessions``, ``owning_app``,
``start_priority``.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import turn_timing
from kiro_crew.acp import kiro_signin_hold
from kiro_crew.acp.client import (
    DEFAULT_MODEL,
    AcpAuthRequired,
    sandbox_init_failure_for_runtime,
)
from kiro_crew.acp.kas_cli_settings import default_model_notice, kiro_cli_default_model
from kiro_crew.acp.kas_engine_refusal import AcpKasEngineRefused, kas_engine_refused
from kiro_crew.acp.kas_extract_repair import AcpKasExtractBroken
from kiro_crew.acp.kas_hung_start import (
    KasStartHung,
    end_given_up,
    given_up_ended,
    last_try,
    unless_hung,
)
from kiro_crew.acp.mcp_session_report import (
    McpSessionReport,
    sanitize_sink_text,
    servers_exposing_no_tools,
)
from kiro_crew.acp.no_model_provider import AcpModelListRefused
from kiro_crew.acp.proxy_refusal import _is_proxy_refusal
from kiro_crew.acp.runtime import AcpRuntime, AcpRuntimeDead, AcpRuntimeError
from kiro_crew.acp.runtime_session_create import _add_start_phase
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_mcp import KasGovernanceOffError
from kiro_crew.acp.session_handle_model_selection import apply_configured_model
from kiro_crew.acp.session_handle_runtime_contract import AcpResumeNotRestored, answer_lost
from kiro_crew.acp.session_mcp import agent_spec_snapshot
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.session_provider_mcp_reinject import (
    CLOSE_IN_PROGRESS_MARKER,
    take_load_timed_out,
)
from kiro_crew.acp.session_provider_shared import (
    RuntimeTreeGone,
    note_unconfirmed_teardown,
    teardown_confirmed,
)
from kiro_crew.acp.transport_errors import AcpDelegateLaunchFailed, delegate_launch_failed
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKENDS_HARNESS_OWNED_SESSIONS,
    ACP_BACKENDS_MCP_WIRE_REINJECT,
    ACP_BACKENDS_MEMBER_DISPATCH,
)
from kiro_crew.agent_sdk import host_auth
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_SHARED_RUNTIME_ONLY_FOR_CHATS
from kiro_crew.agent_sdk.start_tries import claim_waits, note_engines_spent, tries_once
from kiro_crew.agent_sdk.tool_gate import (
    ADAPTER_EXPOSED_CREDENTIAL_LEAVES,
    adapter_expose_files,
    label_for,
)
from kiro_crew.agent_sdk.tool_search import resume_takes_tool_search_replay
from kiro_crew.bot_chat_ending_fence import runtime_close_leaves_servers
from kiro_crew.config.paths import kiro_sessions_dir
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.messaging.link import telemetry_channel_of
from kiro_crew.platform_compat import pid_exists
from kiro_crew.providers.cleanup import _is_safe_path
from kiro_crew.providers.kas_start_pin import (
    EarlyPinSlot,
    drop_early_pin,
    finish_early_pin,
    start_pin_early,
)
from kiro_crew.start_priority import StartPriority
from kiro_crew.startup_deadline import cancel_outcome

if TYPE_CHECKING:
    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.providers.acp import AcpProvider

#: The provider's own logger, so these records carry the provider's name.
logger = logging.getLogger("kiro_crew.providers.acp")


# session/load retry past a stale native session lock: a kiro-cli holder killed
# uncleanly can leave its per-session lock held briefly, so retrying with backoff
# resumes LOSSLESSLY. If the lock never clears, fall back to a fresh session +
# history replay (see _start_kiro_runtime_impl).
_RESUME_MAX_ATTEMPTS = 4  # total session/load attempts before fresh fallback
# Bound on the setup failure's own text in the failed-setup warning: enough for
# an RPC error's message, short enough that one line stays one line.
_SETUP_FAILURE_LOG_CAP = 300
# Whole budget for the start-time /mcp + /tools read (see
# AcpProvider._note_zero_tool_servers). Both answer in well under a second; the
# bound only stops a silent backend from holding the start.
_ZERO_TOOL_CHECK_TIMEOUT_SECS = 5.0
_RESUME_BACKOFF_BASE_S = 1.0  # backoff = base * 2**attempt → 1s, 2s, 4s between attempts
# Case-insensitive substrings of a session/load error that name a TRANSIENT lock
# condition, one that clears once the previous holder finishes dying:
#
# * "active in another process": the dead holder's lock is still held.
# * "re-read lock file": kiro-cli re-reads its new lock to confirm it won, and the
#   previous holder's exit handler unlinked the same path in that window (seen on
#   the dashboard hard-stop path's eager respawn).
#
# * "a close is in progress": KAS is still running a ``session/close`` of this id
#   (an MCP re-inject's, whose request budget can end before the close does).
#
# Not a bare "lock file": a permanent failure ("failed to open lock file:
# Permission denied") must fail fast to the fresh-session fallback.
_RESUME_TRANSIENT_LOCK_MARKERS: tuple[str, ...] = (
    "active in another process",
    "re-read lock file",
    CLOSE_IN_PROGRESS_MARKER,
)


def _unlink_dead_session_lock(session_id: str) -> bool:
    """Remove ``<sid>.lock`` when the PID it names is dead; True when removed.

    kiro-cli writes ``{"pid": N, "started_at": ...}`` and deletes it only on a
    clean exit, so a SIGKILLed holder leaves a lock that refuses every later
    session/load. A live holder (including one we may not signal) or a lock we
    cannot read or parse is left alone.
    """
    sessions_dir = kiro_sessions_dir()
    lock = sessions_dir / f"{session_id}.lock"
    if not session_id or not _is_safe_path(lock, sessions_dir):
        return False
    try:
        pid = json.loads(lock.read_text(encoding="utf-8"))["pid"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if type(pid) is not int or pid <= 0 or pid_exists(pid):
        return False
    try:
        lock.unlink()
    except OSError:
        return False
    logger.warning("Removed stale kiro session lock %s (holder PID %d is dead)", lock, pid)
    return True


def _is_transient_resume_lock_error(exc: BaseException) -> bool:
    """True when *exc* from ``session/load`` names a lock race worth retrying."""
    text = str(exc).lower()
    return any(marker in text for marker in _RESUME_TRANSIENT_LOCK_MARKERS)


# What codex writes on stderr when the AWS SDK finds no credential it can read. The
# ACP answer itself is the SDK's generic -32000 ``Authentication required``, which a
# codex signed out of a non-AWS provider gives too, so it alone names no AWS cause.
_MASKED_CREDENTIAL_AUTH_RE = re.compile(r"failed to load aws credentials", re.IGNORECASE)


def credential_mask_auth_note(backend: str, hidden: tuple) -> str:
    """The note naming the credential mask in an AWS auth failure of *backend*.

    Built from *hidden*, the mask this spawn actually ran under, so the stores it
    names are the ones the child could not read. It names every entry the mask
    hides directly under the home (``~/.aws``, ``~/.ssh``, a sign-in cookie
    directory, ...): a ``credential_process`` runs under the same mask, so one
    that reads a key or cookie kept in any of them fails here. Deeper entries
    (another tool's token file, Kiro Crew's own data home) are left out to keep
    the note short, which is why it says "including". Path names only: it never
    echoes a path's contents or a secret.
    """
    home = os.path.expanduser("~")
    stores = sorted({os.path.basename(p) for p in hidden if os.path.dirname(p) == home})
    label = label_for(backend)
    return (
        f"Kiro Crew hides credential stores from {label} on purpose, including "
        f"{', '.join(f'~/{name}' for name in stores)}; of ~/.aws only ~/.aws/config "
        f"is readable. Bedrock via {label} needs a credential_process in that file "
        "that reads nothing under these paths, so SSO, static keys, and a "
        "credential_process that needs a sign-in cookie or key kept in one of them "
        "cannot work. Keep static keys in ~/.aws/credentials, not ~/.aws/config, "
        "and do not make ~/.aws/config a symlink."
    )


# What codex writes when its own ``credential_export`` command (the provider's
# ``aws.credential_export`` in ~/.codex/config.toml) fails. The command runs
# under the same mask. codex-acp 2.15.0 with codex 0.177.4 or 0.179.0 writes
# the reason as the turn's text, and the turn's error carries it
# (captured frames in test_codex_terminal_error_fidelity).
_MASKED_CREDENTIAL_EXPORT_RE = re.compile(
    r"aws credential export command (?:timed out|exited)", re.IGNORECASE
)


def credential_mask_export_note(backend: str, hidden: tuple) -> str:
    """The note naming the credential mask when *backend*'s credential export fails.

    The stores are named as :func:`credential_mask_auth_note` names them. The
    note is built per runtime, which may serve several chats, so it cannot tell
    whether the failing chat is a bot's: it gives both steps a person has. A bot
    pinned to *backend* keeps it until its own Agent harness setting changes
    (``select_provider_backend``: the pin outranks the default). A running chat
    keeps its harness, so Settings, Agent Harness (the default) helps a new chat.
    shortcut: a chat created with a backend pick (``spawn_run`` or
    ``session_create`` with ``backend``) outranks both steps; only the agent that
    made it can pick again. Name that case if users hit it.
    """
    home = os.path.expanduser("~")
    stores = sorted({os.path.basename(p) for p in hidden if os.path.dirname(p) == home})
    label = label_for(backend)
    named = ", ".join(
        f"~/{name} (all but ~/.aws/config)" if name == ".aws" else f"~/{name}" for name in stores
    )
    return (
        f"Kiro Crew hides {named} from {label} and from its credential export command. "
        "An export that reads a sign-in kept there cannot work here. For a bot, "
        "pick another Agent harness in that bot's settings. For other chats, pick "
        "another harness in Settings \u2192 Agent Harness, then start a new chat."
    )


def _with_credential_mask_note(
    runtime: object, message: str, cause: BaseException, *, read_stderr: bool = True
) -> str:
    """*message*, plus the mask note when the mask explains *cause*.

    Added only when all three hold: this spawn ran under a credential mask, that
    mask re-exposes ``~/.aws/config`` (so ``~/.aws`` itself is hidden), and the
    failure or the child's stderr says codex's credential export timed out or
    exited (:func:`credential_mask_export_note`) or, failing that, that the AWS
    SDK could not load a credential (:func:`credential_mask_auth_note`). Never
    added twice.
    ``read_stderr=False`` matches *cause* alone: the stderr tail lives as long
    as the runtime, so a turn must not inherit an old line.
    """
    backend = getattr(runtime, "acp_backend", None)
    hidden = getattr(runtime, "sandbox_hidden_dirs", None)
    if not isinstance(backend, str) or not isinstance(hidden, tuple) or not hidden:
        return message
    config = os.path.join(os.path.expanduser("~"), ".aws", "config")
    if config not in adapter_expose_files(backend, hidden):
        return message
    tail_reader = getattr(runtime, "redacted_stderr_tail", None) if read_stderr else None
    tail = tail_reader() if callable(tail_reader) else ""
    kind = _masked_credential_failure(str(cause), tail if isinstance(tail, str) else "")
    if kind == "export":
        note = credential_mask_export_note(backend, hidden)
    elif kind == "auth":
        note = credential_mask_auth_note(backend, hidden)
    else:
        return message
    return message if note in message else f"{message} {note}"


def _masked_credential_failure(cause: str, tail: str) -> str | None:
    """``"export"``, ``"auth"`` or ``None``: which mask note the newest failure needs.

    The failure's own text decides first: an export failure also says AWS
    credentials failed to load, so the export pattern is tried first there. Only
    when it names neither does the stderr tail decide, and there the pattern
    whose last match comes later wins: the tail lives as long as the runtime, so
    an earlier export failure must not name a later credential-load failure.
    """
    if _MASKED_CREDENTIAL_EXPORT_RE.search(cause):
        return "export"
    if _MASKED_CREDENTIAL_AUTH_RE.search(cause):
        return "auth"
    last_export = max((m.start() for m in _MASKED_CREDENTIAL_EXPORT_RE.finditer(tail)), default=-1)
    last_auth = max((m.start() for m in _MASKED_CREDENTIAL_AUTH_RE.finditer(tail)), default=-1)
    if last_export < 0 and last_auth < 0:
        return None
    # One export line says both ("failed to load AWS credentials: AWS credential
    # export command ..."), and its export match starts later, so it stays "export".
    return "export" if last_export > last_auth else "auth"


def _name_credential_mask(runtime: object, exc: BaseException, *, read_stderr: bool = True) -> None:
    """Append the mask note to *exc*'s own text in place, keeping its type.

    *read_stderr* is passed through to :func:`_with_credential_mask_note`.
    """
    text = str(exc)
    named = _with_credential_mask_note(runtime, text, exc, read_stderr=read_stderr)
    if named != text:
        exc.args = (named,)


def _raise_if_answered_signed_out(runtime: AcpRuntime, backend: str, exc: AcpRuntimeError) -> None:
    """Raise the sign-in message when *exc* is *backend*'s own signed-out answer.

    Called from the adapter-only arms, so the kiro path never reaches it (H13).
    Reads the error frame alone, never the text of a process death, and leaves out
    a network proxy's 407, which is worded alike and which no sign-in fixes.
    """
    if exc.rpc_error is None:
        return
    answer = str(exc.rpc_error)
    if host_auth.reports_signed_out(backend, answer) and not _is_proxy_refusal(answer):
        signed_out = _with_credential_mask_note(runtime, host_auth.signed_out_message(backend), exc)
        raise AcpAuthRequired(signed_out, backend=backend) from exc


def _launch_agent(provider: AcpProvider) -> str:
    """The launch copy kiro-cli is asked for in place of *provider*'s agent, or ``""``.

    Only kiro-cli takes an agent name on its command line and in ``set_mode``;
    every other runtime host keeps the agent's own name.
    """
    launch = getattr(provider, "app_launch_agent", "")
    return launch if isinstance(launch, str) and launch and provider.is_kiro_backend else ""


def _choices_file_may_exist(session_key: str | None = None) -> bool:
    """Whether session choices may be on disk, or ``session_key`` keeps the marker of
    a binding whose file is gone; a check that fails counts as yes. Never while the
    developer flag is off: then every session runs here."""
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices
    from kiro_crew.session_environment import choices_path, session_environments_enabled

    if not session_environments_enabled():
        return False
    try:
        choices_path().stat()
    except (FileNotFoundError, NotADirectoryError):
        if not session_key:
            return False
        return SessionEnvironmentChoices(choices_path()).may_be_bound(session_key)
    except OSError:
        return True
    return True


def _keep_abandoned_close(
    provider: AcpProvider, runtime: Any, session_id: str | None, error: object = None
) -> None:
    """After a failed start left a shared runtime (``ChatSharePlacement.abandon``),
    the eviction's own answer decides: a close the host did not confirm stays this
    provider's unconfirmed close, kept for the retry. On a host whose close leaves
    the session's servers running (codex) a close answer proves nothing: the close
    is kept under the runtime's tree until that tree is confirmed dead, as
    ``shutdown_shared`` keeps it. A Bot chat's start that failed with no session
    id because the host's answer was lost (*error*, ``answer_lost``: a frame too
    large, the runtime's death) may have left a session nobody can name: it is
    kept under the runtime's tree. A refusal, from the host or from this side
    before anything was sent, left none."""
    key = provider._owning_session_key()
    if not session_id:
        if key and answer_lost(error) and _bot_chat_with_apps(key):
            note_unconfirmed_teardown(provider, RuntimeTreeGone(runtime), None, session_key=key)
        return
    if runtime_close_leaves_servers(runtime):
        if not teardown_confirmed(runtime, session_id, killed=True):
            note_unconfirmed_teardown(
                provider, RuntimeTreeGone(runtime), session_id, session_key=key
            )
    elif not teardown_confirmed(runtime, session_id, killed=False):
        note_unconfirmed_teardown(provider, runtime, session_id, session_key=key)


def _bot_chat_with_apps(key: str) -> bool:
    from kiro_crew.bot_chat_app_tools import session_has_app_mount

    return session_has_app_mount(key)


async def _end_failed_setup(
    provider: AcpProvider, runtime: AcpRuntime, session_id: str | None, error: BaseException
) -> None:
    """Kill *runtime*, whose session setup ended with *error*, and keep an unconfirmed end.

    The placeholder ``_client`` this start never replaced launched nothing; this runtime
    did, and the app servers its session started may outlive the failure. Unless its whole
    tree is confirmed dead, it is kept as this provider's unconfirmed close with the runtime
    as the retry handle, which the provider's shutdown then reports
    (``_settle_shutdown_confirmation``).
    """
    killed = False
    cancelled = isinstance(error, asyncio.CancelledError)
    try:
        await runtime.kill(
            expected=True,
            reason=f"{'cancelled' if cancelled else 'failed'} session setup cleanup",
        )
        killed = True
    finally:
        if not (killed and teardown_confirmed(runtime, None, killed=True)):
            note_unconfirmed_teardown(
                provider, runtime, session_id, session_key=provider._owning_session_key()
            )


async def _start_kiro_runtime(self: AcpProvider) -> None:
    """Spawn an AcpRuntime + session; time the kiro cold-start split.

    Telemetry wrapper over ``_start_kiro_runtime_impl``: emits the
    ``kirocrew.session.startup.duration`` histogram ``AcpClient.ensure_ready`` emits
    for claude, tagged ``backend=<host id>`` + ``phase=<...>`` (spawn+initialize,
    session/new, set_model). Best-effort: a telemetry failure never affects startup.
    """
    self._starting_runtimes = ()
    t0 = time.monotonic()
    phases: dict[str, float] = {}
    # Capture the session key and backend BEFORE the impl runs: on success it
    # replaces self._client with an AcpSessionProvider whose _session_key starts
    # empty, which would file every successful cold start under channel=unknown.
    meta: dict[str, object] = {
        "session_key": getattr(self._client, "_session_key", None),
        "backend": getattr(self._client, "backend", None),
    }
    outcome = "error"
    try:
        only = tries_once()
        try:
            with last_try(only is True):
                await self._start_kiro_runtime_impl(phases, meta)
        except (KasGovernanceOffError, AcpRuntimeDead):
            note_engines_spent()
            raise
        except KasStartHung as hung:
            note_engines_spent()
            if meta.get("resume_outcome") == "fallback_replay":
                # The claim's provider knows nothing of the replay and would load again.
                hung.new_start_reads_again = False
            # A slow line is no broken agent, but an engine that cannot be ended is one.
            unended = getattr(self, "_kas_shutdown_unconfirmed", False)
            hung.kiro_gave_no_answer = not unended
            if only or unended:
                raise  # the last try, or a hung engine this provider still holds
            logger.info("The engine got no answer from Kiro at its start; starting once more")
            phases.clear()  # the map tells where the start that worked spent its time
            if meta.get("resume_outcome") == "fallback_replay":
                # That try gave the saved conversation up and replays it: loaded now,
                # the model would read it twice.
                self._client._resume_session_id = ""

            def is_last() -> bool:
                """Asked anew while this try runs."""
                waits = claim_waits()
                if waits is not None:  # a claim that waits makes one more
                    return not waits
                # A load that fails turns the try into the replay, and the claim makes none
                # after that.
                return only is None or meta.get("resume_outcome") == "fallback_replay"

            try:
                with last_try(is_last):
                    await self._start_kiro_runtime_impl(phases, meta)
            except Exception as last:
                note_engines_spent()  # whatever this one met
                if isinstance(last, KasStartHung):
                    if claim_waits() is False:  # nobody waits: see first how the ends come out
                        await given_up_ended(of=self)
                    unended = getattr(self, "_kas_shutdown_unconfirmed", False)
                    last.kiro_gave_no_answer = not unended
                if (
                    isinstance(last, (KasStartHung, KasGovernanceOffError))
                    and meta.get("resume_outcome") == "fallback_replay"
                ):
                    last.new_start_reads_again = False
                raise
        outcome = "ready"
        self.start_phases = phases
        # A session was created, so this backend is signed in: its warm pool may fill.
        backend = meta.get("backend")
        if isinstance(backend, str):
            kiro_signin_hold.note_signed_in(backend)
    except AcpAuthRequired:
        outcome = "auth_required"
        raise
    except AcpModelListRefused as exc:
        outcome = exc.startup_outcome
        raise
    except asyncio.CancelledError as exc:
        # Stop, a closed chat or a reset is "cancelled", a caller's expired
        # startup_deadline is "timeout", and a cancel raised while a failure is
        # handled keeps "error".
        outcome = cancel_outcome(exc) or outcome
        raise
    finally:
        # A remote start's stage ends with the start, so a Stop never leaves one stale.
        from kiro_crew.session_environment import clear_start_stage

        key = meta.get("session_key")
        clear_start_stage(key if isinstance(key, str) else None)
        self._emit_kiro_startup_metric(t0, phases, outcome, meta)


def _emit_kiro_startup_metric(
    self: AcpProvider,
    t0: float,
    phases: dict[str, float],
    outcome: str,
    meta: dict[str, object] | None = None,
) -> None:
    """Emit the kiro cold-start histogram (total + per-phase). Best-effort.

    Every point from this path is a cold start: ``_start_kiro_runtime_impl``
    always constructs and spawns a fresh ``AcpRuntime``, and the warm
    fast-path returns before reaching here. The Telemetry aggregator splits
    cold from warm on ``spawned``, so it is emitted unconditionally true.

    ``channel`` records WHICH conversation source paid the cost and
    ``resumed`` which construction path ran (a restore vs
    ``session/new``) — without them a duration cannot be attributed to a
    surface or a path, which is the whole diagnostic question for TTFT.
    """
    try:
        # circular import: config.loader -> ... -> metrics.provider -> config.loader.
        from kiro_crew.metrics.provider import get_recorder

        # The key comes from meta, captured before startup replaced
        # self._client (see _start_kiro_runtime); the live client is only a
        # fallback for callers that emit without seeding meta.
        _meta = meta or {}
        session_key = _meta.get("session_key") or getattr(
            getattr(self, "_client", None), "_session_key", None
        )
        channel = telemetry_channel_of(session_key if isinstance(session_key, str) else None)
        backend = _meta.get("backend")
        base_attrs: dict[str, str | int | bool | float] = {
            # The default host's id is the empty string, so it files as "kiro".
            "backend": backend if isinstance(backend, str) and backend else "kiro",
            "outcome": outcome,
            "spawned": True,
            "channel": channel,
            "resumed": bool(_meta.get("resumed", False)),
        }
        rec = get_recorder()
        total_ms = (time.monotonic() - t0) * 1000.0
        rec.histogram(
            "kirocrew.session.startup.duration",
            total_ms,
            unit="ms",
            attrs={**base_attrs, "phase": "total"},
        )
        for phase, ms in phases.items():
            rec.histogram(
                "kirocrew.session.startup.duration",
                ms,
                unit="ms",
                attrs={**base_attrs, "phase": phase},
            )
        resume_outcome = _meta.get("resume_outcome")
        if resume_outcome:
            rec.counter(
                "kirocrew.session.resume.outcome",
                1,
                attrs={
                    "outcome": str(resume_outcome),
                    "channel": channel,
                },
            )
    except Exception:  # never let telemetry break session startup
        logger.debug("kiro startup metric emit failed", exc_info=True)


def _owning_session_key(self: AcpProvider) -> str:
    """The Kiro Crew session key this provider serves, or ``""``.

    Handed to the runtime's session-creation paths so the session's broker
    stubs carry a token bound to THIS session (see
    ``AcpRuntime._own_stub_session``). Read off the placeholder client the
    same way :meth:`_member_session_key` does; empty for a pooled worker
    spawned before any session claimed it, whose ``rekey()`` names it later.
    """
    skey = getattr(self._client, "_session_key", None)
    return skey if isinstance(skey, str) else ""


def _owning_channel_id(self: AcpProvider) -> str | None:
    """The channel this provider's session belongs to, or ``None``.

    Two readers. The claim frame carries it beside the session key so a
    channel-driven session's forwarded calls keep naming their channel; the
    runtime's session-start paths carry it onto a MIRRORED host's ``mcpServers``
    elements, which is the only channel a codex stdio server has for it --
    codex-rs launches one with ``env_clear()`` plus an allowlist.

    Both readers want ``""`` rather than ``None`` from the runtime's side, so the
    call sites there spell the fallback; this stays ``None`` for the claim frame,
    whose field is omitted rather than sent empty.
    """
    channel = getattr(self._client, "_channel_id", None)
    return channel if isinstance(channel, str) and channel else None


async def _delegate_launch_failure(runtime: AcpRuntime) -> AcpDelegateLaunchFailed | None:
    """Translate a startup death into an actionable delegate-launch error, or None.

    Checked on every startup-death path alongside
    :func:`sandbox_init_failure_for_runtime` and :meth:`saw_not_logged_in`: the
    ``kiro-cli-chat`` delegate failing to launch is deterministic (so the pool
    replacing the worker only reproduces it) and is fixed by repairing the Kiro
    CLI install, not by a retry or a model switch. Raised as
    :class:`AcpDelegateLaunchFailed` -- a non-retryable ``AcpError``, NOT an
    ``AcpProcessDied`` -- so the chat surfaces' process-death respawn arms never
    see it and their terminal error arm shows the install-repair message.
    """
    if not runtime.saw_delegate_launch_failure():
        return None
    return await delegate_launch_failed(runtime.delegate_launch_failure_text())


def _kas_extract_failure(runtime: AcpRuntime) -> AcpKasExtractBroken | None:
    """Translate a start that died on kiro-cli's broken KAS extract, or None.

    KAS runtimes only; any other harness gets ``None`` without a read. Checked beside
    :func:`_delegate_launch_failure` and for the same reason: the
    runtime already moved the directory aside once when its guards allowed
    (``runtime_spawn_entry._spawn_admitted_repairing_kas_extract``), so a death that
    still carries the message reproduces on every respawn. Raised as a
    non-retryable ``AcpError`` naming the directory and the command.
    """
    if getattr(runtime, "acp_backend", "") == ACP_BACKEND_KAS:
        message = runtime.kas_extract_broken_message()
        return AcpKasExtractBroken(message) if message else None
    return None


def _kas_engine_refusal(runtime: AcpRuntime, backend: str) -> AcpKasEngineRefused | None:
    """Translate a KAS startup death that kiro-cli's v3 refusal caused, or None.

    Checked on every startup-death path beside :func:`_delegate_launch_failure`,
    for the same reason: kiro-cli refusing its v3 engine on this host is
    deterministic, so a respawn only reproduces it. The translation records the
    refusal as this host's verdict (:func:`kas_engine_refused`), which moves the
    next session off KAS, and raises a non-retryable error naming it. KAS starts
    only, by a positive test, so the Kiro path compares and stops (H13).
    """
    if backend == ACP_BACKEND_KAS and runtime.saw_kas_engine_refusal():
        return kas_engine_refused()
    return None


def _kas_machine_refusal(
    runtime: AcpRuntime, exc: BaseException, not_logged_in: bool
) -> AcpError | None:
    """A machine-mode start the engine refused, worded as that, or None.

    Under KAS machine mode (``agent_sdk/kas_machine.py``) the engine reads a host
    credential file, so a sign-in refusal is the host's, not Crew's: personal sign-in
    cannot repair it, and the readiness latch must not read it as signed out.
    *not_logged_in* is the runtime's auth latch, as the caller read it.
    """
    # Deferred: a module-level AcpError would be one more binding of the name in the
    # kiro_crew.providers.acp facade family (``_facade_mirror``).
    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.agent_sdk import kas_machine

    if not kas_machine.runs_machine_auth(runtime):
        return None
    text = kas_machine.start_refusal(str(exc), getattr(exc, "code", None))
    if not text and not not_logged_in:
        return None
    return AcpError(
        text or kas_machine.REFUSED_TEXT,
        transient=False,
        user_worded=True,
    )


def _member_session_key(self: AcpProvider) -> str:
    """This session's key when it mounts session control on a dispatch-capable
    backend: a member DM, or a Bot worker that conducts
    (``members.mounts_session_control``). For a worker its thread opened that
    reads the Bot's switch from the cached config load, the source the worker's
    spec reads it from (``mate_worker.is_conducting_worker_execution``), so the
    mount and the spec agree even for a start a save brings at once, ahead of the
    watcher's copy. Blocking for such a worker: every caller runs it off the loop,
    and only on a backend in ``ACP_BACKENDS_MEMBER_DISPATCH``; every other backend's
    caller passes ``""`` without calling it, so the kiro path gains no hop (H13).

    Empty for every other session. One resolution rule for BOTH session
    establishment paths (session/new and session/load) — the mount must
    ride whichever one runs, or a gateway restart silently strips a member
    thread of its dispatch tools mid-conversation.
    """
    # circular import: members sits above the provider layer.
    from kiro_crew.members import mounts_session_control

    skey = getattr(self._client, "_session_key", None)
    if (
        isinstance(skey, str)
        and self._client.backend in ACP_BACKENDS_MEMBER_DISPATCH
        and mounts_session_control(skey)
    ):
        return skey
    return ""


def _harness_session_options(provider: AcpProvider) -> dict[str, Any]:
    """The chat's own choices a per-session harness reads at each session start.

    A per-chat client takes them at construction (``AcpClient`` keeps them on the
    placeholder this start replaces); on the shared runtime they travel with each
    session start instead (``HarnessAdapter.prepare_session``). A harness without
    per-session state reads none of them.
    """
    client = getattr(provider, "_client", None)
    return {
        "permission_mode": getattr(client, "_permission_mode", None),
        "side_read_only": bool(getattr(client, "_side_read_only", False)),
        "include_memory": bool(getattr(client, "_include_memory", True)),
        # This chat's own model, which the session's settings seed names: on a
        # process another session of its tree founded, the runtime's is that one's.
        "model": getattr(client, "_model", None) or "",
        # The app the gate judges this chat's calls under, for its envelope's profile.
        "governance_app": getattr(provider, "owning_app", "") or "",
    }


async def resolve_prejoined_chat_share(provider: AcpProvider) -> bool:
    """Resolve this start's chat-sharing placement ahead of the arm choice.

    For a harness shared only for chats (``ACP_BACKENDS_SHARED_RUNTIME_ONLY_FOR_CHATS``):
    the same placement ``_start_kiro_runtime_impl`` resolves, from the same inputs,
    kept on the provider for that start to use. False keeps the per-chat client.
    """
    from kiro_crew.providers.chat_share import resolve_chat_share

    client = provider._client
    share = await resolve_chat_share(
        provider,
        work_dir=client._work_dir,
        agent=getattr(client, "_agent", None) or "kirocrew",
        sandbox_mode=getattr(client, "_sandbox_mode", "auto"),
        extra_env=getattr(client, "_extra_env", None) or {},
        mcp_gateway_overlay=getattr(client, "_mcp_gateway_overlay", None),
        mcp_gateway_socket=getattr(client, "_mcp_gateway_socket", None),
        configured_model=getattr(client, "_model", "") or "",
        launch_agent=_launch_agent(provider),
        remote_workspace=False,
    )
    if share is None:
        return False
    provider._prejoined_chat_share = share
    return True


async def _load_session_with_retry(
    self: AcpProvider,
    runtime: AcpRuntime,
    session_file: str,
    resume_sid: str,
    work_dir: str | Path | None,
    agent: str | None,
    member_session_key: str = "",
    session_key: str = "",
    channel_id: str = "",
    kas_memory_mode: str | None = None,
    require_replay: bool = False,
    crew_agent: str | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    focus_resume: bool = False,
    phases: dict[str, float] | None = None,
) -> AcpSessionHandle | None:
    """Resume via session/load, retrying past a stale native session lock.

    ``require_replay`` is passed through to ``AcpRuntime.load_session``: the
    caller sets it for KAS, which answers a load of a missing record with a new
    empty one that looks resumed, so only its replayed turns prove history came
    back. A refused load takes the fresh-session-plus-replay path.

    Retrying with backoff past a stale lock resumes LOSSLESSLY (full native
    history). Outcomes:

    * load succeeds            → return the handle (fast path: no sleep).
    * transient lock error     → retry up to ``_RESUME_MAX_ATTEMPTS`` with
      (see _RESUME_TRANSIENT_     backoff; return the handle if it clears.
      LOCK_MARKERS)
    * lock never clears        → return ``None`` (caller falls back to a
                                   fresh session + history replay).
    * any OTHER load error     → return ``None`` immediately (retrying a
                                   genuine failure only wastes time); an
                                   ``AcpResumeNotRestored`` also records
                                   ``resume_sid`` in ``_resume_refused_sid``.
    * runtime dies mid-retry   → return ``None`` (caller's respawn handles it).

    ``phases`` (the start's phase map) gets every attempt's steps from
    ``AcpRuntime.load_session``, summed, and the backoff waits between attempts as
    ``session_load.retry``.
    """

    async def load() -> AcpSessionHandle:
        return await runtime.load_session(
            session_file,
            resume_sid,
            cwd=work_dir,
            agent=agent or None,
            member_session_key=member_session_key,
            session_key=session_key,
            channel_id=channel_id,
            kas_memory_mode=kas_memory_mode,
            require_replay=require_replay,
            crew_agent=crew_agent,
            start_priority=start_priority,
            focus_resume=focus_resume,
            harness_options=_harness_session_options(self),
            phases=phases,
        )

    if runtime.acp_backend in ACP_BACKENDS_MCP_WIRE_REINJECT and take_load_timed_out(resume_sid):
        # An MCP re-inject just ran this load past its whole budget; another try
        # would only delay the fresh session with history replay that follows.
        logger.warning(
            "Session %s: its MCP re-inject load timed out; starting fresh with "
            "Kiro Crew history replay instead of loading it again",
            resume_sid,
        )
        return None
    swept = False
    for attempt in range(_RESUME_MAX_ATTEMPTS):
        try:
            try:
                handle = await load()
            except Exception as exc:
                # A holder that died uncleanly keeps its lock forever, so
                # waiting cannot clear it: remove it and retry once, now.
                if swept or "active in another process" not in str(exc).lower():
                    raise
                swept = True
                if not _unlink_dead_session_lock(resume_sid):
                    raise
                handle = await load()
            if attempt:
                logger.info(
                    "Resume of kiro session %s recovered on attempt %d/%d " "(stale lock released)",
                    resume_sid,
                    attempt + 1,
                    _RESUME_MAX_ATTEMPTS,
                )
            return handle
        except Exception as exc:
            if not _is_transient_resume_lock_error(exc):
                # Genuine load failure — will not clear with time.
                logger.warning(
                    "Failed to resume session %s, starting fresh",
                    resume_sid,
                    exc_info=True,
                )
                if isinstance(exc, AcpResumeNotRestored):
                    self._resume_refused_sid = resume_sid
                elif runtime_fabric_on():
                    from kiro_crew.acp.load_replay_fabric import no_record  # noqa: PLC0415 -- on

                    if no_record(exc, resume_sid):
                        self._resume_refused_sid = resume_sid
                return None
            if not runtime.is_alive():
                logger.warning(
                    "Runtime died while retrying resume of session %s; starting fresh",
                    resume_sid,
                )
                return None
            if attempt + 1 < _RESUME_MAX_ATTEMPTS:
                backoff = _RESUME_BACKOFF_BASE_S * (2**attempt)
                logger.info(
                    "Resume of kiro session %s refused (%s); retry %d/%d in %.1fs",
                    resume_sid,
                    str(exc).strip() or type(exc).__name__,
                    attempt + 1,
                    _RESUME_MAX_ATTEMPTS,
                    backoff,
                )
                retry_t0 = time.monotonic()
                try:
                    await asyncio.sleep(backoff)
                finally:
                    _add_start_phase(phases, "session_load.retry", retry_t0)
    # Exhausted every attempt on a persistent lock. Loud, grep-able marker;
    # the caller migrates to a fresh session with Kiro Crew history replay.
    logger.warning(
        "Resume of kiro session %s failed after %d attempts (native lock "
        "still unavailable — a stale lock from an uncleanly-killed holder, a "
        "lock-file race with a holder still tearing down, or a rare "
        "same-gateway session-key alias miss); migrating to a fresh session "
        "with Kiro Crew history replay",
        resume_sid,
        _RESUME_MAX_ATTEMPTS,
    )
    return None


async def _start_kiro_runtime_impl(
    self: AcpProvider, phases: dict[str, float], meta: dict[str, object]
) -> None:
    """Spawn an AcpRuntime and replace self._client with AcpSessionProvider.

    After this, self._client is an AcpSessionProvider that implements the
    same interface as AcpClient, so all downstream method calls work unchanged.

    ``phases`` is populated in-place with per-step wall-clock (ms) — spawn_init,
    session_load, session_new, set_model, and the steps the runtime adds inside the
    two session phases (``session_new.rpc`` and the like) — for the startup histogram
    in the wrapper.
    """
    # Extract params from the AcpClient that was created in __init__
    # (it was never spawned — just used for config storage)
    work_dir = self._client._work_dir
    agent = getattr(self._client, "_agent", None) or ""
    sandbox_mode = getattr(self._client, "_sandbox_mode", "auto")
    extra_env = getattr(self._client, "_extra_env", None) or {}
    mcp_gateway_overlay = getattr(self._client, "_mcp_gateway_overlay", None)
    mcp_gateway_socket = getattr(self._client, "_mcp_gateway_socket", None)

    # A native resume restores the transcript but not Tool Search's activated
    # schemas, so a tool reported as loaded stays absent. Where
    # ``agent_sdk.tool_search.resume_takes_tool_search_replay`` says so (shared with
    # the resume prefetch), start a fresh session and replay the conversation.
    resume_sid = (
        getattr(self._client, "_resume_session_id", "") if self.memory_mode == "persistent" else ""
    )
    session_key = getattr(self._client, "_session_key", None)
    channel_id = getattr(self._client, "_channel_id", None)
    if resume_sid and resume_takes_tool_search_replay(
        tool_search=self._tool_search,
        backend=self._client.backend,
        channel_id=channel_id,
        session_key=session_key,
    ):
        logger.info(
            "Tool Search is enabled; replacing native session/load for %s "
            "with a fresh session and conversation replay",
            resume_sid,
        )
        self._history_replay_needed = True
        self._defer_replay_sid_promotion = True
        meta["resume_outcome"] = "tool_search_replay"
        resume_sid = ""

    # Preserve the configured model so we can re-apply it once the session
    # is live. AcpClient sends session/set_model in its handshake; the runtime
    # path must do the same or a slot configured with a non-default kiro model
    # would silently run on the agent's default.
    configured_model = getattr(self._client, "_model", "") or ""

    # A restart replaces the process serving this session: the tree that
    # process exposed (read off it, the way parent_work_scratch_dir reads
    # it) is what the replacement joins, so the session's staged work and
    # its children's windows survive the restart. A root's first start has
    # nothing to read and starts its own tree.
    if self._shared_scratch is None:
        previous_tree = getattr(self._client, "work_scratch_dir", None)
        if isinstance(previous_tree, Path):
            self._shared_scratch = previous_tree

    runtime = AcpRuntime(
        work_dir=work_dir,
        agent=agent or "kirocrew",
        sandbox_mode=sandbox_mode,
        extra_env=extra_env,
        mcp_gateway_overlay=mcp_gateway_overlay,
        mcp_gateway_socket=mcp_gateway_socket,
        acp_backend=self._client.backend,
        crew_agent=self._crew_agent,
        tool_search=self._tool_search_settings(),
        member_context=self.member_context,
        memory_mode=self.memory_mode,
        # A dedicated subagent's inherited work directory (agent_scratch):
        # this runtime, not the placeholder client, is the process the
        # subagent runs in, so the second window has to be mounted HERE.
        shared_scratch=self._shared_scratch,
        launch_agent=_launch_agent(self),
        harness_pin=self._harness_pin,
        # The session this provider serves and the app it runs under, read for
        # the profiles its KAS projection meets.
        governance_scope=(self._owning_session_key(), getattr(self, "owning_app", "") or ""),
        founder_session_key=self._owning_session_key(),
        founder_hosts_other_sessions=self.hosts_other_sessions,
        background_qos=self.background_qos,
    )
    # One priority for both start queues this path enters, set by the session
    # layer for this start (rule: ``kiro_crew.start_priority``).
    start_priority = self.start_priority
    # Persisted choices, including inherited subagent choices, outlive configuration.
    from kiro_crew.coder.session_launch import prepare_for_session
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session_environment import report_start_stage, session_environments_enabled

    config = live.snapshot()
    if config is None:
        config = await asyncio.to_thread(KiroCrewConfig.load)
    section = config.session_environments
    # Who governance judges: a crew member runs on a template, and its own name
    # is what a task profile binds to; a template-only session is its template.
    governed_agent = self._crew_agent or agent or "kirocrew"
    remote = (
        await prepare_for_session(
            session_key,
            before_compute=runtime.check_remote_workspace_supported,
        )
        if session_environments_enabled()
        and (
            bool(
                section.coder_url
                or section.profiles
                or getattr(section, "sprites_profiles", None)
                or getattr(section, "boxd_profiles", None)
            )
            or await asyncio.to_thread(_choices_file_may_exist, session_key)
        )
        else None
    )

    async def attach_remote_workspace(target: AcpRuntime) -> None:
        from kiro_crew.connected_computers.launch import ConnectedComputerLaunch

        if remote is not None and isinstance(remote.launch, ConnectedComputerLaunch):
            try:
                await attach_workspace(target)
            except BaseException:
                # Attachment precedes the runtime's close callback and end-watcher.
                # Release partial workspace/MCP relays even when start is cancelled.
                await remote.launch.close_relay()
                raise
        else:
            await attach_workspace(target)

    async def attach_workspace(target: AcpRuntime) -> None:
        # A fresh guest worker per runtime: the bridge spends its one-use secret.
        assert remote is not None
        target.check_remote_workspace_supported()
        report_start_stage(session_key, "connecting")
        server = await remote.launch.workspace_server(remote.workdir)
        relay = remote.launch.relay
        workspace: dict[str, Any] = {
            "server": server,
            "workdir": remote.workdir,
            "write_token": relay.write_token,
            # Awaited by the runtime's kill, so a reset returns only once the
            # guest workers (and any command they ran) have stopped; the
            # end-watcher below still covers a runtime that dies on its own.
            "close": functools.partial(remote.launch.close_relay, relay),
        }
        from kiro_crew.connected_computers.launch import ConnectedComputerLaunch

        if isinstance(remote.launch, ConnectedComputerLaunch):
            # The user's own computer: its exposed local MCP servers, its own
            # wording, and a close that ends the relays THIS runtime attached,
            # never ones a later respawn attaches to the same launch.
            from kiro_crew.connected_computers.provider import notice_for

            workspace["extra_servers"] = await remote.launch.local_mcp_servers()
            workspace["notice"] = notice_for(remote.profile_name, remote.workdir)
            workspace["close"] = functools.partial(
                remote.launch.close_relays, remote.launch.own_relays()
            )
        target.set_remote_workspace(workspace)
        # GitHub git from the workspace goes through this gateway, which holds
        # the credential (remote_session/git_gateway.py). In the background:
        # it never delays the start, and a failure only costs git access.
        begin_git_proxy = getattr(remote.launch, "begin_git_proxy", None)
        if callable(begin_git_proxy) and session_key:
            begin_git_proxy(
                session_key, agent=governed_agent, app=getattr(self, "owning_app", "") or ""
            )
        report_start_stage(session_key, "starting_agent")

    from kiro_crew.session_environment import (
        forget_remote_workspace,
        remember_remote_workspace,
    )

    if remote is not None:
        await attach_remote_workspace(runtime)
        # Per-message context names the guest directory, not the gateway project.
        remember_remote_workspace(session_key, remote.profile_name, remote.workdir, owner=runtime)
        if remote.created and getattr(self._client, "_resume_session_id", None):
            # A conversation that already ran got a new, empty workspace.
            from kiro_crew.session_environment import mark_workspace_recreated

            mark_workspace_recreated(session_key)
    else:
        forget_remote_workspace(session_key)
    session_cwd: str | Path = work_dir

    async def _spawn_checked(runtime: AcpRuntime) -> None:
        # The parameter is named ``runtime`` on purpose: the startup-site count in
        # test_acp_delegate_launch_classification reads ``...(runtime)`` here.
        try:
            await runtime.spawn(
                start_priority=start_priority,
                on_gate_queued=self._on_gate_queued,
                on_gate_acquired=self._on_gate_acquired,
            )
        except AcpRuntimeError as exc:
            # An OS sandbox that refused to build this child is checked FIRST and
            # on all three of this module's startup paths: it is the narrower
            # fact, it is deterministic (so the pool replacing the worker only
            # reproduces it), and a child the sandbox would not start never got
            # far enough to report a credential problem. The verdict comes from
            # the shared translation so these paths cannot disagree with the
            # per-turn one in session_provider.
            sandbox_failure = await sandbox_init_failure_for_runtime(runtime)
            if sandbox_failure is not None:
                raise sandbox_failure from exc
            # A ``kiro-cli-chat`` delegate that would not launch is checked next,
            # for the same reason and on all three paths: deterministic, fixed by
            # repairing the install rather than a retry, so it must not fall
            # through to the generic process-death card the ladder reproduces.
            delegate_failure = await _delegate_launch_failure(runtime)
            if delegate_failure is not None:
                raise delegate_failure from exc
            kas_extract_failure = _kas_extract_failure(runtime)
            if kas_extract_failure is not None:
                raise kas_extract_failure from exc
            # kiro-cli refusing its v3 engine on this host is the same kind of fact,
            # and on all three paths too: recorded as the host's verdict so the next
            # start leaves KAS, and shown as itself rather than as a process death.
            kas_refusal = _kas_engine_refusal(runtime, self._client.backend)
            if kas_refusal is not None:
                raise kas_refusal from exc
            not_logged_in = runtime.saw_not_logged_in()
            machine_refusal = _kas_machine_refusal(runtime, exc, not_logged_in)
            if machine_refusal is not None:
                raise machine_refusal from exc
            # kiro-cli can exit during initialize when not authenticated —
            # surface an actionable login prompt (parity with AcpClient) rather
            # than a generic runtime-death error.
            if not_logged_in:
                # ``self._client`` is still the placeholder AcpClient at this
                # point, and it carries the backend this runtime was spawned for
                # (it is the value passed as ``acp_backend`` above) — so the
                # sign-in advice names the harness that actually failed to
                # authenticate rather than assuming kiro-cli.
                signed_out = host_auth.signed_out_message(
                    self._client.backend, route=runtime.kas_spawn_route
                )
                # One synchronous table read, so the kiro path compares and stops (H13).
                if self._client.backend in ADAPTER_EXPOSED_CREDENTIAL_LEAVES:
                    signed_out = _with_credential_mask_note(runtime, signed_out, exc)
                raise AcpAuthRequired(signed_out, backend=self._client.backend) from exc
            if self._client.backend in ADAPTER_EXPOSED_CREDENTIAL_LEAVES:
                _raise_if_answered_signed_out(runtime, self._client.backend, exc)
                _name_credential_mask(runtime, exc)
            raise

    # Chat runtime sharing (the ``chat_runtime_sharing`` feature preview, off by
    # default): ``None`` means this start spawns its own process as before. A harness
    # shared only for chats had its placement resolved before this arm was chosen.
    from kiro_crew.providers.chat_share import ChatSharePlacement, resolve_chat_share

    # Only a placement this provider's arm choice resolved is taken.
    prejoined = self._prejoined_chat_share
    share = prejoined if isinstance(prejoined, ChatSharePlacement) else None
    if runtime_fabric_on():
        from kiro_crew.providers import chat_share_fabric

        share = chat_share_fabric.prejoined_placement(prejoined)
    self._prejoined_chat_share = None
    if share is None:
        share = await resolve_chat_share(
            self,
            work_dir=work_dir,
            agent=agent or "kirocrew",
            sandbox_mode=sandbox_mode,
            extra_env=extra_env,
            mcp_gateway_overlay=mcp_gateway_overlay,
            mcp_gateway_socket=mcp_gateway_socket,
            configured_model=configured_model,
            launch_agent=_launch_agent(self),
            remote_workspace=remote is not None,
        )
    if share is None and self._client.backend in ACP_BACKENDS_SHARED_RUNTIME_ONLY_FOR_CHATS:
        # Never a process of its own on this arm: that is the per-chat client's.
        raise AcpRuntimeError(
            f"the {self._client.backend!r} chat lost its shared placement before it "
            "started; start it again"
        )
    if share is None and runtime_fabric_on():
        chat_share_fabric.carry_refusal(self, runtime)

    async def _found_shared_runtime() -> AcpRuntime:
        """The registry's miss path for a shared placement: one fresh process."""
        assert share is not None
        fresh = AcpRuntime(
            work_dir=work_dir,
            agent=agent or "kirocrew",
            sandbox_mode=sandbox_mode,
            extra_env=extra_env,
            mcp_gateway_overlay=mcp_gateway_overlay,
            mcp_gateway_socket=mcp_gateway_socket,
            acp_backend=self._client.backend,
            crew_agent=self._crew_agent,
            tool_search=self._tool_search_settings(),
            member_context=self.member_context,
            memory_mode=self.memory_mode,
            shared_scratch=self._shared_scratch,
            launch_agent=_launch_agent(self),
            harness_pin=self._harness_pin,
            # The consent frozen at placement and keyed on, so the process
            # forwards what its key promised; None (resolve at spawn) once the
            # key was made unique and nothing can match it.
            forward_ssh_auth_sock=share.spawn_forward_ssh(),
            # The agent.env snapshot the key holds, so the founding launch and
            # handshake apply the values a joiner's key was matched on.
            agent_env=share.spawn_agent_env(),
            kas_telemetry=share.spawn_kas_telemetry(),
            codex_external_sandbox=share.spawn_codex_external_sandbox(),
            # The founding session's own scope, as the unshared start passes it. Per
            # session: a joiner's key never matches it, so a joiner gets no app.
            governance_scope=(self._owning_session_key(), getattr(self, "owning_app", "") or ""),
            founder_session_key=self._owning_session_key(),
            founder_hosts_other_sessions=self.hosts_other_sessions,
        )
        await _spawn_checked(fresh)
        return fresh

    # Only an engine this start alone uses, on this machine, is ended when it hangs.
    own_process = share is None and remote is None
    admitted = asyncio.Event()

    def _on_admitted(*queued: Any) -> None:
        admitted.set()
        if self._on_gate_acquired is not None:
            self._on_gate_acquired(*queued)

    _t_spawn = time.monotonic()
    try:
        if share is not None:
            # A resumed chat's recorded tree is held before the placement and
            # kept on disk when the process it joins does not mount it.
            runtime = await share.place(_found_shared_runtime, self._shared_scratch)
            meta["chat_runtime_shared"] = True
            meta["chat_runtime_joined"] = share.joined
            meta["chat_runtime_leases"] = share.leases_on_runtime
        else:
            self._starting_runtimes += (runtime,)
            await _spawn_checked(runtime)
    finally:
        # subprocess launch + ACP `initialize` handshake
        phases["spawn_init"] = (time.monotonic() - _t_spawn) * 1000.0
        turn_timing.phase("spawn_init", phases["spawn_init"])
        if remote is not None:
            # Closed once this runtime ends (at once if the spawn failed); its
            # placement entry goes with it, so the bounded table holds live ones.
            remote.launch.close_relay_when_ended(
                runtime.is_alive,
                functools.partial(forget_remote_workspace, session_key, owner=runtime),
            )

    # Until the AcpSessionProvider is assigned to self._client, NOTHING owns the
    # spawned process, so every failure below kills the runtime before re-raising
    # (BaseException, so cancellation cleans up too).
    try:
        # Resume via session/load when a prior transcript exists, otherwise a
        # fresh session/new. Resume issues session/load DIRECTLY (no
        # session/new first) so it fully mirrors AcpClient and avoids the
        # double-context 'refusal' failure mode.
        # session/new is where kiro loads the full MCP toolset + system prompt
        # (the dominant cold-start cost) — time it as its own phase. The
        # resume attempt is timed separately as ``session_load``: the two are
        # different protocol calls with different costs, and folding them into
        # one phase hid the resume cost that dominates a rebuilt session.
        handle = None
        resumed = False
        if resume_sid:
            if self.is_kas_backend or self._client.backend in (ACP_BACKENDS_HARNESS_OWNED_SESSIONS):
                # Nothing local to stat. KAS locates the transcript itself
                # from sessionId, and in remote-session mode there are no
                # local files at all; a member of
                # ``ACP_BACKENDS_HARNESS_OWNED_SESSIONS`` keeps its own
                # session records and resolves a resume from the id alone.
                # Attempt the load and let failure fall through to a fresh
                # session/new with history replay.
                #
                # Pre-checking the kiro transcript for those hosts makes
                # ``should_load`` permanently False — the file is never
                # written for them — so every reopen would silently start a
                # fresh session and drop the conversation. ``AcpClient``
                # reads the same set for the same reason (client_start.py's
                # ``file_ok`` branch). KAS is named separately because it is
                # NOT a member: adding it would change that client path too.
                session_file = None
                should_load = True
            else:
                session_file = kiro_sessions_dir() / f"{resume_sid}.json"
                should_load = await asyncio.to_thread(session_file.exists)
            if should_load:
                # An engine given up a moment ago was to load the same conversation.
                await given_up_ended(resume_sid)
                if getattr(self, "_kas_shutdown_unconfirmed", False):
                    raise KasStartHung(
                        "This chat could not start: the engine that was to load it got no answer "
                        "from Kiro, and it has not ended yet. Try again in a moment."
                    )
                # F2 load-recovery: retry past a stale "active in another
                # process" lock (Phase 1); on persistent failure fall through
                # to a fresh session/new below WITH Kiro Crew history replay
                # (Phase 2, self._history_replay_needed). This self-heals
                # regardless of WHY the resume failed (SIGKILL'd holder,
                # crash, OOM, drain timeout) — it never depends on the dead
                # holder cooperating.
                _t_load = time.monotonic()
                try:
                    # Off the loop where a key can exist; every other host stops at the
                    # membership read, as on create (H13).
                    member_key = (
                        await asyncio.to_thread(self._member_session_key)
                        if self._client.backend in ACP_BACKENDS_MEMBER_DISPATCH
                        else ""
                    )
                    load = self._load_session_with_retry(
                        runtime,
                        str(session_file) if session_file else "",
                        resume_sid,
                        session_cwd,
                        agent,
                        member_session_key=member_key,
                        session_key=self._owning_session_key(),
                        channel_id=self._owning_channel_id() or "",
                        kas_memory_mode=self.kas_memory_mode,
                        require_replay=self.is_kas_backend,
                        crew_agent=self._crew_agent,
                        start_priority=start_priority,
                        focus_resume=self.focus_resume,
                        phases=phases,
                    )
                    handle = await unless_hung(runtime, load, when=own_process)
                    if runtime_fabric_on() and share is not None:
                        for _ in range(chat_share_fabric.LOAD_ENGINES - 1):
                            if handle is not None or runtime.is_alive():
                                break
                            runtime = await chat_share_fabric.next_engine(
                                self, share, runtime, _found_shared_runtime
                            )
                            meta["chat_runtime_recovered"] = True
                            meta["chat_runtime_joined"] = share.joined
                            handle = await self._load_session_with_retry(
                                runtime,
                                str(session_file) if session_file else "",
                                resume_sid,
                                session_cwd,
                                agent,
                                member_session_key=member_key,
                                session_key=self._owning_session_key(),
                                channel_id=self._owning_channel_id() or "",
                                kas_memory_mode=self.kas_memory_mode,
                                require_replay=self.is_kas_backend,
                                crew_agent=self._crew_agent,
                                start_priority=start_priority,
                                focus_resume=self.focus_resume,
                                phases=phases,
                            )
                finally:
                    phases["session_load"] = (time.monotonic() - _t_load) * 1000.0
                    turn_timing.phase("session_load", phases["session_load"])
                resumed = handle is not None
                meta["resume_outcome"] = "loaded" if resumed else "fallback_replay"
                if handle is None:
                    self._history_replay_needed = True
            else:
                logger.info("Session file missing for %s, skipping load", resume_sid)
                meta["resume_outcome"] = "no_session_file"
        meta["resumed"] = resumed

        _t_sess = time.monotonic()
        # The configured pin's write when it went out during the MCP start wait.
        _early_pin = EarlyPinSlot()

        if handle is None:
            self.kas_memory_mode = self.kas_memory_new_mode
            # ── Fix B: respawn if runtime died during resume attempt ──
            # The orphan sweep may have killed the runtime's PID during the
            # session/load window (race condition). Calling create_session on
            # a dead runtime raises AcpRuntimeDead which bubbles to the user.
            # Instead, detect the dead runtime and transparently respawn.
            if not runtime.is_alive():
                logger.warning(
                    "runtime died during resume; respawning for fresh start " "(PID was %s)",
                    runtime.pid,
                )
                try:
                    # Reap of an already-dead runtime: _mark_dead refuses
                    # the expected-downgrade when the child exited on its
                    # own, so this only labels the genuinely-deliberate case.
                    await runtime.kill(expected=True, reason="reap before resume respawn")
                except Exception:
                    # The runtime is dead; the respawn below runs whether or not this reap worked.
                    pass
            if not runtime.is_alive() and share is not None:
                # A shared placement: the dead runtime's tree is what the
                # replacement joins, and the replacement is placed (and
                # confirmed) through the same registry as the cold start.
                self._shared_scratch = self._shared_scratch or runtime.work_scratch_dir
                runtime = await share.replace_dead(_found_shared_runtime, self._shared_scratch)
                meta["chat_runtime_recovered"] = True
                meta["chat_runtime_joined"] = share.joined
            elif not runtime.is_alive():
                runtime = AcpRuntime(
                    work_dir=work_dir,
                    agent=agent or "kirocrew",
                    sandbox_mode=sandbox_mode,
                    extra_env=extra_env,
                    mcp_gateway_overlay=mcp_gateway_overlay,
                    mcp_gateway_socket=mcp_gateway_socket,
                    acp_backend=self._client.backend,
                    crew_agent=self._crew_agent,
                    # Same wire settings as the first spawn: on a host that
                    # takes Tool Search at initialize, a respawn without them
                    # would run the replayed session with it silently off.
                    tool_search=self._tool_search_settings(),
                    member_context=self.member_context,
                    memory_mode=self.memory_mode,
                    # The dead runtime's tree, for the same reason a restart
                    # joins it (above): its sessions' work is there.
                    shared_scratch=self._shared_scratch or runtime.work_scratch_dir,
                    launch_agent=_launch_agent(self),
                    harness_pin=self._harness_pin,
                    governance_scope=(
                        self._owning_session_key(),
                        getattr(self, "owning_app", "") or "",
                    ),
                    founder_session_key=self._owning_session_key(),
                    founder_hosts_other_sessions=self.hosts_other_sessions,
                    background_qos=self.background_qos,
                )
                if runtime_fabric_on():
                    chat_share_fabric.carry_refusal(self, runtime)
                if remote is not None:
                    await attach_remote_workspace(runtime)
                    remember_remote_workspace(
                        session_key, remote.profile_name, remote.workdir, owner=runtime
                    )
                self._starting_runtimes += (runtime,)
                try:
                    await runtime.spawn(
                        start_priority=start_priority,
                        on_gate_queued=self._on_gate_queued,
                        on_gate_acquired=self._on_gate_acquired,
                    )
                except AcpRuntimeError as exc:
                    sandbox_failure = await sandbox_init_failure_for_runtime(runtime)
                    if sandbox_failure is not None:
                        raise sandbox_failure from exc
                    delegate_failure = await _delegate_launch_failure(runtime)
                    if delegate_failure is not None:
                        raise delegate_failure from exc
                    kas_extract_failure = _kas_extract_failure(runtime)
                    if kas_extract_failure is not None:
                        raise kas_extract_failure from exc
                    kas_refusal = _kas_engine_refusal(runtime, self._client.backend)
                    if kas_refusal is not None:
                        raise kas_refusal from exc
                    not_logged_in = runtime.saw_not_logged_in()
                    machine_refusal = _kas_machine_refusal(runtime, exc, not_logged_in)
                    if machine_refusal is not None:
                        raise machine_refusal from exc
                    if not_logged_in:
                        signed_out = host_auth.signed_out_message(
                            self._client.backend, route=runtime.kas_spawn_route
                        )
                        if self._client.backend in ADAPTER_EXPOSED_CREDENTIAL_LEAVES:
                            signed_out = _with_credential_mask_note(runtime, signed_out, exc)
                        raise AcpAuthRequired(signed_out, backend=self._client.backend) from exc
                    if self._client.backend in ADAPTER_EXPOSED_CREDENTIAL_LEAVES:
                        _raise_if_answered_signed_out(runtime, self._client.backend, exc)
                        _name_credential_mask(runtime, exc)
                    raise
                finally:
                    if remote is not None:
                        remote.launch.close_relay_when_ended(
                            runtime.is_alive,
                            functools.partial(forget_remote_workspace, session_key, owner=runtime),
                        )
            try:
                # Read off the loop only on a backend that can mount session control (a
                # Bot worker's answer reads its Bot's record); every other host reaches
                # the membership read and stops, with no thread hop (H13).
                member_key = (
                    await asyncio.to_thread(self._member_session_key)
                    if self._client.backend in ACP_BACKENDS_MEMBER_DISPATCH
                    else ""
                )
                create = runtime.create_session(
                    cwd=session_cwd,
                    agent=agent or None,
                    harness_options=_harness_session_options(self),
                    member_session_key=member_key,
                    # Per session: on a shared chat runtime the process's own
                    # crew identity is the founder's, not this chat's.
                    crew_agent=self._crew_agent,
                    # Per session for the same reason: the member projection
                    # follows this chat, not the process's founder.
                    member_context=self.member_context,
                    memory_mode=self.memory_mode,
                    kas_memory_mode=self.kas_memory_mode,
                    session_key=self._owning_session_key(),
                    channel_id=self._owning_channel_id() or "",
                    on_gate_acquired=_on_admitted,
                    on_gate_queued=self._on_gate_queued,
                    start_priority=start_priority,
                    # A KAS pin goes out as soon as the mode is set, so the engine
                    # answers it during the MCP start wait (``kas_start_pin``).
                    on_mode_set=(
                        functools.partial(start_pin_early, self, configured_model, _early_pin)
                        if self._client.backend == ACP_BACKEND_KAS
                        else None
                    ),
                    phases=phases,
                )
                created = await unless_hung(runtime, create, when=own_process, admitted=admitted)
                handle = created
            except KasStartHung:
                raise
            except AcpRuntimeError as exc:
                sandbox_failure = await sandbox_init_failure_for_runtime(runtime)
                if sandbox_failure is not None:
                    raise sandbox_failure from exc
                delegate_failure = await _delegate_launch_failure(runtime)
                if delegate_failure is not None:
                    raise delegate_failure from exc
                kas_extract_failure = _kas_extract_failure(runtime)
                if kas_extract_failure is not None:
                    raise kas_extract_failure from exc
                kas_refusal = _kas_engine_refusal(runtime, self._client.backend)
                if kas_refusal is not None:
                    raise kas_refusal from exc
                not_logged_in = runtime.saw_not_logged_in()
                machine_refusal = _kas_machine_refusal(runtime, exc, not_logged_in)
                if machine_refusal is not None:
                    raise machine_refusal from exc
                if not_logged_in:
                    signed_out = host_auth.signed_out_message(
                        self._client.backend, route=runtime.kas_spawn_route
                    )
                    if self._client.backend in ADAPTER_EXPOSED_CREDENTIAL_LEAVES:
                        signed_out = _with_credential_mask_note(runtime, signed_out, exc)
                    raise AcpAuthRequired(signed_out, backend=self._client.backend) from exc
                if self._client.backend in ADAPTER_EXPOSED_CREDENTIAL_LEAVES:
                    _raise_if_answered_signed_out(runtime, self._client.backend, exc)
                    _name_credential_mask(runtime, exc)
                raise
            finally:
                if handle is None:
                    await drop_early_pin(_early_pin)
                # In a finally, mirroring session_load: a start that BLEW its
                # budget is the one whose duration matters most, and recording
                # it only after the try left startup telemetry with no row for
                # any failed start. Guarded by the enclosing ``handle is None``,
                # so a successful resume never reports a near-zero session_new
                # that would understate the phase's real distribution.
                phases["session_new"] = (time.monotonic() - _t_sess) * 1000.0
                turn_timing.phase("session_new", phases["session_new"])
        _sent_early, _early_pin_ms = await finish_early_pin(_early_pin)

        # kiro-cli starts an unpinned chat on its cli.json chat.defaultModel,
        # which KAS never reads, so Crew applies it here as an INHERITED model:
        # the session serves it, but stays unpinned (see set_model's inherit).
        # Read off the loop. A model that does not land is named once, in the
        # session-start notice, so the user can pick it.
        _default_model_notice = ""
        if self._client.backend == ACP_BACKEND_KAS and configured_model in ("", DEFAULT_MODEL):
            _cli_default = await asyncio.to_thread(kiro_cli_default_model, session_cwd)
            if _cli_default:
                try:
                    await handle.set_model(_cli_default, inherit=True)
                except Exception:
                    logger.warning(
                        "Failed to apply kiro-cli's chat.defaultModel %s to the KAS session",
                        _cli_default,
                        exc_info=True,
                    )
                if not handle.inherited_model:
                    _default_model_notice = default_model_notice(_cli_default)
        # Apply the configured model override: the one function a sub-agent's
        # session on its parent's runtime also goes through.
        # DEFAULT_MODEL ("auto") means "let kiro-cli pick per agent config".
        # A pin sent during the MCP start wait is awaited instead, and its phase
        # is only the wait it added after that.
        _set_model_ms = (
            _early_pin_ms
            if _sent_early
            else await apply_configured_model(
                handle, configured_model, backend=self._client.backend
            )
        )
        if _set_model_ms is not None:
            phases["set_model"] = _set_model_ms
            turn_timing.phase("set_model", _set_model_ms)

        # A live reload re-sends exactly the policy this SID stated.
        self.kas_memory_mode = handle.kas_memory_mode
        if share is not None and runtime_fabric_on():
            chat_share_fabric.mark_started(share, handle)
        # Replace the placeholder AcpClient with the real AcpSessionProvider
        provider = AcpSessionProvider(
            handle,
            runtime,
            owns_runtime=True,
            # A shared placement's lease, taken at the acquisition, so the
            # provider's own release is the one release implementation; and the
            # flag that selects its shared teardown arm and chat turn gate.
            # None / False with the preview off: the lease is then taken at
            # registration, as before.
            runtime_lease=share.lease if share is not None else None,
            shared_runtime=share is not None,
            # This path is the COLD start, which never rekeys — so the
            # correlation keys have to arrive here or the per-turn re-claim
            # pushes a keyless claim gatewayd throws away.
            session_key=self._owning_session_key(),
            channel_id=self._owning_channel_id(),
            # The values this session's cold create_session ran with, so a fresh
            # conversation (Edit & Resend) on a shared process keeps them rather
            # than the founder's.
            agent=agent or "",
            crew_agent=self._crew_agent,
            member_context=self.member_context,
            kas_memory_mode=self.kas_memory_mode,
        )
        provider.kas_default_model_notice = _default_model_notice
        # The chat's own choices, for the session starts this provider makes later
        # (a fresh conversation, a projection re-send) on a host that reads them.
        provider._harness_options = _harness_session_options(self)
        provider.memory_mode = self.memory_mode
        if resumed:
            provider.resumed = True
        # Re-apply the consumer's fidelity opt-in: it was set on THIS
        # provider (possibly landing on the placeholder client, now
        # discarded) before startup — without this, the dashboard's
        # opt-in never reaches the handle and its child permission
        # requests are fail-closed instead of shown as a card.
        if self._child_fidelity_aware:
            provider.child_fidelity_aware = True
        # The elicitation opt-in travels the same way, for the same reason.
        if self._accepts_elicitation:
            provider.accepts_elicitation = True
        # So does the keepalive route's mark: without it the fresh handle would
        # not time this session's calls on Kiro Crew's own servers.
        if getattr(self, "_keepalive_routed", False) is True:
            provider.mark_keepalive_routed()
        self._client = provider  # type: ignore[assignment]
        # The tree this session ACTUALLY has, read off the live process:
        # the runtime drops an inherited window that was swept and falls
        # back to its own directory, so the value handed in at
        # construction can name a directory that is gone. A restart that
        # re-sent it would drop it again and start a third tree, losing
        # what this runtime staged; recording the live answer makes the
        # next spawn join THIS directory instead.
        live_tree = runtime.work_scratch_dir
        if isinstance(live_tree, Path):
            self._shared_scratch = live_tree
    except BaseException as setup_exc:
        # No provider owns the runtime yet — kill it so a failed session
        # setup doesn't leak an orphaned kiro-cli process. Best-effort:
        # the cleanup kill must not mask the original exception.
        if isinstance(setup_exc, Exception):
            # Named here, before the cleanup, because the kill's own lines
            # (its attribution, and on Windows a tree still draining) are
            # otherwise the only trace a repeating setup failure leaves at
            # the gateway's WARNING level. A cancellation is not a failure.
            # The text can be backend-authored (an RPC error frame), so it is
            # redacted and folded to one printable, bounded line: a newline or
            # an escape sequence in it must not forge or recolor a log line.
            if not runtime_fabric_on() or share is None or share.lease is None:
                logger.warning(
                    "Kiro session setup failed on runtime PID %s (%s: %s); killing the runtime",
                    runtime.pid,
                    type(setup_exc).__name__,
                    sanitize_sink_text(str(setup_exc), _SETUP_FAILURE_LOG_CAP),
                )
        try:
            if share is not None and share.lease is not None:
                # A SHARED runtime is left, not killed: co-tenants may be
                # mid-turn on it. The session is evicted (keeping its record),
                # the lease released, and the runtime killed only when this
                # start held its last lease.
                if not runtime_fabric_on():
                    await share.abandon(runtime, getattr(handle, "session_id", None))
                else:
                    await chat_share_fabric.abandon_start(share, runtime, handle, setup_exc)
                _keep_abandoned_close(self, runtime, getattr(handle, "session_id", None), setup_exc)
            else:
                end = functools.partial(
                    _end_failed_setup, self, runtime, getattr(handle, "session_id", None), setup_exc
                )
                beside = (
                    own_process
                    and isinstance(setup_exc, (KasStartHung, KasGovernanceOffError))
                    and setup_exc.new_start_reads_again
                )
                try:
                    # The record of a Bot chat's app servers names one start at a time.
                    beside = beside and not _bot_chat_with_apps(self._owning_session_key())
                except RuntimeError:  # a mount on another thread changed the record meanwhile
                    beside = False
                if beside:
                    end_given_up(runtime, end, resumes=resume_sid, of=self)
                else:
                    await end()
        except Exception:
            logger.debug(
                "Cleanup kill of runtime after failed session setup failed",
                exc_info=True,
            )
        raise
    logger.info(
        "Kiro provider started via AcpRuntime (PID %s, session %s, resumed=%s)",
        runtime.pid,
        handle.session_id,
        resumed,
    )


async def _note_zero_tool_servers(self: AcpProvider) -> None:
    """Warn when a started MCP server gave this session no tools.

    On kiro-cli, two servers that publish the same tool name collide: one
    server's tools reach the model and the other's whole set is dropped,
    with no frame saying so. Both servers still report ``running``, so the
    only trace is a server with no tool in the session's ``/tools`` list.
    This reads ``/mcp`` and ``/tools`` once, records any such server on the
    session's MCP report (the dashboard MCP panel and run summaries read
    it), and logs a warning. Naming the clash is all it does: which server
    wins is the backend's tool table, not Crew's.

    MCP Tool Search deferral, on by default, also leaves a running server
    absent from ``/tools``. :func:`servers_exposing_no_tools` tells the two
    apart from the ``/tools`` result itself -- the loader tool is present
    exactly when the session defers -- so a deferred server is not mistaken
    for a clash victim; without that this would warn for nearly every server
    on a default install.

    ``/tools`` is only read when at least two servers are running, since a
    clash needs two. Bounded, and never fails the start: on any error the
    session simply has no warning.
    """
    client = self._client
    if not hasattr(client, "command_result"):
        return
    try:

        async def _read() -> tuple[str, ...]:
            mcp = await client.command_result("/mcp")
            data = mcp.get("data") if isinstance(mcp, dict) else None
            servers = data.get("servers") if isinstance(data, dict) else None
            running = [
                row
                for row in (servers if isinstance(servers, list) else [])
                if isinstance(row, dict) and row.get("status") == "running"
            ]
            if len(running) < 2:
                return ()
            tools = await client.command_result("/tools")
            spec = await asyncio.to_thread(
                agent_spec_snapshot, client._agent, work_dir=self.cwd or None
            )
            return servers_exposing_no_tools(mcp, tools, spec)

        names = await asyncio.wait_for(_read(), timeout=_ZERO_TOOL_CHECK_TIMEOUT_SECS)
    except Exception:
        logger.debug("MCP zero-tool check skipped", exc_info=True)
        return
    report = self.mcp_session_report()
    if not isinstance(report, McpSessionReport):
        return
    report.record_no_tools(names)
    if report.no_tools:
        logger.warning(
            "ACP: MCP server(s) started but gave this session no tools; a tool "
            "name likely clashes with another server's and the backend kept only "
            "one: %s%s",
            ", ".join(report.no_tools),
            f" (+{report.no_tools_omitted} not listed)" if report.no_tools_omitted else "",
        )
