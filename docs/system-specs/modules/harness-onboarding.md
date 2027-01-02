# Onboarding a new ACP harness

[harness-parity.md](harness-parity.md) says what a new harness may **not** do to
the Kiro path. This file says what it **must** do to land at all, in the order
the work actually falls out.

The sequence below is derived from onboarding Codex (`ACP_BACKEND_CODEX`), not
reconstructed from KAS and Claude Code after the fact. That matters, because two
of the stages here did not exist as stages until a third harness needed them:
Stage 2 had five capability sets and no tuning channels at all, and Stage 6
was invisible while every known id happened to be selectable. A harness
that walks this list will find gaps the list does not predict; when it does, the
gap belongs here in the same change, as a stage — not in the harness's own
module as a special case.

## The two landing states

A harness lands in one of two states, and choosing between them is Stage 7, not
Stage 1:

- **Dormant.** The core can *spell* the id — it is in `ACP_BACKENDS_KNOWN`, it
  has a provider label, a policy name, and a decided membership in every
  capability set — but no operator can *choose* it. A dormant harness is not a
  stub: its spawn path can be complete. It is dormant because something a real
  session depends on cannot yet answer for it.
- **Selectable.** The id is in `BASELINE_SELECTABLE_BACKENDS`, or an edition
  called `register_selectable_backend`, so it renders in the dashboard switch
  and survives a config load.

Dormant is a legitimate destination, and shipping there deliberately is cheaper
than a long-lived branch. But it must be *named* as an exception (Stage 7), or
the narrowing check fails.

## Stage 1 — the vocabulary, in the leaf

Everything a consumer needs to *name* your harness goes in
`src/kiro_crew/agent_sdk/backends.py`, the import-light leaf behind the Agent SDK
boundary. `src/kiro_crew/acp_backends.py` is a compatibility re-export shim; new
code should import the Agent SDK path so the registry keeps one owner:

| Add | Why there |
|---|---|
| `ACP_BACKEND_<NAME>` | The id. Never a bare literal at a call site (H5). |
| membership in `ACP_BACKENDS_KNOWN` | `AcpProvider.__init__` rejects anything outside it (H8), and every capability set is asserted a subset of it. |
| `PROVIDER_LABEL_<NAME>` in `acp/provider_labels.py` (re-exported by `acp/types.py`) | A closed mapping; an absent label means Kiro, so a harness without one persists as a Kiro session and has its transcript pruned for want of a Kiro session file (H11). |
| an entry in `POLICY_ID_BY_BACKEND` | A governance rule is written by a human as an identifier. The mapping is what makes the id nameable in a deny rule **before** anything registers it — so this is required even for a dormant harness. |
| an entry in `_MODEL_REGISTRY_NAMESPACE_BY_BACKEND` (in `agent_sdk/backends_models.py`) | The model-id namespace, which is also the harness's bucket in the cross-session advertised-model cache. An id with no entry falls back to `acp` and joins the kiro family, so its advertised models can replace the list the picker offers for kiro-cli. |

**A fresh id and a fresh namespace.** A new harness takes an id no other
`ACP_BACKEND_*` constant spells, and a namespace no other backend reads; the one
deliberate share is kiro-cli and KAS on `acp`, because they serve one model
vocabulary. A second implementation that reaches the same provider — a direct
adapter beside a harness, say — is a new harness and takes its own id. A shipped
id is never re-pointed at a different implementation: saved `agent.acp_backend`
values and governance rules already name it, so re-pointing it silently runs
something else under an existing config and changes what an existing deny rule
denies. Python gives no error for either collapse — two constants with one value
become one set member and one dict key — so `test/test_backend_id_uniqueness.py`
fails CI on a duplicated id, an unmapped known id, or a shared namespace outside
the kiro family.

`acp/types.py` and the top-level shim re-export the vocabulary, so existing callers
keep their import sites. Do not define the constants there: both are compatibility
surfaces, while `agent_sdk/backends.py` and the `backends_*` owners it re-exports
from are the capability owner enforced by the SDK boundary gate.

## Stage 2 — an explicit decision for every capability set

Every manually-authored capability set needs a decision. **"Inherited the default" is not a decision** — a
capability is granted by opt-in membership, never by negation (H6), so a set you
do not think about is a set you have silently opted out of. That is usually
right, and it must still be deliberate, because the review lane and the tests
both read the membership as a claim. The authoritative inventory and disposition
for every `ACP_BACKENDS_*` set is the module-level table in
`agent_sdk/backends.py`, and each set is defined in the owner its question names
([harness-parity](harness-parity.md), "Where the vocabulary is defined"); keep this
onboarding table synchronized with them.
`ACP_BACKENDS_SELF_SERVED_ACP` is derived from `ACP_BACKEND_LAUNCH`, so its
Stage 3 row is the decision rather than a second membership edit.
`ACP_BACKENDS_KNOWN` is not one of the capability decisions: it
is the membership floor, not a capability. Neither is
`backends_retired_by_host_logout()`: whether a host logout may retire your running
child is a fact about how you sign in, so it is declared in Stage 5 and projected
from there rather than decided here. It is deliberately not an `ACP_BACKENDS_*` set
— that naming is vocabulary this module owns, and a derived answer is not
vocabulary.

