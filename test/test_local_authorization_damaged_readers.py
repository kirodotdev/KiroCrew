"""Every reader of the grant record, beside a damaged row and on its own damaged row.

A cell of the table is one reader and whose row is damaged. Another's damaged row changes no
answer. A reader's own damaged row is only ever refused, and the owner's revoke succeeds.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

import pytest
import test_crew_api_installed_grant as harness
from test_local_authorization import ASK, REDIRECT, VERIFIER

from kiro_crew.dashboard import crew_api_schedule_runs as schedule_runs
from kiro_crew.dashboard import crew_api_unattended as unattended
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard import local_authorization_installed as installed

audit = harness.audit
clear_nonces = harness.clear_nonces
clock = harness.clock
enabled = harness.enabled
preview = harness.preview
rows = harness.rows
store = harness.store
ticked = harness.ticked

APP, INSTALL, ISSUER, OWNER = harness.APP, harness.INSTALL, harness.ISSUER, harness.OWNER
SCOPES = ["bots:chat", "responses:write", la.CHATS_LIST]
IDS = {"alpha": "m-alpha"}
ABSENT = object()
NAN, INF = float("nan"), float("inf")

#: What becomes of the damaged row: the whole of it, or one of its fields.
WHOLE: dict[str, Any] = {"text": "no object", "null": None, "a list": [], "empty": {}}
GRANT_FIELDS: dict[str, tuple[Any, ...]] = {
    "status": (ABSENT, None, 1, ["active"]),
    "kind": (None, 3, "enrty", ["entry"]),
    "expires_at": (ABSENT, None, "soon", True, NAN, INF, "9" * 5000),
    "refresh_expires_at": (ABSENT, None, "soon", True, NAN, INF),
    "namespace": (ABSENT, None, 3),
    "client_id": (ABSENT, None, 3),
    "scopes": (ABSENT, None, 3, "responses:write", [3], [["a"]], {"a": 1}),
    "entitlements": (None, 3, "x", [3], [None], {"a": 1}),
    "bots": (None, 3, ["alpha"], {"ids": 3}, {"ids": [["a"]]}, {"ids": None}),
    "workspace_roots": (3, "x", ["/tmp"], {"a": 1}),
    "refresh_n": (ABSENT, None, "1", -1, 1.5),
    "renewals": (None, "1", [1], -1),
    "rate_limit_per_minute": (0, -1, "3", 2.5, [1]),
}
REQUEST_FIELDS: dict[str, tuple[Any, ...]] = {
    "status": (ABSENT, None, 1, "later", ["pending"]),
    "expires_at": (ABSENT, None, "soon", NAN, INF),
    "asked_at": (ABSENT, None, "then"),
    "user_code": (ABSENT, None, 3),
    "client_id": (ABSENT, None, 3),
    "redirect_uri": (ABSENT, None, 3),
    "namespace": (ABSENT, None, 3),
    "state": (ABSENT, None, 3),
    "code_challenge": (ABSENT, None, 3),
    "scopes": (ABSENT, None, 3, "x", [3]),
    "bots": (None, 3, "x", [3], [["a"]]),
    "workspace_roots": (None, 3, "x", [3]),
    "code_hash": (None, 3),
    "grant_id": (3, ["x"]),
}
#: The fields of a grant that only some kinds use: another kind's row is whole without them.
ONLY: dict[str, tuple[str, ...]] = {
    "bots": ("local", "entry"),
    "workspace_roots": ("local", "entry", "owner_remote"),
    "refresh_n": ("local",),
}
#: What a grant works as before with: a field only shown to people, one that reads as not
#: given when it cannot be read, one an older build did not write, one a later build adds.
HARMLESS: dict[str, tuple[Any, ...]] = {
    "client_name": (ABSENT, None, 3),
    "created_at": (ABSENT, None, "then", NAN, INF),
    "pause": (None, 3, "x", ["x"]),
    "memory": (ABSENT, 3, ["read"], "later"),
    "memory_global": (ABSENT, None, "yes"),
    "chat_titles": (ABSENT, None, "yes"),
    "bots_chat_terms": (ABSENT, None, "x"),
    "chats_list_terms": (ABSENT, None, "x"),
    "bot_member_ids": (ABSENT, None, 3),
    "entitlements": (ABSENT,),
    "bots": (ABSENT,),
    "workspace_roots": (ABSENT, None),
    "renewals": (ABSENT,),
    "rate_limit_per_minute": (ABSENT, None),
    "from_a_later_build": ({"a": [1]}, None, 3),
}
#: What the owner's answer put in a request, which its code turns into a grant.
ANSWERED: dict[str, tuple[Any, ...]] = {
    "granted_scopes": (ABSENT, None, 3, [3]),
    "granted_bots": (None, 3, [3]),
    "granted_bot_member_ids": (None, 3, ["a"]),
    "granted_workspace_roots": (None, 3, ["/tmp"]),
    "code_expires_at": (ABSENT, None, "soon"),
}


def _damages(fields: dict[str, tuple[Any, ...]]) -> list[tuple[str, Any]]:
    whole: list[tuple[str, Any]] = [(how, None) for how in WHOLE]
    return whole + [(field, value) for field, values in fields.items() for value in values]


GRANT_DAMAGE, REQUEST_DAMAGE = _damages(GRANT_FIELDS), _damages(REQUEST_FIELDS)


def _damage_of(who: str) -> list[tuple[str, Any]]:
    """What damages *who*'s grant: a field its kind does not use does not."""
    return [(how, value) for how, value in GRANT_DAMAGE if who in ONLY.get(how, (who,))]


