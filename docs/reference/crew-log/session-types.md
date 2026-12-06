# The session's log entry types

**Local page, not a mirror.** Part of the [crew log reference](README.md), which is
marked as a named exception in [the Reference index](../README.md).

Fifty-four types. Read [envelope.md](envelope.md) first for the fields every entry
carries; this page covers only each type's `data`.

Session entries are written with `src` `gateway` or `acp` and nothing else. They
never carry `thread`, and no session emitter sets `ref`. A type whose ordinary
emitter uses `acp` can still carry `gateway`: crash repair writes its closers that
way, reusing the last real entry's `time` rather than the clock, and the in-process
failed-turn closer writes `turn/completed` with `gateway` too. Each type's section
names its writers.

Every subsection below follows one template: summary, kind and `src`, when written,
pairing, fields, invariants, example, reader hint.

## Summary

The **Emitter** column says whether this build writes the type. Every row below is
`live`. A type this kind owns with no producing site is kept under
[Removed types](#removed-types) instead of being presented as live API.

| Type | One line | Emitter | `src` | Pairing |
|---|---|---|---|---|
| [`session/opened`](#sessionopened) | The crew log was created, or a claim re-attached to it. | live | `gateway` | — |
| [`session/class`](#sessionclass) | The session's class changed after its log was opened. | live | `gateway` | supersedes `session/opened.class` |
| [`session/closed`](#sessionclosed) | The gateway stopped serving this session. | live | `gateway` | — |
| [`session/carried`](#sessioncarried) | One slot fold's state, carried into this unit from its slot's earlier units. | live | `gateway` | replaces that fold's state |
| [`session/unrestored`](#sessionunrestored) | This session's tab was listed as open at startup and did not come back. | live | `gateway` | — |
| [`session/adopted`](#sessionadopted) | Another session took this one over. | live | `gateway` | supersedes `session/opened.parent` |
| [`session/released`](#sessionreleased) | This session's parent let it go. | live | `gateway` | retracts the parent edge |
| [`session/spawned`](#sessionspawned) | This session created another one. | live | `gateway` | the creator's side of `session/opened.parent` |
| [`turn/started`](#turnstarted) | A turn was authorized and is about to run. | live | `gateway` | opener of `turn/completed` |
| [`turn/refused`](#turnrefused) | A gate refused to run a dispatched turn. | live | `gateway` | terminal on its own |
| [`turn/completed`](#turncompleted) | A turn ended; its outcome and cost. | live | `acp`, `gateway` | closer, written last |
| [`write/dropped`](#writedropped) | Writer losses, accounted for once. | live | `gateway` | — |
| [`message/received`](#messagereceived) | The body of a message accepted into the session. | live | `gateway` | cites `message/chunk` |
| [`message/sent`](#messagesent) | A finished assistant message. | live | `acp` | cites `message/chunk` |
| [`message/chunk`](#messagechunk) | One slice of an oversize body. | live (overflow only) | inherited | cited by its body entry |
| [`message/queued`](#messagequeued) | A message arrived while a turn was running. | live | `gateway` | — |
| [`request/configured`](#requestconfigured) | The request configuration, when it changed. | live | `gateway` | — |
| [`context/composed`](#contextcomposed) | What was put in front of the model, block by block. | live | `gateway` | — |
| [`context/measured`](#contextmeasured) | What the agent engine measured of a turn: its last request by category, and time to first output. | live | `gateway` | — |
| [`step/started`](#stepstarted) | Opens one model call inside a turn. | live | `gateway` | opener of `step/completed` |
| [`step/completed`](#stepcompleted) | Closes one model call. | live | `gateway` | closer |
| [`tool/called`](#toolcalled) | A tool call, arguments digested. | live | `acp` | opener of `tool/completed` |
| [`tool/completed`](#toolcompleted) | A tool call's terminal frame. | live | `acp`, `gateway` | closer, by `call_id` |
| [`approval/requested`](#approvalrequested) | A tool call is waiting on a human. | live | `gateway` | opener of `approval/decided` |
| [`approval/decided`](#approvaldecided) | How an approval resolved. | live | `gateway` | closer, by `approval_id` |
| [`approval/bridged`](#approvalbridged) | An action on an approval, taken from a chat app through the notification bridge. | live | `gateway` | none; beside the approval, by `approval_id` |
| [`model/selected`](#modelselected) | A model swap, and why. | live | `gateway` | — |
| [`compaction/applied`](#compactionapplied) | A compaction, as context-usage percentages. | live | `gateway` | — |
| [`plan/updated`](#planupdated) | The session's task list, as just restated. | live | `acp` | — |
| [`background/completed`](#backgroundcompleted) | A model call made on the session's behalf. | live | `gateway` | — |
| [`subagent/spawned`](#subagentspawned) | A child this session dispatched. | live | `gateway` | opener |
| [`subagent/steered`](#subagentsteered) | A correction sent into a running child. | live | `gateway` | — |
| [`subagent/dismissed`](#subagentdismissed) | The user cleared a finished child's card from the panel. | live | `gateway` | — |
| [`subagent/completed`](#subagentcompleted) | A child finished its work. | live | `gateway` | closer, by `agent_id` |
| [`subagent/failed`](#subagentfailed) | A child did not finish its work. | live | `gateway` | closer, by `agent_id` |
| [`ledger/recorded`](#ledgerrecorded) | One session-ledger update: the fields it set and the event explaining them. | live | `gateway` | — |
| [`object/observed`](#objectobserved) | The state of an object outside the session, as a named producer observed it. | live | `gateway` | — |
| [`radar/recorded`](#radarrecorded) | One Issue Radar crew-ledger update: the work-item fields it set and the event explaining them. | live | `gateway` | — |
| [`work/recorded`](#workrecorded) | One work-board mutation: who acted, on which item, and the fields it set. | live | `gateway` | — |
| [`work/charged`](#workcharged) | One bound worker's charge, relayed by the gateway into the board's own log. | live | `gateway` | — |
| [`panel/published`](#panelpublished) | One publish of a crew's own webview: the data, and the template that renders it. | live | `gateway` | — |
| [`dashboard/instance_changed`](#dashboardinstance_changed) | One Bot dashboard-instance change: adopted, edited or rolled back. | live | `gateway` | — |
| [`dashboard/agentic_value`](#dashboardagentic_value) | One agent-written dynamic dashboard value. | live | `gateway` | — |
| [`dashboard/agentic_refused`](#dashboardagentic_refused) | A refused agentic dashboard write (the mistake book's input), or a correction. | live | `gateway` | — |
| [`dashboard/goal_recorded`](#dashboardgoal_recorded) | A Bot's goal record after a change: goals and milestones. | live | `gateway` | — |
| [`dashboard/waiting_changed`](#dashboardwaiting_changed) | What a Bot waits on the person for, after it changed. | live | `gateway` | — |
| [`dashboard/custom_value`](#dashboardcustom_value) | One record a script cron or an installed app appended for a Bot, stamped with who wrote it. | live | `gateway` | — |
| [`dashboard/custom_failed`](#dashboardcustom_failed) | A run of a script cron bound to this Bot ended in error, stamped by the gateway. | live | `gateway` | — |
| [`dashboard/stale_wake`](#dashboardstale_wake) | The gateway started a turn in this Bot's thread because fields on its page went out of date. | live | `gateway` | — |
| [`card/proposed`](#cardproposed) | The agent proposed a change card, at this point in the conversation. | live | `gateway` | opener of `card/finished` |
| [`card/finished`](#cardfinished) | A change card reached a finished status. | live | `gateway` | closer, by `card_id`; may repeat |
| [`guide/offered`](#guideoffered) | The agent offered a guide, at this point in the conversation. | live | `gateway` | opener of `guide/finished` |
| [`guide/started`](#guidestarted) | The person started an offered guide. | live | `gateway` | — |
| [`guide/finished`](#guidefinished) | A guide ended. | live | `gateway` | closer, by `guide_id` |

## Session and turn

### `session/opened`

The crew log was created, or this claim re-attached to a conversation already on
disk.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once per session, on create or on re-attach. A warm reuse of a
handle the process already holds is silent. Not turn-scoped, so it carries no
`turn`.

**Pairing** — None. It is not an opener: `session/closed` is a teardown marker for
the gateway's own serving, not a closer for this entry. On the resume path this
entry's write is the point the interrupted-turn repair runs.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `agent` | string | required | Agent name, defaulted to `kirocrew` when the caller names none. | |
| `slot` | string | required | Slot key. May be empty. | |
| `session_key` | string | when the opener states it | The session key this session's turns run under: a dashboard tab's effective session key (its linked key when it has one), or a channel conversation's own key. It differs from `slot` for a tab linked to another conversation's key (a workflow's `workflow-<run>` fallback tab linked to the originating chat), and a work-ledger caller in this session is keyed by it. The slot carry reads it back from the slot's new crew log and joins the crew logs headed with its ledger spelling; a new crew log that states none is not carried. Absent on entries written before the field existed. | |
| `model` | string | required | Model the backend confirmed is serving this session. Empty when that id is not known. | |
| `model_requested` | string | when this process observed the allocation and a tier resolved one | Model the gateway selected for the allocation that produced this session, before the provider decides whether to send it. | |
| `cwd` | string | required | Working directory. May be empty. | |
| `owner` | string | required | Owner, defaulted to `default`. | |
| `resumed` | bool | required | `true` when this claim re-attached to an existing crew log. | |
| `class` | object | when the gateway could read the slot's memory mode | What kind of session this log belongs to: `memory` (the slot's memory mode, required inside the object), `app` (the app that owns it, when one does), `channel` (`true` when its conversation is published to a messaging channel), `workspace` (the workspace it belongs to). | |
| `previous` | object | | `{sid}` — the crew log the SAME slot was writing before this one. Present only on a crew log that was just created while the slot already had one, and only when that crew log's own header names this slot. Absent on the slot's first crew log, on every re-attach, when the gateway could not name the predecessor, and when the named crew log's header does not name this slot or cannot be read. | |
| `previous_none` | bool | when the gateway determined the slot has NO earlier crew log | `true` only in that case: this crew log starts the slot's chain, and says so. The ABSENCE of every predecessor key cannot say it, because a crew log written before these keys existed also has none of them and ITS omission may equally be a predecessor the gateway of the day failed to name. A reader ranking a slot's crew logs may pass over a crew log that states this, and may not pass over one that merely omits everything. Absent when `previous` names one, when `previous_undecided` reports one it could not determine, and when a named predecessor was rejected for belonging to another slot. Also absent on a create whose opener DETERMINED nothing: one that hands over a captured id and no finding either way writes no key here, because an empty id from such an opener means only that it had nothing to give, and reading that as a conclusion would declare a slot with earlier crew logs to be its own first. Equally absent when the store read HANDED the question on instead of answering it -- units of the slot exist and could not be ranked -- because the next source coming back empty is not a finding about this slot either. | |
| `previous_undecided` | bool | when a predecessor exists and could not be determined | `true` only in that case, and it is `previous_none` that states the opposite, so neither meaning rests on a key being absent. The two demand opposite treatment from a reader ranking a slot's crew logs: a stated first crew log may be passed over, an undetermined one may not, because passing over it elects the crew log before it and freezes a citation the gateway declined to guess. Absent when `previous` names one, and on a crew log that states it has none. | |
| `parent` | object | when `session_create` made this session | The creating session, recorded on the child. | |
| `parent.slot` | string | required inside `parent` | The creating session's slot key. | |
| `parent.sid` | string | optional | The creator's ACP session id frozen at mint time; absent when no live handle was available or the retained id was unusable. | |
| `depth` | int | optional | How many creators stand above this session in the session tree, as the writer could establish it when the log was opened: `0` for a session nobody created (a person's own tab, a fork, a channel conversation), a child's creator's depth plus one. Absent means not established, never zero. A write-time reading: a later `session/adopted` or `session/released` does not change it. | |

**Invariants** — At most one per create and one per re-attach. The session's
*starting* model rides here rather than in a `model/selected` entry, which records
only a later swap. The two model fields are a pair and neither is derived from the
other: `model` is what the backend confirmed is serving, `model_requested` is what
the gateway selected for the allocation that produced the session. It is absent
when no tier resolved one AND when this gateway process did not observe that
allocation, as on a re-attach, so its absence is not by itself a claim that
nothing was selected. Selection is not transmission: a model this account cannot
run is withheld inside the provider, so this field names the choice rather than a
message the backend received. An empty `model` is
not a claim that nothing was configured, and a `model_requested` that differs from
`model` is not by itself a refusal — the backend serves the spelling it resolved.

`class` records facts and never a verdict, because the entry cannot be rewritten
and a verdict would freeze one build's reading of a rule into it. Its `memory`
member is required *inside* the object, so the object is never empty and the
object's own presence is what says the class was recorded at all — a reader can
therefore tell a session with nothing to declare (`{"memory":"persistent"}`) from a
log written before the field existed (no `class` at all). The facts are true when
the log is OPENED: a class a session acquires later, such as a channel link added
mid-conversation, is not in them, so a reader that can also see the live session
applies both and refuses on either. A reader deciding whether one session may read
another's log must treat an absent `class` as a refusal rather than as "nothing
applies"; that is what
[reading-from-an-agent.md](reading-from-an-agent.md) means by a closed target
staying decidable.

An entry written before `model_requested` existed carries no such field whatever
the gateway chose, so even the qualified reading of an absent field holds only for
entries that can carry it. A fold spanning such older entries reads an absent field
there as *unknown*.

`previous` never names this same session: a re-attach is the same crew log, and a
self-edge would make a chain walker revisit the crew log it started from.

`parent` is different from `previous`: it records who dispatched this session, not
which crew log the same slot used before. It is absent for a person's own tab, a
fork, and a `spawn_run` subagent. The edge is written on the child because the child
learns its ACP session id only when it first runs.

The chain walker is `crew_log/session_tree.fold_slot_chain`
(`crew-log-projection.md` subsection 6.1). It walks this edge newest crew log
first, bounded, refusing to visit an id twice, and stepping only onto a crew log
whose own header slot matches the slot it started on -- so it enforces the
same-slot rule below rather than trusting it. It reports WHY it stopped, and only
`first` means it reached the slot's first crew log. Its consumer is
`crew_log/read.slot_chain`, which `dashboard/card_lifecycle._read_card_tools` calls.

`previous` always names a crew log of the SAME slot, and that is verified rather
than assumed. The id comes from three sources in order, latched by whichever
allocation observes it first. The store this slot last handed to a
`session/opened`, recorded on the slot as that edge is spent, is first: the create
is queued to a writer thread, so it is the only source that can name a crew log
whose unit is not on disk yet. The slot's own newest unit in the store — the unit
whose header names this slot and that no other unit of the slot cites as
`previous` — is next, and it is the durable one, read off the event loop because
it is blocking; it answers "undecided" when the units cannot be read or do not say,
and then no edge is written. The slot-to-session mapping, read without pruning, is
last, for a slot the store says has no unit at all, and it cannot be
higher: an allocation whose replay is still pending holds the prior resumable
id in the mapping on purpose, so that a restart can still resume it, and the
mapping is then a generation behind — two successive crew logs would cite one
predecessor and the crew log between them would be cited by nobody, which a chain
walker steps over without any sign that a crew log is missing. The mapping can also
name a crew log
the slot never wrote, since an entry can be stale or recycled by the time a
successor cold-starts, so the emitter reads the named crew log's own header —
written once at create, never rewritten — and records the edge only when that
header names this slot. A candidate that cannot be verified gets no edge, so a
reader following one never lands in a crew log the slot never wrote.

```json
{"type":"session/opened","seq":1,"time":1789000000000,"src":"gateway","data":{"agent":"kirocrew","slot":"dashboard:3","model":"","cwd":"/home/u/proj","owner":"default","resumed":false}}
```

```json
{"type":"session/opened","seq":1,"time":1789000000000,"src":"gateway","data":{"agent":"worker","slot":"dashboard:7","model":"","model_requested":"claude-opus-5","cwd":"/home/u/proj","owner":"default","resumed":false}}
```

```json
{"type":"session/opened","seq":1,"time":1789000000000,"src":"gateway","data":{"agent":"worker","slot":"chat-9-1789000000","model":"","cwd":"/home/u/proj","owner":"default","resumed":false,"parent":{"slot":"chat-4-1788900000","sid":"acp-sess-conductor"},"class":{"memory":"persistent"}}}
```

**Reader hint** — `resumed: true` means entries below this line belong to earlier
runs of the same conversation, so a reader building "this run" starts here rather
than at `seq` 1. Read `model` for what serves the session and `model_requested` for
what was chosen. Whether a request was APPLIED is not recorded here: a reader
that needs it reads the provider's own outcome rather than comparing the two
strings. When `model` is empty the served id, once known, appears on the first
`turn/completed` that reports one.

`resumed` and `previous` answer two different continuities, and a reader needs
both. `resumed` covers one crew log served again; `previous` covers one SLOT whose
ACP session was torn down, so its work continues in a crew log with a different
id. A reader that wants the slot rather than the session folds the newest crew
log, reads `previous` off the `status` projection, folds that crew log, and
repeats. A `null` answer is "no edge to follow", never "there was no earlier crew
log": retention deletes whole segments off the front, and the edge rides on the
creating entry.

### `session/class`

The session's class changed after its log was opened.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — At the start of a turn, when the class observed there differs from
the last one this log stated. The ordinary session never produces one.

**Pairing** — Supersedes the `class` object on `session/opened`, and any earlier
`session/class`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `memory` | string | required | The slot's memory mode, verbatim. | |
| `app` | string | | The app that owns the session, when one does. | |
| `channel` | boolean | | True when the conversation is published to a messaging channel. | |
| `workspace` | string | | The workspace the session belongs to. | |

**Invariants** — Same four members as `session/opened.class`, from one shared
declaration, so the two cannot describe different shapes. A reader takes the most
restrictive value each of the first three ever held: a log published to a channel for one turn
holds that turn's content for good, so the fold does not let a later entry withdraw
a restriction an earlier one recorded.

`workspace` folds differently because it is an identity rather than a restriction:
there is no more-restrictive workspace to keep, so a reader keeps the FIRST one
stated and treats a later different one as the log spanning two workspaces, which
no single workspace's session may read. A dispatch grant is compared against it
because a recorded lineage outlives a workspace switch.

Observed at the START of a turn, which is what makes sampling at turn boundaries
exact rather than approximate. A channel link exists before the inbound message it
routes, so the turn that carries a third party's words into the log is a turn whose
opening observation already saw the link that carried them. A class acquired
part-way through a turn is recorded on the next one, and the only content inside
that window is the session's own.

Absence means the class never moved — but only on a log whose `session/opened`
carries a `class`. The two landed together, so a class on the opener is what dates a
log to a build that also records transitions; an opener without one says nothing
about either, and a reader deciding whether another session may read the log refuses
on it.

```json
{"type":"session/class","seq":94,"time":1789000070000,"src":"gateway","data":{"memory":"persistent","channel":true}}
```

### `session/closed`

The gateway stopped serving this session, for a stated reason.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — At teardown. Carries no `turn`.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `reason` | string | required | The gateway's own end reason, verbatim. The format names these four without clamping them, so a reader handles an unlisted one. | `reset`, `destroyed`, `destroyed_sid_retained`, `superseded` |
| `successor` | string | with `superseded` | The session id of the slot's unit whose `session/carried` entries took over this unit's slot state. | |

**Invariants** — **Not the end of the file.** Entries from turns already in flight
may land after it. `superseded` is written only once a later unit of the same slot
carries this unit's slot state and no session-map key maps its id; with `destroyed`
it is one of the two reasons the retention sweep collects a unit on age. It is never
written on a unit of a slot that holds a session-tree or creation record, nor on one
that holds a `radar/recorded` entry or an app's own `app:<name>/<action>` entry, and the
sweep keeps a `superseded` unit that holds any of them.

```json
{"type":"session/closed","seq":210,"time":1789000090000,"src":"gateway","data":{"reason":"reset"}}
```

**Reader hint** — Do not stop folding here, and do not treat a later entry as
corruption. Read to the end of the last segment.

### `session/carried`

One slot fold's state, carried into this unit from the units its slot ran under before it.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — In a slot's NEWEST unit, once per slot fold, once for the `status`
session fold the slot's gone rows read, and once for the `worktree` fold of the board
tree the slot roots, whose state is not its empty start (never for the owner-served
`radar` fold), after the gateway created
this unit for a slot that already had units and the unit before it settled. All of
one carry's entries land in one write. Carries no `turn`.

**Pairing** — Replaces the named fold's state for the named slot.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `fold` | string | required | The fold whose state this is: a slot-keyed fold, the `status` session fold a slot's gone rows decide on, or a tree fold read from this unit's slot as its root. | |
| `slot` | string | required | The slot the state belongs to, this unit's own header slot. | |
| `version` | integer | required | The fold's state version when the state was written. | |
| `state` | string | required | The fold's state as JSON text, so its key order survives. | |

**Invariants** — A fold that meets this entry for its own fold and the slot it is
folding (a tree fold folds its root) takes `state` as its state from here on, so the units before this one no longer
change that fold's answer. That is what lets the gateway close those units
`superseded` and retention collect them.

```json
{"type":"session/carried","seq":3,"time":1789000100000,"src":"gateway","data":{"fold":"ledger","slot":"chat-7","version":4,"state":"{\"goal\":\"ship it\"}"}}
```

**Reader hint** — A reader folding one session ignores it. A reader joining a slot's
units folds this unit after the earlier ones and replaces the fold's state here; it
applies the entry only when `slot` is the slot it is folding.

### `session/unrestored`

This session's tab was listed as open at startup and did not come back.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once per dropped tab, after a dashboard restart's tab restore
finishes (`dashboard/chat_persistence_parts/restore_drivers.py`), on the DROPPED session's own
log. Carries no `turn`.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `listed` | integer | required | Keys the open-tab snapshot listed this boot. | |
| `restored` | integer | required | How many of them became tabs. | |
| `kept` | integer | required | How many listed keys this restore dropped, this one included. A dropped key stays in the reopen seed; it is only not shown. | |

**Invariants** — **Not a close.** The session is intact; only the registry of open
tabs lost it. All three counts are written together, because one tab only means
something against the set.

```json
{"type":"session/unrestored","seq":12,"time":1789000095000,"src":"gateway","data":{"listed":16,"restored":15,"kept":1}}
```

**Reader hint** — Read it as "this tab was not shown", never as "this session ended".
`kept` against `listed` tells a lost working set from one unreadable transcript.

### `session/adopted`

Another session took this one over, so it now hangs under that session in the
session tree.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When a takeover lands, on the session that was taken over.
Carries no `turn`. The append is the operation: the caller waits for it to land
before it reports the takeover.

**Pairing** — None. It supersedes the creating edge in `session/opened.parent`
without rewriting it, and a later `session/released` takes it away.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `parent` | object | required | The session that took this one over, resolved by the gateway from the calling connection rather than named by the caller. | |
| `parent.slot` | string | required inside `parent` | The adopter's slot key. The tree's own key. | |
| `parent.sid` | string | optional | The adopter's ACP session id at the moment of the call; absent when the gateway had no live handle for it. | |
| `previous_parent` | object | optional | The parent this adoption replaced, `{slot, sid}` in the same shape. Absent when the session was a root. | |

**Invariants** — Recorded on the session that moved, which is where
`session/opened.parent` already puts a creating edge. A takeover of a session with
children writes one entry, because descendants hang on this session's slot rather
than on a path. `session/opened` still states who OPENED the session; this entry
states who holds it now.

```json
{"type":"session/adopted","seq":211,"time":1789000091000,"src":"gateway","data":{"parent":{"slot":"dashboard:7","sid":"s-9c2e"},"previous_parent":{"slot":"dashboard:3"}}}
```

**Reader hint** — Take the parent from the newest of `session/opened.parent`,
`session/adopted` and `session/released`; do not merge them. No fold reads
`previous_parent`; it is there for a person reading who held the session and when.

### `session/released`

This session's parent let it go, so it stands on its own again.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When a release lands, on the session that was let go. Carries
no `turn`. Like `session/adopted`, the caller waits for the append to land.

**Pairing** — None. The counterpart of `session/adopted`, and the only entry that
takes a parent edge away.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `previous_parent` | object | optional | The parent that let this session go, `{slot, sid}`. Absent when the gateway could not name it. | |

**Invariants** — The meaning is that there is no parent NOW, which does not depend
on naming the one there was. A `session/opened` carrying no `parent` is not a
retraction: it means that entry did not repeat a creator.

```json
{"type":"session/released","seq":212,"time":1789000092000,"src":"gateway","data":{"previous_parent":{"slot":"dashboard:7","sid":"s-9c2e"}}}
```

**Reader hint** — After this entry the session is a root in the tree until a later
`session/adopted` says otherwise.

### `session/spawned`

This session created another one with `session_create` or `session_fork`.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When the create commits, on the CREATOR's log. Carries no
`turn`. Not written when the creator has no ACP session yet, because it then has
no log.

**Pairing** — None. It is the creating edge as the creator records it. The child's
own `session/opened.parent` states the same edge from the other side, once the
child's first turn opens its log.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `child` | object | required | The session this one created. | |
| `child.slot` | string | required inside `child` | The new session's slot key, minted by the gateway in the same call. The tree's own key. | |

**Invariants** — The creator is not named in the entry: it is the session whose log
holds it. Written because the child has no log until its first turn, so before this
entry a gateway restart in between lost the edge.

```json
{"type":"session/spawned","seq":213,"time":1789000093000,"src":"gateway","data":{"child":{"slot":"chat-12-1789000093"}}}
```

**Reader hint** — Use it as the child's creating edge only when none of the child's
own `session/opened` entries names a `parent`. A `session/adopted` or
`session/released` on the child's log still wins over it.

### `turn/started`

A turn was authorized and is about to run.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once the turn is authorized, after the permit, shutdown and
stop-before-dispatch gates. A `turn/started` therefore always means the turn ran.

**Pairing** — Opener. Closed by [`turn/completed`](#turncompleted). An open
`turn/started` at the tail is what repair closes.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Message-boundary ordinal identifying the turn. | |
| `actor` | string | required | Who caused the turn. An unrecognized value is folded to `other`. | `user`, `app`, `crew`, `cron`, `autonudge`, `subagent`, `agent`, `resource`, `gateway`, `other` |
| `depth` | int | required | Prompt depth. | |
| `message_seq` | int | optional | `seq` of the causing message entry. Omitted when 0 or unknown. | |
| `attempt` | int | optional | Which try at this ordinal. Omitted at 1; present and greater than 1 on a rerun of the same ordinal. | |

**Invariants** — A turn ordinal may appear more than once when a turn is rerun;
`attempt` is what separates the tries.

```json
{"type":"turn/started","seq":12,"time":1789000000200,"src":"gateway","data":{"turn":3,"actor":"user","depth":0}}
```

**Reader hint** — Key a turn on `(turn, attempt)` rather than `turn` alone, taking
a missing `attempt` as 1.

### `turn/refused`

A turn was dispatched but a gate refused to run it.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — At the refusing gate, instead of a `turn/started`.

**Pairing** — Terminal for that ordinal on its own. It is deliberately not an open
opener, so a refusal is never mistaken for a turn that died mid-flight and never
attracts a repair closer.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `actor` | string | required | Who caused the turn. Same folding as `turn/started`. | `user`, `app`, `crew`, `cron`, `autonudge`, `subagent`, `agent`, `resource`, `gateway`, `other` |
| `reason` | string | required | Which gate refused. The writer records the caller's value without constraining it. | `not_authorized`, `gateway_closing`, `stopped_before_dispatch`, `replay_superseded_before_dispatch`, `blocked`, `too_large` |
| `depth` | int | required | Prompt depth. | |

**Invariants** — No `turn/completed` follows it for that ordinal.

```json
{"type":"turn/refused","seq":13,"time":1789000000210,"src":"gateway","data":{"turn":4,"actor":"user","reason":"stopped_before_dispatch","depth":0}}
```

**Reader hint** — Count refusals separately from turns. Folding them together
makes a session look busier than it was.

### `turn/completed`

A turn ended; records its outcome and its cost.

**Kind and `src`** — `session`; `src` is `acp` on the measured close, `gateway` on
the failed close and on a repair closer.

**When written** — From the turn's `finally`, after all output has flushed —
not from the terminal stream event. Three writers reach it: the measured close, the
in-process failed close, and crash repair.

**Pairing** — **Closer, and written last.** Its position marks the turn boundary,
so anything after it belongs to an already-closed turn. Closes
[`turn/started`](#turnstarted). Repair writes it with `stop_reason` `interrupted`
for a turn that was still open.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `depth` | int | on a measured or failed close | Prompt depth. Absent on a crash-repair closer. | |
| `stop_reason` | string | required | How the turn ended. `failed` is the in-process failed close; `interrupted` is written **only by crash repair**; otherwise the provider's terminal reason. | `end_turn`, …, `failed`, `interrupted` (repair only) |
| `duration_ms` | int | on a measured or failed close | Measured turn duration. Absent on a crash-repair closer, which has none to report. | |
| `model` | string | on a measured or failed close | Model the turn served on. Absent on a crash-repair closer. | |
| `provider` | string | on a measured or failed close | Provider. Absent on a crash-repair closer. | |
| `credits` | float | optional | Present only when the provider billed credits (positive and finite). Absent on a synthesized close, and on a measured one the provider did not bill in credits. | |
| `tokens` | object | optional | `{input, output, cache_read, cache_write}`, all ints, all four present. Written only when the provider reported a count above zero on some dimension; absent on a synthesized close, and on a measured one that reported no count. | |
| `error` | string | optional | Exception class name — never its message — on the failed close. | |
| `context` | object | optional | `{used, window}`, both ints and both present: the provider's own reading of how full the context window was, and the window size it was taken against. Absent when the provider reports no occupancy. | |

**Invariants** — `credits` and `tokens` are each present only when measured, and
independently: a provider can bill a turn in credits without reporting a token
count, so `credits` beside no `tokens` is a real bill whose token cost nobody
measured, not a free turn. Neither is ever written as zero -- a block of four zero
tokens or a `0.0` charge is an absence, and the `usage` fold reads an all-zero block
already on disk the same way. An in-process close carrying neither is either
synthesized or measured on a provider that bills in neither; `stop_reason` tells the
two apart, since a synthesized close is `failed`. A crash-repair closer is narrower
than either: it carries `turn` and `stop_reason` and nothing else, so a fold must
read every other field with a default rather than by subscript. Cost is measured
per turn and appears only here, never on `message/sent`.

```json
{"type":"turn/completed","seq":40,"time":1789000001500,"src":"acp","data":{"turn":3,"depth":0,"stop_reason":"end_turn","duration_ms":1300,"credits":0.0021,"model":"claude","provider":"anthropic","tokens":{"input":812,"output":143,"cache_read":0,"cache_write":0}}}
```

**Reader hint** — Sum cost over these entries alone. Absent `credits` or absent
`tokens` means unmeasured, not free, so a total should carry the count of closes
that reported it beside it (`usage` serves `turns.credits_reported` and
`turns.tokens_reported`). Older logs carry `tokens` as four zeros on a closer whose
provider reported nothing; read that block as absent, as the fold does.

### `write/dropped`

One durable account of writer losses, before later entries resume.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — At the head of the session's next batch after a loss. Further
loss merges into the same pending marker rather than adding entries.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `dropped_count` | int | required | How many appends were lost. | |
| `dropped_bytes` | int | required | Size hint for the lost jobs. | |

**Invariants** — It records a hole without making one: a lost job never took a
`seq`, so `seq` stays contiguous across the loss. It carries **no reason code**,
because the writer cannot separate a malformed entry from an ownership refusal at
the point it gives up.

```json
{"type":"write/dropped","seq":55,"time":1789000002000,"src":"gateway","data":{"dropped_count":3,"dropped_bytes":2048}}
```

**Reader hint** — This is the one entry that says the record is incomplete. A
reader reporting on a session should surface it rather than fold it away, and
should not try to infer *which* facts are missing.

## Message, request and step

### `message/received`

The body of a message the gateway accepted into this session.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Before the dispatch gates, so a refused turn still shows what
was said. A turn a gate refuses — including a blocked or oversized `@prompt`
expansion — writes this entry and then a [`turn/refused`](#turnrefused), the same
pair every dispatch gate records.

**Pairing** — None, but on an oversize body it cites its
[`message/chunk`](#messagechunk) entries and is written in the same batch as them.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `role` | string | required | Message role. | |
| `source` | string | required | Surface the message arrived on. May be empty. | |
| `text` | string | conditional | The redacted body, when it fits one line. Replaced by `chunks` when it does not. | |
| `attachments` | [string] | optional | Attachment ids. Present only when there is at least one. These are ids, not `ref`s. | |
| `attachments_omitted` | int | optional | How many ids were dropped because the list would not fit. | |
| `chunks` | [int] | optional | Chunk `seq`s, present instead of `text` on an overflow body. | |
| `chars` | int | optional | Character count of the full body, present with `chunks`. | |

**Invariants** — Exactly one of `text` or `chunks` is present. The body is redacted
at the emitter — exfiltration URLs first, then credentials — before it is measured
or split.

```json
{"type":"message/received","seq":11,"time":1789000000180,"src":"gateway","data":{"turn":3,"role":"user","text":"fix the build","source":"dashboard"}}
```

**Reader hint** — Handle both body forms. Reconstruct an overflow body by reading
the `chunks` seqs in order and concatenating their `delta` values.

### `message/sent`

A finished assistant message — one model call's worth of text.

**Kind and `src`** — `session`; `src` is `acp`.

**When written** — When a reply is complete. An empty body writes nothing.

**Pairing** — None, but cites its [`message/chunk`](#messagechunk) entries on an
oversize body.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `step` | int | optional | Model call ordinal. Omitted when 0 or unknown. | |
| `text` | string | conditional | The redacted body, when it fits one line. | |
| `interrupted` | bool | optional | Written only as `true`, when a steer cut this reply. | `true` |
| `chunks` | [int] | optional | Chunk `seq`s, present instead of `text` on overflow. | |
| `chars` | int | optional | Character count of the full body, present with `chunks`. | |

**Invariants** — Exactly one of `text` or `chunks`. `interrupted` is never written
`false`, so absence means "not interrupted". This entry carries no usage: cost
rides on [`turn/completed`](#turncompleted).

```json
{"type":"message/sent","seq":39,"time":1789000001400,"src":"acp","data":{"turn":3,"step":2,"text":"Done."}}
```

**Reader hint** — Several of these per turn is normal — one per model call. Do not
treat the first as the turn's answer.

### `message/chunk`

One slice of an oversize body.

**Kind and `src`** — `session`; `src` is inherited from the body entry that cites
it — `acp` under a `message/sent`, `gateway` under a `message/received`.

**When written** — Only by the overflow split, never on its own.

**Pairing** — Cited by the body entry that names its `seq` in `chunks`. All the
chunks and the citing entry are written in one batch, so a reader either sees the
whole group or none of it.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `step` | int | optional | Model call ordinal, on assistant bodies. | |
| `delta` | string | required | One redacted slice of the body. | |

**Invariants** — Always `ignorable: true`. A **trailing** chunk run whose citing
entry never landed is truncated by repair, so a chunk that survives always has a
citing entry.

```json
{"type":"message/chunk","seq":41,"time":1789000001410,"src":"acp","ignorable":true,"data":{"turn":3,"step":2,"delta":"the first slice of the body"}}
```

**Reader hint** — Never read these directly. Start from a body entry's `chunks`
list; a reader that does not understand the type may skip them, which is what
`ignorable` promises.

### `message/queued`

A message arrived while a turn was already running.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — On arrival, when a turn is in flight.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `source` | string | required | Surface it arrived on. | |
| `bytes` | int | required | Size of the queued message. | |
| `queued_seq` | string | required | The queue entry's own id. A string, not a crew log `seq`. | |

**Invariants** — Carries **no `turn`**: it belongs to no turn yet. The body is not
recorded here; it lands in [`message/received`](#messagereceived) when the queue
drains.

```json
{"type":"message/queued","seq":30,"time":1789000000900,"src":"gateway","data":{"source":"slack","bytes":214,"queued_seq":"q-8"}}
```

**Reader hint** — `queued_seq` names a queue slot and must not be resolved as a
crew log `seq` or fed to a `ref`.

### `request/configured`

The request configuration, recorded when it changed.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Change-only per session. An unchanged configuration is silent,
and the fingerprint is remembered only after the line lands.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `model` | string | required | Model. | |
| `provider` | string | required | Provider. | |
| `context_window` | int | required | Context window size. | |
| `system` | string | optional | sha256 digest of the system prompt, when one is supplied. | |
| `system_bytes` | int | optional | Byte length of the system prompt, present with `system`. | |

**Invariants** — The system prompt is digested, never recorded. No resolved tool
list is written: with tool search on, the gateway does not receive one.

```json
{"type":"request/configured","seq":10,"time":1789000000150,"src":"gateway","data":{"turn":3,"model":"claude","provider":"anthropic","context_window":200000}}
```

**Reader hint** — The absence of this entry on a turn means the configuration
matches the last one recorded, not that it is unknown. Carry the value forward.

### `context/composed`

What the gateway put in front of the model, block by block.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Per model call that composes a prompt. Nothing is written when
there are no blocks to tally.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `sources` | [object] | required | Per-block `{kind, chars, tokens}`, ordered by descending `chars`. | |
| `chars` | int | required | Total characters. | |
| `tokens` | int | required | Estimated tokens. | |
| `tokens_estimated` | bool | required | Always `true`. | `true` |
| `step` | int | optional | Model call ordinal. Omitted when 0. A turn-opening composition is written before the first `step/started`, so it is step-less; join it to the turn's FIRST model call. | |
| `phase` | string | optional | Which population this composition belongs to: the one-off session-start injection or a per-turn one. Absent when the composer does not state it. | `session_start`, `per_turn` |
| `omitted` | object | optional | What the composer's budgets cut, keyed by block: `lesson_rules`, `lesson_findings`, `preference_facts`, `preferences_file`, `background`, `member_briefing`, `folder_steering`, `member_guides`. Each entry carries a `reason` (`budget`, `cap` or `relevance`) and whichever of `omitted`, `total`, `budget_chars`, `omitted_chars` and `sections` that block's decision has. Counts and budgets only, never omitted content. Absent when nothing was cut. | |

**Invariants** — `tokens` is an estimate derived from `chars`, which is why
`tokens_estimated` is written on every entry rather than only when it is true.
A block with an empty label is renamed to `other`; every other label, including
`unclassified`, keeps its own name, so `sources` does not enumerate every injected
block individually. A step-less `context/composed`
belongs to its turn's first model call: the context is composed once, in front of
the call that opens as step 1, and the entry is written before that opener, so it
cannot carry the ordinal without dropping below the `message/received` it is derived
from.

```json
{"type":"context/composed","seq":9,"time":1789000000140,"src":"gateway","data":{"turn":3,"sources":[{"kind":"system","chars":4000,"tokens":1000},{"kind":"other","chars":1200,"tokens":300}],"chars":5200,"tokens":1300,"tokens_estimated":true}}
```

**Reader hint** — Do not report these token numbers as billed usage. The billed
figures are on [`turn/completed`](#turncompleted). An entry with no `step` is the
turn's opening composition; attribute it to the turn's first model call.

### `context/measured`

What the agent engine measured of a turn: its last model request by category, in
characters, and how long the turn waited for its first output.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — By the turn's closer, after `turn/started` and before the turn's
`turn/completed`, when the engine reported a breakdown or a time to first token for
the prompt. Only the KAS backend asks for either, and nothing is written for a turn
it did not measure, so a reader treats an absent entry as "not measured".

**Pairing** — None. The `usage` fold attaches it to the same turn's `context/composed`
row.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `turn_id` | string | optional | The engine's turn id. The same id twice is the same measurement. | |
| `breakdown` | object | optional | `schema`, `categories` (category name to characters, every category the engine sent), `model_calls`, `total_chars`, `compacted` and `history` (`user`, `assistant`, `thinking`, `compaction_summary`); when the engine sent them, also `percent` (category name to its share of the total, in tenths of a percent), `counts` (entries in the agents, skills and powers lists, by category name), `parts` (`category.part` to characters, splitting a category), `window` (`size_tokens`, the model's input window, and `usage_milli`, the backend's usage of it in thousandths of a percent) and `media` (`images`, `image_bytes`, `documents`, `document_bytes`, counted outside `total_chars`). It describes the turn's LAST model request, not the turn as a whole. `history.user` covers the user text of every turn still in the engine's context. | |
| `ttft` | object | optional | `total_ms` (turn start to first displayed output), and when the engine captured model timing `setup_ms` and `model_ms`. | |

**Invariants** — Every figure in `breakdown` describes the turn's last model request, and every figure outside `percent`, `counts`, `window` and `media` is in characters. `history.user` covers the user text of every turn still in the engine's context, which is why the `usage` fold keeps Kiro Crew's share as a running sum rather than reading this turn's composition alone.

```json
{"type":"context/measured","seq":14,"time":1789000004100,"src":"gateway","data":{"turn":3,"turn_id":"e-01","breakdown":{"schema":1,"categories":{"history":4000,"toolSpecs":2865},"model_calls":1,"total_chars":6865,"history":{"user":3990,"assistant":5,"thinking":5,"compaction_summary":0}},"ttft":{"total_ms":2870,"setup_ms":59,"model_ms":1534}}}
```

**Reader hint** — An absent entry means the engine measured nothing for the turn, never a measurement of zero.

### `step/started`

Opens one model call inside a turn.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Right after `turn/started` once the turn is authorized, and
again at each transition from a tool group back to text.

**Pairing** — Opener. Closed by [`step/completed`](#stepcompleted).

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `step` | int | required | Model call ordinal, from 1. | |

**Invariants** — Steps are numbered within a turn, so `(turn, step)` identifies a
model call. The boundary is DERIVED from a tool group followed by fresh text, the
only per-call transition the stream exposes, so a step MAY cover consecutive
tool-only model calls: a turn that calls tools, is called again with their results
and calls more tools, speaking only at the end, shows one such transition and folds
those calls into one step.

```json
{"type":"step/started","seq":14,"time":1789000000220,"src":"gateway","data":{"turn":3,"step":1}}
```

**Reader hint** — Step count per turn is a LOWER BOUND on the turn's model calls,
not an exact count: consecutive tool-only calls may share one step. Use `call_index`
on the tool entries to order every tool call regardless of how the steps fell.

### `step/completed`

Closes one model call and records how long it took.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — At the next transition, and beside the turn's completion event.
Nothing is written when the step ordinal is 0.

**Pairing** — Closer for [`step/started`](#stepstarted). Repair writes no step
closer, so a step may be left open by a crash.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `step` | int | required | Model call ordinal. | |
| `ms` | int | required | Duration, never negative. | |

**Invariants** — `ms` measures the model call, not the turn.

```json
{"type":"step/completed","seq":38,"time":1789000001390,"src":"gateway","data":{"turn":3,"step":1,"ms":900}}
```

**Reader hint** — An open `step/started` with a `turn/completed` after it means the
turn ended mid-step. That is expected, not damage.

## Tool and approval

### `tool/called`

A tool call, identified by id. Arguments are digested, never recorded.

**Kind and `src`** — `session`; `src` is `acp`.

**When written** — On the call frame.

**Pairing** — Opener. Closed by [`tool/completed`](#toolcompleted) matched on
`call_id`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `call_id` | string | required | Tool call id. Empty when the frame carried none. | |
| `name` | string | required | Trusted tool name. Empty when the backend supplied none. | |
| `server` | string | required | MCP server name. Empty when there is none. | |
| `kind` | string | required | Tool kind. | |
| `call_index` | int | optional | Position among the turn's tool calls. Omitted when 0. | |
| `step` | int | optional | Model call that issued it. Omitted when 0. | |
| `args_hash` | string | optional | sha256 of the serialized arguments, when there are any. | |
| `args_bytes` | int | optional | Byte length of the serialized arguments, present with `args_hash`. | |

**Invariants** — Argument *content* never reaches the crew log. `args_hash` lets two
calls be compared for equality without recording what was passed.

```json
{"type":"tool/called","seq":16,"time":1789000000300,"src":"acp","data":{"turn":3,"call_id":"c-01","name":"read","server":"","kind":"fs","call_index":1,"step":1,"args_hash":"9f2b7c41","args_bytes":42}}
```

**Reader hint** — `call_id` may be empty, so it is not a safe dictionary key on its
own. Fall back to `(turn, call_index)`.

### `tool/completed`

A tool call's terminal frame. Results are digested, never recorded.

**Kind and `src`** — `session`; `src` is `acp` on both the ordinary close and the
turn-end sweep, and `gateway` only on a repair closer.

**When written** — Three writers: the ordinary terminal frame; the sweep that
closes still-open calls at a tool-group boundary or at turn end; crash repair.

**Pairing** — Closer for [`tool/called`](#toolcalled), matched on `call_id`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `call_id` | string | required | The same id as the call. | |
| `name` | string | required | Filled from the remembered call frame. | |
| `server` | string | required | Filled from the remembered call frame. | |
| `status` | string | required | Outcome, as an **open set**: the terminal frame passes the backend's own word through unmapped, so a value outside the list below is possible and must not be treated as invalid. `refused` is decided by this process and wins over the frame's word. The sweep writes `completed` at a tool-group boundary and `unknown` at turn end; repair writes `unknown` for a call it cannot match. | `completed`, `failed`, `cancelled`, `canceled`, `refused`, `unknown` |
| `call_index` | int | optional | Present when known. | |
| `step` | int | optional | Present when known. | |
| `elapsed_ms` | int | optional | Present when the call frame was still in memory. | |
| `is_error` | bool | optional | Tri-state: omitted when the caller made no assertion either way. | |
| `result_hash` | string | optional | sha256 of the redacted result, when there is one. | |
| `result_bytes` | int | optional | Byte length. `0` on an output-less close, absent when there was nothing to digest. | |

**Invariants** — `status: "unknown"` means the writer could not observe the
outcome, not that the tool failed. Both `cancelled` and `canceled` occur, because the
word is the backend's and is not normalized on the way in. A sweep close carries
`result_bytes: 0` and no `result_hash`. Exactly one `tool/completed` is written per
`call_id`: the first terminal frame settles the call, and a later terminal frame for
the same id — the two update parsers can each emit one — writes nothing. A terminal
frame for a call whose `tool/called` was never recorded still gets its closer, so an
unmatched completion is a real close rather than a dropped one.

```json
{"type":"tool/completed","seq":18,"time":1789000000400,"src":"acp","data":{"turn":3,"call_id":"c-01","name":"read","server":"","status":"completed","call_index":1,"step":1,"elapsed_ms":90,"result_hash":"1a3c9e02","result_bytes":512}}
```

**Reader hint** — Do not count `unknown` as a failure. Distinguish it from
`is_error: true`, which is a real reported error.

### `approval/requested`

A tool call is waiting on a human.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — One statement before the `try` whose `finally` records the
decision, so a request can never be lost while its decision is written.

**Pairing** — Opener. Closed by [`approval/decided`](#approvaldecided) matched on
`approval_id`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `approval_id` | string | required | Approval request id. | |
| `tool` | string | optional | Tool name. Absent when the frame named none. | |
| `reason` | string | optional | The redacted, clipped title shown to the human. Absent when there is none. | |

**Invariants** — `reason` is what a person saw, not the tool's arguments. A
subagent's approval is filed on the PARENT session's unit, under the turn that
dispatched the child. A spawn approval's id is `spawn:<agent_id>` and its `tool` is
the spawn tool; a child's own tool prompt is recorded as `<agent_id>:<request_id>`,
so two children's prompts never share an id.

```json
{"type":"approval/requested","seq":24,"time":1789000000600,"src":"gateway","data":{"turn":3,"approval_id":"a-1","tool":"shell","reason":"remove the build directory"}}
```

**Reader hint** — An unmatched request means the process died while a human was
still deciding.

### `approval/decided`

How an approval resolved.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — From the `finally` that every exit path converges on: a human
answer, a timeout, a no-budget decline, a delivery failure, a cancelled wait.

**Pairing** — Closer for [`approval/requested`](#approvalrequested). Repair closes
an unmatched request with `decision` `unknown`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `approval_id` | string | required | The same id as the request. | |
| `decision` | string | required | The decision, as the resolving surface worded it. `unknown` is written **only by crash repair**. | `approved`, `rejected`, `rejected_once`, `unknown` (repair only) |
| `by` | string | optional | Written only for a host-made decision. Omitted for a person's own answer. | `host` |
| `cause` | string | optional | The host's reason code for an automatic decline. | |

**Invariants** — Absence of `by` is the signal that a human answered. A reader must
not read it as an unattributed decision.

```json
{"type":"approval/decided","seq":25,"time":1789000000650,"src":"gateway","data":{"turn":3,"approval_id":"a-1","decision":"approved"}}
```

**Reader hint** — To count what a person actually approved, filter to entries with
no `by`.

### `approval/bridged`

An action on an approval, taken from a chat app through the notification bridge.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once for every action a chat app takes on a bridged approval,
admitted or refused, by `notifications/bridge_action_audit.audit_action`. Its
callers are Slack's approval buttons (`slack/interactions_approvals.py`) and the
chat-reply path of the reply transports (`notifications/bridge_reply.py`).

**Pairing** — None. It sits beside the approval's own entries, matched by
`approval_id`, and never replaces `approval/decided`: an admitted action resolves
the decision, and the waiter writes `approval/decided` as it does for any surface.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | optional | The turn that asked; absent when unknown. | |
| `approval_id` | string | required | The same id as the request. | |
| `transport` | string | required | The chat transport the action came from. | |
| `outcome` | string | required | What the action did; `approved` and `denied` resolved the decision. | `approved`, `denied`, `expired`, `refused` |
| `reason` | string | optional | Why the action was not admitted; absent when it was. | `already_answered`, `expired`, `not_owner`, `invalid_choice`, `unknown` |
| `channel` | string | optional | The source notification channel, when known. | |
| `actor` | string | optional | Who took the action, on the transport; recorded for a refused stranger too. | |
| `owner` | string | optional | The verified owner the prompt was bridged to. | |

**Invariants** — At most one entry for an approval has `outcome` `approved` or
`denied`, and only those two carry no `reason`.

```json
{"type":"approval/bridged","seq":26,"time":1789000000700,"src":"gateway","data":{"turn":3,"approval_id":"a-1","transport":"slack","outcome":"approved"}}
```

**Reader hint** — To see refused or expired attempts on an approval, filter to
entries that carry a `reason`.

## Model, compaction and plan

### `model/selected`

The model a session will serve, and why it was chosen.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — On a swap, such as a fallback. The session's starting model is
not written here; it rides on [`session/opened`](#sessionopened).

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `model` | string | required | Model id. | |
| `source` | string | required | Why this model was chosen. | |
| `turn` | int | optional | The turn the pick was made for. Omitted when 0 or outside a turn. | |

**Invariants** — An entry here means the served model differs from the one
`session/opened` recorded.

```json
{"type":"model/selected","seq":26,"time":1789000000700,"src":"gateway","data":{"model":"claude-fallback","source":"fallback","turn":3}}
```

**Reader hint** — To know which model served turn N, take the latest
`model/selected` at or before it, falling back to `session/opened`.

### `compaction/applied`

A compaction, recorded as context-usage percentages.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When the compaction verdict settles, which may be later than the
turn it measures.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `pct_before` | float | required | Context usage percentage before, rounded to 4 decimal places. | |
| `pct_after` | float | required | Context usage percentage after. | |
| `freed_pct` | float | required | `pct_before` minus `pct_after`. Negative when a deferred reading takes in a later turn's growth. | |

**Invariants** — Carries **no `turn`**, because its verdict can settle turns after
the compaction it describes. No raw token counts: the boundary measures only
percentages.

```json
{"type":"compaction/applied","seq":50,"time":1789000001800,"src":"gateway","data":{"pct_before":82.0,"pct_after":41.0,"freed_pct":41.0}}
```

**Reader hint** — A negative `freed_pct` is a real reading, not a bug. Do not clamp
it to zero.

### `plan/updated`

The session's own task list, as the agent just restated it.

**Kind and `src`** — `session`; `src` is `acp`.

**When written** — Each time the agent restates its list. A `null` list writes
nothing; an empty list is a cleared plan and is written.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `turn` | int | required | Turn ordinal. | |
| `items` | [object] | required | Each `{id, text, state}`. | `state`: `done`, `open` |
| `total` | int | optional | The real count, written only when the list was clipped by count or by bytes. | |

**Invariants** — A whole list, not a delta. Always `ignorable: true`. `total`
greater than `len(items)` means what is written is a prefix.

```json
{"type":"plan/updated","seq":28,"time":1789000000800,"src":"acp","ignorable":true,"data":{"turn":3,"items":[{"id":"1","text":"read code","state":"done"},{"id":"2","text":"write fix","state":"open"}]}}
```

**Reader hint** — Diff consecutive entries to see progress. Treat an empty `items`
as "plan cleared", not as "no data".

## Background work and children

### `background/completed`

A model call the gateway made on this session's behalf.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When such a call finishes. It runs after a turn ends, on a
separate session, so it carries no `turn`.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `kind` | string | required | Which background call this was. The writer records the caller's value without constraining it; the calling sites emit the values listed here. | `title`, `summary`, `memory_consolidation`, `dynamic_card` |
| `model` | string | optional | Served model. | |
| `provider` | string | optional | Provider. | |
| `credits` | float | optional | Written only when the call was billed, so a zero cost is absent. | |
| `tokens` | object | optional | Only the non-zero billed dimensions of `{input, output, cache_read, cache_write}`. | |
| `ms` | int | optional | Wall clock. Omitted at 0. | |

**Invariants** — Carries **no `turn`**. `tokens` is sparse by construction: a
missing dimension means zero, not unknown.

```json
{"type":"background/completed","seq":60,"time":1789000002100,"src":"gateway","data":{"kind":"title","model":"claude-haiku","provider":"anthropic","credits":0.0001,"tokens":{"input":40,"output":8},"ms":300}}
```

**Reader hint** — Add this cost to a session's total separately from
`turn/completed`; it is real spend that belongs to no turn. Treat `kind` as an open
set and keep an "other" bucket.

### `subagent/spawned`

A child this session dispatched.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When the run actually starts, not when it is queued.

**Pairing** — Opener. Closed by [`subagent/completed`](#subagentcompleted) or
[`subagent/failed`](#subagentfailed), matched on `agent_id`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `agent_id` | string | required | The child's id. | |
| `turn` | int | optional | The asking turn. Absent when no turn asked — a slash command, a cron, a hook. | |
| `attempt` | int | optional | Which try at `turn` asked, matching `turn/started`'s attempt. Written only beside `turn`. Absent means not observed, which is not attempt 1: the dispatch can be pinned before the turn's attempt is derived. | |
| `agent` | string | optional | Agent name. | |
| `model` | string | optional | The child's model. | |
| `task` | string | optional | What the child was asked to do, redacted and clipped. Absent when the dispatch carried no task text. | |
| `scope` | object | optional | Context-scope flags `{memory, lessons, project}`, all bools. | |

**Invariants** — Carries **no `ref`**. No subagent path opens a child crew log, so a
citation would name a file that does not exist. An absent `task` means this log does
not say what the child was asked, which is not the same claim as a dispatch that asked
for nothing: every log written before the field reads that way too, and a surface draws
no task line for it rather than an empty one.

```json
{"type":"subagent/spawned","seq":32,"time":1789000000850,"src":"gateway","data":{"turn":3,"agent_id":"sub-1","agent":"kirocrew","model":"claude","task":"audit the retry path","scope":{"memory":false,"lessons":true,"project":true}}}
```

**Reader hint** — A missing `turn` is normal and does not mean the entry is
damaged. Group children by `agent_id`, not by turn.

### `subagent/steered`

A correction sent into a running child.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When the steer is sent.

**Pairing** — None. It is written into the parent's crew log, because the child has
none of its own.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `agent_id` | string | required | The child's id. | |
| `mode` | string | optional | How the steer was delivered. | `interrupt`, `follow_up` |

**Invariants** — The steer text is not recorded here.

```json
{"type":"subagent/steered","seq":33,"time":1789000000860,"src":"gateway","data":{"agent_id":"sub-1","mode":"follow_up"}}
```

**Reader hint** — Several of these may sit between one spawn and its close.

### `subagent/dismissed`

The user cleared a finished child's card from the panel.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When the dismiss route accepts a `DELETE /api/spawn/{agent_id}` for
a run the live manager no longer holds.

**Pairing** — None. A dismissal is not an ending: the child keeps whatever outcome its
own closer recorded, and this may arrive before any closer for a card the user cleared
while the child was still running.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `agent_id` | string | required | The child's id. | |

**Invariants** — A fact about the SESSION, which is why it is here rather than in a
store beside the log: the Subagents panel's durable half is a fold of this log, so a
dismissal kept anywhere else is a second record that has to be held in step with it.

```json
{"type":"subagent/dismissed","seq":41,"time":1789000001200,"src":"gateway","data":{"agent_id":"sub-1"}}
```

**Reader hint** — Stop showing that child's card, and leave every total where it is: a
dismissal does not change what the session dispatched or what it spent, so a spend
figure that fell when someone tidied the panel would be wrong. The flag does not come
back off: the log does not un-record an act.

### `subagent/completed`

A child finished its work.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — On the success outcome only.

**Pairing** — Closer for [`subagent/spawned`](#subagentspawned).

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `agent_id` | string | required | The child's id. | |
| `ms` | int | optional | Elapsed time. Omitted at 0. | |
| `credits` | number | optional | What the child billed, cumulative across every attempted turn. Positive and finite; absent when the run was unmetered. | |
| `child_sid` | string | optional | The session the child last ran in (an earlier attempt's when a recovery got none), for finding its transcript after `result.txt` is pruned. Absent when the run never got a session, and on the crash-repair closer. | |

**Invariants** — Carries no `tokens`: the subagent runtime does not measure them.
An absent `credits` means the provider reported no credit spend, not a free run.

```json
{"type":"subagent/completed","seq":70,"time":1789000002500,"src":"gateway","data":{"agent_id":"sub-1","ms":40000,"credits":0.84}}
```

**Reader hint** — Attribute child cost from `credits` when it is present; never
derive tokens from it.

### `subagent/failed`

A child did not finish its work.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — On either non-success outcome.

**Pairing** — Also a closer for [`subagent/spawned`](#subagentspawned). Repair
closes an unmatched spawn with `outcome` `unknown`, and only for a child a
liveness predicate reports finished — with no predicate the spawn is left open
rather than closed on a guess.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `agent_id` | string | required | The child's id. | |
| `outcome` | string | optional | Which non-success outcome. Defaults to `failed`, so it is absent only when a caller passes an empty value. `unknown` is written **only by crash repair**. | `failed`, `stopped`, `unknown` (repair only) |
| `reason` | string | optional | Redacted, clipped failure reason. | |
| `ms` | int | optional | Elapsed time. Omitted at 0. | |
| `credits` | number | optional | What the child billed before it stopped, cumulative across every attempted turn. Positive and finite; absent when the run was unmetered. | |
| `child_sid` | string | optional | The session the child last ran in (an earlier attempt's when a recovery got none), for finding its transcript after `result.txt` is pruned. Absent when the run never got a session, and on the crash-repair closer. | |

**Invariants** — This one type covers both non-success outcomes; `outcome` is what
separates them. Like `subagent/completed`, it carries no `tokens`.

```json
{"type":"subagent/failed","seq":71,"time":1789000002510,"src":"gateway","data":{"agent_id":"sub-2","reason":"provider error","outcome":"failed","ms":12000}}
```

**Reader hint** — A spawn with no close at all means the parent died while the
child was running and no liveness predicate was available.

## The session ledger

### `ledger/recorded`

One session-ledger update: the fields it set, and the event explaining them.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — One entry per `session_ledger.record` call. Every reader folds
these entries back into the record, so the ledger is a projection of the log rather
than a stored document.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `slot` | string | required | The ledger's key — the slot this update belongs to. Carried on the entry as well as in the header so a reader of one entry can say which slot it belongs to; selecting a slot's units is done from their headers. | |
| `goal` | string | optional | The workstream's objective, when this call set one. | |
| `phase` | string | optional | The new phase. Never written without `event` and `event_kind`, which is what makes the phase-requires-a-reason rule a property of ONE entry. | |
| `next` | string | optional | The resumable intent — the concrete next step. | |
| `tried` | object | optional | One rejected approach, appended to the fold's list. | |
| `tried.approach` | string | required | What was tried. | |
| `tried.rejected_because` | string | optional | Why it was rejected. | |
| `artifacts` | object | optional | String-to-string pointers merged into the fold's map. The members are the caller's own keys — worktree, branch, pr — so they are deliberately not declared and are checked for shape by the fold. | |
| `event` | string | optional | One-line progress note appended to the event tail. | |
| `event_kind` | string | optional | Which kind of step this records. Closed: the writer coerces an unrecognized kind to `note` before it builds the entry. | `blocked`, `decision`, `note`, `phase`, `progress`, `tried`, `unblocked` |

**Invariants** — One entry per call, carrying only the fields that call set — an
omitted field means "unchanged", which is what lets a partial update be one line. A
phase change carries its event in the SAME entry, so no reader can observe a phase
that moved without its logged reason. The ledger therefore DEPENDS on this log: a
gateway started with `KIROCREW_CREW_LOG=0` records none, and the tool refuses
rather than keeping a document of its own.

```json
{"type":"ledger/recorded","seq":80,"time":1789000002600,"src":"gateway","data":{"slot":"dashboard:3","goal":"land the ledger fold","phase":"implementation","next":"regenerate the reference tables","tried":{"approach":"stored document","rejected_because":"cannot survive compaction"},"artifacts":{"worktree":"/w/proj","branch":"feat/x","pr":"123"},"event":"folded the ledger over the crew log","event_kind":"phase"}}
```

**Reader hint** — Fold the slot's entries oldest first across every unit the slot
ran under; a later entry's set fields overwrite an earlier one's, and an omitted
field leaves the folded value unchanged.

## Observed objects

### `object/observed`

The state of an object outside the session — a pull request the session is watching —
as one named producer observed it.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once per CHANGE of the producer's fingerprint for one subject, never
once per poll. The structured monitor's probe writes it into the log of the session the
monitor was armed from, right after the monitor's persisted observation moved to the new
fingerprint; a poll that saw the same fingerprint, a failed read, an observation the
monitor declined, and a slot with no live session each write nothing. The record is
independent of whether anyone was woken: a subject that moved from one pending state to
another is recorded even though the engine delivered nothing for it.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `producer` | string | required | Which mechanism made the observation. Closed: the emitter refuses a value outside the vocabulary instead of coercing it, so a reader can tell a measured record from a sentence an agent typed. `probe` is the structured monitor's provider probe, `warm_brief` the warm welcome's pull-request read. | `probe`, `warm_brief` |
| `kind` | string | required | The monitored kind of the subject, as the monitoring registry names it — `github_pull_request`, `gitlab_merge_request`, and so on. Passed through from the armed monitor, which validated it at arm time. | |
| `target` | string | required | The subject's full URL, exactly as the monitor was armed on it. | |
| `fingerprint` | string | required | The probe's own dedupe digest of the facts it acts on. An entry is written only when this differs from the previous observation's, so consecutive entries for one subject are consecutive DISTINCT states. | |
| `facts` | object | required | The canonical facts snapshot the probe computed, verbatim — the object the wake envelope is rendered from, including its own `kind` and `target`. The members are the kind's canonical vocabulary and are deliberately not declared: a fact the probe could not establish is absent or carries the kind's own unknown marker, never a default the registry invented. | |
| `facts_omitted` | array[string] | optional | Members removed from `facts` so the entry fits the line ceiling, largest first. Absent when nothing was removed, which is the ordinary case. | |
| `observed_at` | float | required | When the producer observed the subject, seconds since the epoch. Distinct from the envelope's `time`, which is when the append landed. | |

**Invariants** — `producer` is a closed vocabulary, and the closure is enforced twice:
the emitter raises on a value outside it and the registry refuses the entry on append.
A typed record carrying its producer is what a reader can trust about an object outside
the session; the agent's own report about that object is a `message/sent` entry and is
evidence of nothing but the report. `facts` is never defaulted: a snapshot too large for
one line is recorded short by a NAMED member rather than dropped or trimmed silently,
so a reader cannot mistake "did not fit" for "unchanged".

```json
{"type":"object/observed","seq":81,"time":1789000002700,"src":"gateway","data":{"producer":"probe","kind":"github_pull_request","target":"https://github.com/acme/widgets/pull/7","fingerprint":"9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b9f2b","facts":{"kind":"github_pull_request","target":"https://github.com/acme/widgets/pull/7","state":"open","draft":false,"head_revision":"abc123","mergeability":"mergeable","review_decision":"approved","blocking_review":"none","unresolved_review_threads":0,"review_threads_complete":true,"checks":{"failed":[],"passed":["ci"],"pending":[],"unknown":[]},"checks_complete":true},"observed_at":1789000002.5}}
```

**Reader hint** — Group by `target` and take the newest entry for the subject's current
state; an entry's `facts` is complete in itself, so nothing needs to be folded across
entries. Read `state`, `mergeability`, `review_decision` and the `checks` buckets off
`facts` for a review subject, and treat a member that is absent or listed in
`facts_omitted` as unknown, never as its default.

## The Issue Radar crew ledger

### `radar/recorded`

One Issue Radar crew-ledger update: the work-item fields it set, and the event
explaining them.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — One entry per `issue_radar_crew_record` call, appended to the
crew log of the session the crew runs on. A crew's work items, its progress lines
and its passes are the `radar` fold of these entries over every unit the crew's
slot ran under, so the ledger is a projection of the log rather than a stored
document. The repository's shared skip index is the union of that fold across
every crew of the repository.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `crew_id` | string | required | The crew this update belongs to. | |
| `owner` | string | required | Repository owner the crew works in. | |
| `repo` | string | required | Repository name the crew works in. | |
| `number` | int | optional | The issue this update is about. ABSENT on a crew-level step (a queue sweep that took nothing), which patches no work item. A carried pass (`carried` true, a `skip`, and no `phase`) names a number and also patches no work item: it records the skip and the progress line only. Every other entry patches the item it names. | |
| `phase` | string | optional | The item's new phase. Never written without `event` and `event_kind`, which is what makes the phase-requires-a-reason rule a property of ONE entry. Closed: the writer refuses an unknown phase before anything is appended. | `selected`, `claimed`, `investigating`, `implementing`, `awaiting-ci`, `addressing-review`, `awaiting-merge`, `awaiting-reply`, `resolved`, `skipped`, `yielded`, `handed-back`, `preempted` |
| `outcome` | string | optional | Terminal outcome; an empty string clears it. | |
| `decision` | string | optional | What the crew decided to do. | |
| `why` | string | optional | On what grounds. | |
| `next` | string | optional | The resumable intent — the concrete next step. | |
| `tried` | object | optional | One rejected approach, appended to the item's list. | |
| `tried.approach` | string | required | What was tried. | |
| `tried.rejected_because` | string | optional | Why it was rejected. | |
| `worktree` | string | optional | Local only; never echoed into a comment. | |
| `branch` | string | optional | Local only. | |
| `base_sha` | string | optional | Local only. | |
| `pr_number` | int | optional | The pull request this item opened. | |
| `ci_state` | object | optional | CI reading merged into the item's `ci_state` map, key by key. Members are `state`, `passed`, `total`, `round`, `inherited_reds`; the fold keeps no other key and re-bounds each to the record tool's own type and ceiling (a 32-character `state`, counters as ints within the tool's ranges). | |
| `claim_comment_id` | int | optional | Which forge comment carries the claim. | |
| `labels_applied` | array of string | optional | Labels this crew put on the issue, replaced whole; the fold keeps at most 20. | |
| `clear` | array of string | optional | Work-item fields this update EMPTIES, by name. How an explicit null in a record call is carried: a typed field cannot hold one, so the writer names the cleared fields and the fold empties them before applying the fields the same update sets. | `decision`, `why`, `next`, `worktree`, `branch`, `base_sha`, `pr_number`, `claim_comment_id`, `ci_state`, `labels_applied`, `outcome` (open) |
| `skip` | object | optional | Present when this update records a PASS on the issue. The repository's shared skip index is a fold of these across every crew of the repository. | |
| `skip.reason` | string | required | Why the issue was passed over. | |
| `skip.scope` | string | required | Closed: the writer coerces an unknown scope to `other`. | `architecture`, `new-feature`, `needs-design`, `needs-decision`, `needs-investigation`, `duplicate`, `already-fixed`, `not-reproducible`, `wrong-root-cause`, `breaking-change`, `gate-config`, `other` |
| `skip.crew_id` | string | optional | The crew that decided the pass, when it is not the entry's own — only a carried entry sets it. | |
| `skip.decided_at` | string | optional | When the pass was decided, when not this entry's time — carry only. | |
| `skip.deferred` | boolean | optional | True when another crew's decision on this number already stood in the shared index as this pass was recorded. A deferred pass never stands over the decision it saw, whatever the clocks say: the writer's own observation is the first-writer token, not a timestamp. | |
| `carried` | bool | optional | True on an entry that carries a pre-projection on-disk record forward, once, so a crew upgraded mid-work keeps its items and the repository keeps its passes. | |
| `claimed_at` | string | optional | The carried record's own stamp; the fold stamps every other entry itself. | |
| `last_progress_at` | string | optional | Carry only, as `claimed_at`. | |
| `finished_at` | string | optional | Carry only, as `claimed_at`. | |
| `event` | string | required | The public progress line. | |
| `event_kind` | string | required | Which kind of step this records. `sweep` is the one crew-level kind and the only one an entry without `number` may carry. Closed: the writer refuses an unknown kind before anything is appended. | `claim`, `investigate`, `reply`, `implement`, `ci`, `review`, `conflict`, `merge`, `handback`, `skip`, `yield`, `sweep` |

**Invariants** — One entry per call, carrying only the fields that call set — an
omitted field means "unchanged", which is what lets a partial patch be one line. A
phase change carries its event in the SAME entry, and a pass carries its skip row in
the same entry as the phase that records it, so no reader can observe a phase that
moved without its reason or an issue skipped without its index entry. Stamps
(`claimed_at`, `last_progress_at`, `finished_at`) come off the entry's own `time`
except on a carried entry, which re-states a record that already had them. The crew
ledger therefore DEPENDS on this log: a crew whose session has no crew log cannot
record, and the tool refuses rather than keeping a document of its own.

```json
{"type":"radar/recorded","seq":81,"time":1789000002700,"src":"gateway","data":{"crew_id":"c_0a1b2c3d","owner":"kirodotdev","repo":"KiroCrew","number":2251,"phase":"implementing","next":"add the Windows branch to _safe_chmod","tried":{"approach":"hasattr guard","rejected_because":"loses the ACL"},"branch":"fix/safe-chmod-2251","pr_number":2271,"ci_state":{"state":"running","round":3},"event":"entered implementing: the test already fails","event_kind":"implement"}}
```

**Reader hint** — Fold a crew's entries oldest first across every unit its slot ran
under, the live unit last; a later entry's set fields overwrite an earlier one's, an
omitted field leaves the folded value unchanged, a name in `clear` empties that
field before the same entry's set fields apply, `tried` appends, and the FIRST pass
recorded on a number stands. An entry that repeats an item's OWN LAST applied update
exactly — same payload, whatever its line id, which a retry re-stamps — is applied
once; an item that legitimately returns to identical fields after intervening updates
is a new update and applies. An entry naming a `crew_id` other than
the fold's first is left out: every unit of one slot belongs to one crew.

## The work board

### `work/recorded`

One work-board mutation: who acted, on which item, and the fields it set.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — One entry per work-ledger write, appended to the ACTING
session's log: a conductor action (`work_ledger_record`), a worker report
(`work_report`), or a person's steer typed into a worker. A worker report is written a second time into the conductor's own
log, and the gateway relays a sub-board's entries into its parent board's log (with
`relay` set). The `work` fold rebuilds the board from the conductor's own units
alone, so the ledger's files are a cache of the log rather than a record beside it;
the routes still read that cache.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `slot` | string | required | The board's key: the conductor slot this mutation belongs to. A worker's report names the conductor's slot, not its own, so one board folds under one key whichever party wrote the entry. | |
| `actor` | string | required | Which party wrote this entry. The field sets a conductor and a worker may set are disjoint; a `person` entry is a steer and sets no field. | `conductor`, `worker`, `person` (closed) |
| `by` | string | required | The acting session's slot key: equal to `slot` for a conductor entry, the bound worker's key for a report. | |
| `action` | string | required | The one mutation this entry records. The fields below are the ones that action set; an omitted field means unchanged. | `create`, `goal`, `bind`, `decide`, `verdict`, `close`, `accept`, `ask`, `report`, `steer`, `retire`, `destroy` (closed) |
| `item_id` | string | optional | The item acted on. Absent only for `goal`, the board-level header write. | |
| `goal` | string | optional | The board's objective, when `goal` set one. | |
| `round` | int | optional | The board's or the item's round counter, when set. | |
| `generation` | string | optional | An opaque id minted when the conductor record was created; a slot reused after its board was purged mints a new one. Absent on an entry of a board that predates the stamp. | |
| `depth` | int | optional | The board's nesting depth, carried by the first entry of a board. | |
| `parent_item` | string | optional | The parent board's item this board works, carried with `depth`. | |
| `title` | string | optional | The item's title, set by `create`. | |
| `acceptance` | object | optional | The acceptance criteria, set by `create` or `accept`. Its members are the caller's and are checked for shape by the writer. | |
| `state` | string | optional | The item's new state, set by `close`. | `open`, `accepted`, `rejected`, `abandoned` (closed) |
| `verdict` | string | optional | The acceptance verdict, set by `verdict`. | `pass`, `fail`, `pending`, `refused`, `error` (closed) |
| `decision` | string | optional | The conductor's decision text, set by `decide`. | |
| `worker_session_key` | string | optional | The worker slot bound to the item, set by `bind`. | |
| `worker_instance_id` | string | optional | The remote crew the bound worker runs on, set by a remote `bind` beside `worker_session_key` (then the peer's slot key). | |
| `retired_bindings` | array of object | optional | The remote bindings the hub retired, oldest first, set by `retire` and `destroy`. Each holds the pair, its branch, state (retired or destroyed), reason and stamps; `retire` logs the pair as empty when it left the item unbound. | |
| `fails` | int | optional | The item's failed-verdict count, when it moved. | |
| `status` | string | optional | The worker's status, set by `report`. | `progress`, `done`, `blocked`, `question`, `reply` (closed) |
| `reason` | string | optional | Why a `blocked` or `question` report waits on a person, set by `report`. A report without it clears the item's reason. | `approval`, `needs_human` (closed) |
| `wake_at` | string | optional | When a `progress` report's worker will resume, set by `report`. A report without it clears the item's `wake_at`. | |
| `discussion` | object | optional | Where a discussion the worker hosts stands, set by report: phase, round, minutes, direction, agreed, disputed, checking, recent and thread, checked for shape by the fold. A report without it clears the item's discussion. | |
| `summary` | string | optional | The worker's summary, set by `report`. | |
| `artifacts` | object | optional | String-to-string pointers replacing the item's map, set by `report`. The members are the worker's own keys and are checked for shape. | |
| `pr` | int | optional | The pull request number, set by `report`. | |
| `event` | string | optional | The one-line item event this mutation appends to the item's tail. | |
| `event_kind` | string | optional | Which kind of item event this is. Absent only for `goal`. | `create`, `bind`, `report`, `decision`, `verdict`, `close`, `steer`, `retire`, `destroy`, `ask` (closed) |
| `event_id` | string | optional | The store's content-addressed id of the event this write appended. | |
| `event_ts` | string | optional | The store's stamp on that event. | |
| `created_at` | string | optional | The item's committed creation stamp, carried by `create`. | |
| `last_report_at` | string | optional | The item's committed last-report stamp, carried by `report`. | |
| `received_at` | string | optional | On a report the hub ingested from a remote peer: the hub's clock when it filed it (`last_report_at` is then the peer's stamp). The quiet-window rules measure from it. A report without it clears the item's `received_at`. | |
| `closed_at` | string | optional | The item's committed close stamp, carried by `close`. | |
| `decided_at` | string | optional | The item's committed decide stamp, carried by `decide`. | |
| `pending_since` | string | optional | When the item's run of `pending` verdicts began, carried by a `pending` `verdict`. Any other verdict, or an `accept`, clears it. | |
| `pending_wake_at` | string | optional | When the patrol rechecks the item's acceptance, carried by a `pending` `verdict` that named one. A verdict without it, or an `accept`, clears it. | |
| `ask` | object | optional | What the item needs from the person, set by `ask`: `{what, why, options: [{label, outcome}], pick, pick_why, written_at}`, `written_at` the store's stamp. `decide` and `close` clear it without logging the field. | |
| `board_round` | int | optional | The board's committed round, carried by a baseline entry. | |
| `board_created_at` | string | optional | The board's committed creation stamp, carried by a baseline entry. | |
| `goal_version` | int | optional | The header's goal-write count after this write, set by `goal`. | |
| `baseline` | bool | optional | `true` when the entry carries the WHOLE committed item rather than a delta. | |
| `board_copy` | bool | optional | True on the copy of a worker's report the gateway wrote into the board's own log. A report without it is a worker-log copy, which the rebuild's join of worker logs never lets undo a board copy. | |
| `mirror` | bool | optional | True on the worker's own copy of a report whose board copy landed. The work and worktree folds skip it (the board copy is the record); the workers fold reads it as the worker's own report. | |
| `peer_event_id` | string | optional | On a report the hub ingested from a remote peer: the peer's own id for that report event, verbatim (also the entry's `event_id`). The work fold files each peer event id once per binding and derives where ingest stands from the ids it holds. | |
| `peer_seen` | array[string] | optional | On an ingested peer report: peer ids before it the hub passes over for good (reports that can never file, or, on a binding filed before peer ids were kept, the reports filed then). The work fold holds them as filed. | |
| `peer_skipped` | int | optional | On an ingested peer report: places before it in the peer's reports the hub could not file. A peer log that rolled past where ingest stood counts one; a report that can never file counts one. | |
| `relay` | string | optional | Set on a copy relayed up from a sub-board's log into its parent board's log: the origin entry as `<unit>:<seq>`. | |

**Invariants** — A delta: only the fields the one `action` set are present,
except on a baseline entry. A conductor entry never carries a worker field and a
worker entry never carries a conductor field; the writer refuses the cross before it
builds the entry. Every item action carries its `event` and `event_kind` in the SAME
entry, so no reader can observe an item that moved without its logged reason.

The store's own stamps ride in `data`, per action: an item write carries `event_id`
and `event_ts` for the event it appended, `create` carries `created_at`, `report`
carries `last_report_at`, and `close` carries `closed_at`. A rebuild reproduces those
stamps rather than the append time.

`generation` lets the fold move between boards in log order: a conductor entry with
a new id opens the next board, and a worker entry with another id is omitted, so a
rebuild never revives a purged board. A board that predates the stamp writes no
`generation`.

An entry about an item the record has never held whole (one from before the
projection) carries `baseline: true` and the whole committed item, whichever party
wrote it, together with the board's `depth`, `parent_item`, `goal`, `board_round`
and `board_created_at`.

```json
{"type":"work/recorded","seq":72,"time":1789000002600,"src":"gateway","data":{"slot":"dashboard:3","actor":"worker","by":"dashboard:9","action":"report","item_id":"it_0badc0de","status":"progress","summary":"scoped tests green, opening the PR next","artifacts":{"branch":"feat/x","pr":"123"},"pr":123,"event":"progress: scoped tests green","event_kind":"report"}}
```

**Reader hint** — A board is folded from the conductor slot's own units, oldest
first, keyed by `item_id`. A bound worker's report reaches them as the board's own
copy; an open bound item with no report there yet is waiting for the worker's next
report. A sub-board's entries arrive with `relay` set and their own `slot`.

### `work/charged`

One bound worker's charge, relayed by the gateway into the board's own log.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When a `turn/completed`, `subagent/completed`, `subagent/failed`
or `background/completed` entry that bills credits or measures time lands in a
session bound to a work item, the gateway appends one `work/charged` entry into the
newest unit of the board that bound it. A board whose conductor is itself bound to a
parent board relays each `work/charged` it receives up into the parent's log. The
`workstreams` fold costs tasks from these, so it reads the board's own units only.

**Pairing** — Copies the closer named by `closer`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `slot` | string | required | The board whose log this copy lands in: the conductor slot. | |
| `by` | string | required | The worker session key that incurred the charge. | |
| `source` | string | required | Which kind of closer carried the charge. | `turn`, `subagent`, `background` (closed) |
| `closer` | string | required | The closer this copies, as `<unit>:<seq>` of the worker's log. | |
| `credits` | float | optional | What the closer billed. Absent is not zero. | |
| `duration_ms` | int | optional | How long the closer's work ran. | |

**Invariants** — A reader bills one closer once however many copies of it reach a
log (`closer` is the identity), so a retried or doubly relayed copy costs nothing.

```json
{"type":"work/charged","seq":81,"time":1789000003100,"src":"gateway","data":{"slot":"dashboard:3","by":"dashboard:9","source":"turn","closer":"acp-worker:41","credits":0.25,"duration_ms":1200}}
```

## The member panel

### `panel/published`

One publish of a crew's own webview: the data, and the template that renders it.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — One entry per publish, appended to the PUBLISHING member's own DM
session log, beside the write of `crew-panels/<slug>.json`. That tool is mounted on
nothing else, so the publishing session is always the member's own DM session and the
slot a panel folds under is always that member's. This entry is the ADDITIONAL
record: the file is the durable one, and it is what answers a reader when the crew
log is off, when the crew published before this type existed, or when the session's
unit has been collected by retention. What the entry adds is what one overwritable
file cannot hold — a publish history, and one record per owner on a slug two crews
resolve to. The append is best-effort for that reason: a refused entry costs a
publish its history row, never the panel.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `template` | string | required | Id of the human-authored template the data is rendered with. The pair is what renders, so a payload naming no template has no layout to fill; the store resolves the id at publish, so an unknown one never reaches a line. | |
| `data` | object | required | The state the crew published, already scrubbed and depth-checked. The MEMBERS are the crew's own field names — a panel is deliberately generic — so they are undeclared and bounded by byte and depth ceilings instead. | |
| `title` | string | optional | Short name for this panel, shown in the page's picker. | |
| `crew` | string | optional | The publishing crew's name as DISPLAY text, redacted, so it is not an identity. Carried so a reader of one entry can say whose panel it is without resolving the slot. | |
| `crew_key` | string | optional | Digest of the crew's EXACT name, which is what ownership is decided on. Separate from `crew` because redaction is many-to-one: a credential-shaped name redacts to a string matching no exact name, so display text cannot serve as an identity. | |

**Invariants** — A whole record, never a delta: each publish REPLACES the panel, so
the fold takes the newest entry whole and a partial update has no meaning. The fold
retains one record per `crew_key` rather than one per slot, because a slot is keyed
by the member slug and two crews can resolve to one slug when memory provisioning
suffixes a persisted `member_id`; each crew then reads the record its own digest
keys instead of a later crew's publish hiding an earlier one's panel. Superseded
publishes are kept only as a short history of title and template, not as payloads.
The fold re-applies the store's own ceilings to the bytes it reads (`title` 200,
`template` 64, `crew_key` 64, history 50 rows, 4 owners), because a planted or
damaged line is exactly the input that ignores the writer's clamp. `published_at`
is derived from the entry's own `time` and is not repeated in `data`.

```json
{"type":"panel/published","seq":84,"time":1789000003100,"src":"gateway","data":{"template":"default","title":"fleet","crew":"fleet-crew","crew_key":"04b27504d7cf4733ace180d2bd7123c36aebb36fcfdb2aebc6525affd6383c02","data":{"cycle":47,"open_prs":3}}}
```

**Reader hint** — Read the fold for the member's own DM slot, then select the record
under the asking crew's `crew_key`; an empty `template` is the fold's way of saying
this crew has published nothing. Do not key on the slug alone — on a collided slug
that serves whichever crew published last to both of them. Finding NO record under
your own `crew_key` is the case to handle, because eviction deletes the owner's entry
rather than emptying it. Absence is all there is to read, and it is the same absence
whether the crew was evicted or never published here, so the per-owner shape does not
answer which happened. No field on it can, because the entry that would have carried
one is the entry eviction removed. What the fold does answer is on its top-level
record: `owners_omitted` counts this slot's evictions, so `0` says this fold evicted
nobody and a non-zero value says it truncated without naming whom. "Did this crew
publish" is answered by the durable `crew-panels/<slug>.json`, not here: the append is
best-effort, so a publish whose entry never landed leaves the fold with no record while
the file still serves that crew's panel.

## The dynamic dashboard

A Bot's Dashboard tab: its own copy of a template, the values it writes into
that copy, and the writes that were refused. All three land on the Bot's own
DM session log and fold under its slot.

### `dashboard/instance_changed`

One accepted change to a Bot's own dynamic dashboard.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once per accepted adopt, edit or rollback, by the instance store
(`dashboard_templates/instance.py`), after the version file is written. The change
waits a bounded flush (`_APPEND_FLUSH_SECONDS`) for the entry but never fails on it:
the file is the record of the current page, and this entry is its history.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `slug` | string | required | Whose dashboard changed, so one entry names its Bot without resolving the slot. | |
| `instance_version` | integer | required | The instance's own counter after this change. Never the template's version. | |
| `action` | string | required | What the change was. Closed: the store clamps it to this list. | `adopted`, `edited`, `rolled_back` |
| `template_id` | string | required | Id of the template this instance was copied from. | |
| `template_version` | integer | required | The template version copied at adopt. An edit does not move it. | |
| `from_version` | integer | optional | The instance version this change came from. Absent for an adopt. | |
| `fields` | integer | optional | How many fields the copied manifest declares after this change. | |
| `html_bytes` | integer | optional | Size of the page this version holds, in bytes. | |
| `at_ms` | integer | optional | When the change was accepted, epoch milliseconds. | |

**Invariants** — Carries what changed, never the page, so it is bounded by
construction. The instance's history is a fold over these entries.

```json
{"type":"dashboard/instance_changed","seq":91,"time":1789000004000,"src":"gateway","data":{"slug":"conductor","instance_version":3,"action":"edited","template_id":"goal-board","template_version":2,"from_version":2,"fields":9,"html_bytes":14210,"at_ms":1789000004000}}
```

**Reader hint** — Read the current page from the instance file, not from here. A
change with the log off still succeeds, so a missing entry is not a missing change.

### `dashboard/agentic_value`

One agentic dashboard value the Bot wrote, already type-checked.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once per accepted `dashboard_write`, by the agentic write path
(`dashboard/handlers/agent_panel_dashboard.py`), after the value is checked against
the live manifest. The write waits for the append, because this log is the value's
only home. Folded as `agentic`.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `field` | string | required | The manifest field this value fills. The fold keys on it. | |
| `type` | string | required | The type the manifest declared for the field. | |
| `value` | object | required | A wrapper holding the value under the one key `v`, so any of the five manifest types fits. | |
| `instance_version` | integer | optional | The instance version the value was written against. | |
| `crew_key` | string | optional | Digest of the writing crew's exact name, for ownership on a shared slot. | |

**Invariants** — Each write replaces ONE field and leaves the others alone. The fold
re-checks `v` against `type`, because these are bytes off a file.

```json
{"type":"dashboard/agentic_value","seq":92,"time":1789000004100,"src":"gateway","data":{"field":"open_prs","type":"number","value":{"v":3},"instance_version":3,"crew_key":"04b27504d7cf4733ace180d2bd7123c36aebb36fcfdb2aebc6525affd6383c02"}}
```

**Reader hint** — Unwrap `value.v`. Compare `instance_version` with the instance's
current one to spot a value written for a field set since edited away.

### `dashboard/agentic_refused`

One refused agentic write, or one write that corrected an earlier refusal.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — On the refusal path of `dashboard_write`, and again when a later
accepted write uses a field an earlier refusal reached wrongly. Best-effort: the
refusal is already on its way back to the caller. Folded as `mistakes`.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `code` | string | required | Why it was refused, or `corrected` on a correction. The mistake book groups on it. | |
| `field` | string | optional | The field the write named. Absent for a refusal about no field. | |
| `reason` | string | optional | The sentence the agent was given. | |
| `corrects` | array of string | optional | On a correction: the field names an earlier refusal reached wrongly. | |
| `crew_key` | string | optional | Digest of the refused caller's exact crew name. | |

**Invariants** — Two shapes on one type. A refusal carries a refusal code; a
correction carries `code` `corrected` and `corrects`.

```json
{"type":"dashboard/agentic_refused","seq":93,"time":1789000004200,"src":"gateway","data":{"code":"unknown_field","field":"credits_total","reason":"credits_total is not a field of this dashboard; did you mean credits?","crew_key":"04b27504d7cf4733ace180d2bd7123c36aebb36fcfdb2aebc6525affd6383c02"}}
```

**Reader hint** — Branch on `code`, not on whether `corrects` is present. Read the
`mistakes` fold, not the raw entries, to get each group's latest correction.

## A Bot's own record

Two snapshots the gateway appends to a Bot's own DM session log so its
Dashboard page can bind them (`dashboard/crewmate_feed.py`): `dashboard/goal_recorded`
and `dashboard/waiting_changed`. Each replaces the
last one whole in its slot fold, so a page reading it moves when the fact does,
with no value the Bot typed. The same log also takes the records a script cron or
an installed app writes for the Bot (`dashboard/custom_value`), a bound script
cron's failed run (`dashboard/custom_failed`), and the gateway's stale-field wake
(`dashboard/stale_wake`).

### `dashboard/goal_recorded`

Kind `session`, `src` `gateway`. Written after every write of the Bot's goal
record (a goal set, milestones applied, a reading recorded), through
`member_goals.add_change_listener`, and only when it differs from the last one
recorded for that thread. A write before the gateway knows the thread's session
(no turn logged yet, or a restart still restoring the tabs) is held, newest wins,
and recorded on the thread's next growth, when its session is known. Folded as `goal`.

| field | type | notes |
| --- | --- | --- |
| `goals` | array of `{text}` | the goals, in the record's order |
| `milestones` | array of `{text, target, current, at}` | `current` is the reading the Bot last recorded with `key_result_progress` and `at` its time; whether the target is reached is the Bot's own word in that reading, not judged by the gateway; at most `CREWMATE_ROW_LIMIT` rows |
| `goals_total` | integer | how many goals the record holds in all |
| `milestones_total` | integer | how many milestones the record holds in all |

```json
{"type":"dashboard/goal_recorded","seq":94,"time":1789000004300,"src":"gateway","data":{"goals":[{"text":"Land our open PRs"}],"milestones":[{"text":"PRs merged this week","target":"20","current":"12 merged","at":"2026-10-28T14:00:00Z"}],"goals_total":1,"milestones_total":1}}
```

### `dashboard/waiting_changed`

Kind `session`, `src` `gateway`. Written when the list
`dashboard.member_waiting.waiting_items` reads off the thread differs from the
last one recorded, checked after each growth of the Bot's DM log (a reply,
an `[OPTIONS]` chip, a card raised or pressed, a turn ending). Folded as
`waiting`.

| field | type | notes |
| --- | --- | --- |
| `items` | array of `{kind, text, options, options_total, asked_at}` | newest first; `kind` is `options`, `question` or `card`; at most `CREWMATE_WAITING_LIMIT`, each with at most `CREWMATE_OPTION_LIMIT` choices and `options_total` counting them all |
| `total` | integer | how many items wait in all, including any past `items` |

```json
{"type":"dashboard/waiting_changed","seq":95,"time":1789000004400,"src":"gateway","data":{"items":[{"kind":"options","text":"Merge the release PR now?","options":["Merge it","Wait"],"options_total":2,"asked_at":"2026-10-28T14:05:00Z"}],"total":1}}
```

### `dashboard/custom_value`

Kind `session`, `src` `gateway`. Written when a script cron bound to this Bot
calls `ctx.crew_log_append(type, data)`, through
`POST /api/agent-panel/dashboard/record` (`dashboard/handlers/agent_panel_record.py`),
or when an installed app holding the `/api/member-records/*` grant posts to
`POST /api/member-records/<slug>` (`dashboard/handlers/agent_panel_record_app.py`); both
routes hand the record to the same append. The body carries `type`, `data` and an
optional `max_age_s` only;
`writer`, `member` and `crew_key` are stamped by the gateway from the caller's attested
identity (the job's scope, or the token's app claim), so neither a script nor an app can
choose who it writes as. A job bound to no Bot is refused; an app names the
Bot in the path and is refused for a slug no Bot has or two share. An app's
`type` is stored as `<app id with - as _>__<type>`, one bindable path segment that
splits one way, so two apps never share a key and `__` is refused in every caller's
type. Folded as
`custom`, which keeps the latest record per `type`, so a Dashboard page binds
`custom.latest.<type>.data.<key>`. The data is the writer's own words: a page draws it
as text, and nothing frames it as an instruction to an agent.

| field | type | notes |
| --- | --- | --- |
| `type` | string | the record type the writer named (for an app, `<app id with - as _>__<type>`): one plain name without `__`, at most `CUSTOM_TYPE_NAME_LIMIT` characters |
| `data` | object | the record, at most `CUSTOM_RECORD_BYTES` serialized and `CUSTOM_RECORD_DEPTH` deep; its members are the writer's own |
| `writer` | string | `cron:<job id>` or `app:<app id>`, stamped by the gateway |
| `member` | string | the slug of the Bot written for (the job's binding, or the app route's path), stamped by the gateway |
| `crew_key` | string | digest of that Bot's exact name, for ownership on a shared slot |
| `max_age_s` | integer | optional; how many seconds the writer says the record stays current, `CUSTOM_MAX_AGE_MIN_S` to `CUSTOM_MAX_AGE_MAX_S`; the fold renders `stale_after` from the entry's own `time` plus this |

```json
{"type":"dashboard/custom_value","seq":96,"time":1789000004500,"src":"gateway","data":{"type":"build_health","data":{"green":41,"red":2},"writer":"cron:nightly-build","member":"conductor","crew_key":"04b27504d7cf4733ace180d2bd7123c36aebb36fcfdb2aebc6525affd6383c02"}}
```

### `dashboard/custom_failed`

Kind `session`, `src` `gateway`. Written by the gateway's scheduler
(`slack/gateway_runtime/cron_fire.py` through `agent_panel_record.record_cron_failure`)
when a run of a script cron bound to this Bot ends with `last_status` `error`: an
exception, a refused `ctx.crew_log_append` (`quota_exceeded` among them), a timeout or a
denial. Best-effort: a Bot with no crew log yet gets none. No script can write one,
because the record route only appends `dashboard/custom_value`. Folded by `custom`: each
latest record the same `writer` wrote before it gains `failed_at` and `last_error`, until
that writer's next record replaces the row, and `custom.failures` lists the writer.

| field | type | notes |
| --- | --- | --- |
| `writer` | string | `cron:<job id>`, from the scheduler's own record of the job |
| `error` | string | the run's `last_error`, redacted and cut to `CUSTOM_ERROR_LIMIT` characters |
| `member` | string | the slug of the Bot the job is bound to |
| `crew_key` | string | digest of that Bot's exact name |

```json
{"type":"dashboard/custom_failed","seq":97,"time":1789000004600,"src":"gateway","data":{"writer":"cron:nightly-build","error":"crew_log_append() failed: this cron job has sent 30 records in the last minute; wait before sending more","member":"conductor","crew_key":"04b27504d7cf4733ace180d2bd7123c36aebb36fcfdb2aebc6525affd6383c02"}}
```

### `dashboard/stale_wake`

Kind `session`, `src` `gateway`. Written by the gateway (`dashboard/stale_wake.py`,
preview `dashboard_stale_wake`) right after it starts a hidden turn in this Bot's thread
because agentic fields on its page went out of date. Best-effort: a Bot with no crew log
yet gets none. No fold reads it; it is the record of a model turn no one typed, for a
reader adding up what wakes cost.

| field | type | notes |
| --- | --- | --- |
| `actor` | string | always `gateway` |
| `reason` | string | `stale_fields` |
| `fields` | array of string | the field names the turn asks the Bot to write again, sorted |

```json
{"type":"dashboard/stale_wake","seq":98,"time":1789000004700,"src":"gateway","data":{"actor":"gateway","reason":"stale_fields","fields":["headline","open_risks"]}}
```

## Change cards and guides

A change card or a guide offer is part of the conversation at the point the agent
proposed it. The propose route appends one `card` row to the slot's transcript and
writes the opener here in the same step; every outcome patches that row in place and
writes a closer. The card and guide stores own the LIVE state (edits, apply steps,
the tab that drives a guide); these entries are what the session's history keeps
about each proposal once a store has pruned it.

### `card/proposed`

The agent proposed a change card, at this point in the conversation.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once per card, when `POST /api/cards/agent/propose` lands, beside
the append of the card's transcript row. The propose call is a tool call of the
running turn, so `seq` orders the entry after that call's `tool/called`.

**Pairing** — Opener of `card/finished`, matched by `card_id`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `slot` | string | required | The slot whose chat shows the card. | |
| `card_id` | string | required | The card's id in the card store. | |
| `kind` | string | required | The card kind, e.g. `setting.change`. | |
| `title` | string | required | The gateway's title for the change, redacted and clipped. Names only: a card's parameters are never recorded, and a secret card carries no value field at all. | |
| `revision` | int | required | The card's revision when proposed. | |
| `risk` | string | optional | The computed risk: `normal`, `tighten`, `widen`, `code_exec`. | |
| `turn` | int | optional | The turn that proposed it; absent when no turn was live in this log. | |
| `mid` | string | optional | Id of the transcript row the card is drawn at. The row and this entry are the same fact in the two records; the id joins them. | |

**Invariants** — Never carries a parameter, an edit or a typed value. A re-preview
(the person editing a field) changes the card's revision in the store and writes
nothing here.

```json
{"type":"card/proposed","seq":91,"time":1789000004100,"src":"gateway","data":{"slot":"member-scout","card_id":"cc_0a1b2c3d4e5f","kind":"setting.change","title":"Change chat.verbosity to brief","revision":1,"risk":"normal","turn":3,"mid":"m-7f3a"}}
```

**Reader hint** — To rebuild the conversation, draw the card at its `mid`; its
outcome is the newest `card/finished` with the same `card_id`, and a card with none
is still open (or its closer was not written).

### `card/finished`

A change card reached a finished status.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Each time the card store publishes a card entering a finished
status it was not already recorded in: applied, partial, failed, cancelled, expired,
undone. Written beside the in-place update of the card's transcript row.

**Pairing** — Closer of `card/proposed`, by `card_id`. May repeat: `failed` is
retryable, and an applied card can later be undone.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `card_id` | string | required | The card's id. | |
| `status` | string | required | The status the card entered. Closed: the emitter refuses anything else. | `applied`, `partial`, `failed`, `cancelled`, `expired`, `undone` |
| `revision` | int | required | The revision that finished. | |

**Invariants** — No `turn`: a person confirms a card, usually between turns. Only a
human click applies a card; this entry records the store's verdict, never a claim
from the page.

```json
{"type":"card/finished","seq":97,"time":1789000004900,"src":"gateway","data":{"card_id":"cc_0a1b2c3d4e5f","status":"applied","revision":1}}
```

**Reader hint** — Take the newest entry per `card_id` as the outcome.

### `guide/offered`

The agent offered a guide, at this point in the conversation.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — Once per guide, when `POST /api/guide/agent/start` lands, beside
the append of the offer's transcript row.

**Pairing** — Opener of `guide/finished`, by `guide_id`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `slot` | string | required | The slot whose chat shows the offer. | |
| `guide_id` | string | required | The guide's id in the guide store. | |
| `actions` | array[string] | required | The registered action ids, in order. Never their parameters. | |
| `turn` | int | optional | The turn that offered it, when one was live. | |
| `mid` | string | optional | Id of the transcript row the offer is drawn at. | |

```json
{"type":"guide/offered","seq":102,"time":1789000005200,"src":"gateway","data":{"slot":"member-scout","guide_id":"g_0a1b2c3d4e5f","actions":["crewmate.create"],"turn":4,"mid":"m-7f3b"}}
```

**Reader hint** — Draw the offer at its `mid`; its outcome is the `guide/finished`
with the same `guide_id`.

### `guide/started`

The person started an offered guide.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — The first time a tab claims the guide after the person pressed
Start. A tab re-claiming after its lease lapsed is not a second start.

**Pairing** — None.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `guide_id` | string | required | The guide's id. | |

```json
{"type":"guide/started","seq":104,"time":1789000005400,"src":"gateway","data":{"guide_id":"g_0a1b2c3d4e5f"}}
```

**Reader hint** — Its absence before a `guide/finished {cancelled}` means the
person dismissed the offer without starting it.

### `guide/finished`

A guide ended.

**Kind and `src`** — `session`; `src` is `gateway`.

**When written** — When the guide store publishes the guide in a terminal status.

**Pairing** — Closer of `guide/offered`, by `guide_id`.

| Field | Type | Required | Meaning | Enum |
|---|---|---|---|---|
| `guide_id` | string | required | The guide's id. | |
| `status` | string | required | How it ended. Closed: the emitter refuses anything else. | `completed`, `cancelled`, `expired` |
| `reason` | string | optional | Why, when the status alone misleads: a cancelled guide whose save went through. Closed: an unknown reason is left out. | `saved_without_guide` |

```json
{"type":"guide/finished","seq":109,"time":1789000006100,"src":"gateway","data":{"guide_id":"g_0a1b2c3d4e5f","status":"completed"}}
```

**Reader hint** — A guide finishes once; the store holds no terminal-to-terminal
transition.

## Removed types

These nine are owned by the `session` kind in the format and have no producing
site, so they are removed rather than kept as unwritten declarations.
A reader needs no handling for anything in this table.

| Type | Why it is removed |
|---|---|
| `session/seeded` | Specified for a legacy-transcript import path that no code performs. |
| `message/steered` | No single site observes both the interrupted text's flush and the steer echo, so any one writer would record a `seq` that contradicts causality. What the cut site can prove is already recorded by `message/sent.interrupted` and the requeue's `message/queued`. |
| `tool/searched` | A tool search reaches the gateway as an ordinary tool-call frame, so it is already recorded as `tool/called` and `tool/completed`. A second entry would put one fact at two `seq`s, and its query and hit count would break the rule that arguments are digested, never recorded. |
| `tool/loaded` | Its token-cost field has no source anywhere in the repository. |
| `skill/searched` | A skill search is an MCP tool call, already recorded. |
| `skill/loaded` | Reading a skill file is already a tool call, and its token field has no source: the loader counts characters. |
| `summary/written` | Its coverage field names crew log `seq`s, and the summary path holds nothing that can name one, so the field would have to be fabricated. |
| `remote/placed` | Its provider and id fields have no source at the placement site. |
| `remote/lost` | Its reason field has no source at the relay site. |
