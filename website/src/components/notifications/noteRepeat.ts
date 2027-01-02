import { i18nT } from '../../i18n/t'
import { fmtNumber, fmtRelative } from '../../i18n/format'
import type { Notification } from '../../types'

/** The repeat fields of a stored or relayed note: rows are untrusted, so only a count
 *  above one with a time it can name is kept. */
export function noteRepeat(repeats: unknown, at: unknown): Pick<Notification, 'repeats' | 'repeated_at'> {
  return Number.isInteger(repeats) && (repeats as number) > 1 && typeof at === 'string' && Number.isFinite(Date.parse(at))
    ? { repeats: repeats as number, repeated_at: at } : {}
}

/** How often an app said this note and when last, or '' for one said once. */
export function repeatText(n: Notification | undefined, now = Date.now()): string {
  const { repeats, repeated_at } = noteRepeat(n?.repeats, n?.repeated_at ?? n?.ts)
  if (!repeats) return ''
  const last = Date.parse(repeated_at!)
  return i18nT('components.notifications.muteKind.repeated', { count: repeats, n: fmtNumber(repeats), time: fmtRelative(now - last < 60_000 ? now : last, { now }) })
}
