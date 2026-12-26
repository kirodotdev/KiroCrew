/**
 * A `crewmate.memory` card's rows (each memory the bot asks to delete or edit)
 * and a `memory.send` card's rows (each memory proposed for another bot), with a
 * checkbox. A send card's rows are grouped by kind. A list longer than a page
 * shows five rows at a time with Previous / Next under them: a card holds up to
 * 100 rows, and a list scrolling inside the chat's scroller sticks under a finger
 * on a phone. The range and its buttons sit above the rows, so they stay put
 * while pages of different heights change under them, and the card's top stays
 * where it was: nothing scrolls. Ticks are the card's own (`skip`), so they hold
 * across pages, and the card's buttons stay under the body on every page. Unticking a row re-previews the card with that row in `skip`,
 * so the plan the gateway runs is always the rows that are ticked. The last
 * ticked row cannot be unticked: declining the card is how to change nothing.
 */

import { useId, useLayoutEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { Btn, Checkbox } from '../components/ui'
import { usePagerFocus } from '../hooks/usePagerFocus'
import { noteInPlaceResize } from '../hooks/virtualizer/inPlaceResize'
import { fmtNumber } from '../i18n/format'
import { i18nT } from '../i18n/t'
import type { Card, CardChange } from '../api/cards'
import type { KindBodyProps } from './kindBodies'

/** Rows shown at a time; a list this long or shorter has no pager. */
export const MEMORY_PAGE_SIZE = 5

/** The nearest ancestor of *el* that scrolls vertically (the chat transcript). */
function scrollParent(el: HTMLElement | null): HTMLElement | null {
  for (let node = el?.parentElement ?? null; node; node = node.parentElement) {
    const { overflowY } = getComputedStyle(node)
    if ((overflowY === 'auto' || overflowY === 'scroll') && node.scrollHeight > node.clientHeight) return node
  }
  return null
}

/** The `field` of each row (`change_card_memory.ROW_FIELD`). */
export const MEMORY_ROW_FIELD = 'memory_change'

export function memoryRows(card: Pick<Card, 'kind' | 'changes'>): CardChange[] {
  if (card.kind !== 'crewmate.memory' && card.kind !== 'memory.send') return []
  const rows = card.changes.filter(c => c.field === MEMORY_ROW_FIELD && typeof c.index === 'number')
  if (card.kind !== 'memory.send') return rows
  // Lessons first, then experiences, then facts; the agent's order inside each.
  const rank = (r: CardChange) => (r.memory_kind === 'directive' ? 0 : r.memory_kind === 'episode' ? 1 : 2)
  return rows.map((r, at) => ({ r, at })).sort((a, b) => rank(a.r) - rank(b.r) || a.at - b.at).map(x => x.r)
}

/** The ticked rows' count, by what they do. */
export function memoryCounts(card: Pick<Card, 'kind' | 'changes'>): { deleted: number; edited: number } {
  const ticked = memoryRows(card).filter(r => r.included !== false)
  return {
    deleted: ticked.filter(r => r.action === 'delete').length,
    edited: ticked.filter(r => r.action === 'edit').length,
  }
}

/** How many ticked rows a send card sends. */
export function memorySendCount(card: Pick<Card, 'kind' | 'changes'>): number {
  return memoryRows(card).filter(r => r.included !== false).length
}

function rowHeading(row: CardChange, to: string): string {
  if (row.action === 'send') {
    if (row.memory_kind === 'episode') return i18nT('components.changeCards.memory_send_episode')
    // A lesson is the one kind the receiving bot acts on as a rule.
    if (row.memory_kind === 'directive') return i18nT('components.changeCards.memory_send_lesson', { name: to })
    return i18nT('components.changeCards.memory_send_fact')
  }
  const edit = row.action === 'edit'
  if (row.memory_kind === 'episode') {
    return i18nT(edit ? 'components.changeCards.memory_edit_episode' : 'components.changeCards.memory_delete_episode')
  }
  if (row.memory_kind === 'directive') {
    return i18nT(edit ? 'components.changeCards.memory_edit_lesson' : 'components.changeCards.memory_delete_lesson')
  }
  return i18nT(edit ? 'components.changeCards.memory_edit_fact' : 'components.changeCards.memory_delete_fact')
}

const text = (v: unknown) => (typeof v === 'string' ? v : v == null ? '' : JSON.stringify(v))

export function MemoryChangesBody({ card, disabled, preview }: KindBodyProps) {
  const id = useId()
  const rows = memoryRows(card)
  const [pageAt, setPage] = useState(0)
  const pager = usePagerFocus()
  // Where the pager sat on screen when Previous / Next was pressed. A page of
  // another height below it moves nothing above it, except the chat's own pin to
  // its bottom: that would carry the card under the finger. Put it back.
  const pagerRef = useRef<HTMLDivElement | null>(null)
  const pressedAt = useRef<number | null>(null)
  const turn = (to: number) => {
    const at = pagerRef.current
    pressedAt.current = at?.getBoundingClientRect().top ?? null
    // The page's new height lands below the pager, on screen: tell the chat's
    // virtualizer, or it reads the card as a row straddling the top and scrolls
    // by the change after this card has already put the pager back.
    if (at && pressedAt.current !== null) noteInPlaceResize(at, pressedAt.current)
    setPage(to)
  }
  const pages = Math.max(1, Math.ceil(rows.length / MEMORY_PAGE_SIZE))
  const page = Math.min(pageAt, pages - 1)
  const shown = rows.slice(page * MEMORY_PAGE_SIZE, (page + 1) * MEMORY_PAGE_SIZE)
  useLayoutEffect(() => {
    const before = pressedAt.current
    pressedAt.current = null
    const now = pagerRef.current?.getBoundingClientRect().top
    if (before === null || now === undefined || Math.abs(now - before) < 1) return
    const scroller = scrollParent(pagerRef.current)
    if (scroller) scroller.scrollTop += now - before
  }, [page])
  if (rows.length === 0) return null
  const sendTo = card.scope?.members?.[0] || String(card.params.to ?? '')
  const editable = card.status === 'pending' || card.status === 'failed'
  const ticked = rows.filter(r => r.included !== false).length
  const skip = rows.filter(r => r.included === false).map(r => r.index as number)
  const toggle = (index: number, on: boolean) => {
    const next = on ? skip.filter(i => i !== index) : [...skip, index]
    void preview?.({ ...card.params, skip: next.sort((a, b) => a - b) })
  }
  return (
    <>
    {pages > 1 && (
      <div ref={pagerRef} className="flex flex-wrap items-center justify-between gap-2 py-1" data-testid="change-card-memory-pager">
        <span role="status" aria-live="polite" className="text-[12px] tabular-nums text-muted" data-testid="change-card-memory-range">
          {i18nT('memoryEditing.page_range', {
            from: fmtNumber(page * MEMORY_PAGE_SIZE + 1),
            to: fmtNumber(page * MEMORY_PAGE_SIZE + shown.length),
            total: fmtNumber(rows.length),
          })}
        </span>
        <span className="flex gap-2">
          <Btn ref={pager.prevRef} type="button" aria-label={i18nT('memoryEditing.previous')} className="min-h-11 min-w-11 justify-center"
            disabled={page === 0} onClick={() => { turn(page - 1); pager.pressedPrev() }} data-testid="change-card-memory-prev">
            <ChevronLeft className="lucide-inline" aria-hidden="true" />
          </Btn>
          <Btn ref={pager.nextRef} type="button" aria-label={i18nT('memoryEditing.next')} className="min-h-11 min-w-11 justify-center"
            disabled={page === pages - 1} onClick={() => { turn(page + 1); pager.pressedNext() }} data-testid="change-card-memory-next">
            <ChevronRight className="lucide-inline" aria-hidden="true" />
          </Btn>
        </span>
      </div>
    )}
    <ul className="m-0 list-none p-0 py-1" data-testid="change-card-memory-rows">
      {shown.map(row => {
        const index = row.index as number
        const on = row.included !== false
        const boxId = `${id}-${index}`
        const lastTicked = on && ticked === 1
        return (
          <li key={index} className="flex items-start gap-2 border-t border-border py-2 first:border-t-0" data-testid="change-card-memory-row" data-included={on ? 'true' : 'false'}>
            <span className="flex min-h-11 shrink-0 items-start pt-[2px]">
              <Checkbox
                id={boxId}
                aria-label={rowHeading(row, sendTo)}
                aria-describedby={`${boxId}-text`}
                data-testid="change-card-memory-box"
                checked={on}
                disabled={disabled || !editable || !preview || lastTicked}
                onChange={e => toggle(index, e.target.checked)}
              />
            </span>
            <div className={`min-w-0 flex-1 text-[13px] leading-5 ${on ? 'text-text' : 'text-muted'}`}>
              <label htmlFor={boxId} className="block cursor-pointer font-medium">{rowHeading(row, sendTo)}</label>
              <div id={`${boxId}-text`}>
                {row.action === 'edit' ? (
                  <>
                    <p className="m-0 break-words text-muted">
                      <span className="mr-1 text-[12px]">{i18nT('components.changeCards.memory_now')}</span>
                      <span className={on ? 'line-through' : undefined}>{text(row.before)}</span>
                    </p>
                    <p className="m-0 break-words">
                      <span className="mr-1 text-[12px] text-muted">{i18nT('components.changeCards.memory_new')}</span>
                      {text(row.after)}
                    </p>
                  </>
                ) : row.action === 'send' ? (
                  <p className="m-0 break-words">{text(row.before)}</p>
                ) : (
                  <p className={`m-0 break-words text-muted${on ? ' line-through' : ''}`}>{text(row.before)}</p>
                )}
                {row.label && (
                  <p className="m-0 mt-0.5 break-words text-[12px] text-muted" data-testid="change-card-memory-reason">{row.label}</p>
                )}
                {/* A send card's last box stays ticked without a line: Decline below sends nothing. */}
                {lastTicked && editable && preview && row.action !== 'send' && (
                  <p className="m-0 mt-0.5 text-[12px] text-muted" data-testid="change-card-memory-last">{i18nT('components.changeCards.memory_last_ticked')}</p>
                )}
              </div>
            </div>
          </li>
        )
      })}
    </ul>
    </>
  )
}
