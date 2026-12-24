/**
 * Tests for the Settings page tab roster.
 *
 * Asserts SettingsPage *lists* its tabs (panel tests only cover the panels).
 * The Browser tab is present; there is no Provider tab because KiroCrew has a
 * single KiroACP / kiro-cli provider with nothing to select.
 *
 * The five chat integrations live under ONE Channels tab (rows inside
 * ChannelsPanel), the sidebar carries Preferences/System group headers, and
 * legacy ?tab=slack style deep links remap to ?tab=channels&channel=slack.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// Stub the heavy panels — we are testing the tab roster, not panel internals.
// Kiro account is the first tab, so an address with no tab of its own lands there.
vi.mock('../pages/developer/KiroAccountPanel', () => ({ KiroAccountPanel: () => <div data-testid="kiro-account-panel" /> }))
vi.mock('../pages/settings/GeneralSettings', () => ({ GeneralSettings: () => <div data-testid="general-settings" /> }))
vi.mock('../pages/settings/ImportPanel', () => ({ ImportPanel: () => null }))
vi.mock('../pages/settings/MemoryPanel', () => ({ MemoryPanel: () => <div data-testid="memory-panel" /> }))
vi.mock('../pages/settings/ChatPanel', () => ({ ChatPanel: () => <div data-testid="chat-panel" /> }))
vi.mock('../pages/settings/DisplayPanel', () => ({ DisplayPanel: () => <div data-testid="display-panel" /> }))
vi.mock('../pages/settings/BrowserPanel', () => ({ BrowserPanel: () => <div data-testid="browser-panel" /> }))
// MANDATORY, not tidiness: the `../api/client` mock below exposes a FIXED method
// set, so an unmocked ComputerUsePanel calling api.getComputerUseConfig() would
// throw during render.
vi.mock('../pages/settings/ComputerUsePanel', () => ({ ComputerUsePanel: () => <div data-testid="computer-use-panel" /> }))
vi.mock('../pages/settings/SessionEnvironmentsCard', () => ({ SessionEnvironmentsCard: () => <div data-testid="session-environments-panel" /> }))
vi.mock('../pages/settings/ConnectedServerEnvironments', () => ({ default: () => <div data-testid="connected-server-environments" /> }))
// Whether this build shows Kiro Crew Servers: hidden unless a test offers them.
const connectedServersState = vi.hoisted(() => ({ hidden: true }))
vi.mock('../hooks/useConnectedServers', async (importOriginal) => ({
  ...await importOriginal<typeof import('../hooks/useConnectedServers')>(),
  useConnectedServers: () => ({ hidden: connectedServersState.hidden, loading: false, servers: [], error: null }),
}))
vi.mock('../pages/settings/WebhooksPanel', () => ({ WebhooksPanel: () => <div data-testid="webhooks-panel" /> }))
vi.mock('../pages/settings/InstancesPanel', () => ({ InstancesPanel: () => <div data-testid="instances-panel" /> }))
vi.mock('../pages/settings/SecurityPanel', () => ({ SecurityPanel: () => <div data-testid="security-panel" /> }))
vi.mock('../pages/settings/PrivacyPanel', () => ({ PrivacyPanel: () => <div data-testid="privacy-panel" /> }))
vi.mock('../pages/settings/NotificationsPanel', () => ({ NotificationsPanel: () => <div data-testid="notifications-panel" /> }))
vi.mock('../pages/settings/SlackPanel', () => ({ SlackPanel: () => <div data-testid="slack-panel" /> }))
vi.mock('../pages/settings/DiscordPanel', () => ({ DiscordPanel: () => <div data-testid="discord-panel" /> }))
vi.mock('../pages/settings/TelegramPanel', () => ({ TelegramPanel: () => <div data-testid="telegram-panel" /> }))
vi.mock('../pages/settings/WebexPanel', () => ({ WebexPanel: () => <div data-testid="webex-panel" /> }))
vi.mock('../pages/settings/WeComPanel', () => ({ WeComPanel: () => <div data-testid="wecom-panel" /> }))
vi.mock('../pages/settings/TeamsPanel', () => ({ TeamsPanel: () => <div data-testid="teams-panel" /> }))
vi.mock('../pages/settings/DeveloperPanel', () => ({ DeveloperPanel: () => <div data-testid="developer-panel" /> }))
// Stubbed for the same reason the others are, plus one of its own: the real
// panel's release notes call api.releases(), which the fixed method set below
// does not carry.
// Mocked so a test can prove the hidden Advanced panel never mounts.
vi.mock('../pages/settings/AdvancedPanel', () => ({ AdvancedPanel: () => <div data-testid="advanced-panel" /> }))
vi.mock('../pages/settings/AboutPanel', () => ({ AboutPanel: () => <div data-testid="about-panel" /> }))

// ChannelsPanel renders real (it owns the remap target) — silence its status
// queries with deterministic configs so no real fetch fires.
vi.mock('../api/client', () => ({
  api: {
    getSlackConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getDiscordConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getTelegramConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getWebexConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    getWeComConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
    // ChannelsPanel gates each channel on the `channels` governance policy;
    // all-permitted default so the remap tests see the editable panel render.
    getGovernanceChannels: vi.fn().mockResolvedValue({
      slack: true, discord: true, telegram: true, webex: true, wecom: true, teams: true,
    }),
    getTeamsConfig: vi.fn().mockResolvedValue({ connected: false, configured: false }),
  },
}))

vi.mock('../store', () => ({ useAppSelector: () => '1.0.0' }))

// SidePanelLayout → useIsMobile reads window.matchMedia at module load; jsdom lacks it.
if (!window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
}

import SettingsPage from '../pages/SettingsPage'
import { PREVIEW_SESSION_ENVIRONMENTS, PREVIEW_WEBHOOKS, setPreviewFlag } from '../utils/previewFlags'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'

// The Webhooks tab is preview-gated and the gate reads real localStorage, so a
// flag left set by one test would decide another test's roster.
beforeEach(() => {
  localStorage.removeItem(PREVIEW_WEBHOOKS)
  localStorage.removeItem(PREVIEW_SESSION_ENVIRONMENTS)
})

function LocationProbe() {
  const loc = useLocation()
  return <div data-testid="loc">{loc.pathname + loc.search}</div>
}

function renderAt(route: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
        <SettingsPage />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('SettingsPage tabs', () => {
  it('lists no Advanced tab, and its old address opens the first tab instead', async () => {
    renderAt('/settings/advanced')
    expect(screen.queryByRole('button', { name: 'Advanced' })).not.toBeInTheDocument()
    expect(screen.queryByTestId('advanced-panel')).not.toBeInTheDocument()
    // Lazy chunk: the first tab's panel arrives after its import resolves.
    expect(await screen.findByTestId('kiro-account-panel', {}, { timeout: 5000 })).toBeInTheDocument()
  })

  it('gives Settings search no entry that opens the Advanced page', () => {
    expect(SETTINGS_REGISTRY.filter(e => e.tab === 'advanced')).toEqual([])
  })

  it('keeps Session Environments hidden without its preview, even with servers connected', () => {
    connectedServersState.hidden = false
    try {
      renderAt('/settings/session-environments')
      expect(screen.queryByRole('button', { name: 'Session Environments' })).not.toBeInTheDocument()
      expect(screen.queryByTestId('connected-server-environments')).not.toBeInTheDocument()
      expect(screen.queryByTestId('session-environments-panel')).not.toBeInTheDocument()
    } finally {
      connectedServersState.hidden = true
    }
  })

  it('hides Session Environments and its deep link until enabled', () => {
    renderAt('/settings/session-environments')
    expect(screen.queryByRole('button', { name: 'Session Environments' })).not.toBeInTheDocument()
    expect(screen.queryByTestId('session-environments-panel')).not.toBeInTheDocument()
  })

  it('reacts to opt-in without reload and opens the dedicated settings panel', async () => {
    renderAt('/settings/developer')
    act(() => setPreviewFlag(PREVIEW_SESSION_ENVIRONMENTS, true))
    fireEvent.click(screen.getByRole('button', { name: 'Session Environments' }))
    // The card is a lazy chunk, fetched once its tab opens: the wait names that boundary.
    expect(await screen.findByTestId('session-environments-panel', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.queryByTestId('developer-panel')).not.toBeInTheDocument()
    act(() => setPreviewFlag(PREVIEW_SESSION_ENVIRONMENTS, false))
    expect(screen.queryByRole('button', { name: 'Session Environments' })).not.toBeInTheDocument()
    expect(screen.queryByTestId('session-environments-panel')).not.toBeInTheDocument()
  })

  it('opens a bookmarked Session Environments tab when enabled', async () => {
    localStorage.setItem(PREVIEW_SESSION_ENVIRONMENTS, '1')
    renderAt('/settings/session-environments')
    // A real async chain: the React.lazy import of the card resolves, then Suspense
    // renders it. findBy*'s 1000ms default can lose that under coverage load.
    expect(await screen.findByTestId('session-environments-panel', {}, { timeout: 5000 })).toBeInTheDocument()
  })

  it('updates Session Environments visibility when another browser tab toggles it', () => {
    renderAt('/settings/developer')
    act(() => {
      localStorage.setItem(PREVIEW_SESSION_ENVIRONMENTS, '1')
      window.dispatchEvent(new StorageEvent('storage', { key: PREVIEW_SESSION_ENVIRONMENTS, newValue: '1' }))
    })
    expect(screen.getByRole('button', { name: 'Session Environments' })).toBeInTheDocument()
    act(() => {
      localStorage.removeItem(PREVIEW_SESSION_ENVIRONMENTS)
      window.dispatchEvent(new StorageEvent('storage', { key: PREVIEW_SESSION_ENVIRONMENTS, newValue: null }))
    })
    expect(screen.queryByRole('button', { name: 'Session Environments' })).not.toBeInTheDocument()
  })
  it('lists the Browser tab (restored after the aaf7cfe revert)', () => {
    renderAt('/settings')
    expect(screen.getByText('Browser')).toBeInTheDocument()
  })

  it('does not list a Provider tab (KiroACP is the only provider)', () => {
    renderAt('/settings')
    expect(screen.queryByText('Provider')).not.toBeInTheDocument()
  })

  it('renders the BrowserPanel when the browser tab is active', async () => {
    renderAt('/settings?tab=browser')
    // Lazy chunk: the panel arrives after its import resolves.
    expect(await screen.findByTestId('browser-panel', {}, { timeout: 5000 })).toBeInTheDocument()
  })

  it('lists no Releases tab: the release notes live at the foot of About', () => {
    renderAt('/settings')
    expect(screen.queryByRole('button', { name: 'Releases' })).not.toBeInTheDocument()
    expect(screen.getByText('About')).toBeInTheDocument()
  })

  it.each([
    ['/settings/releases', '/settings/about?release=notes'],
    ['/settings?tab=releases', '/settings/about?release=notes'],
    ['/settings/releases/0.12.0', '/settings/about?release=0.12.0'],
    ['/settings/releases/0.12.0?from=link', '/settings/about?from=link&release=0.12.0'],
  ])('sends the old Releases address %s to About', async (from, to) => {
    renderAt(from)
    expect(await screen.findByTestId('about-panel')).toBeInTheDocument()
    expect(screen.getByTestId('loc')).toHaveTextContent(to)
  })

  it('drops an opened release when the reader leaves About through the rail', async () => {
    renderAt('/settings/about?release=0.9.0')
    await screen.findByTestId('about-panel')
    fireEvent.click(screen.getByText('Computer Use'))
    expect(screen.getByTestId('loc')).toHaveTextContent(/^\/settings\/computer-use$/)
    fireEvent.click(screen.getByText('About'))
    expect(screen.getByTestId('loc')).toHaveTextContent(/^\/settings\/about$/)
  })

  it('pages the Browser tab rather than containing it', async () => {
    renderAt('/settings?tab=browser')
    // Lazy chunk: wait for the import rather than relying on an earlier test warming it.
    expect((await screen.findByTestId('browser-panel', {}, { timeout: 5000 })).parentElement!.className).toContain('pb-8')
  })

  it('hides the Webhooks tab while its preview flag is off', () => {
    // Inbound webhooks is preview-gated AND `hiddenFromNav`, so this tab is its
    // only advertised home. The rail and palette apply the gate via
    // `getAdvertisedSurfaces()`, which never sees a hiddenFromNav surface — so
    // without the gate here an unreleased page would be listed for everyone.
    localStorage.removeItem(PREVIEW_WEBHOOKS)
    renderAt('/settings')
    expect(screen.queryByText('Webhooks')).not.toBeInTheDocument()
  })

  it('lists the Webhooks tab once its preview flag is on', () => {
    localStorage.setItem(PREVIEW_WEBHOOKS, '1')
    renderAt('/settings')
    expect(screen.getByText('Webhooks')).toBeInTheDocument()
  })

  it('lists the Computer Use tab', () => {
    renderAt('/settings')
    expect(screen.getByText('Computer Use')).toBeInTheDocument()
  })

  it('renders the ComputerUsePanel when the computer-use tab is active', () => {
    renderAt('/settings?tab=computer-use')
    expect(screen.getByTestId('computer-use-panel')).toBeInTheDocument()
  })

  it('lists the Privacy tab and renders its durable disclosure surface', () => {
    renderAt('/settings?tab=privacy')
    expect(screen.getByRole('button', { name: 'Privacy' })).toBeInTheDocument()
    expect(screen.getByTestId('privacy-panel')).toBeInTheDocument()
  })

  it('lists a single Messaging Channels tab instead of per-channel tabs', () => {
    renderAt('/settings')
    expect(screen.getByText('Messaging Channels')).toBeInTheDocument()
    // The five integrations are rows inside the Channels tab, not sidebar tabs.
    for (const name of ['Discord', 'Telegram', 'Webex', 'WeCom']) {
      expect(screen.queryByText(name)).not.toBeInTheDocument()
    }
  })

  it('renders Preferences and System group headers in the sidebar', () => {
    renderAt('/settings')
    expect(screen.getByText('Preferences')).toBeInTheDocument()
    expect(screen.getByText('System')).toBeInTheDocument()
  })

  it('renders the channel list when the channels tab is active', () => {
    renderAt('/settings?tab=channels')
    for (const name of ['Slack', 'Discord', 'Telegram', 'Webex', 'WeCom']) {
      expect(screen.getByText(name)).toBeInTheDocument()
    }
  })

  it('remaps legacy ?tab=discord to the channels tab with discord selected', async () => {
    renderAt('/settings?tab=discord')
    expect(await screen.findByTestId('discord-panel')).toBeInTheDocument()
  })

  it('remaps legacy ?tab=slack to the channels tab with slack selected', async () => {
    renderAt('/settings?tab=slack')
    expect(await screen.findByTestId('slack-panel')).toBeInTheDocument()
  })

  it('sends an old bare ?view=memory link to Settings > Memory', () => {
    renderAt('/settings?view=memory&store=team&focus=lessons')
    expect(screen.getByTestId('loc').textContent).toBe('/settings/memory?store=team&focus=lessons')
  })

  it('drops the memory store and focus when the rail picks another tab', () => {
    renderAt('/settings/memory?store=team&focus=lessons')
    fireEvent.click(screen.getByRole('button', { name: 'General' }))
    expect(screen.getByTestId('loc').textContent).toBe('/settings/general')
  })

  it('remaps legacy ?tab=wecom to the channels tab with wecom selected', async () => {
    renderAt('/settings?tab=wecom')
    expect(await screen.findByTestId('wecom-panel')).toBeInTheDocument()
  })
})
