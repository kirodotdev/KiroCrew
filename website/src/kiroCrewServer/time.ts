/**
 * The server's timestamps are seconds since the epoch; the format seam
 * (`i18n/format.ts`) takes milliseconds.
 */
import { fmtDateTime, fmtRelative, fmtTime } from '../i18n/format'

export function ms(seconds: number | null | undefined): number | null {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds <= 0) return null
  return seconds < 1e12 ? seconds * 1000 : seconds
}

/** "3 minutes ago", or "" with no time. */
export function ago(seconds: number | null | undefined): string {
  const at = ms(seconds)
  return at === null ? '' : fmtRelative(at)
}

/** The full local date and time, for a tooltip or a table cell. */
export function when(seconds: number | null | undefined): string {
  const at = ms(seconds)
  return at === null ? '' : fmtDateTime(at)
}

/** A moment ahead, for "kept until …": the time alone when it is today, else the date and time. */
export function until(seconds: number | null | undefined, now: Date = new Date()): string {
  const at = ms(seconds)
  if (at === null) return ''
  return new Date(at).toDateString() === now.toDateString() ? fmtTime(at) : fmtDateTime(at)
}
