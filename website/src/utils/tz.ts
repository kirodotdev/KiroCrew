/**
 * Timezone helpers for the Schedule page.
 *
 * Cron expressions store clock-time (hour/minute/day-of-week) in a named
 * IANA timezone — but JavaScript's `Date` only knows UTC and the browser's
 * local timezone. This module converts clock-time from one IANA zone
 * ("source") to the clock-time that represents the same instant in another
 * IANA zone ("target"), so the Schedule grid can render each job's slots
 * in a user-selected render timezone regardless of where the job was
 * authored.
 */

import { i18nT } from '../i18n/t'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** The job zone that follows the computer Kiro Crew runs on, wherever it travels. */
export const LOCAL_ZONE = 'local'

/** True when `tz` is the 'local' zone, in any letter case. */
export function isLocalZone(tz: string | null | undefined): boolean {
  return typeof tz === 'string' && tz.trim().toLowerCase() === LOCAL_ZONE
}

/** The IANA zone a job's cron fields are read in now: the server's `effective_tz`
 *  ('local' and the default resolved there), else the stored name, else UTC (an
 *  older server that sends no `effective_tz`). Never a name this browser's `Intl`
 *  refuses, which would throw while the calendar renders. */
export function jobSourceZone(job: { timezone?: string | null; effective_tz?: string | null }): string {
  if (isValidTimeZone(job.effective_tz)) return job.effective_tz
  if (job.timezone && !isLocalZone(job.timezone) && isValidTimeZone(job.timezone)) return job.timezone
  return 'UTC'
}

/** The zone caption under a job's schedule: 'Local · Asia/Shanghai' for a job that
 *  follows the computer, its own zone otherwise. A cron job with no zone of its own
 *  gets the server's name for the zone its clock is read in (`effective_tz`) when
 *  that is not `renderTz`, the zone the week grid converts it to; otherwise nothing.
 *  Two names of one zone count as the same: the server's zoneinfo says Asia/Kolkata
 *  where Chrome says Asia/Calcutta. A name this browser's Intl refuses is shown as
 *  sent, never as the grid's UTC fallback. */
export function jobZoneCaption(
  job: { timezone?: string | null; effective_tz?: string | null; cron_expr?: string | null },
  renderTz?: string,
): string {
  if (!job.timezone) {
    const zone = job.effective_tz
    const render = renderTz ? intlZoneName(renderTz) : null
    if (!zone || !job.cron_expr || !render || intlZoneName(zone) === render) return ''
    return zone.replace(/_/g, ' ')
  }
  if (!isLocalZone(job.timezone)) return job.timezone.replace(/_/g, ' ')
  return i18nT('utils.tz.local_zone_caption', { zone: jobSourceZone(job).replace(/_/g, ' ') })
}

/** Each zone name asked for, with the name this browser's Intl resolves it to (null
 *  when Intl refuses it). The Schedule list asks for the same few zones for every
 *  row on every render, and building a formatter each time costs far more than a
 *  lookup. */
const intlZoneNames = new Map<string, string | null>()

export const __resetIntlZoneNamesForTests = (): void => { intlZoneNames.clear() }
registerModuleStateReset(__resetIntlZoneNamesForTests)

/** The name this browser's Intl resolves `tz` to, one per zone; null when it refuses `tz`. */
function intlZoneName(tz: string): string | null {
  let name = intlZoneNames.get(tz)
  if (name === undefined) {
    try {
      name = new Intl.DateTimeFormat('en-US', { timeZone: tz }).resolvedOptions().timeZone
    } catch {
      name = null
    }
    intlZoneNames.set(tz, name)
  }
  return name
}

/** True when `tz` is a zone name this browser's Intl accepts. */
export function isValidTimeZone(tz: unknown): tz is string {
  if (typeof tz !== 'string' || !tz) return false
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: tz })
    return true
  } catch {
    return false
  }
}

/** The browser's own IANA zone, or 'UTC' when it cannot name one.
 *
 *  Intl can report no zone at all: on Windows, a new Windows-only zone ID
 *  (e.g. "British Columbia Standard Time") that the bundled ICU cannot map
 *  makes `resolvedOptions().timeZone` undefined. */
export function browserTimeZone(): string {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone
    return isValidTimeZone(tz) ? tz : 'UTC'
  } catch {
    return 'UTC'
  }
}

/** Current-week Monday in the given timezone, as a Date at 12:00 UTC whose
 *  UTC year, month and day are that Monday's date in `tz`. Read the date with
 *  `getUTC*`, never back through `tz`: noon UTC is already the next day in a
 *  zone 12 or more hours ahead of UTC (Auckland, Fiji, Tonga, Kiritimati). */
function mondayInTz(tz: string, now: Date = new Date()): Date {
  // Read the current wall-clock weekday in `tz` without bouncing through
  // the browser's local TZ.
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: tz,
    weekday: 'short',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(now)
  const weekdayStr = parts.find(p => p.type === 'weekday')?.value || 'Mon'
  const year = parseInt(parts.find(p => p.type === 'year')?.value || '2026')
  const month = parseInt(parts.find(p => p.type === 'month')?.value || '1')
  const day = parseInt(parts.find(p => p.type === 'day')?.value || '1')
  const WEEKDAY_TO_INDEX: Record<string, number> = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 }
  const jsDow = WEEKDAY_TO_INDEX[weekdayStr] ?? 1
  const mondayOffset = jsDow === 0 ? -6 : 1 - jsDow
  const anchor = new Date(Date.UTC(year, month - 1, day, 12))
  anchor.setUTCDate(anchor.getUTCDate() + mondayOffset)
  return anchor
}

