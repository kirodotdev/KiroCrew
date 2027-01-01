"""A spawned sub-agent's deny-rule hit under Normal or Trust: the chat's override card.

The card is a coordinator approval (``child_deny_override``). Only the owner's
override click on its decide route allows it; a plain approve, a sweep or any other
answer settles nothing. Under Trust a yes covers the rule's kind for the chat's session;
a rule held for a person asks on every call. The rule is a decision entry under
``docs/decisions/``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_coordinator_decide_shared_decisions import BOB, _as

from kiro_crew.dashboard import (
    answering_mode,
    chat_yolo,
    child_deny_override,
    session_approvals,
)
from kiro_crew.dashboard.handlers import api_approval_resolve
from kiro_crew.dashboard.interaction_coordinator import ApprovalCoordinator
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.testing.wait import async_wait_until

SLOT = "selected"
_CARD = {
    "deny_override_rule": "local-destructive-chmod-777",
    "deny_override_reason": "denied",
    # The rule's scope stop (``deny_scope``): Trust, the default, below YOLO.
    "deny_override_stop": "trust",
}


def _set_preview(monkeypatch, on: bool) -> None:
    """The Shared Crew preview, the only place a teammate exists."""
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: on)


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.owner_id = ""
    st.get_or_create_slot(SLOT, origin=SlotOrigin.USER)
    return st


async def _card(state, approval_id: str, card: dict) -> tuple[asyncio.Task, str]:
    task = asyncio.get_running_loop().create_task(
        state.request_approval(approval_id, "subagent", "chmod", slot=SLOT, deny_override=card)
    )
    await async_wait_until(
        lambda: approval_id in state._pending_approvals,
        describe=lambda: f"approval {approval_id!r} never registered",
    )
    return task, state._pending_approvals[approval_id]["instance"]


@pytest.mark.asyncio
async def test_a_plain_approve_never_allows_an_override_card(state):
    """``resolve_state`` (every sweep, Slack button and pinned card goes through it)
    leaves the card open; a rejection still settles it."""
    card = dict(_CARD)
    task, _ = await _card(state, "a1", card)
    assert state._pending_approvals["a1"]["deny_override_rule"] == _CARD["deny_override_rule"]
    assert state.resolve_state_approval("a1", True) is False
    assert not task.done()
    assert ApprovalCoordinator.resolve_state_override(state, "a1", "approved") is False
    assert state.resolve_state_approval("a1", False) is True
    assert await asyncio.wait_for(task, 30) is False
    assert card.get("scope") == ""


@pytest.mark.asyncio
async def test_the_cards_display_fields_are_redacted_on_the_record(state):
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    card = dict(_CARD, deny_override_command=f"chmod 777 ./x # {secret}")
    task, _ = await _card(state, "a1", card)
    assert secret not in state._pending_approvals["a1"]["deny_override_command"]
    state.resolve_state_approval("a1", False)
    assert await asyncio.wait_for(task, 30) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "scope"), [("deny_override_once", "once"), ("deny_override_session", "session")]
)
async def test_the_override_allow_carries_its_scope(state, action, scope):
    card = dict(_CARD)
    task, _ = await _card(state, "a1", card)
    assert ApprovalCoordinator.resolve_state_override(state, "a1", action) is True
    assert await asyncio.wait_for(task, 30) is True
    assert card["scope"] == scope


@pytest.mark.asyncio
async def test_an_override_action_never_answers_a_plain_card(state):
    task = asyncio.get_running_loop().create_task(
        state.request_approval("a1", "subagent", "chmod", slot=SLOT)
    )
    await async_wait_until(lambda: "a1" in state._pending_approvals, describe=lambda: "no card")
    assert ApprovalCoordinator.resolve_state_override(state, "a1", "deny_override_once") is False
    state.resolve_state_approval("a1", False)
    assert await asyncio.wait_for(task, 30) is False


def _client(state) -> TestClient:
    app = web.Application(middlewares=[_as(BOB)])
    app["state"] = state
    app.router.add_post("/api/approvals/{id}/{action}", api_approval_resolve)
    return TestClient(TestServer(app))


def _url(action: str, instance: str) -> str:
    return f"/api/approvals/a1/{action}?origin=coordinator&slot={SLOT}&instance={instance}"


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [True, False])
async def test_the_decide_route_takes_the_override_from_the_owner_only(state, monkeypatch, owner):
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
        lambda _request: owner,
    )
    card = dict(_CARD)
    task, instance = await _card(state, "a1", card)
    async with _client(state) as client:
        plain = await client.post(_url("approve", instance))
        assert plain.status == 409
        assert (await plain.json())["code"] == "deny_override_card_answer"
        resp = await client.post(_url("deny_override_once", instance))
        if not owner:
            assert resp.status == 403
            assert (await resp.json())["code"] == "deny_override_owner_only"
            assert not task.done()
            state.resolve_state_approval("a1", False)
            assert await asyncio.wait_for(task, 30) is False
            return
        assert resp.status == 200
    assert await asyncio.wait_for(task, 30) is True
    assert card["scope"] == "once"


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["teammate", "pane"])
async def test_a_teammate_or_a_relayed_pane_cannot_allow_an_override(state, monkeypatch, caller):
    """A Shared Crew teammate passes the owner gate but is not the machine owner;
    a relayed pane's allow would outlive its one call."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
        lambda _request: caller == "pane",
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda _request: True,
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.instance_pane_marker.relayed_by_pane",
        lambda _request: caller == "pane",
    )
    task, instance = await _card(state, "a1", dict(_CARD))
    async with _client(state) as client:
        for action in ("deny_override_once", "deny_override_session"):
            resp = await client.post(_url(action, instance))
            assert resp.status == 403
            assert (await resp.json())["code"] == "deny_override_owner_only"
    assert not task.done()
    state.resolve_state_approval("a1", False)
    assert await asyncio.wait_for(task, 30) is False


