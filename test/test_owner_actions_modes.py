"""The chat's approval mode as the owner's answer, and the gateway owner actions.

What is pinned: each kind's class, and that "Trust all tools" and YOLO answer every
approval (``low`` and ``high``, core's and an app's) and never the key the owner types;
the mode is ``grant_answers.owner_action_answered_by``, the deny-rule decider, for every
chat state of that decider's own tests (and the confirm-only ask's answer on the owner's
own turn): Trust and YOLO also answer a sub-agent and a background turn;
``gateway.restart`` runs the forced restart and ``gateway.cutover`` the cutover only on the
checkout the owner saw; a yes that restarts the gateway keeps its line on disk first, under
a MAC, and the next start queues it for the chat that asked.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.owner_actions import callers, executor, modes, notes, request_kinds
from kiro_crew.owner_actions import requests as flow

APP = "fleet-app"
TOOL = "fleet_tool"
OWNER = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _req(kind: str, args: dict, facts: dict) -> Any:
    return SimpleNamespace(kind=kind, args=args, facts=facts, app="")


# ── the matrix ──

_ROWS = [
    # kind, args, facts, class
    ("host.attach", {"destination": "b@box"}, {}, modes.HIGH),
    ("host.forget", {"job_id": "abc123"}, {}, modes.HIGH),
    ("host.detach", {"job_id": "abc123", "clean": False}, {}, modes.LOW),
    ("host.detach", {"job_id": "abc123", "clean": True}, {}, modes.HIGH),
    ("pod_sign_in.set_mode", {"mode": "api_key"}, {"lend_allowed": False}, modes.LOW),
    ("pod_sign_in.set_mode", {"mode": "host"}, {"lend_allowed": True}, modes.LOW),
    ("pod_sign_in.set_mode", {"mode": "host_login"}, {"lend_allowed": True}, modes.LOW),
    # The first lend of this computer's sign-in.
    ("pod_sign_in.set_mode", {"mode": "host_login"}, {"lend_allowed": False}, modes.HIGH),
    ("pod_sign_in.set_key", {}, {"has_key": False}, modes.OWNER_TYPES),
    ("pod_sign_in.remove_key", {}, {"has_key": True}, modes.HIGH),
    ("gateway.restart", {}, {}, modes.LOW),
    ("gateway.cutover", {"path": "/w/x", "undo": False}, {"target": "/w/x"}, modes.HIGH),
    ("host.check", {"job_id": "abc123"}, {}, modes.NO_QUESTION),
    # The pods' Kiro API key may go to the host: an approval.
    ("host.check", {"job_id": "abc123", "acknowledged": True}, {}, modes.HIGH),
    ("host.sign_in_code", {"job_id": "abc123"}, {}, modes.NO_QUESTION),
    ("host.attached_for_others", {}, {}, modes.NO_QUESTION),
]


@pytest.mark.parametrize("kind,args,facts,risk", _ROWS)
def test_both_modes_answer_every_approval_and_nothing_else(
    monkeypatch, kind, args, facts, risk
) -> None:
    assert modes.risk_of(kind, args, facts) == risk
    approval = risk in (modes.LOW, modes.HIGH)
    for mode, expected in (("", False), (modes.MODE_TRUST, approval), (modes.MODE_YOLO, approval)):
        monkeypatch.setattr(modes, "chat_mode", lambda state, chat, m=mode: m)
        via = _run(modes.mode_decider(SimpleNamespace(), _req(kind, args, facts), OWNER))
        assert via == (f"mode:{mode}" if expected else ""), (kind, mode)


@pytest.mark.parametrize("risk", [modes.LOW, modes.HIGH])
def test_both_modes_answer_an_app_kind_of_either_class(monkeypatch, risk) -> None:
    async def spec_of(app: str, kind: str) -> Any:
        return SimpleNamespace(risk=risk)

    monkeypatch.setattr(request_kinds, "spec_of", spec_of)
    req = SimpleNamespace(kind="worktree.discard", args={}, facts={}, app=APP)
    for mode in (modes.MODE_TRUST, modes.MODE_YOLO):
        monkeypatch.setattr(modes, "chat_mode", lambda state, chat, m=mode: m)
        assert _run(modes.mode_decider(SimpleNamespace(), req, OWNER)) == f"mode:{mode}"


# ── the shared decider ──


@pytest.fixture()
def gateway_yolo(_floor_monkeypatch):
    """The mode resolver reads a gateway YOLO through ``state.is_yolo_active`` while a
    grant is held, as ``test_grant_answers.py`` sets it up."""
    _floor_monkeypatch.setattr(
        "kiro_crew.safety_override.SafetyOverride.has_grant", lambda _self: True
    )


class _State:
    """A gateway with a live YOLO or not, reaching the chat unless a channel drives it."""

    def __init__(self, yolo: bool, reaches: bool = True) -> None:
        self._yolo, self._reaches, self.slots = yolo, reaches, {}

    def is_yolo_active(self) -> bool:
        return self._yolo

    def yolo_reaches(self, _slot: Any, *, channel_origin: bool = False, **_earlier: Any) -> bool:
        return self._reaches and not channel_origin

    def get_slot(self, key: str) -> Any:
        return self.slots.get(key)


def _slot(**attrs: Any) -> Any:
    slot = SimpleNamespace(
        key="s1",
        _app="",
        unattended=False,
        _origin="user",
        linked_session_key="",
        _slack_linked=False,
        channel_origin=False,
        _channel_runtime_origin=False,
        _turn_owner_sent=True,
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
        _turn_run_from_channel=False,
        _turn_foreign_steered=False,
        _turn_mode_opener=False,
        _trust=False,
        _trust_owner_set=False,
        _trust_scope="",
        _trust_reads=False,
        _running_turn=SimpleNamespace(
            _card_origin=False, _no_auto_approve=False, _directive_channel_origin=False
        ),
    )
    for name, value in attrs.items():
        setattr(slot, name, value)
    return slot


def _turn(**attrs: Any) -> Any:
    turn = SimpleNamespace(
        _card_origin=False, _no_auto_approve=False, _directive_channel_origin=False
    )
    for name, value in attrs.items():
        setattr(turn, name, value)
    return turn


def _live_run(state: Any, *, follows: bool = True, **attrs: Any) -> Any:
    """A live sub-agent run ``subagent:c1`` started from the chat ``dashboard:s1``; *follows*
    is whether the turn that started it followed the chat's mode."""
    run = SimpleNamespace(
        **{
            "id": "c1",
            "done": False,
            "conversation_key": "",
            "started": 1.0,
            "root_session_key": "dashboard:s1",
            "parent_session_key": "dashboard:s1",
            "app": "",
            "_deny_follows_chat_mode": follows,
            **attrs,
        }
    )
    state.subagents = SimpleNamespace(_agents={"c1": run})
    return run


