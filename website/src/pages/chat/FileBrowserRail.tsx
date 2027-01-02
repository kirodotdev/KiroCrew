import { useEffect, useRef, useState } from 'react'
import { useDebouncedValue } from '../../hooks/useDebouncedValue'
import { usePersistedBool } from '../../hooks/usePersistedBool'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Files, Diff, Search, X, RefreshCw, Folder, Eye, EyeOff } from 'lucide-react'
import { api } from '../../api/client'
import { frontUntilRead } from '../../api/readGate'
import { SHOW_HIDDEN_FILES_KEY } from '../../api/client/files'
import { fileGrep, type FileGrepHit } from '../../api/fileGrep'
import ChatDropOverlay, { useChatFileDrop } from '../../components/ChatDropOverlay'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { UploadAnywayButton } from '../../components/UploadAnyway'
import {
  gitFilterRefusalCause,
  gitFilterRefusalCopyKey,
  isGitFilterRefusal,
} from '../../utils/gitStatusError'
import { EmptyState } from '../../components/ui'
import Clickable from '../../components/Clickable'
import {
  failureMessage,
  RETRYABLE_SEARCH_CAUSES,
  SEARCH_FAILURE_KEYS,
  searchErrorCause,
  TREE_FAILURE_KEYS,
} from '../../lib/searchErrorCause'
import { cn } from '../../lib/utils'
import { fileTypeIcon } from '../../lib/fileTypeIcon'
import { useColumnResize } from '../../hooks/useColumnResize'
import { safeGetItem } from '../../utils/safeStorage'
import { PierreWorkspaceTree, type TreeReveal } from '../../pierre/tree'
import { mergeTreeMatches } from '../../lib/treeSearchMatches'
import { treeIsPartial } from '../../pierre/treeFolderListings'
import { findReport, reportForError } from '../../utils/errorReport'
import { errMessage } from '../../utils/thunkError'
import { pathBasename, relativeToRoot, stripTrailingSeparators } from '../../utils/pathBasename'
import { useDirectoryUpload } from './useDirectoryUpload'
import NewFileDialog from './NewFileDialog'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/** Rail width bounds; the grip clamps between them. */
const RAIL_MIN_W = 300
const RAIL_MAX_W = 520
const RAIL_W_KEY = 'mc-files-rail-w'

/** All/Changed mode for the current page session. Module-level (not
 *  persisted): in-place tab navigation remounts the rail — the tab id
 *  changes — and the mode must survive that, while a fresh page load still
 *  defaults to All files. */
let sessionChangedMode = false

/** Name/Content mode for the current page session, remembered exactly like
 *  `sessionChangedMode` and for the same reason. Not persisted: content search
 *  costs a walk of the project on every keystroke, so a page load starts on the
 *  cheap filename filter and the user opts in. */
let sessionSearchMode: SearchMode = 'name'

/** Which search the field runs: filter the tree by FILE NAME, or grep file
 *  CONTENTS (including inside Office documents) under the project root. */
type SearchMode = 'name' | 'content'

/** The backend's own floor — a shorter query returns nothing, so asking is a
 *  wasted round trip. Mirrors `_GREP_MIN_QUERY_CHARS` in `handlers/files.py`. */
const CONTENT_MIN_CHARS = 2

/** Keystroke debounce before a content search leaves the browser. A filename
 *  filter is local and instant; a content search is a bounded walk on the
 *  gateway, so it waits for the typing to settle. */
export const CONTENT_DEBOUNCE_MS = 250

/** Shortest name query the filename search answers (`api_file_search`). */
const NAME_SEARCH_MIN_CHARS = 2

/** Keystroke debounce before a filename search past the tree's cap leaves the browser. */
export const NAME_SEARCH_DEBOUNCE_MS = 200

/** Rows one filename search past the cap asks for: enough to find a folder by a
 *  partial name, and well under the server's own ceiling. */
const NAME_SEARCH_LIMIT = 50

/** Filter text for the current page session, keyed by project directory.
 *  Module-level like `sessionChangedMode` (and deliberately NOT localStorage:
 *  a filter is session-scoped intent, and a stale filter surviving a page
 *  reload would hide the tree with no visible reason): in-place tab
 *  navigation remounts the rail and the typed filter must survive that. */
const sessionQuery = new Map<string, string>()
/** Test seam: a fresh page load's All files, filename search and empty filters. */
function __resetRailSessionForTests(): void {
  sessionChangedMode = false
  sessionSearchMode = 'name'
  sessionQuery.clear()
}
registerModuleStateReset(__resetRailSessionForTests)

/** Cap on remembered project entries, mirroring the expansion memory's dir
 *  cap: delete-then-set keeps insertion order least-recently-written-first,
 *  so a long-lived tab drops the stalest project's filter, not the newest. */
const MAX_SESSION_QUERY_DIRS = 20
function rememberQuery(projectDir: string, value: string): void {
  sessionQuery.delete(projectDir)
  // An empty filter is indistinguishable from no entry: storing it would
  // occupy an LRU slot (evicting some other project's live filter) for
  // nothing, so clearing removes the entry outright.
  if (value === '') return
  sessionQuery.set(projectDir, value)
  for (const k of sessionQuery.keys()) {
    if (sessionQuery.size <= MAX_SESSION_QUERY_DIRS) break
    sessionQuery.delete(k)
  }
}

/**
 * Why the tree read is not ready, which is NOT a boolean: a fetch that failed
 * and a chat with no project directory need different words and remedies.
 *
 * `ready` covers the in-flight case on purpose: the tree renders its own loading
 * state, so the rail mounts without flashing an error first. `recoverable` and
 * `error` keep the cause split FolderPanel needs: over its listing fallback it
 * names the tree, and re-reads it on Refresh, only for a recoverable failure.
 * The rail itself stays mounted and renders either failure through its notice.
 */
