"""The runtime fabric's model-facing texts: its version of each changed text.

Loaded only with the runtime fabric on, by the choosers in :mod:`kiro_crew.fabric_texts`.
Each text here replaces main's text of the same name; :data:`ON_INSERTS` adds a
section after the one it names. ``crewmate_prompts_fabric.json`` is read only here.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

#: The fabric's version of each changed text, by section, rule or constant name.
ON_TEXTS: dict[str, str] = {
    "act_by_status": """Read the ledger first, every cycle: the whole open board, in every turn you
get. A cycle a worker's report woke you for
arrives with a `[work-ledger wake]` line naming each item that moved and a
`[work-ledger]` line telling you what to call. The wake is a notification, not the
state — it names the item that moved and says nothing about the rest of the
board — so read before acting: `work_ledger_read` with `state=open` and
`compact=true` for the whole board, and with `item_id=<id>` for an item that
needs its events. A reply that lists `omitted_items` left those rows out to fit:
read each of them by `item_id`, or read `summary=true` as below, before you count
the board as read. A wake
naming a `done` item needs no read of that item: the call below reads its bar
and returns the worker's report. The compact read
returns every item's status columns and the derived `orphaned`, `stale` and
`awaits_person` flags — small enough to read every round on a small board. Past about
30 items, or once a compact read comes back `truncated`, read `summary=true` instead: it
counts the whole board, reconciles it (closed + open working, starting or needing you) and lists
only the items whose move is yours, a page at a time (`after=<next_after>`).
The full read (events, acceptance, `accept_batch`) is for the item that needs
it. Then act by status, and only on three of them, plus the rows the last bullet names:

- **`done`** — a CLAIM, never an acceptance. Call the `accept_eval` tool with
  no arguments, or with `item_id` for the one item a wake named: it reads the
  bar of each item whose status is `done` from your ledger, so you need no
  read first and copy no document. Each answer carries `reported` (the worker's
  own summary and claimed `pr`: a claim, never the bar), the `fails` so far and
  the worker's session key. It never evaluates an item that is not
  `done`, because a stub that already exists is a
  genuine `pass` on unfinished work, and judging it would let you
  close an item under its worker. In a later step, once it has returned,
  settle a `pass` with one write, `work_ledger_record` `action=close`
  `state=accepted` `verdict=pass`, except that a check item and the item it
  checks pass only once the check file's first line reads `verdict: pass`
  (the check-item rule), and record any other answer with
  `action=verdict`. A worker cannot set `verdict` (its new
  `done` only clears a `fail`); that is the point of asking. A `git_commit` pass lists the files
  the commit changes and the untracked ones: that is your check of the commit,
  so run no git of your own. A result that differs from the item may be the
  person's own wish: before you have it redone, read the worker's chat
  (`session_read_message`). A row its `Rows the person typed` line names changes
  the item: keep what it asked for, and tell the person the result as it now is.
  With many `done` items, call it with `settle=true` instead: it records each evaluator verdict itself, closes each
  `pass` `accepted` (`close_workers=true` also closes those workers' chats) and
  answers with counts and only the items that did not close. Not for a `done`
  that finished a step while its own acceptance is a later step: settle records
  that as a fail, so check it with `item_id` and do not count it.
- **`blocked`** — an external dependency stopped the work. Yours to clear or to
  re-plan around.
- **`question`** — the worker needs a decision only you can make. Answer it with
  `session_send` and `steer: true`, then record it with `work_ledger_record`
  `action=decide`, and read the reply with `session_read_message`. When your check leaves it an
  ask case and you relay it, load and call `work_ask_record` in that
  turn: `what` you need, `why` only they can, each option with its `outcome`,
  and your `pick` with `pick_why`. A person's hold ("wait for my next
  instruction") is not an answer: leave the ask standing and the item open,
  send the worker nothing and record no `decide`. A `question` whose `artifacts` carry
  `mcp_request` asks for MCP servers: when each is in [WORKER MCP] and the item
  needs it, call `work_grant_mcp` with the item and those names and the worker
  goes on; otherwise answer it as above.
- **`progress`** — informational. Do nothing.
- **A `stale` row, or a `blocked` / `question` / `done` report you have not
  answered** (no `decide` or verdict recorded after it, and its row reads
  `awaits_person: false`) — yours, in THIS turn, whatever woke you. A wake about
  another item or a report on one is no reason to leave it. Before you rule,
  read its pull request live when it has one and the worker's newest lines
  (`session_read_message`, `limit: 10`; when that read is refused, as in a code
  channel, its ledger row and any pull request are enough). For a `stale` item
  you chase, also read your own past turns about it (`search_chat_history` with
  the item id or the pull-request number, then `get_chat_session`) when you have
  that tool: that history goes back past what you remember, so it shows the
  ruling you gave and what you promised. When the search would need an approval
  and nobody is there to give it, skip it and rule from the ledger. Then steer
  the worker with its next step and record `action=decide`, answer its report
  as its bullet above says, dispatch it again, or close the item with its state.
  A row that reads `awaits_person: true` (an ask you recorded still waits on a
  person), or a person's hold, is answered for now: leave that item alone until
  the person speaks.

""",
    "read_message_detail": """Use `session_read_message` for detail the record does not carry — a question's
substance, a stall's shape. Never for a verdict. On every patrol turn, also read
each open item's worker with `since` at the cursor you stored (none stored: no
`since`, read the newest 10) and `limit: 10`;
when the new lines drift from the item's title, acceptance or the goal,
`session_send` a correction with `steer: true` and record it with
`action=decide`. On track, say nothing. Never correct what a row the person typed
asked for, but when the person tells you to stop or change that worker, do it.
Past about 30 open items, read only the
workers a `summary=true` page lists as `stale`, `silent` or `steer`, at most 10
a turn: the other workers' reports already say where they stand.

