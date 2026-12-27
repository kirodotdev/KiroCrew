"""A read-only answer for a listed Slack sender the owner has granted nothing.

A Bot's own Slack app hears the people its ``allow_senders`` lists. The owner's own
message, a Member's, and one from a guest the owner gave permission lines starts a
turn in the Bot's chat that follows the chat's approval settings
(:func:`kiro_crew.channel_host.boot.start_channel_host`). Every other listed person
gets chat and file reads only (docs/decisions, "a listed slack sender the owner
granted nothing gets chat and file reads only"): their message never runs in the
Bot's chat. It runs here, in a session of its own that is destroyed after the
answer, under the side chat's read-only posture, and the gateway posts the answer
text in the message's thread through the Bot's own server. The message is taken
from the server only once that answer is posted (:func:`deliver`).

Why a session of its own, and not a mark on a turn of the Bot's chat: a tool the
Bot's spec pre-allows (``allowedTools``, a server's ``autoApprove``) is run by the
harness with no permission request, so no gate of Kiro Crew's sees it
(``platform.governance.may_skip_gate``). This session runs the derived spec with
every such grant emptied (``dashboard.side_readonly_spec``), or the harness's own
read-only session shape, and ``ToolApprovalPolicy.READ_ONLY`` answers every
request that reaches the gate: a call proven read-only runs, every other is
refused, with no card. The Bot's channel tools are not in it, so the model cannot
post; only the answer text is posted, by this module. The Bot's own chat, its
grants and its turns are untouched.

shortcut: the answer sees only the message, not the Bot's chat history, and is not
written to the Bot's chat; give it the recent conversation and a transcript row if
a guest's exchanges need to be read back there.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: What the model reads before the sender's line, so it answers as it may.
GUEST_NOTE = (
    "[Read-only sender] The owner has given this Slack sender no access beyond chat. "
    "Answer in plain text and read files if that helps; you cannot change anything, "
    "run commands, open pull requests or send messages for them. Your answer text is "
    "posted in their thread for you.\n"
)
#: Posted when the read-only session cannot run, so the sender is not left waiting.
FAILED_TEXT = "I could not answer this one. The owner can see why in Kiro Crew."
#: The longest answer posted; the server splits a long one into several posts.
ANSWER_MAX = 12_000
#: Ends an answer cut at :data:`ANSWER_MAX`, within it, so the sender knows.
CUT_NOTE = "\n\n(The rest of this answer was cut: it was too long to post.)"

#: The answers being made, held so a running one is not collected.
_running: set[asyncio.Task[None]] = set()

Post = Callable[[str], Awaitable[bool]]


def _bot_backend(cfg: Any, session_key: str) -> str:
    """The harness the Bot chat *session_key* runs on: the session's own pick, else
    the crewmate's pin, else the configured default (``select_provider_backend``)."""
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend, session_backend_pick

    pick = session_backend_pick(session_key)
    return str(
        select_provider_backend(
            session_key,
            cfg.agent.member_acp_backend,
            cfg.agent.acp_backend,
            backend_override=pick,
            crew_backend=crewmate_backend_pin(cfg, session_key) if pick is None else None,
            required_pick=None,
        )
    )


