# File diff

## Overview

The dashboard's file viewer shows a complete diff of a file of any size and any
format. The gateway computes every diff; the browser asks for one summary, then
pages hunks and context lines by `diff_id`. Nothing in this path holds a whole side
in memory: each side is copied to disk, normalized to text by a streaming
normalizer, redacted in overlapping chunks when the audience needs it, and diffed by
git.

| Concern | Where |
|---|---|
| The routes | `src/kiro_crew/dashboard/file_diff/handlers.py` |
| The computation, the job table, the page readers | `src/kiro_crew/dashboard/file_diff/engine.py` |
| Staging the two sides (git, the working file, a chat snapshot) | `src/kiro_crew/dashboard/file_diff/sides.py` |
| Kind detection and normalization to text | `src/kiro_crew/dashboard/file_diff/formats.py` |
| The chunked credential pass | `src/kiro_crew/dashboard/file_diff/redact_stream.py` |
| The hunk and line indexes | `src/kiro_crew/dashboard/file_diff/index.py` |
| The no-follow opens of staged and cached files | `src/kiro_crew/dashboard/file_diff/safe_open.py` |
| The on-disk cache | `src/kiro_crew/dashboard/file_diff/cache.py` |
| The panel's own pair budget, as the gateway reads it | `src/kiro_crew/dashboard/file_diff/pair_budget.py` |
| Whole snapshots of the files a chat turn changed | `src/kiro_crew/dashboard/file_diff/blob_store.py` |
| The wire types | `website/src/api/fileDiffTypes.ts` |
| The owner/OFF verdict | `src/kiro_crew/dashboard/handlers/files.py` `_file_view_redactor` |
| The cache budget key | `files.diff_cache_max_bytes` (`src/kiro_crew/config/sections_files.py`) |

## Routes

An untrusted UNC path (Windows) is refused on its text alone, 400
`unc_path_refused`, by `/summary` and by the old `GET /api/file-diff` before any stat,
realpath or repository lookup: the first such probe of `\\host\share\x` would already
send the user's credentials to that host. Each refusal writes a `denied` SEL event
(`file_diff` and `file_diff_summary`, error `unc_path_refused`, the path as asked), as
the other file routes do. A share under a drive letter mapped to it is
the file browser's spelling of that drive's files, so both routes admit it in the
drive's spelling (`_drive_spelling`, read off the loop), as the viewer's file routes
do, and judge and open `Y:\proj\x`; a share no drive is mapped to stays refused. The session snapshot lookup matches a
changed file by Windows identity (`_same_file`: a drive letter replaced by its mapped
share, case folded, `\\?\UNC\` folded), so the newest recorded change wins whichever
spelling recorded it. A stalled resolver answers 503 `path_probe_busy`, a real
sensitive match 403.

Every route is the dashboard owner's only (`require_owner_dashboard_request`), is
registered through the remote-chat guard (`routes/taskrunner.py` `_local_files`,
like `GET /api/file-diff`), and is labelled in `dashboard/route_access.py`:

| Route | Action | Tier | Answer |
|---|---|---|---|
| `GET /api/file-diff/summary?path=<abs>&base=<base>&slot=<slot?>&view=<view?>&change=<id?>` | `file_diff.summary.compute` | unstable | `FileDiffSummary` |
| `GET /api/file-diff/hunks?diff_id=&start=<0-based>&count=<1..200>` | `file_diff.hunks.read` | unstable | `FileDiffHunksPage` |
| `GET /api/file-diff/lines?diff_id=&side=old\|new&start=<1-based>&count=<1..2000>&offset=<byte?>` | `file_diff.lines.read` | unstable | `FileDiffLinesPage` |
| `GET /api/file-diff/blob?diff_id=&side=old\|new` | `file_diff.blob.read` | unstable | the raw side of a `media` diff, HTTP Range supported, sent from one no-follow open (`safe_open.open_read`), never reopened by name |

- `path` is absolute and normalized as sent, never resolved by the route: a link is
  refused by the checked no-follow open (`_open_checked_file`), not followed. A
  sensitive path (`is_sensitive_path`, on the path as sent and again on the
  validated target inside the open) is 403 `{"error": "Access denied"}`.
- A bad argument is 400 with a `code`: `path_required`, `invalid_base`,
  `invalid_view`, `invalid_diff_id`, `invalid_side`, `invalid_page`.
- A `diff_id` the cache no longer holds, or an entry file that is not a regular
  file, is 404 `diff_expired`; the client asks for the summary again.
- `hunks` pages hunk SEGMENTS (see Index below): `total` counts segments, while
  the summary's `stats` (`additions`, `deletions`, `hunks`) count the whole diff
  and git's own hunks. One page carries at most `engine.PAGE_MAX_BYTES` (16 MiB)
  of patch text, counted as drawn (a byte that is not UTF-8 is drawn as a
  four-character escape, so it costs four), and always its first segment, so it may
  hold fewer than `count`; the client asks for the next page from the number it has
  loaded.
- A segment whose one line is longer than `index.LINE_CUT_BYTES` (4 MiB) carries
  `line_cut: true`, `line_bytes` (the line's full length, without its marker or
  newline) and `line_next_offset` (the bytes of the line its `patch` holds); its
  `patch` holds the first 4 MiB of the line, cut on a UTF-8 boundary. A `lines`
  page returns a line longer than 4 MiB cut the same way and names it in
  `cut_lines` (`[{line, bytes, next_offset}]`, the line number, its full length
  without the newline and the bytes returned; absent when no line was cut).
- The rest of a cut line is read in parts: `lines` with `offset=<byte>` answers one
  part of line `start` from that byte of it (`index.read_line_part`), at most 4 MiB
  and cut on a UTF-8 boundary, drawn with the diff's one byte policy, as `lines:
  [part]` with `offset` and `next_offset` (the byte the next part starts at, null at
  the line's end); a line the side does not hold, or an offset past the line's end
  (one test, `index._line_reaches`: a newline or the end of the text inside the
  first `offset` bytes of the line, read in bounded pieces, so an offset never reads
  into the next line), answers `lines: []` and `next_offset: null`. The part is read from the cached side
  text, which the audience's pass already masked, through the same page entry check
  (`_page_entry`) as every page; `count` is ignored. A cut segment that only removes
  its line reads the old side at `old_start`, any other the new side at
  `new_start`, and a cut context line the new side. The cut notice
  (`LineCutNotice`) offers "Show the next part" from `line_next_offset` or
  `cut_lines[].next_offset` and shows each part in place of the one before it, with
  its byte range, after the cut line's start (the notice follows the patch) and in the tint of
  its line's kind (red for a removed line, green for an added one, none for an unchanged line;
  its lower edge fades while more of the part sits below the fold, `MORE_BELOW_MASK`), so an edit past the cut is readable while the page holds at most
  one part; it also offers the download. The notice is keyed by its source (diff id,
  side, line, first offset), so a card kept across comparisons starts a new notice
  and the old one's request is aborted. A failed part keeps its error: a 404
  `diff_expired` runs the expired-aware recovery (`useExpiredAwareRetry`: the
  summary and pages are read again and the notice starts over, so the reader presses
  "Show the next part" once more), any other failure re-reads the part from its
  retry button.
- A `lines` page carries at most `engine.PAGE_MAX_BYTES` (16 MiB) of line text, counted
  as drawn like a hunks page, and always its first line, so it may hold fewer than `count`; `start` and `lines`
  say what it holds, and the client steps by `lines.length`, never by the count it
  asked for. A gap's press ("Show all hidden lines", "Show N more") asks again after
  the last line shown until the lines it names are in, at most
  `ContextGap.PAGES_PER_PRESS` (8) pages per press; past that the bar stays with the
  lines still hidden.
- In a `cells` diff every segment carries `sheet`: the worksheet its first line
  belongs to (the last `### Sheet: <name>` line at or before it on the new side,
  or on the old side when the segment adds nothing), or null when none precedes
  it, which is always the case for a CSV.
- The summary waits up to 3 s (`SUMMARY_WAIT_SECS`). A diff still being computed
  answers `status: "computing"` with HTTP 200, and the client polls the same URL.
