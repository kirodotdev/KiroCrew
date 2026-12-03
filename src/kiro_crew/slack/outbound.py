"""The lifecycle of a posted Slack OPTIONS control.

Rendering text for Slack is NOT this module's job. ``slack.format`` owns that —
``render_for_slack`` for bodies and ``build_options_blocks`` for the control,
which redacts every choice through ``redact_for_display`` so a key split by ANSI,
emphasis, backticks or link markup is caught in the form Slack actually shows.
This module deliberately holds no second copy of that pipeline: two copies
drift apart, and the same credential-exposure bug then has to be fixed in
both.

What is left here is the part ``slack.format`` has no opinion about: whether a
posted control is still answering the question the conversation is on.

That is decided when a click ARRIVES, not on the turn before. A control goes out
carrying a token -- the conversation that asked, and how far it had got (see
:func:`encode_options_token`) -- and the click is judged by comparing that token
against the transcript on disk. Both halves outlive the process, so a gateway
restart cannot turn a superseded button back into a live one; nothing here is
remembered between clicks.

``expire_options`` still strikes a spent control through, but only as
presentation: a click on an un-struck control is refused on its own terms, so the
edit failing leaves the thread untidy rather than unsafe. ``_ANSWERED`` is the one
piece of memory that remains, and it is not about staleness at all -- it stops a
double-click from dispatching the same answer twice, a race that is entirely
within one process by construction.
"""

from __future__ import annotations

import base64
import logging
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.slack.format import build_options_selected_blocks, replace_options_blocks
from kiro_crew.slack.retry import is_retryable_slack_error

if TYPE_CHECKING:
    from kiro_crew.slack.client import SlackClientOps

logger = logging.getLogger(__name__)

#: Notification/fallback text for the message carrying an OPTIONS control.
OPTIONS_FALLBACK_TEXT = "Options"


@dataclass(frozen=True)
class PostedOptions:
    """A posted OPTIONS control, addressed well enough to expire it later.

    ``blocks`` is the block list exactly as posted. Keeping it means expiry can
    run the same block surgery the Send button uses, editing only the OPTIONS
    block and leaving any surrounding blocks (a timing footer, a
    Link-to-Dashboard button) intact — without re-fetching the message.
    """

    channel: str
    ts: str
    choices: tuple[str, ...]
    blocks: tuple[dict, ...]
    text: str = OPTIONS_FALLBACK_TEXT


_MAX_EDIT_LOCKS = 512
# LoopBoundLock, not asyncio.Lock: the registry is a module global, so
# a value created on one event loop would otherwise be handed to a later loop
# for the same key and raise RuntimeError on acquire.
_EDIT_LOCKS: dict[tuple[str, str], LoopBoundLock] = {}
_ANSWERED: dict[tuple[str, str], bool] = {}
# Interested parties per edit-lock key: holders plus coroutines waiting to hold.
_LOCK_USERS: dict[tuple[str, str], int] = {}

#: Marks a ``block_id`` as carrying an OPTIONS staleness token, and versions the
#: encoding so a control posted by an older build is recognised as untokened
#: (and therefore honoured) rather than mis-parsed.
OPTIONS_TOKEN_PREFIX = "kcopt1:"

#: Slack rejects a ``block_id`` over 255 characters. A token that would not fit
#: is not emitted at all, which reads downstream as "cannot prove staleness" and
#: honours the click -- the same abstain-rather-than-refuse direction every other
#: unreadable input takes.
_MAX_BLOCK_ID = 255


def encode_options_token(session_key: str, row_ts: str) -> str | None:
    """Pack *session_key* + *row_ts* into a ``block_id``, or ``None`` if it won't fit.

    The token rides in the Slack message rather than in gateway memory, which is
    what makes the staleness check stateless: Slack hands it back on every click,
    so a restart cannot lose it. *row_ts* is the asker's last transcript row at
    post time -- a persisted, strictly increasing value (see
    :func:`kiro_crew.history.monotonic_transcript_ts`), so it stays comparable
    across a restart.

    Both fields are base64url-encoded so neither can contain the ``:`` used as
    the separator: a session key is itself colon-shaped (``slack:<ts>``) and an
    ISO timestamp carries both ``:`` and ``+``.
    """
    if not session_key or not row_ts:
        return None
    packed = (
        OPTIONS_TOKEN_PREFIX
        + base64.urlsafe_b64encode(session_key.encode()).decode().rstrip("=")
        + ":"
        + base64.urlsafe_b64encode(row_ts.encode()).decode().rstrip("=")
    )
    return packed if len(packed) <= _MAX_BLOCK_ID - len(_ROW_SUFFIX_RESERVE) else None


