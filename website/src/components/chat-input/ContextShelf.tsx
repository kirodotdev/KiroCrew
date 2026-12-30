import { lazy, Suspense, useCallback, useId, useLayoutEffect, useRef, useState } from 'react'
import { offlineProps } from '../../utils/offline'
import { usePaneOnline } from '../../lib/offlineReading'
import { Trans } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { Bot, Loader2 } from 'lucide-react'
import { api } from '../../api/client'
import { crewLogProjectionsKey } from '../../hooks/useWebSocket'
import { useAppSelector } from '../../store'
import { selectPendingTurn, selectSlotStreamState, selectSlotTurnRunning } from '../../store/chatSlice'
import { slotRowByKey } from '../../store/slotIndex'
import { isOwnerOnlyRefusal } from '../sessionEnvironmentHooks'
import AppIcon from '../AppIcon'
import ContextBar, { contextTip, contextColor, composeContextReadout, contextPctClamped, fmtTokens } from '../ContextBar'
import ErrorBoundary from '../ErrorBoundary'
import ErrorNotice from '../ErrorNotice'
import { Btn, Slider } from '../ui'
import { Popover, PopoverContent, PopoverTrigger } from '../ui/popover'
import { effortLabel } from '../../lib/effort'
import { acpBackendName } from '../../api/acpBackend'
// Only a session on another harness than the install's draws it, so its brand
// assets stay out of the chat bundle.
const HarnessLogo = lazy(() => import('../HarnessLogo').then(m => ({ default: m.HarnessLogo })))
const harnessMarkPlaceholder = <span className="inline-block w-[13px] h-[13px]" aria-hidden="true" />
import { fmtPercent } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { ComposerControl } from '../composerControl'
import { usePressActivation } from '../../hooks/usePressActivation'
import { useActionShortcutHint } from '../../hooks/useActionShortcutHint'
import { IS_MAC } from '../../hooks/useKeyboardShortcuts'
import type { ChatInputProps } from './props'
import type { MemorySource } from '../../lib/agentMemorySource'
import { withMemorySource } from '../../utils/agentLabel'
import { harnessManagedNoteBackend, type useAutoCompactThreshold } from './autoCompact'
import { uiLocation } from '../../uiLocations/uiLocation'
import { useGuidePredicate } from '../../guide/guidePredicates'
import { appRegistryPrefetchHandlers } from '../appRegistryPrefetch'

/* The context shelf under the composer: its measured width (which collapses
   the chips to icons) and the controls that stand on it -- app session
   controls, the agent chip, the context readout with its popover, and the
   model chip. The shelf row and the project pill are the composer's own. */
