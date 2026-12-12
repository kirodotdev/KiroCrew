import { memo } from 'react'
import { Bell, Timer, X } from 'lucide-react'
import { useAppSelector } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { Glass } from '../../components/Glass'
import { Btn } from '../../components/ui'
import { useSecondClock } from '../../hooks/useSecondClock'
import { useContainerWidth } from '../../hooks/useContainerWidth'
import { saveChatCompleteNotify, useChatCompleteNotify } from '../../hooks/chatCompleteNotify'
import {
  canOfferChatCompleteNotify,
  chatCompleteOfferSeconds,
  dismissChatCompleteOffer,
  useChatCompleteOfferDismissed,
} from '../../hooks/chatCompleteOffer'
import { i18nT } from '../../i18n/t'
import { fmtElapsed } from '../../i18n/format'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { serverNowMs } from '../../utils/serverClock'

/** Whole seconds from the gateway stamp *startedTs* to the browser's *nowMs*,
 *  read on the gateway's clock (`utils/serverClock.ts`), never negative. */
function secondsSince(startedTs: number, nowMs: number): number {
  return Math.max(0, Math.floor(serverNowMs(nowMs) / 1000 - startedTs))
}

/** The ticking label, its own leaf so only it repaints each second. While
 *  *compact*, the words around the elapsed time stay for a screen reader only. */
function TurnElapsed({ startedTs, compact, testId }: { startedTs: number; compact: boolean; testId?: string }) {
  const secs = useSecondClock(now => secondsSince(startedTs, now))
  const elapsed = fmtElapsed(secs * 1000, { wholeSeconds: true })
  const label = i18nT('pages.chat.turnClock.running_for', { elapsed })
  const at = label.indexOf(elapsed)
  const words = compact ? 'sr-only' : undefined
  return (
    // Not a live region: a screen reader would otherwise hear it every second.
    <span aria-live="off" className="shrink-0 whitespace-nowrap tabular-nums text-[13px] font-mono text-text-strong" data-testid={testId}>
      {at < 0 ? label : (
        <>
          {at > 0 && <span className={words}>{label.slice(0, at)}</span>}
          {elapsed}
          {at + elapsed.length < label.length && <span className={words}>{label.slice(at + elapsed.length)}</span>}
        </>
      )}
    </span>
  )
}

/** The chip itself. *live* is the one a person sees and presses; the other is
 *  an invisible copy with the full labels, measured to tell whether they fit. */
function Chip({ startedTs, offer, compact, live }: { startedTs: number; offer: boolean; compact: boolean; live: boolean }) {
  return (
    <Glass variant="chip" thickness="thick" radius={16} className="mb-1 inline-flex max-w-full items-center gap-2 px-3 py-1 glass-accent">
      <Timer size={14} className="text-accent shrink-0" aria-hidden="true" />
      <TurnElapsed startedTs={startedTs} compact={compact} testId={live ? 'turn-clock' : undefined} />
      {offer && (
        <>
          <Btn
            className="min-w-0 px-2 py-0.5 text-[12px] whitespace-nowrap"
            title={live ? i18nT('pages.chat.turnClock.notify_offer_hint') : undefined}
            onClick={live ? () => saveChatCompleteNotify(true) : undefined}
            tabIndex={live ? undefined : -1}
            data-testid={live ? 'turn-clock-notify' : undefined}
          >
            <Bell size={12} className="shrink-0" aria-hidden="true" />
            {/* Before the first measurement the full label shows; truncating keeps it on one line. */}
            <span className={compact ? 'sr-only' : 'min-w-0 truncate'}>{i18nT('pages.chat.turnClock.notify_offer')}</span>
            {compact && <span aria-hidden="true">{i18nT('pages.chat.turnClock.notify_offer_short')}</span>}
          </Btn>
          <Btn
            className="shrink-0 px-1 py-0.5 border-transparent"
            aria-label={i18nT('pages.chat.turnClock.dismiss_offer')}
            title={live ? i18nT('pages.chat.turnClock.dismiss_offer') : undefined}
            onClick={live ? dismissChatCompleteOffer : undefined}
            tabIndex={live ? undefined : -1}
            data-testid={live ? 'turn-clock-dismiss' : undefined}
          >
            <X size={12} aria-hidden="true" />
          </Btn>
        </>
      )}
    </Glass>
  )
}

/**
 * How long the running turn has taken, above the chat composer, for as long as
 * it runs: streaming text included, which hides the footer's "Thinking…" row.
 *
 * Counts up from the gateway's `run_started_ts`, the stamp the run's final
 * `chat_done` measures `run_seconds` from, so a reload or a second window shows
 * the same figure, counted on the gateway's clock so a remote dashboard's skew
 * does not show. Renders nothing while no turn runs or the gateway sent no stamp.
 *
 * A short turn shows nothing: the stop button already says a turn runs. The
 * clock appears once the turn passes `chatCompleteOfferSeconds()`, whether or
 * not the turn-done toast is on, and then offers that toast in one click, while
 * it is off, the browser could show it, and the person has not declined the
 * offer. The host selects only whether the turn passed that threshold, so it
 * repaints once when it does; the label below ticks.
 *
 * When the chip's full labels are wider than the pane, it shows the elapsed time
 * alone and "Notify me" instead, measured per language and per elapsed time.
 */
const TurnClock = memo(function TurnClock({ slot }: { slot: string | null }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [paneRef, paneWidth] = useContainerWidth<HTMLDivElement>()
  const [fullRef, fullWidth] = useContainerWidth<HTMLDivElement>()
  const startedTs = useAppSelector(s => {
    const row = slotRowByKey(s.dashboard.slots ?? [], slot)
    // A turn still waiting in fair admission has not started: no clock counts it.
    return row?.running && !row.admission_queued && typeof row.run_started_ts === 'number' ? row.run_started_ts : null
  })
  const notifyOn = useChatCompleteNotify()
  const dismissed = useChatCompleteOfferDismissed()
  const running = startedTs !== null
  // Read once per render, not per tick: it is a localStorage read.
  const threshold = running ? chatCompleteOfferSeconds() : 0
  const pastThreshold = useSecondClock(
    now => startedTs !== null && secondsSince(startedTs, now) >= threshold,
    running,
  )
  if (!slot || startedTs === null || !pastThreshold) return null
  const offer = !notifyOn && !dismissed && canOfferChatCompleteNotify()
  // Unmeasured (no layout yet, or no ResizeObserver) reads as "fits".
  const compact = paneWidth !== null && fullWidth !== null && fullWidth > paneWidth
  return (
    // `relative z-[2]` clears the transcript's bottom mask, as TaskProgressBar's does.
    <div className="px-4 mx-auto w-full relative z-[2]" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      <div ref={paneRef} className="relative">
        {/* The clipping layer keeps the copy out of the pane's scroll width; `w-max`
            keeps its full width however narrow the pane is. Its own clock ticks
            too, so the measured width follows the elapsed time. */}
        <div aria-hidden="true" className="invisible absolute inset-0 overflow-hidden pointer-events-none">
          <div ref={fullRef} className="w-max" data-testid="turn-clock-measure">
            <Chip startedTs={startedTs} offer={offer} compact={false} live={false} />
          </div>
        </div>
        <Chip startedTs={startedTs} offer={offer} compact={compact} live />
      </div>
    </div>
  )
})

export default TurnClock
