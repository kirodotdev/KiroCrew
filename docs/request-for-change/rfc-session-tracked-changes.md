---
title: Session tracked changes — a stored list of the pull and merge requests a chat works on, a changes hover card, and grouped status reads for GitHub, GitLab, Bitbucket and Azure DevOps
summary: "Nothing on main; it changes no code. Acceptance requested from a maintainer. Its first slice, storage only, is open as [#42054](https://github.com/kirodotdev/KiroCrew/pull/42054). Verified at `0efb52512e`: a chat's source links are derived by `SlotProjection.source_links` from the content of loaded transcript rows, tool output is not scanned, the only stored pieces are `dismissed_source_links` and `source_links_off`, chip status is one or more provider reads per change (`gh` or `glab` processes, or HTTPS for Bitbucket Server and Gerrit) held in the in-memory `chip_status._check_cache`, and `parse_source_url` rejects Bitbucket Cloud and Azure DevOps URLs. Proposes a stored `tracked_changes` list per session (pull and merge requests the chat created, acted on, reported, watches, or that its agent or a person added; a mention makes no chip), a changes hover card on the sidebar that makes no provider call, and snapshots saved to disk with grouped per-host reads, for GitHub, GitLab, Bitbucket and Azure DevOps Services. Issues keep today's scan. Phase 0 measures and probes before the status work."
status: draft
author: kseam (drafted with an agent session)
created: 2026-12-14
last-audited: 2026-12-14
audited-at: 0efb52512e
doc-pr: 52823
implementation-prs: [42054]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Session tracked changes

