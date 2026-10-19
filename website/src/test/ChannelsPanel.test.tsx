/**
 * ChannelsPanel — responsive list-detail over the five chat integrations.
 *
 * Wide content area (>= 760px): persistent channel list + detail pane side by
 * side, first channel selected by default. Narrow: list only; picking a
 * channel swaps to a full-width detail view with a back button. Selection is
 * URL-backed via ?channel=<key>.
 *
 * Width is driven by useContainerWidth (ResizeObserver) — mocked here since
 * happy-dom reports zero layout sizes.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { api } from '../api/client'
import { render, screen, within, fireEvent, act, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useEffect } from 'react'

let slackMountCount = 0

vi.mock('../pages/settings/SlackPanel', () => ({
  SlackPanel: () => {
    // Mount counter proves instance SURVIVAL across layout transitions —
    // testid presence alone can't distinguish a remount (which would discard
    // unsaved form drafts) from a preserved instance.
    useEffect(() => { slackMountCount += 1 }, [])
    return <div data-testid="slack-panel" />
  },
}))
vi.mock('../pages/settings/DiscordPanel', () => ({ DiscordPanel: () => <div data-testid="discord-panel" /> }))
vi.mock('../pages/settings/TelegramPanel', () => ({ TelegramPanel: () => <div data-testid="telegram-panel" /> }))
vi.mock('../pages/settings/WebexPanel', () => ({ WebexPanel: () => <div data-testid="webex-panel" /> }))
vi.mock('../pages/settings/WeComPanel', () => ({ WeComPanel: () => <div data-testid="wecom-panel" /> }))
vi.mock('../pages/settings/FeishuPanel', () => ({ FeishuPanel: () => <div data-testid="feishu-panel" /> }))
vi.mock('../pages/settings/TeamsPanel', () => ({ TeamsPanel: () => <div data-testid="teams-panel" /> }))
vi.mock('../pages/settings/WeixinPanel', () => ({ WeixinPanel: () => <div data-testid="weixin-panel" /> }))
vi.mock('../pages/settings/IMessagePanel', () => ({ IMessagePanel: () => <div data-testid="imessage-panel" /> }))
vi.mock('../pages/settings/SignalPanel', () => ({ SignalPanel: () => <div data-testid="signal-panel" /> }))

const ownerOkMock = vi.fn().mockResolvedValue(true)
const govChannelsMock = vi.fn().mockResolvedValue({
  slack: true, discord: true, telegram: true, webex: true, wecom: true, teams: true, weixin: true, imessage: true, signal: true,
})

vi.mock('../api/client', () => ({
  api: {
    getSlackConfig: vi.fn().mockResolvedValue({ connected: true, configured: true }),
    getDiscordConfig: vi.fn().mockResolvedValue({ connected: false, configured: true }),
    getTelegramConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getWebexConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getWeComConfig: vi.fn().mockRejectedValue(new Error('boom')),
    getFeishuConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getWeixinConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getIMessageConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getSignalConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getWhatsAppConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    // Governance policy map; default all-permitted so the existing (non-governance)
    // tests are unaffected. Governance-specific tests override it per case.
    getGovernanceChannels: (...a: unknown[]) => govChannelsMock(...a),
    getTeamsConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    // The owner check: an owner by default; the teammate case overrides it.
    viewerOwnerOk: (...a: unknown[]) => ownerOkMock(...a),
  },
}))

// Width control: each test sets mockWidth before render.
let mockWidth: number | null = null
vi.mock('../hooks/useContainerWidth', () => ({
  useContainerWidth: () => [{ current: null }, mockWidth],
}))

import { ChannelsPanel, CHANNEL_KEYS } from '../pages/settings/ChannelsPanel'

function makeUi(route = '/settings?tab=channels') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui = () => (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
        <ChannelsPanel />
      </MemoryRouter>
    </QueryClientProvider>
  )
  return ui
}

function renderAt(route = '/settings?tab=channels') {
  const ui = makeUi(route)
  const view = render(ui())
  return { ...view, ui }
}

beforeEach(() => {
  ownerOkMock.mockReset()
  ownerOkMock.mockResolvedValue(true)
  mockWidth = null
  slackMountCount = 0
  govChannelsMock.mockReset()
  govChannelsMock.mockResolvedValue({
    slack: true, discord: true, telegram: true, webex: true, wecom: true, teams: true, weixin: true, imessage: true, signal: true,
  })
})

describe('ChannelsPanel — wide (two-pane)', () => {
  it('shows the list and the first channel detail by default', async () => {
    mockWidth = 1000
    renderAt()
    expect(screen.getByRole('listbox', { name: 'Chat channels' })).toBeInTheDocument()
    // findBy: the config panel renders once the channels-governance query
    // confirms the channel is permitted (all-true default → near-instant).
    expect(await screen.findByTestId('slack-panel')).toBeInTheDocument()
  })

  it('honors ?channel= selection', async () => {
    mockWidth = 1000
    renderAt('/settings?tab=channels&channel=webex')
    expect(await screen.findByTestId('webex-panel')).toBeInTheDocument()
    expect(screen.queryByTestId('slack-panel')).not.toBeInTheDocument()
  })

  it('switches the detail pane when a row is clicked and keeps the list visible', async () => {
    mockWidth = 1000
    renderAt()
    fireEvent.click(screen.getByRole('option', { name: /Telegram/ }))
    expect(await screen.findByTestId('telegram-panel')).toBeInTheDocument()
    expect(screen.getByRole('listbox', { name: 'Chat channels' })).toBeInTheDocument()
    expect(screen.queryByTestId('slack-panel')).not.toBeInTheDocument()
  })

  it('treats unmeasured width (null) as wide to avoid a narrow flash', async () => {
    mockWidth = null
    renderAt()
    expect(await screen.findByTestId('slack-panel')).toBeInTheDocument()
  })

  it('marks the selected row aria-selected', () => {
    mockWidth = 1000
    renderAt('/settings?tab=channels&channel=discord')
    expect(screen.getByRole('option', { name: /Discord/ })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('option', { name: /Slack/ })).toHaveAttribute('aria-selected', 'false')
  })

  it('lists Signal between iMessage and WhatsApp and routes ?channel=signal to its panel', async () => {
    mockWidth = 1000
    renderAt('/settings?tab=channels&channel=signal')
    expect(await screen.findByTestId('signal-panel')).toBeInTheDocument()
    const names = screen.getAllByRole('option').map(o => o.textContent ?? '')
    const at = (brand: string) => names.findIndex(n => n.startsWith(brand))
    expect(at('Signal')).toBe(at('iMessage') + 1)
    expect(at('WhatsApp')).toBe(at('Signal') + 1)
    expect(screen.getByRole('option', { name: /Signal/ })).toHaveAttribute('aria-selected', 'true')
  })

  it('exports signal among the channel keys', () => {
    expect(CHANNEL_KEYS).toContain('signal')
  })

  it('shows per-channel connection status from the config endpoints', async () => {
    mockWidth = 1000
    renderAt()
    expect(await screen.findByText('Connected')).toBeInTheDocument()       // slack
    expect(await screen.findByText('Not connected')).toBeInTheDocument()   // discord
    expect((await screen.findAllByText('Needs setup')).length).toBe(8)     // telegram, webex, feishu, teams, weixin, imessage, signal, whatsapp
    expect(await screen.findByText('Status unavailable')).toBeInTheDocument() // wecom (fetch error)
  })

  it('draws the connected and not-connected status in the text tokens, which clear 4.5:1 on the light theme', async () => {
    mockWidth = 1000
    renderAt()
    // The raw `--ok` / `--warn` colours are about 3.4-4.0:1 as 11.5px text; `--ok-text` and `--warn-text`
    // are the tokens made for text and equal the raw colour in the dark themes.
    const connected = (await screen.findByText('Connected')).closest('span') as HTMLElement
    const notConnected = (await screen.findByText('Not connected')).closest('span') as HTMLElement
    expect(connected.style.color).toBe('var(--ok-text)')
    expect(notConnected.style.color).toBe('var(--warn-text)')
  })
})

describe('ChannelsPanel — narrow (list <-> detail)', () => {
  it('shows only the list when nothing is selected', () => {
    mockWidth = 500
    renderAt()
    expect(screen.getByRole('list', { name: 'Chat channels' })).toBeInTheDocument()
    expect(screen.queryByTestId('slack-panel')).not.toBeInTheDocument()
  })

  it('drills into a full-width detail with a back button on row click', async () => {
    mockWidth = 500
    renderAt()
    fireEvent.click(screen.getByRole('button', { name: /Discord/ }))
    expect(await screen.findByTestId('discord-panel')).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Chat channels' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Channels/ })).toBeInTheDocument()
  })

  it('back button returns to the list and clears the selection', () => {
    mockWidth = 500
    renderAt('/settings?tab=channels&channel=discord')
    fireEvent.click(screen.getByRole('button', { name: /Channels/ }))
    expect(screen.getByRole('list', { name: 'Chat channels' })).toBeInTheDocument()
    expect(screen.queryByTestId('discord-panel')).not.toBeInTheDocument()
  })

  it('ignores an invalid ?channel= value and shows the list', () => {
    mockWidth = 500
    renderAt('/settings?tab=channels&channel=nonsense')
    expect(screen.getByRole('list', { name: 'Chat channels' })).toBeInTheDocument()
  })
})

describe('ChannelsPanel — width transitions preserve the mounted panel', () => {
  it('keeps the SAME panel instance mounted when the container narrows (draft preservation)', async () => {
    // Wide mount with NO explicit ?channel: Slack renders implicitly and the
    // canonicalization effect writes channel=slack into the URL. Await the first
    // paint so the channels-governance query has confirmed the permit and the
    // panel is mounted before we assert mount-survival across width transitions.
    mockWidth = 1000
    const { rerender, ui } = renderAt('/settings?tab=channels')
    expect(await screen.findByTestId('slack-panel')).toBeInTheDocument()
    expect(slackMountCount).toBe(1)

    // Shrink below the two-pane breakpoint. The URL param persisted AND the
    // panel wrapper sits at a stable tree position in both layouts, so the
    // SAME instance stays mounted (mount effect must NOT run again) — unsaved
    // form state survives. The layout just gains a back button.
    mockWidth = 500
    rerender(ui())
    expect(screen.getByTestId('slack-panel')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Channels/ })).toBeInTheDocument()
    expect(slackMountCount).toBe(1)

    // And growing back to two-pane keeps it alive too.
    mockWidth = 1000
    rerender(ui())
    expect(screen.getByTestId('slack-panel')).toBeInTheDocument()
    expect(slackMountCount).toBe(1)
  })

  it('does NOT canonicalize before the first real measurement (fresh narrow visit shows the list)', () => {
    // Pre-measurement paint (width=null) optimistically renders wide, but the
    // URL write must wait for a real measurement — otherwise a narrow visit
    // would land on Slack instead of the channel list.
    mockWidth = null
    const { rerender, ui } = renderAt('/settings?tab=channels')
    // First real measurement says narrow: the list must show, meaning no
    // channel param was stamped during the null-width paint.
    mockWidth = 500
    rerender(ui())
    expect(screen.getByRole('list', { name: 'Chat channels' })).toBeInTheDocument()
    expect(screen.queryByTestId('slack-panel')).not.toBeInTheDocument()
  })
})

describe('ChannelsPanel — channels governance', () => {
  it('greys a denied channel row with "Off by admin" and shows the disabled panel', async () => {
    // A policy that denies discord: its row shows "Off by admin" (not a status
    // line) and its detail pane renders the disabled state, never the form.
    mockWidth = 1000
    govChannelsMock.mockResolvedValue({
      slack: true, discord: false, telegram: true, webex: true, wecom: true, teams: true, weixin: true, imessage: true, signal: true,
    })
    renderAt('/settings?tab=channels&channel=discord')

    expect(await screen.findByText('Off by admin')).toBeInTheDocument()
    expect(await screen.findByText(/turned off by your administrator/)).toBeInTheDocument()
    expect(screen.queryByTestId('discord-panel')).not.toBeInTheDocument()
    const discordRow = screen.getByRole('option', { name: /Discord/ })
    expect(discordRow.className).toContain('opacity-60')
  })

  it('greys Slack too when denied (Slack IS governed)', async () => {
    mockWidth = 1000
    govChannelsMock.mockResolvedValue({
      slack: false, discord: true, telegram: true, webex: true, wecom: true, teams: true, weixin: true, imessage: true, signal: true,
    })
    renderAt('/settings?tab=channels&channel=slack')

    expect(await screen.findByText(/turned off by your administrator/)).toBeInTheDocument()
    expect(screen.queryByTestId('slack-panel')).not.toBeInTheDocument()
    expect(screen.getByRole('option', { name: /Slack/ }).className).toContain('opacity-60')
  })

  it('shows the editable panel for a permitted channel (all-true default)', async () => {
    mockWidth = 1000
    renderAt('/settings?tab=channels&channel=discord')
    expect(await screen.findByTestId('discord-panel')).toBeInTheDocument()
    expect(screen.queryByText('Off by admin')).not.toBeInTheDocument()
  })

  it('shows "unavailable" (not the form) for a null (eval-error) channel', async () => {
    mockWidth = 1000
    govChannelsMock.mockResolvedValue({
      slack: true, discord: null, telegram: true, webex: true, wecom: true, teams: true, weixin: true, imessage: true, signal: true,
    })
    renderAt('/settings?tab=channels&channel=discord')
    expect(await screen.findByText(/policy status unavailable/)).toBeInTheDocument()
    expect(screen.queryByTestId('discord-panel')).not.toBeInTheDocument()
  })

  it('shows "unavailable" (not the form) when the governance fetch fails', async () => {
    mockWidth = 1000
    govChannelsMock.mockRejectedValue(new Error('network'))
    renderAt('/settings?tab=channels&channel=discord')
    expect(await screen.findByText(/policy status unavailable/)).toBeInTheDocument()
    expect(screen.queryByTestId('discord-panel')).not.toBeInTheDocument()
  })
})

describe('ChannelsPanel — status polling', () => {
  it('re-fetches channel configs on the 30s refetch interval', async () => {
    vi.useFakeTimers()
    try {
      mockWidth = 1000
      renderAt()
      const { api } = await import('../api/client')
      const initial = (api.getDiscordConfig as ReturnType<typeof vi.fn>).mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(31_000) })
      const after = (api.getDiscordConfig as ReturnType<typeof vi.fn>).mock.calls.length
      expect(after).toBeGreaterThan(initial)
    } finally {
      vi.useRealTimers()
    }
  })

  it('re-polls the channels-governance policy (Level-2 profiles hot-reload)', async () => {
    // The channels policy is a Level-2 PROFILE that hot-reloads at runtime, so
    // the query must poll — an admin tightening a live profile flips a channel
    // to "Off by admin" on an already-open page without a reload.
    vi.useFakeTimers()
    try {
      mockWidth = 1000
      renderAt()
      const initial = govChannelsMock.mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(31_000) })
      expect(govChannelsMock.mock.calls.length).toBeGreaterThan(initial)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('ChannelsPanel — a teammate', () => {
  it('reads each channel\'s status but edits none: "Not set up" and an owner-only notice', async () => {
    ownerOkMock.mockResolvedValue(false)
    mockWidth = 1000
    renderAt('/settings?tab=channels&channel=telegram')
    expect(await screen.findByTestId('channel-owner-only')).toHaveTextContent("Only the Crew's owner can connect or change channels.")
    expect(screen.queryByTestId('telegram-panel')).not.toBeInTheDocument()
    // Each status comes from its own read, so wait on each one.
    await waitFor(() => expect(screen.getByRole('option', { name: /Telegram/ })).toHaveTextContent('Not set up'))
    await waitFor(() => expect(screen.getByRole('option', { name: /Slack/ })).toHaveTextContent('Connected'))
    expect(screen.queryByText('Needs setup')).not.toBeInTheDocument()
  })

  it('shows a failed status read as an error with the agent hand-off, beside the owner-only notice', async () => {
    ownerOkMock.mockResolvedValue(false)
    vi.mocked(api.getTelegramConfig).mockRejectedValueOnce(new Error('telegram status down'))
    mockWidth = 1000
    renderAt('/settings?tab=channels&channel=telegram')
    const error = await screen.findByTestId('channel-status-error')
    expect(error).toHaveTextContent('telegram status down')
    expect(within(error).getByRole('button', { name: /Ask the agent/i })).toBeInTheDocument()
    expect(screen.getByTestId('channel-owner-only')).toBeInTheDocument()
    expect(screen.queryByTestId('telegram-panel')).not.toBeInTheDocument()
  })
})
