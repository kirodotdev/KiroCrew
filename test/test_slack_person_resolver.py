"""Which listed person a mention or a plain name means: exactly one match, or a note."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew.config.paths import config_dir
from kiro_crew.slack import people
from kiro_crew.slack import person_resolver as resolver
from kiro_crew.slack.person_resolver import Target

OWNER = "UOWNER0001"
ANA_ID, SAM_ID, ZOE_ID, ANN_ID = "U0ANA00001", "U0SAM00002", "U0ZOE00003", "U0ANN00004"
ANA, SAM, ZOE, ANN = (f"slack:{sender}" for sender in (ANA_ID, SAM_ID, ZOE_ID, ANN_ID))

PEOPLE = {
    ANA: {"name": "Ana Lopez", "role": "member"},
    SAM: {"name": "Sam (docs)", "role": "guest"},
    # Zoe is listed and has no stored name.
    ZOE: {"name": "", "role": "guest"},
}


def _cfg(*ids: str, enabled: bool = True) -> SimpleNamespace:
    shared = SimpleNamespace(enabled=enabled, user_ids=list(ids))
    return SimpleNamespace(slack=SimpleNamespace(shared_access=shared))


ALL = _cfg(ANA_ID, SAM_ID, ZOE_ID)


def _store(entries: dict) -> None:
    path = config_dir() / people.PEOPLE_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "people": entries}), encoding="utf-8")


@pytest.fixture(autouse=True)
def _people() -> None:
    _store(PEOPLE)


def _find(person: object, cfg: SimpleNamespace = ALL) -> Target | str:
    return resolver.find(cfg, person, is_owner=lambda sender: sender == OWNER)


ANA_TARGET = Target(ANA, ANA_ID, "Ana Lopez", "member")
SAM_TARGET = Target(SAM, SAM_ID, "Sam (docs)", "guest")


@pytest.mark.parametrize(
    "written",
    ["Ana", "ana", "ANA", "@Ana", "  Ana  ", "Ana Lopez", "ana   lopez", "Ａｎａ", "@ana lopez"],
)
def test_a_name_matches_the_whole_stored_name_or_its_first_word_folded(written: str) -> None:
    assert _find(written) == ANA_TARGET


def test_a_name_gives_no_id_for_the_agent_to_pass_on() -> None:
    assert _find("Sam") == SAM_TARGET
    assert _find("Sam (docs)") == SAM_TARGET


@pytest.mark.parametrize(
    "written", ["Lopez", "An", "Anna", "Aná", "Аna", "Ana L", "Sam docs", "Zoe", "U0ZOE0000"]
)
def test_nothing_else_matches_no_accents_look_alikes_or_near_spellings(written: str) -> None:
    assert _find(written) == resolver.NO_MATCH_TEXT.format(name=written)


def test_a_name_that_fits_two_people_picks_nobody() -> None:
    _store({**PEOPLE, ANN: {"name": "Ana Smith", "role": "guest"}})
    cfg = _cfg(ANA_ID, SAM_ID, ZOE_ID, ANN_ID)

    assert _find("Ana", cfg) == resolver.SEVERAL_TEXT.format(name="Ana")
    assert _find("Ana Smith", cfg) == Target(ANN, ANN_ID, "Ana Smith", "guest")
    assert _find("Ana Lopez", cfg) == ANA_TARGET


@pytest.mark.parametrize("mention", [f"<@{ZOE_ID}>", f"<@{ZOE_ID}|zoe>", f" <@{ZOE_ID}> ", ZOE_ID])
def test_a_person_with_no_stored_name_can_be_named_by_mention(mention: str) -> None:
    assert _find(mention) == Target(ZOE, ZOE_ID, "", "guest", by_mention=True)


def test_a_mention_of_a_named_person_is_that_person() -> None:
    assert _find(f"<@{SAM_ID}>") == SAM_TARGET._replace(by_mention=True)


def test_a_listed_person_with_no_entry_is_a_nameless_guest_by_mention() -> None:
    _store({})

    assert _find(f"<@{SAM_ID}>") == Target(SAM, SAM_ID, "", "guest", by_mention=True)
    assert _find("Sam") == resolver.NO_MATCH_TEXT.format(name="Sam")


@pytest.mark.parametrize("stranger", ["<@U0STRANGER>", "<@U0STRANGER|Ana>", "<@W0STRANGER>"])
def test_a_mention_of_someone_who_is_not_listed_is_refused(stranger: str) -> None:
    assert _find(stranger) == resolver.NOT_LISTED_TEXT


def test_a_removed_person_and_a_switched_off_list_match_nobody() -> None:
    assert _find("Sam", _cfg(ANA_ID)) == resolver.NO_MATCH_TEXT.format(name="Sam")
    assert _find(f"<@{SAM_ID}>", _cfg(ANA_ID)) == resolver.NOT_LISTED_TEXT
    assert _find("Ana", _cfg(ANA_ID, enabled=False)) == resolver.NO_MATCH_TEXT.format(name="Ana")
    assert _find(f"<@{ANA_ID}>", _cfg(ANA_ID, enabled=False)) == resolver.NOT_LISTED_TEXT


@pytest.mark.parametrize("owner", [OWNER, f"<@{OWNER}>"])
def test_the_owner_is_never_a_target_also_when_listed(owner: str) -> None:
    _store({**PEOPLE, f"slack:{OWNER}": {"name": "Ana", "role": "member"}})
    cfg = _cfg(ANA_ID, SAM_ID, OWNER)

    assert _find(owner, cfg) == resolver.OWNER_TEXT
    assert _find("Ana", cfg) == Target(ANA, ANA_ID, "Ana Lopez", "member")


@pytest.mark.parametrize("written", ["everyone", "Everyone", " EVERYONE ", "@everyone"])
def test_everyone_is_its_own_target(written: str) -> None:
    target = _find(written)

    assert target == Target("everyone") and target.everyone


@pytest.mark.parametrize("nobody", ["", "   ", "@", None, 7, ["Ana"]])
def test_no_person_named_is_a_note(nobody: object) -> None:
    assert _find(nobody) == resolver.NO_PERSON_TEXT


def test_a_stored_name_shaped_like_an_id_is_still_a_name() -> None:
    _store({**PEOPLE, SAM: {"name": "UMA", "role": "guest"}})

    assert _find("UMA") == Target(SAM, SAM_ID, "UMA", "guest")
    assert _find("uma") == Target(SAM, SAM_ID, "UMA", "guest")


def test_two_ids_linked_to_one_entry_are_one_match() -> None:
    """A link is read from a file written by hand; nothing in this build writes one."""
    _store({**PEOPLE, ZOE: {"same_as": SAM}})

    assert _find("Sam") == SAM_TARGET
    assert _find(f"<@{ZOE_ID}>") == SAM_TARGET._replace(by_mention=True)


def test_a_record_that_cannot_be_read_matches_no_name_and_keeps_mentions() -> None:
    (config_dir() / people.PEOPLE_RELPATH).write_text("{not json", encoding="utf-8")

    assert _find("Ana") == resolver.NO_MATCH_TEXT.format(name="Ana")
    assert _find(f"<@{ANA_ID}>") == Target(ANA, ANA_ID, "", "guest", by_mention=True)


def test_a_long_name_is_cut_in_the_note() -> None:
    note = _find("x" * 300)

    assert isinstance(note, str) and len(note) < 300
