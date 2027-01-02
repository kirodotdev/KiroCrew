"""What a Kiro Crew stdio server has loaded by the time it has listed its tools.

An agent engine starts every MCP server of a session when the session starts and holds
the first prompt until each has answered ``initialize`` and ``tools/list``. Whatever a
server imports before that answer is paid on every session start, once per server, so a
server answers both before it imports its tool handlers (``kiro_crew.mcp_shared_listing``).

Each check runs the server's real entry in a fresh interpreter, feeds it the two
requests, and reads the modules loaded at the moment the list went out. Two bounds hold
that set: a named denylist, which says WHICH expensive graph came back, and a count of
package modules, which catches growth no name predicted.
"""

from __future__ import annotations

import http.server
import json
import socketserver
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_mcp_slim_entry import _child_env

from kiro_crew import mcp_entry
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Keep interpreter cold starts on one worker and module-scoped snapshots shared.
pytestmark = pytest.mark.xdist_group(name="mcp_listing_import_budget")

#: Never loaded before the list, by any server. Each is the root of a large graph that
#: only a tool call needs: the HTTP and cloud client stacks, the agent client, the CLI,
#: the OS sandbox, the gateway's side of the MCP socket, the conversation store, and the
#: two facades that load every sub-agent and tool handler. ``jsonschema`` is never
#: loaded at all: every server validates its config before the list, with the in-house
#: ``kiro_crew.config.schema_check`` (jsonschema and its stack cost ~3 MB RSS a server).
#: Neither SQLite driver loads either: the text sanitizer every listing runs reads its
#: CJK helpers from ``kiro_crew.cjk_script``, not from ``kiro_crew._sqlite_compat``.
FORBIDDEN_BEFORE_THE_LIST = (
    "aiohttp",
    "awscrt",
    "boto3",
    "botocore",
    "jsonschema",
    "pysqlite3",
    "slack_sdk",
    "kiro_crew.acp.client",
    "kiro_crew.cli",
    "kiro_crew.history",
    "kiro_crew.mcp_core",
    "kiro_crew.mcp_gateway.manager",
    "kiro_crew.mcp_tools.spawn",
    "kiro_crew.sandbox",
    "kiro_crew.session",
    "kiro_crew.subagent",
    "sqlite3",
)

