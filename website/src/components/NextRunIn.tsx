import { useSecondClock } from '../hooks/useSecondClock'
import { fmtRelative, RELATIVE_THRESHOLDS, type RelativeStyle } from '../i18n/format'
import { i18nT } from '../i18n/t'

/** A job's next run as an offset from `nowMs`: "in 52m", or "now" once it is due. */
export function fmtNextRunIn(ts: number | null | undefined, nowMs: number, style?: RelativeStyle): string {
  if (ts == null) return '—'
  const secs = ts - nowMs / 1000
  if (secs <= 0) return i18nT('pages.schedulePage.now')
  // The locale words the offset (`in 5m`, `5分钟后`) in the largest unit that
  // fits, truncated. From an hour up, half that unit is added first so the count
  // rounds: 2d 23h reads "in 3d", not "in 2d" beside a date three days out.
  const unit = RELATIVE_THRESHOLDS.find(t => t.seconds >= 3600 && secs >= t.seconds)
  return fmtRelative((ts + (unit ? unit.seconds / 2 : 0)) * 1000, { numeric: 'always', now: nowMs, style })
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
