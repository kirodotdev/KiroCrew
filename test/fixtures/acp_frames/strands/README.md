# Strands captures: how each drive is rebuilt

The ten scripted-model drives are in the repo: `scripts/capture_strands_frames.py`
(the eight stdio drives, `cancel-*`, `mcp-relaunch-*` and `compact*`) and
`scripts/capture_strands_recorder_frames.py` (the two in-product recorder drives). Each
writes to `build/strands-captures/`; review a capture and move it in by hand. The
Bedrock drives (`cancel-midturn`, `mcp-stdio-mount`, `permission-deny-allow`,
`session-load`, `user-project-tools`) need a sign-in and are not in the repo. Each
`_meta.note` says what its drive did; this page holds what a re-take has to know beyond
that.

## Common to every drive

- Run the CLI from the lane: `test/real_adapters/node_modules/.bin/strands`, with Node 22.12
  or newer first on `PATH`, and give the project a `.venv` beside its `agent.py` (a link to
  the lane's environment built from `strands-requirements.txt` works).
- Keep the project folder outside the Kiro Crew checkout. A project inside it was not
  served on 0.7.0: `session/new` answered -32603 `read ECONNRESET`.
- A scripted project exports `create_agent(**overrides)` that merges the CLI's
  overrides into its own `create_harness(...)` options, and `agent = create_agent()`.
  An `agent = strands_harness.create_harness(...)` line alone is refused at
  `session/new` ("not a direct agent = create_harness(...) definition").
- The scripted model is a `strands.models.model.Model` whose `stream` yields
  Bedrock-style events (`messageStart`, `contentBlockStart`/`Delta`/`Stop`,
  `messageStop`, `metadata` with zero usage), so usage stays all zeros.
- Turn off the CLI's own discovery as Crew does: `STRANDS_CLI_MCP_DISCOVERY=off`,
  `STRANDS_CLI_SKILL_DISCOVERY=off`.
- A stdio MCP server for a drive: the lane's environment has `mcp` 2.x, where
  `FastMCP` is `mcp.server.mcpserver.MCPServer`.
- The harness adds to each turn: the user message carries a `<system-reminder>` text
  block after the prompt, and after a turn its memory calls the model again with
  "Extract facts from the following transcript". A scripted model has to take the
  prompt from the text before the reminder, and answer the memory call (it answers `[]`).
- A drive hook (an interrupt before a tool) goes on with `agent.hooks.add_hook(...)`
  after `create_harness`; its `plugins` option takes `Plugin` objects, not hook
  providers.

## Drives through Crew's gate module

Give `--agent` a byte copy of
`src/kiro_crew/agent_sdk/gate_extensions/strands/kiro_crew_strands_gate.py` named
`agent.py`, in a folder with the `.venv`. The operator project sits in a folder of its
own with no `.venv` (the fingerprint covers every file in it). Set
`KIROCREW_STRANDS_PROJECT` to its `agent.py`, `KIROCREW_STRANDS_PROJECT_SHA256` to
`strands_project_pin.project_fingerprint(<agent.py>)[0]`, and
`KIROCREW_STRANDS_GATE_SESSION`, `KIROCREW_STRANDS_GATE_MARKER` and
`KIROCREW_STRANDS_STATE_DIR` to a nonce, a marker path and a state folder. Blank the
nonce in the capture.

## In-product recorder drives

`side-read-only-live.jsonl` and `saved-spec-projection-live.jsonl` come from Crew's own
client in a driver process: a throwaway `KIROCREW_HOME` whose `config.json` sets
`agent.acp_backend`, `agent.strands_project` and `agent.strands_project_sha256`, a
`.venv` link in `<KIROCREW_HOME>/pi-gate/strands/`, and the lane's `.bin` on `PATH`.
Where the host has no user namespaces, call `stand_in_for_the_sandbox()` from
`test/real_adapters/harness_probe/drive.py` first. `KIROCREW_ACP_RECORD_FRAMES` must
be a physical path (no symlink on the way) to an owner-only (0700) folder, or the
recorder turns itself off. The member capture's spec goes in `<HOME>/.kiro/agents/`.

## What 0.7.0 changed in these files

The CLI's project-mode files (`cli/acp-python.js`, `cli/acp.js`, `cli/acp-events.js`,
`project/worker.py`) are byte-identical between 0.6.0 and 0.7.0. The visible change is
strands-harness 0.7.0's defaults: a project built with `builtin_tools=[]` is also offered
`manage_background_task` and `search_memory` (0.6.0 offered `retrieve_context` and
`skills`), which the relaunch captures' tool lists show.

## What 0.7.1 changed in these files

The CLI's ACP and project-mode files are byte-identical between 0.7.0 and 0.7.1, and
strands-harness 0.8.0 offers the same tools as 0.7.0. The six stdio captures re-taken on
0.7.1 carry the same frames as on 0.7.0 but for `agentInfo.version`.

In `side-read-only-live.jsonl` the harness's `read` result changed: 0.8.0 no longer adds
an empty numbered line after a file's last line (`"     1\tkumquat-6"`, was
`"     1\tkumquat-6\n     2\t"`). `saved-spec-projection-live.jsonl` changed only in
`agentInfo.version`.
