"""The agent surface of a code channel: what the bound agent and its people can do.

Three parts, each in its own module, wired here:

* :mod:`.tools` -- the MCP tools the bound session calls (views, plan canvas,
  context bar, rename, status, wrap-up), every one PINNED to the calling
  session's own channel: the channel is resolved from the caller's verified
  session identity, never from an argument.
* :mod:`.commands` -- the channel's runtime slash commands (``/summarize``,
  ``/wrap-up``, and ``/create-pr`` when the session can open a pull request),
  registered with ``agents.conversations.setCommands`` and delivered over
  Socket Mode.
* :mod:`.wrapup` -- the wrap-up summary with its Archive button, and the
  archive that follows a click.
* :mod:`.agent_picker` -- the kickoff's agent picker and ``/kirocrew agent``,
  which switch the channel's session through the dashboard's agent switch.
* :mod:`.actions` -- the context bar's Create PR and Stop buttons
  (``code_channel_action``), each running the path its command or button runs.
* :mod:`.comments` -- plan-canvas comments read back into the session.
* :mod:`.views` -- the view tabs at Slack's view limits.
* :mod:`.tabs` -- the channel's own tabs: native pull-request tabs and the
  interactive Workers tab; :mod:`.worker_stop` answers its Stop button.

Everything here is inert while the code-channel gate
(:func:`.binding.code_channels_on`) is shut: the hooks fire only for a bound
channel with the feature on, the slash and button handlers answer "not mine",
and the tools refuse.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import re
import weakref
from collections.abc import Callable, Iterator
from typing import Any

from kiro_crew import redaction_seams
from kiro_crew.sel import sel
from kiro_crew.slack.code_channels.store import Binding, store
from kiro_crew.slack.code_channels.surface_client import SurfaceClient

logger = logging.getLogger(__name__)

_slack_provider: Callable[[], Any] | None = None
_INSTALLED = False


def install(slack_provider: Callable[[], Any]) -> None:
    """Subscribe the command and wrap-up hooks (idempotent; called by the core)."""
    global _INSTALLED, _slack_provider
    _slack_provider = slack_provider
    if _INSTALLED:
        return
    from kiro_crew.slack.code_channels import commands, comments, hooks, wrapup

    hooks.on_turn_start(commands.on_turn_start)
    # First: a /wrap-up arriving while a turn starts must see that turn as earlier.
    hooks.on_turn_start(wrapup.on_turn_start, first=True)
    # Before every other start hook: the new turn's stop mark is set first.
    hooks.on_turn_start(note_turn_start, first=True)
    hooks.on_turn_end(wrapup.on_turn_end)
    hooks.on_turn_end(comments.on_turn_end)
    comments.start_poll()
    _INSTALLED = True


def set_slack_provider(provider: Callable[[], Any] | None) -> None:
    """Where the live Slack client comes from (set by :func:`install`; tests)."""
    global _slack_provider
    _slack_provider = provider


def slack() -> Any | None:
    """The live Slack client, or None before Slack connects."""
    try:
        return _slack_provider() if _slack_provider is not None else None
    except Exception:
        return None


def client() -> SurfaceClient | None:
    """The surface's ``agents.*`` client over the live Slack client."""
    live = slack()
    found = SurfaceClient.from_slack(live) if live is not None else None
    return found if isinstance(found, SurfaceClient) else None


def dashboard_state() -> Any | None:
    from kiro_crew.slack.handler import get_dashboard_state

    return get_dashboard_state()


def audit(caller: str, operation: str, outcome: str, resources: str, error: str = "") -> None:
    """One SEL row per decision; a failed write never changes the decision."""
    try:
        sel().log_api_access(
            caller=caller or "unknown",
            operation=operation,
            outcome=outcome,
            source="slack",
            resources=resources,
            error=error,
        )
    except Exception:
        logger.debug("code channel surface SEL write failed", exc_info=True)


def caller_slot_key(state: Any, session_key: str) -> str:
    """The dashboard slot the verified *session_key* belongs to ("" when none)."""
    if state is None or not session_key:
        return ""
    from kiro_crew.dashboard.session_control_parts.caller_access import caller_slot_key as _resolve

    try:
        return _resolve(state, session_key)
    except Exception:
        logger.debug("caller slot resolution failed", exc_info=True)
        return ""


