import { describe, it, expect, vi, afterEach } from 'vitest'
import { screen, fireEvent, act, within } from '@testing-library/react'
import { i18next } from '../i18n/all'
import { renderWithProviders, createTestStore } from './helpers'
import { namedCeiling } from './namedCeiling'
import OverviewPage, { kasAgentsSignedOut } from '../pages/OverviewPage'
import { api } from '../api/client'
import type { KasBundleStatus, KasLoginStatus } from '../api/client'
import { KIRO_SIGN_IN_BACKEND, KIRO_SIGN_IN_PATH } from '../pages/developer/kiroSignInLink'
import { sseDisconnected } from '../store/dashboardSlice'
import type { RootState } from '../store'

// Mock the two drill-in surfaces to isolate the mission-control shell.
vi.mock('../pages/overview', () => ({
  UsageTab: () => <div data-testid="usage-tab">UsageTab</div>,
  WakaTimeTab: () => <div data-testid="wakatime-tab">WakaTimeTab</div>,
}))
vi.mock('../pages/overview/MemoryTab', () => ({
  default: () => <div data-testid="memory-tab">MemoryTab</div>,
}))

vi.mock('../hooks/useUptime', () => ({
  useUptime: () => '2h 30m',
}))

vi.mock('../api/client', () => ({
  api: {
    memorySettings: vi.fn().mockResolvedValue({ history_idle_hours: 3, history_max_days: 90, migrated: false }),
    // Read only on KAS, where the health line asks whether the agents can sign in.
    kasLoginStatus: vi.fn().mockResolvedValue({ authenticated: false }),
    // Whether the gateway says a new chat needs Kiro Crew's own sign-in, read
    // with an empty sign-in store.
    kasBundleStatus: vi.fn().mockResolvedValue({ chat_needs_sign_in: false }),
    // The selected backend decides whether the sign-in status is read.
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: { acp_backend: 'kiro' } }),
  },
}))

// The Today line's counts, which one test sets to the singular.
const usageToday = vi.hoisted(() => ({ sessions: 3, messages: 42, toolCalls: 5 }))
// The gateway's local day, the key of the token history bucket the Today line
// reads; the report names it, so the browser's own clock and zone play no part.
const todayKey = vi.hoisted(() => '2026-11-11')
// Whether the provider reports usage; one test turns it off.
const usageCaps = vi.hoisted(() => ({ usageBilling: true }))
// The plan's used share; one test sets a nearly-full plan.
const billingShare = vi.hoisted(() => ({ pct: 42 }))

// Usage summary card goes through the provider seam.
vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'test',
    displayName: 'Test Provider',
    capabilities: usageCaps,
    fetchUsage: vi.fn().mockResolvedValue({
      sessions: {
        total: 10,
        today: { ...usageToday },
        thisWeek: { sessions: 8, messages: 100, toolCalls: 12 },
        thisMonth: { sessions: 10, messages: 120, toolCalls: 15 },
        avgMsgsPerSession: 12,
        dailyHistory: [],
      },
      billing: { plan: 'Pro', percentUsed: billingShare.pct, unit: 'tokens' },
      // 30-day totals; the Today line reads today's bucket below instead.
      tokens: { total: 900_000 },
      costUsd: 99,
      tokenDailyHistory: [
        { date: '2000-01-01', input: 5, output: 5, cacheCreate: 0, cacheRead: 0, costUsd: 1 },
        { date: todayKey, input: 60_000, output: 3_000, cacheCreate: 200, cacheRead: 100, costUsd: 4.12 },
      ],
      localDay: todayKey,
    }),
  }),
}))

function statusStore(connected = true) {
  return createTestStore({
    dashboard: {
      status: { uptime: '2h', sessions: 3, messages: 42, cron_jobs: 1, subagents: 0, lessons: 5, version: '0.1.0' },
      connected,
      slots: [],
      refreshTrigger: 0,
    } as RootState['dashboard'],
  })
}

