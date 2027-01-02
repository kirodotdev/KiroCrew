/**
 * The bell's inbox (Smart notification): the list is compact rows with no answer
 * control; a row opens its detail card (the first one opens by itself on a wide
 * sheet); answering moves the card to the next item while the answered row
 * leaves; an item settled elsewhere closes its card and opens no other; the last
 * answer closes the card and shows the empty state; Up and Down move between
 * rows; on a narrow sheet the card stands alone with Back; the header carries
 * the sheet's own link to the Notifications page.
 */
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { cleanup, act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MotionGlobalConfig } from 'framer-motion'
import { shallowEqual } from 'react-redux'
import { api } from '../../api/client'
import { useState, type ReactNode } from 'react'
import { useAppDispatch, useAppSelector } from '../../store'
import { ackNotification, addNotification, approvalDecisionBegan, approvalDecisionSettled, approvalMarks, endApprovalRow } from '../../store/notificationsSlice'
import type { ChatSlot, Notification } from '../../types'
import { createTestStore } from '../../test/helpers'
import { InboxWithCard } from './InboxWithCard.testHarness'
import { fullerItem, nextOpenAfterLeave, noteLinks, notePageLink, rowStep } from './NotificationInbox'
import { noteText } from './notifMeta'
import { buildInboxItems } from './notificationInboxModel'
import type { NotificationInboxData } from './useNotificationInbox'
import type { AttentionItem } from '../../pages/chat/command-center/model'

const slot = (key: string, extra: Partial<ChatSlot> = {}): ChatSlot => ({ key, messages: 0, running: false, ...extra })
const ROW: Notification = {
  kind: 'approval', title: 'Tool approval: shell', body: 'git push origin HEAD', ts: '1700000000.5',
  _local: true, approval_id: 'a1', approval_instance: 'i1', slot: 's1',
}
const NOTE: Notification = { kind: 'agent', title: 'Pick a branch', body: 'Which branch?', ts: '1700000100.5', inbox: 'waiting', slot: 's1' }

/** The inbox as the bell builds it, from the store's notes alone. */
function Harness(props: { openInbox?: ReactNode; onOpenChat?: () => void; onOpenUrl?: (url: string) => void; onHandoff?: () => void; narrow?: boolean; dismiss?: NotificationInboxData['dismiss']; dismissFailed?: NotificationInboxData['dismissFailed'] }) {
  const notes = useAppSelector(s => s.notifications.items)
  const marks = useAppSelector(s => approvalMarks(s.notifications), shallowEqual)
  const slots = useAppSelector(s => s.dashboard.slots)
  const dispatch = useAppDispatch()
  const items = buildInboxItems({ attention: [], notes, marks, slots })
  const inbox: NotificationInboxData = {
    items,
    // As the gateway's read answers the owner: every note may be marked done.
    loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined, extras: new Map(items.filter(i => i.kind === 'note').map(i => [i.id, { ackable: true }])), crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false,
    dismiss: props.dismiss ?? (async () => {}), dismissFailed: props.dismissFailed ?? false,
    settleNote: n => { void dispatch(ackNotification(n.ts)) }, settleFailed: {},
  }
  return <InboxWithCard inbox={inbox} narrow={props.narrow} openInbox={props.openInbox} onOpenChat={props.onOpenChat} onOpenUrl={props.onOpenUrl} onHandoff={props.onHandoff} />
}

function setup(notes: Notification[], props: Parameters<typeof Harness>[0] = {}) {
  const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
  for (const n of notes) store.dispatch(addNotification(n))
  render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
    <Harness {...props} />
  </MemoryRouter></Provider></QueryClientProvider>)
  return store
}
const toggles = () => Array.from(document.querySelectorAll<HTMLElement>('[data-inbox-toggle]'))

afterEach(() => vi.restoreAllMocks())
const list = () => screen.getByRole('list', { name: 'Waiting on you' })
const card = () => screen.getByTestId('notification-inbox-card')
const skipMotion = () => { MotionGlobalConfig.skipAnimations = true; onTestFinished(() => { MotionGlobalConfig.skipAnimations = false }) }

describe('NotificationInbox: a note an app published', () => {
  it('names a system channel as Settings does', () => {
    setup([{ ...NOTE, slot: undefined, channel: 'system.cron', source: 'system' }])
    expect(within(card()).getByRole('button', { name: "Don't remind me about this", description: 'Turns off every “cron” note.' })).toBeEnabled()
  })

  it('is muted by its kind from its card, and the list says so', async () => {
    const mute = vi.spyOn(api, 'muteNotificationKind').mockResolvedValue({ ok: true })
    setup([{ ...NOTE, slot: undefined, channel: 'files.signin', source: 'files' }])
    fireEvent.click(within(card()).getByRole('button', { name: "Don't remind me about this", description: 'Turns off every notification of this kind, like “Pick a branch”. Settings lists it as files.signin.' }))
    expect(await screen.findByTestId('note-kind-muted')).toHaveTextContent('You won\'t get notifications like “Pick a branch” again. Turn them back on in Settings > Notifications, under files.signin.')
    expect(mute).toHaveBeenCalledWith(NOTE.ts)
  })

  it('names that app on its row and its card, whatever title the app gave', () => {
    setup([{ ...NOTE, slot: undefined, channel: 'system.crew_api', source: 'crew-api:grt_abc', crew_api_app: 'Notely' }])
    expect(within(list()).getByText('From Notely')).toBeInTheDocument()
    expect(within(card()).getByText('From Notely')).toBeInTheDocument()
  })
})

