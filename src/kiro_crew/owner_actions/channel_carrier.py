"""The channel carrier: an owner action asked on the messaging channel the chat came from.

A chat on a channel (Telegram, Discord) has no cards. The channel's own owner prompt asks
instead: the spawn-approval delivery seam, widened to an owner question
(``messaging.spawn_approval_delivery.deliver_owner_question``), posts core's line with an
Approve and a Deny button that only the channel's owner can press, and no standing Trust.
A channel that registered no such prompt cannot ask (``no_approval_surface``); a secret is
never typed into a channel.

The prompt's wait is the channel's own, so the request does not hold the question: a task
runs it and settles the request with what the owner pressed. A wait that elapsed with no
press is ``owner_no_answer``, never the owner's no. A yes resolves the facts again
and acts only on the ones the prompt showed (``facts_changed`` otherwise).
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
from typing import Any, Callable, Optional

from kiro_crew.owner_actions import callers, notes
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import VIA_CHANNEL_PREFIX, Answerer
from kiro_crew.owner_actions.request_kinds import BadRequest, spec_of

logger = logging.getLogger(__name__)

#: What a tool that stops waiting hears: a channel's prompt lasts only as long as that
#: channel keeps one, minutes where the dashboard's card stays an hour.
NO_ANSWER_YET = (
    "The owner has not answered yet. The prompt on the channel expires after a few minutes, "
    "and nothing is done once it has; ask again then."
)
#: How long :meth:`ChannelCarrier.ask` waits for the channel to say the prompt is posted.
#: A post still in flight then counts as asked: it may yet appear.
POST_ACK_SECS = 30.0
#: What the tool hears when the channel's prompt expired unanswered.
PROMPT_EXPIRED = "The owner did not answer the channel's prompt in time, so nothing was done."
#: The longest owner question, HTML-escaped, a channel is asked: under Discord's 2,000
#: characters and Telegram's 4,096 with the prompt's own lines, so no channel cuts the
#: question and keeps its buttons. A longer one is not asked on a channel at all.
MAX_LINE_CHARS = 1500


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


class ChannelCarrier:
    """Asks on the asking conversation's own channel, through its owner prompt."""

    name = "channel"
    no_answer = NO_ANSWER_YET

    def serves(self, chat: callers.AskingChat) -> bool:
        return chat.kind == callers.CHANNEL and bool(chat.session_key)

    async def ask(self, state: Any, req: flow.OwnerRequest) -> bool:
        from kiro_crew.messaging.spawn_approval_delivery import owner_question_surface

        if owner_question_surface(req.session_key) is None:
            return False
        if len(html.escape(req.line)) > MAX_LINE_CHARS:
            # The owner must see every fact before a button can approve it.
            return False
        loop = asyncio.get_running_loop()
        posted: asyncio.Future[None] = loop.create_future()

        def on_posted() -> None:
            if not posted.done():
                posted.set_result(None)

        req.pending = loop.create_task(self._answer(state, req, on_posted))
        # Asked only once the prompt is in the conversation: a post that fails or is
        # refused asked nobody.
        await asyncio.wait(
            {req.pending, posted}, timeout=POST_ACK_SECS, return_when=asyncio.FIRST_COMPLETED
        )
        if posted.done() or not req.pending.done():
            return True
        return req.pending.result()

    async def standing(self, state: Any, req: flow.OwnerRequest) -> Optional[flow.OwnerRequest]:
        del state, req
        return None

    async def _answer(
        self, state: Any, req: flow.OwnerRequest, on_posted: Callable[[], None]
    ) -> bool:
        """Wait for the press and act on it; ``False`` when the prompt could not be shown."""
        from kiro_crew.messaging.link import channel_namespace_of
        from kiro_crew.messaging.spawn_approval_delivery import (
            OWNER_NO_PRESS,
            deliver_owner_question,
        )

        try:
            pressed = await deliver_owner_question(
                req.id, req.line, req.session_key, on_posted=on_posted
            )
        except Exception:  # noqa: BLE001 - a prompt that failed is one that did not ask
            logger.warning("owner action prompt failed on its channel", exc_info=True)
            pressed = None
        if pressed is None:
            flow.settle(
                state,
                req.id,
                flow.outcome(flow.REFUSED, req.kind, req.id, code=flow.NO_APPROVAL_SURFACE),
            )
            return False
        if pressed == OWNER_NO_PRESS:
            # The prompt's wait elapsed with no press: nobody said no, and the prompt is
            # gone, so nothing will act on it.
            flow.settle(
                state,
                req.id,
                flow.outcome(flow.OWNER_NO_ANSWER, req.kind, req.id, error=PROMPT_EXPIRED),
            )
            return True
        if pressed is not True:
            flow.settle(state, req.id, flow.outcome(flow.DECLINED, req.kind, req.id))
            return True
        via = VIA_CHANNEL_PREFIX + (channel_namespace_of(req.session_key) or "unknown")
        req.acting = True
        try:
            answer = await self._after_yes(state, req, via)
        finally:
            req.acting = False
        told = req.told
        if not flow.settle(state, req.id, answer) and not told:
            # Nobody waits any more: tell the chat that asked, as a late card press is
            # (a yes that restarted the gateway told it already, in ``run_now``).
            notes.leave(
                state, req, notes.text_for(req, answer, req.actor(via, Answerer.machine_owner()))
            )
        return True

    async def _after_yes(self, state: Any, req: flow.OwnerRequest, via: str) -> dict[str, Any]:
        """Act on the owner's yes if the facts are still the ones the prompt showed."""
        spec = await spec_of(req.app, req.kind)
        if spec is None:
            return flow.outcome(flow.REFUSED, req.kind, req.id, via=via, code=flow.UNKNOWN_KIND)
        try:
            now = await spec.resolve(state, dict(req.args), req.app)
        except BadRequest as exc:
            return flow.outcome(
                flow.REFUSED, req.kind, req.id, via=via, code=exc.code, error=exc.error
            )
        if not _same(now, req.facts):
            return flow.outcome(flow.REFUSED, req.kind, req.id, via=via, code=flow.FACTS_CHANGED)
        # Only the channel's owner can press its prompt: the machine owner.
        return await flow.run_now(state, req, via, by=Answerer.machine_owner())

    async def still_open(self, state: Any, req: flow.OwnerRequest) -> Optional[dict[str, Any]]:
        del state, req
        return None


CARRIER = ChannelCarrier()

__all__ = ["CARRIER", "ChannelCarrier"]
