# Event watches

## Purpose

A watch polls a place on the owner's machine or behind the owner's own sign-in, and
delivers one message to a chat, a Bot or a new chat when something new appears. It is the
pull half of inbound webhooks: loopback and local polling only, no public address.

User guide: [event-watches.md](../../../src/kiro_crew/docs/event-watches.md). It is one
driver of the paradigm in [monitor-architecture](monitor-architecture.md), for a subject
that belongs to no session. A loop that babysits one pull request from inside its session
stays a [`monitor_watch`](babysit-pr-watch.md).

## Modules (`src/kiro_crew/event_watch/`)

| Module | Owns |
|---|---|
| `sources.py` | The contract: `WatchItem`, `WatchField`, `PollResult`, `WatchError(code)`, `WatchSource`, `register_watch_source` |
| `engine.py` | Pure decisions: what is new, the bounded seen-set, the message, backoff, when to pause |
| `store.py` | `watches.json` and one state file per watch |
| `service.py` | The scheduler, delivery, pause, resume, preview |
| `executor.py` | The worker threads polls block in; also the limit of 4 polls at once. A poll that is given up (`service.POLL_TIMEOUT_SECONDS`) keeps its worker until its read returns, so a source that blocks bounds its reads together: MCP by `ANSWER_SECONDS`, local and remote servers alike, and the forges by `_READS_SECONDS` |
| `forges.py` | `github`, `gitlab` |
| `local_sources.py` | `command`, `file` |
| `mcp_source.py`, `presets.py` | `mcp_tool` and its ready-made settings |

Routes are `dashboard/handlers/event_watches.py`. The page is
`website/src/pages/settings/WatchesSection.tsx`.

## Invariants

1. **No model turn without news.** News is an `(id, version)` pair the watch has not seen.
   The first poll that works records what exists and wakes nobody.
2. **One message per poll**, however many items it found. It names 20 and counts the rest.
3. **State is saved after the message was taken, never before.** The new cursor and the
   items it covers are one write, so a source is never told to go on past an item nobody
   was told about. News a target that is full or gone did not take is kept in the state
   (`pending`) and sent at the next poll, also when that poll fails, because a later one may
   no longer find it. It keeps 1000 rows, redacted and then cut to what a message shows,
   and counts the rest. A busy chat's queue is not on disk, so each message in it stays in
   the state too (`waiting`, by the id of its queue entry). One task looks at the queues every
   5 s while there are such messages and strikes those that ran or were removed; it stops
   when the gateway does, whose queues empty without a turn. After a restart what is left is
   sent again, each message as it was: at the first check, or at the start for a watch that
   paused itself. Only a gateway killed within those 5 s repeats one. Both `pending` and
   `waiting` go once webhooks were turned off (`off_at`).
4. **A source's text is data.** The message says so, and each item is one JSON line, so a
   title cannot start a line of its own. Comment bodies, file contents and answers are
   never copied in; an item is an id, a title, a status and a link. The turn's memory rule
   and wrapping are the webhook delivery's.
5. **No approval card and no trust of its own.** The turn follows the chat's settings, as
   for every message through `webhook_delivery.deliver_message`.
6. **Nothing on the boot path.** `start_if_needed` runs after the gateway serves and makes
   one task that waits 15 s, reads one file, and ends when no watch is on.
   `register_watch_source` imports no built-in source either: an edition calls it in every
   process it composes. They load at the first lookup, and `BUILTIN_KINDS` lets a taken
   kind be refused before that.
7. **Owner only.** Every route refuses an app and an agent; a Shared Crew teammate passes
   the owner check, as on the webhook routes. A `command` watch is a command the gateway
   runs, so no other caller may name one. The six routes are also
   refused to an instance pane (`instance_pane_route_class`).
8. **The webhooks switch and scope govern watches too.** Off means no poll, no **Test**
   and no listing of an MCP server's tools.
9. **Turning it off during a poll ends that poll.** The switch and the row are read again
   after it. A watch that is gone or off, or that was turned off since the poll began
   (`cut_at`, also webhooks as a whole), sends and saves nothing. The store compares `cut_at`
   again under its lock, so a save that comes late cannot undo a pause and resume. Every
   comparison is for equality, so a clock that steps back changes none of it.
10. **Four polls at once,** the owner's **Test** included. The row and the switch are read
    again once a slot is free, so a command the owner stopped does not start. The longest
    due goes first, so slow watches cannot keep another out.

## Store

Both files sit in the webhook store's directory. That directory is hidden from every
sandboxed child and refused by the tool gate, which this store needs: whoever writes it
chooses a command and an instruction. Reads, the lock and the atomic owner-only write are
`webhooks.py`'s, so an unreadable file is an error and never an empty list.

