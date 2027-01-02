"""The gateway raises the Connect card when a Connection's sign-in stopped working.

RFC ``rfc-crew-oauth-sign-in-redesign`` section 7.3. When the Connection proxy
(:mod:`kiro_crew.connections.crew_oauth_proxy`) refuses a ``tools/call`` with
``needs_auth``, the agent often cannot tell why the call failed. So the gateway
itself puts the ``connection.connect`` card in the chat whose turn made the call,
through the same :func:`propose_in_slot` an agent's ``propose_change`` reaches.

Only a turn the person sent in the dashboard gets a card, by the same rules the
card route applies to an agent's own proposal
(:func:`kiro_crew.dashboard.handlers.guide._resolve_agent_caller`): a sub-agent, a
scheduled run, a Bot's worker woken by ``session_send``, an app's session and a
turn that came from a messaging channel raise none. A chat keeps at most one open
card per provider; a second refusal while it waits does nothing.

The refused grant is also remembered by its vault revision, so the card reads it
as a Reconnect rather than refusing ``no_change`` on a grant that is present but
dead (:func:`grant_needs_auth`).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: Appended to the proxy's refusal text when a card is in the chat.
CARD_SHOWN_LINE = "A Connect card is shown to the user."

#: Shown on the card under its title: what happened, for the person.
_REASON_DEAD = "A {slug} tool call was refused. The saved sign-in no longer works."
_REASON_ABSENT = "A {slug} tool call was refused. No sign-in is saved for it."

_dead_lock = threading.Lock()
#: Grant key -> vault revision of the grant the proxy found dead. Also saved in
#: :func:`_marks_dir`, so a gateway restart keeps the mark; this copy still holds
#: one the disk refused.
_dead: dict[str, str] = {}
#: ``(slot key, slug)`` -> the lock one raise for that chat and provider holds.
_raise_locks: dict[tuple[str, str], asyncio.Lock] = {}


def _marks_dir() -> Path:
    """Where the marks outlive the gateway process, one empty file each.

    The name holds the grant key and the refused vault revision, never a token. A
    mark is only ever added or removed whole, so gateways that share the data home
    never write over, or clean up, a newer mark of each other's.
    """
    from kiro_crew.config.loader import data_home

    return data_home() / "connections" / "refused-grants"


def _saved_marks(slug: str) -> set[str]:
    """The revisions the disk marks refused for *slug*, by any gateway. Blocking."""
    try:
        return {path.name.removeprefix(f"{slug}.") for path in _marks_dir().glob(f"{slug}.*")}
    except OSError:
        return set()


def _marks_of(slug: str) -> set[str]:
    """Every revision marked refused for *slug*; one not stored now says nothing. Blocking."""
    return _saved_marks(slug) | ({_dead[slug]} if slug in _dead else set())


def any_marked() -> bool:
    """Whether any grant is marked refused, so a listing can skip the per-row reads. Blocking."""
    try:
        return bool(_dead) or any(_marks_dir().iterdir())
    except OSError:
        return False


def _save_mark(slug: str, revision: str) -> None:
    """Save the mark. Blocking. Never raises: unsaved, it lasts as long as the process."""
    try:
        _marks_dir().mkdir(parents=True, exist_ok=True)
        (_marks_dir() / f"{slug}.{revision}").touch(mode=0o600)
    except OSError:
        logger.warning("could not save the refused mark of the %s sign-in", slug, exc_info=True)


def grant_revision(slug: str) -> str | None:
    """The vault revision of the grant stored for *slug*, or ``None``. Blocking."""
    from kiro_crew.connections.crew_oauth import TokenStore

    try:
        return TokenStore().revision(slug)
    except Exception:  # noqa: BLE001 -- a vault that does not open holds no grant to mark
        return None


def note_dead_grant(
    slug: str, revision: str | None, changed: Callable[[], object] | None = None
) -> bool:
    """Remember that *slug*'s grant at *revision* was refused; whether it was marked. Blocking.

    *revision* is the grant the refused request carried. A refusal arriving after
    the owner stored another grant names a superseded one, and marks nothing.
    *changed* is called when the row changes: on the first mark, not on a repeated
    refusal, and when the failed renewal dropped the grant.
    """
    if revision is None:
        return False
    with _dead_lock:
        stored = grant_revision(slug)
        marked = stored == revision
        first = marked and revision not in _marks_of(slug)
        if marked:
            _dead[slug] = revision
            # Again on a repeated refusal: the disk may have taken no write then.
            _save_mark(slug, revision)
    if changed is not None and (first or stored is None):
        changed()
    return marked


def _refresh_row() -> None:
    """Have every open dashboard re-read the MCP rows, which carry the refused mark.

    Never raises: the grant or the mark is already stored. On the event loop.
    """
    # The state bound at gateway start; the Slack handler's copy is unset without Slack.
    from kiro_crew.crewmate_harness_notice import bound_state

    state = bound_state()
    if state is None:
        return
    try:
        state.push_refresh("mcp_servers")
    except Exception:  # noqa: BLE001 -- the row is read again on the next page load
        logger.warning("could not refresh the MCP rows", exc_info=True)


async def _change_mark(change: Callable[..., _T], *args: Any) -> _T:
    """Run the blocking *change* in a thread with a callback that refreshes the row.

    In a thread because another Connection's vault read can hold ``_dead_lock``.
    A cancelled caller stops waiting; the change and its refresh still happen.
    """
    loop = asyncio.get_running_loop()
    refresh = functools.partial(loop.call_soon_threadsafe, _refresh_row)
    return await asyncio.shield(
        loop.run_in_executor(None, functools.partial(change, *args, refresh))
    )


async def mark_dead_grant(slug: str, revision: str | None) -> bool:
    """:func:`note_dead_grant`, with a row refresh when it changes the row."""
    return await _change_mark(note_dead_grant, slug, revision)


def _forget_dead_grant(slug: str, changed: Callable[[], object]) -> None:
    """Drop *slug*'s mark if its grant was replaced or removed. Blocking."""
    with _dead_lock:
        marks = _marks_of(slug)
        if not marks or grant_revision(slug) in marks:
            return
        _dead.pop(slug, None)
        for revision in marks:
            with contextlib.suppress(OSError):
                (_marks_dir() / f"{slug}.{revision}").unlink()
    changed()


