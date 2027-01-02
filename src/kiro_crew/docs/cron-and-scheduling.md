# Cron Jobs & Scheduling

Kiro Crew can run tasks on a schedule — recurring checks, daily briefings, periodic monitoring, or one-shot reminders.

## Creating Cron Jobs

### Via Chat (Natural Language)

Just ask naturally:
- "Check my pipeline health every 30 minutes"
- "Remind me to review CRs every day at 9am"
- "Run a status check every 5 minutes"
- "Send me a briefing tomorrow at 8am"
- "Check that the build log has no errors every hour. Schedule this as a script job" (runs a Python script without the model; see [Script and Command Crons](#script-and-command-crons))

Kiro Crew uses the `cron_add` MCP tool to create the job.

### Via Dashboard

Schedule page → fill in the form:
- **Name**: descriptive label
- **Message**: the prompt the agent will execute
- **Schedule**: interval in seconds, or cron expression
- **Agent**: optionally pick a specific agent for this job

### Via CLI

```bash
kirocrew cron add "pipeline-check" "check pipeline health" --every 1800
kirocrew cron add "weekday-9am" "check tickets" --cron "0 9 * * MON-FRI" --approval-mode trust
kirocrew cron add "reminder" "call the vet" --at "tomorrow 9am"          # one-shot, deletes itself after firing
kirocrew cron add "version-check" "" --every 3600 \
  --script ~/.kiro/crew/crons/check.py:run --no-persistent-session --minimal-context   # zero-token script job
kirocrew cron add "board" "" --every 1800 --script ~/.kiro/crew/crons/board.py:run \
  --agent <bot-name> --no-persistent-session --minimal-context   # script job bound to a Bot
kirocrew cron add "disk" "" --every 600 --command "df -h /" --timeout 30 --timeout-secs 60  # zero-token command job
kirocrew cron add "digest" "summarize the news" --every 86400 --folder "Veille"  # filed in a Schedule-page folder
kirocrew cron update <job-id> --name "new name" --message "new prompt" --approval-mode trust
kirocrew cron update <job-id> --folder "Reports"   # move to a folder; --folder= moves it out
kirocrew cron update <job-id> --model <id> --timezone America/New_York --no-persistent-session --minimal-context
kirocrew cron update <job-id> --on-tab-close fresh   # reopen its tab empty after you close it
kirocrew cron list
kirocrew cron list --folder "Veille"                # only that folder; --folder - lists ungrouped jobs
kirocrew cron remove <id>
```

`--folder` takes a Schedule-page folder name or id, as the `cron_add` and `cron_update` tools do. A missing name is created, then the job is filed in it; an unknown id and a name several folders share are refused. The folder is created through the running gateway (the dashboard owns the folder list), so with no gateway running only an existing folder can be named. `cron list` shows each job's folder, and its `--folder` filter only reads: it never creates one. A job whose run is still going shows `[running since HH:MM UTC]`, because its last run time and status are written only when the run ends; the `cron_list` tool's default listing and a channel's `cron list` show it too. The `cron_list` tool's `json` output carries the same `folder` field (`{id, name}`, or `null` when ungrouped).

With `--script`, `--agent` must name a Bot. The job is then bound to that Bot, as a `cron_add` call with `member_id` binds one, so each `ctx.crew_log_append()` record lands on the Bot's Dashboard page with no model turn. A template name is refused with `--script`, and `--agent` is refused with `--command`. `cron list` shows the binding as `bot: <id>`.

A script cron bound to a Bot can also read that Bot's applied Dashboard page back with `ctx.dashboard_read()`: it returns `{page_html, page_version, fields, read}`, where `fields` maps each declared field to its type and `read` holds the values the tab shows (`fields`, `agentic`, `written_at`, `missing`, `stale_after`, `locale`), redacted the same way. A value the gateway could not resolve is named in `read["missing"]` and left out of `read["fields"]`, never filled with a default. `page_html` is the page as the tab draws it: a package's theme `<style>` comes first, then the markup, and a Bot on a template page answers that page. A Bot with no page in force answers an empty `page_html` and the same `read` keys, each empty. The read needs no open tab and no model turn, and it only ever reads the Bot the job is bound to. `cron preview` prints the call instead of making it.

A `--script` file must already live under `~/.kiro/crew/crons/`; the CLI registers it, it does not copy it. `--script` and `--command` are mutually exclusive, as are `--every`/`--cron`/`--at`; `--agent` goes with `--script` only as a Bot name (above). Every refusal prints on stderr and exits non-zero with nothing written (2 for a flag-combination error, 1 for a validation, security or store refusal), so an installer can register a job headlessly.

`cron update` changes a job in place, so its id and run history stay. It takes `--model`, `--timezone`, `--[no-]persistent-session`, `--[no-]minimal-context`, `--[no-]hide-in-chat`, `--[no-]silent` and `--on-tab-close`, with the meanings they have on `cron add`; a flag left out leaves its setting alone. `--model=` clears the model override and `--timezone=` puts the job back on the configured timezone.

`--header "<text>"` on `cron add` or `cron update` sets the caption a job's result post starts with, in Slack or the chat channel it posts to, in place of `⏰ *Cron: <name>*`: for example `--header "📋 Daily brief"`, so several reports in one conversation read apart. It is posted as typed (Slack formatting such as `*bold*` included), followed by a blank line. `--no-header` posts results with no caption, for a report whose first line already says what it is; `cron update --header=` goes back to the default caption, and an empty `--header` on `cron add` keeps the default. Failure messages, reminders and the dashboard notification keep their own titles. `cron list` shows a caption that is set as `caption: <text>` or `caption: none`.

### Via Slack

```
cron list
cron remove <id>
cron pause <id>
cron resume <id>
```

## Chat Wake-ups

A chat can also wake itself later, with no cron job and no setting. The agent calls the `schedule` tool of `kirocrew-core`; when it is due and the chat is open, the text comes back into the same chat as a new turn, with everything that chat knows. A wake-up due while its chat is closed posts one notification, with the chat's title and the reminder, and waits until the chat is opened again; a wake-up whose chat may be gone waits the same way until the gateway is sure (another chat now has its transcript's name, or a day past the wake-up's time the transcript is confirmed deleted). Then that wake-up is dropped, and the chat's repeating (`cron`) schedules are removed, while its one-shots are kept; when the transcript is in Session Storage's Trash, all its schedules are kept and only that wake-up is dropped. When the chat is the own chat of a Bot you deleted, the notification gives you the reminder at its time, and nothing waits: the Bot is gone, so no turn can run. Use `cron_add` instead for work that needs no memory of the chat.

- **`schedule(text, at | in_seconds | cron | idle_seconds, timezone?)`**: give exactly one time rule. `at` is an ISO 8601 time with its UTC offset, `in_seconds` a whole number, and both must be 15 seconds to 365 days from now; `cron` is a five-field line, with an optional IANA `timezone`, and repeats; `idle_seconds` (15 to 86400) repeats too: the first wake-up comes that many seconds from now, and each next one that many seconds after the turn of the last one ends, until `cancel`, 24 wake-ups or 4 hours from the start (a value of 2 hours or more wakes the chat once). A message does not restart that count: a wake-up only waits for a turn that is running, and comes 10 seconds after it. For one wake-up use `in_seconds`. `text` is at most 2000 characters. A chat may hold 20 schedules. `to` may only be `self`: a schedule wakes the chat that set it, never another.
- **`list`**: the chat's schedules, the next one first, each with its id. Then the [webhook connections](inbound-webhooks.md) that send to this chat, and in a Bot's own thread those that send to the Bot: each with its id, whether it is on, paused or expired, and who made it, at most 20. When all webhooks are off, the list says that none sends now. No token or secret is shown. The agent ends one this chat made with `webhook_connection` action `remove`; you remove any of them in Settings > Webhooks.
- **`cancel(id)`**: removes one schedule. A wake-up it already sent still comes once; for an `idle_seconds` schedule it is dropped, as a stopped nudge loop's is.

In a dashboard chat you see and manage these schedules too: the composer's goal control lists them beside the chat's goal loop or pull request watch, where you can run, pause, resume or remove one. A schedule cannot be edited there: remove it and ask for a new one (see [Monitor loops](monitor-loops.md#the--goal-control)).

The tools work only from the running turn of an open chat, and the chat is saved first if it was not yet. A schedule is refused when `capabilities.cron` refuses `cron_add` for the chat's own session, and the same gate is checked again at each wake-up. A wake-up arrives as a background turn after the running one, never steering it. It follows the chat's Trust or YOLO mode only when the turn that set it followed that mode itself. In a Bot's Slack chat, one set from a message of a listed sender runs its tools as that message did, by the chat's Trust or YOLO at that moment. Any other wake-up comes as an untrusted turn. Each wake-up that waited while the chat was busy still gets a turn of its own, and a repeat of one that already ran starts none.

A conductor's chat sets one such wake-up without a tool call: when a message ends its `wait` early, the rest of that pause is kept, and at its end the chat wakes and does what it had put off. Stop in that chat calls it off.

Wake-ups wait in a local file, `<data home>/channel-host/schedule-wakes.db`, made at the first schedule, and their timing runs on a store of its own, so they do not appear in `crons.json`, `kirocrew cron list` or the Schedule page. `channel_servers.wakes` points them to another inbox ([Configuration](configuration.md#channel-servers)). `KIROCREW_SCHEDULES=0` turns the tools off; a gateway started with `--no-crons` holds back the local default, and an LTS build lists no schedule tools, even with an inbox named in `channel_servers.wakes`.

With `mcp_gateway.event_subscriptions.enabled` on and an inbox named in `channel_servers.wakes`, the same chat can also wake on a local MCP server's events: `list(kind=sources)` finds the servers that offer events, `list(kind=event, server, event)` reads an event's arguments, `subscribe(server, event, arguments, text)` sets it, `list(kind=subscriptions)` shows each subscription's health, and `cancel` removes it. Each event wakes the chat once, at most 48 times a day per subscription, as an untrusted turn that repeats your `text`. While Trust or YOLO is on in that chat and a workflow can run there, an event's wake waits until one of the two is off. In a Bot's own thread, `subscribe(…, to="bot")` sends the events to the Bot instead: they wake the Bot's own thread whatever chat it is in, and `list(kind=subscriptions, to="bot")` shows them. The Bot owns such a subscription by its `bot_id`: one stored with its `bot_id` is listed and cancelled from any of the Bot's threads (one made before `bot_id` existed only from the thread that made it), it stays when the Bot's display name changes, and another Bot, even one that adopted this Bot's kept memory, cannot see it, cancel it or get its wakes. Such a Bot subscription is made, changed or cancelled only in a turn you started yourself from the dashboard in the Bot's thread; a turn an event, a job, a sub-agent, another chat's message or a teammate started is refused (`not_owner_turn`) and changes nothing. To change only the text of a subscription, call `subscribe` again with its `id` and the `revision` that `list` shows; if it changed since, the call is refused (`revision_conflict`) and you list it again.

With `mcp_gateway.resource_subscriptions.enabled` and `mcp_gateway.resource_subscriptions.remote_enabled` also on, the same calls take a remote (`url`) MCP server of the chat that offers events, delivered by push or by poll. Only a server that can be subscribed at all qualifies: [Configuration](configuration.md) lists the transport and sign-in it needs. Kiro Crew checks the arguments against the event's schema where it can, and leaves the rest of the check to the server. Each event wakes the chat once with its data. When the chat already owes 50 events on one subscription, a pushed event that arrives is skipped, and a later wake says events were skipped. A polled subscription instead waits for room before it polls again; only the events of one poll that do not fit are skipped. The chat you are in can subscribe with `to="self"`, the default, also in a Bot's thread, and a Bot's own thread can subscribe the Bot with `to="bot"`, as on a local server: the row reads with the sign-in that thread is given for the server, and each event's data reaches the Bot's thread once, in an untrusted turn (events that waited together share one).

## Schedule Types

| Type | Syntax | Example |
|------|--------|---------|
| Interval | MCP `every=<seconds>` or CLI `--every <seconds>` (or with a unit: `90s`, `30m`, `1h`, `1d`) | `every=300` or `--every 5m` (5 min, minimum 60s, maximum 2592000s = 30 days) |
| One-shot | MCP or `POST /api/crons` `at=<Unix timestamp>`, `delay=<seconds>`, or `at_time=<human time>`; CLI `--at <timestamp or time string>` | `at_time="tomorrow 9am"` |
| Cron expression | MCP `cron_expr=<5-field expression>` or CLI `--cron <expression>` | `cron_expr="0 9 * * 1-5"` (weekdays 9am) |

`cron_expr` uses five fields: `min hour dom month dow`; the MCP schema documents numeric day-of-week values `0=Sun` through `6=Sat`.

**Run now** on a one-shot before its time is an extra run: the job stays and still runs at its set time, unless the job's script ends it with `Done` or the failed run reaches the job's auto-pause limit.

Once a one-shot has run, its dashboard notification offers **Done** instead of Acknowledge: the job is not run again, and Done dismisses the notification. With [Smart notification](configuration.md) on, that notification waits in the bell, and so does the result of a one-shot that is kept after its run, such as an imported one; the result of a recurring job is stored and not shown. A one-shot whose run had already failed when its notification was raised is kept and paused, and its notification keeps Acknowledge. A run that fails after its notification, such as a reminder only (`notify_only`) whose Slack message then fails, is kept and paused too, but its notification already offers Done; Done only clears the notification, and the paused job stays on the Schedule page.

A job's `timezone` (CLI `--timezone`) is the zone its wall clock is read in: a `cron_expr`'s hour and minute fields, and a clock time given as `at_time` / `--at` such as `"9am"` or `"tomorrow 17:30"`. Without one, both are read in the global config timezone, and with no config timezone in `local`. `cron_add(at_time="9am", timezone="America/Los_Angeles")` therefore fires at 9am in Los Angeles even on a gateway whose config timezone is UTC. Changing the config timezone moves a `cron_expr` job without one at once; a one-shot keeps the instant its `at_time` was read as. Moved to a zone further west, the time such a job last ran is not run again on the same date: 09:00 on the 3rd in New York is not followed by 09:00 on the 3rd in Los Angeles.

`local` is the time zone of the computer Kiro Crew runs on, as it is now. A laptop that travels switches its system zone, and a `local` job follows it: a daily `0 9 * * *` job runs at 09:00 in Shanghai, and at 09:00 in San Francisco after the flight. The gateway re-reads the zone at least every 30 seconds while it runs; `TZ` in the gateway's environment wins over the system setting. Two rules cover the trip itself. Flying west, a time that already ran is not run again on the same date: 09:00 on the 3rd in Shanghai is not followed by 09:00 on the 3rd in San Francisco. Flying east, a time the clock jumped over is not caught up, as a time the laptop slept through for more than about 10 minutes is not. A one-shot `at_time` in `local` is read in the zone you are in when you create it and then stays at that instant. Pick a named zone instead when a job belongs to a place rather than to you, such as a report for an office.

Jobs saved by an earlier version without a timezone, on an install with no config timezone, ran in UTC. On the first load after the upgrade those jobs are given the timezone `UTC`, so they keep running when they did; edit one to `local` to have it follow you. A clock time the zone skips (such as the hour lost when daylight saving time starts) is refused rather than moved. A relative `at_time` in seconds, minutes or hours (`"in 2 hours"`, `"in 90 mins"`), an ISO 8601 time with its own zone (`"2026-10-01T09:00:00Z"`, `"2026-10-01T09:00+02:00"`), a Unix `at` and a `delay` name an instant already, so the timezone only changes how the job is displayed. A relative day or week count (`"in 3 days"`, `"in 1 week"`, `"in 2d"`) is counted in calendar days in that zone, so it keeps the clock time across a daylight saving change, like `"tomorrow"`.

A zone's rules come from the timezone data the gateway's Python finds: the operating system's zoneinfo where it has one (macOS and most Linux hosts), otherwise the `tzdata` package Kiro Crew installs (Windows, and Linux hosts without the system `tzdata` package). Out-of-date data still resolves every zone name, so a job in a zone whose rules changed runs at the old rule's hour (with data older than IANA tzdb 2026b, a 9am job in `America/Vancouver` runs at 10am from 2026-11-01). `kirocrew doctor` reports such data on its `tz data` row and names the update; restart the gateway afterwards, since it keeps every zone it already loaded.

## How It Works

1. The cron timer fires at the scheduled time.
2. An agent cron sends its message to an LLM session; by default, that session is reused across runs.
3. A script or command cron bypasses the LLM and executes its configured callable or shell command.
4. Results follow the job's delivery and `silent` settings.

The default per-wake execution budget is 30 minutes. Script and command subprocesses have separate defaults of 30 seconds and 300 seconds respectively.

## The Chat Tab a Cron Writes Into

A `persistent_session` job (the default) has ONE dashboard chat tab, `Cron: <name>`, for its whole life — every run appends to the same conversation rather than opening a new tab per run. Replying in that tab is a normal follow-up turn against the job's accumulated session.

An agent job that a dashboard chat schedules with `cron_add` writes its results into the bell and, by default, this tab, not into that chat; a command job's output goes to the bell. The chat gets a script job's `Done`/`Report` message, and what an agent run sends with `send_message(session="origin")`. A Bot's agent job also reports to the Bot's chat. The `cron_add` reply says where the results go, and that a one-time job removes itself after a run that succeeds, so `cron_list` no longer lists it.

Each run appends a pair of rows so the runs stay distinguishable inside that one tab:

| Row | Header | Content |
|-----|--------|---------|
| `user` | `# Cron Run: <name> \| <date time tz>` | the job's `message` — what this run was asked to do, or, for a long unchanged instruction, a reference to the row that holds it (below) |
| `assistant` | `# Cron Job Result: <name> \| <date time tz>` | what the run produced |

The timestamp is the moment the run produced its result, to the second, rendered in the job's `timezone` (then the config timezone, then `local`). It is what lets a follow-up turn tell which run it is answering, so when you reply to a daily job, answer the newest pair. Rows written before this behaviour shipped carry no timestamp.

The stamp is rendered ONCE, when the result is recorded, and stored with it — later edits to the job's `timezone` do not respell an existing row. That matters because a row is recognised as already-written by its exact text, so a re-render under changed settings would append a second copy of a run instead of recognising the first.

Each row's header also carries an invisible identity marker, `<!-- cron-run:<job-id>:<epoch> -->`, holding the run's timestamp at full precision. It does not render, and it is what keeps two runs distinct: the visible stamp is written for a person to read, so its resolution must not decide whether two fast runs collapse into one row. It sits ahead of the body rather than after it because a prompt or result can end inside an unclosed code fence, and everything after such a fence renders as code — which would print the marker instead of hiding it.

`POST /api/crons` also takes an optional `session_key` naming an open dashboard chat. The job keeps its own tab, and after each run its result (never the prompt) is also posted into that chat as a note. A chat in another namespace, one that is not open, one owned by another member, and a job with `hide_in_chat` are refused with 400. No dashboard control sets it yet.

### A repeated instruction is referenced, not stored again

A persistent job runs the same `message` every time, and each row carries a per-run marker that deliberately stops runs collapsing — so writing the instruction verbatim on every run would store one unchanged text once per run. For a job with a large prompt that is self-defeating: the transcript rotates (10MB, ~200 lines) and the replay a follow-up turn reads is character-budgeted, so copies of one instruction crowd out the distinct runs the pair exists to separate.

So a **long** instruction is written verbatim only when it is new to the run above it — the first run, the first run after someone edits the message on a live job, and periodically thereafter. Otherwise the row still appears, with the same header, stamp and marker, and its body says the instruction is unchanged and points at the nearest `# Cron Run` row above that carries the text.

Four consequences worth knowing:

- **Short instructions are never referenced.** The row keeps its header, stamp and marker either way, so replacing the text costs the length of the placeholder and saves the length of the prompt — below break-even that makes the transcript *bigger* and loses the instruction. Anything under 500 characters, which is most crons in the wild ("check pipeline health"), is stored verbatim every run exactly as before.
- **"Unchanged" is decided by reading the rows**, not by tracking edits on the job, and it is the *latest* instruction-bearing row that is compared rather than any row in reach. Runs that write no row at all — `hide_in_chat`, or `persistent_session: false` — therefore cannot affect it; a remembered "the message changed" signal would be spent by such a run, and the next visible run would reference a surviving row still holding the previous instruction. Comparing the latest row also means an edit that is later reverted (A, then B, then A again) stores A again rather than pointing past B at the older copy.
- **The reference points into the transcript**, never at the job's current `message`. A pointer to live configuration would resolve to whatever the instruction is now, which is the same misattribution that makes `/to-chat` omit the prompt row entirely.
- **A reference reaches back at most 40 rows (~20 runs), so the text re-anchors periodically.** Three windows disagree about what "still here" means: the tab's live window holds 10,000 rows, the durable transcript keeps ~200 lines, and the replay a follow-up turn reads is character-budgeted and tail-heavy. An unbounded search would read the largest of the three and keep matching a copy that rotation has already dropped from disk — the instruction stored once and referenced forever, with the text nowhere a reader can reach. Bounding it re-writes the instruction in full every ~20 runs instead, which is inside the two windows counted in ROWS. It does not promise the same for the replay, which is counted in characters: ~20 runs whose results are long can exhaust that budget before it reaches the antecedent, so the text is still on disk but may sit outside what a single replay shows. No write-time row count can close that, because the replay budget is scaled at read time by the active model's context window — closing it belongs on the reading side. A referenced row does **not** count as a copy: it shares the `# Cron Run:` header because it is still a run boundary, but holds no instruction text, so treating it as one would let references chain off each other with nothing at the end. Which rows are references is marked by an invisible tag in the header, not inferred from the body wording — so a job whose message is *itself* the "unchanged" sentence is still stored and compared as an ordinary instruction, never mistaken for a pointer.

Re-opening the last result from the Schedule page (`/to-chat`) reuses that stored stamp, so it never duplicates a run the executor already wrote. It shows the result row only: the prompt behind a stored result is not recoverable from the job's current `message`, which may have been edited since, so only the run that produced a result writes the `user` row.

## Per-Agent Cron

Jobs can specify an agent — useful for running specialized agents on a schedule (e.g., a code-reviewer agent checking for open CRs).

## Script and Command Crons

`cron_add` supports three execution modes:
- **Agent cron**: omit `script` and `command`; the message is sent to the selected LLM agent.
- **Script cron**: set `script` to `~/.kiro/crew/crons/file.py:function`; it bypasses the LLM and cannot be combined with `command`.
- **Command cron**: set `command` to a shell command; it bypasses the LLM and cannot be combined with `script`.

A command cron runs under `sh -c` and is vetted when it is added and again each time it fires. The vet refuses:

- command substitution: `$(...)`, backticks, `$((...))`;
- any `${...}` other than a plain `${NAME}` (no `${X:-default}`, `${X#prefix}`, `${#X}`);
- `$'...'` ANSI-C quoting;
- brace expansion such as `{a,b}` or `{1..9}`, including a quoted regex interval like `'[0-9]{1,3}'`. A spaceless jq object such as `jq '{id,name}'` is accepted once a plain space follows the comma inside the same quotes (`jq '{id, name}'`). For a basic-regex tool, escape the braces inside double quotes (`grep "[0-9]\{1,3\}"`);
- positional and special parameters: `$1`, `$@`, `$*`, `$#`;
- loops and compound commands: `for`, `while`, `until`, `case`;
- a variable reference (`A=x; cmd $A`, `A=x cmd $A`, `A=x && cmd $A`): the check does not model how the shell scopes or rewrites a value, so any `$NAME` or `${NAME}` read anywhere in the text is refused, comments, quoted values and nested shells included, assigned or not. Only `$HOME` may be read, and `HOME` may appear only as `$HOME` or `${HOME}` (so `read HOME`, `HOME=x` and `export HOME` are refused);
- a `$` followed by a quote, a backslash or another character that is not an expansion: allowed only at the end of the command or before whitespace or one of `/ | . , : )`, so `sed 's/x$/y/'` passes and `grep "x$" f` does not; `$!`, `$-`, `$?` and `$$` are refused too, because `$!` is empty before a background job and no other rule owns them.

The `command` field is capped at 5000 characters. A command cron needs a working POSIX `/bin/sh` that passes the gateway's probe, so it never runs on Windows. For any of these, use a script cron instead: its body is scanned in full.

When the command's first word is a path to a script that starts with a UTF-8 byte-order mark or has a CR before its first line feed (a file saved by a Windows editor), the run fails without starting it and the error names the cause; convert the file with `dos2unix`. A script started any other way (`bash job.sh`, `cd dir && ./job.sh`, `$HOME/job.sh`; only `~` is expanded) is not checked.

A command cron runs in the same sandbox as a script body, which hides credential directories such as `~/.aws`, `~/.kube` and an SSO cookie directory from the command and from every process it starts. So a command that reads its credential from a file there fails in a command cron even though it works in your terminal, and a script cron fails the same way. Run that job as an agent cron instead, whose commands run at the `agent.sandbox` [tier](configuration.md#sandbox), or [outside Kiro Crew](#a-long-job-that-must-outlive-the-chat).

For script crons, `message` is available as `ctx.message`. Import the context helpers and flow-control exceptions from `kiro_crew.cron_script`:

```python
from kiro_crew.cron_script import Done, Report, Skip

def run(ctx):
    result = ctx.call_tool("server-name", "tool-name", {"key": "value"})
    ctx.notify(result)
    raise Report("Result recorded; keep this cron scheduled")
```

The function must be a plain `def`. An `async def` is refused before it runs: the run is recorded as failed with `Function is async def; use a plain def`, and `kirocrew cron preview` refuses it too.

`ctx.notify(text, **kwargs)` sends a gateway message. With [Smart notification](configuration.md) on, its note in the bell is stored and not shown unless you pass `waits_on_person=True`; pass it for an alert you must act on. `ctx.call_tool(server, tool, args)` invokes an MCP tool and returns every text block of its result, in order, joined by newlines (a tool that puts a notice ahead of its JSON returns both, the notice first). `call_tool` keeps one server per name for the whole run: a call the server answers, with a result or a tool error, leaves it running for the next call; a call that fails any other way stops it, and the next call starts a fresh one. A call to a local server that is still unanswered near the end of the job's `timeout` raises `TimeoutError`, and that server is stopped. The call gives up a quarter of the timeout early, at most 10 seconds, so a `try`/`except` around `ctx.call_tool` has time to save its state and end the run normally. A call to a local server made in that last part is not sent and raises `TimeoutError` at once. `kirocrew cron preview` uses the same lifecycle. Each local server starts in an empty directory of its own, deleted when the server stops (a run killed at its timeout leaves it to the scratch sweep), so a server that reads or indexes its working directory finds nothing there, and a relative `command` or `args` path in its entry resolves against that empty directory: give such paths in full. The run's servers stop when the run ends, and a server you [stubbed and shared](configuration.md#a-server-that-signs-in-again-and-again) is no exception: the run starts its own copy instead of reaching the shared backend. So a server that keeps its sign-in only in memory signs in again on every run. To sign in less often, make all of its calls in one run, run the job less often, or use an agent cron, which spends a model turn on each run. Arguments are scanned for credentials before they are sent, and a call is sent exactly as written or not at all: when any argument holds text that reads as a credential, the call is not sent and raises `ValueError` naming the argument's path, never its value. A web address whose query is long (200 characters or more) or holds a long run of encoded characters (`%41%42...`) is refused the same way, because such an address could carry data out; its error says the argument holds a web address that could carry data out, not a credential, and the fix is a shorter query, for example fewer ids per call. A Microsoft Graph item id (`AAMk...`) or a `b!` drive id is an identifier when it is the whole value under an id-named key (`id`, `message_id`, `driveId`, `itemIds`), and so is a resource name after a 12-digit account id that is PascalCase words (`123456789012:MyServiceLambda:prod`) or a CodeDeploy target's CloudFormation names (`eu-west-1:123456789012:MyStack-CodeDeployApp-1ABCDEF2GHIJK:MyStack-DeploymentGroup1-2KLMNOP3QRSTU:CD`), so these are sent unchanged. An opaque id of any other shape, or a Graph or drive id inside a longer string, can still read as a credential, and any other name of 30 or more characters right after an account id reads as a bot token; either call is refused. A value that reads as a credential only beside its argument name, such as a UUID under `token` or `password`, is sent when the same server returned that value earlier in the run, in a result or in the text of a tool error it sent, so a tool can take back the confirm token it handed out, even in a preview it answers as an error; otherwise the call is refused, and its error says the value reads as a credential beside its name. A run keeps the latest 1,048,576 characters of each server's results and errors, and the error says so when a server's results fill that. `kirocrew cron preview` scans and refuses the same way. `raise Skip()` ends this tick silently, `raise Done()` completes and removes the job, and `raise Report(message)` delivers a message while keeping the job scheduled. When `Done()` without a message ends a repeating job, the run's result and a notification say that the script ended the job. With Smart notification on, the notification of a `Done` message offers **Done** instead of Acknowledge, since its job is gone, and it waits in the bell, since no later run repeats it; a recurring job's `Report` is stored and not shown. A `Done` or `Report` message also goes to the job's `--channel` under the same rules as a command job's output (see [Silent Mode](#silent-mode)); a job `cron_add` made in a Slack chat carries that chat's channel and thread, so its `Report` posts there.

A tick that ends in `Skip()` still gets a row in the job's **Logs** tab. A job that polls often can turn on **Hide idle runs** there to see only the runs that acted, failed or were started by hand; the tab says how many it hid. Idle runs still count toward the runs a job keeps (`cron_history.cron_max_records_per_job`, 100 by default).

Each run of a script cron starts a new Python process that boots Kiro Crew before your function runs. To see where a run's time goes, set `agent.log_level` to `INFO`. Then a run whose function returned or raised writes one line to the gateway log, such as `Cron script <job id> child process ran 3.91s: process start and exit 0.40s, imports 1.20s, config load and platform boot 1.80s, script setup 0.45s, script body 0.06s`; a run that timed out or whose process exited with an error writes none. Script setup includes running your file's top level, its own imports included.

`call_tool` starts a local server that is switched on in **MCP Servers**, or calls a remote (URL) server that speaks streamable HTTP, sending its `headers` (`${VAR}` in a header is filled in the same way as in `env`). A disabled server, a remote server whose url is not `http` or `https` or that is of the older `sse` type, a header holding a `secret://` reference, a tool you switched off, or a call your deny rules or a governance policy refuse in a chat raises an error that names it instead of running. A remote server that needs an OAuth sign-in answers 401, and the call raises an error naming that answer; a static header such as an API token is the way to reach it from a script. `${VAR}` in a local server's `env` is filled in from the environment as kiro-cli fills it in for a chat session. A vault secret granted to the job is never filled in, so it stays as written, and neither are a few cloud and SSH credential variables (`AWS_SECRET*`, `AWS_SESSION*`, `AWS_ACCESS*`, `OAUTH*`, `SSH_AUTH_SOCK`, `GNUPGHOME`, `GIT_ASKPASS`). Any other variable in Kiro Crew's environment, a `GITHUB_TOKEN` say, is filled in, so reference only what you mean the server to have.

On Linux and macOS the script body runs in a sandbox that hides credential directories such as `~/.aws` and `~/.kube`, and every process it starts runs inside that same sandbox, including a local MCP server it calls with `ctx.call_tool`. A remote (URL) server is called from the script's own process, inside the same sandbox; `kirocrew cron preview` calls it the same way, outside the sandbox like the rest of a preview. A vault secret granted to the job (`secret_env`) reaches the script as an environment variable, never as a file. So a program that reads its credential from a file the sandbox hides cannot read it from a script cron. `kirocrew cron preview` runs the script outside this sandbox, so a preview can read a file the scheduled run cannot. Run that job as an agent cron instead, whose commands run at the `agent.sandbox` [tier](configuration.md#sandbox), or [outside Kiro Crew](#a-long-job-that-must-outlive-the-chat).

A script can manage other cron jobs, with `ctx.call_tool("kirocrew-cron", "cron_add", {...})` or by running `kirocrew cron add|update|remove|pause|resume` itself. The job store is read-only inside the sandbox, so from a script those commands are sent to the gateway as the script's own cron tool calls. They act as the script's job: a job it adds is owned by `cron:<job id>`, and it can update, pause, resume or remove only the jobs it owns, on this run or a later one. `kirocrew cron adopt`, and `--project-path`, `--managed-by` and `--header`, are refused there; run them from your own terminal. A `--command` job carries no job identity, so `kirocrew cron` writes from one are refused.

A script can also drive dashboard sessions. Each method raises `RuntimeError` carrying the gateway's reason when the gateway refuses or cannot be reached:

- `ctx.list_session_folders()` returns the dashboard's session folders. Each folder carries its `id` and `parent_id` (empty for a top-level folder), so a script can find an existing child folder before creating one.
- `ctx.list_sessions()` returns one row per dashboard chat, so a script can tell which chats need you. Each row has `slot`, `title`, `folder_id`, `status`, `unread`, `last_activity` and `last_reply` (ISO times, empty when unknown). `status` is the most urgent of `awaiting_approval` (a tool approval is waiting), `awaiting_answer` (a question card is open), `working` (a turn is running), `awaiting_choice` (the reply ended with options to pick), `interrupted` (the last turn stopped before it finished) and `idle`. `unread` is true when the sidebar would badge the chat's own row, false when it would not, and `None` when the read state is unknown (the gateway has not loaded your read times yet). A muted chat (muted itself, muted by the app that opened it in Settings > Notifications > Sources, or opened by a chat set to mute the sessions it opens) is not unread unless its last turn failed. Incognito, temporary and Slack-born chats are left out, and a cron bound to a Bot sees only that Bot's chats. Your read times stay private to you, so a cron bound to a Bot gets no read state and `unread` is `None` on every row. It reads and changes nothing.
- `ctx.create_session_folder(name, parent_id=...)` creates a folder and returns it. With a non-empty `parent_id` the folder is created inside that folder, so a script can build a nested layout such as `Project/<run>`; without it the folder is created at the top level. A name already used under the same parent is refused with `folder_name_exists`, so reuse the existing folder from `list_session_folders()` instead.
- `ctx.open_session(name, folder_id=..., agent=..., model=..., muted=...)` opens a session and returns its slot key. Omitted arguments take the gateway's defaults. `muted=True` opens a new session muted, as its menu's **Mute** does: its turns raise no chime, toast or unread badge, and a tool-approval prompt still shows. You can unmute it from the same menu. Naming a session that is already open, or reopening one the job closed, keeps the mute it has. A `muted` that is not `True` or `False` (such as the string `"true"`) raises `TypeError` before anything is sent, in a run and in `kirocrew cron preview`. A non-empty `name` is also the session's title, so the sidebar shows it instead of an auto-generated one. The title is set only when the session is created; reopening the same name keeps its current title, including one you renamed.
- `ctx.send_to_session(slot, message)` queues the message as that slot's next turn and returns at once: `{"ok": True, "slot": <key>}` when the slot was idle, or `{"ok": True, "queued": True, "queue_id": <id>}` when it was busy. Sending to a session the job opened and later closed reopens it with the model, reasoning effort and title it had when it closed, including a rename or model switch you made, once the session has a saved line. A session gets one when it saves a message, or at once when it is opened with `muted=True`. A session closed before it had one starts on the defaults when you send to it, so call `open_session` with the model you want first.
- `ctx.set_session_mode(slot, mode)` sets that session's tool approval mode to `trust` or `trust_reads` and returns `{"ok": True, "mode": <mode>}`. Any other mode is refused with `mode_not_allowed` and an unnamed slot with `slot_required`.
- `ctx.close_session(slot)` closes a session this job opened, the way closing its tab does, and returns `{"ok": True}`. The session moves to History, where you can reopen it, and its agent session ends instead of idling until `session.timeout_secs`, which frees the agent process that session held. Nothing is deleted. A turn still running on it is stopped, so close a session once its work is done. It also closes a session you have since typed in; your messages are archived with it.

One run opens a session and hands it its work. `send_to_session` returns at once and the turn runs on the gateway, so this run does not close it:

```python
def run(ctx):
    slot = ctx.open_session("On-shift check 09:15")
    ctx.send_to_session(slot, "Check the queue and report.")
```

A later run of the same job closes it, once that work is done. `open_session` with the same name returns the same session while it is open:

```python
def run(ctx):
    slot = ctx.open_session("On-shift check 09:15")
    ctx.close_session(slot)
```

A job that opens a session on every run and never closes it leaves each one idle, with its agent process, for `session.timeout_secs` (an hour by default), or up to twice that while its backend still works after the run. Close them as above. To end them sooner without changing the script, set [`session.automated_idle_timeout_secs`](configuration.md): it is the idle timeout of a session whose last turn a job sent, and it is off by default.

Folder names, session names and messages are redacted like `notify()` text. A session name that starts with `cron-` or `workflow-` is refused with `not_creator`: the gateway keeps those names for the tabs of scheduled runs. With `agent.session_control` off, `open_session`, `send_to_session` and `set_session_mode` are refused with `session_control_disabled`; `send_to_session` or `set_session_mode` on a slot another creator made is refused with `not_creator`. `close_session` on a slot another creator made is refused with `not_creator`, or with `owner_only` when the script runs in its sandbox, and the session stays open; on a slot that is not open, one already closed included, it is refused with `slot_not_found`, or `owner_only` in the sandbox. These calls use the cron's own internal credential: do not shell out to `kirocrew token` for a dashboard token.

A cron bound to a Bot is refused on `open_session`, `send_to_session`, `set_session_mode` and `close_session` with `member_scope_denied`, and the `RuntimeError` names what to use instead. To hand work to a turn, such a cron calls `ctx.notify(text, session="origin")`. The text goes to the chat that owns the job, which is not always the chat that created it: a job made in a Bot's helper chat belongs to the Bot's chat (see [Which chat session owns a job](#which-chat-session-owns-a-job)). When that chat is reachable, the text starts a turn there, or waits behind the turn that is running. When it is not, for example because its tab was closed or the job was made outside a chat, the text is delivered the way a plain `ctx.notify(text)` is and no turn starts.

For text the running turn should read now, not after it ends, call `ctx.notify(text, session="origin", steer=True)`. When a turn is running in that chat and accepts the text, it is handed to that turn ahead of anything queued, and the call answers `"steered": true`. That confirms the turn accepted it, not that the agent has read it yet: if the turn ends before reading it, the text is queued and the next turn reads it. In every other case (no turn running, or a turn that cannot take it) the text is delivered as it would be without `steer`, and the answer has no `steered`. A steered message from your own job leaves the running turn's Trust or YOLO mode as it is, like a loop's message. With the Shared Crew preview on, it ends that mode for the rest of the turn, so keep `steer` for text that cannot wait. `steer` works only with `session="origin"`, so it reaches the job's own chat and no other; with any other `session`, or a value that is not `True` or `False`, the call is refused.

Preview a script cron locally with real MCP tools. Notifications are printed instead of delivered. The session calls above and `ctx.crew_log_append()` are printed instead of made, and each returns a stand-in of the shape the real call returns: `list_session_folders()` and `list_sessions()` return empty lists, and the gateway's refusals are not simulated:

```bash
kirocrew cron preview ~/.kiro/crew/crons/my.py:run --message "arguments for ctx.message"
```

The preview makes the same check of the script file as a scheduled run. A script that check refuses is not run: the preview prints the refusal and exits 1.

Run the preview from your own terminal. On macOS, a preview started inside a sandbox, such as an agent's shell, cannot start a local MCP server's own sandbox inside it, so its `ctx.call_tool` calls to local servers fail, and the preview ends with a note on stderr that says so, even when the script caught the error. An agent tests a script with a one-shot `cron_add` job or with `cron_trigger` instead; both are real runs, made by the gateway.

### An offer to make a repeating job a script job

When an agent job keeps giving the same answer, such as "No new mail" every hour,
Kiro Crew offers once, in a notification, to make it a script job. The job must have
at least 5 successful runs among its last 40, and either all of them gave the same
answer (times and other numbers aside) or at least 80% found nothing to do. Skipped
and stopped runs do not count, including a run skipped while its Bot is paused. The rule
is the one the `cron-cost-optimize` skill uses, applied to successful runs only, and no
model reads the runs.

Only a recurring agent job that a dashboard chat owns is offered, while it runs on
its schedule: not a script, command or reminder-only job, not a one-shot, not a
paused or silent job, not a routine that works in your apps, and not a job an app
owns. The offer comes once per job, also
across restarts, and never changes the job:

- **Convert** opens the chat that owns the job (a Bot's chat for a Bot's job) with a
  prompt in its composer. When you send it, the agent drafts the script job and
  shows you the plan, and nothing changes until you approve it there.
- **Not for this job** closes the offer. It does not come back for that job.

### A long job that must outlive the chat

A process the agent starts from its shell, `nohup`, `&`, `setsid` and `disown` included, belongs to the agent's runtime. That runtime can be recycled between turns while nobody is watching, and the process stops with it without any notice. A job that fits in an hour can run as a one-shot command cron instead:

```bash
kirocrew cron add "train" "" --at "in 1 minute" --command "cd ~/proj && python train.py > train.log 2>&1" --timeout 3600 --timeout-secs 3660
```

It runs from the gateway, not from the agent's runtime, so a recycled runtime does not stop it. Its `timeout` still does (at most 3600 seconds, and `--timeout-secs` must be at least 5 seconds more), and a gateway restart can interrupt it. Native Windows refuses a command cron, so there the job is a one-shot [script cron](#script-and-command-crons) whose function starts the process, and the agent is told so. A longer job, or one that needs more than the cron sandbox allows, belongs outside Kiro Crew, for example in a `systemd-run --user` unit you start yourself.

## Approval Mode

A job picks a tool approval mode, as a chat does. The Schedule page's Approval field offers the chat picker's modes with their names and icons:

| Mode | `approval_mode` | A run of the job |
|---|---|---|
| Normal | `normal` (or `""`, `default`) | Read-only commands run on their own; every other call its policy does not approve asks on the job's approval card. A job saved with no mode is Normal. |
| Reads | `trust_reads` (or `reads`) | As Normal, and Kiro Crew's own read-only tools (memory, past chats, skills, the knowledge library) also run without asking, as in a chat on Reads. Changes still ask. Sub-agents the job starts with `spawn_run` run as Normal. |
| Trust | `trust` (or `auto`, the stored value) | Every call runs without asking, browser scripts and the first use of an AWS account and role included. Sub-agents and workflows the job starts follow it, also after the job's own turn ended, until you change the job's mode. Safety rules and deny rules still apply. |

Approve for me is listed but cannot be picked: KAS approves on your behalf only while you are at the dashboard, and a scheduled run has nobody there. Every writer refuses `approval_mode="approve_for_me"` with the code `job_approve_for_me_unsupported`. YOLO is not a job mode, but YOLO turned on for the whole gateway reaches every job you own, whatever its mode; a YOLO turned on in one chat does not.

```bash
kirocrew cron add "auto-check" "check pipeline" --every 300 --approval-mode trust
kirocrew cron update <job-id> --approval-mode trust_reads
```

Only the owner can turn Reads or Trust on: the MCP tools `cron_add` and `cron_update` refuse `trust_reads`, `trust` and `auto` in any spelling (they still accept `normal` or `""`, which turns them off), so an agent creates the job and the user switches it on the Schedule page or with `kirocrew cron update <job-id> --approval-mode trust`; the refusal names both. An app token is refused the same way. If `cron_update` later changes what a Reads or Trust job does (message, agent, model, schedule, channel or thread), the mode turns off and the user turns it back on there; a rename keeps it. When your organization's policy turns Reads or Trust off for chats, a job cannot pick it, the Schedule page hides it, and a job that already holds it asks for every call until the policy allows it again.

A job a Bot makes with `cron_add` runs on that Bot's worker, so it also follows the Bot's Profile Permissions. When the Bot's Profile was on Trust at the time the job was made and is still on Trust when the job runs, the job's tools run without asking, the same as the Bot's own chats. This holds across a gateway restart. Lower the Bot's Profile and the job asks again from its next tool call. A job made while the Bot was not on Trust keeps asking, even if the Bot's Profile is raised later. Read only (`trust_reads`) does not carry to a job yet. A sub-agent the job starts with `spawn_run` follows the same rule, on each of its calls. A tool call under a limit the Bot lists as **Asks you first** still asks, unless YOLO is on for the whole gateway. A job a Bot made with an older version gets the Bot's mode once, at the first start of this version, when its record shows that Bot made it from its own chat or worker; any other job keeps asking.

### A tool call nobody approved

With hook-based approval, a run asks before any call its policy does not approve by itself. The run does not stop for the answer: after 30 seconds it goes on with other work and the card stays open, until shortly before the run's time limit or the job's next run, and for at least 3 minutes. When you answer, the run is told and can make the call; a run that has nothing else to do waits for your answer. If nobody answers in time, a person rejects the call or a governance policy denies it, that call does not run. When another call in the same run did run, the run still counts as a success, and its result starts with a line naming the calls that did not run, for example `1 of 2 tool call(s) did not run, refused or not approved: Read notes.md (not approved).` The line names only the calls that did not run; a later call in the run may still have done that work.

### A denied-command rule refuses a run

A cron run gets no override card, so a denied-command rule you turned on refuses the call, whatever the job's approval mode, Trust included. With YOLO on for the whole gateway, the run and its sub-agents pass the rule with no card, as a chat does, and each pass is written to the audit log; a rule held for you ([What Trust and YOLO ask](security-model.md#what-trust-and-yolo-ask)) still refuses. When a rule refuses, Kiro Crew tells you once per job and rule, in the bell and on the job's own channel when it has one. The notice names the job, the rule and the command.

For a rule you may override, the notice links to the job on the Schedule page (**Review in job**). There you can choose **Always allow <rule> for this job**, **Allow once and rerun now** or **Dismiss**. Always allow applies from the job's next run and stays on until you remove it: the job lists it under **Allowed for this job**, each with **Remove**. If anyone changes what the job runs (its prompt, agent, script or command), its allowed rules waive nothing until you allow them again. Only the owner can answer. A rule with no override card (an always-on floor, a rule a governance policy pins, a self-protection or credential rule, deleting the root or home folder itself) stays refused, and its notice says "This rule cannot be allowed for a job."

## Next Run Display

The dashboard and Slack `cron list` command show the next scheduled run time for each job, making it easy to see when jobs will fire next.

On the Schedule page the Next Run column counts down while the page stays open, and says **now** once a run is due. A job added, paused, changed or removed from another process, such as `kirocrew cron add` in a terminal, appears on an open Schedule page within about 30 seconds, when the gateway next reads the job store; the page does not need to be reopened.

## Silent Mode

Jobs with `silent: true` suppress auto-delivery to Slack and dashboard. The agent decides when to notify using the `send_message` MCP tool. Useful for monitoring jobs that should only alert when something changes. With [Smart notification](configuration.md) on, a message that reaches only the dashboard is stored and not shown unless the agent marks it `waits_on_person`, so tell the job which changes you want to be told about.

A command job delivers what it printed when it exits 0 with output: a notification in the bell and, when the job has a `channel_type`/`target_id` destination, a message there, to the one set when the run started. It adds no message to the dashboard chat that scheduled it, because a message there would start an agent turn and a command job runs no model. When the run started with no `channel_type`/`target_id` destination, the output also goes to the job's Slack channel set with `--channel` (in its thread when it has one), to the channel the run started with, but only while the job's own cron governance profile permits Slack under `channels` (the policy and the profile both apply, the tighter wins) and, for a job an app created, while that app may still send messages. A mention such as `<!channel>` in the output or the job's name is shown as text and notifies no one. A denied post sends nothing more to the channel and is recorded in the audit log; the bell notification still arrives. A failed run's alert is delivered as before. A command that prints nothing delivers nothing, and `silent: true` keeps its output in the job's last result only.

## Stateless Cron (Ephemeral Sessions)

By default, each agent cron reuses the same session across runs — context accumulates and the agent can reference previous results. For polling or scanner-style jobs where context accumulation causes OOM or LLM slowdown, set `persistent_session: false`:

```
cron_add(
    name="pipeline-scanner",
    message="check pipeline health",
    every=300,
    persistent_session=false
)
```

| Mode | Session Key | Context | Use Case |
|------|-------------|---------|----------|
| `persistent_session: true` (default) | `cron:{id}` (stable) | Accumulates across runs; `last_result` is carried as fenced reference data ahead of the request | Digests, trend tracking |
| `persistent_session: false` | `cron:{id}:{uuid}` (fresh each run) | Clean slate, no `last_result` | Polling, scanners, alerting |

On the Schedule page the switch is **Fresh session each run** in the job form, for a new job and an existing one; it works for a job that runs often. Results you acknowledged are still given to later runs. A reminder (`notify_only`) starts no session, so its form has no such switch. **Minimal context** is a different setting: it trims what each run is given, and its runs still share one session.

A multi-agent job (an app cron's `agent_sequence`) gives each agent its own session: `cron:{id}:{agent}` when persistent, and a fresh `cron:{id}:{uuid}` for each agent on every run when `persistent_session` is false.

The reaper tracks per-run session keys so it can still SIGKILL stuck ephemeral sessions.

### A Reminder Only (`notify_only`)

A job's `message` is a prompt: at each run an agent reads it and acts on it, with its tools. For "remind me to X", set `notify_only: true`. Each run then delivers the message to you as written (the dashboard bell, plus the job's channel or Slack) and starts no agent turn, so no tool runs. It cannot be combined with `command`, `script` or `silent`: a silent reminder would reach nobody, so it is refused when the job is created or updated.

### A New Chat per Run (`new_chat_per_run`)

A stateless job has no chat tab: its result reaches the bell, Slack and the job's runs on the Schedule page (**Executions**), but there is no conversation to reply in, and its run transcripts are not listed in the sidebar's Older sessions pane. Reopened from the command palette's recent sessions, such a run's transcript is read-only: it can be read but not replied to, so start a new chat to follow up on it. Set `new_chat_per_run: true` to give every run its own tab, `Cron: <name> | <run time>`, on that run's own fresh session. Open it and reply like any other chat, for example to approve a draft the run wrote; the next run starts clean in a tab of its own.

```
cron_add(
    name="monthly-status",
    message="draft this month's status update; do not post it",
    cron_expr="0 9 8 * *",
    new_chat_per_run=true
)
```

It implies `persistent_session: false` when that is omitted, and `persistent_session: true` turns it off. It applies to a single-agent (message) job; a script, command or multi-agent job refuses it. `hide_in_chat` still wins, and a run whose result is a duplicate or that is `silent` opens no tab. A run's tab is kept like any other chat; a run that opened none is removed with the other stateless run transcripts after 7 days. It is for infrequent jobs, because every run keeps a tab: a schedule that can run twice within 24 hours is refused, on create and on an update that turns the switch on or changes the schedule.

#### Where stateless run transcripts are kept, and when they are removed

Each run of a stateless job (`persistent_session: false`) writes its own transcript, `cron_<job id>_<run id>.jsonl` (each id 8 hex characters), at the top of the sessions folder, `~/.kiro/crew/sessions/` (under `KIROCREW_HOME` when it is set). The job's own `cron_<job id>.jsonl` is not one of them and is never removed by this cleanup. The gateway's cron reaper runs the cleanup 5 minutes after the gateway starts and then once an hour. A pass removes a run transcript once it has not been written for 7 days, or once the same job has 20 newer run transcripts. It keeps a run that is still going, a pinned transcript, and a `new_chat_per_run` run's transcript that opened a tab. Each pass writes one line to `gateway.log`: `Cron run transcript prune: removed <n> of <m> run transcript(s) in <sessions folder>`.

On the Schedule page the switch is **Start each run in a new chat** in the job form. Turn it on when you create the job, and the job starts a fresh session every run. On an existing job that keeps one session, turn on **Fresh session each run** first. For a job that runs more than once a day, use **Fresh session each run** alone: each run gets a fresh session without a tab.

### A Fresh Tab After You Close It (`on_tab_close`)

A job's tab, `Cron: <name>`, keeps the job's conversation. Close it and, by default (`on_tab_close: "resume"`), the next run reopens it with that history. Set `on_tab_close: "fresh"` for a report-style job whose tab you close because it grew too long: the next run reopens the tab empty and keeps posting there until you close it again.

```
cron_update(job_id="<id>", on_tab_close="fresh")
kirocrew cron update <job-id> --on-tab-close fresh
```

It changes only what the tab shows. Nothing is deleted: the job's agent keeps what `persistent_session` gives it, and a reply in the reopened tab still has the earlier runs as context. The earlier messages are not shown in the tab: History lists them as a chat of their own, titled like the tab, which you can open and reply in. It applies to the job's own tab (a persistent job that is not `hide_in_chat`), and only a run reopens the tab fresh, after you closed it yourself: a tab archived automatically because it sat idle comes back with its history. `cron_add`, `cron_update`, the REST routes and `kirocrew cron add`/`update --on-tab-close resume|fresh` take it. On the Schedule page it is the job form's **Reopen the chat tab empty after you close it** switch. A job with no tab of its own (hidden in chat, a new chat per run, or a fresh session every run) cannot change it there.

A reply you type in a job's tab runs under the job's own tool limits, so a tool the job may not use is refused there too. When that refusal comes from the scheduled-job limits, the refused call's row says "This scheduled job's chat has limited permissions. A new chat uses your usual ones." with a **Continue in new chat** button. The button forks the whole tab into a normal dashboard chat and opens it. The offer comes once per turn, only on a turn you typed (not a card's answer), and never for a refusal the job's task rules make, since the new chat would refuse it again. The button shows only in the full dashboard chat or a popout: a chat embedded in another panel cannot fork, so open the same tab in the full dashboard to use it. The refusal itself does not change.

## Skipping Dates

Jobs can skip specific dates — useful for holidays, vacation, or one-off exceptions. Two optional fields control this:

| Field | Type | Description |
|-------|------|-------------|
| `skip_dates` | `list[str]` | ISO dates to skip: `["2026-04-06", "2026-12-25"]` |
| `timezone` | `str` | IANA timezone for date evaluation (e.g. `"Europe/Luxembourg"`) |

When a job is due but the current local date is in `skip_dates`, the job is silently not fired. `last_run_ts` is not updated, so the next run naturally covers the skipped period — agents using "since last run" logic handle gaps automatically.

The `timezone` field determines what "today" means. Without it, the global config timezone is used, falling back to `local` (this computer's zone). This matters when a UTC date boundary differs from the user's local date.

### Examples

Skip Luxembourg holidays on a morning digest:

```
cron_add(
    name="morning-digest",
    message="Summarize what happened since your last run",
    cron_expr="0 7 * * 1-5",
    timezone="Europe/Luxembourg",
    skip_dates=["2026-04-06", "2026-05-01", "2026-05-14"]
)
```

Add skip dates to an existing job:

```
cron_update(job_id="abc123", skip_dates=["2026-12-25", "2026-12-26"])
```

Remove every skip date, so the job fires on all its scheduled days again:

```
cron_update(job_id="abc123", clear_skip_dates=true)
```

`skip_dates=[]` means the same, but some clients drop an empty list before it reaches the server, and then the skip dates stay. `clear_skip_dates` is refused beside a non-empty `skip_dates`.

## Execution Jitter

To avoid traffic spikes from thousands of users' jobs all firing at the same instant, Kiro Crew adds a small random delay before executing scheduled jobs:

| Schedule frequency | Jitter range |
|--------------------|-------------|
| Hourly (every 1–23h, or hourly cron) | 0–5 minutes |
| Daily/weekly (every ≥24h, or daily cron like `0 9 * * *`) | 0–59 minutes |
| Sub-hourly (every <1h, or `*/5 * * * *`) | None |
| One-shot (`at`) | None |
| Reminder (`notify_only`) | None: it runs no agent, so it rings at its time |
| A Bot's Daily Goal Reminder | None: no random delay is added to the time its page shows |

While a job waits out this delay, the Schedule page shows it as **Waiting**, with the time it starts by, not as Running: the run is held for the job and nothing has run yet. Its history gets a row when the run ends. Cancel stops the run before it starts. So does pausing or deleting the job: when the wait ends the run looks the job up again and runs nothing. A paused job's history gets a `cancelled` row that says so; a deleted job's gets none.

### Opting out: strict schedule

If your workflow requires exact timing or depends on job ordering, set `strict_schedule: true` to disable jitter entirely.

Via MCP: `cron_add(name="standup-prep", message="...", cron_expr="0 9 * * 1-5", strict_schedule=true)`

From the command line: `kirocrew cron add "standup-prep" "..." --cron "0 9 * * 1-5" --strict-schedule`, and `kirocrew cron update <job-id> --strict-schedule` or `--no-strict-schedule` on an existing job.

Via Dashboard: toggle "Strict schedule" when creating or editing a job.

Without `--strict-schedule`, `kirocrew cron add` leaves `strict_schedule` at its default of `false`, so the job takes the jitter for its frequency.

### Waiting for the host sign-in

On an edition whose tools sign in with this computer's own credential, a scheduled agent job waits while that sign-in has expired, and its owner is told how to sign in again. Each job decides this with `wait_for_host_sign_in` (default `true`, and every job made before the field existed waits):

- An agent creating a job that calls no tool needing that sign-in sets it to `false`: `cron_add(name="news-digest", message="...", cron_expr="0 8 * * *", wait_for_host_sign_in=false)`. The run then starts whatever the sign-in says; a tool that needs it fails inside the run.
- `cron_update(job_id=..., wait_for_host_sign_in=false)` changes an existing job. A held run's notice names the field, and `cron_list` shows `wait_for_host_sign_in=false` on a job that has it.
- On the Schedule page, the job form has the switch, and a held job's row offers Never wait for sign-in.

The field is offered only on such an edition; elsewhere no run waits for a host sign-in.

## Managing Jobs

| Action | Dashboard | Slack | CLI |
|--------|-----------|-------|-----|
| List | Schedule page | `cron list` | `kirocrew cron list` |
| Pause | Pause button | `cron pause <id>` | `kirocrew cron pause <id>` |
| Resume | Resume button | `cron resume <id>` | `kirocrew cron resume <id>` |
| Run now | Run button | — | `kirocrew cron trigger <id>` |
| Past runs | Executions view | — | `kirocrew cron history <id>` / `--all` |
| Delete | Delete button | `cron remove <id>` | `kirocrew cron remove <id>` |
| Delete an installer's job | Delete button | — | `kirocrew cron remove --managed-by <key>` |
| Adopt / release | — | — | `kirocrew cron adopt <id> --session-of <slot>` / `--release` |

A running agent job's panel on the Schedule page lists the Kiro Agent background jobs its run started. A background job runs for at most 2 hours, and never past the time limit of the run that started it (30 minutes unless the job sets its own); then Kiro Crew stops it, and its row says so. A run that reaches its limit with a job still going counts as failed, and its error names the job and the limit. A job that can still be stopped has its own **Stop**; in a relayed pane the list is read-only and shows no Stop. The list shows nothing until the run has a job, unless reading it fails, which shows an error instead. A `spawn_run` sub-agent's card in the Subagents panel shows the same list while the run goes.

`kirocrew cron trigger <id>` exits 0 when the run starts, 75 when the job is already running (try again later), and 1 on any other failure.

`kirocrew cron history <id>` prints the job's latest runs, newest first: start time, status, duration, run id and the first line of the error or result. `-n 50` sets how many (default 20), `--status error` keeps the runs that went wrong, `--status skipped` those that did not start, `--all` reads every job's runs, `--run <run-id>` prints one full record with its trace, and `--json` prints `{"runs": [...], "total": N}`. It is read-only and hides the same credentials the Schedule page hides. Inside an agent's sandbox the run store is not readable, so the command exits 1 there instead of reporting no runs.

`kirocrew cron list --json` prints `{"jobs": [...]}`, one object per job with its `id`, `name`, `enabled`, `schedule`, `last_run_ts` (epoch seconds) and `last_status` (`ok` or `error`); the last two are `null` for a job that has not run. It reads the job store, which a script cron can read inside the sandbox, so a watchdog job can use it to see when each job last ran.

`kirocrew cron add --managed-by <key>` registers a job for an external installer. The key is unique across the store: a second add with the same key is refused, so a re-install runs `kirocrew cron remove --managed-by <key>` first and then adds again. `kirocrew cron list` prints the key as `managed by: <key>`.

### Where jobs are stored

Kiro Crew keeps scheduled jobs in `~/.kiro/crew/cron-store/crons.json`. Before 0.15 they were in `~/.kiro/crew/crons.json`. The first time 0.15 or later starts, or changes a job, it moves the file to the new place, and nothing is left at the old one. A script that read the old path now finds no jobs, so point it at the new path. To go back to an older build, copy `~/.kiro/crew/cron-store/crons.json` to `~/.kiro/crew/crons.json`. When you upgrade again, Kiro Crew keeps `cron-store/crons.json` and sets the old-path file aside in `~/.kiro/crew/cron-history/migrated/`. To keep job changes made on the older build, copy `crons.json` over `cron-store/crons.json` before you start the new version.

### Which chat session owns a job

A job's `session_key` names the chat session it belongs to, and that one field carries one meaning: it is also where the job's output is delivered (`session="origin"` sends and script results both resolve a slot from it). A job created outside a chat — `kirocrew cron add`, the dashboard Schedule page, an onboarding import — therefore has no owning session, which is truthful rather than a defect: there is no chat to deliver into.

The consequence is worth stating plainly, because it is easy to read as a job that disappeared. A job with no owning session is outside every chat session's scope: `cron_list` from chat does not list it, and the mutating cron tools answer a deliberately vague `job not found` so the reply cannot be used to enumerate jobs the caller may not see. Those jobs are managed from the operator surfaces instead: `kirocrew cron list` and the dashboard Schedule page. Both list and manage every job regardless of owner and show who owns it: the Schedule page prints the owning `session_key` under the job's name, or says the job has no owning session. The exceptions are the jobs the Schedule page leaves out because something else controls them: a Bot's goal check-ins and its Heartbeat (their switches in the Proactive section of its Schedules tab) and the stale-wake job, which has no switch: it runs in every build but LTS and wakes a Bot only for a Dashboard field it writes that went out of date. `kirocrew cron pause <id>` on it stops every wake and stays paused across restarts, and a field with `stale_after_s: 0` never wakes its Bot. For those, `kirocrew cron list` says what controls them instead of naming the Schedule page.

A job a Bot's helper chat creates belongs to the Bot. When a chat that a Bot's thread started (directly, or through a chat it started) and that works as that Bot calls `cron_add`, the job's owning session is the Bot's thread, the same owner the Bot's own `cron_add` records. A chat the Bot started as another Bot keeps its own jobs. The Bot's chat lists it and can pause, trigger or remove it, and its results go to the Bot's chat, after the helper chat is closed too. The helper chat does not list it, and the `cron_add` reply says so. An incognito or temporary helper chat still cannot schedule a job.

`kirocrew cron adopt` is the way across that line, in both directions:

```
kirocrew cron adopt <id> --session-of chat-3-1712793600   # hand it to a session
kirocrew cron adopt <id> --session-of dashboard:chat-3-1712793600
kirocrew cron adopt <id> --release                        # back to operator-only
```

`--session-of` takes either a bare dashboard slot name or a fully-qualified session key; a bare name gets the `dashboard:` namespace added. There is no separate flag for the qualified form, because a key carrying no namespace at all could never match any session's own key and so could only ever produce a job nobody can own.

Adopting makes that session able to manage the job **and** the destination for its results — for this field those are the same fact. Ownership is asserted by the operator, so the CLI is deliberately the only surface that can write it: the MCP `cron_update` tool and the dashboard `PATCH` cannot, or a session could repoint where another job's output lands.

Because an agent can reach the CLI through bash, that restriction is enforced rather than assumed: `cron adopt` is covered by the `self-protection-cron-adopt` denied-command rule, so a session cannot claim a job for itself by shelling out once that rule is on. Like every built-in rule it ships off; turn it on in Settings → Security.

That rule is **best-effort against a shell-capable agent, not an invariant**. It guards the command. The store itself, `~/.kiro/crew/cron-store/crons.json`, is read-only to the agent's sandbox; outside a sandbox a direct edit of the file sets the same field without the rule ever matching, and the regex tier cannot see a spelling the shell has yet to expand (`$K cron adopt`) any more than it can for the rest of the catalog. The control that does not depend on spelling is the structural one: `session_key` is not writable through MCP `cron_update` or the dashboard `PATCH` at all.

An agent's shell is refused `kirocrew cron remove` as well, in every form (`--managed-by` included), and so is a `--command` job that runs it: the CLI removes any job on the machine, whichever chat owns it. A chat removes its own jobs with the `cron_remove` and `cron_remove_all` tools, and the operator's own terminal and the Schedule page remove any job, as before. Unlike the adopt rule, this refusal has no switch in Settings → Security: a switch belongs to a catalog row, which matches the command's text, while this check reads the command's words the way the shell runs them.

Ownership and delivery do not have the same reach. A job can be owned by any session namespace -- a Slack or Telegram session can own and manage one -- but only a `dashboard:` key resolves to a slot results are injected into, so adopting into another namespace transfers management without delivery, and the command says so.

If the key names no recorded session the command still succeeds but warns: a brand-new tab that has logged nothing yet is a legitimate target (delivery resolves a live slot first), so the unknown case cannot be refused — but a typo would otherwise leave the job delivering to nobody, which is the state this command exists to undo.

## Reliability

- **Failure alerts** — a failed run delivers its REASON to the dashboard bell and (when Slack is configured) to the job's channel or the owner's DM, not only to the gateway log. Covers all three job kinds and a fire-time policy denial, which is otherwise invisible.
- **Failure dedup** — a repeat of the same reason withholds the Slack DM and marks the bell as suppressed; a different reason alerts in full, and the DM returns after an hour. A `silent: true` job alerts nowhere. Both still count toward auto-pause: dedup silences the DM, never the evidence. Success clears the failure state, so a relapse alerts fresh.
- **Host sign-in wait** — on an edition whose tools sign in with the host's own credential, a scheduled agent turn does not start while that sign-in has expired. The run is held, not counted as a failure, and the owner is told once per wait how to sign in again, even for a `silent: true` job. Runs of one job held less than about an hour apart on their schedule, with room for a late start (an hourly job included), are one wait; a job held again later, such as a daily one, is told again. A manual **Run** still starts, and command and script jobs do not wait.
- **Alert threshold** — `alert_after_failures` (default 1) is how many failed runs in a row it takes before the failure message is sent; earlier failures only ring the dashboard bell. A policy denial and the run that auto-pauses the job always alert. Set to 2, a 10-minute watcher with a one-off failure pages nobody; `silent` is not the tool for that, since it also hides the job's results.
- **Zombie reaper** — a periodic sweep (every 60s) force-kills a cron execution that runs past its deadline. The deadline is per job: its `timeout_secs`, capped at 24 hours and never below 30 minutes, and for a `script` or `command` job also the time it may spend in the run queue, the fire-time gate and the claim-time vet before its own code starts. Prevents resource leaks from stuck jobs. When the kill cannot be delivered or confirmed, the run's `last_error` ends `; kill failed: <reason>` and its audit outcome is `failed`. Cancelling a run behaves the same, except that an agent starting up at that moment, which the cancel refuses and stops as it comes up, is not shown as a failed kill. The Schedule page shows a cleanly cancelled run as **Cancelled**, not **Error**, and a cancelled run sends no failure alert.