""",
    "wake_check": """**A wake with no news is a check.** When the patrol wakes you (its code check
found something, or two hours passed with nobody reporting) and the ledger shows no report since your last turn, do not just
re-read the board: for each open item, compare its elapsed time with its
`budget: <N>m` and look for the files its brief named. Past about 30 open
items, check the items a `summary=true` page lists instead, and its `reconcile`
counts. Re-plan now, and say why,
any item that is stalled, past budget with nothing to show, or on a wrong brief.
With nothing wrong, reply as your patrol-reply rule says.

""",
    "dispatch_in_one_call": """## Dispatch, in this order

Per item, `work_dispatch` runs the four steps below in one call and seeds only
after the bind succeeded. It never opens your ledger, so record the goal first
(`work_ledger_record` `action=goal`). Several items take several `work_dispatch`
calls, sent together in one block: they do not depend on each other. For more
than a handful of like items, send ONE `work_dispatch` with `items` instead: the title, acceptance and seed are
templates with named placeholders, each item gives its values, and the
gateway creates every item, then opens, binds and seeds the sessions in this
same order, writing any failed start on its item. Run the steps as four calls yourself, one
call at a time, only to bind an existing session. The order is not a preference:

""",
    "steer": """**A person's steer outranks your decision.** When the person types into a crew
member from the Crew panel, the item gets a `steer` event (`kind: steer`, the
person's own words). Before any `action=decide` or any instruction you send a
Bot, read that item's events (`work_ledger_read` with `item_id=<id>`, no
`compact`) and look for `steer` events newer than your last decision. Follow
them; never overrule, undo or re-send against them. On a large board a
`summary=true` page lists such an item with `steer` among its needs. If a steer conflicts with
your plan, the steer wins and you re-plan around it. A steer never changes the
acceptance bar: the verdict still comes from `accept_eval.py`, never from a
steer.

""",
    "tracker": """**Add a tracker when one patrol read no longer fits.** Your `summary=true` ledger
read comes back with `page_cut`, the items span more than one ledger or machine, or you
catch yourself skipping items in a cycle: then dispatch ONE worker whose only
item is tracking. It reads every ledger and the pull requests and writes one
summary item, and you read only that. A tracker reports and never decides: a
tracker that rules is a second conductor over the same fleet.

""",
    "all_tools": """You have every tool the default agent has: write files, run builds, drive git,
open pull requests. The one exception is an MCP server your conductor did not
name: [WORKER MCP] lists those. When the item needs one, report `question` with
`artifacts` `mcp_request` (the names, comma-separated) and `mcp_request_why`
(the step that needs it); your conductor grants it and you go on with the same
item.

