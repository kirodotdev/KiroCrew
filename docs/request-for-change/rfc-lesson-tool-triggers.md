---
title: A lesson may carry a trigger, and Crew shows that lesson at the tool call it is about
summary: "Answers [#46782](https://github.com/kirodotdev/KiroCrew/issues/46782); design merged in [#46786](https://github.com/kirodotdev/KiroCrew/pull/46786). A lesson may carry a `trigger`; Crew shows that lesson once per session at a matching chat permission request, behind `memory.lesson_triggers` (default `off`). A trigger never refuses a call (the opt-in `block` was dropped in favour of a PreToolUse hook). Tool-call frames and Lessons table editing are still to come. Acceptance requested from a maintainer."
status: draft
author: tilakputta
created: 2026-12-03
last-audited: 2026-12-08
audited-at: cb07e48b68
doc-pr: 46786
implementation-prs: []
tracking-issues: [46782]
supersedes: []
superseded-by: []
---

# RFC: Lesson triggers, checked at the tool call

Status: draft; the warning on chat permission requests is built behind the `off`
default (#49815). Acceptance requested from a maintainer. Answers
[#46782](https://github.com/kirodotdev/KiroCrew/issues/46782). Every code reference below was read at `cb07e48b68`
and names a file and symbol, not a line.

It lands on its own because it changes the lesson store contract (a new optional
field on every writer and reader of a lesson) and adds a source of verdicts to the
`PreToolUse` path. CONTRIBUTING.md "Large changes" asks for an RFC first.

## 1. Summary

A lesson may carry an optional **trigger**: a tool name plus an argument pattern
(for shell, a pattern over the command). When a call matches, Crew shows that
lesson to the agent at the call, whatever the session-start rule budget kept.

- The call runs; the lesson text is steered into the same turn once per session
  per trigger.
- A trigger never refuses a call. A person who wants a matching call refused
  approves a `PreToolUse` hook (`propose_hook`), which already refuses a call and
  gives the agent the reason. The opt-in `block` action this RFC first proposed
  was dropped in the build for that reason (#49815 review).
- A lesson without a trigger behaves exactly as today.
- Ships as a shadow stage first (a host sets `memory.lesson_triggers = shadow`): matches are
  recorded and reported by `kirocrew memory shadow report --stage lesson_triggers`,
  nothing is shown or refused.

## 2. Current behaviour

### 2.1 How a lesson reaches the agent today

- Lessons are rendered into the session-start rule block under a character
  budget. What does not fit is dropped with the "omitted N of M retained rules"
  line: `vector_memory_runtime/lessons.py` `get_lessons_context` (directive tier) and
  `learn.py` `LessonStore.get_context`.
- `memory.inject_lessons_per_turn` (`config/memory_sections.py` `MemoryConfig`, read in
  `context_assembly/turn.py` `lessons_parts`) adds lessons whose rare words match the next
  **user message**. `memory.lesson_topic_index` (`memory_lesson_topic_index.py`)
  lists topics of omitted rules. Both are off by default and both key on what
  the user writes, never on the call the agent builds.
- A lesson record is a JSON value with `rule`, optional `negative`,
  `repo_scope` and `applies` (written by `mcp_tools/learn.py` `learn_add`;
  read back by `vector_memory_runtime/lessons.py` `_lesson_scope` and
  `_lesson_applies`). The user-taught origin is
  `LESSON_SOURCE_USER = "user_explicit"` (`lesson_events.py`).
- `learn_add` and `learn_update` schemas: `mcp_tools/catalog/learn.py`
  `schemas`. The dashboard Lessons table writes through
  `dashboard/handlers/cron_lessons.py` (source `user_explicit`).

### 2.2 The `PreToolUse` path a trigger can use

- Chat turn, permission request: `_decide_permission_request`
  (`dashboard/chat_turn/tool_approval.py`) fires `PreToolUse` through
  `_pre_tool_hooks_refused` and `_fire`
  (`dashboard/chat_turn/turn_spec_hooks.py`). A block goes through
  `_reject_hook_blocked` (`dashboard/chat_turn/deny_chokepoints.py`), which
  first steers the reason into the turn with `_steer_policy_notice`
  while the permission request is unanswered, then rejects.
- Chat turn, auto-approved call with no permission request: the tool-call frame
  fires `fire_tool_hooks` informationally (`dashboard/chat_turn/tool_rows.py`
  `_on_tool_call`, `hook_runtime/hook_dispatch.py` `fire_tool_hooks`). It cannot block; its stdout is dropped.
- On a backend where Crew fires the spec's hooks, every capability a
  `PreToolUse` matcher covers is projected as an explicit `ask`, so its calls
  arrive as permission requests: `hook_gated_capabilities`
  (`acp/kas_hook_coverage.py`).
- Sub-agents, task runner, cron and channels call `permission_pre_tool_block`
  (`hook_runtime/hook_dispatch.py`) from `subagent_manager/run.py`
  `_permission_policy`, `task_executor.py` `_consult_gate`,
  `cron_service/turn_hooks.py` `refusal` and `messaging/tool_hooks.py`
  `pre_tool_refusal`.
- The names a matcher meets for one call (title, canonical tool identity,
  `@server/tool`, `mcp__server__tool`) come from `pre_tool_match_names`
  (`hook_runtime/hook_dispatch.py`). The identity is written by the harness,
  never by the model.
- Shell command policy reads argv structurally (`security/argv_floor.py`) beside
  a regex tier (`security/deny_gate.py` `is_denied`).

### 2.3 The gap

The mistakes lessons are written to prevent happen inside a call the agent
composes. Nothing compares a stored lesson with that call. On one host on
0.14.1.2 the store held 1,629 lessons and a session's rule block carried 67 of
them; many omitted lessons name one command shape and were re-taught after a
repeat.

## 3. Goals and non-goals

Goals:

1. A lesson can name the call it is about, and the agent sees it at that call.
2. A trigger only warns; refusing a call stays with `PreToolUse` hooks.
3. No model call on the tool path; matching is deterministic and bounded.
4. Measured in shadow before anything is shown.

Non-goals:

- **Not a policy tier.** A trigger never allows or refuses a call; it can only add
  a warning. Command policy, the argv floor, deny rules and approval mode are
  evaluated first and unchanged.
- **Not automatic trigger proposals.** Deriving triggers from recurring tool
  failures (#35330) is a later step; this RFC adds the field and the check.
- **Not recall.** Event-triggered recall after a tool error (#43083, its
  trigger 2) is complementary: it fires after the failure, this fires before
  the call. The two share no state.
- **Not a warning before the first matching call executes.** On warn the call
  runs; the lesson arrives in the same turn at the next model step. Stopping the
  first call is what a `PreToolUse` hook is for.
- **Not a new user-facing hook grammar.** The argument-condition grammar is the
  one `rfc-owner-approval-rules.md` (#42183) proposes, if accepted; otherwise a
  subset described in 4.1.

## 4. Design

### 4.1 The trigger field

An optional `trigger` object on the lesson value:

```json
{
  "rule": "Keep stderr separate; never write 2>&1 in a shell command.",
  "trigger": {
    "tool": "shell",
    "command": "2>&1",
    "match": "contains"
  }
}
```

- `tool`: a canonical tool identity (`shell`, `fs_write`, `web_fetch`) or an MCP
  form `@server/tool`. Matched against the trusted names from
  `pre_tool_match_names` only, never the model-written title. Another shell
  name (`bash`, `execute_bash`, ...) meets every shell call, as `shell` does.
  On a shell call, `prefix` reads the `command` argument as `shell` reads a
  command, whatever name the trigger gives the tool.
- For `shell`: `command` plus `match` in `contains` | `prefix`. `prefix`
  matches the argv start of any command in the line: the command is split at
  newlines and at `&&` `||` `|` `;` `&` `|&` (quoted text is not split), and the
  pattern is read the same way, so `~` and `$HOME` expand on both sides. A
  pattern of several commands meets as many consecutive commands of the line,
  each by its argv start; which separator joins them is not compared. There is
  no `regex` kind: Python's `re` holds the GIL while it backtracks, so an
  agent-written pattern could stall the gateway.
- For other tools: optional `arg` (a top-level argument key) and `value` with the
  same `match` kinds, applied to the string form of that argument. On an
  argument other than a shell call's `command`, `prefix` also meets text that
  starts with `value`, so `src/generated/` meets the path
  `src/generated/models.py`. A `value` of several commands meets such an
  argument only that way, since `;` and `&` can be part of a path:
  `reports/Q1; draft/notes.md` does not meet `reports/Q1 & draft/notes.md`.
- There is no `action` key: every trigger warns.
- Validation at every writer (`learn_add`, `learn_update`, the Lessons table, CLI
  `kirocrew learn`): unknown keys refused.
- A lesson's identity stays `(rule, repo_scope)`; the trigger is an attribute.
  `learn_update` on an existing lesson sets or clears it in place. `keep_one`
  already compares the whole stored value, "a field added later" included
  (`vector_memory_runtime/lessons.py` `_keep_one_identity`), so two rows that
  differ only in their trigger are never collapsed silently. A fold that merges
  two lessons keeps a trigger only if both carried the same one.

### 4.2 Where the check runs

One new module, `lesson_triggers.py`, holds the compiled trigger index for a store
(rebuilt when the lesson store's version changes) and one function:

`match_lesson_triggers(store, names, tool_input, session_key) -> list[Hit]`

It is called at the same two places `PreToolUse` already runs, after the
existing hooks and policy:

1. **Permission requests** (chat: the hook gate, the hook auto-approve rung and
   `_pre_tool_hooks_refused`; sub-agent, task, cron and channel
   `permission_pre_tool_block`). A hit is steered in-band as advice
   (`_steer_repeat_loop_notice`) and the call proceeds.
2. **Auto-approved tool-call frames** (`tool_rows.py` `_on_tool_call` path). The
   warning is steered into the turn.

Triggers add nothing to the coverage projection (`hook_gated_capabilities`) and
cost no extra permission requests.

Surfaces with no mid-turn steer (a backend that cannot steer, a channel with no
open turn) record the hit only, and the lesson is not marked shown there.

### 4.3 Once per session

A hit is shown once per `(session_key, lesson key)`; a later match in the same
session is recorded, not shown. A lesson is marked shown only once its notice is
delivered. State lives in memory, not the store, so a new session warns again.

### 4.4 Shadow first

`memory.lesson_triggers`: `off` (default) | `shadow` | `enforce`, added to
`config/memory_sections.py` beside `inject_lessons_per_turn`, and a
`Stage("lesson_triggers", "receipts:lesson_triggers", ...)` in
`memory_shadow_report.py` `STAGES`. Shadow records each hit (lesson key, tool identity,
whether the lesson was in this session's rule block) and joins it with
what followed: a re-teach (`learn_add` of the same lesson within the bar) or a
refusal of the same call. Enforce is turned on per host after the report passes
the existing bar (`DAYS_BAR`, session-start count). `off` is the default, as for
every other shadow stage; a host sets `shadow` to collect report data. Its cost on
the tool path is the lookup in §7, and a host with no lesson that carries a trigger
skips the check entirely.

### 4.5 Surfaces

- `learn_add` / `learn_update` accept `trigger`; `learn_list` shows
  `(trigger: shell contains "2>&1")`.
- The Memory page Lessons table shows and edits the trigger
  (`website/src/pages/overview/MemoryTab.tsx`, `memoryListView.ts`,
  `api/client/memory.ts`).
- The transcript shows a hook-style row: "Lesson: <first 80 chars>".

## 5. Rollout

1. RFC ([#46786](https://github.com/kirodotdev/KiroCrew/pull/46786), merged).
2. Field, validation and writers; shadow stage; no runtime effect (`shadow`).
3. Warn path on permission requests and tool-call frames.
4. Lessons table editing.

Steps 2 and 3 for chat permission requests ship together, behind the `off`
default, while this RFC stays a draft: the `trigger` field and its validation
(`lesson_triggers.py`), `PUT /api/lessons/trigger` and the `learn_add` tool's
`trigger`, `memory.lesson_triggers` (default `off`, as every shadow stage
defaults), the shadow stage, and
the warning on chat permission requests, read from the memory store the session is
bound to.
Only the built-in agent is checked: a custom agent can opt out of stored lessons
(`includeCrossSessionContext`), so it gets no trigger check yet. A Temporary
chat, or a session whose memory provider replaces Crew's, reads no
Crew lessons, so it gets no trigger check.
The shadow stage counts into `memory_lesson_trigger_log:counts:<day>` in the
store's `memory_meta` like the other write stages, because injection receipts
are written only while a prompt is composed and a tool call is outside one.
A lesson scoped to one repository is not checked yet, because a call does not say
which repository it runs in. Still to come: the check on sub-agent, task, cron and
channel permission requests (`permission_pre_tool_block`), the warn on auto-approved
tool-call frames, `learn_update` setting a trigger, and Lessons table editing.

## 6. Backward compatibility

A lesson without `trigger` is untouched on every path. The session-start renderer
and the per-turn block read named keys of the lesson value, so an older build
that reads a lesson with `trigger` renders it as today and never checks it (to be
proven by a test in step 2). Export and import carry the key as part of the
lesson value.

## 7. Security considerations

- **Who may set a trigger:** anyone who may write a lesson today (the agent via
  `learn_add`, the owner on the Memory page, apps with the memory-writes grant).
  A trigger cannot refuse a call, so a prompt-injected `learn_add` cannot turn off
  a tool the user relies on. It can only add a warning.
- **A trigger never loosens anything.** It runs after command policy, the argv
  floor, deny rules, the owner's hooks and approval mode, and can only add a warn.
  A trigger cannot answer a permission request with allow or deny.
- **Matching uses trusted names.** `tool` matches the harness-written identity and
  trusted MCP server, never the model's title, so a call cannot dodge a trigger by
  renaming its description.
- **No regex.** Matching is substring or argv prefix over at most 16 KiB of the
  call, so no stored pattern can make a check run long.
- **Lesson text is untrusted data.** The steered notice wraps it in the same
  scrubbed lesson frame the session-start block uses, so a lesson cannot pose as a
  system instruction.
- **Cost.** One dictionary lookup by tool identity, then patterns for that tool
  only. No model call, no store query on the hot path.

## 8. Alternatives considered

- Turn on `memory.inject_lessons_per_turn`: keys on the user's words, so a lesson
  about a command the agent writes never matches.
- One hand-written `PreToolUse` script per lesson: works today, but each
  correction needs a script outside the lesson store and gives no shadow data.
- Raise the rule budget: tokens on every turn, and the lesson stays far from the
  call.
- Warn as a bounce (refuse the first matching call, allow the retry): stops the
  first mistake, but refuses calls the user did not ask to refuse; left to a
  `PreToolUse` hook.
- A `block` action on the trigger (this RFC's first draft): a second, separately
  gated way to refuse a call next to the person-approved `PreToolUse` hook
  (`propose_hook`). Dropped; a person who wants a call refused uses the hook.

## 9. Open questions

1. Should the argument grammar wait for `rfc-owner-approval-rules.md` (#42183),
   or ship the subset in 4.1 and converge later?
2. Should a pinned lesson (#46364) with a trigger still warn at the call, given
   it is already in the prompt? Proposed: yes; the call is the reminder.
3. Should a trigger on a lesson saved in one bot's store apply to that bot only?
   Built: yes, triggers are read from the session's bound store.
