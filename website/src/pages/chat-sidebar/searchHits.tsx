/** What a session row shows while the sidebar search is active: the server's
 *  match-centred snippet in place of the last message, and the folder the row is
 *  filed in. Plus the line above the results (count, clear filters, failure and
 *  scan-window notes). */
import { createContext, useContext, type ReactNode } from 'react'
import { ChevronRight } from 'lucide-react'
import { Highlighted } from '../../components/commandPalette/Highlighted'
import ErrorNotice from '../../components/ErrorNotice'
import FolderGlyph from '../../components/FolderGlyph'
import { ROW_STATUS_CLS } from '../../components/listShell'
import { includesFolded, snippetIndices, substringIndices } from '../../utils/fuzzyMatch'
import { collectFolderSubtreeIds, folderNameText, orderFoldersWithPaths, type FolderSortMode } from '../../utils/folderTree'
import { highlightText } from '../../utils/highlightText'
import type { ChatFolder } from '../../types'
import { i18nT } from '../../i18n/t'
import { cardLineClass, useSessionCardLines } from './cardLines'
import { isPeerRow } from './rowIdentity'
import type { SessionSearchScan, SessionSemanticCoverage } from './search'
import { searchScanNoteText, type SearchScope } from './searchScope'
import type { Slot } from './types'

/** The active search, as a row reads it. Provided only while the search lane is
 *  drawn; `null` everywhere else, so a row outside a search renders exactly as
 *  before. */
export interface SidebarSearchView {
  query: string
  /** The server's snippet for this row's hit, or undefined (no hit, a title-only
   *  hit, or a peer row, whose key is not a local key). Never built client-side. */
  snippetOf: (slot: Slot) => string | undefined
  /** The spans of that snippet the query matched, when the gateway sent them. */
  marksOf: (slot: Slot) => ReadonlyArray<readonly [number, number]> | undefined
  /** Whether this row's hit was found by meaning, so its snippet is the matched
   *  passage, need not hold the query's words, and is drawn without a highlight. */
  isRelated: (slot: Slot) => boolean
  /** The row's folder, as its path, or undefined when it is not filed. */
  folderLabelOf: (slot: Slot) => string | undefined
}

export const SidebarSearchContext = createContext<SidebarSearchView | null>(null)

/** Build the view from one search reply's snippets and the folder paths. */
export function makeSidebarSearchView(
  query: string,
  snippets: ReadonlyMap<string, string> | undefined,
  folderOf: Readonly<Record<string, string>>,
  folderPaths: ReadonlyMap<string, string>,
  marks?: ReadonlyMap<string, ReadonlyArray<readonly [number, number]>>,
  related?: ReadonlySet<string>,
): SidebarSearchView {
  return {
    query: query.trim(),
    snippetOf: slot => (isPeerRow(slot) ? undefined : snippets?.get(slot.key)),
    marksOf: slot => (isPeerRow(slot) ? undefined : marks?.get(slot.key)),
    isRelated: slot => !isPeerRow(slot) && !!related?.has(slot.key),
    folderLabelOf: slot => {
      if (isPeerRow(slot)) return undefined
      const id = folderOf[slot.key]
      return id ? folderPaths.get(id) : undefined
    },
  }
}

/**
 * The row's tail line during a search. With no search, or no snippet for this row,
 * it is `tail` unchanged. With a snippet it replaces the last-message `preview`,
 * keeping the unread dot. Any other tail -- an owed approval, a running turn, a crew
 * summary -- wins the line and the snippet is not drawn: a row keeps ONE status
 * line, so its height does not change with its state.
 */
export function SearchHitTail({ slot, tail, preview, dot }: {
  slot: Slot
  tail: ReactNode
  preview: ReactNode
  dot: ReactNode
}) {
  const search = useContext(SidebarSearchContext)
  const lines = useSessionCardLines()
  const snippet = search?.snippetOf(slot)
  if (!search || !snippet || tail !== preview) return <>{tail}</>
  const related = search.isRelated(slot)
  return (
    <div className={`${ROW_STATUS_CLS} text-muted flex items-center gap-1.5 min-w-0${lines.preview > 1 ? ' !items-start' : ''}`}>
      {dot}
      {related && <RelatedLabel />}
      <span className={`${cardLineClass(lines.preview)} min-w-0`} data-session-search-snippet>
        {/* A meaning row's passage need not hold the query, so a highlight would
            mark stray letters; it is drawn plain. */}
        {related ? snippet : <Highlighted text={snippet} indices={snippetIndices(search.query, snippet, search.marksOf(slot))} />}
      </span>
    </div>
  )
}

