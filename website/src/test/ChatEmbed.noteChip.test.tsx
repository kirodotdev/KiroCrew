/**
 * ChatEmbed's note chip: a reply's `<!-- option-action:note=… -->` offer shows the same
 * "Add to chat as a note" chip the dashboard chats show, and a pick writes the note
 * through the app's scoped client. It never reaches the host `onSend`, so it starts no
 * send and leaves no send proof waiting on a user row.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockGet = vi.fn()
const mockPost = vi.fn()
const mockRaw = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: mockGet, post: mockPost, raw: mockRaw }),
  useAppInfo: () => ({ name: 'host', version: '0', permissions: { api: [], events: [] } }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'
import { AppSdkContext, type AppSdkContextValue } from '../app-sdk/scopedApi'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'
import type { ChatEmbedHideKey } from '../app-sdk/chatEmbedHide'

const NOTE_PATH = '/api/chat/slots/s1/note'
const CHIP = 'Add to chat as a note: Wait for CI'

let queryClient: QueryClient

function tree(props: { hide?: readonly ChatEmbedHideKey[]; onSend?: (m: string) => Promise<unknown> } = {}) {
  const ctx = {
    api: { get: mockGet, post: mockPost, raw: mockRaw },
    info: { name: 'host', version: '0', permissions: { api: ['/api/chat'], events: [] } },
    subscribe: () => () => {},
    navigate: () => {},
    notify: () => {},
  } as unknown as AppSdkContextValue
  return (
    <QueryClientProvider client={queryClient}>
      <AppSdkContext.Provider value={ctx}>
        <ChatEmbed slotKey="s1" {...props} />
      </AppSdkContext.Provider>
    </QueryClientProvider>
  )
}

async function mount(props?: Parameters<typeof tree>[0]) {
  await act(async () => { render(tree(props)) })
  await act(async () => { vi.advanceTimersByTime(100) })
}

const slot = (running: boolean, reply: string) => ({
  running,
  title: 'Embed',
  messages: [
    { role: 'user', content: 'go', cls: '', ts: '2026-01-01T00:00:01Z' },
    { role: 'assistant', content: reply, cls: '', ts: '2026-01-01T00:00:02Z' },
  ],
  queue: [],
})
const NOTE_ONLY = 'Waiting on CI.\n<!-- option-action:note=Wait for CI -->'
const WITH_OPTIONS = 'Waiting on CI.\n[OPTIONS: Show the log]\n<!-- option-action:note=Wait for CI -->'

const notePosts = () => mockPost.mock.calls.filter(([path]) => path === NOTE_PATH)
const chip = () => screen.queryByRole('button', { name: CHIP })

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  resetEmbedRecoveryForTests()
  Element.prototype.scrollIntoView = vi.fn()
  mockPost.mockResolvedValue({ ok: true, appended: true, visibleDeferred: false })
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ChatEmbed note chip', () => {
  it.each([['a notes-only reply', NOTE_ONLY], ['a reply with options', WITH_OPTIONS]])('shows the note chip for %s', async (_name, reply) => {
    mockGet.mockResolvedValue(slot(false, reply))
    await mount()
    expect(chip()).not.toBeNull()
  })

  it('posts the pick as a note through the scoped client and never calls the host onSend', async () => {
    mockGet.mockResolvedValue(slot(false, WITH_OPTIONS))
    const onSend = vi.fn().mockResolvedValue(undefined)
    await mount({ onSend })
    await act(async () => { fireEvent.click(chip()!) })
    expect(notePosts()).toEqual([[NOTE_PATH, { content: 'Wait for CI', source: 'follow-up chip', optionAction: 'note' }]])
    expect(mockPost.mock.calls.filter(([path]) => path !== NOTE_PATH)).toEqual([])
    expect(onSend).not.toHaveBeenCalled()
    // The pick spent the whole offer, its content chips too.
    expect(chip()).toBeNull()
    expect(screen.queryByText('Show the log')).toBeNull()
  })

  it('keeps the offer and shows the failure notice when the route refuses the note', async () => {
    mockGet.mockResolvedValue(slot(false, NOTE_ONLY))
    mockPost.mockRejectedValue(Object.assign(new Error('stale'), { status: 409 }))
    await mount()
    await act(async () => { fireEvent.click(chip()!) })
    expect(notePosts()).toHaveLength(1)
    expect(screen.getByText('The note was not saved. Try again.')).toBeInTheDocument()
    expect(chip()).not.toBeNull()
  })

  it('shows no note chip while a turn runs', async () => {
    mockGet.mockResolvedValue(slot(true, NOTE_ONLY))
    await mount()
    expect(chip()).toBeNull()
  })

  it('hides the note chip with the followUps hide key', async () => {
    mockGet.mockResolvedValue(slot(false, NOTE_ONLY))
    await mount({ hide: ['followUps'] })
    expect(chip()).toBeNull()
  })
})
