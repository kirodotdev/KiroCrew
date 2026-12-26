"""What sub-agent work keeps through a gateway restart: nothing new is saved for it.

A continuation, or a queued sub-agent row, that comes through a restart reads the
participants list main already saves for the chat that started the run
(``turn_sender.may_hold_teammates``): anyone besides the owner, a dropped or unnamed
entry, or a list that cannot be read, and it asks. Only the owner, an empty list, no list
or no chat keeps what main gives it.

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
    principal_id_for,
)
from kiro_crew.shared_crew.identity import ssm_principal
from kiro_crew.shared_crew.owner import owner_principal
from kiro_crew.subagent_parts import admission_surface

#: Spawned runs start whatever the host has free: the admission gate reads a pinned host.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")

TEAMMATE = ssm_principal(TEAMMATE_INVITE, "Sam")
#: How ``turn_sender.sender_of`` names them.
TEAMMATE_SENDER = f"{TEAMMATE.provider}:{TEAMMATE.subject}"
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
@pytest.mark.parametrize("how", ["writes", "steers", "turn-of-another-chat", "by-id"])
async def test_a_teammate_in_a_chat_no_person_made_asks_after_a_restart(records, make, how) -> None:
    chat = make()
    if how == "writes":
        _wrote(chat, TEAMMATE)
    elif how == "steers":
        req = _Req(None)
        publish_teammate(req)
        turn_sender.note_teammate(chat, req)
    elif how == "by-id":
        assert turn_sender.note_senders(chat, (TEAMMATE_SENDER,))  # a workflow end's senders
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
async def test_an_empty_list_answers_as_on_main(records, make) -> None:
    """Whoever made the chat, an empty list names nobody: the continuation keeps the mode,
    as on main. A chat from before the list shipped, where a teammate once wrote, does too,
    as on main."""
    chat = make()
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is True


def _with(slot: Any, **attrs: Any) -> Any:
    for name, value in attrs.items():
        setattr(slot, name, value)
    return slot


@pytest.mark.asyncio
async def test_a_dropped_entry_or_one_named_by_id_asks(records) -> None:
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    assert turn_sender.note_senders(chat, (TEAMMATE_SENDER,))
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setup",
    ["unreadable-record", "no-chat", "unreadable-list", "missing-parent-record"],
)
async def test_only_an_unreadable_list_asks_where_nothing_is_named(
    records, setup, _floor_monkeypatch
) -> None:
    """A list or a run record that cannot be read may hide a teammate, so it asks. No
    chat, or a record missing on the way, names no list at all: as on main."""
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
    assert await _continued(_state(*slots)) is (setup in ("no-chat", "missing-parent-record"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setup", "keeps"),
    [
        ("owner-only", True),
        ("empty", True),
        ("no-chat", True),
        ("unreadable-record", False),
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
    # A chat this process does not hold is unknown to a queued member: only a
    # continuation reads its saved list (off the loop).
    unknown = setup in ("teammate-listed", "no-chat")
    assert queued == (turn_sender.UNNAMED if unknown else ())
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
    row of theirs: they are added to the chat's list by id before it starts the turn."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    router = SimpleNamespace(observe_senders=lambda _m: senders)
    monkeypatch.setattr(router_mod, "_ROUTER", router, raising=False)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    assert kas_workflows._note_observed(chat, "the run ended") is True
    named = {principal_id_for("ssm", "crew", "x")} if senders else set()
    assert named <= set(participants._dropped(chat)[0])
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
        holds_run=lambda _w: True,
    )
    monkeypatch.setattr(router_mod, "get_router", lambda: router)
    monkeypatch.setattr(router_mod, "CONTROL_METHODS", {"pause": "pause"}, raising=False)
    monkeypatch.setattr(kas_workflows, "_refusal", _no_refusal)
    monkeypatch.setattr(kas_workflows, "_audit_authorization", lambda *_a: None)

    async def saved(*_a, **_k):
        return True

    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", saved)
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


async def _saved(*_a: Any, **_k: Any) -> bool:
    return True


@pytest.mark.asyncio
async def test_the_senders_read_on_arrival_decide_what_is_noted(monkeypatch) -> None:
    """The asking turn may end while the handler awaits its body: what it read on arrival
    is noted, not the turn running now."""
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", _saved)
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
@pytest.mark.parametrize(
    "key",
    [KEY, "slack:1700000000.000100", "cron:0a1b2c3d"],
    ids=["dashboard", "channel", "hidden-job"],
)
async def test_a_teammates_words_to_a_run_of_a_closed_chat_or_none_are_not_sent(key) -> None:
    """A closed chat's saved list is read back on reopen without them, and a run with no
    chat (a hidden scheduled job's) has no list: nothing goes, so a hidden job never asks."""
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
    conversation is unknown here: a continuation reads its chat's list again."""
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
    so the chat's byline shows only who wrote. An owner-only chat adds them by id."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    router = SimpleNamespace(observe_senders=lambda _m: (TEAMMATE_SENDER,))
    monkeypatch.setattr(router_mod, "_ROUTER", router, raising=False)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    if not unnamed:
        _wrote(chat, TEAMMATE)
    kas_workflows._note_observed(chat, "the run ended")
    assert participants.dropped(chat) == (1 if unnamed else 0)


@pytest.mark.asyncio
async def test_a_person_named_by_id_in_an_empty_list_outlasts_the_owners_next_row(
    records,
) -> None:
    """Empty, then a teammate named by id, then the owner writes: the chat still asks
    after a restart."""
    chat = _chat(creator=owner_principal())
    assert turn_sender.note_senders(chat, (TEAMMATE_SENDER,))
    _wrote(chat, owner_principal())
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is False


@pytest.mark.asyncio
async def test_with_the_preview_off_the_owners_tailscale_login_is_the_owner(
    records, _floor_monkeypatch, monkeypatch
) -> None:
    """With the preview off the config's ``allowed_logins`` lets the owner in over
    Tailscale, as on main: a chat the owner wrote in from their phone keeps its mode after
    a restart. An SSM guest still asks."""
    from kiro_crew.shared_crew.contracts import Provenance
    from kiro_crew.shared_crew.identity import tailnet_principal

    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "0")
    _allowed_logins(monkeypatch, ("owner@example.com",))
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
async def test_a_person_named_by_id_next_to_the_owners_tailscale_login_asks(
    records, _floor_monkeypatch, monkeypatch
) -> None:
    """With the preview off the owner's configured Tailscale login reads as the owner;
    a teammate named by id beside it still makes the chat ask."""
    from kiro_crew.shared_crew.contracts import Provenance
    from kiro_crew.shared_crew.identity import tailnet_principal

    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "0")
    _allowed_logins(monkeypatch, ("owner@example.com",))
    chat = _chat(creator=owner_principal())
    _wrote(chat, tailnet_principal("owner@example.com", "phone", Provenance.TAILSCALE_SERVE))
    assert turn_sender.note_senders(chat, (TEAMMATE_SENDER,))
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is False


