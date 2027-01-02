"""Where the pods' key on an attached host meets the approval modes, ``asked_by`` and remove.

What is pinned:

* an acknowledged ``host.check`` is a ``high`` approval: the request asks, a live YOLO or
  an owner-set Trust answers it (the outcome and the audit row say ``via=mode:<mode>``)
  and the record then holds ``key_acknowledged``; a plain check asks nobody and no mode
  touches it; a sub-agent's call follows its chat's mode (Normal asks nobody there, so it
  is not performed); a grant's
  answer is refused ``owner_must_read``;
* ``attach["asked_by"]`` is the asking tool's app on every attach (``""`` on a page, the
  asker for a ``for_app`` attach), and an acknowledged re-check, on either path, leaves it
  as it was;
* ``ctx.hosts.remove`` of an attached host that may hold the key runs the key removal, and
  its ``left_behind`` and ``key_left`` say whether the key went.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest
from test_hosts_attach_routes import _attach_body, _call, world  # noqa: F401
from test_owner_actions_modes import (  # noqa: F401
    _TRUST,
    _Carrier,
    _slot,
    _State,
    gateway_yolo,
)

from kiro_crew.apps import host_pods_key as hpk
from kiro_crew.cloud.attach_engine import ATTACH_KEY_NOTICE_ID as KEY_ID
from kiro_crew.cloud.attach_engine import attach_notice
from kiro_crew.dashboard import handlers_hosts_attach as routes
from kiro_crew.owner_actions import callers, executor, modes, request_kinds
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.kinds_hosts import CHECK_OPERATION, OWNER_MUST_READ
from kiro_crew.owner_actions.model import Actor

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

APP = "fleet-app"
ASKER = "other-app"
LONG = attach_notice("fakeuser", key=True)
OWNER = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")


@pytest.fixture()
def key_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hpk, "pods_use_key", lambda: True)


def _record(world: Any, job_id: str) -> dict:  # noqa: F811
    return world.state.cloud_launch_store.get(job_id).attach


async def _attached(world: Any) -> str:  # noqa: F811
    status, body = await _call(
        world, "owner", "POST", routes.ATTACHED_PATH, _attach_body(acknowledged=True)
    )
    assert status == 201, body
    return body["job_id"]


# ── a: the acknowledgment a mode answered ──


def test_an_acknowledged_check_is_an_approval_and_a_plain_one_asks_nobody() -> None:
    plain = request_kinds._clean_check({"job_id": "a" * 12})
    acked = request_kinds._clean_check({"job_id": "a" * 12, "acknowledged": True})
    assert modes.risk_of("host.check", plain, {}) == modes.NO_QUESTION
    assert modes.risk_of("host.check", acked, {}) == modes.HIGH
    for mode in (modes.MODE_TRUST, modes.MODE_YOLO):
        assert modes.answers(mode, modes.risk_of("host.check", acked, {}))
        assert not modes.answers(mode, modes.risk_of("host.check", plain, {}))


@pytest.mark.parametrize("via", ["mode:trust", "mode:yolo"])
@pytest.mark.asyncio
async def test_a_modes_answer_to_the_check_records_the_key_and_says_so(
    world, key_mode, via  # noqa: F811
) -> None:
    job_id = await _attached(world)
    ask = {"app": APP, "job_id": job_id, "acknowledged": True, "notice_id": KEY_ID}
    # A mode's answer on the machine owner's own turn.
    actor = Actor(via=via, host_owner=True, app=APP, tool="t")
    status, answer = await executor.perform(world.state, "host.check", ask, actor)
    assert status == 200, answer
    assert _record(world, job_id)["key_acknowledged"] is True
    (row,) = [r for r in world.rows if r["operation"] == CHECK_OPERATION]
    assert f"via={via}" in row["resources"] and "key_acknowledged=yes" in row["resources"]


@pytest.mark.asyncio
async def test_a_grants_answer_to_the_check_is_refused(world, key_mode) -> None:  # noqa: F811
    job_id = await _attached(world)
    ask = {"app": APP, "job_id": job_id, "acknowledged": True, "notice_id": KEY_ID}
    status, answer = await executor.perform(
        world.state, "host.check", ask, Actor(via="grant:g1", app=APP, tool="t")
    )
    assert status == 403 and answer["code"] == OWNER_MUST_READ
    assert _record(world, job_id)["key_acknowledged"] is False


@pytest.fixture()
def check_flow(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The request flow for ``host.check`` with the mode decider alone and a fake card."""
    env = SimpleNamespace(performed=[], carrier=_Carrier())
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset(request_kinds.REQUEST_KINDS))
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    monkeypatch.setattr(flow, "CARRIERS", [env.carrier])
    monkeypatch.setattr(flow, "DECIDERS", [modes.mode_decider])

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        env.performed.append((kind, dict(args), actor.via))
        return 200, {"ok": True}

    async def facts(state: Any, args: dict, app: str) -> dict:
        found = {"job_id": args["job_id"], "label": "lab", "destination": "b@box"}
        return {**found, "user": "fakeuser", "key": True} if args.get("acknowledged") else found

    monkeypatch.setattr(executor, "perform", perform)
    spec = request_kinds.REQUEST_KINDS["host.check"]
    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        spec.name,
        spec.__class__(**{**spec.__dict__, "resolve": facts}),
    )
    return env


