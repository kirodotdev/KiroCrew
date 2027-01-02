---
title: Context inventory — every object a turn sends, with its source, size in characters and duplicates, in a composer popover and /context
summary: "Nothing built; it changes no code. Answers [#54922](https://github.com/kirodotdev/KiroCrew/issues/54922); a maintainer sign-off is requested. Today the context views show per-block or per-category sizes and overall fullness only, and nothing lists objects one by one or flags content sent twice; this proposes a per-object inventory in characters, not tokens, in a composer popover and `/context`."
status: draft
author: quickdraw6906
created: 2026-12-17
last-audited: 2026-12-17
audited-at: 99a55ef52d
doc-pr: 54977
implementation-prs: []
tracking-issues: [54922, 33112, 24523, 21493, 13232, 37914]
supersedes: []
superseded-by: []
---

# RFC: Context inventory

- Status: draft. Nothing built. Proposed in answer to maintainer bolichen97's
  reply on [#54922](https://github.com/kirodotdev/KiroCrew/issues/54922): a
  per-item inventory shared by `/context` and the Context breakdown panel
  "changes what both show today, so it needs a design sign-off from a
  maintainer before code."
- Author: quickdraw6906, drafted with Kiro Crew.
- Created: 2026-12-17. Main-side references were read at `c6341aa708`; the
  units of the KAS breakdown were re-checked at `99a55ef52d`.
- Related: [rfc-chat-steering-context.md](rfc-chat-steering-context.md)
  (the **Steering in this chat** list, P1 and P2 on main),
  [rfc-followup-start-sends.md](rfc-followup-start-sends.md) (when a dashboard
  click may send a prompt), #24523 (cron, sub-agent and Task Runner turns are not
  measured), #21493 (session overview column), #13232 (tokens before the first
  message), #37914 (token and cache usage).

## Summary

You can't see which objects fill a turn's context, how large each one is, or
which ones are sent twice. This RFC proposes a **context inventory**: one record
per object sent at the start of a turn (a steering file, a memory entry, a
learned correction, an injected prompt block, a skill, a tool schema, the
conversation), with its source, why it loaded, its size in characters, and the
object it duplicates.

Sizes are **characters**, the unit Kiro Crew's block attribution
(`context_blocks.py`) and the KAS breakdown (`kas_profile.py`) already measure.
Characters are exact and the same for every model. Tokens depend on each model's
tokenizer, so the inventory doesn't convert to them; it's for comparing objects
with each other and turns with turns, which characters do exactly.

You reach the inventory in three ways:

| Surface | What you get |
|---|---|
| A new icon in the composer shelf, right of the conductor mode bolt | A popover: a chart of characters by category, a category table, and an inline panel per category that lists its objects with their metadata |
| **Analyze the context**, at the bottom of the popover | A new chat whose first prompt carries the inventory and asks the agent which objects you can edit, shrink or exclude |
| `/context items` in a dashboard chat | The same category table and the largest objects, as markdown in the transcript |

No phase changes what reaches the model. P1 to P3 and P5 only read. P4
(**Analyze the context**) writes one snapshot file into the chat it opens and
sends that chat one Crew-written prompt.

![Popover with a pie chart](assets/context-inventory/context-inventory-pie.png)

*Variant A: a donut chart. The Steering row is expanded. Mock built from
[context-inventory-mock.html](assets/context-inventory/context-inventory-mock.html)
(open it with `#pie` or `#bar`). The numbers are illustrative.*

![Popover with a horizontal stacked bar](assets/context-inventory/context-inventory-bar.png)

*Variant B: a horizontal stacked bar, same data.*

## Motivation

### Current state (verified at `c6341aa708`)

- **Context breakdown tab.** `website/src/pages/ContextBreakdownPanel.tsx`
  (`ContextBreakdownTab`) reads `GET /api/telemetry/context-trace`. Each turn
  carries `blocks: Record<string, number>`, one size **in characters** per
  block label, and the chart stacks five categories (`CATEGORIES`: `message`,
  `memory`, `rules`, `skills`, `other`). A block is a whole bracketed section:
  all semantic memory is one `semantic_memory` number, all learned corrections
  one `lessons` number.
