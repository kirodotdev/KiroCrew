"""The redaction egress paths of the dashboard, chat sessions and the gateway's own work.

The first part, in registry order, of ``security_posture._REDACTION_SINKS``: each row names
an output boundary, the module that redacts it, and how. ``security_posture_controls`` joins
it with ``security_posture_sinks_delivery`` in this order, and the Settings -> Security
panel lists the rows in that order. The two parts are a contiguous cut of the registry at
its first Slack row, each named for the surface most of its rows cover, so a few rows sit on
the other side of the cut. Append a new row to the end of the part whose surface it belongs to.

Part of :mod:`kiro_crew.security_posture`, the import path callers, tests and docs use: it
reaches every name here, and a patch through it reaches this module too
(:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

_GATEWAY_SINKS: tuple[tuple[str, str, str], ...] = (
    (
        "Interrupted work in a Bot reply",
        "dashboard/responsive_chat.py",
        "The bounded interrupted-turn reference passed to the next model prompt. "
        "Structural markers are neutralized, then credentials, inside URLs "
        "too, are redacted before the reference enters model context.",
    ),
    (
        "The settings diagnosis",
        "dashboard/change_cards_settings.py",
        "Current and default values of every setting `diagnose_settings` reports, "
        "on their way to an agent's model context. A credential-like key is "
        "reduced to whether it is set, and every remaining string passes the "
        "credential redactor, because a setting value can be a token the operator "
        "pasted into a free-text field.",
    ),
    (
        "Change-card and guide rows in a conversation",
        "dashboard/chat_cards.py",
        "The title and result text of each change card and guide row written "
        "into a chat transcript and rendered in the browser. The text comes from "
        "an agent's proposal or a gateway outcome, so each string passes the "
        "credential redactors, inside URLs too, before it is stored.",
    ),
    (
        "A return-triggered warm task brief",
        "dashboard/warm_task_brief.py",
        "The original request and model-generated task facts written into a chat "
        "transcript and rendered in the browser. Each string passes the "
        "credential redactors, inside URLs too, before it is stored.",
    ),
    (
        "Change-card details shown before Apply",
        "change_card_catalog_plans.py",
        "Values a change card shows in full so the user sees what Apply runs: an "
        "MCP server's launch line, environment values and request headers. Each "
        "value passes the credential redactor before it reaches the card.",
    ),
    (
        "Bot goals",
        "member_goals.py",
        "The goals, key results and their readings a Bot may write "
        "about itself, on their way to the Goals tab, the Bot's tools and its "
        "saved goal reports. Each string passes the "
        "credential redactors, inside URLs too, before it leaves the record.",
    ),
    (
        "The symptom probes",
        "diagnose_probes.py",
        "Evidence strings the read-only `diagnose_settings` probes return to "
        "an agent's model context: log lines, job errors and file excerpts read "
        "from this host. Each string passes the credential redactor before it "
        "leaves the probe.",
    ),
    (
        "A remote crew's answer to one chat turn",
        "dashboard/handlers_crew_turn.py",
        "Everything a headless remote crew sends back for a turn, on its way to the "
        "caller and into a transcript: the streamed SSE events, a non-streamed JSON "
        "body, and the detail of a refusal the crew itself returned. The crew is a "
        "model with tools, holding its own Kiro identity and control secret in its "
        "environment, so a reply can quote a credential either because the model "
        "repeated its own environment or because content it fetched told it to -- the "
        "same reason the peer proxy redacts, and this route is a second way out of "
        "the same machine. The stream is reassembled into whole SSE EVENTS before "
        "each is scrubbed, because the socket splits wherever it likes and a "
        "credential straddling two chunks is invisible to a per-chunk pass. An event "
        "too large to scrub, or one the scrubber refuses, ends the stream instead of "
        "being forwarded; a non-streamed body that cannot be scrubbed is refused "
        "rather than returned.",
    ),
    (
        "A remote crew's reply to a conductor's session tool",
        "dashboard/handlers/remote_dispatch_routes.py",
        "What a connected crew answers when a conductor drives a worker there with "
        "`crew=` on session_create, session_send, session_read_message, "
        "session_stop or session_close, on its way into the conductor's model "
        "context. The reply must be JSON within the proxy's buffer cap and is "
        "redacted whole with the peer-text chain, keys included, before any field "
        "of it is read; one that cannot be redacted is refused, never returned.",
    ),
    (
        "Thread, GIL and loop-stall diagnostics",
        "diag/threads.py",
        "Python frames, folded stacks and loop-stall dump text, on their way to an "
        "operator through the debug read routes. Three things make this an egress "
        "path rather than an internal read. A frame label carries the absolute "
        "path of the file it came from, so it carries the operator's home "
        "directory and therefore their username; the loop-stall dumps are written "
        "by `faulthandler` from C, which cannot redact as it writes, so read time "
        "is the ONLY point at which they can be scrubbed at all; and a sampled "
        "frame can name a literal. Each string passes the shared path-shortening "
        "then the credential chain (inside URLs too), and the shortening runs "
        "FIRST because it is what removes the home prefix that the credential "
        "scanners do not look for. A scanner that raises drops the field rather "
        "than emitting it unredacted.",
    ),
    (
        "Fold values filled into a Bot's dashboard page",
        "dashboard/handlers/member_dashboard.py",
        "Every string a template's fold paths resolve to, on its way into the page's "
        "own data island. A fold value is whatever a conductor wrote into the crew "
        "log, so a `session_ledger_record(goal=...)` carrying a pasted private key is "
        "rendered verbatim by any template that binds that fold -- and a mapping's "
        "KEYS are agent-authored on the same terms, an artifact name being a free "
        "string. This is the one step that hands fold values to a page's own script, "
        "so the pass sits here rather than in the feed, which the conductor also "
        "reads. Recursive over the resolved value rather than a named list of fields, "
        "because which fold reaches a page is a decision each TEMPLATE makes. A "
        "snapshot is taken from what the page holds, so it inherits this pass. The "
        "same traversal drops `worker_session_key` and empties a `bind` event's "
        "text, which covers the fields known to be secrets and says nothing about "
        "prose that happens to contain one.",
    ),
    (
        "A crew's work-item copy read by a hub",
        "dashboard/handlers/remote_work_item.py",
        "Every key and string in the worker-owned fields and event tail of a hub's "
        "work item on this crew, on its way to the hub over its proxy (remote "
        "dispatch, a Feature Preview). The worker wrote them and nothing between "
        "that write and this read inspects them. It reuses the Crew page's "
        "`_redact_deep`, which runs `redact_via_context`, so both scanners run in "
        "the shared order.",
    ),
    (
        "A crew's work-item copies read by a hub in one batch",
        "dashboard/handlers/remote_work_items_pull.py",
        "The same worker-owned fields and event tails as the per-slot read, for every "
        "item one hub conductor holds on this crew, on their way to the hub over its "
        "proxy (remote dispatch, a Feature Preview). It runs the Crew page's "
        "`_redact_deep`, which runs `redact_via_context`, so both scanners run in the "
        "shared order.",
    ),
    (
        "Conductor work items shown on the Crew page",
        "dashboard/handlers/work_ledger_board.py",
        "Every string in one conductor's work-item board on its way to a browser: "
        "the item titles, each worker's own `summary`, the conductor's `decision`, "
        "and every artifact key and value. All are written by an AGENT and nothing "
        "between that write and this read inspects them, so a worker that pasted a "
        "token into its own status line would otherwise have it rendered verbatim "
        "on the page -- the masking that removes `worker_session_key` covers the one "
        "field known to be a secret and says nothing about prose that happens to "
        "contain one. The pass is recursive over the whole payload rather than a "
        "named list of prose fields, so a field added to `WorkItem` later is covered "
        "by default; it runs through `platform.context.redact_via_context`, so both "
        "scanners run in the shared order and a host with a loaded companion applies "
        "that companion's patterns too. Deliberately fail-closed: a composition "
        "error surfaces as a 500 rather than an un-redacted board.",
    ),
    (
        "Chat titles and kept models in the Settings follow-default confirm",
        "dashboard/chat_follow_default.py",
        "The titles of the first five chats the Settings follow-default count names, "
        "and the name of each model those chats keep, on their way to the confirm "
        "dialog in the browser. A title is LLM-written or the first words a person "
        "typed, and a closed chat's title and model are read straight from its "
        "transcript line, so nothing upstream of this answer inspects them. Each "
        "passes the dashboard's display redaction, `_redact_for_display`; a title "
        "does so BEFORE it is capped at 200 characters, because a cut taken first can "
        "split a credential into a stub the patterns no longer match. The raw model "
        "still drives the clear. Only chats the count already names contribute, and "
        "the route is owner-only.",
    ),
    (
        "Mid-turn handling decisions",
        "decisions/points/message_steer.py",
        "The running turn's own request and its newest assistant text and tool "
        "activity, sent to the third-party judge that decides whether a message "
        "typed into that turn interrupts it or waits for the next one. Unlike "
        "`decisions/gate.py`, which scans the same request and refuses the whole "
        "call on a hit, this module EMITS its redacted bytes: the cleaned excerpt "
        "is what leaves the machine, because refusing on it would turn 'the reply "
        "quoted an env file' into 'the seam stopped deciding'. Both scanners run, "
        "in the order credential-then-URL, over each half in FULL, and the clip to "
        "the consented budget is taken AFTER them -- a cut placed first can halve a "
        "secret, and a half is a fragment neither pattern matches. A key they missed "
        "that crosses the clip is left out, or kept whole for the gate's scan "
        "(`credential_cut`); a scanner that "
        "fails yields the empty string rather than the input, and the gate's own "
        "scan still refuses the whole request for a spelling this pass missed. "
        "Text that quotes JSON is scanned again at every level of escaping, and a run "
        "escaped deeper than the bound is left out. "
        "Nothing else about the "
        "turn is sent -- private reasoning is excluded at the read.",
    ),
    (
        "Compaction scoring sent to the decision judge",
        "decisions/points/compaction_keep.py",
        "A whole slot transcript sent to the third-party judge that scores, in the "
        "SHADOW, which of a session's tool calls an automatic compaction should have "
        "kept: the conversation text and every tool-call INPUT in it. Tool OUTPUT "
        "never leaves the machine at any fitting stage -- each result is replaced by "
        "its own character count (`result_placeholder`), which is the widest single "
        "omission in this table and is what keeps the largest half of a transcript "
        "local. Like the point above it this module EMITS its redacted bytes "
        "rather than refusing on a hit: a credential in a tool argument is ordinary, "
        "and refusing would mean the measurement never runs on the transcripts most "
        "worth measuring. Both scanners run, credential-then-URL, over each field in "
        "FULL, and the stage's clip is taken AFTER them -- a cut placed first can "
        "halve a secret into a fragment neither pattern matches. A key they missed "
        "that crosses the clip is left out, or kept whole for the gate's scan "
        "(`credential_cut`); a scanner that "
        "fails yields the empty string rather than the input, and the gate's own "
        "scan still refuses the whole request for a spelling this pass missed. "
        "A tool input is JSON text, so each field is scanned again at every level of escaping, and "
        "a run escaped deeper than the bound is left out. "
        "Routed through `platform.context.redact_via_context` rather than the bare "
        "baseline pass, so a loaded companion's own credential and cookie spellings "
        "apply: this state is a whole transcript, and a baseline-only scrub would "
        "send a companion-defined secret verbatim to a third party. A composition "
        "failure re-raises out of the shim and DROPS the field here, which is the "
        "same direction every other arm of this module fails in. The shipped "
        "URL pass runs on top, because the shim covers credentials. "
        "Authorized by a THIRD keystone scope (`consent.STATE_KEY_COMPACTION`), "
        "because neither the message excerpt the main switch records nor the "
        "single-argument `tool_args` scope describes it.",
    ),
    (
        "Recalled-memory questions sent to the decision judge",
        "decisions/points/memory_recall.py",
        "A snippet of each memory vector similarity recalled for this turn, sent to "
        "the third-party judge that decides which of them are worth their place in "
        "the prompt. Like the two points above it this module EMITS its redacted "
        "bytes rather than refusing: a recalled episode is text the agent wrote down "
        "turns or days ago, so refusing on a single episode that happens to quote an "
        "env file would stop the point firing on that store at all. Both scanners "
        "run over each snippet in FULL, credential then URL, and the clip to 200 "
        "characters is taken AFTER them -- a cut placed first can halve a secret into "
        "a fragment neither pattern matches, the same order the mid-turn row above "
        "states. A key they missed that crosses the clip is left out, or kept whole "
        "for the gate's scan (`credential_cut`); "
        "a scanner that fails yields the empty string rather than the input, "
        "and the gate's own scan still refuses the whole request for a spelling this "
        "pass missed. Text that quotes JSON is scanned again at every level of escaping, "
        "and a run escaped deeper than the bound is left out.",
    ),
    (
        "Member capability editor responses",
        "agent_capabilities.py",
        "Owner-facing capability rows, Parent-change previews and impact summaries. "
        "safe_view applies redact_via_context before serialization and masks credential "
        "map values while preserving their structure. A Bot's in-place editor "
        "(`mate_capabilities`) returns through the same safe_view. Retained secret "
        "values and source-content digests remain server-side.",
    ),
    (
        "Crew log entries",
        "crew_log/emit_text.py",
        "Message bodies written to the append-only per-session crew log under "
        "`<home>/crew-log/sessions/` -- what the user typed and what the model "
        "answered. This sink is a FILE rather than "
        "a response, so what it writes outlives the process and is read back "
        "later by folds and the session panel; that makes it an output boundary "
        "with a longer reach than an egress response, not a lesser one. Every "
        "body passes the shared credential chain (inside URLs too) in the "
        "emitter rather than at its call sites, so a new call site cannot forget, "
        "and a redaction that fails writes the empty string instead of the input. "
        "An app's own entries (`apps/chat_slot_crew_log.py`) pass the same chain over "
        "every key and value of their `data`, through `_safe_work_value`, before "
        "they are sized and queued.",
    ),
    (
        "Live browser metadata broadcasts",
        "browser_harness/live_hub.py",
        "Every textual value of the browser_live websocket event, including page "
        "URLs, titles, step labels and nested quick-ask text, passes the platform-aware "
        "credential redactor (inside URLs too) at publish time. A scanner failure "
        "drops the event. The replay routes (handlers/browser_recordings.py) pass "
        "their turn list and turn detail JSON through the same function. Browser "
        "state and binary pixel frames are unchanged.",
    ),
    (
        "Browser js, cdp and http_get results",
        "browser_harness/raw_ops.py",
        "The value a page script, a DevTools command or a direct fetch returns to the "
        "agent passes the exfiltration-URL and credential redactors whole, then is "
        "fence-neutralized and capped, before it leaves the op route.",
    ),
    (
        "Browser per-origin sign-in",
        "browser_harness/sign_in_guard.py",
        "A provider's sign-in outcome reaches the agent as the site's host, a fixed "
        "reason code and a note; the provider's own message passes the exfiltration-URL "
        "and credential redactors whole before it is cut to 200 printable characters.",
    ),
    (
        "Browser action change reports",
        "browser_harness/change_report.py",
        "The `changes` report a click, type or select carries while "
        "`browser.report_changes` is on: the page address, title, dialog names, "
        "the message of a JavaScript dialog (read uncut), "
        "alert text, the names of fields that failed validation and control names, "
        "all written by the page; no validation message is read. "
        "Each string is stripped of control characters and passed through the "
        "platform-aware credential and exfiltration-URL redactor, and only then cut to "
        "one bounded line, before it reaches the agent; text too long to read whole is "
        "left out, never cut, in the walker and here, so a cut can never split a "
        "credential before redaction. Text the page does not draw is not read, and "
        "text that holds a token once its white space is removed, by a prefixed rule "
        "or by any token format the credential detectors know, is left "
        "out. Nothing inside a field names anything, and a name built from several "
        "elements is read whole or not at all. The address is cleaned by the recordings' "
        "`clean_url` first. No field's value is read.",
    ),
    (
        "Browser site notes",
        "browser_harness/judge.py",
        "The notes `browser.task_judge` keeps per site and hands back on a `reflex` "
        "result (`judge.notes`) and a `navigate` result (`site_notes`). Each is built "
        "by code from the loop's own move labels and fixed words, never from model "
        "text or the goal; it passes `change_report.clean` (control characters, the "
        "credential and exfiltration-URL redactor, split tokens) whole, then loses "
        "field values, e-mail addresses, links, long digit runs, token-like strings "
        "and element refs, and is cut to 120 characters before it is stored or "
        "leaves the op route.",
    ),
    (
        "Subagent wait broadcasts",
        "subagent_manager/admission/waits.py",
        "The wait REASON on the `subagent_waiting` frame, which reaches every dashboard "
        "browser, the SSE relay and every app holding a `subagent:*` scope. It is the "
        "same provider- and store-authored prose the task routes scrub and the sibling "
        "`subagent_done` event redacts field by field, so it passes the shared "
        "credential chain (inside URLs too) before it leaves the process.",
    ),
    (
        "Task queue panel responses",
        "dashboard/handlers/tasks.py",
        "Store-authored prose served by the Tasks & capacity routes: each task "
        "event's data payload and each row's wait reason, both of which carry a "
        "tool's or a provider's own error text verbatim. Every string, including "
        "the ones nested in dicts and lists, passes through the shared "
        "credential chain (inside URLs too) before serialization; row "
        "identifiers are left intact because the panel keys its rows by them.",
    ),
    (
        "Memory recovery responses",
        "dashboard/handlers/memory_admin.py",
        "Retired episode text and supersession references, plus backup and restore "
        "failure details served to the memory recovery panel. These fields pass "
        "through the shared credential chain (inside URLs too) before egress.",
    ),
    (
        "Kiro Memory read responses",
        "dashboard/handlers/memory_kiro.py",
        "The Kiro agent engine's own memories (list, one memory, sync status) "
        "served to the machine owner's dashboard. Every string and every key of "
        "a data-keyed map passes through the memory redactor before egress.",
    ),
    (
        "Memory record editor responses",
        "dashboard/handlers/memory_edit.py",
        "Record detail, correction previews, and bulk operation results served to "
        "the memory editor. Nested fields pass through the shared credential "
        "chain (inside URLs too) before reaching the browser.",
    ),
    (
        "Memory graph activity frames",
        "memory_graph_activity.py",
        "The memory_activity frame sent to owner dashboard sockets when memories "
        "are read: store, kind, time and the memory ids the read carried (one "
        "prompt's lessons and findings, or one bounded recall reply), never memory text. "
        "Each id passes through the graph routes' own id redaction before the frame "
        "is broadcast.",
    ),
    (
        "Member memory recall and copy responses",
        "dashboard/handlers/memory_member.py",
        "Selected facts, experiences, corrections, and owner-selected copy results "
        "returned to the dashboard or the memory_recall tool. Nested fields pass "
        "through the shared credential chain (inside URLs too) before serialization.",
    ),
    (
        "Memory provider item responses",
        "dashboard/handlers/memory_provider.py",
        "Item text an app's memory provider returns, served to the owner by the "
        "provider browse routes. Each item's text passes "
        "through the shared credential + exfiltration-URL chain before "
        "serialization.",
    ),
    (
        "Memory provider move and export responses",
        "dashboard/handlers/memory_provider_migrations.py",
        "Move plans (with their sampled item text) and the JSONL export of an app's "
        "memory provider or Crew's own memory, served to the owner. Each job and "
        "each export record passes through the shared credential + exfiltration-URL "
        "chain before serialization.",
    ),
    (
        "Memory provider benchmark responses",
        "dashboard/handlers/memory_provider_bench.py",
        "Benchmark plans, run states, reports and own-memory probe text, served to "
        "the owner. Every body passes "
        "through the shared credential + exfiltration-URL chain before serialization.",
    ),
    (
        "Own-memory eval set",
        "eval/bench/own_memory.py",
        "A copy of the owner's memory taken for a benchmark. An item that either "
        "redactor would change is dropped before anything is written, so no partly "
        "masked secret reaches the eval set or a provider.",
    ),
    (
        "Memory provider lesson responses",
        "memory_provider/lesson_routes.py",
        "Lesson rules, categories and supersession results a memory provider "
        "returns, served by the lesson routes while a provider replaces Crew "
        "memory. Each field passes through the shared credential + "
        "exfiltration-URL chain before serialization.",
    ),
    (
        "Model-written memory sent to a memory provider",
        "memory_provider/migration.py",
        "`redact_model_written`: the text and negative clause of memory a model wrote pass the "
        "shared credential + exfiltration-URL chain before Crew sends them to an "
        "app's memory provider.",
    ),
    (
        "Consolidation items sent to a memory provider",
        "memory_provider/consolidation.py",
        "Facts, episodes and lessons a consolidation pass extracted pass the shared "
        "credential + exfiltration-URL chain (`migration.redact_model_written`) before they are "
        "put to a provider that replaces Crew memory.",
    ),
    (
        "Task lessons and transcript spans sent to a memory provider",
        "memory_provider/chokepoints.py",
        "A task run's lesson and a consolidation transcript span pass the shared "
        "credential + exfiltration-URL chain (`migration.redact_model_written`, "
        "`_redact_memory_field`) before they are sent to a provider that replaces "
        "Crew memory.",
    ),
    (
        "Recall queries sent to a memory provider",
        "memory_provider/recall.py",
        "An agent's `memory_recall` query passes the shared credential + "
        "exfiltration-URL chain before Crew sends it to a provider's search.",
    ),
    (
        "Chat messages sent to a memory provider",
        "memory_provider/render.py",
        "The user's message, sent as the session-start context query and the "
        "per-message lesson search, passes the shared credential + "
        "exfiltration-URL chain before Crew sends it to a provider.",
    ),
    (
        "Bedrock Knowledge Base retrieval queries",
        "knowledge/connectors/bedrock_kb.py",
        "The user's knowledge-search query text as sent to the AWS Bedrock "
        "Retrieve API -- an off-host egress boundary. A query pasted with a "
        "credential-shaped token, inside a URL or not, would land in "
        "a third-party service's request log, so the query runs the shared "
        "credential chain (inside URLs too) immediately before the client "
        "call, once per remote search.",
    ),
    (
        "Managed-venv update failures",
        "platform/wheel_apply.py",
        "The failure text a managed-venv shadow update shows an operator -- "
        "`kirocrew update`'s print, the dashboard's failed update step, the "
        "approve route's audit record -- plus the fallback installer one-liner "
        "printed next to it. The engine's error quotes the URL it tried and the "
        "fallback command embeds the artifact CDN base -- with a token-bearing "
        "KIROCREW_CDN_BASE either would land credentials in terminal scrollback, "
        "the dashboard or the audit chain, so both strings run the context "
        "redactor (redact_via_context: credentials, inside URLs too, plus a "
        "loaded companion's patterns) in full before any cap.",
    ),
    (
        "CLI update output",
        "cli_server_update.py",
        "What `kirocrew update` prints around a wheel update: the release-feed "
        "URL it is checking and the plain-pip in-place upgrade hint (its command "
        "or failure note). Both embed the CDN base -- with a userinfo-bearing "
        "KIROCREW_CDN_BASE either would land credentials in terminal scrollback, "
        "so each displayed string runs only the shared credential redactor "
        "(no URL pass: the value is the operator's own CDN base) "
        "immediately before print; the fetch still uses the real URL.",
    ),
    (
        "Central policy fetch failures",
        "platform/policy_distribution_boot.py",
        "The failure text of a central governance-policy fetch, which reaches TWO "
        "surfaces: `kirocrew policy fetch` on stderr and a `logger` line (durable, "
        "and served to the dashboard by `GET /api/logs`). The bytes are not ours -- a "
        "malformed document reaches the message through a parser error, and `json`'s "
        "errors quote the offending text, so an endpoint that echoes back the "
        "request's `Authorization` header (its own request reflected, a proxy error "
        "page) would carry that credential to both surfaces. Every detail goes "
        "through `_sanitize_detail`, which applies the shared credential "
        "chain (inside URLs too) and additionally elides the operator-configured "
        "source URL and its bare hostname.",
    ),
    (
        "AutoNudge monitor responses",
        "dashboard/handlers/autonudge.py",
        "Structured monitor state served by the AutoNudge dashboard endpoints. "
        "Provider observations are arbitrary nested JSON and can quote credentials, "
        "inside URLs too, so every string key and value in the monitor mapping "
        "passes through the platform-aware redaction chain before the response leaves "
        "the backend. A loop's own text fields -- `message` and `stopped_reason` -- go "
        "through the same chain on `GET /api/autonudge`, its per-loop detail and the "
        "`POST`/`PATCH` replies, because several producers reach `svc.add` without the "
        "arming authorizer and a hand-edited `autonudge.json` skips it too. Every value "
        "is scrubbed except four: `id` and `slot_key`, which address the row; "
        "`goal_token`, random hex the popover sends back as `expect_fingerprint`; and "
        "`monitor`, walked above. Dicts and lists are walked, so `judge` keeps its shape. "
        "The ungated `autonudge_state` WebSocket frame, built in "
        "`slack/gateway_runtime/nudge_wiring.py`, applies this module's per-field rule.",
    ),
    (
        "Project-scan warning reasons",
        "project_scan.py",
        "The per-file warning strings the folder scanner returns "
        "(`CandidateTree.warnings`), which ride the scan/scaffold API responses "
        "into the dashboard's preview surface. A warning reason embeds the "
        "exception text of a failed parse, and a parser quotes the offending "
        "source line back -- tree content the user merely pointed at, so a "
        "malformed workspace declaration holding a credential would otherwise "
        "be echoed verbatim. Redacted at construction (`_warning_reason`), so "
        "no unredacted copy of the reason ever exists for a later consumer (a "
        "log line, a persisted report) to leak.",
    ),
    (
        "AWS identity-probe failures",
        "aws_consent.py",
        "The stderr of a failed `aws sts get-caller-identity`, run to show the "
        "operator which account a paid AWS service would bill before they confirm "
        "it. The text reaches the Settings > Voice consent card "
        "(`identityDetail` over `GET /api/aws/consent`), which is the only "
        "surface that carries it. The AWS CLI quotes back what it was resolving, "
        "so a failure "
        "can carry a `credential_process` command line, an SSO start URL, or a "
        "role ARN, and an endpoint override can carry an inline-credential URL -- "
        "so the first stderr line goes through the shared credential "
        "chain (inside URLs too) at the source, before it is put on an `Identity`.",
    ),
    (
        "Off-host backup uploads (opt-in)",
        "snapshot_redact.py",
        "The copy of a backup bundle that leaves the machine for object storage. The "
        "destination is not this module's business: the AWS Control app owns the bucket, "
        "its hardening, the consent grant and the transport, and refuses to send at all "
        "if that posture is missing or unreadable. What lives here is the one thing a "
        "hardened destination does not do -- rewriting the bytes that leave -- because a "
        "private bucket still holds whatever was put in it, and the operator's own "
        "account is not the only place a restored bundle can end up. An operator opts IN "
        "to rewriting the outbound copy through the credential chain (inside URLs too); "
        "it is OFF by default because substituting a tag changes length, which "
        "invalidates any format that depends on byte offsets. When it is on, databases "
        "are rewritten value-by-value through SQL rather than over their bytes, and every "
        "outbound database is rebuilt so no old value survives in page slack. A pass that "
        "cannot complete refuses the send rather than falling through to an unredacted "
        "one. The LOCAL archive is never redacted either way: it does not cross the "
        "boundary, and rewriting it would damage the only copy that restores complete.",
    ),
    (
        "Off-host backup pushes (the boundary itself)",
        "apps/builtins/aws_control/backend/backup.py",
        "Where a bundle actually leaves the machine. This module runs no scanner itself: "
        "the only redaction it performs is the call into `snapshot.prepare_redacted_copy`, "
        "which runs the full credential chain (inside URLs too) in `snapshot_redact.py` "
        "(the row above). It is named here anyway because the call ORDER is the control -- "
        "redaction runs before the upload is authorized and before any bytes reach the "
        "transport, so a redaction that raises stops the push instead of letting it "
        "proceed unredacted, and this module pushes whatever the seam returns: the "
        "redacted copy when the operator opted in, the original when they did not. "
        "Reversing those two steps would leave the guarantee intact on paper while "
        "sending the secrets anyway, which is why the boundary gets its own row rather "
        "than being left implicit in the module that computes the copy.",
    ),
    (
        "Session intent summaries",
        "session_summary.py",
        "Intent-summary payloads persisted to the `.intents` sidecar and served by "
        "`GET /api/chat/slots/{slot}/summary`. The payload is model output derived "
        "from transcript text, so a secret pasted into the chat can be "
        "reproduced inside it; `normalize_payload` runs the whole nested payload "
        "through the credential chain (inside URLs too) before the write, because "
        "the sidecar is durable and read straight back to the panel.",
    ),
    (
        "Automatic session status cards",
        "dashboard/card_lifecycle.py",
        "Bounded recent transcript messages sent to the background model and its "
        "HTML/text response served by GET /api/chat/slots/{slot}/dashboard-card. "
        "Both boundaries run credential redaction (inside URLs too) before "
        "model input or cached publication; the owner-only GET never generates content.",
    ),
    (
        "Cross-session turn delivery",
        "dashboard/chat_delivery.py",
        "The text a steer or a queued message carries into a turn, on the path "
        "`POST /api/chat` uses. Two boundaries in one call: the text is persisted "
        "into the slot's transcript and broadcast to every connected browser as a "
        "`steer_push` / `queue_push` card, so the scan happens here, before either "
        "boundary, for every origin except the session's own human, whose text is "
        "shown as typed like an ordinary send's row.",
    ),
    (
        "Queued-message drop notice",
        "dashboard/session_control_parts/delivery_containment.py",
        "The excerpt of a queued message a drain dropped, posted back to the channel "
        "it was addressed from (`notify_channel_recipient_dropped`): conversation "
        "text leaving for an external channel, scanned for credentials, "
        "inside URLs too, on the way out.",
    ),
    (
        "Session control read",
        "dashboard/session_control_parts/session_status.py",
        "Another session's transcript tail and its cached intent summary, served by "
        "`GET /api/session-control/read` and `GET /api/session-control/summary` to "
        "the calling agent. Conversation "
        "content read off a live slot, so it can carry a credential a tool "
        "printed — the same output-boundary reason as the session-storage inventory "
        "below, with the reader being an LLM rather than the browser.",
    ),
    (
        "Session control queue",
        "dashboard/session_control_queue.py",
        "The first 50 queued entries on a session the caller manages, whether a "
        "person, another session or the caller queued them, served by "
        "`POST /api/session-control/queue` to the calling agent. Queued text has "
        "not run yet, so it can carry a key someone pasted; the excerpt and the "
        "entry id are redacted on the way out for the same reason as the "
        "session-control read above.",
    ),
    (
        "Session storage inventory",
        "dashboard/handlers/session_storage.py",
        "A session's title and its first message, served by "
        "`GET /api/system/session-storage/sessions` and its per-row detail. Both are "
        "conversation content read straight off a transcript, so either can carry a "
        "key someone pasted into a chat — the same output-boundary reason as the "
        "session-memory titles below.",
    ),
    (
        "Workflow management responses",
        "dashboard/handlers/workflows.py",
        "Authored workflow source, reusable definitions, revision lineage, and run output "
        "served to the Agent Capabilities panel or returned through the workflow MCP tools. "
        "These values can contain model-authored text or tool results, so every nested key and "
        "value passes through the credential chain (inside URLs too) before egress.",
    ),
    (
        "Kiro Workflows API responses",
        "dashboard/handlers/kas_workflows.py",
        "Run rows, recipe details, step transcripts and error text the Kiro Workflows "
        "routes serve to the dashboard. Each JSON body and error passes through the "
        "credential + exfiltration-URL chain (_redact_obj) on its way out.",
    ),
    (
        "Kiro Workflows rewind refusal",
        "kas_workflows/chat.py",
        "The run names a refused rewind, edit-resend or regenerate answers in its 409 "
        "body. They are read from the router's rows, which Kiro Agent and the recipe "
        "author supply, and pass through redact_via_context where the refusal is built.",
    ),
    (
        "Kiro Workflows run messages",
        "kas_workflows/router.py",
        "Run and step names, step notes, held approval titles, commands and plan text, "
        "and the reconnect replies the router writes into a chat transcript, "
        "a bell notification, the security event log or an approval card. Kiro Agent "
        "and the recipe author supply this text, so it is redacted where the router "
        "builds it, before any of those surfaces sees it.",
    ),
    (
        "Kiro Workflows step questions",
        "kas_workflows/asks.py",
        "A workflow step's (or a chat's own Kiro Agent) question text, answer labels "
        "and plan task text, shown on the run view, the chat's permission card and a "
        "channel approval card. Redacted where the question is parsed.",
    ),
    (
        "Kiro Workflows step chat",
        "kas_workflows/step_transcripts.py",
        "Text of a workflow step's own session, kept from the session/update frames "
        "its Kiro Agent process sends and served by the step transcript route. "
        "Neutralized, redacted through redact_via_context and capped as each "
        "transcript is rendered.",
    ),
    (
        "Chat pin previews",
        "dashboard/chat_pins.py",
        "Message previews submitted to POST /api/chat/pins are persisted to "
        "chat_pins.json and re-rendered by the pinned-messages panel, so the "
        "preview is an output boundary; credentials, inside URLs too, are "
        "redacted before storage and on every response path (list and "
        "idempotent duplicate-create) via _redacted_pin.",
    ),
    (
        "Skill context budget",
        "dashboard/handlers/skill_budget.py",
        "Skill display names served by `GET /api/skills/-/budget`. An auto-skill's "
        "frontmatter `name` is written by the agent, so it is LLM-authored text that "
        "reaches the dashboard verbatim — the same output-boundary reason as the "
        "session-memory titles below.",
    ),
    (
        "Session & task memory panel",
        "dashboard/session_memory.py",
        "Chat titles served by `GET /api/sessions/memory`. Titles are generated from "
        "user content, and the resume path in `chat_handlers` assigns a "
        'client-supplied `body["title"]` to the slot with no scan of its own, so this '
        "serializer is the boundary that guarantees the scan — the same "
        "output-boundary reason as the sibling subagent-task text.",
    ),
    (
        "Session transfer bundle",
        "dashboard/session_transfer.py",
        "Transcript content copied to another Kiro Crew instance over an Instances "
        "tunnel. The bundle LEAVES this host, so it is an output boundary: a "
        "transcript written before the redactors existed (or carried in from a "
        "channel) can still hold a raw credential on disk, and relying on the "
        "receiving instance to scrub it would send the secret across the boundary "
        "first. This covers **Layer A only** — the display transcript, plus the "
        "title and origin label. The Layer B kiro-cli context is deliberately "
        "forwarded BYTE-EXACT and is NOT scrubbed: its thinking blocks carry a "
        "provider signature over their own content, so any rewrite invalidates the "
        "conversation and the peer's next turn is rejected (measured: a leaf-string "
        "pass altered a signature in 41% of one developer machine's 704 sessions). "
        "Redacting that artifact and transplanting it are mutually exclusive. What "
        "bounds the exposure is the destination rather than the payload — a send "
        "goes to the OPERATOR'S OWN peer instance over a tunnel they authenticated, "
        "and the peer stores it 0600 — so Layer B never leaves the operator's own "
        "trust boundary. Inbound Layer B is validated structurally (parse-only, "
        "never rewritten) and refused whole if any record does not parse.",
    ),
    (
        "Federated session search",
        "dashboard/handlers_instances.py",
        "Rows returned by GET /api/instances/search-sessions, straight to the "
        "browser. Two distinct inputs make it an output boundary of its own: "
        "PEER rows are untrusted remote JSON (allowlist-reshaped, then title/"
        "snippet re-redacted locally — the peer claims to have scrubbed, this "
        "hub does not take its word for it), and LOCAL rows come from "
        "conversation_log.search_sessions directly, bypassing the "
        "/api/sessions/search handler where the local redaction normally runs, "
        "so the same title/snippet scrub is applied here.",
    ),
    (
        "Peer live-session list",
        "dashboard/handlers_instances_peer.py",
        "Rows returned by GET /api/instances/{id}/chat-slots, straight to the "
        "browser's Sessions list. A second, distinct Instances boundary from "
        "the federated search above: these are a connected peer's OPEN session "
        "titles, and a title is MODEL-AUTHORED text produced on the other machine. "
        "The local half of that same list has its title scrubbed by "
        "dashboard/slot_projection.py before it renders, so a peer row forwarded "
        "as-sent would be the one row in a merged list whose text never met a "
        "redactor. Allowlist-reshaped to the fields the sidebar reads, then every "
        "string run through the peer-text sink (scrub before clamp, so a "
        "credential cannot survive by sitting past the length limit).",
    ),
    (
        "Profile artifact",
        "perf_sampler.py",
        "Folded-stack profiles written by `kirocrew perf sample`. Frame labels are "
        "code identifiers and shortened paths, but the artifact exists to be sent "
        "to a maintainer, and py-spy's raw output embeds absolute paths from the "
        "target process — so it is an egress boundary, redacted on the way out.",
    ),
    (
        "Auto-Improvement fallback tool audit",
        "apps/builtins/auto_improvement/spine/agent_runner.py",
        "Per-tool SEL events for the unattended subprocess agent carry the tool's TARGET "
        "HINT — a path, glob or shell command the model chose. On-disk SEL records are not "
        "redacted by the writer and the persisted HMAC chain signs the bytes as-written, so "
        "the hint is redacted here, before `log_tool_invocation`. Fail-closed: a redactor "
        "that cannot run emits a fixed placeholder rather than raw agent text.",
    ),
    (
        "Auto-Improvement commit messages",
        "apps/builtins/auto_improvement/spine/driver_commit.py",
        "Agent-authored commit subjects/bodies redacted before they become PERMANENT git "
        "history — both the local keep commit and the direct-push commit. A pushed commit "
        "message cannot be edited without rewriting history, so this is a one-way egress "
        "boundary.",
    ),
    (
        "Auto-Improvement one-click commit",
        "apps/builtins/auto_improvement/backend/commit.py",
        "The operator-triggered commit path builds its message from the queued PR body "
        "(agent-authored prose) and redacts before committing — same "
        "cannot-be-unpublished reason as the driver's path.",
    ),
    (
        "Auto-Improvement MCP tool results",
        "apps/builtins/auto_improvement/backend/mcp_server.py",
        "Every `tools/call` result is serialized run evidence handed to an LLM — a finding's "
        "note/signature/hypothesis are the model's own prose. Redacted BEFORE truncation so "
        "the cut cannot split a credential into a fragment the scanner misses. FAIL-CLOSED: "
        "these six tools are conveniences, so withholding a result beats leaking. The ERROR "
        "paths are scanned too (`_redact_error`): tool ARGUMENTS reach exception text by "
        'design — `get_finding` raises "no finding with fingerprint <fp>" with the caller\'s '
        "raw value — so a credential-shaped argument would be echoed straight back to the "
        "model and into the SEL record unless scrubbed. The exception type and JSON-RPC "
        "error code are composed in after scrubbing, so the message stays actionable.",
    ),
    (
        # The watcher's residual risk, disclosed because accepting it is the OPERATOR's
        # decision and a silent limitation is the real defect. Measured: a nested process under
        # `mode="strict"` sees ~/.aws, ~/.config/gh and ~/.docker EMPTY on a populated host,
        # and ~/.ssh exposes only `known_hosts` (host-key verification needs it) while
        # id_rsa/*.key stay hidden — so CREDENTIALS are confined. NETWORK EGRESS is NOT: the
        # sandbox never enters a network namespace (no CLONE_NEWNET; its docstring explains
        # agentic commands need reachable networking), and while curl/wget/nc are denied,
        # `python helper.py` is allowed and can open a socket. The shell denylist cannot close
        # that — it gates the requested command, not what the command then does. Consequence:
        # point the PR watcher only at repositories whose PR comments you would be willing to
        # execute; the row detail below states that consequence to the operator.
        "Auto-Improvement PR-watcher egress boundary",
        "apps/builtins/auto_improvement/backend/pr_watchers.py",
        "The watcher reads UNTRUSTED text (pull-request comments, check logs) and runs with an "
        "auto-approved shell, because its job is to run the repository's own build/test/lint, "
        "rebase, and commit. Credential stores are hidden by the strict sandbox (verified), but "
        "network EGRESS is deliberately reachable and a nested interpreter can open a socket "
        "even though curl/wget/nc are denied. Two OPT-IN gates, both default OFF, both a "
        "one-time consent: `watcherAcceptEgressRisk` is a HARD precondition — `_make_runner` "
        "refuses to build any watcher runner without it, so a watcher cannot run at all until "
        "the operator acknowledges this egress boundary — and `watcherAutoStart` separately "
        "gates whether a polled GET may PROMOTE watchers (without it a promote would need no "
        "operator action, leaving no consent moment). Treat setting either flag as agreeing to "
        "execute the pull request's comments.",
    ),
    (
        "Auto-Improvement run activity feed",
        "apps/builtins/auto_improvement/backend/runner.py",
        "The live activity ring buffer carries RAW model output — assistant text and the "
        "`command` of a bash tool call — and is served verbatim by GET /run into the "
        "dashboard — so this is an egress boundary, not an internal log. FAIL-CLOSED: an "
        "unscannable string becomes a fixed placeholder while the event structure, "
        "timestamps and other fields survive, so the operator still sees the run "
        "progressing without unscanned text reaching the browser. Recursive, because the "
        "agent event is nested. The WATCHER snapshot and chat-session records are scanned on "
        "the same grounds (`routes._redact_tree`): the watcher log ring is redacted on WRITE, "
        "and `WatcherState.as_dict` beside it serves `target`/`title`/`lastNote`/"
        "`verdictReason`/`fixing` — all model- or pull-request-derived, and the watcher "
        "ingests PR text as untrusted input by design, so unscanned a credential-shaped "
        "`target` would reach the browser verbatim. The session "
        "records go through it too, because `save_session` merges the caller's patch and the "
        "stored `title` is built from a finding's target. So do the route ERROR bodies: "
        "`commit.py` builds its `error` from git stderr — which quotes refs, paths and "
        "whatever a repository's own hooks printed — scrubbed at that source "
        "(redact-then-bound) so its character bound can never cut a credential mid-match. "
        "A refused commit is surfaced at the finding row, which makes that error a live path "
        'to the browser, so all five `result.get("error")` responses plus the '
        "PR-status and draft bodies are scanned. "
        "Covers the TERMINAL ERROR field on the same response too "
        '(`_fail`): `f"{type(exc).__name__}: {exc}"` is scanned like the feed beside it, '
        "because an exception message routinely quotes what failed — a git url, a "
        "subprocess argv, a path — so a run dying on an agent-influenced value would carry "
        "it to the browser. The exception TYPE is composed in after redaction so "
        "the message stays actionable.",
    ),
    (
        "Auto-Improvement PR prose",
        "apps/builtins/auto_improvement/profiles/pr_recipe_base.py",
        "The pull/merge-request TITLE and BODY are agent-authored prose published by "
        "`gh pr create` or `glab mr create`, and a published description cannot be "
        "un-published. Redacted in place because prose survives rewriting; the DIFF "
        "beside it is instead detected-and-refused by "
        "`spine/push_policy.py:scan_content_for_secrets`, since rewriting a patch would "
        "corrupt the fix the gate proved.",
    ),
    (
        "Auto-Improvement finding evidence",
        "apps/builtins/auto_improvement/backend/routes.py",
        "The candidate diff and drafted PR body are agent-authored text read back off "
        "disk and rendered in the operator's browser by GET /findings/{fp}. FAIL-CLOSED, "
        "unlike the watcher log below: the text stays on disk and re-readable, so "
        "withholding it beats serving it unscanned.",
    ),
    (
        "Auto-Improvement watcher log",
        "apps/builtins/auto_improvement/backend/pr_watchers.py",
        "Per-PR watcher log lines carry agent output and third-party CI text and are "
        "served to the dashboard via GET /watchers/{fp}/log with NO second scan, so this is "
        "the only pass between that text and the browser. FAIL-CLOSED: an unscannable "
        "line becomes a fixed placeholder, so the log keeps advancing without serving "
        "unscanned text.",
    ),
    (
        "Side-chat parent snapshot",
        "dashboard/side_context.py",
        "Parent user/assistant turns embedded in the side-chat prompt. The prompt "
        "leaves the dashboard's own storage and is persisted by kiro-cli into its "
        "session file, so this is an egress boundary rather than an internal read.",
    ),
    (
        "Dashboard live stream",
        "dashboard/chat_turn/stream_chunks.py",
        "Per-chunk StreamRedactor on the chat_chunk WebSocket stream — withholds a "
        "trailing credential-class run so a secret split across chunks cannot cross "
        "the wire.",
    ),
    (
        "Dashboard thinking stream",
        "dashboard/chat_turn/stream_chunks.py",
        "Separate StreamRedactor for the ephemeral chat_thinking stream.",
    ),
    (
        "Cron run live stream",
        "slack/gateway_runtime/cron_dispatch.py",
        "Per-chunk StreamRedactor on a scheduled cron run's text before it reaches "
        "the job tab's Crew API chat stream record, the shape the dashboard's "
        "chat_chunk stream is redacted in.",
    ),
    (
        "Dashboard final message",
        "dashboard/chat_turn/segment_flush.py",
        "Full-text redaction pass over the assembled assistant turn before it is " "finalized.",
    ),
    (
        "Dashboard slot snapshot",
        "dashboard/state_parts/slot_transcript.py",
        "Every message, tool input, tool output, and title in the slot payload sent "
        "to the browser.",
    ),
    (
        "Session detach notice",
        "dashboard/state_parts/session_events.py",
        "The notice sent to a channel whose session-resume binding was cleared — a "
        "separate egress boundary from the browser payload, and its session title is "
        "user-controlled, so the rendered notice is re-scanned through the shared "
        "display_safe sink before it reaches the transport.",
    ),
    (
        "Channel session surfacing",
        "dashboard/channel_slots.py",
        "Titles and hydrated transcript of a Slack/Discord/Teams conversation as it is "
        "surfaced into a dashboard chat slot — the channel transport is a separate "
        "egress boundary, so its content is re-scanned before reaching the browser.",
    ),
    (
        "Session history (JSONL)",
        "history_append.py",
        "Redacted before persistence, so a leaked credential is not written to disk "
        "and replayed into later context.",
    ),
    (
        "Auto-skill update merge prompt",
        "history_consolidation_skills.py",
        "The existing live skill body is redacted before it enters the model prompt "
        "that merges a proposed update, and the model's merged output is scanned again.",
    ),
    (
        "Auto-skill pending candidate staging",
        "history_consolidation_skills.py",
        "LLM-authored descriptions, triggers, procedures, and generated scripts are "
        "redacted before SkillsLoader writes a pending create or update candidate.",
    ),
    (
        "Auto-skill direct publication",
        "history_consolidation_skills.py",
        "LLM-authored descriptions, triggers, and procedures are redacted before "
        "immediate live skill creation or direct refinement through SkillsLoader.",
    ),
    (
        "Side-panel stream",
        "dashboard/handlers/side.py",
        "StreamRedactor mirroring the main chat for the side-question stream.",
    ),
    (
        "Reply-thread stream and store",
        "dashboard/chat_threads.py",
        "Three boundaries of a reply thread on a Bot chat message: the "
        "StreamRedactor on the Bot's live reply (as the side panel's), the "
        "thread envelope (parent, surrounding chat and prior replies, which "
        "kiro-cli persists into its own session file), and every stored reply "
        "and quoted parent on its way out of the sidecar to the browser.",
    ),
    (
        "Steering file metadata",
        "dashboard/handlers/steering.py",
        "First-heading descriptions and display paths in the /api/steering listing "
        "and detail responses. Document CONTENT is deliberately NOT redacted: it "
        "populates the tab's editor and is written straight back on save, so "
        "redacting it would overwrite the user's own file with markers.",
    ),
    (
        "Kiro cloud steering listing",
        "dashboard/handlers/steering_cloud.py",
        "Descriptions, declared front-matter values and display paths of the steering "
        "Kiro cloud syncs, in the /api/steering listing, through the Steering tab's "
        "_redact_meta. No document body leaves this route.",
    ),
    (
        "Per-chat steering list",
        "dashboard/handlers/chat_steering.py",
        "Display paths in the /api/chat/slots/{slot}/steering listing, through the "
        "Steering tab's _redact_meta. No document body leaves this route.",
    ),
    (
        "Telemetry spend ranking",
        "dashboard/handlers/telemetry.py",
        "Session titles attached to the conversations-by-spend rows of "
        "/api/telemetry/startup. `display_title` is model-authored, and this is a "
        "SECOND egress path for it alongside the slot snapshot — a title set "
        "through `api_chat_slot_resume` reaches the slot unredacted, so nothing "
        "upstream of this handler has scanned it.",
    ),
    (
        "OpenAI-compatible API",
        "dashboard/openai_compat.py",
        "Streamed and non-streamed completions served to third-party clients.",
    ),
    (
        "Crew API responses",
        "dashboard/crew_api_responses.py",
        "The input texts of a POST /v1/responses turn: each is redacted here before it "
        "is written to the turn's record. `metadata`, the model name and the names of "
        "ignored fields go back as the caller sent them, and the record holds them as "
        "sent.",
    ),
    (
        "Crew API response answer",
        "dashboard/crew_api_response_answer.py",
        "The reply text and the failure reason of a POST /v1/responses turn, redacted "
        "before the answer leaves, as JSON or as the stream's final Response. The "
        "turn's record holds that answer's reply alone.",
    ),
    (
        "Crew API json_schema result",
        "dashboard/crew_api_structured_output.py",
        "The result a json_schema turn of POST /v1/responses hands in with its "
        "submit_result tool. Each string in it, property names included, is redacted "
        "with the route's _redact, and then the whole JSON text is; a result that "
        "either pass would change past its schema or when read back is refused as the "
        "tool's error and never kept. The kept result is the turn's reply text.",
    ),
    (
        "Crew API response read-back",
        "dashboard/crew_api_response_reads.py",
        "The reply text, the failure reason and the input texts of a kept POST "
        "/v1/responses turn, served again by GET /v1/responses/{response_id} and its "
        "input_items. Each is redacted again with the route's _redact on its way out; "
        "a record file that is not the one shape the store writes is not served, and "
        "in that shape every other field is a fixed value or one of the three sent "
        "back as they are. No stream event is kept: a stream's events are made again "
        "from the redacted answer, and from the kept text of its deltas only when "
        "that redaction changes nothing in them, judged joined. `metadata`, the "
        "model name and the names of ignored fields go back as the owner sent them.",
    ),
    (
        "Crew API conversation history",
        "dashboard/crew_api_conversation_lists.py",
        "The input texts and the reply text of each kept turn of a conversation, "
        "served by GET /v1/conversations/{conversation_id}/items. Each is redacted "
        "again with the route's _redact on its way out, as a turn read back is. A "
        "turn's failure reason is not served here.",
    ),
    (
        "Crew API artifact comments",
        "dashboard/crew_api_artifact_comments.py",
        "The text of each comment on an artifact, served by GET "
        "/v1/crew/artifacts/{artifact_id}/comments and in the answer to its POST, "
        "redacted with the route's _redact (the exfiltration-URL scanner, then the "
        "credential scanner, as the dashboard's own comment list runs them) on its way out. A comment posted through the route is redacted before "
        "it is stored. The author's login goes to the machine owner alone; an app "
        "gets the author's kind.",
    ),
    (
        "Crew API response stream",
        "dashboard/crew_api_response_stream.py",
        "The text deltas of a streamed POST /v1/responses turn pass through "
        "StreamRedactor with the route's _redact before they leave. Its final text "
        "is the concatenation of those deltas, including on failure. Held text is "
        "redacted at the turn's end; oversized sensitive runs are replaced and their "
        "continuations discarded. Approved links' token values are redacted too.",
    ),
    (
        "Crew API response feed",
        "dashboard/crew_api_response_feed.py",
        "A POST /v1/responses turn's output as JSON: each run of reply text from the "
        "turn's live record, already redacted on the chat's wire, passes the route's "
        "_redact whole again. Tool call and approval texts pass the route's _redact, "
        "whatever the dashboard setting, before they are charged or cut, and are given "
        "only in the live answer: the kept record holds none.",
    ),
    (
        "Crew API live turn record",
        "dashboard/crew_api_chat_stream.py",
        "The tool and approval texts a running turn's live record keeps for a POST "
        "/v1/responses answer. A text the chat's frame or the engine already cut keeps "
        "none of what a stream redactor would hold back at the cut, so no start of a "
        "credential at the cut reaches the answer; a long label is redacted whole "
        "before it is cut. The dashboard's own view is unchanged.",
    ),
    (
        "Crew API tool call details",
        "dashboard/crew_tool_data.py",
        "What the engine said of a tool call and of an approval's options, served to the "
        "machine owner in GET /v1/crew/chats/{chat_id}/stream and .../items and in the owner's "
        "approvals: the input object, the edits, the paths, the kind, the call's id and the stop "
        "reason. All of it is redacted in full (`always_scan`), whatever the owner's switch says. "
        "The whole value is redacted as one text, before any part is left out for its size, "
        "and each string of it alone, names too, and a "
        "string is served only when both leave it standing, so a private key sent line by line "
        "is not. A token cut in two over two values is known by neither reading, here as in the "
        "text form. What cannot be settled is dropped and marked. A chat's saved row keeps the "
        "kind and the status alone; the rest is only in the running turn's memory.",
    ),
    (
        "Crew API chat list",
        "dashboard/crew_api_chat_rows.py",
        "The title of each chat served by GET /v1/crew/chats, to the owner and to an app "
        "that holds chats:list. It passes the exfiltration-URL scanner, then the "
        "credential scanner, and is then cut to its length cap; a grant with titles off "
        "gets null. Every other field of a row is an id, a time, a model name or a fixed "
        "value, never text written in the chat.",
    ),
    (
        "Crew API chat change",
        "dashboard/crew_api_chat_edit.py",
        "The answer of PATCH /v1/crew/chats/{chat_id}, to the machine owner alone: the "
        "chat list's row, redacted there, and the name of the chat's language model, which "
        "passes the exfiltration-URL scanner, then the platform's active credential policy. "
        "A refusal gives "
        "the dashboard switch's own message. The audit row and the log hold the changed "
        "field's name, never its value.",
    ),
    (
        "Crew API chat items",
        "dashboard/crew_api_chat_items.py",
        "The text of each message item served by GET /v1/crew/chats/{chat_id}/items to "
        "the machine owner, user text included, and each mcp_call item's tool name, "
        "server label, arguments, output and refusal text. For the owner's own dashboard "
        "(the owner however the dashboard signed in, not an Authorization credential, not an "
        "app or a teammate, and not pane-relayed) each gets only "
        "the dashboard's own display pass for the same field, which follows the owner's "
        "redaction setting and leaves the user's own text as the slot detail shows it; for "
        "every other caller each passes the exfiltration-URL scanner, then the credential "
        "scanner in full, whatever the setting.",
    ),
    (
        "Crew API knowledge search",
        "dashboard/crew_api_knowledge.py",
        "The title and snippet of each row served by POST /v1/crew/knowledge/search, to "
        "the owner and to an app that holds knowledge.read and knowledge:read, pass the "
        "knowledge redactor (exfiltration URLs, then credentials) before the snippet is "
        "cut to its length cap. The score is a number and source_id an id; the query is "
        "never logged or audited.",
    ),
    (
        "Crew API Kiro bot messaging timeline",
        "dashboard/crew_api_bot_messaging.py",
        "The text of each message row served by /v1/crew/bot-messaging/* to the owner "
        "passes the URL and credential redactors, the owner's own posts too, since a Bot "
        "can write to the chat with its own key past the facade's scrub.",
    ),
    (
        "Crew API memory recall",
        "dashboard/crew_api_memory.py",
        "The text of each row served by POST /v1/crew/memory/recall, to the owner and to an "
        "app that holds memory.read, memory.global, memory:read and the grant's Global "
        "memory switch, is checked with the memory redactor at every JSON-escape layer, "
        "before and after invisible characters are removed: a row that holds a "
        "credential, including one inside a link, is withheld whole, and so is a row the "
        "recall cut short; ordinary links are kept. Only Global memory's facts "
        "and episodes are read; source is the kind alone and score a number; the query is "
        "never logged or audited.",
    ),
    (
        "A conductor mode root's worker list and timeline",
        "dashboard/handlers/crew_workers.py",
        "The side panel's worker cards (a closed worker's saved title, the ledger "
        "line through the board's deep redactor) and every timeline bar and mark "
        "label, which are slices of transcript rows: each passes credential "
        "redaction, inside URLs too (the display battery for timeline labels) "
        "before it reaches the browser.",
    ),
    (
        "One crew member's in-place recap",
        "dashboard/handlers/crew_worker_recap.py",
        "The Bot Sessions tab's recap: the work item's title, report summary, "
        "decision, artifacts, PR link and pending approval tool names, each passed "
        "through the work-ledger board's deep redactor before it reaches the browser.",
    ),
    (
        "Remote session Git views",
        "coder/session_browse.py",
        "Git status, log and diff output and error text pass the shared "
        "credential redactor (inside URLs too) at the gateway before reaching "
        "the dashboard, preserving record separators and patch framing.",
    ),
    (
        "Agent spec chooser descriptions",
        "agent_spec_pin_ops.py",
        "Each claimant's `description` and package label, read from a spec file an "
        "agent may have written, pass the credential redactors (inside URLs too) "
        "before they are carried in the chat metadata of the spec chooser card.",
    ),
    (
        "Fork merge-back summaries",
        "dashboard/chat_merge_back.py",
        "The summary the background model writes of a fork's new messages, on its way "
        "to the merge dialog, where the person edits it before Merge writes it into "
        "the parent chat, and the fork's title the merge card shows. Both pass through "
        "the active credential policy before they leave the gateway; the summary is cut "
        "to the merge limit only after that.",
    ),
    (
        "Settings changed outside Kiro Crew",
        "config/loosening_provenance.py",
        "The before and after values in the changed-key diff of a hand-edited "
        "settings file, on their way to the owner's Settings -> Security pending "
        "card in the browser. Runs the credential redactor "
        "only, as a test: a string it would alter is withheld from the diff and "
        "the row is marked redacted, as is any value under a credential-like key, "
        "an env or headers section, an over-long string or a nested value.",
    ),
    (
        "Session reload failure notice",
        "dashboard/system_notices.py",
        "The error a reload's failed respawn raised, as `session_reload_failed_notice` "
        "writes it into the chat row that closes the reload's notice. That row is kept "
        "in the slot's transcript and broadcast to every connected browser, so the "
        "whole error passes `redact_and_truncate` before it is cut to the row's bound.",
    ),
    (
        "Worktree create refusals",
        "dashboard/handlers/worktree.py",
        "git's own line saying why it cannot open a project as a work tree, returned "
        "as the `detail` of the 400 a follow-up card's worktree create gets and shown "
        "under the suggestion. The line can echo a `gitdir:` path from a `.git` file "
        "whoever can write the folder chose, so it passes `redact_via_context` "
        "before it leaves the gateway.",
    ),
    (
        "Crew tags a peer advertises to a dispatching hub",
        "dashboard/remote_dispatch_headroom.py",
        "The `tags` in this crew's remote-dispatch headroom, read by the owner's hub "
        "on another machine. They come from `work_ledger.remote_dispatch_tags`, are "
        "held to a short lower-case word shape, and a tag the exfiltration-URL and "
        "credential redactors (`redact`) would change is dropped rather than sent, "
        "because an operator can paste a token into the list. The login words "
        "beside them are fixed constants.",
    ),
    (
        "A lease refusal in the tunnel status and the gateway log",
        "relay_client/lease.py",
        "The lease service's own message, appended to a refused lease's text in "
        "`/api/tunnel/status` (which teammates can read) and its log line. It is "
        "kept only as plain ASCII words with no ARN or 12-digit number, passes "
        "the credential redactor (`redact_via_context`) and is cut to 200 "
        "characters; anything else leaves the text the gateway wrote itself.",
    ),
    (
        "The prompt a turn sent",
        "dashboard/handlers/prompt_as_sent.py",
        "The Context tab's prompt as sent: the text one turn sent the agent, read from "
        "the in-memory prompt record, passes the exfiltration-URL and credential "
        "redactors before it reaches the owner's browser.",
    ),
    (
        "App backend audit rows",
        "apps/sel_client.py",
        "Every audit row a spawned app backend posts to the gateway's `_sel` route, "
        "where the gateway signs it into the security log. Each text field (outcome, "
        "resources, error and an event's metadata values) passes `_redact_and_clip` "
        "before the row is queued or sent, so a credential cannot ride in the row and "
        "the row stays under the route's body cap. That pass runs both scanners, "
        "exfiltration URLs and credentials, in the client, and the gateway "
        "redacts the row again when it signs it.",
    ),
    (
        "App Kiro call error bodies",
        "apps/kiro_calls.py",
        "The Kiro BFF's own error message, passed back to the app that made the call "
        "in `kiro.message`. The upstream can echo request headers, so every token the "
        "call sent is replaced first (a bare token matches no secret pattern) and the "
        "credential scanner then runs over the text, cut to 300 characters.",
    ),
    (
        "Managed-environment service error text",
        "managed_env/client.py",
        "The managed-environment service's own error message, kept on the client's "
        "error for the caller to show. A 401 or 403 keeps no message; any other has "
        "the bearer the call sent replaced first, then passes the credential scanner, "
        "cut to 200 characters.",
    ),
    (
        "Managed-environment failed step output",
        "managed_env/engine.py",
        "What a managed environment printed in a launch step that failed, kept before "
        "the environment is deleted: its last 20 lines go to the gateway log, and the "
        "first and last line that names a cause, each cut to 120 characters, to the "
        "launch error the dashboard shows. Both pass the exfiltration-URL and "
        "credential redactors first.",
    ),
    (
        "Failed launch log on the launch card",
        "cloud/launch_failure_log.py",
        "What a machine printed before a launch that did not start removed it, kept "
        "on the launch job and shown on the failed launch card behind Show log: the "
        "credential redactors run over the whole text, the user name in a home path "
        "becomes ~, and only the last 60 lines of at most 400 characters are kept. "
        "When redaction cannot run, the text is withheld.",
    ),
    (
        "Browser page text handed to an app",
        "apps/browser_page_port.py",
        "Every string `ctx.browser.page(slot)` returns to an app's backend: the page "
        "outline, a tab's address and title, an op's result or error, the live view's "
        "address and title and a picked element's name. Each passes the "
        "exfiltration-URL and credential redactors whole before any cut to a length.",
    ),
    (
        "The work a restart is waiting on",
        "work_holders.py",
        "The names a busy restart idle check lists to the CLI on the gateway "
        "host: dashboard slot keys and cron job names. Terminal control "
        "sequences and format characters are dropped, then the active "
        "credential policy (`redact_via_context`) masks credentials, inside "
        "URLs too, before the name is cut to 64 characters; a host whose "
        "policy cannot be composed lists no name. The CLI repeats it on what "
        "it prints.",
    ),
    (
        "A chat's history search results",
        "dashboard/chat_history_search.py",
        "The excerpt each search hit shows in the browser, cut from a transcript "
        "row. The row's text passes both redactors (exfiltration URLs and "
        "credentials) whole before URLs are shortened and the excerpt is cut, so "
        "a credential inside a long URL never reaches the excerpt.",
    ),
    (
        "An app's sandboxed child output",
        "apps/backend_sdk/children.py",
        "Each line a long-lived sandboxed child writes to stdout or stderr, on its way to "
        "the app that started it (App Kit seam level 29). Each pipe is decoded and passed "
        "through `StreamRedactor` over the active credential policy (`redact_via_context`, "
        "both scanners) under `always_scan`, so a credential split across reads is masked "
        "whole. Output the pass cannot redact is dropped and the child stopped.",
    ),
    (
        "An app's gh output",
        "apps/github_cli_sdk.py",
        "The stdout and stderr of a gh command the gateway ran for an app through "
        "`ctx.github_cli` (App Kit seam level 32), on their way to the app. Both are "
        "passed through `redact_via_context` (both scanners) under `always_scan`, so a "
        "token gh printed is replaced before the app reads it. The token itself is never "
        "in the app's environment: the gateway spawns gh and passes the app no env.",
    ),
    (
        "An app's AWS CLI output",
        "apps/aws_cli_sdk.py",
        "The stdout and stderr of each AWS CLI call an app runs through `ctx.aws_cli`, on "
        "their way to the app (App Kit seam level 33). Both pass `security.redact` before "
        "the app reads them and are withheld when it cannot run; the one exception is "
        "`s3 presign`'s stdout, the signed share link the app asked for.",
    ),
    (
        "An app's pod calls",
        "apps/pods_sdk.py",
        "The answer of a running pod's API to a read an app sent through `ctx.pods.api`, "
        "and a failed call's reason, on their way to the app (App Kit seam level 79). The "
        "pod answered its owner and an app is never the owner alone, so a route that mints, "
        "returns or manages a credential, and a read whose answer no text pass bounds (a "
        "named file, a stored channel credential, an MCP server's stored values), are "
        "refused before the call (`instance_pane_route_class.is_credential_route`, "
        "`is_owner_only_read`), the pod's credential is scrubbed "
        "from the answer in every form, then the answer passes `redacted_for_app`, the app "
        "pass the gh output takes too. The credential itself never reaches the app: the "
        "gateway mints it and spends it on that one request.",
    ),
    (
        "An app's pull request reads",
        "apps/source_sdk.py",
        "A pull request and its checks an app reads through `ctx.source`, and a failed "
        "read's reason, on their way to the app (App Kit seam level 97). Core's own cache "
        "answers; the result passes `redacted_value_for_app` as a new structure, and the "
        "provider sign-in never leaves core.",
    ),
    (
        "An app's remote hosts",
        "apps/hosts_sdk.py",
        "A host an app launched through `ctx.hosts`, as ids, states and times, and a failed "
        "call's reason, on their way to the app (App Kit seam level 105). The launch job's "
        "error line and a failure's text pass `redacted_for_app`, with a name from the "
        "owner's profile registry replaced; the device-code sign-in prompt, AWS's unredacted "
        "text and the failure log never cross.",
    ),
    (
        "An app's pods on its hosts",
        "apps/host_pods_sdk.py",
        "A pod's state, answers and failures on a host an app launched, through "
        "`ctx.hosts.pod` and `pod_api` (App Kit seam level 109), on their way to the app. The "
        "host job's error and log tails, a transport failure's detail and a bundle's note "
        "pass `redacted_for_app` (through `hosts_sdk._redacted`), and a pod's API answer "
        "passes `redacted_for_app` before the app reads it.",
    ),
    (
        "An app's workflow runs",
        "apps/workflows_sdk.py",
        "The status, events and result of a Dynamic Workflow run an app started through "
        "`ctx.workflows` (App Kit seam level 35), and a refused start's reason, on their "
        "way to the app. Each is a detached copy passed through the workflow routes' own "
        "`_redact_obj` (exfiltration URLs and credentials, mapping keys included) under "
        "`always_scan`, so agent output a step returned is masked before the app reads it.",
    ),
    (
        "An app's agent turn replies",
        "apps/agent_turn_sdk.py",
        "The reply text an app's agent turn hands back to the app, from `ctx.turns.run` and "
        "`ctx.turns.run_oneshot` (App Kit seam level 2). The whole reply passes "
        "`redacted_for_app` in a worker thread, the app pass the gh output takes too: the "
        "active credential policy, both scanners, under `always_scan`, so a secret the model "
        "repeats from a file or a tool result is masked before the app reads it. The error a "
        "failed turn raises, of `ctx.turns.pool().run` and `ctx.members.run` too, is a new "
        "exception whose message and attributes take the same pass "
        "(`app_redaction.masks_errors`), with no cause, context or traceback of the original.",
    ),
    (
        "A pooled agent turn's tool titles",
        "apps/agent_turn_pool.py",
        "The title of each tool an app's pooled agent turn calls, on its way to the app's "
        "event callback (App Kit seam level 38). The whole title passes `redacted_for_app`, the "
        "app pass the replies take (`redact_via_context`, both scanners, under `always_scan`), and "
        "only then is it cut to 200 characters, so a credential the cut would split is "
        "still masked. The tool's input and output never reach the callback.",
    ),
    (
        "A session's first title, to the app whose row created it",
        "dashboard/app_title_notice.py",
        "The first automatic title of a session an app's Sessions New row created, on its way "
        "to the app's `on_session_title_ready` hook. Titling runs inside the chat output seam, "
        "where the owner's redaction switch can stand the chat pass down, so the title passes "
        "`redacted_for_app` in a worker thread (both scanners, under `always_scan`) before the "
        "hook is called. The row id and the session's project directory go with it; no "
        "message of the session does.",
    ),
    (
        "An app's host export archives",
        "apps/host_exports_sdk.py",
        "The archives the gateway builds for an app through `ctx.host_exports` (App Kit seam "
        "level 41) and writes into the app's own `exports` folder. The data-home snapshot "
        "goes through the snapshot format's own egress pass (`snapshot.redacted_bundle_copy`) "
        "under the app's credential policy; each chat or kiro-cli session file must be text "
        "`redacted_for_app` reads (strict UTF-8 holding no NUL, whatever its first bytes, so "
        "UTF-16 or UTF-32 text is left out and counted) and is passed through it before it is "
        "archived, and a member name "
        "that pass would change is left out. A pass that cannot complete refuses the export, "
        "and a refusal's message is masked the same way before the app reads it. The one "
        "unredacted part is the image bytes of the chat pictures an app that holds "
        "`export.sessions.attachments` asks for: no text redactor can read an image, so it is "
        "copied as it is, and the trust prompt says so on that entry's own line. A file among "
        "those pictures that decodes as UTF-8 (an SVG, or text under a picture's name) is text, "
        "and goes through `redacted_for_app` like a transcript. Only a file that opens as a "
        "PNG, JPEG, GIF, WebP or BMP image is copied as it is, and one whose bytes also read "
        "as text is copied only when `redacted_for_app` would change nothing in it; anything "
        "else, UTF-16 text among it, is left out and counted.",
    ),
    (
        "An app's copy of kiro-cli's conversation tables",
        "apps/host_export_conversations.py",
        "kiro-cli's conversation tables the gateway adds to an app's sessions export through "
        "`ctx.host_exports` (App Kit seam level 41): two allowlisted tables read read-only "
        "into a fresh database, every text cell passed through `redacted_for_app` and bounded "
        "before it is written, under core's own credential-read audit row. A cell the pass "
        "cannot redact, or an audit row that cannot be recorded, drops the tables.",
    ),
    (
        "A Bot's held limits on its Profile tab",
        "mate_held_rules.py",
        "The stored text of each limit a Bot's move held for a person, on its way "
        "to the Bot's Profile tab. The text can quote an old permission rule's "
        "match, so each one passes the "
        "exfiltration-URL and credential redactors (`redact`) before it leaves the "
        "record, and a release compares the list it was sent with that same view.",
    ),
    (
        "A relayed remote pane's reads",
        "dashboard/instance_pane_body_redaction.py",
        "Every text and JSON body the pane relay and its doc relay return from a remote "
        "crew, on its way to the capability holder's browser. Only the credential "
        "redactor runs, in full (`always_scan`), whatever the remote owner's switch says: "
        "the body is the remote's own read, not model output carrying a link; binary "
        "bodies and event streams pass unchanged, and a text body over 8 MiB is refused.",
    ),
    (
        "Background-task rows",
        "agent_sdk/background_tasks.py",
        "A background job's description and notice, as the engine reported them, on "
        "their way to the chat's `background_task_update` frames and its notice rows. "
        "Each string becomes one printable line and passes the credential and "
        "exfiltration-URL redactors before it is stored in the record.",
    ),
    (
        "A background job's output",
        "dashboard/handlers/background_tasks.py",
        "The lines a chat's background-job output route returns from Kiro Agent's "
        "job output, on their way to the browser. They pass the host's credential "
        "policy (`redact_via_context`) as one text, read with lines above the asked "
        "window so a key is seen whole; a key the read cut is withheld, and a "
        "redaction that fails shows nothing.",
    ),
    (
        "The desktop agent's session reads",
        "dashboard/desktop_agent_sessions.py",
        "The person's session titles, cached summaries, folders and tags, and the "
        "session search snippets, served by the `/api/desktop-agent-sessions` routes "
        "to the desktop agent's own chat. Session text a model reads, so it can carry "
        "a credential a tool printed: every string passes the credential and "
        "exfiltration-URL redactors (`search_shown_text.installed_text`) "
        "before it is put on one line, and again before it is cut.",
    ),
)