def _allowed_logins(monkeypatch, logins: tuple[str, ...]) -> None:
    """The config's ``dashboard.tailscale.allowed_logins``, as the gateway holds it: in the
    config watcher's snapshot."""
    from kiro_crew.config import live

    tailscale = SimpleNamespace(allowed_logins=list(logins))
    cfg = SimpleNamespace(dashboard=SimpleNamespace(tailscale=tailscale))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


def test_the_owners_tailscale_login_is_read_from_memory(_floor_monkeypatch, monkeypatch) -> None:
    """The turn check runs on the event loop: it reads the watcher's snapshot, never the
    config files, so a stalled config mount stalls no chat."""
    from kiro_crew.config import load_memo
    from kiro_crew.config.loader_config import KiroCrewConfig
    from kiro_crew.shared_crew.contracts import Provenance
    from kiro_crew.shared_crew.identity import tailnet_principal

    def no_file(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("read the config files on the loop")

    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "0")
    monkeypatch.setattr(load_memo, "memoized", no_file)
    monkeypatch.setattr(KiroCrewConfig, "load", no_file)
    _allowed_logins(monkeypatch, ("owner@example.com",))
    chat = _chat(creator=owner_principal())
    _wrote(chat, tailnet_principal("owner@example.com", "phone", Provenance.TAILSCALE_SERVE))
    assert turn_sender.may_hold_teammates(chat, owner_principal().id) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("listed", "keeps"), [(True, True), (False, False)])
async def test_with_the_preview_off_only_a_configured_tailscale_login_is_the_owner(
    records, _floor_monkeypatch, monkeypatch, listed, keeps
) -> None:
    """The owner's phone login, which the config lets in as on main, keeps the mode; a
    Tailscale login the config does not name (a removed teammate's) asks."""
    from kiro_crew.shared_crew.contracts import Provenance
    from kiro_crew.shared_crew.identity import tailnet_principal

    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "0")
    _allowed_logins(monkeypatch, ("Owner@Example.com",) if listed else ("other@example.com",))
    chat = _chat(creator=owner_principal())
    _wrote(chat, tailnet_principal("owner@example.com", "phone", Provenance.TAILSCALE_SERVE))
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is keeps


@pytest.mark.asyncio
async def test_with_the_preview_off_a_relay_teammates_words_are_still_noted(
    _floor_monkeypatch, monkeypatch
) -> None:
    """A Kiro relay teammate is let in whatever the preview says, so their steer is noted
    in the run's chat before it goes."""
    from teammate_caller import publish_relay_teammate

    _floor_monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", _saved)
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")
    monkeypatch.setattr(turn_sender, "sender_of", lambda _r: ("kiro:ana",))
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)
    req = _Req(state)
    publish_relay_teammate(req)
    assert await deny_override.note_asking(state, req, "", KEY)
    assert [p["id"] for p in participants.ordered(chat)] != [owner_principal().id]


@pytest.mark.asyncio
async def test_continuation_lookups_keep_the_conversation_memory_bounded(records) -> None:
    """Each continuation of a conversation this process did not start reads its chat once
    and keeps the answer; that memory stays within its bound."""
    state = _state(_chat(creator=owner_principal()))
    for n in range(turn_sender.ROW_SENDERS_KEPT + 5):
        await deny_override.continuation_senders_known(state, f"gone{n}")
    kept = state.subagents.__dict__["_conversation_senders"]
    assert len(kept) <= turn_sender.ROW_SENDERS_KEPT


