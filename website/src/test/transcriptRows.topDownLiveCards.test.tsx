import { describe, it, expect } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useTranscriptRows } from '../pages/chat/page/transcriptRows'
import type { DisplayItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

/**
 * The live cards of the top-down layout. `placeLiveCards` walks the rows oldest
 * to newest (the running turn is the last one), so the page places them on the
 * chronological rows and looks them up by row identity, which the newest-first
 * reorder keeps. Placed on the reordered rows, the walk would start at the
 * oldest turn's final reply and drop the running turn's desktop card.
 */
const T0 = 1_780_000_000
const user = (at: number, meta: Record<string, unknown> = {}): ChatMessage =>
  ({ role: 'user', content: `ask ${at}`, cls: '', ts: String(T0 + at), meta } as ChatMessage)
const reply = (at: number): ChatMessage =>
  ({ role: 'assistant', content: `reply ${at}`, cls: '', ts: String(T0 + at), meta: { turn_stats: { credits: 1 } } } as ChatMessage)
const tool = (at: number, name: string): ChatMessage =>
  ({ role: 'tool', content: `🔧 ${name}`, cls: '', ts: String(T0 + at), meta: { tool_call_id: `tc-${at}`, tool_name: name } } as ChatMessage)

// An older turn that ended, then the running turn: a desktop call, and a steer
// sent into it after the call.
const DESKTOP = tool(3, 'computer_get_state')
const MESSAGES = [user(0), reply(1), user(2), DESKTOP, user(4, { steer: true })]

const holds = (it: DisplayItem, msg: ChatMessage): boolean => {
  if (it.kind === 'single') return it.msg === msg
  if (it.kind === 'group') return it.msgs.includes(msg)
  return it.items.some(sub => (sub.kind === 'single' ? sub.msg === msg : sub.msgs.includes(msg)))
}

const page = (topDown: boolean) =>
  renderHook(() => useTranscriptRows({
    messages: MESSAGES,
    slotRunning: true,
    activeSlot: 'zzl-slot',
    appToolCallIds: new Set(),
    displayItemsRef: { current: [] },
    scrollerRef: { current: null } as never,
    topDown,
  })).result.current

describe('useTranscriptRows -- live cards in the top-down layout', () => {
  it('holds the running turn\'s desktop card in both layouts', () => {
    for (const topDown of [false, true]) {
      const { renderedDisplayItems, turnLive } = page(topDown)
      const held = renderedDisplayItems.filter(it => turnLive(it)?.desktopHeld)
      expect(held, `topDown=${topDown}`).toHaveLength(1)
      expect(holds(held[0], DESKTOP), `topDown=${topDown}`).toBe(true)
    }
  })

  it('draws the running turn first in the top-down layout', () => {
    // Proves the case above runs on reordered rows: the newest block leads.
    const chronological = page(false).renderedDisplayItems
    const topDown = page(true).renderedDisplayItems
    expect(holds(chronological[0], MESSAGES[0])).toBe(true)
    expect(holds(topDown[0], MESSAGES[2])).toBe(true)
    expect(new Set(topDown)).toEqual(new Set(chronological))
  })
})
