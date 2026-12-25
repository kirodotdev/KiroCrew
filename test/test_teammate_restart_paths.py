"""What sub-agent work keeps through a gateway restart: nothing new is saved for it.

A continuation, or a queued sub-agent row, that comes through a restart reads the
participants list main already saves for the chat that started the run
(``turn_sender.may_hold_teammates``): only the owner there, it keeps the chat's mode;
anyone else, a dropped entry, a list that cannot be read, no chat, or an empty list in a
chat a person (or nobody known) created, and it asks. A chat Crew's automation or a
channel opened, with an empty list, keeps what main gives it.

Every path that can bring a teammate's words to a run with no row of theirs in its chat
adds them to that list before delivery (``deny_override.note_asking``); the table below
runs each through its real route, restarts, and continues.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from teammate_caller import TEAMMATE_INVITE, enable_teammates, publish_teammate
from test_subagent_queued_visibility import _Req
from test_teammate_rights_routes import KEY, _request, _spawn, world  # noqa: F401
from test_trust_yolo_rule_table_children import run_under  # noqa: F401 - fixture

from kiro_crew import subagent_persistence_layout
from kiro_crew.dashboard import deny_override
from kiro_crew.shared_crew import participants, ssm_invites, turn_sender
from kiro_crew.shared_crew.attribution import (
    SLOT_ATTRIBUTION_ATTR,
    attribution_for,
    author_stamp,
)
from kiro_crew.shared_crew.contracts import (
    MESSAGE_AUTHOR_META_KEY,
    ActorContext,
    Principal,
    SessionAttribution,
    Transport,
)
from kiro_crew.shared_crew.identity import ssm_principal
from kiro_crew.shared_crew.owner import owner_principal
from kiro_crew.subagent_parts import admission_surface

TEAMMATE = ssm_principal(TEAMMATE_INVITE, "Sam")
SYSTEM = Principal.system("cron")


@pytest.fixture(autouse=True)
def _admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {TEAMMATE_INVITE: {"secret_sha256": "x"}})


def _actor(principal: Principal) -> ActorContext:
    return ActorContext(principal=principal, request_id="req", transport=Transport.HTTP)


def _wrote(slot: Any, principal: Principal) -> None:
    """A row *principal* wrote in *slot*, noted as the transcript notes it."""
    participants.note_author(slot, {MESSAGE_AUTHOR_META_KEY: author_stamp(principal)})


def _chat(key: str = KEY, *, creator: Principal | None = None, **attrs: Any) -> Any:
    slot = SimpleNamespace(key=key, _dirty=False, **attrs)
    if creator is not None:
        setattr(slot, SLOT_ATTRIBUTION_ATTR, attribution_for(_actor(creator)))
    return slot


def _restarted(slot: Any) -> None:
    """*slot* as a restart reads it back: the participants line the save wrote."""
    saved = {"participants": participants.metadata_value(slot)}
    for attr in (participants.SLOT_PARTICIPANTS_ATTR, participants.SLOT_DROPPED_ATTR):
        if hasattr(slot, attr):
            delattr(slot, attr)
    participants.restore_from_metadata(slot, saved)


def _state(*slots: Any) -> Any:
    by_key = {s.key: s for s in slots}
    state = SimpleNamespace(
        subagents=SimpleNamespace(_agents={}),
        _slots=by_key,
        get_slot=by_key.get,
        owner_id="",
    )
    state.subagents.spawn_dashboard_state = state
    return state


@pytest.fixture
def records(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_persistence_layout, "_SUBAGENTS_DIR", tmp_path)

    def write(agent_id: str, raw: str | None = None, **fields: Any) -> None:
        folder = tmp_path / agent_id
        folder.mkdir()
        (folder / "state.json").write_text(
            json.dumps(fields) if raw is None else raw, encoding="utf-8"
        )

    return write


async def _continued(state: Any, conv_id: str = "r0") -> bool:
    """Whether a continuation of *conv_id* after a restart keeps the chat's mode."""
    for kept in ("_conversation_senders", "_conversations_born"):
        state.subagents.__dict__.pop(kept, None)
    return await deny_override.continuation_senders_known(state, conv_id)


