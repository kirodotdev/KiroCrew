"""Writing an old Slack entry in the listening rules form (``store_listen_rules``):
the Bot hears the same right after, its Trust neither shrinks nor grows and stays
frozen (``channel_host.listen_trust``), and what the writer refuses it leaves alone.
"""

from __future__ import annotations

import copy
import itertools
import json
from typing import Any

import pytest

from kiro_crew.bot_channels import MANAGED_BY, ChannelRequestError
from kiro_crew.bot_channels_listen import store_listen_rules
from kiro_crew.channel_host import listen_rights, listen_trust, listening
from kiro_crew.channel_host.settings import ServerSpec, parse_server

SERVER, BOT = "slack-momo", "momo"


def _legacy(
    senders: list[str], conversations: list[str], bot: str = BOT, **extra: Any
) -> dict[str, Any]:
    grant = {"bot": bot, "allow_senders": senders, "allow_conversations": conversations}
    return {
        "command": ["/usr/bin/python3", "-m", "kirocrew_channel_slack"],
        "env": {"SLACK_BOT_TOKEN": "secret://t", "SLACK_APP_TOKEN": "secret://a", **extra},
        "account": bot,
        "channel_type": "slack",
        "managed_by": MANAGED_BY,
        "bots": {bot: grant},
    }


def _store(
    entry: dict[str, Any], *, server: str = SERVER, bot: str = BOT, shared: bool = False, **kw: Any
) -> dict[str, Any]:
    args: dict[str, Any] = {"switch_on": True, "relay": False, "shared": shared, **kw}
    return store_listen_rules(entry, server=server, bot=bot, **args)


def _read(entry: dict[str, Any], server: str = SERVER, on: bool = True) -> Any:
    spec = parse_server(server, entry)
    assert spec is not None
    return listen_rights.switched(spec, on).bots[0]


def _group(*pairs: tuple[str, dict[str, Any]]) -> ServerSpec:
    bots = []
    for server, entry in pairs:
        spec = parse_server(server, entry)
        assert spec is not None
        bots.extend(listen_rights.switched(spec, True).bots)
    return ServerSpec("slack-shared", (), {}, "main", tuple(bots), "slack", shared=True)


def _data(conversation: str, user: str, mention: bool, bot: bool) -> dict[str, Any]:
    kind = "im" if conversation[0] == "D" else "mpim" if conversation[0] == "G" else "channel"
    return {
        "kind": "message",
        "conversation_id": conversation,
        "user_id": user,
        "thread_id": "",
        "message_id": "1.0",
        "is_mention": "true" if mention else "false",
        "sender_is_bot": "true" if bot else "false",
        "channel_kind": kind,
        "raw_ts": "2027-01-01T00:00:00Z",
    }


EVENTS = [
    _data(c, u, m, b)
    for c, u, m, b in itertools.product(
        ("D1", "G1", "C1", "C2", "C9"), ("U_ANA", "U_BOB", "U_X"), (False, True), (False, True)
    )
]


def _hears(bot: Any, data: dict[str, Any]) -> str:
    return listening.hears(frozenset(bot.allow_senders), bot.listen, data)


def _trusted(bot: Any, data: dict[str, Any]) -> bool:
    admits = listen_rights.sender_admits(bot, frozenset(bot.allow_senders), "slack", data)
    return listen_rights.trusts(bot) and admits(str(data["user_id"]))


#: Each old setup the move reads by rules (an empty sender list is not moved).
SETUPS = [
    (["*"], ["C1", "C2"]),
    (["*"], []),
    (["*", "U_ANA"], []),
    (["*", "U_ANA"], ["C1"]),
    (["U_ANA", "U_BOB"], ["C1"]),
    (["U_ANA"], ["C1", "G1"]),
]


# --- the same hearing and the same Trust, right after the write ----------------------


