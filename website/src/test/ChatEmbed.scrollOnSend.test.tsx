/**
 * #57225: a bottom-anchored ChatEmbed pins to its end on a send.
 *
 * `startAtBottom` follows the transcript until the reader scrolls up. A send
 * is explicit intent to be at the end, so it force-pins through the
 * transcript's own `scrollToBottom` (the jump-to-bottom button's call, no
 * behaviour argument), which re-arms the follow for the reply. Settings ->
 * Chat "Jump to the bottom when you send" turns it off, as in ChatPane.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'

const mockGet = vi.fn()
const mockPost = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

const { mockScrollToBottom } = vi.hoisted(() => ({ mockScrollToBottom: vi.fn() }))
vi.mock('../app-sdk/ChatMessageList', () => ({
  default: React.forwardRef(function MockList({ messages }: { messages: { role: string; content: string }[] }, ref: React.Ref<unknown>) {
    React.useImperativeHandle(ref, () => ({ scrollToBottom: mockScrollToBottom }), [])
    return <ol>{messages.map((m, i) => <li key={i}>{m.content}</li>)}</ol>
  }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'

let queryClient: QueryClient

async function mountAndSend(props: React.ComponentProps<typeof ChatEmbed>) {
  await act(async () => {
    render(React.createElement(QueryClientProvider, { client: queryClient }, <ChatEmbed {...props} />))
  })
  await act(async () => { await vi.advanceTimersByTimeAsync(50) })
  mockScrollToBottom.mockClear()
  await act(async () => {
    fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: 'hello' } })
  })
  await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
  await act(async () => { await vi.advanceTimersByTimeAsync(200) })
}

beforeEach(() => {
  vi.clearAllMocks()
  resetEmbedRecoveryForTests()
  localStorage.clear()
  vi.useFakeTimers()
  Element.prototype.scrollIntoView = vi.fn()
  mockGet.mockResolvedValue({ messages: [], running: false, title: '' })
  mockPost.mockReturnValue(new Promise(() => {}))
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('ChatEmbed startAtBottom send pin (#57225)', () => {
  it('a send force-pins the transcript to the bottom', async () => {
    await mountAndSend({ slotKey: 'slot-1', startAtBottom: true })
    expect(mockScrollToBottom).toHaveBeenCalledTimes(1)
    // No 'smooth': the explicit pin, the same call as the jump-to-bottom button.
    expect(mockScrollToBottom).toHaveBeenCalledWith()
  })

  it('a host onSend send pins too', async () => {
    await mountAndSend({ slotKey: 'slot-1', startAtBottom: true, onSend: () => new Promise(() => {}) })
    expect(mockScrollToBottom).toHaveBeenCalledWith()
  })

  it('Settings -> Chat "Jump to the bottom when you send" off leaves the view alone', async () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ scrollOnSend: false }))
    await mountAndSend({ slotKey: 'slot-1', startAtBottom: true })
    expect(mockScrollToBottom).not.toHaveBeenCalled()
  })
})
