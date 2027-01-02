---
title: "@ picker extra folders: offer a notes folder's files in a project's chats"
summary: "Nothing built on main; it changes no code. Proposes `files.picker_extra_roots` (a project folder to up to two extra folders) and an `extra_roots=1` flag only the `@` picker sends, so a project's chats can pick files from a notes folder served from ready name indexes, for part of [#7837](https://github.com/kirodotdev/KiroCrew/issues/7837)."
status: draft
author: donivatamazondotcom
created: 2026-12-25
last-audited: 2026-12-25
audited-at: 48de418a
doc-pr: 59643
implementation-prs: []
tracking-issues: [7837]
supersedes: []
superseded-by: []
---

# RFC: @ picker extra folders: offer a notes folder's files in a project's chats

**Status:** draft. Nothing is on main; this document changes no code. It proposes
one narrow slice of [#7837](https://github.com/kirodotdev/KiroCrew/issues/7837)
(`tier:T3`, parked), whose triage asked for a design sign-off through the
request-for-change process before any code merges. An implementation with tests is
on the branch `feat/picker-extra-roots` of `donivatamazondotcom/KiroCrew`, not
opened as a pull request; it opens only after a maintainer accepts this design.
Every claim was checked at `main` `48de418a`. Citations name a file and a symbol.

## Summary

A new owner setting, `files.picker_extra_roots`, maps a project folder to up to two
other folders whose file names the composer's `@` picker also offers in that
project's chats. Default `{}`: nothing changes until an owner adds an entry. Only
the `@` picker asks for it, through a new `extra_roots=1` flag on
`GET /api/file-search`. Picking such a row stages its absolute path exactly as the
folder panel's Add to chat does today. Nothing else becomes multi-root: steering,
skills, the file tree, the git panel and the agent's sandbox keep one project.

## Motivation

### Current state

- `FilePickerMenu` sends one root, the chat's project, through
  `dashboardPickerSource.fileSearch`.
- `api_file_search` (`dashboard/file_api/search.py`) searches that one root; folder
  symlinks are listed but never walked (`os.walk` default), so a symlink to another
  folder does not help.
- `config/sections_files.py` (`FilesConfig`) holds only the file viewer's disk
  budgets; no setting adds a root.
- Making the notes folder the project is not an option when the project carries the
  agent's `.kiro` skills and steering: skills are scoped to the project.

### Problem

A common setup keeps an agent's configuration in one repository and the owner's notes
(an Obsidian vault, say) in another folder the agent reads by absolute path. The owner
wants to point the agent at an exact note with `@`, the way they point at a project
file. Today the only route is the side panel: open the notes folder, search, right-click,
Add to chat. That works, but it leaves the composer.

## Goals

- `@` in a configured project's chat finds files in the configured extra folders by
  name, ranked with the project's own rows.
- An extra folder never slows or fails the project's own search.
- Owner config only, in `config.json`; nothing stored elsewhere.

## Non-goals

- Multi-root workspaces (#7837 as a whole): steering, skills, tree, git, diffs, sandbox.
- Reading or writing anything in an extra folder. The index holds names, sizes, dates.
- `./` path completion and `@.kiro/specs/` stay project-only.
- The folder panel and the file rail search keep their one folder.
- Matching Obsidian `aliases:` front matter (a possible phase 2, open question 1).

## Design

### Config

```json
"files": {
  "picker_extra_roots": {
    "/Users/me/agent-config": ["~/notes"]
  }
}
```

- `dict[str, list[str]]`, default `{}`. `FilesConfig.from_raw` keeps each well-typed
  entry exactly as written (a wrong-typed entry is dropped), so a later save never
  rewrites what the owner typed.
- Per project, matched by the project's exact path, so a chat in another project never
  sees these rows. A worktree needs its own key.
- Interpreted per request by a pure derive under `load_memo.memoized`: `~` expanded,
  relative paths and folders past the second ignored, one warning each per process.
- Hand-edited; Settings (`KiroCrewCfgTab.tsx`) shows no control for it in this slice.

### Server

With `extra_roots=1` and a `project` that resolved to a directory:

1. Read the map off the loop (`memoized`) and match the entry by spelling only, against
   the raw and the resolved `project`. No other project's key is touched on disk.
2. Resolve each extra folder in its own probe (`_run_path_probe`, `stall_path=""`, so it
   never counts toward the project mount's wedge guard), bounded at 250 ms, and
   single-flight per folder: a token map lets one probe per folder run at a time and is
   released on every exit, including a queued call the pool reclaims.
3. Drop a folder that is missing, sensitive (`is_sensitive_path`), the project, inside
   it or around it; one warning per process, no SEL record.
4. Serve an extra folder from a ready index only (`FileIndexRegistry.ensure_canonical`,
   the probe-free half of `ensure`), never by a walk, and offer files only (a picked
   folder would become a project-relative folder reference). A folder whose index is
   building adds nothing to that search; one that is truncated, walk-only or over
   20,000 entries is warned once and not re-ensured until the config changes.
5. Merge its hits with the project's under the one order `FileIndex.search` uses
   (`result_sort_key`), cap at `limit`. `root` stays the project, so the client keeps an
   extra row's path absolute (`makeRelative`).

Without the flag, or with no entry for the project, the request is answered exactly as
today.

### Client

`api.fileSearch` gains an optional `extraRoots` argument that sets `extra_roots=1`;
`dashboardPickerSource` passes it. `FolderPanel`, `FileBrowserRail` and
`embedPickerSource` do not.

### How the agent reads the path

A pick goes through `selectPickedFile`, the same path as Add to chat. The turn carries
the absolute path in `meta.files` and an `[attached_file N]` line
(`outgoingTurn.ts`). The agent reads it under its own permissions; Kiro Crew grants no
new read.

## Cost

Per debounced keystroke in a configured project only:

| Step | Work | Estimate |
|---|---|---|
| Map | memo hit, one stat fingerprint, off-loop | well under 1 ms |
| Resolve | at most 2 bounded single-flight probes | about 1 ms local |
| Search | at most 2 extra index scans, about 2.8 us per entry, GIL held | 7,000-entry folder about 20 ms; worst case 2 x 20,000 about 112 ms |

Pass bar: p95 of `/api/file-search?extra_roots=1` within 40 ms of the same request
without the flag on a 7,000-entry folder, over 50 queries, with no loop-stall warning.

## Migration plan

1. **Phase 1 (this RFC):** the setting, the flag, the server and client changes, docs
   (`file-search.md` "Extra roots", `configuration.md`), tests.
   Exit criteria: `test/test_file_search_extra_roots.py` green (merged rows; unflagged
   and unconfigured requests unchanged; dropped folders; a stalled probe bounded and
   single-flight; a reclaimed or cancelled queued probe releases its folder; the entry
   cap; the config kept as written; read off the loop), and the pass bar above.
2. **Phase 2 (open question 1, blocked on it):** alias matching.

## Backward compatibility

Additive. The default `{}` and the absent flag keep every response as today. An older
build keeps the key on save (unknown keys round-trip, `config.md` "Unknown keys are
preserved on round-trip") and ignores it. If #7837's multi-root workspaces land, this
key can become a picker-only view of them or be read once into them.

## Security considerations

- The endpoint stays owner-only (`require_owner_dashboard_request`); `project` already
  accepts any host folder from the owner, so no trust boundary moves.
- Names, sizes and dates only; the index never opens a file.
- Sensitive folders are refused; each entry is checked with
  `is_sensitive_canonical_path(realpath(...))` as for the project; folder symlinks are
  not walked.
- A stalled extra folder holds at most one probe worker until it answers and cannot
  make the project's own probe refused.

## Alternatives considered

- **A symlink in the project:** listed, never searched (`os.walk` does not follow it).
- **Global extra roots:** every project's chats would list another project's notes.
- **Walk cold extra folders:** shares or multiplies the walk budget, so the project's
  rows crowd them out or the search slows.
- **Name-only scoring for extra folders:** cheaper, but loses finding a note by folder.

## Open questions

1. Phase 2: match `aliases:` front matter of `.md` files in extra folders (read at index
   time, cached by mtime)?
2. Would maintainers prefer this shape folded into a future workspace definition from
   #7837 instead of a picker-only key?
3. Probes still open: a non-Kiro ACP agent reading a picked out-of-project path, and
   Kiro with `agent.sandbox` on a Linux host.