class _Log:
    """A saved-chat store answering ``get_metadata_status`` for one session."""

    def __init__(self, meta: dict, readable: bool = True) -> None:
        self.meta, self.readable = meta, readable

    def get_metadata_status(self, _key: str) -> tuple[dict, bool]:
        return self.meta, self.readable


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "keeps"),
    [("teammate", False), ("owner", True), ("unreadable", False), ("none", True)],
)
async def test_a_closed_chats_saved_list_decides_after_a_restart(records, saved, keeps) -> None:
    """A chat with no live slot is read from its saved line, as a reopen reads it."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    if saved == "teammate":
        _wrote(chat, TEAMMATE)
    meta = {"participants": participants.metadata_value(chat)} if saved != "none" else {}
    state = _state()
    state.conversation_log = _Log(meta, readable=saved != "unreadable")
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(state) is keeps


@pytest.mark.parametrize(
    "raw",
    [{"entries": {"not": "a list"}}, {"entries": [{"principal": "garbled"}]}, "garbled"],
    ids=["entries-not-a-list", "an-entry-unreadable", "not-an-object"],
)
def test_a_saved_list_that_cannot_be_read_whole_counts_someone(raw) -> None:
    """Restored, it is not an empty list: one person nobody can name is counted."""
    chat = _chat(creator=owner_principal())
    participants.restore_from_metadata(chat, {"participants": raw})
    assert turn_sender.may_hold_teammates(chat) is True
    empty = _chat(creator=owner_principal())
    participants.restore_from_metadata(empty, {})
    assert turn_sender.may_hold_teammates(empty) is False


@pytest.mark.asyncio
async def test_a_teammates_workflow_launch_from_no_chat_is_refused() -> None:
    """A launch that names no chat could be noted nowhere, so it does not start."""
    from kiro_crew.dashboard.workflow_step_mode import launch_on_arrival

    ran: list[bool] = []

    async def handler(_request: Any) -> str:
        ran.append(True)
        return "launched"

    state = _state()
    req = _Req(state)
    req.app = {"state": state}
    publish_teammate(req)
    resp = await launch_on_arrival(handler)(req)
    assert ran == [] and getattr(resp, "status", 200) == 503


def _saves(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", _saved)
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")


def _runs_started_from(monkeypatch, origins: dict[str, str]) -> None:
    """Workflow runs this process started, each from the session *origins* names."""
    from kiro_crew.apps.app_workflows import _step_run_id, is_step_session_key
    from kiro_crew.dashboard import workflow_step_mode

    def launch(key: str, state: Any = None) -> Any:
        if not is_step_session_key(key):
            return None
        return workflow_step_mode.RunLaunch(state, origins.get(_step_run_id(key), key))

    monkeypatch.setattr(workflow_step_mode, "step_launch", launch)


@pytest.mark.asyncio
@pytest.mark.parametrize(("known", "sent"), [(True, True), (False, False)])
async def test_a_teammates_words_from_a_workflow_step_are_noted_in_the_runs_chat(
    monkeypatch, known, sent
) -> None:
    """A step's session has no chat of its own: the words are noted in the chat its run
    started from, and refused for a run this process does not know."""
    _saves(monkeypatch)
    _runs_started_from(monkeypatch, {"run-1": KEY} if known else {})
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)
    req = _Req(state)
    publish_teammate(req)
    req.headers["X-Session-Key"] = "wf:run-1:0"
    assert await deny_override.note_asking(state, req, "", "wf:run-1:0") is sent
    assert deny_override.teammate_wrote_in_slot(state, chat) is sent


@pytest.mark.asyncio
async def test_a_teammates_rerun_is_noted_in_the_prior_runs_chat(monkeypatch) -> None:
    """A rerun from the workflows page reports to the prior run's chat, so it is noted
    there and goes, though the page names no chat."""
    from kiro_crew.dashboard.handlers.workflows import _rerun_chat
    from kiro_crew.dashboard.workflow_step_mode import launch_on_arrival

    _saves(monkeypatch)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)
    prior = SimpleNamespace(session_key=KEY)
    state.workflow_service = SimpleNamespace(registry={"run-1": prior})
    ran: list[bool] = []

    async def handler(_request: Any) -> str:
        ran.append(True)
        return "launched"

    req = _Req(state)
    req.app = {"state": state}
    req.match_info = {"run_id": "run-1"}
    publish_teammate(req)
    assert await launch_on_arrival(handler, noted=_rerun_chat)(req) == "launched"
    assert ran == [True]
    assert deny_override.teammate_wrote_in_slot(state, chat) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "goes"), [("pause", True), ("resume", False)])
async def test_a_teammate_can_still_stop_a_kiro_workflows_run_whose_chat_is_closed(
    monkeypatch, action, goes
) -> None:
    """Stopping carries no words once its reason is dropped; resuming restarts work and
    stays refused."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    sent: list[Any] = []

    async def control(_w, act, reason, **_k):
        sent.append((act, reason))

    router = SimpleNamespace(
        slot_of=lambda _w: KEY, control=control, run_row=lambda _w: {}, holds_run=lambda _w: True
    )
    monkeypatch.setattr(router_mod, "get_router", lambda: router)
    monkeypatch.setattr(kas_workflows, "_refusal", _no_refusal)
    monkeypatch.setattr(kas_workflows, "_audit_authorization", lambda *_a: None)
    state = _state()
    req = _Req(state, body={"reason": "stop it now"})
    req.app = {"state": state}
    req.match_info = {"workflow_id": "w1", "action": action}
    publish_teammate(req)
    resp = await kas_workflows.api_kas_run_control(req)
    assert (resp.status < 500) is goes, resp.text
    assert sent == ([(action, None)] if goes else [])


@pytest.mark.asyncio
async def test_words_nobody_can_name_are_refused(monkeypatch) -> None:
    """Senders read back with nobody named (``turn_sender.UNNAMED``) can be noted
    nowhere by name, so the words do not go."""
    _saves(monkeypatch)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)
    req = _Req(state)
    req["internal_auth"] = True
    assert not await deny_override.note_asking(state, req, "", KEY, arrived=turn_sender.UNNAMED)
    assert participants.dropped(chat) == 0


