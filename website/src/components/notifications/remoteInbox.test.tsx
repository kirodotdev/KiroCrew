/**
 * What waits on the person on their connected crews, in this bell: each crew's own inbox
 * is read through the hub, listed with this gateway's, named by its crew, and answered
 * there by routes this page builds. Real hook, list and card; only the wire is faked.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import '../../i18n/all'
import { MC_NOTIFICATION_EVENT } from '../../hooks/notificationEvent'
import { sseConnected, sseSlots, sseSlotsPartial } from '../../store/dashboardSlice'
import { relayPaneClosed, relayPaneOpened } from '../../store/instancesSlice'
import { selectUnacknowledgedNotificationCount } from '../../surfaces/builtins'
import { createTestStore } from '../../test/helpers'
import type { ChatSlot } from '../../types'
import { InboxWithCard } from './InboxWithCard.testHarness'
import { isSegment, remoteItem } from './remoteInboxModel'
import * as nativeNotify from '../../lib/nativeNotify'
import { NOTIFICATION_DND_KEY } from '../../hooks/useNotificationDnd'
import { forgetRelayInbox, REMOTE_INBOX_MS, remoteDrafts, remoteInboxKey } from './useRemoteInbox'
import { useNotificationInbox } from './useNotificationInbox'
import fixture from '../../../../test/fixtures/notification_inbox_response.json'

const CREW = { id: 'c1', name: 'Build box' }
const base = { ts: 1_700_000_000, chat_title: 'Deploy chat', context: {}, brief: {} }
const NATIVE = {
  ...base, id: 'native:s 1:r1:m1', dismiss_id: 'native:s1:r1:m1', kind: 'approval', slot: 's1', open: 's1', title: 'Run shell command', summary: 'ls', request_id: 'r1', request_mid: 'm1',
  payload: { origin: 'native', approval: { tool: 'Run shell command', tool_input: 'ls -la', tool_purpose: 'List the build output' } },
  answer: [{ action: 'approve', method: 'POST', path: '/api/evil' }],
}
const COORDINATOR = {
  ...base, id: 'approval:cron:sweep:i1', dismiss_id: 'approval:cron:sweep:i1', kind: 'approval', slot: 's1', open: 's1', title: 'shell', summary: '', approval_id: 'cron:sweep', instance: 'i1',
  payload: { origin: 'coordinator', approval: { id: 'cron:sweep', tool: 'shell', tool_input: 'rm -r cache', tool_purpose: '' } }, answer: [{ action: 'approve' }],
}
const ASK = {
  ...base, id: 'question:s1:q1', dismiss_id: 'question:s1:q1', kind: 'question', slot: 's1', open: 's1', ask_id: 'q1', title: 'Which scope?', summary: '',
  payload: { questions: [{ question: 'Which scope?', options: [{ label: 'Backend' }, { label: 'Frontend' }] }] }, answer: [{ action: 'answer' }],
}
const CHOICE = {
  ...base, id: 'options:s1:170.5', dismiss_id: 'options:s1:170.5', kind: 'choice', slot: 's1', open: 's1', options_ts: '170.5', title: 'Deploy chat', summary: 'Rerun or leave it?',
  brief: { reply: { text: 'The build failed. Rerun or leave it?' } }, payload: { options: ['Rerun', 'Leave it', '/deploy'] }, answer: null,
}
const LEDGER = {
  ...base, id: 'ledger-ask:s1:it_1:2026', dismiss_id: 'ledger-ask:s1:it_1:2026', kind: 'question', slot: 's1', open: 's1', options_ts: '170.5', title: 'Monday or Friday?', summary: 'Release notes', member: { slug: 'mate', name: 'Mate' },
  payload: { questions: [{ question: 'Monday or Friday?', options: [{ label: 'Monday' }, { label: 'Friday' }] }], work_item: { item_id: 'it_1', title: 'Release notes' } }, answer: null,
}
const note = (more: object, answer: unknown) => ({ ...base, id: 'note:9.1', kind: 'note', slot: '', open: '', note_ts: '9.1', title: 'Standup', summary: 'now', payload: { note: { kind: 'cron', title: 'Standup', body: 'now', ...more } }, answer })
const CHAT_ONLY = { ...base, id: 'chat:s1', dismiss_id: 'chat:s1@5', kind: 'question', slot: 's1', open: 's1', title: 'Deploy chat', summary: '', payload: {}, answer: null }

/** A conductor's one item, for workers that wait on requests *ids*. */
const conductor = (ids: string[], more: object = {}) => ({
  ...base, id: 'crew-approval:lead', dismiss_id: 'crew-approval:lead', dismiss_ids: ids, crew_count: ids.length, kind: 'approval', slot: 'lead', open: 'lead', title: 'Release', summary: '', payload: {}, answer: null, ...more,
})

configure({ asyncUtilTimeout: 5000 })

