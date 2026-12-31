"""Claude requested-mode adapters for existing ``AcpClient`` seams.

The shared session start, frame reader, model switch and readiness path stay unchanged.
``ClaudeAcpClient`` binds these wrappers over their existing seams to apply a requested
``auto`` after the startup model, keep the start drain's idle window, follow mode reports,
move a requested-``auto`` session out of an approving mode before a live model switch
(any other session is switched in the mode it is in, as on main), restore a start-drain
report before the first prompt, stop a settled session that reports a mode it may not
hold before its reader can dispatch an agent-started turn, restore asking mode before
a prompt, and start again in the ``--settings`` flag when Claude Code refuses settings
over stdin. Three of them also keep the session's name
(:mod:`kiro_crew.acp.client_claude_session_name`).

Each function here whose first parameter is ``self`` is a ``ClaudeAcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_claude_confirmed_mode``, ``_claude_mode_restore_due``,
``_claude_mode_settling``, ``_claude_mode_watched``, ``_claude_move_stop_process``,
``_claude_move_stop_task``, ``_claude_names_new_session``, ``_claude_policy_deny_due``,
``_claude_policy_stop_is_policy``,
``_claude_policy_stop_process``, ``_claude_reported_mode``,
``_claude_start_response``, ``_claude_whole_settings_in_flag``, ``_fork_request``,
``_claude_load_refusal_retried``, ``_claude_sent_settings_over_stdin``, ``_resume_session_id``.

Instance fields read: ``_buffer``, ``_claude_cli_identity``, ``_harness_native_documents``,
``_session_id``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable

from kiro_crew import session_head
from kiro_crew.acp import client_claude_mode as _client_claude_mode
from kiro_crew.acp import client_lifecycle as _client_lifecycle
from kiro_crew.acp import client_model_selection as _client_model_selection
from kiro_crew.acp import client_start as _client_start
from kiro_crew.acp import client_transport as _client_transport
from kiro_crew.acp.client_timeouts import _DRAIN_DURATION, _DRAIN_IDLE_EXIT, _READ_TIMEOUT
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import METHOD_SESSION_LOAD, JsonRpcMessage

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient
    from kiro_crew.mcp_gateway.claim import RekeyHandoff

logger = logging.getLogger("kiro_crew.acp.client")


def _forget_confirmed_mode(self: ClaudeAcpClient) -> None:
    """Drop what an earlier session confirmed before this client opens another."""
    self._claude_confirmed_mode = None
    self._claude_mode_watched = False
    self._claude_mode_restore_due = False
    self._claude_mode_settling = False
    self._claude_policy_deny_due = False
    self._claude_policy_stop_process = None
    self._claude_policy_stop_is_policy = False
    self._claude_move_stop_process = None
    self._claude_move_stop_task = None
    self._claude_start_response = None


def _initialize_params(self: ClaudeAcpClient) -> dict[str, Any]:
    """Build initialize params after forgetting the previous session's mode.

    ``_initialize_session`` calls this existing seam before ``session/load`` or
    ``session/new``. Clearing the follower here means a replayed mode report from
    the session being loaded cannot be attributed to the session it replaces.
    """
    self._forget_confirmed_mode()
    return _client_start._initialize_params(self)


@contextlib.asynccontextmanager
async def _ended_on_requested_mode_cancel(
    client: ClaudeAcpClient,
    *,
    cleanup_any_failure: bool = False,
) -> AsyncIterator[None]:
    """End an unsettled requested-mode start after cancellation or a guarded failure."""
    try:
        yield
    except BaseException as exc:
        if not cleanup_any_failure and not isinstance(exc, asyncio.CancelledError):
            raise
        if not (
            getattr(client, "_claude_mode_settling", False)
            and client._follows_requested_mode
            and (getattr(client, "_process", None) is not None or client._session_id)
        ):
            raise
        try:
            await client._cleanup_failed_live_spawn()
        except Exception:
            logger.warning("ACP requested-mode cleanup after a start failure failed", exc_info=True)
        finally:
            client._reset_state()
        raise


async def _drain_notifications(
    self: ClaudeAcpClient,
    duration: float = _DRAIN_DURATION,
    idle_exit: float = _DRAIN_IDLE_EXIT,
    *,
    until_declared: tuple[str, ...] = (),
) -> None:
    """Apply requested ``auto``, drain its reports, and restore asking mode.

    The shared start calls this existing seam after its startup model. A response
    retained by :meth:`_pin_starting_mode` therefore applies ``auto`` in the right
    order without adding a step to any other client's construction path. While a
    requested mode is unsettled, the drain keeps its normal idle window even though
    the shared Claude path passes ``idle_exit=0.0``; a cancellation ends the session
    because the adapter may have changed mode without reporting where it landed.
    """
    response = getattr(self, "_claude_start_response", None)
    if response is None or not self._follows_requested_mode:
        self._claude_start_response = None
        await _client_transport._drain_notifications(
            self,
            duration=duration,
            idle_exit=idle_exit,
            until_declared=until_declared,
        )
        return
    async with _ended_on_requested_mode_cancel(self):
        await self._apply_claude_requested_mode(response)
        await _client_transport._drain_notifications(
            self,
            duration=duration,
            idle_exit=_DRAIN_IDLE_EXIT,
            until_declared=until_declared,
        )
        await self._restore_claude_asking_mode_if_due()
    self._claude_start_response = None
    self._claude_mode_settling = False


async def _read_message(
    self: ClaudeAcpClient,
    timeout: float = _READ_TIMEOUT,
    *,
    check_cancel: bool = True,
) -> JsonRpcMessage | None:
    """Read one frame, handling its mode report only when it first leaves stdout.

    A session that follows its requested mode follows the report; any other session
    only records it in ``_claude_reported_mode`` for the unasked-call audit. The answer to
    a rename is taken here too (:meth:`_take_claude_title_answer`): the caller gets None,
    as for a blank line, and reads on. A stored user message that a load replays is noted
    for the agent prompt it shows (:func:`session_head.note_replayed`).
    """
    replayed = bool(self._buffer)
    msg = await _client_transport._read_message(self, timeout=timeout, check_cancel=check_cancel)
    if msg is not None and not replayed and self._take_claude_title_answer(msg):
        return None
    stored = claude_mod.replayed_user_text(msg)
    if stored:
        session_head.note_replayed(self._harness_native_documents, stored)
    if msg is not None and not replayed and self._follows_requested_mode:
        stop = self._note_claude_mode_report(msg)
        if stop is not None:
            # The reader must not consume an agent-started turn frame after a report
            # of a mode the session may not hold. Shield the stop because its process
            # teardown cancels the idle reader that may be awaiting it.
            await asyncio.shield(stop)
    elif msg is not None and not replayed:
        reported = _client_claude_mode._reported_mode(msg, getattr(self, "_session_id", None))
        if reported is not None:
            self._claude_reported_mode = reported
    return msg


async def _new_session_following_substitution(self: ClaudeAcpClient) -> dict:
    """The shared ``session/new`` step, with an envelope that names the new session."""
    self._claude_names_new_session = True
    try:
        return await _client_start._new_session_following_substitution(self)
    finally:
        self._claude_names_new_session = False


def rekey(
    self: ClaudeAcpClient,
    session_key: str,
    channel_id: str | None = None,
    crew_agent: str = "",
    watchdog: object | None = None,
) -> RekeyHandoff:
    """The shared rekey, then a name for the session: its chat's.

    A pooled process creates its session before any chat has it, so without a label.
    """
    handoff = _client_lifecycle.rekey(self, session_key, channel_id, crew_agent, watchdog)
    self.crew_title_stored()
    return handoff


async def _push_model_config_option(self: ClaudeAcpClient, model_id: str, *, strict: bool) -> str:
    """Before an explicit live model switch, leave a requested-``auto`` session's approving mode.

    Only a session that follows its requested mode (:attr:`_follows_requested_mode`)
    is moved first. Any other claude session, one in a mode it inherited from
    ``~/.claude`` or a resumed transcript included, reaches the shared push with no
    extra call and keeps its mode, as on main.
    """
    if strict and self._follows_requested_mode:
        await self._leave_claude_approving_mode_for_model_switch()
    return await _client_model_selection._push_model_config_option(self, model_id, strict=strict)


async def ensure_ready(self: ClaudeAcpClient) -> None:
    """Finish a stop that owns this process, then ready it and restore asking mode.

    A stop may await session-leftover discovery after its captured process exits.
    Readiness waits for a registered running stop while its captured process remains
    current. A reset or an internal start retry can overlap it; captured process state,
    not ordering, keeps teardown from retargeting a replacement. A finished stop does
    not own readiness; its exception or cancellation remains its scheduler's outcome.
    A policy stop can also land while the restore is waiting for its answer. That prompt
    then fails with the process-exit error, and its next attempt starts a fresh session
    under the denying ceiling.
    """
    while True:
        stop = _client_claude_mode._stop_for_current_process(self)
        if stop is None:
            break
        await asyncio.wait((stop,))
    async with _ended_on_requested_mode_cancel(self, cleanup_any_failure=True):
        # A stdin refusal is recorded inside the start (``_initialize_session``), so
        # its own second attempt names the flag. This loop starts again only when
        # that second attempt was the refused one, or for the project-rules decline.
        # Each is bounded: the decline answers True once, and a stdin refusal at most
        # twice, once for settings the flag carries whole and once more as the session
        # takes ``_claude_settings_in_flag``, after which no start records either case.
        while True:
            try:
                await _client_start.ensure_ready(self)
                break
            except AcpError as exc:
                if not (
                    _start_again_with_settings_in_flag(self, exc)
                    or _start_again_with_project_rules_loaded(self, exc)
                ):
                    raise
    await self._restore_claude_asking_mode_if_due()


async def _initialize_session(self: ClaudeAcpClient, *, new_session_only: bool = False) -> None:
    """``client_start._initialize_session``, which records a stdin settings refusal.

    claude-agent-acp starts Claude Code for ``session/load`` as for ``session/new``
    (both reach its ``createSession``), so a resumed chat's load is refused the same way.
    A load whose settings fit the argv budget whole is raised from the load itself
    (:func:`_classify_load_refusal`), past the shared start's ``session/new`` fallback,
    which a launcher that adds ``--settings`` to ``--resume`` starts only would accept as
    a fresh session: this session then names the flag for settings that fit it whole
    (``_claude_whole_settings_in_flag``). A first load that already named the flag and
    that its project hold put back on stdin is recorded as sent over stdin, so the retry
    names the flag again and the session does not take it for settings past the budget.
    Any other stdin refusal, a load past the budget whose fallback ``session/new`` is
    refused too included, is recorded at once (:func:`_start_again_with_settings_in_flag`). Either way the start's own second
    attempt, on a fresh process, already names the flag. The resume id and the fork request
    the attempt consumed are put back, so that attempt loads the chat's session
    instead of creating a new one; so they are when the refusal is one the
    project-rules retry in ``ensure_ready`` answers
    (``_project_rules_retry_due``). Any other failure keeps them consumed. A
    *new_session_only* start consumes neither, so the two values stay as they were.
    """
    resume_sid, fork_request = self._resume_session_id, self._fork_request
    try:
        await _client_start._initialize_session(self, new_session_only=new_session_only)
    except _RetriedLoadRefusal as retried:
        claude_mod.note_stdin_settings_refused(getattr(self, "_claude_cli_identity", None))
        self._claude_load_refusal_retried = True
        if not self._claude_sent_settings_over_stdin:
            self._claude_sent_settings_over_stdin = True
        elif not self._claude_whole_settings_in_flag:
            self._claude_whole_settings_in_flag = True
            logger.info(
                "Claude Code refused this session's resume over stdin (a launcher that "
                "adds its own --settings, or a Claude Code older than 2.1.328); the "
                "session starts again with settings that fit the command line in --settings"
            )
        self._resume_session_id, self._fork_request = resume_sid, fork_request
        raise retried.refusal from None
    except AcpError as exc:
        if _start_again_with_settings_in_flag(self, exc) or _project_rules_retry_due(self, exc):
            self._resume_session_id, self._fork_request = resume_sid, fork_request
        raise


class _RetriedLoadRefusal(Exception):
    """A refused ``session/load`` this client's next start retries, carried past the
    shared start's fresh-session fallback, which catches only ``AcpError``."""

    def __init__(self, refusal: AcpError) -> None:
        super().__init__(str(refusal))
        self.refusal = refusal


