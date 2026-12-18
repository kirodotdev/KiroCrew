/** The sidebar search's folder scope: "Search in this folder" on a folder's menu
 *  narrows the session search to that folder and every folder nested under it. */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { FilterChip } from '../../components/SearchFilterBar'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { collectFolderSubtreeIds, folderNameText } from '../../utils/folderTree'
import type { ChatFolder } from '../../types'
import type { SessionSearchScan } from './search'

/** The id of the sidebar's search field, which choosing a scope focuses. One
 *  sidebar search field is mounted at a time. */
export const SIDEBAR_SEARCH_INPUT_ID = 'chat-sidebar-search-input'

/** The id of the scope chip under the sidebar's search field, which the field
 *  names as its description while a scope is set. */
export const SIDEBAR_SEARCH_SCOPE_CHIP_ID = 'chat-sidebar-search-scope'

/** The id of the scope chip in the Older Sessions pane. */
export const HISTORY_SEARCH_SCOPE_CHIP_ID = 'history-search-scope'

/** The scope as chosen: the folder id, before the folder list has been read. */
export interface SearchScopeState {
  /** The folder the search is scoped to, or null for the whole list. */
  folderId: string | null
  /** Scope the search to *folderId* and focus the search field. */
  scopeTo: (folderId: string) => void
  clear: () => void
}

export interface SearchScope extends SearchScopeState {
  /** The scoped folder, or null with no scope. */
  folder: ChatFolder | null
  /** That folder and every folder under it, or null with no scope. */
  ids: ReadonlySet<string> | null
}

/**
 * The scope's state. Kept for this sidebar only, never persisted: a scope is a
 * question asked now. Separate from {@link useSearchScope} because the searches
 * that send it are set up before the folder list is read.
 */
export function useSearchScopeState(): SearchScopeState {
  const [folderId, setFolderId] = useState<string | null>(null)
  const [focusRequest, setFocusRequest] = useState(0)
  const scopeTo = useCallback((id: string) => {
    setFolderId(id)
    setFocusRequest(n => n + 1)
  }, [])
  const clear = useCallback(() => setFolderId(null), [])
  // After the menu that chose the scope has closed, so its own focus restore does
  // not land after this one.
  useEffect(() => {
    if (focusRequest === 0) return
    const frame = requestAnimationFrame(() => document.getElementById(SIDEBAR_SEARCH_INPUT_ID)?.focus())
    return () => cancelAnimationFrame(frame)
  }, [focusRequest])
  return useMemo(() => ({ folderId, scopeTo, clear }), [folderId, scopeTo, clear])
}

/**
 * The scope resolved against *folders*. Once the folder list has answered
 * (*settled*), a scope whose folder is gone is dropped, so the search never stays
 * narrowed to a folder nobody can see.
 */
export function useSearchScope(state: SearchScopeState, folders: readonly ChatFolder[], settled: boolean): SearchScope {
  const { folderId, clear } = state
  const folder = useMemo(
    () => (folderId ? folders.find(f => f.id === folderId) ?? null : null),
    [folderId, folders],
  )
  const ids = useMemo(
    () => (folder ? collectFolderSubtreeIds(folders, folder.id) : null),
    [folder, folders],
  )
  useEffect(() => {
    if (folderId && settled && !folder) clear()
  }, [folderId, settled, folder, clear])
  return useMemo(() => ({ ...state, folder, ids }), [state, folder, ids])
}

/** The sidebar search field's placeholder: it names the folder while scoped. */
export function sessionSearchPlaceholder(scope: SearchScope): string {
  return scope.folder
    ? i18nT('pages.chatSidebar.search_in_folder_placeholder', { folder: folderNameText(scope.folder) })
    : i18nT('pages.chatSidebar.search_sessions')
}

/** The Older Sessions field's placeholder: it names the folder while scoped. */
export function historySearchPlaceholder(scope: SearchScope): string {
  return scope.folder
    ? i18nT('pages.chatSidebar.search_in_folder_placeholder', { folder: folderNameText(scope.folder) })
    : i18nT('pages.chatSidebar.search_older_sessions')
}

/** "No sessions match", naming the folder while the search is scoped. */
export function noSessionsMatchText(scope: SearchScope): string {
  return scope.folder
    ? i18nT('pages.chatSidebar.no_sessions_in_folder_match', { folder: folderNameText(scope.folder) })
    : i18nT('pages.chatSidebar.no_sessions_match')
}

/** The scan-window note, naming the folder while the search is scoped. A scoped
 *  search is never federated, so it has no "on this machine" variant. */
export function searchScanNoteText(scope: SearchScope, scan: SessionSearchScan): string {
  const counts = { searched: fmtNumber(scan.searched), total: fmtNumber(scan.total) }
  if (scope.folder) {
    return i18nT('pages.chatSidebar.search_scan_cut_short_folder', { ...counts, folder: folderNameText(scope.folder) })
  }
  return scan.local
    ? i18nT('pages.chatSidebar.search_scan_cut_short_local', counts)
    : i18nT('pages.chatSidebar.search_scan_cut_short', counts)
}

/** The removable chip naming the scope, in its own row under a search field. */
export function SearchScopeChip({ scope, id, testId = 'search-scope-chip' }: {
  readonly scope: SearchScope
  /** The id a search field names in its `aria-describedby`. */
  readonly id: string
  readonly testId?: string
}) {
  if (!scope.folder) return null
  const folder = folderNameText(scope.folder)
  return (
    <div className="px-3 pb-1" id={id}>
      <FilterChip
        aggregate
        testId={testId}
        label={i18nT('pages.chatSidebar.search_scope_chip', { folder })}
        clearLabel={i18nT('pages.chatSidebar.clear_search_scope', { folder })}
        onClear={scope.clear}
      />
    </div>
  )
}
