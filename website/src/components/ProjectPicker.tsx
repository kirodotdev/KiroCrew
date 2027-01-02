import { useState, useEffect, useMemo, useRef, useCallback, RefObject, type ReactNode } from 'react'
import { useImeGuard } from '../hooks/useImeGuard'
import { useDialogFocusTrap } from '../hooks/useDialogFocusTrap'
import { OverlayPortal } from './overlayRoot'
import { FolderOpen, FolderSearch, ChevronRight, ChevronLeft, Clock, Search, Star } from 'lucide-react'
import { api } from '../api/client'
import { useListKeyboardNav } from '../hooks/useListKeyboardNav'
import { usePointerMotion } from '../hooks/usePointerMotion'
import ErrorNotice from './ErrorNotice'
import { NewFolderForm, NewFolderToggle } from './ProjectPickerNewFolder'
import { reportForError, type ErrorReport } from '../utils/errorReport'
import { endsWithSeparator, isWindowsPath, lastSegment, parentIsDriveList, pathSeparator, stripTrailingSeparator } from '../utils/browsePath'
import { pathBasename, stripTrailingSeparators } from '../utils/pathBasename'
import { includesFolded } from '../utils/fuzzyMatch'
import { searchErrorCause, type SearchErrorCause } from '../lib/searchErrorCause'
import { canPickFolderNatively, hasNativeFolderPicker, pickFolderNatively } from '../lib/electron'

import { i18nT } from '../i18n/t'

/** The Browse tab's Tab trap dismisses nothing itself (`handleEscape: false`). */
const noop = () => {}

/** A Recent or Favourites row's bold title: the folder name, also for a native Windows path. */
const projectTitle = (d: string) => pathBasename(stripTrailingSeparators(d)) || d

// Copy for a failed DIRECTORY listing, keyed on the same classifier WorkspacePicker and
// FolderPanel read, so one failure is named one way whichever picker the user is in. Three
// maps because the notice reads differently with a listing on screen (it names the path
// that failed and the one still shown), with a failed path but no listing (it names the
// path alone), and with neither (nothing to point at). The `failed` arm is the existing
// generic copy; the other arms name the cause and the remedy that fits it -- a timeout is
// retried, a refusal is not.
const LISTING_FAILED_KEYS: Record<SearchErrorCause, string> = {
  timed_out: 'components.projectPicker.listing_failed_timed_out',
  denied: 'components.projectPicker.listing_failed_denied',
  root_missing: 'components.projectPicker.listing_failed_root_missing',
  failed: 'components.projectPicker.listing_failed',
}
// "No listing" means no listing PATH to point at (`shownPath` is '' because `browsePath` is ''),
// not no path to name: the failed path is known and named. That is the drive list, whose rows are
// on screen but carry no path, and a drill before any listing landed, where nothing is on screen.
// The catalog keys keep their older `_no_path` names to avoid churning four keys in twelve catalogs.
const LISTING_FAILED_NO_LISTING_KEYS: Record<SearchErrorCause, string> = {
  timed_out: 'components.projectPicker.listing_failed_no_path_timed_out',
  denied: 'components.projectPicker.listing_failed_no_path_denied',
  root_missing: 'components.projectPicker.listing_failed_no_path_root_missing',
  failed: 'components.projectPicker.listing_failed_no_path',
}
// A failure with NO path of its own: the opening `browse()` with no argument, which the backend
// resolves to `$HOME`. `/api/browse-dirs` neither refuses nor reports `$HOME` missing, so
// `denied` / `root_missing` cannot be produced for it and take the generic copy rather than keys
// no request can reach -- the same argument RECENT_FAILED_KEYS records.
const LISTING_FAILED_UNKNOWN_KEYS: Record<SearchErrorCause, string> = {
  timed_out: 'components.projectPicker.listing_failed_unknown_timed_out',
  denied: 'components.projectPicker.listing_failed_unknown',
  root_missing: 'components.projectPicker.listing_failed_unknown',
  failed: 'components.projectPicker.listing_failed_unknown',
}
// A drive-list request has no failed path to name. Timeout and access-denied
// failures still have distinct, actionable copy; an unexpected missing-root
// response falls back to the existing generic drive-list notice.
const DRIVES_FAILED_KEYS: Record<SearchErrorCause, string> = {
  timed_out: 'components.projectPicker.drives_failed_timed_out',
  denied: 'components.projectPicker.drives_failed_denied',
  root_missing: 'components.projectPicker.drives_failed',
  failed: 'components.projectPicker.drives_failed',
}
// Only two arms have copy of their own: the recents endpoint answers any read error
// with 200 `{"dirs": []}` and never a coded body (`api_recent_projects` in
// chat_api/project_lists.py), so `denied` / `root_missing` cannot be produced for it -- a 403
// carrying `authRequired` classifies as `failed` -- and both take the generic copy
// rather than keys no request can reach.
const RECENT_FAILED_KEYS: Record<SearchErrorCause, string> = {
  timed_out: 'components.projectPicker.recent_failed_timed_out',
  denied: 'components.projectPicker.recent_failed',
  root_missing: 'components.projectPicker.recent_failed',
  failed: 'components.projectPicker.recent_failed',
}
// The same failure told on the RECENT tab, whose pane has no path field and no folder
// list: the Browse copy's remedy ("type a path above, or pick a folder from the list")
// is false there, so this arm points at the Browse tab instead.
const RECENT_TAB_FAILED_KEYS: Record<SearchErrorCause, string> = {
  timed_out: 'components.projectPicker.recent_failed_recent_tab_timed_out',
  denied: 'components.projectPicker.recent_failed_recent_tab',
  root_missing: 'components.projectPicker.recent_failed_recent_tab',
  failed: 'components.projectPicker.recent_failed_recent_tab',
}
// The favourites read's failure, told on the Favourites pane alone -- the tab the user has
// to be looking at to see it. Two arms with copy of their own, on the same argument as
// RECENT_FAILED_KEYS: `/api/favorite-projects` answers a read error with `{"dirs": []}`
// rather than a coded body, so `denied` and `root_missing` cannot be produced for it (a 403
// carrying `authRequired` classifies as `failed`) and both take the generic copy rather
// than keys no request can reach.
const FAVORITE_FAILED_KEYS: Record<SearchErrorCause, string> = {
  timed_out: 'components.projectPicker.favorites_failed_timed_out',
  denied: 'components.projectPicker.favorites_failed',
  root_missing: 'components.projectPicker.favorites_failed',
  failed: 'components.projectPicker.favorites_failed',
}
type ListFailureKind = 'dir' | 'drives'

/**
 * Does `path` name the listing on screen (`shown`, the pane's `browsePath`)? One comparison for
 * every site that asks -- the Select / Ctrl+Enter commit gate, the auto-drill's "already here"
 * check and the empty-state gate -- so the three cannot drift: a trailing separator is ignored
 * (the field carries one for typing continuation), a Windows-shaped path compares
 * case-insensitively (the backend canonicalises `c:\` to `C:\`), a POSIX one exactly. Never
 * true while no listing is on screen.
 */
function namesListing(path: string, shown: string): boolean {
  if (!shown) return false
  const candidate = stripTrailingSeparator(path)
  return isWindowsPath(candidate) ? candidate.toLowerCase() === shown.toLowerCase() : candidate === shown
}

/** A NON-LISTING read's own failure. One record per read family: `ListFailure` is the folder or
 *  drive listing, this is the recents read and (in its own state) the favourites read, and a
 *  rejection writes only its own. Precedence is a render rule -- Browse tells the listing failure
 *  if there is one, else the recents one; the Recent pane tells only the recents one and the
 *  Favourites pane only the favourites one -- so the order the reads settle in cannot matter. */
interface RecentFailure {
  cause: SearchErrorCause
  report?: ErrorReport
}

interface ListFailure {
  kind: ListFailureKind
  path: string
  cause: SearchErrorCause
  report?: ErrorReport
}

/**
 * The favourite toggle that rides each project row, and the Browse pane's directory.
 *
 * A sibling of the row button rather than a child, because a button inside a button is not
 * valid HTML. `tabIndex={-1}` is honest about its reach: on the two list panes the listbox's
 * own document-capture keyboard handler claims Enter and Tab, so a tab stop here could never
 * be activated -- Alt/Option+Enter on the highlighted row is the keyboard path, and the title
 * says so. The Browse pane's labelled star is the exception: no listbox claims its keys, so
 * it is a real tab stop that Enter or Space toggles. The hit area is 24x24 against a 13px glyph, so a touch landing beside the glyph
 * still hits the star and not the row underneath.
 */
