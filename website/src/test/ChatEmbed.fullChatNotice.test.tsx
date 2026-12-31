/**
 * ChatEmbed's notice for a session that waits on something only the full chat
 * shows or answers: the read's `needs_full_chat`, or an MCP server's question
 * with no answer while the turn that asked it runs. Text only, never a control.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, within } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'
import { i18nT } from '../i18n/t'

const mockGet = vi.fn()
const mockPost = vi.fn()

vi.mock('../app-sdk/index', () => ({
  // The question-card poll is answered here so mockGet counts transcript reads only.
  useAppApi: () => ({ get: (p: string, ...a: unknown[]) => (p.endsWith('/question') ? Promise.resolve({ pending: [] }) : mockGet(p, ...a)), post: mockPost }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

vi.mock('../app-sdk/ChatMessageList', () => ({
  default: React.forwardRef(function MockList(_props: unknown, ref: React.Ref<unknown>) {
    React.useImperativeHandle(ref, () => ({ scrollToBottom: vi.fn() }), [])
    return <div data-testid="chat-message-list" />
  }),
}))

import ChatEmbed, { EMBED_STALL_MS } from '../app-sdk/ChatEmbed'

const NOTICE = 'chat-embed-full-chat-notice'
const USER_ROW = { role: 'user', content: 'hi', ts: 1 }
const question = (meta: Record<string, unknown> = {}) => ({ role: 'elicitation', content: 'Pick one', ts: 2, meta: { request_id: 'q1', ...meta } })

let queryClient: QueryClient

async function mount() {
  await act(async () => {
    render(
      <QueryClientProvider client={queryClient}>
        <ChatEmbed slotKey="slot-1" />
      </QueryClientProvider>,
    )
  })
  await act(async () => { await vi.advanceTimersByTimeAsync(100) })
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

beforeEach(() => {
  vi.clearAllMocks()
  resetEmbedRecoveryForTests()
  mockPost.mockResolvedValue({})
  Element.prototype.scrollIntoView = vi.fn()
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-11-28T12:00:00Z'))
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(() => {
  queryClient.clear()
  vi.useRealTimers()
})

describe('ChatEmbed full-chat notice', () => {
  it('says the session waits on Sessions when the read carries needs_full_chat', async () => {
    mockGet.mockResolvedValue({ messages: [USER_ROW], running: false, title: 'Demo', needs_full_chat: true })
    await mount()
    const notice = screen.getByTestId(NOTICE)
    expect(notice).toHaveAttribute('role', 'status')
    expect(notice).toHaveTextContent(i18nT('appSdk.chatEmbed.waits_on_full_chat', { page: i18nT('nav.sessions') }))
    expect(notice).toHaveTextContent(i18nT('nav.sessions'))
    // Text only: nothing in it navigates or acts.
    expect(within(notice).queryByRole('button')).toBeNull()
    expect(within(notice).queryByRole('link')).toBeNull()
    expect(screen.queryByRole('button', { name: /apply|accept|answer|submit/i })).toBeNull()
  })

  it.each([
    ['false', { needs_full_chat: false }],
    ['absent', {}],
  ])('shows nothing when needs_full_chat is %s', async (_label, extra) => {
    mockGet.mockResolvedValue({ messages: [USER_ROW], running: false, title: 'Demo', ...extra })
    await mount()
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('shows it for an unanswered MCP question while the turn runs', async () => {
    mockGet.mockResolvedValue({ messages: [USER_ROW, question()], running: true, title: 'Demo' })
    await mount()
    const notice = screen.getByTestId(NOTICE)
    expect(notice).toBeInTheDocument()
    // The question is drawn, so the copy must not claim this view can't show it.
    expect(notice.textContent).toBe(i18nT('appSdk.chatEmbed.question_waits_on_full_chat', { page: i18nT('nav.sessions') }))
    expect(notice).not.toHaveTextContent(i18nT('appSdk.chatEmbed.waits_on_full_chat', { page: i18nT('nav.sessions') }))
    expect(screen.queryByRole('button', { name: /accept|answer|submit/i })).toBeNull()
  })

  it('keeps the general copy when needs_full_chat and an unanswered question both hold', async () => {
    mockGet.mockResolvedValue({ messages: [USER_ROW, question()], running: true, title: 'Demo', needs_full_chat: true })
    await mount()
    const notice = screen.getByTestId(NOTICE)
    expect(notice.textContent).toBe(i18nT('appSdk.chatEmbed.waits_on_full_chat', { page: i18nT('nav.sessions') }))
  })

  it('keeps the question copy when the read says that question is the only wait', async () => {
    mockGet.mockResolvedValue({
      messages: [USER_ROW, question()], running: true, title: 'Demo', needs_full_chat: true, full_chat_question_only: true,
    })
    await mount()
    const notice = screen.getByTestId(NOTICE)
    expect(notice.textContent).toBe(i18nT('appSdk.chatEmbed.question_waits_on_full_chat', { page: i18nT('nav.sessions') }))
  })

  it('keeps the general copy for a question-only wait whose question is not on the page', async () => {
    mockGet.mockResolvedValue({
      messages: [USER_ROW], running: true, title: 'Demo', needs_full_chat: true, full_chat_question_only: true,
    })
    await mount()
    expect(screen.getByTestId(NOTICE).textContent).toBe(i18nT('appSdk.chatEmbed.waits_on_full_chat', { page: i18nT('nav.sessions') }))
  })

  it('shows nothing for an answered question', async () => {
    mockGet.mockResolvedValue({ messages: [USER_ROW, question({ resolved: 'accept' })], running: true, title: 'Demo' })
    await mount()
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('shows nothing for an unanswered question once the turn is over', async () => {
    mockGet.mockResolvedValue({ messages: [USER_ROW, question()], running: false, title: 'Demo' })
    await mount()
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('clears when the next read stops saying needs_full_chat', async () => {
    mockGet
      .mockResolvedValueOnce({ messages: [USER_ROW], running: false, title: 'Demo', needs_full_chat: true })
      .mockResolvedValue({ messages: [USER_ROW], running: false, title: 'Demo', needs_full_chat: false })
    await mount()
    expect(screen.getByTestId(NOTICE)).toBeInTheDocument()
    await advance(6000)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('does not show it on a stalled read', async () => {
    mockGet
      .mockResolvedValueOnce({ messages: [USER_ROW, question()], running: true, title: 'Demo', needs_full_chat: true })
      .mockRejectedValue(new Error('gateway down'))
    await mount()
    expect(screen.getByTestId(NOTICE)).toBeInTheDocument()
    await advance(EMBED_STALL_MS + 2000)
    expect(screen.getByTestId('chat-embed-stalled')).toBeInTheDocument()
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })
})
