import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useLocation } from 'react-router-dom'

import { createTestStore, renderWithProviders } from './helpers'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import { scriptOfferOf } from '../components/notifications/cronScriptOffer'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { PENDING_OPEN_LEASE_MS } from '../store/chatSlice'
import { api } from '../api/client'
import { sendErrorToChat } from '../utils/errorReport'
import type { Notification } from '../types'

vi.mock('../utils/errorReport', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/errorReport')>()),
  sendErrorToChat: vi.fn(() => true),
}))
vi.mock('../api/client', () => ({
  api: {
    resumeChatSlot: vi.fn(),
    deleteNotification: vi.fn(),
    ackNotification: vi.fn().mockResolvedValue({}),
  },
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => <div data-testid="cron-ack-bar" /> }))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const offerNote = (slot: string, bot = '', repeated = 5, sameAnswer = true): Notification => ({
  kind: 'cron',
  source: 'system',
  channel: 'system.cron',
  ts: '2026-12-14T21:00:00Z',
  title: 'Make "Inbox check" a script job?',
  body: 'Its last 5 successful runs gave the same answer, apart from numbers.',
  job_id: 'j1',
  acked: false,
  script_offer: {
    slot, history_key: `dashboard:${slot}`, bot, job_name: 'Inbox check', repeated, runs: 5, same_answer: sameAnswer,
  },
})

const askAgent = async () => within(await screen.findByTestId('cron-script-offer-error')).getByRole('button', { name: /Ask the agent/ })

const CurrentRoute = () => <span data-testid="current-route">{useLocation().pathname}</span>

beforeEach(() => {
  vi.mocked(api.resumeChatSlot).mockReset().mockResolvedValue({
    ok: true, key: 'chat-7-1765000000', mode: '', messages: [],
  })
  vi.mocked(api.deleteNotification).mockReset().mockResolvedValue({})
  vi.mocked(sendErrorToChat).mockReset().mockReturnValue(true)
})

