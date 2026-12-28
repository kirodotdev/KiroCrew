# File Search Module

## Overview

This module owns three endpoints. `GET /api/file-search` finds files and
directories by NAME and backs the `@`-mention picker; `POST /api/file-grep` finds
them by CONTENT and backs the chat side panel's Files tab; `GET /api/path-complete`
lists ONE directory level and backs the composer's shell-style `./` completion.
They share the `handlers/files.py` facade (the routes' import path and patch
surface), the `_run_path_probe` chokepoint (`dashboard/file_api/path_probe.py`),
the sensitive-path fence and the off-loop probe discipline, and nothing else:
separate roots, separate budgets, separate result shapes. Each endpoint's code
lives in its own `dashboard/file_api/` owner: `search.py`, `path_complete.py`, and
`grep.py` for the grep route and the engines behind it.

File search backs the `@`-mention picker in the dashboard chat composer. A user types `@` followed by a query that meets the endpoint minimum, picks a result, and the composer inserts a token that serializes into the prompt as an attachment marker; `test_short_query_returns_empty` pins the minimum-query refusal.

Results cover both **files** and **directories**. A file is an attachment whose content reaches the agent. A directory is a **path reference only**: the agent receives the path and explores it with its own glob/grep/read tools. No directory listing or recursive content is inlined.

