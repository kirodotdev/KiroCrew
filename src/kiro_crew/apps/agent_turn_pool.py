"""``ctx.turns.pool()``: an app's bounded pool of one-session-per-task agent turns.

An app that fans work out to agents (one review per pull request, say) needs more than
:meth:`AgentTurnSDK.run` gives it: each task on a session of its own, in a work
directory of its own, at a model and reasoning effort the person chose, with a feed of
the tools the agent calls, and a bound on how many run at once. Before this seam
(App Kit level 38) the only way was to start an ACP runtime by private name, choose its
approvals and write its effort overlay by hand. This module is the public door, and it
fixes what the app must not choose:

* **The same gate.** A pooled task is :meth:`AgentTurnSDK._gated_turn`, the path
  :meth:`AgentTurnSDK.run` takes: the ``capabilities.spawn`` ceiling asked under
  ``app=<this app>`` before any session opens, the agent read back from the session
  manager's record, the PreToolUse hook gate (``HOOK_BASED``) with the gateway's
  approval prompt, Shared Crew admission as Crew automation, and the person-only
  directive refuser. No argument names an approval policy, an admission class or an
  app.
* **A work dir inside the app's own data.** ``work_dir`` must be the app's data
  directory or a directory under it, existing, reached through no link or junction
  from the data directory down; anything else is refused before a session opens.
* **A model and effort checked, never guessed.** ``model`` is ``""`` (the session's
  own default) or a model id of the shape every spawn surface accepts
  (``validation_parts.input_bounds._MODEL_NAME_RE``), passed to the session manager as
  the caller's explicit pick; ``effort`` is ``""`` or one of ``effort.EFFORT_LEVELS``.
  Nothing here names a model.
* **One bound per app.** Every pool of one app shares one count of tasks in flight,
  at most :data:`MAX_CONCURRENT_CEILING`; the app lowers it, never raises it past that.
  A task waits for a place before it asks the ceiling or opens a session.
* **One session per task.** The key is ``<app>-<label>-<random hex>``; the session is
  released and destroyed when the task ends, on every path. A task asked to stay
  resumable (``keep_transcript=True``, level 40) that ends with a reply keeps its
  transcript, and the gateway records it as this app's own turn
  (``app_turn_transcripts``), answering the record's id as :attr:`PooledTurn.resume` for
  ``ctx.chat_launch.prepare``.
* **Events the app may see.** ``on_event`` gets one :class:`TurnEvent` per tool the
  agent calls: the kind, the tool's title through the credential redactor and cut to
  :data:`MAX_EVENT_TITLE_CHARS`, and the step count. Never the tool's input or output.
* **What it spent, and its limits (level 43).** :class:`PooledTurn` carries the credits
  the backend billed and the agent's steps. A task may carry a tool allowlist that only
  narrows the agent's own tools, and a step and a credit cap that stop it
  (``agent_turn_limits``).
* **Unattended (level 44).** For an app that declares ``permissions.unattended``, a task
  may run unattended: a call is approved only when its tool is on the allowlist, every
  path it touches is inside the task's work dir and ``POLICY ∩ PROFILE`` does not deny
  it, and every other one is refused, never asked (``agent_turn_unattended``).

Every refusal raises after one Security Event Log denial row (``agent_turn``), as the
level-2 turn's spawn refusal does. Nothing here names an app.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.apps.agent_turn_limits import TaskControls
from kiro_crew.apps.agent_turn_sdk import (
    _ONESHOT_LABEL_RE,
    DEFAULT_CANCEL_ACK_SECS,
    AgentTurnRefused,
    _own_agent_by_session,
)
from kiro_crew.apps.app_redaction import masks_errors
from kiro_crew.apps.worker_auto_approve import MAX_GRANT_TTL_SECS

if TYPE_CHECKING:
    from kiro_crew.apps.agent_turn_sdk import AgentTurnSDK

logger = logging.getLogger(__name__)

#: Tasks one app may run at once through its pools when it sets no bound.
DEFAULT_MAX_CONCURRENT = 5
#: The most tasks one app may run at once through its pools, whatever it asks.
MAX_CONCURRENT_CEILING = 30
#: The longest tool title an event carries, after redaction.
MAX_EVENT_TITLE_CHARS = 200
#: Seconds an app's event callback may take before its result is abandoned.
EVENT_CALLBACK_TIMEOUT_SECS = 5.0
#: The tool kind of :class:`TurnEvent`.
EVENT_TOOL = "tool"


class _AppBound:
    """One app's count of pooled tasks in flight, and the tasks waiting for a place.

    Loop-agnostic: a waiter is a future of the loop it awaits on. Event-loop only.
    """

    __slots__ = ("width", "active", "_waiters")

    def __init__(self) -> None:
        self.width = DEFAULT_MAX_CONCURRENT
        self.active = 0
        self._waiters: deque[asyncio.Future[None]] = deque()

    async def acquire(self) -> None:
        while self.active >= self.width:
            waiter = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            try:
                await waiter
            except BaseException:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                elif waiter.done() and not waiter.cancelled():
                    # Woken and then cancelled: hand the place to the next waiter.
                    self._wake()
                raise
        self.active += 1

    def release(self) -> None:
        self.active = max(0, self.active - 1)
        self._wake()

    def set_width(self, width: int) -> None:
        self.width = width
        for _ in range(max(0, width - self.active)):
            self._wake()

    def _wake(self) -> None:
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                return


#: app name -> its bound. Keyed by the app, shared by every context and pool of it, so
#: a rebuilt context cannot double what is in flight.
_BOUNDS: dict[str, _AppBound] = {}


def _bound_for(app: str) -> _AppBound:
    # One step, so two first pools of one app can never each make a bound of their own.
    return _BOUNDS.setdefault(app, _AppBound())


@dataclass(frozen=True)
class TurnEvent:
    """One tool the pooled task's agent called: no input, no output."""

    kind: str
    title: str
    step: int


