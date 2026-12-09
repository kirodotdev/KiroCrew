import { useCallback, useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ArrowLeft, ArrowRight, Folder, FolderCode, RotateCw, ExternalLink, ChevronDown, ChevronUp, MoreHorizontal, Search, X } from 'lucide-react'
import DetailPanel from '../../components/DetailPanel'
import { revealOrOpen, useCanReveal, useRevealFailure, useRevealLabel } from '../../components/FilePathMenu'
import { useBranding } from '../../hooks/useBranding'
import { isEmbeddedPane } from '../../lib/embedded'
import { isElectron } from '../../lib/electron'
import { REMOTE_EDITORS, remoteEditorUrl } from '../../utils/remoteEditorUrl'
import ErrorNotice from '../../components/ErrorNotice'
import { IconButton } from '../../components/ui'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from '../../components/ui/dropdown-menu'
import TruncatedText from '../../components/TruncatedText'
import { pushNav, type NavState } from '../../components/WebPreviewPanel'
import { useGatewayPlatform } from '../../hooks/useGatewayPlatform'
import { api } from '../../api/client'
import { fileIcon, colorForExt } from '../../utils/fileIcons'
import { useFileMenuItems } from '../../apps/fileMenuContributions'
import FileRowMenu, { fileRowMenuHasRows, type FileRowMenuAnchor, type FileRowMenuNode } from '../../components/FileRowMenu'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { HOVER_NONE_ACTIONS_ROW_CLS } from '../../utils/touchActions'
import { reportForError } from '../../utils/errorReport'
import {
  failureMessage,
  LISTING_FAILURE_KEYS,
  namingRefresh,
  RETRYABLE_SEARCH_CAUSES,
  SEARCH_FAILURE_KEYS,
  searchErrorCause,
  TREE_FAILURE_KEYS,
  type SearchErrorCause,
} from '../../lib/searchErrorCause'
import { PierreWorkspaceTree } from '../../pierre/tree'
import { treeIsPartial } from '../../pierre/treeFolderListings'
import { useTreeState, useTreeQuery } from './FileBrowserRail'
import { pathBasename, stripTrailingSeparators } from '../../utils/pathBasename'
import { mergeTreeMatches } from '../../lib/treeSearchMatches'

/** Last path segment, trailing slashes ignored. */
function basename(p: string): string {
  return pathBasename(stripTrailingSeparators(p)) || p
}

/**
 * This surface's copy for each cause the shared classifier can report. Its nouns name THIS
 * folder rather than the project because the panel searches the folder tab's own cwd, while
 * `FilePickerMenu` searches the chat's project root -- the wording split is intentional.
 */

/**
 * Whether two absolute paths name the SAME directory.
 *
 * The rule is deliberately narrow: normalize ONLY what the filesystem itself
 * cannot distinguish. This gate decides which directory's tree the tab renders,
 * so the two error directions are not symmetric -- a false negative merely keeps
 * today's one-level listing, while a false positive renders ANOTHER directory's
 * tree under this tab's name and opens files from it. So:
 *
 * - A trailing slash never distinguishes a directory. Always ignored.
 * - Separator flavour is folded ONLY on a Windows gateway, where `\` and `/` are
 *   the same separator and a backslash cannot appear in a filename at all -- so
 *   folding it there can never alias two real directories. On POSIX a backslash
 *   IS an ordinary filename character, and folding it would make the real
 *   directory `/srv/a\b` compare equal to the different real directory
 *   `/srv/a/b`.
 * - Case is NEVER folded, on either platform. Windows is case-insensitive only
 *   by default: NTFS carries a per-directory case-sensitivity flag (set by WSL
 *   and by `fsutil file setCaseSensitiveInfo`), so two sibling directories
 *   differing only in case can both exist there. Folding case would alias them.
 *   Nothing produces a case-differing spelling of one directory here anyway --
 *   `projectDir` is the slot's server-resolved project and the tab path comes
 *   from a backend-confirmed listing, so both spellings originate from the same
 *   filesystem.
 *
 * The platform is the GATEWAY's, not the browser's: the filesystem that decides
 * what counts as one directory is the one the gateway serves.
 *
 * Deliberately string-only: this gate chooses which component renders, so it
 * must not depend on a request.
 */
function samePath(a: string | null | undefined, b: string | null | undefined, windowsGateway: boolean): boolean {
  if (!a || !b) return false
  const norm = (p: string) => (windowsGateway ? p.replace(/\\/g, '/') : p).replace(/\/+$/, '')
  return norm(a) === norm(b)
}


/** The backend ignores a shorter query (`api_file_search` returns an empty result
 *  set under 2 characters), so dispatching one spends a walk that cannot match. */
const MIN_QUERY_LEN = 2

/** Mirrors the DEFAULT `max_results` in `dashboard/handlers/files.py`, which
 *  truncates BEFORE responding. The first page always uses this size; expansion
 *  is an explicit user action on the notice below the list. If the server's
 *  default ever rises, a full page simply stops carrying the note rather than
 *  stating a wrong total. */
const SEARCH_RESULT_CAP = 15

/** Mirrors `_SEARCH_LIMIT_CEILING` in `dashboard/handlers/files.py` — the hard
 *  server-side clamp on the `limit` param. At this tier the notice renders as
 *  plain text again: a button that cannot fetch more would recreate the inert
 *  affordance this control replaces. */
const SEARCH_RESULT_LIMIT_MAX = 60

/** Idle gap before a keystroke becomes a request. The search walks a real
 *  directory tree server-side, so per-keystroke dispatch would queue walks for
 *  prefixes the user has already typed past. */
const SEARCH_DEBOUNCE_MS = 200

