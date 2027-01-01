"""Every place that starts or reruns a turn or a run, and who presses it: the rights and
the senders it gets.

The places are found from the code: every call of the turn entry (``_run_chat``), of the
chat queue (``queue_insert``, ``enqueue_or_run_prompt``) and of the sub-agent start
(``deny_override.spawn_mode``). :data:`SITES` names each. A new place with no row fails
:func:`test_every_place_that_starts_a_turn_or_a_run_has_a_row`.

A place a person presses on the dashboard is driven through its real route for each
presser (:data:`PRESSERS`): the machine owner, a Shared Crew teammate in a session, a
dashboard link with no turn rights, an app token, and a messaging channel (which reaches
no dashboard route: its own places are rows that pass no teammate origin). Each case
says what the turn or run gets:

* ``owner`` -- the owner's turn rights;
* ``teammate`` -- a teammate's turn rights, naming them;
* ``none`` -- no turn rights;
* ``refused`` -- the route sends nothing.

An internal caller (an agent's own, or ``kirocrew resume``) is neither the owner nor a
teammate: it reruns a row as no person's turn, except a Continue, which keeps the answer
the row had (``outside_text.asked_by_owner``).

and who it rests on (``senders``).
"""

from __future__ import annotations

import ast
import asyncio
import functools
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import source_corpus
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from teammate_caller import (
    TEAMMATE_INVITE,
    enable_teammates,
    publish_relay_teammate,
    publish_teammate,
)
from test_teammate_rights_routes import KEY, _request, _spawn, world  # noqa: F401
from test_turn_owner_sent import _conversation, _rewinds_own_row

from kiro_crew.dashboard import deny_override
from kiro_crew.shared_crew import ssm_invites, turn_sender

#: Spawned runs start whatever the host has free: the admission gate reads a pinned host.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")

#: Whose words the row a rerun replays ran: another teammate's turn.
ROW = ("ssm:b0b000000002",)

PRESSERS = ("owner", "teammate", "relay", "link", "internal", "app", "channel")

# -- the places -------------------------------------------------------------------------