/** Convert a wall-clock time (day-of-week, hour, minute) expressed in the
 *  source IANA zone to the wall-clock time at the same instant in the
 *  target IANA zone.
 *
 *  @param srcDow cron DOW (0=Sun..6=Sat)
 *  @returns `{ dow, hour, minute }` in the target zone — `dow` uses the
 *           same 0=Sun..6=Sat convention.
 */
export function convertCronTime(
  srcDow: number,
  srcHour: number,
  srcMinute: number,
  srcTz: string,
  targetTz: string,
  now: Date = new Date(),
): { dow: number; hour: number; minute: number } {
  // Fast path: same zone (and both non-empty) → no arithmetic needed.
  if (srcTz && targetTz && srcTz === targetTz) {
    return { dow: srcDow, hour: srcHour, minute: srcMinute }
  }

  // 1. Anchor the current week's Monday in the source zone.
  const monday = mondayInTz(srcTz || 'UTC', now)
  // 2. Advance to the target DOW in the source zone (srcDow uses cron's
  //    0=Sun..6=Sat convention; Monday is index 1).
  const dayOffset = srcDow === 0 ? 6 : srcDow - 1
  const sourceDay = new Date(monday)
  sourceDay.setUTCDate(monday.getUTCDate() + dayOffset)

  // 3. Find the UTC instant whose wall-clock time in `srcTz` equals
  //    (sourceDay's Y/M/D, srcHour:srcMinute). Using fixed-point
  //    iteration: start by assuming srcTz-offset ≈ 0, then refine.
  //    sourceDay's UTC fields already hold the source zone's date (see
  //    `mondayInTz`).
  const y = sourceDay.getUTCFullYear()
  const m = sourceDay.getUTCMonth() + 1
  const d = sourceDay.getUTCDate()

  // Start from a UTC instant and iterate twice — converges for any IANA
  // zone including fractional UTC offsets (e.g. Asia/Kolkata = UTC+5:30).
  let utcMs = Date.UTC(y, m - 1, d, srcHour, srcMinute)
  for (let i = 0; i < 2; i++) {
    const offsetMin = tzOffsetMinutes(srcTz || 'UTC', new Date(utcMs))
    utcMs = Date.UTC(y, m - 1, d, srcHour, srcMinute) - offsetMin * 60_000
  }
  const instant = new Date(utcMs)

  // 4. Read the wall-clock in the target zone.
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: targetTz || 'UTC',
    weekday: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(instant)
  const weekdayStr = parts.find(p => p.type === 'weekday')?.value || 'Sun'
  const hourStr = parts.find(p => p.type === 'hour')?.value || '0'
  const minuteStr = parts.find(p => p.type === 'minute')?.value || '0'
  const WEEKDAY_TO_DOW: Record<string, number> = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 }

  return {
    dow: WEEKDAY_TO_DOW[weekdayStr] ?? 0,
    hour: parseInt(hourStr),
    minute: parseInt(minuteStr),
  }
}

/** Offset in minutes between UTC and the given IANA zone at the given
 *  instant. A zone ahead of UTC (e.g. Europe/Berlin) returns a positive
 *  value; a zone behind UTC (e.g. America/New_York) returns negative. */
export function tzOffsetMinutes(tz: string, at: Date = new Date()): number {
  if (!tz || tz === 'UTC') return 0
  // Format the instant's parts in the target TZ and also in UTC, then
  // compare. This is the stable way to read an IANA offset without
  // relying on Intl.supportedValuesOf (Safari < 17).
  const fmt = new Intl.DateTimeFormat('en-US', {
    timeZone: tz,
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  })
  const parts = fmt.formatToParts(at)
  const lookup = Object.fromEntries(parts.map(p => [p.type, p.value])) as Record<string, string>
  const y = parseInt(lookup.year)
  const m = parseInt(lookup.month)
  const d = parseInt(lookup.day)
  const h = parseInt(lookup.hour)
  const asUtc = Date.UTC(y, m - 1, d, h, parseInt(lookup.minute), parseInt(lookup.second))
  return Math.round((asUtc - at.getTime()) / 60_000)
}

/** Now-of-day as fractional hours in the given IANA zone. */
export function hourFractionInTz(tz: string, now: Date = new Date()): number {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: tz || 'UTC',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(now)
  const hourStr = parts.find(p => p.type === 'hour')?.value || '0'
  const minuteStr = parts.find(p => p.type === 'minute')?.value || '0'
  const h = parseInt(hourStr)
  return h + parseInt(minuteStr) / 60
}

/** Cron DOW of "today" in the given IANA zone (0=Sun..6=Sat). */
export function todayCronDowInTz(tz: string, now: Date = new Date()): number {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: tz || 'UTC',
    weekday: 'short',
  }).formatToParts(now)
  const weekdayStr = parts.find(p => p.type === 'weekday')?.value || 'Sun'
  const WEEKDAY_TO_DOW: Record<string, number> = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 }
  return WEEKDAY_TO_DOW[weekdayStr] ?? 0
}

/** Short, user-readable offset string, e.g. "UTC−4" or "UTC+05:30". */
export function formatTzOffset(tz: string, at: Date = new Date()): string {
  const mins = tzOffsetMinutes(tz, at)
  if (mins === 0) return 'UTC'
  const sign = mins >= 0 ? '+' : '−'
  const abs = Math.abs(mins)
  const h = Math.floor(abs / 60)
  const m = abs % 60
  return m === 0 ? `UTC${sign}${h}` : `UTC${sign}${h.toString().padStart(2, '0')}:${m.toString().padStart(2, '0')}`
}
