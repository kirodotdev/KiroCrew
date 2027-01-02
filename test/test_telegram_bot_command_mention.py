"""A group command suffixed with this bot's name addresses it, in mention-only Topics."""

from __future__ import annotations

from kiro_crew.telegram.client import TelegramClient


def _mentions(text: str, entities: list[dict]) -> tuple[str, ...]:
    msg = {"message_id": 1, "chat": {"id": -1, "type": "supergroup"}, "text": text}
    return TelegramClient._build_inbound({**msg, "entities": entities}).mentions


def test_suffixed_command_names_its_bot() -> None:
    ent = [{"type": "bot_command", "offset": 0, "length": 19}]
    assert _mentions("/status@KiroCrewBot", ent) == ("kirocrewbot",)


def test_command_offset_follows_an_emoji_in_utf16_units() -> None:
    text = "😀 /new@KiroCrewBot"
    ent = [{"type": "bot_command", "offset": 3, "length": 16}]
    assert _mentions(text, ent) == ("kirocrewbot",)


def test_bare_command_names_no_bot() -> None:
    ent = [{"type": "bot_command", "offset": 0, "length": 7}]
    assert _mentions("/status", ent) == ()
