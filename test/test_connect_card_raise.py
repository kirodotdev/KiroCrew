"""The gateway raises the Connect card on a dead Crew-held sign-in (RFC sign-in §7.3).

Covers :mod:`kiro_crew.dashboard.connect_card_raise`, the Connection proxy's
``needs_auth`` refusals that call it, and the card's Reconnect read and preview.
"""

from __future__ import annotations

import asyncio
import os
import threading
import types

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import change_card_catalog as catalog
from kiro_crew.connections import crew_oauth
from kiro_crew.connections.crew_oauth import CrewOAuthError, Tokens, TokenStore
from kiro_crew.dashboard import connect_card_raise as raise_mod
from kiro_crew.secrets import SecretVault
from kiro_crew.testing.wait import async_wait_until, await_until


def _slot(**over):
    base = {
        "_app": "",
        "turn_running": True,
        "_turn_channel_origin": False,
        "_turn_channel_narrowed": False,
        "_turn_user_sent": True,
    }
    base.update(over)
    return types.SimpleNamespace(**base)


def _state(monkeypatch, slot, slot_key="web:chat-1"):
    import kiro_crew.dashboard.session_control as session_control

    monkeypatch.setattr(session_control, "caller_slot_key", lambda state, sk: slot_key)
    return types.SimpleNamespace(get_slot=lambda key: slot if key == slot_key else None)


_SLOT_CASES = [
    ({}, "web:chat-1", "chat-1"),
    ({"turn_running": False}, "web:chat-1", "chat-1"),
    ({"_turn_channel_origin": True}, "web:chat-1", "chat-1"),
    ({"_turn_channel_narrowed": True}, "web:chat-1", "chat-1"),
    ({"_turn_user_sent": False}, "web:chat-1", "chat-1"),
    ({"_app": "notes"}, "web:chat-1", "chat-1"),
    ({}, "cron-job", "cron-run"),
    ({}, "workflow-run", "workflow-run"),
    ({}, "web:chat-1", "subagent:abc"),
]
_SLOT_IDS = [
    "person-sent",
    "no-turn",
    "channel-turn",
    "channel-steer",
    "not-sent-by-person",
    "app-session",
    "cron-slot",
    "workflow-slot",
    "subagent",
]


def test_only_a_turn_the_person_sent_in_the_dashboard_names_its_slot(monkeypatch):
    for over, slot_key, sk in _SLOT_CASES:
        state = _state(monkeypatch, _slot(**over), slot_key=slot_key)
        got = raise_mod.dashboard_user_turn_slot(state, sk)
        assert got == (
            slot_key if over == {} and slot_key == "web:chat-1" and sk == "chat-1" else None
        )


class _Request(dict):
    def __init__(self, sk, state):
        super().__init__(internal_auth=True)
        self.headers = {"X-Session-Key": sk}
        self.app = {"state": state}


@pytest.mark.asyncio
@pytest.mark.parametrize(("over", "slot_key", "sk"), _SLOT_CASES, ids=_SLOT_IDS)
async def test_the_gateway_admits_exactly_the_turns_the_card_route_admits(
    monkeypatch, over, slot_key, sk
):
    """A tightening of the card route's admission must reach the gateway's copy."""
    import kiro_crew.member_memory_auth as member_memory_auth
    from kiro_crew.dashboard.guide_runs import GuideError
    from kiro_crew.dashboard.handlers import guide

    monkeypatch.setattr(member_memory_auth, "session_key_is_attested", lambda request, key: True)
    state = _state(monkeypatch, _slot(**over), slot_key=slot_key)
    try:
        await guide._resolve_agent_caller(_Request(sk, state), "cards.propose")
        route_admits = True
    except GuideError:
        route_admits = False
    assert (raise_mod.dashboard_user_turn_slot(state, sk) is not None) == route_admits


_GRANT = {"grantPresent": True, "fingerprint": "f1", "needs_auth": True}


def _card(status="pending", before=None):
    return {
        "id": "c1",
        "status": status,
        "params": {"slug": "slack"},
        "before": dict(_GRANT if before is None else before),
    }


class _Store:
    def __init__(self, open_card=None, *, save_fails=False):
        self.open_card = open_card
        self.save_fails = save_fails
        self.flushes = 0

    def open_duplicate(self, slot_key, kind, params):
        return self.open_card

    async def flush(self, *, strict=False):
        from kiro_crew.dashboard.change_cards import CardError

        self.flushes += 1
        if self.save_fails:
            raise CardError(503, "checkpoint_failed", "the change card could not be saved")


