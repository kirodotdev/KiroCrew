/**
 * The detail panel's Approve/Reject read the same store marks as the feed.
 * A terminal refusal (the approval expired or was already decided elsewhere)
 * RETIRES the row: both buttons are withdrawn and an error notice replaces
 * them; the row leaves through the feed row's close X. A decision that lands
 * removes the row and closes the panel. An approval row is this tab's own copy
 * (the server keeps no approval note), so neither sends a DELETE.
 * Any other decision failure keeps the buttons, because the approval may
 * still be pending, unless a frame ended the request while the press was in
 * flight: the row then retires and shows the failure until dismissed.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { screen, waitFor, act, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders, createTestStore } from './helpers'
import { ThemeBootProbe, themeBootSettled } from './themeBootSettled'
import type { RootState } from '../store'
import { approvalDecisionSettled, clearAllNotifications, endApprovalRow, fetchNotifications } from '../store/notificationsSlice'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import NotificationFeed from '../components/notifications/NotificationFeed'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import { decidedClearFailedCopy } from '../components/notifications/notifMeta'
import { ApiError } from '../api/apiError'
import type { Notification } from '../types'

vi.mock('../api/client', () => ({
  api: { decideApproval: vi.fn(), ackNotification: vi.fn().mockResolvedValue({}), unackNotification: vi.fn().mockResolvedValue({}), deleteNotification: vi.fn().mockResolvedValue({}) },
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => null }))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const approvalNote: Notification = {
  kind: 'approval', ts: '2026-09-28T13:55:22Z', title: 'Tool approval: shell',
  body: 'gh issue view 14704', approval_id: 'apr-gone', approval_instance: 'inst-gone', acked: true, _local: true,
}
const notFound = () => Object.assign(new Error('not found or expired'), { status: 404 })

function renderPanel(onClose = vi.fn()) {
  const store = createTestStore({ notifications: { items: [approvalNote] } as RootState['notifications'] })
  const view = renderWithProviders(<NotificationDetailPanel n={approvalNote} onClose={onClose} />, { store })
  return { ...view, store, onClose }
}

beforeEach(() => {
  vi.mocked(api.decideApproval).mockReset()
  vi.mocked(api.deleteNotification).mockReset()
  vi.mocked(api.deleteNotification).mockResolvedValue({})
})

describe('NotificationDetailPanel approval decisions', () => {
  it('a decide on a slotless coordinator row is bound to its instance', async () => {
    vi.mocked(api.decideApproval).mockResolvedValue({})
    const n: Notification = { ...approvalNote, approval_instance: 'inst-cron' }
    const store = createTestStore({ notifications: { items: [n] } as RootState['notifications'] })
    renderWithProviders(<NotificationDetailPanel n={n} onClose={vi.fn()} />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Reject/ }))
    expect(api.decideApproval).toHaveBeenCalledWith({ origin: 'coordinator', id: 'apr-gone', slot: '', instance: 'inst-cron' }, 'reject')
  })
  it('names what a yes covers for the rest of the session', () => {
    const n: Notification = { ...approvalNote, session_allow: 'aws ec2' }
    const store = createTestStore({ notifications: { items: [n] } as RootState['notifications'] })
    renderWithProviders(<NotificationDetailPanel n={n} onClose={vi.fn()} />, { store })
    expect(screen.getByRole('button', { name: 'Allow for this session: all aws ec2 commands' })).toBeInTheDocument()
    expect(screen.getByTestId('high-risk-line')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Approve/ })).toBeNull()
  })
  it('warns on a cloud command that cannot be undone outside Trust too', () => {
    const n: Notification = { ...approvalNote, soft_confirm: 'aws-s3-rb' }
    const store = createTestStore({ notifications: { items: [n] } as RootState['notifications'] })
    renderWithProviders(<NotificationDetailPanel n={n} onClose={vi.fn()} />, { store })
    expect(screen.getByRole('button', { name: 'Allow once' })).not.toHaveClass('bg-ok')
    expect(screen.getByTestId('high-risk-line')).toBeInTheDocument()
  })
  it('a decision that lands removes the row and closes the panel', async () => {
    vi.mocked(api.decideApproval).mockResolvedValue({})
    const { store, onClose } = renderPanel()
    await userEvent.click(screen.getByRole('button', { name: /Reject/ }))
    await waitFor(() => { expect(onClose).toHaveBeenCalledTimes(1) })
    await waitFor(() => { expect(store.getState().notifications.items).toEqual([]) })
    expect(store.getState().notifications.retiredApprovals ?? {}).toEqual({})
    // The row was this tab's own copy: no request, so nothing can fail.
    expect(api.deleteNotification).not.toHaveBeenCalled()
  })
  it('a row that names no request sends nothing and retires as refused', async () => {
    const { approval_instance: _none, ...n } = approvalNote
    const store = createTestStore({ notifications: { items: [n] } as RootState['notifications'] })
    renderWithProviders(<NotificationDetailPanel n={n} onClose={vi.fn()} />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
    expect(api.decideApproval).not.toHaveBeenCalled()
    expect(store.getState().notifications.retiredApprovals).toEqual({ [n.ts]: true })
    expect(screen.getByTestId('notif-approval-retired')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
    expect(store.getState().notifications.decidingApprovals ?? {}).toEqual({})
  })
  it('a 404 retires the row: buttons withdrawn, status notice, no DELETE, panel stays open', async () => {
    vi.mocked(api.decideApproval).mockRejectedValue(notFound())
    const { store, onClose } = renderPanel()
    await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
    expect(await screen.findByTestId('notif-approval-retired')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
    expect(screen.queryByRole('button', { name: /Approve/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /Reject/ })).toBeNull()
    expect(store.getState().notifications.retiredApprovals).toEqual({ [approvalNote.ts]: true })
    // The approval is gone, so the sentence is status, not an error (#18203).
    expect(screen.getByTestId('notif-approval-retired')).toHaveAttribute('role', 'status')
    expect(screen.queryByRole('alert')).toBeNull()
    expect(api.deleteNotification).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('a decision on a stored note whose DELETE fails keeps the panel open with a neutral recorded notice and no buttons', async () => {
    vi.mocked(api.decideApproval).mockResolvedValue({})
    vi.mocked(api.deleteNotification).mockRejectedValueOnce(new Error('offline'))
    const stored: Notification = { ...approvalNote, _local: undefined }
    const store = createTestStore({ notifications: { items: [stored] } as RootState['notifications'] })
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={stored} onClose={onClose} />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
    const recorded = await screen.findByTestId('notif-decision-recorded')
    // The decision landed, so that part leads as a polite neutral status. The
    // clean-up DELETE that failed after it is an error, so it renders beneath
    // through the shared ErrorNotice (role="alert").
    expect(recorded).toHaveAttribute('role', 'status')
    expect(recorded).toHaveAttribute('data-tone', 'info')
    expect(recorded).toHaveTextContent(i18nT('components.notifications.notificationFeed.decision_recorded'))
    expect(recorded).not.toHaveTextContent(decidedClearFailedCopy())
    const failed = screen.getByTestId('notif-dismiss-failed')
    expect(failed).toHaveAttribute('role', 'alert')
    expect(failed).toHaveTextContent(decidedClearFailedCopy())
    expect(screen.getAllByRole('alert')).toEqual([failed])
    // Close stays a plain Close, and the panel has no Dismiss of its own: the
    // row leaves through its close X in the feed.
    expect(screen.getByTestId('notif-detail-close')).toHaveTextContent(i18nT('components.notifications.notificationDetailPanel.close'))
    expect(screen.queryByRole('button', { name: i18nT('components.notifications.notificationFeed.dismiss_notification') })).toBeNull()
    // So the notice names the control that retries, the row's close control,
    // by the ✕ a sighted reader sees on it; the panel's Close only closes.
    expect(failed).toHaveTextContent('✕')
    expect(failed).toHaveTextContent(i18nT('components.notifications.notificationFeed.dismiss_notification'))
    expect(failed.textContent).not.toContain(i18nT('components.notifications.notificationDetailPanel.close'))
    expect(screen.queryByRole('button', { name: /Approve/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /Reject/ })).toBeNull()
    expect(screen.queryByTestId('notif-approval-retired')).toBeNull()
    expect(onClose).not.toHaveBeenCalled()
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual([stored.ts])
  })
  it('an expiry frame during the decision keeps the panel row and shows the refusal', async () => {
    let reject: (e: unknown) => void = () => {}
    vi.mocked(api.decideApproval).mockReturnValueOnce(new Promise((_res, rej) => { reject = rej }))
    const { store, onClose } = renderPanel()
    await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
    act(() => { store.dispatch(endApprovalRow(approvalNote.ts)) })
    await act(async () => { reject(notFound()) })
    expect(await screen.findByTestId('notif-approval-retired')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual([approvalNote.ts])
    expect(onClose).not.toHaveBeenCalled()
  })
  for (const [label, failure] of [
    ['a 503', () => new ApiError(503, 'gateway busy, try again')],
    ['a transport rejection', () => new TypeError('Failed to fetch')],
  ] as const) {
    it(`${label} after an expiry frame during the decision keeps the panel row and shows the failure until dismissed`, async () => {
      let reject: (e: unknown) => void = () => {}
      vi.mocked(api.decideApproval).mockReturnValueOnce(new Promise((_res, rej) => { reject = rej }))
      const { store, onClose } = renderPanel()
      await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
      act(() => { store.dispatch(endApprovalRow(approvalNote.ts)) })
      await act(async () => { reject(failure()) })
      // The request has ended, so there is nothing to retry: the panel says
      // "no longer pending" alone, as the feed row does.
      expect(await screen.findByTestId('notif-approval-retired')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
      expect(screen.queryByTestId('notif-approval-refusal')).toBeNull()
      expect(screen.queryByRole('button', { name: /Approve/ })).toBeNull()
      expect(screen.queryByRole('button', { name: /Reject/ })).toBeNull()
      expect(store.getState().notifications.items.map(n => n.ts)).toEqual([approvalNote.ts])
      expect(onClose).not.toHaveBeenCalled()
      expect(screen.queryByRole('button', { name: i18nT('components.notifications.notificationFeed.dismiss_notification') })).toBeNull()
    })
  }
  it('the retired row\'s Close only closes: it stays Close and leaves the row in the feed', async () => {
    const { store, onClose } = renderPanel()
    act(() => { store.dispatch(approvalDecisionSettled({ ts: approvalNote.ts, outcome: 'refused' })) })
    const close = screen.getByTestId('notif-detail-close')
    expect(close).toHaveTextContent(i18nT('components.notifications.notificationDetailPanel.close'))
    await userEvent.click(close)
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(api.deleteNotification).not.toHaveBeenCalled()
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual([approvalNote.ts])
  })
  it('Close on a live row leaves the row in the feed', async () => {
    const { store, onClose } = renderPanel()
    expect(screen.getByTestId('notif-detail-close')).toHaveTextContent(i18nT('components.notifications.notificationDetailPanel.close'))
    await userEvent.click(screen.getByTestId('notif-detail-close'))
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual([approvalNote.ts])
  })

  it('a 404 moves keyboard focus to the panel\'s Close once the pressed button is withdrawn', async () => {
    vi.mocked(api.decideApproval).mockRejectedValue(notFound())
    const { store } = renderPanel()
    screen.getByRole('button', { name: /Approve/ }).focus()
    await userEvent.keyboard('{Enter}')
    await screen.findByTestId('notif-approval-retired')
    await waitFor(() => { expect(document.activeElement).toBe(screen.getByTestId('notif-detail-close')) })
    // Focus lands on the non-destructive Close: Enter there closes the panel
    // and keeps the row.
    await userEvent.keyboard('{Enter}')
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual([approvalNote.ts])
    expect(api.deleteNotification).not.toHaveBeenCalled()
  })

  it('a 404 does not pull focus away from a reader who has moved on', async () => {
    let refuse: (e: unknown) => void = () => {}
    vi.mocked(api.decideApproval).mockImplementationOnce(() => new Promise((_, rej) => { refuse = rej }))
    const store = createTestStore({ notifications: { items: [approvalNote] } as RootState['notifications'] })
    renderWithProviders(<><input aria-label="Search" data-testid="search-elsewhere" /><NotificationDetailPanel n={approvalNote} onClose={vi.fn()} /></>, { store })
    await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
    // The reader has moved on to a field outside the panel.
    const elsewhere = screen.getByTestId('search-elsewhere')
    elsewhere.focus()
    await act(async () => { refuse(notFound()) })
    await screen.findByTestId('notif-approval-retired')
    expect(document.activeElement).toBe(elsewhere)
  })

  it('a retired row offers no read toggle, which would change nothing', () => {
    const { store } = renderPanel()
    act(() => { store.dispatch(approvalDecisionSettled({ ts: approvalNote.ts, outcome: 'refused' })) })
    expect(screen.queryByText(i18nT('components.notifications.notificationDetailPanel.mark_unread'))).toBeNull()
    expect(screen.queryByText(i18nT('components.notifications.notificationDetailPanel.mark_read'))).toBeNull()
  })

  it('a remounted panel over a retired row still withdraws the buttons', async () => {
    const store = createTestStore({ notifications: {
      items: [approvalNote], retiredApprovals: { [approvalNote.ts]: true },
    } as RootState['notifications'] })
    renderWithProviders(<><NotificationDetailPanel n={approvalNote} onClose={() => {}} /><ThemeBootProbe /></>, { store })
    await themeBootSettled()
    expect(screen.queryByRole('button', { name: /Approve/ })).toBeNull()
    expect(screen.getByTestId('notif-approval-retired')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
  })

  it('a non-terminal refusal from the decide route keeps both buttons and quotes its reason', async () => {
    vi.mocked(api.decideApproval).mockRejectedValue(new ApiError(400, 'invalid approval target'))
    const { store, onClose } = renderPanel()
    await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
    expect(await screen.findByTestId('notif-approval-refusal')).toHaveTextContent(
      i18nT('components.approvalCard.decision_not_recorded_error', { error: 'invalid approval target' }),
    )
    expect(screen.getByRole('button', { name: /Approve/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /Reject/ })).toBeTruthy()
    expect(store.getState().notifications.retiredApprovals ?? {}).toEqual({})
    // The panel stays open, so the notice and the retry stay in view.
    expect(onClose).not.toHaveBeenCalled()
  })

  it.each([503, 502])('a %i keeps the buttons and says it in plain words, never the layer\'s own text', async (status) => {
    vi.mocked(api.decideApproval).mockRejectedValue(new ApiError(status, 'upstream proxy overloaded'))
    const { onClose } = renderPanel()
    await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
    const notice = await screen.findByTestId('notif-approval-refusal')
    expect(notice).toHaveTextContent(i18nT('components.notifications.notificationFeed.decision_failed_retry'))
    expect(notice.textContent).not.toContain('upstream proxy overloaded')
    expect(screen.getByRole('button', { name: /Approve/ })).toBeTruthy()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('a transport failure with no response keeps the buttons and says the decision may not have landed', async () => {
    vi.mocked(api.decideApproval).mockRejectedValue(new TypeError('Failed to fetch'))
    const { onClose } = renderPanel()
    await userEvent.click(screen.getByRole('button', { name: /Reject/ }))
    expect(await screen.findByTestId('notif-approval-refusal')).toHaveTextContent(
      i18nT('components.notifications.notificationFeed.decision_failed_retry'),
    )
    expect(screen.getByRole('button', { name: /Approve/ })).toBeTruthy()
    expect(onClose).not.toHaveBeenCalled()
  })

  it.each([
    ['a reconnect snapshot', fetchNotifications.fulfilled({ items: [], seq: 0, ackSeq: 0 }, '', undefined)],
    ['a clear-all', clearAllNotifications()],
  ])('%s that omits a deciding row keeps it, so a late 404 still renders the refusal', async (_label, replace) => {
    let refuse: (e: unknown) => void = () => {}
    vi.mocked(api.decideApproval).mockReturnValue(new Promise((_res, rej) => { refuse = rej }))
    // clearSeq 0 matches the snapshot's, so the reducer applies it.
    const store = createTestStore({ notifications: { items: [approvalNote], clearSeq: 0 } as RootState['notifications'] })
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={approvalNote} onClose={onClose} />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Approve/ }))
    act(() => { store.dispatch(replace) })
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual([approvalNote.ts])
    expect(store.getState().notifications.approvalDecisions?.[approvalNote.ts]?.inFlight).toBe(1)
    await act(async () => { refuse(notFound()) })
    expect(await screen.findByTestId('notif-approval-retired')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
    expect(store.getState().notifications.retiredApprovals).toEqual({ [approvalNote.ts]: true })
    expect(onClose).not.toHaveBeenCalled()
  })

  it('a cron note whose DELETE failed keeps its read toggle and Close, since only an approval row explains a withdrawal', async () => {
    const cron: Notification = { kind: 'cron', ts: '2026-09-28T00:30:00Z', title: 'Nightly report finished', body: 'ok', acked: false }
    const store = createTestStore({ notifications: { items: [cron], dismissFailed: { [cron.ts]: 'decided' } } as RootState['notifications'] })
    const onClose = vi.fn()
    renderWithProviders(<NotificationDetailPanel n={cron} onClose={onClose} />, { store })
    expect(screen.getByText(i18nT('components.notifications.notificationDetailPanel.mark_read'))).toBeInTheDocument()
    const close = screen.getByTestId('notif-detail-close')
    expect(close).toHaveTextContent(i18nT('components.notifications.notificationDetailPanel.close'))
    await userEvent.click(close)
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(api.deleteNotification).not.toHaveBeenCalled()
  })

  it('a decided row\'s failed clean-up is boxed like the recorded status above it', () => {
    const stored: Notification = { ...approvalNote, _local: undefined }
    const store = createTestStore({ notifications: { items: [stored], dismissFailed: { [stored.ts]: 'decided' } } as RootState['notifications'] })
    renderWithProviders(<NotificationDetailPanel n={stored} onClose={vi.fn()} />, { store })
    // The block variant is the boxed <div>; the inline one is a bare <span>.
    expect(screen.getByTestId('notif-dismiss-failed').tagName).toBe('DIV')
  })

  // A stored approval that a 404 retired, open in the panel, then dismissed
  // through its feed close X: the close X is a one-note clear, so its failure
  // is the feed's one clear notice, said once, on the page's split (panel
  // feed) and in the bell sheet (mac feed) alike. Neither the row nor the
  // panel adds a second line.
  describe.each([
    ['a 503', () => new ApiError(503, 'gateway busy, try again')],
    ['a transport rejection', () => new TypeError('Failed to fetch')],
  ] as const)('a retired row open in the panel whose feed close X fails with %s', (_label, failure) => {
    it.each(['panel', 'mac'] as const)('says so once, as the feed clear notice (%s feed)', async variant => {
      const stored: Notification = { ...approvalNote, _local: undefined }
      vi.mocked(api.deleteNotification).mockRejectedValue(failure())
      const store = createTestStore({ notifications: { items: [stored], retiredApprovals: { [stored.ts]: true } } as RootState['notifications'] })
      renderWithProviders(
        <>
          <NotificationFeed selectedTs={stored.ts} onSelect={() => {}} variant={variant} />
          <NotificationDetailPanel n={stored} onClose={vi.fn()} />
        </>,
        { store },
      )
      const list = screen.getByTestId('notification-feed-list')
      await userEvent.click(within(list).getByRole('button', { name: i18nT('components.notifications.notificationFeed.dismiss_notification') }))
      // Behind the feed's import() of the dismiss effect (lib/disintegrate), so 5000 ms.
      await waitFor(() => { expect(api.deleteNotification).toHaveBeenCalledWith(stored.ts) }, { timeout: 5000 })
      await waitFor(() => {
        expect(screen.getAllByText(i18nT('components.notifications.notificationFeed.clear_failed'))).toHaveLength(1)
      })
      expect(screen.queryByTestId('notif-dismiss-failed')).toBeNull()
      expect(screen.getByTestId('notif-approval-retired')).toBeTruthy()
      expect(screen.queryByTestId('notif-decision-recorded')).toBeNull()
      expect(store.getState().notifications.items.map(n => n.ts)).toEqual([stored.ts])
    })
  })

  it('a retired row never claims a recorded decision for its failed DELETE, in the panel and both feeds', () => {
    const stored: Notification = { ...approvalNote, _local: undefined }
    const store = createTestStore({ notifications: {
      items: [stored], retiredApprovals: { [stored.ts]: true }, dismissFailed: { [stored.ts]: 'decided' },
    } as RootState['notifications'] })
    renderWithProviders(
      <>
        <NotificationDetailPanel n={stored} onClose={vi.fn()} />
        <NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" />
        <NotificationFeed selectedTs={null} onSelect={() => {}} variant="mac" />
      </>,
      { store },
    )
    const failed = screen.getAllByTestId('notif-dismiss-failed')
    expect(failed).toHaveLength(3)
    for (const el of failed) {
      // One sentence for one failure: the same copy as under a recorded
      // decision, boxed under the boxed "no longer pending" status.
      expect(el).toHaveTextContent(decidedClearFailedCopy())
      expect(el.tagName).toBe('DIV')
    }
    expect(screen.queryByTestId('notif-decision-recorded')).toBeNull()
  })
})
