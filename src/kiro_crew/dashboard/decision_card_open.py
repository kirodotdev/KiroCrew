"""What a Bot may put on a decision card: the limits, and the check of one open request.

:func:`validate_open` turns the request into the card's stored fields, cleaned and
redacted, or raises :class:`CardError` saying how to fix it.
:mod:`kiro_crew.dashboard.decision_cards` keeps the card and serves these names too.
"""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import decision_card_chart, decision_card_images
from kiro_crew.dashboard.decision_card_checks import display_width, faults
from kiro_crew.dashboard.decision_card_look import validate_look
from kiro_crew.dashboard.decision_card_page import PageFault, check_page, check_picture
from kiro_crew.decision_cards_tag import bot_text

KINDS = frozenset({"choose", "go", "value", "confirm"})

MAX_ANSWERS = 4
TITLE_MAX_CHARS = 120
SUBTITLE_MAX_CHARS = 240
#: A label is measured in display units: a wide character (Chinese, Japanese, Korean,
#: full-width forms, emoji) counts 2, a combining mark, variation selector or joiner 0
#: and any other 1, so 24 units are 24 Latin letters
#: or 12 Chinese characters. A proposal: 12 Chinese characters is what fits the open
#: card's answer button beside its Recommended badge in the approved mock.
LABEL_MAX_CHARS = 24
#: Display units of an answer's ``effect``. A proposal: two lines on a phone.
EFFECT_MAX_CHARS = 60
#: The Bot's own page inside the card.
BODY_MAX_BYTES = 128 * 1024
#: "Recommended" written into an answer's label; the flag says it instead.
_RECOMMENDED_IN_LABEL = re.compile(r"\brecommended\b|推荐", re.IGNORECASE)
#: Display units of an answer's ``hint``: what it means beside its name ("9 GB").
HINT_MAX_CHARS = 16
#: A widget block opening or closing, in any case: the chat renderer's own tag.
_WIDGET_TAG = re.compile(r"<\s*(?:/\s*)?mcwidget\b", re.IGNORECASE)

_ANSWER_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
#: No answer may have this id: the Later button cards had once sends it, and an old message or
#: tab may still show that button.
_RETIRED_ANSWER_ID = "later"


class CardError(Exception):
    """A refusal with an HTTP status, a stable code and a message that says how to act."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def response(self) -> web.Response:
        return web.json_response({"error": self.message, "code": self.code}, status=self.status)


def _has_control(text: str) -> bool:
    return any((ord(ch) < 0x20 and ch != "\n") or ord(ch) == 0x7F for ch in text)


def _redact(text: str) -> str:
    """A Bot's words, redacted like any non-human text before anyone is shown them."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


def _clean(
    value: Any,
    field: str,
    limit: int,
    *,
    required: bool,
    units: bool = False,
) -> str:
    """*value* as a trimmed, redacted string within *limit* characters (with *units*, display
    units: ``display_width``), or a ``CardError``."""
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise CardError(400, "invalid_card", f"{field} must be a string")
    # Measured as stored: a redaction can make the text longer, and a reply over
    # the limit could never be sent. The Bot's tools clean a title the same way to name
    # its answer's tag (``decision_cards_tag``).
    text = bot_text(value)
    if not text:
        if required:
            raise CardError(400, "invalid_card", f"{field} is required")
        return ""
    # Characters are code points (``len`` of the text), so a Chinese or Hindi line
    # counts each character once, not by its UTF-8 bytes. A label counts display units.
    if units:
        size = display_width(text)
        if size > limit:
            raise CardError(
                400,
                "invalid_card",
                f"{field} is {size} units wide; the limit is {limit} (a Chinese, Japanese "
                "or Korean character or an emoji counts 2, a joiner or combining mark 0, "
                "any other character 1). "
                "Shorten it and put the detail in this chat.",
            )
    elif len(text) > limit:
        raise CardError(
            400,
            "invalid_card",
            f"{field} is {len(text)} characters; the limit is {limit}. "
            "Shorten it and put the detail in this chat.",
        )
    if _has_control(text) or "\n" in text:
        raise CardError(400, "invalid_card", f"{field} has control characters")
    return text


#: Proposal: room for a script that puts up to three marks on a letter (Thai, Hindi), at full width.
CHART_CHARS_PER_UNIT = 4


def _clean_chart_text(value: Any, field: str, limit: int, required: bool) -> str:
    text = _clean(value, field, limit, required=required, units=True)
    # A combining mark has no width, so width alone would let a short name carry millions of them.
    return _clean(text, field, limit * CHART_CHARS_PER_UNIT, required=required)


