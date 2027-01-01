# Refresh scripts and script records: the details

How outside data reaches `custom.latest.<type>`, and when a record is stale or failed.

**Refresh scripts.** For outside data (CI, tickets), put the poll in the page
itself: `dashboard_save` takes `refresh`, up to four `{type, every_min,
script}` entries. `script` is Python source defining `def refresh(ctx)` that
calls `ctx.crew_log_append(type, data, max_age_s=2 * every_min * 60)`; bind
`custom.latest.<type>`. It is versioned with the page and runs only once the
page is applied and the person has turned it on in Schedule (a new or changed
script waits for that; tell them it does): every `every_min` minutes, on each
Heartbeat, and when the person presses **Refresh data** on the tab, all with no model turn. A rollback runs the older script. Leave `refresh` out of a save to keep the stored scripts; pass
`[]` to remove them. Summaries: read `references/summaries.md`.

`custom` is what a script cron bound to you feeds without a model turn: each
`ctx.crew_log_append(type, data)` call lands as the latest record under
`custom.latest.<type>`, with the script's `data`, its ISO `at` and the `writer`
(`cron:<job id>`) the gateway stamped. Bind `custom.latest.<type>.data.<key>` for
a cell, or the whole `data` object for a script to draw. The record is the
script's own words: draw it as text, and show its `at` so a stale poll reads as
stale. Only a cron bound to you can write here, and it can never name who wrote.
The same cron can read your applied page and its current values back with
`ctx.dashboard_read()` (`page_html`, `page_version`, `fields`, `read`); a value it
could not resolve is in `read["missing"]`, never a default.

A record is not current just because it is the latest. Have the script pass
`max_age_s` (about twice its interval) to `ctx.crew_log_append`; the row then
carries `stale_after`, the gateway's write time plus that. When the job's run
fails, the gateway adds `failed_at` and `last_error` to each record that job
wrote, and lists the job in `custom.failures` even when it never landed a record.
Bind the row, not only its `data`, and draw it as stale or failed, never as
current, when `failed_at` is present or `Date.now()` is past `stale_after`. A
record exactly at `stale_after` is still current. Both marks clear only when
the job writes again, so a job that writes only on change stays marked failed
until its next change; write each run if the page must show recovery.
