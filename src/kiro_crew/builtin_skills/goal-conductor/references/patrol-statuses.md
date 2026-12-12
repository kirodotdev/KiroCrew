# Patrol steps 1 and 2: reading the ledger, answering statuses

Moved verbatim from the goal-conductor `SKILL.md` core; the core says when to read each part.

## Step 1: reading the ledger

1. **Read the ledger first, every cycle.** A cycle a worker's report woke you
   for arrives with a `[work-ledger wake]` line naming each item that moved and
   a `[work-ledger]` line telling you to read. The wake is a notification, not
   the state: it says WHICH item moved and nothing about the rest of the board.
   So read before you act — `work_ledger_read` with `item_id=<id>` for the item
   a wake named, or `work_ledger_read` with `compact=true` for the whole board
   on a scheduled patrol tick. Read that item in its own call, before and apart
   from any send or decide: an action batched with the read runs on the state
   from before the read. **A wake that names a `done` item is the one
   exception:** go straight to step 3, whose call reads that item's bar itself
   and returns the worker's report beside the verdict, so a read first only
   costs you a turn.

   Read the `stale`, `orphaned`, `acceptance_concrete` and
   `report_undelivered` flags every cycle; the full read (no `compact`) is for
   a `done` item's bar. What each flag means and what you do about it, and
   what each read returns: `<this skill's dir>/references/ledger-fields.md`.

## Step 2: steers and `needs_human`

   **A person's steer outranks your decision.** When the person types into a
   worker from the Crew panel, its item gets a `steer` event (`kind: steer`, the
   person's own words, redacted). Before any `action=decide`, and before any
   instruction you send a worker, read that item's events (`work_ledger_read`
   with `item_id=<id>`, no `compact`) and look for `steer` events newer than your
   last decision. Follow them and never overrule, undo or re-send against them;
   a steer that conflicts with your plan wins and you re-plan around it. A steer
   never moves the acceptance bar: the verdict still comes from
   `accept_eval.py`.

   A `blocked` or `question` row may also carry the worker's `reason`: `approval`
   (a tool approval timed out) or `needs_human` (the worker says only a person
   can unblock it). No reason means the item moves on its own (a build, a
   service). Tell your workers to report `blocked` with `reason=approval` the
   moment a tool approval times out.

   **`needs_human` is the worker's claim, not a fact: check it.** A person is
   needed only for (a)-(e) in your rules; the conductor tail in your prompt
   sets the check. If none applies, decide it yourself: take the
   worker's recommendation (or the safest reversible default when it names
   none), record `action=decide`, `session_send` it to the worker with
   `steer: true`, and tell the
   person in one line what you decided. For example, a plain design choice
   (which of two layouts, which file holds a helper) is yours; a choice that
   deletes another contributor's branch is (c); a choice that needs a token
   only the person holds is (a).

## Step 2: asking the person

   When every open item waits on a person (`approval`, or a `needs_human` that
   passed that check), put the ask in front of the user on that turn and record
   it with `work_ask_record`: your patrol then holds, takes no turns and does not
   extend, and the goal popover shows it waiting on the user. Without a current
   ask record it does not hold. A worker's new report releases it, and so do your
   `decide` and `close` (they clear the ask); `goal` does not.

   **Whenever you relay an item's question to the person, load and call
   `work_ask_record` in that turn** (`item_id`, `what`, `why`,
   `options=[{label, outcome}]`, `pick`, `pick_why`). It is deferred, so load it
   first. `what` is what you need from them, `why` why only they can do it, each
   option says what choosing it leads to, and `pick` is the label you recommend,
   with its reason. Use the same labels as your `[OPTIONS:]` row. `decide` and `close` clear it.

## Large boards

This section holds only with the Runtime Fabric feature preview on. With it off,
`items`, `summary`, `settle`, `close_workers` and `retry_unbound` do not exist:
keep the per-item rules above.

Past about 30 items, a rule that costs one call or one read per item no longer
holds: 1000 items would be 1000 calls a cycle, and the compact read is cut at
about 30 to 40 rows when decisions are long (about 100 when items are short). Each per-item rule has one form that scales, and the rule
itself is unchanged:

| per-item rule | its form on a large board |
|---|---|
| dispatch each item | ONE `work_dispatch` with `items` and templates (Dispatch a round); split only past 1000 items a call |
| read the board every cycle | `work_ledger_read` `summary=true`: counts, `reconcile`, and only the items whose move is yours, `limit` rows a page; page with `after=<next_after>` only while you will act on the rows |
| verify each `done`, settle each answer | `accept_eval` `settle=true`, one call (not for a `done` that finished a step while its bar is a later step: settle records it as a fail, so check it by `item_id` and do not count it); read only its `not_settled` rows; call again while it names `not_evaluated` |
| close each finished worker | `settle=true` `close_workers=true`; leave it off for a worker you will bind to the next step of its own line |
| drift-read every worker | read only the workers the summary lists as `stale`, `silent` or `steer`, at most 10 a turn |
| a quiet wake checks every item | check the summary's listed items and its `reconcile` counts |
| read each item's events for a person's steer | the summary lists such an item with `steer` among its needs; read that item's events |
| report each item at round close | report counts by outcome, then only the items that failed, were abandoned or need the person |

**Nothing is lost silently.** Each patrol, check `reconcile`: `balanced` is
false when an item was created but is not on the board; `open_unbound` counts
items with no worker (a start that failed: its `decision` says why; send
`work_dispatch` `retry_unbound=true` with the same template, or close them);
`open_silent` counts workers that never reported and have no turn running or
queued; `open_starting` counts starts the gateway still has queued. Every open
item is working, starting, or listed.

The plan reviewer reads the plan and the template, never every item.

**Batch dispatch.** Pass `items`, one object of values per item, and write
`title`, `acceptance`, `seed` (and `session_title`) as templates with
`{{name}}` placeholders; a string that is only one placeholder keeps the value's
type, so a `pr` stays a number. Your context holds one template, not one seed
per item. The gateway creates every item at once and answers with counts and
only the items it could not create; it then opens, binds and seeds the sessions
one at a time, in that order, and writes a failed start on its item.
