import { memo } from 'react'
import { Bell, Timer, X } from 'lucide-react'
import { useAppSelector } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { Glass } from '../../components/Glass'
import { Btn } from '../../components/ui'
import { useSecondClock } from '../../hooks/useSecondClock'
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

/** The ticking label, its own leaf so only it repaints each second. */
function TurnElapsed({ startedTs }: { startedTs: number }) {
  const secs = useSecondClock(now => secondsSince(startedTs, now))
  const elapsed = fmtElapsed(secs * 1000, { wholeSeconds: true })
  return (
    // Not a live region: a screen reader would otherwise hear it every second.
    <span aria-live="off" className="tabular-nums text-[13px] font-mono text-text-strong" data-testid="turn-clock">
      {i18nT('pages.chat.turnClock.running_for', { elapsed })}
    </span>
  )
}

/**
 * How long the running turn has taken, above the chat composer, for as long as
 * it runs: streaming text included, which hides the footer's "Thinking…" row.
 *
 * Counts up from the gateway's `turn_started_ts`, the running turn's own start
 * (a loop's wake turn included, though its run began earlier), so a reload or a
 * second window shows the same figure, counted on the gateway's clock so a remote
 * dashboard's skew does not show. Renders nothing while no turn runs or the
 * gateway sent no stamp. An older gateway's row, which has no `turn_started_ts`,
 * counts from its `run_started_ts`, as it did before.
 *
 * A short turn shows nothing: the stop button already says a turn runs. The
 * clock appears once the turn passes `chatCompleteOfferSeconds()`, whether or
 * not the turn-done toast is on, and then offers that toast in one click, while
 * it is off, the browser could show it, and the person has not declined the
 * offer. The host selects only whether the turn passed that threshold, so it
 * repaints once when it does; the label below ticks.
 */
const TurnClock = memo(function TurnClock({ slot }: { slot: string | null }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const startedTs = useAppSelector(s => {
    const row = slotRowByKey(s.dashboard.slots ?? [], slot)
    // A turn still waiting in fair admission has not started: no clock counts it.
    if (!row?.running || row.admission_queued) return null
    // An older gateway sends no `turn_started_ts`: its run's start, as before.
    const started = row.turn_started_ts === undefined ? row.run_started_ts : row.turn_started_ts
    return typeof started === 'number' ? started : null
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
  return (
    // `relative z-[2]` clears the transcript's bottom mask, as TaskProgressBar's does.
    <div className="px-4 mx-auto w-full relative z-[2]" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      <Glass variant="chip" thickness="thick" radius={16} className="mb-1 inline-flex max-w-full items-center gap-2 px-3 py-1 glass-accent">
        <Timer size={14} className="text-accent shrink-0" aria-hidden="true" />
        <TurnElapsed startedTs={startedTs} />
        {offer && (
          <>
            <Btn
              className="px-2 py-0.5 text-[12px]"
              title={i18nT('pages.chat.turnClock.notify_offer_hint')}
              onClick={() => saveChatCompleteNotify(true)}
              data-testid="turn-clock-notify"
            >
              <Bell size={12} aria-hidden="true" />
              {i18nT('pages.chat.turnClock.notify_offer')}
            </Btn>
            <Btn
              className="px-1 py-0.5 border-transparent"
              aria-label={i18nT('pages.chat.turnClock.dismiss_offer')}
              title={i18nT('pages.chat.turnClock.dismiss_offer')}
              onClick={dismissChatCompleteOffer}
              data-testid="turn-clock-dismiss"
            >
              <X size={12} aria-hidden="true" />
            </Btn>
          </>
        )}
      </Glass>
    </div>
  )
})

export default TurnClock