export function useShelfMeasure() {
  // Shelf responsiveness: measure the shelf row width and collapse chips to
  // icon-only (agent/project) + drop the model effort label when space is tight.
  // Truncation handles the in-between cases. Only the width's band is state,
  // not the width: the shelf resizes on every frame a side panel slides, and
  // a new number each frame re-rendered the whole composer each frame. The
  // last values are also kept in a ref and a setter runs only on a change: an
  // equal setState still schedules a composer render when React cannot bail
  // out early, which it often cannot mid-slide.
  const [shelfBand, setShelfBand] = useState<'wide' | 'narrow' | 'compact' | 'tiny'>('wide')
  const lastShelf = useRef<{ band: string; h: number }>({ band: 'wide', h: 32 })
  // Border-box height of the shelf, handed to `.glass-shelf::before` as
  // `--glass-shelf-h`: the fade under the shelf is positioned against the
  // dock's input-area wrapper (so it spans exactly the dock root, which already
  // stops short of the scrollbar gutter), not against the shelf, so it has to
  // be told how tall the shelf is to start at the pane's bottom edge. 32px is
  // the one-row shelf (pt-1 + h-7) for the first paint and for environments
  // without ResizeObserver.
  const [shelfHeight, setShelfHeight] = useState(32)
  const shelfRoRef = useRef<ResizeObserver | null>(null)
  const shelfRef = useCallback((el: HTMLDivElement | null) => {
    shelfRoRef.current?.disconnect()
    if (!el || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(entries => {
      const w = entries[0]?.contentRect.width
      // Below ~340px the labels no longer fit comfortably alongside the context
      // bar + model chip, so the chips (agent/project) collapse to icon-only.
      // A two-column split can leave under 200px per composer. The effort level
      // on the model chip is the only at-a-glance readout of what a turn runs
      // at, so it survives the compact collapse and drops only when even a
      // short word has no room (the picker the chip opens always shows the
      // level in force).
      // Between 340px and 440px the agent and project chips keep their labels
      // and need the room a harness name takes: the default agent and project
      // names beside a whole "Claude Code" fit from about 440px (measured, an
      // empty chat). In that band the model chip shows the harness mark only.
      if (typeof w === 'number') {
        const band = w < 220 ? 'tiny' : w < 340 ? 'compact' : w < 440 ? 'narrow' : 'wide'
        if (band !== lastShelf.current.band) { lastShelf.current.band = band; setShelfBand(band) }
      }
      const h = entries[0]?.borderBoxSize?.[0]?.blockSize ?? entries[0]?.target.getBoundingClientRect().height
      if (typeof h === 'number' && h > 0 && h !== lastShelf.current.h) { lastShelf.current.h = h; setShelfHeight(h) }
    })
    ro.observe(el)
    shelfRoRef.current = ro
  }, [])
  const shelfCompact = shelfBand === 'compact' || shelfBand === 'tiny'
  const shelfNarrow = shelfBand === 'narrow'
  const shelfTiny = shelfBand === 'tiny'
  return { shelfRef, shelfHeight, shelfCompact, shelfNarrow, shelfTiny }
}

/** The context popover: open state and its outside-click dismissal. */
export function useContextPopover() {
  const [ctxPopoverOpen, setCtxPopoverOpen] = useState(false)
  return { ctxPopoverOpen, setCtxPopoverOpen }
}

/** App-contributed session controls (`contributes.sessionControls`). */
export function SessionControlChips({ sessionControls, shelfCompact, onSessionControlClick }: {
  sessionControls: NonNullable<ChatInputProps['sessionControls']>
  shelfCompact: boolean
  onSessionControlClick: ChatInputProps['onSessionControlClick']
}) {
  return (
    <div className="flex items-center gap-2 min-w-0 shrink-0 pr-2 border-r border-border">
  {(sessionControls || []).map(sc => {
    /* State must not be carried by colour alone: `ok` and `warn` differ
       only by tint, which a colourblind user cannot separate and a
       screen reader never sees at all. Fold it into the accessible name,
       and APPEND the app's own tooltip rather than replacing the label —
       the label is what identifies the control, so it has to survive
       whatever the app reports about it. */
    const stateWord =
      sc.state === 'warn'
        ? i18nT('components.chatInput.session_control_needs_attention')
        : sc.state === 'ok'
          ? i18nT('components.chatInput.session_control_ready')
          : ''
    // The app's `detail` follows the manifest label on the chip itself, so
    // the label still names the control whatever the app reports.
    const shown = sc.detail
      ? i18nT('components.chatInput.session_control_chip_label', {
          label: sc.label,
          detail: sc.detail,
        })
      : sc.label
    const detail = sc.statusTooltip || stateWord
    const chipName = detail
      ? i18nT('components.chatInput.session_control_chip_label', {
          label: shown,
          detail,
        })
      : shown
    return (
    <button
      key={sc.key}
      /* No `font-mono`: same reasoning as the agent chip below — a
         control label is a label, not code, and pinning `var(--mono)`
         would make the shelf ignore the user's Font Family setting. */
      className={`inline-flex items-center gap-1.5 h-7 min-w-0 text-[12px] px-2.5 rounded-md bg-transparent hover:bg-[color-mix(in_srgb,var(--bg-elevated)_84%,var(--text))] transition-colors border-none cursor-pointer ${
        /* Open wins, so the chip you are pointing at always reads as
           the active one; otherwise the app's own state colours it. */
        sc.active
          ? 'text-accent'
          : sc.state === 'ok'
            ? 'text-ok'
            : sc.state === 'warn'
              ? 'text-warn'
              : 'text-muted hover:text-text'
      }`}
      onClick={e => onSessionControlClick?.(sc.key, e.currentTarget.getBoundingClientRect(), e.currentTarget)}
      // Marks the chip as part of its own popover for dismissal
      // purposes: mousedown fires before click, so without this the
      // host's outside-click closes the popover and the chip's toggle
      // then re-opens it — a flicker instead of a dismissal.
      data-session-control-chip=""
      // Opening a control loads its app bundle, which needs the app registry.
      {...appRegistryPrefetchHandlers}
      title={chipName}
      aria-label={chipName}
    >
      <AppIcon icon={sc.icon} size={13} />
      {!shelfCompact && <span className="truncate max-w-[140px]">{shown}</span>}
    </button>
    )
  })}
    </div>
  )
}

/** The agent chip. Chrome type: an agent name is a label, not code. `font-mono`
 *  would pin `var(--mono)`, which Settings → Display → Font Family writes only
 *  for OpenDyslexic, so for every other family it would make the shelf ignore
 *  the user's typeface. */
export function AgentChip({ agentName, agentLabel, agentIsInheritedDefault, agentMemory, agentSource, isRunning, shelfCompact, onAgentClick }: {
  agentName: string
  agentLabel?: string
  agentIsInheritedDefault?: boolean
  agentMemory?: MemorySource | null
  agentSource?: string
  isRunning: boolean
  shelfCompact: boolean
  onAgentClick: NonNullable<ChatInputProps['onAgentClick']>
}) {
  const agentOnline = usePaneOnline()
  // Opens on the mouse press (usePressActivation); keyboard and touch on click.
  const bindPress = usePressActivation()
  const press = bindPress<HTMLButtonElement>(el => onAgentClick(el.getBoundingClientRect(), el))
  // Inherited default: explain what the ` . default` marker means, on
  // hover (title) AND keyboard focus / screen readers (aria-label),
  // because the marker alone reads as opaque. No glyph, no
  // layout change -- text on demand. A pinned chip keeps the plain
  // switch hint; it has nothing to explain.
  // A same-name crewmate and custom agent read alike, so the chip says which
  // memory this session runs on, in the visible text and the spoken name both.
  // Null for every other agent, which leaves both unchanged.
  const spokenName = withMemorySource(agentName, agentMemory ?? null)
  const label = isRunning
    ? i18nT('components.chatInput.stop_the_current_response_to_switch_agents')
    : agentIsInheritedDefault
      ? i18nT('components.chatInput.agent_inherited_default', { name: spokenName })
      : i18nT('components.chatInput.agent', { name: spokenName })
  // The chip is the only visible place an agent switch happens, so it is where
  // the keyboard route to the same switch gets taught: a second tooltip line
  // naming the cycle chords. Spelled by a catalog string per platform, so it
  // is shown only while both chords are still the factory defaults; the live
  // chord reaches assistive tech through aria-keyshortcuts either way. Hidden
  // while a turn runs, when the chip itself is disabled.
  const nextHint = useActionShortcutHint('cycle-agent')
  const prevHint = useActionShortcutHint('cycle-prev-agent')
  const cycleLine = !isRunning && nextHint?.isFactory && prevHint?.isFactory
    ? i18nT(IS_MAC ? 'components.chatInput.agent_cycle_hint_mac' : 'components.chatInput.agent_cycle_hint')
    : null
  return (
    <button
      className={`inline-flex items-center gap-1.5 h-7 min-w-0 text-[12px] px-2.5 rounded-md bg-transparent hover:bg-[color-mix(in_srgb,var(--bg-elevated)_84%,var(--text))] transition-colors border-none cursor-pointer disabled:cursor-not-allowed disabled:hover:bg-transparent ${agentSource === 'package' ? 'text-[var(--aim)] hover:text-[var(--aim)]' : 'text-muted hover:text-text disabled:hover:text-muted'}`}
      {...press}
      disabled={isRunning}
      title={cycleLine ? `${label}\n${cycleLine}` : label}
      aria-label={label}
      aria-keyshortcuts={!isRunning && nextHint ? nextHint.ariaKeyshortcuts : undefined}
      {...(agentOnline ? {} : offlineProps(false, i18nT('utils.offline.switch_agents')))}
    >
      <Bot size={13} className="shrink-0 opacity-70" />
      {!shelfCompact && <span className="truncate max-w-[160px]">{withMemorySource(agentLabel ?? agentName, agentMemory ?? null)}</span>}
    </button>
  )
}

const tokenCount = (v: unknown): number => (typeof v === 'number' && v > 0 ? v : 0)

/** The share of a session's prompt the model read from its prompt cache, from
 *  the crew log's `usage` fold: cache reads over cache reads, cache writes and
 *  uncached input, which the fold keeps as separate counts. `null` when the
 *  session has no cache count at all, which is how a backend that reports none
 *  (kiro-cli) folds, so the popover shows nothing rather than an unmeasured 0%. */
function cacheHitRatio(folds: Record<string, unknown> | undefined): number | null {
  const tokens = (folds?.usage as { value?: { tokens?: Record<string, unknown> } } | undefined)?.value?.tokens
  const hits = tokenCount(tokens?.cache_read)
  const writes = tokenCount(tokens?.cache_write)
  if (hits + writes === 0) return null
  return hits / (hits + writes + tokenCount(tokens?.input))
}

/** The session's prompt-cache hit rate, in a group of its own under the window
 *  counts. It reads under the Crew log panel's key, so a pushed
 *  `session_projection` frame keeps an open popover current. A read with no cache
 *  counts (a backend that reports none) and the owner-only log's refusal of a
 *  Shared Crew guest draw nothing: the figure is optional. Any other failed read
 *  says so. */
function CacheHitRate({ slot }: { slot: string }) {
  const { data, error } = useQuery({
    queryKey: crewLogProjectionsKey(slot),
    queryFn: () => api.sessionCrewLogProjections(slot),
    // Cached reads never go stale here, so a turn that ended while the popover
    // was closed is picked up by reading again on every open.
    refetchOnMount: 'always',
  })
  // A failed re-read says so too, rather than leaving the previous rate up as current.
  if (error && !isOwnerOnlyRefusal(error)) {
    return (
      <div className="mt-2 pt-2 border-t border-border">
        {/* No hand-off: the composer draft below is unsaved. */}
        <ErrorNotice variant="inline" testId="cache-hit-rate-load-error" message={i18nT('components.chatInput.cache_hit_rate_load_failed')} />
      </div>
    )
  }
  const ratio = cacheHitRatio(data?.folds)
  if (ratio == null) return null
  return (
    <div className="mt-2 pt-2 border-t border-border" data-testid="context-cache-hit-rate">
      <div className="flex justify-between text-[11px] font-mono"><span className="text-muted">{i18nT('components.chatInput.cache_hit_rate')}</span><span className="text-text">{fmtPercent(ratio)}</span></div>
      <div className="text-[10px] text-muted">{i18nT('components.chatInput.cache_hit_rate_basis')}</div>
    </div>
  )
}

/** What the composer hands the popover so it can offer a manual compaction. */
export interface ContextCompactControl {
  /** The chat a press compacts. */
  slot: string
  /** Sends the chat's own `/compact`; the composer draft stays as it is. */
  run: () => void
  /** A stop is still landing on the chat. */
  stopping: boolean
  /** Why the composer takes no send right now (disconnected, or the chat is
   *  locked), in the composer's own words, which can be empty when the host
   *  says the reason elsewhere; null while it takes one. */
  unavailable: string | null
}

/** The popover's Compact control: one press sends the chat's `/compact`. The
 *  turn's own gate still answers a press, so every hold here only saves a press
 *  whose answer is already known. */
function CompactNowButton({ compact, placeholder = false, onPressed }: {
  compact: ContextCompactControl
  /** Drawn unseen and out of reach, only to hold the group's exact place
   *  (its note runs to a different length per hold and per language). */
  placeholder?: boolean
  onPressed: () => void
}) {
  const noteId = useId()
  // Taken away while it holds the keyboard focus (its host stops offering it,
  // or a read made again names a backend with no `/compact`): the focus goes
  // to the popover, not out to the page.
  const buttonRef = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => {
    const button = buttonRef.current
    return () => {
      if (button && document.activeElement === button) button.closest<HTMLElement>('[data-testid="context-usage-popover"]')?.focus()
    }
  }, [])
  // Either compaction holds the chat: a manual `/compact` is a turn of its own
  // (so it also reads as `busy`, and its stream state tells it from a response),
  // and an automatic one runs outside any turn, on the slot's own flag.
  const compactingNow = useAppSelector(state =>
    selectSlotStreamState(state, compact.slot) === 'compacting'
    || !!slotRowByKey(state.dashboard.slots, compact.slot)?.compacting)
  // Held only on a row that counts no messages. A chat with no row here, or one
  // whose context reading was reset by a model switch, still has turns to fold.
  const noMessages = useAppSelector(state => slotRowByKey(state.dashboard.slots, compact.slot)?.messages === 0)
  // A send of this chat the server has not confirmed yet: the mark a send
  // leaves, which its turn's first frame, its end or its refusal lifts. It
  // holds the control from a press until the chat reports the turn, with no
  // clock of its own, so a slow gateway cannot let a second press through.
  const sendPending = useAppSelector(state => selectPendingTurn(state, compact.slot))
  // A response is running: the chat's own turn, behind which a `/compact`
  // would queue. Background sub-agents alone are not one: a person's send
  // starts a turn beside them, so the control stays ready while only they run,
  // though the composer reads busy then.
  const turnRunning = useAppSelector(state => selectSlotTurnRunning(state, compact.slot))
  const heldFor = compactingNow
    ? null
    : compact.unavailable
      ?? (turnRunning || compact.stopping || sendPending
        ? i18nT('components.chatInput.compact_after_response')
        : noMessages
          ? i18nT('components.chatInput.compact_nothing_yet')
          : null)
  return (
    <div
      className={placeholder ? 'mt-2 pt-2 border-t border-border invisible' : 'mt-2 pt-2 border-t border-border'}
      aria-hidden={placeholder || undefined}
      data-testid={placeholder ? 'context-compact-reading' : undefined}
    >
      <Btn
        ref={buttonRef}
        className="w-full justify-center px-2 py-[3px] text-[11px]"
        busy={compactingNow && !placeholder}
        disabled={placeholder || (!compactingNow && heldFor != null)}
        tabIndex={placeholder ? -1 : undefined}
        aria-describedby={noteId}
        onClick={() => { if (placeholder) return; compact.run(); onPressed() }}
        data-testid={placeholder ? undefined : 'context-compact-now'}
      >
        {compactingNow && <Loader2 size={11} className="shrink-0 animate-spin" aria-hidden="true" />}
        {i18nT(compactingNow ? 'pages.chat.chatFooter.compacting' : 'components.chatInput.compact_now')}
      </Btn>
      {/* What a press does, or why it is held: a compaction cannot be undone
          for the agent, so the line stays on screen instead of in a tooltip. */}
      <div id={noteId} className="mt-1 text-[10px] text-muted" data-testid={placeholder ? undefined : 'context-compact-note'}>
        {heldFor || i18nT('components.chatInput.compact_explainer')}
      </div>
    </div>
  )
}