def _raise_env(
    monkeypatch, store, *, slugs=("slack",), refuse=None, gate=None, now=None, expired=None
):
    import kiro_crew.connections.registry as registry
    import kiro_crew.dashboard.change_cards as change_cards
    import kiro_crew.dashboard.handlers.change_cards as routes
    import kiro_crew.dashboard.handlers.change_cards_propose as propose_mod

    monkeypatch.setattr(registry, "get_visible_providers", lambda: [{"slug": s} for s in slugs])
    monkeypatch.setattr(change_cards, "card_store_for", lambda state: store)

    async def _read_state(kind, params, evidence, *, state=None, app=None):
        return dict(_GRANT if now is None else now)

    async def _expire(state, slot_key, kind, params):
        if expired is not None:
            expired.append(params)
        store.open_card = None

    monkeypatch.setattr(change_cards, "read_state", _read_state)
    monkeypatch.setattr(routes, "_expire_made", _expire)
    proposed = []

    async def _propose(state, slot_key, sk, *, kind, params, reason, app=None, claim=None):
        if refuse is not None:
            raise refuse
        if gate is not None:
            await gate(proposed)
        proposed.append((slot_key, sk, kind, params, reason))
        store.open_card = _card()
        return {}

    monkeypatch.setattr(propose_mod, "propose_in_slot", _propose)
    return proposed


@pytest.mark.asyncio
async def test_a_refused_call_puts_one_connect_card_in_the_chat(monkeypatch):
    state = _state(monkeypatch, _slot())
    proposed = _raise_env(monkeypatch, _Store())
    assert await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    assert proposed == [
        (
            "web:chat-1",
            "chat-1",
            catalog.KIND_CONNECTION_CONNECT,
            {"slug": "slack"},
            "A slack tool call was refused. The saved sign-in no longer works.",
        )
    ]


@pytest.mark.asyncio
async def test_a_call_with_no_saved_sign_in_says_so_on_the_card(monkeypatch):
    state = _state(monkeypatch, _slot())
    proposed = _raise_env(monkeypatch, _Store())
    assert await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack", dead=False)
    assert proposed[0][4] == "A slack tool call was refused. No sign-in is saved for it."


@pytest.mark.asyncio
async def test_a_second_refusal_while_the_card_waits_proposes_nothing(monkeypatch):
    state = _state(monkeypatch, _slot())
    store = _Store(open_card=_card())
    proposed = _raise_env(monkeypatch, store)
    assert await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    assert proposed == [] and store.flushes == 1


@pytest.mark.asyncio
async def test_a_card_previewed_before_the_grant_changed_is_replaced(monkeypatch):
    state = _state(monkeypatch, _slot())
    expired = []
    store = _Store(open_card=_card(before={"grantPresent": False, "fingerprint": None}))
    proposed = _raise_env(monkeypatch, store, expired=expired)
    assert await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    assert expired == [{"slug": "slack"}] and len(proposed) == 1


@pytest.mark.asyncio
async def test_only_needs_auth_changing_keeps_the_waiting_card(monkeypatch):
    state = _state(monkeypatch, _slot())
    expired = []
    store = _Store(open_card=_card(before={**_GRANT, "needs_auth": False}))
    proposed = _raise_env(monkeypatch, store, expired=expired)
    assert await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    assert expired == [] and proposed == []


@pytest.mark.asyncio
async def test_a_waiting_card_that_cannot_be_saved_is_not_reported_as_shown(monkeypatch):
    state = _state(monkeypatch, _slot())
    proposed = _raise_env(monkeypatch, _Store(open_card=_card(), save_fails=True))
    assert not await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    assert proposed == []


@pytest.mark.asyncio
async def test_a_card_being_applied_counts_as_shown(monkeypatch):
    state = _state(monkeypatch, _slot())
    expired = []
    store = _Store(open_card=_card(status="applying", before={"grantPresent": False}))
    proposed = _raise_env(monkeypatch, store, expired=expired)
    assert await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    assert expired == [] and proposed == []


@pytest.mark.asyncio
async def test_two_refusals_at_once_propose_one_card(monkeypatch):
    state = _state(monkeypatch, _slot())
    entered, release = asyncio.Event(), asyncio.Event()

    async def _gate(proposed):
        entered.set()
        await await_until(release, what="the test releases the first proposal")

    proposed = _raise_env(monkeypatch, _Store(), gate=_gate)
    first = asyncio.ensure_future(raise_mod.raise_connect_card({"state": state}, "chat-1", "slack"))
    await await_until(entered, what="the first raise reaches its proposal")
    second = asyncio.ensure_future(
        raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    )
    release.set()
    assert await await_until(asyncio.gather(first, second), what="both raises") == [True, True]
    assert len(proposed) == 1


