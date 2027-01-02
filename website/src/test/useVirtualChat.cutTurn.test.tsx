/**
 * Feature: chat-virtualizer -- a turn that gets the rest of its messages under a moving reader.
 *
 * Old rows come page by page, and the foot of a page can cut a turn: its row is a closed
 * fold until the next page brings the answer. A reader who scrolls on leaves that row
 * behind a moment later, and a spacer takes its place. A spacer of the fold's height
 * shows at the end of the chat: the right height comes back there in one step and moves
 * the text against the wheel.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { closeList, openList, rows, type ListProps } from './flowList'

const ROW = 100
const FOLD = 28
const WHEEL = 60
const page = rows('m', 30)
const cut = page[29]
const all = [...page, ...rows('n', 30)]

describe('useVirtualChat: a cut turn that gets its answer while the reader scrolls', () => {
  beforeEach(() => { localStorage.clear(); vi.useFakeTimers() })
  afterEach(() => { closeList(); vi.useRealTimers() })

  it.each([['is drawn', 40], ['is measured, and below the drawn rows', 28]])('moves the text with the wheel only, to the end of the chat, when the page lands while the row %s', (_when, landsAt) => {
    let whole = false
    const list = (items: ListProps['items']): ListProps => ({
      items, sessionId: 'chat', estimatedHeight: ROW, followOutput: true,
      // The first and the last message of a row: the answer is the cut turn's new last one.
      getAltId: it => it.id,
      getStableId: it => (whole && it === cut ? 'answer' : it.id),
    })
    const t = openList(list(page), id => (id === cut.id && !whole ? FOLD : ROW))
    t.readAt(0)
    const against: number[] = []
    for (let turn = 0; turn < 100; turn++) {
      if (turn === landsAt) {
        whole = true
        t.show(list(all))
      }
      const was = new Map(t.screen().map(row => [row.id, row.top]))
      const wheel = Math.min(WHEEL, t.below())
      // The next turn of the wheel comes before the list takes the reader for at rest.
      t.readAt(t.scroller.scrollTop + WHEEL, 80)
      for (const { id, top } of t.screen()) if (was.has(id)) against.push(Math.round(top - was.get(id)! + wheel))
    }
    expect(t.below()).toBe(0)
    expect(against.filter(px => px !== 0)).toEqual([])
  })
})
