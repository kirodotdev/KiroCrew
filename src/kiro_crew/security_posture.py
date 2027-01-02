"""Security-posture detail registry — the data behind Settings → Security.

Every count in this module is DERIVED from the live control it describes — never
a hardcoded number that can drift out of sync with what it covers — and each
control also resolves its concrete ``items`` so the dashboard can expand a row
into the real list instead of asking the reader to trust a pill.

Design contract:

- **Derived where a live list exists.** A count is always ``len(items)``, so the
  pill and the expanded list can never disagree. Seven controls resolve their
  items straight from the enforcing object (``sensitive_home_dirs()``,
  ``write_protected_home_paths()``, ``BUILTIN_DENIED_RULES``,
  ``SUSPICIOUS_BASH_PATTERNS``, the MCP dispatch registries, ``exfil_query_min_len()``,
  ``sel.audit_sources()``) — for those, drift is structurally impossible.
- **Three controls are curated, and are guarded by inverse tests.**
  ``_REDACTION_SINKS``, ``_CREDENTIAL_FAMILIES``, and ``_EXFIL_HEURISTICS`` have no
  single live list to enumerate (a redaction sink is a *call site*, a credential
  family is a *regex alternative*, a heuristic is a *branch*). Deriving a count
  from ``len()`` of a hand-written tuple would just relocate the original
  stale-number bug into this module, so each is paired with an
  **omission-detecting** test: the redaction registry is checked against every
  redactor call site in the package (with an explicit
  ``NON_EGRESS_REDACTION_MODULES`` allowlist), and the family/heuristic lists are
  checked against the live scanners. An omission — a curated list silently
  missing an entry — is the failure mode here, and only a test that
  detects an omission
  catches it, and a `len()` assertion never will.
- **Posture, not secrets.** Every item here is either a *public* control
  definition (a path pattern the agent is blocked from, a redaction sink's
  module, a credential FAMILY name) or a derived count. This endpoint never
  emits credential material, policy/profile rule CONTENTS (the governance
  ceiling the agent is fenced from — see the posture-only snapshot in
  ``handlers/security_governance_policy.py``), or user data. Sensitive-path entries are the *blocklist* itself,
  which is already documented in ``docs/architecture/security-deep-dive.md`` and is not a
  secret: knowing ``~/.aws`` is blocked does not help reach it.
- **One registry, two readers.** The dashboard renders it; ``test_security_posture``
  pins the derivation so a control that grows without its detail entry fails CI.

Redaction sinks are *named* in ``_REDACTION_SINKS`` rather than counted straight
from call sites, because a raw ``grep`` count would count comments, internal
non-egress uses, and every refactor. But the list is not trusted on its own: the
drift guard walks every redactor call site in the package and requires each
module to be either a registered sink or an explicitly-reasoned entry in
``NON_EGRESS_REDACTION_MODULES``. So the count means "egress paths covered" AND
cannot silently omit one.
"""

from __future__ import annotations

import importlib as _importlib
import sys as _sys
from typing import TYPE_CHECKING

from kiro_crew import _facade_mirror