#: command -> the most ``kiro_crew`` modules it may hold when it has listed. A ceiling
#: with room for the modules one platform loads and another does not; a change that needs
#: more names what it added and why a listing needs it, or moves the import behind the
#: list. Lower a figure when a change brings the count down.
#: Raised by 1 for ``mcp-cron`` (355 to 356) and ``mcp-mate`` (350 to 351): the structured
#: credential detectors are on by default, so the first ``redact_credentials`` call a listing
#: makes loads ``kiro_crew.redaction_seams`` and the ``security.redaction_structured`` package
#: (the two servers sat one module under their old ceilings, and ``mcp-core`` and
#: ``mcp-guide`` had room). The redactor runs on the listing's output, so the import cannot
#: move behind the list.
#: Raised by 1 again for ``mcp-core``, ``mcp-cron``, ``mcp-guide`` and ``mcp-mate``: the app
#: manifest parser loads ``kiro_crew.apps.manifest_memory_providers``, the
#: ``memoryProviders`` section's own small module, which the manifest dataclass needs at import.
#: Raised by 1 for ``mcp-core`` (486 to 487): the line-cap split of ``kiro_crew.hooks``
#: moved ``HookManager`` into the owner ``kiro_crew.hook_runtime.hook_manager``, which the
#: facade imports with the rest of its owners; the module count rose by that one file and
#: nothing new loads.
#: Raised by 1 for each server: the rule table reads headers and encoded credentials in
#: two modules of its own (``redaction_structured.headers`` and ``.encoded``) where
#: ``.protection`` was one.
#: Raised by 1 for each server: the line-cap split of ``security.argv_floor_ssh`` moved
#: the ssh verb gate into the owner ``security.argv_floor_ssh_gate``, which the floor
#: imports with the rest of its owners; the module count rose by that one file and nothing
#: new loads.
#: Raised by 1 again for all four: the ssh-to-self floor's substitution-body check lives in
#: its own module, ``kiro_crew.security.argv_floor_ssh_bodies``, which the deny floor that
#: every listing already loads imports.
#: Raised by 1 for each server: ``edition_locks.relay_selected``, which the composition
#: root asks, reads the relay switch through ``remote_control.hosting`` (a stdlib-only
#: leaf), since an unset ``tunnel.relay_enabled`` decides by the Crew's credential; the
#: module count rose by that one file and nothing else loads. The relay client itself
#: loads only when a tunnel starts (``platform.bootstrap.LazyRelayTunnelProvider``).
#: Raised by 1 for ``mcp-core`` (491 to 492): the resource-subscription tools'
#: declarations live in their own ``kiro_crew.mcp_tools.catalog.resources``, which
#: the core listing loads from ``mcp_tools.DOMAIN_MODULES`` like every other domain.
#: Raised by 1 for ``mcp-core`` (492 to 493): a Heartbeat's active hours live in their
#: own ``kiro_crew.member_goals_hours``, which keeps ``member_goals`` under the line cap
#: and which ``member_goals`` (loaded by the listing's ``validation`` schemas) imports;
#: the module count rose by that one file and nothing else loads.
#: Raised by 3 for all four servers by the git/tar self-target floor: ``argv_floor`` imports
#: every owner when ``kiro_crew.security`` loads so a patch through the facade reaches each
#: holder of a name, and this PR adds three owner modules -- ``argv_floor_git_tar`` (the
#: floor), ``argv_floor_tar`` (the line-cap split of its tar grammar) and
#: ``argv_floor_ssh_operand`` (the line-cap split of the ssh operand reader). The security
#: package loads before the list, so the owners cannot move behind it; nothing else loads.
#: Raised by 1 for ``mcp-core`` (496 to 497) and ``mcp-mate`` (359 to 360): the self-kill
#: floor reads the Windows by-name kill programs through its own
#: ``kiro_crew.security.self_kill_windows``, which ``argv_floor_self`` imports; the module
#: count rose by that one file and nothing else loads (``mcp-cron`` and ``mcp-guide`` had room).
#: Raised by 1 for all four: the credential redactor reads Unicode's default-ignorable
#: table from the leaf ``kiro_crew.default_ignorable`` (moved there from the artifact
#: store's tag rules, so both share one pinned table); that one file is the whole rise.
#: Raised for the managed-environment lane: the default context the composition root
#: builds wraps its provisioner provider and dashboard contributor in the lane's
#: (``kiro_crew.managed_env`` and ``.provider``: 2 modules for ``mcp-core`` and ``mcp-mate``,
#: 1 for the other two, which have no more room). The lane's client, engine and settings load only
#: when it is used.
#: Raised by 1 for all four: the git/tar self-target floor's GNU ``parallel`` replacement
#: readings move to ``kiro_crew.security.argv_floor_git_tar_parallel``, which the deny-gate
#: security path imports eagerly, so one more module loads before the listing on every server.
#: Raised by 1 for each server: every thread pool ``kiro_crew.executors`` builds is now a
#: ``kiro_crew.enqueue_only_pool.EnqueueOnlyThreadPoolExecutor``, which the module imports
#: at its top (it was imported inside ``configure_default_executor()`` alone); that
#: stdlib-only module is the one file added, and nothing else loads.
#: Raised by 1 for each server: the line-cap split of ``security.argv_floor_git_tar`` moved
#: the git grammar it reads a git argv with into the owner ``security.argv_floor_git_grammar``,
#: which the facade imports with the rest of its owners; the module count rose by that one
#: file and nothing new loads.
#: Raised by 1 for each server: the line-cap split of ``security.deny_gate`` moved its
#: substitution-nesting cap into ``security.deny_gate_nesting``, which the deny gate imports
#: when the security package loads; the module count rose by that one file and nothing new
#: loads.
#: Raised by 1 for each server: the manifest's ``contributes`` block reads its Sessions New
#: rows from the new owner ``apps.manifest_session_create``, which ``manifest_contributes``
#: imports; the module count rose by that one file and nothing new loads.
#: Raised by 1 for ``mcp-mate`` (368 to 369): the memory-change card tools read their
#: limits and kind names from ``kiro_crew.change_card_memory``, a ``typing``-only leaf;
#: that one file is the whole rise.
#: Raised by 1 for ``mcp-core`` (505 to 506): the App Store search's declaration lives in
#: its own ``kiro_crew.mcp_tools.catalog.app_store``, which the core listing loads from
#: ``mcp_tools.DOMAIN_MODULES`` like every other domain.
#: Raised by 1 for each server: config validation checks the schema with the in-house
#: ``kiro_crew.config.schema_check`` instead of importing ``jsonschema`` (66 modules,
#: none of them ``kiro_crew``); that one file is the whole rise.
#: Raised by 1 for ``mcp-core`` (507 to 508): the AWS access tool's declaration lives in
#: its own ``kiro_crew.mcp_tools.catalog.aws_access``, which the core listing loads from
#: ``mcp_tools.DOMAIN_MODULES`` like every other domain.
#: Raised by 1 for each server: the line-cap split of ``config.sections_agent`` moved the
#: skip-permissions reader into the owner ``config.sections_agent_permissions``, which the
#: ``sections`` facade imports with the rest of its owners; that one file is the whole rise.
#: Raised by 1 more for ``mcp-core``: a pin row now freezes a deleted copy's
#: ``agentTools``, so the core listing's ``app_agent_tools.shipped_tools`` reads that block
#: through ``kiro_crew.apps.builtin_adoption_pins`` (a stdlib-only loader); that one file
#: is the whole rise, and a table that freezes no ``agentTools`` still never loads it.
#: Raised by 1 for ``mcp-cron``, ``mcp-guide`` and ``mcp-mate``: a pin row now freezes a
#: deleted copy's ``credentialMasks`` (Notes' ``state/``), so the built-in mask leg the
#: ``security`` import reads for its static rows loads the same loader
#: (``credential_masks.pin_table_may_freeze``) on every server; that one file is the whole
#: rise, and ``mcp-core``, which already loads it for ``agentTools``, does not move.
#: Raised by 1 for each server: the manifest's ``l10n`` block lives in its own
#: ``kiro_crew.apps.manifest_l10n``, which ``manifest_sections`` imports back (that file
#: stood at the 1,600-line split threshold); that one file is the whole rise.
#: Raised by 1 more for ``mcp-core`` (510 to 511): its list asks the gateway for the
#: third-party agent tools the owner approved (``GET /api/app-tools/list``), through
#: ``kiro_crew.mcp_core_parts.gateway``, the client the small servers use; every module
#: that client imports was loaded already, so the count rose by that one file.
#: Raised by 1 for each server: the line-cap split of ``security.argv_floor_ssh`` moved
#: its same-line variable-assignment reader into the owner ``security.argv_floor_ssh_assign``,
#: which the facade imports with the rest of its owners; the module count rose by that one
#: file and nothing new loads.
#: Raised by 1 for each server: ``security.shell_normalizer`` moved its
#: local-assignment value helpers into the new sibling ``security.shell_normalizer_values``
#: to stay under the 2,000-line cap, and imports them back; the module count rose by that
#: one file and nothing new loads.
#: Raised by 1 for each server on the runtime fabric line: the line-cap split of
#: ``config.sections_agent`` moved the skip-permissions reader into the owner
#: ``config.sections_agent_permissions``, which the ``sections`` facade imports with the
#: rest of its owners; that one file is the whole rise.
#: Raised by 1 for each server: ``mcp_gateway.claim`` reads a claim's start token on its
#: own pool, ``kiro_crew.mcp_gateway.claim_pool`` (so busy teardown work cannot hold a
#: claim), which it imports at its top; every module that pool imports was loaded
#: already, so that one file is the whole rise.
#: Raised by 2 for each server: the line-cap split of ``security.argv_floor_ssh`` moved its
#: word helpers into the owner ``security.argv_floor_ssh_words`` and its option grammar
#: into the owner ``security.argv_floor_ssh_options``, which the facade imports with the
#: rest of its owners; the module count rose by those two files and nothing new loads.
#: Raised by 1 for each server: the line-cap split of ``security.argv_floor_git_tar`` moved
#: its reads of a carried command into the owner ``security.argv_floor_git_tar_carried``,
#: which the facade imports with the rest of its owners; the module count rose by that one
#: file and nothing new loads.
#: Raised by 2 for each server: the line-cap split of ``security.shell_normalizer`` moved
#: its glob reading of a program name into the sibling ``security.shell_normalizer_globs``
#: and its nested-shell option run into ``security.shell_normalizer_options``, and imports
#: them back; the module count rose by those two files and nothing new loads.
#: Raised by 1 for ``mcp-core`` (519 to 520): ``session_ledger``, which core's list already
#: loads, imports ``kiro_crew.resolved_pass`` (a stdlib-only module that lets one ledger
#: call resolve each of its paths once); that one file is the whole rise.
#: Raised by 1 for each server: the git/tar floor asks the new owner
#: ``security.argv_floor_git_tar_local_forms`` whether a typed line is made wholly of a few
#: fixed local forms, and the facade imports it with the rest of its owners; the module
#: count rose by that one file, which imports only ``re``.
#: Raised by 1 for each server: the line-cap split of ``security.deny_gate`` moved its
#: shipped-row narrowings into ``security.deny_gate_narrowing``, which the deny gate imports
#: when the security package loads; the module count rose by that one file and nothing new
#: loads.
#: Raised by 2 for ``mcp-core`` (522 to 524): the line-cap split of ``mcp_shared_dispatch``
#: moved its request readers into ``mcp_shared_dispatch_requests`` and its wake pipe into
#: ``mcp_shared_dispatch_wake``, which the ``mcp_shared`` facade imports with the rest of its
#: owners; the module count rose by those two files and nothing new loads (the other three
#: servers had room).
#: ``mcp-work`` joined at 381 (380 loaded): it declares itself in
#: ``kiro_crew.mcp_work_tool_list`` and lists before ``kiro_crew.mcp_work`` loads, so it no
#: longer pays the handler import (and, with a relay, not the boot either) before its list.
#: ``mcp-panel`` joined at 456 (455 loaded): it declares itself in
#: ``kiro_crew.mcp_panel_tool_list`` and lists before ``kiro_crew.mcp_panel`` loads. Its
#: ``dashboard_save`` text reads ``dashboard_agentic.AGENTIC_RETRY_BUDGET``, so the crew log
#: entry types and the template manifest load with the list; with a relay none of it does.
#: ``mcp-dashboard`` joined at 383 (382 loaded): its names, descriptions and schemas are in
#: ``kiro_crew.mcp_dashboard_tool_list``, and ``kiro_crew.mcp_dashboard`` joins its handler
#: rows to them by name after the list is out.
#: Raised by 1 for ``mcp-panel`` (456 to 457): two line-cap splits of the runtime fabric
#: line, ``config.sections_agent_permissions`` and ``crew_log.session_tree_cycles``, load
#: with the files they were split from; nothing new loads.
#: Raised by 10 for ``mcp-core`` (525 to 535): the spawn tools' description names the auto
#: sub-agent cap, which is 64 where chats share an engine and 32 where they do not, so
#: ``host_memory`` asks ``limits_off.unless_unshared``; its sharing decision loads
#: ``limits_off``, ``agent_sdk.chat_runtime_sharing`` and what that imports (``acp``,
#: ``acp.chat_runtime_sharing``, ``runtime_ownership``, ``runtime_ownership_leases``,
#: ``runtime_spread``, ``kas_registry_loopback``, ``loopback_peer``,
#: ``shared_crew.preview``). Nothing in the denylist loads.
#: Raised by 1 for each server: the service-manager self floor lives in the new owner
#: ``security.argv_floor_self_service`` (``security.argv_floor_self`` sits at the line
#: cap), which the facade imports with the rest of its owners; the module count rose by
#: that one file and nothing new loads.
#: Raised by 1 for ``mcp-core`` (523 to 524) and ``mcp-mate`` (383 to 384): the
#: check-in save and restore of a goal removal lives in the new owner
#: ``kiro_crew.member_goals_check_ins`` (``kiro_crew.member_goals`` sits at the line-cap
#: target), which ``member_goals`` imports; the module count rose by that one file and
#: nothing new loads. The other servers had room.
#: Raised by 1 for ``mcp-core``, ``mcp-cron``, ``mcp-guide`` and ``mcp-mate`` (the others had
#: room): ``kiro_crew.lesson_validation``, which platform boot loads through
#: ``validation_parts.input_bounds``, builds its model-pin pattern at import from the
#: sentence-end marks in ``kiro_crew.sentence_marks``, so that one small module loads too.
#: The pattern is compiled at import, so the import cannot move behind the list.
#: Raised by 1 for ``mcp-core`` (525 to 526): the lesson tier names live in the leaf
#: ``kiro_crew.lesson_tiers``, which ``validation_parts.input_bounds`` reads so a relayed list
#: loads none of the lesson-validation chain. ``lesson_validation`` imports the leaf, so the
#: module count rose by that one file and nothing new loads. The other servers had room.
#: Raised by 4 for ``mcp-core`` (526 to 530) on the runtime fabric line: the
#: Runtime Fabric switch's ``kiro_crew.limits_off``, the agent permission section
#: ``kiro_crew.config.sections_agent_permissions``, and the two owners split out of
#: ``mcp_shared_dispatch`` (``mcp_shared_dispatch_requests``, ``mcp_shared_dispatch_wake``)
#: load before the list. The other servers had room.
#: Raised by 1 for ``mcp-core`` (530 to 531): the line-cap split of ``mcp_shared_dispatch``
#: moved its tool-call queue into ``mcp_shared_dispatch_queue``, which the ``mcp_shared``
#: facade imports with the rest of its owners; it imports only ``typing`` and
#: ``mcp_shared_wire`` at module level, so the module count rose by that one file and nothing
#: new loads. The other servers had room.
#: Raised by 1 for ``mcp-core`` (526 to 527): ``ComputerUseConfig`` and its parse live in
#: the new owner ``kiro_crew.config.sections_computer_use`` instead of
#: ``config.integration_sections``, which the config facade imports with the other
#: sections; the module count rose by that one file and nothing new loads. The other
#: servers had room.
#: Raised by 1 for ``mcp-core`` (527 to 528): the ssh floor's nested readings take their
#: words as written from the new owner ``security.argv_floor_ssh_written``
#: (``security.argv_floor_ssh`` sits at the line-cap target), which the facade imports with
#: the rest of its owners; the module count rose by that one file and nothing new loads. The
#: other servers had room.
#: Raised by 1 for ``mcp-core`` (528 to 529): ``kiro_crew.apps.manifest_guide_targets``, the
#: owner of the manifest's ``contributes.guideTargets`` block, which ``manifest_contributes``
#: imports beside the other block owners; it imports nothing of the package.
#: Main's raises and the runtime fabric line's add up for ``mcp-core``: 531 + 2 = 533,
#: and main's raise by 1 (``manifest_guide_targets``) on top: 533 + 1 = 534.
#: Raised by 1 for ``mcp-core`` (529 to 530): the Python inert-body classifier the heredoc
#: data view asks lives in the new owner ``security.argv_floor_self_python``
#: (``security.argv_floor_self`` sits at the line cap), which ``argv_floor_self`` imports;
#: the module count rose by that one file, which imports only ``ast``. The other servers had
#: room.
#: Raised by 1 for ``mcp-core`` (530 to 531): the per-verb CLI subcommand floor predicates
#: live in the new owner ``security.argv_floor_self_subcommand`` (``security.argv_floor_self``
#: sits at the line cap), which the facade imports with the rest of its owners; the module
#: count rose by that one file and nothing new loads. ``mcp-dashboard`` loads the same
#: facade and had no room left, so it rose by the same one file (384 to 385). The other
#: servers had room.
#: That raise by 1 holds on the runtime fabric line too: 534 + 1 = 535.
#: Raised by 2 for ``mcp-dashboard`` (384 to 386): main's list loads 384
#: (``config.live``, ``worker_guidance`` and ``security.argv_floor_self_python`` among them)
#: and the runtime fabric adds ``config.sections_agent_permissions`` and
#: ``session_directive``.
#: Both raises hold on the runtime fabric line: 535 + 1 = 536 for ``mcp-core`` and
#: 386 + 1 = 387 for ``mcp-dashboard``. The other servers had no room left on that
#: line, so each rose by that one file too: ``mcp-cron`` 388,
#: ``mcp-guide`` 382, ``mcp-mate`` 386, ``mcp-work`` 383, ``mcp-panel`` 459.
#: Raised by 1 for ``mcp-core`` (531 to 532) and ``mcp-dashboard`` (385 to 386): the
#: credential plan's NFKC and joined readings live in the new owner
#: ``security.redaction_structured.readings``, which ``redaction_structured.compat`` imports;
#: the module count rose by that one file, which imports only ``string``, ``unicodedata`` and
#: ``kiro_crew.default_ignorable``. The other servers had room.
#: Both raises hold on the runtime fabric line: 536 + 1 = 537 for ``mcp-core`` and
#: 387 + 1 = 388 for ``mcp-dashboard``. The other servers had no room left on that
#: line, so each rose by that one file too: ``mcp-cron`` 389,
#: ``mcp-guide`` 383, ``mcp-mate`` 387, ``mcp-work`` 384, ``mcp-panel`` 460.
#: Raised by 2 for every server: ``computer_use.types`` imports its tool vocabulary and its
#: cursor motion numbers from the new owners ``computer_use.types_tools`` and
#: ``computer_use.types_cursor_motion`` (``types`` sat at the line-cap target) and re-exports
#: them; the module count rose by those two files, which import nothing of the package, and
#: nothing new loads.
#: Raised by 1 for ``mcp-core`` (534 to 535): the line-cap split of
#: ``browser_harness.ops`` moved the walker-source assembly into
#: ``browser_harness.ops_walker``, which ``ops`` imports; the module count rose by that
#: one file and nothing new loads.
#: Raised by 1 more for every server: ``dashboard.session_favorites`` lives in its own
#: config owner, ``kiro_crew.config.sections_dashboard_favorites``, which the sections
#: facade imports with the rest of its owners; every module it imports was loaded
#: already, so that one file is the whole rise.
#: Main's raise by 2 holds on every server on the runtime fabric line. Each ceiling is the
#: larger of the server's count with the switch off and with ``KIROCREW_RUNTIME_FABRIC=1``
#: handed to it, as a gateway started with it on does: on, core loads the sharing
#: decision's nine modules named above, and ``mcp-work`` and ``mcp-dashboard`` load
#: ``kiro_crew.fabric_texts``.
PACKAGE_MODULE_CEILING = {
    "mcp-core": 550,
    "mcp-cron": 392,
    "mcp-guide": 386,
    "mcp-mate": 390,
    "mcp-work": 388,
    "mcp-panel": 463,
    "mcp-dashboard": 392,
}