_TRUST = {"_trust": True, "_trust_owner_set": True}
_BACKGROUND = {"_turn_owner_sent": False, "_turn_mode_opener": True}

#: Every chat state the confirm-only and deny-rule decider's own tests read
#: (``test_grant_answers.py``): ``(id, state, slot attrs, turn attrs)``.
_CHATS = [
    ("owner_yolo", True, {}, {}),
    ("owner_trust", False, _TRUST, {}),
    ("owner_normal", False, {}, {}),
    ("owner_reads", False, {"_trust_reads": True}, {}),
    ("trust_an_app_set", False, {"_trust": True}, {}),
    ("trust_app_scope", False, {"_trust_scope": "app:x"}, {}),
    ("yolo_not_reaching", "no_reach", {}, {}),
    ("channel_origin_turn", True, {}, {"_directive_channel_origin": True}),
    ("card_turn_yolo", True, {}, {"_card_origin": True}),
    ("card_turn_trust", False, _TRUST, {"_card_origin": True}),
    ("held_bot_limit", True, {}, {"_no_auto_approve": True}),
    ("teammate_yolo", True, {"_turn_owner_sent": False}, {}),
    ("teammate_trust", False, {**_TRUST, "_turn_owner_sent": False}, {}),
    ("narrowed", True, {"_turn_channel_narrowed": True}, {}),
    ("app_chat", True, {"_app": "some-app"}, {}),
    ("cron_chat", True, {"_origin": "cron"}, {}),
    ("slack_linked", True, {"_slack_linked": True}, {}),
    ("linked_session", True, {"linked_session_key": "slack:C1"}, {}),
    ("channel_chat", True, {"channel_origin": True}, {}),
    ("run_from_channel_yolo", True, {"_turn_run_from_channel": True}, {}),
    ("run_from_channel_trust", False, {**_TRUST, "_turn_run_from_channel": True}, {}),
    ("background_yolo", True, _BACKGROUND, {}),
    ("background_trust", False, {**_TRUST, **_BACKGROUND}, {}),
    ("foreign_steered", True, {**_BACKGROUND, "_turn_foreign_steered": True}, {}),
]
_CALLS = {
    "own": SimpleNamespace(child_calls_marked=True, sub_session_id="", native_child_call=False),
    "sub_agent": SimpleNamespace(
        child_calls_marked=True, sub_session_id="subagent:c1", native_child_call=False
    ),
}


