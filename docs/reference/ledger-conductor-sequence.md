# Ledger-conductor dispatch sequence

**Local page, not a mirror.** This file is Kiro Crew's own documentation and has no upstream source, so a re-fetch of the `kiro-cli/` mirror must leave it alone. It is marked as a named exception in [the Reference index](README.md).

This page traces one work item from the moment a conductor mints it to the moment it is closed, end to end. It extends the shorter "Binding lifecycle" diagram in [the work-ledger RFC](../request-for-change/rfc-conductor-work-ledger.md) past the first report, through acceptance promotion, evaluation, and the terminal write. Every action name and every status value below is taken from the tool surface in `src/kiro_crew/mcp_work_tool_list.py` (the catalogue the server lists; its handlers are in `src/kiro_crew/mcp_work.py`) and the routes in `src/kiro_crew/dashboard/handlers/work_ledger.py` and its `work_ledger_<role>.py` owners.

The two halves of the surface never overlap. A conductor writes with `work_ledger_record`, reads with `work_ledger_read`, and rebuilds a damaged ledger from the crew log with `work_ledger_rebuild`; a worker reads with `work_brief` and writes with `work_report`. Which half answers a call is resolved from the caller's own session identity, so a worker has no parameter naming its item, its conductor, or itself.

## Sequence

```mermaid
sequenceDiagram
    participant U as User
    participant C as Conductor
    participant L as WorkLedger
    participant W as WorkerSession
    participant E as accept_eval

    U->>C: a goal
    C->>L: work_ledger_record action=goal (goal, round)
    C->>L: work_ledger_record action=create (title, acceptance)
    L-->>C: item_id

    C->>W: session_create (title, folder, agent)
    W-->>C: worker session key
    C->>L: work_ledger_record action=bind (item_id, worker_session_key)
    C->>W: session_send (seed prompt)

    W->>L: work_brief
    L-->>W: title, acceptance, round, decision, own last status

    W->>L: work_report status=progress (summary)
    Note over W,L: progress is informational — it wakes nobody unless it names deliverables

    opt the conductor's own decision is needed
        W->>L: work_report status=question (summary)
        C->>L: work_ledger_read
        L-->>C: items, events, accept_batch
        C->>L: work_ledger_record action=decide (item_id, decision)
        W->>L: work_brief
        L-->>W: decision
    end

    opt an external dependency stopped the work
        W->>L: work_report status=blocked (summary)
    end

    W->>L: work_report status=done (summary, artifacts, pr)
    Note over W,L: done is a CLAIM — nothing on the worker half writes a verdict

    C->>L: work_ledger_read
    L-->>C: the claimed pr, and accept_batch built from acceptance alone
    C->>L: work_ledger_record action=accept (item_id, acceptance with the real pr)
    L-->>C: the bar now names the checked pull request

    C->>E: accept_eval over the promoted acceptance (no arguments: the done items' bars are read from the ledger)
    E-->>C: pass / fail / pending / refused / error

    alt verdict=pass
        C->>L: work_ledger_record action=close (item_id, state=accepted, verdict=pass)
        Note over C,L: one call, two writes in order: the verdict, then the close
    else verdict=fail and the work is over
        C->>L: work_ledger_record action=close (item_id, state=rejected, verdict=fail, fails, decision)
    else verdict=fail and the worker retries
        C->>L: work_ledger_record action=verdict (item_id, verdict, fails)
        C->>L: work_ledger_record action=decide (item_id, decision)
        W->>L: work_brief
    else any other verdict
        C->>L: work_ledger_record action=verdict (item_id, verdict)
    end

    C->>U: the outcome
```

## Legend

`work_ledger_record` takes exactly one `action` per call, and the seven above are `goal`, `create`, `bind`, `decide`, `accept`, `verdict`, and `close`; with `work_ledger.remote_dispatch` on, an eighth, `retire`, moves a crew-bound item off its crew, from a turn the owner sent only.

**`work_ask_record` records what an item needs from the person.** When the conductor relays an item's question to the person, it loads and calls this deferred tool in the same turn to record what it needs, why only they can do it, each option with what it leads to, and its pick with the reason. The store stamps `written_at`; `decide` and `close` clear the record. The event kind is `ask`, never `decision`, so recording why a question waits never reads as its answer. The Board's Needs your input shows the record as written; the warm welcome lists the item by its `what`.

`work_report` takes exactly one `status`, and the four are `progress`, `blocked`, `question`, and `done`; with `work_ledger.remote_dispatch` on, a fifth, `reply`, answers a follow-up the conductor sent and claims nothing finished. `blocked` and `question` differ by who must act: `blocked` names an external dependency, `question` needs the conductor's own decision. A report of any status may also name `deliverables`, up to 10 absolute paths or http(s) URLs of files the person asked for; a report that names any wakes the conductor, `progress` included, and the rows stay on the item for `work_ledger_read`.

**`done` is a claim.** A worker calling `work_report status=done` says it believes the acceptance condition is met and puts its evidence in `artifacts` and `pr`. It has no parameter that writes a verdict, a state, or an acceptance condition.

**`verdict` is the evaluator's answer.** It carries `accept_eval.py`'s own five values — `pass`, `fail`, `pending`, `refused`, `error` — recorded under the conductor's key after the script ran. A claim and a verdict are therefore two different facts about the same item, and both are stored. The `accept_eval` tool, called with no arguments, evaluates only the items whose worker reported `done`, each against the bar stored on the ledger, and returns the worker's report (`reported`), the `fails` so far and the worker's session key beside each answer.

**A `close` may carry the `verdict` it rests on.** The tool then sends the `verdict` write and the `close` write in that order, and does not close when the verdict write is refused. It is one call for the conductor and still two events on the item.

**`accept` is why a `pr` claim is not self-serving.** `accept_batch` is composed from each item's stored `acceptance` alone and deliberately ignores whatever `pr` a worker reported, so a worker cannot point the bar at someone else's green pull request. Promoting the number into the bar is a separate conductor write, made after the conductor has read and checked it, and it refuses to clear the bar rather than accepting an empty condition. It also clears the item's earlier verdict, so `close state=accepted` waits for a pass on the new bar.

**`verdict` and `state` answer different questions.** `verdict` is the evaluator's reading; `state` is the conductor's disposition, written by `close` as `accepted`, `rejected`, or `abandoned`. An item can hold `verdict: fail` and stay open while the worker retries.

**The bind precedes the seed.** A worker that runs before its binding exists reads `not_bound`, takes it as having no item and reports nothing, so `action=bind` is sent before `session_send`. A bound item with no session is visible and recoverable; an unbound running worker is neither.

**Every item write appends exactly one event.** There is no way to change an item field without also appending a line to the item's event log, which is what lets a conductor read history rather than infer it from a transcript.