@pytest.mark.asyncio
async def test_a_teammate_whose_chat_has_no_list_is_noted_by_id(monkeypatch) -> None:
    """The asking turn's chat holds nobody named (or is gone), but the senders read on
    arrival name them: they are added by id."""
    _saves(monkeypatch)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)
    req = _Req(state)
    req["internal_auth"] = True
    req.headers["X-Session-Key"] = "subagent:gone"
    assert await deny_override.note_asking(state, req, "", KEY, arrived=(TEAMMATE_SENDER,))
    assert participants._dropped(chat) == ([TEAMMATE.id], 0)


def test_a_sender_is_named_by_the_id_its_principal_has() -> None:
    """``note_senders`` turns ``sender_of``'s name into the list's own id."""
    req = _Req(None)
    publish_teammate(req)
    assert turn_sender.sender_of(req) == (TEAMMATE_SENDER,)
    chat = _chat(creator=owner_principal())
    assert turn_sender.note_senders(chat, turn_sender.sender_of(req))
    assert participants._dropped(chat) == ([TEAMMATE.id], 0)
    assert turn_sender.note_senders(chat, ("nobody-knows:x",)) is False


@pytest.mark.asyncio
async def test_a_teammate_who_cannot_be_written_to_the_list_is_refused(monkeypatch) -> None:
    _saves(monkeypatch)

    def broken(*_a: Any, **_k: Any) -> None:
        raise ValueError("unwritable")

    monkeypatch.setattr(participants, "note_author", broken)
    chat = _chat(creator=owner_principal())
    state = _state(chat)
    req = _Req(state)
    publish_teammate(req)
    assert not await deny_override.note_asking(state, req, "", KEY)


def test_a_workflow_end_whose_senders_nobody_can_name_is_refused(monkeypatch) -> None:
    """Its observe turn does not start: the words could be noted nowhere by name."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    taken: list[str] = []
    router = SimpleNamespace(
        observe_senders=lambda _m: turn_sender.UNNAMED,
        observe_token=lambda _m: "t1",
        take_observe=lambda key, token: taken.append(token),
    )
    monkeypatch.setattr(router_mod, "_ROUTER", router, raising=False)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    assert kas_workflows._note_observed(chat, "the run ended") is False
    started: list[str] = []
    chat.enqueue_or_run_prompt = lambda *a, **k: started.append("x") or True
    state = _state(chat)
    state.push_slots_update = lambda: None
    start = kas_workflows.observe_turn_starter(state)
    assert start(KEY, "the run ended") is False
    assert started == []


def _full_list(chat: Any) -> None:
    """A chat whose kept ids are full: past 32 entries and 256 dropped ids."""
    ids = [principal_id_for("ssm", "crew", f"n{i}") for i in range(participants.MAX_DROPPED_IDS)]
    participants._store(chat, list(participants._entries(chat)), ids, 0)


@pytest.mark.asyncio
async def test_a_sender_past_a_full_list_is_counted_and_their_words_go(records) -> None:
    """A big team can fill the kept ids: the next sender adds to the plain count, the
    words go, and the chat asks after a restart."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    _full_list(chat)
    assert turn_sender.note_senders(chat, (TEAMMATE_SENDER,)) is True
    assert participants._dropped(chat)[1] == 1
    _restarted(chat)
    records("r0", parent_session=KEY, conversation_key="")
    assert await _continued(_state(chat)) is False


@pytest.mark.asyncio
async def test_a_source_chat_past_its_kept_ids_passes_its_count_on(monkeypatch) -> None:
    """The asking turn's chat counts people past its kept ids: the words go, and the run's
    chat counts them too, once. (A sender counted with no id is counted again when they
    come back, as ``participants.MAX_DROPPED_IDS`` says.)"""
    _saves(monkeypatch)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    source = _chat("dashboard:chat-2", creator=owner_principal())
    _full_list(source)
    participants._store(
        source, list(participants._entries(source)), participants._dropped(source)[0], 3
    )
    assert turn_sender.note_people_of(chat, source, (TEAMMATE_SENDER,)) is True
    ids, more = participants._dropped(chat)
    assert len(ids) == participants.MAX_DROPPED_IDS and more == 3 + 1
    assert turn_sender.note_people_of(chat, source, ()) is True
    assert participants._dropped(chat)[1] == 3 + 1, "the source's count is not added twice"