class World:
    """One record with a grant of every kind, some requests, and what each app holds."""

    def __init__(self, store: Any, clock: Any) -> None:
        self.store, self.clock = store, clock
        self.tokens: dict[str, dict[str, Any]] = {}
        self.codes: dict[str, str] = {}
        self.asks: dict[str, str] = {}
        self.ids: dict[str, str] = {}
        for name in ("local", "bystander"):
            self.asks[name] = self.ask()
            self.codes[name] = self._approved(name)
            self.tokens[name] = self.redeem(self.codes[name])
            self.ids[name] = self.tokens[name]["grant_id"]
            clock.now += 1
        remote = entry.EntryTerms("Laptop", ["owner:read"], [], {}, kind=la.KIND_OWNER_REMOTE)
        far = entry.EntryTerms("Server", ["bots:read"], ["alpha"], dict(IDS))
        self.pairs: dict[str, tuple[str, str]] = {}
        for name, terms in (("entry", far), ("owner_remote", remote)):
            view, client_id, secret = entry.create(store, terms, caller=OWNER)
            self.ids[name], self.pairs[name] = view["grant_id"], (client_id, secret)
            clock.now += 1
        self.ids["installed"] = harness._on(store, "bots:chat", "responses:write")
        # Two that wait for the owner, and one approved whose code was sent.
        self.asks |= {"waiting": self.ask(), "other": self.ask(), "sent": self.ask()}
        self.codes["sent"] = self._approved("sent")
        clock.now += la.POLL_INTERVAL_SECS
        self.now = clock.now
        self.base = store._path.read_text(encoding="utf-8")

    def ask(self) -> str:
        kind, view = self.store.authorize({**ASK, "scope": " ".join(SCOPES)}, ["alpha"])
        assert kind == "created"
        return str(view["request_id"])

    def ask_again(self, name: str) -> str:
        query = {**ASK, "scope": " ".join(SCOPES), "request_id": self.asks[name]}
        kind, answer = self.store.authorize(query, ["alpha"])
        return kind if kind == "pending" else str(answer)

    def _approved(self, name: str) -> str:
        self.decide(name, True)
        self.clock.now += la.POLL_INTERVAL_SECS
        return self.ask_again(name).split("code=")[1].split("&")[0]

    def decide(self, name: str, approve: bool) -> str:
        given: dict[str, Any] = {"bots": ["alpha"], "identities": IDS} if approve else {}
        scopes = SCOPES if approve else None
        answer = self.store.decide(self.asks[name], approve, scopes, caller=OWNER, **given)
        return str(answer["status"])

    def redeem(self, code: str) -> dict[str, Any]:
        return self.store.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)

    def record(self) -> dict[str, Any]:
        return json.loads(self.store._path.read_text(encoding="utf-8"))

    def keep(self, record: dict[str, Any]) -> None:
        self.store._path.write_text(json.dumps(record), encoding="utf-8")

    def reset(self) -> None:
        self.clock.now = self.now
        self.store._path.write_text(self.base, encoding="utf-8")

    def damage(self, part: str, row_id: str, how: str, value: Any) -> None:
        self.reset()
        record = self.record()
        if how in WHOLE:
            record[part][row_id] = WHOLE[how]
        elif value is ABSENT:
            record[part][row_id].pop(how, None)
        else:
            record[part][row_id][how] = value
        self.keep(record)


