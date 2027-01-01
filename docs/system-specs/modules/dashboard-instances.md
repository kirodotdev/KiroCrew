# Bot dashboard instances

A template is shared. An **instance** is one Bot's copy of one template, and the
copy is the whole design. A built-in template shipping a new version does not change
what a Bot's Dashboard tab shows, and a Bot editing its page is editing its
own copy rather than everybody's template.

The instance store is two modules and one route, each with one job:

| Piece | Where | What it owns |
|---|---|---|
| registry | `dashboard_templates/catalog.py` | the built-in templates and the operator's own, one loader |
| instance | `dashboard_templates/instance.py`, with `instance_adopt.py` for the adopt-only-while-empty form, `instance_read.py` for the link-refusing opens of a reader without the lock, `instance_history.py` for the history fold's pure steps, and `instance_remove.py` for the import card's Undo of an adopted page | the copy, its versions, rollback, state, history |
| route | `dashboard/handlers/member_dashboard.py` | what the frame reads |

The agent-facing surface is separate and MCP-only: `dashboard/handlers/agent_panel_dashboard.py`, behind the `dashboard/handlers/agent_panel.py` facade, serves the `/api/agent-panel/dashboard/{fields,types,write,save,templates,preview,apply,rollback}` routes (`record` and `snapshot` have their own modules, `agent_panel_record.py` and `agent_panel_snapshot.py`), `dashboard_agentic.py` checks and records agentic field writes and the mistake book, and `dashboard_feed.py` is the O(fields) subscription channel a filled page reads fold values through.

An array or object field is emptied with `dashboard_write` `clear: true` and no
`value`. The MCP server (`mcp_panel.py`) reads the field's declared type from the
`/api/agent-panel/dashboard/fields` route, then posts `value: {}` for an object field
and `value: []` for any other field, so the write route and its body schema
(`DASHBOARD_WRITE_SCHEMA`) see an ordinary write and type-check it the same way; the
tool's own argument schema is `DASHBOARD_WRITE_TOOL_SCHEMA`. The MCP server does not
refuse a clear for the field's type or source: a string, number or boolean field, a
fold-sourced field and an unknown field all reach the write route, which refuses them
(`wrong_type`, `field_not_agentic`, `unknown_field`) and records each refusal in the
mistake book. When the field list cannot be read, the server posts `value: []`, so
emptying an array field does not depend on the fields route. The flag exists because
an MCP client can drop an empty list, an empty object or a top-level null from a tool
call's arguments before the server reads them, so `value: []` or `value: {}` arrives
as no value at all and is refused as missing; a boolean arrives intact.

`dashboard_fields` takes one optional argument, `names` (`DASHBOARD_FIELDS_SCHEMA`).
With it, the MCP server keeps only those field rows and the mistake-book rows whose
`field` or `use_instead` is one of them, and adds one line naming each name the page
does not have, followed by the page's fields. The route still returns the whole page;
the cut is made in `mcp_panel.py` before the reply is rendered. Without `names` the
reply lists every field, as before.

The sharing and snapshot modules are designed in the RFC and built behind the surface
that calls each -- a chooser, an export button -- because a module with no caller is
one nobody can review against a use. Neither is in the tree yet, so this table names
no file for them: a path to a file that does not exist reads as a broken document
rather than as work still to come.

The template FORMAT is `dashboard_templates/manifest.py` and nothing here restates it:
every path above -- a built-in, an edited copy, a restored version, and the imported
file a later phase adds -- goes through `load_template` or the `parse_manifest` +
`check_parity` pair it is built from. One loader means one place a malformed template is
refused, and it is why an agent-written page cannot become a dashboard that renders an
unowned empty cell.

## Three versions never mix

Each is spelled out and none is called "the" version, because conflating any two
produces a page a reader cannot place:

**Template version** is the version of the template that was copied. Frozen at adopt.
An edit never moves it: editing a copy does not make the Bot the template's author,
and advancing it would make the instance claim a parity with a template it no longer
matches.

**Instance version** is the copy's own counter, `+1` per accepted change. It never goes
backwards -- see the rollback rule below.

**Data seq** is the crew-log position the rendered VALUES were read at. It belongs to the
data channel; `instance.py` neither reads nor stores it, and a snapshot is the only place
all three appear together.

## A rollback moves forward

Rolling an instance at version 2 back to version 1 writes version 1's payload as version
**3**. Rewinding the counter would make the instance version ambiguous -- two different
pages would both have been "version 2" -- and a client caching by version would keep
serving the page it was told was replaced. The restored payload is re-checked before it
is committed: it passed when it was written, and a format since tightened must refuse it
rather than install a page that no longer loads.

Payloads are kept per version under the member's own space, which is what makes a
rollback a read rather than a reconstruction. `MAX_RETAINED_VERSIONS` bounds them, and a
rollback to one that has aged out says which versions are still kept instead of silently
restoring the oldest it has.

## Refresh scripts follow the version in force

A package may carry a `refresh` list (`artifact_store/dashboard_refresh.py`): up to four
`{type, every_min, script}` entries, each Python source defining `def refresh(ctx)` that
writes `custom.latest.<type>` with `ctx.crew_log_append`. The list is part of the
layout fingerprint, so a script change is a new version and a rollback restores the
older script with its page. `dashboard_save` stores it (left out, the stored list is
kept, as `widgets` is) and runs the same body scan a `cron_add` script gets. A script the Schedule page would show masked (credential-shaped text, such as a token in a URL; an ordinary https address is shown as it is) is refused, since the owner could not review what they turn on; a granted refresh job is checked against the page's digest before its grant's pin.
When a page refresh and a user's own script cron both write the same type, the
record folded last wins: `custom.latest.<type>` keeps one row per type and each
write replaces it, whoever the writer (`projection_dashboard`).

