"""The job-tool declaration: what each shipped agent never loads, and what it costs.

``agent_sdk.tool_search.JOB_TOOLS`` is the one place that names an MCP tool to
keep out of Tool Search deferral for an agent whose spec grants the loader. These
tests hold it to three things: every row names real tools of a shipped agent, the
set a shipped spec really gets is exactly its row, and each row fits its schema
budget. The budgets live here, beside the only code that enforces them. The wire
half (the handshake that sends the list) is in ``test_acp_tool_search_wire.py``.
"""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.config.paths as paths_mod
from kiro_crew import agent
from kiro_crew.agent_files import OWNED_KIRO_AGENT_FILES
from kiro_crew.agent_sdk.tool_search import (
    CUSTOM_AGENT_JOB_TOOLS,
    DESKTOP_CHAT_TOOLS,
    JOB_TOOLS,
    job_tool_ids,
    kas_never_defer_ids,
    session_server_job_ids,
    spec_grants_tool_search,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
from kiro_crew.mcp_discovery_managed import _MANAGED_SERVER_TOOL_MODULES

_SHIPPED_AGENTS = {name[: -len(".json")] for name in OWNED_KIRO_AGENT_FILES}

#: The most schema tokens each row may add to every request of its agent, in the
#: engine's own count (:func:`_engine_tokens`). Each is the figure KAS 3.2.0
#: reported for that agent's row (``tools.mcp.tokens`` of its context breakdown at
#: session start: 3,113 for the default agent, 1,126 for a worker, 7,237 for the
#: pipeline conductor, 7,381 for the goal conductor and the team lead) plus 5%,
#: rounded up to the next 50. A row that outgrows its budget drops a tool or
#: shortens a description; raising a budget is a decision to spend those tokens
#: in every request, made here in the open.
JOB_TOOL_BUDGETS: dict[str, int] = {
    # 4,673: 3,182 for the sub-agent tools and ``mcp_server_wait``, 1,491 for the six
    # most used small tools (``_MAIN_CHAT_MOST_USED``); plus 5%, the next 50 up (4,950);
    # then +15 for the ``mode`` argument of ``memory_recall``, which names what each of
    # its five searches takes (46 tokens measured: 4,919 -> 4,965, the row's exact size);
    # then +18 for its ``open`` mode and the ``id`` that mode takes (74 characters, 35 of
    # description and 39 of schema: 4,965 -> 4,983, the row's exact size); then +19
    # for the bound ``spawn_sub_agents`` cuts each ``prompt`` to, served as its
    # ``maxLength`` and named in its description (4,983 -> 5,002, the row's exact size);
    # then +61 for ``until_pid`` on ``wait``, so a wait on a background build ends when
    # the build exits (5,002 -> 5,063, the row's exact size); then +80 for
    # ``spawn_run``'s ``task_kind`` argument, its four kinds and the ``tasks[]`` key
    # that overrides it (5,063 -> 5,143, the row's exact size); then cut by the
    # prompt diet (2026-12, -676 tokens: 5,104 -> 4,428, from the shorter spawn and
    # core descriptions), set to that plus 5%, the next 50 up. ``search_chat_history``'s
    # ``window`` argument (+14) fits inside that margin.
    "kirocrew": 4_650,
    # 1,200 for ``work_brief``, ``work_report`` and ``mcp_server_wait``; then +2,300
    # for ``spawn_run``, the sub-agent tool a worker hands the independent parts of
    # its item to when the engine mounts none of its own (2,165 measured, plus 5% of it: 1,200 -> 3,473, the next 50 up),
    # because ``spawn_run``'s description carries the installed agent roster and so
    # moves a little per host; then +29 for what an omitted ``model`` runs on and
    # what tasks without ``isolate`` share (3,365 -> 3,394, inside the budget); then
    # cut by the prompt diet (2026-12, -296 tokens: 3,373 -> 3,077), set to that plus
    # 5%, the next 50 up.
    "kirocrew-worker": 3_250,
    # The same row as ``kirocrew-worker``: a Bot's worker carries the same rule to hand
    # the independent parts of its item to sub-agents (``split_line``).
    "kirocrew-mate-worker": 3_250,
    # ``nothing_to_do`` alone, 257 measured with :func:`_engine_tokens`; plus 5%, the
    # next 50 up; then cut by the prompt diet (2026-12, -16 tokens: 257 -> 241), and
    # that plus 5%, the next 50 up, is still 300; then +6,050 for the conductor's
    # dispatch row less ``wait``, ``session_status``, ``work_brief`` and
    # ``monitor_start`` (5,767 measured: 241 -> 6,008, plus 5%, the next 50 up), so a
    # Bot's first dispatch, ledger write and patrol read each skip a load step.
    "kirocrew-mate-conductor": 6_350,
    # 7,653 with ``mcp_server_wait`` (63 tokens, on every row): the next 50 up; then
    # +50 for the ``git_commit`` acceptance shape in ``work_ledger_record``; then +100
    # for the reach sentence on the session_send, session_read_message and
    # session_close ``target`` fields (108 measured: 7,733 -> 7,841, the next 50 up),
    # so a fenced caller learns the rule before a refusal teaches it; then +150 for a
    # worker's trigger list, ``skills`` on ``session_create`` and ``work_dispatch``
    # (137 measured: 7,841 -> 7,978, the next 50 up); then +100 for the recheck time
    # a ``pending`` verdict names, ``pending_wake_at`` on ``work_ledger_record`` (73
    # measured: 7,978 -> 8,051, the next 50 up); then +50 for a session's context
    # scope, ``include_lessons`` and ``include_memory`` on ``session_create`` (95
    # measured, 8,158 with it on the current base, the next 50 up); then +50 for
    # ``until_pid`` on ``wait`` (61 measured: 8,158 -> 8,219, the next 50 up); then
    # +800 for ``resource_status`` and ``session_status`` (815 measured: 8,219 ->
    # 9,034, the next 50 up): the host check before every dispatch wave and the
    # read after a dispatch each cost a model step of about 3 seconds for the load;
    # then +50 for the message limits ``session_create``, ``session_send`` and
    # ``work_dispatch`` serve, and the ``decision`` and ``goal`` limits of
    # ``work_ledger_record`` (45 measured: 9,036 -> 9,081, the next 50 up), so a
    # message over a limit is cut before it is sent and not refused after; then +100
    # for ``guidance`` on ``work_dispatch``, served in every build but LTS since worker
    # guidance left Feature previews (88 measured: 9,089 -> 9,177, the next 50 up);
    # then cut by the prompt diet (2026-12, -202 tokens: 9,177 -> 8,975, the next 50
    # up), from ``resource_status``, ``session_status`` and ``wait``; then +50 for
    # ``deliver`` on ``monitor_start``, its one-line description cut to the minimum (38
    # measured: 8,990 -> 9,028, the next 50 up).
    "kirocrew-pipeline-conductor": 9_050,
    "kirocrew-security-conductor": 9_050,
    # 7,808 with it: the next 50 up; then +50 for the ``git_commit`` shape; then +100
    # for the same reach sentence (7,888 -> 7,996, the next 50 up); then +150 for
    # ``skills`` (7,996 -> 8,133, the next 50 up); then +100 for ``pending_wake_at``
    # (8,138 -> 8,211, the next 50 up); then +100 for ``include_lessons`` and
    # ``include_memory`` (8,211 -> 8,306, the next 50 up); then +50 for ``until_pid``
    # on ``wait`` (8,318 -> 8,379, the next 50 up); then +800 for ``resource_status``
    # and ``session_status`` (8,379 -> 9,194, the next 50 up); then +50 for the same
    # served limits (45 measured: 9,196 -> 9,241, the next 50 up); then +100 for the
    # same ``guidance`` field (88 measured: 9,249 -> 9,337, the next 50 up); then cut
    # by the prompt diet (2026-12, -202 tokens: 9,337 -> 9,135, the next 50 up); then
    # +50 for the same ``deliver`` argument (38 measured: 9,150 -> 9,188, the next 50 up).
    "kirocrew-conductor": 9_200,
    "kirocrew-ledger-conductor": 9_200,
    "kirocrew-team-lead": 9_200,
}

#: What the runtime fabric line adds to a row with its switch on, in the same count:
#: ``mcp_servers`` on spawn_run and spawn_sub_agents with its bound and which child an
#: omitted list narrows, and on the conductor rows the ``items`` batch and ``settle``
#: fields and what an omitted ``mcp_servers`` gives a ``session_create`` worker
#: (``fabric_fields.narrowed``). Measured truly on, on the merged tree: ``kirocrew``
#: 5,318, the pipeline and security conductors 9,256, the three goal-conductor rows
#: 9,416, a custom agent 3,550; each extra lifts main's budget to that on size, the next
#: 50 up. The custom agent's bound is keyed ``""``. Off every extra is 0, so off each
#: row is main's budget exactly.
_FABRIC_ON_EXTRA: dict[str, int] = {
    "kirocrew": 207,
    "kirocrew-pipeline-conductor": 200,
    "kirocrew-security-conductor": 200,
    "kirocrew-conductor": 200,
    "kirocrew-ledger-conductor": 200,
    "kirocrew-team-lead": 200,
    "": 170,
}


def _fabric_on_extra(row: str) -> int:
    """The tokens the fabric adds to *row* with the switch on; 0 off."""
    return _FABRIC_ON_EXTRA.get(row, 0) if runtime_fabric_on() else 0


def _served_tools(server: str) -> dict[str, dict[str, Any]]:
    """Name -> descriptor for every tool *server* answers ``tools/list`` with."""
    module = importlib.import_module(_MANAGED_SERVER_TOOL_MODULES[server])
    return {tool["name"]: tool for tool in module._list_tools()}


def _listed(tool_ids: Iterable[str]) -> dict[str, dict[str, dict[str, Any]]]:
    """One ``tools/list`` answer for each server *tool_ids* name.

    An answer builds every descriptor, so asking once per tool multiplies that
    cost by the tool count.
    """
    servers = sorted({tool_id.partition("::")[0] for tool_id in tool_ids})
    return {server: _served_tools(server) for server in servers}


def _engine_tokens(listed: dict[str, dict[str, dict[str, Any]]], tool_ids: Iterable[str]) -> int:
    """The listed tools' cost, computed the way the engine reports it.

    KAS's context breakdown counts a tool on the model's tool list as
    ``ceil(len(id + description + schema) / 4)``: the id it lists the tool under
    (``mcp_<server>_<tool>``), the description, and the input schema as compact
    JSON. The same sum over an agent's row reproduces the ``tools.mcp.tokens`` a
    live session reports to within six tokens on every row measured, with no
    engine running.
    """
    cost = 0
    for tool_id in tool_ids:
        server, _, name = tool_id.partition("::")
        cost += _schema_tokens(tool_id, listed[server][name])
    return cost


def _schema_tokens(tool_id: str, tool: dict[str, Any]) -> int:
    """:func:`_engine_tokens` of one tool whose descriptor is at hand."""
    server, _, name = tool_id.partition("::")
    listed_as = "mcp_" + server.replace("-", "_") + "_" + name
    schema = json.dumps(tool.get("inputSchema", {}), ensure_ascii=False, separators=(",", ":"))
    return -(-len(listed_as + tool.get("description", "") + schema) // 4)


# ── the declaration is data about shipped agents and real tools ──


def test_every_row_is_a_shipped_agent():
    assert set(JOB_TOOLS) <= _SHIPPED_AGENTS


@pytest.mark.parametrize("agent_name", sorted(JOB_TOOLS))
def test_every_declared_tool_is_served_by_its_server(agent_name):
    listed = _listed(JOB_TOOLS[agent_name])
    for tool_id in JOB_TOOLS[agent_name]:
        server, sep, name = tool_id.partition("::")
        assert sep and name, tool_id
        assert name in listed[server], f"{tool_id} is not a tool {server} serves"


@pytest.mark.parametrize("agent_name", sorted(JOB_TOOLS))
def test_a_row_names_each_tool_once(agent_name):
    ids = JOB_TOOLS[agent_name]
    assert len(set(ids)) == len(ids)


# ── the budget ──


def test_every_row_has_a_budget_and_no_budget_is_orphaned():
    """A row with no budget would ride in every request unmeasured."""
    assert set(JOB_TOOL_BUDGETS) == set(JOB_TOOLS)


@pytest.mark.parametrize("agent_name", sorted(JOB_TOOLS))
def test_each_row_fits_its_budget(agent_name):
    """A row's tools ride in every request of that agent, so a tool may join one
    (or a description may grow) only while the row still fits its budget."""
    cost = _engine_tokens(_listed(JOB_TOOLS[agent_name]), JOB_TOOLS[agent_name])
    extra = _fabric_on_extra(agent_name)
    assert cost <= JOB_TOOL_BUDGETS[agent_name] + extra, (
        f"{agent_name}: its job tools cost {cost} schema tokens per request, "
        f"over its budget of {JOB_TOOL_BUDGETS[agent_name]}"
        f" (+{extra} with the runtime fabric on)"
    )


#: The same bound for :data:`CUSTOM_AGENT_JOB_TOOLS`, which rides in every request
#: of every custom agent whose Crew servers Crew added. 3,188 measured with
#: :func:`_engine_tokens` (``spawn_run`` 2,049, ``spawn_sub_agents`` 749,
#: ``spawn_status`` 327, ``mcp_server_wait`` 63; ``spawn_run``'s description carries
#: the installed agent roster, so it moves a little per host); plus 5%, the next 50 up;
#: then +80 for ``spawn_run``'s ``task_kind`` argument, its four kinds and the ``tasks[]``
#: key that overrides it (the same 80 tokens the ``kirocrew`` row grew by); then cut
#: by the prompt diet (2026-12, -445 tokens: 3,337 -> 2,892, from the shorter spawn
#: descriptions), set to that plus 5%, the next 50 up.
CUSTOM_AGENT_JOB_TOOL_BUDGET = 3_050


def test_the_custom_agent_row_fits_its_budget():
    listed = _listed(CUSTOM_AGENT_JOB_TOOLS)
    for tool_id in CUSTOM_AGENT_JOB_TOOLS:
        server, _, name = tool_id.partition("::")
        assert name in listed[server], f"{tool_id} is not a tool {server} serves"
    cost = _engine_tokens(listed, CUSTOM_AGENT_JOB_TOOLS)
    extra = _fabric_on_extra("")
    assert cost <= CUSTOM_AGENT_JOB_TOOL_BUDGET + extra, (
        f"a custom agent's job tools cost {cost} schema tokens per request, "
        f"over its budget of {CUSTOM_AGENT_JOB_TOOL_BUDGET}"
        f" (+{extra} with the runtime fabric on)"
    )


#: The same bound for :data:`BOT_CONDUCTING_WORKER_JOB_TOOLS`, in every request of a
#: Bot's conducting worker in place of its agent's row: the Bot's chat's row
#: (``kirocrew-mate-conductor``) plus the plain worker's ``work_brief``, ``work_report``
#: and ``spawn_run``. 9,009 measured with :func:`_engine_tokens`; plus 5%, the next 50 up.
BOT_CONDUCTING_WORKER_JOB_TOOL_BUDGET = 9_500


def test_the_bot_conducting_worker_row_fits_its_budget():
    from kiro_crew.agent_sdk.tool_search import BOT_CONDUCTING_WORKER_JOB_TOOLS

    listed = _listed(BOT_CONDUCTING_WORKER_JOB_TOOLS)
    for tool_id in BOT_CONDUCTING_WORKER_JOB_TOOLS:
        server, _, name = tool_id.partition("::")
        assert name in listed[server], f"{tool_id} is not a tool {server} serves"
    assert len(set(BOT_CONDUCTING_WORKER_JOB_TOOLS)) == len(BOT_CONDUCTING_WORKER_JOB_TOOLS)
    cost = _engine_tokens(listed, BOT_CONDUCTING_WORKER_JOB_TOOLS)
    assert cost <= BOT_CONDUCTING_WORKER_JOB_TOOL_BUDGET, (
        f"a Bot's conducting worker's job tools cost {cost} schema tokens per request, "
        f"over its budget of {BOT_CONDUCTING_WORKER_JOB_TOOL_BUDGET}"
    )


#: The same bound for :data:`DESKTOP_CHAT_TOOLS`, in every request of a desktop agent chat
#: beside its agent's row: 4,928 measured with :func:`_schema_tokens` (3,166 for the eleven
#: Computer Use tools, 1,762 for the five the chat is given; ``computer_click`` 660,
#: ``computer_drag`` 624, ``screen_draw`` 903), plus 5%, the next 50 up.
DESKTOP_CHAT_TOOL_BUDGET = 5_200


def test_the_desktop_chats_tools_are_the_real_ones_and_fit_their_budget():
    """All of Computer Use and all that only this chat is given, no more. Both servers
    hide them here (the feature is off, the chat is no desktop one), so they are read
    from their declarations."""
    from kiro_crew import mcp_computer
    from kiro_crew.mcp_tools.catalog import desktop_screen, desktop_sessions

    served = {
        **{f"kirocrew-computer::{t['name']}": t for t in mcp_computer._tool_definitions()},
        **{
            f"kirocrew-core::{t['name']}": t
            for t in (*desktop_sessions.schemas(), *desktop_screen.schemas())
        },
    }
    assert sorted(served) == sorted(DESKTOP_CHAT_TOOLS)
    cost = sum(_schema_tokens(tool_id, tool) for tool_id, tool in served.items())
    assert cost <= DESKTOP_CHAT_TOOL_BUDGET, cost


def test_the_default_chat_lists_the_spawn_that_waits():
    """``spawn_sub_agents`` stays on the list although few turns use it. Behind the
    loader, small models asked to wait for their helpers and answer in the same reply
    started ``spawn_run`` and ended the turn, so the person got no answer in it (KAS
    replays: 0 of 25 waited, against 21 of 27 with the tool listed)."""
    assert "kirocrew-core::spawn_sub_agents" in JOB_TOOLS["kirocrew"]
    assert "kirocrew-core::spawn_run" in JOB_TOOLS["kirocrew"]


@pytest.mark.parametrize(
    "agent_name",
    [
        "kirocrew-conductor",
        "kirocrew-ledger-conductor",
        "kirocrew-team-lead",
        "kirocrew-pipeline-conductor",
        "kirocrew-security-conductor",
    ],
)
def test_every_conductor_lists_monitor_start(agent_name):
    """The gateway arms a goal's patrol itself, but a person can ask a conductor to check
    something every few minutes. Behind the loader, small models sent a worker to do it
    (KAS replays: 0 of 16 armed their own loop, against 14 of 18 with the tool listed)."""
    assert "kirocrew-core::monitor_start" in JOB_TOOLS[agent_name]


def test_no_budget_is_wide_enough_to_hold_a_whole_server():
    """The budget is what stops a row from becoming "defer nothing"."""
    smallest_server = min(
        sum(
            _schema_tokens(f"{server}::{name}", tool)
            for name, tool in _served_tools(server).items()
        )
        for server in ("kirocrew-core", "kirocrew-dashboard")
    )
    assert max(JOB_TOOL_BUDGETS.values()) < smallest_server


# ── the reader ──

_ALL_SERVERS = ["tool_search", "@kirocrew-core", "@kirocrew-dashboard", "@kirocrew-work"]


class TestJobToolIds:
    @pytest.mark.parametrize("agent_name", sorted(JOB_TOOLS))
    def test_a_spec_that_mounts_the_servers_gets_exactly_its_row(self, agent_name):
        assert job_tool_ids(agent_name, {"tools": _ALL_SERVERS}) == sorted(JOB_TOOLS[agent_name])

    @pytest.mark.parametrize(
        "agent_name",
        [None, "", "my-own-agent", "kirocrew-research", "example-app:assistant", "kirocrew-WORKER"],
    )
    def test_an_agent_with_no_row_lists_nothing(self, agent_name):
        """An operator's own agent, an app's agent and a crew member's template
        are not in the table, so their deferral is what it was."""
        assert job_tool_ids(agent_name, {"tools": _ALL_SERVERS}) == []

    def test_a_spec_saved_under_a_shipped_name_takes_that_row_for_what_it_mounts(self):
        """The table is keyed by name, so an operator's own spec that replaces a
        shipped agent under its name is read as that agent: it keeps direct the
        row's tools its own ``tools`` mounts, and nothing the row does not name."""
        own_spec = {
            "tools": ["tool_search", "fs_read", "@kirocrew-work/work_brief", "@my-server"],
            "mcpServers": {"kirocrew-work": {}, "my-server": {}},
        }
        assert job_tool_ids("kirocrew-worker", own_spec) == ["kirocrew-work::work_brief"]

    def test_both_workers_keep_spawn_run_direct(self):
        """The worker prompt tells a dispatched worker to hand the independent parts
        of its item to sub-agents, and ``spawn_run`` is the tool that does it when the
        engine mounts no sub-agent tool of its own, so the call is on its first turn's
        tool list. A Bot's worker is told the same (``split_line``)."""
        worker = job_tool_ids("kirocrew-worker", {"tools": _ALL_SERVERS})
        mate_worker = job_tool_ids("kirocrew-mate-worker", {"tools": _ALL_SERVERS})
        assert "kirocrew-core::spawn_run" in worker
        assert "kirocrew-core::spawn_run" in mate_worker
        assert worker == mate_worker

    def test_a_bots_conducting_worker_keeps_the_bots_dispatch_tools_direct(self):
        """A Bot's worker that holds the conducting kit dispatches and patrols as the
        Bot's chat does, so it takes the Bot's dispatch row plus its own item calls.
        Its ``kirocrew-dashboard`` arrives at session level, as the chat's does; a
        plain Bot's worker keeps its plain row."""
        from kiro_crew.agent_sdk.tool_search import BOT_CONDUCTING_WORKER_JOB_TOOLS
        from kiro_crew.mate_worker_conducts import conducting_worker_kit

        plain = {
            "tools": ["tool_search", "@kirocrew-core", "@kirocrew-work"],
            "allowedTools": ["@kirocrew-work/work_brief", "@kirocrew-work/work_report"],
            "prompt": "Worker.",
        }
        conducting = conducting_worker_kit(json.loads(json.dumps(plain)), one_call=True)
        assert job_tool_ids("kirocrew-mate-worker", plain) == sorted(
            JOB_TOOLS["kirocrew-mate-worker"]
        )
        assert job_tool_ids("kirocrew-mate-worker", conducting) == sorted(
            BOT_CONDUCTING_WORKER_JOB_TOOLS
        )
        # The Bot chat's row plus everything the plain worker keeps direct.
        assert set(BOT_CONDUCTING_WORKER_JOB_TOOLS) == set(
            JOB_TOOLS["kirocrew-mate-conductor"]
        ) | set(JOB_TOOLS["kirocrew-mate-worker"])
        # Tool Search off: the spec-only list misses the session-level dashboard.
        assert session_server_job_ids("kirocrew-mate-worker", plain) == []
        assert session_server_job_ids("kirocrew-mate-worker", conducting) == sorted(
            BOT_CONDUCTING_WORKER_JOB_TOOLS
        )
        # Revoking one kit grant is an approval change, not a switch-off: the row stays.
        revoked = {
            **conducting,
            "allowedTools": [
                r for r in conducting["allowedTools"] if r != "@kirocrew-work/work_ledger_record"
            ],
        }
        assert job_tool_ids("kirocrew-mate-worker", revoked) == sorted(
            BOT_CONDUCTING_WORKER_JOB_TOOLS
        )
        # The kit grant on another agent picks no other row.
        assert job_tool_ids("kirocrew-worker", conducting) == sorted(
            t for t in JOB_TOOLS["kirocrew-worker"] if not t.startswith("kirocrew-dashboard")
        )

    def test_a_bots_chat_keeps_its_dispatch_tools_and_quiet_end_direct(self):
        """A Bot's chat dispatches as a conductor does, so its dispatch and patrol
        tools ride with ``nothing_to_do``, the call a quiet heartbeat wake ends on.
        Its spec file never names ``@kirocrew-dashboard``: that server arrives at
        session level, and the row's dashboard tools are listed anyway."""
        bot_spec = {"tools": ["tool_search", "@kirocrew-core", "@kirocrew-work"]}
        left_out = {
            "kirocrew-core::wait",
            "kirocrew-core::monitor_start",
            "kirocrew-dashboard::session_status",
            "kirocrew-work::work_brief",
        }
        expected = (set(JOB_TOOLS["kirocrew-conductor"]) - left_out) | {
            "kirocrew-core::nothing_to_do"
        }
        assert job_tool_ids("kirocrew-mate-conductor", bot_spec) == sorted(expected)
        assert "kirocrew-dashboard::work_dispatch" in expected

    def test_only_a_bots_chat_counts_the_session_level_dashboard(self):
        """Another agent whose spec does not mount ``@kirocrew-dashboard`` gets none
        of its row's dashboard tools."""
        spec = {"tools": ["tool_search", "@kirocrew-core", "@kirocrew-work"]}
        assert not [
            t for t in job_tool_ids("kirocrew-conductor", spec) if t.startswith("kirocrew-dash")
        ]
        assert not [
            t
            for t in job_tool_ids("kirocrew-mate-conductor", spec, custom=True)
            if t.startswith("kirocrew-dash")
        ]

    def test_a_spec_under_a_shipped_name_that_mounts_no_row_tool_lists_nothing(self):
        own_spec = {"tools": ["tool_search", "@my-server"], "mcpServers": {"my-server": {}}}
        assert job_tool_ids("kirocrew", own_spec) == []

    def test_only_what_the_spec_mounts_is_listed(self):
        spec = {"tools": ["tool_search", "@kirocrew-work"]}
        assert job_tool_ids("kirocrew-conductor", spec) == [
            "kirocrew-work::accept_eval",
            "kirocrew-work::work_brief",
            "kirocrew-work::work_ledger_read",
            "kirocrew-work::work_ledger_record",
        ]

    def test_a_single_tool_grant_lists_that_tool_alone(self):
        spec = {"tools": ["tool_search", "@kirocrew-core/spawn_run", "@kirocrew-core/learn_add"]}
        assert job_tool_ids("kirocrew", spec) == ["kirocrew-core::spawn_run"]

    def test_the_wildcard_reaches_the_servers_the_spec_declares(self):
        spec = {"tools": "*", "mcpServers": {"kirocrew-core": {}, "third-party": {}}}
        assert job_tool_ids("kirocrew", spec) == sorted(JOB_TOOLS["kirocrew"])

    @pytest.mark.parametrize("spec", [None, {}, {"tools": None}, {"tools": ["fs_read"]}])
    def test_a_spec_that_mounts_no_declared_server_lists_nothing(self, spec):
        assert job_tool_ids("kirocrew", spec) == []

    @pytest.mark.parametrize("agent_name", sorted(JOB_TOOLS))
    def test_a_tool_outside_the_row_is_never_listed(self, agent_name):
        """Everything else a server serves stays deferred: the list is the row,
        whatever the spec mounts."""
        listed = set(job_tool_ids(agent_name, {"tools": _ALL_SERVERS}))
        everything = set(
            kas_never_defer_ids({"tools": _ALL_SERVERS}, lambda server: list(_served_tools(server)))
        )
        assert listed == set(JOB_TOOLS[agent_name])
        assert listed < everything
        assert "kirocrew-core::learn_add" in everything - listed

    def test_the_answer_is_the_same_for_every_session_of_an_agent(self):
        """Fixed per agent: the tool definitions its requests open with do not
        move between sessions, so the cached prefix stays valid."""
        spec = {"tools": list(reversed(_ALL_SERVERS))}
        assert job_tool_ids("kirocrew-worker", spec) == job_tool_ids(
            "kirocrew-worker", {"tools": _ALL_SERVERS}
        )


# ── the shipped specs ──


@pytest.mark.skipif(sys.platform == "win32", reason="the installers write POSIX launch paths")
def test_each_shipped_agent_gets_exactly_its_declared_set(tmp_path: Path, monkeypatch):
    """Run the real installers and read each declared agent's spec back: it grants
    the loader, and the set it keeps direct is its row, so every server a row names
    is one that agent's shipped spec mounts."""
    agents = tmp_path / "agents"
    agents.mkdir()
    mates = tmp_path / "mates" / "agents"
    launcher = tmp_path / "kirocrew"
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    launcher.chmod(0o755)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(agent, "_KIROCREW_BIN", str(launcher))
    monkeypatch.setattr(agent, "_KIRO_MCP_JSON", tmp_path / "kiro-global-mcp.json")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", hooks)
    monkeypatch.setattr("kiro_crew.apps.bridges._mcp_json_path", lambda: agents / "kirocrew.json")
    monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )

    agent.rebuild_agent_config()

    for name, row in sorted(JOB_TOOLS.items()):
        path = next(
            (d / f"{name}.json" for d in (agents, mates) if (d / f"{name}.json").is_file()), None
        )
        assert path is not None, f"{name} was not installed"
        spec = json.loads(path.read_text(encoding="utf-8"))
        assert spec_grants_tool_search(spec), f"{name} grants no loader"
        assert job_tool_ids(name, spec) == sorted(row), name