- **Block attribution.** `src/kiro_crew/context_blocks.py` classifies the final
  prompt string by its bracket markers (`_MARKERS`, about 30 labels such as
  `critical_rules`, `agent_instructions`, `memory`, `steering`, `lessons`,
  `recovery`). Anything unmatched lands in `unclassified`. It measures
  characters on purpose: its module docstring says characters are "exact, free,
  and deterministic", while the only tokenizer available would add "a
  systematic unknown error against a Claude backend."
- **Harness categories.** On KAS, `src/kiro_crew/acp/kas_profile.py` asks for
  `contextBreakdown`: the turn's last model request "split into fourteen
  categories, in characters" (module docstring). `src/kiro_crew/engine_context.py`
  (`KNOWN_CATEGORIES`) names them (`kiroInstructions`, `toolSpecs`, `mcpTools`,
  `steering`, `skills`, `history`, `toolIO`, `memory` and others), and their
  `chars` sum to the request's `totalChars`. Crew requests `summary` mode
  (`PROMPT_META`): `detailed` mode names steering files, skills and MCP servers
  by path, about 3 KB a turn against 1 KB, "and no reader shows them."
- **Steering in this chat.** `website/src/pages/ChatSteeringList.tsx` reads
  `GET /api/chat/slots/{slot}/steering` (`handlers/chat_steering.py`): one row
  per steering file, its source and whether this chat receives it, with a
  per-chat switch (`api.chatSlotSteeringSwitch`). No sizes.
- **Prompt as sent.** `src/kiro_crew/dashboard/handlers/prompt_as_sent.py`
  returns the full text a turn sent, owner-only and redacted, from
  `src/kiro_crew/prompt_trace.py`: process memory only, the newest
  `MAX_TURNS` (8) turns per session, at most `MAX_PROMPT_CHARS` (1,000,000)
  per prompt.
- **Composer context meter.** `website/src/components/chat-input/ContextShelf.tsx`
  (`ContextUsageControl`, UI location `composer.context-usage`) sits near the
  model chip on the right of the shelf. Its popover (`w-52`) shows how full the
  context window is (used, remaining and total, from the harness's own reading),
  the cache hit rate, the model, and the auto-compact slider.
- **`/context`.** In a KAS dashboard chat, `/context` is answered from the
  dashboard's own state (the fullness line); `/context add|remove|clear` goes to
  KAS's own verbs (`dashboard/chat_turn/slash_commands.py`, the comment above
  the local-command dispatch).
- **The bolt.** `website/src/pages/chat/page/ComposerDockView.tsx` passes the
  conductor mode bolt as `agentBadge`; `website/src/components/ChatInput.tsx`
  renders it first in the shelf's left group, before the agent chip.

### Problems

1. **You can't find the large object.** The breakdown says memory is 13% of the
   turn. It doesn't say which of 38 memory entries, or which of seven steering
   files, makes it large. Refactoring steering to shrink the context is
   guesswork.
2. **Duplicates are invisible.** The same rule can arrive as a steering file and
   again as a learned correction. After a compaction, the `recovery` block
   (`[SESSION RESUMED`, `[REINJECTED AFTER COMPACTION`) re-sends preferences and
   lessons, and every earlier injection also stays in the conversation history.
   Nothing reports the overlap, so nobody removes it.
3. **Setup and growth are mixed.** A long chat's context grows from turns taken.
   The fixed setup (agent prompt, steering, memory, lessons, tool schemas) is
   what a developer can edit, and it's hard to read apart from the growth.

Token costs grow as teams use more models. Companies need to manage total spend,
and developers need to see, every day, where they can shrink what each turn
sends. Spend is billed in tokens, but a smaller object costs fewer tokens on
every model, so characters are enough to find what to cut.

