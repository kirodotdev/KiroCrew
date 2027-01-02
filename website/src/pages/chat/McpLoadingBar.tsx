import { memo, useEffect, useId, useMemo, useRef, useState } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { useAppSelector } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { Glass } from '../../components/Glass'
import { MORE_BELOW_MASK } from '../../components/ModelEffortDropdown'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { mcpSessionLoading } from '../../lib/mcpSessionReport'
import { SESSION_DOT_CLASS } from './McpToolsPanel'
import { focusComposerElement, queryComposer } from './composerFocus'
import { chromeQueryAll } from './appChrome'
import { OTHER_CONVERSATION_BOX } from '../../components/otherConversationBox'
import { isTouchDevice } from '../../utils/isTouchDevice'
import { RING_MASK, RING_SIZE, mcpRingGradient } from './mcpRingPaint'

/** How long a finished ring stays full before it is gone: long enough to see
 *  the last segment light, then the leave (LEAVE_DELAY_S + LEAVE_S). */
export const MCP_RING_FINISH_MS = 700
const LEAVE_DELAY_S = 0.45
const LEAVE_S = 0.25

/**
 * The ring, painted by `mcpRingPaint.ts` (the context ring in Mochi is drawn
 * the same way). Shortcut: conic stops do not transition, so an arc lights at
 * once.
 */
export function McpRing({ ready, total }: { ready: number; total: number }) {
  return (
    <span
      aria-hidden="true"
      data-testid="mcp-ring"
      data-ready={ready}
      data-total={total}
      className="shrink-0 rounded-full"
      style={{
        width: RING_SIZE,
        height: RING_SIZE,
        background: mcpRingGradient(ready, total),
        WebkitMask: RING_MASK,
        mask: RING_MASK,
      }}
    />
  )
}

/**
 * A small ring in the composer's status stack while a new chat's MCP servers
 * start: one segment for each server that is starting or ready, lit when it is
 * ready, and "ready / total MCP" beside it.
 *
 * A chat's first message does not wait for the person's own MCP servers, so for
 * a while the session has fewer tools than it will. Servers that are not
 * loading (failed, waiting for a sign-in, switched off, left out by policy) are
 * neither drawn nor counted; the session-options MCP view lists them with their
 * reasons.
 *
 * When every server it waited for has connected, the ring shows full for
 * `MCP_RING_FINISH_MS`, fading out at the end, then renders nothing. An open
 * list stays open through that finish, its rows lit, and fades with the pill
 * as one piece. When a server it waited for fails instead, it just goes. A report
 * without `states` (a gateway or backend that does not say which servers are
 * connecting) never shows it.
 *
 * Reads `slot.mcp_report` off the shared slots array, which both the `slots`
 * snapshot and the live `mcp_report_update` delta fill, so it needs no request
 * of its own and survives a reload.
 */
