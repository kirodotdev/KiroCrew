/**
 * A `crewmate.memory` card's rows (each memory the bot asks to delete or edit)
 * and a `memory.send` card's rows (each memory proposed for another bot), with a
 * checkbox. A send card's rows are grouped by kind and its list scrolls. Unticking a row re-previews the card with that row in `skip`,
 * so the plan the gateway runs is always the rows that are ticked. The last
 * ticked row cannot be unticked: declining the card is how to change nothing.
 */

/** The checkbox column the fade leaves untouched, so a box the person can still
 *  tick is never dimmed: the row's 8px gap plus its 16px box, with room. */
const BOX_COLUMN_PX = 32

/** A mask, never a colour, so it reads the same on every theme: the list fades
 *  to its bottom edge while more is below, except over the checkbox column. */
function bottomFade(more: boolean): CSSProperties | undefined {
  if (!more) return undefined
  // The fade is 24px tall, as tall as the avatar library's scroll-edge fade. One
  // whole literal, so the copy gate reads it as a CSS value, not words.
  const image = 'linear-gradient(#000, #000), linear-gradient(to bottom, #000 calc(100% - 24px), transparent)'
  const size = `${BOX_COLUMN_PX}px 100%, 100% 100%`
  return { maskImage: image, WebkitMaskImage: image, maskSize: size, WebkitMaskSize: size, maskRepeat: 'no-repeat', WebkitMaskRepeat: 'no-repeat' }
}
import { useCallback, useEffect, useId, useRef, useState, type CSSProperties } from 'react'
import { Checkbox } from '../components/ui'
import { i18nT } from '../i18n/t'
import type { Card, CardChange } from '../api/cards'
import type { KindBodyProps } from './kindBodies'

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
  const scrolls = card.kind === 'memory.send'
  // Whether the send list has more below its bottom edge (the fade shows only then).
  const listRef = useRef<HTMLUListElement | null>(null)
  const [more, setMore] = useState(false)
  // 2px, not 0: a fractional scroll offset otherwise leaves the fade at the end.
  const readMore = useCallback((el: HTMLElement | null) => { if (el) setMore(el.scrollHeight - el.scrollTop - el.clientHeight > 2) }, [])
  // Measured after layout and again when the rows change, not in the ref callback.
  useEffect(() => { if (scrolls) readMore(listRef.current) }, [scrolls, readMore, rows.length])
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
    <ul ref={scrolls ? listRef : undefined} onScroll={scrolls ? e => readMore(e.currentTarget) : undefined}
      style={scrolls ? bottomFade(more) : undefined} data-fade={scrolls && more ? 'bottom' : undefined}
      className={`m-0 list-none p-0 py-1${scrolls ? ' max-h-[60vh] overflow-y-auto overscroll-contain' : ''}`} data-testid="change-card-memory-rows">
      {rows.map(row => {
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
  )
}