#: The modules that read the two live values in the spawn tools' descriptions. They are
#: on core's listing path by design, so the bounds above hold what they import too.
LIVE_HINT_READERS = (
    "kiro_crew.history_metadata_line",
    "kiro_crew.subagent_parts.host_memory",
    "kiro_crew.subagent_parts.spawn_allowlists",
    "kiro_crew.subagent_standalone",
)

_MARK = "MODULES-AT-LIST "

#: Runs the server's entry on a stdin holding the two requests, and stops it where the
#: handler import would begin, printing what is loaded.
_PROBE = f"""
import io, json, os, sys
from kiro_crew import mcp_entry

read_fd, write_fd = os.pipe()
os.write(write_fd, sys.argv[2].encode("utf-8"))
os.close(write_fd)
sys.stdin = io.TextIOWrapper(io.open(read_fd, "rb"))
answer = mcp_entry._answer_before_handlers


def answer_then_stop(command, relayed=None):
    answer(command, relayed)
    sys.stdout.flush()
    sys.stderr.write({_MARK!r} + json.dumps(sorted(sys.modules)) + "\\n")
    raise SystemExit(0)


mcp_entry._answer_before_handlers = answer_then_stop
mcp_entry.slim_server([sys.argv[1]])
raise SystemExit("the entry returned without answering")
"""