export type TreeState = 'no-dir' | 'error' | 'recoverable' | 'ready'

/** The `['project-tree']` read itself. Exported for the surfaces that need the failed read's OWN
 *  error beside `useTreeState`'s verdict -- the hand-off on a tree notice is keyed on the server's
 *  message, which the verdict does not carry. Same key, so react-query dedupes a second observer
 *  into the one request. */
export function useTreeQuery(projectDir: string | null | undefined, active = true) {
  return useQuery({
    queryKey: ['project-tree', projectDir ?? ''],
    // Fronted until a tree is drawn, as the tree's own query does (`PierreWorkspaceTreeImpl`).
    queryFn: ctx => frontUntilRead(ctx, () => api.projectTree(projectDir ?? '')),
    // Off while hidden, or a window focus would re-walk the project for a tab
    // nobody is looking at: any one enabled observer of the key refetches it.
    enabled: !!projectDir && active,
    retry: false,
    staleTime: 10_000,
  })
}

export function useTreeState(projectDir: string | null | undefined, active = true): TreeState {
  const q = useTreeQuery(projectDir, active)
  if (!projectDir) return 'no-dir'
  if (!q.isError) return 'ready'
  // A deadline or codeless failure can answer differently on Refresh. A refusal or missing
  // root cannot, which is why FolderPanel names and re-reads the tree only in the first case.
  const cause = searchErrorCause(q.error)
  return cause === 'timed_out' || cause === 'failed' ? 'recoverable' : 'error'
}

/**
 * The preview line with the matched run marked. The search is
 * case-insensitive, so the run is located on a folded copy and then sliced out
 * of the ORIGINAL — highlighting the folded text would render the file's own
 * casing wrong.
 */
function HighlightedPreview({ text, query }: { text: string; query: string }) {
  // Case-folded per CHARACTER, not with a whole-string toLowerCase: for some
  // characters lowercasing changes length (Turkish `\u0130` -> `i\u0307`), and an index
  // into the folded string then does not address the original, so the mark lands
  // on the wrong characters. Folding each character and keeping the ones whose
  // fold is a single character keeps both strings the same length, so one index
  // addresses both.
  const fold = (s: string) =>
    Array.from(s, c => {
      const lower = c.toLowerCase()
      return lower.length === 1 ? lower : c
    }).join('')
  const at = query ? fold(text).indexOf(fold(query)) : -1
  if (at < 0) return <>{text}</>
  return (
    <>
      {text.slice(0, at)}
      <mark className="bg-accent/25 text-text rounded-[2px] px-[1px]">
        {text.slice(at, at + query.length)}
      </mark>
      {text.slice(at + query.length)}
    </>
  )
}

/**
 * The content-search results list, styled after the Files app's `SearchPanel`:
 * one row per file, its root-relative path, `:line` for a text hit or the
 * location badge for a document hit, and a one-line preview with the match
 * marked.
 */