def _chat_state(state_arg: Any) -> _State:
    return _State(False, reaches=False) if state_arg == "no_reach" else _State(state_arg)


@pytest.mark.parametrize("call", sorted(_CALLS))
@pytest.mark.parametrize("cid,state_arg,slot_attrs,turn_attrs", _CHATS, ids=[c[0] for c in _CHATS])
def test_the_owner_action_decider_answers_as_the_deny_rule_decider(
    gateway_yolo, cid, state_arg, slot_attrs, turn_attrs, call
) -> None:
    """One decider: for every chat state, the agent's own call's owner action answer is
    ``override_answered_by``'s at the owner action stop, and on the owner's own turn it is
    also the confirm-only ask's answer. A sub-agent's is its run's
    (``answering_mode.of_run``), as its deny-rule refusals read it."""
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.grant_answers import (
        OWNER_ACTION_KEY,
        OWNER_ACTION_STOP,
        elicitation_answered_by,
        override_answered_by,
    )

    turn = _turn(**turn_attrs, _grant_approved_calls={"tool-1"})
    state = _chat_state(state_arg)
    run = _live_run(state)
    state.slots["s1"] = slot = _slot(_running_turn=turn, **slot_attrs)
    chat = OWNER if call == "own" else callers.AskingChat(callers.ABSENT, "subagent:c1")
    event = _CALLS[call]
    deny_rule = override_answered_by(
        state, slot, turn, OWNER_ACTION_KEY, event, stop=OWNER_ACTION_STOP
    )
    with pytest.MonkeyPatch.context() as mp:
        from kiro_crew.dashboard.handlers import files

        mp.setattr(files, "_subagent_parent_session_key", lambda st, key: "dashboard:s1")
        mp.setattr("kiro_crew.dashboard.session_control.caller_slot_key", lambda st, key: "s1")
        got = modes.chat_mode(state, chat)
        by_run = answering_mode.of_run(state, run, "dashboard:s1").mode
    assert got == (deny_rule if call == "own" else by_run), cid
    # A confirm-only ask also skips the last permission request's held Bot limit or web
    # ask (``_no_auto_approve``), as its own call already passed it; an owner action is
    # judged as a deny-rule refusal is, which reads it.
    own_turn = slot_attrs.get("_turn_owner_sent", True) is not False
    if call == "own" and own_turn and not turn_attrs.get("_no_auto_approve"):
        confirm = {"mode": "form", "message": "Approve?", "fields": []}
        assert got == elicitation_answered_by(state, slot, turn, confirm, "tool-1"), cid