State is one file per watch, so a poll rewrites only its own memory and a poll that found
nothing writes nothing. It keeps 5000 hashed pairs. A pair the last poll listed is never
the one dropped, so the bound must stay above the 1000 items one poll may bring. A longer
list is checked up to there, and one item, the first, says so. A state file that cannot be
read shows as an error on its own row and does not hide the other watches.

Because a quiet poll writes nothing, the time of the last check is in memory only. After a
restart the row gives none until the next check, except for a watch that paused itself: the
failure that stopped it was saved (`checked_at`).

## Failures

`WatchError.code` decides what follows. A failure is counted per code in a row.

| Code | Meaning | Pauses after |
|---|---|---|
| `auth` | A sign-in, a permission, a policy or a rule refused it | 3 |
| `setup` | A program the source runs (`gh`, `glab`) is not installed, or cannot run | 3 |
| `target_unavailable` | The chat, Bot or agent is gone | 3 |
| `not_found`, `invalid` | The settings do not fit what is there | 6 |
| `rate_limited`, `unavailable` | It passes by itself | never |

`webhooks_off` answers only a check the owner asks for. The page names each code in the
reader's language (`watchText.failureText`) above the gateway's own words.

The interval doubles per failure, up to an hour. A pause stores its code in
`paused_reason`, shows on the row, is audited and rings the bell once, with a note that waits
on the person until the watch is resumed or deleted. Resuming after a
failure keeps the seen-set, so missed news arrives, and that pause leaves no `cut_at`, so a
message already queued still runs; resuming after the owner's own pause
starts again from what is there.

## Sources

- **`github`, `gitlab`** call `github_runner.run_gh` and
  `monitoring.gitlab_merge_request.read_gitlab_api`, with the sign-in of those CLIs. `run_gh`
  pins `GH_HOST`, and with a host set `gh api` reads a public repository without a sign-in. A poll
  reads list endpoints only. A list sorts by last update, so an old request surfaces when
  someone comments on it; the cursor holds each request's version and the start time to
  tell that from news. The version is the commit, the state and when the watch first saw the
  two together, so a request opened again at the same commit is news. An old request it had no
  version for is news when it is open and the first poll saw every open one (`complete`):
  it was closed then. Otherwise it is recorded as quiet and is news once its version changes. Each list is read back to where the last poll ended, at
  most 4 pages; when more is left, one item says so. A run that is started again keeps its
  place, so two pages of runs are read each time: one older than the 200 latest failed runs
  is not seen to fail again. GitHub keeps comments in three lists: on the code
  (`comment:`), the conversation (`conversation:`, the issue comments whose address is a pull
  request) and the reviews' own text (`review:`, per pull request only, so a watch on the
  whole repository does not see it; a review without text is news through its comments on
  the code, and one without a time is a draft that is not sent). For one GitHub request, failed checks are its check runs and its
  commit statuses. The first poll reads one page of each
  list and up to 400 open requests, the most recently updated ones. With more open it says
  so (`PollResult.partial`), and the row and **Test** show it.
- **`command`** runs through `hooks.run_script_hook` under the event name `EventWatch`:
  the `capabilities.script_hooks` scope, the denied-command rules, the sandbox, the clean
  environment, the time limit and redaction are that function's. A nonzero exit is a
  failure, not a change, and so is output that function had to cut (64 KB). It runs under the
  key `cron:event-watch`, as an MCP call does, so a profile for unattended runs narrows both.
- **`file`** compares a hash up to 10 MB, then size and time. It accepts a regular file
  only, and reads through `hooks.safe_read_prefix`: a path `security.is_sensitive_path`
  protects is refused when the watch is made and again at every poll.
- **`mcp_tool`** calls through `cron_script_mcp.KeptMcpServers`, so server resolution,
  launch rules and switched-off tools are the script cron's. Before each call it runs the
  agent's tool gate for `@server/tool`; a deny refuses, and so does a gate that
  cannot be read. A call the gate would ask about runs, as in a script cron. The tool must
  carry `readOnlyHint: true`, checked at every poll and not only when the watch
  is made. Crew's own `kirocrew-*` servers are refused.

`command` and `file` have one item whose version is a count. A hash as the version would
make a file that returns to an earlier content look already seen.

Field names (`server`, `tool`, `arguments`, `items`, `id`, `version`, `title`, `url`,
`status`, `on`, `match`, `skip`, `actor`, `self`) are those of the proposed Bot watch
source, so one description of what to look at serves both.

## Adding a source

Implement `WatchSource`. A built-in one goes in `sources._load_builtins` and `BUILTIN_KINDS`, and gets its
translated labels in `watchText.ts`; an edition calls `register_watch_source` once per
process when it composes its platform, and its own labels are shown. `validate` runs before anything is
saved and raises `WatchError("invalid", …)` with text for the form. `poll` runs on the
gateway's loop: block only inside `executor.run_blocking`.

## Tests

`test/test_event_watch_*.py` and `website/src/pages/settings/WatchesSection.test.tsx`.
