import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import chatReducer, { replaceMessages, setActiveSlot, setAgentSwitchNotice } from '../../../store/chatSlice'
import dashboardReducer from '../../../store/dashboardSlice'
import notificationsReducer from '../../../store/notificationsSlice'

vi.mock('../../../api/client', () => ({
  api: {
    backgroundTasks: vi.fn(),
    backgroundTaskMove: vi.fn(),
  },
}))

import { api } from '../../../api/client'
import type { BackgroundTask } from '../../../api/client/backgroundTasks'
import type { ChatMessage, ToolActivity } from '../../../types'
import { moveToBackgroundAnswered, requestMoveToBackground } from '../../../lib/moveToBackgroundShortcut'
import { restoredShellCallIds, runningShellCallIds, useMoveToBackgroundShortcut } from './moveAllToBackground'
import { selectToolRowIndex } from '../toolRowIndex'

const SLOT = 'chat-1'

const shell = (id: string, over: Partial<ToolActivity> = {}): ToolActivity => ({ type: 'tool', text: 'Running: sleep', ts: 1, tool_call_id: id, is_shell: true, ...over })
// A permission card for *id*: open until it is resolved, as the server writes it.
const perm = (id: string, resolved?: string): ChatMessage => ({ role: 'permission', content: 'Allow sleep?', cls: '', meta: { tool_call_id: id, ...(resolved ? { resolved } : {}) } })
const task = (toolCallId: string): BackgroundTask => ({
  id: 'j-' + toolCallId, slot: SLOT, backend: 'kas', kind: 'shell', description: '', status: 'running', stop_reason: null,
  started_at: null, ended_at: null, duration_ms: null, exit_code: null, tool_call_id: toolCallId, can_cancel: true, can_read_output: true, updated_at: '',
})

// A mock answer set by one test never reaches the next, in either describe.
beforeEach(() => { vi.resetAllMocks() })

describe('runningShellCallIds', () => {
  it('lists each running shell call once, and none that returned, ended, waits or already moved', () => {
    const log: ToolActivity[] = [
      shell('a'),
      shell('a', { output: 'partial', output_partial: true }),
      shell('b', { output: 'done' }),
      shell('c', { turn_ended: true }),
      shell('d', { rejected: true }),
      shell('e', { approval_id: 'ap-1' }),
      shell('f'),
      { type: 'tool', text: 'Read file', ts: 1, tool_call_id: 'g' },
      shell('h', { is_shell: undefined, kind: 'execute' }),
    ]
    expect(runningShellCallIds(log, [task('f')])).toEqual(['a', 'h'])
  })

  it('leaves out a call whose approval card is still open, as the tool row does', () => {
    // A KAS call's approval lives in its permission message, so its tool-log entry has no approval_id.
    expect(runningShellCallIds([shell('a'), shell('b')], [], new Set(['a']))).toEqual(['b'])
  })
})

// A Tool: row restored from the transcript, as the server persists it.
const row = (id: string, meta: Record<string, unknown> = {}): ChatMessage => ({ role: 'tool', content: 'Tool: Running: sleep', cls: '', meta: { tool_call_id: id, kind: 'execute', ...meta } })

describe('restoredShellCallIds', () => {
  it('lists the running shell calls only the transcript knows, and none that returned, ended, were refused, moved or are not shell', () => {
    const msgs: ChatMessage[] = [
      row('old'),
      { role: 'assistant', content: 'next step', cls: '' },
      row('a'),
      row('done', { done: true }),
      row('read', { kind: 'read' }),
      row('logged'),
      row('denied'),
      { role: 'tool', content: 'Refused: Running: sleep', cls: '', meta: { tool_call_id: 'denied' } },
      row('rejected'),
      perm('rejected', 'rejected'),
      row('moved'),
      row('waits'),
      perm('waits'),
    ]
    const index = selectToolRowIndex(msgs, [shell('logged')])
    expect(restoredShellCallIds(index, [task('moved')], true, index.pendingPermIds)).toEqual(['a'])
    expect(restoredShellCallIds(index, [task('moved')], true)).toEqual(['a', 'waits'])
    // An idle chat runs nothing, whatever its last rows say.
    expect(restoredShellCallIds(index, [], false)).toEqual([])
  })
})

function Probe({ slot }: { slot: string | null }) {
  useMoveToBackgroundShortcut(slot)
  return null
}

function mount(toolLog: ToolActivity[], slot: string | null = SLOT, otherLog: ToolActivity[] = [], messages: ChatMessage[] = [], otherMessages: ChatMessage[] = [], slotRunning = false) {
  const base = chatReducer(undefined, setActiveSlot(SLOT))
  const chat = { ...base, toolLog, messages, slotRunning, slotMessages: { ...base.slotMessages, 'chat-other': otherMessages }, slotActivity: { ...base.slotActivity, 'chat-other': { ...(base.slotActivity?.['chat-other'] ?? {}), toolLog: otherLog } } } as typeof base
  const store = configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer }, preloadedState: { chat } })
  const view = render(
    <QueryClientProvider client={new QueryClient()}>
      <Provider store={store}><Probe slot={slot} /></Provider>
    </QueryClientProvider>,
  )
  return { store, view }
}

