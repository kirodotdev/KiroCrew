/**
 * Feature: chat-virtualizer -- a render that React throws away.
 *
 * The page draws its rows in a deferred render, and a newer update can overtake it: an
 * edit cuts the chat, the gateway refuses it, and the rows are back before the cut was on
 * screen. What such a render noted about the reader's row is for a commit that never comes.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { closeList, openList, rows, type ListProps } from './flowList'

const ROW = 100
const START = 20 * ROW + 50
const all = rows('m', 60)
const tall = { id: 'tall' }
/** `m10`, which is above the screen, has another row in its place. */
const replaced = all.map(it => (it.id === 'm10' ? tall : it))
const list = (items: ListProps['items']): ListProps => ({ items, sessionId: 'chat', estimatedHeight: ROW, followOutput: true })

describe('useVirtualChat: a render that React throws away', () => {
  beforeEach(() => { localStorage.clear(); vi.useFakeTimers() })
  afterEach(() => { closeList(); vi.useRealTimers() })
  /** A reader with `m20` at the top of the screen. */
  const open = () => {
    const t = openList(list(all), id => (id === 'tall' ? 3 * ROW : ROW))
    t.readAt(START)
    return t
  }

  it.each([
    ['rows were cut below the screen', all.slice(0, 30)],
    ['rows came at the end', [...all, ...rows('new', 3)]],
    ['a row came above the screen', [...all.slice(0, 10), tall, ...all.slice(10)]],
    ['a row above the screen was replaced', replaced],
    ['the first row was replaced', [tall, ...all.slice(1)]],
    ['older rows came', [...rows('old', 10), ...all]],
  ])('moves no reader, then, as they scroll on or at the next row, when %s in it', (_what, items) => {
    const t = open()
    const was = t.screen()
    t.drawInVain(list(items))
    t.show(list([...all]))
    expect(t.screen()).toEqual(was)
    for (let top = START; top < START + 10 * ROW; top += 70) {
      t.readAt(top, 200)
      const first = Math.floor(top / ROW)
      expect(t.screen()[0]).toEqual({ id: `m${first}`, top: first * ROW - top })
    }
    const here = t.screen()
    t.show(list([...all, ...rows('last', 1)]))
    expect(t.screen()).toEqual(here)
  })

  it('leaves the next render its own correction', () => {
    const t = open()
    const was = t.screen()
    t.drawInVain(list(replaced))
    t.show(list(replaced))
    expect(t.screen()).toEqual(was)
  })
})