#: Separates a control's token from its row number. A control of more than one
#: row of buttons needs a distinct ``block_id`` per row (Slack refuses duplicates
#: in one message), and every row must carry the token, because a click reports
#: only its own row's id. ``~`` is in neither the base64url alphabet nor the
#: ``:`` separator, so the suffix can never be mistaken for token payload.
OPTIONS_ROW_SEP = "~"
# Room ``encode_options_token`` leaves for a row suffix: ``~9`` covers the
# capped card (ten choices, five to a row, then Choose several: row 2 at most).
_ROW_SUFFIX_RESERVE = OPTIONS_ROW_SEP + "9"


def options_row_block_id(token: str, row: int) -> str:
    """The ``block_id`` for row *row* of the control whose token is *token*.

    Row 0 is the token itself, so a single-row control is unchanged."""
    return token if row == 0 else f"{token}{OPTIONS_ROW_SEP}{row}"


def decode_options_token(block_id: str | None) -> tuple[str, str] | None:
    """Unpack a ``block_id`` into ``(session_key, row_ts)``, or ``None``.

    Returns ``None`` for anything that is not a token this build wrote -- an
    absent id, a foreign one, a truncated one, or one whose payload is not valid
    base64. Every such case means the click cannot be *proven* stale, and the
    callers honour it rather than refusing on a guess.
    """
    if not block_id or not block_id.startswith(OPTIONS_TOKEN_PREFIX):
        return None
    body = block_id[len(OPTIONS_TOKEN_PREFIX) :].split(OPTIONS_ROW_SEP, 1)[0]
    parts = body.split(":")
    if len(parts) != 2:
        return None
    try:
        decoded = [base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)).decode() for p in parts]
    except (ValueError, UnicodeDecodeError):
        return None
    session_key, row_ts = decoded
    if not session_key or not row_ts:
        return None
    return session_key, row_ts


def claim_options_answer(channel: str, ts: str) -> bool:
    """Claim the right to answer the OPTIONS control posted as *ts*. Once only.

    Returns True for the FIRST caller and False for every later one, so a second
    Send click on the same message is a no-op instead of a second turn. Two rapid
    clicks produce two handler tasks; without this the first would render the
    selection and dispatch it, and the second would dispatch the same answer
    again, giving the conversation a duplicate (or, once the first turn has moved
    on, a superseded) turn.

    MUST be called while holding :func:`options_edit_lock` for the same message —
    the check and the claim are only atomic under that lock.

    Deliberately NOT "is a record still tracked". ``remember_slack_options`` is a
    documented no-op when the session has no dashboard slot, which is the normal
    state for a plain Slack conversation, so keying click validity on record
    presence would reject every legitimate click in those threads. "Has this
    control already been answered" is a different question and is answerable here
    without a slot.

    Bounded, but NEVER at the cost of a control that can still be clicked. The
    value records whether the control's buttons are provably GONE from Slack --
    the in-place edit landed, the original was deleted, or the expiry's
    strike-through succeeded. Only such settled entries are evictable.

    Evicting the oldest entry outright would be justified as "a dropped
    entry can only re-admit a click on a control old enough to have aged out of a
    512-message window, which the turn-start expiry has long since struck
    through". That is wrong: eviction here is by insertion order across the WHOLE
    workspace, not by
    age within one conversation, so traffic in busy channels can evict the claim
    on a control still sitting unanswered in a quiet thread. When the render or
    the strike-through failed those buttons are genuinely still on screen, and
    this entry is the only thing standing between a second click and a duplicate
    -- or superseded -- turn. Unsettled entries are inherently few (one per
    control mid-edit or whose edit failed), so refusing to evict them keeps the
    bound meaningful while making it safe.
    """
    key = (channel, ts)
    if key in _ANSWERED:
        return False
    _ANSWERED[key] = False
    _evict_settled_answers()
    return True


def _evict_settled_answers() -> None:
    """Trim the claim map, dropping ONLY controls whose buttons are gone.

    Stops at the first pass that finds nothing evictable, so a map full of live
    claims grows past the cap rather than re-admitting a click. That is the right
    trade: the cap exists to bound memory, not to bound correctness.
    """
    if len(_ANSWERED) <= _MAX_EDIT_LOCKS:
        return
    for key, settled in list(_ANSWERED.items()):
        if len(_ANSWERED) <= _MAX_EDIT_LOCKS:
            return
        if settled:
            _ANSWERED.pop(key, None)


