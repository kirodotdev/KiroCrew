"""A Bot's decision card tools on ``kirocrew-mate``: open, withdraw and list its own cards.

Listed only while the ``decision_cards`` Feature Preview is on (``mcp_mate_tool_list``,
which imports this module only then, and ``mcp_mate`` imports it only for a call); each call
still goes to the gateway, which refuses with ``decision_cards_preview_off`` when it is
off, so a Bot whose engine listed the tools before the switch went off is told plainly.
The gateway owns the cards (``kiro_crew.dashboard.decision_cards``); every call here is one
round trip under the caller's own verified session key, and nothing is kept in this
process.

Light on purpose: with the preview on, the tool list imports it before the server answers
``tools/list``, so it names the gateway's limits as literals
(``test_decision_cards_bot_tools.py`` pins them equal) rather than importing the gateway
module.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

from kiro_crew.decision_cards_tag import answer_tag_for

#: The gateway's limits (``decision_cards``), named for the tool schema.
TITLE_MAX_CHARS = 120
SUBTITLE_MAX_CHARS = 240
LABEL_MAX_CHARS = 24
SEND_MAX_CHARS = 600
MAX_ANSWERS = 4
BODY_MAX_BYTES = 128 * 1024
KINDS = ("choose", "go", "value", "confirm")
LOOKS = ("paper", "ledger", "letter")
CHART_TYPES = ("checks", "scale", "timeline")

OPEN = "decision_card"
WITHDRAW = "decision_card_withdraw"
LIST = "decision_card_list"
NAMES = frozenset({OPEN, WITHDRAW, LIST})

_SKILL = (
    "Read the decision-cards skill (skill_search, action=read, key decision-cards) before "
    "your first card."
)


def definitions() -> list[dict[str, Any]]:
    """The three tool descriptors."""
    answer = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,31}$"},
            # No ``maxLength``: it counts code points and the limit is a width, so it would
            # refuse a label whose accents are written apart. The gateway measures it.
            "label": {"type": "string"},
            "send": {"type": "string", "maxLength": SEND_MAX_CHARS},
            "recommended": {"type": "boolean"},
        },
        "required": ["id", "label", "send"],
        "additionalProperties": False,
    }
    return [
        {
            "name": OPEN,
            "description": (
                "Ask the person one decision they must make, as a card in their "
                "dashboard, and keep working: it does not wait. The person presses one "
                "answer later, maybe hours later, and its `send` text then arrives in "
                "this chat as a message that starts with `[Decision card: <title>]`. "
                "`kind` is required: `choose`, `go`, `value` or `confirm`. "
                "`label` is the button the person reads and presses (a few words); `send` "
                "is the label spelled out, never extra instructions. Keep the card short: "
                "`title` is one question (at most 120 characters), `subtitle` is at most two "
                "short sentences on what differs between the answers (at most 240), and "
                f"each `label` is two or three words (at most {LABEL_MAX_CHARS} units wide: a Chinese, "
                "Japanese, Korean or full-width character or an emoji counts 2); a longer "
                "field is refused, "
                "and a report, a log or background goes in this chat, not the card. Mark at "
                "most one answer `recommended` with the flag, never by writing it into the "
                "label. Show the evidence, do not describe it: the person sees it as the "
                "card opens. `chart` is facts the dashboard draws: `checks` (rows of "
                '{name, state: "ok" or "bad", note}), `scale` ({unit, limit, to, values}: '
                "values against an upper limit) or `timeline` (rows of {name, from, to, "
                "move_to} as HH:MM in the person's local time; a `to` earlier than `from` is "
                "the next day). `body_html` is an optional evidence page in "
                "plain HTML: p, br, b/strong, i/em, ul/ol/li, h1-h6 (a bold line; a short "
                "h4 with a digit is drawn as one big number), "
                "code and pre, and a link, which shows its text and address; any other "
                "element, a comment or an `<mcwidget>` block is refused. Never use a card for a tool "
                "approval or a credential. " + _SKILL
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "maxLength": TITLE_MAX_CHARS},
                    "subtitle": {"type": "string", "maxLength": SUBTITLE_MAX_CHARS},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "answers": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_ANSWERS,
                        "items": answer,
                    },
                    "later_send": {"type": "string", "maxLength": SEND_MAX_CHARS},
                    "body_html": {"type": "string", "maxLength": BODY_MAX_BYTES},
                    "chart": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "enum": list(CHART_TYPES)},
                            "rows": {"type": "array", "items": {"type": "object"}},
                            "unit": {"type": "string"},
                            "limit": {"type": "number"},
                            "to": {"type": "number"},
                            "values": {"type": "array", "items": {"type": "number"}},
                        },
                        "required": ["type"],
                        "additionalProperties": False,
                    },
                    "look": {"type": "string", "enum": list(LOOKS)},
                },
                "required": ["title", "kind", "answers"],
                "additionalProperties": False,
            },
        },
        {
            "name": WITHDRAW,
            "description": (
                "Take back one of your open decision cards: when a message the person "
                "typed has settled it, or the question no longer matters. A typed "
                "message never closes a card by itself."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"card_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}},
                "required": ["card_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": LIST,
            "description": (
                "Your own decision cards that are still open or being answered: id, "
                "title, kind, status, age and expiry. Call it before you open a card "
                "(after a compaction or a restart too), so you never open a second card "
                "for a question that already has one."
            ),
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    ]


#: Gateway refusal code -> what the Bot does next.
_NEXT = {
    "invalid_card": "Fix that field and call decision_card again.",
    "decision_card_limit": "Withdraw a card that no longer matters, or open this one "
    "with a smaller body_html.",
    "decision_card_bot_limit": "Withdraw one of your own cards that no longer matters, "
    "or open this one with a smaller body_html.",
    "checkpoint_failed": "The card is not open. Call decision_card again.",
    "store_unavailable": "The card is not open. Ask your question in this chat instead.",
    "decision_cards_preview_off": "Decision cards are turned off. Ask your question in "
    "this chat instead.",
}

#: The same refusals for a withdrawal or a list, which leave every card as it was:
#: telling the Bot the card is gone would have it open a second one.
_NEXT_KEEPS_CARDS = {
    WITHDRAW: {
        "checkpoint_failed": "The card is still open. Call decision_card_withdraw again "
        "with the same card_id.",
        "store_unavailable": "The card was not withdrawn. Call decision_card_withdraw "
        "again with the same card_id later.",
    },
    LIST: {
        "store_unavailable": "Your cards cannot be read right now; that does not mean "
        "you have none. Call decision_card_list again later before you open a card.",
    },
}


#: A withdrawal or a list whose reply was lost: neither changes what is open.
_UNCONFIRMED = {
    WITHDRAW: "The withdrawal is not confirmed. Calling decision_card_withdraw again with "
    "the same card_id is safe.",
    LIST: "Your cards cannot be read right now; that does not mean you have none. Call "
    "decision_card_list again later before you open a card.",
}


def _unconfirmed_open(card_id: str, title: str, d: dict[str, Any]) -> str:
    """An open whose reply was lost: the card may be open, or even answered."""
    return (
        f"Error: {d.get('error')} (no reply from the gateway)\n"
        f"Decision card {card_id} is not confirmed open. Do not open it again yet. Call "
        f"decision_card_list: if {card_id} is listed, it is open. If it is not, look in "
        f"this chat for a message that starts with {answer_tag_for(title)}, which is "
        "its answer. Open the card again only when neither is there."
    )


def _refusal(name: str, d: dict[str, Any]) -> str | None:
    if not d.get("error"):
        return None
    code = str(d.get("code") or "")
    text = f"Error: {d['error']}" + (f" ({code})" if code else "")
    if name == OPEN or code == "decision_cards_preview_off":
        nxt = _NEXT.get(code)
    else:
        nxt = _NEXT_KEEPS_CARDS.get(name, {}).get(code)
    return f"{text}\n{nxt}" if nxt else text


def call(
    name: str,
    args: dict[str, Any],
    session_key: str,
    post: Callable[..., dict[str, Any]],
    off_dashboard: Callable[[str, str], str],
) -> str:
    """Run one of the three tools for the verified *session_key*."""
    if name == OPEN:
        body = {k: v for k, v in args.items()}
        body["card_id"] = uuid.uuid4().hex
        d = post("/api/agent-decision/open", body, session_key=session_key)
        if d.get("transport_error"):
            # Never sent again from here: the card may be open, and may even be answered
            # already, in which case the gateway has dropped this id and a second post
            # would open it anew. The Bot checks instead.
            return _unconfirmed_open(body["card_id"], str(args.get("title", "")), d)
    elif name == WITHDRAW:
        card_id = str(args.get("card_id") or "")
        d = post(f"/api/agent-decision/{card_id}/withdraw", {}, session_key=session_key)
    else:
        d = post("/api/agent-decision/list", {}, session_key=session_key)
    if d.get("code") in ("not_a_bot_thread", "session_unattested"):
        return off_dashboard(name, str(d.get("error") or ""))
    if d.get("transport_error"):
        return f"Error: {d.get('error')} (no reply from the gateway)\n{_UNCONFIRMED[name]}"
    refused = _refusal(name, d)
    if refused:
        return refused
    if name == OPEN:
        return (
            f"Opened decision card {d.get('card_id')}: \"{args.get('title', '')}\". The "
            "person answers it later; do not wait for it or ask about it again now. The "
            "answer arrives in this chat as a message that starts with "
            f"{answer_tag_for(str(args.get('title', '')))}."
        )
    if name == WITHDRAW:
        if d.get("withdrawn"):
            return f"Withdrew decision card {args.get('card_id')}."
        return (
            f"Decision card {args.get('card_id')} is not open (already answered, "
            "withdrawn or expired)."
        )
    return json.dumps({"cards": d.get("cards") or []}, ensure_ascii=False, indent=2)