describe('NotificationInbox: an approval row with no chat', () => {
  it.each([{ aws_first_use: '1' }, { soft_confirm: 's3.rb' }])('keeps Approve and Reject, as no chat card could answer it (%o)', mark => {
    setup([{ ...ROW, slot: undefined, ...mark }])
    expect(within(card()).getByRole('button', { name: 'Approve' })).toBeEnabled()
    expect(within(card()).getByRole('button', { name: 'Reject' })).toBeEnabled()
    expect(screen.queryByText('This can only be answered in its chat.')).toBeNull()
  })
})

describe('NotificationInbox: the list', () => {
  it('lists compact rows with their chat and no answer control, the first card open and marked', () => {
    setup([ROW, NOTE])
    expect(screen.getByRole('heading', { name: 'Waiting on you' })).toBeInTheDocument()
    expect(screen.getByTestId('notification-inbox-count')).toHaveTextContent('2')
    expect(within(list()).getAllByRole('listitem')).toHaveLength(2)
    const [first, second] = toggles()
    expect(first).toHaveTextContent('Tool approval: shell')
    expect(first).toHaveTextContent('Runtime Fabric')
    expect(first).toHaveAttribute('aria-current', 'true')
    // Marked on the row's own button: a solid glass pane overrides an outline on the pane.
    expect(first).toHaveClass('outline-accent')
    expect(second).not.toHaveClass('outline-accent')
    expect(second).not.toHaveAttribute('aria-current')
    // The rows answer nothing: beside its opener a row only has the control that takes it off the list.
    const dismissers = within(list()).getAllByRole('button', { name: /^(Take off this list|Dismiss notification)$/ })
    // Removing the approval answers nothing and says so; a note is deleted.
    expect(dismissers.map(b => b.getAttribute('aria-label'))).toEqual(['Take off this list', 'Dismiss notification'])
    expect(within(list()).getAllByRole('button')).toEqual(toggles().flatMap((t, i) => [t, dismissers[i]]))
    expect(within(list()).queryByRole('button', { name: /^(Approve|Reject|Mark read)$/ })).toBeNull()
    expect(within(card()).getByRole('heading', { name: 'Tool approval: shell' })).toBeInTheDocument()
  })

  it('takes one item off with its own control and all of them with two presses of Remove all from list, answering none', () => {
    const dismiss = vi.fn().mockResolvedValue(undefined)
    setup([ROW, NOTE], { dismiss })
    fireEvent.click(within(list()).getAllByRole('button', { name: /^(Take off this list|Dismiss notification)$/ })[1])
    expect(dismiss.mock.calls[0][0].map((i: { id: string }) => i.id)).toEqual([toggles()[1].closest<HTMLElement>('[data-inbox-item]')!.dataset.inboxItem])
    // The press reached the dismiss control alone: the row under it did not open.
    expect(toggles()[0]).toHaveAttribute('aria-current', 'true')
    expect(screen.getByText('Remove 2? Chats still wait')).not.toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Remove all from list' }))
    expect(dismiss).toHaveBeenCalledTimes(1)
    // Armed, it reads as a question and looks unlike the button beside it. Both texts stay
    // in its box, so the first press moves nothing and covers no neighbour.
    const armed = screen.getByRole('button', { name: 'Remove 2? Chats still wait' })
    expect(armed.firstElementChild).toHaveClass('border-accent')
    expect(screen.getByText('Remove 2? Chats still wait')).toBeVisible()
    expect(within(armed).getByText('Remove all from list')).not.toBeVisible()
    expect(armed.querySelector('.absolute')).toBeNull()
    fireEvent.click(armed)
    expect(dismiss.mock.calls[1][0]).toHaveLength(2)
  })

  it('says without a press or a hover that a removed wait still waits, unless only notes are listed', () => {
    const line = 'Removing an item answers nothing. Its chat still waits.'
    setup([ROW, NOTE])
    expect(screen.getByText(line)).toBeVisible()
    cleanup()
    setup([NOTE])
    expect(screen.queryByText(line)).toBeNull()
  })

  it('offers no Remove all from list on an empty list, and says so when a clear failed', () => {
    setup([], { dismissFailed: 'failed' })
    expect(screen.queryByRole('button', { name: 'Remove all from list' })).toBeNull()
    expect(screen.getByText('Some notifications could not be cleared. Try again.')).toBeInTheDocument()
  })

  it('says why items stay when the gateway has no room for more cleared ones', () => {
    setup([ROW], { dismissFailed: 'full' })
    expect(screen.getByText(/^Some items are still here: at most 500 waiting items/)).toBeInTheDocument()
    expect(screen.queryByText(/could not be cleared/)).toBeNull()
  })

  it('gives the narrow card title its own full-width row under Back and Open chat', () => {
    setup([ROW], { narrow: true })
    fireEvent.click(toggles()[0])
    const header = screen.getByTestId('notification-inbox-card-back').closest('header')!
    expect(header).toHaveClass('flex-wrap')
    expect(header.querySelector('.basis-full')).not.toBeNull()
  })

  it('opens a row with Enter and moves between rows with Up and Down', () => {
    setup([ROW, NOTE])
    const [first, second] = toggles()
    first.focus()
    fireEvent.keyDown(first, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(second)
    fireEvent.keyDown(second, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(second)
    fireEvent.keyDown(second, { key: 'Enter' })
    expect(second).toHaveAttribute('aria-current', 'true')
    expect(within(card()).getByRole('heading', { name: 'Pick a branch' })).toBeInTheDocument()
    fireEvent.keyDown(second, { key: 'ArrowUp' })
    expect(document.activeElement).toBe(first)
  })

  it('opens the chat from the card, whose header draws no second way there', () => {
    const onOpenChat = vi.fn()
    setup([NOTE], { onOpenChat })
    // The way to what waits is the card's first button, so its header draws no second one.
    fireEvent.click(within(card()).getByRole('button', { name: 'Open chat' }))
    expect(onOpenChat).toHaveBeenCalledWith('s1', expect.objectContaining({ ts: NOTE.ts }))
  })

  it("draws the sheet's link to the Notifications page in its header, with nothing waiting too", () => {
    setup([], { openInbox: <button>Open inbox</button> })
    expect(screen.getByTestId('notification-inbox-empty')).toBeInTheDocument()
    const header = screen.getByTestId('notification-inbox').firstElementChild as HTMLElement
    expect(within(header).getByRole('button', { name: 'Open inbox' })).toBeInTheDocument()
  })

  it('says nothing waits when the list is empty, and ignores notes that do not wait', () => {
    setup([{ ...NOTE, inbox: 'held' }, { ...NOTE, ts: '2', inbox: undefined }])
    expect(screen.getByTestId('notification-inbox-empty')).toHaveTextContent('Nothing is waiting on you')
    expect(screen.queryByTestId('notification-inbox-count')).toBeNull()
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
  })
})

describe('NotificationInbox: the card', () => {
  it("draws an approval row's whole request as the feed does, with the decision in the footer", () => {
    setup([{ ...ROW, body: '**Source:** taskrunner\n\n```approval-command\ngit push origin HEAD\n```' }])
    const body = screen.getByTestId('notification-inbox-approval-body')
    expect(body).toHaveTextContent('Source: taskrunner')
    expect(body).not.toHaveTextContent('**')
    expect(body.querySelector('strong')).toHaveTextContent('Source:')
    expect(body).toHaveTextContent('git push origin HEAD')
    expect(body).toHaveAttribute('tabindex', '0')
    // The block's language is ours, not a word the person knows: the card does not draw it.
    expect(body.querySelector('[data-code-lang="approval-command"]')).not.toBeNull()
    expect(body.closest('[data-inbox-card-body]')).toHaveClass('[&_.code-block>div:has([data-code-lang=approval-command])]:hidden')
    // The decision stays below the request it decides: not the body's sticky foot.
    expect(card().querySelector('[data-answer-actions]')).toBeNull()
    expect(within(card()).getByRole('button', { name: 'Approve' })).toBeInTheDocument()
    expect(within(card()).getByRole('button', { name: 'Reject' })).toBeInTheDocument()
  })

  it('says there is more of an approval request below its scroll box', async () => {
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(900)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(300)
    setup([ROW])
    const body = screen.getByTestId('notification-inbox-approval-body')
    // jsdom's ResizeObserver never reports: a scroll makes the hook measure.
    fireEvent.scroll(body)
    expect(await screen.findByTestId('notification-inbox-approval-more')).toBeVisible()
    body.scrollTop = 600
    fireEvent.scroll(body)
    await waitFor(() => expect(screen.getByTestId('notification-inbox-approval-more')).toHaveClass('invisible'))
  })

  it('a note Do Not Disturb or a mute silenced waits under Show muted, and is counted nowhere', async () => {
    skipMotion()
    setup([{ ...NOTE, title: 'Reminder in quiet hours', silenced: true, priority: 'passive' } as Notification])
    expect(within(list()).queryAllByRole('listitem')).toHaveLength(0)
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
    expect(screen.queryByTestId('notification-inbox-count')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Show muted (1)' }))
    expect(within(list()).getAllByRole('listitem')).toHaveLength(1)
    expect(within(list()).getByText('Reminder in quiet hours')).toBeInTheDocument()
    expect(screen.queryByTestId('notification-inbox-count')).toBeNull()
    // Hidden again, its open card goes with it.
    fireEvent.click(toggles()[0])
    expect(within(card()).getByRole('heading', { name: 'Reminder in quiet hours' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Hide muted (1)' }))
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-card')).toBeNull())
    await waitFor(() => expect(within(list()).queryAllByRole('listitem')).toHaveLength(0))
  })

  it('offers no Show muted while nothing is silenced', () => {
    setup([NOTE])
    expect(screen.queryByRole('button', { name: /muted/ })).toBeNull()
  })

  it('a local approval row says what Approve and Reject lead to, above its buttons, and recommends nothing', () => {
    setup([ROW])
    const consequences = card().querySelector('[data-brief-part="consequences"]') as HTMLElement
    expect(consequences).not.toBeNull()
    expect(consequences).toHaveTextContent('Approve: the request above runs now. A later request that needs approval asks again.')
    expect(consequences).toHaveTextContent('Reject: the request does not run, and what asked for it is told it was refused.')
    expect(consequences).not.toHaveTextContent('Approve once')
    const approve = within(card()).getByRole('button', { name: 'Approve' })
    expect(consequences.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(card()).queryByText('Recommended')).toBeNull()
  })

  it('a local approval row whose yes covers the session names that on its button and promises no one-call yes', () => {
    // `decideApprovalRow` sends `scope: 'session'` for this row (`asNamed`), so the
    // button and the sentences under it say the same.
    setup([{ ...ROW, session_allow: 'limit:Daily spend' }])
    expect(within(card()).queryByRole('button', { name: 'Approve' })).toBeNull()
    expect(within(card()).getByRole('button', { name: 'Allow for this session: Daily spend' })).toBeInTheDocument()
    const consequences = card().querySelector('[data-brief-part="consequences"]') as HTMLElement
    expect(consequences).toHaveTextContent('Reject: the request does not run')
    // The one-call sentence is untrue of it: what this yes lets through later is said instead.
    expect(consequences).not.toHaveTextContent('asks again')
    expect(consequences).toHaveTextContent('Allow for this session: Daily spend: the request above runs now. Later requests of the same kind run without asking until this session ends.')
    expect(within(card()).queryByTestId('high-risk-line')).toBeNull()
  })

  it('a local approval row whose session yes covers a command that cannot be undone says so beside the button', () => {
    setup([{ ...ROW, session_allow: 'aws ec2' }])
    expect(within(card()).getByTestId('high-risk-line')).toBeInTheDocument()
  })

  it.each([{ soft_confirm: 's3.rb' }, { aws_first_use: '1' }, { deny_override: true }, { crew_member: 'scout' }])('a local approval row its chat alone decides says so and leads to that chat (%o)', mark => {
    const onOpenChat = vi.fn()
    setup([{ ...ROW, ...mark } as Notification], { onOpenChat })
    expect(within(card()).queryByRole('button', { name: 'Approve' })).toBeNull()
    expect(within(card()).getByText('This can only be answered in its chat.')).toBeInTheDocument()
    fireEvent.click(within(card()).getByRole('button', { name: 'Open chat' }))
    expect(onOpenChat).toHaveBeenCalledWith('s1', expect.objectContaining({ ts: ROW.ts }))
  })

  it('a local approval row decided elsewhere, retired or already decided says no consequences', async () => {
    // Decided only in its chat (a Crew Mode worker's request): no buttons here, so nothing they lead to.
    setup([{ ...ROW, crew_member: 'scout' } as Notification])
    expect(card().querySelector('[data-brief-part="consequences"]')).toBeNull()
    expect(within(card()).queryByRole('button', { name: 'Approve' })).toBeNull()
  })

  it('a decision that failed can be handed to the agent, whose chat the sheet then leaves in view', async () => {
    vi.spyOn(api, 'decideApproval').mockRejectedValue(new Error('500'))
    const onHandoff = vi.fn()
    setup([ROW], { onHandoff })
    await act(async () => { fireEvent.click(within(card()).getByRole('button', { name: 'Approve' })) })
    expect(onHandoff).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(await within(card()).findByRole('button', { name: /Ask the agent/ })) })
    expect(onHandoff).toHaveBeenCalledTimes(1)
  })

  it('a retired or already-decided row leaves, its card closes, and no other item takes its place', async () => {
    skipMotion()
    const store = setup([ROW, NOTE])
    within(card()).getByRole('button', { name: 'Approve' }).focus()
    act(() => {
      store.dispatch(approvalDecisionBegan(ROW.ts))
      store.dispatch(approvalDecisionSettled({ ts: ROW.ts, outcome: 'dismiss_failed' }))
    })
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-card')).toBeNull())
    act(() => { store.dispatch(endApprovalRow(ROW.ts)) })
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
    await waitFor(() => expect(toggles()).toHaveLength(1))
    expect(toggles()[0]).not.toHaveAttribute('aria-current')
    // The focus the closed card held goes to the row now at its place.
    await waitFor(() => expect(document.activeElement).toBe(toggles()[0]))
  })

  it('an Approve refused because the request was decided elsewhere is said above the list after its card leaves', async () => {
    skipMotion()
    const store = setup([ROW, NOTE])
    act(() => {
      store.dispatch(approvalDecisionBegan(ROW.ts))
      store.dispatch(approvalDecisionSettled({ ts: ROW.ts, outcome: 'refused' }))
    })
    await waitFor(() => expect(within(list()).getAllByRole('listitem')).toHaveLength(1))
    // Status, not an error: nothing the person did failed.
    const notice = screen.getByTestId('notification-inbox-not-decided')
    expect(notice).toHaveTextContent('Your decision on “Tool approval: shell” did not take effect: the request was decided elsewhere or ended first.')
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.click(within(notice).getByRole('button'))
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-not-decided')).toBeNull())
  })

  it("answering moves the card to the next item while the answered row leaves, and focus stays in the card", async () => {
    skipMotion()
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true } as never)
    setup([ROW, NOTE])
    const approve = within(card()).getByRole('button', { name: 'Approve' })
    approve.focus()
    await act(async () => { fireEvent.click(approve) })
    expect(decide).toHaveBeenCalledWith(expect.objectContaining({ origin: 'coordinator', id: 'a1', slot: 's1', instance: 'i1' }), 'approve')
    await waitFor(() => expect(within(list()).getAllByRole('listitem')).toHaveLength(1))
    await waitFor(() => expect(within(card()).getByRole('heading', { name: 'Pick a branch' })).toBeInTheDocument())
    expect(toggles()[0]).toHaveAttribute('aria-current', 'true')
    await waitFor(() => expect(document.activeElement).toBe(within(card()).getByRole('heading', { name: 'Pick a branch' })))
  })

  it('the last answer closes the card and shows the empty state, with focus in the list', async () => {
    skipMotion()
    vi.spyOn(api, 'ackNotification').mockResolvedValue(new Response('{}'))
    const store = setup([NOTE])
    await act(async () => { fireEvent.click(within(card()).getByRole('button', { name: 'Mark read' })) })
    expect(store.getState().notifications.items[0].acked).toBe(true)
    await waitFor(() => expect(screen.getByTestId('notification-inbox-empty')).toBeInTheDocument())
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
    await waitFor(() => expect(document.activeElement).not.toBe(document.body))
  })

  it('on a narrow sheet nothing opens by itself, and the card stands alone with Back', () => {
    setup([ROW, NOTE], { narrow: true })
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
    fireEvent.click(toggles()[1])
    expect(within(card()).getByRole('heading', { name: 'Pick a branch' })).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('notification-inbox-card-back'))
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
    expect(toggles()[1]).not.toHaveAttribute('aria-current')
  })
})

describe('the navigation rules', () => {
  it('opens the item now at the answered one\'s place, else the one above, else none', () => {
    expect(nextOpenAfterLeave(['a', 'b', 'c'], ['a', 'c'], 'b', true)).toEqual({ row: 'c', open: 'c' })
    expect(nextOpenAfterLeave(['a', 'b', 'c'], ['a', 'b'], 'c', true)).toEqual({ row: 'b', open: 'b' })
    expect(nextOpenAfterLeave(['a'], [], 'a', true)).toEqual({ row: undefined, open: null })
    expect(nextOpenAfterLeave(['a', 'b'], ['a', 'b'], 'a', true)).toBeUndefined()
    expect(nextOpenAfterLeave(['a'], ['a'], null, true)).toBeUndefined()
  })

  it('opens nothing when the open item was settled anywhere else, and names the row at its place', () => {
    expect(nextOpenAfterLeave(['a', 'b', 'c'], ['a', 'c'], 'b', false)).toEqual({ row: 'c', open: null })
  })

  it('follows a chat listed before its question was read, and never one request to another', () => {
    const of = (attention: AttentionItem[], notes: Notification[] = []) => buildInboxItems({ attention, notes, marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [slot('s1'), slot('s2')] })
    const bare: AttentionItem = { id: 'session-input:s1', slot: 's1', kind: 'open_session' }
    const asks = (key: string, id: string): AttentionItem => ({ id: `question:${key}:${id}`, slot: key, kind: 'question', question: { slot: key, ask_id: id, questions: [{ question: 'Which?', options: [] }] } })
    expect(fullerItem(of([bare]), of([asks('s1', 'q1')]), of([bare])[0].id)).toBe(of([asks('s1', 'q1')])[0].id)
    expect(fullerItem(of([], [NOTE]), of([asks('s1', 'q1')]), of([], [NOTE])[0].id)).toBe(of([asks('s1', 'q1')])[0].id)
    // A note that lands as the ring drops the open one is another wait, whatever its chat.
    expect(fullerItem(of([], [NOTE]), of([], [{ ...NOTE, ts: '1700000200.5' }]), of([], [NOTE])[0].id)).toBeUndefined()
    // Another chat's item is not this wait, and a question is never swapped for the next one.
    expect(fullerItem(of([bare]), of([asks('s2', 'q1')]), of([bare])[0].id)).toBeUndefined()
    expect(fullerItem(of([asks('s1', 'q1')]), of([asks('s1', 'q2')]), of([asks('s1', 'q1')])[0].id)).toBeUndefined()
  })

  it('steps between rows and stays inside the list', () => {
    expect(rowStep(0, 3, 'ArrowDown')).toBe(1)
    expect(rowStep(2, 3, 'ArrowDown')).toBe(2)
    expect(rowStep(0, 3, 'ArrowUp')).toBe(0)
    expect(rowStep(1, 3, 'Home')).toBe(0)
    expect(rowStep(0, 3, 'End')).toBe(2)
    expect(rowStep(0, 3, 'x')).toBeNull()
  })
})


describe('NotificationInbox: the card follows its item', () => {
  const approvalItem = (id: string): AttentionItem => ({ id: `approval:${id}`, slot: 's1', kind: 'approval', native: false,
    approval: { id, instance: `i-${id}`, slot: 's1', tool: 'shell', tool_input: `echo ${id}`, tool_purpose: `Run ${id}` } })
  let drop: (id: string) => void = () => {}
  function AttentionHarness({ extra = {} }: { extra?: Partial<NotificationInboxData> }) {
    const marks = useAppSelector(s => approvalMarks(s.notifications), shallowEqual)
    const slots = useAppSelector(s => s.dashboard.slots)
    const [attention, setAttention] = useState([approvalItem('one'), approvalItem('two')])
    drop = id => setAttention(a => a.filter(x => x.id !== id))
    const inbox: NotificationInboxData = {
      items: buildInboxItems({ attention, notes: [], marks, slots }),
      loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined, extras: new Map(), crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, settleNote: () => {}, settleFailed: {},
      ...extra,
    }
    return <InboxWithCard inbox={inbox} onOpenChat={() => {}} />
  }
  const mount = (extra?: Partial<NotificationInboxData>) => {
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <AttentionHarness extra={extra} />
    </MemoryRouter></Provider></QueryClientProvider>)
  }

  it('answering one of two approvals leaves the next one answerable', async () => {
    skipMotion()
    vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true } as never)
    mount()
    await act(async () => { fireEvent.click(within(card()).getByRole('button', { name: /^Approve/ })) })
    act(() => drop('approval:one'))
    await waitFor(() => expect(within(card()).getByText('echo two')).toBeInTheDocument())
    expect(within(card()).getByRole('button', { name: /^Approve/ })).toBeEnabled()
    expect(within(card()).queryByText('Recorded')).toBeNull()
  })

  it('an approval answered elsewhere closes its card: a press meant for it never meets the next one', async () => {
    skipMotion()
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true } as never)
    mount()
    expect(within(card()).getByText('echo one')).toBeInTheDocument()
    act(() => drop('approval:one'))
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-card')).toBeNull())
    await waitFor(() => expect(toggles()).toHaveLength(1))
    expect(decide).not.toHaveBeenCalled()
  })

  it("opening a second chat's choice shows that chat's own choices", () => {
    const choice = (key: string, labels: string[]): AttentionItem => ({ id: `options:${key}:t:${labels.join('')}`, slot: key, kind: 'question',
      question: { slot: key, followUp: true, questions: [{ question: '', options: labels.map(label => ({ label })) }] } })
    const store = createTestStore({ dashboard: { slots: [slot('s1'), slot('s2')] } } as never)
    const items = buildInboxItems({ attention: [choice('s1', ['Red', 'Blue']), choice('s2', ['Ship', 'Hold'])], notes: [], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [] })
    const inbox: NotificationInboxData = { items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined,
      extras: new Map(), crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, settleNote: () => {}, settleFailed: {} }
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={inbox} onOpenChat={() => {}} /></MemoryRouter></Provider></QueryClientProvider>)
    expect(within(card()).getByRole('button', { name: /Red/ })).toBeInTheDocument()
    fireEvent.click(toggles()[1])
    expect(within(card()).getByRole('button', { name: /Ship/ })).toBeInTheDocument()
    expect(within(card()).queryByRole('button', { name: /Red/ })).toBeNull()
  })

  it("a step's title is the start of its call, which stands whole in the box below", () => {
    const call = `js ${'step()\n'.repeat(60)}last()`
    const step = (choicesOnly: boolean): AttentionItem => ({ id: `question:s1:${choicesOnly}`, slot: 's1', kind: 'question',
      question: { slot: 's1', ask_id: 'q1', questions: [{ question: call, options: [{ label: 'Allow' }, { label: 'Deny' }], choicesOnly }] } })
    for (const [choicesOnly, cut] of [[true, 'line-clamp-2'], [false, 'overflow-y-auto']] as const) {
      const items = buildInboxItems({ attention: [step(choicesOnly)], notes: [], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [] })
      const inbox: NotificationInboxData = { items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined,
        extras: new Map(), crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, settleNote: () => {}, settleFailed: {} }
      const { unmount } = render(<QueryClientProvider client={new QueryClient()}><Provider store={createTestStore({ dashboard: { slots: [slot('s1')] } } as never)}><MemoryRouter>
        <InboxWithCard inbox={inbox} onOpenChat={() => {}} /></MemoryRouter></Provider></QueryClientProvider>)
      expect(within(card()).getByRole('heading', { level: 3 })).toHaveClass(cut)
      if (choicesOnly) expect(within(card()).getByTestId('step-script-text').textContent).toBe(call)
      unmount()
    }
  })

  it("keeps a coordinator approval's buttons out of the card's sticky foot", () => {
    mount()
    expect(card().querySelector('[data-answer-actions]')).toBeNull()
    expect(within(card()).getByRole('button', { name: /^Approve/ })).toBeInTheDocument()
  })

  it('a failed brief read says so in the card and the answer still works', () => {
    mount({ extrasFailed: true })
    expect(within(card()).getByText("Couldn't load this item's background. You can still answer it.")).toBeInTheDocument()
    expect(within(card()).getByRole('button', { name: /^Approve/ })).toBeEnabled()
  })
})