@pytest.mark.asyncio
async def test_the_agent_s_own_card_landing_first_still_counts_as_shown(monkeypatch):
    from kiro_crew.dashboard.change_cards import CardError

    state = _state(monkeypatch, _slot())
    store = _Store()
    _raise_env(monkeypatch, store, refuse=CardError(409, "duplicate_card", "same card"))
    store.open_duplicate = _appears_after_first_look()
    assert await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    assert store.flushes == 1


@pytest.mark.asyncio
async def test_the_agent_s_card_failing_to_save_is_not_reported_as_shown(monkeypatch):
    from kiro_crew.dashboard.change_cards import CardError

    state = _state(monkeypatch, _slot())
    store = _Store(save_fails=True)
    _raise_env(monkeypatch, store, refuse=CardError(409, "duplicate_card", "same card"))
    store.open_duplicate = _appears_after_first_look()
    assert not await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")


def _appears_after_first_look():
    """An ``open_duplicate`` that finds nothing, then the agent's card inserted meanwhile."""
    looks = []

    def _open(slot_key, kind, params):
        looks.append(1)
        return None if len(looks) == 1 else _card()

    return _open


@pytest.mark.asyncio
async def test_a_worker_turn_raises_no_card(monkeypatch):
    state = _state(monkeypatch, _slot(_turn_user_sent=False))
    proposed = _raise_env(monkeypatch, _Store())
    assert not await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")
    assert proposed == []


@pytest.mark.asyncio
async def test_a_server_with_no_card_raises_none(monkeypatch):
    state = _state(monkeypatch, _slot())
    proposed = _raise_env(monkeypatch, _Store(), slugs=("github",))
    assert not await raise_mod.raise_connect_card({"state": state}, "chat-1", "custom-abc")
    assert proposed == []


@pytest.mark.asyncio
async def test_a_refused_proposal_leaves_the_refusal_as_it_was(monkeypatch):
    from kiro_crew.dashboard.change_cards import CardError

    state = _state(monkeypatch, _slot())
    _raise_env(monkeypatch, _Store(), refuse=CardError(409, "too_many_cards", "full"))
    assert not await raise_mod.raise_connect_card({"state": state}, "chat-1", "slack")


def _vault_store(monkeypatch, tmp_path):
    vault = SecretVault(tmp_path)
    monkeypatch.setattr(crew_oauth, "TokenStore", lambda: TokenStore(vault))
    return TokenStore(vault)


def test_only_the_refused_grant_reads_as_needing_a_sign_in(monkeypatch, tmp_path):
    store = _vault_store(monkeypatch, tmp_path)
    store.replace("slack", Tokens("a", "r", 1.0, "chat:read"))
    assert store.revision("slack") == store.read("slack")[1]
    assert not raise_mod.grant_needs_auth("slack")
    assert raise_mod.note_dead_grant("slack", store.revision("slack"))
    assert raise_mod.grant_needs_auth("slack")
    store.replace("slack", Tokens("b", "r2", 2.0, "chat:read"))
    assert not raise_mod.grant_needs_auth("slack")


def test_a_late_refusal_of_a_superseded_grant_marks_nothing(monkeypatch, tmp_path):
    """The refused request carried revision A; the owner has stored B since."""
    store = _vault_store(monkeypatch, tmp_path)
    store.replace("slack", Tokens("a", "r", 1.0, "chat:read"))
    sent = store.revision("slack")
    store.replace("slack", Tokens("b", "r2", 2.0, "chat:read"))
    assert not raise_mod.note_dead_grant("slack", sent)
    assert raise_mod._dead == {}
    assert not raise_mod.grant_needs_auth("slack")


def test_no_stored_grant_is_never_marked(monkeypatch, tmp_path):
    _vault_store(monkeypatch, tmp_path)
    assert not raise_mod.note_dead_grant("slack", None)
    assert not raise_mod.note_dead_grant("slack", "rev-gone")
    assert raise_mod._dead == {}
    assert not raise_mod.grant_needs_auth("slack")


def test_a_refused_grant_still_reads_refused_after_a_gateway_restart(monkeypatch, tmp_path):
    store = _vault_store(monkeypatch, tmp_path)
    monkeypatch.setattr(raise_mod, "_dead", {})
    store.replace("slack", Tokens("a", "r", 1.0, "chat:read"))
    store.replace("gmail", Tokens("a", "r", 1.0, "mail"))
    changes: list[str] = []
    for slug in ("slack", "gmail"):
        revision = store.revision(slug)
        assert raise_mod.note_dead_grant(slug, revision, lambda: changes.append("mark"))
    monkeypatch.setattr(raise_mod, "_dead", {})  # a new gateway process
    assert raise_mod.grant_needs_auth("slack") and raise_mod.grant_needs_auth("gmail")
    # A repeated refusal after the restart changes nothing on the row.
    assert raise_mod.note_dead_grant("gmail", store.revision("gmail"), changes.clear)
    assert changes == ["mark", "mark"]
    # A fresh sign-in ends it, and its settled mark leaves the file.
    store.replace("slack", Tokens("b", "r2", 2.0, "chat:read"))
    assert not raise_mod.grant_needs_auth("slack")
    raise_mod._forget_dead_grant("slack", lambda: changes.append("settle"))
    assert changes[-1] == "settle"
    assert raise_mod._saved_marks("slack") == set()
    assert raise_mod._saved_marks("gmail") == {store.revision("gmail")}


