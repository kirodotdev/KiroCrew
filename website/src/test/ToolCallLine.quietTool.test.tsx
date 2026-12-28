// Every running call's row counts its time, and says when it has shown nothing new for QUIET_TOOL_MS.
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { screen, act, cleanup } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { QUIET_TOOL_MS, isSilentCall } from '../pages/chat/QuietToolNotice'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { sseToolActivity, sseToolResult } from '../store/chatSlice'
import { useAppSelector, type RootState } from '../store'
import type { ChatMessage } from '../types'
const NOW_MS = 1_700_000_000_000
const wait_state = { wait_id: 'w', seconds: 600, deadline_ts: NOW_MS / 1000 + 600 }

beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(NOW_MS) })
afterEach(() => { browserLiveStore.__resetForTests(); vi.useRealTimers() })

function renderCall(tool: string, { startedAgoMs = 0, slot = {}, entry = {} }: { startedAgoMs?: number; slot?: object; entry?: object | null } = {}) {
  const message: ChatMessage = { role: 'tool', content: `Tool: ${tool}`, cls: '', ts: new Date(NOW_MS - startedAgoMs).toISOString(), meta: { tool_call_id: 'tc' } }
  const store = createTestStore({
    chat: {
      messages: [message], activeSlot: 'S', slotRunning: true,
      toolLog: entry ? [{ type: 'tool', text: tool, tool_call_id: 'tc', ts: NOW_MS - startedAgoMs, ...entry }] : [],
    } as unknown as RootState['chat'],
    dashboard: {
      slots: [{ key: 'S', messages: 1, running: true, ...slot }], unreadSlots: [], refreshTrigger: 0, connected: true,
    } as unknown as RootState['dashboard'],
  })
  renderWithProviders(<ToolCallLine message={message} />, { store })
  return store
}

const pass = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

describe('ToolCallLine: a running call that is not a shell command', () => {
  it('shows its elapsed time, then says it has gone quiet', () => {
    renderCall('@acme/never_returns')
    expect(screen.queryByText(/Running ·/)).toBeNull()
    pass(10_000)
    expect(screen.getByText(/Running · 10s/)).toBeTruthy()
    pass(QUIET_TOOL_MS - 11_000)
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
    pass(1_000)
    expect(screen.getByText(/Running · 2m/)).toBeTruthy()
    expect(screen.getByRole('status')).toHaveTextContent(/No new output for a while/)
  })

  it.each(['@acme/never_returns', '@other/ask_question', 'acme___wait'])('says so at once on a %s row opened after it went quiet', tool => {
    renderCall(tool, { startedAgoMs: 17 * 60_000 })
    expect(screen.getByText(/Running · 17m/)).toBeTruthy()
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
  })

  it('counts the quiet from the newest output', () => {
    const store = renderCall('Running: make', { startedAgoMs: QUIET_TOOL_MS, entry: { is_shell: true } })
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
    act(() => { store.dispatch(sseToolResult({ slot: 'S', tool_call_id: 'tc', output: 'step 1', final: false })) })
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
    pass(QUIET_TOOL_MS - 1_000)
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
    pass(1_000)
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
  })

  it.each(['needs_input', 'pending_approval'])('keeps the elapsed time but not the notice while the slot has %s', flag => {
    renderCall('@acme/never_returns', { startedAgoMs: QUIET_TOOL_MS * 2, slot: { [flag]: true } })
    expect(screen.getByText(/Running · 4m/)).toBeTruthy()
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
  })

  it('holds the notice while the person controls the browser, and shows it once they hand back', () => {
    const browser = (state: string) => act(() => browserLiveStore.applyEvent({ session_key: 'S', turn_id: 't1', state, url: 'https://example.com/', title: 'Example', browser: 'user_chrome', headless: false, steps: [] }))
    browser('in_control')
    renderCall('@acme/never_returns', { startedAgoMs: QUIET_TOOL_MS * 2 })
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
    browser('live')
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
  })

  it.each([['ask_question', 1], ['invoke_sub_agent', 1], ['@kirocrew-core/wait', 0], ['wait (mcp)', 0]])('never calls %s quiet (elapsed lines: %i; a wait has its own countdown)', (tool, times) => {
    renderCall(tool, { startedAgoMs: QUIET_TOOL_MS * 2, slot: { wait_state } })
    expect(screen.queryAllByText(/· 4m/)).toHaveLength(times)
    expect(screen.queryAllByTestId('wait-countdown')).toHaveLength(1 - times)
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
  })
})