@pytest.mark.parametrize(("senders", "conversations"), SETUPS)
def test_the_write_keeps_hearing_and_trust_on_a_single_connection(
    senders: list[str], conversations: list[str]
) -> None:
    old = _legacy(senders, conversations)
    before = _read(old)
    written = _store(old)
    after = _read(written)
    assert before.moved and not after.moved and after.listen == before.listen
    for data in EVENTS:
        assert _hears(after, data) == _hears(before, data), data
        # Trust is asked only of a message that was delivered (``boot.proven_listed``).
        if _hears(before, data) == listening.DELIVER:
            assert _trusted(after, data) == _trusted(before, data), data


@pytest.mark.parametrize(("senders", "conversations"), [s for s in SETUPS if s[1]])
def test_the_write_keeps_hearing_trust_and_routes_on_a_shared_connection(
    senders: list[str], conversations: list[str]
) -> None:
    rest = ("slack-rest", _legacy(["*", "U_ANA"], [], "rest"))
    old = _legacy(senders, conversations)
    before = _group(rest, (SERVER, old))
    after = _group(rest, (SERVER, _store(old, shared=True)))
    for data in EVENTS:
        conversation, kind = str(data["conversation_id"]), str(data["channel_kind"])
        takers = [b.name for b in before.bots if before.takes(b, conversation, kind)]
        assert takers == [b.name for b in after.bots if after.takes(b, conversation, kind)]
        for b, a in zip(before.bots, after.bots):
            if b.name in takers:
                assert _hears(a, data) == _hears(b, data), data
                if _hears(b, data) == listening.DELIVER:
                    assert _trusted(a, data) == _trusted(b, data), data


def test_the_stored_entry_keeps_the_rules_shape_and_an_older_build_hears_nobody() -> None:
    old = _legacy(["*", "U_ANA"], ["C1"])
    kept = copy.deepcopy(old)
    written = _store(old)
    assert old == kept  # the input is not changed
    grant = written["bots"][BOT]
    assert grant["allow_senders"] == [] and grant["allow_conversations"] == ["listen:momo"]
    assert grant["listen"] == {
        "v": 1,
        "direct_messages": "everyone",
        "channels": [{"channel": "C1", "hear": "all_messages"}],
        "listed_group_dms": ["C1"],
    }
    record = grant[listen_trust.KEY]
    assert {k: v for k, v in record.items() if k != "mac"} == {
        "v": 1,
        "people": ["U_ANA"],
        "dm_people": ["U_ANA"],
        "group_dms": ["C1"],
        "channels": ["C1"],
        "everyone": True,
    }
    older = copy.deepcopy(written)
    for key in ("listen", listen_trust.KEY):
        del older["bots"][BOT][key]  # an older build reads neither key
    for entry, on in ((older, True), (written, False)):
        bot = _read(entry, on=on)
        assert all(_hears(bot, d) == listening.DROP for d in EVENTS)
        assert not any(_trusted(bot, d) for d in EVENTS)


def test_a_record_that_gives_no_trust_is_not_stored() -> None:
    written = _store(_legacy(["*"], []))
    assert listen_trust.KEY not in written["bots"][BOT]


# --- frozen ----------------------------------------------------------------------------


def _rules(entry: dict[str, Any]) -> Any:
    return _read(entry).listen


def test_anyone_or_any_channel_added_later_gets_no_trust() -> None:
    written = _store(_legacy(["U_ANA"], ["C1"]))
    wider = listening.parse(
        {
            "v": 1,
            "direct_messages": ["U_ANA", "U_NEW"],
            "channels": [
                {"channel": "C1", "hear": "all_messages"},
                {"channel": "C9", "hear": "all_messages"},
            ],
        }
    )
    bot = _read(_store(written, rules=wider))
    assert _hears(bot, _data("D1", "U_NEW", False, False)) == listening.DELIVER
    assert not _trusted(bot, _data("D1", "U_NEW", False, False))
    assert _hears(bot, _data("C9", "U_ANA", False, False)) == listening.DELIVER
    assert not _trusted(bot, _data("C9", "U_ANA", False, False))
    assert _trusted(bot, _data("C1", "U_ANA", False, False))