async def _plan(
    cfg: Any,
    slot_agent: str,
    project: str | None,
    backend: str | None = None,
    *,
    agent_kind: str = "",
) -> tuple[str | None, Any, dict, str | None]:
    """The agent, approval policy, session options and resolved kiro agent of a
    read-only session.

    *backend* is the Bot chat's own harness (:func:`_bot_backend`); the configured
    default when not given. *agent_kind* is the Bot chat's own selection kind
    (``slot.agent_kind``), so a template sharing a crewmate's name resolves as the
    chat does. A Bot the agent snapshot does not hold is looked up once more after
    a rescan, as a reply thread's is: the snapshot may lack a spec written after it
    warmed.

    The confinement a reply thread on a Bot's chat runs under
    (``dashboard.chat_threads.read_only_plan``, the one map of harness to read-only
    shape). A harness with none is refused (``LookupError``): it may run a native
    tool without a permission request, which no policy here can stop.
    """
    from kiro_crew.config.loader import rescan_before_refusal, resolve_agent_bindings
    from kiro_crew.dashboard.chat_threads import read_only_plan
    from kiro_crew.llm_helpers import ToolApprovalPolicy

    backend = backend or cfg.agent.acp_backend

    def resolve() -> Any:
        # Off the loop: a named memory store resolves its paths. A StopIteration
        # cannot cross a thread's future, so it is named here instead.
        try:
            return resolve_agent_bindings(
                cfg,
                slot_agent or None,
                project,
                validate_memory_files=False,
                selection_kind=agent_kind,
            )
        except StopIteration as exc:
            raise LookupError(f"Bot {slot_agent!r} does not resolve") from exc

    bindings = await asyncio.to_thread(resolve)
    if slot_agent and not bindings.requested_resolved and await rescan_before_refusal():
        bindings = await asyncio.to_thread(resolve)
    if slot_agent and not bindings.requested_resolved:
        # The Bot does not resolve: never answer as the default agent.
        raise LookupError(f"Bot {slot_agent!r} does not resolve")
    kiro_agent = bindings.kiro_agent or slot_agent or None
    plan = await read_only_plan(backend, kiro_agent, project)
    if plan is None:
        raise LookupError(f"harness {backend!r} has no read-only session")
    return plan.agent, ToolApprovalPolicy.READ_ONLY, dict(plan.options), kiro_agent


async def answer(state: "DashboardState", slot: Any, text: str, *, person: bool = False) -> str:
    """The read-only session's answer to *text*, for the Bot whose chat is *slot*.

    *person* says the host proved a person wrote *text* live: the session then
    starts at a person's priority, never behind queued automation. The billed turn
    is written to usage once the stream ends, as a reply thread's is.
    Raises when the session cannot run; never posts.
    """
    from kiro_crew.channel_spec_hooks import SessionSpecGate
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_threads import thread_session_key
    from kiro_crew.dashboard.side_turn_usage import persist_side_turn_usage
    from kiro_crew.llm_helpers import stream_and_collect
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.start_priority import person_priority

    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    project: Optional[str] = slot.project or None
    slot_agent = slot.agent or ""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    # The Bot chat's own harness, so a Bot pinned to one with a read-only shape is
    # answered on it whatever the gateway's default.
    backend = _bot_backend(cfg, effective_session_key(slot))
    agent, policy, options, kiro_agent = await _plan(
        cfg, slot_agent, project, backend, agent_kind=str(getattr(slot, "agent_kind", "") or "")
    )
    options["backend_override"] = backend
    if slot.is_restricted:
        options["include_memory"] = False
    # The ``thread:`` prefix: a stateless session the SEL names as a thread's.
    session_key = thread_session_key(slot.key, f"channel-{uuid.uuid4().hex}")
    hooks = state.context_builder.hooks if state.context_builder is not None else None
    provider, _new, _resumed = await state.sessions.get_or_create(
        session_key,
        agent=agent,
        cwd=project,
        start_priority=person_priority(person),
        **options,
    )
    try:
        t0 = time.monotonic()
        raw = await stream_and_collect(
            provider,
            GUEST_NOTE + text,
            approval_policy=policy,
            hooks=hooks,
            session_key=session_key,
            agent=slot_agent or "kirocrew",
            app=getattr(slot, "_app", "") or "",
            spec_hooks=SessionSpecGate(provider, session_key),
        )
        await persist_side_turn_usage(provider, session_key, slot, kiro_agent, t0)
    finally:
        try:
            state.sessions.release(session_key)
            await state.sessions.destroy(session_key)
        except Exception:
            logger.debug("channel host: read-only session %s not ended", session_key, exc_info=True)
    # The active credential policy's redaction, a companion's extra patterns too.
    reply = redact_via_context(raw or "")
    if len(reply) > ANSWER_MAX:
        reply = reply[: ANSWER_MAX - len(CUT_NOTE)] + CUT_NOTE
    return reply


#: The server tool the gateway posts an answer with, as the Bot's model would.
REPLY_TOOL = "reply_in_thread"


def _names_facade(entry: object, server: str, bot: str) -> bool:
    """Whether MCP *entry* is the channel host's facade for *bot* of *server*."""
    args = entry.get("args") if isinstance(entry, dict) else None
    words = [str(a) for a in args] if isinstance(args, list) else []

    def after(flag: str) -> str | None:
        at = words.index(flag) if flag in words else -1
        return words[at + 1] if 0 <= at < len(words) - 1 else None

    return "connect" in words and after("--server") == server and after("--bot") == bot


