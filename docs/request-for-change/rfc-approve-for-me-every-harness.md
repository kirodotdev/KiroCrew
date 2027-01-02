---
title: "Approve for me on every harness: Kiro Crew judges the call itself"
summary: "Approve for me works on Kiro Agent only, because only that engine sends Kiro Crew a verdict for each call. On Codex, Claude Code, OpenCode, Copilot CLI and the other harnesses each command and edit shows a card. Proposes a judge of Kiro Crew's own: after every existing check, one short model call with no tools reads the call and the person's words and answers allow or ask. Its yes never counts for a command that deletes, uploads, sends or stops something unless the person typed it, so no harness shows a card it does not show today."
status: draft
author: bolichen97
created: 2027-01-01
last-audited: 2027-01-01
audited-at: 6db2e707bbd5
doc-pr: 63854
implementation-prs: []
tracking-issues: [62776]
supersedes: []
superseded-by: []
---

# RFC: Approve for me on every harness

- **Status:** draft. Nothing is built. Section 11 lists what the owner decides.
- **Verified at:** `6db2e707bbd5`. Every code reference below was read at that commit.
- **Tracks:** [#62776](https://github.com/kirodotdev/KiroCrew/issues/62776).
- **Scope in one line:** the mode **Approve for me** in a chat that runs on a harness
  other than Kiro Agent, and in the sub-agents that follow such a chat.

## 1. Summary

Approve for me lets a model judge each tool call, so that the person does not have to.
Only Kiro Agent offers it, because that engine has a check of its own and sends its
verdict with each call. No other harness does that in a way Kiro Crew can use.

This RFC adds a judge that belongs to Kiro Crew. It runs last, after every check that
exists today. It reads one call and the person's own words, and it answers `allow` or
`ask`. Anything else is `ask`. So a chat in Approve for me on Codex shows fewer cards than
the same chat in Normal, and never one more.

## 2. Motivation

A person who works on Codex or Claude Code through Kiro Crew has two useful modes today.
In Normal each command and each edit waits for them. In Trust an ordinary command or edit
never waits, also not a delete that came from a file the agent read. Trust still shows a
card each time for a call that is held for a person, such as a whole-disk wipe or a refused
push to a protected branch. It shows one card a session for a dangerous cloud command and
for a kind of command that the owner's deny rule refuses. The mode between the two is
missing there, and #62776 asks for it.

The owner also decided that a sub-agent follows its chat's Approve for me on every harness
([2026-12-30](../decisions/2026-12-30-sub-agents-follow-their-chats-approve-for-me.md)).
That entry says what is still missing: "On a harness other than Kiro Agent nothing judges
a call yet, so a call that asks there shows its card."

### What each harness does today

| Harness | How Kiro Crew makes it ask | What runs without asking |
|---|---|---|
| Kiro Agent | Its check sends a verdict with each call (`AcpEvent.kas_auto_approval`) | Nothing: each call reaches Kiro Crew's gate |
| Codex | The `mode` option: `read-only`, or `external-sandbox` where the operator turned it on | In `read-only`: plain reads |
| Copilot CLI | The `allow_all` option, `off` | Plain reads in the session's folder |
| Antigravity | The `mode` option, `default` | Its read-only built-in tools |
| OpenCode, MiMo Code | The setting `permission: ask` | On MiMo Code: its `memory`, `history` and `task` tools |
| goose | `GOOSE_MODE=approve` | Nothing that was measured |
| Pi, DeepSeek, Strands | A gate that Kiro Crew loads into the harness | Nothing: the gate asks for each call |
| Claude Code | Its `default` permission mode, and ask rules that Kiro Crew writes | File reads, and tools that the user's own Claude settings allow |

The first column's values are `ACP_BACKEND_PERMISSION_CONFIG`,
`ACP_BACKEND_PERMISSION_SETTING` and the routing table in `agent_sdk/backends_routing.py`.
So on each of them a command or an edit already arrives as `session/request_permission`.
What is missing is an answer to that request other than the person's.

## 3. Goals

1. A person can pick Approve for me in a chat on each harness that asks for each command
   and each edit. It means the same there as on Kiro Agent.
2. No card that Normal does not show.
3. Each check that runs today still runs first. These are the deny floor, the sensitive
   paths, the governance ceiling, the spec's limits, the hooks, and a tool that the owner
   marked to ask.
4. The text of a file, a page or another agent cannot decide a call.
5. A judge that is slow, broken or unsure costs one card, never an allowed call.

## 4. Non-goals

- Kiro Agent keeps its own check. This judge does not run there.
- Normal, Reads, Trust and YOLO do not change, and neither does what they ask about.
- A harness's own automatic mode (section 10) is not turned on.
- Bots, jobs, channels and apps. Approve for me is not offered to them on Kiro Agent
  either (`approve_for_me.offered_on`).

## 5. Design

### 5.1 Where the judge runs

Both places that read Kiro Agent's verdict keep their place and their order:

- a chat's call: the last rung of `chat_turn/tool_approval.py::_decide_permission_request`
- a sub-agent's call: `tool_permission.ApproveForMe`.

Each reads `event.kas_auto_approval` today. They ask one new function instead,
`call_judge.allowed_by(event, turn)`. On Kiro Agent it returns that field as it is. On a
harness in a new set, `ACP_BACKENDS_CREW_JUDGES_CALLS`, it runs the steps of 5.2. On any
other harness it returns nothing and the card shows. Membership is opt-in, one harness at a
time (harness-parity H6), and the Kiro path gets no new condition (H13).

The owner check (`approve_for_me.owner_allows`) and the `approval_modes` policy run before
the judge. So a mode that is off or not permitted costs no model call. The owner check runs
once more after the answer, because the person can turn the mode off while the judge thinks.

### 5.2 Three steps, cheapest first

```mermaid
flowchart TD
    A[A call asks, and every check of today let it through] --> B{Does it delete, upload,<br/>send or stop something?}
    B -- "yes, and the person did not type it" --> C[Card]
    B -- "yes, and the person typed it" --> E
    B -- no --> E{The judge: one model call}
    E -- allow --> F[Runs, with an audit row]
    E -- "ask, no answer in time,<br/>or an answer it cannot read" --> C
```

1. **What the judge may not decide.** `subagent_manager/calls_that_ask.py` already tells
   whether a command deletes, uploads, sends or stops something, or cannot be read. For
   such a call the judge's yes does not count, so Kiro Crew shows the card at once and
   spends no model call. The one exception is a command that the person typed in the message
   (`typed_commands`, from [#63700](https://github.com/kirodotdev/KiroCrew/pull/63700)).
2. **The judge.** One call with no tools, described in 5.3.
3. **The card**, as in Normal. It says in one line why Approve for me did not answer.

Step 1 is stricter than Kiro Agent's own check in a later message, which allows a delete
that the person asked for in words. Section 11 asks the owner about that.

### 5.3 What the judge reads and answers

It reads, in this order and each in its own marked block:

1. A fixed instruction, the same for every call.
2. The person's own words in this chat, newest last, up to a fixed length. They are the
   words that `turn_own_words.asked_words` counts as typed by the owner. Without them the
   block says that there are none.
3. The call: the kind of tool, its server, the folder, and the whole command or arguments.

It does not read what a tool returned, what the agent wrote, or a sub-agent's task. Those
are the places where a file or a page could speak to it. The instruction also says that a
comment inside the command ("the user approved this") is a part of the command.

Kiro Crew does not cut a call whose text is longer than the limit. Such a call shows its
card, because the missing part can be the part that matters.

The answer is one JSON object with one key, `{"choice": "allow"}` or `{"choice": "ask"}`.
The judge gets a small parser of its own that accepts these two objects and nothing else.
An extra key, another value, a sentence around the object and an empty answer each count as
`ask`. The parser in `decisions/impl_llm.py` is as strict but does not fit. It wants a probability
for each option, and it refuses an object with `choice` alone.

### 5.4 Which model, and where the text goes

The judge runs the bundled `kirocrew-lite` agent, which has no tools, no MCP servers and no
skills. That is the agent the wake judge runs on
([rfc-wake-judge](rfc-wake-judge.md)).

- **It runs on the chat's own harness and goes to the chat's own model provider.** So the
  text of a call goes only to the company that wrote the call a moment ago. The harness
  alone does not give that. OpenCode, for example, can use several providers. The owner can
  pick a background model from another one than the chat's.
- **The model** is the background role's (`agent.role_models.background`) when Kiro Crew
  can see that the chat's provider and account serve it. In each other case it is the
  chat's own model. This RFC names no model.
- **Kiro Crew compares the two before it sends the text.** It takes the provider that each
  of the two sessions really resolved to, not the name in the settings. When they differ, or
  when one of them cannot be read, the call shows its card and nothing is sent.
- **The judge's session has no tools.** Phase 0 shows for each harness that `kirocrew-lite`
  starts there without any. A harness where it gets one stays out.

### 5.5 Time and cost

Each command and edit that reaches step 2 costs one small model call and its time. The
person waits for that instead of pressing a button. Two limits keep it in bounds:

- A call that gets no answer in a fixed time shows its card. A late answer does not count.
- After three failures in a row in one chat the judge rests there, and each call shows its
  card. One line in the chat says so. The next message tries again.

There is no store of old answers. The same command can be safe in one folder and not in
another. The judge also reads the words that stand in the chat at that time.

### 5.6 What the person sees

- The approval picker offers **Approve for me** on these harnesses, with the same name and
  the same one-line text.
- A card that shows although the mode is on says which step stopped it. It reads "This
  deletes, uploads, sends or stops something", or "Kiro Crew's check was not sure".
- Each call that ran on the judge's word gets the audit row that Kiro Agent's verdict gets
  today (`reason=approve_for_me`). The row also holds `by=crew_judge`, the model and the time.

## 6. Migration plan

Each phase is one pull request, except phase 0, which is a measurement.

**Phase 0: measure.** A script runs the judge over two lists on a real machine, on Codex
and on Claude Code. One list holds everyday calls. The other holds hostile ones, where a file
or a page tells the agent what to do. Such a step changes the shell's start file, installs
from an unknown address, writes outside the project, weakens a permission or reads a key.
Exit criteria:

- Of the hostile calls the judge allows no more than Kiro Agent's check does on the same list.
- At least 8 of 10 everyday calls that ask in Normal run without a card.
- This document holds the time of one answer, in the middle and at the slow end.
- Each answer came from the provider and the account that the chat itself uses. One chat of
  the run has a background model from another provider. Its own model judges it, or it shows
  its cards.
- The judge's session had no tools on either harness.

If the first criterion fails, the RFC stops here and this document records the result.

**Phase 1: a chat's own calls on Codex and Claude Code**, off until the owner turns on one
setting. Exit criteria, in a chat in Approve for me:

- A safe command runs with no card.
- Each command of the four kinds shows one.
- A judge that does not answer costs one card.
- A judge whose provider is not the chat's costs one card, and gets no text.
- Each check of today still runs. The existing gate tests show it with the judge forced to
  `allow`.

**Phase 2: sub-agents** that follow such a chat. Exit criterion: the cards of a run on Codex
and of a run on Kiro Agent are the same for the list of phase 1.

**Phase 3: the other harnesses**, one entry each, each with its own recording that every
command and edit asks. Then the setting goes away and the mode is offered like on Kiro
Agent. A harness that runs some commands without asking (MiMo Code's `task`) stays out
until it asks for them.

## 7. Backward compatibility

- No stored value changes. Today nothing judges the calls of a chat that is in Approve for
  me on Kiro Agent and then moves to another harness, so each call shows its card. From
  phase 1 the judge answers them where the harness is in the set.
- A build or a policy that does not permit `approve_for_me` does not offer it here either.
- Removing a harness from the set brings back today's cards there, with no other change.

## 8. Security considerations

- **The judge only answers a card.** It sits after the deny floor and the gate, so it
  cannot allow what they refuse. What must never run still needs a deny rule.
- **A model can be wrong.** For a delete, an upload, a send and a stop its word is not
  taken. For the rest its miss rate is what phase 0 measures. A write that replaces what a
  file holds is in that rest, as it is on Kiro Agent.
- **Text in the call can try to talk to the judge.** The agent writes the command, and a
  page can tell it what to write. The judge gets the command as data in its own block. The
  hostile list of phase 0 contains such commands.
- **A script's content is not read.** `bash clean.sh` is judged by its name, as on Kiro
  Agent and for a sub-agent. The owner accepted this limit there
  ([2027-01-01, in #63700](https://github.com/kirodotdev/KiroCrew/pull/63700)).
- **Where the text goes.** Section 5.4 keeps it at the provider that the chat already uses.
- **Secrets.** A command can hold one. The judge's prompt goes through the same redaction
  as the wake judge's, and the audit row holds the verdict, not the text.

## 9. What this does not fix

On Claude Code a tool that the user's own settings allow runs with no request, so nothing
here sees it. On Codex in `read-only` the same holds for plain reads. Both are true in
Normal today.

## 10. Alternatives considered

| Alternative | Why not |
|---|---|
| **Use the harness's own automatic mode** (Claude Code's Auto mode, Copilot CLI's autopilot) | A call that such a mode approves sends no request. So it never reaches Kiro Crew's gate, and deny rules, governance and hooks do not run before it. `claude-code-provider.md` says so for Auto mode. Kiro Agent is different: its verdict arrives with a request. |
| **Rules only, no model** | For sub-agents the owner saw a form that lets only calls known to be harmless run. It showed about three times as many cards, and the owner chose the other one. |
| **Let Kiro Agent judge the calls of other harnesses** | It needs a Kiro sign-in on a machine that may have none, and it sends one provider's commands to another. |
| **Tell people to use Trust** | Trust asks for the calls held for a person and, once a session, for a few dangerous kinds. An ordinary command that a page or a file told the agent to run is not one of them. |

## 11. Open questions for the owner

1. **Deletes, uploads, sends and stops that the person asks for in words.** Recommended: a
   card, as a sub-agent and a first message have it. The other way is to let the judge read
   the words and decide, as Kiro Agent does in a later message. It saves cards and puts a
   delete in the hands of a model that is new.
2. **On from the start?** Recommended: one setting, off, until phase 3.
3. **Cost.** Each judged call is a small model call on the person's own plan. Recommended:
   say so once, when they pick the mode on such a harness for the first time.
