"""A Slack entry moved from a non-empty conversation list hears no group DM that list
did not name, as the old list did not (``ListenRules.closed_group_dm``, RFC §7 "A
setup never gets wider at cutover"), read from the lists, stored, and after every
kind of write. One-to-one DMs, a listed group DM, an entry with no list and rules
written new keep what they hear.

Spec: channel-host.md, "Old entries move at read".
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew.bot_channels import MANAGED_BY
from kiro_crew.bot_channels_listen import store_listen_rules
from kiro_crew.channel_host import listen_rights, listening
from kiro_crew.channel_host.settings import ServerSpec, parse_server

SERVER, BOT = "slack-momo", "momo"
DELIVER, DROP = listening.DELIVER, listening.DROP


def _legacy(senders: list[str], conversations: list[str], bot: str = BOT) -> dict[str, Any]:
    grant = {"bot": bot, "allow_senders": senders, "allow_conversations": conversations}
    return {
        "command": ["/usr/bin/python3", "-m", "kirocrew_channel_slack"],
        "env": {"SLACK_BOT_TOKEN": "secret://t", "SLACK_APP_TOKEN": "secret://a"},
        "account": bot,
        "channel_type": "slack",
        "managed_by": MANAGED_BY,
        "bots": {bot: grant},
    }


def _store(entry: dict[str, Any], shared: bool = False, **kw: Any) -> dict[str, Any]:
    return store_listen_rules(
        entry, server=SERVER, bot=BOT, switch_on=True, relay=False, shared=shared, **kw
    )


def _bot(entry: dict[str, Any], server: str = SERVER) -> Any:
    spec = parse_server(server, entry)
    assert spec is not None
    return listen_rights.switched(spec, True).bots[0]


def _event(conversation: str, user: str = "U_ANA", **over: str) -> dict[str, Any]:
    kind = "im" if conversation[0] == "D" else "mpim" if conversation[0] == "G" else "channel"
    data = {
        "kind": "message",
        "conversation_id": conversation,
        "user_id": user,
        "thread_id": "",
        "message_id": "1.0",
        "is_mention": "true",
        "sender_is_bot": "false",
        "channel_kind": kind,
        "raw_ts": "2027-01-01T00:00:00Z",
    }
    return {**data, **over}


def _hears(bot: Any, data: dict[str, Any], followed: bool = False) -> str:
    return listening.hears(
        frozenset(bot.allow_senders), bot.listen, data, lambda *_: followed, lambda *_: False
    )


def _rules(dms: Any, channels: Any) -> listening.ListenRules:
    """Rules as a writer sends them: never with the mark."""
    return listening.parse({"v": 1, "direct_messages": dms, "channels": channels})


def _all(*ids: str) -> list[dict[str, str]]:
    return [{"channel": c, "hear": "all_messages"} for c in ids]


def _writes(senders: list[str]) -> list[tuple[str, dict[str, Any]]]:
    """The old lists [C1, G1] and every kind of write after the move."""
    legacy = _legacy(senders, ["C1", "G1"])
    saved = _store(legacy)
    sent_back = json.loads(json.dumps(_bot(saved).listen.as_json()))
    sent_back.pop(listening.LISTED_GROUP_DMS)
    dms = "everyone" if "*" in senders else ["U_ANA"]
    return [
        ("moved", legacy),
        ("saved", saved),
        ("sent back without the mark", _store(saved, rules=listening.parse(sent_back))),
        ("replacement", _store(saved, rules=_rules(dms, _all("C1", "G1", "C2")))),
        (
            "change",
            _store(
                saved,
                change=lambda r: listening.ListenRules(r.direct_messages, r.people, r.channels),
            ),
        ),
        ("one channel off", _store(saved, rules=_rules(dms, _all("C1")))),
        ("every channel off", _store(saved, rules=_rules(dms, "none"))),
    ]


@pytest.mark.parametrize("senders", [["U_ANA"], ["*"]], ids=["named", "everyone"])
def test_a_group_dm_the_list_did_not_name_stays_unheard_after_every_write(
    senders: list[str],
) -> None:
    """Named people and ``*`` beside a list alike, as ``listens_in`` refuses both."""
    for stage, entry in _writes(senders):
        bot = _bot(entry)
        assert bot.listen is not None, stage
        for data, followed in (
            (_event("G9"), False),  # a mention
            (_event("G9", is_mention="false", thread_id="1.0"), True),  # a followed thread
            (_event("G9", is_mention="false"), False),
        ):
            # Dropped silently: no knock either.
            assert _hears(bot, data, followed) == DROP, stage
        # A one-to-one DM follows the DM rule, as before.
        assert _hears(bot, _event("D1", is_mention="false")) == DELIVER, stage


@pytest.mark.parametrize("senders", [["U_ANA"], ["*"]], ids=["named", "everyone"])
def test_a_group_dm_the_list_named_stays_heard_while_it_is_named(senders: list[str]) -> None:
    for stage, entry in _writes(senders):
        bot = _bot(entry)
        heard = _hears(bot, _event("G1", user="U_CY", is_mention="false"))
        named = any(r.channel == "G1" for r in bot.listen.channels)
        assert heard == (DELIVER if named else DROP), stage


def test_a_list_of_one_to_one_dms_only_still_closes_group_dms() -> None:
    bot = _bot(_legacy(["U_ANA"], ["D1"]))
    assert bot.listen.listed_group_dms == frozenset()
    assert _hears(bot, _event("D1", is_mention="false")) == DELIVER
    assert _hears(bot, _event("G9")) == DROP


def test_no_list_and_rules_written_new_keep_the_dm_rule_in_a_group_dm() -> None:
    moved = _bot(_legacy(["*"], []))
    assert moved.listen.listed_group_dms is None
    assert _hears(moved, _event("G9")) == DELIVER
    fresh = _rules(["U_ANA"], _all("C1"))
    assert fresh.listed_group_dms is None
    assert listening.decide(fresh, _event("G9")) == DELIVER
    # Stored that way, the new rules still carry no mark.
    assert "listed_group_dms" not in fresh.as_json()


def test_the_writer_takes_the_mark_from_the_stored_rules_only() -> None:
    """A mark in the rules sent changes nothing: an entry with none stays open to
    group DMs by the DM rule, one with a mark stays closed."""
    marked = listening.parse(
        {**_rules(["U_ANA"], _all("C1")).as_json(), listening.LISTED_GROUP_DMS: ["C1"]}
    )
    open_one = _store(_store(_legacy(["*"], [])), rules=marked)
    assert _bot(open_one).listen.listed_group_dms is None
    assert _hears(_bot(open_one), _event("G9")) == DELIVER
    closed = _store(_store(_legacy(["U_ANA"], ["C1"])), rules=_rules(["U_ANA"], _all("C1")))
    assert _bot(closed).listen.listed_group_dms == frozenset({"C1"})
    assert _hears(_bot(closed), _event("G9")) == DROP


def test_an_untyped_mention_is_no_way_into_a_closed_group_dm() -> None:
    """Rules that would deliver a mention both as a channel and as a group DM (``all``
    and DMs from everyone, written over a moved entry) deliver an untyped one in an
    unnamed conversation; where group DMs are closed they do not."""
    saved = _store(_legacy(["*"], ["C1"]))
    bot = _bot(_store(saved, rules=_rules("everyone", _all("all"))))
    assert bot.listen.listed_group_dms == frozenset()
    untyped = _event("G9", channel_kind="")
    assert _hears(bot, untyped) != DELIVER
    assert _hears(bot, _event("G9")) == DROP
    assert _hears(bot, _event("C9")) == DELIVER  # a channel: ``all`` hears it
    # Without the moved entry's mark, the same rules do deliver it.
    assert listening.decide(_rules("everyone", _all("all")), untyped) == DELIVER


def test_on_a_shared_app_the_dm_taker_moved_from_a_list_hears_no_other_group_dm() -> None:
    """momo took its DMs back by a replacement, beside nova: a group DM goes to momo
    (``ServerSpec.takes``), which still hears only the group DMs its list named."""
    momo = _store(_legacy(["U_ANA"], ["C1", "G1"]), shared=True)
    momo = _store(momo, shared=True, rules=_rules(["U_ANA"], _all("C1", "G1")))
    nova = _legacy(["U_BO"], ["C2"], bot="nova")
    bots = (_bot(momo), _bot(nova, "slack-nova"))
    spec = ServerSpec("slack-shared", (), {}, "main", bots, "slack", shared=True)
    mine = next(b for b in spec.bots if b.name == BOT)
    assert spec.takes(mine, "G9", "mpim")
    assert _hears(mine, _event("G9")) == DROP
    assert _hears(mine, _event("G1", user="U_CY", is_mention="false")) == DELIVER
    assert _hears(mine, _event("D1", is_mention="false")) == DELIVER