| Set | Grants |
|---|---|
| `ACP_BACKENDS_SESSION_SHARING` | One process may serve several sessions. Wrong membership hands a second session to a process that cannot hold it. |
| `ACP_BACKENDS_MODEL_PER_SESSION` | The model request names the session it is for, so each session of one process can run its own model (`SessionCapabilities.takes_model_per_session`). A member's model-pinned sub-agent takes a session on its parent's process; a non-member's takes a process of its own. Wrong membership leaves a shared sub-agent on its parent's process without the model it was started on. |
| `ACP_BACKENDS_SERIAL_SESSION_STARTS` | Diagnostic only: the harness starts sessions one at a time, so a slow start is attributed as "queued behind" an earlier one rather than as a stall. Membership is measured, and only kiro-cli is a member. It changes no scheduling. |
| `ACP_BACKENDS_INDEPENDENT_SETUP` | First-run setup may finish without Kiro CLI: the setup picker offers "Use other coding agents", the dashboard bypass applies, and a durable marker records the choice. A new adapter opts in only after its install and its sandbox path are verified. KAS is excluded. |
| `ACP_BACKENDS_STEER` | The `_session/steer` extension. A steer sent to a non-implementer answers `-32601`. Also the deny-notice gate (`supports_refusal_steer`). |
| `ACP_BACKENDS_STEERING_REQUEST` | A user's mid-turn steer sent as a request whose answer is awaited, where an accepted steer can still be dropped with its turn (`steer_needs_loss_recovery`). The `_session/steering` request (codex-acp, claude-agent-acp), whose `injected` / `startedNewTurn` / `failed` / `promptRequired` answer is the delivery evidence, spoken by `AcpSessionHandle` for a shared-runtime host and by `AcpClient` for a per-session one, which also needs the handshake's `_meta.steering.supported` and claude-agent-acp at or above `CLAUDE_ACP_STEERING_MIN_VERSION`; goose's `_goose/unstable/session/steer` (`{runId, messageId}`, then a `user_message_chunk` echo marked `_meta.goose.steer`), spoken by `AcpClient` through `_CLIENT_STEERING_REQUEST_METHODS`; and pi, which takes no request: `AcpClient` writes a sealed steer file Crew's gate extension hands to pi's steering queue, echoed as a pi-acp notify chunk (`acp/pi_steer_turn.py`). Not a deny-notice channel. |
| `ACP_BACKENDS_STEER_CONCURRENT_PROMPT` | A user's mid-turn steer sent as a second `session/prompt` that joins the running loop (opencode); its answer arriving with the turn's own is the delivery evidence. Spoken only by `AcpClient`; not a deny-notice channel, and a member also needs loss recovery. |
| `ACP_BACKENDS_STEER_RETRACT` | `_session/steer/clear` drops the steers the running turn has not read and names exactly those, so a pending steer can be taken back (the dashboard's Unsend, Edit and Queue instead). The clear's answer is no evidence: the drop is the notification that follows it. kiro-cli only, on a live capture; KAS's clear names steers its turn already read. |
| `ACP_BACKENDS_INTERNAL_SANDBOX` | The harness sandboxes itself, so Kiro Crew's own wrapper stands down. Security-relevant: wrong membership hands isolation to a layer that never starts (H7). |
| `ACP_BACKENDS_POD_HOME_REMAP` | A pod-spawned child may have `$HOME` relocated onto the pod tree so home-derived OAuth artifacts remain pod-scoped. Keep this separate from internal-sandbox membership because the two claims have different security effects. |
| `ACP_BACKENDS_ACP_RUNTIME` | Driven through `AcpRuntime` — one process demultiplexing N sessions — rather than its own per-session `AcpClient` spawn branch. Every reader takes the frozenset itself: `AcpProvider.is_acp_runtime_backend` for the FOREGROUND start path, and `session._bg_runtime_backends`, which intersects it with the set below and with selectability. Membership states the TRANSPORT and nothing more — the `cli.json` effort and Tool Search overlay is gated on its readers' own sets (`ACP_BACKENDS_EFFORT_OVERLAY`, `ACP_BACKENDS_TOOL_SEARCH_OVERLAY`) at every site that writes, reads or clears it, so a member reading no such file never collects one. |
| `ACP_BACKENDS_SESSION_EVICTION` | The teardown verb Crew SENDS this harness evicts the session from the adapter's own session map, freeing what it held. Multiplexing is not that claim: a harness can serve N sessions perfectly and still have no verb that disposes one, and the gap shows only on a process that outlives many sessions, where every non-evicting teardown leaves its session addressable with its context resident. Every path that creates and destroys sessions on a shared process reads this set — `session._bg_runtime_backends` (title generation, suggestions, folders and nav each take their own ephemeral `sessionId`, many per conversation, at a rate the operator never controls), `AcpSessionProvider.new_conversation` (warm pooled reuse) and the runtime's entitlement probe — so a harness that has not declared eviction reaches none of them and leaks on none of them. Declare it from the verb Crew SENDS, measured, rather than from what the adapter advertises, and mind the delivery: codex-acp advertises `session/close` and `session/delete`, and for as long as Crew sent it `session/cancel` the same sessionId kept serving a prompt whose `cachedReadTokens` showed the context survived, so codex was out. Crew now sends `session/close` as a request, after which the sessionId stops answering (measured live against codex-acp 1.11.0; the same verb as a notification is ignored and evicts nothing), so codex is in. A gated live test re-runs that measurement on every install with the adapter, which is what lets the membership stand on a fact rather than a memory. |
| `ACP_BACKENDS_CLIENT_NEW_CONVERSATION` | A harness on its own `AcpClient` starts a fresh conversation on its live process: `AcpClient.new_conversation` opens and sets up a new session as a cold start does and ends the old one with the harness's teardown verb (`session/close` on claude, `_kiro.dev/session/terminate` on kiro), so a reused workflow worker, a consolidation pass or a knowledge pool worker skips the spawn and `initialize`, and the shared background session starts a new conversation every few prompts. A non-member is reset by kill and respawn, which gives the same empty conversation; its background session keeps one conversation until it is recycled. Declare it from a live capture showing two sessions on one process and the ended id no longer answering, and bring your harness's own session-setup steps into the method (`ClaudeAcpClient` runs claude's; the base client runs the cold start's without `initialize`); a wrong membership leaves an old session resident or a new one set up without your harness's posture. |
| `ACP_BACKENDS_SUBAGENT_CONTINUATION` | A finished subagent run was shown to go on with its context after `spawn_continue`: a driven restore of a finished session. It is the set behind the card's "A subagent chat can be picked up later" line. Every member must also be one whose restore Crew sends (the kiro family or `ACP_BACKENDS_HARNESS_OWNED_SESSIONS`); a harness Crew sends the restore to without a driven capture is declared not measured on the card instead. |
| `ACP_BACKENDS_HARNESS_OWNED_SESSIONS` | The harness owns persisted session records and can restore from a `sessionId` without a Crew-side transcript or `_kiro.dev/session_file`. |
| `ACP_BACKENDS_LOAD_WITHOUT_MODES` | A successful restore response may omit `modes`; membership prevents that valid load from being mistaken for a failed restore and replaced by a fresh session. |
| `ACP_BACKENDS_RESUME_WITHOUT_LOAD` | The harness restores with standard ACP `session/resume` and advertises `sessionCapabilities.resume`, rather than using `session/load`. Membership selects both the capability key and verb. |
| `ACP_BACKENDS_CWD_BOUND_SESSIONS` | The harness serves a saved session only in the directory it was created in, so a restore naming another `cwd` splits the session (opencode 1.x drops approval replies and mounts the load's MCP servers on the wrong instance). For a member, a chat whose folder changed since its session was saved starts a fresh session in the new folder and replays the conversation as text instead of loading. |
| `ACP_BACKENDS_RELOAD_DISPOSED_SESSION` | The harness can dispose one session's backend inside a live process and then answer every prompt on that id with one error. Membership needs a capture of that error and of a `session/load` in a second process; `acp/disposed_session.py` lists the exact texts. |
| `ACP_BACKENDS_FORK_AT_MESSAGE` | The harness's `session/fork` copies a stored session only up to a given assistant message, so an edited message's rewind can keep the retained native history. Advertising `sessionCapabilities.fork` is not enough: a fork that ignores the point copies the edited-away suffix too. |
| `ACP_BACKENDS_CREW_NAMES_SESSION` | Crew names each session it creates (`session_names.session_label`), so a harness that titles a new session with a model request of its own spends none, and its sessions can be told apart where the harness lists or addresses them. The name rides `session/new`, and the standard `session/set_title` renames the running session with its chat. Sent only where the handshake advertises `sessionCapabilities.title`; a restored or forked session keeps its title at the start. Join only where a capture shows that a client's name stops the harness's own title request; claude only today ([claude-code-provider](claude-code-provider.md), *The adapter's session title*). |
| `ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION` | Model switching lands as a config option rather than a protocol call. |
| `ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION` | Reasoning-effort push, same channel shape. |
| `ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS` | The ids the harness ADVERTISES are `<model>[<effort>]` pairs its `model` option does not accept whole, so an exhausted spelling ladder falls through to two writes (bare model, then the effort). A non-member's refused bracketed id stays refused: claude's `[1m]` is a context WINDOW that must reach the wire intact, and opencode's `provider/model` ids carry no suffix at all, so neither may inherit a split it never advertised. Membership also lets a bare pin the harness does not advertise resolve to the bare model half of the advertised pair rows. It also gates the "adapter mismatch, not an account restriction" wording in `AcpModelUnavailable`, because "advertised implies entitled" is established only for a harness whose advertised list IS its entitlement. |
| `ACP_BACKENDS_KIRO_SLASH_COMMANDS` | Receives `_kiro.dev/commands/execute`: Crew may send the verb, and nothing wider. kiro-cli only. KAS refuses the verb with -32603 (`test/fixtures/acp_frames/kas/commands-refused-live.jsonl`), so it is out although it is kiro-family. |
| `ACP_BACKENDS_KIRO_FAMILY` | kiro-cli and KAS, the two harnesses Crew spawns through `kiro-cli`. Not a capability: the set the readers that mean "kiro-cli or KAS" stand on (the card's crew-tools and model-switch lines, the effort live path, the gate in front of the `cli.json` overlay writers), so none of them borrows a capability set that holds the same members today. The overlay's effort and Tool Search keys use the narrower sets below. |
| `ACP_BACKENDS_NATIVE_TODOS` | The harness interprets `/todos` as its own task-list prompt command (`SessionCapabilities.supports_native_todos`), so the dashboard forwards it and lists it in `GET /api/slash-commands`. Claude only today. A non-member refuses it, because a kiro-family or unknown harness would receive the text as an ordinary prompt. Separate from `ACP_BACKENDS_KIRO_SLASH_COMMANDS`, which names an RPC rather than this command. |
| `ACP_BACKENDS_PLAN_CHECKLIST` | `AcpClient` reads the ACP `plan` update as the agent's checklist (`EVENT_TODO_UPDATE`, `acp/plan_checklist.py`) for the task progress bar, read-only (`SessionCapabilities.keeps_own_checklist`). The claude launch sets `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` by default; the codex launch sets `tools.update_plan.enabled` in `CODEX_CONFIG` (`CODEX_PLAN_TOOL_CONFIG`), since Codex offers no `update_plan` tool without it. Claude and codex. |
| `ACP_BACKENDS_HARNESS_NOTICES` | `AcpClient` declares `clientCapabilities.session.notices` and reads `notice` and mode-changing `current_mode_update` as notice rows (`acp/harness_notices.py`); a `notice` between prompts starts an agent-started turn. Declaration and reader are one set: a declared client gets no text copy. Claude only; goose and copilot stay out (their `current_mode_update` is a routing tripwire), as do kiro-cli and KAS (their modes are agents). |
| `ACP_BACKENDS_RAW_SDK_TASKS` | The session asks for raw SDK task and retry messages (`_meta.claudeCode.emitRawSDKMessages`), read off `_claude/sdkMessage` (`acp/raw_sdk_tasks.py`): Workflow agents become Subagents cards, a background shell or Monitor task's end a notice row, a turn's first API retry a warning row. X set (`claude/raw-sdk-tasks-live.jsonl`). Claude only. |
| `ACP_BACKENDS_READ_PATH_ARG` | The read tool names its file in `file_path`, so `AcpClient` marks a `read`-kind `tool_call` (`acp/read_path_arg.py`, `AcpEvent.read_path_arg`) and the tool row previews an image. Claude and Antigravity (`view_file`). |
| `ACP_BACKENDS_SUMMARIZED_THINKING` | The claude launch sets `CLAUDE_CODE_THINKING_DISPLAY=summarized` when the spawn environment does not name it and no Claude Code settings file decides thinking, so `agent_thought_chunk` carries text. Off the wire; claude-agent-acp 0.94.0 ignores it. Claude only. |
| `ACP_BACKENDS_NATIVE_CHILD_CANCEL` | A Stop on a running native child's card sends `session/cancel` naming that child (`AcpClient.cancel_native_child`) when its announce granted `capabilities.cancel`, never the parent (H16); the card closes on the reported end. Claude only, for Agent-tool children; a Workflow agent's card closes alone. |
| `ACP_BACKENDS_PERMISSION_REQUESTS_NAME_CHILD` | While a native sub-agent's card is open, a permission request on the session is that sub-agent's, not the parent's (`SessionCapabilities.permission_requests_name_child`), so the dashboard's native-crew auto-approve rung may answer it. kiro-cli and KAS only. A non-member, an unknown backend included, skips the rung and shows the approval card: claude and opencode requests name no child. Not the `..._CHILD_CALLS_MARKED` sets, which mark one request for a deny-rule override. |
| `ACP_BACKENDS_TOOL_TITLE_REFINEMENT` | A `tool_call_update` retitles a call first named generically ("Terminal"); a Crew-spawned subagent's card renames its row (`SessionCapabilities.refines_tool_call_titles`, `subagent_manager/card_tool_titles.py`), and a channel turn's task card is renamed (`messaging/driver.py`, `TOOL_TITLE`), as are the native thread turn's step (`slack/handler_runtime/turn.py`) and the dashboard tab's live view of a channel turn (`messaging/dashboard_live.py`). Claude, and pi from pi-acp 0.0.36 (a `bash` call opens as `bash`; its `pending` update carries the command); kiro-cli titles a failed call with its bare tool name. |
| `ACP_BACKENDS_SETTLED_TOOL_CALL` | A `tool_call` that already carries a terminal status is the call's result as well as its start (`AcpClient._extract_tool_call_update`, and `parse_session_update` for `AcpRuntime`): the call closes, a steer held behind it goes out, and its PostToolUse hooks run. Claude only: claude-agent-acp sends a failed sub-agent launch and an undelivered `SendMessage` as one such frame with no update after it. pi and KAS follow such a frame with a terminal `tool_call_update`, which stays their one result. |
| `ACP_BACKENDS_COMPACTION_SUMMARY` | The compaction card shows the summary on the `completed` compaction event's title (`acp/compaction_summary.py`): the `compaction_update`'s `summary`, else the streamed `compaction_summary_chunk` text, redacted and bounded. Claude only; within `ACP_BACKENDS_INLINE_COMPACTION`. |
| `ACP_BACKENDS_HARNESS_OWNED_SLASH_COMMANDS` | The adapter runs ANY leading-slash `session/prompt` as one of its own commands (`SessionCapabilities.runs_own_slash_commands`), so the dashboard forwards every leading-slash word raw, with no context prefix, except a quick-prompt macro and the commands the dashboard answers itself. Claude only today (`claude/compact-live.jsonl`). A non-member keeps the word as prompt text unless it is one of kiro-cli's command names, because a word forwarded raw loses the turn's context. |
| `ACP_BACKENDS_EFFORT_OVERLAY` | Reads reasoning effort from the workspace `cli.json` overlay at spawn, so Crew writes, reads back and clears it there. The file is shared by every session in the work dir: a harness that takes effort elsewhere must not be started at a level another session left in it. |
| `ACP_BACKENDS_TOOL_SEARCH_OVERLAY` | Reads Tool Search keys from the workspace `cli.json` overlay. A harness that takes those settings elsewhere must not collect a file it never reads. |
| `ACP_BACKENDS_CLIENT_META_SETTINGS` | Takes feature settings from `initialize.clientCapabilities._meta.kiro.settings`; currently this is the KAS Tool Search channel. |
| `ACP_BACKENDS_MARKDOWN_AGENT_SPECS` | The harness loads an agent defined as ONE markdown file (`~/.kiro/agents/<name>.md`, YAML frontmatter + body as prompt), the v3 / Kiro IDE form Crew's roster lists for every backend. Answered through the harness seam `reads_markdown_agent_specs` (`MembershipHarness`). A non-member that fails to activate such an agent has the activation guard explain the markdown file and name the members, instead of the generic "rewrite the JSON spec" advice; it is never refused BEFORE the spawn, so the Kiro path gains no gate (H13). KAS is the only member today: Crew parses the file and hands it over the wire. |
| `ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY` | The host reads agent specs only from the user-level directory, so the broker-overlay lookup must not be scoped to a project checkout that the harness never consults. Callers use `overlay_project_scope()` rather than testing a harness id. |
| `ACP_BACKENDS_SPEC_FILE_GRANTS` | The host takes an agent's `allowedTools` and a server's `autoApprove` from the `~/.kiro/agents` spec file itself, before Crew's gate (kiro-cli). Kiro Crew never rewrites a crew-bound spec it does not own, so a start on a member is refused while that file's grants exceed the ceiling (see governance.md). Every other host gets Crew's projection, which filters both lists (KAS) or forwards neither. A harness that reads the file's grants itself must join. |
| `ACP_BACKENDS_SESSION_MCP_ARRAY` | The harness reads its MCP surface from the `session/new` array rather than from Crew's agent spec. A non-member that is added here gets an empty array and works with every Crew tool silently absent. |
| `ACP_BACKENDS_META_IDENTITY` | Tool-call frames carry a harness-specific `_meta` identity that can classify calls whose ACP `kind` is absent. Membership opts into fail-closed refusal when a frame has neither identity channel. |
| `ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE` | The agent spec's own `mcpServers` reach the session through a channel other than the `session/new` array, so unresolved-`@server` checks count those declarations as mounted. |
| `ACP_BACKENDS_MEMBER_DISPATCH` | Crew's member-dispatch tools are mounted into a channel-member session, with the auto-approve grant that goes with them. A harness with no per-session mount to ride is excluded, which withholds only the extra grant. |
| `ACP_BACKENDS_MEMBER_PANEL` | The member panel is mounted for a member session on this harness. Decided separately from `ACP_BACKENDS_MEMBER_DISPATCH` (harness-parity H6), so mounting the panel never implies the dispatch tools or their grant. |
| `ACP_BACKENDS_MEMBER_TOOL_LIMITS` | Of the member-capability backends, the harness honours a saved spec's per-tool `disabledTools` on an MCP server. A non-member refuses such a spec before spawn. |
| `ACP_BACKENDS_MEMBER_CAPABILITIES` | The harness can load an enrolled member's saved agent spec at spawn, or confirm the projection it consumed (see harness-parity H6 for the fields a projecting harness reports as gaps). This is distinct from session sharing and per-session member dispatch; membership in either does not prove full-spec loading. |
| `ACP_BACKENDS_SIDE_READONLY` | A Side Chat turn may execute read-only tools under `READ_ONLY` because the harness confines the side session (kiro-cli: the derived `<agent>--readonly` spec; claude: a session with only its read built-ins, no MCP server, pinned to `default` mode; strands: no MCP server and only its own proven `read` runs). A harness with an independent pre-approval surface stays out until every tool call either runs natively as a read or is proven to reach this policy. |
| `ACP_BACKENDS_COMPACT` | The manual `/compact` entry points are offered. A non-member refuses the manual command up front rather than stranding the status waiter on a harness that emits no compaction status of its own. |
| `ACP_BACKENDS_INLINE_COMPACTION` | A strict subset: the compaction finishes INSIDE the `session/prompt` turn, so `wait_for_compaction()` answers `completed` from the capability instead of from the queue. A non-member's result arrives separately and must be awaited. Awaiting a member strands for the full timeout; telling a non-member it is done acknowledges a compaction that has not happened. |
| `ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION` | A subset of `ACP_BACKENDS_COMPACT`: an automatic `/compact` that does not help is answered by the failure cooldown and a retry, and the session, its process and its history stay. Two cases: the `/compact` fails, or it completes and frees under 5 points while the reading is 95% or more. Every other member that is not harness-managed is restarted in the first and reset in the second. A `/compact` that outlives Crew's wait is cancelled before the session is kept, so the kept process takes the next prompt; a cancel that does not end the turn within 5 s restarts the session. The direct callers (`messaging.commands.start_compaction`: the channels, the Task Runner, the CLI chat) take the same cancel at their own 120 s wait, and Slack, Discord and Telegram, which discard the native conversation after a failed `/compact`, keep it for a member. Both drop the agent's history, so keeping the session is granted by membership with a reason: strands, whose `/compact` is Crew's gate module asking the session's own model for a summary, and which Crew never restarted at the threshold before it could compact it. |
| `ACP_BACKENDS_HARNESS_MANAGED_COMPACTION` | The harness compacts on its OWN initiative and reports it on its ACP surface, so Crew's context meter falls back below the threshold without Crew acting. This is what makes declining a non-member of `ACP_BACKENDS_COMPACT` honest rather than merely quiet. |
| `ACP_BACKENDS_CONTEXT_RECYCLE` | A full context is answered by recycling the session. The only destructive arm, so it is granted by membership and never by exclusion — a harness in none of the three compaction sets declines and is logged at WARNING, rather than inheriting a behaviour that ends conversations. |
| `ACP_BACKENDS_ADVERTISED_MODEL_SELECTION` | Membership buys two things, and a harness can need only one. First the CAPTURE: the list the harness advertises at `session/new` is written to the cross-session provider-model cache under the harness's own namespace, which is what `GET /api/models` reads back. Second the FOLD: a stored id is rewritten to the served spelling, at spawn and on a warm-pool `set_model`. A harness whose wire ids are already exact gets a no-op fold, so it joins for the capture alone — which is the whole point when its advertised select is the only source of ids it accepts back (codex). claude joins for both. |
| `ACP_BACKENDS_SEED_LOCAL_SETTINGS` | A local settings file is seeded at spawn **and re-seeded on `set_model`**, so a warm-pool claim does not leave a stale model or allowlist behind. A harness with no such file is not a member. |
| `ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD` | The dashboard's MCP sync leaves running sessions alone after a config write, because the harness reconciles the agent file itself. Membership is version-gated per process by `mcp_hot_reload_supported`, not granted by the harness name alone. |
| `ACP_BACKENDS_MCP_WIRE_REINJECT` | The dashboard's MCP sync leaves running sessions alone because Crew re-sends the session's projected agent at its next turn boundary (`session/close` of the resident session, `session/load` of the same id with the new `_meta.kiro.customAgents` batch, `session/set_mode`) and the engine keeps the conversation. KAS only, on a live capture; a member must also take the mark `mark_mcp_config_changed` leaves. Disjoint from the hot-reload set: a file watcher and a re-sent projection are different properties. |
| `ACP_BACKENDS_MCP_RELAUNCH_RELOAD` | The dashboard's MCP sync leaves running sessions alone because Crew relaunches the process with the new launch-time MCP config at the session's next turn boundary and `session/load`s the same id, and the harness keeps the conversation (`acp/relaunch_reload.py`). Strands only, on a live capture of an added and a withdrawn server. Disjoint from the hot-reload and re-inject sets. |
| `ACP_BACKENDS_MCP_SSE_RELAY` | A server on the older `sse` transport starts through Crew's relay as a stdio one, because the harness has no `sse` client: it starts without the server, or refuses the whole `session/new`. Give a new harness an element typed `sse` and read which it does (providers.md, "The MCP relay in a session's array"). |
| `ACP_BACKENDS_MCP_SSE_BY_TYPE` | The harness speaks `sse` and only needs the element's `type` to say so. Disjoint from the relay set. In neither: the harness, or the adapter in front of it, finds the transport itself. |
| `ACP_BACKENDS_MCP_FAILURE_ENDS_START` | One element that fails to connect fails the whole `session/new`, so every third-party server starts through the relay, which answers in its place. Measured with a refused, a crashing, a missing and a silent server. |
| `ACP_BACKENDS_MCP_FAILURE_ENDS_TURN` | The session starts, but one element that does not load ends every turn. A server whose last status check failed starts through the relay. Measured with a server that answers 401 and a process that exits at once. |
| `ACP_BACKENDS_MCP_SILENCE_HOLDS_START` | A server that accepts the connection and never answers holds `session/new`, or the first turn, past Crew's limit. A server whose last status check failed, and a local one with no check yet, start through the relay. |
| `ACP_BACKENDS_STRUCTURED_REFUSAL` | The harness reports a model-side refusal with a **reason** — on the Kiro path a `_kiro.dev/metadata` frame with `stopReason: CONTENT_FILTERED` and a `refusal {category, explanation, recommendedModel}` object — and `acp/_dispatch.parse_refusal` is consulted on that frame. Every harness still lands on the same `RefusalInfo` and the same dashboard card; a non-member's card just has no category line. A harness whose refusal wire carries a reason in a different shape adds a parser and joins here — it must not widen the metadata reader to guess. |
| `ACP_BACKENDS_REPORT_USAGE` | Every turn lands its billing or token counts in `TurnUsage`, so a turn that reports none billed none (agent-host-contract.md §6). Read through `AcpProvider.reports_turn_usage`; memory consolidation takes an empty, unbilled reply as free only on a member. A harness joins once a captured turn, or its driver's tested accounting (KAS's `turn_completion` credits), shows its spend reaching `TurnUsage`; context occupancy alone (`usage_update` `used` / `size`) is not that evidence. |
| `ACP_BACKENDS_BILL_CREDITS` | Every turn lands its billing in `TurnUsage.credits`, so a turn's credit cap can be reached. `crew.max_credits` on `POST /v1/responses` is refused before anything runs on a non-member. A subset of `ACP_BACKENDS_REPORT_USAGE`: a harness joins once a captured turn shows credits, never on token counts or a dollar cost. |
| `ACP_BACKENDS_HOOKS_LIST` | The child's agent may ask its CLIENT for the hooks matching a trigger and to run one, over `_kiro/hooks/list`, `_kiro/hooks/sessionStart` and `_kiro/hooks/executeHook`; membership authorizes the session dispatch loop to answer them from Kiro Crew's own script-hook store. A non-member is answered `-32601` like any other method it does not serve, which is why membership is the gate rather than the method name: the answers carry, and the last one runs, operator-authored hook commands. Membership authorizes the route only: the handshake does not announce the channel, so a member asks nothing yet. |
| `ACP_BACKENDS_HOST_AUTH_CALLBACK` | The child may request a Kiro Crew access token through `_kiro/auth/getAccessToken`; membership authorizes the reader loop to answer from Kiro Crew's credential vault. This is distinct from logout retirement. |
| `ACP_BACKENDS_OPEN_EXTERNAL_URL` | The child's engine sends an MCP OAuth consent URL to its client as a `_kiro/openExternalUrl` request; membership makes the reader loop answer that request and lets a session start a sign-in with `_kiro/mcp/resetServer` (`startOAuth`). A non-member's request falls through to `-32601`, and its sessions start no sign-in. Membership is the gate rather than the handshake: the capability is declared in `KAS_CLIENT_CAPABILITIES`, but the request names neither session nor server, so the runtime attributes it to the one sign-in it started itself. |

Not every per-harness fact is a membership SET. Which `configId` carries the
reasoning effort is a per-harness *spelling* -- `effort` by default,
`reasoning_effort` for codex and deepseek, `thought_level` for pi -- and it is
answered by `effort_config_option_id(backend)` in the vocabulary module, which
reads `EFFORT_CONFIG_OPTION_IDS`: a default of `effort` with a row only for each
exception. A new harness that spells it
differently adds one row there and needs no call-site change, because every
effort site reads the resolver: the dashboard's live change and the startup
application of a persisted slot level, the knowledge pool's apply, both
`get_valid_effort_levels` readers, and the pair split above. Getting this wrong
fails toward silence rather than an error -- an adapter answering "unknown
config option" is indistinguishable from one with no effort selector, so every
one of those callers skips and the session runs an effort the UI does not
report. Only the function is exported; the table behind it is not, because a
caller indexing it takes a `KeyError` for exactly the harnesses the default
exists to serve.

The tuning channels are one set each rather than one "tuning" set, because a
harness can implement one and not another. If your harness needs a tuning
channel none of them describes, add a set — do not widen an existing one.

### And this appears on the card

Every decision in this stage is READ BACK to the operator. Settings > Agent
Harness has a **Default harness** menu, a **Bot harnesses** list and **Set up
harnesses**: a LIST of rows that open and close, built from the same pieces as
first-run setup's "Use other coding agents" picker
(`website/src/components/agentHarness/`: status badge, install block, Check again;
the ids and names come from `harnessList.ts`) — and a DETAIL that opens directly
under the row, and the detail carries that harness's capability card — each line projected from these memberships by
`agent_sdk/backend_cards.py`. So a membership is not only what the code branches
on, it is what an operator comparing two harnesses is shown before they pick one.

Exactly one card is ever on screen, so the capability list is not split behind a
disclosure of its own. The whole card sits in one closed **About \<name\>** fold at
the foot of the detail, whose always-visible summary carries the `N of M features`
count and the safety-note count. Opening a row shows its card and never switches the
backend — the Default harness menu does that — so a harness this machine cannot run
still gets a row and a full card. Under the
old control an unselectable harness had no chip at all, which meant the harnesses
an operator most needed to read about were the ones the page had least room for.

The detail opens with one translated line that names the account the harness uses
(`description` in `AgentBackendTab.tsx`): its own for Kiro Agent, Claude Code and
Codex, a shared one for any other harness that signs in separately. It sits above
the install state and outside the **About** fold, so it is read before the harness is
installed or picked. Once installed, the next line says what to run to sign in, on
the gateway host, and that its owner can open a terminal there in the Terminal panel.
The commands come from the declaration's `sign_in_steps` (`agent_sdk/host_auth.py`), so
a new harness needs no locale edit. A harness that signs in separately reads "\<name\> is
installed.", never "ready to use", because nobody checked that sign-in.

Check again re-probes one row and puts the answer in place. When a finished
Check again leaves that row missing (`installed: 'missing'`), one status line
under the button says so ("Checked: \<name\> is not ready to use on the gateway
host."), in Settings, in the setup gate's picker and Kiro Agent card, and in
the first-run harness step, so a check that changed nothing still shows that
it ran.

A harness this build never offers is not in the default menu.
Kiro CLI gets no row of its own: the Kiro CLI harness is removed, a saved Kiro CLI
pick loads as Kiro Agent, and `GET /api/acp-backends` carries no kiro-cli probe
answer. There is no case where it comes back, whatever kiro-cli or the
policy says; `harnessList.test.ts` pins the cases.

That projection is why this stage costs a new harness nothing beyond the decisions
it already owes. A harness that joins `ACP_BACKENDS_KNOWN` and decides every set
renders a complete card with no edit to any card file, no frontend edit and no
locale edit: labels are written once per CAPABILITY and reused by every harness.
`test_backend_cards.py` holds the server half of that, and
`AgentBackendTab.detailCard.test.tsx`'s "renders a complete detail for a backend the panel has
never heard of" holds the panel half — a projection nothing renders is not a
feature, so both halves are asserted.

Each set reaches one of five buckets, and a new set must be put in one of them or
`test_backend_cards` fails — the same forcing function the disposition table applies
to a set's consumers:

| Bucket | What it means | Where |
|---|---|---|
| user-facing | Switching harness changes what the user can DO, and the absence is a LOSS: a control disappears, a command is refused, tools are missing from a session. | `USER_FACING_LINES`, the CURATED core of seven, rendered available / not available / not measured and the only lines "supports N of M" counts |
| detail | A real capability whose absence is a loss, but not one a user picks a harness by: how a saved spec loads, an agent-side orchestration verb, an agent-file format. | `DETAIL_LINES`, sent as `details`, folded behind a disclosure under the core list and outside its count |
| security | It moves a confinement or credential boundary: which layer confines the agent, whether Crew hands its own credential to the child, how an unclassifiable approval is answered. | `SECURITY_LINES`, stated only when it HOLDS, rendered inside the card's one About fold, directly after the tool-approval line and caveats, and counted in its always-visible summary (`K safety notes`; counted, not marked as a warning, because the server sends no host condition for it) |
| operator | It says where something LIVES: whose disk holds the transcript, which side supplies the model list, which channel carries a command. | `OPERATOR_LINES`, stated only when it HOLDS |
| off-card | The only difference is which code path runs, OR the card cannot honestly project the membership. Two tests: if the membership were wrong, would the user see a missing feature or a BUG? A defect is not a capability. And can this card establish the fact at all? A version-gated membership cannot be marked available by a projection that holds no version. | `OFF_CARD_SETS`, with the reason per set |

### The complete capability list

The card is curated, so it is the wrong place to compare two harnesses across their WHOLE range. For a full-range comparison (every tracked capability, every known harness), read the buckets directly: `USER_FACING_LINES`, `DETAIL_LINES`, `SECURITY_LINES`, `OPERATOR_LINES`, and `OFF_CARD_SETS` in `backend_cards.py`, all keyed on the same `frozenset` constants as the card.


**What makes a line core.** A line is core when all three conditions hold: (1) its absence is a loss, not an alternative — both states are not both correct behaviours; (2) the user asks it when choosing or using the harness, not while configuring a per-session detail; (3) it answers "does Crew work here?" or "can I do X here?" rather than "how does X work here?" A real capability that answers "how" — how a saved spec loads, a verb the agent calls, an agent-file format — is a detail line. The decision record `docs/decisions/2026-10-12-harness-card-has-seven-core-lines.md` names the seven current lines and applies the test to each. The count `test_core_counts_per_harness_are_pinned` pins every harness's count so that any move is a deliberate edit.
Two rules decide the bucket, and both are about what a mark on a card MEANS.

**A membership whose two states are both correct behaviour is a note, never a
line.** Three sets are that kind today. Crew holds the kiro family's transcript and
serves its model ids from its own registry, so a not-available mark on either would
report the default harness as missing something it never needed. And
`ACP_BACKENDS_KIRO_SLASH_COMMANDS` names an RPC rather than the feature: a
non-member is not command-less — opencode and pi both publish their own built-ins as
an `available_commands_update` — so the card states which CHANNEL carries a command
and claims nothing about a harness that carries its own. If your harness has an
equivalent mechanism under another name, say so in the set's comment: that is what
decides whether its line is a loss or a note.

**The card has three levels, and a projection can only derive two of them.** A
`frozenset` carries one bit, so available / not available is the whole of what
membership answers: "does it differently" and "cannot" reach the card as the same
absence. The third level is NOT MEASURED, and it is DECLARED rather than derived —
`DECLARED_UNMEASURED` in `backend_cards.py` names a harness, a line and a reason, for
the cells where Crew has no answer yet instead of a negative one.

Admissibility is narrow and `test_backend_cards` enforces it, because a table that
grew freely would be the per-harness prose the card exists to remove:

- an entry is allowed only where the deciding set's OWN comment says the gap is
  evidence — "unclassified", "no driven capture". The test reads that comment;
- "a decision is missing" does not qualify. A harness left out of member dispatch
  because nobody decided to mount session control into its sessions does not have
  the feature, so the cross is the true mark. Unmeasured is for an unknown ANSWER;
- an entry may not name a MEMBER of the deciding set, so a declaration can soften a
  negative and never overrule a measured capability;
- `available` stays false on the wire for an unmeasured line, so a consumer reading
  that field alone is never handed a promise, and the panel counts the line as
  neither half of "supports N of M".

So: if your set's comment declines a capability for want of a measurement, add the
cell with its reason. If it declines because the harness cannot, leave the cross —
telling those two apart is the entire reason the third level exists.

The one genuinely graded fact is Stage 4's routing, rendered from `Routing`'s own six
mechanisms. It sits first inside the card's About fold with the security notes; the fold's always-visible summary counts the safety lines (on Claude Code, all but its ignored preToolUse hooks, which the fold lists), and an `unverified` mechanism or Claude's own pre-approved tools also set the written warning **Some tools may run without asking**, so a closed fold still says a safety fact is there.

**Some lines are gated on an advertised field, not membership alone.** The runtime refuses claude's steer without `_meta.steering.supported`, KAS's `/compact` without `_kiro/session/compact` in its extension methods, and an effort or model picker with no advertised option. `ADVERTISED_FIELD_BY_LINE` in `backend_cards.py` names those lines and their fields. `test_backend_cards_advertised.py` counts the runtime sites that gate one of them on a deciding `ACP_BACKENDS_*` set, against a shrink-only allowlist: if your harness gates such a line, read the advertised field rather than adding a set test.

## Stage 3 — the spawn path

This is the irreducible new code, and on the harnesses measured so far it is the
largest single piece: each harness measured so far added between +194 and +806
lines of its own launch. It is not reducible by refactoring, because it is the
part that is genuinely different; it now lives in one adapter file per host.

**Ask first whether your harness serves ACP from its own binary.** If it does,
most of this stage is already written. `ACP_BACKEND_LAUNCH` in
`agent_sdk/backends_launch.py` holds one record per such harness — the display label, the
binary, the ACP args, the override variable, the install command, the protocol
version, one prose hint for what an operator might otherwise try to install, and
the folders the harness's own installer puts the binary in when it adds them to
PATH only for new shells (`install_dirs`, searched after PATH), and whether its
release is a native executable that runs without Node (`ships_native`, which
`kirocrew doctor` reads; leave it `False` for a Node CLI or one never measured).
Add a row and the shared paths resolve you from it: one resolver
(`_resolve_self_served_bin`), one cache keyed by backend, the shared launch
resolution (`acp.launch.resolve_self_served_launch`, which answers binary, argv,
spawn label and stderr label), the handshake dialect table, the install probe and
the tool-gate label.

Membership is `ACP_BACKENDS_SELF_SERVED_ACP`, derived from the table's own keys.
There is nothing else to register.

What stays yours in that case is only your ROUTING — a config read-back, an
environment seed, a gate extension — because those are decisions rather than
values. The six harnesses in the table each keep exactly that and nothing more.

A harness that is **not** a member — a Node adapter, two independently-absent
components, an argv that carries an agent spec — writes this stage by hand, and the
list below is the shape. Do not add a row for it: a record whose fields do not
describe the launch is worse than no record, because the shared resolver would spawn
the wrong thing rather than say so.

Where that hand-written code lives follows the transport. A harness driven through
`AcpRuntime` declares its spawn at Seam 1 of its own `acp/harness/<name>.py` —
`CodexHarness.resolve_spawn` is the worked shape — while a per-session harness
declares it in its own `ProcessAdapter`, also in `acp/harness/<name>.py` and
registered in `acp.harness.process_adapter_for` (`PiLaunch.resolve_spawn` is the
worked shape). `AcpClient` keeps that instance for the life of the process
(`_process_adapter`, dropped by `_reset_state`): a routing read-back records what it
found in the adapter's own `read_back` (`HarnessReadBack`), which the client reads
through `_harness_read_back`, and the client asks the adapter for the host's own
`session/new` / `session/load` entries through `session_mcp_servers`, whose default
adds none. Both hand their plan to the one launch tail, `acp.launch.launch`,
so neither writes the session process's sandbox wrap, scratch window or spawn;
an enforced host's routing read-back child is wrapped inside its adapter, with
the session's mask. The
resolver ladder is shared either way:
`CODEX_ACP_BIN`, `CODEX_ACP_NPM_PKG`, `_resolve_codex_acp_bin` and
`codex_acp_not_found_message` sit in `client_spawn_env.py` with callers in the harness and in
the install probe, so one wording answers "the adapter is not installed" wherever
the question is asked.

The ROUTING line above is about the spawn. After the spawn, a per-session harness,
table member or not, splits its code by when it runs. What a routing read-back found
stays in the adapter's `read_back`, as above, and a value the launch hands on to
turn-time code is a field on the session. What the harness does during its session
and its turns goes in an `AcpClient` subclass of its own,
`class <Name>AcpClient(AcpClient, serves=<backend>)` in `acp/client_<name>.py`, whose
bodies live in owner modules such as `acp/client_<name>_session.py` that the class
binds. The class sets the fields that behaviour needs; a field its launch reads or
writes is also declared on a `<Name>ProcessSession` protocol in
`acp/harness/<name>.py`, as `ClaudeProcessSession` and `DeepseekProcessSession` are.
Where a shared client file has to act for the harness, `AcpClient` declares a hook
with the behaviour every other backend keeps, and the subclass fills it
([acp-client.md](acp-client.md), the client-class paragraph).

What a hand-written harness needs, using the Codex adapter as the shape:

- **The adapter, and whether one is needed at all.** `codex-acp` exists because
  the `codex` CLI does not serve ACP — it reads `acp` as a prompt. The adapter is
  the transport, not an optimization. Establish this before anything else; a
  harness that speaks ACP natively skips most of this stage.
- **Binary and package constants** (`CODEX_ACP_BIN`, `CODEX_ACP_NPM_PKG`) and
  the package entry path.
- **A dependency marker.** An adapter whose own dependencies are missing
  dies at ESM import time — *after* the child is spawned, which is the worst
  place to find out. The marker is checked the way Node would import it: in a
  `node_modules` on the walk up from the entry script's real path, so a
  hoisted install and a `file:` / `npm link` install both pass, and a copy
  that cannot import it is skipped with a logged reason.
- **An explicit env override** (`CODEX_ACP_BIN`), spelled the way the adapter's
  own documentation spells it.
- **Resolution order**: project-local `node_modules` first, then global/PATH.
  Share the root discovery (`_vendored_acp_roots`) and the completeness check
  (`_vendored_adapter_entry`, called with your own package entry and marker —
  never a per-harness copy of the walk). Generalizing those helpers is allowed;
  they are harness-neutral and belong to no harness. Adding a branch to the Kiro
  path is not (H13).

Constants an adapter reads *itself* from the ambient environment do not get a
constant here. Naming one implies a forwarding that does not exist — the Codex
seam documents exactly this asymmetry against its Claude counterpart, which *is*
explicitly forwarded.

**If the harness has no permission setting to read back** — it runs every tool
call unasked and only an extension inside it can raise the dialog the adapter
forwards — the routing is `VERIFIED_GATE_EXTENSION`, and the spawn path carries a
fixed sequence that the next such harness repeats verbatim rather than rediscovers
(the Pi worked example is the first instance; `acp/harness/pi.py` names each step):

1. **Ship the extension as package data** (`agent_sdk/gate_extensions/<harness>/`,
   covered by the existing `setup.cfg` / `MANIFEST.in` globs) and **pin its digest**
   in the host's adapter (`<HARNESS>_GATE_EXTENSION_SHA256`). Hash and seal the **LF form** of
   the bytes (`_pi_gate_extension_bytes`): a Windows checkout rewrites the text file
   CRLF and a raw-bytes digest would refuse every session there. Pin the checkout LF
   in `.gitattributes` as well; the normalization is what keeps the property off a
   repo-config line. Editing the extension is a deliberate two-file edit (bytes and
   pin), and the test that hashes both renderings to the pinned digest is the ratchet.
2. **Seal a copy** into a dedicated owner-only `pi-gate` directory (read-only
   inside every sandbox, per gateway process, rewritten when the bytes differ) and
   **refuse any shared-directory fallback** (`_pi_gate_artifact_dir`): the package path
   is agent-writable on a source install. Exclude the artifact leaf through the
   adapter's per-backend `adapter_hidden_credential_dirs` vocabulary, while the
   credential-bearing `run` directory stays masked from the harness. Teach the
   artifact sweep the family (owner-PID rule, never age).
3. **Load it through a launcher** the adapter is told to run in place of the harness
   (its own override variable, `PI_ACP_PI_COMMAND` for pi-acp), written under
   `mkstemp` and published only after the mode change. Write it as bytes in the
   encoding its shell reads: on Windows the `.cmd` is encoded strictly in the
   system OEM code page, which `cmd.exe` reads it in by default (not UTF-8), and a
   path that page cannot spell refuses the spawn before any launcher file is written.
4. **Read the load back** from the harness's own registry before the first prompt,
   requiring the probe command AND its source path to be the sealed copy, compared as
   the same file (`realpath` + `normcase`), and refuse the session otherwise
   (`gate_extension_issue`).
5. **Bind the dialog to the session** with a per-session nonce in the child's
   environment that the extension echoes in its envelope; the dispatch parser trusts
   an envelope only under that nonce. Forward a shell command and a document body
   WHOLE; bound other values and mark the call untrusted when cut.
6. **Guard the unpinned links in band.** The read-back proves the extension LOADED;
   three links stay the adapter's and the harness's: the adapter honouring its
   command override, the adapter forwarding the dialog per call, and the harness
   honouring the extension's block. A `completed` update for a call the gate never
   asked about, or for one the host DENIED, kills the harness and fails the turn
   (`_tripwire_pi_gate`); the adapter version is named against the one the contract
   was observed on, once per process (`_note_pi_adapter_version`).

## Stage 4 — the handshake, as your own literal

Protocol version and client capabilities stay per-harness literals (H10). Give
your harness its own `PROTOCOL_VERSION_<NAME>` **even when the number is
identical to an existing one.** That is not duplication: it makes a future
divergence a one-line edit here instead of a silent downgrade of whichever
harness happened to move first.

The literal belongs beside the harness that answers with it — `PROTOCOL_VERSION_CODEX`
in `acp/harness/codex.py`, returned from Seam 2 — so one module holds a host's whole
dialect and the shared driver keeps no per-host table to fall out of step with it.

## Stage 5 — the auth declaration

How your harness signs in is one frozen `AgentAuthDeclaration` in
`src/kiro_crew/agent_sdk/host_auth.py`, plus your column in bucket 3 of
[agent-host-contract.md](agent-host-contract.md). **That is the whole auth cost.**
Everything else is a projection of that one literal: the read-gate floor that
fences your credential and re-anchors it under your own override variables
(`security/paths_lists.py`, `security/paths_targets.py`), the sandbox credential mask and the two things it spares —
the single leaf your own child authenticates with, and the Crew runtime leaves any
child must reach, `sandbox.crew_host_runtime_leaves()` (`agent_sdk/tool_gate.py`).
Declare the first; never widen the second. A leaf added to a sandbox disposition
list has to be classified as child-readable or credential-bearing, and a pin fails
until it is — so do not reach for the mask to make your harness start. The
the logout-recycle answer `backends_retired_by_host_logout()`, the `AcpAuthRequired` text
an operator reads when a session cannot start, the `auth` object on
`GET /api/acp-backends` (`dashboard/handlers/acp_backend_status.py`), and the
standing sign-in caveat the backend switch renders from it. You write the
declaration; you edit none of those.

It belongs after the handshake and before the install probe, because it is the
sign-in half of the question Stage 6 answers about files — a harness that is
installed and signed out still dies at `session/new` — and because the floor has
to be fencing your credential before Stage 7 lets an operator choose you.

| Field | What it commits the host to |
|---|---|
| `entitlement_source` | One of `host_identity_store`, `own_credential_file` or `host_vault`. The doctor row and the logout policy branch on it, so a fourth spelling fails a test rather than reading as a harness nobody has an answer for; a harness entitled by the ambient cloud environment adds the fourth when it exists. `host_vault` means Crew holds the key and hands it to your process as an environment variable at spawn — pick it only when the harness genuinely resolves its credential from the inherited environment AND withholds that class of variable from the children it spawns itself, both verified against the harness rather than assumed. |
| `credential_leaves` | The home-relative leaves you STORE, spliced onto the read-gate floor so an agent's file tools can read none of them. Empty when your entitlement is the host store: those locations are the host's, declared in `identity_stores.py`, and re-declaring them would hand a driver a say over the host's own store. |
| `home_override_env_vars` | The variables that relocate your credential `$HOME`. Every declared leaf is re-anchored under each of them, which is what keeps a relocated token fenced. |
| `override_relative_leaves` | Optional. Where each leaf lands under an override, when the override replaces a PREFIX rather than the leaf's parent (OpenCode's `XDG_DATA_HOME` replaces `.local/share`, so its token keeps two segments under the override). Same length as `credential_leaves`, each entry a trailing slice of its own leaf. |
| `adapter_own_leaves` | The leaf your own child must still read. A SUBSET of `credential_leaves`, and enforced as one: a driver may only ask the mask to spare a leaf its own declaration put on the floor, and `__post_init__` raises otherwise. Know what you are declaring: the spared leaf is readable by the harness's shell too (same process tree, and the shell gate matches no paths by design), so this is the operator's token for that vendor exposed to the model — the posture seven enforced harnesses ship today (codex, OpenCode, goose, Pi, Copilot CLI, MiMo Code, Antigravity). **Check first whether you can avoid it.** Declare `()` and `entitlement_source = host_vault` when the harness resolves a credential from its inherited environment and scrubs that class of variable from its own children: Crew then feeds the key from its vault and your credential files stay masked for the whole tree, which is strictly tighter than a carve-out. The DeepSeek Harness is the worked example. Also declare `()` if the harness can authenticate without the file at all (a keyless local model; Linux presents a masked file as empty) and say so in `sign_in_remedy`. |
| `sign_in_remedy` | A finished sentence, server-owned and rendered as sent wherever it appears. Untranslated by default — a translated per-harness string is a per-harness edit to thirteen locale files by construction, and the harness nobody remembers to add is exactly the one that needs the sentence. The dashboard shows a translation only for a message whose exact English its catalog rows hold, one row per sentence group (`website/src/components/agentHarness/serverCopy.ts`: Google Antigravity's remedy and its `install_instructions`); `test/test_harness_server_copy.py` pins that English to the server's, so rewording one fails the test rather than leaving a stale translation. Consumers read it through `host_auth.sign_in_remedy(backend)`, which, for a harness on the host identity store, swaps the bare `kiro-cli login` for the absolute-path command when the spawn runs a copy the shell does not find (the desktop app's bundled one). |
| `signed_out_message` | The sentence shown where the host has EVIDENCE the harness is signed out (an auth-required raise, the host-store doctor row), so unlike `sign_in_remedy` it may assert the state. Required and non-blank. |
| `signed_out_signature` | Optional. A phrase copied from a live capture of the harness's own error text that means it cannot reach a model until signed in or configured. Matched case-insensitively in a JSON-RPC error's `data` and `message`; a match shows `signed_out_message` and skips the startup retry. A blank phrase is refused, since it would match every error. |
| `host_logout_retires_children` | Whether a host logout may retire your already-running children. True only alongside `host_identity_store`; the other pairing is refused, because a logout says nothing about a store you never read. |

The declaration says what you **store**; the host still decides what is **fenced**.
That is why no field names a path to leave open in general, and why a malformed
declaration raises at import rather than reaching a floor that fences less than its
author believed.

`AgentInteractiveLogin` is the optional half, and the absence is the point. A
harness whose sign-in happens outside the product — in the operator's own terminal,
or in the harness's own CLI — simply does not implement it, and a consumer finds
that out with `isinstance` rather than by reading a boolean and then calling a
method that no-ops. No harness implements it today.

**Silence is not available at this stage.** `test_agent_sdk_host_auth.py` fails
when a member of `ACP_BACKENDS_KNOWN` has no declaration, and
`missing_declarations` names the gap. The failure mode that gate closes is a
harness reaching `BASELINE_SELECTABLE_BACKENDS` without touching the credential
floor, and then serving sessions with a live agent-readable token that nothing
fences.

## Stage 6 — the install probe

`agent_sdk/backend_install.py` answers a question selectability does not: *is
this harness installed on this machine, and if not, what installs it?* `_PROBES`
maps each id to a probe returning a `BackendInstallState` that names the missing
component and the command that fixes it. When the missing component is the harness's
ACP adapter and the harness's own CLI resolves, `present_components` names that CLI,
so the install card asks for the adapter by name rather than for the harness.
When the command needs a tool a stock Linux image can lack, the launch record names it
in `linux_install_tool` (goose's installer unpacks a `.tar.bz2`, so `bzip2`). On a Linux
host without it the probe sets `install_tool_missing`, and the card gives the `apt` and
`dnf` commands that install the tool before the harness's own command.
OpenCode's command names its package in `--allow-scripts`: npm 12 blocks a package's
install script otherwise, and OpenCode's puts the program in place.
OpenCode starts on major 1 only, and the probe reads its release from the npm manifest,
never by running it. An npm install of another major is `missing` with `found_version`.
An install with no readable manifest (the opencode.ai/install script's) stays
`installed` with `required_version` `1.x`: the card says that the version can't be read
and which one works, in place of "ready to use", its badge is not green, and the agent
can still be chosen.

**A harness in `ACP_BACKEND_LAUNCH` needs no probe and no row.** `_PROBES` binds
`_probe_self_served` to every member of `ACP_BACKENDS_SELF_SERVED_ACP`, and that
probe reads the component name and the install command out of the record. This is
the whole of Stage 6 for a member: the row you added in Stage 3 is what answers.
The exception is a member with a component the record cannot describe: strands
keeps `_probe_strands`, which wraps the shared probe with its Python environment.

A harness outside the table writes its own `_probe_<name>` and its own `_PROBES`
row, because its install shape is a decision — the two Node adapters and Pi each
have two components, and which half is absent changes the remedy.

**This stage is the gate between dormant and selectable**, and it is the one
that is easy to skip because nothing fails without it. Nothing fails; the
operator does. A build that offers a switch with no probe behind it cannot tell
anyone what was missing when the session failed to start — the switch renders,
the session dies, and the dashboard has nothing to say.

## Stage 7 — selectability, or a named exception

With Stages 1–6 done, add the id to `BASELINE_SELECTABLE_BACKENDS`.

If it is not done — most often Stage 6 — then the id is in
`ACP_BACKENDS_KNOWN` but not in the baseline, which is a NARROWING. Name it in
`NOT_SHIPPED_SELECTABLE` in
`test_agent_backend_editable.py::test_baseline_ships_every_known_backend`, with
the reason. An explicit allowlist rather than a relaxed assertion is the point:
a plain `baseline != known` still fails, so an id may sit outside the baseline
only by being named.

**Selectability additionally requires a decided MCP projection.** A harness an
operator can choose is a harness whose sessions have — or provably do not have —
Kiro Crew's own tools, and that answer is a declared kind in
`src/kiro_crew/providers/mirrors/registry.py` (`PROJECTIONS`): `native`, `mirror`,
`external`, `broker-only` or `no-channel`. Work the checklist in
[`providers/mirrors/README.md`](../../../src/kiro_crew/providers/mirrors/README.md)
("Adding a backend: checklist") as part of this stage, not after it. The kind is
not a formality and the failure it closes is specific: a session comes up holding
`tools: ["@kirocrew-core", ...]` with nothing defining `kirocrew-core`, so every
Crew tool is absent while the harness works and nothing anywhere is red. That
shipped on four harnesses in a row, because a projection nobody had written was
spelled the same way as a projection nobody needed.

**And this appears on the card too.** The declared kind, the per-tool deny reach and
every concern the mirror rules `withheld` or `no-channel` are read back to the
operator — in full in the Settings › Agent Harness detail (`/settings/agent`), and in `kirocrew doctor` as the
ability row of the harness IN USE plus one sentence naming every harness where a
tool-off can withhold Crew's own control plane — projected by
`agent_sdk/backend_mcp_ability.py` from the declaration alone. Same property as Stage 2's capability card: a harness with a
`PROJECTIONS` entry renders a complete section with no card edit, no frontend edit
and no locale edit, and a harness without one renders nothing rather than something
wrong. The card is advisory and DECLARES: a harness whose transport has no per-call
deny identity says so there rather than being asked to enforce one.

`no-channel` is a legitimate answer here, on the same terms as dormancy: it must be
NAMED. A selectable `no-channel` harness has to name the channel that would have to
exist and its tracking pointer in the declaration, and be named in this document —
`test_provider_mirrors.py` checks both halves, so a gap recorded in only one of them
fails. The reader of this file is the human who writes the code; the declaration is
what the code reads; neither substitutes for the other.

Selectability has exactly one gate, `resolve_selected_backend`, and it logs
(H4). Do not add a static `enum` to `AgentConfig.acp_backend`: a literal frozen
at import cannot see a boot-time registration, and `validate_config_data`
*deletes* an out-of-enum value before the loader ever sees it — which strips a
registered harness from `config.json` with no degrade log at all.

## Stage 8 — what a live harness additionally touches

Stages 1–7 keep a harness inside `acp/`, `providers/`, and `acp_backends.py`. A
harness an operator can actually select spills further. Measured across the two
in-flight live-harness branches, roughly ten files outside those trees:

`dashboard/handlers/agents.py` (the largest, +213 on one branch),
`mcp_gateway/session_servers.py` (+112), `dashboard/kiro_readiness.py`,
`dashboard/handlers/kiro_prerequisite.py`, `dashboard/handlers/sessions.py`,
`agent.py`, `config/loader.py`, `providers/base.py`, `session.py`,
`subagent.py`, `cli_doctor.py`.

Two rules govern that spill. A capability the session layer reads off a provider
is declared on `LLMProvider` with a safe default, so an adapter never forces a
`hasattr` probe onto the Kiro path (H14) — the cost of obeying this is small,
around +11 lines in `providers/base.py` on the branch that needed it. And the
`ProviderRegistry` seam takes the addition without a `CONTRACT_VERSION` bump
(H13); if the Kiro construction path gains a conditional, a required argument,
or a new failure mode in service of your adapter, the design is wrong, not the
invariant.

## Gates and tests

Beyond the ordinary suite:

- **`scripts/check_harness_parity.py`** enforces Group B on the lines your diff
  *adds*, not the whole tree. Six rules, self-tested.
- **`scripts/check_agent_sdk_boundary.py`** is shrink-only. A new import of
  `kiro_crew.acp` or `kiro_crew.providers` from a consumer fails even though the
  existing baseline (`.github/agent-sdk-boundary-baseline.txt`) grandfathers a
  list of them. This is why Stage 1 puts the vocabulary in a
  leaf: a consumer naming your constant must not have to cross the boundary to
  do it.
- **`test_harness_parity.py`** pins the structural invariants (Groups A and C),
  so they fail in the ordinary test job rather than a separate gate.
- **Group D is review-only.** `AUTOSDE.yaml`'s `harness-parity` rule carries
  H13 and H14 to every AI review lane, because the absence of a mechanism is not
  something a source scan can see.
- **`./scripts/docs-lint.sh`** requires every doc to be reachable from its
  directory index, and checks that line citations still point at what they
  claim.
- **`test_acp_launch_goldens.py`** compares what every known harness is LAUNCHED
  as — the argv handed to the process factory, the label the spawn is logged under,
  the label stderr is drained under, and the environment variables the spawn adds —
  against `test/fixtures/acp_launch_goldens.json`. A new id fails it until the
  fixture carries a row for it, which is deliberate: the fixture is what says a
  change to a shared path left every other harness alone.

  The test is read-only. Regenerate with `python3 scripts/update_acp_launch_goldens.py`
  and **commit the rewritten fixture in the same commit as the change**, because the
  fixture diff is what shows a reviewer which harness moved. Never regenerate one to
  turn a red green without saying in the review why the launch moved, and never to
  clear a kiro-cli row — that row is what harness-parity H13 protects.

Never relax a check to make a red invariant green. If a harness genuinely cannot
be adapted within these invariants, the correct outcome is that it does not land
yet — say so in the PR instead of widening a seam.

## Worked example: the Codex seam

The Codex onboarding ran every stage; it is selectable:

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_CODEX`, in `ACP_BACKENDS_KNOWN`, `PROVIDER_LABEL_CODEX`, policy name mapped. |
| 2 capability sets | Decided for every set: in the transport set `ACP_BACKENDS_ACP_RUNTIME`, in `ACP_BACKENDS_SESSION_SHARING` (a codex thread survives close and a restore of its id brings it back), in `ACP_BACKENDS_SESSION_EVICTION` because the teardown Crew sends it is the standard `session/close`, which evicts (it was out while that verb was `session/cancel`, which does not), in the session MCP array, the advertised-model capture and the model and effort channels, out of every kiro-family set. All three channel sets were *created* by this work, which is why the tuning channels are three sets rather than one. |
| 3 spawn path | Done — adapter, npm package, dep marker, env override, project-local resolution, and the spawn itself at Seam 1 of `acp/harness/codex.py` over the resolver `client_spawn_env.py` shares. |
| 4 handshake | Done — `PROTOCOL_VERSION_CODEX`, its own literal at the same number as Claude's. |
| 5 auth declaration | Done — `own_credential_file`, `~/.codex/auth.json` on the floor with `CODEX_HOME` re-anchored, that same leaf spared for its own child, `.aws/config` re-exposed read-only, not retired by a host logout, and a two-branch remedy every consumer renders verbatim. |
| 6 install probe | Done — `_probe_codex` names `codex-acp` and the command that installs it at the tested major (`CODEX_ACP_TESTED_INSTALL`, the command the tested-range notice and the not-found message name). One component, not two: the adapter ships its own Codex binary, and the host's `codex` is handed to it as `CODEX_PATH` at spawn only when it is at least that bundled version, so a host without one is not a half-install. With the adapter absent the probe also asks `host_codex_resolves()` (the spawn's own lookup, `_find_host_codex()`, so a Windows batch file the spawn withholds still counts), only to name `codex` in `present_components`; the verdict stays the adapter's, and nothing says which Codex a session runs. Credentials are deliberately NOT probed: a `missing` verdict disables the switch, and the checkable paths are not the only ones that authenticate a Codex. The sign-in answer is the Stage 5 declaration instead, and every consumer renders its remedy rather than carrying a string of its own. |
| 7 selectability | Selectable. `NOT_SHIPPED_SELECTABLE` is empty again, which is the healthy state. |
| routing | Done — `SESSION_CONFIG`, verified and applied as `mode=read-only` after session/new and before the first prompt, refusing otherwise. |
| residual | ACP v1 cannot require a prompt for a passive READ, so the sensitive-path block does not see this harness's reads. Mitigated at the OS boundary instead: its child cannot read the credential homes the standard tier leaves open. |
| 8 live spill | Not reached. |

The lesson worth carrying: every stage is a named, checkable state, so a harness
that stops short stops at a named stage, and closing the gap is that one stage
rather than a re-litigation. That is the shape to aim for — not "complete or
nothing", but "incomplete at a named stage".

## Worked example: the OpenCode harness

The first onboarding run with every gate in this document already in place, and
the one to read for what the stages cost when nothing can be skipped:

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_OPENCODE`, in `ACP_BACKENDS_KNOWN`, `PROVIDER_LABEL_OPENCODE`, policy name mapped, its own model-registry namespace. |
| 2 capability sets | Decided for every set, and each decision cites what the harness advertised rather than what it resembles: in the model channel and the advertised-model capture, in the effort channel under the default `effort` id (`opencode acp` builds that select per model from the model's own variants, `test/fixtures/acp_frames/opencode/effort-live.jsonl`), in `ACP_BACKENDS_COMPACT` and `ACP_BACKENDS_INLINE_COMPACTION`, out of `ACP_BACKENDS_STEER` (its mid-turn steer is a concurrent prompt, `ACP_BACKENDS_STEER_CONCURRENT_PROMPT`) and harness-managed compaction (its `sessionCapabilities` are close/fork/list/resume), and — the one decision this run got WRONG — out of the session MCP array, on the grounds that it advertises `http` and `sse` MCP transports and no stdio. That is the failure mode Stage 2's own instruction is meant to prevent, arriving through a door the instruction leaves open: the decision DID cite what the harness advertised rather than what it resembles, and it was still wrong, because ACP's `McpCapabilities` has exactly two boolean fields (`http`, `sse`) and no `stdio` field for any conforming agent to set. Citing an advertisement is not enough; the schema that would carry the claim has to be read too, or an absence that cannot exist is mistaken for a refusal. Corrected by measurement against `opencode acp` 1.18.30 — the element Crew already emits is accepted, the child is spawned, its tools are listed and the element's `env` reaches it — so the harness is IN the set, with a mirror at `providers/mirrors/opencode.py` and a ratchet at `test/test_opencode_session_mcp.py`. The cost of the error was one selectable harness serving every session with none of Crew's own tools, and nothing red. |
| 3 spawn path | Done — one binary, `opencode acp`, resolved override → mise → PATH → its installer's folder `~/.opencode/bin`, so Check again finds an install made while the gateway runs. No adapter package and no Node floor, so the ladder is the plain-binary one rather than the entry-script one. |
| 4 handshake | Done — `PROTOCOL_VERSION_OPENCODE`, its own literal, integer `1`, captured off its own wire. |
| 5 auth declaration | Done — `own_credential_file`, `~/.local/share/opencode/auth.json` on the floor with `XDG_DATA_HOME` re-anchored, that leaf spared for its own child, not retired by a host logout, and a remedy that names an action without asserting a state (a locally served model needs no sign-in at all). `signed_out_signature` is `Incorrect API key provided`, the provider's own 401 text relayed in a `session/prompt` error. A host with no provider gives no error: opencode starts on its own hosted `opencode/` models, so a session whose current and advertised models are all `opencode/` and whose config names no model is refused before the first prompt (`AcpNoModelProvider`, `acp/no_model_provider.py`). |
| 6 install probe | Done — no probe of its own. This harness is a member of `ACP_BACKEND_LAUNCH`, so `_PROBES` binds `_probe_self_served` to it and the component name and install command come from its record. One component, and here that is not a simplification: the thing that would be missing is the thing that serves ACP. `restart_required` is read from the spawn path's own cache (`self_served_cached_negative()`): the binary resolves now, but this process already cached its absence, so a session started right now still fails until the gateway restarts. |
| 7 selectability | Selectable. `NOT_SHIPPED_SELECTABLE` stays empty. |
| routing | Done, by a NEW mechanism — `VERIFIED_SEEDED_SETTINGS`. The setting travels as inline config in the child's environment, which resolves above the project's own config file, and the harness's own resolved configuration is read back before the first prompt; the session is refused when the required value is not in force. |
| residual | The read-back establishes the PRECONDITION, not that the harness honours it per tool call — no client-side read can prove that. And ACP v1 still cannot require a prompt for a passive READ, so the OS-boundary credential mask is the compensating control, as it is for Codex. |
| 8 live spill | Reached — a live turn, and a frame corpus that is live for all seven required classes, `session/request_permission` included: with `permission: ask` in force the harness asked before running `bash`, which is the observation the whole enforcement claim needed. |

Two things this run produced that the checklist did not ask for, and both belong
in the reading of it. The routing mechanism is one: Stage 2's instruction is to
decide every set, and the honest decision here was that neither existing routing
member described this harness — `SEEDED_SETTINGS` is declared-but-unenforced for
want of a read-back, and this harness has one. Adding a member to the vocabulary is
a heavier edit than joining a set, and it is the right one when the alternative is
a guarantee nobody performs.

## Worked example: MiMo Code, a fork of a harness already onboarded

The run to read when the new harness is a fork of one this repository already
drives. MiMo Code forks OpenCode's ACP server, and the temptation is to point
`OPENCODE_BIN` at `mimo`. That is Stage 1's "a shipped id is never re-pointed" in
practice, and measured it also fails on its own terms: the fork reads
`MIMOCODE_CONFIG_CONTENT`, not `OPENCODE_CONFIG_CONTENT`, so the seed never arrives
and the read-back finds no `permission` at all.

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_MIMOCODE`, its own label, policy name and `mimocode` model namespace. |
| 2 capability sets | Decided per set on 0.1.15 captures, not inherited from the parent. In: model channel and advertised-model capture, session MCP array (a stdio round trip), harness-owned sessions (a second process loaded the first one's id; the result carries `modes`, so out of load-without-modes), local `/clear`, member dispatch and panel, and both compaction sets, inline. The compaction capture needs turns of real size: with one-word turns `scripts/capture_acp_compaction.py` answered NOT_COMPACTED, the summary outgrowing the history. Out: effort (variants are `model` rows), concurrent-prompt steer (a second `session/prompt` during a bash call ended at once with no usage, unread by the running turn), Crew-fired spec hooks and the zero-tool ban, both because `memory`, `history` and `task` never ask (`ACP_BACKENDS_UNASKED_NATIVE_TOOLS`). New: `ACP_BACKENDS_MODEL_SELECT_UNCHECKED`, since its `model` option takes any string and then fails every prompt silently. |
| 3 spawn path | Done — `ACP_BACKEND_LAUNCH` row (`mimo acp`, `MIMO_BIN`), and its own launch, `MimoCodeLaunch` in `acp/harness/mimocode.py`. It imports nothing from `acp/harness/opencode.py`. The read-back judges the resolved config with MiMo Code's own permission service, transcribed from 0.1.15 rather than from the parent: its ruleset, its `disabled()` (a tool by its own name or its `edit`/`read` group, last rule wins) and its agent merge. Measured: an agent setting only a model prints `permission: {}` and inherits the seed, and a `{"*": "deny"}` map under an action-only key (`doom_loop`) invalidates the whole document, so each switched-off tool is a bare `"deny"`. 0.1.15 prints the document unmasked, so stdout is never logged. The mirror is its own (`providers/mirrors/mimocode.py`), keyed by name as the fork's ACP layer is, withholding only fused ids that collide with its groups (`apply_patch`, `view_image`). |
| 4 handshake | Done — `PROTOCOL_VERSION_MIMOCODE`, integer `1`. `agentInfo.name` still reads `OpenCode`, so identity comes from the backend id only. |
| 5 auth declaration | Done — `own_credential_file`, `~/.local/share/mimocode/auth.json` re-anchored under `XDG_DATA_HOME`. Its second override, `MIMOCODE_HOME`, moves the file to a spelling one override suffix cannot also name, so the launch refuses a session whose environment sets it rather than leaving the token unfenced. The token leaf is also on the crew bundle builder's standalone fence. |
| 6 install probe | Done — none of its own, from the launch row; the install command pins `@mimo-ai/cli@0.1`. |
| 7 selectability | Selectable, and in `ACP_BACKENDS_INDEPENDENT_SETUP`: nothing on its path runs kiro-cli, so first-run setup may finish on it alone. |
| parent's other surfaces | Each place the OpenCode onboarding reached outside its own modules was checked for the fork: `agent.env` refuses the whole `MIMOCODE_*` namespace, the fork's argument spellings reach the edit gate through `HARNESS_PARAM_ALIASES` on its permission events only (without `notebook_path` as `file_path` every `notebook_edit` was refused, captured live), and the directive recogniser meets its `<server>_<tool>` titles (`acp-client.md`, MiMo Code section). |
| routing | `VERIFIED_SEEDED_SETTINGS`, plus three things the read-back cannot see, each closed at the launch: two env switches that auto-approve deletes without changing the printed `permission` (stripped, with `MIMOCODE_PERMISSION`), and the loopback listener's unauthenticated `POST /permission/skip-all` (captured live), so the tripwire is armed and `always` is sent as `once`. Its `POST /permission/auto-approve-delete`, driven live, only drops the harness's second confirmation: an `rm` still asked once, as `bash`. |
| fork-only tools | The fork's toolset is not the parent's, so it was read off its own registry and `mimo debug agent build`, not inherited. Its subagent tool is `actor`, so the `use_subagent` row names `actor`; its `task` is a work-item tracker that never asks (the parent's subagent `task` row would have named a tool no call reaches). Captured live (`actor-subagent-live.jsonl`): a foreground `actor` asks as `actor`, and its subagent, sharing the session, asks for its bash call on the same ACP session. A BACKGROUND subagent never asks: it inherits the parent's grants (`decideAskRouting`), Crew never answers `always`, so its bash and read calls failed closed (captured, not committed). Its unasked tools are closed where it has a switch: `cron` (on by default in 0.1.15) is pinned off, the switches adding `workflow`, `session` or `exec` are stripped, and `MIMOCODE_CODEX_MODE=false` keeps every model off the GPT toolset, where each tool runs inside `exec` and asks under an id no `tool_call` frame names; each switch's source line is beside it in `_MIMOCODE_STRIPPED_ENV` and `_MIMOCODE_PINNED_ENV`. The codex pin also keeps `apply_patch` and `view_image` out. Because `memory`, `history` and `task` stay, the backend is in `ACP_BACKENDS_UNASKED_NATIVE_TOOLS` and out of `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN`, where it was first placed on the parent's ground. |
| tripwire | Armed after the read-back. It trips on any call that completes with no ask, except what the fork runs unasked by design, read off its registry: the `HARNESS_UNASKED_TOOL_IDS` row (`plan_exit` and `question` ask through the question service; `skill_search` asks only to load a skill; `actor` passes only when `mimocode_actor_asks_nothing` finds no launch), and no file write: its edit tools skip the ask under its memory tree (`askEditUnlessMemory`), past every governance rule, so the seed sets `memory.disable_write` and the read-back refuses a session where it is not `true`. With `permission: "ask"` merged last into every built-in agent's ruleset, every other tool, MCP tools included, asks first. It also trips on a call that completes while Crew's answer is outstanding (the listener's `POST /permission/:id/reply`); Crew's own answer leaves that set before it is written. A `session/load` replay is read during the handshake and never reaches it. The same rules catch an approval the harness stored per project (its `permission` table, invisible to the read-back). |
| residual | Accepted, bounded. Any process on the host that can reach the listener's port can call its two unauthenticated routes. `memory`, `history` and `task` never ask and have no switch, so the knowledge pool never routes a zero-tool call here. The tripwire acts AFTER the first unasked call has run. An unasked `actor` launch stops the harness, including one it dispatches itself (a `subtask` command such as `/review`); a foreground `run` completes after its subagent, whose calls ask; a background subagent's frames are read at the next turn. Tool names are cleared at each turn start, so a background call named in an earlier turn completes unnamed and trips, as does a user's own plugin tool that never asks. Closing the listener itself needs a change upstream. MCP calls follow the opencode precedent, named only by their fused `<server>_<tool>` title, so governance's `mcp` scope is not asked; on a host whose ceiling or a profile constrains `mcp`, a session that mounts a server is refused at launch or stopped mid-session instead (`acp-client.md`, MiMo Code section). |
| 8 live spill | Reached — seven live captures, all seven classes. Five serve the model through a loopback LiteLLM proxy, because the harness's own Bedrock provider returns an empty turn for every model on 0.1.15; `notebook-edit-live.jsonl` and `actor-subagent-live.jsonl` were taken on its own xiaomi provider through Crew's `AcpClient`. |

What the fork changed is the lesson. The permission model is not a value the
parent reads from one place: the fork rewrote `disabled()` and its shell asks, and
its schema refuses a `{"*": "deny"}` map under five action-only keys, so its launch,
mirror and shell reorder model the fork's 0.1.15 source. The parent's onboarding
history is the checklist for the rest: every place it reached outside its own
modules needed the fork's spelling too (the `apply_patch` argument differed by name
alone). The control surfaces the parent does not expose (the loopback routes, the
memory tree) came from reading the fork's server code, not its ACP code, which a fork
is least likely to touch.

## Worked example: the DeepSeek Harness

The run to read for what happens when a harness passes every mechanical stage and
first fails the one that matters. It is in `ACP_BACKENDS_KNOWN` and it is
selectable: it failed Stage 7 at first, and became selectable through the gate
plugin (`VERIFIED_GATE_EXTENSION`, row 7 below).

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_DEEPSEEK`, in `ACP_BACKENDS_KNOWN`, `PROVIDER_LABEL_DEEPSEEK`, policy name mapped, its own model-registry namespace. |
| 2 capability sets | Decided for every set. In the model channel, the effort channel and the advertised-model capture; in the session MCP array, which is the first membership won by a PROBE rather than by the advertisement (it advertises `mcpCapabilities: {"http": true}`, and stdio is ACP v1's baseline rather than an omission — a stdio entry naming an unrunnable command comes back as a failed MCP handshake, so the transport mounted). In member dispatch and the member panel, and the only member of `ACP_BACKENDS_CONTEXT_RECYCLE`. Out of steer, both compaction sets and the internal sandbox. |
| 3 spawn path | Done — one binary plus a profile selector, `dsh --profile acp`, resolved override → mise → PATH. The ACP package is a plugin with no executable, so what resolves is the HOST that boots the profile it lives in. |
| 4 handshake | Done — `PROTOCOL_VERSION_DEEPSEEK`, its own literal, integer `1`, captured off its own wire. |
| 5 auth declaration | Done — `host_vault`, the third entitlement source, constructed here. Less auth than any harness so far at the ACP layer: `authMethods: []` and an `authenticate` that returns immediate success, so that layer authenticates nothing and the secret it needs is a PROVIDER key. Two leaves on the floor, the writable credential file and the `.env` fallback under `DSH_HOME`, re-anchored. `adapter_own_leaves` is EMPTY and stays empty across the routing change: this harness resolves a provider key from its inherited environment above both files, so Crew feeds the key from its own vault (`agent.deepseek_env`) and the mask keeps both leaves for the whole process tree. |
| 6 install probe | Done — no probe of its own; `_probe_self_served` reads this harness's record, which names `dsh` and `npm i -g @deepseek-ai/dsh@0.2.2-rc.5`, with `restart_required` from the spawn path's own cache. Naming the HOST binary rather than the ACP package is why the command is data in the record: that package is a plugin with no executable, so advice naming it would not produce a runnable harness. |
| 7 selectability | **Selectable**, through the gate plugin. `NOT_SHIPPED_SELECTABLE` is empty. |
| routing | `VERIFIED_GATE_EXTENSION` with `Readback.LOAD_MARKER`. |
| residual | Two, both named rather than closed. The read-back's witness is Crew's own plugin rather than the harness, because this harness's ACP profile publishes nothing to ask. And the env-fed key is still IN the harness process's environment, so in `danger-full-access` — where the composition mounts no pid-namespace isolation — a shell child could read it out of `/proc`. Escalating to that mode is itself a `session/request_permission` this routing's gate sees, so it is two gated steps rather than the one ungated `open()` a credential carve-out would have left. |
| 8 live spill | Reached twice. The first run reached it for six of the seven required classes; the seventh was captured off the same harness with the gate plugin composed. |

Two things this run produced that the checklist did not ask for.

The first is a protocol divergence that turned out not to be one. This harness
REJECTS `session/load` with `-32601` and serves `session/resume` instead. The
reflex is to read that as a quirk and branch on the harness id; the ACP schema says
otherwise — `session/resume` restores "an existing session without returning
previous messages (unlike `session/load`)" and exists "for agents that can resume
sessions but don't implement full session loading". Both are standard, and their
requests and responses carry the same fields. So the cost was one membership set
keying BOTH varying reads (the capability advertised and the verb sent) plus one
method constant, and the two sets that already described a harness owning its own
sessions were reused unchanged. Read a "divergence" against the specification
before writing a branch: a fourth harness lacking `session/load` pays nothing.

The second is the harder lesson, and it is about what Stage 7 is FOR. Every
mechanical stage passed. What failed is the question underneath the switch: does a
tool call reach Crew's gate? This harness's sandbox decides that itself — an
in-policy action runs silently, an out-of-policy one is DENIED with the denial
inside the tool result and a `status` of `completed` — and
`session/request_permission` carries only a MODEL-INITIATED request to escalate
past the sandbox, refused outright when the model omits its justification.

That shape is dangerous to onboard because it looks routable. The harness has a
real approval policy, Crew can pin it, and a read-back can confirm it in force. A
`VERIFIED_SEEDED_SETTINGS` entry would have gone green through every gate in this
document while gating escalations rather than tool calls. The thing that caught it
was Stage 8: four live captures across both non-permissive postures, none of which
raised a permission request. Do not let a setting's existence stand in for the
observation — a harness with a permission vocabulary is not the same as a harness
that asks, and only the wire can tell you which you have.

The onward consequence was named as a benefit at the time: `UNVERIFIED` kept this
harness outside `ENFORCED_ROUTINGS`, so `adapter_own_leaves` had to be empty, so it
removed nothing from the OS credential deny list for its process tree. Enforcing the
routing turns the mask ON, and the checklist's rule is that an enforced harness must
name its own token store or be masked out of its own auth — which on a harness
shipping `bash` would put a carve-out its shell can `open()` back. **It did not have
to.** The harness's own credential layering resolves a provider key from the
INHERITED PROCESS ENVIRONMENT above both of its files, and its subprocess layer
scrubs every inherited name matching `/KEY|PASSWORD|SECRET|TOKEN/i` before spawning
any child — so Crew feeds the key from its own secret vault
(`agent.deepseek_env` → `acp/harness/deepseek.py`), declares `entitlement_source =
host_vault`, and both leaves stay masked for the whole tree. That is what the third
entitlement source is for, and it is the general lesson: **the rule is "name your
own leaf OR be fed from the vault", and the second branch is the one to check
first.** The alternative reading — that enforcement obliges a carve-out — is the one
that would have shipped the wider posture.

One more rule rides on that branch: **a property of the harness the vault route rests
on is VERIFIED at spawn, not mirrored as a constant.** Crew's copy of the scrub class
(`/KEY|PASSWORD|SECRET|TOKEN/i`) is the validator's first filter for a mapping, but a
harness release that narrows or drops its scrub would forward the key into every
shell with no in-band signal. So the read-back probe sets each configured name to a
canary (never the key — the probe boots a plugin host that needs none), and the gate
plugin spawns one trivial child through the harness's own `ctx.subprocess` service and
records per name whether it reached that child; Crew refuses the session when any did,
when a name was not even set (nothing verified), or when the plugin checked a set
other than the one Crew configured (`child_env` in the marker, judged by
`tool_gate._deepseek_child_env_issue`). The check spawns through the harness's OWN
subprocess seam because the property belongs to that seam — a child spawned any other
way would say nothing about it.

What is left is smaller and differently shaped: the key is in the harness process's
environment, so in `danger-full-access` (no pid-namespace isolation) a shell child
could read it through `/proc`. Reaching that mode is itself a
`session/request_permission` the gate sees, so it costs two gated steps rather than
one ungated read. An unrouted harness could make neither trade, which is exactly why
the first, unrouted onboarding declined to.

**Stage 7 was lifted by the second of the three routes this section predicted, with
one correction worth recording.** The prediction was a plugin composed into the
harness's `approval/request` waterfall "as the terminal answerer, which would make
every request Crew's to decide". That is the wrong end of the pipeline. The
harness's ACP bridge is ALREADY an answerer in that waterfall, and answering ahead
of it would have replaced the frame Crew wants with a decision Crew made locally.
What was missing was an ASKER: the harness answers its own `tools/pre-execute`
waterfall (`packages/core/tools`), and a plugin returning `{kind: 'ask'}` there
makes the harness's tools core resolve the call through `ctx.approval`, which the
bridge then answers by emitting `session/request_permission`. Crew adds one hop at
the top and reuses the harness's whole existing path below it, including its
fail-closed contract on both hops — `ask` "runs only after an approval service
returns `allowed-once` and otherwise denies", and `ApprovalOutcome` normalizes a
missing, throwing or non-conforming answerer to `unavailable`. So the artifact is
smaller than predicted and re-implements none of the harness's own semantics. When
a route looks like "answer the question Crew cares about", check first whether the
harness will ASK it given a nudge; the asker seam is usually cheaper and always
leaves the harness's own fail-closed behaviour in charge.

The load marker verifies the route below that asker as well as the asker itself.
The probe discards both plugin-controlled output streams and reads only that marker
through a non-following, nonblocking descriptor. The read accepts a regular file of
at most 64 KiB, asks for one byte beyond its fstat size to catch growth, and parses
JSON only after those checks; a link, FIFO, directory, oversize file or changing file
is the same malformed-marker routing refusal. At marker-write time the plugin
enumerates the root Cordis bus's
`approval/request` listeners and records each listener's loader entry id and module
plus its plugin-runtime name; Crew admits only the singleton owned by
`@deepseek-ai/dsh-acp`. Cordis exposes no public listener-enumeration API and wraps
callbacks in reflection proxies, so the root `_hooks` owner context is the strongest
identity available; a missing or malformed internal shape refuses rather than
degrading to a name-only check. The marker also records the composed approval
default, which must be `ask` (no session exists yet, so a per-session override is not
reachable), and the tool presentation the tools service actually composed
(`tools.mode`), which must be `native`: the overlay pins it, but the pin winning is a
layer-ordering fact observed at one version, and the snapshot is what turns it into a
verified property — a plugin that rewrites the composed mode to `ptc` after the pin
is refused, as a live run shows. The final `--patch` overlay reasserts the stock
approval row, policy and enabled ACP row after operator layers. `applyEntryPatches`
treats each row's `name` as a match guard rather than an assignment, so it cannot
overwrite a replaced module; the owner read-back is the fail-closed half for that
case. The marker is the PROBE's alone and is published atomically (written beside its
path, renamed onto it) because the probe holds the harness's stdin open until it
exists — stdin EOF is the profile's shutdown, and that shutdown disposes the
subprocess service the child-env proof spawns through, so an EOF handed over at boot
would end the proof under itself. The session the probe speaks for names no marker
path and the plugin skips the write when none is named.

Two things that shape carries for a NEXT harness of the same kind. The read-back is
a new `Readback` member rather than a new `Routing` one, because the guarantee is
identical to pi's and only the question differs — and the difference is data beside
the routing table, so a third harness is a row. And the read-back is honestly the
weaker of the two: pi's witness is pi's own command registry, while this one is a
marker Crew's plugin writes, so it attests that Crew's code ran rather than that
the harness reports it running. That is stated at
`agent_sdk.backends.Readback.LOAD_MARKER` rather than glossed, because the
alternative — inventing a private ACP method to ask over — would have broken this
profile's own declared invariant of adding no method, capability or `_meta` field.

There is one further gap this run recorded rather than closed, in
`tool_gate.ENFORCED_ROUTINGS`'s own comment: `is_enforced()` answers both "does a
non-ROUTED verdict refuse this session" and "does this harness get the OS credential
mask", and those only coincide for the harnesses carried today.

The other is what onboarding a harness with a *different shape* of credential home
surfaced. Every earlier harness's override variable stood in for its token's parent
directory, so the credential floor re-anchored a relocated token by its final
segment alone. `XDG_DATA_HOME` stands in for `.local/share`, two segments up, so
that anchoring fenced a path this harness never writes while the real relocated
token stayed readable. A harness declares the spelling its file takes under an
override root now. Expect this: the buckets are answered from the harnesses that
existed when they were written, and a new one whose answer has a different shape
finds the seam rather than the gap.

## Worked example: the Pi harness

The second run through every gate, and the one to read for what a harness with NO
permission gate of its own costs — the case none of the routing members described:

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_PI`, in `ACP_BACKENDS_KNOWN`, `PROVIDER_LABEL_PI`, policy name mapped, its own model-registry namespace. |
| 2 capability sets | Decided for every set, each on what the harness advertised or what a capture showed: in the model channel and the advertised-model capture (a `model` select whose values are `provider/model` ids out of pi's own `models.json`), IN the effort channel under its own spelling (the option beside it is `thought_level`, off…max per model — a different id, recorded in `EFFORT_CONFIG_OPTION_IDS`, and a vocabulary spelled as Crew's, so a level the model lacks is hidden, except that a saved `max` on a model that stops at `xhigh` runs at `xhigh` (`EFFORT_CONFIG_OPTION_ABSENT_FOLDS`); and because this harness serves the operator's own model ids, that advertised option is also what answers whether a level applies at all — `ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION`, the set that keeps the model registry from reporting no effort control on every session here), in the harness-owned-sessions set (a `session/load` replays the conversation and answers with `modes`, so NOT in the load-without-modes set), IN `ACP_BACKENDS_COMPACT` and `ACP_BACKENDS_INLINE_COMPACTION` on a live drive (`test/fixtures/acp_frames/pi/compact-live.jsonl`: four ordinary turns, then a `/compact` turn that ends `end_turn` with pi's own `Compaction completed` chunk and no status frame, and the next ordinary turn reads below the pre-compact peak; pi-acp intercepts `/compact` in `prompt()`), out of `ACP_BACKENDS_HARNESS_MANAGED_COMPACTION` and `ACP_BACKENDS_CONTEXT_RECYCLE`, IN `ACP_BACKENDS_LOCAL_CLEAR` (pi-acp's built-ins are compact, autocompact, export, session, name, steering, follow-up and changelog, so a `/clear` it is handed reaches the model as text; the dashboard answers it instead), out of `ACP_BACKENDS_KIRO_SLASH_COMMANDS` (pi-acp publishes its built-ins as an `available_commands_update` and has no `_kiro.dev` verb), IN `ACP_BACKENDS_STEERING_REQUEST` through Crew's gate extension rather than an advertised extension (`pi/steering-live.jsonl`; out of `ACP_BACKENDS_STEER` and `ACP_BACKENDS_STEER_CONCURRENT_PROMPT`), IN the session MCP array with the array NOT being what mounts the servers — see below — IN `ACP_BACKENDS_MEMBER_DISPATCH`, on a recorded round trip through that same channel plus an enforced routing (`agent_sdk/backends_members.py`), IN `ACP_BACKENDS_MEMBER_PANEL` on its own evidence rather than on that membership (the panel element rides the same handoff file with its identity env intact, and `pi/member-panel-mount-live.jsonl` drives a member session whose `panel_publish` call asks through the gate first), and IN `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` as its one mirror-less member: pi has no mirror, so `AcpClient._mirrorless_member_mounts` reads the spec's `"tools": []` from the same parse as the member mounts, and because every call — built-in, MCP or any other — reaches Crew as the gate extension's dialog, `_deny_zero_tools` answers each with the reject option (`pi/zero-tools-refused-live.jsonl`: a `write`, a `bash`, an MCP call and a tool pi does not have, each ended `failed` with nothing on disk), and IN `ACP_BACKENDS_MEMBER_CAPABILITIES` from the same parse: `_mirrorless_member_mounts` records the spec a member session consumed, the client confirms it after `session/new`, and pooled stubs pass the spec's `tools` allowlist (`pi/saved-spec-projection-live.jsonl`). IN `ACP_BACKENDS_MCP_SSE_RELAY` (pi rejects an `sse` server). |
| 3 spawn path | Done — TWO components. The `pi-acp` adapter is resolved on the Node-entry ladder (`PI_ACP_BIN` override → project-local `node_modules` with the SDK marker → mise → PATH) and the `pi` agent on the plain-binary ladder (`PI_ACP_PI_COMMAND` override → mise → PATH). Both are resolved because Crew's gate launcher execs `pi` by absolute path, and the not-found message names whichever half is absent. The resolved `pi` is then held to `PI_MIN_VERSION` (0.99.2), read off its npm package's own `package.json` (in an npm install or in the npm prefix a Volta shim runs) and refused before any child starts with the update command in the message: below 0.81.0 the adapter fails `session/new` or never ends a turn, below 0.99.0 pi has no MCP extension API (`pi.registerMcpServer`), and below 0.99.2 it spells an MCP tool after the server's raw name rather than with every character outside `[A-Za-z0-9_]` written as `_`, the spelling the gate's shadow refusal matches. A `pi` whose npm manifest cannot be found (a wrapper script, a standalone build) is let through unchecked. The Node pi runs under is held to the `engines.node` floor that same manifest declares (`acp/harness/pi_node.py`), because pi's bin is `#!/usr/bin/env node` and the child's PATH can put an older system Node first, which kills pi at module load and leaves the read-back reporting only a configuration that could not be parsed. Below the floor, the launcher execs a Node that meets it — found beside the `pi` link, in pi's npm prefix, or later on that PATH — with pi's script; when none does, the spawn is refused naming the Node, its version and the floor. Each `node --version` probe is confined like the gate read-back. On Windows no floor is checked; npm's `pi.cmd` is replaced by the Node and script it would run, each by full path, because its bare `node` is looked up in the project folder first. A Windows `pi` npm did not install, a `pi` that is not a plain Node script, a Node whose version cannot be read and a manifest with no readable floor are left to the read-back. On Windows the adapter runs the `.cmd` launcher through cmd.exe, which cannot keep a network (UNC) folder as its current directory and starts in the Windows directory instead; when a drive letter of this logon session is already linked to the share the session's folder lies under, the read-back and the child are handed that drive's spelling of the folder and the launcher changes into it before it runs `pi` (no drive is mapped). With no such letter, pi starts where cmd falls back to. |
| 4 handshake | Done — `PROTOCOL_VERSION_PI`, its own literal, integer `1`, captured off pi-acp 0.0.33's wire and again on 0.0.34, 0.0.35 and 0.0.36. |
| 5 auth declaration | Done — `own_credential_file`, `~/.pi/agent/auth.json` on the floor with `PI_CODING_AGENT_DIR` re-anchored (it moves the whole agent directory, so the default final-segment spelling is right), that leaf spared for its own child, not retired by a host logout, and a remedy that names an action without asserting a state. Verified on disk: a key planted in that file under a scratch `PI_CODING_AGENT_DIR` is what `pi auth check --credentials` reports back. |
| 6 install probe | Done — `_probe_pi` names whichever of `pi-acp` and `pi` is absent, with the one `npm i -g` that installs both: `pi-acp` at `PI_ACP_TESTED_VERSION`, the release the tested-range notice names, and the agent at its latest, since Crew names no tested release of it (only the `PI_MIN_VERSION` floor). It reads `restart_required` from BOTH spawn-path caches. With only `pi-acp` absent, `present_components` names `pi`. A `pi` below its floor (`pi_min_version()`: `PI_MIN_VERSION`, or `PI_WINDOWS_MIN_VERSION` on Windows), which every session start refuses, reads `missing`, its release read off a fresh resolve made as its presence is, with `found_version` set and `pi <floor>` among the components, and the same command, except under the old npm name, which gets the spawn's remove-first steps as `install_instructions` in its place (naming both packages when `pi-acp` is missing too), and on Windows and in the reading Check again's rescan takes, which get neither. |
| 7 selectability | Selectable: in `BASELINE_SELECTABLE_BACKENDS`, with a `broker-only` MCP projection. `NOT_SHIPPED_SELECTABLE` stays empty. |
| routing | Done, by a NEW mechanism — `VERIFIED_GATE_EXTENSION`. pi runs every tool call unasked by design, and pi-acp sends `session/request_permission` only when an extension inside pi raises a confirm dialog. So Crew ships a pi extension (`agent_sdk/gate_extensions/pi/kiro_crew_tool_gate.ts`, package data) that intercepts every `tool_call` event and raises that dialog — for each call it does not refuse outright (a shadowed Crew server name, no UI channel, an envelope too large to carry) — with the tool call written into the message as a JSON envelope; a launcher in the owner-only (`0700`) `<config_dir>/pi-gate` directory (`_pi_gate_artifact_dir`) execs the resolved `pi` with `--extension <that file>`, and the adapter is told to run the launcher in place of `pi` through its own `PI_ACP_PI_COMMAND`. The file the launcher names is a sealed copy: the packaged bytes are checked against a digest pinned in the pi adapter at every spawn (over their LF form — a Windows checkout rewrites the text file CRLF, and a raw-bytes digest would refuse every session there; the checkout is pinned LF in `.gitattributes` as well) and written read-only into that `pi-gate` directory, so a package file rewritten on a source install is refused rather than loaded. Before the first prompt, that exact launcher is run with the adapter's own arguments, asked `get_commands`, and the probe command must be present AND sourced from that copy; the session is refused otherwise. On the client side the dispatch parser reads the envelope back out of the permission frame — only for a session running the extension, and only under the per-session nonce that session put in the pi process's environment for the extension to echo, because on every harness a permission frame's `rawInput` is the model's own tool arguments — so the gate judges the real tool name, kind and arguments rather than a dialog titled "confirm". Both gate artifacts must live in that directory, and the session is refused when it is a link, resolves elsewhere, or is not owner-only (`0700`, checked on POSIX); the sandbox run directory stays masked from the harness. The MCP handoff file (below) is a third, `0400` file in the same directory. A spawn whose artifacts would land anywhere else is refused rather than gated from a rewritable file. The read-back compares the probe's source path and the sealed copy as the same file (realpath, case-normalized), because pi reports the path in its own spelling. An oversize argument is bounded value by value so `path` always survives; a shell command and a document body (`write`'s `content`, `edit`'s two halves) are never bounded — the deny rules read the command's text verbatim, and the host skips body keys in its command-line scan only while the arguments are intact — so they are forwarded whole, and only an envelope too large to carry at all (200k chars) is refused, never cut. |
| residual | The read-back establishes that the extension LOADED, not that the adapter forwards its dialog per call — the frame corpus carries that observation (`permission-request-live.jsonl` for a `bash` call and `mcp-stdio-mount-live.jsonl` for an MCP call, both on pi-acp 0.0.36 / pi 1.11.0, the Real Adapter lane's pin), and a dispatch-side tripwire guards it in band (`_tripwire_pi_gate`): a `tool_call_update` that reaches `completed` for an id no envelope named kills the harness and fails the turn, and a `completed` update for a call the host DENIED kills it too, so the three links read off the adapter's and harness's source rather than the read-back (`PI_ACP_PI_COMMAND` honoured; dialogs forwarded; the extension's block honoured) each cost one call when they break, never a silent session. The adapter version is named against `PI_ACP_VERIFIED_VERSION` (0.0.36, the lane pin every pi capture is taken at; `test_acp_pi_backend.py` holds the two equal), once per process, as a warning rather than a refusal. The extension is Crew's code running inside a third-party process with that process's permissions: a new trust boundary, stated in the `Routing` docstring rather than assumed. And an operator extension that BLOCKS a call before Crew's asks is honoured, not overridden — a denial there is theirs. |
| 8 live spill | Reached for the frame corpus and the read-back chain. `test/fixtures/acp_frames/pi/` holds thirteen live captures (session, session/load, permission request, `/compact`, MCP stdio mount, member panel mount, zero-tool refusal, mid-turn steer, saved-spec confirmation, effort, model error, worker kit, write/edit), each replayed against its `.expected.json`. `test_acp_pi_backend_spawn.py` drives the real launcher against the real `pi` and requires the registry to name Crew's file, and refuses a copy of the same file elsewhere; it is skipped on a host without `pi` and `pi-acp`. CI does not depend on that skip: `test/real_adapters/package.json` pins `pi-acp` (0.0.36) and pi (`@earendil-works/pi-coding-agent` 1.11.0) beside codex-acp and opencode, and the Real Adapter Contract Tests lane installs that pair on every backend pull request and drives it in `test_pi_real_adapter.py` through Crew's own `PiLaunch.resolve_spawn`, with a loopback model and the OS sandbox stood in for — so a pi or pi-acp release that stops honouring `PI_ACP_PI_COMMAND`, listing the probe command, forwarding the dialog, registering the handoff's servers or compacting inside the turn reds on its bump rather than only in a hand-run capture. A turn through the gateway itself was NOT reachable on the recording host, whose kernel refuses user namespaces: the sandbox floor refuses every enforced harness there, pi included, exactly as designed. 2026-11-06, native Windows (Windows Server 2025; pi-acp 0.0.34 / pi 1.5.0, Node 24.21.0): the `.cmd` launcher ran with the adapter's arguments, the read-back listed the probe sourced from the sealed copy, and the sealed digest matched on a `core.autocrlf=true` checkout and on a CRLF working copy. A full session start was not run: on native Windows the sandbox floor refuses it before the seal, by design, until a native Windows sandbox backend exists. |
| open gaps | Each is a set membership or a missing lane on main, stated as the current state. **Per-tool limits:** out of `ACP_BACKENDS_MEMBER_TOOL_LIMITS` — a member's saved spec that switches off single tools is refused before spawn, though an ordinary session's switched-off tool is hidden. **The spec's own MCP servers:** every pi session carries the servers its spec declares, the same set a mirrored harness builds from the same spec, filtered by the spec's `tools`. A server the handoff does carry with a switched-off tool, such as an ordinary session's pooled stub for a user server, gets that tool as `hidden` in its pi `toolExposure` (`pi_mcp_handoff_payload`). |

Two things this run produced that the checklist did not ask for. The first is the
MCP channel, and it is why membership in the session MCP array says less here than on
any other member: pi-acp ACCEPTS the `session/new` `mcpServers` array without error,
stores it on its session state and never hands it to the `pi` process — an array-only
drive spawns no server. A harness that refuses the array is easy; one that accepts it
and does nothing is the state that makes a dashboard report tools as mounted on a
session where none can be called. So the gate extension is the channel. At spawn,
`PiLaunch.resolve_spawn` takes the same composition the wire array is built from — the
member mounts, then the pooled broker stubs `_pooled_mcp_servers` appends — and
`acp.harness.pi.pi_mcp_handoff_payload` writes it to a per-session handoff file in the
`pi-gate` directory, bound to the session nonce and sealed with AES-256-GCM under a key
only that spawn's environment carries (`KIROCREW_PI_MCP_HANDOFF`,
`KIROCREW_PI_MCP_KEY`), because that directory is readable by every pi child and an
element's `env` carries a member's session identity. The extension opens it and
registers each entry with pi's built-in MCP support (`pi.registerMcpServer`, with
`exposure: "direct"`; pi rejects the `sse` transport, so Crew's relay carries such a server as a stdio one).
The file is republished before each `session/new` and `session/load`, because pi-acp
starts a pi process on either. It is removed once the session exists. On Windows a
delete blocked by another process holding the file open is retried for about three
seconds (`remove_with_retry`). A delete still blocked is logged by its error number,
never the file's name, and neither fails the start nor replaces the start's own
error, and the file is kept for the session's reset. A reset that still cannot delete
it holds the path and tries again at the next Pi start, logging each failed delete the
same way. A cancelled start waits for the
delete to finish first. The array still travels on the wire, because the
session report reads its roster from it. A same-named server in pi's own `mcp.json`
outranks an extension's registration, so the extension refuses that name's tools
rather than let another command answer for it. `mcp-stdio-mount-live.jsonl` captures the ACP side of the round trip: the call raises
`session/request_permission` through the gate before it runs, and the server's result
(`ECHO:ping`) reaches the turn. That the server was asked `initialize`, `tools/list`
and `tools/call` is recorded from the server's own log in the fixture's `_meta` note
and in `test/fixtures/acp_frames/pi/README.md`, not as frames. It is recorded in `providers/mirrors/registry.py` as a
`broker-only` projection: no mirror translates the spec field by field, and Crew's
pooled tools, member mounts and the spec's own servers cross in the handoff file.

The second is the shape of the routing itself. OpenCode's read-back proved a
SETTING was in force. Pi has no setting, so what is read back is whether Crew's own
CODE loaded, from Crew's own file — and the source check is not decoration: pi loads
extensions from the operator's own directories too, and one of theirs registering
the probe name would otherwise make an absent gate read as present. Expect this
too: a harness that offers less than the ones before it does not fit a weaker
version of an existing member, it needs a member that says what is actually
established.

## Worked example: goose

The run to read for what a MEASUREMENT overturning a written premise looks like, and
for the difference between a hazard at the start of a session and one at its restore.
It is in `ACP_BACKENDS_KNOWN` and it IS selectable.

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_GOOSE`, in `ACP_BACKENDS_KNOWN`, `PROVIDER_LABEL_GOOSE`, policy name mapped. |
| 2 capability sets | Decided for every set. In the session MCP array, won by a ROUND TRIP rather than by an advertisement. In `ACP_BACKENDS_COMPACT`, `ACP_BACKENDS_INLINE_COMPACTION` and `ACP_BACKENDS_MEMBER_DISPATCH`, and in `ACP_BACKENDS_STEERING_REQUEST` through `_goose/unstable/session/steer`. Out of `ACP_BACKENDS_STEER`, the internal sandbox and session sharing. In NEITHER load-workaround set, because it serves `session/load` and rejects `session/resume` — the exact inverse of the harness onboarded before it. |
| 3 spawn path | Done — one binary and one subcommand, `goose acp`, resolved override → mise → PATH. No adapter package and no Node floor. The argv also names `--with-builtin developer`, because supplying `mcpServers` REPLACES this harness's configured extensions. |
| 4 handshake | Done — integer `1`, captured off its own wire. |
| 5 auth declaration | Done — `own_credential_file`, the leaf `~/.config/goose/secrets.yaml` with `XDG_CONFIG_HOME` re-anchored, plus its Windows twin `~/AppData/Roaming/Block/goose/config/secrets.yaml` with `APPDATA` (read from goose's source, not measured on a Windows host), `adapter_own_leaves` non-empty. The CONFIG home rather than the data home, which is the inverse of the sibling single-binary harness's choice and the same rule applied: name the home the secret lives under, and no other. |
| 6 install probe | Done — no probe of its own; `_probe_self_served` reads this harness's record, which names `goose` and the harness's own installer pinned to `GOOSE_TESTED_VERSION` (the installer's default is the latest stable release), the command the tested-range notice names, with `restart_required` from the spawn path's own cache. |
| 7 selectability | **Selectable**, on a routing that is verified rather than declared. |
| routing | `VERIFIED_SEEDED_SETTINGS`, and the cheapest instance of it: the seed is one environment variable and the read-back is a field on the response that opens the session. |
| 8 live spill | Reached. A live turn, and a corpus live for ALL SEVEN required classes — the first onboarding here to synthesize nothing, because this harness emitted a `session/request_permission` frame for both a builtin tool and one of Crew's own MCP tools. |
| verified range | goose **1.64.x** (1.64.0 recorded). Three wire facts of that release, not spec guarantees, each with its own failure direction: the mode read-back (`modes.currentModeId`) and the tool identity channel (`_meta.goose.toolCall`) fail **closed** when absent — refused sessions, refused approvals; the mid-session `current_mode_update` emission the mode tripwire rests on fails **open** — a release that stops emitting it narrows enforcement back to the open/restore read-back with nothing announcing it. All three are pinned by the corpus; re-verify all three, and re-capture the mode move deliberately, before raising the range. A session on a release outside it is named at the handshake (`_note_goose_version`, off `agentInfo.version`), once per process — the one signal before the first prompt that the open-failing fact may not hold. |

Three things this run produced that the checklist did not ask for.

**The first is a premise that measurement overturned.** The prior research on this
harness recorded that it establishes its asking route only AFTER the session exists,
leaving an ungated interval at session start, and concluded that Crew must therefore
withhold its MCP tools rather than create one. Driven against the shipped binary, that
is not what happens: the mode is read from the child's ENVIRONMENT at spawn and above
the harness's own config file, so `session/new` returns with
`modes.currentModeId` already reporting the required mode, before a prompt is sent.
There is no interval in which the session is live and the route is not. The tools are
therefore delivered rather than withheld, and the routing joins an existing vocabulary
member instead of needing a new one. Re-measure an inherited premise before you
inherit the design it justified — this one cost the previous attempt its whole tool
surface.

**The second is the hazard that premise was pointing at, in its real place.** The
environment seed governs a session this harness CREATES. It does not govern one it
RESTORES: `session/load` returns the mode the session was last left in, and
`session/set_mode` ACCEPTS the auto-approving mode on a live session. So a session
moved to that mode and later resumed comes back permissive with the seed still in the
child's environment, and nothing about the spawn would say so. The read-back therefore
runs on the LOAD response as well as the new one, which is one extra call site and no
new mechanism. When a harness owns its own sessions, ask what a RESTORED one carries
that a fresh one does not — a guarantee established at spawn is not automatically a
guarantee at resume.

**The third is a gate this run needed and the corpus did not have.** Reviewing the new
fixtures by hand against the README's redaction rules surfaced that the shipped corpus
carries three classes of recording-host data across nineteen files from every prior
harness: a scratch run id, request and run uuids, and the harness's own command
inventory. None is a credential, which is why every scrubber and scanner passes over
them — the class that gets through is an ENUMERATION, because it reads as ordinary
product data while describing what the recording host HAS.
The ratchet that closes it is eleven marker patterns over every fixture, shrink-only,
and baselined per FILE and per MARKER CLASS so a new fixture cannot inherit an
exemption and an old one cannot acquire a second, with a stale entry itself a failure
because a permission for an absent marker is a permission for the next one. It is a
change to the SHARED corpus rather than to any harness, so it ships on its own branch
with its own revert path and is not counted below.

The lesson for a fifth onboarding is the order rather than the gate: review the new
fixtures by hand BEFORE writing the corpus README, because that review is what finds
whatever the scrubbers cannot name.

## Worked example: Mistral Vibe

The run to read for what a harness with a WHOLE config layer in its environment
costs, and for why a mode read-back alone was not enough. It is in
`ACP_BACKENDS_KNOWN` and it IS selectable.

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_MISTRAL_VIBE`, in `ACP_BACKENDS_KNOWN`, `PROVIDER_LABEL_MISTRAL_VIBE`, policy name mapped, its own model-registry namespace `mistral-vibe`. |
| 2 capability sets | Decided for every set. In the session MCP array (measured: the `session/new` array mounts a stdio element, captured at 3.0.3), the model channel, the advertised-model capture and the effort channel (`model` and `thinking` selects on `session/new`, both writable through `session/set_config_option`; effort spelling `thinking` in `EFFORT_CONFIG_OPTION_IDS`), the independent-setup set, and `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` (enforced routing + `broker-only` projection, the pi shape). In the compaction sets, measured on 3.1.0 (``compact`` in its own ``available_commands_update``, the pair inside the turn, the answer ``end_turn`` after the pair: ``test/fixtures/acp_frames/mistral-vibe/compact-live.jsonl``). Out of steer, session sharing, ACP runtime, harness-managed compaction and context recycle (unmeasured), resume/load sets, internal sandbox, member dispatch/panel and the kiro-family sets. |
| 3 spawn path | Done — one Python binary, `vibe-acp`, from the shared self-served ladder and its `ACP_BACKEND_LAUNCH` row; no adapter package, no Node floor. |
| 4 handshake | Done — integer `1`, captured off vibe-acp's own wire. |
| 5 auth declaration | Done — `own_credential_file`, two leaves on the floor with `VIBE_HOME` re-anchored: `~/.vibe/.env` (API-key mode) and `~/.vibe/oidc_tokens.json` (OIDC mode, mistral-vibe >= 3.1 after the old vibe tokens were deprecated; `adapter_own_leaves` = both): the leaves the mask must spare. Vibe resolves `MISTRAL_API_KEY` from the inherited process environment above that file (verified against the installed 3.0.3), but an operator who signed in with `vibe setup` has the key ONLY in this file, so the child needs it readable. The `host_vault` route is NOT available: Vibe does not scrub key-named variables from its own children, so the carve-out carries the documented accepted risk — the same trade the other enforced harnesses carry. Because Crew's sandbox masks the session D-Bus, a child cannot reach the keyring where an OIDC sign-in stores its bundle (`ai.mistral.vibe.oidc` / `cli-oidc:v1:tokens`); before spawn the host materializes `$VIBE_HOME/oidc_tokens.json` from the unlocked keyring item and seeds `VIBE_TOKEN_STORE=file` (`acp/harness/_vibe_oidc_handoff.py`, through the one D-Bus Secret Service read loop both credential handoffs share, `secret_service_read.read_unlocked_item`). Not retired by a host logout. |
| 6 install probe | Done — `_probe_self_served` reads the launch row (`vibe-acp`, `pip install mistral-vibe` / `uv tool install mistral-vibe`). |
| 7 selectability | **Selectable**, in `BASELINE_SELECTABLE_BACKENDS`; `NOT_SHIPPED_SELECTABLE` is empty again. Projection `BROKER_ONLY`: the array carries Crew's pooled stubs, not the spec's own servers or per-tool deny set. |
| routing | `VERIFIED_SEEDED_SETTINGS`. The 2.26.0 captures showed why the obvious mechanism fails: an ACP `mode` option set to `ask` reads back as `ask`, yet `bypass_tool_permissions = true` and `tools.write_file.permission = "always"` in the config file each completed a write with NO `session/request_permission`. What closes it is the harness's own layer stack: `VIBE_*` environment variables resolve ABOVE user and project TOML (`vibe.core.config.layers.environment`), so Crew seeds `VIBE_DEFAULT_AGENT=ask`, `VIBE_ENABLE_AUTO_APPROVE=false` (clamps the bypass flag itself in `_effective_bypass_tool_permissions` and removes every YOLO-safety profile), `VIBE_BYPASS_TOOL_PERMISSIONS=false`, and `VIBE_DISABLED_AGENTS=["accept-edits","smart-approve","auto-approve"]`. The read-back rides the session's own connection: the `modes` block of the `session/new` (and `session/load`/`session/fork`) response must carry `currentModeId=ask` AND `availableModes` exactly `[ask]` — the second fact proves the clamp, not just the starting profile — and the session is refused otherwise (the `_verify_session_mode` hook the mistral-vibe client class fills, `acp.client_mistral_vibe`). Mode switches are client-to-agent calls, so the model cannot move the session off `ask` itself. |
| 8 live spill | Reached. `test/fixtures/acp_frames/mistral-vibe/routing-live.jsonl` (mistral-vibe **3.0.3**, scripted loopback model, isolated home): under the seed a `write_file` call raised `session/request_permission` and a `reject_once` answer failed it with no file on disk — including with `bypass_tool_permissions = true` + `default_agent = "auto-approve"` in the config file, which the env layer outranks; the same file without the seed auto-approved with no request. `session/set_config_option mode=accept-edits` is refused under the seed. |
| residual | Two, both named. ACP v1 cannot require a prompt for a passive read, so the OS-boundary credential mask is the compensating control, as for codex. And a per-tool `permission = "always"` in the operator's OWN config still pre-approves that tool — the operator's grant, same posture as goose's `permission.yaml`; the seed removes the AGENT's ability to grant it (config writes route through the `ask` gate like any other tool call). |

### What a fourth harness cost

Thirty-one files, all of them this harness's own: the corpus gate the fixture review
turned up is a change to the shared corpus and ships separately, so it is not counted
here. Thirty-one against thirty-three for the first single-binary harness and
thirty-eight and forty-three for the two adapters. The
reduction is not efficiency; it is two costs this harness did not pay. It needed no
second component, so the install probe names one thing and there is no gate extension
to ship into a foreign process. And it serves `session/load`, so no membership keys a
restore workaround.

Read that margin as small on purpose. Four of the thirty-one are files a review found
rather than the checklist: the harness had been added to three capability sets and one
mirror table whose CONSUMERS were never wired, so it was declared to deliver Crew's
tools, to own its sessions and to take its model over a config option while doing none
of the three. A membership set makes the decision cheap to record and does nothing to
make it true, and every one of those four gaps was contradicted by prose written in the
same change. So the honest reading of a falling file count is that the seam has moved
the cost from writing branches to CHECKING that a declaration has a reader -- and the
checking is not yet mechanical.

What remains is the irreducible part, and it is worth naming because it is what a
fifth harness will pay too: one column in each of nine bucket tables, one frame
corpus, one auth declaration, one install probe, one mirror class, and the three
per-backend facts every harness has supplied — its spawn plan, its spawn label and
its stderr label — now one adapter file (`acp/harness/<name>.py`) and one registry
row (`process_adapter_for`) rather than three sites in `acp/client.py`. Those are the
only recurring edit points left that a membership set does not already absorb.

## Worked example: GitHub Copilot CLI

The run to read for what a harness's OWN repository configuration costs, and for a
permission switch the harness reports too late to act on. It is in
`ACP_BACKENDS_KNOWN` and it IS selectable.

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_COPILOT`, `PROVIDER_LABEL_COPILOT`, policy name mapped, its own `copilot` model namespace. |
| 2 capability sets | Decided for every set against Copilot CLI **1.0.100**. In the session MCP array, `ACP_BACKENDS_COMPACT`, `ACP_BACKENDS_INLINE_COMPACTION`, `ACP_BACKENDS_HARNESS_OWNED_SESSIONS`, `ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP`, `ACP_BACKENDS_LOCAL_CLEAR` and the advertised-model capture. IN `ACP_BACKENDS_MCP_SSE_BY_TYPE` (it lists and calls an `sse` server's tools once the element is typed) and `ACP_BACKENDS_MCP_SILENCE_HOLDS_START` (a silent server held the first turn past its limit; `session/new` is answered at once). Not a steering member: a second `session/prompt` mid-turn REPLACED the first (`stopReason: cancelled`), and `_session/steering` answered `-32601`. Not in the zero-tool ban: a file view inside the session's own directory runs without asking. |
| 3 spawn path | Done — one native binary, `copilot --acp --stdio --no-auto-update --disable-builtin-mcps --disallow-temp-dir`, off the shared self-served ladder (`acp/harness/copilot.py`). Its stdio MCP servers ride a launch file, not the wire array. |
| 4 handshake | Done — integer `1`. |
| 5 auth declaration | Done — `own_credential_file`, one leaf (`~/.copilot/config.json`), `COPILOT_HOME` re-anchored, spared from the mask. It also falls back to the GitHub CLI's own login, which is how the corpus was recorded. |
| 6 install probe | Done — no probe of its own; the self-served record names `copilot` and `npm i -g @github/copilot@1.0.100`, pinned to `COPILOT_VERIFIED_VERSION` so a new install lands on the verified release. |
| 7 selectability | **Selectable**, on `Routing.SESSION_CONFIG` — Codex's mechanism, `allow_all=off`. |
| 8 live spill | Reached. A corpus live for all seven classes (`test/fixtures/acp_frames/copilot/`), and a dashboard session that streamed, asked before its shell call, left a declined call's file unwritten, served `auto` alone on the model picker and answered from its restored history after a gateway restart. |
| verified range | Copilot CLI **1.0.100** exactly (`COPILOT_VERIFIED_VERSION`, the one constant the install hint and the handshake refusal both read). Fail closed on another release: the `allow_all` read-back, the `allow_all`/`autopilot` tripwire, the edit-target seeding (a frame naming no readable absolute target is denied) and the MCP identity recovery (an ambiguous title is refused). Fail open: the prompt slash-command allowlist, the project-config refusal list and the dropped child env vars, which are lists read off this release's bundle. Because those three would fail open, a session on any other release, or on one that names no version, is refused at the handshake with the pinned install command (`_refuse_unverified_copilot_version` reads `agentInfo.version` off `initialize`), so upgrading Copilot CLI turns the harness off until Crew verifies the new release. The refusal is two sentences: the release found, then the install command. The install row says the same before any chat is started: the probe reads the release out of `@github/copilot`'s own `package.json` (`copilot_installed_version`, never by running the binary), in an npm install or in the npm prefix a Volta shim runs (`tools/image/packages` beside Volta's `bin`), and an npm install on another release is reported `missing` with `found_version` set, which the Agent Harness list shows as **Wrong version** beside the pinned install command. A build with no readable manifest stays `installed`, and the handshake decides. Raising the range is one PR by whoever maintains the harness: re-record the frame corpus against the new release (`test/fixtures/acp_frames/copilot/README.md`), re-read its bundle for the three lists and re-drive the repo-hook refusal, then bump `COPILOT_VERIFIED_VERSION` (the install hint follows it). |

Three things this run produced that the checklist did not ask for.

**The first is a switch the harness reports too late.** A prompt beginning `/yolo`,
`/allow-all` or `/permissions allow-all` turns `allow_all` on, and the
`config_option_update` that says so arrives only on the NEXT config write — after the
tools it unlocked would already have run. So the route is held in three places rather
than one: a prompt whose first token is a slash command outside a short allowlist is
refused before the wire (`ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST`), the write's own
answer is read back, and a frame or config answer reporting `allow_all` on or the
`autopilot` mode stops the harness, in a turn's reader or before the next prompt
(`ACP_BACKEND_FORBIDDEN_MODES`). A permission state a harness can move by prompt text
is a prompt-path concern, not only a session-start one.

**The second is configuration the REPOSITORY brings.** An independent review read the
harness's bundle and asked whether a repository's hooks load; driven live, a
`.github/hooks/*.json` ran its `sessionStart` and `preToolUse` commands with no
permission request, in a trusted folder and an untrusted one, and the harness's own
`disableAllHooks` did not stop it. No switch reachable from Crew turns that off, so a
session is refused where such a file exists, together with the other project files the
harness acts on — a workspace `.mcp.json`, extensions, plugins, LSP configs
(`copilot_repo_config_issue`) — the fail-closed answer, chosen over a documented
residual. Ask what a harness reads out
of the project it is pointed at, and drive it, before trusting its permission prompt
to be the only door.

**The third is a credential file with a short life.** The launch MCP config carries a
session credential, so it is written into the data home's `auth-store-staging`
directory -- masked whole in every agent sandbox and fenced from agents' file tools,
the place the gateway already stages its own credential-bearing files -- and handed
back read-only to the one Copilot CLI child it is for (`extra_expose_files`). It is
removed as soon as `initialize` answers (measured safe: the harness reads it at boot),
and on a failed handshake, a failed write or a refused spawn too. An existing masked
directory whose purpose fits was the answer, not a new entry on a sandbox list.

## Worked example: Strands

The run to read for a harness whose ACP mode asks for nothing on its own, and for a
harness that runs the OPERATOR's code as its agent. It is in `ACP_BACKENDS_KNOWN`
and it IS selectable.

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_STRANDS`, `PROVIDER_LABEL_STRANDS`, policy name mapped, its own `strands` model namespace. |
| 2 capability sets | Decided for every set against Strands CLI **0.2.3** (`@strands-agents/cli`) over `strands-harness` 0.3.3, and re-checked on CLI **0.6.0** over `strands-harness` 0.6.0 (strands-agents 1.67.0). In the session MCP array (none of it on the wire), the zero-tool ban, `ACP_BACKENDS_HARNESS_OWNED_SESSIONS`, `ACP_BACKENDS_LOAD_WITHOUT_MODES`, `ACP_BACKENDS_LOCAL_CLEAR`, `ACP_BACKENDS_MCP_SSE_BY_TYPE` (it lists and calls an `sse` server's tools once the element is typed) and `ACP_BACKENDS_MCP_SILENCE_HOLDS_START` (a silent server ended the start with its own loading timeout); the new sets are `ACP_BACKENDS_MODEL_AT_LAUNCH` and `ACP_BACKENDS_EFFORT_AT_LAUNCH` (the model and effort are the CLI's `--model` and `--effort` launch arguments, project-mode ACP has no channel for either, and a change relaunches the process and reloads the session). Not a steering, usage or advertised-model member: project-mode ACP sends no model list, and the per-turn usage 0.6.0 started sending (a `usage_update` and prompt-result `usage`) is not yet read for billing. A member of `ACP_BACKENDS_COMPACT` and `ACP_BACKENDS_INLINE_COMPACTION` since CLI **0.7.1**, through Crew's gate module and not through the CLI: project-mode ACP parses no slash command and sends no compaction status, so the gate module's stream wrapper serves `/compact` for the agent the CLI serves, with the SDK's own summarizer, and saves the session (`test/fixtures/acp_frames/strands/compact-live.jsonl`, a stdio drive with a scripted model). The only member of `ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION`: an automatic `/compact` that fails, or that frees too little at a critical reading, takes the cooldown and is tried again, and the session is neither restarted nor reset. Deliberately outside `ACP_BACKENDS_CONTEXT_RECYCLE` and `ACP_BACKENDS_HARNESS_MANAGED_COMPACTION`: the project's own Strands context manager (strands-harness's `context_manager` defaults to `"auto"`) still runs inside a turn and reports nothing, and an operator's project may switch it off, so that is not claimed. |
| native Windows | Runs behind the Windows harness mask: the adapter sets its session's `wrap_child` and sends the gate read-back through the same wrap; `~/.strands` is its state folder. `agent.sandbox` must not be `"off"`; no Strands-specific bypass exists. The Windows launch pieces (the `strands.cmd` shim, `.venv\Scripts\python.exe`, the PowerShell `&` setup command) serve the masked launch. |
| 3 spawn path | Done — `strands --acp-server --agent <crew home>/pi-gate/strands/agent.py [--model <id>] [--mcp-config <file>]` off the shared self-served ladder (`acp/harness/strands.py`). The Node under it is checked against the CLI's `engines.node` (22) with the same choice pi's launch makes. On Windows no floor is checked; npm's `strands.cmd` is replaced by the Node and script it would run, as pi's is. |
| 4 handshake | Done — integer `1`. The CLI answers `agentInfo.version` with its release (0.2.x answered a constant `0.0.1`); the verified release is read from its `package.json`. |
| 5 auth declaration | Done — `host_vault`, no leaf: the CLI stores no credential, and `agent.strands_env` carries provider settings from Crew's vault. |
| 6 install probe | Done — `_probe_strands`: the binary at the verified release, plus `strands-harness` in the project's `.venv`, each named with the command that installs it (for the `.venv`, `strands-harness` with `strands-agents` pinned to the release the Real Adapter Contract lane locks (`STRANDS_AGENTS_REQUIREMENT`) and `botocore[crt]`, which boto3 needs to read a `login` AWS profile). A `.venv` whose `pyvenv.cfg` names a Python below 3.10 is named as that, because pip refuses `strands-harness` there: the spawn refusal names the version and the delete-and-recreate steps, and the install row's component names the version and says to delete and recreate it beside the setup command. The install requirement (`STRANDS_PYTHON_REQUIREMENT`) carries the `anthropic`, `gemini`, `litellm`, `ollama` and `openai` extras, because strands-harness installs a provider's SDK only through its extra and every `agent.strands_provider` but `bedrock` needs one. The install probe checks for `strands_harness` at the pinned release when its `dist-info` metadata names one (an unreadable release reads as ready, as for the CLI), and not for the extras, so an environment created without the extras reads as ready there. At spawn the provider is known from the `--model` value, so `_strands_provider_sdk_issue` also checks that provider's SDK directory in site-packages (`openai` for `openai` and `bedrock-mantle`, `anthropic`, `google/genai`, `ollama`, `litellm`; `bedrock` needs none), file reads only, and refuses a missing one by naming the provider, the package and the same install command. With no `--model` (the CLI's own default) there is no provider to check. |
| 7 selectability | **Selectable**, on `Routing.VERIFIED_GATE_EXTENSION` with `Readback.LOAD_MARKER` — pi's and DeepSeek's member. |
| 8 live spill | Reached for the turn classes (`test/fixtures/acp_frames/strands/`): a shell call denied then allowed, and an operator project's custom `@tool` and vended `file_editor` each asking. In a dashboard pod the session started and the read-back passed; the model call there needs a credential the sandbox lets the child read (see the provider table in agent-host-contract.md §3). |
| verified range | Strands CLI **0.7.1** exactly (`STRANDS_VERIFIED_VERSION`), the release the harness probe passes on; the captures were taken on 0.7.0, whose ACP files 0.7.1 ships byte for byte. Since 0.3.0 its worker hands `create_agent` a `session={"id", "dir"}` override, and only when the module's `agent` was built with a session option; otherwise it serves that agent itself, so the gate builds its import-time agent with one. Fail closed on another release: the install row and the spawn refuse it with the pinned install command. Both read the release from `@strands-agents/cli`'s own `package.json` (`strands_installed_version`), in an npm install or in the npm prefix a Volta shim runs (`tools/image/packages` beside Volta's `bin`); an install whose manifest is not found there is let through. |

Three things this run produced that the checklist did not ask for.

**The first is a harness whose ACP mode never asks.** The CLI's default
`--acp-server` profile sends no `session/request_permission` at all, and its
Python-project mode forwards only a Strands interrupt. So the route is Crew's own code
running AS the project: the CLI is pointed at a sealed copy of
`agent_sdk/gate_extensions/strands/kiro_crew_strands_gate.py`, which patches
`strands.Agent.__init__` before any project code runs, so every agent built in that
process -- the bundled one, the operator's, a sub-agent -- raises one interrupt per
tool call in Crew's gate envelope. A read-back boot of the same argv proves the module
loaded from Crew's file under this session's nonce before the session's own process
starts, and the completed-unasked tripwire watches the session itself.

A read-back that sees no marker says why. The probe's stdout and stderr are drained
on threads into buffers of at most 64 KiB each (`acp/harness/strands_readback.py`:
the head of stdout, the tail of stderr), so the capture is bounded however much the
child writes. A reader whose pipe a descendant still holds open is stopped once the
probe is reaped and closes the pipe: it waits in bounded selects on POSIX, and on
Windows it peeks the pipe rather than leave a read pending. The refusal says whether the CLI exited, with its code, or ran out the
90 s wait. It then quotes the error the CLI answered `session/new` with, which is
where the Strands CLI reports a project worker's exception while it stays up, and
the last five stderr lines. A read-back that fails after the probe started, such as
a CLI that died before taking the requests, quotes the same detail. Each quote passes
the stderr-tail check (`acp/stderr_tail.py`), which withholds a quote whole when it
carries a credential (`test/test_acp_strands_readback.py`).

**The second is the operator's project.** `agent.strands_project` points the gate at
the operator's own `agent.py`; the gate imports it with every `Agent` already gated,
re-creates it per session through its `create_agent` (awaited when it is `async`) or
its captured `create_harness(...)` call, and refuses to start a project whose agent it
cannot gate or that sets its own sandbox. A plain `agent = Agent(...)` with neither is
served as that worker's one agent, given the same `SnapshotSessionManager` the
harness's factory builds, under Crew's state directory, so `session/load` restores
it rather than answering success on an empty agent; such a project cannot take a
launch model, so a configured or chat model refuses it by name. A script-style
project that calls its agent at import has that call stopped at its first tool by the
same interrupt, and the paused turn is dropped. A cancel that lands while an approval
interrupt is open leaves the agent saved in interrupt state, after which Strands refuses
every prompt and every reload of that session ("must resume from interrupt"); the gate
wraps `Agent.stream_async` so that, before any prompt that is not itself the interrupt
answers, each open interrupt is resumed with a DENY (fail closed: the hook cancels the
call, the tool never runs), at most three passes, then the state is cleared
(`test/test_strands_gate_module.py`).

**The operator's project runs only as the version the operator confirmed.** Its module
code runs in the worker that holds the `agent.strands_env` keys, and the tool gate never
sees it, so a project in a folder the agent can write could be turned into code nobody
reviewed. The confirmed version is a fingerprint in `agent.strands_project_sha256`
(`acp/harness/strands_project_pin.py`): sha256 over every regular file under the folder
holding the project's `agent.py`, recursively, as sorted relative POSIX paths, sizes and
bytes. `__pycache__` folders are left out because no project file is ever run from
bytecode (below). A link or
junction, any other non-regular entry, an unreadable file, more than 5000 files or more
than 64 MB refuses. The pin sits in `config.json`, which the agent's file tools may not
write and the Linux namespace and macOS Seatbelt backends keep read-only at every tier (with `agent.sandbox: "off"`, the
operator's own choice, no tier mounts anything, as for every config switch), and it has no `_EDITABLE_CONFIG` entry, so
no dashboard write or change card records it; only the operator does
(`kirocrew config set agent.strands_project_sha256 <value>`, or the file). Every launch
recomputes it in the gateway before the read-back boot and before any key file is
written, and a mismatch or an empty pin refuses the session with the current value and
that command; nothing re-records it. The gate module recomputes it again (its own copy
of the algorithm, held equal by `test_the_gate_fingerprint_equals_the_gateway_one`)
right before the import, against the pin Crew passed in `KIROCREW_STRANDS_PROJECT_SHA256`,
keeping each file's own digest. It then puts a finder just ahead of Python's path finder
for the rest of the session: every import that resolves into the project folder (judged
on the path as written, with its folder resolved, and fully resolved, so a file linked
out of the folder still counts; and by the folder's device and inode, so a spelling no
path rule maps back, such as other letter case on a case-insensitive macOS volume or a
Windows short name, still counts and finds its file by inode), the entry included, runs only a `.py` file whose bytes
match its confirmed digest, compiled from the bytes it checked by a `SourceFileLoader`
subclass, so package resources (`importlib.resources`, `pkgutil.get_data`) still work.
A file the project loads by path (`spec_from_file_location`, `runpy`) never asks the meta
path, so the gate also holds Python's own file loaders to the same rule inside the folder:
the stock source loader compiles only confirmed bytes there and never reads bytecode, and
the bytecode and extension loaders refuse; `runpy.run_path` on a file there runs only
confirmed source; a zip archive there is never imported from; outside the folder all of
them are unchanged. A cached `.pyc` is never read (Python trusts an
unchecked-hash `.pyc` without its source), a file edited or added mid-session is refused
when imported, and any other file kind there (`.pyc`, an extension module) is refused.
Not covered: code the project imports from installed packages outside its folder, and
files the project opens itself at run time after the launch check (data, or text it
passes to `exec` or `compile` on its own, a child process it starts on a folder file, a
library it loads with `ctypes`). The bundled project
needs no pin (`test/test_strands_project_pin.py`).

**The third is a wire that refuses Crew's MCP array.** Project mode rejects a non-empty
`session/new` `mcpServers` array, so the whole projected array rides an owner-only
`--mcp-config` file (Copilot's staging directory and lifetime), and the CLI's own
discovery of other tools' MCP and skill files is switched off in the child's
environment (`STRANDS_CLI_MCP_DISCOVERY=off`, `STRANDS_CLI_SKILL_DISCOVERY=off`).

## Worked example: Google Antigravity

The run to read for a two-file distribution, a permission mode that can be switched
off from the harness, and a signed-in turn that shows which calls ask and which do
not. It is
in `ACP_BACKENDS_KNOWN` and it is selectable.

| Stage | State |
|---|---|
| 1 vocabulary | Done — `ACP_BACKEND_ANTIGRAVITY`, `PROVIDER_LABEL_ANTIGRAVITY`, policy name mapped, and its own `antigravity` model namespace. |
| 2 capability sets | Every set has an explicit decision. Member of `ACP_BACKENDS_SESSION_MCP_ARRAY`, `ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP`, `ACP_BACKENDS_HARNESS_OWNED_SESSIONS`, `ACP_BACKENDS_ADVERTISED_MODEL_SELECTION`, `ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL`, `ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION`, `ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION`, `ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION`, `ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS`, `ACP_BACKENDS_UNASKED_NATIVE_TOOLS` and `ACP_BACKENDS_INDEPENDENT_SETUP`. Out of `ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS`: its file reads run without a permission request, so a `preToolUse` hook could not gate them. In `ACP_BACKENDS_LOCAL_CLEAR`: its prompt-command allowlist admits only `plan` and `usage`, so a `/clear` handed to the client is refused rather than sent, and the dashboard answers it instead. Out of session sharing and the shared ACP runtime, steer, compaction, Side Chat read-only execution, member capability loading and `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN`. It publishes `_meta.mcp`, but stays out of `ACP_BACKENDS_META_IDENTITY` until an authenticated corpus covers every tool class the fail-closed refusal would judge. Not a member of the four launch-and-reload sets: `ACP_BACKENDS_MODEL_AT_LAUNCH` and `ACP_BACKENDS_EFFORT_AT_LAUNCH` (1.4.4 advertises `model` and `thinking_level` as config options on `session/new` and `session/load`, and the launch argv carries neither), `ACP_BACKENDS_MCP_RELAUNCH_RELOAD` (its MCP servers arrive on the `session/new` array, none at launch) and `ACP_BACKENDS_RELOAD_DISPOSED_SESSION` (no capture of a disposal error or of a load in a second process). |
| 3 spawn path | Done — the registry's standalone `agy_acp_server.par` plus its sibling `localharness_external`. `ANTIGRAVITY_ACP_BIN` and `ANTIGRAVITY_HARNESS_PATH` are the explicit overrides; resolution treats the pair as one install, and the child always receives the exact helper path in `ANTIGRAVITY_HARNESS_PATH`. |
| 4 handshake | Done — integer `1`, captured from Antigravity ACP 1.4.4 and again from 1.5.2. The client refuses any other reported release because several later checks depend on those releases' wire shape. |
| 5 auth declaration | Done — `own_credential_file`, the consumer and business token leaves under `~/.gemini/antigravity-acp/`, `GEMINI_HOME` re-anchored, and both leaves listed as adapter-owned and masked from agent files. `settings.json` is not a credential leaf: the 1.4.4 runtime holds only `auth.type` and `gcp.project`/`gcp.location` there, and API-key auth reads `GEMINI_API_KEY` from the launch environment. |
| 6 install probe | Done — `agent_sdk/backend_install.py` names whichever archive member is absent; the run installs the `1.5.2` archive rather than accepting the interactive `agy` TUI as a substitute. |
| 7 selectability | **Selectable**, on `Routing.SESSION_CONFIG`. Crew writes `mode=default` before the first prompt, refuses a session that does not advertise it, and stops a live session moved to any other mode (`auto_edit`, `yolo`, or a mode a later release names). |
| 8 live spill | Done. A live handshake, `session/new`, `session/load`, config-option writes and stdio MCP startup were captured. A stdio server was asked `server/discover` and `tools/list`. One signed-in session supplies every required turn class: shell, read, edit, refused calls and a stdio MCP call (`turn-live-tools`, `turn-live-refused`, `turn-live-mcp`), and one signed-in 1.5.2 session supplies the same classes again (`turn-live-1.5.2-*`, `handshake-live-1.5.2`). No total zero-tool ban is claimed, because that session's file reads ran without a permission request. |
| verified range | Antigravity ACP **1.4.4** and **1.5.2** exactly (`ANTIGRAVITY_VERIFIED_VERSIONS`, a list, never a range). The handshake, mode and config-option read-back fail closed on another release, so each new release is refused until a change re-captures a signed-in session on it, adds it to the list and moves `ANTIGRAVITY_VERIFIED_VERSION` (the newest entry, the one the install hint names and `kas-node-watch.yml` watches); that is an ongoing maintenance cost, the same as Copilot's pin. The install hint and the refusal message name the exact `1.5.2` archives on `dl.google.com` instead of the registry page, because the registry moves on before Crew verifies a release, and say that Kiro Crew verifies `1.4.4` and `1.5.2` only and refuses other versions until they are verified. Google's separate `agy` CLI (`antigravity acp`, 1.5.28 when this was measured) is another binary with other mode names and is not resolved. The backend card shows the same steps for this host's archive only, as text (`install_instructions` in `dashboard/handlers/acp_backend_status.py`), never as a command to copy. Enterprise authentication policy remains unmeasured and is not claimed as verified enforcement. |

Three things this run produced that the checklist did not ask for.

**The first is an install that is one unit but two executables.** The ACP Registry
entry launches `agy_acp_server`, which resolves `localharness_external` as a sibling.
A resolver that reports the main file alone produces a healthy-looking install and a
dead spawn. Crew resolves both before launch, reports the absent half by name, and
passes the helper path explicitly rather than trusting a stale parent environment.

**The second is that permission mode must be treated as a switch, not a preference.**
Antigravity offers `default`, `auto_edit` and `yolo`; the latter two suppress the
permission requests Crew depends on. The session starts in `default`, the value is
read back after create and load, a forbidden mid-session mode stops the harness,
any call reported `completed` with no permission request stops it too, after that
call ran, unless it is a read-only built-in (the spawn arms
`AcpClient._tripwire_pi_gate`, the tripwire MiMo Code uses, with Antigravity's
`HARNESS_UNASKED_TOOL_IDS` row; an unasked read is named from its `Running <name>`
title) or the step that writes a new file Crew allowed under its separate
`Run create_file?` ask (`acp/antigravity_new_file_ask.py`), and the prompt-command allowlist admits only `plan` and `usage`, so `/logout` cannot
arrive through channel or subagent text. `default` advertises the prompt flow, but
a signed-in turn ran every file read without asking, so Crew does not claim that
this harness can serve a `"tools": []` worker.

**The third is where the evidence ends.** Authentication methods, prompt modalities,
MCP startup and model/thinking options came from the live 1.4.4 runtime, and one
signed-in session supplies the turn corpus. In it `execute`, `edit`, the MCP call
and the two non-MCP `other` calls (`invoke_subagent`, `run_workflow`) asked, and
every `read` ran unasked, so the sensitive-path check never sees an Antigravity
read. A read outside the workspace was refused by the runtime's own
allowed-workspace check before any tool call was sent. `run_workflow` runs the
Python in its `Script` argument, which no command or path rule reads, and
`invoke_subagent` starts sub-agents whose own tool calls no capture has shown
asking (that session refused it). Crew refuses both as shell calls whose command
cannot be verified (`antigravity_call_is_unverifiable`). Enterprise policies that may auto-proceed some terminal tools were visible in the
runtime's source strings but were not driven against an enterprise account, so the
contribution must not describe them as accepted.
