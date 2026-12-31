/**
 * An expanded reasoning trace keeps its follow latch when the turn regroups.
 *
 * A batch holding one reasoning burst renders loose; the first tool call wraps
 * it as a turn (groupDisplayItems' flushTurn), so the same reasoning row moves
 * under TurnBlock and its ThinkingBlock remounts. The host below is the chat
 * page's transcript reduced to the parts that decide this: the real grouping,
 * the real TurnBlock, the page's row key (`messageRowKey`) as the disclosure
 * key, and the page's disclosure store. A loose row and a turn are keyed
 * apart, as the page's virtualiser keys them, so the regroup remounts the row
 * exactly as it does on the page.
 *
 * jsdom has no layout, so the geometry is stubbed and scrollTop is backed by a
 * real per-element value the component can read back.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import type { ReactNode } from 'react'
import type { ChatMessage } from '../types'
import type { TurnItem } from '../pages/chat/types'
import ThinkingBlock from '../pages/chat/ThinkingBlock'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import { messageRowKey } from '../pages/chat/ChatPageMessageContent'
import { RowDisclosureProvider } from '../pages/chat/rowDisclosure'

const CONTENT_H = 1000
const VIEWPORT_H = 360 // the panel's max-h-[360px]

const msg = (role: string, content: string, ts: string): ChatMessage => ({ role, content, cls: '', ts })

const USER = msg('user', 'research this', '1')
const thought = (content: string) => msg('thinking', content, '2')
const TOOL = msg('tool', '🔧 Running: ls', '3')
const later = (content: string) => msg('thinking', content, '4')

const renderItem = (it: TurnItem): ReactNode => {
  if (it.kind !== 'single') return null
  const key = messageRowKey(it.msg, it.idx)
  return it.msg.role === 'thinking'
    ? <ThinkingBlock key={key} content={it.msg.content} disclosureKey={key} />
    : <div key={key}>{it.msg.content}</div>
}

function Transcript({ messages, slot = 's1' }: { messages: ChatMessage[]; slot?: string }) {
  const items = applyRunningState(groupDisplayItems(messages), true)
  return (
    <RowDisclosureProvider resetKey={slot}>
      {items.map((item, i) => (item.kind === 'turn'
        ? <div key={`${slot}-grp-${i}`}><TurnBlock turn={item} renderItem={renderItem} disclosureKey={`grp-${i}`} /></div>
        : <div key={`${slot}-row-${i}`}>{renderItem(item, i)}</div>))}
    </RowDisclosureProvider>
  )
}

describe('ThinkingBlock follow across a turn regroup', () => {
  // Per element: a remounted box is a new element and starts at the top, which
  // one shared value would hide.
  let scrollTops = new WeakMap<Element, number>()
  let writes: number[] = []
  // The first chunk fits the box; later ones overflow it, as on the page.
  let height = 100
  const body = () => screen.getByTestId('thinking-body')

  beforeEach(() => {
    vi.useFakeTimers()
    localStorage.setItem('mc-chat-config', JSON.stringify({ reasoningStartsExpanded: true }))
    scrollTops = new WeakMap()
    writes = []
    height = 100
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(() => height)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(VIEWPORT_H)
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
      configurable: true,
      get(this: Element) { return scrollTops.get(this) ?? 0 },
      set(this: Element, v: number) { scrollTops.set(this, v); writes.push(v) },
    })
  })

  afterEach(() => {
    Reflect.deleteProperty(HTMLElement.prototype, 'scrollTop')
    vi.restoreAllMocks()
    vi.useRealTimers()
    localStorage.clear()
  })

  /** Stream one burst loose, then land the tool call that wraps the turn. */
  const streamThenRegroup = (rerender: (ui: ReactNode) => void, beforeTool?: () => void) => {
    height = CONTENT_H
    rerender(<Transcript messages={[USER, thought('first second')]} />)
    expect(writes).toContain(CONTENT_H)
    beforeTool?.()
    const loose = body()
    rerender(<Transcript messages={[USER, thought('first second'), TOOL]} />)
    // The precondition the defect needs: the regroup remounted the block.
    expect(body()).not.toBe(loose)
  }

  it('keeps following new reasoning after the first tool call regroups the turn', () => {
    const { rerender } = render(<Transcript messages={[USER, thought('first')]} />)
    streamThenRegroup(rerender)
    expect(body().scrollTop).toBe(CONTENT_H)
    const regrouped = body()
    writes = []

    // A taller box, so only a pin that follows the new text writes this value.
    height = CONTENT_H + 400
    rerender(<Transcript messages={[USER, thought('first second'), TOOL, later('third')]} />)
    act(() => { vi.advanceTimersByTime(100) })

    expect(writes).toContain(CONTENT_H + 400)
    // The same element: the follow came from the carried latch, not a restore.
    expect(body()).toBe(regrouped)
  })

  it('does not carry a saved position into another slot whose rows share the key', () => {
    const { rerender } = render(<Transcript messages={[USER, thought('first')]} />)
    height = CONTENT_H
    rerender(<Transcript messages={[USER, thought('first second')]} />)
    expect(body().scrollTop).toBe(CONTENT_H)

    rerender(<Transcript messages={[USER, thought('first second')]} slot="s2" />)

    expect(body().scrollTop).toBe(0)
  })

  it('leaves a reader who scrolled up where they put it', () => {
    const { rerender } = render(<Transcript messages={[USER, thought('first')]} />)
    streamThenRegroup(rerender, () => {
      body().scrollTop = 100
      fireEvent.scroll(body())
    })
    expect(body().scrollTop).toBe(100)
    writes = []

    rerender(<Transcript messages={[USER, thought('first second'), TOOL, later('third')]} />)
    act(() => { vi.advanceTimersByTime(100) })

    expect(writes).toEqual([])
    expect(body().scrollTop).toBe(100)
  })
})
