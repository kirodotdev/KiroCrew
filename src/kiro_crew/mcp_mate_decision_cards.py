"""A Bot's decision card tools on ``kirocrew-mate``: open, withdraw and list its own cards.

Listed only while the ``decision_cards`` Feature Preview is on (``mcp_mate_tool_list``,
which imports this module only then, and ``mcp_mate`` imports it only for a call); each call
still goes to the gateway, which refuses with ``decision_cards_preview_off`` when it is
off, so a Bot whose engine listed the tools before the switch went off is told plainly.
The gateway owns the cards (``kiro_crew.dashboard.decision_cards``); every call here is one
round trip under the caller's own verified session key, and nothing is kept in this
process. A picture named by its path is read here (:func:`_with_pictures`), where a Bot's own
file reads are allowed or refused, so the gateway gets its bytes and never opens a Bot's path.

Light on purpose: with the preview on, the tool list imports it before the server answers
``tools/list``, so it names the gateway's limits as literals
(``test_decision_cards_bot_tools.py`` pins them equal) rather than importing the gateway
module.
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from collections.abc import Callable
from typing import Any

from kiro_crew.decision_cards_tag import answer_tag_for

#: The gateway's limits (``decision_cards``), named for the tool schema.
TITLE_MAX_CHARS = 120
SUBTITLE_MAX_CHARS = 240
LABEL_MAX_CHARS = 24
EFFECT_MAX_CHARS = 60
HINT_MAX_CHARS = 16
MAX_ANSWERS = 4
BODY_MAX_BYTES = 128 * 1024
PICTURE_MAX_BYTES = 48 * 1024
KINDS = ("choose", "go", "value", "confirm")
#: The charts named to a Bot. The gateway takes two more, and ``big``, from one that read an
#: older list; a Bot draws those itself now.
CHART_TYPES = ("checks", "changes")
READING_MAX = 100
EVIDENCE_MAX = 300
CARD_MAX = 680
#: Real pictures (``decision_card_images``).
IMAGES_MAX = 4
CAPTION_MAX_CHARS = 24
SOURCE_MAX_BYTES = 15 * 1024 * 1024
SOURCES_MAX_BYTES = 20 * 1024 * 1024
SOURCE_PIXELS_MAX = 16_000_000
#: Seconds the gateway gets to read and shrink them.
PICTURES_TIMEOUT = 90

OPEN = "decision_card"
WITHDRAW = "decision_card_withdraw"
LIST = "decision_card_list"
PICTURE = "command_picture"
NAMES = frozenset({OPEN, WITHDRAW, LIST, PICTURE})
#: The gateway's limits for a command's picture (``command_pictures``).
COMMAND_MAX_CHARS = 16_000
COMMAND_PICTURE_MAX_BYTES = 16 * 1024

_SKILL = (
    "Read the decision-cards skill (skill_search, action=read, key decision-cards) before "
    "your first card after each [REPLY FORMAT RULES] block, also when you read it before: "
    "updates change it. Never use a saved copy."
)


def definitions() -> list[dict[str, Any]]:
    """The four tool descriptors."""
    answer = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,31}$"},
            # No ``maxLength``: it counts code points and the limit is a width, so it would
            # refuse a label whose accents are written apart. The gateway measures it.
            "label": {
                "type": "string",
                "description": "The button, and the words that arrive in this chat when it is "
                "pressed: the action in two or three words, different on every answer, at most "
                f"{LABEL_MAX_CHARS} units wide (a Chinese, Japanese, Korean or full-width "
                "character or an emoji counts 2). Never write recommended into it.",
            },
            "effect": {
                "type": "string",
                "description": 'What happens if it is picked, with no "I" or "you": one sentence, '
                f"at most {EFFECT_MAX_CHARS} units wide. Give every answer one, or none.",
            },
            "hint": {
                "type": "string",
                "description": 'What the answer means beside its name, such as "9 GB", with no "I" '
                f'or "you": at most {HINT_MAX_CHARS} units wide, on every answer or none. '
                "Not with effect.",
            },
            "picture": {
                "type": "string",
                "description": "What the answer looks like, 4:3, on every answer or none: the "
                "absolute path of a PNG, JPEG, WebP or GIF file, or an <svg> as text, at most "
                f"{PICTURE_MAX_BYTES // 1024} KiB. Write its colours out as #rrggbb: the card's "
                "var() colours do not reach it and turn black. Never type out a data: URL.",
            },
            "recommended": {
                "type": "boolean",
                "description": "On one answer at most, and on no card with a final answer.",
            },
            "final": {
                "type": "boolean",
                "description": "true when the answer deletes something, sends something to other "
                "people or spends money. The person then picks and presses Send.",
            },
        },
        # Open to other keys: a client that checks this schema must not refuse an answer that
        # still words what it sends (``send``), which the gateway ignores.
        "required": ["id", "label"],
    }
    return [
        {
            "name": OPEN,
            "description": (
                "Ask the person one thing that waits on them, as a card in their dashboard: "
                "required for anything that waits on them, even when you cannot go on without "
                "the answer. The call does not wait: go on with other work, or end your turn. "
                "The person presses one answer later, maybe hours later, and its label, "
                "or words they typed instead, then arrives in this chat as a message that "
                "starts with `[Decision card: <title>]`. `Not answered` there means the person "
                "will not answer: never a yes, never your recommended answer. Skip the step that "
                "needed it, do not open that card again, and go on with the rest.\n"
                "The person has not read this chat. The card tells them the story behind the "
                "question, shows what decides it in a picture (`body_html`), and says where each "
                f"answer leads. The page holds at most {READING_MAX} words (a Chinese character "
                "counts 1, an English word 1.5).\n"
                "A question about a picture, a screenshot or a design carries the picture "
                "itself, in `images`, by its path: one that is only in this chat does not count.\n"
                "A card shows evidence in one way: `images`, or a drawing, or a `chart`, or an `effect`, "
                "`hint` or `picture` on every answer. A card with none is refused, and so is a "
                "page with a script, a link, a form or anything loaded from elsewhere.\n"
                "The first call with a drawing may give you a picture of the card instead of "
                "opening it: look at it, make it better, and call again with its `draft` id.\n"
                "Never use a card for a tool approval or a credential, nor ask for a password "
                "or token on one. " + _SKILL
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "maxLength": TITLE_MAX_CHARS,
                        "description": "One question.",
                    },
                    "subtitle": {
                        "type": "string",
                        "maxLength": SUBTITLE_MAX_CHARS,
                        "description": "What this is about and why you ask now, in a sentence or two.",
                    },
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "answers": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_ANSWERS,
                        "items": answer,
                    },
                    "look": {
                        "type": "object",
                        "description": "The card's colours, as #rrggbb, and its backdrop. With a "
                        "Dashboard page of your own leave it out: the card takes that page's "
                        "colours. Only if its theme tokens do not set --bg, --text and --accent, "
                        "and --muted if there is one, as #rgb or #rrggbb with the contrast below, "
                        "give the page's colours here, made to read. Without a page, give it "
                        "the question's own world. "
                        "surface is the ground; ink, muted (small text) and accent must read on "
                        "it: contrast 7, 4.5 and 3 to 1. art is one <svg> behind the card: "
                        "full in its outer 6px, held to opacity 0.2 behind the words. Shapes with "
                        "fill and stroke attributes only: no text, no style.",
                        "properties": {
                            **{k: {"type": "string"} for k in ("surface", "ink", "muted")},
                            "accent": {"type": "string"},
                            "radius": {"type": "number", "description": "2 to 20."},
                            "title": {"type": "string", "enum": ["sans", "serif"]},
                            "art": {"type": "string"},
                        },
                        "required": ["surface", "ink", "muted", "accent"],
                    },
                    "body_html": {
                        "type": "string",
                        "maxLength": BODY_MAX_BYTES,
                        "description": "Your drawing between the title and the answers: HTML "
                        "with a <style> and inline SVG, a still picture as wide as the card. "
                        "Never fix its width: give an <svg> a viewBox and width 100%, so it "
                        "scales (without a viewBox a narrow card cuts it off), and no text "
                        "smaller than 1/28 of the viewBox's width. It is at most "
                        f"{EVIDENCE_MAX}px high, and the whole card with its title and answers "
                        f"{CARD_MAX}px, in the narrowest card and in the widest: a "
                        "taller one is refused. Your colours are "
                        "var(--surface), var(--ink), var(--muted) and var(--accent).",
                    },
                    "images": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": IMAGES_MAX,
                        "description": "The real pictures the question is about, shown whole; "
                        "a press enlarges one. One is best; two stand side by side. Each is a "
                        "PNG, JPEG, WebP or GIF file you can read, at most "
                        f"{SOURCE_MAX_BYTES // 1024**2} MB and {SOURCE_PIXELS_MAX // 10**6} "
                        "million pixels: shrink a larger one first. The card keeps its own copy. Not "
                        "with a drawing, a chart or an answer's picture.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string", "description": "Its absolute path."},
                                "caption": {
                                    "type": "string",
                                    "description": "What tells it from the others, at most "
                                    f"{CAPTION_MAX_CHARS} units wide. Needed on each when there "
                                    "are two or more.",
                                },
                            },
                            "required": ["path"],
                        },
                    },
                    "chart": {
                        "type": "object",
                        "description": "Plain rows the dashboard draws, when they are the whole "
                        "story; else draw your own. checks: 1 to 4 of {name, "
                        'state: "ok" or "bad", note}, for what passed and failed. changes: 1 to '
                        "4 of {name, now, to}, for what is set now and after.",
                        "properties": {
                            "type": {"type": "string", "enum": list(CHART_TYPES)},
                            "rows": {"type": "array", "items": {"type": "object"}},
                        },
                        "required": ["type", "rows"],
                    },
                    "draft": {
                        "type": "string",
                        "pattern": "^[0-9a-f]{32}$",
                        "description": "Only when you send a card again after you looked at its "
                        "picture: the id that came with the picture. That call opens the card.",
                    },
                },
                # Open to other keys as an answer is; ``validate_tool_args`` names a wrong one.
                "required": ["title", "kind", "answers"],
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
                "title, kind, status, age and expiry. A `draft` is one you have the picture of "
                "and did not send again: it opens by itself in `opens_in_secs`. Call it before "
                "you open a card (after a compaction or a restart too), so you never open a second card "
                "for a question that already has one."
            ),
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": PICTURE,
            "description": (
                "Draw what a shell command does, for the card on which the person allows it or "
                "runs it. Call it just before a command that waits for the person and changes "
                "something they care about (a deploy, a delete, a sign-in), or before the reply "
                "that hands them a run-yourself command. Not for a small or read-only command: "
                "its card is good without. Then run exactly the same command in this turn. The "
                "card shows the real command under your picture; if the command differs by one "
                "character, or comes in a later turn, the card has no picture."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "maxLength": COMMAND_MAX_CHARS,
                        "description": "The command, exactly as you will run it or write it in "
                        "the run-yourself block.",
                    },
                    "picture": {
                        "type": "string",
                        "maxLength": COMMAND_PICTURE_MAX_BYTES,
                        "description": 'One <svg viewBox="0 0 384 H"> as text, H from 40 to 160, '
                        "that shows at a glance what changes and what stays: before and after, "
                        "or the steps. Few words, font-size 14 or more, no font-family, style or "
                        "class; put fill and stroke on each shape. It stands on your card's own "
                        "ground. Draw no button, lock or command line.",
                    },
                },
                "required": ["command", "picture"],
                "additionalProperties": False,
            },
        },
    ]


#: Gateway refusal code -> what the Bot does next.
_NEXT = {
    "invalid_card": "The card is not open. Fix this and call decision_card again; do not "
    "ask in chat instead.",
    "decision_card_limit": "Withdraw a card that no longer matters, or open this one "
    "with a smaller body_html.",
    "decision_card_bot_limit": "Withdraw one of your own cards that no longer matters, "
    "or open this one with a smaller body_html.",
    "decision_card_draft_gone": "Look in this chat for its answer. When there is none and the "
    "question still matters, call decision_card again without draft.",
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
    PICTURE: {
        "invalid_picture": "Fix this and call command_picture again, or go on: the command's "
        "card is good without a picture.",
    },
}


#: A withdrawal or a list whose reply was lost: neither changes what is open.
_UNCONFIRMED = {
    WITHDRAW: "The withdrawal is not confirmed. Calling decision_card_withdraw again with "
    "the same card_id is safe.",
    LIST: "Your cards cannot be read right now; that does not mean you have none. Call "
    "decision_card_list again later before you open a card.",
    PICTURE: "The picture may be missing. Go on with the command: its card is good without one.",
}


def _unconfirmed_open(card_id: str, title: str, d: dict[str, Any]) -> str:
    """An open whose reply was lost: the card may be open, or even answered."""
    return (
        f"Error: {d.get('error')} (no reply from the gateway)\n"
        f"Decision card {card_id} is not confirmed open. Do not open it again yet. Call "
        f"decision_card_list: if {card_id} is listed, it is open, or a draft that opens by "
        "itself. If it is not, look in "
        f"this chat for a message that starts with {answer_tag_for(title)}, which is "
        "its answer. Open the card again only when neither is there."
    )


def _look_first(d: dict[str, Any], args: dict[str, Any]) -> str:
    """The card is a draft: where its picture is, and what opens it."""
    title = str(args.get("title", ""))
    draft = d["draft"]
    drawing = draft.get("drawing") or {}
    phone, computer, words = (int(drawing.get(k) or 0) for k in ("phone", "computer", "words"))
    tall = max(int(drawing.get(k) or 0) for k in ("phone_card", "computer_card"))
    return (
        f'Not open yet: the person has not been asked "{title}". This is your card as they '
        f"will see it on a narrow phone: {draft.get('path')}\n"
        f"({draft.get('width')}x{draft.get('height')} png. Your drawing is "
        f"{phone}px high there and {computer}px in the widest card, the whole card "
        f"{tall} of the {CARD_MAX}px it may be"
        f", and counts {words} words of the {READING_MAX} it may hold.)\n"
        "Open the file with your file-read tool now and look at it as someone who has not read "
        "this chat. Make it better until you are pleased with it, then call decision_card "
        f'again with the whole card and draft "{d.get("card_id")}": that call opens it. If '
        "you do not, the card opens by itself, as it is in this picture, in "
        f"{int(draft.get('opens_in') or 0) // 60} minutes. Its answer arrives in this chat "
        f"as a message that starts with {answer_tag_for(title)}."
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


class _PictureError(Exception):
    """A picture that cannot be read, in words for the Bot."""


def _read_picture(where: str, path: object, room: int) -> bytes:
    """The bytes of the file at *path* as this chat reads it (``mcp_sent_file``), through the
    gate a chat's own pictures are read by (``chat_attachments``): a regular file, no link, no
    second name, nothing sensitive."""
    from kiro_crew.hooks import FileTooLargeError
    from kiro_crew.mcp_sent_file import LinkedFileError, NotCopiedError, read_chat_file

    path = path.strip() if isinstance(path, str) else ""
    if not os.path.isabs(path):
        raise _PictureError(f"{where} must be the absolute path of a picture file")
    big = f"{where} is too large: {{}} MB is the limit{{}}. Save a smaller copy and send that"
    try:
        data = read_chat_file(path, OPEN, where)
    except FileTooLargeError:
        raise _PictureError(big.format(SOURCE_MAX_BYTES // 1024**2, "")) from None
    except LinkedFileError:
        raise _PictureError(f"{where} is a link. Send the path of the file itself") from None
    except NotCopiedError as exc:
        raise _PictureError(f"{where}: {exc}") from None
    if data is None:
        raise _PictureError(
            f"{where} cannot be read: no such file, or not one you may read. Save a copy in your "
            "working folder and send that path"
        )
    if len(data) > room:
        raise _PictureError(big.format(SOURCES_MAX_BYTES // 1024**2, " for one card's together"))
    return data


def _with_pictures(args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """*args* with the bytes of each picture named by a path in the path's place, and whether
    there is one. The gateway checks and rewrites them (``decision_card_images.take``)."""
    room, found = SOURCES_MAX_BYTES, False

    def data(where: str, path: object) -> str:
        nonlocal room, found
        raw = _read_picture(where, path, room)
        room, found = room - len(raw), True
        return base64.b64encode(raw).decode("ascii")

    body = dict(args)
    if isinstance(args.get("images"), list):
        body["images"] = [
            {"caption": image.get("caption"), "data": data(f"images[{i}].path", image.get("path"))}
            for i, image in enumerate(args["images"][: IMAGES_MAX + 1])
            if isinstance(image, dict)
        ]
    if isinstance(args.get("answers"), list):
        body["answers"] = answers = list(args["answers"])
        for i, answer in enumerate(answers[:MAX_ANSWERS]):
            path = answer.get("picture") if isinstance(answer, dict) else None
            if isinstance(path, str) and os.path.isabs(path.strip()):
                rest = {k: v for k, v in answer.items() if k != "picture"}
                answers[i] = {**rest, "picture_data": data(f"answers[{i}].picture", path)}
    return body, found


def call(
    name: str,
    args: dict[str, Any],
    session_key: str,
    post: Callable[..., dict[str, Any]],
    off_dashboard: Callable[[str, str], str],
) -> str:
    """Run one of the four tools for the verified *session_key*."""
    if name == OPEN:
        try:
            body, pictured = _with_pictures(args)
        except _PictureError as exc:
            return f"Error: {exc} (invalid_card)\n{_NEXT['invalid_card']}"
        body["card_id"] = str(args.get("draft") or uuid.uuid4().hex)
        body["preview"] = True
        wait: dict[str, Any] = {"timeout": PICTURES_TIMEOUT} if pictured else {}
        d = post("/api/agent-decision/open", body, session_key=session_key, **wait)
        if d.get("transport_error"):
            # Never sent again from here: the card may be open, and may even be answered
            # already, in which case the gateway has dropped this id and a second post
            # would open it anew. The Bot checks instead.
            return _unconfirmed_open(body["card_id"], str(args.get("title", "")), d)
    elif name == WITHDRAW:
        card_id = str(args.get("card_id") or "")
        d = post(f"/api/agent-decision/{card_id}/withdraw", {}, session_key=session_key)
    elif name == PICTURE:
        body = {k: args.get(k) for k in ("command", "picture")}
        d = post("/api/agent-decision/command-picture", body, session_key=session_key)
    else:
        d = post("/api/agent-decision/list", {}, session_key=session_key)
    if d.get("code") in ("not_a_bot_thread", "session_unattested"):
        return off_dashboard(name, str(d.get("error") or ""))
    if d.get("transport_error"):
        return f"Error: {d.get('error')} (no reply from the gateway)\n{_UNCONFIRMED[name]}"
    refused = _refusal(name, d)
    if refused:
        return refused
    if name == OPEN and isinstance(d.get("draft"), dict):
        return _look_first(d, args)
    if name == OPEN:
        return (
            f"Opened decision card {d.get('card_id')}: \"{args.get('title', '')}\". The "
            "person answers it later; do not wait for it or ask about it again now. The "
            "answer arrives in this chat as a message that starts with "
            f"{answer_tag_for(str(args.get('title', '')))}."
        )
    if name == PICTURE:
        return "The picture is ready. Now run or hand over exactly that command, in this turn."
    if name == WITHDRAW:
        if d.get("withdrawn"):
            return f"Withdrew decision card {args.get('card_id')}."
        return (
            f"Decision card {args.get('card_id')} is not open (already answered, "
            "withdrawn or expired)."
        )
    return json.dumps({"cards": d.get("cards") or []}, ensure_ascii=False, indent=2)