def test_a_home_that_takes_no_write_keeps_the_mark_for_the_process(monkeypatch, tmp_path):
    store = _vault_store(monkeypatch, tmp_path)
    monkeypatch.setattr(raise_mod, "_dead", {})
    blocked = tmp_path / "file"
    blocked.write_text("", encoding="utf-8")
    monkeypatch.setattr(raise_mod, "_marks_dir", lambda: blocked / "marks")
    store.replace("slack", Tokens("a", "r", 1.0, "chat:read"))
    revision, changes = store.revision("slack"), []
    assert raise_mod.note_dead_grant("slack", revision, lambda: changes.append(1))
    assert raise_mod.grant_needs_auth("slack") and not raise_mod._saved_marks("slack")
    # Once the disk takes a write again, the next refusal saves it, with no new refresh.
    blocked.unlink()
    assert raise_mod.note_dead_grant("slack", revision, lambda: changes.append(1))
    assert raise_mod._saved_marks("slack") == {revision} and changes == [1]


def test_cleanup_keeps_a_newer_mark_another_gateway_saves_meanwhile(monkeypatch, tmp_path):
    store = _vault_store(monkeypatch, tmp_path)
    monkeypatch.setattr(raise_mod, "_dead", {"slack": "rev-old"})
    raise_mod._save_mark("slack", "rev-old")
    store.replace("slack", Tokens("b", "r2", 2.0, "chat:read"))
    new = store.revision("slack")

    def _revision(_slug):
        # Between this gateway's read of the old mark and its removal.
        raise_mod._save_mark("slack", new)
        return new

    with monkeypatch.context() as patch:
        patch.setattr(raise_mod, "grant_revision", _revision)
        raise_mod._forget_dead_grant("slack", lambda: None)
    assert raise_mod._saved_marks("slack") == {new} and raise_mod.grant_needs_auth("slack")


def test_a_mark_another_gateway_saved_is_read_beside_this_ones_own(monkeypatch, tmp_path):
    store = _vault_store(monkeypatch, tmp_path)
    store.replace("slack", Tokens("b", "r2", 2.0, "chat:read"))
    monkeypatch.setattr(raise_mod, "_dead", {"slack": "rev-this-gateway-marked-earlier"})
    assert not raise_mod.grant_needs_auth("slack")
    raise_mod._save_mark("slack", store.revision("slack"))
    assert raise_mod.grant_needs_auth("slack")


@pytest.fixture
def pushed(monkeypatch):
    """The refresh kinds the gateway pushed to open dashboards."""
    from kiro_crew import crewmate_harness_notice

    kinds: list[str] = []
    state = types.SimpleNamespace(push_refresh=kinds.append)
    monkeypatch.setattr(crewmate_harness_notice, "_STATE", state)
    monkeypatch.setattr(raise_mod, "_dead", {})
    return kinds


@pytest.mark.asyncio
async def test_a_refusal_refreshes_the_row_once_per_grant(monkeypatch, tmp_path, pushed):
    store = _vault_store(monkeypatch, tmp_path)
    assert not await raise_mod.mark_dead_grant("slack", None)
    assert pushed == []
    store.replace("slack", Tokens("a", "r", 1.0, "chat:read"))
    revision = store.revision("slack")
    assert await raise_mod.mark_dead_grant("slack", revision)
    assert await raise_mod.mark_dead_grant("slack", revision)
    assert pushed == ["mcp_servers"]
    # The renewal dropped the pair it could not renew: the row lost its grant.
    store.delete("slack")
    assert not await raise_mod.mark_dead_grant("slack", revision)
    assert pushed == ["mcp_servers"] * 2