/** The popover's Compact group for one open of the popover. Whether the chat's
 *  backend takes a manual `/compact` turns on its agent, harness and live
 *  session, which the composer cannot see, so no answer is kept: this mounts
 *  with the open popover, asks once, and its answer goes when the popover
 *  closes (`gcTime: 0`). Nothing an earlier open read is drawn or acted on, and
 *  within one open the answer is not asked for again on focus or reconnect. The
 *  threshold slider reads the same route under its own cached query; the two
 *  share nothing, so this read cannot disturb a threshold being set. */
function CompactGroup({ compact, reserve, onPressed }: {
  compact: ContextCompactControl
  /** Hold the group's place while the read is out. False where the slider's
   *  last read named a backend with no `/compact`: that popover stays as it is. */
  reserve: boolean
  onPressed: () => void
}) {
  const unsupported = useQuery({
    queryKey: ['slot-manual-compact', compact.slot],
    queryFn: ({ signal }) => api.chatSlotAutocompact(compact.slot, signal).then(read => read.manual_compact_unsupported ?? null),
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
    // A browser that reports itself offline still reaches a local gateway; a
    // paused read would leave the group waiting for an answer nobody fetches.
    networkMode: 'always',
  })
  // The group itself, unseen and out of reach, holds its own place: the card
  // does not move under a pointer on the slider when the answer comes.
  if (unsupported.isPending) return reserve ? <CompactNowButton compact={compact} placeholder onPressed={onPressed} /> : null
  // A backend this open's read names takes no manual `/compact`. A failed read
  // hides nothing: the turn's own gate answers a press on such a backend.
  if (unsupported.data) return null
  return <CompactNowButton compact={compact} onPressed={onPressed} />
}