@dataclass(frozen=True)
class OptionsSeveralRequest:
    """The card a "Choose several..." modal answers, kept until it is submitted.

    Held here, keyed by an unguessable nonce the modal carries as its
    ``private_metadata``, rather than in the metadata itself: the card's blocks are
    needed to edit it in place and to read the choices' full text, and they do not
    fit Slack's metadata limit -- and a nonce gives a submitter nothing to forge.
    A restart loses the record; the modal's submission then does nothing and the
    card's buttons still work.
    """

    channel: str
    msg_ts: str
    thread_ts: str
    team_id: str
    user_id: str
    block_id: str | None
    blocks: tuple[dict, ...]
    opened: float


_SEVERAL_MAX = 256
_SEVERAL_TTL_SECS = 3600.0
_SEVERAL_PENDING: "OrderedDict[str, OptionsSeveralRequest]" = OrderedDict()


def remember_options_several(request: OptionsSeveralRequest) -> str:
    """Hold *request* for its modal and return the nonce the modal carries.

    Bounded: requests older than an hour, then the oldest, are dropped."""
    now = time.monotonic()
    for nonce, held in list(_SEVERAL_PENDING.items()):
        if now - held.opened > _SEVERAL_TTL_SECS:
            _SEVERAL_PENDING.pop(nonce, None)
    while len(_SEVERAL_PENDING) >= _SEVERAL_MAX:
        _SEVERAL_PENDING.popitem(last=False)
    nonce = secrets.token_urlsafe(16)
    _SEVERAL_PENDING[nonce] = request
    return nonce


def take_options_several(nonce: str) -> OptionsSeveralRequest | None:
    """Remove and return the request held under *nonce*, unless missing or expired.

    Once only: a modal submitted twice finds nothing the second time."""
    request = _SEVERAL_PENDING.pop(nonce, None) if nonce else None
    if request is None or time.monotonic() - request.opened > _SEVERAL_TTL_SECS:
        return None
    return request


def options_answered(channel: str, ts: str) -> bool:
    """Whether the control posted as *ts* already has its answer (or was retired).

    A read only, for a click that opens something before answering -- the
    "Choose several" button -- so it can refuse at once instead of opening a form
    whose submission would lose. The claim itself is still taken, under the edit
    lock, by whichever path actually answers."""
    return (channel, ts) in _ANSWERED


def options_answer_settled(channel: str, ts: str) -> bool:
    """Whether the control posted as *ts* is answered (or retired) AND its buttons are gone.

    True once :func:`settle_options_answer` or :func:`mark_options_terminal` ran
    for it: the message shows no clickable control, so an expiry has
    nothing to spend -- and editing it would overwrite the answer line. False for
    an unanswered control and for a claim whose original is still on screen (a
    fallback post whose delete failed), which an expiry must still strike."""
    return _ANSWERED.get((channel, ts)) is True


def settle_options_answer(channel: str, ts: str) -> None:
    """Mark this control's buttons as provably gone, making the claim evictable.

    Called once the original message is known to be off screen -- rewritten in
    place, or replaced and successfully deleted. Until then the claim is pinned:
    a click can still arrive and must still lose.
    """
    if (channel, ts) in _ANSWERED:
        _ANSWERED[(channel, ts)] = True


def release_options_answer(channel: str, ts: str) -> None:
    """Give the claim back, because nothing was actually answered.

    A claim means "this control's answer has been dealt with". If the submit that
    took it then fails to render the selection at all -- the in-place edit fails
    AND the replacement post fails -- nothing happened, the buttons are still on
    screen, and holding the claim would refuse every retry forever: a control
    permanently visible and permanently unanswerable.

    Only for the no-op case. Once the message shows the selection the claim must
    STAY, even if a later step stumbles, because the answer is on screen and the
    turn is on its way.
    """
    _ANSWERED.pop((channel, ts), None)


def mark_options_terminal(channel: str, ts: str) -> None:
    """Record that this control can never be answered again.

    Called by the expiry once it has struck the choices through, while it still
    holds the message's edit lock. Without this, a Send click queued behind a
    successful expiry would find the claim unheld, take it, and dispatch an answer
    to the question the expiry just retired -- the stale click this whole lifecycle
    exists to prevent, arriving through the one door the click-vs-click claim does
    not cover.

    Same store as :func:`claim_options_answer`, so the loser is refused by exactly
    the check a duplicate click hits.

    Recorded as SETTLED: the caller only reaches here once ``expire_options``
    confirmed the strike-through edit landed, so the buttons are gone and this
    entry may be evicted under memory pressure.
    """
    _ANSWERED[(channel, ts)] = True
    _evict_settled_answers()