# Modules that call a redactor but are NOT an output egress boundary, so they do
# not earn a `redaction_paths` row. Enumerated explicitly (rather than left
# implicit) because the drift guard in ``test_security_posture`` walks every
# redactor call site and requires each module to be either a registered sink or
# listed here — so a NEW egress path cannot be added without someone deciding
# which bucket it belongs in. That inverse check is the whole point: the failure
# mode is a silently omitted egress path, and only an omission-detecting test
# catches an omission.
NON_EGRESS_REDACTION_MODULES: frozenset[str] = frozenset(
    {
        # An owner question's name with invisible characters is redacted before they are
        # escaped, since the escaped form of a split credential would pass the display
        # redactor. It returns the text to the card's facts; each carrier redacts and sends.
        "owner_actions/request_kinds.py",
        # The cut a channel's inbound text takes: `row_cut.py` redacts it by the
        # transcript's own rule to find where a cut parts a credential, and
        # `channel_host/deliver.py` does the same for an event's JSON, each string
        # decoded. Neither sends anything; the turn's row is redacted where it is read.
        "row_cut.py",
        "channel_host/deliver.py",
        # A routine's name, which a model wrote, is redacted before it becomes its chat's
        # title and notice. It sends nothing; each surface that shows a chat redacts too.
        "dashboard/desktop_routine.py",
        # The title an app names for a chat it opens is redacted before it becomes the
        # chat's title. It sends nothing; each surface that shows a chat redacts too.
        "dashboard/crew_api_app_chats.py",
        # The output seams' table and scope: it applies no redactor and
        # emits nothing; the call-site scan matches the seam names its prose
        # lists (`redact(x)`, `redact_log_via_context`).
        "redaction_seams.py",
        # It redacts a tool's output only to count its bytes for `dashboard/crew_tool_data.py`;
        # the text is not kept.
        "acp/tool_call_facts.py",
        # Pinned memory redacts a pinned record's text before it goes into the
        # agent's prompt, as recalled memory is; the module emits nothing off the
        # host.
        "pinned_memory.py",
        "chat_names.py",  # judges the name of a new chat; it emits nothing
        # The Event service's resource source redacts a server's update text before it
        # stores the owed window on disk; the wake it sends is built by the registered
        # `dashboard/resource_wakes.py` sink, so this module emits nothing of its own.
        "events/resource_source.py",
        # The cron MCP-check note reads a text as the bell will store it, to choose
        # which jobs to name; it keeps and emits none of it.
        "notifications/cron_mcp_check_note.py",
        # A wake's event leaves out a model or version name the redactor would change: it
        # compares the two and gives the name as it was, or none.
        "dashboard/turn_end_event.py",
        # Search matches the redacted text shown in results; it emits nothing.
        "search_shown_text.py",
        # The SEL's memo of short strings its full pass left unchanged: it calls the
        # pass it is handed (`sel._redact_text_full`) and emits nothing; the SEL
        # writer is the egress.
        "sel_clean_text.py",
        # A check's governance-row batch: it runs the SEL helper's own redaction
        # on a coalesced line only to see whether it would be rewritten, and emits
        # nothing; the SEL writer is the egress.
        "decisions/audit_batch.py",
        # The cut the decision points share: it reads the credential plan only to learn
        # WHERE credentials are, so that no cut parts one, and puts an ellipsis in place
        # of a key the gate would not read in the request. It sends nothing. The text
        # leaves through its callers. decisions/points/message_steer.py,
        # compaction_keep.py, memory_recall.py and browser_harness/judge.py are
        # registered sinks, whose rows say which scanners run. The others (chat history,
        # skills_select.py, work_size.py, nudge_wake.py, irq.py, probes/gh_pr.py and the
        # browser's decide.py, reflex.py and frames.py) run no redactor of their own for a
        # request: decisions/gate.py (below) refuses one with a key it reads.
        "credential_cut.py",
        # Gate-side: the .crewmate reader runs `needs_redaction` on bundle text
        # only to REFUSE a file whose rules, crons or carried files hold a
        # credential-shaped string. It returns no redacted text.
        "crewmate_bundle.py",
        # The on-demand channel SDK installer: `redact_url` cuts pip's output and
        # the index it names to scheme and host before they reach the gateway log
        # and the install error, so a mirror credential in a URL is never logged.
        # It is not an agent-output egress path.
        "sdk_extras.py",
        "browser_harness/install.py",  # pip's log text via _redact_pip_output; not agent egress
        # Pure helper: `_run_apply_child` redacts the tail of the boot-time
        # `kirocrew update` child's output before it is stored as the armed update's
        # `pending_apply_error`. It emits nothing itself; the dashboard status route
        # that serves that stored text is the egress.
        "update_boot_apply.py",
        # Gate-side log line: `_log_rule` redacts a lesson rule only for the store's
        # own INFO lines. The stored rule is unchanged and nothing else is emitted.
        "learn.py",
        # Log-only: `redact_capability_in_path` is defined here (beside the relay
        # prefix) and masks the pane-relay capability in a path before it reaches the
        # SEL audit STORE (`_log_auth`'s `resources=`), which the log_redaction record
        # factory does not cover. It emits nothing to agent-output egress.
        "dashboard/token_auth_paths.py",
        # Owners of the `dashboard/stt_stream.py` sink: its calls, moved verbatim, under its row.
        "dashboard/stt_stream_local.py",
        "dashboard/stt_stream_wire.py",
        # Log-only: `_audit_denied` masks the pane-relay capability out of the SEL
        # operation/resources fields of a pre-handler denial (the SEL audit STORE,
        # not a logging handler). It redacts an audit record, not agent-output egress.
        "dashboard/server_runtime/security_middleware.py",
        # Log-only: `_refuse` masks the pane-relay capability out of the SEL
        # resources field of a refusal on the trusted-front port (the SEL audit
        # STORE, not a logging handler). It redacts an audit record, not
        # agent-output egress.
        "dashboard/trusted_front.py",
        # Pure helper: `value_row` redacts a held env value's JSON before it builds
        # the NAME=value pairs of the Claude settings row. It emits nothing; the
        # notice row it feeds (`append_and_surface`) is the egress.
        "dashboard/claude_settings_words.py",
        # The Claude child tool title on the parent session, redacted as the event is
        # built, like acp/session_handle_dispatch.py above. The event reaches the
        # browser through the runner's native cards, which are registered sinks.
        "acp/session_handle_claude_children.py",
        # The no-tools notice row's agent name, redacted before the row is handed to
        # `append_and_surface`; the transcript broadcast is the registered sink.
        "dashboard/agent_no_tools_notice.py",
        # The held opencode / MiMo Code project-config row's text and command rows,
        # redacted before the row is handed to `append_and_surface`; the transcript
        # broadcast is the registered sink.
        "dashboard/harness_project_config_notice.py",
        # The held Claude settings row's text and command rows, redacted before the row
        # is handed to `append_and_surface`; the transcript broadcast is the registered sink.
        "dashboard/claude_project_settings_notice.py",
        # The server and chat names of the runtime fabric's sign-in rows, redacted before the
        # row is handed to `append_and_surface`; the transcript broadcast is the registered sink.
        "dashboard/mcp_sign_in_elsewhere_fabric.py",
        # The name of the program that holds a chat's session, redacted before its notice row
        # is appended; the transcript broadcast is the registered sink.
        "dashboard/chat_recovery_fabric.py",
        # Masks an engine's id of a call only to find the call's row, which is stored under
        # the masked id; it emits nothing.
        "dashboard/cut_commands_fabric.py",
        # `kirocrew project-settings status`: values and hook commands, redacted before
        # they are printed to the owner's own terminal.
        "project_settings_cli.py",
        # Pure derivation: `collect` redacts each trigger row's name, owner and
        # target as it builds the inventory and emits nothing; the
        # `GET /api/automations` route that serves the rows is the egress.
        "automations_inventory.py",
        # Pure derivation: `shape_snapshot` runs the page's `page_safe_for` on each
        # bound field value before a widget block reads it, `redact_via_context` on
        # each string before the sanitizer seam, and `page_safe_for` again on the
        # finished body; it returns that body and emits nothing. The widget routes
        # that serve the snapshot are the egress.
        "dashboard/widget_snapshot.py",
        "dashboard_verify.py",  # redacts before cutting; the sink is member_dashboard_fields.py
        # Pure helper: `_page_safe` returns a masked, redacted copy of a fold value and
        # emits nothing. `dashboard/handlers/member_dashboard.py`, the registered sink,
        # re-exports it and puts that copy on the page.
        "dashboard/handlers/member_dashboard_page_safe.py",
        # Pure helper: `redact_note` returns a redacted copy and emits nothing. Its
        # only caller is `notifications/bridge.py`, the registered sink that hands
        # the copy to a transport.
        "notifications/bridge_egress.py",
        # Selects which redaction the OTLP host audit rows go through in a
        # process with no platform context (`_policy_redactor` returns the
        # companion's), and calls none itself. The rows are written by the SEL,
        # which is the sink.
        "metrics/provider.py",
        # Pure derivation: `redact_labels` takes the redactor as an argument and
        # applies it to labels it derived; the module emits nothing. The egress is
        # `dashboard/handlers/crew_workers.py`, the registered sink that passes the
        # display battery in.
        "crew_timeline.py",
        # Pure helper: `_reply_of` redacts the start of a wake turn's reply in full
        # before it keeps it for the Bot page; it emits nothing. The egress is
        # `dashboard/handlers/crew_workers.py`, the registered sink that serves it.
        "dashboard/crew_api_bot_wake_view.py",
        # It redacts nothing: it reads how often the installed context fell back to the
        # baseline redactor, so a list of names made with that one is not kept.
        "dashboard/crew_api_chat_list_fabric.py",
        # The bundled audit hook's own run: it redacts its error text, as the hook runner
        # does for every hook, and hands the result to that runner, which logs and shows it.
        "hook_audit_fabric.py",
        # Input, not output: `_clean` redacts a webhook message before the chat keeps it
        # and the agent reads it. What the chat then shows leaves through its own sinks.
        "dashboard/webhook_delivery.py",
        # Pure helper: `_read_entry` redacts a participant label read back from the
        # agent-editable metadata line and emits nothing. The egress is the slot
        # projection and `dashboard/handlers/members_roster.py`, the registered
        # sink that serves the Bots roster.
        "shared_crew/participants.py",
        # Pure helper: `redact` returns the redacted string and emits nothing. Its
        # only caller is `dashboard/warm_task_brief.py`, the registered sink that
        # posts the result.
        "dashboard/warm_task_brief_inputs.py",
        # Pure helper: `redact_whole` returns a redacted copy and emits nothing. Its
        # only caller is `dashboard/warm_task_brief.py`, the registered sink that
        # posts the welcome.
        "dashboard/warm_task_brief_check.py",
        # The blocked link cards' owner-only route (allowed hosts). It applies no
        # redactor; the call-site scan matches its
        # handler names (`api_redaction_allow_host`, ...).
        "dashboard/handlers/redaction.py",
        # Gate-side: the link-preview route runs the exfiltration scan and the
        # credential redactor on the URL it was asked to fetch only to REFUSE it
        # (`400 blocked_url`) when either flags or changes it, so a zero-click
        # fetch never carries what redaction removes.
        # Nothing it returns is redacted text, so it is a gate, not an egress sink.
        "dashboard/handlers/link_meta.py",
        # Gate-side, same shape as link_meta: the mediated-secret dispatcher runs
        # both redactors over every agent-supplied outbound value (URL, body,
        # headers, query) only to REFUSE the request (`MediationError`) when either
        # would change one, before the vault is ever read. Nothing it returns is
        # redacted text (the response is a fixed withheld constant), so it is a
        # refusal gate, not an egress sink.
        "secrets_mediation/dispatch.py",
        # Gate-side: the agent notification push and dismiss routes run the note
        # redactor on a caller's `key` only to REFUSE it (`400 key_would_be_redacted`)
        # when redaction would change it, so a stored key is exactly what was sent.
        # Nothing they return is redacted by this module, so it is a gate, not an
        # egress sink.
        "dashboard/messaging_api/agent_push.py",
        # Validator only: a dashboard package's model field NAME is run through the
        # redactor and the package is REFUSED when the output differs, because a
        # field name is served in the package's `fields` list and written into the
        # page's data island, where only VALUES are scrubbed. The redacted form is
        # used solely to name the offending field in the refusal, never emitted as
        # content, so this classifies a name rather than being an output boundary.
        "artifact_store/dashboard_package.py",
        # Validator only, the same ground: a dashboard package's `widgets` refusal
        # quotes what the author wrote (an id, a field name, a tone key), so the
        # refusal sentence is redacted before it is raised. Nothing it returns is
        # content; it scrubs its own error text, not an egress payload.
        "artifact_store/dashboard_widgets.py",
        # Drives the backup redaction pass and reports what it did, but applies no
        # redactor itself: the outbound bytes are rewritten in `snapshot_redact.py`,
        # which is the registered sink. What matches the call-site scan here are the
        # orchestration and reporting names (`_redacted_upload_copy`,
        # `_report_redaction`, `_report_redacted_bundle`).
        "snapshot.py",
        # Prints what a bundle's manifest says about its redaction
        # (``_report_redacted_bundle``). It calls no redactor.
        "snapshot_left_out.py",
        # Defines the shared external-text redactor used by output boundaries and
        # creation guards. It emits nothing itself.
        "external_text.py",
        # Gate-side: the KAS agent projection's env-literal check asks whether the
        # redactor WOULD change a third-party MCP server's literal env value and
        # WITHHOLDS the value from the wire when it would, and counts rather than
        # prints a key NAME it would change. Nothing it emits is redacted text.
        "acp/kas_env_literals.py",
        # Consumes that redactor as a yes/no predicate, not as a rewrite:
        # `is_dispatchable_member_name` asks whether a stored Crew Member name
        # WOULD need redaction and refuses the pin when it would. Nothing is
        # emitted here; the chat routes that act on the answer are the sinks.
        "members_parts/member_space.py",
        "members_parts/self_edit.py",
        # Gate-side: `clean_starters` asks whether a Bot's conversation starter
        # WOULD need redaction and leaves the starter out when it would, naming it
        # only by its place in the list. Nothing it returns is redacted text.
        "member_starters.py",
        # Gate-side, like `link_meta.py` above: the UI-guide catalog asks whether
        # the redactor WOULD change a proposed crewmate name/goal or MCP command,
        # args or url, and REFUSES the guide when it would. Nothing it returns is
        # redacted text.
        "guide_catalog.py",
        # The .crewmate writer: a part whose text the redactor would change is left
        # out of the file and named in the confirm view, never written redacted.
        "crewmate_bundle_export.py",
        # Validator only: `parse_model_id` runs both redactors on a model id read
        # from an engine fallback notice and DROPS the id when either would change
        # it. Only the unchanged id is ever returned, never redacted text.
        "acp/engine_fallback.py",
        # Inbound, like the `@prompt` mention read in the runner's prompt
        # assembly: a saved prompt that opted in as a slash command is redacted
        # as it is read, before its body joins the turn or its description joins
        # the command list. The turn and the dashboard route carry it out.
        "quick_prompts.py",
        # Gate-side the same way: a change card's reason and parameters are refused
        # when the redactor WOULD change them, and nothing it returns is redacted.
        "dashboard/change_cards_records.py",
        # Pure helper: `_scrubbed_reasons` runs each memory.send row's reason through
        # the memory scrubber as the gateway fills the card's params; it emits nothing.
        # The reason is shown only as a row label of the card preview, built by
        # `change_card_catalog_plans.py`, the registered sink.
        "dashboard/memory_send_caller.py",
        # Capture-side the same way: a skill.install card's reader redacts the file
        # names a registry's bundle lists as it reads them into the card's snapshot. It
        # serves nothing; the names leave as preview rows built through
        # `change_card_catalog_plans.py`, the registered sink.
        "dashboard/skill_card_readers.py",
        # Inbound / gate-side: redacts what comes IN or what a gate logs, not what
        # goes out to a human.
        "context.py",
        "context_assembly/session_start.py",
        "agent_parts/spec_build.py",
        # Capture-side, not egress: redacts a Slack thread's first message as it
        # is READ from Slack, before the text is kept for the model's fenced
        # thread-context block and for the transcript's display-only notice row.
        # It owns no output of its own. The model prompt is built by context.py
        # and the transcript is shown through the dashboard routes, which are the
        # surfaces that carry the text onward.
        "slack/thread_parent.py",
        # Capture-side as well: redacts thread replies as they are READ from
        # Slack, for the model's fenced thread-replies block. No output of its own.
        "slack/thread_replies.py",
        # Capture-side as well: redacts plan-canvas comments as they are READ from
        # Slack (getCanvas), before they reach the session. No output of its own.
        "slack/code_channels/comments.py",
        # Seam grading only: `_redact_all` is the grader `render_chunks` hands the
        # shared splitter, so a cut cannot leave a key's halves in two adjacent
        # messages. The Weixin answer's display redaction happens before it, at
        # the registered "Weixin steer receipts" sink's `redact_for_target` call in
        # `weixin/turn_renderer.py`, after the driver's stream redactor.
        "weixin/renderer.py",
        # Gate-side audit hygiene: the tool gate clips and redacts the tool labels
        # and refusal reason of each permission decision before writing them to
        # the SEL audit log. That is a local audit record, not an output bound for
        # a human or a third party.
        "permission_floor.py",
        # The same audit hygiene for the batch write guard's own refusal row
        # (``batch_guard.audit_refusal``), through permission_floor's helpers: a
        # local SEL record and a gateway log line, not an egress.
        "acp/batch_guard.py",
        # A line the engine's preload printed about its own changes, for the gateway log.
        "acp/kas_engine_edits_fabric.py",
        # Transfer-side log hygiene: both redact a URL down to scheme+host before it
        # reaches a gateway log line ("Downloading %s from %s", a fetch failure, a
        # manifest that overran its byte bound). The url is operator- or
        # manifest-supplied and its path or query can carry a token, so the redaction
        # keeps that out of the log ring and /api/logs. Neither module writes to a
        # human-bound or third-party output, so neither is an egress boundary.
        #
        # `download_to` also RETURNS its failure string with the url cut to
        # scheme+host and the exception reduced to its type, never `{exc}`. The
        # callers own where that string goes.
        "asset_downloader.py",
        "feature_videos_manifest.py",
        # Same transfer-side hygiene for the KAS engine installer: a fetch failure
        # names the manifest url with its path and query cut. The message reaches
        # the operator's own terminal (``kirocrew kas install``) and the gateway
        # log, neither a third-party boundary.
        "acp/kas_bundle.py",
        # Gate-side log hygiene: the update provider redacts an update command's
        # stderr before writing it to the gateway log. It is a boot-time
        # operational log line, not an output boundary bound for a human or a
        # third party — the redaction is defensive so a credential-bearing
        # installer error cannot leak into the log ring / /api/logs stream.
        "platform/update_provider.py",
        # The managed-venv shadow engine, same shape: it redacts a build child's
        # stderr IN FULL before cutting it into an error message. The operator
        # surface is the registered "Managed-venv update failures" sink
        # (platform/wheel_apply.py); redacting at capture is what keeps a
        # credential from being split by the cut and surviving in halves.
        "platform/wheel_engine.py",
        "platform/wheel_engine_build_child.py",
        # The release install's engine step cuts the same redacted stderr tail
        # (``_redacted_detail``) into its failure, which reaches the operator
        # through the same registered sink and the git routes' own progress feed.
        "platform/release_apply.py",
        # Pure helper: the CapabilityManager seam redacts a governance refusal's
        # reason (a caller's package id, an edition's skill names) into the
        # CapabilityResult it returns. It emits nothing itself; the dashboard
        # capability handlers that serve the result are the egress.
        "platform/capability_bound.py",
        # Same shape for a source install: redacts the tail of the npm build log
        # (an install can echo a registry URL carrying credentials) before it
        # becomes the failure message that the update paths show on their
        # progress card or print. Scrubbing at capture, not an output boundary.
        "frontend.py",
        # Same shape: redacts the unparseable LLM decomposition response before
        # writing the diagnostic ERROR line to the gateway log. Defensive log
        # hygiene so a response echoing a credential or exfiltration URL cannot
        # leak into the log ring / /api/logs stream; not an egress boundary.
        "task_planner.py",
        # Gate-side log hygiene, same shape as update_provider: redacts pip's
        # stderr tail (an app requirements.txt can name an index URL carrying
        # credentials) before the provisioning failure is written to the
        # gateway log and to the app backend's own log file. Defensive
        # scrubbing at the point of capture, not an output boundary.
        "apps/backend_runtime/provisioning.py",
        # Log hygiene, same shape: the loop-stall enrichment formats the loop
        # thread's innermost frame with the diag frame redactor before writing
        # it to the stall WARNING in the gateway log, so the frame's absolute
        # path carries no home directory into the log ring / /api/logs stream.
        # It is an operational log line, not an output boundary of its own.
        "dashboard/stall_enrichment.py",
        # Builds a crewmate's "waiting on you" list from its own thread, redacted the
        # way the sidebar preview is. It returns data and serves nothing: the list
        # leaves through `dashboard/crewmate_feed.py` into the crewmate's crew log,
        # and is shown only through the Dashboard page's data island.
        "dashboard/member_waiting.py",
        # Redacts a bot's own memory text the way the Memory page shows it. It returns
        # data and serves nothing: the rows leave through the bot's `memory_list` route
        # (`handlers/member_memory_self.py`) and its `crewmate.memory` card preview.
        "dashboard/member_memory_records.py",
        # Redacts a crewmate's goal and milestone text the same way before appending
        # it as a snapshot to that crewmate's own crew log. It serves nothing; the
        # snapshot is shown only through the Dashboard page's data island.
        "dashboard/crewmate_feed.py",
        # Gate-side log hygiene, same shape: the declared-name spec scan redacts
        # an agent name and the spec filenames it read from the user-writable
        # agents directory before naming them in the twin-specs WARNING in the
        # gateway log, so a credential-shaped name never enters the log ring /
        # /api/logs stream. The parsed spec it returns is untouched; the surfaces
        # that emit text derived from it are the registered sinks.
        "agent_discovery_parts/spec_reads.py",
        # Capture-side, not egress: the per-session MCP report scrubs a server
        # name and a failing server's startup error as it RECORDS them, so a
        # credential never enters the accumulator at all. Deliberately earlier
        # than the boundary — redacting first is what stops a credential being
        # split across this module's own length cap and surviving in halves. The
        # surfaces that SHOW the report are the registered sinks (the dashboard
        # slot snapshot and the live stream).
        "acp/mcp_session_report.py",
        # Capture-side too: scrubs a restored deferred row as it comes back OFF
        # DISK, before the label cap; the slot append that ships it is the sink.
        "dashboard/slot_buffers.py",
        # Same shape: the workflow previewer scrubs the script-authored strings it
        # RETAINS (an agent label, a prompt fallback label, a phase title) inside
        # `_bounded`, before its own 120-char title cap. Redacting first is the
        # whole point -- the response-level redactors match a credential by its
        # full shape, so cutting first can leave a prefix no later pass
        # recognises. It owns no output: the plan reaches a client only through
        # dashboard/handlers/workflows.py, the registered sink for this surface,
        # and that handler is the previewer's sole caller.
        "workflows/preview.py",
        # Audit-side log hygiene, same shape: audit_decision scrubs a refusal's
        # detail before the clip and the ssh_auth_sock_forward_consent SEL row.
        "ssh_auth_sock_consent.py",
        # Audit-side log hygiene: log_decline scrubs the model-authored tool
        # title before writing the shared auto_approve_declined SEL row. The
        # audit log is a gate-side record, not an output bound for a human or
        # a third party — the surfaces that SHOW a refusal (the dashboard's
        # notice line) are the registered sinks.
        "name_grant.py",
        # Detector, not redactor: the decision seam runs redact_credentials
        # AND redact_exfiltration_urls over the state it is about to send to a
        # third-party judge, then DISCARDS both cleaned strings and refuses the
        # whole call on any warning. So the module sits on an egress path but
        # never emits redacted bytes -- a hit means nothing is sent at all, and
        # the row records which scanner refused. Registering it as a redaction
        # sink would make the panel claim this path is covered BY redaction,
        # when what covers it is refusal; a partially redacted payload is still
        # derived from a credential, and a judge's answer over redacted state
        # would be logged as if it had judged the real thing.
        "decisions/gate.py",
        # The reading order the decision seam's scans share: it undoes JSON's escapes
        # level by level and hands each level to the redactor its CALLER passes in. It
        # names no scanner of its own and sends nothing. What it returns leaves through
        # its three callers, the registered sinks decisions/points/message_steer.py,
        # compaction_keep.py and memory_recall.py, whose rows say which scanners run;
        # decisions/gate.py (above) reads the same levels only to refuse.
        "decisions/scan_text.py",
        # Capture-side, not egress: the opt-in frame recorder scrubs a raw ACP
        # frame as it WRITES it to a local file, so a credential never lands in
        # a recording the operator may later commit to the replay corpus. There
        # is no transport and no audience -- the file is on the operator's own
        # machine, written only while KIROCREW_ACP_RECORD_FRAMES names a
        # directory, and the scrub is a floor under the hand review the corpus
        # README requires rather than a boundary's own guarantee. The surfaces
        # that SHOW frame-derived text are the registered sinks.
        "acp/_frame_record.py",
        # Capture-side the same way: `kirocrew eval capture` scrubs each user turn
        # and tool name of a recorded chat as it WRITES the scenario file the
        # operator named (or ./evals/), so a credential never lands in a file they
        # may commit beside their evals. No transport and no audience: the file is
        # on the operator's own disk and the command prints only counts and the path.
        "eval/capture.py",
        # Capture-side the same way: `kirocrew eval run --keep-run-logs` scrubs each
        # kiro-cli log and session file, usage row and gateway log of a run as it
        # WRITES the owner-only copy under the operator's own --out. No transport
        # and no audience: the files stay on the operator's disk, and the flag is off
        # unless they pass it.
        "eval/tasks.py",
        # Internal coordinator partitions behind the single registered subagent
        # output boundary, ``subagent_parts/run_output.py``.  They redact lifecycle
        # payloads before handing them to facade-owned event/completion callbacks,
        # but the split adds no new transport or audience and therefore no
        # additional posture row.
        "subagent_manager/admission/gate.py",
        "subagent_manager/continuation.py",
        "subagent_manager/monitoring.py",
        "subagent_manager/orphan_notice_fields.py",
        "subagent_manager/run.py",
        "subagent_manager/run_lifecycle.py",
        "subagent_manager/run_turn.py",
        # The spawn approval prompt's task text, redacted before ``admission/pump``
        # hands it to the approval callback and the crew log's reason.
        "subagent_manager/admission/spawn_preview.py",
        # The refined call title a Crew subagent's card shows, redacted before
        # ``run_turn`` fires it through the same subagent output boundary.
        "subagent_manager/card_tool_titles.py",
        # A finished call's input and result on the same card row, redacted before
        # ``run_turn`` fires it through the same boundary and keeps it with the run.
        "subagent_manager/card_tool_results.py",
        # The partial a limit stop keeps, redacted before ``run_turn`` reports it
        # through the same subagent output boundary.
        "subagent_manager/limit_bail.py",
        "subagent_manager/run_yields.py",
        "subagent_manager/stop_hooks.py",
        "subagent_manager/terminal.py",
        "subagent_manager/turn_session.py",
        # Redacts only to compare two spellings of a report; ``run_turn`` redacts and
        # sends the one it keeps.
        "subagent_manager/turn_support.py",
        # The other owners composed onto the ``subagent.py`` namespace hold moved
        # redactor calls; they add no transport or audience either.
        "subagent_parts/admission_surface.py",
        "subagent_parts/agent_policy.py",
        "subagent_parts/continuation_surface.py",
        "subagent_parts/monitor_surface.py",
        "subagent_parts/spawn_allowlists.py",
        "subagent_parts/terminal_surface.py",
        # Shared declared-temp warning-field formatter: applies a redactor the
        # caller injects, then repr-escapes the result. It emits nothing; the
        # probe and gateway logger modules that consume the returned string are
        # the output boundaries.
        "sandbox_workspace.py",
        # Shared model-fallback text builders (fallback_story_of /
        # annotate_model_fallback): scrub the chain-exhaustion story and the
        # fallback-served warning line ONCE, centrally, so every consumer gets
        # the same safe text. They own no output — the scrubbed text reaches a
        # human only through the delivering surfaces (the cron/heartbeat alert
        # paths composed into slack/gateway.py and the sub-agent completion path
        # in subagent_parts/run_output.py), which are the registered sinks.
        "llm_helpers_parts/model_fallback.py",
        "llm_helpers_parts/tool_approval.py",
        # Shared credential give-up line builder (credential_give_up_text):
        # scrubs the provider text ONCE, centrally, through redact_via_context, so
        # the dashboard row, the
        # channel post and the Slack reply that carry it all get the same safe
        # text. It owns no output; those delivering surfaces
        # (dashboard/chat_runner.py, channel.py, and for Slack
        # handler_runtime/delivery.py) are the registered sinks.
        "llm_helpers_parts/backend_errors.py",
        # Shared in-band deny-notice builder: redacts the provider-authored tool
        # title ONCE, centrally, before the notice is steered back into the
        # model's own turn (not to a person). It owns no egress — the steer goes
        # to the ACP subprocess through the provider, and the display rows a
        # human sees are appended by the dashboard chat turn and the native Slack turn,
        # the registered sinks for those surfaces (Slack's is handler_runtime/delivery.py).
        "deny_notice.py",
        # The app-facing seam: it OWNS no output. It hands the redaction pass to
        # an installed app so the app can scrub content at its own boundary, and
        # the write that follows happens in app code this repo does not inventory.
        # Registering it as a sink would count an egress path as covered on the
        # strength of a call the app may never make, which is the overstatement
        # the panel's count exists to avoid; the app's own boundary is the real
        # one and is outside this list either way. Not a companion-blind site
        # despite naming a baseline redactor: it takes the WARNINGS from the
        # baseline pass and finishes the text through `redact_via_context`, so a
        # loaded companion's patterns still apply to whatever the app publishes.
        "apps/scrub_sdk.py",
        # The backend SDK's spellings of that pass, of the local-path pass and of the
        # gateway's log-line pass (`scrub_outbound`, `redact_local_paths`, `redact_log_line`):
        # each returns the redacted text to the spawned app's own code and emits nothing,
        # so, as for `apps/scrub_sdk.py`, the app's own write is the boundary.
        "apps/backend_sdk/redaction.py",
        # Pure helper: `redacted_for_app` returns a redacted copy and emits nothing; the
        # seams that hand it to the app (the gh output, a turn's reply) are the sinks.
        "apps/app_redaction.py",
        # Scrubs, through ScrubSDK, the two texts an app writes onto its own chat
        # slot that the dashboard pushes to every client: a queued message's
        # `queued` row and the slot title. It owns no output -- both leave only in
        # the dashboard's slot frames, the gateway's own push path.
        "apps/chat_slot_sdk.py",
        # The AWS hand-out's text builders (``aws_vend``). They return text and
        # emit nothing: `identity.card_text` redacts the agent's task and a failed
        # reading's detail as a first-use card's text is BUILT, `access.answer`
        # redacts that detail as the access tool's refusal is built, and
        # `resolve` redacts the host setup's error line it hands to both. The card
        # reaches a person through the permission prompt and the refusal reaches
        # the agent as the tool's result.
        "aws_vend/access.py",
        "aws_vend/identity.py",
        "aws_vend/resolve.py",
        # Same shape, one layer earlier: scrubs runner-supplied job payload as the
        # run record is BUILT and persisted. `_redact` covers `step`, `error` and
        # each progress line, and `_json_safe` recurses through nested structures
        # (dict KEYS as well as values) before `_persist` writes the record. It
        # owns no output -- the record reaches a human only through
        # apps/job_routes.py, the registered sink for this surface. The on-disk
        # file is not the egress boundary the panel counts.
        "apps/job_sdk.py",
        # The run-record owner the ``apps/job_sdk.py`` facade serves: it hosts ``_redact``,
        # the record's ingest scrub, under the facade's classification.
        "apps/job_sdk_records.py",
        # Partitions of the "App lifecycle output" sink beside the registered
        # apps/routes_uninstall.py.
        "apps/routes_enable.py",
        "apps/routes_install.py",
        "apps/routes_lifecycle.py",
        "apps/routes_listing.py",
        "apps/routes_registry.py",
        # Redacts an automatic update's error text before it becomes a bell note,
        # the same scrub routes_registry applies to a manual registry install's
        # error. The note then goes through the notification coordinator, which
        # is the registered sink and redacts every note again.
        "apps/auto_update.py",
        # Same shape: hosts _redact_memory_field, the shared recursive scrubber
        # for memory fields. It owns no output of its own — the handler modules
        # that call it (memory.py and the cron.py owners) are the covered surfaces.
        "dashboard/handlers/_shared_scrub.py",
        # The shared helpers' memory-store owner scrubs a store's refusal text with it.
        "dashboard/handlers/_shared_memory_stores.py",
        # Applies the memory scrubber as a COMPARISON on the write path, never on
        # the way out: `_require_editable_record` refuses a whole-value edit whose
        # stored source does not survive the scrub unchanged, because the browser
        # drafts from the display form and writing that back would replace the
        # record's content with it. Nothing here is emitted -- the response this
        # guard protects is served by `dashboard/handlers/memory_edit.py`, the
        # registered sink for the records surface.
        "memory_edit.py",
        # Builds the text a `memory_recall` mode returns, applying the redactor
        # the recall route hands it to each row before the row is cut and the
        # reply bounded. It emits nothing: the reply is served by
        # `dashboard/handlers/memory_member.py`, listed with the dashboard
        # handlers below.
        "memory_recall_tools.py",
        # Redacts cluster labels and node names while it BUILDS the graph layout
        # file, so the stored layout never holds unredacted text. It emits
        # nothing: the layout is served by `dashboard/handlers/memory_graph_layout_api.py`,
        # listed with the dashboard handlers below.
        "memory_graph_layout.py",
        # The graph routes' redaction, remembered: runs the memory scrubber for
        # `dashboard/handlers/memory_graph_layout_api.py` (the registered sink) and for
        # the layout build, and keeps the answers. It emits nothing itself.
        "memory_graph_redact.py",
        # Files and reads those already-redacted answers in the layout file
        # (`redacted_get` / `redacted_put`); it never runs a redactor or emits.
        "memory_graph_sidecar.py",
        # Same shape: applies a redactor the CALLER injects, to scan the form a
        # platform will actually render (markup collapsed, ANSI stripped). It owns
        # no output of its own -- the registered sinks are the modules that call
        # it (slack/format.py, messaging/renderer.py).
        "messaging/display_safety.py",
        # Also a caller-injected redactor, applied to DECIDE rather than to emit:
        # the splitter grades the boundaries a length budget chose, so a key the
        # cut would sever is not handed to a reader across two messages, and it
        # redacts the text it hands back only when no budget cuts it safely. The
        # chunks go to the module that asked for them, which is the registered
        # sink (slack/format.py, messaging/renderer.py and the channel renderers).
        "messaging/split.py",
        # A channel turn's PostToolUse fire scrubs the tool output before a local
        # hook script reads it on stdin, as dashboard/chat_turn/turn_spec_hooks.py
        # does for a dashboard turn. A hook process is not an audience: nothing is
        # emitted to a reader here.
        "messaging/tool_hooks.py",
        # A cron or ``kirocrew chat`` turn's Stop fire scrubs the reply before a local
        # hook script reads it on stdin, as messaging/tool_hooks.py does for a channel
        # turn. A hook process is not an audience: nothing is emitted to a reader here.
        "cron_service/turn_hooks.py",
        "cli_chat_spec_hooks.py",
        # A workflow step's Stop fire scrubs the reply before a local hook script reads
        # it on stdin, as cron_service/turn_hooks.py does for a cron turn. A hook
        # process is not an audience: nothing is emitted to a reader here.
        "workflows/step_hooks.py",
        # ``autonudge_service/store_loader.py``'s ``_load`` credential-scrubs a persisted
        # ``banner`` in memory and attempts to persist the masked value back, so a banner
        # written to the store out-of-band (a hand-edited file, or a direct
        # ``AutoNudgeService.add`` that skips the authorizer) is masked on the next
        # load rather than served raw — best-effort, since a failed re-persist
        # leaves the raw value on disk until the following load. It owns no output
        # of its own — the egress that serves the banner is the registered
        # ``dashboard/handlers/autonudge.py`` serializer and the gateway broadcast;
        # this is at-rest sanitisation at the trust boundary where the store is
        # read, not an egress pass.
        "autonudge_service/store_loader.py",
        "autonudge_authz.py",
        # Applies no redactor at all: the pipeline conductor's fleet probe BUILDS a
        # command fragment for a `BANNED` line out of what can hold no secret -- a
        # runner or launcher name drawn from a fixed vocabulary, and an option name
        # with its value dropped, the cap flag's digits included -- and withholds
        # every other token, counting it as `+<n>`. What matches the call-site scan
        # here is the name of that builder (`_redacted_command`), not a call to a
        # redactor: nothing is scrubbed, because nothing unrecognised is emitted in
        # the first place. Registering it as a sink would make the panel claim this
        # path is covered BY redaction, when what covers it is withholding -- the
        # same overstatement the decision-seam entry above refuses for refusal.
        "builtin_skills/pipeline-conductor/scripts/fleet_probe.py",
        # The loop stop record: store-sourced ids and caller reasons are scrubbed
        # before they are held in memory or written to the gateway log or the
        # stop file under ``logs/``. Local diagnostics, not an egress pass.
        "autonudge_stop_log.py",
        # Inbound structured-monitor target validation. A canonical provider URL
        # is rejected when its path contains credential-shaped text, before the
        # target reaches persistence, inspection, or a wake envelope.
        "monitoring/targets.py",
        # Gate-side log hygiene for a channel whose user identity IS a phone
        # number or an Apple Account email. ``redact_handle`` shortens a handle
        # before it reaches a gateway log line or a SEL ``caller`` field. None of
        # these modules writes message content to the user through this call.
        #
        # ``imessage/renderer.py`` is deliberately NOT in this list even though
        # it also calls ``redact_handle`` for a delivery-failure log line: it is
        # a real egress sink, registered as one in security_posture_sinks_delivery.py. Its redaction is NOT
        # the shared TurnDriver's and is not already counted there -- treating it as
        # such is the kind of wrong that suppresses a gate. The driver scans the
        # provider stream as literal bytes; the renderer then flattens the markup, which
        # stream as literal bytes; the renderer then flattens the markup, which
        # can reassemble a credential that scan could not see.
        "imessage/client.py",
        "imessage/transport.py",
        # The WhatsApp turn lifecycle. What the scan matches here is the
        # post-answer redaction NOTICE pair -- ``count_redaction_tags`` over the
        # delivered chunks and ``redaction_notice`` to build the follow-up
        # sentence -- which tallies placeholders already written by a redaction
        # pass and rewrites no outbound byte itself. The pass that carries this
        # channel's guarantee is ``whatsapp/renderer.py``'s render pipeline
        # (``render_chunks`` / ``display_safe_text``), registered as the sink
        # in security_posture_sinks_delivery.py; its row names this module as the wire-writer those screened
        # forms ship through.
        "whatsapp/turn_renderer.py",
        # ``feishu/renderer.py`` is deliberately NOT in this list even though it
        # carries the same redaction-notice pair as the WhatsApp entry above: it
        # is a real egress sink -- its ``text()`` override screens the answer
        # body through ``redact_for_target`` at the send boundary -- and is
        # registered as one in security_posture_sinks_delivery.py. The notice pair rides along in a module the
        # sink registry already classifies.
        # The tool-permission prompt and its SEL record. Neither crosses a
        # machine boundary: the prompt is written to the operator's OWN terminal
        # in their own process, and the audit line goes to the local SEL log. The
        # scrubbing there is targeted hygiene — a credential the model echoed
        # into a tool title must not be copied into the audit record, and
        # `log_tool_invocation` does not redact for its callers — not an egress
        # pass. Local paths are deliberately NOT redacted in the prompt, because
        # seeing the real path is part of what the operator is consenting to.
        "cli_chat.py",
        "acp/_dispatch.py",
        "acp/_dispatch_parts/adapter_signals.py",
        "acp/_dispatch_parts/permission_requests.py",
        "acp/_dispatch_parts/session_update_parser.py",
        "acp/_dispatch_parts/surfaced_text.py",
        "acp/_dispatch_parts/tool_result_events.py",
        # The whole-output pass of those tool-result builders, run in a worker thread;
        # it returns the facts to them and sends nothing.
        "acp/tool_output_facts.py",
        # An approval's reason, redacted as it is read off the call; its callers are the sinks.
        "agent_sdk/tool_input.py",
        # The client's owners: code that was acp/client.py's own, scrubbing the
        # same strings for the same records. The two claude owners hold the
        # substitution-retry warning and the compaction-notice title that
        # client_start and client_usage scrubbed before they moved there. The owner of
        # a claude session's name scrubs the DEBUG line of a rename the adapter
        # refused, as client_start scrubs its own log lines.
        "acp/client_claude_session_name.py",
        "acp/client_claude_session_reissue.py",
        "acp/client_claude_turn.py",
        "acp/client_lifecycle.py",
        "acp/client_mcp_array.py",
        "acp/client_model_selection.py",
        # The opencode hosted fall-back refusal's model id, scrubbed as it was in
        # client_model_selection before it moved to the opencode client's owner; the
        # refusal reaches the browser through the chat's own sinks.
        "acp/client_opencode_session.py",
        # The MiMo Code hosted fall-back refusal's model id, scrubbed the same way.
        "acp/client_mimocode_session.py",
        "acp/client_permissions.py",
        "acp/client_start.py",
        "acp/client_tool_events.py",
        "acp/client_transport.py",
        # The two-spelling stderr-tail check behind client_transport's exit error,
        # runtime_liveness's death summary and the browser supervisor's failed
        # start detail: it decides whether those strings may carry the tail. The
        # first two are listed here; the supervisor serves nothing, and
        # `dashboard/handlers/browser_harness_status.py` and `browser_ops.py`
        # serve its detail as it is.
        "acp/stderr_tail.py",
        "acp/client_turn.py",
        "acp/client_turn_control.py",
        "acp/client_usage.py",
        # Keeps a compaction's streamed summary for the compaction card, redacted as
        # the client reads it; the card reaches the browser through the dashboard's sinks.
        "acp/compaction_summary.py",
        # The reason a Claude session gives for refusing Fast mode, redacted as the
        # provider reads it; the model picker reads it through the slot's API.
        "providers/acp_model_effort.py",
        # Read on the client's turn, not its owners: the checklist a ``plan`` update
        # makes, and the title, description and mode name a harness notice carries,
        # are redacted as the parsers above redact a sub-agent's title. Their rows
        # reach the browser through the dashboard's sinks.
        "acp/harness_notices.py",
        "acp/plan_checklist.py",
        # The same, for the task description, summary and retry reason a Claude Code
        # task-end or retry notice carries (``acp/raw_sdk_tasks.py``).
        "acp/raw_sdk_tasks.py",
        "acp/transport_errors.py",
        # claude's failure text, redacted as it moves off the reply onto the turn's
        # error; the dashboard row and the channel post of that error are the sinks.
        "acp/failure_text_hold.py",
        # Split out of transport_errors to keep that file under the line cap; its
        # redact_text call scrubs a compaction-failure reason for the SAME
        # compaction notice, whose display sink is already registered, so it is
        # not an egress boundary of its own.
        "acp/compaction_errors.py",
        # Split out of transport_errors with the frame readers; its redactor calls
        # scrub the raw error frame kept for the dashboard turn's WARNING (a
        # gate-side log line), so it is not an egress boundary of its own.
        "acp/error_frames.py",
        "acp/runtime_frame_accounting.py",
        # Redacts the tool title in the auto-rejected-permission WARNING (a
        # gate-side log line) and defers user-facing display to the routed
        # permission event, whose sinks are already registered.
        "acp/runtime_host_requests.py",
        "acp/runtime_liveness.py",
        "acp/runtime_session_registry.py",
        "acp/session_handle_compaction.py",
        "acp/session_handle_dispatch.py",
        "acp/session_handle_kas.py",
        "acp/session_handle_lifecycle.py",
        "acp/session_handle_model_selection.py",
        "acp/session_handle_native_children.py",
        "acp/session_handle_permissions.py",
        "acp/session_handle_turn.py",
        # Redacts the shown input of the listing a KAS folder round becomes, as the
        # permission builder redacts an input it renders; the event reaches people
        # through the permission request's sinks, which are registered.
        "acp/kas_folder_round.py",
        # Redacts the tool title of the security-event row for a call KAS approved
        # on its own; the row goes to the security event log, not to an output.
        "acp/kas_approve_for_me.py",
        "platform/defaults.py",
        "platform/interfaces.py",
        # Inbound sanitization: the browser MCP tool redacts UNTRUSTED native-panel
        # content (a page's text/console output) before it returns into the agent's
        # context. It scrubs what comes IN from an untrusted web page, not an output
        # bound for a third party -- so it is defensive input hygiene, not an egress
        # sink.
        "mcp_tools/browser.py",
        # Inbound sanitization, same shape: the browser `read` op redacts the whole
        # page text before paging it, so a credential cannot be split across two
        # pages and slip past the shim's per-page redaction above.
        "browser_harness/ops.py",
        # Comparison-only: applies the redactors to compute a match identity and
        # discards the result. The two files being merged can hold the same
        # message with and without redaction, so a raw comparison would keep both
        # copies — nothing redacted here is ever written or shown.
        "channel_transcript_migration.py",
        # Comparison-only, same shape: the steer settler redacts BOTH the pending
        # text and the backend's echo purely to compute a match identity. The ACP
        # layer already redacted the echo on the way in, so comparing it against
        # raw pending text never matched and the consumed steer got requeued and
        # run twice. Nothing redacted here is written or shown — the ledger and
        # the transcript keep the original text.
        "dashboard/steer_settle.py",
        # Log/audit hygiene, not an egress boundary: strips ``user:password@`` from
        # an external registry's clone URL before it reaches the SEL credential-grant
        # record and the warning logs. The URL is index-supplied, so it can carry a
        # token; scrubbing it keeps the secret out of a persisted audit trail. It is
        # not an output bound for a human or a third party, and the value that DOES
        # reach a dashboard client (``GET /api/apps/registries``) is protected by
        # refusing a credential-bearing repo outright rather than by redacting it.
        # The same owners reduce git output from a credentialed transport to fixed
        # failure classes, which carry no text from that output; ``store_art.py``
        # consumes that reduction for the clone-failure record it keeps beside the
        # manifest cache (a constant class label, read only by the prewarm).
        "apps/registry_pipeline/checkout.py",
        "apps/registry_pipeline/git_targets.py",
        "apps/registry_pipeline/indexes.py",
        "apps/registry_pipeline/sources.py",
        "apps/registry_pipeline/store_art.py",
        # Internal persistence / indexing (the on-disk or in-memory copy), whose
        # user-visible surface is already covered by a registered sink.
        "dashboard/chat_folders_icons.py",
        "dashboard/chat_fork.py",
        # Inbound: the receiving half of the session transfer. An arrived bundle's
        # title, origin label and rows are scrubbed before they become a slot, its
        # transcript and its audit line, so this is inbound sanitisation rather than an
        # egress boundary; ``dashboard/session_transfer.py`` stays the registered
        # "Session transfer bundle" sink for what leaves the host.
        "dashboard/session_transfer_install.py",
        # The owners composed into the ``dashboard/chat_handlers.py`` facade: the same
        # redactor calls, moved verbatim, under the facade's existing non-egress
        # classification; the split adds no egress path.
        "dashboard/chat_api/agent_switch.py",
        # ``chat_send``'s sandboxed send steps, split out for the file-line cap: the
        # agent-origin redaction moved verbatim, under the same classification.
        "dashboard/sandboxed_chat_send.py",
        "dashboard/chat_api/followup_card.py",
        "dashboard/chat_api/pending_context.py",
        "dashboard/chat_api/resume.py",
        "dashboard/chat_api/resume_window.py",
        "dashboard/chat_api/send_row_meta.py",
        "dashboard/chat_api/slot_create.py",
        "dashboard/chat_api/slot_detail.py",
        "dashboard/first_stage_chat.py",  # slot_detail's functions again, for a staged start
        "dashboard/chat_api/slot_note.py",
        "dashboard/chat_api/slot_settings.py",
        # Owners composed into dashboard/session_control.py, their redactor calls
        # moved verbatim out of dashboard/session_control.py.
        # The refusal factory scrubs the target and reason it writes to the audit
        # record; the model switch and the create verb refuse a model name their
        # redaction would change; and the model a pending pick reports, and the
        # inherited model a create reply says it dropped, are redacted before they
        # go back to the calling agent. None is a transcript or file output path.
        "dashboard/session_control_parts/target_authorization.py",
        "dashboard/session_control_parts/model_switch.py",
        "dashboard/session_control_parts/session_create.py",
        # The create verb's model-pin refusal, moved verbatim out of session_create.py.
        "dashboard/session_control_parts/session_create_pins.py",
        # The runner's own stream loop scrubs a tool call's id before the id keys a row;
        # the rows reach the browser through the dashboard's sinks.
        "dashboard/chat_runner.py",
        # The owners composed into dashboard/chat_runner.py: the redactor calls of the runner's
        # helpers, _run_chat's closures and its phases, unchanged (deny rows, turn and spawn errors,
        # file-change snapshots, the MCP sign-in banner, fallback model ids, native cards, prompt
        # and skill mentions, the queue drain, admission and permission logs, stream redactors,
        # cross-surface legs, tool rows and results, directive tool-call ids, the
        # agent-switch name, the /compact summary and failure reason, the partial reply and stream
        # flushes, spec-hook notices, the stats footer). Their output reaches the runner's surfaces.
        "dashboard/chat_turn/acp_recovery.py",
        # A deferred approval: the call's title in its tool row, its SEL row and the prompt
        # about its answer, as permission_prompt.py redacts it.
        "dashboard/chat_turn/approval_defer.py",
        # The same prompt's call name, for the chat and for a sub-agent's run.
        "dashboard/deferred_approvals.py",
        "late_approvals.py",
        "dashboard/chat_turn/builtin_tools_notice.py",
        "dashboard/chat_turn/deny_chokepoints.py",
        "dashboard/chat_turn/eager_spawn.py",
        "dashboard/chat_turn/elicitation_prompt.py",
        "dashboard/chat_turn/file_changes.py",
        # A grant's Allow once on an override offer: the rule key in its SEL row,
        # redacted as the permission card's own row redacts it.
        "dashboard/chat_turn/grant_override.py",
        # A host refusal's notice and an override offer's card fields: the title, reason
        # and rule text redacted before the runner appends the row that shows them.
        "dashboard/chat_turn/host_refusals.py",
        "dashboard/chat_turn/override_card.py",
        # A held Bot limit's text, as an approval card's allow button names it.
        "dashboard/session_approvals.py",
        "dashboard/chat_turn/mcp_oauth_notice.py",
        "dashboard/chat_turn/mcp_session.py",
        "dashboard/chat_turn/model_fallback.py",
        "dashboard/chat_turn/native_cards.py",
        "dashboard/chat_turn/permission_prompt.py",
        # A PreToolUse hook's decoded note, redacted again before it is steered to
        # the model: decoding can rebuild a credential the JSON escapes hid.
        "dashboard/chat_turn/pre_tool_gate.py",
        "dashboard/chat_turn/prompt_assembly.py",
        "dashboard/chat_turn/prompt_file_notice.py",
        "dashboard/chat_turn/prompt_mentions.py",
        "dashboard/chat_turn/queue_drain.py",
        "dashboard/chat_turn/recipient.py",
        "dashboard/chat_turn/session_events.py",
        # Words a harness notice as the notice row session_events appends; the row
        # reaches the browser through the dashboard's sinks.
        "dashboard/harness_notice_rows.py",
        "dashboard/chat_turn/slash_commands.py",
        "dashboard/chat_turn/tool_approval.py",
        "dashboard/chat_turn/tool_results.py",
        "dashboard/chat_turn/tool_rows.py",
        "dashboard/chat_turn/turn_admission.py",
        "dashboard/chat_turn/turn_channel_pin.py",
        "dashboard/chat_turn/turn_entry.py",
        "dashboard/chat_turn/turn_failures.py",
        "dashboard/chat_turn/turn_ledgers.py",
        "dashboard/chat_turn/turn_reply_seams.py",
        "dashboard/chat_turn/turn_settle.py",
        "dashboard/chat_turn/turn_spec_hooks.py",
        "dashboard/chat_turn/turn_stats.py",
        # The /model, /tools and /mcp replies the KAS slash gate in
        # dashboard/chat_turn/slash_commands.py appends: scrubbed before the gate writes
        # them as a transcript row, which reaches the browser through the runner's surfaces.
        "dashboard/kas_local_commands.py",
        "dashboard/chat_nav.py",
        "dashboard/chat_persistence_parts/member_store.py",
        "dashboard/chat_persistence_parts/restore_drivers.py",
        "dashboard/chat_persistence_parts/slot_builders.py",
        # The row projection and the restore-time title check, composed into that
        # facade: the same internal persisted copy, no output of their own.
        "dashboard/slot_persistence/message_entries.py",
        "dashboard/slot_persistence/metadata_values.py",
        "dashboard/chat_regenerate.py",
        "dashboard/chat_title.py",
        # The title a chat shows until a name is made, from its own first message: composed
        # into that facade, the same internal persisted copy, no output of its own.
        "dashboard/chat_title_fallback.py",
        "dashboard/chat_utils.py",
        # The display-redaction owner served by the ``dashboard/chat_utils.py`` facade:
        # the same redactor calls, moved verbatim, under the facade's classification.
        "dashboard/chat_utils_display.py",
        # Returns a KAS engine sub-agent's text cut for display; sends, logs and writes
        # nothing. chat_turn/native_cards.py and chat_turn/permission_prompt.py show it,
        # and chat_turn/turn_stats.py puts the record built from it on the reply row.
        "dashboard/engine_subagent_cards.py",
        # Slot-detail row JSON is an internal render projection, returned by
        # the existing dashboard handler sink. Its empty-string redaction key
        # shares that sink's policy context; it opens no separate output path.
        "dashboard/wire_render.py",
        # The display battery chat_utils composes (both shared redactors, in
        # order), moved beside it so the rules version can hash it. It returns
        # the redacted string to chat_utils and emits nothing of its own.
        "dashboard/display_battery.py",
        # The send meta normalizers moved out of chat_delivery: they return bounded,
        # redacted attachment, quote and knowledge meta to its callers and emit nothing.
        "dashboard/chat_delivery_meta.py",
        # The welcome page's greeting, scrubbed when it is read and kept on the slot.
        # It reaches the browser only in the slot summary, which
        # dashboard/slot_projection.py redacts again; it emits nothing of its own.
        "dashboard/agent_welcome.py",
        "dashboard/chat_voice.py",
        # The grep route and its content-search engines, composed into
        # dashboard/handlers/files.py: they redact each hit row, and that facade, a
        # registered sink module, serves the route that returns the rows.
        "dashboard/file_api/grep.py",
        # The outbox routes, the Slack and channel uploads with their admission gate,
        # and the file viewer's read, raw, write and diff routes, composed into
        # dashboard/handlers/files.py: they redact the file cards, upload gates and
        # viewer bodies that facade's registered sink rows already name, and open no
        # output path of their own.
        "dashboard/file_api/outbox.py",
        "dashboard/file_api/channel_upload.py",
        "dashboard/file_api/editor.py",
        # The paged diff's engine, its chunked redaction pass and the normalizer
        # output that masks a value before escaping it (a workbook cell, an archive
        # member's name, a notebook attachment's name): they redact the sides
        # dashboard/file_diff/handlers.py, a registered sink module, serves, and open
        # no output path of their own.
        "dashboard/file_diff/engine.py",
        "dashboard/file_diff/formats_docs.py",
        "dashboard/file_diff/formats_stream.py",
        "dashboard/file_diff/redact_stream.py",
        # Owner-driven components extracted from dashboard/state.py.  They
        # redact while staging or dispatching through the facade, but they do
        # not introduce new logical egress paths: the same DashboardState
        # boundaries are represented by the owners' registered sink rows ("Dashboard
        # slot snapshot" -> state_parts/slot_transcript.py, "Session detach notice" ->
        # state_parts/session_events.py).  Classifying the implementation files separately
        # would make a behavior-preserving decomposition change the public posture items
        # and count even though no new value crosses a process or persistence boundary.
        "dashboard/interaction_coordinator.py",
        "dashboard/notification_coordinator.py",
        "dashboard/slot_projection.py",
        # The slot projection's per-slot memos: it calls the redactor the
        # projection hands it and caches the result, inside the same boundary.
        "dashboard/slot_row_memo.py",
        # The commands a reply hands to the owner, read for the owner's view of that
        # row: it calls the display redactor, inside the same boundary.
        "dashboard/run_yourself_fence.py",
        "dashboard/state_parts/dashboard_services.py",
        "dashboard/state_parts/notification_log.py",
        "dashboard/state_parts/slot_directory.py",
        "dashboard/state_parts/slot_turns.py",
        "dashboard/state_parts/slots_frame.py",
        # The fabric's sliced pass reads the redaction stamp only to rebuild rows.
        "fabric_slots_push.py",
        "dashboard/state_parts/transcript_rows.py",
        # A closed chat's waiting message that is longer than one note: redacted before it
        # is cut, so no secret is split. Each note is redacted again by the bell it goes to.
        "dashboard/slot_close_handoff.py",
        # Owners extracted from dashboard/handlers/source_providers.py, which keeps
        # the HTTP handlers. They redact provider data before it is cached or
        # returned through those handlers, but they add no logical egress path:
        # the same source-provider boundaries the handler entry covered, split by
        # responsibility, so the decomposition leaves the posture items unchanged.
        "dashboard/source_providers/adf.py",
        "dashboard/source_providers/cache.py",
        "dashboard/source_providers/chip_refresh.py",
        "dashboard/source_providers/review.py",
        "dashboard/source_providers/sanitize.py",
        "dashboard/source_providers/titles.py",
        # Pre-redacts a persisted subagent record's retained text at the point it
        # is READ, because that is also the point it is clamped to its field caps
        # and the two have a required order: a value cut at the cap first loses
        # the tail a credential pattern needs, so a downstream scanner cannot
        # match the fragment that survives. The outbound bytes are still redacted
        # at the registered sinks -- `dashboard/handlers/messaging.py` for the
        # REST listing, and the WS replay's own pre-redaction into `state.py` --
        # so this module hands records to consumers rather than writing to a
        # human, and is not itself an egress boundary.
        "subagent_persistence.py",
        # Pre-redacts follow-up items before handing to the WS egress in
        # state_parts/slots_push.py; its own return string is re-redacted by
        # chat_runner before broadcast. Not itself an egress boundary.
        "dashboard/session_directive_apply_slot.py",
        # The same consumer's other owners scrub a monitor notice row before
        # `append_and_surface` records it, and a stop reason before the loop keeps it.
        "dashboard/session_directive_apply_outcome.py",
        "dashboard/session_directive_apply_monitor.py",
        "dashboard/cron_inject.py",
        "dashboard/ws.py",
        # The side-chat and reply-thread frames split out of dashboard/ws.py, which
        # re-exports them: same classification as the module they came from.
        "dashboard/ws_side_frames.py",
        # The gateway bootstrap's owner DM and workflow-result turn (owners that
        # dashboard/server.py composes).
        "dashboard/server_runtime/owner_notices.py",
        "dashboard/server_runtime/workflow_startup.py",
        "dashboard/handlers/sessions_parts/history_reads.py",
        # Search all chats: the same redacted titles and excerpts on the same
        # dashboard history surface as history_reads.py.
        "dashboard/handlers/sessions_parts/message_search.py",
        # Pure derivation: `meaning_snippet` redacts a meaning row's whole message
        # before it cuts the excerpt, so a credential whose label falls outside the
        # excerpt stays hidden. It returns the excerpt and emits nothing; the search
        # surfaces that serve it (history_reads.py, mcp_tools/sessions.py, the
        # channel pickers) redact it again and are the egress.
        "history_vectors_search.py",
        "dashboard/handlers/sessions_parts/summaries.py",
        "dashboard/handlers/sessions_parts/tool_policy.py",
        "dashboard/handlers/sessions_parts/usage_refresh.py",
        "dashboard/handlers/sessions_parts/usage_scrape.py",
        # Roster last-message previews, and the drawer's reads of one crewmate: same
        # preview + redaction chain as handlers/sessions_parts/history_reads.py,
        # feeding the same dashboard HTTP surface the registered sink already covers.
        # The Dashboard tab's Refresh bar scrubs each refresh script's field label and
        # error text before its owner-or-teammate HTTP read returns them, like the
        # Schedule board (cron_runs.py, below); it opens no other output path.
        "dashboard/handlers/member_dashboard_refresh.py",
        # A refresh type the redactor would rewrite is refused at save: the redactor is
        # the test, and the refusal names the type by its redacted spelling only.
        "artifact_store/dashboard_refresh.py",
        # A summary field's model text is scrubbed before it is written to the Bot's
        # crew log as a dashboard record; the module opens no other output path.
        "dashboard/page_summaries.py",
        # A summary name the redactor would rewrite is refused at save, named by its
        # redacted spelling only; the module opens no output path.
        "artifact_store/dashboard_summaries.py",
        "dashboard/handlers/members_roster.py",
        "dashboard/handlers/members_drawer.py",
        "dashboard/handlers/artifacts_parts/artifact_comments.py",
        "dashboard/handlers/artifacts_parts/artifact_folders.py",
        "dashboard/handlers/artifacts_parts/create_update.py",
        "dashboard/handlers/artifacts_parts/dashboard_package_gate.py",
        "dashboard/handlers/artifacts_parts/library_reads.py",
        "dashboard/handlers/artifacts_parts/publish_sharing.py",
        "dashboard/handlers/artifacts_parts/record_serialization.py",
        "dashboard/handlers/artifacts_parts/remote_artifacts.py",
        "dashboard/handlers/artifacts_parts/route_plumbing.py",
        "dashboard/handlers/artifacts_parts/session_documents.py",
        "dashboard/handlers/core.py",
        "dashboard/handlers/core_config_view.py",
        "dashboard/handlers/core_stt_speech.py",
        "dashboard/handlers/cron_board.py",
        "dashboard/handlers/cron_jobs.py",
        # The contradiction sweep's removal row in the saving chat: the stored rule
        # text, redacted as cron_lessons.py redacts the same text in its `swept`
        # notice, on the same dashboard chat surface as mcp_session.py's notice row.
        "dashboard/handlers/cron_lesson_supersede.py",
        "dashboard/handlers/cron_lessons.py",
        "dashboard/handlers/cron_runs.py",
        "dashboard/handlers/cron_script_source.py",
        "dashboard/handlers/cron_secret_grants.py",
        "dashboard/handlers/cron_shared.py",
        # The Secrets usage scan redacts every place name and key it returns
        # (a job's name and grant key, a spec's server and env key) exactly as
        # the Schedule board (cron_board.py, above) does, for the same
        # owner-only dashboard HTTP surface; it opens no other output path.
        "dashboard/handlers/secrets_usage.py",
        # Same class as the dashboard handlers around it: the five debug reads
        # redact every string they return -- a gateway description, a classified
        # refusal, a process roster -- but the egress boundary is the loopback
        # transport the result crosses to the kirocrew-debug proxy, not this module.
        "dashboard/handlers/debug.py",
        "dashboard/handlers/discover.py",
        "dashboard/handlers/hooks.py",
        "dashboard/handlers/hooks_scripts.py",
        "dashboard/handlers/hooks_webhooks.py",
        "dashboard/handlers/knowledge_agent_context.py",
        # A cron run's and a sub-agent's background-job list: each job's description
        # and notice get the Schedule board's two passes (cron_board.py, above), on the
        # same owner-only dashboard HTTP surface; it opens no other output path.
        "dashboard/handlers/run_background_jobs.py",
        "dashboard/handlers/knowledge_bundles.py",
        "dashboard/handlers/knowledge_ingest.py",
        "dashboard/handlers/knowledge_sources.py",
        "dashboard/handlers/knowledge_sync.py",
        "dashboard/handlers/memory.py",
        "dashboard/handlers/memory_embeddings.py",
        "dashboard/handlers/memory_graph.py",
        "dashboard/handlers/memory_graph_layout_api.py",
        # ``memory_recall``'s ``open`` answer: redacted here, then returned to and
        # sent by memory_member.api_memory_recall, the registered recall sink.
        "dashboard/handlers/memory_recall_open_route.py",
        "dashboard/handlers/optimizer.py",
        "dashboard/handlers/prompts_authoring.py",
        "dashboard/handlers/prompts_reading.py",
        "dashboard/handlers/taskrunner.py",
        "dashboard/handlers/terminal.py",
        "dashboard/handlers/themes.py",
        "dashboard/handlers/themes_install.py",
        "dashboard/handlers/webapp_preview.py",
        "dashboard/handlers_project.py",
        # The spawn and Slack workspace owners composed into ``dashboard/handlers/messaging.py``:
        # they redact run text and Slack reads the facade's routes answer with, and that
        # facade stays the registered sink for those REST responses, so they are not egress
        # paths of their own. (The send owner posts to Slack and is a registered sink in security_posture_sinks_delivery.py.)
        "dashboard/messaging_api/run_control.py",
        "dashboard/messaging_api/run_views.py",
        "dashboard/messaging_api/slack_workspace.py",
        "dashboard/messaging_api/spawn.py",
        "knowledge/agent_source.py",
        "knowledge/artifact_ingest.py",
        "knowledge/ingestion.py",
        "workflows/library.py",
        "mcp_core.py",
        # The same server's owner modules, same class: they redact an HTTP error
        # body, a forwarded JSON body, a history snippet and a crew error before
        # ``mcp_core`` returns or forwards them, and the egress boundary is the
        # transport the result crosses.
        "mcp_core_parts/crew.py",
        "mcp_core_parts/gateway.py",
        "mcp_core_parts/history.py",
        # Same class as mcp_core.py: this stdio server redacts every rendered tool
        # result -- a crew log page, a fold, a refusal -- before returning it, but
        # the egress boundary is the transport the result crosses, not this module.
        "mcp_crew_log.py",
        # Same class as mcp_core.py: this stdio server redacts every rendered tool
        # result -- a gateway description, a classified refusal, a folded series --
        # before returning it, but the egress boundary is the transport the result
        # crosses, not this module.
        "mcp_debug.py",
        "mcp_cron.py",
        "mcp_cron_list_render.py",
        "mcp_cron_vet.py",
        # Same class as mcp_core.py: the kirocrew-dashboard stdio server's owner
        # modules -- its reference resolvers and its tool bodies -- redact tool
        # RESULTS and agent-authored names before they are persisted or returned,
        # but the egress boundary itself is the transport the result crosses, not
        # these modules.
        "dispatch_batch_tool_fabric.py",
        "mcp_dashboard_folder_runs.py",
        "mcp_dashboard_references.py",
        "mcp_dashboard_session_runs.py",
        # The ``crew=`` half of five session tools: re-redacts text the gateway
        # route (``dashboard/handlers/remote_dispatch_routes.py``, the registered
        # sink) already scrubbed, on its way into the tool reply.
        "mcp_session_crew.py",
        # crew_list's MCP body: re-redacts the roster the gateway route
        # (``dashboard/handlers/remote_crew_list.py``) built from already-redacted
        # peer reads, on its way into the tool reply. Same class as above.
        "mcp_crew_list.py",
        "mcp_dashboard_tag_runs.py",
        # Same class again: this stdio server redacts the ledger's own
        # worker-authored prose before returning it, but the egress boundary is
        # the transport the result crosses, not this module.
        "mcp_work.py",
        # Same class again, and worth stating precisely because the module's NAME
        # suggests otherwise. Two flows pass through the kirocrew-panel server and
        # only one of them touches a redactor:
        #
        #   agent -> dashboard: the `data` object and `title` are FORWARDED
        #     verbatim by `panel_publish` (`_post` at mcp_panel.py:189). This
        #     module applies no redactor to them. The scrub happens in
        #     `agent_panel.publish`, a registered sink in security_posture_sinks_delivery.py -- so the
        #     panel content IS counted in the posture report, under the module
        #     that actually performs it rather than the one that relays it.
        #   dashboard -> model: the gateway's refusal prose, which can quote
        #     caller-supplied material (an echoed template id), is scrubbed at
        #     mcp_panel.py:167 and :194 before being handed back as a tool result.
        #
        # It is the second flow that matches the call-site scan, and its consumer
        # is the MODEL over the stdio transport -- the boundary is that transport,
        # not this module, exactly as for the `mcp_dashboard_*.py` owners above.
        "mcp_panel.py",
        # Same class as `mcp_panel.py`: the guide shim relays gateway results and
        # redacts only the refusal prose it hands back to the model; the boundary
        # is the stdio transport, not this module.
        "mcp_guide.py",
        # Same class again: the mate shim relays gateway results and redacts
        # the refusal prose and the record it hands back to the model.
        "mcp_mate.py",
        "mcp_gateway/backend.py",
        # The backend's wire owner: it redacts the server-supplied identifiers and
        # tool-call error text the backend's gateway log warnings carry, and like
        # mcp_gateway/backend.py it is not an egress boundary.
        "mcp_gateway/backend_wire.py",
        # The kirocrew-core tool handlers, moved out of mcp_core.py into their
        # domain modules. Same classification as mcp_core.py above for the same
        # reason: a tool result's user-visible surface is a registered sink
        # downstream, and these redact before returning to it. The owner modules
        # of the control and spawn facades are classified with their domain.
        # `learn.py` and `spawn.py` are absent because they call no redactor (the
        # spawn reads that redact are in its `spawn_parts` owners) -- the allowlist
        # is checked for stale entries too.
        # `app_tools.py` relays an app's answer to a declared agent tool and redacts it
        # before returning it, the same classification as its sibling domains.
        "mcp_tools/app_store.py",
        "mcp_tools/app_tools.py",
        "mcp_tools/artifacts.py",
        "mcp_tools/control.py",
        "mcp_tools/control_parts/mcp_wait.py",
        "mcp_tools/control_parts/monitor.py",
        "mcp_tools/knowledge.py",
        "mcp_tools/messaging.py",
        "mcp_tools/sessions.py",
        "mcp_tools/skills.py",
        "mcp_tools/spawn_parts/listing.py",
        "mcp_tools/spawn_parts/wave.py",
        "mcp_tools/workflows.py",
        "workflows/agent_exec.py",
        "workflows/agent_pool.py",
        "workflows/runner.py",
        "workflows/runner_errors.py",
        "workflows/store.py",
        "apps/event_bus.py",
        "suggestions.py",
        "tips.py",
        "task_executor.py",
        "taskrunner_parts/run_steps.py",
        # Redacts the status file name and the quoted reason it puts in a failed
        # step's `task.error`, and emits nothing. The egress is the Task Runner
        # notice sink in `slack/gateway_runtime/service_boot.py`, which redacts
        # the notice again.
        "task_status_file.py",
        "transcribe.py",
        "metrics/schema.py",
        "metrics/schema_fabric.py",
        # Egresses, but carries NO redactable content: the payload is a fixed
        # five-key allowlist built by beacon.payload() (random install id,
        # release, Python minor, distribution channel, first-run bit).
        # There is no free-form field and no caller-supplied pass-through, so
        # there is nothing for a redactor to scrub — the allowlist IS the
        # control. It matches the drift scanner only because its module
        # docstring explains why it does NOT route through metrics/schema.py's
        # redact() (that guardrail would replace the install id with
        # "[REDACTED]" and make DAU compute as 1).
        "beacon.py",
        # Egresses, and for the same reason carries NO redactable content: the
        # app-install receipt sends a fixed three-field set (a truncated HMAC, a
        # two-valued kind, the clamped release) plus the official catalog slug in
        # the path. There is no free-form field and no caller-supplied
        # pass-through, so the allowlist IS the control. It matches the drift
        # scanner only because its docstring explains why it does NOT route
        # through metrics/schema.py's redactor.
        "apps/install_receipt.py",
        "cron_script.py",
        "cron_script_context.py",
        "cron_script_mcp.py",
        "cron_script_redaction.py",
        "eval/runner.py",
        # The owners composed into kiro_prerequisite.py that call a redactor, in the
        # same class as that facade.
        "kiro_prerequisite_probe.py",
        "kiro_prerequisite_status.py",
        "instances/ssh_tunnel_manager_child_text.py",
        "instances/ssh_tunnel_manager_remote_ops.py",
        "instances/token_mint.py",
        "instances/ssm_token_mint.py",
        "publish_sync.py",
        "cli_commands_agent.py",
        "cli_commands_cron.py",
        "cli_commands_eval.py",
        "cli_commands_learn.py",
        # Operator's own terminal during `kirocrew cron history`: redacts a run's
        # job name, summary, error and trace exactly as the dashboard history
        # routes do, before printing the local run store to the operator who owns
        # it. Same classification as `cli_commands_cron.py` above.
        "cli_cron_history.py",
        # Slack sub-surfaces whose posted output is covered by the two Slack rows.
        "slack/events.py",
        "slack/events_home_tab.py",
        "slack/events_slash.py",
        # Inbound: a Slack rename, scrubbed before it is stored; read via the slot sinks.
        "slack/agent_sessions/session_events.py",
        # Inbound attachment ingestion: redacts text extracted FROM a user's
        # own uploaded file before it enters the prompt. Inbound sanitisation,
        # not agent output on its way to a user.
        "messaging/attachments.py",
        # Inbound sheet digest: redacts the text of a user's own uploaded CSV or
        # TSV before its digest enters the prompt, as the ingestion above does.
        "acp/sheet_digest.py",
        "slack/interactions.py",
        "slack/interactions_approvals.py",
        "slack/interactions_modals.py",
        "slack/interactions_options.py",
        "slack/interactions_sessions.py",
        "slack/renderer.py",
        "slack/sessions_view.py",
        # The Slack handler facade and the owners composed into it: the facade defines
        # the canonical-order pair delivery.py's fallback egress uses (_display_redactor),
        # and the owners redact the answer stream, the approval prompts and tool titles,
        # the command and keyword replies, the turn's error text and the thread context;
        # handler_runtime/delivery.py is the registered "Slack messages" sink for them all.
        "slack/handler.py",
        "slack/handler_runtime/approvals.py",
        "slack/handler_runtime/commands.py",
        "slack/handler_runtime/dispatch.py",
        "slack/handler_runtime/inbound.py",
        "slack/handler_runtime/permission_ladder.py",
        "slack/handler_runtime/stream.py",
        "slack/handler_runtime/turn.py",
        "slack/handler_runtime/turn_context.py",
        # The turn a background job's end starts in a native thread: it redacts the
        # refused tool's title into the answer, which handler_runtime/delivery.py posts.
        "slack/wake_turns.py",
        # The code-channel agent tools: every view, canvas, title and context-bar
        # label they post goes through the redactor of slack/code_channels/wrapup.py,
        # the registered "Slack code-channel posts" sink, so they add no egress path
        # of their own.
        "slack/code_channels/tools.py",
        # The work board's block renderer: the agent-authored text it lays out was
        # already redacted in slack/code_channels/board/model.py, the registered
        # "Slack code-channel work board" sink, and the forge- or git-derived branch
        # names and PR URLs it adds get the same redactor on that same message, so
        # it adds no egress path of its own.
        "slack/code_channels/board/render.py",
        # The owners composed into slack/gateway.py, in the same class as that
        # facade: they redact the install-repair, update and boot logs, the
        # AutoNudge notices, the nudge and heartbeat turns' posted replies, the
        # approval prompts, the cron runs' results and failure alerts, the
        # sub-agent completions they report, and the unattended results they
        # deliver. The registered "Slack cron / notification posts" sink is the
        # composed sub-agent injection owner, which holds that row's redaction;
        # these share its process and namespace, so the split adds no egress path
        # of its own.
        "slack/gateway_runtime/cron_delivery.py",
        "slack/gateway_runtime/cron_exec.py",
        "slack/gateway_runtime/cron_failure.py",
        "slack/gateway_runtime/cron_fire.py",
        "slack/gateway_runtime/heartbeat_turns.py",
        "slack/gateway_runtime/install_repair.py",
        "slack/gateway_runtime/nudge_wiring.py",
        "slack/gateway_runtime/result_egress.py",
        "slack/gateway_runtime/service_boot.py",
        "slack/gateway_runtime/subagent_report.py",
        "slack/gateway_runtime/subagent_wiring.py",
        "slack/gateway_runtime/turn_approvals.py",
        "slack/gateway_runtime/update_schedule.py",
        # The owners composed into discord/transport_dispatch.py's class, beside the
        # registered "Discord direct send" sink (the !compact owner, which holds that
        # row's redaction): they redact the spawn-approval prompt and the transcript's
        # failure row, and share that sink's class and namespace, so the split adds no
        # egress path of its own.
        "discord/transport_dispatch_ledger.py",
        "discord/transport_dispatch_spawn_approval.py",
        # The owners of mcp_discovery.py beside its "MCP server metadata" sink: what
        # they redact is stored on the McpServerInfo record that sink serializes, so
        # the split adds no egress path of its own.
        "mcp_discovery_config.py",
        "mcp_discovery_probe.py",
        "mcp_discovery_probe_state.py",
        # Redaction of a LOG line or a diagnostic URL/token, not agent output on
        # its way to a user. These match the (deliberately broad) redactor regex
        # in the drift guard but are not egress paths.
        "cli_doctor.py",
        "cloud/connect.py",
        "cloud/login.py",
        "embeddings_download.py",
        # Stores the own-entry diagnostic that GET /api/mcp and doctor show, with a
        # user's URL already cut to its scheme and host; it sends nothing itself.
        "mcp_dropped_servers.py",
        # The shared mark-collected sender: redacts only the gateway error text its
        # warning log line carries; it returns nothing to the model or a user.
        "subagent_read_collected.py",
        # Redacts INBOUND attacker-controllable provider metadata before it is
        # stored/displayed — a sanitizer on the way in, not an output boundary.
        "dashboard/handlers/mcp_discover.py",
        # Re-redacts a registry row mcp_discover.py already redacted, after it drops
        # controls that could have split a credential: the same inbound sanitizer
        # on the way into the capability catalog, not an output boundary.
        "dashboard/handlers/member_capability_catalog.py",
        # The list of MCP sources: an edition names its own source, and that name and
        # address are masked as the search results above are.
        "dashboard/handlers/mcp_sources.py",
        # Inbound provider sanitization: check identities are stripped of URLs and
        # credentials before they enter canonical monitor state. The controller's
        # later agent-session injection is the registered output boundary.
        "monitoring/github_pull_request.py",
        "monitoring/pull_request.py",
        # Computer use: the redaction pass runs on third-party desktop content
        # (window titles, accessibility values) on its way INTO the model's
        # context, exactly like the MCP tool-result paths above. `policy.py` owns
        # the single pass, `credential_fields.py` runs it on the texts of a tree before
        # any is cut, `render.py` ends every renderer with it, and `tools.py`
        # applies it to the error string. The user-visible surface for all of them is
        # the dashboard/Slack transcript, which is a registered sink.
        "computer_use/policy.py",
        "computer_use/credential_fields.py",
        "computer_use/render.py",
        "computer_use/tools.py",
        # The same pass on a dialog's desktop-supplied title, in the note naming that
        # dialog that `tools.py` adds to a `computer_get_state` reply: the same way
        # into the model's context, shown on the same transcript.
        "computer_use/window_change.py",
        # The result shaping `tools.py` hands out (the app list, the snapshot and the
        # flat sentence that quotes the desktop): the same pass on desktop content on
        # its way into the model's context, shown on the same transcript.
        "computer_use/tools_shape.py",
        # The desktop agent's ask runs the same pass on the front app's desktop-supplied
        # name and window title as it builds the request context it seats on the
        # desktop chat: the way into the model's context, never a transcript row; the
        # reply lands on the transcript, a registered sink.
        "dashboard/handlers/computer_use_desktop_agent.py",
        # The desktop check runs the same pass on an app's desktop-supplied name and the
        # driver's sentence as it builds the check's detail, which setup stores in its
        # record and the setup document shows the owner; it writes and sends nothing.
        "computer_use/desktop_check.py",
        # redact_via_context helpers: the CredentialPolicy seam and its callers.
        # Each redacts a value bound for an audit record or a log tail, and the
        # user-facing surfaces that consume them are registered sinks in security_posture_sinks_*.py.
        "platform/context.py",
        "mcp_shared_calls.py",
        "mcp_shared_dispatch.py",
        "mcp_shared_policy.py",
        "dashboard/handlers/agents.py",
        # The agents handlers composed into dashboard/handlers/agents.py, in the
        # same class as that facade and the dashboard handlers around it: the
        # config and template-pane reads mask `oauth.clientSecret`, and the
        # capability routes and the roster row mask edition- and agent-written
        # text with `redact_external_text`, all answering the dashboard's HTTP
        # surface rather than adding an egress path of their own.
        "dashboard/agent_admin/agent_config.py",
        "dashboard/agent_admin/agent_detail.py",
        "dashboard/agent_admin/capabilities.py",
        "dashboard/agent_admin/roster.py",
        # The deploy routes and owners: a pre-publish scan, not an egress of agent output.
        "deploy/handlers.py",
        "deploy/handlers_guards.py",
        "deploy/handlers_sites.py",
        # Redacts CLI stderr as an AWSError message is BUILT, before any caller
        # exists to render it. It has to happen here rather than at the boundary:
        # this is also where that text is trimmed to a length cap, and trimming
        # first can cut a credential in half, after which no downstream redactor
        # can recognise the fragment. The surfaces that render the message
        # (deploy/handlers.py, the app route modules) are registered sinks and
        # redact again; these passes are idempotent.
        "deploy/engine.py",
        "deploy/iam.py",
        "deploy/profiles.py",
        "deploy/scan.py",
        # The gateway's live-target cutover, the same surface moved into core: the
        # routes redact the target path and the refusal text bound for their SEL
        # record and JSON reply; the engine and the target check redact the error
        # text of a failed write, restart or git call in the refusals they return;
        # the service backends redact a failed systemd/launchd command's stderr at
        # the point of capture, before its bounded tail becomes the failure reason.
        "dashboard/handlers/gateway_cutover.py",
        "service/gateway_backends.py",
        "gateway_cutover/cutover.py",
        "gateway_cutover/target.py",
        # Restore redacts a failed write, reload or restart, and the launcher record's
        # read error, in the refusal it returns.
        "gateway_cutover/restore_installed.py",
        # Gate-side log hygiene, same shape as update_provider: the tailnet
        # probe and mise activation redact a failed CLI's stderr before its
        # bounded tail is written to the gateway debug log; an auth-key or
        # registry URL in that stderr must not reach the log ring / /api/logs.
        "dashboard/tailnet.py",
        "env.py",
        # Operator's own terminal during `kirocrew setup`: redacts npm's and
        # electron-builder's stderr (a registry URL can carry a token) before
        # the bounded tail is printed. Same classification as the cli_commands_* rows above.
        "cli_setup.py",
        "apps/builtins/workflows/server.py",
        # Bundled dev-skill scripts: print CI/review findings to a developer
        # terminal (pr_status.py also to the PR Readiness job log), not an
        # agent-output egress path. `_review_contract.py` holds the redactor that
        # both entry points print through.
        "builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/_review_contract.py",
        "builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pr_findings.py",
        "builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/pr_status.py",
        # Log-level defensive scrubbing: strips vault secrets and Bearer tokens
        # from log output before it reaches the log ring. Not an egress boundary
        # itself — the log ring reader (/api/logs) is the registered sink.
        "log_redaction.py",
        # CLI bootstrap: the ``install_log_redaction()`` call in
        # ``_setup_cli_logging`` matches the drift-guard's redaction regex.
        # The CLI is not an egress boundary — it's an installer, not a sink.
        "cli_logging.py",
        # Crash breadcrumbs: masks a crash record's text before it is written to
        # crash.log, and the excepthook's traceback before it is printed to
        # stderr, both on the host. Not an agent-output egress path: the support
        # bundle (diagnostics.py), which carries crash.log off the host, is the
        # registered sink.
        "crash_guard.py",
        # Defensive scrub: hooks.py redacts a persisted last_error as it loads a
        # hook (ScriptHook.from_dict), hook_runtime/script_hooks.py redacts a
        # hook's output before storing it in last_error (an internal model field),
        # and hook_runtime/fire_gates.py redacts the deny list's refusal, which
        # run_script_hook stores there too.
        # The egress boundary is the dashboard API handler that serializes hooks
        # via to_dict() — already a registered sink.
        "hooks.py",
        "hook_runtime/script_hooks.py",
        "hook_runtime/fire_gates.py",
        # Helper, not a boundary: ``hook_tool_input`` redacts each string value of a
        # tool call's structured params to build the ``tool_input`` of the PreToolUse
        # stdin payload. The callers that hand that payload to a hook process
        # (``acp/client_tool_events.py``, ``dashboard/chat_turn/tool_approval.py``,
        # ``subagent_manager/run_turn.py``, ``task_executor.py``) are already listed,
        # and the hook process itself is the audience ``script_hooks.py`` serves, so
        # the helper adds no transport or audience.
        "hook_runtime/hook_dispatch.py",
        # Helper, not a boundary: `redact_oauth_client_secrets` /
        # `restore_redacted_oauth_client_secrets` are pure functions over an agent
        # spec dict that mask (and, on the write-back, un-mask) a pre-registered
        # Connections client's `oauth.clientSecret`. Nothing leaves the process
        # here; the egress boundaries are the two dashboard reads that CALL the
        # masker -- `GET /api/agent/config` and `GET /api/agents/detail/{name}`,
        # in `dashboard/agent_admin/agent_config.py` and `agent_detail.py`.
        "mcp_utils.py",
        # Pure-type error-envelope constructor, not an egress boundary: the W01
        # connector control plane's `redacted_detail` / `operation_error` scrub an
        # error `detail` with `redact_and_truncate` as the typed `OperationError`
        # is BUILT, so a credential a provider reflected can never enter the
        # envelope unredacted. The module owns no output and crosses no transport
        # -- the surface that eventually RENDERS a connector error is the egress
        # boundary and is a registered sink there, not here.
        "connections/control_plane/errors.py",
        # Same class, one layer out: the Zoom vendor slice's `redact_zoom_secrets`
        # scrubs Zoom-SHAPE credentials (signed `/rec/` media URLs, bare token
        # fields the site-wide scanner does not recognize) as the error `detail`
        # is BUILT in `zoom_operation_error`, composed BEFORE the control plane's
        # `redacted_detail`. It owns no output and crosses no transport -- the
        # surface that eventually renders a Zoom connector error is the egress
        # boundary and is a registered sink there, not here.
        "connections/vendors/zoom/errors.py",
        # Not a redactor call at all: the keystone path helper
        # `credential_redaction_path()` merely NAMES the switch that governs the
        # credential pass (its docstring and identifier match the scan). Nothing
        # is redacted here and nothing leaves; the sink that honours the switch is
        # `dashboard/handlers/files.py`, already registered.
        "config/loader_locations.py",
        # Cleans the titles and first messages of a started batch before they are written
        # to its file in the data home; what a person or an agent reads of it goes out
        # through the ledger and the chats, whose sinks redact it.
        "dashboard/work_dispatch_batch.py",
        # A one-item dispatch is stored as a batch of one, through that module's redactor.
        "dashboard/dispatch_handover_fabric.py",
        # Owner-gated GET/PUT for the credential-redaction switch. The identifiers
        # (`api_credential_redaction_*`, `redaction_switch.set_enabled`) match the
        # scan, but the handler redacts nothing: it reads and writes a boolean on
        # the keystone and audits the change. The output it produces is that
        # boolean, never agent-authored text, so it is not an egress boundary.
        "dashboard/handlers/credential_redaction.py",
        # Normalizer, not an egress: `normalize_spawn_label` redacts a spawn's
        # display label BEFORE cutting it to one bounded line, so the cut cannot
        # leave a key fragment that the egress redactors would miss.
        # The label leaves the process only through sinks registered in security_posture_sinks_*.py (the
        # sub-agent frames and snapshots, which redact it again).
        "spawn_label.py",
        # Same shape as spawn_label: `RunHandle.__post_init__` redacts a workflow
        # run's retained fallback-slot title BEFORE applying its length cap, so
        # the cap cannot slice a credential into a fragment the egress redactors
        # would miss. The title leaves the process only through the registered
        # snapshot/injection sinks, which redact again; this is retained-input
        # hygiene, not an output boundary.
        "workflows/registry.py",
        # Internal partition behind the registered "Diagnostics support bundle"
        # sink (diagnostics.py): the bundle-only name rules ``_scrub_bundle`` runs.
        # It asks the shared redaction only whether a value is an Identifier to
        # keep, and emits nothing itself.
        "diagnostics_bundle_names.py",
        # Masked on the way INTO the token store: the name and instruction an agent
        # or an app gives a webhook connection. The store emits nothing; the owner's
        # Settings page and the Crew API read the masked text from it.
        "webhooks.py",
        # A watch's error text, redacted before it is kept in the watch's state and put
        # in the bell. `mcp_source` builds the error; `service` stores it. The Watches
        # routes serve it and are the registered sink. `engine` redacts what a message
        # will show before it cuts it; the delivery redacts the whole message again.
        "event_watch/engine.py",
        "event_watch/mcp_source.py",
        "event_watch/service.py",
    }
)