async def settle_dead_grant(slug: str) -> None:
    """Forget *slug*'s mark and refresh the row once its grant was replaced or removed."""
    await _change_mark(_forget_dead_grant, slug)


def grant_needs_auth(slug: str) -> bool:
    """Whether the grant stored for *slug* is the one the proxy found dead. Blocking.

    A fresh sign-in writes a new revision, so it never reads as dead.
    """
    with _dead_lock:
        marks = _marks_of(slug)
    return bool(marks) and grant_revision(slug) in marks


def _connectable(slug: str) -> bool:
    from kiro_crew.connections.registry import get_visible_providers

    return any(p.get("slug") == slug for p in get_visible_providers())


def dashboard_user_turn_slot(state: Any, session_key: str) -> str | None:
    """The slot of *session_key*'s running turn when the person sent it in the dashboard.

    ``None`` for every other caller. Mirrors the card route's own admission
    (``guide._resolve_agent_caller`` for ``cards.propose``) for a caller the
    gateway already knows (the bridge's session, which the gateway registered), so
    this raises no card the agent itself could not.
    ``test_connect_card_raise`` drives both with the same slots.
    """
    from kiro_crew.dashboard.session_control import UNATTENDED_SLOT_PREFIXES, caller_slot_key

    if not session_key or session_key.startswith("subagent:"):
        return None
    slot_key = caller_slot_key(state, session_key)
    slot = state.get_slot(slot_key) if slot_key else None
    if not slot_key or slot is None or slot_key.startswith(UNATTENDED_SLOT_PREFIXES):
        return None
    if getattr(slot, "_app", "") or not slot.turn_running:
        return None
    if getattr(slot, "_turn_channel_origin", False) or getattr(
        slot, "_turn_channel_narrowed", False
    ):
        return None
    if getattr(slot, "_turn_user_sent", False) is not True:
        return None
    return slot_key