def test_a_person_taken_off_and_added_back_does_not_get_trust_back() -> None:
    written = _store(_legacy(["U_ANA", "U_BOB"], ["C1"]))
    rules = _rules(written)
    off = _store(written, rules=listening.parse({**rules.as_json(), "direct_messages": ["U_BOB"]}))
    back = _store(off, rules=rules)
    bot = _read(back)
    for conversation in ("D1", "C1"):
        assert not _trusted(bot, _data(conversation, "U_ANA", False, False))
        assert _trusted(bot, _data(conversation, "U_BOB", False, False))


def test_a_channel_taken_off_and_added_back_does_not_get_trust_back() -> None:
    written = _store(_legacy(["*"], ["C1", "C2"]))
    rules = _rules(written)
    only_c2 = {**rules.as_json(), "channels": [{"channel": "C2", "hear": "all_messages"}]}
    back = _store(_store(written, rules=listening.parse(only_c2)), rules=rules)
    bot = _read(back)
    assert _hears(bot, _data("C1", "U_X", False, False)) == listening.DELIVER
    assert not _trusted(bot, _data("C1", "U_X", False, False))
    assert _trusted(bot, _data("C2", "U_X", False, False))


def test_all_taken_off_ends_the_trust_all_gave() -> None:
    written = _store(_legacy(["*", "U_ANA"], []))
    assert _trusted(_read(written), _data("C9", "U_ANA", False, False))
    named = {
        "v": 1,
        "direct_messages": "everyone",
        "channels": [{"channel": "C9", "hear": "all_messages"}],
    }
    bot = _read(_store(written, rules=listening.parse(named)))
    assert not _trusted(bot, _data("C9", "U_ANA", False, False))
    assert _trusted(bot, _data("D1", "U_ANA", False, False))


def test_a_person_heard_only_through_a_channel_keeps_trust_only_there() -> None:
    """A shared connection's Bot that lists channels takes no DMs: its named person keeps
    Trust in the channels the record names, and loses it with them."""
    written = _store(_legacy(["U_ANA"], ["C1", "C2"]), shared=True)
    bot = _read(written)
    assert _trusted(bot, _data("C1", "U_ANA", False, False))
    assert not _trusted(bot, _data("D1", "U_ANA", False, False))
    only_c2 = {**bot.listen.as_json(), "channels": [{"channel": "C2", "hear": "all_messages"}]}
    bot = _read(_store(written, rules=listening.parse(only_c2)))
    assert not _trusted(bot, _data("C1", "U_ANA", False, False))
    assert _trusted(bot, _data("C2", "U_ANA", False, False))


def test_a_token_only_save_keeps_the_record() -> None:
    from kiro_crew.bot_channels import build_entry

    written = _store(_legacy(["U_ANA"], ["C1"]))
    request = {
        "tokens": {"bot_token": "xoxb-new"},
        "owner_id": None,
        "allow_senders": None,
        "add_senders": [],
        "remove_senders": [],
        "allow_conversations": None,
    }
    saved = build_entry("slack", BOT, BOT, request, now=1.0, rev="r1", current=written)
    assert saved["bots"][BOT][listen_trust.KEY] == written["bots"][BOT][listen_trust.KEY]
    assert _trusted(_read(saved), _data("C1", "U_ANA", False, False))


# --- a missing, malformed or hand-edited record ---------------------------------------


def _hand(entry: dict[str, Any], edit: Any) -> dict[str, Any]:
    out = copy.deepcopy(entry)
    edit(out["bots"][BOT])
    return out


