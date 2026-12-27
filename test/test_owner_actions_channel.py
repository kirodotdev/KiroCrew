"""Owner actions asked on a messaging channel: the widened spawn-approval delivery seam.

What is pinned: a channel that registered its spawn prompt next to a
``deliver_owner_question`` asks owner questions on the same registration; a channel with
none, or one the ``channels`` ceiling denies, cannot ask (``no_approval_surface``); the
owner's approve performs with ``via=channel:<ns>``, a deny is ``declined``, and a yes on
facts that changed since the prompt refuses ``facts_changed``; Telegram and Discord ask
with their spawn keyboard under an owner header, Telegram with no standing Trust.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.messaging import spawn_approval_delivery as seam
from kiro_crew.owner_actions import callers, channel_carrier, executor, request_kinds
from kiro_crew.owner_actions import requests as flow

APP = "fleet-app"
KEY = "telegram:dm:42"
CHAT = callers.AskingChat(callers.CHANNEL, KEY)
FACTS = {"destination": "b@box", "user": "builder"}

#: What the fake channel's owner presses next: ``True``, ``False`` or ``None``.
_PRESS: dict[str, Any] = {"answer": True, "asked": []}


async def deliver_owner_question(
    self: Any, request_id: str, text: str, session_key: str, on_posted: Any = None
) -> Any:
    _PRESS["asked"].append((request_id, text, session_key))
    if _PRESS["answer"] is not None and on_posted is not None:
        on_posted()
    return _PRESS["answer"]


async def _spawn_hook(self: Any, request_id: str, description: str, key: str) -> Any:
    return None


class FakeDispatcher:
    deliver_spawn_approval = _spawn_hook


class SpawnOnlyDispatcher:
    deliver_spawn_approval = staticmethod(lambda *a: None)


@pytest.fixture(autouse=True)
def channel(_floor_monkeypatch) -> Any:
    seam.clear_channel_delivery_hooks()
    seam.register_channel_delivery("telegram", FakeDispatcher().deliver_spawn_approval)

    async def permitted(channel: str) -> bool:
        return True

    _floor_monkeypatch.setattr(seam, "channel_inbound_permitted", permitted)
    _PRESS.update(answer=True, asked=[])
    yield
    seam.clear_channel_delivery_hooks()


@pytest.fixture()
def flow_ready(monkeypatch) -> list[Any]:
    calls: list[Any] = []

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        calls.append((kind, args, actor))
        return 201, {"ok": True}

    async def resolve(state: Any, args: dict, app: str) -> dict:
        return dict(now)

    now = dict(FACTS)
    monkeypatch.setattr(executor, "perform", perform)
    spec = request_kinds.REQUEST_KINDS["host.attach"]
    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        "host.attach",
        spec.__class__(**{**spec.__dict__, "resolve": resolve}),
    )
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset({"host.attach"}))
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    monkeypatch.setattr(flow, "CARRIERS", [channel_carrier.CARRIER])
    monkeypatch.setattr(flow, "DECIDERS", [])
    calls.append(now)
    return calls


def _ask(wait: float = 30.0) -> dict:
    return asyncio.run(
        flow.handle(
            SimpleNamespace(),
            app=APP,
            tool="fleet_attach",
            kind="host.attach",
            args={"destination": "b@box"},
            chat=CHAT,
            wait_secs=wait,
        )
    )


# ── the seam ──


def test_the_owner_question_rides_the_spawn_registration() -> None:
    ask = seam.owner_question_surface(KEY)
    assert ask is not None and asyncio.run(ask("r1", "line", KEY)) is True
    assert _PRESS["asked"] == [("r1", "line", KEY)]
    assert seam.owner_question_surface("discord:dm:1") is None
    assert seam.owner_question_surface("dashboard:s1") is None


def test_a_spawn_prompt_with_no_owner_question_beside_it_cannot_ask() -> None:
    seam.register_channel_delivery("discord", SpawnOnlyDispatcher().deliver_spawn_approval)
    assert seam.owner_question_surface("discord:dm:1") is None


def test_a_denied_channel_is_never_asked(monkeypatch) -> None:
    async def denied(channel: str) -> bool:
        return False

    monkeypatch.setattr(seam, "channel_inbound_permitted", denied)
    assert asyncio.run(seam.deliver_owner_question("r1", "line", KEY)) is None
    assert _PRESS["asked"] == []


@pytest.mark.parametrize(
    "answer,expected", [(True, True), (False, False), ("timeout", False), (None, None)]
)
def test_a_press_reads_as_yes_no_or_not_shown(answer, expected) -> None:
    _PRESS["answer"] = answer
    assert asyncio.run(seam.deliver_owner_question("r1", "line", KEY)) is expected


# ── the flow on a channel ──


def test_the_owners_yes_on_the_channel_performs(flow_ready) -> None:
    out = _ask()
    assert out["state"] == flow.DONE and out["via"] == "channel:telegram"
    ((rid, text, key),) = _PRESS["asked"]
    assert key == KEY and rid == out["request_id"] and text.startswith("Fleet asks to attach b@box")
    _kind, args, actor = flow_ready[1]
    assert args["acknowledged"] is True and actor.via == "channel:telegram"


def test_a_question_a_channel_would_cut_is_not_asked_there(flow_ready, monkeypatch) -> None:
    """A question longer than every channel shows whole gets no buttons at all."""
    monkeypatch.setattr(channel_carrier, "MAX_LINE_CHARS", 10)
    out = _ask()
    assert out["state"] != flow.DONE and out.get("code") == flow.NO_APPROVAL_SURFACE
    assert _PRESS["asked"] == [] and len(flow_ready) == 1


def test_a_yes_on_the_channel_whose_action_raised_is_not_known(flow_ready, monkeypatch) -> None:
    async def perform(*_args: Any) -> tuple[int, dict]:
        raise RuntimeError("cut")

    monkeypatch.setattr(executor, "perform", perform)
    out = _ask()
    assert out["state"] == flow.APPROVED and out["code"] == flow.OUTCOME_UNKNOWN


def test_a_deny_on_the_channel_is_declined(flow_ready) -> None:
    _PRESS["answer"] = False
    assert _ask()["state"] == flow.DECLINED and len(flow_ready) == 1


def test_a_prompt_that_expired_unpressed_is_no_answer_not_a_deny(flow_ready) -> None:
    _PRESS["answer"] = seam.OWNER_NO_PRESS
    assert asyncio.run(seam.deliver_owner_question("r1", "line", KEY)) == seam.OWNER_NO_PRESS
    out = _ask()
    assert out["state"] == flow.OWNER_NO_ANSWER and out["message"] == channel_carrier.PROMPT_EXPIRED
    assert len(flow_ready) == 1


@pytest.mark.parametrize(
    "module_name",
    [
        "kiro_crew.telegram.dispatch.spawn_approval",
        "kiro_crew.discord.transport_dispatch_spawn_approval",
    ],
)
def test_each_channel_reads_an_unpressed_wait_as_no_press(monkeypatch, module_name) -> None:
    import importlib

    from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
    from kiro_crew.subagent_host_decision import HostSpawnDecision

    module = importlib.import_module(module_name)

    async def spawn(self: Any, rid: str, text: str, key: str, **kw: Any) -> Any:
        # ``unpressed_wait_answer``: the prompt's wait elapsed with nobody pressing.
        return HostSpawnDecision(False, DENY_CAUSE_APPROVAL_TIMEOUT)

    monkeypatch.setattr(module, "deliver_spawn_approval", spawn)
    monkeypatch.setattr(module, "_owner_can_answer", lambda d, key: True)
    answer = asyncio.run(module.deliver_owner_question(object(), "abc", "line", KEY))
    assert answer == seam.OWNER_NO_PRESS


def test_a_prompt_the_channel_could_not_show_is_no_surface(flow_ready) -> None:
    _PRESS["answer"] = None
    out = _ask()
    assert out["state"] == flow.REFUSED and out["code"] == flow.NO_APPROVAL_SURFACE


def test_a_channel_with_no_prompt_cannot_ask(flow_ready) -> None:
    seam.clear_channel_delivery_hooks()
    out = _ask()
    assert out["code"] == flow.NO_APPROVAL_SURFACE and _PRESS["asked"] == []


def test_a_yes_on_changed_facts_does_nothing(flow_ready) -> None:
    original = _PRESS["answer"]

    async def moved(
        self: Any, request_id: str, text: str, session_key: str, on_posted: Any = None
    ) -> Any:
        on_posted()
        flow_ready[0]["user"] = "root"
        return original

    globals()["deliver_owner_question"], saved = moved, globals()["deliver_owner_question"]
    try:
        out = _ask()
    finally:
        globals()["deliver_owner_question"] = saved
    assert out["state"] == flow.REFUSED and out["code"] == flow.FACTS_CHANGED
    assert len(flow_ready) == 1


# ── the two channels ──


@pytest.mark.parametrize(
    "module_name,one_time",
    [
        ("kiro_crew.telegram.dispatch.spawn_approval", True),
        ("kiro_crew.discord.transport_dispatch_spawn_approval", None),
    ],
)
def test_each_channel_asks_with_its_spawn_keyboard_under_an_owner_header(
    monkeypatch, module_name, one_time
) -> None:
    import importlib

    module = importlib.import_module(module_name)
    seen: dict[str, Any] = {}

    async def spawn(self: Any, rid: str, text: str, key: str, **kw: Any) -> Optional[bool]:
        seen.update(rid=rid, text=text, key=key, **kw)
        return True

    monkeypatch.setattr(module, "deliver_spawn_approval", spawn)
    monkeypatch.setattr(module, "_owner_can_answer", lambda d, key: True)
    assert asyncio.run(module.deliver_owner_question(object(), "abc", "line", KEY)) is True
    assert seen["rid"] == "owner:abc" and seen["text"] == "line" and seen["key"] == KEY
    assert seen["header"] == module.OWNER_HEADER != module.prompt_heading("")
    assert seen.get("one_time_only") is one_time


def test_a_late_yes_on_the_channel_acts_and_tells_the_asking_chat(flow_ready, monkeypatch) -> None:
    from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS

    rows: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.state.append_and_surface",
        lambda state, slot, role, content, cls="", **kw: rows.append((role, content)),
    )
    slot = SimpleNamespace(_pending_subagent_failures=[])
    monkeypatch.setattr("kiro_crew.dashboard.state._displaying_slot", lambda state, key: slot)

    async def scenario() -> tuple[dict, Any]:
        gate = asyncio.Event()

        async def slow(
            self: Any, request_id: str, text: str, session_key: str, on_posted: Any = None
        ) -> Any:
            on_posted()
            await gate.wait()
            return True

        globals()["deliver_owner_question"], saved = slow, globals()["deliver_owner_question"]
        try:
            state = SimpleNamespace()
            out = await flow.handle(
                state,
                app=APP,
                tool="fleet_attach",
                kind="host.attach",
                args={"destination": "b@box"},
                chat=CHAT,
                wait_secs=DEFAULT_INTERVAL_SECS,
            )
            req = flow.find(state, out["request_id"])
            gate.set()
            await req.pending
            return out, req
        finally:
            globals()["deliver_owner_question"] = saved

    out, req = asyncio.run(scenario())
    assert out["state"] == flow.OWNER_NO_ANSWER
    assert req.answer["state"] == flow.DONE and len(flow_ready) == 2
    ((role, content),) = rows
    (queued,) = slot._pending_subagent_failures
    assert role == "notice" and queued in content
    # The channel's owner prompt is pressed by the machine owner, named by their subject.
    assert queued.startswith("[Owner action] The owner (")
    assert ") said yes on telegram, and it ended after the tool" in queued
    assert f"request {req.id}" in queued and queued.endswith("It was done.")


def test_a_cutover_line_shows_each_path_whole_so_two_worktrees_never_read_alike() -> None:
    from kiro_crew.owner_actions.request_kinds import REQUEST_KINDS

    stem = "/srv/work/" + "a" * 150
    line = REQUEST_KINDS["gateway.cutover"].line
    first = line({"target": stem + "/one", "repository": stem}, "Fleet")
    second = line({"target": stem + "/two", "repository": stem}, "Fleet")
    assert first != second
    assert stem + "/one" in first and stem + "/two" in second
    assert "…" not in first


@pytest.mark.parametrize("posts", [False, True], ids=["post failed", "posted"])
def test_a_tool_that_does_not_wait_hears_asked_only_once_the_prompt_is_posted(
    flow_ready, posts
) -> None:
    async def scenario() -> tuple[dict, list[str]]:
        gate = asyncio.Event()
        events: list[str] = []

        async def ask_slowly(
            self: Any, request_id: str, text: str, session_key: str, on_posted: Any = None
        ) -> Any:
            for _ in range(20):
                await asyncio.sleep(0)  # the post takes some turns of the loop
            events.append("post")
            if not posts:
                return None
            on_posted()
            await gate.wait()
            return False

        globals()["deliver_owner_question"], saved = ask_slowly, globals()["deliver_owner_question"]
        try:
            state = SimpleNamespace()
            out = await flow.handle(
                state,
                app=APP,
                tool="fleet_attach",
                kind="host.attach",
                args={"destination": "b@box"},
                chat=CHAT,
                wait_secs=0,
            )
            events.append("answered")
            gate.set()
            return out, events
        finally:
            globals()["deliver_owner_question"] = saved

    out, events = asyncio.run(scenario())
    assert events == ["post", "answered"]
    if posts:
        assert out["state"] == flow.ASKED
    else:
        assert (out["state"], out["code"]) == (flow.REFUSED, flow.NO_APPROVAL_SURFACE)