async def binding_for_slot(state: Any, slot_key: str) -> Binding | None:
    """The code channel (or Conductor thread) bound to *slot_key*, when that binding still names it.

    A binding is the caller's only when its session key IS the slot AND the
    channel's Slack link still resolves to that slot: a channel whose session was
    closed and replaced is bound to the replacement, never to the old slot.
    """
    if not slot_key:
        return None
    from kiro_crew.slack.code_channels.binding import bound_slot

    current = store()
    # A Conductor thread's binding is the same record, kept in its own table; an
    # ended one is no conductor any more, so it is never the caller's.
    candidates = await asyncio.to_thread(lambda: (*current.bindings(), *current.thread_bindings()))
    for binding in candidates:
        if binding.thread and binding.ended_at:
            continue
        if binding.session_key != slot_key:
            continue
        slot = bound_slot(state, binding)
        if slot is None or getattr(slot, "key", "") != slot_key:
            continue
        linked = getattr(slot, "_slack_channel", None)
        if isinstance(linked, str) and linked and linked != binding.channel_id:
            continue  # the anchor ts belongs to some other channel's link
        return binding
    return None


#: Channels this process archived, fenced before (and regardless of) the stamp.
_archived_here: set[str] = set()


def fence_archived(channel_id: str) -> None:
    """Treat *channel_id* as archived for the rest of this process."""
    _archived_here.add(channel_id)


def fenced_here(channel_id: str) -> bool:
    """Whether this process archived *channel_id* (stamp written or not)."""
    return channel_id in _archived_here


def unfence(channel_id: str) -> None:
    """The stamp is written: the stored binding is the answer again (an unarchive clears it)."""
    _archived_here.discard(channel_id)


async def is_archived(binding: Binding) -> bool:
    """Whether the channel is archived: fenced here, or stamped on the stored binding.

    A Conductor thread is never archived; the same word answers for a thread that
    has ENDED (``ended_at`` on the stored binding), which is shown nothing more.
    """
    if getattr(binding, "thread", False) is True:
        thread = await asyncio.to_thread(
            store().get_thread_binding, binding.channel_id, binding.anchor_ts
        )
        return bool((thread or binding).ended_at)
    if binding.channel_id in _archived_here:
        return True
    current = await asyncio.to_thread(store().get_binding, binding.channel_id)
    return bool((current or binding).archived_at)


async def fenced_unrecorded(binding: Binding) -> bool:
    """Archived by this process, but the stamp is not on the stored binding yet."""
    if binding.channel_id not in _archived_here:
        return False
    current = await asyncio.to_thread(store().get_binding, binding.channel_id)
    return not (current or binding).archived_at


_SLACK_USER_ID = re.compile(r"[UW][A-Z0-9]+")


def owner_name() -> str:
    """Who "the owner" is, for a refusal: ``the Kiro Crew owner (<@U…>)``.

    The owner is this gateway's configured Slack owner (``slack.owner_id``), the
    one ``is_owner`` checks; a reader can't otherwise tell whether a refusal means
    the channel's, the workspace's or the app's owner.
    """
    try:
        from kiro_crew.slack import handler

        owner = str(getattr(handler, "_owner_id", "") or "")
    except Exception:  # pragma: no cover - the plain wording still holds
        owner = ""
    # Only a well-formed Slack user id becomes a mention: anything else could
    # break out of ``<@…>`` and inject formatting.
    if not _SLACK_USER_ID.fullmatch(owner):
        return "the Kiro Crew owner"
    return f"the Kiro Crew owner (<@{owner}>)"


def workspace_admitted(team_id: str) -> bool:
    """The per-message workspace gate every inbound Slack path applies (fail closed)."""
    if not team_id:
        return False
    try:
        from kiro_crew.platform import current_context

        return bool(current_context().slack_gate.check_message_origin(team_id))
    except Exception:
        logger.debug("workspace origin check failed", exc_info=True)
        return False