@dataclass(frozen=True)
class PooledTurn:
    """What one pooled task answered: the reply, its resume id (``""`` when none), what it
    spent and, when a cap stopped it, which (level 43)."""

    reply: str
    resume: str = ""
    #: The credits the backend billed for the task (Kiro and KAS bill in credits).
    credits: float = 0.0
    #: The agent's steps: its tool calls, each counted once.
    turns: int = 0
    #: ``""``, or ``agent_turn_limits.STOP_MAX_TURNS`` / ``STOP_MAX_CREDITS``.
    stopped: str = ""


def _refuse(app: str, agent: str, reason: str) -> AgentTurnRefused:
    from kiro_crew.apps.spawn_sdk import _audit_spawn_denied

    _audit_spawn_denied(app, agent, reason, tool_name="agent_turn")
    return AgentTurnRefused(f"agent turn for app {app!r} refused: {reason}")


def _bad_value(app: str, agent: str, reason: str) -> ValueError:
    from kiro_crew.apps.spawn_sdk import _audit_spawn_denied

    _audit_spawn_denied(app, agent, reason, tool_name="agent_turn")
    return ValueError(reason)


def _model_ok(model: object) -> bool:
    from kiro_crew.validation_parts.input_bounds import _MODEL_NAME_RE

    return isinstance(model, str) and _MODEL_NAME_RE.fullmatch(model) is not None


def work_dir_refusal(data_dir: Path | None, work_dir: object) -> tuple[str, str]:
    """``(cwd, "")`` for a usable *work_dir*, else ``("", reason)``. Blocking; fails closed.

    The data directory itself, and every component from it down to *work_dir*, must
    not be a link or junction, tested root-first so no probe traverses one; the
    directory must exist and resolve inside the resolved data directory. A relative
    *work_dir* is taken under the data directory.
    """
    from kiro_crew.platform_compat import is_link_or_junction

    if data_dir is None:
        return "", "this app has no data directory to run a task in"
    if not isinstance(work_dir, (str, os.PathLike)) or not os.fspath(work_dir):
        return "", "the work dir is not a path"
    try:
        base = Path(os.path.abspath(data_dir))
        raw = Path(os.fspath(work_dir))
        target = Path(os.path.abspath(raw if raw.is_absolute() else base / raw))
        if target != base and base not in target.parents:
            return "", "the work dir is outside the app's data directory"
        hops = [base, *(base / part for part in _parts_below(base, target))]
        for hop in hops:
            if is_link_or_junction(hop):
                return "", "the work dir is reached through a link or junction"
        resolved = target.resolve(strict=True)
        root = base.resolve(strict=True)
        if resolved != root and root not in resolved.parents:
            return "", "the work dir is outside the app's data directory"
        if not resolved.is_dir():
            return "", "the work dir is not a directory"
    except (OSError, ValueError, RuntimeError):
        return "", "the work dir could not be checked"
    return str(resolved), ""


