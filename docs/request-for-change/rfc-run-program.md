---
title: Chain tool calls in one program step, with every call through the tool gate
summary: "Nothing built; it changes no code. Acceptance requested from a maintainer. Verified at `50c7d6eee84`: a chat's tool results reach the model one call at a time, only script crons let agent-written code call tools (`ScriptContext.call_tool` through `cron_script_mcp.KeptMcpServers`, which asks `permission_floor.refusal_for` and refuses only a deny), and the default spec pre-approves the whole `@kirocrew-core` server (`config/defaults.json`). Proposes `run_program`, an off-by-default `kirocrew-core` tool: a run gets the verdict the chat's own shell call of its start command gets (allow, an in-band Allow or Deny ask showing the program, as the browser's `js` op asks, or deny), then runs in a child with the chat shell's sandbox plan, and the gateway judges and sends each `ctx.call_tool` through the same tool gate as a direct call; only the return value reaches the model. Phase 1 runs read-only calls the gate already auto-approves, capped at 120 s, 100 calls and an 8,000-character result."
status: draft
author: jingchaodev
created: 2026-12-16
last-audited: 2026-12-17
audited-at: 7c34131a1e1
doc-pr: 54538
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Chain tool calls in one program step (`run_program`)

- Status: draft. Nothing is built, and this document changes no code. Acceptance
  requested from a maintainer.
- Code read at `50c7d6eee84` (main, 2026-12-16). The numbers in section 2.2 were
  measured the same day. The status was checked again at `7c34131a1e1`
  (2026-12-17): nothing named `run_program` is on main.
- The [2026-12-17 decision](../decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md)
  drops kiro-cli. So the kiro-cli cases in 6.2, 6.5, 6.7, 7 and 10 read as main at
  `50c7d6eee84`. They drop out when that removal ships, and the one rule in 6.5
  stays as written.