async def outbound_permitted() -> bool:
    """Whether the ``channels`` policy lets this gateway write to Slack."""
    from kiro_crew.messaging.identity import channel_outbound_permitted

    return await channel_outbound_permitted("slack")


def _caller_slack_permitted_sync(caller: str) -> bool:
    from kiro_crew.platform.context import PlatformCompositionError
    from kiro_crew.platform.governance_profiles import governance_permits

    try:
        decision = governance_permits(
            "channels", "slack", session_key=caller, log_warning=False, fail_closed=True
        )
        permitted = bool(getattr(decision, "permitted", False))
    except PlatformCompositionError:
        raise
    except Exception:
        logger.warning("code channel: caller Slack policy unreadable", exc_info=True)
        permitted, decision = False, None
    if not permitted:
        try:
            sel().log_governance_decision(
                session_key=caller,
                tool_name="code_channel:slack",
                scope="channels",
                item="slack",
                outcome="denied",
                rule=getattr(decision, "rule", ""),
                layer=getattr(decision, "layer", ""),
                reason=getattr(decision, "reason", "") or "policy unreadable",
            )
        except Exception:
            logger.debug("code channel caller deny audit failed", exc_info=True)
    return permitted


async def caller_slack_permitted(caller: str) -> bool:
    """Whether the ``channels`` policy lets the CALLING session use Slack (fail closed).

    :func:`outbound_permitted` asks for the gateway (host) profile; a tool call
    acts for the session that asked for it, so its own profile must admit Slack
    too. Off the loop, on the governance executor (profile file I/O).
    """
    from kiro_crew.executors import governance_executor

    return await asyncio.get_running_loop().run_in_executor(
        governance_executor(), _caller_slack_permitted_sync, caller
    )


def channel_policy_refusal(
    channel_id: str, *, operation: str, caller: str, audit: bool = True
) -> str:
    """Why the channel policy refuses *channel_id* (``""`` when it admits it).

    The per-channel ceiling (``allowed_channel_ids``, tightest wins) every
    inbound path and write applies; audited by the policy seam unless *audit* is
    False (a caller that records the refusal itself). Fails closed: a policy that
    can't be read refuses.
    """
    from kiro_crew.slack.channel_policy import channel_refusal

    try:
        return channel_refusal(
            channel_id, operation=operation, caller=caller or "slack", audit=audit
        )
    except Exception:
        logger.warning("code channel %s: channel policy unreadable", channel_id, exc_info=True)
        return "channel policy unreadable"


def display_text(text: str, *, mentions: bool = True) -> str:
    """Text for a code-channel surface, through the shared outbound display sink.

    The only ``display_safe_for`` call in a code channel (``wrapup`` delegates
    here), so code-channel text is never sanitized two ways: control comments
    stripped, display-form credential and exfiltration redaction through the
    active platform context (an installation's own patterns apply), and, with
    *mentions*, Slack's mention grammar defanged. ``mentions=False`` is for text
    no Slack message parses (a dashboard transcript row).

    The channel output seam (``redaction_seams.CHANNELS``): with the owner's
    redaction setting off the credential pass stands down and the text stays as
    written. A caller whose result reaches a sink that stays redacted (an SEL row)
    calls it inside ``redaction_switch.always_scan``.
    """
    from dataclasses import replace

    from kiro_crew.messaging.renderer import display_safe_for
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.slack.transport import SLACK_CAPABILITIES

    capabilities = (
        SLACK_CAPABILITIES if mentions else replace(SLACK_CAPABILITIES, mention_grammars=False)
    )
    with redaction_seams.output_seam(redaction_seams.CHANNELS):
        return display_safe_for(text, capabilities, redactor=redact_via_context)


