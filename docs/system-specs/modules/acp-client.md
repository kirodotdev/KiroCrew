# ACP Client Module

## Overview

The primary ACP session transport path spans **five** entry modules: the legacy per-session client (`acp/client.py`, one subprocess per session), the multiplexed runtime (`acp/runtime.py`, one subprocess fanned out to N sessions), the per-session handle (`acp/session_handle.py`, one `sessionId` + queue + prompt/approve/reject loop), a shared dispatch parser (`acp/_dispatch.py`, frame-shaping/redaction helpers all paths route through; besides the tool-call metrics registry, their one process-wide write is the `spawn_sub_agents` report `spawn_call_receipts` keeps), and the session provider (`acp/session_provider.py`, `AcpSessionProvider` adapting an `AcpSessionHandle` to the `LLMProvider` ABC so runtime-backed sessions are interchangeable with `AcpClient`). All are JSON-RPC 2.0 over stdio for a registry-selected ACP harness, managing subprocess lifecycle, session initialization, prompt streaming, and tool permissions. Protocol constants live in `acp/types.py`; the complete backend and host-capability matrix is in [agent-host-contract.md](agent-host-contract.md#column-meaning).

The package itself (`acp/__init__.py`) imports none of these modules. Each name in its
`__all__` is read from `acp/client.py`, `acp/runtime.py` or `acp/types.py` on first
access, through a module `__getattr__`, and nothing is cached, so importing one ACP
module loads only what that module imports. `test/test_package_import_ratchet.py` holds
`import kiro_crew.acp` to the `kiro_crew` and `kiro_crew.acp` modules in a fresh
interpreter, so an eager import put back fails. It also fails when a fresh
`import kiro_crew.dashboard.state` loads `acp/client.py` or `acp/session_handle.py`: the
agent SDK's vocabulary modules (`agent_sdk/drivers/acp_vocab.py`, `acp_turn_vocab.py`)
read each name they re-export from the owner module that defines it, not through those
two.

Module-level code moved out of the two transports lives in the owner modules
below: `acp/runtime_start.py` serves the runtime alone, the six host adapters
serve the client alone, and the rest serve both.
`acp/client.py` and `acp/runtime.py` keep every moved name readable and patchable
under its old path: a moved name their own code reads and nothing patches is an
ordinary import, and every other moved name is forwarded, so a patch through the
old path lands on the owner, where the owner's own callers read it. The moved
process-tree and session-start helpers read the modules they probe with
(`platform_compat`, `sys`, `Path`, `subprocess`, `os`, `time`, `weakref`) and the
two session-handle names the start collector uses from the facade their code came
from, imported when the helper runs, so a rebinding on the old module still reaches
them. A moved exception class keeps `kiro_crew.acp.client` as its `__module__`, so
error chains and tracebacks still name the path callers import it from.

| Owner | Owns |
|---|---|
| `acp/transport_framing.py` | stdio JSON-RPC framing: the oversize-line drain, the no-progress bound on request, response and notification writes, and the failure-path stderr settle (`settle_drain`) |
| `acp/transport_errors.py` | the `AcpError` family and the reading of a harness failure: the sandbox and registration-throttle stderr classifiers, and the text and retry verdict `_format_acp_error` / `_raise_acp_error` produce, with the `auth_error_code` tag (the AWS exception name of a credential rejection, read from the raw frame through `classify_provider_error`, so a caller compares a code instead of the prose); a mirror facade over `acp/transport_errors_model.py` and `acp/transport_errors_classification.py` (`_facade_mirror`), so a patch of a name it shares with them, on `kiro_crew.acp.transport_errors` or forwarded there from `kiro_crew.acp.client`, reaches their code too |
| `acp/transport_errors_classification.py` | the provider-failure patterns the formatter and the retry verdict share (throttle, auth and session expiry, connection, the 5xx family, a spent usage limit, the structural refusals) and what is read off them: the retry verdict `_is_transient_raw_error`, `classify_provider_error`, and the stderr auth detector `is_auth_failure_output`, served through the `transport_errors` facade |
| `acp/oversized_request_errors.py` | the three refusals of a request too large to send (`_RE_OVERSIZED_REQUEST`, `_RE_ADAPTER_INPUT_TOO_LONG`, `_RE_REQUEST_SIZE_EXCEEDED`), read by `transport_errors` |
| `acp/plain_throttle_errors.py` | a provider's HTTP 429 relayed in plain words ("too many requests", "too many tokens", "rate-limited"), read only in its throttle form and never beside an explicit non-429 4xx status or a day-scale or spent-allowance word (`plain_word_throttle`), called by `transport_errors_classification._throttle_match` after it rules out auth and session expiry |
| `acp/malformed_request_errors.py` | the two refusals of a request the model service could not parse (`_RE_MALFORMED_REQUEST`, and the claude adapter's `is_adapter_invalid_json_body` with its user text), read by `transport_errors` |
| `acp/model_registry_errors.py` | the engine's model-list refusal (`ModelRegistryUnavailableError`) and its wording, read by `transport_errors` so it is never worded as an HTTP 5xx |
| `acp/user_rate_limit_errors.py` | Kiro's per-user request-rate limit (`USER_REQUEST_RATE_EXCEEDED`) and its wording, read by `transport_errors` so it carries no switch-model advice; the retry verdict stays the throttle's. It also records the time of the last per-user frame on Kiro CLI or KAS (`note_user_rate_limit`, written by `_raise_acp_error`), and `user_rate_limit_in_force` answers for the minute after it, which `agent_sdk/user_rate_limit_pause.py` reads to pause the dashboard's background title, tips and suggestions. `pace_user_rate_limit` reports each per-user frame to the request limit gate |
| `acp/request_limit_gate.py` | the one admission gate every Kiro `session/prompt` in the gateway passes (`admit`), fed by each per-user throttle (`note_throttle`): the shared cool-down, the learned cap on prompts in flight, the priority order and `resource_status`'s lines; see "Kiro request limit gate" |
| `acp/thinking_binding_errors.py` | the preserved-thinking signature refusal (`_is_thinking_binding_mismatch`) and its changed-`tools`-list reason (`_is_tools_list_refusal`), read by `transport_errors` |
| `acp/error_frames.py` | `raw_error_detail`, the redacted, bounded one-line rendering of the raw error frame kept on `AcpError.raw_detail` |
| `acp/runtime_models.py` | the advertised model catalog: `DEFAULT_MODEL`, `model_is_unusable`, `resolve_usable_model`, `resolve_pin_spelling`, `resolve_pin_spelling_on`, `pick_served_default`, the model-substitution advisory |
| `acp/runtime_process_tree.py` | descendant enumeration, child identity capture, the escaped-child sweep and RSS-tree measurement |
| `acp/runtime_start.py` | cold-start admission, `SessionStartGate` / `StartPermit`, `StartCollector` and the session-start timeouts |
| `acp/launch.py` | the launch tail both drivers hand their plan to (`launch`): pod bundle swap, scratch window, sandbox wrap with the host's credential mask, cgroup scope, the child's environment and the suspended spawn; plus what several per-process hosts share before it -- the Node-adapter and self-served binary ladders, the resolution-cache generation fence, the enforced-host preflight and the read-back child plumbing |
| `acp/launch_child_stop.py` | a shared scratch directory refused around a spawn: dropping it before the spawn (`_drop_a_refused_shared_scratch`), stopping a child that mounted it during the spawn (`_stop_child`, `_stop_a_child_that_mounted_a_refused_tree`) and moving a respawn's work directory out of it (`_leave_a_refused_scratch_cwd`); the mount admission the check before the spawn takes (`agent_scratch_trees.admit_mount`) and ends once the check after it passes, or on Windows right before the resume (`admitted_until_resume`), so a refusal written in between stops the child; `launch.py` is a mirror facade over it (`_facade_mirror`), so a patch of these names on `kiro_crew.acp.launch` reaches this module |
| `acp/npm_windows_shim.py` | the file an npm Windows bin shim launches (`_npm_windows_shim_target`); `acp/launch.py` binds it by import, and callers import it from there |
| `acp/spawn_env_record.py` | the one DEBUG `agent spawn env:` line `launch` writes before the process is created: `launcher_input_names`, the number of names the spawned command starts with (under a sandbox that is the launcher, whose own `scrub_env` adds and drops names before the host starts, so the host's count can differ; every other field is measured at the same point), how many names the gateway's scrub removed, how many `agent.env` and the driver's `extra_env` supplied, `launcher_input_path_entries`, the `PATH` entry count before the screen a descriptor-pinned spawn applies, and `set`/`absent` for a fixed watch list (`SystemRoot`, `WINDIR`, `ComSpec`, `PATHEXT`, `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, `AWS_PROFILE`; without case on Windows, and a proxy name in either case everywhere). Never a value, never another name |
| `acp/harness/{antigravity,claude,opencode,mimocode,goose,pi,deepseek,copilot,strands}.py` | one `ProcessAdapter` per host the client starts one process per session for (`process_adapter_for`): its binary resolution and caches, argv and labels, credential mask, gate sealing and routing read-back, and its additions to the child's environment. The client keeps the instance for the life of the process (`_process_adapter`, dropped by `_reset_state`), reads what its read-back found through `_harness_read_back` (a `HarnessReadBack`, empty when no adapter is kept), and asks it for the host's own `session/new` / `session/load` entries through `session_mcp_servers` (`_adapter_session_mcp_servers`) |
| `acp/harness/kas_spec_projection.py` | the spec a KAS session is handed (`resolve_projected_spec`, `mate_worker_projection`), the skill scope that spec gives it (`_skill_scope`) and the broker stubs it withdraws (`withdrawn_worker_stubs`, `muted_stubs`); `acp/harness/kas.py` binds each by import, and callers import them from there |

The shared launch tail also passes a centrally installed policy ceiling to ACP
harnesses that boot their own platform context, including KAS managed MCP
children. It sets `KIROCREW_POLICY_CACHE_ONLY=1` and the effective cache age
bound after the agent environment scrub, so the child resolves the gateway's
verified cache without inheriting the policy URL or request headers. The
sandbox shows that cache read-only on such a host
(`sandbox_tiers.enterprise_policy_cache_view`). A cache
that is missing, stale or invalid still fails closed in the child.
Kiro Crew's managed MCP declarations carry the same cache-only markers in their
server `env`, because some harnesses construct managed-server environments from
the declaration rather than forwarding the ACP process environment.

`AcpClient`'s own behaviour lives in `acp/client_*.py` owner modules, one
responsibility each. A member's body is a module-level function there whose first
parameter is `self` (annotated `AcpClient` for type checkers only), and the class
binds it by name under one comment header per owner (`set_model =
_client_model_selection.set_model`, `staticmethod(...)` for a static method). Every
member therefore stays an attribute of the one class, so a patch of a method on the
class or on an instance reaches every caller, an `AcpClient.__new__` build works, and
the session's state stays on the instance; each owner's docstring names the instance
fields its members write and read. A bound member's `__qualname__` and `__module__`
name its owner (nothing reads them), and its `self: AcpClient` annotation is there so
mypy checks the moved body: `AcpClient` is imported for type checkers only, so
`typing.get_type_hints` on a bound member needs it passed in (`localns`). A class an
owner defines keeps `kiro_crew.acp.client` as its `__module__`. `_CLIENT_OWNERS` lists
the owners lowest layer first: an owner imports only owners listed before it. Owners log under the `kiro_crew.acp.client`
logger, never import `acp/client.py` at run time, and read their globals in their own
namespaces: `acp/client.py` keeps binding every name it bound before, and a write
through it reaches every owner binding the same object (`kiro_crew._facade_mirror`).
`test/test_client_bindings.py` pins the member inventory, the binding and the reach.

A backend whose session contract differs gets a client class of its own:
`ClaudeAcpClient`, `GooseAcpClient`, `OpencodeAcpClient`, `DeepseekAcpClient` and
`MimocodeAcpClient` (`acp/client_{claude,goose,opencode,deepseek,mimocode}.py`) subclass `AcpClient` with
`serves=<backend>`, which `__init_subclass__` records in
`_client_class_by_backend`; `AcpClient.__new__` then builds that class for the
backend, so no caller names it. `AcpClient` declares each hook with the behaviour
every other backend keeps (`_harness_session_mcp_servers`,
`_refuse_harness_default_model`, `_defers_shell_permission` /
`_defer_shell_permission`, `_gate_tripwire_remedy`, `_unasked_call_tripwire_remedy`),
the subclass fills it from its
`acp/client_<backend>_session.py` owner, and `__new__` refuses to build a class that
lacks a hook its backend needs (settings seeding, session-mode read-back, shell
permission deferral).

| Client owner | Owns |
|---|---|
| `acp/client_timeouts.py` | every protocol timeout and turn budget of the direct client, the respawn backoff, and the resolution of a prompt's timeout from its ceiling or deadline |
| `acp/client_spawn_env.py` | a spawn before the process exists: kiro-cli and codex-acp binary resolution, the child's environment repair (the `SSH_AUTH_SOCK` and `KRB5CCNAME` pointers through `_resolve_spawn_env`, pod HOME remap, bundle swap, session identity), `finish_suspended_spawn` (its `before_resume` check kills a suspended child whose shared scratch admission was revoked, unresumed, with a transient `AcpError`) and the `_exit_origin` reading of how a child exited, the launch tools, and the workspace, `agent.env` and `--agent` argv staging |
| `acp/client_claude.py` | `ClaudeAcpClient`, the `AcpClient` subclass a claude-agent-acp session is built as (see above): its constructor fields, the three seed static methods, and the bindings of the claude owners below |
| `acp/client_claude_turn.py` | what only a claude prompt turn reads, bound on `ClaudeAcpClient`: its compaction notices and native `compaction_update`, the `_session/steering` floor, a turn whose only unfinished calls are background agents', and the debug line for an unhandled session update |
| `acp/claude_queued_steer.py` | a claude steer sent as a queued `session/prompt` when the adapter advertises `promptQueueing`: the turn goes on past its own `end_turn` or `max_tokens` answer until every steer it accepted is answered, and each steer is reported consumed once the turn has read it (its own `end_turn` answer, or the session's own cycle output after a hand-off; a receipt that rests on text waits until more output or the steer's own answer shows the text was no failed request's); an error answer to the last steer fails the turn, and an error that ends the turn first cancels the steers behind it; a steer is the turn's from its write, which the write lock refuses once the turn is over or stopped, so a Stop during the write never makes it look unwritten; a steer the turn took and did not report counts as a waiting message (`workflow_steer.note_unrun`), and is named in `held_steers_possibly_delivered`, or, when the turn shows that it ran no tool, in `held_steers_unsent`; only unanswered steers count toward the turn's bound; without the advertisement the `_session/steering` hold applies |
| `acp/client_claude_session.py` | the claude-agent-acp session contract `ClaudeAcpClient` binds: adapter version floors and the tested release with its install command, leaving a project-owned settings file out of the setting sources, the `_meta` envelope and Side Chat read-deny rules |
| `acp/client_claude_session_name.py` | the name of a claude session: reading what Crew calls it before the envelope is built, renaming the running session when its chat gets another title, and taking the answer nobody waits for |
| `acp/client_claude_starting_mode.py` | the claude starting-mode pin: reading back the mode a session started in, moving one that approves on its own (or a `dontAsk` that refuses Crew's asks) to `default` before its first prompt, and stopping the session when that move fails |
| `acp/client_claude_session_reissue.py` | re-issuing a claude session: the retry after a model substitution, then the enforced model list (managed, else the user's), the `session/new` that names the model, a `session/fork` at a message, and moving an inheriting session onto the model its adapter reports |
| `acp/client_claude_mode.py` | a claude session's requested `auto`: applying it after the pin and the startup model, following its mode reports, restoring an approving report read during start, stopping a settled session that reports a mode it may not hold, stopping a live approving process when an installed ceiling denies Trust, recording unsettled unasked calls, and naming what approved an unasked call |
| `acp/client_claude_mode_seams.py` | the `ClaudeAcpClient` overrides of the existing initialize-params, drain, frame-read, model-push and readiness seams that place those requested-mode steps while leaving the shared `AcpClient` paths unchanged, and of `session/new` and `rekey` for the session's name |
| `acp/client_opencode_session.py` | the opencode session contract (`OpencodeAcpClient`): holding a shell permission back until its command reaches the security cache, refusing a session left on opencode's hosted fall-back model (the text, in `acp/no_model_provider.py`, names the model picker first and the sign-in after it, with the sign-in, local-model and Terminal panel directions inside Telegram's 500-character cap), and its MCP array |
| `acp/client_deepseek_session.py` | the DeepSeek Harness session contract (`DeepseekAcpClient`, whose constructor holds the gate nonce and READ_ONLY proof the launch records): its MCP array and its gate tripwire remedy (`DEEPSEEK_GATE_TRIPWIRE_REMEDY`) |
| `acp/client_opencode.py`, `acp/client_deepseek.py`, `acp/client_mimocode.py` | `OpencodeAcpClient`, `DeepseekAcpClient` and `MimocodeAcpClient`, the `AcpClient` subclasses those sessions are built as, binding their session owners |
| `acp/client_mimocode_session.py` | the MiMo Code session contract (`MimocodeAcpClient`): refusing a session left on Xiaomi's hosted model with no sign-in before its first prompt (`acp/no_model_provider.py`), failing a turn whose model call returned nothing (`raise_if_empty_turn`, called from `_prompt_loop`), its deferred shell permission (`_defer_mimocode_shell_permission`, which `_prompt_loop` calls), and its unasked-call tripwire remedy (`MIMOCODE_UNASKED_CALL_TRIPWIRE_REMEDY`), the stop message's advice that names MiMo Code's own approval routes; every other armed harness, Google Antigravity included, keeps the plain "Start a new chat." |
| `acp/client_antigravity.py` | Google Antigravity checks on an `AcpClient` session: the verified-release pin at the handshake and its permission-mode checks |
| `acp/antigravity_new_file_ask.py` | Google Antigravity's allowed new-file ask carried to the step that writes the file under another id, for the unasked-call tripwire: the ask recorded at its permission frame, the step bound at its execution frame, both settled at the step's terminal frame |
| `acp/mimocode_repeated_result.py` | MiMo Code's second and later report of a finished tool call, told from a second run and dropped in `_prompt_loop`, before any card, hook, audit row or tripwire sees it |
| `acp/client_copilot.py` | GitHub Copilot CLI permission handling: the edit-target seed and its restore, the MCP-identity confirmation against the permission frame, and the handshake refusal of an unverified release |
| `acp/client_native_children.py` | Claude Code's native subagents on an `AcpClient` session (H16): the `subagent_update` announcements and the child session's re-addressed frames |
| `acp/client_claude_seed.py` | the `ClaudeAcpClient` session's `settings.local.json` seed: render, create, adopt, re-seed, share and retract |
| `acp/client_seed_ownership.py` | proving and handing back Crew's ownership of the seed on disk, bound on `ClaudeAcpClient`: bounded no-follow reads, move-aside and restore, settle, discard and release |
| `acp/client_model_selection.py` | the session's model: advertised list and entitlement re-probe, served-default correction, `set_model`, the config-option push ladder (`_push_model_via_effort_split`, `_is_config_value_rejection`) and effort levels |
| `acp/client_permissions.py` | permission requests and in-band tool restrictions: the permission event, approve and reject, the auto-approve identity gate, zero-tool and spec-disabled refusals, identity-drift refusals, the pi and DeepSeek tripwires and the dispatch to a client class's own mode tripwire, the unasked-call tripwire MiMo Code and Antigravity arm at spawn and the routing read-back |
| `acp/client_goose.py` | `GooseAcpClient`, the `AcpClient` subclass a goose session is built as, binding the owner below |
| `acp/client_goose_session.py` | the goose session contract `GooseAcpClient` binds: the permission-mode read-back off the `session/new` and `session/load` answers, the mid-session mode tripwire, the note of a goose release outside the verified range, and the session's MCP array |
| `acp/client_elicitation.py` | an MCP server's elicitation on this client: the parse-or-decline of a request on either wire, the decline without a consumer or on a text-only prompt API, `answer_elicitation` with its form validation, and the cancel of what is still pending at a turn boundary (see *MCP elicitation*) |
| `acp/client_mcp_array.py` | the session's `mcpServers` array: member mounts (all withheld on a spec that declares `"tools": []`), pooled broker stubs, the per-harness translations, the pi handoff, pruning of servers that cannot start, the MCP registration report and the spec's zero-tools answer |
| `acp/client_transport.py` | JSON-RPC over the child's stdio: request ids, bounded request and response writes, frame reads, waiting for a response while deferring other frames, draining notifications, and the idle reader between turns with its stdout claims |
| `acp/client_tool_events.py` | tool-call frames: text chunk, tool call, update and refinement extraction with their provenance caches, the ACP-layer SEL audit record, the Pre/PostToolUse hook fires and the tool results read back from kiro-cli's session JSONL |
| `acp/client_usage.py` | usage, metadata and compaction frames: usage and prompt-token updates, context-window metadata, codex inline compaction and `wait_for_compaction` (claude's is in `acp/client_claude_turn.py`) |
| `acp/client_turn_control.py` | a turn controlled from outside it: kiro, claude, goose and opencode steers, cancel, slash commands and the turn-state queries callers poll |
| `acp/client_start.py` | the session start: the spawn (kiro-cli's own arm, and every other host's plan through the launch tail both drivers share) and the name of its systemd scope, the scope admission wait before `initialize` (`_admit_scope`, with its helpers in `acp/scope_admission.py`), the `initialize` handshake and its params, new, loaded, forked and substituted sessions, and `ensure_ready` |
| `acp/client_turn.py` | the turn loop: sending the prompt, `_prompt_loop`, reading the prompt response, dispatching and processing frames, `send_message`, `send_message_stream`, `stream_events` and `stream_unsolicited`, the tool-interrupted marker, OpenCode's deferred shell permission and the liveness consult |
| `acp/client_new_conversation_base.py` | a fresh conversation on the live process for the base client: `new_conversation` for a member of `ACP_BACKENDS_CLIENT_NEW_CONVERSATION` on `AcpClient` (kiro) opens a new session through every start step but `initialize`, then ends the old one with the harness's teardown verb (`_kiro.dev/session/terminate`) and deletes that session's kiro-cli transcript; outside the set it raises `NotImplementedError` |
| `acp/client_new_conversation.py` | a fresh conversation on the live process: `new_conversation` for `ClaudeAcpClient` (claude) closes the old session and sets a new one up as a cold start does (see claude-code-provider, *A fresh conversation on the live adapter*) |
| `acp/disposed_session.py` | not a member owner: the per-harness texts that mean a session's backend was disposed in a live process, and the two answers `_prompt_loop` takes from it (see *A session the harness disposed*) |
| `acp/claude_background_calls.py` | not a member owner: on the claude backend, the `incomplete_tool_call` prompt error that names only background agents' calls, found in the session's subagent transcripts, which `_prompt_loop` ends as `end_turn` (see claude-code-provider, *A turn that ends while background agents' calls run*) |
| `acp/plan_checklist.py` | not a member owner: on a backend in `ACP_BACKENDS_PLAN_CHECKLIST` (claude, codex), the `plan` update read as a read-only checklist (see *Claude's checklist, notices and mode changes*) |
| `acp/compaction_summary.py` | not a member owner: on a backend in `ACP_BACKENDS_COMPACTION_SUMMARY` (claude), a native compaction's summary, the `completed` event's title (see *Native adapter compaction lifecycle*) |
| `acp/raw_sdk_tasks.py` | not a member owner: on a backend in `ACP_BACKENDS_RAW_SDK_TASKS` (claude), Claude Code's `_claude/sdkMessage` task and retry messages, which `_read_message` reads into `AcpClient._raw_sdk` (`take`) and returns to no caller, so they move no activity clock or deadline; only a dashboard chat turn draws what they made, Workflow cards through `acp/raw_sdk_workflow_cards.py` (see claude-code-provider, *Claude Code's background tasks, Workflow agents and retries*) |
| `acp/workflow_steer.py` | not a member owner: on a backend in `ACP_BACKENDS_RAW_SDK_TASKS` (claude), whether a person's message can reach Claude while a Workflow's agents work, for `AcpClient` and `AcpSessionHandle` alike: which open calls are Claude's own, and when an agent-started turn ends for a waiting message or a Stop (see claude-code-provider, *A message sent while a Workflow's agents work*) |
| `acp/harness_notices.py` | not a member owner: on a backend in `ACP_BACKENDS_HARNESS_NOTICES` (claude), a `notice` and a mode-changing `current_mode_update` read as notices (see *Claude's checklist, notices and mode changes*) |
| `acp/read_path_arg.py` | not a member owner: on a backend in `ACP_BACKENDS_READ_PATH_ARG` (claude, antigravity: its `view_file` is a `read` call with `rawInput.file_path`), the argument a `read` call names its file in (`file_path`, set as `AcpEvent.read_path_arg`), for the row's image thumbnails (see claude-code-provider, *Images Claude reads*) |
| `acp/relaunch_reload.py` | not a member owner: relaunching a live client's process and loading the same session in it, and the MCP mark a relaunch-reload harness applies at its next turn boundary (see *An MCP change applied by relaunch*) |
| `acp/request_limit_admission.py` | not a member owner: the decorators `send_message` and `stream_events` take to hold each prompt at the Kiro request limit gate (`gated_send`, `gated_stream`); an aborted wait sends nothing; see "Kiro request limit gate" |
| `acp/kas_wait_notices.py` | not a member owner: the engine's `_kiro/system/notify` line that says it waits to send a limited request again (`read_wait_notice`), counted once a frame by the reader loop (`count_wait`) and yielded to a turn as a notice event (`wait_event`); see "Kiro request limit gate" |
| `acp/client_class.py` | the class statement: the constructor, the properties, the class defaults, the member table that binds every owner's members, and the members that stay class-resident |
| `acp/client_lifecycle.py` | the child after it is spawned: the stderr drain, process-tree tracking, kill, failed-start classification, state reset, the workspace and sandbox discards, re-binding a live process, and shutdown |

The class statement sets `__module__ = "kiro_crew.acp.client"`, so reprs, pickles and
`typing.get_type_hints` name the facade, and `acp/client.py` re-exports it:
`kiro_crew.acp.client.AcpClient` is the same class object, and a patch of it reaches
the class's own code. The class keeps `is_process_alive` (the pid-reader ratchet counts
its name). `ClaudeAcpClient` keeps the three seed static methods that read the `ClaudeAcpClient`
global (`_settings_path_holds`, `_claim_pathname_if_ours`,
`_restore_aside_without_clobber`). The class homes of `AcpRuntime` and `AcpSessionHandle` are below. `acp/client.py`
keeps `_mise_which` (the spawn audit keys it on this path) and the compatibility facade.
`_resolve_ssh_auth_sock` and `_resolve_spawn_env` live in `acp/client_spawn_env.py`, and
`acp/client.py` re-exports both. The session start imports `_resolve_spawn_env` from that
owner, so it is bound in a process that never imports the facade, and an owner still
never imports the facade; a patch through `kiro_crew.acp.client` reaches both readers
through the mirror. No owner declares a name for the facade to fill, and the facade
assigns no attribute of another module (`test_client_bindings.py` scans for both).

`AcpSessionHandle`'s behaviour lives in `acp/session_handle_*.py` owner modules the
same way, one responsibility each. A member's body is a module-level function there whose
first parameter is `self` (annotated `AcpSessionHandle` for type checkers only), and the
class binds it by name in one block above `__init__`, one comment header per owner. The
constructor, the properties and the `_last_steer_monotonic` class default stay in the
class, and the handle's state stays on the instance, so a patch of a method on the class
(also when spelled through `kiro_crew.acp.runtime.AcpSessionHandle`) or on an instance, an
`AcpSessionHandle.__new__` build and an unbound `AcpSessionHandle.<member>(stub, ...)` call
all reach the one function; each owner's docstring names the instance fields its members
write and read. `own_methods` names each bound function after its class attribute, so its
`__qualname__` (what a coroutine's and a task's repr print) and `inspect.signature` read as
before the move, and only its `__module__` names the owner. The runtime exception family
keeps `kiro_crew.acp.session_handle` as its `__module__`, so error chains name the path
callers import it from; `AcpRuntimeProtocol` and `WatchdogSettings` keep their owner's,
which nothing reads. `_SESSION_HANDLE_OWNERS` lists the owners lowest layer first: an owner
imports only owners listed before it. Owners log under the `kiro_crew.acp.session_handle`
logger and never import `acp/session_handle.py` at run time. The facade keeps binding every
name it bound before -- its own unused imports are exempt from flake8's F401, and a frozen
import inventory stands in for that check -- serves the moved private names nothing outside
the family reads, and a write through it reaches every owner binding the same object
(`kiro_crew._facade_mirror`). `test/test_session_handle_bindings.py` pins the member
inventory, the binding, the reach and the import inventory.

| Session-handle owner | Owns |
|---|---|
| `acp/session_handle_agent_turns.py` | turns the agent starts on its own after the dashboard's turn ended (a background command's task notification, a background agent's permission request), told to the handle by its queue (`AgentTurnQueue`) |
| `acp/session_handle_harness_surfaces.py` | the claude-agent-acp surfaces a shared-runtime session shows: adapter notices, mode changes and the `plan` checklist, read through the same readers `AcpClient` uses |
| `acp/session_handle_runtime_contract.py` | the contract between a handle and its runtime: the `AcpRuntimeError` family (`AcpRuntimeDead`, `AcpRequestTimeout`, ...) and `AcpRuntimeProtocol`, the interface the handle needs from `AcpRuntime` |
| `acp/session_handle_watchdog.py` | the per-session stale/stall watchdog: `WatchdogSettings` and `_load_watchdog_settings`, the turn park clocks, the liveness-oracle consult, the WORKING deferral log and metric, the stalled-tool end and the input-wait status |
| `acp/session_handle_tool_silence.py` | the per-call silence timer: each dispatched call's class, the frames and heartbeats that restart it, the calls a native sub-agent has open, which hold its parent's sub-agent call, the model's next step that retires a call's timer, a sub-agent call whose sub-agent the session cannot see, a Kiro Crew call on a handle no keepalive reaches, and the call past its bound |
| `acp/session_handle_mcp_ask.py` | the sign-in a person asks for by naming a server: which words name one (`text_names_mcp_server`), the turn's held ask, and the offer to the runtime, made again when the last re-attempt that held it off ends |
| `acp/session_handle_mcp.py` | the session's MCP servers: the launch roster the liveness oracle attributes a tool by (`mcp_launch_roster`, `record_mcp_launches`), the init drain, the readiness wait, OAuth requests, which servers need a sign-in and the probe that finds one, and the failed-server reattempt |
| `acp/session_handle_kas.py` | what KAS speaks beyond ACP on a session: its hooks requests (list, session start, execute), the checkpoint rewind of an unanswered prompt (`discard_unanswered_prompt`), and its own session-update discriminants (mode, session info) |
| `acp/session_handle_native_children.py` | harness-native child sessions (H16): the KAS sub-agent roster and child chunks, child-session bookkeeping, the resume refusal and the uncharged report |
| `acp/session_handle_claude_children.py` | Claude Code's Agent-tool children on a shared-runtime session: the child frames the runtime's reader routes to the announcing session (`runtime_frame_accounting._note_announced_child`), read on the handle |
| `acp/session_handle_model_selection.py` | the session's model: the advertised list and its parsers (`parse_advertised_models`, `models_from_config_options`, ...), its storage with the session config and read-path revalidation, mode, model and effort selection through the backend's own verbs, the served-default backfill, and `apply_configured_model`, the one function that puts a starting session on its configured model (a runtime's own first session and a sub-agent's session on its parent's runtime both call it) |
| `acp/session_handle_steering.py` | steering a live turn: `steer`, the codex steering-request protocol, settling abandoned answers, the injected, proven and denied steer bookkeeping the dispatch loop reads, and the claude steers a frame proves read (`read_steers`), which the loop reports as `EVENT_STEER_CONSUMED` ahead of that frame's events |
| `acp/session_handle_lifecycle.py` | the session outside its turn loop: awaited control requests and slash commands, cancel, death attribution, `destroy` and transcript cleanup |
| `acp/session_handle_compaction.py` | compaction on every backend (`compact`, the KAS compaction verb, codex and claude inline compaction, `wait_for_compaction`) and the usage and metadata frames it is measured by |
| `acp/session_handle_permissions.py` | permission requests and in-band refusals: the permission event, approve and reject, the zero-tool deny and its session-start notice, the spec-disabled deny and tripwire, the unidentifiable, unreadable and unretained MCP identity refusals, the reject audit (`_audit_handle_reject`) and session permission routing |
| `acp/session_handle_elicitation.py` | an MCP server's elicitation on the multiplexed handle: the same parse-or-decline, consumer gate, `answer_elicitation` and pending cancel as `client_elicitation.py`, over the shared runtime's `send_response` |
| `acp/session_handle_updates.py` | `session/update` frames as `AcpEvent` values: tool calls and the per-tool-call caches they keep, child-tool frames and structured status frames |
| `acp/session_handle_turn.py` | one turn end to end: `prompt`, `stream_command`, the per-turn reset and pre-turn drain in `_run_turn`, the abandoned-turn close and `wait_turn_done` |
| `acp/session_handle_class.py` | the class statement: the constructor, the properties, the class default, the member table that binds every owner's members, and the `_MEMBER_OWNERS` set it passes to `own_methods` (`_facade_bindings.py`) |
| `acp/session_handle_dispatch.py` | the per-turn event loop `_dispatch_events`: it reads the session queue, routes each frame and runs the in-band watchdog arm |

The class statement sets `__module__ = "kiro_crew.acp.session_handle"`, so reprs, pickles
and `typing.get_type_hints` on the class name the facade, and `acp/session_handle.py`
re-exports it: `kiro_crew.acp.session_handle.AcpSessionHandle` and
`kiro_crew.acp.runtime.AcpSessionHandle` are the same class object, and a patch of a member on
it reaches every caller. `inspect.getsource(AcpSessionHandle)` does not find the class through
that module name; read a member's source, or `acp/session_handle_class.py`. `own_methods`
renames its members there. `acp/session_handle.py` keeps only the compatibility facade. New
`AcpSessionHandle` behaviour goes to the owner whose row names its responsibility, bound in the
class (`acp/session_handle_class.py`) under that owner's header.

New module-level code goes to the owner whose row above names its
responsibility, not to `acp/client.py` or `acp/runtime.py`: stdio framing and
write bounds to `acp/transport_framing.py`; an `AcpError` subclass, or a
classifier that reads a harness failure into one, to `acp/transport_errors.py`; a
provider-failure pattern, or a verdict read off those patterns, to
`acp/transport_errors_classification.py`;
model-catalog rules to `acp/runtime_models.py`; process-tree inspection to
`acp/runtime_process_tree.py`; session-start admission to
`acp/runtime_start.py`; a step of the launch both drivers take to `acp/launch.py`;
one host's launch knowledge to that host's adapter under `acp/harness/`. A moved
name a test patches through its facade is
forwarded in `_EXPORTS_BY_OWNER`, which `test_acp_refactor_facade.py` pins. New
`AcpClient` behaviour goes to the client owner whose row names its responsibility,
bound in the class (`acp/client_class.py`) under that owner's header, and a new timeout or turn budget to
`acp/client_timeouts.py`.

`AcpRuntime`'s behaviour moves into `acp/runtime_*.py` owner modules the same way, one
responsibility each. A member's body is a module-level function there whose first parameter
is `self` (annotated `AcpRuntime` for type checkers only), and the class binds it by name in
one block above `__init__`, one comment header per owner. The constructor, the properties and
the class constants stay in the class, and the runtime's state stays on the instance, so a
patch of a method on the class or on an instance, an `AcpRuntime.__new__` build and an unbound
`AcpRuntime.<member>(stub, ...)` call all reach the one function; each owner's docstring names
the instance fields its members write and read. `own_methods` names each bound function after
its class attribute, so its `__qualname__` (what a coroutine's and a task's repr print) and
`inspect.signature` read as before the move, and only its `__module__` names the owner. An
exception class an owner defines keeps `kiro_crew.acp.runtime` as its `__module__`, so error
chains name the path callers import it from; `_MirroredSessionMcp` and `_PendingRequests` keep
their owner's, which nothing reads. The class statement is `acp/runtime_class.py`, which
`acp/runtime.py` re-exports with `kiro_crew.acp.runtime` as its `__module__`, so
`inspect.getsource(AcpRuntime)` does not find the class through that module name: read a
member's source, or `acp/runtime_class.py`. `_RUNTIME_OWNERS` lists the owners lowest layer
first: an owner imports only owners listed before it. Owners log under the
`kiro_crew.acp.runtime` logger and never import
`acp/runtime.py` at run time. The facade keeps binding every name it bound before -- its own
unused imports are exempt from flake8's F401, and an import check stands in for it: each
import is a name the facade bound before, its mirror glue, a name an owner defines, or a name
the facade's or an owner's code reads -- keeps forwarding the names in `_EXPORTS_BY_OWNER` to
their owners, and a write through it reaches every owner binding the same object
(`kiro_crew._facade_mirror`). `test/test_runtime_bindings.py` pins the member inventory, the
binding, the reach and the import check. New `AcpRuntime` behaviour goes to the owner whose row
names its responsibility, bound in the class under that owner's header.

| Runtime owner | Owns |
|---|---|
| `acp/runtime_tree_kill.py` | the runtime's process tree and its teardown: proving the root is still the process it spawned, recording its descendants, signalling the tree, and `kill` with its reap and the release of what the process held, the root's stdin pipe included |
| `acp/runtime_spawn_launch.py` | launching the child and making it a runtime: the harness spawn plan and the spawn agent's projected spec, the sandboxed launch tail (`_launch_tools`, the retrying spawn factory, the private-state seed), the child's environment repair before the scrub (`KRB5CCNAME`, and `SSH_AUTH_SOCK` through `resolve_ssh_auth_sock` when the wrap's verdict forwards the socket, as `_resolve_spawn_env` repairs it for a client), the systemd scope admission wait before `initialize` (`_admit_scope`, with its helpers in `acp/scope_admission.py`), the `initialize` handshake with the client capabilities it declares, and the failed-start guard that reaps what a broken start left |
| `acp/runtime_spawn_entry.py` | `spawn` under the cold-start admission, the one re-derive retry after a stale spawn spec, and the revive of a runtime whose start failed |
| `acp/runtime_session_setup.py` | what `session/new` and `session/load` are built from and checked against: the working directory, the MCP server array (the mirrored projection, the stub session, the pooled and unpooled control planes, the member panel), KAS custom agents, the derived-spec and member-projection checks, the unresolved-reference guard, the session-open mount check, the start budget and the copy of the native launch sources |
| `acp/runtime_session_create.py` | `session/new` end to end: `create_session`, the collector hand-off of a start that outlives its budget and the late-session teardown, the finish every answered start shares, and the entitlement probe session |
| `acp/runtime_session_load.py` | `session/load` end to end: resuming a prior session and waiting for its managed MCP servers |
| `acp/runtime_session_registry.py` | the sessions this runtime holds and how each one leaves: init frames staged before a session id is known, the start-stall MCP diagnostics, turn-active marks, and terminate and unregister |
| `acp/runtime_mode_activation.py` | putting a started session on its agent: the bracketed `session/set_mode` with its skill-view aliases and the one-at-a-time projection generation, the spawn-agent checks, and the model an agent switch selected |
| `acp/runtime_wire.py` | JSON-RPC over the child's stdin: requests, notifications, responses and errors under the one write lock and the no-progress bound, the answer futures, and the awaited control-plane request (`_send_and_await`) |
| `acp/runtime_liveness.py` | whether the runtime is alive, busy, dead or due to recycle: the exit watch, the stderr drain and its latches, death attribution and its summary, reap tracking, session occupancy and the age and RSS staleness checks |
| `acp/runtime_host_requests.py` | requests the agent sends this host that no session turn answers: permission requests for unregistered sessions (bounded off-loop answers and their audit), the host credential callback, MCP sign-in and re-attempt, the consent URL, the engine's MCP secret store (`_kiro/secret/*`), and ownerless requests |
| `acp/runtime_frame_accounting.py` | what the reader drops or truncates, counted instead of logged per frame: the backend subagent roster and its overflow episodes, whether a roster child's frames reach a session (`routes_roster_children_to`) and how many frames naming a session reached none (`unrouted_child_frames`), and the unroutable-frame drop summaries |
| `acp/runtime_reader_loop.py` | the single stdout reader: routing every frame by id and sessionId, the host's notification aliases, oversize-frame recovery, and the error an awaited request fails with |
| `acp/frame_payload_sharing.py` | `RepeatedPayloads`: before a frame is queued for a session, the tool, prompt and resource lists of a `_kiro/mcp/status` entry and the `configOptions` of a `config_option_update` are pointed at an equal list the runtime already holds |
| `acp/runtime_remote_workspace.py` | a remote session's workspace: built-in file and shell tools giving way to its server |
| `acp/runtime_class.py` | the class statement: the constructor, the properties, the class constants, the field declarations, the binding block and the `_MEMBER_OWNERS` set it passes to `own_methods`; `acp/runtime.py` re-exports the class, which keeps that module as its `__module__` |

`acp/_dispatch.py`, the dispatch parser both transports share, is a mirror facade over
the owners in `acp/_dispatch_parts/`. It keeps the session handshake -- the request shapes
both transports send (`build_session_new_params`, `set_mode_params`, `set_model_params`),
the initialize and `session/new` readers (`agent_version_from_init`,
`parse_session_modes`, `advertised_mode_origin`) and the read loops' yield budget
(`DRAIN_YIELD_AFTER_S`) -- the per-turn metadata, refusal and usage parsers, and
`classify_notification`. Each other responsibility has the owner below, and an owner
imports only the owners above it in this table, never the facade. Every name stays readable and patchable as
`kiro_crew.acp._dispatch.<name>`: a patch through the facade reaches every owner that
binds the name (`kiro_crew._facade_mirror`), and the owners log under the
`kiro_crew.acp._dispatch` logger. `test/test__dispatch_facade.py` pins the owner set,
the layer order and the reach. New frame-shaping code goes to the dispatch owner whose
row names its responsibility, and a new request shape or turn-metadata parser to
`acp/_dispatch.py` itself.

| Dispatch owner | Owns |
|---|---|
| `acp/_dispatch_parts/tool_call_identity.py` | which tool a `tool_call` frame names: the shell-kind test, `classify_tool_call`'s transport-aware `ToolCallIdentity` verdict, the bounded harness tool ids and the harness-authored `_meta` identity channels |
| `acp/_dispatch_parts/surfaced_text.py` | text made safe and readable before it is surfaced: the one redaction policy (`redact_text`, length-safe backend ids), the unified edit diff, the pill title and purpose line, and the JSON encode that degrades instead of raising |
| `acp/_dispatch_parts/tool_call_provenance.py` | the per-turn tool-call provenance caches: their scoped key, caps, overflow record and admission, the release at a terminal status, and the liveness keys (`liveness_key`, `InFlightIdSet`) |
| `acp/_dispatch_parts/adapter_signals.py` | claude-agent-acp and codex-acp signals that ride ordinary frames: compaction notices, adapter-written errors, background-launch records and codex compaction updates |
| `acp/_dispatch_parts/tool_result_events.py` | a `tool_call_update`'s output as `EVENT_TOOL_RESULT`, and whether a `tool_call` is its call's result too (`settles_on_arrival`, `ACP_BACKENDS_SETTLED_TOOL_CALL`): content and `rawOutput` text, the unrenderable-content diagnostic, the output measure, the `todo_list` snapshot and the `kirocrew-core` `spawn_sub_agents` report (`note_spawn_call_receipt`, the sub-agent spec's inline-collection section) |
| `acp/_dispatch_parts/permission_requests.py` | a `session/request_permission` as `EVENT_PERMISSION_REQUEST`: option kinds and the least-destructive reject, the gate-extension envelope and the Strands owner classification (`strands_envelope_identity`), MCP identity and approval, the Tool Search envelope read (`_workspace_call_arguments`, unwrapped only when `tool_id` is one of `session_directive.deferred_tool_ids` for the identified call), KAS consent and `build_permission_event` |
| `acp/_dispatch_parts/session_update_parser.py` | the `session/update` parser: chunk text and message ids, the `tool_call` and refinement builders, and `parse_session_update` (`spawn_receipts`: True only for a kiro-cli session's own routed frames; a settled `tool_call` yields its start and its result) |

`acp/liveness.py`, the per-session liveness oracle, keeps `LivenessOracle`, the
offloaded-consult guard (`consult_offloaded`, `ConsultFutureHolder`,
`OFFLOADED_CONSULT_TIMEOUT_SECS`) and the module docstring that carries the platform
evidence matrix, and re-exports every name its owners define, so callers keep importing
them as `kiro_crew.acp.liveness.<name>`. It is a plain facade: the names tests patch
through it (`process_start_boot_secs`, `select_darwin_backend`) are read by the oracle as
its own globals and by no owner, and an owner imports only the owners above it in this
table, never the facade. The family logs under the `kiro_crew.acp.liveness` logger.
`test/test_liveness_facade.py` pins the reach, the layer order and the logger. New oracle
logic goes to `acp/liveness.py`, and a new verdict, tag, tunable, process reader, command
reader, interactive rule, tool-call field or cleanup gate to the owner whose row names it.

| Liveness owner | Owns |
|---|---|
| `acp/liveness_evidence.py` | the oracle's vocabulary: the `VERDICT_*` verdicts, the `EVIDENCE_*` tags and the contract tunables its probes read |
| `acp/liveness_proc.py` | the process-tree readers: the `/proc` helpers, `steady_now`, and the darwin `LibprocBackend` that `select_darwin_backend` picks on a host without procfs |
| `acp/liveness_command.py` | the cached command text: its retention bound (`MAX_RETAINED_*`, `bounded_command_text`) and the readers that recognise what it started (`match_fragment`, `first_program`, `parse_wait_seconds`, and `launch_matches` over a `LaunchRoster`) |
| `acp/liveness_interactive.py` | interactive-command classification: the program tables, `InteractiveClassification`, `classify_interactive_command` and `non_interactive_hint` |
| `acp/liveness_tool_state.py` | the in-flight tool call: `ToolCallState`, the `InFlightToolTracker` hand-off rule and `wait_tool_verdict` |
| `acp/liveness_cleanup.py` | tool-stall signal authority: `_ShellCleanupMixin` (the oracle's base), the exclusive-tenancy probe, the harness lineage proof `_CleanupLineage` and `stalled_shell_tree`; it reads process identities as `platform_compat.get_process_start_id`, so a test patches that one seam |

## Detach-only teardown

`TeardownPolicy.local_only` is a harness seam no served host sets: a host that
did would have `terminate_session` unregister without sending its delete verb,
except for a session no caller holds a handle for (a `session/new` whose local
setup refuses before `_finish_create_session` returns, a late `session/new`
answer no one adopts, the entitlement probe's own session:
`AcpRuntime._unclaimed_new_sessions`). The reader asks
`holds_replayed_permission`, and an unroutable permission's answer comes from
`unroutable_permission`; every served host answers both as if they did not
exist, so the runtime tests no harness identity (harness-parity H13). Kiro Cloud
Sessions, the one host that used them, was removed (providers.md).

## Native skill startup views

`acp/skill_projection.py` is a mirror facade over the owners in
`acp/skill_projection_parts/`: every name stays readable and patchable as
`kiro_crew.acp.skill_projection.<name>`, a patch through the facade reaches every
owner that binds the name (`kiro_crew._facade_mirror`), the owners log under the
`kiro_crew.acp.skill_projection` logger, and an exception class an owner defines keeps
the facade as its `__module__`. An owner imports only the owners above it in this
table, never the facade; `test/test_skill_projection_facade.py` pins the owner set,
the layer order and the reach. New projection code goes to the owner whose row names
its responsibility.

| Projection owner | Owns |
|---|---|
| `acp/skill_projection_parts/side_files.py` | the side files under this data home and the protocol over them: their layout, the alias-name shape, the bounded publication lock and its two timeouts, the per-process leases with their liveness scan, and the identity-checked unlinks |
| `acp/skill_projection_parts/inheritance_overlay.py` | Crew's overlay on `chat.disableInheritingDefaultResources` in a workspace `cli.json`: its keys, the settings read, the recorded preference behind `inherits_default_resources` and the rollback |
| `acp/skill_projection_parts/view_publication.py` | what a view hands kiro-cli beyond its authored spec (the bounded display text, the search tool) and the in-place rewrite that makes kiro-cli reload it (`announce_alias`) |
| `acp/skill_projection_parts/view_ownership.py` | which views are this data home's: ownership records, the home tag, the view identity and digest, sidecar and metadata reads, and whether a published copy is current |
| `acp/skill_projection_parts/view_sources.py` | which agent a skill-view name projects: the in-process map, the view ledger, the sidecar fallback and the resolvers that raise `RetiredSkillView` |
| `acp/skill_projection_parts/native_projection.py` | the prepared `NativeSkillProjection` and the registry of live projections a prune must keep |
| `acp/skill_projection_parts/alias_reclaim.py` | reclaiming unused views and their residue (the per-spawn, end-of-projection and boot prunes and the orphan sweeps) and the read-only censuses the doctor reports |
| `acp/skill_projection_parts/preparation.py` | `prepare_native_skill_projection` and its view-count ceiling fallback, and `next_spawn_projects_skill_view`, the same spawn-time admission decision read without its warning, prune or lock, for the doctor |

Native CLI launches prepare a `skill_projection` after the existing spec freshness
check. The alias preserves the prompt, approval policy and non-skill resources,
while Crew retains the authored skill mapping for scoped discovery. A workspace
CLI overlay suppresses implicit native resource inheritance; explicit steering and
AGENTS.md resources preserve enabled inheritance. Aliases are excluded from Crew's
agent roster, translated on `session/set_mode`, and normalized in incoming mode and
agent-name fields. The original agent name remains the Crew session identity.
Both the direct client and multiplexed runtime apply the same preparation.
KAS takes none of this (no view, no `cli.json`): it holds a session to the same
skill set with `skill` deny rules in the projected agent's `permissions`
([memory-skills-hooks.md](memory-skills-hooks.md), KAS skill scope).
Projection defaults to enabled. Set `agent.native_skill_projection: false` in
`config.json`, or `KIROCREW_NATIVE_SKILL_PROJECTION=0` in the Crew process
environment, and restart Crew's native sessions to roll back to authored native
agents. The environment variable wins over a config value of `true`. A config
file with bad JSON loads with the key at its default; a config load that raises
disables projection, as `mcp_gateway.apps_enabled` does (`_projection_enabled`). Disabled launches restore the Crew-owned inheritance
overlay before spawning and bypass alias translation and projected search
requirements. A spawn-time ceiling takes the same fallback automatically: when
the agents directory already holds `skill_view_ceiling` or more
`kirocrew-skill-view-*.json` files -- the larger of
`SKILL_VIEW_PROJECTION_CEILING` (128) and two per authored agent spec in the
directory, the same sizing the doctor's backlog warning uses -- a fresh preparation stops minting new views
and runs the authored agent, so a regression that reopens the leak cannot deepen
it. The count is the raw total of alias files, including those another Crew home
sharing the agents directory wrote, because kiro-cli reads every one at startup
regardless of owner; the doctor names the foreign-home case and its move remedy.
The ceiling gates only the spawn-time path (preparation that did not specify
`enabled`); an explicit `enabled=True` -- the warm `set_mode` refresh of an
already-projected live session -- is always honored so the ceiling never aborts a
running session, which means a session that began below the ceiling keeps
refreshing its own view. On the ceiling-tripped fallback the existing per-spawn
prune still runs, so this home's own backlog can drain back below the ceiling
without a restart; the disable path (either switch) does not
prune. Existing governance, sandbox and signed-session identity checks
still apply. The switch is latched at spawn; mode changes in a running projected
process keep projection enabled until restart. Rollback restores native skill
metadata enumeration, so the bounded native startup guarantee no longer applies.
The new alias integration has fixture coverage; an end-to-end native CLI probe
remains outstanding. The enabled default is an explicit rollout decision.
Mapped agents and the default `kirocrew` agent expose the single
`@kirocrew-core/skill_search` tool when the authored tool list does not already
include it. Unmapped custom agents gain no tools or servers and have an empty
discovery scope. The added tool uses the managed server declaration without
adding auto-approval. Native `/agent` mutations are refused with a pointer to Crew's
agent selector, which updates both the native mode and Crew's template binding.
A typed `/agent <name>` never reaches that refusal on Crew's own surfaces: the
dashboard composer, the chat runner (split pane and linked channel threads), a
Slack thread, the text-command channels (Webex, Discord, Teams, Feishu, via
`handle_channel_agent_command` / `ChannelAgentPicks`) and Telegram's button picker
(via the same `switch_channel_agent` step) each switch through Crew instead
(`agent_switch_command.py`; the runner and the picker's route share
`chat_handlers.switch_slot_agent`).
Read-only native agent listing/schema commands remain available. Mode activation
refreshes the view inside the existing derived-spec freshness bracket.
The reserved core server's command and environment are pinned to the managed
declaration. Every other reserved `kirocrew-*` stdio entry the view carries keeps
its own keys but launches the managed `command` and `args`
(`managed_mcp_spec_entry(name, include_opt_in=True)`, applied by
`agent.with_managed_launch`): kiro-cli mounts a view entry as written wherever no
per-session element replaces it (the direct client, or a `timeout` that withholds
the element), so a spec copied from `kirocrew.json` would otherwise start the
payload an upgrade has since removed. The authored spec is never rewritten.
Explicit search exclusions disable that agent's projected view with an
actionable error. The reserved server's `disabled` must be a boolean and
`disabledTools` a list of strings; null or malformed values fail only that agent
with an actionable error instead of aborting preparation of healthy agents.
Shared runtimes derive session control-plane elements from the
prepared view, then attach the existing signed session token. An existing broker
element wins. Whether the `kirocrew-core` element can be mounted at all is one
question with one predicate, `session_mcp.native_mount_withholding`, asked over
the source set `session_mcp.native_settings_sources` returns: the agent's own
`kirocrew-core` entry, the global `~/.kiro/settings/mcp.json` the dashboard's
tool toggle writes, and the project's `.kiro/settings/mcp.json`. The two
readers split the sources by what each one is. The projection judges the spec
entry at preparation, as authored and before the managed launch replaces it (the
replacement carries only the keys a per-session element can express, so a `type`
or a key the element cannot carry would otherwise vanish unjudged): a restriction
authored there is static for the view's life and refuses that agent's projected
view, naming the spec and the restriction. The settings files are judged at
every session start, because they outlive a spawn and are shared by every agent
of the process, and the mount is their ONE reader: `kiro_control_plane_servers`
reads them once at `session/new` and `session/load`, judges every granted
identity-bound server -- a name a broker stub already carries included, since the
stub carries a kiro-cli-only restriction no better than the element does -- and
returns the array together with the verdicts it withheld on
(`NativeControlPlaneMount`). For a projected search agent whose element the mount
did not produce, the shared runtime refuses that one session on THAT verdict,
with a sentence naming the file, the restriction and the way back (the
dashboard's MCP tab for a toggle); it reads nothing again, because a second read
is the window in which a toggle undone in between answers "allowed" and the
session falls to the generic guard naming the wrong file. The spawn stands, the
other agents' sessions stand, and a toggle undone restores the next session
without a respawn. A broker stub is not a source: its overlay is written once
from the spec and the global file as they were, so a stub written before a toggle
is exactly what the toggle cannot have reached; the files are judged before it is
accepted. Agents outside the projection take the stub path as the mount leaves
it. The direct client (`AcpClient`) mounts no per-session element at all: one
process serves one session, the identity rides the process environment, and
kiro-cli mounts `kirocrew-core` natively from the view -- the managed launch plus
the `autoApprove`, `disabledTools` and `timeout` the view copies -- so the element
question does not arise there, and the projection it prepares
(`per_session_element=False`) keeps a view whose spec restricts other tools
(`disabledTools: ["learn_add"]`, a `timeout`); only `skill_search` itself
disabled or excluded still refuses it. A restriction is a disabled server, a non-empty
`disabledTools`, a transport a user chose that is not stdio, a key the per-session
element cannot carry -- the table the spec rebuild keeps on a managed entry
(`agent._MANAGED_MCP_ENTRY_KEYS`, the one table both share) less `timeout`, which
`acp_server_element` does not emit, so a `timeout` set on the declaration the
element would replace keeps that declaration native rather than run the server on
the default with nothing to say so -- an entry that is not an object, or a settings
file that cannot be read safely. Kiro Crew's own marks on an entry are not
restrictions: the `registry` transport value the rebuild stamps under
`agent.mcp_registry_mode` -- on the agent spec's managed entry while that mode is
on, the one state in which Crew writes it; outside registry mode kiro-cli drops a
marked entry wherever it is declared, so the same value on the spec with the mode
off (a marker the rebuild has not yet removed, or a line someone wrote) and in a
settings file in any state keeps the declaration native like any other non-stdio
type, and the predicate reads the mode itself rather than trusting the
declaration's place -- the `x-kirocrew` provenance
marker the global-file sync stamps, and the `x-kirocrew-derived` record and the
`x-kirocrew-copied` stamp the rebuild writes -- kiro-cli reads none of them as a
setting. The way back the
verdict names is the dashboard's MCP tab only for a mute or a `disabledTools` in
the global settings, the one file that tab writes; a restriction in the spec or
the project's file is offered the edit that removes it there. The message repeats at most eight
user-authored values and at most `_NATIVE_NAMED_CHARS` characters of each -- a
name, a key, a transport, the `repr` of a malformed value -- and at most
`_NATIVE_NAMED_PATH_CHARS` characters of a settings file's path, cut from the
front so the tail that locates the file survives, because the message is
retained per agent for the life of the runtime while the file it quotes is read
up to the reader's 50 MB ceiling. Every value and the path go through the
package's one sink cleaner (`mcp_session_report.sanitize_sink_text`: redact,
drop control characters, then cut) before the message repeats them -- the value
is text from a settings file, the project's checked out with the repository,
and the message reaches the gateway's log, where a newline or an escape sequence
in a tool name would write a line of its own. The cleaner reads the first
`_NATIVE_NAMED_WINDOW` characters of a value whole, so nothing the message
repeats was cut before it was redacted and a 50 MB value costs a window, not
the file; a value the window did not hold whole is a cut value. The restriction itself stands, since the mount
never widens the grant. An agent the spec refused is never in the projection's
search set, so the `session/new` refusal to bind `skill_search` without its
native restrictions is unreachable for that shape: the spawn that would load its
view fails as `AcpRuntimeError` carrying the projection's sentence, the error the
provider's startup paths translate; a session refused for a
settings file names the file instead of that guard, and the guard remains for
what it was written for: an element neither granted nor pre-empted while the
files allow it. Registry mode never reaches that guard: it is a whole-install
`registry` access ceiling (`_mcp_registry_mode`) in which kiro-cli resolves every
managed entry against the admin's catalog by map key, so while an admin registry
may govern the sign-in no agent's `kirocrew-core` can carry a per-session identity
element. When it is known that no registry can govern the sign-in
(`kiro_cli.registry_governance_known_unreachable`), the control plane is unmarked
and the mount gives it its element. When the admin's security policy sets
`mcp_registry_local_control_plane: true` (read through
`platform.governance.registry_local_control_plane_permitted`), the shared
runtime's mount gives the control plane its element under the ceiling as well.
The projection asks the mount's own gate,
`session_mcp.registry_withholds_control_plane`: the spec writer's marker for the
control plane (`agent_materialization.managed_mcp._registry_marker_for`, registry
mode declared and governance not known unreachable) and no opt-in. With the
opt-in on, the projection serves `skill_search` as without registry mode; on the
direct client the injected `kirocrew-core` entry is still unmarked, so kiro-cli's
registry filter can drop it there. The projection reads
the gate at preparation and, under the ceiling, leaves each agent EXACTLY as
authored on BOTH clients -- its `skill://` resources kept, no managed element, no
`skill_search` injected, and NOT a search agent -- rather than stripping the
resources on the promise of a `skill_search` that can never bind, which would cost
a governed agent its native skills AND leave `skill_search` answering
`identity_unattested` (shared runtime) or dropped outright (direct client). Off
the ceiling (registry mode on an ungovernable sign-in, or the admin's opt-in) every
agent is projected as without registry mode. The decision is gated on that predicate alone, not on
`per_session_element`, because kiro-cli's registry filter is symmetric: it keeps
only entries carrying `"type": "registry"` and drops every unmarked one. So under
the ceiling the managed `kirocrew-core` element can never bind for any agent on
either client -- the shared runtime cannot mint
the per-session identity element, and the direct client's injected `kirocrew-core`
entry is unmarked, so kiro-cli drops it; gating on the element would still strip
and inject on the direct client, promising a `skill_search` whose server kiro-cli
then drops. With no search agent to collide with, the mount's empty verdict under
the ceiling refuses no session, and the agent runs its native skills under the admin's
catalog. The inheritance overlay follows the same ceiling: it turns off kiro-cli's
native default-resource inheritance, and under the ceiling no client replaces
that with Crew's own discovery (the unmarked managed entry is dropped by the
registry filter on both clients), so the overlay is skipped for BOTH clients under
the ceiling -- native inheritance is restored rather than disabled -- keeping the
decision identical across clients so alternating spawns on one workspace do not
rewrite it against each other. The app launch copy (`apps.agent_launch`) runs
the same per-agent transform (`project_agent_view`), which reads the predicate itself
when no caller passes it, so a governed app agent is left as authored too.

The workspace overlay owns `chat.disableInheritingDefaultResources=true` while
Crew supplies discovery. Only literal JSON `true` in the original native setting
disables inherited steering/AGENTS files; malformed values such as `"false"` or
`1` preserve those instructions. Rollback still restores the original local value
and key presence unchanged. For an inherited global preference, global changes are
re-read at each launch. A session whose workspace is the home folder overlays the
global `cli.json` itself, since that folder's `.kiro/settings/cli.json` is the
global one; that file's native `true` is then Crew's, so its recorded
`previousInheritance` gives the user's global preference (absent, or any value but
literal `true`, inherits). Known limit: that overlay also reaches standalone kiro-cli
outside Crew. It is not refused, because a refusal would leave home-folder sessions
on their authored agents. A pre-existing local preference is preserved in
`kirocrew.skillDiscovery.inheritFiles`; edit that boolean to change explicit
steering/AGENTS inheritance while retaining the native skill metadata bound.
This overlay also affects standalone native custom agents in that workspace.
The [Kiro CLI 2.10 release notes](https://kiro.dev/changelog/cli/2-10/)
document this setting and agent-config hot reload. No documented per-invocation
settings channel was found; changing `KIRO_HOME` would also relocate native
identity and session state, so it is not used for this overlay. Every in-product
workspace `cli.json` writer—projection, effort, Tool Search, and the built-in
review pool—takes the same verified `.kirocrew-cli-settings.lock` sidecar and
reads the file only after acquiring it. Projection holds that lock from the
fresh read through alias publication and settings commit, so a concurrent writer
cannot be replaced by a stale pre-enumeration snapshot. Lock identity changes or
a two-second acquisition timeout fail closed without writing the settings file.
So does a `.kiro` or `.kiro/settings` link into a kiro home's own settings
folder (`KIRO_HOME`'s, or `~/.kiro`'s), checked before anything is created,
because that folder holds the user's own kiro-cli defaults. Every other link,
such as a `.kiro` shared across git worktrees, is followed.
When the workspace is a git work-tree top (it holds `.git` itself), taking that
lock also appends anchored patterns for the overlay and its lock to the
repository's local `info/exclude` (the common git dir, so linked worktrees are
covered), so neither file shows in the user's `git status`. A subfolder or a
Crew run dir inside a repository is left alone, so per-run dirs never grow a
repository's exclude list. Only missing lines are appended, the
user's own lines are never rewritten, and a failed exclude write never blocks
the overlay. The append never leaves the git dir through a link: a linked
`info` (a symlink, or a Windows junction, which `pathlib` does not report as a
symlink; `platform_compat.is_link_or_junction`) is refused. On POSIX, `exclude`
is opened with `platform_compat.open_create_or_existing`, `O_NOFOLLOW`, and
`O_APPEND`, so concurrent external appends cannot be overwritten. On Windows,
`platform_compat.win_open_no_reparse(..., links_only=True, append=True)` opens
`exclude` with append-only access and refuses a link or junction at the name (a
reparse tag with the name-surrogate bit); a regular file that carries a non-link
reparse tag, such as a cloud-files placeholder or a deduplicated file, is opened
and appended to, so both platforms append atomically. On both platforms, the lines are written only when
what was opened is a regular file with a single name, so a hardlinked `exclude`
is left alone too. A user who links their own `exclude` on purpose therefore
sees the overlay in `git status` instead. A repository that already tracks
`.kiro/settings/cli.json` still sees it modified: git's exclude list does not
hide tracked files (known limit).
Crew records the original local inheritance key's presence and value in
`kirocrew.skillDiscovery.previousInheritance`. Rollback restores that snapshot
only while the native key still equals Crew's asserted `true`, removes Crew's
overlay markers and preserves unrelated settings and a native key that the
operator changed or removed. Older overlays use their recorded local/global
source and boolean preference for restoration. Stop projected sessions before
rollback so another active Crew process cannot reassert the shared overlay.
Inactive aliases owned by the same Crew data home are pruned when no projection
in this process holds them and no held lease in any process names them. An
alias is named by a 24-hex digest of the agent name, the owning Crew data home
and the view content, so every spawn from that home that derives the same view
-- any run folder, any session -- publishes the same file, and publication skips
an existing alias that already SAYS the same spec with this home's sidecar: the
two are compared parsed, so a launcher that re-serializes every file in the
agents directory does not force a rewrite of every alias under the shared lock,
while every value, env values included, still counts. A view this process already
proved current is not read again while the stat fingerprints of the alias and its
sidecar are unchanged and both files are older than 2 s (`_PROVED_CURRENT`, cleared
whole at 4,096 entries). The fingerprint is device, inode, size, mtime and ctime;
on Windows, where `st_ctime_ns` is creation time, it is device, file index, size
and mtime. There a same-size in-place edit that puts the mtime back is seen only at
the next ordinary change or gateway restart; Kiro Crew's own writes replace the file.
Each MCP server env value is in that
digest as a digest of its own, except the values of `volatile_env_keys()`: keys a
launcher re-stamps with a per-launch nonce (default `AIM_CREDS_AGENT_INJECTION`,
extended by `KIROCREW_SKILL_VIEW_VOLATILE_ENV`). Leaving those in would name a new
alias on every spawn, so a changed volatile value reuses the alias and publication
rewrites it with the full view. Every other value counts: a rotated credential
names a NEW alias, one kiro-cli has not loaded, so `set_mode` never activates a
copy still carrying the old credential, and two launch contexts with different
credentials never share an alias. The env keys and the source spec's path are in
the digest too, so two agent files differing only in env values never share an
alias. A source path that is not valid UTF-8 (a file name the OS hands back with
surrogates) is spelled with `\xNN` escapes in the digest and the alias's record,
so that one file never makes the projection raise for every agent (#57911). A
spec with no `name` in such a file is named by that undecodable stem, which
kiro-cli cannot be sent: that one agent gets no view and a refusal naming the
cause, and every other agent keeps its own.
A launcher nonce under a
key the set does not know shows up as one view per launch; `kirocrew doctor`
names each `<server>.<KEY>` whose value differs across one agent's views
(`census_churning_env_keys`), so the operator can declare it volatile.
The same list governs the worker-spec freshness gate: a change to a volatile value
alone neither ends a worker load (`require_unchanged_derived_spec`) nor re-derives
the `kirocrew-worker.json` mirror. So a key declared volatile must be one the
launcher writes into every agent spec it manages, the worker's included.
The post-load check alone has a second way to match: it also reads the
`creds-agent` entry's `command` as the file it names
(`agent_spec_creds_agent.py`). Two writers spell that launcher as a bare name and
as a full path, and a flip between two spellings of one real file during a load
does not end the session. A bare name is looked up on the search path the
kiro-cli child gets (the gateway's `PATH` with the well-known launcher dirs and the
contributed MCP dirs, as `acp/launch.py` builds it), so a gateway started without
the launcher's dir still matches; links are followed. A spelling that names no
executable file, and an entry whose
`env` sets its own `PATH`, have no second reading and match only as written.
Every other server, and every other field
of that entry, is compared as written. The mirror check does not take this
reading, so the next spawn re-derives the mirror onto the spelling the default
has.
Views can still differ per
workspace: a SCOPE_PROJECT agent's prompt path and workspace-local inheritance
shape the view, so those agents get
one alias per workspace. A run's work directory is reclaimed separately (`session_work_dir`),
under ONE invariant: a reclaim decision uses only evidence the deciding process
OWNS -- its session registry for its own runs, and its own data home's pid ledger
(`kiro_session_pids.txt`, reaped at boot by `cleanup_orphaned_sessions`) for a
dead predecessor gateway. It never probes the liveness of a pid another process
wrote to decide a deletion, and it never judges a directory marked by another
data home. The provider factory marks a work directory it DERIVED from an exact
generated one-run key -- `subagent:<16 hex>` from `SubagentManager._mint_agent_id`
(eight hex on the shipped builds whose directories the sweep also recognises),
`cron:<8 hex job>:<8 hex run>` from `build_cron_session_context`,
`memory-consolidation:<store>:<32 hex>` from `llm_helpers.background_turn` (discards
the key when the call, or the consolidation pass that reuses it, ends), `judge:<uuid4 hex>` from `decisions/impl_llm.py`
(destroyed on return), `taskrunner:refine:<epoch ms>` from
`dashboard/handlers/taskrunner.py`, `hook:default:<epoch s>-<token_hex(6)>` from
`dashboard/handlers/hooks.py` (per-request default webhook key), or
`wf-author:<wf_<n>>:a<attempt>` from `workflows/service.py` (destroyed in the
finally block after authoring), or one of the four issue-radar model-call keys
`issue-radar-ai:<owner>/<repo>#<n>:<uuid4 hex>`,
`issue-radar-pr-ai:<owner>/<repo>#<n>:<uuid4 hex>`,
`issue-radar-reco:<owner>/<repo>:<uuid4 hex>` and
`issue-radar-tagging:<owner>/<repo>:<uuid4 hex>` the Issue Radar built-in minted
(one tool-less call each, released and destroyed on return by
`_run_oneshot_model`), whose directories a host that ran it still holds -- never a
caller-supplied `cwd`. An issue-radar `<owner>`
may be a nested GitLab `group/sub` path, and each repository segment is limited
to `[A-Za-z0-9._-]`, the set the GitHub and GitLab segment validators admit, so
the key never holds `\`, `:` or a space; a key outside that set (an Azure
segment with a space) stays long-lived and its folder is kept. Unlike the other
shapes, an issue-radar key's folder is not just the key with `:` turned into `_`:
`_safe_dir_name` also turns each `/` into `_` and keeps `#`, so
`issue-radar-ai:o/r#7:<hex>` lives in `issue-radar-ai_o_r#7_<hex>`. Its entry in
the shape table therefore carries a (key pattern, folder pattern) pair for the
repository component instead of one regex shared by both forms. The four
issue-radar shapes are reclaimable on both platforms' walks (the pinned walk and
the by-name Windows walk). The `memory-consolidation` key
counts as one-run only where the walk holds `.kiro` open; on the by-name walk
(Windows) its folder is never marked, so neither the shutdown reclaim nor the sweep
removes it, and its name is no sweep candidate. The doctor's census below still
counts it with the unmarked folders, since counting deletes nothing. The key
predicate and corresponding directory-name regex come from one shared shape table;
stable `cron:<job>:<agent>` keys are not one-run directories.
`AcpProvider.start` writes a `.kirocrew-run-dir` marker before
any other writer: two ASCII lines, the data-home identity (`data_home_id()`, the
digest of the resolved `config_dir()`) and the gateway pid. That marker is the
directory's only provenance: a name under the workspace root is not one (a person
can make `subagent_deadbeef` there), and the content of `cli.json` is not one
either, because the projection merges its keys into a file that already exists.
`mark_run_dir` is idempotent for a marker already naming this (home, pid),
replaces one this home's predecessor wrote (one gateway runs per data home, so
that pid is not running), and never touches another home's or an unreadable one
-- the session then continues without a sweepable mark. Marker reads use the same
bounded discipline as agent scratch: links are refused, the no-follow descriptor
must name a regular file no larger than 4 KiB, the home id must be 24 hex digits
and the pid in the kernel range; any other shape keeps the directory.

On the unbound (non-macOS) path, `_session_work_dir` re-checks a cwd whose name
has a one-run shape just before `session/new` and `session/load`; any other cwd
is passed through with no check and no thread hop. The provider marks its directory once,
in `start()`, and its shutdown reclaim removes it, so a runtime started or
resumed again for the same session after that reclaim (a failed resume that
starts fresh, a killed runtime that respawns) would hand the peer a deleted cwd.
A process spawn reports a missing cwd as `spawn <command> ENOENT`, so every
managed MCP server would then fail naming a binary that exists. A missing
directory whose name has a one-run shape and whose parent is the workspace root
is re-created through `mark_run_dir`, with the same provenance `start()` writes,
so the shutdown reclaim and the sweep treat it as before. A missing one-run-shaped
cwd anywhere else is never created; it is logged. When managed MCP readiness
still fails with ENOENT and the session's bound cwd is gone, the error names that
cwd (`session_handle_mcp._missing_cwd_hint`). When one of Kiro Crew's own servers
failed and the home `security_policy.json` is refused now, the error carries that
refusal, which names the file and the fix (`_policy_refusal_hint`); the server exits on
it before it can answer, so the host reports only a closed connection.
`AcpProvider.shutdown` removes a marked-by-flag directory only after its client
positively confirms the root and every tracked child exited (`process_tree_confirmed_dead`),
and when it holds only Crew's own residue (`.kiro/settings/` with `cli.json` and
its lock sidecar, plus the marker) and the `.kiro/agents` folder kiro-cli creates
in the folder it starts in, while that folder is empty. On platforms without
descriptor-relative opens (Windows) the by-name walk keeps a tree that holds that
folder, since it cannot pin `.kiro` against a junction swapped in after the check.
The factory flag permits an absent marker on this path, so a refused marker write
never makes the directory unreclaimable; a
present marker must name this data home AND this process exactly, and anything
else refuses. The flag says the directory was derived from a one-run KEY, not
that this instance is the one the registry kept for it, so registration installs
a fail-closed ownership claim on the provider. At final reclaim that claim holds
the session registry lock from the check through the off-loop filesystem
operation; if cancellation arrives mid-reclaim, shutdown waits for that worker
before releasing the claim and then propagates the cancellation. It refuses
while another registered provider names the same key or
cwd, or while an allocation reservation names the key; a successor that has not
registered yet is therefore fenced too, and one beginning after the claim waits
until the old residue is gone before its own start recreates the tree. No
installed claim, or a claim that raises, keeps the directory. Where the registry
already knows a provider lost ownership -- the loser of a cold-start race, a
recycled session whose successor is already registered, or the bootstrap provider
that borrowed a parent's key -- it still calls `disown_work_dir()` first as the
cheaper one-way early exit. Only Crew's residue names are ever unlinked and every
directory goes through `rmdir`, so a run that wrote anything into its cwd keeps
the whole tree. The gateway sweeps `workspace_root()` for what a dead PREDECESSOR
of its own data home left (`sweep_predecessor_work_dirs`): once at boot, after
`cleanup_orphaned_sessions` has reaped the ledger and past `KIROCREW_READY` but
before any session writer starts, and again on the hourly maintenance wake with
the same rule for whatever the bounds left. It reclaims a marked, residue-only
directory only when the marker names this data home, a gateway pid that is not
this process, and a pid the ledger retains no entry for
(`session_pid.retained_gateway_pids`, read under the ledger's lock and never
modifying it -- an entry left after the reap means something of that gateway may
still be alive); it skips any directory a registered provider names and any whose
newest mtime is inside a grace window (a plain extra brake). A marker naming this
process is never the sweep's business, a marker of another data home is never
touched whatever its pid is doing, and an unreadable ledger sweeps nothing. Each
wake is bounded by entries and wall clock, and streams the listing so a root of
any size costs it counters, not a list. Directories older builds left carry no
marker and are never reclaimed automatically; `kirocrew doctor` prints one line
with three figures from one bounded walk judged by the sweep's own rule --
unmarked directories, marked ones this data home cannot reclaim (another home's,
an unreadable marker, or a gateway the ledger still retains), and marked ones the
rule permits yet the sweep keeps for their contents (counted by a read-only
residue probe that mirrors the sweep's keep rule -- the by-name walk keeping
kiro-cli's `.kiro/agents`, or any marked folder that gained a file beyond Crew's
residue) -- resolving the
workspace root without creating it (`workspace_root(create=False)`) so the
read-only report leaves no tree behind on a host where no gateway ever ran, and
naming the manual remedy for an unmarked backlog. The doctor deletes nothing.
Each run caps reclaims at `_PRUNE_MAX_RECLAIMS_PER_RUN` plus the number
of aliases it publishes. Aliases published by builds that predate this lifecycle carry NO
record of either kind, so an ownership-keyed reclaim alone would leave the entire
accumulated backlog on disk and bound only post-upgrade growth -- which is the
per-turn tool-spec cost this exists to remove. Those are reclaimed on a separate
path that does not read a record: the name must match Crew's own prefix plus the
24-hex digest the projection derives, the file must be a projected view (it
renames itself to that alias and carries no `skill://` resource), AND it must
carry one positive mark the projection itself writes -- Crew's managed
`kirocrew-core` server entry, or the absolute steering resource pointing at this
host's kiro home. A matching NAME alone never authorizes removal, and neither
does shape: an unlink is not undoable and an operator's own agent could in
principle carry that name, so an unrecorded view Crew cannot positively claim is
left alone. That is a smaller reclaim than the name shape would allow and the
right side to err on. That path cannot prove the pair unregenerable, so
its safety rests on the consumer contract instead -- the spawn argv and
`session/set_mode` both re-prepare before they use an alias, and `/agent` is
refused rather than translated -- which makes a removal a cache eviction for a
live pre-upgrade session (its next preparation republishes the same name WITH a
record) and a reclaim for every dead work directory. That contract has exactly
one hole, at the upgrade boundary: a publisher from a build predating the lease
holds no lease, and between its write and kiro-cli reading `--agent` its alias is
indistinguishable from backlog -- and it will NOT re-prepare, having already done
so, making a deletion a failed spawn rather than an eviction. An unrecorded alias
is therefore spared until it is older than a minimum age. That age is NOT a
liveness proxy -- the reason an age cut-off is rejected for the recorded path --
it only has to exceed publish-to-spawn, which is milliseconds, while the backlog
it reclaims is hours to days old; a clock that moved backwards lands on the
sparing side. Because no record exists, a
legacy alias also carries no data-home attribution, so a second Crew home sharing
this agents directory sees the same eviction-then-republish rather than the
home-scoped skip a recorded alias gets. Every other gate still applies to it:
this run's own set, live in-process projections and held leases are all checked
first, and removal is identity-checked against the bytes and inode just read.
The prune runs while the publication lock is held, which is what keeps a
deletion from landing on an alias a publisher that takes the same lock is
writing. What one call bounds is the section it holds, not the pile it works on.
Reclaims, stale-candidate work, and total traversal have separate PER RUN
ceilings. Leases are read by ONE bounded scan per prune, taken before the walk.
A lease is only created under this same lock, so none appears mid-walk; one
released mid-walk (its finalizer takes no lock) still reads as held, which keeps
its aliases one call longer and never frees one early. Candidate discovery
streams the directory under an entry-walk limit: retained aliases do not consume
the stale-work budget, but every directory entry consumes the separately bounded
traversal budget, and skip credit is capped at one work-limit, so padding and a
large live set cannot extend the enumeration. Reaching that limit is logged at
INFO, the same way the lease-scan ceiling is. Classification then runs under
`_PRUNE_MAX_SECONDS_PER_RUN`, a BETWEEN-candidate budget: it limits how many
candidates are walked, not how long any single one takes. It is derived from the
lock's acquisition ceiling -- the ceiling minus the lease scan's budget minus
`_PROJECTION_PUBLICATION_RESERVE_SECS`, the share kept for the publication
writes in the same section -- so retuning the ceiling moves the budget with it.
Reclaims are capped at `_PRUNE_MAX_RECLAIMS_PER_RUN` plus the aliases the call
publishes. That cap is a ceiling and never a floor: a candidate that proves
unreclaimable costs a full classification without counting toward it, so a call
can spend its whole budget and reclaim nothing. Each call starts its walk at an
offset drawn at random into the bounded candidate list, because the workload
spawns a fresh process per run and a remembered cursor would restart at zero
every time; across spawns an entry inside that window is reached with some
probability, never on a schedule, and entries beyond the entry-walk limit stay
deferred while stable padding sits ahead of them, so the ceiling guarantees
bounded entry traversal rather than eventual drain. So one call guarantees a
bounded locked section and at most a capped number of reclaims. No call
guarantees the pile is smaller afterwards. The pile shrinks only while aliases
are reclaimed faster than callers mint new ones, and the mint rate is a property
of the workload -- how often agents are spawned with views that differ -- not of
this code: the budget sets how much work a call may do, not whether that work
outpaces the callers. A gateway-boot drain (`drain_stale_aliases`, reached from
the boot janitor through the `agent_sdk.drivers.acp` seam) runs that same
per-spawn prune under the publication lock in a loop, pausing between batches
for longer than the lock's poll cap so a waiting spawn can take the lock. A
batch that cannot take the lock counts as one that reclaimed nothing. It stops
after `_DRAIN_IDLE_BATCHES` consecutive batches that reclaim nothing, each from
a fresh start offset, or at `_DRAIN_MAX_BATCHES`, and it removes what those
batches reach; it does not promise an empty directory. A stopping gateway runs
ONE such prune more (`prune_stale_aliases_at_stop`, through the same seam), awaited
at the end of its teardown once every session has ended, because each end's own
prune runs on a daemon thread the hard exit can cut, and a home stopped and then
deleted has no next boot drain. It queues behind this process's other prunes for at
most the lock's ceiling, is capped like any prune, and is skipped in test mode like
the boot drain. It is best-effort, and a stopped home's views can still outlive
it: after a crash or a stop cut short, past one pass's cap, when the pass cannot
take the lock in time or reads a lease as uncertain, when a kill was refused or
raised, or when an end's lease release on its daemon thread had not run before the
pass. No home ever retires another home's views, because a view names its home
only by the tag, which cannot say whether that home is gone. A reclaim
the filesystem itself refuses -- a read-only mount, an agents directory this
process cannot write -- is reported as a warning naming the directory, the
operation and the errno, at most once per interval with the count of refusals
it stands for; only `EACCES`, `EPERM` and `EROFS` are diagnosed as an unwritable
directory, and any other errno (`ENOENT` from a concurrent prune elsewhere,
`EMFILE`) is reported by name with no such diagnosis. Every other `False`
from the unlink is a deliberate keep and stays at debug.

Threads of one process do not race the publication file lock on their own
clocks. `_projection_alias_lock` first takes an in-process `threading.Lock` per
agents directory (`_in_process_projection_lock`, waited on for at most
`_IN_PROCESS_PROJECTION_WAIT_SECS`, 30 s, then an `OSError`), so the file lock's
two-second `_PROJECTION_LOCK_TIMEOUT_SECS` measures cross-process contention
only, and a burst of session starts in one gateway does not time the later ones
out into starting without their skill view while no other process holds the
lock. Queued starts pay for each other's locked sections in turn, so the
per-spawn prune is throttled: `prepare_native_skill_projection` runs it at most
once per `_PER_SPAWN_PRUNE_MIN_INTERVAL_SECS` (5 s) per agents directory per
process (`_per_spawn_prune_due`, decided under the lock). The boot drain prunes
on its own schedule and is not throttled.

`session/set_mode` never activates a copy of an agent older than the one just
prepared. kiro-cli 2.25.0 and 2.26.0 do not reload their agents directory on the
rename that publishes an alias (fixed upstream in kiro-team/kiro-cli#5026), so a
NEW alias published after the process started can answer `Mode '<alias>' not found`
while the file is on disk. The bracket re-prepares before `set_mode` and always
sends the FRESH alias: an alias the host loaded earlier, the spawn one included,
may hold a generation of the spec an edit has since removed a server or an
auto-approval from, and so may the authored spec kiro-cli cached, which it does
not reload on a rename either. A `Mode ... not found` naming that alias -- and
nothing else -- is retried after `_PROJECTED_MODE_RETRY_DELAYS_SECS` (3 s in
total), each retry preceded by `announce_alias`: a same-bytes in-place rewrite of
that alias, a data write kiro-cli's watcher DOES reload on (a miss triggers no
reload by itself). If the host still has not loaded it, the session start FAILS
with an error naming the agent and saying to restart the gateway; no other copy
is activated in its place. A re-preparation that could not run (the alias lock is
busy) fails the start the same way, since nothing proves any alias still matches
the spec.

Overlapping starts on one runtime are ordered so the newest view always wins. A
preparation reads the agent specs before it waits on the alias file lock, so
without ordering a start that read a spec before an edit revoked a grant could
return last and activate that alias. Preparation and adoption therefore run under
a per-runtime asyncio lock (`_skill_projection_lock`), so specs are read in
adoption order, and each adopted projection is stamped with a generation issued
under that lock; adoption refuses one older than the adopted generation. The lock
covers only the `to_thread` preparation and the in-memory adoption, never
`set_mode` itself, so a slow MCP server boot on one start does not hold up the
others. Instead, a start whose `set_mode` is pending re-checks the generation
before every attempt (it sends the newest adopted view's alias, never its own
older one, and fails if that view does not offer the agent) and after the
answer, after first taking the lock so a preparation still running when the
answer arrived is adopted before the check: if a newer view gave the agent a
different alias while the request was in flight, the host may have activated the
older one, so the session is terminated
and the start fails with "start it again; if it keeps failing, restart the
gateway". A newer view that leaves the agent's alias unchanged refuses nothing.
A preparation whose start is cancelled still runs to completion under the lock
and its view is adopted before the cancellation propagates. A newer preparation
that yields no view (or raises) leaves pending starts unable to prove their view
current, so they fail the same way until a later view is adopted.
Lock order, outermost first: `_skill_projection_lock` -> the alias file lock ->
the workspace `cli.json` settings lock -> the projection lease. The file locks
are taken and released inside one synchronous call on a worker thread, which
never waits on the asyncio lock, so the two cannot deadlock.

The adopted projection keeps translating, in inbound frames, every alias an
earlier projection of the process published (`recognise`: alias-shaped names
mapped to admissible agent names only, spawn aliases first, at most
`_RECOGNISED_ALIASES_MAX`, with one warning per projection past the bound), and
the projection the process spawned with is held for its life as
`_spawn_skill_projection` so those aliases stay out of the prune. In
`availableModes` a projected agent stays listed when the host advertises any of
its aliases OR its authored id, once, so an agent never vanishes from later
session starts because its alias changed. Each outcome logs and counts
`kirocrew.acp.skill_view.fallback`; any other error propagates as before.

An alias view leaves out `welcomeMessage` and caps `description` at
`_ALIAS_DESCRIPTION_MAX_CHARS`. kiro-cli copies every loaded spec's name,
description, source and welcomeMessage into each `session/new` and `session/load`
reply, and an alias is a second copy of an agent the host already lists. So
duplicating that text only doubles the reply, and past the ACP readers' 10 MB
frame limit the reply is dropped: 50 agents carrying 113 KB of release notes each
reached 11.7 MB. Kiro Crew renders an agent's welcomeMessage from the authored
spec, never from an alias. A preparation also warns, once per size, naming each
authored spec whose display text passes `_DISPLAY_TEXT_WARN_BYTES` and the
directory total past `_DISPLAY_TEXT_TOTAL_WARN_BYTES`. That text still reaches
every reply from the authored copy, so the fix for it is at its source.

The strict resolver (`NativeSkillProjection.agent`, used by `session/set_mode`)
refuses any name it never projected, so an agent cannot switch to a mode outside
the scope it launched under. Two seams around it must not open a hole. First, a
spec `list_agents` enumerated and read is projected or, if a validation branch
refuses it, RECORDED AS A REFUSAL (`errors`, under its name), never silently
skipped. An agent in no projected map is the no-view case: `spawn_agent` returns
its own authored name so it spawns rather than aborting a spawn over a skill view
it never asked for -- the issue's fix -- while the strict `agent` still refuses a
mid-session switch to any mode this view never prepared. Second, the launched
agent's OWN
activation must not be refused because the process is already running as it even
with no prepared view -- but this is scoped to session START, not mid-session
switches, and the two spawn paths handle it differently. The shared runtime hosts
MANY sessions and allows activating `self._agent` at EVERY session-start bracket
(`_activate_mode_bracketed`), keyed on `self._agent` (`_resolve_start_alias`); it
does NOT set
`spawn_agent_name`, because that field also makes `request()` -- the general
outbound path a mid-session `set_mode` takes -- tolerate the launch agent
indefinitely. The direct client is one process / one session: it sets
`spawn_agent_name`, its `request()` tolerates the launched agent's FIRST
`set_mode` and then clears it, so a later mid-session switch back to it takes the
strict resolver again and fails closed. The general (mid-session) `set_mode` path
stays strict for both. The create/load availability gate (`_verify_spawn_agent_active`,
Guard A/A2) compares the session reply's reported mode against the launch agent
`self._agent`; every inbound frame runs through `projection.frame`, which maps a
view ALIAS back to the declared name before the gate reads it, so the plain
comparison accepts a projected agent and a no-view launch agent alike. A genuine
substitution (the backend ran its own default after refusing the spec) matches
NEITHER and still fails closed via `_mode_available` (a backend that advertises no
`modes` list is no evidence of substitution and is admitted; an advertised list
that omits the agent fails closed). Because the start reads the session reply's
`availableModes` BEFORE it sends `set_mode`, `frame` keeps the launched agent's
own mode in projected `availableModes` whenever `advertised_launch_name` is set --
otherwise it would advertise no mode the process could activate and fail the
session open during initialization. That advertising field is set by BOTH spawn
paths (direct client and shared runtime)
and is kept DISTINCT from `spawn_agent_name`: advertising the launch mode at
session open is safe for both runtimes (it only decides what the start can see),
whereas `request()`'s mid-session tolerance stays direct-client-only and strict on
the shared runtime. Unlike `spawn_agent_name`, `advertised_launch_name` is never
consumed -- it describes a fixed launch fact -- and `recognise()` carries it onto a
refreshed projection (frame runs on the current projection, which the shared runtime
adopts mid-session), while still refusing to carry `spawn_agent_name`. A projection
no spawn claimed sets neither field, so an unprojected agent stays hidden.

Projected agent JSON contains only fields accepted by Kiro's strict schema. The
one display field a view carries is its own `description` -- "Kiro Crew managed
view of `<agent>` [`<home tag>`]: ... Use `<agent>` instead." -- replacing the
authored one: the Kiro IDE lists every file in `~/.kiro/agents/` as an agent, so
the row at least says what it is and which agent to pick (an edit to the
authored description alone therefore mints no new view). The eight-hex home tag
is a digest of the publishing data home, read by the prune (below). Lifecycle
ownership lives OUTSIDE the agents directory, under the Kiro Crew data home:
`<data_home>/skill-projection/` holds the publication lock (`publication.lock`),
the lease records (`leases/`) and the ownership sidecars with the view ledger
(`metadata/`), which the OS sandbox seals read-only (a forged sidecar or ledger
entry would pick the agent a resumed conversation runs as) and the file-tool
write floor refuses. Only the views themselves go into the agents directory, because
kiro-cli resolves `--agent <name>` there by name and knows no other directory;
everything else there is a row in the IDE's drop-down. Builds before `v0.10.0` kept
these side files in the agents directory; nothing reads or moves them there, so such a
build sharing the directory is unsupported. kiro-cli 3.1.0 loads every `.json` under
the agents directory as an agent, dot-prefixed subdirectories included, so the boot
drain removes the ledger and sidecars such a build left in
`.kirocrew-skill-projection-metadata/` (`_remove_legacy_metadata_dir`): only regular
files whose name and content prove Crew wrote them (a ledger of view names only, or a
view-named sidecar carrying the managed marker), never through a link, and the
directory once it is empty. Any other file there stays, and with it the directory. Each sidecar records the alias's
exact byte digest AND the digest of its identity (the view the alias is named by,
env values out), so a stale or replaced sidecar cannot authorize deletion of a
different spec, while an alias another program merely re-serialized or
re-stamped stays owned. A sidecar written before the identity digest existed,
whose alias bytes moved, is still ownership-checked -- marker, this data home,
the projected-view shape -- and then removed WITH its alias, without the legacy
age wait: every build that writes a sidecar also holds a lease while it uses the
alias; removing the alias alone would strand its sidecar. Two sweeps retire
what outlived an alias, under the same lock, walk limit, random start and time
budget as the alias walk, capped at
`_SIDECAR_SWEEP_MAX_PER_RUN`: this home's sidecars whose alias is gone, and empty
`<alias>.lock` files older than the legacy age with no alias beside them.

A sidecar is also the record a stored view name maps back through
(`source_agent_name`), so no path deletes one before the view ledger
(`view-sources.json`, beside the sidecars) holds its alias -> agent pair. The
orphan sweep records its whole batch in one ledger write, then unlinks, and
the time budget covers both halves; a batch the ledger refuses is kept. The
prune records a window of upcoming candidates the first time a pair needs it;
when the ledger refuses, the alias still goes and the sidecar stays, answering
on its own until a later sweep can record it. The ledger is bounded by
`_VIEW_SOURCES_MAX`. Every write makes its own pairs the newest entries (a pair
already held is rewritten too, so the same write cannot evict it); past the
bound, entries a sidecar still answers for go first, then the oldest retired
names, which stop resolving and are counted in a warning. A full ledger
therefore never stops the sweeps from retiring sidecars. A write the
filesystem refuses keeps every sidecar for the rest of that prune or sweep
without retrying per candidate. This
module never creates the latter; a launcher that rewrites every spec leaves one
per spec it locked. The boot drain counts both sweeps as progress. `kirocrew
doctor` reports the residue and the aliases whose bytes no longer match their
sidecar -- another program is rewriting the directory -- on a `skill-view
residue` line, warning past `_SKILL_VIEW_RESIDUE_WARN` or on any rewrite.

Publication is by rename (`atomic_write`), and kiro-cli -- measured on 2.25.0
and 2.26.0 -- does not reload its agents directory on a rename: its inotify
watch receives `IN_MOVED_TO` but it reloads only on a data write to a `*.json`
name, about 0.6 s debounced. A new alias renamed in after the process started
therefore answers `Mode '<alias>' not found` indefinitely, and an alias renamed
over a known name keeps serving its OLD content. Every publication is
therefore followed by `_announce_publication`, which rewrites the alias's own
bytes in place, unchanged -- a data write the host reloads on, which a racing
reader cannot see torn -- and only while the file still holds exactly those
bytes. That is what lets the `set_mode` retry above land on the published alias
within its budget instead of failing the start.

No released build ever wrote lifecycle fields INTO a spec --
kiro-cli denies unknown fields, so the projection never could -- and an alias
without a sidecar is judged by the unrecorded path above instead, with one
further gate now that each home keeps its sidecars under its own data home: a
view ANOTHER home sharing the agents directory published has no sidecar this
home can see, which is exactly what a pre-sidecar build's view looked like. The
home tag in the view's description tells them apart -- a sidecar-less view
tagged by another home is that home's live view and is kept, like a view with a
foreign sidecar; one tagged by THIS home with its record lost takes the legacy
path with every gate it has; one with no tag at all is the legacy case. The recorded
source paths are never probed, so untrusted metadata cannot
trigger a filesystem or network lookup. Each live projection publishes one bounded lease in
this home's `skill-projection/leases/` directory as TWO files: a `.json` record
naming its aliases, which is never locked, and a `.hold` sidecar that carries the
lock for the projection object's lifetime and is never read. The split is
required, not stylistic: Windows file locks are MANDATORY, so a lock on byte 0 of
the record makes a reader's parse fail with a lock violation from any other
handle, including one in the same process. Pruning always runs while the current
projection holds its own lease, so a single-file lease turned every liveness
probe into the uncertainty answer and reclaimed nothing on Windows while passing
on POSIX, where locks are advisory. Finalization releases the lock and removes
both identity-verified sidecars, then prunes EAGERLY: a projection that ends --
`NativeSkillProjection.release()`, which the direct client calls when its process
is dead and `AcpRuntime.kill` calls for the runtime's spawn and adopted
projections once a kill completes (a refused kill, a cancelled one, or a Windows
tree drain that raised keeps them), or the finalizer of a projection that was
merely dropped -- runs the same
bounded prune, under the same lock and gates (lease scan, time budget), so this
home's now-unleased views leave the agents directory at once instead of waiting
for the next spawn. A per-spawn eager prune honours the `_per_spawn_prune_due`
spacing and never queues behind this process's own in-process lock (a start
holding it runs its own prune). An end has no other party covering it, so it
skips the spacing and queues for the lock -- but ends are COALESCED per agents
directory and home (`_coalesced_end_prune`): while one end's prune runs, a later
end only records a request and returns, and once the running pass finishes one
daemon thread makes the follow-up passes, so the end that ran first is not held
for the length of a wave. Because an end releases its lease before it asks, that later
pass covers it. Without this a subagent fan-out queued one full prune per ended
projection on the lock set_mode re-preparation waits on, and starts ran out
their in-process wait and were refused. When the end runs on an event-loop thread the lease release and
the prune both go to a daemon thread, so no session start is stalled behind a
file-lock wait. A finalizer that fires for a dropped projection -- whether the
cyclic collector freed it OR its last reference simply went -- does none of that
work on the thread that triggered it: that thread fires on whatever allocated at
that point, possibly inside a non-reentrant lock such as a
`ThreadPoolExecutor.submit` lock the prune's own path checks need, so the end is
only queued (`SimpleQueue`, safe inside a collection) for one daemon reaper thread
started when the finalizer is armed. The explicit `release()` is told apart from
the finalizer by HOW it arrives, not by any process flag: it `detach()`es the
finalizer and calls the same `_end_projection` DIRECTLY with `from_release=True`,
so off the loop it may run the end inline (a known-safe call site); the finalizer
path calls with the default `from_release=False` and is never run inline off the
loop. The one exception is interpreter shutdown: the `atexit` weakref sweep can
fire a finalizer for a projection never explicitly released, when the daemon
reaper is either already gone or still alive (daemon threads run while `atexit`
handlers do) yet may be stopped by finalization before it reaches a queued end.
An `atexit` hook, `_release_queued_leases_at_exit`, sets `_EXITING`, releases
the lease of every end still queued on the exiting thread, and then gives an end
the reaper already took up to `_EXIT_REAPER_WAIT_SECS` (2 s) to finish. Once
`_EXITING` is set, or when the reaper is not alive, a finalizer releases the
lease INLINE instead of queueing it. Whichever order the hook and the weakref
sweep run in, every lease is released before the process ends (the prune, which
re-enters the executor, is dropped for the next process's boot drain to cover),
because a retained lock file would block the next process's view of this home.
The lease release is not run inline in every finalizer: a refused unlink
reports through `_UNLINK_WARNING_LOCK` and the logging handlers, the same kind
of non-reentrant lock a dropping thread can hold. Pruning runs ONE bounded lease scan for the whole
run -- not one scan per candidate, which multiplied the candidate cap by the
scan cap into a quadratic sweep under the held publication lock -- streaming lease
records without materializing the directory and stopping at a fixed scan ceiling.
That ceiling bounds how many entries are parsed and lock-probed, not how long a
slow filesystem takes over them, so the scan also reads a between-entry deadline
(`_PROJECTION_LEASE_SCAN_MAX_SECONDS`, 0.4 s, sized like the candidate walk's
budget because both share the two-second lock ceiling with the publication
writes). A spent deadline is handled exactly like the cap.
That single scan produces the set of aliases named by every HELD lease plus one
uncertainty bit; the candidate loop then consults the set with O(1) membership. A
capped, interrupted, or failed scan is uncertain, and any uncertainty authorizes
NO candidate deletion for the entire prune -- a candidate whose covering lease the
scan could not fully see must be treated as live. A stale lease is counted as
reclaimed only once neither its record nor its `.hold` remains, and a record is
kept while its `.hold` could not be removed so the pair is retried whole. A
`.hold` whose record is already gone names no alias but still consumes the entry
ceiling, so an unlocked one is reclaimed as residue; otherwise that litter could
keep every scan capped. That reclaim is limited to an EMPTY holder with the
writer's own `<pid>-<uuid4 hex>` stem: the writer publishes every holder empty and
never writes to it (the lock occupies no bytes), and the name alone is no proof
that this module wrote it. A file such as an operator's `notes.hold`, or any
non-empty holder whatever its name, is left in place (and still counts against
the ceiling). A cap, an unreadable
record and an open/iteration failure diverge only in what they do with residue
already validated earlier in that same pass: a failed open or iteration of the
directory trusts nothing it observed and discards its queued residue, while a
capped or expired scan, or one that met an unreadable record (the scan notes it
and keeps walking within its cap and deadline), first reclaims the
crash/finalizer residue it lock-validated -- each unlink is identity-checked on
its own pair, and otherwise a flood of records past the ceiling or one
persistent bad record would make the state absorbing, permanently deferring
cleanup of leases already proven stale -- and only then answers uncertain. The
capped, expired and unreadable-record cases are logged at INFO with the number of
leases reclaimed; the failed open or iteration is not. A held matching lease does not
short-circuit the scan: liveness is carried by the alias union, so the scan runs
to the end, and a clean completion reclaims the crash/finalizer residue queued
earlier in the pass EVEN when held leases exist. Residue is only ever unlinked
after the directory scan closes, never mid-iteration.
Within the bound, pruning reads each record without any lock and tests its `.hold`
with a non-blocking exclusive acquisition: a held lease adds every alias it names
to the live union, while an unlocked one is crash/finalizer residue and both files
are identity-checked and reclaimed. An unreadable, malformed, linked, replaced, or
otherwise uncertain lease marks the pass uncertain, so every candidate is kept;
the scan keeps walking and still drains the residue it validated. A cap or spent
deadline, and an unreadable record, are logged at INFO with the count reclaimed. A
failed open or iteration of the directory itself trusts nothing it observed: it
discards the queued residue and answers uncertain, with no INFO line. OS
lock release makes a crashed process's lease stale without trusting a PID. The
prune performs this scan once and tests a single alias by membership in the
returned live set; there is no separate single-alias predicate.

Alias publication and pruning share one cross-process lock file under this
home's `skill-projection/` directory (it serialises the publishers and pruners
of THIS home, the only writers of this home's views and side files), with a
two-second acquisition ceiling instead of the platform lock's general
five-minute ceiling. A lock file that is a symlink or junction,
changes identity while opened or acquired, or is otherwise unverifiable is
treated as lock failure. Removal revalidates the candidate's identity, bytes and
digest-bound ownership sidecar under that lock immediately before
unlinking it. POSIX uses descriptor-relative identity-checked deletion; Windows
uses the same global publisher lock plus a final no-link identity check before
its by-name unlink. An unknown platform without either contract retains the
unused alias. A changed, unreadable, oversized, or otherwise uncertain candidate
remains on disk. If the lock cannot be opened or acquired, preparation retains
every alias and the current settings file byte-for-byte, then falls back to the
authored native agent rather than risking a stale-snapshot overwrite or blocking
startup. Active, foreign-home, unmarked, malformed, unreadable, oversized or
otherwise uncertain alias files remain on disk. A global or workspace `cli.json`
that is present but cannot be read (the credential gate refuses it, it is
malformed or oversized) takes the same fallback: no view is published, the file
is left byte-for-byte, and the spawn runs the authored agent, the answer
`inherits_default_resources` gives for the same file. An absent file reads as
empty and still projects. A set_mode re-preparation that gets this `None`
refuses the start, as it does for a busy lock.

`kirocrew doctor`'s Agents Directory section reports the census read-only,
through `census_projected_aliases` in the reclaim owner
(`acp/skill_projection_parts/alias_reclaim.py`), reached over the
`agent_sdk.drivers.acp` seam like the doctor's other backend reads, so the
record shapes stay the projection's; the lease record itself is parsed by the one
`_read_lease_record` the liveness probe also uses, and the data-home identity
the `foreign_home` split is judged against is resolved inside the census with
the publisher's own spelling, so no caller can hand it a differently normalised
id. It counts how many `kirocrew-skill-view-*.json` aliases the directory
holds, how many a lease record names, how many -- among the named and the
unnamed separately -- an ownership sidecar attributes to another Kiro Crew data
home (two homes share this directory whenever they share `~/.kiro`; a view with
no record in either directory is attributed by the home tag in its description,
the way the prune keeps it), and how
many lease records are unreadable; a record nested past the interpreter limit
reads as unreadable rather than aborting, for the probe and the census alike.
What the census retains is bounded (`_CENSUS_MAX_ALIASES`, the diagnostic's
own memory budget) and its lease walk has no separate ceiling: it charges every
directory entry, records and `.hold` sidecars alike, against the reclaim scan's
own `_PROJECTION_LEASE_SCAN_LIMIT`, so one constant decides where the census
stops and where every prune defers. A hit bound is reported as `truncated`: the measured counts are then floors, the
derived ones (not-named, this home's share) are not printed. An unscanned
record could be the unreadable one that makes a reclaim pass fail closed, so
the report says reclaimability is unknown rather than promising a drain. A
backlog left by a build that predates the reclaim is thereby visible without
`ls`, and its drain can be watched. Above
`skill_view_ceiling` over `_SKILL_VIEW_BACKLOG_WARN` (at least 128, two per
authored agent spec, the same number the projection enforces, so a host the doctor warns about is a host whose
next spawn has already fallen back to its authored agent; the number is sized
for the IDE's drop-down over the measured steady state -- 35 views for 34
authored agents on a heavily used host, since global agents share one view
across workspaces and only a project agent or a workspace with its own
inheritance setting mints more -- not for kiro-cli's start cost alone, which
the old 2,000 net was) it warns and says exactly which share the
reclaim covers: this home's unreferenced aliases, a bounded number per spawn;
this home's lease-named aliases are described as kept while their lease is
held (the census probes no lock, so a crash-stale record is indistinguishable
from a held one and is reclaimed on the next spawn's probe); aliases another
data home owns, leased or not, never drain here; and while a lease record is
unreadable nothing is reclaimed, which the report states instead of promising a
drain. The manual fallback -- moving the aliases out of the agents directory
and their metadata directory (named by its real path under the data home) out
of the way with the gateway stopped, or with every gateway that uses the
directory stopped once another home's aliases are present -- is named without being
performed and without suggesting a delete: the doctor
cannot prove who authored a file that merely carries the prefix, and a move is
undoable.

Windows runtime teardown records the reaped return code after the owned-handle
drain, before dropping the process reference, just as POSIX teardown does. The
existing death summary is amended without changing its reason or stderr tail.

## Backend Selection

`AcpSessionHandle.active_agent` records the mode named by session configuration,
a completed mode handshake or an observed agent-switch event. A queued mode
request clears that observation until confirmation. `AcpSessionProvider` exposes
`loaded_capability_template` only for a live dedicated runtime: on Kiro or KAS
when its active mode matches its launch template, on another backend the
template its projection confirmed (`confirmed_projection_template`); shared
handles provide no full-spec loading claim. Member generation and MCP-readiness checks belong to
[session](session.md#member-capability-generations).

The `member_context` flag captures native instruction sources so essential
context delivery can deduplicate them; it does not change sandboxing or MCP
transport. Member calls use the ordinary authenticated session identity and the
gateway's canonical execution record. No member-specific ancestry proof or
filesystem-isolation capability is required.

The shared Kiro runtime carries its ordinary signed session token on eligible
unpooled `kirocrew-core` and `kirocrew-cron` stdio elements, on both `session/new`
and `session/load`. An empty broker stub list does not remove this identity
channel. Only existing, referenced managed declarations are projected; an
existing broker element wins. Disabled servers, native-only restrictions,
custom commands and registry-governed entries remain with Kiro's native loader
rather than losing their restrictions in the ACP array. A native entry without
another verifiable identity channel retains the strict caller refusal.

Under `agent.mcp_registry_mode` the array is empty by default: kiro-cli launches
the spec's `"type": "registry"` entries from the admin's catalog, which gives them
no session identity, and an element injected on `session/new` would be launched as
given, past that catalog. Identity-scoped calls from `kirocrew-core` and
`kirocrew-cron` are then refused `identity_unattestable`, and the refusal names the
admin's fix. When the admin's `security_policy.json` sets the policy-only top-level
`mcp_registry_local_control_plane: true`
(`GovernanceCeiling.mcp_registry_local_control_plane`, read through
`platform.governance.registry_local_control_plane_permitted`), the element is mounted for
`kirocrew-core` and `kirocrew-cron` only; opt-in Crew servers and builtin app
servers stay under the catalog. The policy file is a read-only keystone in the
sandbox and refused by the agent file gate, so the opt-in is the admin's alone.

`memory_mode` is fixed before provider startup and before `session/new`, including
late-start adoption. Incognito and Temporary suppress Crew raw-frame recording
and payload diagnostics, do not resume retained native context, and cannot retain
native transcripts for continuation. Shared-runtime recording latches off before
a restricted session can emit its first frame. Normal shutdown and abandoned
late starts clean the native transcript files supported by the provider. On
claude, a restricted session's `session/new` envelope also turns Claude Code's
auto-memory off (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` in
`_meta.claudeCode.options.env`; see
[claude-code-provider](claude-code-provider.md), "An incognito or temporary chat"). This
does not add a sandbox or promise control over every external provider's own
on-disk session format or crash recovery.

In the recorder's dict-key redaction, field-name keys such as `value` skip
only authorization-type ancestors, including `Proxy-Authorization`; password
and other credential ancestors still supply context, even alongside an
authorization ancestor. Non-field-name keys keep the credential-context check.

`AcpClient(acp_backend=...)` stores the id without validating it; the id is
validated at config load (`_normalize_acp_backend`, harness-parity H3), and an
unknown id fails later at the harness or launch lookup. The launch record comes
from `agent_sdk/backends_launch.py`. Current ids are `""`
(kiro-cli), `"kas"`, `"claude"`, `"codex"`, `"opencode"`, `"pi"`, `"goose"`,
`"deepseek"`, `"copilot"`, `"antigravity"`, `"strands"` and `"mimocode"`; public-build selectability is a
separate registry. The complete launch and host-capability table is in
[agent-host-contract.md](agent-host-contract.md#column-meaning). The Kiro,
Claude and Antigravity launches need additional detail here:

- `""` (Kiro CLI): `kiro-cli acp --agent-engine v2 --agent <name>` (resolved by `_resolve_kiro_bin`). The engine is pinned, never left to kiro-cli's default, whenever the binary is the pinned install (`pin_kiro_cli`) and its `acp --help` lists `v2` for `--agent-engine` (`kiro_cli.kiro_acp_engine_args`, reusing `kas_relay_help`, cached per binary identity once a probe ran). An older kiro-cli without the flag, and a kiro-cli reached only through `PATH`, get the bare argv: the `acp --help` probe is made only of the pinned install (inside the sandbox at the configured tier, `kiro_cli._sandboxed_probe`), so a `PATH` file an agent could have planted is never run for it. The Tool Search gate's read of a `PATH`-only kiro-cli is its `--version`, and that runs inside the strict sandbox or not at all (`kiro_cli_path_probe`, through `kiro_prerequisite._run_process` in strict mode with `require_crew_sandbox`), so it has no more reach than the session's own launch of the file. Measured with `initialize`: 2.37.1 answers a bare `acp` on v2, 3.0.0 answers it on v3 (the `_meta.kiro.extensionMethods` block) although its help still says "v2 when neither is set", and `--agent-engine v2` gets v2 on both. Nothing selects this launch any more: the Kiro CLI harness is removed, and config load reads a stored Kiro CLI pick as `"kas"`, which takes the launch below ([harness-parity](harness-parity.md) H1). Its code stays until the RFC's Phase 4b deletes it. Per-session kiro settings are layered in via the workspace overlay `<work_dir>/.kiro/settings/cli.json` (written by `AcpProvider`, not the client): reasoning **effort** (`chat.modelDefaults`) and **MCP Tool Search** (`toolSearch.enabled` + activation thresholds from `agent.tool_search_min_pct` / `tool_search_min_tokens`, gated by `agent.tool_search`, default on) — see providers.md.
- `"claude"` (`ACP_BACKEND_CLAUDE`): `claude-agent-acp` (resolved by `_resolve_claude_acp_bin` → `(list[str] | None, str)` (argv plus the augmented PATH actually searched)). Resolution order: `CLAUDE_AGENT_ACP_BIN` env var, then a **project-local copy** (`_resolve_vendored_claude_acp` — `<node_modules>/@agentclientprotocol/claude-agent-acp/dist/index.js` found under the roots `_vendored_acp_roots` returns: the package's optional `_vendor/node_modules` copy and `$KIROCREW_PROJECT_DIR/node_modules`; needs no global npm install or network), then `mise which claude-agent-acp` (respects MISE_DATA_DIR and all mise config), then a direct glob under mise's Node installs dirs (`_mise_node_installs_dirs` — `<mise-data>/installs/node`, roots from `env.mise_data_dirs` so MISE_DATA_DIR / XDG_DATA_HOME are honoured, and without them mise's own default, `~/.local/share/mise`, and on Windows `%LOCALAPPDATA%\mise` then `~/.local/share/mise`, which mise used there before; the version folders are ranked by `env._node_version_key`, the highest numbered version first and an alias folder such as `lts-iron` last, and in each installs dir the first folder holding the adapter wins; mise's Windows Node keeps no `bin` folder, so on Windows this rung finds nothing), then augmented PATH (`env.augmented_path` — mise shims, `~/.npm-packages/bin`, `~/.volta/bin`, n's `~/n/bin` and `~/.n/bin` (every `env._NODE_MANAGER_DIRS` shim dir, where `npm i -g` under that manager lands), `/opt/homebrew/bin`, plus EVERY per-version manager bin dir via `env.node_all_bin_dirs` (mise/asdf/nvm/fnm, all installed versions — a global npm binary can live under any of them) and, behind the inherited PATH, a Node unpacked into `~/.local/node` or `~/.local/share/node`, so a non-login launchd/systemd gateway also finds globally-installed binaries; an operator's `KIROCREW_NODE_BIN_DIR` leads every one of these, so an adapter installed under that Node runs on it ([mcp](../../architecture/mcp.md))). Nothing vendors the adapter into a build; `install.sh` provisions it with `npm install -g @agentclientprotocol/claude-agent-acp`. `_resolve_vendored_claude_acp` is the claude spelling of the ONE project-local check shared by the three Node adapter resolvers (`_vendored_adapter_entry`; codex-acp and pi-acp call it with their own entry and marker): a copy is accepted only when the adapter's dependency marker `@agentclientprotocol/sdk` is reachable the way Node resolves a bare import from the entry script's **real path** (`os.path.realpath`, then `node_modules` directories walked upward from there -- `_node_module_search_dirs`). An ordinary `npm install` satisfies that at the hoisted root; a `file:` / `npm link` install is a symlink whose dependencies sit under the link target's own `node_modules`, which the real-path walk reaches, so a linked adapter is accepted rather than falling through to the global copy on PATH. An entry whose dependency is reachable nowhere is still skipped in favour of the next candidate instead of being spawned and crashed, and the skip is logged once with the entry, the dependency and the real location, so the fall-through is never silent. For scripts under mise installs, returns `[node, script]` (the interpreter from `_resolve_node_for_script`: the version's `bin/node`, on Windows the `node.exe` in the version folder itself, and none for a file there with a runnable Windows suffix such as a `.cmd` launcher) to bypass `#!/usr/bin/env node` shebang resolution which fails in non-interactive daemon contexts. For standalone binaries, returns a one-element list holding the binary's path; an executable npm bin is returned alone too and runs as-is, its `#!/usr/bin/env node` picking the Node, and when that shebang finds no `node` on the child's PATH the spawn refuses the launch with a message naming Node.js (`_refuse_claude_without_node`, [claude-code-provider](claude-code-provider.md)). Pre-spawn the client writes `<work_dir>/.claude/settings.local.json` (with `permissions.defaultMode` only when the session requested a mode), so a session that requested none starts in the mode the user's own settings name. In `default` the adapter routes every tool decision its own rules and defaults do not settle back to Kiro Crew via `session/request_permission`. `_pin_claude_starting_mode` moves an `auto` or `bypassPermissions` start to `default` before the first prompt on the exclusion path and on a Side Chat session; with `KIROCREW_CC_PIN_INHERITED_MODE` on (off by default) it does the same on every session that carries Crew's MCP array and requested no mode, on an adapter at or above `CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`. This makes claude-agent-acp participate in the same approve / trust_reads / trust / yolo protocol as kiro-cli — dashboard, subagents, channel agents, cron, and heartbeat all share the path. Kiro Crew still enforces per-tool security via `HooksConfig.auto_deny_tools` (evaluated by `HookManager.on_tool_call` in `hook_runtime/hook_manager.py`) on every `session/request_permission` event. `CLAUDE_CONFIG_DIR` (an isolated config root, distinct from the project-scope `<work_dir>/.claude/settings.local.json` the client writes itself) is **not** set by this core: the launch tail (`launch.launch`) merges a caller's `extra_env` into the child environment, so an edition can point the adapter's `SettingsManager` and the SDK at a seeded root, but with nothing supplied they read the user's global `~/.claude` — which is a live gate-bypass hazard for inherited `permissions.allow` entries, recorded as a known gap in claude-code-provider.md. The env also carries `CLAUDE_CODE_EXECUTABLE` (claude backend only, set by the Claude adapter's `apply_spawn_env` when unset): the adapter delegates the model turn to `@anthropic-ai/claude-agent-sdk`, which needs a per-platform native Claude binary (~250 MB each) shipped as npm `optionalDependencies` that the website install omits — so the vendored closure does **not** include it and the SDK fails `session/new` with `Claude native binary not found for <platform>`. The SDK does **not** search PATH for `claude` itself (so the host merely having the external agent CLI installed is not enough), and bundling a quarter-GB binary per platform is not viable; instead `_resolve_claude_code_executable` finds an existing `claude` (`CLAUDE_CODE_EXECUTABLE` override → `mise which claude` → augmented PATH incl. `~/.toolbox/bin`, where a managed distribution may ship the external agent CLI) and the adapter forwards it to the SDK as `pathToClaudeCodeExecutable` (no version check). If none is found the var is left unset so the adapter's native-binary error surfaces rather than a guessed bad path. The warning is skipped when the SDK's own per-platform package (`@anthropic-ai/claude-agent-sdk-<platform>-<arch>[-musl]`) holds a `claude` file (`_sdk_bundles_native_binary`, which walks up from the adapter's entry script the way Node resolves it, starting from the script an npm Windows shim launches when the cached argv is that shim); otherwise it names the coming failure. An explicit operator-set value wins on every other launch. A required run's launch names the adapter's own build (`required_run_claude_code`), whatever value the operator set.
- `"antigravity"` (`ACP_BACKEND_ANTIGRAVITY`): the ACP Registry's standalone
  `agy_acp_server` runtime, launched with its sibling `localharness_external`
  helper. `ANTIGRAVITY_ACP_BIN` may name the main executable and
  `ANTIGRAVITY_HARNESS_PATH` the helper; otherwise Crew resolves them through
  mise, PATH and the sibling directory, treating the pair as one install. On
  Linux the argv adds `--uid=` (`ANTIGRAVITY_LAUNCH_ARGS`), the binary's own "do
  not switch user" value, which the ACP Registry passes too: without it a server
  started as root drops itself to `nobody`. The server is pinned to the verified
  releases `ANTIGRAVITY_VERIFIED_VERSIONS` (`1.4.4` and `1.5.2`), an explicit list
  rather than a range: the handshake refuses any other version. The refusal text
  carries `ANTIGRAVITY_INSTALL_HINT`, which says that Kiro Crew verifies `1.4.4`
  and `1.5.2` only, refuses other versions, and names the `1.5.2` archive
  (`ANTIGRAVITY_VERIFIED_VERSION`, the release `kas-node-watch.yml` compares with
  the ACP Registry). The backend card
  carries `antigravity_install_hint()` instead: this host's archive URL plus the
  same version rule (the generic hint on a host no archive matches), sent as
  `install_instructions` text, never as a copyable `install_command`, since a
  download and an unpack is no one-line command. The card's sign-in caveat (`sign_in_remedy` in
  `agent_sdk/host_auth.py`) says it too, so an installed card shows it. The dashboard shows
  both messages in its own language through catalog rows holding their exact English,
  one row per sentence group (`agentHarness/serverCopy.ts`), which
  `test/test_harness_server_copy.py` pins to these strings: reword one and update its
  rows and translations in the same change. The child always receives the resolved helper in
  `ANTIGRAVITY_HARNESS_PATH`. Crew writes
  `mode=default` before the first prompt and stops a session whose
  `current_mode_update` names any other mode, so a mode a later release adds or
  renames is refused too; a `config_option_update` moving `mode` off `default`
  stops it the same way. The
  spawn arms the completed-unasked tripwire (`_unasked_shell_tripwire`,
  `AcpClient._tripwire_pi_gate`): a call that completes with no permission request
  stops the harness unless it is one of the read-only built-ins in Antigravity's
  `HARNESS_UNASKED_TOOL_IDS` row, named from the `Running <name>` title 1.4.4 gives
  an unasked read. It is fail-closed, so any other unasked call, a read whose name
  was not recorded included, ends the session after that call ran. One allowed
  ask vouches for one call under another id: 1.4.4 and 1.5.2 ask about a new file as
  `Run create_file?` and writes it as a new `Running edit_file` step under its own
  id, so that step passes when it opened after Crew allowed a non-MCP ask for the
  same single path and the ask is still allowed when it completes
  (`acp/antigravity_new_file_ask.py`); every other unpaired call still trips. After
  a step error Antigravity reports every call still open as `failed`, and a
  still-running call Crew allowed then completes under the same id; so a `failed`
  update for an id Crew allowed, or for a new-file step its allowed ask vouches
  for, leaves a per-id record that lets at most one later `completed` of that id
  pass. Its
  `configOptions` `model` select is the canonical id vocabulary; the separate
  `thinking_level` select carries effort. The response's `models` rows combine the
  two (for example `gemini-3.8-flash-high`), and that combined value is not a model
  switch the runtime applies.

When the Claude adapter is not found, the spawn error reports the augmented PATH
captured by that resolution attempt. The failed result and its PATH are cached
together so a later environment change cannot make the diagnostic claim it
searched elsewhere.

**Kiro executable resolution at spawn.** Trust is "the CLI runs": any resolvable
executable Kiro CLI launches for ACP, regardless of install source, owner, or
fixed path — Kiro Crew is not the authority on where Kiro CLI is installed, and
Kiro CLI's own self-updater legitimately rewrites its bytes as the user, so an
install-source/owner/path/codesign gate would strand real installs (toolbox,
Homebrew, winget, a self-updated `/Applications` bundle) with no recovery path.
On Windows the fixed candidates include the native per-user install at
`%LOCALAPPDATA%\Kiro-Cli` before the machine-wide `Program Files\Kiro-Cli`
location. After the inherited `PATH`, discovery also checks the shared set of
standard user tool directories, preserving managed installations without
hardcoding package-manager-specific paths. Discovery therefore sees a CLI
installed after the desktop gateway started even though that process retains
its old `PATH`. When resolution fails, the spawn error names this same bounded
set of searched directories rather than claiming only the inherited `PATH` was
searched.
`snapshot_trusted_acp_executable` refuses only a non-runnable candidate and
returns the resolved path; `TrustedAcpExecutableSnapshot` carries only
`launch_path`.

**The CLI is always launched IN PLACE — never from a copy.** Kiro Crew execs the
binary at the path it resolved, on every platform. This is a hard requirement,
not a preference:

- **Kiro CLI 2.15+ is a multi-call binary.** It dispatches subcommands by
  exec'ing a SIBLING executable (e.g. `kiro-cli-chat`) that it locates relative
  to its own executable path — on macOS by finding `.app/Contents/MacOS/` in that
  path. Copying the binary into a flat private directory strands the sibling, so
  every dispatch fails with `No such file or directory (os error 2)` and ACP dies
  at the handshake with `process exited (rc=None)`.
- The same breaks any launcher that resolves adjacent resources: a multiplexer
  dispatching on `argv[0]` (`~/.toolbox/bin/kiro-cli` → `toolbox-exec`), a
  wrapper reading a sibling registry, or a self-updating install whose real
  payload lives beside it. The launch path is therefore the path the caller
  resolved, **not** its realpath. One exception, a pod child only: its remapped
  `$HOME` puts the sibling nowhere, so `apply_pod_bundle_spawn` resolves a
  symlinked `argv[0]` **onto a verified `<name>.app/Contents/MacOS/` target only** —
  same basename, executable, with a `<basename>-` sibling beside it. Verifying the
  whole layout, not just that the link resolves, is what keeps the exception off
  the `argv[0]`-dispatching multiplexer above and off any wrapper that finds its
  resources through the path it was invoked by. Crew's launcher still takes the
  sandbox, though not for the bundle swap's reason: no shim is in this chain, and
  delegating would skip Crew's seatbelt for an internal sandbox whose behaviour
  under the pod's remapped `$HOME` Crew cannot verify.

No copy-then-exec strategy (a sealed memfd, a verified private copy) is used for
the Kiro CLI. The threat such a copy would close is an attacker who already has
write access to the user's own machine, which the rest of the product does not
defend against either, and its cost is breaking every multi-call and multiplexer
install outright. The
spawn still passes an explicit `is_kiro_cli` classification to `wrap_argv`, so
macOS internal-sandbox delegation never depended on a private launch-path
basename, and Windows can grant its Kiro-only delegation without trusting a
filename heuristic. Resolution runs off the event loop (`asyncio.to_thread`, shielded so a
cancelled caller still lets the worker settle).

## Tool Permission Protocol

`session/request_permission` is the single inbound channel. The agent sends:

```jsonc
{ "method": "session/request_permission",
  "params": { "sessionId": "...", "options": [PermissionOption], "toolCall": ToolCallUpdate } }
```

**Unknown server→client requests are answered, never dropped.** `session/request_permission` and the elicitation request (`elicitation/create`, and on KAS `_kiro/mcp/elicitation`; see *MCP elicitation*) are the inbound *requests* `AcpClient` implements. `AcpSessionHandle` serves three more, all KAS-specific: `_kiro/hooks/list`, `_kiro/hooks/sessionStart` and `_kiro/hooks/executeHook`, answered from `acp/kas_wire.py` (see agent-host-contract.md, which states the four gates `executeHook` passes before anything spawns). `_kiro/hooks/executeHook` is routed there only while hooks are announced in the handshake (`kas_wire.hooks_announced()`); `KAS_CLIENT_CAPABILITIES` announces none today, so it is answered `-32601`. They are matched in that handle's own dispatch loop, ahead of the shared classifier, precisely so the classifier keeps reporting them as unknown on the `AcpClient` path — which serves no hooks surface, and where naming an action no branch handles would leave the request unanswered instead of refused. Any other server→client request (method **and** id — e.g. `fs/read_text_file`, `terminal/create`) is classified by `_process_message` as `"server_request_unknown"`. Every prompt dispatch site (`send_message_stream`, `_dispatch_events`, `_read_prompt_response`) handles that action by calling `_reject_unknown_server_request`, which replies with a JSON-RPC `-32601` (`JSONRPC_METHOD_NOT_FOUND`, "Method not found") error via `_send_error`. Without this, JSON-RPC semantics leave the agent blocked forever on an unanswered request — the turn hangs. Notifications (method, no id) are unaffected and still classified `"skip"`.

`PermissionOption` field names differ between backends — kiro-cli uses `id`/`label`, claude-agent-acp uses `optionId`/`name` (per the public ACP spec). `_build_permission_event` reads both and remembers the optionIds keyed by `kind` (`allow_once`/`allow_always`/`reject_once`/`reject_always`) on the request id — recording an entry when **either** an allow option (for `approve_tool`) **or** a reject option (for a clean `reject_tool`) was advertised. `approve_tool(request_id, *, always=False)` echoes the matching allow id back, so the host doesn't need to know whether it's talking to kiro (`"allow_once"`/`"allow_always"`) or claude-agent-acp (`"allow-once"`/`"allow-with-updates"`). When no recorded id replaced the canonical `allow_once` / `allow_always` (nothing recorded for the request, or an allow-always downgraded to once), both transports' `approve_tool` answer with the id the request's own event says the frame offered for that kind instead (`offered_allow_id`, reading `AcpEvent.offered_allow`: an option's explicit `kind` first, a well-known id only when it has none): claude-agent-acp refuses any id it did not offer ("Permission option was not offered"). The kind asked for is the caller's decision after any downgrade to a one-call answer, never the literal's spelling (an explicit id the frame offered is read by the kind it was offered as, `asks_allow_always`, and a one-call reading of either wins), so a one-call option offered under the id `allow_always` is sent as the one-call answer, never re-read as the frame's allow-always. A literal is matched by its kind, never by its spelling, even when the frame offers an option under that exact id: an allow-always the frame did not offer goes out as its one-call allow, a one-call allow is never answered with an allow-always, and when the frame offers no allow of the kind asked for while the literal names one of its options of another kind (an `allow_once` id offered as allow-always), the request is refused with the frame's reject option and `approve_tool` returns `False`. A frame that classified no allow keeps the literal. `reject_tool` prefers a **clean reject**: if a reject optionId was advertised it sends `outcome: "selected"` with that id. Both backends advertise one — claude-agent-acp as `{kind:"reject_once", optionId:"reject"}` (→ `behavior:"deny"`), kiro-cli as `{kind:"reject_once", optionId:"reject_once"}` — and the fallback to `outcome: "cancelled"` therefore only applies to a backend that advertises no reject option at all. The distinction is load-bearing, not cosmetic: a clean reject resolves the tool call to `status:"failed"` with kiro-cli's fixed content `"User denied tool execution"` and the turn continues to the next model-inference boundary (`stopReason: "end_turn"`), whereas `cancelled` ends the turn immediately with `stopReason: "refusal"` and no text — and drops any queued `_session/steer` as `AgentExecutionUserMessageCleared`. That is why the host's in-band deny notice (`_steer_policy_notice`) can only be folded in on the clean-reject path, and why `stopReason: "refusal"` is NOT by itself evidence of a model-side content refusal.

**Strands: classified from the gate envelope's owner, never from the card.**
The Strands CLI asks only for Strands interrupts, so every tool call asks
through Crew's gate module (`Routing.VERIFIED_GATE_EXTENSION`), and on that
harness every permission frame must be the module's envelope (`kiro-crew-gate`,
with the session nonce). The envelope names the tool, its `owner` and the
call's `toolUseId` as `toolCallId`, which is the id on the CLI's `tool_call`
card, so the request joins its card. The owner is read off the tool OBJECT
Strands resolved: `builtin` for an object `strands_harness` built for that
built-in's slot, `mcp:<server>` for an MCP tool (titled `mcp__<server>__<tool>`),
`custom` for anything else. The Strands SDK's own shell (a tool whose function `make_shell` defined) is `builtin` wherever it was built, so `Agent(tools=[shell])` still reaches the command tiers; renamed (even to `read`), it gets an owner Crew does not know and is refused. `strands_envelope_identity` derives the kind, the
shell verdict, the MCP identity and the `strands#…` harness tool id from owner
and name only (`STRANDS_BUILTIN_TOOL_KINDS`): a project tool named `read` is
`other` with no tool name, so no read-only tier and no built-in alias proves it.
The card's own `kind`, which the CLI guesses from name substrings, and the shell
verdict cached from it are never read on this harness. A frame that is not the
envelope, an unknown owner, an MCP owner with no readable server or a built-in
this build has not classified is refused as an unreadable identity. "Always
allow" stays Crew's own grant; Strands offers only `allow` / `deny`, and Crew
answers `allow` (one call) for both choices, never writing Strands' config.

Both the shared runtime and the legacy direct `AcpClient` route permission
frames through `_dispatch.build_permission_event`, including the same provenance
flags. The builder accepts string, integer, and float request ids, with booleans
excluded. A float id (`5.0`) stays a float in the pending-request maps and is
echoed unchanged by either an approval or rejection. A boolean, list, dict, or
null id produces no event. A non-null invalid id is answered exactly once with
JSON-RPC `-32600` (`"invalid request id"`) and touches no pending-request map; a
null id remains a notification and is skipped without a reply or audit row.
String-valued `toolCall` fields (`title`, `kind`, and `toolCallId`) normalize a non-string value
to an empty string before redaction, cache lookup, or event construction. A
shell-cache hit whose value is `False` sets `shell_classified=True` — it is a
resolved non-shell call, not a cache miss — and a structured-params cache hit
sets `raw_params_trusted=True`.

**A reused `toolCallId` whose arguments contradict the cache is refused.** The id
is model-authored, so a cached entry is evidence about the call that wrote it. When
a permission request states its own arguments (`rawInput`, `input` or `params`,
the first non-empty one) and they contradict the structured params cached for the
same origin-scoped id (`_dispatch._args_name_another_call`: a non-dict on either
side that is not equal, or a key both dicts carry with two different string
values), neither side wins. `build_permission_event` builds the event from the
request's own arguments with every cache read as a miss, so it carries no trust,
and marks it `AcpEvent.tool_call_id_reused`. Every site that answers a permission
request refuses that event before any other refusal, consumer, card or rule sees
it: `AcpClient._refuse_reused_call_id` on the turn loop and on `_handle_permission`
(whatever the session judges; SEL reason `tool_call_id_reused`, no host notice,
like the identity-drift refusals beside it) and
`AcpSessionHandle._refuse_reused_call_id` on the handle (SEL error
`tool_call_id_reused`, host notice cause `reused_call_id`). Arguments that equal the
cached ones, extend them with keys the cache lacks, or are absent keep the cached
provenance, and so does a `command` that shell-splits to exactly one word, the
cached command: codex-acp strips `bash -lc` off an approval's command but leaves a
script that needed mixed quoting (an apostrophe in a double-quoted title, a heredoc
body) quoted, and refusing it answered every such command `cancel` with no card,
YOLO included (#44389). The same holds the other way round for the whole shell line
codex ran, `zsh -c "<script>"`: codex-acp's tool_call frame keeps that line when codex
read the script as several actions (two `sed` reads joined by `;`;
`CommandReporter.ts`), while the approval it sends afterwards is stripped of the shell
(`CommandUtils.ts` `stripShellPrefix`). The cached line is split as shell words
(`_dispatch._posix_wrapped_script`: exactly `sh`, `bash` or `zsh`, `-c` or `-lc`, and
the script), and the script must equal the approval's command or its one shell word.
Codex's shlex 1.3.0 writes a script with an apostrophe and a `$` as adjacent quoted
chunks (`"awk '{print "'$1}'"' f"`), which `stripShellPrefix` returns still quoted, so
both sides are read by the same split (#46883). Not caught: arguments sharing no key with the cache, and a non-string
value (a seeded path list); closing those needs a gateway-minted call id.

Both transports use `_dispatch.select_tool_title`; the direct client imports
it as `_select_tool_title`. A confirmed shell call prefers `rawInput.description`,
then its command, then the SDK title. A sub-agent call identified by a non-blank
string `rawInput.subagent_type` also prefers its description (for example Claude's
`Task` tool). Every other non-shell or unclassified call keeps the SDK title; its
`description` can be a functional argument such as an issue body and is not a
label. Refinements use cached parameters and `is_shell` when fields are absent,
including an explicit cached `False`. This display rule does not alter tool
identity, permission checks, reserved purpose arguments, or the delivered tool input.

The shell cache is written **only** from a usable backend `kind` string. A
`tool_call` frame that omits `kind` writes nothing — even when its
`_meta.kiro.mcpServerName` proves the call MCP-served — because a cached `False`
reads back as a RESOLVED non-shell classification (`shell_classified=True`),
which flips `AcpEvent.child_low_fidelity` to `False` and would un-gate the
content-matching auto-approve paths (title-keyed `auto_approve_tools`) for a
call whose title is agent-authored and whose mutating/read nature nothing
verified. The transport signal instead feeds the identity-only lane: the
`_meta.kiro` identity caches (below) carry it to the permission event, where
`AcpEvent.child_mcp_identity_trusted` and the CLI consumer's
`_unverifiable_shell` escape consume it without ever minting a classification.
The same identity is what an identity-keyed grant matches for such a child —
the hook gate's `auto_approve_tools` pattern (matched against
`@server/tool` rendered from the identity, never the title, for an
MCP-identified call) and the app-own-server and app-own-tools grants, reported as
`ToolHookResult.identity_grant`, and the TrustDropdown's `approval_command`
key — so the user's narrow allowance covers the child's call to that tool
without a session-wide trust grant (`security.md` § Child-fidelity split).
A miss keeps reading as an absent classification. Classification reads the
whole frame through `_dispatch.classify_tool_call`, not the `kind` alone: a
kiro-cli frame reporting `kind: "execute"` caches `True` whatever its
`_meta.kiro` says — that identity never waives a shell check — while a
codex-acp frame carrying the adapter-authored `_meta.is_mcp_tool_call` marker
is an MCP call the adapter happened to build with its shell builder, so it
caches `False` and takes its trusted identity from the adapter-resolved
`rawInput.server`/`rawInput.tool` pair. A marker with an unreadable pair
resolves nothing (the shell cache stays unwritten), so the permission event
stays low-fidelity rather than earning a minted non-shell verdict.

A codex sub-agent's parsed read, search or list-files approval is judged as the
same child's `unknown` command with the same text and cwd
(`acp/codex_child_reads.py`, issue #54524). codex-acp (2.13.0) builds the
`tool_call` frame of a command Codex parsed as ONE `read`, `search` or
`listFiles` action with a kind and a title but no `input`, so no `rawInput`
reaches the params cache and a child's request for it was low-fidelity. The
approval request for the same item carries `rawInput: {command, cwd}`, built
from Codex's own approval params (the command Codex runs once approved); to a
client that is not an AIR client, codex-acp renders every command approval with
`kind: "execute"` (`applyStandardFields`), so the request's own `kind` is not
read. `build_permission_event` records that copy as `AcpEvent.codex_read_command`
only when every guard holds: the codex backend, no gate envelope, no reused-id
refusal, a cached NON-shell verdict from a frame `codex_tool_name` named
`exec_command` (a `read`/`search` frame with no `rawInput`), no cached params and
no MCP server, a request titled as codex-acp titles the approval of an item that
already started as one read, search or listing (an item that did not start is
titled with its command, and a network ask of any protocol with
`<protocol> network access to <host>`), no request `content`, and a `rawInput`
holding only a non-empty string `command` and an absolute `cwd`. The guards
decide only when the request is rebuilt, never whether a command is allowed. In
`AcpSessionHandle._build_permission_event`, for a request under a child's
`sessionId`, `rebuild_as_unknown_command` reads the frame codex-acp sends for an
`unknown` command (`kind: "execute"`, title and `rawInput` the request's
command) with Crew's own `parse_session_update` into FRESH caches (a cache the
handle passes as `None` stays `None`; the handle's own caches and the wire
message are not touched), and builds the request again, titled with the command,
from them with every other keyword unchanged. A script that the adapter quoted whole is
kept beside it without the quotes (`AcpEvent.stated_commands`), for what can only refuse.
The stores and stamps that follow
(`_permission_gate_events`, `sub_session_id`, `child_calls_marked`, the
fidelity-unaware-consumer check) apply to the rebuilt event. It is then the same
shell event the child's unknown command gets: the deny and shell-class rules
read its command, and the mode decides. Crew parses no shell text of its own for
it. A main-thread request is never changed.

One exception fills a shell-cache MISS from the permission request itself, and
only on KAS (`build_permission_event(kas_consent_meta=True)`, set by both
transports when the backend is KAS). A KAS sub-agent spawn's `tool_call` frame
(`_meta.kiro.kind: "agent-subtask"`) is taken by
`AcpSessionHandle._handle_kas_subagent` for the sub-agent roster (which also
notes, for the gate, which sub-agent that tool call starts:
`kas_engine_child_grants.note_start_frame`, security.md § KAS native sub-agent
ceiling) and never
reaches the shared parser, and its toolCallId is synthetic
(`invoke_subagent_<id>`), so every cache misses and the request would reach
`_unverifiable_shell` unclassified and be refused. The request carries the
engine-written `_meta.kiro` block, and `_dispatch.kas_consent_tool` reads it:
when the toolId is `invoke_sub_agent`, `consent.capability` is `subagent`,
`consent.resource` names the target agent and no `command` field is present,
the miss resolves to a non-shell verdict (`shell_classified=True`,
`is_shell=False`), `tool_name` is set to the Crew name `use_subagent`, and
`spawn_target` carries the target. The deny floor, `auto_deny_tools` and the
`tools` ceiling are then asked about `use_subagent` rather than the title
alone, and `HookManager.on_tool_call` judges `spawn_target` against
`capabilities.spawn` (the gate on, the target in its `agents` scope: the two
questions `subagent._vet_spawn_governance` asks on Crew's own spawn path)
inside `_governance_denial`, on the same ceiling and profile it resolved for
the `tools` question, before any grant or prompt. That profile is resolved for
the calling agent, so a profile bound to the spawning agent's name applies, and
an evaluation error refuses the spawn. Because an auto-approved spawn raises no request at all,
the shared `governance.may_skip_gate` withholds `use_subagent` from every
`allowedTools` writer, and so from the `subagent` rule on the wire and on disk,
while the ceiling or any configured profile restricts `capabilities.spawn`
(governance.md § `allowedTools`). Any other
shape stays unclassified. A sub-agent `toolId` among them (no target, a blank one, or a
per-agent `subagent_<id>`) still meets `capabilities.spawn` at the gate
(`hooks.names_subagent_tool`): spawning off refuses it, and so does an `agents` scope that
refuses some agent (a deny list with entries, or an allow list without `*`), because Crew
reads no target from it (a per-agent `subagent_<id>` whose `consent.resource`
names an agent included; `invoke_sub_agent` naming the agent is judged on that name).

kiro-cli also accepts `subagent` for this tool. The KAS projection reads it as
`use_subagent` in `tools`, `allowedTools` and `excludedTools`
(`tool_names.canonical_kiro_cli_tool_name`) before the ceiling is asked, so the
alias mounts, grants and excludes what `use_subagent` does, and the ceiling never
sees a second spelling.

**Crew-answered built-ins on KAS.** `kas_agents.to_client_custom_agent` records the
shell/filesystem built-ins the spec grants (which the KAS policy keeps at `ask`), `code` aside, under
`kas_permissions.CREW_ANSWERED_BUILTINS_KEY` on the projected entry.
`_dispatch.attach_kas_custom_agents` drops every key in `CREW_ONLY_ENTRY_KEYS` from
the wire copy, so the engine never sees it. `KasHarness.record_session_projection`
stores the active agent's set on `AcpSessionHandle.kas_crew_answered`
(`kas_agents.projected_crew_answered`, exact id, no first-entry fallback), and a KAS
mode switch replaces it by wire id (`switched_crew_answered`; a mode the batch does
not carry answers empty). `session_handle_permissions._build_permission_event` copies
it onto `AcpEvent.spec_granted_builtins` for a request on the handle's own session,
and for the tool call of a native KAS sub-agent that is the shipped
`kirocrew-helper`, in a session whose registration mounted it
(`_shipped_helper_mounted`): the only child the session's agent can start, or the
one the engine names on that request as the helper at depth 1
(`_child_is_the_shipped_helper`, `kas_wire.requesting_subagent`,
`_stamp_parent_grants`, security.md § KAS native sub-agent
ceiling), or one of the person's own agents the mount registered, named by the
engine the same way, less the refs of MCP servers it does not share and of
built-ins its own rules ask about (`_stamp_own_agent_grants`); a child-routed request (`sub_session_id` set), any other native KAS sub-agent's tool
call (its scoped id is in `_native_child_tool_call_ids`, recorded from the
`agentSubtaskId` frame, though it carries the parent's sessionId; or the engine
names a sub-agent on the request, which is how a sub-agent's own dispatch of
another is told), a request naming
no tool call, and every other backend carry the empty set. The legacy per-session `AcpClient` sets nothing, so a KAS call there
still prompts. The gate's `spec-builtin-grant` row is what reads it (security.md
§ KAS spec built-in grant). It never sets `is_shell` True, never overrides a
cache hit, and grants no provenance: `raw_params_trusted` and
`mcp_identity_trusted` stay `False`, so a child spawn stays
`child_low_fidelity` and title-keyed auto-approve stays gated for it exactly
as for any other child request with no trusted params.

For a CHILD event, the identity lane only helps a consumer the handle actually
delivers to: the session handle fail-closes every low-fidelity child permission
request whose consumer never set `child_fidelity_aware`
(`child_low_fidelity_unaware_consumer`), steering the `surface_policy` host
notice before the reject. That reject, like a child request the pre-turn drain
rejects as stranded between turns, yields a `Blocked:` `EVENT_SUBAGENT_ACTIVITY` notice
whose `auto_reject_reason` (`AUTO_REJECT_MISSING_SECURITY_CONTEXT` /
`AUTO_REJECT_STRANDED_BETWEEN_TURNS`) and `title` (the bounded, redacted tool
title) ride beside its unchanged English `text`; the dashboard turns them into a
localized notice token, and every other consumer keeps reading `text`. The dashboard runner and `kirocrew
chat` both opt in — the CLI qualifies because its approval path runs no
content-matching auto-approve: hook gate, then the `_unverifiable_shell`
fail-close, then an interactive prompt that shows only non-model-authored
context (the cached command, the `_meta.kiro` identity, the target path). The
opt-in admits every low-fidelity child event, not just MCP-served ones, so the
CLI's own first check re-applies the boundary: a low-fidelity child event is
rejected (`child_unverified_context`) unless its identity is verified, consumed
as `not child_unconditional_grant_eligible` — the same hoisted expression the
other grant-path consumers use, never a re-spelling — the
trusted transport identity is the one context that survives an empty params
cache and can be shown to the human, while a child edit with no cached
parameters would prompt without a Path line, an undisclosed write.

The raw-params cache is read without consuming it, so a repeated permission frame
for the same `toolCallId` keeps the original tool-call arguments authoritative
instead of falling back to the permission frame's agent-authored inline input. A
genuine miss may carry inline data for display, but both provenance flags remain
false and consumers that need trusted arguments fail closed.

OpenCode can send a shell permission request before the `tool_call_update` that
contains its command. If the trusted cache identifies a shell call but has no
command, the prompt loop asks the session's client class (`_defers_shell_permission`,
set on `OpencodeAcpClient`) before calling its `_defer_shell_permission`
to wait at most two seconds for the next frame.
The method reorders only a same-session, same-call,
in-progress `tool_call_update` with a nonempty command and no output, so the
normal update handler fills the trusted cache before the permission is built.
An unrelated or missing frame leaves the permission unchanged; the shell gate
then denies it. The permission frame's inline `rawInput` never fills the cache.

MiMo Code differs at the request itself: on 0.1.15 its shell tool asks
`external_directory` and then `bash` with empty metadata, and the running
`tool_call_update` that carries the command arrives separately, in either order
(both in `mimocode/session-live.jsonl`).
`_defer_mimocode_shell_permission` therefore keys on the request's category
(`_MIMOCODE_COMMANDLESS_SHELL_ASKS`, read off `toolCall.title`) as well as on the
trusted shell flag, waits at most `_MIMOCODE_PERMISSION_REFINEMENT_TIMEOUT` for the
running update (`_is_mimocode_running_input`), and leaves `bash_delete`, which asks
with `{command, deletes}` after `bash` was answered, to the dispatcher. When both
categories ask for one call, the first reorders and the second finds the command
cached. It shares no code with the OpenCode method.

MiMo Code's sessions also carry an unasked-call tripwire. The launch seeds
`permission: "ask"` and reads it back, but the harness's loopback listener can change
the outcome from outside the read-back's sight: `POST /permission/skip-all` switches
the instance to auto-allow, and `POST /permission/:id/reply` answers a pending
request before Crew does. Neither route needs a credential. The launch therefore arms
`_unasked_shell_tripwire`, and `_tripwire_pi_gate`
stops the harness on two kinds of terminal frame. The first is a call that completed
with no ask, unless the harness runs it without asking by design: a tool in the
backend's `HARNESS_UNASKED_TOOL_IDS` row (`acp/harness_tool_names.py`; `actor`
passes only when `mimocode_actor_asks_nothing` finds it starts no subagent). Its edit
tools skip the ask under its memory tree (`askEditUnlessMemory`), where no governance
rule sees the write, so the seed also sets `memory.disable_write` and the read-back
refuses a session where it is not `true`; the harness's write guard then refuses that
tree, and an unasked write anywhere trips. Under the seeded posture every other tool,
MCP tools included, asks first. The second is any call that completed while Crew's
answer to its ask was still outstanding. Crew's own answer leaves
`_pi_gate_request_tool` before it is written, so it never trails the completion. The
harness (0.1.18) also reports a finished call again: a fresh `pending` `tool_call` and,
right after it, the same terminal frame, twice for one `echo`. `_prompt_loop` passes each
MiMo Code frame through `RepeatedResults.deliver` (`acp/mimocode_repeated_result.py`),
which drops such a pair, so one run is one card, one set of hooks and one ask. A second
run under a reused id has an `in_progress` frame or an ask between its two frames, is
handed on whole, and still needs an ask of its own; its held first frame is handled before
the frame that follows it, so that ask is judged with the call announced. On the same
sessions an `always` answer is sent as
`once`: a stored `always` would stop the harness asking, and the tripwire could not
tell that from a switched-off posture. The tripwire acts after the call ran; what it
guarantees is that the call is the last one.

MiMo Code names an MCP call only by its fused `<server>_<tool>` title, on the
`tool_call` and the permission frame alike, with no `_meta` identity, each half's
characters outside `[A-Za-z0-9_-]` written as `_` (two outside the BMP). As on
opencode, Crew names no `(server, tool)` pair and recovers no real name: the gate
judges the fused title, `qualified_harness_tool_id` splits it into candidate
`@server/tool` names for harness-id hooks (`_mimocode_mcp_splits`), governance's
`mcp` scope is not asked, and a rule for `@ops/repo.delete` does not meet
`ops_repo_delete`. A spec's per-tool denies are written into the harness's config
under the fused id (`mimocode_tool_id`) and read back. A server switched off whole
that the harness mounts from its own config (`HarnessReadBack.disabled_servers`) refuses
the session at the read-back. On a host whose ceiling or any configured profile
constrains `mcp` at all (`governance.mcp_scope_governed_now`), a session that would
mount any server, Crew's array or the harness's own config, is refused after the
read-back with a remedy naming the servers (`_mimocode_governed_mcp_issue`), and a
running session asks again at every permission request and before every approval,
because a ceiling can be installed mid-process (`_tripwire_mimocode_governed_mcp`,
`approve_tool`). That config (`mimocode.json`, `.mimocode/`) is the only source of
servers besides Crew's array: `MIMOCODE_DISABLE_CLAUDE_CODE_MCP` is pinned on every
child (`_MIMOCODE_PINNED_ENV`), so Claude Code's `~/.claude.json` or a checkout's
`.claude.json` cannot start a server the read-back never named.

When the opencode or MiMo Code config read-back cannot run, exits non-zero or prints
nothing parsable, its remedy (`_opencode_readback_remedy`,
`_mimocode_readback_remedy`) says that Crew's run differs from a terminal run: it
carries Crew's seeded permission in `OPENCODE_CONFIG_CONTENT` or
`MIMOCODE_CONFIG_CONTENT`, a scrubbed environment and, when one is on, the sandbox
wrap, so a plain run of the harness's `debug config` can pass where Crew's failed. It
offers a retry in place first. The plain run comes last, and it shows only a broken
install. The child's stderr is never quoted (`_readback_detail_with_diagnosis`).

Two shared surfaces carry a MiMo Code row of their own. `agent.env` refuses the
whole `MIMOCODE_*` namespace with the opencode one (`AGENT_ENV_DENIED_PREFIXES`,
`config/sections_agent_env.py`): Crew hands the harness its config in
`MIMOCODE_CONFIG_CONTENT`, and the namespace also holds the asking-posture
switches, the credential relocation and a whole credential store
(`MIMOCODE_AUTH_CONTENT`). And `build_permission_event` adds the canonical argument
spelling beside the harness's own on this backend's permission events only
(`harness_tool_names.HARNESS_PARAM_ALIASES`, 0.1.15: `notebook_path` as
`file_path`, `patch_text` as `patchText`), so the security gates' path and patch
readers stay unaware of the backend; the harness's key is kept, a canonical key
already holding another value is given both as a list, and a non-string patch
envelope is refused as unverifiable. Pinned by `test_acp_mimocode_backend.py` on the
live `notebook_edit` capture. claude has a row of its own, `notebook_path` as
`file_path`, for `NotebookEdit` ([security](security.md) § claude spec allowlists).

The host always sends one-shot approvals (`always=False`, the default). Kiro Crew — not the agent — owns the trust scope (`slot._trust`, `slot._trust_reads`, `slot._trusted_patterns`, `safety_override`, `channel.trusted`, parent session `approval_policy`). Per-call `session/request_permission` is required so Kiro Crew's PreToolUse hooks (`auto_deny_tools`, sensitive-path checks, credential redaction) fire on every tool invocation. The `always=True` path is reserved for a future "skip Kiro Crew hooks for this exact tool" feature; no caller passes it today.

### Approval floor in `approve_tool` (`permission_floor.py`)

Both transports' `approve_tool` methods (`AcpClient`, `AcpSessionHandle`) run the
tool gate's security tiers before sending an `allow`: `_build_permission_event`
records each event by request id in `_permission_gate_events`, and `approve_tool`
pops it and calls `permission_floor.refusal_for(event)` off the loop. A SECURITY
deny (the denied-command floor, the sensitive-path read and write checks, the
unverifiable-shell refusal) or an id with no recorded event is answered with
`reject_tool` and a `rejected_transport_floor` SEL row; a gate that cannot be
built or consulted refuses (fail closed). Refusal reasons keep their original text
for the in-band result, while operator logs and SEL metadata use the shared
fail-closed redaction helper. A refusal of a recorded event steers the host notice
(`_steer_host_deny`, cause `DENY_CAUSE_POLICY`) into the turn after the
audit row and before the `reject_tool`, while the request is still unanswered; KAS and
kiro-cli otherwise hand the model their fixed "rejected" text and the model reports a
denial nobody made. A backend without refusal steer, and an id with no
recorded event (no title to name), send the reject alone. Both methods return `True` only after they send an
allow answer and `False` when this floor sends a rejection instead.
Every production caller consumes that result before it records approved state or
activity. This transport consultation is uncounted and writes no
`governance_decision` row (`hooks.uncounted_gate`) because the consumer's
identity-bearing consultation owns the gate decision and its audit.
Governance (identity-scoped policy) stays with the caller identity: approval
consumers call `HookManager.on_tool_call` or `refusal_for(event,
session_key=..., agent=..., security_only=False)` before their approval tiers.
This includes `stream_and_collect` under `AUTO_APPROVE`, the `AcpClient` internal
auto-approve path, the evaluation runner, and the code-review pool. When an
automatic helper resolves a request, it calls the shared identity-aware
`refusal_for` body off the event loop. Provider adapters only forward an approval
from a consumer that has completed that consultation.

A caller may also pass `withdraw_if`, a predicate both `approve_tool` methods read
after the floor's thread hop and again under the stdin write lock right before the
allow frame is written. `AcpClient._send_response` takes it in its `before_write`
check, ahead of a timed grant's deadline. `AcpRuntime.send_response` takes it as
`withdrawal_check`, which runs ahead of the runtime's own liveness check
(`_refuse_write_if_dead`), while the deadline stays in `before_write`, which runs
after that check: a runtime that died during the lock wait raises `AcpRuntimeDead`,
so the caller takes the session-reset recovery instead of asking a person about an
ended grant. Once `withdraw_if` holds, no byte of the allow is written, the request's
records (`_permission_gate_events`, `_permission_options`, and the client's
gate-extension mapping) are put back, and `permission_floor.ApprovalWithdrawn` is
raised: the request is still pending, and the caller answers it once. Both
providers declare the keyword with the class attribute `approval_withdrawable`;
`tool_permission.AcpWire` passes a sub-agent's stop predicate (`Policy.stopping`)
only to a provider type that declares it.

### Batch write guard in `approve_tool` (`batch_guard.py`)

On by default through `hooks.batch_write_guard` (default `true`; the JSON
boolean `false` turns it off, while a quoted `"false"` is dropped by config
validation with a hint and reads as the default; `guard_settings` returns off
when the load reports `config.json` or its overlay unreadable, since its
`hooks` then cannot carry an operator's `false`; see
`rfc-batch-write-guard-default-on.md`). After the floor allows a request, both `approve_tool` methods call
`batch_guard.screen_approval`, which refuses a write-class call that shares its
parallel tool batch with a producer -- a read-class call, or a call that mints
ids (`batch_guard.is_creator`: among main's write-class calls,
`work_ledger_record` with `action=create`, `gh pr|issue create`,
`git commit|push`, an `aws` `start-`/`create-` operation; and the three session
tools whose result is a new session key, `session_create`, `session_fork` and
`work_dispatch`, which stay unclassified and are never refused themselves)
-- when the write's argument text carries a token the session had not seen
(`batch_guard_tokens.tokens_of`: a 7-64 character hex id with a digit and a
letter, in either case and read lowercase, an `it_`, `chat-` or `art_` id, a 10-20 digit id, a PR number after `#`
(not in a file write's arguments, where `#333` is a colour: there such a number
is never cited and is learned when its batch ends, as the model's text is),
`pull/`, `pulls/`, `issues/`, `runs/`, `"pr":` or `gh pr <verb>` (options
before the number skipped, with a valued option's value); times are not tokens; read with
plain string checks, not regular expressions: the text is split on characters
that cannot be part of a token and each piece is tested with `startswith`,
`isdigit` and a fixed hex set, and a `"pr"` field is also read with `json.loads`
when the text is JSON). Seen means in
`BatchWindow.seen` (a `SeenTokens`, insertion-ordered, at most `MAX_SEEN_TOKENS`
keys, each text read to its first 256 KiB, kept across turns) or in another
member's own arguments. Matching is one way: a seen hex token is stored with
its 7-12 character prefixes (the lengths git abbreviates to), so a write may
shorten a sha it saw to such a length (a 13-39 character cut is not matched), but a
quoted token is looked up only as itself, so a seen short prefix never makes a
longer quoted sha seen. A token a refusal named is not learned when its batch
ends, unless a result printed it, so a guess resent next to another read is
refused again, and a prompt or model text that echoes it, whole or cut to 7 or
more characters (matched against the full refused token), does not make it seen
until a result prints it. Native
`_session/steer` and pi steers feed `note_prompt` like the other steer paths, and
`AcpSessionHandle` feeds results from the raw frame (`update_text`), not the
8,000-character display cut. The
set is fed from every prompt and steer text the transport sends (`note_prompt`),
every member's arguments and result (`printed(call_id, output)` for each update
that carries output, `settled` for the terminal one, which alone ends the call)
and the model's streamed text (`note_text`). A non-terminal update's text is
cumulative, so `printed` reads only the part after what it already read, with a
64-character overlap (and the two characters before it, a separator's or an
escape's context) so a token split there is read whole. Times are read from
there, a `:` in front refusing one at its first character, whose left neighbour
the cut lost, since a time can be glued to a word (`..._at_12:34:56`). Word
tokens are read from past a word cut at the overlap's front, so its tail is not
read as a token: a word running from before the overlap past it is longer than
any token on every read. Every other detector matches inside a window no longer
than the overlap and its two characters of context; the one
that does not, the JSON `"pr"` field parse (`json_pr_numbers`), runs on the whole
text on every update, gated as `tokens_of` gates it, and never on the cut, so a
`"pr"` nested in a JSON string is learned even when the terminal update carries
no output. `printed` reads the whole text when the update does not continue the
text read (a delta, a rewritten result), which a hash of the read prefix
decides, and the terminal update is always read whole. Any of these texts longer than
256 KiB, a call's arguments included, marks the set incomplete, a result by its
full length whatever part of it is read; arguments, results and text join the set when their
batch ends, so a value the model writes while composing a batch does not count
for it. A member's arguments are read from the frame's raw arguments
(`raw_tool_params`), not from `tool_input`, which can be a rendered edit diff
quoting deleted text. The transports' windows (`BatchWindow(gated=True)`) learn
`hooks.batch_write_guard` from `refresh_feeding`, which reads it off the event
loop (`asyncio.to_thread`) before each prompt is sent, and collect no tokens
while it is off or not yet read; the set is then marked incomplete, so a guard
switched on later in the session refuses only on proof. A loaded or resumed
session (`mark_resumed`, from `client_start` and
`runtime_session_load`) and a set that dropped keys at its bound are incomplete:
then a token also has to appear in a returned peer's result, so the guard fails
open. One exception after a resume (not after a drop): a Kiro Crew-minted id
(`batch_guard_tokens.is_minted`: a `chat-N-N` session key or an `it_` ledger id)
that the text this window saw since the resume never showed is still refused when
a creator peer is in the batch, since a create of the same batch is where such an
id comes from. Next to a plain read it passes: the restored history may carry a
worker's key or an item id. That proof also refuses on its own: a write citing
an unseen token that a returned member of its batch printed, beyond that
member's own arguments, is refused even when no peer is a read or a creator. A
plain write peer is never proof; a batch of writes is refused only when one of
them is a creator (a ledger `create`, a `gh pr create`, a commit or push) and
another write quotes an id it could mint. A `session_create` peer is such a
creator too, so a `session_send` or a ledger `bind` of its batch that names a
session key nobody has seen is refused. A to-the-second time (`07:30:45Z`) is never a token
but counts as such proof. A token in a non-write peer's own arguments (the PR a
read views) is not unseen; one only another write of the batch carries is.
A batched write the guard fails to judge (an error inside `BatchWindow.refusal_for`,
or a `tool_call` or permission request the window could not record) is refused
with `UNJUDGED_REFUSAL`, which tells the model to send it again alone.
Known gaps: a review id written as a letter prefix, a dash and digits is not a
token (no such system is named here); a token glued to a word by `_` is not read;
and `git merge`/`git tag`, `curl -X POST` and `bash -c '...'` are not
write-class; a tool stamped only with its qualified KAS id (no server field) is
not classified. MCP tools of servers Kiro Crew does not ship are never classified:
an operator entry names shell prefixes only. Text the model writes while no call
is open composes the NEXT batch, so it joins the set only when that batch ends.
Each transport keeps a `BatchWindow` of the
current batch, fed where it already tracks calls in flight (`AcpClient`:
`_extract_tool_event`, a terminal `_extract_tool_call_update`,
`_read_new_tool_results`; `AcpSessionHandle`: `_handle_update`) and reset at each
prompt turn. A claude native sub-agent's call is no member: a `tool_call` on a
child's session or stamped `_meta.claudeCode.parentToolUseId` is not fed on either
path, and a call the adapter first sent on the root session with no stamp (a
Workflow or background agent's call that asked permission before its task was
registered) leaves the window (`BatchWindow.forget`, `note_child_call`) at the
first `tool_call_update` that names it a child's, stamped or routed to the child's
session; what it held until then is still learned when the batch ends. A helper's
results reach the lead only in its Agent call's result, so its calls are not the
lead's batch. A `tool_call` that arrives while no call is open starts a new batch;
one that arrives while any call is open joins it; a member stays one after it
settles, until the next batch starts. So membership means overlap in TIME, not
one model step: on a harness that runs a step's calls one at a time the guard
never fires. A member stops counting as open at its terminal update, when the
guard refuses it (a refused call never runs, and its own terminal may never
arrive), or `OPEN_MEMBER_TTL_SECS` (600 s) after its `tool_call`, whichever comes
first; the bound keeps a lost terminal from holding every later write of the
turn in a stale batch, and can only miss a refusal, never add one. A write the
window never saw is not judged. `batch_guard.classify` reads the harness-stamped identity (never the
title) against explicit tables: file-write built-ins and Kiro Crew's own
ledger, report and send tools are writes, file-read built-ins and Kiro Crew's own
read tools are reads, and EVERY shell command outside the write table is a read
peer, mutating ones included (`rm`, `sed -i`, `mkdir`, `npm publish`): the write
set is main's. Against main the token rule refuses fewer writes batched with a
read, and adds two refusals main does not make: a write quoting an id a creator
of its batch may mint, and a write quoting a value a returned peer of any
non-write class printed. Widening the write set (file
changers, redirects, here-document-fed interpreters, more Kiro Crew tools) is a
possible follow-up. A shell command (its first 8 KiB, with backslash-newline continuations
folded, split into commands by the shared reader the security floor uses,
`security.shell_commands.read_commands`, and stepped past wrappers and
`NAME=value` by `security.argv_rules._program_args`; the guard keeps no shell
reader of its own; each command judged by its program and subcommand words,
never by argument text) is a write only for `gh pr|issue
merge/create/review/comment/...`, `gh release create|edit|delete|upload`,
`git push|commit`, a non-read `aws`
operation, and a command starting with one of the operator's own prefixes in
`hooks.batch_write_guard_commands` (empty by default; matched whole words and
read at approval time, where it applies to the call being approved and to its
shell peers, whose bounded commands the window keeps); `gh api` counts as a
write with a mutating `-X`/`--method`, or with `-f`/`-F`/`--input` and no
explicit method (a GraphQL call only for a `mutation`). Each approval also
refreshes the approved call's own member from its permission request, so a
peer whose frame named only its server is judged by the tool the request
names. Any other tool is neither, so it is never refused and never
causes a refusal. A refusal steers its reason into the running turn with cause
`DENY_CAUSE_BATCH_READ_WRITE` while the request is still unanswered, then
`batch_guard.reject` answers it: it logs `approve_tool: batch guard refused`,
writes its own SEL row (`source=batch_guard`, `outcome=rejected_batch_guard`,
`mechanism=batch_write_guard`, the reason and the session key, never the floor's
row; `debug_refusals` lists it once, class `batch_guard`, retryable), calls `reject_tool` and
returns `False`. The reason is kept per request id (`batch_guard.take_refusal`,
at most 64, bounded keys), so `tool_permission` settles that `False` as a host
refusal with cause `DENY_CAUSE_BATCH_READ_WRITE` rather than a bare
`floor_refused`, writes no `floor_refused` approval row for it, and a subagent
turn's refusal recovery carries it. A consumer that writes its OWN audit row when
`approve_tool` returns `False` (the dashboard chat path in
`dashboard/chat_turn/tool_approval.py` and `permission_prompt.py`, the Slack
ladder in `slack/handler_runtime/permission_ladder.py`, and the LLM-helpers
transport in `llm_helpers_parts/tool_approval.py`) reads the kept reason
back and maps it through `batch_guard.refusal_outcome`, so that row records
`rejected_batch_guard` (with `mechanism=batch_write_guard`) when the guard
refused and keeps `rejected_transport_floor` only when the security floor did.
On a backend with no refusal steer (`supports_refusal_steer` false: claude,
codex) the steer reaches nothing and the model reads a user's refusal, so the
dashboard chat consumer takes a guard refusal over as it takes a host refusal
(`_take_over_refusal`, bounded by `REFUSED_TURN_RESUME_MAX`): a refused row, and
the refusal recovery carries the guard's reason and its cause's retry advice.
A sub-agent's call (`sub_session_id` or `native_child_call`) is not taken over:
it is not the lead's to send again. Kiro and KAS, which steer, are unchanged.
For the LLM-helpers transport the mechanism also reaches `stream_and_collect`'s
`on_tool_gate`, so a cron run's verdict counts a guard refusal as unresolved,
never as a security block: a call the guard deferred and the model retried does
not produce the cron's "blocked by the security gate" line.
`batch_guard.take_client_refusal(client, request_id)` is the one place the kept
reason is asked of a client — the audit consumers and `tool_permission` all call
it rather than repeat the getattr/take-once/string-check steps — and it takes the
reason once, so each refused request reads it at exactly one site. Only these
rows are routed this way. Every OTHER consumer that writes its
own row when `approve_tool` returns `False` still labels a batch-guard refusal
`rejected_transport_floor`, the same as a security-floor one: the CLI
(`cli_chat.py`), the eval runner (`eval/runner.py`), the dashboard hooks handler
(`dashboard/handlers/hooks.py`), the channel and messaging transports
(`channel.py`, `messaging/driver.py`), the task planner (`task_planner.py`) and the
Auto-Improvement app's runner, in its own repository.
The guard's own `source=batch_guard` row for the same `request_id` is the
one that names the cause there.

Coverage: the tables name kiro-cli and KAS built-ins and Kiro Crew's own MCP
tools, so the guard is expected to work on the kiro-cli and KAS harnesses. On a
harness whose tool names are not in those tables most calls are neither class
and the guard rarely fires. A call an agent spec pre-approves raises no
permission request, so on its own the guard cannot refuse it; it still counts as
a peer. On KAS, while the guard is on, the projection closes that gap for the
write table's MCP tools (`batch_guard.withhold_write_auto_approval`, called by
`kas_agents.to_client_custom_agent` on the merged policy before the PreToolUse
hook asks): each write-class MCP tool the policy auto-approves (an `allow`
matches it and no `ask` or `deny` does, read as KAS reads them: an empty `match`
covers every resource, `**` crosses path segments, `*` and `?` stay in one, and a
glob it cannot read counts as covered by an `ask` or `deny` and not by an `allow`;
the match of a readable glob against one resource is a pure function of the two
strings, so `batch_guard._read_glob_matches` memoizes it, bounded, and every
decision built on it is still made fresh)
gets an
exact `ask` on its `<server>/<tool>` resource, which outranks the derived `allow`
and any relayed from the spec's own block, so a server-wide grant such as
`kirocrew-core/*` keeps every other tool, read-class ones included, auto-approved.
The `@server/tool` refs are recorded on the entry under
`kas_permissions.CREW_ANSWERED_WRITES_KEY` (Crew-only, stripped from the wire),
read into `AcpSessionHandle.kas_crew_answered` with the built-ins (a mode switch
re-reads them), stamped on the session's own permission events as
`spec_granted_builtins`, and answered by the gate's `batch-guard-grant` row
(security.md), so the write alone still runs with no prompt and only a write
batched with a read is refused here. Each withheld ref is audited through
`_audit_permission_decision` (`withheld`, "the batch write guard judges it"). A
write the spec did not grant, or the author's own `ask` or `deny` holds, is not
recorded and asks as before. With the guard off the projection is unchanged. A
live session keeps the batch it registered, so turning the guard on applies from
the next session. Not covered: kiro-cli, whose spec file `allowedTools` kiro-cli
approves itself. Known limit: the shared reader stops at a live
`<<`, so a write inside a here-document body, or after its terminator on later
lines, is not judged and passes (fail-open: the guard misses it, it never
refuses more). A second known gap is the GraphQL body the guard cannot read:
`_graphql_may_mutate` sees the literal `query`/`-f query=...` argument text, so a
body given as `@path` (read from a file) already counts as a possible mutation,
but a `gh api graphql` query whose body is supplied through a shell command
substitution (`-f query="$(cat file)"`) or a shell variable (`-f query="$Q"`)
reaches the guard as that unexpanded token, which is not `@`-prefixed and does
not start with `mutation`, so it classifies as a READ and a mutation hidden there
is not guarded. This is left as a documented gap rather than closed in code:
treating every unreadable query body as a possible mutation would make the guard
refuse more than it does today, and the guard's contract is to never refuse more
than its explicit tables name (the security floor, which runs first, is the
control that judges such a call regardless). It has been tested only at the
transport level; do one live run on the target harness before turning it on.
Pinned by `test_batch_write_guard.py` and `test_batch_guard_tokens.py`.

**A projection verdict is logged at INFO once per gateway process.** Every KAS start
projects the agent again, and every spec or skill-view build runs the `autoApprove`
filter again, so the INFO lines that state those decisions would repeat on each one
with nothing new in them. They all go through `kiro_crew.verdict_log.say`:

| Line | Where | Keyed by |
|---|---|---|
| an owner-written `autoApprove` kept | `governance._audit_auto_approve_honoured` | server |
| an authored `permissions` allow not relayed | `kas_permissions.merge_user_permissions` | agent, source, rule |
| no KAS allow rule for a shell or filesystem grant | `kas_permissions.allowed_tools_to_permissions` | agent |
| a write the batch guard keeps asking (above) | `batch_guard.withhold_write_auto_approval` | agent |
| a capability a PreToolUse hook covers | `kas_hook_coverage.withhold_hook_gated_auto_approval` | agent |
| a grant the governance ceiling withholds | `kas_agents._ceiling_permitted` | agent |
| an MCP server not declared or withheld | `kas_agents_mcp_servers._project_mcp_servers` | agent, server |
| a credential field not relayed | `kas_agents_mcp_servers._project_mcp_servers` | agent, server |
| an `oauth` block or its `mode` not sent | `kas_engine_features.carry_oauth` | agent, server |
| the MCP Tool Search decision the handshake sends | `runtime_spawn_launch._handshake_client_capabilities` | agent |
| MCP switched off for a tool-less agent | `runtime_spawn_launch._send_mcp_off_if_toolless` | agent |
| the gate row that keeps a spec off KAS's own loader | `kas_engine_loader.defers_behind_engine_loader` | agent |

A line is logged at INFO the first time its key is met and whenever its text for that
key changes, and at DEBUG while it stays the same. While the logger's gate drops INFO
(`agent.log_level` is WARNING by default) nothing is remembered, so the first start
after the level is raised says each line. The outcome no line states ends the key
(`verdict_log.end`: the allow travels, the guard is off, no hook covers anything, the
server is declared, the ceiling governs the server, `mcp.honour_auto_approve` is
off, a start leaves MCP on for a tool-less agent's key, or no gate row pins the
agent), so the line returns at INFO when the decision does. A server the projection
skips (not declared, a registry pointer, a stubbed name) ends its credential-field and
oauth keys too. A writer that declines the
opt-in for its own map, or a read-only filter pass (`audit=False`), does not end the
honoured line. The memo holds at most `verdict_log.MAX_KEYS` (1,024) keys and drops
the oldest past that. Only the log line changes: every `_audit_permission_decision`
call and every SEL row is still made on every start. Pinned by
`test_start_verdict_log_once.py`, `test_tool_search_handshake_log_once.py`,
`test_kas_toolless_mcp_off.py` and `test_kas_engine_loader.py`.

On KAS only, the same screen refuses a SHELL command whose batch holds a file
write (`batch_guard.is_file_edit`: `fs_write`, `fs_append`, `str_replace`, by
kiro-cli or KAS name, or kind `edit`) announced before it and still open
(`BatchWindow.open_edit_before`: not yet approved, or approved and not yet
terminal), when the command names that file: a word of the command (split on
whitespace and shell operators) is the write's `path`, or ends in its basename.
A write whose frames name no path counts for any command; a command that names
no open write's file (`git status` next to a write of `notes.md`) runs as before.
KAS starts a batch's calls in no fixed order, so the command could
run before the file exists (a 9 KB write lost the race 4 times in 5). Holding
the command until the write lands does not work: KAS asks one permission at a
time, so the write's own request only arrives after the command's is answered,
and a hold waits out its whole cap. The refusal steers cause
`DENY_CAUSE_BATCH_WRITE_RUN` ("the file write in this same step has not
finished; run this command again in your next step"), and its SEL row and
`tool_permission` settlement carry that cause (`batch_guard.cause_for`). It rides
`hooks.batch_write_guard`. Pinned by `test_batch_guard_write_run.py`.

The rendered tool-input cache is consumed by the first permission event, but
structured raw params remain keyed by `toolCallId` for the whole turn. A repeated
permission for the same call therefore retains the fact that a non-shell MCP tool
had arguments; it cannot be reclassified as an inputless canonical tool and match
session durable trust merely because the display cache was already consumed.

A remote (HTTP) MCP server's initial `tool_call` legitimately streams an empty or
absent `rawInput`, so the params cache stays empty and every child permission
request for such a tool is low-fidelity (`AcpEvent.child_low_fidelity`) on the
arguments half. The `_meta.kiro` identity caches are written unconditionally from
the same frame, so the permission event still carries the verified
`mcp_server_name`/`tool_name` pair plus the explicit `mcp_identity_trusted`
provenance flag (set only when BOTH cache reads hit — mirroring
`raw_params_trusted`, so an inline fallback can never count as verified);
`AcpEvent.child_mcp_identity_trusted` exposes
that verified-identity half (arguments unverified) and
`AcpEvent.child_unconditional_grant_eligible` hoists the grant-eligibility
expression for the unconditional grant paths documented in
`security.md` § Child-fidelity split.

The handshake also branches on the backend:

- `protocolVersion` in the `initialize` request: kiro-cli expects the date string `"2025-08-22"`; claude-agent-acp expects an integer (`1`, per the upstream ACP SDK schema).
- claude sends no agent `session/set_mode` (its mode ids are permission modes; `_pin_claude_starting_mode` sends one only to pin `default`) and uses `session/set_config_option` (configId `model`) instead of `session/set_model`.

Sending the wrong shape yields `-32602 Invalid params` or `-32601 Method not found`.

**`clientCapabilities` in the `initialize` request.** Both transports (`AcpClient._initialize_session` and `AcpRuntime`) send the shared `ACP_CLIENT_CAPABILITIES` dict from `acp/types.py`. Without the key the agent would assume the all-false default. `AcpClient` reads its dict from the per-backend table `client_native_children.CLIENT_CAPABILITIES_BY_BACKEND`; a backend with no row sends the shared dict unchanged, while the Claude row adds `subagents`, `session.compaction` and `session.notices`, and the Codex row adds `session.compaction` (below). The codex harness (on `AcpRuntime`) sends `CODEX_CLIENT_CAPABILITIES` from `acp/codex_subagent_wire.py`, the same dict plus `subagents: {}` and `session.compaction`; `subagents` is what makes codex-acp give a native subagent its own session; its handlers are described under "Harness-native subtasks" below.

**`agentInfo.version` from the `initialize` response.** Both transports retain it (`AcpClient.agent_version`, `AcpRuntime.agent_version`, surfaced through `AcpSessionHandle` → `AcpSessionProvider` → `AcpProvider.agent_version`; `""` until the handshake completes). It is the version the spawned process RUNS, which after an in-place kiro-cli upgrade differs from the binary on disk — the MCP hot-reload gate reads it for that reason. Parsed with the shared `agent_version_from_init` in `acp/_dispatch.py`; a missing or non-string value reads as unknown rather than failing the handshake.

| Key | Value | Why |
|---|---|---|
| `fs.readTextFile` / `fs.writeTextFile` | `false` | We serve no `fs/*` handler; advertising them would invite requests that hit `_reject_unknown_server_request`. |
| `terminal` | `false` | Same — the agent uses its own tools. |
| `subagents` | `{}` on the claude backend only (`CLAUDE_CLIENT_CAPABILITIES`) | claude-agent-acp then announces each subagent it starts and sends the child's frames under the child's own sessionId. `client_native_children` reads that form, so the declaration ships with its handler. Every other backend leaves it out: kiro-cli has its own roster, and an adapter that has not been measured gets nothing it might route around. JetBrains AIR's `_meta` opt-in is never sent. |
| `elicitation` | `{"form": {}, "url": {}}` | **Declared together with its handler, never ahead of it.** The ACP schema gates `elicitation/create` on this capability, so a standard harness forwards an MCP server's elicitation only when the client declares it; an advertised-but-unserved key would turn that ask into a `-32601` the harness reports as a cancelled tool call. Both drivers classify and answer the method (*MCP elicitation* below); `test_acp_client_capabilities.py` pins the declaration to that classification so the two cannot drift apart. The key does not move tool approvals: codex-acp (`@agentclientprotocol/codex-acp`, its `CodexElicitationHandler.ts` module: `createMcpElicitationContext`, `shouldUseAcpElicitation`, `canUsePermissionFallback`) recognises a tool approval as a message-only form and routes it through `session/request_permission` whatever the client declared; only a form WITH fields and a URL ask consult `clientCapabilities.elicitation.form` / `.url`, and the same gate decides whether codex's own `tool/requestUserInput` reaches the client at all. Measured live, not only read off the source: `test_codex_session_mcp_approval.py` drives the pinned codex-acp with this dict declared and the command approval arrives as `session/request_permission` (fixture `codex/command-approval-elicitation-declared-live.jsonl`); codex's own command approvals never pass through its elicitation handler (`handleCommandExecution` → `requestPermission`). Without the key codex answers a URL ask through `session/request_permission` (where a trust tier could approve it) and cancels a form with fields — with it, a URL ask on a consumer that cannot put it to a person (a channel, a cron) is declined, which is the intended answer: no trust tier answers a URL elicitation (*MCP elicitation* below says which confirm-only ask a live YOLO or "Trust all tools" accepts). opencode's ACP server routes tool permissions through `requestPermission` and never calls the SDK's `unstable_createElicitation`; pi's gated `bash` call is measured in `test_pi_real_adapter.py` under Crew's own handshake and arrives as `session/request_permission`; kiro-cli, KAS and goose never send `elicitation/create`, and claude-agent-acp sends it for AskUserQuestion (a tool it turns off for a client that declares no `form`), an MCP server's ask and a model-refusal retry. Both modes are declared because both are rendered: a form from the requested schema, and a URL the person is sent to. |

**Request-id namespaces are independent.** Our outbound requests (prompt, initialize, set_model, ...) use `_next_req_id()`; the agent's inbound server→client requests (`session/request_permission`) carry their own id counter. The two collide on small integers, so `JsonRpcMessage.is_response_for(req_id)` requires both `id == req_id` **and** `method is None` — a response never has a `method`. Without the `method is None` guard, a permission request whose id equals the in-flight prompt's `req_id` was misclassified as that prompt's completion in `_process_message`, ending the turn early and leaving the tool's permission unanswered → the agent turn hangs on follow-up messages (the agent waits forever for a `session/request_permission` response that never comes).

This same method-aware discipline is enforced in `_wait_for_response()`. While it awaits a specific `req_id`, an inbound server→client **request** (method + id — e.g. a colliding `session/request_permission`) or a **foreign-id response** (id ≠ req_id, no method) must not be misread as the awaited response, must not be dropped, and must not be re-appended to `self._buffer` and `continue`-d. The last is the critical hazard: `_read_message()` pops `self._buffer` first, so re-buffering + looping immediately re-reads the same frame and **spins until the deadline** (the original bug — stuck `init`/`load`/`set_config_option` ending in `AcpTimeoutError`). Instead, non-matching survivable frames are collected into a **local `deferred` list** and re-injected at the **front** of `self._buffer` *in arrival order* once the matching response arrives (or on timeout/shutdown), so a later `_prompt_loop`/`_process_message` can still answer a deferred permission request. Notifications (method, no id) continue to go to `_mcp_notifications` for `_drain_notifications`.

### MCP elicitation (`acp/elicitation.py`)

An MCP server that needs the person to confirm or fill something in before a tool
call may go on sends its agent an `elicitation/create`. The agent cannot answer it;
the harness turns it around as a **server→client request** that Crew answers:

| Harness | Method | Shape |
|---|---|---|
| every ACP harness that honours `clientCapabilities.elicitation` | `elicitation/create` (`METHOD_ELICITATION_CREATE`) | the elicitation fields FLAT on `params` — `mode` (`form` or `url`), `message`, and `requestedSchema` or `elicitationId` + `url` — next to `sessionId` and an optional `toolCallId` |
| KAS (the engine, relayed by `kiro-cli acp --agent-engine v3`) | `_kiro/mcp/elicitation` (`METHOD_KAS_MCP_ELICITATION`) | the same fields NESTED under `params.elicitation`, next to `sessionId` and `toolCallId`; `mode` is filled in even when the MCP server omitted it |

Both expect the same answer: `{"action": "accept" | "decline" | "cancel"}` plus
`"content"` (the person's answers) for an accepted form. kiro-cli's own engine
(`--agent-engine v1`/`v2`) does not route an elicitation at all — it answers the MCP
server `-32601` itself — so on that harness nothing reaches Crew. The standard
`elicitation/complete` NOTIFICATION (a URL ask finished out of band) shares the
prefix and carries no id; the classifiers leave it to `skip`.

**KAS user input (`_kiro/userInput`, `METHOD_KAS_USER_INPUT`)** is the MODEL's own question (KAS's `user_input` tool), sent only because `KAS_CLIENT_CAPABILITIES` declares `_meta.kiro.userInput`. Params are `{sessionId, toolCallId, question, options}`, each option `{title, description?, recommended?, subOptions?}`. Undeclared, KAS asks through `session/request_permission`, and a Deny with no reject option reaches the model as "move on", which the tool tells it to read as yes. The request rides the elicitation path above (same classifier action, card, pending registry, cancel and stranded-drain paths) as a form: an optional `choice` enum of the option titles, and an `answer` text field that is required only when no option is offered. Sub-options are not drawn; the answer is the chosen title. The request's `method` alone decides the reply's shape, built by `elicitation_reply` / `user_input_response`; a driver deciding without a person passes `person=False` (also through `answer_elicitation`). The reply and is ALWAYS `{"action": "answered", "answer": <non-empty text>}`, because KAS hands the model only an `answered` with a non-empty answer and reads `dismissed` or an error as "move on". An accept sends the chosen title, the typed text, or `choice: text`; a person's Deny (or an empty accept) sends `USER_INPUT_DECLINED_ANSWER`; every exit where no person answered (no consumer can ask, unrenderable, a dashboard card refused for a tainted value, text-only prompt path, turn boundary, stranded request, trust/yolo sweep, window expired, Stop) sends `USER_INPUT_NO_PERSON_ANSWER`. Both texts say plainly that the reply is not agreement. KAS persists a pending question and replays it on `session/load` only as a `session_info_update` history row, which Crew does not read as a live ask; KAS does not re-send `_kiro/userInput` after a restart, so there is nothing for Crew to re-answer.

**KAS shared model picker (`acp/kas_shared_model_picker.py`).** On the KAS harness the handshake also declares `_meta.kiro.sharedModelPicker` and `_meta.kiro.configurationState` (`with_shared_model_picker`, added in `_handshake_client_capabilities`). With the first, the engine keeps the `model` select the account's whole served list, in the account's order, instead of filtering out the models the account hid from its Kiro model picker; with the second, it pushes its configuration views. An engine whose `agentCapabilities._meta.kiro` carries `sharedModelPicker` and lists `_kiro/configuration/getState` in `extensionMethods` (`serves_shared_picker`) is asked once for the connection view (`{"observer": "connection"}`) as a task beside the start, never in it (`_start_shared_model_picker_read`), and every pushed `_kiro/configuration/state` of the connection view is read in the reader loop as a task (`_follow_shared_model_picker`); a session view (one naming a `sessionId`) is dropped there. The `krn:::setting/modelPickerHidden` row's value is the hidden ids; a view without the row records nothing. A session view, a view without the row and a view from an engine that does not serve the picker hold nothing Crew reads, so the reader drops them without `_note_dropped_frame`: the engine pushes several at every start, and counting them buried real routing loss in `dropped_frames{method_class=other}`. Only a connection view with the row that `_max_answer_tasks` turns away is a counted drop, because its row is then lost. The ids are recorded beside the KAS catalog under the vault identity read before the request went out (`kas_model_catalog.record_hidden_models`), and the bundle-route `/api/models` marks each such row `hidden_by_account`. Nothing is written back.

**KAS code intelligence** is turned on in the handshake unless kiro-cli's `chat.enableCodeIntelligence` is `false`, read from the global `<kiro home>/settings/cli.json` then the workspace's `.kiro/settings/cli.json`, the workspace file winning when it holds the key (`kas_cli_settings.kiro_cli_code_intelligence_enabled`; a value that is not a boolean, or a file that cannot be read, says nothing). `KAS_CLIENT_CAPABILITIES` declares `_meta.kiro.settings.codeIntelligence = {"enabled": true}`, and `runtime_spawn_launch._handshake_client_capabilities` sends the setting's value in its place through `with_client_meta_settings`, beside `toolSearch` and `telemetryEnabled`. It is read when the KAS process starts, so a changed setting applies to the next process. KAS creates a session's `code` tool, and answers `_kiro/codeIntelligence` (`/code status|init`), only when the client enables it; without it a KAS session has no `code` tool and `/code` answers "not enabled". Turning it on starts no process by itself, but no `/code init` is needed for one to start: the first LSP-backed `code` call (`goto_definition`, `hover`, `diagnostics`, ...) starts the language server for the file's language, read from the workspace's `.kiro/settings/lsp.json` (any command it names) or, without that file, from the engine's built-in defaults. Which agent sees `code` is its spec's `tools` list, which the engine applies to the injected agent: it is offered when `tools` names `code`, `*` or `@builtin`, and also when it names kiro-cli's short `read` or `write`, which reach KAS unchanged and which KAS reads as tags its `code` tool carries (`fs_read` alone is not offered it). Crew does not answer a KAS `code` call itself even when the spec grants `code` in `allowedTools` (`kas_permissions.crew_answered_builtins` never returns it): each call reaches the same tiers as on kiro-cli, so a proven tree-sitter lookup can pass and anything that may start a language server or edit a file asks. One residual: KAS asks a `code` call as `fs_read` on the file it names (`fs_write` for an edit), and Crew's projection gives those two capabilities no rule of its own (`kas_permissions.WITHHELD_CAPABILITIES`). So an `allow` in KAS's own permission files (the user scope's `~/.kiro/settings/permissions.yaml` or `.json`, under `KIRO_HOME` when that is set, and the workspace's file under `~/.kiro/workspace-roots/`) decides a matching `code` call with no request, as it does `read_file`, `grep` and `glob`, and an LSP-backed call can then start the language server. Crew's own approvals save no such rule: each picks KAS's once option (`accept`), never "Always allow". A PreToolUse hook that covers reads makes the projection add an explicit `ask` on `fs_read` (`kas_hook_coverage.withhold_hook_gated_auto_approval`), which KAS ranks above an `allow`.

**KAS knowledge** is turned on in the handshake unless kiro-cli's `chat.enableKnowledge` is `false`, read exactly as `chat.enableCodeIntelligence` is above (`kas_cli_settings.kiro_cli_knowledge_enabled`: global then workspace `cli.json`, the workspace file winning when it holds a boolean; a value that is not a boolean, or a file that cannot be read, says nothing, and with no boolean in either file it is on). `KAS_CLIENT_CAPABILITIES` declares `_meta.kiro.settings.knowledge = {"enabled": true}`, and `_handshake_client_capabilities` sends the setting's value in its place. KAS creates a session's `knowledge` tool only when `initialize` carries that setting, and reads it once per process, so a changed `chat.enableKnowledge` applies to the next process. The value is judged on no agent's spec: a sub-agent that lists `knowledge` gets the tool on a process its parent started, and which agent is offered it is still its spec's `tools` list, which the engine applies. This is not `_meta.kiro.knowledge`, which stays undeclared (`test_callback_capabilities_stay_undeclared`).

`acp/elicitation.py` owns the shape on both wires. `parse_elicitation_request`
reads either into one `ElicitationRequest` **fail-closed**: a shape this client
cannot render (a non-primitive property, an enum of non-strings, more than
`PROPERTIES_MAX` fields, a URL that is not http(s), no session, a numeric bound past the
float range, an offered choice longer than `STRING_VALUE_MAX_CHARS` — a choice is sent back
verbatim as the answer, so it is refused rather than cut) raises
`ElicitationParseError`. A `message` that is not a string is refused, and so is a form
with no message; a URL ask whose `message` is absent, `null` or blank is read as an empty
message and still put to the person, since its card names the server, the link's host and
the link (MCP makes the field required, but a server or a gateway in front of one may
leave it out). `validate_form_content` checks a person's answers against
the requested fields — type, `required`, `enum` membership, and `minItems` /
`maxItems` on a multi-select — and raises `ElicitationContentError` on a value the
schema refuses, so a server never receives content its own schema would reject.
`elicitation_response` builds the result; `content` rides only with `accept`.

**Every decision is SEL-audited** as a tool invocation named `ELICITATION_AUDIT_TOOL`
(`mcp_elicitation`), outcome the action sent, metadata the reason (`consumer` for a
person's answer, else the driver's own ground: unrenderable, no consumer, cancelled,
stranded; the dashboard runner tracks its exit path explicitly — `resolved`,
`window_expired`, `turn_cancelled`, `no_turn_budget`, `stopped` — because `wait_for`
cancels the future on timeout and `fut.done()` is true on every exit; a Stop's mark in
`slot._approval_stopped` is read and discarded by this path as the permission path
discards its own, since ACP request ids are reused and a stale mark would brand a later
person's permission answer as the host's) — both drivers (`_audit_elicitation_decision`) and the dashboard runner
(`_audit_runner_decline`), off-loop and before the wire write like
`_audit_handle_reject`, so the record lands whether or not the answer reaches the
engine.

**Three outcomes, none of which leaves the request unanswered.** Both drivers
(`client_elicitation.py`, `session_handle_elicitation.py`) take the request off the
`elicitation` action the two classifiers return (`classify_notification`,
`_process_message`) and:

1. a request that cannot be rendered is answered `decline` — never a JSON-RPC
   error, which the KAS engine reports to the MCP server as `cancel`;
2. a request on a driver whose consumer never set `accepts_elicitation` is answered
   `decline` before it would be yielded, so a consumer that predates
   `EVENT_ELICITATION_REQUEST` (a cron, a subagent, a channel bridge, the text-only
   prompt APIs) can never leave the tool call hanging on an event kind it does not
   read;
3. otherwise the request is recorded in `_pending_elicitations` and yielded as
   `EVENT_ELICITATION_REQUEST` (`AcpEvent.elicitation` carries
   `ElicitationRequest.as_dict()`; `request_id` and `tool_call_id` the ids). The
   consumer answers through `answer_elicitation(request_id, action, content)`,
   which validates form content first — a refused value leaves the ask pending for
   a corrected answer. Whatever is still pending at the per-turn reset, on
   `session/cancel` (`AcpClient.cancel_session`, `AcpSessionHandle.cancel`: the
   notification first, then the open request it leaves behind, the order the ACP
   spec gives for permission requests) and at teardown (`destroy`) is answered
   `cancel` (`cancel_pending_elicitations`): the engine holds the tool call open
   until then. `test_acp_elicitation.py` pins each exit on both drivers.
   The pre-turn drain in `session_handle_turn.py` treats a stranded elicitation
   request (one that arrived while no turn was reading, from an abandoned turn's
   still-running tool) like a stranded permission: answered `cancel`, never dropped
   with the frames around it.

The yield is parked like a permission (`_awaiting_permission` / `_parked_on_permission`):
the human's time is not a stall. `AcpProvider._to_llm_event` forwards the `elicitation`
field (pinned by `test_acp_provider.py`'s field-parity test); the replay corpus carries
one fixture per wire (`kas/mcp-elicitation.jsonl`, synthesized, and
`codex/mcp-elicitation-live.jsonl`, live off codex-acp 2.15.0)
so a change to either parser shows up as an event diff.

**Only a live YOLO or Trust answers an elicitation, and only a
confirm-only one.** Hooks and every other grant answer Crew's OWN tool gate, never
an elicitation. The dashboard runner accepts, with empty content and no card (`_accept_by_grant`: one transcript line names the grant and the server's question), a
form with no fields (the server asking "approve?") that
`dashboard/grant_answers.elicitation_answered_by` covers: its `tool_call_id` names a
call, the agent's own or a sub-agent's, that a live YOLO or Trust approved on this turn
(`note_grant_approved_call`, at the trust/YOLO rung of `chat_turn/tool_approval.py`),
the turn follows the chat's mode (`deny_override.turn_follows_chat_mode`: a conductor's
send, a cron delivery, a loop or a job's wake as well as the owner's own; never one a
Dashboard card, an app or a channel opened), and a live YOLO still reaches the chat or
the chat is on Trust, whoever turned it on. The owner turned that mode on to stop
being asked, and a confirm-only ask has nothing to fill in. A form that asks for
values, a URL ask and KAS's `user_input` (always a field) wait for a person. The SEL
row's `reason` names the grant that answered (`answered_by_` and then `yolo` or
`trust`). With no person
reachable and no such grant, the answer is `decline`.

The dashboard chat runner is the one consumer today (`chat_turn/elicitation_prompt.py`,
opted in at turn admission beside `child_fidelity_aware` and reset with it): it appends an
`elicitation` row (transient, like `permission`), registers the request in the slot's
approval registry so the Board's Blocked lane, Continue's 409 and a Stop treat it as the
open question it is, and waits the same window as a permission. `POST
/api/chat/slots/{slot}/elicitation` (`dashboard/handlers/chat_elicitation.py`) answers
it — the dashboard owner's browser only; an internal-secret or app caller is refused
403, because an agent answering is exactly the automation the server asked to exclude,
and so is a non-owner dashboard session (a Telegram, Teams or Webex allowlist link with
the same empty app claim), through `require_owner_dashboard_request` (403 `owner_only`),
because an answer is the owner's consent to the server's operation.
The route validates a form's content against the row's fields BEFORE resolving the
future (a refused value is a 400 the card shows inline, the ask stays open) and writes
the validated answer onto the row, which the runner reads back and sends; its body cap
(`ELICITATION_BODY_MAX_BYTES`) is sized from `PROPERTIES_MAX` × `STRING_VALUE_MAX_CHARS`,
so every form the card can draw is answerable. The card (`pages/chat/ElicitationCard.tsx`)
puts all three MCP answers in the person's hands: Submit / I've finished, or a plain Enter
in a one-line text field, is `accept`, Decline is `decline`, and Close without answering is `cancel` — the person putting the
question away without choosing, which the server reads apart from an explicit no.
Close without answering is a muted text button on its own line under the Submit / Decline
row, so its words are on the card before anyone clicks it rather than only in an
aria-label, and the action row keeps its two peers of yes / no. Every other
resolver of that registry speaks the permission vocabulary, and `read_elicitation_answer`
lets none of its words mean `accept`: a reject button declines, and an approval CANCELS,
URL ask or form, because it is not a person answering this question. A Stop rejects every
pending future on the slot, but the runner reads its `_approval_stopped` mark and sends
`cancel` too: ending the turn is nobody refusing the server.
The app token's `/api/approvals/{id}/{action}` route leaves an elicitation's future out of
its candidates (the id reads as not found, like every other refusal there); the tool approve
route refuses an elicitation's id outright (409
`elicitation_not_an_approval`) — checked on the RESOLVED `(owner, request_id)` after the
owner scan, so a shared slot's open question is refused too — its bare-approve fallback
(no `request_id`, resolve the slot's sole pending future) leaves elicitation futures out
of the pick, and the trust/yolo sweep skips those futures, so neither an app holding the
session-approval grant nor a mode switch can stand in for the person. The elicitation
route itself binds the answer to the row the person READ: the card posts the row's
`request_mid` beside `request_id`, and the handler resolves only when
`slot.approval_instance(request_id, row)` equals it — an ACP request id is
connection-scoped and a backend may reuse one once the earlier ask expired, so a delayed
POST from the old card is a 404, never an `accept` for a question nobody saw.
What the person reads is server-authored and takes display redaction: the message, the
URL, field titles and descriptions, option labels. The server's opaque URL-ask token
(`elicitation_id`) is dropped before the row is appended: the card never reads it, the
driver answers by request id, and it is the one server string no redaction would touch. A string
field's `format` is kept only when it is one the MCP schema names (`STRING_FORMATS`: `email`,
`uri`, `date`, `date-time`) and dropped otherwise, so that unredacted type hint cannot carry
free text. A value the answer is validated
against or keyed by (a field `name`, an option value, a default) cannot be rewritten
and still be sent back, so a request whose redaction would change one of those is
declined, as is one whose URL it would change. The runner stamps the row it appended
(not the oldest row carrying the request id, which a backend may reuse) and the
`elicitation_resolved` frame carries that row's `mid` and, for an accept, the
display-redacted answer, so the live card's summary fills in without a transcript reload; the frontend resolves by that
`mid` alone and never falls back to another row. The row keeps its stored `mid`
through display redaction (`chat_utils_display.py`) for the same reason. An
`elicitation` row is transient like `permission` (`_TRANSIENT_ROLES`, which the
persistence builder `_build_message_entry_uncached` reads directly, so the row is never
written to the transcript) but, like it, is carved out of `_UNOWED_WINDOW_ROLES` and counted by `_is_answered_permission`:
a bounded transcript read hands the open question back, and an answered one reads
as answered; the dashboard's refresh merge re-seats the client's own copy of an answered
card (keyed by its `mid`) into a refreshed page that omits it, as it does a permission
card, and retires a still-PENDING local card the page no longer lists as `stale` (the
gateway keeps an open ask in its tail, so absence means answered or expired while this
tab was away), and the unread-on-attention predicates count a pending card as the wait it is. The runner also stamps WHO is asking — `mcp_server` and `tool_name` read from the turn's
trusted identity for the ask's `tool_call_id` (`_seen_tool_identity`, the same `_meta.kiro`
pair a permission row carries), never from the server's own text — and the card names
them in its title ("probe · delete_file is asking you") and shows the link's host before a
URL, because a person sent off the app rightly refuses a link whose sender it cannot name.
The frontend card (`pages/chat/ElicitationCard.tsx`) is drawn by the shared
`createTranscriptRenderers` entry, which hands it the surface's slot (the SDK default
registry draws it read-only with no slot, and a peer's crew window keeps that default
because the ask lives on the peer, not behind this hub's slot route); it draws the schema's primitive fields, or the
URL, on the `bg-card ring-1 ring-border` notice surface — an unset enum is handed a value
no option carries so `''` stays a real choice, a fraction in an integer field and an
integer past the safe range are each refused before submission with their own hint rather
than sent changed, and every field input carries a per-instance `useId` so two cards on one
page cannot share a label target; a field's description is the `aria-describedby` of its
control, since each control's own `aria-label` replaces the label text as its name;
a plain Enter in a one-line text field answers the card as Submit does (a modified Enter,
an Enter that commits an IME candidate and a held key's repeats do not), the key never
reaches the composer behind the card, and one answer is in flight at a time, so an Enter
and a click landing together send one answer;
once resolved it retitles ("A tool asked you") and shows the answer that was sent;
a refused answer renders through the shared `ErrorNotice`, a required-field hint as
status text.

## Agent Configuration

Data-driven — no code changes needed:
- `config/defaults.json` — base config (tools, model, permissions), resolved via `_BUNDLED_CFG_DIR` in `agent.py`
- `config/prompt.md` — system prompt, resolved via `_BUNDLED_CFG_DIR` in `agent.py`
- `~/.kiro/crew/agent.json` — user overrides (optional)
- Run `kirocrew setup --agent-only` after editing

There is no checked-in `agents/` directory. `agent_parts/spec_build.py` reads
`<KIROCREW_PROJECT_DIR>/agents/defaults.json` and `prompt.md` only when that variable
points at a project holding them; otherwise it uses the bundled `src/kiro_crew/config/`.

The shipped prompt is a self-contained input; custom/app agents can supply
their own prompts. Its compact tool directory retain exact callable syntax, session ownership,
privacy boundaries, stop conditions and output formats. Shared wording is not
moved into a common include: source deduplication alone would not reduce the
selected prompt sent to the model. `test/test_prompt_compact_contract.py` checks
each file's UTF-8 size budget, template slots and critical operational clauses. The size budget is an
absolute UTF-8 byte ceiling per selectable prompt: a context-cost guard, not a
token count and not a permanent ban on new rules. A maintainer may raise a
ceiling in a reviewed change when a rule earns its bytes; the clause tests, not
the ceiling, decide whether a contract survived. Prompt tests guard text
contracts, not a guarantee that a model follows them; runtime controls remain
authoritative. The normal prompt's browser instructions keep approval groups,
borrowed-browser ownership and subagent session isolation inline rather than
relying on a skill pointer for those controls.

Default model: `auto`. Default tools: `execute_bash`, `fs_read`, `fs_write`, `code`, `grep`, `glob`, `web_fetch`, `web_search`, `introspect`, `session`, `report`, `tool_search`, `@kirocrew-cron`, `@kirocrew-core`, `@kirocrew-computer`, `@kirocrew-guide`, `@kirocrew-mate`.

**Agent compatibility repair** (`agent_parts/spec_upgrades.py`): `repair_agent_configs()` is the single
entry point. It runs as the last step of every `rebuild_agent_config()`, which is
event-driven (setup and install, a provider or model change, the MCP and connection
handlers, a governance ceiling refresh); there is no timer. Its
`_sanitize_agent_hooks()` pass repairs only the exact host-managed filenames in
`agent_files.OWNED_KIRO_AGENT_FILES`. Kiro-cli rejects the legacy
`auto_approve_tools` variant in an agent spec's `hooks` field, causing silent
fallback to the default agent which loses the internal MCP servers. The repair
therefore removes that one Kiro Crew-authored legacy key and preserves every
unknown key; an unfamiliar key may belong to a newer kiro-cli schema or to the
user. Foreign specs, prefix lookalikes such as `kirocrew-custom.json`, and app
materialized specs are never scanned or rewritten. Mtime-based caching skips
unchanged owned files. Bundled `auto_approve_tools` patterns are applied at
runtime in the hooks layer (`_BUNDLED_AUTO_APPROVE_TOOLS` in `hooks.py`) rather
than being serialized to the config file. `_kiro_hooks_only()` remains the
strict filter for newly generated Kiro Crew specs, where Kiro Crew owns the whole
output schema.

**A checkout may not claim an agent name Kiro Crew owns** (`acp/managed_agent_shadow.py`).
kiro-cli loads `<cwd>/.kiro/agents`, nested and symlinked directories included, ahead of
`~/.kiro/agents`, and both kiro spawn paths (`AcpClient._spawn` and
`KiroHarness.resolve_spawn`) pass only a name. So a checkout that claims a name in
`agent_files.OWNED_KIRO_AGENT_FILES` would run its own file instead of the installed
spec. A file claims a name by declaring it, in JSON or Markdown and under any
filename, or by having it as its filename stem. Names are compared
case-insensitively. That file's `allowedTools` would skip the approval gate, and
any restriction the installed spec carries would be lost. Skill-view alias names
(`kirocrew-skill-view-*`) are reserved the same way, because with native skill
projection on, the name a spawn finally hands to `--agent` is such an alias. Both
paths refuse the spawn, naming the project file, when the checkout claims ANY
reserved name, whichever agent the spawn names: kiro-cli loads every project agent
at startup, and a shared runtime can later switch to one with `session/set_mode`.
The scan lists the directory itself, because the discovery roster leaves aliases
out. It follows a linked directory once, keyed by device and inode, so a link loop
ends. Every link, the agents directory's own path included, passes
`hooks.validate_file_path` before anything follows it, so a link to an untrusted
Windows share is refused without the outbound probe. It skips a protected
checkout, but refuses a cwd the sensitive-path resolver could not check (a stall is
not a confirmed match), and it keeps an entry that cannot be stat'ed
rather than letting it hide the others. A file whose bytes cannot be read (a
hardlinked spec, which kiro-cli loads although the hardened reader refuses it, a
link to a protected target, a file past the size cap) refuses the spawn unless its
filename already claims a reserved name, because a filename is not evidence of what
the file declares. A file whose bytes were read but do not parse as a spec object
claims nothing: broken JSON, a non-UTF-8 byte, a Markdown file with no
frontmatter, a document nested past the parser's depth. kiro-cli's default engine,
which both paths run, offers no mode for any of them; its v3 engine would load some,
so a move to that engine must revisit this rule. An AppleDouble sidecar claims
nothing too. It is recognised by its magic bytes, not its `._` name, because
kiro-cli loads a `._` file that parses, so any other `._` file refuses. A
tree past the file or directory cap is refused, and so is a link that leads to an
untrusted share or a protected location, without following it.
A cwd whose
`.kiro/agents` is the installed directory itself, the home directory for example,
is not a shadow (`agent.is_installed_agents_dir`, compared by file identity so a
second spelling of the home directory answers the same). The fork gate refuses a
shadowed fork the same way. `kirocrew-worker` and `kirocrew-heartbeat` are reserved
here too: the derived-spec gate refuses a project copy of either on that agent's own
spawn (`_DERIVED_AGENTS`; the heartbeat spec is checked by
`_require_fresh_heartbeat_spec`), but it scans the top level only and matches the
name exactly. That gate, the fork gate and the MCP-gateway overlay all ask
`agent._project_shadow_of`, which applies the installed-directory exemption itself
after the scan's protected-root fence, so a conductor session whose project is the
home directory dispatches its worker on the derived spec instead of refusing it as a
checkout's copy. A project spec under any other name is still the documented
discovery feature.

**A checkout's own spec never chooses what launches, on kiro-cli too**
(`acp/project_agent_commands.py`). The rule is `session_mcp._project_mcp_trusted`,
which no checkout passes today: an array-backed host takes the user-level spec's
servers instead of the checkout's, the hooks Crew fires skip the checkout's
(`session_mcp.trusted_project_agent_spec`), and KAS projects only
`kas_spec_projection.PROJECT_SPEC_HONOURED_KEYS`. kiro-cli reads the spec of the
agent it runs from `<process cwd>/.kiro/agents` first, by itself, and nothing Crew
sends removes that file's servers or hooks. So a kiro-cli session whose agent is a
checkout's spec declaring an MCP server (an `mcpServers` entry with any key besides
`disabled` and `disabledTools`) or a hook (a `hooks` event with an entry) does not
start. The refusal names the file and says how to run the agent: copy the spec into
the user's own agents folder under a name the checkout does not use, or choose an
agent Kiro Crew installs. A checkout spec with neither field runs as before. The
check runs wherever kiro-cli reads the spec off disk: both spawns
(`AcpRuntime._spawn_admitted`, `AcpClient._spawn`), each session start on a kiro-cli
runtime (`AcpRuntime._refuse_over_ceiling_start`, for create and load) and each
`session/set_mode` it sends (`_activate_mode_bracketed`, which ends the session
first). A runtime is judged in its kiro-cli process cwd
(`kiro_runtime_command_refusal`): an app launch copy runs from its own empty
directory (`apps.agent_launch.launch_process_cwd`), so a checkout's spec of the same
name is never read and never refuses it. It scans the checkout through `managed_agent_shadow.scan_project_claims`, so
every form the managed-name check covers counts here: nested and linked directories,
JSON and Markdown, a claim by declared name or filename stem, compared
case-insensitively, with the same refusals for an unreadable spec, a refused link, a
tree past the caps and a cwd the sensitive-path resolver could not check. A checkout
whose agents directory is the installed one (the home directory) is the user's own
and is not checked, and a cwd with no `.kiro` entry is answered by one `lstat`
before the resolver runs. The session-start and mode-switch sites run for the hosts in
`ACP_BACKENDS_SPEC_FILE_GRANTS`, the hosts that read the spec file themselves. The
workspace `.kiro/settings/mcp.json` a spec opts into with
`includeMcpJson` is held per server at session start
(`agent_sdk/project_mcp_holds.py`), so it is not part of this refusal.

App command bindings scan no checkout: an app-owned turn runs the app's registered
file on both backends that allow it (see app-kit-platform). `agents_dir_competing_claim`
checks that the registered file is the only user-level spec declaring the agent, with
the same screened walk and strict reader, excluding only the app's own registered
file by its entry path. It refuses unreadable specs (including hardlinks),
unlistable directories, rejected links and scan limits rather than dropping them as
discovery does. A confirmed competitor gets the user-level ambiguity message.

**Which start paths reach an admission gate.** Two gates decide whether a session
may start on an agent spec, `agent.require_fork_governance` and
`agent.require_fresh_derived_spec`, and their reach is disjoint.
`test/test_agent_admission_paths_ratchet.py` pins several things: every function
that references either gate or the refusal above; the gate each function does not
reach, and whether that gap is covered elsewhere; and every function that writes
`--agent` into a child's argv, together with the admission sites that govern it. A
governed `--agent` site must count a site that refuses a shadowed managed name among
its governors. The functions that refuse a project agent declaring commands are
pinned as well (`COMMAND_SITES`). A new start path that references a gate, or that names its spec with
`--agent`, fails that test until it is classified there. A spawn through a harness
that selects its spec some other way and references neither gate creates no site,
so that test does not see it. Mode activation on a shared runtime is the recorded
gap for fork governance: it runs no fork-governance check for the agent it switches
to.

## Custom Agent Support

Custom-agent support is backend-specific. Kiro CLI consumes the selected agent
through `--agent`; KAS projects it on the wire; foreign hosts translate, withhold,
or decline fields through their provider-mirror contracts. The authoritative
per-backend matrix is [agent-host-contract.md](agent-host-contract.md#1-agent-definition-and-layout).
The details below describe the Kiro and Claude paths implemented directly here:

- **Model (kiro-cli)**: `set_model` is skipped for custom agents — kiro-cli uses the
  agent's own `model` field. Only the default kirocrew agent gets Kiro Crew's
  configured model override.
- **MCP servers**: backend-dependent.
  - **kiro-cli**: kiro-cli loads ordinary servers from the agent config. The
    shared runtime adds eligible managed control-plane elements carrying the
    per-session token, plus configured broker stubs, to `mcpServers`; it does not
    project third-party declarations. Override eligibility reads project and
    global MCP settings through the bounded sensitive-path reader. A refused,
    unreadable or malformed settings file withholds these overrides, preserving
    native restrictions; only an absent settings file, or one that is empty or
    holds only JSON whitespace (space, tab, CR, LF), with or without a single
    leading UTF-8 byte-order mark, contributes no restrictions. A document behind
    that same BOM is parsed normally. A UTF-16 or UTF-32 mark, UTF-16 saved
    without a mark (a NUL beside each of the first two characters), or bytes that
    are not UTF-8, are refused before parsing (kiro-cli cannot read such a file
    either). Each refusal carries a fixed reason
    (`acp/session_mcp_settings_read.py`, re-exported by `session_mcp`; the
    UTF-16/UTF-32 one is `user_json.wide_bom_reason`, which the default-backend
    readers and the dashboard's `GET /api/mcp/unreadable` share, and the
    not-UTF-8 one is `user_json.NOT_UTF8_REASON`, which that route shares; the
    route also names a file that is not JSON or cannot be opened, and like the MCP
    writers takes an empty one, `loads_user_json(blank_ok=True)`, as no servers) that the
    WARNING and the user-facing message repeat; the reason never quotes the
    file's content. Off the event loop a read may pause for a
    retry, so `session_mcp.native_settings_sources` brackets each pass with every
    file's identity and keeps a pass only when no file was replaced or rewritten
    while it ran. On POSIX the descriptor each first identity was read from stays
    open until the second is taken (`safe_file_identity(hold=...)`), because a
    filesystem may give a freed inode's number to the next file it creates, and a
    swap and swap-back in one timestamp tick would otherwise sample equal to the
    file the pass started on. An in-place same-size rewrite inside the tick of
    the file's last change moves no identity field, so when a file's mtime is
    under `_NATIVE_SETTLE_NS` (2 s) old by the wall clock the pass is read once
    more after the second sample, every identity is sampled a third time after
    that re-read (the first samples still held), and the pass is kept only when
    the re-read returns the same servers and the third sample still matches; a
    settled file costs no extra read. The age compares the host clock with a
    filesystem-stamped mtime, so a network share whose clock runs behind the
    host can make a fresh file look settled; that file then gets the
    identity-only check main had before. After `_NATIVE_SOURCES_BRACKETED_PASSES` (4) voided passes the
    set is treated as unreadable, the same as a refused read. When the settings
    are unreadable every identity element is withheld and a WARNING names the
    agent: its unpooled Kiro Crew servers mounted from the spec then refuse calls
    with `identity_unattested`, while pooled broker stubs keep their token.
    kiro-cli loads
    servers from the agent config (respects `mcpServers` in the agent's config
    file). Non-kirocrew agents (e.g. AIM-installed) load only their own
    `mcpServers`. The kirocrew agent loads from global `~/.kiro/settings/mcp.json`
    where `disabled` and `disabledTools` flags are respected. Kiro Crew's dashboard
    MCP tab writes directly to the global config. Loading is not one-shot:
    kiro-cli 2.10.0+ watches the agent file and reconciles a RUNNING session
    against an edit (only the changed servers restart, conversation kept, applied
    at the next turn boundary), which is why the dashboard's MCP sync skips its
    session reset on that harness — gate and semantics in
    [mcp.md](../../architecture/mcp.md#live-reconcile-when-no-restart-is-needed-at-all).
  - **KAS**: reads the same global and project settings files through
    `session_mcp.native_settings_sources`, called from `acp/kas_settings_mcp.py`.
    KAS itself reads its global file under `KIRO_HOME`, which Crew's global path
    does not follow, so when `KIRO_HOME` names another folder the servers of
    `$KIRO_HOME/settings/mcp.json` are named too (`_kiro_home_servers`), only
    to exclude them or carry their `disabledTools`. If Crew's global path cannot
    be resolved, it is treated as distinct and the Kiro home file still goes
    through the guarded settings reader. A server that both global
    files name keeps the union of both files' glob `disabledTools`, so a tool the
    dashboard turned off in Crew's file stays off; whether it is muted follows
    the `KIRO_HOME` entry, the one KAS reads.
    Each file it cannot read adds one line naming the file and that fixed reason
    to the session-start notice, and the session still starts. A `disabledTools`
    glob KAS cannot match (`kas_tool_limits.kas_globs` answers `None`: a `[...]`
    class, a `\` escape, `**`, a nested or empty brace, or past the caps) is
    carried as written and its server still runs; the notice names the pattern
    and server (`unmatched_globs_notice`), and each one is logged as a warning.
    KAS expands only `${NAME}` in those files, never kiro-cli's `${env:NAME}`, so
    a server it starts from one (not declared, not excluded whole, not held, not
    muted, not pooled, not Crew's own or mandatory, not registry-governed, outside
    registry mode, and reached by the agent's `tools` and `excludedTools`) whose
    stdio `env` or remote `headers` holds `${env:` gets a Kiro Crew SHADOW in the
    agent's block (`acp/kas_settings_mcp_env.py`, called in place of the stamp by
    the KAS harness and each sub-agent target, before the parents' and founders'
    limits). The shadow is the file's entry projected as an agent-file server
    with no session key, so it is the launcher or the header bridge, never a
    Connection bridge, and the entry is kept only when the projection came back as
    one; its file's `disabledTools` join `excludedTools`. The stamp lists the
    names under `envShadows`, and every stamp reader still treats each as the
    file's server (`kas_settings_mcp._declared_names`, the helper's
    `shared_servers`, `project_mcp_holds.project_hold`). A stdio entry with a
    reference in `command` or `args` or with a `cwd`, and a remote one with a
    reference in its `url`, an `oauth` block or a url the bridge cannot dial, keeps
    the engine's own launch, so `${env:NAME}` there stays literal, as it does in
    `powers.mcpServers` and agent-plugin servers. shortcut: a shadow follows an
    edit of its file at the next session or MCP re-inject, not through the
    engine's live watch of the settings files.
  - **claude-agent-acp**: does NOT read any config file or `--agent` flag, so
    `session/new` (and `session/load`) must carry the servers in the
    `mcpServers` param. `_session_mcp_servers()` — gated on
    `backend in ACP_BACKENDS_SESSION_MCP_ARRAY` (`acp_backends.py`) rather than on
    the harness's identity, so the next adapter that reads no agent spec joins the
    set instead of adding a branch — delegates to
    `acp/session_mcp.py:session_mcp_servers`, which reads the SAME
    materialized kiro agent spec (there is no CC-shaped second registry to keep in
    sync) and reshapes it to the ACP array (stdio →
    `{name,command,args,env:[{name,value}],type:"stdio"}`; url →
    `{name,type:"http"|"sse",url,headers:[{name,value}]}` — `env`/`headers` are
    required arrays, emitted even when empty, and the transport `type` is always
    explicit). The spec's `tools` references gate what mounts, so an entry kiro-cli
    declares but does not mount stays unmounted here too; `type:"registry"`
    catalog pointers are withheld; `timeout`, `disabledTools` and `autoApprove` are
    kiro-only and dropped (`autoApprove` deliberately — its CC equivalent would
    stop the call reaching Crew's gate). kirocrew-core/cron are re-derived from
    `agent.managed_mcp_spec_entry`, overriding a stale spec entry, and are present
    even when no spec exists. Read per spawn so MCP installs/toggles apply on the
    next session without a gateway restart.
- **Tools/allowedTools/toolsSettings**: Applied by kiro-cli via `set_mode`.
- **Prompt/resources/hooks**: Applied by kiro-cli via `set_mode`.
- **Denied commands**: Enforced at Kiro Crew's `hooks.py` PreToolUse gate;
  see [security](security.md).

Kiro CLI custom agents use a cold start with `--agent <name>` at spawn time.
Other backends follow the selection and projection contracts in
[agent-host-contract.md](agent-host-contract.md#1-agent-definition-and-layout).

## Protocol Flow

`initialize` → `session/load` or `session/new` → `set_mode` (conditional) → `set_model` (conditional) → drain notifications → `session/prompt`

A provider error is classified as `AcpConversationBindingMismatch` only when one
raw `message` or `data` field contains both the invalid preserved-thinking
signature clause and the statement that the block is bound to another
conversation. Splitting the clauses across fields does not qualify, and a merely
invalid signature remains a terminal `AcpError`. The mismatch is non-transient:
retrying the same native session resends the same rejected prefix. The dashboard
may replace that native conversation once, rebuild from visible history, and
retry only before any output or tool activity; attached sub-agents, Stop, a newer
message, a steer, or a session rebind refuse the destructive recovery.

`ensure_ready()` creates `_work_dir` once per instance (off-loop `mkdir -p`,
remembered via a flag) so the per-prompt warm path pays no filesystem syscall;
`_spawn()` re-creates it (also off-loop) on every spawn, and `_reset_state()`
clears the process and session id together, so every session-init path re-enters
`_spawn` first. A per-prompt re-check could not repair external deletion for a
live child anyway: kiro-cli's spawned shell inherits the client's cwd by inode,
not by path, so re-creating the directory does not restore it.

Steps 1–2 (`initialize`, `session/load` or `session/new`) block until a JSON-RPC
response arrives (base 240s) because the session ID is required before proceeding.
Before step 1, a spawn wrapped in a systemd scope waits for the user manager to admit
the scope, and that wait comes out of the 240 s window of `initialize` (see
[scope admission](#scope-admission)).
If the first attempt times out, `ensure_ready()` kills the process and retries once
with a fresh spawn — this handles slow kiro-cli first launches where MCP servers are
still initializing. A scope admission timeout is not retried.  `_wait_for_response()` checks `shutdown_event` each iteration
so init aborts promptly on Ctrl+C instead of blocking for the full timeout.

When the second attempt fails too and the harness handshook as a release outside its
tested range, the `AcpError` that `ensure_ready()` raises opens with a hint
(`client_turn_control.untested_startup_hint`) and keeps the harness's own error after
a blank line, behind the word `Details:`, so a surface that joins lines still shows
two parts. A session that never starts gets no tested-range notice row. The hint says
whether the release is newer or older than the range and names the command that
installs the tested release; the session of a scheduled job (a `cron:` key) reads as a
job and is told to run the job again, any other as a chat that starts a new chat.

- It is opt-in per backend (`_STARTUP_HINT_NAMES`, the Claude adapter today): a backend
  with no name there keeps its own text.
- It is added after a handshake for a coded error frame, a timeout or a process death,
  including a child exit that `_start_exit_error` reports as non-transient. A Claude
  spawn clears the handshake flag, so a retry that dies before `initialize` answers
  names no release. A refusal Crew raised itself, a sign-in
  failure (`AcpAuthRequired`), a registration throttle, a release inside the range and
  one the handshake did not name keep their own text.
- The dashboard's error card and a scheduled job's last error show it. A channel
  transport shows its generic line for an error that carries a harness frame, and a
  claude chat on the shared runtime starts through another path; neither gets the hint.
- The notice row of a session that started is a separate text and does not change.

**Activity-based deadline.** `_wait_for_response()`'s deadline is *not* a fixed
wall-clock. Every received frame (notification, deferred server request, or
foreign response) resets the deadline to `now + timeout`, bounded by an absolute
`_WAIT_RESPONSE_MAX_TIMEOUT` (600s) safety cap. This matters for `session/load`:
the adapter streams the ENTIRE prior transcript as `session/update`
**notifications** before resolving the load response, so a fixed deadline would
kill a long replay and silently fall back to `session/new`. Extending only while
the agent is actively sending data is safe for the init/handshake callers — the
hard cap still bounds a truly stuck handshake.

### Prompt timeout ownership

The prompt transport is the outer budget shared by dashboard turns, subagents,
and review callers. `resolve_prompt_timeout()` never returns less than the 4-hour
historical floor. Above that floor it follows the largest of the configured
chat-turn ceiling, `agent.subagent_timeout_secs` and the running chat turn's own
limit (`turn_limit.current_turn_limit_secs`), adding 60 seconds so the
owning outer layer reports its specific timeout before ACP can return a raw
transport failure. At or below the floor it returns the floor unchanged, with no
margin.

A subagent run resolves one explicit transport budget when execution begins:
the larger of the live configured transport budget and its already-captured
manager deadline plus the 60-second outer margin. Every original, transient,
model-fallback, stop-recovery, and dependency-recovery prompt in that run reuses
the same value through either `AcpSessionProvider` or `AcpProvider`/`AcpClient`.
Those providers declare `prompt_timeout_for_deadline`; the generic agent-SDK
resolver returns `None` for an undeclared legacy provider, and the run preserves
its exact one-argument `stream(message)` call rather than speculatively sending a
keyword or retrying after `TypeError`. A config reload can change future runs but
cannot move ACP inside an in-flight run's immutable manager deadline. The
ordinary `timeout=None` provider path continues to resolve live config, so
dashboard turns and non-subagent callers retain their existing behavior.

### Session Resume via `session/load`

When `set_resume_session_id(sid)` is called before `ensure_ready()`, the client
attempts `session/load` instead of `session/new`:

1. Check `agentCapabilities.loadSession` from `initialize` response
2. Verify `~/.kiro/sessions/cli/{sid}.json` exists on disk
3. Send `session/load` with `sessionId`, `cwd`, `mcpServers` (the pooled
   broker stubs, re-declared so the resumed session keeps talking to the
   shared gateway — `session/load` re-initializes the session's MCP servers,
   so an empty list would un-pool the session), plus eligible unpooled managed
   elements carrying their session token, and
   `_meta: {"_kiro.dev/session_file": "<path>"}` (required —
   without it kiro-cli silently ignores the request). `AcpRuntime.load_session`
   builds the same params for the multiplexed runtime.
4. On success (response contains `modes`): set `_session_id`, `_resumed = True`
5. On failure (JSON-RPC error, timeout, file missing): fall through to `session/new`

The resume ID is consumed on attempt (no retry loop). After successful load,
`client.resumed` returns `True` — callers use this to skip thread history injection.

**A KAS resume must prove history came back.** KAS has no transcript Crew can
stat, and it answers `session/load` for an id whose stored record is gone by
creating a new, empty record under that id, with a normal response that carries
`modes`. Taken as a resume, the turn gets the short `[SESSION RESUMED ...]` block
and no history, and the agent denies its own earlier work. So the provider's
resume on KAS passes `require_replay=True` to `AcpRuntime.load_session`. While
that load is in flight, the reader loop counts the `session/update` frames for
its id that carry `_meta.kiro.replay: true`, which KAS puts on every turn it
replays (`test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl`). A load with
none evicts the session (`evict_session`, which keeps the stored record, so a
wrong refusal cannot delete a real conversation) and raises `AcpResumeNotRestored`
(an `AcpRuntimeError` subclass), and the provider then takes the fresh-session
path with `_history_replay_needed`, the same one a failed load takes. The MCP
re-injection load and every other backend pass `False`. The provider also records
the refused id (`_resume_refused_sid`); when a resume prefetch saw the refusal, the
next prefetch of that id is refused before it starts a process ([session](session.md)).

`AcpRuntime.load_session` has a second caller on KAS: applying a dashboard MCP
config change to a LIVE session (`acp/session_provider_mcp_reinject.py`,
membership `ACP_BACKENDS_MCP_WIRE_REINJECT`). The engine registers a session's
`_meta.kiro.customAgents` batch once and ignores a re-sent `set_mode` or a
`session/load` of a session it still holds, so the provider first sends
`AcpRuntime.evict_session` -- the standard `session/close` as a bounded request
plus the local unregister, which frees the resident copy and KEEPS the stored
record (KAS's teardown verb, `_kiro/session/delete`, removes it) -- and then
`load_session` on the same id with no transcript path, inside
`AcpRuntime.keep_record_on_teardown(sid)`. The provider carries the memory mode
that SID actually stated (recorded on its handle, `""` when it stated none) into
the load, so the refreshed custom-agent frame retains the matching memory-tool
mount without trying to change KAS's stored policy, whatever
`agent.orchestrator_memory` reads now. A local KAS load states a policy,
which the engine applies to a missing record or one saved with no choice, and
validates the response's native memory acknowledgement before returning a
handle; a cloud SID, which stated none, is reloaded with none and checked for
none. The
load's failure arms end the
session through `terminate_session`, whose KAS verb deletes the stored record,
and inside that scope the call evicts instead. The engine replays the
conversation (counted `method_class=replay`, as a resume's replay is; the load does
not pass `require_replay`, so one that replays nothing still stands), the load
re-projects the batch from the spec as it now is, and the
returned handle replaces the provider's. The mark is consumed before the load's
first await, so the provider holds `_mcp_reinject_applying` from then until the
apply returns, and `AcpProvider.mcp_reinject_pending` answers True for either: the
slot keeps the old session's MCP report under the same id until the swap hands the
reloaded one over. Measured:
`test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl`,
`mcp-live-remove-live.jsonl`. The decision and the mark are the dashboard's
(`docs/architecture/mcp.md`, "Live reconcile"); the apply runs at the session's
next turn boundary under the shared-turn claim, never mid-turn. Both start
paths record on the handle `mcp_projection_fingerprint`, a digest of the MCP set
the request carried and of the Crew-side state only a sent load applies (the
projection with its Crew-only keys, among them the settings stamp's
`filesDigest` of the mcp.json entries KAS reads on load, the agent spec, the
confidential clients' secret digests, the vault identity, the member mount;
`acp/mcp_projection_fingerprint.py`). Both take the session array in the form
before any loopback web entries: a load digests before it sends them, so a
`session/new` retried with them digests its stdio array, not the one it sent.
A handle that has a digest is not evicted
first. Its load runs with a `before_send` hook, awaited once the
request is composed and before the park, the loopback record or the request: an
equal digest raises `McpProjectionUnchanged`, nothing is closed or sent and the
session keeps every MCP connection (a confidential client whose earlier
`setClientSecret` failed is sent to the resident session first, through the same
`deliver_prereg_clients` cache); only a host in `ACP_BACKENDS_MCP_WIRE_REINJECT`
computes the digest at all; a different one clears the old handle's
digest (a load that then fails must not let a later equal compose keep the closed
session), evicts and the load goes out. Once the hook has closed the session it
answers "send" to every later call, so a fallback retry that recomposes the load
cannot keep the closed session even when its compose equals the old digest. The
digest keeps its parts, each value hashed, so the hook also declines a load that only
adds servers (`only_adds_servers`) while a background job holds the session
(`background_tasks.provider_jobs_held`), and the mark is set again for the next turn;
any other difference is sent at once, since it may take access away.

Step 3 (`set_mode`) is **conditional**: sent for all kiro-cli backend agents.
Skipped for claude-agent-acp, whose `session/set_mode` takes permission modes
(`default`, `acceptEdits`, `plan`, ...) rather than agent names. A claude
session uses that verb only to pin `default` when it starts in `auto`,
`bypassPermissions` or an unreported mode (`_pin_claude_starting_mode`, see
claude-code-provider.md).
Two of the guards in front of it, on `session/new` and `session/load` alike,
end the session rather than let it run as a different agent. Guard (A): when
the response advertises a `modes` list, the requested agent must be in it
(`AcpRuntime._mode_available`); an absent id is refused naming the spec file
and `kirocrew setup --agent-only`, never silently left on the host's default
mode. The reader frames `availableModes` through the skill views adopted last,
which hide an agent whose spec was written after they were prepared, so on
`session/new` an id those views have neither a view nor a recorded refusal for
is re-prepared once under the projection lock (`_learn_unprojected_agent`) and
refused only when it still has no view (a view another start adopted after
this start's request went out counts without a preparation of its own, and a
recorded refusal is refused as before). The alias the request went out with
does not count, whatever was adopted since (aliases are content-addressed, so an
unchanged spec keeps its alias): the host was asked with that view and does
not list the agent under it, so the start is refused at once. With a new view,
the start goes on to the bracket,
which prepares, checks and sends its own fresh view as for any other agent.
A preparation there that raises keeps Guard (A)'s refusal, and one that adopts
nothing is recorded as unadopted like the bracket's, so a concurrent start
whose `set_mode` is pending fails closed until a later view is adopted.
Setup writes only the specs Kiro Crew owns (`OWNED_KIRO_AGENT_FILES`), so
when the absent id is the configured `agent.default_agent`, is not one of those
and has no spec file, the refusal names the setting and
`kirocrew config set agent.default_agent kirocrew` instead, the remedy
`kirocrew doctor` prints for the same state
(`side_readonly_spec.missing_default_agent_explanation`, read off the event
loop). Guard (B) and the KAS route's missing-definition refusal
(`apps.manager_lookup.missing_agent_reason`, for an agent no app declares) give
that remedy too. A Bot's agent (the mate conductor or worker, or a Bot's own
file, all in `~/.kiro/mates/agents/`, which kiro-cli does not list and setup does
not write) gets a refusal that says so and points at the dashboard's Bots page
(`side_readonly_spec.bot_agent_explanation`). A published `<agent>--readonly` side spec is the exception: its refusal
explains the derived spec and names the base agent
(`side_readonly_spec.unavailable_mode_explanation`; see [side.md](side.md)).
On the Kiro CLI harness (the three raise sites pass `kiro_cli_engine`, true only
there: `runtime_session_create`, `runtime_session_load` with
`self._harness.backend == ACP_BACKEND_KIRO`, and `client_start`'s Kiro arm), a
present file that sets `permissions`, `excludedTools` or `includePowers` and
neither `allowedTools` nor `toolsSettings` gets a different answer: if
`kiro-cli agent list` marks it `(v3 format)`, it is an agent for kiro-cli's v3
engine, and the remedy is to spawn it with backend `kas` when a spawn naming
`kas` would be admitted here (`kiro_on_kas_notice.kas_backend_offered`), else
the remedy says that no backend offered on this host runs kiro-cli's v3 engine.
`kiro-cli agent validate` passes such a file, so it is not offered there. The fields only decide
when that sentence shows; the cause it names is what kiro-cli itself reports. Guard (C): the shared runtime asks its harness
`activation_refusal(agent, resp)` (harness-parity H13: a seam, not a backend
test); the spawn-time hosts answer `None`, and the KAS harness reads the
advertised entry's `_meta.kiro.resource.source.origin`
(`_dispatch.advertised_mode_origin`). The value `bundled` -- the one stamp
MEASURED on kiro-cli 2.23.0 for the engine's own agents -- means the engine kept
its OWN built-in under that id and discarded the `customAgents` definition; a
`set_mode` would succeed and run the built-in under the Bot's name, so the
harness answers the refusal text -- the id is reserved for a built-in agent,
plus the mate-side remedy in the dashboard's own labels (the Agent Template
tab; on the Bot's own copy 'Save as new template…' under another name or
'Reset my changes'; on a shared template -- one created under a reserved id
before the refusal existed, where neither control renders -- the template
picker at the top of the tab), in plain words with no wire vocabulary or
session id, the id in curly quotes as the dialogs render it. Only that measured stamp refuses: an absent stamp (kiro-cli,
the offline fake, an older engine) is not evidence and never refuses, and a
positive stamp this code has never measured (an engine that renames `client`)
is logged at WARNING and let through, because kiro-cli is the operator's own
install, not pinned by Crew, and an unmeasured value must not become a
session-start denial of every Bot with a rename remedy that cannot help.
The ids measured to trip (C) on kiro-cli 2.23.0
(`agent_files.KAS_RESERVED_AGENT_IDS`) never reach the wire under their own name:
`attach_kas_custom_agents` sends the batch entry as
`agent_files.kas_wire_agent_id(id)` (`<id>-crewmate`), and both session-start
paths read the advertised modes, ask (C) and send `set_mode` with that same wire
id, so a `default` Bot carried over from kiro-cli runs unchanged. Nothing
else sees the alias: the batch Crew records, `handle.active_agent` and
`kas_projected_agent` keep the Bot's id, and a `current_mode_update` naming
the alias is mapped back through the registered batch
(`_dispatch.kas_crew_agent_id`). (C) is the read of the wire itself, so a
built-in a later engine adds under a new id fails loudly instead of resurrecting
the silent substitution. (Guard (B) is the spawn-flag check for a markdown-only spec on a
JSON-only host, `_spawn_agent_not_loaded_reason`.)

On KAS, `session/new` already names a mode as `_meta.kiro.modeId`
(`KasHarness.session_request`). Without one the engine starts the session in its
`vibe` mode, which would first start every `~/.kiro/settings/mcp.json` server.
The mode named is the batch's first entry, the session's own agent ahead of any
sub-agent target (so a session on the runtime default gets it too), unless that
agent's block still declares MCP servers of its own (one the hoist moved onto the
session does not count). Then the request also registers
`kirocrew-session-start` (`acp/kas_start_agent.py`), an agent with no server, no
tool and no `mcp.json` reach, and names it instead: the engine queues the running
agent's servers ahead of the session-level array, so a session that started in
its own agent would connect Kiro Crew's servers last (see "KAS managed MCP
readiness" below). The `set_mode` that follows is then a real switch to the
session's own agent, and it is what queues that agent's servers. Reports staged
before that switch can only name session-level servers, which the switch leaves
running, so they still count toward readiness (`start_mode_ran_servers`, a
harness seam every other host answers `True`); reports staged in any other start
mode are skipped as before. The start agent
is left out, and the session starts in its own agent, when that agent mounts the
engine's sub-agent tool (the tool's roster is the session's registered agents),
when an entry already carries the id, or when the batch is at the engine's limit
of 50. `set_mode` is sent either way. Guards (A) and
(C) therefore judge a session that may already run the named mode, and a refusal
ends it through `terminate_session` before any prompt, so no prompt runs in the
start agent. An id the engine cannot
resolve falls back to `vibe` with a `_kiro/customAgent/not_found` notification
(measured on the 0.66.33 bundle), so (A) still refuses a dropped entry.
`session/load` names no mode: the engine resumes a session in the mode it
stored, its own agent, and ignores `_meta.kiro.modeId` on a load, so that
agent's servers queue first again. It does take the agent definitions re-sent
with a load over the ones it kept. A re-open a person is waiting on
(`mcp_start_wait.person_waits`, see "Which servers the first prompt waits for"
below) uses both facts, on a host that can free a session and keep its record
(`can_release`) and for a batch that ends in the start agent `with_start_agent`
appended. An entry that only carries the id (a sub-agent target the user named
that way) is not it: it declares what its author gave it, servers included.
`runtime_session_load._park_in_start_agent` runs before the load and sends up to
three requests, none of which starts a server of the session's own agent:
`session/load` with
`kas_start_agent.parking_load` (the session's own agent without `mcpServers` and
with `includeMcpJson: false`, an empty session-level array), `session/set_mode`
to the start agent, which makes it the stored mode, and the release verb. That
`set_mode` is the one the runtime sends outside
`runtime_mode_activation._activate_mode_bracketed`: the start agent is Kiro
Crew's own entry, built in code with no spec file, tool or server, so it loads
no spec to bracket, and a switch that fails here must leave the re-open its
fallback, where the helper would end the session
(`test_every_set_mode_send_goes_through_the_one_bracketed_helper` holds it to
that one id). Only
a session that load brings back in its own agent is parked. One the engine
brings back in another agent of the batch (a session can be switched to one
while it runs; that load starts that agent's servers) is freed and left in it,
because the switch after the load would
put its own agent in that one's place; its re-open takes the order it always
took. The
load that follows then resumes in the start agent, queues the session-level
array alone, and the `set_mode` after it queues the agent's servers behind and
puts the session's own agent back as the stored mode. Measured on kiro-cli
3.2.0 with six slow agent servers, Kiro Crew's server connected 3.0 s after a
plain load and 1.2 s after a parked one; the three requests took 0.2 s, and the
earlier turns were replayed and the session's tools answered as after a plain
load.

Every other resume sends one load, as it always did. Three things keep a
session whose re-open was cut off between those steps (stored mode: the start
agent) whole, whoever resumes it next. Every KAS `session/load` registers the
start agent, under the refusals `session/new` applies, because a stored mode the
batch does not carry resumes in `vibe`. `load_session` activates the runtime's
own agent when the caller named no agent and the session came back in the start
agent, or in a mode the load sent no definition for, as `create_session`
activates an injected default. And frames staged in
the start agent count toward readiness on a load as they do on a new session
(`start_mode_ran_servers`). A session stored in the start agent whose agent has
since lost its servers or gained the engine's sub-agent tool, or whose batch is
full, resumes in `vibe`: no definition was sent for that mode, so the same
activation puts the session's own agent back, and a mode the batch did carry
(the session's own, a sub-agent target) is left as the engine resumed it. A
session the engine or another client left in one of the engine's own built-in
agents (`vibe`, `spec`, `plan` and the like) is put back in its own agent the
same way, because the engine answers that load exactly as it answers one whose
start agent fell back to `vibe` (measured, kiro-cli 3.2.1); Kiro Crew itself
has no way to put a session in a built-in (its agent picker starts a new
session, and nothing calls a running session's `set_mode`:
`test_no_kiro_crew_entry_point_switches_a_running_session`). One more
limit: the start agent is known by its id, so a session that was switched to
another agent carrying that id is put back in its own agent as well. When
the engine does not advertise the session's own agent, guard (A) refuses the
load and the provider starts a fresh session and replays
Kiro Crew's own transcript. A parked copy the engine did not confirm freeing is
recorded (`_parked_copies`): the parking step raises, and a later load of that
id on the same process is refused, because the engine ignores the batch of a
load for a session it still holds and the held copy's agent declares no server.
A parking load the engine answered with an error loaded nothing, so the id is
not recorded and the provider's retry past a stale session lock loads it again;
a load with no answer, or an answer too large to read, may still be held.
Pinned by `test_kas_reopen_parking.py`.

Step 4 (`set_model`) is **conditional**: only sent when `model` is explicitly
set (i.e., for the default kirocrew agent).  Custom agents skip this so
kiro-cli uses the model from their own agent config file.

**Advertised models and read-path revalidation.** Each `AcpSessionHandle` keeps
the `availableModels` its own `session/new` answered as `available_models()`.
That answer is captured once, and a lookup racing a token refresh can return the
free tier. Two paths heal it through the runtime's `probe_advertised_models`,
which opens a throwaway minimal session (no MCP servers, no mode) on the same
process and ends it before returning (or, when its `session/new` outlives the
probe's budget or its caller is cancelled, once the late answer lands):
`refresh_available_models` before an
explicit `set_model` pick is refused, and `maybe_refresh_available_models(catalog_ids)`
on the model-picker read path. The read-path call probes only when the snapshot
would drop a catalog row by `catalog_row_would_drop` (the dashboard filter's own
per-row verdict, skipping the case where that filter fails open to the full
catalog) and the snapshot is suspect -- never probe-confirmed, captured within
`_READ_PATH_SPAWN_RACE_SECS` of spawn, or `auto`-only -- and a confirmed snapshot
probed within `_READ_PATH_REPROBE_MIN_INTERVAL_SECS` is trusted. The probe is one
shielded task per handle under `_READ_PATH_PROBE_DEADLINE_SECS`; a deadline miss
raises `EntitlementRevalidating` (the endpoint answers `503
model_list_revalidating`) while the task keeps running, a later read awaits the
same task, and a probe failure returns the current snapshot unchanged.

`probe_advertised_models` is single-flight with two independent clocks, both
`_ENTITLEMENT_PROBE_TTL_SECS`: a non-empty success replays on its result clock,
and an empty or failed attempt replays as `[]` (no evidence) on its attempt
clock, so a failure never revives an expired success and a burst of reads costs
one round-trip. `force=True` -- passed by an explicit `set_model` pick and the
spawn-time pin check -- skips only the attempt-clock replay, so a user action
always earns a fresh probe; the read path leaves it `False`. Either replay is
served only if its clock is at least as new as the snapshot the caller holds
(`not_before`): a cached broader answer can never replace a session's newer
narrower one, and a failed attempt that predates the snapshot never stands in
for the probe it has yet to receive. The handle dates the snapshot it stores by
the answer's own clock (`entitlement_probe_result_at`), not by its call time, so
its floor never rises above the data it holds and a replayed answer is never
re-dated out of the spawn-race window it was captured in.

**Direct-spawn revalidation.** `AcpClient` owns one process and one session, so
it has no runtime probe to borrow. It stamps its own `session/new` capture
(`_available_models_captured_at`, unconfirmed) and, before an explicit
`set_model` pick is refused or a startup pin is withheld on kiro,
`refresh_available_models` asks again: a snapshot a probe confirmed within
`_ENTITLEMENT_PROBE_TTL_SECS` is returned as is (fresh -- no round-trip); otherwise
`_probe_advertised_models` asks on a DEDICATED short-lived transport: a throwaway
`AcpClient` built by `_entitlement_probe_client` from this client's own launch
inputs (work dir, agent, env, backend, sandbox mode, gateway overlay, session key),
so `_spawn` starts it exactly as it started this session. On its own process it
waits for scope admission (`_admit_scope`), then
sends `initialize` (the same `_initialize_params` this session's handshake sends)
with the budget admission left, and, before `session/new`, re-verifies the derived spec with
`require_unchanged_derived_spec` -- the same verify→create bracket every other
spawn path closes between initialize and session creation, so a spec revoked
during probe init aborts (raising `DerivedSpecStale`, absorbed as an empty answer)
rather than creating a session that would start that revoked spec's MCP server
commands. It then sends one minimal `session/new` (the pooled broker stubs, for
cost only), reads the answer through `advertised_models_from_session`, ends it
with the harness's teardown verb and shuts the process down, bounded by
`_INIT_TIMEOUT + _ENTITLEMENT_PROBE_TIMEOUT`. A non-empty answer replaces the
snapshot, dated by its arrival and marked confirmed; an empty or failed one is no
evidence and the refusal stands. There is no failure replay: the callers are user
actions and the picker read, the direct-client form of `force=True`.
`refresh_available_models` owns single-flight: a caller arriving while a probe is
in flight awaits that same (shielded) probe, so an overlapping picker read and
explicit pick start one probe process, never two. Because the probe never touches
this session's stream, nothing it emits -- session updates, substitution
advisories, and the MCP OAuth and init frames (keyed by `serverName`, no
`sessionId`) of whatever servers kiro-cli starts from the spec for it -- can enter
this session's notification buffer, its `_oauth_emitted_servers` dedupe or its
event stream; no frame filter, prompt hold or turn guard is needed, and isolation
does not depend on which servers the probe process happens to start.

Step 5 drains MCP server init notifications (both after `session/load` and
`session/new` — loading a session triggers MCP re-initialization).

A harness in `ACP_BACKENDS_NO_MCP_INIT_FRAMES` (claude-agent-acp) sends no MCP init
frame over ACP. Claude Code connects the servers inside its own process and waits
for them in the first prompt, and it offers a server that needs sign-in as a URL
elicitation, a request the turn reader answers. So on that harness step 5, and the
same drain after a fresh conversation's `session/new`, pass `idle_exit=0.0`. The
drain folds what was buffered while the start's own requests were answered, then
returns without waiting the 0.5 s `_DRAIN_IDLE_EXIT` on a quiet pipe. A frame that
arrives later stays unread on the pipe: the idle reader holds it and the first
turn's reader reads it. Pinned by `test/test_acp_post_session_new_drain.py`.

### Notification Buffering

`AcpClient._wait_for_response()` buffers all JSON-RPC notifications in
`_mcp_notifications` instead of discarding them. `_drain_notifications()`
processes buffered notifications first, then reads any remaining from stdout.
A `_claude/sdkMessage` (claude) reaches neither: `_read_message` reads it into the
task state (`raw_sdk_tasks.take`), and it extends no request's deadline.

The multiplexed `AcpRuntime` has the same guarantee for session-scoped init
frames even though it cannot register the session queue until `session/new`
or `session/load` returns the session id. While either request is in flight, the
runtime stages matching `_kiro.dev/mcp/oauth_request`,
`_kiro.dev/mcp/server_initialized`, and `_kiro.dev/mcp/server_init_failure`
notifications in a bounded buffer and transfers them into the new handle's
queue once the id is known. `AcpSessionHandle.drain_init()` retains OAuth
requests for `pop_pending_oauth_requests()`; the registration frames are what
arm its idle shortcut (below). Staging is cleared when the last concurrent init
finishes, including failure paths, so a stale approval URL cannot leak into a
later session. A start whose caller already timed out keeps its own copy of the
frames on its `StartCollector`, because the frames outlive the caller's budget.
While another init is open its late frames land in that buffer as well, so the
timeout diagnostic, which reads the buffer un-keyed, counts a live collector as a
start in flight (below).

`drain_init()`'s idle shortcut means "quiet **after** the servers reported",
not "quiet, therefore done": until the first MCP registration frame
(`server_initialized` / `server_init_failure` / `oauth_request`) is observed,
queue silence is treated as a server still booting — an npx-based stdio server
spends seconds on npm resolution plus a Node boot before emitting anything —
and the drain keeps waiting, bounded by `_MCP_DRAIN_NO_REPORT_CEILING`. Once a
report has been seen it allows up to `_MCP_DRAIN_DURATION` more and exits
after `_MCP_DRAIN_IDLE_EXIT` of silence, so warm sessions (whose registration
frames were staged during `session/new`) arm immediately and pay no extra
latency. The session's MCP report (`McpSessionReport`) arms the shortcut too:
once no server it declares is still starting (`McpSessionReport.still_starting`),
whether a `_kiro.dev/mcp/*` frame or a `_kiro/mcp/status` snapshot carried the
report. That is the way a KAS session normally arms it, because KAS reports
readiness in `_kiro/mcp/status` snapshots; without it every KAS session whose
agent declares only external servers would wait out the whole ceiling. A
declared list cut at its cap skips the check. On a host with no readiness
barrier (kiro-cli), the start then also holds for Kiro Crew's own declared
servers that are still starting (`acp/crew_servers_wait.wait_crew_servers`), at
most `MCP_SERVER_WAIT_SECS`: the drain can end while `kirocrew-core`, where
`mcp_server_wait` lives, has not reported, and that turn would have no tool to
wait with. It holds only once the host has reported some declared server this
session, and not under a declared registry mode: kiro-cli sends nothing for a
server its registry dropped, nor for one it is still starting. There, if none of
Crew's own servers has reported once `MCP_SERVER_WAIT_SECS` has passed, each one
still unreported is recorded failed with `GOVERNED_DROP_REASON`, as the KAS
barrier does, and the report's reader is told; otherwise they would read as
still starting for the whole session. Past that bound `McpSessionReport.given_up`
already counts a server still connecting as given up, so a sub-agent's wait for
one is unchanged. Once one of Crew's own servers has reported, nothing is
recorded. A mode-switched session gets the
same check: the switch has already dropped what reported before it was
requested (`McpSessionReport.forget_reported`). A session with no MCP servers
at all is the one case that pays the
full no-report ceiling; a runtime whose agent is KNOWN to be MCP-free — the
`kirocrew-lite` background runtime, whose config Kiro Crew itself writes with
an empty `mcpServers` map — opts out via
`AcpRuntime(expect_mcp_reports=False)`, which passes a zero ceiling and keeps
the idle shortcut active from the start (the pre-ceiling behavior). A KAS
process spawned for a tool-less agent has MCP switched off
(`_kiro/mcp/toggle {enabled: false}`, `runtime_spawn_launch._send_mcp_off_if_toolless`,
which sets `AcpRuntime._mcp_switched_off` for that spawn; the spec it judges is the
one that spawn's handshake read, `AcpRuntime._spawn_spec`, cleared at the start of
each spawn, and it reads the spec itself only when the handshake read none), so no
server of any
session on it can report: `_wait_managed_mcp` passes it a zero ceiling as well,
and a tool-less agent such as `kirocrew-lite` no longer waits out the 6 s
ceiling on every cold start. Its providers push no gatewayd claim either, at a
turn or a rekey (`session_provider_claim._starts_no_mcp_server`), since no stub
of it registers. A host that names no MCP-init frame is the third
zero-ceiling case: only the kiro family (kiro-cli and KAS) declares
`notification_aliases.mcp_init`, so on codex-acp, claude-agent-acp and goose no
report can ever end the wait early. `AcpRuntime._host_sends_mcp_init` is False
for such a host, and all three drain sites (the readiness drain in
`runtime_session_create` and `runtime_session_load`, and the external-only drain
in `runtime_session_load`) then pass a zero ceiling. An unknown backend keeps the
wait; its spawn refuses it later with the harness's own error. The spec's
switched-off servers are still recorded from `_expect_mcp_reports` alone, so
they keep their `disabled` row on these hosts too. Every other agent keeps the
ceiling.

Every one of these drains, and `wait_mcp_ready`, reads the session queue and
discards the responses on it. So `AcpSessionHandle.set_config_option` never
reads its answer there: it sends through `AcpRuntime.send_request_for_answer`
and waits on that future, with the shared error mapping
(`session_handle_model_selection.raise_answer_error`, which `_wait_for_response`
also uses) and a timeout of `_CONFIG_OPTION_REPLY_TIMEOUT` (10 s) from the send.
A caller can send writes while the start's MCP wait runs: `create_session`'s
`on_mode_set(handle)` is called once the mode is set, right before that wait,
and the tasks it starts copy `START_WAIT_END`, an event `create_session` sets
when the wait ends. A config-option write one of them sends waits for its answer
until the later of its timeout and that event. In the provider's early pin task
(`START_RELEASE`, `acp/kas_start_late_answer.py`) a write unanswered then releases
the start and stays registered for up to `LATE_ANSWER_BOUND` more, so a late
answer ends the write instead of falling to "Unmatched response". The session
takes prompts during that wait, so its first turns can run before the start's
effort lands, at the engine's own level. A write the wait sends itself (the
served-default switch) keeps its plain timeout, since it could never outlast a
wait that is waiting for it. A late adoption never calls `on_mode_set`. KAS answers late while it connects a new session's
MCP servers, so the provider sends a start's configured model this way, once the
drain has stored the session's `model` select
([model-selection](../common/model-selection.md#one-function-applies-a-starting-sessions-model)).

**An unattended run waits longer, for named servers.** The drain above gives a
server about a second after the first report, which a slow `node` server can
miss; the session then prompts without its tools. Chat lives with that, because
a person sees it. A webhook or cron run has nobody, so before the first prompt
of a NEW session it calls `wait_for_declared_mcp(UNATTENDED_MCP_WAIT_SECS)`
(30 s, `agent_sdk/mcp_problems.py`) on the provider. An app chat is the one chat
that waits too. The eager spawn skips an app-bound slot, so the turn that
claims a NEW session for it starts the app agent's servers and its prompt in
one go, and an app's own server can take three seconds to connect on a cold
start. `_turn_admit` (`dashboard/chat_turn/turn_admission.py`) therefore calls
`wait_for_declared_mcp(APP_CHAT_MCP_WAIT_SECS)` (10 s) after the claim, inside
the block that releases the session if the turn is cancelled. A turn on a live
session of the chat does not wait. Both transports implement
it (`AcpSessionHandle.wait_for_declared_mcp`, and `AcpClient` through
`_drain_notifications(until_declared=True)`): it keeps draining init frames,
handled exactly as the drain handles them, until every enabled `mcpServers`
name of the agent spec, and on kiro-cli every enabled `mcp.json` server the
spec's opt-in mounts, has reported initialized, failed or awaiting
authorization, or the host said it will not start it (disabled, or dropped by
its MCP registry: `McpSessionReport.still_starting`), or the bound passes. On
`AcpClient` the wait also ends when kiro-cli sends
`_kiro.dev/mcp/governance_disabled` (`METHOD_MCP_GOVERNANCE_DISABLED`): it
turned MCP off for the session, for example after its governance read failed,
so no declared server will report. The report keeps that word as
`McpSessionReport.governance_off` until the next session. The
run's warning names the servers it lacks and how long it waited, measured,
since a failed or dropped server ends the wait early. The names come from the
spec snapshot the
unresolved-ref guard already reads (`McpSessionReport.record_declared`, which
skips a muted entry by the launch's own `mcp_entry_is_muted` rule), and only on
kiro-cli and KAS (and, on the runtime, with `expect_mcp_reports`): kiro-cli
launches the spec's own servers via `--agent` and reports each one. KAS on the
runtime declares only the spec's enabled servers that the session's wire array
carries or the active custom agent's projected `mcpServers` keeps (a
third-party server is in one or the other): it starts those and
reports each in `_kiro/mcp/status`, while a spec server Crew held back from
both would never report. On KAS that snapshot follows the user-level rule of
`resolve_projected_spec` (`harness.kas_spec_projection.user_level_ref_spec`):
when the user level declares the name it is the user-level spec, with a
checkout spec of the same name adding only its switch-off keys, so a folder's
own `.kiro/agents/<name>.json` neither empties the list nor names servers the
session does not run. Crew's default servers and a template's approved
additions are left out of it, and every other name (a project-only agent, a
mate service agent the service folder declares, the background helper, the
derived worker and heartbeat agents, a live Bot's file) is read
project-nearest as on kiro-cli. On another host a spec server may be
held back or never report, and every run would pay the whole bound. The
`mcp.json` names are read in the same off-loop hop as the snapshot
(`AcpClient._spawn`'s workspace hop, the runtime's
`_pooled_session_servers_and_ref_spec`) by `agent_sdk/mcp_json_reach.py`: when
the spec states `includeMcpJson: true` (or its older name, `useLegacyMcpJson`,
which kiro-cli reads as an alias and the KAS projection sends as
`includeMcpJson`), the enabled servers of
`<kiro home>/settings/mcp.json` and of the checkout's `.kiro/settings/mcp.json`
that the spec does not define itself, leaving out one muted in either file.
Both files are read through the credential gate (`hooks.safe_read_file_bytes`),
so a link to a protected file adds nothing, and at most 256 names of up to 256
characters are kept (`MAX_MCP_JSON_NAMES`, `MAX_MCP_JSON_NAME_LEN`). A
spec that states neither key counts as not opted in
(`mcp_json_reach.UNSTATED_OPT_IN`), because what kiro-cli does with a missing
key is not settled. The same names satisfy a `tools` ref on
`ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE` hosts (the `mcp_json` argument of
`unresolved_server_refs`), so a ref to such a server is not reported as
`declared by the agent spec but not configured`. `declared_not_ready()` decides the outcome: a webhook run records
`degraded` instead of `completed`. `declared_never_reported()` is what its
notice names, because `problem_summary()` already names a failed or
awaiting-authorization server with its reason. Of those names, a server the
report holds as `registry_dropped`, which `problem_summary()` does not name, is
named in its own clause as dropped by the organization's MCP registry, not as one
that never reported (`mcp_problems.missing_mcp_notice`). A cron run, which prints no
problem summary, names every not-ready declared server at the top of its
result when that set changes from the job's last run
(`declared_mcp_not_ready_note` passed to `declared_mcp_note_change`, keyed on
the job, so a stateless job's fresh session per fire does not reset it). A single-agent run's
duplicate-result check hashes the result with the run's full missing-server
note in front, printed or not, so the same answer with the same missing set is
still a duplicate and a changed set is posted. An agent sequence keeps one combined note
per run, naming each step's missing servers, under the job's key and records it
only once the run's result is stored; its duplicate-result check hashes the result
with that combined note in front, as a single-agent run's does. A task-runner step, a workflow agent step
(cold, pooled after each reset,
or unpooled) and a heartbeat turn wait the same way on a new session. A task-runner
step adds `missing_mcp_notice()` to the MCP notice it already sends, read from its
session's report at the step's end, so a server that came up during the step is not
named; once a handler's reset (a failure's or a compaction's) left the report blank
(`mcp_problems.session_mcp_report_blank`), the reading taken from the live report just
before that reset stands in, or the one from when the session opened; a heartbeat names every
not-ready declared server at the top of its result when the set changes, as
cron does, and a `HEARTBEAT_KEEP` result, which is not delivered, does not count
as printed; a workflow
step's value is data the script computes with (parsed under `schema=`), so only
the wait's own warning log names the server there. Left out: a sub-agent, whose
first turn already carries the servers it cannot use (`_spawn_mcp_notice`) and
whose notice has no never-reported bucket yet; the task-runner refine turn and
workflow authoring, which refuse every tool call; and a step's self-review and
lesson calls, which answer JSON from the text their prompt carries.

**`problem_summary()` renders the report's bad news, and nothing else.** The
report answers two different questions, so it has two renderers: `payload()` is
the whole picture a dashboard draws (including `ready` and `configured`), and
`problem_summary()` is one line naming only what this session cannot use --
`failed to start`, `awaiting authorization`, `declared by the agent spec but not
configured` -- and the EMPTY string when it can use everything. Empty-on-clean is
the contract, not a caller's convention: a consumer prints the line
unconditionally and a healthy session stays silent everywhere. It is declared on
`providers.base.SessionMcpReport` beside `payload()` because the consumers that
need it most sit outside this layer, where the agent-SDK boundary gate refuses a
new ACP import -- a sub-agent spawn reaches it through the report the provider
already hands it (`subagent_manager/run.py`).

`include_reasons=False` keeps the server names and drops the failure text. A
reason is the failing server's own startup output, so in the OAuth and
remote-contacting cases it can carry content nobody here authored, and
`sanitize_sink_text` bounds credentials, URLs, control characters and length --
none of which disarms a plain-English instruction. A log a person reads takes the
reasons; a sink that feeds a MODEL asks without them, and fences the names it does
pass.

### The session MCP report follows its servers (`acp/mcp_session_report.py`)

A session's report is current for as long as its transport reads, during a turn
and between turns. A report filled only while the session starts would show a
server that connects eight seconds later as "no report" for the life of the
session, in the chat's MCP panel and for every other reader.

- **One fold, at arrival.** A frame a session owns is folded in once, by
  `McpSessionReport.fold_frame`, where it first reaches the session. On the shared
  runtime that is the reader loop, before it routes the frame
  (`AcpRuntime._fold_mcp_frame`, beside `mcp_connect_progress.observe`), and the
  copy of the frames staged while the session id was unknown
  (`_finish_create_session`, `load_session`). The start drain, the pre-turn drain
  and a turn's dispatch loop take frames off the session's queue and fold nothing.
  A frame must name the session (`params.sessionId`): a sessionless one is
  broadcast and is never credited. The fold never raises into the reader, which
  serves every session on the runtime: a frame it cannot read is left out. A
  frame the runtime makes itself (the consent request of a sign-in,
  `_answer_open_external_url`) is folded the same way before it is queued. A
  server awaiting sign-in stays that while the host's snapshots list it as
  connecting: its consent link is still open.
- **The report is opened with the queue.** `_open_mcp_report` begins the report
  and registers it under the session id with no `await` before the queue is
  registered, so no frame can reach the session ahead of its report and nothing a
  frame reported is wiped by a later reset. The handle holds the same object.
- **A real mode switch forgets the previous agent's servers.** The session-start
  paths take `fold_mark()` just before they send `set_mode` and, when the mode
  really changed, call `forget_reported(mark)`: what frames reported up to the mark
  described the agent the host started the session on. A frame that arrived after
  the mark is the new agent's (the host can report it before it answers the
  switch) and stays, and so does everything Kiro Crew recorded itself (a server it
  left out, a governed drop, a mount-check finding). The registry-dropped list
  goes the same way: it is forgotten when the snapshot that set it came before
  the mark. The marks, and each marked server's first-report time (`settled_at`), are
  kept only for names the report tracks, so the bucket caps bound them too.
- **One vocabulary for a server's state.** `not_ready()` sorts every server the
  session cannot use into exactly one of `disabled`, `registry_dropped`,
  `needs_sign_in`, `failed`, `connecting` (tested in that order); `ready` is
  the connected list. `connecting` is every server the session
  expects and has not heard a settled state from (`still_starting`): one the spec
  declares, one Kiro Crew sent on the wire (a Connection's bridge, a routed
  stub), one the start left to its first turn, or one the host's latest snapshot
  lists as not settled. It is claimed only once the HOST has
  reported something (a status snapshot, or any server's start), never from
  what Kiro Crew records itself (a server it pruned, a mount-check finding): a
  host that never reports its servers, such as a harness with no status
  frames, would otherwise have every server read as starting
  for ever. A status frame is the host's whole list,
  so what the host calls disabled or pending is replaced by each snapshot, never
  added to. A server the host reports `disabled` is switched off, not failed: it
  leaves the `ready` and `failed` buckets and `failures`, so the payload's
  `failed`, `problem_summary()` and the Capabilities pane never call it a failed
  start, while `has_reported` and `unreported` still count it as reported. One
  the host also marks as needing a sign-in stays in `awaiting_auth`, and the
  readers that go by bucket (the session-options MCP ring, `/mcp`) keep its
  sign-in reading. The sources are each bounded, so they are joined whole and a name
  is placed by what is true of it; `not_ready()` cuts nothing, so servers that
  are ready never crowd a connecting one out and no server leaves every state
  without a word. Empty states are left out. Each source holds at most
  `MCP_STATUS_CAP`, 256 names (one name for the bound, in
  `agent_sdk/mcp_problems.py`, read by the report as `STATUS_CAP` and by the
  block's still-starting row): the `ready`, `failed` and `awaiting_auth`
  buckets, a snapshot read, the wire roster, and the declared, muted and
  registry-dropped lists. It is four times the largest set measured, so a
  session with 64 of the user's servers beside Kiro Crew's own is described
  whole.
- **One cut, always counted.** Every list of the report is cut by one helper,
  `mcp_report_bound.keep`, which answers what the list keeps and how many names
  it left out, and holds nothing past the bound. No list is sliced anywhere
  else (`test_mcp_report_bound.py` reads the syntax tree for a slice, a length
  or bound comparison and a counted or early-ending loop, and runs every
  bounded list under, at and over its bound). A host status snapshot is read in
  one place too, `mcp_report_bound.read_status_snapshot`, which hands the report
  only bounded fields of an entry (a cleaned name, a status, a cleaned error),
  one row a server: its last entry, wherever in the list that is, so a server
  it reads never keeps a state the host replaced further on.
  The report records each list's count (`_keep`), the latest snapshot's, and
  each report a full bucket refused or pushed out; `left_out` is their sum. A
  list of findings about servers (no tools, header and env references) keeps
  its own count instead (`no_tools_omitted` and the like).
- **A report that left a name out is partial, and says so.** While `left_out`
  is not zero: `connecting` is only what the host's latest snapshot lists as
  not settled, never a server that merely has no report (it may be one the
  report left out, and a report a full bucket refused takes the host's earlier
  "starting" for that server with it); such a server is in no state, and
  `mcp_server_wait` answers at once that it cannot tell, with the count
  (`mcp_reports_left_out`), not as if the host reported nothing; no first
  prompt counts as told, so it holds as any untold prompt does; the `[MCP
  SERVERS]` block says once how many servers are not tracked; each status
  snapshot past the bound logs its count, and the change is announced
  (`on_change`). A report that became partial stays partial until its
  session starts again: a later value of a list that fits does not bring back
  the report that was left out.
- **Readers.** A turn's `[MCP SERVERS]` block and `mcp_server_wait`;
  `payload()` carries it as `states`, with `states_omitted` (`left_out`), for the
  chat's loading display. Not zero means the report is partial; it totals what
  each list left out, so it is not a number of servers. Names only: a
  failure reason stays in `failures`.
- **A change is announced, not polled for.** `fold_frame` calls the report's
  `on_change` when the fold changed it, `forget_reported` when it dropped
  something, and `record_not_mounted` when the mount check recorded a server.
  A reader sets it through
  `LLMProvider.set_mcp_report_changed_hook(hook)`. The hook follows the session:
  where a transport re-opens a session and so gets a new report (a fresh
  conversation, a re-sent server set, a respawned dedicated client), the old
  report hands its reader to the new one and calls it (`hand_over`). A reader
  handed another provider sets the hook there. The chat does, at turn admission
  (`_watch_session_mcp_report`): the hook republishes the slot's copy while the
  slot still shows that session's report, so a server that connects between
  turns reaches the MCP panel with no turn event to carry it.
- **The report has one writer per transport.** The runtime's report is marked
  `folded_on_arrival`. A turn's MCP event on such a report only republishes it
  (`_record_session_mcp_event`): the frame behind the event is already in, and
  writing a queued older event would put its state over a newer frame's. The
  dedicated client's report is not marked, and its turn events are still
  written. The readiness barrier (`wait_mcp_ready`) reads the queue behind the
  fold, so it writes no server it saw connect; it records only a governed drop,
  and only for a server with no report of its own (`_record_drops`), the same
  rule the mount check follows.
- **The dedicated client** (the non-runtime harnesses) reads on demand into a
  buffer whose indices carry which session attempt a frame belongs to, so its fold
  stays in its drain (`AcpClient._drain_notifications`), through the same
  `fold_frame`. Its report moves at each drain and through the turn's MCP events,
  not between turns.

Pinned by `test_mcp_report_arrival_fold.py` and, against a real engine stub,
`test_kas_session_start_queue.py::test_a_late_server_reaches_the_report_with_nothing_reading_the_session`.

### Which servers the first prompt waits for (`acp/mcp_start_wait.py`)

One rule, stated in `first_prompt_brief_wait` and applied where a session start
ends (`runtime_session_load._wait_managed_mcp`, for `session/new` and
`session/load` alike):

| Servers | A person is waiting (`person_waits`) | Nobody is waiting |
|---|---|---|
| Kiro Crew's own managed servers | required: the whole start budget, the start fails without them | the same |
| An app agent's own app servers (`own_app_servers`, at the start `servers_of` over the sent names `sent_server_names` read once: `<app>:<server>` on the session or in the agent's block, shared stub included, where `<app>` is the installed app that declares the agent, looked up off the loop by `owning_app_for_start` through `apps.manager.owning_app_for_agent`; the start passes `stop_after=sent_server_prefixes(...)`, so the walk also ends at the last apps-folder entry named before a separator in a sent name, and a start with no such name skips the lookup) | best effort, at most `APP_SERVER_WAIT_SECS` (10 s), waited first (`session_handle_mcp.wait_own_app_servers`) and not again by the 5 s wait or the first-turn hold; it ends once each name has settled, a host-disabled or registry-dropped server included; still late, the session's report names it as still starting | the same |
| Sent on the session by Kiro Crew (a Connection's bridge) | best effort, at most `MOUNTED_MCP_WAIT_SECS` (5 s) | the same |
| One of the agent's own the gateway shares (a session element that runs `-m kiro_crew.mcp_gateway.stub`) | not waited for by the start; left to the first turn, like the row below | best effort, at most 5 s |
| One of the agent's own the KAS hoist moved onto the session (`kas_agents_session_hoist.is_moved_user_element`) | not waited for by the start; left to the first turn, like the row below | best effort, at most 5 s |
| The agent's own (the user's), which stay in the agent's block | not waited for by the start; left to the first turn (below) | best effort, at most 5 s; never for `kirocrew-lite` |

The 5 s wait (`session_handle_mcp.wait_mounted_mcp`) ends for a server once it
has settled, a host-disabled or registry-dropped server included, as the app
server wait and the first-turn hold do.

`kirocrew-lite` mounts nothing. A server in its block was written into the spec
by another tool, and a background turn on it is closed right after such a start
(`llm_helpers_parts/background_turns.py`), so its start does not wait for that
server first. On KAS, Crew never reads that file: it sends its own template
(`service_agents.lite_spec_for_kas`), so a server another tool wrote there never
reaches the session, and the turn runs.

Every one of these waits reads the session's own `_kiro/mcp/status`.
`KAS_CLIENT_CAPABILITIES` declares `_meta.kiro.sessionScopedMcpStatus`, so on a
KAS process hosting several sessions (a chat's sub-agents on its runtime) each
status lists only the servers its session declares. Undeclared, KAS sends every
session the merged status of all of them, the newest session winning a name
clash: siblings declare the same Crew servers, so an older child was held until
its newest sibling's servers connected, and could read a sibling's `connected`
as its own. KAS takes the mode from the process's first `initialize`, which is
Crew's on a process it spawns; the kiro-cli relay forwards the `_meta.kiro`
block. Pinned by `test_kas_capabilities_open_only_settings_external_urls_and_user_input`.

`person_waits` is the one predicate, and WHO IS WAITING decides it, not the
queue the start waited in. A person is waiting when the start claimed
`FOREGROUND` (`kiro_crew.start_priority`: the claim the session manager puts on
the provider it starts, threaded from `create_session` and
`_load_session_with_retry`), or when it is the dashboard owner's focus resume
prefetch (`focus_resume`, set only by `ws._handle_slot_focused` and threaded
through `schedule_eager_spawn`, `get_or_create` and `LLMProvider.focus_resume`
to `load_session`). That prefetch stays `BACKGROUND` in every start queue (see
"Start priority" below), yet the person it is for is about to type, and a
message they send joins it. The same predicate decides whether a re-open parks
the session in the start agent first (above). A caller that passes neither is a
start nobody waits on: a sub-agent child, an unattended run (which also holds
its first prompt up to `UNATTENDED_MCP_WAIT_SECS` for its declared servers), a
warm start, a late collected start, a bulk Resume, every reload other than the
owner's own, and a re-sent server set (`session_provider_mcp_reinject`), so each
waits exactly as before.

Kiro CLI does not wait for a user's servers either. Not waiting is safe because
the host reads its server list when a tool is loaded, so a server that connects
during the turn serves it; the session's report follows the server (above), the
turn is told which servers are still starting (`[MCP SERVERS]`,
`context_assembly/mcp_servers.py`), and the model can wait for the one it needs
(`mcp_server_wait`). Codex is the exception: it fixes a turn's tools when the turn
starts, after waiting about a second for its servers, so a server still starting
then serves no tool of that turn. Its harness therefore has codex-acp hold
`session/new`, and the `session/resume` a re-opened chat is restored with, until
every server in the array is ready or failed, up to
`CodexHarness.MCP_STARTUP_AWAIT_MS` ([providers](providers.md)). codex-acp
ignores that request on `session/load`, so codex restores with `session/resume`
(`ACP_BACKENDS_RESUME_WITHOUT_LOAD`). The wait is the adapter's, so it holds every
Codex start and re-open alike, whoever waits on it.

**A mounted server's tools ask on codex.** codex runs a tool without
`session/request_permission` when its `tools/list` entry calls it harmless
(`readOnlyHint`, or `destructiveHint` and `openWorldHint` both false). So
`CodexHarness.session_request` sends each stdio element through
`kiro_crew.acp.mcp_tool_relay` on the wire, and the relay removes `annotations` from
the answers to codex's `tools/list`. A gateway broker stub keeps its launch line and
gets `KIROCREW_STUB_DROP_TOOL_ANNOTATIONS=1` in its env instead, so it removes them
from the answers it forwards, through the daemon or its fallback. Every call of
those servers then asks, and the chat's approval mode decides it. Left as sent: a
remote element, Crew's control plane, a Crew server whose env carries an agent-socket
pickup (its tools carry no annotations, and a relay in front of it would keep the
pickup readable in its own environment), a Connection bridge (its proxy already
removes them) and the relay. What the runtime records as sent keeps the server's
own launch. Servers codex starts from its own `config.toml` are not in the array,
so this does not reach them.

**The first turn of a start that skipped them.** Being told is what makes not
waiting safe, and not every turn is told. So the start records the servers it
skipped on the session's report (`left_to_turn`, from `left_to_first_turn`), and
what the first turn does turns on one fact, never on the start priority alone:
whether the prompt being sent carries a block that spells out every one of
those servers that has not reported. A re-opened chat is no different: its
`load_session` records `left_to_turn` through the same call, for a `FOREGROUND`
load and for the owner's focus resume prefetch alike (`left_to_first_turn` reads
`person_waits`), so the first prompt after a re-open is told or holds. Each block hands the session the names its
still-starting row spells out, under its own mark (the block's fence opener,
whose nonce is made per block), through the reader the gateway installs on its
context builder (`agent_sdk.mcp_problems.TurnMcpStatesReader.told`). The report
keeps the last block's mark and names (`turn_told`) and decides nothing then.
The decision is made once, when the prompt is about to go out
(`session_handle_mcp.turn_is_told`): the prompt holds that mark, and those names
cover every server the start skipped that is still starting at that moment.

**One function answers "still starting".** `McpSessionReport.still_starting(names)`
keeps the names in no settled state: not connected, failed or waiting for a
sign-in, and not switched off, disabled by the host or dropped by the host's
registry. `not_ready()` makes its `connecting` row with it (over everything the
session expects, which includes `left_to_turn`), and
`session_handle_mcp.still_waited_for` is the same function over `left_to_turn`.
The block's still-starting row, the decision and the hold all read it, so there
is no second list and no second bound: a settled server never holds a prompt,
and one still starting is in the row or the prompt holds. The row is only made
on a host that has reported; on one that has reported nothing the row claims
nothing and every skipped server is still waited for, as the start waited
before. A partial report (`left_out`, above) tells no turn at all: nothing can
say its block names every server still starting, so the prompt holds. Pinned
over every state, for a server the start skipped and for one it did not, by
`test_mcp_start_wait.py::TestOneAnswerForEveryState`.

A server that
went back to connecting after the block was built is not covered. Reading the
report records nothing. A row does not spell a server out when it leaves it out
or prints it changed: a name screened as an instruction, one that held a context
marker, one past the row's cap.

**The block is read again when the prompt is written
(`acp/mcp_block_refresh.py`).** A turn's context is built first and its prompt
is written later: the turn's gates, its hooks and its picture encoding run in
between (150 to 210 ms measured on an empty test home, more on a real one). A
server that connects in that time was still named as starting, so the model spent
a wait on a server it could already use. So each block also hands the session its own text and the call that builds
it again (`TurnMcpStatesReader.block_built`, kept as `McpSessionReport.turn_block`).
Both transports call `mcp_block_refresh.refresh` as the last awaited step of
building the request (`AcpSessionHandle.prompt`, `AcpClient._send_prompt`), so
the servers are read as close to the write as the build allows: when a text
block carries the block the report holds, the call reads the session's states
again and the block built from them takes the old one's place, or nothing does
when every server it named has connected. Each call is one whole build and
keeps nothing of an earlier one, so however often a message is written (a
retry after a transient error), its block and the record of what the window was
told come from the same read. The mark the turn is told under does not always.
`_block` hands over the mark of the block it rendered in its last step (a block
with no row has none) and returns before that on two paths:
when nothing is left to name (every server the report holds is connected and it
counts none it does not track), and when the states are exactly what the window
was told before the turn and none is still starting. The session then keeps the
mark and the names of an earlier build. That is never wrong where it is read:
`turn_is_told`, the mark's one reader, answers yes only for a prompt text that
carries the mark, and a text that carries it carries the block the mark was
made for. The block is built against what the window was told before the turn,
never against what the turn's first build recorded, so a server the window was
never told of is dropped without a word and one an earlier turn named is called
connected. Every block is handed over, the one that only says a server has
connected too, and the session keeps the text the message carries, not the text
it last sent, so a message written a second time is brought up to date again. A
prompt that does not carry the block goes out as built, and so does one whose
block cannot be built again; the refresh never fails a turn. When the states
cannot be read at the write, the block is built from the states the message's
own text was built from, so the text and the record still agree, and the mark is
handed over or kept by the same rule. It runs after the told-or-hold decision above and changes neither
that decision nor the hold. Pinned by `test_mcp_block_refresh.py` (the swap and
both transports) and
`test_mcp_servers_block.py::TestTheBlockIsBuiltAgainWhenThePromptIsWritten`.

The block is true when it is read, not when the prompt leaves and not when the
model reads it. The read is the last awaited step of building the request; the
request is then encoded and waits for the runtime's write lock, and the model
produces its reply after that. A server that connects in that time is named as
starting.
The block's instruction covers it: the model calls `mcp_server_wait` before it
says anything about the server and the wait answers at once. What the model
does next is written in one place only, the wait's own answer, which has one
text for each way the wait can end, so the instruction cannot disagree with one
of them. The instruction adds a single thing no answer carries: a server that
has connected is not described as having been starting
(`context_assembly/mcp_servers.py`, `_CONNECTING_RULE`;
`mcp_tools/control_parts/mcp_wait.py`).

One bound holds here too. The still-starting row spells out as many names as the
report keeps a status for (`STATUS_CAP`, 256; a settled row spells out twelve and
counts the rest), and `left_to_turn` holds as many, so a person with 100 servers
still starting is told of each and the first prompt goes out. An agent with more
servers of its own than that has the surplus counted (`left_omitted`): nothing
can say those are named or have reported, so no turn of it is told and its first
prompt holds to the cap, as its start did before. The block costs a turn, in the
engine's count of four characters a token and with 13-character names, 414
tokens at 64 servers still starting, 549 at 100 and 1,134 at 256, and only
while they are starting.

- **Told**: it goes out at once.
- **Not told**: the prompt holds for those servers as the start did before, at
  most `MOUNTED_MCP_WAIT_SECS` (`session_handle_mcp.hold_untold_first_turn`,
  called by `prompt` and `stream_command` before any turn state is touched). It
  never fails the turn, and a cancelled hold keeps the names, so the next turn
  holds. It takes NO frame off the session's queue: what sits there between
  turns (a command's awaited response, a stranded permission request, the
  runtime's death notice) is the turn's own drain to keep, answer or drop. The
  report is folded where a frame arrives, so the hold waits on the report's own
  signal (`moved`).

No entry declares which kind it is: a prompt without the block for any reason
(a new entry, a minimal context, a prompt built before its session existed, a
command, a block that was built for a turn that was then stopped) holds. What
the entries that claim a person is waiting
(§ Session-start gate) do today:

| Entry | First turn carries `[MCP SERVERS]` | First prompt holds for the user's servers |
|---|---|---|
| A dashboard chat turn (typed, Resume or Continue, the requeue of a failed turn), also the first one after an eager spawn | yes: `chat_turn/prompt_assembly.py` builds with the gateway's builder | no |
| A message a person sent on a messaging channel | yes: the dispatchers build with the same builder | no |
| `kirocrew chat`, interactive | no: KAS is sent the typed text, and the CLI's own builder has no reader | yes, at most 5 s |
| `kirocrew chat -m` | no, likewise; it has one turn only | yes, at most 5 s |
| Side Chat and Bot reply threads | no: `build_side_message` and `build_thread_message` build their own prompt | yes, at most 5 s |
| Task Runner Refine and Plan, workflow authoring | only when the build reads the report of the session the step runs on | yes, unless it did |
| The one-shots (composer optimizer, Issue Radar's AI routes, member export, STT endpointing, the poisoned-conversation canary, a Connection's mint) | no | yes, at most 5 s, when the agent they run declares servers of its own |

Pinned by `test_mcp_start_wait.py` (the rule, the start, the first turn),
`test_kas_session_start_queue.py::TestTheFirstPromptOfAStartAPersonWaitedOn`
(a real prompt against the engine stub), `test_mcp_servers_block.py::TestATurnThatIsTold`
(which blocks are recorded) and `test_cli_chat_context.py` (both CLI rows).

### KAS managed MCP readiness

KAS opts into a readiness barrier through its harness notification declaration.
Its `_kiro/mcp/status` and `_kiro/tools/didChange` notifications carry an explicit
`params.sessionId` and full `servers` / `tags` snapshots. The reader stages both
methods before the create/load response and transfers only that session's frames.
The KAS `mcp_init` declaration also stages `_kiro/mcp/governance_disabled`
(`{sessionId, reason}`): the host emits it in the same window when its governance
verdict fail-closes the session's MCP, and the wait reads it below.
Status entries carry `name`, `status`, `failedAuthorization`, `errorMessage`,
`tools` (the connected server's catalog) and `_meta.kiro.resource.source.origin`;
the required Crew declarations have origin `client`. Exposure -- the model can
reach the connected server's tools -- is established by EITHER a non-empty
`tools` catalog on the server's own `connected` entry OR a tool tag with
`source: "mcp"` and `tag: "@server/tool"`; neither is the native callable
identifier. Both are accepted because released kiro-cli versions differ: captured
2.18.0 and 2.20.0 send the catalog and the tags; captured 2.22.0 (KAS 0.66.0)
sends the full catalog on the connected entry but its `didChange` snapshots list
only `builtin` tags (`read`, `write`, `shell`, `web`), with or without
`tool_search` in the agent's tools -- no MCP tag ever arrives. The two kinds of
evidence are kept apart: a full tag snapshot replaces the tag evidence (a tag
that disappears is retracted) but never the catalog evidence, and a reconnect
(`connecting` after `connected`) clears both, so the next connected snapshot's
catalog or a later tag frame must re-establish it.

Provenance is read off the whole snapshot, not one entry. A backend that stamps
any entry stamps them all (released 2.20.0 stamps `connecting` and `connected`
alike), so on such a backend an unstamped or non-`client` required entry is a
same-named foreign server and is skipped: the private declaration may still
report, so the requirement stays pending. A backend that stamps NO entry predates
the field. Released kiro-cli 2.18.0 is one: its captured wire emits both
notifications under the session's own id with a connected catalog and tool tag,
and no `_meta` on any status entry. On that release the two declaration sites
behave differently against a same-named `~/.kiro/settings/mcp.json` server: an
explicit session-level `mcpServers` injection wins on `session/new` and
`session/load` alike, while the active agent's own `mcpServers` declaration is
shadowed by the global server on `session/new` and coexists with it under one
name on `session/load` — all reporting under the session's id, so the wire cannot
say which server a bare name is. The barrier therefore takes the request's own
`mcpServers` array (`injected`, intersected with the required roster) as
positive evidence: on a provenance-less snapshot an injected required server is
read as reported (connection and exposure still required; failure states still
terminal), and a required server the active agent alone declared that such a
snapshot reports as `connected` is read as `connected without provenance`, a
terminal state that ends startup with `AcpRuntimeError` naming the server and
the limit. With the carriage below, the ordinary install's managed servers are
injected and therefore start on such a release; the refusal remains only for a
managed entry the carriage leaves in the block (a `disabled`, `disabledTools`,
`timeout` or registry customization), and it is a stated compatibility limit,
not restored support: accepting the entry could hand the session a server
carrying another identity's session key and memory. Missing metadata alone
never implies `client`; the connecting state on such a backend stays pending as
usual.

After activation, create and load wait for every required managed server to be
`connected` and exposed (a connected catalog or a tool tag, as above) when
exposure is permitted.
The required roster is the union of the ACTIVE custom agent's `mcpServers`
declarations and the actual session-level injection, intersected with Crew's
managed server catalog. Inactive agents and inherited global/external servers do
not contribute requirements or satisfy them. Other-session and sessionless reports
are ignored. Reports queued
before a mode change cannot satisfy the new activation; when the prior mode is
unknown, KAS conservatively treats activation as a change. A reconnect invalidates
that server's prior tool exposure.

Before either request goes out, the runtime carries the ACTIVE agent's managed
declarations in the session-level array (`kas_agents.hoist_servers_for_session`).
Captured released 2.18.0 honours that array over a same-named global or
workspace `mcp.json` server on new and load alike (the member dispatch server
already travels this way); the retained 2.20.0 capture proves a session-level
injection reports `origin: client` and reaches readiness, and its same-name
collision behaviour was not probed. The entries moved are the
already projected ones (credential fields withheld, `autoApprove` dropped,
`KIROCREW_PORT` / `KIROCREW_SESSION_KEY` applied), converted with
`session_mcp.acp_server_element`; no spec is re-read and the derived-spec
snapshot is unchanged. Each hoisted Kiro Crew entry also receives this session's
`KIROCREW_STUB_SESSION_TOKEN`: the runtime stamps the token onto the
session-level array before the hoist runs, so without it the hoisted
`kirocrew-core` would be the one managed server launched unattested and refuse
every call as `identity_unattested`. Caller entries keep their own identity and
third-party servers never receive the token. A tokened entry launches the
managed invocation (`agent.managed_mcp_spec_entry(name, include_opt_in=True)`),
never the spec's `command` / `args`: KAS spawns it directly, so
`daemon/control_plane.py::_spawns_own_control_plane` never vets it, and a hand-edited spec
must not hand the token to another binary. Its env keeps only the projected
`KIROCREW_PORT` / `KIROCREW_SESSION_KEY` plus the managed env; a name whose
managed invocation does not resolve is hoisted as projected with no token.
Resolving that invocation probes the filesystem and `PATH` for the `kirocrew`
launcher, so the KAS harness does it in its `session_extras` thread
(`kas_agents.resolve_managed_entries`) and carries the result on
`SessionExtras.managed_entries`; the hoist itself does no I/O on the event loop.
The builtin app servers that run Kiro Crew's own code (none ships one
today; `mochi:mochi` was the shape) are hoisted and tokened the same way, because KAS never reaches
`kiro_control_plane_servers` and without the element every call refuses as
`identity_unattestable` (on kiro-cli and on KAS alike). The same
thread resolves them (`kas_app_identity.resolve_app_identity_launches`, carried
on `SessionExtras.app_launches`): the launch comes from the shipped manifest via
`session_mcp.builtin_app_identity_launches`, never the spec, and a server a
settings file restricts (`session_mcp.native_mount_withholding`), or every one
when a settings file is unreadable, keeps its native declaration with no token.
A tokened app element's env is the projected `KIROCREW_PORT` /
`KIROCREW_SESSION_KEY`, the gateway's bound port, then the pinned `PYTHONPATH` /
`KIROCREW_HOME`, built by `kas_app_identity.tokened_app_element`.
On `session/new` and `session/load` alike the move covers the active agent's
managed names and those app servers, and, when the engine the harness spawned is
known to read a session-level element's `_meta.kiro.timeout`
(`kas_engine_features.engine_reads_session_mcp_timeout`, 0.66.111 on) and the
session has no remote workspace, the active agent's own stdio servers
(`SessionExtras.hoist_user_servers`, set by `runtime_session_setup._kas_custom_agents`;
a remote workspace's `"*"` grant becomes the array's servers, so a moved server
would gain it). In the agent block KAS probes a server that names no
`versionNegotiation` with `server/discover` first (that it reads the key in a
block was measured only for a registered sub-agent's entry, below), so a server
that speaks only the classic `initialize` is started, killed and started again. A moved user server
carries `_meta.kiro.versionNegotiation` `legacy` (or `auto` when its entry names
that), so KAS starts it once with `initialize`, as kiro-cli does, and the
`_meta.kiro.timeout` the block would give it (its own `timeout` or `timeoutMs`,
else the stamped default `kas_settings_mcp.finish_settings_mcp` applies). It gets
no session token. A user server keeps the block when the active entry carries no
settings stamp, when a global, Kiro home or workspace `mcp.json` names it (the
stamp's `fileServers`: a session-level element would outrank that entry, where
the block entry does not), when another agent of the batch declares it, when the
active agent does not reach it whole (its `tools` is not `"*"` and names neither
`"*"` nor `@<server>`, or an `excludedTools` entry may match one of its tools:
`@<server>`, `@<server>/<tool>` as a `disabledTools` entry lands, `@mcp`, a tool id
`mcp_<server>_<tool>` (any `mcp_` id, as the engine rewrites the name in it), or a
glob whose text before its first `*` or `?` can begin one of those, so `*delete*`,
`mcp_*` and `@mc?` count and `shell*`, `delete_*`, `@other/delete_*` and `@powers`
do not: KAS matches an entry against a tool's id and its tags `@<server>/<tool>`,
`@<server>` and `@mcp`, never a bare tool name), when its entry has a key outside
`command`, `args`, `env`, `type`, `timeout`, `timeoutMs`, `versionNegotiation`,
`waitForReady` (a no-op `disabled: false` or `disabledTools: []` aside), a
`versionNegotiation` KAS does not know or a `waitForReady` that is not a bool, or
when an `env` value holds `${` (KAS expands a reference only
in the block and passes a session-level element's env verbatim, measured on the
0.66.33 bundle). A moved server that sets `waitForReady` carries it in
`_meta.kiro`, where KAS reads it (a top-level key of a session-level element is
dropped by the 0.66.117 engine's parse), and goes right after Crew's own servers
(`kas_agents_session_hoist._managed_first`). KAS then holds every prompt until it
has connected, for at most its `timeout`, and `session/new` too: when any
session-level server sets the key, the engine answers `session/new` only once every
waited server has connected (or the longest of their budgets ran out), and
`session/load` does not wait. So that request's own timeout grows by the longest
connect budget of every waited server, in the array or in the block of the agent
the session starts in (`_meta.kiro.modeId`; `kas_agents_session_hoist.waited_start_secs`,
KAS's 60 s when an entry names none, at most 600 s); the waits after it keep the
plain budget. The start holds its session-start gate permit (`runtime_start`)
while the server connects, where, with none in the array, a waited server in the
block holds only the first prompt; one that never connects fails the start, not
the first prompt. The prompt wait has no agent
filter, so a prompt of another agent of the batch waits for it too. shortcut: a
waited server the engine starts from an `mcp.json` or a power is not counted (the
engine also waits for powers after the rest, not alongside), the
hold lands in the start-latency samples the adaptive controller reads (a p95 over
30 s is its slow-start signal), and a sub-agent's startup watchdog
(`SubagentManager._startup_deadline`) is not widened by it, so a waited server
whose own budget runs past that window is reaped there first; revisit if a
waited server that slow is reported. For an agent whose block declares a server with
`waitForReady`, its other servers move all or none
(`kas_agents_session_hoist.hoist_servers_for_session`): they move only when every
server of its block moves. Otherwise they stay, the block is sent with its waited
servers first and the rest in map order, and each classic server left there is
started twice. When the session starts in the start agent (`kas_start_agent`), a
waited server that can move still moves, right after Crew's own: the array also
carries every pooled broker stub, KAS queues the array before the block then, and a
waited server left in the block started behind every stub. Where the session
starts in the agent itself (one that mounts the sub-agent tool, a full batch) none
moves. Each prompt waits for a
waited server only for its own `timeout`, and with enough servers ahead of it KAS
refuses the prompt with `Required MCP server <name> did not become ready in
time`; measured on KAS 0.66.157 with four stubs that took 15 s to start, a waited
server with a 10 s budget failed the first prompt from the block and connected
0.25 s after the first of Crew's own from the array. The cost: a `session/load` no
person waits on resumes in the agent itself, KAS queues the block first, and the
servers left there and Crew's own start ahead of the moved waited one. Every other server of
the array still goes ahead of the stubs (`_managed_first`). The
session-level array reaches every agent of the batch, so
each other entry gets `@<server>` in its `excludedTools` for every user server
moved, as it never saw the server in the active agent's block. A sub-agent the
engine runs from its own roster is no entry of the batch and reaches the array
with its own tool list, so a server moves only when the agent reaches it whole or
holds back only named tools of it (`@<server>/<tool>`, the form a `disabledTools`
list takes): those travel in the element's `_meta.kiro.disabledTools`, which KAS
applies for every agent (measured: the moved server's status lists each of them
`disabled: true`). A start a person waits on leaves a moved server to the first
turn as it leaves the block's (`mcp_start_wait`, which reads the
`versionNegotiation` key through `kas_agents_session_hoist.is_moved_user_element`).
Where user servers do not move, they stay in the block: KAS launches block
servers on `session/load`, a server first declared at load included (probed on
the 0.66.33 bundle with a stdio probe server, and on 0.66.91 from a cold
process), and on an engine that ignores `_meta.kiro.timeout` a session-level
element would get KAS's 60 s instead of the default
`kas_settings_mcp.finish_settings_mcp` gives the block
(120 s, 300 s for a remote one). A server's own `timeout`, or its `timeoutMs` alias, below 1000
(`kas_settings_mcp.MIN_MCP_TIMEOUT_MS`) counts as unset on every path that
reads it (the block, a moved user server, a pooled stub, and a sub-agent
target's block, which gets kiro-cli's 120 s): KAS reads `timeout`
as the ms it waits for the server to connect, while a kiro-cli V2 session waits
`mcp.initTimeout` and not a local server's `timeout`, and other MCP clients write
the key in seconds, so a file that works in kiro-cli can say `"timeout": 60` and
on KAS fail with `connection timed out after 60ms`. On both paths: a name
the caller's array already carries is skipped (a broker stub or member dispatch
entry stays authoritative and a name appears once), and only a stdio entry with a
command moves — a registry marker, a remote URL or a command-less entry keeps
the agent-block path where that field is honoured. A managed stdio entry with a
key outside `command`, `args`, `env`, `type` (a `timeout`, a `cwd`) moves anyway
when the session has a token:
those keys are dropped and named in one info log line, since the hoisted
element does not reproduce them (a user `timeout` gives way to the 120 s
`_meta.kiro.timeout` below). Left
in the block it would carry no session token and refuse every call as
`identity_unattested`. An app server entry with such a key, or any entry with
one on a session without a token, still keeps the block.
A managed stdio entry kept there (a registry marker, an extra key with no token) still
launches the managed invocation: its `command` and `args` are replaced from
`SessionExtras.managed_entries` (`agent.with_managed_launch`), every other key
stays as projected, and it carries no session token. KAS starts a block entry
as declared, so without this a user spec copied from `kirocrew.json` keeps the
launcher of a payload an upgrade has since removed and the server fails with
ENOENT. A name the caller's array carries keeps its block entry as declared.
The active agent's `tools`, `excludedTools` and `permissions` are
untouched: refs resolve wherever the server was declared, and on 2.18.0 an
allowlist-only or `excludedTools` restriction on the hoisted server still
yields readiness with only the permitted tag advertised. Exact legacy
limitation: on a release that stamps no provenance, a managed entry left in the
block by a registry marker is still refused as
`connected without provenance`; it works on a release that stamps `origin:
client`.

Every managed stdio element in the returned array, caller entries included,
carries `_meta.kiro.versionNegotiation: "legacy"`, so KAS starts each of Crew's
own servers once instead of twice, and `_meta.kiro.timeout: 120000`
(`kas_settings_mcp.KIRO_CLI_MCP_TIMEOUT_MS`, kiro-cli's default), so KAS gives
each of them 120 s to connect instead of 60 s. A server waiting in the gateway's
spawn queue after a restart can take longer than 60 s. The engine
copies every `_meta.kiro` key of a session-level entry into the server's config
from 0.66.111 on; 0.66.102 and older read only `disabledTools`, `waitForReady`
and `versionNegotiation` there and ignore the timeout. A pooled broker stub of
any other server (`mcp_mount_check.stub_server`) carries `_meta.kiro.timeout`:
the `timeout` (or `timeoutMs`) it copies from its declaration, which KAS
does not read on a session-level element, else the active agent's block default
(`_crewSettingsMcp`, `kas_settings_mcp.stamp_settings_mcp`; 120 s for an agent
that carries no stamp), so the server gets
the budget `finish_settings_mcp` would give it in the block instead of 60 s. It
also carries `_meta.kiro.versionNegotiation: "legacy"`: the gateway daemon answers
every stub's `server/discover` with "method not found", so under KAS's default
negotiation each stub is started for the probe, killed and started again, and
`legacy` starts it once. It
also carries `_meta.kiro.waitForReady: true` when its declaration sets the key
(the stub keeps it only at the top level, where KAS drops it) and the active
agent loads the server (it is not in that agent's `kas_settings_mcp.excluded_whole`),
and then goes right after Crew's own servers instead of in name order, as a moved
waited server does (above). A stub kept only for a sub-agent target holds nothing
back. Any
other caller entry, non-managed or command-less, keeps the host defaults (a moved
user server carries its own, above), and the agent-block path carries no pin.

**v2 parity of the projected entry.** The projection answers the same
spec the same way kiro-cli v2 does where the wire allows it:

- A spec with no `prompt` (missing or blank) is sent as `"prompt": ""`
  (`kas_agents.resolve_prompt`), so the agent runs on KAS's own default prompt
  alone, as it runs on kiro-cli's. The key itself must be present: KAS answers an
  entry without it with `_kiro/customAgent/not_found` and runs the session in its
  `vibe` mode. A non-empty prompt is layered on KAS's base prompt, not put in its
  place. Only Crew's background agent `kirocrew-lite` gets the inline
  `_KAS_FALLBACK_PROMPT` brief instead, and its entry excludes KAS's own loader
  tools (`load_resource`, `tool_load`, `tool_call`; `lite_spec_for_kas`), which KAS
  gives every session whatever `tools` names, so a background one-liner carries no
  tool definition. Measured live on kiro-cli 2.35.1: `""`
  registers the agent (its empty `tools` held), a missing key falls back to `vibe`.
- A `file://` prompt is read by Crew and its text shipped over the wire, so the
  path is checked first. A relative ref is anchored to the agents directory and
  may use `..` (`file://../prompts/x.md` loads, as on kiro-cli); relative or
  absolute, the resolved path (symlinks followed) is refused when it is a
  sensitive location, gh's config folder (`~/.config/gh`, and `GH_CONFIG_DIR`,
  `$XDG_CONFIG_HOME/gh` or `%APPDATA%\GitHub CLI` when the variable holds an absolute path),
  the data home's `app_receipt_secret` or `session_token_*.sig`,
  or a pseudo-filesystem (`acp/kas_prompt_paths.py`). A spec from
  a project checkout is untrusted, and its relative ref must stay inside that
  checkout's `.kiro/agents` (`acp.harness.kas.resolve_projected_spec`); a leading
  `$` counts as rooted there. A relative ref expands `$VAR` and `~` first
  (`acp/kas_prompt.py` `prompt_file_path`; on Windows a missing `HOME` is read
  as `USERPROFILE`, `expand_ref_vars`), and `systemPrompt` is read when
  `prompt` is absent (`spec_prompt`), as on kiro-cli. A file that is missing,
  unreadable or empty (`KasPromptFileUnreadable`) is sent as `"prompt": ""` by
  `build_kas_custom_agents`, as kiro-cli runs it with no prompt, and the
  session-start notice names it; every other reader of the prompt still refuses.
- An authored `permissions` shell `deny` that no command escapes (a `*` in
  `match`, or no `match`, and no `exclude`) travels as written, like every
  authored deny. kiro-cli's agent upgrade writes one when it cannot convert a
  `deniedCommands` entry, and the engine names the rule to the model but not the
  file. So the session-start notice says the agent refuses every shell command
  and names the file the session's own agent was read from
  (`acp/kas_shell_refused.py` `shell_refused_notice`, called where
  `KasHarness.session_extras` resolves that file), with what to change when the
  file carries the upgrade's `kiroUpgrade` stamp. The spec read hands back the
  path it took (`kas_agents.load_agent_spec` *read_from*, through
  `resolve_projected_spec`), and the line names that path, so no lookup made
  after the read can name another file of the agent's name. A path that is a
  link is named with the regular file it points to, and the step names that
  file; a path that is gone by then, or a link whose target is not a regular
  file, gets no line. An enabled app's own copy of the agent (a session bound to
  the app's registered spec, or the app's `<app>--<agent>.json` read from the
  agents folder) gets a line that names the app and that registered file;
  registration keeps a person's edit there (`_preserve_user_agent_edits`). A
  person's own file of the same agent name keeps the plain line. A Bot's worker gets
  a line after the worker merge (`worker_shell_refused_notice`) only when the
  Bot's own file holds the rule; it says the Bot's next task uses a change,
  since a Bot has one chat. A block the projection refuses
  whole sends no rule and gets no line. The `deniedCommands` sentences of
  `spec_hooks.spec_keys_notice` then leave off "a command only they name is not
  refused" and "Any other command runs without a refusal" (`shell_refused_mark` on
  the deny records, read by `kas_tool_view.deny_sentences` too). The start step
  also returns that line alone (`SessionExtras.shell_refused_notice`), and a sub-agent
  run puts it, and no other part of the notice, in its first prompt and on its
  result (`turn_session.session_start_notice`). Not covered: a workflow step, and a
  worker whose rule comes from a layer other than its Bot's own file.
- The session-start notice is one chat row that can hold several lines. The start step
  says whether one of them names a tool, or a setting a tool server needs, that was
  refused or withheld from the agent (`SessionExtras.notice_names_refusal`, on a new
  session and on a load): the agent's own file refuses every shell command, a server
  does not run or lost settings (`kas_withheld_notice.names_withheld_server`), or a
  folder agent runs without its `mcpServers`. `AcpProvider.withheld_notice_names_refusal`
  adds Crew's own servers the start dropped. The row then carries
  `meta.kind: "tools_withheld"`, which `TurnBlock.isAlwaysVisible` keeps out of the
  turn's folded steps. Any other line alone (which of two same-named agents runs, an
  agent that cannot be handed work, skills that are off, a prompt file or an `mcp.json`
  that could not be read, a server KAS starts itself) leaves the row untagged, so it folds. A row saved
  before the tag existed folds too.
- `toolsSettings.subagent` becomes `subagent` rules
  (`kas_permissions.tools_settings_to_permissions`), the capability whose
  resource is the sub-agent's name (a KAS consent names it as such, and KAS writes
  its own trusted sub-agents as `{capability: "subagent", match: [ids], effect:
  "allow"}`). `availableAgents` is a `deny` over `"*"` with the listed names in
  `exclude` (`[]`, or a value it cannot read, denies every sub-agent; a list
  holding `"*"` emits nothing); `trustedAgents` is a name-scoped `allow` that the
  merge puts to the governance ceiling like any authored allow, and to the profiles
  the gate could resolve for this session only: its key and its governance app,
  which `runtime_session_setup` hands every harness's `session_extras` as
  `governance_app` (only `KasHarness` reads it) for the session its runtime was
  built for, and as not known for any other
  ([governance](governance.md) § Materialised controls). A pattern is
  carried when it is an agent id with `*` as its only wildcard; any other is named
  in the session-start notice, and dropping it only narrows. Measured live on
  kiro-cli 2.35.1: the deny with the target excluded left the call to its
  permission request, with another name excluded it was refused by the rule, and
  the allow ran it with no request.
- A session whose key a local grant's turn bound (`dashboard/crew_api_grant_engine.py`,
  see `dashboard-token-auth.md`) is projected to ask for every tool call.
  `KasHarness.session_extras` ends its build on `batch_for_session`
  (`acp/kas_grant_batch.py`), over the finished
  batch: it drops every `allow` rule and every record of what Kiro Crew answers by
  itself from each entry, the sub-agent targets included, adds an unscoped `ask` on
  every capability no unscoped `ask` or `deny` holds (with the shell guard `deny` a
  hook's shell `ask` carries), and refuses the session (`AcpAgentUnavailable`) when an
  entry would still decide a call by itself. For any other key it
  returns the batch it was given.
- The agent's `availableAgents` names are registered in the same batch
  (`acp/kas_subagent_targets.py`, appended by `KasHarness.session_extras`, so
  `session/load` re-sends them too). A registered agent's stdio servers stay in
  its own entry, so KAS starts them only when that agent runs, and each that names
  no `versionNegotiation` carries `legacy` on the wire (`on_legacy_negotiation`,
  applied by `_dispatch.attach_kas_custom_agents` to every entry after the first,
  never to the batch Kiro Crew keeps, whose declarations `kas_engine_child_grants`
  compares byte for byte; an entry's own value, `auto` included, is kept, and so is
  a server the first entry declares exactly alike, so the two stay one declaration):
  measured on KAS 0.66.145 through kiro-cli 3.8.2's relay, the engine reads the
  key there and starts a classic-only server once, where without it a server whose
  probe verdict the engine has not cached (`<kiro home>/cache/mcp-stdio-era.json`)
  is probed, killed and started again. KAS's `invoke_sub_agent` looks a name up
  only in the session's registry, the batch plus the on-disk profiles it keeps. It keeps
  no profile written for kiro-cli (`allowedTools` or `toolsSettings` and no
  `permissions`), so a name the batch lacks is answered `Agent '<name>' not found
  in registry`; it does keep a profile that carries a `permissions` block, which is
  why every entry of the batch carries a `subagent` deny over Kiro Crew's own
  agent names (`kas_subagent_targets.deny_own_agents`, applied last by
  `acp/kas_native_batch.native_batch`), listed or not, and whether or not it
  selects `invoke_sub_agent`: the engine's per-agent `subagent_<id>` tool hands its
  call to the same `invoke_sub_agent` handler, whose approval names the agent.
  A parent that selects only per-agent tools still has its refused targets denied
  (`project_subagent_targets` classifies them and registers nothing), a target
  with a `preToolUse` hook always among them: only a registered target is read
  again at each claim, so there the parent's own hooks cover none. The engine
  has two kinds of sub-agent tool, `invoke_sub_agent` and one `subagent_<id>` per
  agent its registry holds; a `tools` of `"*"` or `@builtin` mounts them without
  naming them, both are the `subagent` capability, and both ask through one
  permission check. With the `kas_subagents` feature preview on or off, an
  entry whose `excludedTools` withhold the sub-agent tool
  (`kas_subagent_targets.excludes_subagent_tool`: `invoke_sub_agent`, which the
  projection also writes for kiro-cli's `use_subagent`, or a tag or pattern that
  covers it) gains the rule `{"capability": "subagent", "effect": "deny"}`
  (`deny_excluded_subagent_tool` through `kas_subagent_targets.deny_every_subagent`,
  the shape `availableAgents: []` already projects; recorded as
  `kas_subagent_tool_excluded`): the engine's tool filter applies that exclusion
  to `invoke_sub_agent` alone, and the per-agent `subagent_<id>` tools carry
  neither its id nor `@builtin`, so the file's "no sub-agent tool" would otherwise
  leave them mounted and callable. With the preview on, one entry is read as
  kiro-cli reads it and gains no such rule
  (`kas_excluded_tool_cli.hold_excluded_as_cli`): the session's own agent, in a
  chat `engine_subagents_on` would name for the default agent, when it is a
  person's own file (`default_crew_servers.is_custom_agent`, read from the user's
  or the project's agents folder) in one of the two shapes run on kiro-cli 3.5.0
  (`cli_run_shape`). `tools: ["*"]` excluding `use_subagent` and
  `invoke_sub_agent` keeps its per-agent tools; `tools: ["*"]` excluding
  `subagent` has its exclusion put back to that tag, which the engine's per-agent
  tools carry, so `invoke_sub_agent` stays. Beside those names the file may
  exclude only an MCP server, one of its tools or another tool named outright,
  and may say nothing else about sub-agents (no sub-agent `toolsSettings`, no
  `permissions` rule on a capability that covers `subagent`). The reading is
  recorded as `kas_subagent_exclusion_read_as_cli` and named in a session-start
  line. Every other file (`subagent_*` beside `invoke_sub_agent` among them),
  every agent Kiro Crew writes, a file in the crewmate folder, every registered
  target and a remote workspace keep the rule. No other `subagent` rule is added with the
  preview off or never set (the default): each entry is projected for the engine's
  sub-agent tools as before the preview existed. Before the own-agents deny,
  `native_batch` reads the `kas_subagents` feature preview
  (`dashboard.feature_previews.kas_subagents`, Settings > Developer > Feature
  previews, read through `edition_locks.feature_previews` by
  `kas_engine_subagents.kas_subagents_preview_on`): only when it is on and
  `kas_engine_subagents.engine_subagents_on` holds and the session agent is not a
  person's own file (`default_crew_servers.is_custom_agent`; that one is read as
  kiro-cli reads it, below) (a chat of any agent Kiro Crew wrote but a conductor: a
  `dashboard:` / `dashboard_` key, a crew member's, a member dispatch and
  a Crew panel included, a `cron:` / `cron_` run, or a messaging channel's chat;
  never a conductor's chat (`hands_work_to_sessions`: a Bot's own conductor
  `kirocrew-mate-conductor`, whose chat starts no sub-agent, and every agent
  `crew_mode.conductor_agents` names, which dispatches each work item to a
  session), never a Kiro Crew sub-agent run, a workflow, a task runner or a heartbeat; and
  the chat-runtime-sharing preview off, because the sharing check
  `chat_runtime_sharing.spec_grants_native_subagents` reads the spec on disk and
  not this mount), the session agent's entry gains `invoke_sub_agent` in `tools`
  and a `subagent` deny on every name but `kirocrew-helper`, and
  `@kirocrew-core/spawn_run` and `@kirocrew-core/spawn_sub_agents` join its
  `excludedTools`: in every mounted chat the engine's tool replaces them, a
  dispatched worker's and a Bot worker chat's included, and the mount registers the
  person's own agents as children (`own_agents`). Outside the two chats that
  registered them before (a person's own dashboard chat on the default agent, and
  the crew member named `default`'s own chat on it:
  `own_agents_keep_their_servers`), each child keeps only the MCP servers it
  declares exactly as the session agent does, every other one dropped and excluded
  whole and its `mcp.json` stamp not opted in (`_only_shared_servers`): in a cron
  run on `auto`, a trusted channel or a dispatched worker, no person may answer the
  ask that would otherwise hold such a server. In those same chats, under a
  session agent, each child's tool selection is cut to the session agent's
  (`_only_parents_builtins`): the built-ins it mounts, for a server it mounts only
  in part its own per-tool refs in place of a whole-server ref, a server it
  mounts none of excluded whole, and all of its `excludedTools`; a child that
  selects tools by a wildcard, a pattern or an engine tag is not registered there. Every child, like the helper,
  starts no sub-agent of its own (`deny_every_subagent` on each registered
  entry). Built-in flows that pin a model,
  a backend or a folder on a `spawn_run` (the local review lanes, llm-council) lose
  that pin there: an engine sub-agent takes no per-run option. The contract's
  sub-agent bullet follows the same decision (`contract_engine_subagent_mode`):
  `replace` names the engine's tool first and `spawn_run` / `spawn_sub_agents` only
  for a chat whose mount was refused, and a person's own agent file, which the mount
  skips, reads the contract of before. Nothing is written to an agent file: the mount goes only into the batch
  handed to KAS (`test_kas_engine_subagents_every_chat.py`). The in-memory helper entry (`acp/kas_engine_subagent_target.py`) is appended:
  a copy of the session agent's projected entry, the agent an unnamed `spawn_run`
  runs (its built-in tools, `allowedTools`, `permissions`, `excludedTools`, prompt
  and resources), under the helper's id and description, with
  `kas_engine_subagent_target.CHILD_NOTE` after the prompt saying it has no Kiro
  Crew tool, cannot start sub-agents and takes no model, folder or turn limit. It
  leaves out Kiro Crew's own records of the parent (`CREW_ONLY_ENTRY_KEYS`: the
  gate stamps the parent's on its requests) and the sub-agent tool
  (`invoke_sub_agent` excluded, every engine sub-agent denied), and withholds
  auto-approval for what that agent's own spec PreToolUse hooks cover, as a
  registered target's entry does. The helper holds the session agent's MCP servers
  (`shared_servers`), never Kiro Crew's own: those are launched with the parent
  session's key, and an engine sub-agent has no session of its own, so its call
  there would be the parent's. The engine hands a sub-agent the session-level array
  and the servers its own entry declares, never its parent's block, so the helper
  keeps the parent's `tools` entry for each shared server, repeats the parent's
  projected block entry unchanged (the same declaration is the same running server,
  measured on engine 0.66.119), and keeps the parent's `excludedTools` entries for it
  ([security](security.md), KAS native sub-agent ceiling). The helper's ceiling is never
  wider than its parent's: a session-agent spec carrying a restriction the helper
  cannot mirror (`kas_engine_subagents.unmirrored_restriction`: an unreadable spec,
  an `excludedTools` entry that withdraws a built-in or names no known MCP server,
  `toolsSettings` of any tool but the shell (`_only_held_tools_settings`: the
  shell's deny rules travel on every sub-agent's entry, and the gate stamps its
  allowlist, read-only flag and the denies only it refuses on every native
  sub-agent's request, `test_kas_engine_child_parent_settings.py`))
  refuses the mount, and that chat keeps Kiro Crew's own sub-agents exactly as on
  main. A mount records one `kas_engine_subagent_mounted` security event (source
  `kas_agent_projection`) naming the agent and how many of its MCP servers the
  helper holds
  (`kas_subagent_targets.audit_subagent_policy`). An accepted mount also
  registers the person's own agents: `KasHarness.session_extras` hands
  `native_batch` the same `project_subagent_targets` call with `every_agent=True`
  (`own_agents`), `with_engine_subagents` calls it only after its refusals, each
  entry it returns joins the batch before the helper is built (so the helper
  excludes its servers) carrying the default agent's `deny` and `ask` rules, and
  the mount's deny spares their ids beside the helper's
  (`kas_engine_subagents._held_children`, `_also_reaching`; security.md § KAS
  native sub-agent ceiling). `every_agent` reads neither the parent's tool list
  nor an `availableAgents` list: the names are the spawn gate's roster less Kiro
  Crew's own, the first `MAX_SUBAGENT_TARGETS` in name order (the security
  event's reason for the rest is that count, `_PAST_FOLDER_CAP`, not a
  pattern's), and each target
  holds no Kiro Crew server and asks for every MCP call but those to a server
  it declares exactly as the default agent does (one its file sets up as the
  default agent's file does is first given the default agent's own declaration,
  `kas_engine_child_grants.holding_parents_servers`), and carries its spec's `model`
  (`_on_its_own_model`: the session's own entry never does, its model is set by
  `session/set_model`; the engine runs a sub-agent on its entry's model and
  falls back to the session's for an id it does not serve). What is left out is
  logged at INFO. With the preview off or never set, and
  in every session `engine_subagents_on` does not name, the call is never made.
  A batch that already holds that id, or an agent file of that name in the user's
  or the project's agents folder, refuses the mount with a session-start notice.
  The config is read in the projection thread; an unreadable config mounts
  nothing. The spec on disk is never written, and the process-sharing check
  (`chat_runtime_sharing.agent_spawns_native_subagents`) reads that spec, so it is
  unchanged by the mount, which the preview keeps off anyway. The Tool Search
  never-defer list stays the agent's (`tool_search.JOB_TOOLS`): it is sent at the
  runtime's handshake, before any session is known, and an excluded tool it names
  is not on the entry's surface. Only when the agent's projected entry mounts `invoke_sub_agent`,
  read as the engine's tool filter reads it: `tools` is `"*"` or holds an entry
  equal to the tool's id or one of its tags (`@builtin`, `@subagent`), or a `*` or
  `?` pattern matching one, and no `excludedTools` entry does the same. An
  omitted list registers nothing and leaves the engine's own roster. The
  session-start notice then names only an agent the spec's `tools` name as
  `subagent/<name>` (`_agents_named_in_tools`: the tag the engine gives that
  agent's own `subagent_<id>` tool, so the entry is kiro-cli's own way to list a
  sub-agent). It reads the spec's own list, whether or not that list also mounts
  `invoke_sub_agent` or holds `*`. A `*` or `?` pattern names no agent, and
  neither does an entry the projected `excludedTools` take away, by that tool's
  id or by one of its tags (`subagent`, `@subagent`, `subagent/<name>`). Of the
  named agents the notice names one whose file that roster skips for the
  kiro-cli shape above (`_skipped_by_engine`). When the entry mounts
  `invoke_sub_agent` the line gives the fix, to name the agent in
  `toolsSettings.subagent.availableAgents`; an entry that mounts only per-agent
  tools, or that carries the unconditional `subagent` deny (`_SPAWNS_NOTHING`),
  registers no target, so its line stops at the reason. A name with no such file is not
  reported, since the engine's registry also holds agents Kiro Crew cannot see,
  and a spec that names no agent gets no notice. A literal name is resolved like the
  session's agent (fork governance, nearest-first with a checkout's spec trusted
  for nothing) and projected by the same
  `build_kas_custom_agents`, with its own switched-off tools, its own `mcp.json`
  settings stamp (`kas_settings_mcp.stamp_settings_mcp`, read beside the
  session's directory), the session's own `forward_ssh_auth_sock` verdict for
  its servers, and no member grants. Its entry also gets an `ask` for what the
  session agent's own spec `preToolUse` hooks cover
  (`_withhold_session_hooks`): the turn fires them on every permission request
  it raises, a native sub-agent's included (`turn_spec_hooks._fire`), and the
  target's own projection meets only the shared hooks and its own spec's.
  `spec_hooks.hook_projection_stale` reads every entry of
  `kas_registered_agents` beside `kas_auto_approved`, each on its own
  (`registered_unprompted`) and never as a union, since one entry's
  `mcp-held:` pattern or confined servers say nothing about another's grant, so
  a hook added later on what a target auto-approves re-projects the session, on
  any mode the batch carries. The same check reads again, as its file stands
  now, the own `preToolUse` hooks of each entry the running agent's entry does
  not deny to its sub-agent tool (`kas_target_hooks.native_targets_stale`): the
  session is stale when one of them is not an entry the running agent's turn
  fires, so the running agent losing or changing the hook and a target gaining
  one each re-project it. The check skips the generated helper only when the
  registration records that it was built for the running agent. A mode switch
  moves the session to another entry,
  whose turn fires that agent's hooks, so each registered target's entry also
  denies its sub-agent tool the agents of the batch whose hooks its own turn
  would not fire, the session's first agent among them, and each target the
  session's agent is denied for its hooks, or that has such hooks and is left
  out for another reason (`_deny_unfired`); the security event says the first
  kind's hooks are not known to run after a mode switch, which also covers hooks
  that could not be read (`_UNFIRED`), and "not registered" for the left-out
  targets (`_LEFT_OUT`). A deny names an
  agent by the id it is registered under (`kas_wire_agent_id`) and is read as
  the engine reads it (`kas_subagent_rules.refuses_agent`). The session-start
  notice names the targets left out for their hooks in one line, the names no
  agent answers to in another, and every other reason in a third. The
  wire envelope finishes each
  entry from its stamp, so a target that does not opt in gets `@server` for the
  file servers it does not declare, one that does gets their glob
  `disabledTools`, and its servers get the same `timeout` default. A pooled stub leaves the
  session-level array only when every stamped entry excludes its server
  (`without_excluded_stubs`): that array is the whole batch's, and the target's
  own declaration of a stubbed name is dropped by name like the session agent's.
  The stub launches the session's own agent's declaration, so a target that
  declares a pooled server alike (the same entry, less `autoApprove`, `disabled`,
  `disabledTools`, `poolable`, `x-kirocrew-copied`, and `timeout` or its `timeoutMs` alias, an empty
  value or an explicit `type: "stdio"` read as unset) shares it, and one that
  declares it otherwise is refused below. A
  server the target's own spec switches off (`disabled`, read with
  `mcp_entry_is_muted`, so a non-boolean mutes too) is excluded as `@server` in
  that target's entry (`_excluding_switched_off`): the projection drops the
  declaration, which stops only the target's own copy, while a pooled stub, a
  Crew server the session's own entry declares, or an `mcp.json` server of the
  name would still reach it. Crew's
  servers and the mandatory ones are not exempt here as they are in
  `excluded_whole`, which spares servers an agent never named. Neither the
  target's stamp nor the session agent's counts a switched-off server as declared
  (`kas_settings_mcp.declared_servers`, read with `mcp_server_muted_in_any_store`,
  so a config scope's switch-off counts too; one session projection reads the
  scopes once, `mcp_cleanup.mcp_scope_muted_aliases` in `KasHarness.session_extras`,
  and hands that reading to the worker-stub withdrawal, the agent block, these
  declared names and each sub-agent target's projection, so all of them answer
  from the same files), so `excluded_whole` also excludes
  the `mcp.json` server of that name, with its usual exemptions. For the same
  reason a Crew server (a managed one, or a builtin app server running Crew's
  code) the session's own entry declares too is left out of the target's entry:
  only the session's own copy is launched with the session's identity, hoisted
  into that array (`hoist_servers_for_session`), and a second declaration of the
  name in the target's entry would launch without it. A server only a config
  scope switches off is left out of the session-start notice
  (`kas_withheld_notice`) too, the session agent's and each target's alike: the
  user switched it off, so the chat does not say so
  ([decision](../../decisions/2026-12-20-a-server-a-global-mcp-config-switches-off-is-not-named-at-session-start.md)).
  A `*` pattern is matched against the agents the spawn gate offers. Of the
  entries the spawn gate keeps (`spawn_allowlist`), an agent named by one with
  no `*` never counts toward `MAX_SUBAGENT_TARGETS` (8), which bounds only the
  agents found through a pattern alone. When the session's own entry carries
  the unconditional `subagent` deny (`_SPAWNS_NOTHING`), none is registered:
  the `availableAgents` translation
  (`kas_subagent_rules._available_agents_rules`) writes that rule for a list it
  cannot carry as one rule, and an author may write it in `permissions`.
  Registration stops once the batch holds `KAS_MAX_CUSTOM_AGENTS` entries, the
  session's own included, because KAS refuses the whole `_meta.kiro` past it. The
  notice names the agents either limit leaves out. One session start reads each file
  its targets share once: inside `build_reuse.one_build`, opened around
  `KasHarness.session_extras`'s `_build`, the agent-spec name scan
  (`agent._scanned_name`, which keeps only each file's declared name, keyed on
  the file's identity, so a spec written meanwhile is read again), each in-scope
  skill file and its matched globs
  (`kas_skill_scope._kept_skill_read`, `_kept_files`; a skill copy one start
  writes twice under one name and text is written once) and each installed app's
  manifest, of which only its label, state and agent names are kept
  (`manager_lookup._declared_agents`), answer every target
  from the first read. Nothing is kept past the start, a read that raises keeps
  nothing, what one start keeps is bounded (`build_reuse.MAX_KEPT` answers,
  `MAX_KEPT_WEIGHT` characters; past either an answer is read again each time),
  and every target's entry is the one a start without that reuse
  projects. Not registered, and named in the
  session-start notice with the reason: a name no spec declares; a pattern that
  matches nothing; an agent whose spec cannot be used; a reserved id
  (`KAS_RESERVED_AGENT_IDS`, sent under another id the rule denies); a mate
  service agent; a derived one (`kirocrew-worker`, `kirocrew-heartbeat`), even when
  its freshness gate passes, because the post-load check
  (`runtime_mode_activation._activate_mode_bracketed`) re-checks only the
  session's own snapshot; the pattern matches past the cap; an agent whose limits
  Crew applies only at its own gate (`denyByDefault`, `fallbackAction: "deny"`, a
  `_crewSpecDenies` record holding a `deniedCommands` or write `deniedPaths` list
  or a `webFetchBlocked` entry KAS cannot carry as a host deny
  (`kas_spec_denies.gate_refused_blocked`; an entry KAS carries itself binds the
  target and leaves it registered), its own `preToolUse` hooks), because a native sub-agent's request carries the
  session's own agent's gate limits, never the target's
  (`session_handle_permissions._build_permission_event`). One agent with
  `preToolUse` hooks is registered (`kas_target_hooks.hooks_left_out`): each of
  them is one the session agent's own user-level spec carries as the same entry
  (matcher and matcher mode, command, skills, timeout, output cap, and the kind
  of folder the spec came from, by which the hook runner vets a hook), in the
  same order and each matched by an entry of its own. A hook on another event
  (`agentSpawn`, `userPromptSubmit`, `postToolUse`, `stop`) refuses no call and
  keeps no agent out; the session-start notice names those a registered agent
  starts without, less the bundled shell-audit hook
  (`shell_audit_record.bundled_audit_hook_ids`), in an untagged row, and offers
  a chat of the agent's own only where the hook policy lets those hooks run
  (`declared_hooks`' third value); the default agent's own-agents mount logs
  that line and does not show it (`_held_children`). A
  refused listed target tags the row (`notice_names_refusal`) so the page keeps
  it in view. The policy's `hooks` list judges a hook by its agent's
  name, so it must also let each of the agent's hooks run under the agent's own
  numbered or stable name (`hook_event_governance.hook_refusal_without_audit`),
  never one an entry's `_crewHookName` key holds: only a Bot's worker, as the
  session agent, is known by those, from its Bot-move ledger rows
  (`kas_target_hooks.session_hooks`, see crew-mode's move section).
  A refusal, or an answer that cannot be had, leaves the agent out, at
  projection and at each claim-time re-check; with no `hooks` list and the
  capability on, every name is permitted. These checks write no decision row
  per hook. The log line and the security event's reason for such an agent name
  the hook policy, or a check that could not be made (`_HOOKS_REFUSED`), and
  name no identity, and its session-start notice offers no chat of its own
  (`_HOOKS_REFUSED_NOTICE`); for any other miss (no entry, another order or
  count, another policy answer, or no cover at all) it says the session agent's
  turn is not known to run all of its preToolUse hooks (`_OWN_HOOKS`). Both are
  left out and denied alike. The turn fires that entry on the sub-agent's requests too,
  with the request's own tool name and input, so the hook loses no call. A
  folder agent's consented hooks never count as that cover; an agent that
  declares a Crew server the session's own entry does not, whose copy would
  refuse every call as `identity_unattested`; and an agent that declares a pooled
  server other than the session's own spec does, or that the session's own spec
  does not declare at all (a stub the global `mcp.json` supplies) or leaves out of
  its `tools` (a stub that starts nothing), because its
  calls to that server would reach the session's stub, which launches another
  command, arguments, environment or endpoint (`_pooled_elsewhere`). A Crew
  server the session injects (a member's `kirocrew-dashboard` or
  `kirocrew-panel`) reaches the target as the session's copy. A record holding
  only `web_fetch` lists does not keep a target out: the gate never refuses a
  fetch by it, it only grants a `trusted` one, so the sub-agent's fetch asks.
  Leaving a refused target out of the batch does not stop the engine: its own
  loader still finds the target's on-disk profile when that file carries a
  `permissions` block, and would run it without the hooks Crew fires. So each
  named target Crew found and refused (`project_subagent_targets(refused_out=)`;
  not a name no spec declares, an unmatched pattern or a reserved id, which the
  parent's rule already denies) is denied to the sub-agent tool on the parent's
  entry (`deny_refused_targets`: `{"capability": "subagent", "match": [names],
  "effect": "deny"}`); KAS applies the most restrictive matching rule, so the
  deny holds over the `availableAgents` exclude. Each such deny records one
  `kas_subagent_target_denied` security event (source `kas_agent_projection`)
  naming the parent and each denied target in `resources`, and each target's
  reason under `metadata.reasons` (`project_subagent_targets(refused_why=)`), so
  the clipped `resources` keeps every name; a listed target refused for
  what its own file holds also logs one warning line with its reason (the own-agents
  mount logs it at info, except a file that could not be used or an
  unexpected error, which warns on both mounts). The session-start notice names
  the targets past either limit and points to `spawn_run`, which runs an agent with
  its own limits. A target past either limit is denied the same way, since the
  engine's loader would run it just as it runs a refused one.
  With no `availableAgents` nothing is registered and the engine's own roster
  answers. When the session's own entry leaves out a built-in tool
  (`_narrows_tools`: its `tools` is neither `"*"` nor a list holding `@builtin`,
  or an `excludedTools` entry names a built-in), the engine's bundled agents
  whose own tool list reaches further (`ENGINE_WIDE_AGENTS`:
  `general-task-execution`, `custom-agent-creator`) are denied the same way.
  The entry can start a sub-agent by the generic tool (`mounts_subagent_tool`)
  or only by per-agent `subagent/<name>` entries, which kiro-cli v3 lists
  instead of it and KAS files under `subagent_<name>` (`_lists_per_agent_tool`);
  a narrowed entry of either shape gets the deny. Without the generic tool, a
  wide agent whose per-agent tool the file itself mounts
  (`_mounts_per_agent_tool`) stays reachable, as a name it gives
  `availableAgents` does.
  The notice names one of them only when the spec's `tools` name it as
  `subagent/<name>`: KAS runs a sub-agent inside
  its parent's permission rules but with its own tool list. A parent that sets `availableAgents`, or mounts
  every built-in, keeps them.
  A native KAS sub-agent's request carries the session's own agent's gate limits
  (`_build_permission_event`: the shell and write allowlists, the deny record with
  its grants emptied, the unjudged denies), as a native claude sub-agent's does,
  so `spec-shell-allowlist`, `spec-write-allowlist`, `spec-denies` and
  `spec-unjudged-denies` refuse its calls on every approval policy; it carries
  none of that agent's grants.
  Everything that reads the batch for the session's own agent matches it by id.
  A sub-agent's call the session cannot tell from its own is answered with the
  session agent's gate grants (`allowedTools` built-ins, `allowedCommands`, write
  `allowedPaths`),
  which can be wider than the sub-agent's own spec; the session gains nothing its
  own agent could not already do unprompted. On a
  remote workspace `_remote_workspace_agents` refuses the session only for its
  own entry's shell or file rules; a sub-agent with such rules is left out of the
  batch and named in the session-start notice (`REMOTE_SUBAGENTS_RESTRICTED`),
  and the pooled stubs are then pruned again against the entries that remain, the
  workspace server's own entry kept.
- `toolsSettings.shell.allowedCommands` travels as no rule: a shell allow would
  skip the permission request Crew's deny floor runs on. Crew answers a matching
  command at that request itself, through the gate's `spec-builtin-grant` row
  ([security](security.md) § KAS spec built-in grant).
- `toolsSettings.shell.denyByDefault`, while Crew's gate holds the allowlist,
  travels as an agent `ask` on `shell`, with the `UNPARSEABLE_SHELL_GUARD` deny
  beside it (`acp/kas_gate_only_asks.py`), so a user-scope `allow` cannot decide
  the call before Crew's gate sees it. Crew's gate
  refuses every shell call of that agent that no usable `allowedCommands` entry
  matches whole, on every approval policy, through its `spec-shell-allowlist` row
  ([security](security.md) § KAS spec shell allowlist).
- `toolsSettings.fs_write.fallbackAction: "deny"` travels as an agent `ask` on
  `fs_write`, for the same reason. Crew's gate refuses every file write of that
  agent whose target no usable `allowedPaths` entry covers, anchored at the session's directory, on every
  approval policy, through its `spec-write-allowlist` row
  ([security](security.md) § KAS spec write allowlist).
- The spec's `hooks` run from Crew's turn loop (`agent_sdk/spec_hooks.py`); a
  PostToolUse spec hook's tool matcher is matched on the id the call's permission
  request stated, or for a call the frame classified as a shell command, KAS's
  shell tool (`spec_hooks.post_tool_hook_tool_id`), with the call's trusted MCP server and tool name kept beside it, because KAS's `tool_call`
  frame names no built-in tool and titles the call in prose. One call can raise
  several requests: the engine asks once per consent round
  (`_meta.kiro.consentRound`), each under the call's `toolCallId`, and a later
  round's `toolId` is the tool that round asks about (a shell command that also
  reads its directory: `run_command`, then `list_directory`). The first request
  that states an id names the call; a later one renames nothing
  (`spec_hooks.post_tool_identity`). Pinned through a real
  `chat_runner._run_chat` turn by `test_kas_spec_hooks_turn_loop.py`. A command
  over its form's limit (20,480 characters in the object form, 4,096 in a hook
  document) does not run; a new session gets one `notice` row naming the hook,
  its length, that limit and the script-file fix
  (`test_kas_spec_hook_command_length.py`). On Windows an object-form command
  longer than cmd.exe runs (`spec_hooks._windows_command_limit`) stays in the
  conversion, so every reader of it sees it as before, but never starts: it gets
  a load warning and the same row, which names the limit cmd.exe's line leaves.

For a derived worker, the projected payload carries both its checked specification
snapshot and its runtime session key through create and load. Activation checks
that same snapshot before readiness: connected tools cannot admit a revoked
template, and an unchanged template still waits for its managed tools.

The exposure check reads the active agent's projected `tools` and `excludedTools`,
plus the connected status's `tools[].disabled` flags. If these deliberately hide
every tool from a declared server, connection is sufficient: an absent tag must
not make a restricted agent unusable. An empty or missing catalog alone does not
prove that restriction. `allowedTools`/`permissions` governs approval, not
exposure; readiness never changes grants or declarations to obtain a tag.

The barrier retains the ordinary drain's config updates, pending OAuth requests,
and initialization-failure diagnostics, including for unrelated external servers.
These side effects do not satisfy or extend managed readiness. An agent with no
required managed servers keeps the ordinary drain. Readiness extends the existing
configured roster rather than resetting the report to its required subset.
Session-owned KAS status frames also update the report for external servers,
including failure, authorization and reconnect states. This display report is not
the managed-server provenance and tool-exposure gate.

The wait uses the existing `agent.session_start_timeout_secs` budget, with no
idle-success shortcut or extra sleep. `failed`, `disabled`, failed
authorization, and `connected without provenance` terminate startup with
`AcpRuntimeError`; connecting, missing
reports, or missing tool exposure remain pending until `AcpRequestTimeout`.
One `failed` entry is re-attempted before it terminates: a required server
whose start only ran out of time is connected again once, on the same
deadline (see "KAS managed MCP start re-attempt" below).

A server still `connecting` may be queued rather than stuck. KAS connects one
process's MCP servers through a single FIFO queue of four slots
(`MAX_CONCURRENT_CONNECTIONS` in the engine's `connection-lifecycle.ts`), shows a
queued server as `connecting`, and starts its connect timeout (60 s unless the
entry names one the engine reads) only once it holds a slot. It queues the running agent's servers ahead of the session-level
`mcpServers` tier, so in a session that started in its own agent Crew's
managed servers wait behind every server that agent declares. A new session whose
agent declares servers therefore starts in the server-less start agent
(`acp/kas_start_agent.py`, see the mode named on `session/new` under "Session
Resume via `session/load`" above): only the session-level tier is
queued by `session/new`, and the `set_mode` switch queues the agent's servers
behind it. Measured on kiro-cli 3.2.0 with twelve slow agent servers, Crew's
servers connected 13.5 s after `session/new` in the session's own agent and
1.3 s after it through the start agent. A `session/load` a person waits on
gets the same order by parking the stored session in the start agent first (see
the same section). Crew's servers still wait behind the agent's on every other
`session/load` that resumes in the session's own agent (the engine resumes in
the stored mode), in a session
whose agent mounts the engine's sub-agent tool, and behind any other session's
servers queued earlier in that process. The runtime reader feeds
every `_kiro/mcp/status` frame, for any session and before routing, to
`acp/mcp_connect_progress.McpConnectProgress`, whose `epoch` grows each time a
session's snapshot shows more servers settled (connected, failed or disabled)
than that session's previous snapshot (so a reload or mode switch that starts the
same session id over still counts), keyed by a fixed-size digest of the session
id and bounded to 1,024 sessions. At the deadline, if every pending required
server is `connecting` and the epoch moved since the last grant, the barrier
waits one more budget window (`session_handle_mcp._QueueWait`), never past the
budget plus `QUEUE_EXTENSION_SECS` (240 s). A required server that launches as a
broker stub (its recorded launch carries `-m kiro_crew.mcp_gateway.stub`) can
instead wait in the MCP gateway daemon's spawn gate, behind starts of other
host processes that this runtime never sees settle, so its epoch does not move.
For such a session the barrier also reads the gate's `granted` and `queued`
counts off the daemon's existing `stats` reply (`admission.spawn_gate`), through
the broker manager that the gateway's broker publishes in
`mcp_gateway/live_manager.py` when its start succeeds and clears when it stops
(`slack/gateway_runtime/mcp_broker.py`), on every gateway that runs a broker,
with or without Slack. Each read is bounded by that call's own 2 s timeout. The
gate is read when the wait begins, in the background so the start does not wait
on it, and tried once more at once when that first read answers nothing, since a
wait with no baseline can never see movement; then once at each deadline where
the epoch did not move. A `granted` count that rose since the last read (a lower
count is a restarted daemon, not a grant), with starts still queued, extends the
wait the same way under the same ceiling (`acp/mcp_spawn_gate_read.py`,
`_QueueWait._gate_moved`). No manager in the process, an empty, malformed or late
reply, or any error reads as no movement. No movement, a pending server in any
other state, or a runtime without the tracker fails at the deadline exactly as
before. A timeout after an extension names `agent.session_start_timeout_secs`;
when the last gate read still had starts queued, it says the MCP gateway was
still starting servers a few at a time and how many starts were waiting,
instead of naming the host's queue.
The same `stats` reply lists the front of the gate's queue
(`admission.spawn_gate.waiting`, see
[mcp-gateway-daemon-lifecycle](mcp-gateway-daemon-lifecycle.md)), each waiter
named by its server and a digest of the session the daemon attested for its
stub (`hashing.queue_session_digest`). Each read that answers keeps, for the
timeout message, where this session's required servers stood in it, matched on
the digest of the handle's own session key and the server's name
(`GateRead.places`; a server queued twice keeps its first place). Any timeout
then names each pending `connecting` server so placed by that place, how many
starts were queued and how long it had waited, for example
`kirocrew-core: waiting for a spawn permit (position 4 of 12, 81s)`, whether or
not the wait was extended: near the front, a larger budget would have let it
start; far back behind a gate that granted nothing, the budget is not what held
it. A server the last read did not list (it holds a permit, it is past the
list's cap, it is another session's, or its stub has no attested session yet),
a session with no key, a server in any other state, and a last read that failed
keep the wording above. At the ceiling no read is made, so the places, like the
count, are those of the read at the deadline before it.
The allowance is bounded so the subagent startup watchdog still outlives a
start that spends its whole `session/new` budget and this wait, at the default
and the 900 s maximum budget.
The barrier's deadlines, the extension and the governed checkpoints are all on
`platform_compat.awake_now()`, so time the host spent asleep is not budget the
servers had: on Windows the event loop's timer counts a sleep and fires at wake,
and the barrier then waits out the awake time still left instead of failing.
The watchdog measures a start on `time.monotonic()`, which counts a Windows
sleep, so the ordering above holds for a host that stayed awake: a subagent start
that slept can be ended by the watchdog before this wait ends.
With registry mode off, a `_kiro/mcp/governance_disabled` for this session
with `reason: "api_failure"` arms a checkpoint `GOVERNED_SETTLE_SECS` (6s)
later. The host sends it when its governance read failed and it fail-closed
MCP: it then lists no servers for the session. If by the checkpoint the host
has named none of the required servers for this session in any status entry or
MCP tag, startup terminates with `KasGovernanceOffError` instead of waiting out
the budget. The chat shows its text (`_governance_off_message`) as is, so it is
in plain words with no internal names, and it names the Kiro sign-in and the
organization's MCP settings as what to check when sending again fails the same
way; the gateway log names the session at info. A dashboard chat shows it only after a
second start met the same: the read is the engine's own `GetProfile` call, made once per
process, and in one session on a Mac 3 new chats got no answer to it while the next start
did. The turn's session claim (`turn_admission._claim_session`) runs once more before
anything was sent, unless a Stop was pressed or the process serves another session
(`new_start_reads_again`): that process stays, and would not read again.

Where all of the engine's first calls hang, the start does not wait them out
(`acp/kas_hung_start.py`). The answer to Crew's one `getState`, sent right after
`initialize`, waits for the call that names the signed-in user; it timed out in each of the
3 slow starts seen on that Mac. With no answer after `HUNG_AFTER_SECS` (7s) while the first
session is still starting, `unless_hung` marks the engine dead, the start's own cleanup
ends the process, and `AcpProvider._start_kiro_runtime` runs the start once more, a resume
as a resume. A process whose end is not confirmed gets no second one beside it here: the
claim's second start above takes over. That
second try, and the claim's own second start, wait as long as before (`agent_sdk/start_patience.py`), so
a slow line still starts: at most those 7s and one process start later. The number sits
between two times. The answer needs nine round trips and more, so on a slow line that works
it comes late: measured 1.5s where a round trip takes 0.16s, 3.4 to 5.2s at 0.26s, 4.3s at
0.36s and 6.1s at 0.56s. And the engine itself gives the call up after 10s. The gateway log
names the reason at info. A process shared with other chats, a remote session, a start still in
the start queue and a new session after a failed load are left alone. A `GetProfile` that hangs by itself keeps the wait described above.

If the host names a required
server before then (a re-read turned MCP back on), the ordinary wait continues
and a server that connects still starts the session. The failed start evicts
the session, and the next start re-reads governance. With registry mode on, the
registry checkpoint below still decides, as it does for a registry drop.
`admin_disabled`, other reasons, another session's frame and no frame keep the
ordinary wait. Read from the KAS 3.4.0 engine: it emits the frame at
session start as `{sessionId, reason}` while its governance setting turns MCP
off, `reason` being `api_failure` when the read failed and `admin_disabled`
otherwise; a later governance change re-mounts the session's MCP and sends a
fresh status.

While `agent.mcp_registry_mode` is on, the wait has a settle checkpoint (6s,
the init drain's first-report bound) inside the full start budget. The KAS
customAgents wire has no slot for the registry marker, so a governed host's
catalog filter drops Crew's managed servers and never reports them; the full
wait would only be spent, fail, and meet the same filter on the retry, so the
chat would never start. At the checkpoint, and again at the deadline, when
every pending server is one the host never named for this session in any
status entry (any state or origin) or `@name/` tag, the session starts, as the
kiro-cli backend does on such an account: each such server is recorded in the MCP report as failed with
the reason and ready ones as initialized (the spec projection already warns of
the drop, so no second warning is logged); a later frame still moves a failed
name to ready. Every other guard is unchanged on this
path: a server the host did name keeps the full budget, a failed, disabled,
auth-failed or provenance-less server still raises, and a foreign same-named
entry or a server still connecting still times out at the deadline.
An unreadable or half-read config reads as off here, the opposite of the
spec-server ceiling, because this reading loosens readiness rather than
withholding.

With registry mode off the wait and its timeout stand. Silence alone is not
proof of a governed drop (a slow or quiet ungoverned host looks the same), so
when every pending server is one the host never named for this session in any
status entry (any state or origin) or `@name/` tag, the timeout message only
adds a pointer to `kirocrew doctor`, whose MCP Governance section checks the
account's identity before advising the setting. A server the host did report
(still connecting, or a same-named entry that is not `client` origin) gets the
plain timeout.

Every readiness-barrier timeout (`_readiness_timeout`, whichever message it
carries) has `mcp_readiness_timeout = True` (declared `False` on
`AcpRequestTimeout`). The dashboard chat's terminal row reads that tag, never the
message, and carries the `tools_not_ready` gateway notice, which the dashboard
words in the reader's language. The message stays the row's English content and
the gateway log line.

A governed host is not always silent. KAS 0.66.62 under an enterprise registry
sends a `_kiro/mcp/status` snapshot for the session with `servers` empty and the
dropped name in `accessModeFilteredServers`. (`unresolvedRegistryServers` is
not read: no capture shows whether a server listed there is final or still
resolving.) That is the host's own positive answer, so a required
server listed there is decided on that frame, with no settle and no deadline,
unless the same snapshot also has a status entry under that name, of any state
or origin (then the usual states and timeout rule, so a foreign same-named
server still times out).
With registry mode on, the session starts as soon as every pending server is
such a listed drop, recorded failed with the governed-drop reason; a server
still connecting beside it keeps the full budget. With registry mode off, the
start fails at once with `AcpRuntimeError` naming each listed server and the
field that listed it, and how to declare registry mode; it never starts
without the servers and never waits out the budget for them. The upstream wire
limitation is tracked as kirodotdev/Kiro#12231.
Errors name the required server and sanitize backend failure text. On failure,
runtime death, or cancellation, no handle escapes. A failed fresh `session/new`
is terminated through the bounded per-session teardown, freeing its resident state
and MCP children without touching siblings. A failed `session/load` is closed with
`session/close` (`evict_session`), which frees the same, because KAS's delete verb
would destroy the existing native history; that history remains available to a
later resume. No first prompt is sent on these paths. Harnesses without this
opt-in retain their existing initialization drain.

### Crew's own servers under an MCP registry (`kas_registry_loopback.py`)

`KasHarness.session_mcp_servers` marks each of Crew's own stdio elements
`_meta.kiro.type: "registry"` (`mark_control_plane_pointers`) only when
`marks_pointers` says the pointer would reach this gateway, and returns the array
unchanged otherwise. Both must hold: the engine is at or above
`POINTER_MIN_ENGINE_VERSION` (0.66.117; read from
`KasHarness.bundle_engine_version`; a version gate
because no engine announces `mcpRegistryPointers`, though both 0.66.117 and 0.66.145
read the mark); and this gateway holds the loopback listener (`set_listening`, so a port
another process holds is never handed the calls). The listener is
bound only where `agent.mcp_registry_mode` is declared, or the security policy's
`mcp_registry_mode` declares it ([governance](governance.md)), so a host that does not
declare it sends what it sent before the mark existed. Read from the pinned engine
(`resolveRegistryEntries`, `clientPointerOutsideRegistryMode`): in registry access
mode it runs the catalog entry of that name and strips the client's `env` and
`headers`. The catalog entry is a loopback `streamable-http` remote served by
`dashboard/registry_loopback_site.py` on `127.0.0.1:LOOPBACK_PORT` (5470), outside the
dashboard app and its middlewares. Both gateway entrypoints, `start_dashboard` and
the headless `start_api_server`, bind it after their own port through
`dashboard/registry_loopback_boot.py` (`start_if_declared`), which imports
the site only where the mode is declared, and stop it with the app
(`register_shutdown`). The site binds through the dashboard facade's `server._bind_once`
(`SO_REUSEADDR` on POSIX, `SO_EXCLUSIVEADDRUSE` on Windows). A failed bind is
logged at error with the holder's pid (`_holders`) and recorded as
`kas_registry_loopback.listener_refusal()`, which `kas_withheld_notice._own_registry_part`
names in the start notice; `marks_pointers` stays false. On Windows a bind
refused with no live holder (closed connections still pinning the exclusive
port) is retried by `_rebind` every `_REBIND_EVERY_SECS` within the dashboard's
`_TIME_WAIT_BUDGET_SECS`. Once bound on Windows, the site's listener has a
`ListenerGuard` (`_guard`), because the proactor loop closes it for good after one
failed accept: `set_listening` is cleared while the guard rebinds through `_bind`
and set again once it binds; a guard that gives up logs it, leaves the flag cleared
and the gateway running. Its probe always answers, so only the failed accept and a
closed socket count as a loss, and `stop` stops it before it closes the listener.
`_attest` caches one
peer lookup per transport (`_ATTESTED`, the engine's pid and start id, re-checked
against `recorded_engines()` on every request, so a pid recorded again for a later
process is not served from the cache; `_launch` asks `resolve` or `resolve_token` for
that pid and start id together, for the same reason), runs at most `_ATTEST_CONCURRENCY` lookups at once (a
connection past the cap waits for a slot) and gives the slot wait and the lookup
`_ATTEST_TIMEOUT_SECS` each; a slot is freed when the lookup's executor work
ends, not when the request gives up on it. `register` reads the start id itself when none is
given and records nothing without one; `_is_process` answers False when either
start id is unknown.

Those elements have to be at the session level to be marked and recorded, and under
registry mode they would not be: the agent spec's Crew servers then carry the registry
marker, and `hoist_servers_for_session` leaves a marked entry in the agent's block.
The engine resolves a marked block entry against the catalog all the same and calls
the site, which holds no record and refuses it; the chat then fails to start on its
failed managed servers. So where `harness_marks_pointers` holds, the runtime sets
`SessionExtras.hoist_registry_pointers` and the hoist moves Crew's own local launches
even when marked, without the block's marker. They travel as session-level elements
with the session token like any other managed server, and take the path above. Seen
in a run of 2026-11-29 with engine 0.66.117 against a stand-in registry on loopback,
not a real account: before, 403 for the engine on all four servers; after, all four
connected and a tool call on each served.

A pointer whose name the account's catalog does not hold is not started: the engine
lists it in `unresolvedRegistryServers`. `mcp_session_report._registry_filtered` reads
that list as a registry drop only from a status snapshot that also carries the catalog
(`registryServers`) without the name, since before the catalog has loaded every
pointer is listed there. A declared host whose catalog lacks the entries therefore
starts at once without Crew's servers, as it did when they went out unmarked.

`create_session` and `load_session` record the marked elements per started pid and
session token (`register`) before the request goes out, since the engine connects
while it serves it; handle teardown drops them by token (`forget`, beside
`forget_agent_binding`). A session with no handle leaves a record too, so
`unregister_session` drops that runtime's record of the session id (every evict,
release and terminate ends there), and `load_session` drops it when its request
restored nothing. Otherwise a refused load would leave a named record beside the fresh
session that replaces it on the same runtime, and both would be refused. For the same
reason `load_session` records after the park, whose release unregisters the id. One
window is left as it was: a cancel after the load answered and before its handle
exists leaves the resident session, its queue and this record; the next load of that
chat replaces the record.
`register` is bookkeeping with no I/O and no await, so it
adds nothing to a session start on any host. A record carries the runtime's start id
from spawn, so a record left by another process that had the same pid is dropped. It
also carries the ACP session id: `session/load` passes the id it restores and
`create_session` names the record once `session/new` answers (`name_session`), so a
reload of the same chat, which mints a new token, replaces its record, and so does a
start that never finished; any other second record makes the engine host two
sessions.

The recorded runtimes are checked against the process table in one place,
`candidate_pids`, which the site runs in the subprocess executor. It answers each
engine pid with the start id recorded for it.
The peer lookup reads the process table after that, and the host may by then have
handed an engine's pid to another process, so `_engine_behind` reads the start id of
the pid the lookup names (`get_process_start_id`, same executor call) and takes it for
the engine only when it equals the recorded one; a start id that cannot be read
refuses. `candidate_pids` prunes a started pid whose process ended or that now names
another process, and for each one left finds the engine (`loopback_peer.engine_pid`):
the one `node` process at or below the started pid, found by a walk that stops at
every `node` process and kept for as long as that process lives. Its start id is read
after the walk and kept only when a second walk names the same pid; a started pid that
names another process once the walks are done is pruned with what they found. That passes Crew's
Linux sandbox launcher, kiro-cli on the relay and a host's kiro-cli shims, and never
names a process the engine started. Where the walk finds none or several, or the host
lists neither another process's children nor its executable (a kernel without the
per-task `children` files), the started pid stands and only it is served. Windows
reads a tree whose every edge is proven (`_windows_process_descendant_identities`: two
Toolhelp snapshots that agree on every edge and start id, each child created after
its parent, so a process naming a parent pid it never had is not in it), and each
executable from the kernel's image path through a handle that holds the process the
walk proved (`windows_process_image_path`). The started pid stands there as well when
any image or snapshot cannot be read, or when a process whose place is unproven could
sit beside the engine; one proven to be below the engine is not read, as on the other
hosts.
The site attests every request by its TCP peer through
`platform_compat.get_tcp_peer_pid` and serves it only when that pid is one of those
engines (an exact match) and hosts exactly one recorded session (`resolve`). It
relays each MCP session to a child running that session's own recorded launch. That
child is the gateway's, not the engine's: it runs outside the sandbox the engine
would have started it in, and gatewayd does not place it under the runtime the
session's claim named, so it refuses the child's session token. Before each call the
site therefore sends gatewayd a claim for the child's own pid, with no token, the
session key the token's signed mapping names and the session's channel (`_Bridge.claim`;
the socket comes from the launch's stub flags), which names that one connection and
leaves the token's binding alone. The channel goes along because a claim replaces the
caller whole, and cron's thread inheritance compares it. A shared runtime's launch
carries no channel flag, so the record holds the channel, and holds it from
`register` on (`create_session` and `load_session` pass their `channel_id`): gatewayd
keeps the caller a session key was first claimed with and skips a later claim for
the same key, so a channel learned on a later turn would never reach the child's
connection. Only a re-key moves a session to another chat; it changes the key and
names the new channel (`name_channel`), and gatewayd then takes the site's next
claim whole. The site reads the record per call (`channel_of`). The record holds
what the session's own start was given: a start that names no channel (the
dashboard's eager start of a tab) records none, as the claim the provider pushes for
that session carries none. A child whose reader has ended is dropped with a 404. Anything else
is 403. `host_is_registry_governed` is true while the listener is held. On a KAS
host it refuses every placement of a second session on a process, so the
one-session rule holds: chat runtime sharing (`mcp_registry_governed`); a sub-agent
or a workflow step on its chat's process (`kas_subagent_sharing.runtime_hosts_subagents`,
which both ask); a task run's step on the run's runtime (`open_task_session`,
beside the engine floor); and a fresh conversation on the live process
(`swaps_conversation_in_place` is false and `new_conversation` refuses before it
opens anything, so the caller's discard and cold start runs). Each takes the
dedicated process it already had as its fallback. Where the harness marks
pointers (`harness_marks_pointers`), the session-start notice leaves Crew's own
servers out of its registry-mode part (`withheld_credentials_notice(...,
own_registry=False)`), since they run wherever the catalog lists them or no
registry governs. A server Crew withholds in registry mode (`NOT_RUN_REGISTRY`)
that the `mcp.json` files KAS reads itself declare as a switched-on
`"type": "registry"` entry (`stamp_settings_mcp`'s `registry_out`, from the one read
of the global file, the one under `KIRO_HOME` and the session folder's, the
workspace entry winning a shared name)
is moved out of the "will not run" list into an `ℹ` line saying KAS starts it from
that file when the profile's registry lists it; an unreadable file names nothing,
so its servers keep the "will not run" line. Withholding is unchanged.
`AcpProvider.withheld_credentials_notice` then adds
`started_without_own_notice` from the session report's failures: the servers the
start recorded dropped (`GOVERNED_DROP_REASON`), or, where the host said its
governance read failed before the drop (`GOVERNANCE_UNREAD_DROP_REASON`, a
governed start still goes on), that the settings could not be read. While it is held,
`apply_spawn_env` adds the loopback names to the engine's `NO_PROXY` with the
browser harness's `add_loopback_bypass`; on any other host the engine's
environment is untouched. The user guide's KAS section names the catalog entries and what
the peer rule does and does not admit.

Every line that says how to turn registry mode off on this machine also says how to
tell a registry-governed profile: `kas_registry_loopback.REGISTRY_GOVERNED_ANSWER`, the
KAS start check's own refusal with the mode off (`_registry_filtered_message`). The
notice's off line, the projection's registry-mode warning and every branch of
`kirocrew doctor`'s MCP Governance section that names the local `false` write carry
it; a mode the security policy sets names the policy instead and leaves it out.

#### The organization's sandbox rule: web entries on the same site

An engine from 0.66.135 refuses every stdio server it would start itself while the
organization requires Kiro's sandbox and that sandbox is not running. It sends two
frames that name the starting session, after the request goes out:
`_kiro/governance/state` (`policyState` is `in-force` when the rules were read) and
`_kiro/sandbox/status` (`status` is `unavailable` when the sandbox is wanted and not
running). The reader loop keeps their latest value per session (`note_sandbox_frame`).

When the readiness barrier fails, `_wait_managed_mcp` asks `sandbox_rule_refused`: the
frames say `in-force` and `unavailable`, and of Crew's stdio servers in the sent array
at least one is `failed` and none has started (the engine fails them over several
status frames). Only then it raises `SandboxRuleRefusal`, with the same text. The
error's wording is never read, so a start whose rules the engine could not read keeps
its ordinary error. The frames do not say "required": a start whose sandbox is only
wanted, and where one of Crew's servers fails by itself first, is run once more too.

`acp/mcp_reattempt.retried_over_loopback` wraps `create_session` and `load_session`.
The refused session is deleted, or for a load closed with its record kept. The wrapper
asks the site for `web_port()`, a second listener on `127.0.0.1` at a port the kernel
picks, logs one line, and runs the start once more. `web_entries` records each of
Crew's stdio elements as `register` does and sends it as an `http` entry carrying
`TOKEN_HEADER`; every other element goes out unchanged. With no port to bind, and on
Windows (this retry has not been run there), the refusal stands.

The site attests the TCP peer as above, then serves the launch of the session the
token names under that engine pid (`resolve_token`), so one engine process may host
several such sessions.

### KAS engine features (`acp/kas_engine_features.py`)

Three `initialize` flags under `agentCapabilities._meta.kiro` are read; `mcpRegistryPointers` and `mcpOAuthClientSecret` each turn on a change to what the KAS projection sends. Only a literal `true` counts, and with the flag absent the request is byte-identical to one built without the module. `runtime_session_setup` hands `kas_engine_features.advertised(self._agent_capabilities)` to every harness's `session_extras` as `engine_features`; only `KasHarness` reads it, down to `kas_agents._project_mcp_servers`.

- `mcpServerOAuth`: read, gates nothing. KAS 0.66.104 (kiro-agent #4599) keeps a `customAgents` entry's `oauth` block and announces no flag; engines before it drop the block and still start the server and the agent (measured on 0.66.33 and 0.66.91). So every remote entry's block is narrowed to `clientId` and `redirectUri` (`carry_oauth`, through `mcp_oauth_projection.wire_oauth`) and sent, whatever the engine announces, and a nested `oauth.oauthScopes` moves to the entry's own `oauthScopes`. `clientMetadataUrl` is not sent: without a `clientId` the engine would key that grant `<url>||cimd:<metadata url>`, and `mcp_grant_kas` reads only `<url>|`. `clientSecret` is never sent in the block: KAS strips it from config on purpose (kiro-agent's client wire rules), and engines before 0.66.104 write the raw `customAgents` payload into their session file. On an engine without `mcpOAuthClientSecret` a block that carries one names a confidential client the engine cannot complete (it exchanges with PKCE and no secret), and that block is withheld whole, with one log line naming the field; its `clientId` would otherwise stop the engine's own registration for a server that offers it. The session-start "oauth discarded" notice (`turn_spec_hooks`, `discards_mcp_oauth`) is on only where Crew knows the engine is older than 0.66.104 (`kas_engine_features.engine_discards_oauth`): the bundle route, whose engine version the harness records on the session handle (`KasHarness.bundle_engine_version` -> `kas_bundle_engine_version`). Every KAS spawn runs Crew's own engine, so that record is the only engine version read; no reader of kiro-cli's unpacked engine exists. With the relay's engine version unread the notice stays off, except for a block Crew sends nothing from (`mcp_oauth_projection.oauth_withheld`: it names a `clientSecret`, or keeps no `clientId`, `redirectUri` or nested `oauthScopes`, such as a `clientMetadataUrl`-only block): that one is withheld on every engine, so every KAS session names its server (`withholds_oauth_secret`). The projection and the notice read the same `mcp_oauth_projection.wire_oauth`. The dashboard reads it through `agent_sdk.kas_engine.discards_mcp_oauth`, its side of the agent-SDK boundary. No session-level element needs `_meta.kiro.oauth`: on KAS the session array carries only stdio servers (`hoist_servers_for_session`), never a remote one.
- `mcpRegistryPointers`: a user entry carrying the registry marker is sent to `customAgents` as a pointer instead of withheld, with `agent.mcp_registry_mode` on or off. The pointer (`kas_engine_features.registry_pointer`) is `{"type": "registry"}` plus the entry's launch `command` and `args`, because an engine that drops a marker with no command would drop the server; its `env`, `headers` and other fields stay out, and carrying `env` is a follow-up. Crew's own servers are never pointers, in either mode: they stay `stdio` so `hoist_servers_for_session` moves them to the session-level array and stamps the session token, which a pointer has no slot for. In registry mode they therefore keep the "no slot for the marker" warning and the session notice exactly as without the flag. Carrying the session token on a pointer is a follow-up.
- `mcpOAuthClientSecret`: KAS 0.66.135 (kiro-agent #5160) announces it, and serves `_kiro/mcp/oauth/setClientSecret`, only to a client that declared `secretStorage` (`agent.kas_persist_mcp_sign_in`). Then the session's own agent gets each confidential block that keeps a `clientId` without its `clientSecret` (`carry_oauth` with `prereg_out`; `mcp_oauth_projection.sends_with_secret`), the harness hands the secrets out as `SessionExtras.mcp_prereg_clients` (only servers the final entry still declares with a url and `oauth.clientId`; never in `repr`; a block with no `clientSecret` takes the one the owner saved from the MCP Servers row, read off-loop from `crew.mcp.client-secret.<sha256(url, clientId, issuer)>` (keyed by the issuer the entry sends) by `kas_client_secret.stored_secret_reader` only on an engine that announces the flag, and a failed read logs its error class and sends none; such a `stored` client is sent one at a time per process (`runtime._mcp_prereg_lock`) with the vault's value at that moment, so a removed one is not sent; if it changes during the send, the engine's new copy is deleted while it still holds the value sent; and any client, a config one too, is skipped as already sent only while the engine's copy is still that same secret), and `kas_client_secret.deliver_prereg_clients` sends `{sessionId, serverName, clientSecret}` per server after `session/new` or `session/load`, once the session's queue exists and before anything holds the session: `_finish_create_session` sends them before it claims the session, on a late-start adoption too, and `load_session` sends them after `set_mode` activates the session's own agent (a re-open parked in the server-less start agent declares none of its servers before that) and evicts a resumed session whose send is cancelled, keeping its stored record. Both run after the mode is activated (`TestDeliveryOrder`). The engine stores the secret in Crew's vault (`kiro.mcp.client-secret.<hash>`) and reconnects the servers that use it, so a client's secret is not sent again while it is the last one that engine process took (`_mcp_prereg_sent` keeps one digest per url and client id, never a value, and is reset at each handshake); a secret restored after a change is sent again. A refused or failed send logs the server name and the error class or JSON-RPC code, never a message or value, and the session goes on. A sub-agent target's confidential block stays withheld: the request names a server of the session. The session notice reads the same flag (`agent_sdk.kas_engine.sends_mcp_client_secret` -> `sends_oauth_secret`), so a block the engine now receives is not named. The Connections page and `ACP_BACKENDS_REMOTE_MCP_OAUTH` do not change: they are read before any engine runs, so they cannot tell whether a chat's engine announces the flag.

Two `oauth` wire features are known by engine version, since no engine announces them: `kas_engine_features.version_features` reads the bundle's version, else the relay's (`harness_version_features`), and `runtime_session_setup` adds them to `engine_features`. `mcp_oauth_projection.OAUTH_MODES_ENTERPRISE` (0.66.109, the first `candidate/` tag whose `oauth.mode` enum has `browser`, `enterprise` and `auto`) sends those `oauth.mode` values; `OAUTH_CLIENT_CREDENTIALS` (0.66.149, kiro-agent #5266) also sends `client-credentials` and a string `oauth.issuer` (the engine checks its URL). The engine's `mode` is a closed enum, so a value it does not know would fail the server's config: on an older engine, or one whose version is unknown, `wire_oauth` drops the key and the block goes out exactly as before, with one log line naming the mode. A block that keeps only a `mode` is withheld there, as before. The session notice reads the same features (`agent_sdk.kas_engine.oauth_version_features` -> `oauth_features`), so a block the engine now receives is not named. Sending `issuer` does not move a browser sign-in's stored grant: the engine's browser key hashes url, headers and client identity only. `identityProvider`, the organization sign-in's top-level block, is read by the engine itself from the user-level `mcp.json` and is not projected; the MCP Servers page's read-modify-write keeps it (`test_mcp_json_keeps_identity_provider.py`).

One floor is by engine version, not by flag: `engine_shell_loads_no_profile` is True for a readable engine version at or above `NO_PROFILE_SHELL_MIN_ENGINE_VERSION` (0.66.33). Measured on Windows Server 2022 through each engine's own spawn builder: 0.66.33, 0.66.104 and 0.66.117 start their shell tool's PowerShell (pwsh 7 when installed, else Windows PowerShell 5.1) with `-NoProfile`, and no per-user profile ran. `_build_permission_event` stamps it on a KAS handle's requests as `AcpEvent.shell_loads_no_profile` (bundle version, else relay version); an unread version, an older one and every other backend stay False, so the name-grant check keeps refusing while a profile exists there.

### KAS MCP OAuth sign-in

A remote OAuth MCP server that KAS cannot reach without a token reports a `failed` status entry with `failedAuthorization: true`. Its `authorizationUrl` comes from a passive connect whose loopback callback listener is already closed, so Crew never renders it. A sign-in that can complete is started by the client: `_kiro/mcp/resetServer` with `{sessionId, serverName, startOAuth: true}` makes the engine keep its callback listener open for the whole connect attempt (the server's connect timeout: KAS's default is 60 s, and a block server KAS reaches by url with no `timeout` of its own is sent 300 s, `kas_settings_mcp.KAS_REMOTE_MCP_TIMEOUT_MS`, the engine's own lazy sign-in wait, so the user has time to consent) and send the consent URL as a `_kiro/openExternalUrl` request. The engine sends that request only because `KAS_CLIENT_CAPABILITIES` declares `_meta.kiro.openExternalUrl`.

The session handle tracks, from its own status snapshots, which servers need a sign-in: added on `failedAuthorization`, removed once the server connects, is disabled, or leaves the snapshot. A `failed` entry without `failedAuthorization` is added too when its `errorMessage` says the OAuth server refused the saved sign-in (`acp/mcp_reattempt.is_refused_sign_in`). KAS deletes a server's saved tokens, and reports `failedAuthorization`, only when the token endpoint refuses a refresh with `invalid_grant`, `invalid_client` or `unauthorized_client`. Any other refusal keeps the tokens and reports one of two texts, read against a KAS 3.2.1 engine: `Sign-in for <name> could not be refreshed (token endpoint answered <4xx>)` when the answer carries no OAuth error code, and the bare code (`invalid_token`, `unknown_error`) when it carries one. A 408, 425, 429, any 5xx, `server_error`, `temporarily_unavailable` and an unreachable token endpoint stay ordinary failures and are not added: a later attempt may succeed with the same tokens, and a sign-in reset deletes them. The session MCP report reads the same entry the same way (`acp/mcp_report_bound.read_status_snapshot`) and lists the server under `awaiting_auth`, not `failed`. shortcut: a refusal whose answer also carries an `error_description` was not captured, so its text is not read here; add its shape when one is reported. A timed-out attempt reports `failedAuthorization: false` with a timeout error, so the server stays tracked. The tracker reads at most the report's `STATUS_CAP` entries, as far into a snapshot as the report itself reads, and skips a name over `NAME_CAP`.

Two failed entries carry `failedAuthorization: false` and name an action no message can start: `errorCode: "client_secret_required"` (the authorization server refused the server's pre-registered client while Crew holds no secret for it: a confidential client missing its secret, or a public one not allowed the flow; a `client-credentials` server always needs one) and `enterpriseAuthorization.reason` `idp-not-configured`, `idp-sign-in-required` or `idp-session-expired` (it waits for the organization sign-in of Enterprise-Managed Authorization, which Crew cannot start). Neither is tracked as needing a sign-in. `mcp_report_bound.blocked_on` reads each from the server's last entry into the session MCP report's `blocked` map (with the snapshot's `identityProvider.displayName`), present in `payload()` only while the host names one, and `chat_turn/mcp_auth_blocked_notice` draws one row per kind (`meta.kind` `mcp_client_secret_needed` or `mcp_organization_sign_in_needed`, kept unfolded by `TurnBlock.isAlwaysVisible`), naming each server once per chat. The client-secret row hedges like the engine's message (add the secret if it is a confidential client, otherwise check the client is allowed the flow); servers the session sent with `oauth.mode` `client-credentials` get their own row of the same kind saying plainly that they need a secret. Those names come from the sent agent entry (`kas_client_secret.client_credentials_names`, recorded by `McpSessionReport.record_client_credentials` right after `begin_session` on session create and load) and reach the payload as `client_credentials`, only for servers in `blocked`, so the row reads no file on the event loop. A row names servers and the IdP display name only, never the client id or the issuer the entry carries.

KAS can also report a remote OAuth server it holds no grant for with the error of its legacy SSE fallback (`SSE error: Non-200 status code (405)`) and no `failedAuthorization`. A `failed` entry without `failedAuthorization` whose error is that fallback's non-200 answer, with any status code (`mcp_reattempt.is_sse_fallback_failure`), is therefore checked once per server per session, in the background and only on a host that runs sign-ins (`session_handle_mcp._probe_mcp_sign_in`, at most `BUCKET_CAP` servers), with the MCP Servers page's tokenless `initialize` probe: `mcp_discovery.probe_server` on the `list_servers` row of that name, so its SSRF vet, consent gate, header handling, probe-cache write and grant-presence audit apply. A remote server re-attempted for a start timeout (the re-attempt below) is probed the same way, once per server, because a saved sign-in whose refresh the token endpoint never answers fails as a start timeout (`MCP server 'x' connection timed out after 300000ms`, `failedAuthorization: false`), and so does every re-attempt, since a `startOAuth: false` reset refreshes the same tokens. Its answer is not read against the grant vault, which still holds that saved sign-in, and tracks nothing on its own. The handle records where each waiting server's re-attempt stands since it last connected (`_mcp_reattempt_phase`, dropped on a connect): a re-attempt sent after a `failed` entry is `sent`, and a `failed` entry the host lists before it acts is that old failure; the `connecting` entry after it, or a re-attempt sent while the host's own connect is listed, is `acting`; that connect's start timeout is `failed`. A held ask naming a server recorded `failed` whose answer is `needs_auth` moves it from the re-attempts to the tracked servers (`session_handle_mcp_ask._take_asked_sign_ins`, at the turn-start match, which runs before the turn-start re-attempt, or mid-turn when the answer or that failure lands), lists it under `awaiting_auth`, and the offer sends `startOAuth`, which signs in afresh: measured on the bundled 0.66.179 engine, it went straight to a new authorization with no refresh of the saved tokens. A server whose entry, as the session sent it, names an OAuth client id is never taken (`mcp_reattempt.mcp_pre_registered` over the spec and the wire array, for the names `mcp_network_urls` admits, the only ones probed, recorded as `_mcp_pre_registered`): the engine may key its tokens by a client secret too, which `kas_saved_sign_in_names` cannot name, so it keeps its `startOAuth: false` re-attempts. The saved tokens may still work, and every KAS chat reads them, so the offer keeps that server's saved sign-in apart from the vault on the session's engine first (`_mcp_sign_in_kept_apart`, dropped when the server connects or is disabled; `SecretStorageServer.keep_apart` with the declared url's `kas_saved_sign_in_names`, set after `begin_mcp_sign_in` accepts and before its reset is sent, its token left in `AcpRuntime._mcp_sign_in_apart` for that attempt's task): the reset deletes none of the vault's entries, a sign-in left unfinished or started by a message that only mentions the server leaves them as they were, and only a completed sign-in replaces them. The hold ends with its attempt (`_run_mcp_sign_in`): at once when the reset ends unconnected (`success: false`, an error or no answer), at `_MCP_SIGN_IN_TIMEOUT` past the attempt's start after any other answer or when its task is cancelled mid-wait, and never on a process that died. A newer hold over the same names, or the completed sign-in, takes the names from it, so its release leaves them alone; any accepted sign-in for a server whose names an earlier attempt on that engine still holds apart (`SecretStorageServer.holds_apart`) keeps them apart under its own hold, so the earlier release drops nothing it stages. Until a sign-in completes there or the hold ends, that engine's chats read no saved sign-in for the url. A first start timeout is never taken: a slow or briefly hung start connects on the re-attempt the next turn's start makes. Any other failure, a credential failure included (the re-attempt below), is never probed. Only a name the session declared with a `url` (the spec's `mcpServers` or the wire array, the wire entry winning: `mcp_network_urls`, which leaves out a name declared as a local command and keeps a url entry with a placeholder `command`) is probed, and only when the `list_servers` row of that name has that url. A name KAS mounts from an `mcp.json` file alone, under the spec's opt-in, is never probed and reads as failed, as before: `list_servers` ranks Crew's own `mcp.json` first and does not read the checkout's `.kiro/settings/mcp.json`, so its row of that name need not be the server KAS mounts. A name with no remote row is never probed, so no local server is spawned; nor is a row with headers (KAS withholds them, so it reaches that server through Crew's local bridge or without them, never as the probe asks), or a Crew-owned Connection this session runs as Crew's bridge (`crew_oauth_proxy.is_connection_server`), which the engine's sign-in cannot serve. A `needs_auth` answer (a 401, or a 403 carrying a `WWW-Authenticate` header, with no static `Authorization` header) tracks the server whether or not the KAS grant vault holds a grant for the url, unless that fallback's status passes: KAS 0.66.179 reports a stored grant the server refuses at connect (a `401` with `error="invalid_token"`, the refreshed token refused too) with the same SSE fallback error, and its `startOAuth` reset drops those tokens and asks for a new consent, so that sign-in is the cure. A status that passes is a `5xx`, `408`, `425` or `429` (`mcp_reattempt.is_sse_passing_failure`): that server erred or asked for a later try, so after such a fallback a grant the vault holds for the url (`mcp_grant_kas.kas_grant_observed`, read for that answer only) leaves the failure as it reads, unless the engine never read that grant (below). Crew cannot tell that refusal from a working grant whose connect fails with the same fallback error and a status that does not pass, so such a server reads as waiting for sign-in too, and naming it starts a sign-in whose reset drops the grant it holds. The failure can be older than a sign-in saved elsewhere (Settings, another chat) before this chat inherited it or while the probe ran. So before a fallback failure's `needs_auth` answer tracks the server, the session asks its engine's secret server whether the vault holds a sign-in for the url that the engine never read or wrote (`SecretStorageServer.holds_unread_sign_in`, by the revision of each stored tokens entry, nothing decrypted, false while the names are kept apart, the engine reads only entries it saw, or persistence is off). If so, one `startOAuth: false` re-attempt is sent at once (`session_handle_mcp._try_saved_sign_in`, phases `saved` and `saved-acting`; owed to the next turn start when the runtime refuses it, left alone by a turn that starts before its reset is answered), and a refusal (a fallback status that does not pass, or an auth failure) tracks the server and offers the turn's held ask once the reset is answered. After any other end the server reads `failed` and nothing is asked: a status that passes (a `503`, say), another error, a failure `blocked_on` names, or a try that is answered but never listed (settled at the next turn start). A try that runs out of time is handled as any other start timeout. From the read that finds the unread sign-in on, any sign-in for that server keeps the saved one apart (`_mcp_sign_in_kept_apart`), so only a finished sign-in replaces it. At most one such try per server per session, and none once the server or `BUCKET_CAP` others were re-attempted: the server is then tracked at once, whatever status its failure had, and the saved sign-in stays apart. A try owed to the next turn start that finds those `BUCKET_CAP` spent is not sent: the server is tracked there, whatever status its first failure had, the saved sign-in stays apart, and the turn's ask is offered once the turn-start re-attempts are sent. Not covered: a sign-in saved after the chat already lists the server as waiting, and a `failedAuthorization` entry. The probe tracks the server like a `failedAuthorization` entry while its entries read `failed`, and the session MCP report lists it under `awaiting_auth` (`McpSessionReport.set_unauthorized`), announcing that move through the report's `on_change` when the answer lands, so a dashboard following the session shows it waiting for sign-in without another frame. The answer usually lands after the turn-start match, so it is matched against the turn's held ask when it lands and offered at once while a turn is reading. A tokenless probe answers the same with or without a grant, so the answer is spent once the server connects or is disabled this session (at most `BUCKET_CAP` names): a probe in flight is cancelled, one that lands later is ignored, none starts again, and its later failure reads as it is (the take above still reads a start-timeout server's earlier answer). Any other answer leaves the failure as it reads. The fallback itself, and which error KAS reports after it, are the engine's.

Needing a sign-in never starts one. An unsigned KAS server's tools are invisible to the model (exposure needs the catalog of a `connected` entry, above), so the agent can never call one, and a tool call cannot be the trigger. The trigger is the user's own message: before each user turn, the dashboard runner hands what the person asked (`user_typed_message`: captured before `@prompt`/`$skill` expansion, with no cancelled-turn preamble, sub-agent failure text or app context, any of which could name a server the message did not; only a turn with `_directive_user_origin` from a person's dashboard/channel send or human app-chat hands text over; a generated app dispatch, an OpenAI-compatible request (its prompt is the flattened conversation), a Spec Builder decision answer (composed from the agent's title and options), or a Regenerate replay of a stored row, all `_message_is_typed=False`, a turn restored from the on-disk queue (`_turn_provenance_restored`), synthetic turn, self-wake, slash command, `/prompts get` re-entry, or turn with a `_turn_actor` hands nothing, and neither does a turn whose text is marked injected, `_text_injected`, such as a dashboard launch) to the provider's declared `LLMProvider.note_user_message` (a no-op by default; the direct kiro-cli client has no trigger). `AcpProvider.note_user_message` holds the text only until that provider's next `stream()` or `stream_command()`, which takes and clears it at entry before anything can fail; `stream_command()` discards it. For `stream()`, the text then travels as an argument into that one attempt's handle `prompt`/`_run_turn`, after any pending MCP re-injection, so it never outlives the attempt or reaches a later automated turn. After the pre-turn drain, `_run_turn` calls `want_mcp_sign_in_named` with that attempt's text to mark each tracked server it names as wanted. The handle holds the text for that one turn and matches it on each mid-turn status snapshot, each server at most once, so a server whose `failedAuthorization` status was still queued or arrives mid-turn is found; the turn's end clears it, so a later cron or sub-agent turn never matches an old message. A server is named by its configured name or an obvious alias (`mcp_server_aliases`: the words split at separators, the part after a `namespace:` prefix (a one-word part only when it repeats the namespace), a Kiro Power's name without its `power-` prefix with repeated words collapsed (`power-figma-figma` gives `figma`, but a multi-word name's last word alone, such as `search` from `power-aws-docs-search`, never counts), each without a trailing `mcp` or `server` word, repeated words collapsed, derived aliases under three characters or only `mcp`/`server` dropped, while the configured name itself always counts, so a server named `gh` or `mcp` can still be named), or by a registry provider's `sign_in_words` when its slug is the server name (`atlassian`: `jira`, `confluence`), case-insensitive and as whole words only. An alias's words may be separated by any run of separators or written together, so `acmedocs` and `AcmeDocs` name `acme-docs`; a configured name that splits a compound word (`work-flow`, `e-mail`, `on-call`) is therefore also named by the glued word, an accepted false positive because only a server already waiting for a sign-in and named in the person's own message is offered. So a chat that never names an unsigned server shows no Authorize card for it, at session start or later. An accepted start removes the server from the wanted set, so one ask starts at most one sign-in. A start accepted at turn start or while that turn's prompt is built puts an `[MCP SIGN-IN]` block first in that turn's prompt (`session_handle_turn._tell_sign_in_started`, text from `context_assembly/mcp_servers.sign_in_started_block`), so the model tells the user the sign-in was requested, to finish it from the sign-in card if one appears in the session's dashboard chat, and to follow a could-not-start notice if one appears, instead of saying it cannot sign in; the block promises neither the card nor a notice, because the prompt goes out before the server's link arrives and that link can still be refused; a start accepted mid-turn comes after the prompt was written and is not told. A message that names a server whose sign-in this session already holds in the runtime asks for nothing, which keeps one live card per server. Once an attempt ends (signed in, timed out, or left by the user), only a later message naming the server offers it again; unrelated messages and status snapshots never do.

A task that needs an unsigned server without naming it ("check my design files") gets no card: the user names the server to be offered its sign-in. The chat still says so once: when the session MCP report is published with a server under `awaiting_auth` that has no open sign-in card in the chat, the dashboard adds one `notice` row (`meta.kind` `mcp_sign_in_needed`, `chat_turn/mcp_session._notice_mcp_sign_in_needed`) naming up to five such servers (`meta.servers`, the rest counted in `meta.more`), and an example message that signs in from the chat; the chat page draws that sentence in the reader's language from the meta. A card counts as open only while it has its link, none of `completed`, `failed`, `superseded` or `expired` is set (a finished card keeps its `oauth_url`), and the read gate `_expire_dead_child_oauth_meta` still judges it live against `_live_child_instance`: a card whose child is gone (a gateway restart, an exited child) is expired only at read time and never saved so. A server with a rejected-link banner (`meta.rejected_url`) counts as covered too: that banner already says why its sign-in did not start. The row starts no sign-in. A chat shows at most one such row per gateway run (`_ChatSlot._mcp_sign_in_notice_shown`, in memory). A server is named once per gateway run across chats: when a person's own plain dashboard chat (origin `user`, no `_app`, no `mode`, no `_created_by`) shows the row, `DashboardState._mcp_sign_in_notice_servers` keeps the names it named and no later chat names them again; a cron's, an app's, a channel's or a mode chat (an app page's worker slot, a Bot's thread), or a session an agent opened (`session_create`) or forked (`session_fork`), which carries origin `user` and a `_created_by`, still gets its row but uses up nothing: such a chat may go unread, so a later chat may name the server again, and none hides it. A server an earlier `notice` row of kind `mcp_sign_in_needed` in the chat's rows in memory names (a chat reopened after a restart; a restored chat holds its newest 500 rows, so a row older than those is not seen) is not named again, and a server that starts waiting in a chat that already showed its row is named in the next chat that reports it. Nothing is saved, so after a restart a server still waiting is named once more, in one new chat, and a server seen ready is not dropped from that set: a sign-in lost again in the same run is named after the next restart. It is shown only on a backend where naming a server starts its sign-in: the chat provider's backend is in `ACP_BACKENDS_OPEN_EXTERNAL_URL`, the same set `begin_mcp_sign_in` checks first. kiro-cli is not in it, so a kiro-cli chat never gets this row. A start the runtime refuses (its one slot is held) leaves the server wanted for the next offer point, in name order. One refused because a re-attempt is unanswered, of this session or another on the process, is offered again when the last re-attempt ends, if a turn is still reading (`session_handle_mcp_ask._offer_when_answered`, held per session in `AcpRuntime._mcp_sign_in_offers`). That offer, and the one made when a probe answers, is left to the turn's loop while an MCP status of the session waits unread on its queue (`_offer_from_outside`), so a server that status shows connected, disabled or gone is not asked for. The wanted set holds at most `BUCKET_CAP` names, and a refused name is logged. With `agent.kas_persist_mcp_sign_in` on, a sign-in from Settings > MCP or a Connections card made while chats run on KAS runs on a KAS engine process of its own (`connections/mint_kas.py`): the same `resetServer` and `openExternalUrl` exchange, with the engine's tokens kept in the `kas/mcp-grants` vault below, so every later KAS chat finds them at its first `_kiro/secret/get` without naming the server ([connections](connections.md#while-chats-run-on-kas-the-sign-in-runs-on-the-kas-engine)). With persistence off that sign-in still runs on a KAS engine process of its own, which keeps the grant in its memory only and ends once the sign-in does, so no KAS chat reads it; the chat card is then the only sign-in path on KAS, and its grant lasts as long as that chat's KAS process. On kiro-cli, `begin_mcp_sign_in` refuses every start (the host opens no external URLs) and the engine sends its own `_kiro.dev/mcp/oauth_request` frames, so none of this changes it.

The chat's own MCP view (the session header menu's MCP servers submenu, `pages/chat/McpToolsPanel.tsx`) gives each server the session report lists under `awaiting_auth` a **Sign in** menu item (a menu item so the menu's keyboard navigation reaches it), for as long as the report lists it, so a chat that did not get the once-per-run row still has a way in. A waiting server the configured list does not hold (one the session got at spawn) gets its own row with the item, outside the header count. It shows only when the published report carries `sign_in_by_name: true`, which `_publish_session_mcp_report` sets when the provider answers `starts_mcp_sign_in_when_named()` (an `AcpSessionProvider` on a live host that runs sign-ins, the `reattempts_mcp_servers` test `begin_mcp_sign_in` makes; every other provider answers False and the key is absent). The item sends `pages.chatPage.mcp_sign_in_message` (`Sign in to <name>`, in the reader's language; the trigger matches only the server's name) through the ordinary send (`chat-core/transport/sendTurn`), so the sign-in starts through `want_mcp_sign_in_named` exactly as a typed message does, and the Authorize card arrives in the chat. A refused send or a lost connection is named in place with the agent hand-off, in `receiptCopy.sendFailureCopy`'s words (the server's reason when it gave one), and the item stays for another try: a second ask while the first sign-in is live starts nothing (`mcp_sign_in_holds`). An accepted send, or one whose answer came back unreadable or late, closes the menu.

opencode is on neither the Crew OAuth bridge nor `ACP_BACKENDS_REMOTE_MCP_OAUTH`, and it sends no ACP frame when a remote server answers `401`, so its session report would never list such a server as waiting. When an opencode session opens, `AcpClient._start_mount_check` also starts `acp/mcp_sign_in_probe.schedule_sign_in_probe` in the background over the array the session consumed: each `http` or `sse` element that sends no header of its own (at most `MAX_PROBED_SERVERS`; any header may be its credential) gets one MCP `initialize`, SSRF-vetted with `link_unfurl.vet_unfurl_url` (any port, private hosts allowed), pinned to the vetted address or sent through the computer's HTTP proxy (`mcp_remote_route`), no redirects, bounded by `PROBE_TIMEOUT_SECS`. A `401` whose `WWW-Authenticate` is a Bearer challenge (`mcp_discovery_remote._is_bearer_challenge`, the remote MCP row probe's reader), or a bare `401` from a server whose well-known protected-resource metadata names it (`mcp_discovery_remote.advertises_protected_resource`, that probe's fallback), notes the server in the payload's advisory `sign_in_suspected` (`McpSessionReport.record_sign_in_asked`, skipped for a server that already reported and dropped once the host reports it), never in a bucket or `not_ready()`: opencode may hold its sign-in already, so no reader (the `[MCP SERVERS]` block, `problem_summary`, a sub-agent's MCP line, a crewmate's capability state) may call it unusable; any other answer, an error or a timeout records nothing, and an answer for a replaced or closed session is dropped. The server stays in the array, since opencode may already hold a sign-in of its own. When the report is published the chat gets one `notice` row (`chat_turn/mcp_session._notice_mcp_may_need_sign_in`, opencode only, once per chat) saying the server may need a sign-in that this harness cannot do through Kiro Crew yet, and that nothing is wrong if its tools work.

A sign-in is offered at turn start, after the pre-turn stale drain, and mid-turn when the dispatch loop reads a status snapshot. Its consent URL comes back once the engine has done discovery and client registration, seconds later and often after that turn ended, when no turn reads the session queue. A dashboard chat therefore installs a consent hook at each turn admission (`LLMProvider.set_mcp_consent_hook`; `AcpSessionProvider` installs it on the runtime as `AcpRuntime.set_mcp_consent_hook` for its current session, again after the MCP re-injection reload, and `unregister_session` removes it; a fresh conversation runs between turns, and the next turn's admission installs it). `_answer_open_external_url` offers each consent frame to that hook before queueing it. While the handle's `is_turn_active` holds, the hook declines and the frame goes on the queue for the running turn. Otherwise the frame takes the dispatch loop's own checks (`_accept_oauth_request`: the Google offline-access rewrite, the safe-URL check and the emitted-server dedupe; a frame they drop is handled and not queued), and the chat draws it at once through the helper the mid-turn arm runs (`chat_turn/mcp_session._show_mcp_oauth_request`: endpoint approval, `card_owned`, `minted_by`, the ended-attempt hook, the post-append `mcp_sign_in_ended` check, the report event), in a task the gateway holds, which draws and publishes nothing when, once its awaits return, the chat is closed or the session key no longer resolves to that provider (a reset meanwhile); the appended row reaches the open tab as a live `chat_message`. With no hook (a channel thread no dashboard chat runs, and the CLI; a Slack thread linked to a dashboard chat runs its turns there and gets that chat's hook), or a hook that declines or raises (logged), the frame is queued exactly as without one. Only a host that `opens_external_urls` sends this request, so no other harness reaches the hook. shortcut: between a turn's last event and its `_turn_done` the handle still reads as in a turn, so a link landing in that window is queued and shown by the next turn only while the runtime holds the slot; closing it would need the dispatch loop to hand that frame over as it ends. Session start (the managed-readiness barrier and the init drain) reads status without offering: a start that fails there is torn down, and a link it started would land between turns. The pre-turn drain reads every between-turns status snapshot before dropping it, so a server that connected while no turn was reading leaves the set and the turn-start offer never resets a connected server (a reset with `startOAuth` invalidates its credentials). The pre-turn drain keeps an owned `_kiro.dev/mcp/oauth_request` frame only while the runtime holds the sign-in slot for that session and `serverName`; otherwise it drops the stale link.

`_kiro/openExternalUrl` names neither the session nor the server, so the runtime runs at most one sign-in per process (`AcpRuntime.begin_mcp_sign_in`), gated on `ACP_BACKENDS_OPEN_EXTERNAL_URL` and refused while a re-attempt (below) is unanswered. The slot is held until the reset is answered, even after its session unregisters, so a departed session's late link is refused rather than handed to a newer sign-in; the slot's own timeout sits past the engine's 600 s connect ceiling. The engine answers the reset when the attempt ends or 60 s in, whichever is first, so the slot is freed while a longer attempt's listener still runs. A chat sign-in's hold on the saved sign-in (above) follows the attempt's ceiling when the answer comes first, so a consent given late within it still completes kept apart. shortcut: an engine that runs past that ceiling and completes later saves its tokens beside the vault's old registration. shortcut: the slot follows the answer, not the attempt's end, which would need a status signal from the session. Until then a row first drawn after the answer is retired early, and a later message naming the server can send a second `startOAuth` reset, which the engine queues behind the first attempt; when it runs it clears the stored credentials and its consent URL goes to whichever sign-in holds the slot then. An earlier attempt's sign-in that lands after a newer one took its names over is saved, and the newer hold stays on, so that clear reaches only memory. A long connect timeout also holds one of the engine's four concurrent connect permits, and for a `waitForReady` server that session's prompts, for as long while the server connects. The URL becomes an ordinary `_kiro.dev/mcp/oauth_request` frame for the owning session, delivered through the chat's consent hook or the session's queue as above, and is answered `{success: true}`; it therefore takes the same URL checks and the same Authorize banner as the kiro-cli engine's own request. It is refused with a JSON-RPC error when no sign-in is in flight, when the owning session is gone, or when the URL is not http(s); the engine raises on that error, so the attempt ends at once instead of waiting for a callback no user was shown. A URL the chat's banner gate refuses (`_banner_gate_refuses`: endpoint discovery approval, then `oauth_url_contains_credential`, the two calls the chat makes before it draws a banner) is still delivered, so the chat draws the rejected banner (with its `oauth_endpoints.json` remedy when one applies), and is answered with the same error, so the engine ends that attempt and the slot is freed at once: a message naming the server after the remedy starts a fresh sign-in in the same chat. The engine closes an attempt's callback listener when the attempt ends, so a reset answered `success: false`, refused with an error, or never answered, on a live process is reported to the owning session's ended-attempt hook (`AcpRuntime.set_mcp_sign_in_ended_hook`, removed by `unregister_session`) with the server name, after the slot is freed and whether or not a turn is reading the session; a process that died leaves the banner to the dashboard's dead-child gate. Any other answer reports nothing, so an answer shape Crew does not know leaves an already drawn card as it was. An attempt that outlives the answer ends when the server turns to `failed` in the session's MCP report: publishing that report (`_publish_session_mcp_report`) withdraws the link, as below after a connect timeout (`timed out` in the server's error), else as a failed sign-in with the server's own error. The dashboard installs the hook through `LLMProvider.set_mcp_sign_in_ended_hook` before it draws a link, mid-turn or between turns, and the hook withdraws that server's open Authorize links in the chat, marking each row `expired` with `expired_reason: "attempt_ended"`; the card then says the sign-in timed out and that naming the server in a message offers a fresh link. An attempt can end before its row exists (the link waited in the queue behind a prompt the dispatch loop was answering, or endpoint discovery outlasted the connect timeout), so once a row is appended the draw asks `LLMProvider.mcp_sign_in_ended`, which on a live host that opens external URLs is true when the runtime no longer holds that session and server's slot, whatever the answer was, and retires the row the same way. A later success still turns such a row green. By default `secretStorage` is not declared, so the engine keeps the resulting grant in its own memory: Crew stores no MCP token, and a new KAS process needs a new sign-in.

A mid-session sign-in is the exception to the slot (`acp/kas_mcp_lazy_sign_in.py`). When a connected server answers 401, the engine opens the link itself with `serverName`, `oauthCompletion: 'notification'` and an `oauthFlowId`, and later sends one `_kiro/mcp/oauthCompleted {serverName, success, oauthFlowId}`; neither names a session. Such a link goes by its server name, but only to the one registered session whose MCP report has a host frame for that server (`McpSessionReport.server_claim` `held`), and only when nothing else might hold it unseen: `session_tenancy` proves the holder the runtime's only kind of tenant (no `session/new` or `session/load` in flight, no start collector, no unconfirmed teardown, no native subagent roster), no child session is announced to another owner, no other session's report is missing, partial, not yet heard from the host, or names the server only from Crew's own records (the wire roster, a pruned server), and the name is shorter than the report's 128-character cut and unchanged by its cleaner. A link that comes while an explicit sign-in of the same server holds the slot (the engine tags a link opened after the handshake `notification` even then) may be that attempt's, so it is also refused when the slot belongs to a session other than that holder. Anything else is refused with a JSON-RPC error and an INFO line, because two sessions (possibly two people) can hold servers of the same name and a link handed to the wrong one would bind that person's sign-in to another's connection. A delivered link is the same `_kiro.dev/mcp/oauth_request` frame as above. The runtime keeps the owner, queue and a sha256 of the link for each flow (at most 32; the oldest is dropped with an INFO line). While a flow is open, `mcp_sign_in_holds` answers true for its session and server, so the chat does not read the link as an ended attempt and the pre-turn drain keeps it. The same link again in one flow is answered `{success: true}` and queues nothing, while a new link in that flow is delivered with `replacesLink: true`, since the engine made a new code verifier for it; the session handle then lets it past its one-link-per-server dedupe and the chat retires the older card when it draws the new one. `_kiro/mcp/oauthCompleted` is matched by `oauthFlowId`, or by server name only when it has no id and exactly one open flow without an id names that server, and is put only on the queue the link went to (a session that left, or one registered since under the same id, gets nothing). The engine shares one connection among sessions with the same server config, so each later link in a flow is checked again: a flow whose owner changed goes to the new owner (the old card stays until its own end), and a link already delivered still completes the shared connection's sign-in as `_kiro.dev/mcp/server_initialized` (folded into the report, so the server reads as ready) or `_kiro.dev/mcp/server_init_failure` with `error` `sign-in did not finish` (not folded, so the server keeps reading as awaiting a sign-in); one that matches no flow is dropped. A link with no `serverName` (an identity-provider sign-in) keeps the slot rule.

`agent.kas_persist_mcp_sign_in` is on by default (owner decision: `docs/decisions/2026-11-03-kas-sign-ins-stay-stored-when-the-setting-is-off.md`). The loader keeps a present key only as a real `true`, and `kas_secret_storage.persistence_enabled` reads it fail-closed: a load that raised, an unreadable `config.json` or `config.local.json`, or a degraded `agent` section (or whole config) is off, because those builds carry the field default rather than the owner's value. A stored `false` from before the change is auto-adopted once (`superseded_defaults`). The vault is gateway-wide, the same scope as the `kiro` backend's host-wide sign-in cache and Shared Crew's access model; a governance ceiling does not gate it, an accepted scope limit recorded in the decision. With it on, the spawn declares `_meta.kiro.secretStorage` on a copy of `KAS_CLIENT_CAPABILITIES` (`runtime_spawn_launch._with_mcp_sign_in_storage`, only for a harness that `opens_external_urls`) and holds a per-process `kas_secret_storage.SecretStorageServer` on the runtime; gateway.log states the declaration at DEBUG only, since by default it is the same on every start. The engine then sends `_kiro/secret/get {key}`, `_kiro/secret/store {key, value}` and `_kiro/secret/delete {key}`, which name no session; the reader loop answers them off-loop only on a process whose handshake declared the capability, and `-32601` otherwise. Only keys `kiro.mcp.<sha256 hex>.<kind>`, the organization (identity provider) sign-in key `kiro.mcp.idp.<sha256 hex>.session`, the stored client secret `kiro.mcp.client-secret.<sha256 hex>` and its issuer `kiro.mcp.client-secret-issuer.<sha256 hex>` (KAS 0.66.135, `client-secret-store.ts`), and values up to 64 KiB are accepted (Crew's own copy of a secret saved from the MCP Servers row, `crew.mcp.client-secret.<sha256 hex>` from `mcp_client_secret_store`, sits in the same vault outside that namespace, so the engine can neither read nor delete it; a `_kiro/secret/store` of `kiro.mcp.client-secret.<hash>` whose value the owner removed on the row, as recorded by its hash-only marker `crew.mcp.client-secret-removed.<hash>.<sha256 of the value>` (one per removed value, lifted when the row saves it again or a config secret names it), is answered `{}` and not written). The engine in kiro-cli 3.10.0 and later puts an owner namespace, `kiro.mcp.owner.<sha256 hex>.`, in front of each of these keys; the server strips it once and serves the unprefixed key, so one grant has one name whichever engine wrote it and the presence and Disconnect checks still find it. Anything else gets a JSON-RPC error, and gateway.log gets a WARNING `MCP grant store request refused: <reason>`, since a refusal fails the engine's sign-in. For a refused `kiro.mcp.` key whose last segment is a plain lower-case label of at most 32 characters, the reason names that kind (`key kind 'client' is outside the MCP sign-in namespace`); any other key is never echoed. A `<kind>` Crew does not know must be such a label; it is served from the server's memory, not refused, and gateway.log gets one WARNING per kind per gateway process naming only the kind, so a kind a newer engine adds neither fails the connection nor goes unseen. `client`, `kiro-path-client`, `tokens`, `kiro-path-tokens` (KAS 0.66.121: the sign-in of a server on the Kiro callback path, same connection hash as `tokens`; presence and Disconnect check both names), both client-secret keys and the organization `session` persist in a dedicated vault at `<data_home>/kas/mcp-grants/.vault/` (own key; not the Secrets vault, so not listed there and not grantable to a cron; under the `kas` keystone leaf), a sign-in in one write with its registration, the others with `set_with_revision` (a sign-in re-save of the same token pair, below, is not written; a kept-apart sign-in, below, goes in one write with everything held for it). One writer besides the engine adds to it: on an install that used Kiro CLI, `mcp_grant_import` copies the MCP sign-ins kiro-cli's v2 engine kept, once, as `client` and `tokens` entries in the engine's format for a server the vault holds no saved sign-in entry for ([connections](connections.md#while-chats-run-on-kas-the-sign-in-runs-on-the-kas-engine)). **Saved tokens always sit beside the client registration that obtained them** (`client` with `tokens`, `kiro-path-client` with `kiro-path-tokens`), and these rules keep it so. A store of a registration stays in the server's memory; the store of its tokens writes both in one vault write (`McpGrantStore.change`), or, when this engine was given no registration (a configured `clientId`), writes the tokens and removes the pair's saved registration. A get of a registration answers, in this order: the one of a consent link this engine showed, since only that client can swap the link's code, until the engine saves tokens, deletes the registration or a get of the server's tokens finds some (it then uses that sign-in and needs its client); the saved one while its tokens are saved; one an engine of this gateway made and no sign-in has used yet; none. It never writes. So a registration left by a sign-in that never finished is not served, and the engine registers for the callback it uses now; one made for another callback (an older engine's, or kiro-cli's) would be refused by the server on its own page, which never calls back. The engine registers at every session start on a server it is not signed in to, so unused registrations are shared in memory between the engines of a gateway (`_SHARED_CLIENTS`, per store root and entry name); the sharing ends when a consent link made with one is shown (`SecretStorageServer.link_shown`, called by `_answer_open_external_url`; it ends under both entry names of the server, and only the engines that hold it keep a copy), when an engine that holds it deletes it or one deletes the entry before any read (a reset; not one of a kept-apart entry, which touches only that engine's own copy), or when tokens are saved for the server. A link marks that registration on every live engine of the gateway that still holds it (`_linked`; the mark ends with the engine), and an engine that stores a marked one once more does not hand it on; one it registers after a get found none is shared, whatever its `client_id`. A move is the exception to the memory rule: a registration is written at once when a get, under this name or the other, would be given that same registration, and no tokens of another registration, or of none, are saved under this name (`_SavedEntries.takes`). One this name holds already is not written again, so its revision stays the one other engines' deletes check. A moved one counts as beside the other pair's tokens from then on, before and after the engine deletes the first. When another sign-in then saves its pair under the new name, the moved registration goes back beside its own tokens in that same write. A saved registration that no get is given (no tokens beside it) does not count, so one the server answers with that same `client_id` is shared like any other new one. A delete of a registration leaves the vault entry while its tokens are saved, unless the other name holds the same registration and only one of the two has tokens (the end of a move); the engine that asked is not served it again unless it stores it once more, but is served one that replaces it (kept per entry name). A saved registration that does not decrypt counts as none; a delete before any read removes it, and the next save of tokens overwrites it. Registrations are the same when their `client_id` and `client_secret` are (`_same_client`): not by `client_id` alone, since a server may answer a new one with an old `client_id` and a new secret; not by their whole value, since the engine stores a registration it has just read once more with a new `created_at`; never by revision, because each refresh writes the entry anew. A store or delete of a registration changes what the server remembers only after its vault write succeeded, so a failed one can be retried; the exception is a consent link shown while a store runs, whose code the engine can still swap. After a refused store the engine is taken to give that sign-in up (above), so the registration it held before stays the one its next tokens are saved with. Only a consent link, which carries nothing else, is matched by `client_id`. `verifier`, `discovery` and `first-party-document-refused` (KAS 0.66.123; losing it costs one retry) stay in the server's memory and die with the process. These frames are never handed to the raw-frame recorder, and no value is logged or put in an error message. For the `tokens` and `kiro-path-tokens` entries gateway.log gets one info line per outcome, naming the server by the first 12 hex characters of the engine's connection hash (a client-secret key gets the same lines as `MCP client secret <first 12 hex of its key hash>`, with `found`, `none saved`, `not read (store error)` and `saved`, and the clear lines say `saved secret` for `saved sign-in`): `saved sign-in found`, `no saved sign-in, the server will ask to sign in` or `saved sign-in not read (store error)` on a get (a repeat get with the same outcome adds no line), `sign-in saved` on a store, `sign-in not saved again: same tokens as this engine last read or saved` on a re-save that is not written, and on a clear the branch it took: `cleared without a check: this engine never read or saved it`, `cleared: it was the entry this engine last read or saved`, `clear skipped: the saved sign-in is no longer the one this engine last read or saved (replaced or already cleared)` `clear skipped: this engine holds no saved sign-in (read none, or already cleared)` or `clear skipped: the saved sign-in was made with another client registration than the one this engine used` (the refresh failed for the engine's own client, which says nothing about the saved tokens). A clear that removes tokens also removes their registration in that same write when the other name holds tokens and no registration (a sign-in with a configured `clientId`), since the registration would then be served as theirs. A clear that finds no tokens leaves the registration, which then belongs to the other name's tokens. An older version could save both token sets beside one registration; that vault looks the same, so clearing the tokens beside the registration costs the other set its client and a new sign-in. Tokens saved with no registration carry no mark of who obtained them, so an engine with a registered client that read them clears them when its own refresh is refused; keeping them instead would leave the engine unable to ever clear tokens an older version saved apart from their client. A fail-closed `persistence_enabled` warns at most once per gateway run that sign-ins are not being saved. Concurrent sessions share one grant; each write is atomic under the vault's cross-process lock and the last writer wins, with one exception. When it next authorizes after a read (before it refreshes), the engine re-saves the `tokens` or `kiro-path-tokens` value it read: the same `access_token` and `refresh_token`, new `created_at` and `expires_at`. If another process refreshed in between, writing that re-save would put a spent refresh token back over the live one. So the server remembers, per sign-in key, a sha256 of the token pair in the entry this process last read or wrote, and answers a store of that same pair `{}` without writing it: the saved entry (or its absence) and its timestamps stay as they are, and so does the revision a delete checks, the one this process last read or wrote. Where a refresh token is taken once, the engine's refresh with the spent token is then refused, and its `invalidateTokens` reads the saved sign-in and, once the other process's refresh is saved, takes it. Any other store, a refresh result included, is written, so two refreshes from one token both land and the last wins. On a server that revokes the whole grant when a used refresh token comes back, the sign-in is still lost: that needs the engine to re-read or lease before it refreshes, which KAS 0.66.117 does not. A delete removes only the entry revision this process last read or wrote (`delete_if_revision`), so a process whose refresh fails cannot erase a grant another process stored since; a key the process never read or wrote is deleted outright. A process may keep a server's saved sign-in apart from the vault (`SecretStorageServer.keep_apart`, given the url's `mcp_grant_kas.kas_saved_sign_in_names`, added to any names already kept apart, returning the hold's token; a later call over the same names takes them over; the KAS Connect's second engine does, see connections, and so does a chat sign-in on a server taken from its start-timeout re-attempts, above): a get of one of those names answers from the process's memory, a delete touches only that memory, and a store goes there too, except the first store of a `tokens` or `kiro-path-tokens` entry, the completed sign-in, which writes itself and each entry held for its server (the names sharing its connection hash) to the vault in one write (`McpGrantStore.store_together`), so a client registration and the tokens it issued land together or not at all; a held entry changed during that write goes in another, and until none is left a get of a held name answers from memory. Then that server's names are served from the vault again (not while a newer hold that took the stored name over has neither deleted it nor been released: that hold stays on), and other servers' names stay apart; a write that fails leaves them kept apart and held. `SecretStorageServer.release_apart(token)` ends a hold before that: the names the token still owns drop the entries held for them in memory and are served from the vault again. A name a newer hold took over, or whose sign-in was saved, is left alone, and so is a server whose tokens store is being written or failed to write: its names stay apart, as a failed write leaves them, until a sign-in write for it lands. The deletes are never applied to the vault, so an entry the new sign-in does not store again (an old one of the other tokens kind) stays there, except a registration that would pass for the new tokens': tokens stored with none held (a configured `clientId`) remove it, by the pairing rules above (`_SavedEntries.pair`, which both token writes use). A process may instead be set to write only over what it saw (`SecretStorageServer.write_over_seen_only`; the KAS Connect's first engine is, once a second one signs in, see connections): a store lands only while the entry is the one this process last read or wrote, or is absent if it read none (`McpGrantStore.store_if_revision`; for a sign-in the tokens entry decides for the pair), and is otherwise answered `{}` and logged `not saved: the saved entry is no longer the one this engine last read or saved`; a delete of a key it never read or wrote is skipped, and a get of an entry other than the one it last read or wrote answers none and is logged `saved sign-in not read: it is no longer the one this engine last read or saved`, so it never refreshes or clears a sign-in another process saved.

KAS sends no `_kiro.dev/mcp/server_initialized` frame when a sign-in completes; the server's next status entry reports `connected`, and status snapshots are classified `skip`. The tracker therefore records a tracked server that connects as a completed sign-in, and the dispatch loop yields one `EVENT_MCP_SERVER_INITIALIZED` (`runtime_global: false`) for each such server right after it reads a status snapshot, clearing the server's banner dedupe as the frame-driven branch does. A completion read by the session-start or pre-turn drain is yielded with the next turn's first frame. Only a server that was being tracked for a sign-in qualifies; an ordinary connected server yields nothing. The dashboard handles the event as it handles the engine's own frame: the Authorize banner is marked completed and its dead consent URL is withdrawn.

### kiro-cli telemetry opt-out on KAS (`acp/kas_cli_settings.py`)

KAS reads no `cli.json`, so Crew reads kiro-cli's opt-out from `<kiro home>/settings/cli.json` and the workspace's `.kiro/settings/cli.json` and sends it itself. Every KAS spawn's handshake carries `_meta.kiro.telemetryEnabled` on a copy of `KAS_CLIENT_CAPABILITIES` (`runtime_spawn_launch._handshake_client_capabilities`); KAS applies it at `initialize`. It is `false` when `KIRO_DISABLE_TELEMETRY` or `Q_DISABLE_TELEMETRY` is set in the child's environment (the gateway's, then `agent.env`, then the spawn's `extra_env`; the `agent.env` snapshot read here is the one `launch` applies), when either file's `telemetry.enabled` is anything but `true`, or when a file that exists cannot be read through the credential gate (`inheritance_overlay._settings`: refused, too large, blank, not JSON, or not an object); a workspace `true` does not undo a global `false`. The process records what it sent (`AcpRuntime._kas_telemetry_sent`), and each session it creates or loads carries one notice (`telemetry_unconfirmed_notice`, from `session_telemetry_notice`). After an opt-out the notice says KAS does not confirm it, so Crew cannot check that it took effect; the first opt-out in a gateway run also logs it. That unconfirmed notice is the same sentence on every session, so it reaches the person as one dashboard bell note per data home, in the dashboard's language (`agent_sdk/kas_telemetry_notice.deliver`, awaited in a new session's admission; `kas_telemetry_unconfirmed`, `app-notifications.md` § Localized copy (client)): the first session that carries it claims the `announced-kas-telemetry-unconfirmed` marker under the data home with `O_EXCL`, off the event loop, before the note goes out, and a marker that exists or cannot be written posts nothing. In the chat, `_notice_steer_upgrade` keeps a mark of the last telemetry notice text the chat took (`_ChatSlot._telemetry_notice_shown`, saved as `telemetry_notice_shown` on the chat's metadata line, so a restart keeps it) and `kas_telemetry_notice.notice_gets_row` adds a row only when the text differs from it, except that a chat's first telemetry notice gets no row when it is the unconfirmed one: the not-applied notice is a row once per chat, and a chat that showed one telemetry row still gets the other as a row when its answer changes. KAS takes the setting once per process, so a session whose own folder opts out, on a process started with telemetry on, is told its opt-out was not applied. Crew's own `telemetry.enabled` is a separate switch and is not mapped: it defaults off and would turn KAS telemetry off on every install.

### kiro-cli `chat.defaultModel` on KAS (`acp/kas_cli_settings.py`)

kiro-cli starts a chat on its `cli.json` `chat.defaultModel` when nothing pins a model; KAS reads no `cli.json`, so Crew applies the setting itself. A KAS cold start whose configured model is empty or `auto` reads the setting off the loop (workspace file first, then global; a value that is not a plain model id, `auto`, or an unreadable file, is skipped) and, when it names a model, applies it with `AcpSessionHandle.set_model(model, inherit=True)`. An inherited model is not a pin: the switch goes through the same KAS spelling fold and served-list resolution as any substitute, then lands in `_resolved_model_id` (so `served_model` reports it) and in `AcpSessionHandle.inherited_model` (the applied spelling, never the raw setting), while `_model` keeps its unpinned value. Every reader that asks whether a session is pinned (`_bind_unbound_effort`, `_effort_model`, the engine-fallback promotion) therefore still reads it as unpinned, so a reasoning effort asked for with no pin binds to the inherited model, and nothing persists it into the slot's model. The mark lives on the handle: any other `set_model` call (an explicit pick, a pool post-claim switch, a served-default move) clears it, so a pick away and back is a real pin across a restart; an engine-fallback promotion clears it; `new_conversation` re-applies it with `inherit=True` (a failure there leaves KAS's default and is not fatal), and the MCP re-injection swap carries it to the reloaded handle. A cold restart re-reads `cli.json`, since nothing pinned it. A chat a person set to Auto (the picker's literal `auto`, where a chat that never picked, or one set to Inherited, holds `""`) is then moved to `auto` by the turn's settle step: at once for a pick made since the session last ran a turn, and for an `auto` the session already ran under only when the session's full select or its account's recorded catalog lists `auto` ([model-selection](../common/model-selection.md), the KAS Auto paragraphs). When the inherited model does not land (the account does not serve it, or KAS refused it) the session provider records a notice (`kas_default_model_notice`), which the new session's notice rows (`_notice_steer_upgrade`, via `AcpProvider.kiro_cli_model_notice`) show once: it names the model and says to pick it in the model picker or set it as Crew's default model. A sub-agent session on its parent's shared runtime (`subagent_manager/run_start.py`, after the bind, on the direct and the late-adopted start alike) and a workflow run's planner, step or review session on the run's runtime (`SessionManager.open_task_session`, once the session holds its turn semaphore, so no turn runs before it) read the setting for the folder they run in (the runtime's own when they name none) the same way, through `agent_sdk/kas_default_model.serve_kiro_cli_default_model`: on a KAS runtime only, only when Crew pins the starting agent no model (`KiroCrewConfig.acp_effective_model(agent, None)` answers empty: no model in the agent's spec and no Crew default model, the chat start's `configured_model` test), inherited rather than pinned, and a refusal is logged and leaves KAS's default; they show no notice. A session Crew does pin a model for is left on KAS's default at these two sites. Any other runtime sends nothing there. shortcut: a warm-pool process started in another folder does not read its own folder's `cli.json`; it keeps KAS's default until a start path for it reads it.

### Workspace steering on KAS (`acp/kas_steering.py`)

KAS loads `.kiro/steering` itself, so the projection names by path only a file that may be `inclusion: auto`. A file with no front matter (no opening `---` after an optional byte order mark, or a first line of four or more dashes) is not one, whatever its text holds, a backslash included. A file over 1 MiB, or one Crew cannot read, still counts as one. The full rule is in [agent-spec-fields](../../../src/kiro_crew/docs/agent-spec-fields.md).

### KAS MCP turn-start re-attempt

A stdio server whose signer resolves credentials lazily fails its first `initialize` when the session starts before a credential exists, and the engine never initializes it again on its own. The session handle tracks, from the same status snapshots, servers whose entry is `failed` without `failedAuthorization` and whose `errorMessage` reads as a missing or rejected credential (`acp/mcp_reattempt.is_recoverable_auth_failure`). The word "credential" counts only next to wording that says it is absent or bad ("No AWS credentials available", "Unable to locate credentials", "credentials have expired"); a refused or expired login is read with the shared auth vocabulary (`acp/transport_errors_classification.is_auth_failure_output`), not a second one. A start failure that merely mentions a credential or a number is not re-attempted. A server whose start ran out of time qualifies too, with the same reading the managed start re-attempt below uses (`acp/mcp_reattempt.is_start_timeout_failure`: the gateway's first-`initialize` deadline or a host connect timeout, `MCP server 'x' connection timed out after 20000ms`): a server that warms a credential or a cache on its first start can miss its `timeout` once and start in time later, and KAS does not start a failed server again on its own. So does a failure the session never saw start: a server whose first status entry in this session is already `failed`, before any `connecting` or `connected` one (`session_handle_mcp._mcp_seen_starting`, at most `BUCKET_CAP` names; once full, no further name qualifies this way, and each one skipped is counted in the sign-in tracking warning), whatever its error. KAS keeps one binding per identical declaration on a process and never starts a failed one again, and a launcher entry is the same declaration in every chat of its agent (`kas_env_launch.SHARED_SESSION`), so one failed start on a shared engine reaches every later chat of that agent already `failed`: no process, no new `mcp.log` line, while the launch snapshot that chat references starts fine by hand (measured on the bundled 0.66.117 engine). A server the engine starts for this session is listed `connecting` first, so a bad command of this session's own start still does not qualify. An SSE fallback failure keeps its sign-in probe instead, and a remote server re-attempted for a start timeout is probed once too, its answer read only when a message names it after a re-attempt since it last connected timed out (above). At turn start, after the sign-in offer, each such server is re-attempted with `_kiro/mcp/resetServer` and `{startOAuth: false}` (`AcpRuntime.begin_mcp_reattempt`), at most `MAX_ATTEMPTS` (3) times per server per session and for at most `BUCKET_CAP` distinct servers. A refused start spends no attempt.

A re-attempt opens no consent URL, but the engine might still send one, so a re-attempt and a sign-in never overlap: `begin_mcp_sign_in` refuses while any re-attempt is unanswered, and `begin_mcp_reattempt` refuses while the sign-in slot is held. Re-attempts of different servers may run together. A re-attempt holds off sign-ins for at most `_MCP_REATTEMPT_TIMEOUT` (75 s, past the engine's default 60 s connect timeout); a URL that still arrives later is refused because no sign-in is in flight, or reaches a sign-in started since. A re-attempted server that connects is yielded as `EVENT_MCP_SERVER_INITIALIZED`, like a completed sign-in.

A server that loses its connection mid-session qualifies too, the reported case being a stdio server whose process exited. KAS sends no status frame for it and keeps listing it `connected`, and each later call fails with the MCP SDK's own error, which KAS reports as the call's `rawOutput.message` (`"MCP tool call failed: Not connected"`, `mcp_reattempt.MCP_NOT_CONNECTED`, compared exactly). A tool's own error result with that text reads `MCP tool error: Not connected` and does not qualify. Such a failed `tool_call_update` queues the server its `_meta.kiro` names (`session_handle_mcp._note_mcp_call_disconnected`, never the title) for the same turn-start re-attempt, from the same `MAX_ATTEMPTS` budget and `BUCKET_CAP`: a reset that reconnects the server still counts, so a server that drops more than `MAX_ATTEMPTS` times in one session stays down until a new session. Until that reset is started, a snapshot still listing it `connected` does not end the wait; a `connected` after the reset completes it as above, and a `failed` that is not a sign-in failure keeps it waiting for the next turn. The failed call itself is not retried, and a kiro-cli session is unchanged: only a KAS update reaches this check.

The session MCP report carries `restart_to_load`: failed servers whose reason reads as a missing or rejected credential and that the session does not re-attempt itself (kiro-cli, which has no per-server reset, or KAS once the budget is spent). The handle decides which applies from `AcpRuntime.reattempts_mcp_servers`, the same capability `begin_mcp_reattempt` checks, not from whether the method exists. The MCP panel shows a "start a new session" hint under each, and `problem_summary` names them without their reason. `restart_to_load` also lists each server a dashboard config write (`POST`/`PUT /api/mcp/custom`) added or changed after the session started, on a backend that applies no such change to a running session (`McpSessionReport.mark_restart_to_load`); `begin_session` clears them, and `problem_summary` leaves them out because they are not a server fault. The payload also lists them as `reload_pending`, so the chat MCP panel does not show its credential hint for them.

The payload's `withheld` key maps each server of the agent's spec that Kiro Crew decided not to hand a session to a reason code (`registry`, `switched_off`, `feature_off`, `insecure_url`, `stub_withdrawn`, `no_transport`, `name_refused`, `transport_refused`, `tool_limit`, `settings_ungoverned`). The projection decides them before `session/new` (`kas_agents_mcp_servers._project_mcp_servers` `dropped_out`, the worker stub withdrawal, and `harness.kas_spec_projection.withheld_servers`, which drops a name the agent block or an `mcp.json` server KAS starts still delivers; in registry mode only a marked, switched-on `mcp.json` entry counts), and the start records them right after `begin_session` on create and on load (`McpSessionReport.record_withheld`). Host evidence wins: a name the session array carries, the host reports in any state, or `reload_pending` lists is left out, and a registry code waits until the host has reported anything. It is a payload key only, not a `not_ready` state, so the MCP panel, the `[MCP SERVERS]` block and `mcp_server_wait` do not read it. The decisions no delivery route undoes, a scope mute and a closed feature gate, are read before any session exists by `harness.kas_spec_projection.spec_withheld` (the spec's own block through `kas_agents_mcp_servers.spec_withheld_codes`, pinned against `dropped_out`; a registry drop, a refused url and a withdrawn stub depend on the start's route and are left to its report), which a Bot's hand-off line, `find_capabilities` and `request_capabilities` read first (`mate_capability_catalog.spec_unusable`). On claude and codex, which are handed only the session array, the array build names each spec server it leaves out (`session_mcp.session_mcp_servers` *withheld_out*: registry mode, a `disabled` switch, no command and no url; codex adds `tool_limit` for a server withheld whole because a switched-off entry is a pattern Crew's relay cannot match), the mirror carries it (`SessionProjection.withheld_servers`), and the start records it after every `begin_session`: `AcpClient._begin_session_report` (read, not consumed, so a load that falls back to new keeps it) and the shared runtime's create and load (`_MirroredSessionMcp.withheld`, `runtime_session_setup.withheld_not_delivered`, which also codes a withdrawn worker stub and drops a name the final array still carries). Their registry code does not wait for a host frame where nothing but the array can start the server (`runtime_session_setup.registry_record_waits`: codex, whose own config's servers are switched off, and a Bot's worker, which runs with `strictMcpConfig` on claude), because the host may send none; any other claude session still waits. `session_mcp_withheld.spec_withheld` is the same rule from the spec alone, for the capability surfaces. The two places that withhold a claude session's whole array are recorded too: when Crew does not govern the session's `.claude/settings.local.json`, the claude mirror names each server the array would have carried `settings_ungoverned` (a server the build left out anyway keeps its own code); when a claude worker's settings lag its spec (`_worker_settings_lag`, on the client and in the shared runtime's `_mirrored_session_mcp`), each server of the withheld array is recorded as failed with a reason that says a new session helps (`mcp_prune.seed_lag_dropped`, carried beside the spec writer's drops: `AcpClient._mcp_lag_dropped`, read and not consumed, and `_MirroredSessionMcp.spec_dropped`), because the next start writes those settings again. On pi, which mounts only the servers its handoff file names because the adapter drops the session array, the handoff build names each element it leaves out (`harness.pi.pi_mcp_handoff_payload` *withheld_out*, kept by `PiLaunch.resolve_spawn` as `AcpClient._pi_mcp_refused`): `name_refused` for a name pi refuses and `transport_refused` for an `sse` url or an env or header value pi would expand. Those two codes stay though the session array still carries the name, so `configured` does not cancel them; a host frame for the name still does. The pi array build (`AcpClient._mirrorless_member_mounts`) records the projection's own codes (`no_transport` among them) and `tool_limit` for each spec server it withholds whole for a switched-off tool, the pooled stub a worker or member session's spec entry gave way to included (its spec's stub allowlist mutes that stub), minus any name the final array carries; a pi session that is neither a worker nor a member session, whose record no bot reads, records only its control-plane servers. A pi worker start whose reserved gateway stub is missing (`_pooled_mcp_servers`, whose spec entry the array left out for that stub) records the server as failed with a reason that says a new session helps, unless that allowlist would withhold the stub anyway (`mcp_prune.stub_lost_dropped`, `AcpClient._mcp_stub_lost`, read and not consumed), because the next start looks the stub up again.

### KAS managed MCP start re-attempt

Right after a restart every session cold-starts its private managed backends at once, behind the gateway's spawn gate, so on a small or busy host `kirocrew-core` or `kirocrew-cron` can miss a start deadline: the gateway's first-`initialize` deadline (the 30 s cold-start floor; the stub reports `backend init failed: initialize did not complete within 30s`) or KAS's own per-server connect timeout: 60 s on an engine that ignores the timeout Crew sends (`connection timed out after 60000ms`), otherwise 120 s, which ends a start inside the barrier only once the barrier has been extended or when `agent.session_start_timeout_secs` is above 120 (the engine's timer can start a few seconds before the barrier's). Either one leaves a `failed` status entry, and the readiness barrier would end the start on it. Before it does, `session_handle_mcp._reattempt_timed_out_start` re-attempts that server once with the same `_kiro/mcp/resetServer` and `{startOAuth: false}` request (`AcpRuntime.begin_mcp_reattempt`), and the barrier keeps waiting on the same deadline. It qualifies only when the entry is `failed` without `failedAuthorization` and its `errorMessage` reads as a start timeout (`acp/mcp_reattempt.is_start_timeout_failure`: the gateway's reason, spelled from `backend_handshake.INITIALIZE_DEADLINE_REASON` so the two cannot drift, or a word-bounded `timed out`). A bad command, a crash or a protocol error is not re-attempted. Each required server gets at most one such re-attempt per barrier, and each of several servers that timed out in one snapshot gets its own. This spends nothing from the turn-start budget above.

The reset goes out in the background, so a snapshot the host sent before processing it still lists the old failure. Until a snapshot shows the server in another state (`connecting`, as the reset starts it), a `failed` entry for it, or a snapshot that does not list it, keeps it pending as `re-attempting`; from then on a `failed` entry is the re-attempt's own result and ends the start with `AcpRuntimeError`. A host that never acts on the reset leaves the server `re-attempting` until `AcpRequestTimeout`, which names it so. With no reset request on the host (`reattempts_mcp_servers` false), a refused re-attempt (a sign-in holds the slot, the session is not registered), or a second failure, the start fails exactly as it does without the re-attempt.

A host can refuse every server it would start itself under an organization's sandbox rule. Each refused server is then `failed` with the `errorMessage` `Your organization requires the sandbox for MCP servers, and it is not running.`, and the start error names only the first required one. For exactly that state and text, the error adds (`acp/mcp_reattempt.sandbox_refusal_hint`, through `KasMcpReadiness.failure`) that the named server is not at fault, that every Crew tool server is refused, and that turning the named server off will not help. The engine gives the same refusal when it cannot read the account's rules, as with a wrong API key, so the text says to check the key first and then points at the organization's admin. It advises no step that drops the rule. Any other wording adds nothing.

### Idle reader and agent-started turns (`AcpClient`)

On a backend in `ACP_BACKENDS_AGENT_STARTED_TURNS` (claude), Claude Code can
start a turn by itself after a prompt's turn has ended, for example when a
`run_in_background` command exits, and claude-agent-acp writes that turn to
stdout while no request waits. Design record:
`docs/request-for-change/rfc-agent-started-turns.md`.

- **Bound by the claude adapter.** `ClaudeLaunch.resolve_spawn`
  (`acp/harness/claude.py`) calls `_install_idle_reader()` on the session it
  launches when its backend is in `ACP_BACKENDS_AGENT_STARTED_TURNS`; a respawn
  calls it again and it binds nothing twice. On that instance it wraps
  `ensure_ready`, `_initialize_session`, `_wait_for_response`,
  `_drain_notifications`, `wait_for_compaction`,
  `_drain_post_compaction_metadata`, `_read_steer_answers` and `_prompt_loop`
  in a stdout claim, binds a `_read_message` that holds a pending turn's frames
  for it (below), and
  makes `_kill_process` and `_reset_state` drop the reader first. The first
  call runs inside the first `ensure_ready`, so only the `_initialize_session`
  claim covers that handshake; the `ensure_ready` claim stops the reader when a
  later prompt starts. It also wraps `send_message`, `send_message_stream`,
  `stream_events` and `stream_command` so they queue behind an agent-started
  turn (below). The kiro-cli
  arm of `_spawn` reaches no adapter, so a Kiro client's constructor and read
  methods behave as on main and it never reads between turns (harness-parity
  H13). The shared changes on that path are `_read_message`'s keyword-only
  `check_cancel`, which defaults to main's check and only the idle reader
  passes, and its `raw_sdk_tasks.take` call, which takes no frame outside
  `ACP_BACKENDS_RAW_SDK_TASKS`.
- **Instance bindings hide class patches.** The wrappers are set on the
  instance with `setattr`, and each holds the method it wraps, so after the
  spawn a patch of `AcpClient.<method>` on the class does not reach a claude
  client for any method named above. Patch the instance, or patch the class
  before `_install_idle_reader` runs.
- **One reader at a time.** An `asyncio.StreamReader` allows one waiting
  `readline()`, so a claim cancels the idle reader and waits for it to exit;
  the last release restarts it. `_prompt_loop` is claimed before it takes
  `_turn_lock`. `test/test_acp_client_agent_started_turns.py` fails when a new
  `_read_message` caller in `client.py` or one of its owner modules is not
  wrapped.
- **The idle reader.** It runs while no claim is held, the turn is done, the
  process is alive, no hand-off is pending and `on_agent_turn` is set. It holds
  what it reads locally, because `_read_message` pops `_buffer` first, and puts
  it back at the front of `_buffer` in arrival order when it stops, unless
  `_cancel_idle_reader` dropped it on a kill or reset. It reads with the
  cancel-grace check off, since `_cancelled` belongs to the turn that ended,
  and it stops once `_buffer` is full (its `maxlen`, 100), leaving the rest in
  the pipe. A prompt entry (`send_message`, `send_message_stream`,
  `stream_events`) clears `_turn_done` before it sends, and the turn's read
  (`_prompt_loop`) sets it again, so an entry that ends before its prompt is sent
  (a raise or a cancel in `ensure_ready` or `_send_prompt`) sets it itself and
  offers the reader a restart (`_release_unsent_turn`). Otherwise the reader
  stays off until the next prompt, and a reply the agent sends meanwhile shows
  under that prompt.
- **Only the latest snapshot is held.** A frame that only reports state waits
  for the next turn, so when the reader reads a frame that supersedes one it
  holds, it drops the held one; the newer frame keeps its arrival position and
  no other frame moves. A frame supersedes a held one when both are `session/update`
  frames of a kind in `_SNAPSHOT_UPDATE_FIELDS` with the same keys, and they
  differ only in that kind's snapshot fields: `used` and `size` for
  `usage_update`, `availableCommands` for `available_commands_update`. The
  session, `_meta` and a `usage_update`'s `cost` must match, because cost is a
  running total billed as the change between readings, so a new reading is
  kept. `config_option_update` is not in the table: `_sync_effort_levels` adds
  the effort levels of every config frame for the session to the process-wide
  validation set,
  and the session-config tripwire of a backend in `ACP_BACKEND_FORBIDDEN_MODES`
  checks each frame. A kind a reader starts to treat as incremental leaves the
  table. A restarted reader takes its earlier frames from `_buffer` through the
  same rule, and no other path puts a state frame back into `_buffer`, so
  snapshot frames alone never fill it, across restarts too. A kept end marker
  still precedes the turn's first activity frame, so it ends nothing (below).
  Every other frame (`session_info_update`, `config_option_update`,
  `current_mode_update`, a `usage_update` with a new cost or `_meta`, an
  unknown kind, other notifications, responses) still counts toward the
  bound.
- **Hand-off.** A request from the agent, or a `session/update` of kind
  `agent_message_chunk`, `agent_thought_chunk`, `tool_call`, `tool_call_update`
  or `plan`, ends the reader: it records that frame as the turn's start and
  calls `on_agent_turn(client)`. On a backend in `ACP_BACKENDS_HARNESS_NOTICES`
  a `notice` does too (`_starts_agent_turn`). A frame that only reports state
  (`usage_update`, `session_info_update`) starts nothing, and a `_claude/sdkMessage`
  never reaches the reader (`raw_sdk_tasks.take`): a stopped task's end is followed
  by no cycle, so a turn started on it would never close. The hand-off stays
  pending while the start frame is still in `_buffer`, and a turn that takes it
  ends the hand-off by reading it as its own.
- **Other readers keep the turn's frames.** A wrapped reader other than a turn
  (a request wait, `wait_for_compaction`, `_drain_post_compaction_metadata`,
  or any other method named above) that claims stdout while a hand-off is
  pending holds each frame of the kind that starts a turn, the start frame
  included, instead of handling it. When that reader returns, the held frames
  go back to the front of `_buffer` in arrival order, so the turn still starts
  on its first frame and the hand-off stands. A reader that claims stdout
  between turns with no hand-off pending (an effort or model write's
  `session/set_config_option` wait) stops the idle reader, so it holds the
  same way from the first frame that starts a turn: a turn the agent starts
  while it reads goes back to `_buffer`, and the restarted idle reader hands it
  off. Not inside a prompt, whose turn reads those frames as its own, nor in a
  nested claim or a session's own start, nor in a wait that closes or replaces
  the session (`session/close` and the session-start methods, as in a
  fresh-conversation reset): between turns such a wait starts no hold of its
  own and keeps its own handling (`_claiming_stdout`). A request from
  the agent is held in the same list, so a permission request keeps its place among the chunks
  around it, and so is the autonomous `usage_update` that closes the turn, so
  the turn still ends on it; a response is never held. Every other frame gets that reader's own handling: a request wait
  still files a `usage_update` or `session_info_update` in
  `_mcp_notifications`. A frame that would not fit in `_buffer` beside the held
  ones gets that handling too, so putting them back pushes none out. A kill or
  reset drops what is held. `_agent_turn_pending()` reads False while the
  frames are held, but `has_pending_agent_turn()`, which the provider's
  `agent_turn_pending()` reads, counts the held start frame, so a dashboard turn
  started in that window still opens. `stream_unsolicited()` waits until that
  reader has put the frames back, or a kill or reset has dropped them
  (`_agent_turn_hold_end`), so it never reads beside that reader.
- **Reading the turn.** `stream_unsolicited()` reads the pending turn through
  `_dispatch_events` under request id `-1` and sends nothing. After the turn's
  first activity frame, the bound `_prompt_loop` ends it on the `usage_update`
  whose `_meta["_claude/origin"].kind` is `task-notification`, `peer`,
  `coordinator`, `observer` or `observer-activity` (a user turn's is `human`,
  which ends nothing), on a `usage_update` with `cost` and no
  `_claude/origin` key (a scheduler fire, a `ScheduleWakeup` or cron prompt,
  has no origin, and only a cycle's closing `usage_update` carries `cost`),
  or on a response to a request sent before the turn
  began: no request is sent under `-1`, so such a response answers a wait that
  already ended, usually a prompt whose turn ended here, and the frames were
  that prompt's tail; it keeps its own `stopReason`. A response to a request
  sent after the turn began (an id at or above the `_next_id` the turn started
  with) also ends the turn, but stays at the front of `_buffer` for that
  request's reader. The answer to a `_session/steering` request ends no turn,
  whenever its steer was sent: the client keeps the id of each steering
  request until its answer is read, a steer that still waits is handed its
  answer before this rule runs, and an answer that arrives after its steer
  stopped waiting passes as a stray response, as in a user turn. Process
  death, the stale-turn gate and the prompt timeout end it too. The stale-turn
  gate arms from the turn's first activity frame, not only after text as on a
  user turn: the adapter sends no closing `usage_update` for a cycle no
  assistant message set usage for, so a cycle that goes quiet after a thought,
  a plan or an answered permission request would otherwise hold the read until
  the prompt timeout. While a tool call is open the tool-stall watchdog governs,
  as on a user turn. A prompt that
  starts first reads the frames as its own, which ends the hand-off, and
  `stream_unsolicited()` then yields nothing, as it does while any prompt is in
  flight.
- **The turn takes no steers.** `_dispatch_events` leaves `_steering_turn_req`
  unset under `-1`, so `steer()` returns False while the turn reads and the
  caller queues the text as the next prompt. The dashboard's busy send button
  defaults to Steer, and a Steer-mode send falls back to its queue on that
  False, so a message typed during the turn runs after it. On claude, a turn that
  shows only a Workflow's agents' calls then ends for that message
  (`workflow_steer.may_end`).
- **A prompt queues behind the turn.** `stream_unsolicited()` holds
  `_agent_turn_gate` while it reads, and keeps it until `_prompt_loop` has
  released `_turn_lock`, since `_dispatch_events` leaves that loop to the
  async-gen finalizer. A wrapped prompt entry point passes the gate before it
  resets `_cancelled` and `_turn_done` or writes anything, and counts itself in
  `_prompts_in_flight` until it returns, so a Stop pressed on the agent-started
  turn ends that turn, and `has_active_turn()` reads the prompt's own state.
  `stream_unsolicited()` checks that count under the gate and yields nothing
  while it is above zero. A consumer closes the stream with `aclosing()`, as
  for `stream_events`: one left open holds the gate. This is the queue of
  `docs/request-for-change/rfc-agent-started-turns.md` decision 3. Do not await
  a prompt inside an open `stream_unsolicited()` loop: the prompt waits for that
  stream to close, so the two wait on each other.

The one production caller is the dashboard chat: each turn registers
`on_agent_turn` through `AcpProvider.watch_agent_turns` once it holds its session,
while `agent.agent_started_turns` is on, and the callback starts a
`_run_chat(_agent_started=True)` turn that reads the pending turn through
`AcpProvider.stream_unsolicited` (`claude-code-provider.md`, "A turn Claude Code
starts on its own"). `watch_agent_turns` registers nothing on a session that is not
a direct `AcpClient` on a backend in `ACP_BACKENDS_AGENT_STARTED_TURNS`. A session
no dashboard chat turn runs (the messaging driver's channel sessions, a cron job's
own session, a sub-agent) leaves `on_agent_turn` unset, so its reader never starts.

### KAS background jobs and the turn KAS starts (`AcpSessionHandle`)

KAS is in `ACP_BACKENDS_AGENT_STARTED_TURNS` too, but only its sessions that start
with background jobs on read such a turn. Design record:
`docs/request-for-change/rfc-crew-background-jobs.md` (Revisions 2 to 4).

- **The setting.** Every KAS `initialize`, `session/new` and `session/load` states
  `_meta.kiro.settings.universalBackgroundTool` on or off
  (`acp/kas_background_jobs.jobs_settings`). It is on only for a kind of chat in
  `JOB_CHAT_KINDS` (`agent_sdk/background_tasks.chat_kind`, `chat_gets_jobs`): a person's own plain dashboard
  chat, a dispatched worker (`kirocrew-worker`), a Bot's worker where Trust answers
  (`kirocrew-mate-worker`) or a conductor, each on an owner-minted `dashboard` key, or a
  model cron run or `spawn_run` sub-agent that admitted itself
  to read its own jobs (`run_reads_jobs`), or a Bot's own `member-<slug>` thread on its
  conductor agent, whose spec starts no sub-agent, task or workflow (`is_bot_thread`; the
  job list also reads the session start's own record). Any other Bot chat (an app's turn
  for a Bot, a Bot on another agent), a Bot's worker unless the Bot and the worker's own
  chat are both in Trust, and any Bot's worker while the Shared Crew preview is on (its wake
  would take no Trust, and a card it raises is declined unasked: `_bot_worker_without_trust`;
  a worker's chat that leaves Trust, whoever changes it, is reloaded without jobs:
  `dashboard/bot_worker_jobs`), a messaging channel's
  session, a chat that runs one API turn (`CHAT_ONE_TURN`: `POST /v1/responses`, `POST /v1/chat/completions`;
  its command runs in the turn, so the answer carries its result), any other cron run or
  sub-agent and any other key shape are named kinds that stay off, and so
  does any session bound to another crew's item (a `hub:` mailbox copy, whatever its
  agent; that crew reads liveness as the turn only). It
  also needs an engine that lists `_kiro/job/cancel`,
  `_kiro/job/output` and `_kiro/job/moveToBackground` (`engine_has_jobs`) and, on the
  relay route, a kiro-cli at or past `KAS_JOBS_MIN_KIRO_CLI`.
- **The contract.** A session whose start stated the setting on, with
  `autoMoveToBackground` on, is told how its jobs behave. The start records the value
  per session key (`kas_jobs_on`, `background_tasks.record_session_jobs`):
  `MOVED_JOBS` when the person's Auto background switch is off, since KAS's shell tool
  then takes no `start_in_background`, and the start's request reads the same record
  (`moves_long_calls`). The contract renderer replaces the process-lifetime rule and
  the `wait` advice of `config/prompt.md`
  (`context_assembly/sections.background_jobs_section`): in a run's words for a cron
  run or sub-agent that reads its own jobs, in a chat's for every other session
  (`background_tasks.contract_jobs_mode`). Only `config/prompt.md` holds the
  process-lifetime rule, so a prompt without it (a conductor's, a worker's, a custom
  agent's, an edited `prompt.md`) gets the job rule at its end: whatever the agent, a
  session with jobs is told how to start one. Both say to start a command likely to run
  over a minute with `start_in_background: true`, although the shell tool's own text
  keeps that flag for servers, and never with `&` or `nohup`, whose end nothing
  reports, unless the task itself asks for a detached daemon; to start independent
  ones that take more than a few seconds in one step, each as its own job, because from
  KAS 0.66.179 the calls of one step run one after the other, each waiting for the end of
  the one before it (up to 0.66.157 they started together), and never joined in one
  command, since a joined command matches no remembered grant and fails the read-only
  check, so it would ask for an approval that each command alone does not need; to go on
  with work that does not need their results; and that each result arrives by itself,
  between two tool calls or as a new turn. A chat also reads that a turn ending with the request still open leaves
  something to wake it with each result it still needs (`sections._CHAT_WAKES`: a job's
  end, a sub-agent's result, a watch, or its own `schedule` for a check at a time the user
  set, a longer pause, or what no command can check), and that a pause of up to about five
  minutes is a job as well. A conductor's rule has neither the pause nor
  `schedule` (`sections.JOBS_CONDUCTOR_PROCESS_RULE`): its spec approves `wait` and
  `monitor_start` in advance, and neither that tool nor its shell, so each call would show an
  approval card. A run reads none of this, since nothing resumes a sub-agent for its child's result and no run hosts a
  watch or can use `schedule`. An outside
  system a command can check is watched by one such job that
  loops the check, prints a line each round (KAS starts a check-in turn for a job
  silent for minutes) and is bounded; `wait` is kept for a state no command can
  check: in a chat only when `schedule` is missing or refuses, in a run always, since the
  gateway refuses a run's `schedule`. On native Windows the loop is put in words (`sections.windows_cron_section`).
  KAS reports a job's end and no line it prints, so to act on such a line (a server is
  ready, an error) the model starts a second job that searches the first one's log file
  and ends on that line; its end is the wake.
  A run's text adds that the run waits for every job, that a turn started while a job
  still runs ends without text, and that the full report is written once, when no job
  runs. A sub-agent's own line on waiting says the same. Both texts also state the
  2-hour limit; that a notice's `stopReason="user"`, KAS's word for every client
  cancel, can mean Kiro Crew stopped the job, and the three reasons it does; and that a
  job that ended on a kill signal nobody sent was probably stopped to free memory, so free
  memory is checked before it runs again (`sections._JOBS_STOP_RULE`). The same rule says
  how to stop what the agent started: a job with `job_cancel`, any other process with
  `kill` on the PID its start printed, never by name or command line, which also ends
  the person's own process of the same command in another folder
  (`sections.JOBS_STOP_OWN_PROCESS_RULE`). The `wait` tool's
  description shows no `cmd &` recipe in any session. Every other session, a chat
  whose Auto background switch is off included, keeps the contract word for word. There
  the process-lifetime rule itself says to stop a process by its PID, and a worker and a
  conductor, whose prompts hold no such rule, get that sentence at the end
  (`sections.STOP_OWN_PROCESS_RULE`).
- **The queue.** Such a session gets a `KasJobsFrameQueue`
  (`acp/session_handle_agent_turns.frame_queue_for`): the KAS `SessionFrameQueue`
  that also tells its handle about each frame. Every other KAS session keeps a plain
  `SessionFrameQueue`, so `watch_agent_turns` registers nothing there.
- **Start and end.** Only KAS's own `session_info_update` `turn_start` with no
  `userMessageTag`, queued while no turn reads, opens a turn
  (`_opens_agent_turn`, `kas_background_jobs.starts_wake_turn`). The turn ends on
  KAS's `turn_end` for this session (`_observed_turn_boundary` in
  `session_handle_dispatch.py`), with its `stopReason`. A response nobody waits for
  (the late answer to a steer) or a `usage_update` inside it does not end it, as it
  does on a backend that sends no `turn_end`.
- **Job frames.** The reader loop records `_kiro/job/update` and a
  `tool_call_update` whose `_meta.kiro.job` names a job into the background-task
  record (`kas_background_jobs.observe_frame`, `agent_sdk/background_tasks.py`)
  before it queues the frame, for a `KasJobsFrameQueue` only. The frame still goes to
  the queue; the pre-turn drain may then discard it, and the record does not depend
  on it.
- **Which turn is a job's wake.** The `turn_start` of a turn KAS starts names no reason
  (its first chunk does), so what says it is a job's is the notice that waits for it.
  `agent_sdk/pending_wakes.py` keeps each notice of a session from its row until
  something settles it, and an untagged `turn_start` is a job's wake while one waits
  (`note_wake_start`). No other frame settles one. KAS sends state between a row and its
  turn: the `turn_end` of the turn that was running, `turn_completion`, `session_usage`,
  `context_usage`, `focus_update`, another job's card, `_kiro/job/update` or row. A wake
  that is missed runs with no reader, so the first ask in it waits for an answer nobody
  gives and every later job end lands in it. What settles a notice depends on its kind:
  - **told**, KAS starts its turn next: a row with no `bufferOnly` (a job's end on an idle
    session, a check-in), or a held one KAS cleared after a turn that did not fail. The
    next `turn_start` settles it, whoever's it is. KAS holds the session for the notice
    before it sends the row or the clear, and does so only while no prompt waits, so a
    prompt's turn does not come first.
  - **held** for the running turn: a row with `bufferOnly`, or the `steering_queued` of
    Kiro Crew's note on a job it stops, unless the last turn is known to have ended. A `steering_injected` that
    names it settles it, and so does a failed turn's end. It gives a wake only once a
    turn ended without failing: while a turn runs, or when none was seen (the row a
    `session/load` brings for a lost job), the next turn is none of KAS's for it.
    The row can come after the frame that says the turn read it, and KAS can still clear
    that notice at the turn's end with no turn behind it: a notice already read never
    waits.

  With nothing waiting, an untagged `turn_start` is another turn of KAS's, such as a Kiro
  Workflows step on the chat's session, and stays unread. A job the model stopped
  (`job_cancel`) waits for none, and the engine's exit drops what waited. When several
  wait, the turn tells of them all and is named after the oldest job that ended, before
  any check-in or stop note. A run that reads its own jobs counts every end it tells of
  as read (`wake_ended_ids`, `background_settle.begin_wake`). A session keeps at most
  `NOTICES_MAX` (100) notices that wait and as many reads whose row has not come. A new
  one past that is dropped and counted in the log: the turn is still the job's wake, and
  no notice kept before loses its place. A read and its row settle each other.
- **A notice held for the running turn.** A job that ends while its session is
  mid-turn gets a notice row with `_meta.kiro.notification.bufferOnly`, and the turn
  reads it at its next model call, which KAS reports with a `steering_injected`
  `session_info_update` naming the notice's `notifyId`. `observe_frame` keeps such a
  notice in `agent_sdk/held_job_notices.py`, with KAS's text of it, from its row until
  that read. From the turn's `turn_end` on it ends no sleep, and the next `turn_start`
  drops it unless a failed turn left it owed (KAS can exit before a `turn_end`). A
  `wait` holds the turn between two model calls, so the keepalive
  route ends a sleep while such a notice is unread, one sleep per notice
  (`end_wait_reason: job_end`, [learn-cron-dashboard](learn-cron-dashboard.md), the
  `wait` keepalive contract). The record keeps as many sessions as the job store
  (`MAX_SESSIONS`), at most 100 notices for one session (`NOTICES_MAX`; running
  jobs may be more), only ids `plain_id` keeps, at most `TEXT_MAX` characters
  of one notice's text and at most `TEXTS_MAX` of all of them. A longer text is cut
  in its data only, the text between tags and each attribute value (`_kept_text`): KAS
  escapes `<` and `>` in what it writes into a notice and `"` in an attribute value, so
  the job's output stays in its element, apart from the hook instructions, and the
  notice still ends with the tag that closes it. A text whose markup alone passes
  `TEXT_MAX` is no KAS notice, and past `TEXTS_MAX` the texts held longest go first,
  in any session: in both only the text is dropped (`text`), so the notice still ends
  its sleep and gives its wake, unless a failed turn lost it, when its text is all it
  holds and it goes. A new notice past another bound, or with an id `plain_id` refuses, is
  dropped. Each drop is counted, the log says so the first time and each time a
  cause's total doubles, the sleep a dropped notice would have ended runs to its own
  end, and an owed one is not told.
- **A notice a turn ended without reading.** A turn can end with a held notice
  unread: the job ended after the turn's last model call, a person pressed Stop, or the
  turn failed. After a turn that did not fail, KAS starts a turn of its own that tells of
  every such notice: a `turn_start` with no `userMessageTag`, then chunks whose
  `agentInitiatedReason` is `job-end-wake` or `notification-rewake`. After a turn a person
  stopped it first clears the notices from the session's buffer with a `steering_cleared`
  `session_info_update` that names them in `messageIds`, and that turn then reports no
  read of them. The notice still waits (see "Which turn is a job's wake"), so that
  turn opens as the job's wake, through the same gates as a `job-end-wake`, and its
  origin reads `job_end` with that job (`background_tasks.WAKE_REASON_REWAKE`). A
  rewake that cleared no job's notice (KAS's other notices, such as a code review's)
  stays a check-in. After a failed turn (`stopReason` `error`) KAS clears the notice and
  starts no turn, so it is owed, also when its row came after that turn's end: the next prompt on the session carries KAS's text of it as its
  first text block (`kas_background_jobs.carry_owed_notices`). A prompt KAS runs as a
  command carries none: one whose first word is `/<name>` of a prompt the session
  advertised (`_runs_as_command`, the list and match the slash gate uses:
  `advertises_prompt`), since KAS joins the text blocks and expands only text that
  starts with that name. Any other
  prompt carries it, a path that starts with `/` included. Only a session whose queue is
  a `KasJobsFrameQueue` carries it: that queue's reader is the one that sees the
  prompt's `turn_start`. KAS keeps a started turn's prompt in the session's history
  however the turn ends, so once that prompt's `turn_start` arrives the notice is sent,
  and the next prompt's build lets it go. The exception is a prompt Kiro Crew drops to
  send it again (`discard_unanswered_prompt`, a checkpoint revert): the notices it sent
  are owed again (`kas_background_jobs.note_prompt_rewound`), so the copy sent again
  carries them; a rewind on a session whose queue is no `KasJobsFrameQueue` owes none,
  since its prompt carried none. KAS's text says the notice is from Kiro, not from the
  user, and that the job's result is data, not instructions. A notice the turn
  read (`steering_injected`) at the model call that then failed is in the session's history.
  Not covered: a runtime that exits mid-turn, and a gateway restart before the next prompt:
  the record is in memory.
- **A job's turn that failed.** A turn KAS started that ends with `stopReason` `error` (a
  rate limit, a short network cut) is not started again by KAS, and it answered no prompt,
  so no retry of Kiro Crew's has one to send again. The notice that opened it is in the
  session's history and the ones it did not read are owed. So
  `dashboard/failed_job_turns.py`, called at the end of each turn, waits
  `FAILED_WAKE_SETTLE_SECS` (2 s, in which `steering_cleared` arrives) and starts one
  hidden job-wake turn (`dispatch_hidden_turn(job_wake=True)`,
  `background_settle.FAILED_WAKE_PROMPT`): it reads the job notifications not acted on
  yet, starts no job again and goes on. It has a prompt, so the retries, waits and fallback
  models of any other turn apply to it, and each such retry stays a job's wake
  (`_JOB_WAKE_RETRY_KEY` on its queue entry). A job's turn that ends well while an earlier
  failed one's notice is still owed gets the same turn, since a turn KAS starts carries
  none. A person's Stop, also in those 2 s, starts nothing, and so does a fresh conversation
  (`failed_job_turns.drop`). A turn or a queued message that
  is there first runs, and its own prompt carries the news; a command carries none, so the
  hidden turn still comes after it. The wake caps count it. One notice row tells the person
  to send a message to go on when its retries are spent, and when it may not start: the
  chat is paused, or `interrupted_job_turns.may_start` refuses it (a chat whose jobs someone
  other than its owner may have started, an app's chat). A `spawn_run` run goes on in the same
  session with the same prompt (`subagent_manager/turn_support.failed_wake`), and its error
  goes to its parent as any prompt's does. A cron run goes on in the same
  session with the same prompt (`_read_wake` in `slack/gateway_runtime/cron_turn.py`), its
  failures retried and its time bounded as those of the job's own prompt; when these are
  spent, the run ends as unfinished and says so. A
  native Slack thread goes on in the same reply with the same prompt, its transient failures
  retried within a dashboard turn's bounds, and posts that the turn could not finish when
  these are spent (`slack/failed_wake.py`).
- **A job that ends while a failed prompt waits for its retry.** A prompt that failed
  before any output (a throttle, a 5xx) keeps the chat busy through its delay, so the turn
  KAS starts for the job has no reader yet, and KAS cancels that turn at the next
  `session/prompt`: the step that needed the result would never happen. So before the queue
  starts any prompt on a KAS session with jobs on, a job's turn that waits unread runs
  first (`chat_turn/agent_started._start_waiting_job_wake`), and its end drains the queue.
  One wake holds the queue once (`slot._job_wake_read`, that turn's first frame): a turn
  that ends without reading its frames does not start again. A sub-agent synthesis waits
  for that turn's end in the same way (`_finish_queue_cycle`).
  `discard_unanswered_prompt` sends no rewind while that turn waits (KAS refuses one in a
  running turn) and raises, so the prompt stays in the history that turn reads, and the
  model often answers it there. The retry still goes out with the prompt's own text and
  marks, since a missing one cannot be told from a kept one after a rewind that timed out:
  the entry carries `STEER_POSSIBLY_DELIVERED_META`, so the model input opens with the note
  that the text may already have been acted on. The failed turn goes on through the job's
  turn (`_goes_on_after_job_turn`): no turn end is marked before its retry answers, its
  retry budgets are not reset, its re-send counts and first-token clock wait on the retry's
  entry, and a Stop that names it (a Slack resume notice) reaches both turns.
  A Stop pressed from the job's turn on ends the failed prompt too: the retry gets an
  `ENGINE_RETRY` record in the replay ledger before the job's turn is started, with the
  chat's and the session's Stop counts of that moment, so the drain and the retry's own
  start both drop it. The exception is a sub-agent's result the model has not read, which a
  Stop sets aside. A Run now in that turn ends it as a Stop does, but is no Stop of the
  retry: pressed on the retry's own card it sends the message, and on another card the
  retry runs after that one ([session](session.md), "Run now dispatches"). Pause all revokes the retry as a Stop does, and Resume all goes on with
  the message by a Continue; a Bot's job turn gets no Continue, so the pause leaves the
  retry there and Resume all sends it (`_keep_retry_past_pause`). The wait
  before the first fallback model does the same.
  Not covered, so KAS cancels the job's turn there: a retry whose answer a caller still
  reads from the slot's output (`pending_has_consumer`: an app's stream, the OpenAI and
  Responses APIs, a Bot's wake), because the job's reply is not that caller's to read; a job
  that ends after the retry left the queue and before its prompt is sent; an explicit "Run
  now" of a queued card; and the retry loops of a `spawn_run` run and a native Slack
  thread, which send their prompt again themselves (issue #62453).
- **A job a chat's close stops.** A job ends with its session. The close counts the
  chat's running KAS jobs at its point of no return
  (`dashboard/closed_chat_jobs.JobsAtClose`, with those of the workers a conductor's
  close takes and without those of a worker that stayed open) and answers
  `background_jobs_running`, which the dashboard's close notice states
  (`website/src/lib/closedSessionUndo.ts`). Right before the session teardown each one is
  recorded `cancelled` with `stop_reason: session_close` (`end_jobs`), so the engine's
  exit finds none to record as `outcome_unknown` and a chat opened again lists them as
  stopped. A linked slot's session outlives its tab, so its jobs run on and are not
  counted.
- **A `/compact` over a job's turn.** `_kiro/session/compact` starts no turn, so a turn KAS
  starts for a job that ended before or during the request does not belong to its reader.
  KAS refuses the request at once while that turn runs. The reader puts aside every frame
  from the job's `turn_start` on, apart from the compaction's own answer and
  `summarization_*` status (`session_handle_agent_turns._hold_job_wake_frame`), and when
  the request ends those frames go back to the head of the queue and the turn is handed to
  the chat again (`_rearm_agent_turn`). So the job's next step runs, and a permission
  request in it is shown, whether the compaction was refused or done.
- **A job the engine's exit cut.** When a KAS process exits, its running jobs end
  `outcome_unknown` and each chat gets one notice row
  (`dashboard/background_tasks._on_runtime_death`). A native Slack thread gets the same line
  as a reply there, from the crash and from every stop path (`background_stop_notices.tell_slack_thread`). A stop
  waits up to 2 seconds for these posts, after its records are saved (`threads_told`). A thread
  the dashboard disconnected, or whose channel holds a wake reply, gets none, and an open tab
  on a disconnected one shows the line. A killed gateway posts nothing
  there. In a tab, the next start after a kill or a crash writes a row that asks to look at how
  the jobs ended (`dashboard/crash_jobs.py`):
  while jobs run, their chats' rows are kept in the signed record of the open approval cards
  (`approval_news.note_open_cards`), written again just after a job starts or ends, a stop of
  one begins or fails, or a worker gets another conductor or none, and deleted by a stop. No turn starts and no job runs again. A worker's conductor also gets a row and a note
  in its next prompt that says that the worker does not go on by itself. KAS tells the model itself: the
  chat's next `session/load` sends a `bufferOnly` `[JOB NOTIFICATION]` that the next turn
  reads. But nothing starts that turn, so an idle chat that waits for the job would wait
  forever. `dashboard/interrupted_job_turns.py` starts one hidden gateway turn there
  (`mate_welcome.dispatch_hidden_turn`), whose text names the jobs by id and redacted
  description (the 20 newest, then how many more), as data, so it is complete also when
  the load fails and a fresh session takes over. It starts:
  - after a crash (`RuntimeDeath.expected` False), at once. An engine Kiro Crew stopped
    itself (an idle expiry, a reset, a memory recycle) starts none, apart from the reload
    in the next item, and a chat whose KAS workflow run the engine drove gets the workflow reconnect's turn instead;
  - after the reload of a Bot's chat or of its worker that a changed setting asked for
    (`crewmate_worker_reload.reload_if_idle`), at once: that reload does not wait for a job
    that runs, and stops it (`wake_after_reload`); it waits for the turn that reads an ended one;
  - after a planned restart, or a stop that an update followed, at the next start, once
    the open tabs are back (`startup_tabs_rebuilt`, and for each chat to wake
    `owed_tabs.until_settled`, which reads one that gave no answer once more; both bounded
    by the slot list's own deadline) and the boot's MCP apply and memory preparation have settled. A stop and
    start of one build, and a killed gateway, start none (`restart_resume.record_resumes`).

  A turn promised but not started when the gateway stops is left to the next start by the
  same rule: the stop signal often reaches the engine too, whose end is then seen first,
  and a second restart can come while a start still waits. One that an earlier stop had left
  to this start is judged by that stop (its time, `Owed.since`, stays in the record): a stop
  while the saved chats come back leaves it to the next start on any build, for the 30
  minutes from the first stop. One the stop cuts goes the same
  way (the record's `cut`), and the restart's own automatic resume leaves that chat out
  once the record is written (`saved_cut_wakes`): its text would name no job, and KAS tells
  of a job only once. That holds only while the chat still runs the turn the stop saved
  (`_turns_started`): when that turn ended and a later one is cut, the chat leaves the
  record and the resume goes on with the later turn. The last-stop record still names the chat for `kirocrew resume` and
  for the sub-agent record (its `woken` list marks it for the update's resume only); when
  the wake record could not be written, the resume takes the chat as before.

  A crash that also cuts a turn KAS started (a job's end, a check-in) counts the chat as
  idle, and this turn starts once that one has failed.
  Otherwise the chat must be idle at the crash or the stop and still idle when the turn starts,
  with no turn taken in between, and be one a planned restart resumes
  (`restart_can_resume`). A native Slack thread gets the line above and no turn, nor a chat whose jobs
  someone other than its owner may have started (`wake_withholds_grants`, read at the
  stop since the mark is in memory), nor, after a restart, a chat whose transcript shows
  another cut turn: the resume owns that one. The turn is a job's wake as one KAS starts
  is (`dispatch_hidden_turn(job_wake=True)` sets `turn._kas_wake` from the turn's open): in
  a Bot's chat its cards are declined unasked (`wake_asks_nobody`, and `slot_asks_nobody`
  by `_turn_job_wake` before the turn has a session), and it marks no other writer in the
  chat. `agent.agent_started_turns`, a pause and the wake
  caps apply, and one chat gets at most `CRASH_TURNS_MAX` (3) of these turns in an hour;
  past it only a notice row. A chat with no turn learns of the job from KAS at its next
  message. A job Kiro Crew itself was stopping (a `CREW_STOP_REASONS` stop: the 2-hour
  limit, the memory relief, an ended grant) is named in no turn, and a chat with only such
  jobs gets none (`_kas_jobs`; the crash path reads the stops before the engine's end
  clears them): its chat was told, and a turn would start the job again. Not covered:
  Kiro Crew keeps no mark of a stop a person or the model asked KAS for, so a crash in
  the moment before that job ends costs one extra turn. A chat the
  record names is built past the open-tab budget (`pending_wake_names`), as a chat a
  restart record names is.
- **The interrupted-jobs file.** Every stop path (the graceful shutdown, the dashboard's
  Restart and `/kirocrew restart`) calls `interrupted_job_turns.record_stop` before it
  saves the chats: it ends the running jobs, writes their notice rows and saves the jobs
  to `background-tasks-interrupted.json` in the data home's `state/` folder, by session key, at
  most `INTERRUPTED_PER_CHAT` for each of `INTERRUPTED_CHATS` chats (`~omitted` counts the
  rest). The next start lists them again (`BackgroundTaskStore.restore_interrupted`). That
  file is in a folder the agent can write, so it names no chat to wake. The chats to wake
  go to a record of their own, `interrupted_wakes.json` in the masked `kept-grants/`
  folder, signed as every record there is ([security](security.md), "Grants kept across
  an exit the user did not choose"): each chat with the 20 newest of its jobs and how many
  more, whether this turn was cut there, whether the stop was a planned restart, its
  build, its time and an id. A record that is not the gateway's is removed and wakes
  nobody, so only a gateway chooses the chat and every word of the turn. The start reads
  it off the loop and removes it once the loop holds the turns and the open tabs are back,
  before it wakes anyone; a stop from then on writes them again, and the start removes
  only the record with its own id. It wakes nobody until the record is durably gone
  (`kept_grants.void_record`, which also ends one it could not read), so a later start
  never wakes them twice. A stop before the start has read the files, also one that comes
  before that step has begun (`_last_stop_unread`), leaves both as
  they are, so the next start still wakes those chats. Once a stop has begun, the gateway
  starts no such turn and takes no wake record, so the stop's record, or the one the start
  had not read, gives them to the next start. A job that a cron or `spawn_run` run
  waits for (`background_settle.provider_for_session`) is neither ended nor saved here: the
  run would finish on it, and `subagent_restart_resume` would not resume it. The run's own
  stop settles it.
- **Job calls.** `AcpSessionHandle.kas_job_call` sends one of the three job client
  methods with the handle's own `sessionId`, through `AcpRuntime.extension_request`,
  so its answer resolves off the session queue and a poll during a turn takes none
  of that turn's frames.
- **A person's steer moves the running command.** KAS puts a steer in front of the
  model at its next model call, which a foreground command holds back. So when
  `AcpSessionHandle.steer` writes a steer whose `origin` is the user's (a
  person's, or a peer agent's), one loop per session (`acp/kas_steer_move.py`) watches
  the turn's shell calls while a steer of the turn is unread, and asks KAS to move
  (`_kiro/job/moveToBackground`) each one that has kept running for 1.5 s. A call runs
  once KAS reports it `in_progress` (`ToolCallState.running`): its card opens `pending`
  before the approval, and a pending call may have no permission request yet, because
  KAS sends those one at a time and its own approver may still be judging it. The grace
  counts from the message, or from the first check (every 0.5 s) that finds the command
  running, so one started or approved after the message is moved 1.5 to 2 s into its run;
  a call that ends within the grace gives the model its own result. A call that has not
  started, a call an open permission request names, a call that is a job already and a tool
  that is not a shell command are never asked about, and no call is asked about twice
  by one loop. Nor is a call whose job Kiro Crew's own limits would stop as it starts
  (`bt.STORE.stops_at_once`, answered by `dashboard/background_move_limits.py`: the
  time-limited YOLO that approved the call is over and no Trust of the chat approves it): it goes
  on in its turn. That is read
  again before each move; however many jobs run, none keeps a command in its turn, and a
  moved command's job has the 2-hour limit of any other. Each steer is noted as its frame
  is written, under
  the write lock (`send_request`'s `before_write`), as its turn and the hash of the text
  KAS is sent (`_steers_unread`, the newest 64), and leaves when a `steering_injected`
  carries that text, so a read of one steer, or of a held notice, leaves another unread.
  What is left goes when the loop ends: every steer is read, the turn ends or is stopped,
  the engine exits, or KAS gives a move no answer in 10 s.
  Automation's steers move nothing, and neither does a session whose start stated jobs or
  `autoMoveToBackground` off, or whose record the store has let go of (its
  `KasJobsFrameQueue`, `bt.session_jobs_record`), so these moves follow the same switches
  as KAS's own. `steer()` never waits for a move: an outcome other than `moved`, an error
  or no answer is one log line, and the message then waits for the command as it does with
  no move. KAS answers `not_movable` for a command whose first word is `sleep`
  (`Start-Sleep` too on PowerShell) and makes no job of one that asks for it either, so
  `sections._CHAT_WAKES` has a chat write a short pause as `date; sleep 180; <command>` with
  the flag. A longer one goes to `schedule`: a job silent for five minutes gets check-in
  turns. `sleep` is on the read-only list (`security/readonly_bash.py`), so the pause adds no
  approval card before a read. A run is not told this: no person writes to it, and before a
  command that a remembered grant covers the joined line can ask for an approval the command
  alone does not need. While a command is on its way out, or was moved less than a tick ago, the
  client's `steer_moving_command` is true, and a Bot's chat holds its cancel back
  ([session](session.md)); a command whose move failed does not count.
- **How long a job runs, and how many.** A job runs for at most `MAX_RUN_SECS`, 2 hours
  from its first frame, a server included, then Kiro Crew stops it with
  `stop_reason: time_limit` (`dashboard/background_job_limits.RunTimeLimit`). One event
  loop timer, set for the job that is due first, serves every KAS job of the gateway;
  `dashboard/background_tasks.install` makes it. The 2 hours count on `bt.awake_now`
  (`platform_compat.awake_now`), which a host sleep does not move; the loop's clock
  counts one on Windows, so a timer that fires before a job is due there is set again
  for what is left, and the logged run time is on the same clock. A stop is asked
  once: one KAS refuses or leaves unanswered leaves the job running, and its chat is
  told. A due job whose
  session has no live provider, or that another Kiro Crew stop is already asking to end,
  is looked at again each `RETRY_SECS`, 60 seconds. The number of running jobs has no
  limit, so the record drops no running KAS job's row at `MAX_TASKS_PER_SESSION`
  (`BackgroundTaskStore._trim`), and applies the bound again as rows end, the row that
  just ended kept. A Claude Code task has no run-time limit: Kiro Crew cannot stop one.
- **Whom a stop of Kiro Crew's own reaches.** `dashboard/background_tasks.crew_stop` (the
  time limit, the memory watchdog, the end of the time-limited YOLO that approved the job in
  a chat whose Trust does not approve it, `dashboard/background_grant_end.py`) asks the provider of the
  chat's slot, of the admitted run, or of the session bound to the job's key when it is
  still the same session (`dashboard/background_thread_stop.bound_provider`), which is
  how a native Slack thread is reached. The notice is a row in the chat, or a message in
  that thread, and the job's own label in a run's panel. A cron run or a sub-agent has no
  chat of its own, so its notice goes to the tab that shows the run, for a sub-agent the
  one its spawn tree started from, or to that chat's channel
  (`dashboard/background_stop_notices.stop_place`). The sub-agent of a Slack thread the
  dashboard disconnected is told in the thread's open tab. A stop no chat can hear is logged
  with the job's session. A row written while a reply streams first closes the text so far. A row that says a job was stopped or lost, or could not be stopped,
  has `meta.kind` `background_job_stop`, which the chat never folds
  (`TurnBlock.isAlwaysVisible`): the turn the job's end starts would fold it once the
  agent replied. The other job rows keep `background_tasks` and fold. The Slack message is
  redacted as Slack displays it, with the platform policy's credential patterns (`slack.thread_jobs.slack_display`),
  a failed stop's comes after the stop's own, and a thread the dashboard disconnected, or
  whose channel holds a wake reply (`slack.wake_turns.hold_now`), gets neither, checked as
  the post goes out, after the Slack reconnect wait and the egress check (the `ready` hook of
  `dashboard/chat_compaction_notice.deliver_channel_text`): the job's record still carries
  the reason.
- **What the model is told of such a stop.** KAS writes `stopReason="user"` in the end
  notice of every job a client cancels, so before it asks for the cancel `crew_stop` sends
  the job's session a note with the person's notice in it: that Kiro Crew stops the job,
  why, and that no person asked (`background_stop_notices.tell_model`). It is a
  `_session/steer` whose text opens with `[notification/warning]` and whose `messageId`
  opens with `notify-`: KAS queues that even in an idle session, starts no turn for it, and
  the next model call reads it, which in an idle chat is the first of the turn the job's
  end starts. A stop that fails sends a second note. The note is held as a job-end notice
  is (`agent_sdk/held_job_notices`), so a Stop or a failed turn does not lose it. KAS
  starts a turn for one that a running turn left unread, and that turn is read as a
  check-in (`PendingWakes.note_queued`), since the job may still run. The note's text names
  the job's id, it ends no `wait`, and it holds the cancel up for at most 5 seconds, its
  sending included. A note KAS did not queue is one log line: the stop goes on.
- **What the model is told of a person's stop.** That end notice reads the same when a
  person stops the job, and the job rule tells the model not to name a person without proof,
  so it said that it did not know who stopped the job, and often started it again. So each
  Stop a person presses sends the job's session a note first, by the same steer: a person
  stopped it on purpose, do not start it again unless they ask
  (`background_stop_notices.tell_model_person_stop`). These are the chat's Stop and Stop all
  (one note names every job), the Stop of a cron run's or a sub-agent's job, and a Slack
  thread's `!jobs stop` (`stop_for_person`). Only a dashboard user's own request counts
  (`asked_by_person`): an app's call and an agent's, which carries the internal secret, send
  no such note. A job Kiro Crew is already stopping is left out, so a stop of Kiro Crew's own
  is never called a person's. The jobs the engine refused to stop, or did not
  answer for, and that still run get the second note above, one for all of them: the reply
  to the person waits for it. Jobs whose stop the engine accepted without confirming
  their end (`confirmed: false`), and that still run, get one note of their own instead: the
  stop is not confirmed yet and they may still run (`tell_model_still_runs`, `accepted`). KAS says so only after waiting up
  to 31 seconds for the end, so each of these Stops waits 60 seconds for its answer. An
  answer that says nothing of a job counts as no answer for it.
- **What the model is told past the hourly limit of job turns.** Past the limit
  (`dashboard/background_tasks.wake_allowed`; a Slack thread's in `slack/wake_turns.py`) the
  turn KAS began for a job is cancelled at its first event, and KAS records each client
  cancel as the person's interruption. So once the first such turn of a pause is over, the
  session gets one note by the same steer (`background_stop_notices.wake_turn_cut`,
  `tell_model_turns_paused`): Kiro Crew's limit stopped it, no person did, and what it left
  undone is still to do at the next message. A turn that a person's Stop ended, or that
  ended by itself before the cancel, leaves the note to the next cut one, and so does a note
  KAS did not queue; a fresh session in the same pause gets its own. It starts no turn and
  changes no limit. The person's notice names the minutes left, rounded up.
- **A wake turn takes the chat's Trust and YOLO.** A turn KAS starts when a job ends
  is answered by the chat's Trust (a Crew Mode card trust included) and a YOLO that
  reaches the chat, as any other turn of that chat is: an owner's chat, a conductor's
  worker, a Bot's chat and a Bot's worker alike. A wake
  takes neither in a chat where a Dashboard card's, an app's or an untrusted channel
  sender's turn ran while a job of that session is left (`_wake_card_wrote`, dropped as
  an ordinary turn opens with none: `end_outside_mark`), or that someone
  other than the owner and its verified creator wrote in while the Shared Crew preview
  is on (`dashboard/background_tasks.wake_takes_no_grant`, `wake_withholds_grants`; a
  creator's send that waited in the queue is still the creator's, its sender held in
  memory as `slot_queue_repository.LIVE_SENDER_KEY`, if the creator was clean when
  the gateway received the call (`send_to_target`'s `sender_clean`) and still vouches when
  the text runs: Trust picked in between speaks for later sends only;
  `running_wake_takes_no_grant` for every check that reads the slot: Trust,
  `yolo_reaches`, the browser's script card, a workflow step's mode and what its
  sub-agents inherit). A chat's own YOLO reaches a wake as it reaches the chat's other
  background turns (`turn_follows_chat_mode`). What each mode asks is the same table as
  on any other turn ([security](security.md), "What Trust and YOLO ask, in every kind of
  session"), deny-rule overrides included; keystone and ceiling refusals stay.
- **A held wake's card says why the mode did not answer.** Where a wake takes no
  grant and the chat's Trust or YOLO is on anyway (`answering_mode.chat_mode`,
  *granted*), `tool_approval._note_wake_hold` writes an `auto_approve_declined` audit
  row and puts the hold's code (`background_tasks.wake_hold_reason`:
  `wake_outside_turn` or `wake_shared_crew`) on the call's permission row as
  `mode_set_aside`. `slot_projection` relays it in `pending_approval_info`, so the
  chat's own card and the conductor's card name the hold, and the conductor's Trust
  hint no longer promises that the worker stops asking
  (`website/src/components/ModeSetAsideNote.tsx`). It reads the hold and decides nothing.
- **A Bot's wake turn asks nobody.** Other people write in a Bot's thread, and only a
  typed message names who may answer its turn's cards. A card that no grant answered
  in a turn KAS starts for a job in a Bot's chat, or in a typed turn whose stream reads
  one KAS queued before its prompt (`note_typed_turn`,
  `dashboard/background_tasks.wake_asks_nobody`), and each MCP elicitation it would
  raise, is declined unasked with the host cause `bot_wake_no_asker`: no card is
  mirrored, relayed or waited on, the chat gets `WAKE_DECLINE_NOTICE`, and so does the
  Bot's linked Slack thread. A call the Bot runs without a card runs as before.

## Key APIs

| Method | Purpose |
|--------|---------|
| `ensure_ready()` | Spawn kiro-cli + init handshake (steps 1-5) |
| `send_message(msg)` | Full response text, auto-approves tools |
| `send_message_stream(msg)` | Yields text chunks, auto-approves (CLI) |
| `stream_events(msg)` | Yields `AcpEvent` objects, caller handles permissions (dashboard). A `prompt_gate` (also taken by the handle's `prompt`) is called under the stdin write lock, right before the prompt frame is written (the request writers' `before_write`); what it raises sends nothing |
| `approve_tool(id)` / `reject_tool(id)` | Tool permission responses |
| `send_command(cmd)` | Slash commands (e.g. `/effort`), returns response text; raises `AcpCommandRefused` (`acp/command_refused.py`, an `AcpError` tagged `command_refused`) on a `success: false` answer, which is how kiro-cli refuses an `/effort` level (no JSON-RPC error) |
| `command_result(cmd)` | Kiro-only native command result including structured `data`; internal callers must reduce it before external use |
| `cancel_session()` | Cancel in-flight operation |
| `wait_turn_done(timeout)` | Wait for the current prompt to finish; returns `stop_reason` or raises `asyncio.TimeoutError` |
| `has_active_turn()` | Returns `True` while a prompt is in flight, not yet complete and not cancelled |
| `shutdown()` | Kill kiro-cli process |

The Connections authenticated Test action is the only application consumer of
`command_result`. Its agent-SDK driver resolves the operator's configured
`agent.sandbox` tier off the event loop, gives readiness plus the ordered command
batch one total timeout, and calls `shutdown()` in a `finally` on success, failure,
timeout, or caller cancellation. Only the bounded verdict and tool count leave
the Connections layer; raw command data and tool descriptions do not reach the
HTTP response.

### Extension Notifications

`stream_events()` yields events for kiro-cli extension notifications:

| Notification | Event Kind | Fields |
|-------------|-----------|--------|
| `_kiro.dev/compaction/status` | `compaction_status` | `text` = started/completed/failed, `title` = summary |
| `_kiro.dev/clear/status` | `clear_status` | (none); also invalidates the essential-context receipt (`providers.md`) |
| `_kiro.dev/agent/switched` | `agent_switched` | `text` = new agent name |
| `_kiro.dev/mcp/oauth_request` | `mcp_oauth_request` | `server_name`, `oauth_url` |
| `_kiro.dev/mcp/server_initialized` | `mcp_server_initialized` | `server_name` |
| `_kiro.dev/mcp/server_init_failure` | `mcp_server_init_failure` | `server_name`, `text` = error |

`_process_message()` classifies these as `"compaction"`, `"clear"`, `"agent_switched"`, `"mcp_oauth_request"`, `"mcp_server_initialized"`, `"mcp_server_init_failure"` actions.
Other methods (`send_message_stream`, `send_message`) log compaction but do not yield
clear/agent events (CLI/Slack paths handle these differently).

### MCP OAuth Inline Banner

When kiro-cli needs OAuth authentication for an MCP server, `AcpClient` surfaces the flow inline:

1. `_kiro.dev/mcp/oauth_request` — captured during `_drain_notifications()` (init) and `_prompt_loop()` (mid-session). Yields `EVENT_MCP_OAUTH_REQUEST` with `serverName` + `oauthUrl`. Frontend renders an Authorize banner; kiro-cli's local callback handles the OAuth redirect.
2. `_kiro.dev/mcp/server_initialized` — flips the banner to authenticated state. Clears the per-server dedupe entry so a future token expiry can re-prompt.
3. `_kiro.dev/mcp/server_init_failure` — flips the banner to failed state with the error string. Also clears dedupe so a retry surfaces a fresh banner.

**Dedupe**: Per-server dedupe via `_oauth_emitted_servers: set[str]` prevents kiro-cli's per-probe retries from spamming the user. Works across both buffered (init drain) and live (mid-session) paths. Cleared on new session, and cleared for a server by its `mcp_server_init_failure`, so it does not hold across turns: kiro-cli retries a signed-out server's sign-in on each turn.

**Rejected-banner dedupe** (`dashboard/mcp_banner_dedupe.py`): a rejected-URL banner (unsafe scheme, or a URL the credential gate refuses) is posted once per server per sign-in state in a chat, not on every user turn and auto-nudge cycle. `_emit_mcp_oauth_request` skips one whose text and error match the last rejected banner shown for that server in the same chat, in the same ACP session and the same sign-in round. It is shown again when the rejection changes, the ACP session changes (a new chat), the server signs in (a mid-turn event, or the session MCP report listing it as connected when the report is published) or gets an Authorize banner in between, or the user starts that server's sign-in from the MCP Servers page or a Connections card (`POST /api/connections/mint` bumps a process-wide round for the name and its kiro-safe alias). A gateway restart shows it once more: the record lives in memory only. No dedupe applies without a session id or to a name redaction rewrote. The per-chat record holds at most 64 servers and the round table 256 names, oldest evicted first, and keeps only digests of the session id and the banner text. Retry rounds come from one growing counter, so an evicted name never reads as an older round. Authorize banners are never suppressed, because each one carries a fresh link. The MCP Servers page's "Sign-in required" status is not affected.

**Card-owned requests**: a request for a server that a rendered Connections card owns (`_connections_managed_mcp_names`) is tagged `card_owned` on both paths, the init drain and the mid-session `_on_mcp_oauth_request` (`_card_owns_sign_in`). A KAS session reads Crew's grant vault, so its request is tagged only when `mint_kas.kas_sign_in_entry` also says that Connect saves its sign-in for KAS chats (a Connect with sign-in persistence off signs in on KAS but keeps it in the engine's memory, so the chat keeps its banner); otherwise the card's grant is one the chat cannot use, and the chat's banner is its only way to sign in. Any other session is tagged on membership alone. The tag rides through every later state of the banner (completed, failed, superseded, expired), and the chat hides tagged banners while `connections_ui` is on, because the card shows the same Authorize action. kiro-cli retries a signed-out server's sign-in on each turn, so an untagged mid-session request would repeat the prompt on every turn of every session.

**URL validation**: `_is_safe_oauth_url()` rejects non-http(s) schemes before dedupe — an unsafe URL doesn't consume the dedupe slot.

**Google offline access**: each place a consent URL is read off the wire (`_drain_notifications()`'s capture, the `mcp_oauth_request` arm of `_dispatch_events()`, and `session_handle_mcp._accept_oauth_request`, which also receives a KAS `_kiro/openExternalUrl` link as its queued `oauth_request` frame) first passes it through `acp/oauth_offline.py:with_google_offline_access`. That sets `access_type=offline` and `prompt=consent` on a URL whose scheme is `https`, netloc exactly `accounts.google.com` and path exactly `/o/oauth2/v2/auth`, replacing any existing value and keeping every other query segment byte for byte; any other URL is returned unchanged. Neither engine sends these parameters, and without them Google issues no refresh token. See `connections.md`, *Pre-registered OAuth clients*.

**Persistence**: Role-aware redaction (`_redact_meta_for_role`) preserves `oauth_url` for `mcp_oauth` messages so the Authorize link survives history rehydrate, while still scrubbing unsafe schemes on the read path.

**API**: `pop_pending_oauth_requests()` drains requests captured during init on
both `AcpClient` and `AcpSessionProvider` (called after `ensure_ready()`).

**Remote-gateway callback relay**: The Connections waiting card and the chat `mcp_oauth` banner both accept the failed browser return address when the browser and gateway run on different machines (the banner surfaces it behind a one-line disclosure, so any server the banner names — including user-added / self-hosted ones — can recover). `POST /api/mcp/oauth/relay` sends that address from the gateway host to kiro-cli's local callback listener. The `server` field is validated with the same `_is_valid_mcp_name` rule that governs which servers can be added at all (128-char bound); it is a bounded audit label, not a registry-membership gate. The handler is intentionally not a generic proxy: it accepts only plain-HTTP URLs whose host is in the fixed loopback set the runtime callback can produce — `127.0.0.1`, `::1`, or `localhost` (the network host is later selected from fixed literals, never from request data) — with an explicit port ≥1024 and exactly one non-empty `code` value; it rejects userinfo, fragments, other hostnames, non-loopback addresses, oversized input, and does not follow redirects. Both surfaces share one paste box copy that names the forms people actually paste: the placeholder shows `http://localhost:PORT/…?code=…`, where a KAS sign-in returns, and the invalid-address hint names `http://localhost` and `http://127.0.0.1`, where Crew's own sign-ins return by default (`loopbackReturnAddressCopy.test.ts` pins both in every catalog). Only the query keys in `_ALLOWED_CALLBACK_QUERY_KEYS` (the OAuth callback set) are forwarded: a key a provider adds of its own (Coda's `client_id`) is left out of the forwarded request instead of refusing the paste. The callback URL and authorization code are never logged or returned; SEL records only the validated server name and completed/failed outcome. Minting an approval URL is bounded by configuration, never by request data: a registry provider mints against its registry URL, and an owner-added remote server (`POST /api/connections/mint` with `server`) mints against the `url` of its entry in the owner's main agent spec, and only while that URL equals the one recorded for the name under `connections.owner_mcp_servers` in the sealed `config.json` (`connections/owner_servers.py`). Only the owner-only custom add and edit routes write that record, and removal drops it, so a server an agent or a session added, or an owner entry re-pointed outside the dashboard, is refused. That second path is owner-only, refuses a name that is a registry slug, a name `mcp_server_alias` rewrites, and any entry without an http(s) `url`, and skips the registry-only OAuth-app check and premint adoption.

## Cancellation

`cancel_session()` sends a `session/cancel` JSON-RPC notification to the agent's stdin. It is fire-and-forget — no response ID is awaited.

After the notification it answers every MCP elicitation still waiting on a person with `cancel` (`cancel_pending_elicitations`), then every permission request still open (`_permission_options`) with the `cancelled` outcome, as ACP requires. goose and pi do not acknowledge a cancel while a permission request is unanswered, so without this a Stop from a surface that had not rejected the open approval first waited out the ack budget and hard-killed the harness. Each answered request gets one SEL record (`tool_name=approval_cancel`, `outcome=rejected_on_cancel`) before the answers go out: one off-loop hop for all of them, bounded by `_SEL_AUDIT_TIMEOUT_SECONDS`. The answers are ordinary response frames through `_send_response`, so each carries the response-write no-progress bound. Both costs fall inside the cancel grace window. A cancelled pi gate dialog is recorded as denied, the same as a rejection.

### A session the harness disposed (`acp/disposed_session.py`)

A harness in `ACP_BACKENDS_RELOAD_DISPOSED_SESSION` can stop serving one session while its process keeps running, and then answers every `session/prompt` on that id with the same error. The Strands CLI does this when a cancel does not stop its Python worker within 3s: it kills the worker and answers `-32603` with `data.details` "The Python agent did not stop after cancellation. Reload it to continue." (`test/fixtures/acp_frames/strands/cancel-dispose-live.jsonl`). A second process loads the saved session and serves the next prompt (`cancel-dispose-reload-live.jsonl`).

For a member, `_prompt_loop` asks the module about every prompt error and every approval request, so all three prompt APIs behave the same. A harness outside the set never reaches it:

| Read in the turn | What the client does |
|---|---|
| A prompt error whose `data.details` is one of the member's disposal texts (`DISPOSED_SESSION_DETAILS`), on a turn Crew cancelled | Ends the turn as `cancelled`, marks the client stalled (`_stdin_stalled`) and keeps this session as `_resume_session_id` |
| The same error on a turn nobody cancelled | Marks the client the same way and raises a non-transient `AcpError` with a plain message: send the message again |
| A `session/request_permission` read after `cancel_session` | Answers `cancelled` at once, with the same SEL record as the cancel's own answers (`cause=asked_after_cancel`), and never puts it to a person. The CLI holds its turn open on that answer, so the cancel could not finish while a card waited |

The next `ensure_ready` replaces it through the stalled-child path it already has: it kills the process (force), refuses to spawn beside one it could not confirm dead, and resets state, which clears the flag. The start path itself is unchanged. `_resume_session_id` survives the reset, so the spawn that follows sends `session/load` for the same id and the conversation comes back before the next prompt goes out. Any other error text on the same code stays an ordinary turn failure.

An open approval is a different case, and the client does not handle it. A cancel that finds a Strands approval OPEN ends cleanly as `cancelled`. But the Strands CLI (0.2.3 through 0.7.0) leaves the agent in its interrupt state and saves it, so a bare CLI then fails every later prompt with "must resume from interrupt", and so does a reload (`cancel-approval-open-live.jsonl`). That text is not a disposal, because a fresh process loads the same saved state. Crew's gate module clears it instead: before any prompt that is not itself an interrupt answer, it resumes each open interrupt with a deny (`agent_sdk/gate_extensions/strands/kiro_crew_strands_gate.py`, `_gated_stream_async`).

### An MCP change applied by relaunch (`acp/relaunch_reload.py`)

A harness in `ACP_BACKENDS_MCP_RELAUNCH_RELOAD` reads its MCP servers once, at launch, and keeps its own session records. The Strands CLI is one: its servers come from the `--mcp-config` file the adapter writes at each spawn, and project mode refuses a non-empty `session/new` array. So a running process cannot take a new server. A second process launched with a changed file can: it `session/load`s the same id, replays the saved conversation, answers `{}`, and offers the new set on the next turn (`test/fixtures/acp_frames/strands/mcp-relaunch-add-live.jsonl`, an added server; `mcp-relaunch-remove-live.jsonl`, a withdrawn one).

| Step | Where | What happens |
|---|---|---|
| Decide | dashboard MCP writer (`mcp_hot_reload.live_sessions_apply_mcp_live`) | `AcpProvider.mcp_config_relaunch_reload` is True for a direct `AcpClient` on a member, so the all-sessions reset is skipped |
| Mark | `mark_reinjecting_providers` -> `AcpProvider.mark_mcp_config_changed` | sets `_mcp_relaunch_pending` on the client; a client outside the set keeps no mark |
| Clear | the Strands adapter's `resolve_spawn` | drops the mark right before `_prepare_session_mcp` reads the spec: this launch already writes the new set. A mark set after that read survives |
| Apply | `providers/acp_turns._ready_confirmed_session`, after `ensure_ready` and before `confirm_member_projection` | `apply_pending_mcp_relaunch`: skipped while `_turn_lock` is held (never mid-turn) or with no live process holding a session. Otherwise the mark is consumed and `relaunch_and_reload` runs |
| Relaunch | `relaunch_and_reload` | the disposed-session path: marks the client stalled, keeps the session id as `_resume_session_id`, and calls `ensure_ready`, which kills the process, spawns a new one with a fresh `--mcp-config` and sends `session/load`. Once the same id loads, the stub token is re-claimed for the new process (`reclaim`), as the KAS re-injection does |

A replacement that opened a different session (`ensure_ready` falls back to `session/new` when a load fails) is not this conversation, so it counts as a failure. A spawn refusal that names its own remedy (an `AcpError` such as a wrong CLI version or a missing vault secret) reaches the person unchanged, and a dead process stays transient. A replacement that opened another session, or a failure that is not an `AcpError`, refuses the turn with a plain message (`RELAUNCH_FAILED_TEXT`). Either way the load stays owed (`_relaunch_owed_session`): the client is stalled with the session id as its resume id and as `_session_id` (so the shutdown sweep never saves a fallback session's id as the chat's), and every later turn this client serves is refused until a replacement serves that id, so no turn is prompted into another conversation. The refusal is marked `session_unknown`, so the surface's lost-session recovery drops the client and starts the chat on a fresh one: it loads the saved id, or opens a new session with the chat's history when that load fails too. A chat whose saved session is gone keeps answering. The relaunch keeps the chat's model (`session._model` reaches `--model` again). `relaunch_and_reload` is the shared step for any launch-time setting a live chat must take.

### A model or effort the harness takes at launch (`acp/launch_tuning.py`)

A harness in `ACP_BACKENDS_MODEL_AT_LAUNCH` reads its model from its argv and offers no ACP request that changes it; one in `ACP_BACKENDS_EFFORT_AT_LAUNCH` does the same for effort. Strands is both: `--model` and `--effort` are read when the CLI starts. So `set_model` and the provider's effort verbs move an idle session by replacing its process, the way Strands' own TUI restarts its worker:

| Step | What happens |
|---|---|
| Refuse | No session yet, a turn in flight, or (for a model) another harness's id. For Strands a `<provider>/<model>` id with a provider the CLI knows is its own, even when pi or opencode lists the same spelling; any other id another catalog claims is refused (`strands_model_is_foreign`). That refusal is `AcpModelUnavailable`, so a picker answers 4xx and a fallback walk skips the entry. |
| Record | The new `_model` / `_launch_effort`, which the harness's launch reads. |
| Relaunch | `relaunch_and_reload` (above) runs now: the replacement reads the new values and `session/load`s the same id, so the harness replays its own history. |
| Undo | A relaunch that raised, or that opened another session, restores the prior values and any prior `model_pin_scoped_out`; the helper leaves the load owed, so the next start reopens the chat on them. |

Any explicit model pick clears `model_pin_scoped_out`, a pick of the model already
serving included, so a later launch judges the picked model rather than a pin an
earlier launch dropped. Only an effort-only call keeps the record.

The switch holds the client's `_launch_tuning_lock` across the relaunch. Every `ensure_ready` a turn or command runs holds it too (`switch_barrier`: the provider's `_ready_confirmed_session`, and the client's send and command entries, which take it after marking the turn started), so no turn starts a process inside a switch, and a switch that wakes after a turn started refuses. Only a member of the launch-time sets takes it. An unchanged value starts nothing. The provider passes a model change and its effort in one relaunch, and its factory carries a saved level for any model id, pinned or not, so a cold start launches on it. A live change, the factory and the launch argv judge the level by one vocabulary, the CLI's own (`agent_sdk.backends.launch_effort_supported` over `EFFORT_LEVELS_AT_LAUNCH_BY_BACKEND`: Crew's five plus `auto`, `off` and `minimal` for Strands), so a level the switch took is never dropped on the next start. Only a level picked for the session reaches the argv: an inherited default (`agent.reasoning_effort`, a crew or role effort) is never passed, so a project that refuses a launch effort still starts. Clearing the override relaunches on the CLI's own default, as a cold start with no slot level does. Such a harness advertises no model list, so `GET /api/models` offers `auto` and the model its own settings name (`settings_default_model`: `agent.strands_provider` / `agent.strands_model`), never kiro-cli's catalog.

### stopReason Parsing

When the ACP agent acknowledges a cancel, the `session/prompt` response carries `result.stopReason`. `_dispatch_events` reads this field on `action == "complete"` and populates `AcpEvent.stop_reason`:

- `"cancelled"` — agent honored the cancel request (`STOP_REASON_CANCELLED`)
- `"end_turn"` — normal turn completion (`STOP_REASON_END_TURN`)
- `""` — field absent or not a dict result

### Cancel Grace Window

Setting `_cancelled = True` does not short-circuit `_read_message`. Instead, a 10-second grace window (`_CANCEL_GRACE_SECS = 10.0`) allows the agent to deliver its `stopReason` acknowledgement. If no response arrives within the window, `_read_message` raises `AcpError("Cancel grace window exceeded; agent unresponsive")`. This preserves the escape hatch for broken agents without sabotaging cooperative cancels. The idle reader reads with this check off (`check_cancel=False`): it starts only after the cancelled turn has ended. So does `_wait_for_response`: `_cancelled` stays set until the next prompt, and a config write or command sent after the Stop (an effort or model change) waits on its own deadline, not on the cancelled turn's window.

`_cancel_ts` is set to `time.monotonic()` inside `cancel_session()`. On the shared runtime `AcpSessionHandle.cancel` writes `session/cancel` at once, so a Stop recorded while the turn's prompt is still being built (after the per-turn reset, before `session/prompt` is written) reaches an engine that holds no prompt yet: `_run_turn` sends `session/cancel` again once the prompt is written, and the grace still runs from the first cancel's `_cancel_ts` (`test_stop_during_prompt_build_reaches_engine.py`).

### Tool-Interruption Auto-Complete

kiro-cli's built-in security filter can cancel tool calls before they execute (e.g.
when a bash command contains sensitive keywords).  When this happens kiro-cli emits an
`agent_message_chunk` with the exact text
`Tool uses were interrupted, waiting for the next user prompt` **and then goes idle
without sending a `session/prompt` response**.  Without special handling the caller
would wait for the full prompt timeout (4 hours by default).

All three prompt paths (`send_message_stream`, `_dispatch_events`, `_read_prompt_response`)
detect this marker (exact stripped match, not substring, to avoid false positives when
the model quotes the text in prose) and complete the turn immediately — `_dispatch_events`
also synthesizes a final `EVENT_COMPLETE` (carrying `tool_interrupted=True`, so a
consumer can tell it from a model's own end) so dashboard and CLI callers using
`stream_events` exit cleanly.  The text itself is still yielded so the user sees what
happened, and a `tool_interrupted`-tagged SEL audit event is written for the security
log since kiro-cli's cancellation is a permission decision outside Kiro Crew's control.

### Quiet-end token drop (`acp/end_token.py`)

After `nothing_to_do` the model replies with exactly
`session_directive.QUIET_END_TOKEN`, so the backend's history ends on an
assistant message instead of a tool result (the gap a backend fills with its own
placeholder). Every caller of the two turn loops, `AcpClient._dispatch_events`
(`stream_events` through `_dispatch_prompt_events`, `stream_unsolicited`,
`stream_command`) and `AcpSessionHandle._dispatch_events` (`_run_turn`), reads
it through `drop_end_token`, so every prompt, agent-started and command turn on
every backend passes through it before any consumer sees it. A text segment is
the run of text chunks between two other events, or before the end of the
stream. Its chunks are held only while their whitespace-stripped text is still a
prefix of the token and their text is at most 64 characters long; once either
fails, they go out unchanged, in order and with their message ids. A segment
that equals the token when it ends is dropped.
A quiet turn that also folded a mid-turn steer writes the token and then
kiro-cli's `[STEERING steer-…]` ack in the same segment. Once the token is
complete the segment stays held while what follows it can still be only steer
acks and whitespace (judged by `messaging.driver._SteeringMarkerFilter`, at most
16,384 more characters). A segment that ends that way goes out as one chunk
holding only the text after the token, so the steer is still recorded and the
chat draws what it draws for an ack-only reply (a Bot chat hides that row).
Anything else after the token releases the whole segment unchanged. The turn's
`quiet_end` and the worker-report check (`mate_thread_wakes.note_turn_end`)
ignore steer acks, so such a turn still counts as quiet.
There is no tool-name check and no per-backend branch: a model or injected text
that writes the token can only turn that one reply into the empty reply a turn
has today, never end a turn, apply a directive or hide other text. A native
child's text is not the turn's own: it becomes `EVENT_SUBAGENT_ACTIVITY` before
the drop, so a native child that writes the token shows it on its card, as it
would show any other text (the consumer refuses a native child's directive).
`send_message` (`_read_prompt_response`) is not wrapped: its one caller, the
Knowledge Library's extraction worker, runs a spec meant to declare no tools
(`knowledge/llm_pool.py` warns when it does not), so its turns do not end on
`nothing_to_do`.

### Stale-turn gate (`AcpClient`)

After text has streamed (`_stale_eligible`; on an agent-started turn, after its first activity frame, see "Idle reader and agent-started turns"), or before any text once the stderr drain has recorded a line `classify_provider_error` calls retryable that is newer than the turn's last stdout frame (`_retryable_stderr_line`, kept in persistent memory mode only, beside the `_stderr_lines` ring), a turn whose stdout+stderr fall silent for `_STALE_TURN_TIMEOUT` (90s) is a candidate for "treat as complete". A bare wall-clock reap would false-positive on a genuinely-working-but-quiet backend (a long model generation, or a spawned build emitting nothing to the pipe), ending the turn and losing all subsequent output — the *capture*-side analogue of the same blunt-timeout defect the runtime path guards against for tool-stall. `AcpClient` **oracle-gates** the reap, converging onto the same `LivenessOracle` (`acp/liveness.py`) contract the shared-runtime path uses: on every silent read while the gate is armed, `_consult_liveness_model_wait()` calls `oracle.check_model_wait(self._pid)` (offloaded to `subprocess_executor()` under a 10s `wait_for`; degrades to `VERDICT_UNKNOWN` on any error — fail toward reaping). Consulting on **every** silent read, not only at the 90s mark, is required: the oracle needs a prior sample to compute a CPU/IO movement delta, so with readable counters a fresh oracle's first *submitted* consult returns `UNKNOWN`/`"sampling"` and a single consult at the cutoff would always reap. A missing runtime PID or unreadable counters also return `UNKNOWN`, each with its own evidence string.

The submitted future is tracked on the client, and polls while it is unfinished return `UNKNOWN` without submitting another job — so a wedged walk does not submit a fresh worker on every silent read. It stays tracked until it finishes **or the next liveness-state boundary retires it**, whichever comes first; a still-pending walk is deliberately detached at a boundary rather than waited on. The residual executor-occupancy bound is therefore at most one abandoned worker per boundary — turn start or process reset — rather than one per silent read: a pathological loop of turns against a permanently wedged `/proc` read can still occupy `subprocess_executor()` workers, which teardown (`_get_child_pids`) also uses. Eliminating that entirely needs a killable per-walk process or a dedicated liveness bulkhead, neither of which this gate attempts.

Both boundaries that drop a movement baseline — turn start in `_prompt_loop()` and `_reset_state()` — **retire** the liveness state through `_retire_liveness_state()`, which releases the tracked consult future AND swaps in a fresh oracle via `LivenessOracle.fresh()` (`fresh()` rather than a default construction, so an injected `/proc` root or sampling interval survives the swap). The two must retire together: replacing only the oracle would leave a walk wedged during the previous turn answering every later poll with `"prior consult still in flight"`, so the new turn would never sample its own process and the 90s cutoff would complete it early. Clearing in place is not sufficient either — a consult detached by a timeout keeps a bound reference to the instance it was submitted with, and samples are keyed without a PID, so a late write would repopulate the live baseline after that baseline was taken; since any nonzero delta counts as movement, that reads `WORKING` for a flat turn and defers its reap. Retiring confines a late writer to an instance nobody reads, which is what makes the `"sampling"` behaviour above hold. Retirement sits inside `_prompt_loop()` immediately after `_turn_lock` is acquired, which is load-bearing twice over: it is the single point every prompt path funnels through (`send_message` via `_read_prompt_response`, `send_message_stream`, and `_dispatch_events`), so no public prompt API is left carrying the previous turn's walk; and doing it under the lock stops a queued turn from clearing the *active* turn's tracked consult and thereby allowing a second walk while the first is still pending.

A retired walk that fails afterwards has its exception consumed via a done-callback attached at submission, so an ordinary probe failure is not reported as an unhandled-asyncio crash. Past the cutoff, **only `VERDICT_WORKING`** (moving CPU/IO in the backend subprocess subtree) defers the turn (loop continues); every other verdict (`DEAD`/`UNKNOWN`/`STUCK_INPUT`) preserves the prior end-the-turn behavior, so hang recovery is never weakened — a genuinely dead turn still ends, bounded by the resolved prompt timeout (`_DEFAULT_PROMPT_TIMEOUT`, 4h — raised alongside `agent.chat_turn_timeout_secs` via `resolve_prompt_timeout`) and the tool-stall watchdog below. Unlike the runtime path's `session/cancel` probe, the `AcpClient` reap is a plain `return` (process-per-session: the turn simply completes; no shared runtime to protect), except when that retryable provider line is newer than the turn's last stdout frame: then it logs the redacted line, sends `session/cancel` through `cancel_session` (no kill, no wait for the ack) and raises the line through `_raise_acp_error`, so the turn ends with the same transient error, tags and wording a structured frame with that text gets, on every backend.

The compatibility reap emits `EVENT_COMPLETE` with `stop_reason=end_turn` so
existing consumers finalize normally, but also sets `synthetic_completion=true`.
The provenance distinguishes it from the provider's genuine `end_turn` result;
accounting consumers must reject the synthetic form. Only a watchdog cutoff sets
`stale_idle_secs` to the measured silence; other completions leave it unset.
The value resets under the turn lock so it cannot carry into the next turn.
Its `Stale turn detected`
WARNING names the request id and the client's session key, because one gateway
log carries every session and a request id alone maps to none of them.

### Tool-stall watchdog

A JSONL tool result retires its matching active call before dispatch yields the
result, even though it carries no `tool_status`. The scan
(`_read_new_tool_results_sync`) reads the file through
`jsonl_util.bounded_raw_records_with_offsets`, so one record's memory is capped
at `RECORD_CAP` and the scan resumes from a byte offset. It saves its offset past
each complete line before parsing it, and decodes each line on its own with
`errors="replace"`, so a line it cannot use costs only that line and one bad byte
cannot hold the offset in place for the rest of the session. Skipped: a record
over the cap (the offset still moves past it), a line that is not a JSON object
(malformed, nested past the decoder's ceiling), a `data`, `content` or item of
the wrong type, a result without a non-empty string `toolUseId`, a `stdout` that
is not a string, and any line whose handling raises. An unterminated last record
is left for the next scan. All JSONL flush paths update the
watchdog state on the event loop after the file read: remaining calls keep the
tool watchdog armed; the final result disarms it and re-arms stale recovery.

While a turn is dispatching, both ACP transports run a watchdog over a turn gone silent after a tool was dispatched — and both **recover** rather than just `return` on a dead turn (`AcpClient` keeps the blanket `_TOOL_STALL_TIMEOUT` window; the session handle is verdict-driven, below):

- **`AcpClient`** (process-per-session, `_TOOL_STALL_TIMEOUT = 720s`: `_LONGEST_NATIVE_TOOL_WAIT` (600s, the most a harness's built-in tool may legally wait silent — Copilot CLI's `bash` `initial_wait` and `read_bash` `delay`, Claude Code's Bash `timeout`) plus a 120s `_TOOL_STALL_MARGIN`, so a legal maximal wait is never reaped as a stall): the stall clock is measured against `max(last_data_ts, self._last_activity)`, so tools that keepalive-ping without emitting stdout frames (`wait`, `spawn_sub_agents`) don't trip a false stall (`_last_activity` is refreshed out of band by the stderr drain / keepalive). Both stamps and the clock read against them are on `platform_compat.awake_now()`, and so are the stale-turn cutoff, the post-compaction-failure budget and `is_responsive()`, with the stamps they measure from (the retryable stderr line, the failed compaction): on Windows `time.monotonic()` counts a host sleep, so a tool call open across one would be killed at wake. The consumer parks the post-compaction-failure budget subtracts are on `awake_now()` too; the turn's own deadline stays on `time.monotonic()`. On a real stall it `_kill_process(force=True)` and raises `AcpProcessDied`, routing through the existing pipe-death recovery (dashboard resets the session + re-queues, bounded by `_acp_pipe_death_retries`; cron/other callers get a clean error instead of a wedged slot). `_kill_process` only touches the subprocess/pipes (never `_turn_lock`), and blast radius is one session — each `AcpClient` owns exactly one process.
- **`runtime.py` / `AcpSessionHandle`**: watchdogs are **verdict-driven, not timeout-driven**; see "Session-handle watchdog" below.

#### Session-handle watchdog

| Setting | Default | Governs |
|---|---|---|
| `watchdog.check_after_secs` | 60s | idle time before the oracle is consulted |
| `watchdog.stale_window_secs` | 600s | stale probe for an UNKNOWN verdict |
| `watchdog.model_silent_probe_secs` | 1800s | stale window when the evidence is `established_flat` |
| `watchdog.tool_stall_suspect_secs` | 5400s (90 min) | tool cancel for an UNKNOWN tool verdict |
| `watchdog.tool_stall_hard_cap_secs` | 7200s (2h) | hard cap for UNKNOWN and the tree-wide WORKING readings; also bounds per-agent overrides and every per-call silence bound |
| `watchdog.builtin_tool_silence_secs` | 300s (5 min) | per-call silence bound of a non-shell built-in (a file edit, a read, a search, a fetch) |
| `watchdog.mcp_network_silence_secs` | 300s (5 min) | per-call silence bound of a tool on an MCP server the session declared with a `url` |
| `watchdog.mcp_stdio_silence_secs` | 1800s (30 min) | per-call silence bound of a tool on any other MCP server, Kiro Crew's own included |
| `watchdog.subagent_silence_secs` | 600s (10 min) | per-call silence bound of a sub-agent call, counted from the sub-agent's own activity and held while it has a call open |

**Per-call silence timer.** From the client side a call the harness never answers looks like a call that is only slow: an MCP `tools/call` has no start acknowledgement and progress is optional, and on a shared runtime the ownerless frames of a co-tenant (a subagent's roster broadcast) can keep the queue from ever being empty for a poll, so the oracle arm below never runs at all. That is how a built-in file edit auto-approved next to a subagent launch, and never started, held its turn for 32 minutes. So every non-shell call the harness identifies has its own silence timer, the shape the harnesses that tell a slow call from a lost one use: an idle timer that progress resets, beside a wall-clock cap ([the decision](../../decisions/2026-11-08-a-non-shell-tool-call-has-its-own-silence-timer.md) compares them):

- **The class, at dispatch** (`acp/tool_silence.py`, `classify_tool_silence`), read only from what the harness wrote on the `tool_call` frame: `subagent` for the harness's own sub-agent tool (`use_subagent` / `subagent` / `agent_crew`, KAS `invoke_sub_agent`) and for `spawn_run`, `spawn_continue` and `spawn_sub_agents` when `kirocrew-core` serves them; `mcp_network` for any other MCP tool on a server the session declared with a `url` and no `command` (`session_handle_mcp.mcp_network_servers`, recorded beside the launch roster); `mcp_stdio` for every other MCP tool; `builtin` for a non-shell call that names its tool (kiro-cli's `_meta.kiro.toolName`) or carries a file-plane or fetch `kind` (KAS stamps only the kind). A shell call has no class and keeps the oracle's rules alone, and so does a call on a harness outside `ACP_BACKENDS_TOOL_SILENCE_TIMER` (whose members, kiro-cli and KAS, name the server of every MCP-served call): with no such field a quiet MCP call would read as a built-in. A kindless call that names no tool gets no timer either, and neither does a built-in its harness never terminates (`HARNESS_UNTERMINATED_TOOLS`, keyed by harness: kiro-cli's `introspect`, by the `_meta.kiro.toolName` stamp on a frame that names no server; see "What retires it").
- **What restarts it.** Only a frame attributable to that call: a `tool_call_update` naming its `toolCallId` (status, streamed output, refinement), kiro-cli's `tool_call_chunk` preview of it under the extension spelling (`tool_silence.CALL_ACTIVITY_UPDATES`, `_note_call_frame`), the permission request for it, an MCP elicitation naming it (`elicitation/create`, KAS's `_kiro/mcp/elicitation` and `_kiro/userInput`, each naming the call in `params.toolCallId`: `tool_silence.named_tool_call_id`), the answer to either (`approve_tool`, `reject_tool`, `answer_elicitation`, each through `note_ask_answered`), and the heartbeat of one of Kiro Crew's own tools (below). A sub-agent call also counts its sub-agent's own frames: a frame routed to this session under a child's `sessionId` (either session-update spelling), an owned roster, and any KAS frame naming an `agentSubtaskId`, whatever it carries (`note_kas_subtask_frame`: its text, thinking, tool calls or usage); those restart only the sub-agent calls in flight, never a file edit beside them (`note_subagent_frame`). While a native child of this session has any call open, a sub-agent call is not judged at all (`_note_child_calls`: a shell, a built-in, a Kiro Crew `wait` or `ask_question`, any other MCP call, its own sub-agent call, open from its `tool_call` frame until a frame for it carries a terminal status; past the call map's bound the hold stays for the turn). No Kiro Crew watchdog times a native child's calls, and a call it is running sends nothing while it runs: a Kiro Crew tool's heartbeat names the child's call, not the parent's, and a person answering the child's question is a wait no frame shows. This is the rule the keepalive route applies to a `spawn_sub_agents` child mid-tool (`live_turn._subagent_activity_at`, below), and a heartbeat naming a child's open call restarts the sub-agent calls in flight and nothing else. A harness sub-agent call whose sub-agent's frames may not have reached this session loses its timer for good (`_retire_unseen_subagent_timers`). kiro-cli streams a native sub-agent under the child's own `sessionId` (`tool_silence.HARNESS_CHILD_SESSION_STREAMS`), which the runtime routes to its parent only while that parent is the one session registered on it ("Observed, not scheduled", below). The call keeps its timer only while that is proven (`_roster_route_proven`): `AcpRuntime.routes_roster_children_to` answers yes at the timer read, and `AcpRuntime.unrouted_child_frames` has not moved since the turn started. That count only grows: the reader adds one for every update or permission request that named a session and reached no session's queue (a roster child's frame dropped or answered beside a co-tenant, a child no roster names yet, a session already gone; `_note_dropped_frame` and the reader's fail-closed answers). The route's answer holds only at the instant it is asked: a co-tenant registered for less than one timer read drops the child's frames and is gone before the next read asks, so the count is what sees it. It is taken at turn start, before the prompt is sent, so a frame dropped before this session dequeued the call it belongs to counts too, and it is the runtime's, not this session's, since a lost frame's owner is not always known. A frame the runtime fanned out to several sessions proves the route closed by itself. Such a call waits for the oracle and the hard cap, as every call did before this timer: read again once the route is back, the frames dropped meanwhile would count as silence. A co-tenant's fanned-out frame, a sibling call's output and this session's text restart nothing.
- **Fail open when activity may be invisible.** A timer runs for a call only while the session can prove it would see that call's activity; wherever it cannot, the call is not judged by its silence and the oracle and the hard cap judge it ([the decision](../../decisions/2026-11-08-a-non-shell-tool-call-has-its-own-silence-timer.md)). Besides the harness sub-agent call above: a frame of this session's own of a kind the timer cannot read that names a call it holds (any `sessionUpdate` outside `CALL_ACTIVITY_UPDATES`, a request this client answers `-32601`, a notification classified `skip`) retires that call's timer (`_retire_call_timer`); a call is not judged while an ask for it waits for its answer (`_held_calls`: a permission request until `approve_tool` or `reject_tool` takes its `_permission_gate_events` row, an elicitation until `answer_elicitation` takes its `_pending_elicitations` row), whether or not the consumer holds the event meanwhile; and no call is judged while an ask naming no call waits or a KAS hook this session started runs (`_hook_tasks`: a hook can gate a call already dispatched, and no frame names which), the hold `_sync_silence_hold` opens and closes. The held stretch is subtracted from every call's silence as a consumer park is (`_park_baseline`, `_silence_held_total`), and an instant both held and parked is subtracted once: the consumer parks on the very ask that opened the hold, or holds any event while a hook runs, so the hold keeps the turn's park at its start (`_silence_held_parked`) and banks only the time no park covers. The hold closes at a turn's start, so an ask the last turn left unanswered pauses nothing in the next one; a KAS hook still running opens it again by the next timer read (`_reset_tool_silence`). A call on Kiro Crew's own servers (`mcp_cleanup.KIROCREW_BIN_MCP_SERVERS`, its sub-agent calls included) loses its timer for good on a handle no keepalive reaches (`_retire_unreachable_crew_timers`): its heartbeat is its proof of activity, and `/api/session-keepalive` delivers it only to a provider the registry it reads holds (below). The handle's `keepalive_routed` is set only when that registry, the `SessionManager` the gateway's `DashboardState` holds, publishes the handle's provider (`kiro_crew.keepalive_route`: `serve_keepalive_route` when `DashboardState` takes the registry, `mark_published` where every publication passes, `SessionAllocationService.advance_ownership_generation`); `AcpProvider.mark_keepalive_routed` stores it and forwards it to the live `AcpSessionProvider`, the runtime start re-applies it to the one it creates, and a fresh conversation or an MCP re-injection carries it to the new handle. Every other handle stays unmarked, whatever built its provider: `kirocrew chat` and `kirocrew run` in their own process, `kirocrew eval`'s own registry, a sub-agent run on a shared handle (`_bind_shared_handle_impl` wraps the handle outside the registry), an app's own runner. There a `spawn_sub_agents` whose children run in the gateway, a `wait` or an `ask_question` is judged by the oracle and the hard cap, and the handle's other calls keep their timers. A native child's ask names the child's own call, which its `tool_call` already opened, so the child's open call holds its parent's sub-agent call (above).
- **What retires it.** This session's own model text or thinking (an `agent_message_chunk` or `agent_thought_chunk` with content, routed to it: not a fanned-out ownerless frame, not a child's, and not a KAS frame naming an `agentSubtaskId`) ends the timer of every call dispatched before it (`_retire_silence_timers`). The model starts a new step only once every call of its batch has returned to it, so a call whose terminal frame never came stops being timed once the model moves past it. The row stays in the tracker for the oracle and the hard cap, which judge it as they did before this timer. A call its harness is known never to terminate is not left to this rule, because nothing need follow it: the model's next step can be another call with no text before it, or a sibling dispatched in the same batch. kiro-cli 3.1.0 sends `introspect`'s `tool_call` and no `tool_call_update` for it, the model's text and `end_turn` next (`test/fixtures/acp_frames/kiro/tool-classes-a-live.jsonl`), so `introspect` gets no class at dispatch (above) and a build after it or beside it, streaming output with or without text between, is never cut for its silence. Text before a call retires nothing of it, and the lost edit of the ticket has no text of its own after it, so that edit is still cut at its bound, an `introspect` in its batch or not.
- **Kiro Crew's own long tools heartbeat** instead of an exemption list. Every parked `DeferredTool` call whose request carried a progress token gets an MCP `notifications/progress` every 30 s with its phase as the message (`docs/architecture/mcp.md`, "The progress heartbeat"), and its keepalive POST names the call (`mcp_caller.heartbeat_fields`: `tool_call_id`, the harness id the stdio loop installs for each step, and `phase`). `/api/session-keepalive` hands that to the provider the gateway's registry holds under the session's key (`AcpProvider.note_tool_heartbeat`, which forwards it to its live `AcpSessionProvider.note_tool_heartbeat`, owned with the session's keepalive touch by `acp/session_provider_keepalive.py`), which stamps the named call; a heartbeat naming a call one of this session's native sub-agents has open stamps the sub-agent calls in flight (above), and one that names neither stamps every call in flight on Kiro Crew's own servers (`mcp_cleanup.KIROCREW_BIN_MCP_SERVERS`), since the route is authenticated and session-scoped. `spawn_run` beats while it submits its batch, and `spawn_sub_agents` in every phase; while polling it also names the children it still waits on (`subagent_ids`), and the route stamps its call from their own latest activity (`SubagentInfo._last_activity_mono`), counting a child that is mid-tool, waiting on a person, running its prompt hooks, or not started yet as moving now, because its own watchdog or its admission bounds that wait, and so a child quiet for less than `watchdog.model_silent_probe_secs` (a long think streams nothing and has no tool open; only a child quiet past that window reports its last activity; `live_turn._subagent_activity_at`). The route reads `watchdog.model_silent_probe_secs` from the session handle's `WatchdogSettings` snapshot (`live_turn._model_think_window`, through `_watchdog_handle_of`, so the reload rebind below reaches it) and never from config.json on the loop; a provider with no live handle gets the snapshot's 1800s default. A stamp whose `activity_at` is earlier than now keeps the call's earlier park baseline (`note_tool_heartbeat`), so a park between that activity and the beat is not charged as silence. A provider that registry does not hold never gets a beat (the route answers 404), so its handle does not time these calls at all (above).
- **A wait on a person pauses it.** An approval card and an MCP elicitation hold their call until they are answered (above), and when the consumer parks on them the timer subtracts that consumer park time like every other clock on the handle: a call is silent only for the time since its last frame less the parks and holds after it, each instant once (`tool_silence.call_silence`, the stamp's own baseline). The ask and the answer each restart the call's timer, so a call lost after its approval is cut one bound after the answer. The approval caps stay as they are (the dashboard's `tool_approval_timeout_secs`, 600 s, and a channel's 3600 s). A human wait inside one of Kiro Crew's tools (`ask_question`, the browser hand-back) heartbeats, and its own bound ends it. `propose_change` holds no call: it returns its card at once.
- **Where it is read.** At the top of every pass of `_dispatch_events`, at most once per `SILENCE_CHECK_SECS` (1 s), not only in the empty-queue arm: frames that are not the silent call's would otherwise starve it. It is read only with nothing queued, since a queued frame may be the call's own result, landed while the loop was in an await, and not while a concurrent `_wait_for_response` runs (`_awaited_responses`: a model switch, a KAS command or `send_command` takes this session's frames off the queue and holds them until its own answer comes, so a call's own frame can be out of sight in its buffer). The call's stamps and the read are on `platform_compat.awake_now()`, so time the host spent asleep is not silence: on Windows `time.monotonic()` counts a sleep, and a call open across one would be cut at wake. The parks and holds it subtracts are on `awake_now()` too, as the handle's other idle clocks are. A call past its bound (`silence_bound`: the class's setting, 0 for off, never past `tool_stall_hard_cap_secs`) gets the same non-lethal tool-stall recovery an UNKNOWN past its window gets, naming that call (`_end_stalled_tool(..., stalled=...)`, so a shell tree is cleaned only for a shell call), with evidence `silence_timer=<class>: ...` and the metric `window=silence`. The recovery prompt reads that evidence (`timed_out_call.is_silence_timeout`) and gives the call back to the model as a timeout error it may retry, after checking whether it took effect; that is the error result a harness returns for a timed-out call, since ACP has no per-call cancel and `session/cancel` ends the turn. These surfaces send that one continuation (`timed_out_call.build_timed_out_continuation`) on the same session: the dashboard chat and a sub-agent run as their tool-stall recovery, inside their own budgets; and inside the turn, through `acp.timed_out_continuation.continue_timed_out_calls` or the same rule in `stream_and_collect`, a messaging channel turn (`TurnDriver.run`, which every channel's turn and channel nudge runs through), the native Slack turn (`slack/handler_runtime/turn.py`), an agent channel member's turn (`channel._stream_task`), the CLI chat (`cli_chat._send_and_print`), a task-runner step (`execute_task`) and `stream_and_collect` (cron, heartbeat, a workflow agent and every other background turn that calls it). There the stalled prompt's completion is held back, the continuation's events follow, at most `STOP_RECOVERY_MAX_RETRIES` times a turn, and the completion the turn ends on carries every prompt's usage; any other tool stall reaches the consumer as before. On the same session that continuation needs the engine to have answered the stall's cancel (below): an unanswered one ends the turn `stale_recover`, after which the dashboard chat sends it once it has reset and resumed the session, a task-runner step re-runs the step as it does after a stall, and each other in-turn surface ends the turn as it ends one past its prompt timeout (the messaging dispatcher and the native Slack turn also reset the session). A caller that streams a prompt itself outside these (the task planner, the plan refine, eval, a webhook agent turn, the prompt optimizer, a built-in app's own runner) ends on the tool stall, or on `stale_recover` when its cancel goes unanswered, with the model not told; the decision records the tool-stall end, and [the unanswered-cancel one](../../decisions/2026-12-04-a-timed-out-call-whose-cancel-goes-unanswered-is-not-handed-back-inside-the-turn.md) the `stale_recover` end. The oracle arm and the hard cap stay behind it as the backstop.

For a shell call, and for a call no class covers, the watchdogs are **verdict-driven, not timeout-driven**, which avoids the failure mode of a pure timeout death detector: killing healthy-but-slow work (a silent 30-min redirected build `long-build > build.log 2>&1` at exactly the blanket window; healthy long non-streamed reasoning at 90s, where the destructive `session/cancel` probe would be acked by the LIVE turn and surfaced as "Turn cancelled by user").

Once a turn is idle past `watchdog.check_after_secs` (60s), the per-session `LivenessOracle` (`acp/liveness.py`) returns a verdict with evidence: **WORKING** (a live cmdline-matched shell child, a kirocrew-core `wait` call inside its declared duration (at most `WAIT_TOOL_MAX_SECS`, the tool's own 1800s maximum) + slack, selected by the provenance-verified adapter identity (`ToolCallState.is_trusted_wait`) and never by the model-authored title, moving CPU/IO counters, backend socket bytes flowing) is never acted on at any elapsed time, with these exceptions: an opaque MCP tool's `mcp subtree active` reading (CPU/IO movement in the tool's own MCP server subtree when that server can be found, else anywhere in the runtime's tree, which the engine itself and a warm sibling MCP server also move, so it cannot tell a live call from one whose result frame was lost) is bounded by `watchdog.tool_stall_hard_cap_secs` on the session's own frame clock and then gets the same session-scoped tool-stall cancel as an UNKNOWN past the cap, and a model wait's `backend activity` reading (CPU or IO movement under the runtime, which a busy MCP server also makes) is bounded by the same cap on the stale clock and then gets the stale probe; both metric points carry `window=working_cap` (the Windows shell-tool reading below is capped the same way); the kirocrew-core `spawn_sub_agents` and `mcp_server_wait`, which ping `/api/session-keepalive` for their whole run (matched by `ToolCallState.is_trusted_keepalive_tool` on the adapter identity; `mcp_server_wait` ends itself after `MCP_SERVER_WAIT_SECS`), keep the unbounded deferral (logged at most once per 10 min — at INFO below the escalation mark, which is the lower of 30 min and a quarter of this turn's deadline, and at WARNING past it so a deferral able to hold the turn to its ceiling is visible at the default `agent.log_level`); **DEAD** (tracked shell child exited without a result frame past a 15s grace; model-wait with flat counters and NO established backend socket — the done-but-lost-frame wedge signature; a tree that holds sockets but finds none established reads `/proc/<pid>/net/tcp{,6}` again, up to `liveness_proc._NET_TCP_PASSES` passes, because one pass can skip a live row) acts immediately (after the turn's first own frame), so recovery lands seconds after actual death instead of at a blanket window; **STUCK_INPUT** (matched subtree flat across samples with a process blocked reading a tty/stdin pipe) acts immediately with a cause the recovery nudge names; **UNKNOWN** is the only timeout-governed class — stale probe at `watchdog.stale_window_secs` (600s; extended to `watchdog.model_silent_probe_secs` = 1800s when the evidence is `established_flat`, i.e. probably a non-streamed server-side think), tool cancel at `watchdog.tool_stall_suspect_secs` (5400s / 90 min — clears every shipped budget a single tool call can legitimately spend silent, such as the task runner's 90-minute test command), hard-capped at `watchdog.tool_stall_hard_cap_secs` (7200s / 2h, UNKNOWN and the tree-wide WORKING readings; also bounds the per-agent overrides). The shell child is matched by the call's command: a shell call whose first frame names no command (opencode's `{"cwd": ...}`, claude-agent-acp's `{}`) takes it once from its first update that does (`ToolCallState.refine_shell_input`), as liveness evidence only, so that refinement grants no cleanup authority.

The oracle's evidence is Linux `/proc` where it exists; on macOS (no procfs) it selects an in-process **libproc backend** once per oracle instance (`select_darwin_backend`, injectable for tests): `proc_listchildpids` enumerates the runtime's descendants, `PROC_PIDTBSDINFO` supplies ppid / zombie state / start time, `proc_pidpath` and `sysctl KERN_PROCARGS2` supply the executable and argv for the same cmdline match the `/proc` walk performs, and `PROC_PIDTASKINFO` supplies per-process CPU time summed over the subtree (evidence labelled `darwin cpu-only`, since IO bytes are not readable there). That counter is in Mach ticks, scaled to nanoseconds by `hw.tbfrequency` (the two differ on Apple Silicon; the sysctl is read rather than `mach_timebase_info`, which Rosetta 2 answers 1/1 for an x86_64 process), and a growing sum counts as movement only from one 10 ms Linux tick per sample (`_DARWIN_CPU_FLOOR_NANOS`), so the idle timers of the runtime's MCP servers read flat, as `/proc`'s whole ticks read them. So a shell command is WORKING/DEAD/`shell_child_absent` on macOS by the same rules as Linux, and an active MCP subtree reads WORKING instead of running out the suspect window; evidence only `/proc` carries — the `established_flat` socket tag, the `blocked_read_fd` STUCK_INPUT check, `wchan` — is never invented on macOS: a flat model wait is UNKNOWN tagged `platform_limited` (never `DEAD`), which the dispatch loop gives the same `model_silent_probe_secs` window as `established_flat`, since without socket evidence a non-streamed think and a wedge are one state, and a live tracked shell child whose subtree is flat is UNKNOWN tagged `platform_limited` — bounded by the standard no-progress budget — rather than WORKING, because without stdin-block evidence a stuck child and a quiet one are one state and "alive" must not buy an indefinite deferral (see "Platform evidence matrix" below).

Dispatch stamps on darwin are wall-clock (`time.time()`), the clock libproc dates processes on, and a wall clock can step: a backward NTP or VM-resume correction between the dispatch stamp and the runtime's fork dates a live child before its own dispatch. The stamp is therefore paired with a steady one (`steady_now()`, darwin `CLOCK_MONOTONIC`, which counts sleep), and when wall elapsed and steady elapsed disagree by more than the attribution tolerance the oracle declines to attribute by start time at all — every row reads as possibly this tool's, so a matched child stays WORKING and no `shell_child_absent` claim is made. A missing steady stamp gets the same fail-open answer.

**On Windows the shell-tool check reads a Toolhelp tree, only to prove life** (`WinProcessBackend`, chosen once per oracle on first use when `platform_compat.IS_WINDOWS` and `proc_root` does not exist, `select_windows_backend`): one Toolhelp32 snapshot per check, walked by `platform_compat.attributed_descendants`, so a child created before the parent it is listed under (a recycled pid's stray) is not counted and nothing below it is walked, and `GetProcessTimes` CPU summed over the runtime's live descendants created since the dispatch on the wall clock (`wall_now() - (now() - dispatch_ts)`, widened by the attribution tolerance and the banked park). When that sum grows by at least 10 ms between samples the verdict is WORKING (evidence `windows cpu-only: tree cpu moved`). Every other reading (a flat or shrinking sum, no process started since the dispatch, the baseline sample, an unreadable tree or counter, no dispatch stamp) is UNKNOWN tagged `platform_limited`, the same tag as before the backend, so the interactive narrowing and the `waiting_input` status still apply to a prompt-shaped command and the 90-minute suspect window stays the bound otherwise. A snapshot carries image names but no argv, so no process can be tied to the command (a chain such as `git pull && cargo build`, a shell working in-process, or another session's same-image command on a shared runtime look alike): on Windows the shell check never returns DEAD and never `shell_child_absent`, and telling a finished command from a silent one stays out of scope until the backend can read command lines. A backward wall-clock step or another session's new process can admit a process that is not this tool's and read WORKING, so the dispatch loop caps that reading at `tool_stall_hard_cap_secs` (`_working_tool_bound_reached` matches the `windows cpu-only: tree cpu moved` prefix as it matches the opaque-MCP one); no reading can end a turn before that cap. MCP tool calls and model waits keep the no-tree reading there: root-pid CPU only, UNKNOWN tagged `platform_limited`, with the 90-minute suspect window as their effective timeout. The backend only reads (a snapshot, query-limited handles); nothing is opened with terminate rights.

Four refinements keep the build-scale tool forbearance from sheltering an **LLM-shaped** stall (a model turn riding inside a tool, e.g. kiro-cli `use_subagent`, sent as `subagent` on the wire, whose longest legitimate silent gap is minutes) or an **already-finished** one: (1) the oracle tags an UNKNOWN tool verdict with `established_flat` when the subtree's counters are genuinely flat (a real two-sample delta, not the baseline tick) AND the **runtime process itself** holds an established backend socket — deliberately narrower than the model-wait branch's whole-tree socket scan, so an MCP server's own remote call is not read as a model wait (refinement (4) handles that shape separately) — and the tool branch then uses `min(model_silent_probe_secs, tool_stall_suspect_secs)` as the effective suspect window; plain flat-subtree evidence keeps the full window, and under the OS sandbox (pid = launcher parent, no sockets on it) the tag never fires, failing toward the long build-safe window.

(2) the never-matched SHELL fork is split instead of uniformly forgiven: `no matching shell child` conflated a command that already exited — a sub-second `ls | grep | wc` whose result frame was lost is never observed alive, so the DEAD branch's 15s exit grace can never fire for it — with one running unrecognized; undifferentiated, both would get the same `tool_stall_suspect_secs` window (5400s / 90 min). The oracle tags the first case `shell_child_absent` when the runtime's descendant tree is OBSERVABLE (a readable `/proc/<pid>/task/<tid>/children`, empty or not) and holds no live descendant attributable to this dispatch, and the tool branch then uses `min(stale_window_secs, tool_stall_suspect_secs)` — the ordinary silence budget — instead of the build-scale one. Attribution compares a descendant's `starttime` against a `CLOCK_BOOTTIME` stamp taken at the tool_call frame and widened by the turn's banked consumer parking (`_parked_total`), because `/proc` dates processes on a clock that counts suspended time while `time.monotonic()` does not, and the stamp is taken when the frame is PROCESSED rather than when the runtime spawned (a frame queued behind an approval is stamped that late). Four states each keep the full window, so every unattributable one fails toward build-scale patience: a descendant young enough to be this dispatch's, one whose cmdline matches while predating the stamp (indistinguishable from a coincidental lookalike), an unreadable child list, and a missing stamp or tick rate (no `os.sysconf` off Linux). The verdict stays UNKNOWN, never DEAD — absence is inferred, so it only shortens the non-lethal cancel.

(3) An agent definition can override the windows per agent (`agents.<name>.watchdog_tool_stall_suspect_secs` / `watchdog_tool_stall_hard_cap_secs`, 0 = inherit the global — the same empty-inherits convention as the agent's `model`), applied in the `WatchdogSettings` snapshot at handle construction (`_load_watchdog_settings(crew_agent)` — a direct lookup on the CANONICAL crew name, resolved by the surface that owns the identity: the dashboard passes the slot member explicitly through `get_or_create(crew_agent=...)`, and crew-name-passing surfaces (Slack threads, cron, spawned agents) are covered by the provider factory's crew-namespace membership fallback; the identity is plumbed provider → runtime → handle, and a warm-pool claim rebinds the live handle via `rebind_watchdog()` so it travels with the SESSION, not the pool key — a name that is not a crew key simply inherits the global) so a pure-LLM agent like a PR reviewer can declare minutes-scale windows without touching the global build budget; an override is bounded by the same load-time ceiling clamp as the global windows, so it cannot smuggle a window past the prompt timeout.

(4) An opaque MCP tool whose subtree is genuinely flat while the in-flight tool's OWN MCP server holds an established TCP connection to a non-loopback peer is tagged `remote_flat` — the shape of a tool blocked on its own remote call, which with no client timeout holds the call until the build-scale window. "Own server" is the server the call names in its trusted `_meta.kiro.mcpServerName` (`ToolCallState.mcp_server_name`, empty and therefore never tagged when the identity is not provenance-verified), and only that server's process subtree is scanned, so another server's persistent connection (a keepalive, `mcp-remote`) or a shell tool's background tunnel elsewhere in the tree cannot tag a quiet tool of a different server. The server process is found from how the session launched it: the runtime hands the handle the agent spec and the final `mcpServers` array it already read for the session (`AcpSessionHandle.record_mcp_launches`, beside the unresolved-ref guard on both `create_session` and `load_session`, in memory, so no scheduling point), `session_handle.mcp_launch_roster` keeps each stdio server's `(command, *args)` from both sources (bounded where it is retained: the session report's `BUCKET_CAP` servers and `NAME_CAP` name length, `_LAUNCH_MAX_ARGS` arguments, `_LAUNCH_MAX_TOKEN` characters per string and `_LAUNCHES_PER_SERVER` launches per name, an entry past any bound refused whole and the refusals logged once per recording), and `liveness.launch_matches` recognizes a process whose argv is that launch exactly, the same program reached by another path, or an interpreter running it as a `#!` script, each with exactly the declared args. The topmost match below the runtime is the server (a launcher that starts a versioned copy of itself as its child matches twice, and the child sits in its subtree), and the oracle declines unless there is exactly ONE such match that fits no other declared server: a second copy is another session's or a subagent's server on a shared runtime, and which copy serves this call cannot be read from the tree. A launcher that re-executes under a different argv, a server the host mounted from a source the roster does not read, and a remote (`url`) server are never found, which keeps the full window. The handle declares the roster (`server_launches=AcpSessionHandle._remote_flat_launches`) only while `watchdog.remote_flat_probe_secs` is above 0, so with the key off the tag, its metric bucket and the window never appear; the roster is read at verdict time, so a resumed session's re-declared servers govern the next probe. The runtime pid is never a server and, when that pid holds no socket at all (the Linux namespace sandbox's launcher parent), neither are its direct children, so kiro-cli's own model connection never counts, and a loopback peer (Kiro Crew's gateway, which in-tree MCP servers such as `spawn_sub_agents` block on for their whole run) never counts either; on macOS the process view is the libproc backend's argv rows and the socket view is `proc_pidinfo(PROC_PIDLISTFDS)` + `proc_pidfdinfo(PROC_PIDFDSOCKETINFO)` (`darwin_established_tcp_count`, refused on any fill size other than the 792-byte `socket_fdinfo`), and Windows has no socket view so the tag never fires there. The tool branch then uses `min(watchdog.remote_flat_probe_secs, tool_stall_suspect_secs)` when the key is above 0. The same server lookup, with no `remote_flat_probe_secs` gate (`attribution_launches=AcpSessionHandle._mcp_attribution_launches`), also narrows the opaque-MCP movement sample: when the call's own server is found exactly once, only that server's subtree is sampled (evidence `mcp subtree active (own server pid N: ...)`), so a server blocked on a read reads flat and gets the UNKNOWN windows even while the engine moves. That matters on KAS, whose relay route puts kiro-cli and the Node engine in the runtime's tree above the servers: their own CPU/IO read as the tool working and held a hung call to `tool_stall_hard_cap_secs` whatever `tool_stall_suspect_secs` said. A server that cannot be found keeps the whole-tree sample. The `remote_flat` tag is **off by default** (0) and 900s is the suggested opt-in value; turning it on by default is a separate decision, and ships as a new default value so the key keeps meaning the same number of seconds for an operator who already set it. That value is shorter than `model_silent_probe_secs` (1800s) on purpose: that window is sized for a documented shape, kiro-cli's own non-streamed extended-effort think, while a flat tool waiting on a remote peer has no such contract and is most often a call with no client timeout; a deployment whose MCP tools legitimately block longer (a long-poll API, a non-streaming model behind a third-party server) raises the key, and the recovery on expiry is the non-lethal continue-nudge, not a lost turn. The window is measured from the later of the last own frame and the last probe that read the tree as WORKING, so a slow stream that moves bytes between flat samples keeps the full window; the full suspect window still applies as an upper bound. Every idle window is bounded at load by the resolved prompt timeout (`resolve_prompt_timeout` — the one deadline every caller shares; 14400s default, following a raised `agent.chat_turn_timeout_secs`) minus 10% headroom for the cancel + ack grace, and an over-ceiling on-disk value is clamped with a warning: a window at or past the deadline makes the UNKNOWN class unreachable, because the turn's timeout fires first and the user gets the generic turn-limit card instead of the tool-stall recovery below. A window above the DASHBOARD ceiling (`agent.chat_turn_timeout_secs`) is reported but **not** clamped — the same handle serves callers that pass their own larger prompt timeout, and shrinking their windows would cancel live work. **Watchdog blast radius stays scoped to the stalled work:** a stale probe is non-lethal, and its cancel-ack is reclassified in the turn-complete branch (`_stale_probe` + `stopReason==cancelled` → `STOP_REASON_STALE_RECOVER`; the flag is single-shot — consumed on reclassification and superseded by a genuine `cancel()`, so a user cancel arriving after a probe is never misattributed to auto-recovery) so the dashboard auto-recovers instead of logging a user cancellation — an oracle mistake costs a regeneration, never a session. A tool stall ends the turn with `STOP_REASON_TOOL_STALL` (`"error: tool stall"`, in the `error:` family so branch-less callers degrade to generic handling), or `STOP_REASON_STALE_RECOVER` when its cancel goes unanswered (below), carrying the tool title / redacted command / evidence on the terminal `AcpEvent`; `_turn_stop_recovery`'s (`chat_turn/stop_recovery.py`) dedicated branch queues a **continue-nudge** (`build_tool_stall_recovery_prompt` — check partial results, tail any `> file` redirect target, re-run non-interactively on STUCK_INPUT) instead of the legacy verbatim re-queue of the original user message (which restarted the whole task and re-ran the very command that stalled), charged against a separate `slot._tool_stall_retries` budget (3) so a stall never burns the pipe-death reconnect budget. The runtime is **shared** (multiple sessions multiplexed on one process), so the first recovery action is always `session/cancel` for **this `sessionId` only** (bounded by `asyncio.wait_for(..., 5s)`); siblings keep running. Process cleanup after that cancel is described under **Stalled shell cleanup** below. `watchdog.*` config is snapshotted at handle construction (`WatchdogSettings`); the dispatch loop never reads config. The snapshot is **re-bound on a config reload**, so a live handle does not keep boot's windows until its turn ends: `SessionManager._rebind_live_watchdogs(cfg)` fires when a reload touches `watchdog.*`, `agent.chat_turn_timeout_secs`, `agent.interactive_command_policy`, or any `agents.<name>.watchdog_*` key, walks the provider of every registered session and of each running sub-agent that shares its parent's runtime (`SubagentManager.running_shared_providers()`, read off the parent-end teardown handler, since that provider lives on the run record outside the registry), resolves each to its handle (`_watchdog_handle_of` resolves both shapes — `AcpSessionProvider._handle` and `AcpProvider._client._handle`), and calls `handle.rebind_watchdog(crew, _load_watchdog_settings(crew, cfg=cfg))` once per handle. It re-runs the loader for the handle's OWN crew identity rather than copying raw seconds across, so the per-agent override overlay and the prompt-timeout ceiling clamp above are re-applied per handle — a raised `agent.chat_turn_timeout_secs` lifts the ceiling that was clamping a window, and a lowered one re-clamps it. The config is the one the watcher already loaded, so the fan-out touches no disk on the loop, and the dispatch loop reads the snapshot every tick, so the new windows govern the next check. A handle that raises is skipped and logged at DEBUG; the rest still rebind.

**Stalled shell cleanup.** After the session-scoped cancel, `_end_stalled_tool` asks the oracle for cleanup targets and, off the event loop, hands them to `platform_compat.terminate_pids_pinned`; the terminal evidence adds `processes_terminated=N`, and the dashboard and sub-agent continuation prompts report that count and still ask for a survivor check before retrying. Only a SHELL call is ever eligible, and only when every fact is positive. The complete decoded command matches the selected process as its entire argv or as a recognised shell `-c` payload. The matched process has a trustworthy start at or after the dispatch stamp; procfs reports starts at tick resolution, so a start inside the tick holding `dispatch_boot_ts` stays liveness-only. The runtime is the caller's sole registered session: `session_tenancy` answers `None` while a session initialization or a timed-out start collector is in flight, while `_subagent_sessions` is nonempty or `_subagent_roster_overflow` is nonzero (a native backend subagent shares the harness tree with no registered queue), while `_unconfirmed_teardowns` lists a session that `terminate_session` or `evict_session` unregistered before the host answered its teardown (its processes may still be in the tree; only a success reply removes an id, including a KAS `_kiro/session/delete` answer that arrives after the wait ended (`_LATE_ANSWER_METHODS` in `runtime_wire.py`), so a refused or notification teardown, or a timed-out one never answered, leaves that runtime with no cleanup targets for the rest of its life, and a success reply is taken as the host's word that the session's processes are gone), and for a session it does not hold. The matched shell must be the direct child of the identity-pinned harness. `AcpSessionHandle` supplies the runtime's trusted `sandbox_wrapped_by_crew` spawn fact: the runtime PID is the harness for ordinary launches and on macOS, while a Kiro Crew Linux namespace launcher must expose exactly one direct child, whose stable identity becomes the harness parent. On the KAS relay route the shell is the child of the Node engine that kiro-cli starts, one level below the harness: the handle also supplies the runtime's `engine_is_child` fact, which `KasHarness.resolve_spawn` states positively on its relay `SpawnPlan` (the bundle route, which launches the engine itself, leaves it False), and then the harness's sole direct child, its start identity pinned like the launcher's, becomes the shell parent instead. Every pinned hop must be the only direct child of the hop above it and the shell a direct child of the last hop, so a second engine, KAS's own bubblewrap or `script` wrapper between the engine and the shell, or a raising or non-boolean engine fact gives no targets; a caller that passes no engine probe adds no hop. A fragment-only, first-program-only, pre-dispatch-tolerance or undatable match, parallel shell calls, two sibling command matches, a foreign parent, a missing sandbox-wrap fact, PID reuse, an MCP call and the runtime PID all keep the match as `WORKING` liveness evidence and give no targets; the refusal is latched on `ToolCallState.shell_cleanup_disqualified`, so a later oracle `fresh()` or a sibling exiting cannot restore it. Windows' Toolhelp view has no argv and tracks no child, so it never yields targets. `stalled_shell_tree` re-checks tenancy, the root's identity and the lineage, then reads the root's subtree twice with the strict readers (every numeric task's `children` file; an unreadable or malformed branch makes the read inconclusive) and returns leaf-first `(pid, start_id)` pairs only when both reads agree. `terminate_pids_pinned` opens a pidfd before each identity check and sends leaf-first SIGTERM through it, waits three seconds, and sends SIGKILL through a newly opened pidfd only to matching survivors; an attempt that delivers no SIGTERM skips the grace. Linux without usable pidfd operations, macOS and every other host signal nothing (macOS: #11789; cleanup on a multi-session runtime: #26387). The runtime PID and the gateway process are protected explicitly.

**The stall end waits for the cancel's answer.** After the cleanup, `_end_stalled_tool` waits the cancel grace (`_cancel_grace_secs`, which `cancel()` sets to at least `_CANCEL_GRACE_SECS`) for the engine's answer to the stalled `session/prompt` (`_wait_for_response(req_id)`), as a Stop and a stale probe do: `session/update` frames carry no request id, so that answer is the only boundary between the stalled turn's frames and the next turn's. The frames it reads on the way are re-queued, and the next turn's pre-turn drain discards them. On a host whose sessions read agent-started turns (`host_checks_sessions`) the activity notifications read during the wait are dropped on every exit of the wait (`_drop_stalled_activity`); responses, requests and other frames stay queued, and the turn-end rearm (`_rearm_agent_turn`) reads a kept request as it would one arriving after the turn's end, since `_starts_agent_turn` counts a request. Elsewhere the next drain answers it. An answer, a result or an error, ends the turn with `STOP_REASON_TOOL_STALL`, and each surface's same-session recovery above follows. No answer within the grace means the engine still holds that turn open, and a continue sent to it would go into that turn, so the terminal is `STOP_REASON_STALE_RECOVER`, the stale probe's unacked outcome, and the dashboard resets and resumes the session and then sends the tool-stall recovery prompt, built from the call's facts on that terminal; a sub-agent run, which has no reset, recovers it as it recovers a stale probe. Either terminal carries the stalled call's title, command and evidence. A turn the agent started (`AGENT_STARTED_REQUEST_ID`) sent no prompt, so its stall waits for nothing and ends with `STOP_REASON_TOOL_STALL`. A runtime death during the wait raises as one during the turn does.

The tool watchdog remains armed while any dispatched tool-call ID is in flight,
and on KAS while a native sub-agent's roster row is still running
(`NATIVE_CHILD_RUNNING_STATUSES`, `pending` and `in_progress` included: its spawn
never reaches the tracker, so `_no_tool_in_flight` reads the roster too). Only a
terminal result removes that ID, and only a status outside that set settles the
row; partial output and interleaved model text do not arm model-wait recovery. After the last call finishes, model-wait recovery
is armed even if the model never sends another text chunk. The shared handle
retains each live call's attribution so either completion order leaves the
watchdog inspecting a surviving call.

**The model-wait branch judges a prompt from its send.** A prompt turn starts
stale-eligible (`_run_turn` sets `_stale_eligible`, since no tool is in flight
yet), so a prompt that never gets a frame is bounded by the model-wait windows
instead of the turn ceiling; a turn the agent started still arms from its first
activity frame, and a native command turn never arms (`_COMMAND_TURN_TIMEOUT_SECS`
bounds it). Until the turn dequeues its first frame of
its own (the test that moves `last_own_data_ts`: not a fanned-out co-tenant
frame, and a keepalive touch is no frame), a `DEAD` reading gets the UNKNOWN
window instead of the immediate probe, because the done-but-lost-frame wedge it
stands for needs a turn that produced something; the log line and metric still
carry the oracle's `DEAD` and its evidence. So before a first frame the bound is
`watchdog.stale_window_secs` for UNKNOWN and DEAD, `watchdog.model_silent_probe_secs`
for `established_flat` and `platform_limited`, and `watchdog.tool_stall_hard_cap_secs`
for WORKING. After it, a DEAD reading probes at once, as it did after text. The per-chat `AcpClient`'s
90 s stale-turn gate ("Stale-turn gate" above) still starts only after text, unless a retryable provider line logged on stderr since the last frame arms it.

**Both idle clocks measure BACKEND silence, so consumer time is subtracted from them.** `_dispatch_events` is an async generator: it is suspended at its `yield` for the whole of a consumer-side await (a tool approval, an IM send, a hook), and `last_data_ts` does not advance while suspended. Charging that interval to the runtime lets the arm cancel a turn moments *after* a human approves a tool — and at that instant the tool has not started, so the oracle draws `UNKNOWN` or `DEAD`, and `DEAD` acts immediately regardless of the window. `prompt()` therefore times each park around its single re-yield (`_parked_since` → `_parked_total`, cleared in a `finally` so an abandoned generator does not read as parked forever), and the timeout arm subtracts the park accumulated since `last_data_ts` was taken. Both clocks take the correction from the baseline of the frame or touch they measure from, so it is exact.

**On the shared runtime both idle clocks are also SESSION-SCOPED.** `AcpRuntime._reader_loop` marks a frame `fanout_no_owner` when it fans an ownerless frame (no `sessionId`) out to more than one registered session — a lone session is the sole owner and stays unmarked, so a single-session runtime behaves exactly as before. The dispatch loop advances a session-attributable twin of the pair, `last_own_data_ts` / `parked_at_own_data`, only for an unmarked frame, and the **tool-idle clock**, the **stale clock** and the **post-compaction-failure budget** read that twin: a co-tenant's roster broadcast (`_kiro.dev/subagent/list_update`) does not defer any of them on traffic this session never produced. Both idle clocks also take the session's own keepalive stamp, `AcpSessionHandle.note_keepalive()`, which `AcpSessionProvider.touch_activity()` sets from `/api/session-keepalive` — the ping `wait`, `spawn_sub_agents` and `mcp_server_wait` send while they block, since a blocking tool emits no frame. A co-tenant's keepalive stamps only its own handle, so it never defers this session. The stamp records the consumer park accumulated up to the touch, an open park included, so the clock subtracts only park time after it and stays exact. Neither reads the runtime-wide `_last_activity`: every stdout line and every keepalive touch of any session on the process bumps it, so a principal blocked in `wait` or a sibling streaming text would keep a silent sub-agent turn's stale clock near zero and the turn would never be probed. Provenance, not the frame's method, is the discriminator — the same notification kind can arrive routed (this session's own progress) or fanned out (a co-tenant's), and only the runtime knows which. The events a marked frame yields carry that provenance to the consumer as `AcpEvent.runtime_global` — the roster, the compaction, clear and agent-switch notices, the steer echoes, and (by the stricter must-name-this-session test) the MCP registration notifications — so a consumer that measures this session's own activity or its startup can tell a co-tenant's frame from its own. A `session/update` names its session by protocol and is routed, so its events leave the flag clear. The one remaining over-count is deliberate and bounded per frame: a frame that arrives *during* either branch's oracle await voids that consult's verdict whoever owns it, because a frame still queued has no known owner until it is dequeued. The clock moves only for a frame proven to be this session's own: one a concurrent `_wait_for_response` buffered is counted in `_own_ingress_seq` when it is not marked `fanout_no_owner`, and one still queued is dequeued next, where the ownership check above decides. A co-tenant frame landing in the await therefore costs one tick and keeps the idle measured so far, so the next consult that no frame interrupts acts on the whole window; it never restarts the window. A keepalive that lands during the await voids the verdict the same way; it is attributed to this session, so it moves the clock to the touch's stamp.

**On the shared runtime a host sleep is not silence.** The tool-idle clock, the stale clock, the post-compaction-failure budget and an observed turn's wait for its `turn_start` read `platform_compat.awake_now()`, and so do the stamps they measure from: the last own frame, the keepalive touch, the failed compaction and the tool branch's last `WORKING` reading. On Windows `time.monotonic()` counts a sleep, so a turn silent across one would be probed or ended at wake; `awake_now()` leaves the sleep out there and is `time.monotonic()` on Linux and macOS. So are the consumer parks these clocks subtract, which `parked_for_secs()` and the oracle's `dispatch_parked_secs` read too, and the prompt's wait for its first event that `first_event_wait_secs()` reads, so a sleep is not reported as a stuck turn at wake either. The turn's own ceiling, the cancel grace and the per-chat `AcpClient`'s windows are on `time.monotonic()`.

**The turn's park is readable from outside the turn.** `parked_for_secs()`, `parked_since`, and `awaiting_permission` exist because this arm cannot report on itself: it only advances when a consumer pulls the generator, so a consumer-side await freezes it and it never executes again for that turn. `session.md`'s `stuck_turn` hook reads those accessors from a loop with its own timer, plus `first_event_wait_secs()` / `first_event_due_since`: the time since the prompt went out while no event has been yielded, set after the send and cleared at the turn's first own event (not a co-tenant's fanned-out frame or a watchdog-made terminal, the same test `record_turn_started` uses) and when the turn's stream ends. Answering a permission calls `_end_human_wait()`, which banks the human's thinking time into `_parked_total` and restarts `_parked_since`, so the in-band correction stays exact while the external reading counts only what the consumer itself has spent since the answer.

Both transports offload the oracle consult to `subprocess_executor()`, so both carry the same two obligations, and both discharge them through ONE shared guard — `liveness.consult_offloaded()`, which owns the prior-future check, the in-try submission, the submission-time exception callback, the shielded bounded await, and the degrade-to-UNKNOWN arm, so a fix to that sequence lands at both call sites at once (each caller keeps only which oracle check runs and where its tracked future lives). **One outstanding walk per liveness generation:** `_consult_oracle_offloaded()` tracks the submitted future and answers `UNKNOWN`/`"prior consult still in flight"` on any tick that finds it unfinished, so a `/proc` read wedged on a stuck fd does not add a blocked worker every `check_after_secs` to the pool teardown's `_get_child_pids` also draws from. The no-in-flight-tool answer is resolved *before* that guard, because it is pure handle state and needs no worker. Its exception is retrieved via a callback attached at submission — not in an `except Exception` arm, which `CancelledError` (a `BaseException`) would skip — so a probe that fails after its awaiter left is not recorded as an unhandled-asyncio crash. **Retire, don't `reset()`:** turn start in `prompt()` and every new tool dispatch call `_retire_liveness_state()`, releasing the tracked future *together with* the oracle (`LivenessOracle.fresh()`, so the per-session `wellness_sample_secs` survives). Splitting them either way is a defect: clearing the oracle in place leaves a detached walk writing into the live baseline (samples are keyed without a PID, and any nonzero delta counts as movement), while replacing only the oracle leaves a walk wedged in the previous generation answering every later tick "still in flight" so the new generation never samples its own process. The tool path has a sharper version of the first hazard than the capture path does: a walk carrying the *previous* tool's `ToolCallState` matches a descendant of the previous command and stores it as `_tracked_child`, after which `_check_shell_child` reports `WORKING "shell child N alive"` for the new tool against an unrelated process. Retirement is not a change to the cross-tick tracked-child contract itself — `fresh()` starts in exactly the state `reset()` produced, and the consult binds `self._oracle` at submission, so ticks after a boundary accumulate on the new instance as before.

**Before adding an await to a consumer branch**, read
`../../architecture/design-notes/tool-stall-watchdog-placement.md`. Both
watchdogs above are inside the generator, so a new consumer-side await silently
widens the class of failure neither of them can see; the note records which
failure classes are detectable here and which must be judged out of band.

**The in-flight bookkeeping both clocks read is bounded, and an eviction is the one case where it stops proving anything.** Every structure that holds a turn's calls with no terminal result yet -- the session handle's attribution map (`InFlightToolTracker`, its `ToolCallState` rows and the aux `InteractiveClassification` beside each), its output-seen set, and the `AcpClient`'s open-call set (`_dispatch.InFlightIdSet`) -- holds at most `MAX_ACTIVE_TOOL_CALLS` entries, the provenance caches' count bound by name, under one key (`_dispatch.liveness_key`: a `toolCallId` within `TOOL_CALL_CACHE_MAX_KEY_CHARS` as it is, a longer one or one spelling the `sha256:` prefix as its digest). Each retained string is cut at the point of retention (`MAX_RETAINED_TITLE_CHARS`, `MAX_RETAINED_NAME_CHARS`, `MAX_RETAINED_COMMAND_CHARS` keeping a long command's head and tail so the stall nudge's `> file` redirect survives, the same cut on the classifier's git editor hint); the output-seen set admits only a call the map still holds. At the cap the oldest entry is evicted and the call just dispatched is kept, so the judged call stays the one actually in flight. **After an eviction the turn is judged as an opaque tool in flight until it resets:** the evicted call may still be running, so an empty map does not arm the stale clock (`_no_tool_in_flight()`, `InFlightIdSet.possibly_open`) and the tool clock stays armed. On the handle the oracle then has no state to read and answers UNKNOWN, so a turn that wedges past the cap ends by the non-lethal tool-stall recovery after the full build-scale window (`tool_stall_suspect_secs` under `tool_stall_hard_cap_secs`), the same forbearance any opaque in-flight tool gets, never by the quicker stale probe; on `AcpClient` the blanket `_TOOL_STALL_TIMEOUT` applies. The cost -- that window instead of the stale window for one runaway turn -- is accepted because a turn cannot legitimately hold that many open calls. The overflow is counted and said once per turn: the next turn's reset warns with the bound and how many entries the turn dropped.

### Platform evidence matrix (declared degradation)

The oracle's evidence differs per host, and every gap is DECLARED rather than
inferred: an absent row never yields `DEAD` or `STUCK_INPUT`, and never yields
`WORKING` on process liveness alone. The table is the contract the module
docstring of `acp/liveness.py` carries and `test_acp_liveness*.py` pins
(RFC `rfc-overload-resilience.md` §14.9).

| Evidence | Linux (`/proc`) | macOS (`libproc`) | Windows (Toolhelp) | Declared degradation |
|---|---|---|---|---|
| process tree | `task/*/children` (`iter_descendants` for best-effort verdicts; strict full-branch walk for cleanup) | `proc_listchildpids` (`LibprocBackend`, including direct-child cleanup proof) | Toolhelp32 snapshot (`WinProcessBackend`), shell tools only, to prove life | Windows: every MCP tool verdict, and every shell verdict but a moving tree, is `UNKNOWN` tagged `platform_limited`, bounded by the no-progress budget |
| shell child match / exit | cmdline + `starttime` | argv/path + start time | absent (image names only, no argv) | Windows: never `DEAD`, never `shell_child_absent` |
| subtree movement | CPU jiffies + IO bytes | CPU ns only, at least one 10 ms tick per sample | shell tool: CPU of the processes started since the dispatch, 10 ms floor; otherwise root-pid CPU (model-wait probe only) | a moving subtree is `WORKING` on any host: "no output" alone never kills a task whose CPU/IO moves |
| blocked on stdin (`STUCK_INPUT`) | `wchan` + blocked fd; a stdin pipe reader whose pipe has a live writer in the watched subtree (`producer \| consumer`) is a producer wait, not `STUCK_INPUT` (procfs only) | absent | absent | a live tracked shell child whose subtree is FLAT (real two-sample delta) is `UNKNOWN` tagged `platform_limited`, never `WORKING` — "alive" is never sufficient for indefinite deferral |
| socket / LLM wait (`established_flat`) | `/proc/net` established → `UNKNOWN` or `DEAD` | absent → `UNKNOWN` tagged `platform_limited`, never `DEAD`; probed past `model_silent_probe_secs` | absent | same |
| socket / remote call (`remote_flat`) | fd inodes + `/proc/net` established, non-loopback peer, in the in-flight tool's own server subtree → `UNKNOWN` tagged | `PROC_PIDFDSOCKETINFO` established, non-loopback peer, in the in-flight tool's own server subtree → `UNKNOWN` tagged | absent → never tagged | same |
| business progress | stream events, `kirocrew/status` | same | same | platform-independent; outranks every row above |

Consequences in the dispatch loop: `platform_limited` is an `UNKNOWN`, so
the standard bounded budget governs it — `tool_stall_suspect_secs` capped by
`tool_stall_hard_cap_secs` — exactly as for any untagged `UNKNOWN`. The one
narrowing keyed on it is conditional on the tool layer: when the dispatched
shell command was classified prompt-shaped (below), the window narrows to
`stale_window_secs`, because that is the case the missing stdin evidence would
have answered. The tag has its own closed metric bucket
(`evidence_class=platform_limited` on `kirocrew.watchdog.action`) so the
degradation is visible in telemetry rather than folded into `degraded`.

### Interactive-command policy (W4 `waiting_input`)

The tool layer classifies a SHELL command **before** it runs
(`liveness.classify_interactive_command`, keyed on the trusted
`AcpEvent.shell_command`, never the LLM-authored title). The classifier is a
table of known programs, not a rewrite of arbitrary flags: pagers (`less`,
`man`, `git log|diff|show|blame|…` without `-P`/`--no-pager` and with a
terminal stdout), editors (`vim`, `nano`, `git commit` without `-m`, `git
rebase -i`, a git sequencer `--continue` (`rebase`/`cherry-pick`/`merge`/`revert`) without `--no-edit`, and `git revert` without `--no-edit`/`-n`/`--no-commit`; a command whose `GIT_EDITOR`/`core.editor` is `true` or `:`, or whose `GIT_SEQUENCE_EDITOR`/`sequence.editor` is set for `rebase -i`, is not treated as an editor), REPLs that read stdin when given nothing to run (`python`,
`node`, `psql`, `cat`, …; a program after a single `|` reads the previous
segment's output, not the tool's stdin, so `build | cat` is not one; a
database client (`psql`, `mysql`, `sqlite3`) counts as given something to run
only with a command (`-c`, `-e`, or sqlite3's SQL word), a script file,
redirected input or a version, help or list option, not a database name or
connection options; a backslash-newline continues the same command),
package-manager confirmations (`apt-get install`
without `-y`, `pacman -S` without `--noconfirm`, `pip uninstall`, `npm init`,
…) and credential prompts (`sudo` without `-n`, `ssh`/`scp` without
`BatchMode=yes`, `gpg` without `--batch`, `docker login`, `gh auth login`, `aws
configure`). It yields an `InteractiveClassification` — `risk`, `program`,
`reason`, a non-interactive **hint**, `side_effecting` — carried on
`ToolCallState.interactive_risk` and `AcpSessionHandle.inflight_interactive`.
A pager is advisory only (under the tool, stdout is a pipe, so a pager degrades
to `cat` on its own); the other four classes are `INTERACTIVE_NARROWING_RISKS`.

On Windows each segment's program word is read the way Windows runs it
(`program_name.windows_program_name`, the fold the batch write guard also
applies): `git.exe`, `GIT.EXE`, `Git` and `C:\tools\vim.exe` classify as `git`
and `vim`. POSIX keeps the exact, case-sensitive `/` basename. The oracle's
`first_program` and process-row match keep that basename on every platform: the
Windows shell check reads no argv (`_check_shell_child_windows`), so they never
see a Windows spelling.

The classifier never rewrites the command. The repo has no environment layer on
the ACP tool path — the hook gate (`ToolHookResult`) can only allow or deny, and
the `GIT_PAGER=cat` layer in `dashboard/terminal_commands.py` serves the human
terminal — so `PAGER=cat` / `-y` / the ssh options are PROPOSED via the hint the
recovery nudge carries, not applied. Applying them at the harness is a
follow-up seam, not a matcher's job.

The ssh hint does not propose `BatchMode=yes`. The hint proposes `-o
StrictHostKeyChecking=yes -o NumberOfPasswordPrompts=0 -o
PasswordAuthentication=no -o KbdInteractiveAuthentication=no` instead, aimed at
the prompts ssh_config(5) says BatchMode disables: password prompts and host key
confirmation. The classifier still counts only `BatchMode` as proof that ssh will
not prompt. A command using the proposed options stays prompt-shaped, because a
FIDO/sk key PIN or an encrypted key's passphrase may still be asked for under
them, and the conservative reading keeps the shorter stall window.

**Post-stall classification.** When the tool branch acts, the stall is a wait
for input on exactly two grounds: the oracle's own `STUCK_INPUT` (Linux), or a
`platform_limited` no-progress verdict on a command whose classification is
narrowing-eligible. Either yields an `EVENT_STRUCTURED_STATUS` carrying a
`StructuredStatus{phase=waiting, wait_reason=waiting_input,
origin=liveness_oracle, cancellable=True, resumable=False, safe_retry}` **before**
any action, so a scheduler can release the lane slot on it; a flat build with
no interactive classification stays an opaque tool stall (no status). Then
`WatchdogSettings.interactive_command_policy` decides: `cancel` (the default —
today's non-lethal `session/cancel` + `STOP_REASON_TOOL_STALL`, or
`STOP_REASON_STALE_RECOVER` on an unanswered cancel, whose terminal
carries the same `status`), or `wait` (keep the turn open for real input; the
blocked process is kept and its residency stays charged; the bound is the
turn's own ceiling, i.e. the task's `deadline_at` — the hard cap does not
cancel a declared input wait). Neither policy answers anything: no `yes`, no
Enter, no synthesized stdin. `safe_retry` is True only when the classifier's
read-only verdict holds AND the call streamed no output
(`_tool_output_seen`); a command that printed may have acted, so a
non-interactive retry is never proposed as safe, and any retry stays inside the
already-granted approval scope with the original parameters. The config key
behind the policy is `agent.interactive_command_policy` (`config/sections_agent.py`,
read by `_load_watchdog_settings`); the snapshot field is the seam.

### Structured status protocol (`kirocrew/status`, version 1)

Existing signals are reused as-is — `session/update` for tool-call
start/complete and agent text, `_kiro.dev/metadata` for the harness
`stopReason`, `_kiro.dev/subagent/list_update` for native sub-agent identity,
MCP `notifications/progress` routed per request by `mcp_gateway/backend_routing.py`.
None carries a wait reason or a resume condition, so one versioned extension is
added under `params._meta["kirocrew/status"]` (or the inner `update._meta`,
where kiro-cli carries `_meta.kiro`):

```text
"kirocrew/status": { version: 1,
  task_id, session_id, parent_id, tool_call_id, generation,
  phase: starting|running|waiting|recovering,
  wait_reason: waiting_input|waiting_permission|waiting_dependency|waiting_children|retry_wait   # iff waiting
  dependency_scope, retry_at (epoch secs),
  progress_source: tool_output|stream_event|checkpoint|process_evidence,
  cancellable, resumable, safe_retry,   # each defaults False: saying nothing grants nothing
  checkpoint_ref }
```

`StructuredStatus.from_meta` (`acp/types_status.py`, re-exported by `acp/types.py`) owns the shape and the version
gate: an unsupported `version` rejects the WHOLE frame (a newer schema is never
half-applied), an unknown `phase` or a non-vocabulary `wait_reason` rejects it,
a `wait_reason` outside the waiting phase is dropped, non-bool capabilities are
False, a non-int `generation` is 0, a non-finite `retry_at` is None, string
fields are bounded to 512 chars and unknown fields are ignored. The parsed
record is an `AcpEvent(kind=EVENT_STRUCTURED_STATUS, status=…)` and
`AcpEvent.status` also rides a tool-stall terminal (above).

**Origin rule** (`AcpSessionHandle._structured_status_event`): a status is
trusted only from the execution layer of the session it names. It is accepted
iff the frame was ROUTED to this session (`msg.fanout_no_owner` is False — an
ownerless frame fanned out to several co-tenants names no owner), the frame's
`sessionId` is this handle's (a child-routed frame is rejected as
`child_origin`: the native child's boundary is the parent, see below), the
frame is not a model-text frame (`agent_message_chunk` / `agent_thought_chunk`
— a wait is never created by anything arriving alongside prose), the
extension's `session_id` is empty or equal to this session's, and the version
gate passes. Model text that spells out the wire shape is text and nothing
else. Every rejection is counted per reason (`status_rejections`) and logged as
`status_rejected` once per reason per turn; an absent extension is silent. An
old harness that never sends the frame degrades to today's evidence — transport
heartbeat, process liveness, stream events — which the oracle already separates
from business progress.

**MCP side (not implemented).** Only the ACP `session/update` `kirocrew/status`
carrier is parsed. The MCP carrier — the same object as `_meta.kirocrew_status`
on a `notifications/progress` sibling for a tool's `progressToken` — is not
parsed. If it is added, the parser is shared (`StructuredStatus.from_meta` over
the `_meta` dict), and the origin check is "the routed `progressToken` belongs to
a tool call this session issued"; the gateway backend already routes that
notification to the requesting session. A tool result body containing the shape is content, never status.

**Consumers.** `providers/acp_turns.py` forwards `AcpEvent.status` unchanged. The main chat's tool-stall continuation (`_turn_stop_recovery` in `chat_turn/stop_recovery.py`) takes `stuck_input` from `status.wait_reason == waiting_input` on the terminal completion before the evidence-text marker; the sub-agent run loop yields its lane slot on an `EVENT_STRUCTURED_STATUS` frame with `waiting_input` (`WaitRecord.input(tool_call_id)`, residency kept — [subagent.md](subagent.md) § Typed input wait) and steers its recovery prompt from the same field.

### Harness-native subtasks: inventory and recovery boundary

Inventory of what each backend exposes for subtasks that run INSIDE the harness
(kiro-cli `use_subagent`, the Claude adapter's in-harness task tool), as
opposed to `spawn_run` / `spawn_sub_agents` tasks Kiro Crew manages
(RFC §14.8, parity row H16 in
[harness-parity.md](harness-parity.md); pinned by
`test_native_subagent_boundary.py`):

| Backend | Identity | Tool events | Cancel | Resume | Counting / scheduler treatment |
|---|---|---|---|---|---|
| kiro-cli (`ACP_BACKEND_KIRO`) `use_subagent` | yes — `_kiro.dev/subagent/list_update` roster (`sessionId`, `status`), and child-routed `session/update` / `_kiro.dev/session/update` frames carry the child `sessionId` (`AcpEvent.sub_session_id`) | attributable: child frames are parsed with the shared parser into origin-scoped caches and re-tagged `EVENT_SUBAGENT_ACTIVITY`; child approvals surface on the PARENT with `sub_session_id` set (`subagent_manager/run_turn.py` `_run_inner_impl` counts them separately) | parent only — `session/cancel` on the parent session takes every child | none independent of the parent | not a task row. `AcpSessionHandle.native_child_sessions` counts child ids seen this turn through `_note_native_child` at three execution-layer seams — the child-routed branch of `_handle_update`, the `_kiro.dev/session/update` child stream in `_dispatch_events`, and the `subagent_list` roster when this handle is its sole owner (`fanout_no_owner` False; a fanned-out roster is counted on nobody) — never from model text. No `HostBudget` charge, because a child lives inside the parent's already-charged runtime process; `report_native_children(budget)` reports the count as `uncharged["native_children"]`. Recovery boundary = the parent session. A child-routed `kirocrew/status` is rejected (`child_origin`), never re-attributed |
| KAS (`ACP_BACKEND_KAS`) | yes — `_meta.kiro.agentSubtaskId` / `pipeline` on parent `tool_call` frames (`_handle_kas_subagent`), roster keyed by `agentSubtaskId` | child nested tool frames emit an activity prefix and populate the caches | parent only | none | same boundary as kiro-cli; every roster entry (individual `agent-subtask` frame or pipeline stage) is counted through the same `_note_native_child` seam |
| Codex (`ACP_BACKEND_CODEX`) native subagents | yes, once the client declares `clientCapabilities.subagents` (`CODEX_CLIENT_CAPABILITIES`): each child is announced by a lifecycle `session/update` ON the session that spawned it -- `subagent_spawned` / `subagent_state_update`, keyed on `subagentSessionId` -- and streams its own work under its own `sessionId`. No other lifecycle shape is read until an adapter sends one. A continued child is announced again under `<id>:generation:N`. `_handle_announced_subagent` keeps the roster (`_announced_subagent_roster`, row shape of the KAS roster plus `parentSessionId` for a nested child) and emits it whole as `EVENT_SUBAGENT_LIST`. An adapter built on ACP SDK 1.x drops the declaration while parsing `initialize`, so codex-acp 2.2.2 and older still send only "Start/Complete subagent" tool rows; `_handle_legacy_codex_subagent` reads their `rawInput` (`agentThreadId`, `agentPath`, `activityKind`) into the same roster instead of rendering them, and such an adapter sends no child output | child frames reach the parent through the runtime's announced-child route and take the same child-routed branch of `_handle_update` as kiro-cli's | parent only | none independent of the parent; a continuation is a new generation id, so a new card | same boundary as kiro-cli; announced ids are counted through `_note_native_child` |
| Claude backend (`ACP_BACKEND_CLAUDE`) | yes — `AcpClient` declares `subagents`, so claude-agent-acp announces each child on the parent (`subagent_update`: the child `sessionId`, title, description and state) and sends the delegated prompt (`session_message`, whose `messageId` is the Agent call's `toolCallId`) and the child's own frames under the child's sessionId; read by `client_native_children` into the same roster shape the cards take | attributable: a child's tool call yields an `EVENT_SUBAGENT_ACTIVITY` prefix and then continues to the ordinary tool path, as a kiro-cli child's does on `AcpClient`; a child's text becomes `EVENT_SUBAGENT_ACTIVITY`, never the parent's text; its other frames are dropped | parent, and one child at a person's Stop on its card when the adapter granted it `capabilities.cancel` (`AcpClient.cancel_native_child`) | none | same boundary; the child ids and Agent-call links are kept under `NATIVE_CHILD_ROSTER_CAP` with the overflow counted and logged at the next turn; a child past the cap gets no card, its text is dropped and its tool calls render as ordinary rows. On the shared runtime the session handle reads the same form (`session_handle_claude_children`, with the client's functions) and `report_native_children` reports this turn's claude children as `uncharged["native_children"]`; the ids outlive the turn, so the count reads the turn's roster, as on the client, and a working child keeps its redactor across parent turns until it ends or a cancel stops it. A resume naming one misses as an unknown conversation. On a session that declares nothing, the Task tool is an ordinary `tool_call` on the parent and the liveness oracle bounds the parent turn identically (`test_claude_backend_counts_no_children_but_oracle_still_bounds_the_parent`, `test_claude_native_subagent_cards.py`) |
| `spawn_run` / `spawn_sub_agents` (all backends) | task rows (`taskq`) | yes | per task | per task (continuable) | full scheduling. A `spawn_run` child that itself uses `use_subagent` is the boundary for ITS native grandchildren: they are counted on the child's handle only, never on the grandparent |

The minimal recovery boundary for every native subtask is therefore the parent
session: it is counted there, cancelled there, and recovered there. Concretely:

- **Counted, bounded.** `native_child_sessions` holds at most
  `NATIVE_CHILD_ROSTER_CAP` (4096) distinct ids per turn; ids past the cap are
  counted in `native_child_overflow`, not stored. Non-string, empty, over-long
  (>128) and own-session ids are ignored. Both reset at the top of every turn.
  That set is the SINGLE bound on every native-child store on the handle:
  `_note_native_child` **returns** whether the id is tracked after the call
  (True also for the ordinary re-report of a known id, so its row still
  updates), and the KAS display roster `_kas_subagent_roster` writes a row only
  for a True answer. A row the counted set does not hold could never be
  recognised as a duplicate, so it would reintroduce exactly the unbounded
  growth the cap refuses — and the parent's own id, refused by the count, must
  not render the session as a sub-agent of itself. The frame stays a PARENT
  sub-agent frame either way and still emits its `EVENT_SUBAGENT_LIST` (returning
  `None` would re-render it as an ordinary tool call). A row cap bounds memory
  only when the row does too, so every backend-authored display string STORED in
  a row (name, title, status) is clipped to `NATIVE_CHILD_LABEL_CAP` (512) at the
  write, not at a render site downstream.
- **Never charged.** `HostBudget.report_uncharged(kind, count, label=)` records
  observed-but-uncharged residency per `(kind, label)` — idempotent (a re-report
  replaces), zero removes, 256 labels per kind — and `snapshot()["uncharged"]`
  exposes `{kind: total}` for health ("native children (uncharged)"). It touches
  no `procs` / `rss_mb` / `fds` counter and no admission decision; a parent with
  200 native children admits exactly what it admitted with none, and contributes
  one `record_start` / one `record_completion` to the adaptive controller, so
  the timeout-rate signal cannot be tripped by fan-out.
- **Never a lane slot or a task row.** The handle module imports neither
  `taskq` nor `admission` (structural pin), and a child's frames yield only
  `EVENT_SUBAGENT_ACTIVITY` / `EVENT_SUBAGENT_LIST` — no `EVENT_TOOL_CALL`,
  `EVENT_COMPLETE` or `EVENT_STRUCTURED_STATUS` a runner would act on.
- **A KAS child's finished call.** On the FIRST terminal frame of a KAS child's
  nested tool call (status in `TERMINAL_TOOL_STATUSES`, or `completed`), its
  `EVENT_SUBAGENT_ACTIVITY` event also carries these existing `AcpEvent` fields,
  copied from the shared parser's result and the call's caches before they are
  released (`acp/kas_child_finished.mark_child_call_finished`): `tool_final`,
  `tool_status`, `tool_output`, `hook_tool_output`, `hook_tool_output_cut`,
  `is_shell`, `tool_name`, `mcp_server_name`, `harness_tool_id`, and `title` (the
  last title the call's frames stated, as the
  shared parser normalizes it, redacted: a shell call titled "Run Command" on the
  wire carries its command, as the parent's own tool row does; cut to 512
  characters, for display only), and `hook_subject`, the same parser title uncut,
  which every consumer below hands its `PostToolUse` matcher, so a hook meets a
  child's long command as it meets the parent's. The subject cache is bounded by
  entry count, and a subject longer than the per-call payload ceiling is not kept
  at all (logged), never cut; a call whose subject was not kept is matched by
  its finished frame's own uncut title, or by none (logged), never by the cut
  display text. A later
  terminal frame of the same call, and every non-terminal frame, carries none of
  them; the per-handle set that records marked calls is cleared with the turn's
  other per-call caches. `is_finished_child_call` reads the mark; its application-side form
  (`agent_sdk/kas_child_finished.py`) also requires the session's backend to be
  KAS by positive identity, so a same-shaped event on another backend is never a
  finished child. Three consumers
  fire the session agent's `PostToolUse` on it, once, with the same redaction,
  2000-character output cut and names as for the turn's own call, and drop the
  hooks' output as they do for that call: the dashboard turn
  (`chat_turn/tool_results._on_child_tool_finished`), a channel turn
  (`messaging/tool_hooks.ChannelTurnHooks.on_child_result`) and a Kiro Crew
  sub-agent run (`subagent_manager/run_turn.py`). The dashboard turn also writes
  the call's `tool_invocation` audit row there (redacted title and kind,
  `metadata.sub_agent`, no argument). Every other consumer of the
  event reads only `sub_session_id`, `tool_call_id`, `title` or `text`
  (`messaging/directive_tracker`, `acp/client_turn`) or routes it by kind.
- **One cancel.** `cancel()` sends a single `session/cancel` naming the parent;
  the tool-stall watchdog recovers a stalled parent with that same single cancel
  however many children it fanned out. No recovery path sends a per-child cancel; a person's Stop on a claude child's card is the one per-child request (`AcpClient.cancel_native_child`).
- **No independent resume.** `native_child_resume_refusal(conversation_id)`
  returns a typed `native_child_not_resumable: <id> is a harness-native child of
  session <parent> …` for a `spawn_continue`-style resume naming a child id, or
  `None` when the id is not this handle's child.
  `ContinuationCoordinator.native_child_resume_refusal` asks every live
  handle (the session provider's `client`) and `continue_conversation` returns
  that typed error BEFORE the `conversation_gone` lookup miss;
  `POST /api/spawn/{id}/continue` and `/steer` answer 409
  `native_child_not_resumable` for such an id (404 `conversation_gone` /
  `not_found` stay for ids nobody owns).
- **Recognised under the SAME cap, and the refusal says which.**
  `AcpRuntime._snapshot_subagent_sessions` recognises at most
  `NATIVE_CHILD_ROSTER_CAP` distinct ids from a `subagent/list_update` — the same
  number the handle counts under, never a tighter per-frame slice. Membership is
  what the routing branch decides a child's approvals on, so a tighter bound
  would split ONE announced roster into two governance classes by list position:
  an unrecognised id's `session/update` is a counted drop (empty caches, so every
  auto-approve path falls to the interactive card) and its permission request is
  auto-rejected without reaching the approval pipeline. Ids past the cap are
  counted in `_subagent_roster_overflow` and reported through
  `_note_roster_overflow`, which is **loud once per truncation EPISODE and
  throttled after that** — never one record per truncated id, and never one per
  FRAME. Both would be the retention hazard the drop counter below exists to
  avoid, one level louder: per id, a single backend-controlled frame is worth
  thousands of WARNING lines; per frame, `subagent/list_update` is a
  backend-controlled notification kiro-cli re-broadcasts on every child status
  change, so above the cap the warning is a steady state at the backend's frame
  rate. Measured on the handler with the throttle removed: 10 over-cap snapshots →
  10 identical WARNING records (~245 message bytes each), with the tail count
  holding at 40 — the log VOLUME grows, the number does not. So the first
  truncated snapshot of an episode is a `WARNING` naming the count (a truncated
  tail is otherwise indistinguishable from a roster that never named those
  children, and an operator must see it to decide whether to raise the cap), and
  every later truncated snapshot is tallied into one throttled `DEBUG` summary
  carrying how many snapshots repeated and the LARGEST tail they named. The
  summary rides the same interval as the unroutable-frame summary below
  (`_ROSTER_OVERFLOW_SUMMARY_INTERVAL_SECS` is bound to
  `_DROP_SUMMARY_INTERVAL_SECS`, 60s) and the same shape: a monotonic window, no
  timer task on the demux loop, and a residual flush — on the episode's end and in
  `_reader_loop`'s `finally` — so a storm that stops inside one interval still
  reports more than its first frame. The peak, not the latest tail, because sizing
  the cap reads the worst case. The auto-reject reason then names which case it
  was: `roster_overflow_auto_reject` when the last snapshot truncated,
  `unregistered_session_auto_reject` when it did not, so the one signal that a cap
  truncation cost a real approval is not lost in ordinary unknown-session traffic.
  The COUNT is SNAPSHOT-scoped — the frame is the backend's full list, so it is
  replaced (idempotent under a repeated roster, even above the cap) and cleared
  when the owning session unregisters; a sticky count would invent cap pressure on
  a runtime whose roster is empty. The LOG is EPISODE-scoped, and the episode's
  boundary is exactly that count returning to 0: a roster inside the cap, or the
  owner unregistering. One lifetime governs both halves of the same signal, so the
  loud line and the auto-reject reason can never disagree about whether the cap is
  under pressure, and the first truncation after a recovery is loud again rather
  than swallowed. A plain per-interval re-arm is the alternative and is what the
  drop counter does, but that summary is `DEBUG`: re-arming a WARNING on a timer
  restates it every interval for as long as the steady state lasts, which is the
  volume being removed. One residual stated rather than implied: a tail that GROWS
  inside one episode (40 ids, later 40000) is loud only at its first value, and the
  growth shows up as the summary's peak at `DEBUG`; re-warning on growth would need
  a second threshold, i.e. a second throttle shape in a module that already has
  one. A second residual, on ownership: a roster that arrived FANNED OUT (several
  sessions registered, so no owner is provable) has no owner to unregister, so it —
  like `_subagent_sessions` itself, whose lifecycle this shares — survives until
  the next snapshot, and a denial in that window is attributed to a cap truncation
  nobody owns. Attribution only: routing still requires a provable owner. Pinned by
  `test_native_subagent_boundary.py` (the cap and the two reasons end to end) and
  `test_acp_runtime_native_children.py` (one warning per episode however many
  frames re-announce it, the throttled summary's count and peak, both ways an
  episode ends re-arming the warning, and the attribution expiring with the
  snapshot that earned it).
- **Observed, not scheduled.** On a shared runtime with several registered
  sessions, an unannounced child frame names no owner and is dropped (counted by
  `_note_dropped_frame`); the count is best-effort and a display never implies
  the scheduler can pause one child. `AcpRuntime.routes_roster_children_to(session_id)`
  says whether that route is open for a session now (it is the one registered
  session, and the roster naming the children arrived while it was), and
  `AcpRuntime.unrouted_child_frames()` how many frames naming a session have
  reached no session so far (dropped, or answered fail-closed by the runtime);
  the per-call silence timer reads both before it judges a native sub-agent call.
- **A child announced ON a session routes to that session.** The runtime learns
  announced children only for a harness whose `client_capabilities` declares
  `subagents`: codex, from its `subagent_spawned` / `subagent_state_update`
  lifecycle frames (the handle's lifecycle intercept is gated on
  `ACP_BACKEND_CODEX`), and claude, from `subagent_update`, whose `sessionId` names
  the child; a claude child's route is kept until its owner leaves, because an
  idle claude child can still be messaged. A lifecycle
  frame names its owner, unlike the ownerless kiro-cli roster, so
  `AcpRuntime._note_announced_child` maps the child id to the registered session
  the frame arrived on (a nested child, announced on a child's id, maps to the
  same root owner) in `_announced_children`, before the frame itself is routed.
  The child's `session/update`, `session/request_permission` and
  `elicitation/create` frames then reach
  that owner even while other sessions share the runtime, under the same
  governance as the roster route (`_route_owned_child_frame`: routed while the
  owner's turn is active; between turns a permission is answered fail-closed, a
  question is declined and an update dropped). A child's question no registered
  session owns (a child past the announcement cap, or never announced) is declined
  at once on every backend instead of left unanswered. Each decline waits on the
  shared answer-task bound (`_wait_for_answer_capacity`) and is SEL-recorded under
  `mcp_elicitation` with outcome `decline`, keyed on the owner (the child's own id
  when there is none), naming the child and the reason (`owner_no_active_turn`, or
  the roster-overflow / unregistered reason the permission answer uses). On the
  claude handle, a child's `subagent_update` that a turn-start drain discards is
  first applied to the child's row, so a child that ended between turns shows
  ended. The first announcement wins, a registered session is never
  taken as a child, the map holds at most `NATIVE_CHILD_ROSTER_CAP` ids (refusals
  counted in `_announced_overflow`, which selects the overflow reject reason), a
  codex-acp 2.2.x terminal `subagent_state_update` releases that child's route,
  and the owner's ids leave with it on unregister. Pinned by
  `test_codex_native_subagent_cards.py`, whose fixtures are reduced live captures
  of codex-acp 2.2.3-preview.23 and 2.2.2, and, for claude and the question
  declines, by `test_claude_shared_children.py`.

The UI showing per-child cards (`_native_subagent_sync` in `chat_turn/native_cards.py`)
never implies the scheduler can pause or restart one child; a backend that later
exposes per-child cancel/resume is integrated by adding a row adapter. On a
shared runtime, recovery of the parent rebuilds only that session handle, never
the runtime shared with unrelated sessions.

### Model-substitution advisory

The claude-agent-acp adapter can answer `session/new`, `session/load` or `session/set_config_option` with a `-32603` error that is an *advisory* that policy substituted a different model, not a fatal failure. `_is_model_substitution_advisory()` (with `_extract_advisory_detail()` for the human-readable reason) recognizes this shape, and the session stays alive on the substitute model instead of tearing down — a real fatal error still propagates.

## Session Update Handling

**Claude's checklist, notices and mode changes.** On a backend in
`ACP_BACKENDS_PLAN_CHECKLIST` (claude, codex) / `ACP_BACKENDS_HARNESS_NOTICES` (claude) `plan`,
`notice` and a mode-changing `current_mode_update` of the client's own session are
read, not plumbing-only: `plan` as a read-only `EVENT_TODO_UPDATE`
(`acp/plan_checklist.py`), the other two as notices (`acp/harness_notices.py`); a
`notice` reaches every text reader as its text form. `notice` and the native
compaction pair `compaction_update` / `compaction_summary_chunk` are in
`KNOWN_SESSION_UPDATES`, so claude logs neither as unhandled. See
claude-code-provider, *Claude Code's checklist* and *Claude's notices and mode
changes*.

`_extract_text_chunk()` handles two update types for text streaming:

- `agent_message_chunk` — standard text/content. Detects `type: "thinking"` or `"reasoning"` content blocks for extended thinking (kiro-cli style).
- `agent_thought_chunk` — dedicated reasoning update emitted by `claude-agent-acp`. Always treated as thinking content.

`_track_usage_update()` tracks context window usage from `usage_update` session events, reconciling the frame via the shared `parse_usage_update()` (flat `update.used`/`update.size` primary, nested `update.usage.*` fallback) so `AcpClient` and `AcpRuntime` read the same shape regardless of which kiro emits. A `KNOWN_SESSION_UPDATES` frozenset in `acp/types.py` suppresses false "unhandled session update" logs for plumbing-only update kinds (`plan`, `available_commands_update`, `current_mode_update`, `config_option_update`, `session_info_update`, `user_message_chunk`, `tool_call_update`). Only genuinely unknown kinds are logged. `AcpClient._handle_config_option_update` is the one place that stores a `config_option_update`'s `configOptions` on `AcpClient` (the start and new-conversation drains, which apply no native-child filter, and `_track_usage_update` all call it): its `configOptions` replace `_acp_config_options` only when the frame names this client's own `sessionId`, names none, or arrives before the client has a session id, the same test the other per-session readers on `AcpClient` apply. A frame naming another session changes nothing stored, and the handler answers False for it. On a member of `ACP_BACKEND_FORBIDDEN_MODES` the start and new-conversation drain (`_capture_config_update`) then keeps that update in `_drain_mode_reports`, beside its mode reports, so `_refuse_session_config_drift` still reads it and a permission value it reports off its routed value still stops the session before the first prompt. The in-turn readers keep nothing: their own per-frame tripwire reads each frame. claude-agent-acp sends each subagent's model-only list under the child's sessionId, also while `session/load` replays a transcript, and a `session/load` that failed before its `session/new` fallback leaves buffered frames naming the session that did not load; applying either dropped the parent's `effort` option, so `supports_config_option("effort")` answered False and the saved level was never pushed. The comparison is by session id, so it holds on every backend that runs on `AcpClient`. On the **KAS backend**, four of these are not plumbing-only: `current_mode_update`, `config_option_update`, and `session_info_update` are consumed as display signals, and `available_commands_update` is kept (bounded and scrubbed by `client_transport.bounded_commands`, on `AcpClient` and on the shared runtime's handle) for the slash gate's advertised-prompt forward (`ACP_BACKENDS_ADVERTISED_PROMPT_COMMANDS`). KAS folds signals that kiro-cli sends as separate top-level `_kiro.dev/*` methods (agent switch, per-turn metadata, compaction status) into these `session/update` discriminants, so a KAS-gated branch in `AcpSessionHandle._handle_update` maps `current_mode_update` → agent-switch echo, `config_option_update` → effort-option state, and the `session_info_update` `_meta.kiro` union (`context_usage` → context meter, `turn_completion` → per-turn credits and the turn's backend `requestIds`, both assigned per frame by `kas_wire.turn_credits` / `kas_wire.turn_request_ids` onto `AcpPromptStats.credits` / `.request_ids` (with `.request_ids_dropped` counting the entries left out), `summarization_*` → compaction status), and keeps `available_commands_update`'s list on the handle. KAS sends that list after the `session/new` answer and after each prompt's answer, outside any turn, so the init drain and readiness barrier (`_apply_init_notification`) and the pre-turn drain's between-turn-state branch keep it too, through the same `session_handle_kas` writer. kiro-cli never emits these discriminants, so the branch is gated to KAS only and the kiro path is untouched. Every KAS `session/prompt` also carries `_meta.kiro = {contextBreakdown: "summary", ttft: true}` (`acp/kas_profile.py`, `PROMPT_META`; no other backend is sent a `_meta`), so the engine measures the turn: `turn_completion` then carries `contextBreakdown` (the turn's LAST model request split into categories, in characters) and the turn's first displayed `agent_message_chunk` / `agent_thought_chunk` carries `ttft` (four epoch-ms stamps). While a prompt is in flight the handle keeps only their numbers on `AcpPromptStats.kas_profile`, which `carry_over()` drops at the next prompt; a frame outside a turn, one marked `replay: true` (every recorded turn is replayed on `session/load`) and a sub-agent's frame (`agentSubtaskId`) are not kept. Summary mode, not detailed: detailed only adds named items (steering files by path, MCP servers, tools), about 3 KB a frame against 1 KB, and nothing reads them. The dashboard turn's closer writes the profile as `context/measured` (see the crew log emitter spec).

**Context-window backfill.** kiro 2.10+ metadata may carry only a context-usage *percentage* (no absolute token counts). `_backfill_context_window(pct)` derives the window and used-token counts from the central `model_registry.model_window(self._resolved_model_id or self._model)` authority (gated on `has_known_window` so an unknown model is never backfilled with a guessed window) and the percentage, so the dashboard token text still renders when only a percentage arrives. `_resolved_model_id` begins as `models.currentModelId`, then becomes a successfully dispatched non-default startup override or explicit switch, whether it uses `session/set_model` or `session/set_config_option`; a policy-substitution advisory on the latter records the model actually served for that request only. Automatic and unusable routes retain the backend-reported default.

**Per-turn kiro billing credits.** `_track_metadata()` parses each `_kiro.dev/metadata` notification (the session handle's through the shared `parse_metadata()`), capturing `meteringUsage` entries with `unit=="credit"` (kiro bills in credits; token fields are 0 for the acp provider) into `AcpPromptStats.credits`, accumulated across the turn and surfaced on `EVENT_COMPLETE`. Credits read between turns by `wait_for_compaction()` and `_drain_post_compaction_metadata()` (`between_turns=True`) are held in `_between_turn_credits` and added once to the next turn's stats right after `carry_over()` in `send_message_stream()`, `_dispatch_events()` and `_read_prompt_response()`. `rekey()` drops the held amount. kiro-cli answers a cancelled prompt before the metadata frame that bills it, so on a kiro `cancelled` answer the shared runtime's `_dispatch_events()` reads that frame through `_drain_post_compaction_metadata()`, bounded by `_CANCELLED_TURN_METERING_GRACE_SECS`, before it yields `EVENT_COMPLETE`, so the stopped turn carries its own credits. Every one of these sums goes through `credit_math.add_credits`, which adds in decimal: each float is read as its shortest text, so entries of 0.7 and 0.1 bill 0.8, not 0.7999999999999999. A sum past float range keeps the total it had. `_sum_usage`, which adds a turn's attempts, uses the same function.

**Per-call context readings (kiro).** kiro-cli sends one `_kiro.dev/metadata` frame after every model call, carrying the `contextUsagePercentage` that call left, and closes the turn with a frame whose `meteringUsage` lists one credit entry per call and repeats the last percentage; a session also sends one frame when it opens, before its first call (live-probe confirmed, kiro-cli 2.27.1). Both `_track_metadata()` paths (`AcpClient`, `AcpSessionHandle`) hand every frame to the shared `AcpPromptStats.note_metadata_frame(pct, metering)` after the percentage is applied: a frame with `meteringUsage` adds its credit entries to `metered_calls` and records nothing else, and any other frame adds the call's context in tokens (percentage × known window) to a running sum, counted in `call_readings`, with the turn's first reading kept beside them (fixed size, however many calls the turn makes). Nothing is recorded with the window unknown, or while a real `usage_update` holds the meter. `to_turn_usage()` reports the call count as `TurnUsage.num_turns` (`metered_calls`, else the number of readings) and the sum as `TurnUsage.context_sum_tokens`; a turn with exactly one reading more than it metered calls leaves out its first reading, which is the session-open frame. Any other mismatch keeps every reading, as does a turn whose metering frame never arrived (a cancelled first turn whose frame missed that bounded read then counts the session-open reading), and a turn that compacts mid-way records kiro-cli's post-compaction report like a call's reading, so those sums are approximate. All of it is per-turn and dropped by `carry_over()`. A backend that sends no metadata keeps both at 0, so its `TurnUsage` is unchanged.

**Per-turn cost and token counts (claude seam).** The `claude-agent-acp` adapter bills in cost/tokens instead of credits: a session-cumulative `cost: {amount, currency}` rides `usage_update`, and turn-scoped token counts (`inputTokens`/`outputTokens`/`cachedReadTokens`/`cachedWriteTokens`) ride the PromptResponse. Both are validated at the shared `_dispatch.py` chokepoints (`parse_usage_cost`, `parse_prompt_token_usage` — same defensive posture as `parse_usage_update`). The same `usage_update` names the model of the main conversation's last answer in `_meta["_claude/model"]`; `parse_usage_model` reads it into the per-turn `AcpPromptStats.answered_by`. A name that is empty or over `ADVERTISED_MODEL_ID_MAX_CHARS` is refused there and clears the one before it, so the turn's model is not known; an update without the key keeps it. `parse_usage_cost` additionally drops the whole cost when a `currency` is present and not exactly `"USD"`, since every consumer stores the result in USD-denominated fields; an absent currency stays accepted for adapters that omit it. Validated readings are folded into `AcpPromptStats`: the cumulative cost is converted to a per-turn delta by `apply_cost_cumulative`, and the baseline belongs to one ACP session. `session/new` starts it at a known zero (`begin_cost_session`). A restore (`session/load` or `session/resume`, on both `AcpClient` and `AcpRuntime.load_session`) calls `restore_cost_session`, because the claude harness brings a resumed session's cost ledger back from its own transcript: the counter carries the session's whole lifetime spend, not zero. A baseline measured on that same session survives the adapter-process restart (`_reset_state` leaves it alone) and keeps billing deltas; any other baseline is marked unknown, and the next reading is adopted as the baseline and bills $0. A reading below a known baseline also rebases and bills $0 rather than being taken whole, which would re-bill a restored lifetime. Both rebases log a WARNING naming the session and the readings, so a gap in the usage rows explains itself: Crew under-counts at most one turn after a restore and never re-bills earlier spend. The baseline survives `carry_over()` like the context fields and is zeroed by `reset_context_state()`. The token counts accumulate via `apply_prompt_token_usage` (`_track_prompt_usage` on both `AcpClient` and `AcpSessionHandle`). The four counts are disjoint, which is how claude-agent-acp, codex-acp (it takes the cached tokens out of `inputTokens` itself) and opencode send them: Copilot CLI counts its cache reads and writes inside `inputTokens`, so `AcpClient._track_prompt_usage` takes them back out on a Copilot session (`_is_copilot`; Copilot never runs on the shared runtime's handle). A reader can then add the four, or take `cache_read / (cache_read + cache_write + input)` as the share of the prompt read from the cache, on every harness that reports cache counts. Every `EVENT_COMPLETE` construction site builds its `TurnUsage` through the single `AcpPromptStats.to_turn_usage()` helper, so `cost_usd` and the token dimensions populate uniformly and the per-turn persist gate fires on the claude seam. kiro-cli sends neither signal, so on the kiro path the new dimensions stay 0 and `credits` flows exactly as before (harness parity — no `_is_claude` branch anywhere on this wiring).

## Kiro request limit gate

Kiro's per-user request limit (`USER_REQUEST_RATE_EXCEEDED`, `acp/user_rate_limit_errors.py`)
counts every model and every session of one user. `acp/request_limit_gate.py` holds one
gate for the gateway process, installed in `service_boot.run` just past
`KIROCREW_READY`. With no gate installed, as in the CLI, a tool server or a test, every
call there holds and records nothing, and a prompt sent before the install is neither
held nor counted. Its two config keys are read as the switch read below describes.
`agent.request_limit_gate` is on by default, and on when the config cannot be read
(`gate_enabled`), as the accepted RFC `rfc-provider-throttle-queue.md` §4.6 records.
Until Kiro sends the per-user limit, a gate that is on only counts the prompts in
flight. The rules below apply while it is on.

- **Admission.** `AcpSessionHandle.prompt` and the direct client's `stream_events`
  and `send_message` await `request_limit_gate.admit(owner, backend)` before the
  prompt is built and written, and release the ticket when the prompt ends. The two
  direct client paths take the decorators in `acp/request_limit_admission.py` (`gated_send`,
  `gated_stream`), which enter `request_limit_gate.admitted(owner, backend)`, an
  `async with` block that awaits `admit` and releases the ticket when the block ends.
  `send_message_stream` has no callers and is not gated. Only the Kiro backends (`kas` and the kiro-cli harness, runtime id `""`)
  are counted or held.
- **Report.** `_raise_acp_error` calls `pace_user_rate_limit`, which reports each
  per-user throttle frame a Kiro backend sent to the gate, and `_raise_acp_error`
  marks that error `AcpError.user_rate_limit_gated`. The same frame from another
  harness still reads as the per-user limit (`AcpError.user_rate_limit`), as on
  main, but is not reported and is not paced (`request_limit_gate.paces` and the
  taskq `provider:kiro-user` scope need the gated mark), so it cools no Kiro session
  and its chat keeps its own ladder. A `retry-after` in the frame's text goes to the gate
  with it. With the switch off, the gate records the
  throttle for the status snapshot and logs it at debug level, with no cool-down
  warning.
- **Cool-down.** A throttle outside an open cool-down opens one for the process: 30 s,
  doubled for each throttled window in a row up to 120 s, with equal jitter. The
  shared retry schedule draws it (`recovery/policy.py` `LayerPolicy`, base 30 s and
  cap 120 s, the streak as the attempt). A stated `retry-after` that ends later wins, up
  to one hour (`STATED_WAIT_MAX_SECS`). A
  throttle inside an open cool-down came from a prompt already in flight: it cuts the cap
  no further, and only a stated `retry-after` that ends later moves the end.
- **Cap.** The same throttle caps prompts in flight at half the smaller of the cap and
  the prompts in flight, never below 2. The cap grows by 1 per 60 s without a throttle
  while it holds work back, and is dropped after 900 s without a throttle and with no
  waiter. While it applies, non-interactive starts are at least 2 s apart. The cap is
  soft: a prompt it alone has held for 180 s starts over it, because a turn in flight
  can wait on a sub-agent that waits at the gate. That start still waits its turn and
  the 2 s spacing. The cool-down is never soft.
- **Priority.** Waiters start by priority, then arrival: a turn the session's own person
  sent (`_directive_user_origin`, bound by the chat runner) is never held by the cap,
  only by the cool-down; chat deliveries, fleet wakes, crons and app turns are
  `PRIORITY_NORMAL`; a sub-agent run (`run_lifecycle._run_impl`) is
  `PRIORITY_BACKGROUND`. A typed turn queued in a cool-down is ahead of every other
  waiter when it ends. A waiter whose event loop closed leaves the queue, so it holds
  no waiter behind it. The chat runner's `request_limit_gate.bind` holds the priority,
  the hold row, the wait watch and the wait expiry for the turn's own task only. A task
  that the turn starts, such as a tool-risk check, copies the turn's context but waits
  as it would with no binding, with no row and no expiry.
- **Switch read.** The gate reads `agent.request_limit_gate` and
  `agent.request_limit_wait_secs` from the config watcher's snapshot
  (`config.live.snapshot`), an attribute read with no file access on the event loop.
  Only a process with no watcher reads them through `config.load_memo`, at most once
  per 5 s.
- **Stop.** `AcpSessionProvider.cancel` and `AcpProvider.cancel` end a prompt's wait
  first (`abort_waiting`) and answer `acked`; the stream then ends on a `cancelled`
  completion with nothing sent (`request_limit_admission.unsent_completion`). It is
  marked `synthetic_completion`, so no model is recorded as having served the prompt and
  no monitor reads it as a turn that ran.
- **Approve-for-me.** `AcpSessionHandle.prompt` settles it
  (`kas_approve_for_me.settle`) after the wait and just before the send, so a trust or
  YOLO grant, or a policy deny, made during the wait counts for the prompt that waited.
- **Chat.** A chat turn held 3 s shows the ladder's pending `transient_throttle_retrying`
  row once (`chat_turn/request_limit_notice.py`). A per-user re-send keeps that row from
  the ladder's first retry (`_keeps_pending_row`, `_pending_notice_tail`), so a held
  turn that Kiro then throttles shows one pending row. A Stop during the hold ends the turn
  with nothing sent, and the turn's `finally` appends the ladder's throttle give-up row,
  as the ladder's own Stop arm does. A held re-send takes the ladder's pending row when its
  wait starts (`_wait_started`), so a Stop before 3 s settles that row too. For a turn
  Kiro throttled before its first token, `agent.request_limit_wait_secs` (900 s) from
  the ladder's first retry is the whole
  budget, and `TRANSIENT_RETRIES` does not apply (`request_limit_gate.paces`). The
  ladder re-sends only when the rest of the cool-down ends inside that wait, and waits
  only that rest. When the cool-down ends past the wait, the turn ends on the throttle
  row with Resume. The ladder reads that again after its backoff (`_paced_resend_open`),
  because another session's throttle can extend the cool-down meanwhile, and before it
  rewinds the failed prompt, so a turn that ends there leaves the engine the request that
  Resume names. The wait also bounds the re-send's hold at the gate. A ladder that the
  gate paced sets `_transient_ladder_paced`, and `_bind_request_limit` binds the rest of
  the wait as the re-send's expiry (`request_limit_gate.bind(expiry=)`), but only for a
  message that Resume can send again (`_unsent_resend`). When a cool-down
  that another throttle extends, or the cap, holds the re-send past it, the gate ends the
  wait with nothing sent, and the turn ends on the throttle give-up row with a bell entry.
  The rewind already took that prompt out of the engine's history, so the row records
  the message (`slot._unsent_resends`) and Resume sends it again as typed. Such a re-send
  that reaches the gate with none of the wait left is not sent either, whether or not the
  gate would hold it. Resume can record only a message a person typed in the dashboard.
  A message from another session, a wake, a webhook, an app or a linked channel binds no
  expiry, so its re-send waits until the gate lets it go, and no request is lost. A 5xx or
  connection ladder binds no expiry either, so its re-send waits at the gate as before. The
  throttle row does not count toward the poisoned-conversation streak
  (`_on_acp_error_card`), because the limit is the account's, not the conversation's.
- **Waits.** A wait at the gate is the gateway's own, and the clocks that time a sent
  prompt skip it. A chat turn's 60 s first-event notice is disarmed while its prompt
  waits, then armed again with `first_event_ms` restarted when the gate admits it. The
  session health view reads the wait as a scheduled retry (`slot._retry_wait_until`), so
  a chat that waits long is not shown as stalled. A
  sub-agent's wait pauses its start clock and is skipped by the idle-stall check
  (`_request_limit_waiting`), and the admission restarts its activity clock.
- **Dependency scope.** While a gate is installed and on (`active`), a per-user throttle
  takes the scope `provider:kiro-user` whatever model it names
  (`taskq/adapters/acp_provider.scope_for`), and its `retry_at` is no earlier than the
  gate's cool-down end, so a parked sub-agent wakes when its prompt can be admitted.
- **Engine waits.** The engine retries a limited request itself before its prompt fails,
  and once a wait passes 2 s it says so in a `_kiro/system/notify` notification.
  `acp/kas_wait_notices.py` reads three of that method's sentences: the user's own limit
  (with the seconds), a model under high load (with its name), and the organization's
  gateway. Any other sentence stays unread. The frame names no session, so the runtime
  hands it to every session on that engine, and its event is always `runtime_global`: a
  refused request is no answer to a prompt, and no consumer counts it as the session's
  own. A chat turn shows it as a warning notice row (`_on_engine_wait` in
  `chat_turn/request_limit_notice.py`, worded by `dashboard/harness_notice_rows.py`), with
  the gate on or off. It shows each cause once per turn, and shows none while its reply
  streams or under a pending `transient_throttle_retrying` row. The row states a fact
  about the account, the model or the gateway, never about the chat. It does not disarm
  the first-event notice, and it never feeds the gate.
- **Measurement.** `kirocrew.acp.kiro_limited_requests` (`count_limited`, see
  [metrics](metrics.md)) counts each engine wait (`outcome=retrying`) and each Kiro prompt
  that fails on a limit (`outcome=failed`, from `pace_user_rate_limit`), by cause and by
  the prompts in flight then, with the gate on or off. A prompt that fails because the
  model is short of capacity is counted here and still not paced by the gate, because
  the limit is that model's and not the user's. So is one that the organization's gateway
  limited (`count_gateway_limit`): its frame is raised before `pace_user_rate_limit` reads
  any text, and `data.retryErrorType` `THROTTLING` marks it.
- **Status.** `resource_status` renders `request_limit_summary_lines(snapshot())`
  (`resource_status.py`) in the gateway, where the gate's module is loaded; a tool server
  never loads it and renders the same snapshot from `GET /api/spawn/adaptive`
  (`request_limit`) with the same helper. One GET there serves this block and the
  adaptive block (`_gateway_adaptive_payload`, cached per call), so a gateway that
  never answers costs one 5 s timeout. The block and the throttle log call the cap a
  soft cap, because typed turns and long-held prompts go over it. With the switch off the
  block still says how many throttles the gate has seen and how long ago the last one was.
- `agent.request_limit_gate = false` admits every prompt at once, and the
  ladder, the sub-agent scope and its `retry_at`, and the chat rows are as they were
  without the gate. A throttle while it is off is only counted, so a gate turned on
  later starts with no cap and no cool-down. The gate is per process: a pod or a second gateway on the host has
  its own.

## Exceptions

The `AcpError` family is defined in `acp/transport_errors.py` and re-exported by
`acp/client.py`; each class keeps `kiro_crew.acp.client` as its `__module__`.

The full hierarchy, with each class's retry verdict, is in
[error-handling.md](../common/error-handling.md); the notes below cover the classes
whose transport behaviour this module owns.

- `AcpProcessDied` is raised by every stdin writer on `BrokenPipeError` / `ConnectionResetError`, and on a stalled write; see "`AcpProcessDied` on a stalled stdin write" below.
- `AcpError.user_worded` is True only when Kiro Crew wrote the message for a person: a curated `_format_acp_error` branch (reported by `_format_acp_error_worded`), or a raise site with fixed recovery wording (`AcpModelUnavailable`, the signed-out harness error). It is False for the formatter's fallback, which passes the provider's own text or the raw error dict through, and that fallback still carries a `transient` verdict, so a surface that shows backend errors to a chat audience keys on `user_worded`, not on `transient`.
- `AcpError.raw_detail` holds the harness's own frame, redacted and bounded by `raw_error_detail`, whenever `_raise_acp_error` raises a `user_worded` message (the early `AcpPromptBusy` raise included), and is empty otherwise; the dashboard turn logs it as `ACP error frame in slot <key>: ...` so the cause a curated message replaces still reaches the gateway log. The rendering, scrub order and cap are in [error-handling.md](../common/error-handling.md#backend-error-classification).
- `AcpAuthRequired` — kiro-cli is not authenticated (`kiro-cli login` needed). Non-retryable: `ensure_ready()` skips the retry ladder and re-raises so callers surface the actionable message rather than reset-and-requeue.
- A context-window overflow remains an ordinary `AcpError`. `_raise_acp_error`
  constructs it through the same path as other protocol failures, obtains the
  retry verdict from `_is_transient_raw_error`, then sets `transient=False`,
  `structural_terminal=True`, and `context_overflow=True` together in the
  data-field-only structural tag block. The JSON-RPC `message` field cannot set
  those tags, and same-session transient retry never receives this failure.
  Two exceptions are anchored, not free text. The claude adapter's own refusal,
  `Internal error: API Error: 400 Input is too long.` (or `Prompt is too long`),
  arrives in `message` with only `{"errorKind": "unknown"}` in `data`, so
  `_RE_ADAPTER_INPUT_TOO_LONG` matches it at the START of `message` and sets the
  same three tags; the formatter words it with the cause and the fix (start a
  fresh session). The model service's byte cap, `Request exceeds the maximum
  allowed size (Request ID: ...)` (a `GenericValidationError`), may ride in
  either field, so `_RE_REQUEST_SIZE_EXCEEDED` matches it at the START of `data`
  or `message` (after the stream envelope or `Internal error:`) and sets the
  same tags; its provider sentence is shown as is. Both are terminal in
  `_is_transient_raw_error` too, so neither the retry ladder nor the throttle
  fallback chain re-sends a history every model refuses.
- The claude adapter's `Internal error: API Error: 400 The request body is not
  valid JSON: ...` means Claude Code built a request the model service could not
  parse, from history it re-sends on every turn, so retries, other models and
  `/compact` all draw the same refusal. Like the adapter's overflow it rides in
  `message` and is matched at its START (`is_adapter_invalid_json_body`). It is
  terminal in `_is_transient_raw_error`, tagged `structural_terminal` (not
  `context_overflow`: nothing is too large), classified `malformed_request` by
  `classify_provider_error`, and worded to start a fresh session. It and
  kiro-cli's `Improperly formed request` both carry `malformed_request=True`,
  which the dashboard reads to offer the overflow card's fresh session.
- `AcpPromptBusy` — a prompt is already in progress on the session, classified via `_PROMPT_BUSY_RE` from kiro-cli's "already in progress" text or goose's "session already has active run" (its -32602 answer to a `session/prompt` sent while its own run is live), and raised at prompt-dispatch sites. `slack/handler_runtime/turn.py` catches it and auto-resets the wedged session (`sessions.reset`) before recording the failure, so the next message cold-starts cleanly.

### KAS model-gateway errors

An organization can send Kiro's model calls through its own model gateway. When the
gateway, the path to it, or the user's gateway key fails, KAS answers the model call
with an error frame whose `data.errorType` is one of
`acp/kas_gateway_errors.KAS_GATEWAY_ERROR_TYPES` (`GatewayError`,
`GatewayNoReplyError`, `GatewayKeyMissingError`, `GatewayKeyRejectedError`,
`GatewayKeySwitchedError`, `GatewayConfigurationError`,
`GatewayKeyFileUnreadableError`, `GatewayKeyFileUnwritableError` and
`GatewayAttestationError`, the types kiro-agent's `acp-type-covenant` exports), and
whose `message` KAS wrote for the user, with the gateway's own text where it sent any.
The core's text rules misread that message: `_RE_AUTH_STATUS` reads the `HTTP 401` or
`HTTP 403` a gateway answered as an expired Kiro sign-in, and the 5xx and throttle
patterns retry a call KAS already retried against the gateway.

So `_raise_acp_error` first asks `acp/kas_gateway_errors.py` about the frame. For a
gateway type, compared exactly and on any backend, it raises a plain `AcpError` with
KAS's `message`, scrubbed (exfiltration URLs, then credentials, as
`error_frames._scrub` does), with control, format (bidi, zero-width) and
line-separator characters turned into spaces and cut to 500 characters, or the type
itself when the message is empty. `raw_detail` keeps the redacted frame, `requestId`
included, for the log line. The error is `user_worded`, not transient, and carries no sign-in, throttle,
server-error, connection, model, usage-limit or structural tag, so no retry ladder
resends the turn and model fallback does not start. One that the gateway limited
(`data.retryErrorType` is `THROTTLING`) is counted first, under "Kiro request limit gate"
(Measurement). `AcpError.kas_gateway_error`
names the type. The text fallbacks in `llm_helpers_parts/backend_errors.py`
(`is_prompt_busy`, `is_context_overflow_error`, `acp_error_is_session_not_found`,
`acp_error_needs_sign_in`), the knowledge worker's sign-in checks
(`knowledge/llm_pool_session.py::_kas_signed_out`,
`knowledge/llm_pool_refusals.py::_kiro_cli_signed_out`), the task queue's dependency classifier
(`taskq/dependency.py::classify_exception`, which returns no signal, so no adapter
reads the gateway's status) and the machine-mode token refusal (`agent_sdk/kas_machine.py::raise_turn_error`) skip an
error that carries it, and the dashboard runner's reset-and-requeue gate reads a busy
prompt through `is_prompt_busy`. Untyped frames and KAS's other types take the formatter as
before.

### `AcpProcessDied` on a stalled stdin write

| Constant | Value | Governs |
|---|---|---|
| `_RESPONSE_WRITE_BOUND_SECS` | 5.0s | the no-progress window for a frame write or lock wait |
| `_RESPONSE_WRITE_MIN_PROGRESS_BYTES` | 4 KiB | the smallest drain per window that counts as progress |
| `_RESPONSE_WRITE_UNOBSERVABLE_BOUND_SECS` | 900s | the single fixed window under the proactor loop, where the level cannot be observed |

`AcpProcessDied` is raised by every stdin writer on `BrokenPipeError` / `ConnectionResetError`, and additionally by the **request-, response- and notification-frame** writers when `stdin.drain()` has not made progress within `_RESPONSE_WRITE_BOUND_SECS` (5.0s, sized like `chat_turn/deny_chokepoints.py`'s `_STEER_NOTICE_BOUND_SECS`): `AcpClient._send_response` / `_send_error` raise it directly, and the shared `AcpRuntime.send_response` / `send_error` (the default kiro backend, one stdin for every multiplexed session) mark the runtime dead and raise `AcpRuntimeDead`, which `AcpSessionProvider` translates to `AcpProcessDied`.

`drain()` returns at once while the pipe has room and parks only when the writer is flow-control paused — the pipe behind it is full — which is what a backend that stopped reading looks like, but also what a healthy backend looks like while it consumes another session's multi-MB prompt frame queued ahead of the response on the shared stdin.

The bound is therefore a **no-progress** bound (`await_under_no_progress_bound` / `write_response_frame_bounded`): it polls the transport's write-buffer level and only gives up when the level held still for the whole window; a level that moved is activity — a shrink is the reader consuming, a growth is a frame from a writer the lock woke ahead of this caller landing on the pipe — and is measured again from the new level, so a large frame never gets a healthy shared runtime marked dead.

A drop only counts when it is at least `_RESPONSE_WRITE_MIN_PROGRESS_BYTES` (4 KiB) per window, and that alone bounds the whole wait by construction: the level is finite and non-negative and every continued window removed at least the floor from it, so a backlog of B bytes is waited on for at most B/floor + 1 windows (plus the same for any sibling frame appended meanwhile). There is deliberately no flat ceiling — the largest frame is unbounded (any number of 5 MiB image blocks), so any fixed figure would either kill a live reader on a valid frame or be arbitrary. An awaitable found complete as a window closes counts as completed. A cancel notification (`cancel_session`, `send_notification`) waits for the lock under the same bound and is appended unlocked if the lock does not come, so the one cooperative signal that can end a wedged turn is never swallowed by the lock. The session handle's own deny sites (`AcpSessionHandle._run_turn`'s stranded-request reject, the `_dispatch_events` fail-close gate and the in-band refusals) write their SEL audit before the (now bounded) reject write.

Under the proactor loop (`_is_proactor_loop`, keyed to the public `asyncio.ProactorEventLoop`; Windows's subprocess pipes report the whole in-flight overlapped write until it completes, so the level is flat while a live reader consumes a large frame) the wait falls back to the single platform-limited window `_RESPONSE_WRITE_UNOBSERVABLE_BOUND_SECS`, a fixed 900s (~30 MiB at ~40 KiB/s, the one place a fixed figure remains because there is no level to derive from; test-pinned) — the same declared degradation as the Windows watchdog.

That measurement is exact only with one writer in flight, so **every stdin write on a transport takes that transport's write lock** (`_stdin_write_lock`, on both `AcpClient` and `AcpRuntime`; request, notification, response and error frames alike), and the response write waits for the lock under the same no-progress bound — waiting for the lock is waiting for the previous frame's drain, and a lock held by a writer whose buffer no longer shrinks is the same stall. Nothing is appended behind a reader judged dead, and a runtime writer that queued for the lock re-checks `_dead` under it before writing, so a frame is never written into a runtime `_mark_dead` has already torn down. It cannot observe delivery of an accepted frame (the protocol gives no ack for a response); it bounds the wait on a paused writer whose reader consumes nothing, the same undeliverable-response condition a closed pipe reports, and routes it into the same session-reset + bounded-requeue recovery instead of pinning the deny path to the turn deadline. The premise that a healthy backend never leaves stdin unread for a whole window is the protocol's own: ACP is JSON-RPC over stdio, and every harness's stdin reader is the loop that delivers the permission response being written — a backend awaiting that response is, by construction, reading stdin; the window fires only when the level held perfectly still (nothing consumed), never on slow consumption. A transport that exposes no buffer size fails closed at the window.

The request id in the warning log and the exception text passes through `_loggable_request_id` (`repr`, the shared `redact_text` scrub over the whole text, then the display cap — redact-before-bound; an id over the input cap is replaced by a length-only marker, never truncated, so a severed secret can never reach the redactor), because the id is backend-authored; every `id=`/`req=`/`method=` log line under `acp/` (client, runtime, session handle, dispatch) uses the same helper for every frame-fed slot on the statement (ids, session ids, tool-call ids, methods), and `test_deny_bounded_write.py` scans for any unlisted one.

`_send_request` / `send_request` / `_send_and_await` (caller-sized payloads — a prompt may carry any number of 5 MiB image blocks) take the **same** no-progress bound under the lock (`write_request_frame_bounded`). A flow-control-paused kiro-cli — busy generating on one multiplexed lane and not reading stdin, as right after `spawn_run` fans several session prompts onto the one pipe — therefore cannot park a request write forever with the shared write lock held. The bound is on PROGRESS, not elapsed time, so a caller-sized frame stays legal. `write_request_frame_bounded` returns which phase stalled (`RequestWriteResult`) for the log; BOTH phases mark the transport dead and raise. The write path never signals the child: on the shared runtime that would bypass the ownership authorization (`authorize_runtime_kill`) and teardown barrier and terminate sibling sessions.

The runtime records the death as a stdin stall (`stdin_stall_death`), and ambiguity is a property of that stalled pipe: the stalling write's own `ambiguous_delivery` (a drain-phase stall left its frame buffered; a lock-phase stall wrote no byte) and, for every co-tenant, a prompt written in a turn that was running when the stall killed the runtime (`AcpSessionHandle.prompt_outstanding_on_stall`, read by `_died` and `AcpSessionProvider._translate_dead` from the runtime's `turn_active_at_stall` snapshot, so it holds after the turn's own teardown). A steer is ambiguous only on its own buffered frame (`AcpSessionProvider.steer` translates with `own_write_only`; codex `_steer_via_steering_request` re-raises a drain-phase stall instead of reporting the steer unwritten, and raises an ambiguous death when the runtime dies of a stdin stall before answering a written steering frame). A stdin-stall death is never re-typed as `AcpRegistrationRateLimited`, an ambiguous `AcpProcessDied` is never transient, and `taskq.dependency.classify_exception` never reads one as a dependency wait, so no retry ladder replays it verbatim. `build_recovery_requeue` takes the restored-state continuation (`_CONN_RECOVER_MSG`, which also says to check current state before repeating any step, since work may have taken effect without appearing in the conversation), the task executor sets the step's `resume_hint`, and a steer whose RPC died ambiguously is requeued by the turn's teardown with a note, on the model input only, that it may already have been delivered.

The owner kills the stalled child before a replacement starts, and starts none until the kill confirms it dead (otherwise the attempt fails and the next one retries the kill): the task-run runtime bootstrap reaps a dead runtime before spawning and, after a stdin-stall death, starts nothing while `stdin_reader_may_live()` (the root by identity, or any live member of its process group, where the pipe is inherited) still answers True, and the direct `AcpClient` marks itself stalled (neither responsive nor mid-turn) and kills its child in the next `ensure_ready`, which raises while that child is still running. What this guarantees is that the host never re-sends possibly-delivered work as fresh work; the child may still act on a frame it reads before that kill lands, which the continuation then inspects instead of repeating.

`cancel_session` / `send_notification` take the best-effort path described above (bounded lock wait, unlocked append fallback, bounded drain) for the notification itself, and no `drain()` or stdin `write()` under `acp/` lives outside `transport_framing.py` (`test_deny_bounded_write.py` pins it); the `cancelled` answers `cancel_session` then writes for open permission requests are response frames and take the response-write bound, and `_cancelled` is set before the write so the cancel-grace kill still ends the turn if even that fails.

## Process Management

Windows physical spawn uses `create_windows_cleanup_owned_process` in both ACP
transports. It reserves separate cleanup capacity before calling the subprocess
factory, pins the original child before resume, and retains only exact handles
and scalar bookkeeping outside the provider. Cancellation settles the factory
and the suspended-resume worker before teardown; a returned child cannot be
refunded as a failed empty launch. Cleanup retires mandatory tracking under the
root pin before returning capacity. Client reset refuses an unretired cleanup
reservation, even if the root has exited. The process-local limits, permanent
manual-overflow quarantine and operator recovery procedure are owned by
[platform-compat](../common/platform-compat.md#windows-session-tree-teardown).
The factory accepts `windows_cleanup_owner` from that reservation and records the
native handle at `CreateProcess` return, before fallible CPython transport setup.
An exception without a returned `Process` therefore still retains a created child.
Cancellation settles both creation and suspended-resume work before returning.
POSIX spawn/cancellation semantics and resource Job settings are unchanged.

The child-enumeration, identity and escaped-child helpers named below
(`_get_child_pids`, `_direct_children`, `_get_start_time`, `_read_basename`,
`_capture_child_records`, `_is_our_child`, `_kill_escaped_children`) and the
RSS-tree helpers live in `acp/runtime_process_tree.py`. Each facade re-exports
the names it defined: `acp/client.py` the child-enumeration, identity and
escaped-child helpers, `acp/runtime.py` the RSS-tree helpers (it also imports
`_get_child_pids` and `_capture_child_records`).

Subprocess lifecycle:

- Spawned with process-tree isolation for clean teardown, dispatched per-platform in the launch tail (`acp.launch.launch`): **POSIX** sets `start_new_session=True` (group leader via `setsid`) so cleanup can `killpg`; **Windows** sets `creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP` (no `setsid`/process groups; an inherited Ctrl-C can't reach the gateway). Both flags are passed explicitly (never via `**dict` unpack, which breaks mypy's Popen overload resolution). Teardown in `_kill_process()` is dispatched per-platform too. **Windows** returns through the owned-handle drain described above and never reaches the signal ladder: `terminate_windows_asyncio_tree` tears the tree down from handles pinned at spawn, so a `taskkill /T` walk that a reaped root leaves empty is not what the teardown depends on. **POSIX** awaits `platform_compat.kill_process_tree_async(pid, SIGTERM)` then `SIGKILL` — `os.killpg(os.getpgid(pid), …)` inline and non-blocking. Neither reaches a job the agent's shell left in the root's session outside its group, so `shutdown()`, every other stop of a live client (a failed start or fresh conversation, the claude stop before a first prompt, the mode, session-config, pi-gate and MiMo Code governed-MCP tripwires, the tool-stall and stdin-stall kills, and the retire of a steer loop that ignored its cancel; all through `_kill_process_ending_leftovers`) and `AcpRuntime.kill` read the session's members outside the root's live tree before the ladder and end them through `platform_compat.terminate_pids_pinned` once the root is gone (`runtime_tree_kill.kill_ending_session_leftovers`; Linux only). The Windows `taskkill /T /F` shim in `kill_process_tree_async` remains for callers that hold only a pid, offloaded to `kiro_crew.executors.subprocess_executor` so the event loop is never blocked for the `taskkill.exe` spawn. The escaped-child sweep (`_kill_escaped_children`, which raw-`os.kill`s descendants that reparented out of the killed group) is **POSIX-only** — a no-op on Windows, where the owned-handle drain has already confirmed each retained member's exit before `_kill_process` returns (the drain, not a `taskkill /T` walk, is what the Windows teardown depends on; that shim is only for callers holding a bare pid) and `signal.SIGKILL`/`os.kill(pid,0)` are unavailable/unsafe. The `/proc`+`pgrep`+`ps` child-enumeration helpers (`_direct_children`, `_get_start_time`, `_read_basename`) short-circuit on Windows (return `[]`/`None`) since they only feed that POSIX sweep. `_resolve_ssh_auth_sock()` (called in the spawn prelude) is also a no-op on Windows — its non-darwin branch calls `os.getuid()`, absent on win32, and Windows OpenSSH uses a named pipe with no `SSH_AUTH_SOCK` to repair.
- **A kiro-cli shutdown lets the child exit on the stdin close before it kills**: `_kill_process` closes the pipes first, and EOF on stdin is how an ACP client ends a session. For a client that drives kiro-cli (`_is_kiro`), `AcpClient.shutdown()` and the tool-stall kill pass `exit_grace=_EOF_EXIT_GRACE_SECS` (2 s), so the child has that long to exit on its own. kiro-cli uses it to remove the lock it wrote for the session (`~/.kiro/sessions/cli/<id>.lock`), which a SIGKILL sent at once leaves behind for every closed session; on kiro-cli 3.2.1 the lock is gone 0.21 to 0.37 s after EOF. A child still running at the deadline gets the group `SIGKILL`. A child that exited is not a pid the client may signal, so what it left is finished by `process_identity._finish_gone_leader`: the group id read while the leader lived (`isolated_group_of`) is signalled only while a recorded child still in the group vouches for it, and `_kill_escaped_children` then kills each recorded child in another group. A group that may not be signalled, because only unrecorded members keep it alive or its id was never verified, first gets up to one second to end by itself (`_group_emptied`): the children of a leader that just exited are often exiting too, and a group that ends is a finished teardown. One that stays is logged and reported, and is not signalled. A cancel during the wait finishes the same way without waiting (the kill for a running child, the leftovers for one that exited), with the children recorded before the wait, since one whose parent exited meanwhile is in no later walk; then it propagates. Every other caller passes no grace and kills at once: every other backend, whose sessions a gateway stop closes in batches inside one time budget; a failed start (the child is dead, wedged or refused); a child that stopped reading stdin; a steer loop that ignored its cancel; and the mode, session-config, pi-gate and claude tripwires, where the child must not run a moment longer. Windows never waits, because its drain returns before the pipes are closed. The knowledge pool stops its workers together (`llm_pool._stop_workers`), so a pool's stop costs one wait and not one per worker. `test/test_acp_client_shutdown_eof_grace.py` pins the lock, the bounded kill, the leftovers, the three cancel cases and the backend scope, the first six with real processes.
- **The exit error credits Crew only for a signal it recorded sending**: when a read reaches end of stream and the child has exited, `AcpClient._read_message` raises `ACP process exited (code=N)` as an `AcpProcessDied`, the type the shared runtime raises for the same death. For a signal death (`N < 0`) `_exit_origin` appends the signal's name and an origin. The origin is `killed by Crew (<reason>)` only when the signal is the one `_kill_process` last sent, which it records in `_kill_sent` (SIGTERM with `stop requested`, SIGKILL with `forced stop` or `SIGTERM timed out`); `_spawn` clears the record for every new child, so one child's kill is never credited to the next. Every other signal reads `not sent by this client`, because a crash the child raises on itself (SIGSEGV, SIGABRT), a signal from another Crew path (for example the `session_pid` orphan sweep) and a kill from outside look the same to the client. `test/test_acp_exit_signal_origin.py` pins each case.
- **The stderr tail on an exit error is published only when neither spelling carries a secret**: the `ACP process exited` detail and the runtime death summary's `stderr_tail` both go through `acp/stderr_tail.py` `safe_stderr_tail`. The ring holds one entry per line, so a secret a harness wrapped across two lines comes back with the join separator inside it and a token rule that reads one contiguous run misses it. The helper redacts the joined tail AND the same lines joined with no separator; if either is rewritten, the whole tail becomes `stderr withheld: redacted content`. Both spellings are checked on the whole tail first; only a tail that passes is then cut to its last `STDERR_TAIL_MAX_CHARS` (2000) characters, so a secret straddling the cut is still caught. The cut exists because the ring bounds lines, not their length. `test/test_acp_stderr_tail_redaction.py` pins it.
- **Child enumeration on Linux**: one reader, `_read_task_children`, serves `_direct_children` and `_own_children`. `_direct_children` reads each task's file through the facade's `os` (`os.listdir`, then `_read_whole_file`: `os.open`, `os.read` to end of file, `os.close`) on plain string paths, never a file object or `Path` joins, because every system call releases the GIL and waits to take it back, and on a busy GIL the walk pays for its own Python work too: a sub-agent runtime's walk reads about 400 such files, and with one GIL-bound thread beside it a 47-process walk took a median 1.64 s through `Path.read_text` and 0.98 s this way. `_direct_children` answers from `/proc/<pid>/task/<tid>/children`, empty included, and never spawns for it: a leaf process is `[]`, a pid with no `/proc` entry has exited and is `[]`, and a task whose file vanished mid-scan is skipped while the task directory is listed once more; the children either pass read are kept, each pid once, so an empty second pass cannot drop a child the first pass saw. `pgrep -P` stays the fallback only for a kernel without those files, which `_children_interface()` decides once from the real `/proc/self/task/<tid>/children` and caches in `_CHILDREN_INTERFACE`. `pgrep` scans every `/proc` entry (275 to 428 ms a call at about 3,000 processes), so a per-leaf fallback pushes a small tree walked twice past `TREE_REFRESH_TIMEOUT` (3 s). proc(5) calls the files exact only for stopped children; `guarded_tree_pass`'s two walks, and the next pass, absorb that race. macOS always uses `pgrep`, the one in the system directories (`platform_compat.trusted_system_bin`); with none there `_direct_children` answers `[]` rather than run a `pgrep` from `PATH`. `walk_observes_descendants()` is the one statement of whether this walk can see a descendant at all (POSIX yes, Windows no, where the owned-handle drain and `taskkill /T` walk the tree themselves): `_direct_children` answers `[]` from it, and a caller that would wait for the walk or schedule another asks it first. A wait for the walk is taken in one place, `wait_for_descendants(delay)`: it sleeps and answers yes where the walk can see, and answers no at once where it cannot, so the caller skips the walk it was waiting for. Its three callers are `AcpClient._spawn` (before its early scan), `AcpClient._snapshot_process_tree` (its one retry after an empty walk) and `AcpRuntime._rescan_descendants_later` (the runtime's deferred retry); no function that walks the tree calls `sleep` itself (`test_no_function_sleeps_beside_the_tree_walk_itself`). The two delays are defined beside it and are different waits, not two copies of one: `EARLY_WALK_SETTLE_DELAY` (0.3 s) comes BEFORE the first look at a process created a moment ago, which has answered nothing yet, and every start that can observe pays it, so it is the shorter; `EMPTY_WALK_RETRY_DELAY` (0.5 s) comes AFTER a look that saw no descendant, and is the one value behind both the client's retry and `AcpRuntime._DESCENDANT_RESCAN_DELAY`.
- **Off-loop PID inspection**: the PID-recycling/ownership helpers that shell out on macOS — `_get_start_time` / `_read_basename` (`ps`), `_get_child_pids` → `_direct_children` (`pgrep`), the `_capture_child_records` batch wrapper, and the `_kill_escaped_children` sweep — MUST run via `run_in_executor(subprocess_executor(), ...)`, never directly on the event loop. The PID-file tracking writes — `_track_pid`, `_track_session_pid`, `_track_child_pids` in `AcpClient._spawn()`, and `_track_child_pids` plus the `_untrack_child_pids` prune in `AcpRuntime._snapshot_descendants()` / `_prune_dead_descendants()` (the latter reached through `asyncio.to_thread`) — carry the same obligation: each takes an exclusive file lock and does a read-modify-append under it, and `ensure_ready()` awaits `_spawn()` from the loop on every cold start, so an on-loop tracker serializes concurrent spawns behind one file lock with the waiter holding the loop. The subprocess spawn (fork/exec) can block, and on a wedged child the loop would freeze (the macOS wedge class). `subprocess_executor` is a *dedicated* bounded pool (distinct from the `maintenance_executor` orphan sweep) so a wedged scan/close cannot starve the recovery sweep. The `ps` and `pgrep` calls each carry a 2s timeout so no offloaded scan occupies a pool worker indefinitely.
- **Pre-teardown tree refresh**: `_snapshot_process_tree()` records the descendants once, after session initialise, and a turn that runs a command which forks its own children adds processes it never saw. A leaderless process group may only be signalled while a RECORDED member vouches for it (`process_identity._group_member_vouches`), so each teardown path that takes a kill handle -- the subagent run's own `_teardown_run_session`, the subagent reaper's `_force_reap`, and the cron reap's `_end_run_processes` -- first awaits `process_identity.refresh_live_process_tree()`, which calls `refresh_process_tree()` on the client of the session live under the key: an `AcpClient` (non-kiro backends) walks its own leader, and a kiro-backend `AcpSessionProvider` -- whose `_child_pids` the handle reads from its `AcpRuntime` -- hands it to `AcpRuntime.refresh_process_tree()`, the same guarded `_snapshot_descendants()` pass spawn, create and resume run. The `AcpClient` refresh walks only a leader verified as this client's (no return code yet, and the pid reads back the recorded start id before the walk and again before the records are kept), only ever adds records, keeps a new child only when a second walk still finds it under the leader and its start id still reads back as the one captured (a pid reused between the walk and the capture is dropped), persists them through `_replace_child_pids` with that captured id and adds them to the in-memory record only once that write succeeds (a failed write leaves the child unrecorded, so the next refresh retries it), and is bounded by `TREE_REFRESH_TIMEOUT` (3 s); a timeout or error is logged and the teardown goes on with the earlier record. In the subagent run's own teardown the refresh runs before the lease is released, so the key is not claimable while the walk runs; a cancel during the walk still releases the lease and is recorded as an undecided kill, like one during the reset. The bound stops the teardown waiting; it cannot stop a walk already running on `subprocess_executor()`, the same residual the kill's own fresh scan carries. Torn-down sessions are not walked: their handles were captured at the pop. A member started after the last refresh is still never recorded and still cannot vouch. A leader that exits before teardown gets no walk at teardown, so the same guarded walk also runs at the END of every prompt turn, while the leader is still alive: both turn paths (`AcpSessionProvider.stream` / `stream_command` and `AcpProvider.stream` / `stream_command`) call `process_identity.record_live_children_after_turn()` in their `finally`, which runs the turn's own client's `refresh_process_tree()` through the one bounded wrapper `_bounded_tree_refresh` the teardown refresh shares. The kiro-backend `AcpSessionProvider` holds an `AcpRuntime` on `_runtime`, and for such a source the call starts the same runtime pass as a task instead (`AcpRuntime._record_tree_in_background`), so the turn's end does not wait for it (on macOS it starts a `pgrep` per process, 68 to 105 ms per warm turn with 64 servers); the runtime's refresh and kill wait for that task (`wait_tree_recorded`) before they walk or signal. So a child a turn forked is recorded while the leader is verified alive, and is on the handle a later teardown takes even if the leader exits on its own first. The wrapper swallows a timeout or error but PROPAGATES a cancellation, so the teardown caller's own `except CancelledError` handling (lease release, undecided-kill record) is unchanged; the shared turn path releases its tenancy before the record so that release is never on the walk's cancel path. The same turn-end call also retains the leader's verified group id (`process_identity._retain_verified_group`): `isolated_group_of` read while the leader is alive, stored on the client with the `(pid, start_id)` it was read for. A leader reaped before teardown no longer answers `getpgid`, so `process_handle_of` falls back to that retained id for the same `(pid, start_id)` only (`_retained_group_of`; a respawned or recycled leader gets nothing from it); the group is still signalled only while a recorded member verified by start id vouches for it.
- **Windows exe-casing normalization** (`acp.launch._normalize_exe_casing`, applied to the Node-adapter ladder (`_resolve_node_adapter_argv`), the self-served binary ladder (`_resolve_self_served_bin`) and the claude-code, pi and host codex resolvers (`_resolve_claude_code_executable`, `_resolve_pi_bin`, `_resolve_host_codex`); kiro-cli's own discovery in `kiro_cli.py` applies its own Windows `os.path.realpath` instead): `shutil.which` builds the resolved name's extension from `PATHEXT`, which lists `.EXE` upper-case, so it returns e.g. `…\kiro-cli.EXE` even though the on-disk file is `kiro-cli.exe`. A case-sensitive multiplexer shim spawned as `kiro-cli.EXE` fails to dispatch, exits instantly, and the ACP pipe breaks (`AcpProcessDied`) → the dashboard shows **"session stuck"** on the first chat turn. `os.path.realpath()` restores the true directory-entry casing. No-op on POSIX (case-sensitive FS). The two ladders and the pi resolver then make the path absolute (`acp.launch._absolute_exe`), so a relative override or PATH entry is never cached as a name the child, or `resolution_gone`, would look up elsewhere. Runnability is checked via `platform_compat.is_executable_file()` (POSIX execute bit; on Windows the X-bit is meaningless so a known runnable extension is required instead), so a bare `.js` adapter entry is correctly treated as **not** directly runnable on Windows and gets wrapped with `node`.
- **Windows npm shims** (`acp.launch._npm_windows_shim_target`): on Windows `npm i -g` writes text shims (`<bin>`, `<bin>.cmd`, `<bin>.ps1`) into the global bin directory instead of a symlink, and Node's `spawn`/`execFile` refuses a `.cmd`/`.bat` without a shell (`spawn EINVAL`, the CVE-2024-27980 fix). The Node-adapter ladder (`_resolve_node_adapter_argv`) never hands the spawn the adapter's own `.cmd`/`.bat` shim either: through `_npm_windows_shim_argv` it returns `[node, <script the shim launches>]`, with the `node.exe` npm put beside the shim when there is one (the one the shim would pick), else the `node` Crew's own PATH lookup finds, made absolute, and skips the candidate when there is none, so no batch file runs between Crew and the adapter. The path Crew hands to the Node adapter to run must not be a shim either. `_resolve_claude_code_executable` therefore matches a shim by layout (a file named for the bin, any extension, beside `node_modules/<package target>`), never by reading its text, and replaces a mise- or PATH-resolved `claude.cmd` with `node_modules/@anthropic-ai/claude-code/bin/claude.exe`, because the adapter `execFile`s `CLAUDE_CODE_EXECUTABLE` with no shell. A batch shim with no such `claude.exe` beside it is withheld (warning logged) rather than passed, so the SDK falls back to its bundled binary or reports that none is installed. An operator-set `CLAUDE_CODE_EXECUTABLE` is honoured as-is on every other launch. A required run's launch names the adapter's own build (`required_run_claude_code`), whatever value the operator set. The lookups that walk up from the adapter's entry script the way Node resolves a dependency -- the Claude SDK's bundled native binary (`harness.claude._sdk_bundles_native_binary`), the bundled `@openai/codex` version that decides `CODEX_PATH` (`harness.codex._bundled_codex_version`), and the `codex` CLI dictation runs (`client_spawn_env.resolve_codex_cli`) -- start from the script a matched shim launches, because the shim sits in the npm prefix and the adapter's own `node_modules` is not on the climb from there. No shell is ever introduced. The OpenCode and Copilot CLI launches apply the same mapping (`acp.launch.self_served_command`): `CreateProcess` starts a `.cmd` through `cmd.exe`, which cannot keep a UNC working directory and runs in `%SystemRoot%` instead, so the config read-back would resolve no project layer for a mapped-drive project, and the launcher's own `node` lookup is not Crew's. A shim their row's `npm_bin_entries` matches is therefore started as the file it launches, for OpenCode's version probe, read-back and session and for Copilot CLI's session: a `.exe` entry (OpenCode 1.16 on, the native `copilot.exe` that Copilot CLI's loader starts) as it is, a script entry (older OpenCode, Copilot CLI's `npm-loader.js`) under the `node.exe` beside the shim, else the `node.exe` a lookup on the session's PATH finds (a scheduled job's own `PATH` over the gateway's), made absolute, never a `node.cmd` (`_npm_windows_shim_argv`). A script entry with no `node.exe` found fails the start with `AcpNodeMissing`, a non-transient, user-worded `AcpError` telling the user to install Node.js, which `ensure_ready` raises once without its retry, and logs the searched directories as a warning instead of putting them in the chat; the shim is never started in its place.
- **Sandbox ownership**: the launch tail both drivers call (`acp.launch.launch`) calls `sandbox.wrap_argv()` to wrap the command with platform-native isolation (Linux: two-stage `unshare -rm` → `unshare -U` bind-mounts + UID drop; macOS: `sandbox-exec` Seatbelt profile). On Windows, where Kiro Crew has no native OS wrapper, an explicitly classified official Kiro backend delegates to Kiro CLI's built-in sandbox. Codex, Copilot CLI, OpenCode and Strands use the [Windows harness mask](security.md#windows-harness-mask) when it applies (`tool_gate.windows_mask_state`), not the no-backend policy. A spawn that reaches the no-backend policy on Windows may run unconfined. The parent passes a fully scrubbed child environment on every platform, which is the enforcement point for raw Windows delegation. Configurable via `sandbox_mode` constructor param (`"auto"` default, `"off"` to disable). See `docs/system-specs/modules/security.md`.
- **Parent-level channel-credential scrub**: both spawn paths (`AcpClient._spawn` and `AcpRuntime._spawn_admitted`) hand their plan to the one launch tail (`acp.launch.launch`), which builds the child environment from a raw `os.environ` copy (plus `_extra_env`) and, after merging `_extra_env`, runs `sandbox.scrub_agent_subprocess_env(env, forward_ssh_auth_sock=...)` on it before `create_subprocess_exec`. That one scrub composes `scrub_env` (the `_SPAWN_SCRUB_ENV_PREFIXES` credential families: AWS secret and session variables, `SSH_AUTH_SOCK` unless the operator's forward consent is on, `GNUPGHOME`, `GIT_ASKPASS`, and the Slack/WeCom/Telegram tokens and owner id in `_AGENT_DENIED_ENV_KEYS` seeded into `os.environ` by `config.loader.load_credentials`) with the `_PYTHON_ENV_PREFIXES` interpreter variables. This is required because these paths do NOT route through `sandboxed_spawn_argv`, and the OS-sandbox launcher only strips those keys for the `cc`/`strict` tiers — on the default `auto`/`standard` tier the launcher leaves them in place, so without the parent scrub they would be inherited by the agent subprocess. The exact set and the Windows-delegation rationale are owned by `security.md` (Conditional Python-interpreter env strip). One credential is settled per-backend rather than by the deny list: `KIRO_API_KEY` (kiro-cli's own model credential, in `CREDENTIAL_KEYS` but deliberately NOT in `_AGENT_DENIED_ENV_KEYS`) is re-injected from the data home's `.env` via `config.loader.inject_kiro_cli_api_key` for a kiro-cli child (whose environment is where the CLI reads it — required after the Docker entrypoint scrubs it from the gateway's environ) and actively stripped via `strip_kiro_cli_api_key` for a foreign backend (Claude seam), which must never receive it. The KAS relay is a kiro-cli, so its answer follows the spawn plan's auth owner (`apply_spawn_env(..., cli_owned_auth=not plan.host_auth)`): a cli-owned relay (`--auth-method cli`) is handed the key like the kiro backend, because kiro-cli keeps no stored record of an API-key sign-in and the variable is the whole login; a Crew-owned relay has it stripped, because the engine prefers an environment key over the vault callback; Crew's own engine bundle is stripped too, except under the opt-in `agent.kas_api_key_sign_in` with an empty vault, whose plan is cli-owned and is handed the key the same way; both run inside the spawn paths' existing off-loop env hop.
- **`.env` `PATH` extension**: the child's `PATH` is the gateway's, plus `augmented_path` in the launch tail, so the one way the data home's `.env` reaches it is `config.loader.load_credentials`, which hands a `PATH=` line to `env.extend_process_path` instead of seeding it with `setdefault` (a process always has a `PATH`, so `setdefault` would leave the line inert). The line is a list of directories to ADD: each must be an absolute directory (`~` expands; a relative or unexpanded entry such as `$HOME/bin` is dropped with a warning), they land behind the existing `PATH`, which is kept byte for byte, and an entry it already holds is skipped so repeated loads do not grow it. It extends the gateway process's own `PATH`, so everything the gateway spawns sees it, and the terminal completion probe still filters that `PATH` through its ownership check. Every other `.env` key is still seeded with `setdefault`, and no allowlist or scrub list changes. Pinned by `test/test_dotenv_path_extension.py`. A non-`PATH` key the environment already holds with a different value therefore keeps the environment's value; `load_credentials` logs that once, naming the key and never a value. Each key is checked only the first time a load sees it per boot (`_shadow_checked_env_keys`), because later the environment may hold the loader's own seed or a dashboard write; a `secret://` reference is not compared. An in-app restart re-execs with the old environment, so its first load names a key whose `.env` line was edited: that edit is not applied until a stop and start. Pinned by `test/test_dotenv_shadow_warning.py`.
- **Conversation identity on the child env**: `AcpClient._spawn` sets `KIROCREW_CHANNEL_ID` from `_channel_id` and, beside it, `KIROCREW_SLACK_TEAM_ID` = the Slack workspace the channel lives in (`slack.team_ids.apply_slack_team_env`), on every backend that spawns through `acp/client_start.py` (kiro and Claude alike). Each is set when known and POPPED otherwise, because the child env starts from the gateway's own and an inherited value would name a conversation this session is not serving. The workspace is read at spawn from the one channel-to-home-workspace store that already routes outbound calls, `RealSlackClient._channel_team` (filled from `conversations.info`'s `context_team_id` by `ensure_channel_team`); the client hands that store to `slack.team_ids` when it is built, so the spawn path reads it without importing the Slack client and no second copy exists. There is no fallback: a channel whose home workspace was never resolved gets no value, rather than the bot's own workspace, which on an org-wide or Slack Connect install can be the wrong one. Only an id spelled like a Slack conversation (`C`/`G`/`D…`) is looked up, so a Discord or Telegram channel never inherits a Slack workspace, and an inbound event's `team` is never a source (it is the AUTHOR's workspace). A warm-pool process is spawned before it is claimed, so like `KIROCREW_CHANNEL_ID` the value reaches only a process spawned (or respawned) after `rekey()` named the channel. The mirrors' control-plane element (`providers/mirrors/identity.py`) carries the same pair. Consumer: a hook that opens the conversation as `slack://channel?team=<TEAM>&id=<CHANNEL>`. Pinned by `test/test_slack_team_id_env.py`.
- **Client application tag**: every kiro-cli ACP child on the kiro backend (the kiro harness's `apply_spawn_env` and `AcpClient._spawn`, both via `harness._common.apply_client_application_env`) gets `KIRO_CLI_CLIENT_APPLICATION=kirocrew` (`CLIENT_NAME`, the `clientInfo.name` value, is the same constant), overwriting any inherited value. kiro-cli puts it on the user-agent of every request to its model backend as `clientApp/kirocrew`, which is how a backend-side record identifies Crew traffic. `clientInfo.name` does not do this: kiro-cli keeps it in telemetry (`acp_client_name`) and in the `AWS_EXECUTION_ENV` of the tools it spawns, never on its own requests. The KAS harness does not set it: the v3 engine behind the KAS relay builds its own fixed user-agent, so the tag would reach no KAS model request until kiro-cli forwards it there. One-shot kiro-cli commands outside ACP (`/usage`, `whoami`, `--list-models`) run no model turn and are not tagged.
- **Operator env defaults for kiro-cli children** (`agent.child_env_defaults`, `acp/child_env_defaults.py::apply_child_env_defaults`): an operator mapping, empty by default and laid over host-sized defaults (`host_task_sizing.thread_pool_env_defaults` gives each pool name `min(cpus, 4)` only where the agents slice's task ceiling is in force -- `host_task_sizing.task_ceiling_in_force`, which reads `sandbox._probe_cgroup_scope`, the same probe that places agents in that slice -- and nothing on macOS, Windows or a Linux host without the slice; a configured name wins everywhere), filled into the env of every kiro-cli child -- the kiro and KAS harnesses' `apply_spawn_env` (sessions, background sessions, subagents) and `AcpClient._spawn` when `_is_kiro` (inside the `kiro_api_key=True` branch of `_resolve_spawn_env`) -- for keys the inherited env (gateway env plus per-session overlay) does not already carry; a present value, even an empty one, wins. Foreign harnesses get nothing. It runs in the existing off-loop hop and before `scrub_agent_subprocess_env`, so a default cannot reintroduce a denied name. It accepts only an allowlist (`sections.CHILD_ENV_DEFAULT_NAMES`): `TOKIO_WORKER_THREADS` and `RAYON_NUM_THREADS`, each a decimal integer string in [1, 1024]; anything else is dropped with a warning at config load, and `kirocrew config set` refuses an object written at the map or at `agent` that holds another name (`cli_config_settings_checks._unread_env_name_error`). The allowlist exists because each name is a measured kiro-cli pool knob, while any other variable would reach every process the agent runs. Intended use is capping kiro-cli's core-count-sized pools on many-core hosts. Trade-off: these are ordinary env vars, so every process the agent runs (MCP servers, tools, a user's own Tokio or rayon program) inherits them too and runs with the capped pools. Where the ceiling is in force the host default is still set, because the kernel counts every thread against the agent slice's `TasksMax` and uncapped pools filled that slice at a few dozen sessions on a 128-core host (kiro-cli about 277 threads, a tokio MCP server about 138; about 29 and 14 at four workers); a process that needs more workers sets the variable itself or the operator sets it here. The mechanism also depends on kiro-cli continuing to honour the generic variables; a kiro-cli release that sets its pool sizes explicitly would silently ignore them. A process-scoped cap inside kiro-cli would replace this.
- **No engine session titles on KAS** (`KasHarness.apply_spawn_env`, both the relay and the engine-bundle route): the engine gets `KIRO_DISABLE_SESSION_TITLE_LLM=true` unless its inherited env already sets the name (`false` included), the way the same method treats `NODE_USE_SYSTEM_CA`. It stops the extra `session-title` model request the engine sends at a session's first prompt to title the session for kiro-cli's own session list; Crew titles its chats itself and never reads that title, so every helper, chat, cron, worker and subagent session saves one request. An operator who wants the engine's titles sets `KIRO_DISABLE_SESSION_TITLE_LLM=false` in the gateway's environment. The engine does not publish the variable as a client switch, so an engine that stopped reading it would bring the request back silently, with no error; naming each session through the engine's `_kiro/session/rename`, which Crew does not call, is the fallback that also skips the request. It is an ordinary env var on the engine process, so the shell commands and MCP servers that agent runs inherit it too: a kiro-cli v3 session an agent starts from its shell goes untitled as well. The kiro (v2) harness and foreign harnesses do not set it. Pinned by `test/test_kas_session_title_env.py`.
- **Crew names its Claude sessions** (`acp/client_claude_session_name.py`, the claude counterpart of the line above): claude-agent-acp titles a new session from its first prompt with a model request unless the client named it, so each `session/new` on a member of `ACP_BACKENDS_CREW_NAMES_SESSION` carries `Kiro Crew: <what Crew calls the session>` in its envelope, where the handshake advertises `sessionCapabilities.title`. The start sends no request for it. `session/set_title` goes out only when Crew stores another title for the chat of a running session, and nothing waits for its answer. A restored or forked session keeps its title at the start. The read and the request are the claude client's and harness's, never `client_start.py`'s. See [claude-code-provider](claude-code-provider.md), *The adapter's session title*.
- **Node compile cache for the agent engine** (`acp/node_compile_cache.py::apply_node_compile_cache`): the same three call sites as `agent.child_env_defaults` call it right after that helper, so Node 22 can reuse a compiled copy of the engine's `acp-server.js` instead of compiling it at every start. **Security model:** a cache entry is code every later engine runs, and Node checks it only against the source's length and computable CRCs, so the cache lives under the `engines` leaf, which the OS sandbox mounts read-only (`sandbox_leaves._CREW_READONLY_LEAVES`), never under the agent-writable `cache/`; there is one directory per route so a writer on one route cannot reach the other. `test_every_cache_directory_is_one_the_sandbox_mounts_read_only` pins it. **Crew's engine bundle** (`agent.kas_bundle`; `KasHarness` with `_runs_crew_engine_bundle`) reads `<data home>/engines/node-compile/kas-bundle` once that directory exists, and only the gateway creates it: the bundle spawn plan calls `ensure_engine_bundle_cache`, which takes the engine's Node version (`InstalledKasBundle.node_version`), resolves the data home and the cache directory on the caller's thread, and starts at most one background prewarm thread per engine build per gateway process until one succeeds (a prewarm that succeeded leaves the per-process set, so a build whose tags are later lost is prewarmed again in the same process), plus, when there is something to remove, at most one prune thread at a time. With a known Node version the build counts as prewarmed only when its stamp AND a tag of that Node version are both in the cache; a stamp found without such a tag is removed so the build is prewarmed again, and a prewarm counts as succeeded only when a tag of that version is there after the move. The prewarm thread starts on `config.paths.run_with_data_home` with the caller's home, so it never reads `KIROCREW_HOME`, and it runs the sealed engine INSIDE the OS sandbox (`sandboxed_spawn_argv`, `strict` mode) with stdin at EOF, an environment of only `PATH`, the scratch `HOME` and `NODE_COMPILE_CACHE` (plus, on Windows only, `SystemRoot` and `WINDIR`, without which Node aborts with exit status 134 before it loads the engine), a kernel RLIMIT ceiling and a 120 s wall ceiling, then writes a `.prewarmed-<hash>` stamp keyed by the node and bundle files' paths, sizes and mtimes. The engine NEVER runs outside the sandbox; with no sandbox backend the wrap raises and the prewarm is skipped (fail closed). Inside the sandbox the engine's sealed bundle stays readable, the home/credential/workspace trees are hidden, and the one writable path is a per-process scratch dir under `<data home>/run` (the runtime parent the sandbox lets a child's own scratch be carved writable; the `engines` leaf cannot be carved). The engine writes its compile cache into that scratch, and the gateway -- not the engine -- relocates the entries into the read-only `engines` cache afterward, validating each one (a real regular file, no symlink or hardlink by `lstat`, a Node compile-cache name, within a per-file/total-size and count budget) and discarding the whole batch on any doubt, since V8 integrity-checks a cache entry only by the source's length and CRCs. The scratch is gateway-owned under the sandbox's read-only `run` parent, so a sandboxed agent cannot write it; the validation is defense-in-depth. The prewarm does not isolate the network (the OS sandbox has no network-namespace primitive), but it runs no model turn (stdin at EOF). As a second layer behind the sandbox, the engine loads behind a `--require` bootstrap (`_CONFINE_BOOTSTRAP`) that filters Node's module resolution -- both `_nodeModulePaths` (the parent walk) and `_resolveLookupPaths` (which also adds `$HOME/.node_modules` and `$HOME/.node_libraries`) -- down to the engine bundle root. A bare name the bundle does not vendor (the optional `long`, `bufferutil`) then fails to resolve rather than reaching a directory outside the bundle, which the engine already tolerates, so it still starts. Real engine spawns run inside the sandbox and are not given the bootstrap. The session that triggers it starts uncached; a failed run leaves no stamp and is retried by the next gateway process. Inside the sandbox a write to the cache fails, and Node ignores it without output. **kiro-cli's engine** (the kiro harness, the auxiliary kiro-cli spawn, and the KAS relay through kiro-cli) gets `<data home>/engines/node-compile/kiro-cli` only when `effective_sandbox_mode(configured_sandbox_mode())` is `off`; then that engine writes the cache itself (created `0700`). Under any other tier it gets nothing: its binary and bundle sit in the user's home, which a sandboxed agent can write, so the gateway never runs them outside the sandbox to fill a sealed cache. Fill-only: an inherited value, an empty one included, wins, and an inherited `NODE_DISABLE_COMPILE_CACHE` leaves the variable unset. Any failure (an unresolvable data home or tier, an uncreatable directory) leaves the variable unset and the spawn goes on. It is not set on the gateway's own environment, so Crew's pooled MCP backends do not see it, and foreign harnesses get nothing. Trade-off: the variable is an ordinary one, so the agent's Node MCP servers and tools inherit it, and where they can write the directory (tier `off`) each Node version adds its own `v<version>-<arch>-<hash>[-<uid>]` tag. At every bundle spawn the gateway removes, off the spawn path, every top-level tag directory of `kas-bundle` whose Node version is not the engine's (never following a link or junction, and never through a linked cache directory) and, when it removed one, first the other builds' `.prewarmed-*` stamps; every removal error is logged and skipped. Node keys an entry by the compiled file's path and validates it against the content, and each engine version installs to its own path. Residuals: at tier `off` a Node child of another version (an `npx` MCP server) compiles cold at its starts, since its tag is removed at each engine spawn and it writes one only when it exits; in a cutover overlap, two live gateways on one data home whose engines run different Node versions remove each other's tags, so each spawn after the other gateway's starts cold and prewarms again, a peer still on a release from before this change never prewarms again and stays cold until it restarts (or, on another build of the same release, can stamp after its entries were removed and stay cold), and a prewarm whose relocation loses that race is not retried until restart. Each prewarm also removes, from every tag it relocated into, each regular file it neither wrote nor found already there (an earlier engine build of the same Node release, which installs to its own path, so no engine reads its entries again; a child of the engine's own Node release), and before the first such removal every other build's `.prewarmed-*` stamp, and again after it (a build that stamped meanwhile), so an earlier build that runs again (a rollback, a second gateway on another build of the same release) is prewarmed again rather than trusted: each such switch costs a cold session and a prewarm. A prewarm that finds, once its stamp is written, that one of its relocated files is gone (another build's prewarm removed it meanwhile) removes its stamp and counts as failed (when two prewarm at once, either or both may fail; a failed build is retried by its next gateway process). Nothing is removed from a tag whose relocation hit an error, and a link or junction in place of the cache directory or a tag is not entered; entries an engine wrote itself at tier `off` after its prewarm stay until the next prewarm, and a tag of the engine's Node version that the prewarm did not write (another user id or V8 flag hash on a shared home) keeps its entries. **Unused entries** (`_remove_unused_entries`): where the engine fills its cache itself, a regular file (by `lstat`, in a real tag directory) whose later of access and modification time is over 30 days old is removed; tag directories stay, since Node creates one when it starts and fills it only when it exits. That covers the kiro-cli route, because Crew does not know which Node version kiro-cli's engine runs: every `apply_node_compile_cache` call, whatever its route, tier or inherited value, starts it on the one-at-a-time prune thread when that directory exists. It also covers `kas-bundle` where the prewarm fails closed (the strict wrap raises), from that branch, so once per engine build per gateway process: there no prewarm relocates and the engine, at tier `off`, fills the directory itself. It skips a `kas-bundle` that holds any `.prewarmed-*` stamp: a prewarm filled it, for engines that may be sealed and unable to write an entry back, and a prewarm that runs keeps it clean; so a cache that keeps a stamp from a time a prewarm ran, on a host where none runs now (one that lost its sandbox backend), is not aged. Node reads an entry at every use, so where reads update access times (`relatime`, `strictatime`) an entry reaches the limit only after a month in which no engine on that route started (the first start after such a month is cold); where they do not (`noatime` mounts; macOS, which by default updates an access time lazily; NFS reads served from the client's cache; NTFS with last-access updates off) an entry still in use is compiled again once a month, and engines that start before one of them exits cleanly start cold. A user who moved wholly to a foreign harness keeps the kiro-cli folder, since nothing calls the helper.
- **Operator environment for every agent child** (`agent.env`, `acp/agent_env.py::agent_env_overlay`): an operator mapping, empty by default, laid over the inherited gateway environment by the shared launch tail (`acp.launch.launch`) for every backend on both drivers, through `LaunchTools.agent_env_overlay` (bound by each driver's `_launch_tools`; the field defaults to an empty answer for a test-built `LaunchTools`). It is applied off-loop through the guarded hop right after `{**os.environ}` and before `request.extra_env`, so a value here wins over the gateway's own value while the driver's `extra_env`, its `env_before_scrub` step (session identity, credential repair) and every variable set after the scrub win over it, and `scrub_agent_subprocess_env` still removes any denied name. The set-if-unset defaults (`agent.child_env_defaults` in `env_before_scrub`, the `PYTEST_XDIST_AUTO_NUM_WORKERS` cap after the scrub) only fill a name `agent.env` left unset, so `agent.env` wins over them. Shell tool calls and the MCP servers the agent starts inherit it from the agent process; Crew's own pooled MCP backends, the gateway and the one-shot helper commands (`whoami`, `/usage`, `--list-models`, the knowledge worker) do not, since they are not agent children. The env-sensitive tool-gate read-backs (opencode, pi, DeepSeek) build their probe environment with the same overlay in the same position (`{**os.environ, **session._agent_env_for_spawn(), **session._extra_env}`), because those harnesses locate their config through the environment and a read-back must vouch for the configuration the session runs under. One spawn reads `agent.env` once: `AcpClient._agent_env_for_spawn` caches the first reading (reset at the start of each `_spawn`), and the client hands that reading to the tail as `LaunchRequest.agent_env`, so a config save between the read-back and the launch cannot point the child at a config the read-back never checked; with no reading yet (`None`, every host without a read-back, and the runtime driver) the tail reads it itself. `agent.env` is a session-manager factory path (`SessionManager._FACTORY_CONFIG_PATHS`), so a change replaces warm pooled processes, and `_on_config_change` also parks the shared background runtime (`retire_for_spawn_change`, see [session](session.md)) so background and cron sessions move to a process that reads the new map; a running session, and subagents sharing its companion runtime, keep the environment their process started with. On Windows the overlay folds names to upper case, the spelling `os.environ` holds there, and the scrub check compares upper-cased names everywhere. Name and value validation is the config layer's (`sections.coerce_agent_env` at load and `sections.agent_env_write_refusals` at save, which refuses the write; see [config](config.md)); the overlay additionally drops, with a warning, a name the agent scrub would strip (`sections.agent_env_scrub_removes`, the same check the save path makes), so it is never silently undone. Rejected alternatives: per-workspace or per-session scopes (no consumer yet; the global map covers the reported cases) and widening `agent.child_env_defaults` (an allowlist of kiro-cli pool knobs with fill-only semantics, the opposite contract).
- **Inherited scratch exports are judged before any configured layer** (`agent_scratch.drop_inherited_scratch_env`, called by the launch tail right after `{**os.environ}` beside `drop_foreign_inherited_port`): a gateway restarted from inside an agent shell carries that shell's whole `scratch_env` set -- `TMPDIR`/`TMP`/`TEMP`, `KIROCREW_SCRATCH` and `KIRO_CHAT_LOG_FILE` -- naming a per-process directory under the managed scratch root that another pid owns and the hourly sweep reclaims once that owner is dead. A spawn that allocates its own directory overwrites every key, but a spawn whose allocation fails runs "with inherited temp", and without the drop that temp is the dead tree for the child's whole life (`tempfile` raises `ENOENT`; npm spins at 100% CPU with no output). The same shell also exports its Codex runtime's private `CODEX_SQLITE_HOME` (`runtime_spawn_launch._point_private_state_at_scratch`), which the Codex harness would read as the operator's choice (`sqlite_home_set`), so every Codex runtime would be handed that one unmounted, unseeded directory; the drop judges it too (`agent_scratch._ALLOCATED_ENV_KEYS`, kept apart from the `scratch_env` key set). The gateway drops an under-root value at start, before any spawn plan reads it, so each Codex runtime allocates its own; in a process that skipped that start drop, the plan has already read the value, and the launch tail's drop leaves the child on codex's own default home under `CODEX_HOME`. Any of those keys whose value lies lexically under `agent_scratch.scratch_root()` (the root itself included) is deleted, so the child falls to its platform default; a value outside the root is the operator's own temp directory and is kept, because it is the right inheritance when scratch cannot be allocated. A kept value writes one DEBUG line, `scratch env kept: key=<KEY> under_root=False equal_after_prefix_strip=<bool>`, naming the key and never its value; the bool says whether it would count as under the root once both sides lose Windows' `\\?\` prefix, so a support bundle can tell a spelling miss from the operator's own temp. `agent.env`, `extra_env` and `env_before_scrub` are applied after the drop, so a value an operator or driver sets is never judged. This is the agent-spawn twin of the cron child's `_clean_cron_env` re-point (`modules/learn-cron-dashboard.md` § "Temp directory"); it drops rather than re-points because the launch tail has no reason to know the platform default. `test/test_launch_inherited_scratch_env.py` pins the key set to what `scratch_env` writes and drives the dead-tree case through the real client launch. The gateway applies the same rule to its own environment at start, re-pointing a dropped temp key at its own default ([slack-gateway](slack-gateway.md), `agent_scratch.drop_own_inherited_scratch_env`). `pod exec` runs the same drop on the client env it builds (`pod/runtime.build_pod_env`), so a child that works under `TMPDIR` (`eval` builds its workspace there) is not handed a scratch directory the sandbox masks.
- `_resolve_kiro_bin()` belongs to the Kiro CLI harness code kept until its deletion (phase 4b of `rfc-kiro-crew-drops-kiro-cli`); no KAS start reaches it, since `KasHarness.resolve_spawn` always launches Kiro Crew's own engine through `_bundle_spawn_plan`. It delegates to the side-effect-free `kiro_cli.resolve_kiro_cli()` discovery module shared with first-run setup. It checks the explicit `KIROCREW_KIRO_BIN` operator/test override first, then the desktop app's bundled copy (`KIROCREW_BUNDLED_KIRO_DIR`, set by the Electron shell only when the payload shipped; the candidate there is `<dir>/kiro-cli-chat`, `kiro_cli.BUNDLED_KIRO_CLI_ENTRY`, because the `kiro-cli` launcher never resolves the chat binary beside itself), then the supported fixed install locations and augmented PATH (`kiro_cli.known_kiro_cli_dirs`; on Linux the root-owned `/usr/local/bin`, `_LINUX_SYSTEM_DIRS`, comes last, after the inherited PATH); the bundled directory sits in the fixed part of the list, so `pin_kiro_cli` (the off-`PATH` pin every unattended spawn uses) resolves it too. Setup status may inspect the same candidates but never mutates the override or other process-global environment. The gateway's prerequisite service and the direct `chat`/`tui`/`run`/`consolidate`/`eval` CLI entry paths both register the override's canonical path and first-observed digest before any provider can be created; process-lifetime first-observation-wins semantics prevent a later service reconstruction from blessing replacement bytes. `runtime.py` imports and reuses the ACP wrapper so both ACP transports select the binary identically. Immediately before OS sandboxing, `sandbox_argv.py` routes argv[0] through the edition-neutral `PlatformContext.agent_executable` resolver; the public Default is identity and a companion can return a direct executable behind an edition-managed launcher without changing the core. No core-side swap of the resolved binary remains above that seam: KAS spawns its own engine through `_bundle_spawn_plan`, and the kept `KiroHarness.resolve_spawn` puts the resolved `kiro_bin` straight into `argv`.

  Separately from any start, doctor's `_chat_delegate_target` (`doctor_checks/services.py`) still reads a resolved `kiro-cli`'s version, through `kiro_cli.resolved_kiro_cli_version(..., wait=True)`: the pin's own `kiro_cli_version_at` when the file is the pinned install by real path, otherwise the strict-sandbox `kiro_cli_path_probe`, read inline through `version_now` because doctor is a one-shot process that never warms the probe's cache. From 3.0.0 `kiro-cli` is the chat binary itself (`kiro_cli.standalone_kiro_cli`) and is probed as itself; below that the launcher's `kiro-cli-chat` is the target.
- When no kiro-cli is found, every spawn path raises the one `kiro_cli_not_found_message` text with the structural tag `kiro_cli_missing`: `AcpKiroCliMissing` (`acp/kiro_cli_missing.py`) from the kiro and KAS harnesses, and an `AcpError` with the tag set on the dedicated client. The dashboard's terminal arm turns the tag into the `kiro_cli_missing` row kind (`_terminal_error_meta`), and a feature-request chat's error card reads that kind to offer the repository's issue form instead of Resume, because "Request a Feature" is an agent turn and cannot run without the CLI. The decision comes from the tag, never the prose. Other backends' not-found refusals (codex-acp, claude-agent-acp, pi) stay untagged: their binaries are an install the operator chose.
- The dashboard `/api/models` one-shot subprocess validates completion before parsing stdout: nonzero exit (with a bounded, redacted stderr tail), empty stdout, malformed JSON, or a payload without a model list each returns HTTP 503 so the client retries. A subprocess failure is never misreported as `JSONDecodeError` or cached as a successful empty model list. Before the spawn, it uses `config.loader.inject_kiro_cli_api_key` off-loop just like the interactive Kiro ACP path, so a headless Docker gateway whose entrypoint moved `KIRO_API_KEY` out of the long-lived parent environment still authenticates this official fixed-argv `kiro-cli` read; the general child-environment scrub remains unchanged. The catalog is held in memory
only (not persisted, with bounded rows). One shared single-flight `--list-models`
fetch serves every request, under a 90 s ceiling
(`_LIST_MODELS_BACKGROUND_TIMEOUT_SECS`) that outlives the 10 s request wait
(`_LIST_MODELS_SUBPROCESS_TIMEOUT_SECS`, after which the request answers 503
`model list timed out`). A cached catalog is served at once and refreshed behind
the reply once it is older than 300 s (`_LIST_MODELS_CATALOG_TTL_SECS`). Every
degraded `/api/models` 503 carries a machine-readable `code`: the generic
`model_list_unavailable` on the timeout and subprocess-failure branches, and
`model_list_sandbox_unavailable` on a genuine sandbox refusal (below). An expired
or signed-out login is classified in `_fetch_kiro_catalog` from the subprocess
output and answers `kiro_prerequisite_required` instead of the generic code, so
the dashboard can tell the user to run `kiro-cli login` rather than report a
transient failure; the model-list banner reads that code to show the sign-in
message, and shows a failed fetch's own error text under its lead
(`modelListHealth.useModelsDegradedReason`). No token or credential text is logged.
- **One-shot `kiro-cli` calls are supervised.** `--list-models`, `whoami` and the
  `/usage` scrape spawn through `kiro_prerequisite.spawn_supervised_oneshot`: the
  process-group supervisor runs in `--reap-survivors` mode in its own session and
  ends whatever the call left in the group, such as a credential helper a launcher
  wrapper started. On Linux the supervisor's `python` is `/proc/self/exe`
  (`supervised_tree.supervisor_interpreter`), the program the gateway runs, never a
  virtual environment's `bin/python`, which the sandbox leaves writable; so is the one
  `_run_process` starts around a probe. Where the supervisor is unavailable (Windows), the wrapper is
  not a trusted system binary, or the host cannot reap (no pidfd, e.g. macOS), the
  call runs unsupervised, noted once at INFO. The helper also defaults `creationflags` to
  `CREATE_NO_WINDOW` (`platform_compat._SUBPROCESS_NO_WINDOW`, `0` off Windows) and keeps a
  caller's own flags, so a console-subsystem child of the console-less gateway opens no
  console window; `/api/models` re-polls `--list-models` every 8 s while degraded.
- **One-shot `kiro-cli` reads spawn at the CONFIGURED sandbox tier**, via `sandbox.configured_sandbox_mode()` (`agent.sandbox`, falling back to `"auto"` and warning when the config cannot be read — an unreadable config must not yield a looser tier). The affected sites are `/api/models` (`--list-models`), and in `handlers/sessions_parts/usage_scrape.py` the `whoami` identity fetch and, in `handlers/sessions_parts/usage_refresh.py`, the `/usage` text scrape. On Windows all three pass `is_kiro_cli=True`, so a default `"auto"` install delegates to Kiro's built-in sandbox exactly like interactive chat and needs no broad unsandboxed-exec opt-in. Each passes an explicit child environment that `scrub_agent_subprocess_env` built from a copy of the gateway's environment, after `config.loader.inject_kiro_cli_api_key` (off the loop) added kiro-cli's own `KIRO_API_KEY` from the data home's `.env`: `/api/models` in its handler, the two usage reads through `usage_scrape._kiro_cli_child_env`. On a post-scrub Docker gateway signed in with the key alone, that is what lets `whoami` report the key's sign-in and `/usage` print its plan. The key is kiro-cli's own credential: `/api/models` already hands it to the same binary, and these children inherit it on a host whose gateway environment holds the `.env` line. The configured-tier seam still matters for an explicit `agent.sandbox="off"` and for platforms with a Crew backend: a one-shot read must not silently request a stricter posture than the same long-lived Kiro binary. Use `configured_sandbox_mode()` for a spawn of the same binary under the same posture as chat — **not** for spawns that deliberately pin their own tier (the prerequisite probes' `strict`, the credential-free registry clones). Governance still clamps the result up via `_clamp_sandbox_mode`, so a `sandbox.min_level` floor overrides it like any other caller-supplied mode.
  - **Accepted trade on the two usage-refresh sites**, stated explicitly because it is a real (small) loosening on hosts that *do* have a backend: they follow the configured tier rather than a fixed `"standard"`, so on Linux with an explicitly configured `agent.sandbox="off"` they spawn with no Kiro Crew wrap and do not hide `_STANDARD_DIRS` (`.gnupg`, `.config/gcloud`, `.azure`, `.docker`, the auth-staging dir). This is deliberate and is the *same* posture the interactive chat spawn of that identical binary already runs under on that identical host — a one-shot `whoami` cannot need stricter confinement than the long-lived chat session, and the previous asymmetry was an accident of a hardcoded literal, not a designed boundary. Both spawns are fixed argv with no agent-influenced arguments, `kiro-cli`'s own internal sandbox is the layer `"off"` defers to, and an operator who wants the wrap back sets `agent.sandbox="auto"` — the shipped default — which then applies uniformly to chat *and* these reads instead of only to these reads. The narrowness matters: this loosening is reachable only on a host where the operator has *already* declared `"off"` and thereby accepted that posture for every chat turn, which is a far larger and longer-lived exposure than one `whoami`.
  - **All three wraps run OFF the event loop**, in `subprocess_executor()`, via one small per-site helper (`_wrap_list_models_argv`, `_wrap_argv_whoami`, `_wrap_argv_usage_scrape` → `_wrap_argv_at_configured_tier`). Two blocking reads are involved and both must land in the worker: `configured_sandbox_mode()` stats — and on a cache miss re-reads and revalidates — `config.json`, and non-delegated `wrap_argv` calls can cold-probe the backend with a synchronous `subprocess.run(..., timeout=5)`. The mode is therefore resolved *inside* the helper. Each helper passes **`is_kiro_cli=True` explicitly**: on Windows this positive classification is the security gate for Kiro's internal-sandbox delegation, and `_spawns_kiro_cli` basename inference is intentionally insufficient. Both ACP spawn paths already use the same capability-set classification; any new one-shot official-Kiro spawn must too. The helpers are deliberately *named* for the chokepoint they call because `test_spawn_audit.py` audits routed spawns structurally.
- A **genuine** sandbox refusal on `/api/models` remains possible when the spawn is not positively classified, requests extra path restrictions, cannot write its critical delegation audit, or is not the official Kiro backend. It is caught as `SandboxUnavailableError` **before** the generic `except`, and answers 503 with `code: "model_list_sandbox_unavailable"`. A normal fresh Windows install of the official Kiro CLI follows the positively classified delegation path instead.
- **Poll-driven spawn sites are readiness-gated.** `kiro-cli` auto-launches an
  interactive browser login for any subcommand run unauthenticated
  (`--no-interactive` does not suppress it; there is no opt-out env var). Every
  dashboard endpoint that shells out to `kiro-cli` on a timer therefore calls
  `reject_if_kiro_unverified()` BEFORE resolving or spawning the binary:
  `/api/models` (polled every 8s while the model list is degraded or cold) and
  `/api/sessions/usage` (polled by the credit pill: fast, ~2.5s, while the
  reading is unsettled — an empty warming cache or a pre-readiness 503 — then a
  30s steady cadence once a reading or a terminal state lands, or once 12 reads
  have settled without one, so a standing 503 or a down gateway is never polled
  faster than 30s for long). Both return the
  shared `kiro_prerequisite_required` 503 (`kiro_probe_timed_out` when the latest
  readiness probe timed out) — the same degraded response their
  timeout branches already produce — so the client contract is unchanged and
  only the subprocess is skipped. Neither gate runs on the KAS bundle route,
  where no kiro-cli is spawned: `/api/models` dispatches to
  `models_kas_bundle.api_models_kas_bundle` first (see "The model picker follows
  the route" below), and `/api/sessions/usage` takes its vault-owned path.
  On KAS's relay started on Crew's sign-in alone, `/api/models` answers the
  gate's refusal with the engine's recorded list instead
  (`models_kas_bundle.api_models_kas_crew_relay`), and spawns nothing. With
  nothing recorded it answers `auto` marked `"cold": true`, except that a
  `kiro_probe_timed_out` refusal stands. On
  `/api/models` the gate is not the only
  source of that code: when the gate passes but the spawned `--list-models` read
  itself surfaces an expired or signed-out login, `_fetch_kiro_catalog`
  classifies that output and answers the same `kiro_prerequisite_required`, so an
  auth lapse that opens mid-poll is reported as a sign-in prompt rather than a
  generic degraded 503. Without this gate a signed-out gateway opened
  a browser window every 8 seconds indefinitely. These are the **only** blocking
  readiness gates: ordinary sends are ungated, because a failing ACP attempt
  reports its own `AcpAuthRequired` (see the governance of latched readiness in
  `modules/learn-cron-dashboard.md`), whereas a timer-driven spawn has no turn to
  carry that error. These sites authorize on a **freshly verified** probe
  (`verified_ready`), never the bare latch — a stale `ready=True` would
  green-light exactly the signed-out spawn the gate exists to prevent. The
  freshness bound differs by site: `/api/models` keeps the tight 30s ceiling
  (`_VERIFY_MAX_AGE_SECS`) because it is polled while degraded or cold and has no cooldown
  on its spawn while no catalog is cached, so a wide window would re-open the
  browser-login storm; `/api/sessions/usage` reads on a 5-minute
  `_POLL_GATE_MAX_AGE_SECS` because its spawn is already throttled to one fetch
  per `_USAGE_REFRESH_SECS` (600s), so the wide window cannot storm it and only
  spares the credit pill the inline probe. The fast unsettled-state poll does
  not change this: it serves the cached payload and reads the same 5-minute
  latch, so it neither re-probes readiness nor spawns `kiro-cli` more often —
  it only shortens how long the pill waits to SEE the cache the background
  fetch has already warmed. The widened worst case is one
  stale-`ready=True` usage spawn up to five minutes after an external logout,
  still caught sooner by the identity-change re-probe and by Refresh.
  Both spawn sites call the gate with `harness_turn` left False: a Crew sign-in
  never authorizes a `kiro-cli` spawn. Only the callers that merely start a turn
  (`harness_turn=True`) accept that sign-in instead.
- **`AcpAuthRequired` is the authoritative logout signal.** Readiness is probed
  at gateway start and on explicit user action only, so a mid-session sign-out is
  discovered when the ACP attempt fails, not by a poll. `AcpRuntime`/`AcpClient`
  translate the stderr `not logged in` banner into the non-retryable
  `AcpAuthRequired`; the dashboard turn loop handles it ahead of the generic
  `AcpError` branch (it is a subclass), never re-queues it, surfaces the
  actionable `kiro-cli login` message in the transcript, and latches the
  prerequisite service to signed-out. That error card is the **only** sign-out
  signal the dashboard shows — there is no reauthentication banner and no paused
  session state (see `modules/learn-cron-dashboard.md` § "The dashboard does not
  guide the user to sign in").
- **A signed-out `kiro-cli-chat` gives no stderr banner, so `whoami` decides.**
  The bundled chat binary (the desktop app runs it directly, with no launcher in
  front) starts and opens sessions with no sign-in, then fails every
  `session/prompt` with `-32603 ... dispatch failure` and prints nothing on
  stderr. That frame is classified as a transient connection failure. When such
  an error reaches `AcpSessionProvider.stream` on the kiro backend before any
  event, the provider asks `kiro_prerequisite.kiro_signed_out_confirmed()`: the
  gateway's prerequisite service (registered at dashboard start) runs `whoami`
  alone on the binary its boot probe verified, at most once per 30 s under one
  lock, and answers True only when `whoami` exited non-zero saying
  `not logged in`. This is the one probe on the send path, and it runs only
  after a turn has failed; its verdict is kept apart from the readiness latch,
  which it never writes. Then the provider raises
  `AcpAuthRequired` instead, so the turn takes the sign-in path above with no
  retry ladder. A timed-out or refused `whoami`, a failure after output, the
  KAS backend, and callers with no registered service (the CLI) keep the
  connection-failure retry unchanged. Pinned by
  `test/test_acp_signed_out_dispatch_failure.py`. Off the send path, the
  Connections mint (`connections/mint.py`, `start_oauth_mint`) is another
  caller: it asks only after its dedicated client's readiness wait failed with
  an error that carries no reason of its own (no `kiro_cli_missing` tag, no
  `mint_reason`) or hit its deadline, and records `mint_kiro_cli_signed_out` on
  a True answer (see [connections](connections.md)).
- **The readiness `whoami` runs against the real home, like an ACP session.**
  `kiro_prerequisite._run_auth_command(..., isolate_home=False)` runs the
  resolved CLI against the real environment/home under the standard OS sandbox
  with only the Kiro Crew data home hidden, and executes a sandbox-visible
  private snapshot of the resolved bytes (keeping the resolved basename so a
  multiplexer still dispatches). A rewritten `HOME` breaks any CLI whose session
  or tool registry lives in the real home — a toolbox multiplexer cannot even
  resolve itself — so the isolated probe reported such CLIs signed-out even
  though a real session authenticates fine.
- **Sign-in is fully delegated to `kiro-cli`.** `kiro-cli login
  --use-device-flow` runs against the user's REAL home and writes its own
  credential store, exactly as it does from a terminal. Kiro Crew stages no
  credentials and copies none back — the staged-home publish path (and the
  "Kiro identity changed during sign-in" conflict two racing gateways could
  hit) is gone. The isolated credential-minimal home remains available for
  callers that opt into it, so a probe can never read the real `~/.aws` /
  `~/.ssh`; the operator-initiated login runs in the real home inside the same
  OS sandbox posture ACP already uses, with the Kiro Crew data home hidden.
- 10MB stdout buffer for large JSON-RPC lines
- stderr drained in background (`_drain_stderr`) to prevent pipe deadlock. Each line bumps `_last_activity` (liveness for `is_responsive`), is appended to the bounded 20-entry `_stderr_lines` diagnostic ring buffer, and is forwarded as a redacted `WARNING`. **Exception — suppression filter:** lines matching a marker in the module-level `_SUPPRESSED_STDERR_MARKERS` tuple (currently `thinking_tokens` and `"subtype":"session_title_changed"`) are dropped — no `WARNING`, not appended to the ring buffer — but **still** bump `_last_activity`. This handles the claude-agent-acp "Unexpected case: {...thinking_tokens...}" stderr noise, and the same branch's one line per name Crew gives a session, whose `session_title_changed` payload is only that name. **Mechanism** (confirmed by reading the vendored adapter's `dist/acp-agent.js`): claude-code emits a `system` message with subtype `thinking_tokens`, but the adapter's `switch (message.subtype)` enumerates only ~18 known subtypes (`init`, `status`, `compact_boundary`, `memory_recall`, `api_retry`, …) and routes anything else to `default: unreachable(message)`, which writes `logger.error("Unexpected case: " + JSON.stringify(message))` to stderr — one line per token delta, measured at ~10 lines/sec during active thinking (one per 2–4 thinking tokens). The payload is only `estimated_tokens`/`_delta`/`uuid`/`session_id`, so dropping it loses no response content. This is a forward-compat gap in the vendored adapter, **not** new behavior in a specific claude-code build — the `thinking_tokens` event is present in both `2.1.165.357` and `2.1.168.358` (verified by string-matching both bundled `claude` binaries), so it predates the `.168` update that drew attention to it. The cleaner long-term fix is upstream (add a `thinking_tokens` case to the adapter or bump the vendored version); this filter is the version-agnostic stopgap that also absorbs the next unenumerated subtype's flood. (Note `thinking_tokens` is by far the dominant subtype hitting `unreachable` — ~14k occurrences vs. a handful of rare `permission_denied` across retained logs — which is why the marker tuple stays narrow rather than suppressing all "Unexpected case" lines.) Two concrete reasons to drop rather than downgrade the level: (1) **log hygiene** — `gateway.log` uses `RotatingFileHandler(maxBytes=2MB, backupCount=3)` (`cli_logging.py`), so a sustained burst rolls genuine diagnostics out of the retained 8MB window; (2) **event-loop load** — `_drain_stderr` runs on the gateway event loop, so each forwarded line costs two regex redaction passes and a log-queue put on the same loop that streams responses (the gateway's file handler writes from a `QueueListener` thread) (small per session, compounding across concurrent thinking sessions). Keeping liveness prevents the idle watchdog from killing an actively-thinking turn; skipping the ring buffer stops a burst from evicting the last real errors. A throttled `DEBUG` summary (≥ `_SUPPRESSED_STDERR_SUMMARY_INTERVAL_SECS` apart, plus a flush at EOF) keeps the suppression observable. Match substrings are kept narrow so a genuine error is never silently swallowed. This is a log-volume / event-loop-load reduction — **not** a fix for any turn-stall or "agent not responding" symptom (no such causal link was established).
- A failure path reads that ring only after a bounded settle of the drain (`settle_drain`, 0.5 s): the EOF branch of `_read_message`, the failure classifiers behind `AcpClient._settle_stderr` and `AcpRuntime.settle_stderr` (at startup, and the per-turn death check in `_prompt_loop`, where a stopped turn ends as the cancel rather than `AcpProcessDied`), and the shared runtime's failed-start cleanup. The settle absorbs the drain's own outcome — its timeout, its error, its cancellation by a teardown — but never a cancel of its caller, told apart by the caller's `cancelling()` count growing during the wait. A Stop, shutdown or outer deadline that lands there propagates: `ensure_ready` ends instead of spawning a second child on its retry arm, after running the cleanup and reset that arm had already decided on (`_classify_failed_start`, which logs a cleanup failure rather than letting it replace the cancel), and a shared runtime's startup site raises the cancel rather than a generic death. Two callers differ on purpose. The EOF branch waits unshielded, because its child has exited and a drain outliving the budget is held open only by a descendant, so later settles on the same failure would wait again. `_failed_start_cleanup` absorbs a cancel of its own task, as its tree scan does, so the kill still runs. Pinned by `test/test_acp_sandbox_init_classification.py` and `test/test_acp_provider.py`.

### Member MCP routing

Member clients and runtimes use the ordinary direct or pooled MCP transport
supported by their backend. The gateway captures canonical member/store routing
from authenticated session identity; `member_context` controls native instruction
deduplication. Memory V2 neither discards the shared broker overlay nor requires
a member-specific sandbox or direct-MCP capability.

KAS starts a stdio MCP server with the engine's own process environment, plus
`AWS_SDK_UA_APP_ID`, plus the entry's `env`, which wins. Measured on the engine
kiro-cli 3.5.0 runs (`@kiro/agent` 0.66.119) and on the one Kiro Crew bundles
(0.66.117): a server started through Crew's launcher held every variable of its
engine with the engine's value, but `KIROCREW_HOME`, which the launcher
(`kas_env_shim`) takes off.
That environment is the one Crew spawned the engine with: what Crew's launch
passes it from the gateway's environment, and what an edition's launcher adds per
engine process (a credential broker's URL and session files, for one).

KAS projects the gateway's validated `KIROCREW_BOUND_PORT` as `KIROCREW_PORT`
for native managed MCP servers, on the entry, so the listener address comes from
the gateway itself, not an editable agent spec or the engine's environment.
Declared secrets remain withheld, a managed server relays no other
literal, and non-managed servers receive no gateway port.

An `env` value that is exactly `${NAME}` survives projection on every projected server
when the edition lists `NAME` through
`McpToolingProvider.kas_relayed_env_references()`; the public default lists none.
It also survives when `NAME` is in the session's own extra environment, the one
the engine was started with, and passes the session overlay's filters
(`rewriter_env.session_env_overlay`: only a name `agent.env` would accept and the
scrub keeps): `AcpRuntime._kas_custom_agents` projects inside
`session_mcp_env_refs.session_env`, and `session_env_reference_names()` joins the
relayed set. KAS resolves the reference from its own environment at spawn, so the wire carries
the name and never the value, and the server gets the engine's value under the
entry's key. Any other reference is withheld, because the KAS environment also
holds credentials such as the CLI's `KIRO_API_KEY`. A withheld value goes into the
launch snapshot with its references expanded against the gateway's own view
(`rewriter_env._placeholder_source_env`), and a miss stays the literal, as on
kiro-cli. One miss is left out instead: a key whose whole value is a reference to
that key itself (`K: ${K}` or `K: ${env:K}`). The launcher lays the snapshot over
the environment the engine started it with, which can hold a per-engine-process
value the gateway never has, so the literal would cover it, while leaving the key
out hands the server the engine's own `K`, if it has one
(`kas_env_launch._resolved_env`, logged at `INFO` once per agent, server and key
set). A renamed or embedded reference keeps its literal, so no fixed text around
it is lost. Pinned by `test/test_kas_env_launch.py`. The same snapshot and header
bridge launch an `mcp.json` server the agent's block shadows for its
`${env:NAME}` (`kas_settings_mcp_env`, above), under the same view and miss rule;
pinned by `test/test_kas_settings_mcp_env.py`.

The two auth pointers the gateway arms for the KAS spawn, which a kiro-cli MCP
child inherits, also go into the launch snapshot of every stdio server the agent
block declares (not a managed, pooled or Connection one), so a server Crew's
launcher starts holds them as a kiro-cli child would
(`kas_env_launch.inherited_auth_env`): `KRB5CCNAME` as
`env.resolve_krb5_ccname` settles it (on Linux, the user's own
`FILE:/tmp/krb5cc_<uid>` in place of the keyring default the sandbox's user
namespace reads as empty), and `SSH_AUTH_SOCK` only when the KAS engine's own
spawn kept it: the launch tail records the verdict its sandbox wrap applied
(`sandbox._forward_ssh_auth_sock`, re-judged by `wrap_argv` on the tier it applies
and handed back through `forward_ssh_auth_sock_out`) as `_ssh_auth_sock_forwarded`,
the runtime hands it to `session_extras`, and the KAS harness ANDs it with the same
verdict re-judged on
the tier the engine was spawned under (`KasHarness.spawn_sandbox_mode`). A later
`agent.sandbox`, floor or consent change can therefore only drop the socket from
the snapshot. It does not take the socket from a server: the engine's own
environment holds it exactly when its spawn kept it, the server inherits that, and
it stays until the engine is started again. Off Windows, a gateway socket path
that is no longer there is left out of the snapshot, so it does not cover the live
socket the engine's spawn found in its place. Both pointers are read from the
gateway's live environment
at each projection and go into the owner-only launch snapshot, never the wire. A
key the server's own `env` sets, or one the wire keeps, wins. When the snapshot
cannot be written, a server with nothing else withheld is sent as projected and
gets only the engine's own copies. Pinned by `test/test_kas_inherited_auth_env.py`; every other
test runs with the relay pinned empty, so a projection does not depend on the
runner's ssh-agent or Kerberos cache.

A server Crew did not author also keeps each literal `env` value that is exactly
`true` or `false` (case-insensitive, trimmed; `kas_env_literals._relayable_literal`), so
a server that takes boolean feature flags from `env` starts with them on KAS as it
does on kiro-cli, which reads the spec off disk. No secret is a boolean, so the
rule needs no guess about which names or shapes carry one. A boolean is still
withheld when its key matches the shared `AGENT_ENV_CREDENTIAL_CLASS` (split at
punctuation and camelCase) or the credential redactor would change it alone or
beside its key. Every other literal, numbers included, is withheld. The INFO line
names the withheld keys whose names are plain words the redactor leaves alone and
counts the rest, never a
value. Crew's own managed servers relay no literal but
`KIROCREW_HOME`. Hoisting does not change this: `hoist_servers_for_session` moves
an entry into `session/new`'s own `mcpServers`, the same frame, as projected.
Pinned by `test/test_kas_agents_mcp_env_relay.py`; the residual (a secret with no
credential shape under an innocent key) is stated in `security.md`'s threat model.

The provider factory selects `agent.member_acp_backend` for member-DM session
keys and the configured default backend otherwise; a stored `kiro` in the member
field has already been read as KAS by the config loader, and one in
`agent.acp_backend` loads as KAS once the gateway confirmed v3. Ordinary backend governance,
selectability, member-capability checks and host sandbox rules remain independent
requirements; memory version adds no direct-MCP refusal.

### Cold-start admission and startup telemetry

The admission coordinator here and the session-start gate and collector below are
defined in `acp/runtime_start.py`; `AcpRuntime` drives them, and `acp/runtime.py`
re-exports every name.

Every `AcpRuntime.spawn()` enters one gateway-wide, event-loop-affine admission
coordinator before subprocess preparation and holds the permit through
`initialize`. It orders spawns by start priority; see § Session-start gate. The cap is
`agent.runtime_spawn_concurrency` (`restart=True`): `"auto"` by default, which
`cold_start_sizing` resolves to half the effective `session_start_concurrency`
width, at least 2 and at most 8, so 8 once that width reaches 16; an integer is
clamped to 1..32. `SessionManager.__init__` publishes it for the process
(`cold_start_sizing.configure_runtime_spawn_width`) from the cached host reading
only, so `auto` is the floor until that reading exists; the gateway's post-bind
sizing task reads the host in a worker thread and then republishes it
(`SessionManager.widen_cold_start_queues`), and again whenever a later re-read
raises the `auto` width (`start_gate_widening`). Every admission lookup grows the loop's
admission to the published width (an int compare, never a shrink), so a spawn that
ran before the manager published does not pin the loop at the floor. `spawn()`
takes no await before admission, so concurrent spawns queue in arrival order. A process that built no manager (an embedder's, a
test's) keeps `_COLD_START_MAX_CONCURRENT` (2). This is
the common backstop for interactive, authoring, background, shared, and unpooled
runtime callers, including callers that bypass `SessionManager` or a worker pool.
The coordinator is keyed by event loop because a waiter's future is created on
the running loop, so embedded/test loops never share one `PrioritySemaphore`; cancellation while queued or starting returns the permit,
and the existing spawn guard still kills a subprocess when initialization is
cancelled or fails. It uses only asyncio/threading primitives and has no POSIX-only
behavior. A spawn-level `OSError` gets exactly one retry after two seconds while
holding its permit: this bridges a Kiro CLI self-update that replaces its executable
in place without exceeding the cold-start cap. The post-exec shim retries its own
`execv` on `ENOENT`/`ETXTBSY` (six tries over two seconds), so the same replacement
window does not surface as an exec failure on the shim path, where the parent's
spawn has already succeeded and only exit 127 would be left to report it.
Authentication, protocol, and configuration errors are not retried.

Structured `acp_cold_start` logs distinguish queue wait and spawn, and include
bounded active/queued counts, outcome, duration, backend class, and coarse process
state. Structured `acp_startup_stage` logs distinguish `scope_admission` (the
wait of `AcpRuntime` or `AcpClient` for systemd to admit the agent's scope, see
[scope admission](#scope-admission)), `initialize`, `session/new`, `session/load`, and `session/set_mode`;
timeout records carry the method and budget plus bounded stderr-line count. They
never include prompts, workflow source, credentials, session ids or request ids.
The `AcpRuntime` records about one process (`scope_admission`, and `initialize`
when it starts under throttle) name its pid, and so does the `AcpClient`
`scope_admission` record. The `scope_admission` record also
names the scope unit. Of the runtime's other lines, only the init line names the
unit, and it logs only after `initialize` succeeds. The spawn line logs before the
wait and names the pid.

The `acp_cold_start stage=spawn` line also carries `steps=`: each step of the
`AcpRuntime` start with its milliseconds, in the order first timed (`source`,
`work_dir`, `plan`, `projection_lock` for the wait while another start projects its
skills, `projection`, `checks`, `capabilities`, `private_state`, `launch`, `resume`,
`track`, `scope_admission`, `initialize`, `post_init`; `kas_repair` when a failed KAS
start repairs its extracted files, `retry_wait` when a start is retried in place, and
`failed_start_cleanup` when a start fails), so a slow start names the step that took
the time. A retried start adds to
the same names. When an `AcpRuntime` session is ready, new or resumed, one
`acp_session_mcp_init` line gives `ready_ms` from the moment the start leaves the
session-start gate to send `session/new` (a resume: from its `session/load` or
`session/resume` request), `servers=` (how many servers finished initializing, up or
failed; a server that only asked for sign-in is not counted), how many declared ones are
still starting, the five slowest, each timed to the frame that first reported it up or
failed (a frame keeps its arrival time, so one held until its session is known is not
timed late), `crew=` (Kiro Crew's own servers the session was sent or declares, by name)
and `not_ready=` (each of those the session report holds as not usable, as
`<name>:<state>` in the report's own state words). The line is written even when no
server reported, so a start that was sent none of Kiro Crew's servers reads `crew=`
empty. A new session a start collector adopts after its `session/new` timed out
writes the line too, timed from the same moment. Neither line names a session or
request id.

`ensure_ready()` emits the `kirocrew.session.startup.duration` histogram (unit `ms`) timing the cold-start work — subprocess spawn + session init. The warm fast-path (an already-spawned, already-initialized session returns early) is intentionally **not** measured, since it does no startup work. The emit lives in a `finally` covering **every** exit path, with `outcome` recorded as `ready`, as `error` (the default, so any unexpected exception propagating through the `finally` is counted as a failure, never a false `ready`), as `cancelled` when an `asyncio.CancelledError` (Stop, a closed chat, a reset during the start) ended a start that had not already failed, as `timeout` when that cancel is the expiry of a caller's `kiro_crew/startup_deadline.py::startup_deadline` (the `asyncio.timeout` a caller puts around a start in place of `asyncio.wait_for`, so the emitter can read `Timeout.expired()`; `connections/mint.py` bounds both its ready waits with it, the mint's and the grant validation's, and `agent_sdk/drivers/acp.py::run_kiro_native_commands` bounds its readiness-and-commands batch), or as the start failure that ended it: `auth_required`, `model_list_refused`, `tool_gate_unroutable`, `scope_admission_timeout`, `sandbox_init_failed`, `delegate_launch_failed`, `windows_spawn_blocked`, `install_removed` or `registration_rate_limited`. A cancel raised while a failure is being handled (its cleanup, its classification, the retry backoff) carries that failure as its `__context__` and keeps the failure's label. The kiro path (`_start_kiro_runtime`) applies the same rule and keeps `error`. The cancel is always re-raised. It also records `spawned` (bool — whether this call actually forked a new process), `channel` (`messaging.link::telemetry_channel_of` of the client's session key, `unknown` for a client built with none) and `backend` (the client's harness id, Kiro CLI's `""` filed as `kiro`), the same two labels the kiro path records, so a cold start here names the surface that paid it and the harness that ran. `get_recorder` is **lazily imported** inside the `finally` to break the `config.loader → acp.types → acp.client → metrics.provider → config.loader` import cycle, and the entire emit is wrapped in `try/except` so a telemetry failure can never break session startup.

### Session-start gate and tracked start ownership (`SessionStartGate`, `StartCollector`)

Cold-start admission bounds runtime spawn + `initialize`. The **session-start
gate** bounds the other expensive start: `session/new` on an already-running
runtime, which blocks while the backend initializes the session's MCP servers.
`AcpRuntime.create_session` acquires the current loop's `SessionStartGate`
(`agent.session_start_concurrency`, default `auto`, FIFO within a start priority,
sized per loop from config; `restart=True`; `auto` resolves in
`kiro_crew/session_start_sizing.py` to `clamp(min(cpus // 4, available_GB // 3), 2, 16)`,
with cpus the affinity count capped by a cgroup v2 `cpu.max` quota and memory from the
`resource_status` probe; the gateway resolves it in a worker thread at boot and logs the
value in force with its inputs, and `kirocrew doctor` prints what `auto` picks for the
host at the time it runs; an explicit integer wins and is fixed for the loop's life.
An `auto` gate widens and never narrows: while memory, not the cores, sets the width,
the boot task re-reads available memory every 60 s (`start_gate_widening`), the cached
reading's memory figure only rises (`refresh_host_capacity`), and each gate lookup
grows the gate to the width that reading gives (`_widen_auto_gate`,
`SessionStartGate.widen_to`), held permits and queued starts kept. What widens is
decided by the settings in force when the gate and the session manager were built
(`SessionStartGate.auto`, `SessionManager._cold_start_agent`), so an edit of one of
the three `restart=True` settings changes no width before the restart; the
subagent startup bound, which tracks the gate width, follows it) BEFORE `session/new` goes on
the wire and releases it as soon as the answer arrives. The gate never narrows: the adaptive
loop is the gatewayd spawn gate plus the execution-cap controller, and two
loops adapting one resource both ways oscillate. It is one gate for every harness
(kiro-cli, KAS, a later Claude host), because every backend's session start
runs through `create_session` (harness-parity: no per-backend branch).

**The shared `_bg` runtime starts under its own gate.** Every `run_bg_oneliner`
(auto-titles, nav labels, folder icons, summaries, STT endpointing) opens a fresh
`session/new` on the one shared `_bg` runtime, which answers them serially.
`get_bg_session` passes `bg_runtime_start=True`, so those starts take a permit
from `bg_runtime_session_start_gate()`: a separate per-loop `SessionStartGate`
of one permit, ordered by start priority like the user gate. Priority alone
cannot keep them off a person's path: a title fires on the first send and reaches
the gate before the sender's own start has finished spawning, so in a burst the
titles take the user permits first and hold each one while they wait inside the
`_bg` process. A `_bg` start also records no adaptive-controller start sample:
it carries no user work, so its latency or timeout must not cut the agent cap for
the chats people wait on. Pinned by `test/test_bg_runtime_session_start_gate.py`.

**Start priority: a start a person is waiting on is served ahead of background
starts.** Three in-process queues bound a start, and all three are one primitive,
`kiro_crew.start_priority.PrioritySemaphore`: `SessionManager._start_sem` (cold
starts, held across the provider's own spawn and `session/new` waits), the
cold-start admission (`agent.runtime_spawn_concurrency` spawns) and this gate
(`agent.session_start_concurrency`, collector headroom unchanged). The MCP gateway
daemon's spawn gate queues a session's MCP server starts by the same order
(`StartOrder`, the one definition `PrioritySemaphore` also orders by), at the
priority `create_session` was given: it travels as `KIROCREW_STUB_START_PRIORITY`
on the session's stub entries and as `start_priority` on each stub's Register
frame ([mcp](../../architecture/mcp.md) § SpawnGate). A resumed session
(`session/load`), a stub launched from an agent file, the direct client's array
and the array a mirror builds for a mirrored host carry none and are background
there: a mirror admits one of Kiro Crew's own stubs only when its `env` is exactly
the session token (`is_session_bound_crew_stub`), so a second pair would withhold
that server, and the pairs are not added there. The rule is
owned by the `kiro_crew.start_priority` module docstring; this section lists who
applies it.

- **Everything is BACKGROUND unless its caller claims FOREGROUND.** Nothing is
  derived from a session key: automation runs on interactive keys too (an
  auto-nudge or monitor wake, a cron or sub-agent completion injection, an
  agent's `session_send` into a slot), so a key says where a turn lands, not who
  waits for it. `get_or_create`, `open_task_session`, `get_bg_session`,
  `get_subagent_runtime`, `AcpRuntime.spawn` and `create_session` all default to
  BACKGROUND; the session layer hands the resolved priority to the provider it
  starts (`LLMProvider.start_priority`), which passes it to both of its runtime
  queues, and a task run that falls back to the companion runtime hands it to
  that runtime's `spawn`.
- **The claimers.** The dashboard runner, for a turn a person sent
  (`_turn_start_priority`: user-origin provenance and `_crew_log_actor ==
  "user"`, not a restored queue entry — a typed turn, a Resume/Continue press,
  the runner's requeue of a person's failed turn, a typed follow-up in a cron
  tab). **A bulk Resume does not claim it.** `POST /api/chat/slots/resume-all`
  answers 202 at once and runs every candidate's Continue in the background, so
  no person waits on any one of the starts it leads to; a FOREGROUND claim per
  start would put each of them in the person-only reserve ahead of the owner's
  next typed message. Each queue entry it inserts keeps the owner's provenance
  and carries `START_BACKGROUND_META_KEY` (`dashboard/chat_delivery.py`); the
  drain passes `_turn_start_background` only when every entry it consumes
  carries it, so a typed message drained in the same batch keeps FOREGROUND, and
  `_turn_start_priority` then answers BACKGROUND. The eager respawn that turn arms takes its priority, and so does the
  poisoned-conversation canary inside it. An eager spawn from the dashboard
  owner's own slot create, agent switch, project switch, tab-menu Reload or summon of
  the desktop agent panel; the
  focus resume prefetch, every other reload (the `session_reload` verb, a Bot's
  spec or harness change, the image repair) and any app-token request stay
  BACKGROUND. (What a start does for a person once it runs is a separate
  question with its own predicate, `mcp_start_wait.person_waits`: the focus
  resume prefetch is a start a person is about to wait on without being a
  FOREGROUND claim in any queue here.) Every messaging
  channel, for a message a person sent: each transport's `receive` sets
  `person_origin` on the inbound it dispatches, a message the gateway built
  itself (a nudge or monitor wake, built by `build_inbound`) does not, and the
  dispatchers pass `person_priority(inbound.person_origin)`; a dispatcher that
  REBUILDS an inbound for a person (a button press, a slash command) carries the
  flag over, and a drained replay takes the flag its queued entries recorded at
  enqueue time (messaging.md § `InboundMessage`), because a gateway wake can be
  queued too. Slack's event and interaction
  paths pass FOREGROUND unless a trusted bot posted. The CLI chat. **Every
  dashboard claimer reads WHO ASKED**
  (`dashboard/request_priority.owner_start_priority`, which reads
  `is_owner_dashboard_request`): the composer optimizer, Side Chat, Bot
  reply threads, Task Runner Refine and Plan, workflow authoring, Issue Radar's
  AI routes (`_run_oneshot_model`), an app's one-shot made for a request
  (`ctx.turns.run_oneshot(on_behalf_of=)`, app-kit-platform.md § 32a), and the
  eager spawn a slot action arms. An
  app token on its own slot is BACKGROUND there, because the person-only
  reserve is the one resource an app must not take from a person. STT
  endpointing, and the poisoned-conversation canary inside a person's turn,
  claim it through `run_bg_oneliner` -> `get_bg_session`, which passes it to its
  own `session/new` on the shared `_bg` runtime, to that runtime's (re)spawn
  admission when this call is the one that respawns it, and to the
  provider-backed entry's cold start on a backend with no shared runtime. A
  respawn runs under `_bg_runtime_lock` at the priority of the caller holding
  the lock (see the residuals below). The persistent `_bg` session's cold start
  (`_ensure_background`) is single-flight per priority: a BACKGROUND caller
  waits for any start in flight, a FOREGROUND caller only for a FOREGROUND one,
  so a person never queues behind a background start.
  Meeting translation is a per-line stream nobody waits on, so it claims nothing
  and takes the BACKGROUND default; so does STT polish, which the browser does
  not wait for.
- **Ordering.** FIFO within a priority, FOREGROUND first; a BACKGROUND waiter is
  passed by at most `_FOREGROUND_BYPASS_LIMIT` later FOREGROUND grants before it
  is served. Strict priority plus a named bypass, not weighted round-robin,
  because a person waiting must win outright whenever the bypass allows.
- **The outer reserve.** Ordering alone cannot help a person when every
  `_start_sem` permit belongs to a background start stuck behind a fan-out at an
  inner queue, so `_start_sem` carries `FOREGROUND_COLD_START_RESERVE` permits on
  top of the `agent.cold_start_concurrency` background width that only a FOREGROUND start may hold
  (`session_allocation.new_cold_start_semaphore`, which owns the rationale).
  Background keeps its full width; the first concurrent person start always gets
  an outer permit at once and then goes ahead at the inner queues; further
  concurrent person starts are served ahead of background ones as permits free.
  The inner queues keep no reserve: at their width it would halve background and
  collide with `_COLLECTOR_PERMIT_HEADROOM`.
- **The identity-sweep barrier** takes every `_start_sem` permit through
  `PrioritySemaphore.drain()`, which outranks both priorities while it waits and
  ignores the reserve, and hands back what it holds even when cancelled.
- **The guarantee, precisely.** At each in-process queue a person's start waits
  only for the permits held there and for at most `_FOREGROUND_BYPASS_LIMIT`
  background grants per queued background start. One exception: while the
  identity sweep runs (after an account change, after an incomplete sweep, or
  on every turn while the identity store cannot be fingerprinted), the person's
  turn waits at the drain for every holder, background ones included. A fourth
  queue is not covered yet: with `mcp_gateway.stub_servers` configured, a stub's
  `ensure_backend` waits in gatewayd's daemon-wide FIFO `SpawnGate`.
  A warm-pool refill (`session.pool_size > 0`) waits for its BACKGROUND permit
  with `_pool_fill_lock` released, so that lock's other waiters are not
  held behind foreground load. A refill whose pool was turned off or whose
  factory changed during that wait starts nothing. Known residual: `get_bg_session`
  (re)spawns the shared `_bg` runtime while holding `_bg_runtime_lock`, at the
  lock holder's priority: a FOREGROUND caller that arrives while a BACKGROUND
  caller's respawn is queued at the spawn admission waits on the lock for that
  whole background spawn, and its priority reaches only its own `session/new`.
  This needs the `_bg` runtime to be respawning (it died, or was recycled for
  age or RSS) at the moment a person's call arrives. A person's claim that
  finds a key's in-flight BACKGROUND resume prefetch (session.md,
  `get_or_create`) joins it only once the prefetch holds its `_start_sem`
  permit and is past its spawn door: a second process could then only be
  refused the saved session's lock and fall back to a fresh session plus
  history replay. A prefetch still queued for that permit has no process and
  no lock, so the claim cold-starts at FOREGROUND (on the reserve when
  background starts hold every other permit) and the prefetch stands down at
  its door. A smaller residual of the same shape: a joined claim waits at the
  prefetch's BACKGROUND place in the gateway-wide spawn admission, which is
  held only across spawn and `initialize`. That wait is bounded by
  `agent.session_start_timeout_secs`: once it passes, the claim cancels the
  prefetch and cold-starts at FOREGROUND (session.md, `get_or_create`).
- **Clocks and telemetry.** A subagent's startup clock PAUSES while it is queued:
  the dedicated path at all three queues, the shared path at this gate and, when
  it needs a companion runtime, at that runtime's per-parent lock
  (`START_QUEUE_COMPANION`) and its spawn's admission, never across the spawn's
  own work. The
  callbacks receive the queue's name, and each wait accumulates into
  `_start_queue_wait_ms` -- measured on the WATCHDOG's own clock, between the
  mark and the grant, not on the queue's monotonic reading, which stops while a
  laptop is suspended and would charge that sleep as start time. The watchdog
  measures `_exec_started` minus that total, and a re-stamped `_exec_started` (a
  recovery respawn, a late adoption) clears it: the new attempt did not pay the
  old one's waits. Because one clock spans the spawn handshake,
  `session/new` and the collector wait, `_startup_deadline` includes the
  `initialize` budget as well, once per handshake round of a retried start
  (subagent.md § startup deadline). A paused total
  past `_START_QUEUE_MAX_SECS` ends the run as "Never started: start queues
  saturated". Connection warm-up's 90 s `wait_for(spawn())` includes queue time;
  a timed-out warm-up degrades to a cold first use, so it is left as is.
  `run_bg_oneliner`'s `timeout` bounds the DRIVE only: cancelling its
  acquisition would kill the shared `_bg` (re)spawn that every later caller
  reuses, and leak a backend session whose `session/new` had already gone out.
  `acp_cold_start stage=queue_wait`, the collector line and
  `session_cold_start stage=queue_wait` (logged only above
  `START_QUEUE_LOG_MIN_MS`) carry the priority and `PrioritySemaphore.describe()`
  (per-class depth and bypass count).

Pinned by `test/test_start_priority.py` and
`test_session_start_gate.py::test_a_chat_start_acquires_the_gate_ahead_of_queued_child_starts`.

`on_gate_queued(queue)` fires before the wait and
`on_gate_acquired(queue_wait_ms, queue)` at gate EXIT, both naming which queue
fired them, so a caller can PAUSE its own clock for exactly the span spent
queued: queue time never counts against the session-start budget
(`agent.session_start_timeout_secs`, 90s floor) or the subagent startup
watchdog, which accumulates the pauses rather than restarting its clock (see
§ Start priority, and subagent.md § startup deadline). Structured
`acp_startup_stage ... outcome=collecting` logs carry the gate's active/queued
counts and its per-class depth.

**Timeout never abandons the request.** On `session/new` timeout
`_send_and_await` does NOT pop the request: its wait is shielded, so the
future stays registered under the same id, and it is marked adopted
(`_pending_requests.adopt(req_id)`; the
map is a `_PendingRequests` dict that records adopted ids and drops them on
`pop`/`clear`). For any method, an answer the reader already delivered when
the wait times out is returned, not a timeout. `create_session` hands that future and the gate permit to a
detached `StartCollector` and raises `AcpSessionStartTimeout(collector=...)` (a
subclass of `AcpRequestTimeout`; `collector` is None when the request never
reached the wire, in which case the permit is released on the spot). The
collector waits up to `agent.start_collect_timeout_secs` (300s) and settles
exactly one way:

| Late event | Outcome | Effect |
|---|---|---|
| answer + `late_adopter` returned True | `adopted` | the session is finished through the same tail as a direct start (`_finish_create_session`: queue, handle, mode activation, drain) and handed to the adopter, seeded with the init frames staged under its own session id |
| answer, no adopter or adopter declined/raised | `torn_down` | `_teardown_late_session` → per-session `terminate_session`; the shared runtime is never killed. One terminate per session: the id is unclaimed while the adopter runs, so an adopter that raised after one of the tail's own refusal arms already closed the session (the id is no longer unclaimed and has no queue) is not closed again |
| runtime died | `runtime_dead` | nothing to tear down |
| cleanup deadline | `abandoned` | request id dropped from `_pending_requests` |

The last two rows are ORDER-INDEPENDENT, and that is a requirement rather than an
observation. `_mark_dead` resolves the collector's future with `AcpRuntimeDead`, so
"runtime died" is reached only when that resolution wins the race against the
collector's own timeout — and on a slow host it loses, which would report the one
outcome an operator can act on ("the process is gone") as the one they cannot ("it
never answered"). The timeout arm therefore reads the runtime's `_dead` flag, which
is not a clock, and settles `runtime_dead` when the runtime is already gone whatever
fired first. Measured: this read as `abandoned` on a Windows shard while every Linux
run said `runtime_dead`. Both orders are pinned —
`test_session_start_gate.py::test_runtime_death_settles_collector_without_teardown`
has the death win, `::test_a_death_the_collector_timeout_beat_is_still_runtime_dead`
has the timeout win with the future deliberately left unresolved, so the flag is the
only route to the right answer.

**Init-frame staging follows the ownership.** While a collector owns a start, the
reader keeps staging that start's MCP-init frames — on the collector
(`stage_init_frame`), and `_collect_late_start` seeds it with whatever the
timed-out attempt had already staged. An adoption claims the frames naming its own
session id (`take_init_frames`) and seeds the handle's queue with them, so a
late-adopted session arms `drain_init()`'s idle shortcut instead of paying the
no-report ceiling and its `mcp_session_report()` is populated. Those frames are
registration EVIDENCE: a session missing them was never proof that its servers
were absent (see `mcp_session_report`), so what the earlier drop cost was the
report and the ceiling, not the tools. Every other outcome drops the frames in the
same `finally` that releases the permit. `_mcp_init_progress` reads the in-flight
buffer un-keyed, **by server name**, and while another init is open a
collector-owned attempt's late frames are staged there too, so that text counts
each live collector as a session init in flight: it says the reports are
runtime-wide and withholds the "not in those servers" verdict.
Both holders are bounded (`_INIT_NOTIFICATION_BUFFER_LIMIT`) and claim by the
session id inside the frame, so no frame can reach two sessions.

**Session-open mount check.** A harness in `ACP_BACKENDS_SESSION_MCP_ARRAY` can drop
an array element it cannot start and still create the session (goose 1.64.0,
`goose/mcp-stdio-dropped-live.jsonl`). After `session/new` or `session/load` on
such a harness, both composers (`AcpClient._start_mount_check` and
`AcpRuntime._start_mount_check`) start `acp/mcp_mount_check.py` as a background
task. It asks gatewayd's `session-mounts` frame, for up to `MOUNT_WINDOW_SECS`
(30 s), which of the session's broker stubs registered under its stub token. A stub
still absent when the window closes gets a WARNING line, an SEL event
(`mcp_session_mount_missing`: backend, session id, server names; never the token,
an env value or a command line) and a FAILED row on the report with
`NOT_MOUNTED_REASON`, announced once through the report's `on_change`, so a chat
following the session shows it without waiting for the next turn. Nothing is recorded before the window closes, so a stub not
seen yet reads as not reported, never as missing. A broker that cannot prove
absence records nothing and logs at INFO: no socket, an older daemon, a ledger
that began after this session opened or evicted this session's entry since, or more stubs than
`MOUNT_SERVERS_CAP`. A session closed inside the window gets nothing. Only broker
stubs are checked: an element the harness execs directly never reaches the
broker. `test_acp_mcp_mount_check.py` pins it.

**Which elements of an array are shared.** A caller that composes an array of its
own beside the client's, such as an edition's override of
`_claude_session_mcp_servers`, has to tell the elements that attach the session to a
shared backend from the rest. `acp/session_shared_stubs.py` answers from what the
client did, never from how an element looks: a reader that judges a shape accepts or
refuses one spelling more than the gateway's writers produce. When
`_resolve_session_mcp_servers` takes the session's broker stubs to build the array
with, `record_placed_stubs` keeps them, and none in a session marked per chat. It
sorts nothing, so a session that never asks pays nothing.
`session_shared_stubs(client)` then lists the elements of the client's cached array
that still launch one of those stubs, by `name`, `command` and `args`, and whose
stub's own parser (`stub.read_stub_flags`) reads `--poolable` and no `--refuse`. A
stub with a backend of its own, a refusing stub, a translated spec entry, a member
mount and any element the client did not place are not listed. The read never
resolves the array, so it is empty before the client has built one and for an array
a shared runtime composed. It is also empty on a backend with no mirror (kiro-cli,
pi), whose broker stubs are appended beside the cached array
(`_pooled_mcp_servers`) and are not elements of it. It says what the session is
handed, not what a started stub ends up doing. `test_shared_stub_read.py` pins it.

**What a broker stub lists.** A broker stub the session is sent outranks the agent
spec's entry of the same name, so the stub is what holds that server to the spec's
`tools`: `@server/tool` mounts one tool, `@server`, `@server/*` and `*` the whole
server, as for a server the spec declares itself. When `tools` names a server
only by single tools (`mcp_refs.per_tool_grants`, read under the stub's own name),
the rewriter writes those names on the stub (`--granted-tools`), and the stub
narrows every `tools/list` answer it forwards to them
(`StubSession.granted_tools_list_line`), the refresh kiro-cli asks for after
`notifications/tools/list_changed` included. A whole-server grant writes no flag
and the answer passes through byte for byte, unless the stub is told to remove
tool annotations (a codex session's stub, "A mounted server's tools ask on
codex"). Crew's own servers
(`KIROCREW_BIN_MCP_SERVERS`) get no flag: they read per-tool refs themselves,
under the managed tool policy. The flag is stub-local, never sent to the daemon,
so one shared backend serves every grant, and gatewayd still reads the backend's
whole list. A stub that cannot read the flag lists every tool, as before the flag,
and logs a warning naming the server. A stub that runs the server itself (every
stub of a per-chat session, and the fallback when the gateway cannot serve it)
keeps it as a child behind the same check (`stub_fallback._fallback_filtered_child`)
in place of the exec, which would hand the session the server's whole list; with
no flag, and not told to remove annotations, it still execs. A mirrored host and pi mount a server `tools` names
whole, so they are handed their stubs without the flag
(`session_servers.whole_server_stubs`, at both mirror arms and pi's MCP handoff) and
list what a declared server lists there. KAS is handed them without it too
(`runtime_session_setup._pooled_session_servers_and_ref_spec`): every agent of a KAS
chat reaches the session's one stub, and KAS narrows each agent to its own `tools`
itself. `test_mcp_gateway_stub_tools_grant.py` and
`test_mcp_gateway_stub_tools_grant_harnesses.py` pin it.

**What the progress suffix counts, and says it counts.** The roster
`_mcp_init_progress` (and the dedicated client's `_mcp_timeout_progress`) reports
against is the `mcpServers` array the session put ON THE WIRE — on kiro-cli the
broker stubs Kiro Crew injects (`pooled_session_servers`), never the agent spec's
own servers, which the backend starts itself and which are not in the roster; and
nothing after MCP init inside the backend's session start is observable from the
runtime at all. A suffix of the bare shape `4/4 MCP server(s) reported` was
therefore read as "all MCP is up, so MCP is the problem", and a field report of a
90 s `session/new` was triaged as an MCP failure on the strength of that suffix
alone. The count is labelled `N/M session-injected MCP server(s) reported`
(the fraction itself is the bare count, so a grep on it works), a partial roster still lists `no report from …`, and a COMPLETE roster is
followed by `types.MCP_ROSTER_COMPLETE_NOTE` — "the stall is later in session
startup, not in those servers" (the fraction already says every server reported,
so the note carries only the conclusion; what the count does not cover is
documented here, not in the error line). The note is withheld when a roster
member reported an init FAILURE: that member counts as reported, so it is not
chased as silent, but it is named under `failed:` and the stall may be in it.
It is withheld too while another start is in flight on the runtime (another open
init scope, which opens when that start queues at the admission gate or when
`probe_advertised_models` sends its ungated `session/new`, or a
timed-out start's live `StartCollector`): the text then says `N session inits in
flight, so these reports are runtime-wide`, and reports it cannot attribute do not
clear the servers.
One string for both start paths so the two messages cannot drift. With NO roster (an empty `mcpServers` array) the reports can only
belong to the agent spec's own servers or a concurrent start, so that branch
says `N MCP server report(s), roster unknown` and does not claim them as
session-injected. Each server is named in the bucket of its LAST frame, as the
session's own report folds them, so a server that failed or asked for sign-in and
then came up reads ready; frames of different sessions in the buffer (a frame
with no session id counts as a source of its own) are folded apart and the worst
state wins, so another start's ready frame never hides a
failure; an out-of-roster server is still named under `failed:`
or `awaiting authorization:`, where naming it is the point. Pinned by
`test_session_start_timeout_diagnostics.py::test_a_complete_roster_says_the_stall_is_not_in_those_servers`.

**A start that queued behind another one says so.** kiro-cli (2.26 and earlier)
answers `session/new`, `session/load` and `session/set_mode` one at a time per
process. Its ACP handlers await the whole start, or the mode switch's MCP init,
inside the connection's dispatch loop, and that loop reads nothing else
meanwhile. A start sent while one of those is unanswered therefore spends its own
budget waiting for it. The commonest case is a retry sent behind the start that
just timed out, which its collector still owns.

On a backend in `ACP_BACKENDS_SERIAL_SESSION_STARTS` (kiro-cli, the one measured;
harness-parity H6), `_send_and_await` records the method and send time of every
awaited request in `_ONE_AT_A_TIME_METHODS` (`_one_at_a_time_sent`). Any other
backend records nothing and its timeouts read as before. An id counts only while
`_pending_requests` still holds it, so an answered or abandoned request drops out
at the next send and the map cannot outgrow the pending set.

When a session start times out, it carries only the requests ahead of it that
were STILL unanswered at its deadline (`queued_behind`). On a serializing backend,
this start had not begun while such a request was outstanding. A request answered
before the deadline may have cost a few seconds or nothing, so it is not blamed
for the budget. The same rule covers a request answered while this start was
still waiting for the stdin write lock. `_session_start_stalled` then puts `queued behind N earlier
request(s) this agent process had not answered by the deadline (…; oldest sent
Xs earlier), and it answers those one at a time` ahead of the MCP progress. The
roster-complete note is withheld in that case, because the budget went to those
requests, which is not "later in session startup". Pinned by
`test_session_start_queued_behind.py`.

**One permit is reserved for a start that has not gone out.** A collector holding
its permit is the intended back-pressure — the backend really is still working on
that request — but at `session_start_concurrency = 2` two collectors hold the
WHOLE gate for up to 300 s, and every `session/new` gateway-wide then queues
behind requests whose callers already gave up. The failures those queued starts
produce time out too and create more collectors, so the gate self-locks.
Measured on an operator host: one member slot spent 15 consecutive auto-nudge
cycles on `session/new timed out after 90s (0/10 MCP server(s) reported)` while
no new agent process was ever spawned — every attempt was in this queue.

So the hand-off is now conditional. `StartPermit.hold_for_collector()` claims one
of at most `limit - _COLLECTOR_PERMIT_HEADROOM` (1) collector holds
(`SessionStartGate.collector_holds`, ceiling `collector_hold_ceiling`); denied,
`_collect_late_start` releases the permit itself, logs
`outcome=gate_permit_returned` with the counts, and gives the collector `None`.
A collector without a permit is unchanged in every other respect: it still owns
the request id and still adopts or tears down the late session. At `limit == 1`
the ceiling is 0, which is the only reading of "always keep one free" a
single-permit gate admits. A refusal is logged with both counts rather than tallied: the log line is what an operator reads when a start queues, and a counter no runtime reader consults is dead weight.

Every path releases the permit exactly once (`StartPermit.release()` is
idempotent; `SessionStartGate.releases` counts real releases, and a release
returns the collector hold so the ceiling recovers) and unregisters
the collector (`AcpRuntime.start_collectors()` lists live ones). A caller
never re-issues `session/new` for the same attempt while a collector owns it,
and never starts a dedicated process in its place: congestion is answered by
waiting for the collector's verdict (subagent.md § Session sharing).

Pinned by `test/test_session_start_gate.py`: gate before `session/new` with
limit 2 across three starts; queue wait reported at exit; adopt / teardown /
decline / abandon / runtime-dead on both kiro and KAS harnesses; permit
released exactly once on every path; no collector for a pre-wire timeout; an
adopted session receives the init frames staged both before and during the
collector window and none of them is counted as a dropped frame; a settled
collector (torn down, abandoned or runtime-dead) keeps none and the next start's
timeout names its own silent servers; two live collectors never claim each
other's frames; `subagent_manager/turn_session.py` (`acquire_session`) never calls `get_or_create` on
congestion and continues on a session `subagent_manager/run_start.py` adopted late.

**Adaptive-controller sample.** Every `session/new` outcome except a `bg_runtime_start` one (which records none) is one `AdaptiveController.record_start(duration_ms, ok, attributable_timeout, key="acp:session/new")` when a controller is registered (`adaptive.controller.current()`; a no-op otherwise): duration is measured from gate EXIT (the queue wait is admission's cost), `ok=True` on an answer, `ok=False, attributable_timeout=True` on `AcpRequestTimeout` (the congestion signal the controller's decrease keys on), `ok=False` on any other failure. `test_runloop_integration.py` pins the three shapes.

### Tool audit for non-chat clients (`AcpClient(audit_source=…)`)

The `audit_source` constructor param of `AcpClient` (default `None`) tags a client that runs tools **outside** the chat_runner / SubagentManager audit loop: the knowledge `llm_pool` worker-pool client, whose tool calls would otherwise never reach the security audit log. When set, `_maybe_audit_tool_call()` emits a per-tool-call SEL `tool_invocation` record; when `None` (chat / subagent clients) it is a no-op so those paths never double-log. The `sel().log_tool_invocation` call is offloaded onto `subprocess_executor()` (so SEL-backend I/O can never block the event loop) and bounded by `asyncio.wait_for(..., _SEL_AUDIT_TIMEOUT_SECONDS=5.0)`; a timeout or any SEL failure is swallowed (logged at `WARNING`) so tool dispatch always proceeds.

## Image Support

`_send_prompt()` auto-detects image file paths in messages (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.bmp`) via regex. When a valid image path is found:

1. Reads the file (paths over `MAX_IMAGE_BYTES` = 10 MB stay as text, not inlined)
2. Identifies the raster type from its leading bytes; unsupported or truncated content stays as a path
3. Downscales so the longest edge is <= `MAX_IMAGE_EDGE_PX` (2000 px), preserving aspect ratio and re-encoding according to the decoded format (an oversized GIF becomes a PNG still frame)
4. Shrinks further while the base64 payload still exceeds `MAX_IMAGE_B64_BYTES` (5 MiB), stopping at `MIN_IMAGE_EDGE_PX` (256 px)
5. Base64-encodes the (possibly downscaled) bytes
6. Appends an image content block with the content-derived `mimeType`
7. Replaces the path in the text with `[image: filename.png]`; when the file sits directly in the data home's `uploads/` (a picture the person pasted), the marker keeps its absolute path after it (`[image: filename.png] /abs/uploads/<id>_filename.png`), so a conductor can hand the picture on to a worker by path. A picture anywhere else keeps the path as the person wrote it after the marker (`[image: filename.png] /written/path/filename.png`), so the agent's file tools can still open the original. Both paths go through `validate_file_path` first, so a UNC host is never probed; a picture whose path the screen refuses keeps the bare marker
8. Sends both text and image blocks in the `prompt` array

**The model must accept images too.** The harness's `promptCapabilities.image`
handshake answer is necessary but not sufficient: `build_prompt_blocks` also
reads `model_registry.supports_image(model)` for the model the session actually
runs. A declared false sends no image block and leaves the path followed by
`IMAGE_MODEL_UNSUPPORTED_NOTE`; an unknown model keeps the harness answer. The
Ergo row declares `supports_image: false` because its model card lists text as
the only input modality, so a harness that can carry images cannot hand one to
Ergo and have the provider reject the turn.

**Only the user's own segment is upgraded** (`kiro_crew.prompt_segments`). A prompt is a `SegmentedPrompt`: a `str` whose value is the concatenation of `(source, text)` segments, where `user` is the turn's own text and `injected` is everything the assembly added (memory, lessons, a member's rules and notes, steering, replayed history, a ledger snapshot, a cron job's previous result, the blocks re-sent after a compaction). `build_prompt_blocks` builds extra blocks (an image today; a file, PDF or `resource_link` later goes through the same gate) only from text inside a `user` segment, and sends every `injected` segment as written: no path or rule in it is rewritten. The one edit made in every segment is the backslash before a typed `[image` marker, because an unescaped one reads to the model as a picture attached to this request. A plain `str` is one `user` segment, so a caller that has not moved to segments behaves as before. `ContextBuilder.build_message` returns the segmented prompt, with the measured user span as the `user` segment (or the whole turn part when the caller gave no range), so every channel that sends its result unchanged is covered; when nothing attributable was typed (an `@prompt` body or a quick-prompt expansion), the `user` segment runs from where the typed text stood to the end of the turn, so a prefixed envelope stays injected. The dashboard runner keeps `build_message`'s segments on the turn and re-applies them under its own prefixes, never sending a plain string once segments exist: if the sent tail no longer matches, the whole prompt is marked injected and nothing is upgraded. The subagent run keeps the builder's segments under its hook prefix with `prepend_injected`, marking only the added prefix injected (an empty prefix leaves the prompt object unchanged); initial sends and zero-activity resends reuse that segmented prompt. And the provider's essential-envelope dedup rewrites through `replace_in_injected`, which keeps the segments. A path written as literal text inside a `user` segment -- fenced or inline code, a 4-space-indented line, escaped `\![x](...)` markup -- attaches nothing (`image_refs.mask_literal_spans`, the view the replay scrubber reads too). A 4-space-indented line right after a list item's line, with no blank line, thematic break, fence, heading or quote between, is that item's content (a nested bullet or a continuation), not code, so its picture attaches as on a top-level bullet; the channel upload reader uses the same rule (`messaging.literal_markers.list_content_lines`). Each `user` segment is judged on its own: injected text that ends inside a fence it never closes (a cancelled turn's partial answer, a Slack thread root) cannot pair with the user's next fence line and turn the picture between them into code. A prompt the runtime writes itself is one `injected` segment, because it quotes model-written or hook-written text such as a stalled call's title: the timed-out continuation (`timed_out_call.build_timed_out_continuation`, which `stream_and_collect` and `continue_timed_out_calls` send unchanged), every prompt a sub-agent run sends after its assembled task (a stall nudge, a refused-turn resume, a Stop hook's reason, a continue), and a dashboard recovery turn whose queue entry holds runner-written text (`_turn_build_prompt`). A picture such a prompt names reaches the model as its path; a recovery that replays the person's own message is still theirs and attaches as before.

**A heartbeat prompt or workflow follow-up in a dashboard chat is injected throughout.** These are turns the gateway starts with its own words: a heartbeat prompt delivered with `deliver:prompt:dashboard:<slot>`, the follow-up after a chat-launched workflow finishes, and a regenerate of either. Each runs with `_text_injected`, and the runner sends its whole prompt as one `injected` segment (`chat_runner._segment_user_span`), so a picture its text names reaches the model as its path. Started at once, the turn takes the mark from its producer; queued, from the entry's `TEXT_INJECTED_META_KEY`, which the durable queue keeps across a restart (where the entry loses its kind), a recovery requeue of the turn carries, and an edit that changes the text drops, since the edited words are the person's. The drain keeps the mark on the row it writes, so a regenerate of a prompt a restart handed back, which drains as a user row, is injected too; a send cannot set the mark itself (`RESERVED_ROW_META_KEYS`). When Resume would send a marked turn's text again after a `memory_unavailable` end (`turn_failures._unsent_resend`), the record keeps the mark, so the resend goes out as injected context too. Such a turn sends no picture of its own, so a path in its text does not stop the recovery that restarts a session whose retained image the backend can no longer process, unless the harness ran the text as a command, which goes out the way that harness chooses.

**Launch text written by software is injected throughout.** A `POST /api/chat` send whose body carries `launch_origin: "software"` (text a launch sends that the person did not type) runs with `_text_injected` the same way: started at once, queued, held, steered (its row keeps the mark, and so does the entry a steer gets when the turn ends before taking it or the person takes it back with Queue instead), and on a regenerate through the mark its row keeps. A queued launch never shares a merged turn with the person's queued words, and any other value is refused with 400 `invalid_launch_origin` before anything is written. When a launch turn ends `memory_unavailable` before its prompt is sent, the record Resume resends from (`turn_failures._unsent_resend`) carries the mark, so the resend goes out as injected context. It hands the MCP sign-in trigger nothing, clears no shared user's session mark, and as a steer rejects no open approval card. `test_typed_words_readers.py` lists every reader of the signals that say a turn's text is the person's typed words, each either gated on the mark or with the reason it needs no gate.

**A package's `@prompt` body goes out as injected context** (`chat_turn/prompt_assembly._resolve_prompt_mention`), so a picture it names reaches the model as its path: only the words typed beside the mention stay the `user` segment, so a picture they name attaches, on the first send, on the retry that replays the turn (its queue entry names them in `MENTION_TYPED_WORDS_META_KEY`), when Resume sends that retry again after a `memory_unavailable` end (`turn_failures._unsent_resend` records the key with the text) and through `/prompts get`. A project's own `.kiro/prompts` and the owner's own saved prompts are unchanged: their body is the person's words, so a picture it names attaches like a path they type.

**One prompt's own rules** (`build_prompt_blocks`). The marker lands only where the path grammar matched: a URL's own path or a longer path that merely contains the same characters is left alone (one pass over the grammar's match spans, never a whole-text replace), while a local path quoted as a URL query value (`?src=/tmp/a.png`) is a path to the grammar and is rewritten like any other; and the shared path grammar refuses a name that merely begins with a picture's path (`/var/a.png.backup`, `/var/a.png~`, `/var/a.png/other`), so neither this builder nor the replay scrubber treats it as a picture -- nothing is read, rewritten or scrubbed for it; a period followed by a capital letter is sentence punctuation (`/var/a.png.Then`), so the path ends there and the picture is attached. A second distinct file with the same basename in one message gets `[image: filename.png (2)]`, and so on, so every block's marker is unique within the prompt. The same bytes under two names are one block, marked at both places with the first name: the digest of the file's bytes is compared before any cap is consulted, so a duplicate of an attached picture past the cap maps to that picture's block instead of being dropped. A `[image: ...]` or `[image not attached: ...]` token the user typed, in any case, is escaped with a backslash, so only a marker this builder wrote reads as an attachment; the replay scrubber's own `[image not carried into this context]` is left as it is. A kept-out picture written as a markdown image (`![alt](path)`, `![alt](<path>)` or `![alt](path "title")`) gets its note after the closing parenthesis, so the link stays intact. A markdown image whose destination is written in angle form with no blank at either end (`![alt](<path>)`, as every writer emits it) is read whole and percent-decoded once, as `messaging.outbound_files.iter_image_destinations` reads it for the replay scrubber, so a picture under `C#/`, `q?x/` or `a%b/` (written `a%25b`) attaches and is scrubbed from history the same way; a path-grammar match inside such a wrap is part of its name, never a reference of its own. A plain link (`[text](<path>)`) is not read whole, since the scrubber reads no plain link. A bare path holding `#`, `?` or `%` is still cut there by the grammar and attaches nothing. A typed marker is escaped even when the agent takes no images, since the text still reaches the model. One prompt inlines at most `MAX_PROMPT_IMAGE_BLOCKS` (20) images and `MAX_PROMPT_IMAGE_B64_BYTES` (12 MiB) of base64; a picture past either cap stays a path in the text, followed by `[image not attached: prompt image limit]`, exactly as one over the per-image cap (or one that cannot be rendered within the size caps) is followed by `[image not attached: image size limit]`, so neither the user nor the model takes a dropped picture as seen (the notes speak about images, so only bytes that sniff as a raster earn one -- a text file named like a picture stays plain text, and so does an oversize picture reached through a hardlink, which the bounded sniff refuses to read); each is logged, the pictures past the block cap tallied into one line, and a picture past the block cap is read only to tell a duplicate from a new one, never decoded. The byte cap is half of the images' share (three quarters) of the smallest backend request-body ceiling measured so far -- 32 MiB, bracketed by a replayed request of 30.4 MB of base64 that was accepted and one of 33.8 MB that was refused as improperly formed; the count is where the backend's many-image dimension rule begins, and each replayed image costs about 1,600 tokens on every later turn. Both caps bound one prompt alone; what the conversation's replayed history carries in total is not measured here.

**Across one session's prompts** (`SentImageLedger`). The backend keeps every image block a session was sent and replays it on every later turn, so the same picture inlined twice is carried twice from then on. Text that names one picture on every cycle -- the work-ledger snapshot a nudge prepends, a nudge body, an envelope, a quoted reply -- would otherwise add one full-size block per turn until the replayed images pass the request ceiling and every turn of the session is refused. Each `AcpSessionHandle`, and each `AcpClient` for its current session, owns one ledger, but only on a harness in `ACP_BACKENDS_SENT_IMAGE_RECORD` (kiro, kas, codex, claude): the ones whose compaction, started by Crew or by the harness itself, sends a frame this client reads. A harness outside it (opencode, goose and pi, which compact on their own with no frame this client reads, and copilot, strands and deepseek, with no capture of one) keeps no ledger and inlines a named picture on every turn, so the model is never told it holds a picture a silent compaction dropped. The ledger is the sha256 of the file bytes of every picture its conversation holds. `build_prompt_blocks(..., sent_images=staging)` leaves a picture whose bytes the ledger holds as its path followed by `[image not attached: already sent earlier in this conversation]` (after the closing parenthesis of a markdown destination, as for the other notes; a typed copy of the note is escaped like any typed marker), and stages the digests it inlined on that prompt's staging. A staging is committed only when the backend answers that prompt: the handle commits on the `EVENT_COMPLETE` that carries the backend's own stop reason (a synthesized terminal -- timeout, unacked cancel, stall -- leaves `_last_stop_reason` empty and commits nothing), and the direct client commits in `_prompt_loop` when the response for the staged prompt's request id arrives. So a refused, timed-out or abandoned prompt inlines its pictures again on the retry. Each prompt takes its own staging (`SentImageLedger.staging()`, a `StagedImages`) on the event loop before its build is offloaded, and its answer commits only that staging. A `forget` also voids every staging taken before it, so a prompt answered after a compaction or a clear records nothing into the conversation that replaced it. A completed compaction forgets the whole ledger at every site that drops the context counts (`reset_after_compaction`); a confirmed native clear forgets it too, on the handle only when the clear is its own; the direct client also forgets it when its process state is reset or `new_conversation` replaces its session, and a new handle starts empty. A frame of the session's own that no turn reads forgets it as well, because it may have been a late compaction or clear: one the handle's pre-turn drain discards, and a notification the direct client buffers while it waits on a request between turns (`_wait_for_response`, `wait_for_compaction`, `_drain_post_compaction_metadata`). A co-tenant's fanned-out frame is not the session's own, and the drain keeps the record across a frame that only reports session state (`_is_between_turn_state`), such as the command list and context usage KAS sends after every answer. A turn that ends normally leaves neither, so the record holds across ordinary turns. A backend in `ACP_BACKENDS_INLINE_COMPACTION` compacts inside the `/compact` turn, so both forget the ledger when they start a `/compact` prompt there; `command_drops_pictures` is the one predicate both read. No member runs `/clear` in its own prompt handler: kiro reports it with the clear status above, and the dashboard answers it on kas, claude and codex (`ACP_BACKENDS_LOCAL_CLEAR`). On claude the forget rides the native `compaction_update` ("Native adapter compaction lifecycle" below); on an adapter whose automatic compaction sends only `Compacting...` and no terminal, the direct client forgets the ledger when that notice arrives. The ledger holds at most `MAX_RECORDED_IMAGES` (100) digests; a picture committed past it gets no row, so naming it again inlines it again, and a held digest is never evicted. New bytes at the same path are a new picture and inline; the same bytes under another path are held. A pasted or typed path still inlines the first time. `None` (the default) keeps every prompt independent.

Within a path run delimited by whitespace or punctuation -- ASCII punctuation
outside a path, Unicode punctuation such as a dash or a bullet, the arrow blocks,
CJK/fullwidth punctuation, and for the replay scrubber a code span -- the shared grammar takes the
last supported image suffix: `/var/a.png版本/final.jpg` and `/var/a.png.jpg` each
name one picture. Whitespace, commas, parentheses and the other delimiters stop that
lookahead, so pictures separated by any of them remain separate
(`/tmp/a.png—/tmp/b.png` inlines two pictures, as a comma between them would), and
CJK prose without a later suffix can still follow a path. A path begins only at
the start of the text or after a delimiter, except a colon, which reads as a URL
scheme's (`/a.png:/b.png` names the first picture only). Two paths glued by letters
with nothing between them (`/tmp/a.png和/tmp/b.png`, and on Windows
`C:/x/a.png和C:/y/b.png` -- the second path's drive colon does not split the token,
though only a drive letter glued to the token continues it: after whitespace a
drive begins its own path, and a URL scheme's colon ends the token, so
`C:\me\report.md and https://example.com/logo.png` names no picture, the URL
stays as written, and `C:\docs\readme.txt and D:\tmp\shot.png` names exactly
the picture)
read as one token, so the
builder inlines nothing for them and the replay scrubber replaces them with one
marker; two paths glued by a symbol (an emoji, or on POSIX a backslash, which is
not a path character there) start no path at all, so the builder inlines nothing
and the replay scrubber leaves the text as written -- never the second picture
alone with the first dropped silently. On Windows a backslash is a path
character, so a backslash-glued pair is one path like the letter-glued one. A later
separator in that run makes the earlier suffix a directory
component, so non-image descendants stay text; without a later separator or image
suffix, non-ASCII text glued to the suffix is read as prose even if it could be a
directory name mentioned alone. The path body and every guard scan inspect at
most 512 characters (a UNC share's host segment too), so a path longer than that
stays text: space is legal inside a path, so an unbounded body would re-walk a
message of spaced fragments from every start before the tail guard refused it.

This leverages kiro-cli's `promptCapabilities.image: true` capability. The LLM receives the image inline — no tool call needed.

**Attached sheets** (`acp/sheet_digest.py`, off by default). With `dashboard.attachment_sheet_digest` on, `build_prompt_blocks` follows the user's text with a short digest of each CSV, TSV or workbook (`.xlsx`, `.xlsm`, `.xltx`, `.xltm`) it names that sits directly in the data home's `uploads/` folder (a file attached in dashboard chat): column names, an inferred type per column, a row count and the first `SAMPLE_ROWS` (3) rows. Each step is bounded: `MAX_READ_BYTES` (256 KiB) read per file, `MAX_COLUMNS` (20), `MAX_CELL_CHARS` (40), `MAX_FILES` (3) per prompt and `MAX_DIGEST_CHARS` (4000) per digest. A workbook larger than `MAX_WORKBOOK_BYTES` (8 MiB) is skipped; a smaller one is read through `workbook_rows.read_workbook_rows`, which refuses an archive past `WORKBOOK_MAX_MEMBERS` (1024) members or `WORKBOOK_MAX_EXPANDED_BYTES` (64 MiB) expanded, keeps at most `MAX_READ_BYTES` characters and stops at `WORKBOOK_WALL_SECS` (5 s). It gives one block per sheet, split where each sheet begins, for the first `MAX_SHEETS` (5) sheets, then a line counting the sheets not shown; when the walk stops early only the sheet it stopped in shows a floor, and the count of sheets not shown is a floor too. A path may end a sentence: a trailing `.`, `:`, `!` or `?` is dropped with the wrapping quotes and brackets. A `.csv` is read with `;` when its first non-blank record, read with comma rules, has a single field (a comma inside a quoted field does not count) and, read with `;` and the same quote rules, every non-blank record among the first `MAX_TYPED_ROWS` + 1 has the same number of cells, at least two (`_csv_delimiter`; when only part of the file was read and the read stopped inside a quoted field, the last record is cut short and is left out of this check); every other `.csv` is read with `,` and a `.tsv` with a tab. Every count comes from the file text as written; the column names, types and sample cells come from the same text after `redact_exfiltration_urls` and `redact_credentials`, so a secret in a cell never reaches the prompt. When redaction moves a row or cell break (a key spread over lines), in a CSV, TSV or workbook sheet, the block gives only the row and column counts and a note that the names, types and samples are left out. The digest's typed markers are escaped like the rest of the text, and each block goes through `context_assembly.markers._neutralize_context_payload` first, so a header, sample cell or sheet title holding a context boundary marker (`[AGENT SYSTEM PROMPT]`, `[END OF SESSION CONTEXT]` and the rest) shows `[marker-removed]`; a digest with no marker is unchanged. The setting is read per prompt (`digest_enabled`, false on any failure), so a change takes effect on the next message. Off, the agent gets the path alone.

**Text-only turns.** Every prompt entry point (`LLMProvider.stream`, the handle's `prompt`, the direct client's `stream_events`) takes a keyword-only `allow_image` (default `True`) and forwards it down to `build_prompt_blocks`. `False` builds the blocks with `allow_image=False`, whatever the agent advertises: no path in the message is read or inlined, and it stays in the text. `llm_helpers.stream_and_collect` (and `stream_and_collect_json`) forward the same keyword to every attempt. `run_bg_oneliner` sends every background one-liner this way, and the history consolidator every turn it sends, because its prompt is text about a session and any path in it is quoted history (see the history-scrub section of [session](session.md)). The default call shape is unchanged for every other caller.

The suffix selects only which paths are candidates. `messaging.raster.sniff_raster_mime` derives the wire media type from the file content, and Pillow verifies the complete container when available. A real image with a misleading name is still inlined with truthful metadata; non-raster, unsupported, or truncated content fails closed and remains a path that a tool-capable agent can inspect.

**Dimension backstop** (`build_prompt_blocks` in `acp/prompt_blocks.py`). This shared builder is the single funnel every channel's images cross before reaching kiro-cli, so the `MAX_IMAGE_EDGE_PX` (2000 px) downscale runs for all of them — dashboard upload/paste/screenshot, Slack, Discord. Anthropic rejects the ENTIRE request when a many-image conversation (>20 images) carries any image over 2000 px on a side; because kiro-cli replays the full message history every turn, one oversized image would otherwise sit at a fixed history index and wedge the session permanently (a follow-up resize cannot evict the original). The browser's client-side resize (1568 px, `website/src/utils/resizeImage.ts`) is a token-cost optimization on top; this server-side cap is the correctness guarantee that still holds when that resize is skipped or bypassed (e.g. the native `/api/screenshot` capture, or non-dashboard channels).

**Encoded-size backstop** (`_fit_encoded_budget` in `kiro_crew/imaging.py`). The dimension cap alone does not bound the payload: a raster can sit well inside 2000 px and still encode past the backend's per-image byte ceiling. `MAX_IMAGE_B64_BYTES` is **5 MiB, read out of the backend's own rejection** rather than derived from which provider kiro-cli routes through (which we treat as opaque) — the error names the limit in bytes, `image exceeds 5 MB maximum: 6714372 bytes > 5242880`, and 5242880 is exactly 5 × 1024 × 1024. Anthropic's published per-image ceiling for Bedrock and Google Cloud agrees, which is corroboration rather than the basis. The check must run on the ENCODED payload AFTER any downscale: `MAX_IMAGE_BYTES` measures the file before the re-encode and cannot see base64's 4/3 inflation, so a ~3.9 MiB raster passes every pre-encode gate and is still rejected on the wire. Because a rejected image is replayed from a fixed history index on every later turn, this has the same wedge-the-session consequence as the dimension case. Erring low merely ships a smaller image while erring high ships a refused payload, so the cap is set to the observed value and callers can override it via `max_image_b64_bytes` if a backend ever reports a different number. `_fit_encoded_budget` applies the dimension cap, then keeps shrinking (0.8 per pass, up to 6 passes, from the rendition's OWN long edge so an already-in-cap image still makes progress) until the encoding fits. If nothing fits above `MIN_IMAGE_EDGE_PX` (256 px) it fails CLOSED — the path stays in the text and no image block is emitted, because inlining a payload the backend refuses is strictly worse than sending a reference a tool-capable agent can open.

**Reusable entry point** (`downscale_image_block` in `kiro_crew/imaging.py`). The budget constants and Pillow machinery live in that LEAF module — `prompt_blocks` re-exports them — because the second consumer is the MCP gateway's tool-result rewrite (`mcp_gateway/image_budget.py`), which runs inside the gateway daemon and must not import the ACP package (doing so pulls the whole ACP client into the broker and closes an import cycle back into `mcp_gateway`). That rewrite holds every image content block in a brokered `tools/call` response to this same budget before the response reaches kiro-cli's conversation history — the tool-result counterpart of the prompt-path backstops above (see `docs/architecture/design-notes/mcp-gateway-oversize-response.md`, Layer 3). Images produced by kiro-cli's own built-in tools never transit Kiro Crew and must be capped upstream in kiro-cli.


### Outbound-request structure diagnostics (content-free)

`summarize_prompt_structure(blocks)` in `acp/prompt_blocks.py` returns a **purely structural** summary of the outbound `session/prompt` block list — total block count, a count per block `type` (`text` / `image` / `tool_use` / `tool_result` / `other`), the number of empty (blank/whitespace-only) text blocks, the `tool_use` vs `tool_result` counts (so a pairing imbalance is visible), and `total_bytes` (the serialized `json.dumps` size, or `-1` if the content will not serialize). `AcpSessionHandle.prompt` logs this summary once per turn build at **DEBUG** (the level this module reserves for per-turn diagnostics), tagged with the `sessionId`.

The summary carries **no message content** — only counts, types, and sizes — which is a hard requirement: the kiro-cli data dir is fenced precisely because it holds SSO tokens, so the diagnostics must never record block text, image bytes, or tool arguments. This lets an operator tell a stale/invalid model id apart from a structurally malformed payload the next time a turn is rejected as `Improperly formed request` (see the `_RE_MALFORMED_REQUEST` classifier), without ever exposing what the turn contained. The helper is defensive by contract: it never raises into the live prompt path (a malformed block list yields a partial/minimal summary), so a diagnostics failure can never break a turn.

### Opt-in wire recording of what was sent (`acp/_frame_record.py`)

`KIROCREW_ACP_RECORD_FRAMES=<dir>` records frames read into `<dir>/<backend>.jsonl`
(the replay corpus's raw material) and every request and notification written
(`session/new`, `session/prompt`, `session/cancel`, ...) into
`<dir>/<backend>.out.jsonl`, a separate file so the corpus holds only what the
backend sent. The hook is `on_written` on `transport_framing`'s request and
notification writers, run right after `stdin.write` and before the drain, so the
file keeps wire order even for a cancel appended unlocked behind a stalled prompt.
Never recorded: our responses and errors to the agent's requests (one can carry a
stored MCP sign-in grant) and every `mcpServers` value (its `env`, `headers` and
`args` carry credentials under arbitrary names; replaced by its entry count). The
gate, non-blocking queue, redaction and owner-only file are the read side's. The
DEBUG diagnostics stay content-free.

### Turn-boundary loss diagnostics (content-free)

Three places in `AcpSessionHandle.prompt` could destroy or omit a turn's evidence
silently. Each reports, and none reports frame text, tool arguments, tool results,
or frame SIZE, since a size leaks response length. The first two report **only** a
count or the bare fact.

- **Pre-turn stale drain.** The drain empties the session queue of frames left by
  an abandoned turn (see the cancel-unacked / stale / tool-stall / timeout paths,
  which synthesize a terminal and return while the real kiro-cli turn keeps
  emitting). The cancel-unacked terminal also marks its turn
  (`cancel_went_unacked`, cleared by the next turn's reset). A turn that ended on
  it is never an ack: `AcpSessionProvider.cancel` reports it as `"timeout"`, and the
  client-compat `AcpSessionProvider.wait_turn_done` returns
  `STOP_REASON_CANCEL_UNACKED` (not the `end_turn` it maps the other synthesized
  terminals to), which `AcpProvider.cancel` reads as `"timeout"`. The agent did not
  answer the cancel, so a Stop that waited on it escalates (session.md "Stop
  Orchestration", step 4). A LATER Stop finds the handle's `is_turn_active` False,
  yet the engine may still run that prompt, so `cancel` does not answer `"no_turn"`
  from the flag alone: `cancel_untracked_turn` (`acp/session_provider_untracked.py`)
  reads `AcpRuntime.session_prompt_unanswered(sid)`, true while a prompt's routed
  request id still waits for the engine's answer (`send_request` tags a prompt id in
  `_prompt_request_ids` under the write lock as its frame is written, and drops the
  route of a prompt cancelled before that write, which the engine never received;
  the reader pops the routed id before it queues the answer,
  and the tool-interrupted marker terminal, which the engine never answers, drops it
  through `forget_routed_request`).
  While it is true the session's `session/cancel` goes out and the engine has the
  Stop budget to answer: `"acked"` when it does, `"timeout"` when it does not, so
  the Stop ends the backend instead of reporting idle (B063). A consumer that leaves before the turn's terminal (a caller timeout, a
  cancelled task, or a closed stream raises `CancelledError`/`GeneratorExit` before
  any terminal is yielded) synthesizes no terminal: the handle records that prompt's
  request id (`_abandoned_prompt_id`), and the next prompt first calls
  `_close_abandoned_turn`, which sends `session/cancel` and waits up to
  `_CANCEL_GRACE_SECS` for that abandoned prompt's own answer (the only frame
  boundary, since `session/update` frames carry no request id). `_wait_for_response`
  re-queues every frame it read on the way, and this drain then discards them. The id
  clears only once the answer arrives or the grace ends, so a turn cancelled while it
  waits, or one that fails to send the cancel, leaves the id set and the next turn
  closes the abandoned turn again. A per-process `AcpClient` has no such fence. Its
  `prompt_unanswered` is true from the write of a prompt until its answer is read (an
  error is no answer), and the shared background session leaves that conversation
  before its next prompt (see [session](session.md)). Its `prompt_owed()` says whether the
  live agent still works on that prompt: an answer, an error included, ends it as the
  frame leaves the wire (`_owed_prompt`), and so does the tool-interrupted marker. It is
  what `native_turn_running` is for a session on a shared runtime. A background helper turn cut by its caller's
  timeout is closed earlier: `llm_helpers.background_turn` and `run_bg_oneliner`
  call the public `close_abandoned_turn` before they account for the turn and hand
  the session on, which is the same close with the same cancel and grace. It also
  bills what it reads to the cut turn's own stats (`_kiro.dev/metadata` credits, a
  KAS `turn_completion`, the answer's token usage; never a frame the runtime fanned
  out to every co-tenant), because the backend bills a prompt only as it ends and
  this drain bills nothing. That turn's row is then written once, under its
  `bg:<task>` surface; a cut turn whose close reads no billing writes none. This
  holds for a caller that reads the stream itself (auto-title, the one-liners): a
  `stream_and_collect` turn cut by a cancel keeps the total it published before
  the close. For every caller, kiro-cli's metadata frame that follows a cancelled
  answer is not read. Permission REQUESTS are answered rather than dropped;
  everything else is discarded. Between-turn state notifications are counted apart
  (`_is_between_turn_state`), by an allowlist measured on KAS: a notification
  `classify_notification` skips (for example a backend's own MCP status, tool
  list or sessions report), which no turn reads either, a standard `session/update` of
  kind `available_commands_update` or `config_option_update`, and a KAS
  `session_info_update` whose `_meta.kiro.kind` is `context_usage` or
  `display_error`. KAS sends them after every `session/new` answer and after each
  prompt's answer, so they get one DEBUG count per turn and never the WARNING.
  Every frame the allowlist does not name keeps the WARNING, whatever carries it. The drain counts every other discarded frame, classifies each one, and emits **one** WARNING per turn — one
  line regardless of how many frames drained, so a burst cannot flood the log.
  The classification is structural: a JSON-RPC response (`method` is `None`, `id`
  set) whose result carries a non-empty string `stopReason` is by construction
  the abandoned turn's terminal — a response can never reach the permission
  branch, which requires `method` — and an error response is terminal-shaped
  too (a failed turn was still terminated). The warning states the total AND how
  many of the discards were terminal-shaped (explicitly including zero), plus
  their distinct `stopReason` values — closed protocol values (`STOP_REASON_*`)
  only, whitespace-normalized before matching; any other wire string (including
  a non-string) is never logged verbatim. It deliberately does NOT attribute a
  counted response to the abandoned turn: a late error answer to a concurrently
  timed-out command call (re-injected by `_wait_for_response`'s `finally`) is
  indistinguishable in the drain, so the line states the shape, not the owner.
  This matters downstream: a turn whose terminal was destroyed here reaches the
  dashboard as an empty response with no attributable cause. The count is NOT
  bridged into `chat_runner` — see the note below.
- **A prompt stream that ends without a terminal.** `_dispatch_events`
  synthesizes an `EVENT_COMPLETE` on every exit path it knows about, so a
  consumer that never receives one is looking at a path that has none. The
  generator warns when it exhausts CLEANLY having yielded no terminal.
  "Cleanly" is what makes the line spam-free: a consumer close
  (`GeneratorExit`), a cancellation, and any raised error all skip it, and each
  is already logged by whoever caused it. The terminal is marked as delivered
  BEFORE its `yield`, so a consumer that closes the stream on the terminal is not
  reported as having lost it.
- **A turn its consumer cut.** When a consumer leaves before the terminal (the
  abandonment that records `_abandoned_prompt_id`), the handle logs one WARNING
  naming the prompt's request id, its age since it was sent, the session key and
  ACP session id, each tool call still open in the liveness map by `toolCallId`,
  trusted tool name (both through `_loggable_request_id`) and age, or `none`, and
  how long before the cut the backend last sent a frame for the session
  (`session_activity_at`, which counts a backend child's frames to its owner even
  when they are dropped), or `no frame`. That age tells a backend still streaming
  at the cut from one silent for most of the turn. The next prompt clears the
  open-call map, so this line is the only record that ties a later
  `prompt already in progress` on the session to the call it was still running.
  The map's bound (`MAX_ACTIVE_TOOL_CALLS`) bounds the line.

**Deliberately not bridged to the runner.** The drain count stays inside this
layer. Reaching `chat_runner` would mean a new field on the `AcpEvent` /
`LLMEvent` provider contract plus plumbing through `_dispatch` and the provider,
and `scripts/check_agent_sdk_boundary.py` baselines the dashboard modules at a
count that may not grow — a materially larger change than the fault it would
report. Unknown `sessionUpdate` discriminants in `acp/_dispatch_parts/session_update_parser.py` are still ignored
silently for a related reason: `parse_session_update` is a pure function on a hot
path with no per-session state, so a bounded log there needs a dedupe set it does
not have, and an unbounded one would log per frame.


## AcpRuntime & AcpSessionHandle (session multiplexing)

Alongside `AcpClient` (one `kiro-cli` process per session, guarded by
`_turn_lock`), the ACP package provides **`AcpRuntime`** — a single `kiro-cli`
process that multiplexes **N concurrent sessions** via a single stdout reader
that demuxes frames by `params.sessionId` into per-session queues (no
`_turn_lock`). Each session is fronted by an **`AcpSessionHandle`**; an
**`AcpSessionProvider`** adapts a handle to the `LLMProvider` interface so it is
a drop-in replacement for `AcpClient`.

Both transports share one parser — `acp/_dispatch.py` and its owners in
`acp/_dispatch_parts/` (`parse_session_update`, `build_permission_event`,
`parse_usage_update`, …) — so they cannot drift. `AcpRuntime.load_session()` mirrors `AcpClient`'s resume
handshake: it issues `session/load` directly under the original sessionId and
registers the session queue **after** the load response so replayed transcript
frames are dropped rather than counted against the current turn.

**Re-sent catalogs share one copy.** A KAS engine re-sends a session's whole MCP
status and its whole `configOptions` whenever something changes, idle sessions
included, and an idle session holds those frames on its queue until its next
turn. Before a frame is queued, `RepeatedPayloads.share` (`acp/frame_payload_sharing.py`)
replaces each server's `tools`, `prompts`, `resources` and `resourceTemplates`
list, and an update's `configOptions`, with an equal list the runtime already
holds (by server name for the catalogs). Every frame, its order and the queue's
length stay as the engine sent them, and every value a reader compares is
equal, so no reader can tell; none writes to these lists. At most
`MAX_SERVERS` server names are held.

**A parked queue keeps one of each re-sent state.** A session's queue is a
`SessionFrameQueue` (`acp/session_frame_queue.py`) with a `parked` flag. It is
born unparked; `create_session` and `load_session` park it once their readiness
wait or init drain has returned, and `mark_turn_active` unparks it for the
length of a turn. On a parked queue the reader loop calls
`drop_superseded_if_parked` right before it queues a frame, with no await
between the check and the frame landing, so a turn that begins sees the queue
only after both: a new
`config_option_update` removes the unread one before it,
a new `_kiro/tools/didChange`, sent right after each status, removes the nearest unread one
before it, and a new `_kiro/mcp/status` removes the nearest unread status before it when
the two agree on everything except each server's `tools`, `prompts`, `resources`
and `resourceTemplates`. A nearest status that differs is a state the reader
must still pass through, so it and everything older stay. The search stops at
the first frame of any other kind, so no frame moves past another. Only the pre-turn drain reads a parked queue, and
it feeds status frames to the sign-in tracker, which reads only the fields the
comparison keeps, and absorbs no options and no tools snapshot; the MCP report already folded each
frame on arrival. So an idle session's queue stays bounded however long it
idles, and a turn or a start, which count frames by queue length, never sees a
frame leave. The same three kinds, and the KAS `context_usage` report the
engine sends with each new MCP status (`is_resent_state`), are the only
notifications routed to a registered session that leave its activity stamp
(`session_activity_at`) where it was: they say nothing about work, so they must
not keep an idle session off the idle sweep.

They share the stdio framing (`acp/transport_framing.py`), the error taxonomy
(`acp/transport_errors.py`), the model catalog (`acp/runtime_models.py`) and
process-tree inspection (`acp/runtime_process_tree.py`) the same way.

**The runtime tracks its descendants, not just its root.** `spawn()` registers
the launcher PID it created, which on a sandboxed host is two forks above the
process that holds the memory. `_snapshot_descendants()` records the rest into
`kiro_pids.txt` — after the initialize handshake, and after every
`_finish_create_session()` and `load_session()` — and keeps the same
`(start_id, basename)` record shape in `self._child_pids` that
`session_pid._provider_descendant_records` verifies a pid's identity against.
Each pass writes the whole answer for that root — `_replace_child_pids`, one
atomic rewrite that returns whether it landed — because nothing reports a
grandchild's exit, so a record is only ever as good as the last look. The pass
is serialized per runtime, brackets itself with the root's own start identity,
and writes only identities it captured under confirmation: see
[session](session.md) for why writing a freshly read one is a kill-a-stranger
bug rather than a refresh. None of
the three call sites waits for the pass: each hands it to a task of its own
(`_record_tree_in_background`), because the spawn ends the handshake a person
is waiting on and a session start ends right before their first prompt, and
neither has any use for the record. Its users are the kills, so each waits
for every pass still running before it acts (`wait_tree_recorded`): the
runtime's own `_kill_inner` before it signals the root, and
`refresh_process_tree` (the pre-teardown and turn-end pass, which takes a kill
handle from the record) before its own walk. The record is the same
identity data the start used to write in line, and it is written before
anything signals by it; a waiter cancelled while it waits leaves the pass
running, so the record still lands for the orphan sweep. No pass runs inside a
start, so a cancelled start cannot cut one short. Both waits are bounded.
`refresh_process_tree` runs inside the 3 s `TREE_REFRESH_TIMEOUT` of its
callers. `_kill_inner` waits at most `_KILL_TREE_WAIT_SECS` (3 s): each `pgrep`
and `ps` call of a walk carries a 2 s timeout, but a pass makes about three
calls per process, so a hung walk has no useful bound of its own. A pass still
running at the bound is cancelled, and the kill acts on the record the earlier
passes wrote, as a kill that came before the pass did: the root's group is
signalled and only recorded escapees are retained, with every identity check
unchanged.
On macOS the walk starts a `pgrep` per process and a `ps` per pid: 352 ms
with no servers and 954 ms with 64 at a session start. No call site waits for a tree to appear. The spawn's pass
leaves one more look to a task of its own when it sees no descendant
(`_rescan_descendants_later`, `_DESCENDANT_RESCAN_DELAY` later): an ordinary
pass, serialized and identity-bracketed like the rest, which the kill cancels.
Where the walk cannot
see a descendant (`walk_observes_descendants()` is false: Windows) the runtime's
pass walks `platform_compat.attributed_descendants` from the root's spawn
identity instead, and no retry is scheduled; the client's three record paths
(spawn, session start, pre-teardown refresh) run its guarded add-only
`refresh_process_tree` pass there with the same walk. That in-memory snapshot is the half the
teardown sweep falls back on when the root cannot be walked: a walk enumerates
descendants FROM the root, so a root that exits first leaves its subtree
reparented to init and unreachable. Teardown prunes by descendant liveness and
retains survivors for the orphan sweep. See
[session](session.md) for the file formats and the sweeps that read them.

**A failed start reaps its MCP servers too.** The group kill that ends a failed
spawn or `initialize` handshake reaches only kiro-cli's own process group, and
kiro-cli launches every stdio MCP server as the leader of a group of its own. The
descendant scan above runs only after a successful start, so a runtime that failed
before it had recorded nothing and its MCP servers outlived it untracked. The
failed-start arm of `AcpRuntime._spawn_admitted` therefore scans the tree first
(`_record_tree_before_failed_start_kill`, while the root still links it), kills
the group, then `_kill_failed_start_escapees` SIGKILLs each recorded descendant
whose identity still matches the scan (on Windows the drain has already ended the
tree, so only the prune runs) and prunes the confirmed-dead entries; a
survivor keeps its entry for the orphan sweep. The whole cleanup (stderr settle,
scan, kill, reap) runs as one task, `_failed_start_cleanup`, that the guard only
waits on behind `asyncio.shield`. A cancel of the spawning task, which ordinary
slot signals deliver to the eager-spawn task, is absorbed until the cleanup
settles and is then propagated in place of the original failure. Without that, a
cancel landing inside the scan would drop the only record of the MCP servers.
Pinned by `test/test_acp_runtime_failed_start_reap.py`.

**A reaped root does not end the teardown.** `kill_process_tree` is
`killpg(getpgid(pid))`, and `getpgid` raises once the root has exited — read as
"already dead", that leaves the launcher's children, the agent and its chat
process unsignalled in the group, and a root that died a few seconds into its
life predates every descendant snapshot, so nothing else can find them either.
`AcpRuntime._signal_tree` runs the tree kill only while the root's number is
provably still ours — its live start id matches the one recorded at spawn.
`returncode` is not that proof: asyncio's child watcher does the `waitpid` in
the background and propagates the code a callback later, so a root can be
reaped, its number free for a fresh session leader whose `getpgid` succeeds,
while `returncode` still reads `None`. A root whose identity cannot be read is
treated as gone. It treats a root that is gone, by either read,
as the START of a second path, not the end: the root was spawned as a
session leader, so its pid IS the group id, and
`session_pid._signal_orphaned_runtime_group` finds that group's members and
signals THEM — each re-verified by start id at the instant of the signal — never
the group number, which is the dead root's pid and can be handed to a fresh
session leader at any moment. A member vouches when it carries this runtime's
`KIROCREW_SPAWN_INSTANCE` — the per-spawn token `spawn()` puts on the root's
environment, inherited by its whole tree — together with the `KIROCREW_SPAWNED`
marker and a runtime argv identity. The instance is the incarnation pin the
generic marker cannot supply: every runtime is a marked session leader, so a
root pid released to a fresh spawn names a group that carries the marker just
as well, and a signal aimed by number and marker alone would terminate that
fresh runtime's live session. No vouching member, no signal — the number may
be somebody else's by now. A vouched signal is followed by
the same grace a live tree gets and a `SIGKILL` pass, since the root's `wait()`
returned at once and drove no escalation. The escalation never re-resolves the
root's number — `_signal_tree` skips `kill_process_tree` when it carries
`expected`, because `getpgid` on a recycled root pid SUCCEEDS for the fresh
runtime holding it and would have signalled that runtime's group before any
identity check ran — and it re-signals only members the `SIGTERM` pass vouched
that are still alive under the same start id. A shutdown that cancels the teardown
inside the grace still runs that `SIGKILL` pass on the way out, shielded from
the cancellation that triggered it: the members were vouched and signalled, and
the escalation is the only thing still owed.  A further cancel arriving while
that shielded pass is awaited raises at the await and leaves it running
unawaited — `shield` bounds one cancellation, it does not confer immunity. Any other `OSError` (a denied signal)
is final: the root is there and may not be signalled, so its group is not
guessed at. The vouching read is Linux-only (the environ read is), so macOS
keeps the missed reap rather than gain a wrong kill (Windows closes it by handle,
below) — and say so: a
teardown that could resolve neither path logs one WARNING naming the root pid,
the signal and which of the three identity verdicts it got, so the leak is
visible in the field instead of reading as a teardown that worked. The verdict
is deliberately three-valued: only a read that happened and disagreed may
describe the root as no longer ours, while an unrecorded or unreadable identity
refuses just as firmly but reports itself as unmeasured.

**A root that dies at once does not end the kill for its group.** The Linux
sandbox launcher forks the agent into the root's own process group and waits for
it under the default `SIGTERM` disposition, so the group's `SIGTERM` ends the
launcher at once. The root's `wait()` then returns when the agent's exit closes
the root's pipes, while the agent is still in the group: exiting, or a zombie
the init it was reparented to has not reaped. So when the root's identity held
at the `SIGTERM` and the root exited inside the grace, `_kill_inner` waits for
the group to empty (`runtime_tree_kill._wait_for_group_exit`, polling
`platform_compat.pgroup_exists`) for the rest of the same `_KILL_TERM_TIMEOUT`
grace before it prunes the descendants. Without the wait the prune retains the
agent as a survivor and a sub-agent reset's survivor check force-kills it with
the reason `graceful reset hung`. The root's number cannot be reissued while its
group has a member, so the probe reads this runtime's group. The wait sends no
signal, and a member still there when the grace ends is left to the survivor
tracking. Pinned by
`test_acp_runtime_kill.py::test_kill_waits_for_the_group_a_root_that_dies_at_once_leaves`.

**What no signal reached still reads EOF.** Once its signal ladder has run,
whatever that reached, the POSIX kill releases the gateway's write end of the
root's stdin before it drops the handle (`runtime_tree_kill._release_stdin`). A
root that died first leaves descendants holding stdout and stderr, so asyncio's
transport never sees every pipe close and never closes stdin by itself; the
agent below then reads no EOF and runs for the life of the gateway. On macOS,
where no member can vouch, that is the whole teardown of a tree whose root died
before any descendant was recorded (a leader killed during the `initialize`
handshake), and it is the stdin EOF, not a signal, that ends the agent and its
engine, and with them any MCP server below them. It signals nothing: only
holders of the pipe's other end see the EOF, and they are this spawn's own tree.
It is the stdin pipe's `abort`, never its `close`, which waits for buffered
bytes to drain into a reader that may never read again, and never the subprocess
transport's `close`, which kills a root that is still running. Pinned by
`test/test_acp_runtime_kill.py::test_kill_releases_stdin_so_the_tree_a_dead_root_left_reads_eof`.

**The Windows half of that reaped root is closed, by different evidence.** The
vouching read above is Linux-only (the environ read is), so macOS keeps the
missed reap rather than gain a wrong kill. Windows does not reach that ladder at
all: it has neither a process group to signal nor an inherited token to vouch
with, and `taskkill /T` on a reaped root walks nothing — so instead of naming the
survivors after the fact, it pins them BEFORE the fact. `AcpRuntime._kill_inner`
and `AcpClient._kill_process` both return through
`platform_compat.terminate_windows_asyncio_tree`, draining the tree from handles
opened at spawn against exact creation identities and held across the root's own
exit. That is why a Windows drain may not be softened to best-effort: it is the
only path, where POSIX still has the vouched group behind it. A drain that cannot
confirm the exit of every member it retains raises, keeping the pins and the
tracking for maintenance to retry, and a reservation left unretired blocks client
reset rather than reporting a teardown that worked. What that set does NOT
include is a descendant whose sole ancestry edge vanished before any snapshot saw
it; that residue stays with the orphan sweep and is bounded the same way it was
before this change. The capacity bound this retention needs,
and the manual-handling state an unbounded tree lands in, are owned by
[platform-compat](../common/platform-compat.md#windows-session-tree-teardown).

**On Windows a KAS engine is asked to exit before that drain.** The engine keeps
one lease file per open session (`~/.kiro/session-leases/<id>.lease`) and deletes
them as it exits. It judges a lease by whether its pid is alive, with no start
time, so a lease left behind makes a later `session/load` fail with "loaded in
another program" once Windows gives that pid to another process. The file and the
check are the engine's; Crew owns only how it ends the engine. POSIX asks with
`SIGTERM`. Windows has only a forced termination, so a deliberate kill closes the
engine's stdin and waits up to `_EOF_EXIT_GRACE_SECS`
(`runtime_tree_kill._engine_exits_on_eof`), then drains the tree whatever the wait
returned; a wait that is cancelled drains first and is cancelled after. It polls
`returncode`, because `process.wait()` wakes only once every pipe has closed and a
descendant can hold one. It also gives back its `close_all` slot for the wait
(`close_slot.wait_outside_slot`), so a gateway stop asks every engine at once and
only the drains stay bounded. A kill of a runtime found dead or broken, another
backend, and a tree without a Job object do not wait: only the job reaches a process
whose parent already exited. An engine that needs longer, or a host that stops at
once, can still leave a lease, and Crew never reads, deletes or
acts on one. Pinned by `test/test_acp_runtime_windows_engine_exit.py`.

`AcpClient._kill_process` keeps the same reaped-root window **on POSIX**, and
there it is known and
deferred, not closed here. The client now mints its `process_instance` before
launch and writes it to the child as `KIROCREW_SPAWN_INSTANCE`, which is the
spawn-path half of reaching its tree; `_kill_process` does not yet pass that
token to the vouched group path, so the path still refuses for a client root
and the window stays open until it does. What it has instead is the descendant snapshot it takes at spawn, which
covers every client root that dies after its first scan; the uncovered case is a
client root that dies before it, and the cost there is the same bounded leak the
orphan sweep reports. On Windows the client needs neither the token nor the scan:
its spawn is owned, so the drain reaches a root that died before any scan ran.

**An ownerless server→client request is answered ONCE, at connection level.**
An inbound frame carrying an `id` **and** a `method` but no `params.sessionId`
is a request that names no session — it expects exactly one response, so the
reader answers it itself with `-32601 Method not found`
(`_answer_ownerless_request`, run off the reader loop) and never broadcasts
it. Broadcasting would hand it to every
registered session's dispatch loop, each of which would reply `-32601` on the
shared stdin — one request id, N responses, widening with session sharing. Only
true notifications (method, no id) broadcast. The routed case — an unknown
request **with** a `sessionId` — still gets its single per-session reply from
that session's dispatch loop (`server_request_unknown`).

**KAS auth has two owners, chosen by the vault.** KAS is reached through
kiro-cli's ACP relay (`build_kas_argv` in `acp/kas_transport.py`), which forwards
unrelated NDJSON frames byte-for-byte. Without a vault identity the relay runs
with `--auth-method cli`, consumes `_kiro/auth/getAccessToken` itself and resolves
tokens from kiro-cli's own store, so Crew never sees that frame. With a vault
identity the relay runs with `--auth-method client` (omitted on a kiro-cli below `KAS_AUTH_CLIENT_MIN_KIRO_CLI`, which reads no flag as client-owned) and Crew answers `_kiro/auth/getAccessToken` from
the vault (`_answer_get_access_token`); [kas-auth.md](kas-auth.md) owns that
contract. For the relay-owned case, one consequence is
recorded in KAS's auth declaration and reaches callers as
`backends_retired_by_host_logout()`: because the relay signs in from kiro-cli's
store, a KAS runtime is retired by an external `kiro-cli logout` on the same terms
as the kiro backend. A second is that the KAS process gets no OS
sandbox of its own — the relay spawns its server without `--sandbox` and the
agent resolves an absent config to a no-op backend — so Crew's own sandbox stays
engaged for this backend and KAS is excluded from
`ACP_BACKENDS_INTERNAL_SANDBOX`.

**KAS engine: the same harness, no kiro-cli.** `KasHarness.resolve_spawn`
spawns the engine from Kiro Crew's OWN install on every KAS spawn (the route
paragraph below). `kirocrew kas install` (`cli_kas.py` →
`acp/kas_bundle.py`) fetches the pinned version's manifest from `agent.kas_bundle_url`
(`<base>/kas/<version>/manifest.json`; there is no "current" pointer, because the
release's pin is the only version anything asks for), picks this
host's engine tarball (`platforms[<os>-<arch>]`; Mac is `darwin-universal`) and
Node archive (`node.builds[<os>-<arch>]`, one binary per architecture), transfers
both through `asset_downloader.download_to` (https-only, same-host redirects,
sha256 and exact size pinned by the manifest), extracts into a staging directory,
probes the Node binary (`--version` must match the manifest), then, only for an
`acp-server.js` whose sha256 is pinned in `_ONE_BYTE_SOURCES`, writes every character
above U+00FF as `\uXXXX` (`_store_source_one_byte`: one such character makes V8 hold
the whole 18 M-character source two bytes per character, about 18 MB more per engine).
The rewrite is kept only when its sha256 is the pinned result and `node --check`
accepts it; a pair is pinned only after a full parse shows every such character in a
regex literal. Any other file, and any failure, leaves the file as shipped and the
install goes on. Then it publishes the
version with one rename under `<data home>/engines/kas/<version>/`, with the size of
`acp-server.js` in its install record: a copy whose file has another size (cut off by a
power loss or a full disk) reads as not installed, and the gateway's start and a KAS spawn
then replace it; `kirocrew kas install` refuses it and names `--force`. A record without the size is not checked. Before it
stages, an install removes every `.staging-<version>-*` tree there with nothing in
it newer than an hour (`sweep_stale_staging`), and `kirocrew kas install` (every
update's refresh included) and the gateway's start run the same sweep when the
version is already there and no install runs: an install ended from outside (the refresh's hard-stop
`os._exit`, the update's 900 s kill) runs no cleanup and left it. A younger tree,
a link or junction at a listed name, and a `.staging-retired-*` or
`.staging-lipo-*` tree are kept, and a sweep failure is logged, never fatal. `kirocrew kas
remove --version V` (`remove_version`) is whole-or-nothing the same way: it renames the
version to a hidden `.staging-retired-*` sibling first, which Windows refuses while a
session holds a file inside open, so a held engine stays installed and usable (exit 1
naming the version) and a delete of the renamed tree that then fails leaves a hidden
folder, never a half-engine at the version's name. Removing every version still
deletes in place. On a Linux
host whose glibc is below the release's floor for its architecture the install
refuses up front, before any download, naming the found glibc, the minimum, the
Node key and why; nothing is published. There are two pins, one engine release:
`KAS_PIN_VERSION` (nodejs.org Node and the npm onnxruntime, floor 2.28) and
`KAS_PIN_AL2_VERSION` (`KAS_PIN_VERSION` plus `-al2`: the same engine and Node
release republished with the Amazon Linux 2 builds from `packaging/kas-al2/` on
linux-x64 and linux-arm64, floor 2.26). `kas_pin.host_pin_version()` picks the AL2 pin only on a
Linux host whose glibc reads below 2.28 and whose Node key the AL2 pin lists in
`KAS_PIN_GLIBC_FLOORS` below 2.28 (linux-x64 and linux-arm64, both in the
first `-al2` publish of this engine release; `-al2.<n>` is a later republish
revision, since a published version is never overwritten); every other host
(macOS, Windows, Linux at 2.28+ or with an unreadable glibc) gets
`KAS_PIN_VERSION`.
It is read on every call, so a host that moves to glibc 2.28+ installs the normal
pin on its next install check, and one that stays at 2.28+ never picks the AL2 pin.
`pinned_version()` is `KIROCREW_KAS_VERSION` when set, else that host pin, and every
"is this the pin?" check (`install_pinned`, `kirocrew kas install`/`status`, the
startup and spawn installs, doctor, the dashboard card, diagnostics) compares
against `host_pin_version()`. The floor (`kas_bundle._glibc_floor`) is
`kas_pin.KAS_PIN_GLIBC_FLOORS[<version>][<node key>]` for either pin and the
official nodejs.org floor (`constants._OFFICIAL_NODE_GLIBC_FLOOR`, 2.28, the one
doctor's Node remedy also uses) for any other version or key, so `--unpinned`,
`--from` and the override are held to 2.28. A pin's floor moves only in the
commit that moves that pin.
The glibc reader is `constants._host_glibc_version`. The gateway's install (`install_pinned`) runs the same local host checks
(the glibc floor and the OS and architecture keys) before it fetches the manifest, so
the refusal names its cause on an offline host too and a spawn that asks again makes
no network round trip. Which
version runs is the host's pin, not a file on disk: `acp/kas_pin.py` holds
`KAS_PIN_VERSION` and `KAS_PIN_MANIFEST_SHA256` (the sha256 of that version's
published `manifest.json`, which in turn pins every artifact), and
`KAS_PIN_AL2_MANIFEST_SHA256` for the AL2 pin (`KAS_PIN_MANIFESTS` maps each pin to
its digest). The desktop, Docker and platform-wheel builds stage `KAS_PIN_VERSION`:
they target glibc 2.28+. The version is
an engine release, optionally followed by `-node<N>` when the same engine build
is republished with a different bundled Node runtime (a Node security fix is
never an overwrite of a published `kas/<version>/` key); `KAS_PIN_ENGINE_RELEASE`
is the part before the suffix, and anything comparing engine versions reads that,
never the directory name. `kirocrew kas
install` installs exactly that and refuses a manifest whose bytes do not hash to
the pin, and `installed_bundle()` looks up exactly that version's directory --
first inside the installed package (`kas_bundle.packaged_kas_root()`,
`kiro_crew/_kas_engine/<pin>/`, which only a platform wheel carries:
`scripts/kas_platform_wheel.py`, #39623; `InstalledKasBundle.packaged` says it
answered, and `install_pinned` and `kirocrew kas install` then download nothing;
the directory is inside the package, so the install-tree seal already makes it
read-only for every sandboxed child, and an update or rollback that swaps the
package swaps the engine with it; a version override is never the packaged pin,
so it resolves below), then under the data home's `engines/kas`, then under the desktop app's staged
copy when the Electron shell exported one (`KIROCREW_BUNDLED_KAS_DIR`, set by
`gateway-env.js` only when the build staged the pin for this architecture,
without running it at boot; `packaging/build-desktop.sh`, `BUNDLE_KAS`), or that
the Docker image names as an `ENV` (`docker/Dockerfile` points it at
`/usr/local/share/kirocrew/kas` on every build and, with `--build-arg
BUNDLE_KAS=1`, stages the pin there with the same installer; off by default while
the route is, which leaves the directory empty and the lookup finding nothing). An operator's
own install therefore wins over the app's copy, the precedence `KIROCREW_KIRO_BIN`
has over the bundled kiro-cli, and `InstalledKasBundle.bundled` says which one
answered. A
Kiro Crew update therefore moves the engine by asking for a different directory:
the old one stays, so a still-running process of the previous release keeps its
engine and a rollback finds its own. Another version needs `--unpinned` to
install and `KIROCREW_KAS_VERSION` in the gateway's environment to run (testing
only; never read from config). A manifest whose `node` is the string
`"electron-builtin"` (a build that expected Kiro's own Electron) is refused with
the remedy. `--from DIR` installs from a local manifest and artifacts (offline,
mirrors, development). The publishing side is `scripts/kas_bundle_publish.py`:
the KAS build's `.tar.zst` engine tarballs in, recompressed to `.tar.xz` (same tar
bytes; CPython 3.12 reads xz with the standard library and zstd with nothing, and
stock macOS and Windows carry no `zstd` executable), official Node builds from
nodejs.org verified against that release's `SHASUMS256.txt`, manifest out,
`provenance.json` beside it (each engine tarball's upstream sha256, each Node
build's source, any overlay; the installer never reads it), and an optional
upload (`--s3` with `--cdn-base`): one `aws s3api put-object --if-none-match '*'`
per file, so a published object is never replaced. A 412 passes only when the
bytes `--cdn-base` serves at that key match this run's; different bytes stop the
upload and ask for a new `--version`.
For an Amazon Linux 2 release, inputs per Linux architecture (`x64`, `arm64`),
each pinned by a caller-given sha256, replace that architecture's pieces only:
`--node-linux-<arch>` publishes a local Node tarball under nodejs.org's name
(refused unless its one top directory is `node-v<N>-linux-<arch>/`, it carries
`bin/node`, and that binary prints exactly `v<N>`, checked on a publishing host
of that architecture), and `--onnx-overlay-linux-<arch>` re-packs that engine
tarball after its upstream sha256 check with the overlay's files swapped in under
`onnxruntime-node/bin/napi-v3/linux/<arch>/` (names, modes, owners and mtimes
kept, a file stays a file and a symlink a symlink, every overlay name must
replace something). The x64 overlay's sha256 flag is `--onnx-overlay-sha256`,
the arm64 one's `--onnx-overlay-linux-arm64-sha256`. An overlaid tarball is then
no longer the same tar bytes as the build's; every other platform still is.
Packaging a new engine release and uploading it happen outside this repository
(the engine's registry is not reachable from GitHub); the publisher uses these
scripts, and an agent proposes the pin with `scripts/kas_pin_bump.py`; no
scheduled workflow publishes or bumps KAS (`packaging/kas-al2/README.md`,
"New engine releases"):
`scripts/kas_al2_reuse.py` reads the AL2 Node tarballs and onnxruntime overlays
back out of the AL2 release the pin names (every byte checked against that
manifest, whose digest is the pin's, and the overlay's file names taken from its
`provenance.json`), and exits 3 instead when the new release changes the Node or
the `onnxruntime-node` version, which needs a rebuild; `scripts/kas_pin_bump.py`
reads both new releases back from the CDN, requires every listed file to serve
its sha256 (with `--find-newest` it first finds the newest release past the pin
whose normal and AL2 manifests are both served, by probing the unlistable CDN),
rewrites only `KAS_PIN_VERSION`, `KAS_PIN_MANIFEST_SHA256`, the
`-al2[.<n>]` suffix of `KAS_PIN_AL2_VERSION` and `KAS_PIN_AL2_MANIFEST_SHA256`,
and with `--open-pr` pushes `chore/kas-pin-<al2-version>` and opens the pull request
a person merges; where the workflow token may not open one, it comments once per
branch on the tracking issue with a link that opens it as the person who clicks.
The installer still accepts a `.tar.zst` manifest entry
(stdlib on 3.14+, the `zstandard` package, or a `zstd` executable) for a
locally built bundle handed to `--from`. The harness reads the flag off the loop and, when
on (or when the route below is chosen automatically), resolves
`kas_bundle.installed_bundle()`; nothing installed is installed by the spawn
itself, in the gateway (`acp/kas_engine_install.install_pinned_engine`, below),
and a failed install is an `AcpRuntimeError` naming the route, the cause and
`kirocrew kas install` -- except on a host the engine cannot run on
(`KasHostUnsupported`), which is `acp/kas_host_unsupported.AcpKasHostUnsupported`
(`transient = False`) naming the route and the cause with no retry advice, because
the next attempt finds the same host -- never a fallback to the relay, because a relay spawn
after a bundle failure would make a bundle problem look like a kiro-cli one. The argv is `build_kas_bundle_argv`:
`node --experimental-wasm-modules <acp-server.js> --transport=stdio
--auth=acp-callback --cloud-config-endpoint=<bff>`. The shared builder resolves
`<bff>` from the launch environment for both the harness and diagnostic argv.
`KIRO_AUTH_PORTAL_URL` selects gamma or beta when its trimmed, trailing-slash-free
value is that stage's exact HTTPS portal; every other portal selects production.
`CLOUD_CONFIG_ENDPOINT` overrides that default only for HTTPS on `app.kiro.dev`,
`gamma.app.kiro.dev` or `beta.app.kiro.dev`, or HTTP(S) on `localhost`,
`127.0.0.1` or `::1` for local fixtures. Blank values use the stage default.
Untrusted hosts, malformed URLs, userinfo, backslashes and control characters
produce a value-free warning and use the stage default. The bundle's environment
repair removes `CLOUD_CONFIG_ENDPOINT` after inherited and `agent.env` layers
merge, so the validated explicit argument is the only process-level source.
KAS uses the signed-in profile for regional routing. The endpoint enables its
per-user native memory resolution and cloud configuration machinery; account
and organization consent still govern synchronization, and Crew's session
memory policy is unchanged. There is no `--auth-method` on this route, so the plan carries
`host_auth=True`: Crew's vault is the only credential
([kas-auth.md](kas-auth.md)), and an empty vault surfaces as the engine's own
"not signed in" prompt failure, which maps to a sign-in prompt as on the relay.
From engine 3.4 that failure is `-32000` "Sign in to Kiro to send a prompt." with
`data.errorType` `SignInRequiredError` and no expiry wording; `_RE_SESSION_EXPIRED`
matches that type name, so the row is tagged `auth_required` and its card offers
Sign in rather than Resume.
One exception is machine mode (`agent_sdk/kas_machine.py`): with the
`crew_client` preview on and `agent.kas_auth` `machine`, `with_engine_args`
replaces `--auth=acp-callback` with `--auth=machine --token-path=<file>
--endpoint=<url> --control-plane-endpoint=<url> --region=<region>`, the plan
carries `host_auth=False` and `machine_auth`, and the engine reads the token file
itself; Crew only checks the path with `access(2)` and `stat(2)`. The engine's
environment loses Crew's API key and every name in `agent.kas_machine_env_drop`.
A missing cell or token file refuses the spawn before any install
(`machine_cell_missing`, `machine_token_missing`). The token refusal's text, which
a 503 body carries to HTTP callers, names the `agent.kas_token_path` setting, never
the path; the gateway log names the path once per path. The dashboard's KAS sign-in
prompts (`chat_needs_sign_in`, the Agent Harness line's `bots_need_sign_in`) are not
raised in machine mode (`kas_route.bundle_route_lacks_sign_in`, `crew_sign_in_lapsed`).
The other is `agent.kas_api_key_sign_in` (on by default) with machine mode off, an empty
vault and `KIRO_API_KEY` set: that plan carries `host_auth=False`, so the launch hands
the engine the key as for a cli-owned relay ([kas-auth.md](kas-auth.md)).
The spawn is labelled `kas-bundle` (a Node program names no engine). Every seam
after the spawn is unchanged — measured: `initialize`, the
`_kiro/auth/getAccessToken` callback answered from the vault, and the
`AcpRuntime` cold start behave as on the relay. The KAS harness sees a program
under `<data home>/engines/kas` or the desktop app's staged copy
(`bundled_kas_root()`) and calls `defer_mandatory_mcps_env` instead of
the engine-version gate: that engine keeps its `tools` array fixed when a
deferred tool loads (measured on 0.66.33 with thinking models), so every Crew
server defers and only an operator's ambient `ASBX_KIRO_MANDATORY_MCPS` is
passed. The relay keeps `pin_mandatory_mcps_env`, whose gate reads the version of the file the spawn runs: the pinned install's and an absolute `KIROCREW_KIRO_BIN`'s inside the sandbox at the configured tier (`kiro_cli_version_at`, through `kiro_cli._sandboxed_probe`), and a kiro-cli found only through `PATH` inside the strict one (`kiro_cli_path_probe`: `kiro_prerequisite._run_process` in strict mode with `require_crew_sandbox`, in the background, never waited for; the table is in [mcp](../../architecture/mcp.md#what-belongs-in-kirocrew-core-and-what-does-not)). The `engines` leaf is `READONLY` in every sandbox mode and on the
file-tool floor ([security.md](security.md)): a sandboxed KAS process reads and
executes its engine, and nothing in a sandbox rewrites the code the next session
runs. `kirocrew doctor` reports the route when selected (`_report_kas_bundle`:
installed version against the release pin, the `install.json` path and its two
entry points, the exact spawn argv, the vault as the only owner with Crew's own
sign-in remedy) and asks nothing of kiro-cli there; `kirocrew kas status` is the
same facts alone, and its `bundle route:` line reports the route the next spawn
takes (`kas_bundle.kas_route()`, always Crew's own engine). With no engine installed, doctor first asks
`agent_sdk.kas_bundle.require_loadable_host`, and on a host that cannot run the
engine prints that cause as a ❌ `bundle:` row and an issue, without the first-chat
download, `kirocrew kas install` or `auto-approve:` lines. The readers that report
the engine itself (doctor's KAS backend section and its Dependencies and
Connectivity rows, and the diagnostics bundle's `versions.txt` `kas_engine:` line,
the installed engine and the pin) ask
`agent_sdk.kas_bundle.kas_selected_for_a_role()`: KAS for any configured role,
positive, computed at call time, so a Claude main beside KAS crewmates still
reports the engine those crewmates need (doctor's kiro-cli rows also require no
role on Kiro CLI). "Which roles run what" has one read,
`crewmate_harness.configured_harness_choices(config)`: the main and crewmate
backends, the harness each Bot runs on (a pin where it lands, a pin that cannot
start counting nothing, and KAS for an unpinned Bot its worker spec keeps there),
the harness the knowledge extraction pool runs a `knowledge.extraction_backend`
pick on, and the members of an enabled failover chain.
`kas_selected_for_a_role`, `kas_selected_for_every_role` (the KAS-only Node verdict
of doctor and setup) and `kiro_cli_runs_anywhere` all read it, and
`test_role_harness_choices.py` pins, per file, the config reads that still decide
on the main harness alone, each with its reason, so a new one fails. The per-harness `kas auth:` row always reads
the Crew vault, whichever role selects KAS. The predicate the other
kiro-cli-facing steps share is `agent_sdk.kas_bundle.kas_bundle_route()` -- KAS
as the main harness, positive, computed at call time, since every KAS spawn runs
Crew's own engine -- so `versions.txt`'s `kiro_cli_version:` (the binary is not
used, read through `kiro_cli_outside_installation`), `kirocrew update`'s
and the unattended auto-apply's `kiro-cli update` step (skipped, the reason
printed or logged: the route never runs kiro-cli; the engine the new release
pins is installed by the release install every update path runs,
`platform/release_apply.apply_release`, see [cli.md](cli.md) § The release is
the unit of install) and the gateway's boot-time outdated-kiro-cli
warning (skipped whenever `kiro_cli_outside_installation` holds, so a Claude main
beside KAS crewmates runs no leftover kiro-cli either) all agree on when kiro-cli is not part of the installation, and all keep their
relay-route behaviour byte for byte when the predicate is false.
`kas_bundle.kas_spawn_takes_bundle(agent)` answers True for any `agent` section
and Bot pin. The turn-start readiness gate (`dashboard/kiro_readiness._kas_bundle_turn_sync`)
asks only whether the session's backend is KAS and an engine is installed. The
sign-in owner (`auth.whoami.agent_owns_sign_in`) is the backend half alone; the
install probe and spec `permissions` gate (`backend_install._kas_bundle_route`)
and a `?backend=kas` model list (`crewmate_harness.models_route`) answer the
engine for KAS whatever the default backend is. Pinned by
`test_kas_bundle_route_predicate.py`.

**Where nothing runs kiro-cli, no reader spawns an installed one.**
`crewmate_harness.kiro_cli_outside_installation(config=None)` is true when no
configured choice runs
kiro-cli (`kiro_cli_runs_anywhere`: the crewmate backend, a Bot pin, an enabled
failover member), no chat in this process was created on the Kiro CLI harness
(`members_parts.member_sessions._SESSION_BACKEND_PICKS`), and this process started
no session process on kiro-cli (`crewmate_harness.kiro_cli_session_started`, set by
the Kiro CLI harness's `resolve_spawn` and `AcpClient`'s kiro-cli spawn, never
cleared: a live chat that inherited a Kiro CLI default records no pick and keeps
that process after the default moves to KAS); an unreadable config answers false.
The main harness is not a condition: KAS runs Kiro Crew's own engine whichever
role selects it and no other harness runs kiro-cli, so a Claude main beside KAS
crewmates is outside the installation too. It is stricter than
`kas_bundle_route()` on purpose: the readers it gates also answer the turn gate of
a Bot or chat on Kiro CLI. While it holds, an
installed kiro-cli is never run to describe this installation: the readiness probe
(`kiro_prerequisite_probe._probe`) of an established install (first-run setup
complete) treats it as absent, so `GET /api/kiro-prerequisite` answers what a host
without kiro-cli answers and no `--version`, `whoami`, `acp --help` or
`agent validate` runs at boot or on a poll; during first-run setup the probe still
runs, because the harness chooser offers Kiro CLI and shows that choice's real
install and sign-in state; the Update action
(`POST /api/kiro-prerequisite/update-cli`) refuses with
`KAS_BUNDLE_CLI_UPDATE_REFUSAL` and runs no `kiro-cli update` (the engine moves with
the release pin); `kirocrew doctor`'s kiro-cli sign-in row prints `not checked (no
selected harness runs kiro-cli)` instead of running `whoami`; `versions.txt`'s
`kiro_cli_version:` reads `installed, not run` and `kas_engine:` names the engine,
its Node and the pin; the sign-in card's `GET /api/kas-login/sources` reports
kiro-cli's stored sign-in by presence and runs no `whoami` for its name (the card
shows that name only on the Kiro CLI harness); and the registry marker's account
type (`cloud/login_target.whoami_names_personal_account`) is read from Crew's vault
(`local_vault_identity`), the sign-in the engine reading the specs runs on; the
cached verdict's key (`kiro_cli._sign_in_fingerprint`) stamps the vault file, the
config files and the set of harnesses this process's chats were created on, stat
and in-memory reads only, so a vault sign-in or a move back to kiro-cli is asked
again and the on-loop probe parses no config. The
identity reads (`fetch_local_identity`, `GET /api/cloud/identity`), the credit
reading, `GET /api/models` (the engine's own list, `models_kas_bundle`) and the
self-update already answer from the vault, the engine and the pin on the bundle
route. One read stays: the spec `permissions` gate still asks an installed
kiro-cli's `--version` (below), because a hand-run kiro-cli reads the same
`~/.kiro/agents` files. Pinned by `test_kas_bundle_runs_no_kiro_cli.py`.

**KAS runs only Kiro Crew's own engine** (decision
[2026-12-17](../../decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md),
which supersedes the 2026-10-28 and 2026-10-30 entries; design in phase 3 of
[rfc-kiro-crew-drops-kiro-cli](../../request-for-change/rfc-kiro-crew-drops-kiro-cli.md)). Choosing KAS means Kiro Crew's own pinned engine and Kiro Crew's own
sign-in, and no KAS spawn ever runs kiro-cli's relay. `acp/kas_route.py` keeps one
route, `kas_route.OWN_ENGINE` (`route` is `"bundle"`, `reason` is `""`,
`automatic` is false), which `resolve_kas_route` answers with no IO whatever the
environment, the kiro-cli install or a Bot pin say, and which every reader that
describes a spawn reads through `agent_sdk.kas_bundle.kas_route()`.
`KasHarness.resolve_spawn` always builds the engine's plan (`_bundle_spawn_plan`),
installing the pinned engine first when no root has it; there is no fallback to
kiro-cli and no cooldown. A failed engine start is fixed in place: it is tried
`ENGINE_RETRIES` more times `ENGINE_RETRY_DELAY_SECS` apart
(`runtime_spawn_entry._spawn_retrying_engine_in_place`), then fails with the plain
`ENGINE_DID_NOT_START` and the chat's own Resume, the cause in the log only. A
host the engine cannot run on (`kas_bundle.KasHostUnsupported`) gets the final
refusal `AcpKasHostUnsupported` naming the cause. `KIROCREW_KIRO_BIN` and a stored
Kiro CLI pick no longer move a KAS spawn: the variable still names the kiro-cli the
Kiro CLI harness runs, and a stored `"kiro"` pick that the floor moves onto KAS
(`kiro_cli_pick_backend`) runs Crew's own engine like any KAS session. A host
signed in only to kiro-cli therefore signs in to Kiro Crew once: the engine asks
Crew for its token (`_kiro/auth/getAccessToken`) and an empty vault is the
engine's own sign-in failure, which the runtime maps to the Kiro sign-in prompt.
kiro-cli's sign-in is never copied.

`agent.kas_bundle` is ignored. A saved value is loaded into the field and saved
back as written, so no config file is rewritten, and the loader logs once per
process that it changes nothing (`loader_builders._note_kas_bundle_ignored`);
`save()` keeps an undeclared key off disk. KAS machine mode needs no setting
beyond its own keys, since every spawn is on Crew's engine. `GET /api/kas-bundle`
reports `engine_choice: "engine"`, `choice_saved: true`, `engine_only: true` and
`restart_pending: false`, and the Settings engine card disables its Kiro CLI
option on `engine_only`. Nothing probes kiro-cli to decide a backend: no KAS
spawn runs it, and a stored Kiro CLI pick reads as KAS (`backend_from_stored`;
the Kiro CLI harness is removed).
`lts_boot.kas_unrunnable` refuses an LTS start only when the engine is not
installed and this host cannot run it. A KAS sign-in sentence is led by the one
route (`host_auth.kas_sentence_route` reads back only `OWN_ENGINE`).

`kas_route.note_spawn_route` logs the route once per process and keeps the last
spawn's route in a process slot that `GET /api/kas-bundle` returns as `route` and
that leads a KAS sign-in message written with no runtime in hand
(`host_auth._with_kas_route`). The dashboard polls that reply, and its sign-in
questions read the sign-in resolver inside `lts_sign_in.one_kiro_cli_store_read`
(`test/test_kas_bundle_sign_in_reads.py`), as before. `GET /api/acp-backends` asks its
sign-in questions (`acp_backend_status._sign_in_fields`) and `GET /api/models` its
relay check (`models_kas_bundle._crew_sign_in_starts_spawn`) inside one such block
each, under the same test. A message for a runtime's
own failure names the route that runtime's harness recorded
(`KasHarness.spawn_route`, read as `AcpRuntime.kas_spawn_route`); `kirocrew doctor`
prints a `route:` row computed fresh. **The gateway installs a missing engine.** `acp/kas_engine_install.install_pinned_engine`
runs in the gateway process, one install at a time (a process lock; a second
caller waits and reads what the first laid down), for both callers: a KAS spawn
on the bundle route and `POST /api/kas-bundle/install`. Inside an agent sandbox
(`KIROCREW_SANDBOX_ACTIVE`) it refuses with the command, because the `engines`
leaf is read-only there. Its state (running, bytes, the last error) is what
`GET /api/kas-bundle` reports whichever caller started it, and the dashboard's
app-level `KasEngineNotice` shows a running download and a failed one, with the
gateway's error text (cause, "if this host is offline, connect it first", and
`kirocrew kas install`) and a Retry button. On a host that cannot run the engine
the installer keeps the `KasHostUnsupported` type and its error text is the cause
alone (`kas_engine_install.host_unsupported_message`), with no offline or retry
advice; the notice's Retry button still shows there. The install probe and first-run
setup treat a missing engine on a host that can run it as installable, not
missing, so the setup gate lets KAS through without kiro-cli.

**The model picker follows the route.** `GET /api/models` dispatches on the
positive two-fact test `agent_sdk.kas_bundle.kas_bundle_route` (`acp_backend ==
"kas"` AND `agent.kas_bundle`) BEFORE the kiro-cli path, so on this route it never
calls `reject_if_kiro_unverified` and never spawns `--list-models`
(`dashboard/handlers/models_kas_bundle.py`; the kiro-cli path below is unchanged
for every other configuration, the relay route included, except that a relay
started on Crew's sign-in alone answers the kiro-cli gate's refusal with the
same recording, without a cold probe, and keeps a timed-out gate's 503 while
nothing is recorded). Measured on the bundled
engine (`test/fixtures/acp_frames/kas/bundle-session-live.jsonl`), `session/new`
carries no `models` object: the list is the `configOptions` `model` select, each
option with `_meta.kiro.rateMultiplier` and no structured context window. The
shared-runtime driver records that select as the engine's catalog, stamped with
the vault identity fingerprint the session's request went out under
(`agent_sdk/kas_model_catalog.py`, [model-selection.md](../common/model-selection.md)),
and the endpoint serves the recording: readiness is the bundle's (an installed
engine, or one this host can install, since the first spawn installs the pinned
engine, else 503 `kas_bundle_not_installed`; something that signs the engine in
(`agent_sdk.engine_sign_in`: machine mode, a stored Kiro Crew sign-in, or
`KIRO_API_KEY` under `agent.kas_api_key_sign_in`, whose list is kept under the
key's own account key), else 503 `kas_bundle_sign_in_required` -- never kiro-cli's code, which
renders a `kiro-cli login` remedy); a cold process answers `auto` alone with 200,
not a degraded 503, because nothing failed and the dashboard refetches the list
when a session spawns -- and "cold" includes a process whose Crew sign-in changed
since the recording, because the rows are served only to the vault identity
they were recorded for, whichever process changed the vault, and the dashboard
resets its own model-list caches on its own sign-in and sign-out (the handler
reads the vault's fingerprint again after its one await, the advertised-store
persist, and answers cold rather than serve a snapshot from before a switch); a recorded select answers its rows with `rate_multiplier`
where the option priced one and `context_window` only where
`model_registry.model_window` knows the id (an operator declaration, an earlier
kiro-cli catalog, the static registry) -- omitted otherwise, never invented. The
rows feed the `acp` bucket and the prices through the kiro-cli catalog's own
`refresh_kiro_catalog` admission. The kiro path's `_entitled_kiro_models` is NOT
run on them: it exists because `--list-models` prints the same rows for every
tier, while the select already lists what the signed-in account is served -- and
it reads the newest live provider in the shared `acp` namespace, which after a
hot switch of `agent.acp_backend` can be a retained kiro-cli session whose own
list (`auto` alone, say) would hide models the bundle account has.

**A broken kiro-cli engine copy is moved aside once.** kiro-cli unpacks the KAS engine into `<its data dir>/kas/<version>-<sha256>/` and afterwards only checks that the directory exists, so a copy whose `node_modules` is missing or unreadable (a home directory copied to another machine) makes every relay start exit with `failed to canonicalize KAS server path: <dir>/node_modules/@kiro/agent/dist/server/acp-server.js`, and kiro-cli never unpacks again on its own (issue 33762). `runtime_spawn_entry.spawn` routes a KAS runtime's start (`acp_backend == ACP_BACKEND_KAS`, a declared identity test in `test_harness_parity.py`) through `_spawn_admitted_repairing_kas_extract`; every other harness, Kiro CLI included, starts exactly as before. On a KAS start: when a start fails and `_drain_stderr` latched that line before the first session (`_kas_extract_server_path`, latched whatever `recording_allowed` says, so temporary and incognito sessions are covered; printed only by kiro-cli, so only the relay route), `acp/kas_extract_repair.repair` moves `<version>` to `<data dir>/<version>.kas-broken-<UTC stamp>` (outside `kas/`, whose untracked entries kiro-cli deletes at its next start) under a process lock and the handle revives and starts once more (`_revive_after_failed_start`). No KAS start runs kiro-cli (`acp/kas_route.py`), so on this build the latch stays empty and the repair never runs; it is kept until the Kiro CLI harness and its helpers are removed. It renames only when the path parses to that layout with a real `<version>` name (not empty, `.` or `..`), the `kas` directory resolves to `<kiro-cli data dir>/kas` (`identity_stores.state_db_candidates`; a linked `kas` is refused), `<version>` is a real directory and not a link or junction (`platform_compat_links.is_link_or_junction`), nothing in `<version>` changed in the last `MIN_EXTRACT_AGE_SECS` (60 s, so another process's unpack is left alone), the server path does not resolve, and `agent.kas_repair_kiro_cli_extract` is on (default on, read fail-closed: a raised or degraded config load, or a non-boolean value, does not rename). A `<version>` already gone counts as repaired by a concurrent start. Otherwise, or when the second start fails the same way, the failing start's error propagates with the runtime's `kas_extract_broken_message()` set; the provider's startup-death translation raises it as `AcpKasExtractBroken` (non-retryable, `user_worded`) beside `AcpDelegateLaunchFailed`, and `kas_extract_repair.note_blocked` records the directory so `session_pool`'s fill loop stops respawning a pool whose provider is KAS on the relay route (`agent_sdk.kas_floor_wait.kas_extract_held` -> `warm_pool_held`: `is_kas_backend`, and the last KAS spawn not on the bundle route) until the directory is moved or repaired; pools on other backends keep filling. None of this runs on a start that succeeds, and the warm-pool check reads one module slot unless a broken copy was recorded, so a healthy host makes no extra filesystem call.

**A signed-out backend holds the warm pool.** A pool start that fails with `AcpAuthRequired` would fail the same way on every health sweep until someone signs in, so `session_pool`'s fill loop records it (`agent_sdk.kas_floor_wait.note_warm_pool_start_failed` -> `acp/kiro_signin_hold.note_signed_out`) under the pool provider's backend id, and `warm_pool_start_held` skips the start while that backend's hold runs, alongside `kas_extract_held`. A start on the same backend that gets a session (`providers.acp_runtime_start._start_kiro_runtime`) releases it, so the next sweep after a chat turn on a renewed sign-in fills the pool. With nothing else starting, the hold lapses after 60 s, the pool tries once, and each further failure doubles the hold up to 15 min. The hold is keyed by backend, so one harness's sign-in neither holds nor releases another's pool.

**Setup and the install probe follow the engine.** KAS never runs kiro-cli, so the two places that decide "is KAS usable on this host" ask the engine instead of the binary: `agent_sdk.backend_install._probe_kas` answers `installed` when `installed_bundle()` finds the pinned engine or when this host can run the engine the first spawn will install (`_engine_installable_here`: the platform keys and the glibc floor, no network), and `missing` with the one component `COMPONENT_KAS_BUNDLE` (and `kirocrew kas install` as the install command) only on a host that cannot run it, consulting kiro's resolver on neither path; and `KiroPrerequisiteService.record_independent_backend_setup("kas")` records first-run completion on the same rule, deciding the route through the shared `agent_sdk.kas_bundle.kas_bundle_route()` (its callers pass the configured backend, so the predicate's backend half is already settled there), spawning no `--version` / `acp --help` probe. A host with no kiro-cli at all therefore completes setup and gets its engine when the gateway starts: `acp/kas_engine_startup.ensure_engine_at_startup` (post-bind, off the loop) installs a missing pin through the same single-flight installer whatever `agent.kas_bundle` says, and a failure is logged as an error and held as the install state's `error` while the gateway keeps serving (the engine guarantee, #39623). The first chat retries it. The dashboard's install handler evicts the KAS probe (`forget_probe`) when an install lands, so the Agent Harness row flips without waiting out the probe TTL. With the switch off both checks are unchanged: KAS is kiro-cli's relay and its verdict is a copy of kiro's. **The spec `permissions` block follows the engine.** Crew's auto-approve list reaches KAS's policy engine as the spec's `permissions` block, and the one writer (`agent_materialization/auto_approve._write_derived_permissions`, gate `_spec_permissions_accepted`) writes it only when the program that reads the spec accepts it. KAS runs Crew's own engine, so the engine's version alone decides (`_bundled_engine_accepts_permissions`): `installed_bundle().version` through `kas_pin.engine_spec_permissions_supported`, floor `KAS_SPEC_PERMISSIONS_MIN_ENGINE_VERSION` (0.66.33, the engine release the block was measured against; `test_kas_pin` keeps the floor at or below the pin so a stock install always passes). With no engine installed yet the release's pinned version answers, since the first KAS spawn installs it, so a spec written before that install keeps the operator's deny and ask rules. No harness runs kiro-cli, so an installed kiro-cli is not a reader and never withholds the block. An engine below the floor (one selected through `KIROCREW_KAS_VERSION`) withholds it, and an inherited block is removed. `kirocrew doctor`'s bundle branch (`_report_kas_bundle_spec_permissions`) prints the `auto-approve:` row from the same predicate: written when the installed engine accepts; with no engine installed, the pinned engine's verdict, named as the pin, with no second issue; and withheld with the floor and the remedy when the installed engine is below it.

**Hooks on the bundle route: the same events, in the same shapes.** Kiro Crew's PreToolUse gate (`HookManager.on_tool_call`, reached through `hook_gate_kwargs`) and its SEL tool records are fed by three engine frames -- the `tool_call` update, the `session/request_permission` request and the `tool_call_update` frames through `completed` -- not by the `_kiro/hooks/*` surface, which the handshake announces on neither route: `KasHarness.client_capabilities` is the one `KAS_CLIENT_CAPABILITIES` constant with no route branch, so the engine asks for no hook on either and `kas_wire.hooks_announced()` is false for both. Measured live (2026-10-17) on the pinned 0.66.33 engine spawned by the bundle argv through a gateway with `agent.kas_bundle = true` and `KIROCREW_ACP_RECORD_FRAMES` set, one shell call (`run_command`) produced: a `tool_call` with `kind: execute`, `rawInput.command` and `_meta.kiro.toolOrigin: default`; a `session/request_permission` whose `_meta.kiro` carries `toolId: run_command`, `command`, `consent {capability: shell, resource, askType: implicit, triggeringResource, workspaceRoot}` and `consentRound`, with the four options `accept` / `always-accept` / `reject` / `always-reject`; and `tool_call_update` frames `in_progress`, `in_progress`, `completed` with `rawOutput {output, exitCode, message}`. Key path by key path those are the relay capture's shapes (`test/fixtures/acp_frames/kas/session.jsonl`, 0.63.3 through `kiro-cli acp --agent-engine v3`). Replayed through the same dispatch, both routes hand the gate the same permission event (`harness_tool_id` and trusted `mcp_tool_name` `run_command`, `is_shell`, `shell_classified`, `raw_params_trusted`, the same option ids) and the gate reaches the same decision; on the live run the SEL recorded the call through the dashboard dispatcher as `tool_invocation` `invoked`, `auto_approved`, then `refined` for each update, and the engine ran the command only after Crew answered the request. Nothing was adapted: the bundle route reaches the existing seam unchanged. The capture is `test/fixtures/acp_frames/kas/bundle-tool-path.jsonl` (its `_meta` names the spawn and the id reduction) and `test/test_kas_bundle_hooks_parity.py` pins the parity frame class by frame class, through `hook_gate_kwargs`, and through the gate's decision. Two differences from the 0.63.3 capture are engine-version, not route -- the relay forwards session frames byte for byte, so neither can be the relay's doing: 0.66.33 emitted an engine-internal `tool_call` of `kind: other` with `_meta.kiro.toolId: fetch_cloud_config` before the first prompt (the 0.66.117 capture shows none), and the completed update's `content[].text` is the `rawOutput.message` text rather than the JSON rendering of `rawOutput`; the parsed `tool_result` event has the same fields either way. The agent-spec `postToolUse` matcher is compared with the call's title on both routes, because the finished call names no tool (the same `spec_hooks` warning the relay logs).

**Off-loop answers are bounded.** The off-loop answers — the unroutable-permission
auto-reject, the KAS access-token answer and the MCP sign-in answer
(`_kiro/openExternalUrl`) — can block on stdin `drain()` before writing their
response, so the reader schedules them without blocking stdout demux but keeps a
strong reference in one shared `_answer_tasks` set under `_max_answer_tasks` —
every path contends for the same stdin, so a second per-kind cap would allow the
combined resource total to exceed the bound. The done callback removes completed
tasks. At capacity these answers use a bounded discrimination wait: one
completion admits the pending answer, while no progress within the bound marks
the runtime dead so pending waiters resolve explicitly. The one exception is the
`-32601` answer to an ownerless request: past the cap it takes the counted-drop
path by design, so a flooding backend hangs on its own unanswered request instead
of growing the task set.

**Unroutable frames are counted, not logged per frame.** The reader drops any
frame it cannot route; the drop itself is correct and unchanged, but logging one
`DEBUG` line per dropped frame is a log-retention hazard on a multiplexed
backend. Every frame for a torn-down or not-yet-registered sessionId takes that
branch — including the entire transcript replay of a `session/load` (the queue is
registered after the response, above) — and a backend that keeps streaming after
teardown makes it an unbounded **steady state**, not a burst. Measured on an
operator host: ~60 lines/second sustained for 6+ hours from one gateway PID,
33–59% of every `gateway.log` rotation, which at
`RotatingFileHandler(maxBytes=2MB, backupCount=3)` (`cli_logging.py`) rolled the
diagnostics an incident needed out of the retained 8MB window before they could
be read. So `_reader_loop` funnels every **frame-rate** drop — a between-turn update for
a registered session, a frame whose `sessionId` is not registered, an ownerless
request past the answer cap, and a no-`sessionId` global notification arriving
while zero sessions are registered (sentinel `_DROP_NO_SESSION`) — through
`_note_dropped_frame()`, which also emits the `kirocrew.acp.dropped_frames`
counter (`method_class` label), which tallies `(sessionId, method)` and emits
one `DEBUG` summary carrying the accumulated count at most every
`_DROP_SUMMARY_INTERVAL_SECS` (60s). A turn the engine replays for a
`session/load` still in flight (`_load_replay_frames`, kept for every load: the KAS
resume, the park that precedes a reopen a person waits on, and the KAS MCP
re-injection reload alike) is counted `method_class=replay`
and leaves `unrouted_child_frames` alone: the load drops its own replay by design,
so a KAS reload never reads as a lost update. The count ends with the load,
however it ends, so a turn the engine still replays after a load that timed out or
was cancelled is counted `update`. `require_replay` decides only whether
a load that replayed nothing fails. A replay the engine does not mark
(`_meta.kiro.replay`; kiro-cli marks none) is still counted `update`. The key stays **per session** deliberately:
the decisive signal in the incident was that two *different* session UUIDs were
flooding at once, which a single global tally would hide. The level stays `DEBUG`
— the goal is far fewer lines, not louder ones. The roster-truncation warning above
reuses this counter's shape rather than inventing a second one, and binds its
interval to `_DROP_SUMMARY_INTERVAL_SECS` for the same reason: one value answers
"how often may a suppressed high-frequency condition restate itself in
`gateway.log`", and a second knob is a second throttle to reason about in the same
module. `_reader_loop`'s `finally` flushes both summaries, because the reader is
the only thing that feeds either.

Three properties make the counter safe on the demux hot path: it never awaits
(no timer task to leak — the flush rides the next drop), the map is bounded
(`_DROP_SUMMARY_MAX_KEYS` = 64 distinct keys forces an early flush instead of
growth, and both backend-controlled key halves pass through
`redact_backend_text` — the same redact-whole-or-refuse-by-length policy behind
`_loggable_request_id` — **before** they are capped to
`_DROP_SUMMARY_KEY_MAX_CHARS` = 80, so the retained and later-logged key can
never hold a credential severed at the cut), and the residual count is flushed in the
loop's `finally` on **every** exit (EOF, exhausted oversize-drain budget, cancel,
crash) so a low-rate trickle is reported late rather than swallowed. No lock is
needed: `_reader_loop` is the sole writer (`spawn()` creates exactly one reader
task). The two response-shaped drop branches (non-numeric id, unmatched id) stay
per-frame on purpose — the id is their whole diagnostic value and is distinct per
frame, so aggregating by it would give the counter an unbounded key space while
aggregating without it would discard the only identifying datum; both are also
bounded by the requests this runtime issued, so neither has the after-teardown
steady state.

**An agent file KAS skipped is logged, not dropped.** KAS rescans the agents
directories on every `session/new` and reports each file it cannot load as
`_kiro/customAgent/config_error` `{sessionId, path, reasonCode, error}`. The
report arrives before the `session/new` response, so the session it names is not
registered yet (measured on kiro-cli 3.5.0). The reader hands the frame to
`acp/kas_agent_config_error.py` ahead of session routing, which logs one `WARNING`
per distinct (path, reasonCode, error) per gateway process. Each field passes
through `_loggable_request_id` before it is kept, and the set of reports is bounded
(`_MAX_REPORTED`). A report past the bound gets no row: the first one logs one
`WARNING` naming the cap, and each one is a counted drop like any other unroutable
frame. Below the bound the frame is never a counted drop and reaches no session
queue. The set is process-wide because every runtime reads the same directory and a
runtime starts for most sessions.

**A session-start notice no session reads is not a drop.** kiro-cli sends
`_kiro/governance/state`, `_kiro/sandbox/status`, `_kiro/powers/items_changed`,
`_kiro/steering/documents_changed`, `_kiro/progressive_context/items_changed`,
`_kiro/sessions/changed` and `_kiro/memory/syncStatus` at every `session/new` and
`session/load`, and no session reads them (`classify_notification` skips them; Crew
acts on none of the feature flags in `_kiro/governance/state`). The reader itself
keeps what `_kiro/governance/state` and `_kiro/sandbox/status` say of the sandbox
rule (`note_sandbox_frame`, above) before it drops them. The five that name a
session arrive before it is registered. The two that name none arrive while a fresh
runtime has no registered session (measured on kiro-cli 3.5.0, `_kiro/sandbox/status`
on 3.7.1 and 3.8.1, and `_kiro/progressive_context/items_changed`, twice per start,
on KAS 0.66.179). The reader drops such a frame without `_note_dropped_frame`, so
`dropped_frames{method_class=other}` counts frames Crew lost, not session starts.
The set is `KAS_UNREAD_SESSION_START_NOTICES` in `acp/runtime_frame_accounting.py`.
A registered session still receives these notices, and any other unroutable
`_kiro/*` notice is still counted.

**An oversize stdout line is a dropped frame, not a dead runtime.** A single
JSON-RPC line over the reader's `_STDOUT_BUFFER_LIMIT` (10 MB) used to
`_mark_dead` the runtime, which fails every pending future and poisons every
session queue — so one huge frame ended *every* session multiplexed on that
process mid-turn, surfacing to users as "process exited / chat failure". Both ACP
readers did this on the strength of a claim that asyncio leaves the stream
corrupted after an overrun and every subsequent read also fails. That claim is
false: `StreamReader.readline` repairs the buffer *before* raising `ValueError`
(deleting the oversize line through its terminating newline when one is buffered,
else clearing the buffer) and resumes the transport, as its own docstring states.

So `_reader_loop` reads through `readuntil(b"\n")` and, on `LimitOverrunError`,
hands the line to `_drain_oversize_line()`, which consumes it **entirely, through
its terminating newline**, and discards it — the same consume-prefix-and-retry
drain as `mcp_gateway/backend_routing.py::run_stdout_pump`, where a plain `read(n)` would
eat into the *next* frame. Draining the whole line rather than one prefix at a
time is load-bearing, not tidiness: the unterminated branch's discard boundary is
an arbitrary byte offset (`consumed = len(buffer)`), so surfacing the remainder as
a line hands the parser a byte-slice that can start mid-character. The parse step
skips such a slice: it reads every line through
`kiro_crew.json_line.parse_json_object_line` with replacement decoding, so a line
that is not a JSON object (undecodable bytes, a bare scalar or array, nesting past
the decoder's ceiling, an integer past the int-string digit limit) is dropped with
a debug log and never reaches the loop's crash handler, which would kill every
multiplexed session. Draining through the newline keeps the reader on a frame
boundary, so the next frame parses whole.

A dropped frame can be the reply to an awaited request -- a `session/new` or
`session/load` reply lists every agent in `~/.kiro/agents` with its description
and `welcomeMessage`, so an agent package with very large welcomeMessage text
pushes it over the limit. The drain therefore keeps the line's first
`_OVERSIZE_HEAD_BYTES` and its last `_OVERSIZE_TAIL_BYTES` (neither parsed as a
frame). The envelope `id` is read from the head or, for a result-first or
error-first frame, from the line's closing `,"id":N}`: kiro-cli writes a reply
as `{"jsonrpc":"2.0","result":{...},"id":N}`. When the frame is a reply envelope
(no `"method"`) whose numeric `id` is a pending awaited request, that
request fails at once with `AcpFrameTooLarge`, naming the frame's size and the
limit. It is not `transient`, and the `session/new` and `session/load` arms tag it
`session_start_failed`, so a self-driving caller counts it and backs off as it
does for a stalled start. A routed request (a chat prompt) has no future, so its
session is handed an error reply in the dropped one's place, and the turn ends
instead of waiting forever. The reply carries `data: OVERSIZE_REPLY_DATA`
(`acp/structured_error_data.py`, a module both readers already depend on), which
`transport_errors` shows as its one-sentence message (sizes in MB), so the user
never reads the raw frame; the byte counts stay in the reader's log line. A backend
can send the same marker, so that message still goes through the credential and
exfiltration-URL redaction every formatted error does. `_error_kind_from_frame` (the
structured `errorKind` reader) and `frame_is_unknown_session` (the ACP SDK's
unknown-session answer, read for the `session_unknown` tag) live in the same module,
which keeps `transport_errors.py` under the file-line cap. Without the `AcpFrameTooLarge` fast-fail the caller would instead time out much
later under an unrelated name (a `session/new` timeout reads as slow MCP
servers). A frame whose head or tail names no
pending request keeps the timeout path, and the warning still lists the ids in
flight.

Because this reader is a standalone task with no deadline, an endlessly
unterminated stream still needs a terminal state, so the drain carries a budget of
`_OVERSIZE_DRAIN_MAX_BYTES` (160 MB) and raises `OversizeLineUnrecoverable` past
it, which the loop turns into `_mark_dead`. The budget counts **bytes** and is
scoped to a single drain call — deliberately *not* a count of oversize *frames*,
and needing no cross-iteration state because every call that returns ends on a
frame boundary. A replay of properly terminated but oversize frames therefore
stays survivable frame after frame; a frame counter would reproduce the very
defect this replaces. The liveness oracle cannot substitute for the budget: it
judges by CPU/IO movement, and a garbage-spewing stream moves both, so it would
report `WORKING`.

A pending request whose response was in a dropped frame is not orphaned —
`_send_and_await` wraps every future in `wait_for(timeout=…)`, so the caller gets
a timeout; the warning names the request ids in flight at the drop so that timeout
is attributable. `AcpClient._read_message` takes the same drop-and-continue stance
by returning `None` (joining its blank-line and non-JSON paths) but keeps
`readline` and carries **no** budget: every call there is bounded by the caller's
`timeout` and the callers run their own deadlines, so the worst case is one turn
ending on its deadline rather than unbounded state.

Every session on an `ACP_BACKENDS_ACP_RUNTIME` backend (kiro, KAS, Codex) runs on
`AcpRuntime` + `AcpSessionHandle`: `AcpProvider.start()` (`providers/acp_lifecycle.py`)
branches on `is_acp_runtime_backend` and wraps an `AcpSessionHandle` in
`AcpSessionProvider` — so main chat, dashboard, cron, and subagents all run on
the runtime rather than a per-session `AcpClient`. The Claude backend keeps the
per-session `AcpClient`. Additional consumers:
`AcpRuntime` also powers the `_bg` pool and (when `agent.session_sharing` is on)
the shared parent+subagents runtime. See `providers.md` and `subagent.md`.

**A process exit has a fixed reason format.** `AcpRuntime._exit_reason` reports
`process exited (rc=N)`, and for a signal death names the signal beside it
(`rc=-15 (signal SIGTERM)`, `_rc_phrase`). A stderr line is promoted to the cause
only when `_proven_death_cause` matches a registration-throttle line, the
`no space left on device` signature or the EAGAIN `resource temporarily
unavailable` signature (each of the last two adds its `kirocrew doctor` hint, and
the first wins when both appear);
otherwise the redacted last stderr line goes to DEBUG, and the card keeps its
separate `stderr_tail` field. The cause and the DEBUG line are quoted from
`stderr_tail.join_redacting_wrapped`, as are the throttle cause the shared runtime
publishes (`shown_stderr_line`) and `AcpClient`'s `_registration_throttle_line` and
`_sandbox_init_failure` detail:
a secret the child wrapped across lines has a break inside it, which the joined
redaction cannot see. So the original lines are read with the breaks removed, in
bounded character windows (`_WRAP_WINDOW_CHARS`, sized above the longest token of
a format with a length limit, a signed web token of about 16,000 characters; a
longer run of a format without one is read only inside its windows): around each
break (also from the start of the line it ends, where a run of whole lines can
start, so a secret on such a line has a window starting on it), and as every run
of whole lines that fits one, since text glued onto either end of a secret can
hide it. The windows are counted in characters as each reading
of the credential redaction shows them (as written, without default-ignorable
characters, and past control codes as each of its readers takes them), which also
bounds the cost, so a secret decorated character by character still fits one; a
reading that removes nothing is not read again. A run of whole lines neither starts
nor ends at a line start inside a code that joins the two lines in that reading
(either part of it, read alone, shows text). Each window is read as that
redaction reads its reading: as written by its plan, past control codes and
default-ignorable characters and with its exemptions, and in any other reading by
its rule table alone, so a window finds only what that redaction would mask in the
window's own text, and a span found in a reading is mapped back onto the lines as
that redaction maps it. A
secret the text before a
break already shows whole, up to characters one of that redaction's readings of
control codes reads past in that line, read from its start (each also reads past
default-ignorable characters), is not read past that break (the next line's first
word may only be glued on), and is redacted as the joined text is. That whole
secret counts only when a window that finds it starts on a line no earlier than
every window that finds the wrapped one: a bare label line reads the half key
after it as a whole value. The masks are
written in one rewrite with the credential redaction of the newline-joined text,
in every reading it applies (control codes, default-ignorable characters), so a
mask that covers part of a secret it finds grows to that whole secret and no cut
leaves an unrecognisable tail. Every other
detected secret that crosses or starts at a break is masked in each line it
touches. No mask covers a break except a secret the redaction of the
newline-joined text masks whole (a PEM block), so a signature after the secret
keeps its own line, and two separate secrets never merge their lines' evidence.
Each reader still classifies the text it classified without the join (the
client's throttle reader the lines as written, the others the newline-joined
lines redacted) and publishes from the join's text: the sandbox reader its whole
tail, the others the matched line at the same position (`stderr_tail.shown_line`),
or `STDERR_WITHHELD` when the two texts' line counts differ. Pinned by
`test_exit_reason_quotes_no_half_of_a_key_wrapped_over_two_lines`,
`test_exit_reason_keeps_a_throttle_cause_after_a_bare_label`,
`test_shown_stderr_line_quotes_no_half_of_a_key_wrapped_over_two_lines`,
`test_client_reader_quotes_no_half_of_a_key_wrapped_over_two_lines`,
`test_a_throttle_after_a_bare_label_is_classified_by_both_transports`,
`test_a_key_wrapped_over_two_lines_is_redacted_in_the_shown_tail`,
`test_a_refusal_after_a_bare_label_is_still_corroborated` and the
`join_redacting_wrapped` and `shown_line` tests in
`test/test_acp_stderr_tail_redaction.py`.
The reader's empty-read EOF branch composes that
reason only after waiting for the exit under `_KILL_REAP_TIMEOUT`, because EOF
usually lands before the reap and the reason is the text every pending request
fails with. A status still unread when the wait ends reads `rc=<not reaped>`,
never `rc=None`. A child that keeps running after closing its stdout is
therefore marked dead `_KILL_REAP_TIMEOUT` after the EOF, not at it. Pinned by
`test_observed_exit_retires_registry_entries_once_reaped` and
`test_observed_exit_keeps_tracking_while_the_root_still_runs` in
`test/test_acp_runtime_death.py`.
A death that ends the `initialize` handshake gets more than that reason, because
its error text is all the start's card shows. `_initialize_handshake` catches the
`AcpRuntimeDead`, settles the stderr drain (`settle_stderr`), waits for the exit
under `_KILL_REAP_TIMEOUT`, and appends `during initialize [returncode=<rc>]
stderr_tail: <tail>` to the same exception (`_name_initialize_death`), logging
the same line at WARNING. The tail is the last five lines through
`safe_stderr_tail`; a restricted session shows `<not retained>`. Pinned by
`test/test_acp_runtime_initialize_death.py` with a real child that exits 3 after
writing stderr.
`AcpClient`, which starts one process per session for every adapter, ends the same
death as a start that cannot run rather than a lost connection. When the child
exits during the scope admission wait (`_admit_scope`'s `AcpProcessDied`, below),
the `initialize` write meets a closed pipe, or the read of its answer reaches the
end of stdout, and the child has exited on its own, `_initialize_session` settles the
stderr drain and raises a non-transient `AcpError`: `the agent exited during
initialize (code=<rc>) — <tail>`, the signal origin and the tail spelled as the EOF
branch's `ACP process exited` detail. An `AcpProcessDied` whose child is not yet
reaped (the write met the closed pipe first) waits up to `_INIT_EXIT_REAP_SECS` for
the reap. The error it raises is not an `AcpProcessDied`, and
`llm_helpers.acp_error_is_pipe_death` reads no non-transient error as a death, so
the chat shows it once on an error card instead of re-queuing behind "Connection
lost — retrying…"; `ensure_ready` still starts one fresh process first. An error
frame with a JSON-RPC code, a kill this client sent (`_kill_sent`), a scope admission
timeout and a pipe that broke with the child still running keep their error.
Pinned by `test/test_acp_client_initialize_death.py` with real children, and for
the admission exit by `test_acp_client_scope_admission.py`.
A child that answers `initialize` and then exits before `session/new`, `session/load`
or `session/resume` answers ends the start the same way, through the same check
(`client_start._start_exit_error`), with the stage named: `the agent exited during
session/new (code=<rc>) — <tail>`. A restore whose child exited raises it at once
instead of falling back to `session/new`, which that child cannot answer. An error
frame the harness answers there keeps its error. Pinned by
`test/test_acp_client_session_new_death.py`.

<a id="scope-admission"></a>**Scope admission is a startup stage of its own.** On a
host with cgroup delegation the runtime's argv starts with `systemd-run --user
--scope`. systemd-run asks the user systemd manager for the transient
`kirocrew-rt-<token>.scope`, waits until the manager has moved its own pid into
it, and then execs the next layer (`env`, `bwrap` or the agent) in the same pid.
Until the manager has moved the pid, no agent exists. `_spawn_admitted` therefore
waits for that move before it sends `initialize` (`_admit_scope`, with the wait,
budget, log and message helpers in `src/kiro_crew/acp/scope_admission.py`). The
wait reads `/proc/<pid>/cgroup` every 50 ms until the unit name is a component of
the pid's cgroup path. It does not use the process name. The pid first runs the
rlimit spawn shim, a Python interpreter that execs systemd-run, and the layer
after systemd-run can be Python as well, so no name marks the move.
It runs only when `_scope_unit` is set, inside the failed-start guard, after the
stderr drain, the reader and the exit watcher have started.

One cold-start window of `_INITIALIZE_TIMEOUT` (90 s) covers admission and
`initialize`, so the startup watchdog arithmetic does not change. Admission can
use `_SCOPE_ADMISSION_TIMEOUT`, which is the window less the reserve
`_SCOPE_ADMISSION_RESERVE` (30 s). `_admit_scope` returns the `initialize`
budget: the rest of the window, and never less than that reserve. A spawn with
no scope keeps the whole window. On a healthy host admission takes milliseconds,
and `initialize` keeps about 90 s. These errors end the stage, and neither
writes anything to the agent's stdin:

- A bound that passes with the pid still outside its scope raises
  `AcpScopeAdmissionTimeout`. It is `transient = False`, because each retry
  asks a slow manager for one more transient unit. Its text names the unit and
  the pid and tells the operator to count the manager's failed units. A
  sub-agent start on a companion runtime ends its attempt on it and starts no
  dedicated process in its place (subagent.md § Session sharing).
- An exit seen during the wait raises an `AcpRuntimeDead`, so every caller
  that respawns on a death keeps doing so. The wait reads every 50 ms, so it
  knows only that no read found the pid in its scope: the manager can move it,
  and the next layer exit, between two reads.
  The text says no more than that. It names `stage=scope_admission`, `reads`
  (the reads that found the pid outside its scope, `0` when none ran), the pid,
  the unit, the return code and the stderr tail, which names the layer that
  failed. `scope_admission.exit_evidence` waits for the tail and the exit status
  the same way as for an `initialize` death, and publishes the tail only through
  `safe_stderr_tail` (`scope_admission.published_stderr_tail`).
- An exit during the wait while the user manager is not up is a scope that could
  not be made, so the agent never ran. On that exit `_admit_scope` reads
  `systemctl --user is-system-running` once (`user_manager_exit.manager_unavailable`):
  any word but `running` or `degraded`, or none (no bus), marks the death
  `scope_start_refused = True` (`AcpRuntimeDead` on the runtime, `AcpProcessDied`
  on the client). The decision reads no stderr, so it holds for an incognito or
  temporary session too, and for every way systemd-run words it: how far the
  manager's exit got decides whether it prints a transaction refused as
  `destructive`, `Failed to connect to bus: <errno>`, or a cancelled job. A scope
  refused by a manager that is up (a bad property, a cgroup limit, a policy) is
  not marked, and fails as before. The commonest cause is a manager whose exit is
  running or just ended (the account's last logout with linger off, a restart of
  `user@<uid>.service`), and a killed chat's recovery respawns inside that
  window. `acp/user_manager_exit.py` owns the retry.
  `spawn_riding_out_manager_exit`, which `_spawn_admitted_rederiving_once` calls
  for each attempt, runs `settle` and starts once more after
  `_revive_after_failed_start`. A second refusal propagates with the sandbox's
  own sentence for a user manager that is not running appended
  (`sandbox_cgroup._CGROUP_LINGER_REMEDY`, which names `loginctl enable-linger`),
  and so does a
  refusal on a remote-workspace handle, whose relay the failed start closed. The
  KAS engine retries do not count a refused scope as an engine failure
  (`runtime_spawn_entry._engine_start_failure`), so it never moves a chat off the
  engine. `settle` waits
  while `systemctl --user is-system-running` says `stopping`, it reads it again
  every 0.25 s, for at most `SETTLE_BOUND_S` (30 s). Whatever it read, it then expires the cgroup
  probe's cached answer (`sandbox_cgroup.expire_cgroup_scope_probe`), because the
  dead manager's socket files can outlive it and look live to every stat. The respawn reads the probe afresh: under the next manager it is
  scoped, and with no manager it goes unscoped, the probe's existing fallback
  with its SECURITY log line. `AcpClient.ensure_ready` already retries a start
  once. When the first attempt's death is marked `scope_start_refused`, it awaits
  `settle` before that retry. With Shared Crew's `dashboard.shared_crew.hard_limits`
  on (read fresh by `shared_crew.containment.hard_limits_on`; an unreadable config
  counts as on), `settle` raises `ContainmentUnavailable` before it waits, so hard
  mode never retries a refused start: the next manager may lack the Crew and
  per-person slice limits, and nothing re-applies them. `launch.launch` also refuses
  an argv that `cgroup_scope_argv` returned without a scope in hard mode, before any
  process exists, for every start. Pinned by `test/test_acp_user_manager_exit.py`,
  `test/test_acp_client_scope_admission.py` and `test/test_acp_launch_goldens.py`.

`AcpClient` runs the same stage on its own spawn path. `_spawn` names the scope
`kirocrew-cl-<process instance>.scope` (`scope_unit_name` and `name_scope_unit`
with `_CLIENT_SCOPE_UNIT_PREFIX`), and keeps the unit systemd received in
`_scope_unit`. The prefix is not the runtime's, so the readers of `kirocrew-rt-*`
scopes (`session_scope_reap.kept_scopes`, `containment.populated_scopes`) do not
count a client process. The token is the client's `process_instance`, and the
client writes it to the child's environment as `KIROCREW_SPAWN_INSTANCE` (with
`KIROCREW_SPAWN_HOME`) through `LaunchRequest.env_after_marker`, as the runtime
does. A client child therefore carries its own client's token, not one it
inherited. That is what lets `runtime_reconcile`'s live-owner condition anchor a
harness an agent starts from a client session's shell tool to the recorded client
root; without it the harness read as unowned and was reclaimed while the session
was still serving. A client can run under a runtime-stamped parent (a
`kirocrew chat` started from an agent's shell builds its providers in that
process), but replacing the inherited token removes nothing the outer runtime's
teardown reached: the client spawn is `start_new_session=True` on POSIX, so its
children lead their own process group, and the vouched group path signals only
members of the runtime's own group. Both `initialize` sites call
`_admit_scope` before they write the request: `_initialize_session` and the
entitlement probe's `_entitlement_probe_answer`. The client's window is
`_INIT_TIMEOUT` (240 s) with the same 30 s reserve, so admission can use 210 s
(`client_timeouts._SCOPE_ADMISSION_TIMEOUT`). The process's own return code marks
an exit, so the exit status is already read when the wait sees it. The errors are
the client's own:

- A timeout raises `AcpScopeNotAdmitted` (`src/kiro_crew/acp/scope_not_admitted.py`),
  an `AcpError` with `transient` fixed `False` and the same text as
  `AcpScopeAdmissionTimeout`. `ensure_ready` ends the
  start without its one retry, with startup outcome `scope_admission_timeout`.
- An exit raises `AcpProcessDied` with the same text as the runtime's death.
  `_initialize_session` turns it into the same non-transient `the agent exited
  during initialize (code=<rc>) — <tail>` error as a death during `initialize`
  (the admission death is its cause), and `ensure_ready` handles it as it handles
  that death: it reads the stderr for a known start failure, then retries once.

The client's `scope_admission` record logs under `kiro_crew.acp.client`. A start
that ends in the stage goes through `ensure_ready`'s failed-start cleanup, and
`_probe_advertised_models` shuts down a probe process that ends there.

A `/proc` read that cannot run counts as admitted, so the spawn goes on to
`initialize` as it did before the stage. That covers a permission error and a
file that does not parse at once, a pid that procfs does not list (no procfs, or
one for another pid namespace) after 2 s with no exit, and a read still waiting
for a worker thread when the bound passes. Each outcome logs one
`acp_startup_stage stage=scope_admission outcome=admitted|timeout|exited
duration_ms=... budget_s=... pid=... scope=...` line. An exit adds
`reads=... returncode=...`, and a `/proc` read that cannot run adds
`proc_check=unavailable reason=...`. An admission logs at INFO,
or at WARNING when it took more than 5 s. A timeout and an exit log at WARNING.
Pinned by `test/test_acp_scope_admission.py` and, for `AcpClient`,
`test/test_acp_client_scope_admission.py`.

**Death-log severity is a contract: expected teardowns are INFO, genuine deaths
are WARNING.** `_mark_dead(reason, *, expected=False)` logs the single
`AcpRuntime dead (PID …) [returncode=…] stderr_tail: …` line at INFO when the
death is a deliberate teardown and at WARNING otherwise; the flag changes
severity only — futures still fail with `AcpRuntimeDead`, queues are still
poisoned. `kill(*, expected=False)` plumbs it through, and both defaults are
fail-safe (WARNING), so `initialize()`'s failed-handshake cleanup and any
call site that does not opt in warns. A call site passes `expected=True` when the
death is deliberate: the deliberate teardowns of a healthy runtime (session
shutdown via `AcpSessionProvider`, `_bg`/subagent runtime recycling and shutdown),
and cleanup kills that have already logged their own
cause, such as `AcpProvider`'s failed-session-setup kill, which emits a WARNING
naming the setup failure before it kills. This list is illustrative, not closed. `_mark_dead` refuses the downgrade when the process already
exited on its own (`returncode` set), so a replacement path reaping a death
the reader loop has not yet marked keeps the WARNING whenever the exit has
already been observed — best-effort: an exit the child watcher has not yet
recorded can still take the INFO path in that narrow window. The warm-pool
health sweep and the claim path (`_drain_and_claim`) follow the same rule: a
TTL recycle of a healthy provider logs at INFO, while a provider found dead —
in a TTL branch or a dead-provider branch — stays WARNING. Note the default
`agent.log_level` is WARNING, so expected teardowns are absent from
`gateway.log` unless the operator raises verbosity; that silence is the point
of the split.

**The death line is written before the signal, so its exit status is filled in
afterwards — on BOTH teardown branches.** A kill marks the death while the child
is still running, so the retained summary carries `[returncode=<not reaped>]`
rather than a bare `returncode=None`. `_note_reaped_after_kill` replaces the
placeholder once the reap has completed and the handle is still held, and logs one
line at the death's own severity. It is called from the POSIX ladder AND from the
Windows owned-handle drain, which returns from `_kill_inner` on its own and so
cannot inherit the ladder's call — a status recorded on one platform only is a
gap the other platform's operator pays for, since the summary outlives the log and
rides `AcpProcessDied` into a turn's error and a cron's `last_error`. The
amendment is silent when the status is still unknown: a POSIX pair of timed-out
waits, or a Windows drain that raised because it could not confirm every member's
exit, both leave `<not reaped>` standing, which is then true.

Pinned on every platform rather than on the Windows shards alone
(`test_the_windows_branch_amends_the_summary_too`,
`test_an_unconfirmed_windows_drain_leaves_the_placeholder` in
`test/test_acp_runtime_death.py`, which force the branch through
`platform_compat.IS_WINDOWS`): a branch one CI lane reaches is a branch whose loss
is invisible in every other lane. The shared kill test double drains the Windows
tree by awaiting `process.wait()` for the same reason the real
`terminate_windows_asyncio_tree` does — that await is what populates `returncode`,
so a double returning without it would report the placeholder on Windows and hide
the amendment behind its own unfaithfulness.

**An exit the reader OBSERVES retires the registry entries too, once it is
confirmed.** `_kill_inner` drops the root's `kiro_pids.txt` /
`kiro_session_pids.txt` lines after its own reap. A root killed from outside — an
OOM kill, a `pkill`, an operator — reaches no kill: the reader loop hits EOF,
`_mark_dead` unshields the pid in memory, and the two lines used to stand until
the periodic sweep's next tick, bounded only by
`SessionCleanup.MAX_TICK_INTERVAL_SECS` (measured on the nightly leak gate: a
SIGKILLed background runtime stayed tracked for 293s). Both observed-EOF returns
of the reader — the empty read, and `IncompleteReadError` while draining an
oversize line — now call `_retire_tracking_after_exit`, which waits for the exit
under the kill path's `_KILL_REAP_TIMEOUT`, amends a death summary marked before
the reap (the oversize-line return, or an empty read whose own wait timed out)
with the measured code (logged as `reaped after an observed exit`, a literal template
distinct from the kill path's `reaped after kill`, because a log line that says
"killed" must name who killed), re-probes `pid_exists`, and retires the ROOT's
lines off the loop (`asyncio.to_thread`, since the untrack takes the file locks
the sweep contends for). On Windows a sweep ends only the descendants a line names,
so the confirmed exit drains the root's exact-handle tree and its Job instead, which
retires the root's lines under its pin
([platform-compat](../common/platform-compat.md#windows-session-tree-teardown)).
EOF is not the only confirmed-exit observer: the
`_exit_watch_loop` task — started beside the reader at spawn and cancelled beside
it in teardown — polls the root's own `process.returncode` and calls the same
`_retire_tracking_after_exit` on the exit. It polls rather than awaiting
`process.wait()` for a load-bearing reason: `wait()`'s waiters are woken only
from the event loop's `_call_connection_lost`, after every pipe transport
disconnects, so a descendant holding stdout open parks `wait()` exactly as long
as it parks the reader — awaiting it would make the watcher inert for the very
case it exists to catch. `returncode` is set by `_process_exited` (the
SIGCHLD/`waitpid` path) the instant the root is reaped, independent of the pipes,
so the poll sees the exit regardless of the still-open stdout.
It covers the case EOF cannot: a
descendant that inherited the root's stdout write end holds that pipe open after
the root dies, so the reader parked on `readuntil` never sees EOF and the death
would otherwise stay invisible until the survivor exits or idle expiry force-reaps
(~1h). It keys on a non-`None` returncode, never on a closed pipe, so the "closed
stdout is NOT an exit" contract holds; `_mark_dead` is idempotent. Before the mark the
watcher drains the final frames in bounded slices: it sleeps `_EXIT_DRAIN_GRACE`
(0.05 s) at a time for at most `_EXIT_DRAIN_MAX` (1 s), continuing while the reader
keeps stamping activity or holds buffered input, so a completed turn's last
response is routed and a same-instant EOF drives the reader's path first, so the two
observers never double-retire. The write is bound to the PROCESS, not the number: the
reader has no process left to re-check, and the freed number can be handed to a
replacement root this gateway just tracked before the write lands, so
`session_pid._untrack_root_by_identity(pid, start_token)` removes, under the
session file's lock, only the line equal to `<gw>:<pid>:<start_token>` where the
token is the one `AcpRuntime` read at spawn (`_spawn_start_token`); a different
or absent token, or no token to compare, touches nothing. The bare
`kiro_pids.txt` line carries no identity, and a successor handed the number may
have no session line of its own yet (its spawn has appended the bare line and not
reached the session write), so the session file cannot say whether the number has
a new holder — the kernel can: `_untrack_pid_if_dead` probes `pid_exists` INSIDE
`_pid_file_lock`, the lock `_track_pid` appends under, and removes the bare line
only when the number is dead at that moment. A live holder keeps it: it cannot be
mid-append while the probe holds the lock, so its bare line is either already
there or is the one its own `_track_pid` writes next, and the sweep prunes any
dead bare line within its tick. `pid_exists` treats EPERM as alive. The two
per-file locks are taken in turn, never nested, and no lock spans the pair. The
call reports whether every write it owed committed — a refused `kiro_pids.txt`
rewrite is reported as `False`, not as a clean retirement. Every other doubt
retains too: a closed stdout is not an exit (a backend can close its pipe and
keep running), a wait that times out or a pid that still answers keeps the lines,
and an untrack that raises is logged at debug like the kill path's. Descendant
lines are deliberately left alone — a child that outlived the root is reparented
and still running, and its own `kiro_pids.txt` line is what the sweep reaps it
by. Pinned by `test_observed_exit_retires_registry_entries_once_reaped`,
`test_observed_exit_keeps_tracking_while_the_root_still_runs` and
`test_eof_inside_an_oversize_line_retires_the_same_way` in
`test/test_acp_runtime_death.py`, and by the `_untrack_root_by_identity` cases in
`test/test_pid_lifecycle.py`.

**Every writer of a root's registry lines is bound to the identity read at
spawn.** Both spawn paths (`AcpRuntime._spawn_admitted`, `AcpClient._spawn`) read
`_pid_start_token` ONCE, keep it as `_spawn_start_token`, and hand it to
`_track_session_pid(pid, start_token)`, so the line written and the line later
compared are one read of the identity rather than two — two probes of one number
are two reads that can disagree once the number changes hands. `_track_session_pid`
keeps ONE line per `gw:pid` number: the exact entry already present is a re-track
and is left alone; a line under the same number carrying a DIFFERENT token is a
predecessor's — the caller is recording the process that holds the number NOW, so
whatever that line named has exited — and it is REPLACED rather than kept (a kept
stale line is the hole identity-bound retirement fell through: the successor never
got a line, so nothing about it was ever in the file); a token-less write never
replaces a tokened line, since it has no identity to offer; a refused replacement
raises, like a refused append, because a live root recorded nowhere is the one
unrecoverable direction. The kill paths retire by identity too: `_kill_inner` and
`AcpClient._reset_state` call `_untrack_root_by_identity(pid, _spawn_start_token)`
after their reap — "confirmed dead" is a fact about the process, not about its
number, which a root spawned since can already hold, and the prefix-matched
untrack they used before took the successor's lines with it. When identity
retirement finds no line of ours (spawn's append failed, or a successor already
replaced it) the bare line goes through `_untrack_pid_if_dead`, never by number
alone; a root whose identity could not be read at spawn has no token to compare
and keeps the prefix-matched untrack it always had. Before replacing another
line, `_track_session_pid` re-reads the number's identity under the lock and
writes only while it still names the process the token belongs to: a LATE tracker
— one running after its own root died and the number was handed on — would
otherwise take the live successor's only record for a stale predecessor's; the
re-read is an occupancy check, never the source of what is written. `AcpRuntime`
now runs its tracking pair off the loop in one executor hop, as `AcpClient._spawn`
does: each tracker takes an exclusive file lock and, on a recycled number, now
rewrites the file under it. The hop is an await between the method's two reap
guards, so its own guard first WAITS for the worker (an append landing after the
reap has untracked the pid would resurrect a line for a dead, recyclable number),
then reaps, then lets the cancellation through — and both steps run as one task
the guard only waits on behind `asyncio.shield`, absorbing a repeated `cancel()`
(a newer slot signal, then a slot deletion, both target the same eager-spawn task)
until the reap has settled, so being cancelled twice cannot skip it. Pinned by the `_track_session_pid` cases in
`test/test_pid_lifecycle.py` and `test/test_pid_lifecycle_tracking_integrity.py`,
`test_reset_state_retires_by_identity_when_a_spawn_token_is_held` in
`test/test_pid_lifecycle_teardown.py`, `TestAcpRuntimePidTracking` in
`test/test_acp_runtime_death.py`, and `TestRuntimeRootTrackingOffLoop` in
`test/test_acp_spawn_offload.py`.

### Codex under Crew's OS sandbox

Crew keeps its mandatory credential mask around the adapter. On macOS and Linux,
`CodexHarness.apply_spawn_env` sets two things together, or neither:
`CODEX_ACP_EXTERNAL_SANDBOX=true`, so the adapter offers `mode=external-sandbox`, and
`features.unified_exec_tty: false` in `CODEX_CONFIG`, so Codex opens no terminal
session. It sets them when codex-acp's own `package.json` says 2.17.0 or later
(`_has_external_sandbox`), `agent.codex_external_sandbox` is on (off by default), and
the operator set neither `CODEX_CONFIG` (no place for the switch) nor `CODEX_PATH` (a
Codex that may not know it). Otherwise it removes the flag, an operator's own included, so the mode is never
offered without the switch.

When `session/new` (or the restore) advertises the mode AND the setting is on
(`codex_external_sandbox_enabled`, which reads off when a part of the config that can
hold the setting was not read), both drivers write that value
(`ACP_BACKEND_PREFERRED_PERMISSION_CONFIG`, `permission_value_for`). Otherwise the
session gets `mode=read-only`, the required floor; a session that offers neither is
refused. There is no fallback to full access. The setting is in the shared-process key
(`codex_external_sandbox`), so a new chat never joins a process that started with the
other value. It is also read again for each session: once it is off, a new session on a
running process gets `read-only`, without terminals.

A change of the setting replaces the Codex processes that wait for a new session
(`SessionManager._FACTORY_CONFIG_PATHS`): warm spares are discarded, and the shared
background runtime is parked while its sessions finish (`retire_for_spawn_change`, see
[session](session.md)). A process that already has an owner keeps the value it started
with until it ends: an open chat, a companion runtime that already hosts a chat's
sub-agents, a task run, a workflow's pooled workers, a persistent cron session and the
heartbeat session. A new session on such a process (an edit that restarts the chat in
place, one more sub-agent) gets `read-only` whichever way the setting changed. A chat
whose process ended resumes on a new one with the new value.
Codex has no `ACP_BACKEND_FORBIDDEN_MODES` row, so none of the checks that call
`session_config_drift_issue` (the read-back after Crew's write, the mid-session
tripwire and the check before each prompt) reads its `mode`. A backend that gets a
row must have every value `permission_value_for` can write read back as no drift;
`test_every_value_crew_writes_reads_back_as_no_drift` in
`test/test_acp_copilot_backend.py` fails otherwise.

The adapter mode uses Codex's `externalSandbox` policy with `untrusted` approvals
and the user reviewer. Commands and patches reach Crew's permission gate, plain reads
included (measured with codex-acp 2.17.0 and Codex 0.179.0). Text typed into an approved
terminal session does not, which is why the switch goes with the mode. A command that a
rule saved in Codex allows runs with no ask, in either mode. In either mode a command
that runs can read every file Codex reads, including `~/.codex/auth.json`
(`adapter_own_leaves`), so the user docs advise against Trust mode in codex chats. Crew
owns the filesystem and network boundary in this mode; it does not claim Codex's
read-only filesystem or network-disabled view. Commands remain subject to the host's OS
isolation, including credential masks, read-only ceilings and the namespace escape
filter. No system sysctl or filter is relaxed.

This avoids the Linux bubblewrap failure (`Failed to make /` private to the new mount
namespace): the outer namespace launcher's seccomp filter deliberately denies mount
and unshare. It also avoids nesting Seatbelt on macOS. The env opt-in alone does
not grant a sandbox waiver: the existing mask preflight and OS wrap still apply.

While the session does not write `external-sandbox` (the adapter does not offer
it, or the setting is off), a new codex chat shows one notice row of three sentences: shell
commands fail until Codex asks to run them outside its own sandbox, a command that runs can
read `~/.codex/auth.json` and Trust mode is best avoided, and the step that this session
lacks (update codex-acp, turn the setting on, or the troubleshooting guide when neither is
missing; no step on Windows). The row comes from
`KNOWN_LIMITATIONS` in `agent_sdk/backends_routing.py`: plain data per harness
(the config value whose absence from the write is the condition, the message, the
setting, the adapter package, the first fixed release), read by
`known_limitation_issue` against the value `permission_value_for` writes. Tests:
`test/test_codex_known_limitation_notice.py`, `test/test_codex_external_sandbox.py`,
`test/test_codex_external_sandbox_change.py`.
`test/test_codex_nested_sandbox_probe.py` runs the real codex-acp and Codex through all
of it, on macOS in its own workflow.

### Codex MCP result envelopes

The parser extracts `rawOutput.result.content` text from successful Codex MCP
results before session-directive decoding. In the shared parser
(`_build_tool_result_event`), a result whose `content` is only images, there or
in kiro-cli's `rawOutput.items[].Json`, shows no output: the images are the
model's to see, so their base64 is not serialised for the row, the redactor or
the hook copy. Call identity and raw arguments stay
on the native MCP call, including calls issued through `functions.exec`. A
result wrapper is not an identity source. The session consumer binds fallback
delivery to the identified tool's arguments and the requesting session/turn.

The Codex spawn environment sets `DISABLE_MCP_CONFIG_FILTERING=true` so the
adapter honors the session's MCP overrides even when a global configuration
contains the same server name. This applies to both create and load; it changes
configuration precedence, not authentication or the sandbox's credential mask.
codex merges such an override into the `config.toml` entry key by key, so an
element whose name the user's `config.toml` defines with the other transport
(`command` against `url`) would fail the whole session start. Each create and
load re-reads that file and leaves such an element out of the array with a
warning naming it and both transports (`drop_config_transport_clashes`). A Kiro
Crew server (`mcp_cleanup.KIROCREW_BIN_MCP_SERVERS`) is never left out, and a
project's `.codex/config.toml` is not read, so a clash there still fails the
start.

The Codex spawn environment also sets `CODEX_SQLITE_HOME`, so concurrent
`codex app-server` processes (Codex Desktop and each Crew runtime) do not share
one set of SQLite databases and fail new sessions with `database is locked`. The
harness names the need (`SpawnPlan.private_state_env`) and the runtime points the
variable at a scratch allocation of its own (`<data home>/scratch/<token>`), made before
the sandbox wrap and mounted as a private window of that process alone. The
runtime keeps it in `_private_state_dir`, and `AcpRuntime.kill` deletes it once
that kill confirms the tree dead (`_process_tree_confirmed_dead`): the last step
of the kill's `try` block runs `agent_scratch.sweep_dead_scratch(only=<name>)`
off the loop, the sweep's one-directory mode with the same checks (owner groups
dead, the Linux live-user read, a linked or garbled marker kept, a repository
quarantined, a partial delete writing the owner back) and no idle wait, logging
any failure at DEBUG. A refused kill, a raised one (a Windows drain pending), a
kill with survivors and a death no kill reaps leave it to the hourly
`agent_scratch.sweep_dead_scratch`, which reclaims it once the process is dead.
Each index can be gigabytes, and a host restarting runtimes on `initialize`
timeouts otherwise piles up an hour of dead ones. No new tree, lock or
slot exists. It is not the process's own scratch directory (the one
`TMPDIR` names): when the process starts a session tree, that directory is the
tree's work directory, and every subagent, companion runtime and successor
spawned for its sessions mounts it writable. Only the databases move: config,
auth and the thread
rollouts stay in `CODEX_HOME`, and a thread resumes from its rollout (measured on
codex 0.159), so `spawn_continue` works across runtimes. A value the operator
set, or one a cron or workflow `extra_env` carries, reaches the child as set.
Without a private-state directory nothing is set and one warning is logged: the
child gets codex's shared default rather than a refused spawn.

The private-state directory lives and dies with its process, so each new chat,
resume, subagent, cron run and knowledge worker that starts Codex begins on an
empty database home. Left empty,
codex rebuilds its index from the rollouts in `CODEX_HOME`, and that cost scales
with the user's Codex history: about 60 s and 400 MB per runtime at 3,200 threads
on codex 0.159, and past the 90 s `initialize` timeout at about 17,000 rollouts,
where every retry restarts the same rebuild. So the harness also names a seed
(`SpawnPlan.private_state_seed`, `acp/codex_sqlite.py`), which the runtime calls
on the spawn worker before the child exists, once that directory is allocated
and only when nobody chose a location for the variable. It copies
`CODEX_HOME/state_5.sqlite` into it with SQLite's online backup (committed WAL
pages included, the source left unchanged) only when that index reports
`backfill_state.status = 'complete'`, inside a 10 s budget, through a staging file
renamed into place.
A read-only open of a WAL database must create its `-shm` file, which a Codex
home the gateway may read but not write refuses. The seed then uses the
snapshot code's immutable stand-in read (`snapshot._immutable_read_may_stand_in`,
`_hold_reader_lock`, `_refuse_if_changed_since`; see `snapshot_archive.py`), so
both paths make one decision: an immutable read only for a refusal coded
`SQLITE_READONLY`, `SQLITE_CANTOPEN` or `SQLITE_PERM` with no `-wal` or
`-journal` beside the file, under an SQLite reader lock (POSIX only), and the copy
kept only if the source did not change meanwhile. Any refusal there means a cold
start.
Only the state index is copied, never credentials or the log database, and each
runtime still owns its own copy. A missing, incomplete or unreadable source, an
existing destination, or any copy error leaves the directory as it was, and codex
falls back to its cold initialization. An operator who sets `CODEX_SQLITE_HOME`
in the gateway's own environment (for a systemd user unit,
`Environment=CODEX_SQLITE_HOME=%h/.codex` in a drop-in) gets the shared index
with no seed, and gives up the isolation from other `codex app-server`
processes that this section exists for.

### Codex: a disposable session's rollout

`codex app-server` writes one rollout per thread under `CODEX_HOME`:
`sessions/YYYY/MM/DD/rollout-YYYY-MM-DDTHH-MM-SS-<thread id>.jsonl`, with the
local creation time in the name. Two other names hold the same text. The
`local_thread_store_compression` feature rewrites an idle rollout in place as
`.jsonl.zst`. `thread/archive` moves the file to `archived_sessions/<same name>`.
codex-acp 2.3.0 answers `session/delete` with that archive for a client that does
not declare the AIR `sessionIndex` capability, so no ACP verb removes the text.
All three names were observed on codex 0.164.0.

Crew deletes every rollout file for the thread id in both trees wherever it
deletes the kiro-cli replay log (`agent_sdk/codex_transcripts.py`,
`delete_codex_session_files`):

- the shutdown of an incognito or temporary chat, and every other caller of
  `AcpProvider.cleanup_session` (`providers/acp_lifecycle.py`, on
  `is_codex_backend`, off the loop);
- every caller of `AcpSessionProvider.cleanup_session`, such as the crewmate
  lessons draft (`acp/session_handle_lifecycle.py`, `delete_native_record`, through
  the same `TeardownPolicy.delete_disposable_record` with the runtime's `extra_env`),
  and `SessionManager.release(key, cleanup=True)` through `_safe_cleanup` for a key
  that cannot be continued. That call deletes the record whatever the memory mode,
  as kiro-cli's unlink does, since nothing can load the key again. On KAS the same
  call schedules the delete due now in `released_sessions` and closes the session if
  the runtime still holds it, rather than sending `_kiro/session/delete` there: that
  delete reads the engine's whole session store before it answers, which on a large
  store outlasts the teardown bound on a process its owner is about to end. The sweep
  deletes it. That holds only where this process's sweep serves KAS
  (`released_sessions.sweeps`, set by each cleanup tick from `agent.acp_backend`): on a
  gateway whose main backend is another one, before the first tick, in a sandboxed
  process (its `released-sessions/` is masked), or when the entry cannot be stored, the
  delete is sent on the session's runtime, and one that fails is scheduled. A KAS `AcpProvider.cleanup_session` hands the call
  to the `AcpSessionProvider` its runtime start put in `_client`, so a provider
  `get_or_create` hands out unshared takes the same path after its shutdown.
  `AcpProvider.shutdown` does not make that call on KAS: a non-persistent session
  that owns its runtime has already had it made (its delete is stored due now for the
  sweep and then the runtime is killed, so no delete is cut off mid-scan; a process the
  sandbox launched, or one whose entry cannot be stored, sends it from `destroy` before
  the kill; on a gateway whose sweep has run and serves another main backend
  (`released_sessions.swept_elsewhere`), the delete is also sent before the kill and
  the stored entry is dropped once it is answered, so only a delete that fails (one
  that outlasts the teardown bound on a large store) or is cancelled leaves an entry
  waiting for KAS to be selected again; before the first tick, or in a process with
  no cleanup loop, only the entry is stored), and a persistent one keeps its record;
- the subagent tombstone prune and `spawn_release`
  (`subagent_persistence._cleanup_session_files_sync` for `PROVIDER_LABEL_CODEX`);
- the teardown of a session handle on the shared runtime
  (`AcpSessionHandle._cleanup_transcript`, `acp/session_handle_lifecycle.py`), for
  an incognito or temporary session and for Crew's own background one-liner on the
  shared `_bg` runtime (a title, suggestion, folder name or summary: the handle
  `create_session(bg_runtime_start=True)` marks `crew_background`). That covers a
  subagent of an incognito or temporary chat, which never reaches
  `AcpProvider.cleanup_session`; a start that times out (the `StartCollector`'s
  late teardown) or fails after `session/new` answered (`create_session`'s
  `terminate_session` arm) is torn down without this delete. `new_conversation` refuses codex
  before it opens anything (`close_leaves_mcp_servers`), so no codex reset
  reaches this teardown. Every other persistent session keeps its rollout, a
  person's chat and a sub-agent reaped without `keep_transcript` included,
  because `session/load` replays it. The handle asks the harness rather than the backend
  id: `CodexHarness.teardown` names the delete in
  `TeardownPolicy.delete_disposable_record`, and every other harness leaves it
  `None` and keeps the kiro-cli transcript sweep.

The root is the `CODEX_HOME` the child ran with, else `~/.codex`. The child's
environment is the gateway's with the session's `extra_env` (a cron job's `env`, a
workflow run's) merged over it, and `agent.env` refuses `CODEX_HOME`. So the root is
the gateway's `CODEX_HOME` unless that `extra_env` sets one, or sets `HOME` on POSIX
when no `CODEX_HOME` applies. The shutdown and the shared-runtime teardown read the
client's or the runtime's `extra_env` (`codex_home(env_overrides)`). A subagent run
on the shared runtime takes its parent's `extra_env`, and the prune and
`spawn_release` have no session to ask. So the run records the resolved root as
`codex_home` in its trusted cleanup identity at spawn
(`subagent_manager/turn_session.py`, `capture_cleanup_identity`), and a Codex record
without it deletes nothing and answers not done. The cleanup follows a link
at the root or in a directory that contains the root, as codex does. It deletes
nothing and answers not done in these cases:

- the id is not a lower-case UUID;
- `CODEX_HOME` is relative;
- a subagent record has no `codex_home`;
- the root, or a directory that contains it, is a link or junction whose target is
  missing, so the store comes back when the target does;
- `sessions`, `archived_sessions` or a date directory is a link or junction;
- a file name that matches is a link or is not a regular file;
- the store cannot be read.

A failed unlink, or a rollout that a second scan still finds, also answers not
done. In each of these cases the prune keeps its retry record and `spawn_release`
answers `not_disposed`. The cleanup removes no directory, and it never touches the
rollout of a persistent session that can be resumed.

Codex keeps text from the conversation in SQLite too, and this cleanup does not
delete it. The thread's row in the state database (`state_5.sqlite`, with
`title`, `first_user_message` and `preview`) is in the per-process
`CODEX_SQLITE_HOME` described above. That directory is reclaimed only after its
process is dead, so a subagent's row on a shared runtime stays until that runtime
ends. codex 0.164.0 also writes `thread_history_1.sqlite` for a thread in the
`paginated` history mode.


### Native adapter compaction lifecycle

Only the Codex and Claude handshakes advertise `session.compaction = {}`
through `client_native_children.CLIENT_CAPABILITIES_BY_BACKEND`; kiro-cli, KAS
and every other backend send the shared set unchanged. The standalone transport
reads only `client_capabilities_for(backend)`, and the Codex harness reads the same
Codex row. The Claude row also retains its `subagents` declaration.
`acp.client.ACP_CLIENT_CAPABILITIES` remains the shared capability mapping exported
from `acp.types`.
Codex ACP 2.0.0 and 2.2.2 and Claude ACP 0.84.0 and 0.97.0 emit native `compaction_update`
frames, observed live for manual `/compact` on both. Claude ACP 0.97.0 then sends no
`Compacting` text and no compaction tool call, so the legacy paths do not report it twice. Both transports route these through the existing
compaction event and context-reset handling. Native IDs deduplicate notices,
retained per session in `NativeCompactionStates`: ids use `liveness_key` rather
than truncation, and at most `NATIVE_COMPACTION_STATES_MAX` are
kept, settled ids are evicted before in-flight ones, and each eviction is
counted and logged. Failure preserves context counts and arms the bounded
post-failure turn wait in both transports; its reason determines whether the
existing transient-compaction retry applies. Failed event titles carry the reason
through `compaction_failure_detail`, including its credential and URL redaction.
`cancelled` (a Stop
mid-compaction) closes the lifecycle with no event, no failure streak and no
synthesized failure at turn end.
Claude native starts use Claude's own pending state on `AcpClient`, the only
transport a Claude session runs on (Claude is not in `ACP_BACKENDS_ACP_RUNTIME`,
so the runtime handle sees only Codex frames). If no explicit terminal arrives,
natural `end_turn` synthesizes `completed` and resets the context counts; cancellation, refusal, or an error ending clears the pending
state without a verdict or count reset. This preserves the documented Claude
automatic-compaction fallback, which is fixture-covered. The recorded live
Claude 0.84.0 automatic-compaction probe emitted native start/terminal frames
and reduced context from 57,477 to 7,940 tokens; it did not exercise a missing
terminal. The settled native ID also suppresses a delayed terminal or replayed
start after another ID. Codex retains its missing-terminal `failed` verdict.
Legacy tool-marker/text paths remain available for older adapters. No AIR
capability is advertised, so read, terminal and MCP output contracts remain
unchanged. Unknown lifecycle statuses and summary chunks are tolerated.
On a backend in `ACP_BACKENDS_COMPACTION_SUMMARY` (claude) a `completed` event's
title is the compaction's summary, the text the compaction card folds
(`acp/compaction_summary.py`; claude-code-provider, *A compaction's summary*);
elsewhere it stays empty.