# --- the rule, chat by chat -------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_owner_only_chat_keeps_its_mode_after_a_restart(records) -> None:
    """What most people have: only the owner wrote, so nothing asks."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    records("r1", parent_session="subagent:r0", conversation_key="")
    records("r2", parent_session=KEY, conversation_key="subagent:r0")
    state = _state(chat)
    assert await _continued(state, "r0") is True
    assert await _continued(state, "r1") is True, "a run a sub-agent started reads up"
    assert await _continued(state, "r2") is True, "a later run of the conversation"
    queued = admission_surface._take_spawn_senders(state.subagents, "q", True, "", KEY)
    assert queued == (), "a queued row through a restart"


def _automation_chat() -> Any:
    return _chat("cron:0a1b2c3d", _origin="cron")


def _bot_chat() -> Any:
    return _chat("dashboard:bot-ana", _origin="system")


def _channel_chat() -> Any:
    return _chat("slack:1700000000.000100", channel_origin=True)


def _system_made_chat() -> Any:
    return _chat("dashboard:job-1", creator=SYSTEM)


NO_PERSON_CHATS = [_automation_chat, _bot_chat, _channel_chat, _system_made_chat]
NO_PERSON_IDS = ["cron", "bot", "channel", "system-creator"]


@pytest.mark.asyncio
@pytest.mark.parametrize("make", NO_PERSON_CHATS, ids=NO_PERSON_IDS)
async def test_a_chat_no_person_made_or_wrote_in_keeps_what_main_gives(records, make) -> None:
    chat = make()
    _restarted(chat)
    records("r0", parent_session=chat.key, conversation_key="")
    assert await _continued(_state(chat)) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("make", NO_PERSON_CHATS, ids=NO_PERSON_IDS)
@pytest.mark.parametrize("how", ["writes", "steers", "turn-of-another-chat", "unnamed"])
async def test_a_teammate_in_a_chat_no_person_made_asks_after_a_restart(records, make, how) -> None:
    chat = make()
    if how == "writes":
        _wrote(chat, TEAMMATE)
    elif how == "steers":
        req = _Req(None)
        publish_teammate(req)
        turn_sender.note_teammate(chat, req)
    elif how == "unnamed":
        turn_sender.note_unnamed(chat)  # its list holds nobody named, and still saves it
    else:
        theirs = _chat("dashboard:chat-2", creator=TEAMMATE)
        _wrote(theirs, TEAMMATE)
        turn_sender.note_people_of(chat, theirs)
    _restarted(chat)
    records("r0", parent_session=chat.key, conversation_key="")
    assert await _continued(_state(chat)) is False


@pytest.mark.asyncio
async def test_a_channel_sender_who_is_no_teammate_gets_what_main_gives(
    records, _floor_monkeypatch
) -> None:
    """A channel row's author is Unknown, so it joins no list: the continuation answers as
    with the preview off, which is main's code path, and no wider."""
    chat = _channel_chat()
    participants.note_author(chat, {MESSAGE_AUTHOR_META_KEY: Principal.unknown().to_dict()})
    _restarted(chat)
    records("r0", parent_session=chat.key, conversation_key="")
    on = await _continued(_state(chat))
    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    off = await _continued(_state(chat))
    assert on is off is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make",
    [
        lambda: _chat(creator=owner_principal()),
        lambda: _chat(creator=TEAMMATE),
        lambda: _chat(),
        lambda: _with(_chat(), **{SLOT_ATTRIBUTION_ATTR: SessionAttribution.legacy()}),
    ],
    ids=["owner-made", "teammate-made", "creator-unknown", "before-the-list"],
)
async def test_an_empty_list_in_a_chat_a_person_or_nobody_known_made_asks(records, make) -> None:
    """Someone wrote for the work to exist; the dashboard chat last written before the
    list shipped asks once, until its owner writes again."""
    chat = make()
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is False


def _with(slot: Any, **attrs: Any) -> Any:
    for name, value in attrs.items():
        setattr(slot, name, value)
    return slot


