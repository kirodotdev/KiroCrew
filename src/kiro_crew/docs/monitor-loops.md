# Monitor loops

A monitor loop keeps one conversation checking something on a schedule — a pull
request, a CI run, a ticket, a deployment — without you re-asking. Say "keep an
eye on this PR and tell me when it is review-ready" and the session wakes itself
on an interval, does the check, and only speaks up when there is something to
say.

The loop runs in **the same conversation**, not a new one. It carries the same
context, the same tools, and the same history, so it does not have to be
re-briefed each round. Each cycle appends a turn to that conversation.

## Starting and stopping one

Ask for it in words: "monitor", "keep checking", "babysit", "let me know when".
The agent arms the loop with the check instructions and an exit condition, then
ends its turn. You do not have to stay in the tab.

To stop it, say so — or use the dashboard control below.

## The 🎯 goal control

The composer carries a goal button (a target icon). It shows whether a loop is
active, which cycle it is on, and the countdown to the next wake. Open it to set
a goal, change the seconds between wakes, adjust the cycle cap, or stop the loop
yourself.

When the chat also holds a schedule its agent set with the `schedule` tool, the
control opens on a list instead: the chat's goal loop or pull request watch,
then each schedule. A watch on MCP events (`deliver: "events"`, below) takes
the loop's place in it only while no goal loop or other watch holds the chat;
when one does, find the watch with `list(kind: "subscriptions")` and end it
with `cancel` and its id.
Each row acts on itself only, with **More** holding the rest; Pause shows only
while the row is running:

| Row | Button | In **More** |
|---|---|---|
| Schedule | **Run now** while on and not running, **Resume** when paused | Pause, Stop and remove |
| Goal loop | **Run now** while active (it also releases an approval hold), **Resume** when stopped before its goal; none once finished | Pause, Edit, Stop and remove |
| Pull request watch | **Resume** when stopped and it can go on | Pause, Edit, Stop and remove |

A schedule has no Edit: to change its time or text, remove it and ask the agent
for a new one. **Stop and remove** asks you to confirm. While the chat holds
neither a loop nor a watch, the list has an **Add a wake-up** line that offers
both. An editor opened from the list has **All wake-ups**, which goes back to
it. A chat with no schedule keeps the views above: you type a goal in the
editor, and its **Add a wake-up** line offers the pull request watch. On a
phone the views open as a sheet at the bottom.

## Timing

The interval is the gap between wakes, and it is **deadline-preserving**: your
own messages defer a wake that comes due until your turn finishes, but they do
not restart the clock. A loop stays on schedule in a conversation you are
actively using. A loop whose time came while the computer was asleep runs within
about a minute of it waking.

A loop the agent arms that wakes on every interval (`gate=false`, or a loop
with nothing to observe) caps at **24** cycles by default; a gated loop that
watches a subject has no cycle cap by default, because a quiet cycle costs no
turn. The goal control's own field starts at `0`, so a loop you arm there is
unlimited unless you set a number. Either way the cap is a runaway backstop, not a finish line —
a loop that reaches its cap ran out of rope rather than completing. A loop
whose cycles are agent turns stops at its cap, and tells you, within two minutes
after its last turn ends; a work-ledger
watch whose items are still open is extended instead. A cap of `0`
is unlimited, which is worth asking for only when you genuinely want an
unbounded loop.

A separate runtime budget (awake time while the gateway runs; a restart counts
the time since `created_ts` on the wall clock) can bound running time instead of
cycles, which suits a loop whose turns are slow or whose interval is long. While
the gateway keeps running, the time a host spends asleep counts toward the budget
on Windows and not on Linux or macOS. A restart reads the time since the loop was
armed (`created_ts`) from the wall clock instead, so a sleep that came before the
restart counts in full on every platform. When the budget is spent the loop
deactivates and tells you. No budget can exceed the operator ceiling
`monitoring.max_runtime_secs` (default 7 days, maximum 30 days); raising it never
extends a deadline already set.