def test_a_busy_chat_still_marks_its_turn_when_the_ends_senders_cannot_be_named(
    monkeypatch,
) -> None:
    """Kiro Agent folds the run's end into the running turn whatever is refused here, so
    that turn still takes the run's origin; no observe turn starts."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    router = SimpleNamespace(observe_senders=lambda _m: turn_sender.UNNAMED)
    monkeypatch.setattr(router_mod, "_ROUTER", router, raising=False)
    marked: list[str] = []
    monkeypatch.setattr(kas_workflows, "_mark_running_turn", lambda s, m: marked.append(m))
    monkeypatch.setattr(kas_workflows, "_busy_or_paused", lambda _s: True)
    chat = _chat(creator=owner_principal())
    started: list[str] = []
    chat.enqueue_or_run_prompt = lambda *a, **k: started.append("x") or True
    state = _state(chat)
    state.push_slots_update = lambda: None
    assert kas_workflows.observe_turn_starter(state)(KEY, "the run ended") is False
    assert marked == ["the run ended"] and started == []


@pytest.mark.parametrize(("sender", "named"), [(TEAMMATE_SENDER, True), ("nobody:x", False)])
def test_a_turn_of_the_same_chat_still_names_its_senders(sender, named) -> None:
    """Words of a chat's own turn reaching its own run: nothing to copy, but a sender the
    list lacks is still added, and one nobody can name is refused."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    assert turn_sender.note_people_of(chat, chat, (sender,)) is named
    assert (TEAMMATE.id in participants._dropped(chat)[0]) is (sender == TEAMMATE_SENDER)


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize("mode", ["interrupt", "follow_up"])
async def test_a_steer_to_a_finished_run_notes_nobody(world, mode) -> None:  # noqa: F811
    """The run takes no text once it ended: the steer is refused and the chat's list
    stays the owner's alone."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    chat = _owners_chat(world)
    run = await _spawn(world)
    run.done = True
    resp = await api_spawn_steer(_teammates_request(world, run.id, message="late", mode=mode))
    assert resp.status == 409, resp.text
    assert deny_override.teammate_wrote_in_slot(world, chat) is False


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize("route", ["steer", "follow-up", "continue"])
async def test_a_teammates_words_to_an_unknown_run_get_the_routes_own_answer(
    world, route  # noqa: F811
) -> None:
    """A stale id is answered as the route answers it (a steer's 404, a continuation's
    refusal), not as a chat that could not be saved, and notes nobody."""
    from kiro_crew.dashboard.handlers import messaging
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    chat = _owners_chat(world)
    if route == "continue":
        resp = await messaging.api_spawn_continue(_teammates_request(world, "gone1", task="x"))
    else:
        mode = "interrupt" if route == "steer" else "follow_up"
        resp = await api_spawn_steer(_teammates_request(world, "gone1", message="x", mode=mode))
    assert resp.status == (400 if route == "continue" else 404), resp.text
    assert deny_override.teammate_wrote_in_slot(world, chat) is False


def _kas_router(monkeypatch, **fields: Any) -> Any:
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows import router as router_mod

    router = SimpleNamespace(**fields)
    monkeypatch.setattr(router_mod, "get_router", lambda: router)
    monkeypatch.setattr(router_mod, "_ROUTER", router, raising=False)
    monkeypatch.setattr(kas_workflows, "_refusal", _no_refusal)
    monkeypatch.setattr(kas_workflows, "_audit_authorization", lambda *_a: None)
    return router


@pytest.mark.asyncio
async def test_a_second_answer_to_an_answered_question_gets_the_routers_409(monkeypatch) -> None:
    """No question waits under the key: nothing is noted, and the router says so."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows.router import KasWorkflowError

    async def answered(*_a, **_k):
        raise KasWorkflowError("this question is no longer waiting")

    _kas_router(monkeypatch, _questions={}, answer_question=answered)
    state = _state()
    req = _Req(state, body={"answers": {"q": "a"}})
    req.app = {"state": state}
    req.match_info = {"key": "k1"}
    publish_teammate(req)
    resp = await kas_workflows.api_kas_question_answer(req)
    assert resp.status == 409, resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["reply", "control", "retry"])
async def test_words_to_a_kiro_workflows_run_nobody_knows_get_the_routers_409(
    monkeypatch, route
) -> None:
    """A run the router does not hold is refused by the router, not as a chat that could
    not be saved."""
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.kas_workflows.router import KasWorkflowError

    async def unknown(*_a, **_k):
        raise KasWorkflowError("no such run")

    _kas_router(
        monkeypatch,
        slot_of=lambda _w: None,
        run_row=lambda _w: None,
        holds_run=lambda _w: False,
        reply_to_step=unknown,
        control=unknown,
        retry=unknown,
    )
    monkeypatch.setattr(
        "kiro_crew.kas_workflows.router.CONTROL_METHODS", {"resume": "resume"}, raising=False
    )
    state = _state()
    req = _Req(state, body={"text": "go"})
    req.app = {"state": state}
    req.match_info = {"workflow_id": "gone", "node_id": "n1", "action": "resume"}
    publish_teammate(req)
    handler = {
        "reply": kas_workflows.api_kas_step_reply,
        "control": kas_workflows.api_kas_run_control,
        "retry": kas_workflows.api_kas_run_retry,
    }[route]
    resp = await handler(req)
    assert resp.status == 409, resp.text


@pytest.mark.asyncio
async def test_a_teammate_revoked_while_their_note_saves_is_refused(monkeypatch) -> None:
    """Their access was checked before the note; a revoke while it saved ends it before
    the words go (``deny_override.note_or_refusal``)."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)

    async def saved_then_revoked(*_a: Any, **_k: Any) -> bool:
        ssm_invites._cache.pop(TEAMMATE_INVITE)  # type: ignore[union-attr]
        return True

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence.save_slot_off_loop",
        saved_then_revoked,
    )
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")
    req = _Req(state)
    publish_teammate(req)
    resp = await deny_override.note_or_refusal(state, req, "", KEY)
    assert resp is not None and resp.status == 403


@pytest.mark.asyncio
async def test_a_driven_run_with_no_row_is_still_noted(monkeypatch) -> None:
    """A run the router drives but holds no display row for is a run: its words are
    noted (here: refused, its chat being closed), never delivered unnoted."""
    from kiro_crew.dashboard.handlers import kas_workflows

    sent: list[Any] = []

    async def control(*a: Any, **_k: Any) -> None:
        sent.append(a)

    _kas_router(
        monkeypatch,
        slot_of=lambda _w: None,
        run_row=lambda _w: None,
        holds_run=lambda _w: True,
        control=control,
    )
    monkeypatch.setattr(
        "kiro_crew.kas_workflows.router.CONTROL_METHODS", {"resume": "resume"}, raising=False
    )
    state = _state()
    req = _Req(state, body={})
    req.app = {"state": state}
    req.match_info = {"workflow_id": "w1", "action": "resume"}
    publish_teammate(req)
    resp = await kas_workflows.api_kas_run_control(req)
    assert resp.status == 503 and sent == []


@pytest.mark.asyncio
async def test_a_revoke_during_a_failed_save_still_refuses_the_teammate(monkeypatch) -> None:
    """The revoke wins over the save's failure, so no stop goes through with its reason
    dropped for someone whose access ended."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)

    async def failed_then_revoked(*_a: Any, **_k: Any) -> bool:
        ssm_invites._cache.pop(TEAMMATE_INVITE)  # type: ignore[union-attr]
        return False

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence.save_slot_off_loop",
        failed_then_revoked,
    )
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "h")
    req = _Req(state)
    publish_teammate(req)
    resp = await deny_override.note_or_refusal(state, req, "", KEY)
    assert resp is not None and resp.status == 403


