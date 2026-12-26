/**
 * ChatEmbed holds its composer's draft as a kept draft for its slot, so an app
 * send with `hold_for_draft` waits while the person drafts in an embedded chat.
 * Only the slot key and the open/empty flag leave the tab.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, cleanup } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'
import { ALL_UNAVAILABLE } from '../api/sharedCrewUi'
import { applySharedCrewFrame, setSharedCrewSender, sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'

const mockGet = vi.fn()
const mockPost = vi.fn()
const host = { active: true }

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost }),
  useAppInfo: () => ({ name: 'test-app', version: '0', active: host.active, permissions: { api: ['/api/chat'], events: [] } }),
}))

const { mockSendTurn } = vi.hoisted(() => ({ mockSendTurn: vi.fn() }))
vi.mock('../chat-core/transport/sendTurn', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../chat-core/transport/sendTurn')>()
  return { ...actual, sendTurn: mockSendTurn }
})

vi.mock('../app-sdk/ChatMessageList', () => ({
  default: React.forwardRef(function MockList(_props: unknown, ref: React.Ref<unknown>) {
    React.useImperativeHandle(ref, () => ({ scrollToBottom: vi.fn() }), [])
    return <ol data-testid="rows" />
  }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'

let queryClient: QueryClient
let frames: Array<Record<string, unknown>>

const setPresence = (presence: 'available' | 'unavailable') =>
  queryClient.setQueryData(sharedCrewKeys.capabilities, { ...ALL_UNAVAILABLE, presence })

const tree = () => (
  <QueryClientProvider client={queryClient}>
    <ChatEmbed slotKey="slot-1" />
  </QueryClientProvider>
)

function renderEmbed(presence: 'available' | 'unavailable') {
  setPresence(presence)
  return render(tree())
}

const composer = () => screen.getByLabelText('Chat message') as HTMLTextAreaElement

async function type(text: string) {
  await act(async () => { fireEvent.change(composer(), { target: { value: text } }) })
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
}

const kept = (draft: 'open' | 'empty') => ({ type: 'shared_crew.kept_draft', session_key: 'slot-1', draft })
const keptFrames = () => frames.filter(f => f.type === 'shared_crew.kept_draft')

async function send() {
  await act(async () => { fireEvent.keyDown(composer(), { key: 'Enter' }) })
  await act(async () => { await vi.advanceTimersByTimeAsync(50) })
}

beforeEach(() => {
  vi.clearAllMocks()
  mockSendTurn.mockReset()
  mockSendTurn.mockResolvedValue({ status: 'dispatched', body: {} })
  resetEmbedRecoveryForTests()
  vi.useFakeTimers()
  vi.spyOn(console, 'warn').mockImplementation(() => {})
  vi.spyOn(console, 'error').mockImplementation(() => {})
  Element.prototype.scrollIntoView = vi.fn()
  mockGet.mockResolvedValue({ messages: [], running: false, title: '' })
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  host.active = true
  frames = []
  setSharedCrewSender(payload => frames.push(payload as Record<string, unknown>))
})

afterEach(() => {
  cleanup()
  setSharedCrewSender(null)
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('ChatEmbed draft presence', () => {
  it('holds a kept draft for its slot, releases it on send, and sends no text or activity', async () => {
    await act(async () => { renderEmbed('available') })
    await type('a secret reply')
    expect(keptFrames()).toEqual([kept('open')])

    await send()
    expect(mockSendTurn).toHaveBeenCalledTimes(1)
    expect(keptFrames()).toEqual([kept('open'), kept('empty')])
    expect(frames.filter(f => f.type === 'shared_crew.activity')).toEqual([])
    expect(JSON.stringify(frames)).not.toContain('secret')
  })

  it('releases an emptied draft', async () => {
    await act(async () => { renderEmbed('available') })
    await type('draft')
    await type('')
    expect(keptFrames()).toEqual([kept('open'), kept('empty')])
  })

  it('releases a draft 60 s after the last edit', async () => {
    await act(async () => { renderEmbed('available') })
    await type('draft')
    await act(async () => { await vi.advanceTimersByTimeAsync(50_000) })
    expect(keptFrames()).toEqual([kept('open')])
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(keptFrames()).toEqual([kept('open'), kept('empty')])
  })

  it('holds the draft again when a send that fails past the idle lapse gives it back', async () => {
    mockSendTurn.mockImplementation(() => new Promise((_, reject) => setTimeout(() => reject(new Error('down')), 90_000)))
    await act(async () => { renderEmbed('available') })
    await type('a reply')
    await send()
    await act(async () => { await vi.advanceTimersByTimeAsync(91_000) })
    expect(composer().value).toBe('a reply')
    expect(keptFrames()).toEqual([kept('open'), kept('empty'), kept('open')])
  })

  it('releases the draft when the host page is hidden and holds it again when shown', async () => {
    const view = await act(async () => renderEmbed('available'))
    await type('draft')
    host.active = false
    await act(async () => { view.rerender(tree()) })
    expect(keptFrames()).toEqual([kept('open'), kept('empty')])
    host.active = true
    await act(async () => { view.rerender(tree()) })
    expect(keptFrames()).toEqual([kept('open'), kept('empty'), kept('open')])
  })

  it('holds a draft that a large paste starts, with no key press', async () => {
    await act(async () => { renderEmbed('available') })
    const big = `${'x'.repeat(250)}\nsecond\nthird\nfourth`
    await act(async () => {
      fireEvent.paste(composer(), { clipboardData: { types: ['text/plain'], items: [], files: [], getData: () => big } })
    })
    expect(composer().value).toContain('Paste #1')
    expect(keptFrames()).toEqual([kept('open')])
  })

  it('holds a draft that a follow-up option starts', async () => {
    mockGet.mockResolvedValue({ messages: [{ role: 'assistant', content: 'Next? [OPTIONS: Run tests | Skip]', cls: '', ts: '2026-01-01T00:00:03Z' }], running: false, title: '' })
    await act(async () => { renderEmbed('available') })
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    await act(async () => { fireEvent.click(screen.getByText('Run tests')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    expect(composer().value).toContain('Run tests')
    expect(keptFrames()).toEqual([kept('open')])
  })

  it('holds the draft again when undo changes it after the idle lapse', async () => {
    await act(async () => { renderEmbed('available') })
    await type('first')
    await type('first second')
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(keptFrames()).toEqual([kept('open'), kept('empty')])
    await act(async () => { fireEvent.keyDown(composer(), { key: 'z', ctrlKey: true }) })
    expect(composer().value).toBe('first')
    expect(keptFrames()).toEqual([kept('open'), kept('empty'), kept('open')])
  })

  it('reports nothing while the host page is hidden', async () => {
    host.active = false
    await act(async () => { renderEmbed('available') })
    await type('typed while hidden')
    expect(frames).toEqual([])
  })

  it('holds a draft typed before presence turned usable once it does', async () => {
    await act(async () => { renderEmbed('unavailable') })
    await type('typed early')
    expect(frames).toEqual([])
    await act(async () => { setPresence('available'); await vi.advanceTimersByTimeAsync(0) })
    expect(keptFrames()).toEqual([kept('open')])
  })

  it('says so when the Gateway is full and does not hold the draft, until the draft is gone', async () => {
    await act(async () => { renderEmbed('available') })
    await type('draft')
    expect(screen.queryByTestId('chat-embed-draft-hold-refused')).toBeNull()
    await act(async () => {
      applySharedCrewFrame(queryClient, { type: 'shared_crew.kept_draft_refused', session_key: 'slot-1', reason: 'registry_full' })
    })
    const notice = screen.getByTestId('chat-embed-draft-hold-refused')
    expect(notice.textContent).toContain('Send or clear a draft in another chat')
    expect(notice.getAttribute('role')).toBe('status')
    await type('')
    expect(screen.queryByTestId('chat-embed-draft-hold-refused')).toBeNull()
  })
})
