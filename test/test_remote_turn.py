"""What a turn of the owner's remote credential may not start (``kiro_crew.remote_turn``).

The table names every built-in tool that leaves work behind. A tool that is added later
fails here until someone says which kind it is. An app's own tools are not read: their names
and what they do are the app's, and the gateway knows neither before one is installed.
"""

from __future__ import annotations

import importlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import mcp_core, mcp_shared, mcp_shared_calls, mcp_shared_policy, remote_turn
from kiro_crew.channel_dispatch_verbs import CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS
from kiro_crew.dashboard import card_send
from kiro_crew.dashboard.handlers import session_control as routes
from kiro_crew.mcp_discovery_managed import _MANAGED_SERVER_TOOL_MODULES

SLOT = "resp-r-" + "0123abcd" * 4
REMOTE = f"dashboard:{SLOT}"

#: Every other built-in tool: it reads, it stops something, it ends with the call, or it puts
#: a card up that does nothing until a person presses it.
STARTS_NOTHING = frozenset("""
    list cancel
    spawn_release spawn_stop spawn_list spawn_status resource_status memory_recall learn_add
    learn_list learn_remove learn_update memory_rate pinned_memory session_ledger_read
    session_ledger_record skill_search skill_discover skill_fetch kiro_cli_logs wait
    mcp_server_wait route_crew select_crew autonudge_stop ask_question nothing_to_do
    monitor_inspect monitor_stop set_project reset_conversation chat_tag chat_rename
    section_marker suggest_followup suggest_crew_mode send_message send_notification
    dismiss_notification
    delete_message update_message read_slack_profile read_slack_history file_send artifact_save
    artifact_get artifact_update artifact_revert artifact_list artifact_versions artifact_delete
    artifact_get_comments artifact_post_comment artifact_reply_comment artifact_mark_review
    artifact_delete_comment artifact_folder_list artifact_folder_create artifact_folder_rename
    artifact_folder_move artifact_folder_delete artifact_move deploy_artifact
    local_knowledge_search knowledge_list_sources knowledge_add_document
    knowledge_remove_source knowledge_dedup search_chat_history get_chat_session list_sessions
    workflow_library_list workflow_status workflow_result workflow_list workflow_cancel browser
    request_server propose_hook resource_subscriptions resource_unsubscribe aws_access
    app_store_search

    cron_list cron_remove cron_remove_all cron_pause

    chat_folder_tree chat_folder_create chat_folder_move chat_folder_update
    chat_folder_move_session chat_folder_delete chat_tag_list chat_tag_create chat_tag_update
    chat_tag_assign chat_session_pin chat_session_pin_move chat_tag_column_list
    chat_tag_column_create chat_tag_column_move session_move_to_column session_stop
    session_set_model session_set_color session_rename session_generate_title
    session_close session_history_list session_status session_release session_read_message
    session_summary worker_capabilities

    work_brief work_ledger_read work_ledger_rebuild work_ask_record work_ledger_record
    accept_eval

    update_self set_model set_approval_mode find_capabilities request_capabilities goal_read
    set_key_results offer_dashboard_page key_result_progress save_goal_report save_notes
    memory_list propose_memory_changes

    guide_list_actions guide_start guide_status guide_cancel list_change_kinds find_setting
    get_member_capabilities diagnose_settings propose_change get_change_status search_docs
    find_ui

    panel_publish panel_templates dashboard_fields dashboard_types dashboard_write
    dashboard_save dashboard_templates dashboard_preview dashboard_apply dashboard_rollback
    dashboard_snapshot

    crew_log_list crew_log_read crew_log_projection
    debug_gateway debug_refusals debug_threads debug_processes debug_snapshots
    call_api_with_secret
    """.split())


def _built_in_tools() -> set[str]:
    names: set[str] = set()
    for server, path in _MANAGED_SERVER_TOOL_MODULES.items():
        module = importlib.import_module(path)
        if server == "kirocrew-computer":
            # Hidden while the feature is off. Each is one step on the screen of this machine.
            continue
        tools = module._list_tools()
        assert tools, f"{server} lists no tool"
        names |= {tool["name"] for tool in tools}
    return names


