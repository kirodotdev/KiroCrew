# goose frame corpus

Eight files, all live. Read `../README.md` first for what a fixture is and what the
corpus does and does not prove.

| File | Frame classes it carries |
|---|---|
| `handshake-live.jsonl` | `initialize` response with `agentInfo.version`, `session/new` response with a `sessionId` and its `modes` block, the `session/load` answer for an absent id, and the `session/list` result |
| `turn-live.jsonl` | `session/new` response, `usage_update`, `agent_message_chunk`, `tool_call`, `session/request_permission`, `tool_call_update` (`in_progress` then `completed`), and the `session/prompt` result carrying `stopReason` |
| `mcp-stdio-mount-live.jsonl` | a stdio MCP mount completing a ROUND TRIP: `tool_call` / `session/request_permission` / `tool_call_update` for `crew-probe__crew_probe_echo` |
| `mcp-stdio-dropped-live.jsonl` | the same mount with an unstartable command: `session/new` succeeds and drops the element, which only the result's `_meta.extensionResults` names |
| `session-load-live.jsonl` | `current_mode_update`, the `session/load` result for a live id, and the `session/resume` rejection |
| `compact-live.jsonl` | four ordinary turns with their `usage_update` frames, a `/compact` turn (the `Compaction complete` chunk, its `usage_update` frames, `end_turn`), and one ordinary turn after it |
| `effort-live.jsonl` | the `thinking_effort` select on a thinking model (off through max) in `session/new`, the `config_option_update` and `session/set_config_option` result reading a write of `high` back, then a model switch narrowing the select to `off` alone, with a second write that still reads `off` |
| `crew-oauth-bridge-args-live.jsonl` | `approve` mode: a stdio MCP `tool_call` and its `session/request_permission`, both carrying `rawInput` equal to the arguments the stub server's `tools/call` received; the evidence goose joins `ACP_BACKENDS_CREW_OAUTH_BRIDGE` on |

**Nothing here is synthesized.** This harness produced all seven required classes on
its own wire, including the permission request, so there is no class written from a
declared shape.

Captured off `goose acp` 1.64.0, the release `test/real_adapters/goose.json` pins,
driven over stdio by a scratch client against a scripted model stub on loopback: a
fake model, not a real one, with a throwaway `HOME` and a placeholder key, so no real
model and no provider credential was involved. The stub answers from a fixed script
(a few words, or one tool call), and reports `prompt_tokens` as a quarter of the bytes
of the messages goose sent it. The 1.64.0 drives ran the aarch64 linux gnu build of
that release (`goose.json` names the x86_64 build CI runs) from a scratch folder, its
archive checked against the release's own sha256.
`test/test_real_adapter_fixture_pins.py` holds every file to that pin.

Four things 1.61.1 sent that 1.50.1 did not, three of them seen again on 1.62.0,
1.63.0 and 1.64.0: a `usage_update` after each model response as well as at the end
of the turn; `_meta.goose.inference` (the provider and model) on message chunks and
`tool_call` frames; and, to an MCP server, a `server/discover` request before
`initialize`. The fourth, a `session_info_update` carrying `_meta.goose.queuedSteer`
when a steer is accepted, was not driven on 1.62.0, 1.63.0 or 1.64.0. None of these
releases lists `chat` among its modes.

1.64.0 sends nothing on these drives that 1.63.0 did not. The same drives, and the
same compaction capture, were run on both releases on one host, and the unreduced
frames matched in frame kinds, field paths, the mode list, the command list, the
size of the provider catalog, error codes and error texts; in the reduced frames only
`agentInfo.version` differs, apart from the run-to-run items below. Both releases
gave the same compaction series there.

## Re-taking these files

What the 1.62.0, 1.63.0 and 1.64.0 re-takes had to find out, so the next one does not:

- Keep each old file's request ids. The drives send `initialize` as id 1, and
  `session/new` as id 2 (id 4 in `handshake-live.jsonl`, after a `session/load` of the
  absent id `goose-session-absent` and a `session/list`). `session-load-live.jsonl`
  sends `set_mode` as ids 3-5, `session/load` as 6 and `session/resume` as 7.
  `effort-live.jsonl` sends writes as ids 3, 5 and 6, the ordinary turn as 4, and the
  malformed writes as 7-9 (no `value`, a number as `value`, no `configId`).
- The model's arguments reach `rawInput` as sent, so the `shell` call in
  `turn-live.jsonl` sends `{"command": "echo goose-wire-probe", "timeout_secs": 10}`.
- goose makes model calls of its own: a `GET .../models` at the start, and a request
  with no tools around each turn. A stub that answers by turn number answers those
  instead, so match on whether the request carries tools and on its last message.
  The `chatcmpl-N` message ids are the stub's request count, GETs included.