## The wake judge

A loop can carry a **wake judge**: two plain sentences saying what is worth
waking for and what is not. Before each cycle, what the watched targets produced
since the last one — a watched session's new assistant lines, a watched pull
request's state, comments and reviews — is read and answered against those sentences. A cycle the
judge calls quiet costs no turn; the session gets one short notice row instead.

The agent sets it with `judge` on `monitor_start` or `monitor_update`
(`wake_when`, `quiet_when`, and optional `targets`). `judge: false` turns the
judge off for that loop. `monitor_update` with
`judge: {"wake_when": "", "quiet_when": ""}` drops the loop's own criteria, so
it goes back to the built-in brief described below; an empty `judge: {}` means
the same, but some clients drop an empty object before it reaches the server.
A loop armed with `gate=false` is never screened, because its job is to act
while its subject is quiet.

The judge never ends a loop and never silences one for good: after a run of
quiet cycles one fires anyway, so a wrong answer costs a late turn, not a missed
one. The goal popover shows the criteria (**Judge: wake when …**) and the last
verdict.

A gated loop that names no criteria of its own is screened under a built-in
brief only once you grant the `nudge_evidence` scope on the Decisions card in
Settings. That scope covers a watched session's newest assistant messages, and a
pull request's state and checks with up to six of its newest comments and
reviews: the text of each, who wrote it and each review's verdict. They go to
the decision model, or to your model provider when that decides instead, so it
is off until you turn it on. A loop with criteria of its own does not wait for
that scope: without it, the same text goes to your model provider, which judges
the loop, unless the decision model is chosen to decide, until the loop stops or
drops its criteria. The scope you grant covers both destinations: if the judge
changes later, the text goes to the other one with no new question. With the
scope off, a loop with no criteria runs as a plain timer. A loop whose
instruction names no session and no pull request, such as a conductor's patrol,
gives the built-in brief nothing to read, so it runs as it does with the scope
off. The built-in brief also leaves out a named session that has been closed or
deleted and judges the loop on what is still open. Once a session the judge has
already read is closed, the next cycle still fires, because nothing that session
wrote since the last read can be read; later cycles leave it out. A loop whose
named sessions have all gone runs as it does with the scope off too. A session
that is still open but cannot be read on a cycle still makes that cycle fire.