function ContentResults({ query, projectDir, active, onOpen }: {
  query: string
  projectDir: string
  active: boolean
  onOpen: (hit: FileGrepHit) => void
}) {
  const { t } = useTranslation()
  const settled = useDebouncedValue(query, CONTENT_DEBOUNCE_MS).trim()
  const enabled = settled.length >= CONTENT_MIN_CHARS
  const { data, isFetching, error } = useQuery({
    queryKey: ['file-grep', projectDir, settled],
    queryFn: () => fileGrep(projectDir, settled),
    enabled: enabled && !!projectDir && active,
    retry: false,
    // The same query re-run on a re-mount is the same answer: the rail remounts
    // on tab navigation, and re-walking the project for a query already on
    // screen is the one cost this feature must not pay twice.
    staleTime: 30_000,
    // Refining a query changes the key, which would blank `data` and leave the
    // list empty under "Searching..." for the debounce plus up to the whole 2s
    // budget. Keeping the previous answer on screen means typing narrows a
    // visible list instead of clearing it and refilling it.
    //
    // Only while the ROOT is unchanged, though. The key carries `projectDir` too,
    // so keeping the previous answer across every key change also keeps it across
    // a PROJECT switch -- and each row opens by absolute path, so those rows stay
    // clickable and open files from the project the user has just left. Narrowing
    // a query is the case worth smoothing; changing project is a different
    // question whose old answer is not an approximation of the new one.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey?.[1] === projectDir ? previous : undefined,
  })

  if (!enabled) {
    return (
      <div className="px-2 py-3 text-[11.5px] text-muted">
        {t('pages.chat.fileBrowserRail.content_hint')}
      </div>
    )
  }

  const results = data?.results ?? []
  const notes: string[] = []
  if (data) {
    notes.push(t('components.discoverySearchBar.result', { count: results.length }))
    // Every engine returns at most ONE row per file -- `--max-count 1` for ripgrep,
    // a `break` after the first matching line in the python walk, one segment per
    // document. So "8 results" beside eight single-line rows leaves it open whether
    // a result is a file or one spot inside a file, and under the second reading
    // the list looks like it is hiding the other matches in each file. The count
    // key itself is shared with two other surfaces and registered as a plural, so
    // the unit is named here instead of relabelled there.
    if (results.length > 0) notes.push(t('pages.chat.fileBrowserRail.content_one_row_per_file'))
    // A partial list is said once, by the sentence under this row.
    if (data.skipped_docs > 0) {
      notes.push(t('pages.chat.fileBrowserRail.content_docs_skipped', { count: data.skipped_docs }))
    }
  }
  // The engine is diagnostic, and its NAME is not the diagnostic: "Searched with
  // python." reads as a claim that the search was narrowed to Python FILES --
  // that the list is deliberately incomplete. What a user can act on is that this
  // host took the slow path, so that is what the tooltip says, and only on the
  // slow path. The fast path is the expectation and needs no gloss.
  const why =
    data?.engine === 'python'
      ? t('pages.chat.fileBrowserRail.content_engine_slow')
      : undefined

  return (
    <div className="flex flex-col min-h-0 flex-1">
      {/* A search that FAILED is an error surfaced to the user, so it renders
          through ErrorNotice rather than as a red line in the status row: that
          is the one component that recovers the route, endpoint, HTTP status and
          backend code from the error journal and offers them to the agent. A
          refused root or an exhausted probe pool is not something the user can
          fix by retyping. Hand-off on -- a read failure has nothing to lose. */}
      {error && (
        <div className="px-2 pb-1.5 shrink-0">
          <ErrorNotice
            variant="inline"
            className="whitespace-normal"
            message={t('pages.chat.fileBrowserRail.content_failed')}
            // The human-readable line above is not the journal key, so the
            // report is looked up by the error's own message: without it the
            // hand-off carries a generic sentence and none of the endpoint,
            // status or backend code the agent needs.
            report={findReport(error instanceof Error ? error.message : undefined)}
            askAgent
            testId="file-grep-error"
          />
        </div>
      )}
      <div
        className="px-2 pb-1 text-[10.5px] text-muted shrink-0"
        data-testid="file-grep-status"
        title={why || undefined}
      >
        {isFetching ? t('pages.chat.fileBrowserRail.content_searching') : notes.join(' · ')}
      </div>
      {data?.truncated && (
        <div className="px-2 pb-1 text-[10.5px] text-muted shrink-0" data-testid="file-grep-partial-why">
          {t('pages.chat.fileBrowserRail.content_partial_why')}
        </div>
      )}
      {/* A `slide 7` or `Sheet1 row 12` badge reads as a jump target, and the
          click cannot honour it: a document opens at its start, because the
          viewer is an extracted-text preview with nowhere to scroll to. Said
          once, visibly, above the list, rather than per row or only on hover. */}
      {/* Gated on the HIT being positionless (line 0), not on it carrying a tag:
          a Word hit has no tag, and gating on the tag dropped this note for
          exactly the result that needs it most. */}
      {results.some(h => h.line === 0) && (
        <div className="px-2 pb-1 text-[10.5px] text-muted shrink-0" data-testid="file-grep-doc-note">
          {t('pages.chat.fileBrowserRail.content_doc_note')}
        </div>
      )}
      <div className="flex-1 min-h-0 overflow-y-auto">
        {!isFetching && !error && results.length === 0 ? (
          <EmptyState icon={<Search size={20} />} title={t('pages.chat.fileBrowserRail.content_no_matches')} />
        ) : (
          results.map((hit, index) => {
            const { Icon } = fileTypeIcon(hit.file)
            return (
              <Clickable
                key={`${hit.file}:${hit.line}:${hit.label ?? ''}:${index}`}
                className="block w-full text-left px-2 py-1 rounded-md hover:bg-bg-hover cursor-pointer"
                onClick={() => onOpen(hit)}
              >
                <div className="flex items-center gap-1 text-[11.5px] text-text truncate">
                  <Icon size={11} className="shrink-0 opacity-60" />
                  {/* Relative to the searched root: the absolute prefix is the same on every
                      row and pushes the informative tail out of a 300px rail. */}
                  <span className="truncate">{relativeToRoot(hit.file, data?.root ?? projectDir)}</span>
                  {/* A document has no line to jump to, so the row names the place
                      inside itself instead — "p 3", "slide 7", "Sheet1 row 12".
                      The note above the list says the click opens the document at
                      its start. */}
                  {/* No tooltip. It restated the visible note above the list AND
                      the label this span already renders, and being gated on the
                      label it was absent exactly where a reader most wanted it --
                      a .docx hit, which has no location to name. One explanation,
                      always visible, beats a hover that is missing on the row that
                      needs it. */}
                  <span className="shrink-0 text-muted tabular-nums">
                    {/* A document hit carries line 0, so the `:line` fallback would
                        render `:0` -- a line that does not exist. A hit with no
                        position shows no tag at all. */}
                    {hit.label ? hit.label : hit.line > 0 ? `:${hit.line}` : ''}
                  </span>
                </div>
                <div className="text-[11px] text-muted truncate pl-[16px]">
                  <HighlightedPreview text={hit.preview} query={settled} />
                </div>
              </Clickable>
            )
          })
        )}
      </div>
    </div>
  )
}

/**
 * Filename search past the tree's row cap. The tree's own filter can
 * only find the rows the tree holds, and a truncated tree does not hold every
 * folder, so while the payload is cut the query goes to `/api/file-search`,
 * which walks the project under its own budget. A folder hit reveals that
 * folder in the tree (loading its own listing when it is past the cap); a file
 * hit opens the file.
 */