describe('OverviewPage — mission control', () => {
  it('renders the health hero and stat tiles, with no nested tab bar', () => {
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.getByText('All systems running')).toBeInTheDocument()
    expect(screen.getByText('Uptime')).toBeInTheDocument()
    expect(screen.getByText('Cron Jobs')).toBeInTheDocument()
    // The four activity counts are not tiles: the Usage card carries today's activity.
    for (const label of ['Sessions', 'Messages', 'Subagents', 'Lessons']) {
      expect(screen.queryByText(label)).not.toBeInTheDocument()
    }
    // The landing view has no sub-tab bar.
    expect(screen.queryByText('KiroCrew Config')).not.toBeInTheDocument()
    expect(screen.queryByText('Agent Config')).not.toBeInTheDocument()
    expect(screen.queryByText('Import/Export')).not.toBeInTheDocument()
    // Neither drill-in surface is mounted on the landing view.
    expect(screen.queryByTestId('memory-tab')).not.toBeInTheDocument()
    expect(screen.queryByTestId('usage-tab')).not.toBeInTheDocument()
  })

  it('shows the connecting state without status', () => {
    renderWithProviders(<OverviewPage />)
    expect(screen.getByText('Connecting…')).toBeInTheDocument()
  })

  it('drops the healthy claim when the socket disconnects (stale status kept)', () => {
    renderWithProviders(<OverviewPage />, { store: statusStore(false) })
    expect(screen.getByText('Reconnecting…')).toBeInTheDocument()
    expect(screen.queryByText('All systems running')).not.toBeInTheDocument()
  })

  it('renders the usage summary card, and no Memory card: Memory is its own Settings entry', async () => {
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.getByText('Usage')).toBeInTheDocument()
    expect(await screen.findByText(/Today:/)).toBeInTheDocument()
    expect(screen.queryByText('Memory')).toBeNull()
    // Usage is the one summary card: the WakaTime report has no card here.
    expect(screen.queryByText('WakaTime')).toBeNull()
    expect(screen.getAllByRole('button', { name: /View details/ })).toHaveLength(1)
  })

  it('reads the Today line as one phrase with plural counts and a formatted cost', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({ agent: { acp_backend: 'claude' } })
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(await screen.findByText('Today: 3 sessions · 42 messages · 63.3K tokens · $4.12')).toBeInTheDocument()
  })

  it('leaves tokens and cost off the Today line on a credit-billed harness', async () => {
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(await screen.findByText('Today: 3 sessions · 42 messages')).toBeInTheDocument()
  })

  it('says so when the config read fails, and keeps the sessions on the Today line', async () => {
    vi.mocked(api.kirocrewConfig).mockRejectedValueOnce(new Error('config unavailable'))
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    // The notice waits on the config read failing and the usage read landing.
    const notice = await screen.findByTestId('overview-usage-harness-unread', {}, namedCeiling('CONFIG_FAIL_THEN_NOTICE', 5000))
    expect(notice).toHaveTextContent('so today’s tokens and cost can’t be shown')
    expect(await screen.findByText('Today: 3 sessions · 42 messages')).toBeInTheDocument()
  })

  it('uses the singular for a count of one on the Today line', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({ agent: { acp_backend: 'claude' } })
    usageToday.sessions = 1
    usageToday.messages = 1
    try {
      renderWithProviders(<OverviewPage />, { store: statusStore() })
      expect(await screen.findByText('Today: 1 session · 1 message · 63.3K tokens · $4.12')).toBeInTheDocument()
    } finally {
      usageToday.sessions = 3
      usageToday.messages = 42
    }
  })

  it('drills into Usage and back', () => {
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    fireEvent.click(screen.getAllByRole('button', { name: /View details/ })[0])
    expect(screen.getByTestId('usage-tab')).toBeInTheDocument()
    // The drill-ins now open from the Usage tab, so the back row names it.
    fireEvent.click(screen.getByRole('button', { name: 'Usage' }))
    expect(screen.queryByTestId('usage-tab')).not.toBeInTheDocument()
  })

  // The WakaTime report is reached by its link (Settings > Secrets), not from a card.
  it('opens the WakaTime report from its link and goes back to Overview', () => {
    renderWithProviders(<OverviewPage />, { store: statusStore(), route: '/settings/overview?view=wakatime' })
    expect(screen.getByTestId('wakatime-tab')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Usage' }))
    expect(screen.queryByTestId('wakatime-tab')).not.toBeInTheDocument()
    expect(screen.getByText('All systems running')).toBeInTheDocument()
  })

  // The Usage page draws the usage report itself, with no summary card to
  // click through; its old `?view=usage` address draws the same page, with no
  // back row that would lead to a smaller one.
  it.each(['/settings/usage', '/settings/usage?view=usage'])('draws the usage report at %s without a click', route => {
    renderWithProviders(<OverviewPage only="usage" />, { store: statusStore(), route })
    expect(screen.getByTestId('usage-tab')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /View details/ })).not.toBeInTheDocument()
    // The UsageTab stub has no buttons, so a "Usage" button here can only be
    // the drill-in's back row.
    expect(screen.queryByRole('button', { name: 'Usage' })).not.toBeInTheDocument()
  })

  // Secrets links the WakaTime report to /settings/usage?view=wakatime; it
  // stays a drill-in whose back row returns to the Usage page.
  it('opens the WakaTime drill-in on the Usage page and goes back to the report', () => {
    renderWithProviders(<OverviewPage only="usage" />, { store: statusStore(), route: '/settings/usage?view=wakatime' })
    expect(screen.getByTestId('wakatime-tab')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Usage' }))
    expect(screen.queryByTestId('wakatime-tab')).not.toBeInTheDocument()
    expect(screen.getByTestId('usage-tab')).toBeInTheDocument()
  })

  // Overview reads state and edits nothing, so it offers no apply/restart
  // action: the button that used to sit here had no change to apply, and its
  // one effect (dropping live agent sessions) belongs with the surfaces that
  // edit the config those sessions load. Asserted so it is not re-added.
  it('offers no restart action in the hero', () => {
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.queryByRole('button', { name: /Restart/i })).not.toBeInTheDocument()
  })

  // The panel slot under the status is empty in the stock build, and the
  // panel seam is only worth anything if the page actually READS it — a
  // registry nothing renders is the failure this asserts against.
  it('renders nothing in the lower panel region until a panel is registered', () => {
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.queryByTestId('edition-panel')).not.toBeInTheDocument()
  })

  it('renders a registered lower panel', async () => {
    const { registerOverviewPanel } = await import('../pages/overviewPanel')
    registerOverviewPanel({
      id: 'test:lower-panel',
      component: () => <div data-testid="edition-panel">registered</div>,
    })
    const full = renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.getAllByTestId('edition-panel')).toHaveLength(1)
    full.unmount()

    // Nothing mounts the full page any more: Settings > About shows the
    // status part, so the registered panel has to come with it, and only there.
    const status = renderWithProviders(<OverviewPage only="status" />, { store: statusStore() })
    expect(screen.getByTestId('edition-panel')).toBeInTheDocument()
    status.unmount()
    for (const only of ['usage'] as const) {
      const part = renderWithProviders(<OverviewPage only={only} />, { store: statusStore() })
      expect(screen.queryByTestId('edition-panel')).not.toBeInTheDocument()
      part.unmount()
    }
  })

  // The Kiro sign-in card lives on its own Settings > Kiro account tab. On the
  // landing page its provider chooser read as a required step to every user,
  // first-run installs included. Asserted so it is not re-added. Off KAS the
  // page does not read the sign-in status at all; on KAS only the health line
  // does.
  it('hosts no Kiro sign-in card, and off KAS never reads the sign-in status', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api.kasLoginStatus).mockClear()
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({ agent: { acp_backend: 'claude' } })
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    // Tokens and cost join the Today line only once the config read has landed,
    // the read that decides whether the health line asks for the sign-in.
    expect(await screen.findByText('Today: 3 sessions · 42 messages · 63.3K tokens · $4.12')).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-sign-in-card')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Continue with/ })).not.toBeInTheDocument()
    expect(api.kasLoginStatus).not.toHaveBeenCalled()
  })

  it('carries no "sign-in moved" signpost either, whichever backend is selected', async () => {
    const { api } = await import('../api/client')
    // The time-boxed pointer to the sign-in card is retired, on every
    // backend.
    const first = renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(await screen.findByText(/Today:/)).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-sign-in-moved')).not.toBeInTheDocument()
    first.unmount()

    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({ agent: { acp_backend: KIRO_SIGN_IN_BACKEND } })
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(await screen.findByText(/Today:/)).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-sign-in-moved')).not.toBeInTheDocument()
    expect(screen.queryByText(/sign-in moved/i)).not.toBeInTheDocument()
  })
})

