"""The backend-identity comparisons the runtime path is allowed to make.

Split out of ``test_harness_parity.py`` (the file-line cap), which imports the table
under its old name.
"""

from __future__ import annotations

#: Backend-identity comparisons the runtime path is allowed to make, keyed by
#: ``(module, enclosing function)``, with why a table cannot answer instead. A
#: comparison against an ``ACP_BACKEND_*`` constant that is not listed here fails
#: :func:`test_every_runtime_path_identity_test_is_declared`.
_DECLARED_IDENTITY_TESTS: dict[tuple[str, str], str] = {
    (
        "src/kiro_crew/acp/runtime_tree_kill.py",
        "_engine_exits_on_eof",
    ): "Positive KAS gate: only the KAS engine keeps a lease file per open session and "
    "refuses a later load while its pid looks alive, so only its Windows teardown waits "
    "for the exit that deletes them; every other harness is terminated at once, and no "
    "table records which harness leases its sessions",
    (
        "src/kiro_crew/acp/session_handle_agent_turns.py",
        "_opens_agent_turn",
    ): "Positive KAS gate: only KAS marks a turn it starts with its own turn_start "
    "boundary, and its between-turns job frames must open no turn; every other member "
    "of ACP_BACKENDS_AGENT_STARTED_TURNS (claude) opens on any activity frame",
    (
        "src/kiro_crew/acp/session_handle_kas.py",
        "kas_job_call",
    ): "Positive KAS gate, as kas_command_call beside it: the _kiro/job/* client methods "
    "are KAS's own (JOBS.md), and the engine's extensionMethods list decides the rest",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "registry_record_waits",
    ): "codex is the one array harness whose own config's MCP servers Crew switches "
    "off (``acp.harness.codex``), so nothing but the session array can start a "
    "withheld server there and a registry withhold need not wait for a host frame; "
    "no capability table records which harness ignores its own MCP config",
    (
        "src/kiro_crew/acp/session_handle_tool_silence.py",
        "note_kas_subtask_frame",
    ): "Positive KAS gate (H5): only KAS streams a native sub-agent on its parent's own "
    "session, each frame naming the subtask in ``agentSubtaskId``; kiro-cli streams a "
    "child under the child's own ``sessionId``, so no table holds this answer.",
    (
        "src/kiro_crew/acp/runtime_session_create.py",
        "create_session",
    ): "the KAS engine that registered a member's agent loads the operator's global "
    "~/.kiro/steering tree itself, with no switch for it "
    "(kas_steering.inheritance_off_notice), so that session records the load as "
    "native; kiro-cli's launch record already carries it, and no other harness "
    "reads that tree",
    (
        "src/kiro_crew/acp/runtime_session_create.py",
        "_finish_create_session",
    ): "wording only: the Kiro CLI harness is the one launch that runs kiro-cli's v2 "
    "engine, which leaves out of its modes a file kiro-cli lists as the v3 agent "
    "format, so only its mode refusal may name that format "
    "(``side_readonly_spec.unavailable_mode_explanation``); the refusal itself is "
    "raised for every harness alike, and no capability table holds an engine version",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_mirrored_session_mcp",
    ): "codex-acp folds whitespace in every server name it registers (codex_name, "
    "codex's own adapter rule), so a Bot chat's record matches its offers under that "
    "spelling; no other harness renames a server it is handed",
    (
        "src/kiro_crew/acp/runtime_spawn_entry.py",
        "spawn",
    ): "moving kiro-cli's broken KAS extract aside and retrying is a repair for the "
    "KAS relay alone (kiro-cli's v3 engine copy); every other harness, Kiro CLI "
    "included, starts exactly as before",
    (
        "src/kiro_crew/acp/runtime_liveness.py",
        "_drain_stderr",
    ): "the broken-KAS-extract stderr latch feeds only the KAS repair; a non-KAS "
    "runtime never latches it. "
    '"V3 is currently not supported on this system" is kiro-cli refusing the v3 '
    "engine KAS runs on, so the host verdict it records is KAS's alone "
    "(``mark_backend_unservable`` of KAS). No other harness runs that engine, and "
    "recording it from another child would move KAS off a host on a line about "
    "something else.",
    (
        "src/kiro_crew/acp/session_handle_turn.py",
        "_build",
    ): (
        "the per-turn context breakdown and time-to-first-token opt-in is a "
        "_meta.kiro key only the KAS engine defines; every other harness must be "
        "sent a prompt without it"
    ),
    (
        "src/kiro_crew/acp/runtime_remote_workspace.py",
        "check_remote_workspace_supported",
    ): "A remote session environment is fenced by unmounting the built-in file and "
    "shell tools through the custom-agent tool allowlist KAS carries on the wire "
    "(kas_custom_agents). KAS is the only host that sends that allowlist, so a "
    "positive identity test refuses every other harness instead of letting one run "
    "the agent's local tools on the gateway machine.",
    (
        "src/kiro_crew/acp/session_handle_permissions.py",
        "reject_tool",
    ): "``_meta.kiro.rejectionReason`` on a one-time Deny is a key only the KAS engine "
    "reads (it hands the text to the model); every other harness must be sent the bare "
    "reject, so a positive identity test keeps the key off their wire.",
    (
        "src/kiro_crew/acp/runtime_host_requests.py",
        "_answer_unroutable_permission",
    ): "As ``reject_tool``: only the KAS engine reads ``_meta.kiro.rejectionReason``, here "
    "on the Deny of a request no open session reads, so the key stays off every other wire.",
    (
        "src/kiro_crew/acp/session_handle_turn.py",
        "_run_turn",
    ): "As ``reject_tool``: only the KAS engine reads ``_meta.kiro.rejectionReason``, here "
    "on the Deny of a request drained before the turn, so the key stays off every other wire.",
    (
        "src/kiro_crew/acp/session_handle_permissions.py",
        "_build_permission_event",
    ): "``_meta.kiro.consent`` on a permission request is KAS's own vocabulary (toolId "
    "plus consent capability). No other harness sends it, and reading it elsewhere would "
    "mint a non-shell verdict from a shape that backend never promised.",
    (
        "src/kiro_crew/acp/runtime_spawn_launch.py",
        "_switch_off_mcp_for_toolless_spawn",
    ): "``_kiro/mcp/toggle`` is a KAS engine extension notification, and only KAS starts "
    "the user's mcp.json servers for an agent that sets includeMcpJson false. "
    "Sending it to any other harness would put an unknown method on its wire.",
    (
        "src/kiro_crew/acp/runtime_spawn_launch.py",
        "_spawn_admitted",
    ): "Only native Kiro loads the alias agent files and workspace resource-inheritance "
    "setting used to bound skill metadata. Other harnesses must keep their own spawn plans.",
    (
        "src/kiro_crew/acp/runtime_spawn_launch.py",
        "_initialize_handshake",
    ): "``_meta.kiro.settings.memory`` is a KAS engine setting: while orchestrator memory "
    "is on, a local KAS process starts with native memory disabled so no device default "
    "can turn it on. No other harness defines the key, so a positive identity test keeps "
    "it off their handshake.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_guard_unresolved_mcp_refs",
    ): "Only kiro-cli launches the agent spec's own ``mcpServers`` (via ``--agent``) and "
    "reports each one's start, so only there is the spec's list the set an unattended run "
    "can wait for. KAS holds entries back by registry mode and keeps its own managed "
    "readiness wait; any other host may never report a spec server, and waiting there "
    "would cost every webhook and cron run the whole bound.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_unpooled_control_planes",
    ): "Kiro alone loads its native agent spec without a mirror or wire agent. "
    "Its unpooled managed stdio declarations need a per-session token override; "
    "other harnesses already carry identity through their own projections.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_session_label_elements",
    ): "The session label rides a per-session element for the same reason the token "
    "does in ``_unpooled_control_planes``: only native Kiro launches spec servers from "
    "a shared process with no session-valued environment. KAS carries the label on its "
    "per-session wire agent, and mirrored hosts project their own arrays.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_pooled_session_servers_and_ref_spec",
    ): "Only KAS subtracts a worker's stubbed servers from its projection, so only it keys the "
    "lookup by worker session (mcp_gateway.mate_overlays); only KAS shares one stub among a "
    "chat's agents and narrows each itself, so only it takes stubs without the per-tool grant.",
    (
        "src/kiro_crew/acp/runtime_session_setup.py",
        "_kas_worker_stub_names",
    ): "The subtraction set is consumed only by the KAS harness's projection "
    "(kas_custom_agents worker_stub_names); no harness property means 'this host "
    "projects the worker's servers itself and must withhold the stubbed ones'.",
    (
        "src/kiro_crew/acp/runtime_session_load.py",
        "load_session",
    ): "KAS alone must have its custom agents re-attached on resume, and no harness "
    "property means 'this host needs its agent re-sent'. Adding one would cost the "
    "kiro path an awaited step it does not need (H13). Its mode refusal also asks "
    "whether the harness is Kiro CLI's, as ``_finish_create_session`` does, for the "
    "wording alone.",
    (
        "src/kiro_crew/acp/session_handle_turn.py",
        "command_is_native",
    ): "``_kiro.dev/commands/execute`` is kiro-cli's own RPC. The positive test is what "
    "makes every other harness fail CLOSED onto the prompt transport instead of "
    "inheriting a kiro-only verb (H5/H6).",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "set_model",
    ): "KAS is deliberately absent from ``ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION``: it "
    "advertises the option and accepts the resolved id, so the member ladder would only "
    "add retries after a terminal failure and would turn a refusal into a silent "
    "stay-on-default. The reason is recorded at the branch.",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "ensure_served_default",
    ): "The served-default backfill reads kiro-cli's own ``currentModelId`` semantics. "
    "Another host reaching it would have its resolved id rewritten from a list it did "
    "not author. KAS has its own narrower arm: it moves only an ``auto`` default its "
    "own ``model`` select does not list, onto an id that select does list.",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "store_config_options",
    ): "KAS sends no ``models`` object, so its ``model`` select's ``currentValue`` is "
    "the only place it names the model a session runs. It stays out of "
    "``ACP_BACKENDS_ADVERTISED_MODEL_SELECTION`` because that select is its catalog, "
    "not its advertised list, so only the current value is adopted, and only here.",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "absorb_config_options",
    ): "From engine 0.66.117 KAS sends its ``model`` select in a "
    "``config_option_update`` rather than in ``session/new``, so on KAS that update "
    "runs the same select reader as the answer. Other backends keep their own "
    "select in the answer, and the update only replaces their options.",
    (
        "src/kiro_crew/acp/session_handle_model_selection.py",
        "settle_kas_model_select",
    ): "Only KAS answers ``session/new`` without the ``model`` select it then sends "
    "separately (engine 0.66.117 and later), so only a KAS start waits for it before "
    "the served-default check; every other backend's answer already carries its list.",
    (
        "src/kiro_crew/acp/session_handle_compaction.py",
        "_kas_compact_request",
    ): "``_kiro/session/compact`` is KAS's own extension verb, advertised in its "
    "``initialize`` extensionMethods. Every other ``ACP_BACKENDS_COMPACT`` member "
    "compacts on the ``/compact`` prompt, so the positive test keeps them on it.",
    (
        "src/kiro_crew/acp/session_handle_kas.py",
        "kas_command_call",
    ): "``_kiro/session/context``, ``_kiro/knowledge`` and ``_kiro/codeIntelligence`` are "
    "KAS's own extension verbs behind a person's ``/context``, ``/knowledge`` and "
    "``/code``. The positive test keeps them off every other harness's wire.",
    (
        "src/kiro_crew/acp/session_handle_dispatch.py",
        "_dispatch_events",
    ): "Only kiro-cli answers a cancelled prompt ahead of the ``_kiro.dev/metadata`` frame "
    "that bills it (live probe, 3.1.0), so only there does the stopped turn read one more "
    "frame. No other harness sends that frame, and the read would spend its grace on every Stop.",
    (
        "src/kiro_crew/acp/session_handle_turn.py",
        "_bill_frame",
    ): "A ``turn_completion`` is KAS's own billing frame, and the dispatch loop reads it "
    "only behind the same positive KAS gate (``_handle_update_frame``). Closing a cut "
    "turn bills it under that gate too, so no other harness's session_info_update is "
    "read as a bill (H5).",
    (
        "src/kiro_crew/acp/session_handle_updates.py",
        "_handle_update_frame",
    ): "KAS emits its own notification discriminants. The positive gate restores those "
    "displays without touching the kiro parser, and returns None for anything not "
    "KAS-specific so shared frames still fall through (H5).",
    ("src/kiro_crew/acp/session_handle_kas.py", "_observed_turn_boundary"): "An observed turn "
    "(a KAS workflow step's engine turn) ends on KAS's own ``turn_start``/``turn_end`` kinds, "
    "which ``kas_wire.turn_boundary`` parses. No other harness emits them or runs an engine turn "
    "Crew did not start, so every other host answers None rather than read a shape it never sent.",
}