- There is no issue: [#54538](https://github.com/kirodotdev/KiroCrew/pull/54538) is
  the proposal.

## 1. Summary

A chat, or a Bot's worker, makes its tool calls one at a time. Each result goes back
to the model before the next call. A task over 30 items costs 30 model steps and
puts 30 results in the context.

This RFC proposes `run_program`, a new `kirocrew-core` tool that is off by default.
The model writes one short Python program. Before anything runs, the run gets the
verdict Kiro Crew's gate gives the chat's own shell call of the command that starts
it. Where that verdict is ask, the gateway shows the program to the person on an
Allow or Deny card. Where it is allow, as it can be in Trust or YOLO or under a
trusted pattern or a shell grant the gate applies, the gateway shows no card. A
grant only the harness applies still asks (6.5). Kiro
Crew then runs the program in a sandboxed child process that reaches what the
chat's own shell reaches. Each tool call the program makes goes back to the gateway, which
judges it with the same tool gate as a direct call, sends it to the server and
writes the audit row. Only the program's return value goes back to the model.

The first core pull request (Phase 1) runs only read-only calls that the gate already
lets run with no person asked. A run is capped at 120 seconds, 100 calls and an
8,000-character result. A call that needs a person is refused inside the program,
and the model makes that call directly, where the chat's approval mode answers it as
it does today.

## 2. Problem

### 2.1 Who hits it

A person who gives a Bot or a chat a task over many items, or a chain of lookups
where each call needs the last result. For example:

- "Read these 30 Slack threads and list the ones that ask me something."
- "Check my 10 open PRs and list the ones with a red check."
- "For each open issue labelled bug, who commented last?"

The agent does each of these with one tool call per item. For a Bot this work runs
in its worker (`kirocrew-mate-worker`), which mounts the Bot's own MCP servers.

### 2.2 What it costs today

Measured on one long-running install, from the dashboard transcripts of the 1,238
chats written to in the 30 days to 2026-12-16 (their turns date from 2026-11-11 on).
A turn here runs from one incoming message, a person's or an automated wake, to the
next. There were 4,500 turns.

| Measure | Value |
|---|---|
| Turns with at least one MCP tool call | 4,112 |
| Turns with 10 or more MCP calls | 940 (median 22 calls, p90 106) |
| Turns with 10 or more calls to servers other than Kiro Crew's own | 417 (median 19 such calls) |
| Characters those 417 turns got back from those calls | median 72,258, p90 170,822 per turn |
| Turns that called one tool of such a server 5 or more times | 451 |

The character counts are a floor. Kiro Crew keeps at most 8,000 characters of each
tool result (`session_directive.MAX_TOOL_RESULT_CHARS`), and 4,295 results hit that
cut, so the model received more than the transcript holds.

Each such call costs a model step before the next call can start, and its whole
result stays in the context until a compaction drops it. Counting, sorting and
filtering are done by reading, and at scale reading misses items. The deepagents
interpreter guide notes that a model asked to work through hundreds of items tends
to cover only a sample of them.

### 2.3 What Kiro Crew has today

- **A chat calls tools one step at a time.** A model may ask for several independent
  calls in one step, but a chain where each call needs the last result takes one
  step per call.
- **Tool search lowers the cost of tool specs, not of results.** On KAS, deferred
  tools took the first request's MCP share from 156,746 characters to 0
  ([mcp](../architecture/mcp.md), "What belongs in `kirocrew-core`"). Open #30603
  and open #49968 are about specs too. Nothing shrinks what a call returns.
- **Only script crons let code an agent wrote call tools.** `ScriptContext.call_tool`
  (`cron_script_context.py`) sends each call through `KeptMcpServers`
  (`cron_script_mcp.py`). Since #43611 (for #43602) each call asks the tool gate
  through `_tool_gate_refusal`, which calls `permission_floor.refusal_for` with
  `security_only=False`, and a deny refuses it. That path serves a scheduled job,
  not a chat. No chat can start it, it starts servers from Crew's own spec
  (`kirocrew.json`) rather than the chat's agent, and it runs a call that no gate
  tier decides, because a cron has no approver.
- **One path already sends tool calls that no model made through the gateway.** An
  MCP App view calls its server's tools through `POST /api/mcp-apps/call`, which
  gatewayd judges against the governance ceiling and audits before it forwards the
  call (`mcp_gateway/app_call.py`). It serves app views, not programs.
- **Some harnesses have a code mode of their own.** Pi can expose MCP servers through
  its `codemode`. Kiro Crew turns that off for every server it hands pi
  (`exposure: "direct"` in `acp/harness/pi.py`, `_pi_mcp_server_config`). Codex has
  Code Mode. A runner inside a harness judges nested calls there, and Kiro Crew sees
  a nested call only if the harness asks. #51844 was this class of bug for direct
  calls, and #51866 sent those calls through Kiro Crew's gate.

## 3. What other projects ship

Sources were read on 2026-12-16. Their text is paraphrased.

| Project | What it ships | Approving the program | Each call inside it | Notes |
|---|---|---|---|---|
| GitHub Copilot, public preview from 2026-12-10 ([changelog](https://blog.github.com/changelog/2026-12-10-programmatic-tool-calling-in-github-copilot/), [docs](https://docs.github.com/en/copilot/concepts/prompting-and-context/programmatic-tool-calling)) | The model writes JavaScript for a `run_program` tool. It runs in a restricted JavaScript environment inside Copilot with no file, network or shell access of its own. Off by default. | A "Run program" prompt shows the code. Approving a program never approves its calls. [Copilot CLI 1.0.126-3](https://github.com/github/copilot-cli/releases/tag/v1.0.126-3) (2026-12-13) highlights the code in that prompt. | The same permission check, hooks and policies as a direct call, made when the program reaches the call. A call that needs approval pauses the program. `preToolUse` hooks see `run_program` and each call. | A program cannot call deferred tools, ask the user, start sub-agents or use skills. Text results only, and no undo. The timeline lists each call under the program. |
| Claude API, [programmatic tool calling](https://platform.claude.com/docs/en/agents-and-tools/tool-use/programmatic-tool-calling) | Claude writes Python in Anthropic's code execution container that calls the client's tools. A tool opts in with `allowed_callers`. | None in the API. | Each call pauses the code and comes back to the client as a `tool_use` block with a `caller` field, and the client runs it. | The docs say `allowed_callers` is guidance, not a security boundary. They report 11% better results with 24% fewer input tokens on two agentic search benchmarks. |
| Codex Code Mode | The model writes JavaScript cells that call tools. [rust-v0.178.0](https://github.com/openai/codex/releases/tag/rust-v0.178.0) (2026-12-15) carries Code Mode fixes, for example #66691. | not read | not read | [openai/codex#23411](https://github.com/openai/codex/issues/23411) reports a nested command that a PreToolUse hook should have denied running through Code Mode. |
| [fast-agent v0.10.85](https://github.com/evalstate/fast-agent/releases/tag/v0.10.85) (2026-12-16) | A sandbox step's transcript lists each MCP call the script made, numbered in start order. Printed output and the return value get separate rows. | not read | not read | Saved sessions can hold tool output the script never printed or returned, so the release says to treat them as private. |
| deepagents-code [0.2.24](https://github.com/langchain-ai/deepagents/releases/tag/deepagents-code%3D%3D0.2.24) (2026-12-13) | Programmatic tool calling from its QuickJS interpreter. [#8317](https://github.com/langchain-ai/deepagents/pull/8317) lets the allowlist name MCP tools by server. | not read | Only allowlisted tools are callable. | Its [interpreter guide](https://docs.langchain.com/oss/javascript/deepagents/interpreters) keeps shell and package work in a separate sandbox. |

What Kiro Crew takes from them:

- One tool, off by default, whose program the person can read before it runs.
- Every inner call judged as a direct call, at the moment the program reaches it.
- The calls shown in order under the program.
- An allowlist that starts narrow.
- The runner outside the harness, so a nested call cannot miss the gate.

Where Kiro Crew differs: Copilot and deepagents run the program in an interpreter
that has no access of its own. Kiro Crew has no such interpreter today. It has the
OS sandbox, which section 6.2 uses, and section 10 weighs the interpreter route.

## 4. Goals

1. A chat or a Bot's worker runs one program that makes many tool calls, and only
   the program's return value enters the chat.
2. Every tool call inside a program meets the gate a direct call from that chat
   meets: the deny tiers, the governance ceiling (`POLICY ∩ PROFILE`, tightest
   wins) and the grant tiers, under the chat's own identity.
3. A program reaches no more than the chat's own shell reaches.
4. Each inner call leaves the kind of audit row a direct call leaves, and the
   gateway writes it.
5. Wherever the chat's own shell call of the start command would ask a person (in
   Normal and Reads mode, unless a trusted pattern or a shell grant covers it), the
   person reads and approves the program before it runs, whatever the spec
   pre-approves for the outer call.
   The person can see each call it made afterwards.
6. Off by default, and Phase 1 runs read-only calls only.
7. One design for every harness, with no harness branch for inner calls.

## 5. Non-goals

- Long-running or background work. That is a script cron or a sub-agent.
- State kept from one program to the next.
- A program that asks the person, starts sub-agents, schedules work or changes the
  chat (`ask_question`, `spawn_*`, `cron_add`, `reset_conversation` and the other
  directive tools).
- In Phase 1, any call that needs a person's answer (Phase 4).
- A new interpreter, or a new sandbox seal (section 10).
- Any change to script crons, their call rules, or harness-native code modes.
- A new governance scope.

## 6. Design

### 6.1 One tool, one program, one result

`run_program` takes one argument, `program`. It is Python source of at most 8,000
characters that defines `def main(ctx):`. `ctx.call_tool(server, tool, args)`
calls a tool and returns its text, as it does in a script cron. A refused or failed
call raises `McpToolError` (`cron_script_mcp.py`), which the program may catch.
What `main` returns is the result: a string, or a value `json.dumps` accepts.

```python
import json


def main(ctx):
    # "chat", "list_threads" and "get_thread" stand for any server and its tools.
    threads = json.loads(ctx.call_tool("chat", "list_threads", {"days": 7}))
    asks = []
    for thread in threads:
        replies = json.loads(ctx.call_tool("chat", "get_thread", {"id": thread["id"]}))
        if any(r["to_me"] and r["text"].rstrip().endswith("?") for r in replies):
            asks.append(f'{thread["title"]}: {thread["url"]}')
    return "\n".join(asks) or "No thread asks you something."
```

The model gets one tool result of at most 8,000 characters (6.8). It opens with a
short call summary: how many calls ran, and each refused call with its reason (at
most 20 listed, then a count). The return value follows, cut to the room left, with
a note that gives its full length. A refusal the program caught still reaches the
model this way, and the model can then make that call directly. A non-text block in
an answer (an image) is dropped, as `ctx.call_tool` drops it for a script cron
(`cron_script_mcp._joined_text`).

The chat's Stop ends the run. The tool call's cancel reaches the `DeferredTool`'s
cancel hook, and the gateway kills the child and stops its servers. A run does not
survive a gateway restart, and the call then answers that the run ended. In both
cases the calls already made keep their effects.

### 6.2 Where the program runs

The gateway starts the program as a child process through the script-cron launcher
(`cron_script.run_script_sandboxed` and the owners beside it): the scrubbed
environment, the per-run scratch directory, the cgroup scope, the timeout that kills
the process group, and the redacted output tail. The gateway writes the program into
the run's own scratch directory, and the launcher imports it from there. Three things
differ from a cron run:

| | Script cron today | `run_program` |
|---|---|---|
| Sandbox | the `cc` tier for an ungranted run (`run_script_sandboxed`) | the plan the chat's own agent process is started with: its tier, the harness mask (`SpawnPlan.extra_hidden_dirs`), the session masks (`SandboxPolicy.session_masks`, through `acp.launch.resolve_session_masks`) and the operator's read-only layer |
| Channel to the gateway | an internal-secret file, a dial port and a signed session token (`cron_script_child_env.py`) | none of those. The child's stdin and stdout carry its calls, and the program gets a captured `sys.stdout`, as the launcher already binds its status line before a script body runs |
| Where a call runs | in the child, through its own `KeptMcpServers` | in the gateway, for the run (6.3) |

The sandbox row is goal 3. A looser plan would widen what the chat can reach. A
tighter one is a seal the design does not need, and AGENTS.md leaves the sandbox's
scope to the operator. A chat whose isolation the child cannot copy gets no run. One
such chat is a kiro-cli spawn whose sandbox is kiro-cli's own (the delegated path in
`sandbox_delegation.py`), which only a kiro-cli spawn can get.

The channel row keeps the program away from Kiro Crew's own routes. The internal
secret is a bearer credential for the gateway's internal API, and a program needs
none of it.

On a host where Kiro Crew has no OS sandbox (Windows, or `agent.sandbox: "off"`),
the program runs as the chat's shell runs there, unconfined. That follows from the
same rule, and it is one more reason the tool is off by default.

A program is Python with the shell's reach. So whether a chat may run one, and
whether a person must approve it first, is one rule: the run gets the verdict the
chat's own direct shell call of the start command gets, or a stricter one where only
the harness grants that call (6.5). A Bot's own chat has a
shell but mounts no user MCP server
([rfc-mate-owned-agent-config](rfc-mate-owned-agent-config.md) §5.0), so it has
little to chain.

### 6.3 How an inner call is judged

Each `ctx.call_tool` writes one request line on the call channel. For each request
the gateway takes these steps in order:

1. **Reach.** It looks the tool up in what the chat's agent may call directly, never
   in the program's text: the servers the session's spec mounts and its `tools`
   grant, less `excludedTools`, `disabledTools`, a `permissions` deny and a
   `managedToolPolicy` exclusion
   ([agent-spec-fields](../../src/kiro_crew/docs/agent-spec-fields.md)). For a Bot's
   worker that spec is the merged one the worker session runs
   (`mate_worker.worker_session_spec`). A tool the user switched off is refused as a
   script cron refuses it (`cron_script_mcp._switched_off_tools`).
2. **Arguments.** It runs the argument scan a script cron's call gets
   (`cron_script_context._scanned_tool_args`). An argument that reads as a
   credential, or that carries a URL the exfiltration scan flags, is refused rather
   than sent changed.
3. **Gate.** It builds the call as `cron_script_mcp._ScriptToolCall` does, with the
   trusted `(server, tool)` identity and the real arguments. It asks the gate the way
   `permission_floor.refusal_for(..., security_only=False)` asks it for a script
   cron: the same `HookManager`, built from the live config, under the chat's session
   key, agent and app, plus `trust_reads` when the chat's Reads mode is on, and with
   the spec inputs a direct MCP call from that chat carries. The spec's shell rows
   judge shell calls only, so they bind the start command instead (6.5). Unlike
   `refusal_for`, it keeps the whole verdict, its action and its tier, for step 5.
   Every deny tier, governance and the spec rows run before any grant
   (`hooks.GATE_TIERS`). A deny refuses the call with the gate's reason, and a gate
   that cannot be consulted refuses it too.
4. **Hooks.** It fires the PreToolUse hooks a direct call fires, the Hooks page's and
   the spec's own, matched on the trusted `@server/tool` name
   (`hook_runtime/hook_dispatch.py`, `permission_pre_tool_block`). A block refuses
   the call, and a hook that cannot run blocks it.
5. **Run rule.** Section 6.4.
6. **Limits.** Section 6.8.
7. **Dispatch.** It sends the call through a `KeptMcpServers` the gateway keeps for
   the run, so each server starts once per run. `McpToolClient` starts it under the
   launch rules of `_resolve_mcp_server`, given the session's spec in place of
   `kirocrew.json`, with the cgroup scope and the chat's session key on the server's
   environment. A local server is wrapped with the chat's sandbox plan (6.2), not the
   fixed `standard` tier `McpToolClient` uses today. So it reaches no more than the
   chat's own copy of that server: a shared backend runs at `standard`
   (`mcp_gateway/backend.py`), and a per-chat copy runs in the chat's own sandbox. A
   server the plan cannot wrap refuses the call. The servers stop when the run ends.
8. **Audit.** Section 6.6. Then the answer goes back to the child.

The gateway takes every step, so the program cannot skip the gate, the call count or
the audit row of a tool call. This matters because a server can hold access the
program's sandbox does not give it: a sign-in the server keeps, or `env` and
`headers` the gateway fills in from its own environment
(`cron_script_mcp._placeholder_source`). The gate on each call guards that access,
and it is the same gate a direct call meets. A program that starts a server by
itself is running a process in the sandbox, as the chat's shell can, and that
server has only what the sandbox gives it.

### 6.4 Which inner calls run in Phase 1

A call that passed steps 1 to 4 runs only when all of these hold:

- **The gate lets it run with no person asked.** The verdict is an auto-approve: an
  operator grant (`hooks.auto_approve_tools`), a person's "Always allow this tool"
  grant (`hooks.auto_approve_tool_identities`, `dashboard/always_allow_tool.py`), or
  the read-only classifier, which approves Kiro Crew's own read tools in Reads mode
  (`hooks._FIRST_PARTY_READ_ONLY_MCP_TOOLS`).
- **No surface rule sends it to a person.** A direct call that the gate
  auto-approves still goes to the card when a Bot's held rule covers it
  (`mate_held_rules.held_for`), when the turn is a card turn, or when a person must
  approve it whatever the mode (`person_ask.needs_person`); see
  `dashboard/chat_turn/tool_approval.py`. Any of these refuses the inner call.
- **It is read-only.** It is one of those five Kiro Crew tools, or a tool of another
  server whose `tools/list` entry sets `readOnlyHint: true` and does not set
  `destructiveHint: true` (MCP tool annotations).

Any other call is refused inside the program with a reason: "needs approval", "not
read-only", or the gate's own deny reason. Nothing waits for a person.

Three properties follow:

- **It is never wider than a direct call.** Each condition narrows what the gate
  already allows. A server cannot widen the rule by marking a write tool read-only,
  because the call still needs the gate's grant. Codex has that gap for direct calls,
  where a `readOnlyHint` tool runs unasked (#51863).
- **It reads neither the chat's Trust or YOLO nor the spec's own pre-approvals.** An
  agent spec's `allowedTools` and a server's `autoApprove` are applied inside some
  harnesses and nowhere on others: on a mirrored harness `autoApprove` travels
  nowhere, and every call reaches Kiro Crew's gate
  ([agent-spec-fields](../../src/kiro_crew/docs/agent-spec-fields.md)). Honoring
  them would make an inner call wider than the direct call on some harness. So a
  person who wants a program to make a call grants it the way the gate grants a
  direct call: an "Always allow this tool" click on the call's approval card, or an
  operator's `hooks.auto_approve_tools` entry. Phase 2 adds the same control to the
  run's own row.
- **It refuses in every mode, Trust and YOLO included.** It adds no card, and every
  direct call is answered as before, so a refused inner call becomes a direct call
  that the chat's mode answers. AGENTS.md ("YOLO and Trust stay unbound") forbids a
  new condition on what Trust or YOLO answer without a decision entry. This limit is
  on what a new tool carries, not on what a mode answers, but it is the maintainers'
  call: open question 3.

### 6.5 Governance

- **The tool.** `run_program` is an MCP tool, so the `mcp` and `tools` scopes govern
  it like any other tool. A policy or a profile that denies
  `@kirocrew-core/run_program` turns it off, and the tightest wins. The run route
  asks the `mcp` scope about it again before the child starts, so the deny holds on
  a harness where a spec grant kept the outer call from the gate (6.7). No new scope
  is needed.
- **The run gets the start command's verdict.** This is the one rule for who may run
  a program and when a person must approve it first. Before the child starts, the
  run route builds the command that starts the run (the interpreter and the run's
  file, never the program body) as a shell call of that chat. It asks the decision
  function that chat's own direct shell call goes through
  (`_decide_permission_request` in `dashboard/chat_turn/tool_approval.py`). Phase 1
  splits that function's verdict out so both callers share it, and the route never
  holds a copy of its checks. The run takes the verdict as it is:
  - allow: the run starts with no card;
  - ask: the in-band ask (6.7) shows the program, and the run waits for Allow;
  - deny: the run is refused with the same reason.

  Everything the direct call meets is in that verdict: the PreToolUse hooks it fires
  (`dashboard/chat_turn/pre_tool_gate.py`), the deny rules, governance's `commands`
  scope, the spec's shell rows that Kiro Crew enforces, a sub-agent's parent limits,
  a Bot's held rules, `person_ask`, a card turn, the chat's trusted patterns and its
  mode. A deny that a person could override on a direct call's card is a deny here
  (open question 3). The `sandbox.min_level` floor clamps the copied tier, as it
  clamps every spawn.
- **A trusted start command shows no card.** When one of the chat's live trusted
  patterns, or a shell grant the shared verdict applies, lets the chat's own shell
  call of the start command run unasked, the run's verdict is allow too. A pattern
  that trusts every call of the interpreter matches every run's start command, so
  every later program in that chat then runs with no card, exactly as that shell
  call would. The approval card's grant for one exact command is an exact-string
  match (`TrustDropdown.tsx`), and each run's file has its own path, so it covers
  one start command only. Its grant for every command of one base stores a pattern
  (`base_trust_patterns` in `trust_patterns.py`), so for the interpreter it covers
  every later run, as above. A grant the harness applies itself, or one that
  rests on a fact only the harness stamps on its own request (`kas_unmatched` in
  `platform/spec_denied_gate.py`), does not apply to the run's start command, so
  there the run still asks. Phase 1 adds nothing for this case. Whether to bind
  the verdict to the program's SHA-256 instead is open question 9.
- **A shell limit the gate cannot see turns the tool off.** Some harnesses apply part
  of a spec's shell limits themselves instead of asking Kiro Crew, so no verdict of
  Kiro Crew's gate includes them. kiro-cli enforces `toolsSettings` and runs the
  spec's own `preToolUse` hooks itself
  (`ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS` in `agent_sdk/backends_routing.py`
  leaves kiro-cli out on purpose). KAS enforces a spec shell `deny` rule it carries
  as its own. A chat whose agent grants no shell, or whose spec (for a Bot's worker,
  the merged spec) sets such a limit, gets no `run_program`: the tool is not listed
  for it, and the route refuses a call. A KAS shell `ask` rule is not such a limit,
  because it makes KAS ask Kiro Crew, whose verdict then covers the call. That is how
  KAS carries a Bot's held shell rule (`mate_held_rules.py`), so a held rule gives an
  ask here, as it does for a direct call. A `postToolUse` hook limits nothing.
- **One parity test** holds both rules (7, Phase 1). Over a table of chat setups, a
  run and a direct shell call of its start command get the same verdict from the
  same function, and a chat with a shell limit only its harness enforces gets no
  tool.
- **Each call.** Step 3 asks the gate under the chat's surface identity, so
  `POLICY ∩ PROFILE` applies to the call as to a direct call, before any grant.

### 6.6 Audit

| Event | Row |
|---|---|
| The `run_program` call | the rows every `kirocrew-core` call gets: the completed or failed row of `call_tool_with_logging`, and the gate's decision where the outer call reached the gate |
| Run start | a `tool_invocation` row: the chat's session key, operation `run_program`, the run id, the program's SHA-256 and size, the sandbox tier, and the start command's verdict with what decided it (a person's Allow on the ask, or the chat's mode or grant) |
| Each inner call | a `tool_invocation` row the gateway writes: operation `@server/tool`, `downstream_service` the server, `tool_kind` `run_program_call`, outcome completed, failed or refused, `request_id` `<run id>/<n>`, and in its metadata the gate tier that decided, the time taken and the answer size |
| A deny | the row the deciding tier writes for a direct call's deny (a `deny_event`, or a `governance_decision` for a governance deny), since `security_only=False` counts the decision as the chat's own |
| Run end | the outcome, the calls run and refused, and the seconds taken |

The rows carry no argument values, and SEL redacts string fields when it writes them
anyway ([sel](../system-specs/modules/sel.md)). A refusal's audit is best-effort: a
failed write never turns a refusal into a permission
([security deep dive](../architecture/security-deep-dive.md), Layer 5).

### 6.7 The program is approved in band

The approval of the outer `run_program` call cannot be the approval of the program.
The shipped default spec pre-approves the whole `@kirocrew-core` server in
`allowedTools` (`src/kiro_crew/config/defaults.json`), and a Bot's worker is built
from the same template (`agent_materialization/service_agents.py`,
`_install_mate_worker_agent`). On Kiro CLI and KAS such a call raises no permission
request, so no approval surface sees it. `dashboard/handlers/browser_card_ask.py`
says the same for the `browser` tool.

So the run route approves the run itself, before the child exists, the way the
browser's `js`, `cdp`, `http_get` and `upload` ops already ask in their op route
(`browser_card_ask.py`). The start command's verdict (6.5) decides what happens:

- On allow, the run starts with no card.
- On ask, the route opens a blocking agent ask on the caller's own dashboard chat with
  two choices, Allow and Deny, and no free-text box (`CHOICES_ONLY`). `run_program`
  parks on it as a `DeferredTool` and starts the run once the ask is answered Allow.
- On deny, the run is refused with the verdict's reason.
- The Allow is bound to the ask's id and the program's SHA-256 and is spent by one
  run, so one answer runs one program.
- Where nobody can answer, as the browser ask defines it (no dashboard chat, no open
  window), the run is refused.

The ask card cannot carry a program today. An agent ask is answered by its question
text, which is capped at 500 characters (`_ASK_MAX_QUESTION_LEN` in
`validation_parts/ask_question_card.py`), so the browser ask refuses a call longer
than `SHOWN_MAX` (500). `QuestionCard.tsx` also draws the
question as plain text, which drops line breaks, indentation and hidden characters.
(**As built, 2026-12-30:** a browser step's card shows a call of up to 20,200 characters whole,
with its line breaks and hidden characters drawn, and the answer route takes that question. An
agent's own question keeps the 500.)
So Phase 1 gives the ask a program field. The question stays one short fixed line.
The program goes in its own field, drawn by the approval card's input view
(`ApprovalInputText.tsx`): monospace, whitespace kept, and hidden characters drawn,
as #54061 made it. The program is redacted as every question card is, and one line
under it says that the program runs in this chat's sandbox, that each tool call is
checked like a direct call, and that calls that need approval are refused.

In Normal and Reads mode the verdict is ask, because the start command is not a
read-only shell call, unless a trusted pattern or a shell grant the gate applies lets
it run unasked (6.5). Every program reaches this route, whatever harness or grant
let the outer call through, so no harness needs a rule of its own. On a harness
where the outer call asks as well (Claude Code asks for a spec-granted tool unless
`hooks.auto_approve_tools` names it), that card comes first, as it does for the
browser ops (open question 8).

Neither card offers "Always allow this tool". The ask has only Allow and Deny, and
on the outer card `always_allow_tool.py` never offers a standing grant for a Kiro
Crew server (`REFUSAL_CREW_OWNED`). No two programs are the same.

### 6.8 Limits

| Limit | Phase 1 value | Why this value |
|---|---|---|
| Program size | 8,000 characters | A person reads the whole program on the card. |
| Result to the model | the whole tool result, summary and note included, at most 8,000 characters after the runner redacts it with the pass the ACP layer runs | `session_directive.MAX_TOOL_RESULT_CHARS` is where the chat cuts its copy, after redaction (`acp/_dispatch_parts/tool_result_events.py`). A result already redacted and under the cut keeps the chat's copy whole. |
| Wall clock | 120 s per run, for every part of it | Four times the script-cron default (`timeout=30` on `run_script_sandboxed`), which leaves time for servers to start. At the limit the child and its process group are killed and the kept servers stop. A local call already ends at the run's `answer_by`. A remote call's bridge is closed at the limit too, where today it waits up to `_REMOTE_ANSWER_SECS` (630 s) on its own. |
| Calls | 100 per run | The p90 of the turns with 10 or more MCP calls is 106 (2.2). |
| One answer handed to the program | 1,000,000 characters, cut with a marker | It bounds what the gateway relays per call. |
| Concurrency | one run per chat, and its calls one at a time | `KeptMcpServers` then keeps one server per name for the run. |
| Printed output | the last 16 KiB, redacted, kept for the row (`cron_script_redaction._MAX_SCRIPT_OUTPUT_TAIL`); sent to the model only when the program fails | The model needs the error, not the log. |
| Processes and memory | what every sandboxed spawn gets (`cgroup_scope_argv`, `popen_limited`) | No new number. |

These are constants in Phase 1. Whether operators need settings for them is open
question 4.

The run has one owner in the gateway, which ends the whole run on Stop, at the limit
and when the gateway stops. A child cannot count on its parent to kill it, so the
launcher also ends its own process once its parent is gone. The Phase 1 pull request
names how a run left by a gateway that died is reaped on each platform.

### 6.9 Harness parity

- **The approval and every inner check run in the gateway.** The start command's
  verdict (6.5), the in-band ask (6.7) and steps 1 to 8 (6.3) do not depend on how a
  harness approves the outer call, so
  they hold on every harness with no harness branch
  ([harness-parity](../system-specs/modules/harness-parity.md) H5, H6).
- **No harness approves the program on its own.** A whole-server grant, a Claude
  `allow` rule or a codex approve mode can at most let the outer call reach the run
  route, which still applies the start command's verdict (6.5). `run_program` also
  declares no `readOnlyHint`, since it is
  not read-only. Codex runs such a tool unasked (#51863), and Kiro Crew answers an
  Always allow on codex with allow-once (`acp/client_permissions.py`,
  `answered_once`).
- **Harness-native code modes** stay as they are. Kiro Crew keeps pi's off for the
  servers it hands pi. Whether to turn the others off in Kiro Crew sessions is open
  question 6.

### 6.10 Reuse of the script-cron call path

| Part | Reused as it is | Changed for `run_program` |
|---|---|---|
| Child launcher (`cron_script.run_script_sandboxed`, `cron_script_child_env.py`, `cron_script_procs.py`, `cron_script_redaction.py`) | the scrubbed environment, the scratch directory, the timeout kill, the process registry and cancel, the redacted output tail | the sandbox plan comes from the chat; no secret file, dial port or session token; stdin and stdout carry the calls |
| MCP client (`KeptMcpServers`, `McpToolClient`, `_resolve_mcp_server`) | one server per name for a run, the launch rules, the answer window, the remote bridge | the gateway hosts it for the run; servers come from the session's spec; a local server is wrapped with the chat's sandbox plan; a remote call ends at the run's deadline |
| Gate consult (`_tool_gate_refusal`, `permission_floor.refusal_for`) | the deny tiers, governance, the spec rows, fail closed | the chat's spec inputs and Reads flag, the PreToolUse hooks, and the run rule of 6.4 |
| Argument scan (`cron_script_context._scanned_tool_args`) | as it is | none |
| Body vet (`mcp_cron_vet._vet_script_contents`) | the whole-body detectors: a credential path, a secret environment name, an exfiltration URL | none |

Script crons keep their own rule: in a cron, a call that no tier decides still runs.

### 6.11 What the UI shows

Phase 1 adds the in-band ask (6.7), on the agent ask card the browser ops already
open plus a program field drawn by the approval input view, and the row title "Run
program" (`src/kiro_crew/data/mcp_tool_titles.json`).
The row shows the program as the call's input and the result with its call summary
as the output, as any MCP row does.

Phase 2 gives the run its own row. A sketch:

```text
Run program                                      12.4 s · 31 calls
▸ Program (24 lines)
  1  @chat/list_threads      ran        0.8 s    2.1 KB
  2  @chat/get_thread        ran        0.3 s    1.4 KB
  …
 31  @chat/post_reply        refused    not read-only
Result: 4 threads ask you something …
▸ Printed output (12 lines)
```

- While the program runs, the row shows the call count and the call in progress.
- Each call shows its number, `@server/tool`, the verdict with its reason, the time
  and the answer size. Opening a call shows its arguments, redacted.
- The answers are not shown and not stored, because they never entered the chat
  (open question 5).
- A call refused for want of a grant offers "Always allow this tool": the same
  control, route and refusals as the approval card. The next program can then make
  that call.
- The call list, without the answers, is kept with the transcript row of the
  `run_program` call, so the row reads the same after a reload or a restart
  ([history](../system-specs/modules/history.md)).

Every string goes through the i18n catalog.

## 7. Migration plan

Each phase is one pull request, ships on its own, and can be dropped.

**Phase 1: the tool (core).** Behind a new feature preview, `run_program`
(`config/sections_dashboard.py`, `FEATURE_PREVIEW_FLAGS`; Settings > Developer >
Feature previews), off by default. It adds a `program` domain under
`src/kiro_crew/mcp_tools/`: a catalog descriptor whose `advertised()` reads the
preview, as `code_channels` does, and a handler that resolves the caller with
`mcp_core.require_strict_session_key()` and returns a `DeferredTool`. It adds a
gateway route, registered as [route-access](../system-specs/modules/route-access.md)
says, that starts a run and reports on it, keyed by session. No module global holds
a run (`test/test_mcp_tool_modules_stateless.py`). It adds the in-band ask (6.7) with
its program field, a frontend change whose pull request carries screenshots, the
runner (6.2 to 6.8), a tool description that names the run rule and the limits,
the title, and the spec updates (mcp, security, learn-cron-dashboard,
harness-parity). Exit criteria, each a test:

- With the preview off, `run_program` is not listed and a call to it is refused.
- On the default agent in Normal mode, where `@kirocrew-core` is pre-approved whole,
  a call opens the Allow or Deny ask and starts no child until Allow. An ask answered
  for one program does not run another.
- A program's call that the gate denies (an `auto_deny_tools` glob, or a governance
  `mcp` deny) raises inside the program, leaves the gate's deny row, and starts no
  server.
- A call the gate would ask about is refused with "needs approval". A granted call
  without `readOnlyHint` is refused with "not read-only". A granted read-only call
  runs.
- A request for a server the chat's agent does not mount, or for a tool its spec
  excludes, is refused.
- A PreToolUse hook that blocks the tool blocks the inner call.
- A tool a Bot's held rule covers is refused with "needs approval", even when a grant
  covers it.
- The 101st call raises. A run past 120 s is killed with its process group, its kept
  servers stop, and a remote call still open is closed.
- A child whose gateway is killed ends by itself within 5 s.
- An 8,000-character program shows whole on the ask, with its line breaks and
  indentation, and a hidden character in it (U+202E) is drawn.
- The parity test of 6.5. For each chat setup in one table (Normal, Reads, Trust,
  YOLO; a deny rule on the interpreter; a shell allowlist Kiro Crew enforces; a
  PreToolUse hook that blocks the shell; a Bot's held shell rule under Trust, on KAS
  carried as an `ask` rule; a person-only rule; a card turn; a trusted pattern that
  covers the start command), a run and a direct shell call of its start command get
  the same verdict from the same function. A chat with no shell, or with a shell
  limit only its harness enforces (kiro-cli `toolsSettings` or a spec `preToolUse`
  hook, a KAS shell `deny` rule), gets no tool.
- A local server started for a `strict` chat runs under the `strict` plan.
- A result with a refused call and a long return value stays under the cut, with the
  summary whole.
- The child holds no internal secret, dial port or session token.
- Each inner call leaves one SEL row, written by the gateway.

**Phase 2: the run row (frontend).** Section 6.11. Exit: a browser test on a recorded
run shows the calls, their verdicts and the grant control, with screenshots in the
pull request.

**Phase 3: calls beyond read-only.** Drop the read-only condition of 6.4, and add a
closed list of Kiro Crew tools a program never calls: `run_program` itself, the
`control` and `spawn` domains, the `cron_*` tools, `request_server` and the directive
tools. Blocked on open question 2.

**Phase 4: calls that need a person.** A call the gate leaves to the chat's approval
path pauses the program and goes down that path: the chat's mode answers it, or the
person gets a card, as in Copilot. Blocked on open question 3.

## 8. Backward compatibility

Compatible. The tool is new and off by default. With the preview off, nothing is
listed, started or stored. Script crons keep their rules, and no setting, route or
record a user has today changes meaning.

## 9. Security considerations

- **Threat.** Text the model reads (a web page, a thread, a file) talks it into a
  program that leaks data or does damage
  ([security deep dive](../architecture/security-deep-dive.md), "Threat model").
- **What bounds the program's own code.** The chat's sandbox plan (6.2) and the start
  command's verdict (6.5). Where the chat's own shell call of that command would ask,
  the person reads the program on the in-band ask (6.7). A program is a script file
  and one shell command in one step. A chat can already write a file and run it with
  the shell, and the run gets that shell call's verdict, or a stricter one where only
  the harness grants the call (6.5). Like a cron script body, a
  program is never handed to the command-text deny rules (AGENTS.md, "A cron script
  body is never a shell-gate subject"); it gets the whole-body detectors only
  (6.10). Residual: what the program's own code does, a subprocess or a socket, is
  seen by no command-text rule, as for any script the agent writes and runs.
- **What bounds its tool calls.** The gate, which the gateway runs for every call
  (6.3), and Phase 1's narrow run rule (6.4). This is the control that guards a
  server's own access, which the sandbox does not.
- **Data from one tool to another.** Copilot's docs warn that a program can pass what
  one tool read to another tool without the model seeing it. In Phase 1 every inner
  call is read-only, so no inner call can send it on. The program's own code can
  still send it over the network, as the chat's shell can
  ([security deep dive](../architecture/security-deep-dive.md), "No network egress
  control by default"). Phase 3 must weigh this before it widens the calls.
- **No new listener or credential.** The child talks over its own pipes. It gets no
  port, no secret and no token, and no route is added for it. The route the tool's
  steps call is a gateway route behind the existing internal caller check.
- **Audit integrity.** The gateway writes every row, so the program can neither skip
  nor forge them. A script cron's rows, by contrast, are written inside the child
  (`ScriptContext._audit_tool_call`).
- **Resources.** The limits of 6.8, and the cgroup ceilings every sandboxed spawn
  gets.
- **What an operator can do.** Leave the preview off. Deny
  `@kirocrew-core/run_program` in the `mcp` scope. Deny a tool to programs and direct
  calls alike with `hooks.auto_deny_tools`. List a tool in `hooks.confirm_tools`,
  which asks for it on every call, so a program never runs it. The one exception is
  a first-party app's own server, whose grant tier does not read that list for direct
  calls either (`_tier_app_own_server`).

## 10. Alternatives considered

- **A runtime with no access of its own.** Copilot's JavaScript environment,
  deepagents on QuickJS, or a restricted Python interpreter such as Pydantic's
  [Monty](https://github.com/pydantic/monty), where files, the environment and the
  network do not exist. It would let agents without a shell use programs, and the
  gate would become the only way a program acts. It needs a new compiled dependency
  on every platform Kiro Crew ships for, and it runs a subset of the language. It is
  not Phase 1; see open question 1.
- **Let the outer call's approval approve the program.** The default spec
  pre-approves every `kirocrew-core` tool on Kiro CLI and KAS (6.7), so in Normal
  mode a program would run with no card.
- **Serve `run_program` from a server no spec grants whole**, as `kirocrew-computer`
  is served. The outer call would then ask on Kiro CLI and KAS, but the approval
  would still depend on each harness and each spec. The in-band ask is already the
  browser's pattern and holds everywhere.
- **A tighter sandbox profile just for programs** (no network, no home). It is a new
  seal the goals do not need. The program gets the shell's reach, which the operator
  already chose, and AGENTS.md leaves that scope to the operator.
- **Inner calls inside the child, as in a script cron.** It is the simplest reuse.
  But the program could then skip the gate and forge the audit row, and the child
  would need the gateway's internal secret.
- **Let a harness do it** by turning on its own code mode. The gate would then depend
  on each harness asking about each nested call, which openai/codex#23411 shows can
  fail, and the behavior would differ per harness.
- **A batch tool**: one call that takes a list of tool calls and no code. It covers
  independent calls, which a model can already ask for together. It misses chains,
  filters and loops, which is where the context is saved.
- **Honor `allowedTools` and `autoApprove` for inner calls.** They apply on some
  harnesses only (6.4), so this breaks goal 7.

## 11. Open questions

1. **Runtime.** Phase 1 uses the OS sandbox with the shell's reach. Should a later
   phase add a runtime with no access of its own (Monty, QuickJS) so agents without a
   shell can use programs too? We prefer the sandbox first, because it needs no new
   dependency. The interpreter is a dependency choice for maintainers.
2. **Phase 3.** May a program make write calls that the gate auto-approves? We
   recommend yes, with the closed list of Kiro Crew tools a program never calls and a
   fresh look at data passed between tools.
3. **Trust, YOLO and Phase 4.** Phase 1 refuses an inner call that needs a person in
   every mode, Trust and YOLO included (6.4), and refuses a run whose start command
   meets a deny rule a person could override on a direct call's card (6.5). Do
   maintainers accept those limits for a new tool? In Phase 4, should such a call
   pause the program for an approval card, as Copilot does, and should the chat's
   mode answer it, the way the
   [2026-12-13 decision](../decisions/2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md)
   has a deny-rule refusal follow the chat's mode? We recommend yes to all three,
   with Phase 4 as one pull request.
4. **Settings.** Should operators get settings for the limits in 6.8? We recommend
   constants until a user asks.
5. **Inner answers.** Should a run keep its inner answers for later reading, as
   fast-agent does? We recommend no in Phase 1, so the transcript keeps only what the
   model saw.
6. **Harness code modes.** Should Kiro Crew turn off harness-native code modes, such
   as Codex Code Mode, in its sessions, as it does for pi? That is a question about
   direct calls and is outside this RFC.
7. **Server reuse.** Inner calls start fresh servers for each run, as a script cron
   does. Should they use the chat's pooled servers through the MCP gateway daemon
   instead? That is faster, but the pooled path's caller identity would then have to
   carry the run. The MCP Apps relay already forwards a call this way
   (`mcp_gateway/app_call.py`). We recommend measuring it after Phase 1.
8. **Two cards on some harnesses.** Where the outer call asks too (Claude Code), the
   person answers that card and then the in-band ask. Should the in-band ask accept
   a person's Allow on the outer card in the same chat, when that card showed the
   whole program? We recommend leaving it as the browser ops do until users report
   it.
9. **A trusted start command.** When a live trusted pattern of the chat, or an
   operator `hooks.auto_approve_tools` shell pattern, matches every run's start
   command, for example one that trusts every call of the interpreter, every later
   program it covers runs with no card (6.5), as the chat's own shell call of that
   command would. Should Kiro Crew bind that verdict to the program's
   SHA-256 instead, so a standing pattern never approves a program the person has
   not seen? A direct shell call has no such binding, so this would be a new
   mechanism, and Phase 1 does not add it. This is the maintainers' choice.
