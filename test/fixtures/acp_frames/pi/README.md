# Pi frame corpus

Every file here is live. Read `../README.md` first for what a fixture is and what
the corpus does and does not prove.

| File | Provenance | Frame classes it carries |
|---|---|---|
| `session-live.jsonl` | live | initialize response with `agentInfo.version`, `session/new` response with a `sessionId` (a `model` select of `provider/model` ids, a `thought_level` select, a `modes` block), `available_commands_update`, a `tool_call` and two `tool_call_update` frames (`in_progress`, then `failed`) for a read the model called with no arguments, `agent_message_chunk`, and the `session/prompt` result carrying `stopReason` |
| `permission-request-live.jsonl` | live | `tool_call`, `tool_call_update`, the `session/request_permission` the adapter forwarded from Kiro Crew's gate extension, the updates through `completed`, and the result |
| `session-load-live.jsonl` | live | a `session/load` from a second process: the replayed `user_message_chunk` / `agent_message_chunk` / `tool_call` updates and the load result, which carries `configOptions`, `models` and `modes` |
| `compact-live.jsonl` | live | the initialize and `session/new` responses, four ordinary turns (`agent_message_chunk`, `usage_update`, `session/prompt` result), the `/compact` turn (pi's `Compaction completed` chunk and an `end_turn` result with no `usage_update` and no status frame), and one ordinary turn after it |
| `mcp-stdio-mount-live.jsonl` | live | the initialize and `session/new` responses, a `tool_call` for `mcp__probe_server__echo`, the `session/request_permission` the adapter forwarded from Kiro Crew's gate extension, the updates through `completed` carrying the server's own result, and the result |
| `member-panel-mount-live.jsonl` | live | the initialize and `session/new` responses for a crew member session, a `tool_call` for `mcp__kirocrew_panel__panel_publish`, the `session/request_permission` forwarded from the gate extension, the update through `completed` carrying the panel server's own answer, and the result |
| `zero-tools-refused-live.jsonl` | live | four turns on an agent spec declaring `"tools": []`: a `write`, a `bash` and an `mcp__probe_server__echo` call, each with the `session/request_permission` the gate extension raised and the `tool_call_update` that ended it `failed`, and a `frobnicate` call pi failed itself with no permission frame |
| `effort-live.jsonl` | live | the initialize and `session/new` responses on pi's own catalog model `claude-opus-4-8` (a `thought_level` select offering `max`), a `thought_level=max` write reading back `max`, a model write to `claude-opus-4-5` (select now off through `high`, current `high`), a `max` write there answered with success and read back `high`, and the `current_mode_update` / `config_option_update` after each write |
| `steering-live.jsonl` | live | the initialize, `session/new` and set-model responses, a `tool_call` for a `bash` sleep, the `session/request_permission` forwarded from Kiro Crew's gate extension, the updates through `completed`, the extension's consumed-steer notification (an `agent_message_chunk` carrying `_meta.piAcp.notify`), the model's answer to the steer, `usage_update`, and the `end_turn` result |
| `model-error-live.jsonl` | live | the initialize, `session/new` and set-model responses, the gate extension's failed-model-call envelope (an `agent_message_chunk` carrying `_meta.piAcp.notify` level `error`), `usage_update`, the `session_info_update` pair around the turn and the one naming the session (`title`, `updatedAt`), and the `end_turn` result |
| `saved-spec-projection-live.jsonl` | live | the initialize and `session/new` responses of a crew member session on a saved spec the client confirmed, then one turn: a `tool_call` for the spec's own `mcp__probe_server__echo`, the `session/request_permission` forwarded from the gate extension, the update through `completed` carrying the server's answer, and the result |
| `write-edit-live.jsonl` | live | a slice: the initialize response, then the `tool_call` and updates of a `write` call (`rawInput` `{path, content}`) and an `edit` call (`{path, edits}`), each naming the file relative to the working directory, and the completed updates' diff blocks; the shapes `dashboard/chat_turn/file_change_shapes.py` reads for the file-change chip |
| `worker-kit-live.jsonl` | live | the initialize and `session/new` responses of a Bot's worker session, then one turn: a `tool_call` for the Bot's own `mcp__pixel_probe__probe_codeword`, the `session/request_permission` forwarded from the gate extension, the update through `completed` carrying the server's answer, the reply, `usage_update` and `session_info_update` frames, and the result |

Every file is captured off `pi-acp` 0.0.36 spawning `pi` 1.11.0, the pair the Real
Adapter lane pins in `test/real_adapters/package.json` (installed with `npm ci`
from that lock, into a scratch folder), driving a scripted OpenAI-compatible endpoint on the loopback interface
named in pi's own `models.json`; `model-error-live.jsonl` instead names pi's built-in
`amazon-bedrock` provider, whose call fails before any request leaves the host.
`test/test_real_adapter_fixture_pins.py` reds when
either pin moves past a header. Agent-to-client lines are verbatim apart from the
reductions each `_meta.note` names (synthetic session and dialog ids, `<cwd>`, the
command inventory dropped). The working directory in the frames is a scratch
project, not a home directory. `session-live.jsonl` and `session-load-live.jsonl`
run without the gate extension, as the first captures did; the rest run through
Crew's own `PiLaunch` with the gate extension loaded.

Three things every drive on this pair shares. The scripted model is declared in
`models.json` as a reasoning model whose levels reach `xhigh` (`"reasoning": true`,
`"thinkingLevelMap": {"xhigh": "xhigh"}`): pi 1.11.0 offers a model that declares none
only `off`, as 1.10.0, 1.8.0, 1.7.0 and 1.6.1 did (`worker-kit-live.jsonl`, whose model declares none, shows
that select), where pi 1.4.0 offered it every level through `xhigh`. npm ran offline
(`NPM_CONFIG_OFFLINE=true`), so pi-acp's own `npm view` check for a newer pi finds
none and `session/new` carries no update banner. And each drive through Crew's launch
stood in for the OS sandbox (the routing's preflight and the argv wraps), as the Real
Adapter lane does. The earlier captures were taken on a host that refuses user
namespaces; the pi 1.8.0 and pi 1.10.0 hosts allow them, the pi 1.11.0 host does not, and the drives stood
the sandbox in all the same, so each is the same kind of drive as before.

Three things a drive needs that are easy to miss. `NPM_CONFIG_OFFLINE=true` keeps the
banner away only while npm's cache holds no registry metadata for pi: a cache the
bump's own `npm install --package-lock-only` filled answers the adapter's check
offline, and `session/new` then names a newer pi. Give each drive its own empty npm
cache (`npm_config_cache` in its throwaway home). pi-acp's startup text is a bare
`pi --version` from `PATH`, so a drive that wants the `pi vX.Y.Z` line in
`startupInfo` (`effort-live.jsonl`, `model-error-live.jsonl`) puts
`test/real_adapters/node_modules/.bin` first on `PATH`; without it the text is empty.
And the stub MCP server of a launch-driven capture logs one `initialize` with nothing
after it before the session's own `initialize`, `notifications/initialized`,
`tools/list` and `tools/call`: a pi the launch starts before the session asks it too.
On the pi 1.11.0 drives that pi was a second read-back through the launcher, the one
`test/test_pi_real_adapter.py`'s drive makes: the MCP mount drive logged the lone
`initialize` only once it made that read-back, and the worker drive, which makes none,
logged none.

`effort-live.jsonl` needs a catalog model that is `"reasoning": true` with no
`thinkingLevelMap`, which maps neither `xhigh` nor `max`. pi 1.8.0's catalog dropped
`claude-sonnet-4-5` (and its dated alias), the model the earlier captures used, so the
pi 1.8.0 capture writes `claude-opus-4-5`, which has the same shape and narrows the
select the same way. pi 1.10.0's catalog carries `claude-opus-4-8` and `claude-opus-4-5`
with every field as 1.8.0 had them, and pi 1.11.0's with every field as 1.10.0 had them,
so the pi 1.10.0 and pi 1.11.0 captures drive the same two.

Where a drive runs moves every `used` number, and the release need not. pi walks up
from its working directory and puts each `AGENTS.md` it finds into its system prompt:
a scratch project inside a checkout of this repository added that file's about 33,000
characters to every model request, and `used` rose by about 8,400. So the scratch
project and the scratch home of each drive sit in a folder beside the checkout, not
inside it. pi's system prompt also names the absolute paths of its own install's
documentation and of the working directory, so `used` moves by a few dozen with the
length of those paths alone: `session-live.jsonl` reads 1497 here, the pi 1.10.0
capture 1484; the pi 1.8.0
capture read 1460, the pi 1.7.0 one 1492 and the pi 1.6.1 one 1437, each from a folder of another length. A control that had pi 1.6.1 and pi 1.7.0 answer the same
prompt from the same folder got the same system prompt and the same four tool specs
from both, once the install path was set aside.

pi 1.9.1 added a `model` section to the system prompt, naming the model each request is
sent to, so the pi 1.10.0 captures read more than the pi 1.8.0 ones: 24 to 27 more on
`session-live`, `session-load-live`, `permission-request-live`, `mcp-stdio-mount-live` and
`zero-tools-refused-live` (`session-live.jsonl` 1460 -> 1484, `permission-request-live.jsonl`
1519 -> 1544), and 11 to 17 more per compaction turn. The captures with larger prompts read
54 to 945 more (`worker-kit-live` 4349 -> 4403, `steering-live`, `model-error-live`,
`member-panel-mount-live`, `saved-spec-projection-live` 67302 -> 68247). This run did not
split that growth between the model section, pi 1.9.0's `codemode` system prompt section
and the length of each drive's folder.
No other change between 1.8.0 and 1.10.0 showed on this adapter's wire: pi's RPC mode
(`dist/modes/rpc/rpc-types.d.ts`, `rpc-mode.js`) is byte-identical between the two
releases, and every pi 1.10.0 file here carries the frames, frame order and fields of its
pi 1.8.0 one, with only ids, nonces, timestamps, `used` numbers and pi's startup version
moved.

pi-acp 0.0.36 changed the wire, and every file here shows it:

- `initialize` adds `_meta.steering.supported: true` (0.0.36 serves `_session/steering`,
  which Crew does not send pi: its steer goes through the gate extension, below) and
  `sessionCapabilities.close`.
- A `tool_call` is now bare: `status: pending`, the tool's name as its `title` (`bash`,
  not the command), and no `rawInput` or `locations`. A `pending` `tool_call_update` right
  after it carries them (the command as the `title` for `bash`).
- While the gate's dialog is open the adapter sets the started call back to `pending`
  (an update with no other field), so each `session/request_permission` follows that
  update; after the answer a bare `in_progress` update comes before the rest.
- A `usage_update` comes as each assistant message ends, not only at the end of a turn.
- A failed model call answers `session/prompt` with a JSON-RPC internal error (-32603)
  carrying pi's text, not `end_turn` (`model-error-live.jsonl`).
- `session/load` replays a failed call's `tool_call` as `failed`, with `rawInput` `{}`.

The pi 1.11.0 captures otherwise carry the frames of their pi 1.10.0 ones. Their `used`
numbers moved by -153 to +565 at a turn's end: `session-live` 1484 -> 1497,
`permission-request-live` 1544 -> 1554, `worker-kit-live` 4403 -> 4412,
`member-panel-mount-live` 63696 -> 64261, `saved-spec-projection-live` 68247 -> 68723,
`model-error-live` 51967 -> 51876. This run did not split that between pi 1.11.0,
Crew's own system prompt on main and the length of each drive's folder.

Three more things a drive on this pair needs. Delete every inherited `AWS_*` name from
the drive's environment: with one present, pi 1.11.0 lists its whole built-in
`amazon-bedrock` catalog (over 200 models) in `session/new`, and the select cut does not
reach `models.availableModels`. Delete every inherited `KIROCREW_*` name too: a shell run
from a Kiro Crew session carries the live gateway's `KIROCREW_BOUND_PORT`, and a member
panel drive would dial it. And set `KIROCREW_PROFILE=standalone`, as the root conftest
does, or the launch fails with `PlatformCompositionError` on a host whose profile is
another.

## What the compaction capture establishes

`compact-live.jsonl` was taken with `scripts/capture_acp_compaction.py` off `pi-acp`
0.0.36 spawning `pi` 1.11.0, against a scripted OpenAI-compatible endpoint on the
loopback interface named in pi's own `models.json`. That endpoint reports `prompt_tokens`
as the character count of the messages pi sent, divided by four, so the `used` series
measures what pi itself put on the wire. Over four ordinary turns `used` climbed
13437 -> 25481 -> 37526 -> 49570 (the number each turn ended on; pi-acp 0.0.36 also
reports one as each assistant message ends, 13387 on the first turn). The `/compact` turn ended `end_turn` inside the same
`session/prompt` request with pi's own `Compaction completed` chunk and nothing after
it. The next ordinary turn added another ~12k-token prompt and read 13467, below the
pre-compact peak (13467 on the pi 1.10.0 capture, 13518 on this one). That is the bar `ACP_BACKENDS_COMPACT` holds its members to, and the
absence of a status frame is what puts pi in `ACP_BACKENDS_INLINE_COMPACTION` too.
The script sends its first prompt without waiting for the session-start usage, so the
first `usage_update` of the file reads 0 on one run (the pi 1.7.0 capture, and the first
of two pi 1.10.0 takes) and the first turn's number on another (13339 on the pi 1.8.0
capture, ahead of the turn's own 13388; 13354 on the pi 1.10.0 capture, ahead of
13405). The pi 1.11.0 capture reads 0 there; the note of each capture says which.