@pytest.mark.asyncio
async def test_a_dropped_entry_or_an_unnamed_one_asks(records) -> None:
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    turn_sender.note_unnamed(chat)
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setup",
    ["unreadable-record", "no-chat", "unreadable-list", "missing-parent-record"],
)
async def test_what_cannot_be_read_asks(records, setup, _floor_monkeypatch) -> None:
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    slots = [chat]
    if setup == "unreadable-record":
        records("r0", raw="{not json")
    elif setup == "no-chat":
        records("r0", parent_session=KEY, conversation_key="")
        slots = []
    elif setup == "unreadable-list":
        records("r0", parent_session=KEY, conversation_key="")

        def broken(_slot):
            raise ValueError("unreadable")

        _floor_monkeypatch.setattr(participants, "ordered", broken)
    else:
        records("r0", parent_session="subagent:gone", conversation_key="")
    assert await _continued(_state(*slots)) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setup", "keeps"),
    [
        ("owner-only", True),
        ("empty", True),
        ("no-chat", True),
        ("unreadable-record", True),
        ("teammate-listed", False),
    ],
)
async def test_with_the_preview_off_only_a_list_naming_a_teammate_asks(
    records, _floor_monkeypatch, setup, keeps
) -> None:
    """Saved work keeps who wrote in it whatever the preview says now: with the preview
    off, a chat whose list names a teammate asks after a restart (main keeps the mode
    there; this is stricter), and everyone who never used Shared Crew sees main's answer."""
    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    chat = _chat(creator=owner_principal())
    if setup == "owner-only":
        _wrote(chat, owner_principal())
    elif setup == "teammate-listed":
        _wrote(chat, owner_principal())
        _wrote(chat, TEAMMATE)
    if setup == "unreadable-record":
        records("r0", raw="{not json")
    else:
        records("r0", parent_session=KEY, conversation_key="")
    _restarted(chat)
    state = _state() if setup == "no-chat" else _state(chat)
    assert await _continued(state) is keeps
    queued = admission_surface._take_spawn_senders(state.subagents, "q", True, "", KEY)
    assert queued == (() if keeps else turn_sender.UNNAMED)
    assert deny_override.teammate_wrote_in_slot(state, chat) is (setup == "teammate-listed")


# --- records a build without this change wrote ------------------------------------


@pytest.mark.asyncio
async def test_a_main_build_record_that_withholds_the_owners_grants_still_does(
    records, monkeypatch
) -> None:
    """A run a non-owner's channel turn reached (``owner_grants_withheld``, no mark): its
    resume after a restart still dispatches withheld and follows no chat mode."""
    from kiro_crew import subagent_restart_resume as resume
    from kiro_crew.messaging import owner_grants

    record = {"id": "r0", "conversation_key": "", "session_id": "s1", "owner_grants_withheld": True}
    records("r0", **record)
    seen: list[tuple[bool, bool, tuple[str, ...]]] = []

    async def _continue(*_a, **_k):
        seen.append(
            (
                owner_grants.DISPATCH_WITHHELD.get(),
                deny_override.SPAWN_FOLLOWS_CHAT_MODE.get(),
                deny_override.SPAWN_SENDERS.get(),
            )
        )
        return SimpleNamespace(id="r1", done=False, error="")

    monkeypatch.setattr(resume, "_refusal", lambda _s: "")
    monkeypatch.setattr("kiro_crew.session_map.session_files_resumable", lambda *_a: True)
    monkeypatch.setattr(resume, "resumes_so_far", lambda *_a, **_k: 0)
    monkeypatch.setattr(resume, "note_resumes", lambda *_a, **_k: True)
    manager = SimpleNamespace(recorded_cwd=lambda _i: "", continue_conversation_async=_continue)
    assert await resume.resume_orphan(manager, "r0", record) == "r1"
    assert seen == [(True, False, ())]