def _parts_below(base: Path, target: Path) -> list[Path]:
    """The cumulative relative paths from *base* to *target*, shortest first."""
    rel = target.relative_to(base)
    out: list[Path] = []
    acc = Path()
    for part in rel.parts:
        acc = acc / part
        out.append(acc)
    return out


def _title_for_app(title: object) -> str:
    """A tool title as the app may read it: redacted in full, then cut.

    ``apps.app_redaction.redacted_for_app``, the one pass for text an app seam hands the
    app (``redact_via_context`` under ``always_scan``), the one a turn's reply takes.
    """
    from kiro_crew.apps.app_redaction import redacted_for_app

    text = title if isinstance(title, str) else ""
    return redacted_for_app(text)[:MAX_EVENT_TITLE_CHARS]


def _tool_observer(
    app: str, on_event: Callable[[TurnEvent], Any]
) -> Callable[[Any], Awaitable[None]]:
    """The raw-event observer that hands *on_event* one :class:`TurnEvent` per tool call."""
    from kiro_crew.agent_sdk.context import CONTEXT_EVENT_TOOL

    seen: set[str] = set()
    steps = 0

    async def _observe(event: Any) -> None:
        nonlocal steps
        if getattr(event, "kind", None) != CONTEXT_EVENT_TOOL:
            return
        call_id = getattr(event, "tool_call_id", "") or ""
        if call_id:
            if call_id in seen:
                return
            seen.add(call_id)
        steps += 1
        try:
            result = on_event(
                TurnEvent(EVENT_TOOL, _title_for_app(getattr(event, "title", "")), steps)
            )
            if inspect.isawaitable(result):
                await asyncio.wait_for(result, timeout=EVENT_CALLBACK_TIMEOUT_SECS)
        except Exception:  # noqa: BLE001 - an observer never fails the turn
            logger.debug("%s: a pooled turn's event callback failed", app, exc_info=True)

    return _observe


