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
import { PREVIEW_BOT_MESSAGING } from '../../../utils/previewFlags'
import { botMessagingApi, type Conversation } from './botMessagingApi'
import { RosterChannelRows, SwitcherChannelRows } from './BotMessagingRosterChannels'
import { BLOCKED_RECHECK_MS, POLICY_REFUSED, botMessagingView, useBotMessagingView } from './useBotMessaging'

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

  it('a failed channel list gives the gateway reason under the generic line', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error('bot messaging stopped (OSError); the gateway log says why'))
    await renderIn(<ul><RosterChannelRows /></ul>)
    const notice = await screen.findByTestId('bot-messaging-roster-error')
    expect(notice).toHaveTextContent('Could not load the channels.')
    expect(notice).toHaveTextContent('bot messaging stopped (OSError)')
  })

  it('a channels policy refusal says bot messaging is off, not that a load failed', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error(POLICY_REFUSED))
    await renderIn(<ul><RosterChannelRows /></ul>)
    const notice = await screen.findByTestId('bot-messaging-roster-error')
    expect(notice).toHaveTextContent('Bot messaging is turned off by your channels policy.')
    expect(notice).toHaveTextContent('Ask whoever manages that policy, then restart Kiro Crew.')
    expect(notice).not.toHaveTextContent('Could not load')
    // Stacked: the title is its own block line, the reason a full-width block
    // under it, the hand-off in its own row under that (the block layout), never
    // three squeezed columns of one inline row.
    expect(notice.tagName).toBe('DIV')
    expect(notice.querySelector('strong')).toHaveClass('block')
    expect(notice.querySelector('strong + span')).toHaveClass('block')
    expect(notice.querySelector('[data-notice-actions]')).not.toBeNull()
  })

  it('a policy refusal stays on screen across polls and is not re-asked every tick', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => {
      const timer = window.setInterval(cb, 2000)
      return () => { window.clearInterval(timer) }
    })
    // Each refusal takes a round trip, as on a real gateway: while a read is
    // out, React Query has cleared its error.
    const refuse = () => new Promise<never>((_, reject) => { setTimeout(() => reject(new Error(POLICY_REFUSED)), 300) })
    const list = vi.spyOn(botMessagingApi, 'listConversations').mockImplementation(refuse)
    vi.spyOn(botMessagingApi, 'listUsers').mockImplementation(refuse)
    // Two pollers on one client, as the roster and the switcher run: the re-check is shared.
    await renderIn(<><ul><RosterChannelRows /></ul><SwitcherChannelRows onPicked={() => {}} /></>)
    expect(await screen.findByTestId('bot-messaging-roster-error')).toHaveTextContent('Bot messaging is turned off by your channels policy.')
    /** Whether the notice is on screen, every 100 ms for *ms*: '1' shown, '0' not. */
    const sample = async (ms: number) => {
      let seen = ''
      for (let t = 0; t < ms; t += 100) {
        await act(async () => { await vi.advanceTimersByTimeAsync(100) })
        seen += screen.queryByTestId('bot-messaging-roster-error') ? '1' : '0'
      }
      return seen
    }
    const asked = list.mock.calls.length
    // Three poll ticks: no new read, and the notice never leaves.
    expect(await sample(6000)).not.toContain('0')
    expect(list.mock.calls.length).toBe(asked)
    // The slow re-check does ask again, and the notice holds while it is out.
    await act(async () => { await vi.advanceTimersByTimeAsync(BLOCKED_RECHECK_MS - 6000) })
    expect(await sample(4000)).not.toContain('0')
    expect(list.mock.calls.length).toBeGreaterThan(asked)
  })

  it('a failed list that later reads fine clears its notice', async () => {
    let poll: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { poll = cb; return () => {} })
    vi.spyOn(botMessagingApi, 'listConversations')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue([TEAM])
    await renderIn(<ul><RosterChannelRows /></ul>)
    expect(await screen.findByTestId('bot-messaging-roster-error')).toBeInTheDocument()
    await act(async () => { poll(); await new Promise(r => { setTimeout(r, 0) }) })
    expect(await screen.findAllByTestId('bot-messaging-channel-row')).toHaveLength(1)
    expect(screen.queryByTestId('bot-messaging-roster-error')).toBeNull()
  })

  it('a switcher opened after a policy refusal shows it at once and re-asks nothing', async () => {
    const list = vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error(POLICY_REFUSED))
    vi.spyOn(botMessagingApi, 'listUsers').mockRejectedValue(new Error(POLICY_REFUSED))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const tree = (switcher: boolean) => (
      <QueryClientProvider client={client}>
        <MemoryRouter><ul><RosterChannelRows /></ul>{switcher && <SwitcherChannelRows onPicked={() => {}} />}</MemoryRouter>
      </QueryClientProvider>
    )
    let rerender: (n: React.ReactNode) => void = () => {}
    await act(async () => { rerender = render(tree(false)).rerender })
    await screen.findByTestId('bot-messaging-roster-error')
    const asked = list.mock.calls.length
    await act(async () => { rerender(tree(true)) })
    expect(screen.getByTestId('bot-messaging-switcher-error')).toHaveTextContent('Bot messaging is turned off by your channels policy.')
    expect(screen.getAllByTestId('bot-messaging-new-channel').every(b => b.getAttribute('aria-disabled') === 'true')).toBe(true)
    expect(list.mock.calls.length).toBe(asked)
  })

  it('a switcher opened while a policy re-check is out still shows the refusal', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let poll: () => void = () => {}
    vi.spyOn(botMessagingApi, 'subscribe').mockImplementation(cb => { poll = cb; return () => {} })
    // The first reads are refused; the re-check's reads never answer, so it stays out.
    const refuseThenHang = () => {
      let calls = 0
      return () => (++calls <= 1 ? Promise.reject(new Error(POLICY_REFUSED)) : new Promise<never>(() => {}))
    }
    const list = vi.spyOn(botMessagingApi, 'listConversations').mockImplementation(refuseThenHang())
    vi.spyOn(botMessagingApi, 'listUsers').mockImplementation(refuseThenHang())
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const tree = (switcher: boolean) => (
      <QueryClientProvider client={client}>
        <MemoryRouter><ul><RosterChannelRows /></ul>{switcher && <SwitcherChannelRows onPicked={() => {}} />}</MemoryRouter>
      </QueryClientProvider>
    )
    let rerender: (n: React.ReactNode) => void = () => {}
    await act(async () => { rerender = render(tree(false)).rerender })
    await screen.findByTestId('bot-messaging-roster-error')
    await act(async () => { poll() })
    await act(async () => { await vi.advanceTimersByTimeAsync(BLOCKED_RECHECK_MS); poll() })
    expect(list).toHaveBeenCalledTimes(2)
    await act(async () => { rerender(tree(true)) })
    expect(screen.getByTestId('bot-messaging-switcher-error')).toHaveTextContent('Bot messaging is turned off by your channels policy.')
    expect(screen.getAllByTestId('bot-messaging-new-channel').every(b => b.getAttribute('aria-disabled') === 'true')).toBe(true)
  })

  it('a policy refusal of the channel list wins over a plain failure of the people list', async () => {
    vi.spyOn(botMessagingApi, 'listUsers').mockRejectedValue(new Error('offline'))
    vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error(POLICY_REFUSED))
    await renderIn(<ul><RosterChannelRows /></ul>)
    expect(await screen.findByTestId('bot-messaging-roster-error')).toHaveTextContent('Bot messaging is turned off by your channels policy.')
    expect(screen.getByTestId('bot-messaging-new-channel')).toHaveAttribute('aria-disabled', 'true')
  })

  it('while the policy refuses, New channel says why and opens no dialog', async () => {
    vi.spyOn(botMessagingApi, 'listConversations').mockRejectedValue(new Error(POLICY_REFUSED))
    await renderIn(<ul><RosterChannelRows /></ul>)
    const notice = await screen.findByTestId('bot-messaging-roster-error')
    const action = screen.getByTestId('bot-messaging-new-channel')
    expect(action).toHaveAttribute('aria-disabled', 'true')
    expect(action).toHaveAttribute('title', 'Bot messaging is turned off by your channels policy.')
    expect(action.getAttribute('aria-describedby')).toBe(notice.id)
    await act(async () => { fireEvent.click(action) })
    expect(view.newOpen).toBe(false)
  })

  it('renders nothing while bot messaging is off', async () => {
    localStorage.removeItem(PREVIEW_BOT_MESSAGING)
    await renderIn(<ul><RosterChannelRows /></ul>)
    await renderIn(<SwitcherChannelRows onPicked={() => {}} />)
    expect(screen.queryByTestId('bot-messaging-roster-channels')).toBeNull()
    expect(screen.queryByTestId('bot-messaging-switcher-channels')).toBeNull()
  })
})