async def _waiting_card_is_usable(
    state: Any,
    app: Any,
    store: Any,
    slot_key: str,
    params: dict[str, Any],
    *,
    retire: bool = True,
) -> bool:
    """Whether a Connect card already waiting in *slot_key* is one the person can use.

    A pending card previewed before the grant changed would only fail Apply with
    ``changed_since_preview``: with *retire* it is expired so the caller proposes a
    fresh one, and either way it does not count. A card another proposal has
    inserted but not yet saved counts once this store write makes it durable; a
    failed write raises, so nothing is reported as shown.
    """
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.dashboard.handlers import change_cards as routes

    kind = catalog.KIND_CONNECTION_CONNECT
    same = store.open_duplicate(slot_key, kind, params)
    if same is None:
        return False
    if same["status"] == cards.STATUS_PENDING and not same.get("inflight"):
        current = await cards.read_state(kind, same["params"], [], state=state, app=app)
        if cards.canonical(cards.comparable_state(kind, current)) != cards.canonical(
            cards.comparable_state(kind, same["before"])
        ):
            if retire:
                await routes._expire_made(state, slot_key, kind, same["params"])
            return False
    await store.flush(strict=True)
    return store.open_duplicate(slot_key, kind, params) is not None


async def raise_connect_card(app: Any, session_key: str, slug: str, *, dead: bool = True) -> bool:
    """Put the Connect card for *slug* in *session_key*'s chat; whether one is there now.

    True when this call proposed the card or one for the same provider already
    waits in that chat. *dead* says a stored grant was refused (rather than none
    stored), which the card's reason line names. Never raises: a card that cannot
    be shown leaves the refusal as it was.
    """
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard.change_cards import CardError, card_store_for
    from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot

    try:
        state = app["state"]
        if not await asyncio.to_thread(_connectable, slug):
            return False
        slot_key = dashboard_user_turn_slot(state, session_key)
        if slot_key is None:
            return False
        params = {"slug": slug}
        lock = _raise_locks.setdefault((slot_key, slug), asyncio.Lock())
        async with lock:
            # One open card per chat and provider: a second refusal does nothing,
            # not even redraw the waiting card at the end of the chat.
            store = card_store_for(state)
            if await _waiting_card_is_usable(state, app, store, slot_key, params):
                return True
            reason = (_REASON_DEAD if dead else _REASON_ABSENT).format(slug=slug)
            try:
                await propose_in_slot(
                    state,
                    slot_key,
                    session_key,
                    kind=catalog.KIND_CONNECTION_CONNECT,
                    params=params,
                    reason=reason,
                    app=app,
                )
            except CardError as exc:
                if exc.code != "duplicate_card":
                    raise
                # The agent's own proposal for the same provider landed first,
                # or a stale card could not be retired: judge that card instead.
                return await _waiting_card_is_usable(
                    state, app, store, slot_key, params, retire=False
                )
        return True
    except (CardError, catalog.CardCatalogError) as exc:
        logger.info("connect card for %s not raised: %s", slug, getattr(exc, "code", exc))
        return False
    except Exception:  # noqa: BLE001 -- the refusal is answered whatever happens here
        logger.warning("connect card for %s not raised", slug, exc_info=True)
        return False


async def refusal_text(
    app: Any, session_key: str, slug: str, error: str, calls_tool: bool, *, dead: bool
) -> str:
    """*error* for a ``needs_auth`` refusal, after raising the card.

    *dead* says :func:`note_dead_grant` marked the stored grant refused. Only a
    refused ``tools/call`` raises a card: a session's own ``initialize`` or
    ``tools/list`` is not something the person asked for.
    """
    if calls_tool and await raise_connect_card(app, session_key, slug, dead=dead):
        return f"{error}. {CARD_SHOWN_LINE}"
    return error