/** Back/Forward: the header's 26px icon-button look, dimmed and hover-free while inert. */
const NAV_BUTTON_CLASS = 'flex items-center justify-center w-[26px] h-[26px] p-0 rounded-md aria-disabled:opacity-40 aria-disabled:cursor-default aria-disabled:hover:bg-transparent aria-disabled:hover:text-muted'

/**
 * Directory listing as a side-panel tab body.
 *
 * Exists because a markdown path chip pointing at a directory used to open the
 * file viewer and report "file not found" — the path was real, it just wasn't a
 * file. A directory now gets an affordance that matches what it is.
 *
 * TWO BODIES, one tab. When the tab is rooted at the CURRENT CHAT's project
 * directory it renders the shared `PierreWorkspaceTree` — the same expandable
 * workspace tree the Files rail uses — so descending into a subdirectory expands
 * it in place, several branches can stay open at once, and the tab keeps naming
 * the project. Every other path keeps the one-level listing below, because
 * `/api/project/tree` deliberately answers only for server-known project roots
 * (403 `unknown_project_dir` otherwise) and a directory chip can point anywhere
 * on the gateway's filesystem. `useTreeState` decides availability off the tree
 * component's OWN query key, so the probe costs no extra request, and an error
 * there falls back to the listing rather than showing a dead panel.
 *
 * Navigation in listing mode is INTERNAL to the tab: clicking a subdirectory
 * re-targets this panel rather than spawning a tab per directory. `onPathChange`
 * lifts the new path back to the tab record so the strip label follows along. In
 * tree mode nothing re-targets while browsing descendants, so `onPathChange`
 * fires only for the parent row — which leaves the project root, and therefore
 * leaves tree mode, on purpose. Back and Forward in the header step through the
 * folders this tab has shown, in memory only.
 *
 * Clicking a file hands off to `onFileOpen` in both modes, which opens a normal
 * file tab.
 *
 * Search is RECURSIVE and files-only in listing mode, which is why it is a second
 * request rather than a filter over `browseFiles`: that endpoint returns ONE
 * directory level, so filtering it client-side could only ever match what is
 * already on screen. `/api/file-search?project=<cwd>&kinds=files` walks the
 * subtree under its own scan budget and re-applies the sensitive-path refusal per
 * hit. In tree mode the same input feeds the tree's own search session instead:
 * the tree then holds the whole path set, so filtering is local and instant and
 * a second endpoint would be redundant. A TRUNCATED tree does not hold every
 * path -- the server capped its rows -- so for one the query takes the
 * recursive search too, and its matches stand in for the tree until the query
 * is cleared (see `treeFiltersLocally`).
 */