let items: unknown[] = []
let post: ReturnType<typeof vi.spyOn>
let del: ReturnType<typeof vi.spyOn>
let dnd: ReturnType<typeof vi.spyOn>
const openCrew = vi.fn()

function Harness() {
  return <InboxWithCard inbox={useNotificationInbox()} onOpenCrewChat={openCrew} />
}

function setup({ dashboard = {}, slots = [] as ChatSlot[], state = 'connected', crew = {} } = {}) {
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { smart_notification: true, ...dashboard } } as never)
  vi.spyOn(api, 'listInstances').mockResolvedValue({ instances: [{ ...CREW, ...crew, was_connected: true, status: { state } }] } as never)
  const store = createTestStore()
  store.dispatch(sseConnected()); store.dispatch(sseSlotsPartial(false)); store.dispatch(sseSlots(slots))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><Provider store={store}><MemoryRouter><Harness /></MemoryRouter></Provider></QueryClientProvider>)
  return { store, client, reread: () => act(async () => { await client.invalidateQueries({ queryKey: remoteInboxKey(CREW.id) }) }) }
}
const listed = () => document.querySelectorAll('[data-inbox-item]:not([data-inbox-leaving])')
const card = () => within(screen.getByTestId('notification-inbox-card'))
const read = vi.fn(async () => ({ enabled: true, items }) as unknown)

beforeEach(() => {
  vi.restoreAllMocks()
  vi.resetAllMocks()
  items = []
  openCrew.mockReset()
  read.mockReset().mockImplementation(async () => ({ enabled: true, items }))
  vi.spyOn(api, 'notificationInbox').mockResolvedValue({ enabled: true, items: [] })
  vi.spyOn(api, 'pendingQuestions').mockResolvedValue(Object.assign([], { resolved: {} }) as never)
  vi.spyOn(api, 'approvals').mockResolvedValue([])
  vi.spyOn(api, 'crewPeerInbox').mockImplementation(read as never)
  dnd = vi.spyOn(api, 'notificationDnd').mockResolvedValue({ until: null, manual: false } as never)
  post = vi.spyOn(api, 'crewPeerPost').mockResolvedValue({ ok: true } as never)
  del = vi.spyOn(api, 'crewPeerDelete').mockResolvedValue({ ok: true } as never)
})
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); localStorage.clear() })

/** End the undo window at once: a page that goes away sends the removal it still holds. */
const sendNow = () => act(async () => { window.dispatchEvent(new Event('pagehide')) })

