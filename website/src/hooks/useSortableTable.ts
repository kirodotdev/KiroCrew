import { safeSetItem } from '../utils/safeStorage'
import { useState, useMemo } from 'react'

export interface SortState { key: string | null; dir: 'asc' | 'desc' | null }

export type Comparators<T> = Record<string, (a: T, b: T) => number>

/**
 * Apply a SortState to a list using the supplied comparator map. Returns the
 * input array unchanged when there is no active or recognised sort. Exposed
 * (in addition to being used internally by useSortableTable) so a table with
 * more than one row group that shares a single sort model — e.g. a file
 * browser that always keeps directories above files — can sort each group
 * consistently without re-deriving the direction logic.
 */
export function applySort<T>(
  data: T[],
  sort: SortState,
  comparators: Comparators<T>,
): T[] {
  const { key, dir } = sort
  if (!key || !dir || !comparators[key]) return data
  const cmp = comparators[key]
  return [...data].sort((a, b) => dir === 'asc' ? cmp(a, b) : cmp(b, a))
}

export function useSortableTable<T>(
  data: T[],
  tableId: string,
  comparators: Comparators<T>,
  defaultSort?: SortState,
  options?: {
    // Per-column direction to use the first time a column is selected.
    // Columns omitted here default to 'asc'. Lets a date column open
    // newest-first, for example, while name columns open A→Z.
    initialDirs?: Record<string, 'asc' | 'desc'>
    // When true, clicking a column header toggles only between asc and desc
    // and never deselects — every column is fully bidirectional. When false
    // (the default) the toggle is tri-state: a third click on a column
    // returns to defaultSort (or unsorted), and only the default column
    // flips both ways.
    bidirectional?: boolean
    // When true, a saved key with no comparator (a column removed since the
    // sort was saved) sorts by defaultSort instead of leaving the rows
    // unsorted with no header marked. Opt-in: a caller that passes no
    // comparators and orders its rows itself from the returned `sort` has
    // no comparator for any key.
    resetUnknownKey?: boolean
  },
) {
  const { initialDirs, bidirectional, resetUnknownKey } = options ?? {}
  const [sort, setSort] = useState<SortState>(() => {
    try {
      const raw = localStorage.getItem(`sort:${tableId}`)
      if (raw) return JSON.parse(raw)
    } catch { /* ignore */ }
    return defaultSort ?? { key: null, dir: null }
  })

  const resolve = (s: SortState): SortState =>
    resetUnknownKey && s.key && !comparators[s.key] ? defaultSort ?? { key: null, dir: null } : s

  const toggle = (key: string) => {
    setSort(stored => {
      const prev = resolve(stored)
      const next: SortState =
        prev.key !== key ? { key, dir: initialDirs?.[key] ?? 'asc' }
        : bidirectional ? { key, dir: prev.dir === 'asc' ? 'desc' : 'asc' }
        : prev.dir === 'asc' ? { key, dir: 'desc' }
        : prev.dir === 'desc' ? (defaultSort?.key === key && defaultSort?.dir === 'desc'
                                  ? { key, dir: 'asc' }
                                  : defaultSort ?? { key: null, dir: null })
        : { key, dir: 'asc' }
      try { safeSetItem(`sort:${tableId}`, JSON.stringify(next)) } catch { /* ignore */ }
      return next
    })
  }

  // Set the sort outright, for a control that names the key and the direction
  // itself (a phone list's sort picker) rather than cycling a header.
  const set = (next: SortState) => {
    setSort(next)
    try { safeSetItem(`sort:${tableId}`, JSON.stringify(next)) } catch { /* ignore */ }
  }

  // Resolved per render (`resetUnknownKey`), so a comparator that appears
  // later still takes the saved key.
  const resolved = resolve(sort)
  // Keyed on the key and direction, not the object: a fallback to a caller's
  // inline `defaultSort` is a new object every render.
  const effective = useMemo<SortState>(
    () => ({ key: resolved.key, dir: resolved.dir }),
    [resolved.key, resolved.dir],
  )
  const sorted = useMemo(() => applySort(data, effective, comparators), [data, effective, comparators])

  return { sorted, sort: effective, toggle, set }
}