def policy_gated_handlers() -> tuple[tuple[Any, int], ...]:
    """Every Slack action/interaction handler of the code channel, with how many
    :func:`channel_policy_refusal` calls it makes: one before any side effect and
    one at its commit point, after the awaits a policy change can land during.

    ``tools.run_tool`` checks once, after its own awaits and just before the tool
    runs; ``commands.sync_commands`` at entry and again after its lock and read,
    before the ``gh`` probe. Every Slack write after that meets the
    policy again in the clients (``SurfaceClient._call`` for ``agents.*``,
    ``RealSlackClient``'s ``require_channel`` for ``chat.*``). A slash command's turn
    runs through ``routing.deliver_directed``, which checks before a session is
    bound and again right before the turn (whose admission prepares the
    worktree). ``_bind_channel`` (also reached by a new channel's creation)
    checks before it cuts the worktree and before it binds the session. The
    only writes outside both clients are a slash
    command's fixed-text replies to its own invoker (``response_url``) and the
    Approval mode confirmation's fixed line that replaces the clicker's own private
    message (``approval_picker._settle_confirm``, which asks the same ``channels``
    policy first). A new
    handler belongs on this list; its test
    (``test_every_policy_gated_handler_checks_at_entry_and_at_its_commit_point``)
    holds the counts.

    The owner controls (the agent picker's select and ``/kirocrew agent``, the
    Approval mode select and ``/kirocrew approval``, "Trust this channel", a worker
    card's buttons) all enter through ``agent_picker.authorize`` and commit
    through ``agent_picker._sync_gates``, so those two carry the guard for all of
    them; ``test_every_owner_control_meets_the_policy_at_entry_and_commit``
    holds that every control reaches both. Their routers
    (``interactions.dispatch``, ``worker_approvals.dispatch_card_click``) pair the
    ``channels`` gate with ``channel_refusal``, the inbound-gate ratchet's form
    (``test_every_slack_inbound_gate_also_asks_the_channel`` holds them), so they
    are not counted here. A change to Normal and a worker card's Reject only take
    a grant away: Normal is never held back at its commit, a Reject is.
    """
    from kiro_crew.slack.code_channels import (
        actions,
        agent_picker,
        commands,
        routing,
        tools,
        worker_approvals,
        worker_stop,
        wrapup,
    )

    return (
        (agent_picker.authorize, 1),  # every owner control's entry
        (agent_picker._sync_gates, 1),  # every owner control's commit fence
        (worker_approvals.handle_click, 1),  # a worker card's Reject at its commit
        (worker_approvals.relay, 1),  # a worker's card, right before it posts
        # /summarize, /wrap-up, /create-pr and the bar's Create PR (handle_slash and
        # the action both run their gates and effects through run_command)
        (commands.run_command, 2),
        (routing.deliver_directed, 2),  # the bind, then the turn a command runs
        (routing._refuse_bind_if_policy_refuses, 1),  # in _bind_channel: cut, then session
        (wrapup.handle_archive_click, 3),  # the Archive button (and its recovery)
        (wrapup._post_wrap_up, 2),  # the wrap-up message (tool and /wrap-up fallback)
        (tools._run_tool, 1),  # every agent tool, incl. the context bar
        (commands.sync_commands, 2),  # the channel's command set, at turn start
        # Every channel button's entry (the context bar's and the Workers tab's)
        (actions.admit, 1),
        # The Workers tab's Stop: its last await, then its synchronous final gate
        (worker_stop._handle, 1),
        (worker_stop._channel_still_admitted, 1),
    )


async def write_refusal(
    channel_id: str,
    binding: Binding | None = None,
    *,
    activation: bool = False,
    scope: Callable[[], bool] | None = None,
) -> str:
    """THE write gate for this package's Slack writes: ``""`` when one may go out NOW.

    Otherwise why not: ``channels_policy`` (the ``channels`` governance policy
    denies Slack), ``archived``, ``stopped`` (:func:`channel_stopped`: a Stop of
    the channel's turn, or of the work this context admitted), with *activation* (needs
    *binding*) ``rebound`` (the channel is bound to another session now) or
    ``channel_off`` (code channels are off, the code channel or its origin is
    Off or in Review, or the config cannot be read), or
    ``out_of_scope`` (*scope*, the board's scope check for a write that carries
    worker content).

    Its one await, the policy read, comes FIRST and every other condition is read
    after it synchronously, so a caller that sends right after awaiting this has
    no await between the decision and the write: nothing that changes meanwhile
    (a policy deny, an archive, a Stop, an Off) can slip through.
    """
    if not await outbound_permitted():
        return "channels_policy"
    return write_refusal_now(channel_id, binding, activation=activation, scope=scope)