def test_yolo_and_trust_answer_a_sub_agent_and_a_background_turn(gateway_yolo, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import files

    monkeypatch.setattr(files, "_subagent_parent_session_key", lambda st, key: "dashboard:s1")
    monkeypatch.setattr("kiro_crew.dashboard.session_control.caller_slot_key", lambda st, key: "s1")
    child = callers.AskingChat(callers.ABSENT, "subagent:c1")
    background = callers.AskingChat(callers.ABSENT, "dashboard:s1", "s1", why="a background turn")
    yolo = _State(True)
    _live_run(yolo)
    yolo.slots["s1"] = _slot()
    assert modes.chat_mode(yolo, child) == modes.MODE_YOLO
    yolo.slots["s1"] = _slot(**_BACKGROUND)
    assert modes.chat_mode(yolo, background) == modes.MODE_YOLO
    trust = _State(False)
    _live_run(trust)
    trust.slots["s1"] = _slot(**_TRUST)
    assert modes.chat_mode(trust, OWNER) == modes.MODE_TRUST
    # A sub-agent follows the session that started it, under Trust as under YOLO.
    assert modes.chat_mode(trust, child) == modes.MODE_TRUST
    trust.slots["s1"] = _slot(**_TRUST, **_BACKGROUND)
    assert modes.chat_mode(trust, background) == modes.MODE_TRUST


def test_a_sub_agent_keeps_its_chats_mode_after_the_chats_turn_ends(
    gateway_yolo, monkeypatch
) -> None:
    """The chat is idle (no running turn, the owner marks cleared at the turn's end): a
    sub-agent its owner's turn started still asks under the chat's Trust or YOLO."""
    from kiro_crew.dashboard.handlers import files

    monkeypatch.setattr(files, "_subagent_parent_session_key", lambda st, key: "dashboard:s1")
    monkeypatch.setattr("kiro_crew.dashboard.session_control.caller_slot_key", lambda st, key: "s1")
    child = callers.AskingChat(callers.ABSENT, "subagent:c1")
    idle = {"_running_turn": None, "_turn_owner_sent": False, "_turn_mode_opener": False}
    for state, attrs, mode in (
        (_State(False), {**_TRUST, **idle}, modes.MODE_TRUST),
        (_State(True), idle, modes.MODE_YOLO),
    ):
        _live_run(state)
        state.slots["s1"] = _slot(**attrs)
        assert modes.chat_mode(state, child) == mode
        req = _req("gateway.restart", {}, {})
        assert _run(modes.mode_decider(state, req, child)) == f"mode:{mode}"


@pytest.mark.parametrize(
    "run_attrs",
    [
        pytest.param({"follows": False}, id="a teammate's or a card's turn started it"),
        pytest.param({"app": APP}, id="an app started it"),
        pytest.param({"_owner_grants_withheld": True}, id="a non-owner's channel turn steers it"),
        pytest.param(None, id="no live run"),
    ],
)
def test_a_sub_agent_run_the_owners_mode_does_not_reach_takes_no_mode(
    gateway_yolo, monkeypatch, run_attrs
) -> None:
    """The run's own origin decides, not the turn its chat runs now: the owner's YOLO
    turn on the chat answers nothing for a run a teammate's turn started, and the yes is
    nobody's (``SYSTEM``), not the machine owner's."""
    from kiro_crew.dashboard.handlers import files
    from kiro_crew.owner_actions.model import SYSTEM

    monkeypatch.setattr(files, "_subagent_parent_session_key", lambda st, key: "dashboard:s1")
    monkeypatch.setattr("kiro_crew.dashboard.session_control.caller_slot_key", lambda st, key: "s1")
    child = callers.AskingChat(callers.ABSENT, "subagent:c1")
    for state in (_State(True), _State(False)):
        if run_attrs is not None:
            _live_run(state, **run_attrs)
        # The owner's own turn runs on the chat now, under YOLO or Trust.
        state.slots["s1"] = _slot(**_TRUST, _turn_user_sent=True, turn_running=True)
        assert modes.chat_mode(state, OWNER) != ""
        assert modes.chat_mode(state, child) == ""
        assert callers.turn_sender(state, child) == SYSTEM


@pytest.mark.parametrize(
    "chat",
    [
        callers.AskingChat(callers.CHANNEL, "telegram:1", "s1"),
        callers.AskingChat(callers.NOT_OWNER, "dashboard:s1", "s1"),
        callers.AskingChat(callers.UNATTRIBUTABLE, "dashboard:s1", "s1"),
    ],
)
def test_no_mode_answers_a_channel_a_teammate_or_an_unattested_call(gateway_yolo, chat) -> None:
    state = _State(True)
    state.slots["s1"] = _slot()
    assert modes.chat_mode(state, chat) == ""


def test_a_card_turn_read_off_the_slot_takes_no_mode(gateway_yolo) -> None:
    state = _State(True)
    state.slots["s1"] = _slot(_running_turn=_turn(_card_origin=True))
    assert modes.chat_mode(state, OWNER) == ""
    state.slots["s1"] = _slot()
    assert modes.chat_mode(state, OWNER) == modes.MODE_YOLO


# ── through the flow ──


class _Carrier:
    name = "fake"

    def __init__(self) -> None:
        self.asked: list[Any] = []

    def serves(self, chat: callers.AskingChat) -> bool:
        return chat.kind == callers.OWNER_CHAT

    async def ask(self, state: Any, req: Any) -> bool:
        self.asked.append(req)
        return True

    async def standing(self, state: Any, req: Any) -> Any:
        return None

    async def still_open(self, state: Any, req: Any) -> Any:
        return None


@pytest.fixture()
def flow_env(monkeypatch) -> SimpleNamespace:
    env = SimpleNamespace(performed=[], carrier=_Carrier(), mode="")
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset(request_kinds.REQUEST_KINDS))
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    monkeypatch.setattr(flow, "CARRIERS", [env.carrier])
    monkeypatch.setattr(flow, "DECIDERS", [modes.mode_decider])
    monkeypatch.setattr(modes, "chat_mode", lambda state, chat: env.mode)

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        env.performed.append((kind, args, actor.via))
        return 200, {"ok": True}

    monkeypatch.setattr(executor, "perform", perform)

    async def lend(state: Any, args: dict, app: str) -> dict:
        return {
            "mode": args["mode"],
            "withdraw": False,
            "current_mode": "host",
            "lend_allowed": False,
        }

    spec = request_kinds.REQUEST_KINDS["pod_sign_in.set_mode"]
    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        spec.name,
        spec.__class__(**{**spec.__dict__, "resolve": lend}),
    )
    return env


