import type { ChatMessage } from '../types'
import type { DisplayItem, TurnItem } from '../pages/chat/types'

// Content features of a transcript row, for the virtualizer's height model
// (HeightIndex.fitModel). An unmeasured row used to be priced at the mean of
// the measured ones; a row with a code block or a table is several times that,
// and the difference landed as a jump when the row mounted under a fast fling.
//
// Each feature counts something that adds height in roughly fixed steps:
// wrapped text lines, code lines, table rows, blocks (their margins), tool
// rows. The weights are refitted to the measured rows of each width scope, so
// `ROW_HEIGHT_PRIOR` only has to be in the right range for the first screens.
// shortcut: text wraps at an average glyph width, not the real font; upgrade
// to canvas measureText if a non-Latin transcript shows a large fit residual.

/** Feature order: [1, user lines, prose lines, blocks, code lines, code
 *  blocks, table rows, tool rows, tool groups]. Rounded from fits to a fully
 *  measured 1000-row transcript at a 390 px and a 1100 px column. */
export const ROW_HEIGHT_PRIOR: readonly number[] = [56, 16, 18, 8, 20, 70, 80, 15, 40]

/** Average glyph width of transcript prose, px. */
const GLYPH_PX = 7.6
/** The transcript column caps at --mc-content-width (900 px by default). */
const COLUMN_MAX_PX = 900
const COLUMN_PAD_PX = 40
/** The user's bubble is narrower than the column. */
const USER_BUBBLE_SHARE = 0.75

const FENCE = /^\s*(```|~~~)/
const TABLE_ROW = /^\s*\|.*\|\s*$/
const TABLE_RULE = /^\s*\|?\s*:?-{3,}/

function wrapped(len: number, perLine: number): number {
  return len === 0 ? 0 : Math.ceil(len / perLine)
}

function addMarkdown(f: number[], text: string, perLine: number): void {
  let inCode = false
  let prevBlank = true
  for (const line of text.split('\n')) {
    if (FENCE.test(line)) {
      if (!inCode) f[5] += 1
      inCode = !inCode
      prevBlank = false
      continue
    }
    if (inCode) { f[4] += 1; continue }
    const t = line.trim()
    if (t === '') { prevBlank = true; continue }
    if (TABLE_ROW.test(line)) {
      if (!TABLE_RULE.test(line)) f[6] += 1
      if (prevBlank) f[3] += 1
      prevBlank = false
      continue
    }
    // A heading or a list item starts its own block, as does text after a gap.
    if (prevBlank || /^(#{1,6}\s|[-*+]\s|\d+[.)]\s|>)/.test(t)) f[3] += 1
    f[2] += wrapped(t.length, perLine)
    prevBlank = false
  }
}

function addMessage(f: number[], m: ChatMessage, perLine: number): void {
  const text = m.rawText ?? m.content ?? ''
  if (m.role === 'user') {
    f[1] += text.split('\n').reduce((n, l) => n + Math.max(1, wrapped(l.length, perLine * USER_BUBBLE_SHARE)), 0)
  } else if (m.role === 'assistant' || m.role === 'streaming') {
    addMarkdown(f, text, perLine)
  } else {
    f[7] += 1
  }
}

function addTurnItem(f: number[], t: TurnItem, perLine: number): void {
  if (t.kind === 'single') { addMessage(f, t.msg, perLine); return }
  f[8] += 1
  for (const m of t.msgs) addMessage(f, m, perLine)
}

/**
 * Returns the feature reader for one column width. Results are memoized per
 * item object: display items are rebuilt when their content changes, so a
 * cached vector is never stale, and the virtualizer reads every row's vector
 * on each refit.
 */
export function rowHeightFeatures(columnPx: number): (item: DisplayItem) => readonly number[] {
  const perLine = Math.max(16, (Math.min(columnPx, COLUMN_MAX_PX) - COLUMN_PAD_PX) / GLYPH_PX)
  const memo = new WeakMap<DisplayItem, readonly number[]>()
  return (item) => {
    const hit = memo.get(item)
    if (hit) return hit
    const f = [1, 0, 0, 0, 0, 0, 0, 0, 0]
    if (item.kind === 'turn') for (const t of item.items) addTurnItem(f, t, perLine)
    else addTurnItem(f, item, perLine)
    memo.set(item, f)
    return f
  }
}