# The rest of the module lives in the owners below, lowest layer first. A name an owner
# binds is read from it, and a patch through this module reaches every module holding
# the name (:mod:`kiro_crew._facade_mirror`). Owners never import this module. A new
# redaction sink row is appended to the end of the security_posture_sinks_*.py part whose
# surface it belongs to; a new non-egress module goes in the set above.
_OWNERS = (
    "kiro_crew.security_posture_sinks_gateway",
    "kiro_crew.security_posture_sinks_delivery",
    "kiro_crew.security_posture_controls",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # the names an owner serves, for type checkers and IDEs
    import kiro_crew.validation as _validation  # noqa: F401
    from kiro_crew import security  # noqa: F401
    from kiro_crew import sel as _sel_mod  # noqa: F401
    from kiro_crew.executors import governance_executor  # noqa: F401
    from kiro_crew.security_posture_controls import (  # noqa: F401
        _AUDIT_CHAIN_CLAIM,
        _AUDIT_SURFACE_DETAIL,
        _CONTROLS,
        _CREDENTIAL_FAMILIES,
        _EXFIL_HEURISTICS,
        _REDACTION_SINKS,
        _SCHEMA_REGISTRY_NAMES,
        PostureControl,
        PostureItem,
        _audit_surface_items,
        _control_payload,
        _credential_family_items,
        _denied_command_items,
        _exfil_heuristic_items,
        _live_summary,
        _own_namespace_prefixes,
        _redaction_sink_items,
        _sandbox_payload,
        _sensitive_path_items,
        _suspicious_pattern_items,
        _token_auth_items,
        _tool_schema_items,
        _write_protected_items,
        build_posture_snapshot,
        build_posture_snapshot_async,
        logger,
        posture_counts,
        posture_counts_async,
    )
    from kiro_crew.security_posture_sinks_delivery import _DELIVERY_SINKS  # noqa: F401
    from kiro_crew.security_posture_sinks_gateway import _GATEWAY_SINKS  # noqa: F401