def facade_aliases(
    spec: dict[str, Any], granted: dict[str, Any], server: str, bot: str
) -> set[str]:
    """Every name a Bot's chat mounts *server*'s facade for *bot* under.

    *spec* is the Bot's own agent spec and *granted* its grants
    (``bot_grant.granted_servers``). A spec server wins over a grant of the same
    name (``bot_grant.with_granted_servers``), so that grant is not mounted there.
    A name another connection's facade holds is not this one's.
    """
    declared = spec.get("mcpServers")
    mounted: dict[str, Any] = declared if isinstance(declared, dict) else {}
    effective = {**{a: e for a, e in granted.items() if a not in mounted}, **mounted}
    return {alias for alias, entry in effective.items() if _names_facade(entry, server, bot)}


def _bot_spec(slot: Any) -> dict[str, Any]:
    """The agent spec the Bot chat *slot* runs, as on disk. Raises when unreadable."""
    from pathlib import Path

    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.agent_discovery_parts.spec_reads import read_agent_spec_strict
    from kiro_crew.config.loader import KiroCrewConfig, resolve_agent_bindings

    cfg = KiroCrewConfig.load()
    try:
        bindings = resolve_agent_bindings(
            cfg,
            slot.agent or None,
            slot.project or None,
            validate_memory_files=False,
            selection_kind=str(getattr(slot, "agent_kind", "") or ""),
        )
    except StopIteration as exc:
        raise LookupError(f"Bot {slot.agent!r} does not resolve") from exc
    name = bindings.kiro_agent
    if not name:
        return {}
    dirs = [Path(slot.project) / ".kiro" / "agents"] if slot.project else []
    for agents_dir in [*dirs, None]:
        path = session_agent_spec_path(name, agents_dir=agents_dir)
        if path is not None:
            doc = read_agent_spec_strict(path, operation="channel_reply_confirm", source="channel")
            if not isinstance(doc, dict):
                raise ValueError(f"spec of {name!r} is not an object")
            return doc
    return {}


def reply_confirmed(state: Any, slot: Any, crew_bot: str, server: str, bot: str) -> bool:
    """Whether an operator ``hooks.confirm_tools`` pattern names the Bot's reply tool.

    The answer is posted by the gateway, not by a tool call, so no PreToolUse gate
    sees it. The owner's confirm rule still holds: a pattern that would ask before
    the Bot's own ``reply_in_thread`` on this server refuses the post, as nobody is
    there to confirm it. It is asked under each name the Bot's chat mounts this
    server's facade under (:func:`facade_aliases`: its spec's own and its grants),
    and never another connection's. Fails closed: no Bot chat, a spec that cannot
    be read, or no hooks config read (``_operator_confirms_call``) refuses.
    """
    from types import SimpleNamespace

    from kiro_crew.channel_host.bot_grant import granted_servers
    from kiro_crew.dashboard.chat_turn.tool_approval import _operator_confirms_call

    if slot is None:
        return True
    try:
        spec = _bot_spec(slot)
    except Exception:  # noqa: BLE001 - an unread spec may hold the alias a rule names
        logger.warning("channel host: the Bot's spec could not be read; answer held", exc_info=True)
        return True
    aliases = facade_aliases(spec, granted_servers(crew_bot) if crew_bot else {}, server, bot)
    # With no mount the tool's bare name is still asked.
    for alias in sorted(aliases) or [""]:
        event = SimpleNamespace(
            mcp_server_name=alias, tool_name=REPLY_TOOL, title=REPLY_TOOL, is_shell=False
        )
        if _operator_confirms_call(state, event):
            return True
    return False


class _HeldAfterAdmission(Exception):
    """The Bot was held by the time admission let the answer start: nothing ran."""


