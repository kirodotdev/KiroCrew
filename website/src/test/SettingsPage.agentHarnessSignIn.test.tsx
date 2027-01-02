/**
 * The chat's "Sign in to Kiro" link, end to end through the REAL Kiro account tab.
 *
 * `SettingsPage.agentHarness.test.tsx` pins routing and landing with the card
 * replaced by a sentinel. This renders the real card on its own tab, with Kiro
 * CLI (not KAS) as the configured harness, and asserts the whole chain: the tab
 * opens, the card mounts, the highlight hook rings it and strips the parameter.
 * It also pins what the Agent Harness tab keeps: one line and a link, no card.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kirocrewConfig: vi.fn(() => Promise.resolve({ agent: { acp_backend: harness.value }, kas_in_use: kasInUse.value })),
      patchConfig: vi.fn(() => Promise.resolve({})),
      acpBackends: vi.fn(() =>
        Promise.resolve({
          backends: ['kiro', 'kas', 'claude'].map(id => ({
            id,
            policy_id: id || 'kiro',
            selectable: true,
            independent_setup: id === 'claude',
            installed: 'installed',
            missing_components: [],
            install_command: '',
            restart_required: false,
          })),
        }),
      ),
      acpBackendRecheck: vi.fn(),
      // Never settles: the card shows its loader, which is enough for the anchor
      // to exist. The sign-in flow itself is pinned in KiroSignInCard.test.tsx.
      kasLoginStatus: vi.fn(() => new Promise(() => {})),
      kasLoginSources: vi.fn(() => new Promise(() => {})),
      // No reading unless a test seeds one: the Credits card's failed state.
      sessionsUsage: vi.fn(() => Promise.reject(new Error('no usage reading'))),
    },
  }
})

const choices = vi.hoisted(() => ({ value: ['kiro', 'claude', 'kas'] }))
const harness = vi.hoisted(() => ({ value: 'kiro' }))
// The gateway's `kas_in_use`; `undefined` leaves it to the main harness.
const kasInUse = vi.hoisted(() => ({ value: undefined as boolean | undefined }))
vi.mock('../components/settingRef/useConfigSchema', async importOriginal => {
  const schema = () => new Map([['agent.acp_backend', { path: 'agent.acp_backend', type: 'enum', enum: choices.value }]])
  return {
    ...(await importOriginal<typeof import('../components/settingRef/useConfigSchema')>()),
    useConfigSchema: schema,
    useConfigSchemaQuery: () => ({ schema: schema(), error: null }),
  }
})

// The run cards beside the switch (Subagent Settings + Warm Pool) read a config
// shape this suite does not seed; they are pinned in CfgTabCoverage.test.tsx.
vi.mock('../pages/overview/KiroCrewCfgTab', () => ({ AgentRunSettings: () => <div /> }))

// Settings panels: heavy and irrelevant here.
vi.mock('../pages/settings/OverviewPanel', () => ({ OverviewPanel: () => <div data-testid="overview-panel" /> }))
vi.mock('../pages/settings/ChatPanel', () => ({ ChatPanel: () => <div data-testid="chat-panel" /> }))
vi.mock('../pages/settings/DisplayPanel', () => ({ DisplayPanel: () => <div /> }))
vi.mock('../pages/settings/BrowserPanel', () => ({ BrowserPanel: () => <div /> }))
vi.mock('../pages/settings/ComputerUsePanel', () => ({ ComputerUsePanel: () => <div /> }))
vi.mock('../pages/settings/WebhooksPanel', () => ({ WebhooksPanel: () => <div /> }))
vi.mock('../pages/settings/RemoteCrewPanel', () => ({ RemoteCrewPanel: () => <div /> }))
vi.mock('../pages/settings/SecurityPanel', () => ({ SecurityPanel: () => <div /> }))
vi.mock('../pages/settings/PrivacyPanel', () => ({ PrivacyPanel: () => <div /> }))
vi.mock('../pages/settings/NotificationsPanel', () => ({ NotificationsPanel: () => <div /> }))
vi.mock('../pages/settings/DeveloperPanel', () => ({ DeveloperPanel: () => <div /> }))
vi.mock('../pages/settings/ChannelsPanel', () => ({ ChannelsPanel: () => <div />, CHANNEL_KEYS: [] }))

vi.mock('../store', () => ({ useAppSelector: () => '1.0.0' }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

import SettingsPage from '../pages/SettingsPage'
import { KIRO_SIGN_IN_PATH, KIRO_SIGN_IN_SETTING_ID } from '../pages/developer/kiroSignInLink'
import { createSettingsProvider } from '../components/commandPalette/providers/settingsProvider'
import type { NavigateFunction } from 'react-router-dom'
import { KIRO_SIGN_IN_HIGHLIGHT_ANCHOR } from '../hooks/useSettingHighlight'
import { api, type KasLoginStatus } from '../api/client'

function LocationProbe() {
  const { pathname, search } = useLocation()
  return <div data-testid="loc">{pathname + search}</div>
}

function renderAt(route: string, { staleTime }: { staleTime?: number } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime } } })
  return { qc, ...render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
        <Routes>
          <Route path="/settings/*" element={<SettingsPage />} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  ) }
}

const loc = () => screen.getByTestId('loc').textContent ?? ''

/** Waits that cross SettingsPage's lazy `KiroSignInCard` / `AgentBackendTab`
 *  imports: a cold worker can take past the default 1 s to load that chunk, so
 *  these carry an explicit deadline. */