def _handle(kind: str, args: dict) -> dict:
    return _run(
        flow.handle(
            SimpleNamespace(), app=APP, tool=TOOL, kind=kind, args=args, chat=OWNER, wait_secs=0
        )
    )


def test_the_first_lend_and_a_switch_are_answered_under_trust_and_yolo(flow_env) -> None:
    for mode in (modes.MODE_TRUST, modes.MODE_YOLO):
        flow_env.mode = mode
        for args in ({"mode": "host_login"}, {"mode": "api_key"}):
            out = _handle("pod_sign_in.set_mode", args)
            assert out["state"] == flow.DONE and out["via"] == f"mode:{mode}"
    assert flow_env.carrier.asked == []
    flow_env.mode = ""
    assert _handle("pod_sign_in.set_mode", {"mode": "host_login"})["state"] == flow.ASKED


# ── the gateway kinds ──


def test_the_restart_line_says_the_asking_turn_ends() -> None:
    line = request_kinds.REQUEST_KINDS["gateway.restart"].line({}, "Fleet")
    assert line.startswith("Fleet asks to restart the gateway.")
    assert "this one too" in line


def test_a_restart_runs_the_forced_restart_and_writes_its_row(monkeypatch) -> None:
    from aiohttp import web

    from kiro_crew.dashboard.handlers import updates_apply
    from kiro_crew.owner_actions import kinds_gateway, kinds_hosts
    from kiro_crew.owner_actions.model import Actor

    calls: list[dict] = []

    async def start(state: Any, **kw: Any) -> web.Response:
        calls.append(kw)
        return web.json_response({"ok": True, "status": "restarting"})

    rows: list[tuple] = []
    monkeypatch.setattr(updates_apply, "_start_gateway_restart", start)
    monkeypatch.setattr(kinds_hosts, "_audit", lambda *a: rows.append(a))
    actor = Actor(via="mode:trust", caller="local-app", host_owner=True, app=APP, tool=TOOL)
    status, body = _run(kinds_gateway.restart(SimpleNamespace(), {}, actor))
    assert status == 200 and body["status"] == "restarting"
    assert calls == [{"force": True, "refusal_caller": "local-app"}]
    ((row_actor, operation, outcome, *_),) = rows
    assert row_actor is actor and operation == "gateway.restart" and outcome == "success"