export default function FolderPanel({ path, projectDir, onClose, onFileOpen, onAddToContext, onPathChange }: {
  path: string
  /** The current chat's project directory, when it has one. Only used to decide
   *  whether this tab is the project root — never as the path to render. */
  projectDir?: string
  onClose: () => void
  onFileOpen?: (p: string) => void
  /** Right-click "Add to chat" on a row, forwarded to the composer host.
   *  Passed through so the tree here is not a weaker copy of the SAME tree in the
   *  Files rail — a row that offers the action in one surface and not the other is
   *  the divergence a second render site invites. The listing rows open the same
   *  `FileRowMenu` the tree does (#43258), so it reaches both bodies. */
  onAddToContext?: (absPath: string, kind: 'file' | 'dir') => void
  onPathChange?: (p: string) => void
}) {
  const { t } = useTranslation()
  // Still read for `atProjectRoot`'s case-sensitivity flag below; the reveal
  // label it used to spell out now comes from the shared `useRevealLabel`.
  const gatewayPlatform = useGatewayPlatform()
  const [nav, setNav] = useState<NavState>(() => ({ stack: [path], index: 0 }))
  const cwd = nav.stack[nav.index]
  const canBack = nav.index > 0
  const canForward = nav.index < nav.stack.length - 1
  const [query, setQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [searchLimit, setSearchLimit] = useState(SEARCH_RESULT_CAP)

  // Gate on `cwd`, not on `path`: the header names `cwd`, and after the parent
  // row is used this tab is no longer the project root even though its record
  // still carries the path it was opened on until `onPathChange` lands.
  const atProjectRoot = samePath(cwd, projectDir, gatewayPlatform === 'windows')
  // Passing null keeps the hook call unconditional while spending no request for
  // a tab that could not use the tree anyway.
  const treeState = useTreeState(atProjectRoot ? projectDir : null)
  // The failed read's own error, for the tree notice below: its cause picks the copy and its
  // report feeds the hand-off, neither of which the state verdict carries. Same key as the probe
  // above, so this is a second observer on the one request, not a second request.
  const { error: treeErr, data: treeData } = useTreeQuery(atProjectRoot ? projectDir : null)
  const treeMode = atProjectRoot && treeState === 'ready'
  // The tree's own filter can only find what the tree lists, so it stands in for
  // the recursive search only while the payload is whole. A truncated payload
  // (the server capped its rows) sends the query to the search instead, which
  // reaches the whole project.
  const treeFiltersLocally = treeMode && !treeIsPartial(treeData)

  // A different query is a different search: expansion applies to the result set
  // the user was looking at, not to whatever they type next. Also covers
  // navigation and re-targeting, both of which clear the query.
  useEffect(() => { setSearchLimit(SEARCH_RESULT_CAP) }, [debouncedQuery, cwd])

  // Re-sync when the tab is re-targeted from outside (a second chip click on a
  // different directory reuses this tab when the id matches). A query typed for
  // the previous directory must not survive: it would render matches from a tree
  // the header no longer names.
  useEffect(() => { setNav(n => pushNav(n, path)); setQuery(''); setDebouncedQuery('') }, [path])

  // Read by the timer, not captured by it, for the reason `useDebouncedValue`
  // gives: an overtaken timer firing before this effect's cleanup would move the
  // search key off the newer query's in-flight search.
  const latestQueryRef = useRef(query)
  latestQueryRef.current = query
  useEffect(() => {
    const id = setTimeout(() => {
      if (latestQueryRef.current === query) setDebouncedQuery(query.trim())
    }, SEARCH_DEBOUNCE_MS)
    return () => clearTimeout(id)
  }, [query])

  // App-contributed 'folder-row' actions, rendered in each listing row's menu.
  const folderItems = useFileMenuItems('folder-row')
  // A row action's failure (a contributed row's dispatch, a Download). Held here rather
  // than in the row: the menu closes on select, and the row is unmounted the moment the
  // listing re-renders, so neither can host the notice. Cleared on navigation for the
  // reason `useRevealFailure` clears on its subject — a refusal raised for the old
  // directory must not be shown under the new one.
  const [contribError, setContribError] = useState<string | null>(null)
  useEffect(() => { setContribError(null) }, [cwd])

  // The listing row menu: the SAME `FileRowMenu` the Files tab's tree opens on its
  // rows (#43258), so a `/tmp/...` folder a chat chip opened offers Add to chat and
  // Download like the project tree does. In tree mode Pierre owns the open context
  // and the dismissal; here the panel does both. One menu at a time: a second open
  // replaces the first. The anchor object is state so its identity holds across
  // re-renders -- the menu's dismiss and placement effects key on it.
  const [rowMenu, setRowMenu] = useState<{ node: FileRowMenuNode; anchor: FileRowMenuAnchor } | null>(null)
  const openRowMenu = useCallback((node: FileRowMenuNode, anchorElement: HTMLElement, anchorRect: FileRowMenuAnchor['anchorRect'], toggle = false) => {
    setRowMenu(prev => {
      // The row's "..." button toggles, as the kebab it replaces did: a second
      // press on the open row's button closes the menu rather than re-anchoring
      // it. Right-click and the keyboard always (re)open.
      if (toggle && prev && prev.anchor.anchorElement === anchorElement) { anchorElement.focus(); return null }
      return {
        node,
        anchor: {
          anchorElement,
          anchorRect,
          // Closing hands focus back to the row, as Pierre's `restoreFocus` does for
          // the tree: a keyboard user who opened the menu from the row must land
          // where they were, not on <body>.
          close: () => { setRowMenu(null); anchorElement.focus() },
        },
      }
    })
  }, [])
  // A row gets a menu trigger only when its menu would hold a row: a directory
  // on a host with no "Add to chat" (the Members page side panel) and no app
  // rows has nothing to offer, so it keeps the browser's own context menu and
  // no "..." button, as it did before the shared menu (`FolderRowActions`
  // rendered nothing for no items). Otherwise the trigger would open an
  // invisible layer that swallows the next Escape and the next click.
  const rowMenuFor = (node: FileRowMenuNode) =>
    fileRowMenuHasRows(node, { onAddToContext, items: folderItems })
      ? (el: HTMLElement, rect: FileRowMenuAnchor['anchorRect'], toggle?: boolean) => openRowMenu(node, el, rect, toggle)
      : undefined
  // Dismissal, which `FileRowMenu` leaves to its host: Escape through the shared
  // Escape stack at `menu` priority -- the hook's own tier for a menu opened
  // last, above `flyout`, so when the side panel is itself a flyout one press
  // closes the menu and leaves the panel (the same tier `useListKeyboardNav`
  // gives its menus) -- and a pointer down
  // anywhere outside the portaled menu (its root carries the data marker Pierre's
  // own outside-click wash reads, so the two hosts recognise the same surface).
  // A pointer down on the open row's own "..." button is NOT an outside press: it
  // is left to the button's click, which toggles the menu closed (`Row` below),
  // where closing here would let the click reopen it at once. Navigation clears
  // it too, with the error above: a menu for a row of the old directory must not
  // survive into the new one.
  useEffect(() => { setRowMenu(null) }, [cwd])
  useEscapeLayer(!!rowMenu, () => { rowMenu?.anchor.close(); return 'take' }, ESCAPE_PRIORITY.menu)
  useEffect(() => {
    if (!rowMenu) return
    const { close, anchorElement } = rowMenu.anchor
    const onPointer = (e: PointerEvent) => {
      if (!(e.target instanceof Element)) { close(); return }
      if (e.target.closest('[data-file-tree-context-menu-root]')) return
      if (e.target.closest('[data-testid="folder-row-menu"]')?.closest('[role="button"]') === anchorElement) return
      close()
    }
    document.addEventListener('pointerdown', onPointer, true)
    return () => document.removeEventListener('pointerdown', onPointer, true)
  }, [rowMenu])

  const { data, isLoading, isError, error: listErr, refetch, isFetching } = useQuery({
    queryKey: ['browse-files', cwd],
    queryFn: ({ signal }) => api.browseFiles(cwd, signal),
    retry: false,
    staleTime: 5_000,
  })
  const listCause: SearchErrorCause | false = isError ? searchErrorCause(listErr) : false

  // Driven by the DEBOUNCED value, so the listing does not blink away on the
  // first keystroke and back on a backspace. A tree that filters locally (a
  // whole payload) never spends this request; a truncated tree sends the query
  // to the recursive search.
  const searching = !treeFiltersLocally && debouncedQuery.length >= MIN_QUERY_LEN
  // Tree mode shows the tree unless the search has taken over the body. The
  // tree stays MOUNTED while it is hidden behind the matches: its model holds
  // the folders the user expanded, and a remount would collapse them all.
  const showTree = treeMode && !searching
  // The active search page, exactly: the key the search reads and the key
  // Refresh re-runs, so the two cannot drift apart.
  const searchKey = ['folder-file-search', cwd, debouncedQuery, searchLimit] as const
  const {
    data: searchData,
    isFetching: isSearching,
    isPlaceholderData: isSearchPlaceholder,
    isError: isSearchError,
    error: searchError,
  } = useQuery({
    // react-query hands `queryFn` an AbortSignal and aborts it when the key
    // changes, so a superseded search is cancelled rather than raced.
    queryKey: searchKey,
    queryFn: ({ signal }) => api.fileSearch(debouncedQuery, cwd, signal, 'files', searchLimit),
    enabled: searching,
    retry: false,
    staleTime: 5_000,
    // Keep the current rows on screen while a wider (or new) page is fetched:
    // expansion should widen the list in place, not blank it to a spinner.
    placeholderData: (prev) => prev,
  })

  const navigate = (next: string) => {
    setNav(n => pushNav(n, next))
    setQuery('')
    setDebouncedQuery('')
    onPathChange?.(next)
  }
  // Moves the index, then reports outside the updater: StrictMode double-invokes updaters.
  const step = (delta: -1 | 1) => {
    const index = nav.index + delta
    if (index < 0 || index >= nav.stack.length) return
    setNav({ stack: nav.stack, index })
    setQuery('')
    setDebouncedQuery('')
    onPathChange?.(nav.stack[index])
  }

  // One refresh button, two things to refresh. In tree mode the listing is not
  // what is on screen, so refetch the queries the tree actually reads — the SAME
  // keys `PierreWorkspaceTreeImpl` uses, which is why this needs no new endpoint
  // and no plumbing into the tree. `refetchQueries` (not `invalidateQueries`) so
  // the spinner tracks a real round trip.
  const qc = useQueryClient()
  // Brackets EVERY read one press awaits, in either arm: the listing, the active search page, the
  // recoverable tree read, or the tree's own queries. The listing's `isFetching` alone let the
  // spinner stop the moment the one-level listing landed while the bounded search walk pressed
  // alongside it ran on for its whole deadline -- a control reading idle over live work. A flag
  // around the await, not the queries' own fetching states: those also fire for reads this button
  // did not start (each debounced keystroke's search, the Files rail's re-reads of the shared tree
  // key), and an icon that spins for them promises a Refresh nobody pressed.
  const [refreshing, setRefreshing] = useState(false)
  // The SPINNER's state only. Navigation and the first load still show on the listing arm, as
  // they always have -- but so does any listing read this button did not start (a window-focus
  // or invalidation refetch), which is why the press guard below reads `refreshing` alone.
  const refreshBusy = refreshing || (!treeMode && isFetching)
  const refresh = async () => {
    // A press landing inside a PRESS-started batch is a no-op, not a restart: `refetchQueries`
    // cancels and re-runs an in-flight fetch by default, so a second press would throw away the
    // walk already under way -- and the first press's `finally` would then clear the flag under
    // the second's work. Gated on the press's own bracket, never on `refreshBusy`: a background
    // listing read this button did not start can be out for its whole deadline on a wedged
    // gateway, and refusing the press for it left the "Refresh to retry" remedy dead while the
    // icon spun as if the retry were under way.
    if (refreshing) return
    setRefreshing(true)
    try {
      // Refresh is the obvious retry beside a failed search, in either arm, so it has to
      // refetch the search as well as what is behind it -- the ACTIVE (query, limit) key,
      // exactly. A prefix key would also re-run every cached page the user has typed past
      // (each earlier query, each widened limit): N concurrent bounded walks for one press,
      // N-1 of them for rows nobody is looking at.
      const searchRefetch = searching ? [qc.refetchQueries({ queryKey: searchKey, exact: true })] : []
      if (!treeMode) {
        await Promise.all([
          refetch(),
          ...searchRefetch,
          ...(treeState === 'recoverable'
            ? [qc.refetchQueries({ queryKey: ['project-tree', projectDir] })]
            : []),
        ])
        return
      }
      await Promise.all([
        qc.refetchQueries({ queryKey: ['project-tree', projectDir] }),
        qc.refetchQueries({ queryKey: ['git-status', projectDir] }),
        ...searchRefetch,
      ])
    } finally {
      setRefreshing(false)
    }
  }
  // Either arm naming the control has to reveal it: an icon alone leaves a first-time user
  // scanning for a label that is not rendered.
  const namesRefresh = (c: SearchErrorCause | false) => c !== false && RETRYABLE_SEARCH_CAUSES.has(c)
  // The tree arm counts too: `refresh()` re-reads the project tree while its failure is
  // recoverable, so the tree notice names the control as well.
  const treeRecoverable = atProjectRoot && treeState === 'recoverable'
  const refreshIsNamed = namesRefresh(isSearchError ? searchErrorCause(searchError) : false)
    || namesRefresh(listCause)
    || treeRecoverable
  // Reserved for the ENTIRE span the search box holds a searchable query -- the IMMEDIATE query
  // at the same threshold that dispatches a search, not the debounced one and not the in-flight
  // read. That span contains every in-flight search and every moment a failure notice can
  // appear, so the width neither changes per keystroke (an in-flight read toggles on each one)
  // nor jumps under a cursor already reaching for the control when a timeout names it. A tree
  // that filters locally (a whole payload) spends no request, so no query can name Refresh
  // there; a truncated tree's query goes to the search and can.
  const holdsSearchableQuery = !treeFiltersLocally && query.trim().length >= MIN_QUERY_LEN
  // The label's width is held for the whole of any window the USER opened in which a retryable
  // failure can name this control -- a pressed Refresh (`refreshing`, the press's own bracket)
  // and a searchable query -- and for as long as one does name it. Never for a read the user did
  // not ask for: the first mount, a subdirectory click and a background refetch spin the icon
  // (`refreshBusy`) but no cursor is reaching for Refresh during them, so a failure that then
  // names it may take the width as the notice lands. Reserving ahead for every such listing would
  // instead move the header controls on ordinary navigation, where nothing was going to fail.
  const reserveRefreshLabel = refreshing || holdsSearchableQuery || refreshIsNamed
  const dirs = data?.dirs ?? []
  const files = data?.files ?? []
  const isEmpty = dirs.length === 0 && files.length === 0
  // `parent` comes from the backend (os.path.dirname of the resolved path).
  // Suppress the up-row at the filesystem root, where parent === path.
  const parent = data?.parent && data.parent !== data.path ? data.parent : null

  // Defensive `kind` filter: the server already honours `kinds=files`, but a
  // gateway older than that parameter ignores it and would fold directories into
  // a list whose header promises files.

  // Kept on error: a refetch that failed on the same key still holds its last rows, and the
  // notice above them says the search did not land -- better than forcing a retype.
  //
  // A truncated tree's own paths join the server's matches: the server walk has a
  // scan budget of its own and can miss a file the tree lists (`mergeTreeMatches`).
  const searchRoot = searchData?.root || cwd
  const matches = mergeTreeMatches(
    (searchData?.results ?? []).filter(r => r.kind !== 'dir'),
    searchRoot,
    treeMode && searching ? treeData : undefined,
    debouncedQuery,
    searchLimit,
  )
  // While a wider page is in flight, `matches` are placeholder rows from the
  // PREVIOUS tier. `expanding` names that window so the control stays mounted
  // (inert) instead of vanishing mid-fetch, and `shownCount` keeps the notice
  // label describing the rows actually on screen.
  const expanding = isSearching && searchLimit > SEARCH_RESULT_CAP && matches.length < searchLimit
  const shownCount = expanding ? Math.min(matches.length, searchLimit) : searchLimit

  // Name the real application where the gateway HAS one, and fall back to the
  // generic term for Linux and for a platform we could not read. The platform is
  // the GATEWAY's because `/api/reveal` shells out there, and the wording holds for
  // a directory as well as a file — this button reveals `cwd` itself. Shared with
  // every other file-location surface via useRevealLabel.
  const revealLabel = useRevealLabel()
  // A failed reveal renders above the search box; askAgent on — the only
  // editable field is a transient search string, not a durable draft.
  const reveal = useRevealFailure(cwd)
  // `/api/reveal` shells out on the gateway, so revealing `cwd` only makes sense
  // when the browser is on that same machine and the machine can open a file
  // manager. Anywhere else the click could only copy the path, so the menu item is
  // hidden by the same gate every other file-location surface applies.
  const canReveal = useCanReveal()
  // "Open in <editor>": this folder as a workspace in the viewer's own editor over
  // the viewer's own SSH, once Settings → Display → Remote editor names an editor
  // and a host. The folder link carries no `:line` suffix, which is what makes the
  // editor open it as a folder (see remoteEditorUrl). Not gated on `directLocal`,
  // which reads true through an `ssh -L` forward.
  const { remoteEditor, remoteEditorHost } = useBranding()
  const remoteEditorHref = remoteEditorUrl(remoteEditor, remoteEditorHost, cwd, 'dir')
  const remoteEditorLabel = remoteEditorHref
    ? t('components.markdownPanel.open_in_remote_editor', { editor: REMOTE_EDITORS[remoteEditor] })
    : ''

  return (
    <DetailPanel
      embedded
      noPadding
      title={basename(cwd)}
      onClose={onClose}
      customHeader={
        <div className="flex items-center gap-2 h-[38px] px-3 shrink-0 border-b border-border">
          {/* Inert via `aria-disabled` and the guard in `step`, not `disabled`: see Refresh below. */}
          <span className="flex items-center gap-0.5 shrink-0">
            <IconButton
              onClick={() => step(-1)}
              aria-disabled={!canBack}
              className={NAV_BUTTON_CLASS}
              title={t('pages.chat.folderPanel.back')}
              aria-label={t('pages.chat.folderPanel.back')}
            >
              <ArrowLeft size={14} />
            </IconButton>
            <IconButton
              onClick={() => step(1)}
              aria-disabled={!canForward}
              className={NAV_BUTTON_CLASS}
              title={t('pages.chat.folderPanel.forward')}
              aria-label={t('pages.chat.folderPanel.forward')}
            >
              <ArrowRight size={14} />
            </IconButton>
          </span>
          <Folder size={14} className="shrink-0 text-muted" />
          <TruncatedText full={cwd} className="text-[12px] text-text-strong">{basename(cwd)}</TruncatedText>
          <span className="flex-1" />
          <button
            onClick={refresh}
            // Inert-but-focusable while busy, like the expand control below: `aria-disabled` plus
            // the in-handler guard, NOT `disabled`, which blurs the focused element in real
            // browsers. Reads the same flag as the guard: the icon may spin for a listing read the
            // press did not start, but "inert" is a promise about the press, and that press goes
            // through.
            aria-disabled={refreshing}
            className={`flex items-center justify-center h-[26px] rounded-md cursor-pointer transition-colors text-muted hover:text-text hover:bg-bg-hover bg-transparent border-none aria-disabled:cursor-default ${
              reserveRefreshLabel ? 'gap-1 px-1.5' : 'w-[26px]'
            }`}
            // While inert the name says why, keyed on the same flag as `aria-disabled`: a
            // listing read the press did not start leaves the control live and its name plain.
            title={refreshing ? t('pages.chat.folderPanel.refreshing') : t('pages.chat.folderPanel.refresh')}
            aria-label={refreshing ? t('pages.chat.folderPanel.refreshing') : t('pages.chat.folderPanel.refresh')}
          >
            <RotateCw size={14} className={refreshBusy ? 'animate-spin' : undefined} />
            {/* Laid out before it is needed, never animated: a 26px→auto morph cannot transition,
                so the growth is spent while the read is still in flight. */}
            {reserveRefreshLabel && (
              <span
                aria-hidden
                className={`text-[11px] leading-none ${refreshIsNamed ? '' : 'invisible'}`}
              >
                {t('pages.chat.folderPanel.refresh')}
              </span>
            )}
          </button>
          {/* Refresh stays in the row; the rarer folder-level actions share one overflow
              trigger so the row holds at most two buttons. Rendered only when it has an item. */}
          {(canReveal || remoteEditorHref) && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button
                  className="flex items-center justify-center w-[26px] h-[26px] rounded-md cursor-pointer transition-colors text-muted hover:text-text hover:bg-bg-hover bg-transparent border-none"
                  title={t('pages.chatPage.more_actions')}
                  aria-label={t('pages.chatPage.more_actions')}
                  data-testid="folder-panel-more"
                >
                  <MoreHorizontal size={14} />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="min-w-[190px]">
                {canReveal && (
                  <DropdownMenuItem onSelect={() => { void revealOrOpen(cwd, 'reveal', reveal) }}>
                    <ExternalLink size={13} className="shrink-0 text-muted" />
                    <span>{revealLabel}</span>
                  </DropdownMenuItem>
                )}
                {/* The desktop app refuses an in-window navigation to an editor scheme, so
                    there the link opens as a new window, which the desktop app confirms. */}
                {remoteEditorHref && (
                  <DropdownMenuItem asChild>
                    <a
                      href={remoteEditorHref}
                      target={isElectron || isEmbeddedPane() ? '_blank' : undefined}
                      data-testid="folder-panel-remote-editor"
                    >
                      <FolderCode size={13} className="shrink-0 text-muted" />
                      <span>{remoteEditorLabel}</span>
                    </a>
                  </DropdownMenuItem>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
      }
    >
      {reveal.error && (
        <div className="mx-2 mt-1.5">
          <ErrorNotice variant="inline" className="whitespace-normal" message={reveal.error} report={reveal.report} askAgent onDismiss={reveal.clear} testId="folder-panel-reveal-error" />
        </div>
      )}
      {/* A contributed row's endpoint refused or never answered. askAgent on for the
          same reason the reveal notice above gives: the only editable field in this
          panel is a transient search string, not a durable draft. */}
      {contribError && (
        <div className="mx-2 mt-1.5">
          <ErrorNotice variant="inline" className="whitespace-normal" message={contribError} askAgent onDismiss={() => setContribError(null)} testId="folder-panel-contrib-error" />
        </div>
      )}
      <div className="flex items-center gap-1.5 mx-2 mt-1.5 px-2 h-[28px] shrink-0 rounded-md bg-bg border border-border focus-within:border-accent">
        <Search size={12} className="shrink-0 text-muted" />
        <input
          value={query}
          onChange={e => setQuery(e.target.value)}
          onKeyDown={e => { if (e.key === 'Escape') { e.preventDefault(); setQuery('') } }}
          placeholder={t('pages.chat.folderPanel.search_files')}
          aria-label={t('pages.chat.folderPanel.search_files')}
          spellCheck={false}
          autoComplete="off"
          className="min-w-0 flex-1 bg-transparent border-none outline-hidden text-[12px] text-text placeholder:text-muted"
        />
        {treeFiltersLocally && query && (
          // The same box does two different things in the two bodies: a recursive
          // request that returns a flat "Matches" list, or a filter over the tree
          // already on screen. Listing mode says "includes subfolders" above its
          // results; tree mode has no such header, so the row itself says it --
          // reusing that exact string rather than adding a key that would need
          // thirteen catalogs to explain the same fact.
          <span className="min-w-0 max-w-[45%] truncate text-[10px] text-muted/70">
            {t('pages.chat.folderPanel.includes_subfolders')}
          </span>
        )}
        {query && (
          <button
            onClick={() => setQuery('')}
            className="flex items-center justify-center w-[18px] h-[18px] rounded cursor-pointer text-muted hover:text-text bg-transparent border-none"
            title={t('pages.chat.folderPanel.clear_search')}
            aria-label={t('pages.chat.folderPanel.clear_search')}
          >
            <X size={12} />
          </button>
        )}
      </div>
      <div className={showTree ? 'flex-1 min-h-0 flex flex-col py-1.5' : 'flex-1 overflow-y-auto px-2 py-1.5'}>
        <TruncatedText full={cwd} className={`block shrink-0 text-[10.5px] text-muted/80 font-mono pb-1.5 ${showTree ? 'px-3' : 'px-2'}`} />
        {treeMode && (
          // `hidden` while the matches stand in for a truncated tree, never
          // unmounted: the expansion lives in the mounted tree's model.
          <div className="contents" hidden={searching}>
            {/* Kept in tree mode so the tab can still step OUT of the project —
                the one navigation the tree cannot express, since the endpoint
                answers for project roots only. Taking it leaves the project
                root, which is what drops this tab back to the listing. */}
            {parent && (
              <div className="shrink-0 px-2 pb-1">
                <Row
                  icon={<ChevronUp size={14} className="shrink-0 text-muted" />}
                  label={t('pages.chat.folderPanel.parent_folder')}
                  title={parent}
                  onActivate={() => navigate(parent)}
                />
              </div>
            )}
            <div className="flex-1 min-h-0 flex flex-col pl-1">
              <PierreWorkspaceTree
                projectDir={projectDir ?? ''}
                onFileOpen={onFileOpen}
                onAddToContext={onAddToContext}
                searchQuery={treeFiltersLocally ? query || null : null}
              />
            </div>
          </div>
        )}
        {searching ? (
          <>
            {treeMode && (
              // The same box narrows the tree in place on a whole tree; here the
              // tree is capped, so its results replace it. Say so where they land.
              <div className="px-2 pb-1.5 text-[11px] text-muted" data-testid="folder-search-beyond-tree">
                {t('pages.chat.folderPanel.search_beyond_tree')}
              </div>
            )}
            <div className="flex items-center gap-1.5 px-2 pb-1 text-[10px] uppercase tracking-[.06em] text-muted">
              <span>{t('pages.chat.folderPanel.matches')}</span>
              <span className="normal-case tracking-normal text-muted/70">
                {t('pages.chat.folderPanel.includes_subfolders')}
              </span>
            </div>
            {isSearchError && (
              // Read failure; the only editable field is the transient search
              // box, not a durable draft → hand-off on.
              <div className="px-2 py-2">
                <ErrorNotice
                  variant="inline"
                  message={failureMessage(t, SEARCH_FAILURE_KEYS, searchErrorCause(searchError))}
                  report={reportForError(searchError)}
                  askAgent
                />
              </div>
            )}
            {!isSearchError && !isSearching && matches.length === 0 && (
              <div role="status" className="px-2 py-2 text-[12px] text-muted">{t('pages.chat.folderPanel.no_files_match')}</div>
            )}
            {matches.map(m => {
              const Icon = fileIcon(m.path)
              return (
                <Row
                  key={m.path}
                  icon={<Icon size={14} className={`shrink-0 ${colorForExt(m.path)}`} />}
                  label={m.name}
                  sub={m.sub}
                  title={m.path}
                  onActivate={() => onFileOpen?.(m.path)}
                  onMenu={rowMenuFor({ path: m.path, kind: 'file' })}
                />
              )
            })}
            {/* Below the rows, so the listed matches read as results and the status as
                "more may come". Also while this query has no answer of its own yet and rows are already
                listed (the tree's own matches, or the previous query's placeholder):
                the list is about to change, so it is announced rather than changing
                unannounced. Not while a wider page loads: the expand control already
                spins for that. */}
            {!isSearchError && isSearching && (matches.length === 0 || !searchData || (isSearchPlaceholder && !expanding)) && (
              <div role="status" className="px-2 py-2 text-[12px] text-muted">{t('pages.chat.folderPanel.searching')}</div>
            )}
            {(matches.length >= searchLimit || expanding) && (searchLimit < SEARCH_RESULT_LIMIT_MAX || expanding ? (
              // The notice IS the control: clicking "showing first N" is the
              // natural gesture (#5639), so the text itself requests the next
              // tier. Reusing the notice string keeps the accessible name honest
              // and adds zero i18n keys; the chevron is the visual cue that this
              // is an action, not just a status line.
              //
              // While the wider page loads (`expanding`) the button stays
              // MOUNTED and inert-but-focusable: unmounting it mid-fetch would
              // both show an untruncated-looking list (which this panel defines
              // as "no more matches") and drop keyboard focus to <body> on every
              // activation. `aria-disabled` + the in-handler guard — NOT the
              // `disabled` attribute, which blurs the focused element in real
              // browsers and would drop focus anyway. `shownCount` names the
              // tier the visible rows were fetched for, so the label never
              // overstates what is on screen.
              <button
                type="button"
                aria-disabled={expanding}
                onClick={() => { if (!expanding) setSearchLimit(l => Math.min(l * 2, SEARCH_RESULT_LIMIT_MAX)) }}
                className="flex w-full items-center gap-1 text-left px-2 py-1.5 text-[10.5px] text-muted/80 underline decoration-dotted underline-offset-2 hover:text-text transition-colors aria-disabled:opacity-60 aria-disabled:no-underline"
              >
                {expanding
                  ? <RotateCw size={11} className="shrink-0 animate-spin" />
                  : <ChevronDown size={11} className="shrink-0" />}
                {t('pages.chat.folderPanel.showing_first_matches', { shown: shownCount })}
              </button>
            ) : (
              // At the server ceiling a button could not fetch more; plain text
              // avoids recreating the inert affordance this control replaces.
              <div className="px-2 py-1.5 text-[10.5px] text-muted/80">
                {t('pages.chat.folderPanel.showing_first_matches', { shown: shownCount })}
              </div>
            ))}
          </>
        ) : !treeMode && (
          <>
            {parent && (
              <Row
                icon={<ChevronUp size={14} className="shrink-0 text-muted" />}
                label={t('pages.chat.folderPanel.parent_folder')}
                title={parent}
                onActivate={() => navigate(parent)}
              />
            )}
            {treeRecoverable && !isError && (
              // The tree timed out, so this tab fell back to a one-level listing -- name the
              // TREE, or the notice reads as a claim about the listing that just loaded. Named
              // as retryable because `refresh()` re-reads the tree in this arm.
              //
              // Withheld while the listing itself has failed: at the project root both reads hit
              // the same wedged gateway, and stacking this notice above the listing's made ONE
              // outage read as two. The listing's notice is the one kept -- it names its own
              // cause -- and Refresh still re-reads the tree in this arm, so nothing is lost.
              <div className="px-2 py-2 flex items-center gap-2">
                <ErrorNotice
                  variant="inline"
                  message={namingRefresh(t, t(TREE_FAILURE_KEYS[searchErrorCause(treeErr)]))}
                  // The read's own report, as the listing arm below and the rail's tree notice
                  // pass it: the composed line above is not a journal key, so without this the
                  // hand-off carried a sentence that named no endpoint, status or code.
                  report={reportForError(treeErr)}
                  askAgent
                />
              </div>
            )}
            {isLoading && <div className="px-2 py-2 text-[12px] text-muted">{t('pages.chat.folderPanel.loading')}</div>}
            {isError && (
              // List failure in a side panel with nothing unsaved → hand-off on.
              <div className="px-2 py-2 flex items-center gap-2">
                <ErrorNotice
                  variant="inline"
                  message={failureMessage(t, LISTING_FAILURE_KEYS,
                    listCause === false ? 'failed' : listCause)}
                  report={reportForError(listErr)}
                  askAgent
                />
              </div>
            )}
            {/* Silent while the tree notice above is up: the listing that loaded is a FALLBACK
                for a tree that did not, and "Empty folder" stacked under that notice reads as a
                second claim about the same directory. */}
            {!isLoading && !isError && !treeRecoverable && isEmpty && (
              <div className="px-2 py-2 text-[12px] text-muted">{t('pages.chat.folderPanel.empty_folder')}</div>
            )}
            {dirs.map(d => (
              <Row
                key={d.path}
                icon={<Folder size={14} className="shrink-0 text-accent" />}
                label={d.name}
                title={d.path}
                onActivate={() => navigate(d.path)}
                onMenu={rowMenuFor({ path: d.path, kind: 'dir' })}
              />
            ))}
            {files.map(f => {
              const Icon = fileIcon(f.path)
              return (
                <Row
                  key={f.path}
                  icon={<Icon size={14} className={`shrink-0 ${colorForExt(f.path)}`} />}
                  label={f.name}
                  title={f.path}
                  onActivate={() => onFileOpen?.(f.path)}
                  onMenu={rowMenuFor({ path: f.path, kind: 'file' })}
                />
              )
            })}
          </>
        )}
      </div>
      {rowMenu && (
        <FileRowMenu
          node={rowMenu.node}
          anchor={rowMenu.anchor}
          projectRoot={projectDir ?? ''}
          onAddToContext={onAddToContext}
          contrib={{ surface: 'folder-row', items: folderItems }}
          onError={setContribError}
        />
      )}
    </DetailPanel>
  )
}

/** One listing row. Mirrors the Files tab's tree row interaction contract:
 *  clickable, focusable, Enter/Space activates, and the row menu opens the three
 *  ways Pierre's rows open theirs -- right-click, the hover-revealed "..." button,
 *  and Shift+F10 / the ContextMenu key.
 *
 *  `sub` carries a search hit's subfolder. It is right-aligned and truncates from
 *  the START, because the tail of a path is what distinguishes two same-named
 *  files while the head is the part they share. */
function Row({ icon, label, sub, title, onActivate, onMenu }: {
  icon: React.ReactNode
  label: string
  sub?: string
  title: string
  onActivate: () => void
  /** Open the row menu anchored at `rect`, focus returning to `row` on close;
   *  `toggle` (the "..." button) closes it instead when it is already open for
   *  this row. Absent (the parent-folder row) → no trigger, and right-click is
   *  the browser's. */
  onMenu?: (row: HTMLElement, rect: FileRowMenuAnchor['anchorRect'], toggle?: boolean) => void
}) {
  const { t } = useTranslation()
  const rowRef = useRef<HTMLDivElement>(null)
  /** A right-click anchors at the pointer, a zero-width point (the menu then
   *  aligns its left edge there); the button and the keyboard anchor at a rect
   *  with width, which aligns right edges. Same rule the tree's menu applies. */
  const openAt = (rect: FileRowMenuAnchor['anchorRect'], toggle = false) => { if (rowRef.current) onMenu?.(rowRef.current, rect, toggle) }
  const pointRect = (x: number, y: number) => ({ top: y, bottom: y, left: x, right: x, width: 0, height: 0 })
  return (
    <div
      ref={rowRef}
      className="group flex items-center gap-2 px-2 py-1 rounded-md cursor-pointer hover:bg-bg-hover transition-colors"
      onClick={onActivate}
      title={title}
      role="button"
      tabIndex={0}
      onKeyDown={e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onActivate(); return }
        if (onMenu && (e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey))) {
          e.preventDefault()
          openAt(e.currentTarget.getBoundingClientRect())
        }
      }}
      onContextMenu={onMenu ? e => { e.preventDefault(); openAt(pointRect(e.clientX, e.clientY)) } : undefined}
    >
      {icon}
      <span className="min-w-0 flex-1 text-[12.5px] text-text truncate">{label}</span>
      {sub && (
        <span
          className="shrink min-w-0 max-w-[45%] text-[10.5px] text-muted font-mono truncate text-right"
          style={{ direction: 'rtl' }}
        >
          {sub}
        </span>
      )}
      {onMenu && (
        // role="presentation" keeps the wrapper out of the accessibility tree while it
        // stops the interaction from reaching the enclosing row: the row is a
        // `role="button"` with its own click and Enter/Space handlers, so opening the
        // menu would otherwise also navigate into the folder or open the file.
        // Hover-reveal keeps the row quiet on a pointer device, but on a touch screen
        // there is no hover and nothing here has been focused yet, so `opacity-0` alone
        // would leave the ONLY trigger for these actions permanently invisible. Keyed
        // on hover CAPABILITY rather than a width breakpoint (`HOVER_NONE_ACTIONS_ROW_CLS`,
        // the repo's owned constant): a narrow desktop window still hovers, and a wide
        // tablet still does not.
        <span
          role="presentation"
          onClick={e => e.stopPropagation()}
          onKeyDown={e => e.stopPropagation()}
          className={`flex items-center opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity ${HOVER_NONE_ACTIONS_ROW_CLS}`}
        >
          <button
            type="button"
            aria-label={t('pages.chatPage.more_actions')}
            title={t('pages.chatPage.more_actions')}
            data-testid="folder-row-menu"
            onClick={e => openAt(e.currentTarget.getBoundingClientRect(), true)}
            // The row constant above carries `[&_button]:p-3` for the tap target, but
            // padding cannot grow a box whose width and height are fixed — so the SIZE
            // is overridden here instead, or the trigger would become visible on touch
            // and still be a 22px target.
            className="flex items-center justify-center w-[22px] h-[22px] [@media(hover:none)]:w-9 [@media(hover:none)]:h-9 rounded text-muted hover:text-text hover:bg-bg-hover bg-transparent border-none cursor-pointer"
          >
            <MoreHorizontal size={14} className="lucide-inline" />
          </button>
        </span>
      )}
    </div>
  )
}
