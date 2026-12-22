import type { KiroUsageWindow } from '../api/client'
import { fmtCurrency, fmtDateTime, fmtPercent } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { useSecondClock } from '../hooks/useSecondClock'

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

/** A money amount the service sent, in its currency: whole amounts with no decimals, others with two. */
export function fmtAmount(value: number, currency: string): string {
  const digits = Number.isInteger(value) ? 0 : 2
  return fmtCurrency(value, currency, { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

function UsageBar({ window }: { window: KiroUsageWindow }) {
  const width = Math.min(Math.max(window.percent, 0), 100)
  return (
    <div data-testid="kiro-usage-window">
      <div className="mb-1 flex items-baseline gap-2 text-[13px]">
        <span className="min-w-0 truncate text-text" title={window.name}>{window.name}</span>
        <span className="ml-auto font-medium tabular-nums text-text">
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
        <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${width}%` }} />
      </div>
      <div className="mt-1 text-[12px] text-muted">
        {window.resetsAt !== undefined
          ? `${i18nT('app.resets')} ${fmtDateTime(window.resetsAt)}`
          : i18nT('components.kiroAccountModal.usage_window_not_started')}
      </div>
    </div>
  )
}

export function UsageWindowBars({ windows }: { windows: KiroUsageWindow[] }) {
  // Which windows have reset, re-read each second; the bars change only when one does.
  const passed = useSecondClock(nowMs => windows.map(w => (w.resetsAt !== undefined && w.resetsAt <= nowMs ? '1' : '0')).join(''))
  const shown = windows.map((w, i) => (passed[i] === '1' ? { name: w.name, percent: 0 } : w))
  return (
    <div className="flex flex-col gap-3" data-testid="kiro-usage-windows">
      {shown.map((w, i) => <UsageBar key={`${w.name}-${i}`} window={w} />)}
    </div>
  )
}