@pytest.mark.asyncio
async def test_a_retried_override_click_replays_after_the_card_is_gone(state, monkeypatch):
    """The waiting request removed the record: a retry of the winning click is
    the route's own replay, never ``deny_override_not_offered``."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
        lambda _request: True,
    )
    task, instance = await _card(state, "a1", dict(_CARD))
    async with _client(state) as client:
        body = {"response_id": "r-1"}
        first = await client.post(_url("deny_override_once", instance), json=body)
        assert first.status == 200
        assert await asyncio.wait_for(task, 30) is True
        again = await client.post(_url("deny_override_once", instance), json=body)
        assert again.status == 200
        assert (await again.json()).get("replayed") is True


@pytest.mark.asyncio
async def test_the_decide_route_refuses_an_override_for_a_plain_card(state, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
        lambda _request: True,
    )
    task = asyncio.get_running_loop().create_task(
        state.request_approval("a1", "subagent", "chmod", slot=SLOT)
    )
    await async_wait_until(lambda: "a1" in state._pending_approvals, describe=lambda: "no card")
    instance = state._pending_approvals["a1"]["instance"]
    async with _client(state) as client:
        resp = await client.post(_url("deny_override_once", instance))
        assert resp.status == 409
        assert (await resp.json())["code"] == "deny_override_not_offered"
    state.resolve_state_approval("a1", False)
    assert await asyncio.wait_for(task, 30) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("others_wrote", "recorded", "saved"),
    [
        (False, "trust", "trust"),
        # A peer's or a cron's work reached the chat, or it was restored marked: with
        # no Shared Crew preview that is the owner's own crew.
        ("crew", "trust", "trust"),
        ("teammate", "trust", "trust"),
        ("teammate", "yolo", "yolo"),
        (False, "yolo", "yolo"),
        # The rule moved after the card was drawn: the stop saved now decides
        # (https://github.com/kirodotdev/KiroCrew/issues/55136, item 1).
        (False, "trust", "yolo"),
        (False, "yolo", "trust"),
        # A key shown redacted is read by its real rule (here at the YOLO stop).
        (False, "trust", "redacted"),
    ],
    ids=[
        "below",
        "owners-crew-wrote",
        "teammate-wrote",
        "teammate-wrote-at-yolo",
        "at-yolo",
        "raised",
        "lowered",
        "redacted",
    ],
)
async def test_turning_yolo_on_answers_an_override_card_yolo_would_have_passed(
    state, monkeypatch, others_wrote, recorded, saved
):
    """The decision on cards YOLO would not have drawn: turning YOLO on answers Allow once, by YOLO, a card
    a live YOLO would have drawn no card for, by its rule's stop as saved now; a
    chat a teammate may have written in keeps it open. (``apply_approval_mode`` runs on
    the chat handlers' globals, so its imports are local ones.)"""
    from kiro_crew.security import deny_scope

    redacted = saved == "redacted"
    saved = "trust" if redacted else saved
    looked_up: list[bool] = []

    def _stops(_key: str, shown: bool = False) -> str:
        looked_up.append(shown)
        return "yolo" if redacted else saved

    monkeypatch.setattr(deny_scope, "rule_stops_now", lambda: _stops)
    # YOLO is on the whole gateway in Settings, so a pick may re-arm it.
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
    from kiro_crew.dashboard import child_deny_override as cdo
    from kiro_crew.dashboard.chat_handlers import api_chat_mode

    monkeypatch.setattr(cdo, "deny_override_enabled", lambda: True)
    _set_preview(monkeypatch, others_wrote == "teammate")
    state.get_slot(SLOT)._others_wrote = bool(others_wrote)
    # A rule at the YOLO stop applies under YOLO too: its card stays open.
    card = dict(_CARD, deny_override_stop=recorded)
    if redacted:
        card["deny_override_key_redacted"] = "1"
    task, _ = await _card(state, "a1", card)
    app = web.Application(middlewares=[_as(BOB)])
    app["state"] = state
    app.router.add_post("/api/chat/mode", api_chat_mode)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/mode", json={"mode": "yolo", "slot": SLOT})
        assert resp.status == 200
    if redacted:
        assert looked_up == [True]
    if others_wrote == "teammate" or saved == "yolo" or redacted:
        assert not task.done()
        state.resolve_state_approval("a1", False)
        assert await asyncio.wait_for(task, 30) is False
        return
    assert await asyncio.wait_for(task, 30) is True
    assert (card["scope"], card["by"]) == ("once", "yolo")


@pytest.mark.asyncio
@pytest.mark.parametrize(("drawn_by", "answered"), [(0, True), (1, False)], ids=["trust", "yolo"])
async def test_turning_yolo_on_reads_a_card_by_the_rule_that_drew_it(
    state, tmp_path, monkeypatch, drawn_by, answered
):
    """Two custom rules that differ only by a redacted value show one key, one at
    Trust and one an organisation's policy holds at YOLO. Turning YOLO on answers the
    Trust rule's card Allow once, by YOLO, and leaves the YOLO rule's card waiting; the
    record never carries the exact key."""
    import json

    from kiro_crew.dashboard.chat_handlers import api_chat_mode
    from kiro_crew.security import deny_scope
    from kiro_crew.testing.synthetic_credentials import github_classic

    keys = [f"curl -H {github_classic(seed=seed)}" for seed in (1, 2)]
    rules = [{"id": "u1", "pattern": keys[0]}, {"id": "u2", "pattern": keys[1]}]
    (tmp_path / "denied_commands.json").write_text(
        json.dumps({"user_added": rules}), encoding="utf-8"
    )
    monkeypatch.setattr(
        deny_scope, "policy_min_stop", lambda rule: "yolo" if rule == "u2" else "normal"
    )
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
    monkeypatch.setattr(child_deny_override, "deny_override_enabled", lambda: True)
    ask = SimpleNamespace(
        request_id=7,
        event=SimpleNamespace(title="curl", tool_input='{"command": "curl https://example.com"}'),
    )
    ask.shown = ask.event
    task = asyncio.get_running_loop().create_task(
        child_deny_override._ask_owner(
            state, state.get_slot(SLOT), ask, keys[drawn_by], "denied", None, "trust"
        )
    )
    await async_wait_until(lambda: state._pending_approvals, describe=lambda: "no card")
    [(approval_id, record)] = state._pending_approvals.items()
    assert keys[drawn_by] not in json.dumps(record)
    future = state._approval_futures[approval_id]
    app = web.Application(middlewares=[_as(BOB)])
    app["state"] = state
    app.router.add_post("/api/chat/mode", api_chat_mode)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/mode", json={"mode": "yolo", "slot": SLOT})
        assert resp.status == 200
    assert future.done() is answered
    if not answered:
        state.resolve_state_approval(approval_id, False)
    assert await asyncio.wait_for(task, 30) == (("once", "yolo") if answered else ("", ""))


# -- the sub-agent's side: child_deny_override.spawned_child_override --------------


class _State:
    """The dashboard state the override reads: one chat, whether a live YOLO reaches it,
    and a scripted card answer."""

    def __init__(self, slot, answer: tuple[bool, str], yolo: bool = False) -> None:
        self.slot = slot
        self.answer = answer
        self.yolo = yolo
        self.cards: list[dict] = []

    def is_yolo_active(self):
        return self.yolo

    def yolo_reaches(self, _slot, **_kw):
        return True

    def get_slot(self, key):
        return self.slot if key == self.slot.key else None

    async def request_approval(self, approval_id, source, tool, **kwargs):
        card = kwargs["deny_override"]
        self.cards.append(dict(card, slot=kwargs["slot"], flagged=kwargs.get("safety_flagged")))
        approved, scope = self.answer
        card["scope"] = scope if approved else ""
        card["by"] = "person" if approved else ""
        return approved


def _setup(
    monkeypatch,
    answer: tuple[bool, str],
    *,
    others_wrote=False,
    waivers=(),
    mode="",
    key="rule-1",
):
    """The owner's chat on *mode* (``""``, ``trust`` or ``yolo``), its state and one ask
    refused on *key*."""
    slot = SimpleNamespace(
        key="chat-1",
        _others_wrote=others_wrote,
        _deny_waivers=set(waivers),
        _trust=mode == "trust",
        _session_approvals=set(),
    )
    fake = _State(slot, answer, yolo=mode == "yolo")
    monkeypatch.setattr("kiro_crew.slack.handler.get_dashboard_state", lambda: fake)
    monkeypatch.setattr(child_deny_override, "deny_override_enabled", lambda: True)
    monkeypatch.setattr(child_deny_override, "unlocked_deny_key", lambda tier, reason: key)
    ask = SimpleNamespace(
        request_id=7,
        event=SimpleNamespace(title="chmod", tool_input='{"command": "chmod 777 ./b"}'),
        deny_waived_by_person=False,
        deny_card_rejected=False,
        deny_answered_by=set(),
        deny_waiver_scope="once",
        deny_kinds=frozenset(),
        deny_commit=None,
        deny_limits=(),
    )
    ask.shown = ask.event
    return fake, slot, ask


async def _override(ask):
    return await child_deny_override.spawned_child_override(
        "dashboard:chat-1", ask, "deny-rules", "denied: rule-1"
    )


class _Watch:
    def __init__(self) -> None:
        self.events: list = []

    def opened(self, ask):
        self.events.append("opened")
        return "token"

    def closed(self, token, decision, by, cause):
        self.events.append(("closed", token, decision, by, cause))


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["once", "session"])
async def test_an_allowed_card_waives_the_rule_as_a_persons_answer(monkeypatch, scope):
    fake, slot, ask = _setup(monkeypatch, (True, scope))
    ask.event.kas_flagged = "Kiro flagged this: it opens a file."
    watch = _Watch()
    assert await child_deny_override.spawned_child_override(
        "dashboard:chat-1", ask, "deny-rules", "denied: rule-1", watch=watch
    ) == {"rule-1"}
    assert ask.deny_waived_by_person is True
    assert ask.deny_waiver_scope == scope
    assert fake.cards[0]["slot"] == "chat-1"
    assert fake.cards[0]["deny_override_rule"] == "rule-1"
    assert fake.cards[0]["deny_override_command"] == "chmod 777 ./b"
    # The card says that the engine flagged the call, as a background one does.
    assert fake.cards[0]["flagged"] == "1"
    # The wait is the run's approval prompt: flagged, and closed as a person's answer.
    assert watch.events == ["opened", ("closed", "token", "approved", "", "")]
    # Nothing is kept until the second judgement allowed the call.
    assert slot._deny_waivers == set()
    assert ask.deny_commit() is True
    assert slot._deny_waivers == ({"rule-1"} if scope == "session" else set())
    # In Normal the card's own actions say how long a yes lasts, and no kind is kept.
    assert "deny_override_session_only" not in fake.cards[0]
    assert "deny_override_once_only" not in fake.cards[0]
    assert slot._session_approvals == set()