@pytest.mark.asyncio
async def test_an_owner_run_a_teammate_steered_on_a_main_build_ends_as_main_leaves_it(
    records,
) -> None:
    """On main a teammate's steer ends the run's chat mode and saves nothing about it, and
    after a restart the owner's continuation answers as the owner's turn does. Here a
    record of an owner-only chat is read the same way: no wider, and no narrower."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    records("r0", parent_session=KEY, conversation_key="", session_id="s1", cwd="/w")
    for asking_follows in (True, False):
        state = _state(chat)
        known = await deny_override.continuation_senders_known(state, "r0")
        with deny_override.spawn_mode(None, asking_follows and known, ()):
            follows = deny_override.SPAWN_FOLLOWS_CHAT_MODE.get()
            senders = admission_surface._take_spawn_senders(
                state.subagents, "r1", False, "subagent:r0"
            )
        assert (follows, senders) == (asking_follows, ()), "as main: the asking turn decides"


# --- the paths, each through its real route, then a restart -----------------------------


def _owners_chat(state: Any) -> Any:
    """The chat the runs start in: the owner made it and wrote in it."""
    slot = state.get_or_create_slot(KEY.partition(":")[2])
    from kiro_crew.shared_crew.attribution import stamp_creator

    stamp_creator(slot, _actor(owner_principal()))
    _wrote(slot, owner_principal())
    return slot


def _teammates_request(state: Any, agent_id: str = "", **body: Any) -> _Req:
    req = _Req(state, agent_id, body={"parent_session": KEY, **body})
    publish_teammate(req)
    return req


async def _after_restart(state: Any, chat: Any, run_id: str) -> bool:
    _restarted(chat)
    return await _continued(state, run_id)


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_paths_owner_only_first(world) -> None:  # noqa: F811
    """The owner's own spawn, steer, follow-up and continuation note nobody."""
    from kiro_crew.dashboard.handlers import messaging
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    chat = _owners_chat(world)
    run = await _spawn(world)
    run.done = False
    for mode in ("interrupt", "follow_up"):
        await api_spawn_steer(_request(world, run.id, message="go on", mode=mode))
    run.done = True
    resp = await messaging.api_spawn_continue(_request(world, run.id, task="and then"))
    assert resp.status == 200, resp.text
    assert [p["id"] for p in participants.ordered(chat)] == [owner_principal().id]
    assert await _after_restart(world, chat, run.id) is True


async def _steer(state: Any, run: Any, mode: str) -> Any:
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    run.done = False
    return await api_spawn_steer(_teammates_request(state, run.id, message="this", mode=mode))


async def _continue(state: Any, run: Any) -> Any:
    from kiro_crew.dashboard.handlers import messaging

    return await messaging.api_spawn_continue(_teammates_request(state, run.id, task="more"))


async def _spawn_by_api(state: Any, _run: Any) -> Any:
    from kiro_crew.dashboard.handlers import messaging

    return await messaging.api_spawn(_teammates_request(state, task="mine"))


async def _workflow_launch(state: Any, _run: Any) -> Any:
    from kiro_crew.dashboard.workflow_step_mode import launch_on_arrival

    async def handler(_request: Any) -> str:
        return "launched"

    req = _teammates_request(state)
    req.headers["X-Session-Key"] = KEY
    return await launch_on_arrival(handler)(req)


PATHS = {
    "steer": lambda s, r, _m: _steer(s, r, "interrupt"),
    "follow-up": lambda s, r, _m: _steer(s, r, "follow_up"),
    "continuation-by-run-id": lambda s, r, _m: _continue(s, r),
    "spawn-by-api": lambda s, r, _m: _spawn_by_api(s, r),
    "workflow-launch": lambda s, r, _m: _workflow_launch(s, r),
}


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize("path", list(PATHS))
async def test_each_path_notes_the_teammate_and_asks_after_a_restart(
    world, monkeypatch, path  # noqa: F811
) -> None:
    chat = _owners_chat(world)
    run = await _spawn(world)
    resp = await PATHS[path](world, run, monkeypatch)
    assert getattr(resp, "status", 200) != 503, getattr(resp, "text", resp)
    assert deny_override.teammate_wrote_in_slot(world, chat) is True
    assert await _after_restart(world, chat, run.id) is False


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_later_runs_id_reads_the_conversations_chat(world) -> None:  # noqa: F811
    """A continuation keyed on a later run's id (``subagent:r1``) asks too."""
    from kiro_crew.dashboard.handlers import messaging

    chat = _owners_chat(world)
    run = await _spawn(world)
    resp = await messaging.api_spawn_continue(_request(world, run.id, task="owner's"))
    later = json.loads(resp.text)["id"]
    await _steer(world, run, "interrupt")
    assert await _after_restart(world, chat, later) is False


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_another_chats_turn_cannot_reach_the_run(world, monkeypatch) -> None:  # noqa: F811
    """A turn of a chat a teammate wrote in reaches no run of another chat: the run's scope
    refuses it before anything is delivered, so there is nothing to note."""
    from kiro_crew.dashboard.handlers import messaging
    from kiro_crew.dashboard.handlers._shared_member_scope import _MEMBER_SCOPE_KEY, MemberScope

    chat = _owners_chat(world)
    run = await _spawn(world)
    _wrote(world.get_or_create_slot("chat-2"), TEAMMATE)
    monkeypatch.setattr(deny_override, "asking_turn_senders", lambda _r, _s: ("ssm:x",))
    req = _request(world, run.id, task="from chat-2", parent_session="dashboard:chat-2")
    req.headers["X-Session-Key"] = "dashboard:chat-2"
    req[_MEMBER_SCOPE_KEY] = MemberScope("dashboard:chat-2", True, "")
    resp = await messaging.api_spawn_continue(req)
    assert json.loads(resp.text)["code"] == "task_scope_denied"
    assert await _after_restart(world, chat, run.id) is True