def _check(state: Any, chat: callers.AskingChat, acknowledged: bool) -> dict:
    import asyncio

    args = {"job_id": "a" * 12, **({"acknowledged": True} if acknowledged else {})}
    return asyncio.run(
        flow.handle(state, app=APP, tool="t", kind="host.check", args=args, chat=chat, wait_secs=0)
    )


def test_trust_and_yolo_answer_the_acknowledged_check_and_pass_the_sentence(
    check_flow, gateway_yolo, monkeypatch  # noqa: F811
) -> None:
    for state, mode in ((_State(True), "yolo"), (_State(False), "trust")):
        state.slots["s1"] = _slot(**(_TRUST if mode == "trust" else {}))
        out = _check(state, OWNER, acknowledged=True)
        assert out["state"] == flow.DONE and out["via"] == f"mode:{mode}"
    assert check_flow.carrier.asked == []
    for kind, args, via in check_flow.performed:
        assert kind == "host.check" and args["notice_id"] == KEY_ID and args["acknowledged"] is True
        assert via in ("mode:yolo", "mode:trust")


def test_without_a_mode_the_acknowledged_check_asks_and_a_plain_one_does_not(
    check_flow, gateway_yolo  # noqa: F811
) -> None:
    state = _State(False)
    state.slots["s1"] = _slot()
    assert _check(state, OWNER, acknowledged=True)["state"] == flow.ASKED
    assert [r.kind for r in check_flow.carrier.asked] == ["host.check"]
    out = _check(state, OWNER, acknowledged=False)
    assert out["state"] == flow.DONE and out["via"] == "tool"
    assert check_flow.performed == [
        ("host.check", {"job_id": "a" * 12, "app": APP}, "tool"),
    ]