class AgentTurnPool:
    """``ctx.turns.pool()``: one app's bounded, one-session-per-task agent turns."""

    __slots__ = ("_sdk", "_bound")

    def __init__(self, sdk: AgentTurnSDK, max_concurrent: int = 0) -> None:
        if isinstance(max_concurrent, bool) or not isinstance(max_concurrent, int):
            raise TypeError("max_concurrent must be an int")
        if max_concurrent < 0:
            raise ValueError("max_concurrent must be 0 or more")
        self._sdk = sdk
        self._bound = _bound_for(sdk.app_name)
        if max_concurrent:
            self._bound.set_width(min(max_concurrent, MAX_CONCURRENT_CEILING))

    @masks_errors
    async def run(
        self,
        text: str,
        *,
        agent: str = "",
        label: str = "task",
        work_dir: str | os.PathLike[str] | None = None,
        model: str = "",
        effort: str = "",
        on_event: Callable[[TurnEvent], Any] | None = None,
        timeout_secs: float | None = None,
        cancel_ack_secs: float = DEFAULT_CANCEL_ACK_SECS,
        keep_transcript: bool = False,
        tools: Sequence[str] | None = None,
        unattended: bool = False,
        max_turns: int | None = None,
        max_credits: float | None = None,
    ) -> PooledTurn:
        """Run *text* as one task on a session of its own and return what it answered.

        Waits for a place in the app's bound first. *agent*, the timeout and the
        cancellation are :meth:`AgentTurnSDK.run`'s. *label* is 1 to 32 of
        ``a-z 0-9 _ -``. *work_dir* is the session's directory (see
        :func:`work_dir_refusal`); ``None`` keeps the session default. *model* and
        *effort* are ``""`` (the session's default) or a checked value. *on_event* is
        called with a :class:`TurnEvent` per tool call; an awaitable it returns is
        awaited at most :data:`EVENT_CALLBACK_TIMEOUT_SECS`, and its failure is
        ignored. With *keep_transcript*, a task that answers keeps its transcript and
        :attr:`PooledTurn.resume` names the gateway's record of it.

        Level 43 (``agent_turn_limits``): *tools* is an allowlist that narrows the
        agent's own tools, and a call off it is refused; *max_turns* caps the agent's
        steps and *max_credits* the credits billed, and either stops the task, which
        :attr:`PooledTurn.stopped` then names. Level 44 (``agent_turn_unattended``): with
        *unattended* (an app that declares ``permissions.unattended``), a call on the
        allowlist whose every path is inside the work dir (a directory under the app's
        data directory, never the data directory itself) and that the hook gate does not
        deny is approved without a prompt, and every other call is refused, never asked.
        *tools* needs *agent*; *unattended* needs *agent* and *work_dir*.

        Raises :class:`AgentTurnRefused` for a work dir, a spawn ceiling, an allowlist
        or an unattended grant that refuses, ``ValueError`` for a malformed label, model,
        effort, allowlist or cap (each after a denial row), ``asyncio.TimeoutError`` for
        the budget and ``TurnRefused`` for admission.
        """
        sdk = self._sdk
        app = sdk.app_name
        if not isinstance(label, str) or not _ONESHOT_LABEL_RE.fullmatch(label):
            raise _bad_value(app, agent, "the task label is not 1-32 of a-z 0-9 _ -")
        if model and not _model_ok(model):
            raise _bad_value(app, agent, "the model is not a model id")
        if effort:
            from kiro_crew.effort import is_valid_effort

            if not is_valid_effort(effort):
                raise _bad_value(app, agent, "the effort is not a reasoning-effort level")
        if on_event is not None and not callable(on_event):
            raise TypeError("on_event must be callable")
        try:
            controls = TaskControls.build(
                app,
                tools=tools,
                unattended=unattended,
                max_turns=max_turns,
                max_credits=max_credits,
            )
        except ValueError as exc:
            raise _bad_value(app, agent, str(exc)) from None
        if controls.needs_spec:
            if not agent:
                raise _bad_value(app, agent, "an allowlisted or unattended task names its agent")
            reason = await asyncio.to_thread(controls.spec_refusal, agent)
            if reason:
                raise _refuse(app, agent, reason)
        if controls.unattended:
            if sdk._hooks() is None:
                raise _refuse(app, agent, "no tool gate can judge an unattended task's calls")
            if work_dir is None:
                raise _refuse(app, agent, "an unattended task names its work dir")
        open_kwargs: dict[str, Any] = {}
        if model:
            open_kwargs["model"] = model
        if effort:
            open_kwargs["reasoning_effort_override"] = effort
        if work_dir is not None:
            cwd, reason = await asyncio.to_thread(work_dir_refusal, sdk._data_dir, work_dir)
            if not reason and controls.unattended:
                from kiro_crew.apps.agent_turn_unattended import work_dir_root_refusal

                reason = await asyncio.to_thread(work_dir_root_refusal, sdk._data_dir, cwd)
            if reason:
                raise _refuse(app, agent, reason)
            open_kwargs["cwd"] = controls.root = cwd
        feed = _tool_observer(app, on_event) if on_event is not None else None
        key = sdk.check_key(f"{app}-{label}-{uuid.uuid4().hex}")
        await self._bound.acquire()
        try:
            if work_dir is not None:
                # Checked again once a place is taken: a work dir swapped for a link
                # during the wait would move the session, and the boundary, elsewhere.
                again, reason = await asyncio.to_thread(work_dir_refusal, sdk._data_dir, work_dir)
                if reason or again != open_kwargs["cwd"]:
                    raise _refuse(app, agent, reason or "the work dir moved while the task waited")
            if controls.unattended:
                # Held only once a place is taken, so its TTL is not spent waiting for one.
                ttl = MAX_GRANT_TTL_SECS if timeout_secs is None else timeout_secs + 60.0
                reason = await asyncio.to_thread(
                    controls.hold_grant, key, min(float(ttl), float(MAX_GRANT_TTL_SECS))
                )
                if reason:
                    raise _refuse(app, agent, reason)
            return await self._run_task(
                key,
                text,
                agent=agent,
                open_kwargs=open_kwargs,
                observer=_observers(controls.observe, feed),
                timeout_secs=timeout_secs,
                cancel_ack_secs=cancel_ack_secs,
                keep_transcript=keep_transcript,
                controls=controls,
            )
        finally:
            try:
                # The unattended grant ends on every path, a refusal before the session
                # opens included; close is idempotent.
                await controls.close()
            finally:
                self._bound.release()

    async def _run_task(
        self,
        key: str,
        text: str,
        *,
        agent: str,
        open_kwargs: dict[str, Any],
        observer: Callable[[Any], Awaitable[None]] | None,
        timeout_secs: float | None,
        cancel_ack_secs: float,
        keep_transcript: bool,
        controls: TaskControls,
    ) -> PooledTurn:
        sdk = self._sdk
        sessions = sdk._manager()
        try:
            reply, provider = await sdk._gated_turn(
                key,
                text,
                agent=agent,
                timeout_secs=timeout_secs,
                cancel_ack_secs=cancel_ack_secs,
                open_kwargs=open_kwargs,
                observer=observer,
                controls=controls,
            )
            resume = (
                await _keep_resumable(sdk.app_name, sessions, key, provider)
                if keep_transcript
                else ""
            )
            return PooledTurn(
                reply=reply,
                resume=resume,
                credits=controls.credits,
                turns=controls.steps,
                stopped=controls.stopped,
            )
        finally:
            from kiro_crew.apps.agent_launch import unbind_session_app_agent
            from kiro_crew.skill_scope_pin import pin_session_skill_spec

            try:
                # A stop's cancel settles, and the unattended grant ends, before the
                # session does.
                await controls.close()
            finally:
                # The key is never used again, so its own-agent verdict, its binding
                # to the registered spec and its skill pin go with it, a cancel of the
                # caller's during the settle included.
                _own_agent_by_session.pop(key, None)
                try:
                    await sessions.destroy(key)
                except Exception:
                    logger.debug("%s: pooled session destroy failed", sdk.app_name, exc_info=True)
                unbind_session_app_agent(key)
                pin_session_skill_spec(key, None)