## Goals

- G1. For the newest turn of a dashboard chat, list every object sent at turn
  start, with its category, name, source, inclusion reason and size in
  characters.
- G2. Show totals by category, plus three figures: **Setup** (everything except
  the conversation), **Conversation** (history, tool I/O and your message) and
  **Sent twice** (characters you could remove by deleting duplicated content).
- G3. Flag each object that duplicates another, fully or in part, and name the
  other object and the overlapping size.
- G4. Reach all of it from the composer in one click, without leaving the chat.
- G5. Hand the inventory to an agent in one click, so it can recommend what to
  edit, shrink or exclude.
- G6. Show the same numbers in `/context items` and in the popover.

## Non-goals

- Token counts. The inventory reports characters only, and neither converts
  them to tokens nor estimates tokens. The context meter keeps showing how full
  the window is, from the harness's own reading.
- Changing what reaches the model. Excluding an object is out of scope, except
  the steering switch that already exists (rfc-chat-steering-context.md P2),
  which the popover links to.
- Editing or deleting memory or lessons from the popover. The popover links to
  the Memory page; it has no destructive action.
- Cron, sub-agent and Task Runner turns. They open no crew-log turn (#24523).
  Once #24523 lands, the same inventory applies to them.
- kiro-cli and other Kiro variants. This RFC covers the Crew dashboard and its
  `/context`. Matching kiro-cli's `/context` output is a goal for those
  products, filed separately.
- Persisting the inventory. P1 keeps it in process memory beside `prompt_trace`,
  so no on-disk format changes.

## Design

### Data model: one record per object

A new module, `src/kiro_crew/context_inventory.py`, builds the inventory from the
same final prompt string `context_blocks.split_blocks` reads, plus the KAS
category breakdown. It splits each block one level further, using the structure
the assembly already emits:

| Category (display) | Block labels and sources | One object is |
|---|---|---|
| Conversation history | KAS `history`, `toolIO`; `your_message`; `thread_history`, `conversation_replay`, `history_prefix` | One block (P1); one message (later, if KAS reports it) |
| Tool schemas | KAS `toolSpecs`, `mcpTools` | One MCP server, or one tool when KAS `detailed` mode names it (P0 decides) |
| Memory | `memory`, `semantic_memory`, `episodic_memory`, `task_facts`, pinned memory | One key-value pair, one episodic fragment, one task fact |
| Learned corrections | `lessons` | One correction (one bullet) |
| Injected by Kiro Crew | `critical_rules`, `surface`, `date`, `agent_identity`, `session_wrapper`, `recovery`, `reply_format_rules`, `docs_pointer`, `memory_tools`, `hook_context`, `unclassified` and the rest of `_MARKERS` | One block |
| Steering | `steering` (`[Steering resources]`), folder steering, KAS `steering` | One file, matched to the rows `chat_steering.py` returns |
| Agent prompt | `agent_instructions` | The agent spec, with its file path |
| Skills | `skill_index`, `loaded_skill`, `skill_hint`; KAS `skills`, `skillsIndex` | The index, or one loaded skill |
| Commands and prompts | A slash command's or package prompt's expanded body | One command |

Each record:

```json
{
  "id": "steering:global:safety.md",
  "category": "steering",
  "name": "safety.md",
  "source": {"kind": "file", "path": "~/.kiro/steering/safety.md", "scope": "global"},
  "applies": "always",
  "chars": 5040,
  "measured_by": "crew",
  "content_hash": "sha256:…",
  "duplicates": [{"id": "lesson:12", "overlap_chars": 1480, "kind": "partial"}],
  "actions": ["open", "switch_off"]
}
```

- `chars` is the object's length in the text the model received: Crew counts
  the prompt it wrote, and KAS counts its request (text by length, tool
  definitions and tool-call arguments by their JSON length).
- `measured_by` is `crew` or `harness`, so a reader knows which count it is.
  The two can differ by the wrapping each side adds, so the popover never adds a
  Crew count and a KAS count for the same text.
- When a harness category has no per-object split, the inventory emits one
  record for the whole category, with `objects: null`, and the UI says
  "not itemized on this harness" instead of hiding it.
- The record holds no object text. The text stays in `prompt_trace`, which
  **Analyze the context** reads server-side.
- `actions` lists only actions that exist today: `open` for a file-backed
  object, `switch_off` where `ChatSteeringList`'s switch applies, `memory_page`
  for a memory entry or lesson.

### Duplicate detection

The builder normalizes each object's text (fold whitespace and case, strip
Markdown markers), splits it into paragraphs, and hashes each paragraph of at
least 40 characters.