# Named by the path callers import every client class from.
_RetriedLoadRefusal.__module__ = "kiro_crew.acp.client"


async def _wait_for_response(
    self: ClaudeAcpClient,
    req_id: int,
    timeout: float = 50.0,
    *,
    method: str = "",
    expected_mcp: object = None,
) -> dict:
    """``client_transport._wait_for_response``, through :func:`_classify_load_refusal`."""
    answer = _client_transport._wait_for_response(
        self, req_id, timeout, method=method, expected_mcp=expected_mcp
    )
    return await _classify_load_refusal(self, answer, method)


async def _classify_load_refusal(
    client: ClaudeAcpClient, answer: Awaitable[dict], method: str
) -> dict:
    """*answer*, with a refused load the next start retries raised as
    :class:`_RetriedLoadRefusal`.

    A launcher that adds its own ``--settings`` to ``--resume`` starts only refuses the
    load over stdin and accepts a ``session/new``, so the shared start's fallback would
    start a fresh session. A ``session/load`` that sent its settings over stdin, whose
    settings fit the argv budget whole (``_claude_sent_settings_fit_argv``), and that
    Claude Code refused for it skips that fallback: the flag can carry those settings
    with every one of Crew's own ask rules, and the start's next attempt loads the same
    session with them there. So does the first refused load of a session that named the
    flag from its first start (a remembered CLI) and that its project hold put back on
    stdin: with no remembered CLI that load would go over stdin and be retried the same way.
    Reads only. Any other answer, and any other failed load (one past the budget included,
    and a retried load its hold puts past it again, which the flag could carry only by
    cutting those rules), is returned or raised as it is.
    """
    try:
        return await answer
    except AcpError as exc:
        if (
            method == METHOD_SESSION_LOAD
            and claude_mod.is_stdin_settings_refusal(exc)
            and client._claude_sent_settings_fit_argv
            and (
                client._claude_sent_settings_over_stdin
                or (
                    client._claude_whole_settings_in_flag
                    and not client._claude_load_refusal_retried
                    and not client._claude_settings_in_flag
                )
            )
        ):
            raise _RetriedLoadRefusal(exc) from exc
        raise