describe('the list', () => {
  it("names the crew, sorts its waits among this gateway's own and counts them", async () => {
    items = [NATIVE, LEDGER]
    const { store } = setup({ slots: [{ key: 'own', title: 'Here', messages: 1, running: false, needs_full_chat: true, last_activity_ts: '1600000000' } as never] })
    await waitFor(() => expect(listed()).toHaveLength(3))
    expect([...listed()].map(row => row.getAttribute('data-inbox-item'))).toEqual(['full-chat:own', 'crew:c1:native:s1:r1:m1', 'crew:c1:ledger-ask:s1:it_1:2026'])
    expect(screen.getAllByTestId('notification-inbox-crew').map(el => el.textContent)).toEqual(expect.arrayContaining(['Build box', 'Build box · Mate']))
    expect(screen.getByTestId('notification-inbox-count')).toHaveTextContent('3')
    // The tab title and rail count them too.
    expect(selectUnacknowledgedNotificationCount(store.getState(), { smartNotification: true })).toBe(2)
  })

  it.each([
    ['its switch is off', { dashboard: { smart_notification_remote_crews: false } }],
    ['Smart notification is off', { dashboard: { smart_notification: false } }],
    ['the crew is not connected', { state: 'error' }],
    ['the crew serves turns and no dashboard', { crew: { connection_method: 'ssm', provisioner_id: 'microvm' } }],
  ])('reads no crew while %s', async (_why, given) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    items = [NATIVE]
    setup(given)
    await screen.findByTestId('notification-inbox-empty')
    await act(() => vi.advanceTimersByTimeAsync(REMOTE_INBOX_MS))
    expect(read).not.toHaveBeenCalled()
  })

  it.each([
    ['off', async () => ({ enabled: false, items: [] }), 'Smart notification is off on Build box, so what waits on you there isn\'t listed here.'],
    ['old', async () => { throw new ApiError(502, 'x', JSON.stringify({ code: 'proxy_content_type_refused' })) }, 'Build box needs an update before what waits on you there can be listed here.'],
    ['failed', async () => { throw new ApiError(500, 'x', '{}') }, 'Couldn\'t read what waits on you on Build box. Open that crew to check.'],
  ])('says why a connected crew is missing: %s', async (why, answer, line) => {
    read.mockImplementation(answer as never)
    setup()
    expect(await screen.findByTestId('notification-inbox-crew-gap')).toHaveTextContent(line)
    // Only a failure is an error to hand to the agent.
    expect(screen.queryAllByRole('button', { name: 'Ask the agent' })).toHaveLength(why === 'failed' ? 1 : 0)
  })

  it('takes items off by the crew\'s own ids and leaves one an older crew cannot take off', async () => {
    items = [NATIVE, note({}, [{ action: 'ack' }]), { ...ASK, dismiss_id: undefined }]
    setup()
    await waitFor(() => expect(listed()).toHaveLength(3))
    expect(screen.getAllByTestId('notification-inbox-dismiss')).toHaveLength(2)
    fireEvent.click(screen.getByRole('button', { name: 'Remove all from list' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remove 2? Chats still wait' }))
    await sendNow()
    await waitFor(() => expect(listed()).toHaveLength(1))
    expect(post).toHaveBeenCalledWith('c1', 'api/notifications/inbox/dismiss', { ids: ['native:s1:r1:m1'] })
    expect(del).toHaveBeenCalledWith('c1', 'api/notifications', { ts: '9.1' })
  })

  it('gives a removed item back on Undo, and tells the crew nothing', async () => {
    items = [NATIVE, ASK]
    setup()
    await waitFor(() => expect(listed()).toHaveLength(2))
    fireEvent.click(screen.getAllByTestId('notification-inbox-dismiss')[0])
    await waitFor(() => expect(listed()).toHaveLength(1))
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(listed()).toHaveLength(2))
    await sendNow()
    expect(post).not.toHaveBeenCalled()
  })

  it('keeps the wait a full crew had no room for, and says why', async () => {
    items = [NATIVE, ASK]
    post.mockResolvedValue({ ok: true, dismissed: ['native:s1:r1:m1'], refused: 1 } as never)
    setup()
    await waitFor(() => expect(listed()).toHaveLength(2))
    fireEvent.click(screen.getByRole('button', { name: 'Remove all from list' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remove 2? Chats still wait' }))
    await sendNow()
    expect(await screen.findByText(/^Some items are still here/)).toBeInTheDocument()
    expect(listed()).toHaveLength(1)
  })
})

describe('an answer goes to the crew', () => {
  const chat = (body: object) => ['c1', 'api/chat?ws=1', body]
  it.each<[string, unknown, string[], unknown[]]>([
    ['a native approval', NATIVE, ['Approve once'], ['c1', 'api/chat/slots/s1/approve', { action: 'approved', origin: 'native', request_id: 'r1', request_mid: 'm1' }]],
    ['a native rejection', NATIVE, ['Reject once'], ['c1', 'api/chat/slots/s1/approve', { action: 'rejected_once', origin: 'native', request_id: 'r1', request_mid: 'm1' }]],
    ['a job\'s approval', COORDINATOR, ['Approve once'], ['c1', 'api/approvals/cron%3Asweep/approve?origin=coordinator&slot=s1&instance=i1', {}]],
    ['a question', ASK, ['Frontend', 'Send answer'], ['c1', 'api/ask-question/q1/answer', { answers: { 'Which scope?': 'Frontend' } }]],
    ['a choice', CHOICE, ['Leave it', 'Send answer'], chat({ message: 'Leave it', slot: 's1', answers: '170.5' })],
    ['a card that blocks no call', { ...ASK, ask_id: undefined, card_id: 'k1' }, ['Backend', 'Send answer'], chat({ message: 'Which scope?: Backend', slot: 's1', answers: 'k1' })],
    ['a recorded question', LEDGER, ['Friday', 'Send answer'], chat({ message: 'About "Release notes" (it_1): Friday', slot: 's1', answers: '170.5' })],
    ['a notice', note({}, [{ action: 'ack' }]), ['Mark read'], ['c1', 'api/notifications/ack', { ts: '9.1' }]],
    ['a job\'s result', note({ job_id: 'j1' }, [{ action: 'acknowledge' }, { action: 'ack' }]), ['Acknowledge'], ['c1', 'api/crons/j1/ack', { summary: 'now', ts: '9.1' }]],
  ])('%s', async (_what, item, presses, sent) => {
    items = [item]
    setup()
    await screen.findByTestId('notification-inbox-card')
    for (const name of presses) fireEvent.click(card().getByRole('button', { name }))
    await waitFor(() => expect(post).toHaveBeenCalledWith(...sent))
    // Gone at once, though the crew's next list may still name it.
    await waitFor(() => expect(listed()).toHaveLength(0))
  })

  it.each([['beside the buttons', NATIVE.answer], ['where only its chat answers', null]])('says that the safety check flagged a call %s, and only then', async (_, answer) => {
    const { payload } = NATIVE
    items = [{ ...NATIVE, answer, payload: { ...payload, approval: { ...payload.approval, safety_flagged: '1' } } }]
    setup()
    await screen.findByTestId('notification-inbox-card')
    expect(card().getByTestId('safety-flag')).toHaveTextContent("Kiro's safety check flagged this step.")
    cleanup()
    items = [NATIVE]
    setup()
    await screen.findByTestId('notification-inbox-card')
    expect(card().queryByTestId('safety-flag')).toBeNull()
  })

  it('takes a recorded question off the crew\'s list once its chat has the answer', async () => {
    items = [LEDGER]
    setup()
    await screen.findByTestId('notification-inbox-card')
    fireEvent.click(card().getByRole('button', { name: 'Friday' }))
    fireEvent.click(card().getByRole('button', { name: 'Send answer' }))
    await waitFor(() => expect(post).toHaveBeenLastCalledWith('c1', 'api/notifications/inbox/dismiss', { ids: ['ledger-ask:s1:it_1:2026', 'options:s1:170.5'] }))
  })

  it('a reminder\'s Done removes it there', async () => {
    items = [note({}, [{ action: 'dismiss' }])]
    setup()
    await screen.findByTestId('notification-inbox-card')
    fireEvent.click(card().getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(del).toHaveBeenCalledWith('c1', 'api/notifications', { ts: '9.1' }))
  })

  it('keeps the pick and says so when the crew may not have got it', async () => {
    items = [ASK]
    post.mockRejectedValue(new TypeError('Failed to fetch'))
    setup()
    await screen.findByTestId('notification-inbox-card')
    fireEvent.click(card().getByRole('button', { name: 'Frontend' }))
    fireEvent.click(card().getByRole('button', { name: 'Send answer' }))
    expect(await screen.findByText(/Couldn't confirm that Build box got your answer/)).toBeInTheDocument()
    expect(card().getByRole('button', { name: 'Frontend' })).toHaveAttribute('aria-pressed', 'true')
    expect(card().getByRole('button', { name: 'Send answer' })).toBeEnabled()
  })

  it.each<[string, unknown, string[], unknown]>([
    ['a message Stop met first', CHOICE, ['Rerun', 'Send answer'], { ok: true, stopped: true }],
    ['an acknowledgement the crew refused', note({ job_id: 'j1' }, [{ action: 'acknowledge' }]), ['Acknowledge'], { ok: false, code: 'busy' }],
  ])('keeps the item when a 200 says it was not taken: %s', async (_what, item, presses, reply) => {
    items = [item]
    post.mockResolvedValue(reply as never)
    setup()
    await screen.findByTestId('notification-inbox-card')
    for (const name of presses) fireEvent.click(card().getByRole('button', { name }))
    expect(await screen.findByText(/Couldn't confirm that Build box got your answer/)).toBeInTheDocument()
    expect(listed()).toHaveLength(1)
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('mutes the kind of a note on its own crew, and says where it is turned back on', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date('2026-12-30T12:00:00Z') })
    items = [note({ channel: 'files.signin', repeats: 3, repeated_at: '2026-12-30T11:55:00.000Z' }, [{ action: 'ack' }])]
    setup()
    await screen.findByTestId('notification-inbox-card')
    expect(card().getByText(/3 times · 5m ago/)).toBeInTheDocument()
    fireEvent.click(card().getByRole('button', { name: "Don't remind me about this", description: 'Turns off every notification of this kind on Build box, like “Standup”. Its Settings list it as files.signin.' }))
    await waitFor(() => expect(post).toHaveBeenCalledWith('c1', 'api/notifications/mute', { ts: '9.1' }))
    expect(await screen.findByTestId('note-kind-muted')).toHaveTextContent("You won't get notifications like “Standup” from Build box again. Turn them back on in Build box's own Settings > Notifications, under files.signin.")
    await waitFor(() => expect(listed()).toHaveLength(0))
  })

  it('counts a note another crew said again past its hour, which has no time of a repeat', async () => {
    items = [note({ channel: 'files.signin', repeats: 4 }, [{ action: 'ack' }])]
    setup()
    await screen.findByTestId('notification-inbox-card')
    expect(card().getByText(/4 times · /)).toBeInTheDocument()
  })

  it.each([
    ['a crew from before this', new ApiError(502, 'x', '{"code":"proxy_content_type_refused"}'), /Build box needs an update/, true],
    ['a write that failed', new ApiError(500, '{"code":"persist_failed"}', ''), /Couldn't turn off this kind of reminder/, false],
  ])('keeps the note when its kind was not muted: %s', async (_what, error, says, off) => {
    items = [note({ channel: 'files.signin' }, [{ action: 'ack' }])]
    post.mockRejectedValue(error)
    setup()
    await screen.findByTestId('notification-inbox-card')
    fireEvent.click(card().getByTestId('mute-note-kind'))
    expect(await screen.findByText(says)).toBeInTheDocument()
    expect((card().getByTestId('mute-note-kind') as HTMLButtonElement).disabled).toBe(off)
    expect(listed()).toHaveLength(1)
  })

  it.each([
    ['offers choices', { channel: 'system.agent', offers_choices: true }, [{ action: 'ack' }]],
    ['names no kind', {}, [{ action: 'ack' }]],
    ['is not the viewer\'s to answer', { channel: 'files.signin' }, null],
  ])('offers no mute on a note that %s', async (_what, more, answer) => {
    items = [note(more, answer)]
    setup()
    await screen.findByTestId('notification-inbox-card')
    expect(screen.queryByTestId('mute-note-kind')).toBeNull()
  })

  it('marks the note read when its job is gone', async () => {
    items = [note({ job_id: 'j1' }, [{ action: 'acknowledge' }])]
    post.mockResolvedValueOnce({ ok: false, code: 'job_not_found' } as never)
    setup()
    await screen.findByTestId('notification-inbox-card')
    fireEvent.click(card().getByRole('button', { name: 'Acknowledge' }))
    await waitFor(() => expect(post).toHaveBeenLastCalledWith('c1', 'api/notifications/ack', { ts: '9.1' }))
    await waitFor(() => expect(listed()).toHaveLength(0))
  })

  it('says a wait answered elsewhere is over, as status', async () => {
    items = [CHOICE]
    post.mockRejectedValue(new ApiError(409, 'over', JSON.stringify({ code: 'wait_over' })))
    setup()
    await screen.findByTestId('notification-inbox-card')
    expect(card().queryByRole('button', { name: '/deploy' })).toBeNull()
    fireEvent.click(card().getByRole('button', { name: 'Rerun' }))
    fireEvent.click(card().getByRole('button', { name: 'Send answer' }))
    await waitFor(() => expect(card().queryByRole('button', { name: 'Send answer' })).toBeNull())
    expect(screen.queryByText(/Couldn't confirm/)).toBeNull()
  })

  it('opens the chat on its crew when only the chat answers', async () => {
    items = [CHAT_ONLY]
    setup()
    await screen.findByTestId('notification-inbox-card')
    fireEvent.click(card().getByRole('button', { name: 'Open chat' }))
    expect(openCrew).toHaveBeenCalledWith('c1', 's1')
  })
})

describe("a conductor's waiting workers on a crew", () => {
  it('are one item that counts them, says what was flagged and opens the conductor', async () => {
    items = [conductor(['native:w1:r1:m1', 'native:w2:r2:m2'], { safety_flagged: '1' })]
    setup()
    await screen.findByTestId('notification-inbox-card')
    expect(listed()).toHaveLength(1)
    expect(listed()[0]).toHaveTextContent('Crew members waiting for a tool decision: 2')
    expect(card().getByTestId('safety-flag')).toBeInTheDocument()
    expect(card().queryByRole('button', { name: 'Approve once' })).toBeNull()
    fireEvent.click(card().getByRole('button', { name: 'Open chat' }))
    expect(openCrew).toHaveBeenCalledWith('c1', 'lead')
  })

  it('ring again for a new request and not when one of them is answered', async () => {
    const rung = vi.fn()
    window.addEventListener(MC_NOTIFICATION_EVENT, rung)
    onTestFinished(() => window.removeEventListener(MC_NOTIFICATION_EVENT, rung))
    items = [conductor(['native:w1:r1:m1'])]
    const { reread } = setup()
    await waitFor(() => expect(listed()).toHaveLength(1))
    items = [conductor(['native:w1:r1:m1', 'native:w2:r2:m2'])]
    await reread()
    await waitFor(() => expect(listed()[0]).toHaveTextContent('decision: 2'))
    expect(rung).toHaveBeenCalledTimes(1)
    items = [conductor(['native:w2:r2:m2'])]
    await reread()
    await waitFor(() => expect(listed()[0]).toHaveTextContent('decision: 1'))
    expect(rung).toHaveBeenCalledTimes(1)
  })

  it('leave by the requests shown, and the next one lists the conductor again', async () => {
    items = [conductor(['native:w1:r1:m1', 'native:w2:r2:m2'])]
    post.mockImplementation((async (_id: string, _path: string, body: { ids: string[] }) => ({ ok: true, dismissed: body.ids, refused: 0 })) as never)
    const { reread } = setup()
    await waitFor(() => expect(listed()).toHaveLength(1))
    fireEvent.click(screen.getByTestId('notification-inbox-dismiss'))
    await sendNow()
    await waitFor(() => expect(post).toHaveBeenCalledWith('c1', 'api/notifications/inbox/dismiss', { ids: ['native:w1:r1:m1', 'native:w2:r2:m2'] }))
    await waitFor(() => expect(listed()).toHaveLength(0))
    // Never read without it in between.
    items = [conductor(['native:w1:r1:m1', 'native:w2:r2:m2', 'native:w3:r3:m3'])]
    await reread()
    await waitFor(() => expect(listed()).toHaveLength(1))
  })

  it('of an older crew stay an item per request, and a count that is none is ignored', async () => {
    const worker = (key: string) => ({ ...NATIVE, id: `native:${key}:r1:m1`, dismiss_id: `native:${key}:r1:m1`, slot: key, open: 'lead', answer: null })
    items = [worker('w1'), worker('w2')]
    setup()
    await waitFor(() => expect(listed()).toHaveLength(2))
    for (const crew_count of ['2', 0, -1, 1.5, null]) expect(remoteItem(CREW, conductor(['a'], { crew_count }))?.remote.crewCount).toBeUndefined()
  })
})

describe('what a crew sends is not trusted', () => {
  it.each(['..', '.', 'a/b', 'a?b', 'a#b', 'a b', '', 'a%2e'])('an id the hub would refuse is no route: %j', id => {
    expect(isSegment(id)).toBe(false)
    expect(remoteItem(CREW, { ...ASK, ask_id: id })?.remote.answer ?? null).toBeNull()
    expect(remoteItem(CREW, { ...NATIVE, slot: id })?.remote.answer).toBeNull()
    expect(remoteItem(CREW, { ...COORDINATOR, approval_id: id })?.remote.answer).toBeNull()
  })

  it('sends back no text the proxy redacted', () => {
    const cut = 'Use [REDACTED: credential]'
    const ask = (question: string, label: string) => [{ question, options: [{ label }] }]
    const answer = (raw: object) => remoteItem(CREW, raw)?.remote.answer
    expect(answer({ ...ASK, payload: { questions: ask(cut, 'Yes') } })).toBeNull()
    expect(answer({ ...ASK, payload: { questions: ask('Which?', cut) } })).toBeNull()
    expect(answer({ ...LEDGER, payload: { ...LEDGER.payload, questions: ask('Which?', cut) } })).toBeNull()
    // The question's own text is not sent with a recorded question's answer.
    expect(answer({ ...LEDGER, payload: { ...LEDGER.payload, questions: ask(cut, 'Yes') } })).not.toBeNull()
    const choice = remoteItem(CREW, { ...CHOICE, payload: { options: ['Rerun', cut] } })!.remote
    expect(choice.questions[0].options.map(o => o.label)).toEqual(['Rerun'])
    expect(choice.chatOnlyOptions).toBe(1)
  })

  it('names the app that published a note, only where the gateway stamped it', async () => {
    items = [note({ channel: 'system.crew_api', source: 'crew-api:g1', crew_api_app: 'Tracker' }, [{ action: 'ack' }])]
    setup()
    expect(await screen.findAllByText('From Tracker')).not.toHaveLength(0)
    expect(remoteItem(CREW, note({ channel: 'x', source: 'x', crew_api_app: {} }, null))?.remote.note?.crew_api_app).toBe('')
  })

  it('leaves out a row it cannot read and draws no object as text', () => {
    for (const raw of [null, 3, 'x', [], {}, { id: 'a', kind: 'other' }]) expect(remoteItem(CREW, raw)).toBeNull()
    const odd = remoteItem(CREW, { id: 'a', kind: 'question', title: {}, payload: { questions: [{ question: {} }] } })
    expect(odd?.remote).toMatchObject({ title: '', questions: [], answer: null })
  })

  it('reads every item of the gateway\'s own contract fixture', () => {
    const read = fixture.items.map(raw => remoteItem(CREW, raw))
    expect(read.every(Boolean)).toBe(true)
    expect(read.filter(i => i!.remote.answer).length).toBeGreaterThanOrEqual(4)
  })
})

describe('a relay Crew loaded in this window', () => {
  const RELAY = { id: 'abcdefghij0123456789', name: 'Team Crew' }
  const relayRead = vi.fn(async () => ({ status: 200, body: { enabled: true, items } as unknown }))
  const answered = vi.fn(async (..._args: unknown[]) => ({ status: 200, body: { ok: true } as unknown }))
  const inbox = vi.fn((_id: string, method: string, path: string, body?: object) => method === 'GET' && path === 'api/notifications/inbox?whole=1' ? relayRead() : answered(method, path, body))
  const relaySetup = (bridge: object = { inbox }) => {
    ;(window as { relayCrewAPI?: unknown }).relayCrewAPI = { openPane: vi.fn(), onPaneEvent: () => () => {}, ...bridge }
    onTestFinished(() => { delete (window as { relayCrewAPI?: unknown }).relayCrewAPI })
    const own = setup({ state: 'disconnected' })
    act(() => { own.store.dispatch(relayPaneOpened(RELAY)) })
    return { ...own, rereadRelay: () => act(async () => { await own.client.invalidateQueries({ queryKey: remoteInboxKey(RELAY.id) }) }) }
  }

  it('is listed by its name and answered through the desktop app, never the proxy', async () => {
    items = [COORDINATOR]
    relaySetup()
    await waitFor(() => expect(listed()).toHaveLength(1))
    // The link brings its tab forward, not one chat, so it does not say "Open chat".
    expect(card().getByRole('button', { name: 'Open Team Crew' })).toBeInTheDocument()
    expect(card().queryByRole('button', { name: 'Open chat' })).toBeNull()
    fireEvent.click(card().getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(answered).toHaveBeenCalledWith('POST', 'api/approvals/cron%3Asweep/approve?origin=coordinator&slot=s1&instance=i1', {}))
    await waitFor(() => expect(listed()).toHaveLength(0))
    expect(post).not.toHaveBeenCalled()
    expect(read).not.toHaveBeenCalled()
  })

  it.each([[503, 'proxy_peer_not_connected'], [409, 'session_loading']])('a read that failed with %i %s says so and is tried again', async (status, code) => {
    items = [ASK]
    relayRead.mockResolvedValueOnce({ status, body: { code } })
    const { rereadRelay } = relaySetup()
    expect(await screen.findByTestId('notification-inbox-crew-gap')).toHaveTextContent('Team Crew')
    await rereadRelay()
    await waitFor(() => expect(listed()).toHaveLength(1))
  })

  it('leaves the sound to its own page', async () => {
    const rung: Event[] = []
    const onRing = (e: Event) => { rung.push(e) }
    window.addEventListener(MC_NOTIFICATION_EVENT, onRing)
    onTestFinished(() => window.removeEventListener(MC_NOTIFICATION_EVENT, onRing))
    items = []
    const { rereadRelay } = relaySetup()
    await waitFor(() => expect(relayRead).toHaveBeenCalled())
    items = [ASK]
    await rereadRelay()
    await waitFor(() => expect(listed()).toHaveLength(1))
    expect(rung).toHaveLength(0)
  })

  it.each([['its pane closed', ''], ['its access ended', 'relay_access_ended'], ['this gateway needs a sign-in', 'relay_local_sign_in']])('an answer typed and not sent is gone once %s', async (_how, code) => {
    items = [ASK]
    const { store, client, rereadRelay } = relaySetup()
    await waitFor(() => expect(listed()).toHaveLength(1))
    const typed = () => card().getByPlaceholderText<HTMLInputElement>('Or type a custom answer...')
    fireEvent.change(typed(), { target: { value: 'mine alone' } })
    expect([...remoteDrafts.keys()]).toHaveLength(1)
    if (!code) act(() => { store.dispatch(relayPaneClosed(RELAY.id)); forgetRelayInbox(client, RELAY.id) })
    else {
      relayRead.mockResolvedValueOnce({ status: code === 'relay_local_sign_in' ? 401 : 403, body: { code } })
      await rereadRelay()
    }
    await waitFor(() => expect(listed()).toHaveLength(0))
    expect([...remoteDrafts.keys()]).toEqual([])
  })

  it('lists nothing once its access ended, and keeps its list through an outage', async () => {
    items = [ASK]
    const { rereadRelay } = relaySetup()
    await waitFor(() => expect(listed()).toHaveLength(1))
    relayRead.mockResolvedValueOnce({ status: 503, body: { code: 'proxy_peer_not_connected' } })
    await rereadRelay()
    expect(await screen.findByTestId('notification-inbox-crew-gap')).toBeInTheDocument()
    expect(listed()).toHaveLength(1)
    relayRead.mockResolvedValueOnce({ status: 403, body: { code: 'relay_access_ended' } })
    await rereadRelay()
    await waitFor(() => expect(listed()).toHaveLength(0))
    expect(screen.getByTestId('notification-inbox-crew-gap')).toHaveTextContent('Team Crew')
  })

  it('forgets what a closed pane listed', async () => {
    items = [ASK]
    const { store, client } = relaySetup()
    await waitFor(() => expect(listed()).toHaveLength(1))
    act(() => { store.dispatch(relayPaneClosed(RELAY.id)); forgetRelayInbox(client, RELAY.id) })
    await waitFor(() => expect(listed()).toHaveLength(0))
    expect(client.getQueriesData({ queryKey: remoteInboxKey(RELAY.id) })).toEqual([])
    // Opened again under another sign-in: the old rows never come back.
    relayRead.mockReturnValueOnce(new Promise(() => {}))
    act(() => { store.dispatch(relayPaneOpened(RELAY)) })
    expect(listed()).toHaveLength(0)
  })

  it('a recorded question that names no open reply is answered in its own page', async () => {
    items = [{ ...LEDGER, options_ts: '' }]
    relaySetup()
    await waitFor(() => expect(listed()).toHaveLength(1))
    expect(card().queryByRole('button', { name: 'Send answer' })).toBeNull()
    expect(card().getAllByRole('button', { name: 'Open Team Crew' }).length).toBeGreaterThan(0)
  })

  it.each([[true, 0], [false, 1]])('with its window in use %s it posts %i desktop notifications', async (windowFocused, posted) => {
    vi.spyOn(document, 'hasFocus').mockReturnValue(false)
    vi.spyOn(nativeNotify, 'nativeNotificationPermitted').mockReturnValue(true)
    const native = vi.spyOn(nativeNotify, 'postNativeNotification').mockImplementation(() => undefined as never)
    items = []
    const { rereadRelay } = relaySetup({ inbox: async (...args: Parameters<typeof inbox>) => ({ ...await inbox(...args), windowFocused }) })
    await waitFor(() => expect(relayRead).toHaveBeenCalled())
    await rereadRelay()
    items = [ASK]
    await rereadRelay()
    await waitFor(() => expect(listed()).toHaveLength(1))
    expect(native).toHaveBeenCalledTimes(posted)
  })

  it('an older desktop app lists none', async () => {
    items = [ASK]
    const { store } = relaySetup({})
    await waitFor(() => expect(store.getState().instances.relayTabs).toHaveLength(1))
    expect(relayRead).not.toHaveBeenCalled()
    expect(listed()).toHaveLength(0)
  })
})

describe('a wait that begins on a crew', () => {
  it('rings once, and nothing already waiting does', async () => {
    const rung = vi.fn()
    window.addEventListener(MC_NOTIFICATION_EVENT, rung)
    items = [NATIVE]
    const { reread } = setup()
    await waitFor(() => expect(listed()).toHaveLength(1))
    expect(rung).not.toHaveBeenCalled()
    items = [NATIVE, ASK]
    await reread()
    await waitFor(() => expect(listed()).toHaveLength(2))
    expect(rung).toHaveBeenCalledTimes(1)
    await reread()
    expect(rung).toHaveBeenCalledTimes(1)
    window.removeEventListener(MC_NOTIFICATION_EVENT, rung)
  })

  describe('under Do Not Disturb here', () => {
    const plain = note({}, [{ action: 'ack' }])
    const other = (more: object) => ({ ...note(more, [{ action: 'ack' }]), id: 'note:9.2', note_ts: '9.2' })
    const count = (store: ReturnType<typeof createTestStore>) => selectUnacknowledgedNotificationCount(store.getState(), { smartNotification: true })
    const rung = vi.fn()
    beforeEach(() => { rung.mockReset(); window.addEventListener(MC_NOTIFICATION_EVENT, rung) })
    afterEach(() => { window.removeEventListener(MC_NOTIFICATION_EVENT, rung) })

    it.each<[string, object]>([
      ['a question', ASK],
      ['a critical note', other({ priority: 'critical' })],
      ['a chat that failed', other({ priority: 'default', asks_now: true })],
    ])('an ordinary note waits uncounted, and %s still rings', async (_what, urgent) => {
      dnd.mockResolvedValue({ until: null, manual: true })
      items = [NATIVE]
      const { store, reread } = setup()
      await waitFor(() => expect(listed()).toHaveLength(1))
      items = [NATIVE, plain]
      await reread()
      await screen.findByRole('button', { name: /muted/i })
      expect(count(store)).toBe(1)
      expect(rung).not.toHaveBeenCalled()
      items = [NATIVE, plain, urgent]
      await reread()
      await waitFor(() => expect(count(store)).toBe(2))
      expect(rung).toHaveBeenCalledTimes(1)
    })

    it('a note silenced once stays so after a reload and after Do Not Disturb ends', async () => {
      dnd.mockResolvedValue({ until: null, manual: true })
      items = [NATIVE]
      const first = setup()
      await waitFor(() => expect(count(first.store)).toBe(1))
      items = [plain, NATIVE]
      await first.reread()
      await screen.findByRole('button', { name: /muted/i })
      expect(count(first.store)).toBe(1)
      cleanup()
      dnd.mockResolvedValue({ until: null, manual: false })
      const again = setup()
      await waitFor(() => expect(listed()).toHaveLength(1))
      expect(count(again.store)).toBe(1)
    })

    it('what a crew never read here lists was waiting already, so it counts', async () => {
      dnd.mockResolvedValue({ until: null, manual: true })
      items = [plain]
      const { store, reread } = setup()
      await waitFor(() => expect(count(store)).toBe(1))
      await reread()
      expect(count(store)).toBe(1)
      expect(screen.queryByRole('button', { name: /muted/i })).toBeNull()
    })

    it('one counted before it began stays counted, and one posted just before it ended is silent', async () => {
      const now = 1_800_000_000
      vi.spyOn(Date, 'now').mockReturnValue(now * 1000)
      items = [plain]
      const { store, client, reread } = setup()
      await waitFor(() => expect(count(store)).toBe(1))
      client.setQueryData(NOTIFICATION_DND_KEY, { until: now - 2, manual: false })
      items = [plain, { ...other({}), ts: now - 5 }]
      await reread()
      await screen.findByRole('button', { name: /muted/i })
      expect(count(store)).toBe(1)
      expect(rung).not.toHaveBeenCalled()
    })
  })
})