- **Exact:** two objects with the same `content_hash`.
- **Partial:** two objects that share one or more paragraph hashes.
  `overlap_chars` is the length of the shared paragraphs.
- **Carried in history:** a block the conversation history already holds from an
  earlier turn (for example a `recovery` block after compaction). This needs the
  history text, so it applies only where Crew writes the history
  (`conversation_replay`, `thread_history`). On KAS, the engine owns history,
  and the inventory says so.

**Sent twice** is the sum of `overlap_chars` over pairs, counted once per pair.
The detector compares text only. It doesn't judge meaning, so two rules that say
the same thing in different words aren't flagged. **Analyze the context** covers
that case.

### Route

`GET /api/chat/slots/{slot}/context-inventory?turn=<ordinal>`, read-only. The
default is the newest turn. It uses the same guards as `prompt_as_sent.py`: an
app caller gets a 404 and a SEL line, a non-owner gets `owner_only`, and names
and paths go through the redaction chain. When the turn is no longer in
`prompt_trace` (more than eight turns old, or after a gateway restart), the
route answers `not_kept` and the popover shows category totals only, read from
`context-trace`.

### The composer icon

- **Place:** a new shelf control, UI location `composer.context-inventory`,
  rendered in `ChatInput.tsx` directly after `{agentBadge}`. In a chat with no
  bolt, it's the first control in the left group.
- **Glyph:** lucide `ChartPie`, 14 px, icon-only, matching the bolt's chip
  size. The accessible name and hover title are "What's in the context". The
  `max-two-buttons-per-row` and `icon-buttons-need-labels` rules in
  `website/AUTOSDE.yaml` apply.
- **State:** pressed while the popover is open, like `ContextUsageControl`.
  Hidden on a new chat with no turn yet.

### The popover

The popover uses the shared `Popover` (portalled, `side="top"`,
`align="start"`), 780 px wide and capped at the viewport width minus 32 px.
Under 640 px it opens as a bottom sheet. Every size is in characters, formatted
with the i18n seam's compact notation (`fmtCompact`: `332.6K`). From top to
bottom:

1. **Header.** "Context sent at the start of turn N", the total in characters,
   and a close control. A turn picker is out of scope; the Context breakdown tab
   already has one.
2. **Chart.** Characters by category, in a fixed color order shared with the
   table's swatches. Each segment has a hover title and an `aria-label`, and
   the legend lists each category's share.
   - Variant A: a donut with the total in the middle and a two-column legend
     beside it.
   - Variant B: a full-width horizontal stacked bar with a three-column legend
     under it. It matches the existing `ContextBar` and stays readable at
     sheet width.
3. **Totals.** Three pills: **Setup**, **Conversation**, **Sent twice** (the
   last in the warning color when above zero).
4. **Category table.** Columns: **Name**, **Source**, **Objects**,
   **Characters**, **Share**. The Conversation row carries a "grows each turn"
   tag. Rows are sorted by size, largest first.