@pytest.mark.asyncio
async def test_the_mark_lock_is_never_taken_on_the_event_loop(monkeypatch, tmp_path, pushed):
    takers: list[int] = []

    class _Lock:
        def __enter__(self):
            takers.append(threading.get_ident())

        def __exit__(self, *_exc):
            return None

    store = _vault_store(monkeypatch, tmp_path)
    store.replace("slack", Tokens("a", "r", 1.0, "chat:read"))
    monkeypatch.setattr(raise_mod, "_dead_lock", _Lock())
    assert await raise_mod.mark_dead_grant("slack", store.revision("slack"))
    store.delete("slack")
    await raise_mod.settle_dead_grant("slack")
    assert pushed == ["mcp_servers"] * 2
    assert takers and threading.get_ident() not in takers


@pytest.mark.asyncio
async def test_simultaneous_refusals_of_one_grant_refresh_once(monkeypatch, tmp_path, pushed):
    store = _vault_store(monkeypatch, tmp_path)
    store.replace("slack", Tokens("a", "r", 1.0, "chat:read"))
    revision = store.revision("slack")
    assert all(
        await asyncio.gather(*(raise_mod.mark_dead_grant("slack", revision) for _ in range(8)))
    )
    assert pushed == ["mcp_servers"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["mark", "settle"])
async def test_a_cancelled_caller_still_refreshes_the_row(monkeypatch, pushed, change):
    loop = asyncio.get_running_loop()
    reading, release = asyncio.Event(), threading.Event()

    def revision(_slug):
        loop.call_soon_threadsafe(reading.set)
        assert release.wait(10)
        return "rev-1" if change == "mark" else "rev-2"

    monkeypatch.setattr(raise_mod, "grant_revision", revision)
    if change == "mark":
        task = asyncio.create_task(raise_mod.mark_dead_grant("slack", "rev-1"))
    else:
        raise_mod._dead["slack"] = "rev-1"
        task = asyncio.create_task(raise_mod.settle_dead_grant("slack"))
    try:
        await await_until(reading)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert pushed == []
    finally:
        release.set()
    await async_wait_until(lambda: pushed == ["mcp_servers"])


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["renewal", "disconnect", "shared-disconnect", "sign-in"])
async def test_ending_a_refusal_refreshes_the_row(monkeypatch, tmp_path, pushed, end):
    store = _vault_store(monkeypatch, tmp_path)
    store.replace("github", Tokens("a", "r", None, ""))
    revision = crew_oauth.ensure_grant_id("github", store)[1]

    async def _post(_slug, _data):
        return {"access_token": "a2", "refresh_token": "r2", "expires_in": 3600}

    async def _revoke(_slug, _tokens):
        return True

    client = types.SimpleNamespace(client_id="id", client_secret="sec")
    monkeypatch.setattr(crew_oauth, "_post_token", _post)
    monkeypatch.setattr(crew_oauth, "_client", lambda _slug: client)
    monkeypatch.setattr(crew_oauth, "_revoke", _revoke)
    monkeypatch.setattr(crew_oauth, "_shares_upstream_grant", lambda *_a: end[0] == "s")

    async def _end(refused):
        if end == "renewal":
            await crew_oauth.usable_grant("github", refused=refused, store=store)
        elif end == "sign-in":
            sign_in = crew_oauth.SignIn("github")
            sign_in._client = client
            sign_in._redirect = "http://127.0.0.1:1/callback"
            sign_in._done.set_result("code")
            await sign_in.finish(store)
        else:
            await crew_oauth.disconnect("github", store)

    assert await raise_mod.mark_dead_grant("github", revision)
    pushed.clear()
    await _end(revision)
    assert not raise_mod.grant_needs_auth("github")
    assert pushed == ["mcp_servers"]
    # Nothing was refused this time, so nothing on the row changes.
    store.replace("github", Tokens("b", "r", None, ""))
    await _end(crew_oauth.ensure_grant_id("github", store)[1])
    assert pushed == ["mcp_servers"]


@pytest.mark.asyncio
async def test_the_card_reads_a_refused_grant_as_needing_a_sign_in(monkeypatch, tmp_path):
    import kiro_crew.connections.status as status
    from kiro_crew.dashboard import change_cards as cards

    store = _vault_store(monkeypatch, tmp_path)
    store.replace("slack", Tokens("a", "r", 1.0, "chat:read"))

    async def _statuses():
        return [{"slug": "slack", "grantPresent": True}]

    monkeypatch.setattr(status, "collect_connection_statuses", _statuses)
    monkeypatch.setattr(cards, "_connection_grant_fingerprint", lambda slug: "rev")
    read = lambda: cards.read_state(  # noqa: E731
        catalog.KIND_CONNECTION_CONNECT, {"slug": "slack"}, [], state=None, app=None
    )
    assert (await read())["needs_auth"] is False
    raise_mod.note_dead_grant("slack", store.revision("slack"))
    dead = await read()
    assert dead["needs_auth"] is True
    # A Reconnect card waiting across a gateway restart, which forgets the mark,
    # is no conflict at Apply: only the grant itself is compared.
    raise_mod._dead.clear()
    assert cards.canonical(
        cards.comparable_state(catalog.KIND_CONNECTION_CONNECT, await read())
    ) == cards.canonical(cards.comparable_state(catalog.KIND_CONNECTION_CONNECT, dead))
    # A sign-in made in Settings while the card waits is a conflict at Apply, even
    # though the card's other fields (granted, the native fingerprint) read the same.
    store.replace("slack", Tokens("b", "r2", 2.0, "chat:read"))
    assert cards.canonical(
        cards.comparable_state(catalog.KIND_CONNECTION_CONNECT, await read())
    ) != cards.canonical(cards.comparable_state(catalog.KIND_CONNECTION_CONNECT, dead))