def _start_again_with_settings_in_flag(client: ClaudeAcpClient, exc: AcpError) -> bool:
    """Whether a start that sent its settings over stdin and was refused for it starts
    again with them in ``--settings``; if so, this session takes the flag from now on
    (``_claude_settings_in_flag``).

    A launcher that adds its own ``--settings``, or a Claude Code older than 2.1.328,
    refuses the stdin delivery (``claude_mod.is_stdin_settings_refusal``); both take
    the flag, as every adapter release had it. Only this session takes the flag for
    settings past the argv budget. The refusing CLI's file is recorded for the gateway's
    life (``claude_mod.note_stdin_settings_refused``), so a later session that starts the
    same file puts settings that fit the budget in the flag from its first start
    (``client_claude_session._claude_session_meta``); an updated CLI tries stdin again.
    Judged on what this start recorded: it sent its settings over stdin
    (``_claude_sent_settings_over_stdin``), or, after ``_initialize_session`` set
    ``_claude_whole_settings_in_flag``, named the flag for stdin settings that fit the
    argv budget whole (``_claude_sent_settings_fit_argv``) and was refused all the
    same, as when its request's project hold put them past the budget and so on stdin.
    The refused resume that set it starts again in the flag without this session taking
    it for settings past the budget. Once the session takes the flag no start records
    either, so a later refusal is not retried here.
    """
    whole = getattr(client, "_claude_sent_settings_fit_argv", False) and (
        client._claude_whole_settings_in_flag
    )
    over_stdin = getattr(client, "_claude_sent_settings_over_stdin", False)
    if not ((over_stdin or whole) and claude_mod.is_stdin_settings_refusal(exc)):
        return False
    if over_stdin:
        claude_mod.note_stdin_settings_refused(getattr(client, "_claude_cli_identity", None))
    if whole and over_stdin:
        return True
    if not client._claude_settings_in_flag:
        client._claude_settings_in_flag = True
        logger.info(
            "Claude Code refused this session's settings over stdin (a launcher that adds "
            "its own --settings, or a Claude Code older than 2.1.328); the session starts "
            "again with them in the --settings flag"
        )
    return True