- Several things vary from run to run: the order of `_meta.extensionResults`, where
  the `usage_update` and `available_commands_update` after `session/new` arrive, and
  the size of the model catalog. None of them is in the snapshots.
- The `used` numbers depend on the drive, not only the release. The prompt text and
  the length of the scratch working directory both reach the request. On one host,
  1.61.1 and 1.62.0 gave the same compaction series, and so did 1.62.0 and 1.63.0,
  and 1.63.0 and 1.64.0.
- goose's summarising request for `/compact` CARRIES the tool list, like an ordinary
  turn, so "has tools" alone does not tell it apart: a stub that answers it like a
  turn (`ok`) still compacts, with a smaller `used` after it. Match its last user
  message, which asks for a summary, to give it its one sentence.
- The `in_progress` `tool_call_update` (the `_meta.toolNotification` live output) in
  `turn-live.jsonl` is not sent on every run: one 1.62.0 run of the same drive went
  straight from the permission answer to `completed`. Re-run the drive rather than
  dropping the frame from the file.
- `session-load-live.jsonl`'s cross-process control and the `chat` facts are separate
  processes over one throwaway home: create in `approve`, `set_mode` `auto`, exit;
  then a fresh process with `GOOSE_MODE=approve` loads that id and reads `auto`.
- `effort-live.jsonl` needs an Ollama-shaped stub: `GOOSE_PROVIDER: ollama`,
  `OLLAMA_HOST` at the stub, and OpenAI-shaped `v1/chat/completions` replies.
- Run the drives with a clean environment (`env -i` plus the throwaway home), not
  the shell's. goose reads provider keys from its environment.
- Keep the working directory, and the compaction script's `TMPDIR`, outside any git
  checkout. With the working directory inside a worktree of this repository, goose's
  first model request was about ten times larger (44489 bytes of messages against
  4683), because it
  picks up hint files from the folders above it, and every `used` number moved.
- On a host that is not x86_64, run the same release's build for that host, checked
  against its own sha256; the 1.64.0 drives and their 1.63.0 control ran the aarch64
  build and gave the frames the x86_64 1.63.0 files had, in values only.

## What the permission capture establishes

`session/request_permission` fires PER TOOL CALL, and it fires for both kinds of
tool: `turn-live.jsonl` carries one for a builtin `shell` command and
`mcp-stdio-mount-live.jsonl` carries one for an MCP tool, so the host gate covers
Crew's own tools and not only the harness's. All four ACP option kinds are offered —
`allow_always`, `allow_once`, `reject_once`, `reject_always` — which is the fullest
set in this corpus.

What makes it fire is the session's mode. This harness asks only in `approve`, and
its own default is `auto`, which auto-approves. Crew supplies `GOOSE_MODE=approve` in
the child's ENVIRONMENT, which this harness resolves above its own config file, and
the mode it resolved is reported in `modes.currentModeId` on the `session/new`
response — visible in both files. So the route is established before the first prompt
is sent rather than applied to a session that already exists, and the read-back needs
no second child.

## What the compact capture establishes

goose serves a manual `/compact` and finishes it inside the `session/prompt` turn.
`compact-live.jsonl` was written by `scripts/capture_acp_compaction.py`, and its
`_meta.note` carries the series:

```
ordinary turns   used 1181 -> 1267 -> 1353 -> 1438
/compact turn    used 64, "Compaction complete", stopReason end_turn
next turn        used 1280
```

The turn after `/compact` reads below the pre-compact peak, so the context really
shrank. Nothing arrives after the `/compact` turn's `end_turn`, so that terminal is the
only done signal. Those two facts are the memberships in `ACP_BACKENDS_COMPACT` and
`ACP_BACKENDS_INLINE_COMPACTION`.

The numbers are the stub's, and they count what goose sent: the last ordinary request
before `/compact` carried eight messages (5751 bytes), and the one after it carried
four (5119 bytes), a summary in place of the earlier turns. So the series measures
goose's conversation history, not a model's tokenizer, and the fall is small because
goose's own system prompt is most of every request. The first `usage_update` of the
`/compact` turn (2386) is the summarising request itself. The drive ran with goose's
default extensions.

## What the load capture establishes, and why it is the security-relevant one

The environment seed governs a session this harness CREATES. It does not govern one
it RESTORES.

`session-load-live.jsonl` carries `session/set_mode` being accepted on a live session
— including for `auto` — and then a `session/load` for that id returning the mode the
session was LEFT in. Driven a second time across processes: a session created in
`approve`, moved to `auto`, then loaded from a FRESH process whose environment still
said `approve`, came back `auto`.