Status: draft. Nothing is on main and this document changes no code. The first slice
of section 1, storage only, is open as
[#42054](https://github.com/kirodotdev/KiroCrew/pull/42054); it predates this
document and is in conflict with main as of 2026-12-14. Every claim about the code
below was read at main `0efb52512e` on 2026-12-14 unless it names another commit.
Acceptance is requested from a maintainer listed in `MAINTAINERS.md`.

Terms: a **change** is a pull request, merge request or Gerrit change (the code's
`kind: "change"`). A **source link** is the tie between a chat and a change or
issue, shown as a chip on the chat's sidebar card. A **tracked change** is a change
on a chat's stored list. A **snapshot** is the last status read for one change.

## Summary

A chat's source links are worked out by scanning the transcript rows loaded in
memory. The sidebar therefore shows changes a chat only talked about, misses changes
the chat opened itself, and loses older changes after a gateway restart. Status
costs one or more provider reads per change (`gh` or `glab` processes, or HTTPS for
Bitbucket Server and Gerrit). The periodic and turn-end reads cover only the first
three chips; the rest are read when "+N" is expanded. Status is lost on every
restart. Bitbucket Cloud and Azure DevOps changes get no chip.

This RFC proposes three things that depend on each other:

1. **A stored list of tracked changes per chat.** A change is on the list because
   the chat created it, acted on it, reported it, watches it, because its agent
   asked, or because a person added it. A change that is only mentioned gets no
   chip. This is the design #42054 starts; it is written down here because no RFC
   records it.
2. **A changes hover card on the sidebar.** Hovering a card's link count lists the
   chat's tracked changes with title, state and checks, with no provider call. The
   chips keep their look.
3. **Faster status.** Snapshots are saved to disk, every tracked change gets
   status, reads are grouped per host into as few requests as the host allows,
   merged changes stop being re-read, and a create, merge, close or push command
   triggers a read when it finishes.

All three are specified for GitHub, GitLab, Bitbucket (Cloud and Server) and Azure
DevOps Services through the existing provider contract. Gerrit keeps what it has.

### Decisions

Proposed by the author. Decisions 1 to 4 are the ones #42054 was built to; the
first was made on 2026-11-24.

1. **Changes only, first.** The list holds pull and merge requests. Issue chips keep
   today's scan until a later phase.
2. **A mention is not a link.** A pasted or mentioned change gets no chip. It stays
   in the Resources panel, where a person can promote it with one click.
3. **A person's unlink beats every automatic writer and the agent's tool.** Only a
   person brings an unlinked change back.
4. **No child writes to its parent's list.** A subagent's change reaches the parent
   only when the parent acts on it, tracks it, or a person adds it.
5. **How a change got on the list is display and audit data, never authority.** It
   grants no auto-merge, no wider credential, and it never closes or moves a chat.
6. **No new way to reach a host.** Reads keep the runners, credentials and binary
   rules that exist. Grouping happens inside them.
7. **No change state in the work ledger.** See [Non-goals](#non-goals).

## Motivation

### Current state

**Links are derived, not stored.** `SlotProjection.source_links`
(`dashboard/slot_projection.py`) walks the rows `summary_rows` yields, newest first,
runs `parse_source_url` (`dashboard/source_providers/links.py`) on each URL
candidate and de-duplicates on `SourceRef.identity`
(`dashboard/source_providers/contract.py`). The result lives in an in-memory cache.
The only persisted pieces are `dismissed_source_links` and `source_links_off` on the
session file's metadata line (`dashboard/slot_persistence/metadata_line.py`). The
docstring of `dismiss_source_link` (`dashboard/state_parts/source_links.py`) states
the model: "the link is DERIVED, so removing it would be undone by the next re-scan;
suppression is the only stable removal."

**Only loaded rows, and only a row's `content`, are scanned.** A session that has
not been opened since a restart is summarised from a bounded tail of its transcript.
A tool row's content is `"Tool: <title>"`; its output is kept in `meta["output"]`,
which the scan never reads. A link carries no field saying how the chat relates to
it.

**Chips are capped and ordered by mention.** `_budgeted_source_links` serializes
`_SERIALIZED_SOURCE_LINKS_PER_SLOT = 3` links per card, changes before issues,
newest mention first. The rest sit behind "+N", which reads `GET
/api/chat/slots/{slot}/source-links`.

**Removal is one-way and has one caller.** `DELETE
/api/chat/slots/{slot}/source-links/{identity}` records the identity in the
dismissed set (cap `_MAX_DISMISSED_SOURCE_LINKS = 512`) and writes a
`source_link_unlink` audit row. Its only dashboard caller is the "Remove merged PR
chips" sweep (`RemoveMergedCrChips.tsx`). There is no per-chip remove, no undo, no
way for a person to add a change, and no agent tool that adds, drops or lists.

**Status is read per change, by process, in memory.** The owner WebSocket loop in
`dashboard/ws.py` calls `schedule_tiered_check_refresh`
(`dashboard/source_providers/chip_refresh.py`) every `_CHECK_TTL_SECS = 60`.
`_refresh_check_status` reads one change per task:

| Host | Chip status today | Transport | Reads per change |
|---|---|---|---|
| GitHub, GitHub Enterprise (allowlisted) | yes | `gh` child via `runner._run_provider` | `gh pr view` plus 1 to 10 `gh api graphql` rollup pages |
| GitLab, self-managed (allowlisted) | yes | `glab api` child | 1 to 2 |
| Bitbucket Server / Data Center (allowlisted) | yes | HTTPS with a vault token (`bitbucket_server.py`) | 2 |
| Gerrit (allowlisted) | yes | HTTPS with a vault credential (`gerrit.py`) | 1 to 2 |
| Bitbucket Cloud | **no**: URL not recognised | none | none |
| Azure DevOps | **no**: URL not recognised | none | none |

The cache is the module-level dict `chip_status._check_cache`; nothing is written to
disk. Open changes re-read every 60 s for a chat active in the last
`_SOURCE_ACTIVE_WINDOW_SECS` (30 min) and every `_IDLE_CHECK_TTL_SECS` (15 min)
otherwise, with `_IDLE_CHECK_PER_ROUND = 2` idle reads per round gateway-wide.
Closed changes re-read every hour and merged ones every six (`_CLOSED_TTL_SECS`,
`_TERMINAL_TTL_SECS` in `cache.py`). A forced read runs at the end of any turn that
reached a provider (`refresh_slot_source_status`), floored at
`_CHECK_FORCE_MIN_INTERVAL_SECS = 10`.

**The sidebar paints chips from the slots payload.** `SessionSourceChips.tsx` and
`SessionLinksLine.tsx` read `slot.source_links[]`; a `source_status` WebSocket frame
patches them (`handleSourceStatus`, `patchSlotSourceLinks`). No request is made per
chip. A chip's only hover surface is a native `title`. The one rich hover layer,
`NeedsMeHoverLayer` (`NeedsMeHoverCard.tsx`), is mounted once for the whole list and
holds no change data.

**A second read path exists for monitors.** `monitoring/github_pull_request.py`,
`gitlab_merge_request.py`, `bitbucket_pull_request.py` (Bitbucket Cloud) and
`azure_devops_pull_request.py` read the same hosts behind one provider-neutral
contract ([rfc-token-efficient-monitors.md](rfc-token-efficient-monitors.md)).
Their target grammar is in `monitoring/targets.py`. The GitHub monitor already reads
up to `_MAX_SUBJECTS_PER_QUERY = 25` changes per GraphQL document. Neither path
shares a cache with the other.

### Problems

1. **A chat's own change can be missing.** `gh pr create` prints the new URL in tool
   output, which is not scanned. The Spend tab already detects the same event from
   tool output (`_created_alone` and `_pr_events` in
   `dashboard/handlers/usage_outcome.py`), so two features disagree about whether a
   chat opened a change.
2. **Older changes vanish after a restart.** The scan never reads disk, so a change
   outside the loaded rows has no chip until the session is opened and paged.
3. **A chat's card shows changes it does not own.** Any URL in a user message, an
   assistant message or a status note becomes a chip. A coordinating chat that
   lists other chats' changes fills its three slots with them.
4. **Order is unstable.** Repeating a URL moves its chip to the front.
5. **People cannot correct the list.** No add, no per-chip remove, no undo.
6. **Two hosts have no chips.** Bitbucket Cloud and Azure DevOps Services URLs are
   rejected by `parse_source_url`, although both have monitor kinds.
7. **Sub-page URLs are rejected.** `/pull/N/files`, `/pull/N/checks` and
   `/-/merge_requests/N/diffs` produce no link.
8. **Status is expensive per change.** A GitHub chip costs at least two processes
   per read. That is why the periodic read covers only three chips per card, the
   rest wait for "+N" to be expanded, and idle chats are limited to two reads a
   minute.
9. **Status is lost on restart.** After a boot every chip is bare until its first
   read lands.
10. **A state that cannot change keeps being read.** A merged change is re-read
    every six hours for as long as the chat exists.
11. **An agent's own merge or push waits for the turn to end** before the chip
    moves.
12. **Rate limits and missing credentials are silent.** The chip path has no pause
    on a 429 and does not honour the `github:api` cooldown the monitors honour
    (`monitoring/github_provider_errors.py`). A host with no credential leaves a
    bare chip and retries every TTL; the reason shows only in the detail panel.
13. **There is no quick way to see what a chat's changes are.** A chip shows a
    number and glyphs. The title, and any change past the third, needs a click.

## Goals

- A chat's card shows the changes that chat works on, in a stable order, and still
  shows them after a restart.
- A change the chat opens or acts on is tracked without the agent restating its
  URL.
- A person can add, pin and unlink a change, and can undo their own unlink.
- An agent can add, drop and list through one tool, and cannot undo a person's
  unlink.
- Hovering the link count shows every tracked change with its title and state,
  without a provider call.
- Chips have last-known status in the first slots frame after a restart.
- Reading status for N changes on one host costs far fewer than N reads where the
  host allows it. Phase 0 sets the number per host.
- The above works on GitHub, GitLab, Bitbucket Cloud, Bitbucket Server and Azure
  DevOps Services, with self-hosted hosts recognised through the existing
  allowlists.

## Non-goals

- **Changing how a chip looks.** Provider mark on every chip, the purple merged
  icon, the count button and "+N" stay as they are.
- **Issues.** Issue chips, issue unlinks and the Issues tab keep today's scan.
- **Closing, archiving or otherwise moving a chat because a change merged.**
- **Tracking changes in the work ledger.**
  [rfc-conductor-pr-land-tracking.md](rfc-conductor-pr-land-tracking.md) was
  withdrawn as "over-engineered; too specific to the PR type". This RFC stores the
  list on the session. A worker's report is read once, as a trigger; nothing is
  added to the ledger.
- **Replacing monitors or changing their contract.**
- **Tracking from `git push`.** A push names a branch, not a change, and mapping it
  costs a provider call per push.
- **Webhooks or host event streams.** See [Alternatives](#alternatives-considered).
- **Azure DevOps Server (on-premises).** Raised in [Open questions](#open-questions).

## Design

### 1. The tracked-changes list

**Where.** On the session file's metadata line, as `tracked_changes`, through the
codec that carries `dismissed_source_links`
(`dashboard/slot_persistence/metadata_codec.py`). It restores, rebinds and forks
with the transcript, and a row whose window has not loaded has its chips at boot.

**Entry.**

| Field | Meaning |
|---|---|
| `identity` | `source_ref_identity_key(ref)`, the key dismissals already use |
| `url` | canonical URL from `parse_source_url`, updated to the newest one a writer gives |
| `sources` | up to four `{kind, ref}`, distinct by kind; `ref` is a short pointer such as a tool-call digest or an item id |
| `added_at` | time of the first add; the order key |
| `pinned` | set by a person only |

Provider, kind, number and label are not stored. The reader parses `url` again each
time, so a tampered entry or a host no longer allowed shows nothing.

**Caps and writes.** 64 entries (`_MAX_SOURCE_LINKS_PER_SLOT`), 16 pinned; past the
cap the oldest unpinned entry goes. The list is written to disk only when
membership, a pin, an entry's URL or its set of source kinds changes. A repeat
capture of a listed change with the same URL and a source kind it already has
writes nothing.

**Writers.** Each writes to the calling chat's own list, through one function
(`track_change` in #42054) under the slot's existing source-link transaction lock.

| Source kind | What adds the change |
|---|---|
| `created` | A finished tool row whose command is one create call, with the new change's URL alone on an output line. This is the Spend tab's predicate, moved out of `usage_outcome.py` into a module both features import. An "already exists" answer is tracked too (it is the branch's own change) and still not counted by Spend. |
| `acted` | A finished tool row that runs a write verb on a named change: `gh pr checkout`, `edit`, `comment`, `review`, `ready`, `merge`, `close`; `glab mr checkout`, `update`, `note`, `approve`, `merge`, `close`; a `gh api` write to `repos/<o>/<r>/pulls/<N>`. Reads (`view`, `list`, `diff`, `checks`) never count. The target is a URL argument, or an explicit number with the repository resolved the way the CLI resolves it. A target that cannot be resolved writes nothing. |
| `work_report` | A worker's `work_report` that names its change (`api_work_report`). The report's `pr` field is a bare number, so the repository is taken, in order, from the item's acceptance `repo` (set for `pr_checks` and `pr_merged`), from a change URL in the report's `artifacts` whose number matches, or from the remotes of the worker's project folder, resolved as for `acted`. No repository, no write. |
| `monitor` | Arming a change monitor on the chat (`_monitor_watch`, a target update, or the dashboard's create). `also_wake_on` extras are not tracked. |
| `code_channel` | The code channel's own branch change (`refresh_pr` in `slack/code_channels/workspace/publishing.py`). |
| `agent` | The `track_change` tool, below. |
| `person` | "Track as change", below. |
| `seeded` | The one-time import for sessions that exist today, below. |

Rules every writer shares:

- A tool row that belongs to a native child of the turn (`_native_child_tc` in
  `dashboard/chat_turn/tool_results.py`) is skipped. Subagents started with
  `spawn_run` run their own loop and never reach the parent's rows.
- A refused or non-final tool call writes nothing.
- An unlinked identity is skipped.

**The agent tool.** One `kirocrew-core` tool, `track_change`, with `{action: add |
drop | list, url}` and no free-text field.

- The caller's session comes from `require_strict_session_key`, as for
  `monitor_watch`. A key that `binding_key_for` (`autonudge.py`) does not map to a
  chat (a subagent, a cron run, a hook) is refused.
- `add` accepts a change URL that `parse_source_url` accepts. For an unlinked
  identity it changes nothing and says the person removed it.
- `drop` removes an entry of any source, so an agent that abandons a change can say
  so. It writes no unlink. The code channel's own change cannot be dropped.

**The person.** Three routes, each keeping the gates the unlink route has today
(app isolation, the `expect` session identity, the pinned transcript, and a recheck
against the durable line inside the lock):

| Action | Route | Effect |
|---|---|---|
| Unlink | existing `DELETE .../source-links/{identity}` | remove the entry, add the identity to `dismissed_source_links` |
| Pin, unpin | new `PUT` and `DELETE .../source-links/{identity}/pin`, owner only | set or clear `pinned` |
| Track as change | new `POST .../source-links` with `{url}`, owner only | add with source `person`; if the identity was unlinked, clear that in the same write |

"Track as change" is offered on a Resources row and on a change link in a message.
"Pin" and "Unlink" are offered on a chip, in the session menu and in the Changes
tab. Adding clears an unlink; nothing else does. Each route writes an audit row in
the class `source_link_unlink` uses.

**What the card shows.** For a seeded chat, the change chips are the list: pinned
first, then newest `added_at`. Repeating a URL never reorders them. Issue chips
still come from the scan and take only the slots no change wanted, as today. A chat
that is not seeded yet keeps today's scan.

**Sessions that exist today.** A marker, `tracked_changes_seeded`, records that a
session was imported. On bind and at boot, a session without it is read once from
disk, off the event loop, newest session first. The import replays only what the
writers would have captured: `created` and `acted` hits over stored tool rows (their
output is on disk), from the row after the newest typed `/clear`, plus live state
(armed monitors, the worker's reported change, the code channel's change). The
import cannot tell whether an old `/clear` ran, so it uses the typed row, which is
the boundary today's scan uses. Each hit
goes through the same write function, so it honours unlinks and merges with live
writes. Incognito and temporary sessions are skipped. Mentions are not imported.

**`/clear`, fork, rewind, rebind.**

- A `/clear` that ran drops every entry that is not pinned and has no live source
  (an armed monitor on it, or the code channel's current change). Unlinks stay.
- A fork copies the list and the unlinks, so a forked chat cannot bring back an
  unlinked change.
- A rewind leaves the list alone, including an entry whose creating row was rewound
  away: the change exists on the host whatever the transcript says.
- A rebind that resets the dismissed set resets the list and the marker.

**The Changes tab.** It reads the list from `GET .../source-links` instead of
scanning loaded messages in the browser, so the tab and the chips agree. Its
browser-side dismissals (`localStorage` key `mc-pr-source-dismissed:<slot>`) are
migrated once to server unlinks.

**Parser changes that ride with this.**

- Sub-page URLs (`/files`, `/checks`, `/commits`, `/diffs`) parse to the change's
  identity instead of being rejected.
- The serialized link carries `provider`, `kind` and `identity`. The dashboard uses
  those instead of parsing the URL again in `revealSourceLink`, which today fails
  for a self-hosted chip until the dashboard config has loaded.

### 2. Bitbucket Cloud and Azure DevOps Services

- **Recognition.** `parse_source_url` accepts both hosts with the grammar the
  monitor kinds already validate (`parse_bitbucket_pull_request_target`,
  `parse_azure_devops_pull_request_target` in `monitoring/targets.py`), so each host
  has one grammar. Each new provider adds its entry to
  `_CASE_FOLDED_IDENTITY_FIELDS` from the host's documented case rules.
- **Marks.** Both get their own provider mark in `SourceProviderMark.tsx`; Bitbucket
  Server uses the Bitbucket mark.
- **Writers.** Each provider's descriptor declares its create and write verbs:

| Host | Create | Write verbs | How the change is identified |
|---|---|---|---|
| GitHub | `gh pr create`, `gh pr new` | section 1 | URL line, URL argument or number |
| GitLab | `glab mr create` | section 1 | URL line, URL argument or number |
| Azure DevOps | `az repos pr create` | `az repos pr update`, `set-vote`, `checkout`; the full list is fixed with fixtures in Phase 0 | the JSON result's change id and repository fields, or `--id` with the organization resolved as the CLI resolves it, checked against the grammar |
| Bitbucket | none (no first-party CLI) | none | an MCP tool result, the agent tool, a monitor, or a person |

  For an MCP tool whose name a descriptor lists as a create tool, the result must
  contain exactly one change identity for that provider that the tool input did not
  name.
- **Status.** Section 4.

### 3. The sidebar

**Chips.** Unchanged in look. Tooltips use each provider's word for a change from
`sourceProviderMeta.ts`.

**Count button.** It keeps the failed-checks dot. Its count and dot are computed
over all of the chat's tracked changes, not only the three in the payload. The
server sends that aggregate with the slot.

**Changes hover card.** Hovering or keyboard-focusing the count button or a chip
opens a card:

- Rows: provider mark, change label, title, lifecycle icon, checks glyph, and a pin
  marker.
- Pinned first, then newest added. Changes whose base branch is another listed
  change's head branch are indented under it as a chain. This uses `headBranch` and
  `baseBranch`, which all four hosts report.
- At most eight rows, then "Show all", which opens the Changes tab.
- A row whose host cannot be read says why in one line, for example that no sign-in
  exists for that host.

It is drawn by one shared layer for the whole list, the pattern `NeedsMeHoverLayer`
already uses: listen on the sidebar root, find the row by `data-slot-key`, mount one
popup. The quick-reply card keeps the row; the changes card opens only from the
link area, so the two do not compete.

**Where its data comes from.** The up-to-three links in the slots payload render at
once from the store. The rest come from `GET
/api/chat/slots/{slot}/source-links`, which is answered from the list and cached
snapshots and never waits on a provider. When a chat has more links than the
payload carries, the dashboard requests it as the pointer enters the link area,
before the open delay ends.

Today that handler (`api_chat_slot_source_links`) also schedules a read of the
revealed changes that are due, through `schedule_expanded_check_refresh`. For a
seeded chat it stops doing so: every tracked change is already on the refresh
clocks (section 4), so opening the card starts no provider read. For a chat that is
not seeded yet it keeps today's behaviour, and the card then starts the same due
reads "+N" starts.

**Click-through.** Hover or focus on a chip or the count button preloads the side
panel chunk (`LazySidePanel.tsx`), which today is fetched only on first mount.

**Updates.** The `source_status` frame is keyed by identity and carries every
snapshot field. That closes the gap where `mergeable` and `mergeStateStatus` on the
payload's chips change only with a new slots row.

**Chips inside messages are out of scope.**
[#49995](https://github.com/kirodotdev/KiroCrew/pull/49995) proposes a title on
hover for those and leaves sidebar chips alone. The two do not overlap. A snapshot
that already holds a title can answer that read without a provider call.

### 4. Status reads

**Snapshot.** The chip status keys stay (`ci`, `ciPending`, `state`, `mergeable`,
`mergeStateStatus`). The snapshot adds `title`, `updatedAt`, `mergedAt` or
`closedAt`, `headBranch`, `baseBranch`, `review`, `readAt` and, when a read cannot
be made, `unavailable` with a reason (`no_credential`, `no_cli`, `not_found`,
`rate_limited`). `review` uses the vocabulary the monitors already normalise to in
`monitoring/models.py`. Additions are additive on the wire.

**Saved to disk.** Snapshots are written, debounced, to a store in the data home
keyed by identity and credential scope, and loaded at boot. The store is a cache:
bounded, safe to delete, rebuilt by reads. The first slots frame after a restart
carries the last-known status and its `readAt`.

**Which changes are read.** Every tracked change, plus what a not-yet-seeded chat's
three chips, "+N" or the hover card ask for.

**Who can cause a read.** Nothing here widens that. Periodic and command-triggered
reads run only while an owner dashboard connection is open, as today: only an owner
socket runs the refresh loop in `dashboard/ws.py`, and `refresh_slot_source_status`
returns early without one. With no owner connected, a chat's turn starts no
provider read and the sidebar shows saved snapshots.

**The switches.** `dashboard.session_card_source_links` and the per-session
`source_links_off` still stop every sidebar read: periodic, command-triggered,
"+N" and the hover card. The Changes tab is not governed by them today and stays
that way: it reads status for what it shows while it is open.

**Grouped reads.** The provider contract gains an optional `read_many(refs)`. Each
refresh round groups the due changes by provider, host and credential scope and
hands each group to the provider in chunks.

| Host | Today | Proposed |
|---|---|---|
| GitHub, GitHub Enterprise | 2 or more `gh` processes per change | one aliased GraphQL document per 25 changes through the same `gh` runner, the shape the GitHub monitor already uses |
| GitLab, self-managed | 1 to 2 `glab` processes per change | one aliased GraphQL document per chunk through `glab api graphql`, if Phase 0 confirms it on gitlab.com and on the oldest self-managed version in support; otherwise unchanged |
| Bitbucket Cloud | none | the monitor kind's REST reader, one change per call |
| Bitbucket Server | 2 HTTPS reads per change | unchanged transport; a grouped read if Phase 0 finds one |
| Azure DevOps Services | none | the monitor kind's `az` reader, one change per call, on the idle clock unless the chat is active |

`_IDLE_CHECK_PER_ROUND` then counts groups, not changes.

**Clocks.**

| State | Today | Proposed |
|---|---|---|
| Open, chat active | 60 s | 60 s |
| Open, chat idle | 15 min | 15 min |
| Merged | every 6 h | final once `mergedAt` is known |
| Closed | every 1 h | every 1 h for 24 h after `closedAt`, then every 6 h |
| Read failed | retried every TTL | per change, doubling from 60 s to 15 min |
| Host unreadable | retried every TTL | every 15 min until one read succeeds |

A closed change can be reopened, so it is never final; it only moves to the slower
clock. A merged snapshot is still re-read by the manual refresh, by opening the
detail panel, and by a new add of that change.

**Reads triggered by the chat's own commands.** The `created` and `acted` writers
already see every finished create and write verb. When one fires, or a `git push`
finishes, the chat's open tracked changes are read at once, under the existing
`_CHECK_FORCE_MIN_INTERVAL_SECS` floor and the owner-connection rule above. The
turn-end read stays, because an auto-merge command returns before the merge.

**Rate limits.** A 429, a `Retry-After` or a host's secondary-limit answer pauses
that host and credential scope until the time given. The chip path honours the
`github:api` cooldown the monitors honour.

**Conditional requests.** Today only the github.com detail payload revalidates
(`_revalidation_applies` in `cache.py`). Phase 0 records which other hosts return
validators on the reads used here. Where they do, the snapshot read sends them.

**One read layer (last phase).** Chips, the Changes strip, monitors and
`dashboard/warm_task_brief_inputs.py` read through one snapshot service, so a
change that is tracked by a chat and watched by a monitor is read once per interval.
The monitor contract does not change.

### 5. Where this sits against the tenets

- *Safety first.* Every list write by a person is audited; a person's unlink wins;
  how a change got on the list grants nothing.
- *Easy to use.* github.com, gitlab.com, bitbucket.org and dev.azure.com work with
  no configuration beyond the sign-in each CLI or token already needs.
- *The gateway, not the replacement.* Reads run through the user's own `gh`, `glab`
  and `az`, under the rule in
  [the 2026-12-03 decision](../decisions/2026-12-03-pull-request-monitors-run-a-user-owned-gh-glab-or-az-by-default.md).
- *Everything is an app.* The list is session state and the card is the core
  sidebar. No built-in app is added. Apps keep reading changes through
  `ctx.source`.

## Migration plan

Each slice is one PR, ships on its own, and leaves both readers working.

**Part A: the list (GitHub and GitLab).**

| Slice | What ships | Exit |
|---|---|---|
| A1 | Storage, restore checks, caps, rebind, fork and `/clear` rules, a `?tracked=1` read. Nothing renders it. This is #42054. | A tampered entry is dropped on restore; a repeat write leaves the file byte-identical; a session file written by the new build loads on the previous release. |
| A2 | The shared helper out of `usage_outcome.py`; the `created` and `acted` writers. | The Spend tab's tests pass unchanged; `gh pr create` tracks the new change with no URL in any message; `gh pr list` and `gh pr view` track nothing; a native child's row is skipped. |
| A3 | The `work_report`, `monitor` and `code_channel` writers. | One failing-first test per hook; a repeated report writes nothing. |
| A4 | The seed. | A change created at row 10 of a 700-row session has an entry after a restart; an unlinked identity is not seeded; an incognito session is skipped. |
| A5 | Unlink reads the durable list; pin and person-add routes. | A missing `expect` is refused; person-add clears an unlink; a pin needs a durable entry. |
| A6 | Sidebar chips read the list for seeded chats; "Track as change", "Pin" and per-chip "Unlink". | A pasted change makes no chip; a tracked one keeps its chip and position across a restart and a repeated mention. |
| A7 | The `track_change` tool. | A subagent or cron caller is refused; an unlinked identity is refused with the reason; a second session cannot write the list. |
| A8 | The Changes tab reads the list; browser dismissals migrate. | The tab and the chips show the same set. |
| A9 | The change half of both scanners is removed once every session carries the marker. | No reference is left; issue chips are unchanged. |

**Part B: Bitbucket Cloud and Azure DevOps Services.** Recognition, marks, verbs,
chip status through the monitor readers. Blocked on Phase 0's `az` fixtures. *Exit:*
a `bitbucket.org` and a `dev.azure.com` change URL each produce a chip with state
and checks; with no credential the chip is plain and the snapshot says
`no_credential`; no sidebar read is made for either host when the chips switch is
off or no owner connection is open.

**Part C: status.**

- *Phase 0, measure and probe (no behaviour change).* Record, at a named commit:
  processes and requests per refresh round for 10, 50 and 200 changes per host;
  time from boot to first status. Probe: GitLab GraphQL aliases on self-managed;
  validators per host; the output of `az repos pr create` and its write verbs;
  whether a legacy `{org}.visualstudio.com` URL names the same change as its
  `dev.azure.com` form; grouped reads on Bitbucket. *Exit:* the verdicts are in
  `docs/request-for-change/plans/` and this RFC links them.
- *C1, snapshots on disk and the new fields.* *Exit:* after a restart the first
  slots frame carries state for every change that had it, with zero provider
  reads.
- *C2, grouped reads, clocks, triggers, rate limits.* *Exit:* a round with 50 due
  GitHub changes on one host starts at most the number of processes Phase 0 set; a
  merged change with `mergedAt` is not read again on a clock; a 429 stops reads for
  that host and scope until the time given; a finished `gh pr merge` moves the chip
  before the turn ends.

**Part D: hover card, aggregate count, preload, identity-keyed updates.** Needs A6
and C1. *Exit:* opening the card on a seeded chat starts zero provider reads and
never waits on one; for a chat with three or fewer changes it makes zero requests;
a list of 200 rows mounts one popup; the
card opens from keyboard focus; `mergeable` on a payload chip changes from a
`source_status` frame alone.

**Part E: one read layer with monitors.** Optional. *Exit:* a change that is both
tracked and watched is read once per interval, and a channel-bound monitor never
receives a snapshot read under the dashboard owner's credentials.

## Backward compatibility

- **From A6, a change that is only pasted or mentioned has no chip.** That is a
  take-away under `docs/system-specs/common/take-away-changes.md`, so the A6 PR
  carries its `Reader:` list. The link stays in Resources, and "Track as change"
  restores the chip in one click.
- **When an existing session is seeded, its chips change from "every mention" to
  "what the writers would have captured".** A chat that only discussed changes ends
  with none.
- **Between A6 and A8 the sidebar and the Changes tab can disagree**, because the
  tab still scans.
- **`/clear`.** Today a typed `/clear` hides earlier links even when it was queued
  or refused. With the list, only a clear that ran drops entries. The one-time
  import still cuts at the typed row.
- **Issues are unchanged throughout.**
- **Unlinks.** The stored format does not change. The spec sentence in
  `docs/system-specs/modules/learn-cron-dashboard.md` that a dismissal is
  "Permanent by design: a dismissal has no undo and no re-link" becomes: permanent
  against every automatic writer and the agent's tool; a person can add the change
  back.
- **Session file.** `tracked_changes` and `tracked_changes_seeded` are new optional
  keys; a file without them restores an empty, unseeded list, and an empty list
  adds no key.
- **Wire.** `source_links[]` gains the pin flag, the newest source kind and the new
  snapshot fields. Existing chip status keys keep their names and values.
- **Settings.** No key is added, renamed or re-defaulted.
- **Rollback.** Before A9, ignoring the list restores today's derivation. The
  snapshot store can be deleted at any time.

## Security considerations

- **Tool output is untrusted input to the `created` and `acted` writers.** The
  worst outcome of a wrong match is a wrong chip, which a person can unlink.
  Decision 5 keeps it that way.
- **Tracking a URL makes the gateway read it with the owner's credentials.** That
  is already true for any URL in assistant text. The limits stay: recognised or
  allowlisted hosts only, and requests are built from the parsed identity, never
  from the URL as written.
- **The agent tool** takes its session from the strict session key, refuses callers
  that are not a chat, cannot undo a person's unlink, cannot pin, and has no
  free-text field. Its internal route copies the caller gate `work_report` uses.
- **No child-to-parent write** (decision 4), so a subagent cannot put a link on a
  chat it does not own.
- **The session file.** The file-edit tool gate refuses writes to the session
  store (`_WRITE_PROTECTED_HOME_PATHS` in `security/paths_lists.py`); no operating
  system rule covers it, so an agent with a shell can edit the file, as it can
  today for `dismissed_source_links`. The list adds nothing to gain that way:
  every entry read back is parsed and checked again, hosts stay limited to the
  allowlists, and how an entry got on the list grants nothing (decision 5).
- **Who can cause a read.** Periodic and command-triggered reads keep the
  owner-connection rule in section 4. A turn in a chat with no owner connected,
  such as one started from a channel, starts no provider read.
- **Snapshots at rest.** Titles and branch names of private changes are written to
  the data home with the same file permissions as transcripts, which already hold
  them.
- **Other audiences.** A non-owner dashboard user sees status only for a repository
  known to be public. The same gate covers the new fields, the hover card and the
  aggregate count.
- **Credential scope.** A snapshot is keyed by the credential scope that read it.
  A reader in another scope never receives it. This keeps two existing rules: a
  channel-bound monitor never uses the dashboard owner's Azure or Bitbucket
  credentials, and a monitor extra is never read under a grant made for the watched
  change.
- **No new binary rule and no token in the gateway process.** Grouped GitHub and
  GitLab reads run in the same sandboxed child with the same filtered environment
  as today.
- **App tokens.** The new routes refuse them, as `/api/source/*` does.

## Alternatives considered

1. **Keep deriving and add tool output to the scan.** Smallest change, and it
   fixes the missed create. It makes the noise worse (`gh pr list` output would
   chip every listed change), still loses older changes on restart, and gives no
   way to add, pin or order.
2. **Keep mention chips beside the list.** Nothing would disappear, but the card
   would still show changes the chat does not work on, which is the main complaint.
3. **Ask the host which change has the chat's branch as its head.** Needs a
   chat-to-branch map that remote chats and forks do not have, and costs a
   credentialed read per chat per round. The code channel already pays for it and
   is a writer.
4. **Let a child chat write to its parent's list.** Rejected for decision 4. The
   conductor view is an [open question](#open-questions).
5. **Read GitHub and GitLab over HTTPS in the gateway with the CLI's token.**
   Lowest cost per read and conditional requests on every read. It puts the token
   in the gateway process and adds a second way to reach the host beside
   `runner._run_provider`. Grouping reads inside the CLI removes most of the
   process cost first. Revisit with Part C's numbers.
6. **Webhooks or a host event stream.** Needs an app installation or a reachable
   endpoint, against the local-first default.
7. **One state badge per card instead of chips.** Changes the chip look, which is
   out of scope.
8. **Track changes in the work ledger.** Ruled out by the withdrawal of
   [rfc-conductor-pr-land-tracking.md](rfc-conductor-pr-land-tracking.md).

## Related work

- [#42054](https://github.com/kirodotdev/KiroCrew/pull/42054) (open): slice A1.
- [#49995](https://github.com/kirodotdev/KiroCrew/pull/49995) and
  [#49773](https://github.com/kirodotdev/KiroCrew/pull/49773) (open): a title on
  hover for chips inside messages.
- [rfc-token-efficient-monitors.md](rfc-token-efficient-monitors.md)
  (`implemented`): the provider-neutral monitor contract whose readers and target
  grammar Parts B and E reuse.
- [rfc-git-branch-switcher.md](rfc-git-branch-switcher.md) (`draft`): owns the
  composer project chip's branch segment. No overlap.
- [rfc-crew-projects.md](rfc-crew-projects.md) (`draft`): proposes a different,
  unbuilt "source provider" interface. This RFC builds only on
  `dashboard/source_providers/`.

## Open questions

1. **Should a conductor chat show its workers' changes?** Options: no; a read-only
   "via workers" group in the conductor's Changes tab, worked out from its ledger
   at read time and never a sidebar chip; or store them on both lists. Proposed:
   the read-only group, in A8.
2. **Do default agents get `track_change` without an approval prompt?** The default
   agent's grant covers all of `kirocrew-core` today. Proposed: yes. The tool
   writes only the caller's own list, takes typed data and cannot undo a person's
   unlink.
3. **Azure DevOps Server and legacy `{org}.visualstudio.com` URLs:** add an
   allowlist like the other self-hosted hosts, or leave out of the first version?
   Proposed: decide after Phase 0's probe.
4. **May the Bitbucket and Azure DevOps marks be bundled** the way the GitHub and
   GitLab logos are?
5. **When do issues join the list?** Not in this RFC. The entry has no kind field,
   so nothing here blocks it.
