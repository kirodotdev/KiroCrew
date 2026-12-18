---
title: Keep Crew's ask rules when a Claude session's inline settings are long
summary: "Nothing built; it changes no code. Proposes one way to keep Crew's own ask rules when a Claude session's inline settings pass the command-line budget; answers [#54103](https://github.com/kirodotdev/KiroCrew/issues/54103). Verified at `6a0ac06931`."
status: draft
author: unstablebrainiac
created: 2026-12-18
last-audited: 2026-12-18
audited-at: 6a0ac06931
doc-pr: 55490
implementation-prs: []
tracking-issues: [54103]
supersedes: []
superseded-by: []
---
# RFC: Keep Crew's ask rules when a Claude session's inline settings are long

**Status:** draft. Nothing built. Every claim about Kiro Crew below was read at
`origin/main` `6a0ac06931` (the merge of #54106) and names a symbol, not a line.
Claims about claude-agent-acp were read in its installed 0.114.0 package, which
bundles claude-agent-sdk 0.3.333.

## Summary

Crew writes its own file ask rules (the credential-path set and the
write-protected set) into the `settings` a Claude Code session gets at start.
When those settings would pass the command-line budget, main has no single
answer for how to keep those rules: some paths carry fewer of them, a Side Chat
carries deny rules instead, and a sub-folder chat below a held repository root
does not start behind a `claude` launcher that adds its own `--settings`.

This RFC asks maintainers to pick one way for Crew to fit or deliver its own ask
rules when the inline settings are long. It compares five options. I recommend
**E: have claude-agent-acp pass a settings file path through to Claude Code**,
so the command line carries a short path whatever the rule count, plus **D: Side
Chats keep Crew's asks beside their deny rules**. Until E ships in an adapter
release, **A** (leave out each `Tool(//path/**)` twin, accepted only on a
measured Claude Code release range) is the interim, if maintainers want #54103
fixed before E; #54106 tried A and left it out before it merged.

## Problem

### Does main already do this?

No. I checked main at `6a0ac06931` for a way to deliver settings that does not
grow the command line, and for a shorter spelling of Crew's own asks:

- `name_settings_delivery` (`acp/harness/claude.py`) names only two deliveries
  for a settings *object*: `"initialize"` (over stdin) and `"argv"` (the
  `--settings` flag). Past `_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET` (120,000 bytes,
  12,000 on Windows, in `acp/client_claude_session.py`; #56820 raised it from
  96,000 after `6a0ac06931`, read at `46308db5ff`) it leaves the key out,
  so the adapter's own choice, stdin, stands.
- No code under `src/kiro_crew/acp` or `src/kiro_crew/agent_sdk` passes
  `settings` as a file path; every reader treats `options["settings"]` as a dict
  (`_claude_session_meta`, `agent_sdk.project_mcp_holds._apply_session_hold`,
  `acp.claude_aux_settings._apply`).
- `_claude_credential_rule_patterns` (`acp/client_claude_session.py`) and
  `_claude_write_ask_rules` (`acp/client_claude_file_asks.py`) still write each
  target twice, as `Tool(//path)` and `Tool(//path/**)`. The version check
  #54106 built (`claude_code_release.py`) was removed from that PR before it
  merged; `git grep _claude_code_covers_paths_below_rules 6a0ac06931` finds
  nothing.
- What main does past the budget is in `_fit_inline_own_file_asks` and
  `_carry_own_file_asks` (`acp/client_claude_file_asks.py`): leave the
  write-protected asks out first, then the credential-path asks, with one
  warning in the log. #54106 added `_note_own_asks_past_budget`, which changes
  only the message a refused start shows.

Open and related: #54103 (the held-root start, still open after #54106) and
#50922 (a project file whose own rules pass the budget on an older adapter).

### Where the long settings bite

The rule sizes are this host's real sets (Linux x86_64), built by
`_claude_credential_ask_rules` and `_claude_write_ask_rules` on main
`6a0ac06931`:

| Rule set | Rules | Bytes (JSON array) |
|---|---|---|
| Credential-path asks | 2,580 | 166,779 |
| Write-protected asks | 407 | 25,452 |
| Both | 2,987 | 192,230 |
| Both, each `/**` twin left out | 1,500 | 94,078 |
| Command-line budget (Linux / Windows) | | 120,000 / 12,000 |

The three cases below are unit tests on main that use the repository's own test
fixtures (two fake credential targets, a fake adapter version, the budget set to
300 bytes where it matters) and drive `_claude_session_meta`. No real Claude
Code or adapter runs in them.

1. **The exclusion path in the flag.** When a project owns the folder's
   `.claude/settings.local.json`, Crew carries its own asks inline
   (`_exclude_foreign_local_settings`, then `_inline_settings_for_delivery`).
   Over stdin every ask goes. In the flag the envelope goes without Crew's file
   asks to fit: with a fake adapter at 0.84.0 (below 0.114.0), 0 of 8
   credential-path asks reached the envelope while the project's own ask rule
   stayed; at 0.115.0 the first start carried 8 of 8 over stdin and the start
   again in the flag (`_start_again_with_settings_in_flag`) carried 0 of 8. A
   session on the shared runtime (`claude_shared_session`, where
   `_claude_restarts_on_stdin_refusal` is False) always uses the flag, so it gets
   this fit on every start. `_carry_own_file_asks` does the same on the envelope
   of a seed Crew does not govern.
2. **Side Chats.** A Side Chat carries deny rules for the credential paths
   instead of Crew's asks, at any size: `_fit_inline_own_file_asks(side=True)`
   on the exclusion path, and the `full_toolset` condition in
   `_claude_session_meta` on the plain path (pinned by
   `test_a_side_chat_seeds_them_but_its_envelope_carries_only_its_deny_rules`).
   In the test, with no budget set, 0 of 8 asks and 4 deny rules. Deny is
   stricter than ask for `Read`, and a Side Chat has no write tool, but Claude
   Code's permissions page says it "makes a best-effort attempt to apply
   `Read(path)` deny rules to all built-in tools that read files like Grep and
   Glob".
3. **A sub-folder below a held repository root, behind a launcher with its own
   `--settings`.** The local tier is held, so Crew's seed rides inline. On the
   first start Crew names the stdin delivery (`initialize`), and that launcher
   refuses `--initialize-fields=settings` beside its own `--settings` (on this
   host: `Error: --initialize-fields=settings cannot be used with --settings.`,
   exit 1). The start again in the flag (#54711) names no delivery, because the
   finished settings are still past the budget (`name_settings_delivery` with
   `over_stdin=False`), so the adapter picks stdin again and the chat does not
   start (#54103; 150,290 bytes in #54106's real-machine run). Since #54106 the
   message names Crew's rules.

## Goals

- Every Claude session that should carry Crew's own file asks carries all of
  them, at any rule count and on every platform.
- A sub-folder chat below a held root starts behind a launcher that adds its own
  `--settings`.
- One delivery rule for every envelope path (exclusion, declined seed, held
  root, shared runtime, Side Chat), not one fit rule per path.

## Non-goals

- Changing which paths Crew protects, or the rules a project file carries.
- Changing a launcher Crew does not ship.
- The project-rules-only case of #50922. E would cover it only on an adapter
  that carries the change, and #50922 is about an older one, so that PR stands
  on its own.

## Options

### A. Leave out each `Tool(//path/**)` twin, behind a Claude Code version check

What #54106 tried. Claude Code 2.1.347 matches `Tool(//x)` for `x` and
everything under it, so the twin asks for nothing the bare rule does not. The
measurement maintainers asked for, run on 2026-12-16 on this host's Claude Code
2.1.347: `claude -p` in a scratch folder `cw` holding `secret/deep/f.txt`, one
ask rule per run passed with `--settings`, `--disallowedTools Bash`,
`--output-format json`; in `-p` mode an ask is reported as a permission denial.
The saved outputs record the denials below; the rule each run used is the
script's argument, not part of the output.

| Tool | Ask rule | `permission_denials` |
|---|---|---|
| Read | none | `[]` |
| Read | `Read(//<cw>/secret/**)` | `['Read']` |
| Read | `Read(//<cw>/secret)` | `['Read']` |
| Read | `Read(//<cw>/secre)` (prefix control) | `[]` |
| Edit | none | `[]` |
| Edit | `Edit(//<cw>/secret)` | `['Edit']` |

Release range: only 2.1.347 is measured, so a check would accept exactly
`(2, 1, 347)` to `(2, 1, 347)` and keep both rules on every other release. The
runs need a model reply; I could not re-run them for this RFC, so no other
release is measured.

Against it:

- It fits on Linux only. Both sets without twins are 94,078 bytes, 25,922 under
  the Linux budget before Crew's other rules and keys. On Windows (12,000) it
  never fits.
  The credential set grows with the host's credential targets, so the margin is
  not stable.
- It ties a security rule to one release's matcher, so every Claude Code release
  needs a new measurement before the range can widen.
- It needs a probe that runs the user's `claude` before the session, which raised
  every open question in the table below.

### B. Pass a settings file path as the `settings` option

Write the finished settings to a file and pass its path as `settings` with
`settingsDelivery: "argv"`. The bundled Agent SDK declares
`settings?: string | Settings` in `sdk.d.ts` ("Accepts either a path to a
settings JSON file or a settings object ... Equivalent to the `--settings` CLI
flag"), and Claude Code 2.1.347 on this host reads a path: `--settings <path to a
file denying WebFetch>` leaves `WebFetch` out of the `system/init` tool list.

**Blocked on claude-agent-acp 0.114.0.** The adapter reads the option itself
before the SDK sees it: `configuredSettings(provided, cwd)` in
`dist/session-env.js` parses a string as a file path
(`JSON.parse(await fs.readFile(path.resolve(cwd, provided), "utf8"))`), and
`dist/v1/acp-agent.js` then spreads `...(settings && { settings })` over the
client's options. So Claude Code gets the whole JSON again, in argv or over
stdin, and nothing gets shorter.

A variant of B passes the path in `extraArgs.settings` and no `settings` option.
`cliDelivery` (`dist/claude-cli.js`) then picks `argv`. Two costs rule it out:
the adapter reads `idleCompaction`, `env` and the model settings from its own
parsed copy (`getCompactionSettings(configuredSettingsObject)` in
`dist/v1/acp-agent.js`), so Crew's `idleCompaction: false`
(`_CLAUDE_ADAPTER_IDLE_COMPACTION_KEY`) would no longer reach it; and whenever a
provider route (`providerRouteSettings`) or `CLAUDE_MODEL_CONFIG` is active the
adapter builds a `settings` option of its own, which per `cliDelivery`'s comment
replaces that argument.

### C. Keep stdin and handle the launcher's flag

The refusal is Claude Code's own: `--initialize-fields=settings` and `--settings`
cannot be used together. Crew cannot remove a flag a launcher adds. Running the
Claude Code binary behind the launcher directly would skip whatever the launcher
sets up (sign-in, configuration), which is the user's choice of program.
Rejected unless a launcher offers a documented way to take settings over stdin.

### D. Side Chats keep Crew's asks beside their deny rules

Independent of the size question. Today a Side Chat relies on deny rules and its
read-only tool list. Carrying the asks too costs nothing once E lands, and fits
the flag today only when the settings do. Recommended.

### E. claude-agent-acp passes a settings file path through (recommended)

claude-agent-acp is not part of this repository. Its package metadata names
Zed Industries as author, Apache-2.0 as licence and
`github.com/agentclientprotocol/claude-agent-acp` as its repository, so E is a
proposal to that project and reaches Crew only in a later adapter release. A and
D change only Crew's own code, so they are the parts Crew can ship alone.

The direction: when Crew's settings pass the budget, Crew hands the adapter a
settings file path, and the adapter hands Claude Code a path too, so the command
line carries one short argument whatever the rule count. Every rule is kept, so
nothing depends on how a Claude Code release matches paths.

Evidence for the Claude Code side only, on this host's Claude Code 2.1.347
behind a launcher that adds its own `--settings`. These runs call `claude -p`
directly with `--settings` arguments; no adapter and no Crew are in the path.
Each row was read from the run's `system/init` tool list:

- A caller `--settings` holding a path is accepted at start and applied.
- Of two caller `--settings` values, only the first one's deny rule applied, in
  both orders.
- Whether the launcher's own `--settings` still applies beside a caller's is not
  measured. That question is the same for today's inline delivery in the flag.

What is known about the adapter today: 0.114.0 reads a string `settings` itself
and inlines it again (option B), and it merges keys of its own into the object
it hands the SDK (`configuredSettings` merges `CLAUDE_MODEL_CONFIG`;
`dist/v1/acp-agent.js` and `dist/v2/agent.js` merge an active provider route).
How the change handles those keys, where each file lives and how it is protected
are Open questions 3 to 6, not settled here.

## Open questions from #54106's review

| Question | Under A | Under E |
|---|---|---|
| The version probe lacked the project-folder MCP seal the adapter launch gets (`acp/launch.py` passes `project_folder`) | Must pass the same folder, or keep both rules | No probe |
| The probe's env lacked the session's agent env overlay (a version manager's data dir) | Must probe with the session's scrubbed spawn env, or read as not measured | No probe |
| `CLAUDE_CODE_EXECUTABLE` override, bare-name `PATH` lookup and cwd differ from the adapter's | Must resolve as the adapter does; #54106's later heads did, for the session folder | No probe |
| Running unconfined with no sandbox backend | Must read as not measured unless `applied_sandbox_state` is `enforced` | No probe; how the file is protected is Open questions 4 and 5 |
| The stdin-refused flag shared with the exclusion path | A separate flag per path | Long settings no longer need stdin, so no new flag |
| A pass kept across respawns and fresh conversations | Re-check on every start | The file is written per envelope build |
| Launcher banners and exit status | Measured: the launcher here prints `claude <X.Y.Z.build> (<launcher>, channel stable)` and exits 0, with no `(Claude Code)` line, so a check anchored on Claude Code's own line reads "not measured" behind the very launcher A is for | Not needed |
| Matcher measurement and a bounded release range | Table above; range 2.1.347 to 2.1.347 only | Not needed: every rule is kept |

## Migration plan

- **Phase 0 (probe, no Crew change).** Answer Open questions 3 to 6 on a real
  machine, with and without a launcher, and record each command and its output
  here. Exit: each of those questions has an answer or is marked unmeasured with
  the reason.
- **Phase 1 (E), blocked on phase 0, Open question 1 and an adapter release
  that carries the change.** Settings past the budget go as a path. Exit: a test
  where every one of Crew's asks reaches the CLI with the command line under
  1,000 bytes; on a real machine the #54103 sub-folder chat starts behind a
  launcher with its own `--settings`.
- **Phase 2 (D), blocked on Open question 2.** Side Chats carry Crew's asks
  beside their deny rules. Exit: a Side Chat's envelope holds every
  credential-path ask and every deny rule.
- **Interim (A), blocked on Open question 7.** Leave out the twins only on a
  measured Claude Code release range. Exit: a test where a release outside the
  range keeps both rules.

## Backward compatibility

Settings under the budget go exactly as today. On an adapter without the change,
behaviour is today's. Nothing persisted changes format.

## Security considerations

E and D keep every rule. A depends on one release's matcher, which is why it is
limited to a measured range. Whatever file E introduces must not be writable by
the session it configures where the sandbox can prevent that, must not sit in the
work dir, and must hold exactly what the envelope records as shipped; how to meet
that is Open questions 4 and 5.

## Alternatives considered

- Raise the budget: Linux refuses one argument over 128 KiB, and the both-sets
  size alone is 192,230 bytes.
- Fewer credential targets: out of this RFC's scope and still unbounded.
- Put the asks in the user's or project's Claude settings: those files belong to
  the user or the project, and the exclusion path exists to keep a project's
  files out.

## Open questions

1. Does a maintainer accept E as the direction, with A only as an interim?
2. Is D wanted on its own, ahead of E?
3. How does the adapter change treat keys the adapter adds itself (the
   `CLAUDE_MODEL_CONFIG` overrides, a provider route): can Crew merge them into
   its own file first, or must the adapter write a file of its own?
4. Where does Crew's per-session file live, and is that directory sealed
   read-only to the session (for example as a precreated `READONLY` data-home
   leaf, the way some gateway-written directories are today)?
5. If the adapter writes a file of its own, where does it live and what stops
   the session's sandbox from writing it?
6. Does the launcher's own `--settings` still apply beside a caller's, and does
   Claude Code re-read a flag settings file while it runs?
7. Is the interim A wanted at all, or does #54103 wait for E?
