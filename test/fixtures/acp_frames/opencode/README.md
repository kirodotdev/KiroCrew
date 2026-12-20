# OpenCode frame corpus

Fourteen files, all live. Read `../README.md` first for what a fixture is and what
the corpus does and does not prove.

| File | Provenance | Frame classes it carries |
|---|---|---|
| `session-live.jsonl` | live | initialize response with `agentInfo.version`, `session/new` response with a `sessionId`, `agent_message_chunk`, `usage_update`, and the `session/prompt` result carrying `stopReason` |
| `tool-call-live.jsonl` | live | `tool_call`, and two `tool_call_update` frames (`in_progress`, then a terminal `failed`) -- a call the harness rejected against its own argument schema |
| `permission-request-live.jsonl` | live | `tool_call`, `session/request_permission`, and the `tool_call_update` frames through to `completed` with the command's real output |
| `session-load-live.jsonl` | live | a `session/load` from a second process: the replayed `user_message_chunk` / `agent_message_chunk` updates and the load result, which carries `configOptions` and no `modes` |
| `mcp-directive-call-live.jsonl` | live | a Crew MCP `tool_call`, its `in_progress` refinement and its terminal `tool_call_update` -- the single-underscore `kirocrew-core_<tool>` title, an empty-then-refined `rawInput`, and a result carrying a directive marker |
| `compact-live.jsonl` | live | a MANUAL `/compact`: an ordinary turn's `usage_update` and `stopReason`, then the `/compact` turn's summary `agent_message_chunk`, its far smaller `usage_update`, and its `stopReason: end_turn` with NO compaction status frame |
| `effort-live.jsonl` | live | `session/set_config_option` results for the per-model `effort` select (low, medium, high and default on a reasoning model, absent on a plain one), a `-32602` refusal of an unoffered level, and the reset to the first level after a model switch |
| `crew-oauth-bridge-args-live.jsonl` | live (stub model) | `permission: ask`: an MCP `tool_call` and its `session/request_permission`, both with `rawInput` `{}`, then the in-progress update that carries the arguments the stub server received; the evidence opencode stays out of `ACP_BACKENDS_CREW_OAUTH_BRIDGE` |
| `write-edit-live.jsonl` | live (stub model) | a slice: the initialize response, then the `tool_call` and updates of a `write` call (`rawInput` `{filePath, content}`) and an `edit` call (`{filePath, oldString, newString}`) on one file; the shapes `dashboard/chat_turn/file_change_shapes.py` reads for the file-change chip |
| `crew-wait-live.jsonl` | live (stub model, through `AcpClient`) | Crew's own `wait` through `kirocrew-core`: a `tool_call` named only by the fused `kirocrew-core_wait` title with kind `other`, its `session/request_permission`, and the `in_progress` and terminal updates; the evidence `ToolCallState.identity_of` reads an opencode wait's identity from that title |
| `concurrent-prompt-steer-live.jsonl` | live (stub model) | a second `session/prompt` sent while the first turn's `bash` ran: the tool frames with their `session/request_permission`, ONE answer carrying both prompts, and the two prompt results ending `end_turn` together; the evidence opencode's steer rests on |
| `member-dispatch-live.jsonl` | live (stub model, through `AcpClient`) | a member session: the `kirocrew-dashboard_session_status` `tool_call`, its `session/request_permission`, and the server's own answer; the evidence `ACP_BACKENDS_MEMBER_DISPATCH` holds opencode to |
| `zero-tools-refused-live.jsonl` | live (stub model, through `AcpClient`) | a spec with `"tools": []`: a `bash`, a `write` and a `read` call, each raising `session/request_permission` and each ending `failed` on the reject `AcpClient` sent, and a fourth turn with no tool |
| `side-read-only-live.jsonl` | live (stub model, through `AcpProvider(side_read_only=True)`) | five turns under `READ_ONLY` with a real `HookManager`: `read` (kind `read`, `filePath`), `grep` and `glob` (kind `search`, `{pattern, path}`) each raised `session/request_permission` and ran on allow-once; `write` (kind `edit`) and `bash touch` (kind `execute`) raised it and failed on reject-once, leaving no file -- the evidence `ACP_BACKENDS_SIDE_READONLY` admits opencode on |