#: Every place that starts or queues a turn, or starts a run: the route a person presses
#: (driven below) or why no person's rights reach it.
SITES: dict[str, str] = {
    # A person presses these on the dashboard (driven below).
    "dashboard/chat_api/chat_send.py::_api_chat_send::_run_chat": "route:send",
    "dashboard/chat_regenerate.py::api_chat_slot_regenerate::_run_chat": "route:regenerate",
    "dashboard/chat_regenerate.py::api_chat_slot_edit_resend::_run_chat": "route:edit-resend",
    "dashboard/chat_regenerate.py::_edit_resend_dispatch::_run_chat": "route:edit-resend",
    "dashboard/chat_rewind.py::api_chat_slot_rewind::_run_chat": "route:rewind",
    "dashboard/chat_rewind.py::_rewind_dispatch::_run_chat": "route:rewind",
    "dashboard/chat_api/continue_turn.py::continue_slot_turn::queue_insert": "route:continue",
    "dashboard/chat_turn/queue_drain.py::_start_next_queued_turn::_run_chat": "route:queued",
    "dashboard/state_parts/slot_turns.py::enqueue_or_run_prompt::queue_insert": "route:queued",
    "dashboard/state_parts/slot_turns.py::queue_insert::queue_insert": "route:queued",
    "dashboard/chat_turn/steer_queue.py::_requeue_unconsumed_steers::queue_insert": "route:queued",
    "dashboard/chat_turn/turn_ledgers.py::_queue_recovery::queue_insert": "route:retry",
    "dashboard/openai_compat.py::api_completions::_run_chat": "route:completions",
    "dashboard/messaging_api/spawn.py::api_spawn::spawn_mode": "route:spawn",
    "dashboard/messaging_api/spawn.py::api_spawn_continue::spawn_mode": "route:continue-run",
    "dashboard/messaging_api/run_control.py::api_spawn_steer::spawn_mode": "route:steer-run",
    "dashboard/messaging_api/run_control.py::api_spawn_retry::spawn_mode": "route:retry-run",
    "subagent_manager/continuation.py::_deliver_followups_impl::spawn_mode": "route:follow-up",
    # No person's turn rights reach these: Crew's own automation, a channel, a peer.
    "cli.py::main::_run_chat": "no person: the terminal client, the owner's own process",
    "dashboard/chat_turn/agent_started.py::_spawn_agent_turn::_run_chat": "no person: agent",
    "dashboard/approval_news.py::start_turn::enqueue_or_run_prompt": (
        "the turn's own: news of its card opens with the asking turn's marks"
        " (approval_opener.marks_to_reopen, test_approval_opener)"
    ),
    "dashboard/chat_turn/queue_cycle.py::_run_pending_synthesis::_run_chat": "no person: synthesis",
    "dashboard/chat_turn/slash_commands.py::_turn_slash_gate::_run_chat": (
        "the turn's own: a slash command re-enters with the turn's marks"
    ),
    "dashboard/crew_api_bot_wake.py::_run_turn::_run_chat": "no person: a Bot's wake",
    "dashboard/crew_api_responses.py::_run::_run_chat": (
        "owner only: the Crew API takes the owner's token or a grant's, never a teammate's"
    ),
    "dashboard/crew_api_responses.py::_start_nudge::_run_chat": (
        "owner only: the Crew API takes the owner's token or a grant's, never a teammate's"
    ),
    "dashboard/crew_api_schedule_runs.py::_turn::_run_chat": "no person: a schedule",
    "dashboard/gateway_wake.py::start_turn::enqueue_or_run_prompt": (
        "no person: a terminal command's end or a change card's outcome"
    ),
    "dashboard/handlers/kas_workflows.py::_send_reconnect::enqueue_or_run_prompt": (
        "no person: a workflow's reconnect"
    ),
    "dashboard/handlers/kas_workflows.py::enqueue::enqueue_or_run_prompt": (
        "no person: a workflow run's end (its senders are noted, _note_observed)"
    ),
    "dashboard/handlers/kas_workflows.py::observe_turn_starter::enqueue_or_run_prompt": (
        "no person: a workflow run's end"
    ),
    "dashboard/handlers/taskrunner.py::api_taskrunner_to_chat::_run_chat": (
        "no person: a task's hand-off"
    ),
    "dashboard/mate_welcome.py::dispatch_hidden_turn::_run_chat": (
        "no person: a Bot's welcome (a turn after a browser hand-back names whose words it rests on)"
    ),
    "dashboard/server_runtime/workflow_startup.py::_auto_turn::enqueue_or_run_prompt": (
        "no person: a workflow"
    ),
    "dashboard/server_runtime/workflow_startup.py::_initialize_workflow_service::"
    "enqueue_or_run_prompt": "no person: a workflow",
    "dashboard/server_runtime/workflow_startup.py::_wf_on_done::enqueue_or_run_prompt": (
        "no person: a workflow"
    ),
    "dashboard/session_deliver.py::_deliver_peer::_run_chat": "no person: a peer session",
    "dashboard/session_deliver.py::_deliver_peer::enqueue_or_run_prompt": (
        "no person: a peer session"
    ),
    "dashboard/session_deliver.py::_run_peer_chat::_run_chat": "no person: a peer session",
    "slack/gateway_runtime/nudge_dashboard_fire.py::_run_dashboard_turn::_run_chat": (
        "no person: a nudge"
    ),
    "slack/gateway_runtime/nudge_dashboard_fire.py::_start_dashboard_wake_turn::_run_chat": (
        "no person: a wake"
    ),
    "channel_host/deliver.py::_start_loop_turn::_run_chat": "no person: a loop job's wake",
    "slack/gateway_runtime/result_egress.py::_deliver_result::enqueue_or_run_prompt": (
        "channel: a result delivered back"
    ),
    "slack/handler_runtime/inbound.py::_route_linked_thread::_run_chat": "channel: Slack",
    "apps/chat_slot_sdk.py::send::run_chat": "no person: an app's own turn (its actor)",
    "apps/chat_slot_sdk.py::_queue::queue_append": "no person: an app's own queued text",
    "dashboard/chat_api/chat_send.py::_api_chat_send::queue_append": "route:send",
    "dashboard/chat_delivery.py::queue_for_next_turn::queue_append": "route:queued",
    "dashboard/cron_inject.py::queue_cron_notification::queue_append": "no person: a schedule",
    "dashboard/crash_wake.py::wake_for_notices::queue_append": (
        "no person: a wake after a crash for a sub-agent notice"
    ),
    "dashboard/handlers/side.py::api_side_turn::queue_append": (
        "no person: a side question's answer queued back"
    ),
    "dashboard/session_deliver.py::_queue_entry::queue_append": "no person: a peer session",
    "dashboard/state_parts/slot_turns.py::enqueue_or_run_prompt::queue_append": "route:queued",
    "dashboard/state_parts/slot_turns.py::queue_append::queue_append": "route:queued",
    "slack/gateway_runtime/subagent_injection.py::_route_subagent_to_tab::queue_append": (
        "no person: a sub-agent's result"
    ),
    "slack/gateway_runtime/subagent_wiring.py::_init_subagents::queue_append": (
        "no person: a sub-agent's result"
    ),
    "slack/gateway_runtime/subagent_wiring.py::_health_notify::queue_append": (
        "no person: a health notice"
    ),
    "slack/handler_runtime/inbound.py::_route_linked_thread::queue_append": "channel: Slack",
    "dashboard/computer_use_live_runs.py::live_session::run_chat": (
        "not a turn: the chat key of a Computer Use run"
    ),
    "dashboard/computer_use_live_runs.py::note_driven::run_chat": (
        "not a turn: the chat key of a Computer Use run"
    ),
}