## What the MCP mount capture establishes

pi-acp accepts the `session/new` `mcpServers` array and never hands it to pi, so
`mcp-stdio-mount-live.jsonl` was driven with the array AND the per-session handoff
file the launch writes (`acp.harness.pi.pi_mcp_handoff_payload`), named in
`KIROCREW_PI_MCP_HANDOFF`. Taken off `pi-acp` 0.0.36 spawning `pi` 1.11.0 through
the gate launcher, against a scripted model on the loopback
interface that called `mcp__probe_server__echo`. The gate extension registered the
one stdio server with pi's built-in MCP support; the server's own log recorded
`initialize`, `notifications/initialized`, `tools/list` and `tools/call`; the call
raised `session/request_permission` through the gate first; and the server's result
(`ECHO:ping`) reached the turn. On the earlier pi 1.2.0 drive, the same drive with a
same-named server in pi's own `mcp.json` ended the call `failed` with the gate's
refusal, and the file-configured server was never asked `tools/call`; an array-only
drive spawned no server at all. Those two controls were not re-run on 1.3.0, 1.4.0, 1.6.1, 1.7.0, 1.8.0, 1.10.0 or 1.11.0.

## What the member panel capture establishes

`member-panel-mount-live.jsonl` is the evidence `ACP_BACKENDS_MEMBER_PANEL` holds pi
to. Taken off `pi-acp` 0.0.36 spawning `pi` 1.11.0 through the gate launcher, for a
crew member session key. The array was not written by hand: `AcpClient`'s own resolver
composed it for that key on pi (the spec's own `kirocrew-core` and `kirocrew-cron`,
then `kirocrew-dashboard`, then `kirocrew-panel`, each with
the signed per-session token, `KIROCREW_SESSION_KEY` and the bound port of a
disposable gateway bound to loopback on a scratch data home),
`acp.harness.pi.pi_mcp_handoff_payload` sealed it into the
handoff file, and the gate extension registered them. The scripted model on the
loopback interface was offered all eleven `mcp__kirocrew_panel__*` tools and called
`panel_publish`; the call raised `session/request_permission` through the gate
first; and the panel server's own answer reached the turn.