def validate_open(body: Any, files: dict[str, bytes] | None = None) -> dict[str, Any]:
    """The card fields of an open request, checked and normalized. Raises ``CardError``.

    *files* takes the pictures the card names, for the caller to keep
    (``decision_card_images.Pictures``).
    """
    from kiro_crew import dashboard_frame

    if not isinstance(body, dict):
        raise CardError(400, "invalid_body", "body must be a JSON object")
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise CardError(400, "invalid_card", f"kind must be a string, one of {sorted(KINDS)}")
    answers_in = body.get("answers")
    if not isinstance(answers_in, list) or not 1 <= len(answers_in) <= MAX_ANSWERS:
        raise CardError(400, "invalid_card", f"answers must be a list of 1 to {MAX_ANSWERS}")
    try:
        given = decision_card_images.take(body, _clean_chart_text)
    except PageFault as exc:
        raise CardError(400, "invalid_card", str(exc)) from None
    if files is not None:
        files.update(given.files)
    answers: list[dict[str, Any]] = []
    pictures: dict[str, str] = {}
    seen: set[str] = set()
    for i, raw in enumerate(answers_in):
        if not isinstance(raw, dict):
            raise CardError(400, "invalid_card", f"answers[{i}] must be an object")
        answer_id = raw.get("id")
        if not isinstance(answer_id, str) or not _ANSWER_ID_RE.fullmatch(answer_id):
            raise CardError(
                400, "invalid_card", f"answers[{i}].id must match {_ANSWER_ID_RE.pattern}"
            )
        if answer_id in seen or answer_id == _RETIRED_ANSWER_ID:
            raise CardError(400, "invalid_card", f"answers[{i}].id {answer_id!r} is taken")
        seen.add(answer_id)
        recommended = raw.get("recommended", False)
        if not isinstance(recommended, bool):
            raise CardError(400, "invalid_card", f"answers[{i}].recommended must be a boolean")
        label = raw.get("label")
        if isinstance(label, str) and _RECOMMENDED_IN_LABEL.search(label):
            # The tray draws the badge from the flag; written into the label it would
            # take the name's room and show twice.
            raise CardError(
                400,
                "invalid_card",
                f"answers[{i}].label names itself recommended. "
                "Take the word out of the label and set recommended: true.",
            )
        label = _clean_chart_text(label, f"answers[{i}].label", LABEL_MAX_CHARS, True)
        if any(a["label"] == label for a in answers):
            # The label is all the Bot reads back, so it has to tell the answers apart.
            raise CardError(400, "invalid_card", f"answers[{i}].label {label!r} is taken")
        # ``send`` always says the label: an open tab or an older gateway reads it.
        answers.append({"id": answer_id, "label": label, "send": label, "recommended": recommended})
        effect = _clean_chart_text(
            raw.get("effect"), f"answers[{i}].effect", EFFECT_MAX_CHARS, False
        )
        if effect:
            answers[-1]["effect"] = effect
        hint = _clean_chart_text(raw.get("hint"), f"answers[{i}].hint", HINT_MAX_CHARS, False)
        if hint:
            answers[-1]["hint"] = hint
        final = raw.get("final", False)
        if not isinstance(final, bool):
            raise CardError(400, "invalid_card", f"answers[{i}].final must be a boolean")
        if final:
            answers[-1]["final"] = True
        if i in given.pictures:
            pictures[answer_id] = given.pictures[i]
        elif raw.get("picture") is not None:
            try:
                pictures[answer_id] = check_picture(raw["picture"], _redact)
            except PageFault as exc:
                raise CardError(400, "invalid_card", f"answers[{i}].picture {exc}") from None
    if sum(1 for a in answers if a["recommended"]) > 1:
        raise CardError(400, "invalid_card", "at most one answer can be recommended")
    if any(a.get("final") for a in answers):
        # What cannot be taken back is never picked for the person, nor pressed by habit.
        for a in answers:
            a["recommended"] = False
    body_html = body.get("body_html")
    drawn_page = False
    if body_html is not None:
        if not isinstance(body_html, str):
            raise CardError(400, "invalid_card", "body_html must be a string")
        try:
            body_bytes = body_html.encode("utf-8")
        except UnicodeEncodeError:
            raise CardError(400, "invalid_card", "body_html must be valid UTF-8 text") from None
        if len(body_bytes) > BODY_MAX_BYTES:
            raise CardError(
                400,
                "invalid_card",
                f"body_html is over {BODY_MAX_BYTES} bytes; shorten it",
            )
        try:
            dashboard_frame.validate_page(body_html)
        except dashboard_frame.PageError as exc:
            raise CardError(400, "invalid_card", f"body_html: {exc}") from None
        if _WIDGET_TAG.search(body_html):
            # The chat renderer runs a widget block in a scripted frame with the chat's
            # bridges; the card's page is evidence only.
            raise CardError(400, "invalid_card", "body_html cannot hold an <mcwidget> block")
        try:
            body_html, drawn_page = check_page(body_html, _redact)
        except PageFault as exc:
            raise CardError(400, "invalid_card", str(exc)) from None
    look: dict[str, Any] = {}
    media: dict[str, Any] = {}
    try:
        if body.get("look") is not None:
            look, art = validate_look(body["look"], _redact)
            if art:
                media["art"] = art
        drawn = decision_card_chart.validate_drawn(body, _clean_chart_text)
    except (PageFault, decision_card_chart.ChartError) as exc:
        raise CardError(400, "invalid_card", str(exc)) from None
    if pictures:
        media["pictures"] = pictures
    card = {
        "kind": kind,
        "title": _clean(body.get("title"), "title", TITLE_MAX_CHARS, required=True),
        "subtitle": _clean(body.get("subtitle"), "subtitle", SUBTITLE_MAX_CHARS, required=False),
        "answers": answers,
        "body_html": body_html or "",
        **({"drawn": True} if drawn_page else {}),
        **({"look": look} if look else {}),
        **({"media": media} if media else {}),
        **({"images": given.images} if given.images else {}),
        **drawn,
    }
    if wrong := faults(card):
        raise CardError(400, "invalid_card", ". Also, ".join(wrong))
    return card