def write_refusal_now(
    channel_id: str,
    binding: Binding | None = None,
    *,
    activation: bool = False,
    scope: Callable[[], bool] | None = None,
) -> str:
    """:func:`write_refusal` without the policy read (it must run just before). Fails closed."""
    return _fences_now(
        channel_id, binding, stop=True, activation=activation, scope=scope, toggle=activation
    )


async def act_refusal(
    channel_id: str,
    binding: Binding | None,
    *,
    team: str | None = None,
    stop: bool = True,
    scope: Callable[[], bool] | None = None,
) -> str:
    """THE gate for an inbound side effect: ``""`` when it may happen NOW.

    For what this package does on Slack's behalf after an await: starting a
    turn (a canvas comment's feedback, a context-bar click's command), marking
    canvas comments seen, arming a wrap-up. The same fences as
    :func:`write_refusal` with the inbound policy in place of the outbound one:
    ``channels_policy`` (the ``channels`` policy denies inbound Slack),
    ``workspace`` (*team* is not an admitted workspace), ``channel_policy``
    (the per-channel ceiling refuses the channel), ``archived``,
    ``rebound`` (the channel is bound to another session now), ``stopped``
    (with *stop*: :func:`channel_stopped`, for what nobody asked for just now; a
    person's click passes ``stop=False``), ``channel_off`` (code channels are
    off, or the channel or its origin is Off or in Review) or ``out_of_scope``.

    Same shape as :func:`write_refusal`: the one await first, everything else
    read synchronously after it, so the caller acts right after with no await
    between. A refused item is left as it was (not routed, not marked seen).
    """
    from kiro_crew.messaging.identity import channel_inbound_permitted
    from kiro_crew.slack.channel_policy import channel_refusal

    channel = channel_id
    try:
        # The pair every Slack inbound gate makes: the channels ceiling and the
        # per-channel one, read again (its entry gate audited the first read).
        if not (
            await channel_inbound_permitted("slack") and not channel_refusal(channel, audit=False)
        ):
            return "channel_policy" if channel_refusal(channel, audit=False) else "channels_policy"
    except Exception:
        logger.debug("code channel %s: inbound policy read failed", channel_id, exc_info=True)
        return "error"
    try:
        if team is not None and not workspace_admitted(team):
            return "workspace"
    except Exception:
        return "error"
    return _fences_now(channel_id, binding, stop=stop, activation=True, scope=scope, toggle=True)


def _fences_now(
    channel_id: str,
    binding: Binding | None,
    *,
    stop: bool,
    activation: bool,
    scope: Callable[[], bool] | None,
    toggle: bool = False,
) -> str:
    """The synchronous fences both gates read after their one await. Fails closed."""
    try:
        if archived_now(channel_id, binding):
            return "archived"
        if toggle and binding is not None and _rebound(binding):
            return "rebound"
        if stop and channel_stopped(channel_id):
            return "stopped"
        if activation:
            from kiro_crew.slack.code_channels.binding import code_channels_on, live_config

            cfg = live_config()  # read now, after the policy await
            if binding is None or cfg is None:
                return "channel_off"
            if toggle and not code_channels_on(cfg):
                return "channel_off"
            if not channel_admits(cfg, binding):
                return "channel_off"
        if scope is not None and not scope():
            return "out_of_scope"
    except Exception:
        logger.debug("code channel %s: write gate failed", channel_id, exc_info=True)
        return "error"
    return ""


def _rebound(binding: Binding) -> bool:
    """The channel's binding as stored now names another session (or is gone)."""
    loaded = store().loaded_bindings()
    if loaded is None:
        return False  # not loaded: unknown here, as for the archive stamp
    for current in loaded:
        if current.channel_id == binding.channel_id:
            return current.session_key != binding.session_key
    return True


def archived_now(channel_id: str, binding: Binding | None = None) -> bool:
    """Archived by this process, or stamped on the binding as it stands now.

    The stamp is read from the store's loaded bindings (in memory, no disk),
    not only from the caller's copy, which may predate the archive: the
    in-process fence is lifted once the stamp is written.
    """
    if channel_id in _archived_here or (binding is not None and binding.archived_at):
        return True
    for loaded in store().loaded_bindings() or ():
        if loaded.channel_id == channel_id:
            return bool(loaded.archived_at)
    return False