def test_every_built_in_tool_is_in_the_table_or_is_known_to_start_nothing(monkeypatch) -> None:
    """A new tool: does work go on after its call, or does another session wake? Then it
    goes in ``remote_turn.LEAVES_WORK``. If neither, it goes in the list above."""
    # Listed only while its own setting is on.
    monkeypatch.setattr("kiro_crew.mcp_tools.automation_subscribe._switch_on", lambda: True)
    tools = _built_in_tools()
    assert not remote_turn.LEAVES_WORK & STARTS_NOTHING
    assert tools - remote_turn.LEAVES_WORK - STARTS_NOTHING == set(), "say which kind these are"
    # The channel agents' list also names tools an app serves (``pod_up``), not listed here.
    gone = (remote_turn.LEAVES_WORK | STARTS_NOTHING) - tools
    assert gone <= set(CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS), "no such tool any more"


@pytest.mark.parametrize("name", CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS)
def test_what_a_channel_agent_may_not_start_is_refused_to_the_turn_too(name) -> None:
    """An app's tool included: ``kirocrew-core`` serves ``pod_up`` while Dev Fleet is on."""
    assert remote_turn.tool_refusal(name, REMOTE).endswith(f"[{remote_turn.CODE}]")


#: The real question. ``conftest.gateway_posts`` answers it for every test with a "no".
ASK = remote_turn._gateway_holds_a_record
ASK_LIMITED = remote_turn._gateway_limits
#: What the gateway may answer when it is asked whether it holds a record of a remote
#: credential, and whether a call that names no session then goes through.
ANSWERS = [
    ({"held": False}, True),
    ({"held": True}, False),
    ({"error": "connection refused", "refused": True}, False),
    ({"error": "the record cannot be read", "code": "record_unreadable"}, False),
    ({}, False),
    ({"held": None}, False),
    ({"held": 0}, False),
    ([], False),
]


@pytest.fixture
def asked(monkeypatch):
    """Name the caller and set the gateway's answer; the list holds each question asked."""
    paths: list[str] = []

    def _set(strict: str, answer: object, *, lenient: str | None = None) -> list[str]:
        def _get(path, session_key=None, **_kw):
            assert session_key == ""
            paths.append(path)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(remote_turn, "_gateway_holds_a_record", ASK)
        monkeypatch.setattr(mcp_core, "_get", _get)
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: strict)
        monkeypatch.setattr(
            mcp_core, "_resolve_session_key", lambda: strict if lenient is None else lenient
        )
        return paths

    return _set


@pytest.mark.parametrize(("answer", "kept"), [*ANSWERS, (OSError("no gateway"), False)])
def test_a_hook_of_a_call_that_names_no_session_is_kept_only_on_a_clear_no(
    asked, answer, kept
) -> None:
    asked("", answer)
    said = mcp_core._call_tool("register_hook", {"hook_id": "h", "context_summary": "x"})
    assert said.endswith(f"[{remote_turn.CODE}]") is not kept
    assert (mcp_core.config_dir() / "hooks.json").exists() is kept


def test_a_hook_of_the_turn_is_refused_without_asking(asked) -> None:
    questions = asked(REMOTE, {"held": False})
    said = mcp_core._call_tool("register_hook", {"hook_id": "h", "context_summary": "x"})
    assert said.endswith(f"[{remote_turn.CODE}]")
    assert not (mcp_core.config_dir() / "hooks.json").exists()
    assert questions == []


def test_a_key_only_the_lenient_resolver_finds_names_no_session(asked) -> None:
    """``register_hook`` reads the strict key, so it would write a Global hook for this call.
    The dispatch loop refuses it before (``identity_unattestable``); this holds without it."""
    asked("", {"held": True}, lenient="dashboard:chat-1")
    said = mcp_core._call_tool("register_hook", {"hook_id": "h", "context_summary": "x"})
    assert said.endswith(f"[{remote_turn.CODE}]")
    assert not (mcp_core.config_dir() / "hooks.json").exists()
    assert "identity_unattestable" in mcp_shared_policy._UNRESOLVED_REFUSES_CALL


def _through_the_wrapper(name: str, session_key: str, ran: list[str]) -> str:
    return mcp_shared_calls.call_tool_with_logging(
        name, {}, lambda _n, args: args, lambda n, _a: ran.append(n) or "ok", session_key, "s"
    )


