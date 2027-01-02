"""The two metadata dicts one ``POST /api/chat`` carries: the caller's ``meta`` as it
enters the send, and the user row's meta the send records with the accepted work.

An owner of :mod:`kiro_crew.dashboard.chat_handlers`: its functions run on that
module's globals (see :mod:`kiro_crew.dashboard.chat_api`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        HUMAN_TURN_META_KEY,
        RESERVED_ROW_META_KEYS,
        TEXT_INJECTED_META_KEY,
        TURN_ACTOR_META_KEY,
        _redact_meta,
        quote_meta,
    )


def _caller_user_meta(
    request: web.Request, body: dict[str, Any], _person_send: bool
) -> dict[str, Any] | None:
    """The send's ``meta`` with every key a caller may not write dropped, or ``None``."""
    user_meta = body.get("meta")  # knowledge/files/pastes metadata from frontend
    if not isinstance(user_meta, dict):
        user_meta = None
    else:
        # The row's decision receipt is SERVER-minted and must never be one a
        # caller can write. `meta` rides verbatim onto the persisted user row
        # (`_redact_meta` redacts string values; it is not an allowlist) and onto
        # the queue entry, and the transcript renders `meta.decisions_strip` as a
        # Jev decision with a verdict control whose POST names the turn id in it.
        # So an app token or any other caller could otherwise stamp a decision
        # nobody made and file feedback against it. Dropped HERE, where the field
        # enters, so every downstream user of `user_meta` -- the dispatch row, the
        # busy-slot queue entry, the sub-agent hold -- is covered by one gate
        # rather than each remembering.
        # The message author is the server's to name (see the stamp below).
        from kiro_crew.dashboard.crew_api_chat_send import sent_meta
        from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

        user_meta = {
            k: v
            for k, v in user_meta.items()
            if k not in RESERVED_ROW_META_KEYS and k != MESSAGE_AUTHOR_META_KEY
        }
        user_meta = sent_meta(request, user_meta)
        # The whole-message quote is bounded HERE, once, for every path below:
        # the immediate row persists `user_meta` verbatim, so a bound applied
        # only where the queue paths read it would leave that row unbounded.
        # A record the bound refuses is dropped whole; the text beside it still
        # carries the blockquote.
        if "quote" in user_meta:
            # Bounded once here; redacted here too when the sender is not the
            # session's own human (an app token), so every later read of
            # `user_meta` -- immediate row, queue entry, hold entry, frames --
            # carries the same form its text gets.
            bounded_quote = quote_meta(user_meta, user_origin=_person_send)
            user_meta.pop("quote")
            user_meta.update(bounded_quote)
        if not user_meta:
            user_meta = None
    return user_meta


def _user_row_meta_for(
    request: web.Request,
    user_meta: dict[str, Any] | None,
    *,
    _person_send: bool,
    card_origin: bool,
    request_app: str,
    cron_creator: Any,
    _text_injected: bool,
) -> dict[str, Any]:
    """The meta the send's user row is recorded with."""
    from kiro_crew.dashboard import card_send, decision_cards_gate

    _user_row_meta = _redact_meta(user_meta) if user_meta else {}
    if user_meta and _person_send and not card_origin and isinstance(user_meta.get("quote"), dict):
        # The human's own quote record stays as typed, like the row's content
        # it must byte-match (`_redact_meta_for_role` keeps the same rule on
        # every later persist and emit); an app's was redacted at the bound.
        _user_row_meta["quote"] = user_meta["quote"]
    if _person_send and not card_origin:
        # A PERSON typed this. Marked explicitly rather than inferred, because the
        # row's role and presentation class cannot tell it apart from a turn the
        # gateway drives on its own (see history.HUMAN_TURN_META_KEY). An app
        # token reaches this same handler, so the marker rides the same
        # app-origin signal as `user_origin` and `turn_actor` above: an app's
        # send is not a human turn and must not advance the ranking stamp.
        _user_row_meta[HUMAN_TURN_META_KEY] = True
    elif not card_origin:
        # The queued path stamps the same actor on its entry, which the drain
        # unions onto the row; the title counter reads it off either row.
        _user_row_meta[TURN_ACTOR_META_KEY] = (
            "app" if request_app else ("cron" if cron_creator else "crew")
        )
    if card_origin:
        # NOT a human turn: the words are a page's, and a page can arm its own
        # send (RFC section 4.1), so the row must not advance the stamp for
        # when the person last spoke or name the session. This marks which
        # kind it is instead (a reserved key a caller's meta cannot write).
        _user_row_meta[card_send.CARD_ORIGIN_META_KEY] = True
        # The page's text is context, not the person's words, on a Regenerate too.
        _user_row_meta[TEXT_INJECTED_META_KEY] = True
        # A decision answer names its card, so a restart can tell it landed.
        decision_cards_gate.mark_row(request, _user_row_meta)
    if _text_injected:
        # The row keeps the mark, so a regenerate of its answer is context too.
        _user_row_meta[TEXT_INJECTED_META_KEY] = True
    return _user_row_meta