def channel_admits(cfg: Any, binding: Binding) -> bool:
    """The code channel and its origin admit the bot (off or review mode refuse).

    The same rule the message path and the slash commands apply, so an operator
    who turns the bot off in either is obeyed by the agent's own writes too.
    """
    from kiro_crew.slack.code_channels.routing import _origin_of, channel_and_origin_permit

    channel = binding.channel_id
    return channel_and_origin_permit(cfg, channel, _origin_of(channel, binding, None))


# ── The Stop fence ────────────────────────────────────────────────────────
#
# One fence for every Stop of a code channel (Slack's native Stop and ``!stop``
# both go through ``routing._stop_bound``, which calls :func:`mark_stopped`). A
# Conductor thread's ``!stop`` (``thread_stop_gate.decide``) marks the thread's
# room key instead, which its board's writes are fenced under.
# A stop gets the next number of one process-wide sequence. A turn records the
# sequence at its start, and a tool call or wrap-up records it when admitted
# (:func:`admit`, a context variable that every await below it inherits). Work
# admitted before a later stop of its channel writes nothing more to Slack:
# ``SurfaceClient._call`` re-checks right before every send.
#
# A Stop stops the helper agents' running turns too, but holds nothing, so they
# can run again and the board keeps following them. So the board's own passes (:func:`own_pass`: the workspace refresh and its
# watch) are fenced by the admission alone: one in flight at the press writes
# nothing more and arms one re-publish in a clean context (``board.settle``),
# and the next helper-agent event republishes too: the board and its needs-you
# alerts.

_stop_seq = 0
_stopped_at: dict[str, int] = {}
_turn_started_at: dict[str, int] = {}
_ADMITTED: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "code_channel_admitted", default=None
)
_OWN_PASS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "code_channel_own_pass", default=False
)


class _Pass:
    """A running pass, and the unbound channels adopted since it began."""

    def __init__(self) -> None:
        self.adopted: set[str] = set()


#: Weak: a pass goes with the last context that runs in it (a task it started included).
_passes: weakref.WeakSet[_Pass] = weakref.WeakSet()
_PASS: contextvars.ContextVar[_Pass | None] = contextvars.ContextVar(
    "code_channel_adoption_pass", default=None
)


@contextlib.contextmanager
def adoption_pass() -> Iterator[None]:
    """Run the block as a pass that :func:`adopted_since_pass` can call out of date."""
    began = _Pass()
    _passes.add(began)
    mark = _PASS.set(began)
    try:
        yield
    finally:
        _PASS.reset(mark)


def mark_adopted(channel_id: str) -> None:
    """*channel_id* is being adopted (again): refusals the running passes bring are stale."""
    for running in _passes:
        running.adopted.add(channel_id)


def adopted_since_pass(channel_id: str) -> bool:
    """Whether *channel_id* was adopted after this context's pass began (a session
    replaced on a channel that stayed bound is no adoption). False outside a pass."""
    current = _PASS.get()
    return current is not None and channel_id in current.adopted


@contextlib.contextmanager
def own_pass() -> Iterator[None]:
    """Run the block as a pass that is no turn (the board's, the comment poll's;
    see :func:`channel_stopped`)."""
    mark = _OWN_PASS.set(True)
    try:
        with adoption_pass():
            yield
    finally:
        _OWN_PASS.reset(mark)


@contextlib.contextmanager
def outside_passes() -> Iterator[None]:
    """Run the block outside any pass, admission or send fence of the caller.

    For a route that may start a turn: the turn's task copies this context, and
    it must be fenced by its own start only, never by the pass that routed it.
    """
    marks = (_OWN_PASS.set(False), _ADMITTED.set(None), _SEND_FENCE.set(None))
    outer = _PASS.set(None)
    try:
        yield
    finally:
        _PASS.reset(outer)
        _SEND_FENCE.reset(marks[2])
        _ADMITTED.reset(marks[1])
        _OWN_PASS.reset(marks[0])


