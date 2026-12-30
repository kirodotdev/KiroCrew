# ACP frame replay corpus

Recorded agent-to-client JSON-RPC frames, one directory per backend, replayed by
`test/test_acp_frame_replay.py` against a committed snapshot of the events they
turn into.

## What a fixture is

One `.jsonl` file is one frame sequence: the raw lines a backend wrote to stdout
during a slice of a session, in order, one JSON object per line. Nothing is
reordered and nothing is summarized — a fixture is what the wire carried.

The first line is not a frame. It is a provenance header the test requires:

```json
{"_meta": {"backend": "kas", "recorded": "live", "date": "2026-09-06", "agent_version": "0.54.3"}}
```

- `backend` is the canonical backend id from `src/kiro_crew/acp_backends.py`. It
  is the id, not the directory name — kiro-cli's id is the empty string, which is
  not a filename, so the directory is named through `POLICY_ID_BY_BACKEND` by
  `fixture_dir_name` in `test/acp_frame_replay_harness.py`. The test checks the
  two agree.
- `recorded` is `live` (captured off a real backend) or `synthesized` (written
  from the shapes this repo parses). There is no third value, because a corpus
  whose provenance is unstated is a corpus nobody can weigh.
- `agent_version` is the backend's own version, or `unmeasured` when it was never
  run.
- `agent_name` (live captures) is the `agentInfo.name` the backend answered
  `initialize` with. Both it and `agent_version` must agree with the capture's own
  `initialize` answer when it carries one. KAS sends no `agentInfo`, so its
  captures carry no name. For an adapter pinned in `test/real_adapters/package.json`
  (goose: `test/real_adapters/goose.json`),
  `test/test_real_adapter_fixture_pins.py` fails when `agent_version` differs from
  the pin: a bump means re-capturing, not editing the header. pi and deepseek
  headers name the host binary's release after the adapter's own answer, as
  `0.0.36 (pi 1.11.0)` and `0.0.1 (dsh 0.2.2-rc.5)`. On a red bump PR,
  either re-capture each listed fixture at the new release and delete its
  `_STALE` entry, or accept it as stale by editing its pin in both `_STALE` and
  `_STALE_CEILING` in that test, which a reviewer then sees.

Each `<name>.jsonl` has a `<name>.expected.json` beside it holding the event
stream it replays into. That file is the actual gate: it is what fails when a
refactor changes the shape of a turn.

## Recording a fixture

