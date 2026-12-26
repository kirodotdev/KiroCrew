import { useEffect, useRef, useState, type MutableRefObject } from 'react'
import { useMutation } from '@tanstack/react-query'
import { X, Plus, Split, Loader2, Circle } from 'lucide-react'
import { SplitGlyph } from './SplitGlyph'
import ErrorNotice from './ErrorNotice'
import { api, ApiError } from '../api/client'
import SessionGridLayout from './SessionGridLayout'
import ChatPane, { type PaneLeading } from './ChatPane'
import type { CapabilityFix } from '../pages/chat/ErrorCard'
import { useSessionGrid, type GridLeaf, type SplitDir } from '../hooks/useSessionGrid'
import { emitSlotFocused, endSplitPaneFocus } from '../hooks/useWebSocket'
import PaneDim from './PaneDim'
import { byRecentActivity } from '../utils/slotRecency'

import { i18nT } from '../i18n/t'
import { forkFailureNoticeOffsite } from '../utils/forkFailure'
import type { ForkFailureNotice } from '../utils/forkFailure'
import { errMessage } from '../utils/thunkError'
import { includesFolded } from '../utils/fuzzyMatch'
import { sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import { useAppDispatch, useAppSelector } from '../store'
import { selectAwaitsSocketList } from '../store/dashboardSlice'
import { requestSlotFolderOpen } from '../store/chatSlice'
import { crewModeView } from '../lib/crewMode'
import { isSplitChord } from '../hooks/splitChord'
import { platformShortcut } from '../utils/platform'
import type { PaneDraftHost } from '../utils/chatPaneDrafts'
type Slot = {
  key: string
  /** Set on a Crew Mode worker: the root it works for. */
  crew_root?: string
  title?: string
  running?: boolean
  pending_approval?: boolean
  /** The agent asked something and is waiting on the answer: sorted and marked
   *  with the owed decisions rather than with idle sessions. */
  needs_input?: boolean
  /** Asks the agent pinned for the person: marked in their own ink, below a live question. */
  waiting_on_you?: readonly unknown[]
  messages?: number
  agent?: string
  last_activity_ts?: string
  forked_from?: string | null
}

/**
 * SessionGridView — native in-place "terminal split" surface (no app shell).
 *
 * Renders the recursive split tree from useSessionGrid directly in the chat area
 * (NOT an overlay, and with NO "Session Grid · Exit" chrome). Each leaf is a live
 * <ChatPane> (session) or a picker (placeholder); split the focused pane right (⌘D)
 * or down (⬓ button), drag the dividers to resize, close a pane to let siblings
 * reflow. The split exists ONLY while it is a real multi-cell layout: entering
 * always seeds [current session | empty placeholder] in place, and closing back
 * down to a single session hands that session to the native single-chat surface
 * (onCollapse) — so a lone pane is never rendered with grid chrome.
 */
export default function SessionGridView({
  onClose,
  onCollapse,
  seedSlot,
  seedDir,
  openSideChat,
  leading,
  onFileOpen,
  onFolderOpen,
  onOpenCrewTab,
  onOpenCapabilities,
  paneDropRef,
  noSignIn,
  carryHostDraft,
  draftHost,
}: {
  /** Leave split mode entirely (everything closed, or a lone empty placeholder). */
  onClose: () => void
  /** Down to a single session pane → return to the native single-chat surface on
   *  that session (the grid never shows a 1-pane chrome). `gesture` is true only
   *  for a pane's own open-full click; the grid collapsing itself after a close or
   *  a prune is not the user opening that chat (#23564). */
  onCollapse: (slot: string, anchorTs?: string, anchorMid?: string, gesture?: boolean) => void
  seedSlot?: string | null
  /** Where the fresh picker opens when `seedSlot` has no saved layout to restore:
   *  beside the session ('right', the default) or below it ('down'). */
  seedDir?: SplitDir
  /** Bring the host's Side Chat surface on screen for a pane's slot — what the
   *  selection toolbar's Ask needs. The grid owns no Side Chat of its own
   *  (the host's activity panel does), so without it panes offer Quote only. */
  openSideChat?: (slot: string) => boolean | void | Promise<boolean | void>
  /** The host's sessions-sidebar toggle lives at the surface's top-left. The
   *  geometric top-left pane either reserves its column (`inset`, desktop) or
   *  renders it inline (`control`, mobile) — see ChatPane's `leading`. */
  leading?: PaneLeading
  /** Open a file in the host's file viewer for every pane (#9487). The host
   *  opener accepts a `slot` override so each pane can stamp the opened tab
   *  with ITS OWN session, not the host's active one — a file opened from a
   *  non-focused pane in split view must bind to that pane's slot (#9921). */
  onFileOpen?: (path: string, opts?: { line?: number; endLine?: number; slot?: string | null }) => void
  /** The folder twin of `onFileOpen`, stamped with each pane's slot the same way. */
  onFolderOpen?: (path: string, opts?: { slot?: string | null }) => void
  /** The host's single Crew Mode dispatch-notice reveal, forwarded to each pane
   *  so a split pane uses the SAME reveal path as the single-chat surface. */
  onOpenCrewTab?: (slot: string) => void
  /** Every pane's `onOpenCapabilities`: the host's opener for a bot's settings. */
  onOpenCapabilities?: (member: string, fix: CapabilityFix) => void
  /** Set while mounted to "show `slot` in pane `leafId` and focus it", for the
   *  sessions sidebar's drop on a pane. */
  paneDropRef?: MutableRefObject<((leafId: string, slot: string) => void) | null>
  /** Every pane's `noSignIn` (the host's embedded or popout chat). */
  noSignIn?: boolean
  /** Every pane's `carryHostDraft` (the host page's own drafts). */
  carryHostDraft?: (from: string, next: string) => void
  /** Every pane's `draftHost` (the host page's own drafts). */
  draftHost?: PaneDraftHost
}) {
  const grid = useSessionGrid(seedSlot)
  const { fillLeaf, setFocused } = grid
  useEffect(() => {
    if (!paneDropRef) return
    paneDropRef.current = (leafId, slot) => { fillLeaf(leafId, { kind: 'session', slot }); setFocused(leafId) }
    return () => { paneDropRef.current = null }
  }, [paneDropRef, fillLeaf, setFocused])

  // On entry, restore this anchor's persisted layout if one exists (useSessionGrid
  // loaded it from splitLayoutStore); otherwise seed [current session | placeholder]
  // in place. Either way ⌘D opens the split of the session you're looking at.
  const seededRef = useRef(false)
  useEffect(() => {
    if (!seededRef.current) {
      seededRef.current = true
      if (grid.isEmpty) grid.seedFromSession(seedSlot ?? null, seedDir)
      return
    }
    // Collapse rules — the grid only lives while it's a real (multi-cell) split:
    //  • 0 leaves            → user closed everything → leave split.
    //  • 1 leaf, a session   → return to native single chat on that session.
    //  • 1 leaf, placeholder → no session left → leave split.
    const ls = grid.leaves
    if (ls.length === 0) {
      onClose()
    } else if (ls.length === 1) {
      const only = ls[0]
      if (only.kind === 'session' && only.slot) onCollapse(only.slot)
      else onClose()
    }
  }, [grid.leaves]) // eslint-disable-line react-hooks/exhaustive-deps

  // ⌘D / Ctrl+D splits the focused pane RIGHT. ⌘⇧D is not page-cancelable in a
  // browser tab (Chrome reserves it), so split-down is the on-pane ⬓ button only.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isSplitChord(e)) return
      const ids = grid.leaves.map((l) => l.id)
      const target = grid.focusedId && ids.includes(grid.focusedId) ? grid.focusedId : ids[0]
      if (!target) return
      e.preventDefault()
      grid.splitLeaf(target, 'right')
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the three fields read are listed individually; `useSessionGrid` returns a fresh object literal every render, so depending on `grid` itself would rebind the document listener on every render while covering nothing these deps miss
  }, [grid.focusedId, grid.leaves, grid.splitLeaf])

  // The list the socket keeps (`useSlotListSync`), as the sidebar reads it: no timer of its own.
  const slots: Slot[] = useAppSelector((s) => s.dashboard.slots)
  // A row the store holds before any whole list arrived (a resume or create), or a
  // list the gateway labels partial while it restores, names too few sessions to prune by.
  // So may a list read over HTTP before this socket sent its own: it carries no label.
  const slotsComplete = useAppSelector((s) =>
    s.dashboard.slotsLoaded && !s.dashboard.slotsListPartial && !selectAwaitsSocketList(s) && !s.dashboard.slotsListUnconfirmed)

  // Once the slot list loads, heal a restored layout: drop panes whose session was
  // deleted/archived while away. Runs once (the first complete, non-empty list).
  const prunedRef = useRef(false)
  useEffect(() => {
    if (prunedRef.current || !slotsComplete || slots.length === 0) return
    prunedRef.current = true
    grid.pruneAgainst(slots.map((s) => s.key))
    // Depend on the stable pruneAgainst callback (useCallback []), not the whole grid
    // object (new literal each render) — avoids re-scheduling the effect every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- see above: `grid` is a new literal every render and `pruneAgainst` is the only member this effect calls
  }, [slots, slotsComplete, grid.pruneAgainst])

  // Fork source = the focused session pane, else the first session pane in the grid.
  const focusedLeaf = grid.leaves.find((l) => l.id === grid.focusedId)
  // Split view keeps its own local focus model (pane focus never routes
  // through Redux activeSlot), so pane focus must report the slot-focused
  // intent signal itself for resume prefetch to cover already-mounted panes.
  const focusedPaneSlot = focusedLeaf?.kind === 'session' ? (focusedLeaf.slot ?? null) : null
  useEffect(() => {
    // Unconditional: a placeholder pane taking focus must emit the null
    // (blur) frame so the server cancels this connection's pending prefetch,
    // matching the visibilitychange blur semantics.
    emitSlotFocused(focusedPaneSlot)
  }, [focusedPaneSlot])
  // Leaving split view hands the reveal's re-announce back to activeSlot.
  useEffect(() => endSplitPaneFocus, [])
  const forkSourceSlot =
    focusedLeaf?.kind === 'session' && focusedLeaf.slot
      ? focusedLeaf.slot
      : grid.leaves.find((l) => l.kind === 'session' && l.slot)?.slot
  // The name the Fork tooltip and the refused-fork notice show: "Untitled
  // session" for an untitled source, never its raw slot key. A source missing
  // from the slot list leaves this unset, so those fall back to the key.
  const forkSourceRow = forkSourceSlot ? slots.find((s) => s.key === forkSourceSlot) : undefined
  const forkSourceTitle = forkSourceRow ? sessionDisplayTitle(forkSourceRow) : undefined

  const renderLeaf = (leaf: GridLeaf, ownsTopLeft: boolean) => {
    const paneLeading = ownsTopLeft ? leading : undefined
    if (leaf.kind === 'session' && leaf.slot) {
      // Slot-bound opener (#9921): the host hands ONE opener to every pane, but
      // each pane owns a different session. Stamp the opened tab with THIS
      // pane's slot so a file opened from a non-focused pane binds to that
      // pane's chat (comment submissions, involvement breadcrumbs) instead of
      // the host's active slot. ChatPane's `onFileOpen` only ever forwards a
      // path (its transcript passes no opts today), so the pane slot is added
      // here, at the one place that knows which pane this is.
      const paneSlot = leaf.slot
      const openFileForPane = onFileOpen
        ? (path: string, opts?: { line?: number; endLine?: number }) => onFileOpen(path, { ...opts, slot: paneSlot })
        : undefined
      const openFolderForPane = onFolderOpen ? (path: string) => onFolderOpen(path, { slot: paneSlot }) : undefined
      // The single-chat composer is not mounted in split view, so the grid
      // hands the "Start Dictation with a Key" binding to exactly one pane:
      // the one that last took focus (a click or a focus move into it). A
      // placeholder holding focus leaves no pane armed, since it has no
      // composer to dictate into.
      const focused = grid.focusedId === leaf.id
      return (
        <ChatPane
          // A pane given another session (a sidebar drop) starts fresh, as a pick does.
          key={leaf.slot}
          slotKey={leaf.slot}
          focused={focused}
          pushToTalk={focused}
          onFocus={() => grid.setFocused(leaf.id)}
          onRemove={() => grid.closeLeaf(leaf.id)}
          onSplitRight={() => grid.splitLeaf(leaf.id, 'right')}
          onSplitDown={() => grid.splitLeaf(leaf.id, 'down')}
          onOpenFull={(slot, anchorTs, anchorMid) => onCollapse(slot, anchorTs, anchorMid, true)}
          // A memory-mode switch's replacement session takes this pane's place.
          onReplaceSession={(slot) => grid.fillLeaf(leaf.id, { slot })}
          carryHostDraft={carryHostDraft}
          draftHost={draftHost}
          onSessionOpen={(slot) => onCollapse(slot, undefined, undefined, true)}
          openSideChat={openSideChat}
          leading={paneLeading}
          onFileOpen={openFileForPane}
          onFolderOpen={openFolderForPane}
          onOpenCrewTab={onOpenCrewTab}
          onOpenCapabilities={onOpenCapabilities}
          noSignIn={noSignIn}
        />
      )
    }
    if (leaf.kind === 'terminal') {
      // Phase 2 — terminal panes (xterm/PTY) not wired yet.
      return (
        <div className="h-full flex items-center justify-center text-muted text-[12px] border border-border rounded-lg m-1">
          {i18nT('components.sessionGridView.terminal_pane_coming_in_phase_2')}
        </div>
      )
    }
    return (
      <PlaceholderPane
        slots={slots}
        occupied={grid.occupiedSlots}
        forkSourceSlot={forkSourceSlot}
        forkSourceTitle={forkSourceTitle}
        focused={grid.focusedId === leaf.id}
        onFocus={() => grid.setFocused(leaf.id)}
        onPick={(slot) => grid.fillLeaf(leaf.id, { kind: 'session', slot })}
        onCancel={() => grid.closeLeaf(leaf.id)}
        onSplitRight={() => grid.splitLeaf(leaf.id, 'right')}
        onSplitDown={() => grid.splitLeaf(leaf.id, 'down')}
        leading={paneLeading}
      />
    )
  }

  return (
    <div className="flex flex-col flex-1 min-h-0 bg-bg">
      {/* No app chrome — the split tree IS the chat surface. Per-pane headers carry
          the split/close controls; closing down to one session returns to native
          single chat (onCollapse). */}
      {grid.tree ? (
        <div className="flex-1 min-h-0 p-0.5">
          <SessionGridLayout node={grid.tree} renderLeaf={renderLeaf} onResize={grid.resize} />
        </div>
      ) : (
        <div className="flex-1 flex items-center justify-center text-muted text-sm">{i18nT('components.sessionGridView.loading')}</div>
      )}
    </div>
  )
}