function FavoriteStar({ path, on, busy, onToggle, testId, labelled = false, className = 'absolute right-1 top-1/2 -translate-y-1/2' }: {
  path: string
  on: boolean
  busy: boolean
  onToggle: (path: string) => void
  testId: string
  /** Show the action as text beside the star, for a row of its own (Browse) rather than a
   *  corner of a list row. The accessible name is the same either way. */
  labelled?: boolean
  className?: string
}) {
  const label = i18nT(on ? 'components.projectPicker.remove_favorite' : 'components.projectPicker.add_favorite', { path })
  return (
    <button
      type="button"
      // `onMouseDown` with `preventDefault`, matching the row beside it: the rows commit on
      // mousedown, so a star that waited for `click` would fire after the row had already
      // selected the project and closed the popover.
      onMouseDown={e => { e.preventDefault(); e.stopPropagation(); if (!busy) onToggle(path) }}
      aria-pressed={on}
      aria-disabled={busy || undefined}
      aria-label={label}
      // Keyboard activation for the Browse star: a click with `detail === 0` came from Enter
      // or Space, since a pointer press already toggled on mousedown.
      onClick={labelled ? e => { if (e.detail === 0 && !busy) onToggle(path) } : undefined}
      title={i18nT('components.projectPicker.favorite_hint', { action: label })}
      tabIndex={labelled ? 0 : -1}
      data-testid={testId}
      className={`${className} flex items-center rounded hover:bg-bg-hover aria-disabled:opacity-50 ${labelled ? 'gap-1.5 px-1.5 py-1 min-w-0 text-[11px]' : 'justify-center w-6 h-6'} ${on ? 'text-accent' : 'text-muted'}`}
    >
      <Star size={13} className="shrink-0" {...(on ? { fill: 'currentColor' } : {})} />
      {labelled && <span className="truncate">{label}</span>}
    </button>
  )
}

// `change` as well as `input`: React's onChange covers both, and a select or file input never
// reports `input` at all. `wheel` rather than `scroll`: the list highlight calls scrollIntoView,
// and a scroll the picker made itself is not the user engaging.
const ENGAGE_EVENTS = ['pointerdown', 'mousedown', 'click', 'keydown', 'input', 'change', 'wheel'] as const
const ENGAGE_LISTEN = { capture: true, passive: true } as const

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  anchorRef?: RefObject<HTMLElement | null>
  anchorRect?: DOMRect | null
  onSelect: (path: string) => void
  /**
   * Turn on the agent hand-off in the listing-failure notice. The hand-off
   * navigates to the chat and unmounts whatever this popover floats over, so
   * only a mount with nothing unsaved beneath it may set this: ComposerDockView's
   * project chooser does (its composer draft is persisted per slot by
   * `chatDrafts`). Off by default — the safe direction — for FolderConfigModal
   * (folder form), RepoSettings (repo form) and the App SDK's `ProjectPicker`
   * (an app page).
   */
  errorHandoff?: boolean
  /**
   * The caller's current selection: the directory the Browse pane opens in.
   * Empty, blank or absent opens at `$HOME`, the backend's default listing.
   * Otherwise it is listed as given, since a folder name can end in a space.
   * Read once
   * per open, so editing the caller's field while the picker is up does not
   * move the listing under the user.
   */
  startPath?: string
  /** Rendered below the listing, inside the popover (so a click there does not dismiss it):
   *  ComposerDockView's AWS profile row for the chat's current project. */
  footer?: ReactNode
}

