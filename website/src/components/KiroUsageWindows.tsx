import type { KiroCreditUsage, KiroUsageWindow } from '../api/client'
import { extraCreditsInUse, isSpent, limitOptions, nothingPays, windowToWaitFor } from '../api/kiroUsageLimit'
import { fmtCurrency, fmtDateFields, fmtPercent, fmtTime } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { useSecondClock } from '../hooks/useSecondClock'
import KiroAccountPageLink from './KiroAccountPageLink'

/**
 * The usage-window bars of a reading: one bar per window the gateway sent, in the
 * service's order, labelled with the service's own name, each with its share used
 * and its reset. The account popup draws these; the credit pill draws
 * {@link usageWindowsPillText}. A window with no reset has not started.
 */

/** *windows* as of *nowMs*: a window whose reset has passed is not running, so it reads
 *  0% with no reset until the next reading, as one that has not started does. */
export function liveWindows(windows: KiroUsageWindow[], nowMs: number): KiroUsageWindow[] {
  return windows.map(w => (w.resetsAt !== undefined && w.resetsAt <= nowMs ? { name: w.name, percent: 0 } : w))
}

/** A window's share used as a whole percent that never rounds up to 100: a window
 *  short of its limit still has allowance, so 99.9 reads 99%. */
export function fmtWindowPercent(percent: number): string {
  return fmtPercent((percent < 100 ? Math.min(Math.round(percent), 99) : percent) / 100)
}

/** The pill's text for *windows*: the most-used window's name and share (ties go to
 *  the earlier window). */
export function usageWindowsPillText(windows: KiroUsageWindow[]): string {
  const top = windows.reduce((a, b) => (b.percent > a.percent ? b : a))
  return `${top.name} ${fmtWindowPercent(top.percent)}`
}

/** The pill's text, kept current on the shared clock so a reset that passes on an
 *  open page shows at once. */
export function UsageWindowsPillText({ windows }: { windows: KiroUsageWindow[] }) {
  return <>{useSecondClock(nowMs => usageWindowsPillText(liveWindows(windows, nowMs)))}</>
}

/** When a window resets: the time alone today, the day and time after that. No year: a
 *  reset is at most a few weeks out. Rounded up to the minute, so work never starts after it. */
export function fmtResetTime(resetsAt: number): string {
  const minute = Math.ceil(resetsAt / 60_000) * 60_000
  return new Date(minute).toDateString() === new Date().toDateString()
    ? fmtTime(minute)
    : fmtDateFields(minute, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}

/** A money amount the service sent, in its currency: whole amounts with no decimals, others with two. */
export function fmtAmount(value: number, currency: string): string {
  const digits = Number.isInteger(value) ? 0 : 2
  return fmtCurrency(value, currency, { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

/** One window. A spent bar is amber only while it *stops* work; with *paidBy*, the credits in
 *  use, it says those instead. */
function UsageBar({ window, stops, paidBy }: { window: KiroUsageWindow; stops: boolean; paidBy?: string }) {
  const width = Math.min(Math.max(window.percent, 0), 100)
  return (
    <div data-testid="kiro-usage-window">
      {/* The name wraps: a phone has no hover to read a cut one by. */}
      <div className="mb-1 flex items-baseline gap-2 text-[13px]">
        <span className="min-w-0 break-words text-text">{window.name}</span>
        <span className="ml-auto shrink-0 font-medium tabular-nums text-text">
          {i18nT('components.kiroAccountModal.usage_window_used', { percent: fmtWindowPercent(window.percent) })}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={window.name}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={width}
        className="h-2 w-full overflow-hidden rounded-full bg-border"
      >
        <div className={`h-full rounded-full transition-all ${isSpent(window) && stops ? 'bg-warn' : 'bg-accent'}`} style={{ width: `${width}%` }} />
      </div>
      <div className="mt-1 flex flex-wrap items-baseline justify-between gap-x-4 text-[12px] text-muted">
        <span>
          {window.resetsAt !== undefined
            ? `${i18nT('app.resets')} ${fmtResetTime(window.resetsAt)}`
            : i18nT('components.kiroAccountModal.usage_window_not_started')}
        </span>
        {isSpent(window) && paidBy && <span>{paidBy}</span>}
      </div>
    </div>
  )
}

/** The notice above the bars while work waits for a spent window: which one, until when,
 *  and what the plan lets the Crew's owner do about it. It goes at the reset, on an open page too. */
function LimitReached({ usage, windows }: { usage: KiroCreditUsage; windows: KiroUsageWindow[] }) {
  const index = useSecondClock(nowMs => {
    const window = windowToWaitFor(usage, nowMs)
    return window ? windows.indexOf(window) : -1
  })
  const { owner } = useViewerIsNotOwner()
  const window = windows[index]
  if (!window) return null
  const { upgrade, buyAddOns } = limitOptions(usage, owner)
  return (
    <div role="status" className="rounded-lg border border-warn bg-warn-subtle px-3 py-2.5 text-[13px] text-text" data-testid="kiro-usage-limit-reached">
      <div className="break-words">{i18nT('components.kiroAccountModal.usage_limit_reached', { name: window.name, time: fmtResetTime(window.resetsAt!) })}</div>
      {(upgrade || buyAddOns) && (
        <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1">
          {upgrade && <KiroAccountPageLink section="upgrade">{i18nT('components.kiroAccountModal.see_plans')}</KiroAccountPageLink>}
          {buyAddOns && <KiroAccountPageLink>{i18nT('components.kiroAccountModal.see_add_on_credits')}</KiroAccountPageLink>}
        </div>
      )}
    </div>
  )
}

function UsageWindowBars({ usage, windows }: { usage: KiroCreditUsage; windows: KiroUsageWindow[] }) {
  // Which windows have reset, re-read each second; the bars change only when one does.
  const passed = useSecondClock(nowMs => windows.map(w => (w.resetsAt !== undefined && w.resetsAt <= nowMs ? '1' : '0')).join(''))
  const shown = windows.map((w, i) => (passed[i] === '1' ? { name: w.name, percent: 0 } : w))
  const inUse = useSecondClock(nowMs => extraCreditsInUse(usage, nowMs))
  const stops = useSecondClock(nowMs => nothingPays(usage, nowMs))
  const paidBy = inUse && i18nT(inUse === 'bonus'
    ? 'components.kiroAccountModal.using_bonus_credits'
    : 'components.kiroAccountModal.using_add_on_credits')
  return (
    <div className="flex flex-col gap-3" data-testid="kiro-usage-windows">
      {shown.map((w, i) => <UsageBar key={`${w.name}-${i}`} window={w} stops={stops} paidBy={paidBy} />)}
    </div>
  )
}

/** A windows reading in the account view: the limit notice, when work waits for one, and the bars. */
export function UsageWindows({ usage, windows }: { usage: KiroCreditUsage; windows: KiroUsageWindow[] }) {
  return (
    <div className="flex flex-col gap-3">
      <LimitReached usage={usage} windows={windows} />
      <UsageWindowBars usage={usage} windows={windows} />
    </div>
  )
}
