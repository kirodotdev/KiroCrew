/**
 * A row can draw nothing: a reply without visible text, a section marker while the
 * markers are off, a turn of hidden steps. An older page waits until the rows around
 * the reader are measured, so a reader at the top must still get it when one of those
 * rows is such a row, for as long as they keep asking.
 */
import { endFlowPage, openChat, startFlowPage } from './chatPageFlowSetup'
import { act, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import VirtualTranscript from '../chat-core/transcript/VirtualTranscript'
import type { DisplayItem } from '../pages/chat/types'
import { savedRow, savedRows } from './fakeTranscriptServer'
import { installFlowFrames, type FlowFrames } from './flowFrames'

/** Prompts and replies by turns, each one a row of the list. The page opens on the last
 *  hundred, `FIRST` and on. */
const COUNT = 260
const FIRST = COUNT - 100

describe('the chat page', () => {
  beforeEach(startFlowPage)
  afterEach(endFlowPage)

  it.each([
    ['only rows that draw', []],
    ['a reply without visible text', [savedRow(171, { content: '\u200b' })]],
    ['a section marker while the markers are off', [savedRow(171, { role: 'section_marker' })]],
    ['a turn of hidden steps', [171, 172, 173].map(i => savedRow(i, { role: 'tool' }))],
  ])('asks for the next page at the top: %s', { timeout: 30_000 }, async (_what, blank) => {
    const rows = savedRows(COUNT)
    rows.splice(171, blank.length, ...blank)
    const t = await openChat(rows, { hold: q => q.has('before') })
    await t.settle()
    for (let moves = 0; moves < 20; moves++) {
      t.scrollBy(-900)
      await t.settle(1000)
    }
    expect(t.scroller().scrollTop).toBe(0)
    expect(t.server.reads.slice(1).map(String)).toEqual([`limit=100&before=${FIRST}`])
  })
})

describe('a transcript pane', () => {
  let browser: FlowFrames
  beforeEach(() => {
    vi.useFakeTimers()
    browser = installFlowFrames({
      height: 600, width: 400,
      heightOf: block => (block.hasAttribute('data-display-index') ? 80 * block.childElementCount
        : block.querySelector('[data-testid="load-earlier-messages"]') ? 36 : Number.parseFloat(block.style.height) || 0),
    })
  })
  afterEach(() => { browser.undo(); vi.useRealTimers() })

  it.each([
    ['only rows that draw', -1],
    ['a row that draws nothing', 3],
  ])('asks its host for the next page at the top: %s', (_what, blank) => {
    const items: DisplayItem[] = savedRows(40).map((msg, idx) => ({ kind: 'single', msg, idx }))
    const onLoad = vi.fn()
    const { container } = render(
      <VirtualTranscript
        items={items} sessionId="pane" earlier={{ hasMore: true, loading: false, failed: false, onLoad }}
        renderRow={(_item, i) => (i === blank ? null : <p>{i}</p>)}
      />,
    )
    const scroller = container.querySelector<HTMLElement>('.chat-container')!
    for (let moves = 0; moves < 10; moves++) {
      act(() => {
        scroller.dispatchEvent(new WheelEvent('wheel', { deltaY: -900, bubbles: true }))
        scroller.scrollTop -= 900
      })
      for (let waited = 0; waited < 1000; waited += 40) browser.frame(40)
    }
    expect(scroller.scrollTop).toBe(0)
    expect(onLoad).toHaveBeenCalled()
  })
})
