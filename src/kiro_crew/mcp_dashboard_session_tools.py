"""The session-control rows of the ``kirocrew-dashboard`` tool table.

``_session_tools`` returns one ``Tool`` per session-control verb (the board's
``session_move_to_column`` row is in ``_board_tools``): its name, description and argument
schema from :mod:`kiro_crew.mcp_dashboard_tool_list`, the identity it requires and the
routes it reaches, each row pointing at its body in
:mod:`kiro_crew.mcp_dashboard_session_runs`. A new session verb is one more entry in the
tool list, a row here, a body there, and its schema in ``MCP_DASHBOARD_SCHEMAS``;
:mod:`kiro_crew.mcp_dashboard` assembles these rows into ``TABLE`` after the folder, tag
and board rows, and binds ``_session_tools`` so it reads and patches as
``kiro_crew.mcp_dashboard._session_tools``.
"""

from __future__ import annotations

from kiro_crew.mcp_crew_list import crew_list_tool
from kiro_crew.mcp_dashboard_session_runs import (
    _run_session_adopt,
    _run_session_broadcast,
    _run_session_close,
    _run_session_continue,
    _run_session_create,
    _run_session_end_wait,
    _run_session_fork,
    _run_session_generate_title,
    _run_session_handoff,
    _run_session_history_list,
    _run_session_queue,
    _run_session_read_message,
    _run_session_release,
    _run_session_reload,
    _run_session_rename,
    _run_session_retry,
    _run_session_revive,
    _run_session_run_queued,
    _run_session_send,
    _run_session_set_color,
    _run_session_set_model,
    _run_session_set_note,
    _run_session_status,
    _run_session_stop,
    _run_session_summary,
    _run_work_dispatch,
)
from kiro_crew.mcp_dashboard_tool_list import (  # noqa: F401 - served as this module's own
    _MCP_SERVERS_PROPERTY,
    _TRIGGER_SKILLS_PROPERTY,
    listed,
)
from kiro_crew.mcp_tools.table import Tool
from kiro_crew.mcp_work_grant_mcp import work_grant_mcp_tool
from kiro_crew.mcp_worker_capabilities import worker_capabilities_tool


def _session_tools() -> tuple[Tool, ...]:
    """Session control: open, fork, steer, stop and read other sessions."""
    return (
        Tool(
            **listed("session_create"),
            run=_run_session_create,
            identity="strict",
            routes=(
                "POST /api/session-control/create",
                "GET /api/chat/slots",
                "GET /api/chat/folders",
                "POST /api/chat/folders",
            ),
        ),
        Tool(
            **listed("session_fork"),
            run=_run_session_fork,
            identity="strict",
            routes=(
                "POST /api/session-control/fork",
                "GET /api/chat/slots",
                "GET /api/chat/folders",
                "POST /api/chat/folders",
            ),
        ),
        Tool(
            **listed("session_stop"),
            run=_run_session_stop,
            identity="strict",
            routes=("POST /api/session-control/stop",),
        ),
        Tool(
            **listed("session_end_wait"),
            run=_run_session_end_wait,
            identity="strict",
            routes=("POST /api/session-control/end-wait",),
        ),
        Tool(
            **listed("session_retry"),
            run=_run_session_retry,
            identity="strict",
            routes=("POST /api/session-control/retry",),
        ),
        Tool(
            **listed("session_continue"),
            run=_run_session_continue,
            identity="strict",
            routes=("POST /api/session-control/continue",),
        ),
        Tool(
            **listed("session_set_model"),
            run=_run_session_set_model,
            identity="strict",
            routes=("POST /api/session-control/set-model",),
        ),
        Tool(
            **listed("session_reload"),
            run=_run_session_reload,
            identity="strict",
            routes=("POST /api/session-control/reload",),
        ),
        Tool(
            **listed("session_set_color"),
            run=_run_session_set_color,
            identity="strict",
            routes=("POST /api/session-control/set-color",),
        ),
        Tool(
            **listed("session_set_note"),
            run=_run_session_set_note,
            identity="strict",
            routes=("POST /api/session-control/set-note",),
        ),
        Tool(
            **listed("session_rename"),
            run=_run_session_rename,
            identity="strict",
            routes=("POST /api/session-control/rename",),
        ),
        Tool(
            **listed("session_generate_title"),
            run=_run_session_generate_title,
            identity="strict",
            routes=("POST /api/session-control/generate-title",),
        ),
        Tool(
            **listed("session_close"),
            run=_run_session_close,
            identity="strict",
            routes=("POST /api/session-control/close",),
        ),
        Tool(
            **listed("session_revive"),
            run=_run_session_revive,
            identity="strict",
            routes=(
                "POST /api/session-control/revive",
                "GET /api/chat/slots",
                "GET /api/chat/folders",
                "POST /api/chat/folders",
            ),
        ),
        Tool(
            **listed("session_history_list"),
            run=_run_session_history_list,
            identity="strict",
            routes=(
                "GET /api/session-control/history",
                "GET /api/chat/folders",
            ),
        ),
        Tool(
            **listed("session_send"),
            run=_run_session_send,
            identity="strict",
            routes=("POST /api/session-control/send",),
        ),
        Tool(
            **listed("work_dispatch"),
            run=_run_work_dispatch,
            identity="strict",
            routes=(
                "GET /api/chat/slots",
                "GET /api/chat/folders",
                "POST /api/chat/folders",
                "POST /api/work-ledger/record",
                "POST /api/work-ledger/dispatch",
                "POST /api/session-control/create",
                "POST /api/session-control/close",
                "POST /api/session-control/send",
            ),
        ),
        Tool(
            **listed("session_broadcast"),
            run=_run_session_broadcast,
            identity="strict",
            routes=("POST /api/session-control/broadcast",),
        ),
        Tool(
            **listed("session_status"),
            run=_run_session_status,
            identity="strict",
            routes=("GET /api/session-control/status",),
        ),
        Tool(
            **listed("session_adopt"),
            run=_run_session_adopt,
            identity="strict",
            routes=("POST /api/session-control/adopt",),
        ),
        Tool(
            **listed("session_handoff"),
            run=_run_session_handoff,
            identity="strict",
            routes=("POST /api/session-control/handoff",),
        ),
        Tool(
            **listed("session_release"),
            run=_run_session_release,
            identity="strict",
            routes=("POST /api/session-control/release",),
        ),
        Tool(
            **listed("session_read_message"),
            run=_run_session_read_message,
            identity="strict",
            routes=("GET /api/session-control/read",),
        ),
        Tool(
            **listed("session_summary"),
            run=_run_session_summary,
            identity="strict",
            routes=("GET /api/session-control/summary",),
        ),
        Tool(
            **listed("session_queue"),
            run=_run_session_queue,
            identity="strict",
            routes=("POST /api/session-control/queue",),
        ),
        crew_list_tool(),
        worker_capabilities_tool(),
        work_grant_mcp_tool(),
        Tool(
            **listed("session_run_queued"),
            run=_run_session_run_queued,
            identity="strict",
            routes=("POST /api/session-control/run-queued",),
        ),
    )