@pytest.mark.parametrize(
    "edit",
    [
        lambda g: g.pop(listen_trust.KEY),
        lambda g: g.__setitem__(listen_trust.KEY, None),
        lambda g: g.__setitem__(listen_trust.KEY, "yes"),
        lambda g: g[listen_trust.KEY].pop("mac"),
        lambda g: g[listen_trust.KEY].__setitem__("mac", "0" * 64),
        lambda g: g[listen_trust.KEY].__setitem__("v", 2),
        lambda g: g[listen_trust.KEY].__setitem__("extra", 1),
        lambda g: g[listen_trust.KEY]["people"].append("U_NEW"),
        lambda g: g[listen_trust.KEY]["dm_people"].append("U_NEW"),
        lambda g: g[listen_trust.KEY].__setitem__("dm_people", ["U_ANA", "U_NEW"]),
        lambda g: g[listen_trust.KEY]["channels"].append("C9"),
        lambda g: g[listen_trust.KEY].__setitem__("everyone", False),
        lambda g: g["listen"]["channels"].append({"channel": "C9", "hear": "all_messages"}),
        lambda g: g["listen"].__setitem__("direct_messages", ["U_ANA", "U_NEW"]),
    ],
)
def test_a_missing_malformed_or_hand_edited_record_gives_no_trust(edit: Any) -> None:
    written = _store(_legacy(["*", "U_ANA"], ["C1"]))
    edited = _hand(written, edit)
    bot = _read(edited)
    plain = _read(_hand(edited, lambda g: g.pop(listen_trust.KEY, None)))
    assert bot.trust_carry is None
    for data in EVENTS:
        assert not _trusted(bot, data)
        assert _hears(bot, data) == _hears(plain, data)  # never hears more


def test_a_record_copied_to_another_entry_gives_no_trust() -> None:
    written = _store(_legacy(["U_ANA"], ["C1"]))
    assert _read(written, server="slack-other").trust_carry is None


def test_without_the_signing_key_there_is_no_trust_and_no_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written = _store(_legacy(["U_ANA"], ["C1"]))
    monkeypatch.setattr(listen_trust, "_key", lambda: None)
    assert _read(written).trust_carry is None
    with pytest.raises(ChannelRequestError) as refused:
        _store(_legacy(["U_ANA"], ["C1"]))
    assert refused.value.code == "no_signing_key"


# --- refused, nothing written -----------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "kw", "code"),
    [
        (_legacy(["*"], ["C1"]), {"switch_on": False}, "listen_off"),
        (_legacy([], ["C1"]), {}, "no_senders"),
        (_legacy(["*"], ["all"]), {}, "listen_not_movable"),
        (_legacy(["U:ANA"], []), {}, "listen_not_movable"),
        (_legacy(["U_ANA"], ["D1"]), {"shared": True}, "listen_not_movable"),
        (_legacy(["*"], ["C1"], CHANNEL_REAL="1"), {"relay": True}, "relay"),
        ({**_legacy(["*"], ["C1"]), "channel_type": "wecom"}, {}, "unsupported_filter"),
        (None, {}, "not_found"),
    ],
)
def test_what_the_writer_refuses_it_leaves_alone(entry: Any, kw: dict[str, Any], code: str) -> None:
    kept = copy.deepcopy(entry)
    with pytest.raises(ChannelRequestError) as refused:
        _store(entry, **kw)
    assert refused.value.code == code and str(refused.value)
    assert entry == kept


def test_an_unreadable_rules_entry_is_refused() -> None:
    written = _store(_legacy(["U_ANA"], ["C1"]))
    broken = _hand(written, lambda g: g["listen"].__setitem__("v", 9))
    with pytest.raises(ChannelRequestError) as refused:
        _store(broken)
    assert refused.value.code == "invalid_listen"


# --- through the Bots page's config write -----------------------------------------------


