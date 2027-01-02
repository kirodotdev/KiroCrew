/**
 * The channel rows in the Bot list: only channels (the
 * Bots are the DMs), a row opens its channel and tells its caller, the New
 * channel action opens the dialog, and nothing renders while bot messaging is off.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, cleanup, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../../../api/client'
import { PREVIEW_BOT_MESSAGING } from '../../../utils/previewFlags'
import { botMessagingApi, type Conversation } from './botMessagingApi'
import { RosterChannelRows } from './BotMessagingRosterChannels'
import { botMessagingView, useBotMessagingView } from './useBotMessaging'

const TEAM: Conversation = { id: 'team', kind: 'channel', name: 'team', members: ['owner', 'momo'], unread: 2, listen: {} }
const DM: Conversation = { id: 'dm-momo', kind: 'dm', name: 'Momo', members: ['owner', 'momo'], unread: 0, listen: {} }

const FULL = { compact: false, clock: '' }

let view: { open: string | null; newOpen: boolean } = { open: null, newOpen: false }
function ViewProbe() {
  view = useBotMessagingView()
  return null
}

async function renderIn(node: React.ReactNode) {
  await act(async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>{node}<ViewProbe /></MemoryRouter>
      </QueryClientProvider>,
    )
  })
}

beforeEach(() => {
  // Its one switch: MCP events stays off.
  localStorage.setItem(PREVIEW_BOT_MESSAGING, '1')
  vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
  vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue({
    me: 'owner', users: { owner: { name: 'Owner', kind: 'person' }, momo: { name: 'Momo Helper', kind: 'bot' } },
  })
  vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, DM])
  vi.spyOn(botMessagingApi, 'subscribe').mockReturnValue(() => {})
})

afterEach(async () => {
  // A test that timed out skips its own clean-up: real timers come back here.
  vi.useRealTimers()
  await act(async () => {
    botMessagingView.close()
    botMessagingView.setNewOpen(false)
  })
  cleanup()
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('Bot messaging channel rows', () => {
  it('lists only channels in the roster, and a row opens its channel', async () => {
    const onOpened = vi.fn()
    await renderIn(<ul><RosterChannelRows {...FULL} onOpened={onOpened} /></ul>)
    const rows = await screen.findAllByTestId('bot-messaging-channel-row')
    expect(screen.getByTestId('bot-messaging-roster-channels')).toHaveTextContent('Channels 1')
    expect(rows.map(r => r.getAttribute('data-channel'))).toEqual(['team'])
    await act(async () => { fireEvent.click(rows[0]) })
    expect(view.open).toBe('team')
    expect(onOpened).toHaveBeenCalledTimes(1)
  })

  it('the compact list keeps the channel rows and folds their header away', async () => {
    await renderIn(<ul><RosterChannelRows compact clock="" /></ul>)
    const row = await screen.findByTestId('bot-messaging-channel-row')
    expect(row.closest('[inert]')).toBeNull()
    expect(screen.getByTestId('bot-messaging-roster-channels')).toHaveAttribute('inert')
    expect(screen.getByTestId('bot-messaging-roster-channels')).toContainElement(screen.getByTestId('bot-messaging-new-channel'))
  })

  it('the roster New channel action opens the dialog', async () => {
    await renderIn(<ul><RosterChannelRows {...FULL} /></ul>)
    const action = await screen.findByTestId('bot-messaging-new-channel')
    await act(async () => { fireEvent.click(action) })
    expect(view.newOpen).toBe(true)
  })

  it('a failed channel list gives the gateway reason under the generic line', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error('bot messaging stopped (OSError); the gateway log says why'))
    await renderIn(<ul><RosterChannelRows {...FULL} /></ul>)
    const notice = await screen.findByTestId('bot-messaging-roster-error')
    expect(notice).toHaveTextContent('Could not load the channels.')
    expect(notice).toHaveTextContent('bot messaging stopped (OSError)')
    // Stacked: the title is its own block line, the reason a full-width block
    // under it, the hand-off in its own row under that (the block layout), never
    // three squeezed columns of one inline row.
    expect(notice.tagName).toBe('DIV')
    expect(notice.querySelector('strong')).toHaveClass('block')
    expect(notice.querySelector('strong + span')).toHaveClass('block')
    expect(notice.querySelector('[data-notice-actions]')).not.toBeNull()
  })

  // 300 ms answers inside one poll tick; 3 s outlasts it, so a tick lands while the read is out.
  it.each([300, 3000])('a failed list answered in %i ms stays on screen across polls', async (rtt) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => {
      const timer = window.setInterval(cb, 2000)
      return () => { window.clearInterval(timer) }
    })
    // Each failure takes a round trip, as on a real gateway: while a read is
    // out, React Query has cleared its error.
    const fail = () => new Promise<never>((_, reject) => { setTimeout(() => reject(new Error('bot messaging is starting')), rtt) })
    vi.spyOn(botMessagingApi, 'listConversations').mockImplementation(fail)
    vi.spyOn(botMessagingApi, 'listUsers').mockImplementation(fail)
    await renderIn(<ul><RosterChannelRows {...FULL} /></ul>)
    // The mount read starts a tick late; its answer lands on the second step.
    for (let i = 0; i < 2; i++) await act(async () => { await vi.advanceTimersByTimeAsync(rtt + 100) })
    expect(await screen.findByTestId('bot-messaging-roster-error')).toHaveTextContent('bot messaging is starting')
    let seen = ''
    for (let t = 0; t < 6000; t += 100) {
      await act(async () => { await vi.advanceTimersByTimeAsync(100) })
      seen += screen.queryByTestId('bot-messaging-roster-error') ? '1' : '0'
    }
    // Three poll ticks: the notice never leaves while the lists are read again.
    expect(seen).not.toContain('0')
  })

  it('a failed list that later reads fine clears its notice', async () => {
    let poll: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { poll = cb; return () => {} })
    vi.spyOn(botMessagingApi, 'listConversations')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue([TEAM])
    await renderIn(<ul><RosterChannelRows {...FULL} /></ul>)
    expect(await screen.findByTestId('bot-messaging-roster-error')).toBeInTheDocument()
    await act(async () => { poll(); await new Promise(r => { setTimeout(r, 0) }) })
    expect(await screen.findAllByTestId('bot-messaging-channel-row')).toHaveLength(1)
    expect(screen.queryByTestId('bot-messaging-roster-error')).toBeNull()
  })

  it('renders nothing while bot messaging is off', async () => {
    localStorage.removeItem(PREVIEW_BOT_MESSAGING)
    await renderIn(<ul><RosterChannelRows {...FULL} /></ul>)
    expect(screen.queryByTestId('bot-messaging-roster-channels')).toBeNull()
  })
})
