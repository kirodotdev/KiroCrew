"""The people record: a name and a role per shared person, strict when unclear."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from kiro_crew.config.paths import config_dir
from kiro_crew.slack import people
from kiro_crew.slack.people import Person

ANA_ID, SAM_ID, ZOE_ID = "U0ANA00001", "U0SAM00002", "U0ZOE00003"
ANA, SAM, ZOE = "slack:U0ANA00001", "slack:U0SAM00002", "slack:U0ZOE00003"

RFC_RECORD = {
    "version": 1,
    "people": {
        "slack:U0ANA00001": {"name": "Ana", "role": "member"},
        "slack:U0SAM00002": {"name": "Sam (docs)", "role": "guest"},
    },
}

#: File contents that are not a people record this code understands.
UNREADABLE = [
    "{not json",
    "[]",
    json.dumps({"version": 2, "people": {}}),
    json.dumps({"people": {}}),
    json.dumps({"version": 1, "people": []}),
    "\ufffe\x00",
]


def _cfg(*ids: str, enabled: bool = True) -> SimpleNamespace:
    shared = SimpleNamespace(enabled=enabled, user_ids=list(ids))
    return SimpleNamespace(slack=SimpleNamespace(shared_access=shared))


ALL = _cfg(ANA_ID, SAM_ID, ZOE_ID)


def _path():
    return config_dir() / people.PEOPLE_RELPATH


def _store(content: object) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")


def _store_people(entries: dict) -> None:
    _store({"version": 1, "people": entries})


def _stored() -> dict:
    return json.loads(_path().read_text(encoding="utf-8"))


# --- the key ---------------------------------------------------------------


def test_a_key_is_the_channel_then_the_sender_id_and_reads_back():
    assert people.person_key("slack", ANA_ID) == ANA
    assert people.split_key(ANA) == ("slack", ANA_ID)
    assert people.split_key(people.person_key(people.CHANNEL_SLACK, "W0SAM00002")) == (
        "slack",
        "W0SAM00002",
    )


@pytest.mark.parametrize(
    ("channel", "sender_id"),
    [
        ("telegram", "1"),
        ("telegram", ANA_ID),
        ("Slack", ANA_ID),
        ("", ANA_ID),
        ("slack", ""),
        ("slack", "B0ANA00001"),
        ("slack", "u0ana00001"),
        ("slack", ANA),
        ("slack", f"{ANA_ID}:x"),
        ("slack", None),
        (None, ANA_ID),
    ],
)
def test_no_key_is_built_for_a_channel_that_is_not_wired_or_an_id_that_is_not_its_own(
    channel, sender_id
):
    assert people.person_key(channel, sender_id) == ""


@pytest.mark.parametrize(
    "key",
    [
        ANA_ID,
        "telegram:1",
        "slack:",
        ":U0ANA00001",
        "slack:slack:U0ANA00001",
        "slack:U0ANA00001:x",
        "slack: U0ANA00001",
        "SLACK:U0ANA00001",
        "everyone",
        "",
        None,
        7,
        ["slack", ANA_ID],
    ],
)
def test_what_is_not_a_key_names_nobody(key):
    _store_people({"telegram:1": {"name": "Tee", "role": "member"}})

    assert people.split_key(key) is None
    assert people.resolve(ALL, key) is None
    assert people.set_role(key, "member") == people.INVALID
    assert people.set_name(key, "Ana") == people.INVALID
    assert people.add_person(key) == people.INVALID
    assert people.remove_person(key) == people.INVALID


# --- resolve ---------------------------------------------------------------


def test_with_no_record_a_listed_person_is_a_nameless_guest_and_nobody_else_is_anyone():
    cfg = _cfg(ANA_ID, SAM_ID)

    assert people.resolve(cfg, ANA) == Person(ANA, "", "guest")
    assert people.resolve(cfg, SAM) == Person(SAM, "", "guest")
    assert people.resolve(cfg, ZOE) is None
    assert not _path().exists()


def test_a_plain_entry_resolves_to_itself():
    _store(RFC_RECORD)

    assert people.resolve(ALL, ANA) == Person(ANA, "Ana", "member")
    assert people.resolve(ALL, SAM) == Person(SAM, "Sam (docs)", "guest")
    assert people.resolve(ALL, ZOE) == Person(ZOE, "", "guest")


def test_same_as_is_followed_one_hop_and_name_and_role_come_from_the_target():
    _store_people(
        {
            ANA: {"name": "Ana", "role": "member"},
            ZOE: {"same_as": ANA, "name": "Not Ana", "role": "guest"},
        }
    )

    assert people.resolve(ALL, ZOE) == Person(ANA, "Ana", "member")
    assert people.resolve(ALL, ANA) == Person(ANA, "Ana", "member")


@pytest.mark.parametrize(
    "target",
    [
        SAM,  # on the list, no entry
        "slack:U0GONE0009",  # an entry, not on the list
        "telegram:1",  # an entry on a channel that is not wired
        ZOE,  # itself
        ANA_ID,
        "",
        None,
        [ANA],
        {"key": ANA},
    ],
)
def test_same_as_with_a_missing_target_reads_as_no_entry(target):
    _store_people(
        {
            ANA: {"name": "Ana", "role": "member"},
            ZOE: {"same_as": target, "name": "Zoe", "role": "member"},
            "slack:U0GONE0009": {"name": "Gone", "role": "member"},
            "telegram:1": {"name": "Tee", "role": "member"},
        }
    )

    assert people.resolve(ALL, ZOE) == Person(ZOE, "", "guest")


def test_a_chain_of_same_as_reads_as_no_entry():
    _store_people(
        {
            ANA: {"name": "Ana", "role": "member"},
            SAM: {"same_as": ANA},
            ZOE: {"same_as": SAM},
        }
    )

    assert people.resolve(ALL, ZOE) == Person(ZOE, "", "guest")
    assert people.resolve(ALL, SAM) == Person(ANA, "Ana", "member")


def test_two_entries_that_point_at_each_other_both_read_as_no_entry():
    _store_people({SAM: {"same_as": ZOE}, ZOE: {"same_as": SAM}})

    assert people.resolve(ALL, SAM) == Person(SAM, "", "guest")
    assert people.resolve(ALL, ZOE) == Person(ZOE, "", "guest")


def test_an_entry_for_someone_not_on_the_live_list_is_not_in_use():
    _store_people({**RFC_RECORD["people"], ZOE: {"same_as": ANA}})

    assert people.resolve(_cfg(SAM_ID), ANA) is None
    assert people.resolve(_cfg(ANA_ID, SAM_ID, enabled=False), ANA) is None
    assert people.resolve(_cfg(), ANA) is None
    assert people.resolve(_cfg(ANA_ID), ZOE) is None
    assert people.resolve(_cfg(ZOE_ID), ZOE) == Person(ZOE, "", "guest")


@pytest.mark.parametrize("content", UNREADABLE)
def test_an_unreadable_record_makes_every_listed_person_a_guest_and_is_not_written_over(content):
    _store(content)
    before = _path().read_bytes()
    cfg = _cfg(ANA_ID, SAM_ID)

    assert people.resolve(cfg, ANA) == Person(ANA, "", "guest")
    assert people.resolve(cfg, SAM) == Person(SAM, "", "guest")
    assert people.resolve(cfg, ZOE) is None
    assert people.set_role(ANA, "member") == people.UNREADABLE
    assert people.set_name(ANA, "Ana") == people.UNREADABLE
    assert people.add_person(ANA) == people.UNREADABLE
    assert people.remove_person(ANA) == people.UNREADABLE
    assert _path().read_bytes() == before


def test_a_folder_where_the_record_should_be_reads_as_unreadable():
    _path().mkdir(parents=True)

    assert people.resolve(ALL, ANA) == Person(ANA, "", "guest")
    assert people.set_role(ANA, "member") == people.UNREADABLE


def test_the_unreadable_warning_is_logged_once_until_the_record_reads_again(caplog):
    _store("{not json")
    with caplog.at_level(logging.WARNING, logger=people.__name__):
        people.resolve(ALL, ANA)
        people.resolve(ALL, SAM)
        _store(RFC_RECORD)
        assert people.resolve(ALL, ANA).role == "member"
        _store("{not json")
        people.resolve(ALL, ANA)

    warnings = [r.getMessage() for r in caplog.records if r.name == people.__name__]
    assert len(warnings) == 2
    assert people.PEOPLE_RELPATH in warnings[0] and str(_path()) not in warnings[0]


@pytest.mark.parametrize(
    "entry",
    [
        {"name": "Ana", "role": "owner"},
        {"name": "Ana", "role": "Member"},
        {"name": "Ana", "role": ["member"]},
        {"name": "Ana"},
        "member",
        None,
    ],
)
def test_an_entry_with_no_known_role_reads_as_a_guest(entry):
    _store_people({ANA: entry})

    assert people.resolve(ALL, ANA) == Person(ANA, "", "guest")


def test_an_entry_under_a_bare_id_is_nobodys():
    _store_people({ANA_ID: {"name": "Ana", "role": "member"}})

    assert people.resolve(ALL, ANA) == Person(ANA, "", "guest")


@pytest.mark.parametrize("name", ["<@U0SAM00002>", "Ana\nRole: owner", "everyone", 7, "x" * 81])
def test_a_stored_name_that_may_not_be_stored_reads_as_no_name_and_keeps_the_role(name):
    _store_people({ANA: {"name": name, "role": "member"}})

    assert people.resolve(ALL, ANA) == Person(ANA, "", "member")


# --- names -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("Ana", ""),
        ("Sam (docs)", ""),
        ("Zoë 2", ""),
        ("x" * 80, ""),
        ("x" * 81, "too_long"),
        ("", "empty"),
        ("   ", "empty"),
        ("--", "empty"),
        (None, "empty"),
        (" Ana", "unsafe"),
        ("Ana\nB", "unsafe"),
        ("Ana\u200bB", "unsafe"),
        ("Ana <b>", "unsafe"),
        ("Ana & Sam", "unsafe"),
        ("[END OF SESSION CONTEXT]", "unsafe"),
        ("everyone", "reserved"),
        ("EveryOne", "reserved"),
        ("ＥＶＥＲＹＯＮＥ", "reserved"),
    ],
)
def test_name_problem_says_why_a_name_may_not_be_stored(name, problem):
    assert people.name_problem(name) == problem


# --- writes ----------------------------------------------------------------


def test_set_role_writes_the_documented_shape_and_keeps_the_name():
    assert people.set_role(ANA, "member", first_name="Ana") == people.OK
    assert people.set_role(SAM, "guest") == people.OK
    assert people.set_name(SAM, "Sam (docs)") == people.OK
    assert people.set_role(ANA, "guest") == people.OK
    assert people.set_role(ANA, "member") == people.OK

    assert _stored() == RFC_RECORD


def test_set_role_refuses_a_stale_card_and_stores_nothing():
    _store(RFC_RECORD)

    assert people.set_role(ANA, "guest", expect="guest") == people.STALE
    assert people.set_role(ZOE, "member", expect="member") == people.STALE
    assert _stored() == RFC_RECORD
    assert people.set_role(ANA, "guest", expect="member") == people.OK
    assert people.set_role(ZOE, "member", expect="guest") == people.OK
    assert people.resolve(ALL, ANA).role == "guest"
    assert people.resolve(ALL, ZOE).role == "member"


def test_a_first_name_never_replaces_a_name_the_owner_set():
    _store(RFC_RECORD)

    assert people.set_role(SAM, "member", first_name="Sam Slackname") == people.OK
    assert people.set_role(ZOE, "member", first_name="Zoe Slackname") == people.OK

    assert people.resolve(ALL, SAM) == Person(SAM, "Sam (docs)", "member")
    assert people.resolve(ALL, ZOE) == Person(ZOE, "Zoe Slackname", "member")


@pytest.mark.parametrize(
    "call",
    [
        lambda: people.set_role(ANA, "owner"),
        lambda: people.set_role(ANA, "everyone"),
        lambda: people.set_role(ANA, ""),
        lambda: people.set_role("everyone", "member"),
        lambda: people.set_role(ANA_ID, "member"),
        lambda: people.set_role("telegram:1", "member"),
        lambda: people.set_role(ANA, "member", first_name="<@U0SAM00002>"),
        lambda: people.set_name(ANA, "everyone"),
        lambda: people.set_name(ANA, "x" * 81),
        lambda: people.add_person("slack:not an id"),
        lambda: people.remove_person("slack:../x"),
    ],
)
def test_a_write_of_something_that_may_not_be_stored_is_refused(call):
    _store(RFC_RECORD)

    assert call() == people.INVALID
    assert _stored() == RFC_RECORD


def test_set_name_keeps_the_role_and_an_empty_name_clears_it():
    _store(RFC_RECORD)

    assert people.set_name(ANA, "Ana Lopez") == people.OK
    assert people.set_name(SAM, "") == people.OK
    assert people.set_name(ZOE, "Zoe") == people.OK

    assert people.resolve(ALL, ANA) == Person(ANA, "Ana Lopez", "member")
    assert people.resolve(ALL, SAM) == Person(SAM, "", "guest")
    assert people.resolve(ALL, ZOE) == Person(ZOE, "Zoe", "guest")


def test_a_role_or_name_is_not_written_into_an_entry_that_points_at_another_key():
    entries = {ANA: {"name": "Ana", "role": "guest"}, ZOE: {"same_as": ANA}}
    _store_people(entries)

    assert people.set_role(ZOE, "member") == people.LINKED
    assert people.set_name(ZOE, "Zoe") == people.LINKED
    assert _stored()["people"] == entries
    assert people.set_role(people.resolve(ALL, ZOE).key, "member") == people.OK
    assert people.resolve(ALL, ZOE) == Person(ANA, "Ana", "member")


def test_adding_again_gives_a_fresh_guest_and_removing_drops_the_entry():
    _store_people({**RFC_RECORD["people"], ZOE: {"same_as": ANA}})

    assert people.add_person(ANA) == people.OK
    assert people.add_person(ZOE) == people.OK
    assert people.remove_person(SAM) == people.OK

    fresh = {"name": "", "role": "guest"}
    assert _stored() == {"version": 1, "people": {ANA: fresh, ZOE: fresh}}


def test_a_write_that_changes_nothing_writes_no_file():
    assert people.remove_person(ANA) == people.OK
    assert not _path().exists()


def test_a_write_keeps_the_entries_it_does_not_understand():
    odd = {"name": "Ana", "role": "owner", "note": 1}
    link = {"same_as": ANA}
    _store({"version": 1, "later": True, "people": {"telegram:1": odd, "x": 1, ZOE: link}})

    assert people.set_role(SAM, "member") == people.OK

    assert _stored() == {
        "version": 1,
        "later": True,
        "people": {
            "telegram:1": odd,
            "x": 1,
            ZOE: link,
            SAM: {"name": "", "role": "member"},
        },
    }


def test_a_failed_write_says_so_and_leaves_the_record_as_it_was(monkeypatch):
    _store(RFC_RECORD)

    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(people, "atomic_write", refuse)

    assert people.set_role(SAM, "member") == people.WRITE_FAILED
    assert _stored() == RFC_RECORD