/** The context-window readout and its popover (usage, model, the per-session
 *  auto-compact threshold, a manual compaction). */
export function ContextUsageControl({ contextPct, contextUnknown = false, contextUsedTokens, contextWindowTokens, derivePctFromUsed, showContextPct, showContextTokens, shelfCompact, modelName, cacheSlot, ctxPopoverOpen, setCtxPopoverOpen, autoCompactThreshold, compact }: {
  contextPct: number
  /** No reading for this slot yet: rendered as unknown, never as a measured 0%. */
  contextUnknown?: boolean
  contextUsedTokens?: number
  contextWindowTokens?: number
  derivePctFromUsed?: boolean
  showContextPct?: boolean
  showContextTokens?: boolean
  shelfCompact: boolean
  modelName?: string
  /** The slot whose crew log the cache hit rate is read from; none reads nothing. */
  cacheSlot?: string | null
  ctxPopoverOpen: boolean
  setCtxPopoverOpen: (update: (open: boolean) => boolean) => void
  autoCompactThreshold: ReturnType<typeof useAutoCompactThreshold>
  /** Offers a manual compaction in the popover; none draws no control. */
  compact?: ContextCompactControl | null
}) {
  const { autoCompactQuery, autoCompact, autoCompactError, setAutoCompactError, pushAutoCompact } = autoCompactThreshold
  const harnessManagedNote = harnessManagedNoteBackend(autoCompact)
  // The agent default's labels name the crew in mono so it reads as a name, and
  // their tooltip says where that number is set (config only, no UI edits it).
  const agentName = <span className="font-mono">{autoCompact?.agent ?? ''}</span>
  const agentDefaultSource = autoCompact?.agent_pct != null
    ? i18nT('components.chatInput.agent_default_source', { agent: autoCompact.agent ?? '' })
    : undefined
  const win = contextWindowTokens || 0
  const used = contextUsedTokens != null ? contextUsedTokens : (win ? Math.round((contextPct / 100) * win) : 0)
  // Only on a model switch does the stored entry carry `used` with NO measured
  // window (the reducer drops the stale pct and window, keeps `used`): the
  // caller signals that shape with `derivePctFromUsed`, and the percentage is
  // derived from `used` against the window this control resolved, so the old
  // model's percentage never pairs with the new model's window. On every other
  // frame the backend's reported `contextPct` is used exactly as before — a
  // backend whose percentage is not simply `used / window` (overhead counted,
  // or a percentage backfilled against tokens) keeps rendering its own number.
  const effectivePct = derivePctFromUsed && contextUsedTokens != null && win > 0
    ? (used / win) * 100
    : contextPct
  const remaining = win ? Math.max(win - used, 0) : 0
  const approx = contextUsedTokens == null
  // A window of 0 is one no source knows (the model has not reported yet): a
  // figure that would be derived from it is no reading, never a guess.
  const pctUnknown = contextUnknown || (!!derivePctFromUsed && contextUsedTokens != null && !win)
  const usedUnknown = contextUnknown || (approx && !win)
  const pctColor = pctUnknown ? 'var(--muted)' : contextColor(effectivePct)
  // Shown in place of every measured figure while there is no reading.
  const unknownMark = '—'
  const showAnyReadout = !!(showContextPct || showContextTokens)
  // Graceful degrade: on a narrow shelf, collapse to the percentage
  // alone (or tokens, if that's the only segment enabled) so the
  // readout never crowds out the agent/model controls.
  const readout = pctUnknown
    ? unknownMark
    : (shelfCompact
      ? composeContextReadout(effectivePct, used, win, { approx, showPct: showContextPct, showTokens: !!showContextTokens && !showContextPct })
      : composeContextReadout(effectivePct, used, win, { approx, showPct: showContextPct, showTokens: showContextTokens })) || unknownMark
  // Opens on the mouse press (usePressActivation); keyboard and touch on click.
  // The button is the Radix trigger, so Radix returns focus to it when the card
  // closes (except after a press outside), and a press on it is never an
  // outside dismiss. `keepFocusOffTrigger` keeps the focus Radix moved into
  // the card on a mouse press.
  const bindPress = usePressActivation()
  const press = bindPress<HTMLButtonElement>(() => setCtxPopoverOpen(o => !o), { keepFocusOffTrigger: true })
  // The shared Popover portals the card into the overlay root. Inline, the
  // composer's `z-10` stacking context would cap it below the subagent bar
  // stacked above the composer in the same dock (`z-[46]`).
  return (
  <Popover open={ctxPopoverOpen} onOpenChange={open => setCtxPopoverOpen(() => open)}>
  <div className="relative flex items-center">
    <PopoverTrigger asChild>
    <button
      className={`inline-flex items-center h-7 px-2.5 rounded-md transition-colors border-none cursor-pointer ${ctxPopoverOpen ? 'bg-[color-mix(in_srgb,var(--bg-elevated)_84%,var(--text))]' : 'bg-transparent hover:bg-[color-mix(in_srgb,var(--bg-elevated)_84%,var(--text))]'}`}
      {...press}
      // The press already toggled the card; cancelling the click keeps Radix's
      // own click toggle from flipping it back.
      onClick={e => { press.onClick(e); e.preventDefault() }}
      title={contextTip(effectivePct, pctUnknown)}
      aria-label={i18nT('components.chatInput.context_usage')}
      {...uiLocation('composer.context-usage')}
    >
      <ContextBar pct={effectivePct} width={40} height={3} unknown={pctUnknown} />
      {showAnyReadout && <span className="text-[11px] ml-1.5 tabular-nums whitespace-nowrap" style={{ color: pctColor }}>{readout}</span>}
    </button>
    </PopoverTrigger>
  </div>
      <PopoverContent
        side="top"
        align="end"
        sideOffset={4}
        className="w-[min(13rem,calc(100vw-16px))]"
        data-testid="context-usage-popover"
      >
                <div className="flex items-center justify-between mb-2">
                  <span className="text-[11px] font-semibold text-text">{i18nT('components.chatInput.context_window')}</span>
                  <span className="text-[12px] font-mono font-bold" style={{ color: pctColor }}>{pctUnknown ? unknownMark : fmtPercent(contextPctClamped(effectivePct) / 100)}</span>
                </div>
                <div className="flex flex-col gap-1 text-[11px] font-mono">
                  <div className="flex justify-between"><span className="text-muted">{i18nT('components.chatInput.used')}</span><span className="text-text">{usedUnknown ? unknownMark : `${approx ? '~' : ''}${fmtTokens(used)}`}</span></div>
                  <div className="flex justify-between"><span className="text-muted">{i18nT('components.chatInput.remaining')}</span><span className="text-text">{contextUnknown || !win ? unknownMark : `${approx ? '~' : ''}${fmtTokens(remaining)}`}</span></div>
                  <div className="flex justify-between"><span className="text-muted">{i18nT('components.chatInput.total')}</span><span className="text-text">{win ? fmtTokens(win) : unknownMark}</span></div>
                </div>
                {cacheSlot && <CacheHitRate slot={cacheSlot} />}
                {modelName && (
                  <div className="mt-2 pt-2 border-t border-border flex justify-between text-[11px] font-mono">
                    <span className="text-muted">{i18nT('components.chatInput.model')}</span><span className="text-text truncate max-w-[120px]" title={modelName}>{modelName}</span>
                  </div>
                )}
                {autoCompactQuery.isLoading && (
                  <div className="mt-2 pt-2 border-t border-border" aria-hidden="true">
                    <div className="h-4 mb-1 rounded bg-bg-hover animate-pulse" />
                    <div className="h-5 rounded bg-bg-hover animate-pulse" />
                  </div>
                )}
                {autoCompactQuery.isError && !autoCompact && (
                  <div className="mt-2 pt-2 border-t border-border">
                    {/* No hand-off: the composer draft below is unsaved. */}
                    <ErrorNotice
                      variant="inline"
                      testId="auto-compact-load-error"
                      message={i18nT('components.chatInput.auto_compact_load_failed')}
                    />
                  </div>
                )}
                {autoCompactError && (
                  <div className="mt-2 pt-2 border-t border-border">
                    {/* No hand-off: same composer draft. The shared notice toast is
                        transient; the write that did not persist is reported HERE,
                        next to the slider whose value snapped back. */}
                    <ErrorNotice
                      variant="inline"
                      testId="auto-compact-write-error"
                      message={autoCompactError}
                      announce={false}
                      onDismiss={() => setAutoCompactError('')}
                    />
                  </div>
                )}
                {autoCompact && (
                  <div className="mt-2 pt-2 border-t border-border">
                    <div className="flex items-center justify-between mb-1">
                      <span className="text-[11px] text-muted">{i18nT('components.chatInput.auto_compact_at')}</span>
                      {/* A harness that compacts on its own ignores the global, so
                          the global number is not shown as the threshold in force. */}
                      <span className="text-[12px] font-mono font-bold text-accent">{harnessManagedNote
                        ? i18nT('components.chatInput.harness_managed_value', { backend: harnessManagedNote.toUpperCase() })
                        : fmtPercent(Math.round(autoCompact.pct ?? autoCompact.agent_pct ?? autoCompact.global_pct) / 100)}</span>
                    </div>
                    <Slider
                      value={autoCompact.pct ?? autoCompact.agent_pct ?? autoCompact.global_pct}
                      onChange={v => pushAutoCompact(v)}
                      min={autoCompact.min}
                      max={autoCompact.max}
                      step={1}
                      formatValue={v => fmtPercent(v / 100)}
                      aria-label={i18nT('components.chatInput.auto_compact_threshold')}
                    />
                    {autoCompact.pct != null ? (
                      <Btn
                        className="mt-1 px-0 py-0 border-none text-[10px] text-muted underline hover:text-text hover:bg-transparent"
                        onClick={() => pushAutoCompact(null)}
                        title={agentDefaultSource}
                      >
                        {autoCompact.agent_pct != null
                          ? <span><Trans i18nKey="components.chatInput.reset_to_agent_default" values={{ pct: Math.round(autoCompact.agent_pct) }} components={{ agent: agentName }} /></span>
                          : i18nT('components.chatInput.reset_to_global', { pct: Math.round(autoCompact.global_pct) })}
                      </Btn>
                    ) : harnessManagedNote ? (
                      <div className="mt-1 text-[10px] text-muted" data-testid="autocompact-harness-managed-note">
                        {i18nT('components.chatInput.harness_managed_note', { backend: harnessManagedNote.toUpperCase() })}
                      </div>
                    ) : (
                      <div className="mt-1 text-[10px] text-muted" title={agentDefaultSource}>
                        {autoCompact.agent_pct != null
                          ? <Trans i18nKey="components.chatInput.following_agent_default" values={{ pct: Math.round(autoCompact.agent_pct) }} components={{ agent: agentName }} />
                          : i18nT('components.chatInput.following_global', { pct: Math.round(autoCompact.global_pct) })}
                      </div>
                    )}
                  </div>
                )}
                {compact && (
                  <CompactGroup compact={compact} reserve={!autoCompact?.manual_compact_unsupported} onPressed={() => setCtxPopoverOpen(() => false)} />
                )}
      </PopoverContent>
  </Popover>
  )
}