const LAZY_TAB = { timeout: 10_000 }

beforeEach(() => {
  choices.value = ['kiro', 'claude', 'kas']
  harness.value = 'kiro'
  kasInUse.value = undefined
  sessionStorage.clear()
  // Not available in jsdom; the hook scrolls the anchor into view.
  Element.prototype.scrollIntoView = vi.fn()
})

describe('Settings > Kiro account sign-in deep link, through the real tab', () => {
  it('opens the Kiro account tab on a non-KAS harness, mounts the card, and rings it', async () => {
    renderAt(KIRO_SIGN_IN_PATH)
    const anchor = await screen.findByTestId('kiro-sign-in-card', {}, LAZY_TAB)
    expect(anchor).toHaveAttribute('data-setting-key', KIRO_SIGN_IN_HIGHLIGHT_ANCHOR)
    // The full card on its own tab, not the in-detail fold.
    expect(anchor.tagName).not.toBe('DETAILS')
    // Rung by the Settings highlight hook, and the parameter consumed.
    await waitFor(() => expect(anchor.scrollIntoView).toHaveBeenCalledTimes(1), LAZY_TAB)
    expect(anchor.style.outlineOffset).toBe('4px')
    await waitFor(() => expect(loc()).toBe('/settings/kiro-account'))
    expect(screen.getAllByText('Kiro account').length).toBeGreaterThan(0)
  })

  it.each([
    ['signed out: only the sign-in column, no Credits card', false],
    ['signed in: the account header, then the Credits card', true],
  ])('Kiro account tab, %s', async (_label, authenticated) => {
    const status: KasLoginStatus = {
      authenticated,
      provider: authenticated ? 'Google' : '',
      identity: authenticated ? 'social' : '',
      transport: 'device',
      expires_at: null,
      expired: false,
      has_refresh_token: authenticated,
      refresh_rejected: false,
      usable: authenticated,
    }
    vi.mocked(api.kasLoginStatus).mockResolvedValue(status)
    // KAS with nothing read: the one case that hides Credits while signed out.
    // A failed read keeps the card (pinned below).
    harness.value = 'kas'
    vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { available: false, reason: 'none' } } as never)
    try {
      renderAt('/settings/kiro-account')
      await screen.findByTestId(authenticated ? 'kiro-sign-in-summary' : 'kiro-sign-in-hero', {}, LAZY_TAB)
      // The column draws its own header: the layout's title row gives way to a
      // visually hidden heading with the tab's name.
      expect(screen.queryByTestId('side-panel-header')).toBeNull()
      expect(screen.getByTestId('side-panel-header-hidden')).toHaveTextContent('Kiro account')
      if (authenticated) expect(await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)).toBeInTheDocument()
      else expect(screen.queryByTestId('kiro-credits-card')).toBeNull()
    } finally {
      vi.mocked(api.kasLoginStatus).mockImplementation(() => new Promise(() => {}))
      vi.mocked(api.sessionsUsage).mockImplementation(() => Promise.reject(new Error('no usage reading')))
    }
  })

  describe('Credits card beside the sign-in', () => {
    const crewStatus = (over: Partial<KasLoginStatus>): KasLoginStatus => ({
      authenticated: false,
      provider: '',
      identity: '',
      transport: 'device',
      expires_at: null,
      expired: false,
      has_refresh_token: false,
      refresh_rejected: false,
      usable: false,
      ...over,
    })
    const signedIn = { authenticated: true, provider: 'Google', identity: 'social', has_refresh_token: true, usable: true }
    const reading = { usage: { credits_plan: 100, credits_used: 10, email: 'cli-user@example.com', account_type: 'SocialGoogle' } }
    afterEach(() => {
      vi.mocked(api.kasLoginStatus).mockImplementation(() => new Promise(() => {}))
      vi.mocked(api.sessionsUsage).mockImplementation(() => Promise.reject(new Error('no usage reading')))
    })

    it('shows the kiro-cli balance, with its account named, while Kiro Crew is signed out', async () => {
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      vi.mocked(api.sessionsUsage).mockResolvedValue(reading as never)
      renderAt('/settings/kiro-account')
      await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
      const card = await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)
      expect(await within(card).findByText('cli-user@example.com', {}, LAZY_TAB)).toBeInTheDocument()
    })

    it.each([
      ['signed out everywhere', crewStatus({})],
      ['the Kiro Crew sign-in has lapsed', crewStatus({ ...signedIn, usable: false })],
    ])('on KAS, hides the Credits card when %s and there is no reading', async (_label, status) => {
      harness.value = 'kas'
      vi.mocked(api.kasLoginStatus).mockResolvedValue(status)
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { available: false, reason: 'none' } } as never)
      renderAt('/settings/kiro-account')
      await screen.findByTestId(status.authenticated ? 'kiro-sign-in-summary' : 'kiro-sign-in-hero', {}, LAZY_TAB)
      await waitFor(() => expect(api.sessionsUsage).toHaveBeenCalled(), LAZY_TAB)
      expect(screen.queryByTestId('kiro-credits-card')).toBeNull()
    })

    it('on KAS, nothing signed in to Kiro Crew and Kiro CLI signed in: the chooser, no Kiro CLI note or header, no Credits card', async () => {
      harness.value = 'kas'
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      // Sessions run on the Kiro CLI sign-in, whose balance the usage read returns.
      vi.mocked(api.kasLoginSources).mockResolvedValue({
        active: 'kiro_cli',
        kiro_crew: { stored: false },
        kiro_cli: { stored: true, email: 'cli-user@example.com', account_type: 'SocialGoogle' },
        name_pending: false,
        name_unreadable: false,
        kiro_cli_harness: false,
        relay_runs_on_kiro_cli: true,
      })
      vi.mocked(api.sessionsUsage).mockResolvedValue(reading as never)
      try {
        renderAt('/settings/kiro-account')
        const hero = await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
        await waitFor(() => expect(api.kasLoginSources).toHaveBeenCalled(), LAZY_TAB)
        await waitFor(() => expect(api.sessionsUsage).toHaveBeenCalled(), LAZY_TAB)
        await act(async () => {
          await vi.mocked(api.kasLoginSources).mock.results.at(-1)?.value
          await vi.mocked(api.sessionsUsage).mock.results.at(-1)?.value
        })
        expect(hero).not.toHaveAttribute('data-hero', 'kiro-cli')
        expect(within(hero).getByRole('heading', { name: 'Sign in to Kiro' })).toBeInTheDocument()
        expect(await screen.findByRole('button', { name: 'Continue with Google' }, LAZY_TAB)).toBeInTheDocument()
        expect(screen.queryByTestId('kiro-sign-in-sources')).toBeNull()
        expect(screen.queryByTestId('kiro-credits-card')).toBeNull()
        const card = screen.getByTestId('kiro-sign-in-card')
        expect(card).not.toHaveTextContent('Kiro CLI')
        expect(card).not.toHaveTextContent('cli-user@example.com')
      } finally {
        vi.mocked(api.kasLoginSources).mockImplementation(() => new Promise(() => {}))
      }
    })

    it('on KAS, nothing stored and the engine signing in with KIRO_API_KEY: the Credits card shows the key account reading', async () => {
      harness.value = 'kas'
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { credits_plan: 100, credits_used: 10 } } as never)
      const { qc } = renderAt('/settings/kiro-account')
      act(() => { qc.setQueryData(['kas-bundle'], { api_key_in_use: true, api_key_ignored: false }) })
      await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
      expect(await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)).toBeInTheDocument()
    })

    it('beside a Bot on KAS off a Claude Code main, nothing stored and the engine signing in with KIRO_API_KEY: the key header and the Credits card', async () => {
      harness.value = 'claude'
      kasInUse.value = true
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { credits_plan: 100, credits_used: 10 } } as never)
      // Read by the page itself: nothing else reads the engine status off a Kiro Agent main.
      const bundle = vi.spyOn(api, 'kasBundleStatus').mockResolvedValue({ api_key_in_use: true, api_key_ignored: false, api_key_source: 'env_file' } as never)
      try {
        renderAt('/settings/kiro-account')
        const hero = await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
        await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'api-key'), LAZY_TAB)
        expect(within(hero).getByText('Running on KIRO_API_KEY')).toBeInTheDocument()
        expect(await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)).toBeInTheDocument()
        // Saving a key here makes Kiro Agent the main harness: no key controls off it.
        expect(screen.queryByTestId('kiro-api-key-in-use')).toBeNull()
        expect(screen.queryByTestId('kiro-api-key-replace')).toBeNull()
        expect(screen.queryByTestId('kiro-api-key-choice')).toBeNull()
      } finally {
        bundle.mockRestore()
      }
    })

    it('beside a Bot on KAS with the key put first over a stored sign-in: that sign-in keeps Sign out and Switch account', async () => {
      harness.value = 'claude'
      kasInUse.value = true
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus(signedIn))
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { credits_plan: 100, credits_used: 10 } } as never)
      const bundle = vi.spyOn(api, 'kasBundleStatus').mockResolvedValue({
        api_key_in_use: true, api_key_ignored: false, api_key_source: 'env_file', api_key_first: true,
      } as never)
      try {
        renderAt('/settings/kiro-account')
        const hero = await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
        await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'api-key'), LAZY_TAB)
        expect(await screen.findByTestId('kiro-sign-in-summary', {}, LAZY_TAB)).toBeInTheDocument()
        expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()
        expect(screen.getByRole('button', { name: 'Switch account' })).toBeInTheDocument()
      } finally {
        bundle.mockRestore()
      }
    })

    it('beside a Bot on KAS with the key put first and nothing stored: the key header, and the sign-in choices under it', async () => {
      harness.value = 'claude'
      kasInUse.value = true
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { credits_plan: 100, credits_used: 10 } } as never)
      const bundle = vi.spyOn(api, 'kasBundleStatus').mockResolvedValue({
        api_key_in_use: true, api_key_ignored: false, api_key_source: 'env_file', api_key_first: true,
      } as never)
      try {
        renderAt('/settings/kiro-account')
        const hero = await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
        await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'api-key'), LAZY_TAB)
        expect(hero).not.toHaveTextContent('If you sign in below')
        // Off a Kiro Agent main the key has no controls here, so the sign-in choices
        // stay: Team Crews sends the owner to this page to sign in.
        const inline = await screen.findByTestId('kiro-sign-in-inline', {}, LAZY_TAB)
        expect(inline.closest('.hidden')).toBeNull()
        expect(within(inline).getByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
      } finally {
        bundle.mockRestore()
      }
    })

    it('the first Bot moving to KAS reads the engine status again over an entry cached before it', async () => {
      harness.value = 'claude'
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { credits_plan: 100, credits_used: 10 } } as never)
      const bundle = vi.spyOn(api, 'kasBundleStatus').mockResolvedValue({ api_key_in_use: true, api_key_ignored: false } as never)
      try {
        // The app's own staleTime, so a cached entry never goes stale by itself.
        const { qc } = renderAt('/settings/kiro-account', { staleTime: Infinity })
        // Another reader cached the status before any session ran on KAS.
        act(() => { qc.setQueryData(['kas-bundle'], { api_key_in_use: false, api_key_ignored: false }) })
        const hero = await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
        expect(hero).not.toHaveAttribute('data-hero', 'api-key')
        kasInUse.value = true
        await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
        await waitFor(() => expect(screen.getByTestId('kiro-sign-in-hero')).toHaveAttribute('data-hero', 'api-key'), LAZY_TAB)
        expect(bundle).toHaveBeenCalled()
        expect(await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)).toBeInTheDocument()
      } finally {
        bundle.mockRestore()
      }
    })

    it('on KAS, signed in to Kiro Crew with Kiro CLI on another account: the Credits card, no Kiro CLI notice', async () => {
      harness.value = 'kas'
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus(signedIn))
      vi.mocked(api.kasLoginSources).mockResolvedValue({
        active: 'kiro_crew',
        kiro_crew: { stored: true },
        kiro_cli: { stored: true, email: 'cli-user@example.com', account_type: 'SocialGoogle' },
        name_pending: false,
        name_unreadable: false,
        kiro_cli_harness: false,
        relay_runs_on_kiro_cli: true,
      })
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { credits_plan: 100, credits_used: 10 } } as never)
      try {
        renderAt('/settings/kiro-account')
        await screen.findByTestId('kiro-sign-in-summary', {}, LAZY_TAB)
        expect(await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)).toBeInTheDocument()
        await act(async () => { await vi.mocked(api.kasLoginSources).mock.results.at(-1)?.value })
        expect(screen.queryByTestId('kiro-sign-in-sources')).toBeNull()
        expect(screen.getByTestId('kiro-sign-in-card')).not.toHaveTextContent('Kiro CLI')
      } finally {
        vi.mocked(api.kasLoginSources).mockImplementation(() => new Promise(() => {}))
      }
    })

    it('on kiro-cli, Kiro Crew signed out and the usage read failing: the Credits card shows its failure and Refresh', async () => {
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      renderAt('/settings/kiro-account')
      await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
      const card = await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)
      expect(await within(card).findByText('Could not read your balance.', {}, LAZY_TAB)).toBeInTheDocument()
      expect(within(card).getByRole('button', { name: /^Refresh/ })).toBeInTheDocument()
    })

    it('on kiro-cli, Kiro Crew signed out: a failed read then a Refresh outcome of none keeps the Credits card', async () => {
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      const { qc } = renderAt('/settings/kiro-account')
      await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
      const card = await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)
      expect(await within(card).findByText('Could not read your balance.', {}, LAZY_TAB)).toBeInTheDocument()
      // What useUsageRefresh writes when the refresh still has no reading.
      act(() => { qc.setQueryData(['kiro-usage'], 'none') })
      expect(screen.getByTestId('kiro-credits-card')).toBeInTheDocument()
    })

    it('Kiro Crew signed out and the config read failing: the Credits card reports it', async () => {
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      // No reading, and the config that decides the harness cannot be read:
      // useKiroAccountReading calls this `config-unreadable`.
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { available: false, reason: 'none' } } as never)
      vi.mocked(api.kirocrewConfig).mockImplementation(() => Promise.reject(new Error('config_read_failed')))
      try {
        renderAt('/settings/kiro-account')
        await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
        expect(await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)).toBeInTheDocument()
      } finally {
        vi.mocked(api.kirocrewConfig).mockImplementation(() => Promise.resolve({ agent: { acp_backend: harness.value } }) as never)
      }
    })

    it('on KAS, nothing stored: a config read that failed and then answers takes the Credits card away', async () => {
      harness.value = 'kas'
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { available: false, reason: 'none' } } as never)
      vi.mocked(api.kirocrewConfig).mockImplementation(() => Promise.reject(new Error('config_read_failed')))
      try {
        const { qc } = renderAt('/settings/kiro-account')
        await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
        expect(await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)).toBeInTheDocument()
        // The config answers, and the usage read now returns the Kiro CLI sign-in's balance.
        vi.mocked(api.kirocrewConfig).mockImplementation(() => Promise.resolve({ agent: { acp_backend: 'kas' } }) as never)
        vi.mocked(api.sessionsUsage).mockResolvedValue(reading as never)
        act(() => {
          void qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
          void qc.invalidateQueries({ queryKey: ['kiro-usage'] })
        })
        await waitFor(() => expect(screen.queryByTestId('kiro-credits-card')).toBeNull(), LAZY_TAB)
      } finally {
        vi.mocked(api.kirocrewConfig).mockImplementation(() => Promise.resolve({ agent: { acp_backend: harness.value } }) as never)
      }
    })

    it('on kiro-cli, Kiro Crew signed out and the credential refused: the Credits card shows', async () => {
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      // parseKiroUsagePayload reads this as 'signin-rejected'.
      vi.mocked(api.sessionsUsage).mockResolvedValue(
        { usage: { available: false, reason: 'signin_required', credential_rejected: true } } as never,
      )
      renderAt('/settings/kiro-account')
      await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
      expect(await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)).toBeInTheDocument()
    })

    it('on kiro-cli, Kiro Crew signed out: the header names the kiro-cli account, its note shows, and Credits does not name it again', async () => {
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus({}))
      vi.mocked(api.kasLoginSources).mockResolvedValue({
        active: 'kiro_cli',
        kiro_crew: { stored: false },
        kiro_cli: { stored: true, email: 'cli-user@example.com', account_type: 'SocialGoogle' },
        name_pending: false,
        name_unreadable: false,
        kiro_cli_harness: true,
        relay_runs_on_kiro_cli: true,
      })
      vi.mocked(api.sessionsUsage).mockResolvedValue(reading as never)
      try {
        renderAt('/settings/kiro-account')
        const hero = await screen.findByTestId('kiro-sign-in-hero', {}, LAZY_TAB)
        await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'kiro-cli'), LAZY_TAB)
        expect(within(hero).getByText('cli-user@example.com')).toBeInTheDocument()
        expect(screen.getByTestId('kiro-sign-in-sources')).toHaveAttribute('data-notice', 'kiro_cli_harness')
        const card = await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)
        expect(within(card).queryByText('cli-user@example.com')).toBeNull()
        expect(within(card).queryByRole('button', { name: 'Show email' })).toBeNull()
      } finally {
        vi.mocked(api.kasLoginSources).mockImplementation(() => new Promise(() => {}))
      }
    })

    it('does not name the account again when the header already names it', async () => {
      harness.value = 'kas'
      vi.mocked(api.kasLoginStatus).mockResolvedValue(crewStatus(signedIn))
      vi.mocked(api.sessionsUsage).mockResolvedValue(reading as never)
      renderAt('/settings/kiro-account')
      const summary = await screen.findByTestId('kiro-sign-in-summary', {}, LAZY_TAB)
      expect(await within(summary).findByText('cli-user@example.com', {}, LAZY_TAB)).toBeInTheDocument()
      const card = await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)
      expect(within(card).queryByText('cli-user@example.com')).toBeNull()
    })
  })

  it('has no Kiro account tab on a build that cannot use the sign-in and has no credits to show', async () => {
    choices.value = ['kiro', 'claude']
    harness.value = 'claude'
    renderAt('/settings/agent')
    await screen.findByRole('button', { name: 'Claude Code' }, LAZY_TAB)
    expect(screen.queryByText('Kiro account')).toBeNull()
  })

  it('keeps the Kiro account tab for its Credits on a Kiro harness whose build cannot use the sign-in', async () => {
    choices.value = ['kiro', 'claude']
    renderAt('/settings/kiro-account')
    const card = await screen.findByTestId('kiro-credits-card', {}, LAZY_TAB)
    expect(screen.queryByTestId('kiro-sign-in-card')).toBeNull()
    // No sign-in card means no draft to lose, so the failed reading (this
    // suite does not mock the usage read) keeps its hand-off to the agent.
    expect(await within(card).findByRole('button', { name: /Ask the agent/i }, LAZY_TAB)).toBeInTheDocument()
  })

  it('keeps one line and a link in the Kiro Agent row, and no card', async () => {
    renderAt('/settings/agent')
    const kas = await screen.findByRole('button', { name: 'Kiro Agent', expanded: false }, LAZY_TAB)
    fireEvent.click(kas)
    const link = await screen.findByTestId('kiro-account-status-link', {}, LAZY_TAB)
    expect(link).toHaveTextContent('Go to Kiro account')
    expect(link).toHaveAttribute('href', KIRO_SIGN_IN_PATH)
    expect(screen.queryByTestId('kiro-sign-in-card')).toBeNull()
  })

  it.each(['sign out', 'switch account', 'logout', 'log out'])(
    'Settings search for "%s" lands on the sign-in card through the real tab',
    async query => {
      const nav = vi.fn()
      const provider = createSettingsProvider(nav as unknown as NavigateFunction, {
        decisionsEnabled: true,
        tipsEnabled: true,
        updateSwitches: { app: true, gateway: true },
      })
      const results = await Promise.resolve(provider.search(query))
      const hit = results.find(r => r.id === `settings:${KIRO_SIGN_IN_SETTING_ID}`)
      expect(hit, `no sign-in hit for "${query}"`).toBeTruthy()
      // Among the first results a user sees, not buried.
      expect(results.indexOf(hit!)).toBeLessThan(5)
      hit!.onActivate?.()
      const route = nav.mock.calls[0][0] as string

      renderAt(route)
      const anchor = await screen.findByTestId('kiro-sign-in-card', {}, LAZY_TAB)
      await waitFor(() => expect(anchor.scrollIntoView).toHaveBeenCalledTimes(1), LAZY_TAB)
      await waitFor(() => expect(loc()).toBe('/settings/kiro-account'))
    },
  )
})