@pytest.mark.asyncio
async def test_the_write_goes_through_the_bots_page_config_write() -> None:
    from kiro_crew.config.loader import KiroCrewConfig, config_path
    from kiro_crew.dashboard.handlers import bot_channels as route

    old = _legacy(["U_ANA"], ["C1"])
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps({"channel_servers": {"servers": {SERVER: old}}}))
    cfg = KiroCrewConfig.load()

    def build(current: object) -> dict[str, Any]:
        return store_listen_rules(
            current, server=SERVER, bot=BOT, switch_on=True, relay=False, shared=False
        )

    stale = route._mutate_entry("slack", BOT, build, cfg, creating=False, seen="slack-gone")
    refused = await route._write_config(stale)
    assert refused is not None and refused.status == 409  # the revision check holds
    assert json.loads(config_path().read_text())["channel_servers"]["servers"][SERVER] == old
    mutate = route._mutate_entry("slack", BOT, build, cfg, creating=False, seen=SERVER)
    assert await route._write_config(mutate) is None
    stored = json.loads(config_path().read_text())["channel_servers"]["servers"][SERVER]
    assert stored["bots"][BOT]["allow_senders"] == [] and "listen" in stored["bots"][BOT]
    assert _trusted(_read(stored), _data("C1", "U_ANA", False, False))


def _let_in(person: str) -> Any:
    def change(rules: Any) -> Any:
        return listening.ListenRules("listed", rules.people | {person}, rules.channels)

    return change


def test_the_move_and_one_let_in_land_in_one_entry_and_the_new_person_gets_no_trust() -> None:
    bot = _read(_store(_legacy(["U_ANA"], ["C1"]), change=_let_in("U_NEW")))
    assert bot.listen.people == {"U_ANA", "U_NEW"}
    assert _hears(bot, _data("D1", "U_NEW", False, False)) == listening.DELIVER
    assert not _trusted(bot, _data("D1", "U_NEW", False, False))
    assert _trusted(bot, _data("D1", "U_ANA", False, False))


@pytest.mark.asyncio
async def test_a_let_in_refused_inside_the_locked_write_leaves_the_old_entry() -> None:
    from kiro_crew.config.loader import config_path
    from kiro_crew.dashboard.handlers import bot_channels as route

    old = _legacy(["U_ANA"], ["C1"])
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps({"channel_servers": {"servers": {SERVER: old}}}))

    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        servers = data["channel_servers"]["servers"]
        servers[SERVER] = _store(servers[SERVER], change=_let_in("U_NEW"))
        # A later check in the same write refuses it (a shared clash, say).
        raise ChannelRequestError("shared_conversation", "another Bot takes it")

    refused = await route._write_config(mutate)
    assert refused is not None and refused.status == 409
    assert json.loads(config_path().read_text())["channel_servers"]["servers"][SERVER] == old


def test_an_entry_with_more_than_one_bot_is_refused() -> None:
    entry = _legacy(["U_ANA"], ["C1"])
    entry["bots"]["other"] = {"session": "s", "allow_senders": ["*"], "allow_conversations": []}
    kept = copy.deepcopy(entry)
    with pytest.raises(ChannelRequestError) as refused:
        _store(entry)
    assert refused.value.code == "several_bots" and entry == kept


# --- DM Trust only for who could DM the Bot when first written --------------------------


def _dms(rules: Any, dms: Any) -> Any:
    return listening.parse({**rules.as_json(), "direct_messages": dms})


def _shared_only_channel() -> dict[str, Any]:
    """U_ANA heard only through C1: a shared connection's Bot that lists C1 takes no DMs."""
    written = _store(_legacy(["U_ANA"], ["C1"]), shared=True)
    bot = _read(written)
    assert bot.listen.direct_messages == "nobody"
    assert _trusted(bot, _data("C1", "U_ANA", False, False))
    return written


@pytest.mark.parametrize("dms", [["U_ANA"], "everyone"])
def test_someone_let_dm_the_bot_later_gets_no_dm_trust(dms: Any) -> None:
    written = _shared_only_channel()
    bot = _read(_store(written, rules=_dms(_read(written).listen, dms)))
    dm = _data("D1", "U_ANA", False, False)
    assert _hears(bot, dm) == listening.DELIVER and not _trusted(bot, dm)
    assert _trusted(bot, _data("C1", "U_ANA", False, False))  # channel Trust stays