function NameSearchResults({ query, projectRoot, active, treeRows, onOpenFile, onRevealFolder }: {
  query: string
  active: boolean
  /** The files the (cut) tree already holds. The search walks under its own
   *  budget and can miss one of them, so they join its hits (`mergeTreeMatches`). */
  treeRows: { paths: readonly string[] }
  /** Absolute project root: what the search walks, and what hits are made relative to. */
  projectRoot: string
  onOpenFile: (absPath: string) => void
  onRevealFolder: (relPath: string) => void
}) {
  const { t } = useTranslation()
  const settled = useDebouncedValue(query, NAME_SEARCH_DEBOUNCE_MS).trim()
  const enabled = settled.length >= NAME_SEARCH_MIN_CHARS
  const { data, isFetching, error } = useQuery({
    queryKey: ['rail-name-search', projectRoot, settled],
    queryFn: ({ signal }) => api.fileSearch(settled, projectRoot, signal, undefined, NAME_SEARCH_LIMIT),
    enabled: enabled && active,
    retry: false,
    staleTime: 10_000,
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey?.[1] === projectRoot ? previous : undefined,
  })
  // The server's hits joined by the cut tree's own matching files, the same
  // merge the folder tab runs (`mergeTreeMatches`). Run even when the search
  // has not answered or failed: the tree's own rows are still on the client.
  const serverHits = data?.results ?? []
  const kinds = new Map(serverHits.map(hit => [hit.path.replace(/\\/g, '/'), hit.kind]))
  const results = !enabled ? [] : mergeTreeMatches(
    serverHits,
    data?.root || projectRoot,
    { root: projectRoot, paths: [...treeRows.paths] },
    settled,
    NAME_SEARCH_LIMIT,
  ).map(hit => ({ path: hit.path, kind: kinds.get(hit.path.replace(/\\/g, '/')) }))
  // A hit's project-relative path, from the search's own root when the
  // server resolved one (it answers with the real path it walked).
  const relative = (path: string): string | null => {
    // Separators compared in one form: a Windows gateway answers backslash paths.
    const hit = path.replace(/\\/g, '/')
    for (const root of [projectRoot, data?.root]) {
      const base = root ? root.replace(/\\/g, '/').replace(/\/+$/, '') : ''
      if (base && hit.startsWith(`${base}/`)) return hit.slice(base.length + 1)
    }
    return null
  }
  return (
    <div className="flex flex-col min-h-0 flex-1" data-testid="rail-name-search">
      <div className="px-2 pb-1 text-[10.5px] text-muted shrink-0">
        {t('pages.chat.folderPanel.search_beyond_tree')}
      </div>
      {error && (
        <div className="px-2 pb-1.5 shrink-0">
          <ErrorNotice
            variant="inline"
            className="whitespace-normal"
            message={failureMessage(t, SEARCH_FAILURE_KEYS, searchErrorCause(error))}
            report={reportForError(error)}
            askAgent
            testId="rail-name-search-error"
          />
        </div>
      )}
      <div className="flex-1 min-h-0 overflow-y-auto">
        {/* In flight with rows already shown (the tree's own matches land first):
            say the search is still running, so the list does not read as final. */}
        {enabled && isFetching && results.length > 0 && (
          <div role="status" className="px-2 pb-1 text-[10.5px] text-muted" data-testid="rail-name-search-running">
            {t('pages.chat.folderPanel.searching')}
          </div>
        )}
        {!enabled || (isFetching && results.length === 0) ? (
          <div role="status" className="px-2 py-2 text-[11.5px] text-muted">
            {t('pages.chat.folderPanel.searching')}
          </div>
        ) : !error && results.length === 0 ? (
          <EmptyState icon={<Search size={20} />} title={t('pages.chat.fileBrowserRail.content_no_matches')} />
        ) : (
          results.map(hit => {
            const rel = relative(hit.path)
            const isDir = hit.kind === 'dir'
            const { Icon } = fileTypeIcon(hit.path)
            return (
              <Clickable
                key={hit.path}
                className="flex items-center gap-1 w-full text-left px-2 py-1 rounded-md hover:bg-bg-hover cursor-pointer text-[11.5px] text-text"
                title={hit.path}
                onClick={() => {
                  if (!isDir) onOpenFile(hit.path)
                  else if (rel) onRevealFolder(rel)
                }}
              >
                {isDir
                  ? <Folder size={11} className="shrink-0 opacity-60" />
                  : <Icon size={11} className="shrink-0 opacity-60" />}
                <span className="truncate">{rel ?? hit.path}</span>
              </Clickable>
            )
          })
        )}
        {results.length >= NAME_SEARCH_LIMIT && (
          <div className="px-2 py-1.5 text-[10.5px] text-muted/80">
            {t('pages.chat.folderPanel.showing_first_matches', { shown: NAME_SEARCH_LIMIT })}
          </div>
        )}
      </div>
    </div>
  )
}

/**
 * The file-browser rail: resize grip + tree column, headed by ONE row — an
 * icons-only All/Changed segment (tooltips carry the labels, Changed shows a
 * live count) with an always-open search field filling the rest — and a
 * Name/Content toggle in words on the row beneath it.
 *
 * Name mode feeds the tree's search session (the tree's own built-in bar is
 * disabled). Content mode replaces the tree with grep results from
 * `/api/file-grep`, which searches file CONTENTS under the project root —
 * including the text inside Word, PowerPoint and Excel documents.
 *
 * Both tree modes render the SAME Pierre tree; Changed feeds it the git-status
 * path set and its opens land in diff mode (`onFileOpen`'s second argument).
 */
