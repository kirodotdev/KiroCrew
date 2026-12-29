import type { ReactNode } from 'react'
import { usableMarks } from '../../utils/fuzzyMatch'
import { queryWords } from '../../utils/highlightText'

/** The `[start, end)` ranges of *text* that hold one of *query*'s words, merged.
 *
 *  Case-insensitive, words of two or more characters (a one-letter word would
 *  mark half the excerpt), quotes and a leading `-` (an excluded word) dropped. */
export function matchRanges(text: string, query: string): Array<[number, number]> {
  const words = queryWords(query)
  // 'İ' lower-cases to two code units, which would shift every range after it.
  const lower = text.replace(/İ/g, 'i').toLowerCase()
  const ranges: Array<[number, number]> = []
  for (const word of words) {
    const needle = word.replace(/İ/g, 'i').toLowerCase()
    for (let at = lower.indexOf(needle); at >= 0; at = lower.indexOf(needle, at + needle.length)) {
      ranges.push([at, at + needle.length])
    }
  }
  ranges.sort((a, b) => a[0] - b[0])
  const merged: Array<[number, number]> = []
  for (const r of ranges) {
    const last = merged[merged.length - 1]
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1])
    else merged.push([r[0], r[1]])
  }
  return merged
}

/** *text* with the parts the search matched wrapped in `<mark>`, as React nodes.
 *
 *  *marks* are the gateway's own spans of *text*: it read the query with the search's
 *  fold and operators, which a page cannot redo word by word (`--force` is a literal
 *  term, `strasse` matches `Straße`). Without them (an older gateway) the words of
 *  *query* are marked instead. */
export function usableRanges(text: string, query: string, marks?: ReadonlyArray<readonly [number, number]>): Array<[number, number]> {
  return marks ? usableMarks(marks, text.length) : matchRanges(text, query)
}

export function highlightRanges(text: string, query: string, marks?: ReadonlyArray<readonly [number, number]>): ReactNode[] {
  const out: ReactNode[] = []
  let pos = 0
  for (const [start, end] of usableRanges(text, query, marks)) {
    if (start > pos) out.push(text.slice(pos, start))
    out.push(<mark key={start} className="bg-accent-subtle text-text rounded-sm">{text.slice(start, end)}</mark>)
    pos = end
  }
  if (pos < text.length) out.push(text.slice(pos))
  return out
}