def test_someone_let_in_later_gets_no_group_dm_trust() -> None:
    """A DM let-in opens no group DM the old list did not name: still not heard."""
    written = _shared_only_channel()
    bot = _read(_store(written, rules=_dms(_read(written).listen, ["U_ANA"])))
    group = _data("G1", "U_ANA", True, False)
    assert _hears(bot, group) == listening.DROP and not _trusted(bot, group)


def test_a_second_write_in_between_gives_no_dm_trust() -> None:
    written = _store(_shared_only_channel())  # the same rules, written again
    let_in = _store(written, change=_let_in("U_ANA"))
    bot = _read(_store(let_in))
    dm = _data("D1", "U_ANA", False, False)
    assert _hears(bot, dm) == listening.DELIVER and not _trusted(bot, dm)


def test_a_bot_moved_off_a_shared_connection_gets_no_dm_trust() -> None:
    written = _shared_only_channel()
    # Now on its own app: the rules entry is read alone and written unshared.
    alone = _store(written, shared=False, rules=_dms(_read(written).listen, "everyone"))
    bot = _read(alone)
    assert not _trusted(bot, _data("D1", "U_ANA", False, False))
    assert _trusted(bot, _data("C1", "U_ANA", False, False))


def test_named_people_with_no_list_stay_on_their_lists() -> None:
    """The rules would hear them in no channel (see ``from_legacy``): not moved."""
    with pytest.raises(ChannelRequestError) as refused:
        _store(_legacy(["U_ANA"], []))
    assert refused.value.code == "listen_not_movable"


def _stages(conversations: list[str]) -> list[tuple[str, Any]]:
    """Ana named, with *conversations*: read by rules only, after a save, after a
    let-in of someone else, and read again (a restart parses the same file)."""
    legacy = _legacy(["U_ANA"], conversations)
    saved = _store(legacy)
    let_in = _store(saved, change=_let_in("U_NEW"))
    return [
        ("moved", _read(legacy)),
        ("saved", _read(saved)),
        ("let in", _read(let_in)),
        ("restart", _read(json.loads(json.dumps(let_in)))),
    ]


@pytest.mark.parametrize(
    ("conversations", "group", "trusted"),
    [
        (["C1"], "G1", False),  # the old lists never heard that group DM
        (["C1", "G1"], "G1", True),  # the list named that group DM
        (["C1", "G1"], "G2", False),  # but not another one
    ],
)
def test_group_dm_trust_only_where_the_old_lists_heard_it(
    conversations: list[str], group: str, trusted: bool
) -> None:
    mention = _data(group, "U_ANA", True, False)
    for stage, bot in _stages(conversations):
        # Heard only where the list named it, as the old list heard it.
        heard = listening.DELIVER if trusted else listening.DROP
        assert _hears(bot, mention) == heard, stage
        assert _trusted(bot, mention) is trusted, stage
        # Everything else stays: her DM, a listed channel, nobody new.
        assert _trusted(bot, _data("D1", "U_ANA", False, False)), stage
        if "C1" in conversations:
            assert _trusted(bot, _data("C1", "U_ANA", False, False)), stage
        assert not _trusted(bot, _data(group, "U_NEW", True, False)), stage


def test_a_trust_record_of_the_old_shape_gives_no_trust() -> None:
    written = _store(_legacy(["U_ANA"], ["C1"]))
    record = written["bots"][BOT][listen_trust.KEY]
    record.pop("group_dms")
    bot = _read(written)
    assert bot.trust_carry is None
    assert not _trusted(bot, _data("D1", "U_ANA", False, False))


# --- the review's fixes ----------------------------------------------------------------