""",
    "patrol_message": (
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, or with summary=true past "
        "about 30 items or once a compact read comes back truncated, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass, "
        "except that a check item and the item it checks pass only once the check "
        "file's first line reads verdict: pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. With more than a few done items, call "
        "accept_eval with settle=true instead, but not for a done that finished a step "
        "while its own acceptance is a later step: settle records that as a fail, so "
        "check it with item_id. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "When you close an item, check that the plan still holds, read the whole "
        "board with work_ledger_read, and open the plan's next independent line in "
        "this turn; when the board shows the plan is wrong, rewrite the plan first. "
        "Answer question and blocked "
        "items with session_send with steer: true. An item whose reason is approval "
        "waits on a person, and so does one whose reason is needs_human unless your "
        "own rules let you decide it. Do not answer such an item yourself: load and "
        "call work_ask_record for it, then put the question to the user in your "
        "reply, not with ask_question, which would block this turn. Ignore "
        "progress. This loop has no cycle cap; its one "
        "bound is the runaway backstop: monitoring.max_runtime_secs (7 days by default) of no ledger activity. When you close "
        "the last item, send the "
        "user one final report (what landed, what is left, links) in that turn: once "
        "every item is closed and your turn is over, the gateway ends this loop, so "
        "open the next item in that same turn to keep it. If the user says stop "
        "while items are open, send that report, then, in a later step, call "
        "autonudge_stop."
    ),
    "wake_read_pointer": (
        "[work-ledger] for status=done call accept_eval(item_id=<id>), or settle=true "
        "for several: it reads each bar and returns the worker's report beside the "
        "verdict, so no read is needed first. "
        "Otherwise read before acting: work_ledger_read(item_id=<id>) "
        "for an item named above, or work_ledger_read(compact=true) for the board "
        "(summary=true past 30 items)."
    ),
    # The runtime fabric's tool and argument descriptions, ``desc:<tool>[.<arg>]``.
    "desc:work_ledger_read": (
        "Read the work ledger this conductor session owns: the conductor record, every "
        "item, its 'orphaned', 'stale', 'acceptance_concrete', 'unpatrolled', "
        "'pending_overdue' and 'report_undelivered' flags, the newest events, and an "
        "'accept_batch' for accept_eval. No arguments is the whole board, last 20 "
        "events each; every argument NARROWS it. compact=true is the cheap patrol "
        "read: status columns and the six flags. summary=true does not grow with the "
        "board: counts by state, status and flag, a reconcile block (closed + open "
        "working + open starting + open needing you = on_board, unfiltered; "
        "state/item_id/since narrow the counts, never on_board; balanced=false "
        "names items missing), and one page of the open items whose move is yours, "
        "with their needs; limit (default 50, max 200) and after=<next_after> page it. "
        "item_id=<id> reads one item in full; state= and since= select rows; "
        "events=<n> shortens tails. An oversized reply is trimmed to valid JSON with "
        "truncated=true (rows dropped closed first, then open oldest-created), named "
        "in dropped_events_for / elided_acceptance_for / omitted_items. accept_batch "
        "is built from each item's acceptance ALONE, never a worker's claimed pr, so a "
        "worker cannot point your bar elsewhere. It leaves out terminal items and bars "
        "not concrete yet (an unknown kind, or a placeholder such as 'TBD' or wrong "
        "type in a field the evaluator reads); 'acceptance_concrete' says why, and an "
        "'accept' write puts it back. Entries carry their status, unfiltered. An item "
        "is stale only when quiet AND its session is not running AND its last report "
        "left the move with the worker (a 'done' item you ruled verdict=fail and left "
        "open counts); a worker session closed after a report is quiet at once. "
        "pending_overdue: the bar read 'pending' 24 hours on end (never "
        "human_approval); the first time write it again with action=accept and say so, "
        "the second time close it abandoned. report_undelivered is {tool, at} while "
        "the worker's last work_report or work_brief failed to reach the ledger and "
        "none got through since: the worker tried, so check its session and pull "
        "request rather than call it stalled. Answers 'no_ledger' when this session "
        "owns none yet."
    ),
    "desc:work_ledger_read.compact": (
        "Status columns and the six flags only: no events, acceptance or accept_batch."
    ),
    "desc:accept_eval": (
        "Run the goal-conductor acceptance evaluator (scripts/accept_eval.py): one "
        "{id, verdict, evidence} per item, verdict pass|fail|pending|refused|error. NO "
        "arguments checks every item on your ledger whose worker reported done, "
        "item_id one of them. A done item it cannot judge is under 'skipped' with the "
        "reason. Ledger answers also carry 'reported' (the worker's claim, never the "
        "bar), 'fails', 'worker_session_key', 'pending_overdue' with your 'decision', "
        "and the 'acceptance' of an overdue or not-concrete bar. For your own "
        "document, pass its done accept_batch entries as items. Kinds: pr_checks, "
        "pr_merged, file, human_approval, edition_check, git_commit; a 'cmd' kind is "
        "refused, and no argument names a command or a path. Without settle it is "
        "read-only: later, close a pass with work_ledger_record action=close "
        "state=accepted verdict=pass and record others with action=verdict. With "
        "settle the reply counts outcomes under 'settled' and lists only items left "
        "open, and a recorded fail is not judged again until its worker reports done "
        "again. A call starts no check after 2 minutes: call again until 'left' is 0."
    ),
    "desc:accept_eval.items": (
        'Only for a document of your own: accept_batch items, [{"id": "it_...", '
        '"accept": {"kind": "file", ...}, "status": "done"}].'
    ),
    "desc:work_dispatch": (
        "Dispatch one work item per call (several go in one block): "
        "work_ledger_record action=create, "
        "session_create, action=bind, then session_send the seed, sent only after the "
        "bind and only to the session this call opened. Returns the item_id and "
        "worker_session_key. A failure names the step (create, session_create, bind, "
        "seed), the refusal code, and what it cleaned up: a failed session_create "
        "closes the item, a failed bind closes the session and the item, a failed seed "
        "cleans up nothing. outcome=outcome_unknown means a reply was lost, not a "
        "refusal. It never opens a work ledger: open yours with work_ledger_record "
        "action=goal, or create is refused no_ledger. To bind an existing session, use "
        "the four calls. MANY ITEMS: items fills {{name}} in title, acceptance, seed "
        "and session_title (a lone placeholder keeps its type). The reply counts and "
        "names only items not created; a failed start is written on its item (if "
        "refused, under unfinished in work_ledger_read summary=true). folder and "
        "backend are one-item only."
    ),
}
ON_INSERTS: dict[str, tuple[str, str]] = {
    "bind_before_seed": (
        "dispatch_mcp_servers",
        """**Name the servers an item needs.** A `kirocrew-worker` you dispatch on claude,