def test_a_workflow_run_this_process_did_not_start_follows_nothing() -> None:
    """After a restart a workflow's steps lend no chat mode, teammate or not."""
    from kiro_crew.dashboard.workflow_step_mode import RunLaunches

    launch = RunLaunches(SimpleNamespace()).of_run("wf-1", KEY)
    assert launch.lender is None


@pytest.mark.asyncio
@pytest.mark.parametrize("senders", [(), ("ssm:x",)], ids=["owners-run", "teammates-run"])
async def test_a_workflow_runs_end_reaching_a_chat_is_noted(records, monkeypatch, senders) -> None:
    """The end of a run a teammate's words started reaches the chat's turn as text with no
    row of theirs: it is counted in the chat's list, unnamed, before it starts the turn."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    router = SimpleNamespace(observe_senders=lambda _m: senders)
    monkeypatch.setattr(router_mod, "_ROUTER", router, raising=False)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    kas_workflows._note_observed(chat, "the run ended")
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is (not senders)


@pytest.mark.parametrize("teammate", [False, True], ids=["owner-only", "a-teammate-wrote"])
def test_a_member_queued_in_this_process_rests_on_what_its_spawn_named(teammate) -> None:
    """Before a restart nothing changes: a queued member that named nobody rests on nobody,
    whoever wrote in the chat. Only one nothing was kept for, as after a restart, reads the
    chat's list."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    if teammate:
        _wrote(chat, TEAMMATE)
    state = _state(chat)
    with deny_override.spawn_mode(None, False, ()):
        admission_surface.keep_queued_senders(state.subagents, "q1")  # type: ignore[arg-type]
    take = admission_surface._take_spawn_senders
    assert take(state.subagents, "q1", True, "", KEY) == ()
    left = take(state.subagents, "q2", True, "", KEY)
    assert left == (turn_sender.UNNAMED if teammate else ())


