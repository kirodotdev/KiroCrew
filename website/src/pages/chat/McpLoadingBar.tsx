import { memo, useEffect, useId, useMemo, useState } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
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

/** How long a finished ring stays full before it is gone: long enough to see
 *  the last segment light, then the leave (LEAVE_DELAY_S + LEAVE_S). */
export const MCP_RING_FINISH_MS = 700
const LEAVE_DELAY_S = 0.45
const LEAVE_S = 0.25

const RING_SIZE = 16
const RING_R = 6
const RING_STROKE = 2.5
const RING_C = 2 * Math.PI * RING_R

/**
 * One segment per server this chat is starting, clockwise from the top, the
 * ready ones first and lit. A long list keeps every segment: the gap between
 * them shrinks with their length instead.
 */
export function McpRing({ ready, total }: { ready: number; total: number }) {
  const step = RING_C / total
  const gap = total > 1 ? Math.min(1.6, step * 0.35) : 0
  const length = step - gap
  return (
    <svg
      width={RING_SIZE}
      height={RING_SIZE}
      viewBox={`0 0 ${RING_SIZE} ${RING_SIZE}`}
      className="shrink-0 -rotate-90"
      aria-hidden="true"
      data-testid="mcp-ring"
    >
      {Array.from({ length: total }, (_, i) => (
        <circle
          key={i}
          data-testid="mcp-ring-segment"
          data-lit={i < ready ? 'true' : 'false'}
          cx={RING_SIZE / 2}
          cy={RING_SIZE / 2}
          r={RING_R}
          fill="none"
          stroke="currentColor"
          strokeWidth={RING_STROKE}
          strokeDasharray={`${length} ${RING_C - length}`}
          strokeDashoffset={-i * step}
          className={`transition-colors duration-200 ${i < ready ? 'text-ok' : 'text-muted/35'}`}
        />
      ))}
    </svg>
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
 * When nothing is connecting any more the ring shows full for
 * `MCP_RING_FINISH_MS`, fading out at the end, then renders nothing. A report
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
  // The total of a ring that just finished, keyed by its slot; cleared by a timer.
  const [finished, setFinished] = useState<{ slot: string; total: number } | null>(null)
  const listId = useId()
  const [attachList, listEdges, , attachListRows] = useScrollEdgesY<HTMLDivElement>()

  const loading = slot !== null && connecting.length > 0

  // Worked out during render, not in an effect, so the pill never paints an
  // empty frame between loading and finishing and its button keeps focus.
  if (loading) {
    if (shownSlot !== slot) setShownSlot(slot)
    if (finished !== null) setFinished(null)
  } else if (shownSlot !== null) {
    setShownSlot(null)
    // A ring that stops loading always closes its list, so the next session in
    // this slot (after a reset, or when every server failed) starts closed.
    setOpenSlot(null)
    // Only a ring that was on screen for this slot finishes; a cleared report
    // (a reset) or a switch to another slot just ends it.
    if (shownSlot === slot && report !== null && ready.length > 0) {
      setFinished({ slot, total: ready.length })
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
  if (!slot || (!loading && !finishing)) return null

  const readyCount = finishing ? finished.total : ready.length
  const totalCount = finishing ? finished.total : total
  const expanded = loading && openSlot === slot
  const nums = { ready: fmtNumber(readyCount), total: fmtNumber(totalCount) }

  return (
    // `relative z-[2]` clears the transcript's bottom mask, as the task pill does.
    <div className="px-4 mx-auto w-full relative z-[2]" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      <motion.div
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
          {expanded && (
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
                  {connecting.map(name => (
                    <li key={name} data-testid="mcp-loading-row" className="flex items-center gap-2 text-[12px] font-mono">
                      <span className={`w-2 h-2 rounded-full shrink-0 ${SESSION_DOT_CLASS.no_report}`} aria-hidden="true" />
                      <span className="min-w-0 truncate text-text" translate="no">{name}</span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )}
        </div>
      </Glass>
      </motion.div>
    </div>
  )
})

export default McpLoadingBar
