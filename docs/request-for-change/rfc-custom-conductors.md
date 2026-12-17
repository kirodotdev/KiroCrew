---
title: Named conductor rule sets on the shipped conductor
status: draft
author: jeeshofone
created: 2026-12-08
last-audited: 2026-12-16
audited-at: c184a83bfd
doc-pr: 49115
implementation-prs: []
tracking-issues: [49102]
supersedes: []
superseded-by: []
revision: 2
---

# RFC: Named conductor rule sets

**Status: draft.** [Issue #49102](https://github.com/kirodotdev/KiroCrew/issues/49102)
asks how two goals in one workspace can use different planning rules. A release
chat might need a release checklist; a docs chat should not receive it. The
[maintainer review](https://github.com/kirodotdev/KiroCrew/pull/49115#pullrequestreview-6256386894)
declined custom-agent conductors so Crew can keep updating the shipped conductor.
This revision proposes extra instructions for `kirocrew-conductor`. No named set
has shipped, and no maintainer has accepted this design.

## What ships today

The [worker guidance RFC](rfc-conductor-worker-profiles.md) shipped a default-off
preview in [#50644](https://github.com/kirodotdev/KiroCrew/pull/50644). When
`conductor_worker_guidance` is on, `rules_files` in `worker_guidance.py` reads
`conductor.md` from the data home and then from the workspace's `.kiro/crew/`.
These rules apply across chats using shipped conductor templates. There is no
per-chat choice of conductor rules.

Worker guidance is separate. [#52947](https://github.com/kirodotdev/KiroCrew/pull/52947)
removed the per-chat worker checklist, default and write route. The Board now
lists files through the owner-only `api_worker_guidance_get`. A conductor can
choose a worker guidance file for an item; the owner need not enable it first.
This proposal leaves that decision and the read-only listing intact.

## Proposed choice

- Let the owner choose **one named set or None** for a chat running the shipped
  `kirocrew-conductor`. None is the default. Choosing `release` in one chat
  does not change another chat. There is no new agent or agent creator switch.
- A set is a Markdown file under `conductors/` in either rules layer. Like
  `workers/<name>.md`, it has a name matching the file stem, a description
  and a body. Use the existing file-size, count, name and no-link checks. Show
  the source path, including when a workspace file hides a global name.
- In the Board's Conductor rules section, show the choice and when it will
  take effect. Do not write into or revive `worker_guidance`.
- When assembling the conductor prompt, resolve the name within the chat's
  own layers. Append the selected body **after** the global and workspace
  `conductor.md` sections. Ignore front matter other than name and description.
- Use the existing prompt lifecycle. `_resolve_agent_prompt` in
  `context_assembly/agent_spec.py` adds conductor rules at session start or
  after compaction, not on each ordinary turn. A changed selection or file
  takes effect on the next such rebuild. Clearing a choice does not erase
  text already sent to the session. With the preview off, read no named set.

## How to tell whether it works

With the preview on, start a release chat and a docs chat in one workspace.
Pick `release` only in the first. At the next prompt build, both should get
`conductor.md`; only the first should also get the release text. Their shipped
tool and approval lists must stay unchanged. An unknown or unreadable set
should add no text and show its error on the Board. Turning the preview off
should suppress the named text on the next build without changing either file.

## Security considerations

Anyone who can write the data home's `conductors/` folder can change a global
set. A workspace set in `.kiro/crew/conductors/` can come from a cloned repo
or from anyone with write access to the workspace. Writing a file would not
select it: the proposed route to save the name on the chat's conductor ledger
would accept writes only from the owner. A child chat starts with None; it
does not inherit the parent's choice at dispatch.

Even when the owner selects a set, its body is untrusted file text. As in
`conductor_rules_section`, label it with its source path, neutralize structural
markers and include the “grants nothing” notice. The text can steer decisions;
it cannot change tools, servers, approvals, model, sandbox or memory.

## Alternatives considered

The owner could paste a release checklist into the chat without adding a picker
or a write route. After in-place compaction, `post_compaction_parts` rebuilds
the agent prompt but does not replay that message verbatim: a summary may omit
a checklist step, whereas the proposed set would be read from its file.

## Decisions still open

1. **Named sets:** Is a per-chat choice worth adding to shared `conductor.md`?
2. **Separate settings question:** Should editing `agent.crew_mode_agent` apply
   only to new chats? Its help text says “Takes effect live for new chats”.
   Today `_apply_crew_mode_agent` schedules migration of existing roots, with
   busy roots switching when idle. The docstring in `test/test_crew_mode_decisions.py`
   calls this owner decision 4, “one switch for every root”; the test
   `test_a_changed_conductor_moves_every_idle_root_and_audits_each` pins it.
   A new-chats-only rule would replace that decision. It needs its own ruling
   before any separate change; named sets neither need nor approve it.

The [shipped conductor decision](../decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md)
still applies. Worker guidance, released chat roots ([#49103](https://github.com/kirodotdev/KiroCrew/issues/49103))
and changes to conductor capabilities are out of scope. This RFC changes no code.
