import { useSecondClock } from '../hooks/useSecondClock'
import { fmtRelative } from '../i18n/format'
import { i18nT } from '../i18n/t'

/** A job's next run as an offset from `nowMs`: "in 52m", or "now" once it is due. */
export function fmtNextRunIn(ts: number | null | undefined, nowMs: number): string {
  if (ts == null) return '—'
  if (ts - nowMs / 1000 <= 0) return i18nT('pages.schedulePage.now')
  // The locale words the future offset (`in 5m`, `in 5 m`, `5分钟后`) in the
  // largest unit that fits.
  return fmtRelative(ts * 1000, { numeric: 'always', now: nowMs })
}

/** The Next Run cell's countdown. It reads the shared clock and selects the
 * label, so the cell re-renders when its wording changes (about once a minute)
 * and the rest of the Schedule page does not. The clock runs only while a cell
 * is mounted and the tab is visible. A label worded only when the job list
 * loads would keep saying "in 52m" on a page left open. */
export function NextRunIn({ ts }: { ts?: number | null }) {
  const label = useSecondClock(nowMs => fmtNextRunIn(ts, nowMs))
  return <span className="block truncate">{label}</span>
}