def _project_rules_retry_due(client: ClaudeAcpClient, exc: AcpError) -> bool:
    """Whether *exc* is the refusal :func:`_start_again_with_project_rules_loaded`
    answers with one more start; reads only, so an attempt can ask it first."""
    return (
        not client._claude_stdin_settings_refused
        and client._claude_rules_past_budget
        and claude_mod.is_stdin_settings_refusal(exc)
    )


def _start_again_with_project_rules_loaded(client: ClaudeAcpClient, exc: AcpError) -> bool:
    """Whether a start Claude Code refused for stdin settings gets one more try.

    claude-agent-acp sends settings past the argv budget over stdin, and Claude Code
    refuses that beside a launcher's own ``--settings``, or when it is older than
    2.1.328 (``claude_mod.is_stdin_settings_refusal``). When the project's rules
    alone put the exclusion past the budget, the next start declines it
    (``_exclude_foreign_local_settings``): the folder's files load as they are and
    the settings fit the command line. Any other failure, or a second refusal, is
    raised as it is.
    """
    if not _project_rules_retry_due(client, exc):
        return False
    client._claude_stdin_settings_refused = True
    logger.warning(
        "Claude Code refused the settings sent over stdin (a launcher's own --settings, "
        "or a Claude Code older than 2.1.328); starting again with the folder's .claude "
        "settings files loaded as they are"
    )
    return True
