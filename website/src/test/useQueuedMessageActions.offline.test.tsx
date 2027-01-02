/**
 * In an embedded pane that is offline, the queued-message actions write
 * nothing: a cancel restores no draft and keeps the card, so the pane cannot
 * show as cancelled an entry the gateway still holds. Once the link is back the
 * same cancel goes through.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, act } from '@testing-library/react'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import chatReducer from '../store/chatSlice'
import dashboardReducer, { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
const apiMocks = vi.hoisted(() => ({
  cancelQueuedMessage: vi.fn().mockResolvedValue({}),
  editQueuedMessage: vi.fn().mockResolvedValue({}),
  holdQueuedMessageEdit: vi.fn().mockResolvedValue({}),
  interruptSlot: vi.fn().mockResolvedValue({}),
  reorderQueuedMessages: vi.fn().mockResolvedValue({}),
}))
vi.mock('../api/client', () => ({ api: apiMocks }))

import { useQueuedMessageActions, type QueuedMessageActions } from '../hooks/useQueuedMessageActions'

const queued = (queueId: string, content: string): ChatMessage =>
  ({ role: 'queued', content, cls: 'msg msg-queued', ts: '', meta: { queueId } }) as ChatMessage

describe('queued-message actions offline', () => {
  it('cancels nothing and restores no draft while the pane is offline', async () => {
    const rows = [queued('q1', 'run the tests'), queued('q2', 'then deploy')]
    const store = configureStore({
      reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
      preloadedState: { chat: { activeSlot: 'chat-1', messages: rows, slotMessages: {} } } as unknown as Partial<RootState>,
    })
    const restoreDraft = vi.fn()
    let actions!: QueuedMessageActions
    function Probe() {
      actions = useQueuedMessageActions({ slot: 'chat-1', allQueued: rows, visibleQueued: rows, restoreDraft })
      return null
    }
    render(<Provider store={store}><Probe /></Provider>)
    const queueIds = () => store.getState().chat.messages.map(m => m.meta?.queueId)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })

    act(() => { actions.onCancel('q1') })
    act(() => { actions.onInterrupt('q1') })
    act(() => { actions.onEdit('q1', 'changed') })
    act(() => { actions.onReorder('q1', 'later') })
    const failed = await actions.onCancelAll(['q1', 'q2'])
    expect(restoreDraft).not.toHaveBeenCalled()
    expect(queueIds()).toEqual(['q1', 'q2'])
    for (const fn of Object.values(apiMocks)) expect(fn).not.toHaveBeenCalled()
    expect(failed.map(f => f.queueId)).toEqual(['q1', 'q2'])

    act(() => { store.dispatch(sseConnected()) })
    act(() => { actions.onCancel('q1') })
    expect(restoreDraft).toHaveBeenCalledTimes(1)
    expect(apiMocks.cancelQueuedMessage).toHaveBeenCalledWith('chat-1', 'q1')
  })
})