_CHMOD_777 = "chmod 777.*"


@pytest.mark.asyncio
async def test_under_trust_a_yes_covers_the_rules_kind_for_the_chats_session(monkeypatch):
    """The card offers the session answer alone; the kind is kept once the second
    judgement allowed the call, and the next sub-agent call of it meets no card."""
    from kiro_crew.dashboard import deny_override

    fake, slot, ask = _setup(monkeypatch, (True, "session"), mode="trust", key=_CHMOD_777)
    assert await _override(ask) == {_CHMOD_777}
    assert fake.cards[0]["deny_override_session_only"] == "1"
    assert "deny_override_once_only" not in fake.cards[0]
    kind = session_approvals.deny_kind(_CHMOD_777)
    # Another rule of that kind in the same command passes on the same yes.
    assert ask.deny_kinds == {kind}
    assert slot._session_approvals == set()
    assert ask.deny_commit() is True
    assert slot._session_approvals == {kind}
    assert slot._deny_waivers == {_CHMOD_777}

    monkeypatch.setattr(deny_override, "deny_override_enabled", lambda: True)
    other = "local-destructive-chmod-etc"
    assert answering_mode.of_session(None, "dashboard:chat-1").passes(other) == "session"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "yolo"])
async def test_a_rule_held_for_a_person_asks_a_sub_agent_on_every_call(monkeypatch, mode):
    """Its card offers one call only under either mode, a stale client's session answer
    is kept for nothing, and no session override made in Normal reaches it."""
    from kiro_crew.dashboard import deny_override

    held = "rm -rf /.*"
    fake, slot, ask = _setup(
        monkeypatch, (True, "session"), mode=mode, key=held, waivers={held, "rule-1"}
    )
    ask.wire = SimpleNamespace(client=object())
    monkeypatch.setattr(deny_override, "call_may_override", lambda _event: True)
    monkeypatch.setattr(deny_override, "client_accepts_deny_waivers", lambda _client: True)
    monkeypatch.setattr(deny_override, "deny_override_enabled", lambda: True)
    monkeypatch.setattr(deny_override, "unlocked_deny_key", lambda tier, reason: held)
    info = SimpleNamespace(_deny_follows_chat_mode=True)
    carried = await child_deny_override.spawned_child_session_waivers("dashboard:chat-1", info, ask)
    assert carried == {"rule-1"}
    # A live YOLO, or a kind kept earlier, passes nothing for it.
    slot._session_approvals = {"deny:wipe"}
    assert answering_mode.of_session(None, "dashboard:chat-1").passes(held) == ""

    slot._deny_waivers, slot._session_approvals = set(), set()
    for _call in range(2):
        assert await _override(ask) == {held}
        assert ask.deny_waiver_scope == "once"
        assert ask.deny_commit() is True
    assert [card["deny_override_once_only"] for card in fake.cards] == ["1", "1"]
    assert not any("deny_override_session_only" in card for card in fake.cards)
    assert slot._deny_waivers == set()
    assert slot._session_approvals == set()