/** The model chip. It names the level in force beside the model; the level is
 *  CHANGED inside the model picker the chip opens (model and effort are one
 *  control, docs/decisions/2026-06-14-chat-composer-model-and-effort-are-one-control.md). */
export function ModelChip({ modelName, modelIsJevRouted, modelIsInheritedDefault, modelIsAutoChosen, modelIsAgentSet, reasoningEffort, effortIsDefault, effortNotOffered = '', hasEffort, harnessBackend, isRunning, shelfNarrow = false, shelfTiny, composerControl, modelChipPressedFromComposerRef, onModelClick }: {
  modelName: string
  harnessBackend?: string
  modelIsJevRouted?: boolean
  modelIsInheritedDefault?: boolean
  modelIsAutoChosen?: boolean
  modelIsAgentSet?: boolean
  reasoningEffort?: string
  effortIsDefault: boolean
  /** The slot's level when the model does not offer it; `reasoningEffort` is then what runs. */
  effortNotOffered?: string
  hasEffort?: boolean
  isRunning: boolean
  /** The shelf's 340-440px band (`useShelfMeasure`): the harness shows its mark only. */
  shelfNarrow?: boolean
  shelfTiny: boolean
  composerControl: () => ComposerControl | null
  /** Owned by the composer, so a press outlives a remount of the chip exactly as it did. */
  modelChipPressedFromComposerRef: React.MutableRefObject<boolean>
  onModelClick: NonNullable<ChatInputProps['onModelClick']>
}) {
  const offlineOnline = usePaneOnline()
  // The chip shows the level in every state (running, routed, pinned
  // or inherited), so its title / accessible name carries it in every
  // state too -- one suffix, appended to each branch.
  // A default and an override show the same level on the chip; the
  // name says which one it is (the picker's own "Default · High").
  // A level the model does not offer stays picked for a model that does, so the
  // chip names what runs and the name says the pick is not offered here.
  const effortShown = effortNotOffered
    ? reasoningEffort
      ? i18nT('components.reasoningEffortDropdown.not_offered_runs', { running: effortLabel(reasoningEffort), level: effortLabel(effortNotOffered) })
      : i18nT('components.reasoningEffortDropdown.not_offered_model_own', { level: effortLabel(effortNotOffered) })
    : effortIsDefault
      ? i18nT('components.reasoningEffortDropdown.default_with_level', { level: effortLabel(reasoningEffort || '') })
      : effortLabel(reasoningEffort || '')
  // The chip stays enabled while a response runs -- a pick then is committed
  // and applied from the next message (the gateway answers `deferred: true`;
  // the running reply finishes on the model it started with), the project
  // chip's contract. The predicate is still reported from here because the
  // send control's location requires it; it no longer gates this chip.
  useGuidePredicate('no_response_running', !isRunning)
  const effortSuffix = hasEffort
    ? ` · ${i18nT('components.reasoningEffortDropdown.reasoning_effort')}: ${effortShown}`
    : ''
  const modelChipName = modelIsJevRouted
    ? i18nT('pages.chatPage.model_auto_jev_description')
    : modelIsAgentSet
      ? i18nT('components.chatInput.model_set_by_agent', { name: modelName })
      : modelIsInheritedDefault
        ? i18nT('components.chatInput.model_inherited_default', { name: modelName })
        : modelIsAutoChosen
          ? `${i18nT('components.chatInput.model_2', { name: modelName })} · ${i18nT('components.jobForm.auto')}`
          : i18nT('components.chatInput.model_2', { name: modelName })
  // While a response runs the name is followed by the one line that matters
  // then: a pick applies from the next message, as the project chip says.
  // Every chat names the harness its session runs on before the model: its mark
  // and its name. The name gives way first: it is left out where the agent and
  // project labels need its room (`shelfNarrow`), and ellipsizes before the model
  // name when the chip itself is squeezed. `harnessBackend` is the server's
  // `backend` (`sessionHarnessOf`); with no confirmed read nothing is drawn.
  const markHarness = harnessBackend || undefined
  const harnessName = markHarness === undefined ? '' : acpBackendName({ id: markHarness })
  const harnessLabel = markHarness === undefined ? '' : i18nT('components.chatInput.harness_mark', { harness: harnessName })
  const modelChipLabel = `${harnessLabel ? `${harnessLabel} · ` : ''}${modelChipName}${effortSuffix}${isRunning
    ? `\n${i18nT('components.chatInput.model_switch_applies_next_turn')}`
    : ''}`
  // Opens on the mouse press (usePressActivation); keyboard and touch on click.
  const bindPress = usePressActivation()
  const press = bindPress<HTMLButtonElement>(el => {
    const composerHadFocus = modelChipPressedFromComposerRef.current
    modelChipPressedFromComposerRef.current = false
    onModelClick(el.getBoundingClientRect(), el, composerHadFocus)
  })
  return (
  <button
    // On a narrow shelf the mark-only chip packs tighter (8px less, measured): a
    // 340px shelf then still fits the agent and project labels whole, as without a mark.
    className={`inline-flex items-center ${shelfNarrow && markHarness !== undefined ? 'gap-1 ps-1 pe-1.5' : 'gap-1.5 px-2'} h-7 min-w-0 text-[12px] text-muted hover:text-text rounded-md bg-transparent hover:bg-[color-mix(in_srgb,var(--bg-elevated)_84%,var(--text))] transition-colors border-none cursor-pointer disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-muted`}
    onPointerDown={e => {
      // Read before the press moves focus to the chip: the picker hands focus
      // back to the composer on close only when the composer had it. Pointer-
      // down precedes that focus move for mouse, touch and pen alike.
      const editor = composerControl()?.getRootElement()
      modelChipPressedFromComposerRef.current = !!editor && editor.contains(document.activeElement)
      press.onPointerDown(e)
    }}
    onClick={press.onClick}
    data-testid="composer-model-chip"
    {...uiLocation('chat.model-picker')}
    // Inherited default: the explanation rides on hover (title) AND keyboard
    // focus / screen readers (aria-label); the chip itself shows only the id.
    // A pinned chip keeps the plain hint.
    // The effort level rides along on both: `aria-label` REPLACES the
    // chip's content in the accessible name, so without it a screen
    // reader never hears the level the chip shows, and the tooltip is
    // the only readout left when the shelf is too narrow to show it.
    title={modelChipLabel}
    aria-label={modelChipLabel}
    {...(offlineOnline ? {} : offlineProps(false, i18nT('utils.offline.switch_models')))}
  >
    {/* The chip's own title / aria-label above carry the harness name; the
        span's title lets a hover on the mark alone say it too. */}
    {markHarness !== undefined && (
      <span className="inline-flex shrink-0" title={harnessLabel} data-testid="composer-model-chip-harness">
        {/* A failed chunk keeps the blank mark instead of blanking the chat page:
            no notice, as the mark is decorative, sits inside this button, and
            the chip's label already names the harness. */}
        <ErrorBoundary scope="composer-harness-mark" fallback={harnessMarkPlaceholder}>
          <Suspense fallback={harnessMarkPlaceholder}>
            <HarnessLogo id={markHarness} size={13} />
          </Suspense>
        </ErrorBoundary>
      </span>
    )}
    {/* The label Settings > Agent Harness shows; the mark's title and the chip's
        accessible name keep it whole. Its shrink factor makes it ellipsize before
        the model name does; the separator sits inside it, so it goes with it. */}
    {markHarness !== undefined && !shelfNarrow && (
      <span className="truncate max-w-[132px] shrink-[999]" data-testid="composer-model-chip-harness-name">
        {harnessName}
        <span className="opacity-30 select-none ps-1.5" aria-hidden="true">·</span>
      </span>
    )}
    {/* Ellipsis at the front: a provider-prefixed id such as
        `<provider>/<model>` names the model only at its end. */}
    <span className="truncate max-w-[180px] [direction:rtl] text-left">
      {modelIsJevRouted ? (
        <bdi dir="ltr">{i18nT('components.modelDropdownList.auto_jev')}</bdi>
      ) : (
        // The model id is opaque data (a provider/model string), not prose:
        // the render-scan i18n gate skips [data-i18n-opaque] so it is not read
        // as untranslated text. The routed label above stays translatable.
        <bdi dir="ltr" data-i18n-opaque>{modelName}</bdi>
      )}
    </span>
    {/* Outside the truncating span: a long provider-prefixed id must
        ellipsize its own text, never the marker beside it. A routed chip
        takes NO marker -- its label is already the policy, and a second
        word next to it would be a marker on a name that is not a model.
        A model the user picked for themselves -- a pin, or the default
        they set -- takes no marker either: the id already names the
        model they chose, and the hover / accessible name above still
        says it is the inherited default. Only `auto` and `agent` are
        marked, because there the id is one the user never chose: a router
        picked it, or the agent set it over the Default Model. */}
    {!modelIsJevRouted && !modelIsInheritedDefault && modelIsAutoChosen && (
      <>
        <span className="opacity-30 select-none shrink-0" aria-hidden="true">·</span>
        <span className="opacity-60 shrink-0">{i18nT('components.jobForm.auto')}</span>
      </>
    )}
    {!modelIsJevRouted && modelIsAgentSet && (
      <>
        <span className="opacity-30 select-none shrink-0" aria-hidden="true">·</span>
        <span className="opacity-60 shrink-0" data-testid="composer-model-chip-agent">{i18nT('components.chatInput.model_set_by_agent_mark')}</span>
      </>
    )}
    {/* The chip shows the concrete level in force and never the word
        "Default": whether a default or an override set it is not
        something the user needs at a glance, and the hover / accessible
        name above still says which. With no level known (the model
        decides), there is nothing concrete to show, so the segment is
        left out -- unless the pick is not offered, where the chip must
        still say what runs instead: that the model decides. */}
    {hasEffort && !shelfTiny && (!!reasoningEffort || !!effortNotOffered) && (
      <>
        <span className="opacity-30 select-none shrink-0" aria-hidden="true">·</span>
        <span className="opacity-60 shrink-0">
          {reasoningEffort ? effortLabel(reasoningEffort) : i18nT('components.reasoningEffortDropdown.model_own_short')}
        </span>
      </>
    )}
    {/* A level the model does not offer stays picked, so the chip says so in
        words on its face, not only in the hover / accessible name above. */}
    {hasEffort && !shelfTiny && !!effortNotOffered && (
      <>
        <span className="opacity-30 select-none shrink-0" aria-hidden="true">·</span>
        <span className="opacity-60 shrink-0" data-testid="composer-model-chip-effort-not-offered">
          {i18nT('components.reasoningEffortDropdown.not_offered_short', { level: effortLabel(effortNotOffered) })}
        </span>
      </>
    )}
  </button>
  )
}
