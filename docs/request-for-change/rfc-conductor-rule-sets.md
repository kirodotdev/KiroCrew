---
title: Named conductor rule sets, chosen per chat, on the shipped conductor
summary: "Nothing built; it changes no code. Answers [#49102](https://github.com/kirodotdev/KiroCrew/issues/49102); acceptance requested from a maintainer. Verified at `df746b9bf5`: `conductor.md` is one file per layer that every conductor mode chat in a workspace reads (`rules_files` and `conductor_rules_section` in `worker_guidance.py`), and an edit of `agent.crew_mode_agent` moves every open conductor mode chat (`_apply_crew_mode_agent` in `dashboard/server_runtime/config_watch.py`). Proposes named rule sets in `<layer>/conductors/<name>.md`, one or none picked per chat on the guidance chip and added after the shipped conductor's prompt as text only, building on `rfc-conductor-worker-profiles.md` v0; and, separately, that an edit of `agent.crew_mode_agent` applies to new chats only."
status: draft
author: jeeshofone
created: 2026-12-08
last-audited: 2026-12-13
audited-at: df746b9bf5
doc-pr: 52152
implementation-prs: []
tracking-issues: [49102]
supersedes: []
superseded-by: []
revision: 2
---

# RFC: Named conductor rule sets

**Status:** draft. Nothing built; this document changes no code. Answers
[#49102](https://github.com/kirodotdev/KiroCrew/issues/49102); acceptance requested
from a maintainer. Revision 2 replaces revision 1 (custom-agent conductors), which a
maintainer declined on
[#49115](https://github.com/kirodotdev/KiroCrew/pull/49115#pullrequestreview-6256386894):
the conductor is not meant to run a custom agent, so it stays easy to update. Checked at
`origin/main` `df746b9bf5`. Citations name a file (under `src/kiro_crew/` unless named
otherwise) and a symbol.

## Summary

[rfc-conductor-worker-profiles.md](rfc-conductor-worker-profiles.md) v0, shipped in
[#50644](https://github.com/kirodotdev/KiroCrew/pull/50644) and on in every build but
LTS since 2026-12-20, already lets an owner give workers named
guidance per chat and give every conductor the rules in `conductor.md`. This RFC adds
one thing on top: **named conductor rule sets**. An owner keeps several files such as
`release.md` and `docs.md`, and picks at most one per conductor mode chat. The chosen
file's text is added after the shipped conductor's prompt, the way `conductor.md` is
today. It changes no tool, server, skill, model, approval, sandbox or memory.

## Motivation

- Different goals need different planning rules. A release goal and a docs goal split
  work, pick reviewers and decide "done" differently (#49102).
- `conductor.md` is one file per layer, read by every conductor mode chat in that
  workspace (`worker_guidance.py`, `rules_files`; appended by
  `conductor_rules_section`, called from `context_assembly/agent_spec.py`,
  `_resolve_agent_prompt`). Two goals in one workspace cannot have different rules.
- The other lever, `agent.crew_mode_agent`, swaps the whole conductor for every chat,
  which is what revision 1 tried to build on and what the review declined.

## Goals

- Several named rule sets per crew, one or none picked per conductor mode chat.
- The conductor stays `kirocrew-conductor`, so its spec, grants and skills update with
  Crew.
- A rule set is text only and grants nothing.
- Reuse what v0 shipped: its file reader, its caps, its owner route, its chip and its
  edition gate.

## Non-goals

- Custom agents as conductors (revision 1, declined).
- Any field that changes what a conductor can use, matching v0's own non-goal.
- Rule sets for workers: worker guidance already covers them.
- A UI editor for rule files: files are edited by hand, as in v0.
- Bots, `spawn_run` chats and workflows, which v0 also leaves out.
- The released-conductor root fix: [#49103](https://github.com/kirodotdev/KiroCrew/issues/49103).

## Design

### 1. Files

A rule set is `<layer>/conductors/<name>.md`, beside v0's `<layer>/workers/`: frontmatter
`name` and `description`, then a body. Layers, the project-replaces-global rule, the
no-link reader, the size and count caps, name checks and the "ignored keys" listing are
v0's, read through the same functions (`worker_guidance.py`, `_layer_files` and
`list_guidance_with_omitted`) pointed at the new folder. `conductor.md` stays as it is,
for rules every conductor in the workspace should get.

### 2. Choosing one per chat

The chat's choice is one name or none, stored on the conductor's ledger header beside
v0's choice (`work_ledger_records.py`, `ConductorRecord.worker_guidance`), as a new
optional field `conductor_rules`. Only the owner's existing route writes it
(`dashboard/handlers/worker_guidance_chip.py`, `api_worker_guidance_put`, behind
`require_owner_dashboard_request`). The default is none. The choice can change at any
time and applies from the conductor's next turn, because the rules are rendered into
the prompt on every turn, as `conductor.md` is.

A child conductor that a chat dispatches inherits the parent chat's rule set, the way
v0's `effective_settings` hands a child its parent's worker guidance list.

### 3. Prompt order

1. The shipped conductor prompt (`kirocrew-conductor`).
2. `conductor.md`, global then project (v0).
3. The chosen rule set, under `## Conductor rule set <name> (from <path>)` with v0's
   "grants nothing" line and its structural-marker neutralizing
   (`worker_guidance.py`, `_GRANTS_NOTHING`, `_untrusted`).

The set comes last because it is the most specific to the goal.

### 4. UI

The Board's guidance chip (`website/src/components/crew/WorkerGuidanceChip.tsx`) lists
the rule sets in its "Conductor rules" section with one choice, "None" first, and shows
each file's description, path and errors as it does for worker guidance. Nothing is
added to the composer.

### 5. Edition

Wherever worker guidance is on: every build but LTS (`worker_guidance.enabled`). In the
LTS edition no `conductors/` file is read, the stored choice is ignored and every prompt
is as on `main`.

## Security considerations

A rule set adds prompt text and nothing else, under the same rules as v0's files: a
heading that names its path, the "grants nothing" line, neutralized markers, and every
frontmatter key other than `name` and `description` ignored and listed. The choice is
written only through the owner-gated route, so an agent, a Bot or an app cannot pick a
set for a chat. A cloned repo can ship a project set, as it can ship `conductor.md`
today; it applies only to a chat whose owner picks it. Text can still steer the
conductor's behaviour, as any prompt can, but it cannot add a capability.

## Separate proposal: `agent.crew_mode_agent` applies to new chats only

Independent of the rule sets, and acceptable or declinable on its own. The setting's
help text says it "Takes effect live for new chats" (`config/sections_agent.py`,
`AgentConfig.crew_mode_agent`), but an edit moves every open conductor mode chat onto
the new agent (`dashboard/server_runtime/config_watch.py`, `_apply_crew_mode_agent`;
`dashboard/crew_mode_migration.py`, `migrate`), pinned by
`test/test_crew_mode_decisions.py`, `test_a_changed_conductor_moves_every_idle_root_and_audits_each`.
The proposal: an owner's edit moves no open chat; the migration keeps only its other
job, carrying chats across a change of the shipped default when the owner never set the
key. It ships as its own small PR if accepted.

## Migration plan

| Phase | What | Exit criteria |
|---|---|---|
| 0 | This revision accepted | `status: accepted` |
| 1 | `conductors/` files, the `conductor_rules` field, prompt layering | With set X chosen, the conductor's prompt ends with X's section after `conductor.md`; its tools, grants and servers equal `kirocrew-conductor`'s; an unknown or broken name adds nothing and the chip shows the error; an LTS build renders as on `main` |
| 2 | Chip section | One choice or none per chat; the change applies on the next turn; a child conductor gets its parent's set |
| S | The separate settings proposal, if accepted | An owner's edit of `agent.crew_mode_agent` moves no open chat; a shipped-default change with the key unset still moves chats on the old default |

## Alternatives considered

**A goal-scoped section in shared `conductor.md`, picked by the conductor.** This
option needs no picker and no new write route, but it does not keep the goals
apart. `conductor_rules_section` appends `conductor.md` to every conductor mode chat
in the workspace, so a docs chat would still receive the release checklist. The
conductor would decide which section applies from its own reading of the goal, and
nothing would record that choice for the owner to see or correct. Under this
proposal the owner chooses a named set, and the ledger header stores it as
`conductor_rules`. A child conductor inherits it, and no other named set reaches
the chat.

## Interaction with recorded decisions

- `docs/decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md`:
  kept in full. A rule set adds no server or skill.
- `docs/decisions/2026-10-27-crew-mode-is-a-composer-switch-to-the-conductor-template.md`:
  unchanged. The switch still turns on the shipped conductor.
- [rfc-conductor-worker-profiles.md](rfc-conductor-worker-profiles.md): extended, not
  replaced. Revision 1's alternatives (one global key, custom agents, folder
  conductors) are recorded in its git history on this PR.

## Open questions

| # | Question | Proposed default |
|---|---|---|
| 1 | Should this be an amendment to `rfc-conductor-worker-profiles.md` instead of its own document? | Its own document, so the guidance RFC's v0 record stays as shipped; merge them if the maintainer prefers |
| 2 | May an owner set a default rule set for new chats? | Not in v1; none until picked |
| 3 | May a conductor dispatch a child conductor with a different set? | No; the child inherits, as v0's guidance list does |
| 4 | Accept the separate settings proposal with this RFC, or on its own PR? | On its own PR |