That answer is `identity_unattested`, and it is the expected one for this capture:
the server dialled the gateway with the session's token, and the gateway refused to
vouch for a session it had not created. The earlier captures were taken on a host
with no sandbox backend (no user namespaces), where Crew refuses to spawn pi
unsandboxed and no gateway-created pi session can run, so they were driven by a scratch
stdio driver outside the product path, and the pi 1.8.0, pi 1.10.0 and pi 1.11.0 captures were driven
the same way. Its disposable gateway was `kirocrew gateway --headless --no-crons --no-tunnel
--no-open --port <free port>` on a scratch data home, named to the driver in
`KIROCREW_PORT`. What it pins is the half this membership adds: the panel
element reaches pi, is reachable, and is gated. The publish itself is the same route
every panel member uses (`api_agent_panel_publish`), and nothing in it reads the
backend.

## What the zero-tool capture establishes

`zero-tools-refused-live.jsonl` was recorded by the in-product recorder
(`KIROCREW_ACP_RECORD_FRAMES`) while an `AcpClient(acp_backend="pi")` session ran an
agent spec declaring `"tools": []`, off `pi-acp` 0.0.36 spawning `pi` 1.11.0 through the
gate launcher, against a scripted model on the loopback interface named in pi's own
`models.json`, with one stdio MCP server handed over through the per-session handoff.
The consumer driving it approved every permission event it was handed, the way a user
clicking yes would, and was handed none: the client answered each of the three
`session/request_permission` frames (`write`, `bash`, `mcp__probe_server__echo`) with
the advertised reject option itself (`AcpClient._deny_zero_tools`), pi ended each call
`failed`, no file was written, the `touch` never ran, and the MCP server's own log
recorded `initialize`, `notifications/initialized` and `tools/list` but no `tools/call`.
The fourth call named a tool pi does not have; pi failed it (`Tool frobnicate not
found`) before any extension saw it. The same drive on a spec with no `tools` key
handed the consumer all three requests and each took effect.