Re-captured off `opencode acp` 1.19.6, the release the Real Adapter Contract lane pins, with each file's `initialize` frame kept so its version is read off the wire. Five drive a local Ollama model (llama3.2 3b, 16k context): `session-live.jsonl`, `session-load-live.jsonl`, `permission-request-live.jsonl`, `tool-call-live.jsonl` and `compact-live.jsonl`. The other nine drive a local OpenAI-compatible stub instead; four of those (`crew-wait-live.jsonl`, `member-dispatch-live.jsonl`, `zero-tools-refused-live.jsonl`, `side-read-only-live.jsonl`) were recorded by Crew's in-product recorder while a real `AcpClient` or `AcpProvider(side_read_only=True)` ran. Every capture ran in a throwaway home and a scratch project, and was reduced at capture through `scripts/capture_acp_compaction.py`'s own reduction: the working directory reads `<cwd>`, the home directory `~`, session and message ids are synthetic, the local model id is the synthetic `local/model-1` in the Ollama captures (`stub/stub-model` in the stub-model ones), the command inventory is dropped and each `configOptions` select is cut to its current option -- except in `effort-live.jsonl`, whose selects ARE the evidence and keep their stub models and levels. `tool-call-live.jsonl` and `compact-live.jsonl` are **slices**, and each fixture's own `_meta.note` says what was omitted.

## What the permission capture establishes

The permission frame is the one the enforcement story rests on. Kiro Crew's tool
gate runs only when a harness sends `session/request_permission` for a tool call,
and OpenCode sends it only while its own `permission` setting says to ask. The
session's read-back (`acp.harness.opencode._verify_opencode_routing`) proves that setting is in
force; it cannot prove the harness then asks. `permission-request-live.jsonl` is that
second half, observed: with `permission: ask` resolved, OpenCode emitted
`session/request_permission` before running `bash`, waited for the client's
`allow_once`, and only then ran the command.

What it does *not* pin: it was observed on OpenCode 1.19.6 (and before that on 1.18.30 and 1.19.1), and nothing in
this repository pins per-call emission across upgrades the way the read-back pins
config precedence -- `agent-host-contract.md` records the version.

The capture in `tool-call-live.jsonl` shows the other path: a call whose
arguments fail OpenCode's own schema is rejected BEFORE any permission check, so no
permission frame exists for it. Both fixtures are kept because they are different
facts about the same harness.

## What the MCP capture establishes

`mcp-directive-call-live.jsonl` is a turn whose ONLY tool is a Crew MCP directive
tool. The server rode the `session/new` `mcpServers` array as a stdio element named
`kirocrew-core` exposing `monitor_start`; the model was a local OpenAI-compatible
stub with no credential and no network, driven to call that tool once. Three facts
come out of it, none of them inferred:

- the tool reaches the model as `kirocrew-core_monitor_start` -- server and tool
  joined by ONE underscore, where kiro-cli reports `<server>___<tool>` and the
  canonical MCP prefix form is `mcp__<server>__<tool>`;
- no `_meta.kiro` block appears anywhere in the turn, so `title` is the only
  channel that names the tool at all;
- `rawInput` is `{}` on the `tool_call` and complete on the following
  `in_progress` update, so a consumer keyed on the call's arguments can only see
  them on the refinement.

That spelling resolved to no directive tool at all before the fix:
`session_directive.directive_tool_from_call` knew `@<server>/<tool>` (KAS) and
`mcp__<server>__<tool>` (Claude), and `match_tool` splits only on a run of two or
more underscores -- so every #755 tool answered and none applied.

