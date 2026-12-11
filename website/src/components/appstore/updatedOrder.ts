import { compareText } from '../../i18n/format'

/** Any row that may carry the catalog's `updatedAt` (ISO 8601 UTC string). */
export type UpdatedDated = { updatedAt?: string; displayName: string }

/**
 * Epoch milliseconds of a row's `updatedAt`, or `null` when it has none or the
 * string does not parse. An absent date means "unknown" (built-in and release
 * entries carry none), and an invalid one is treated the same way.
 */
export function updatedAtMs(row: Pick<UpdatedDated, 'updatedAt'>): number | null {
  if (typeof row.updatedAt !== 'string') return null
  const ms = Date.parse(row.updatedAt)
  return Number.isNaN(ms) ? null : ms
}

/**
 * Comparator for the "Recently updated" sort: newest first, undated rows last,
 * ties (and undated rows among themselves) by display name.
 */
export function compareRecentlyUpdated(a: UpdatedDated, b: UpdatedDated): number {
  const am = updatedAtMs(a)
  const bm = updatedAtMs(b)
  if (am !== null && bm !== null && am !== bm) return bm - am
  if ((am === null) !== (bm === null)) return am === null ? 1 : -1
  return compareText(a.displayName, b.displayName)
}