def test_a_rules_entry_bound_to_a_session_by_hand_gives_no_trust() -> None:
    """As the old lists' own index: only an entry that names a Bot gives Trust."""
    written = _store(_legacy(["U_ANA"], ["C1"]))
    channel = _data("C1", "U_ANA", False, False)
    assert _trusted(_read(written), channel)

    def by_hand(grant: dict[str, Any]) -> None:
        grant.pop("bot")
        grant["session"] = "some-session"

    assert not _trusted(_read(_hand(written, by_hand)), channel)


@pytest.mark.parametrize("stage", ["moved", "saved"])
def test_a_shared_bot_keeps_hearing_a_group_dm_its_old_list_named(stage: str) -> None:
    """On a shared app a Bot that lists conversations takes no DMs, yet its old list
    heard the listed group DM: it still does, as that channel, moved and after a save."""
    legacy = _legacy(["U_ANA"], ["C1", "G1"])
    bot = _read(legacy) if stage == "moved" else _read(_store(legacy, shared=True))
    shared = _group(("slack-rest", _legacy(["*"], [], "rest")), (SERVER, legacy))
    if stage == "moved":
        bot = next(b for b in shared.bots if b.name == BOT)
    assert bot.listen.direct_messages == "nobody" and "G1" in bot.listen.listed_group_dms
    for user, mention in (("U_ANA", False), ("U_ANA", True), ("U_CY", False)):
        assert _hears(bot, _data("G1", user, mention, False)) == listening.DELIVER
    # Another group DM follows the DM rule: nobody.
    assert _hears(bot, _data("G2", "U_ANA", True, False)) != listening.DELIVER


def test_rules_written_new_keep_the_dm_rule_in_a_named_group_dm() -> None:
    rules = listening.parse(
        {
            "v": 1,
            "direct_messages": "nobody",
            "channels": [{"channel": "G1", "hear": "all_messages"}],
        }
    )
    assert rules.listed_group_dms is None
    assert listening.decide(rules, _data("G1", "U_ANA", True, False)) != listening.DELIVER


def test_a_bot_the_kept_record_names_is_not_counted_toward_the_bot_turn_limit() -> None:
    """The stored sender list is empty in the rules form: the record names them."""
    written = _store(_legacy(["U_ANA", "B_HELPER"], ["C1"]))
    bot = _read(written)
    assert bot.allow_senders == ()
    assert listen_rights.named_bot(bot, _data("C1", "B_HELPER", False, True))
    assert not listen_rights.named_bot(bot, _data("C1", "B_OTHER", False, True))
    # Only where the record still holds: not in a channel it does not name.
    assert not listen_rights.named_bot(bot, _data("C9", "B_HELPER", False, True))


def test_a_save_with_a_record_it_cannot_check_is_refused_and_keeps_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written = _store(_legacy(["U_ANA"], ["C1"]))
    kept = copy.deepcopy(written)
    monkeypatch.setattr(listen_trust, "_key", lambda: None)
    with pytest.raises(ChannelRequestError) as refused:
        _store(written, change=_let_in("U_NEW"))
    assert refused.value.code == "no_signing_key"
    assert written == kept and listen_trust.KEY in written["bots"][BOT]


def test_a_listed_group_dm_with_a_c_id_is_heard_too() -> None:
    """Slack gives a group DM a ``G`` or a ``C`` id; only the event's ``mpim`` tells."""
    legacy = _legacy(["U_ANA"], ["C1", "C0GROUPDM1"])
    shared = _group(("slack-rest", _legacy(["*"], [], "rest")), (SERVER, legacy))
    bot = next(b for b in shared.bots if b.name == BOT)
    group = {**_data("C0GROUPDM1", "U_ANA", False, False), "channel_kind": "mpim"}
    assert _hears(bot, group) == listening.DELIVER
    assert _trusted(bot, group)


def test_a_mention_slack_named_no_kind_in_an_unlisted_place_gives_no_trust() -> None:
    """Slack may send the mention before its typed copy: no kind, and the list does not
    name that conversation, so the old lists never heard it there."""
    bot = _read(_legacy(["U_ANA"], ["C1"]))
    untyped = {**_data("G9", "U_ANA", True, False), "channel_kind": ""}
    assert not _trusted(bot, untyped)
    assert _trusted(bot, _data("C1", "U_ANA", False, False))


