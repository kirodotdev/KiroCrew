import { endsParkedTurn, isParkedPrompt, isSynthesisInjection, opensRunTurn } from './groupDisplayItems'
import type { ChatMessage } from '../../types'
import type { DisplayItem } from './types'

export interface NewestFirstRows<T> {
  /** The same row objects, newest turn block first. Rows inside a block keep
   *  their chronological order, so a turn still reads prompt, then reply. */
  rows: T[]
  /** Index in `rows` of the LAST row of the newest block: where the live reply
   *  streams in the top-down layout, the role `rows.length - 1` plays in the
   *  chronological one. -1 for an empty list. */
  headBlockEnd: number
  /** `chrono[i]` is the chronological index of `rows[i]`. Row keys read it
   *  (`uniqueRowKeys`): their position rules (the headless oldest turn, the
   *  trailing turn, the duplicate tie-break) are chronological. */
  chrono: number[]
}

/** The message a display row leads with, for the block-boundary test. */
const leadMessage = (it: DisplayItem): ChatMessage | undefined => {
  if (it.kind === 'single') return it.msg
  if (it.kind === 'group') return it.msgs[0]
  const first = it.items[0]
  if (!first) return undefined
  return first.kind === 'single' ? first.msg : first.msgs[0]
}

/**
 * Does this display row open a run-turn block? A wake turn opens one because
 * it has no prompt row of its own. An `interim` fold never opens one: it holds
 * the sub-agent completions of the fan-out it folds and belongs to the block
 * of the prompt that started that fan-out. Every other row opens a block only
 * when its lead message opens a run turn by `opensRunTurn`; a steer or parked
 * send stays in the running turn. The synthesis inject never opens one either:
 * the answer it leads answers the same prompt.
 */
export const opensTurnBlock = (it: DisplayItem): boolean => {
  if (it.kind === 'turn') {
    if (it.interim) return false
    if (it.wake) return true
  }
  const lead = leadMessage(it)
  return lead !== undefined && opensRunTurn(lead) && !isSynthesisInjection(lead)
}

/** A parked prompt: a row that starts nothing yet (`opensRunTurn` is false) but runs
 *  later by reusing this very row. Pass it with `endsParkedRow` only for rows that
 *  `groupDisplayItems` built with `splitAtTurnEnd` on. */
export const isParkedRow = (it: DisplayItem): boolean => {
  if (it.kind !== 'single') return false
  return isParkedPrompt(it.msg)
}

/** Does this display row end the run turn a parked prompt waits behind? Any of its
 *  messages can carry the gateway's mark (`endsParkedTurn`): with a prompt waiting,
 *  the grouping closed the row at the mark (`parkedTurnEnds`), and with none, a
 *  report row (an error card, a notice) can follow the end inside a turn row. */
export const endsParkedRow = (it: DisplayItem): boolean => {
  if (it.kind === 'single') return endsParkedTurn(it.msg)
  if (it.kind === 'group') return it.msgs.some(endsParkedTurn)
  return it.items.some(t => (t.kind === 'single' ? endsParkedTurn(t.msg) : t.msgs.some(endsParkedTurn)))
}

/**
 * Reorder transcript rows for the top-down layout: split them into turn blocks
 * (an opener row plus every row after it up to the next opener) and emit the
 * blocks newest first. Rows before the first opener (a compaction card or a
 * leading reply whose prompt is on an unloaded page) form the oldest block.
 *
 * With `isParked` and `endsTurn` given (`isParkedRow`, `endsParkedRow`), a parked
 * prompt (written while a turn runs, run later on its own row) is drawn above the
 * running turn, at the head of its block, newest first. When that turn ends, the
 * oldest parked prompt heads a new block that takes the rows after the end, so the
 * turn that starts is the newest. An end with no prompt waiting marks nothing, as
 * in `parkedTurnEnds`. No drawn row changes its place relative to another
 * across these steps. Each row keeps its chronological index (`chrono`). The
 * defaults move nothing, because the move is right only when the grouping closed
 * a batch at each turn end (`parkedTurnEnds`).
 *
 * Pure, O(n), and returns the input row objects unchanged so keyed memo and
 * height caches survive the reorder. The predicates let a caller with its own
 * row shape reuse the block rule.
 */
export function orderTurnsNewestFirst<T = DisplayItem>(
  items: readonly T[],
  isOpener: (it: T) => boolean = opensTurnBlock as unknown as (it: T) => boolean,
  isParked: (it: T) => boolean = () => false,
  endsTurn: (it: T) => boolean = () => false,
): NewestFirstRows<T> {
  if (items.length === 0) return { rows: [], headBlockEnd: -1, chrono: [] }
  // Blocks as chronological indices. Index 0 always starts a block, whether or
  // not it is an opener. `waiting` holds the parked prompts drawn at the block's
  // head, newest first, above `rows`.
  const blocks: { waiting: number[]; rows: number[] }[] = [{ waiting: [], rows: [] }]
  // Parked prompts whose turn has not started, oldest first. They all wait in
  // the newest block.
  let parked: number[] = []
  for (let i = 0; i < items.length; i++) {
    const it = items[i]
    const newest = blocks[blocks.length - 1]
    if (i > 0 && isOpener(it)) {
      blocks.push({ waiting: [], rows: [i] })
      // A prompt still waiting stays at the head of the block it waited in.
      parked = []
      continue
    }
    if (isParked(it)) {
      parked.push(i)
      newest.waiting.push(i)
      // A parked prompt carries the end when the turn it waited behind wrote
      // nothing after it: that turn ended above this prompt.
      if (!endsTurn(it)) continue
    } else {
      newest.rows.push(i)
      if (parked.length === 0 || !endsTurn(it)) continue
    }
    // The oldest waiting prompt's turn starts: it heads a new block, and the
    // prompts behind it wait at that block's head. Every drawn row keeps its
    // place relative to the others, so React moves no row (and no inline app
    // frame reloads); the new turn's rows land between its prompt and the old block.
    const head = parked.shift() as number
    blocks.push({ waiting: [...parked], rows: [head] })
    newest.waiting = []
  }
  const rows: T[] = []
  const chrono: number[] = []
  let headBlockEnd = -1
  for (let b = blocks.length - 1; b >= 0; b--) {
    const { waiting, rows: own } = blocks[b]
    for (let w = waiting.length - 1; w >= 0; w--) { rows.push(items[waiting[w]]); chrono.push(waiting[w]) }
    for (const i of own) { rows.push(items[i]); chrono.push(i) }
    if (b === blocks.length - 1) headBlockEnd = rows.length - 1
  }
  return { rows, headBlockEnd, chrono }
}