#: ``run_chat`` is the turn entry as the app SDK resolves it from the host.
_CALLEES = {
    "_run_chat",
    "run_chat",
    "queue_insert",
    "queue_append",
    "enqueue_or_run_prompt",
    "spawn_mode",
}
_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"


@functools.lru_cache(maxsize=1)
def _calls() -> dict[str, tuple[ast.Call, ...]]:
    """``file::function::callee`` -> every call of a place in that function, in ``src``."""
    found: dict[str, list[ast.Call]] = {}
    for path, _text, tree in source_corpus.parsed_candidates(
        require_any=tuple(_CALLEES), skip_syntax_errors=False
    ):
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
                if name in _CALLEES:
                    rel = path.relative_to(_SRC).as_posix()
                    found.setdefault(f"{rel}::{fn.name}::{name}", []).append(node)
    return {key: tuple(calls) for key, calls in found.items()}


def test_every_place_that_starts_a_turn_or_a_run_has_a_row() -> None:
    assert sorted(_calls()) == sorted(SITES)


#: A row the asking turn itself starts again, with its own marks, the teammate's included.
_TURNS_OWN = "the turn's own:"


@pytest.mark.parametrize(
    "site",
    sorted(k for k, v in SITES.items() if not v.startswith(("route:", _TURNS_OWN))),
)
def test_a_place_no_person_presses_passes_no_teammate_origin(site: str) -> None:
    """A channel's, a peer's or automation's turn names no teammate as its sender, so it
    takes no teammate's turn rights (channel senders are no Shared Crew teammates)."""
    for call in _calls()[site]:
        names = {k.arg for k in call.keywords}
        assert "_directive_teammate_origin" not in names
        assert "directive_teammate_origin" not in names
    if any(None in {k.arg for k in call.keywords} for call in _calls()[site]):
        # Its keywords come from a dict: the function that builds it names no teammate.
        rel, fn_name, _callee = site.split("::")
        tree = ast.parse((_SRC / rel).read_text(encoding="utf-8"))
        (fn,) = [
            n
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fn_name
        ][:1]
        assert "teammate_origin" not in ast.unparse(fn)


# -- the pressers -----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {TEAMMATE_INVITE: {"secret_sha256": "x"}})


def _presser(who: str) -> Any:
    @web.middleware
    async def _mw(request: web.Request, handler):
        if who == "teammate":
            publish_teammate(request)
        elif who == "relay":
            publish_relay_teammate(request)
        elif who == "link":
            request["app"] = ""
            request["user"] = "slack:U0LINK000"
        elif who == "app":
            request["app"] = "some-app"
        elif who == "internal":
            # An agent's own internal caller: no app claim, neither owner nor teammate.
            request["internal_auth"] = True
            request.pop("app", None)
            request["user"] = "internal"
        return await handler(request)

    return _mw