describe('NotificationInbox: what a waiting note shows', () => {
  const urls = () => {
    const opened: string[] = []
    return { opened, onOpenUrl: (url: string) => { opened.push(url) } }
  }

  it("leads with the note's own first action, keeps the rest in one menu, and keeps the links in its body", async () => {
    const { opened, onOpenUrl } = urls()
    setup([{ ...NOTE, body: 'See [the docs](https://example.com/docs).', actions: [
      { id: 'one', label: 'Allow this rule', url: '/schedule?allow=1' },
      { id: 'two', label: 'Review in job', url: '/schedule?job=j1' },
      { id: 'bad', label: 'Elsewhere', url: 'https://example.com' },
    ] } as Notification], { onOpenUrl })
    expect(within(card()).getByRole('link', { name: 'the docs' })).toHaveAttribute('href', 'https://example.com/docs')
    expect(within(card()).queryByRole('button', { name: 'Elsewhere' })).toBeNull()
    // Two buttons at most: past that, the rest wait behind More actions.
    const actions = card().querySelector('[data-answer-actions]') as HTMLElement
    expect(within(actions).getAllByRole('button').map(b => b.textContent)).toEqual(['Allow this rule', 'More actions'])
    fireEvent.click(within(actions).getByRole('button', { name: 'Allow this rule' }))
    fireEvent.pointerDown(within(actions).getByRole('button', { name: 'More actions' }), { button: 0, pointerType: 'mouse' })
    const menu = await screen.findByRole('menu')
    expect(within(menu).getAllByRole('menuitem').map(i => i.textContent)).toEqual(['Review in job', 'Mark read'])
    expect(actions).toHaveTextContent('Nothing is cancelled, and the work still waits for you.')
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Review in job' }))
    expect(opened).toEqual(['/schedule?allow=1', '/schedule?job=j1'])
  })

  it("keeps a note's own link beside an action that leads elsewhere, and once when they are the same", () => {
    const { opened, onOpenUrl } = urls()
    const buttons = () => within(card().querySelector('[data-answer-actions]') as HTMLElement).getAllByRole('button')
    const action = { id: 'one', label: 'Review', url: '/apps/mochi/review' }
    setup([{ ...NOTE, slot: undefined, url: '/apps/mochi', actions: [action] } as Notification], { onOpenUrl })
    fireEvent.pointerDown(buttons()[1], { button: 0, pointerType: 'mouse' })
    fireEvent.click(within(screen.getByRole('menu')).getAllByRole('menuitem')[0])
    expect(opened).toEqual(['/apps/mochi'])
    cleanup()
    setup([{ ...NOTE, slot: undefined, url: action.url, actions: [action] } as Notification], { onOpenUrl })
    expect(buttons().map(b => b.textContent)).toEqual(['Review', 'Mark read'])
  })

  it('leads to the Slack thread of a note that has no chat here', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    setup([{ ...NOTE, slot: undefined, slack_link: 'https://team.slack.com/archives/C1/p1' } as Notification])
    fireEvent.click(within(card()).getByRole('button', { name: 'Open in Slack' }))
    expect(open).toHaveBeenCalledWith('https://team.slack.com/archives/C1/p1', '_blank', 'noopener,noreferrer')
    open.mockRestore()
  })

  it("a one-time reminder leads with Done, and its header keeps the way to its chat", () => {
    const settled: string[] = []
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    const note = { ...NOTE, kind: 'cron', channel: 'system.cron', one_shot: true } as Notification
    const items = buildInboxItems({ attention: [], notes: [note], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [slot('s1')] })
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={{ items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined,
        extras: new Map([[items[0].id, { ackable: true }]]), crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false,
        settleNote: n => { settled.push(n.ts) }, settleFailed: {} } as unknown as NotificationInboxData} />
    </MemoryRouter></Provider></QueryClientProvider>)
    const actions = card().querySelector('[data-answer-actions]') as HTMLElement
    expect(within(actions).getAllByRole('button').map(b => b.textContent)).toEqual(['Done'])
    expect(actions).not.toHaveTextContent('still waits for you')
    expect(within(card()).getByRole('button', { name: /Open chat/ })).toBeInTheDocument()
    fireEvent.click(within(actions).getByRole('button', { name: 'Done' }))
    expect(settled).toEqual([NOTE.ts])
  })

  it('marks with an arrow each button that leaves the bell, and not the one that only takes the note off the list', () => {
    setup([NOTE])
    const actions = card().querySelector('[data-answer-actions]') as HTMLElement
    const arrow = (name: string) => within(actions).getByRole('button', { name }).querySelector('svg')
    expect(arrow('Open chat')).not.toBeNull()
    expect(arrow('Mark read')).toBeNull()
    // Filled is for a button that acts here: neither of these does what the note asks.
    expect(actions.querySelector('.bg-accent')).toBeNull()
  })

  it.each([
    ['a paused task run', { kind: 'taskrunner', task_id: 't1', run_paused: true }, '/projects?applied=t1'],
    ['a task run paused on one step', { kind: 'taskrunner', task_id: 't1', run_paused: true, task_index: 2 }, '/projects?applied=t1&step=2'],
    ['a scheduled job', { kind: 'cron', job_id: 'j1' }, '/schedule'],
  ])('leads %s that names no link and no chat to its page', (_what, extra, url) => {
    const note = { ...NOTE, slot: undefined, ...extra } as Notification
    expect(noteLinks(note)).toEqual([])
    expect(notePageLink(note)?.url).toBe(url)
    const { opened, onOpenUrl } = urls()
    setup([note], { onOpenUrl })
    fireEvent.click(within(card().querySelector('[data-answer-actions]') as HTMLElement).getAllByRole('button')[0])
    expect(opened).toEqual([url])
  })
})