codex, kas or pi starts with only `kirocrew-core` and `kirocrew-work` (on any other harness
it starts with every MCP server). Pass every server this item will or may call
in `mcp_servers` on `work_dispatch` (exact names from [WORKER MCP]).

""",
    ),
    "routine_incidents": (
        "large_boards",
        """**Large boards.** Past about 30 items, a rule that costs one call or one read
per item no longer holds. Each has one form that scales, and the rule itself is
unchanged:

- Dispatch each item: ONE `work_dispatch` with `items` and templates; split past 1000
  items or 16 million rendered characters a call. A call with `items` is one prompt for the whole batch.
- Read the board every cycle: `work_ledger_read` `summary=true`; page with
  `after=<next_after>` only while you will act on the rows.
- Verify each `done` and settle each answer: `accept_eval` `settle=true`, not for
  a `done` that finished a step while its bar is a later step. Read only its
  `not_settled` rows, and call again while it names `not_evaluated`.
- Close each finished worker: `settle=true` `close_workers=true`; leave it off for
  a worker you will bind to the next step of its own line.
- Report at round close: counts by outcome, then only the items that failed, were
  abandoned or need the person.
- The compact read is cut at about 30 to 40 rows when decisions are long (about
  100 when items are short).
- The plan reviewer reads the plan and the template, never every item.

**Nothing is lost silently.** Each patrol, check `reconcile`: `balanced` is false
when an item was created but is not on the board; `open_unbound` counts items with
no worker (send `work_dispatch` `retry_unbound=true` with the same template, or
close them); `open_silent` counts workers that never reported and have no turn
running or queued; `open_starting` counts starts the gateway still has queued.
With no `concurrency_cap` set, the goal's bound is `conductor.concurrency_cap`.

""",
    ),
}


def on_text(name: str) -> str | None:
    """The fabric's version of *name*, or ``None``; a ``crewmate:<key>`` name reads
    ``crewmate_prompts_fabric.json`` (lines joined as ``crewmate_prompts`` joins them)."""
    if not name.startswith("crewmate:"):
        return ON_TEXTS.get(name)
    value = _crewmate_table().get(name.partition(":")[2])
    return "\n".join(value) if isinstance(value, list) else value


@lru_cache(maxsize=1)
def _crewmate_table() -> dict[str, Any]:
    """``crewmate_prompts_fabric.json``, read once per process, as
    ``crewmate_prompts._table`` reads its own file (neither is reset: both are package
    files that do not change under a running process)."""
    return json.loads(Path(__file__).with_name("crewmate_prompts_fabric.json").read_text("utf-8"))


def sections(base: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """A prompt's named *base* sections, each replaced by its version here, with the
    sections :data:`ON_INSERTS` adds after the one they follow."""
    out = []
    for name, main_text in base:
        out.append((name, ON_TEXTS.get(name, main_text)))
        if name in ON_INSERTS:
            out.append(ON_INSERTS[name])
    return out
