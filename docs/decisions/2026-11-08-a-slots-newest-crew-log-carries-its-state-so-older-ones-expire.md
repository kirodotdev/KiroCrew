# A slot's newest crew log carries the slot's state, so the older ones expire with the retention setting

Summary: When a slot moves to a new session id, its newest crew log carries every slot fold's state, its work tree and its session status, and each older crew log nothing still holds is closed `superseded`, which retention collects past `session.archive_retention_days` like `destroyed`.
Decided by: Bolin Chen (bolichen97), Kiro Crew maintainer
Date: 2026-11-08
Replaces: the rule in [`crew-log-core.md`](../system-specs/modules/crew-log-core.md),
"What the sweep selects", that `destroyed` is the only close reason that lets retention
collect a session's crew log.

## Decision
When a slot moves to a new session id, the gateway first writes every slot fold's state,
the state of the work tree the slot roots, and the slot's session status into the slot's
newest crew log, then closes each older crew log of that slot `superseded`, and the
retention sweep collects a `superseded` crew log once it is older than
`session.archive_retention_days`, the same as a `destroyed` one. Two exceptions keep
older crew logs exactly as before. When any older crew log of the slot holds a session
tree or creation record (a `session/spawned`, a `session/adopted`, a `session/released`,
or a `session/opened` that names a parent), or cannot be read for that, the carry stands
down for the whole slot: it carries nothing and closes none of them. And an older crew
log that holds an entry no carry holds is not closed `superseded`, and the sweep never
collects a `superseded` one that holds such an entry; a crew log that cannot be read for
that is kept the same way. Those entries are an Issue Radar crew's `radar/recorded` and
an installed app's own `app:<name>/<action>` entries in its chat slots' crew logs, which
the app reads back itself across every crew log of the slot.

- The state goes forward as one `session/carried` entry per slot fold, one for the
  work tree of the boards the slot roots, and one for the session status a gone
  worker's row reads, and a fold that reads one replaces its state with it. So the
  slot's state is not lost when its older crew logs go: the work ledger, a crewmate's
  dashboard values, work tree and refused writes, per-task costs, and whether a gone
  worker reads closed or lost. The history views
  that are not carried, and the other things lost, are under "Costs accepted".
- The work ledger is carried over every crew log its readers join, including the crew
  logs headed with a caller's own spelling of the slot (a `cron:<id>` key, or a Slack
  conversation's raw `slack:<ts>` key an older build used). Each opener records, in the
  new crew log's `session/opened`, the session key the slot's turns run under (the tab's
  effective session key on the dashboard, the conversation's own key on a channel), and
  the carry joins the crew logs headed with that key's ledger spelling. The new crew log
  is this build's own, so the first carry after an upgrade joins them with nothing an
  older build wrote. The carry also joins a spelling the gateway names the slot from
  (the key's filename fold, or a cron job's `cron-<id>` tab), found on the crew logs'
  headers, and any spelling a ledger write or a live read recorded. A new crew log whose
  opening states no session key is not carried, and none of its slot's older crew logs
  is closed. A carry replaces what a joined read folded before it, and each later carry
  folds over the carry before it, so a record keeps reading for a key the slot's first
  carry joined; a later carry that joins a key does not bring back the records the first
  one left out. No tab reaches that case: the gateway links a tab only while it has none
  and never clears a link, so a tab linked when it is created states that key in every
  crew log's opening, and a tab it links after the tab ran (a channel tab, a cron job's
  tab) is named from that key, so every carry joins it from the crew logs' headers, the
  first one included.
- A slot whose ledger join reads another conversation's crew logs carries nothing and
  closes nothing. A workflow's `workflow-<run>` fallback tab reads under its chat's key,
  so it joins the chat's crew logs, and a carry folded over them would hold the chat's
  records past the chat's permanent delete, which takes the chat's crew logs and none of
  the tab's. A joined crew log is the slot's own conversation's when its header names the
  slot or a raw caller key the gateway names the slot from. Three rules follow:
  - Such a slot's ledger read applies the chat's own ledger carry inside the leading
    run of the chat's crew logs, the way the chat's own read does, so it holds the
    chat's records however many of the chat's crew logs are left. A carry that a crew log headed with a
    later joined spelling holds is not applied. A permanent delete of the chat excludes
    the chat's crew logs from the read, which then holds none of the chat's records and
    all of the slot's own.
  - The sweep keeps a `superseded` crew log that holds a ledger record while another
    slot reads it through the join and holds no ledger carry of its own: a slot one of
    whose crew logs states, in its first opening or in the newest opening of a crew log
    an older build opened, a session key whose ledger spelling is that crew log's slot,
    or a slot the gateway names from that crew log's slot when that slot is a raw caller
    key. It reads that from the crew log tree alone. A `superseded` crew log that holds
    no ledger record is not kept for the join, since no ledger read can lose anything
    from it.
  - A slot's own older-build raw-key spellings (the `cron:<id>` crew logs of the
    `cron-<id>` tab) are carried: a slot's first crew log carries the ledger
    over them and closes nothing, applying that spelling's own carry inside its crew
    logs, and nothing is carried or closed when a crew log headed with a later joined
    spelling holds a carry of its own. A permanent delete of that conversation takes the
    slot's carrying crew log with it.

  So a record written under the key a slot's new crew log runs under keeps reading for
  a caller under that key after the carry and after retention.
- The close is withheld while a session-map key still maps the old session id, while
  the map cannot be read, and while a turn of the old session is still running. Reading
  the map can only hold a close back, never grant one.
