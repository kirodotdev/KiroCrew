---
title: Knowledge source freshness against indexed snapshots
summary: "Nothing built; it changes no code. Answers [#51626](https://github.com/kirodotdev/KiroCrew/issues/51626) (`tier:T3`, parked); design sign-off requested from a maintainer. Verified at `dd85578910`: `sources` carries `sync_status` and `last_synced`, while `folder_file_state` already holds per-file content hashes and terminal ingestion states (`_init_schema` in `src/kiro_crew/knowledge/store_parts/schema_migrations.py`), but no source or search result carries an indexed revision or a coverage count. Proposes a separate freshness record for local-folder and vault sources, manifest-based observed and indexed revisions, stale/partial warnings in the existing source row and `local_knowledge_search`, and `unknown` on bundle import."
status: draft
author: Kenta-Matsuda
created: 2026-12-14
last-audited: 2026-12-14
audited-at: dd85578910
doc-pr: 51983
implementation-prs: []
tracking-issues: [51626]
supersedes: []
superseded-by: []
---

# RFC: Knowledge source freshness against indexed snapshots

Status: draft. This document proposes the design for
[#51626](https://github.com/kirodotdev/KiroCrew/issues/51626) and has **no
maintainer sign-off**. The issue is `tier:T3` and `parked`; the operator asked
for design sign-off before any change. Nothing is built. The change adds a
persisted source snapshot, an API field and search-result warnings, so it is
RFC-first under `CONTRIBUTING.md`. No implementation PR should open until this
RFC is `accepted`. Code references were read at `dd85578910`.

## 1. Summary

Keep `sync_status` as the work state and add a separate freshness record for
what the Knowledge Library indexed. A freshness check compares a canonical
manifest of the source's current files with the manifest that ingestion
actually covered. It does not start a sync, re-embed an unchanged file or
rewrite `sync_status`.

For v1, `local_folder` and `obsidian_vault` sources get a revision, coverage
counts and one of four states:

- `fresh`: the indexed snapshot covers the source and matches the observed
  content;
- `stale`: the observed content differs from the indexed snapshot;
- `partial`: some files were not covered, were deferred, were skipped or
  failed, so search may be incomplete;
- `unknown`: no successful snapshot exists, or this source type cannot prove
  freshness in v1.

The existing source row shows the state and its evidence. Search citations
carry the indexed revision, and `local_knowledge_search` returns stale or
partial results with a warning rather than hiding them. A successful sync
publishes a new indexed snapshot. A failed or partial one never claims full
coverage. Bundle imports start `unknown`, because a different machine's source
cannot be proven fresh.

## 2. Motivation

The `sources` table created by `_init_schema` in
`src/kiro_crew/knowledge/store_parts/schema_migrations.py` has `last_synced`;
`_migrate` in the same file adds `sync_status`. Those fields answer whether a
sync ran and when. They do not identify the content the indexed chunks came
from.

`folder_file_state`, created by the same `_init_schema`, already records
`file_path`, `content_hash`, `text_hash`, `mtime`, `item_ids`, `last_seen`,
`status`, `error_message` and `attempts`. `FolderWatcher._load_state` and
`FolderWatcher._write_state_row` in
`src/kiro_crew/knowledge/folder_watcher.py` read and write that state. This is
the per-file evidence a snapshot needs; a second ingestion index would be
redundant.

The gap has three user-visible consequences:

1. A folder changes after the last sweep, while the source still reads
   `synced`. The user cannot tell whether a citation describes the checkout
   they have open.
2. A capped, cancelled or partly failed scan can leave the source looking
   healthier than its searchable coverage really is.
3. `local_knowledge_search` cites a source without a revision, so two people
   discussing the same citation cannot tell that they mean different content.

This is not a request for a generated wiki, a Git-only identity or a write
block. It is a provenance and coverage record for the existing index.

## 3. Goals

- G1. Keep `sync_status` and freshness independent. A source can be `synced`
  and `stale` at the same time.
- G2. Identify a folder snapshot by content, not mtime. Touching a file must
  not change its revision.
- G3. Make capped, deferred, skipped and failed coverage visible as `partial`
  with counts.
- G4. Publish an indexed snapshot only from the ingestion path that covered
  the files, and never present partial coverage as `fresh`.
- G5. Surface the state, reason, timestamps, revision, coverage and optional
  Git head in the existing source row and API.
- G6. Include the indexed revision in citations and mark stale or partial
  results in `local_knowledge_search` without suppressing them.
- G7. Preserve bundle portability: an imported source never claims to be
  fresh on the importing machine.
- G8. Reuse the watcher's discovery, ignore, sensitive-path and cost-guard
  paths. A freshness check must not become a second crawler.

## 4. Non-goals (v1)

- No automatic sync, re-embedding on a freshness check, or write blocking.
- No new dashboard page and no new top-level navigation.
- No freshness claim for URL, upload, artifact, agent or remote knowledge-base
  sources. They stay `unknown` until their own snapshot contracts exist.
- No semantic judgement that a document is "out of date" beyond content and
  coverage.
- No Git submodule or three-SHA model. Git is a citation aid, not the sole
  identity.
- No change to project trust, MCP approval or permission decisions.
- No guarantee that an answer is correct for a different source revision.
  The warning tells the caller which revision was searched.

## 5. Design

### 5.1 State, revision and coverage

Add a `source_freshness` table beside `sources`, not a second status inside the
user-editable `properties` blob:

```sql
CREATE TABLE IF NOT EXISTS source_freshness (
    source_id TEXT PRIMARY KEY REFERENCES sources(id),
    state TEXT NOT NULL DEFAULT 'unknown',
    reason TEXT NOT NULL DEFAULT 'no_snapshot',
    observed_revision TEXT,
    indexed_revision TEXT,
    observed_at TEXT,
    indexed_at TEXT,
    coverage_total INTEGER NOT NULL DEFAULT 0,
    coverage_covered INTEGER NOT NULL DEFAULT 0,
    coverage_failed INTEGER NOT NULL DEFAULT 0,
    coverage_deferred INTEGER NOT NULL DEFAULT 0,
    coverage_skipped INTEGER NOT NULL DEFAULT 0,
    git_head TEXT,
    git_dirty INTEGER,
    updated_at TEXT NOT NULL
);
```

`state` is a derived verdict, not a second writable status. `reason` is a
stable code: `no_snapshot`, `content_changed`, `coverage_incomplete`,
`scan_failed`, `source_missing`, `source_type_unsupported`,
`imported_unverified` or `ok`. `observed_revision` and `indexed_revision` are
lowercase SHA-256 hex. `observed_at` records the last completed observation;
`indexed_at` records when the indexed manifest was published.

The state precedence is:

1. no indexed snapshot: `unknown`;
2. indexed coverage is incomplete: `partial`;
3. observed revision differs from indexed revision: `stale`;
4. otherwise `fresh`.

`unknown` is also the default for existing sources and unsupported source
types. An existing source is never backfilled as `fresh`.

A revision is SHA-256 over a canonical JSON manifest. Each entry contains a
project-relative, `/`-separated, NFC-normalised path, the recorded
`content_hash`, and the terminal ingestion state. Entries sort by UTF-8 path
bytes. Deletion reconciliation is part of the manifest: a path present in the
previous snapshot and absent from the current one is a deletion, not an
unchanged entry. `mtime` is not in the manifest.

The canonical form uses sorted keys, compact separators and UTF-8. The
manifest includes a format version so a future change cannot silently compare
two incompatible revisions.

### 5.2 Observation and publication lifecycle

The watcher remains the only file discovery path.

1. **Observe.** During a scan, `FolderWatcher` computes the current manifest
   from the same discovered files and content hashes it already reads.
   Discovery keeps the existing ignore rules, sensitive-path checks,
   `.kiroignore` and cost guards. Observation never starts ingestion.
2. **Ingest.** Existing ingestion updates `folder_file_state` rows and the
   searchable items. The per-file terminal states (`done`, `failed`,
   `deferred`, `skipped`, and the existing dedup states) supply coverage.
3. **Publish.** The sync path that actually covered the files writes
   `indexed_revision`, `indexed_at` and coverage. A complete successful scan
   publishes a complete snapshot. A partial scan publishes only the coverage
   it achieved and leaves `state = partial`. A failed sync must not update the
   indexed snapshot as though its files were covered.
4. **Check.** An explicit freshness check observes the current manifest and
   updates `observed_revision`, `observed_at`, the derived state and
   `updated_at`. It reads file content for hashing but does not write
   `sync_status`, enqueue ingestion, call an embedder or touch items.

A freshness check is therefore cheaper than a sync: it hashes bytes but does
not chunk, embed or extract. The existing watcher may also update the observed
manifest when it already has the hashes in hand; it must not walk the tree a
second time for the same scan.

For a Git-backed folder, observation may record `HEAD` and whether the
manifest includes working-tree changes when those can be read cheaply. Failure
to read Git leaves both null and never fails the check. The manifest remains
the identity across uncommitted edits, force-pushes, rebases and non-Git
folders.

### 5.3 Coverage and deletion

`coverage_total` is the number of in-scope files observed. `coverage_covered`
is the number represented in the searchable index. `coverage_failed`,
`coverage_deferred` and `coverage_skipped` are disjoint counts of the other
terminal states. `coverage_total` equals the sum of covered and the three
non-covered counts.

A scan that reaches `max_files`, a chunk budget or cancellation records
`partial` with `reason = coverage_incomplete`. File errors use the same state
with the failed count. A source whose folder is missing uses
`reason = source_missing`; it does not masquerade as a fresh empty manifest.

Deletion reconciliation follows the scan's existing transaction. A deletion
is reflected in the next indexed manifest only after the corresponding items
and `folder_file_state` rows are removed. A failed deletion leaves the old
covered entry in place and makes the snapshot partial rather than silently
shrinking the index.

### 5.4 API and source row

Add an optional `freshness` object to the existing source payload, including
the payload served to the Knowledge source row:

```json
{
  "state": "stale",
  "reason": "content_changed",
  "observed_revision": "<hex>",
  "indexed_revision": "<hex>",
  "observed_at": "2026-12-14T00:00:00Z",
  "indexed_at": "2026-12-13T00:00:00Z",
  "coverage": {
    "total": 42,
    "covered": 40,
    "failed": 1,
    "deferred": 1,
    "skipped": 0
  },
  "git": {"head": "<commit>", "dirty": true}
}
```

`freshness` is null or absent for a source with no record and for an
unsupported type. It is not written into `properties`, and the existing
`sync_status` value is unchanged. The source row keeps its current Sync
action. A successful sync replaces the indexed snapshot; a failed or partial
one leaves the state and counts that describe the coverage actually present.

The row shows a badge, the state, last checked time, last indexed time, the
Git commit when known, the changed-file count and the reason a source is
partial. The exact layout, wording and disclosure behaviour are a UI design
choice for review; this RFC does not prescribe a new page or component.

### 5.5 Search citations and warnings

`Retrieval._attach_citation_sources` in
`src/kiro_crew/knowledge/retrieval.py` already resolves `source_type`,
`source_name`, `source_uri` and the per-document locator. Add the source's
`indexed_revision` to that same enrichment, using one batched lookup per
search rather than one query per result.

`local_knowledge_search` in `src/kiro_crew/mcp_tools/knowledge.py` keeps
returning stale and partial hits. For each affected source it adds one
warning line, for example:

```text
Freshness: stale — source content changed after this revision was indexed.
Freshness: partial — 2 files failed and 1 was deferred; results may be incomplete.
```

A result from an unsupported or unknown source gets no freshness warning. The
warning names the indexed revision and the reason. It never claims that a
newer source is better, and it never turns a normal budget-limited first
import into a hidden failure.

### 5.6 Bundle import and export

Bundles may carry the source's revision and coverage as provenance. Import
writes them with `state = unknown` and `reason = imported_unverified`, and
clears `observed_revision`, `observed_at`, `git_head` and `git_dirty`. The
imported source path may not exist on this machine, so imported metadata must
not claim `fresh`, `stale` or `partial`. The next successful scan establishes
the local snapshot. Export must not include a machine-specific Git head as a
freshness proof.

This follows the bundle ownership model in
`src/kiro_crew/knowledge/store_parts/bundle_ownership.py` and
`src/kiro_crew/knowledge/store_parts/bundle_transfer.py`: bundle-authored
values are data, not authority over local state.

### 5.7 Migration and compatibility

`_init_schema` creates `source_freshness` for new stores. Existing stores get
the table through the same idempotent schema initialisation. No backfill
writes `fresh`. A source without a row reads as `unknown` with
`reason = no_snapshot`.

The new table is additive. Removing it leaves sources, items and search
working; only the freshness field and warnings disappear. The manifest
format has its own version and is not part of the public API until this RFC is
accepted.

## 6. Failure modes

| Situation | Behaviour |
|---|---|
| Source has never completed a scan | `unknown`, `no_snapshot`; no fabricated revision. |
| Source type has no snapshot contract | `unknown`, `source_type_unsupported`. |
| Folder disappears | `unknown`, `source_missing`; keep the last indexed revision for citation. |
| File changes after indexing | `stale`, `content_changed`. |
| Scan hits a cap, budget, cancellation or file failure | `partial`, `coverage_incomplete`; counts name the gap. |
| Sync fails after some writes | Indexed state describes only what is actually searchable; never `fresh`. |
| File is touched without content change | Same manifest revision. |
| Git is absent or `HEAD` cannot be read | Manifest still works; Git fields are null. |
| Bundle imported | `unknown`, `imported_unverified` until a local scan. |
| Freshness check is interrupted | Previous published snapshot remains; no `sync_status` change. |
| Older client reads the source | Unknown optional fields are ignored; existing sync fields keep their meaning. |

## 7. Security and privacy

- Freshness reads only sources the user already added, through the watcher's
  existing discovery and sensitive-path rules. It does not follow a new
  filesystem path supplied by a search caller.
- The manifest stores relative paths, content hashes and terminal states, not
  file contents. Search callers already have access to the source through
  the existing knowledge tools; freshness adds no new read capability.
- Hashes can be guessable for small or predictable files. The manifest is
  local state and must not be published as anonymised content. It is not
  written into a bundle as proof of another machine's source.
- A freshness check must not follow symlinks outside the source root or
  bypass `.kiroignore`. It reuses the watcher's path and cost guards.
- Revision and coverage are provenance, not trust. They never grant project
  trust, approve an MCP server or change a permission decision.

## 8. Alternatives considered

- **Use `last_synced` as freshness.** A timestamp cannot show whether the
  indexed content matches the current source or whether a capped scan covered
  everything.
- **Compare only to Git `HEAD`.** Misses uncommitted edits and non-Git
  folders, and a missing old Git object would make the index unreadable.
- **Store freshness in `properties`.** `properties` is user-editable source
  metadata and has a separate merge/revision path. A source's observed and
  indexed snapshots are store-owned bookkeeping.
- **Re-read and re-embed on every check.** Unnecessary. Hashing already-read
  bytes can establish content identity; only a requested sync should chunk,
  extract and embed.
- **Hide stale or partial results.** Hides evidence the user may still need.
  Returning the result with its revision and a warning is more useful and
  preserves current search behaviour.
- **Add a new dashboard page.** The existing source row and citation are
  where the user already looks. A new page would duplicate them.
- **Adopt a three-SHA or submodule model.** Kiro Crew indexes folders, URLs,
  uploads and other sources, and a folder is not necessarily a Git submodule.
- **Cover every source type in v1.** Local folders have the per-file state
  needed for a coherent snapshot. Other types need their own contracts and
  should stay `unknown` rather than inherit a false claim.

## 9. Test plan

Unit tests live under `test/` and use temporary project trees only, following
`writing-tests` and the testing conventions. They never touch the operator's
data home or `~/.kiro`.

- Manifest: canonical ordering, NFC paths, deletion entries, format version,
  and no mtime input. Touching a file leaves the revision unchanged.
- Lifecycle: observe, complete ingest, publish; complete scan becomes
  `fresh`; a later content change becomes `stale` without a sync.
- Coverage: `max_files`, chunk budget, cancellation, deferred, skipped and
  failed files produce `partial` with disjoint counts. A failed sync never
  publishes `fresh`.
- State precedence: no snapshot, incomplete coverage, changed content and
  matching content.
- Deletion: a reconciled deletion changes the manifest only after the index
  rows are gone; a failed deletion stays partial.
- API: `freshness` is separate from `sync_status` and `properties`; existing
  sources start `unknown`; unsupported types make no claim.
- Search: citations carry the indexed revision; stale and partial hits are
  returned with one warning per affected source; unknown sources get none.
- Bundle: imported freshness becomes `unknown` / `imported_unverified` and
  carries no local observation or Git claim.
- Isolation: freshness checks do not start ingestion, write `sync_status`,
  call an embedder, follow an escaping symlink or bypass `.kiroignore`.
- Cross-platform: path separators, NFC/NFD names, case collisions and
  Windows junctions.
- Repeatability: the same tree produces the same revision regardless of file
  creation order, and a check does not change the indexed revision.

## 10. Rollout

One PR after this RFC is accepted:

1. **Schema and manifest.** Add `source_freshness`, canonical manifest
   construction, coverage accounting and migration-safe reads.
2. **Lifecycle.** Capture observed state in the watcher, publish indexed
   snapshots from ingestion, and expose the explicit check path.
3. **API and citations.** Add the source payload field, revision enrichment
   and `local_knowledge_search` warnings.
4. **Source row.** Add the badge and details to the existing Knowledge source
   row, against the UI placement agreed in review.
5. **Bundle handling and docs.** Import as `unknown`, document the API and
   update this RFC's status and implementation PRs.

Each step is independently testable. The schema and search warnings ship
together only after their tests pass on Windows, macOS and Linux. Rollback is
removing the table read, the payload field and the warnings; existing source
and item data is untouched.

## 11. Backward compatibility

Additive. Existing `sync_status`, `last_synced`, source properties, search
results and sync actions keep their meaning. A client that ignores the new
optional `freshness` field sees the old source shape. `local_knowledge_search`
keeps its result set and adds warning text only for sources with a freshness
record. Existing sources begin `unknown`, so no current source becomes
`fresh` merely because the feature shipped.

## 12. Open questions

- **Q1.** Should v1 use one `source_freshness` table, or keep observed and
  indexed snapshots in separate tables so a partial scan cannot overwrite a
  previous complete observation? The former is smaller; the latter preserves
  more history.
- **Q2.** Should a check hash current file bytes on demand, or only report the
  last watcher observation? On-demand hashing detects edits immediately but
  costs a read; watcher-only is cheaper but can be older than the checkout.
- **Q3.** Which source types join v1 after local folders: `local_file`, URL,
  artifact and agent sources, or none? Each needs a source-specific snapshot
  contract.
- **Q4.** How should `partial` read for a normal budget-limited first import
  so it does not look like a failure? The state is required; the wording and
  badge need a product decision.
- **Q5.** Should a failed sync advance `indexed_revision` to the mixed set of
  files that really are searchable, or keep the last complete revision and
  report the mixed coverage separately? The former is more accurate; the
  latter is simpler to explain.
- **Q6.** Where should the freshness badge and details sit in the existing
  source row, and should `partial` and `unknown` share a visual weight?
- **Q7.** Should the citation show a short revision by default, with the full
  SHA-256 available on demand, or only show it when the state is not `fresh`?
- **Q8.** Should Git `HEAD` and dirty state be stored in v1, or deferred until
  the manifest-only behaviour is proven? They are useful citation aids but
  not the freshness identity.
- **Q9.** Should an explicit freshness check be a dashboard action, an API
  call only, or both? It must never start an unrequested sync.
