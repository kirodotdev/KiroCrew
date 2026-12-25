# Remote dispatch (preview)

Read this only while `work_ledger.remote_dispatch` is on: the `crew` and
`work_item` arguments of the session tools exist only then and point here.
With it off, none of this applies and the gateway refuses `crew=`
(`remote_dispatch_disabled`).

With it on, you can put a leaf item's worker on a connected crew (another
machine). The session lives there, shows in that crew's sidebar group, and runs
under that crew's own approvals and credentials. The crew must have the switch
on too; a different version only warns, and a call that crew does not know
fails `crew_peer_incompatible` naming both versions. `agent.session_control` must be on
here, as for every session tool.

**Remote workers are visible sessions.** Dispatch a worker on another machine as
its own session there, never as hidden subagents of a session on that machine.
Only a visible session can be read, steered, stopped and patrolled. A hidden
subagent has no item to report on, so its work never reaches the ledger.

**Conductor mode owner turns only.** Every `crew=` call, and every placed create,
is admitted only in a turn the owner typed in their own persistent conductor mode
chat. Anything else is refused (`not_user_turn`, `owner_only`, `conductor_mode_only`,
`crew_owner_unverifiable`, `crew_caller_is_worker` and others): a plain chat on
any other agent, a patrol wake, a `session_send` turn, a cron, and a conductor
another session created. `work_ledger_read` and
`action=decide` need no owner turn.

**So on a patrol wake** you may read, verify, `accept`, `close` and `decide` a
remote item, but not `session_send`, `session_read_message`, `session_stop` or
`session_close` it. A `decide` reaches the worker's crew, but an idle worker
reads it only at its next `work_brief`; nothing wakes it. When a remote worker
needs a message, record the `decide`, tell the user, and send it in the next
owner turn. Skip a remote item in the patrol drift check for the same reason.

**Dispatch a remote item** (`work_dispatch` is local only). Call `crew_list`
first (read-only): it shows each registered crew's id, state, version match,
headroom, `open_workers`, tags, agent and model names, its default model (the
model a worker you start with no `agent` and no `model` runs on, and its
fallback), and the names of its user's own skills and MCP servers. `logins: true` also shows each crew's login
states (`gh`, `glab`, `az`: valid, expired or unknown), as `requires.logins`
reads them, and `mcp: true` whether each MCP server connects (connected, failed
or unknown); both are slower, because each crew checks first. Before you
dispatch work that needs a skill or an MCP server, pick a crew that lists it.
It is a snapshot; the crew's own gate still decides.

1. `work_ledger_record` `action=create`, as for a local item.
2. `session_create` with `work_item=<item_id>`, `title` and
   `agent="kirocrew-worker"`, `agent_kind="template"` (optionally `model`). A
   crew create refuses `folder`. The session is created already bound, so **skip
   `bind`**. Name a crew with `crew=`, or omit it and the hub picks the
   connected crew with the most headroom after its own reservations; the reply
   then says which crew, and you pass that crew's id as `crew=` on every later
   call. When the work needs a login or a kind of machine, add
   `requires={"logins": ["gh"], "tags": ["gpu"]}`: placement skips crews that
   lack any of it, and a named crew is checked.
3. `session_send` the seed with `crew=` and the returned key as `target`. The
   worker is on another machine and cannot see your checkout: the seed names
   the repo URL and the branch to push.

The crew create reply ends with `patrol=` like a local `bind`: the hub arms
your default work-ledger patrol when you have no active loop. When it says no
patrol runs, arm `monitor_start` with `watch="work-ledger"` before you end the
turn, or nothing pulls the worker's reports; after `refused (user-stopped)` arm
nothing, because that loop was stopped and is kept.

**No room.** A named crew short on memory, CPU or disk answers `crew_busy` and
creates nothing. With no `crew=`, placement skips crews that are busy,
unreachable, on another version or have the switch off, and answers
`crew_none_available` when none admits the item. With `requires`, a refusal
`crew_requirements_unmet` names what each crew lacked (`login gh (expired)`,
`tag gpu`): tell the user which crew to sign in or tag rather than retrying.
A crew named `could not be checked` is not a sign-in or tag fix: retry once in
a later owner turn (`crew_list` shows that crew's state).
A crew that already holds a session for this item (an earlier create whose reply was lost) is skipped and named under `skipped`; that leftover session stays on the crew, so tell the user to close it there.
A login named `still checking` is not a missing sign-in: retry once in a later
owner turn. Either way the item stays open
and unbound, and nothing falls back to this machine. Retry in a later owner
turn; if it keeps failing, or a create is refused `crew_peer_lacks_work_items`,
tell the user instead of retrying.

**Driving it.** `session_send`, `session_read_message`, `session_stop` and
`session_close` take the same `crew=` and reach only a crew session you created
or one an open item of yours is bound to. A session you opened without
`work_item=` is yours to drive only until this gateway restarts or you close
it; after a restart it is refused `crew_target_not_dispatched`, and nothing can
bind it to an item afterwards. One bound to an open item of yours stays
drivable across restarts while that item is open, so dispatch work you will
drive for long with `work_item=`. A session lost that way can still be used and
closed by the person from that crew's own window. Closing a remote item ends its
worker's Trust and records its session as pending close (`close_pending` on
the row). In an owner turn the session is closed for you once its crew is
connected. On a patrol wake it is closed only once its worker is idle and
reported `done`; otherwise `session_close(crew=)` it in the next owner turn.
`session_read_message(crew=)` takes `since` like the local read: pass the
`next_since` it returned to get only what is new. A
`decide` whose forward fails says it "did NOT reach the worker's crew"; record
it again to retry. A remote row adds `worker_instance_id`, `crew_state`,
`crew_down_since`, `pending_approval`, `remote_error` and
`remote_reports_skipped`.