export default function FileBrowserRail({ projectDir, onFileOpen, onAddToContext, selectedPath, active = true, fill = false, onOpenFolder }: {
  projectDir: string
  /** Take the host's full width instead of a resizable side column. The
   *  pinned Files tab has no preview pane beside the tree, so a fixed-width
   *  rail there left an empty pane holding only a hint. */
  fill?: boolean
  /** `opts.line` opens the file scrolled to that line — a content-search hit. */
  onFileOpen: (absPath: string, diff: boolean, opts?: { line?: number }) => void
  /** Right-click "Add to context" on a tree row: forwards the ABSOLUTE path
   *  and whether it is a file or a directory up to the composer host. */
  onAddToContext?: (absPath: string, kind: 'file' | 'dir') => void
  /** Currently-open file, echoed as the tree selection. */
  selectedPath?: string | null
  /** False while the rail is kept mounted but hidden: its tree state survives
   *  and the git-status poll pauses. */
  active?: boolean
  /** Open an ABSOLUTE folder path in its own folder tab. When the host wires
   *  it, the limit row under a folder the cap still cuts becomes "Open in
   *  folder tab": that tab lists the folder on its own and searches it by name
   *  with a page that grows, which the rail's project-wide search cannot. */
  onOpenFolder?: (absPath: string) => void
}) {
  const { t } = useTranslation()
  const [changedMode, _setChangedMode] = useState(() => sessionChangedMode)
  const setChangedMode = (v: boolean) => {
    sessionChangedMode = v
    _setChangedMode(v)
  }
  const [searchMode, _setSearchMode] = useState<SearchMode>(() => sessionSearchMode)
  const setSearchMode = (v: SearchMode) => {
    sessionSearchMode = v
    _setSearchMode(v)
  }
  const [query, _setQuery] = useState(() => sessionQuery.get(projectDir) ?? '')
  // Rehydrate on an in-place projectDir change (React's adjust-state-on-prop
  // pattern, synchronous before paint): `useState` reads the map only on the
  // first mount, and without this a new project would inherit — and then
  // store under its own key — the previous project's filter.
  const [queryDir, setQueryDir] = useState(projectDir)
  if (queryDir !== projectDir) {
    setQueryDir(projectDir)
    _setQuery(sessionQuery.get(projectDir) ?? '')
  }
  const setQuery = (v: string) => {
    rememberQuery(projectDir, v)
    _setQuery(v)
  }
  // The folder a search hit asked the tree to reveal, for this project only.
  const [reveal, setReveal] = useState<TreeReveal | null>(null)
  const [revealDir, setRevealDir] = useState(projectDir)
  if (revealDir !== projectDir) {
    setRevealDir(projectDir)
    setReveal(null)
  }

  const { isError: treeError, error: treeErr, data: treeData } = useTreeQuery(projectDir, active)
  const { data: status, error: statusError } = useQuery({
    queryKey: ['git-status', projectDir],
    queryFn: () => api.projectGitStatus(projectDir),
    enabled: !!projectDir && active,
    refetchInterval: 5_000,
  })
  const changedCount = status?.files?.length ?? 0
  // The server caps the listing at 500 and says so. Unless the badge reads that
  // flag the cap reads as the total, so a repo with 900 changed files shows a
  // bare `500` -- a wrong number rather than a rounded one.
  const changedTruncated = status?.truncated === true
  // Tooltip for the Changed badge. Reuses the Git panel's catalog entries so
  // this surface adds no i18n keys, the same choice the composer badge made for
  // the same claim. The mode name stays the first line so the button keeps
  // saying what it does; `aria-label` is left alone so the accessible NAME is
  // still the action, not the count.
  const changedTitle = changedCount > 0
    ? `${t('pages.chat.fileBrowserRail.changed')}\n${t(
        changedTruncated ? 'components.gitPanel.uncommitted_capped' : 'components.gitPanel.uncommitted',
        { count: changedCount },
      )}`
    : t('pages.chat.fileBrowserRail.changed')

  // A drop anywhere on the rail uploads into the project root: the overlay
  // covers the tree, so no row under the pointer is visible to choose. A
  // specific folder is reached through its row menu's "Upload files…". The
  // tree computes the same fallback (`tree?.root ?? projectDir`) because the
  // backend answers with the realpath, which can differ from a symlinked
  // projectDir.
  const root = treeData?.root ?? projectDir
  // The name the Files tab header shows for the project (FilesHomePanel).
  const rootName = pathBasename(stripTrailingSeparators(projectDir)) || projectDir

  const {
    uploadFiles, pickAndUpload, createFile, folderLabel, progress: uploadProgress, error: uploadError, dismissError,
    success: uploadSuccess, dismissSuccess, fileInput, oversize: uploadOversize, uploadAnyway, dismissOversize,
  } = useDirectoryUpload(projectDir, root)
  // The directory a row's "New file…" asked for, while its dialog is open.
  const [newFileDir, setNewFileDir] = useState<string | null>(null)
  const { active: dragOver, dropTargetProps } = useChatFileDrop((dataTransfer) => {
    const files = Array.from(dataTransfer.files)
    if (!files.length) return
    void uploadFiles(root, files)
  })

  // Both queries poll (10s tree / 5s status); this is the "I changed something
  // outside the app, show me now" escape hatch. `refetchQueries` (not
  // `invalidateQueries`) so `refreshing` tracks the actual network round trip
  // and the spinner reflects real work.
  const qc = useQueryClient()

  // "Show hidden files", off by default. The listings read it when they fetch
  // (`api/client/files.ts`), so a flip -- here, in a sibling rail or in another tab --
  // refetches both. The persisted write runs in the hook's own effect, declared before
  // this one, so the refetch already sees the new value.
  const [showHidden, setShowHidden] = usePersistedBool(SHOW_HIDDEN_FILES_KEY, false)
  const listedHidden = useRef(showHidden)
  useEffect(() => {
    if (listedHidden.current === showHidden) return
    listedHidden.current = showHidden
    void qc.invalidateQueries({ queryKey: ['project-tree'] })
    void qc.invalidateQueries({ queryKey: ['browse-files'] })
  }, [showHidden, qc])

  const [refreshing, setRefreshing] = useState(false)
  const refresh = async () => {
    // A second press mid-flight is a no-op, not a restart: `refetchQueries` cancels and
    // re-runs an in-flight fetch, so it would throw away the round trip under way and the
    // first press's `finally` would then clear the flag under the second's work. This guard
    // is what makes the button inert -- see `aria-disabled` on it below.
    if (refreshing) return
    setRefreshing(true)
    try {
      await Promise.all([
        qc.refetchQueries({ queryKey: ['project-tree', projectDir] }),
        qc.refetchQueries({ queryKey: ['git-status', projectDir] }),
        // Content results are cached for 30s, so the escape hatch has to reach
        // them too or a refresh would leave a stale hit list beside a fresh tree.
        qc.refetchQueries({ queryKey: ['file-grep', projectDir] }),
      ])
    } finally {
      setRefreshing(false)
    }
  }

  // The grip sits on the rail's LEFT edge, so the hook negates the drag delta
  // (edge: 'left'): dragging left grows the rail. Clamping and the persisted
  // width key are unchanged from the hand-rolled block this replaces.
  const rail = useColumnResize(
    RAIL_W_KEY,
    () => {
      const v = parseInt(safeGetItem(RAIL_W_KEY) || '', 10)
      return Number.isFinite(v) ? Math.min(RAIL_MAX_W, Math.max(RAIL_MIN_W, v)) : RAIL_MIN_W
    },
    RAIL_MIN_W,
    RAIL_MAX_W,
    undefined,
    undefined,
    'left',
  )

  const segBtn = (on: boolean) =>
    cn('flex items-center justify-center gap-1.5 h-[22px] px-2 rounded-[5px] text-[11.5px] font-medium cursor-pointer border-none transition-colors',
       on ? 'bg-bg text-text shadow-[0_0_0_1px_var(--border)]' : 'bg-transparent text-muted hover:text-text')

  const contentMode = searchMode === 'content'
  // The tree filter finds only what the tree holds. Past its cap the name query
  // goes to the filename search instead.
  const treeTruncated = treeIsPartial(treeData)
  const nameSearch = !contentMode && !changedMode && treeTruncated
    && query.trim().length >= NAME_SEARCH_MIN_CHARS
  const projectRoot = (treeData?.root ?? projectDir).replace(/[/\\]+$/, '')
  // The tree notice belongs only to the body the `['project-tree']` read backs. Changed
  // mode lists `['git-status']` (PierreWorkspaceTreeImpl: `ready = mode === 'changed'
  // ? status != null : tree != null`) and Content mode lists grep hits, so a failed
  // tree read there would paint a failure banner above a fully populated list.
  const treeCause = searchErrorCause(treeErr)
  const treeNotice = treeError && !changedMode && !contentMode
  // Reveal the word only when the notice names Refresh as a real remedy. Permanent causes keep
  // the icon button available for a later external permissions/folder repair without promising
  // that re-reading the unchanged state can fix it.
  const treeNoticeNamesRefresh = treeNotice && RETRYABLE_SEARCH_CAUSES.has(treeCause)

  return (
    <>
      {!fill && (
        <div
          {...rail.handleProps}
          role="separator"
          aria-orientation="vertical"
          aria-label={t('pages.chat.fileBrowserRail.resize')}
          className="w-1 shrink-0 cursor-col-resize bg-transparent hover:bg-accent/40 active:bg-accent/60 transition-colors"
          style={{ touchAction: 'none' }}
        />
      )}
      <div
        {...dropTargetProps}
        style={fill ? undefined : { width: rail.width }}
        className={cn('relative min-h-0 flex flex-col', fill ? 'flex-1 min-w-0' : 'shrink-0 border-l border-border')}
      >
        <ChatDropOverlay active={dragOver} label={t('pages.chat.fileBrowserRail.drop_to_upload', { folder: rootName })} />
        <div className="flex items-center gap-1.5 px-2 h-[40px] shrink-0 border-b border-border">
          {/* All/Changed scopes the TREE, and Content mode has no tree. Left
              rendered it kept its "Changed" highlight while the content results
              ignore it, so the rail would claim a scope it does not apply and the
              button would do nothing when clicked. Honouring it would be searching the
              staged-changes list, which is out of scope; disabling it would keep
              the misleading highlight. It comes back with the tree. */}
          {!contentMode && (
          <div
            className="flex flex-none bg-bg-elevated border border-border rounded-[7px] p-[2px] gap-[2px]"
            role="group"
            aria-label={t('pages.chat.fileBrowserRail.tree_mode')}
          >
            <button
              onClick={() => setChangedMode(false)}
              aria-pressed={!changedMode}
              className={segBtn(!changedMode)}
              title={t('pages.chat.fileBrowserRail.all_files')}
              aria-label={t('pages.chat.fileBrowserRail.all_files')}
            >
              <Files size={12} className="shrink-0" />
            </button>
            <button
              onClick={() => setChangedMode(true)}
              aria-pressed={changedMode}
              className={segBtn(changedMode)}
              title={changedTitle}
              aria-label={t('pages.chat.fileBrowserRail.changed')}
            >
              <Diff size={12} className="shrink-0" />
              {/* `500+` when capped: the count is a floor, not a total. Bare
                  glyph concatenation rather than a catalog entry, matching the
                  composer badge -- a `{{count}}+` string of its own would be a
                  second spelling of one claim. */}
              {changedCount > 0 && (
                <span className="opacity-60 text-[10px] tabular-nums" data-testid="file-browser-rail-changed-count">
                  {changedTruncated ? `${changedCount}+` : changedCount}
                </span>
              )}
            </button>
          </div>
          )}
          <div className="flex flex-1 min-w-0 items-center gap-1.5 h-[26px] px-2 bg-bg-elevated border border-border focus-within:border-accent rounded-[7px] transition-colors">
            <Search size={12} className="text-muted shrink-0" />
            <input
              value={query}
              onChange={e => setQuery(e.target.value)}
              onKeyDown={e => { if (e.key === 'Escape') setQuery('') }}
              placeholder={contentMode
                ? t('pages.chat.fileBrowserRail.content_placeholder')
                : t('pages.chat.fileBrowserRail.filter_placeholder')}
              aria-label={contentMode
                ? t('pages.chat.fileBrowserRail.content_placeholder')
                : t('pages.chat.fileBrowserRail.filter_placeholder')}
              className="flex-1 min-w-0 bg-transparent border-none outline-hidden text-[12px] text-text"
            />
            {query && (
              <button
                onClick={() => setQuery('')}
                className="flex items-center justify-center w-[18px] h-[18px] rounded cursor-pointer text-muted hover:text-text bg-transparent border-none shrink-0"
                aria-label={t('pages.chat.fileBrowserRail.close_search')}
              >
                <X size={11} />
              </button>
            )}
          </div>
          <button
            onClick={() => setShowHidden(v => !v)}
            aria-pressed={showHidden}
            className={cn(
              'flex flex-none items-center justify-center gap-1 h-[26px] px-1.5 rounded-[7px] border cursor-pointer transition-colors',
              // "On" is the accent fill; the tooltip names what a click does next.
              showHidden
                ? 'bg-accent/15 text-accent border-accent/30'
                : 'bg-bg-elevated border-border text-muted hover:text-text hover:border-border-strong',
            )}
            title={showHidden
              ? t('pages.chat.fileBrowserRail.hide_hidden_files')
              : t('pages.chat.fileBrowserRail.show_hidden_files_hint')}
            aria-label={t('pages.chat.fileBrowserRail.show_hidden_files')}
            data-testid="file-browser-rail-show-hidden"
          >
            {showHidden ? <Eye size={12} className="shrink-0" /> : <EyeOff size={12} className="shrink-0" />}
            {/* A word beside the eye: an eye alone reads as "preview". */}
            <span aria-hidden className="text-[11px] leading-none">
              {t('pages.chat.fileBrowserRail.hidden_files_short')}
            </span>
          </button>
          <button
            onClick={refresh}
            // Inert-but-focusable while busy, like FolderPanel's header Refresh and
            // WorkspacePicker's Retry: `aria-disabled` plus the in-handler guard, NOT
            // `disabled`, which leaves the tab order and so blurs the focused element in
            // real browsers -- a keyboard press would drop focus to <body> for the whole
            // bounded wait, and the tree notice below names this button as the remedy
            // for exactly that failing read.
            aria-disabled={refreshing || undefined}
            className={cn(
              'flex flex-none items-center justify-center h-[26px] rounded-[7px] bg-bg-elevated border border-border text-muted hover:text-text hover:border-border-strong cursor-pointer transition-colors aria-disabled:opacity-40 aria-disabled:cursor-default',
              treeNoticeNamesRefresh ? 'gap-1 px-1.5' : 'w-[26px]',
            )}
            // While inert the name says why, keyed on the same flag as `aria-disabled`: a
            // disabled "Refresh" reads as unavailable, not busy.
            title={refreshing ? t('pages.chat.fileBrowserRail.refreshing') : t('pages.chat.fileBrowserRail.refresh')}
            aria-label={refreshing ? t('pages.chat.fileBrowserRail.refreshing') : t('pages.chat.fileBrowserRail.refresh')}
          >
            <RefreshCw size={12} className={refreshing ? 'animate-spin' : ''} />
            {/* When the notice names "Refresh" as the remedy, the control it names has to
                show that word. Permanent failures keep the icon-only escape hatch without
                claiming the same request can repair permissions or restore a missing root. */}
            {treeNoticeNamesRefresh && (
              <span aria-hidden className="text-[11px] leading-none">
                {t('pages.chat.fileBrowserRail.refresh')}
              </span>
            )}
          </button>
        </div>
        {/* The Name/Content toggle has its own row, in words, both always
            showing. Words rather than icons because an icon pair is misread --
            readers take the inactive one for the active one -- and inside the
            field the pair eats its width down to ~8 visible characters of the
            user's own query. Two plain words on their own row
            cost 26px of height and remove both problems. The cost of a wrong
            read here is silent -- the same query becomes a different search --
            which is why this control gets words where All/Changed gets icons. */}
        <div className="flex items-center px-2 pt-1.5 shrink-0">
          <div
            className="flex w-full bg-bg-elevated border border-border rounded-[7px] p-[2px] gap-[2px]"
            role="group"
            aria-label={t('pages.chat.fileBrowserRail.search_mode')}
          >
            <button
              onClick={() => setSearchMode('name')}
              aria-pressed={!contentMode}
              className={cn(segBtn(!contentMode), 'flex-1')}
              title={t('pages.chat.fileBrowserRail.search_names')}
              aria-label={t('pages.chat.fileBrowserRail.search_names')}
            >
              {t('pages.chat.fileBrowserRail.mode_name')}
            </button>
            <button
              onClick={() => setSearchMode('content')}
              aria-pressed={contentMode}
              className={cn(segBtn(contentMode), 'flex-1')}
              title={t('pages.chat.fileBrowserRail.search_contents')}
              aria-label={t('pages.chat.fileBrowserRail.search_contents')}
            >
              {t('pages.chat.fileBrowserRail.mode_content')}
            </button>
          </div>
        </div>
        {/* In All mode, a failed status read must still explain why the Changed
            count is unavailable. In Changed mode the Pierre tree owns this same
            query failure and renders the one-sentence notice plus its structured
            agent handoff; mounting this row there would duplicate one failure. */}
        {statusError && !changedMode && (
          <div className="px-2 pt-1.5 shrink-0">
            {/* A filter-driver refusal is NOT an outage, so it must not wear the
                generic failed copy here. That spelling is permanent for an
                LFS-configured repository -- it would say "failed" on every 5 s
                poll, forever, with no cause and no "retry won't help" -- which is
                the defect the refusal codes exist to end one panel over. Same
                localized sentence the Git panel shows, so there is one wording
                for one condition rather than three to keep in step. */}
            {/* NO title here, unlike the Git panel. `inline` lays title and
                message out as flex SIBLINGS, so at this rail's 300-520px the
                title wraps into a five-line stack of two-word fragments beside a
                narrow column of message -- the captured frame is what settled
                that. The title exists in the panel to separate a refusal from a
                coexisting outage notice; nothing renders beside this one, and
                the message names the cause by itself. */}
            <ErrorNotice
              variant="inline"
              message={isGitFilterRefusal(statusError)
                ? t(gitFilterRefusalCopyKey(gitFilterRefusalCause(statusError)))
                : t('pages.chat.fileBrowserRail.git_status_failed')}
              report={findReport(errMessage(statusError))}
              askAgent
            />
          </div>
        )}
        {/* A bounded tree read that rejects used to paint an empty tree, which reads as
            an empty project. File rail, no draft -> hand-off on. Mode-gated like the
            status notice above: see `treeNotice`. */}
        {treeNotice && (
          <div className="px-2 pt-1.5 shrink-0 flex items-center gap-2">
            <ErrorNotice
              variant="inline"
              // Names the TREE, and the same way FolderPanel's root notice names it: this is one
              // failed `['project-tree']` read, so two surfaces must not call it two things --
              // the shared cause map picks the copy on both.
              // The shared policy names Refresh only for a read that can answer differently. A
              // refusal or missing root states only the permanent cause, while the icon button
              // remains available after the user repairs that cause outside the app.
              message={failureMessage(t, TREE_FAILURE_KEYS, treeCause)}
              // The read's OWN report first: this is a bounded read, and every bounded read
              // journals the same message, so a message match could hand off another read's entry.
              report={reportForError(treeErr)}
              askAgent
            />
          </div>
        )}
        {(uploadProgress || uploadSuccess) && (
          <div className="px-2 pt-1.5 shrink-0 flex flex-col gap-1.5">
            <StatusNotice tone="info" message={uploadProgress} testId="file-browser-rail-upload-progress" />
            <StatusNotice
              tone="info"
              message={uploadSuccess}
              onDismiss={dismissSuccess}
              testId="file-browser-rail-upload-success"
            />
          </div>
        )}
        {/* Files held back before upload for their size: nothing was sent, so
            a status hint, not an error. */}
        {uploadOversize && (
          <div className="px-2 pt-1.5 shrink-0">
            <StatusNotice
              message={uploadOversize.message}
              onDismiss={dismissOversize}
              testId="file-browser-rail-upload-too-large"
              footer={uploadOversize.anyway ? <UploadAnywayButton onClick={uploadAnyway} testId="file-browser-rail-upload-anyway" /> : undefined}
            />
          </div>
        )}
        {/* Files rail, no draft to lose on hand-off: the tree itself holds no
            unsaved input, so askAgent is safe to leave on. */}
        {uploadError && (
          <div className="px-2 pt-1.5 shrink-0">
            <ErrorNotice
              variant="inline"
              message={uploadError}
              askAgent
              onDismiss={dismissError}
              testId="file-browser-rail-upload-error"
            />
          </div>
        )}
        <div className="flex-1 min-h-0 flex flex-col py-1.5 pl-1">
          {contentMode ? (
            <ContentResults
              query={query}
              projectDir={projectDir}
              active={active}
              // A text hit carries the line it matched on. A document hit has no
              // navigable position (line 0), and passing 0 would ask for a line
              // that does not exist, so the file simply opens at its start.
              onOpen={hit => {
                const line = hit.line > 0 ? hit.line : undefined
                onFileOpen(hit.file, false, line !== undefined ? { line } : undefined)
              }}
            />
          ) : treeNotice && !treeData ? (
            // Nothing has loaded yet, so the tree could only show its Suspense/loading
            // skeleton shimmering under a notice that says the read failed -- two claims
            // about one read. The notice speaks for the body alone. Once rows exist they
            // stay: react-query keeps the last listing through a failed refetch (a poll, a
            // window focus, the header Refresh), so the tree the user is browsing stays
            // usable under the notice instead of vanishing until a Refresh succeeds. The
            // header Refresh refetches the same key, and a success clears `treeError`.
            null
          ) : (
            <>
              {nameSearch && (
                <NameSearchResults
                  query={query}
                  projectRoot={projectRoot}
                  active={active}
                  treeRows={{ paths: treeData?.paths ?? [] }}
                  onOpenFile={abs => onFileOpen(abs, false)}
                  onRevealFolder={rel => {
                    setQuery('')
                    setReveal(prev => ({ path: rel, nonce: (prev?.nonce ?? 0) + 1 }))
                  }}
                />
              )}
              {/* Kept mounted behind the search: its model holds the folders the
                  user expanded and the folder listings it loaded past the cap. */}
              <div className={cn('flex-1 min-h-0 flex flex-col', nameSearch && 'hidden')}>
                <PierreWorkspaceTree
                  mode={changedMode ? 'changed' : 'all'}
                  projectDir={projectDir}
                  persistExpansion
                  onFileOpen={(abs) => onFileOpen(abs, changedMode)}
                  onAddToContext={onAddToContext}
                  onUploadRequest={pickAndUpload}
                  onNewFileRequest={setNewFileDir}
                  searchQuery={nameSearch ? null : query || null}
                  selectedPath={selectedPath ?? null}
                  onOpenFolder={onOpenFolder ? folder => onOpenFolder(`${projectRoot}/${folder}`) : undefined}
                  reveal={reveal}
                  onRevealed={() => setReveal(null)}
                  active={active}
                />
              </div>
            </>
          )}
        </div>
      </div>
      {fileInput}
      {newFileDir !== null && (
        <NewFileDialog
          folder={folderLabel(newFileDir)}
          onCreate={name => createFile(newFileDir, name)}
          onCreated={path => {
            setNewFileDir(null)
            // A requested line opens the source editor, so a new markdown file
            // is ready to type into rather than an empty preview.
            onFileOpen(path, false, { line: 1 })
          }}
          onClose={() => setNewFileDir(null)}
        />
      )}
    </>
  )
}
