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
send the user's credentials to that host.

Every route is the dashboard owner's only (`require_owner_dashboard_request`), is
registered through the remote-chat guard (`routes/taskrunner.py` `_local_files`,
like `GET /api/file-diff`), and is labelled in `dashboard/route_access.py`:

| Route | Action | Tier | Answer |
|---|---|---|---|
| `GET /api/file-diff/summary?path=<abs>&base=<base>&slot=<slot?>&view=<view?>` | `file_diff.summary.compute` | unstable | `FileDiffSummary` |
| `GET /api/file-diff/hunks?diff_id=&start=<0-based>&count=<1..200>` | `file_diff.hunks.read` | unstable | `FileDiffHunksPage` |
| `GET /api/file-diff/lines?diff_id=&side=old\|new&start=<1-based>&count=<1..2000>` | `file_diff.lines.read` | unstable | `FileDiffLinesPage` |
| `GET /api/file-diff/blob?diff_id=&side=old\|new` | `file_diff.blob.read` | unstable | the raw side of a `media` diff, HTTP Range supported |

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
  of patch text and always its first segment, so it may hold fewer than `count`;
  the client asks for the next page from the number it has loaded.
- A segment whose one line is longer than `index.LINE_CUT_BYTES` (4 MiB) carries
  `line_cut: true` and `line_bytes` (the line's full length, without its marker or
  newline); its `patch` holds the first 4 MiB of the line, cut on a UTF-8
  boundary, and the viewer offers the download. A `lines` page returns a line
  longer than 4 MiB cut the same way and names it in `cut_lines`
  (`[{line, bytes}]`, the line number and its full length without the newline;
  absent when no line was cut), and the expanded context shows the same cut
  notice with the download.
- A `lines` page carries at most `engine.PAGE_MAX_BYTES` (16 MiB) of line text and
  always its first line, so it may hold fewer than `count`; `start` and `lines`
  say what it holds, and the client steps by `lines.length`, never by the count it
  asked for.
- In a `cells` diff every segment carries `sheet`: the worksheet its first line
  belongs to (the last `### Sheet: <name>` line at or before it on the new side,
  or on the old side when the segment adds nothing), or null when none precedes
  it, which is always the case for a CSV.
- The summary waits up to 3 s (`SUMMARY_WAIT_SECS`). A diff still being computed
  answers `status: "computing"` with HTTP 200, and the client polls the same URL.
- Every other outcome of the summary is HTTP 200 with a `status` and, on failure, a
  `reason` from the table below.

The old `GET /api/file-diff` keeps its response shape. It has no 32 MB cap: when the
pair is over the panel's own pair budget it reads no body and answers
`{diff: "", original: "", status, reason: "too_large", diff_id}`, where `status` is
git's own verdict (`modified`, `clean` or `untracked`; `error` when git cannot say):
from the diff already run, or, when the size check comes first, from `git diff --quiet
HEAD`, which reads no body. So the panel opens a real edit in the paged diff by itself
even while that diff is still computing.
`diff_id` names the paged diff of the same file against `head` for the same
audience, so the panel switches to the paged view. A file `/api/file-read` would not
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
| `snapshot` | the newest change the chat `slot` records, before | the same change, after |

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
`status: "untracked"`).

Each git side also carries its git file mode (`old.mode`, `new.mode`): the blob's
mode from `ls-tree --full-tree` or `ls-files --stage`, and the working file's
executable bit as `100755` or `100644` (none on Windows). A repository with
`core.fileMode` false drops both, as git does. Equal bytes with different modes
are `modified`, never `clean`; the modes are part of the cache key, and the
viewer says "File mode changed from ... to ..." above the diff (alone when no
line changed).

A `snapshot` base needs `slot` (400 `slot_required` without it, and the slot gates of
`session_files._gated_slot`). Its sides come only through
`session_files.snapshot_sides(slot_key, path, state=)`, which answers
`(before, after, reason)`: each side a `Path` to a stored whole side, a `str` holding
the record's whole inline side, or None for no such side, and `reason` `ok` or why
there is no pair (`not_edited`, `still_changing`, `no_snapshot`, `snapshot_expired`).
An inline pair is staged straight into the diff's own staging directory and never
written to the snapshot store, so `files.snapshot_store_max_bytes = 0` still serves an
ordinary small edit. A change that names both stored whole sides
(`before_blob` / `after_blob`) is read from those, ahead of its inline pair: a large
edit's inline pair can be excerpt windows around the change that pass as whole, and
diffing them would drop the context and put the edit at the window's line numbers.
When those stored sides are gone the answer is `snapshot_expired`, never the excerpt. A tree without that helper answers
`base_missing` with `reason_detail: "snapshot_unavailable"`. While the running turn
is still changing the file the summary answers `computing`.