// On KAS with no working Kiro sign-in every reply fails asking for one, so the
// health line must not read "All systems running" there.
describe('OverviewPage — health line and the Kiro sign-in', () => {
  const signedOut: KasLoginStatus = {
    authenticated: false, provider: '', identity: '', transport: 'loopback', expires_at: null,
    expired: false, has_refresh_token: false, refresh_rejected: false, usable: false,
  }
  const signedIn: KasLoginStatus = {
    ...signedOut, authenticated: true, provider: 'Github', identity: 'social',
    expires_at: '2026-11-15T00:00:00+00:00', has_refresh_token: true, usable: true,
  }
  afterEach(() => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    vi.mocked(api.kasLoginStatus).mockResolvedValue({ authenticated: false } as KasLoginStatus)
    vi.mocked(api.kasBundleStatus).mockResolvedValue({ chat_needs_sign_in: false } as KasBundleStatus)
  })

  const NEEDED = "Kiro sign-in needed: agents can't reply"
  // The warning waits on three reads in turn: the config, then the sign-in
  // status (KAS only), then the gateway's verdict on a new chat (empty store
  // only).
  const chain = () => namedCeiling('KAS_SIGN_IN_CHAIN', 5000)

  /** A KAS gateway whose store holds `login` and which says whether a new chat needs Kiro Crew's own sign-in. */
  function renderOnKas(login: KasLoginStatus, chatNeedsSignIn: boolean, connected = true) {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: KIRO_SIGN_IN_BACKEND } })
    vi.mocked(api.kasLoginStatus).mockClear().mockResolvedValue(login)
    vi.mocked(api.kasBundleStatus).mockClear().mockResolvedValue({ chat_needs_sign_in: chatNeedsSignIn } as KasBundleStatus)
    return renderWithProviders(<OverviewPage />, { store: statusStore(connected) })
  }

  it('says the agents cannot reply, with a warning dot and the way to sign in', async () => {
    renderOnKas(signedOut, true)
    expect(await screen.findByText(NEEDED, {}, chain())).toBeInTheDocument()
    expect(screen.queryByText('All systems running')).not.toBeInTheDocument()
    expect(screen.getByTestId('overview-health-dot')).toHaveClass('bg-warn')
    expect(screen.getByTestId('overview-health-dot')).not.toHaveClass('bg-ok')
    const link = screen.getByTestId('overview-kiro-sign-in')
    expect(link).toHaveAttribute('href', KIRO_SIGN_IN_PATH)
    expect(within(link).getByText('Open sign-in settings')).toBeInTheDocument()
    // On KAS the page reads the sign-in status once, for this line.
    expect(api.kasLoginStatus).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['a working sign-in lands', ['kas-login'], signedIn],
    ['the gateway says a new chat runs without it', ['kas-bundle'], { chat_needs_sign_in: false }],
  ] as const)('turns green again once %s', async (_case, key, data) => {
    const { queryClient } = renderOnKas(signedOut, true)
    expect(await screen.findByText(NEEDED, {}, chain())).toBeInTheDocument()
    act(() => { queryClient.setQueryData([...key], data) })
    expect(await screen.findByText('All systems running')).toBeInTheDocument()
    expect(screen.getByTestId('overview-health-dot')).toHaveClass('bg-ok')
    expect(screen.queryByText(NEEDED)).not.toBeInTheDocument()
    expect(screen.queryByTestId('overview-kiro-sign-in')).not.toBeInTheDocument()
  })

  it('lets the connection speak first once the socket drops', async () => {
    const { store } = renderOnKas(signedOut, true)
    expect(await screen.findByTestId('overview-kiro-sign-in', {}, chain())).toBeInTheDocument()
    act(() => { store.dispatch(sseDisconnected(null)) })
    expect(screen.getByText('Reconnecting…')).toBeInTheDocument()
    expect(screen.queryByText(NEEDED)).not.toBeInTheDocument()
    expect(screen.queryByTestId('overview-kiro-sign-in')).not.toBeInTheDocument()
  })

  it.each([
    ['nothing stored, the gateway says a new chat needs Kiro Crew\'s own sign-in', true, signedOut, true],
    ['nothing stored, a new chat runs on kiro-cli\'s relay, whose own login answers', false, signedOut, false],
    ['nothing stored, a gateway that does not say', false, signedOut, undefined],
    ['a working sign-in', false, signedIn, true],
    ['a sign-in expired with nothing to renew it', true, { ...signedIn, expired: true, has_refresh_token: false, usable: false }, false],
    ['a renewal Kiro refused, now expired', true, { ...signedIn, expired: true, refresh_rejected: true }, false],
    ['Kiro refused the access token and its renewal before expiry', true, { ...signedIn, refresh_rejected: true }, false],
  ] as const)('with %s, the agents cannot sign in: %s', (_case, expected, login, chatNeedsSignIn) => {
    expect(kasAgentsSignedOut(login, chatNeedsSignIn)).toBe(expected)
  })
})