const McpLoadingBar = memo(function McpLoadingBar({ slot }: { slot: string | null }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const report = useAppSelector(s =>
    (slot ? slotRowByKey(s.dashboard.slots ?? [], slot)?.mcp_report : null) ?? null,
  )
  const { connecting, ready } = useMemo(() => mcpSessionLoading(report), [report])
  // Keyed by the slot it was opened in, so another session's pill starts closed.
  const [openSlot, setOpenSlot] = useState<string | null>(null)
  // The slot whose ring was last on screen while loading.
  const [shownSlot, setShownSlot] = useState<string | null>(null)
  // Every server this loading run has waited for, one per line; a server that
  // fails mid-run stays on it, so the finish can tell it never connected.
  const [waited, setWaited] = useState('')
  // The servers last shown connecting: the rows an open list keeps through the finish.
  const [pending, setPending] = useState('')
  // A ring that just finished, keyed by its slot; cleared by a timer.
  const [finished, setFinished] = useState<{ slot: string; total: number; open: boolean; names: string[] } | null>(null)
  const barRef = useRef<HTMLDivElement>(null)
  const listId = useId()
  const [attachList, listEdges, , attachListRows] = useScrollEdgesY<HTMLDivElement>()

  const loading = slot !== null && connecting.length > 0

  // Worked out during render, not in an effect, so the pill never paints an
  // empty frame between loading and finishing and its button keeps focus.
  if (loading) {
    if (shownSlot !== slot) setShownSlot(slot)
    // Another slot's run is not this one's: start the list again there.
    const seen = waited && shownSlot === slot ? waited.split('\n') : []
    const grown = [...seen, ...connecting.filter(n => !seen.includes(n))].join('\n')
    if (waited !== grown) setWaited(grown)
    if (pending !== connecting.join('\n')) setPending(connecting.join('\n'))
    if (finished !== null) setFinished(null)
  } else if (shownSlot !== null) {
    setShownSlot(null)
    // A ring that stops loading always closes its list, so the next session in
    // this slot (after a reset, or when every server failed) starts closed.
    setOpenSlot(null)
    // Only a ring that was on screen for this slot, whose every awaited server
    // connected, finishes; a failure, a cleared report (a reset) or a switch to
    // another slot just ends it.
    const names = waited ? waited.split('\n') : []
    const rows = pending ? pending.split('\n') : []
    setWaited('')
    setPending('')
    if (shownSlot === slot && report !== null && ready.length > 0 && names.every(n => ready.includes(n))) {
      setFinished({ slot, total: ready.length, open: openSlot === slot, names: rows })
    }
  }
  if (finished !== null && (finished.slot !== slot || report === null)) setFinished(null)

  // Keyed by the finish itself, so later report frames do not restart or cancel it.
  useEffect(() => {
    if (finished === null) return
    const timer = setTimeout(() => setFinished(null), MCP_RING_FINISH_MS)
    return () => clearTimeout(timer)
  }, [finished])

  const total = connecting.length + ready.length
  const finishing = !loading && finished !== null && finished.slot === slot && report !== null
  // Reduced motion: no shrink and no fade; the full ring shows, then is gone.
  const still = useReducedMotion() === true
  const visible = slot !== null && (loading || finishing)

  // However the pill goes (finish, failure, reset), focus it held moves to this
  // chat's composer rather than falling to the page. A removed element fires no
  // blur, so `hadFocus` still says it held focus once it is gone.
  const hadFocus = useRef(false)
  useEffect(() => {
    if (visible || !hadFocus.current) return
    hadFocus.current = false
    const active = document.activeElement
    if (active !== null && active !== document.body) return
    const composer = queryComposer()
    // On a touch device focusing the composer would open the on-screen
    // keyboard, so only that step is skipped there; the expand button below is
    // not editable and still takes focus for a hardware keyboard.
    if (composer) { if (!isTouchDevice()) focusComposerElement(composer); return }
    // A collapsed composer is unmounted, so focus goes to its expand button,
    // and the composer stays collapsed. Only the main dock's composer can
    // collapse (grid panes, the side chat and a step's box cannot); the skip
    // mirrors `queryComposer` in case that ever changes. Through `appChrome`,
    // so a message carrying the same marker is never the target.
    for (const bar of chromeQueryAll(document, '[data-testid="composer-collapsed-bar"]')) {
      if (!bar.closest(OTHER_CONVERSATION_BOX)) { bar.focus(); return }
    }
  }, [visible])
  if (!visible) return null

  const readyCount = finishing ? finished.total : ready.length
  const totalCount = finishing ? finished.total : total
  const expanded = loading ? openSlot === slot : finished?.open === true
  const rows = loading ? connecting : (finished?.names ?? [])
  const nums = { ready: fmtNumber(readyCount), total: fmtNumber(totalCount) }

  return (
    // `relative z-[2]` clears the transcript's bottom mask, as the task pill does.
    <div className="px-4 mx-auto w-full relative z-[2]" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      <motion.div
        ref={barRef}
        onFocus={() => { hadFocus.current = true }}
        onBlur={e => { if (!barRef.current?.contains(e.relatedTarget as Node | null)) hadFocus.current = false }}
        data-testid="mcp-loading-motion"
        data-leaving={finishing && !still ? 'true' : 'false'}
        className={`origin-left ${expanded ? '' : 'inline-flex max-w-full'}`}
        animate={finishing && !still ? { opacity: 0, scale: 0.92 } : { opacity: 1, scale: 1 }}
        transition={finishing && !still ? { delay: LEAVE_DELAY_S, duration: LEAVE_S, ease: 'easeIn' } : { duration: 0 }}
      >
      <Glass
        variant="chip"
        thickness="thick"
        radius={expanded ? 8 : 16}
        className={`mb-1 ${finishing ? '' : 'animate-slide-up'} ${expanded ? '' : 'inline-flex max-w-full'}`}
      >
        <div className="min-w-0 overflow-hidden rounded-[inherit]" data-testid="mcp-loading-bar" data-finishing={finishing ? 'true' : 'false'}>
          <button
            type="button"
            data-testid="mcp-loading-pill"
            onClick={() => { if (!finishing) setOpenSlot(expanded ? null : slot) }}
            // aria-disabled, not disabled: a disabled button drops keyboard focus.
            aria-disabled={finishing || undefined}
            aria-expanded={expanded}
            aria-controls={expanded ? listId : undefined}
            aria-label={i18nT('pages.chat.mcpLoadingBar.ready_of_total', nums)}
            className={`flex items-center gap-2 py-1 text-[12px] font-mono text-muted bg-transparent border-none cursor-pointer aria-disabled:cursor-default hover:bg-accent/5 transition-colors focus-ring-accent-inset ${
              expanded ? 'w-full pl-2.5 pr-3' : 'pl-2.5 pr-3 min-w-0'
            }`}
          >
            <McpRing ready={readyCount} total={totalCount} />
            <span className="truncate tabular-nums text-text" data-testid="mcp-loading-count" aria-hidden="true">
              {i18nT('pages.chat.mcpLoadingBar.ring_count', nums)}
            </span>
            {expanded
              ? <ChevronDown size={12} className="shrink-0" aria-hidden="true" />
              : <ChevronRight size={12} className="shrink-0" aria-hidden="true" />}
          </button>
          {/* Said once when loading starts, so a person typing in the composer
              hears why some tools are not there yet. The count stays in the
              button's own name, not here, so each connect is not read out. */}
          {loading && (
            <span className="sr-only" role="status" data-testid="mcp-loading-status">
              {i18nT('pages.chat.mcpLoadingBar.still_connecting')}
            </span>
          )}
          {/* Keyed by slot: another chat's list never plays its exit under this pill. */}
          <AnimatePresence key={slot} initial={false}>
          {expanded && (
            <motion.div
              key="list"
              className="overflow-hidden"
              initial={still ? false : { height: 0, opacity: 0 }}
              animate={{ height: 'auto', opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              transition={{ duration: still ? 0 : 0.18, ease: 'easeOut' }}
            >
            {/* Says what the rows are, so three rows under "2 / 5" read as the ones
                still connecting (at the finish, the ones that just connected).
                Outside the scroller, so a long list scrolled down keeps it. */}
            <div className="px-3 pt-0.5 pb-1 text-[11px] font-mono text-muted" data-testid="mcp-loading-list-label">
              {loading
                ? i18nT('pages.chat.mcpLoadingBar.connecting_count', { count: rows.length, n: fmtNumber(rows.length) })
                : i18nT('pages.chat.mcpLoadingBar.connected_count', { count: rows.length, n: fmtNumber(rows.length) })}
            </div>
            <div
              id={listId}
              ref={attachList}
              data-testid="mcp-loading-scroller"
              className={`px-3 pb-2 max-h-64 overflow-y-auto ${listEdges.bottom ? MORE_BELOW_MASK : ''}`}
            >
              {/* Rows go as servers connect: their box is what the edge check follows. */}
              <div ref={attachListRows}>
                <ul
                  data-testid="mcp-loading-list"
                  aria-label={i18nT('pages.chat.mcpLoadingBar.list_label')}
                  className="space-y-0.5 list-none m-0 p-0"
                >
                  {rows.map(name => (
                    <li key={name} data-testid="mcp-loading-row" className="flex items-center gap-2 text-[12px] font-mono">
                      <span className={`w-2 h-2 rounded-full shrink-0 ${SESSION_DOT_CLASS[loading ? 'no_report' : 'started']}`} aria-hidden="true" />
                      <span className="min-w-0 truncate text-text" translate="no">{name}</span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
            </motion.div>
          )}
          </AnimatePresence>
        </div>
      </Glass>
      </motion.div>
    </div>
  )
})

export default McpLoadingBar