## The computation

All of it runs on a worker thread (`engine._pool`, two workers), never on the event
loop:

1. **Stage.** Each side is copied into a private staging directory under the cache
   and hashed (SHA-256) on the way, so a file that changes mid-computation cannot
   give the two halves of one diff different contents. A side over
   `HARD_CAP_BYTES` (2 GiB, memory protection only) is not copied: the summary
   carries its size and, for a working file, its SHA-256, with `reason: "too_large"`,
   and the viewer offers the download.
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
(`engine.deadline_secs`). The first deadline is sized from the working file; each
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

**Jobs.** Requests with the same path, base, view, audience mode and file state (the
working file's `lstat`, or the recorded change's hash) share one running job
(`engine.submit`). A request that stops waiting never cancels the job; a finished
job answers repeats for 30 s while its entry is still cached. A job whose old side
comes from git (`head`, `index`, `ref:`) is reused only until one request has
answered with its result: a commit, a stage or a moved ref changes that side without
changing the working file the key names, so the next request computes again. A
`snapshot` diff cannot move and keeps the 30 s reuse. `engine.submit` checks a kept
job's cache entry on disk, so the routes call it on a worker thread. A failed job
(`status` `error` or `not_git`) is kept until one request has answered with it, so
a failure that ends between two polls reaches the next poll; the request after
that, the viewer's retry, computes again. A file that keeps changing gets a new
file state on every poll; a job per poll would queue without bound and each poll
would wait on its own newest job. So `engine.submit` also tracks each file's newest
job by path, base, view and mode (`DiffRequest.slot_key`): until a request has
answered with that job's result, a request for the same file joins it whatever the
file's state is now, and the request after that computes the current state. A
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
Every other requester gets `redact`, the unconditional pass, as before.

The engine redacts each WHOLE normalized side before it is diffed, never the patch
(a patch shows lines out of the text the redactor reads). A side is fed in 1 MiB
chunks to `security.StreamRedactor`, which holds back the tail that could start a
credential (the `_STREAM_HOLDBACK_*` bounds, an open private-key block, a key name
waiting for its value) and joins it to the next chunk, so a credential that crosses
a chunk edge is masked whole and the output equals one whole-text pass.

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
it (an invisible joiner in a key name) reads as other characters there too: each
step that is not plain ASCII is put through the byte pass and read back as UTF-8,
and anything the pass still masks in that reading refuses the side the same way
(`engine._utf8_left_after_byte_pass`).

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
the edge. The PDF text check below steps the same way. Either failure answers `reason: "unsupported"` (`reason_detail`
`media_kind_mismatch` or `media_credential_detected`), and the viewer offers the
download. A PDF's text sits in compressed streams no byte scan reads, so a PDF side
is also extracted with the `extracted` view's bounded extractor and its text put
through the same refusal; a PDF that cannot be extracted is refused too
(`media_unverified`). An empty side has no bytes to serve and is not checked. With
no pass needed, both sides are served unchecked.

