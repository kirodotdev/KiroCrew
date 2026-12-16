"""The Discord Bot picker finds a Bot thread across Unicode forms of its title and the query.

``DiscordSessionResume._bot_choices`` backs ``!bot <query>`` and the ``/bot`` type-ahead.
It compares the typed query with a thread's title, so a title stored in one Unicode
form (``é`` as one character) must still be found by a query typed in another (``e``
plus U+0301, or full-width letters), and the reverse. Both sides go through the shared
search fold, the one every transcript-search surface compares text with.
"""

from __future__ import annotations

import unicodedata
from types import SimpleNamespace

from kiro_crew import members as members_mod
from kiro_crew.discord.session_resume import DiscordSessionResume

_COMPOSED = "caf\u00e9"
_DECOMPOSED = unicodedata.normalize("NFD", _COMPOSED)
_FULLWIDTH = "\uff43\uff41\uff46\u00e9"


def _slot(key: str, title: str) -> SimpleNamespace:
    return SimpleNamespace(
        key=members_mod.DM_SLOT_KEY_PREFIX + key,
        mode=members_mod.DM_SLOT_MODE,
        display_title=title,
        agent=key,
        _history_key=None,
    )


def _picker(**titles: str) -> DiscordSessionResume:
    state = SimpleNamespace(_slots={name: _slot(name, title) for name, title in titles.items()})
    picker = object.__new__(DiscordSessionResume)
    picker._controller = SimpleNamespace(dashboard_state=state)
    return picker


def _titles(picker: DiscordSessionResume, query: str) -> list[str]:
    return [choice.title for choice in picker._bot_choices(query)]


class TestQueryInAnotherForm:
    def test_a_decomposed_query_finds_a_composed_title(self) -> None:
        picker = _picker(cafe="Caf\u00e9 helper", wide="Dev bot")
        assert _titles(picker, _DECOMPOSED) == ["Caf\u00e9 helper"]

    def test_a_full_width_query_finds_a_composed_title(self) -> None:
        picker = _picker(cafe="Caf\u00e9 helper", wide="Dev bot")
        assert _titles(picker, _FULLWIDTH) == ["Caf\u00e9 helper"]

    def test_a_composed_query_finds_a_title_stored_decomposed(self) -> None:
        picker = _picker(cafe=unicodedata.normalize("NFD", "Caf\u00e9 helper"), wide="Dev bot")
        assert _titles(picker, _COMPOSED) == [unicodedata.normalize("NFD", "Caf\u00e9 helper")]


class TestUnchangedMatching:
    def test_a_composed_query_still_finds_a_composed_title(self) -> None:
        picker = _picker(cafe="Caf\u00e9 helper", wide="Dev bot")
        assert _titles(picker, _COMPOSED) == ["Caf\u00e9 helper"]

    def test_an_ascii_query_matches_without_regard_to_case(self) -> None:
        picker = _picker(cafe="Caf\u00e9 helper", wide="Dev bot")
        assert _titles(picker, "DEV") == ["Dev bot"]
        assert _titles(picker, "dEv BoT") == ["Dev bot"]

    def test_an_empty_query_lists_every_bot_thread_in_title_order(self) -> None:
        picker = _picker(cafe="Caf\u00e9 helper", wide="Dev bot", zed="alpha")
        assert _titles(picker, "") == ["alpha", "Caf\u00e9 helper", "Dev bot"]

    def test_a_title_with_no_match_is_left_out(self) -> None:
        picker = _picker(cafe="Caf\u00e9 helper", wide="Dev bot")
        assert _titles(picker, "nothing like it") == []

    def test_the_agent_name_is_matched_as_well_as_the_title(self) -> None:
        picker = _picker(reviewer="Weekly notes")
        assert _titles(picker, "review") == ["Weekly notes"]

    def test_a_query_with_extra_whitespace_matches_across_the_title_spaces(self) -> None:
        picker = _picker(cafe="Caf\u00e9   helper")
        assert _titles(picker, "  caf\u00e9 \t helper ") == ["Caf\u00e9 helper"]

    def test_the_choice_keeps_its_key_and_the_whitespace_folded_title(self) -> None:
        picker = _picker(cafe=unicodedata.normalize("NFD", "Caf\u00e9   helper"))
        (choice,) = picker._bot_choices("caf")
        assert choice.title == unicodedata.normalize("NFD", "Caf\u00e9 helper")
        assert choice.key
