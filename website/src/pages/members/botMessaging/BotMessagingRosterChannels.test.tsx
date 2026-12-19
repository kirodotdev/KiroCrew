/**
 * The channel rows in the Bot list and in the folded switcher: only channels (the
 * Bots are the DMs), a row opens its channel and tells its caller, the New
 * channel action opens the dialog, and nothing renders while bot messaging is off.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, cleanup, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../../../api/client'
import { PREVIEW_BOT_MESSAGING, PREVIEW_MCP_EVENTS } from '../../../utils/previewFlags'
import { botMessagingApi, type Conversation } from './botMessagingApi'
import { RosterChannelRows, SwitcherChannelRows } from './BotMessagingRosterChannels'
import { botMessagingView, useBotMessagingView } from './useBotMessaging'

const TEAM: Conversation = { id: 'team', kind: 'channel', name: 'team', members: ['owner', 'momo'], unread: 2, listen: {} }
const DM: Conversation = { id: 'dm-momo', kind: 'dm', name: 'Momo', members: ['owner', 'momo'], unread: 0, listen: {} }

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
  localStorage.setItem(PREVIEW_BOT_MESSAGING, '1')
  localStorage.setItem(PREVIEW_MCP_EVENTS, '1')
  vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
  vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue({
    me: 'owner', users: { owner: { name: 'Owner', kind: 'person' }, momo: { name: 'Momo Helper', kind: 'bot' } },
  })
  vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([TEAM, DM])
  vi.spyOn(botMessagingApi, 'subscribe').mockReturnValue(() => {})
})

afterEach(async () => {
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
    await renderIn(<ul><RosterChannelRows onOpened={onOpened} /></ul>)
    const rows = await screen.findAllByTestId('bot-messaging-channel-row')
    expect(rows.map(r => r.getAttribute('data-channel'))).toEqual(['team'])
    await act(async () => { fireEvent.click(rows[0]) })
    expect(view.open).toBe('team')
    expect(onOpened).toHaveBeenCalledTimes(1)
  })

  it('the roster New channel action opens the dialog', async () => {
    await renderIn(<ul><RosterChannelRows /></ul>)
    const action = await screen.findByTestId('bot-messaging-new-channel')
    await act(async () => { fireEvent.click(action) })
    expect(view.newOpen).toBe(true)
  })

  it('in the switcher, a row or New channel first closes the switcher', async () => {
    const onPicked = vi.fn()
    await renderIn(<SwitcherChannelRows onPicked={onPicked} />)
    const [row] = await screen.findAllByTestId('bot-messaging-channel-row')
    await act(async () => { fireEvent.click(row) })
    expect(onPicked).toHaveBeenCalledTimes(1)
    expect(view.open).toBe('team')
    await act(async () => { fireEvent.click(screen.getByTestId('bot-messaging-new-channel')) })
    expect(onPicked).toHaveBeenCalledTimes(2)
    expect(view.newOpen).toBe(true)
  })

  it('a failed channel list says so in the switcher', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error('offline'))
    await renderIn(<SwitcherChannelRows onPicked={() => {}} />)
    expect(await screen.findByTestId('bot-messaging-switcher-error')).toBeInTheDocument()
  })

  it('a refused channel list says why, under the generic line', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error('bot messaging is blocked by the channels policy'))
    await renderIn(<ul><RosterChannelRows /></ul>)
    const notice = await screen.findByTestId('bot-messaging-roster-error')
    expect(notice).toHaveTextContent('Could not load the channels.')
    expect(notice).toHaveTextContent('bot messaging is blocked by the channels policy')
  })

  it('renders nothing while bot messaging is off', async () => {
    localStorage.removeItem(PREVIEW_BOT_MESSAGING)
    await renderIn(<ul><RosterChannelRows /></ul>)
    await renderIn(<SwitcherChannelRows onPicked={() => {}} />)
    expect(screen.queryByTestId('bot-messaging-roster-channels')).toBeNull()
    expect(screen.queryByTestId('bot-messaging-switcher-channels')).toBeNull()
  })
})