Only the applied version runs. After `dashboard_apply` (a package or a template),
`dashboard_rollback` and the person's Keep of a previewed page,
`dashboard/page_refresh.sync` writes each entry of the version in
force to `crons/dashboard-refresh/<slug>/<sha256>.py` (named by its source's hash, so an
unchanged script keeps its file and job across versions), keeps one script cron
per entry under installer key `dashboard-refresh:<slug>:<type>` bound to the Bot,
running every `every_min` minutes, and removes every other job and file of that Bot. A
job's `script` spec spells the data home `~/.kiro/crew/crons/...`, so it stays under
the cron store's 200-character cap however long the data home's path is.
A template page or a released package has no list, so it leaves no job. Jobs are
matched by their key and script. Every job whose key starts with `dashboard-refresh:`
is a refresh job (`page_refresh.under_prefix`): it runs only through the refresh gate
and the launcher's digest pin, never as an ordinary script cron. It belongs to a page
only when its whole key parses (`page_refresh.job_owner`, over `parse_managed_key`):
a slug and a type in the custom-record grammar with no `__`
(`dashboard_refresh.refresh_type_syntax_ok`), by syntax alone, so an edition's
redactor change never turns an installed job into an ordinary cron. A key under the
prefix that does not parse (`dashboard-refresh:atlas:ci:nightly`) names no Bot: no
sync, start-up sweep or Bot delete removes it, no Heartbeat starts it, and every run
of it is refused (`MALFORMED_KEY_ERROR`), and so is a well-formed key for a Bot the
roster, read whole, does not hold. A command or message job under the prefix is
refused before its kind's own checks (`NOT_A_SCRIPT_ERROR`). A type the current
redactor would rewrite is refused at fire and claim (`MASKED_TYPE_ERROR`), and a
refresh job with no digest to pin is never launched (`UNPINNED_ERROR`, uncounted, with
no changed-script alert, since no digest was compared). Today's edition policy (the redactor on a
type, the cron body scan, the Schedule mask) is checked where a package is WRITTEN
(`canonical_package_content`: the save, apply of the Bot's own package, artifact
writes, and an artifact revert, whose target bytes arrive from its caller and pass the
same policy in `revert_package`), never where a stored one is READ (`parse_package`,
shape only): a stored type
a policy change masks leaves the page, its fields, snapshot, start-up sync, Bot delete
and rollback working, the save reads its binding from the decoded snapshot
(`decode_package`, on a record whose kind is still `dashboard`, and writes fenced on
that read's token and kind under the store's lock, `expected_kind`), so `refresh: []`
or a renamed entry repairs it, and a save that
leaves `refresh` out is refused saying so, while the run gate refuses the job. The rule
is policy on write, and again at run time: the fire and claim gates (one function,
`page_refresh.run_refusal`) apply today's body scan and Schedule mask to the script
body the job runs (`script_refusal`: one read, the digest, then policy on that same buffer, over `dashboard_refresh.script_policy_refusal`,
the save's own check); every turn-on refuses the same, decided under the cron store's
lock on the record it reloaded (`CronService._enable_job_locked` raises
`CronTurnOnRefused` from `page_refresh.turn_on_refusal`: the Schedule page answers 409
`refresh_script_refused`, and `kirocrew cron resume`, MCP `cron_resume` and the Slack
command refuse with the same reason; the schedule API answers 404 `not_found`, as for
any job its caller does not own, and the job stays off); and the launcher applies
the same policy to the verified bytes it sends to the child (`policy_refused`,
uncounted, no changed-script alert). So a body stored under an older policy and
brought back by a rollback, Keep, a start-up sync or a file written back never runs
and never turns on. Their stored `member_id` is the cron store's
resolved id for the Bot, a paused or auto-paused job stays paused with its history, and
a job whose interval alone changed is rescheduled in place (`update_job_async`), keeping
its id, history and on/off state.
A new or changed script's job is added OFF: a Bot-written script runs on the gateway
host, so it runs only once the owner turns it on (the Schedule page, an owner-only
write), as a `cron_add` script waits for its approval card; an unchanged script keeps
its job and with it the owner's earlier yes. That yes is to the bytes the file name
hashes: `crons/` stays writable by agents, so `page_refresh.script_refusal` refuses (ahead of any recording or pause skip, so the owner is told) a
run whose file no longer matches its name (or is gone, including gone between that check and the path's resolution), inside `mcp_cron_vet.vet_job_at_fire_time` before the script path is resolved,
(fire time and claim time, so a scheduled run, a Heartbeat and a Run now alike), and the
run fails with that reason; a refresh job that is off is refused there too, so a
"Run now" on one still waiting for the owner runs nothing. So is a job whose type and script
the page in force does not declare (`RETIRED_ERROR`), so a job a failed sync left behind
runs nothing; a removal that fails part-way still stops the runs of the jobs it removed. Integrity reads use the
guarded reader (`safe_read_file_bytes_nolink`, bounded and inside `crons/`). Applying the page again writes the package's bytes back,
and a job that was on goes off first, before the write: its yes may have been given to the
swapped bytes, never these, and a sync that fails part-way leaves no job on bytes the owner did not see.
The launcher closes the last gap: `cron_exec` passes `page_refresh.expected_digest`, and
`run_script_sandboxed` reads the file once, checks the digest on those bytes and sends
those bytes to the child over its stdin (`cron_script_verified`). No file is reopened
after the check and the run imports from no folder, so a swap after the check runs
nothing it did not verify, and a module planted beside the live file is never imported. A missing file is
refused the same way, and a refused run writes no failure record onto the page
(Schedule's row says why). A file gone between the checks and the launcher is the same
integrity refusal (`integrity_refused`), never a counted failure. A run of a retired job is stopped
(`end_removed_runs`). Files no entry names are deleted last, and a sync that
fails part-way leaves each remaining job its file. Only names this module writes
(`<sha256>.py`) are ever deleted, so a helper kept in the folder stays (the folder is the gateway's own and may be cleaned: a user cron pointed at a file in it can lose that file), and every
write, listing and delete goes through the folder pinned from the data home down with no
link on the way (`platform_compat.pinned_directory`, from the data home's real path, since the owner may
make the data home itself a link): `crons/` is writable by agents and
the sync runs outside their sandbox, so a planted link refuses the sync instead of
pointing it elsewhere; Keep's reply names such a failure
under `refresh`.
Apply, rollback and Keep tell an open tab (`dashboard_instance_changed`) only after the
sync, so a tab that refetches finds the new scripts written. Syncs of one Bot run one at a time, each reading the version in force inside its lock,
so the later of two transitions installs the newer version. Apply, rollback and Keep hold
that lock across their commit and their sync (`page_refresh.transition`, `sync(held=True)`;
the locks are held weakly per event loop, so holders and waiters share one and an idle
one is dropped),
so each reply counts the scripts of the version it committed; a commit by another process
between the two steps is not covered. Every step that decides, writes or deletes from
the cron store's job list reads it strictly (`list_jobs_async(strict=True)`): the sync,
the start-up sync, the Heartbeat and a Bot's removal stop on a busy or unreadable store
before they count a job or touch a file, rather than deciding from a cache another
process (the CLI) has changed since (`page_refresh.strict_jobs`); a store file that is gone
while the service still holds jobs stops them too, since the next save would write those
jobs back. The strict read decides that under the store lock (`_synced_snapshot` raises
`CronStoreUnreadable`), so a save that lands after the read, such as a Schedule create
on a store with no file yet, is not taken for a moved-away store. The Refresh bar's press is such a step: its one deciding read is
`strict_jobs`, inside `run_page_refresh`, which keeps the enabled jobs. The store
decides its answer first, then what the scripts did; a press is spent (the next one
inside 30 s answers 429 `refresh_too_soon`) only when a script started:

| Store | Any script outcome |
|---|---|
| busy (a save holds the lock) | 503 `refresh_store_busy` |
| unreadable (its last load failed), moved away (the file is gone while jobs are held), cached only (the old-location store is not moved yet) | 503 `refresh_state_unreadable` |

| Store fine, and the scripts… | Answer |
|---|---|
| all, or some, started | 200 |
| none: any refused by a gate (policy, changed bytes, a missing file, a retired job) | 409 `refresh_refused` with `reasons` |
| none and none refused: one on and idle did not start (a restart holds new claims, or its check failed) | 503 `refresh_start_failed` |
| none otherwise: each off, already running, or the Bot has none | 409 `refresh_not_started` |

The rows are in order: the first that fits answers. `reasons` is each refusal's own
text once (from `run_page_refresh(refusals=)`). A press where some started says nothing
of one refused. Its scheduled run meets the same gate, which writes the reason on its
Schedule row (`cron_exec` sets `last_error` to the gate's text) and records no failure
on the page. The bar shows a changed or missing script from its file (`changed`,
`missing`); a policy or retired refusal shows only on Schedule.
After a start, a records read that fails answers 503 `refresh_state_unreadable` with
`started` and what is left of the window (`wait_s`), and the press is spent.
`test_a_press_answers_one_way_for_each_store_and_script_outcome` covers every cell.

The bar never builds or waits for the `custom` fold: it reads only what is already
folded (`cold=False`), in the state read and both press read-backs; the page's own read
builds it. The bar's state read only shows, so it
reads the cache (`refresh_jobs(strict=False)`) and a save in progress does not make it
flicker. Types that differ only in
case are refused, so a page never declares two sources a person cannot tell apart. A type the
credential redactor would rewrite is refused too, since types are served to the page's
readers and name its jobs. A page that names no Bot (a root session's own page, keyed `session:<digest>`) has no refresh scripts, so `sync` reconciles nothing for it. The sync is
idempotent; the scheduler's start runs it for every Bot (`sync_all`, which changes nothing while the roster is unsure) and removes the
jobs and scripts folder of a Bot that is gone. The ROSTER decides which Bots exist
(`member_roster.roster_slugs`, the base of the delete path's `_member_slug_is_claimed`),
never a DM binding, so a Bot whose DM was never opened keeps its jobs and is synced. A
roster that cannot be read whole, may miss a crew (an identity that does not resolve, a
repaired `agents` section, a config layer unreadable or read as absent), or reads empty
removes nothing (the delete path's check answers claimed for an unreadable or incomplete roster; an empty one costs at most the one Bot being deleted, as main's check documents), and each removal is decided again under the Bot's sync lock. A
pinned page that cannot be read, or a record whose `package` pin is not well formed
(`Instance.package_malformed`), or one behind a link (which the store reads as no
record), changes no job; one Bot's failure is logged and the rest go on. A gone Bot's
scripts folder left with no job is not swept: no job runs its files. Deleting a Bot removes its jobs with its goal
check-ins, and `kirocrew agent delete` reports each as a `page refresh job`. A failed sync does not undo the apply: the reply's `refresh` names it.

A run that cannot record is SKIPPED when the cause is the recording side, so no switch or
outage pauses a healthy job or raises an error: the previous outcome stands (`run_skipped`),
Schedule's run row says why, no failure is counted or reset, no alert is sent, no denial is
audited by the cron runner (the record door still logs its own refusal) and no failure record reaches the page. That covers the Crew Dashboard or the crew
log off when the run comes due or while it waits for a worker (`run_refusal` answers a
`page_refresh.RefreshSkip`, which both of `cron_exec`'s gates, fire time and claim time,
settle by its type through `settle_skip`, never by its text); either switch turned off during
the run, the gateway not answering the record call (`gateway_unreachable`), no crew-log unit for the thread yet, the Bot's identity unresolvable or not persisted (an older Bot's run carries no member id, `cron_not_member_bound`), or a crew-log
append failing (the door's code rides in `ctx.crew_log_append`'s error, and the settlement,
`page_refresh.unrecorded_reason`, reads the run's own terminal error, so a script that caught
the refusal and then failed some other way still counts); and a paused Bot, whose schedule
`cron_fire` skips before anything runs, or one paused while its run waits for a worker,
which `run_refusal` skips at claim time with `bot_pause.PAUSED_SKIP`. A REFUSAL stays a denial (`fire_time_denied`, an
error row in Schedule and a denied audit, still never counted): a changed file, a job that is off, a
page no longer in force (`RETIRED_ERROR`, a job a failed sync left behind until the next
sync removes it), a page in force that cannot be read (`UNREADABLE_PAGE_ERROR`, which no
sync removes a job for), a fire-time policy, and a file whose digest the
launcher refuses (`run_script_sandboxed` answers `integrity_refused`). Refresh jobs are
silent, so a refusal sends no alert, with one exception: a script CHANGED after the
owner's yes (the file holds other bytes, is over the size cap, or is a link put at its
name, `page_refresh.script_changed`; a file that is gone or unreadable is refused on its
own reason, `MISSING_ERROR`, with no alert, and its failure hash differs, so it never
hides a later change) is a sign someone else wrote it, so the owner gets the cron failure alert (bell and DM,
"Blocked: its script changed after you approved it") whatever `silent` says: one sounding alert and DM per
reminder window (a repeat adds only main's quiet bell row) (`_alert_cron_failure(changed_script=True)`), told in the gates' words
(`TAMPERED_ERROR`) whichever place finds it first, so one changed file is one denial and
one alert. Fire, claim and launch tell it as they refuse it. The Heartbeat and every
sync (start-up, apply, reapply, rollback, Keep) tell it before anything is repaired
(`page_refresh.report_changed`, grouping one pass's jobs by file): the cron service
writes the same uncounted denial on every enabled job of that file under the store lock,
then sends one alert through the gateway's hook (`set_changed_script_alert`) after the
lock and off the caller's path, then keeps the alert's failure hash, so the same change
on the same job is not sent again; nothing is dispatched. The hash is the alert text's,
which names no digest, so a second, other change of one job inside the reminder window
is not told again; two jobs on one file found in two passes may be told twice (the safe
side). A gateway that dies between the denial and the alert leaves the denial in
Schedule, with no alert. Nothing ran, so the denial clears the earlier run's output and error kind (a usage-limit
hold would show it as held, not refused); the result's time stays. A sync tells an outgoing job too (one whose script the page no
longer names) before it removes the job and its file. A file whose denial could not be
written is not repaired by that sync, and an outgoing job on it is not removed, nor its
file deleted, so the change stays for the next finder; that sync finishes the other
jobs and then fails, so Apply, rollback and Keep say the sync failed (the person's
Keep shows a warning under its outcome line to restart Kiro Crew, whose start-up sync retries it)
and start-up logs it and goes on; a second report of a job whose
alert is still on its way sends nothing; the alert's hash is kept only while the job
still holds that denial; and the Heartbeat and the launcher report from the read that
decided, never a second one. Three known limits change only when or how often the owner
is told, never whether a changed script runs: the launcher reads the file once, checks
its sha256 against the approved digest and today's policy on those exact bytes, and
sends only them to the child (`cron_script_verified`; pinned by
`test_cron_script_verified.py::test_a_file_that_no_longer_matches_runs_nothing`,
`::test_a_pinned_body_todays_policy_refuses_never_reaches_the_child` and
`::test_a_pinned_file_gone_before_launch_is_a_refusal_not_a_failure`). First, the sync,
the launcher and the fire-time vet each read the file, so a file changed between two
reads is refused by the later one and may be told late. Second, a scheduled tick's alert
does not go through the pending set, so it can repeat one a Heartbeat or sync still has
on its way. Third, an apply that renames a type after the old job's denial could not be
written still removes the old job and its denial; the new job is added OFF until the
owner turns it on
(`test_dashboard_page_refresh.py::test_a_new_or_changed_script_waits_for_the_owner_and_an_unchanged_one_keeps_its_yes`).
A link put at the name after the claim check and pointing at the approved bytes runs
those bytes at launch with no alert; the next fire-time vet refuses the link and tells
it.
A Schedule turn-on of a changed script is refused to the owner in its own
answer. A new version the Bot applies is a new file under a new name, never a change. An apply that turns a swapped job off says so in its
reply (`turned_off`, counted only for a job that stays: one a renamed type replaces is
the `added` job), as it says a new script waits for the owner. A resolver error on a refresh
file (gone, a link outside the script roots, a link loop) is the same changed-script
refusal at fire, claim and launch, never a counted failure, when the file no longer holds
its bytes; over intact bytes the resolver's own error stands, so no false alert. While a Bot is paused its schedule runs nothing, a changed file included; the first tick
after Resume refuses and alerts. A Heartbeat starts only
jobs it can run: one it would
refuse or skip is left for its scheduled tick, which writes the row, except a changed
script, which it reports at once (above). A real script error and a
record the door refuses for its content count as failures, and an ordinary script cron keeps
every failure.

The jobs run on their schedule, on each Heartbeat (`run_page_refresh`; a Heartbeat whose
model wake waits for a host sign-in still runs them, `goal_reminder.refresh_without_wake`), and when the
person presses the Dashboard tab's **Refresh data** button (`POST
/api/members/{slug}/dashboard/refresh`, the press the host owner's alone (a Shared Crew teammate, who reads the bar, is refused: `require_owner_dashboard_request(host_only=True)`), one press per 30 s per page;
`GET` returns each script's latest `at`, `stale_after` and `failed_at`, the label of the
field bound to its whole record (`latest.<type>` or its `.data`; one bound to a part, such
as `latest.ci.data.failed` "Failed", names no source), and the seconds left before the next press). The state read marks an off job `off` and names each source's `job`, and the owner's
bar links an off row straight to that job in Schedule (`/schedule?job=<id>`). Each notice
has its own row below the ages and the button. Both steps are the owner's, so the bar shows a teammate (or a viewer not yet
known to be the owner, `useViewerIsNotOwner`) the ages with no button, and an off job as
waiting for the Crew's owner. When the page in force, its records or its jobs cannot be read, the read and the press answer 503
`refresh_state_unreadable` and the bar shows its read-failed notice, never "no scripts" or "no data". A cron store that cannot be read fails the read only for a page that declares refresh scripts; a page with none has no bar. Records not built yet (`SlotFoldNotReady`: after a start, or a fold too large to keep) are no error: each source keeps its on/off state and the Refresh button, with no age (`aged` false, the row names the source alone) and never "no data yet"; while any source has no age the bar reads again every 5 s (`UNBUILT_POLL_MS`, a read of unbuilt records costs nothing), so the ages appear soon after the page's own read builds them; past a minute of no age (records too large to keep never get one) it falls back to its normal poll (`UNBUILT_POLL_FOR_MS`). The countdown and the press answers do not depend on those records. A job is a source's only while it runs the page's current script for that type, so a retired one a failed sync left does not stand in for it. The state read reads the page in force once and matches jobs and builds sources from that one read. A press that starts nothing makes the same read before it answers, so a page, store or records that cannot be read answer 503 `refresh_state_unreadable`, not `refresh_not_started`; a press that does start answers with `recording` and `paused` as it found them. The countdown shows only while some source can run, and a script's error rides in the "Ask the agent" draft fenced as data (`buildErrorPrompt`), never in the request's own words; and a failed read's notice stays up through the bar's next poll (`useHeldReadError`). A source whose job was deleted in Schedule reads `missing`: it is stopped like a changed script, with one notice asking for the page to be applied again, and the button is not offered for it. A press that answers it after its scripts started (`started` in the body) spent its 30 s, so the bar holds the button and reads the state again rather than saying the press failed. A press on a paused Bot answers 409 `refresh_bot_paused` and spends nothing (its schedule skips every run, so nothing would start), and the read's `paused` holds the button with a line saying so; a press on a cron store that cannot be read answers 503 `refresh_state_unreadable`; a press that starts no job (each off or already running) answers 409 `refresh_not_started` and does not
spend the 30 s. The bar shows a failing script, a failed read and a refused press as
error notices. Each source has one repair line: a changed script's notice, else a failing
one's (its raw error goes only into the agent prompt), and a source with a notice gets
no turn-on link and no "owner turns it on" tail on its row. Every notice offers "Ask the agent" (`errors-use-error-notice`): staged in the Bot's
own chat box, or a navigation through the Members page's leave guard.

The owner turns a job on, and reads its source
before that, on the Schedule page: the job row's source view checks the file against
the digest its name holds and refuses to show bytes that do not match
(`cron_script_source`). A run's outcome is Schedule's run row; a failed run also writes
its failure onto the page (`record_cron_failure`), a refused or skipped one does not.

## Summary fields run a model only on change

A package may also carry `summaries` (`artifact_store/dashboard_summaries.py`): up to
four `{name, from, prompt}` entries, `from` naming refresh types of the same package,
versioned like `refresh`. `dashboard/page_summaries.run_due` runs on each Heartbeat and
after each script record lands (the record route schedules it): it hashes each
summary's inputs (the latest `custom.latest.<type>.data` of its `from` types) and calls
the configured `background` model (`run_bg_oneliner`) only when the record the page
shows was written for other inputs. One run per Bot at a time.

**Off until the owner turns it on.** A summary's yes is standing consent to send the
Bot's page data to a model with no one watching, and data sent cannot be recalled, so it
is off until the machine owner turns it on, as a refresh script is (Bolin's choice,
on Slack). Turning one on is the `members.dashboard_summary_on` row of `OWNER_RULES`
(`shared_crew/teammate_rules.py`, a security reason), held in the route because only the
body tells a turn-on from a turn-off; a Shared Crew teammate may turn one off, which only
takes the consent back. The yes is to its definition (`definition_digest`: name, sources and
prompt), so a changed prompt or source is off again until it is turned on. It is kept
in `crew-panels/<slug>.dashboard-summaries-on.json` (`turned_on`, `turn_on`), which only
the gateway writes and every sandbox masks, so a Bot's shell cannot turn its own on.
No other record in that directory can share its name: a panel record is
`<slug>.json`, every other per-Bot record `<slug>.<kind>.json`, and a slug holds no
dot. Only the page in force's definitions are kept, and deleting the Bot drops the list
(`forget`). The one reader, `turned_on`, is strict: only a missing list is empty, and
one that cannot be read raises `TurnedOnUnreadable`, never "off". The bar's state read
then answers with its refresh rows as they are, no summary rows and
`summaries_unreadable`, and the bar shows its read error where the summaries go, with a
**Retry** that reads the state again and starts no script;
a pass skips, with no prompt and no blank; a write is not made; and a toggle answers the
same 500 and leaves the list as it is, so one toggle never drops the other summaries'
yes. Before the yes none
of the summary's sources is read, noted or sent (`_run_once` filters, and
`_still_wanted` checks again once the session is had, for the owner's yes and today's
policy both, `_effectively_on`). Each prompt between that check and the send holds a
permit in memory (`_pending_send`, `_Permit`). It is void once the Bot is deleted
(`forget`), its page commits (adopt, apply, rollback, in `instance._commit`, before the
new record is published), or a toggle takes its yes back (an off, or a definition the
page in force no longer holds); nothing makes a void permit good again, so a turn-on
after a turn-off starts a fresh pass instead. At the gate it is void too when the config
snapshot the gateway holds (`live.snapshot()`, where a Bot deleted from the CLI lands
on the watcher's next poll) or the installed credential policy that redacted its inputs
is another object than when the session check began (taken before it, and a check
during which either moved refuses the send, and the run goes round once more under
the state in force then (`_StateMoved`, once per run), so an unrelated reload never
leaves the only update unsent). The model is picked from the config the gateway holds
(`live.snapshot()`, a disk read only with no watcher armed), the one the check and the
gate compare against, and a check that finds another config there refuses the send the
same way, so the run picks again: both are replaced whole when they change,
so the comparison is by identity, with no disk read (`_held_state`, declared in
`platform.context.PEEK_CALLERS`). The session check reads the page
and the yes under their write locks, after the permit is held, so a commit or a
turn-off is either read there or voids it. The next tick asks again under what is in
force then. That gate stays in memory: the transport calls it on the event loop
under its write lock, where no file is read. The bar's state read takes ONE read of the page in force, and its refresh rows and
each summary's definition, digest and labels come from it, so one answer never pairs
two versions. It lists each summary
(`summaries`): whether it is on, whether today's policy refuses it (`refused`: it does
not run, its row reads "blocked by the security policy and not running", and the owner
keeps only **Remove approval**, which takes a saved yes back), and the sources (by the labels the age line shows) and prompt
the yes is to, scrubbed, which its row shows so the owner sees what they turn on;
beside it `summary_calls_an_hour` (24). The owner's row of a summary that is off or on
says what it costs, in one sentence ("Uses model credits only after a change in
{{sources}}, at most {{calls}} calls an hour.", worded so the number of sources does not
matter): it is the consequence the owner must see before
acting, so it stays on the row; an off one's **Turn on** has a tip saying it writes a
short text on the page, and an on one ends in **Turn off** (`POST /api/members/{slug}/dashboard/summaries/on`, `{"digest"}`, with
`"on": false` to turn it off: the digest alone names the definition, since the name
the bar shows is scrubbed; checked and saved under the page's write lock, 409
`summary_changed` when the page holds no such definition, 503 `summary_busy` while an
apply holds the lock; an agent is refused both, and a turn-on takes the row above, so a
Shared Crew teammate is refused it. Each toggle is written to the security log under the same
locks, off the loop (`turn_on`'s `audit`, critical): a turn-on only once its record is
written, else 500 `summary_not_audited` with nothing saved, since the yes is a standing
grant to send data; a turn-off always, its record after, logged if it fails; a toggle that
saved queues a summary pass at once, so a turn-off blanks the field without waiting for
a Heartbeat or a refresh record). The bar asks `useOwnerOnlyAction` for that row: a
teammate sees each row on or off, with **Turn off** on an on one and no **Turn on**.
A refused toggle whose summary the read after it no longer lists (an apply replaced its
definition) is said at the bar, with a dismiss, since no row is left to say it under.

**What the page shows, on and off.** Every write goes through one door,
`_record_if_current`, under the page's write lock: text (an answer, the over-budget
note, the shared-session note) needs the summary effectively on there (turned on and
not refused, `_effectively_on`), and a blank needs it off or the field to show another
definition's text, so a reply that arrives after **Turn off** is dropped and a turn-on
racing the clean-up keeps its answer. Each record carries the definition that wrote it
(`data.definition`), so the record itself says whose answer it is, after a restart too.
A field showing text of an off summary, of another definition (the name kept with a new
prompt or source), or of no noted definition (an older record) is blanked on the next
pass (`_clear_answers`), with no model call; one pass runs per Bot at a time, so no
answer of its own lands between the read and the blank. Until then the page does not
show it: the live page's one value reader (`LivePage._values`, the first paint and every
frame) withholds a field bound into a summary's record whose `data.definition` is not
the page's definition of that summary, so it reads as missing; the blank is still
written for the other readers of the fold (an agent's `read_fields`). Each pass of a page that has
summaries reads the fold once, already built (`cold=False`), as the refresh bar does.

| State \ event | Turn on | Turn off | Reply arrives | Gateway stops | Policy changes |
|---|---|---|---|---|---|
| Off | yes saved; a pass writes once its inputs are there, a call is left and the Bot is not paused | nothing | (none in flight) | nothing | stays off |
| On | nothing | yes dropped; a pass blanks | written with its definition | the record keeps its definition | off: next pass blanks |
| Refused | yes saved; nothing runs | yes dropped; blanked | (none in flight) | nothing | allowed: runs, as On, if yes saved |
| Reply in flight | its permit stays void | permit void: not sent, or not written | written only if on | lost; nothing written | not sent (another policy) or not written |
| Shared-session notice | nothing | next pass blanks | (no call) | the record keeps its definition | next pass blanks |
| Name kept, new definition on | runs; the old text is blanked first | old text blanked | an old definition's is dropped | old text blanked once | as Off or Refused |
| Name kept, new definition off | as Off | old text blanked once | (none in flight) | old text blanked once | stays off |
| Record with no noted definition | as On | blanked once | written with its definition | blanked once, then its own answer | blanked once |

Each cell that writes is a test in `test/test_dashboard_page_summaries_states.py`, or in
`test/test_dashboard_page_summaries.py` where one already pinned it.

**Call limit.** A Bot's summaries make at most `CALLS_PER_HOUR` (24) model calls in any
`WINDOW_S` (one hour), 576 a day, counted for the Bot and not per summary name, so a
renamed summary adds none. Each call takes its place in the book before the prompt is
sent (`_book_call`, in `run_bg_oneliner`'s `confirm_session`, off the loop), counted
from the latest the prompt can go out (`TIMEOUT_S` after, since that bounds the drive,
the send permit's wait included), so a slow send adds none and nothing is settled
after the call; a prompt then refused by the send gate gives its place back
(`_unbook_call`). A failed call keeps its place. A time ahead of the clock (it stepped
back) still counts, and one further ahead than any place is taken for counts as that
far and is kept so, so a clock that was years ahead stops summaries an hour at most. A known limit: a clock
corrected forward by more than an hour drops the earlier places, which allows at most one
more hour's calls early. A
rejected model's fallback is off (`retry_rejected_model=False`): one place sends at most
one prompt. An answer cut at a token or request cap is a failed call
(`limits_fail=True`), never recorded as the summary of those inputs. An over-budget note (inputs over `MAX_INPUT_CHARS`, 8000 JSON characters,
never cut) spends no call and is not held by the limit.

**A conversation of its own.** No Bot's data goes into a conversation another Bot's
summary, or any other caller, reads. On a backend with no multiplexed runtime
(`_bg_backend_supports_runtime`) every background call shares one provider-backed
session, so no session is had at all: each summary's field reads `SHARED_SESSION_TEXT`
("Not summarized: this backend shares one background session."), written once however
its data moves, with no call and no place taken (`_say_shared`); the note is about the
backend, not the data, so once the backend has sessions of its own the summary is due
again (`due` never takes the note for current). On the multiplexed runtime each call is
its own session, destroyed with its transcript after the call; a call that still gets
the shared session (the runtime fell back to it) is refused before anything is sent
(`shares_background_conversation`), writes the note and keeps its place, so such
refusals, each of which recycles the shared session, are held to the hourly limit.

**What is written.** The answer lands as `custom.latest.<name>` (`data.text`, writer
`gateway:summary`, and `data.inputs_digest`, the inputs it was made from), so a page
shows it with its own `at`. A result is written only while its definition is still in
force, checked under the page's write lock (`instance.write_lock`) together with the
append (`_record_if_current`); the model call is never under it. The append can wait
up to 5 s for the crew-log writer under that lock, so an apply or rollback of the same
page waits that long at most; that wait is accepted. Data that changed
during the call does not drop the answer: it is kept with its own time and digest, and
the next run finds it behind and redoes it. A blank reply writes nothing. Every summary
record is scrubbed and capped at the one door it goes through (`page_summaries._record`),
masked on the text as the model wrote it before its lines are joined, through the
platform redactor (`redact_via_context`). A summary's inputs are each source's data as
the page may show it (`_page_safe`: session keys dropped, strings redacted), and a row a
summary wrote is never read as a source's data. Each summary after the first in one
pass reads the fold again.

**When nothing is sent.** With the Crew Dashboard off (`crew_panel_enabled`) or
crew-log recording off, no run starts and no answer is written (`_may_reach_model`). A
paused Bot starts no summary call: its pause is read on its DM binding's slot
(`_pause_key`), the key the pause is held under, which is not always the page's slot. A
binding that is there and cannot be read, or that cannot even be looked at (any `lstat`
error but a missing file), leaves the pause unknown (`None`), and no call is made.
The switch, the pause, the definition and the sources' digest are checked again once
the background session is had (`confirm_session`), and a memory-only `prompt_gate`
stops the send when the Bot was paused, recording turned off or the Crew Dashboard
switched off while another turn held the send permit (read from the live config
watcher's snapshot). A summary whose name, prompt or a source it reads today's redactor refuses
(`refused_by_policy`) is refused at save; one saved before a policy change is off,
over-budget note included,
while its page opens (the stored read checks shape only, `parse_package`) and its other
summaries run.

**The book** (`_dashboard-summary-book.json` in the gateway-only `crew-panels` directory, beside the turned-on list; it starts with `_`, which no slug does,
written by the gateway alone and masked from every sandbox, since its call times are the
hourly limit) holds each Bot's call times alone, never text, under a file lock beside a thread lock (`dashboard/book_lock`), since
`kirocrew agent delete` writes it from another process. Only a missing book reads as
empty: one that cannot be read or parsed runs no summary, is left as it is and is
logged once, with no disk read on the loop. A bad row in a readable book (not an object,
or call times that are not a list of numbers) is dropped and the run goes on, as is any
other key an older book kept; deleting a Bot drops its row (`page_summaries.forget`). A summary
never builds or waits for the `custom` fold, as the refresh bar does not:
`latest_records` reads only what is already folded (`cold=False`) and answers `{}`
otherwise, and the next record or Heartbeat ticks again once the page's own read built it. A tick that arrives during a Bot's
run makes that run read the fold once more when it ends.

## A stale page gets one upgrade hint

On a Heartbeat, `page_upgrade.note_for` names each agentic field of the page in force
that goes stale (`stale_after_seconds` above 0) and whose name says a fold or a refresh
script could feed it (`stale_prone_fields`, a word table that only suggests). The hint
rides the Heartbeat's own turn, with no wake or model call of its own, while the Crew
Dashboard is on and the operator has not switched `kirocrew-panel` off for that Bot,
whole or one tool, as the panel mount does (`member_has_page_tools`), and while no
Slack thread or DM mirrors the Heartbeat's reply (`mate_thread_wakes._mirrored`): the
question is the owner's, in the Bot chat. It asks the Bot to leave the page as it is and ask its owner
once in its chat, with an `[OPTIONS: ...]` line, whether to make one new page version;
only their yes leads to a save and apply, which one `dashboard_rollback` undoes. So it has
no switch. A default page never adopted (version 0) and a page that changed during the
read carry none. A wake that started notes the version (the turn block's page,
`dashboard_agentic.page_in_force`) in `BOOK_NAME` in `crew-panels`, or in memory when
the book cannot be written, named with a leading
`_` so no panel record can share it; the book is read strictly (unreadable: no hint, said
once) and written under `book_lock`, as the Bot's delete (`forget`) is. Off in an LTS
build. Bolin's ruling: `docs/decisions/2026-12-24-a-stale-bot-page-gets-one-heartbeat-hint.md`.

## Four states, derived

`empty | live | stale | error`, and the state is DERIVED at read time rather than
stored. A stored flag would be a claim about the registry made when the instance was
last written, and the registry moves on its own: a template shipping a new version makes
every copy of it stale without touching one instance file, so the flag would say `live`
forever.

The corollary binds whoever edits a shipped page: a change a copy should pick up -- a
bug fix in the page, a new bound field -- raises the manifest `version`. A copy turns
`stale` only when the registry's version is higher than the one it froze at adopt, so
an unbumped fix reaches new adoptions alone, and every page adopted before it keeps the
old behaviour while the frame says `live`.

`empty` and `error` are deliberately separate, and that distinction is the reason the
read does not 404. A Bot that never adopted a template answers 200 with `empty`,
because having no dashboard yet is the ordinary first state of every Bot and the
frame's empty state IS that answer. `error` is a record that was damaged or hand-edited
after it landed. The two need opposite answers from a human -- one is a fresh Bot,
the other is a dashboard that stopped working -- so a 404, or one word for both, would
hide the second behind the first.

An `empty` Bot is SHOWN a page only when one is named for it, from
`default_instance(slug)`: the shipped page whose id is the Bot's slug. Any other
`empty` Bot has no page in force: a generic page nobody chose would read as the
Bot's own. An `empty` root session is shown `DEFAULT_TEMPLATE_ID`. Only shipped pages
match by name; an operator's page never does. The read route and the `[DASHBOARD]` turn
block both resolve through it, and nothing is written. No shipped page may be named
`default`.
A ROOT session running the conductor template of conductor mode (`crew_mode.runs_crew_mode`) gets a
`[DASHBOARD]` block on every dashboard turn naming its page (and, on a board page, the
board lines), keyed by its own store key (`session_turn_block`), but no field-write
line, out-of-date line or upkeep pointer, because a root session has no
`kirocrew-panel` to call `dashboard_fields` or `dashboard_write` with. It gets the block
only once a page is ADOPTED: the default page it is shown
while `empty` asks nothing of it, so it gets no block. A root session on any other agent
(not in conductor mode) or on a Bot (`agent_kind == "member"`), a dispatched or adopted
session, and a Bot DM get no session block; the page itself is left as it is.
Switching a root session to the conductor template of conductor mode (conductor mode on) adopts `goal-board` through the ordinary
`adopt` (`adopt_crew_mode_board_on_switch`, called by `switch_slot_agent`), only while the
page is `empty`, so a page already chosen is kept and switching away changes nothing.
It applies to a Persistent chat only (an unset memory mode counts as one): an Incognito
or Temporary chat may not open sessions, so switching it to the conductor adopts nothing.
With no page in force, the Bot's Dashboard tab on `/members` shows the suggestions
page (`CrewDashboardEmpty`), and the turn block says so and lists no fields and no upkeep
pointer. A shipped page named for the Bot is drawn. The decision is made
ONCE, by `dashboard_agentic.shows_suggestions` (template instance served, record `empty`,
no page named for the slug, no package on screen): the read route sends it as
`suggestions: true` and the website draws what that says, and `turn_block` asks the same
function, with the same package lookup (`dashboard_agentic.bound_package`) as the
route. There is no field to write either: `dashboard_fields` says the
Bot has no dashboard yet, `dashboard_write` is refused `no_instance`, and the
profile's upkeep view shows nothing. A value written before a Bot lost its default
stays in the crew log; nothing here deletes or migrates it.

`stale` covers two cases with different sentences: the template moved ahead of the copy,
and the template left the registry. Nothing is missing from the copy in either case --
it still renders.

Each state carries a `state_reason`: one sentence a surface can show a person. The four
words are what a client BRANCHES on; a client cannot branch on prose and a person cannot
act on `stale`.

## The history is a fold, the record is a file

`instance.json` is the current value. Every accepted change ALSO appends one
`dashboard/instance_changed` entry to the Bot's own DM session crew log, and the
history is a fold over those entries, resumed from a savepoint beside the record.

The entry carries what CHANGED and never the page. That is what makes it bounded by
construction -- it can never be refused for size however large the page is -- and it is
why the page is kept per version on disk instead: a log entry holding every page would
make the one durable record of a change the thing most likely to be rejected.

The record being the file and not the log is what makes a change with the emitter off
still succeed, the same posture `panel/published` takes. The savepoint is stepped
whether or not the append lands, because the committed version must not be a version
its own history does not mention.

`action` is a CLOSED enum, and the vocabulary lives beside the entry type in
`crew_log/entry_types_surfaces.py` with the store importing it. One tuple, two readers: a fourth
action added in the store alone would be a change the store reports as taken and the log
drops.

## Share: one file, validated inbound

A template is a DIRECTORY of two files, which is right on disk and wrong to send: two
files that must stay together is a pair that arrives separated. The share format is one
JSON document carrying both halves, self-identified by `format` and `format_version` so
a reader that finds another value stops rather than assembling a page nobody wrote.

Validation is on the way IN, not out. An export writes what the registry already
loaded, so it is valid by construction; an import is the untrusted direction and is
parsed and parity-checked before anything is written, so a malformed share never becomes
a directory the registry then has to report as broken.

An import does not overwrite. A colliding id is refused and names the collision, and
`as_id` is how both are kept. Overwriting silently would replace the template a
Bot's dashboard was copied from -- and because the instance holds its own copy, the
dashboard would keep rendering while the registry no longer held what it was made from,
which is the one failure nothing downstream could detect.

An imported template declares `shared`, so a reader asking where it came from gets an
answer other than "somebody here wrote it". None of this is in the tree, and it cannot
land on its own: the registry scans only the built-in directory and the operator's own
folder, and `RENDERABLE_SOURCES` does not hold `shared`, so share ships with the same P2
wrapper document that lets a page nobody here reviewed render at all. Import without that wrapper would be a second route
to the hole the preview refusal closes.

## Registry rules

**A broken template is reported, not raised.** `list_templates` returns the entries it
could load AND the problems it could not. A registry that raises on the worst member of
a set stops working the first time somebody hand-edits a file, and a directory omitted
rather than reported makes a template somebody just got wrong indistinguishable from one
that was never written.

**The shipped scan is kept while its files are unchanged.** A Bot turn, a Dashboard read
and each `dashboard_write` consult the registry, so `list_templates` keeps the shipped
half on a stamp of the directory listing and, per template directory, the mtime, size and
inode of `manifest.json`, `template.html` and `helpers/` (never ctime, which is creation
time on Windows), taken before the scan. A moved stamp scans again, and a scan that saw a
file stamped in the last 2 s is not kept (git's racy-stat rule, with the agents
directory memo's window).
The operator folder is scanned on every call.

**One leading byte-order mark is not a break.** Windows editors save UTF-8 "with BOM"
by default, so `manifest.json` is parsed through `user_json.loads_user_json` both where
the catalog loads it and where an instance copies it on preview and adopt. Any other
encoding, and invalid JSON after the mark, is still a problem.

**The directory name is the id.** A directory holding a manifest naming a different id
is two names for one template, and a lookup would find or miss it depending on which
name the caller happened to hold.

**`source` is checked against where the file actually is.** A template in the built-in
directory may declare only `builtin`, and one in the operator folder only `user`.
Without that check the field would be worth nothing to a surface reading it to mean
"this shipped in the product".

**Two roots are scanned, and no agent can write either.** A page that renders runs its
own script against the Bot's values inside a frame that can navigate itself, so a
registry that scanned an agent-writable directory would let the agent choose what a
Bot's dashboard executes. The two roots:

| Root | Origin | Why a person put the page there |
|---|---|---|
| `dashboard_templates/builtin/<id>/` | `builtin` | it is in this repo and went through review |
| `<data home>/panel-templates/<id>/` | `user` | the operator placed it; every agent write path is refused on this folder |

The operator folder is the one the panel's own template overrides use (`<id>.html`
files). A dashboard page there is a DIRECTORY, so the two never collide: panel
discovery reads only `.html` files and the catalog reads only directories. Its fences
are the panel's, and each is pinned for a page one level down by
`test_dashboard_operator_pages.py`: the sandbox seals the folder read-only and
pre-creates it, the folder name refuses an alias, the file-tool gate refuses a write
under it, and it is classified child-readable.

Three more rules hold for the operator root only:

* **A built-in id wins.** An operator page with a shipped id is reported in `problems`
  and never served in its place.
* **A linked folder is refused** (`agent_panel.override_templates_dir`), reported under
  `panel-templates`, and the built-in pages are still served.
* **A linked entry is refused.** The page directory, `manifest.json` and
  `template.html` must each be a real file or directory under that name.

`RENDERABLE_SOURCES` is `{builtin, user}`. A page an agent writes, or one imported as
`shared`, renders from neither root; see the RFC.

## Snapshots: all five parts or nothing

A live dashboard answers "what is true now", which is the wrong tool for "what was true
when this went wrong". A snapshot is the second question, and it is the field values plus
everything needed to know what they meant: template id, template version, instance
version, values, seq. This store is the RFC design and is not in the tree; the agent
panel's `snapshot` route (`agent_panel_snapshot.py`) is a different thing, a PNG of the
page in force kept under the data home.

Each is required. A bag of numbers with no template is a page nobody can redraw; a page
with no seq cannot be placed against the log it came from; values with no instance
version cannot be told from values the Bot's next edit would have laid out
differently. A snapshot that cannot name one is refused rather than stored with a gap a
later reader fills in by guessing.

The versions come from the INSTANCE, never from the caller: a snapshot's whole value is
that the values and the thing that laid them out were read together, and a
caller-supplied version could name a page these values never appeared on.

Frozen means frozen. There is no function that changes a snapshot, and writing one twice
under the same id is refused. A snapshot the present can rewrite is worthless as
evidence. Ids are MINTED, never supplied -- the id is also the filename, so a
caller-chosen id is a path a caller chose, and a stamp-ordered id makes a directory
listing a chronology without opening every file.

## The HTTP boundary

`GET /api/members/{slug}/dashboard` is the one route the frame reads, and its body is
`{instance_version, template: {id, version}, html, manifest, state}` plus
`state_reason`.

`?member=` is REQUIRED on every route, exactly as the briefing and rules reads require
it. Slugification is lossy, so two crew names can reach one slug; an instance is one
directory per slug, so for a colliding slug the instance belongs to neither Bot, and
serving it to both -- with an editor -- would let them overwrite each other's dashboard.
The exact name must derive this slug, exist in config, and be the only name that does.

Every WRITE is owner-gated, and so is the READ for everyone but one caller -- the same
boundary `work_ledger_board` draws: the body carries this Bot's work-ledger and crew-log
data (task titles, summaries, PR links), so arriving as rendered html does not make it a
wider audience's. Any other non-owner is refused rather than served an empty read, which
would show its numbers as stale when the truth is that they were withheld. A write
mutates a stored page the gateway later renders. App tokens are denied outright -- an app
token scoped to `/api/members` reaches these by prefix.

The one caller is a team Crew teammate the Kiro relay verified, on a Bot in their roster
(`member_dashboard._teammate_reader`, which calls `members_access._teammate_admitted` and
audits `members.dashboard` under `resources="relay_teammate"`). They already run that
Bot's turns and can ask it for any value its page shows, so they read the APPLIED page
only: a staged page (`?preview=1`) and its Keep and Discard stay owner-only. Their read is
one-shot. It never arms, replaces or evicts the live page the owner's tabs are pushed
from, so the owner keeps its own language and version counter; the teammate's page is
armed and disarmed in one worker call. A teammate's tab therefore gets no pushed frames
and refreshes through its own timed re-read, and `/refetch`, which recovers a gap in
those pushes, stays owner-only.

All five rules live in one `_resolve` chokepoint, so a route added later cannot forget
one of them, and a test reads the handlers' own syntax trees to assert every one calls it
and every write calls the owner gate.

The page is scrubbed before it is served, in both halves of the body (the raw `html` and the
composed `rendered_html`), by `_template_text_safe`: `redact_via_context` over the whole page,
markup, attributes, prose and the text of every `<script>` and `<style>` element alike. The
scrub costs about 200 ms of CPU on the shipped 180 KB page, so a read pays it once: when the
record's copy is the same text as the catalog page, `_render` composes from the raw `html`'s
scrub (its `scrubbed` argument), and any other copy leaves the catalog page to be scrubbed on
its own. The rule
table masks only values that are credentials by themselves, so a page's code arrives as its author
wrote it (a long alphabet to index into, a base64 data URI) while a PEM block, a signed JWT or a
vendor token written into that code is masked.

## The staged preview is beside the record, never in it

A preview is a page somebody is being SHOWN before anything is recorded, and the store
keeps it in `preview.json` next to `instance.json` rather than as a version.

It cannot be a version. A version is what a rollback can reach, so staging one would put
a page the person then declined into their own history as a change they made; and
`instance_version` would move, invalidating every client that caches by it, for a page
that was only looked at.

`stage_preview` takes a `template_id` the catalog serves, and nothing else can be
staged. It still ACCEPTS `html` and `manifest` parameters, and refuses any call that
carries either with `AUTHORED_PAGE_REFUSAL` -- one sentence, defined once, saying that a
page written here cannot render yet and that custom templates come later. Keeping the
parameters is what makes the refusal total: a caller added later cannot stage an
authored page by forgetting a check of its own, because the check is in the store rather
than in each route into it.

The staged pair is validated by the same `parse_manifest` and `check_parity` every
committed version runs. A template directory hand-edited into a page whose bindings no
longer match its manifest is therefore refused before anybody is asked to look at it,
rather than at apply, after a person has already said yes.

Staging REPLACES any previous preview. One page is offered at a time because one
question is asked at a time: "keep this one" has to name something, and a store holding
three staged pages makes that answer ambiguous.

A preview older than `MAX_PREVIEW_AGE_MS` reads as nothing staged. Staging and applying
are two agent cycles with a person in between, so the window is minutes; past it a "yes"
would install the page they saw rather than the page they agreed to, because the fold
values behind it have moved.

## Apply: one step, because the person said one thing

`apply_preview` commits the staged page as a new instance version and returns that
instance. It writes to no catalog: the only page that can be staged is one the catalog
already serves, so there is nothing to save.

The page is re-checked against the manifest that will actually be stored. The staged
pair passed at staging, but staging and applying are two cycles with a person between
them, and the parity rule is about the pair being committed.

**One size ceiling, and it is the frame's.** `MAX_INSTANCE_HTML_BYTES` reads
`dashboard_frame.MAX_PAGE_BYTES` (3 MiB) rather than stating a number of its own. The
`MAX_RETAINED_VERSIONS` (20) versions one Bot keeps therefore hold at most 60 MiB
of pages. A page passes
two size checks -- this store's before it becomes a version, and the frame's before the
document that renders it is assembled -- and two independent numbers would let the
store refuse a page the frame would happily draw: `project-report` is over 170,000
bytes and is `DEFAULT_TEMPLATE_ID`, so under a smaller store ceiling no Bot could
adopt it, and a root session that adopted anything else could never come back to the
page it starts on. The frame is where the cost is actually paid, which
makes it the honest place for the number; `test_dashboard_templates_builtin.py` asserts
the identity and takes every shipped template through preview and apply.

The recorded action is `adopted`, which keeps the history's vocabulary closed -- the
entry type declares `action` with `enum_closed=True`, so no fourth value ships to
describe a change the existing three already name.

The preview is discarded once the version lands, so "keep this one" cannot be answered
twice and quietly write two versions of one page.

**The person can answer from the tab too.** A Bot's staged page is drawn under
**Keep** and **Discard** buttons in the host chrome (the Dashboard tab on `/members`
and the chat side panel's preview tab), outside the sandboxed frame, so a page can
never press them. Keep posts `POST /api/members/{slug}/dashboard/preview/apply` with
the `staged_ms` the preview read returned; the route calls `apply_preview(...,
expected_staged_ms=...)`, which refuses `PreviewChanged` (409 `preview_changed`)
inside the instance lock when a different page was staged after the one shown. That
is the button's version of `dashboard_apply`'s guarantee: what lands is what was
drawn. Nothing staged answers 404 `no_preview`. Discard posts `.../preview/discard` with the same `staged_ms`;
`discard_shown_preview` drops only that page, refuses `preview_changed` for one staged
since, and answers ok when nothing is staged any more. The route reads back and
answers 500 `dashboard_failed` if a page is still there. The `staged_ms` the host sends
is the one of the document the frame has MOUNTED, never a newer read still being
minted, so both buttons stay disabled until the frame shows the page they would act
on. Both are person-only: an internal-secret caller is
refused `human_only` first, then the owner gate, then the CSRF middleware every
cookie POST passes. On a successful Keep the host leaves preview mode at once
(dropping `?dashboard=preview`) and refetches the live page, with one line saying
the page was kept and that the Bot can roll it back. When the staged page goes
any other way (the agent's `dashboard_apply`, a discard, expiry), the preview view
hands over to the live page the same way, with a line that says so. Template
previews only: a session's page has no person route.

## An imported dashboard rebuilds its page, or says it did not

An instance export carries a Bot's `members/<slug>/dashboard/instance.json`, `history.json` and
`versions/<n>.json` (under the archive tree `bot-members/<slug>/`) and the Bot's carried
package (under `bot-artifacts/<P>/`), but never the
gateway-owned page snapshot `crew-panels/<slug>.dashboard-page.<digest>.json`. The carried
package is the one `portability_bot_types.carried_pin` names: the record's own pin when it
pins a package (whatever its live binding: the import judges it), and for a record that
runs its catalog template (as after a rollback to a template version) the pin of the
highest-numbered retained version that names a package, among the
`instance.MAX_RETAINED_VERSIONS` newest `versions/<n>.json` names by number (the set
`instance._prune_versions` keeps, chosen by name before any file is parsed; a version name
is ASCII digits spelling `n` as `str(n)` does, by `portability_bot_types.version_file_number`,
so neither `².json` nor a leading-zero `07.json` is one: version `n` is read from `<n>.json`
only, so the export does not carry such a file and the import does not install it).
The export walks every version file into the archive and parses only
those newest ones, once the walk is done, from descriptors it duplicated off the walked
ones (`portability_bot_export._hold_if_newest`); when one of those newest files cannot
be duplicated, a template record carries no package, since a pin chosen from the rest
could name one the import, which parses every archived version file, never uses. A template
record's package is carried only while its live version is bound to `crewmate:<slug>` on
the source (`dashboard_package.live_binding_of`) and its raw `meta.json` passes the
import's whole staged-gate metadata rule (`portability_bot_stores.admitted_package_meta`,
the one function `_check_staged_artifact` calls on the staged document too): one since
rebound to another Bot is that Bot's to carry, and a record that does not decode, whose
`slug` is not the package's directory, whose `kind` or any `version_kinds` value is not
`dashboard_package.DASHBOARD_KIND`, or that holds a `REFUSED_META_FIELDS` key as
anything but the store's own empty value (a live pointer,
`ArtifactStore._is_live_pointer`, a copy with provenance, or a hand-written `0`, `null`
or `""`) is not carried, since the import would refuse it for its metadata. The gate's
file rules (`current.html` bound to the Bot and equal to the highest version or of its
layout, every version file a dashboard package, no extra files, the pinned page) are
the import's alone, so a carried package can still be
refused for its files, which the import reports as `older_pages_not_restored`.
That record is read once by `artifacts.read_stored_record`, which writes nothing on the
source, reads `meta.json` bounded by `MAX_RECORD_BYTES` and refuses a link at its name,
and returns the one document both the rule and the decoder read; one it cannot read
(`artifacts.STORED_READ_FAILURES`) is not carried. The
import (`portability_bot_stores.install_bot_stores`) installs the dashboard directory
add-only, and only when this install has none: a Bot that already has a dashboard
keeps it whole. The archive names the directory by slug alone, so it is installed only
for the Bot it was carried for (`carried_slugs`: the archive's own config names this
same Bot). For any other Bot it is not opened, and the part is `not_restored` with
`carried_for_other_bot` unless a dashboard is already here (see [config](config.md)).
The import judges a Bot whose name the manifest lists in `bot_declarations_not_carried`
the same way. The `carried_slugs` check reads the archive's own settings. A Bot here
whose identity differs from the one those settings give counts as another Bot, even
when a linked settings file that the archive did not carry gave it that identity.
An existing dashboard counts as the Bot's own only when the Bot was
already on this install as the same Bot (`owned_slugs`); one that belonged to a
different Bot of that slug is left alone and reported `not_restored` with
`held_by_other_bot`, and no page is rebuilt for it. After the publish `instance.read(slug)` must not be in the error
state, or the directory is taken back and reported `not_restored`
(`unreadable_record`).

The carried package is checked on its staged bytes before either store is published
(`_check_staged_artifact`, see [artifacts](artifacts.md)): the meta and every
`version_kinds` entry say `dashboard`, the package holds only `meta.json`,
`current.html` and `versions/v<n>.html` for `n` in 1 to `meta.version` (and holds
`current.html` and the highest version), and `current.html`, the live content, is a
dashboard package bound to `crewmate:<slug>` that is byte-equal to the highest version
or is a valid package with that version's layout (`_same_layout`, the store's own
`dashboard_package.layout_changed`). The second case is what a rebind leaves: the
store takes a version only when the layout changes, so a write that changes only
`bound_to` replaces the live content and takes none. Every version file is a dashboard
package envelope. One bound to another binding, or to none, was saved while the package
was bound elsewhere and is not published; when the highest version goes that way the
live content, which has its layout under this Bot's binding, takes its number
(`_unpublish_foreign`), so the installed package has `current.html` equal to its
highest version and the next export carries it as any other. The page is the pinned
version's when that version is the Bot's, passes full validation and has the pin's
digest. Otherwise it is the live content's when the pin is at the highest version and
the live content passes the same check: `apply_package` after a rebind pins the live
content under the unchanged number. Any other pin is refused. The versions are read
and judged one at a time (`_staged_version`), each let go before the next, and no
package page is read past twice `dashboard_package.MAX_PACKAGE_BYTES`
(`_package_file_cap`: the store reads with universal newlines, so a larger file cannot
decode to text the package decoder accepts), so a long history costs time and never
memory. A `meta.json`
whose `REFUSED_META_FIELDS` entry holds anything but the store's empty value
(`REFUSED_META_EMPTY`) is refused: the package is not installed, the record
still is, and the part is `page_not_rebuilt` / `artifact_rejected`.
The comment sidecar `comments.json` is neither carried by the export nor installed
(`UNSTAGED_ARTIFACT_FILES`), so a Bot's dashboard comments do not travel and no
archive holds them; the `STRIPPED_META_FIELDS` remote-copy pointers are removed, so
a published dashboard restores unpublished. When this install keeps the Bot's
dashboard record but lacks its `artifacts/<P>/`, a carried package that passes the
check against the destination record's pin is published add-only (`restored`);
one that does not is `page_not_rebuilt` with its reason. Of the record's
`versions/<n>.json` the import stages only the `instance.MAX_RETAINED_VERSIONS` newest
names in `instance._prune_versions`'s order, and of those only the ones that parse as a
JSON object within `MAX_RECORD_BYTES`; an older or unparseable file of a hand-built
archive is not installed, so no version a rollback could reach is left unjudged.

The stores publish in one order: the package, then the dashboard record, then the page. An `artifacts/<P>/` already here is this Bot's only when both its LIVE version (read the way `scan_bound_dashboards` and `resolve_bound_slug` read it) and its pinned version (read and decoded once, which also yields the checked page) are dashboards bound to `crewmate:<slug>` (`portability_bot_stores._owned_package`). One case is the Bot's although its pinned version is not: when that version names another binding, or is not the pinned page, and the pin is at the live version's number, the live content is checked, and when it is a valid package bound to the Bot with the pin's digest it is the page, since `apply_package` after a rebind pins the live content under the unchanged number and the store takes no version for a rebind. A copy-only artifact (a `source_path` with `source_copy_only`) is an ordinary package; a live pointer never counts; the live-pointer rule is the store's own, `ArtifactStore._is_live_pointer`, asked by `scan_bound_dashboards` and the import alike. `_owned_package` reads only the metadata before any full read of the package, and when the bound-slug scan is complete it takes the live binding from `BoundIndex.live_binding` instead of reading it again. The record installs unless it cannot stand on this install: its pinned `artifacts/<P>/` is here and bound to another Bot (`not_restored` / `held_by_other_bot`); the archive's own staged package is bound to a different Bot (its `current.html` bound elsewhere; checked before `BoundIndex` on both paths, so two archive Bots pinning one package get the same outcome in either order: `not_restored` / `held_by_other_bot`); the `artifacts/<P>/` here is not a dashboard, is a live pointer, or is bound to no Bot (`not_restored` / `artifact_rejected`); its pinned package name is invalid; or the `artifacts/<P>/` here has no readable `meta.json` (`not_restored` / `unreadable_record`). A non-directory at `members/<slug>` also makes the dashboard `not_restored` / `write_failed`. On every path the archive is checked for `bot-artifacts/<P>/` and its pinned version file first, by the one rule `_archive_carries`, which also applies `_keep_for_export` (so an export-excluded package name counts as not carried): a missing one is `artifact_missing` and no library scan runs. A package that appears here while the import runs, on a kept record, is judged exactly like one that was already here (the same ownership check and page rebuild). Then one `BoundIndex`, read through the same scan `dashboard_package.resolve_bound_slug` uses (`scan_bound_dashboards` / `BoundScan` in `artifact_store/dashboard_package.py`), checks uniqueness over each package's LIVE binding, keyed by this Bot's binding: another package here already bound to this same Bot is `another_package_of_this_bot` (`BoundIndex.refusal`), and a scan that could not finish is `unreadable_record`, as is a publish that would add a record past the `MAX_BINDING_SCAN` the scan opens. Each publish then runs under the lock a dashboard save holds (`instance.package_save_lock`), and the store is read again with the package in it (`_publish_bound`): when another writer's dashboard filled the library or bound this Bot meanwhile, or that second read fails, this import's package goes back out, only while it is still the folder and the bytes it published, and the other writer's stays. A page is rebuilt from a package already here (for a kept record or a newly installed one) only when that check passes. When the package cannot be published (missing from the archive, refused by the gate, a digest that does not match, `another_package_of_this_bot`, an unproven scan, or a failed publish) a new record still installs and the part is `page_not_rebuilt` with that reason; an own package missing only the pinned version is `artifact_missing`. A failed page-snapshot write rolls nothing back: the record and package stay and the part is `page_not_rebuilt`. A dashboard is here when its folder is a link or holds `instance.json`, and for a slug this install did not have also when the folder holds anything but its two lock files (`held_by_other_bot`). The record goes into the folder, new or here already (a save leaves the folder and its lock file), under the instance's write lock, where that is judged again: `versions/`, `history.json` and last `instance.json`. Each single file is written and synced under a hidden name beside its place, then published whole by `owner_only_files.publish_staged_once` (on Windows by `os.rename`), so an import that stops leaves no torn record and the next one repairs it. A `versions/` or `history.json` no record named is first renamed aside (`versions-set-aside-<id>`, `history-set-aside-<id>.json`), and a summary line names it. After that second read a package this import published stays. A record that fails to install or does not read back is moved back into the stage with what was added for it, never the folder, and the part is `not_restored`. A record that cannot be moved stays and the part is `page_not_rebuilt`. A summary line names anything left. A kept record is `restored` when something came back (a missing page snapshot rebuilt through the same gate, or a missing package published add-only). Anything that could have been brought back and was not (an index refusal, a gate failure, a write failure, a page write that fails after its package was published) is `page_not_rebuilt` with the reason. It stays `kept` with no reason only when the page is already in place, or the package is missing and the archive carries neither `bot-artifacts/<P>/` nor its pinned version. One Bot never ends up with two packages bound to it.

The page snapshot is then rebuilt from the installed artifact alone, under
`instance._locked(instance.instance_dir(slug))`: `ArtifactStore.get(P, version=V)`
must be a dashboard artifact that is not live-backed, its
`canonical_package_content` must parse bound to `crewmate:<slug>`, and its
`instance._page_digest` must equal the digest the record pins. Only then does
`instance._write_page_snapshot` write the snapshot, the same writer an apply uses.
Anything else (a missing version, an edited package, one bound to another Bot, a
digest that does not match) writes no snapshot and reports `page_not_rebuilt`; the
reader then serves the template copy, as it does for any record whose snapshot is
missing.

Every retained version gets its page back too, so `instance.rollback` to one serves the
page it served on the source. Once the record is in place (and, for a record that pins a
package, its current page), the newest retained version files are read once per Bot
(`portability_bot_stores._retained_version_docs`: the `instance.MAX_RETAINED_VERSIONS`
highest version names of `instance._list_versions` by number, by the same ASCII rule,
each read with `instance._read_version`; a missing `versions/` folder is no documents,
and a file that cannot be read, one nested past the decoder's limit included, is skipped
and logged), and that one read feeds both the carried pin and
`portability_bot_stores._rebuild_retained_pages`. For each distinct digest those
versions pin, other than the current one, whose snapshot is missing, the page is rebuilt
only from the carried package (from its newest pin of that digest: a snapshot is named by
the Bot and the digest of the canonical page alone, so another package's pin of an
identical page never masks it), through the judge the current page gets: `_owned_package`
must find the package's live version and the pinned one bound to `crewmate:<slug>` and
the pinned page hashing to its digest (or, for a pin at the live version's number, the
live content the pinned page), and `BoundIndex.refusal` must be empty. A pin of
another package (which the export does not carry, and whose old versions may still read
this Bot's binding after a rebind), a refusal, a page reason or a failed write is not
rebuilt. For a record that runs its template, the carried package is first published
add-only after the record is in place (`portability_bot_stores._publish_template_package`):
a package already here is used only for a Bot that was here and only when it is this
Bot's; otherwise the archive must carry the pinned version and the staged package must
pass `_staged_held`, `BoundIndex.refusal` and the staged gate. A package here that cannot
be judged because the destination store does not open (`artifacts.STORED_READ_FAILURES`,
such as a data home whose `artifacts/` resolves under a sensitive path) is
`unreadable_record`, and a failed stage or publish is `write_failed`; nothing there
raises. Any refusal there stops the publish, never changes the record's row (`restored`, or `page_not_rebuilt` /
`artifact_missing` when the template is not served), and leaves that package's retained
pins not rebuilt. A kept record reads `restored` when this brought something back (a
retained page rebuilt, or a template record's package published). When some retained pin
could not be rebuilt, the Bot gets the notice `older_pages_not_restored` (it has its
dashboard, but a rollback to one of those versions shows the template page); the notice
does not make the Bot not whole. At most `instance.MAX_RETAINED_VERSIONS` + 1 pins are
read per Bot, whatever the archive installed.

A page can declare refresh scripts (its package's `refresh` list, see
[Refresh scripts follow the version in force](#refresh-scripts-follow-the-version-in-force)).
The import's page gate
(`portability_bot_stores._page_of`) validates them with the rest of the package, under
today's policy (`validate_package`), and the digest it compares covers them, so a page
is written with the scripts its record pinned or not at all. The import runs no script
and adds no cron job for one. Where the stores step puts a Bot's current page in force
with a record or a package the archive carried, it counts the `refresh` entries of the
page in force (`_note_page_scripts`, which asks the page sync's own
`page_refresh.applied_refresh`) and the import names them: the Bot's
`page_scripts_off` notice, `page_scripts` on its row, one `items` line with the count
and the summary's `bot_page_scripts_off` (see [config](config.md)). That is
`_install_dashboard` for a record that was not here, also when its page was not
rebuilt and a snapshot still here serves it, and `_kept_pinned_record` for a carried
package when no page was in force before it. A page that was in force before the step
is not counted, whatever the step wrote. Neither is a page rebuilt for a kept record
from a package already here, nor a retained version's page. The jobs are the page
sync's to add (`dashboard.page_refresh.sync`):
a script this install's cron store has no job for, or a changed one, gets a job that is
off until the owner turns it on in Schedule, and a job that already runs the same
script keeps its on or off state, with the interval the page gives. A cron job the
archive carried for such a script goes through the import's cron check with every
other carried job (`portability_vetting._sanitize_cron_text`, which pauses a job that
runs a command, a script or an app's own `on_schedule` hook).

A page's `summaries` ([Summary fields run a model only on change](#summary-fields-run-a-model-only-on-change))
arrive with it the same way. The owner's yes to one does not: the turned-on list is in
`crew-panels/`, which no export carries, so each summary is off until this install's
owner turns it on. The import does not name them.

## There is no structure lock

A Bot's page changes only through its own `dashboard_apply`, `dashboard_rollback` and
the person's Keep, and every version stays on disk, so `dashboard_rollback` is how a
change is undone. There is no lock switch, lock route or LOCKED turn-block line.

A leftover `crew-panels/<slug>.dashboard-lock` file is neither read nor rewritten, and
no migration runs: `read` serves `instance.json`, every commit goes through, and the
page in force is the record. A record written before the `package` key existed follows
the older package rule (`keeps_older_package_rule`) whether or not a lock file is
beside it. Deleting a Bot leaves such a file where it is.

## Every commit syncs the upkeep helpers

A fold field fills itself from the crew log; an agentic field is the Bot's to
write. `dashboard_upkeep` supplies two things for the agentic fields, from the field's
`upkeep` key (`means`, `when`, `how`, optional `helper`): the TEXT, which
`dashboard_fields` puts on each agentic row of its reply when it is called
(`dashboard_upkeep.upkeep_rows`), so it cannot go stale and a Bot with no file
tools reads it; and the HELPER SCRIPTS, copies of the shipped
`builtin/<id>/helpers/<file>` under `<skills dir>/.dashboard-upkeep/<slug>/scripts/`,
which fetch data the crew log does not hold (PR checks via `gh`) and print a ready
`dashboard_write` payload. gh's `no checks reported on the '<branch>' branch` answer for
`gh pr checks` (a head with no check yet) is an empty board for that PR; any other gh
call that prints nothing ends the helper with gh's error. The reply names each helper's
absolute path. The dot
directory keeps the scripts out of the skills index, and it holds nothing else.

`_commit` calls `dashboard_upkeep.sync` with the record it just wrote, so adopt, apply,
rollback and edit each copy the helpers the new page names and drop one it does not.
`turn_block` calls it too -- a Bot on the page named for it never commits, and a gateway
upgrade can change a shipped helper -- and, only when the page has fields to write and
the session has the page tools (a Bot with `agent.crew_panel` on, or the reply to its
own `dashboard_apply`), adds the one pointer line saying `dashboard_fields` carries the
upkeep text, which rides the member section through every compaction. `sync` writes only what differs, so it also
puts back a hand edit. A root session's own dashboard (`is_session_key`) has no
Bot shell and gets no scripts and no helper path.

The text and the helpers are read from the SHIPPED catalog entry. The Bot's copy
of the manifest is on the agent-writable side and `edit` may change it, so its `upkeep`
is never read; only a `builtin` template may name a helper. A package page's
manifest (`source: "package"`, which no template directory can carry) has no catalog
entry, so its agentic fields get the default text and no helper, without a catalog
read. The profile's Notes tab
shows the same text (`GET /api/members/{slug}/briefing` `upkeep`), and its pointer
line only under the block's own gate, so with `agent.crew_panel` off it shows none. Decision:
`rfc-crewmate-dashboard-upkeep-skill.md`.


## A field that does not resolve is the Bot's to fix; the person sees only that it is not current

The Dashboard frame (`dashboard_frame.compose`) draws NO band about field values, in any
state: no "Some numbers are older" line, no `data-dashboard-stale` attribute. A cell
whose value did not resolve keeps the last value the page drew, is dimmed through
`data-dashboard-missing`, and carries `data-dashboard-missing-label`: a "not current"
marker in the reader's language (`dashboard_frame._MISSING_LABELS`) that the host CSS
draws after the value. A cell that never resolved keeps the template's placeholder and
carries the same marker, which is why it says "not current" and not "older value".
`missing` wins over presence on every fill, because a patch carries the fields it did
not move forward from the read before it: a cell named in the patch's `missing` is
marked even though its old value is still in `window.kirocrew.fields`. A
`window.kirocrew.subscribe` callback is called `cb(value, name, meta)` with
`meta = {missing}`: when a field it was given goes missing it is called again with the
value it already had and `missing: true`, and once more with `missing: false` when the
field resolves (a patch that only drops it from `missing` counts). A field it was never
given does not call back. The person cannot fix a binding, so the marker says only
that the value is not current, never why; the reason goes to the mate.
The read carries no `stale` key, and no shipped template draws a freshness or
staleness message of its own: no badge from a read flag, no quiet band from a fold
stamp, no live/"no new entry" indicator (`test_no_shipped_page_reads_stale` and
`test_no_shipped_page_draws_its_own_staleness_band` pin it). One exception, in every
build but LTS with no switch (`dashboard_agentic.stale_fields_enabled`) and drawn by the
HOST, never by a page:
an agentic field the Bot has not rewritten within its `stale_after_s` (24 hours by
default, `0` for never) carries an "updated <age> · the Bot is asked to update it" label
on its bound element, from the read's `stale_after` map, while the Bot's `[DASHBOARD]`
turn names the same field. It covers only values the Bot itself asserts, which no fold
keeps current; fold fields keep the rule above. That turn block, and the Daily Goal
Reminder and Heartbeat wakes, reach only a Bot that has a turn; a Bot with neither
check-in on would keep an out-of-date field until someone talks to it. Under the same
gate, one gateway-owned cron job (installer key `dashboard-stale-wake`, every 10
minutes, matched once when the scheduler starts and removed by its own tick in an LTS
build) looks at every Bot and starts one hidden turn in its own
thread naming the stale fields and asking it to write them with `dashboard_write`
(`dashboard/stale_wake.py`). One wake per field per stale period: a book under the data
home keeps the write stamp each field was woken for, so only a new write re-arms it;
fields stale at the same tick share one wake; and no Bot is woken twice within 30
minutes. A book that is there but cannot be read skips the tick rather than read as
empty, which would wake Bots inside those 30 minutes again and save over the other rows.
A Bot mid-turn, with a turn already queued in its thread (a restored card nobody
chose waits for a person and does not count, `slot_queue_repository.holds_sendable_entry`), held by a crew pause
or driven by a monitor loop that will fire again (`goal_reminder._monitor_loop_drives`,
the heartbeat's own check; a work-ledger patrol in its person-wait hold does not count,
since a held tick fires no turn) is tried again on the next tick. The pause is read
before the Bot's thread is loaded, as for a goal check-in, so a thread the person
closed stays closed for the whole pause. Each wake is a model turn the person pays for, so it is recorded on the
Bot's log as `dashboard/stale_wake` (actor `gateway`, reason `stale_fields`, the field
names). No preview switch turns it off: `kirocrew cron pause` on the job stops every
wake, and the start-up sync keeps an existing job as it is, so a pause survives a restart
(an LTS start removes only a job that is still enabled under the cron store lock, so
the pause also survives a start of an LTS build on the same data home);
a field's own `stale_after_s` sets how often it can wake the Bot, and `0` means never. A tick that wakes no one writes no row in the cron run history, so the
ten-minute job does not fill the shared history index. A task's own "gone quiet"
status on a row is the task's state, not the page's freshness, and stays; a read that cannot be
serialized is sent as an empty one, and the page draws its own empty state.

`DashboardFeed.read` names each FOLD field that did not resolve in `FieldRead.unresolved`,
with one of three reasons: `fold_unseen` (the fold has produced no value), `path_missing`
(the fold has a value with nothing at the field's path) and `older_value` (the fold has a
value without the field, which resolved at an earlier read on this slot, so a page that
drew it still shows the older number). A fold with no value on this read is always
`fold_unseen`, even for a field that resolved before: the cell may only be cold (a unit
rollover with no savepoint, an evicted cell, a prime still running), and the turn block
must not tell the Bot to rebind a working field. `older_value` is decided from a process-wide record of
which fields resolved per slot (`dashboard_feed.remember_resolved`), because a tab is
refilled from a fresh feed per request. It holds at most 256 slots and 256 names per
slot, a read forgets every name the page in force no longer declares, and it is lost on
a restart, which turns an older value into one of the other two reasons for the same
binding. An agentic
field never written is absent, not unresolved: it is in `missing` only, and its upkeep
text already asks the Bot to write it. A TREE-keyed fold has no bus scope, so the feed
reports its fields unresolved and each reader that reads the tree
(`LivePage._resolve_trees`, the turn block) takes them back out when they resolve.

The Bot hears about it in its `[DASHBOARD]` turn block. `build_member_section` passes the
crew name to `turn_block`, which reads the page in force the way the tab does
(`member_dashboard.read_fields`), from the same unit as the tab and `dashboard_fields`:
the live session's. The dashboard installs its state on the context builder
(`ContextBuilder.dashboard_state`), and the member section and a V1 Bot's warm-turn
notice (`unresolved_notice`) hand it to the read. A build with no dashboard state (a
CLI, a test) reads the slot's newest unit. It adds
one line (`dashboard.unresolved` in
`crewmate_prompts.json`) naming up to three fields with their reason and counting the
rest, then saying what to do: check the folds with `dashboard_types`, then
`dashboard_save` a page that binds a path that exists or drops the field, and
`dashboard_apply` it. Only `path_missing` and `older_value` are named. `fold_unseen` is
left out: a fold with no value yet is not a broken binding, and a fresh Bot on its
shipped page is in that state; once the fold has a value, a wrong path shows as
`path_missing`. A `panel` field reads `fold_unseen` until the Bot has published, since
the empty record has none of a published record's paths. A package page's `LivePage`
reads the Bot's own record (`owned_panel_record`, as `read_fields` does) at arm and
refetch, so the tab shows a published value too, and `dashboard_snapshot` reads it the
same way; a relay teammate's read and the save check keep the empty record, and a new
publish reaches an open tab at its next refetch. The line is absent when nothing
fixable is left, so it leaves on the first turn after the fix. No read is made with
`agent.crew_panel` off, where the Bot cannot call the tools the line
names. A V1 Bot (no `member_id`) carries its member section only at session start,
resume or re-injection, so on its WARM turns `turn_message` adds the line alone through
`dashboard_agentic.unresolved_notice`, under the same gates and the desk gate; a V2 Bot's
essentials rebuild the whole section every turn; a read that fails adds nothing; and the apply reply, which builds the block
without a crew name, makes no read.

## The preview link opens the Dashboard tab; the tab reads `?preview=1`

The link `dashboard_preview` hands back (`instance.preview_url`) is a PAGE:
`/members?member=<exact crew name>&dashboard=preview`. The Members page opens that
Bot, opens the side panel on its Dashboard tab, and draws the staged page in the
same sandboxed frame as the live one, under the one preview label the chat's side
panel also uses (`DashboardPreviewLabel`: **Preview, not applied**, and that nothing
changes until the person answers in chat). The label drops once the staged page is
applied or expires, and the tab says the preview has closed. Switching
Bot drops the query, so the preview never follows a person to another mate.
The tab shows the dynamic dashboard for a preview whether or not the Dynamic Dashboard
Feature Preview is on: the staged page exists only in that form, and the person was
sent to look at it.

The link carries the crew NAME, not just the slug, because slugification is lossy and
the page and the read below both refuse a slug alone (`missing_member`).

To fill the frame, the tab reads
`GET /api/members/{slug}/dashboard?member=<name>&preview=1`, which serves the staged
page through the same renderer, the same masking pass and the same owner gate as the
live one, with `preview: true` in the body and `instance_version` left at the current
version. Nothing staged answers 404 `no_preview`, which the tab says in words (the page
was kept, discarded or expired) with the same way back to the live page.

One route and not two. A staged page carries the same Bot's fold values as the page
it would replace, so a route of its own would be a second place to get that owner gate
right; and a capability token would be a second credential for data its holder can
already read. Serving it through a different renderer would be worse than either: the
person would have been shown something other than what applying it gives them.