@pytest.mark.asyncio
async def test_a_rerun_of_a_run_nobody_holds_notes_nobody(monkeypatch) -> None:
    """No prior run: the handler answers its own not-found, and no chat is noted."""
    from kiro_crew.dashboard.handlers.workflows import _rerun_chat
    from kiro_crew.dashboard.workflow_step_mode import launch_on_arrival

    _saves(monkeypatch)
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    state = _state(chat)
    state.workflow_service = SimpleNamespace(registry={})

    async def handler(_request: Any) -> str:
        return "not found"

    req = _Req(state)
    req.app = {"state": state}
    req.match_info = {"run_id": "gone"}
    req.headers["X-Session-Key"] = KEY
    publish_teammate(req)
    assert await launch_on_arrival(handler, noted=_rerun_chat)(req) == "not found"
    assert deny_override.teammate_wrote_in_slot(state, chat) is False


def test_an_unreadable_entry_is_still_counted_after_the_next_save() -> None:
    """It is counted as one more dropped person, which the saved list keeps."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    value = participants.metadata_value(chat)
    assert value is not None
    value["entries"].append({"principal": "garbled"})
    restored = _chat(creator=owner_principal())
    participants.restore_from_metadata(restored, {"participants": value})
    again = _chat(creator=owner_principal())
    participants.restore_from_metadata(
        again, {"participants": participants.metadata_value(restored)}
    )
    assert turn_sender.may_hold_teammates(again) is True


@pytest.mark.asyncio
async def test_a_tool_grant_revoked_while_it_waits_for_the_file_lock_writes_nothing(
    tmp_path, monkeypatch
) -> None:
    """The one grant writer (a card's Always allow, the Settings list) asks the recheck
    under the config file's lock, after the wait another process's lock costs it."""
    from kiro_crew.config import loader
    from kiro_crew.dashboard import always_allow_tool

    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    real = loader.update_config_locked

    def revoked_while_waiting(*args: Any, **kwargs: Any) -> Any:
        ssm_invites._cache.pop(TEAMMATE_INVITE, None)  # type: ignore[union-attr]
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "config_path", lambda: path)
    monkeypatch.setattr(loader, "update_config_locked", revoked_while_waiting)
    req = _Req(_state())
    publish_teammate(req)
    resp = await always_allow_tool.save_grant(req, "@srv/tool", add=True, operation="x")
    assert resp is not None and resp.status == 403
    assert "@srv/tool" not in path.read_text(encoding="utf-8")


def _a_pending_move(monkeypatch) -> list[dict]:
    """The old-YOLO move recorded and not run yet; returns what the disk is given."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import yolo_migration

    disk: list[dict] = []

    def commit(_rec, _kind, body, **kw):
        disk.append(body() or {})
        kw["publish"]()
        return True

    monkeypatch.setattr(kept_grants, "boot_verdict", lambda: "")
    monkeypatch.setattr(kept_grants, "read_record", lambda *_a: {"apply": True, "notice": False})
    monkeypatch.setattr(kept_grants, "commit_then_publish", commit)
    for name, value in (("_cached", None), ("_pressed", False), ("_drop_unsaved", False)):
        monkeypatch.setattr(yolo_migration, name, value)
    return disk


@pytest.mark.parametrize("refused", [True, False], ids=["refused", "saved"])
def test_a_save_refused_after_the_drop_puts_the_old_yolo_move_back(monkeypatch, refused) -> None:
    """A teammate's save refused after it dropped the move leaves the move as it was;
    a save that landed keeps it dropped."""
    from kiro_crew.dashboard import yolo_migration

    _a_pending_move(monkeypatch)
    undo: list = []
    assert yolo_migration.cancel(still=lambda: True, undo=undo) is True
    assert yolo_migration.pending() is False
    if refused:
        assert yolo_migration.restore(undo) is True
    assert yolo_migration.pending() is refused
    assert yolo_migration._pressed is not refused


def test_a_dropped_move_changed_since_is_not_put_back(monkeypatch) -> None:
    """Another press (or a mark, a dismiss) after the drop is newer: it stands."""
    from kiro_crew.dashboard import yolo_migration

    _a_pending_move(monkeypatch)
    undo: list = []
    assert yolo_migration.cancel(still=lambda: True, undo=undo) is True
    assert yolo_migration.cancel() is True  # the owner's own press meanwhile
    assert yolo_migration.restore(undo) is False
    assert yolo_migration.pending() is False


def test_a_refused_press_drops_no_old_yolo_move(monkeypatch) -> None:
    """The old-YOLO move's drop asks a teammate's recheck under its own lock: a press
    refused there leaves the move as it was."""
    from kiro_crew.dashboard import yolo_migration

    wrote: list[bool] = []
    monkeypatch.setattr(yolo_migration, "_read", lambda: {"apply": True, "notice": True})
    monkeypatch.setattr(yolo_migration, "_write_held", lambda *a: wrote.append(a) or True)
    monkeypatch.setattr(yolo_migration, "_pressed", False)
    assert yolo_migration.cancel(still=lambda: False) is None
    assert wrote == [] and yolo_migration._pressed is False
    assert yolo_migration.cancel(still=lambda: True) is True
    assert wrote == [(False, False)]


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_retry_cancelled_while_noting_its_sender_admits_no_child(
    world, monkeypatch  # noqa: F811
) -> None:
    """The note is saved before the child is admitted: a cancel while it is saved leaves
    no admitted child charged to the parent's initiator."""
    import asyncio

    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_retry
    from kiro_crew.shared_crew import admission_entry

    _owners_chat(world)
    run = await _spawn(world)
    run.error, run.done = "boom", True
    admitted: list[str] = []

    async def admit(*_a: Any, **_k: Any) -> Any:
        admitted.append("child")
        return SimpleNamespace(rejected=False, abandon=_no_refusal)

    async def cancelled(*_a: Any, **_k: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(admission_entry, "admit_subagent", admit)
    monkeypatch.setattr(deny_override, "note_or_refusal", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await api_spawn_retry(_teammates_request(world, run.id))
    assert admitted == []


def test_a_steer_that_does_not_keep_authority_ends_earlier_yeses_even_off_the_mode() -> None:
    """A run that already stopped following its chat still has its earlier one-time yeses
    ended by a teammate's steer, so a redirected run asks for the same call again."""
    from unittest.mock import MagicMock

    late = MagicMock()
    run = SimpleNamespace(_deny_follows_chat_mode=False, _late_approvals=late)
    turn_sender.run_steered(run, (TEAMMATE_SENDER,), stops_following=True)
    late.note_redirected.assert_called_once_with()
    turn_sender.run_steered(run, (), stops_following=False)
    late.note_redirected.assert_called_once_with()  # the owner's own steer keeps them


def test_settled_steers_fold_into_the_runs_state_and_leave_no_record() -> None:
    """Only a steer still being delivered keeps a record: what a long run holds does not
    grow with the steers it took, and a later refusal takes back only its own."""
    run = SimpleNamespace(_deny_follows_chat_mode=True, _spawn_senders=())
    for _ in range(50):
        turn_sender.run_steer_settled(
            run, turn_sender.run_steered(run, (TEAMMATE_SENDER,), stops_following=False)
        )
    assert run._steer_holds == {} and run._pre_steer is None
    assert run._spawn_senders == (TEAMMATE_SENDER,)
    open_one = turn_sender.run_steered(run, ("ssm:other",), stops_following=True)
    stopping = turn_sender.run_steered(run, (), stops_following=True)
    turn_sender.run_steer_settled(run, stopping)
    turn_sender.run_steer_refused(run, open_one)
    assert run._steer_holds == {} and run._deny_follows_chat_mode is False
    assert run._spawn_senders == (TEAMMATE_SENDER,)


def test_settled_chat_steers_fold_into_the_turns_marks_and_leave_no_record() -> None:
    """The same for a chat's running turn: a steer past refusal, or one no teammate
    wrote, keeps no record once no steer before it is still open."""
    slot = SimpleNamespace(
        _turn_owner_sent=True,
        _turn_teammate_sent=False,
        _turn_teammate_who=(),
        _turn_contributors=(),
    )
    for _ in range(50):
        token = turn_sender.steer_reached(slot, (TEAMMATE_SENDER,), keeps_rights=True)
        turn_sender.steer_settled(slot, token)
        assert turn_sender.steer_reached(slot, (), keeps_rights=False) is None
    assert slot._turn_steer_holds == {} and slot._turn_pre_steer is None
    assert slot._turn_owner_sent is False and slot._turn_contributors == (TEAMMATE_SENDER,)
    first = turn_sender.steer_reached(slot, ("ssm:other",), keeps_rights=True)
    later = turn_sender.steer_reached(slot, (TEAMMATE_SENDER,), keeps_rights=True)
    turn_sender.steer_settled(slot, later)
    assert len(slot._turn_steer_holds) == 2  # held in order behind the open one
    turn_sender.steer_refused(slot, first)
    assert slot._turn_steer_holds == {} and slot._turn_pre_steer is None
    assert slot._turn_teammate_sent is True
    assert slot._turn_teammate_who == (TEAMMATE_SENDER,)
    assert slot._turn_contributors == (TEAMMATE_SENDER,)


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_run_that_starts_while_the_steer_reads_its_body_gets_its_sender(
    world, monkeypatch  # noqa: F811
) -> None:
    """A queued run that starts while the route awaits the body is the run the steer is
    noted on and delivered to: it rests on the teammate and stops following the chat."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    _owners_chat(world)
    run = await _spawn(world)
    run.done = False
    run._deny_follows_chat_mode = True
    agents = world.subagents._agents
    agents.pop(run.id)
    req = _teammates_request(world, run.id, message="this", mode="interrupt")
    body = req._body

    async def starts_now() -> Any:
        agents[run.id] = run  # the pump starts it during the await
        return body

    async def steered(_agent_id: str, _message: str) -> tuple[bool, str]:
        return True, ""

    req.json = starts_now  # type: ignore[method-assign]
    monkeypatch.setattr(world.subagents, "steer_run", steered)
    resp = await api_spawn_steer(req)
    assert resp.status == 200, resp.text
    assert TEAMMATE_SENDER in run._spawn_senders
    assert run._deny_follows_chat_mode is False


@pytest.mark.parametrize(
    "dropped",
    [
        {"dropped_ids": ["not an id"]},
        {"dropped_ids": "not a list"},
        {"dropped_more": -1},
        {"dropped_more": "3"},
        {"dropped_ids": None},
        {"dropped_more": None},
        {"dropped_more": False},
        {"dropped_more": 0.0},
    ],
    ids=[
        "unreadable-id",
        "no-list",
        "negative-count",
        "text-count",
        "null-list",
        "null-count",
        "false-count",
        "float-count",
    ],
)
def test_a_dropped_record_that_cannot_be_read_still_counts_someone(dropped) -> None:
    """The only record of a contributor may be the dropped one: unreadable, it reads as
    someone unknown, and the next save keeps that, never an empty history."""
    restored = SimpleNamespace(key=KEY)
    participants.restore_from_metadata(restored, {"participants": {"entries": [], **dropped}})
    assert participants.dropped(restored) >= 1
    assert turn_sender.may_hold_teammates(restored) is True
    again = SimpleNamespace(key=KEY)
    participants.restore_from_metadata(
        again, {"participants": participants.metadata_value(restored)}
    )
    assert participants.dropped(again) >= 1


@pytest.mark.asyncio
async def test_an_unread_history_is_unknown_and_read_again(records, monkeypatch) -> None:
    """A run record or a saved list that cannot be read asks and is not kept: the next
    continuation reads it again, and a list it can read then decides."""
    chat = _chat(creator=owner_principal())
    _wrote(chat, owner_principal())
    meta = {"participants": participants.metadata_value(chat)}
    state = _state()
    state.conversation_log = _Log(meta, readable=False)
    records("r0", parent_session=KEY, conversation_key="")
    assert await deny_override.continuation_senders_known(state, "r0") is False
    assert "subagent:r0" not in state.subagents.__dict__.get("_conversation_senders", {})
    state.conversation_log = _Log(meta)
    assert await deny_override.continuation_senders_known(state, "r0") is True

    def unreadable(*_a: Any) -> Any:
        raise OSError("record unreadable")

    monkeypatch.setattr(deny_override, "_chats_of_run", unreadable)
    assert await deny_override.continuation_senders_known(state, "r1") is False
    assert "subagent:r1" not in state.subagents.__dict__["_conversation_senders"]


def test_a_queued_member_restored_for_a_closed_chat_asks_and_is_not_born_here() -> None:
    """A restart's queued member of a chat this process does not hold rests on words
    nobody here can name, and its conversation is read again on a continuation."""
    from kiro_crew.subagent_parts.admission_surface import _take_spawn_senders

    state = _state()
    manager = SimpleNamespace(spawn_dashboard_state=state, _agents={})
    taken = _take_spawn_senders(manager, "m1", True, "", KEY)  # type: ignore[arg-type]
    assert taken == turn_sender.UNNAMED
    assert "subagent:m1" not in manager.__dict__.get("_conversations_born", {})
    owners = _chat(creator=owner_principal())
    _wrote(owners, owner_principal())
    live = _state(owners)
    manager = SimpleNamespace(spawn_dashboard_state=live, _agents={})
    assert _take_spawn_senders(manager, "m2", True, "", KEY) == ()  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_run_record_that_cannot_be_read_is_unknown(records) -> None:
    """The real record reader answers nothing for a damaged record: that ancestry is
    unknown, so it asks and is not kept."""
    records("r0", raw="{not json")
    state = _state()
    assert await deny_override.continuation_senders_known(state, "r0") is False
    assert "subagent:r0" not in state.subagents.__dict__.get("_conversation_senders", {})


def test_an_open_steer_holds_back_no_settled_one_of_a_run() -> None:
    """A run's state is the same in any order: a settled steer folds away even behind
    one still open, so one stuck delivery does not keep the rest."""
    run = SimpleNamespace(_deny_follows_chat_mode=True, _spawn_senders=())
    stuck = turn_sender.run_steered(run, ("ssm:other",), stops_following=False)
    for _ in range(20):
        turn_sender.run_steer_settled(
            run, turn_sender.run_steered(run, (TEAMMATE_SENDER,), stops_following=False)
        )
    assert list(run._steer_holds) == [stuck]
    turn_sender.run_steer_refused(run, stuck)
    assert run._steer_holds == {} and run._spawn_senders == (TEAMMATE_SENDER,)


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_steer_cancelled_mid_delivery_leaves_no_open_record(
    world, monkeypatch  # noqa: F811
) -> None:
    """Cancelled while the text is written, the steer may have reached the run: it stands,
    and is not kept as open."""
    import asyncio

    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    _owners_chat(world)
    run = await _spawn(world)
    run.done = False

    async def cancelled(*_a: Any) -> Any:
        raise asyncio.CancelledError

    monkeypatch.setattr(world.subagents, "steer_run", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await api_spawn_steer(_teammates_request(world, run.id, message="x", mode="interrupt"))
    assert not run._steer_holds and TEAMMATE_SENDER in run._spawn_senders


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_retry_whose_access_ends_during_admission_starts_nothing(
    world, monkeypatch  # noqa: F811
) -> None:
    """Revoked while fair admission waits: the admitted child is given back, nothing starts."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_retry
    from kiro_crew.shared_crew import admission_entry

    _owners_chat(world)
    run = await _spawn(world)
    run.error, run.done = "boom", True
    abandoned: list[bool] = []

    async def give_back() -> None:
        abandoned.append(True)

    async def admit(*_a: Any, **_k: Any) -> Any:
        ssm_invites._cache.pop(TEAMMATE_INVITE, None)  # type: ignore[union-attr]
        return SimpleNamespace(rejected=False, abandon=give_back)

    monkeypatch.setattr(admission_entry, "admit_subagent", admit)
    monkeypatch.setattr(deny_override, "note_or_refusal", _no_refusal)
    resp = await api_spawn_retry(_teammates_request(world, run.id))
    assert resp.status == 403 and abandoned == [True]
