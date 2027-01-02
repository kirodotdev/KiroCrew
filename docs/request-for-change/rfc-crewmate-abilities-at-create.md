---
title: Crewmate abilities at create — say what a new Bot's worker can reach before its first run fails
summary: "Nothing built; it changes no code. Filed from [#37508](https://github.com/kirodotdev/KiroCrew/issues/37508), parked `tier:T3` pending a design sign-off; the status flips to `accepted` when a maintainer records it on the document's Status line. It amends `rfc-crewmate-goals` (\"New crewmate card\") and the `[Goal set]` kickoff (`rfc-crewmate-heartbeat`, 2026-10-29) and extends `rfc-crewmate-profile-settings` §3 in its own document. Verified at `fb275ee031`: `NewCrewmateDialog.tsx` offers no abilities at create, `goal_setup.kickoff_prompt` dispatches without having the Bot read its worker's reach through `worker_capabilities` (which every conductor has), and `conductor.mate_tools_identity_manual` does not tell a preview-off Bot to; `EnrollAsBotDialog.tsx` already carries the create-then-add step the design reuses."
status: draft
author: garohop
created: 2026-11-15
last-audited: 2026-12-09
audited-at: fb275ee031
doc-pr: 37534
implementation-prs: []
tracking-issues: [37508]
supersedes: []
superseded-by: []
---

# RFC: Crewmate abilities at create — say what a new Bot's worker can reach before its first run fails