async def _make(
    get_state: Callable[[], Optional["DashboardState"]],
    session_key: str,
    text: str,
    person: bool = False,
) -> str:
    """The answer to post: the session's text, or :data:`FAILED_TEXT` when it failed.

    Admitted by Shared Crew fair admission as the Bot chat's turn is; a refusal
    raises :class:`TurnRefused`, so the message waits and is answered on a later try.
    """
    from kiro_crew.channel_host.deliver import _resolve_slot
    from kiro_crew.shared_crew.turn_gate import TurnRefused, run_admitted_or_raise

    try:
        state = get_state()
        slot = None if state is None else await _resolve_slot(state, session_key)
        if state is None or slot is None:
            raise LookupError(f"session {session_key!r} is not open")

        async def admitted() -> str:
            # Asked again once admitted: admission may have waited while the Bot
            # was paused, closed or started a turn.
            now = get_state()
            held = None if now is None else await _resolve_slot(now, session_key)
            if held is None or held.running or _held(held):
                raise _HeldAfterAdmission(session_key)
            return await answer(state, held, text, person=person)

        reply = await run_admitted_or_raise(admitted(), session_key=slot.key, text=text)
        return reply or FAILED_TEXT
    except (asyncio.CancelledError, TurnRefused, _HeldAfterAdmission):
        raise
    except Exception:
        logger.warning("channel host: read-only answer for %s failed", session_key, exc_info=True)
        return FAILED_TEXT


async def _post(post: Post, reply: str, session_key: str) -> bool:
    try:
        if await post(reply):
            return True
        logger.warning("channel host: read-only answer for %s not posted", session_key)
    except Exception:
        logger.warning(
            "channel host: read-only answer for %s not posted", session_key, exc_info=True
        )
    return False


Key = tuple[str, str, str, str]
#: The answers being made, by ``(server, receiving bot, session key, digest of the
#: event id)``: the Bot slot each holds. Keyed by the server and its bot, since two
#: entries of one account can reach one Bot with one event id and each posts through
#: its own app; by the session too, since two Bots of one server see one event id;
#: and by a digest, so a server's long id costs no more than a short one.
_by_event: dict[Key, str] = {}
#: Answers made and not posted yet, with the posts tried and when the shim last asked:
#: posted again, never made again, so a refused post costs no new session.
_pending: dict[Key, tuple[str, int, float]] = {}
#: Messages whose answer was posted, waiting for the shim's next try to take them,
#: with when it was posted.
_answered: dict[Key, float] = {}
#: The most messages held on this path at once: past it a new one waits in its
#: source, so nothing the shim can still deliver is ever forgotten to make room.
_HELD_MAX = 256
#: An entry the shim has not asked about for this long is forgotten: its event left
#: the inbox (dropped on overflow), so no try will come for it. The shim asks on
#: every poll for a message it holds, a paused Bot's included.
_FORGET_SECS = 3600.0
#: Seam the tests replace.
clock: Callable[[], float] = time.monotonic
#: How often an answer is posted before the message is taken without it: a post the
#: server keeps refusing (the Bot may not post) must not hold the Bot's later events.
POST_TRIES = 3


def _key(server: str, bot: str, session_key: str, event_id: str) -> Key:
    digest = hashlib.sha256(event_id.encode("utf-8", "replace")).hexdigest()
    return server, bot, session_key, digest


def owns(server: str, bot: str, session_key: str, event_id: str) -> bool:
    """Whether the message *event_id* that *bot* of *server* received for
    *session_key* is on the read-only path now.

    Once it is (its answer being made, waiting to be posted, or posted and not yet
    taken), it stays there until the shim takes it, whatever the records say since:
    a grant made meanwhile must not deliver it a second time, to the Bot's chat.
    """
    key = _key(server, bot, session_key, event_id)
    return key in _by_event or key in _pending or key in _answered


def _wait(key: Key, reply: str, tries: int) -> None:
    _pending[key] = (reply, tries, clock())


def _taken(key: Key) -> None:
    _answered[key] = clock()


def _forget_untried(now: float) -> None:
    """Forget the entries no try has asked about for :data:`_FORGET_SECS`."""
    for key in [k for k, (_r, _t, at) in _pending.items() if now - at > _FORGET_SECS]:
        _pending.pop(key, None)
        logger.warning("channel host: a read-only answer for %s dropped unposted", key[2])
    for key in [k for k, at in _answered.items() if now - at > _FORGET_SECS]:
        _answered.pop(key, None)


#: Whether the hold at :data:`_HELD_MAX` was logged since the path was last below it.
_full_logged: list[bool] = [False]


