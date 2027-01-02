---
title: Files rail -- "Show hidden files" also lists git-ignored files and folders
summary: "Nothing built. With the Files rail's existing \"Show hidden files\" toggle on, a git project's tree also lists git-ignored files and folders (node_modules, target, build output, agent output folders), each ignored folder as an unread row listed one level at a time when opened, drawn in the tree's ignored colour. With the toggle off the response is unchanged. No new toggle or setting, no .ignore support, search unchanged. The sensitive-path fence stays; .git, .hg, .svn, .kiro and .kirocrew stay hidden; the rest of the tree's skip set no longer hides ignored rows, which needs a maintainer's OK. Answers #41451 and the tree half of #8172. Verified at cd4d8cccf5."
status: draft
author: CTTY, with Kiro Crew
created: 2027-01-02
last-audited: 2027-01-02
audited-at: cd4d8cccf5
doc-pr: null
implementation-prs: []
tracking-issues: [41451, 8172]
supersedes: []
superseded-by: []
---

# RFC: Files rail -- "Show hidden files" also lists git-ignored files and folders

- Status: draft. It answers [#41451](https://github.com/kirodotdev/KiroCrew/issues/41451),
  where a maintainer asked for a design through this directory, and the tree half of
  [#8172](https://github.com/kirodotdev/KiroCrew/issues/8172), where a maintainer wrote that
  it "needs a choice between an opt-in toggle and honouring `.ignore`, plus lazy loading for
  large trees" before the issue was closed as stale. Every claim about today's code was
  checked at `cd4d8cccf5` (main, 2027-01-02).

## 1. Summary

The Files rail has one opt-in switch, "Show hidden files" (PR
[#29563](https://github.com/kirodotdev/KiroCrew/pull/29563)). In a git project it adds back
only git-ignored dot-files such as `.env`. This RFC widens what the same switch shows in the
Files tree: git-ignored folders and non-dot files too. An ignored folder is one unread row;
opening it lists one level, like every folder of the shallow tree. Ignored rows take the
tree's ignored colour. With the switch off, the server answers exactly as today.

One decision needs a maintainer: #29563 kept the tree's skip set, and listing
`node_modules` or `target` means that set no longer hides ignored rows (5.4). Phases 1 and 2
are blocked on that answer (open question 1).

## 2. Motivation

### Current state

- `api_project_tree` in `src/kiro_crew/dashboard/file_api/project_tree.py` lists a git
  project through `_project_tree_listing`: `git ls-files --cached --others
  --exclude-standard`. Nothing `.gitignore` names appears.
- `hidden=1` adds `_project_tree_ignored_dotfiles`: a second run, `git ls-files --others
  --ignored --exclude-standard --directory`. It keeps only FILES whose own name starts with
  `.`, drops every `name/` entry, drops anything under a `_PROJECT_TREE_SKIP_DIRS` name, and
  drops a path `is_sensitive_resolved_path` fences. #29563 lists "other git-ignored content,
  or anything inside an ignored folder" and "loosening any sensitive-path rule or skip set"
  as non-goals.
- Lazy loading exists. `projectTreeUrl` in `website/src/api/client/files.ts` always sends
  `shallow=1`; the server answers one level and names the folders inside in
  `lazyDirectories` (`_project_tree_shallow_git`, and `shallow` of
  `_project_tree_walk_pinned`). The client folds them into `nestedRepoDirectories`
  (`foldLazyDirectories`) and lists a folder with `dir=` when it is opened. This landed in
  PR [#29579](https://github.com/kirodotdev/KiroCrew/pull/29579) (merged 2026-11-05), so the
  #8172 triage note "per-directory lazy loading does not exist yet" is out of date.
- `--directory` prints a folder as one `name/` entry when git would list nothing under it
  but ignored paths: no tracked file and no untracked, not-ignored file. Measured on git
  2.47.3: a folder ignored whole, an empty ignored folder, a non-ignored folder that holds
  only ignored files, and a deep folder (`node_modules/pkg/sub/`) when `node_modules` itself
  holds a force-added tracked file.

### Problems

1. Agent output often lives in git-ignored folders (a meta-repository's cloned repos,
   `private/`, build output). The chat can link such a file and the viewer opens it, but
   the tree never shows it (#8172).
2. `node_modules/`, `target/` and `.venv/` cannot be browsed from the rail at all (#41451).

## 3. Goals

- With "Show hidden files" on, a git project's tree lists git-ignored files and folders.
- An ignored folder is never read whole: it is one unread row, listed one level per open.
- With the switch off: the same response body, the same git runs.
- Every path the sensitive-path fence hides today stays hidden. Ignored files the fence does
  not match are listed by name (5.4).

## 4. Non-goals

- A second toggle, a new setting, or a server-side preference. The switch stays per
  browser (`SHOW_HIDDEN_FILES_KEY`, `mc-files-show-hidden`).
- Reading `.ignore` or any other file git does not read.
- Search (`api_file_search`), path completion (`api_path_complete`) and the `@` picker.
  #8172 also asked for ignored files to be searchable; that half stays open (5.6).
- `/api/browse-files` (the folder tab, which the same switch drives). It keeps listing
  dot-files only.
- Folders outside a git repository. There is no "ignored" there; the walk keeps dropping
  `_PROJECT_TREE_SKIP_DIRS` names (`_project_tree_walk_pinned`), so a non-git `node_modules`
  stays hidden with the switch on. A known limit.

## 5. Design

### 5.1 The rule

With `hidden=1`, a path the project tree drops today only because git ignores it is listed
and marked instead, unless 5.4 still hides it. With `hidden` absent, no branch changes. The
server marks every ignored row it returns, so each response describes itself.

### 5.2 The root and git folder listings

1. `_project_tree_ignored_dotfiles` becomes the ignored listing. It first drops every entry
   with a segment in the "never" set (5.4), then returns the rest: files, and `name/`
   entries as ignored folders. Same run, bounds and failure rule.
2. Ignored files and ignored folders (slash stripped) join `listed`. In a shallow listing,
   `_project_tree_shallow_git` folds any path with a `/` to its first segment, so a deep
   `node_modules/pkg/sub` becomes the lazy row `node_modules` like a deep file does. An
   ignored folder directly in the listed folder is added to the `lazy` set after that call,
   which today reassigns `lazy`. In a whole listing (no `shallow=1`, and the Windows root,
   which is never shallow) every ignored folder is added to `lazy` before
   `_project_tree_git_layout`, which would otherwise read `name/` as a file with no name.
3. A row is marked ignored when git printed it (a file or `name/` entry). A folder row that
   also holds tracked or untracked files is not marked.
4. The fence (5.4) runs after the shallow cut, on the rows that are returned.

### 5.3 Opening an ignored folder

On Linux and macOS a `dir=` folder that is not in a nested repository takes the git branch
(`git_safe` in `_project_tree_listing`). For an ignored folder the main run succeeds with no
output, so today's early return in the fallback block is never reached there. New code in
the git branch: with `hidden=1` and a `dir=`, when the ignored run prints the folder or an
ancestor as a `name/` entry (git does so also when asked about a path inside it), list the
folder with `_project_tree_walk_pinned(..., shallow=True, all_ignored=True)` (5.8), the
pinned, identity-checked walk nested repositories use. No extra git run: the ignored run
already ran for `hidden=1`. Each level costs one `scandir`.

When the ignored run names only paths inside the folder (it holds tracked files too), the
folder lists as today from the main run, plus the ignored entries, marked.

A folder with a segment in the "never" set never takes the new path: `dir=.kiro` lists
exactly what it lists today, tracked and not-ignored files only.

If the ignored run fails or passes the 8 MiB `_GIT_PANEL_STDOUT_CAP` of `_run_git_bounded`
(`file_api/git_panel.py`) or its 15 s timeout, a root listing adds nothing, and an opened
ignored folder is named in `unreadableDirectories` rather than answered empty. A known
limit: with a huge ignored output the switch shows no ignored rows at the root.

The row cap `_PROJECT_TREE_MAX_ENTRIES`, `_project_tree_allot` and `_PROJECT_TREE_SCAN_LIMIT`
apply unchanged; ignored files take their share of a folder's file quota like any file, and
a folder the cap cuts is named in `truncatedDirectories` as today.

### 5.4 What stays hidden (points 2 and 3)

- The fence is unchanged and covers every added row: a row is checked with
  `_project_tree_fence` of its parent folder, which asks `is_sensitive_resolved_path` for
  dot-names and entries under a dot-directory, as the walk does. Inside an ignored folder
  the walk applies the same fence. `_project_tree_subdir` still refuses a sensitive or
  linked `dir=`. A folder row is fenced on its own path; what is inside it is fenced when
  it is opened.
- A "never" set, `.git`, `.hg`, `.svn`, `.kiro` and `.kirocrew`, stays hidden at every depth,
  files and folders (a `.git` FILE is a worktree or submodule pointer), and a `dir=` inside
  it never takes the new path (5.3). `.git` holds repository-writable config and hooks and
  no project files. `.kiro` and `.kirocrew` hold Kiro Crew state, which both
  `api_browse_dirs` and `api_browse_files` skip by name. A file under them that git tracks
  or does not ignore is listed as today.
- The skip set narrows for ignored rows only. This changes #29563's rule, because point 1
  (list `node_modules` and `target` as folder rows) cannot hold otherwise. For ignored rows,
  and in the walk of an ignored folder, the other `_PROJECT_TREE_SKIP_DIRS` names
  (`node_modules`, `target`, `.venv`, `build`, `dist`, `.cache`, `.idea`, ...) no longer hide
  anything. The non-git walk and every not-ignored row keep the whole set.

What becomes visible: the names of ignored files and the contents of ignored folders in the
user's own project, after the user turns the switch on. The fence matches credential stores
by location (`security/paths.py`), not by file name, so an ignored `terraform.tfstate` or
`*.pem` is listed by name, as an ignored `.env` already is today. A symlink git prints as a
file is a row by name; opening it goes through the file-read route's own checks.

### 5.5 How an ignored row looks (point 4)

With `hidden=1` the response gains two lists, `ignoredPaths` and `ignoredDirectories`. They
are absent otherwise, so the off-switch body is byte-for-byte today's. Server: they join the
key loops of `_project_tree_body` (same `redact_path_segments` redaction and de-duplication)
and `_project_tree_rebase`, skipped when absent. Client: they join `ProjectTreePayload`
(`api/client/files.ts`), `TreePayload` and the key list of `mergeFolderListings`
(`website/src/pierre/treeFolderListings.ts`), so a folder opened later keeps its marks
across the 10 s refetch.

`@pierre/trees` 1.0.0-beta.6 (`website/package.json`) has an `ignored` git status
(`GitStatus` in `dist/publicTypes.d.ts`). Its style recolours such a row
(`--trees-git-ignored-color`) and halves its icon's opacity; it shows no letter badge. A
folder entry passed with a trailing `/` gives `ignored` to every descendant without a status
of its own (`getInheritedIgnoredGitStatus` in `dist/render/FileTreeView.js`). The server
marks only `name/` folders, under which nothing is tracked (2, Current state), so inheritance
never colours tracked content.

`PierreWorkspaceTreeImpl.tsx` passes `statusEntries` to one replace-all `model.setGitStatus`
call, and the same list builds the "Changed" view. The ignored entries, taken from the
merged payload, are appended only in the call for the "All files" view, never to the list
the "Changed" view reads. The App SDK tree (`website/src/app-sdk/FileTree.tsx`) renders the
same component and gets the same marks.

### 5.6 Search, the `@` picker and grep (point 5)

Out of scope. They answer "where is X" across the project, ignored trees such as
`node_modules` would flood them, and a per-browser view switch should not change what an
agent-facing search returns. This knowingly leaves #8172's "searchable" ask open.

### 5.7 The switch's text (point 6)

The label ("Show hidden files"), the on-state tooltip ("Hide hidden files") and the off-state
button text stay. The off-state tooltip, key `pages.chat.fileBrowserRail.show_hidden_files_hint`
in `website/src/i18n/locales/en.manual.json`, today "Show hidden files, including dot-files
that .gitignore hides", becomes "Show hidden files, and in a git project what .gitignore
hides". It stays true for the folder tab and non-git folders. `en.manual.json` and each
translated locale file are edited; generated files (`en-XA`) are regenerated.

### 5.8 The walk, nested repositories and Windows (point 7)

- `_project_tree_walk_pinned` gains two modes, used only with `hidden=1`. `all_ignored=True`
  (the walk of a folder git ignores whole): only the "never" set is skipped, the fence
  applies, and every returned row is marked. Mark mode: the `ignored` set it is given today
  to drop is marked instead, and a skip-named folder shows only if it is in that set.
- Nested repository (`_project_tree_nested_ignored`): its own ignored paths are marked. A
  nested repository inside an outer ignored folder (the #8172 meta-repository): a listing of
  it, with `hidden=1`, asks the outer repository's ignored run too, and when that prints an
  ancestor as `name/` the rows are marked. That is one added git run, only on this path and
  only with the switch on.
- Windows (`_project_tree_repo_ignored`, folder listings walk): the set is marked instead of
  dropped, so `keep_dotfiles` is not used with `hidden=1`, and a folder ignored whole is
  walked with `all_ignored=True` instead of returning empty.

### 5.9 Performance (point 8)

- Switch off: no new git run and the same body. `test_a_listing_starts_one_git_run` in
  `test/test_project_tree_shallow.py` (no `hidden`) keeps asserting one run.
- Switch on: the same two runs `hidden=1` starts today (three for a nested repository inside
  an ignored folder), then more rows and fence checks.
- Observed once on one Linux host, git 2.47.3, a synthetic repository (2,000 tracked files,
  `node_modules/` of 50,000 files, 2,000 ignored `*.log` files in 50 folders), best of 3 to
  5, with `git ls-files -z --others --ignored --exclude-standard --directory`: main run
  6.4 ms; ignored run 7.1 ms, 2,001 entries (34 KB), `node_modules/` as one entry; without
  `--directory` 68 ms and 52,000 entries. A Rust checkout's 12 GB `target/`: 6 ms, one entry.
- The fence costs most when run per entry: `realpath` plus `is_sensitive_resolved_path` on
  all 2,001 entries took 519 ms; `_project_tree_fence` per parent folder took 111 ms.
  Fencing only the rows a shallow listing returns (5.2 step 4) leaves a few dozen checks.
  The Windows root listing is whole, so it fences up to the row cap, per parent folder.
  Phase 2 states the measured listing time with the switch on, POSIX and Windows.

## 6. Tests

### 6.1 Assertions that change (switch on only)

- `test_hidden_param_adds_gitignored_dot_files_only` in `test/test_project_tree.py`, `on`
  listing: `ignored.log` is listed and in `ignoredPaths`; `node_modules` is a folder row in
  `lazyDirectories` and `ignoredDirectories`; `node_modules/pkg/.npmignore` stays absent
  (not read). Renamed to say what it checks.
- `test_hidden_files_ride_a_walked_folder_too` in `test/test_project_tree_shallow.py`:
  `src/ignored.log` becomes listed and marked.

### 6.2 Assertions that stay

- Every `off` assertion, including `test_git_repo_lists_tracked_and_untracked` and
  `test_git_listing_reports_no_hidden_only_directories`.
- `test_hidden_param_keeps_the_sensitive_fence` in `test/test_project_tree.py` and in
  `test/test_browse_files.py`, the non-repo walk fence tests, and
  `test_a_listing_starts_one_git_run`.

### 6.3 New tests

- `dir=node_modules&hidden=1&shallow=1` lists one level, subfolders lazy, rows marked, on
  the pinned path and with `_PROJECT_TREE_SCANDIR_TAKES_FD` patched off.
- A whole `hidden=1` listing turns `node_modules/` into a lazy row.
- A force-added file in `node_modules`: the root shows one `node_modules` row, not marked;
  opened, the tracked file is unmarked and `pkg/sub` is a marked lazy row.
- A non-ignored folder holding only ignored files is one marked row; its files list once.
- `.kiro/` ignored: absent at the root, and `dir=.kiro` lists as today. A `.git` file and a
  fenced ignored folder stay absent.
- A failed or over-cap ignored run: nothing added at the root; an opened ignored folder is
  in `unreadableDirectories`.
- Without `hidden`, the body has no `ignoredPaths` or `ignoredDirectories` key.
- Frontend: `mergeFolderListings` keeps both lists; ignored rows get `ignored` in "All
  files" and are absent from "Changed".

## 7. Phased plan

| Phase | Change | Exit criteria | Blocked on |
|---|---|---|---|
| 1 | `_project_tree_walk_pinned` modes and the "never" set | Off-switch tests unchanged; an `all_ignored` walk of a folder holding `node_modules/` and `.git` returns `node_modules`, marked, and no `.git` | Q1 |
| 2 | Git listing, folder open, nested and Windows paths, the two lists, and the client (5.5, 5.7) | `GET /api/project/tree?hidden=1&dir=node_modules&shallow=1` returns one marked level; the rail shows it in the ignored colour and "Changed" does not list it | Q1, Q5 |

Phase 1 has no user-visible effect and can ship alone. Phase 2 is one unit: its server rows
must not ship without the client marks.

## 8. Backward compatibility

Compatible. Without `hidden=1` the body is unchanged. With it, more rows and two new lists;
older clients ignore unknown keys.

## 9. Security considerations

The switch shows more of the user's own project to the user, after the user turns it on.
The fence, the "never" set, the `dir=` checks of `_project_tree_subdir`, the pinned walk and
egress redaction are kept. 5.4 states what becomes visible by name.

## 10. Alternatives considered

- Honour `.ignore` negations (#8172's other option). Git does not read `.ignore`, so the
  panel would need its own ignore engine. Not proposed.
- A separate "Show ignored files" switch. Two switches for one question ("show me what is
  normally hidden"), with no case found that wants one without the other.
- Drop `--exclude-standard` from the main listing. #8172 measured that the row cap then
  fills with `.venv` internals and the source tree disappears.

## 11. Open questions

1. Is narrowing the skip set for ignored rows (5.4) acceptable, or should some names
   (`.venv`, `.cache`) stay hidden? Phases 1 and 2 wait for this answer.
2. Should ignored files that match a file pattern (`*.pyc`) in a folder that is not ignored
   whole be capped per folder?
3. Should the "never" set also hide `.aim` and `env`, which `api_browse_dirs` skips?
4. Is the ignored colour enough in the dark theme, or should ignored rows also carry a
   badge?
5. `@pierre/trees` counts every status entry toward its ancestors' "contains changes"
   mark. Is that acceptable for ignored entries, or must the client keep them out of it?
   Phase 2's exit criteria wait for this answer.