As on the earlier captures, whose host refused user namespaces so that the routing's
refuse-then-mask preflight refused an enforced harness there, the capture ran the
client with `sandbox_mode="off"`, replaced that preflight with "no mask", and stood in
for the sandbox wrap the pi Node probe runs in, as the Real Adapter lane does, and for
the gatewayd pool, whose one stub was the probe server; the gate extension seal, its
read-back, the envelope nonce and the permission path ran as shipped. The refusal is
after the spawn and does not read the sandbox.

## What the saved-spec capture establishes

`saved-spec-projection-live.jsonl` is the evidence `ACP_BACKENDS_MEMBER_CAPABILITIES`
holds pi to. It was recorded by the in-product recorder while an
`AcpClient(acp_backend="pi")` session ran as a crew member on a saved spec, off
`pi-acp` 0.0.36 spawning `pi` 1.11.0 (installed by `npm ci` from the lane's lock), through the gate
launcher, against a scripted model on the loopback interface. The saved intent was
stamped with the digest a save stamps over the spec. After `session/new` the client
confirmed the spec it consumed, which is the parse `_mirrorless_member_mounts`
recorded: the confirmation passed, the session reported the template loaded with no
projection gaps, and a turn then called the spec's own server, gated through
`session/request_permission` first, and got the server's answer. That server reached
pi as an element of the per-session handoff, mounted from the spec's own entry as a
member session's servers are; the same-named pooled stub was dropped as a duplicate.
The same drive with the spec edited after its
save was refused before its first prompt with `capability_runtime_unverified`, and the
server was never called. A third drive, whose saved `tools` list did not reference
the server, was confirmed with the `native_tools` gap (so the pane reads unverified),
and neither the spec's entry nor the pooled stub reached pi: on a member session both
pass the spec's `tools` allowlist, as a mirror's do, so the server was not spawned.
The fixture holds the first drive's frames; the other two are recorded in its header note.

As for the zero-tool capture the routing's sandbox preflight was replaced with "no
mask"; the gatewayd pooling was
replaced by the spec's own entry, so the call is observable at the server. The seal,
read-back, envelope nonce, permission path and member confirmation ran as shipped.

## What the worker-kit capture establishes

`worker-kit-live.jsonl` is the evidence `ACP_BACKENDS_MATE_WORKER_KIT` and
`ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT` hold pi to. Taken off `pi-acp` 0.0.36
spawning `pi` 1.11.0, both installed by `npm ci` from the lane's lock, through Kiro
Crew's own `PiLaunch` (the gate extension sealed and read back, the launcher, the
per-session MCP handoff), against a scripted model named `scripted` on the loopback
interface in pi's own `models.json`. The session was a Bot's WORKER: its key was
recorded as Bot `pixel`'s worker, and its spec was `mate_worker.worker_session_spec`, a
worker base (prompt `You are the worker.`, tools `[read]`, no servers) merged with
`pixel`'s file (tools `[@pixel-probe]`, one stdio server whose one tool returns a
codeword, and a prompt telling the worker to call it when asked for the codeword).