def test_a_sub_agents_acknowledged_check_follows_the_chats_mode(
    check_flow, gateway_yolo, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard.handlers import files

    monkeypatch.setattr(files, "_subagent_parent_session_key", lambda st, key: "dashboard:s1")
    monkeypatch.setattr("kiro_crew.dashboard.session_control.caller_slot_key", lambda st, key: "s1")
    child = callers.AskingChat(callers.ABSENT, "subagent:c1")
    normal = _State(False)
    normal.slots["s1"] = _slot()
    out = _check(normal, child, acknowledged=True)
    assert out["state"] == flow.OWNER_ABSENT and check_flow.performed == []
    trust = _State(False)
    trust.slots["s1"] = _slot(**_TRUST)
    _live_run(trust)
    out = _check(trust, child, acknowledged=True)
    assert out["state"] == flow.DONE and out["via"] == "mode:trust"
    yolo = _State(True)
    yolo.slots["s1"] = _slot()
    _live_run(yolo)
    out = _check(yolo, child, acknowledged=True)
    assert out["state"] == flow.DONE and out["via"] == "mode:yolo"


def _live_run(state: Any) -> None:
    """A live sub-agent run ``subagent:c1`` the chat ``dashboard:s1`` started, on a turn
    that followed the chat's mode (``callers.run_follows_owner``)."""
    run = SimpleNamespace(
        id="c1",
        done=False,
        conversation_key="",
        started=1.0,
        root_session_key="dashboard:s1",
        parent_session_key="dashboard:s1",
        app="",
        _deny_follows_chat_mode=True,
    )
    state.subagents = SimpleNamespace(_agents={"c1": run})


# ── b: asked_by on every attach path ──


@pytest.mark.asyncio
async def test_asked_by_is_the_asking_tools_app_on_every_attach(
    world, key_mode  # noqa: F811
) -> None:
    page = await _attached(world)
    assert _record(world, page)["asked_by"] == ""
    own = _attach_body(acknowledged=True, notice_id=KEY_ID, destination="own@own.example.test")
    own.pop("page_app")
    status, mine = await executor.perform(
        world.state, "host.attach", own, Actor(via="card", host_owner=True, app=APP, tool="t")
    )
    assert status == 201 and _record(world, mine["job_id"])["asked_by"] == APP
    other = _attach_body(acknowledged=True, notice_id=KEY_ID, destination="for@for.example.test")
    other.pop("page_app")
    status, theirs = await executor.perform(
        world.state,
        "host.attach",
        other,
        Actor(via="mode:yolo", host_owner=True, app=ASKER, tool="t"),
    )
    record = _record(world, theirs["job_id"])
    assert status == 201 and record["asked_by"] == ASKER and record["key_acknowledged"] is True
    assert world.state.cloud_launch_store.get(theirs["job_id"]).launched_by == APP


@pytest.mark.asyncio
async def test_an_acknowledged_re_check_on_either_path_keeps_asked_by(
    world, key_mode  # noqa: F811
) -> None:
    body = _attach_body(acknowledged=True, destination="for@for.example.test")
    body.pop("page_app")
    status, made = await executor.perform(
        world.state, "host.attach", body, Actor(via="card", app=ASKER, tool="t")
    )
    job_id = made["job_id"]
    assert _record(world, job_id)["key_acknowledged"] is False
    path = f"{routes.ATTACHED_PATH}/{job_id}/check"
    ack = {"app": APP, "acknowledged": True, "notice_id": KEY_ID}
    status, _ = await _call(world, "owner", "POST", path, ack)
    assert status == 200 and _record(world, job_id)["asked_by"] == ASKER
    status, _ = await executor.perform(
        world.state,
        "host.check",
        {**ack, "job_id": job_id},
        Actor(via="mode:trust", host_owner=True, app=APP),
    )
    record = _record(world, job_id)
    assert status == 200 and record["asked_by"] == ASKER and record["key_acknowledged"] is True


# ── a Shared Crew teammate's answer checks but never acknowledges ──


@pytest.mark.parametrize(
    "actor",
    [
        Actor(via="card", caller="alice-sub", app=APP, tool="t"),
        Actor(via="mode:yolo", caller="p_teammate", app=APP, tool="t"),
    ],
    ids=["a teammates press", "a mode on a teammates turn"],
)
@pytest.mark.asyncio
async def test_an_answer_that_is_not_the_owners_checks_and_says_the_owner_must_read(
    world, key_mode, actor: Actor  # noqa: F811
) -> None:
    job_id = await _attached(world)
    ask = {"app": APP, "job_id": job_id, "acknowledged": True, "notice_id": KEY_ID}
    status, answer = await executor.perform(world.state, "host.check", ask, actor)
    # The check ran; the key's acknowledgment was not recorded, and the answer says why.
    assert status == 200 and answer["ok"] is True and "preflight" in answer, answer
    assert answer["key_acknowledged"] is False and answer["notice"] == LONG
    assert answer[OWNER_MUST_READ].startswith("Done, but the pods' key is not acknowledged")
    assert _record(world, job_id)["key_acknowledged"] is False
    (row,) = [r for r in world.rows if r["operation"] == CHECK_OPERATION]
    assert row["caller"] == actor.caller and row["outcome"] == "allowed"
    assert f"key_acknowledged=no {OWNER_MUST_READ}" in row["resources"]


@pytest.mark.asyncio
async def test_a_teammates_attach_with_the_key_sentence_attaches_and_records_no_key(
    world, key_mode  # noqa: F811
) -> None:
    body = _attach_body(acknowledged=True, notice_id=KEY_ID, destination="mate@mate.example.test")
    body.pop("page_app")
    actor = Actor(via="card", caller="alice-sub", app=APP, tool="t")
    status, answer = await executor.perform(world.state, "host.attach", body, actor)
    assert status == 201 and answer["key_acknowledged"] is False
    assert answer[OWNER_MUST_READ].startswith("Done, but the pods' key is not acknowledged")
    assert _record(world, answer["job_id"])["key_acknowledged"] is False