describe('OverviewPage — whole-sentence lines', () => {
  afterEach(async () => {
    usageCaps.usageBilling = true
    await act(async () => { await i18next.changeLanguage('en') })
  })

  /** The element whose own text, children included, is exactly `text`. */
  const line = (tag: string, text: string) => (_: string, el: Element | null) =>
    el?.tagName === tag && el.textContent === text

  it('reads the health line as one phrase in English', () => {
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.getByText(line('DIV', 'Up 2h 30m · v0.1.0'))).toBeInTheDocument()
  })

  it('puts the uptime where the language puts it, and says running in German', async () => {
    // Bengali puts the uptime first. Hindi no longer does: there it would sit
    // right before the postposition से, which is also its seconds unit (#36385).
    await act(async () => { await i18next.changeLanguage('bn') })
    const bengali = renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.getByText(line('DIV', '2h 30m ধরে চালু · v0.1.0'))).toBeInTheDocument()
    bengali.unmount()

    await act(async () => { await i18next.changeLanguage('de') })
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.getByText(line('DIV', 'Läuft seit 2h 30m · v0.1.0'))).toBeInTheDocument()
  })

  it('names the provider inside the sentence when usage is not tracked', async () => {
    usageCaps.usageBilling = false
    await act(async () => { await i18next.changeLanguage('ja') })
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(screen.getByText('Test Provider では使用量のトラッキングを利用できません。')).toBeInTheDocument()
  })

  it('writes the plan share with the language percent sign', async () => {
    await act(async () => { await i18next.changeLanguage('de') })
    renderWithProviders(<OverviewPage />, { store: statusStore() })
    expect(await screen.findByText(line('SPAN', '42\u00a0%'))).toBeInTheDocument()
  })

  it('does not round a nearly-full plan up to 100%', async () => {
    billingShare.pct = 99.96
    try {
      renderWithProviders(<OverviewPage />, { store: statusStore() })
      expect(await screen.findByText(line('SPAN', '99.9%'))).toBeInTheDocument()
    } finally {
      billingShare.pct = 42
    }
  })

})