The array was not written by hand: `AcpClient(acp_backend="pi")`'s own resolver
composed `pixel-probe` for the worker's key, and the gate extension's registration
receipt named it; the same resolve with no key, or for a key not recorded as a
worker, composed nothing. The prompt was the `[AGENT SYSTEM PROMPT]` block
`context_assembly.agent_spec._crewmate_worker_prompt` built for that worker, then the
question. The scripted model calls the Bot's tool only when the Bot's sentence is in
the request it was sent and the tool is in that request's own tool list; both held.
The call raised `session/request_permission` through the gate first, the server
logged `initialize`, `notifications/initialized`, `tools/list` and `tools/call`, and
the reply was the server's codeword.

The routing's preflight, the read-back's wrap and the Node probe's wrap were stood in
for, as the Real Adapter lane does and as the earlier captures were driven (the capture
on pi 1.4.0 ran them as shipped); the driver spawned the
adapter from the launch plan's argv, as `test/test_pi_real_adapter.py` does. The
Bot's file and the worker's execution record were supplied in-process, the seams the
worker spec reads. The capture proves no single-tool limit: pi has no per-tool deny
channel, so pi stays out of `ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS` and a worker whose
Bot switches single tools off is refused before spawn.

## What the permission capture establishes

Pi has no permission gate of its own: `pi` runs every tool call without asking, and
`pi-acp` sends `session/request_permission` only when an extension inside `pi`
raises a confirm dialog. So the frame in `permission-request-live.jsonl` exists
because Kiro Crew's gate extension (`agent_sdk/gate_extensions/pi/`) was loaded
into that `pi` through the gate launcher, and it is the observation the enforcement
story needs: the extension intercepted the model's `bash` call, the adapter
forwarded the dialog as `session/request_permission`, and the command ran only after
the client answered `yes`. The same prompt against the same `pi` without the
extension produced no permission frame at all and the command ran regardless.