@pytest.mark.asyncio
async def test_the_spawns_own_state_reaches_the_chat_with_no_slack_transport(monkeypatch):
    """``slack.handler`` holds no state on a gateway with no Slack: the state the
    spawn ran under (``SPAWN_DASHBOARD_STATE``) is the one read, for the card and
    for the YOLO pass alike."""
    from kiro_crew.dashboard import deny_override

    fake, _slot, ask = _setup(monkeypatch, (True, "once"))
    monkeypatch.setattr("kiro_crew.slack.handler.get_dashboard_state", lambda: None)
    assert await _override(ask) == frozenset()
    assert await child_deny_override.spawned_child_override(
        "dashboard:chat-1", ask, "deny-rules", "denied: rule-1", state=fake
    ) == {"rule-1"}
    assert ask.deny_commit() is True
    fake.yolo = True
    monkeypatch.setattr(deny_override, "deny_override_enabled", lambda: True)
    assert answering_mode.of_session(None, "dashboard:chat-1").passes("rule-1") == ""
    assert answering_mode.of_session(fake, "dashboard:chat-1").passes("rule-1") == "yolo"


@pytest.mark.asyncio
async def test_a_rejected_card_keeps_the_refusal(monkeypatch):
    fake, slot, ask = _setup(monkeypatch, (False, ""))
    watch = _Watch()
    assert (
        await child_deny_override.spawned_child_override(
            "dashboard:chat-1", ask, "deny-rules", "denied: rule-1", watch=watch
        )
        == frozenset()
    )
    assert ask.deny_waived_by_person is False
    assert ask.deny_card_rejected is True
    assert ask.deny_commit is None
    assert len(fake.cards) == 1
    assert watch.events == ["opened", ("closed", "token", "rejected", "", "")]