@pytest.fixture
def world(store, clock, enabled, rows, monkeypatch) -> World:
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return World(store, clock)


def _access(world: World, who: str) -> str:
    """An access token of *who*'s, made while its row was whole."""
    row = json.loads(world.base)["grants"][world.ids[who]]
    made = world.store._access_token(world.ids[who], row, list(row["scopes"]), ISSUER, world.now)
    return str(made["access_token"])


def _turned_on(world: World, who: str) -> str:
    grant_id = harness._on(world.store, "bots:chat", "responses:write")
    return "kept" if grant_id == world.ids["installed"] else "a new one"


def _ended(end: Callable[[World, str], Any]) -> Callable[[World, str], Any]:
    """A reader that ends the grant: its status in the file then, when nothing uses it."""

    def reader(world: World, who: str) -> Any:
        end(world, who)
        assert world.store.verify(_access(world, who)) is None
        return world.record()["grants"][world.ids[who]]["status"]

    return reader


def _paused(changed: Any) -> str:
    view, newly = changed
    return f"{view['status']} {newly}"


def _reuse(world: World, who: str) -> None:
    with pytest.raises(la.AuthError) as refused:
        world.redeem(world.codes[who])
    assert refused.value.error == "invalid_grant"


def _of(call: Callable[[Any, str], Any]) -> Callable[[World, str], Any]:
    return lambda world, who: call(world.store, world.ids[who])