def _plans(monkeypatch, targets: list[str]) -> list[tuple]:
    from kiro_crew.gateway_cutover import cutover, target

    calls: list[tuple] = []

    async def make_live(path: str, dry_run: bool = False, expected_staged=None, *, undo=False):
        calls.append((path, dry_run, undo))
        if dry_run:
            return {"ok": True, "dry_run": True, "plan": {"target": targets.pop(0)}}
        return {"ok": True, "start_id": "s"}

    async def repository_of(path: str) -> str:
        return "/w/repo.git"

    monkeypatch.setattr(cutover, "make_live", make_live)
    monkeypatch.setattr(target, "repository_of", repository_of)
    return calls


def test_a_cutover_shows_the_dry_runs_target_and_repository(monkeypatch) -> None:
    _plans(monkeypatch, ["/w/real-x"])
    spec = request_kinds.REQUEST_KINDS["gateway.cutover"]
    args = spec.clean({"path": "/w/x"})
    facts = _run(spec.resolve(None, args, APP))
    assert facts == {"target": "/w/real-x", "repository": "/w/repo.git", "undo": False}
    line = spec.line(facts, "Fleet")
    assert "/w/real-x" in line and "/w/repo.git" in line and "this one too" in line
    assert spec.perform_args(args, facts, APP)["target"] == "/w/real-x"


def test_a_cutover_whose_target_changed_does_nothing(monkeypatch) -> None:
    from kiro_crew.owner_actions import kinds_gateway
    from kiro_crew.owner_actions.model import Actor

    calls = _plans(monkeypatch, ["/w/other"])
    args = {"path": "/w/x", "undo": False, "target": "/w/real-x"}
    status, body = _run(kinds_gateway.cutover(None, args, Actor(via="card")))
    assert status == 409 and body["code"] == flow.FACTS_CHANGED
    assert calls == [("/w/x", True, False)]