def mark_stopped(channel_id: str) -> None:
    """A person stopped *channel_id*: work admitted before now writes nothing."""
    global _stop_seq
    _stop_seq += 1
    _stopped_at[channel_id] = _stop_seq


def _stopped_since(channel_id: str, mark: int) -> bool:
    return _stopped_at.get(channel_id, 0) > mark


def admit() -> contextvars.Token[int | None]:
    """Admit the work in this context at the current stop sequence.

    Nested admissions keep the outer mark, so a stop between an outer and an
    inner admission is never forgotten. Pass the token to :func:`release`.
    """
    current = _ADMITTED.get()
    return _ADMITTED.set(_stop_seq if current is None else current)


def release(token: contextvars.Token[int | None]) -> None:
    _ADMITTED.reset(token)


def admitted_work_stopped(channel_id: str) -> bool:
    """Whether the work this context admitted was stopped since, for *channel_id*."""
    mark = _ADMITTED.get()
    return mark is not None and _stopped_since(channel_id, mark)


def commit_if_not_stopped(channel_id: str) -> bool:
    """The one commit point: whether the work in this context may commit now.

    Called synchronously right before every side effect that follows an await
    (a Slack send, a store or record write, a status hold), with no await
    between it and the write. Admitted work commits only while its channel is
    not stopped; work nobody admitted (a person's click, a background pass) is
    never fenced. ``test_slack_code_channel_commit_point.py`` holds every
    handler module to it.
    """
    if _ADMITTED.get() is None:
        return True
    return not channel_stopped(channel_id)


_SEND_FENCE: contextvars.ContextVar[Callable[[], str] | None] = contextvars.ContextVar(
    "code_channel_send_fence", default=None
)


@contextlib.contextmanager
def send_fence(refusal: Callable[[], str]) -> Iterator[None]:
    """Ask *refusal* at the client's commit point of every send in the block.

    *refusal* is synchronous: ``""`` admits, anything else is the code the send
    is refused with. ``SurfaceClient._call`` reads it after its outbound await,
    right before the send, so an Off or Review, a rebind or a scope change that
    lands while a site's own gate's await or the client's runs is still seen.
    Nested fences all apply, outer first.
    """
    outer = _SEND_FENCE.get()

    def both() -> str:
        return (outer() if outer is not None else "") or refusal()

    mark = _SEND_FENCE.set(both)
    try:
        yield
    finally:
        _SEND_FENCE.reset(mark)


def send_refusal_now() -> str:
    """The block's :func:`send_fence` answer now (``""`` with none). Fails closed."""
    fence = _SEND_FENCE.get()
    if fence is None:
        return ""
    try:
        return str(fence() or "")
    except Exception:
        logger.debug("code channel send fence failed", exc_info=True)
        return "error"


async def note_turn_start(binding: Binding, _event: Any) -> None:
    """A turn hook: the channel's new turn is not stopped by an earlier Stop."""
    _turn_started_at[binding.channel_id] = _stop_seq


def channel_stopped(channel_id: str) -> bool:
    """Whether Slack's Stop silenced a turn of *channel_id* that is still unwinding.

    Slack's rule after ``agent_session_stopped``: no further posts and no
    ``agents.*`` calls for that context -- the stopped turn and the work it
    admitted. True when the stop fence says the current turn or the admitted
    work was stopped, or a thread-session fence scope for the channel is
    stopped. In the board's own pass (:func:`own_pass`) only the admitted work
    counts: that pass is no turn of the channel, and the helper agents it shows
    can run again after a Stop.
    """
    if admitted_work_stopped(channel_id):
        return True
    if _OWN_PASS.get():
        return False
    started = _turn_started_at.get(channel_id)
    if started is not None and _stopped_since(channel_id, started):
        return True
    try:
        from kiro_crew.slack.agent_sessions import fence

        live = getattr(fence, "_LIVE", ())
        return any(s.channel == channel_id and s.stopped for s in list(live))
    except Exception:
        return False


def push_slots(state: Any) -> None:
    push = getattr(state, "push_slots_update", None)
    if callable(push):
        try:
            push()
        except Exception:
            logger.debug("slots push failed", exc_info=True)