def test_a_card_saved_before_crew_grant_existed_still_matches():
    from kiro_crew.dashboard import change_cards as cards

    kind = catalog.KIND_CONNECTION_CONNECT
    saved = {"known": True, "granted": False, "grant": None}
    now = {**saved, "needs_auth": False, "crew_grant": None}
    same = cards.canonical(cards.comparable_state(kind, saved))
    assert cards.canonical(cards.comparable_state(kind, now)) == same
    # A Crew-held grant stored since is still a change.
    signed_in = {**now, "crew_grant": "rev-1"}
    assert cards.canonical(cards.comparable_state(kind, signed_in)) != same


def test_a_dead_grant_reads_as_a_reconnect_and_a_live_one_as_no_change():
    params = catalog.validate_params(catalog.KIND_CONNECTION_CONNECT, {"slug": "slack"})
    dead = {"known": True, "granted": True, "needs_auth": True, "grant": None}
    out = catalog.build_preview(catalog.KIND_CONNECTION_CONNECT, params, dead, {})
    assert out["title"] == "Reconnect slack"
    assert out["changes"][0]["before"] == "sign-in no longer works"
    live = {"known": True, "granted": True, "needs_auth": False, "grant": None}
    with pytest.raises(catalog.CardCatalogError) as refused:
        catalog.build_preview(catalog.KIND_CONNECTION_CONNECT, params, live, {})
    assert refused.value.code == "no_change"
    absent = {"known": True, "granted": False, "needs_auth": False, "grant": None}
    assert (
        catalog.build_preview(catalog.KIND_CONNECTION_CONNECT, params, absent, {})["title"]
        == "Connect slack"
    )


def test_a_batch_carrying_a_tool_call_counts_as_one():
    from kiro_crew.connections.crew_oauth_proxy import _calls_tool

    assert _calls_tool([{"method": "notifications/x"}, {"method": "tools/call"}])
    assert not _calls_tool([{"method": "tools/list"}, {"id": 1, "result": {}}])
    assert not _calls_tool({"method": "initialize"})