def test_everyone_keeps_trust_in_a_group_dm_the_list_named_moved_and_saved() -> None:
    """The recorded decision on ``*``: everyone in a conversation the list names."""
    legacy = _legacy(["*"], ["C1", "G1"])
    group = _data("G1", "U_X", True, False)
    assert _trusted(_read(legacy), group)
    assert _trusted(_read(_store(legacy)), group)
    assert not _trusted(_read(_store(legacy)), _data("G2", "U_X", True, False))


def test_a_stop_in_a_group_dm_the_old_list_named_still_reaches_the_bot() -> None:
    """Every kind of event there is judged as that channel: a Stop, a button press."""
    legacy = _legacy(["U_ANA"], ["C1", "G1"])
    shared = _group(("slack-rest", _legacy(["*"], [], "rest")), (SERVER, legacy))
    bot = next(b for b in shared.bots if b.name == BOT)
    stop = {**_data("G1", "U_ANA", False, False), "kind": "stop"}
    assert listening.decide(bot.listen, stop) == listening.DELIVER


def test_a_listed_group_dm_taken_off_takes_its_trust_with_it() -> None:
    written = _store(_legacy(["U_ANA"], ["C1", "G1"]))
    rules = listening.parse(
        {
            "v": 1,
            "direct_messages": ["U_ANA"],
            "channels": [{"channel": "C1", "hear": "all_messages"}],
        }
    )
    bot = _read(_store(written, rules=rules))
    assert not _trusted(bot, _data("G1", "U_ANA", True, False))


def _without_the_mark(entry: dict[str, Any]) -> listening.ListenRules:
    """The rules as a writer that never sends the mark would send them back."""
    rules = _read(entry).listen
    return listening.parse({k: v for k, v in rules.as_json().items() if k != "listed_group_dms"})


@pytest.mark.parametrize("how", ["same rules without the mark", "a replacement", "a change"])
def test_a_listed_group_dm_keeps_its_mark_while_its_channel_is_named(how: str) -> None:
    """Every writer kind: rules sent back without the mark, new rules that still name
    the channel, and a change (letting someone in) keep the group DM heard as a channel."""
    written = _store(_legacy(["U_ANA"], ["C1", "G1"]))
    marked = _read(written).listen.listed_group_dms
    assert "G1" in marked
    if how == "a change":
        again = _store(written, change=_let_in("U_NEW"))
    else:
        rules = _without_the_mark(written)
        assert rules.listed_group_dms is None
        if how == "a replacement":
            rules = listening.parse(
                {
                    "v": 1,
                    "direct_messages": ["U_ANA", "U_NEW"],
                    "channels": [
                        {"channel": "C1", "hear": "mentions"},
                        {"channel": "G1", "hear": "all_messages"},
                    ],
                }
            )
        again = _store(written, rules=rules)
    bot = _read(again)
    assert bot.listen.listed_group_dms == marked
    assert _hears(bot, _data("G1", "U_ANA", False, False)) == listening.DELIVER


def test_a_mark_is_never_taken_from_the_rules_a_writer_sends() -> None:
    """Rules that name a group DM the old lists never named do not mark it."""
    written = _store(_legacy(["U_ANA"], ["C1"]))
    rules = listening.parse(
        {
            "v": 1,
            "direct_messages": ["U_ANA"],
            "channels": [{"channel": "G1", "hear": "all_messages"}],
            "listed_group_dms": ["G1"],
        }
    )
    bot = _read(_store(written, rules=rules))
    assert bot.listen.listed_group_dms == frozenset()
    # Named now, but the old list never heard that group DM: it stays closed.
    assert _hears(bot, _data("G1", "U_ANA", True, False)) == listening.DROP