describe('ToolCallLine: what the times are measured from', () => {
  const partial = (output: string, id = 'tc') => sseToolResult({ slot: 'S', tool_call_id: id, output, final: false })

  it('keeps the notice when the row mounts again after partial output went quiet', () => {
    const store = renderCall('Running: make', { entry: { is_shell: true } })
    act(() => { store.dispatch(partial('step 1')) })
    pass(QUIET_TOOL_MS)
    act(() => { store.dispatch(partial('step 1')) }) // a repeat is not new output
    cleanup()
    renderWithProviders(<ToolCallLine message={store.getState().chat.messages[0]} />, { store })
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
  })

  it.each([{ created_at: NOW_MS }, null])('keeps counting from the start when the call is refined (log entry: %o; null after a reload)', entry => {
    const store = renderCall('@acme/never_returns', { entry })
    pass(QUIET_TOOL_MS - 1_000)
    act(() => { store.dispatch(sseToolActivity({ slot: 'S', tool: '@acme/never_returns', kind: 'other', purpose: '', input_preview: '{}', tool_call_id: 'tc', is_update: true })) })
    cleanup(); renderWithProviders(<ToolCallLine message={store.getState().chat.messages[0]} />, { store }) // not the old line fading out
    pass(1_000)
    expect(screen.getByText(/Running · 2m/)).toBeTruthy()
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
  })

  const edit = (id: string, agoMs: number, done: boolean, output?: string): ChatMessage => ({ role: 'tool', content: 'Tool: fs_write', cls: '', ts: new Date(NOW_MS - agoMs).toISOString(), meta: { tool_call_id: id, done, output, kind: 'edit', input: '--- a.md\n+++ a.md\n@@ -1,2 +1,2 @@\n keep\n-x\n+y' } })
  it.each([['half', false], [undefined, true]])('counts a restored merged edit from the page read only when the unfinished edit had printed (%s)', (output, quiet) => {
    const messages = [edit('a', QUIET_TOOL_MS * 3, true, 'ok'), edit('b', QUIET_TOOL_MS * 2, false, output)]
    renderWithProviders(<ToolCallLine message={messages[0]} />, { store: createTestStore({ chat: { messages, activeSlot: 'S', slotRunning: true, toolLog: [] } as unknown as RootState['chat'] }) })
    expect(screen.getByText(/Running · 4m/)).toBeTruthy()
    expect(!!screen.queryByTestId('tool-quiet')).toBe(quiet)
    pass(QUIET_TOOL_MS)
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
  })

  it.each(['live', 'restored by a reload'])('times the unfinished edit of a merged row, not the finished one (%s)', how => {
    const log = (id: string, agoMs: number, over = {}) => ({ type: 'tool', text: 'fs_write', kind: 'edit', tool_call_id: id, ts: NOW_MS - agoMs, ...over })
    const messages = [edit('a', QUIET_TOOL_MS * 3, true), edit('b', 20_000, false)]
    const store = createTestStore({
      chat: { messages, activeSlot: 'S', slotRunning: true, toolLog: how === 'live' ? [log('a', QUIET_TOOL_MS * 3, { output: 'ok', execution_started_at: NOW_MS - QUIET_TOOL_MS * 2 }), log('b', 20_000)] : [] } as unknown as RootState['chat'],
    })
    renderWithProviders(<ToolCallLine message={messages[0]} />, { store })
    expect(screen.getByText(/Running · 20s/)).toBeTruthy()
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
    pass(QUIET_TOOL_MS - 20_000)
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
    act(() => { store.dispatch(partial('half', 'b')) })
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
  })

  const iso = new Date(NOW_MS - QUIET_TOOL_MS * 2).toISOString()
  it.each(['S', 'other'])('gives a call restored by a reload its live output and its result (open chat: %s)', activeSlot => {
    const restored: ChatMessage = { role: 'tool', content: 'Tool: Running: make', cls: '', ts: iso, meta: { tool_call_id: 'tc', kind: 'execute' } }
    const store = createTestStore({
      chat: { messages: activeSlot === 'S' ? [restored] : [], slotMessages: activeSlot === 'S' ? {} : { S: [restored] }, slotRun: { S: { state: 'streaming' } }, slotActivity: {}, activeSlot, slotRunning: true, toolLog: [] } as unknown as RootState['chat'],
    })
    const row = (s: RootState) => (activeSlot === 'S' ? s.chat.messages : s.chat.slotMessages.S)[0]
    const Row = () => <ToolCallLine message={useAppSelector(row)} slot="S" />
    renderWithProviders(<Row />, { store })
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
    act(() => { store.dispatch(partial('step 1')) })
    expect(screen.queryByTestId('tool-quiet')).toBeNull()
    expect(screen.getByText(/Running · 4m/)).toBeTruthy()
    pass(QUIET_TOOL_MS)
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
    act(() => { store.dispatch(sseToolResult({ slot: 'S', tool_call_id: 'tc', output: 'step 1, done', final: true })) })
    act(() => { store.dispatch(partial('late')) })
    act(() => { store.dispatch(sseToolResult({ slot: 'S', tool_call_id: 'tc', output: '', final: true })) }) // a return with no body
    expect(row(store.getState()).meta).toMatchObject({ done: true, output: 'step 1, done' })
  })

  it('times only the newest row of a reused call id', () => {
    const rows = ['old', 'new'].map((mid): ChatMessage => ({ role: 'tool', content: 'Tool: @acme/run', cls: '', meta: { tool_call_id: 'tc', mid } }))
    const store = createTestStore({
      chat: { messages: rows, activeSlot: 'S', slotRunning: true, toolLog: [{ type: 'tool', text: '@acme/run', tool_call_id: 'tc', ts: NOW_MS - QUIET_TOOL_MS }] } as unknown as RootState['chat'],
    })
    renderWithProviders(<ToolCallLine message={rows[0]} />, { store })
    expect(screen.queryByText(/Running ·/)).toBeNull()
    cleanup()
    renderWithProviders(<ToolCallLine message={rows[1]} />, { store })
    expect(screen.getByTestId('tool-quiet')).toBeTruthy()
  })
})