The audience mode is part of the cache key (`engine.redaction_mode`): `none` (no
pass), `owner_view` (the owner-view pass `_owner_view_pass`, which marks itself: a
companion's patterns ran, the core pass did not) and `credentials` (the full pass).
An entry is never a hit for a request that needs more redaction: a page request for
an entry less redacted than the requester's mode now is (`engine.serves`) is 404
`diff_expired` (the owner turned the switch back on, or another audience asks), so
the client recomputes.

## Summary fields

`small` carries both whole texts only when they fit the in-panel pair renderer's
budget, `website/src/pierre/renderBudget.ts` `isPierreFilePairWithinBudget`: at most
400 lines per side and 128 Ki UTF-16 code units for both sides together
(`pair_budget.within_pair_budget`). Past it the panel pages `hunks`. `redacted` says
whether the credential pass ran. `old` / `new` carry `exists`, `size`, `sha256` and,
for a text view, `lines`.

## Reasons

| `reason` | When | The viewer's action |
|---|---|---|
| `timeout` | The deadline passed | Retry |
| `unsafe_repo_driver` | The repository's config names a program a read could run | Choose another base, or download |
| `too_large` | A side over 2 GiB, a `hex` side over `HEX_MAX_BYTES`, or another normalizer ceiling (or, on the old route, a pair over the panel's budget) | Download (the old route also names `diff_id`) |
| `not_git` | No repository holds the file (`status: "not_git"`) | Choose another base |
| `unreadable` | A side could not be read (`reason_detail`: the open's code, such as `symlink_refused`; `sensitive_path` is HTTP 403) | Retry or download |
| `base_missing` | The base names nothing: an invalid or unknown ref, a snapshot with no whole before, or an `index` base for a file mid-merge (`reason_detail: "unmerged"`: conflict stages, no stage 0) | Choose a base |
| `snapshot_expired` | The recorded snapshot was cut or left the snapshot store | Choose a base |
| `unsupported` | The kind has no such view | Choose a view |

## Formats

`formats.py` owns kind detection and normalization. Every normalizer streams from
`src` to `dst`, stops at the deadline with `reason: "timeout"`, and answers
`ok=False` with a reason instead of writing a partial text; the engine deletes `dst`
on any failure. `text` and `hex` work for every kind; a pair the table does not list
answers `unsupported`.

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
| `text` | The bytes decoded as UTF-8 with replacement, universal newlines |
| `pretty` | Structured text re-indented (JSON, JSONL, minified one-liners) |
| `cells` | A notebook as one block per cell; a CSV, or a sheet as CSV per worksheet, with one record per line |
| `cells_outputs` | `cells` plus each notebook cell's outputs |
| `extracted` | The text a PDF or an Office document carries |
| `listing` | An archive's entries, one per line, sorted |
| `hex` | A hex dump, 16 bytes per line |
| `media` | None: the viewer compares the raw sides, served by `/api/file-diff/blob` |

Ceilings, each answering `too_large` past it: `STRUCTURED_MAX_BYTES` 256 MiB (a side
parsed whole for `pretty` or `cells`), `HEX_MAX_BYTES` 64 MiB (a larger side is
refused before any row is written, never dumped clipped: a change past the clip
would read as no change), `LISTING_MAX_MEMBERS` 100,000 archive entries,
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
over `formats_docs.SHEET_ROW_MAX_CHARS` (16 M characters) or over what the sink
still allows is `too_large` before any of it is held. A row whose first cell starts
with `### Sheet: ` is written fully quoted, so only the writer's own sheet headers
start a line with it; the header lines are indexed (`hunk.sheet`) for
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
SHA-256 of the engine version, each side's existence and SHA-256, the base kind, the
kind, the view and the audience mode (`engine.content_key`); only a 64-hex id is
ever turned into a path. An entry holds `summary.json`, `meta.json` (the audience
mode and the file's name), `patch`, `hunks.bin`, `old.txt` / `new.txt` with their
`*.lines.bin`, or `old.raw` / `new.raw` for a `media` view. Computations stage in
`.staging/<random>/` and are renamed into place whole; a staging directory older
than an hour is deleted on the next eviction.

Behind the sandbox mask, every file the engine creates in staging is created
fresh (`safe_open.open_write`: the name is removed, then opened
`O_CREAT | O_EXCL | O_NOFOLLOW`, owner-only), so it never writes through a link or
truncates a file a hard link shares. Every staged or cached file the engine and
the streaming normalizers read, and every snapshot blob, is opened without
following a link (`platform_compat.open_file_no_reparse`) and `fstat`-checked to
be a regular file (a blob also single-link). The blob route serves `old.raw` /
`new.raw` by name after the same check; the remaining check-to-serve window is
closed by the mask, not by this check.

An entry's directory mtime is its last read. After each store, the least recently
read entries are deleted until the cache fits `files.diff_cache_max_bytes` (default
4 GiB, loads clamped to [64 MiB, 1 TiB], read from the live config at each store);
the entry just written is never deleted. The data home's `cache/` tree is not a
sensitive leaf (`test_sandbox_governance_mask.py` pins the classified set), so an
entry is as readable as the files it was computed from: every side is a file the
owner's own disk or repository already holds.