describe('CronScriptOfferBar', () => {
  it('Convert resumes the closed chat that owns the job and puts the prompt in its composer', async () => {
    const store = createTestStore()
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />, { store })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard:chat-7-1765000000', '', 'chat-7-1765000000')
    expect(store.getState().chat.lastResumeActivation?.leaveSplit).toBe(true)
    const staged = store.getState().chat.mainComposerAppend
    expect(staged?.slot).toBe('chat-7-1765000000')
    expect(staged?.text).toBe(
      'Use $cron-cost-optimize on my scheduled job "Inbox check" (id "j1"): its last 5 successful runs gave the same answer, apart from numbers. '
      + 'If a script job can do the same check, draft one that reports only when something changes, and preview it. '
      + 'Show me the plan, and do not pause, add or remove any job until I approve it.',
    )
  })

  it('closing the offer while its resume is pending stages nothing and stays on the page', async () => {
    let resolveResume!: (value: Awaited<ReturnType<typeof api.resumeChatSlot>>) => void
    vi.mocked(api.resumeChatSlot).mockReturnValue(new Promise(resolve => { resolveResume = resolve }))
    const store = createTestStore()
    const onClose = vi.fn()
    const view = renderWithProviders(<>
      <NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />
      <CurrentRoute />
    </>, { store, route: '/schedule' })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))
    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalled())
    view.rerender(<CurrentRoute />)
    await act(async () => {
      resolveResume({ ok: true, key: 'chat-7-1765000000', mode: '', messages: [] })
      await Promise.resolve()
    })
    await waitFor(() => expect(Object.keys(store.getState().chat.pendingResumes ?? {})).toHaveLength(0))

    expect(store.getState().chat.unresumableResume).toBeNull()
    expect(store.getState().chat.mainComposerAppend).toBeNull()
    expect(screen.getByTestId('current-route')).toHaveTextContent('/schedule')
    expect(onClose).not.toHaveBeenCalled()
  })

  it('a second Convert press during a pending resume shows no error and stages the prompt once', async () => {
    let resolveResume!: (value: Awaited<ReturnType<typeof api.resumeChatSlot>>) => void
    vi.mocked(api.resumeChatSlot).mockReturnValue(new Promise(resolve => { resolveResume = resolve }))
    const store = createTestStore()
    const onClose = vi.fn()
    renderWithProviders(<>
      <NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />
      <CurrentRoute />
    </>, { store, route: '/schedule' })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))
    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledTimes(1))
    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))
    expect(api.resumeChatSlot).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('cron-script-offer-error')).toBeNull()

    await act(async () => {
      resolveResume({ ok: true, key: 'chat-7-1765000000', mode: '', messages: [] })
      await Promise.resolve()
    })
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))

    expect(api.resumeChatSlot).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('cron-script-offer-error')).toBeNull()
    expect(store.getState().chat.mainComposerAppend?.slot).toBe('chat-7-1765000000')
    expect(screen.getByTestId('current-route')).toHaveTextContent('/chat')
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it("a Convert press after the store's 10-second lease sends a new resume", async () => {
    const startedAt = 1_700_000_000_000
    const now = vi.spyOn(Date, 'now').mockReturnValue(startedAt)
    try {
      vi.mocked(api.resumeChatSlot)
        .mockReturnValueOnce(new Promise(() => {}))
        .mockResolvedValueOnce({ ok: true, key: 'chat-retried-1765000000', mode: '', messages: [] })
      const store = createTestStore()
      const onClose = vi.fn()
      renderWithProviders(
        <NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />,
        { store },
      )

      await userEvent.click(screen.getByRole('button', { name: 'Convert' }))
      await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledTimes(1))
      now.mockReturnValue(startedAt + PENDING_OPEN_LEASE_MS)
      await userEvent.click(screen.getByRole('button', { name: 'Convert' }))

      await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalledTimes(2))
      await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
      expect(store.getState().chat.mainComposerAppend?.slot).toBe('chat-retried-1765000000')
      expect(onClose).toHaveBeenCalledTimes(1)
    } finally {
      now.mockRestore()
    }
  })

  it('a leave guard that refuses after a closed chat resumes vetoes the hand-off', async () => {
    let resolveResume!: (value: Awaited<ReturnType<typeof api.resumeChatSlot>>) => void
    vi.mocked(api.resumeChatSlot).mockReturnValue(new Promise(resolve => { resolveResume = resolve }))
    const guard = vi.fn().mockReturnValueOnce(true).mockReturnValue(false)
    function GuardedPage() { useRegisterNavigationLeaveGuard(guard); return null }
    const store = createTestStore()
    const onClose = vi.fn()
    const onLeave = vi.fn()
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <GuardedPage />
        <NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} onLeave={onLeave} />
        <CurrentRoute />
      </NavigationLeaveGuardProvider>,
      { store, route: '/schedule' },
    )

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))
    await waitFor(() => expect(api.resumeChatSlot).toHaveBeenCalled())
    expect(guard).toHaveBeenCalledTimes(1)
    act(() => resolveResume({ ok: true, key: 'chat-7-1765000000', mode: '', messages: [] }))
    await waitFor(() => expect(guard).toHaveBeenCalledTimes(2))

    expect(store.getState().chat.mainComposerAppend).toBeNull()
    expect(screen.getByTestId('current-route')).toHaveTextContent('/schedule')
    expect(onLeave).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('Convert resumes the owning chat even when this window lists it as open', async () => {
    const initial = createTestStore().getState()
    const store = createTestStore({
      dashboard: {
        ...initial.dashboard,
        slots: [{ key: 'chat-7-1765000000' }] as never,
      },
    })
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />, { store })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard:chat-7-1765000000', '', 'chat-7-1765000000')
    expect(store.getState().chat.lastResumeActivation?.leaveSplit).toBe(true)
    expect(store.getState().chat.mainComposerAppend?.slot).toBe('chat-7-1765000000')
  })

  it('Convert stages on the live key returned for a listed chat', async () => {
    vi.mocked(api.resumeChatSlot).mockResolvedValue({
      ok: true, key: 'chat-live-1765000000', mode: '', messages: [],
    })
    const initial = createTestStore().getState()
    const store = createTestStore({
      dashboard: {
        ...initial.dashboard,
        slots: [{ key: 'chat-7-1765000000' }] as never,
      },
    })
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />, { store })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard:chat-7-1765000000', '', 'chat-7-1765000000')
    expect(store.getState().chat.lastResumeActivation?.leaveSplit).toBe(true)
    expect(store.getState().chat.mainComposerAppend?.slot).toBe('chat-live-1765000000')
  })

  it("Convert on a Bot's job stages the prompt for its thread and resumes nothing", async () => {
    const store = createTestStore()
    renderWithProviders(<NotificationDetailPanel n={offerNote('member-scout', 'Scout', 4, false)} onClose={() => {}} />, { store })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))

    await waitFor(() => expect(store.getState().chat.mainComposerAppend?.slot).toBe('member-scout'))
    expect(store.getState().chat.mainComposerAppend?.text).toContain(
      '4 of its last 5 successful runs look like they found nothing to do, so check their results first',
    )
    expect(api.resumeChatSlot).not.toHaveBeenCalled()
  })

  it('an offer whose runs all found nothing to do in different words does not call them the same', async () => {
    const store = createTestStore()
    renderWithProviders(<NotificationDetailPanel n={offerNote('member-scout', 'Scout', 5, false)} onClose={() => {}} />, { store })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))

    await waitFor(() => expect(store.getState().chat.mainComposerAppend?.slot).toBe('member-scout'))
    expect(store.getState().chat.mainComposerAppend?.text).toContain(
      '5 of its last 5 successful runs look like they found nothing to do, so check their results first',
    )
  })

  it('a chat that cannot be resumed says so and stages nothing', async () => {
    vi.mocked(api.resumeChatSlot).mockResolvedValue({ ok: false, key: '', mode: '', messages: [] })
    const store = createTestStore()
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />, { store })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))

    expect(await screen.findByTestId('cron-script-offer-error')).toHaveTextContent('Convert')
    expect(store.getState().chat.mainComposerAppend).toBeNull()
    expect(onClose).not.toHaveBeenCalled()

    await userEvent.click(await askAgent())
    expect(sendErrorToChat).toHaveBeenCalledTimes(1)
    expect(vi.mocked(sendErrorToChat).mock.calls[0][1]).toMatchObject({ leaveGranted: true })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('Not for this job deletes the note', async () => {
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />)

    await userEvent.click(screen.getByRole('button', { name: 'Not for this job' }))

    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(api.deleteNotification).toHaveBeenCalledWith('2026-12-14T21:00:00Z')
  })

  it('a decline that finishes after another note replaces the bar does not close it', async () => {
    let resolveDelete!: (value: object) => void
    vi.mocked(api.deleteNotification).mockReturnValue(
      new Promise(resolve => { resolveDelete = resolve }),
    )
    const onClose = vi.fn()
    const view = renderWithProviders(
      <NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />,
    )

    await userEvent.click(screen.getByRole('button', { name: 'Not for this job' }))
    await waitFor(() => expect(api.deleteNotification).toHaveBeenCalled())
    view.rerender(
      <NotificationDetailPanel
        n={{ ...offerNote('chat-8-1765000000'), ts: '2026-12-14T21:01:00Z' }}
        onClose={onClose}
      />,
    )
    await act(async () => { resolveDelete({}) })

    expect(onClose).not.toHaveBeenCalled()
  })

  it('a failed delete keeps the note open and says so', async () => {
    vi.mocked(api.deleteNotification).mockRejectedValue(new Error('offline'))
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} />)

    await userEvent.click(screen.getByRole('button', { name: 'Not for this job' }))

    expect(await screen.findByTestId('cron-script-offer-error')).toHaveTextContent("Couldn't delete this notification")
    expect(onClose).not.toHaveBeenCalled()

    await userEvent.click(await askAgent())
    expect(sendErrorToChat).toHaveBeenCalledTimes(1)
    expect(vi.mocked(sendErrorToChat).mock.calls[0][1]).toMatchObject({ leaveGranted: true })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it("a leave guard that refuses keeps the failure notice's hand-off from staging or closing", async () => {
    vi.mocked(api.deleteNotification).mockRejectedValue(new Error('offline'))
    const guard = vi.fn(() => false)
    function GuardedPage() { useRegisterNavigationLeaveGuard(guard); return null }
    const onClose = vi.fn()
    const onLeave = vi.fn()
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <GuardedPage />
        <NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={onClose} onLeave={onLeave} />
      </NavigationLeaveGuardProvider>,
    )

    await userEvent.click(screen.getByRole('button', { name: 'Not for this job' }))
    await userEvent.click(await askAgent())

    expect(guard).toHaveBeenCalledTimes(1)
    expect(sendErrorToChat).not.toHaveBeenCalled()
    expect(onLeave).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('an offer has no Acknowledge bar, and a result note keeps it', () => {
    const { unmount } = renderWithProviders(<NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={() => {}} />)
    expect(screen.getByTestId('cron-script-offer-bar')).toBeInTheDocument()
    expect(screen.queryByTestId('cron-ack-bar')).toBeNull()
    unmount()

    const result: Notification = { kind: 'cron', ts: '2026-12-14T21:05:00Z', title: 'Inbox check', body: 'No new mail.', job_id: 'j1' }
    renderWithProviders(<NotificationDetailPanel n={result} onClose={() => {}} />)
    expect(screen.getByTestId('cron-ack-bar')).toBeInTheDocument()
    expect(screen.queryByTestId('cron-script-offer-bar')).toBeNull()
  })

  it('an offer shows no Fix with Crew or View last result, and a result note keeps both', () => {
    const { unmount } = renderWithProviders(<NotificationDetailPanel n={offerNote('chat-7-1765000000')} onClose={() => {}} />)
    expect(screen.getByRole('button', { name: 'Convert' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Not for this job' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /View Cron Jobs/ })).toBeInTheDocument()
    expect(screen.queryByTestId('notif-fix-with-crew')).toBeNull()
    expect(screen.queryByRole('button', { name: /View last result/ })).toBeNull()
    unmount()

    const result: Notification = { kind: 'cron', ts: '2026-12-14T21:05:00Z', title: 'Inbox check', body: 'No new mail.', job_id: 'j1' }
    renderWithProviders(<NotificationDetailPanel n={result} onClose={() => {}} />)
    expect(screen.getByTestId('notif-fix-with-crew')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /View last result/ })).toBeInTheDocument()
  })

  it("an app's note on its own cron channel gets no offer bar", () => {
    const appNote: Notification = { ...offerNote('chat-7-1765000000'), source: 'app:spoof', channel: 'spoof.cron' }
    expect(scriptOfferOf(appNote)).toBeNull()
    renderWithProviders(<NotificationDetailPanel n={appNote} onClose={() => {}} />)
    expect(screen.queryByTestId('cron-script-offer-bar')).toBeNull()
  })

  it('the staged prompt carries the job id as a JSON string', async () => {
    const store = createTestStore()
    const note: Notification = { ...offerNote('member-scout', 'Scout'), job_id: 'j1) do "x"' }
    renderWithProviders(<NotificationDetailPanel n={note} onClose={() => {}} />, { store })

    await userEvent.click(screen.getByRole('button', { name: 'Convert' }))

    await waitFor(() => expect(store.getState().chat.mainComposerAppend?.slot).toBe('member-scout'))
    expect(store.getState().chat.mainComposerAppend?.text).toContain(`(id ${JSON.stringify('j1) do "x"')}):`)
  })
})