def _teammate(who: str = "teammate") -> tuple[str, ...]:
    from test_subagent_queued_visibility import _Req

    req = _Req(None)
    (publish_relay_teammate if who == "relay" else publish_teammate)(req)
    return turn_sender.sender_of(req)


def _gets(kwargs: dict) -> tuple[str, tuple[str, ...]]:
    """What a turn's dispatch says: its rights, and who it rests on as the turn's entry
    reads it (``turn_sender.start_turn``: its own senders and its drained entries')."""
    teammate = turn_sender.merge(kwargs.get("_directive_teammate_origin", ()))
    entries = kwargs.get("_queued_entries", ()) or ()
    rests_on = turn_sender.merge(
        kwargs.get("_directive_rests_on", ()),
        *(e.get("_directive_teammate_origin") for e in entries),
        *(e.get(turn_sender.RESTS_ON_KEY) for e in entries),
    )
    if kwargs.get("_directive_owner_origin") is True:
        rights = "owner"
    elif teammate:
        rights = "teammate"
    else:
        rights = "none"
    return rights, turn_sender.merge(teammate, rests_on)


# What each presser gets on each dashboard turn route: (rights, senders). ``ME`` stands
# for the presser's own sender id; a rerun also carries the row's (``ROW``).
ME = ("me",)
TURN_EXPECTED: dict[str, dict[str, tuple[str, tuple[str, ...]]]] = {
    "send": {
        "owner": ("owner", ()),
        "teammate": ("teammate", ME),
        "link": ("refused", ()),
        "internal": ("none", ()),
        "app": ("refused", ()),
    },
    "regenerate": {
        "owner": ("owner", ROW),
        "teammate": ("teammate", ME + ROW),
        "link": ("refused", ()),
        "internal": ("none", ROW),
        "app": ("refused", ()),
    },
    "edit-resend": {
        "owner": ("owner", ()),
        "teammate": ("teammate", ME),
        "link": ("refused", ()),
        "internal": ("none", ()),
        "app": ("refused", ()),
    },
    "rewind": {
        "owner": ("owner", ()),
        "teammate": ("teammate", ME),
        "link": ("refused", ()),
        "internal": ("none", ()),
        "app": ("refused", ()),
    },
    "continue": {
        "owner": ("owner", ROW),
        "teammate": ("teammate", ME + ROW),
        "link": ("refused", ()),
        "internal": ("teammate", ROW),  # ``kirocrew resume``: the row keeps the answer it had
        "app": ("refused", ()),
    },
}


def _expect(route: str, who: str) -> tuple[str, tuple[str, ...]]:
    rights, senders = TURN_EXPECTED[route]["teammate" if who == "relay" else who]
    me = _teammate(who) if who in ("teammate", "relay") else ()
    return rights, turn_sender.merge(*(me if s == "me" else (s,) for s in senders))