describe('NotificationInbox: Mark read on a waiting note', () => {
  it('leads with the note\'s own text, above what led to it, and draws no empty button bar', () => {
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    // No chat, link or page of its own: until it may be marked read, nothing answers it.
    const items = buildInboxItems({ attention: [], notes: [{ ...NOTE, slot: undefined }], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [] })
    const context = { request: { text: 'Cut the release', truncated: false }, last_reply: { text: 'The release is cut', truncated: false } }
    const view = (ackable: boolean) => <QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={{
        items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined,
        extras: new Map([[items[0].id, { context, ...(ackable ? { ackable } : {}) }]]), crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false,
        settleNote: () => {}, settleFailed: {},
      }} />
    </MemoryRouter></Provider></QueryClientProvider>
    const { rerender } = render(view(false))
    const body = within(card()).getByTestId('notification-inbox-note-body')
    expect(body).toHaveTextContent('Which branch?')
    expect(body.compareDocumentPosition(within(card()).getByText('The release is cut')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(card().querySelector('[data-answer-actions]')).toBeNull()
    rerender(view(true))
    expect(within(card()).getByRole('button', { name: 'Mark read' })).toBeInTheDocument()
  })

  it('says beside the button that the work still waits, but not for a notice this tab made', () => {
    setup([NOTE])
    const foot = () => card().querySelector('[data-answer-actions]') as HTMLElement
    expect(foot()).toHaveTextContent('Mark read: only takes this notice off the list. Nothing is cancelled, and the work still waits for you.')
    cleanup()
    setup([{ ...NOTE, _local: true } as Notification])
    expect(within(foot()).getByRole('button', { name: 'Mark read' })).toBeInTheDocument()
    expect(foot()).not.toHaveTextContent('still waits for you')
  })

  it.each([
    ['the result of a recurring job', { kind: 'cron', channel: 'system.cron', job_id: 'j1', result_ts: 1790000000 }, ['Open chat', 'Acknowledge']],
    ['a finished task run', { kind: 'taskrunner', task_id: 't1', slot: undefined }, ['Open', 'Mark read']],
  ])('does not say the work still waits under %s: it is over', (_name, over, buttons) => {
    setup([{ ...NOTE, ...over } as Notification])
    const foot = card().querySelector('[data-answer-actions]') as HTMLElement
    expect(within(foot).getAllByRole('button').map(b => b.textContent)).toEqual(buttons)
    expect(foot).not.toHaveTextContent('still waits for you')
  })

  it('a paused task run is continued at its step, and still waits when its note is only read', () => {
    const opened: string[] = []
    setup([{ ...NOTE, kind: 'taskrunner', task_id: 't1', run_paused: true, task_index: 2, slot: undefined } as Notification], { onOpenUrl: url => { opened.push(url) } })
    const foot = card().querySelector('[data-answer-actions]') as HTMLElement
    expect(foot).toHaveTextContent('still waits for you')
    fireEvent.click(within(foot).getByRole('button', { name: 'Continue in Task Runner' }))
    expect(opened).toEqual(['/projects?applied=t1&step=2'])
  })

  it("an app's own one_shot is no reminder: its note is marked read, never removed", () => {
    setup([{ ...NOTE, channel: 'mochi.alerts', source: 'app:mochi', one_shot: true } as Notification])
    const foot = card().querySelector('[data-answer-actions]') as HTMLElement
    expect(within(foot).queryByRole('button', { name: 'Done' })).toBeNull()
    expect(within(foot).getByRole('button', { name: 'Mark read' })).toBeInTheDocument()
  })

  it.each([
    ['a one-time reminder, which Done alone answers', { channel: 'system.cron', one_shot: true }, 'alert'],
    ['a note with Open chat', {}, 'status'],
    ['a notice this tab made, which needs no read', { _local: true }, null],
  ])('a failed read is as loud as what it takes away: %s', (_name, over, role) => {
    const note = { ...NOTE, ...over } as Notification
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    const items = buildInboxItems({ attention: [], notes: [note], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [slot('s1')] })
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard onOpenChat={() => {}} inbox={{ items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined,
        extras: new Map(), crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: true, settleNote: () => {}, settleFailed: {} }} />
    </MemoryRouter></Provider></QueryClientProvider>)
    const said = within(card()).queryByText(/Couldn't check whether you can take this off the list/)
    expect(said?.closest('[role="alert"], [role="status"]')?.getAttribute('role') ?? null).toBe(role)
  })

  it('is offered only once the gateway says this caller may mark it read, and a failed one says why', () => {
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    store.dispatch(addNotification(NOTE))
    const items = buildInboxItems({ attention: [], notes: [NOTE], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [slot('s1')] })
    const base: NotificationInboxData = { items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined,
      extras: new Map(), crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, settleNote: () => {}, settleFailed: {} }
    const view = (inbox: NotificationInboxData) => <QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={inbox} onOpenChat={() => {}} /></MemoryRouter></Provider></QueryClientProvider>
    // The gateway's read has not answered: unknown is not yes.
    const { rerender } = render(view(base))
    expect(within(card()).queryByRole('button', { name: 'Mark read' })).toBeNull()
    rerender(view({ ...base, extras: new Map([[items[0].id, { ackable: true }]]), settleFailed: { [NOTE.ts]: true } }))
    expect(within(card()).getByRole('button', { name: 'Mark read' })).toBeInTheDocument()
    // Named: by the time the refusal lands, the open card can be another item's.
    expect(screen.getByText("Couldn't take “Pick a branch” off the list. Try again.")).toBeInTheDocument()
  })

  it.each([[true, 1], [false, 0]])('says a failed one above the card that covers the list (narrow: %s)', (narrow, above) => {
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    const other = { ...NOTE, ts: '1700000050.5', title: 'Name the release' } as Notification
    const items = buildInboxItems({ attention: [], notes: [other, NOTE], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [slot('s1')] })
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard narrow={narrow} inbox={{ items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined, extras: new Map(), crewGaps: [], restoredQuestionNotices: [],
        dismissRestoredQuestionNotice: () => {}, extrasFailed: false, settleNote: () => {}, settleFailed: { [NOTE.ts]: true } } as unknown as NotificationInboxData} />
    </MemoryRouter></Provider></QueryClientProvider>)
    if (!screen.queryByTestId('notification-inbox-card')) fireEvent.click(toggles()[0])
    expect(within(card()).getByRole('heading', { name: 'Name the release' })).toBeInTheDocument()
    expect(within(card()).queryAllByText("Couldn't take “Pick a branch” off the list. Try again.")).toHaveLength(above)
  })

  it("names a gateway note in the failed notice by the title its row shows, not the stored English one", () => {
    const store = createTestStore({ dashboard: { slots: [] } } as never)
    const note = { ...NOTE, slot: undefined, title: 'Stored English title', i18n: { id: 'mcp_share_paused', params: { names: 'jira' } } } as Notification
    const shown = noteText(note).title
    const items = buildInboxItems({ attention: [], notes: [note], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [] })
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={{ items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined, extras: new Map(), crewGaps: [], restoredQuestionNotices: [],
        dismissRestoredQuestionNotice: () => {}, extrasFailed: false, settleNote: () => {}, settleFailed: { [note.ts]: true } }} />
    </MemoryRouter></Provider></QueryClientProvider>)
    expect(shown).not.toBe(note.title)
    expect(screen.getByText(`Couldn't take “${shown}” off the list. Try again.`)).toBeInTheDocument()
  })
})