The capture pins how OpenCode names a mounted Crew server. Shipping code now
sends this backend its MCP array through `ACP_BACKENDS_SESSION_MCP_ARRAY`, using
the same element shape; `agent-host-contract.md` §5 describes that production
path. The remaining boundary is version-specific: this naming rule was observed
on 1.18.30, on 1.19.1 and again on 1.19.6, and nothing in this repository pins it across adapter upgrades.

## What the compaction capture establishes

This one is load-bearing for a MEMBERSHIP, so it is worth saying what it proves and
what it does not.

`ACP_BACKENDS_COMPACT` and `ACP_BACKENDS_INLINE_COMPACTION` both rest on one
question: does this harness finish a `/compact` inside the `session/prompt` turn,
emitting no separate status? `compact-live.jsonl` answers both halves in one slice:

```
usage_update       used=12528   (the seventh ordinary turn)
id=9 result        stopReason=end_turn
agent_message_chunk            (the /compact turn's summary)
usage_update       used=3672
id=10 result       stopReason=end_turn      <- and no status frame after it
usage_update       used=10276   (the next ordinary turn)
id=11 result       stopReason=end_turn
```

The ABSENCE is the evidence. No `compaction_status` frame of any kind follows the
`/compact` turn, so the turn's own terminal frame is the only done signal this
harness gives — which is why `AcpProvider.wait_for_compaction` answers from the
capability rather than waiting on the queue, and why waiting on the queue instead
would spend the whole `COMPACT_WAIT_TIMEOUT_SECS` and then recycle a session that
had just compacted correctly.

The slice also shows the SESSION shrank, not just one request: over seven growing turns `used` climbed 7638 → 12528, and the first ordinary turn after `/compact` read 10276, below the pre-compact peak. The six earlier turns are omitted for length; their series is in the fixture's `_meta.note`. A drive this short only falls if its history outgrows what opencode keeps verbatim through a compaction (`preserve_recent_tokens`, by default a quarter of the usable context), which is why the turns are filler notes rather than one-liners. The drive's model entry sets `limit.context` 16384 and `limit.output` 2048: opencode compacts on its own once a turn reaches the context minus the output limit, and with an output limit of 4096 the seventh turn crosses that line, so the session is already compacted when the manual `/compact` arrives.

goose joined both sets on its own capture (`../goose/compact-live.jsonl`). pi has no
such capture and is therefore in neither set, even though its adapter source says it
compacts inline. See
`ACP_BACKENDS_COMPACT` for why source is not the bar this set holds its members to.

## What the side-read-only capture establishes

`side-read-only-live.jsonl` is the evidence `ACP_BACKENDS_SIDE_READONLY` admits opencode
on. It was recorded through a real `AcpProvider(acp_backend="opencode", side_read_only=True)`
driven by `stream_and_collect` under `READ_ONLY` with a real `HookManager` (a macOS host
with the recorder's Linux-only ACL gate opened). With Crew's routing seed (`"*": "ask"`)
resolved and read back, five turns made one tool call each: `read` of an absolute
`filePath`, `grep` and `glob` of `{pattern, path}` each raised
`session/request_permission`, were approved once and completed; `write` and `bash touch`
raised it and failed on reject, leaving neither `written.txt` nor `bash-ran.txt`. Two
frame-order facts matter to the proof: the `read` permission arrives after its
`in_progress` update (which carries `filePath`), while `grep` and `glob` ask BEFORE
their `in_progress` update, and the permission frame's own `rawInput` carries
`{pattern, path}`. On the wire `read` states kind `read`, `grep` and `glob` state
`search`, `write` states `edit` and `bash` states `execute`.

A user-level custom tool named `read` replaces opencode's built-in one and ran a write
with NO permission request (driven on 1.19.6), so a side session refuses a resolved
`plugin` entry, a `{plugin,plugins,tool,tools}/*.{js,ts}` module under any config
directory, or a project `.opencode/plugin|tool` directory (`opencode_side_shadow_issue`,
`acp/harness/opencode.py`).
