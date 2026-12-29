/**
 * A tool row reads its run state from the tool log, so the transcript's
 * running flag flipping (each move of the slot into or out of `tool_running`)
 * must not re-render every tool row of the turn, while a host option the row
 * does read still re-renders it. Rows are drawn through the real transcript
 * renderers, the way a chat pane draws them.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act } from '@testing-library/react'
import { Fragment, useMemo, useState } from 'react'
import { renderWithProviders, createTestStore } from './helpers'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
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

const ctxFor = (messages: ChatMessage[], index: number, running: boolean) => ({
  index,
  messages,
  running,
  key: `row-${index}`,
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: (children: unknown) => children,
  row: (children: unknown) => children,
}) as unknown as MessageRenderContext

let flip: (v: boolean) => void = () => {}

/** Draws every message through the transcript renderers; `on` drives either
 *  the context's running flag or the `transcriptHot` option. */
function Transcript({ messages, drive }: { messages: ChatMessage[]; drive: 'running' | 'transcriptHot' }) {
  const [on, setOn] = useState(false)
  flip = setOn
  const transcriptHot = drive === 'transcriptHot' && on
  const renderers = useMemo(() => mergeRenderers(createTranscriptRenderers({ slot: 'A', transcriptHot })), [transcriptHot])
  return <>{messages.map((m, i) => {
    const ctx = ctxFor(messages, i, drive === 'running' && on)
    return <Fragment key={String(m.ts)}>{resolveRenderer(m, renderers)!.render(m, ctx)}</Fragment>
  })}</>
}

function mount(rows: number, drive: 'running' | 'transcriptHot') {
  const messages = Array.from({ length: rows }, (_, i) => toolMsg(i))
  const store = createTestStore({
    chat: { activeSlot: 'A', messages, toolLog: messages.map((_, i) => logEntry(i)), slotRunning: true } as unknown as ChatState,
  })
  renderWithProviders(<Transcript messages={messages} drive={drive} />, { store })
  return bodyRenders.n
}

beforeEach(() => { localStorage.clear(); bodyRenders.n = 0; flip = () => {} })

describe('tool rows and the transcript running flag', () => {
  it.each([10, 30])('%i tool rows: flipping running re-renders no row', (rows) => {
    const mounted = mount(rows, 'running')
    for (let i = 0; i < 10; i++) act(() => { flip(i % 2 === 0) })
    expect(mounted).toBeGreaterThanOrEqual(rows)
    expect({ rows, rowRendersAfterTenFlips: bodyRenders.n - mounted }).toEqual({ rows, rowRendersAfterTenFlips: 0 })
  })

  it('a host option the row reads still re-renders every row', () => {
    const rows = 10
    const mounted = mount(rows, 'transcriptHot')
    act(() => { flip(true) })
    expect(bodyRenders.n - mounted).toBe(rows)
  })
})