// The status tiles printed the raw JS number, so Bengali read Latin digits
// beside translated labels (#33237).
describe('OverviewPage — status tile counts', () => {
  afterEach(async () => {
    await act(async () => { await i18next.changeLanguage('en') })
  })

  it('writes the counts in the reader\'s digits and keeps an unknown count loading', async () => {
    await act(async () => { await i18next.changeLanguage('bn') })
    const storeWith = (cronJobs: number | null) => createTestStore({
      dashboard: {
        status: { uptime: '2h', sessions: 3, messages: 42, cron_jobs: cronJobs, subagents: 0, lessons: 5, version: '0.1.0' },
        connected: true,
        slots: [],
        refreshTrigger: 0,
      } as RootState['dashboard'],
    })
    const known = renderWithProviders(<OverviewPage />, { store: storeWith(12) })
    // Uptime comes from the mocked hook.
    expect(screen.getAllByTestId('stat-card-value').map(v => v.textContent)).toEqual(['2h 30m', '১২'])
    expect(screen.queryAllByTestId('stat-card-skeleton')).toHaveLength(0)
    known.unmount()
    // An unknown count stays a skeleton.
    renderWithProviders(<OverviewPage />, { store: storeWith(null) })
    expect(screen.getAllByTestId('stat-card-value').map(v => v.textContent)).toEqual(['2h 30m'])
    expect(screen.getAllByTestId('stat-card-skeleton')).toHaveLength(1)
  })
})