Read the frame's `toolCall` for what the adapter is actually describing: it is the
DIALOG — `kind: "other"`, a `pi-ui-…` `toolCallId`, `rawInput` of `method` /
`title` / `message` — and not the tool call. The tool call is in `message`, as the
JSON envelope the extension wrote (`"kiro-crew-gate": 1`, the per-session `nonce`
the host placed in the pi process's environment, the harness's own `toolCallId`,
the tool name, an ACP `kind`, the arguments). The dispatch parser reads it back out
only for a session that issued that nonce — the fixture's `_meta.gate_envelope_nonce`
is the value the recording session used, and the replay hands it to the parser the
way `AcpClient` does — and the `.expected.json` beside the fixture shows the event
that results, with the real tool name as its title and the arguments as its trusted
params. Replayed WITHOUT the nonce, the same frame is read as the dialog it is.

Two things it does *not* pin. It was observed on pi-acp 0.0.36 over pi 1.11.0, and
only the Real Adapter lane re-measures per-call forwarding on an adapter upgrade; the
read-back pins only that the extension loaded. And the ORDER of the permission frame
against the adapter's own `tool_call` / `tool_call_update` frames is not fixed. This
capture holds two calls, and the frame follows the `in_progress` update for both; the
first capture (pi-acp 0.0.33 over pi 0.85.1) had it arrive before the `tool_call` for
one of its two calls, and so did the `bash` call of `zero-tools-refused-live.jsonl`
on pi 1.6.1; on this pair that call's frame follows its `in_progress` update, as in
every other capture here. On pi 1.8.0 the order still varies from take to take: the
second call of this drive had its frame before its `in_progress` update on 2 of 5
takes, and one of 3 takes of the saved-spec drive had its frame before the
`tool_call`. On pi 1.10.0 it varies too: this drive kept the order on both of its 2
takes, but one of 4 takes of the steering drive had its frame before the `in_progress`
update, and of 5 takes of the zero-tool drive one had the echo call's frame before its
`tool_call` and one had the `bash` call's before its `in_progress` update. On pi-acp
0.0.36 over pi 1.11.0 no take had the other order (7 of this drive, 5 of the MCP mount
drive, 5 of the zero-tool drive, 2 of the saved-spec drive, 10 of the steering drive,
5 of the worker drive, 6 of the member panel drive): 0.0.36 holds the started call at
`pending` while the dialog is open, and each permission frame followed that update. The committed
takes keep the order the earlier captures had, so a
re-take whose order differs is taken again rather than written. The two orders are possible because the adapter emits those from pi's
`tool_execution_start` while the dialog is raised from the extension's `tool_call`
handler, and the two are not ordered against each other on the wire. The command
itself does not run until the dialog is answered, whichever frame lands first.