/** The "Related" chip on a row the search found by meaning rather than by the
 *  words typed (RFC session semantic search 8.2). Text, so it reads the same in a
 *  screen reader and with no colour. *passage*, the matched text, joins the hint in
 *  its tooltip where the row has no line to show it on, and is read out after the
 *  label, since a tooltip on a span no one can focus reaches no screen reader. */
export function RelatedLabel({ passage }: { passage?: string } = {}) {
  const hint = i18nT('pages.chatSidebar.search_related_hint')
  return (
    <span
      className="shrink-0 inline-flex items-center rounded px-1 text-[10px] font-medium text-muted bg-bg-hover"
      title={passage ? `${hint}\n${passage}` : hint}
      data-testid="session-search-related"
    >
      {i18nT('pages.chatSidebar.search_related')}
      {passage && <span className="sr-only" data-testid="session-search-related-passage">{`: ${passage}`}</span>}
    </span>
  )
}

/** "Meaning search is still indexing some sessions.", while the meaning index
 *  behind a search is still being built, so a missing hit can still arrive. */
export function SemanticCoverageNote({ semantic, className, testId }: {
  semantic: SessionSemanticCoverage | null
  className?: string
  testId: string
}) {
  if (!semantic) return null
  return (
    <div className={className} data-testid={testId}>
      {i18nT('pages.chatSidebar.search_meaning_indexing')}
    </div>
  )
}

/** The folder a search row is filed in, as a small label beside its time. The
 *  query is highlighted in it, which is how a row found by its folder's NAME says so.
 *
 *  It is the one shrinkable item in the row's trailing meta group (see
 *  {@link RowTrailingMeta}). */
export function SearchFolderLabel({ slot }: { slot: Slot }) {
  const search = useContext(SidebarSearchContext)
  const label = search?.folderLabelOf(slot)
  if (!search || !label) return null
  return (
    <span className="ml-auto text-muted font-normal truncate min-w-0 max-w-[10rem]" title={label} data-testid="session-search-folder">
      <Highlighted text={label} indices={substringIndices(search.query, label)} />
    </span>
  )
}

/** The row's trailing meta group (time, markers): always the `shrink-0` group every
 *  row has drawn, so the time and markers are never squeezed. During a search the
 *  folder label sits IN FRONT of it as its own flex item, taking the `ml-auto` that
 *  pushes the pair to the end. Inside the group the label's nowrap text would set the
 *  group's width and push the time off a narrow row; beside it, the label shrinks
 *  with the row's other truncating text (tags) and the group keeps its floor. */
export function RowTrailingMeta({ slot, children }: { slot: Slot; children: ReactNode }) {
  const search = useContext(SidebarSearchContext)
  const labelled = !!search?.folderLabelOf(slot)
  return (
    <>
      {labelled && <SearchFolderLabel slot={slot} />}
      <span className={`${labelled ? '' : 'ml-auto '}inline-flex items-center gap-1 shrink-0`} data-testid="session-row-trailing-meta">
        {children}
      </span>
    </>
  )
}

/**
 * The folders whose own NAME the query matched, one row each above the session
 * results. The search lane draws no folder blocks, so without these a folder found
 * by name (an empty one especially) would not be on screen at all. The row shows the
 * folder's path with the matched letters marked, and how many of the results sit in
 * its subtree; pressing it leaves the search and reveals the folder in the list.
 */