def test_the_dashboard_state_names_itself_to_its_sub_agents(tmp_path) -> None:
    """So a queued run a restart left finds its chat before any spawn carried a row."""
    from chat_test_helpers import _make_state

    manager = SimpleNamespace()
    state = _make_state(tmp_path, subagents=manager)
    assert manager.spawn_dashboard_state is state


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["reply", "question", "control"])
async def test_a_teammates_order_to_a_kiro_workflows_run_is_noted(records, monkeypatch, route):
    """A step reply, a question's answer or a run control from a teammate notes them in
    the run's chat before the router sends it."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)
    seen: list[bool] = []

    async def send(*_a, **_k):
        seen.append(deny_override.teammate_wrote_in_slot(state, chat))
        return None

    router = SimpleNamespace(
        slot_of=lambda _w: KEY,
        _questions={"k1": SimpleNamespace(workflow_id="w1")},
        reply_to_step=send,
        answer_question=send,
        control=send,
        run_row=lambda _w: {},
    )
    monkeypatch.setattr(router_mod, "get_router", lambda: router)
    monkeypatch.setattr(router_mod, "CONTROL_METHODS", {"pause": "pause"}, raising=False)
    monkeypatch.setattr(kas_workflows, "_refusal", _no_refusal)
    monkeypatch.setattr(kas_workflows, "_audit_authorization", lambda *_a: None)

    async def saved(*_a, **_k):
        return True

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence_parts.save_transaction.save_slot_off_loop", saved
    )
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")
    body = {"text": "go", "answers": {"q": "a"}, "action": "pause"}
    req = _Req(state, body=body)
    req.app = {"state": state}
    req.match_info = {"workflow_id": "w1", "node_id": "n1", "key": "k1", "action": "pause"}
    publish_teammate(req)
    handler = {
        "reply": kas_workflows.api_kas_step_reply,
        "question": kas_workflows.api_kas_question_answer,
        "control": kas_workflows.api_kas_run_control,
    }[route]
    resp = await handler(req)
    assert resp.status < 500, resp.text
    assert seen == [True], "noted before the router sent it"
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(state) is False


async def _no_refusal(*_a, **_k):
    return None


@pytest.mark.asyncio
@pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory", "ample_host_free_memory")
async def test_a_hidden_jobs_continuation_asks_and_ends_with_nobody_there(
    run_under,  # noqa: F811
) -> None:
    """Named limit: a hidden job (no chat tab) on Trust, whose sub-agent is continued after
    a restart, asks. With nobody there the card's window closes and the call is declined,
    as an unattended job's is on main, and the run goes on: nothing waits forever."""
    import test_trust_yolo_rule_table_children as harness
    from test_trust_yolo_rule_table import shell

    run = run_under(harness.CRON, "trust", follows=False)
    run.info._spawn_senders = turn_sender.UNNAMED
    run.state._APPROVAL_TIMEOUT = run.state._BACKGROUND_APPROVAL_TIMEOUT_SECS = 0.05
    settled = await run.call(shell(1, "ls", **harness._ROUTED), answer=None)
    assert not settled.approved
    assert len(run.cards) == 1, "it asked once"
    assert run.state._pending_approvals == {}, "and the card is gone"


async def _saved(*_a: Any, **_k: Any) -> bool:
    return True


@pytest.mark.asyncio
async def test_the_senders_read_on_arrival_decide_what_is_noted(monkeypatch) -> None:
    """The asking turn may end while the handler awaits its body: what it read on arrival
    is noted, not the turn running now."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence_parts.save_transaction.save_slot_off_loop", _saved
    )
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")
    monkeypatch.setattr(deny_override, "asking_turn_senders", lambda _r, _s: ())
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)
    req = _Req(state)
    req["internal_auth"] = True
    req.headers["X-Session-Key"] = "subagent:gone"
    assert await deny_override.note_asking(state, req, "", KEY, arrived=("ssm:x",))
    assert deny_override.teammate_wrote_in_slot(state, chat) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [KEY, "slack:1700000000.000100"], ids=["dashboard", "channel"])
async def test_a_teammates_words_to_a_run_of_a_closed_chat_are_not_sent(key) -> None:
    """A closed chat's saved list is read back on reopen without them, so nothing goes."""
    state = _state()
    req = _Req(state)
    publish_teammate(req)
    assert await deny_override.note_asking(state, req, "", key) is False


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize("route", ["spawn", "continue"])
async def test_a_teammates_own_spawn_or_continue_names_them_on_the_run(
    world, route  # noqa: F811
) -> None:
    """Before any restart: a teammate's direct request names them on the run it starts, as
    a steer does (``deny_override.asking_senders``), so the run follows no mode once they
    lose access."""
    from kiro_crew.dashboard.handlers import messaging
    from kiro_crew.testing.wait import async_wait_until

    _owners_chat(world)
    first = await _spawn(world)
    req = _teammates_request(world, first.id, task="mine")
    resp = await (messaging.api_spawn if route == "spawn" else messaging.api_spawn_continue)(req)
    assert resp.status == 200, resp.text
    run_id = json.loads(resp.text)["id"]
    await async_wait_until(
        lambda: world.subagents.get(run_id) is not None, describe=lambda: "the run's record"
    )
    assert world.subagents.get(run_id)._spawn_senders == turn_sender.sender_of(req)


