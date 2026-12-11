"""Steps that wait for a person's yes on the browser's own live view.

``browser_card_ask`` decides that a ``js``, ``cdp``, ``http_get`` or ``upload``
needs the person; this module holds that ask as a
:class:`~kiro_crew.browser_harness.step_approval.StepApproval` on the chat's live
session and settles it:

* :func:`open_step` puts it on the view, sets the chat's waiting marks
  (``dashboard.browser_step_notice``) and answers ``needs_approval`` with its id;
* :func:`answer` is the person's press (Allow once, Trust the site, Deny), read
  from the owner-only ``POST /api/browser/ask/answer``;
* :func:`settle_covered` answers the other steps waiting on a site once a Trust
  answer's step ran there and its grant is stored, which covers them;
* :func:`release_for_chat` ends every waiting step unrun when the person sends a
  chat message instead, so the agent reads the message;
* :func:`poll` is the parked tool's wait, on ``POST /api/browser/ask/poll``
  (internal secret), which may also withdraw the step when the tool stops waiting;
* :func:`take` spends the answer when the tool posts the call again.

The window is 30 minutes, the agent question's (``_AGENT_ASK_WINDOW_DEFAULT``).
A step that reaches no open dashboard window is refused at once; one that
reaches a window showing another chat waits the whole window, with the chat's
row mark and the bell telling the person.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from kiro_crew.browser_harness import step_approval as sa
from kiro_crew.browser_harness.budgets import ASK_WAIT_S
from kiro_crew.browser_harness.live_hub import get_live_hub

logger = logging.getLogger(__name__)

#: How long a step waits for the person: the agent question's window.
WINDOW_S = 30 * 60.0

#: SEL operations.
_OPEN_OP = "browser_step_ask"
_ANSWER_OP = "browser_step_answer"


def _audit(operation: str, outcome: str, detail: str = "") -> None:
    """SEL row: an operation, an outcome word and the op. Never the call or a host."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="dashboard",
            operation=operation,
            outcome=outcome,
            source="browser",
            resources=f"/api/browser/ask {detail}" if detail else "/api/browser/ask",
        )
    except Exception:  # noqa: BLE001 - auditing never fails the request
        logger.debug("browser step audit failed")


def _live_key(session_key: str) -> str:
    from kiro_crew.browser_host_trust import browser_session_key

    return browser_session_key(session_key)


def _publish(key: str) -> None:
    """Send the live card's new ``approval`` field, from any context. Never raises."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(get_live_hub().ask_changed(key))
    task.add_done_callback(lambda t: t.cancelled() or t.exception())


def _expire(key: str, step: sa.StepApproval) -> None:
    sess = get_live_hub().get(key)
    if sess is not None and not step.outcome:
        # The view keeps one line saying the step did not run, until another opens.
        sess.approval_lapsed = step.op
    if step.settle(sa.TIMED_OUT):
        _audit(_ANSWER_OP, sa.TIMED_OUT, step.op)
        _publish(key)


def find(session_key: str, step_id: object) -> sa.StepApproval | None:
    """The step *step_id* on *session_key*'s live session, or ``None``."""
    if not isinstance(step_id, str) or not step_id:
        return None
    sess = get_live_hub().get(_live_key(session_key))
    for step in getattr(sess, "approvals", None) or ():
        if step.id == step_id:
            return step
    return None


def _drop(key: str, step: sa.StepApproval) -> None:
    sess = get_live_hub().get(key)
    if sess is not None and step in sess.approvals:
        sess.approvals.remove(step)


