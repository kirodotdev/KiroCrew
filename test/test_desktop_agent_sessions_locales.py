"""``sessions_find`` finds a session in every language the dashboard ships, and in scripts
whose letters carry marks or joiners.

The shipped languages are read from the dashboard's locale files, so a new one joins on its
own. For each: the exact title, one word of it and a loose description, in every field and in
the chats, with the text and the ask composed (NFC) or decomposed (NFD), beside near
neighbours.
"""

from __future__ import annotations

import asyncio
import json
import unicodedata
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from chat_test_helpers import shown_session

from kiro_crew.dashboard import desktop_agent_sessions as das
from kiro_crew.dashboard import desktop_agent_sessions_find as daf
from kiro_crew.dashboard import desktop_agent_sessions_words as words
from kiro_crew.dashboard.desktop_agent_sessions import Entry
from kiro_crew.history import ConversationLog
from kiro_crew.history_vectors_search import MeaningHit, chunk_snippet

LOCALES = Path(__file__).parents[1] / "website/src/i18n/locales"
#: ``en.manual.json`` holds the English strings that ``en.json`` does not.
MANUAL = "en.manual"


class Language(NamedTuple):
    title: str
    word: str
    loose: str
    neighbours: tuple[str, ...]


def _language(path: Path) -> Language:
    """A row from the catalog's own names of pages: the session is "notifications
    settings", its neighbours are the other pages and that word less its last letters."""
    source = path.with_name(f"{MANUAL}.json") if path.stem == "en" else path
    nav = json.loads(source.read_text(encoding="utf-8"))["nav"]
    page, settings, schedule = nav["notifications"], nav["settings"], nav["schedule"]
    others = [nav[k] for k in ("home", "library", "webhooks", "discover", "channels")]
    return Language(
        title=f"{page} {settings}",
        word=page,
        loose=f"{schedule}, {settings}: {page}?",
        neighbours=(*others, schedule, page[: max(1, len(page) // 3)]),
    )


#: Scripts with marks or joiners, most of which the dashboard does not ship.
OTHERS = {
    "Hindi": Language(
        "लॉगिन पेज", "लॉगिन", "वह लॉगिन पेज वाला सत्र", ("लगन की तारीख", "पेड़ लगाना", "लॉटरी")
    ),
    "Tamil": Language(
        "உள்நுழைவு பக்கம்",
        "உள்நுழைவு",
        "அந்த உள்நுழைவு பக்கம் பற்றி",
        ("உள்ளூர் செய்தி", "பகல் உணவு"),
    ),
    "Telugu": Language(
        "లాగిన్ పేజీ", "లాగిన్", "ఆ లాగిన్ పేజీ గురించి", ("లాభం లెక్క", "పెళ్లి పనులు")
    ),
    "Arabic with harakat": Language(
        "صَفْحَةُ الدُّخُولِ",
        "الدُّخُولِ",
        "تِلْكَ صَفْحَةُ الدُّخُولِ أَمْسِ",
        ("صَفَرٌ قَادِمٌ", "الدُّبُّ الكَبِيرُ"),
    ),
    "Hebrew with niqqud": Language(
        "דַּף הַכְּנִיסָה",
        "הַכְּנִיסָה",
        "אוֹתוֹ דַּף הַכְּנִיסָה מֵאֶתְמוֹל",
        ("דֶּגֶל כָּחֹל", "הַכֶּלֶב שֶׁלִּי"),
    ),
    "Vietnamese": Language(
        "Sửa trang đăng nhập",
        "đăng",
        "cái trang đăng nhập hôm trước",
        ("Trăng rằm", "Đặng gia phả"),
    ),
    "Khmer": Language(
        "ទំព័រចូលគណនី", "ចូលគណនី", "កែទំព័រចូលគណនីម្សិលមិញ", ("ចុងសប្ដាហ៍", "ទំនិញថ្មី")
    ),
    "Persian with a non-joiner": Language(
        "صفحه‌ی ورود کاربر", "صفحه‌ی", "آن صفحه‌ی ورود که دیروز بود", ("صفر تا صد", "ورودی‌ها")
    ),
    "Sinhala with a joiner": Language(
        "ප්‍රවේශ පිටුව", "ප්‍රවේශ", "ඊයේ ප්‍රවේශ පිටුව ගැන", ("ප්‍රශ්න පත්‍රය", "පිටරට ගමන")
    ),
    "Malayalam with a joiner": Language(
        "ലോഗിന്‍ പേജ്", "ലോഗിന്‍", "ആ ലോഗിന്‍ പേജ് ശരിയാക്കിയത്", ("ലോകകപ്പ്", "പേന വാങ്ങാന്‍")
    ),
}
LANGUAGES = {
    **{path.stem: _language(path) for path in LOCALES.glob("*.json") if path.stem != MANUAL},
    **OTHERS,
}
FIELDS = ("title", "folder", "tag", "summary", "chat")
FORMS = ("NFC", "NFD")


def _roster(log: ConversationLog, field: str, texts: list[str]) -> list[Entry]:
    entries = []
    for i, text in enumerate(texts):
        slot = f"s{i}"
        fields: dict[str, Any] = {"title": f"#{i}", "folder": "", "tags": (), "summary": ""}
        if field == "chat":
            log.append(f"dashboard:{slot}", "user", text)
        elif field == "tag":
            fields["tags"] = (text,)
        else:
            fields[field] = text
        entries.append(
            Entry(
                slot=slot,
                identity=slot,
                file=f"dashboard_{slot}",
                state="idle",
                last_activity="",
                **fields,
            )
        )
    return entries


def test_every_shipped_locale_is_in_the_table() -> None:
    shipped = {path.stem for path in LOCALES.glob("*.json")} - {MANUAL}
    assert {"hi", "bn", "zh-CN", "tr"} <= shipped <= set(LANGUAGES)


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("language", sorted(LANGUAGES))
def test_the_session_is_found_first(tmp_path, language, field) -> None:
    row = LANGUAGES[language]
    wrong = []
    for text_form in FORMS:
        log = ConversationLog(base_dir=tmp_path / text_form)
        # The neighbours first, so a tie would not hide behind the order.
        texts = [unicodedata.normalize(text_form, t) for t in (*row.neighbours, row.title)]
        entries = _roster(log, field, texts)
        for ask in ("title", "word", "loose"):
            for ask_form in FORMS:
                query = unicodedata.normalize(ask_form, getattr(row, ask))
                out = asyncio.run(daf.find(log, entries, query))
                first = [shown_session(m) for m in out["matches"]][:1] == [entries[-1].slot]
                # Only a session whose title is the ask is the one, in every script and form.
                one = field == "title" and ask == "title"
                if not first or (one and out["say"].startswith("Nothing")):
                    wrong.append((ask, text_form, ask_form, out["say"], out.get("hint")))
    assert wrong == []


@pytest.mark.parametrize("language", sorted(LANGUAGES))
def test_no_cut_parts_a_letter_from_its_marks(language) -> None:
    text = " ".join([LANGUAGES[language].title] * 3)
    for form in FORMS:
        written = unicodedata.normalize(form, text)
        for cap in range(2, len(text)):
            shown = das.cut(written, cap)
            assert len(shown) <= cap
            rest = unicodedata.normalize("NFC", written)[len(shown.rstrip("…")) :].lstrip()
            assert not words.is_mark(rest[:1] or " "), (cap, shown)


@pytest.mark.parametrize("language", sorted(LANGUAGES))
def test_a_snippet_starts_and_ends_at_a_whole_letter(tmp_path, language) -> None:
    title = LANGUAGES[language].title
    log = ConversationLog(base_dir=tmp_path)
    for shift in range(6):
        slot = f"dashboard:s{shift}"
        text = "x" * shift + f"{title} " * 40 + "needle" + f" {title}" * 40
        log.append(slot, "user", text)
        snippet = log._content_snippet(slot, "needle")
        assert "needle" in snippet
        shown = snippet.strip("…")
        assert not words.is_mark(shown[0])
        flat = " ".join(text.split())
        assert not words.is_mark(flat[flat.index(shown) + len(shown)])


@pytest.mark.parametrize("language", sorted(LANGUAGES))
def test_a_snippet_of_a_close_meaning_has_whole_letters(language) -> None:
    text = f"{LANGUAGES[language].title} " * 12
    for width in range(8, 40):
        hit = MeaningHit("s", 1.0, 0, char_start=0, char_end=len(text))
        shown = chunk_snippet([text], hit, width).strip("…")
        assert not words.is_mark(shown[0])
        after = text.index(shown) + len(shown)
        assert not words.is_mark(text[after])
    # A chunk is itself cut by length, so its own ends can stand on a mark.
    for start in range(1, 20):
        hit = MeaningHit("s", 1.0, 0, char_start=start, char_end=start + 8)
        shown = chunk_snippet([text], hit, 200).removeprefix("…").removesuffix("…")
        assert not words.is_mark(shown[0])
        assert not words.is_mark(text[text.index(shown) + len(shown)])


@pytest.mark.parametrize("ask", ["صفحه‌ی", "ප්‍රවේශ", "लॉगिन", "الدُّخُولِ"])
def test_a_letter_with_marks_or_a_joiner_parts_no_word(ask) -> None:
    assert [word.text for word in words.ask_words(ask)] == [words.fold_text(ask)]


def test_a_short_term_after_an_emoji_is_a_whole_word_in_a_chat(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "chat", ["ship v20", "🏷️v2 is out", "❤️C++ too"])
    for ask, slot in (("v2", "s1"), ("C++", "s2")):
        out = asyncio.run(daf.find(log, entries, ask))
        assert shown_session(out["matches"][0]) == slot


@pytest.mark.parametrize(
    "text", ["❤️login page", "👩‍💻login page", "login❤️ page", "🏷️v2 login page"]
)
def test_the_marks_of_an_emoji_are_no_part_of_a_word(tmp_path, text) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "title", ["logo", text])
    out = asyncio.run(daf.find(log, entries, "v2 login" if "v2" in text else "login"))
    assert [shown_session(m) for m in out["matches"]][:1] == ["s1"]


@pytest.mark.parametrize("ask", ["PR 4411", "pr #4411", "PR-4411", "the session about PR 4411"])
@pytest.mark.parametrize(
    "text", ["#4411", "https://github.com/o/r/pull/4411", "see PR 4411", "pr-4411"]
)
def test_a_request_is_found_however_the_chat_writes_it(tmp_path, ask, text) -> None:
    log = ConversationLog(base_dir=tmp_path)
    entries = _roster(log, "chat", ["the pr of 44110", "a pretty 14411", f"Look at {text} again"])
    out = asyncio.run(daf.find(log, entries, ask))
    assert shown_session(out["matches"][0]) == "s2"