#: Each reader of a grant: whose it reads, how, and what a damaged row of its own gives.
GRANT_READERS: dict[str, tuple[tuple[str, ...], Callable[[World, str], Any], Any]] = {
    "verify": (
        ("local", "entry", "owner_remote", "installed"),
        lambda w, who: w.store.verify(_access(w, who)),
        None,
    ),
    "refused_as": (("local",), lambda w, who: w.store.refused_as(_access(w, who)), ("", "")),
    "grant": (("local", "entry"), _of(lambda s, gid: s.grant(gid)), "GrantDamaged"),
    "works_now": (("local", "installed"), _of(lambda s, gid: s.works_now(gid)), False),
    "active_now": (("local", "installed"), _of(lambda s, gid: s.active_now(gid)), False),
    "ends_at": (("local",), _of(lambda s, gid: s.ends_at(gid)), 0),
    "holds_scope": (
        ("local", "installed"),
        _of(lambda s, gid: s.holds_scope(gid, "responses:write")),
        False,
    ),
    "memory_global": (("local",), _of(lambda s, gid: s.memory_global(gid)), False),
    "memory_setting": (("local",), _of(lambda s, gid: s.memory_setting(gid)), "none"),
    "chat_list_access": (
        ("local",),
        _of(lambda s, gid: s.chat_list_access(gid)),
        (False, False),
    ),
    "chat_list_grants": (("local",), _of(lambda s, gid: gid in s.chat_list_grants()), False),
    "chat_list_readers": (("local",), _of(lambda s, gid: gid in s.chat_list_readers()), False),
    # What an app made is kept until the owner revokes its damaged grant.
    "live_grants": (("local", "entry"), _of(lambda s, gid: gid in s.live_grants()), True),
    "workspace_roots": (("local",), _of(lambda s, gid: s.workspace_roots(gid)), ()),
    "bots_in_range": (
        ("local", "installed"),
        _of(lambda s, gid: s.bots_in_range(gid, IDS)),
        [],
    ),
    "bots_a_turn_may_run": (
        ("local", "installed"),
        _of(lambda s, gid: s.bots_a_turn_may_run(gid, IDS)),
        [],
    ),
    "bots_unless_paused": (("local",), _of(lambda s, gid: s.bots_unless_paused(gid, IDS)), []),
    "stopped_in_memory": (
        ("local",),
        _of(lambda s, gid: (s.works_now(gid), s.stopped_in_memory(gid))),
        (False, True),
    ),
    "update": (
        ("local",),
        lambda w, who: _paused(w.store.update(w.ids[who], pause=True, bots=None, caller=OWNER)),
        "GrantDamaged",
    ),
    "resume": (
        ("local",),
        lambda w, who: w.store.resume(w.ids[who], caller=OWNER)["status"],
        "GrantDamaged",
    ),
    "renew": (
        ("owner_remote",),
        lambda w, who: entry.renew(w.store, w.ids[who], 1, caller=OWNER)[1] == w.pairs[who][0],
        "GrantDamaged",
    ),
    "revoke_grant": (
        ("local", "entry", "owner_remote", "installed"),
        _ended(lambda w, who: w.store.revoke_grant(w.ids[who], caller=OWNER)),
        "revoked",
    ),
    "a code used again": (("local",), _ended(_reuse), "revoked"),
    "refresh": (
        ("local",),
        lambda w, who: w.store.refresh(
            "notely-desktop", w.tokens[who]["refresh_token"], "", ISSUER
        )["scope"],
        "invalid_grant",
    ),
    "entry.access_token": (
        ("entry", "owner_remote"),
        lambda w, who: entry.access_token(w.store, *w.pairs[who], ISSUER)[0],
        entry.Refused,
    ),
    "installed.access_token": (
        ("installed",),
        lambda w, who: installed.access_token(w.store, APP, ISSUER)["grant_id"],
        installed.NoInstalledGrant,
    ),
    "installed.grant_id_of": (
        ("installed",),
        lambda w, who: installed.grant_id_of(w.store, APP),
        None,
    ),
    "installed.made_bots_of": (
        ("installed",),
        lambda w, who: installed.made_bots_of(w.store, APP),
        [],
    ),
    "installed.turn_on": (("installed",), _turned_on, "a new one"),
    "installed.turn_off": (
        ("installed",),
        lambda w, who: installed.turn_off(w.store, APP, caller=OWNER),
        None,
    ),
    "installed.narrow": (
        ("installed",),
        lambda w, who: installed.narrow(w.store, APP, ["responses:write"], caller=OWNER),
        None,
    ),
    "unattended": (("installed",), lambda w, who: unattended._holds_unattended(w.ids[who]), True),
}
#: The rest of the readers: what a damaged row of their own gives has a test of its own.
OTHERS_ONLY: dict[str, tuple[tuple[str, ...], Callable[[World, str], Any]]] = {
    "revoke_token": (
        ("local",),
        _ended(lambda w, who: w.store.revoke_token(w.tokens[who]["refresh_token"])),
    ),
    "installed.apps_with_grant": (
        ("installed",),
        lambda w, who: installed.apps_with_grant(w.store),
    ),
    "installed.remove": (
        ("installed",),
        _ended(lambda w, who: installed.remove(w.store, APP, caller=OWNER)),
    ),
    "holds_owner_remote_record": (
        ("owner_remote",),
        lambda w, who: entry.holds_owner_remote_record(w.store),
    ),
}
OWN_CELLS = [(name, who) for name, (kinds, *_) in GRANT_READERS.items() for who in kinds]
CELLS = OWN_CELLS + [(name, who) for name, (kinds, _) in OTHERS_ONLY.items() for who in kinds]


def _answer(call: Callable[[World, str], Any], world: World, who: str) -> Any:
    """What the reader answers, or the refusal it raises."""
    try:
        return call(world, who)
    except la.AuthError as refused:
        return refused.error
    except (la.UnknownRequest, entry.Refused, installed.NoInstalledGrant) as refused:
        return type(refused)
    except ValueError as refused:
        return type(refused).__name__