describe('NotificationInbox: a restored-answer notice', () => {
  const notices = [{ id: 'n1', slot: 's1', question: 'Which scope?' }]
  const mountWith = (onOpenChat: (slot: string) => void, dismiss: (id: string) => void) => {
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    store.dispatch(addNotification(NOTE))
    const items = buildInboxItems({ attention: [], notes: [NOTE], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [slot('s1')] })
    const inbox = { items, loading: false, stale: false, onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined,
      extras: new Map(), crewGaps: [], restoredQuestionNotices: notices, dismissRestoredQuestionNotice: dismiss, extrasFailed: false, settleNote: () => {}, settleFailed: {} } as unknown as NotificationInboxData
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={inbox} onOpenChat={onOpenChat} /></MemoryRouter></Provider></QueryClientProvider>)
  }

  // The notice's own way to its chat, outside the open card.
  const noticeLink = () => screen.getAllByRole('button', { name: /Open chat/ }).find(b => !card().contains(b))!

  it("opens its session through the bell's guarded exit, not a bare link", () => {
    const onOpenChat = vi.fn()
    const dismiss = vi.fn()
    mountWith(onOpenChat, dismiss)
    expect(screen.queryByRole('link')).toBeNull()
    fireEvent.click(noticeLink())
    expect(onOpenChat).toHaveBeenCalledWith('s1')
    expect(dismiss).toHaveBeenCalledWith('n1')
  })

  it('sits above the list, so the list owns only its items', () => {
    mountWith(() => {}, () => {})
    const notice = noticeLink()
    expect(list().contains(notice)).toBe(false)
    for (const child of Array.from(list().children)) expect(child.querySelector('[role="listitem"]') ?? child).toHaveAttribute('role', 'listitem')
  })
})