**Reports reach you by a pull.** The hub pulls every report the worker filed
since the last pull from each open remote item's crew, in order, and files each
as an ordinary report, so
`accept_eval.py`, `accept` and `close` work as for a local item, with one
exception: `accept_eval` reading your ledger (no `items` document) does not
judge a `file` or `git_commit` bar of an item bound to a crew, or unbound with
a last report a crew filed (`received_at`) and a crew as its newest retired
binding, because its path may be on a crew's machine and this hub can only
check its own disk. It lists that item under `skipped`, with a reason
naming the crew:
read what the worker did on that crew (`session_read_message(crew=)`, in an
owner turn) and record the verdict yourself, or give the item a bar this hub
can check, such as `pr_checks`, and run `accept_eval` again. A document you hand the
evaluator yourself has no row to say the item is remote, so leave such an
item out of it. Your
work-ledger patrol pulls once per tick, before it reads the ledger, with no
model turn, so a remote `done`, `blocked`, `question` or `reply` wakes you at
the next tick like a local one; a `work_ledger_read` pulls too. Nothing pulls
between ticks and the worker never writes back to this hub, so keep the patrol running while a remote item is open. A lost
crew's retire is also checked only on a pull, so it can land up to two patrol
intervals late. Each pull reads each crew once and is best effort (a read takes at
most 32 items in about 6 seconds), and a row whose pull failed keeps its last
state until the next pull files what it missed. A worker on a crew that went away reads not running once its last pull is old, so its row goes stale like a quiet local worker. Quiet and stale time count from when this hub filed the report, not the crew's clock. `remote_reports_skipped` counts
places in the worker's reports the hub could not file (a report it can never
file, or a worker log that rolled past the last pull); above 0, read the
worker's session for what you missed. A remote worker's `deliverables` reach the
item on the pull that files its report and wake you as a local worker's do. A path row that carries
`worker_instance_id` is a file on that crew's machine, not this one: tell the
person which crew holds it and the path. A path row without it is on this
machine. Hand a link over as it is. When you leave Trust, a remote worker's grant ends only at the next pull; with no patrol running it lasts until it expires (default 6 h) or the session closes.

**Follow-ups use `reply`.** To ask a finished worker something, keep its item
open, `session_send` the question with `steer: true` in an owner turn, and tell it to answer with
`work_report status=reply`. A `reply` wakes you once pulled and claims nothing,
so it needs no acceptance: relay its summary to the worker that asked. A
`reply` replaces the item's status like any report, so verify a `done` before
you send its worker a follow-up.

**A lost crew.** When an item's crew has been seen down longer than
`work_ledger.remote_dispatch_retire_minutes` (default 30), the next pull
retires that binding: the item is open and unbound again, the row shows
`redispatch_due` and `retired_crews`, and any later report from the retired
worker is ignored, `done` included. The clock counts only while this hub is
running and sees the crew down, so a restart starts it again. Redispatch in an
owner turn with `session_create(work_item=)` and no `crew=`: placement skips
retired crews, and its reply names the old worker's `previous_branch` when that
worker reported one. Seed the new worker to start from that branch, if any, and
push a NEW one. An explicit `crew=` create may still name a retired crew and
returns no branch. The retired session can only be closed. Once its crew is
back, a pull closes it, and retries a failed close later; the row's
`close_pending` counts the ones still open. To close one now,
`session_close(crew=)` it in an owner turn. An item keeps at most 8 retired sessions not yet closed; a
retire past that is refused `retired_history_full` and the binding stays.

**A stuck or wrong crew.** When a crew worker reports `blocked` on a login, or
the crew lacks a tool or account the item needs, the item can move to another
crew: `work_ledger_record action=retire item_id=<id> reason=login_blocked` (or
`reason=wrong_crew`), then redispatch as above. Retire closes the live worker,
so it needs a turn the owner sent, as `session_close(crew=)` does. On a wake
turn it is refused `crew_owner_unverifiable` and nothing changes: leave the item
and tell the owner, who retires it from their own turn. The retire keeps the
item, its history and the worker's last branch, closes the old session once its
crew is connected, and placement skips that crew. A locally bound item is
refused `retire_not_remote`.