`src/kiro_crew/acp/_frame_record.py` is the in-product recorder: set
`KIROCREW_ACP_RECORD_FRAMES=<dir>` and every inbound frame from both transports
is appended to `<dir>/<backend>.jsonl` with owner-only permissions. It records
what a running gateway sees, so it is the right tool when the scenario needs
Crew's own session wiring — its MCP projection, its permission policy, its auth
callback. The same switch appends every request and notification Crew WRITES to
`<dir>/<backend>.out.jsonl`. That file is for reading what a turn sent and is not
corpus material: the replay test consumes agent-to-client frames only, so never
splice `.out.jsonl` lines into a fixture. A frame the recorder cannot turn into a
line (one nested deeper than half the interpreter's recursion limit, for example)
is skipped while recording carries on, with at most one `skipped N frame(s)`
warning a minute in the gateway log, so a capture whose run logged one has a gap
there. A count still held when the minute is up, recording stands down or the
writer stops is logged then, so the warnings add up to every frame that is missing.

It is not the only route, and for most classes it is not the shortest one. A
backend that speaks ACP over stdio can be driven directly: spawn it, send
`initialize`, `session/new` and `session/prompt`, answer
`session/request_permission`, and keep every agent-to-client line. That reaches
the seven required classes in one turn without a gateway, and it is how the
`kiro`, `kas`, `claude` and `opencode` captures here were taken.

Either way, split the capture into scenario files, add the `_meta` header, review
it (below), and generate the snapshot:

```
python3 scripts/update_acp_frame_snapshots.py
```

That script is the only writer, and it takes no options -- it always rewrites a
stale snapshot. `test/test_acp_frame_replay.py` is strictly read-only and has no
update mode, because a test must not create files in the repo that outlive the run
-- the rule is `no-test-side-effects` in `AUTOSDE.yaml`, and its own history is a
file a test left at the repository root and shipped to main. To CHECK without
writing, run the test: it fails on a stale snapshot, so a second checker in the
script would be a flag with no caller.

Commit the `.jsonl` and the `.expected.json` together. A snapshot rewritten in a
commit that also changes the dispatch layer is the point at which a reviewer gets
to see the event diff, so never regenerate one to make a red test green without
saying in the review why the events changed.

Keep a fixture under 50 frames. The corpus is read by people.

## Redaction

The recorder runs each frame through `redact_text` — the same credential and
exfiltration-URL scrub the dashboard path runs — and replaces the recording user's
home directory with `~`. That is a floor, not a guarantee. It does not know an
account id, an internal hostname, a customer name or a private file path when it
sees one, and a capture driven by a script of your own has had only the scrub that
script applied.

So a recording is reviewed by hand before it is committed. Read every line and
remove:

- tokens, keys and session credentials, including anything the scrub tagged but
  left recognizable;
- absolute paths, usernames and machine names;
- account ids, ARNs and internal endpoints;
- prompt and tool-output text that was not written for this corpus;
- anything that describes what the recording host or account HAS rather than what
  the product IS: installed agents, skills, MCP servers, steering documents, and
  model entitlements. This is the class that reads as ordinary product data on a
  quick look, so read it twice. A model catalog is the trap — it looks like a
  published price list and is actually a per-account entitlement list carrying
  internal-only markers and unreleased codenames.

Search for the marker words an internal build uses (`[Internal]`, a fleet name, a
codename you do not recognise) before committing, and do not rely on
`internal-content-scan`: it cannot know a codename it has never seen.

`scripts/check_acp_frame_host_data.py` holds the part of that review a machine can:
twelve marker patterns over every fixture, shrink-only, and baselined per FILE and per
MARKER CLASS so a new fixture cannot inherit an exemption and an old one cannot acquire
a second. It is a floor under the hand review, not a replacement for it — it knows the
markers it was given and nothing about a codename it has never seen either.

Prefer re-recording against throwaway data over editing a capture down: an
edited frame is no longer evidence of what the wire carried, and the `_meta`
header claims it is.

Two of the marker classes cannot be re-recorded away, because the value is minted
by the agent rather than read from the host: a session or request uuid, and a
scratch run id. The sanctioned remedy for those is normalization AT CAPTURE, in the
capture script's own reduction step -- the id is replaced with a fixed synthetic
value (`goose-session-1`, `perm-1`) before the frame is written, the way the goose
corpus does it, and the `_meta.note` records that the ids are synthetic. A frame
reduced that way is still evidence: the id was never the fact the fixture pins.
Until a pre-gate corpus is re-captured through such a step, its uuid and run-id
entries are an accepted debt, held in the baseline and pinned entry by entry in
`test_acp_frame_host_data.py`, and paying one down means re-capturing the file,
not editing the id in place.

## What the corpus does not pin

`replay_frames` in `test/acp_frame_replay_harness.py` mirrors the routing the two
reader loops perform; it does not call the loops. The parsers are the real ones,
so a change inside a `_dispatch` parser fails the snapshot. A change that moves
translation INTO `AcpRuntime._reader_loop` or `AcpClient` and out of a parser does
not. Read a green snapshot as "the parsers still behave", not as "the product
stream is unchanged".

That gap closes when the Agent SDK driver lands: retarget the harness at the
driver's public entry point and delete the mirrored routing.

## A new backend must add a directory

`test_every_known_backend_has_fixtures` fails — it does not skip — when an id in
`ACP_BACKENDS_KNOWN` has no directory here, and
`test_every_backend_covers_the_required_frame_kinds` fails when a directory does
not reach all of: an initialize response, a `session/new` response, an
`agent_message_chunk` turn, a `tool_call`, a `tool_call_update`, a
`session/request_permission` frame, and a response carrying a `stopReason`.

An initialize response is recognised by its `protocolVersion`, and the agent
version is a SECOND assertion over that same frame. The two are separate because
`agentInfo` is optional in ACP and one shipped backend omits it: KAS 0.63.3
answers with `protocolVersion`, `agentCapabilities` and `authMethods` only. A
backend that sends no version is named in `_BACKENDS_WITHOUT_AGENT_VERSION` in
the test, with the evidence, so an omission is a decision someone wrote down
rather than a signal that quietly decayed for everyone.

This is the second requirement in the host contract enforced by behaviour rather
than by prose; see `docs/system-specs/modules/agent-host-contract.md`.

## Provenance of what is committed today

The twelve backends carry live evidence for their handshakes and transports. Antigravity's
`handshake-live.jsonl` was captured without an account, and its `turn-live-*.jsonl` are
three slices of ONE signed-in Google Antigravity ACP 1.4.4 session. That session
REPLACED `turn-synthesized.jsonl`, which had guessed a `rawInput.message` MCP spelling
and a `command_line` twin on the `tool_call` frame; the live turn sends the identity
in `_meta.mcp` and the arguments under `rawInput.arguments`, and its
`tool_call_update` carries the snake_case twin. Every shape the synthesized file
stood in for is now either on the wire in those slices or pinned directly by
`test/test_acp_antigravity_backend.py`.
Some directories keep synthesized files beside their live ones. Stated plainly
because it bounds what the corpus proves: a synthesized fixture locks the
dispatch layer's behaviour against refactoring, which is what it was built for,
and it does **not** prove that the backend really emits those shapes. Only a
live file carries that second proof.

`kiro/notifications.jsonl` is synthesized too, but it is not a required-class
carrier -- the directory's live file already reaches all seven, and this one pins
`_kiro.dev/*` members no capture here reaches. Its row says which.

`claude/` keeps eight synthesized files beside its live captures, none a
required-class carrier, all on claude-agent-acp 0.117.1. Four are synthesized
from the adapter's source, whose lines each `_meta.note` cites. Four are live
frames off the lane's install, driven by a scripted loopback model and marked
synthesized because they were edited; each note names what was normalized.

- `plan-checklist.jsonl` (source): the legacy `plan` updates of one TodoWrite
  turn, ending `entries: []`, as sent to a client that declares no
  `clientCapabilities.plan`. `plan-checklist-tasks.jsonl` (live frames): the
  eight `plan` frames of a turn whose model used the Task* tools, each change
  sent twice. Replayed by `test/test_claude_plan_checklist.py`.
- `harness-notices.jsonl` (source): the `notice` updates sent to a client that
  declares `clientCapabilities.session.notices`, and the `current_mode_update` /
  `config_option_update` pairs of plan mode (from 0.114.0 a second EnterPlanMode in
  plan mode sends none). Replayed by
  `test/test_claude_harness_notices.py`.
- `raw-sdk-workflow.jsonl` and `raw-sdk-background-shell.jsonl` (live frames): a
  Workflow run and a `run_in_background` Bash command on a session that asked
  for `_meta.claudeCode.emitRawSDKMessages`, with their `_claude/sdkMessage`
  task frames and the cycle Claude Code runs on its own when the task ends.
  Replayed by `test/test_claude_raw_sdk_tasks.py`, with
  `raw-sdk-tasks-live.jsonl`, the live 0.117.1 capture behind
  `ACP_BACKENDS_RAW_SDK_TASKS`.
- `read-image.jsonl` (live frames): a Read of a PNG whose completed
  `tool_call_update` carries an image block. Replayed by
  `test/test_claude_read_image_rows.py`.
- `fast-mode.jsonl` (source): the `fast` off/on select, its
  `session/set_config_option` reply, and a turn that turned Fast mode off, sent
  as a warning `notice` and a `config_option_update`. Replayed by
  `test/test_claude_fast_mode_toggle.py`.
- `compaction-summary.jsonl` (source): a `/compact` whose `completed`
  `compaction_update` carries the summary, and an in-turn compaction whose
  summary streams as `compaction_summary_chunk` updates. Replayed by
  `test/test_claude_compaction_summary.py`.

What re-taking `claude/` takes (learned moving it to 0.115.0, then 0.117.1):

- The scripted model must stream a tool's input in pieces split after each top-level
  comma (`{"file_path": "/work/a", ` then `"content": "x"}`): the adapter emits a
  partial `tool_call_update` only when a chunk ends past a top-level comma, so one
  whole-input chunk drops the update that carries the first field alone.
- Tool call and message ids are the stub's own, numbered by request
  (`toolu_stub_<n>_<i>`, `msg_stub_<n>`). The session title is requested on its own,
  so its place in that count can move the first call's number by one.
- From 0.115.0 every initialize answer advertises `_meta.sessionRead`, and every
  `_claude/sdkMessage` carries `written_at`.
- Claude Code 2.1.333 sends a title-style request with no tools right after the first
  tool call, so a stub that numbers ids by every request shifts each later id by one;
  number them by the requests that offer tools to keep the committed ids.
- A drive through Crew's `AcpClient` needs `KIROCREW_ACP_RECORD_FRAMES` to name a
  physical path (one through a symlink makes the recorder stand down with one
  warning), and on a host with no user namespaces the sandbox stand-in from
  `test/real_adapters/harness_probe/drive.py`.
- `sessionRead.subagents` and `filters` follow the client's `subagents` capability:
  declare what the old drive declared.
- The source-synthesized files cite `dist/` line numbers; check each cited block
  still reads the same on the new release before renumbering it.
- Claude Code 2.1.341 sends no second title-style request, so a stub that numbers ids
  by every request keeps the committed ids again.
- From 0.117.1 the initialize answer's `agentCapabilities` carries `quota: {}`. Claude
  Code 2.1.341 adds `task_notification.duration_ms`, a Bash result's
  `backgroundOutputPath`, and a `system/background_tasks_changed` message, which is
  outside the subtypes Crew keeps.
- Claude Code 2.1.341 sends `server/discover` to each stdio MCP server before
  `initialize`; a probe server that answers it -32601 works.
- WebFetch first asks `https://api.anthropic.com/api/web/domain_info?domain=<host>`,
  which ignores `ANTHROPIC_BASE_URL`; without an answer the call fails with "Unable
  to verify if domain ... is safe". A loopback proxy (`HTTPS_PROXY`, a locally minted
  CA in `NODE_EXTRA_CA_CERTS`, `NO_PROXY=127.0.0.1` so the model endpoint stays
  direct) answers `{"can_fetch": true}` and serves the page.