- Status: draft. Proposes three independent changes; nothing is built. Filed from
  [#37508](https://github.com/kirodotdev/KiroCrew/issues/37508), which triage
  parked as `tier:T3` pending a design sign-off. Claims about today's code were
  checked at `fb275ee031` (main, 2026-12-09). Citations name symbols, not lines, as the docs lint asks.
- Author: garohop
- Amends, in this document so the accepted ones are not edited:
  [rfc-crewmate-goals.md](rfc-crewmate-goals.md) ("New crewmate card", the
  Advanced fields) and the `[Goal set]` kickoff
  ([rfc-crewmate-heartbeat.md](rfc-crewmate-heartbeat.md), 2026-10-29 amendment:
  `goal_setup.kickoff_prompt`); extends
  [rfc-crewmate-profile-settings.md](rfc-crewmate-profile-settings.md) §3 by one
  row. Sits inside [rfc-mate-owned-agent-config.md](rfc-mate-owned-agent-config.md)
  §5.1/§5.4 and the 2026-11-04 decision
  ([conductors stay simple](../decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md)):
  a mate copies a custom agent's abilities **once, as its starting point**, and
  grows through its own Abilities afterwards. Nothing here adds anything to a
  conductor.

## 1. Summary

A new Bot's worker starts as the source-defined worker base plus the edition's
additions, and nothing in the create path says so. The user learns the Bot
cannot reach Slack, Chorus or a data source only after a worker run has already
failed. The gateway can answer it for a Bot's next worker
(`mate_capability_catalog.lookup`, which every conductor reads through
`worker_capabilities`) and already has a reviewed create-then-add-abilities
flow (`EnrollAsBotDialog`). This RFC surfaces that knowledge at the three
moments the user is already looking: the create dialog, the `[Goal set]`
kickoff, and the Profile card. Every default stays as it is:
nothing is added to a Bot without a press on an Add or a card, and the Dynamic
capabilities preview stays off.

## 2. Motivation

### Current state (at `fb275ee031`)

- **Create.** The header comment of `website/src/pages/members/NewCrewmateDialog.tsx`: "Every
  crewmate starts as Kiro Crew's own source-defined worker; abilities are added
  afterwards in its editor (Add abilities), so there is no template to pick
  here." Its Advanced region holds Goal, Workspace, Model, Triggers and Session
  colour (`WorkspaceField`, `ModelField`, `TriggersField`, `SessionColorField`);
  no field, hint or sentence mentions abilities. The only ability text on the
  card is the Goal hint (`pages.membersPage.create_job_hint`).
- **First turn.** `welcome.offer_tools` (`src/kiro_crew/crewmate_prompts.json`)
  tours exactly three `ui.show` locations, `members.profile-tab`,
  `members.schedule-tab`, `members.goals-tab`, and says "Put no other location
  in that guide." `src/kiro_crew/docs/ui-index.generated.json` has `members.edit` and
  `members.profile` but no location for the editor's Abilities section.
- **Goal set.** `goal_setup.kickoff_prompt` builds the hidden `[Goal set]` turn
  from `goal_setup.kickoff_head` through `goal_setup.one_thing`.
  Step 2 (`goal_setup.kickoff_step2`) hands research to a worker with
  `session_create` right away. No line names what that worker can reach.
- **The data exists, and a Bot is never told to read it.**
  `mate_capability_catalog.lookup(spec, query)` answers for a conductor's next
  worker, and every conductor reaches it through `worker_capabilities`
  (`GET /api/session-control/worker-capabilities`,
  `dashboard/handlers/worker_capabilities.py`), Dynamic capabilities on or off:
  with no query only the worker's MCP server names (`servers`, and a count
  past `LOOKUP_NAMES`); with one,
  `worker_has`, `matches` and, when any match, `gateway_only`, the switched-on
  gateway servers the worker lacks. Through `worker_capabilities` a query
  answer also names matching skills, and for a Bot's worker it says an
  installed skill outside its scope can be added with `request_capabilities`
  (`mcp_worker_capabilities._skill_sentences`). With the preview off,
  `member_capability_catalog.api_member_self_capabilities` answers only
  `lookup`, "the read every conductor has through `worker_capabilities`", with
  "no gateway catalog, registry search or card pointer" (the "Off" table in
  `docs/system-specs/modules/crew-mode.md`). But the only sentence in `crewmate_prompts.json` that names
  `worker_capabilities` is about skills. The preview-on identity text
  (`conductor.mate_tools_identity`) tells a Bot to check what its worker can
  use before it hands off; the preview-off variant
  (`conductor.mate_tools_identity_manual`) does not. The hand-off result line
  (`mate_capability_catalog.dispatch_summary`, attached by
  `crewmate_dispatch_capabilities._note`) stays behind
  `crewmate_dynamic_capabilities.enabled_for(member)`, a flag that is "off by
  default" (the module docstring of `crewmate_dynamic_capabilities.py`). So a
  Bot created from the standard dialog dispatches its first worker without
  having asked.
- **Failure path today.** The worker opens its report with
  `mate_worker.MISSING_CAPABILITY_PREFIX`; `mate_thread_wakes.report_prompt`
  tells the conductor. With the preview off, the conductor tells the user what
  it lacks (`worker_report.missing_capability_manual`) and, on the user's next
  message, calls `request_capabilities`, whose first call raises the Preview
  opt-in card instead of the capabilities card (`api_member_self_propose`'s
  `opt_in` branch and `_raise_opt_in` in `handlers/member_self.py`); the user
  presses **Turn on**, then presses the real card, then the work is re-sent
  (`goal_setup.capabilities_added`). One wasted run and two cards for a fact
  a read at kickoff could have shown.
- **Profile card.** The `crew-profile-dynamic-capabilities` row of
  `pages/members/CrewProfileSettings.tsx` shows "Dynamic capabilities · Let
  {name} ask you for tools" (`pages.membersPage.profile_dynamic_capabilities_switch`),
  whose hint ends "Off: only you add them, in {name}'s advanced settings." The
  list it points at is two clicks away: pencil (`members.edit`) → General →
  **View abilities** (the `next-open-advanced` button in
  `CrewEditorNextDialog.tsx`, `crewEditorNext.open_capabilities`), and the
  Profile tab never says the list
  exists.
