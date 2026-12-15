import type { KiroUsageBar, KiroUsageWindow } from '../api/client'
import { fmtDateTime, fmtPercent } from '../i18n/format'
import { i18nT } from '../i18n/t'

/**
 * The usage-window bars of a reading (sent only while the `usage_limit_windows` preview is on): one bar per
 * window the gateway sent, each with its share used and reset time, then the
 * add-on pack bar when there is one. The account popup draws these; the credit
 * pill draws {@link usageWindowsPillText}.
 */

/** A window's name, as the popup labels its bar. */
function windowLabel(kind: KiroUsageWindow['window']): string {
  switch (kind) {
    case 'five_hour': return i18nT('components.kiroAccountModal.usage_window_five_hour')
    case 'weekly': return i18nT('components.kiroAccountModal.usage_window_weekly')
    case 'monthly': return i18nT('components.kiroAccountModal.usage_window_monthly')
  }
}

/** A window's short name, as the pill labels its share. */
function windowShortLabel(kind: KiroUsageWindow['window']): string {
  switch (kind) {
    case 'five_hour': return i18nT('app.kiro_usage_window_short_five_hour')
    case 'weekly': return i18nT('app.kiro_usage_window_short_weekly')
    case 'monthly': return i18nT('app.kiro_usage_window_short_monthly')
  }
}

/** The pill's text for *windows*: each short name and share, in the order sent. */
export function usageWindowsPillText(windows: KiroUsageWindow[]): string {
  return windows.map(w => `${windowShortLabel(w.window)} ${fmtPercent(w.percent / 100)}`).join(' · ')
}

function UsageBar({ label, bar, testId }: { label: string; bar: KiroUsageBar; testId: string }) {
  return (
    <div data-testid={testId}>
      <div className="mb-1 flex items-baseline gap-2 text-[13px]">
        <span className="text-text">{label}</span>
        <span className="ml-auto font-medium tabular-nums text-text">
          {i18nT('components.kiroAccountModal.usage_window_used', { percent: fmtPercent(bar.percent / 100) })}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.min(Math.max(bar.percent, 0), 100)}
        className="h-2 w-full overflow-hidden rounded-full bg-border"
      >
        <div
          className="h-full rounded-full bg-accent transition-all"
          style={{ width: `${Math.min(Math.max(bar.percent, 0), 100)}%` }}
        />
      </div>
      {bar.resetsAt !== undefined && (
        <div className="mt-1 text-[12px] text-muted">
          {i18nT('app.resets')} {fmtDateTime(bar.resetsAt)}
        </div>
      )}
    </div>
  )
}

export function UsageWindowBars({ windows, pack }: { windows: KiroUsageWindow[]; pack?: KiroUsageBar }) {
  return (
    <div className="flex flex-col gap-3" data-testid="kiro-usage-windows">
      {windows.map((w, i) => (
        <UsageBar key={`${w.window}-${i}`} label={windowLabel(w.window)} bar={w} testId={`kiro-usage-window-${w.window}`} />
      ))}
      {pack && <UsageBar label={i18nT('components.kiroAccountModal.usage_window_pack')} bar={pack} testId="kiro-usage-pack" />}
    </div>
  )
}