@pytest.mark.parametrize("name, who", CELLS)
def test_another_grants_damaged_row_changes_no_answer(world: World, name: str, who: str) -> None:
    call = {**GRANT_READERS, **OTHERS_ONLY}[name][1]
    world.reset()
    whole = _answer(call, world, who)
    for how, value in GRANT_DAMAGE:
        world.damage("grants", world.ids["bystander"], how, value)
        kept = json.dumps(world.record()["grants"][world.ids["bystander"]])
        assert _answer(call, world, who) == whole, (how, value)
        # And whatever was written, the damaged row is there for the owner as it was.
        after = world.record()
        assert json.dumps(after["grants"][world.ids["bystander"]]) == kept, (how, value)
        assert set(after) == {"requests", "grants"}


@pytest.mark.parametrize("name, who", OWN_CELLS)
def test_a_damaged_grant_is_only_refused(world: World, name: str, who: str) -> None:
    _kinds, call, refused = GRANT_READERS[name]
    for how, value in _damage_of(who):
        if name == "installed.turn_on" and how in WHOLE:
            continue  # nothing says whose it was
        world.damage("grants", world.ids[who], how, value)
        assert _answer(call, world, who) == refused, (how, value)


@pytest.mark.parametrize("who", ["local", "entry", "owner_remote", "installed"])
@pytest.mark.parametrize("others", ["whole", "damaged"])
def test_the_owner_lists_and_revokes_every_grant(world: World, who: str, others: str) -> None:
    whole = {row["grant_id"]: row for row in world.store.grants()}
    assert set(whole) == set(world.ids.values())
    for how, value in _damage_of(who):
        world.damage("grants", world.ids[who], how, value)
        if others == "damaged":
            record = world.record()
            record["grants"] = dict.fromkeys(whole, record["grants"][world.ids[who]])
            world.keep(record)
        listed = {row["grant_id"]: row for row in world.store.grants()}
        assert set(listed) == set(whole), (how, value)
        assert "damaged" in listed[world.ids[who]]["client_name"], (how, value)
        for grant_id in [world.ids[who], *(gid for gid in whole if gid != world.ids[who])]:
            if others == "whole" and grant_id != world.ids[who]:
                assert listed[grant_id] == whole[grant_id], (how, value)
            assert world.store.revoke_grant(grant_id, caller=OWNER) is True, (how, value)
        assert world.store.grants() == [], (how, value)


def test_an_app_gives_up_its_damaged_grant_unless_it_may_be_the_owners_own(world: World) -> None:
    for how, value in GRANT_DAMAGE:
        world.damage("grants", world.ids["local"], how, value)
        told = how not in WHOLE and how != "kind"
        assert world.store.revoke_token(world.tokens["local"]["refresh_token"]) is told
        assert world.store.verify(_access(world, "local")) is None
        assert len(world.store.grants()) == len(world.ids) - told, (how, value)


def test_a_schedule_of_a_damaged_grant_is_refused_and_not_taken_for_an_ended_one(
    world: World,
) -> None:
    for how, value in _damage_of("local"):
        world.damage("grants", world.ids["local"], how, value)
        with pytest.raises(ValueError):
            schedule_runs._judge_grant(world.ids["local"], "alpha")
    # Past its expiry, and once the owner revoked it, it has ended.
    world.damage("grants", world.ids["local"], "namespace", None)
    world.clock.now = world.record()["grants"][world.ids["local"]]["expires_at"] + 1
    with pytest.raises(schedule_runs._Ended):
        schedule_runs._judge_grant(world.ids["local"], "alpha")
    world.damage("grants", world.ids["local"], "namespace", None)
    world.store.revoke_grant(world.ids["local"], caller=OWNER)
    with pytest.raises(schedule_runs._Ended):
        schedule_runs._judge_grant(world.ids["local"], "alpha")


def test_the_apps_judged_at_a_start_hold_a_damaged_grant_too(world: World) -> None:
    world.damage("grants", world.ids["installed"], "expires_at", "soon")
    assert installed.apps_with_grant(world.store) == [APP]
    # The grant of the install that is there stays for the owner to see; another's goes.
    assert installed.remove(world.store, APP, caller=OWNER, install=INSTALL) == []
    assert installed.remove(world.store, APP, caller=OWNER, install="another") == [
        world.ids["installed"]
    ]