- **A precedent already on main.** `pages/overview/EnrollAsBotDialog.tsx`:
  "Enroll as bot" on a custom agent creates a Bot on the built-in worker, then
  mounts `WorkerKitPane` with that agent as `initialTemplate`, so its abilities
  are previewed and written only on confirm, with a footer of **Finish without
  abilities** / **Done** (`docs/system-specs/modules/crew-mode.md`, "Custom
  agents tab").
  That is the two-step the Bots page's own "+" lacks.

### Problems

1. The one decision that shapes what a Bot can do is made silently, at create,
   by omission.
2. The recovery costs a failed run and two cards, once per Bot per missing
   system, and the second card is a *preview opt-in* the user did not ask about.
3. A preview-off Bot is never told to ask what its worker can reach before it
   hands off, although every conductor can read it (`worker_capabilities`).
4. Abilities are undiscoverable from the surface the user actually visits (the
   Profile tab).

On the author's install: three Bots beside a chat agent with 30 MCP servers;
one Bot has 18 added, two have none. Both were created from the standard dialog.

## 3. Goals

- G1. Before a Bot's first worker run, the user has seen, in words, what its
  worker can reach and that more can be added.
- G2. A create can carry an ability set the product already knows how to add
  (a custom agent's), through the reviewed add, with nothing written before a
  press on Add.
- G3. At the `[Goal set]` kickoff the Bot reads its worker's reach before it
  dispatches and, when the server names show a gap, tells the user what the
  goal will likely need that it lacks, whether or not the Dynamic capabilities
  preview is on, through the read every conductor already has.
- G4. The Abilities list is one click from the Profile tab.

## 4. Non-goals

- Turning the Dynamic capabilities preview on by default, or copying any
  agent's abilities to a Bot without a press. Both widen what runs without
  asking; they are a separate product decision.
- Adding anything to the conductor (decision 2026-11-04).
- Changing the welcome tour (`welcome.offer_tools`) or adding a UI-index
  location for the Abilities section; §5.3 gives the discoverability without it.
- A worker-base read for a Bot that does not exist yet (see Open question 2).
- The adjacent failure where a worker server exists but cannot start
  ([#32778](https://github.com/kirodotdev/KiroCrew/issues/32778)), and copying a
  whole Bot ([#36866](https://github.com/kirodotdev/KiroCrew/issues/36866)).

## 5. Design

### 5.1 Create dialog: say the starting point, offer the reviewed add

Two additions to `NewCrewmateDialog.tsx`, both inert unless used.

**a. One sentence under Create**, in the card's muted hint register:
"Starts with Kiro Crew's basics. Add more under Abilities." No count: the
reads of a worker's reach take a member name (`GET /api/agents/{name}/capabilities`,
`/worker-kit`) or a calling conductor session (`worker_capabilities`), and the
dialog has neither a Bot nor a session yet. The sentence is static text in
`pages.membersPage`.

**b. Advanced → "Copy abilities from"**, a `SimpleSelect` over the installed
custom agents (the same list the editor hands `WorkerKitPane` as
`kiroAgentOptions`, read from `GET /api/agents/installed` by
`useCrewEditor`'s `agents-installed` query), default "None". The create request is
unchanged: `kiro_agent` stays `DEFAULT_CREWMATE_TEMPLATE`, since a create may
only start from the
built-in worker (`mate_template_unsupported`). When a pick was made and the
create succeeds, the dialog does what `EnrollAsBotDialog` does after its create:
its body becomes `WorkerKitPane` with `templates={[pick]}` and
`initialTemplate={pick}`, the footer offers **Finish without abilities** until
the add lands and **Done** after, and the dialog cannot close while a create or
an add is in flight. The chat opens (`first_greeting`) on Done or
Finish, as it does today on create. With no pick, nothing changes: create
closes the dialog and opens the chat exactly as now.

Reuses: `WorkerKitPane` (`templates`, `initialTemplate`, `onApplied`), its
`POST .../worker-kit/preview` and `PUT .../worker-kit` (`api_member_worker_kit`,
owner-only, revision-checked, purely additive), and the Enroll strings
(`enroll_skip`, `enroll_done`) or copies of them under `pages.membersPage`. No
server change.

### 5.2 `[Goal set]` kickoff: read the reach before dispatching

In `goal_setup.kickoff_prompt`, between step 1 (`goal_setup.kickoff_head` and
its tail) and step 2, one new step, **1b** (`goal_setup.kickoff_reach`, a new
prompt key with an `_about` entry): "Before you hand this off, call
worker_capabilities with no query: it lists the servers your worker has. If
goal {n} will likely need a system that none of them could cover, tell the user
in one sentence which one, and that it can be added under your Abilities. That
is a statement, not a question. If a server may cover it, or
worker_capabilities refuses, say nothing about it." Then step 2
(`goal_setup.kickoff_step2` or `goal_setup.kickoff_step2_ledger`) as today.

The step is narrow on purpose:

- **No query.** A bare call answers with the worker's server names, a count
  past `LOOKUP_NAMES`, and nothing else (`lookup`'s `servers`, rendered by
  `mcp_worker_capabilities.render`). A
  query answer can also carry `gateway_only`, skill keys and a
  `request_capabilities` line; the step asks for none of it, so it changes no
  row of the "Off" table of `crew-mode.md`. The cost: the Bot judges by server
  names alone, and a server whose name does not name the system it carries can
  read as a gap. So the step says nothing when a server may cover the system.
- **A statement, not a question.** Every tail of step 1 ends "Ask nothing else
  yet." (`goal_setup.kickoff_ask_nothing`, `kickoff_heartbeat_tools`,
  `kickoff_heartbeat_no_tools`), and `goal_setup.one_thing` is "Ask the user
  about one thing at a time." The step's own text asks nothing, so it
  contradicts none of those strings, nor the goal-setup bullet of `crew-mode.md`, which gains one
  sentence for the step.
- **No new input.** `kickoff_prompt` keeps its signature, and
  `goal_setup._goal_prompt`'s `build` reads nothing new. The step is the same
  text in every variant: `worker_capabilities` is granted in the same tuple as
  the `session_create` that step 2 calls (`_CONDUCTOR_DASHBOARD_GRANTS` in
  `agent_parts/spec_grants.py`). A preview-on Bot also gets the summary on
  step 2's `session_create` result (`_note`); the step is not switched on the
  preview, so the kickoff reads no flag.
- **A refusal changes nothing.** `worker_capabilities` is refused to the
  callers its docstring lists (a channel-linked chat, for one); the Bot then
  says nothing about it, and the kickoff runs as it does today.

What the user does with the sentence is already designed. They add the system
under Abilities, which §5.3 puts one click from the Profile tab, or they tell
the Bot they want it. On that message the Bot's identity text applies
unchanged: preview on, `conductor.mate_tools_identity` (look for it with
`find_capabilities`, and `request_capabilities` raises the capabilities card);
preview off, `conductor.mate_tools_identity_manual` (`request_capabilities`,
whose first call raises the Preview opt-in card; **Turn on** raises the held
request (`goal_setup.tool_access_on`), **Not now** leaves it off and every
later call is refused with a plain line; `crewmate_dynamic_capabilities.py`,
module docstring). A Bot without the mate tools has no `request_capabilities`
and points the user to its Bot page (`conductor.no_mate_tools_identity`); the
Abilities sentence holds for it too.

The step itself requests nothing. If a Bot goes on to call
`request_capabilities` in the kickoff turn, as its identity text allows, the
existing rule for a hidden turn decides, untouched: only a draft naming servers
this gateway already runs is admitted (`api_member_self_propose`'s
`not_user_turn` check and `_gateway_servers_only`), and with the preview off
that first call raises the Preview opt-in card (`_raise_opt_in`). Whether the
step should also tell the Bot to request nothing in that turn is part of Open
question 5.

Step 2 still dispatches in the same turn, so the research run can still report
the gap. What the step buys is G1 and G3: when the names show a gap, the user
has been told, in the Bot's words and before that report, what the worker lacks
and where to add it.
Whether the kickoff should ask and wait instead is Open question 5.

`crewmate_dispatch_capabilities._note` is **not** changed: the hand-off result
line keeps its gate, since this RFC does not relitigate the preview. Open
question 1 asks whether it should.

### 5.3 Profile card: an Abilities row

In `CrewProfileSettings.tsx`, directly above the Dynamic capabilities
`RowGroup`, one `RowStatic` with the `Puzzle` icon: label **Abilities**
(`crewEditorNext.section_capabilities`), sub-line
"{n} connections" from the member's capability rows (`crewCapabilitiesKey`,
`GET /api/agents/{name}/capabilities`, counting `mcpServers` rows; "—" while the
read is pending, and the shared `ErrorNotice` when it failed, as the other rows
do), and a **View abilities** button (`crewEditorNext.open_capabilities`) that
opens the editor on section `builtFrom`, the same navigation General's
`next-open-advanced` button performs. The Dynamic
capabilities hint's last sentence changes from "in {name}'s advanced settings"
to "under Abilities above", so the two rows read as one story.

### 5.4 Strings

New: `pages.membersPage.create_starts_with`, `create_copy_abilities`,
`create_copy_abilities_none`, `create_copy_abilities_hint`,
`profile_abilities_count`; prompt key `goal_setup.kickoff_reach`. Changed:
`profile_dynamic_capabilities_hint` (last sentence). Each with its
`en.context.json` entry; `en-XA` and the locale catalogs regenerate as the
i18n parity tests require.

## 6. Migration plan

Three PRs, independently shippable and abandonable. Order is by value per
line changed.

**Phase 1 — §5.3 Profile row** (frontend only).
Exit: on a Bot's Profile tab an "Abilities" row shows the server count and a
"View abilities" button; pressing it opens the editor on `builtFrom`
(`next-open-advanced`'s target); a capabilities read that fails shows the
`ErrorNotice` and leaves the Dynamic capabilities row usable; the Dynamic
capabilities hint names "Abilities above". `rfc-crewmate-profile-settings.md`
§3 gets the row listed in the same PR.

**Phase 2 — §5.2 kickoff reach step** (Python + `crewmate_prompts.json`).
Exit: `kickoff_prompt` output contains the `goal_setup.kickoff_reach` step
between step 1 and step 2 in every variant (mate tools or not, ledger or not);
steps 1 and 2 are unchanged; the prompt-key audit test passes with the new
`_about` entry; `kickoff_prompt`'s signature, `_goal_prompt` and `_note` are
untouched (their existing tests pass unchanged); the goal-setup bullet of
`crew-mode.md` names the step in the same PR.

**Phase 3 — §5.1 create dialog** (frontend only).
Exit: the create card shows the starting-point sentence; with no Advanced pick,
`POST /api/agents` body and the post-create navigation are byte-identical to
today (existing dialog tests pass unchanged); with a pick, after create the
dialog shows `WorkerKitPane` for the new Bot with that template preselected,
`Finish without abilities` closes without a `PUT`, `Add` performs the preview
then `PUT`, the dialog refuses to close while either is in flight, and the chat
opens afterwards.

## 7. Backward compatibility

No config, file or API shape changes. Existing Bots gain only the Profile row
and, on their next `[Goal set]`, the reach step. A Bot created with no pick is
created exactly as today. The Enroll dialog is untouched.

## 8. Security considerations

- Nothing is added to a Bot's file without the user pressing Add (§5.1) or a
  card (§5.2); both paths are the existing owner-only, revision-checked writes.
- The reach step shows the Bot nothing it cannot already read. It goes through
  `worker_capabilities`, a read behind the internal secret and the
  session-control caller gates that changes nothing and leads to no card. A call
  with no query answers with the worker's server **names** only, cut to a plain
  character set and capped at `LOOKUP_NAMES` (`mate_capability_catalog.lookup`).
- The hidden-turn admission rule for capability cards is unchanged
  (`_gateway_servers_only`): a registry install or a skill still needs a turn
  the user sent.
- The step asks for nothing the "Off" table of `crew-mode.md` withholds: a call
  with no query returns no gateway list, no skill key and no
  `request_capabilities` line. What a query answer carries for a preview-off
  Bot is unchanged.
- The Dynamic capabilities default is unchanged; the opt-in card remains the
  only way in.

## 9. Alternatives considered

- **Preview on by default, or copy the default chat agent's abilities to every
  new Bot.** Both widen auto-approvals silently. Out of scope by §4.
- **A fourth welcome-tour stop at Abilities.** Needs a new UI-index location and
  touches the generator (`ui_index.py`); §5.3 gives the same discoverability
  from the tab the tour already visits.
- **Drop the create-dialog picker and rely on Enroll.** Enroll lives under
  Customize → Custom agents, the page for agent templates; a user creating a
  Bot from the Bots page's "+" never passes it. §5.1 brings the same step to
  that door.
- **Put `dispatch_summary`'s line in the kickoff, ungated.** The "Off" table of
  `crew-mode.md` gives a preview-off Bot no capability summary on a hand-off
  result (`crewmate_dispatch_capabilities._note`). The same summary in the
  kickoff, with its gateway list and its `request_capabilities` pointer, would
  reverse that rule by another door. A `worker_capabilities` call with no query
  gives the worker's names without either.
- **Have the step look each system up by name.** A query answer matches tools
  as well as server names and shows whether this gateway has the system, so it
  judges a gap better than names alone. But through `worker_capabilities` it
  can also carry skill keys and a per-skill `request_capabilities` line, more
  than the step needs. §5.2 takes the bare call and has the step stay silent
  when a server may cover the system.
- **Do nothing at the kickoff.** That is today's behaviour: the user first
  hears of the gap from a failed run.
- **Do nothing.** The path recovers; it costs a failed run and two cards per
  missing system, once per Bot.

## 10. Open questions

1. Should a preview-off Bot see its worker's reach beyond the kickoff? Either
   `conductor.mate_tools_identity_manual` gains a sentence telling it to read
   `worker_capabilities` before it hands off work that needs an outside system
   (the preview-on text has the matching sentence, about the hand-off result
   and `find_capabilities`), or `crewmate_dispatch_capabilities._note` loses
   its `enabled_for` gate so every `session_create` / `session_send` result
   carries the line. The first is a prompt sentence; the second reverses the
   "Off" table's rule on every hand-off result. Neither is proposed here; a
   maintainer call.
2. Is a count worth a new member-less read (`GET /api/capability/worker-base`:
   the base's server names after the edition's additions) so §5.1a can say
   "and {n} connections"? Phase 3 ships the static sentence without it.
3. §5.1b wording: "Copy abilities from" vs the Enroll page's framing, which
   avoids the word "copy" because "Bots with their own copy" means something
   else there (`crew-mode.md`, "Custom agents tab"). "Start with the abilities of" is the
   candidate.
4. Which of the three phases, if any, the maintainers want. They are
   independent; §6 orders them by value per line.
5. Should the kickoff ask, and wait? Step 1b tells, and step 2 dispatches in
   the same turn, so the first research run can still report the gap. Asking
   would change the "Ask nothing else yet." tails of step 1, would need a rule
   for `goal_setup.one_thing` when step 1 also asks about the Heartbeat, would
   sit against both identity texts' "the chat need not ask first whether you
   may request it", and would either hold step 2 for the answer (the kickoff
   stops being one turn) or ask after the dispatch. The opposite tightening is
   open too: should the step tell the Bot to request nothing in the kickoff
   turn, so no card appears before the user has replied? Neither is proposed
   here; a maintainer call.
