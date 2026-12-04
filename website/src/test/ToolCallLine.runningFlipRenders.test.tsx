/**
 * A tool row reads its run state from the tool log, so the host's `running`
 * prop flipping (each move of the slot into or out of `tool_running`) must not
 * re-render every tool row of the turn, while any other prop change still does.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act } from '@testing-library/react'
import { useState } from 'react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'

const bodyRenders = vi.hoisted(() => ({ n: 0 }))
vi.mock('../i18n/useLanguageGeneration', async (importOriginal) => {
  const real = await importOriginal<typeof import('../i18n/useLanguageGeneration')>()
  return { ...real, useLanguageGeneration: () => { bodyRenders.n++; return real.useLanguageGeneration() } }
})

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

type ChatState = RootState['chat']

const toolMsg = (i: number): ChatMessage =>
  ({ role: 'tool', content: `🔧 Running: echo ${i}`, cls: '', ts: i + 1, meta: { tool_call_id: `tc_${i}`, purpose: `Run ${i}` } }) as unknown as ChatMessage
const logEntry = (i: number) => ({ type: 'tool', text: `echo ${i}`, tool_call_id: `tc_${i}`, input: 'x', ts: i + 1 })

beforeEach(() => { localStorage.clear(); bodyRenders.n = 0 })

describe('tool rows and the running prop', () => {
  it.each([10, 30])('%i tool rows: flipping running re-renders no row', (rows) => {
    const messages = Array.from({ length: rows }, (_, i) => toolMsg(i))
    const store = createTestStore({
      chat: { activeSlot: 'A', messages, toolLog: messages.map((_, i) => logEntry(i)), slotRunning: true } as unknown as ChatState,
    })
    let flip: (v: boolean) => void = () => {}
    function Host() {
      const [running, setRunning] = useState(true)
      flip = setRunning
      return <>{messages.map(m => <ToolCallLine key={String(m.ts)} message={m} running={running} />)}</>
    }
    renderWithProviders(<Host />, { store })
    const mounted = bodyRenders.n
    for (let i = 0; i < 10; i++) act(() => { flip(i % 2 === 1) })
    expect(mounted).toBeGreaterThanOrEqual(rows)
    expect({ rows, rowRendersAfterTenFlips: bodyRenders.n - mounted }).toEqual({ rows, rowRendersAfterTenFlips: 0 })
  })

  it.each([
    ['a changed prop', (on: boolean) => ({ transcriptHot: on })],
    ['an added prop', (on: boolean) => (on ? { appInPanel: false } : {})],
  ])('%s still re-renders every row', (_name, propsFor) => {
    const rows = 10
    const messages = Array.from({ length: rows }, (_, i) => toolMsg(i))
    const store = createTestStore({
      chat: { activeSlot: 'A', messages, toolLog: messages.map((_, i) => logEntry(i)), slotRunning: true } as unknown as ChatState,
    })
    let flip: (v: boolean) => void = () => {}
    function Host() {
      const [on, setOn] = useState(false)
      flip = setOn
      return <>{messages.map(m => <ToolCallLine key={String(m.ts)} message={m} running {...propsFor(on)} />)}</>
    }
    renderWithProviders(<Host />, { store })
    const mounted = bodyRenders.n
    act(() => { flip(true) })
    expect(bodyRenders.n - mounted).toBe(rows)
  })
})