def test_an_app_removed_ends_its_damaged_grant_and_no_other(world: World) -> None:
    for how, value in _damage_of("installed"):
        if how in WHOLE:
            continue  # nothing says whose it was
        world.damage("grants", world.ids["installed"], how, value)
        assert installed.remove(world.store, APP, caller=OWNER) == [world.ids["installed"]]
        left = {row["grant_id"] for row in world.store.grants()}
        assert left == set(world.ids.values()) - {world.ids["installed"]}, (how, value)


def test_the_remote_record_is_never_a_false_no(world: World) -> None:
    for how, value in _damage_of("owner_remote"):
        world.damage("grants", world.ids["owner_remote"], how, value)
        unknown = how in WHOLE or how == "kind"
        held = _answer(lambda w, who: entry.holds_owner_remote_record(w.store), world, "")
        assert held == ("ValueError" if unknown else True), (how, value)
        world.store.revoke_grant(world.ids["owner_remote"], caller=OWNER)
        assert entry.holds_owner_remote_record(world.store) is True, (how, value)


def _works(world: World, who: str, now: dict[str, Any], why: Any) -> None:
    """*who*'s grant can do what it could while its row was whole, and is not named damaged."""
    store = world.store
    held = store.verify(_access(world, who))
    assert held is not None, why
    assert {**asdict(held), "client_name": ""} == {**now, "client_name": ""}, why
    assert store.works_now(world.ids[who]) and store.active_now(world.ids[who]), why
    row = next(row for row in store.grants() if row["grant_id"] == world.ids[who])
    assert "damaged" not in row["client_name"], why
    for pause in (True, False):  # the owner's pause and resume
        if pause:
            store.update(world.ids[who], pause=True, bots=None, caller=OWNER)
        else:
            store.resume(world.ids[who], caller=OWNER)
        assert store.works_now(world.ids[who]) and store.active_now(world.ids[who]) is not pause
    if who == "local":
        assert store.refresh("notely-desktop", world.tokens[who]["refresh_token"], "", ISSUER)
    elif who == "installed":
        assert installed.access_token(store, APP, ISSUER)["grant_id"] == world.ids[who], why
    else:
        assert entry.access_token(store, *world.pairs[who], ISSUER)[0] == world.ids[who], why


@pytest.mark.parametrize("who", ["local", "entry", "owner_remote", "installed"])
@pytest.mark.parametrize("field", [*HARMLESS, *(f"unused {field}" for field in ONLY)])
def test_a_field_that_bounds_nothing_costs_a_grant_nothing(
    world: World, who: str, field: str
) -> None:
    world.reset()
    now = asdict(world.store.verify(_access(world, who)))
    values = HARMLESS.get(field, ())
    if field.startswith("unused "):
        field = field.removeprefix("unused ")
        values = () if who in ONLY[field] else GRANT_FIELDS[field]
    for value in values:
        world.damage("grants", world.ids[who], field, value)
        _works(world, who, now, (field, value))


#: The fields each build added to a local grant, oldest first. The other kinds' rows have
#: not changed since the build that first wrote them.
OLD_FIELDS = (
    set(),
    {"bots"},
    {"bot_member_ids"},
    {"bots_chat_terms", "memory"},
    {"chat_titles", "chats_list_terms"},
    {"entitlements"},
    {"memory_global"},
    {"workspace_roots"},
)
FIRST_FIELDS = {
    "namespace", "client_id", "client_name", "scopes", "status", "created_at", "expires_at",
    "refresh_n", "refresh_expires_at",
}  # fmt: skip


@pytest.mark.parametrize("build", range(len(OLD_FIELDS)))
def test_a_grant_an_earlier_build_wrote_still_works(world: World, build: int) -> None:
    world.reset()
    now = asdict(world.store.verify(_access(world, "local")))
    record = world.record()
    row = record["grants"][world.ids["local"]]
    written = FIRST_FIELDS.union(*OLD_FIELDS[: build + 1])
    assert written <= set(row) and (build < len(OLD_FIELDS) - 1 or written == set(row))
    record["grants"][world.ids["local"]] = {k: v for k, v in row.items() if k in written}
    world.keep(record)
    _works(world, "local", now, build)


