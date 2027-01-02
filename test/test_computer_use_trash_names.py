"""A drag onto the Trash is known by the word that the dashboard itself has for the place.

A file of its own, since a change of the website alone runs every test file that reads its files.
"""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew.computer_use.desktop_agent import never

LOCALES = Path(__file__).parents[1] / "website/src/i18n/locales"
#: A made-up language, and the English strings that ``en.json`` does not hold.
NO_LANGUAGE = frozenset({"en-XA", "en.manual"})


def test_the_dashboards_word_for_the_trash_is_known_in_each_of_its_languages():
    """Read from its files, so a new language joins on its own."""
    words = {
        one.stem: json.loads(one.read_text(encoding="utf-8"))["pages"]["sessionStorage"]["trash"]
        for one in LOCALES.glob("*.json")
        if one.stem not in NO_LANGUAGE
    }
    assert words["en"] == "Trash"
    assert {name: word for name, word in words.items() if not never.is_trash(word)} == {}