async def _proxy_refusal(
    monkeypatch,
    method,
    *,
    card=True,
    upstream_401=False,
    slug="slack",
    stored=None,
    retry_needs_auth=False,
    retry_rejected=False,
):
    """Drive one proxied *method* to its ``needs_auth`` refusal.

    *stored*, when given, is the real refused mark's vault: ``{"rev": ...}``, the
    revision the vendor's answer may change while the request is in flight.
    *retry_needs_auth* makes the forced retry read the grant stored since and fail
    to renew it, as a fresh grant with no refresh token does; *retry_rejected* has
    the provider's token endpoint reject that grant's refresh token instead.
    """
    import kiro_crew.dashboard.origin as origin
    import kiro_crew.http_proxy as http_proxy
    import kiro_crew.mcp_gateway.socketsec as socketsec
    from kiro_crew.connections import crew_oauth_proxy

    monkeypatch.setattr(origin, "request_is_unix_socket", lambda request: True)
    monkeypatch.setattr(socketsec, "get_peer_pid", lambda sock: os.getpid())
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: True)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda slug: True)
    monkeypatch.setattr(http_proxy, "resolve_proxy", lambda url: None)
    # The approval gate has its own tests; here every call is taken as approved.
    monkeypatch.setattr(crew_oauth_proxy, "gate_calls", lambda bridge, msg: (False, []))

    async def _token(slug, *, force=False, refused=None, store=None):
        force = force or refused is not None
        if force and retry_needs_auth:
            exc = CrewOAuthError("needs_auth")
            exc.revision = stored["rev"]
            exc.rejected = retry_rejected
            raise exc
        if upstream_401:
            return "tok", "rev-A"
        exc = CrewOAuthError("needs_auth")
        exc.revision = "rev-A"
        raise exc

    monkeypatch.setattr(crew_oauth, "access_grant", _token)
    marked = []
    real_mark = raise_mod.note_dead_grant

    def _mark(slug, revision, changed):
        marked.append((slug, revision))
        return True if stored is None else real_mark(slug, revision, changed)

    monkeypatch.setattr(raise_mod, "note_dead_grant", _mark)
    if stored is not None:
        monkeypatch.setattr(raise_mod, "grant_revision", lambda slug: stored["rev"])
    raised = []

    async def _raise(app, session_key, slug, *, dead=True):
        raised.append((session_key, slug, dead))
        return card

    monkeypatch.setattr(raise_mod, "raise_connect_card", _raise)

    async def _vendor(request):
        if stored is not None and "B" in stored:
            # The owner stores a fresh sign-in while revision A is being refused.
            stored["rev"] = stored["B"]
        return web.Response(status=401)

    vendor = web.Application()
    vendor.router.add_post("/mcp", _vendor)

    @web.middleware
    async def _auth(request, handler):
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    app.router.add_post(crew_oauth_proxy.PROXY_PATH, crew_oauth_proxy.handle)
    async with TestServer(vendor) as vendor_server, TestClient(TestServer(app)) as client:
        monkeypatch.setattr(crew_oauth_proxy, "_bridges", {})
        crew_oauth_proxy.register_bridge(
            version="v1",
            token="tok",
            session_key="chat-1",
            server="slack",
            slug=slug,
            mcp_url=str(vendor_server.make_url("/mcp")),
        )
        resp = await client.post(
            crew_oauth_proxy.PROXY_PATH,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {"name": "x"}},
            headers={
                crew_oauth_proxy.BRIDGE_HEADER: "v1",
                crew_oauth_proxy.BRIDGE_TOKEN_HEADER: "tok",
            },
        )
        assert resp.status == 409
        assert resp.headers[crew_oauth_proxy.REFUSAL_HEADER] == "needs_auth"
        return (await resp.json())["error"], raised, marked


@pytest.mark.asyncio
async def test_a_refused_tool_call_tells_the_agent_a_card_is_shown(monkeypatch):
    error, raised, marked = await _proxy_refusal(monkeypatch, "tools/call")
    assert marked == [("slack", "rev-A")]
    assert raised == [("chat-1", "slack", True)]
    assert error == (
        "not connected: reconnect it on the Connections page. " + raise_mod.CARD_SHOWN_LINE
    )


@pytest.mark.asyncio
async def test_a_provider_refusing_the_stored_sign_in_raises_the_card_too(monkeypatch):
    error, raised, marked = await _proxy_refusal(monkeypatch, "tools/call", upstream_401=True)
    assert marked == [("slack", "rev-A")] and raised == [("chat-1", "slack", True)]
    assert error.startswith("the provider refused the stored sign-in: reconnect it")
    assert error.endswith(raise_mod.CARD_SHOWN_LINE)


@pytest.mark.asyncio
async def test_a_refusal_marks_the_revision_it_sent_not_the_one_stored_since(monkeypatch):
    """Revision A is refused while the owner stores B: only A may read as refused."""
    stored = {"rev": "rev-A", "B": "rev-B"}
    _, raised, marked = await _proxy_refusal(
        monkeypatch, "tools/call", upstream_401=True, stored=stored
    )
    assert stored["rev"] == "rev-B"
    assert marked == [("slack", "rev-A")]
    assert raise_mod._dead == {} and not raise_mod.grant_needs_auth("slack")
    assert raised == [("chat-1", "slack", False)]


@pytest.mark.asyncio
async def test_a_failed_retry_on_a_grant_stored_since_marks_only_the_refused_one(monkeypatch):
    """A gets the 401; the forced retry reads B (stored since) and cannot renew it."""
    stored = {"rev": "rev-A", "B": "rev-B"}
    await _proxy_refusal(
        monkeypatch, "tools/call", upstream_401=True, stored=stored, retry_needs_auth=True
    )
    assert stored["rev"] == "rev-B"
    assert raise_mod._dead == {} and not raise_mod.grant_needs_auth("slack")


@pytest.mark.asyncio
async def test_a_retry_whose_refresh_the_provider_rejected_marks_the_grant_stored_since(
    monkeypatch,
):
    """A gets the 401; the forced retry reads B and the token endpoint rejects B's refresh."""
    stored = {"rev": "rev-A", "B": "rev-B"}
    _, _, marked = await _proxy_refusal(
        monkeypatch,
        "tools/call",
        upstream_401=True,
        stored=stored,
        retry_needs_auth=True,
        retry_rejected=True,
    )
    assert marked == [("slack", "rev-B")]
    assert raise_mod.grant_needs_auth("slack")