export function SearchFolderHits({ folders, sortMode, query, matchIds, isFolderHidden, rows, folderOf, onOpen }: {
  folders: readonly ChatFolder[]
  /** The person's folder sort, so these rows read in the order the tree draws. */
  sortMode: FolderSortMode
  query: string
  matchIds: ReadonlySet<string> | null
  isFolderHidden: (f: ChatFolder) => boolean
  rows: readonly Slot[]
  folderOf: (slot: Slot) => string | undefined
  onOpen: (folderId: string) => void
}) {
  const q = query.trim()
  if (!matchIds || !q) return null
  const hits = orderFoldersWithPaths(folders, sortMode).filter(({ folder }) =>
    matchIds.has(folder.id) && !isFolderHidden(folder) && includesFolded(folderNameText(folder), q))
  if (hits.length === 0) return null
  return (
    <div className="px-1 pb-1" data-testid="sidebar-search-folder-hits">
      {hits.map(({ folder, path: rawPath }) => {
        // The walk's safety net can hand back a raw stored name; read it as text.
        const path = typeof rawPath === 'string' ? rawPath : folderNameText(folder)
        const subtree = collectFolderSubtreeIds(folders, folder.id)
        const count = rows.filter(slot => { const id = folderOf(slot); return !!id && subtree.has(id) }).length
        return (
          <button
            key={folder.id}
            type="button"
            // Not `data-folder-row`: that marks the tree's folder header, the one
            // place a reveal may scroll to (./reveal.ts), and this row unmounts as
            // the reveal clears the query.
            data-search-folder-hit={folder.id}
            className="group w-full flex items-center gap-1.5 px-2 py-1 rounded-md text-[13px] text-text text-left bg-transparent border-none cursor-pointer hover:bg-bg-hover min-w-0"
            title={path}
            onClick={() => onOpen(folder.id)}
          >
            <FolderGlyph color={folder.color} icon={folder.icon} size={14} />
            <span className="flex-1 truncate">{highlightText(path, query.trim(), false, -1)}</span>
            {count > 0 && <span className="text-muted text-[11px] shrink-0">{count}</span>}
            {/* Visible, not tooltip-only: a press leaves the search, which nothing
                else on the row says. */}
            <span className="text-muted text-[11px] shrink-0 group-hover:text-text" data-testid="search-folder-hit-action">{i18nT('pages.chatSidebar.show_folder')}</span>
            <ChevronRight size={12} aria-hidden="true" className="text-muted shrink-0 group-hover:text-text" />
          </button>
        )
      })}
    </div>
  )
}

/** The sidebar search request failed: the list shows title matches only. On the
 *  dock rather than in the search lane, because the board keeps its columns during
 *  a search and would otherwise drop content matches with nothing said. A read
 *  failure with only a search query to lose, so the hand-off is on (the Older
 *  Sessions pane says the same thing the same way). */
export function SearchFailedNotice() {
  return (
    <ErrorNotice
      askAgent
      actionPlacement="below"
      className="mx-2 mt-1 shrink-0"
      message={i18nT('pages.chatSidebar.history_search_failed')}
      testId="sidebar-search-failed"
    />
  )
}

/** Says a query was sent and its answer is not back yet. The chosen lane stays on
 *  screen, narrowed locally, until the reply switches it to the search lane; this
 *  line is what tells the reader those rows are not the results. */
export function SearchPendingLine() {
  return (
    <div role="status" className="px-3 pb-1 text-[11px] text-muted select-none" data-testid="sidebar-search-pending">
      {i18nT('components.commandPalette.searching')}
    </div>
  )
}

/** The line above the search results: how many rows matched, a way to drop the
 *  filters that may be hiding more (the query stays), and why the list may be short. */
export function SearchResultsHeader({ count, filtersOn, onClearFilters, failed, scan, scope, semantic = null }: {
  count: number
  filtersOn: boolean
  onClearFilters: () => void
  failed: boolean
  scan: SessionSearchScan | null
  scope: SearchScope
  semantic?: SessionSemanticCoverage | null
}) {
  return (
    <div className="px-3 pt-1 pb-2 text-[11px] text-muted select-none" data-testid="sidebar-search-header">
      {(!failed || filtersOn) && <div role="status" className="flex items-center gap-1.5 min-w-0">
        {/* No count after a failure: the rows are title matches only, and "0 matches"
            above the failure notice reads as "searched and found nothing". */}
        {!failed && <span className="truncate" data-testid="sidebar-search-count">{i18nT('pages.chatSidebar.search_results_count', { count })}</span>}
        {filtersOn && (
          <>
            {!failed && <span aria-hidden>·</span>}
            <button
              type="button"
              className="text-accent hover:underline bg-transparent border-none p-0 cursor-pointer shrink-0"
              onClick={onClearFilters}
              data-testid="sidebar-search-clear-filters"
            >
              {i18nT('pages.chatSidebar.search_clear_filters')}
            </button>
          </>
        )}
      </div>}
      {/* The failure itself is SearchFailedNotice, on the dock, so every lane shows it. */}
      {scan && (
        <div className="mt-1" data-testid="sidebar-search-scan-note">
          {searchScanNoteText(scope, scan)}
        </div>
      )}
      {!failed && <SemanticCoverageNote semantic={semantic} className="mt-1" testId="sidebar-search-semantic-note" />}
    </div>
  )
}