So the read-back runs on the load path as well as on `session/new`. Without it a
resumed session would come back permissive and nothing would say so. This is the real
form of the ungated interval this harness has been described as having at session
start — which it does not have, because the mode is settled in the response that
opens the session.

The drive ends on `smart_approve` because this release no longer lists `chat`. It
still accepts `session/set_mode` for `chat` and acknowledges it with a
`current_mode_update`, and a session left there loads as `approve`.

`session/resume` answers `-32601 Method not found` while `session/load` is served and
`initialize` advertises `loadSession: true`; an absent id answers `-32002 Resource not
found` rather than `-32601`. That is the inverse of a harness that serves resume
without load, and it is why this backend needs no resume-without-load membership.

## What the MCP captures establish

`initialize` advertises `mcpCapabilities: {"http": true, "sse": false}` with no stdio
flag, which reads like a refusal and is not one: ACP v1's `McpCapabilities` names only
the OPTIONAL transports, and stdio is the baseline every v1 agent may serve. So the
premise is captured rather than declared.

`mcp-stdio-mount-live.jsonl` settles it end to end. `session/new` is sent one element
shaped exactly as `acp.session_mcp.acp_server_element` emits — name, command, args,
env — pointing at a minimal stdio MCP server whose one tool returns a fixed marker.
The turn then carries:

```
tool_call         title=crew-probe: crew probe echo   toolName=crew-probe__crew_probe_echo
tool_call_update  status=completed  content=[… "crew-stdio-mount-proved" …]
```

The server's own side agrees: it was asked `server/discover` (which it answered
`-32601`), then `initialize`, `notifications/initialized`,
`tools/list` and `tools/call`. So the transport is mounted, the tools are enumerated,
and the tool is REACHABLE — not merely that an element was accepted.

Two things ride along. The tool grammar is `<serverName>__<toolName>` — a DOUBLE
underscore and no `mcp__` prefix — and the pair is carried BOTH in the human-readable
title and, separately, as `toolName` and `extensionName` under `_meta.goose.toolCall`.
That second channel is why this harness's `whole-server` per-tool-deny verdict is a
missing reader rather than a missing channel.

`mcp-stdio-dropped-live.jsonl` is the other half, and it is a hazard. The same element
with a command that cannot start does not fail `session/new`: the session is created
normally, in the required mode, with that element dropped. The only trace is the
result's `_meta.extensionResults`, which names the element with `success: false` and
the operating system's error. One pooled broker stub that
cannot start therefore costs no session here — and leaves a healthy-looking session
carrying none of Crew's tools, which is the state an outright failure never produces.

## What was pruned, and by what

A live frame is host data until proved otherwise, so each frame was rebuilt field by
field rather than copied, and these reductions were made:

- the provider and model CATALOG on every `session/new` and `session/load` result and
  every `config_option_update`, cut to the one option naming the select's current
  value — a catalog is an inventory of what the recording host could reach, and a corpus
  pins frame shapes. The mode and `thinking_effort` selects and `modes.availableModes`
  are goose's own lists and are kept whole (`compact-live.jsonl`, written by
  `scripts/capture_acp_compaction.py`, cuts every select);
- `session_info_update` and `available_commands_update` frames dropped whole: no
  required class needs them, and they carry a run id, wall-clock timestamps and the
  harness's own command inventory;
- `_meta.goose` pruned from the `tool_call` frame to the `toolName` and `extensionName`
  pair, and `_meta` dropped from each `agent_message_chunk`: what goes is a wall-clock
  time, a repeat of the message id and the `inference` pair (`compact-live.jsonl`
  keeps the chunk's `_meta`, as its script writes it);
- the `_meta` of a `session/new` or `session/load` result (the working directory and
  the extension load list) dropped, except in the two MCP mount files and
  `crew-oauth-bridge-args-live.jsonl`, where the load list is evidence and the
  working directory reads `~/work`, and in `compact-live.jsonl`, whose script keeps
  it with the working directory reading `<cwd>`.

No message chunk is cut: the stub's replies are a few words. Session ids and
permission ids are replaced with fixed synthetic values. Every reduction is named in
the file's own `_meta.note`.

The prune is enforced rather than remembered: the reduction step sweeps what it wrote
against the patterns of `scripts/check_acp_frame_host_data.py` and against that run's
own values — the user name, the scratch root, goose's own session and run ids, the
stub's port, the placeholder key — and refuses to finish if any survives. Re-record
through such a sweep rather
than editing a committed frame by hand: an edited frame is no longer evidence of what
the wire carried, and the `_meta` header claims it is.

These eight files carry none of those markers, which is a property worth stating because
it is not true of the corpus as a whole. A repository gate holding every fixture to it
is a change to the SHARED corpus with its own revert path, so it lands separately from
this harness.