**Same-named rows disambiguate by their shortest distinguishing parent.** Search
matches basenames, so one result set can hold several rows with the same name,
and each row's path sub-line cuts at the END — right for a unique name, where
the cut eats the shared prefix. For a same-named group the cut lands inside
their common parent chain and the rows read identical down to size and age.
`disambiguatedPaths` in `website/src/components/FilePickerMenu.tsx` gives every
row of such a group the shortest trailing path that tells it apart, computed by
`buildFileLabels` (`website/src/utils/fileTokens.ts`, the rule the attachment
chips use, with the same Windows-separator handling as the preview strip),
head-anchored with an ellipsis
(`…/core/src/README.md`), so the distinguishing segment is the first thing
after the cut and survives the menu's narrowest width; rows whose name is
unique in the set keep the full path. Each row's tail is unique among the
group's displayed tails by construction, and the full path stays on the row's
tooltip. With `pathTail` (`ChatEmbed` and a split pane's composer) rows show their folder cut from the
start instead, and this rule does not apply.
`website/src/test/FilePickerMenu.sameName.test.tsx` pins the rule.

**An upload is shown by the name it was attached as.** The upload endpoint
(`dashboard/file_api/uploads.py`) stores a dashboard upload as
`uploads/<32 hex>_<name>`; the prefix only keeps names unique on disk.
`uploadDisplayName` (`website/src/utils/pathBasename.ts`) reads `<name>` back
for a file directly in an `uploads` folder and is null for every other path.
`buildFileLabels` labels such an upload by that name and never widens it, since
its parent segments are the host's upload folder; a name another label already
holds gets a counter (`notes.txt (2)`). The composer tiles and the sent
message's chips and cards give an upload that label as their tooltip and
accessible name (`shownPath`), where any other file keeps its full path.
`displayBasename` (the same file) is `pathBasename` with that one exception; the
file panel's document tab, the pinned-prompt banner, the prompt stash's file names
and the spoken text of a sent message use it, and the file panel's tab title,
file header and image view apply the same check before `pathBasename`. It is
display only: a click opens the stored path, `meta.files` and the
`[attached_file N]` markers carry it, a file tab's tooltip keeps the full path,
and tool and approval titles are shown as the tool reported them.
`website/src/test/uploadDisplayName.test.tsx` pins the rule.

**A spec pick lists the spec folders, not a fuzzy search.** An `@` query of
`.kiro/specs/` or `.kiro/specs/<partial>` (`matchSpecQuery` in
`website/src/components/composerTokens.ts`) asks for a spec, which is a folder
under the project's `.kiro/specs/`. A fuzzy search would rank every spec's
`tasks.md` above the spec folders and cut most of them off, so `FilePickerMenu`
instead reads one listing of `./.kiro/specs/` from `/api/path-complete`, with the
typed partial as the prefix. The listing puts folders first, so the specs lead
and a loose file under `.kiro/specs/` stays reachable below them. Each row's second
line names the project folder, as Kiro's own spec menu does, instead of a path
every row would share. A picked row
inserts the same `@.kiro/specs/<name>/` folder mention as any `@` folder, so it
reaches the agent as a folder reference (see "Folder references" below). A query
that goes inside a spec, or a host with no listing read or no project, stays an
ordinary fuzzy search. `website/src/test/FilePickerMenu.specs.test.tsx` pins it.

## API

### `GET /api/file-search`

| Param | Required | Description |
|---|---|---|
| `q` | yes | Query string. Queries shorter than the accepted minimum return an empty result set; `test_short_query_returns_empty` pins the boundary. |
| `project` | no | An existing, non-sensitive directory after `expanduser` and `realpath` canonicalization. It takes precedence over `workspace`; `api_file_search` enforces the root check and `test_project_scoping` pins its scope. |
| `workspace` | no | Workspace name resolved through `workspace_dir_for` only when `project` is absent. A workspace whose directory does not exist is 404 `{"results": [], "error": "Workspace directory not found", "code": "workspace_not_found"}` rather than a fall-through to the fallback roots, which would return another directory's files. |
| `kinds` | no | `all` (default), `files`, or `dirs`. Unrecognized values fall back to `all`. |
| `limit` | no | Result page size. `api_file_search` normalizes it to a positive server ceiling; invalid input uses the default. The ceiling is load-bearing because candidate collection scales with the requested page size; `test_limit_clamped_at_server_ceiling`, `test_limit_non_integer_falls_back_to_default`, and `test_limit_negative_or_zero_clamped_to_floor` pin the contract. |

The route is owner-only: `require_owner_dashboard_request` runs first and refuses
anyone else (403 `owner_only`, or 401 for a stale pre-owner session), because
`project` names any directory on the host. A
sensitive `project` is 403 `{"error": "Access denied", "code": "access_denied"}`; a
`project` that is not a directory is 404
`{"results": [], "error": "Project directory not found", "code": "project_not_found"}`.
The short-query exit and the missing-project and missing-workspace exits each write an `allowed` SEL
record (`_audit_file_search_exit`), so a granted request never ends at the gate
unrecorded; `test_file_search.py` and `test_owner_gate_file_readers.py` pin both.

Response:

```json
{
  "results": [
    {"path": "/repo/src/pages", "name": "pages", "kind": "dir",  "size": 0,    "mtime": 1750000000},
    {"path": "/repo/src/app.ts", "name": "app.ts", "kind": "file", "size": 2048, "mtime": 1750000000}
  ],
  "root": "/repo"
}
```

- `kind` is `"file"` or `"dir"`. Directory entries always report `size: 0`.
- The endpoint returns at most the normalized `limit`; `test_max_results_capped` and `test_limit_param_honoured` pin the default and expansion behavior. The folder panel expands through its fixed tiers while callers that omit `limit` retain the default page.
- `root` echoes the sole scoped safe root. Unscoped fallback searches return an empty `root`, as `api_file_search` constructs the response.
- The query and every name are lowered and then composed (NFC) before they are compared, so a name that a Mac stored
  decomposed (`u` plus U+0308) is found by the `ü` a keyboard types. The page compares its own tree's rows in
  the same form (`mergeTreeMatches`), so a path that both sides name is listed once.
  The minimum query length counts composed characters.
- Ranking is by fuzzy score, then **files before directories** on an equal score, then shorter name, then recency. The file bias keeps directory entries from crowding out the file a user is most likely searching for; `FileIndex.search` and `api_file_search` apply the same ordering, pinned by `test_index_files_outrank_dirs_on_equal_score`. A query holding a path separator, `/` or `\` (a folder and a name, with or without the extension, or a folder with a trailing separator), names a path, so an entry whose root-relative path holds it verbatim ranks above every entry that holds its characters only scattered in order. Root-relative paths use the platform's separator, so a query matches a path only when typed with that one. A query without one gives a path match its plain tier, below the exact, prefix and substring name matches, so a folder fragment such as `cfg` does not lift the files of a `cfg` folder above an abbreviation hit like `config.py`. `test_file_search_path_query_rank.py` pins both, on the index and walk paths.

### `GET /api/path-complete`

One directory level of a project, for the composer's `./` / `../` completion (`.\` / `..\` too)
(`FilePickerMenu` in `pathMode`). Same row shape as `/api/file-search`, so the
picker renders both unchanged.

| Param | Required | Description |
|---|---|---|
| `path` | yes | A project directory, matched against the gateway's own known-project allow-list (`_match_known_project_for`, the same one `api_project_git` and `api_project_tree` use). The matched SERVER-HELD value is what gets resolved. An unrecognised directory is 403 `unknown_project_dir`; an absent `path` is 400 `path_required`. |
| `dir` | no | The relative directory prefix the user has typed (`./`, `../src/`), joined onto that root. Never expanded, so an absolute or `~`-prefixed value fails containment rather than being honoured. |
| `q` | no | Partial entry name. Prefix match, case-insensitive, no minimum length — `./` alone is already an unambiguous request for a listing. Dot-prefixed entries are offered only when `q` itself starts with a dot, as a shell does. |

Response: `{"results", "root"}`, plus `outside: true` on the one answer whose cause
the caller cannot infer (see the two empty states below). Rows are
`{"path", "name", "kind", "size", "mtime"}`, directories first
then alphabetical, capped at `_PATH_COMPLETE_MAX_ENTRIES`; the scan is bounded
independently by `_PATH_COMPLETE_MAX_SCAN` entries examined, which is what keeps
a `node_modules`-sized directory cheap. Rows are NOT redacted, like the search
endpoint's and unlike the tree listing's: the name the picker inserts has to be
the real one for the path to resolve.

**Containment is the whole point of the separate endpoint.** `?project=` on
`/api/file-search` is any path on the host by design, which is exactly what a
`../` token must not become. Here the token is resolved LEXICALLY against the
allow-listed root — never by resolving a path, for the reason the next paragraph
gives — so a `..` run is judged on where it ENDS: it lists whenever it comes back
inside the project (`../<project-name>/`), and names nothing when it ends anywhere
else. That refusal is answered with the empty result set rather than an error,
because the user is still mid-token, and it is recorded in the SEL audit.
`test/test_path_complete.py` pins the parent-run refusal, the re-entering parent
run, the absolute and UNC-shaped `dir` refusals, and a link never being offered,
separately.

**Two empty states, because zero rows has two causes.** A token that resolved out
of the project lists nothing BY RULE, however full that directory is, so the
composer must not answer it with "No matching files" — that asserts something false
about a directory the user just named. The verdict travels in the payload as
`outside: true`, beside the rows it describes, because this endpoint reaches it to
serve the request at all; the picker reads it rather than re-deriving a second
spelling of the same rule that could disagree with the answer on screen.

**`~/` is deliberately absent.** Bare `$HOME` is not a search root anywhere in
this module (see the fallback-roots note under scope below), so the composer's
matcher does not recognise a `~/` token at all; `matchPathToken` in
`components/composerTokens.ts` pins that.

A NUL in either `dir` or `q` is screened at the boundary and answered as an empty
listing: no path can contain one, and the resolver raises `ValueError` rather than
`OSError` for it, which would otherwise be a 500 on caller input.

**Nothing caller-supplied is ever RESOLVED, and that is the security design.**
`os.path.realpath` on Windows opens the final path, so resolving a path whose link
target is `\\host\share` is itself an outbound SMB authentication that
authenticates as the gateway process — and a screen placed before the resolve only
narrows the window in which a same-UID writer (an agent working in that very
project) can swap a link into it. Three earlier rounds of this endpoint screened
one more thing before the resolve and each left a smaller window; the class ends by
removing the resolve.

So containment is decided LEXICALLY by `_completion_segments`, which walks the
typed prefix from the project root's own segments — an absolute, drive-absolute or
UNC-shaped `dir` (`hooks.is_unc_shape`), or a `..` run that ends up elsewhere,
names nothing under the root (the walk is compared with the root's segments through
`os.path.normcase`, so on Windows a run back into the root in another letter case
still lands in it, unless the folder holding a segment typed in another case is marked case-sensitive or its flag can't be read, through `platform_compat.folder_folds_case`) — and the directory is then reached by
`_open_completion_dir`, which opens ONE COMPONENT AT A TIME and refuses to follow a
link at any of them (`O_DIRECTORY | O_NOFOLLOW` relative to the parent descriptor
on POSIX, which is atomic; `platform_compat.pin_directory` per component on
Windows, where the refusal at each name carries the property instead). The target
is therefore under the root by construction rather than by a check, and a link
planted in any window is refused rather than followed. `test_path_complete.py` pins
the invariant directly: the resolver is replaced with a tripwire that fails if it
is ever handed a path below the project dir.

Two smaller rules carry the same idea, and both exist because a check and the OS
can disagree about one string: a Windows component is refused when trailing dots or
spaces would be stripped from it (`".. "` is not `".."` to the resolver but is to
Win32, and those names are unopenable on Windows anyway; the rule sees ordinary
names only, since `.` and `..` are handled before it), and the sensitive-path
fence uses `is_sensitive_resolved_path` rather than `is_sensitive_path` — the
latter canonicalises what it is handed, so the fence itself would have been the
outbound SMB call, running before the no-follow open that removes the window. Its
contract wants a canonical input and gets one: the root is `realpath`'d, the walk
proves every component is not a link, and a link entry is never offered. Entry
metadata is read with `follow_symlinks=False` for the same reason.

**The directory is identified by its DESCRIPTOR, not by the name it was opened
by.** A path string is not a single name: on Windows an 8.3 alias (`SSH~1`) is a
second name the filesystem keeps for the same directory, so no lexical fence can
see that `./SSH~1/` IS `.ssh`, and another string rule would only rename the
problem. After the walk, `pinned_fs.fd_real_path` gives the kernel's own answer for
the descriptor already held — the documented containment witness for exactly this
shape — and that name is what the containment and sensitive-path checks judge, and
what every entry path is built from. It fails CLOSED: a host that cannot answer
leaves nothing to validate, so the request is refused rather than served on the
caller's spelling.

**A link is never offered, because it can never be entered.** The walk refuses to
follow one, so completing into a link would fail on the next keystroke — offering
it would be offering a dead end. That single rule replaces every question about
where a link points (out of the project, at a `\\host\share`, or through a chain
into either) and answers all of them without resolving anything. With no link in
the walked path or at the entry's own name, the entry's path IS its canonical path,
so the sensitive-path fence is exact without a resolution too.

A refusal and "nothing is there" are ONE answer to the caller and TWO audit facts,
so the listing distinguishes them internally (`refused` vs `missing`) and each
writes its own SEL line — a link or non-directory at a component is a `denied`
record, an absent one an `allowed` record with zero results. Without the split, the
interesting case was the one that logged nothing.

Off-loop like its siblings: the listing runs through `_run_path_probe` on the
TRANSFER pool, because `dir` makes the resolved directory caller-influenced even
though the root is server-held.

### `POST /api/file-grep`

Content search under one directory, for the chat side panel's Files tab
(`FileBrowserRail`, Content mode). Answers "which files under this root CONTAIN
this text", one row per file.

| Param | Required | Description |
|---|---|---|
| `root` | yes | Directory to search, validated by `_grep_resolve_root` off the event loop. A sensitive path is 403 `sensitive_path`; a file rather than a directory is `not_a_directory`. |
| `q` | yes | Literal query. Outside `_GREP_MIN_QUERY_CHARS`..`_GREP_MAX_QUERY_CHARS`, or containing a line break, the endpoint answers the EMPTY payload rather than an error — for a line break that is also the true answer, since both engines are line-oriented. |

Response: `{"results", "truncated", "engine", "skipped_docs", "root"}`. Each result
is `{"file", "line", "preview", "label"}`; `line` is 0 for a document hit, which
has no line to reveal, and `label` names a place inside the document (`page 2`,
`slide 7`, `Costs · row 12`) or is empty where the format has none, as `.docx`
does not.

**Two engines, one contract.** A text pass runs `rg --json` where the host has a
ripgrep this endpoint may run, and an equivalent python walk where it does not.
ripgrep is pinned to the fallback's semantics rather than its own defaults, and
each flag closes a divergence: `--fixed-strings` (both python passes match
`re.escape(query)`), `--ignore-case` rather than `--smart-case` (both fold case
unconditionally), `--no-ignore` (`os.walk` cannot honour ignore files),
`--max-filesize` and `--max-count 1` to match the fallback's own ceilings, and
`--no-config`, because `RIPGREP_CONFIG_PATH` can carry `--pre=<binary>` and the
child inherits this process's environment. Both text engines handle a byte-order
mark as ripgrep does with no `--encoding`: a UTF-8 or UTF-16 mark is dropped and the
rest transcoded, so UTF-16 text is searched and a first-line preview carries no mark.
The rest is the python walk's own (`_text_as_ripgrep_reads`): it decodes every other
file as UTF-8 with replacement characters, and it skips a file as binary for a NUL
anywhere in it (after the transcode for a marked file). ripgrep differs on both: a
hit on a line that is not valid UTF-8 comes back as `lines.bytes`, which
`_grep_rg_hit_of` does not read, so its preview is empty, and ripgrep can report a
match that sits before a later NUL. Both text engines number lines as
ripgrep does, by `\n` alone, and a preview drops its trailing `\r`. Document containers
are excluded with `--iglob`, not `--glob`: the document pass claims a file by
`splitext(name)[1].lower()`, so a case-sensitive exclusion leaves `REPORT.DOCX` in
ripgrep's pass and the file is reported twice. Directory skips stay
case-sensitive, matching the walk's own exact-name screen — extensions are folded
on both sides, directory names on neither. Every glob is negated, which is
load-bearing: one non-negated glob flips ripgrep's whole set into allowlist mode.

**The pattern channel is stdin.** A child's arguments are readable by other
accounts through `/proc/<pid>/cmdline` and `ps`, and the query is secret-class
text — it is redacted before every SEL write, because "which file holds this key"
is an ordinary reason to type a credential into a search box. `--file -` hands the
pattern over stdin instead, so the argv carries the flags and the root only. That
is also why a query containing a line break is refused: `--file` is
line-delimited, so two lines would become two patterns OR-ed together while the
python pass matches one literal.

**The binary is vetted by the shared chokepoint.**
`github_runner.validate_provider_executable`, the same one `gh`, `glab`, `az` and
`aws` resolve through, so the trust policy stays single-sourced. `rg` takes the
default relaxed policy — it is handed no provider credentials — and any refusal
takes the python engine rather than failing the search.

**A host with no sandbox searches in python.** The child is spawned through
`wrap_argv`, which refuses it where no OS sandbox backend works (a container under
Docker's default seccomp profile, say) and `agent.sandbox_allow_unsandboxed_exec` is not
set. The search then takes the python engine: the same rows, more slowly, so a large tree
can come back `truncated`. `engine` names the engine that answered, and `kirocrew doctor`
reports the missing backend. Every search meets the same refusal, so the gateway log gets
it, with its remedy, once per kind for the life of the process; any other spawn failure is
logged each time, with its traceback.

**Sensitive exclusions are anchored under the root.** `is_sensitive_path` is
HOME-anchored, so `~/.npmrc` is a credential store and a project's own `.npmrc` is
an ordinary file the python walk searches. Each entry is therefore resolved to its
absolute home path and emitted only when it truly lies inside the tree being
searched, as `!/<relative>` — with the leading slash, because ripgrep follows
gitignore semantics under which a slash-less pattern matches a basename at any
depth. A root outside HOME emits no exclusions and loses nothing.

**One budget, and partial answers say so.** Both passes share a single wall-clock
deadline. `truncated` reports that the answer is short and `skipped_docs` is a
FLOOR of documents the budget did not reach, so "no matches" and "the search
stopped" stay different facts. ripgrep's records are read on a thread through a
bounded queue, because ripgrep prints nothing for a non-matching file and an
inline read could not observe the deadline until it chose to speak; a record over
`_GREP_RG_READ_LAST_BYTES` (64 KB) is read after everything else, the documents too,
since a row is redacted whole before it is cut and a few long ones can use up the
deadline; one over `_GREP_RG_MAX_RECORD_BYTES` (256 KB), or past 32 times that
waiting together, is skipped and marks the answer short rather than being truncated
into invalid JSON; and a dead reader with an empty queue ends the search, since the
end-of-stream sentinel is a non-blocking put that a full queue drops.

**Document extraction is deadline-bounded and re-parsed per request.** A
document pass extracts `.docx`/`.pdf`/`.pptx`/`.xlsx`. The character cap bounds TEXT, not
work: a workbook of empty rows produces none, so the worksheet row loop samples
the deadline every `_GREP_ROW_DEADLINE_STRIDE` rows, and as often in the cells of one row. The workbook row walk is
`kiro_crew.workbook_rows.read_workbook_rows`, shared with the Knowledge Library's
`.xlsx` reader: it skips chartsheets and resets each sheet's dimensions, so a
stale dimension record cannot hide rows from the search. Each sheet title is redacted whole before the walk keeps its first 31 characters for the row labels, since a token cut short matches no credential pattern. A parse that did not see all
of a document's text — deadline, mid-read failure, or the character cap — marks
the answer `truncated`. There is no extraction cache: the shared 2 s budget
already bounds what one keystroke can cost, and a cache keyed by content had to
carry the partial-parse flag with it to stay honest.

**`.docx`, `.pptx` and `.xlsx` are parsed out of process**
(`kiro_crew.office_extract`, under the same `extractor` profile as a PDF): opening
a workbook or parsing an XML part is one library call that no check inside it can
end, so the child is ended at the request deadline. One child serves the whole
document pass. A document whose child was stopped counts in `skipped_docs` and
marks the answer `truncated`. Titles and rows come back unredacted, and the
gateway redacts them.

**`.pdf` is extracted out of process.** Extracting PDF text has no memory ceiling
this process can enforce: `pdfplumber` exposes no length limit, and the allocation
is the parsed character list itself, so any check runs after the memory is already
committed — a 25 MB input can decompress to orders of magnitude more text. The
pass therefore hands the bytes to `kiro_crew.pdf_extract.extract_pdf_segments`,
which spawns `python -m kiro_crew.pdf_extract_child` under the `extractor` rlimit
profile (`RLIMIT_AS` 1 GiB, `RLIMIT_CPU` 60 s; a Job object with the same memory
number on Windows, failing closed when it cannot attach; the child's own peak-RSS
watchdog at the same number on macOS, where `RLIMIT_AS` is not enforced; see
`docs/architecture/resource-protection.md`) with the request deadline as its
timeout. The child caps characters and pages itself and labels a hit `page N`.
A page reads only what it shows: a glyph wholly outside its CropBox, clipped to
its MediaBox, is left out, so each page of a scanned spread split into two pages
over one content stream reads its own half; a rotated page, one whose MediaBox
does not start at the origin, and one whose CropBox misses its MediaBox are read
whole. A glyph painted again in the same font, advance and text matrix, within 0.25 pt of a
copy already read (fake bold, an OCR text layer written twice), is read once; one that
advances less than 0.5 pt along its text matrix's shorter axis is never taken for a copy. A
child stopped by a ceiling — memory, CPU, deadline — is a document SKIPPED
(counted in `skipped_docs`) and the answer is `truncated`; a document the parser
refused yields no hit and no flag, like a workbook that is not a zip. The same
extractor serves `knowledge/readers.py:_read_pdf`, so the two call sites cannot
drift in what they bound. `test_a_flate_bomb_pdf_is_skipped_and_the_search_still_answers`
pins the bound with a crafted single-page Flate stream that inflates past the
ceiling, a `.docx` beside it so the assertion cannot pass by finding nothing.

**A preview is the matching line, redacted whole and then cut around the match.**
`_GREP_PREVIEW_CHARS` characters of it are kept. When the first occurrence of the
query in the redacted line ends past that cap (a minified script, a log line, a long
paragraph), the kept window starts a fifth of the cap before it, behind a leading
`…`, so the rail can still mark the match; otherwise the head of the line is kept.
The occurrence is found with `str.lower` and `str.find`, not a pattern, and a line
whose fold changes its length (`İ`) or whose match the redactor removed keeps the
head cut.

**Every string a row carries is redacted**, asserted as a rule over the row rather
than field by field: preview, label and path. The path uses the same
`redact_path_segments` the tree and git listings use, so a clean path stays
byte-for-byte openable.

Off-loop like its sibling: root validation and the search both run through
`_run_path_probe`, and the search takes a TRANSFER pool slot rather than a probe
slot because it holds its worker for the length of the search.

### Result sourcing

Two paths produce results:

1. **In-memory index fast path.** Used when the request resolves to one safe scoped root and that root's `FileIndex` is ready and untruncated. `api_file_search` selects it and `FileIndex.search` applies the `kinds` filter and ranking.
2. **Per-request walk fallback.** Used otherwise. `api_file_search` gives files and directories independent scanned-entry and candidate budgets, scans files first at each level, and applies an independent directories-entered ceiling (`_WALK_MAX_DIRS_VISITED`) and a wall-clock budget (`_WALK_TIME_BUDGET_SECS`, sampled every `_WALK_DEADLINE_STRIDE` entries), so a slow store returns the partial set gathered before the deadline. The independent budgets prevent one kind from starving the other, while the traversal ceiling guarantees a narrow, deep tree terminates even after a kind's collector is done; `test_files_and_dirs_have_independent_scan_budgets`, `test_many_matching_dirs_do_not_starve_files`, and `test_walk_stops_at_overall_scan_ceiling` pin those invariants.

### Scope and containment

`api_file_search` treats a caller-supplied `project` as the search root after canonicalization; it is not constrained to a configured workspace root. A `workspace` resolves only to its configured workspace directory. When neither establishes a root, the endpoint searches an existing `KIROCREW_PROJECT_DIR` and the Kiro Crew workspace, but never treats bare home as an implicit fallback; `test_fallback_does_not_use_home` and `test_explicit_home_project_still_searched` pin that distinction.

The walk starts at each selected root and the endpoint accepts no descendant path parameter to resolve against it. This is not a general root-containment guard: `api_file_search` resolves each candidate only for the sensitive-path check, so a non-sensitive symlink target outside the selected root can remain a result. A sensitive symlink target is rejected on its canonical path; `test_index_file_symlink_resolved_before_sensitive_check` and `test_walk_fallback_file_symlink_resolved_before_sensitive_check` pin that refusal.

Both result paths exclude dot-prefixed **files**, directories named by shared `file_index._SKIP_DIRS`, and candidates whose resolved path is sensitive. Dot-prefixed directories that are not in `_SKIP_DIRS` remain candidates but are not descended into, preserving useful configuration-folder matches without recursively exposing their contents; `test_index_offers_dot_dirs_but_not_skip_dirs`, `test_index_does_not_descend_into_dot_dirs`, and `test_walk_fallback_offers_dot_dirs_but_not_skip_dirs` pin the behavior. The one exception is `file_index._OPEN_DOT_DIRS`: below the root, a `.kiro` directory is entered, but only its `specs` and `steering` children are offered and walked, and the files directly in `.kiro` are not offered, so a user can `@` a spec's `tasks.md` or a steering file while `.kiro/settings`, `.github`, `.vscode`, `.ssh` and `.aws` stay closed. Both paths take that decision from one helper, `file_index._dot_dir_walk_plan`, which matches whole path segments (the walked directory's name and the child's name). A symlinked `.kiro/specs` is offered but never followed, because neither `os.walk` follows links. `TestOpenedDotDirs` in `test_file_search_dirs.py` pins this on both paths. On macOS, a walk rooted at home prunes the TCC-gated directories, so it never stats one and pops a consent prompt. The unscoped walk fallback and `FileIndex._walk` both apply that prune. The scoped walk fallback (an explicit `?project=`/`?workspace=`) does not, since that access is deliberate and macOS's own one-time prompt is the expected contract. The registry never indexes a home root: the build checks the root on the pool thread, marks a home root walk-only without walking it, and every search of it takes the scoped walk. So an explicit `?project=$HOME` keeps returning the gated folders, and no background rebuild touches them. `test_home_root_skips_tcc_dirs`, `test_home_root_offers_dot_dir_but_not_tcc_dir`, `test_scoped_tcc_dir_is_still_indexed`, `test_nested_dir_sharing_a_tcc_name_is_not_pruned`, and `test_explicit_home_search_keeps_gated_folders_after_index_warms` pin this.

## Security

Both file and directory candidates are resolved with `os.path.realpath` **before** the `is_sensitive_canonical_path` check, so a symlink pointing into a sensitive tree is rejected on its real path rather than its link path. `FileIndex._walk` and the fallback collector inside `api_file_search` must remain symmetric: a divergence would let a sensitive target be reachable as a file but not as a directory, or the reverse. Realpath here guards sensitive targets, not root containment; the scope rule above documents the deliberate boundary.

## FileIndex

`FileIndex` keeps an in-memory list of entries per canonical project root and shares instances across slots through `FileIndexRegistry`. The registry is demand-driven: the first scoped search for a root (`FileIndexRegistry.ensure`) starts a background build and returns `None`, so that search — and any search while the build runs — takes the per-request walk; once the index is ready, later searches use it. There is no background timer. A search that finds the index older than `_REFRESH_TTL_SECS` triggers one background rebuild (`FileIndex.maybe_refresh`) while the current entries keep serving, so a root nobody searches is never re-walked. The trade-off is bounded staleness: a file created since the last build surfaces only after the next refresh completes, which is acceptable for a typeahead and is covered by the walk fallback before the first build finishes. The build runs on the dedicated path-transfer pool (`executors.run_in_cron_pool` on `path_transfer_executor()`), not the loop's default executor, with an execution ceiling (`_WALK_EXEC_CEILING_SECS`). The walk thread checks its own shorter deadline (`_WALK_DEADLINE_SECS`) before each directory it scans and each entry and, past it, stops and returns what it has marked truncated, so a slow mount (a Windows `\\wsl.localhost` share spends about 45 ms in each `realpath`) frees its pool worker instead of walking on for minutes; every kept entry has still passed the sensitive-path check, and a root stopped this way is also marked walk-only, as a timed-out build is. The ceiling bounds the await, not the walk thread, so a build whose single filesystem call stalls past it, or that fails, marks the root **walk-only** (`FileIndex.usable` is then false) — the endpoint serves it from the walk and `maybe_refresh` never retries, so a slow or dead mount costs at most one abandoned walk per root rather than one per search. A truncated index (over the entry cap or past the walk deadline) is likewise never refreshed and not used. The registry holds at most `_MAX_CACHED_ROOTS` indexes and evicts the least-recently-searched root (cancelling its in-flight build) past that bound, so browsing many folders cannot accumulate unbounded indexes. The walk-only verdict outlives eviction: the registry keeps it for up to `_MAX_WALK_ONLY_ROOTS` evicted roots and re-applies it when the root is searched again, so evicting and revisiting a slow root never restarts its walk. Because cancelling a build stops only its await, a walk thread can outlive its `FileIndex`; `_RUNNING_WALKS` lists every root whose walk thread is still running, and `maybe_refresh` starts no walk for such a root, so a root evicted mid-build is not walked twice at once. `test_ensure_builds_in_background_first_call_returns_none`, `test_ensure_same_root_shares_index`, `test_ensure_triggers_ttl_refresh_once_ready`, `test_truncated_index_is_not_refreshed`, `test_slow_walk_stops_at_deadline_with_truncated_index`, `test_empty_directories_stop_at_deadline`, `test_deadline_truncated_index_is_not_refreshed`, `test_deadline_stopped_root_is_not_rewalked_after_eviction`, `test_ensure_failed_build_marks_walk_only_and_does_not_retry`, `test_ensure_evicts_least_recently_searched_past_cap`, `test_walk_timeout_backoff_survives_eviction_and_revisit`, `test_revisit_while_evicted_walk_still_runs_starts_no_second_walk`, and `test_stop_cancels_inflight_rebuild` pin this lifecycle and ownership.

Each entry is a 6-tuple: `(path, name, relpath, size, mtime, kind)` where `kind` is `"file"` or `"dir"` and directory entries carry `size: 0`.

Directories are collected during the walk rather than derived from file paths,
so an **empty** directory is still indexed and searchable. Both files and
directories count toward the entry cap; once the cap is hit the index is marked
truncated and the fast path is disabled for that root, falling back to the
per-request walk.

`FileIndex.search(query, scorer, max_results, kinds)` applies the same
`kinds` filter and file-before-directory tie-break as the endpoint.

## Scope of this module

This document covers discovery -- how the three endpoints and the index find
files and directories by name and by content, and how the picker stages them in
the composer -- and the folder reference lifecycle below.

## Folder references (composer -> wire -> render)

A folder reference is carried end to end by its composer token. The token is
the single source of truth; there is no side state.

**Composer.** An `@rel/` token (trailing slash, boundary-checked, no `@` or
whitespace in the body; URLs and slash-only bodies excluded) IS a staged
folder. The picker inserts one; a hand-typed token stages identically. Chips
in the preview strip derive from the tokens in the input
(`parseDirTokens`), so inserting a token stages the chip, deleting the token
by any means unstages it, and the per-slot text draft persists staged folders
across slot switches and reloads for free. The chip's remove control strips
exactly its token (boundary-checked, so a longer sibling token survives).
Picker-picked FILES record their inserted `@rel` token too, and the file
chip's remove strips it — the same remove contract for both chip kinds.
The file's recorded token outlives that remove until the next send, so an
undo that brings the token back re-stages the file and a redo unstages it
again. The remove asks the same revival question the reconciliation asks:
when a leftover in the stripped text would re-stage the removed file, the
record is dropped; a leftover the reconciliation ignores, such as an old
project's spelling, keeps it.
The recorded tokens are persisted per slot beside the staged files
(`chatFileTokenDrafts`, sessionStorage), so a chip restored after a reload
keeps them and behaves like one picked in the current page.
Uploaded/dropped files have no token and keep a state-only remove.
A split pane's composer gets the same pick and chip remove from the
`Composer` root's Mention atom (`chat-core/composer/mention.ts`): the pane
hands the root its staged-file list, the atom keeps each pick's token per slot
in memory, and the pane's send resolves `@rel/` tokens against the pane's
project. The pane keeps no alias drafts across a reload and runs no hand-edit
reconciliation; those stay with the main chat's composer.

A file chip is kept in step with its mention text in both directions
(`website/src/pages/chat/page/composerFileMentions.ts`). The file tree's "Add to
chat" (context menu or drop) inserts the `@rel` mention at the caret, never
inside another token. Deleting a mention by hand unstages its file chip, and
restoring that exact text re-stages it. Only the EXACT aliases a pick recorded
count as the file's mention: a shortened or re-derived spelling, or a path
suffix shared with another file, is ordinary text, so it unstages the chip.
Folder tokens, file mentions and the chip removes all use the one
mention-boundary grammar in `website/src/utils/fileTokens.ts`.

**Wire.** On send, each `@rel/` token is rewritten in the
LLM-facing text to `[attached_dir N] /abs/path` — absolute via the slot's
project root (`dirFullPath`; a rel that is already absolute passes through,
and with no project the rel path is used as-is). N is the 1-based appearance
order and indexes `meta.dirs[N-1]`, the ordered absolute paths persisted on
the message. The display text keeps the `@rel/` tokens — the same
fresh-vs-wire split files use with `[attached_file N]` + `meta.files`. The
server persists `meta` opaquely (`_redact_meta` filters values, not keys), so
no backend change is involved. Steer deliberately does NOT serialize: its
transport is text-only (no meta), so a marker would have no `meta.dirs` index
to replay against and a spaced path would truncate under the `\S+` fallback —
the raw `@rel/` token stays correct there.

**Inline file markers.** A picked file mention woven into a sentence is
rewritten in place to `[attached_file N] /abs/path`. When a marker's neighbour
is not whitespace (an opening wrapper before it, or `)` or `,` right after the
path), or is itself a U+200A the user typed, the serializer inserts a hair
space (U+200A, `MARKER_TRAILER_SEP` in `utils/fileTokens.ts`) on that side.
A lone U+200A beside a marker is therefore always generated: when the user
typed one there, theirs is the second, and the single drop never reaches it.
This keeps the path
whitespace-terminated for readers that take it as the `\S+` run after the
marker, and keeps the marker whitespace-preceded for readers that anchor on
whitespace before `[attached_file`. Every marker reader must treat U+200A as
whitespace. The renderer and the prompt preview drop exactly the separators
beside a marker and leave every other U+200A alone. The backend readers are
pinned by `test/test_attachment_marker_grammar_pin.py`, and a new reader must
honour the same grammar.

**Render.** `resolveDirSegment` (in `utils/fileTokens.ts`, which owns the
attachment-marker wire format for files and folders alike) rewrites markers
back to `@label/` display
tokens — lossless for paths with spaces via the meta index — and maps fresh
`@rel/` tokens to their meta path. Labels are basename-first (separators
normalized, so Windows paths label by segment) and widen by parent segments
on collision (shared `buildFileLabels` rule, applied to the
staged preview strip as well). The bubble renders each token as an inline
chip: folder icon, label, full path in the tooltip. Clicking the chip opens
the directory in the side panel's file tree via the same folder-open handler
assistant-message directory chips use; shift-click reveals it in the OS file
manager. Folders
never render as block cards: a folder is a path reference, not an upload,
and its token is by construction present in the text. A message containing a
folder reference renders its text as inline spans, so block markdown in it
shows literally — the same trade-off inline file mentions make.

## Key Files

| File | Role |
|---|---|
| `src/kiro_crew/dashboard/handlers/files.py` | Facade the routes bind |
| `src/kiro_crew/dashboard/file_api/path_probe.py` | `_run_path_probe`, the bounded off-loop probe chokepoint |
| `src/kiro_crew/dashboard/file_api/search.py` | `api_file_search` endpoint, fuzzy scorer, walk fallback |
| `src/kiro_crew/dashboard/file_api/path_complete.py` | `api_path_complete` endpoint, lexical containment walk, no-follow per-component open |
| `src/kiro_crew/dashboard/file_api/grep.py` | `api_file_grep` endpoint; rg argv + stdin pattern channel, python fallback, document pass |
| `website/src/pages/chat/FileBrowserRail.tsx` | Files tab: Name/Content toggle, result rows, status row |
| `website/src/api/fileGrep.ts` | `/api/file-grep` client and result types |
| `src/kiro_crew/dashboard/file_index.py` | `FileIndex`, `FileIndexRegistry` |
| `website/src/components/FilePickerMenu.tsx` | Picker UI, `kind` propagation, trailing-slash insertion, `pathMode`, `pathTail` (rows show their root-relative folder cut from the start, so same-named results stay distinguishable in a narrow menu; `ChatEmbed` and a split pane's composer opt in), and, without `pathTail` (the main chat), same-name path disambiguation (`disambiguatedPaths`, over `buildFileLabels`) |
| `website/src/components/composerTokens.ts` | Caret-relative `@` / `$` / `./` token matchers and the shared token replace |
| `website/src/components/ChatInput.tsx` | Composer wiring: mounts the trigger pickers and the preview strip |
| `website/src/chat-core/composer/pickers.ts` | Which trigger picker the text at the caret opens (`@` / `$` / `./` / `/`), one rule for the textarea and the Lexical editor; store-free, shared by `ChatInput` and `ChatEmbed` |
| `website/src/chat-core/composer/PickerMenus.tsx` | The `@` file picker, the `./` path picker (`pathMode`) and the `$` / `/` menus, anchored to the composer |
| `website/src/chat-core/composer/pickerSource.ts` | Where the menus read from; a read the host's source does not carry is a menu not mounted |
| `website/src/components/dashboardPickerSource.ts` | The dashboard's source: its api client, under the query keys the dashboard already uses |
| `website/src/app-sdk/embedPickerSource.ts` | `ChatEmbed`'s source: the app's scoped client, with a read only for an endpoint the app declared |
| `website/src/components/chat-input/FilePreviewStrip.tsx` | The composer's attachment tray: staged files, folder references and uploads in flight in one row of 64px tiles, basename-first labels, per-tile remove |
| `website/src/utils/fileTokens.ts` | Attachment-marker owner: file AND dir token parse/serialize/resolve |
| `website/src/utils/chatFileTokenDrafts.ts` | Per-slot persistence of file-chip aliases beside the staged-file drafts |
| `website/src/chat-core/composer/outgoingTurn.ts` | Send and steer serialization: `[attached_dir N]` + `meta.dirs` on a send, `@rel/` kept on the text-only steer |
| `website/src/chat-core/composer/mention.ts` | The Mention atom: a split pane's `@` file pick and file-chip remove through the `Composer` root, and `stripPickedToken`, shared with `ChatEmbed` |
| `website/src/pages/ChatPage.tsx` | The host that composes the owners below |
| `website/src/pages/chat/page/composerSend.ts` | Sends the outgoing turn (`buildOutgoingTurn`, `sendTurn`) |
| `website/src/pages/chat/page/composerStaging.ts` | Staged-resource state; folder chips derived from `@rel/` tokens (`useStagedFolderRefs`) |
| `website/src/pages/chat/page/composerFileMentions.ts` | Caret mention insertion, file-chip ↔ alias reconciliation, chip remove and its undo |
| `website/src/pages/chat/page/composerDrafts.ts` | Per-slot draft stores, including the picked-file aliases, and their slot-switch save/restore |
| `website/src/pages/chat/page/busyTurnControls.ts` | Steer: hands the composer to the outgoing turn |
| `website/src/pages/chat/ChatPageMessageContent.tsx` | User-message folder marker resolution and inline folder chips |

## Tests

| File | Coverage |
|---|---|
| `test/test_file_search.py` | Endpoint behaviour, scoring, exclusions |
| `test/test_dashboard_files_composition_contract.py` | The `files.py` facade's surface and patch reach over the `file_api` owners, and the guards that read them |
| `test/test_path_complete.py` | Directory listing, prefix + dot-entry rules, cap, the containment refusals (`../` escape, absolute `dir`, symlink out, an entry pointing out), the re-entering `../` run, and the swap-after-validation race |
| `website/src/test/ChatInput.refactor.pickers.test.tsx` | The same `@` / `$` / `./` / `/` trigger decision from the textarea and from the Lexical change callback, and the caret each publishes |
| `website/src/test/ChatInput.pathTrigger.test.tsx` | The `./` trigger: scoping per token, Tab/Enter accept, directory re-open, the debounce and placeholder windows (an accepted row is always rebuilt on the prefix that produced it), the out-of-project empty state, Escape, no `~/`, no menu without a project |
| `website/src/test/composerTokens.test.ts` | Token matchers and detection↔insertion span agreement |
| `test/test_file_grep.py` | Engine parity, the stdin pattern channel, anchored exclusions, deadline-bounded extraction, row redaction |
| `website/src/test/FileBrowserRail.test.tsx` | Toggle default and remount, request floor, status row, document note, project-switch invalidation |
| `website/src/test/fileGrep.test.ts` | The wire call: path, URL-encoded `root`/`q`, body returned as-is, transport errors surface |
| `test/test_file_index.py` | Index build, refresh, registry sharing, LRU eviction and walk-only verdicts |
| `test/test_file_search_dirs.py` | Directory results, `kinds` filter, independent scan budgets, dirs-visited ceiling, symlink security |
| `test/test_file_search_path_query_rank.py` | A query naming a path ranks the file that holds it verbatim first on both result paths; a query without a separator keeps name matches first |
| `website/src/test/FilePickerMenu.dirs.test.tsx` | Folder rows, selection payloads, trailing slash |
| `website/src/test/FilePickerMenu.specs.test.tsx` | Spec pick: lists `.kiro/specs/` (folders first, a loose file still pickable), names the project on each row, passes the typed prefix, inserts a folder mention, falls back to fuzzy search inside a spec or without a project |
| `website/src/test/FilePickerMenu.sameName.test.tsx` | Same-named rows: shortest distinguishing parent, head-anchored cut, separator awareness, unique-named rows unchanged |
| `website/src/test/uploadDisplayName.test.tsx` | An upload named as attached: the name read back, counted labels, the composer tiles, the sent message's chips and cards, the file tab, the pinned-prompt banner, the stash list, the spoken message, and a shell approval left as it runs |
| `website/src/test/ChatInput.dirStripHeight.test.tsx` | Preview-strip height compensation for a folders-only strip |
| `website/src/test/fileTokens.dirs.test.ts` | Token parse/serialize/resolve units, label widening, lossless spaced paths |
| `website/src/chat-core/composer/outgoingTurn.test.ts` | Send and steer serialization at the turn: `[attached_dir N]` + `meta.dirs[N-1]` resolved against the project on a send, `@rel/` kept on a steer |
| `website/src/test/ChatPage.dirStaging.test.tsx` | Token-derived staging, per-slot draft survival, remove parity, send serialization + `meta.dirs` |
| `website/src/test/ChatPane.composerParity.test.tsx` | A split pane's `@` menu: a picked file's chip remove strips its token, rows cut from the start, a picked folder sent against the pane's project |
| `website/src/test/ChatPage.chipUndo.test.tsx` | File-chip remove then undo/redo: attachment restored and sent, removed again, duplicate-token, prefix-sibling, old-project-alias, after-reload and post-send cases |
| `website/src/test/chatFileTokenDrafts.test.ts` | Alias-draft roundtrip and corruption guard |
| `website/src/test/renderUserContent.dirs.test.tsx` | Bubble chips: fresh, replay, mixed file+dir, paste-adjacent |
