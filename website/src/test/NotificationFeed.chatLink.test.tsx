import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { act, screen, fireEvent } from '@testing-library/react'
import { useLocation } from 'react-router-dom'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import * as chatActions from '../store/chatSlice'
import { api, ApiError } from '../api/client'
import type { RootState } from '../store'
import type { Notification } from '../types'
import '../i18n/all'

vi.mock('../api/client', async importOriginal => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
    chatSlotDetail: vi.fn(() => Promise.resolve({ key: 'chat-2-1785000000', messages: [] })),
    sessionMeta: vi.fn(() => Promise.resolve(null)),
    resumeChatSlot: vi.fn().mockResolvedValue({ ok: false }),
  },
}))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

// ChatPage reads `?sid=` only while it mounts, so a note's chat link clicked
// from an open chat must select the session, not just change the address.
describe('NotificationFeed: a note link to another chat', () => {
  // A reset keeps each `vi.fn(impl)` default and drops a one-shot answer a test left queued.
  beforeEach(() => {
    vi.mocked(api.chatSlotDetail).mockReset()
    vi.mocked(api.sessionMeta).mockReset()
  })
  afterEach(() => { vi.restoreAllMocks() })

  it.each(['panel', 'mac'] as const)('selects the chat it names from an open chat (%s)', async (variant) => {
    const switchSlot = vi.spyOn(chatActions, 'switchSlot')
    const note: Notification = {
      kind: 'system', ts: '1', title: 'A chat stopped', body: 'It stopped.', acked: false,
      actions: [{ id: 'open', label: 'Open chat', url: '/chat?sid=chat-2-1785000000' }],
    }
    const base = createTestStore().getState()
    const store = createTestStore({
      notifications: { items: [note] } as RootState['notifications'],
      dashboard: { ...base.dashboard, slotsLoaded: true, slots: [{ key: 'chat-1-1785000000', title: 'one' }, { key: 'chat-2-1785000000', title: 'two' }] as never },
      chat: { ...base.chat, activeSlot: 'chat-1-1785000000' },
    })
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant={variant} />, { store, route: '/chat?sid=chat-1-1785000000' })
    const leaveSplitSeq = store.getState().chat.leaveSplitSeq ?? 0
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open chat' })) })
    expect(switchSlot).toHaveBeenCalledWith(expect.objectContaining({ key: 'chat-2-1785000000', leaveSplit: true }))
    // Split View gives way, so the chat the note names is the one on screen.
    expect(store.getState().chat.leaveSplitSeq).toBe(leaveSplitSeq + 1)
  })

  // The link is navigated to as written, so ChatPage reads its whole query.
  function Address() {
    const { pathname, search } = useLocation()
    return <output data-testid="address">{pathname + search}</output>
  }
  const openLink = async (url: string) => {
    const note: Notification = {
      kind: 'system', ts: '1', title: 'Look', body: 'Here.', acked: false,
      actions: [{ id: 'open', label: 'Open it', url }],
    }
    const base = createTestStore().getState()
    const store = createTestStore({
      notifications: { items: [note] } as RootState['notifications'],
      dashboard: { ...base.dashboard, slotsLoaded: true, slots: [{ key: 'chat-1-1785000000', title: 'one' }, { key: 'chat-2-1785000000', title: 'two' }] as never },
      chat: { ...base.chat, activeSlot: 'chat-1-1785000000' },
    })
    renderWithProviders(<><NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" /><Address /></>, { store, route: '/notifications' })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open it' })) })
    return screen.getByTestId('address').textContent
  }

  it('keeps a session link\'s prefill on the address it opens', async () => {
    const switchSlot = vi.spyOn(chatActions, 'switchSlot')
    expect(await openLink('/chat?sid=chat-2-1785000000&prefill=hi')).toBe('/chat?sid=chat-2-1785000000&prefill=hi')
    expect(switchSlot).toHaveBeenCalledWith(expect.objectContaining({ key: 'chat-2-1785000000' }))
  })

  // A stopped chat's note outlives the chat: closed since, it is resumed, not called deleted.
  it('resumes a chat closed since the note was posted, rather than calling it deleted', async () => {
    vi.mocked(api.chatSlotDetail).mockRejectedValueOnce(new ApiError(404, 'not found'))
    vi.mocked(api.sessionMeta).mockResolvedValueOnce({ key: 'chat-9-1785000000', title: 'Old run' } as never)
    const resumeFromHistory = vi.spyOn(chatActions, 'resumeFromHistory')
    const note: Notification = {
      kind: 'system', ts: '1', title: 'A chat stopped', body: 'It stopped.', acked: false,
      actions: [{ id: 'open', label: 'Open chat', url: '/chat?sid=chat-9-1785000000' }],
    }
    const base = createTestStore().getState()
    const store = createTestStore({
      notifications: { items: [note] } as RootState['notifications'],
      dashboard: { ...base.dashboard, slotsLoaded: true, slots: [{ key: 'chat-1-1785000000', title: 'one' }] as never },
      chat: { ...base.chat, activeSlot: 'chat-1-1785000000' },
    })
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" />, { store, route: '/chat?sid=chat-1-1785000000' })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open chat' })) })
    await act(async () => { await Promise.resolve() })
    expect(api.sessionMeta).toHaveBeenCalledWith('chat-9-1785000000')
    expect(resumeFromHistory).toHaveBeenCalledWith({ key: 'chat-9-1785000000', title: 'Old run', leaveSplit: true })
    expect(store.getState().chat.switchSlotGone).toBeNull()
  })

  // A cron job's tab is named `cron-<job id>` (or `cron-<job id>-<run>` per run), not
  // `chat-<n>-<ts>`; closed, it is resumed too.
  it.each([
    ['cron-0a1b2c3d', 'cron_0a1b2c3d'],
    ['cron-0a1b2c3d-1785000000', 'dashboard_cron-0a1b2c3d-1785000000'],
  ])('resumes a closed cron chat a note links, rather than calling it deleted: %s', async (slot, transcript) => {
    vi.mocked(api.chatSlotDetail).mockRejectedValueOnce(new ApiError(404, 'not found'))
    vi.mocked(api.sessionMeta).mockResolvedValueOnce({ key: transcript, title: 'Nightly' } as never)
    const resumeFromHistory = vi.spyOn(chatActions, 'resumeFromHistory')
    const note: Notification = {
      kind: 'system', ts: '1', title: 'A chat stopped', body: 'It stopped.', acked: false,
      actions: [{ id: 'open', label: 'Open chat', url: `/chat?sid=${slot}` }],
    }
    const base = createTestStore().getState()
    const store = createTestStore({
      notifications: { items: [note] } as RootState['notifications'],
      dashboard: { ...base.dashboard, slotsLoaded: true, slots: [{ key: 'chat-1-1785000000', title: 'one' }] as never },
      chat: { ...base.chat, activeSlot: 'chat-1-1785000000' },
    })
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" />, { store, route: '/chat?sid=chat-1-1785000000' })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Open chat' })) })
    await act(async () => { await Promise.resolve() })
    expect(api.sessionMeta).toHaveBeenCalledWith(slot)
    expect(resumeFromHistory).toHaveBeenCalledWith({ key: transcript, title: 'Nightly', leaveSplit: true })
    expect(store.getState().chat.switchSlotGone).toBeNull()
  })

  it.each([
    '/chat?crew=crew-1&crewSid=chat-2-1785000000',
    '/chat?crew=crew-1&sid=chat-2-1785000000',
    // A short name is resolved by the chat page, which knows the sessions on disk.
    '/chat?sid=chat-2',
  ])('leaves a crew address or a short name to the chat page, selecting no local session: %s', async (url) => {
    const switchSlot = vi.spyOn(chatActions, 'switchSlot')
    expect(await openLink(url)).toBe(url)
    expect(switchSlot).not.toHaveBeenCalled()
  })
})