it('knows a call that is silent by design in each title shape, and no other tool', () => {
  for (const t of ['spawn_run', '@kirocrew-core/spawn_sub_agents', 'kirocrew-core___spawn_continue', 'use_subagent',
    'kirocrew-core: spawn_run', 'kirocrew-core: wait', 'mcp__kirocrew-core__spawn_run', 'kirocrew-core_spawn_run',
    'mcp__kirocrew_core__wait', 'mcp__kirocrew_core__spawn_run']) expect(isSilentCall(t, 'other')).toBe(true)
  expect(isSilentCall('Bisect the failure', 'think')).toBe(true)
  // A `think` kind does not outrank a name: another tool of that kind can hang too.
  expect(isSilentCall('@acme/reason', 'think')).toBe(false)
  expect(isSilentCall('Reason it out', 'think', 'acme', 'reason')).toBe(false)
  expect(isSilentCall('Reason it out', 'think', '', 'thinking')).toBe(false)
  expect(isSilentCall('Run the review', 'think', 'kirocrew-core', 'spawn_run')).toBe(true)
  for (const t of ['spawn_list', '@acme/run', 'Running: spawn_run', 'kirocrew-core: list_sessions', '@other/ask_question', 'acme___wait']) expect(isSilentCall(t, 'other')).toBe(false)
  expect(isSilentCall('wait', 'other', 'acme', 'wait')).toBe(false)
  expect(isSilentCall('wait', 'other', '', 'mcp__acme__wait')).toBe(false)
  expect(isSilentCall('wait', 'other', '', 'mcp__kirocrew-core__wait')).toBe(true)
  expect(isSilentCall('wait', 'other', '', 'mcp__kirocrew_core__wait')).toBe(true)
  expect(isSilentCall('Run the review', 'other', 'kirocrew-core', 'spawn_run')).toBe(true)
})