async def open_step(
    state: Any,
    session_key: str,
    slot_key: str,
    op: str,
    digest: bytes,
    shown: str,
    *,
    trust_host: str = "",
    no_trust: str = "",
    groups: Any = None,
    hidden: bool = False,
) -> str:
    """Put one step on the chat's live view; its id, or ``""`` when nobody can see it.

    ``""`` when the chat has no live session, or when the view's event reached no
    open dashboard window: the agent's call is then refused ``needs_person``.
    """
    from kiro_crew.dashboard import browser_step_notice

    key = _live_key(session_key)
    sess = get_live_hub().get(key)
    if sess is None:
        return ""
    step = sa.StepApproval(
        caller=session_key,
        slot=slot_key,
        op=op,
        digest=digest,
        shown=shown,
        trust_host=trust_host,
        no_trust=no_trust,
        groups=groups,
        hidden=hidden,
        opened_ms=int(time.time() * 1000),
    )

    def _settled(done: sa.StepApproval) -> None:
        browser_step_notice.step_settled(state, done.slot, done.id)
        _publish(key)

    step.on_settle = _settled
    from kiro_crew.browser_harness import live_hub as lh

    if sess.state in ("", lh.STATE_WAITING_ALLOW, lh.STATE_ERROR, lh.STATE_DONE):
        # The step needs a card that shows it. One before the turn opened any tab (an
        # ``http_get`` first) sits on the "waiting for the first frame" picture. The
        # browser is connected by now, so a Chrome Allow sheet the card still shows
        # was answered, and an ended card (a start that failed, then a reconnect)
        # is live again: the view drops a step from an ended card. A held browser
        # keeps its state, and the step folds under it.
        sess.state = lh.STATE_LIVE
    step.timer = asyncio.get_running_loop().call_later(WINDOW_S, _expire, key, step)
    sess.approvals.append(step)
    sess.approval_lapsed = ""
    if not await get_live_hub().ask_changed(key):
        # No dashboard window to show it in: nobody to ask, so the call is refused
        # at once rather than left waiting (``needs_person``, as for no slot). No
        # note was sent: the phone hears only of a step someone can answer.
        step.on_settle = None
        step.settle(sa.CANCELLED)
        _drop(key, step)
        _audit(_OPEN_OP, "no_window", op)
        await get_live_hub().ask_changed(key)
        return ""
    if step.outcome:
        # Answered from another window while the view was still going out: its
        # settle already ran, so a waiting note now would never be cleared.
        _audit(_OPEN_OP, step.outcome, op)
        return step.id
    slot = (getattr(state, "_slots", None) or {}).get(slot_key)
    browser_step_notice.step_waiting(
        state, slot_key, step.id, str(getattr(slot, "display_title", "") or "")
    )
    _audit(_OPEN_OP, "pending", op)
    return step.id


def answer(key: str, step: sa.StepApproval, action: str) -> str:
    """Settle *step* with the person's press; the error word, or ``""`` on success.

    Trust is refused on a step that does not offer it. Other steps waiting on the
    same site stay until the grant is stored (:func:`settle_covered`).
    """
    if action not in sa.ACTIONS or (action == sa.ACTION_TRUST and not step.trust_host):
        return "bad_action"
    outcome = {
        sa.ACTION_ALLOW: sa.ALLOWED,
        sa.ACTION_TRUST: sa.TRUSTED,
        sa.ACTION_DENY: sa.DENIED,
    }[action]
    if not step.settle(outcome):
        return "stale"
    _audit(_ANSWER_OP, outcome, step.op)
    return ""


def settle_covered(session_key: str, host: str) -> int:
    """Answer Trust for every step still waiting that offers *host*; how many.

    Called once a Trust answer's step ran on *host* and its grant is stored: the
    grant now covers those steps, and each still runs only past its own re-check.
    """
    sess = get_live_hub().get(_live_key(session_key))
    settled = 0
    for step in list(getattr(sess, "approvals", None) or ()):
        if host and step.trust_host == host and step.settle(sa.TRUSTED):
            settled += 1
            _audit(_ANSWER_OP, sa.TRUSTED, step.op)
    return settled


def release_for_chat(key: str, reason: str, upto: int) -> int:
    """End unrun every step waiting on *key* when the person sent a chat message.

    Only steps up to *upto* end (the view's ``upto`` when they pressed send). A
    step that the message's own turn opened, before the send's receipt came back,
    keeps waiting. Returns how many ended.
    """
    outcome = reason if reason in sa.CHAT_REPLY_OUTCOMES else sa.COMPOSER
    sess = get_live_hub().get(key)
    ended = 0
    for step in list(getattr(sess, "approvals", None) or ()):
        if step.seq <= upto and step.settle(outcome):
            ended += 1
    if ended:
        _audit(_ANSWER_OP, outcome, str(ended))
    return ended


async def poll(
    session_key: str, step: sa.StepApproval, *, withdraw: bool = False
) -> dict[str, Any]:
    """The parked tool's wait: ``{done, outcome?}``. A step that will not run is dropped."""
    key = _live_key(session_key)
    if withdraw:
        step.settle(sa.CANCELLED)
    if not step.outcome:
        try:
            await asyncio.wait_for(step.settled.wait(), timeout=ASK_WAIT_S)
        except asyncio.TimeoutError:
            return {"done": False}
    if not step.runs:
        # Nothing re-posts a step that does not run: it is gone from the view.
        _drop(key, step)
    return {"done": True, "outcome": step.outcome}


def take(session_key: str, op: str, digest: bytes, step_id: str) -> sa.StepApproval | None:
    """The step *step_id* when it was answered with a run for this very call, spent; else ``None``.

    Spent whichever way it reads, so a second post of the same answer runs nothing.
    """
    step = find(session_key, step_id)
    if step is None:
        return None
    if step.caller != session_key or step.op != op:
        return None
    # Posted before anyone answered: it ends here, and its marks go with it.
    step.settle(sa.CANCELLED)
    _drop(_live_key(session_key), step)
    if step.digest != digest or not step.runs:
        return None
    return step


__all__ = [
    "WINDOW_S",
    "answer",
    "find",
    "open_step",
    "poll",
    "release_for_chat",
    "settle_covered",
    "take",
]