async def _press(tmp_path, monkeypatch, route: str, who: str) -> tuple[str, tuple]:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    seen: list[dict] = []

    async def fake_run_chat(_st, _sl, _msg, **kwargs):
        seen.append(kwargs)

    for where in (
        "kiro_crew.dashboard.chat_handlers._run_chat",
        "kiro_crew.dashboard.chat_regenerate._run_chat",
        "kiro_crew.dashboard.chat_rewind._run_chat",
        "kiro_crew.dashboard.chat._run_chat",
        "kiro_crew.dashboard.chat_runner._run_chat",
    ):
        monkeypatch.setattr(where, fake_run_chat)
    state = _make_state(tmp_path)
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    state.sessions.aflush = AsyncMock()
    state.sessions._session_map.get = MagicMock(return_value="")
    slot = _conversation(state)
    turn_sender.note_row(slot, slot.messages[0], ROW)
    app = _make_app(state)
    if who == "internal":
        app.middlewares.append(_presser(who))  # after the harness fills the owner's claims
    else:
        app.middlewares.insert(0, _presser(who))
    if route in ("edit-resend", "rewind"):
        app.middlewares.append(_rewinds_own_row(slot))
    if route == "edit-resend":
        from kiro_crew.dashboard.chat import api_chat_slot_edit_resend

        app.router.add_post("/api/chat/slots/{slot}/edit-resend", api_chat_slot_edit_resend)
    if route == "continue":
        from kiro_crew.dashboard.chat import api_chat_slot_continue

        app.router.add_post("/api/chat/slots/{slot}/continue", api_chat_slot_continue)
    path, body = {
        "send": ("/api/chat?ws=1", {"message": "hello", "slot": "s1"}),
        "regenerate": ("/api/chat/slots/s1/regenerate", None),
        "edit-resend": ("/api/chat/slots/s1/edit-resend", {"index": 0, "content": "edited"}),
        "rewind": ("/api/chat/slots/s1/rewind", {"at_message_index": 0, "content": "edited"}),
        "continue": ("/api/chat/slots/s1/continue", None),
    }[route]
    with patch("kiro_crew.dashboard.chat_persistence._save_slot_to_history"):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(path, json=body)
            for _ in range(5):
                await asyncio.sleep(0)
            if slot.task is not None and not slot.task.done():
                await slot.task
    if resp.status in (401, 403, 404):
        return "refused", ()
    assert resp.status == 200, await resp.text()
    assert seen, "the route started no turn"
    return _gets(seen[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", ["on", "off"])
@pytest.mark.parametrize("who", [p for p in PRESSERS if p != "channel"])
@pytest.mark.parametrize("route", list(TURN_EXPECTED))
async def test_each_turn_route_gives_each_presser_their_own_rights(
    tmp_path, monkeypatch, route, who, preview
) -> None:
    if preview == "off":
        monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "0")
    expected = _expect(route, who)
    if preview == "off" and who == "teammate":
        # An SSM-invite teammate is let in only with the preview on.
        expected = PREVIEW_OFF_TEAMMATE[route]
    assert await _press(tmp_path, monkeypatch, route, who) == expected


#: What an SSM-invite teammate's press gets with the preview off: refused at the gate.
PREVIEW_OFF_TEAMMATE: dict[str, tuple[str, tuple[str, ...]]] = {
    route: ("refused", ()) for route in TURN_EXPECTED
}


# -- runs -------------------------------------------------------------------------------


def _owners_chat(state: Any) -> None:
    state.get_or_create_slot(KEY.partition(":")[2])


async def _run_press(state: Any, route: str, who: str) -> tuple[str, tuple[str, ...]]:
    """Press *route* on a run as *who*: the owner's own chat turn (an internal caller
    presenting that chat), or a teammate's own request. What the run rests on after."""
    from kiro_crew.dashboard.handlers import messaging
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_retry, api_spawn_steer

    run = await _spawn(state)
    if route == "retry-run":
        run.done, run.error = True, "the run failed"
    if route == "steer-run":
        run.done = False
        run.pending_followups = []
    req = _request(state, run.id, task="more", message="this", mode="follow_up")
    if who in ("teammate", "relay"):
        req.pop("internal_auth", None)
        (publish_relay_teammate if who == "relay" else publish_teammate)(req)
    handler = {
        "spawn": messaging.api_spawn,
        "continue-run": messaging.api_spawn_continue,
        "steer-run": api_spawn_steer,
        "retry-run": api_spawn_retry,
    }[route]
    resp = await handler(req)
    if resp.status in (401, 403):
        return "refused", ()
    assert resp.status == 200, resp.text
    if route == "steer-run":
        (queued,) = run.pending_followups
        return "asked", turn_sender.merge(queued.senders)
    started = state.subagents.get(json.loads(resp.text)["id"])
    return "started", turn_sender.merge(getattr(started, "_spawn_senders", ()))


#: A run route a teammate or the owner presses. A dashboard link with no turn rights and
#: an app token are stopped before these handlers (the owner gate the routes share, and an
#: app's manifest scope), so they are pressers of the turn routes above only.
RUN_ROUTES = ("spawn", "continue-run", "steer-run", "retry-run")


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize("preview", ["on", "off"])
@pytest.mark.parametrize("who", ["owner", "teammate", "relay"])
@pytest.mark.parametrize("route", RUN_ROUTES)
async def test_each_run_route_names_who_pressed_it(
    world, monkeypatch, route, who, preview  # noqa: F811
) -> None:
    if preview == "off":
        monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "0")
    _owners_chat(world)
    got = await _run_press(world, route, who)
    done = "asked" if route == "steer-run" else "started"
    if preview == "off" and who == "teammate":
        # An SSM-invite teammate is a teammate only with the preview on: spawn and
        # continue refuse them at the owner gate; the steer and retry handlers, which the
        # gateway's own gate guards before them, name nobody for them.
        refused = route in ("spawn", "continue-run")
        assert got == (("refused", ()) if refused else (done, ()))
        return
    assert got == (done, _teammate(who) if who != "owner" else ())