def _full() -> bool:
    """Whether the path holds :data:`_HELD_MAX` messages; logged once per time it fills."""
    held = len(_by_event) + len(_pending) + len(_answered)
    if held < _HELD_MAX:
        _full_logged[0] = False
        return False
    if not _full_logged[0]:
        _full_logged[0] = True
        logger.warning(
            "channel host: %d read-only messages held, the most at once; new ones wait", held
        )
    return True


async def deliver(
    get_state: Callable[[], Optional["DashboardState"]],
    session_key: str,
    event_id: str,
    text: str,
    post: Post,
    *,
    server: str,
    bot: str,
    person: bool = False,
) -> bool:
    """Answer *text* read-only for the Bot of *session_key*; True once it is posted.

    *server* and *bot* name the Slack entry and its bot that received the message:
    each entry posts its own answer and takes only its own. *person* is the host's
    proof that a person wrote it live (:func:`answer`). *post* asks again, at each
    post, whether the binding still admits the message: a sender or conversation
    removed while the answer was made posts nothing.

    The message is taken only after its answer (or the failure line) is posted, so a
    gateway stop mid-answer leaves it for the shim to deliver again. Until then each
    try answers False and the shim holds the Bot's later events behind it. A paused,
    closing or busy Bot holds it as ``deliver_to_session`` holds a message, and one
    Bot answers one such message at a time. An answer the server does not take is
    posted again on the next tries, :data:`POST_TRIES` in all, then the message is
    taken without it and the loss is logged.
    shortcut: a stop after the post and before the shim's next try posts the answer
    again on restart; record the post durably if a second copy matters.
    """
    key = _key(server, bot, session_key, event_id)
    now = clock()
    _forget_untried(now)
    if key in _answered:
        _answered.pop(key, None)
        return True
    if key in _by_event:
        return False
    if key in _pending:
        # Asked about now, so not forgotten while its Bot holds it.
        reply, tries, _at = _pending[key]
        _pending[key] = (reply, tries, now)
    from kiro_crew.channel_host.deliver import _resolve_slot

    state = get_state()
    slot = None if state is None else await _resolve_slot(state, session_key)
    if slot is None or slot.running or _held(slot):
        return False
    if key in _pending:
        if slot.key in _by_event.values():
            return False
        reply, tries, _at = _pending[key]
        # Still counted, and the Bot's slot reserved, until the post settles.
        _by_event[key] = slot.key
        try:
            posted = await _post(post, reply, session_key)
        finally:
            _by_event.pop(key, None)
        _pending.pop(key, None)
        if posted:
            return True
        if tries + 1 >= POST_TRIES:
            logger.warning(
                "channel host: read-only answer for %s dropped after %d posts",
                session_key,
                tries + 1,
            )
            return True
        _wait(key, reply, tries + 1)
        return False
    if slot.key in _by_event.values() or _full():
        return False
    _by_event[key] = slot.key

    async def run() -> None:
        from kiro_crew.shared_crew.turn_gate import TurnRefused

        try:
            try:
                reply = await _make(get_state, session_key, text, person)
            except (TurnRefused, _HeldAfterAdmission):
                # Over the Crew's limit, or the Bot held meanwhile: nothing ran, and
                # a later try answers it.
                logger.info("channel host: read-only answer for %s held by admission", session_key)
                return
            now = get_state()
            if now is None or _held(await _resolve_slot(now, session_key)):
                # Paused or closed while the answer was made: kept, and posted by a
                # later try once the Bot is let go, as a waiting post is.
                _wait(key, reply, 0)
            elif await _post(post, reply, session_key):
                _taken(key)
            else:
                _wait(key, reply, 1)
        finally:
            _by_event.pop(key, None)

    task = asyncio.get_running_loop().create_task(run(), name="channel-read-only-answer")
    _running.add(task)
    task.add_done_callback(_running.discard)
    return False


def _held(slot: Any) -> bool:
    """Whether *slot* holds the Bot's messages: gone, closing or paused."""
    from kiro_crew import crew_pause

    return slot is None or bool(slot.is_closing) or crew_pause.holds_slot(slot)


def reset() -> None:
    """Forget every answer in flight, waiting to be posted, and posted (tests)."""
    _by_event.clear()
    _pending.clear()
    _answered.clear()
    _full_logged[0] = False