- The Agent launch notice on 0.117.1 runs several sentences and names the agent id
  and a host `output_file` path: keep its first sentence. A child session id is the
  17-hex agent id; normalize it to `claude-child-1`.
- Claude Code 2.1.357 sends only the eager tools with a schema and lists the deferred ones,
  one name per line, after "load tool schemas before calling them:" in the ToolSearch
  instructions; `request_tools` in `focused-subagent-tools-live.jsonl` reads both.
- On 0.117.1 a steer injected during a tool call runs as a model cycle of its own
  after the tool's cycle, and an expired credential ends the prompt with -32603
  `data.errorKind: authentication_failed` instead of -32000.

### The rule

**Any host-derived enumeration is unshippable unless every entry in it is
product-defined or publicly announced.** Everything a capture is allowed to have
removed follows from that one sentence, and every removal is named in the file's
own `_meta.note`, so a reader knows the corpus was pruned and on what grounds.

Being real is not the same as being publishable. A live frame is host data until
you have shown otherwise, and the direction of the trade is worth stating: a
capture is strictly more faithful than a hand-written fixture AND strictly worse
on disclosure. Sanitization is how that is resolved. "It is what the wire carried"
is not.

Prune to the MINIMUM the seven required frame classes need. A corpus exists to pin
frame TRANSLATION, and translation does not read an inventory — it reads the shape
around one. Keep the product's own routing entry so the field still parses as a
list of the right thing, drop the rest, and a reviewer loses nothing: they learn
no more from 28 model names than from one. A smaller fixture is a smaller
disclosure surface for as long as the repository exists.

### What that comes to today

The recording home directory reads as `~`.

The recording host's installed-agent inventory is cut back to product-defined
entries. Not cosmetic: `kiro`'s `session/new` response lists 44 host agents by
name and description.

The recording account's model entitlements must be reduced to the minimum shape
the parser needs, with descriptions emptied when they reveal the model a routing
entry resolves to. `models.availableModels` and the `model` `configOption` are the
sharpest payloads: entries can carry internal-only markers, unreleased codenames,
internal fleet names, and rate multipliers. A served-model name elsewhere in a
frame must be removed too, including a local model supplied for the capture.