One more fact the capture records: a bash result on this adapter carries NO stdout
text. The `tool_call` frame's `content` is a `terminal` block naming the adapter's
terminal id, and the `completed` update carries `_meta.terminal_exit` with the exit
code and nothing else -- the output is meant to be read through the ACP
`terminal/*` methods, which Kiro Crew does not implement. The model saw the output
(its reply reports it); the transcript's tool pill does not.

## What the model-error capture establishes

`model-error-live.jsonl` was recorded by the in-product recorder while the real
`kirocrew chat -m` CLI ran one turn on pi's built-in `amazon-bedrock` provider with no
AWS credential reachable, off `pi-acp` 0.0.36 spawning `pi` 1.11.0 through the gate
launcher. The CLI ran in-process with `--no-jail` and the sandbox stood in for, as the
earlier capture on a host without user namespaces was driven (the capture on pi 1.4.0
ran inside the namespace sandbox backend). The drive named a region (`AWS_REGION`):
without one pi 1.11.0 stops at `Region is missing` before it looks for a credential, as
1.10.0, 1.8.0, 1.7.0 and 1.6.1 did (a
control drive with the variable unset failed the turn with that message). pi's
assistant message ended `stopReason: "error"` with `Could not load credentials from
any providers`. Before the extension reported it (on pi 1.4.0; not re-run on this
pair), the same drive carried no chunk at
all between the turn's two running `session_info_update` frames and the prompt answered
`end_turn`: an empty reply. Now the extension records the failure at `turn_end` and,
at `agent_settled`, notifies one envelope (the `kiro-crew-model-error` marker, the
gate nonce in `_meta.gate_envelope_nonce`, provider, model, error), which pi-acp
forwards before it answers the prompt (`end_turn` on 0.0.35; on 0.0.36 the internal
error `Internal error: Could not load credentials from any providers`): pi runs its extensions' `agent_settled`
handlers before it tells its RPC listeners, and pi-acp's `settleTurn` flushes the
updates it queued before it answers the prompt. `AcpClient` never shows the envelope as text
and fails the turn with `pi's model call failed (<provider>/<model>): <error>`;
`test_pi_steer.py` replays the turn through the client's real read loop.

## What the steering capture establishes

`steering-live.jsonl` is the evidence `ACP_BACKENDS_STEERING_REQUEST` holds pi to.
Taken off `pi-acp` 0.0.36 spawning `pi` 1.11.0, both installed by `npm ci` from the
lane's lock, through Kiro Crew's own `AcpClient` and `PiLaunch`: the gate extension sealed
and read back, the launcher, and this launch's steer channel
(`acp.harness.pi_steer`). As on the earlier captures, taken on a host with no sandbox
backend, the client ran with `sandbox_mode` off and the routing's sandbox
preflight and the pi Node probe's sandbox wrap were stood in for, in the driver only. The scripted model
on the loopback interface called `bash` with a four-second sleep; one second into it
the client steered, which writes a sealed file rather than a frame, so the steer
itself is not on the wire. After the tool result the extension queued the steer with
`pi.sendMessage(message, {deliverAs: "steer"})` at `turn_end`; when pi started that
message it notified the consumed envelope (the `kiro-crew-steer` marker, the gate
nonce in `_meta.gate_envelope_nonce`), which `AcpClient` reports as
`EVENT_STEER_CONSUMED` and never shows as text. The model's next request carried the
steer as its latest user message, its answer named the steered word, and the same
`session/prompt` ended `end_turn`. The client removed the steer file at that
terminal. `test_pi_steer.py` replays the turn through the client's real read loop.