def test_a_cutover_on_the_target_the_owner_saw_runs(monkeypatch) -> None:
    from kiro_crew.owner_actions import kinds_gateway
    from kiro_crew.owner_actions.model import Actor

    calls = _plans(monkeypatch, ["/w/real-x"])
    rows: list[dict] = []
    from kiro_crew.dashboard.handlers import gateway_cutover

    monkeypatch.setattr(
        gateway_cutover, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    args = {"path": "/w/x", "undo": False, "target": "/w/real-x"}
    status, _body = _run(kinds_gateway.cutover(None, args, Actor(via="card", app=APP)))
    # The dry run reads the selector; the cutover runs on the resolved checkout the owner
    # saw, so a link in the selector swapped after the yes picks nothing else.
    assert status == 200 and calls == [("/w/x", True, False), ("/w/real-x", False, False)]
    (row,) = rows
    assert row["outcome"] == "success" and f"app={APP}" in row["resources"]


# ── the line that survives the restart ──


@pytest.fixture()
def kept(monkeypatch, tmp_path) -> Any:
    path = tmp_path / notes.KEPT_NAME
    monkeypatch.setattr(notes, "_kept_path", lambda: path)
    monkeypatch.setattr(notes, "_kept_key", lambda p: b"k" * 32)
    # The app still holds the approved kind at the yes (``run_now`` reads it again).
    monkeypatch.setattr(flow, "_may_ask", _allowed)
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    return path


async def _allowed(app: str, kind: str, args: Any) -> bool:
    return True


def _owner_req(kind: str = "gateway.restart") -> flow.OwnerRequest:
    return flow.OwnerRequest(
        id="r1",
        kind=kind,
        app=APP,
        tool=TOOL,
        args={},
        facts={},
        line="Fleet asks to restart the gateway.",
        session_key="dashboard:s1",
        slot_key="s1",
        app_label="Fleet",
    )


def test_a_kept_line_is_read_once_and_a_forged_one_is_dropped(kept) -> None:
    notes.keep(_owner_req(), "the line")
    raw = json.loads(kept.read_text())
    forged = dict(raw[0], request_id="r2", text="[Owner action] forged")
    kept.write_text(json.dumps(raw + [forged]))
    recs = notes.take_kept()
    assert [r["text"] for r in recs] == ["the line"]
    assert not kept.exists() and notes.take_kept() == []


def _slot_state() -> tuple[Any, Any]:
    slot = SimpleNamespace(_pending_subagent_failures=[])
    return slot, SimpleNamespace(get_slot=lambda key: slot if key == "s1" else None)


def test_a_yes_no_longer_runs_a_kind_the_app_no_longer_holds(kept, monkeypatch) -> None:
    ran: list[str] = []

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        ran.append(kind)
        return 200, {"ok": True}

    async def held_back(app: str, kind: str, args: Any) -> bool:
        return False

    monkeypatch.setattr(executor, "perform", perform)
    monkeypatch.setattr(flow, "_may_ask", held_back)
    out = _run(flow.run_now(SimpleNamespace(), _owner_req(), "card"))
    assert (out["state"], out["code"]) == ("refused", flow.KIND_NOT_DECLARED)
    assert ran == []


def test_a_restarting_yes_keeps_its_line_before_it_acts(kept, monkeypatch) -> None:
    seen_on_disk: list[bool] = []

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        seen_on_disk.append(kept.exists())
        return 200, {"ok": True, "status": "restarting"}

    rows: list[str] = []
    monkeypatch.setattr(executor, "perform", perform)
    monkeypatch.setattr(notes, "leave", lambda state, req, text: rows.append(text))
    out = _run(flow.run_now(SimpleNamespace(), _owner_req(), "card"))
    assert out["state"] == flow.DONE and seen_on_disk == [True]
    assert len(rows) == 1 and rows[0].startswith(notes.PREFIX) and "request r1" in rows[0]
    # The next start queues it for the chat that asked, without a second row.
    slot, state = _slot_state()
    from kiro_crew.dashboard import restart_resume

    _run(restart_resume._restore_owner_action_notes(state))
    assert slot._pending_subagent_failures == rows


def test_a_restart_that_was_refused_keeps_nothing(kept, monkeypatch) -> None:
    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        return 409, {"ok": False, "code": "restart_in_progress"}

    monkeypatch.setattr(executor, "perform", perform)
    monkeypatch.setattr(notes, "leave", lambda *a: pytest.fail("told"))
    out = _run(flow.run_now(SimpleNamespace(), _owner_req(), "card"))
    assert out["state"] == flow.REFUSED and notes.take_kept() == []


def test_an_action_that_restarts_nothing_keeps_nothing(kept, monkeypatch) -> None:
    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        return 200, {"ok": True}

    monkeypatch.setattr(executor, "perform", perform)
    _run(flow.run_now(SimpleNamespace(), _owner_req("pod_sign_in.remove_key"), "card"))
    assert not kept.exists()


class _UnboundTurn(SimpleNamespace):
    """A running turn before its first permission request, as ``turn_locals`` reads it."""

    def __getattr__(self, name: str) -> Any:
        if name == "_no_auto_approve":
            raise UnboundLocalError(name)
        raise AttributeError(name)


def test_an_owner_action_before_the_turns_first_permission_request_is_answered() -> None:
    trust = _State(False)
    turn = _UnboundTurn(_card_origin=False, _directive_channel_origin=False)
    trust.slots["s1"] = _slot(**_TRUST, _running_turn=turn)
    assert modes.chat_mode(trust, OWNER) == modes.MODE_TRUST


def test_a_staged_only_cutover_tells_no_restart_and_keeps_no_line(kept, monkeypatch) -> None:
    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        return 200, {"ok": True, "staged_only": True, "manual_restart": "restart it by hand"}

    rows: list[str] = []
    monkeypatch.setattr(executor, "perform", perform)
    monkeypatch.setattr(notes, "leave", lambda state, req, text: rows.append(text))
    req = _owner_req("gateway.cutover")
    req.args, req.facts = {"path": "/w/next", "undo": False}, {"target": "/w/next"}
    out = _run(flow.run_now(SimpleNamespace(), req, "card"))
    # Nothing restarted: the answer carries the manual restart, and no chat is told one.
    assert out["state"] == flow.DONE and out["result"]["manual_restart"] == "restart it by hand"
    assert rows == [] and not kept.exists() and req.told is False


# ── the cancel of a staged cutover ──


def _cancel_plans(monkeypatch) -> list[tuple]:
    """``make_live`` asked to make the running checkout live while another is staged."""
    from kiro_crew.dashboard.handlers import gateway_cutover
    from kiro_crew.gateway_cutover import cutover, target

    calls: list[tuple] = []
    plan = {
        "action": "cancel_staged_cutover",
        "staged_target": "/w/staged",
        "keeps_live_target": "/w/live",
        "restart": "not needed",
    }

    async def make_live(path: str, dry_run: bool = False, expected_staged=None, *, undo=False):
        calls.append((path, dry_run, expected_staged))
        if dry_run:
            return {"ok": True, "dry_run": True, "plan": plan}
        return {"ok": True, "cancelled": True, "target": "/w/live", "plan": plan}

    async def repository_of(path: str) -> str:
        return "/w/repo.git"

    monkeypatch.setattr(cutover, "make_live", make_live)
    monkeypatch.setattr(target, "repository_of", repository_of)
    monkeypatch.setattr(
        gateway_cutover, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: None)
    )
    return calls