#: Each reader of a grant request: whose, how, and what a damaged row of its own gives.
REQUEST_READERS: dict[str, tuple[str, Callable[[World, str], Any], Any]] = {
    "authorize": ("waiting", lambda w, who: bool(w.ask()), True),
    "ask again": ("waiting", lambda w, who: w.ask_again(who), "invalid_request"),
    "pending": (
        "waiting",
        lambda w, who: [r for r in w.store.pending() if r["request_id"] == w.asks[who]],
        [],
    ),
    "request": ("waiting", lambda w, who: w.store.request(w.asks[who]), la.UnknownRequest),
    "request_for_decision": (
        "waiting",
        lambda w, who: w.store.request_for_decision(w.asks[who]),
        la.UnknownRequest,
    ),
    "approve": ("waiting", lambda w, who: w.decide(who, True), la.UnknownRequest),
    "deny": ("waiting", lambda w, who: w.decide(who, False), la.UnknownRequest),
    "redeem": ("sent", lambda w, who: w.redeem(w.codes[who])["scope"], "invalid_grant"),
}


@pytest.mark.parametrize("name", REQUEST_READERS)
def test_another_apps_damaged_request_changes_no_answer(world: World, name: str) -> None:
    who, call, _refused = REQUEST_READERS[name]
    world.reset()
    whole = _answer(call, world, who)
    for how, value in REQUEST_DAMAGE:
        world.damage("requests", world.asks["other"], how, value)
        assert _answer(call, world, who) == whole, (how, value)


@pytest.mark.parametrize("name", REQUEST_READERS)
def test_a_damaged_request_is_only_refused(world: World, name: str) -> None:
    who, call, refused = REQUEST_READERS[name]
    answered = _damages(ANSWERED)[len(WHOLE) :] if name == "redeem" else []
    for how, value in REQUEST_DAMAGE + answered:
        world.damage("requests", world.asks[who], how, value)
        before = copy.deepcopy(world.record()["grants"])
        assert _answer(call, world, who) == refused, (how, value)
        assert json.dumps(world.record()["grants"]) == json.dumps(before), (how, value)


def test_a_request_whose_shown_fields_cannot_be_read_is_answered_as_any_other(
    world: World,
) -> None:
    for how in ("client_name", "created_at", "from_a_later_build"):
        for value in HARMLESS[how]:
            world.damage("requests", world.asks["waiting"], how, value)
            assert world.asks["waiting"] in [row["request_id"] for row in world.store.pending()]
            assert world.decide("waiting", True) == "approved", (how, value)
            world.damage("requests", world.asks["sent"], how, value)
            token = world.redeem(world.codes["sent"])
            assert world.store.verify(token["access_token"]) is not None, (how, value)


def test_a_request_an_earlier_build_answered_still_becomes_a_grant(world: World) -> None:
    world.reset()
    record = world.record()
    for field in (
        "decided_at", "decided_by", "granted_bot_member_ids", "entitlements",
        "granted_entitlements", "granted_memory_global", "workspace_roots",
        "granted_workspace_roots",
    ):  # fmt: skip
        record["requests"][world.asks["sent"]].pop(field, None)
    world.keep(record)
    token = world.redeem(world.codes["sent"])
    assert world.store.verify(token["access_token"]) is not None


def test_a_used_code_ends_its_grant_though_its_request_is_damaged(world: World) -> None:
    for how, value in REQUEST_DAMAGE:
        if how in WHOLE or how in ("code_hash", "grant_id"):
            continue  # nothing says which grant the code led to
        world.damage("requests", world.asks["local"], how, value)
        world.store.update(world.ids["bystander"], pause=True, bots=None, caller=OWNER)
        assert world.store.verify(_access(world, "local")) is not None
        _reuse(world, "local")
        assert world.store.verify(_access(world, "local")) is None, (how, value)


def test_a_damaged_request_that_led_to_no_grant_goes_with_the_next_change(world: World) -> None:
    for how, value in REQUEST_DAMAGE:
        world.damage("requests", world.asks["other"], how, value)
        assert world.store.revoke_grant(world.ids["local"], caller=OWNER) is True
        left = world.record()["requests"]
        assert world.asks["other"] not in left, (how, value)
        assert world.asks["waiting"] in left, (how, value)
