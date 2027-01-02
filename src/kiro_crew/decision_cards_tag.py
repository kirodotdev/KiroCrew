"""The words a decision card's answer opens with, shared by the store and the Bot's tools.

The gateway writes an answer into the Bot's chat as ``[Decision card: <title>] <label>``.
The Bot's tools tell it which message to look for, so both sides build that tag here, from
the title as the store keeps it. Light on purpose: the Bot's tool module imports it, and
the security redactor loads only when a title is cleaned.
"""

from __future__ import annotations


def bot_text(value: str) -> str:
    """*value* as the store keeps a Bot's words: hidden characters dropped, the ends
    trimmed, credentials and exfiltration links redacted."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls
    from kiro_crew.validation import strip_hidden_unicode

    text = strip_hidden_unicode(value).strip()
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


def decision_turn_tag(title: str) -> str:
    """``[Decision card: <title>] ``: the tag an answer's turn opens with.

    *title* is the stored title (:func:`bot_text`). It is the Bot's own words coming
    back, never the person's; square brackets in it become round ones so it cannot
    close the tag early.
    """
    shown = title.replace("[", "(").replace("]", ")")
    return f"[Decision card: {shown}] "


def answer_tag_for(raw_title: str) -> str:
    """The tag the answer to a card opened with *raw_title* will open with, without its
    trailing space."""
    return decision_turn_tag(bot_text(raw_title)).rstrip()
