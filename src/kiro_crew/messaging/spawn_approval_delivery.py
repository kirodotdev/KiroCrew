"""Channel-side delivery for the host spawn-approval prompt — one seam, every channel.

The single host-wide ``SubagentManager`` owns ONE ``on_spawn_approval`` callback,
built in ``slack/gateway_runtime/subagent_wiring.py``, whose own surfaces are a Slack
owner DM and the dashboard. Neither one can be answered by the person who started a spawn from a
Telegram (or any other) channel conversation, and the gate refuses such a spawn
fast with ``no_approval_surface`` rather than parking it to the reaper's
deadline. The prompt belongs on the ORIGINATING channel's own inline keyboard,
which each channel already renders for mid-run tool prompts but which the host
spawn gate cannot reach by itself — the driver's per-turn ``decider`` is wired to
the main-agent tool ladder, not to this callback.

This module is that reach: a process-global registry a channel dispatcher
registers a delivery hook into, keyed by the channel namespace it owns
(``telegram``, ``slack``, …). The spawn-approval callback consults it FIRST,
given the spawn's ``parent_session_key``, and:

* a hook returning ``True``/``False`` is the user's in-channel decision — run or
  reject — and the callback returns it verbatim, as it does the host decline
  :func:`unpressed_wait_answer` gives for a wait that elapsed unpressed;
* a hook returning ``None`` means "this channel is registered but could not
  surface the prompt for THIS session" (an unroutable key, a send that failed),
  so the callback falls through to the existing Slack-DM/dashboard path exactly
  as before;
* no hook registered for the session's channel is the same fall-through.

Why a registry keyed by channel namespace rather than by ``parent_session_key``:
a channel runs one dispatcher for the whole process, and the session's channel is
already recoverable from its key prefix (``messaging.link.channel_namespace_of``),
which is the authoritative classifier the rest of the system uses. Keying by the
full session key would need the gate to know every live session, which is exactly
the coupling the seam exists to avoid.

In memory only, deliberately, and modelled on ``messaging/session_trust.py``: a
delivery hook is a live object on a running dispatcher, so a registration that
survived a restart would name a dispatcher that is already gone. The registry
dies with the process; a channel re-registers on its next startup.

``messaging`` may not import a channel package, so the hook is a plain async
callable the channel supplies — the same inversion ``session_trust`` uses to let
a Slack widget write a grant a Telegram turn can read.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
from kiro_crew.messaging.identity import channel_inbound_permitted
from kiro_crew.messaging.link import channel_namespace_of
from kiro_crew.subagent_host_decision import HostSpawnDecision

logger = logging.getLogger(__name__)

#: A channel's spawn-approval delivery hook.
#:
#: ``async def(request_id, description, parent_session_key)`` returning
#: ``bool | HostSpawnDecision | None`` — the SAME three arguments the host
#: ``SpawnApprovalCallback`` receives, so a channel can post its prompt and await
#: the press without the seam reshaping anything.
#: ``True``/``False`` is the user's decision; a ``HostSpawnDecision`` is a wait
#: that elapsed unpressed (:func:`unpressed_wait_answer`); ``None`` means "not
#: surfaced here, fall through" (see the module docstring).
SpawnApprovalDeliveryHook = Callable[[str, str, str], Awaitable["bool | HostSpawnDecision | None"]]

#: Channel namespace (``telegram``, ``slack``, …) -> its live delivery hook. One
#: dispatcher per channel per process, so a namespace maps to at most one hook.
#: In memory only: a hook is a live object on a running dispatcher.
_HOOKS: dict[str, SpawnApprovalDeliveryHook] = {}

#: The calls a workflow start's prompt begins with (``spawn_approval_reason``'s *tool*).
_WORKFLOW_START_CALLS = ("workflow_run(", "workflow_rerun_subtree(")


def prompt_heading(description: "str | None") -> str:
    """The question a channel's prompt asks above *description*.

    A workflow the model starts or reruns asks through this prompt too
    (``dashboard/handlers/workflow_start_ask.py``), and its description begins with
    its call, so its card asks for a workflow start rather than a sub-agent spawn.
    """
    if (description or "").startswith(_WORKFLOW_START_CALLS):
        return "Approve workflow start?"
    return "Approve sub-agent spawn?"


def register_channel_delivery(channel: str, hook: SpawnApprovalDeliveryHook) -> None:
    """Register *hook* as the spawn-approval delivery surface for *channel*.

    *channel* is a channel namespace (``telegram``), the same token
    :func:`channel_namespace_of` returns for that channel's session keys — that is
    what lets :func:`resolve_channel_delivery` find the hook from a bare
    ``parent_session_key``. Idempotent by construction: a channel that restarts
    replaces its own prior hook, so a stale registration can never shadow the live
    dispatcher.
    """
    if not channel:
        return
    _HOOKS[channel] = hook


def unregister_channel_delivery(
    channel: str, hook: "SpawnApprovalDeliveryHook | None" = None
) -> None:
    """Drop *channel*'s delivery hook (idempotent).

    Called on a channel's shutdown so the gate stops routing to a dispatcher that
    is going away. Absent-key safe: a channel that failed to start never
    registered, and its shutdown path still calls this.

    *hook* is the registration the caller believes it owns, and supplying it makes
    this a COMPARE-AND-DROP. Two dispatcher lifetimes can overlap: a restart
    registers the replacement hook (``register_channel_delivery`` replaces the
    slot) before the OLD client's close callback runs, and an unconditional pop
    there removes the LIVE replacement — leaving the channel with no delivery
    surface at all, which the gate reads as "fall through to Slack/dashboard" for
    every later spawn until the next restart. Comparing first makes a stale close
    a no-op. Equality rather than identity because the registered hook is a bound
    method: each ``dispatcher.deliver_spawn_approval`` attribute access mints a new
    object, and two of them compare equal exactly when they name the same method on
    the same dispatcher, which is the question being asked here.

    Omitted, the drop stays unconditional for a caller holding no handle on its own
    registration.
    """
    if hook is not None and _HOOKS.get(channel) != hook:
        return
    _HOOKS.pop(channel, None)


def resolve_channel_delivery(parent_session_key: str) -> "SpawnApprovalDeliveryHook | None":
    """The delivery hook whose channel owns *parent_session_key*, or ``None``.

    ``None`` when the key is unowned (the CLI spawns with no parent), sits in a
    non-channel namespace (``dashboard:``, ``cron:``, ``subagent:``), or its
    channel has registered no hook. The caller treats every ``None`` the same way:
    fall through to the Slack-DM/dashboard path.
    """
    channel = channel_namespace_of(parent_session_key)
    if not channel:
        return None
    return _HOOKS.get(channel)


async def deliver_spawn_approval(
    request_id: str, description: str, parent_session_key: str
) -> "bool | HostSpawnDecision | None":
    """Offer the spawn prompt to the originating channel; ``None`` = fall through.

    Consulted FIRST by the host spawn-approval callback. Returns the channel's
    ``True``/``False`` decision, or the host decline of a wait that elapsed
    unpressed, when a hook answered, or ``None`` when no hook is registered for
    the session's channel, the operator's ``channels`` governance ceiling denies
    that channel, or the hook itself returned ``None`` (it could not surface the
    prompt here). A hook that RAISES is contained and read as
    ``None``: a channel-delivery bug must degrade to the existing fallback, never
    turn a spawn the operator could still answer on Slack/dashboard into a hard
    failure.

    The ceiling is checked HERE rather than inside each hook, because every hook
    posts an interactive prompt whose answering press arrives INBOUND on the same
    channel, and a denied channel drops that press (only an explicit reject is
    exempt on a channel's callback path). A prompt posted under a deny is
    unanswerable, so its deny-by-default wait elapses and the host gate reads the
    elapsed wait as a refusal the operator never made. One check at the routing
    layer that already resolves the channel gates every present and future hook;
    a copy inside each dispatcher would be the same authority duplicated per
    implementation, and the next hook written without it reopens the hole.

    It runs AFTER hook resolution, so a key in a non-channel namespace
    (``dashboard:``, ``cron:``) or a ``unified`` DM bucket — neither of which
    names a governed channel — falls through without asking the profile store
    about a channel type that does not exist.

    The check before the prompt covers only half the window, because the gate holds
    a spawn for as long as its approval takes and a deny can land while the prompt
    is already pending. :func:`unpressed_wait_answer` is the other half: a hook
    whose wait elapsed with no press asks it what that means, and gets ``None``
    rather than a decline once the channel is denied.
    """
    hook = resolve_channel_delivery(parent_session_key)
    if hook is None:
        return None
    channel = channel_namespace_of(parent_session_key)
    if not await channel_inbound_permitted(channel):
        logger.info(
            "Spawn-approval channel delivery skipped on %s for %s; the channel is "
            "denied by channels governance policy, so the prompt would be "
            "unanswerable there",
            channel,
            request_id,
        )
        return None
    try:
        return await hook(request_id, description, parent_session_key)
    except Exception:
        # The surface, not the key: the channel is what an operator acts on, and a
        # raw session key can carry the peer's platform id. The request id is named
        # too so this seam-level warning matches the granularity of the
        # dispatcher-level one (which also logs the ``rid``) when both fire.
        logger.warning(
            "Spawn-approval channel delivery failed on %s for %s; falling through "
            "to the Slack/dashboard path",
            channel_namespace_of(parent_session_key) or "unknown",
            request_id,
            exc_info=True,
        )
        return None


#: The head of an owner question's request id: a channel's press handler reads it to leave a
#: press by anyone but the owner unanswered, so another member's Deny is not the owner's No.
OWNER_QUESTION_PREFIX = "owner:"
#: What a channel's owner question answers when its wait elapsed with no press: nobody
#: said no, so it is not a deny.
OWNER_NO_PRESS = "no_press"
#: A channel's owner question: ``async def(request_id, text, session_key, on_posted=None)``,
#: ``True`` when the channel's owner approved, ``False`` for a deny, :data:`OWNER_NO_PRESS`
#: for a wait that elapsed unpressed, ``None`` when it could not be shown there.
#: ``on_posted()`` is called once, when the prompt is in the conversation.
OwnerQuestionHook = Callable[..., Awaitable["bool | str | None"]]


def owner_answer_of(answer: Any) -> "bool | str | None":
    """A spawn prompt's answer read as an owner question's: a host decision (its wait
    elapsed with nobody pressing, ``unpressed_wait_answer``) is :data:`OWNER_NO_PRESS`."""
    if answer is None:
        return None
    if isinstance(answer, HostSpawnDecision):
        return OWNER_NO_PRESS
    return answer is True


def owner_question_surface(session_key: str) -> "OwnerQuestionHook | None":
    """The owner-question prompt of the channel that owns *session_key*, or ``None``.

    The same registration as the spawn prompt, so no second registry can drift from the
    first: a channel whose spawn hook is defined next to a ``deliver_owner_question(self,
    request_id, text, session_key)`` (its dispatch module) asks owner questions with the
    same keyboard, bound to the same dispatcher.
    """
    import functools
    import sys

    hook = resolve_channel_delivery(session_key)
    owner = getattr(hook, "__self__", None)
    func = getattr(hook, "__func__", None)
    module = sys.modules.get(getattr(func, "__module__", "") or "")
    ask = getattr(module, "deliver_owner_question", None)
    if owner is None or not callable(ask):
        return None
    return functools.partial(ask, owner)


async def deliver_owner_question(
    request_id: str,
    text: str,
    session_key: str,
    on_posted: "Callable[[], None] | None" = None,
) -> "bool | str | None":
    """Ask the channel's owner *text* in the conversation of *session_key*.

    ``True`` for the owner's approve, ``False`` for a deny, :data:`OWNER_NO_PRESS` for a
    wait that elapsed with no press, ``None`` when there is no prompt for that channel, the
    ``channels`` ceiling denies it (a press could not come back), or the prompt failed.
    *on_posted* is called when the prompt is posted: until then nobody has been asked.
    """
    ask = owner_question_surface(session_key)
    if ask is None:
        return None
    channel = channel_namespace_of(session_key)
    if not await channel_inbound_permitted(channel):
        return None
    try:
        answer = await ask(request_id, text, session_key, on_posted=on_posted)
    except Exception:
        logger.warning(
            "Owner question on %s for %s failed", channel or "unknown", request_id, exc_info=True
        )
        return None
    if answer is None or answer == OWNER_NO_PRESS:
        return answer
    return answer is True


async def unpressed_wait_answer(channel: str, request_id: str) -> "HostSpawnDecision | None":
    """What a hook answers when its deny-by-default wait elapsed UNPRESSED.

    A host decline with ``DENY_CAUSE_APPROVAL_TIMEOUT`` — a real deny-by-default the
    operator declined to answer, which the spawn gate records as the host's — while
    *channel* is still permitted, and ``None`` (fall through) once the operator's
    ``channels`` ceiling denies it.

    :func:`deliver_spawn_approval` consults the ceiling BEFORE a hook posts, so a
    channel already denied is never prompted. This is the rest of that window: the
    gate holds a spawn for as long as its approval takes, so a deny can land while
    the prompt is pending. From that moment the channel's callback path drops the
    answering press — every press except an explicit reject — so the prompt is no
    longer answerable, the wait elapses, and a decline would hand the host gate a
    refusal the operator never made. A deny withholds the channel; it does
    not vote in the operator's name.

    The split of duties is why this is a seam function a hook calls rather than
    something either side does alone. Only the hook can know its wait elapsed with
    no press: the decision arrives as a bool, and the cause behind it
    (``last_deny_cause``, see :data:`~kiro_crew.messaging.driver.ApprovalDecider`)
    is the channel decider's own. Only the seam should decide what that fact MEANS,
    because that reading is the ceiling's authority and belongs in one place for
    every channel rather than copied per dispatcher.

    A hook that answers a bare ``False`` without calling this keeps today's
    behaviour. That is the conservative direction on purpose: the seam cannot tell
    such a ``False`` apart from a press, and reading a press as unpressed would
    turn an operator's explicit reject into a fall-through that re-offers the spawn
    they just refused.
    """
    if await channel_inbound_permitted(channel):
        return HostSpawnDecision(False, DENY_CAUSE_APPROVAL_TIMEOUT)
    logger.info(
        "Spawn-approval prompt on %s for %s went unanswered and the channel is now "
        "denied by channels governance policy; falling through to the "
        "Slack/dashboard path rather than reporting a deny the operator never made",
        channel,
        request_id,
    )
    return None


def clear_channel_delivery_hooks() -> None:
    """Drop every registered hook. For test isolation and a full gateway teardown."""
    _HOOKS.clear()