def test_an_unchanged_cancel_of_a_staged_cutover_runs_bound_to_its_stage(monkeypatch) -> None:
    from kiro_crew.owner_actions import kinds_gateway
    from kiro_crew.owner_actions.model import Actor

    calls = _cancel_plans(monkeypatch)
    spec = request_kinds.REQUEST_KINDS["gateway.cutover"]
    args = spec.clean({"path": "/w/live"})
    facts = _run(spec.resolve(None, args, APP))
    assert facts["target"] == "/w/live" and facts["cancels"] == "/w/staged"
    line = spec.line(facts, "Fleet")
    assert "cancel the staged cutover to /w/staged" in line and "nothing restarts" in line
    status, body = _run(
        kinds_gateway.cutover(None, spec.perform_args(args, facts, APP), Actor(via="card"))
    )
    # The question and the yes read the plan the same way: no facts_changed.
    assert status == 200 and body["cancelled"] is True
    assert calls[-1] == ("/w/live", False, "/w/staged")


def test_a_cancelled_cutover_tells_no_restart_and_keeps_no_line(kept, monkeypatch) -> None:
    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        return 200, {"ok": True, "cancelled": True, "target": "/w/live"}

    rows: list[str] = []
    monkeypatch.setattr(executor, "perform", perform)
    monkeypatch.setattr(notes, "leave", lambda state, req, text: rows.append(text))
    req = _owner_req("gateway.cutover")
    req.args = {"path": "/w/live", "undo": False}
    req.facts = {"target": "/w/live", "cancels": "/w/staged"}
    out = _run(flow.run_now(SimpleNamespace(), req, "card"))
    assert out["state"] == flow.DONE and rows == [] and not kept.exists() and req.told is False