#: Each ``route:`` row and what drives it here.
DRIVEN = {
    **{
        route: "test_each_turn_route_gives_each_presser_their_own_rights" for route in TURN_EXPECTED
    },
    "queued": "test_each_turn_route_gives_each_presser_their_own_rights[continue-*]",
    "retry": "test_a_turns_own_rests_on_reach_its_retry_and_its_children",
    "completions": "test_a_completions_request_gives_each_presser_their_own_rights",
    "spawn": "test_each_run_route_names_who_pressed_it",
    "continue-run": "test_each_run_route_names_who_pressed_it",
    "steer-run": "test_each_run_route_names_who_pressed_it",
    "follow-up": "test_each_run_route_names_who_pressed_it[steer-run-*]",
    "retry-run": "test_each_run_route_names_who_pressed_it[retry-run-*]",
}


def test_every_route_a_person_presses_is_driven() -> None:
    """Each ``route:`` row names a test of this module that drives it."""
    routes = {v.partition(":")[2] for v in SITES.values() if v.startswith("route:")}
    assert routes <= set(DRIVEN), sorted(routes - set(DRIVEN))
    for route in routes:
        assert callable(globals().get(DRIVEN[route].partition("[")[0])), route


@pytest.mark.asyncio
async def test_a_turns_own_rests_on_reach_its_retry_and_its_children(tmp_path) -> None:
    """Through the real turn entry: senders that ride as rests-on give the turn no
    teammate rights, and are the turn's contributors, which its retry entry and a child
    it spawns read (``turn_sender.of_turn``)."""
    from test_acp_tool_identity import _stub_state
    from test_turn_owner_sent import _one_turn

    from kiro_crew.dashboard import chat_runner as cr

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    seen: list = []
    _one_turn(state, slot, [])
    real_stream = state.sessions.get_or_create.return_value[0].stream

    async def _stream(msg):
        seen.append(
            (
                slot._turn_teammate_sent,
                turn_sender.of_turn(slot),
                deny_override.turn_is_owners(slot),
            )
        )
        async for event in real_stream(msg):
            yield event

    state.sessions.get_or_create.return_value[0].stream = _stream
    await cr._run_chat(state, slot, "again", _directive_user_origin=True, _directive_rests_on=ROW)
    assert seen == [(False, ROW, False)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("who", "expected"),
    [
        ("owner", ("owner", ())),
        ("teammate", ("teammate", "me")),
        ("internal", ("none", ())),
        ("app", ("refused", ())),
    ],
)
async def test_a_completions_request_gives_each_presser_their_own_rights(
    tmp_path, who, expected
) -> None:
    from test_openai_compat_sandboxed_caller import _app, _complete, _placed, _seed

    state = _make_state(tmp_path)
    _seed(state)
    headers = {"X-Session-Key": "dashboard:s1"} if who == "internal" else {}
    with _placed(False):
        seen, status, _body = await _complete(state, _app(state, mode=who), headers)
    if status in (401, 403, 404):
        got = ("refused", ())
    else:
        assert status == 200
        got = _gets(seen)
    rights, senders = expected
    if senders == "me":
        senders = _teammate("relay")  # the app's teammate comes in over the Kiro relay
        assert senders, "the teammate is named"
    assert got == (rights, senders)
