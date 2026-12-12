// A call that has streamed some output is still running: its pill keeps the
// running spinner until the call's final result. The gateway sends the
// streamed stdout of a running command as `tool_result` frames with
// `final: false`, each carrying the output so far
// (dashboard/chat_turn/tool_results.py, `"final": bool(_tool_terminal)`).

import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { clearPendingPermissions, setSlotRunning, sseToolResult } from '../store/chatSlice'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'

type ChatState = RootState['chat']

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const NOW_MS = 1_700_000_000_000

afterEach(() => { vi.useRealTimers() })

const row = (id: string): ChatMessage =>
  ({ role: 'tool', content: '🔧 Running: make build', cls: '', meta: { tool_call_id: id, kind: 'execute' } })
const entry = (id: string) =>
  ({ type: 'tool', text: 'make build', tool_call_id: id, is_shell: true, kind: 'execute', ts: NOW_MS - 30_000, created_at: NOW_MS - 30_000 })

/** The running spinners in the rendered pills. */
const spinners = (container: HTMLElement) => container.querySelectorAll('.animate-spin').length

function setup(ids: string[]) {
  vi.useFakeTimers()
  vi.setSystemTime(NOW_MS)
  const messages = ids.map(row)
  const store = createTestStore({
    chat: { messages, activeSlot: 'S', toolLog: ids.map(entry), slotRunning: true } as unknown as ChatState,
  })
  return { store, messages }
}

const frame = (id: string, output: string, final: boolean) =>
  sseToolResult({ slot: 'S', tool_call_id: id, output, final })

describe('a pill whose call has streamed output', () => {
  it('keeps its running spinner after a mid-stream result frame', () => {
    const { store, messages } = setup(['tc_1'])
    const { container } = renderWithProviders(<ToolCallLine message={messages[0]} running={true} />, { store })
    expect(spinners(container)).toBe(1)
    act(() => { store.dispatch(frame('tc_1', 'compiling 1/40', false)) })
    expect(spinners(container)).toBe(1)
  })

  it('keeps it through a second mid-stream frame', () => {
    const { store, messages } = setup(['tc_1'])
    const { container } = renderWithProviders(<ToolCallLine message={messages[0]} running={true} />, { store })
    act(() => {
      store.dispatch(frame('tc_1', 'compiling 1/40', false))
      store.dispatch(frame('tc_1', 'compiling 1/40\ncompiling 2/40', false))
    })
    expect(spinners(container)).toBe(1)
  })

  it('settles on the final result', () => {
    const { store, messages } = setup(['tc_1'])
    const { container } = renderWithProviders(<ToolCallLine message={messages[0]} running={true} />, { store })
    act(() => {
      store.dispatch(frame('tc_1', 'compiling 1/40', false))
      store.dispatch(frame('tc_1', 'built', true))
    })
    expect(spinners(container)).toBe(0)
  })

  it('settles on a result frame from an older gateway (no `final` field)', () => {
    const { store, messages } = setup(['tc_1'])
    const { container } = renderWithProviders(<ToolCallLine message={messages[0]} running={true} />, { store })
    act(() => { store.dispatch(sseToolResult({ slot: 'S', tool_call_id: 'tc_1', output: 'built' })) })
    expect(spinners(container)).toBe(0)
  })

  it('keeps only the streaming call running when a parallel call has returned', () => {
    const { store, messages } = setup(['tc_1', 'tc_2'])
    const first = renderWithProviders(<ToolCallLine message={messages[0]} running={true} />, { store })
    const second = renderWithProviders(<ToolCallLine message={messages[1]} running={true} />, { store })
    act(() => {
      store.dispatch(frame('tc_1', 'tests passed', true))
      store.dispatch(frame('tc_2', 'compiling 1/40', false))
    })
    expect(spinners(first.container)).toBe(0)
    expect(spinners(second.container)).toBe(1)
  })

  it('keeps it in a pane that shows a background slot', () => {
    vi.useFakeTimers()
    vi.setSystemTime(NOW_MS)
    const message = row('tc_1')
    const store = createTestStore({
      chat: {
        messages: [], activeSlot: 'A', toolLog: [], slotRunning: false,
        slotMessages: { S: [message] },
        slotActivity: { S: { toolLog: [entry('tc_1')], subagents: {} } },
        slotRun: { S: { state: 'streaming' } },
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={message} running={true} slot="S" />, { store })
    expect(spinners(container)).toBe(1)
    act(() => { store.dispatch(frame('tc_1', 'compiling 1/40', false)) })
    expect(spinners(container)).toBe(1)
  })

  it('reads stopped after a Stop mid-stream and still shows the streamed output', () => {
    const { store, messages } = setup(['tc_1'])
    const { container } = renderWithProviders(<ToolCallLine message={messages[0]} running={true} />, { store })
    act(() => {
      store.dispatch(frame('tc_1', 'compiling 1/40', false))
      store.dispatch(clearPendingPermissions())
    })
    expect(spinners(container)).toBe(0)
    expect(container.querySelectorAll('.text-danger').length).toBe(1)
    expect(container.querySelectorAll('.text-ok').length).toBe(0)
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.getByText('compiling 1/40')).toBeTruthy()
  })

  it('settles when the turn ends with the call still streaming', () => {
    const { store, messages } = setup(['tc_1'])
    const { container } = renderWithProviders(<ToolCallLine message={messages[0]} running={true} />, { store })
    act(() => { store.dispatch(frame('tc_1', 'compiling 1/40', false)) })
    expect(spinners(container)).toBe(1)
    act(() => { store.dispatch(setSlotRunning(false)) })
    expect(spinners(container)).toBe(0)
  })
})
