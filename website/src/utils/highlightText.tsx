import React from 'react'

export function escapeRegex(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * The words of a search query that get marked: the one reading the result list's
 * fallback (`matchRanges`) and the preview of a hit share. Words of two or more
 * characters (a one-letter word would mark half a text), with quotes dropped and an
 * excluded `-word` left out.
 */
export function queryWords(query: string): string[] {
  return query
    .split(/\s+/)
    .filter(w => !w.startsWith('-'))
    .map(w => w.replace(/^"+|"+$/g, ''))
    .filter(w => w.length >= 2)
}

/**
 * The regex source that marks *term* in a transcript. A query of several words marks
 * each word, as the result list does, the longest first (see {@link queryWords}). A term
 * with no such word (one letter) is marked as it is.
 */
export function searchPattern(term: string): string {
  const words = queryWords(term)
  const parts = words.length > 0 ? [...new Set(words)].sort((a, b) => b.length - a.length) : [term]
  return parts.map(escapeRegex).join('|')
}

/**
 * Split text on search term matches and wrap in <mark> elements.
 * @param currentOcc — 0-based index of the occurrence that gets `search-current`.
 *                     -1 means all occurrences get `search-match`.
 */
export function highlightText(
  text: string,
  term: string,
  caseSensitive: boolean,
  currentOcc: number,
  byWord = false,
): React.ReactNode {
  if (!term) return text
  const pattern = byWord ? searchPattern(term) : escapeRegex(term)
  const regex = new RegExp(`(${pattern})`, caseSensitive ? 'g' : 'gi')
  const parts = text.split(regex)
  if (parts.length === 1) return text
  // split(regex) with capture group alternates: even = non-match, odd = match
  let occIdx = 0
  return parts.map((part, i) => {
    if (i % 2 === 1) {
      const cls = occIdx === currentOcc ? 'search-current' : 'search-match'
      occIdx++
      return <mark key={i} className={cls}>{part}</mark>
    }
    return part
  })
}
