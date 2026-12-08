# Copilot CLI frame corpus

Six live files. Read `../README.md` first for what a fixture is and what the
corpus does and does not prove.

| File | Frame classes it carries |
|---|---|
| `handshake-live.jsonl` | `initialize` response with `agentInfo.version`, the `session/new` response with its `mode`, `model`, `reasoning_effort` and `allow_all` selects and `modes` block, `session/set_config_option` answers (including the two `-32602` refusals), `current_mode_update`, `config_option_update`, and an `/allow-all on` prompt the harness answers itself |
| `turn-live.jsonl` | `session/new` response, `usage_update`, `agent_message_chunk`, `tool_call`, `session/request_permission`, `tool_call_update` (`completed` and `failed`), and `session/prompt` results carrying `stopReason` |
| `mcp-stdio-mount-live.jsonl` | a stdio MCP server supplied at launch completing a ROUND TRIP: `tool_call` / `session/request_permission` / `tool_call_update` for the probe server's `marker` tool, then an edit-tool call that also asks |
| `session-load-live.jsonl` | a SECOND process's `session/load`: the conversation replayed as `user_message_chunk` / `tool_call` / `tool_call_update` / `agent_message_chunk` before the answer, which carries `models`, `configOptions` and `modes`, then a prompt answered from the restored history |
| `compact-live.jsonl` | three ordinary turns with their `usage_update`, a `/compact` turn (the `Compacted conversation history` chunk and `end_turn`, then its `usage_update`), and one ordinary turn after it |
| `model-effort-live.jsonl` | on an account whose plan offers model choice: the `initialize` response, the `session/new` response with its `models` block and `model` and `reasoning_effort` selects, the answer to a switch onto `auto` (no `reasoning_effort` select) and the `-32602` refusal of an effort write there, the answer to a switch onto `claude-sonnet-5` and its `config_option_update`, an effort write that reads back, and a prompt ending `end_turn` |

**Every file is live.** `mcp-stdio-mount-live.jsonl` was captured off Copilot CLI
1.0.100 and the other five off 1.0.122 (`@github/copilot`, `copilot --acp --stdio`),
driven directly over stdio, signed in
through the host's GitHub CLI login, which Copilot CLI reads as its lowest-priority
credential source. Session and tool-call ids are replaced with fixed synthetic
values and the recording host's scratch directory with `/work/copilot-probe`;
`available_commands_update`, `session_info_update` and `agent_thought_chunk` frames
are dropped (the host's command and skill inventory, the prompt's own title, and the
model's private reasoning). The 1.0.122 account offers model choice, so in those
five files the model catalog is cut to the models the file uses and each model
entry's `_meta` (usage multiplier, enablement, price category) is removed: that is
the account's entitlement list, which `../README.md` says a review removes. Crew
reads no model entry's `_meta`, so every frame Crew reads is as the wire carried it.
Each file's `_meta.note` says the same.

`mcp-stdio-mount-live.jsonl` is still the 1.0.100 capture. The account that recorded
1.0.122 has an organization policy that turns MCP servers off, so the re-take needs
an account whose policy allows them.

## What the permission capture establishes

`session/request_permission` fires PER TOOL CALL while `allow_all` is `off`, for a
builtin shell command and edit (`turn-live.jsonl`, `mcp-stdio-mount-live.jsonl`) and
for an MCP tool, so the host gate covers Crew's own tools and not only the harness's.
A `reject_once` answer fails the call with `code: rejected`. A file VIEW inside the
session's own directory runs without asking, the same residual Codex has.

What turns the asking off is the `allow_all` session config option. It is advertised
on every `session/new` and `session/load`, so Crew writes `off` before the first
prompt (`Routing.SESSION_CONFIG`). A restored session comes back as it was left, and
a prompt beginning `/allow-all`, `/yolo` or `/permissions allow-all` turns it on. The
`config_option_update` saying so arrives outside the command's turn: only on the next
config write on 1.0.100, and just after the command's `end_turn` on 1.0.122
(`handshake-live.jsonl`) -- which is why Crew refuses every slash command outside a short allowlist before the prompt
reaches the wire (`ACP_BACKEND_PROMPT_COMMAND_ALLOWLIST`), and stops the harness if a
session reports `allow_all` on or the `autopilot` mode mid-session
(`ACP_BACKEND_FORBIDDEN_MODES`).

## What the MCP capture establishes

Copilot CLI accepts only `http` and `sse` elements in the `session/new`
`mcpServers` array; a stdio element there is dropped with a line in its own log and
nothing on the wire. A stdio server named in `--additional-mcp-config` at launch is
started and served, which is how Crew mounts its stdio servers for this harness
(`acp/harness/copilot.py`).

## What the compact capture establishes

```
ordinary turns   used 37705 -> 50756 -> 62664
/compact turn    "Compacted conversation history ...", stopReason end_turn, then used 37593
next turn        used 38840
```

The turn after `/compact` reads below the pre-compact peak, and the `/compact` turn's
chunk lands before its `end_turn` with no status frame after it. Those two facts are
the memberships in `ACP_BACKENDS_COMPACT` and `ACP_BACKENDS_INLINE_COMPACTION`. The
turn's own `usage_update` arrives after its `end_turn`, so Crew reads it with the next
turn.

## What the model and effort capture establishes

`model-effort-live.jsonl` is the evidence for `ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION`
and `ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION` membership: on a plan with model choice,
`session/new` advertises a `model` select and a `reasoning_effort` select, and the
setting is per model. The answer to a switch onto `auto` carries no
`reasoning_effort` select, and an effort write there answers `-32602` "This model
does not support reasoning_effort configuration" (`effort_refused_by_model`, which
`_is_config_value_rejection` reads before the bare `-32602`, so no lower level is
tried). After a switch onto `claude-sonnet-5` the select is back, and a write of
`high` reads back. `mcp-stdio-mount-live.jsonl`, on a 1.0.100 account with only
`auto`, advertises neither select.