A loop never switches its session to a cheaper model for a check. The judge is a
separate small call, not a turn of the loop's own session, and every cycle that
fires is an ordinary turn on the session's own model and effort. Switching the
session's model each cycle can drop the prompt cache, and a cheap turn that finds
work would need a second turn to hand it back, which can cost more than the
cheaper model saves. The judge reads only watched dashboard sessions and
github.com pull requests, so it does not screen a loop that watches anything
else, such as a ticket or a build outside a pull request. To make the judge's own
call cheaper, pick a model in **Model at your model provider**
(`decisions.nudge_wake.llm_model`), in the **Quiet check-ins: wake or skip**
panel of the Decisions card (Settings > Developer > Feature Previews). Empty, the
default, uses the background agent's model (`agent.role_models.background`).
[Letting a judge skip a quiet loop cycle](decisions.md#letting-a-judge-skip-a-quiet-loop-cycle)
says when that model answers.

## One at a time

A session holds one automation. Arming a new loop is refused while an active one
exists, so a second request does not silently replace the first. A loop the
system already stopped — an approval stall, a spent cap or budget, a finished
subject, a stand-down after repeated cycles that never got a model session
(`session_start_failures`), or a dashboard prompt loop's stand-down after
repeated failed cycles, which one cycle that hits a spent usage limit reaches at
once (`consecutive_failures`; a Slack loop or a structured pull-request watch
never stands down this way)
— is replaced by the new one; a loop you paused or stopped yourself is
preserved.

When a gated loop's watched pull request merges or closes, the session gets one
last turn that opens with the result (`[monitor finished] PR owner/repo#N merged
at <ts>, head <sha>. This is the last wake; …`), and the loop stops after it.
`monitor_update` on a loop that ended this way is refused; arm a new watch with
`monitor_start`.

Each stop is logged once at WARNING in `gateway.log` as an
`AutoNudge: … stopped — reason=…` line naming the reason, the cycles run and the
time it ran.

Loops survive a gateway restart.

## Watching a pull or merge request specifically

For a supported pull or merge request there is a cheaper path than a general
loop: a structured watch that probes the provider directly and wakes the session
**when a new revision needs action**, and once when a change that is still
pending finishes its checks green outside draft or, on GitHub, gets a comment,
or a review with text, from a person other than its author, a draft's included.
An unchanged, retrying, or finished probe, or any other pending one, costs no
agent turn at all. Ask to watch the change until it is review-ready and you get
this instead of a turn every interval. See
[Monitor a pull request](monitoring.md) for the provider and authentication
matrix.

You can ask what the current watch is doing, or stop it, at any time.

In a dashboard chat, on GitHub, the agent can also pass `deliver: "events"` to
`monitor_watch`. Then no loop is armed: the chat is subscribed to the pull
request on the gateway's own `kirocrew-watch` MCP server, and the gateway
applies the same watch rules to each check that server makes: it wakes the
chat with the wake instructions when the watch above would, and stops it when
the watch would. Its first check reads the pull request as it is now, so the
first read that succeeds stops a watch on one already merged or closed (with
`wake_on_terminal`, it wakes the chat once first). The answer to the call says
the watch stopped only when that read came back in time; otherwise it says the
watch is waiting for its first read. It needs
`mcp_gateway.event_subscriptions.enabled` and `mcp_gateway.enabled` on, an
inbox named in `channel_servers.wakes` (the local default does not count),
then a restart, and the GitHub CLI (`gh`) signed in (see
[Configuration](configuration.md)); otherwise the call is refused. A chat bound
to Slack, Discord or another channel is refused too: there, leave `deliver`
out.
It takes the same arguments and defaults as a watch without `deliver`, budgets
and `wake_on_terminal` included, except `also_wake_on`, which is refused with
it. Arming it again on the same pull request and interval with other settings
is refused while that watch still runs; once it has ended, a new arm with
other settings starts a new watch.

`monitor_start` takes the same `deliver: "events"` for a gated loop on ONE
github.com pull request, named in the message by its URL (or as `PR <number>`
when the session log names a single one). The Event service then runs the gated
loop's own rules on that pull request: it wakes the chat with your message only
when a tick needs you, charges the loop's cycles and budgets, and ends after the
last turn of a merged or closed pull request. While the watch is held for an
unanswered approval, a merge or close found then ends it with no last turn. It has the same needs and the same
dashboard-chat limit as the `monitor_watch` form, and it refuses `gate: false`,
`watch` and `banner`. `list(kind: "subscriptions")` shows it with its pull
request and whether it is typed or gated, and `cancel` with
its `evs_` id ends it. `monitor_inspect`, `monitor_update` and `monitor_stop`
reach either form of the watch too, while no other loop holds the chat; when
one does, they act on that loop and their answer names the watch.

## Where loops work

Dashboard chat, Slack threads, Discord DMs, and Webex. A loop bound to one of
those channels stays bound to it. Anywhere else — a cron job, a webhook session, a
subagent — the arm is refused with a note to use a schedule instead.

The structured pull-request watch above is narrower: it needs typed wake delivery,
which exists for dashboard, Slack and Discord only. Ask for it from a Webex
session and you get the general loop, not the cheap probe.

## Related docs

- [Subagents](subagents.md): parallel fan-out rather than repeated checks
- [Cron and scheduling](cron-and-scheduling.md): a schedule that starts a *fresh* session each time
- [Dashboard](dashboard.md): the composer and the side panel
