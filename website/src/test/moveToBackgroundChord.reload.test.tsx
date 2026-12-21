import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'

vi.mock('../api/client', async importOriginal => {
  const real = await importOriginal<typeof import('../api/client')>()
  return { ...real, api: { ...real.api, backgroundTasks: vi.fn(), backgroundTaskMove: vi.fn() } }
})

import { api } from '../api/client'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { BACKGROUND_TASKS_PREVIEW_KEY } from '../pages/chat/backgroundTasks/backgroundTasksData'
import { useMoveToBackgroundShortcut } from '../pages/chat/backgroundTasks/moveAllToBackground'
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import { moveToBackgroundAnswered } from '../lib/moveToBackgroundShortcut'
import { createTestStore, renderWithProviders } from './helpers'

/* After a reload mid-call the live tool log is empty, and the call's row is
   restored from the transcript. The page's real keydown handler, the chat's
   chord answer and the real tool row run together on one store: the call the
   row offers Move to background for is the call the chord moves. */

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const SLOT = 'A'
// A shell call's row as the server persists it, read back after a reload.
const restored: ChatMessage = { role: 'tool', content: 'Tool: Running: sleep 300', cls: '', ts: 1, meta: { tool_call_id: 'tc_sleep', kind: 'execute', input: 'sleep 300' } }
const list = { slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, tasks: [], wake_paused_until: null }

function Page({ message }: { message: ChatMessage }) {
  useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() })
  useMoveToBackgroundShortcut(SLOT)
  return <ToolCallLine message={message} />
}

function mount(messages: ChatMessage[], slotRunning: boolean) {
  const store = createTestStore({ chat: { ...createTestStore().getState().chat, activeSlot: SLOT, messages, toolLog: [], slotRunning } as RootState['chat'] })
  renderWithProviders(<Page message={messages[0]} />, { store })
  return store
}

const press = () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'B', code: 'KeyB', altKey: true, shiftKey: true, cancelable: true, bubbles: true }))
const flush = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve() })
// The chat answers the chord once its task list arrives, which React Query
// delivers on a timer: press only after the answer is registered.
const answered = () => waitFor(() => expect(moveToBackgroundAnswered()).toBe(true))

describe('move-to-background chord after a reload', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    localStorage.clear()
    localStorage.setItem(BACKGROUND_TASKS_PREVIEW_KEY, '1')
    vi.mocked(api.backgroundTasks).mockResolvedValue(list as never)
    vi.mocked(api.backgroundTaskMove).mockResolvedValue({ outcome: 'moved', task_id: 'j' })
  })
  afterEach(() => localStorage.clear())

  it('moves the restored call its row offers Move to background for', async () => {
    const store = mount([restored], true)
    expect(await screen.findByTestId('tool-move-bg-btn')).toBeTruthy()
    await answered()
    await act(async () => { press() })
    await flush()
    expect(vi.mocked(api.backgroundTaskMove).mock.calls).toEqual([[SLOT, 'tc_sleep']])
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: 'Running tasks moved to the background.' })
  })

  it('moves nothing once the turn has ended, where the row offers no move either', async () => {
    const store = mount([restored], false)
    await answered()
    expect(screen.queryByTestId('tool-move-bg-btn')).toBeNull()
    await act(async () => { press() })
    await flush()
    expect(api.backgroundTaskMove).not.toHaveBeenCalled()
    expect(store.getState().chat.agentSwitchNotice).toEqual({ message: 'No running task can move to the background.' })
  })
})