def test_no_route_reads_the_internal_callers_senders_alone() -> None:
    """Spawn, continue, steer, follow-up and retry name who asks through one helper
    (``deny_override.asking_senders``): a route that read only the internal caller's turn
    would drop a teammate's own request."""
    from pathlib import Path

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    readers = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if path.name != "deny_override.py"
        and "asking_turn_senders(" in path.read_text(encoding="utf-8")
    )
    assert readers == []


@pytest.mark.asyncio
async def test_a_dismissed_conversation_forgotten_for_room_reads_its_chat_again(records) -> None:
    """Once the senders kept for a dismissed run are pushed out by newer ones, its
    conversation is no longer known here: a continuation reads its chat's list again."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, TEAMMATE)
    state = _state(chat)
    manager = state.subagents
    manager.__dict__["_conversations_born"] = {"subagent:r0": True}
    records("r0", parent_session=KEY, conversation_key="")
    for n in range(turn_sender.ROW_SENDERS_KEPT + 1):
        run = SimpleNamespace(id=f"r{n}", conversation_key="", _spawn_senders=("ssm:x",))
        kept = manager.__dict__.setdefault("_conversation_senders", {})
        turn_sender.keep_conversation(kept, run, manager.__dict__["_conversations_born"])
    assert "subagent:r0" not in manager.__dict__["_conversation_senders"]
    assert await deny_override.continuation_senders_known(state, "r0") is False


@pytest.mark.parametrize("unnamed", [False, True], ids=["teammate-listed", "owner-only"])
def test_a_workflow_end_adds_no_false_person_where_the_chat_already_asks(
    monkeypatch, unnamed
) -> None:
    """Where the list already names a teammate, the end of their run adds nobody to it,
    so the chat's byline shows only who wrote. An owner-only chat still counts one."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    router = SimpleNamespace(observe_senders=lambda _m: ("ssm:x",))
    monkeypatch.setattr(router_mod, "_ROUTER", router, raising=False)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    if not unnamed:
        _wrote(chat, TEAMMATE)
    kas_workflows._note_observed(chat, "the run ended")
    assert participants.dropped(chat) == (1 if unnamed else 0)


@pytest.mark.asyncio
async def test_an_unnamed_person_in_an_empty_list_outlasts_the_owners_next_row(records) -> None:
    """Empty, then a teammate's words it cannot name, then the owner writes: the chat
    still asks after a restart."""
    chat = _chat(creator=owner_principal())
    turn_sender.note_unnamed(chat)
    _wrote(chat, owner_principal())
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is False


@pytest.mark.asyncio
async def test_with_the_preview_off_the_owners_tailscale_login_is_the_owner(
    records, _floor_monkeypatch
) -> None:
    """With the preview off the owner's own login is not known, and every login Tailscale
    lets in is the owner, as on main: a chat the owner wrote in from their phone keeps its
    mode after a restart. An SSM guest still asks."""
    from kiro_crew.shared_crew.contracts import Provenance
    from kiro_crew.shared_crew.identity import tailnet_principal

    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    phone = tailnet_principal("Owner@Example.com", "phone", Provenance.TAILSCALE_SERVE)
    records("r0", parent_session=KEY, conversation_key="")
    chat = _chat(creator=owner_principal())
    _wrote(chat, phone)
    _restarted(chat)
    assert await _continued(_state(chat)) is True
    _wrote(chat, TEAMMATE)
    _restarted(chat)
    assert await _continued(_state(chat)) is False


@pytest.mark.asyncio
async def test_an_unnamed_person_next_to_a_tailscale_teammate_outlasts_the_preview(
    records, _floor_monkeypatch
) -> None:
    """A list that names only a Tailscale login still takes the unnamed mark: with the
    preview off that login reads as the owner, and the chat must still ask."""
    from kiro_crew.shared_crew.contracts import Provenance
    from kiro_crew.shared_crew.identity import tailnet_principal

    chat = _chat(creator=owner_principal())
    _wrote(chat, tailnet_principal("ana@example.com", "laptop", Provenance.TAILSCALE_SERVE))
    turn_sender.note_unnamed(chat)
    _restarted(chat)
    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is False