@pytest.mark.asyncio
async def test_a_refusal_of_the_still_stored_revision_marks_it(monkeypatch):
    stored = {"rev": "rev-A"}
    await _proxy_refusal(monkeypatch, "tools/call", upstream_401=True, stored=stored)
    assert raise_mod.grant_needs_auth("slack")


@pytest.mark.asyncio
async def test_an_owner_server_names_sign_in_until_its_grant_is_refused(monkeypatch):
    key = crew_oauth.custom_key("srv", "https://mcp.acme.example/mcp")
    error, _, _ = await _proxy_refusal(
        monkeypatch, "tools/list", upstream_401=True, slug=key, stored={"rev": "rev-A"}
    )
    assert error == "the provider refused the stored sign-in: sign in again on the MCP Servers page"
    error, _, _ = await _proxy_refusal(monkeypatch, "tools/list", slug=key, stored={"rev": None})
    assert error == "not connected: sign in on the MCP Servers page"


def test_an_owner_server_refusal_names_the_rows_sign_in_again():
    """An owner-added server's row offers Sign in again, not a Connections card."""
    from kiro_crew.connections import crew_oauth, crew_oauth_proxy

    key = crew_oauth.custom_key("srv", "https://mcp.acme.example/mcp")
    assert crew_oauth_proxy._renew_step(key, True) == "sign in again on the MCP Servers page"
    assert crew_oauth_proxy._renew_step(key, False) == "sign in on the MCP Servers page"
    assert crew_oauth_proxy._renew_step("slack", True) == "reconnect it on the Connections page"


PICK = "in Settings > Agent Harness pick whichever of these it lets you use: "


def _offered(monkeypatch, *names):
    from kiro_crew.agent_sdk import backends

    monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset(names))


@pytest.mark.parametrize("cards", [True, False])
def test_where_ordinary_chats_use_another_harness_the_text_picks_one_that_has_the_button(
    monkeypatch, cards
):
    """Both pages read custody for the ordinary chat harness, so Kiro CLI shows no button."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.connections import crew_oauth_proxy

    cfg = types.SimpleNamespace(
        connections_ui=cards, agent=types.SimpleNamespace(acp_backend="kiro")
    )
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    _offered(monkeypatch, "kiro", "kas")
    first = PICK + "Kiro Agent, then "
    key = crew_oauth.custom_key("srv", "https://mcp.acme.example/mcp")
    again = first + "sign in again on the MCP Servers page"
    assert crew_oauth_proxy._renew_step(key, True) == again
    card = first + "reconnect it on the Connections page" if cards else again
    assert crew_oauth_proxy._renew_step("slack", True) == card
    cfg.agent.acp_backend = "kas"
    assert not crew_oauth_proxy._renew_step(key, True).startswith(first)


@pytest.mark.parametrize(
    ("offered", "step"),
    [
        (("kiro", "kas", "claude"), PICK + "Kiro Agent, Claude Code"),
        (("kiro", "opencode", "codex"), PICK + "OpenAI Codex"),
        (("kiro",), "ask an administrator to allow a harness that Kiro Crew's sign-in serves"),
    ],
)
def test_the_text_names_only_harnesses_this_deployment_offers(monkeypatch, offered, step):
    from kiro_crew.connections import crew_oauth_proxy

    _offered(monkeypatch, *offered)
    assert crew_oauth_proxy._harness_step() == step


def test_with_the_cards_off_a_card_refusal_names_its_row(monkeypatch):
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.connections import crew_oauth_proxy

    cfg = types.SimpleNamespace(
        connections_ui=False, agent=types.SimpleNamespace(acp_backend="kas")
    )
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    assert crew_oauth_proxy._renew_step("slack", True) == "sign in again on the MCP Servers page"
    # With no grant to renew neither page has a button until the cards are on.
    for key, page in (("slack", "Connections"), (crew_oauth.custom_key("srv", "u"), "MCP Servers")):
        step = crew_oauth_proxy._renew_step(key, False)
        assert step.startswith("turn connections_ui on in Kiro Crew's config, then ")
        assert step.endswith(f"on the {page} page")


@pytest.mark.asyncio
async def test_no_card_shown_keeps_the_refusal_text(monkeypatch):
    error, raised, _ = await _proxy_refusal(monkeypatch, "tools/call", card=False)
    assert raised and error == "not connected: reconnect it on the Connections page"


@pytest.mark.asyncio
async def test_a_refused_tool_list_raises_no_card(monkeypatch):
    error, raised, marked = await _proxy_refusal(monkeypatch, "tools/list")
    assert marked == [("slack", "rev-A")] and raised == []
    assert error == "not connected: reconnect it on the Connections page"