def _observers(
    *observers: Callable[[Any], Awaitable[None]] | None,
) -> Callable[[Any], Awaitable[None]]:
    """One raw-event observer that awaits each of *observers* in turn (``None`` skipped)."""
    present = [observer for observer in observers if observer is not None]

    async def _observe(event: Any) -> None:
        for observer in present:
            await observer(event)

    return _observe


def _keep_transcript(provider: Any) -> None:
    """Mark *provider*'s session to keep its transcript when it ends.

    The session manager hands out an ``AcpProvider``, whose ACP session provider (its
    ``client``) holds the switch; a provider that is itself one holds it directly. One
    with neither keeps a persistent session's transcript by default, and a resume reads
    the transcript back before it is applied, so a missing one refuses there.
    """
    for target in (getattr(provider, "client", None), provider):
        setter = getattr(target, "set_keep_transcript", None)
        if callable(setter):
            setter(True)
            return


async def _keep_resumable(app: str, sessions: Any, key: str, provider: Any) -> str:
    """Keep *key*'s transcript and record it as *app*'s own turn; its record id, or ``""``.

    Read from the gateway's own objects: the session's live id and directory from its
    provider, the provider label from the session manager's map and the agent from its
    record, never from anything the app or the agent wrote. ``keep_transcript`` is set
    (:func:`_keep_transcript`) before the record is written, so a failed write only
    leaves an unrecorded transcript, never a record of a deleted one. A session outside
    the persistent memory mode keeps no transcript, a session the map labels with another
    harness than Kiro CLI's or KAS's leaves none a resume can load, and a session with no
    live id or no agent records nothing.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import PROVIDER_LABEL_DEFAULT, PROVIDER_LABEL_KAS
    from kiro_crew.apps import app_turn_transcripts

    try:
        # The live id of the session that just ran, as its provider reports it: never
        # ``mapped_sid``, whose ``discarded_sid`` fallback names a conversation the map
        # emptied on purpose.
        sid = str(getattr(provider, "session_id", "") or "")
        label = str(sessions.conversation_provider(key) or "") or PROVIDER_LABEL_DEFAULT
        agent = str(sessions.get_agent(key) or "")
        cwd = str(getattr(provider, "cwd", "") or "")
        if not sid or not agent or getattr(provider, "memory_mode", "") != "persistent":
            return ""
        # The harnesses whose ended persistent session keeps what a later resume loads:
        # Kiro CLI's transcript, and the record KAS keeps when the session's process is
        # killed or the session is closed (``kas_record_retirement``). Another harness's
        # ended session leaves nothing to load.
        if label not in (PROVIDER_LABEL_DEFAULT, PROVIDER_LABEL_KAS):
            return ""
        _keep_transcript(provider)
        return await asyncio.to_thread(
            app_turn_transcripts.record, app, sid=sid, provider=label, cwd=cwd, agent=agent
        )
    except Exception:  # noqa: BLE001 - a lost resume is not a failed task
        logger.warning("%s: a pooled turn could not be kept resumable", app, exc_info=True)
        return ""


__all__ = [
    "DEFAULT_MAX_CONCURRENT",
    "EVENT_CALLBACK_TIMEOUT_SECS",
    "EVENT_TOOL",
    "MAX_CONCURRENT_CEILING",
    "MAX_EVENT_TITLE_CHARS",
    "AgentTurnPool",
    "PooledTurn",
    "TurnEvent",
    "work_dir_refusal",
]