@pytest.mark.parametrize("name", sorted(remote_turn.LEAVES_WORK))
def test_a_tool_that_leaves_work_asks_for_a_call_that_names_no_session(name, asked) -> None:
    """The label a server passes for such a call (``mcp_core``) is not read as a session."""
    ran: list[str] = []
    questions = asked("", {"held": True})
    for label in ("", "mcp_core"):
        assert _through_the_wrapper(name, label, ran).endswith(f"[{remote_turn.CODE}]")
    assert (ran, len(questions)) == ([], 2)
    asked("", {"held": False})
    assert _through_the_wrapper(name, "mcp_core", ran) == "ok"
    assert (ran, len(questions)) == ([name], 3)


#: What it may answer for a call that names its session, and whether the call goes through.
LIMITS = [
    ({"limited": False, "bot": True}, True),
    ({"limited": True, "bot": True}, False),
    ({"held": True}, True),  # a gateway older than the question runs no such session
    ({"error": "connection refused", "refused": True}, False),  # a Bot outlives a restart
    ({"error": "timed out"}, False),
    ({}, False),
    ({"limited": None}, False),
    ([], False),
    (OSError("reset"), False),
]


@pytest.mark.parametrize(("answer", "kept"), LIMITS)
def test_what_outlasts_a_bots_credential_is_refused_on_any_doubt(
    monkeypatch, asked, answer, kept
) -> None:
    """A hook is written by the tool server itself, so the gateway's routes cannot refuse it."""
    asked("dashboard:member-ada", {})
    monkeypatch.setattr(remote_turn, "_gateway_limits", ASK_LIMITED)
    monkeypatch.setattr(remote_turn, "_no_bot", set())
    sent: list[str] = []

    def _get(path, session_key=None, **_kw):
        sent.append(session_key)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(mcp_core, "_get", _get)
    said = mcp_core._call_tool("register_hook", {"hook_id": "h", "context_summary": "x"})
    assert said.endswith(f"[{remote_turn.CODE}]") is not kept
    assert (mcp_core.config_dir() / "hooks.json").exists() is kept
    assert sent == ["dashboard:member-ada"]


@pytest.mark.parametrize(
    ("bot", "limited"), [(None, False), (True, False), (False, False), (False, True)]
)
def test_with_no_gateway_only_a_chat_it_knew_as_no_bots_keeps_a_hook(
    monkeypatch, asked, bot, limited
) -> None:
    """*bot*: what it said before it stopped, ``None`` when it was not asked. It sees no Bot over
    a *limited* worker whose Bot's chat is closed."""
    asked("dashboard:chat-1", {})
    monkeypatch.setattr(remote_turn, "_gateway_limits", ASK_LIMITED)
    monkeypatch.setattr(remote_turn, "_no_bot", set())
    answer: dict[str, object] = {"limited": limited, "bot": bot}
    monkeypatch.setattr(mcp_core, "_get", lambda *_a, **_k: dict(answer))

    def keep(name: str) -> tuple[str, bool]:
        said = mcp_core._call_tool("register_hook", {"hook_id": name, "context_summary": "x"})
        path = mcp_core.config_dir() / "hooks.json"
        return said, path.exists() and name in path.read_text()

    if bot is not None:
        assert keep("before")[1] is not limited
    back = dict(answer)
    answer.clear()
    answer.update(error="connection refused", refused=True)
    said, kept = keep("down")
    assert kept is (bot is False and not limited)
    if not kept:
        assert "nothing was saved" in said and "Try again in a minute, in this same chat" in said
    answer.clear()
    answer.update(back)
    assert keep("after")[1] is not limited  # the same chat, once the gateway is back


@pytest.mark.parametrize("name", sorted(remote_turn.LEAVES_WORK))
def test_a_woken_bot_calls_what_its_end_stops_and_nothing_else(name, monkeypatch, asked) -> None:
    asked("dashboard:member-ada", {"held": True})
    monkeypatch.setattr(remote_turn, "_gateway_limits", lambda _key: True)
    ran: list[str] = []
    said = _through_the_wrapper(name, "dashboard:member-ada", ran)
    allowed = name.startswith(("spawn_", "work_")) or (
        name.startswith("session_") and name != "session_handoff"
    )
    assert (name in remote_turn.ENDS_WITH_THE_BOT) is allowed
    assert (said == "ok", ran) == ((True, [name]) if allowed else (False, []))