@pytest.mark.asyncio
async def test_a_rejected_child_card_steers_card_rejected_notice(monkeypatch):
    from kiro_crew.constants import DENY_CAUSE_POLICY
    from kiro_crew.tool_permission import AcpWire, Notice

    _fake, _slot, ask = _setup(monkeypatch, (False, ""))
    assert (
        await child_deny_override.spawned_child_override(
            "dashboard:chat-1", ask, "deny-rules", "denied: rule-1"
        )
        == frozenset()
    )
    assert ask.deny_card_rejected is True

    steered: list[str] = []
    rejected: list[str] = []

    class _Client:
        supports_refusal_steer = True

        async def steer(self, notice: str, **_kwargs) -> bool:
            steered.append(notice)
            return True

        async def reject_tool(self, request_id: str) -> None:
            rejected.append(request_id)

    wire = AcpWire(_Client())
    await wire.refuse(
        ask, Notice(DENY_CAUSE_POLICY, "denied: rule-1", card_rejected=ask.deny_card_rejected)
    )
    assert rejected == [ask.request_id]
    assert len(steered) == 1
    assert "An override card was shown for this rule and was rejected." in steered[0]
    assert "NOT a user action" not in steered[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("follows", [True, False])
async def test_the_chats_session_overrides_reach_the_childs_first_judgement(monkeypatch, follows):
    """Waived from the first judgement on, as the chat's own calls are, so a hit
    is always on a new rule and gets its card."""
    from kiro_crew.dashboard import deny_override

    _fake, _slot, ask = _setup(monkeypatch, (False, ""), waivers={"rule-1", "rule-2"})
    ask.wire = SimpleNamespace(client=object())
    monkeypatch.setattr(deny_override, "call_may_override", lambda _event: True)
    monkeypatch.setattr(deny_override, "client_accepts_deny_waivers", lambda _client: True)
    info = SimpleNamespace(_deny_follows_chat_mode=follows)
    got = await child_deny_override.spawned_child_session_waivers("dashboard:chat-1", info, ask)
    assert got == ({"rule-1", "rule-2"} if follows else frozenset())


@pytest.mark.asyncio
@pytest.mark.parametrize("teammate", [True, False], ids=["teammate", "owners_crew"])
async def test_only_a_chat_a_teammate_may_have_written_in_shows_no_card(monkeypatch, teammate):
    """Other work reached the chat: under the Shared Crew preview a teammate may stand
    behind it; with no preview it is the owner's own crew."""
    _set_preview(monkeypatch, teammate)
    fake, _slot, ask = _setup(monkeypatch, (True, "once"), others_wrote=True)
    assert await _override(ask) == (frozenset() if teammate else {"rule-1"})
    assert len(fake.cards) == (0 if teammate else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("teammate", [True, False], ids=["teammate", "owners_crew"])
async def test_a_teammate_reaching_the_chat_before_the_allow_grants_nothing(monkeypatch, teammate):
    """Read again when the second judgement has allowed the call."""
    _set_preview(monkeypatch, teammate)
    _fake, slot, ask = _setup(monkeypatch, (True, "session"))
    assert await _override(ask) == {"rule-1"}
    slot._others_wrote = True
    assert ask.deny_commit() is not teammate
    assert slot._deny_waivers == (set() if teammate else {"rule-1"})


@pytest.mark.asyncio
async def test_a_steer_from_another_caller_while_the_card_shows_grants_nothing(monkeypatch):
    """The steer route ends the run's following; the pass's commit reads it again."""
    from kiro_crew.dashboard import deny_override

    _fake, slot, ask = _setup(monkeypatch, (True, "session"))
    ask.wire = SimpleNamespace(client=object())
    monkeypatch.setattr(deny_override, "call_may_override", lambda _event: True)
    monkeypatch.setattr(deny_override, "client_accepts_deny_waivers", lambda _client: True)
    monkeypatch.setattr(deny_override, "unlocked_deny_key", lambda tier, reason: "rule-1")
    info = SimpleNamespace(_deny_follows_chat_mode=True)
    refusal = SimpleNamespace(meta={"rule_id": "deny-rules"}, reason="denied: rule-1")
    keys = await deny_override.spawned_child_deny_pass("dashboard:chat-1", info, ask, refusal)
    assert keys == {"rule-1"}
    info._deny_follows_chat_mode = False
    assert ask.deny_commit() is False
    assert slot._deny_waivers == set()


class _Runs:
    def __init__(self, info) -> None:
        self._agents = {"r1": info}
        self.steered: list = []

    def get(self, agent_id):
        """The manager's live-run lookup, which a steer reads before noting a teammate."""
        return self._agents.get(agent_id)

    async def steer_run(self, agent_id, message):
        self.steered.append((agent_id, self._agents[agent_id]._deny_follows_chat_mode))
        return True, "steered"


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [True, False])
async def test_a_steer_from_anyone_but_the_owner_ends_the_runs_following(monkeypatch, owner):
    """A Shared Crew teammate's steer may direct what the run does next, so the
    chat's session overrides and cards stop reaching it; the owner's keeps them."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
        lambda _request: owner,
    )
    runs = _Runs(SimpleNamespace(_deny_follows_chat_mode=True, done=False))
    app = web.Application(middlewares=[_as(BOB)])
    app["state"] = SimpleNamespace(subagents=runs)
    app.router.add_post("/api/spawn/{agent_id}/steer", api_spawn_steer)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/spawn/r1/steer", json={"message": "go on"})
        assert resp.status == 200
    assert runs.steered == [("r1", owner)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("stop_now", "waived"), [("trust", {"rule-1"}), ("yolo", set())])
async def test_a_child_card_yolo_answered_is_refused_once_its_rule_is_at_the_yolo_stop(
    monkeypatch, stop_now, waived
):
    """The card recorded Trust, so turning YOLO on answered it; the stop saved now
    is read off the loop, and a rule moved to the YOLO stop waives nothing."""
    fake, _slot, ask = _setup(monkeypatch, (True, "once"))

    async def _yolo_answer(approval_id, source, tool, **kwargs):
        kwargs["deny_override"].update(scope="once", by="yolo")
        return True

    fake.request_approval = _yolo_answer
    stops = iter(["trust"])
    monkeypatch.setattr(
        "kiro_crew.security.deny_scope.rule_stop", lambda _key: next(stops, stop_now)
    )
    assert await _override(ask) == waived