- The sweep still reads nothing but the crew log tree.

## Why
`~/.kiro/crew/crew-log/sessions` grew without bound whatever the retention setting
said: a reset, a discarded conversation, a rewind and a restart whose resume fails each
leave a crew log behind that no close reason let the sweep take. Collecting those on age
alone would have deleted live slot state, because every slot-keyed fold reads every crew
log its slot ran under. Of the three options in the decision brief (carry the state
forward, let old slot state expire, keep every crew log of a live slot), carrying it
forward is the only one that both stops the growth and keeps what the slot's reads show.

## Costs accepted
- A crew log that no later crew log of its slot follows (a closed tab, an archived chat)
  is still kept for as long as before. Whether those should expire is a separate
  decision.
- An Issue Radar crew's crew logs that hold its ledger are kept as before, and its ledger
  is not carried. Letting them expire needs the app to give core its unit order through a
  generic seam, a later change made together with the app's repository.
- The same holds for an app's own entries: a crew log in which an app kept one is kept
  as before, whichever app wrote it, since nothing carries those entries and the app's
  read of its slot would lose them. Letting them expire needs a carry the app writes
  itself, a separate change.
- A slot that created a session, was created by one, or was adopted or released keeps
  its older crew logs as before, because the session tree and the ownership checks read
  them. Letting them expire needs a carry of creation records those checks accept, a
  separate change. Each move of such a slot reads its older crew logs back to the record
  that keeps them, bounded by what the carry's own fold of those crew logs already reads.
- A fold state too large for one crew log entry is not carried, and that slot's older
  crew logs are kept.
- A slot whose ledger join reads another conversation's crew logs keeps its own crew logs
  (it carries nothing), and that conversation keeps the `superseded` ones that hold ledger
  records while the slot reads them: a workflow's fallback tab and its chat, and a tab
  linked to a channel conversation's or a cron job's key it is not named from.
- The operator's work-board rebuild (`work_ledger.rebuild_from_projection`) also reads
  each worker's own crew logs, for reports made before reports were written into the
  board's crew log. A worker's carry is for the worker's own slot, so once that worker's
  older crew logs are collected a rebuild no longer finds those reports and writes the
  items without them. Reports made since are in the board's crew logs and are carried.
- A board read past its unit limit (the newest 512 crew logs) says how many crew logs it
  left out. The carry holds what the read showed, but once the left-out crew logs are
  collected that count reads zero.
- The context panel's history is not carried. The panel reads the slot's usage over
  every crew log it ran under: the context trend, each past turn's detail, the newest
  turn's breakdown and the fullest turn of the last days. Once the older crew logs are
  collected, the panel covers only the turns of the crew logs still kept, and so do the
  slot-wide token, credit and compaction totals in the same record.
- The root card's tool tally is not carried. The card counts the tool calls of the
  slot's succession chain, and loses the calls of a collected crew log in it. The
  card then reads its list as not whole, so it never says a tool was not called. A
  carry is written for the slot and a reset starts a new chain, so carrying the tally
  would put an earlier conversation's calls into a later one.
- A sub-agent run's records are not carried. The Subagents panel, the task timeline and
  the child lookups read the slot's sub-agent runs over every crew log it ran under, so
  once a crew log is collected a run it started has no card and no timeline rows. With
  the default 30 days a finished run's card has already left the panel's 24-hour window,
  so what goes is the run's timeline; with a retention of 0 days the card goes at the
  next sweep. A run the gateway still pins to a crew log, or still owes a closer there,
  stands the carry down.
- `session/carried` is not an entry an older build may skip, so after going back to a
  build without this change, every slot whose crew logs hold a carry (a chat, crewmate or
  conductor that moved to a new crew log on the newer build and carried, or a slot whose
  first crew log carried the ledger of a raw caller key it is named from) reads an empty
  work ledger and its slot panels refuse to read until the newer build runs again.
  Nothing on disk is lost, and the newer build reads all of it again.
- The sweep still runs only when a transcript archive is written, at most once an hour.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/23082 -- the issue: crew logs closed by a
  reset or left unclosed by a restart are never collected.
- https://github.com/kirodotdev/KiroCrew/issues/23082#issuecomment-6673256291 -- the
  maintainer's comment that kept `destroyed` as the only collected close and set out the two
  shapes a fix could take, retention per slot or a carry of every slot fold into the slot's
  current crew log. This entry records the second.
- https://github.com/kirodotdev/KiroCrew/pull/34264 -- the pull request that adds this
  entry, opened under the maintainer's account (bolichen97) to fix #23082 with the carry,
  the second of the two shapes the comment above sets out.
- https://github.com/kirodotdev/KiroCrew/pull/34264#issuecomment-7196767388 -- the maintainer decision on this pull request that keeps the Issue Radar app's crew logs and a slot's session-tree records out of the carry.
- https://github.com/kirodotdev/KiroCrew/pull/34264#issuecomment-7400043549 -- the
  maintainer decision on this pull request that a slot whose ledger join reads another
  conversation's crew logs carries and closes nothing, and that its ledger read applies
  that conversation's own carry inside that conversation's crew logs.
- https://github.com/kirodotdev/KiroCrew/pull/45285 -- the pull request that lets an
  installed app keep its own entries in its chat slots' crew logs and read them back
  across every crew log of the slot; the Issue Radar app's copy writes its ledger that
  way, so those entries are kept on the same terms as `radar/recorded`.
