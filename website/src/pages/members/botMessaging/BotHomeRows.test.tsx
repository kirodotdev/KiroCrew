/**
 * A home channel drawn as today's Bot chat: the Bot's runs are its chat bubbles,
 * the reader's own messages the right-side bubbles, a teammate's an outlined
 * left-side bubble; a solo chat names no author, a team chat (two people or
 * more) opens each left-side run with its author's face and name.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, within, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

import { store } from '../../../store'
import { PREVIEW_BOT_MESSAGING } from '../../../utils/previewFlags'
import { botMessagingApi, type Conversation, type Msg } from './botMessagingApi'
import { BotHomeStream } from './BotHomeStream'
import { channelName, runPosition } from './BotHomeRows'

const msg = (id: number, by: string, text: string, minute: number): Msg => ({ id, by, ts: Date.UTC(2026, 11, 21, 10, minute), text, reacts: {} })
const ROWS = [msg(1, 'owner', 'Fix the login test?', 0), msg(2, 'momo', 'On it.', 1), msg(3, 'momo', 'Fixed.', 2), msg(4, 'p-joe', 'Safari too?', 3)]
// A teammate is named by the channel (`names`), never by the user list.
const home = (members: string[]): Conversation => ({ id: 'home-momo', kind: 'channel', name: 'home-momo', homeOf: 'momo', members, names: { 'p-joe': 'Joe' }, unread: 0, listen: { momo: 'all' } })

const wrap = ({ children }: { children: ReactNode }) => (
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  </Provider>
)
const IDLE = { kind: 'idle', label: 'Idle' }

beforeEach(() => {
  localStorage.setItem(PREVIEW_BOT_MESSAGING, '1')
  vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue({
    me: 'owner',
    users: { owner: { name: 'Owner', kind: 'person' }, momo: { name: 'Momo', kind: 'bot' } },
  })
  vi.spyOn(botMessagingApi, 'markRead').mockResolvedValue()
  vi.spyOn(botMessagingApi, 'openHome').mockResolvedValue(home(['owner', 'momo']))
  vi.spyOn(botMessagingApi, 'subscribe').mockReturnValue(() => {})
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('channelName', () => {
  it('reads own string entries only, never an inherited one', () => {
    expect(channelName({ 'p-joe': 'Joe' }, 'p-joe')).toBe('Joe')
    expect(channelName({ 'p-joe': 'Joe' }, 'constructor')).toBeUndefined()
    expect(channelName(undefined, 'p-joe')).toBeUndefined()
  })
})

describe('runPosition', () => {
  it('groups consecutive messages by one author', () => {
    expect(ROWS.map((_, i) => runPosition(ROWS, i))).toEqual(['single', 'start', 'end', 'single'])
  })
})

describe('the home channel as the Bot chat', () => {
  it('a solo chat names no author: the Bot\'s bubbles on the left, the reader\'s on the right', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([home(['owner', 'momo'])])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue(ROWS.slice(0, 3))
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const rows = await screen.findByTestId('bot-home-rows')
    await within(rows).findByText('Fixed.')
    // The Bot is known as a Bot (the users read) before the absence check.
    await within(rows).findAllByRole('group', { name: 'Momo' })
    expect(within(rows).getAllByTestId('crewmate-message')).toHaveLength(2)
    const own = rows.querySelector('[data-role="user"]')
    expect(own?.getAttribute('data-user-side')).toBeNull()
    expect(within(rows).queryByTestId('bot-home-author')).toBeNull()
  })

  it('a team chat opens each left-side run with its author, the teammate outlined on the left', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([home(['owner', 'p-joe', 'momo'])])
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue(ROWS)
    render(<BotHomeStream bot="momo" slotKey="member-momo" channelId="home-momo" topInset={0} activity={IDLE} />, { wrapper: wrap })
    const rows = await screen.findByTestId('bot-home-rows')
    await within(rows).findByText('Safari too?')
    // The Bot's run (two messages) names it once; Joe's run names him.
    await waitFor(() => expect(within(rows).getAllByTestId('bot-home-author').map(a => a.textContent)).toEqual(['Momo', 'JJoe']))
    const joe = within(rows).getByTestId('bot-home-teammate')
    expect(joe.className).toMatch(/items-start/)
  })
})