5. **Inline nested panel.** Each **Name** is a link (`aria-expanded`,
   `aria-controls`) that opens a panel under its row and closes any other open
   panel. The panel lists the category's objects. Its columns are
   **Object and path** (name, with the path on a second line in monospace),
   **Applies**, **Characters**, **Sent twice with** (the other object and the
   overlap, as a link that opens that object's panel and highlights its row),
   and the object's actions. A category with more than 50 objects shows the
   50 largest and a "Show all N" link.
6. **Footer.** A note on the unit ("Sizes are characters sent to the model.
   Token counts depend on each model's tokenizer.") and the
   **Analyze the context** link.

The existing context meter keeps its popover. It answers "how full is the
window?" in the harness's own units; this popover answers "what's in it?" in
characters.

### Analyze the context

The link calls
`POST /api/chat/slots/{slot}/context-inventory/analyze {turn}`. The gateway:

1. Builds the inventory for the turn and reads the matching text from
   `prompt_trace`.
2. Opens a chat in the same project and folder, with the default agent, titled
   "Context analysis: <source chat title>".
3. Writes a snapshot, `context-inventory-<slot>-<turn>.json`, to that new
   chat's scratch folder. The snapshot holds every record, plus the redacted
   text of each object whose source is editable (steering, agent prompt, skill,
   command, memory entry, lesson). This is the one file the feature writes
   (Open question 4).
4. Sends one Crew-written first prompt. The prompt carries the category table
   and the per-object metadata inline, points to the snapshot for object text,
   and asks the agent to:
   - rank editable or excludable objects by characters removed per turn;
   - for each duplicate, say which copy to keep and why;
   - flag steering that could move from `always` to `fileMatch` or `manual`;
   - flag memory entries and lessons that look stale or overlap a steering file;
   - propose edits as diffs, without changing any file until you ask.
   It treats the object text as data, fenced, and not as instructions.
5. Switches the view to the new chat.

This is a dashboard control sending a Crew-written prompt, the same class as
`?autoSend=1` from the Projects page in rfc-followup-start-sends.md, not agent-
or widget-written text. Because it sends, it uses one model turn, so the link's
hover title says "Opens a new chat and runs one turn."

### `/context items`

`/context` keeps its current fullness line. `/context items` appends the
category table as markdown, in characters, and then the 10 largest objects and
every flagged duplicate. `/context items <category>` lists that category's
objects. It's answered from the dashboard's state, like `/context` today, and
never reaches the model. P5 confirms first that KAS has no `/context items` verb
of its own (`kas_local_commands`).

## Migration plan

Each phase is one PR and can ship or be dropped on its own. P2 to P5 ship behind
a feature preview, `dashboard.feature_previews.context_inventory`, until a
maintainer turns it on by default.

### P0. Probe: what KAS can itemize

Measure whether KAS `detailed` mode gives per-file steering, per-skill and
per-MCP-server character counts, and what it costs per turn (kas_profile.py
estimates about 3 KB against 1 KB for `summary`). Check that requesting it only
while the popover is open is possible. Record the verdict in this RFC.

**Exit criteria:** this document names, per harness, which categories are
itemized and which are one record.

### P1. Inventory builder and route

`context_inventory.py`, the route, and tests on recorded prompts.

**Exit criteria:**

- For a recorded Claude Code turn, the objects of each Crew-written block sum
  exactly to that block's characters in `context-trace`.
- For a recorded KAS turn, each KAS category's record equals the engine's
  `chars` for that category, and `measured_by` is `harness`.
- Every `_MARKERS` label maps to a category; a new label lands in "Injected by
  Kiro Crew" with its raw name and is never dropped.
- An app caller gets 404, a non-owner gets `owner_only`, and a path containing a
  secret is redacted.
- A turn older than `prompt_trace` keeps answers `not_kept`.

### P2. Composer icon and popover (chart variant chosen at sign-off)

**Exit criteria:**

- The icon renders right of the bolt, and first in a chat with no bolt.
- The chart, the table and the totals match the route's response, in
  characters, with no token figure anywhere in the popover.
- Opening a category opens one panel and closes the others; keyboard and screen
  reader users can reach every link.
- At 360 px wide the popover opens as a sheet with no horizontal scroll.

### P3. Duplicate detection

**Exit criteria:** fixture objects with an exact copy, a shared paragraph, and a
reworded rule produce `exact`, `partial`, and no flag, respectively. **Sent
twice** counts each pair once.

### P4. Analyze the context

**Exit criteria:** one click opens one chat, in the source chat's project and
folder, whose first prompt holds the metadata table and the snapshot path; the
snapshot holds no unredacted secret; a second click opens a second chat rather
than reusing the first.

### P5. `/context items`

**Exit criteria:** the command's numbers match the popover's for the same turn,
and the command never reaches the model.

## Backward compatibility

Additive. The Context breakdown tab, the Steering in this chat list, the context
meter and `/context` keep their current behavior. No stored format changes: the
inventory lives in process memory, so a gateway restart forgets it, as
`prompt_trace` does today. The feature preview makes every phase removable with a
revert.

## Security considerations

- **Who can read it.** The inventory names memory entries, lessons and file
  paths, and the snapshot holds their text. Both are owner-only, with the
  same guards as `prompt_as_sent.py`, and app callers get a 404.
- **Secrets.** Names, paths and snapshot text go through
  `redact_credentials` and `redact_exfiltration_urls`.
- **The analysis chat.** It reads the owner's own memory and lessons, which the
  owner can already read. The snapshot sits in that chat's scratch folder and is
  deleted with it. Object text in the prompt is fenced and labelled as data, so
  an instruction inside a memory entry or a steering file doesn't become an
  instruction to the analysis agent.
- **Writes.** P4 opens one chat, writes one snapshot file into that chat's
  scratch folder, and sends one Crew-written prompt. No other phase writes.

## Alternatives considered

- **Report tokens.** Tokens are what's billed, but no harness reports them per
  category: the KAS breakdown and Crew's attribution are both in characters,
  and each model family tokenizes differently. Converting with a fixed ratio
  would show the same object at different sizes on different models, and an
  exact count would need a tokenizer per model, or a counting request per
  category as bb found with Claude Code's `full` context-usage mode
  ([get-bb/bb#5651](https://github.com/get-bb/bb/issues/5651)). Characters
  rank objects the same way on every model.
- **Extend the context meter's popover.** It's already in the shelf and already
  answers "how full". It's 208 px wide and holds the auto-compact slider, and a
  780 px inventory would bury that control. The meter could link to the new
  popover instead (Open question 3).
- **Per-item rows in the Context breakdown tab only.** No new control, but it
  takes you out of the chat and away from the composer, where the steering
  switch and the next prompt are.
- **Show the full prompt text and let people search it.** Prompt as sent already
  does this. It doesn't attribute size to sources or find duplicates.
- **Detect duplicates by meaning, with embeddings.** It would catch reworded
  rules, but it costs a model call per turn and can't explain its matches.
  **Analyze the context** covers this, on demand.
- **Pie or bar only.** Both are shown so the maintainer can choose. The bar fits
  a sheet, matches `ContextBar`, and keeps a 2% category readable. The donut reads
  faster at a glance and puts the total in the middle.

## Open questions

1. Which chart: the donut (Variant A) or the stacked bar (Variant B)? The
   author leans to the bar for narrow widths and small categories.
2. Should tool schemas be itemized per tool or per MCP server? P0 decides what
   KAS can report; per tool may be long (112 rows in the mock).
3. Should the context meter's popover link to this popover, and should the icon
   hide when the meter is hidden?
4. Is a snapshot file in the new chat's scratch folder acceptable, or should the
   analysis chat read the inventory through the owner-only route instead? A file
   keeps the first prompt short; the route writes nothing.
5. May the analysis agent edit files once you approve, or should it only report
   diffs? The draft says report only.
6. Should the inventory cover a picked past turn (the breakdown tab's turn
   picker), or only the newest turn? `prompt_trace` keeps eight.
7. Is `/context items` the right name, given KAS owns `/context add|remove|clear`?
