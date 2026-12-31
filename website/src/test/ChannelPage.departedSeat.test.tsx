/**
 * A dismissed Channels seat stays listed and named (Channels page).
 *
 * The server used to drop a dismissed seat from every read, so the re-read a
 * departing orchestrator triggers, and any page reload, removed its row, and a
 * message addressed to it showed the raw seat id (`→ @3c0e6825`) instead of its
 * role. The read now carries the room's `departed` seats; the page lists each as
 * done, without the controls of a live seat, and names it on messages.
 *
 * Mock conventions follow `ChannelPageCoverage.test.tsx`: the api client is the
 * single seam, auto-mocked.
 */
import { describe, it, expect, vi, beforeEach, beforeAll } from 'vitest'
import { screen, waitFor, within, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ChannelPage from '../pages/ChannelPage'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'

vi.mock('../api/client')

beforeAll(() => {
  // jsdom doesn't implement scrollIntoView
  Element.prototype.scrollIntoView = vi.fn()
})

type Raw = Record<string, unknown>

const member = (over: Raw = {}): Raw => ({
  id: 'a1', role: 'Researcher', agent_name: 'kirocrew',
  state: 'listening', listen_mode: 'mention', approval_policy: 'writes', ...over,
})

const LEAD = member({ id: 'lead1', role: 'Lead', is_orchestrator: true, listen_mode: 'all' })
const WORKER = member({ id: 'work1', role: 'Worker' })
const DEPARTED_LEAD = { id: 'lead1', role: 'Lead', agent_name: 'kirocrew' }

/** A System message addressed to the orchestrator seat, as the join notice is. */
const JOIN_NOTICE = {
  id: 'm1', from_id: 'system', from_role: 'System', content: '@Worker joined the channel.',
  mention: 'lead1', msg_type: 'system', timestamp: 1_700_000_000, reply_count: 0,
}

const room = (over: Raw = {}): Raw => ({
  id: 'ch1', topic: 'Gamma rollout', members: { lead1: LEAD, work1: WORKER }, messages: [JOIN_NOTICE], ...over,
})

/** The server's read once Lead is dismissed: Worker holds the seat, Lead is departed. */
const AFTER_DISMISS = room({
  members: { work1: { ...WORKER, is_orchestrator: true, listen_mode: 'all' } },
  departed: [DEPARTED_LEAD],
})

function mockApi(initial: Raw) {
  vi.mocked(api).channelsList = vi.fn().mockResolvedValue({ channels: [initial] })
  vi.mocked(api).channelGet = vi.fn().mockResolvedValue(initial)
  vi.mocked(api).channelPresets = vi.fn().mockResolvedValue({})
  vi.mocked(api).channelPost = vi.fn().mockResolvedValue({ ok: true })
  vi.mocked(api).channelDismissAgent = vi.fn().mockResolvedValue({ ok: true })
}

async function renderPage() {
  renderWithProviders(<ChannelPage />)
  await waitFor(() => expect(screen.queryByText('Loading channels...')).not.toBeInTheDocument())
}

function wsEvent(type: string, data: Raw) {
  act(() => {
    window.dispatchEvent(new CustomEvent('kirocrew-channel', { detail: { type, data } }))
  })
}

/** The agents panel's row for one role. */
function rowOf(role: string): HTMLElement {
  const panel = screen.getByText('Agents').parentElement!.parentElement!
  return within(panel).getByText(role).closest('div.group') as HTMLElement
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('ChannelPage: a dismissed orchestrator stays listed and named', () => {
  it('keeps its row as done and its role on the message header after the re-read', async () => {
    mockApi(room())
    await renderPage()
    expect(await screen.findByText(/→ @Lead/)).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: '2 agents' }))
    vi.mocked(api).channelGet = vi.fn().mockResolvedValue(AFTER_DISMISS)

    await userEvent.click(within(rowOf('Lead')).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(api.channelDismissAgent).toHaveBeenCalledWith('ch1', 'lead1'))
    // The server broadcasts the departure; the page re-reads for the successor.
    wsEvent('channel_agent_left', { channel_id: 'ch1', agent_id: 'lead1' })

    await waitFor(() => expect(api.channelGet).toHaveBeenCalledWith('ch1'))
    await waitFor(() => expect(within(rowOf('Worker')).getByText('all')).toBeInTheDocument())
    expect(within(rowOf('Lead')).getByText('done')).toBeInTheDocument()
    expect(screen.getByText(/→ @Lead/)).toBeInTheDocument()
    expect(screen.queryByText(/@lead1/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '1 agent' })).toBeInTheDocument()
  })

  it('lists a departed seat from the read after a reload, with no controls of a live seat', async () => {
    mockApi(AFTER_DISMISS)
    await renderPage()
    expect(await screen.findByText(/→ @Lead/)).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: '1 agent' }))

    const lead = rowOf('Lead')
    expect(within(lead).getByText('done')).toBeInTheDocument()
    expect(within(lead).queryByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument()
    expect(within(lead).queryByRole('button', { name: /all|mention|silent/ })).not.toBeInTheDocument()
    // The live seat still renders as before: its listen mode and its dismiss control.
    const worker = rowOf('Worker')
    expect(within(worker).getByText('all')).toBeInTheDocument()
    expect(within(worker).getByRole('button', { name: 'Dismiss' })).toBeInTheDocument()
  })

  it('keeps a dismissed member the same way, from the departure event and after a reload', async () => {
    mockApi(room())
    await renderPage()
    await userEvent.click(await screen.findByRole('button', { name: '2 agents' }))

    wsEvent('channel_agent_left', { channel_id: 'ch1', agent_id: 'work1' })

    await waitFor(() => expect(screen.getByRole('button', { name: '1 agent' })).toBeInTheDocument())
    expect(within(rowOf('Worker')).getByText('done')).toBeInTheDocument()
    expect(within(rowOf('Worker')).queryByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument()
  })

  it('does not mention a departed seat that shares its role with nobody live', async () => {
    mockApi(AFTER_DISMISS)
    await renderPage()
    const box = await screen.findByPlaceholderText(/Message the channel/)
    await userEvent.type(box, 'status @Lead?')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))

    await waitFor(() => expect(api.channelPost).toHaveBeenCalled())
    expect(vi.mocked(api).channelPost.mock.calls[0][2]).toBeUndefined()
  })

  it('a local post of @developer names developer only', async () => {
    mockApi(room({
      members: { lead1: LEAD, d1: member({ id: 'd1', role: 'dev' }), d2: member({ id: 'd2', role: 'developer' }) },
    }))
    await renderPage()
    const box = await screen.findByPlaceholderText(/Message the channel/)
    await userEvent.type(box, 'status @developer?')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))

    await waitFor(() => expect(api.channelPost).toHaveBeenCalled())
    expect(vi.mocked(api).channelPost.mock.calls[0][2]).toEqual(['d2'])
  })

  it('still shows the raw id for a seat the room never named', async () => {
    mockApi(room({ messages: [{ ...JOIN_NOTICE, mention: 'ghost9' }] }))
    await renderPage()

    expect(await screen.findByText(/→ @ghost9/)).toBeInTheDocument()
  })
})