export default function ProjectPicker({ open, onOpenChange, anchorRef, anchorRect, onSelect, errorHandoff = false, startPath = '', footer }: Props) {
  const [tab, setTab] = useState<'favorites' | 'recent' | 'browse'>('recent')
  // Focus inside the caller's footer (a field of its own) disarms the list navigators:
  // their document-capture listeners claim Enter and Tab, which would pick a project and
  // close the picker over whatever the footer was being used for.
  const [footerFocused, setFooterFocused] = useState(false)
  useEffect(() => { if (!open) setFooterFocused(false) }, [open])
  const [input, setInput] = useState('')
  const ime = useImeGuard()
  const [browsePath, setBrowsePath] = useState('')
  const [browseParent, setBrowseParent] = useState('')
  const [browseDirs, setBrowseDirs] = useState<{ name: string; path: string }[]>([])
  const [recentDirs, setRecentDirs] = useState<string[]>([])
  const [recentQuery, setRecentQuery] = useState('')
  const [favoriteDirs, setFavoriteDirs] = useState<string[]>([])
  const [favoriteQuery, setFavoriteQuery] = useState('')
  // The favourites READ's failure, told on the Favourites pane. Separate from the write
  // failure below: a list that could not be read and a star that could not be flipped have
  // different remedies, and a failed write must not erase the rows still on screen.
  const [favoriteFailure, setFavoriteFailure] = useState<RecentFailure | null>(null)
  // The last star toggle's rejection: the gateway's own message (a refused path) is the
  // answer, and its journaled report is what the agent hand-off carries. There is no read
  // to re-ask, so no Retry.
  const [favoriteWriteError, setFavoriteWriteError] = useState<{ message: string; report?: ErrorReport } | null>(null)
  // The path whose toggle is in flight, so that row's star alone goes inert. One at a time:
  // every write answers with the WHOLE list, so two overlapping writes would race to be the
  // list on screen.
  const [favoriteBusy, setFavoriteBusy] = useState<string | null>(null)
  const [browseSel, setBrowseSel] = useState(0)
  // The New folder field under the Browse pane's favourite row. It belongs to the directory the
  // pane shows, so every listing read closes it, and so does a tab switch.
  const [newFolderOpen, setNewFolderOpen] = useState(false)
  // The listing read that failed last: a directory (`browse`) or the drive list
  // (`browseDrives`). The related path, cause, and report live in the same state
  // object so the notice and its agent hand-off always describe one failure.
  const [listFailure, setListFailure] = useState<ListFailure | null>(null)
  const [recentFailure, setRecentFailure] = useState<RecentFailure | null>(null)
  const [retryingRecent, setRetryingRecent] = useState(false)
  // A listing request (a directory or the drive list) is unsettled for the CURRENT ticket: set by
  // every `browse` / `browseDrives`, cleared only by the settlement that still holds the ticket.
  // It makes the notice's Retry an inert "Retrying…" for the re-ask, as WorkspacePicker's does.
  // A keystroke retires the ticket without settling it, and clears the notice the control sits
  // in on the same keystroke, so a stale `true` has nothing to make inert; the next request resets it.
  const [listingInFlight, setListingInFlight] = useState(false)
  // The desktop app's OS-native folder chooser: offered only where the shell confirms a pick
  // can work (its bridge is present and this window's gateway runs on this machine), asked
  // afresh on every open. `nativePickBusy` covers the dialog and the listing that checks its
  // answer, so one click opens one dialog.
  const [nativePickReady, setNativePickReady] = useState(false)
  const [nativePickBusy, setNativePickBusy] = useState(false)
  // Why the last native pick produced no project: the dialog could not open, or the folder chosen
  // in it did not list. Told at the foot of the picker beside the button, on whichever tab is up.
  const [nativePickError, setNativePickError] = useState<{ message: string; report?: ErrorReport } | null>(null)
  // A pick answers only the open it started in. Every open, close and unmount moves the
  // generation on, so an answer that lands after any of them is dropped.
  const openGen = useRef(0)
  // The open whose directory listing `browsePath` holds. A reopen keeps the last open's
  // `browsePath` until its own first listing lands, so the native chooser trusts it only when
  // this matches the current open.
  const listedGen = useRef(-1)
  const listFailed = listFailure?.kind ?? null
  const noteFailure = (kind: ListFailureKind, path: string, err: unknown) => {
    setListFailure({
      kind,
      path,
      cause: searchErrorCause(err),
      // The read's OWN pinned report first: every bounded read journals the same deadline line,
      // so a message match resolved to whichever picker read timed out LAST.
      report: reportForError(err),
    })
  }
  // Which kind of listing is on screen. The drive list (Windows only) has no
  // path of its own, so the path field's hint switches to a drive-shaped
  // example there instead of the POSIX one (UX review on #11424).
  const [listing, setListing] = useState<'dir' | 'drives'>('dir')
  // Every listing request (a directory or the drive list) takes the next
  // ticket; a response only lands if its ticket is still the latest. Without
  // this a slow drive list answered after a faster drill into a child would
  // replace that child's rows with the drives (GPT review on #11424).
  const listingSeq = useRef(0)
  // Recent-project reads have their own sequence. Their settlement can only be
  // retired by a newer recents read (for example, after close/reopen), never by
  // borrowing the ticket from an unrelated directory or drive-list request.
  const recentSeq = useRef(0)
  // Set by any engagement with the open picker, so a read that answers late cannot move the
  // user off the pane they are already working in. A ref, not state: `settle` reads it at
  // callback time, where a closed-over state value would be the one captured when the open began.
  const holdTab = useRef(false)
  // One detector on the root rather than a flag set per control: enumerating the affordances
  // left the arrow keys on two panes, the favourite star and the native chooser unprotected,
  // and which control the user reached for is not a fact about whether they engaged. Capture
  // phase so a handler inside that stops propagation cannot hide the interaction from it. The
  // two list panes are the one thing the root cannot see: `useListKeyboardNav` navigates from
  // a DOCUMENT capture listener that stops propagation, which runs before the event descends
  // this far, so each nav reports its own arrows through `onMove` below, and its Alt+Enter from
  // inside `toggleFavorite`.
  const engage = useCallback(() => { holdTab.current = true }, [])
  // Read by the open effect only, so a caller whose field changes while the picker is up does
  // not re-run the open (which would also re-read recents and reset the tab).
  const startPathRef = useRef(startPath)
  startPathRef.current = startPath
  // The favourites read has its own ticket, for the same reason the recents read does: only a
  // newer favourites read may retire this one's settlement.
  const favoriteSeq = useRef(0)
  // Completed star writes. A write's answer is newer than any read still in flight, so an
  // opening read that started before a write landed must not publish its older list over the
  // write's -- it still settles the landing tab, which waits on it.
  const favoriteWrites = useRef(0)
  // Which tab an open lands on is decided from BOTH list reads, so it cannot depend on which
  // answered first. Each read writes its own outcome here -- rows, or `null` for a rejection --
  // and the second one to arrive picks the tab. Reset on every open, keyed to the open's ticket.
  const landing = useRef<{ ticket: number; favorites?: string[] | null; recent?: string[] | null }>({ ticket: 0 })
  const btnRef = anchorRef
  const dropRef = useRef<HTMLDivElement | null>(null)
  // Attached to the node, not written as JSX capture props: a `<div>` carrying an onClick-family
  // prop is a blocking a11y rule whose remedy is `<Clickable>`, which would give this container
  // role="button" and Enter/Space activation that the fields and rows inside it own. The detach
  // rides on React 18 calling a ref callback with null on unmount.
  const bindDrop = useCallback((el: HTMLDivElement | null) => {
    const prev = dropRef.current
    if (prev) for (const kind of ENGAGE_EVENTS) prev.removeEventListener(kind, engage, ENGAGE_LISTEN)
    dropRef.current = el
    if (el) for (const kind of ENGAGE_EVENTS) el.addEventListener(kind, engage, ENGAGE_LISTEN)
  }, [engage])
  const inputRef = useRef<HTMLInputElement>(null)
  const recentSearchRef = useRef<HTMLInputElement>(null)
  const favoriteSearchRef = useRef<HTMLInputElement>(null)
  // The one way the New folder field closes by the user's hand (its Escape, its close control,
  // the toggle pressed again): focus goes back to the path field, the picker's keyboard home.
  // Left on the toggle, the next Escape would pass `isolateKeys` and close a host modal.
  const closeNewFolder = () => { setNewFolderOpen(false); requestAnimationFrame(() => inputRef.current?.focus()) }
  // Tab on Browse cycles the whole picker (the pane, the system folder picker, the caller's
  // footer): a trap newer than a host Modal's, so Tab neither closes the picker nor drops into
  // the dialog underneath. Escape and focus return keep their own owners.
  useDialogFocusTrap(dropRef, noop, { enabled: open && tab === 'browse', handleEscape: false, restoreFocus: false })
  // Escape on a Browse control the Tab trap reaches (Back, the star, New folder, Retry, the
  // system folder picker) closes the picker, as it does in the path field: left to bubble it
  // would pass `isolateKeys` and close a host modal under the picker. The path field and the
  // New folder field handle their own Escape first, so one they already acted on is skipped.
  const escapeClosesPicker = (e: React.KeyboardEvent) => {
    if (e.key !== 'Escape' || e.defaultPrevented || !ime.claimKey(e)) return
    e.preventDefault(); e.stopPropagation(); onOpenChange(false); btnRef?.current?.focus()
  }
  const browseItemRefs = useRef<(HTMLElement | null)[]>([])
  const anchorRectRef = useRef<DOMRect | null>(anchorRect ?? null)
  anchorRectRef.current = anchorRect ?? null
  const getAnchorRect = useCallback((): DOMRect | null => {
    if (btnRef?.current && typeof btnRef.current.getBoundingClientRect === 'function') {
      return btnRef.current.getBoundingClientRect()
    }
    return anchorRectRef.current
  }, [btnRef])

  // `homeOnGone`: the opening read of the caller's selection. A path that no longer lists
  // (deleted, or refused as sensitive) leaves nothing to show, so the pane falls back to the
  // `$HOME` listing under a fresh ticket -- and `carried` keeps that refusal, so the notice
  // names the selection and says the list shows home instead (the opening path changing from
  // the user's project to `~` is never silent). A timeout or other failure takes the notice
  // with no fallback, and its Retry re-asks that path.
  const browse = useCallback((path?: string, preserveInput = false, homeOnGone = false, carried?: { path: string; err: unknown }) => {
    const ticket = ++listingSeq.current
    // Leaving the directory on screen closes its New folder field now, not when the listing
    // lands: unmounting the form drops a pending create's own callback, so a create that answers
    // after this navigation began cannot pull the pane back to the folder it made.
    setNewFolderOpen(false)
    setListingInFlight(true)
    api.browseDirs(path).then(d => {
      if (ticket !== listingSeq.current) return
      setListingInFlight(false)
      listedGen.current = openGen.current
      setBrowsePath(d.path); setBrowseParent(d.parent); setBrowseDirs(d.dirs); setBrowseSel(0); setListing('dir')
      if (carried) noteFailure('dir', carried.path, carried.err)
      else setListFailure(null)
      // Append the path delimiter after a browse/drill so the user can start
      // typing the next segment immediately (#1196). Derive the separator from
      // the returned path so a native Windows path (C:\Users\me) stays all-`\`
      // instead of rendering the mixed C:\Users\me/ . A path already ending in
      // its separator (e.g. a drive/filesystem root) is left as-is; the trailing
      // separator is a no-op for the auto-drill effect below (which keys on `/`).
      if (!preserveInput) {
        // `\` is a separator ONLY on a Windows-shaped path (drive-letter `C:...`
        // or UNC `\\...`); on POSIX it is a legal filename character, so always
        // append `/` there (GPT 5.6: never treat a trailing `\` as a separator on
        // a POSIX path). A path already ending in its separator is left as-is.
        const sep = pathSeparator(d.path)
        setInput(d.path.endsWith(sep) ? d.path : d.path + sep)
      }
      // Keep the combobox input focused so arrow/Enter nav continues after a drill.
      requestAnimationFrame(() => inputRef.current?.focus())
    }).catch((err: unknown) => {
      if (ticket !== listingSeq.current) return
      const cause = searchErrorCause(err)
      if (homeOnGone && path && (cause === 'root_missing' || cause === 'denied')) { browse(undefined, false, false, { path, err }); return }
      setListingInFlight(false); noteFailure('dir', path ?? '', err)
    })
  }, [])

  // Windows only: the virtual level above every drive root. The backend cues it
  // with `parent: ""` on a drive root (see parentIsDriveList); Back from there
  // lists the mounted drives so the user can cross to D:\ without typing it.
  const browseDrives = useCallback(() => {
    const ticket = ++listingSeq.current
    setNewFolderOpen(false)
    setListingInFlight(true)
    api.browseDrives().then(d => {
      if (ticket !== listingSeq.current) return
      setListingInFlight(false)
      setBrowsePath(''); setBrowseParent(''); setBrowseDirs(d.dirs); setBrowseSel(0); setListFailure(null); setListing('drives')
      setInput('')
      requestAnimationFrame(() => inputRef.current?.focus())
    }).catch((err: unknown) => {
      if (ticket !== listingSeq.current) return
      setListingInFlight(false); noteFailure('drives', '', err)
    })
  }, [])

  // Retry re-asks EXACTLY the read that failed, through the same `browse` / `browseDrives` and so
  // the same ticket: the failed path, the pathless opening read (`path: ''`), or the drive list.
  // Only for a cause re-asking can fix -- the set WorkspacePicker offers it for; a refusal or a
  // missing folder returns the same answer. A keystroke clears the notice, so Retry never re-asks
  // a path the user has typed over.
  const canRetryListing = listFailure?.cause === 'timed_out' || listFailure?.cause === 'failed'
  const retryListing = () => {
    if (listingInFlight || !listFailure) return
    if (listFailure.kind === 'drives') browseDrives()
    else browse(listFailure.path || undefined)
  }
  // Takes a fresh recents ticket, so a reply that lands after a reopen cannot paint over the
  // newer read. It deliberately never settles the landing tab: that was decided when the
  // picker opened, and a recovery the user asked for must not move them off the pane they
  // are standing on.
  const retryRecents = () => {
    if (retryingRecent || !recentFailure) return
    const ticket = ++recentSeq.current
    setRetryingRecent(true)
    api.recentProjects().then(d => {
      if (ticket !== recentSeq.current) return
      setRecentDirs(d.dirs || [])
      setRecentFailure(null)
      setRetryingRecent(false)
    }).catch((err: unknown) => {
      if (ticket !== recentSeq.current) return
      setRecentDirs([])
      setRecentFailure({ cause: searchErrorCause(err), report: reportForError(err) })
      setRetryingRecent(false)
    })
  }

  // "Back" has a target when the parent is a different directory, or when the
  // level above is the drive list. Every Back affordance (button, ArrowLeft at
  // the caret start) routes through goUp so the two cannot drift apart.
  // The failure notice names a drive the user is NOT on, so the example never
  // points back at the listing already on screen.
  const otherDriveExample = (current: string) => i18nT(/^[Dd]:/.test(current) ? 'components.projectPicker.drive_example_e' : 'components.projectPicker.drive_example_d')
  // The notices name the listing the way the path field shows it (with its
  // trailing separator), so the two read as the same place (UX review on #11424).
  const shownPath = browsePath && !browsePath.endsWith(pathSeparator(browsePath)) ? browsePath + pathSeparator(browsePath) : browsePath
  // Nothing to commit on the drive list; and after a failed folder listing,
  // nothing to commit while the field still names the path that failed — the
  // folder form would inherit that broken path (UX review on #11424). When the
  // field names the listing that IS on screen (a failed drill by click leaves
  // `D:\work\` in the field and D:\work's rows below), or when only the drive
  // list failed, the directory shown is intact and stays committable. Both the
  // Select button and Ctrl+Enter read this one predicate.
  const fieldNamesShownListing = namesListing(input.trim(), browsePath)
  const canCommit = (!!input.trim() || !!browsePath) && (listFailed !== 'dir' || fieldNamesShownListing)
  // The "No subdirectories" empty-state and the notice for a failed read of the listing ON
  // SCREEN describe the same list, so those two never share the screen: the notice says the
  // rows could not be read, the empty-state claims they were read and there are none. Only
  // that failure hides it -- a `dir` read that failed and was this listing's: by name (the
  // same comparison the commit gate and the auto-drill use), or with no name on either side.
  // The opening read is `browse()` with no path and records `path: ''` while a reopen still
  // holds the last open's rows; a typed drill that fails before any listing landed leaves
  // `browsePath` '' (on the drive list too), with nothing read to be empty. A failure of some
  // OTHER read leaves the shown listing intact, so a directory that listed successfully empty
  // keeps its empty-state beside that notice rather than a list region that says nothing at
  // all: the drive list, a different typed path (whose notice says the list below still shows
  // this directory), or the recents read, which is not a listing.
  const shownListingFailed = listFailure?.kind === 'dir'
    && (!listFailure.path || !browsePath || namesListing(listFailure.path, browsePath))
  const atDriveRoot = parentIsDriveList(browsePath, browseParent)
  const canGoUp = atDriveRoot || (!!browseParent && browseParent !== browsePath)
  const goUp = () => { if (atDriveRoot) browseDrives(); else browse(browseParent) }

  useEffect(() => {
    if (!open) return
    setRecentQuery('')
    setFavoriteQuery('')
    setFavoriteWriteError(null)
    // The mount outlives a close (ChatPage toggles `open`), so the last open's rows are
    // still in state here and stay on screen until this open's read answers. They are NOT
    // cleared up front: with the Recent tab persisted, an empty list would paint "No recent
    // projects" for the whole round trip (the full browse bound on a wedged gateway) and the
    // search box, gated on rows, would remount and take focus when they land. Recents rows
    // and the recents notice still move together: the `.catch` below clears the rows under
    // the same ticket that sets the notice, so a rejected reopen never shows old rows under it.
    setListFailure(null)
    setRecentFailure(null)
    setFavoriteFailure(null)
    const ticket = ++recentSeq.current
    const favTicket = ++favoriteSeq.current
    landing.current = { ticket }
    holdTab.current = false
    // This open retires any retry still out, so its handlers return without clearing the flag.
    setRetryingRecent(false)
    // The tab is chosen once BOTH reads have settled, by whichever settles second. Favourites
    // win when the user has any -- they are the list they curated -- then recents, and Browse
    // is where an install with neither starts. A read that REJECTED counts as settled with no
    // rows, so one failing read cannot strand the picker on a tab it should have left.
    const settle = (which: 'favorites' | 'recent', dirs: string[] | null) => {
      if (landing.current.ticket !== ticket) return
      landing.current[which] = dirs
      const { favorites, recent } = landing.current
      if (favorites === undefined || recent === undefined) return
      if (holdTab.current) return
      setTab(favorites?.length ? 'favorites' : recent?.length ? 'recent' : 'browse')
    }
    const start = startPathRef.current
    if (start.trim()) browse(start, false, true)
    else browse()
    api.recentProjects().then(d => {
      if (ticket !== recentSeq.current) return
      setRecentDirs(d.dirs || [])
      settle('recent', d.dirs || [])
    }).catch((err: unknown) => {
      if (ticket !== recentSeq.current) return
      setRecentDirs([])
      setRecentFailure({ cause: searchErrorCause(err), report: reportForError(err) })
      settle('recent', null)
    })
    const writesAtOpen = favoriteWrites.current
    api.favoriteProjects().then(d => {
      if (favTicket !== favoriteSeq.current) return
      if (favoriteWrites.current === writesAtOpen) setFavoriteDirs(d.dirs || [])
      settle('favorites', d.dirs || [])
    }).catch((err: unknown) => {
      if (favTicket !== favoriteSeq.current) return
      // A write that answered since this read began proved the list readable and delivered it.
      if (favoriteWrites.current === writesAtOpen) {
        setFavoriteDirs([])
        setFavoriteFailure({ cause: searchErrorCause(err), report: reportForError(err) })
      }
      settle('favorites', null)
    })
  }, [open, browse])

  // Ask the shell, on every open, whether this window can use the native chooser. The answer
  // can change between opens (a remote-host record added or cleared), and a browser tab or the
  // PWA has no bridge at all, so there is nothing to ask there.
  useEffect(() => {
    if (!open || !hasNativeFolderPicker()) return
    let live = true
    canPickFolderNatively().then(ok => { if (live) setNativePickReady(ok) })
    return () => { live = false }
  }, [open])

  useEffect(() => {
    const generation = openGen
    if (open) { generation.current++; setNativePickError(null) }
    return () => { generation.current++ }
  }, [open])

  useEffect(() => {
    if (!open) return
    let cleanup = () => {}
    const timer = setTimeout(() => {
      const handler = (e: MouseEvent) => {
        if (dropRef.current && dropRef.current.contains(e.target as Node)) return
        const target = e.target as Node | null
        const live = btnRef?.current
        if (live && typeof (live as Element).contains === 'function' && (live as Element).contains(target)) return
        const r = getAnchorRect()
        if (r && e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom) return
        onOpenChange(false)
      }
      document.addEventListener('mousedown', handler)
      cleanup = () => document.removeEventListener('mousedown', handler)
    }, 0)
    return () => { clearTimeout(timer); cleanup() }
  }, [open, onOpenChange, btnRef, getAnchorRect])

  const select = (path: string) => {
    // The browse input carries a trailing delimiter for typing continuation
    // (#1196); the committed project path must stay clean. `\` is a separator
    // ONLY on a Windows-shaped path (drive-letter `C:...` or UNC `\\...`); on
    // POSIX it is a legal filename char, so only `/` is stripped there and a real
    // trailing `\` is preserved (GPT 5.6). Bare roots stay intact: POSIX `/` and a
    // Windows drive root `C:\` / `C:/` (stripping `C:/` to `C:` would yield a
    // drive-RELATIVE path, not the drive root).
    onSelect(stripTrailingSeparator(path)); onOpenChange(false)
  }

  /**
   * Choose the project folder in the OS-native dialog. A cancel leaves the picker exactly as it
   * was. A chosen folder is trusted no more than a typed path: it goes through the gateway's own
   * directory listing first -- the read that refuses a missing or sensitive path -- and only a
   * folder that lists is committed, through `select` like every other row. A dialog that could
   * not open, and a chosen folder that did not list, are each told beside the button; the tab,
   * the path field and the listing on screen are left as they were.
   */
  const pickNative = () => {
    if (nativePickBusy) return
    setNativePickBusy(true)
    setNativePickError(null)
    const gen = openGen.current
    const current = () => openGen.current === gen
    // Start the dialog where the picker is: the folder Browse lists, else the caller's selection.
    // Before this open's first listing lands, `browsePath` is still the last open's folder.
    const listedNow = listedGen.current === gen ? browsePath : ''
    pickFolderNatively(listedNow || startPathRef.current).then(result => {
      if (!current()) return
      if (result.status === 'failed') {
        setNativePickError({ message: i18nT('components.projectPicker.system_folder_picker_failed') })
        return
      }
      if (result.status !== 'picked') return
      const picked = result.path
      return api.browseDirs(picked).then(() => {
        if (current()) select(picked)
      }).catch((err: unknown) => {
        if (!current()) return
        const key = searchErrorCause(err) === 'timed_out'
          ? 'components.projectPicker.system_folder_refused_timed_out'
          : 'components.projectPicker.system_folder_refused'
        setNativePickError({ message: i18nT(key, { failed: picked }), report: reportForError(err) })
      })
    }).finally(() => setNativePickBusy(false))
  }
  const rq = recentQuery.trim()
  const filteredRecent = rq ? recentDirs.filter(d => includesFolded(d, rq)) : recentDirs
  const fq = favoriteQuery.trim()
  const filteredFavorites = fq ? favoriteDirs.filter(d => includesFolded(d, fq)) : favoriteDirs
  // Membership by string, against the list the SERVER returned. The add path stores a resolved
  // path, and so does every writer of the recents list, so a recents row and its favourite
  // entry are the same bytes.
  const favoriteSet = useMemo(() => new Set(favoriteDirs), [favoriteDirs])

  /**
   * Flip one directory's favourite state. The response carries the whole list as the server
   * now holds it and that is what gets rendered -- no locally-guessed list, so a refused add
   * (a path gone since it was listed, a full list) leaves the rows exactly as the server says
   * they are. A toggle never commits the project: `select` is the row's own job.
   */
  const toggleFavorite = (path: string) => {
    // The nav hook stops propagation inside its own Enter branch before calling this, so
    // Alt+Enter on a row never reaches the root detector. Above the early return: the
    // keypress is the engagement whatever the write then does.
    engage()
    const clean = stripTrailingSeparator(path)
    if (!clean.trim() || favoriteBusy) return
    setFavoriteBusy(clean)
    setFavoriteWriteError(null)
    const write = favoriteSet.has(clean) ? api.removeFavoriteProject(clean) : api.addFavoriteProject(clean)
    write.then(d => {
      favoriteWrites.current++
      setFavoriteDirs(d.dirs || [])
      // A write that answered proves the list is readable, so a stale READ notice above it
      // would contradict the rows it just delivered.
      setFavoriteFailure(null)
    }).catch((err: unknown) => {
      setFavoriteWriteError({ message: err instanceof Error ? err.message : String(err), report: reportForError(err) })
    }).finally(() => setFavoriteBusy(null))
  }

  // Recent tab uses the shared selected-index keyboard nav (same model as the
  // Skill/File pickers). The Browse tab has its own combobox input handler
  // below, so the hook is only armed on Recent to avoid double-handling keys.
  const recentNav = useListKeyboardNav({
    open: open && tab === 'recent' && !footerFocused,
    count: filteredRecent.length,
    onChoose: i => { const d = filteredRecent[i]; if (d) select(d) },
    // The star is a pointer target inside a listbox whose own document-capture listener
    // claims Enter and Tab, so no tab stop could reach it. Alt/Option+Enter is the hook's
    // sanctioned second action on the highlighted row, and it is what gives the toggle a
    // keyboard path at all.
    onAltEnter: i => { const d = filteredRecent[i]; if (!d) return false; toggleFavorite(d); return true },
    onMove: engage,
    onClose: () => onOpenChange(false),
  })

  // Favourites tab: the same nav, armed on its own tab so the two listeners are never both
  // live. Alt/Option+Enter un-favourites the highlighted row, the mirror of Recent's add.
  const favoriteNav = useListKeyboardNav({
    open: open && tab === 'favorites' && !footerFocused,
    count: filteredFavorites.length,
    onChoose: i => { const d = filteredFavorites[i]; if (d) select(d) },
    onAltEnter: i => { const d = filteredFavorites[i]; if (!d) return false; toggleFavorite(d); return true },
    onMove: engage,
    onClose: () => onOpenChange(false),
  })

  // Reset the Recent highlight whenever the filtered list changes.
  useEffect(() => { recentNav.setSelected(0) }, [recentQuery]) // eslint-disable-line react-hooks/exhaustive-deps

  // Same for Favourites, on its own filter.
  useEffect(() => { favoriteNav.setSelected(0) }, [favoriteQuery]) // eslint-disable-line react-hooks/exhaustive-deps

  // Reset the Browse highlight whenever the visible list changes (tab switch,
  // drill into a new dir, or filter edit).
  useEffect(() => { setBrowseSel(0) }, [tab, input, browsePath])
  useEffect(() => { setNewFolderOpen(false) }, [tab])
  // Browse keeps its own selection, so it asks the shared motion check directly:
  // hover moves the highlight only on real pointer motion (see usePointerMotion).
  const browsePointerMoved = usePointerMotion(open && tab === 'browse')

  // Auto-drill on a typed trailing separator. Without this, typing "/foo/bar/"
  // only filters the *current* directory's children by the last segment — the
  // list never descends into the typed subdirectory. When the input ends with
  // its shape's separator (`/`, or also `\` on a Windows-shaped path such as
  // `D:\`) and differs from the dir we've already loaded, browse into it.
  // Debounced so intermediate keystrokes before the separator don't each fire
  // a request. A bare drive root keeps its separator: `D:` alone is a
  // drive-RELATIVE path the backend would resolve to that drive's cwd.
  useEffect(() => {
    if (!open || tab !== 'browse') return
    const trimmed = input.trim()
    if (!endsWithSeparator(trimmed) || trimmed.length <= 1) return
    const target = stripTrailingSeparator(trimmed)
    if (!target) return
    if (namesListing(target, browsePath)) return
    const t = setTimeout(() => browse(target, true), 250)
    return () => clearTimeout(t)
  }, [input, open, tab, browsePath, browse])

  // Keep the highlighted Browse subdir scrolled into view.
  useEffect(() => {
    if (!open || tab !== 'browse') return
    const el = browseItemRefs.current[browseSel]
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' })
  }, [browseSel, open, tab])

  const anchorR = getAnchorRect()
  if (!open || !anchorR) return null

  const q = input.normalize('NFC').toLowerCase()
  const filteredBrowse = q && q !== browsePath.normalize('NFC').toLowerCase() ? browseDirs.filter(d => d.name.normalize('NFC').toLowerCase().includes(lastSegment(q)) || d.path.normalize('NFC').toLowerCase().includes(q)) : browseDirs

  // Browse carries one notice. The listing failure is about the list on THIS pane, so it is
  // told first; the recents failure is told here only while no listing failure is, because the
  // user was sent to Browse by it and needs the remedy this pane offers. Neither record
  // overwrote the other, so which read settled first cannot change what is shown.
  const browseNotice = listFailure
    ? {
      report: listFailure.report,
      testId: listFailure.kind === 'drives' ? 'pp-drives-error' : 'pp-listing-error',
      message: listFailure.kind === 'drives'
        ? i18nT(DRIVES_FAILED_KEYS[listFailure.cause], { path: shownPath, example: otherDriveExample(browsePath) })
        // Never select copy that names a value the picker does not have. The path-naming
        // arm interpolates BOTH the path that failed and the one still shown, and either
        // can be '' on its own, so select on the failed path first.
        : !listFailure.path
          // The opening read is `browse()` with no path, so its rejection records `path: ''`
          // while a reopen still holds the last open's `browsePath`: nothing to name.
          ? i18nT(LISTING_FAILED_UNKNOWN_KEYS[listFailure.cause])
          : browsePath
            ? i18nT(LISTING_FAILED_KEYS[listFailure.cause], { failed: listFailure.path, path: shownPath })
            // The drive list (`browsePath` is ''), or a drill before any listing landed: the
            // failed path is known, but `shownPath` is '' -- the drive rows on screen carry no
            // path for `{{path}}` to name, and in the early drill nothing is on screen at all.
            : i18nT(LISTING_FAILED_NO_LISTING_KEYS[listFailure.cause], { failed: listFailure.path }),
    }
    : recentFailure
      ? { report: recentFailure.report, testId: 'pp-recent-error', message: i18nT(RECENT_FAILED_KEYS[recentFailure.cause]) }
      : null

  // The recents Retry lives only here, on Browse. The Recent pane's nav hook owns Enter and
  // Tab at document capture whenever its list is empty, which is exactly when the recents
  // read has failed, so a control on that pane would be mouse-only; its copy already sends
  // the user to Browse. The notice above names exactly one read, and this re-asks that one.
  const noticeRetry = listFailure
    ? (canRetryListing ? { busy: listingInFlight, run: retryListing } : null)
    : recentFailure
      ? { busy: retryingRecent, run: retryRecents }
      : null

  // Keyboard isolation for the popover, matching the boundary `Modal` carries on
  // its own panel (see Modal.tsx's ModalDialog). It is needed SEPARATELY here
  // because this popover portals as a React SIBLING of the `<Modal>` it paints
  // above (FolderConfigModal renders it after `</Modal>`), and React routes
  // synthetic events along the REACT tree — so Modal's panel handler is not an
  // ancestor on this dispatch path and never sees these keystrokes. Sharing the
  // modal's stacking context is a PAINT-order fact and implies nothing about
  // event routing; conflating the two is what left this open (#6833).
  //
  // Unguarded, a global chord typed in either field here (the Ctrl+digit session
  // jumps and the Settings chord deliberately fire while an input has focus)
  // reaches `useKeyboardShortcuts`' bubble-phase `document` listener, navigates
  // away, and unmounts the dialog underneath with its part-filled draft.
  //
  // Escape is excepted. Both dismissal paths that exist today already consume it
  // before this handler runs — the Recent list at document CAPTURE
  // (useListKeyboardNav), the Browse field as the event's own target — so the
  // exception changes nothing observable today. What it protects is the
  // CONTRACT: `stopPropagation()` on a synthetic event stops the native event
  // too, and bubble-phase `window` is exactly where Modal's own dismissal
  // listens, so a blanket stop here would break any dismissal wired that way the
  // moment one appears. Measured, not assumed — a blanket-stop mutant passes
  // every OTHER assertion in ProjectPicker.keyboardIsolation.test.tsx, which is
  // why that file pins the window-bubble property on its own.
  //
  // One exception to the exception: an Escape the IME owns is cancelling a
  // candidate list, not the popover. This reuses the component's EXISTING
  // `ime` guard rather than mounting a second document-tracked latch, since a
  // third latch instance is the very cost flagged against this fix shape.
  // Bubble phase on purpose: the capture-phase listeners this surface depends
  // on (useListKeyboardNav's document capture, Modal's window-capture Tab trap)
  // run before the event reaches the target, so the boundary cannot starve them.
  const isolateKeys = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      // Consumes the native event AND React's propagation flag when the IME
      // owns it; leaves an accepted Escape entirely untouched for the handlers
      // above. See `claimSyntheticKey`'s contract in useImeGuard.ts.
      ime.claimKey(e)
      return
    }
    e.stopPropagation()
  }

  return <OverlayPortal>{
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- keyboard-isolation barrier (see above), not an activatable control; there is no behaviour for a keyboard to be given, and every control inside here is a real input or button. Adding a role/tab stop would advertise an interaction this element does not have.
    <div ref={bindDrop} onKeyDown={isolateKeys} className="fixed z-[9999] bg-bg-elevated border border-border rounded-xl shadow-xl w-[400px] max-w-[calc(100vw-16px)] flex flex-col overflow-hidden animate-slide-up" style={(() => {
      const dropMinH = 200
      const spaceBelow = window.innerHeight - anchorR.bottom - 8
      const flipUp = spaceBelow < dropMinH || anchorR.bottom > window.innerHeight / 2
      const left = Math.max(8, Math.min(anchorR.right - 400, window.innerWidth - 408))
      if (flipUp) {
        const spaceAbove = anchorR.top - 8
        return { bottom: window.innerHeight - anchorR.top + 4, left, height: Math.min(460, Math.max(200, spaceAbove)) }
      }
      return { top: anchorR.bottom + 4, left, height: Math.min(460, Math.max(200, spaceBelow)) }
    })()}>
      {/* Tabs. Out of the Tab order, like the Select button: they switch on mousedown only, so a
          Tab stop here could not be activated, and Browse's Tab trap spans this whole popover. */}
      <div className="flex border-b border-border">
        <button tabIndex={-1} className={`flex-1 px-3 py-2 text-[12px] font-medium flex items-center justify-center gap-1.5 transition-colors ${tab === 'favorites' ? 'text-accent border-b-2 border-accent' : 'text-muted hover:text-text'}`} onMouseDown={e => { e.preventDefault(); setTab('favorites') }}>
          <Star size={12} /> {i18nT('components.projectPicker.favorites')}
        </button>
        <button tabIndex={-1} className={`flex-1 px-3 py-2 text-[12px] font-medium flex items-center justify-center gap-1.5 transition-colors ${tab === 'recent' ? 'text-accent border-b-2 border-accent' : 'text-muted hover:text-text'}`} onMouseDown={e => { e.preventDefault(); setTab('recent') }}>
          <Clock size={12} /> {i18nT('components.projectPicker.recent')}
        </button>
        <button tabIndex={-1} className={`flex-1 px-3 py-2 text-[12px] font-medium flex items-center justify-center gap-1.5 transition-colors ${tab === 'browse' ? 'text-accent border-b-2 border-accent' : 'text-muted hover:text-text'}`} onMouseDown={e => { e.preventDefault(); setTab('browse') }}>
          <FolderOpen size={12} /> {i18nT('components.projectPicker.browse')}
        </button>
      </div>

      {favoriteWriteError && (
        <div className="px-3 py-2 border-b border-border">
          {/* The WRITE failure, told on whichever pane the star was clicked from -- above the
              rows, which are still the server's own answer. No Retry: the control that asked
              is one click away. The hand-off follows the same mount opt-in (`errorHandoff`)
              as the read-failure notices below, for the same unsaved-draft reason. */}
          <ErrorNotice
            variant="inline"
            className="whitespace-normal"
            askAgent={errorHandoff}
            onHandoff={() => onOpenChange(false)}
            report={favoriteWriteError.report}
            message={i18nT('components.projectPicker.favorite_write_failed', { error: favoriteWriteError.message })}
            testId="pp-favorite-write-error"
          />
        </div>
      )}

      {tab === 'favorites' ? (
        <>
          {favoriteDirs.length > 0 && (
            <div className="p-2 border-b border-border">
              <div className="relative">
                <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-muted pointer-events-none" />
                <input
                  ref={favoriteSearchRef}
                  autoFocus
                  type="text"
                  aria-label={i18nT('components.projectPicker.search_favorite_projects')}
                  aria-controls="pp-favorite-list"
                  placeholder={i18nT('components.projectPicker.search_favorite_projects_2')}
                  value={favoriteQuery}
                  onChange={e => setFavoriteQuery(e.target.value)}
                  className="w-full bg-bg-elevated border border-border rounded pl-7 pr-3 py-1.5 text-[13px] text-text placeholder:text-muted focus:outline-hidden focus-visible:border-accent"
                />
              </div>
            </div>
          )}
          {favoriteFailure && (
            <div className="px-3 py-2 border-b border-border">
              {/* Same hand-off contract as the other two panes: off unless the mount opts in,
                  and the popover closes itself when it hands off. */}
              <ErrorNotice
                variant="inline"
                className="whitespace-normal"
                askAgent={errorHandoff}
                onHandoff={() => onOpenChange(false)}
                report={favoriteFailure.report}
                message={i18nT(FAVORITE_FAILED_KEYS[favoriteFailure.cause])}
                testId="pp-favorites-error"
              />
            </div>
          )}
          <div id="pp-favorite-list" role="listbox" aria-label={i18nT('components.projectPicker.favorite_projects')} className="overflow-y-auto flex-1 min-h-0">
            {favoriteDirs.length === 0 ? (
              // Silent under the notice above, for the reason the Recent pane is: an empty list
              // after a FAILED read is not an empty result, and the empty-state would claim one.
              favoriteFailure ? null : (
                <div className="px-3 py-6 text-[12px] text-muted text-center">{i18nT('components.projectPicker.no_favorite_projects')}</div>
              )
            ) : filteredFavorites.length === 0 ? (
              <div className="px-3 py-6 text-[12px] text-muted text-center">{i18nT('components.projectPicker.no_matching_projects')}</div>
            ) : filteredFavorites.map((d, i) => (
              /* `role="presentation"` on the wrapper, so the listbox still OWNS the option
                 directly: the star has to be a sibling of the row (a button inside a button is
                 not valid HTML), and an unmarked wrapper would insert a generic element between
                 the listbox and its options. */
              <div key={d} role="presentation" className="relative">
                <button
                  role="option"
                  aria-selected={i === favoriteNav.selected}
                  id={`pp-favorite-${i}`}
                  tabIndex={-1}
                  ref={el => { favoriteNav.itemRefs.current[i] = el }}
                  className={`w-full text-left pl-3 pr-9 py-2 flex items-center gap-2 cursor-pointer transition-colors ${i === favoriteNav.selected ? 'bg-bg-hover' : 'hover:bg-bg-hover'}`}
                  onMouseMove={e => favoriteNav.hoverSelect(i, e)}
                  onMouseDown={e => { e.preventDefault(); select(d) }}
                >
                  <FolderOpen size={12} className="text-accent shrink-0" />
                  <div className="flex-1 min-w-0">
                    <div className="text-[13px] font-mono font-semibold text-text truncate">{projectTitle(d)}</div>
                    <div className="text-[11px] text-muted truncate">{d}</div>
                  </div>
                </button>
                <FavoriteStar
                  path={d}
                  on
                  busy={favoriteBusy === d}
                  onToggle={toggleFavorite}
                  testId={`pp-favorite-star-${i}`}
                />
              </div>
            ))}
          </div>
        </>
      ) : tab === 'recent' ? (
        <>
          {recentDirs.length > 0 && (
            <div className="p-2 border-b border-border">
              <div className="relative">
                <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-muted pointer-events-none" />
                <input
                  ref={recentSearchRef}
                  autoFocus
                  type="text"
                  aria-label={i18nT('components.projectPicker.search_recent_projects')}
                  aria-controls="pp-recent-list"
                  placeholder={i18nT('components.projectPicker.search_recent_projects_2')}
                  value={recentQuery}
                  onChange={e => setRecentQuery(e.target.value)}
                  className="w-full bg-bg-elevated border border-border rounded pl-7 pr-3 py-1.5 text-[13px] text-text placeholder:text-muted focus:outline-hidden focus-visible:border-accent"
                />
              </div>
            </div>
          )}
          {recentFailure && (
            <div className="px-3 py-2 border-b border-border">
              {/* Same hand-off contract as the Browse notice below: off unless the mount
                  opts in, and the popover closes itself when it hands off. */}
              <ErrorNotice
                variant="inline"
                className="whitespace-normal"
                askAgent={errorHandoff}
                onHandoff={() => onOpenChange(false)}
                report={recentFailure.report}
                message={i18nT(RECENT_TAB_FAILED_KEYS[recentFailure.cause])}
                testId="pp-recent-tab-error"
              />
            </div>
          )}
          <div id="pp-recent-list" role="listbox" aria-label={i18nT('components.projectPicker.recent_projects')} className="overflow-y-auto flex-1 min-h-0">
            {recentDirs.length === 0 ? (
              // Silent under the notice above: an empty list after a FAILED read is not an
              // empty result, and "No recent projects" would claim one.
              recentFailure ? null : (
                <div className="px-3 py-6 text-[12px] text-muted text-center">{i18nT('components.projectPicker.no_recent_projects')}</div>
              )
            ) : filteredRecent.length === 0 ? (
              <div className="px-3 py-6 text-[12px] text-muted text-center">{i18nT('components.projectPicker.no_matching_projects')}</div>
            ) : filteredRecent.map((d, i) => (
              /* Wrapper marked `presentation` for the same reason as the Favourites rows:
                 the listbox keeps owning the option, and the star sits beside it. */
              <div key={d} role="presentation" className="relative">
                <button
                  role="option"
                  aria-selected={i === recentNav.selected}
                  id={`pp-recent-${i}`}
                  tabIndex={-1}
                  ref={el => { recentNav.itemRefs.current[i] = el }}
                  className={`w-full text-left pl-3 pr-9 py-2 flex items-center gap-2 cursor-pointer transition-colors ${i === recentNav.selected ? 'bg-bg-hover' : 'hover:bg-bg-hover'}`}
                  onMouseMove={e => recentNav.hoverSelect(i, e)}
                  onMouseDown={e => { e.preventDefault(); select(d) }}
                >
                  <FolderOpen size={12} className="text-accent shrink-0" />
                  <div className="flex-1 min-w-0">
                    <div className="text-[13px] font-mono font-semibold text-text truncate">{projectTitle(d)}</div>
                    <div className="text-[11px] text-muted truncate">{d}</div>
                  </div>
                </button>
                <FavoriteStar
                  path={d}
                  on={favoriteSet.has(d)}
                  busy={favoriteBusy === d}
                  onToggle={toggleFavorite}
                  testId={`pp-recent-star-${i}`}
                />
              </div>
            ))}
          </div>
        </>
      ) : (
        // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- an Escape boundary for the pane's buttons, not an activatable control.
        <div className="contents" onKeyDown={escapeClosesPicker}>
          <div className="p-2 border-b border-border flex gap-1 items-center">
            {canGoUp && (
              /* One control, one shape: chevron plus a visible name. The name is
                 "Back" inside a drive and "All drives" at its root, where "back"
                 would read as a guess (there is no folder above C:\) — UX review
                 on #11424 asked for the destination, and for the label not to
                 appear and vanish between the two states. */
              <button aria-label={atDriveRoot ? i18nT('components.projectPicker.all_drives') : i18nT('components.projectPicker.back')} onClick={goUp} className="p-1 text-muted hover:text-text rounded hover:bg-bg-hover shrink-0 flex items-center gap-0.5" title={atDriveRoot ? i18nT('components.projectPicker.all_drives') : i18nT('components.projectPicker.back_to', { path: browseParent })}>
                <ChevronLeft size={16} />
                <span className="text-[11px] font-medium pr-1">{atDriveRoot ? i18nT('components.projectPicker.all_drives') : i18nT('components.projectPicker.back')}</span>
              </button>
            )}
            <input
              ref={inputRef}
              autoFocus
              type="text"
              role="combobox"
              aria-expanded={true}
              aria-label={i18nT('components.projectPicker.project_directory_path')}
              aria-controls="pp-browse-list"
              aria-activedescendant={filteredBrowse.length ? `pp-dir-${browseSel}` : undefined}
              placeholder={listing === 'drives' ? i18nT('components.projectPicker.path_to_project_drive') : i18nT('components.projectPicker.path_to_project')}
              value={input}
              onChange={e => {
                setInput(e.target.value); setListFailure(null)
                // A keystroke retires every listing still in flight: a drive list
                // answering now would run `setInput('')` and erase what was just
                // typed before its own auto-drill fires (GPT review on #11424).
                listingSeq.current++
              }}
              {...ime.bindComposition()}
              onKeyDown={e => {
                const n = filteredBrowse.length
                const commit = () => { if (!canCommit) return; const p = input.trim() || browsePath; if (p) select(p) }
                if (e.key === 'ArrowDown') { e.preventDefault(); setBrowseSel(s => (n ? Math.min(s + 1, n - 1) : 0)) }
                else if (e.key === 'ArrowUp') { e.preventDefault(); setBrowseSel(s => Math.max(s - 1, 0)) }
                else if (e.key === 'Enter') {
                  // Rule 2: the handler also carries the arrow keys, so only the
                  // Enter path is claimed — arrow navigation stays untouched.
                  if (!ime.claimEnter(e)) return
                  if (e.metaKey || e.ctrlKey) commit()                               // ⌘/Ctrl+Enter commits the current dir
                  else if (n > 0 && filteredBrowse[browseSel]) browse(filteredBrowse[browseSel].path)  // Enter drills into the highlighted folder
                  else commit()                                                       // nothing to drill into -> commit typed path
                }
                else if (e.key === 'ArrowLeft' && e.currentTarget.selectionStart === 0 && e.currentTarget.selectionEnd === 0 && canGoUp) {
                  e.preventDefault(); goUp()                                          // caret at start -> go to parent (or the drive list)
                }
                else if (e.key === 'Escape') {
                  // This input is a composable free-text path field. An
                  // Escape the IME owns is cancelling the candidate
                  // list, not leaving the picker — acting on it would close the
                  // popover and yank focus mid-composition. `claimKey` claims
                  // through this input's own tracked latch (the
                  // `bindComposition` spread above feeds it) and owns the
                  // whole decline: native consumption per the latch contract,
                  // and the synthetic propagation stop React ancestors read.
                  if (!ime.claimKey(e)) return
                  e.preventDefault(); onOpenChange(false); btnRef?.current?.focus()
                }
              }}
              className="flex-1 min-w-0 bg-bg-elevated border border-border rounded px-2 py-1.5 text-[13px] font-mono text-text placeholder:text-muted focus:outline-hidden focus-visible:border-accent"
            />
            {/* Out of the Tab order: it acts on mousedown only, and Enter in the field is its keyboard path. */}
            <button tabIndex={-1} disabled={!canCommit} onMouseDown={e => { e.preventDefault(); if (canCommit) select(input.trim() || browsePath) }} className="px-2 py-1 text-[11px] bg-accent/20 text-accent rounded hover:bg-accent/30 disabled:opacity-40 disabled:cursor-not-allowed shrink-0">{i18nT('components.projectPicker.select')}</button>
          </div>
          {/* Favourite the directory the pane is ON, without committing it as the project. Its
              own row, labelled, rather than a third control beside Back and Select. Gated on
              there BEING one: the drive list has no path of its own, and a typed path that has
              not listed yet is not a directory the gateway would accept. The same row carries
              New folder, which makes a folder in that directory, for the same reason. */}
          {browsePath && (
            <div className="px-2 py-0.5 border-b border-border flex items-center gap-1">
              <FavoriteStar
                path={browsePath}
                on={favoriteSet.has(browsePath)}
                busy={favoriteBusy === browsePath}
                onToggle={toggleFavorite}
                testId="pp-browse-star"
                labelled
                className="min-w-0"
              />
              <NewFolderToggle open={newFolderOpen} onToggle={() => (newFolderOpen ? closeNewFolder() : setNewFolderOpen(true))} />
            </div>
          )}
          {browsePath && newFolderOpen && (
            <NewFolderForm
              parent={browsePath}
              ime={ime}
              // Listing the new folder closes the field (the pane's directory changed) and puts
              // its path in the field above, so Select commits it.
              onCreated={path => { inputRef.current?.focus(); browse(path) }}
              onCancel={closeNewFolder}
            />
          )}
          {browseNotice && (
            <div className="px-3 py-2 border-b border-border flex items-center gap-2" aria-busy={noticeRetry?.busy || undefined}>
              {/* No hand-off unless the mount opts in (`errorHandoff`): three
                  of the four callers float this popover over an unsaved draft —
                  FolderConfigModal's folder form (name, colour, tags,
                  directory), RepoSettings' repo form, an app page through the
                  App SDK's export — and the hand-off would navigate away from it. ChatPage
                  opts in; its composer draft is persisted. When on, the popover
                  closes itself so it does not float over the chat it hands to. */}
              <ErrorNotice
                variant="inline"
                className="whitespace-normal flex-1 min-w-0"
                askAgent={errorHandoff}
                onHandoff={() => onOpenChange(false)}
                report={browseNotice.report}
                message={browseNotice.message}
                testId={browseNotice.testId}
              />
              {noticeRetry && (
                // Inert-but-focusable while its re-ask is out, like WorkspacePicker's Retry:
                // `aria-disabled` plus the in-handler guard, NOT `disabled`, which blurs it.
                <button
                  type="button"
                  onClick={noticeRetry.run}
                  aria-disabled={noticeRetry.busy || undefined}
                  className="px-2 py-1 text-[11px] bg-accent/20 text-accent rounded hover:bg-accent/30 shrink-0 aria-disabled:opacity-50"
                >
                  {noticeRetry.busy ? i18nT('components.projectPicker.retrying') : i18nT('components.projectPicker.retry')}
                </button>
              )}
            </div>
          )}
          <div id="pp-browse-list" role="listbox" aria-label={i18nT('components.projectPicker.subdirectories')} className="overflow-y-auto flex-1 min-h-0">
            {!shownListingFailed && filteredBrowse.length === 0 && <div className="px-3 py-4 text-[12px] text-muted text-center">{i18nT('components.projectPicker.no_subdirectories')}</div>}
            {filteredBrowse.map((d, i) => (
              <button
                key={d.path}
                role="option"
                aria-selected={i === browseSel}
                id={`pp-dir-${i}`}
                tabIndex={-1}
                ref={el => { browseItemRefs.current[i] = el }}
                className={`w-full text-left px-3 py-1.5 flex items-center gap-2 cursor-pointer transition-colors ${i === browseSel ? 'bg-bg-hover' : 'hover:bg-bg-hover'}`}
                onMouseMove={e => { if (browsePointerMoved(e)) setBrowseSel(i) }}
                onClick={() => browse(d.path)}
              >
                <FolderOpen size={12} className="text-accent shrink-0" />
                <span className="text-[13px] font-mono text-text truncate">{d.name}</span>
                <ChevronRight size={12} className="text-muted ml-auto shrink-0" />
              </button>
            ))}
          </div>
        </div>
      )}
      {nativePickReady && (
        <div className="px-2 py-1.5 border-t border-border shrink-0 flex flex-col gap-1.5">
          {/* Why the last pick produced no project, told where the user just clicked. The
              hand-off follows the mount's opt-in (`errorHandoff`), as every other notice here. */}
          {nativePickError && (
            <ErrorNotice
              variant="inline"
              className="whitespace-normal px-1"
              askAgent={errorHandoff}
              onHandoff={() => onOpenChange(false)}
              report={nativePickError.report}
              message={nativePickError.message}
              testId="pp-native-pick-error"
            />
          )}
          {/* The desktop app's OS-native folder chooser, on every tab. Shown only where the shell
              confirmed a pick can work; everywhere else the panes above are the whole picker.
              A bordered resting state so it reads as a control; dimmed only while its dialog (or
              the listing that checks the answer) is out, and inert then like the Retry control:
              `aria-disabled` plus the in-handler guard. Browse's Tab trap reaches it, so its
              Escape closes the picker like the pane's buttons. */}
          <button
            type="button"
            onClick={pickNative}
            onKeyDown={escapeClosesPicker}
            aria-disabled={nativePickBusy || undefined}
            className="w-full px-2 py-1.5 text-[12px] text-text bg-bg-hover/60 border border-border rounded hover:bg-bg-hover flex items-center justify-center gap-1.5 aria-disabled:opacity-50 aria-disabled:cursor-progress"
          >
            <FolderSearch size={13} className="shrink-0 text-accent" />
            <span className="truncate">{i18nT('components.projectPicker.system_folder_picker')}</span>
          </button>
        </div>
      )}
      {footer && (
        // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- a focus tracker, not an activatable control: it only notes that focus is inside the footer so the list navigators stand down, and every control inside is the footer's own input or button.
        <div
          className="contents"
          onFocus={() => setFooterFocused(true)}
          onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setFooterFocused(false) }}
        >
          {footer}
        </div>
      )}
    </div>
  }</OverlayPortal>
}
