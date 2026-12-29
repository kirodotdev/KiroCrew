import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders } from './helpers'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import { api } from '../api/client'
import type { Notification } from '../types'

vi.mock('../api/client', () => ({
  api: { resumeChatSlot: vi.fn(), ackNotification: vi.fn().mockResolvedValue({}) },
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => null }))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const note = (history_key?: string): Notification => ({
  kind: 'agent',
  ts: '2026-10-22T00:00:00Z',
  title: 'Review ready',
  body: 'Open the publishing chat',
  slot: 'chat-2-200',
  history_key,
  acked: true,
})

beforeEach(() => {
  vi.mocked(api.resumeChatSlot).mockReset().mockResolvedValue({
    ok: true, key: 'chat-2-200', mode: '', messages: [],
  })
})

describe('NotificationDetailPanel Resume chat', () => {
  // The note's title ("Review ready") is never sent: it is not the chat's.
  it.each([
    ["the note's transcript", 'chat-2-200', 'dashboard:chat-2-200', 'dashboard:chat-2-200'],
    ['a Task Runner review tab under its own name', 'task-review-ab', 'taskrunner:t1:chat:ab', 'taskrunner:t1:chat:ab'],
    ["the tab's own transcript for an older note that names none", 'chat-2-200', undefined, 'dashboard:chat-2-200'],
    ["a channel tab's transcript for an older note that names none", 'slack_1700000000.123456', undefined, 'slack_1700000000.123456'],
    ["a job's transcript for an older note that names none", 'cron-0a1b2c3d', undefined, 'cron:0a1b2c3d'],
  ])('reopens %s', async (_name, slot, history_key, transcript) => {
    renderWithProviders(<NotificationDetailPanel n={{ ...note(history_key), slot }} onClose={() => {}} />)

    await userEvent.click(screen.getByRole('button', { name: /Resume chat/i }))

    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledExactlyOnceWith(transcript, '', slot))
  })

  it("opens the transcript an app's note names under its own name, never as the tab the note names", async () => {
    renderWithProviders(<NotificationDetailPanel n={{ ...note('dashboard:chat-9-9'), source: 'app:notes' }} onClose={() => {}} />)

    await userEvent.click(screen.getByRole('button', { name: /Resume chat/i }))

    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledExactlyOnceWith('dashboard:chat-9-9', '', 'dashboard:chat-9-9'))
  })

  it("sends the tab name, the transcript key and no title apart", async () => {
    const { api: wire } = await vi.importActual<typeof import('../api/client')>('../api/client')
    const fetched = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{"ok":true}', { status: 200 }))
    onTestFinished(() => { fetched.mockRestore() })

    await wire.resumeChatSlot('taskrunner:t1:chat:ab', '', 'task-review-ab')
    // Every other caller names no tab, and its empty title still falls back to the key.
    await wire.resumeChatSlot('dashboard_chat-1', '')

    const sent = fetched.mock.calls.map(([url, init]) => [url, JSON.parse(String(init?.body))])
    expect(sent).toEqual([
      ['/api/chat/slots/task-review-ab/resume', { name: 'task-review-ab', key: 'taskrunner:t1:chat:ab', title: '' }],
      ['/api/chat/slots/dashboard_chat-1/resume', { name: 'dashboard_chat-1', key: 'dashboard_chat-1', title: 'dashboard_chat-1' }],
    ])
  })
})