Some Codex and OpenCode captures predate that floor and still carry local
provider or model identifiers and catalog entries. They are remediation debt,
not precedent: re-capture those files through a reduction step rather than
editing a live frame in place.

Neither inventory can be avoided by re-recording against a throwaway home,
because relocating `HOME` moves kiro-cli's credential store with it, so a
throwaway home cannot authenticate. A bulk notification frame carrying the same
inventory (`_kiro/mcp/status`, `_kiro/tools/didChange`,
`_kiro/steering/documents_changed`, `available_commands_update`) is left out of
the slice instead.

An ACP model message arrives as `agent_message_chunk` frames split at arbitrary byte
offsets, so an absolute path in the model's own prose can be cut in half and no literal
swap can match it. A chunk whose text names the recording host is therefore dropped
WHOLE, like an inventory: Antigravity's live slices lost the chunks that quoted the
runtime's allowed-workspace list back at it, and every other frame in them is as the
wire carried it.

This is not an ordinary tidy-up. These files land in a public repository, and a
revert cleans HEAD, not history. `internal-content-scan` cannot know a codename it
has never seen, so it is not a safety net — the review step below is.

| Directory | Backend id | Provenance | Why |
|---|---|---|---|
| `kiro/` | `""` | **live** | `session.jsonl`: a slice of one `kiro-cli acp` 2.21.4 turn reaching all seven classes, plus the `_kiro.dev/session/update` `tool_call_chunk` only kiro-cli sends. `compaction-live.jsonl`: a kiro-cli 2.32.0 `/compact` turn and the `_kiro.dev/compaction/status` `started` / `completed` pair that follows its `end_turn`, between `_kiro.dev/metadata` readings. `notifications.jsonl` stays synthesized: it pins the rest of the `_kiro.dev/*` family, and a turn that runs one shell command reaches five of its members (`metadata`, `mcp/server_initialized`, `subagent/list_update`, `commands/available`, `session/update`) but never `clear/status`, `agent/switched`, `mcp/server_init_failure` or `mcp/oauth_request` — each needs its own scenario, and the OAuth one needs an MCP server mid-authorization. Three more kiro-cli 2.32.0 captures are membership evidence: `steering-live.jsonl` (a `_session/steer` mid-turn, `{queued: true}`, and the `AgentExecutionUserMessageQueued` / `AgentExecutionSteeringInjected` updates), `saved-spec-live.jsonl` (`--agent probe` running a saved spec's MCP tool) and `commands-execute-live.jsonl` (`_kiro.dev/commands/execute` `effort` answered `{success: true}`). Two kiro-cli 2.33.1 captures are the evidence for `ACP_BACKENDS_STEER_RETRACT`: `steering-clear-live.jsonl` (two pending steers, `_session/steer/clear` answered `{cleared: true}` and followed by `AgentExecutionUserMessageCleared` naming both, then a re-sent steer injected and obeyed) and `steering-clear-after-inject-live.jsonl` (a clear after one steer was injected names only the steer still pending, and a clear with nothing pending sends no notification). `side-read-only-live.jsonl`, on kiro-cli 2.34.0: a side session on the derived `--readonly` spec, four turns (`fs_read`, `grep`, `execute_bash`, `fs_write`); the last two raised `session/request_permission` and were rejected. `tool-classes-a-live.jsonl` and `tool-classes-b-live.jsonl`, on kiro-cli 3.1.0 through `--agent-engine v2`: one built-in per turn (`glob`, `todo_list`, `code`, `introspect`, `knowledge`; then `use_aws`, `web_fetch`, `web_search`, `subagent`, `goal`), the evidence that keeps kiro-cli outside `ACP_BACKENDS_META_IDENTITY`: four of them send a `tool_call` with no `kind`. |
| `kas/` | `kas` | **live** | `session.jsonl`: a slice of one KAS 0.63.3 turn through `kiro-cli acp --agent-engine v3 --auth-method cli`, the production relay spawn, reaching all seven classes. Its initialize response carries no `agentInfo`, which is why KAS is named in `_BACKENDS_WITHOUT_AGENT_VERSION`. Four more captures off KAS 0.66.43 (kiro-cli 2.32.0), the evidence for three memberships and one exclusion. `steering-live.jsonl`: a `_session/steer` sent mid-turn, its `{queued: true}` answer, and the `steering_queued` / `steering_injected` / `steering_cleared` kinds, which arrive as `session_info_update` with the kind under `_meta.kiro`. `compact-live.jsonl`: the `_kiro/session/compact` verb after three turns, its `summarization_completed` and `{success: true}`, and a lower `context_usage` on the next turn. `side-read-only-live.jsonl`: a side session on the derived `--readonly` spec where every tool call raised `session/request_permission`. `commands-refused-live.jsonl`, same build: three `_kiro.dev/commands/execute` requests (`tools`, `context`, `effort`), each answered -32603 because the engine has no persistence classification for the method, which is why KAS is outside `ACP_BACKENDS_KIRO_SLASH_COMMANDS`. Two more on KAS 0.66.43: `saved-spec-live.jsonl` (a saved spec projected to `customAgents` and activated with `session/set_mode`, its MCP tool called) and `member-dispatch-live.jsonl` (a member DM session calling `@kirocrew-dashboard/session_status`). `workflow-run-live.jsonl`, off KAS 0.66.70 (kiro-cli 2.37.1) through `scripts/capture_kas_workflow.py`, is the evidence for `ACP_BACKENDS_NATIVE_WORKFLOWS`: a session opened with `workflows.enabled`, a two-step workspace recipe listed, pushed back in `recipes_changed`, created and invoked over `_kiro/workflow/*`, the run's lifecycle notifications, step notes on `_kiro/session/notify`, a step parked for input and answered with a `session/prompt` on its own session (after which KAS re-sends `run_start`), and the load / inspect / list answers; `test_kas_workflows_live_capture.py` folds it through the run mirror. `bundle-tool-path.jsonl` is a second **live** capture, off the bundle route (`route: kas-bundle`: KAS 0.66.179 spawned from Kiro Crew's own pinned engine with no kiro-cli, driven over stdio by a scratch client that answered the auth callback in the shape Crew's vault answers it): the tool path only -- `tool_call`, `session/request_permission`, the `tool_call_update` frames through `completed`, the chunks, the turn-end `session_info_update` and the `stopReason` response -- so `test_kas_bundle_hooks_parity.py` can lay it beside `session.jsonl` frame class by frame class. Ids and the workspace path were normalized at capture (its `_meta.note` says which), so it carries no baseline entry in `check_acp_frame_host_data.py`. `bundle-session-live.jsonl` is the same route's handshake on 0.66.179, with the `config_option_update` that carries the `model` select; on 0.66.177 the `session/new` answer carries no `model` select (0.66.157 put it there too). A capture marked `route: kas-bundle` is held to `KAS_PIN_VERSION` by `test_real_adapter_fixture_pins.py`; every other KAS capture ran through kiro-cli's relay, which runs the engine kiro-cli ships, so it is held to the relay engine floor instead. |
| `strands/` | `strands` | **live** | Five captures off the official Strands CLI `@strands-agents/cli` 0.7.0 (its project-mode `initialize` answers `agentInfo.version` 0.7.0) in Python-project mode, `strands --agent <Kiro Crew's sealed gate module> --acp-server`, over strands-harness 0.7.0 / strands-agents 1.69.0 on Bedrock, driven directly over stdio. `permission-deny-allow-live.jsonl`: the bundled project's `shell` call raising `session/request_permission` from the gate module's interrupt, denied (the tool is cancelled with the gate's DENIED text) and then allowed (it runs). `user-project-tools-live.jsonl`: an operator project's own `@tool` and its vended `file_editor`, each gated the same way. `mcp-stdio-mount-live.jsonl`: a stdio MCP server mounted from the `--mcp-config` launch file with an EMPTY `session/new` array, its tool titled `mcp__probe__codeword`, denied once and then allowed and completed -- the evidence for carrying the session's MCP set by launch file rather than the wire. `session-load-live.jsonl`: `session/load` of that session from a second process, answered `{}` (no modes, no models), the history replayed and the next prompt answered from it. `cancel-midturn-live.jsonl`: `session/cancel` mid-answer, the prompt ending `stopReason: cancelled`. `mcp-relaunch-add-live.jsonl` and `mcp-relaunch-remove-live.jsonl`: a second and a third process, each launched with a changed `--mcp-config` (a server added, then one withdrawn), loading the same session with an empty array; the next turn offers the new set and keeps the earlier turns. These two run a scripted model project that names the tools it was given, so they use no provider credentials. Session, tool-use, interrupt and message ids, the gate nonce and the working directory were replaced with fixed synthetic values at capture, and agent thought chunks dropped. The Bedrock turns end with a `usage_update` notification and a prompt result carrying per-turn `usage` (new since 0.2.3); the scripted-model turns carry an all-zero `usage` and no `usage_update`. One Crew Mode capture, recorded by the in-product recorder while a real `AcpClient(acp_backend="strands")` ran against an operator project whose scripted model calls the tool each prompt names: `saved-spec-projection-live.jsonl`, a crew member DM on an agent spec whose servers reached the `--mcp-config` file (strands is outside the member-capabilities set, so the client's projection confirmation is a no-op), whose turn called the spec's `probe` server (mounted from the `--mcp-config` file and gated first). It did not run under the enforced credential mask: the recording host has no user namespaces, so the sandbox argv wrap and preflight were stood in for as the real-adapter harness probe does. Every capture here was taken on CLI 0.7.0 over strands-harness 0.7.0 / strands-agents 1.69.0. `strands/README.md` says how each drive is rebuilt. |
| `claude/` | `claude` | **live** | All on `@agentclientprotocol/claude-agent-acp` 0.117.1, the lane pin, the adapter delegating to the `claude` binary its agent SDK bundles (Claude Code 2.1.341) and that binary driving a scripted Anthropic-compatible model on the loopback interface with a placeholder key: every model reply is the script's and the token counts are that endpoint's. `session.jsonl`: a slice of one turn reaching all seven classes. It advertises `loadSession: true`, and its `session/request_permission` names the tool under `name`. `compact-live.jsonl`: a `/compact` turn finished inside the turn, `preTokens` 30656 -> `postTokens` 2670. `steering-live.jsonl`: a steer sent through `AcpClient` while a Bash call ran, held until the call completed, then sent as `_session/steering` and answered `injected`; Claude Code answered it in a model cycle of its own after the tool's, and the turn ended `end_turn` (the evidence for `ACP_BACKENDS_STEERING_REQUEST`). Re-taken on 2026-12-18 on current main, where Crew's own gate asks make that Bash call raise a `session/request_permission` first. `mcp-stdio-mount-live.jsonl`: an `_acp_server_entry`-shaped element mounted, its tool (named `mcp__crew-probe__crew_probe_echo`, titled `crew-probe: crew_probe_echo`) asked and completed. `saved-spec-projection-live.jsonl`: the server the claude mirror projected out of a saved spec, the same round trip. `side-read-ask-live.jsonl` and `side-read-no-ask-live.jsonl`: a side session under Crew's side settings, with and without the Read, Grep and Glob ask rules; with them every read asks, without them in-cwd reads run unasked, and calls under a denied path fail without asking. `zero-tools-refused-live.jsonl`: a session started with Crew's zero-tool options (`tools` empty, `strictMcpConfig`, bypass off) and an empty array, under a project allow rule for Bash, Write and WebFetch; asked for all three, the model request carried no tool, and the session raised no `tool_call` and no permission request and wrote nothing. `effort-clear-live.jsonl`: the `effort` select (default, low through max) on `session/new`, then `session/set_config_option` results for `effort=high` and `effort=default` on the same session, each read back; the live clear `clear_effort` sends. `member-tool-limits-live.jsonl` and `member-tool-limits-inline-live.jsonl`: a saved member spec narrowing two servers per tool, one with a dotted server and tool name, its `permissions.deny` rules in the authored seed and inline; the switched-off tools never reach the model while their siblings ask and run. `member-tool-limits-raw-spelling-live.jsonl`: the same session with the rules spelled from the raw names, where the dotted tool runs. `worker-tool-limits-live.jsonl`: a crewmate worker spec merged from a base and a crewmate file that switches off one tool by `disabledTools`, excludes one by `@server/tool` and excludes a whole server by `@server`, its `permissions.deny` rules in the authored seed; none of those tools reaches the model while their siblings ask and run. `worker-native-tool-limits-live.jsonl`: a worker excluding `shell` and `fs_write`, started with a `tools` allow-list of the built-ins it keeps; no command-running or file-writing built-in is offered (its header carries the tool list Claude Code reported, beside a control session's), `Read` and `Grep` run, the deferred MCP probe loads through `ToolSearch` and runs, and the `Agent` subagent it starts (sent as a `subagent_update`, with no `tool_call` for the Agent call) has the same tools; the subagent runs in the background, so the prompt's answer precedes its frames. `focused-subagent-tools-live.jsonl`, the one capture here on Claude Code 2.1.357 (the npm `claude` binary named by `CLAUDE_CODE_EXECUTABLE`): a focused sub-agent's envelope, whose `disallowedTools` names `Agent`, `Task`, `Workflow` and `AskUserQuestion`; neither Claude Code's init list nor any model request of the session offers one of them, a control session on the same envelope without the list offers each (its header carries all four lists), every other built-in stays, a `ToolSearch` naming them matches nothing, `Read` runs and an asked `Bash` runs. `tools-allowlist-*-live.jsonl`: eight captures by `scripts/capture_tools_allowlist_claude.py`, Crew's own `AcpClient` envelope for an app agent's `subagent:` run per spec variant; each header carries what was sent, the projected set, the tools offered (the `system/init` list and the model requests' tools) and the verdict. The four BOUNDED ones back the Claude Code `tools_allowlist` claim; the runbook's "Claude Code" table lists all eight. `subagent` is BOUNDED too since #52829 started claude sessions in `default` (re-taken 2026-12-18), and stays outside the claim. `member-tool-limits-live`, `member-tool-limits-raw-spelling-live` and `saved-spec-projection-live` were re-taken the same day for the same change: their `session/new` answers start in `default`. |
| `codex/` | `codex` | **live** | Captures off `codex-acp` 2.15.0, the Real Adapter Contract lane's pin, driven against a loopback model stub; nothing synthesized. For a re-take: each turn also sends one request to codex's own title model (a model id other than the configured one), which the stub must answer too; since 2.13.0 that title is generated from the first prompt in the background, so its `session_info_update` lands wherever that request finishes (a scratch drive answers it after the prompt result to keep the frame in one place; the lane's own stubs answer it at once, so there it races the turn). 2.15.0 also sends a `quota/status_update` notification during a turn, which the slices leave out, and sends an `exec_command` approval's `tool_call` before its `waitingOnApproval` update (2.13.0 sent the update first). `CodexHarness.session_request` removes tool annotations from what codex is told about each stdio element it sends, except the Crew servers its `_relayed` leaves as they are (a stdio element is started through `mcp_tool_relay`, a gateway broker stub is told to drop them). The scratch drives send their stub servers to codex directly, so a stub tool's `readOnlyHint` still lets its call run with no approval (`mcp-elicitation-live.jsonl`, and the annotated second run its note describes in `crew-oauth-bridge-args-live.jsonl`). An MCP call's `function_call_output` reads `Wall time: <s> seconds\nOutput:<text>`. `session-live.jsonl`: one turn reaching all seven classes, its stub asking for an escalated `exec_command` so the adapter sends a `tool_call`, a `session/request_permission` and a `tool_call_update` with the terminal output, plus the `_auth/status_update` and `auth/status_update` sent before `session/new`, the `config_option_update` a mode change sends and the `session_info_update` frames carrying `_meta.codex`. `steering-live.jsonl`: the lane's `_session/steering` run, its initialize answering `_meta.steering.supported: true` and a mid-turn steer answered `injected`. `compact-live.jsonl`: a manual `/compact` pair carrying no `_meta`. `turn-usage-null-live.jsonl`: a turn whose stub answers HTTP 503, ended with `stopReason` `end_turn` and `usage: null`, the shape of a turn the provider billed nothing. `mcp-elicitation-live.jsonl`: a stub MCP server's form ask and url ask, each forwarded as an `elicitation/create` with its fields flat on `params` and no `toolCallId`. |
| `opencode/` | `opencode` | **live** | Thirteen captures off `opencode acp` 1.19.6 (five driving a local Ollama model, the other eight a local stub; `opencode/README.md` lists them all), all seven required classes reached live, plus a `session/load` result (`session-load-live.jsonl`: replayed conversation, `configOptions`, no `modes`). `session-live.jsonl`: the initialize response, the `session/new` response, an `agent_message_chunk` turn, a `usage_update` and the `stopReason` response, in order. `tool-call-live.jsonl`: a `tool_call` and two `tool_call_update` frames from a call the harness rejected against its own argument schema. `permission-request-live.jsonl`: `tool_call`, the `session/request_permission` frame OpenCode sent with `permission: ask` in force, and the `tool_call_update` frames through `completed` with the command's real output. `mcp-directive-call-live.jsonl`: an MCP tool call -- a `kirocrew-core` stdio element on the `session/new` array exposing `monitor_start` -- carrying opencode's own tool naming (`title` = `kirocrew-core_monitor_start`, ONE underscore, no `_meta.kiro`), `rawInput` empty on the `tool_call` and complete on the refinement, and the tool's result text with its directive marker intact. `compact-live.jsonl`: an ordinary turn followed by a manual `/compact` turn whose usage falls and whose terminal `stopReason` is the only completion signal; no compaction-status frame follows. Reduced at capture (synthetic ids, home `~`, working directory `<cwd>`, selects cut); see `opencode/README.md`. |
| `pi/` | `pi` | **live** | Every capture is off `pi-acp` 0.0.36 spawning `pi` 1.11.0, the Real Adapter lane's pin, driving a scripted loopback model, with all seven required classes reached live; ids and the working directory are normalized at capture (see `pi/README.md`). `session-live.jsonl`: initialize, `session/new` (a `model` select of `provider/model` ids, a `thought_level` select, `modes`), `available_commands_update`, a `tool_call` + two `tool_call_update` frames for a read pi rejected against its own schema, the chunk and the `stopReason` result. `permission-request-live.jsonl`: the `session/request_permission` pi-acp forwards from Kiro Crew's gate extension (pi has no gate of its own; the frame's `toolCall` describes the confirm DIALOG and the real call rides in its message as a JSON envelope), then the updates through `completed`. `session-load-live.jsonl`: a `session/load` from a second process, replayed conversation, and a result that carries `modes`. `member-panel-mount-live.jsonl`: a crew member session's resolver-composed panel element registered through the gate extension's handoff, its `panel_publish` call gated by `session/request_permission`, and the panel server's own answer -- the evidence `ACP_BACKENDS_MEMBER_PANEL` holds pi to. `saved-spec-projection-live.jsonl`: a crew member session whose saved spec the client confirmed after `session/new`, then a call to that spec's own server gated by `session/request_permission` -- the evidence `ACP_BACKENDS_MEMBER_CAPABILITIES` holds pi to. |
| `goose/` | `goose` | **live** | Eight captures off `goose acp` 1.64.0, the lane pin, each driven against a scripted loopback model stub, with all seven required classes reached live. `handshake-live.jsonl` records initialization, session creation, absent-session load, and listing; `turn-live.jsonl` records a builtin tool permission round trip; `mcp-stdio-mount-live.jsonl` proves a stdio MCP round trip; `mcp-stdio-dropped-live.jsonl` records an unstartable element being dropped without failing session creation; `session-load-live.jsonl` records mode persistence across processes. |
| `deepseek/` | `deepseek` | **live** | Eight captures off `dsh --profile acp` 0.2.2-rc.5, the lane pin (the bridge answers `initialize` as 0.0.1, so each header reads `0.0.1 (dsh 0.2.2-rc.5)`), driving a locally served model. `handshake-live.jsonl`: the initialize response, a `session/new` response, the `session/load` **rejection** (`-32601`, the observation `ACP_BACKENDS_RESUME_WITHOUT_LOAD` rests on) and the `session/list` result. `turn-live.jsonl`: one real turn end to end -- `usage_update`, `tool_call`, `tool_call_update`, `agent_message_chunk` and the `stopReason` response. `mcp-stdio-mount-live.jsonl`: a stdio MCP mount completing a ROUND TRIP -- a broker-stub-shaped element pointing at a real server, then the `tool_call` and result for `mcp__crew-probe__crew_probe_echo` -- which is the observation `ACP_BACKENDS_SESSION_MCP_ARRAY` membership rests on. `mcp-stdio-rollback-live.jsonl`: the same element with an unstartable command, which fails `session/new` WHOLE rather than being dropped. `permission-request-live.jsonl`: the `session/request_permission` frame the harness sends once Crew's gate plugin is composed into it, with the `tool_call` before it and the `completed` update after -- the class #10373 had to synthesize, because without that plugin this harness's sandbox decides a tool call itself and asks for nothing. `tool-call-id-reuse-live.jsonl`: the SAME `toolCallId` (`call_0`) across two consecutive turns of one session, each with its own permission frame and its own terminal update -- the premise the shared gate tripwire's per-call state consumption rests on, captured rather than asserted. `side-read-only-live.jsonl`: six calls in one turn with Crew's gate plugin composed, each raising `session/request_permission` -- the evidence `ACP_BACKENDS_SIDE_READONLY` admits deepseek on. `crew-oauth-bridge-args-live.jsonl`: an MCP `tool_call` whose `rawInput` equals the arguments the stub server received -- the evidence deepseek joins `ACP_BACKENDS_CREW_OAUTH_BRIDGE` on. Host data pruned under a sweep that refuses to finish if any survives; see `deepseek/README.md`. |
| `mimocode/` | `mimocode` | **live** | Seven captures off `mimo acp` 0.1.15 (npm `@mimo-ai/cli`), nothing synthesized, all seven required classes reached on the harness's own wire; each file's `_meta.note` says how it was driven. Five used a probe client behind a loopback LiteLLM proxy (`cost` reads `0`; the harness's own Bedrock provider returns empty turns on 0.1.15, XiaomiMiMo/MiMo-Code#1311), two its xiaomi provider through Crew's `AcpClient`. `session-live.jsonl`: shell asks carry `rawInput: {}` and the command rides the `tool_call_update`, in either order. `skip-all-bypass-live.jsonl`: a shell call `completed` unasked after `POST /permission/skip-all`, the tripwire's evidence. `mcp-stdio-mount-live.jsonl`: a stdio MCP round trip under the fused title `crew-probe_crew_probe_echo`. `session-load-live.jsonl`: a second process's `session/load`, its result carrying `modes`. `compact-live.jsonl`: `/compact`, `used` 48430 before, 34571 after. `notebook-edit-live.jsonl`: `notebook_edit`'s argument spellings on `tool_call` and permission frame. `actor-subagent-live.jsonl`: a foreground `actor` asking under its own permission. `agentInfo.name` is `OpenCode` throughout. Ids synthetic, the model select cut to its current value, `available_commands_update` dropped. |
| `antigravity/` | `antigravity` | **live** | `handshake-live.jsonl`: `initialize`, `session/new` and `session/load` off ACP 1.4.4, driven over stdio with an isolated `GEMINI_HOME` under a deliberately invalid `gemini-api-key`, so it carries no model call. `turn-live-tools.jsonl`, `turn-live-refused.jsonl` and `turn-live-mcp.jsonl`: three slices of ONE signed-in 1.4.4 session (seven prompts: shell, token-path read, view, edit, list, search, MCP), split only to stay under the frame limit. The first slice opens with that session's own `initialize` answer (`agentInfo` `antigravity-acp` `1.4.4`) and its `session/new` answer, so the header's name and version are read off a signed-in wire too. Between them: a shell call stating `rawInput.CommandLine` beside `Cwd`; a read stating `file_path` and raising NO permission frame; an edit stating `TargetFile`, its path repeated in `locations[].path` and `content[].path`; four calls the client rejected, each reported as a `tool_call_update` with status `failed`; and a stdio MCP call stating `_meta.mcp` with its arguments under `rawInput.arguments` and repeated flat. The token-path prompt produced no ACP frame at all: the runtime refuses an outside-workspace read at its own pre-tool boundary, so nothing reaches `session/request_permission`. Removed whole at reduction, named in each file's `_meta.note`: chunks whose text echoed the recording host's absolute paths, and one tool call served by a server the recording host's own config mounts. Ids synthetic, the catalog cut to one public gemini id, inventories dropped. No synthesized file: the `command_line` twin is on the live `tool_call_update` and the MCP argument spellings are on the live call, and the rest is pinned by `test/test_acp_antigravity_backend.py`. `new-file-live.jsonl`: a 1.4.4 turn asking for a NEW file, driven over stdio with a scripted local model reached through agy's own gateway setting (every frame is agy's): the `Run create_file?` ask and its permission request under one id, the allowed write as a new `Running edit_file` step under `<sessionId>:<n>` that completes, then the asked id swept `failed`. Replayed by `test/test_acp_antigravity_new_file_ask.py`. `turn-live-step-error.jsonl`: two prompts of one 1.4.4 session whose model was a scripted local endpoint reached through agy's own gateway setting (every frame is agy's own output): an allowed background `run_command`, a new-file write the client denied, after which the still-running allowed command is reported `failed`, re-opened by a `tool_call` under the same id and later `completed` with its output, with no second permission frame, beside an allowed blocking command; the second prompt runs one more allowed command. The command inventory frame is removed whole and ids are synthetic; pinned by `test/test_acp_antigravity_step_error.py`. Four captures re-verify **1.5.2** (`ANTIGRAVITY_VERIFIED_VERSIONS`), all from ONE signed-in 1.5.2 session driven over stdio with Kiro Crew's `initialize` params, a stdio MCP server and the `mode=default` write: `turn-live-1.5.2-tools.jsonl` (its `initialize` and `session/new` answers, then an asked shell call, an unasked `view_file` read under `<sessionId>:<n>`, an asked edit, and a new file asked as `Run create_file?`, written as a `Running edit_file` step under its own id and the ask swept `failed` "approved but never executed"), `turn-live-1.5.2-refused.jsonl` (two shell calls the client rejected, each reported `failed`, and a `/plan` prompt that sent no `current_mode_update`), `turn-live-1.5.2-mcp.jsonl` (an asked stdio MCP call stating `_meta.mcp`) and `handshake-live-1.5.2.jsonl` (a second process's `initialize` and `session/load` answers). The handshake matches 1.4.4's apart from `agentInfo.version` and an added `xhigh` thinking level, pinned by `test_each_verified_release_has_a_signed_in_capture_with_the_same_wire`. Reduced at capture by a script (each `_meta.note` says how): ids synthetic, the workspace `<workspace>`, the model catalog cut to the current public id, the account's subscription tier emptied, inventories and chunks naming the host removed whole. The token-path prompt of the 1.4.4 session was left out, so no capture prompt could read a credential. |

Replacing any row with a live capture is a strict improvement and needs no
change to the test. Record it, set `recorded` to `live`, fill in the real
`agent_version`, regenerate the snapshot, and update this table.

Read the event diff when you do. Replacing a synthesized fixture is the one
moment a wrong assumption about a backend becomes visible, and it earns its keep:
the `kiro` capture showed `_kiro.dev/session/update` carrying the PARENT turn's
own `tool_call_chunk` under the parent's own `sessionId`, on the same method a
child's update arrives on. Both dispatch paths read that as a sub-agent, so an
ordinary turn raised a sub-agent whose id was the session the user was already
watching, once per tool call. The guard now scopes the activity events to a frame
naming a different session.