@pytest.mark.parametrize("name", sorted(remote_turn.LEAVES_WORK))
def test_a_call_that_names_its_session_does_not_ask_for_a_record(name, asked) -> None:
    ran: list[str] = []
    questions = asked("dashboard:chat-1", {"held": True})
    assert _through_the_wrapper(name, "dashboard:chat-1", ran) == "ok"
    assert (ran, questions) == ([name], [])


def test_a_tool_that_starts_nothing_asks_nothing(asked) -> None:
    ran: list[str] = []
    questions = asked("", {"held": True})
    for name in sorted(STARTS_NOTHING):
        assert _through_the_wrapper(name, "mcp_core", ran) == "ok"
    assert (ran, questions) == (sorted(STARTS_NOTHING), [])


@pytest.mark.parametrize("name", sorted(remote_turn.LEAVES_WORK))
def test_a_tool_that_leaves_work_is_refused_to_the_turn_and_no_other(
    name, monkeypatch, asked
) -> None:
    """Through the one wrapper every built-in tool server calls its tools with."""
    asked("dashboard:resp-0123abcd", {"held": True})
    rows: list[dict] = []

    class _Sel:
        def log_tool_invocation(self, **row):
            rows.append(row)

    monkeypatch.setattr(mcp_shared, "sel", _Sel)
    ran: list[str] = []

    def _call(session_key: str) -> str:
        return mcp_shared_calls.call_tool_with_logging(
            name, {}, lambda _n, args: args, lambda n, _a: ran.append(n) or "ok", session_key, "s"
        )

    assert _call(REMOTE).endswith(f"[{remote_turn.CODE}]")
    assert ran == []
    assert (rows[-1]["outcome"], rows[-1]["metadata"]) == ("failed", {"code": remote_turn.CODE})
    assert _call("dashboard:resp-0123abcd") == "ok"
    assert ran == [name]


def test_the_turn_may_call_every_other_tool() -> None:
    assert [n for n in STARTS_NOTHING if remote_turn.tool_refusal(n, REMOTE)] == []


@pytest.mark.parametrize(
    ("key", "remote"),
    [
        (REMOTE, True),
        (SLOT, True),  # the slot's own name
        # A person's chat that only starts with the same letters.
        ("resp-r-planning", False),
        ("dashboard:resp-r-0123abcd", False),
        (SLOT + "-notes", False),
        ("dashboard:resp-0123abcd", False),
        ("dashboard:resp-g-0123abcd", False),
        ("dashboard:chat-1", False),
        ("subagent:resp-r-1", False),
        ("", False),
        (None, False),
    ],
)
def test_the_session_key_alone_tells_the_turn(key, remote) -> None:
    assert remote_turn.is_turn(key) is remote


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "refused"), [("list", False), ("move", True)])
async def test_the_queue_route_check_refuses_the_turn_a_move(action, refused) -> None:
    """Both actions share one route, so its handler judges the action. The target is mocked:
    ``authorize_target`` refuses such a turn every peer, a list included."""
    moved = AsyncMock(return_value={"ok": True})
    app = web.Application(middlewares=[card_send.card_turn_delegation_middleware])
    app["state"] = MagicMock()
    app.router.add_post("/api/session-control/queue", routes.api_session_control_queue)
    with (
        patch.object(routes, "_require_internal", AsyncMock(return_value=None)),
        patch.object(routes.sc, "prewarm_enabled_check", AsyncMock()),
        patch.object(routes.scq, "queue_target", moved),
        patch("kiro_crew.dashboard.chat_handlers.sel", lambda: MagicMock()),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/session-control/queue",
                json={"target": "chat-2", "action": action, "entry": "e1", "position": 1},
                headers={"X-Session-Key": REMOTE},
            )
            answer = await resp.json()
    assert (resp.status, moved.called) == ((403, False) if refused else (200, True))
    if refused:
        assert answer["code"] == remote_turn.CODE