_REQUESTS = "".join(
    json.dumps(frame) + "\n"
    for frame in (
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "budget", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
)


class _Policy(http.server.BaseHTTPRequestHandler):
    """The gateway reads a listing makes: this session's tool policy, and core's approved
    third-party agent tools, which an answer with no ``tools`` lists none of."""

    def do_GET(self) -> None:  # noqa: N802 - the handler protocol's name
        body = b'{"exclude": []}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


class _LoopbackServer(http.server.ThreadingHTTPServer):
    """Binds without ``HTTPServer.server_bind``'s host-name lookup, which can stall."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)


@pytest.fixture(scope="module")
def gateway_port() -> Iterator[int]:
    server = _LoopbackServer(("127.0.0.1", 0), _Policy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=FALLBACK_TIMEOUT_SECS)


def _listed(command: str, tmp_path: Path, port: int) -> tuple[list[dict], set[str]]:
    """The frames *command* answered, and the modules it held when it had answered."""
    (tmp_path / "home").mkdir(exist_ok=True)
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, command, _REQUESTS],
        env=_child_env(
            tmp_path,
            KIROCREW_PROJECT_DIR=str(tmp_path),
            KIROCREW_PORT=str(port),
            KIROCREW_SESSION_KEY="dashboard:budget",
        ),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stderr.splitlines() if line.startswith(_MARK)]
    assert done.returncode == 0 and marked, done.stderr[-4000:]
    frames = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    return frames, set(json.loads(marked[-1][len(_MARK) :]))


@pytest.fixture(scope="module")
def listed(
    tmp_path_factory: pytest.TempPathFactory, gateway_port: int
) -> dict[str, tuple[list[dict], set[str]]]:
    return {
        command: _listed(command, tmp_path_factory.mktemp(command), gateway_port)
        for command in sorted(mcp_entry.EARLY_ANSWERS)
    }


def test_every_ceiling_names_a_server_that_answers_early() -> None:
    assert set(PACKAGE_MODULE_CEILING) == set(mcp_entry.EARLY_ANSWERS)
    assert set(mcp_entry.EARLY_ANSWERS) <= set(mcp_entry.SLIM_SERVERS)


@pytest.mark.parametrize("command", sorted(PACKAGE_MODULE_CEILING))
def test_the_server_answers_both_requests_before_its_handlers_load(
    command: str, listed: dict[str, tuple[list[dict], set[str]]]
) -> None:
    frames, modules = listed[command]
    by_id = {frame.get("id"): frame for frame in frames}
    assert by_id[1]["result"]["serverInfo"]["name"].startswith("kirocrew-")
    assert by_id[2]["result"]["tools"], "the list went out empty"
    handler_module, _ = mcp_entry.SLIM_SERVERS[command]
    assert handler_module not in modules


#: What a Bot's tool list must not load or list while the ``decision_cards`` preview is
#: off, as it is in every listing here (the child's config sets no preview).
_DECISION_CARD_MODULES = (
    "kiro_crew.mcp_mate_decision_cards",
    "kiro_crew.dashboard.decision_cards",
    "kiro_crew.dashboard.handlers.decision_cards",
    "kiro_crew.dashboard.command_pictures",
)
_DECISION_CARD_TOOLS = {
    "decision_card",
    "decision_card_withdraw",
    "decision_card_list",
    "command_picture",
}


@pytest.mark.parametrize("command", ["mcp-core", "mcp-mate"])
def test_a_tool_list_with_the_decision_cards_preview_off_loads_nothing_of_them(
    command: str, listed: dict[str, tuple[list[dict], set[str]]]
) -> None:
    frames, modules = listed[command]
    assert [m for m in _DECISION_CARD_MODULES if m in modules] == []
    (listing,) = [frame for frame in frames if frame.get("id") == 2]
    assert _DECISION_CARD_TOOLS.isdisjoint(t["name"] for t in listing["result"]["tools"])


@pytest.mark.parametrize("command", sorted(PACKAGE_MODULE_CEILING))
def test_no_expensive_graph_is_loaded_before_the_list(
    command: str, listed: dict[str, tuple[list[dict], set[str]]]
) -> None:
    _frames, modules = listed[command]
    assert sorted(set(FORBIDDEN_BEFORE_THE_LIST) & modules) == []


@pytest.mark.parametrize("command", sorted(PACKAGE_MODULE_CEILING))
def test_the_package_modules_loaded_before_the_list_stay_under_the_ceiling(
    command: str, listed: dict[str, tuple[list[dict], set[str]]]
) -> None:
    _frames, modules = listed[command]
    package = sorted(name for name in modules if name.split(".")[0] == "kiro_crew")
    assert len(package) <= PACKAGE_MODULE_CEILING[command], (len(package), package)


def test_the_live_hint_readers_are_inside_cores_budget(
    listed: dict[str, tuple[list[dict], set[str]]],
) -> None:
    """Core's list reads the sub-agent ceiling, the parent's allowlists and the session's
    record. Were one of these readers not loaded here, the bounds would not be holding it."""
    _frames, modules = listed["mcp-core"]
    assert sorted(set(LIVE_HINT_READERS) - modules) == []


#: command -> the most ``kiro_crew`` modules its HANDLER module may load. The listing
#: bounds above stop at the list; these hold what loads right after it, in every chat,
#: whether or not a tool of that server is ever called. These small servers reach the
#: gateway through ``mcp_core_parts`` and never load the core server: importing
#: ``kiro_crew.mcp_core`` for its HTTP helpers took each of them to 750-970 modules.
#: Same rules as the listing ceiling: room for a platform's extras, lowered when a change
#: brings a count down.
#: Lowered by 29 for ``mcp-guide``, ``mcp-mate``, ``mcp-panel`` and ``mcp-work``: they import
#: the validation names from the ``validation_parts`` owners, so the facade and the owners
#: only it loads (cron schemas, member goals, monitoring, the artifact store) stay out.
#: Lowered by 180 for ``mcp-cron`` (305 loaded): the cron engine, the script runner, the
#: trigger client and the hook graph load on a tool's first call, not with the handlers.
#: Raised by 1 for ``mcp-cron`` (320 to 321) on the runtime fabric line: main's handlers
#: load 316, the fabric adds five (``config.sections_agent_permissions``,
#: ``sandbox_slice_reclaim`` and the three ``mcp_shared_dispatch_*`` owners).
#: Raised by 1 for ``mcp-cron`` (321 to 322): main's new owner
#: ``security.argv_floor_self_subcommand`` loads with the handlers.
#: Main's two new owners ``computer_use.types_tools`` and
#: ``computer_use.types_cursor_motion`` load with these handlers too, which main had room
#: for and the runtime fabric line did not: ``mcp-computer``, ``mcp-crew-log`` and ``mcp-debug`` 319 to
#: 321, ``mcp-cron`` 322 to 324. The same with the switch off and on.
HANDLER_MODULE_CEILING = {
    "mcp-computer": 321,
    "mcp-cron": 324,
    "mcp-crew-log": 321,
    "mcp-debug": 321,
    "mcp-guide": 351,
    "mcp-mate": 351,
    "mcp-panel": 371,
    "mcp-work": 291,
}

#: command -> what its handler module never loads. ``kiro_crew.validation`` eagerly imports
#: every one of its owners; these servers need a few names, read from the owners (the same
#: objects, so a patch through the facade still reaches them). They keep no database, so
#: neither SQLite driver loads.
FORBIDDEN_IN_A_SMALL_HANDLER = {
    command: ("kiro_crew.validation", "pysqlite3", "sqlite3")
    for command in ("mcp-guide", "mcp-mate", "mcp-panel", "mcp-work")
}
#: ``mcp-cron`` reads its schedule, store and model names from the ``cron_service``
#: owners and imports the cron engine, the script runner and the trigger client on a
#: tool's first call, so listing does not pay for them or the hook graph (about 7 MB RSS).
FORBIDDEN_IN_A_SMALL_HANDLER["mcp-cron"] = (
    "kiro_crew.cron",
    "kiro_crew.cron_script",
    "kiro_crew.cron_trigger",
    "kiro_crew.hooks",
)

#: ``mcp-computer`` starts only while Computer Use is on, once per session and sub-agent.
#: It reads the gateway client and the session-key check from the ``mcp_core_parts`` owners,
#: so the conversation store and the hook graph stay unloaded.
FORBIDDEN_IN_A_SMALL_HANDLER["mcp-computer"] = (
    "kiro_crew.history",
    "kiro_crew.hooks",
    "pysqlite3",
    "sqlite3",
)

_HANDLER_PROBE = f"""
import importlib, json, sys
importlib.import_module(sys.argv[1])
sys.stderr.write({_MARK!r} + json.dumps(sorted(sys.modules)) + "\\n")
"""


@pytest.mark.parametrize("command", sorted(HANDLER_MODULE_CEILING))
def test_a_small_servers_handlers_do_not_load_the_core_server(command: str, tmp_path: Path) -> None:
    handler_module, _ = mcp_entry.SLIM_SERVERS[command]
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", _HANDLER_PROBE, handler_module],
        env=_child_env(tmp_path, KIROCREW_PROJECT_DIR=str(tmp_path)),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stderr.splitlines() if line.startswith(_MARK)]
    assert done.returncode == 0 and marked, done.stderr[-4000:]
    modules = set(json.loads(marked[-1][len(_MARK) :]))
    assert handler_module in modules
    assert "kiro_crew.mcp_core" not in modules
    assert sorted(set(FORBIDDEN_IN_A_SMALL_HANDLER.get(command, ())) & modules) == []
    package = sorted(name for name in modules if name.split(".")[0] == "kiro_crew")
    assert len(package) <= HANDLER_MODULE_CEILING[command], (len(package), package)


_DASHBOARD_CALL_PROBE = f"""
import json, sys
from kiro_crew import mcp_dashboard
reply = mcp_dashboard._call_tool("chat_folder_tree", {{}})
sys.stderr.write({_MARK!r} + json.dumps([reply, sorted(sys.modules)]) + "\\n")
"""


def test_a_dashboard_tool_call_does_not_load_the_core_server(
    loaded_snapshots: tuple[set[str], tuple[str, set[str]], set[str]],
) -> None:
    """The client's verbs and the caller's resolvers come from ``mcp_core_parts``.

    Importing ``kiro_crew.mcp_core`` for those seven names took ``mcp-dashboard``
    from about 58 to 83 MB RSS after its first call.
    """
    _, (reply, modules), _ = loaded_snapshots
    # The stub answers every GET with the policy body, so the tree refuses its shape:
    # proof the request went out through the client.
    assert "/api/chat/folders" in reply, reply
    assert "kiro_crew.mcp_core" not in modules


#: Never loaded by a config load. Every server loads its config before it lists, so
#: what the load imports is on every server's floor. These are the roster and hook
#: graph (the artifact store, webhooks, metrics, milestones: about 124 modules, about
#: 3 MB RSS a server); the loader's unsafe-row check needs only ``kiro_crew.path_component``.
FORBIDDEN_IN_A_CONFIG_LOAD = ("kiro_crew.hooks", "kiro_crew.members")

_CONFIG_PROBE = f"""
import json, sys
from kiro_crew.config import KiroCrewConfig
cfg = KiroCrewConfig.load()
assert "keep" in cfg.agents and "../x" not in cfg.agents, sorted(cfg.agents)
sys.stderr.write({_MARK!r} + json.dumps(sorted(sys.modules)) + "\\n")
"""

#: Never loaded by core before its first call. ``run_mcp_core_server`` imports
#: ``kiro_crew.mcp_tools.sessions`` before it serves; that module needs one constant,
#: ``RECALL_ROLES``, which its owner ``kiro_crew.context_assembly.replay`` serves
#: without the agent and context-assembly graph.
FORBIDDEN_IN_CORE_BEFORE_A_CALL = ("kiro_crew.agent", "kiro_crew.context")

_IMPORTS_PROBE = f"""
import importlib, json, sys
for name in sys.argv[1:]:
    importlib.import_module(name)
sys.stderr.write({_MARK!r} + json.dumps(sorted(sys.modules)) + "\\n")
"""


@pytest.fixture(scope="module")
def loaded_snapshots(
    tmp_path_factory: pytest.TempPathFactory, gateway_port: int
) -> tuple[set[str], tuple[str, set[str]], set[str]]:
    tmp_path = tmp_path_factory.mktemp("loaded_snapshots")
    (tmp_path / "home").mkdir()
    # "keep" carries a starter, so the load cleans one (kiro_crew.control_chars).
    (tmp_path / "home" / "config.json").write_text(
        json.dumps({"agents": {"../x": {}, "keep": {"starters": ["Hi"]}}}), encoding="utf-8"
    )
    handler_module, _ = mcp_entry.SLIM_SERVERS["mcp-core"]
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            _CONFIG_PROBE + _DASHBOARD_CALL_PROBE + _IMPORTS_PROBE,
            handler_module,
            "kiro_crew.mcp_tools.sessions",
        ],
        env=_child_env(
            tmp_path,
            KIROCREW_PROJECT_DIR=str(tmp_path),
            KIROCREW_PORT=str(gateway_port),
            KIROCREW_SESSION_KEY="dashboard:budget",
        ),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stderr.splitlines() if line.startswith(_MARK)]
    assert done.returncode == 0 and len(marked) == 3, done.stderr[-4000:]
    config_modules, dashboard, core_modules = [json.loads(line[len(_MARK) :]) for line in marked]
    reply, dashboard_modules = dashboard
    return set(config_modules), (reply, set(dashboard_modules)), set(core_modules)


def test_a_config_load_cleans_the_roster_without_the_roster_graph(
    loaded_snapshots: tuple[set[str], tuple[str, set[str]], set[str]],
) -> None:
    """A disk read runs the unsafe-row check (the ``../x`` row is dropped) and still
    leaves the roster and hook graph unloaded."""
    modules, _, _ = loaded_snapshots
    assert sorted(set(FORBIDDEN_IN_A_CONFIG_LOAD) & modules) == []


def test_core_does_not_load_the_context_graph_before_a_call(
    loaded_snapshots: tuple[set[str], tuple[str, set[str]], set[str]],
) -> None:
    _, _, modules = loaded_snapshots
    assert sorted(set(FORBIDDEN_IN_CORE_BEFORE_A_CALL) & modules) == []