def options_edit_lock(channel: str, ts: str) -> "_OptionsEditLock":
    """The one lock guarding edits to a single OPTIONS message.

    Two writers race for the same Slack message: this module's expiry, and the
    Send handler rewriting it with the user's selection. Without a shared lock the
    expiry's edit can land AFTER the selection's and erase the answer the user
    just gave. Slack offers no compare-and-set on an edit, so ordering has to be
    imposed here — and it can be, because both writers run in this one gateway
    process. (Two gateways driving the same workspace would defeat it; that is not
    a supported topology.)

    Holding this lock is not sufficient on its own: the expiry must ALSO re-read,
    inside the lock, whether its record is still tracked — a Send that won the
    race forgets the record, and that is what tells the expiry to skip its edit.

    Created lazily and never awaited between lookup and insert, so no registry
    lock is needed on a single-threaded event loop. Bounded: once the registry
    exceeds ``_MAX_EDIT_LOCKS``, uncontended entries are dropped, since a lock
    nobody holds carries no state worth keeping.
    """
    key = (channel, ts)
    lock = _EDIT_LOCKS.get(key)
    if lock is None:
        lock = _EDIT_LOCKS[key] = LoopBoundLock()
    _prune_edit_locks(key)
    return _OptionsEditLock(key, lock)


def _prune_edit_locks(keep: tuple[str, str]) -> None:
    """Trim the registry, dropping ONLY entries nobody is using.

    ``not lock.locked()`` is not that test. A lock that was just released still
    has its next waiter scheduled but not yet resumed, and it reads as unlocked in
    that window: evicting it there hands the following caller a BRAND-NEW lock for
    the same message while the waiter proceeds on the old one, so two coroutines
    edit one Slack message at once and every guarantee built on this lock is off.

    So interest is counted explicitly, registered before the acquire and dropped
    after the release, and an entry with any interest is never evicted. As in the
    answer-claim map, the cap bounds memory, not correctness: a registry full of
    live locks grows past it rather than splitting synchronization.
    """
    if len(_EDIT_LOCKS) <= _MAX_EDIT_LOCKS:
        return
    for stale_key, stale in list(_EDIT_LOCKS.items()):
        if len(_EDIT_LOCKS) <= _MAX_EDIT_LOCKS:
            return
        if stale_key != keep and not stale.locked() and not _LOCK_USERS.get(stale_key):
            del _EDIT_LOCKS[stale_key]


class _OptionsEditLock:
    """Async context manager that pins its registry entry while anyone wants it.

    Holds a direct reference to the lock, so even a pathological eviction could
    not swap it for a different object mid-flight.
    """

    __slots__ = ("_key", "_lock")

    def __init__(self, key: tuple[str, str], lock: LoopBoundLock) -> None:
        self._key = key
        self._lock = lock

    async def __aenter__(self) -> "_OptionsEditLock":
        # Registered BEFORE the await: a coroutine waiting on the lock has to be
        # visible to the pruner, and after `acquire()` suspends it is too late.
        _LOCK_USERS[self._key] = _LOCK_USERS.get(self._key, 0) + 1
        try:
            await self._lock.acquire()
        except BaseException:
            # Cancelled while waiting -- give the interest back or the entry is
            # pinned forever, which is the leak the answer-claim map avoids too.
            self._drop_interest()
            raise
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        self._lock.release()
        self._drop_interest()
        return False

    def _drop_interest(self) -> None:
        remaining = _LOCK_USERS.get(self._key, 1) - 1
        if remaining > 0:
            _LOCK_USERS[self._key] = remaining
        else:
            _LOCK_USERS.pop(self._key, None)


async def expire_options(slack: SlackClientOps, posted: PostedOptions) -> bool:
    """Render a previously-posted OPTIONS control as spent.

    Strikes every choice through, so a control the conversation has moved past
    reads as unanswerable rather than inviting a click that would answer a
    superseded question. Only the OPTIONS block is replaced; surrounding blocks
    survive.

    Returns True when the record is SETTLED and the caller should stop tracking
    it — either the edit landed, or it failed in a way that will fail identically
    forever (a deleted message, a channel we are not in, a malformed payload).
    Returns False only for a transient failure, so the caller can keep the record
    and try again on a later turn instead of leaving a live control on screen
    with nothing tracking it.

    Still never raises: a thread that keeps a stale control is bad, but it is not
    worth disrupting the turn that triggered the cleanup.
    """
    try:
        spent = build_options_selected_blocks(list(posted.choices), [])
        blocks = replace_options_blocks(list(posted.blocks), spent)
        await slack.update_message(posted.channel, posted.ts, text=posted.text, blocks=blocks)
        return True
    except Exception as exc:
        if is_retryable_slack_error(exc):
            logger.debug(
                "Slack OPTIONS control expiry failed transiently; keeping the "
                "record so a later turn retries it",
                exc_info=True,
            )
            return False
        logger.debug("Failed to expire Slack OPTIONS control", exc_info=True)
        return True