- Every other outcome of the summary is HTTP 200 with a `status` and, on failure, a
  `reason` from the table below.
- The SEL outcome of a summary, and of the old `GET /api/file-diff`, comes from one
  table (`file_diff/disposition.py`): a safety refusal is `denied` whatever its HTTP
  status (`unsafe_repo_driver`; `unreadable` with `sensitive_path`,
  `symlink_refused` or `invalid_path`; `unsupported` with `media_kind_mismatch`,
  `media_credential_detected`, `media_unverified` or `wide_credential_detected`),
  every other answer `allowed`, and the row's `error` is `reason:detail` (the reason
  alone without a detail, and for `unsafe_repo_driver`, whose detail quotes
  repository config). A clean pair whose view met such a refusal still answers
  `clean`; the refusal travels to the route under a private summary key
  (`disposition.REFUSAL_KEY`) the route pops before it sends the summary. The old
  route keeps a refused checked open's code the same way (answer `status: "error"`
  as before) and records `unreadable:<code>`.

The old `GET /api/file-diff` keeps its response shape. A modified pair whose HEAD body or
working bytes are not UTF-8 carries `lossy: true` beside its bodies: two different bytes
decode to one replacement character, so the panel pages that pair (`PagedFileDiff`),
which draws each byte as its escape, and a dirty editor keeps the bodies as its
baseline. The paged view opens such a pair on its `text` view (`initialView`), since a
parsing view (a notebook's `cells`) decodes both bytes alike; the picker still offers
the others. It has no 32 MB cap: when the
pair is over the panel's own pair budget it reads no body and answers
`{diff: "", original: "", status, reason: "too_large"}`, where `status` is
git's own verdict (`modified`, `clean` or `untracked`; `error` when git cannot say):
from the diff already run, or, when the size check comes first, from `git diff --quiet
HEAD`, which reads no body. A file HEAD does not hold is `untracked` only when `git
status --porcelain` lists it as `??`; a staged new file goes to the same `git diff
--quiet HEAD` and is `modified`, as it is inside the budget. Before the first commit
there is no HEAD to diff, so the index entry decides: an added file is `modified` and
a file with no entry (an ignored one) is `clean`. HEAD is named once, by `rev-parse
--verify --quiet HEAD^{commit}` and then `<commit>:<path>`: the blob's size and body
are read from that object id and every `git diff` names that commit, so a commit
landing in between changes none of them; before the first commit no revision-naming
`git diff` runs, the live ref is not asked again, and a file past the budget is
`modified` only when the index lists it (`ls-files --cached`), since `status` would
compare it with a first commit landing meanwhile. Only exit 1 of that
probe reads as "HEAD holds no such file" (no commit yet included); any other exit, a
size git does not give, or a spawn the OS refuses is `error` and reads no HEAD body. A git probe that
fails or times out costs the status only (`error`): a working file past the budget by
itself, sized once before the first git call, still answers `too_large`. The panel
also pages an `unsafe_repo_driver` answer, so the paged view names that reason and
offers the download; an editor with unsaved edits gets no baseline for either answer,
a note giving the reason, and no added-line count. So the panel opens a real edit in the paged diff by itself.
The route starts no paged diff and names no `diff_id`: the panel reads it on every open
of a tracked file, so staging and diffing there would hold each open of a large file.
The paged view asks `/summary` when it mounts. A file `/api/file-read` would not
decode (an archive, a raw binary) has no text pair either: in diff mode the panel
shows the paged view in place of its binary card, which still replaces the preview
and still refuses editing. A repository refused for a
repo-named driver answers `reason: "unsafe_repo_driver"`.

## Bases

| Base | Old side | New side |
|---|---|---|
| `head` (default) | `git show --no-textconv <oid>` of `HEAD:<rel>` | the working file |
| `index` | the staged copy, `:0:<rel>` (the stage spelled out, so a file named `0:x` is not read as stage 0 of `x`) | the working file |
| `ref:<rev>` | `<commit>:<rel>` | the working file |
| `snapshot` | the change `change` names (else the newest change the chat `slot` records), before | the same change, after |

A `ref:<rev>` revision must match `[A-Za-z0-9_][A-Za-z0-9_./@{}~^+-]{0,254}` and hold
no `..`, so it can never be read as an option; it is then resolved with
`git rev-parse --verify --quiet --end-of-options <rev>^{commit}`. Anything else is
`base_missing`. The repository is discovered from the nearest folder above the
file that still exists, so a file deleted together with its folder still shows its
deletion; the path git reads is the file's own path relative to the work tree.
git prints that work tree resolved, so the relative path is taken from the
resolved folder (`realpath` of the nearest existing folder) plus the rest of the
path below it, and a file reached through a linked folder (a linked home, macOS
`/tmp`) still names its own tracked copy for `head`, `index` and `ref:`; the rest
is not resolved, so a link there is still the open's to refuse. A
blob spec is resolved with `rev-parse --verify --end-of-options`
and its type checked with `cat-file -t`; a file that is not in that commit or the
index is a side that does not exist (an untracked file against `head` is
`status: "untracked"`, unless git ignores it: a literal `ls-files` finds no index entry for
the path and `git check-ignore -q --no-index` says so (without `--no-index` git also matches
the argument against the index as a pathspec, so an untracked `*.md` beside a tracked
`README.md` would read as not ignored); the summary is
`clean` with no diff, as `git status` lists no change, and nothing is published for it). Absence is only git's own answer: `rev-parse --verify
--quiet HEAD` exiting 1 (no commit yet) or a `--literal-pathspecs ls-tree` of the path
that succeeds and lists nothing (literal, since as a pathspec a name starting with `:`
names another file). A probe that fails any other way is `unreadable`, never an empty
side (`sides._path_absent`), and so is an index `ls-files` cannot read
(`git_index_unreadable`). `sides.git_env` drops the pathspec modes a caller's shell
may export (`GIT_LITERAL_PATHSPECS`, `GIT_GLOB_PATHSPECS`, `GIT_NOGLOB_PATHSPECS`,
`GIT_ICASE_PATHSPECS`): each call sets its own exact match, and git refuses the
literal mode beside the glob or icase one. A blob is staged only after `cat-file -s` gave its size, and
a staged copy past the cap is `over_cap` whatever that size said.

Each git side also carries its git file mode (`old.mode`, `new.mode`): the blob's
mode from `ls-tree --full-tree` or `ls-files --stage`, and the working file's
executable bit as `100755` or `100644` (none on Windows). A repository with
`core.fileMode` false drops both, as git does. Equal bytes with different modes
are `modified`, never `clean`; the modes are part of the cache key, and the
viewer says "File mode changed from ... to ..." above the diff (alone when no
line changed). A `modified` file whose served sides draw nothing (no hunk, or
an equal inline pair) and whose mode did not change changed inside a masked
credential or in its line endings: the viewer says git reports a change it
cannot show, and names no line; a mode change beside changed bytes keeps that
notice under the banner. A zero-byte file that is added or deleted (one side
missing, the other empty, no hunk) has no line to draw, so the viewer says
"Empty file" and does not open a blank pair. A stored snapshot side carries its capture id
(`Side.source_id`), made of the text before capture-time redaction: two ids that
differ make the pair `modified` and key its cache entry apart even when both
stored copies hold the same masked bytes. A whole inline pair has no capture id
and its pre-mask text is gone, so an inline side that holds a redaction tag
(`[REDACTED`) is its own source: two equal sides with a mask are `modified`
(the viewer says it cannot show the change), equal sides without one are
`clean`. A working file whose bytes differ from its base but that git stores as the base once
it reads the file in (a CRLF checkout of an LF blob, a `working-tree-encoding` file) is `clean`
too (`sides.worktree_matches_base`, `Side.same_as_base`, part of the cache key). The answer is
git's own conversion of the bytes already staged: `git hash-object --path=file` of the staged
working copy against `git hash-object --no-filters` of the staged base, both run in the diff's
staging folder outside every repository (discovery stops there), with one generated attributes
line for `file` as the only attributes there are. That line holds what `check-attr text crlf eol
working-tree-encoding` reports for the path, value by value (`text`/`crlf` set, unset, `auto`,
`input`; an `eol` of `crlf` or `lf`; an encoding name of letters, digits and `._:+-`), so no
`filter` reaches the call and no driver can start; `core.autocrlf` and `core.safecrlf=false` are
passed as `-c`. Git then decides everything else itself: its text detection under `text=auto`
and `core.autocrlf`, a NUL or lone carriage return under a forced rule, and every encoding its
iconv knows (Shift JIS, UTF-7 and the rest). The attributes are the repository's own (`.gitattributes`, `.git/info/attributes`), read under the
engine's hardened env and the operator's own `GIT_ATTR_NOSYSTEM`; `core.autocrlf` is read with
`config --get` (`--type=bool-or-str`, so `yes` and `on` count as true) under the operator's own
`GIT_CONFIG_GLOBAL`, `GIT_CONFIG_SYSTEM` and `GIT_CONFIG_NOSYSTEM` (git's defaults when unset).
These reads start no program, and that env reaches no other git call of the engine. The
shortcut is not taken when: `core.attributesFile` is set in any config scope git reads (the
local, worktree, global and system files and what they include; the probe pins the attributes file
to the null device and cannot read it) or the default `$XDG_CONFIG_HOME/git/attributes` file
exists; `ident` or `filter` is set for the path (a conversion the probe does not apply); `check-attr` prints `set` for `text` or `crlf` and the
`ls-files --eol` attribute column (git's own reading) is not a `text` rule (the string
`text=set` is no rule to git); the encoding reads `set` or holds another character; a rule is
`auto` (`text=auto`, or `core.autocrlf` with no attribute deciding) and the index does not hold
the base blob itself (`ls-files --stage`) or that staged blob holds a carriage return (git keeps
a CRLF the index already holds, its `has_crlf_in_index` rule); `hash-object` fails, writes any
warning or error (an encoding iconv does not know), or answers no object id. The shortcut runs
under its own half of what is left of the diff's deadline, and a timeout or any refusal inside
it leaves the pair `modified` and the diff going on.

Before its first repository command (`repo_of`), the engine reads `git version` (one cheap call, no cache, so an upgraded git is seen at once)
and refuses a git older than 2.32 with `unsafe_repo_driver` / `git_too_old`: the hardened env
relies on `GIT_CONFIG_COUNT` (2.31) and `GIT_CONFIG_GLOBAL` (2.32), which an older git ignores.
A version line that cannot be read counts as too old; a `git version` that fails is `not_git` /
`git_unavailable`.

A `snapshot` base needs `slot` (400 `slot_required` without it, and the slot gates of
`session_files._gated_slot`). The client sends `change` (`ts|before_blob|after_blob`, the
viewer's `recordedChangeId`, which names the edit by its stored sides; a bare `ts` pins nothing;
400 `bad_change` past 512 characters), so a view opened on one edit keeps that edit when a
later turn edits the file again; a change not on record answers `snapshot_expired`. Its sides come only through
`session_files.snapshot_sides(slot_key, path, state=)`, which answers
`(before, after, reason)`: each side a `Path` to a stored whole side, a `str` holding
the record's whole inline side, or None for no such side, and `reason` `ok` or why
there is no pair (`not_edited`, `still_changing`, `no_snapshot`, `snapshot_storing`,
`snapshot_expired`). `snapshot_storing` is a stored side the turn runner's capture
has queued and not written yet (`blob_store.is_pending`): the turn is done but the
store's one worker is still redacting it. It is not expired. The summary route
answers it with `computing` and starts no job (`handlers._recorded_change`), so the
panel polls until the side is written, and a job that meets it anyway answers
`timeout`, which offers a retry. `session-file-diff` serves the change's ids for
such a side at once, so **Show changes** still opens the snapshot base.
A stored side holds the file's bytes: a side whose file holds a byte that is not
UTF-8 is captured as text that keeps that byte (`surrogateescape`, the read's
`exact` text in `chat_turn/file_changes.py`) and written back as the byte, so an
edit that swaps one such byte for another stores two sides that differ there, while
the turn record shows a replacement character. A copy's last budget read, rename and
prune, and every prune a lowered budget starts, run under one lock
(`blob_store._publish_lock`), and a capture that meets a budget of `0` (one queued
before the owner set it) clears the store before it returns, so a budget set to `0`
while a capture is in flight leaves no copy on disk. A whole after read once with
its exact text is stored from that read, not read again.
An inline pair is staged straight into the diff's own staging directory and never
written to the snapshot store, so `files.snapshot_store_max_bytes = 0` still serves an
ordinary small edit. A change that names both stored whole sides
(`before_blob` / `after_blob`) is read from those, ahead of its inline pair: a large
edit's inline pair can be excerpt windows around the change that pass as whole, and
diffing them would drop the context and put the edit at the window's line numbers.
When those stored sides are gone the answer carries `reason: "snapshot_expired"`,
beside the record's own pair when it has one, and **Show changes** opens that answer
in the snapshot view, which says the sides
expired, rather than a working-tree diff of another change. That answer can carry the
same change id a tab is already open on, so **Show changes** also marks that file's
`snapshot` summaries of the chat stale (`invalidateSnapshotSummaries`), and the open tab
asks again and shows the expiry instead of the summary it cached. A tab reused for another
recorded change starts from its own base again (`PagedFileDiff` resets on a new
`change`), so a base picked for the earlier one does not stand in for it.
A change with no stored sides whose inline pair is such windows answers `no_snapshot`
(`session_files.pair_is_excerpt`): the turn runner marks it `excerpt: true`, and a
record written before that marker is told by both sides holding a whole
`... (N lines not shown)` line (`dashboard/file_change_gap.EXCERPT_GAP_LINE`,
the pattern the writer's line comes from). A whole file holding such a line on both
sides reads as an excerpt too, which costs it only the paged view. The dashboard's
SDK `SessionChanges` then draws the recorded pair from `session-file-diff` in the
paged view's body (`PagedFileDiff`'s `recorded`), with the reason notice when the
record holds no pair either. While the running turn
is still changing the file the summary answers `computing`, but only for a lookup of the
newest change: a request that names a recorded change (`change`) is a finished record
and is served while a later turn edits the file.

## The computation

All of it runs on a worker thread (`engine._pool`, two workers), never on the event
loop:

1. **Stage.** Each side is copied into a private staging directory under the cache
   and hashed (SHA-256) on the way, so a file that changes mid-computation cannot
   give the two halves of one diff different contents. A side over
   `HARD_CAP_BYTES` (2 GiB, memory protection only) is not copied: the summary
   carries its size, with `reason: "too_large"`, and the viewer offers the download.
   Staging lives in the cache's disk budget (`files.diff_cache_max_bytes`): a git or
   working side larger than what the budget leaves it (the base first, then the working
   file gets the budget less the base's size) is over the cap the same way, before it
   is copied, so a pair cannot fill the disk before the entry's own budget check.
   The files built from the sides count against the same budget (`engine._texts`):
   every derived writer (the `.masked` and `.pre` copies, the `.norm` text and the
   redacted `.txt`) gets the bytes the budget leaves when it starts as its limit
   (`safe_open.open_write`'s `limit`), refuses a write that would pass it before any
   of it lands, and its staged input is removed as soon as it is complete, so a copy
   or a view that expands its side (a `hex` dump is about four times it) answers
   `too_large` instead of filling the disk.
   A side whose normalized text passes git's diff limit (`engine.GIT_DIFF_MAX_BYTES`,
   1023 MiB, xdiff's `MAX_XDIFF_SIZE`, past which `git diff` fails) is `too_large` too,
   never `unreadable`.
   A working file whose size at open is over the cap is not read at all, and a file
   that grows past it while copied stops being read at the first chunk that passes
   it (its digest is empty), so neither spends the deadline hashing bytes no one uses.
2. **Normalize.** `formats.detect_kind` picks the kind from the name and the first
   8 KiB; the requested view, or the kind's default, is written to text by
   `formats.normalize_to_file`. A side that does not exist, or holds no bytes, is
   the empty text, written directly and never handed to a format parser, so an
   added or deleted notebook, workbook, Office document, PDF or archive (and an
   empty snapshot side) diffs as all-added or all-removed. The kind comes from the
   first side holding any bytes. A failed normalize deletes its partial output and
   the diff answers the normalizer's reason, with the kind, view and sides known.
3. **Redact.** Only when the audience needs it (next section).
4. **Diff.** `git diff --no-index --histogram -U3 --text --no-textconv --no-ext-diff`
   over `old.txt` and `new.txt`, with the hardened prefix
   (`-c diff.textconv= -c core.attributesFile=/dev/null -c core.fsmonitor=`),
   `git_command_env()`, `GIT_ATTR_NOSYSTEM=1`, and `GIT_CEILING_DIRECTORIES` at the
   cache, so no repository around the data home is read.
5. **Index.** `hunks.bin` holds one record per hunk segment: git's hunks are cut
   into segments of at most `index.SEGMENT_MAX_LINES` (2,000) lines and
   `index.SEGMENT_MAX_BYTES` (4 MiB) of patch text, and a line longer than
   `index.LINE_CUT_BYTES` (4 MiB) sits alone in its segment. A record names the
   body's byte range, git's function-context text (first segment of a hunk only),
   the four header numbers of the lines the segment holds, a cut line's length
   and flags. Each segment's header is written from its own numbers
   (`@@ -a,b +c,d @@`, git's spelling, so an uncut hunk reads as git wrote it).
   `<side>.lines.bin` holds the byte offset of every 256th line, so a page is one
   seek away, and a `sheet` `cells` diff adds `<side>.sheets.json` (the line and
   name of each `### Sheet:` line). No walk reads more than 64 KiB of a line at
   once, so a line of any length costs bounded memory.
6. **Publish.** The staging directory is renamed into place as `<diff_id>/`.

Every git call of the old side's repository is preceded by
`repo_exec_driver_reason`: a repository whose own config names a program a read
could execute (`filter.<name>.clean`, `diff.<name>.textconv`, ...) is refused with
`reason: "unsafe_repo_driver"` and `reason_detail` naming why, before any read.
That detail quotes the repository's config key, so every refusal summary puts its
`reason_detail` through the request's redactor (`engine.refusal_summary`).
A refusal raised before either side is staged reports `new.exists` from an `lstat`
of the working file (a regular file, never a link), so the viewer still offers the
current file's download.

**Deadline.** 10 s plus 1 s per MiB of the larger side, at most 600 s
(`engine.deadline_secs`). A request whose sides go through a credential pass earns
5 s per MiB instead: the pass and the wide-text check read every byte of both
sides, about 2.4 s per MiB measured on a 10 MiB log, so at 1 s per MiB such a text
diff answered `timeout` from about 8 MiB. A pass over the sides' raw bytes (a
`hex` dump, a `media` side's check) earns 75 s per MiB once its sides are staged,
while that stays under 600 s (to about 7.9 MiB): each side is read in every wide
reading it may hold, 46 to 49 s per MiB of the larger side for two sides of a
shared library (with a dump's byte pass, its UTF-8 read-back and the dump's text
pass) and 22 s for two sides of an image, so a hex diff answered `timeout` from
about 1 to 2 MiB and a 4 MiB image did too. Past about 7.9 MiB the diff keeps the
allowance it has without (1 s per MiB for `hex`, 5 s for `media`) rather than
hold one of the two workers for the whole cap on a pass the cap may not cover.
The first deadline is sized from the working file; each
side's staging reads its own size first (the blob's `cat-file -s`, the working
file's or the stored snapshot's `fstat`) and copies under the deadline that size
earns (`sides._widen`), so a large base is not cut short by a small working copy.
Each git call's timeout is what is left of it, and the
copy, normalize and redaction loops check it per chunk; past it the answer is
`reason: "timeout"`. A compressed tar (gzip, bzip2, xz) is expanded by
`formats_archive._TarReader` in 64 KiB steps that each check it, never by
`tarfile`'s own `r|*`, which expands each 10 KiB of input in one unbounded call:
a few hundred bytes of bzip2 would otherwise hold a worker for minutes and take
gigabytes. An xz stream whose decoder needs more than 128 MiB is `unreadable`.
The index writers (`index.index_patch`, `index_lines`, `index_sheets`) take the
deadline as a check they call every 1,024 reads of at most 64 KiB, so indexing a
large patch or text stops with the rest. A workbook's rows check it per sheet, row
and segment. A `.docx` or `.pptx` read (`doc_parser.parse_admitted_ooxml`) takes the
deadline too: it is checked around each part's parse, at every element, text unit,
table row and cell of the docx walk (`doc_blocks.docx_text`'s `check`, blank cells
included), and before and after each slide of a deck, whichever of it and the deck's
own strict deadline comes first, so no read returns after it; past it the read
answers `timeout`, ahead of a `too_large` for text over the cap.

**Jobs.** Requests with the same path, base, view, audience mode and file state (the
working file's `lstat`, or the recorded change's hash) share one running job
(`engine.submit`). A request that stops waiting never cancels the job; a finished
job answers repeats for 30 s while its entry is still cached. A job whose old side
comes from git (`head`, `index`, `ref:`) is reused only until one request has
answered with its result: a commit, a stage or a moved ref changes that side without
changing the working file the key names, so the next request computes again. A
`snapshot` diff cannot move and keeps the 30 s reuse; the summary route checks its
stored sides on every request first (`session_files.change_is_expired`), so once one
is gone the answer is `snapshot_expired`, never a kept result; a job stages the very
record it was admitted for, so a later edit of the file is a different job. Jobs
wait in `engine._waiting`, at most `engine._MAX_WAITING` (4) of them; the pool holds
argument-free `engine._drain` calls, at least one per waiting job and never more than
four, and a free worker takes the waiting job asked for most recently. Each request
stamps the job it joins (`Job.asked`). A waiting job no request has asked for in
`_ABANDONED_SECS` (15 s) is forgotten before it runs, and a new job past the limit
takes the place of the waiting job asked for longest ago, so an open view is never
held behind a closed one and never waits for a place. A forgotten job is never
settled: a request still waiting on it answers `computing`, and the next one starts
afresh. A view in a hidden tab stops asking (`PagedFileDiff`'s `autoLineByLine`,
`pollFileDiffSummary`'s `visible`) until it is on screen again, so it neither displaces
nor runs ahead of the visible one. Two views of one file share one query and one poll,
so the poll asks while any mounted view of that query is on screen
(`fileDiffQueries.useFileDiffSummary` counts them), not on the word of the view that
started it. A running job is stopped only when no request has asked for it in
`_ABANDONED_SECS` while a job someone still asks for waits for a worker
(`engine._stop_if_abandoned`, which drops the waiting jobs nobody asks for first).
It stops at its next scan step (each step of `engine._raw_windows` or of a PDF's
text check, each call of the credential pass in `engine._texts`), leaves the table
first so a viewer that comes back starts afresh, and ends with an answer nobody
reads. So a Hex scan in a hidden tab, which may run for minutes, gives up its
worker to an open view at its first scan step 15 s after its tab stopped asking; a
PDF's text extraction has no step and is bounded by the deadline alone.
`engine.submit` checks a kept job's cache entry on disk, so the routes call it on
a worker thread. A failed job
(`status` `error` or `not_git`) is kept until one request has answered with it, so
a failure that ends between two polls reaches the next poll; the request after
that, the viewer's retry, computes again. A file that keeps changing gets a new
file state on every poll; a job per poll would queue without bound and each poll
would wait on its own newest job. So `engine.submit` also tracks each file's newest
job by path, base, view and mode (`DiffRequest.slot_key`): until a request has
answered with that job's result, a request for the same file joins a running job
whatever the file's state is now, and the request after that computes the current
state. A job that has finished for an older file state is never handed out as final to
a poll that sees a newer one (`Job.identity`, `engine.wait(identity=)`): that poll
answers `computing` and the next one, which sees the same file state, starts a fresh
job, so a file saved while its diff ran is not left showing the older diff. The
refusals are counted per file (`engine._withheld`, a poll that skips a finished job to
start a fresh one counts too): after `_MAX_WITHHELD` in a row the next poll is
answered with the finished job, so a file written for as long as its diff takes
settles on a result one state old and never stays `computing`. A
`snapshot` request never joins: its identity is one chat's recorded change, which
does not move, and another chat's change to the same file is a different diff.

## Who gets a redaction pass

`handlers/files.py` `_file_view_redactor(request)` is the file viewer's one verdict
per request. When `_owner_view_bypasses_credential_pass` holds (the requester is
the dashboard owner AND the owner's redaction switch, `security/redaction_switch.py`,
reads OFF) it answers `_owner_view_redactor()`: `redact_owner_view_via_context`,
which keeps a composed companion's patterns and exfiltration carve-outs while the
core credential pass stands down; or None when the active credential policy is the
public `DefaultCredentialPolicy`, whose owner-view pass returns every text as given.
With None, `GET /api/file-read`, `GET /api/file-diff` and every `/api/file-diff/*`
route run no redaction pass at all, so reading costs what git and the disk cost.
Every other requester gets `redact`, the unconditional pass, as before. The switch is
about the files on disk: a `snapshot` base diffs transcript text, which
`/api/project/session-file-diff` delivers masked whatever the switch says, so the summary
route runs the full pass for it even for the owner with the switch off.

The engine redacts each WHOLE normalized side before it is diffed, never the patch
(a patch shows lines out of the text the redactor reads). A side is fed in 1 MiB
chunks to `security.StreamRedactor`, which holds back the tail that could start a
credential (the `_STREAM_HOLDBACK_*` bounds, an open private-key block, a key name
waiting for its value) and joins it to the next chunk, so a credential that crosses
a chunk edge is masked whole and the output equals one whole-text pass. When either side is over 256 KiB, counted in characters (`security.redaction._DECODED_TEXT_MAX`), both sides are read as written only, as a whole text that long is, by every credential read of either (their streams, the media, PDF, wide-text and byte-view checks, the hex view's UTF-8 check of what its byte pass left, and the cells and names masked while a side is normalized), so the pair's scan does the work main's does and a line both sides hold reads alike on both: one decision per diff, before either side is read (`redact_stream.reading`; [security](security.md), "Inside a JSON string"). The pass over the view's text of both sides, which a view can make longer than its source (a hex dump, a workbook's cells), also reads both as written when either of those texts is over 256 KiB, one more decision for both. The file diff keeps this bound off the event loop too, because a diff runs against a deadline on a pool of two workers, so a large pair is read as main reads it.

A view that escapes the source's own characters would split a credential before
that pass runs: the CSV `cells` view writes a newline inside a quoted field as the
two characters `\n` (`formats_stream.RecordEscaper`). For an audience with a pass,
such a side (`engine._ESCAPING_TEXT_VIEWS`) is redacted as raw text first and
normalized from that copy, then redacted again. A workbook builds each cell's text,
and an archive listing each member's name, before it escapes it, so the normalizer
gets the pass too (`Sink.redact`) and puts every value that holds a character the
writer escapes or quotes through it first (`Sink.masked`).

A view that renders bytes (`hex`) is redacted on its BYTES first
(`redact_stream.redact_bytes_file`, each byte read as one Latin-1 character), then
dumped: hex digits never match a credential pattern and the ASCII column splits one
across rows, so a pass over the dump alone would let a token in a binary file
through. The Latin-1 read cannot match a credential written at UTF-16 or UTF-32
spacing (NUL between the characters, common in executables and registry exports),
so for an audience that needs the pass `engine._vet_byte_side` first runs
`platform.context.wide_content_is_flagged` over each 1 MiB step of each side
(the overlap rule below), and a flagged side answers `reason: "unsupported"` with `reason_detail`
`wide_credential_detected`. A UTF-8 credential with a multi-byte character inside
it (an invisible joiner in a key name) reads as other characters there too: the
byte pass's output, the bytes the dump is drawn from, is read back as UTF-8 a step
at a time (each step that is not plain ASCII), and anything the pass masks in that
reading refuses the side the same way (`engine._utf8_left_after_byte_pass`). So
each side goes through the byte pass once.

A view that copies the source's characters (`text` for any kind, a CSV's `cells`,
a JSON file's `pretty`) reads each side as UTF-8, except that the `text` view
decodes marked UTF-16/UTF-32 text with its byte order mark's codec. The kind comes
from one side's first bytes, so the other side can be the same file saved as
UTF-16 or UTF-32 (a Windows editor's default, later saved again as UTF-8): in a
view that reads UTF-8 its characters then sit between NUL bytes and the text pass
matches nothing. For an audience that needs
the pass `engine._vet_wide_text_side` checks each step of both sides before either
is written, and a flagged side answers `unsupported` / `wide_credential_detected`
too. The check (`engine._wide_flagged`) is the delivery gates' detector plus a
reading of the whole step in each wide codec that may hold a credential
(`wide_text.readings`, both byte orders and both widths, per alignment), put
through the same refusal test a text side gets. On a side the text view decodes
with a wide codec, each step's raw bytes are also read as single-byte text and
as UTF-8 and put through that refusal test: a single-byte writer can append an
ASCII or UTF-8 credential to a marked wide file, and the wide decode turns it
into other code points the text pass cannot match. Which alignments are read is
decided by what the pass itself reads, never by a list of spellings, in two ways:

- **A run.** Four characters in that codec that the pass reads as printable ASCII
  (`wide_text.read_as_ascii`: tab, line feed, carriage return, every code point
  whose NFKC form is printable ASCII, so the full-width forms count, and the
  letters of the pass's own case fold), each of which may follow characters the
  pass drops one by one (`wide_text.read_past`: every control and format character
  and every `default_ignorable` code point). One byte search per codec, guarded by
  a one-class-per-byte lookahead on its first code unit.
- **A control code.** The pass's control readers
  (`security.redaction._CONTROL_READERS`: a terminal, a renderer of the marked
  codes, a page) drop a whole code, payload included, and a control string's
  payload can be any character, so no per-character set covers it. Every such
  code starts with an escape or a C1 control; an alignment that holds one is
  decoded and those same readers are asked whether what they leave holds a run
  (`wide_text.left_by_a_control_reader`). The viewer keeps no copy of their
  grammar.

`test_a_wide_reading_is_given_whenever_a_control_reader_leaves_a_run` pins the
rule itself: for seeded texts of codes, payloads, invisible and full-width
characters, a reading is given in every codec whenever one of the readers leaves a
run. The patterns are built on first use (about 0.5 s, once per process). A step
with no wide text costs about 0.2 s per MiB for ASCII text, about 0.5 s for random
bytes or an ELF binary (they hold C1 code units, so their UTF-16 alignments are
decoded and put to the readers), and about 0.7 s for long runs of NUL bytes. The
detector
alone lifts each run of ASCII separately, so a credential with a character outside
ASCII inside its label (an invisible joiner in `Bearer`) is two runs and matches
nothing; the whole reading is where the pass reads past that character. The hex
and `media` checks use the same function. A wide side with no credential in it
still shows, and the owner's own view with the switch off is checked only for what
a composed policy would mask.

A `media` side is served as it is by `/blob`, so for an audience that needs the
pass `engine._vet_media_side` checks each side first: it must detect as the diff's
own kind (the kind comes from one side, and the other may be text under a media
name), and no 1 MiB step of it may hold what the delivery gates
refuse (`security.exfil.refuses` with the request's redactor, plus
`platform.context.binary_content_is_flagged` and `wide_content_is_flagged`). For the
owner's own view with a composed policy (`owner_view` below) the checks keep only
that policy's own patterns: a step is refused exactly when the owner-view pass would
change it (`engine._refused`, `engine._core_flagged`), since the core pass and its
detectors stand down for the owner.
Steps overlap by at least 8 KiB, and a step that ends inside a run carries the
whole run into the next one, up to one step (`engine._carry`): a run ends only at
whitespace or printable ASCII that is not a credential character, so NUL, other
controls and invisible or other non-ASCII characters cannot cut a credential at
the edge. That carry is for bytes read as characters. In a wide encoding the bytes
of an invisible character can be run-ending bytes (U+200B is `0b 20` in UTF-16),
so the wide readings are carried on their own (`wide_text.Scan`): each step is
searched and read joined to the step before it. Wide text across an edge, a
discovery run the edge splits included, is found and read whole up to one step in
length, the same bound as the byte carry; a wide credential spread over more than
one step (1 MiB) is not read whole. Each step's bytes are searched twice, so the
search costs about twice the figures above. A step's verdicts are not kept in the
delivery gates' shared verdict cache (`platform.context.scan_verdicts_not_kept`):
each step is bytes no gate scans again, and keeping them would evict the 256
verdicts other uploads reuse. The scans themselves run in full. The PDF text
check below steps the same way. Either failure answers `reason: "unsupported"` (`reason_detail`
`media_kind_mismatch` or `media_credential_detected`), and the viewer offers the
download. A PDF's text sits in compressed streams no byte scan reads, so a PDF side
is also extracted with the `extracted` view's bounded extractor and its text put
through the same refusal; a PDF that cannot be extracted is refused too
(`media_unverified`), while an extraction the deadline stopped answers `timeout`. An empty side has no bytes to serve and is not checked. With
no pass needed, both sides are served unchecked.

The audience mode is part of the cache key (`engine.redaction_mode`): `none` (no
pass), `owner_view` (the owner-view pass `_owner_view_pass`, which marks itself: a
companion's patterns ran, the core pass did not) and `credentials` (the full pass).
An entry is never a hit for a request that needs more redaction: a page request for
an entry less redacted than the requester's mode now is (`engine.serves`) is 404
`diff_expired` (the owner turned the switch back on, or another audience asks), so
the client recomputes.

A redacted entry (`owner_view` or `credentials`) is also keyed on the rule set that
redacted it, `engine.rules_token`: a value new in every gateway process, the
platform's governance generation (`platform.context.governance_generation`, moved by
every context install, a composed companion included) and the owner's published
redaction setting (`redaction_seams.generation`), the two values
`platform.context._scan_verdict` keys its kept verdicts on. `DiffRequest` reads it
when the request is made, before any pass runs, and it is in the job, slot and
content keys and in `meta.json`; an entry whose rules move while it is computed
stays keyed under the rules read then, so no later request hits it. A
page request for a redacted entry whose recorded rules are not the ones in force
(`engine.current_rules`) is an audited denial and 404 `diff_expired`, so the client
recomputes the summary under the current rules. A credential a newer detector or
a newly composed companion masks is therefore never served from an entry an older
rule set wrote. The cost: each redacted diff is computed once more after a gateway
restart, and the entries the old process wrote age out under the size budget. A
`none` entry ran no pass, has no rule set in its key, and is kept across restarts.

## Summary fields

`small` carries both whole texts only when they fit the in-panel pair renderer's
budget, `website/src/pierre/renderBudget.ts` `isPierreFilePairWithinBudget`: at most
400 lines per side and 128 Ki UTF-16 code units for both sides together
(`pair_budget.within_pair_budget`). Past it the panel pages `hunks`. `redacted` says
whether the credential pass ran, and `redacted_count` how many values it replaced (the
passes that write a side count; the scans that vet a side run the uncounted pass, so
one value is not counted once per scan; a value masked at capture time, before the
diff, is not counted, and one value on both sides counts twice); the
viewer's **Credentials hidden** badge shows only when that count is above zero. `old` / `new` carry `exists`, `size` and,
for a text view, `lines`; never a digest of the raw bytes, which would fingerprint text the credential pass may have masked. The same holds for every checksum the normalizers write (an archive member's CRC, a notebook payload's CRC) and for a capture id: for an audience with a credential pass they are keyed with a secret of the gateway process (`file_diff/fingerprint.py`), so equal bytes still read equal and no value can be recomputed from a guess; the owner without a pass sees the plain CRC. A diff's checksums are keyed with a key of that diff alone (`fingerprint.diff_key` of its diff id, the same for both sides), so the listing of another archive, one the user controls and whose checksums they choose, shows values that cannot be compared with a masked member's. A capture id is still keyed with the process secret, so inside one capture mode two captures of the same text share an id. `same_bytes`
says whether the two sides hold the same bytes (the mode-only banner needs only that).
In the `text` view, the header's "Open in editor" link and each hunk's link open the
current file at the first line the change touches (an added line, or the line now
where a deleted one was), read off the inline pair or the hunk's patch; the leading
context git adds above a change is not the target. Every other view opens at line 1.

## Reasons

| `reason` | When | The viewer's action |
|---|---|---|
| `timeout` | The deadline passed | Retry |
| `unsafe_repo_driver` | The repository's config names a program a read could run, or git is older than 2.32 (`git_too_old`) | Compare with something else, or download |
| `too_large` | A side over 2 GiB or over what the cache budget leaves it, a text over git's 1023 MiB diff limit, a `hex` side over `HEX_MAX_BYTES`, or another normalizer ceiling (or, on the old route, a pair over the panel's budget) | Download |
| `not_git` | No repository holds the file (`status: "not_git"`) | Compare with something else |
| `unreadable` | A side could not be read (`reason_detail`: the open's code, such as `symlink_refused`; `sensitive_path` is HTTP 403) | Retry or download |
| `base_missing` | The base names nothing. `reason_detail` says which, and the viewer picks its sentence by it: `invalid_ref` or `unknown_ref` (no commit, branch or tag has that name; the sentence quotes the name typed), `unmerged` (an `index` base for a file mid-merge: conflict stages, no stage 0), `still_changing`, or a snapshot with no whole before (`no_snapshot`, `not_edited`, `no_recorded_change`) | Compare with something else |
| `snapshot_expired` | The recorded snapshot was cut or left the snapshot store | Choose a base |
| `unsupported` | The kind has no such view | Choose a view |

`reason_detail` is a code for the viewer, not text for the reader. The viewer
draws it only for `unsafe_repo_driver`, where it names the driver the reader
configured; every other code stays on the notice element (`data-detail`) for a
bug report. A cut segment that only removes a line offers no download: the
download is the current file, which does not hold that line. A recorded edit
spells a deleted file, an unreadable one and an emptied one all as an empty `after`, so the
snapshot staging reads an empty inline side as a file that is not there, unless the turn
runner marked the entry `after_read` (its turn-end read found the file): then
`snapshot_sides` hands the empty side over as `session_files.EXISTING_EMPTY` and the side
exists, so an emptied file keeps its editor link. A recorded chat edit
(the `snapshot` base) offers no download at all, for a cut line, a context gap or a
refusal notice: the download is the file on disk now, which a later turn may have
rewritten, not the side on screen. A hunk draws no
"N unmodified lines" row of its own (`hunkSeparators: 'simple'`): the gap bar
above it already says the lines are hidden and expands them. A summary REQUEST the
gateway answers with a 4xx code (not a summary with `status: "error"`) gets the notice of
the nearest reason: `not_found`, `not_edited` and `invalid_base` read as `base_missing` (compare
with something else). `invalid_base` has its own sentence: the route refuses a revision
name over 255 characters before git reads it, so the name may exist, and the sentence says
it was not accepted and names the limit. A path the policy refuses
(`access_denied`, `unc_path_refused`), a transcript that cannot be read (503), any other code, a
network failure or a 5xx has no sentence that would be true, so it keeps the plain retry
(`requestFailureReason`).

## Formats

`formats.py` owns kind detection and normalization. Every normalizer streams from
`src` to `dst`, stops at the deadline with `reason: "timeout"`, and answers
`ok=False` with a reason instead of writing a partial text; the engine deletes `dst`
on any failure. `text` and `hex` work for every kind; a pair the table does not list
answers `unsupported`.

A zip is a `sheet` or an `office` document by its extension. Under `.zip`, `.jar`,
`.war`, `.whl` or `.apk` it is an `archive`. Under any other name it is read as a
workbook or a document only when the member names in its first local file headers
say so (`xl/workbook.xml`, `word/document.xml`, `ppt/presentation.xml`, or a part
under `xl/`, `word/` or `ppt/` beside `[Content_Types].xml`, `_rels/.rels` or
`docProps/`). The names are read header by header, each stepped over by its own
size, never searched for in the bytes: text inside a member, a folder named
`password/` or a nested document does not turn an archive into a document its
only view cannot read. A member with no size in its header (a zip written as a
stream) ends the walk, so such a package under no telling name is an `archive`.

A text file with no telling extension is an `svg` when the root element of its first
8 KiB is `svg` (`_is_svg`). The stdlib expat parser reads the prolog (an XML declaration,
processing instructions, comments, a doctype with its internal subset) and stops at the
first start tag; when the head cuts that tag, the parser reports it as the unclosed
token and the name is read there. Every other parser error reads as "not an SVG": an
encoding it cannot read, a malformed doctype, and an entity declaration that is external
or whose value names another entity (refused, so a reference expands one level to a literal
value, never recursively; measured on the densest 8 KiB head tried: about 5.5 MB in about 15 ms). No external entity or DTD is ever fetched. A UTF-16 or UTF-32 head
with a valid byte order mark is detected as `text` before the NUL check and decoded by
the text view with its wide codec. The mark is read through an incremental decoder: an
incomplete final code unit or surrogate pair at the end of an 8 KiB head is allowed as
a window cut, while the same bytes in a shorter head (the whole file) mean a truncated
file and stay `binary`, as does a complete illegal code unit. Unmarked UTF-16 holds NUL
bytes, so it stays `binary` (shown as hex), as does a binary head starting `FF FE` that
does not decode as clean wide text.

| Kind | Views, default first |
|---|---|
| `text` | `text` |
| `json` | `text`, `pretty` |
| `notebook` | `cells`, `cells_outputs`, `text` |
| `csv` | `cells` (a table), `text` |
| `sheet` | `cells` |
| `office` | `extracted` |
| `pdf` | `extracted`, `media` |
| `image` | `media` |
| `svg` | `media`, `text` |
| `video`, `audio` | `media` |
| `archive` | `listing` |
| `binary` | `hex` |

| View | Text written |
|---|---|
| `text` | The source's text with universal newlines. Marked UTF-16/UTF-32 (a valid byte order mark at the start, decoding with no NUL code point) is decoded with that wide codec, read from the same 8 KiB head `detect_kind` reads; bytes that do not decode are written as their backslash escapes (`errors="backslashreplace"`) instead of replacement characters, so two sides that differ only in a truncated or invalid wide byte still show the change. Otherwise a byte that is not UTF-8 is kept as itself (`safe_open.KEEP_BYTES`): it passes the normalizer and the credential pass as a lone surrogate and is written back as that byte, so git compares the source's own bytes and two sides that differ only there (a Latin-1 file) show the change. The hunk and line responses show such a byte as its own escape (`\xe9`) and double a run of literal backslashes that leads into what would read as such an escape (`\xHH`, or a byte that is drawn as one), so two different bytes, and a byte and the text of its escape, read as different texts (any other backslash is left as it is). The policy is one per diff: when either side's text holds such a byte (`index.holds_non_utf8`, recorded as `escapes` in `meta.json`), every hunk segment and every lines page doubles such runs, so a byte in one hunk and the text of its escape in another still read apart. This page format is `engine.ENGINE_VERSION` "4" and later, part of the content key, so an id of the earlier format is never rebuilt into it; an entry whose meta names no `escapes` decides per piece, and the summary carries no inline pair for a side that holds one. `cells` of a CSV does the same. The views that parse the source (`pretty`, a notebook's `cells`) decode with replacement |
| `pretty` | Structured text re-indented (JSON, JSONL, minified one-liners), laid out as `json.dumps(indent=2, ensure_ascii=False)` writes it by one loop over an explicit stack (`write_json`, no recursion, strings through `json`'s C escaper). Every number is written as the document spells it (`parse_json`): a float that would not print back as its token, `-0` and an integer of more than 4,000 digits are kept as their token (`JsonNumber`), so `1.00000000000000001` and `1.00000000000000002`, or `0` and `-0`, stay apart. A side that is not one JSON value is read line by line (each line read with a byte bound before it is decoded, `\r\n` read as `\n`): a line that parses is re-indented, any other is written as it is. A side past `STRUCTURED_MAX_BYTES`, or one value past the container budget, is read that way only when its first non-blank line is one JSON value of its own (JSON Lines); otherwise, and for one line past the ceiling, it answers `too_large` |
| `cells` | A notebook as one block per cell, a markdown cell's `attachments` as one `[attachment "name": mime, crc XXXXXXXX]` line per payload after its source (the name is a JSON string, put through the audience's pass before it is quoted when quoting changes it; the CRC is the one an output payload carries (`_payload_digest`, MIME type read as its media type in lower case, parameters such as `; charset=utf-8` ignored): all whitespace removed only for a type whose payload is always base64 (`_is_base64_mime`: an image other than SVG, and `application/pdf`), so re-wrapping such a payload is no change while a space in a text, SVG, JSON, audio, video or any other string is a change (an `audio/x-mpegurl` playlist is text, so re-wrapping an audio or video payload shows as a change), and the JSON serialization (`write_json`, its numbers exact) of a payload under a JSON MIME type or of any other value, a native JSON object or array; each row is written as it is made, under the output cap and the deadline); each text of a notebook block (a source, a stream, a traceback, a plain-text payload) is written with one newline added after it, so a text gaining a final newline reads as one more empty line (`_cell_block`); a CSV, or a sheet as CSV per worksheet, with one record per line. Both workbooks are read as cells with their types (`_write_sheets`), and a text cell that could be read as something else is written with a leading `'` (Excel's own text mark): text that prints like a number, `True`/`False`, a date, a time of day, a duration or an error value, text that starts with `=` or `'` or holds ` =`, and empty text. So the number `42` becoming the text `"42"`, a formula (cached or never cached) becoming its own text, and an error (`#N/A`, `#SPILL!`) becoming its name are changed cells; a real error cell, typed `e`, stays plain. A formula follows its cached value (`42 =SUM(A2)`), an array formula carries its range (`{A1:A3}`) and a data-table formula its attributes (`=TABLE(...)`), a duration is written `[48:00:00]` so it differs from a time of day, and the pattern is linear in a cell's length (a 32,767-digit cell is matched in milliseconds). An explicit empty text (a null-valued inline string) is written `'`, and an absent cell is written empty. A date cell of the values workbook is read as its serial and dated with the reader's (openpyxl's) own conversion (`_serial_dates`), because the reader dates serial 60, Excel's fictitious 1900-02-29, as the 1900-02-28 of serial 59 (Python has no such day): serial 60 is written `1900-02-29`, every other date, time and duration as the reader dates it. Two time serials less than a millisecond apart still read as one cell, since the conversion rounds to the millisecond |
| `cells_outputs` | `cells` plus each notebook cell's outputs; a payload that is not plain text is one `[mime, N bytes, crc XXXXXXXX]` line, so an edit that keeps the size still shows; an error output shows its traceback, and an nbformat 3 output lists every payload key it holds |
| `extracted` | The text a PDF or an Office document carries |
| `listing` | An archive's entries, one per line, sorted by path (stably: entries with the same path, a directory and a file included, and spelled `./x`, `x/`, `a//b` or `a/./b` alike (`_path_key`; a `..` component is kept as written, since where an extract writes such a name depends on the tool), keep the archive's order, so swapping them is a change): name, size, the CRC-32 of a regular member's bytes (a tar member is hashed as the walk reads past it, so a same-size edit shows; an old GNU sparse tar member is hashed over its extent map and the bytes it stores, so its holes are never expanded; a PAX sparse member has `-`: its extent map is not compared), the type and Unix mode, and a symbolic or hard link's target (`-> target`, masked and escaped as a name, charged to the names budget). The owner and group of a tar member are not listed |
| `hex` | A hex dump, 16 bytes per line |
| `media` | None: the viewer compares the raw sides, served by `/api/file-diff/blob` |

Ceilings, each answering `too_large` past it: `STRUCTURED_MAX_BYTES` 16 MiB (a side
parsed whole for `pretty` or `cells`; compact records of small objects become tens of times
their size in Python objects, so the ceiling keeps one parse to the order of half a GiB; the
view answers `too_large` and the reader can choose the `text` view), `HEX_MAX_BYTES` 64 MiB (a larger side is
refused before any row is written, never dumped clipped: a change past the clip
would read as no change; `engine._texts` refuses it before the byte credential
pass too, which would only spend the deadline and answer `timeout`), `PARSE_MAX_CONTAINERS` 1,000,000 objects and arrays in one parsed value (a document, a JSON Lines record or a notebook; counted outside strings before the parse in one linear pass, an unterminated string running to the end of the text, since a one-key object costs about 44 times its text), and `PARSE_MAX_VALUES` 3,000,000 values (every object, array and scalar counted once, outside strings, in the same pass: the root, a value after each comma and the first value of each non-empty container; a flat array holds one container and millions of scalars, each kept as an object, so it is bounded too, in the same pass), `LISTING_MAX_MEMBERS` 100,000 archive entries (for a zip, the central-directory records counted from the end record the way `zipfile` walks them, the directory ending 76 bytes earlier when the end record is a ZIP64 one and the location still names the classic end record (a `zipfile` from before its ZIP64 end-record fix, the same test `zipfile` makes; no guess from a record boundary), before it builds one `ZipInfo` per record whatever count the end record declares),
`LISTING_MAX_NAME_CHARS` 64 M characters of entry names, and for tar extension
headers (a GNU long name or link, a PAX or Solaris header) `TAR_EXTENSION_MAX_BYTES`
64 KiB per header, `TAR_EXTENSIONS_MAX_BYTES` 256 KiB and `TAR_EXTENSION_CHAIN_MAX`
16 links per chain (`tarfile` holds every body of a chain at once), and
`TAR_GLOBAL_PAX_MAX_BYTES` 64 KiB for all global PAX headers of a walk (each is
copied into every later member). `formats_archive._BoundedTarInfo` charges each
declared size before `tarfile` reads the body, reads past a sparse member's
extent map (old GNU extension blocks, the GNU 1.0 map) without keeping it, and the
walk drops every member `tarfile`'s stream mode would otherwise keep,
`EXTRACT_MAX_CHARS` 16 M characters of extracted text.

A zip side (a listing, a workbook, an Office document) is vetted on the handle
`zipfile` reads next by `zip_vet.vet_zip_fileobj`, which caps the inventory
`zipfile` will actually use: the classic end record's, or the ZIP64 record's when a
ZIP64 locator precedes it, even beside a small classic record. A sheet row is sized
before `csv.writer` builds it: a workbook stores a repeated string once, so a row
over `formats_docs.SHEET_ROW_MAX_CHARS` (256 K characters, each cell counted as
`csv.writer` and the escaper can expand it) or over what the sink still allows is
written in records that each fit, the part past the first behind
a `### Row <n> from column <c>` line, so one wide row never hides an edit
elsewhere in the workbook; the sink's own limit still ends a side that is too big
as a whole (`too_large`). A row whose first cell starts
with `### Sheet: ` or `### Row ` is written fully quoted, so only the writer's own
header lines start a line with it; the header lines are indexed (`hunk.sheet`) for
the `sheet` kind only, so a CSV record with that text stays a record. A formula
cell is written as its cached value, a space, then its formula (only the formula
when no value is cached), so an edited formula whose result is unchanged still
shows as a change.

An `extracted` side is read whole or refused, never written empty or partial. A
side is staged under the masked `file-diff-cache` leaf, which the public
`doc_parser` path screen (`is_sensitive_path`) refuses by design, so a `.docx` or
`.pptx` is opened once without following a link, vetted on that handle, and parsed
from it by `doc_parser.parse_admitted_ooxml`: it skips that path screen and nothing
else (the hardened XML parser, the inventory vet, the per-entry cap and the strict
deck bounds all apply) and raises `DocumentRefused` on any refusal, which the
normalize answers as its reason (`too_large`, `timeout`, `unreadable`,
`unsupported`). A `.docx` whose main part is missing, over the entry cap or
malformed is refused, not read as a document with no text. The parser is asked for
one character past `EXTRACT_MAX_CHARS`, so text the cap would cut is `too_large`.
A PDF the extractor child cut (`PdfExtraction.truncated`: its page or character
limit) is `too_large`, never its prefix published as the whole document.

A `cells` CSV text writes every record on one physical line
(`formats_stream.RecordEscaper`), so a hunk never starts inside a quoted field:
inside a quoted field a newline is written as the two characters `\n` and a
backslash as `\\`; nothing outside a quoted field changes. A `"` outside a quoted
field opens one, `""` inside it is an escaped quote, any other `"` closes it, the
grammar the viewer's table parser reads and unescapes. A sheet's rows go through
the same escaper; its `### Sheet: <name>` lines do not.

## The cache

`$KIROCREW_HOME/file-diff-cache/<diff_id>/`, owner-only (0700), a top-level data-home leaf masked in every agent sandbox (`sandbox_leaves._CREW_HIDDEN_LEAVES`) so a same-UID agent cannot swap a staged side for a link the unsandboxed gateway then writes through or serves. `diff_id` is the
SHA-256 of the engine version (`engine.ENGINE_VERSION`, bumped whenever the engine or a normalizer writes a different text, so an entry an older build wrote is never reused; `7` since an old GNU sparse member's checksum, `8` since the clean-checkout probe, JSON numbers, the SVG sniff, archive path keys and the staged-byte limits, `9` since marked UTF-16/UTF-32 text is decoded in the text view), each side's existence and SHA-256, the base kind, the
kind, the view, the audience mode, for a redacted mode its rule set, and for a
`media` view the file's name, which `/blob` answers with (`engine.content_key`); only a 64-hex id is ever turned into a path. An entry holds
`summary.json`, `meta.json` (the audience mode, the rule set and the file's name), `patch`, `hunks.bin`, `old.txt` / `new.txt` with their
`*.lines.bin`, or `old.raw` / `new.raw` for a `media` view. Computations stage in
`.staging/<random>/` and are renamed into place whole; a staging directory older
than an hour is deleted on the next eviction. A worker publishes its entry and trims
the cache to the budget as one step under one lock (`cache.publish_and_fit`): two
workers that finish together would otherwise each count the other's entry, and each
delete it, so both diffs would expire. The second worker trims the older entry and
keeps its own.

Behind the sandbox mask, every file the engine creates in staging is created
fresh (`safe_open.open_write`: the name is removed, then opened
`O_CREAT | O_EXCL | O_NOFOLLOW`, owner-only), so it never writes through a link or
truncates a file a hard link shares. Every staged or cached file the engine and
the streaming normalizers read, and every snapshot blob, is opened without
following a link (`platform_compat.open_file_no_reparse`) and `fstat`-checked to
be a regular file (a blob also single-link). The blob route serves `old.raw` /
`new.raw` by name after the same check; the remaining check-to-serve window is
closed by the mask, not by this check. Each side is served under its own type,
read from its own first 4 KiB (`media_mime.media_mime`: `formats.detect_kind` and
the magic of each recognized image, audio, video, PDF and SVG format), never from
the file name or the other side, so a PNG replaced by a JPEG serves `image/png` and
`image/jpeg`; bytes no rule recognizes are `application/octet-stream` (with
`nosniff`), and an SVG side gets the sandboxing policy. It answers `Cache-Control: no-store`, so the
browser never shows a side again without this route's audience check, which a
credential pass turned on since must be able to refuse.

An entry's directory mtime is its last read. After each store, the least recently
read entries are deleted until the cache fits `files.diff_cache_max_bytes` (default
4 GiB, loads clamped to [64 MiB, 1 TiB], read from the live config at each store);
the entry just written is never deleted, so a diff whose own bytes exceed the whole budget is refused (`too_large`) before it is stored (`engine.compute`). The store is the data home's
`file-diff-cache` leaf, which the sandbox masks from an agent (`sandbox_leaves.py`;
`test_sandbox_governance_mask.py` pins the classified set), so a sandboxed agent
cannot read or plant an entry; an entry holds only sides the owner's own disk,
repository or recorded chat edits already hold.