function PlaceholderPane({
  slots,
  occupied,
  forkSourceSlot,
  forkSourceTitle,
  focused,
  onFocus,
  onPick,
  onCancel,
  onSplitRight,
  onSplitDown,
  leading,
}: {
  slots: Slot[]
  occupied: string[]
  forkSourceSlot?: string
  forkSourceTitle?: string
  focused?: boolean
  onFocus: () => void
  onPick: (key: string) => void
  onCancel: () => void
  onSplitRight: () => void
  onSplitDown: () => void
  leading?: PaneLeading
}) {
  const [search, setSearch] = useState('')
  const [forkError, setForkError] = useState<ForkFailureNotice | null>(null)
  const [createError, setCreateError] = useState('')
  const dispatch = useAppDispatch()
  // Same key and shape the transcript path reads, so the two share one cache entry
  const createSession = useMutation({
    // The person's own New session: it starts on their stored approval mode.
    mutationFn: () => api.createChatSlot(undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, true),
    onMutate: () => setCreateError(''),
    onSuccess: (r: { key?: string }) => {
      if (r?.key) onPick(r.key)
    },
    // A refused create (the memory store still starting, a rate limit) must say
    // so: the spinner stopping alone reads as nothing having happened.
    onError: (err) => setCreateError(errMessage(err) || i18nT('pages.chatPage.unknown_error')),
  })
  const forkSession = useMutation({
    mutationFn: () => api.forkChatSlot(forkSourceSlot as string),
    onSuccess: (r: { ok?: boolean; key?: string; folder_id?: string | null }) => {
      // The refused condition is over. The cell usually unmounts with the new pane, so
      // this matters for the case where it does not: a success that opens no tab.
      setForkError(null)
      if (r?.ok && r.key) {
        onPick(r.key)
        // The pane shows the child; its sidebar row sits in the source's folder,
        // which can be collapsed. Open that path, as the other fork entries do.
        dispatch(requestSlotFolderOpen({ key: r.key, folder_id: r.folder_id }))
      }
    },
    // A refused fork must not read as a no-op: the only other signal is the spinner
    // stopping, which is indistinguishable from success that opened no tab.
    onError: (err) => {
      setForkError(
        forkFailureNoticeOffsite(
          err instanceof ApiError ? err.body : '',
          errMessage(err),
          false,
          // Several panes can be visible and the source is the focused one, so the copy
          // names it. Same fallback as the Fork button's own tooltip above.
          forkSourceTitle || forkSourceSlot,
        ),
      )
    },
  })

  // A Crew Mode worker is its conductor's to show, never offered as a pane here
  // (edge review R2 F4); a pane already showing one is kept (pruneAgainst reads
  // the full list).
  const available = crewModeView(slots)
    .filter((s) => !occupied.includes(s.key))
    .filter(
      (s) =>
        !search.trim() || includesFolded((s.title || '') + s.key + (s.agent || ''), search),
    )
    .sort((a, b) => {
      if (!!a.pending_approval !== !!b.pending_approval) return a.pending_approval ? -1 : 1
      // An unanswered agent question ranks with the other owed decisions, above
      // running sessions: this list is what a user picks a pane's session from,
      // and the ones waiting on them are the ones worth opening first.
      if (!!a.needs_input !== !!b.needs_input) return a.needs_input ? -1 : 1
      if (!!a.waiting_on_you?.length !== !!b.waiting_on_you?.length) return a.waiting_on_you?.length ? -1 : 1
      if (!!a.running !== !!b.running) return a.running ? -1 : 1
      // Compare INSTANTS, not the timestamp text: `last_activity_ts` is the raw
      // transcript `ts`, which is not guaranteed to be one format, so a string
      // compare can order a later session first. See `utils/slotRecency`.
      return byRecentActivity(a, b)
    })

  const ctrlBtn =
    'shrink-0 p-1 rounded text-muted hover:text-text hover:bg-bg-hover cursor-pointer bg-transparent border-none transition-colors'

  return (
    <div
      onMouseDownCapture={onFocus}
      className={`relative flex flex-col h-full border-[1.5px] border-dashed rounded-lg bg-bg overflow-hidden m-1 ${focused ? 'border-accent' : 'border-border'}`}
    >
      {/* Leading edge (#10585): the geometric top-left pane stands in for the
          single-chat title row. `inset` clears the shell's stationary sidebar
          toggle: this card starts at container x 8 (2px grid inset + 4px
          margin + 1.5px border), the toggle spans container x 8..36, so the
          hairline sits at container 44 = pane 36 and the row's content starts
          at container 52 = pane 44 — the same columns the single-chat row uses
          (its left-[52px] / pl-[60px] are measured from container x -8).
          `control` renders the toggle inline ahead of the search field. */}
      <div className={`relative flex items-center gap-1 py-2 pr-2 group-data-[split-top-right]/split-pane:pr-rail-offset-2 border-b border-border transition-[padding-left] duration-[240ms] [transition-timing-function:cubic-bezier(.32,.72,0,1)] ${leading?.inset ? 'pl-[44px]' : 'pl-2 group-data-[split-top-left]/split-pane:pl-rail-offset-2'}`}>
        {leading?.inset && <span aria-hidden="true" data-pane-leading-divider className="absolute left-[36px] top-1/2 -translate-y-1/2 w-px h-5 bg-border" />}
        {leading?.control}
        <input
          autoFocus={focused}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder={i18nT('components.sessionGridView.search_sessions')}
          aria-label={i18nT('components.sessionGridView.search_sessions')}
          className="flex-1 min-w-0 bg-bg-elevated border border-border rounded px-2 py-1 text-[13px] text-text placeholder:text-muted outline-hidden focus-visible:border-accent"
        />
        <button onClick={onSplitRight} title={i18nT('components.sessionGridView.split_right_d', { shortcut: platformShortcut('Cmd+D') })} aria-label={i18nT('components.sessionGridView.split_right')} className={ctrlBtn}>
          <SplitGlyph />
        </button>
        <button onClick={onSplitDown} title={i18nT('components.sessionGridView.split_down')} aria-label={i18nT('components.sessionGridView.split_down')} className={ctrlBtn}>
          <SplitGlyph down />
        </button>
        <button
          onClick={onCancel}
          title={i18nT('components.sessionGridView.close_cell')}
          aria-label={i18nT('components.sessionGridView.close_cell')}
          className="shrink-0 p-1 rounded text-muted hover:text-danger-text hover:bg-danger/10 cursor-pointer bg-transparent border-none transition-colors"
        >
          <X size={14} />
        </button>
      </div>
      {/* After the header so the header stays the first child (tests locate it
          that way); absolute, so order does not change what paints where. */}
      <PaneDim dimmed={!focused} />

      {/* Below the pane's own chrome, so a refusal reads as being about this cell's
          content rather than about the toolbar it would otherwise displace. */}
      <ErrorNotice
        message={forkError?.message}
        report={forkError?.report}
        onDismiss={() => setForkError(null)}
        askAgent
        className="mx-2 mt-2 mb-0"
        testId="grid-fork-error"
      />
      <ErrorNotice
        message={createError || undefined}
        onDismiss={() => setCreateError('')}
        askAgent
        className="mx-2 mt-2 mb-0"
        testId="grid-create-error"
      />

      {/* Three creation entry points (Terminal arrives in Phase 2). */}
      <div className="flex gap-1.5 px-2 py-2 group-data-[split-top-left]/split-pane:pl-rail-offset-2 group-data-[split-top-right]/split-pane:pr-rail-offset-2 border-b border-border">
        <button
          disabled={createSession.isPending}
          onClick={() => createSession.mutate()}
          className="flex-1 inline-flex items-center justify-center gap-1 text-[12px] font-semibold text-accent bg-accent/10 rounded px-2 py-1.5 cursor-pointer border-none hover:bg-accent/20 disabled:opacity-50 transition-colors"
        >
          {createSession.isPending ? <Loader2 size={13} className="animate-spin" /> : <Plus size={13} />} {i18nT('components.sessionGridView.new_session')}
        </button>
        <button
          disabled={!forkSourceSlot || forkSession.isPending}
          onClick={() => forkSession.mutate()}
          title={forkSourceSlot ? i18nT('components.sessionGridView.fork_child_session', { name: forkSourceTitle || forkSourceSlot }) : i18nT('components.sessionGridView.no_session_to_fork_yet')}
          className="flex-1 inline-flex items-center justify-center gap-1 text-[12px] font-semibold text-text border border-border rounded px-2 py-1.5 cursor-pointer bg-transparent hover:bg-bg-hover disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
        >
          {forkSession.isPending ? <Loader2 size={13} className="animate-spin" /> : <Split size={13} />} {i18nT('components.sessionGridView.fork')}
        </button>
      </div>

      <div className="flex-1 overflow-y-auto">
        {available.length === 0 ? (
          <div className="text-[12px] text-muted p-3 text-center">{i18nT('components.sessionGridView.no_matching_sessions')}</div>
        ) : (
          available.map((s) => (
            <button
              key={s.key}
              onClick={() => onPick(s.key)}
              className="w-full text-left px-3 py-2 hover:bg-bg-elevated text-[13px] cursor-pointer flex items-center gap-2 border-none bg-transparent text-text"
            >
              <Circle
                size={10}
                className={`shrink-0 ${s.pending_approval ? 'fill-warn text-warn' : s.needs_input ? 'fill-info text-info' : s.waiting_on_you?.length ? 'fill-aim text-aim' : s.running ? 'fill-ok text-ok' : 'fill-muted text-muted'}`}
              />
              <span className="truncate flex-1">{sessionDisplayTitle(s)}</span>
              <span className="text-[11px] text-muted shrink-0">{s.messages ?? 0} {i18nT('components.sessionGridView.msgs')}</span>
            </button>
          ))
        )}
      </div>
    </div>
  )
}