const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })
const list = (move: boolean) => ({ slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move, output: true }, tasks: [], wake_paused_until: null })

describe('useMoveToBackgroundShortcut', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    localStorage.clear()
  })
  afterEach(() => {
    vi.useRealTimers()
    localStorage.clear()
  })

  it('does not answer for an engine that cannot move a call', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(false))
    mount([shell('a')])
    await flush()
    expect(moveToBackgroundAnswered()).toBe(false)
  })

  it('moves every running shell call of the chat and says so; a held key moves nothing more', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'moved', task_id: 'j' })
    const { store, view } = mount([shell('a'), shell('b')])
    await flush()
    expect(moveToBackgroundAnswered()).toBe(true)
    requestMoveToBackground(false)
    await flush()
    expect(vi.mocked(api.backgroundTaskMove).mock.calls).toEqual([[SLOT, 'a'], [SLOT, 'b']])
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: 'Running tasks moved to the background.' })
    requestMoveToBackground(true)
    await flush()
    expect(api.backgroundTaskMove).toHaveBeenCalledTimes(2)
    view.unmount()
    expect(moveToBackgroundAnswered()).toBe(false)
  })

  it('says so when one call moved and another failed', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove)
      .mockResolvedValueOnce({ outcome: 'moved', task_id: 'j' })
      .mockResolvedValueOnce({ outcome: 'move_failed' })
    const { store } = mount([shell('a'), shell('b')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    // A failure is an error notice (with the agent hand-off), even beside a move.
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: "1 of 2 running tasks moved to the background. The rest couldn't be moved.", error: true })
  })

  it('tells a call the engine would not move as a failure, and one that ended first as nothing', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove)
      .mockResolvedValueOnce({ outcome: 'moved', task_id: 'j' })
      .mockResolvedValueOnce({ outcome: 'not_movable' })
      .mockResolvedValueOnce({ outcome: 'ended' })
    const { store } = mount([shell('a'), shell('b'), shell('c')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: "1 of 2 running tasks moved to the background. The rest couldn't be moved.", error: true })
  })

  it('moves the calls of the slot it answers for, a split pane that is not the active slot included', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue({ ...list(true), slot: 'chat-other' })
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'moved', task_id: 'j' })
    mount([shell('mine')], 'chat-other', [shell('theirs')])
    await flush()
    expect(moveToBackgroundAnswered()).toBe(true)
    requestMoveToBackground(false)
    await flush()
    expect(vi.mocked(api.backgroundTaskMove).mock.calls).toEqual([['chat-other', 'theirs']])
  })

  it('leaves a notice published while the moves ran (a closed chat\'s Undo) in place', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    let settle: (v: unknown) => void = () => {}
    vi.mocked(api.backgroundTaskMove).mockReturnValue(new Promise(r => { settle = r }) as never)
    const { store } = mount([shell('a')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    const undo = { message: 'Chat closed.' }
    act(() => { store.dispatch(setAgentSwitchNotice(undo)) })
    settle({ outcome: 'move_failed' })
    await flush()
    expect(store.getState().chat.agentSwitchNotice).toEqual(undo)
  })

  it('still tells a failed move when the notice shown at the press was cleared meanwhile', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    let settle: (v: unknown) => void = () => {}
    vi.mocked(api.backgroundTaskMove).mockReturnValue(new Promise(r => { settle = r }) as never)
    const { store } = mount([shell('a')])
    await flush()
    act(() => { store.dispatch(setAgentSwitchNotice({ message: 'Agent switched.' })) })
    requestMoveToBackground(false)
    await flush()
    // The shown notice expires (its timer) before the move answers.
    act(() => { store.dispatch(setAgentSwitchNotice(null)) })
    settle({ outcome: 'move_failed' })
    await flush()
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: "Couldn't move the running tasks to the background.", error: true })
  })

  it('leaves a closed chat\'s Undo on the banner, whatever the move found', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'move_failed' })
    const undo = { message: 'Chat closed.', undoClose: { key: 'chat-old' } as never }
    const empty = mount([])
    await flush()
    act(() => { empty.store.dispatch(setAgentSwitchNotice(undo)) })
    requestMoveToBackground(false)
    await flush()
    expect(empty.store.getState().chat.agentSwitchNotice).toEqual(undo)
    empty.view.unmount()
    const busy = mount([shell('a')])
    await flush()
    act(() => { busy.store.dispatch(setAgentSwitchNotice(undo)) })
    requestMoveToBackground(false)
    await flush()
    expect(api.backgroundTaskMove).toHaveBeenCalledTimes(1)
    expect(busy.store.getState().chat.agentSwitchNotice).toEqual(undo)
  })

  it('says when nothing can move, and when a move failed', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    const { store, view } = mount([])
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(api.backgroundTaskMove).not.toHaveBeenCalled()
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: 'No running task can move to the background.' })
    view.unmount()
    vi.mocked(api.backgroundTaskMove).mockRejectedValue(new Error('HTTP 502'))
    const second = mount([shell('a')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(second.store.getState().chat.agentSwitchNotice).toEqual({ message: "Couldn't move the running tasks to the background.", error: true })
  })

  it('skips a call whose approval card is open and moves the rest, the other chat\'s cards included', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'moved', task_id: 'j' })
    const { store, view } = mount([shell('a'), shell('b'), shell('c')], SLOT, [], [perm('a'), perm('c', 'allow_once')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(vi.mocked(api.backgroundTaskMove).mock.calls).toEqual([[SLOT, 'b'], [SLOT, 'c']])
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: 'Running tasks moved to the background. 1 task is still waiting for your approval in the chat.' })
    view.unmount()
    vi.mocked(api.backgroundTaskMove).mockClear()
    vi.mocked(api.backgroundTasks).mockResolvedValue({ ...list(true), slot: 'chat-other' })
    mount([], 'chat-other', [shell('x'), shell('y')], [], [perm('x')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(vi.mocked(api.backgroundTaskMove).mock.calls).toEqual([['chat-other', 'y']])
  })

  it('keeps the waiting line in a failure notice, and drops it once the card is answered', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'move_failed' })
    const first = mount([shell('a'), shell('b')], SLOT, [], [perm('a')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(first.store.getState().chat.agentSwitchNotice).toEqual({ message: "Couldn't move the running tasks to the background. 1 task is still waiting for your approval in the chat.", error: true })
    first.view.unmount()
    // The card is answered while the move runs: the notice no longer names it.
    let answer!: (v: { outcome: string }) => void
    vi.mocked(api.backgroundTaskMove).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const second = mount([shell('a'), shell('b')], SLOT, [], [perm('a')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    act(() => { second.store.dispatch(replaceMessages([perm('a', 'allow_once')])) })
    await act(async () => { answer({ outcome: 'move_failed' }); await vi.advanceTimersByTimeAsync(0) })
    expect(second.store.getState().chat.agentSwitchNotice).toEqual({ message: "Couldn't move the running tasks to the background.", error: true })
  })

  it('names a sent call whose approval card arrived before the engine refused to move it', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    let answer!: (v: { outcome: string }) => void
    vi.mocked(api.backgroundTaskMove).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const { store } = mount([shell('a')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    act(() => { store.dispatch(replaceMessages([perm('a')])) })
    await act(async () => { answer({ outcome: 'not_movable' }); await vi.advanceTimersByTimeAsync(0) })
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: "Couldn't move the running tasks to the background. 1 task is still waiting for your approval in the chat.", error: true })
  })

  it('leads a partial move with its count, the calls left for their cards included', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove)
      .mockResolvedValueOnce({ outcome: 'moved', task_id: 'j' })
      .mockResolvedValueOnce({ outcome: 'move_failed' })
    const { store } = mount([shell('a'), shell('b'), shell('c'), shell('d')], SLOT, [], [perm('c'), perm('d')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: '1 of 4 running tasks moved to the background. 2 tasks are still waiting for your approval in the chat.', error: true })
  })

  it('keeps a call left for its card in the total once the person approved it meanwhile', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    let answer!: (v: { outcome: string }) => void
    vi.mocked(api.backgroundTaskMove)
      .mockResolvedValueOnce({ outcome: 'moved', task_id: 'j' })
      .mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const { store } = mount([shell('a'), shell('b'), shell('c')], SLOT, [], [perm('c')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    act(() => { store.dispatch(replaceMessages([])) })
    await act(async () => { answer({ outcome: 'move_failed' }); await vi.advanceTimersByTimeAsync(0) })
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: "1 of 3 running tasks moved to the background. The rest couldn't be moved.", error: true })
  })

  it('moves a call restored by a reload, which the live tool log has no entry for', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'moved', task_id: 'j' })
    const { store } = mount([shell('live')], SLOT, [], [row('restored'), row('live')], [], true)
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(vi.mocked(api.backgroundTaskMove).mock.calls).toEqual([[SLOT, 'live'], [SLOT, 'restored']])
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: 'Running tasks moved to the background.' })
  })

  it('says a restored call waits for approval when its card is open', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    const { store } = mount([], SLOT, [], [row('a'), perm('a')], [], true)
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(api.backgroundTaskMove).not.toHaveBeenCalled()
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: "A task that waits for your approval can't move to the background yet." })
  })

  it('names a restored call left out for its open card beside the ones it moved', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'moved', task_id: 'j' })
    const { store } = mount([shell('live')], SLOT, [], [row('waits'), perm('waits'), row('live')], [], true)
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(vi.mocked(api.backgroundTaskMove).mock.calls).toEqual([[SLOT, 'live']])
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: 'Running tasks moved to the background. 1 task is still waiting for your approval in the chat.' })
  })

  it('says a call waits for approval, not that nothing runs, when every running call does', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(list(true))
    const { store } = mount([shell('a')], SLOT, [], [perm('a')])
    await flush()
    requestMoveToBackground(false)
    await flush()
    expect(api.backgroundTaskMove).not.toHaveBeenCalled()
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: "A task that waits for your approval can't move to the background yet." })
  })
})
