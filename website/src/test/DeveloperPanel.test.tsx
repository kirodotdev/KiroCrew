/**
 * Settings > Developer tab (DeveloperPanel).
 *
 * Contract under test:
 * - The tab is a SubNav: Feature Previews first, then the internals pages
 *   (Logs, System, Telemetry, Storage, Memory, Config, Debug Tools, Archive),
 *   every one listed with no consent gate in front of it
 * - MCP Management is not one of them: its old page key redirects to
 *   the MCP Servers page
 * - There is no Developer Mode toggle and no Updates section
 * - The Feature Previews page holds the grouped preview cards, then Developer
 *   Tools, Agent MCP servers and (desktop only) Gateway
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { DeveloperPanel } from '../pages/settings/DeveloperPanel'
import { api } from '../api/client'

function LocationProbe() {
  const loc = useLocation()
  return <div data-testid="loc">{loc.pathname + loc.search + loc.hash}</div>
}

// The Feature Previews section this panel mounts carries one card whose switch is
// backend config (Decisions), so the panel reads the shared
// `['kirocrewConfig']` cache and needs a provider. `retry: false` keeps the
// stubbed read from being retried after a test ends.
function renderPanel(path = '/settings/developer/feature-previews') {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <DeveloperPanel basePath="/settings" />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>
  )
}

const PAGES = ['Feature Previews', 'Logs', 'System', 'Telemetry', 'Storage', 'Config', 'Debug tools', 'Archive']

describe('DeveloperPanel', () => {
  beforeEach(() => {
    // Stubbed rather than left to reach the network: every case here is about the
    // panel's own sections, and a real config read cannot succeed under vitest.
    // `decisionsCard.test.tsx` owns that card's states.
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({} as never)
    // The Chats that act on their own section reads the gateway's start values.
    vi.spyOn(api, 'status').mockResolvedValue({} as never)
  })

  // The Feature Previews page lazy-loads its last sections: a test that ends
  // before they resolve leaves their load outside act(), so wait for the last one.
  afterEach(async () => {
    if (!document.querySelector('[data-setting-key="feature-previews-section"]')) return
    // Explicit timeouts: a lazy chunk on a loaded shard can take past the 1 s default.
    await screen.findByRole('switch', { name: 'Let tools on this computer message a chat on their own' }, { timeout: 5000 })
    await screen.findByRole('switch', { name: 'Let agents control your other sessions' }, { timeout: 5000 })
    await waitFor(() => expect(api.status).toHaveBeenCalled(), { timeout: 5000 })
  })

  it('has no Developer Mode toggle and no Updates section', () => {
    renderPanel()
    expect(screen.queryByText('Developer Mode')).not.toBeInTheDocument()
    expect(screen.queryByText('Open Developer page')).not.toBeInTheDocument()
    expect(screen.queryByText('Updates')).not.toBeInTheDocument()
  })

  it('lists Feature Previews first, then every internals page', () => {
    renderPanel()
    const list = screen.getByRole('listbox', { name: 'Developer' })
    const names = within(list).getAllByRole('option').map(o => o.textContent?.trim())
    expect(names).toEqual(PAGES)
  })

  it('sends the old MCP Management page key to the Sharing view of the MCP Servers page', async () => {
    renderPanel('/settings/developer/mcp-pool')
    await waitFor(() =>
      expect(screen.getByTestId('loc').textContent).toBe('/capabilities?tab=mcp-servers&view=sharing'),
    )
  })

  it('choosing a page navigates to its path segment', () => {
    renderPanel()
    fireEvent.click(screen.getByRole('option', { name: 'Storage' }))
    expect(screen.getByTestId('loc').textContent).toBe('/settings/developer/storage')
  })

  describe('Feature Previews section', () => {
    // The cards moved here from the standalone Developer page's own tab. The
    // per-card behaviour (fail-closed reads, ingress links, one key per flag) is
    // pinned in previewSurfaces.test.tsx against the section in isolation; this
    // pins that DeveloperPanel actually MOUNTS it on its Feature Previews page.
    beforeEach(() => { localStorage.removeItem('mc-preview-artifact-deploy') })

    it('renders the preview toggles under their group headings', () => {
      renderPanel()
      for (const name of ['Crew and bots', 'Channels and integrations', 'Chats and Dashboards', 'Engines and Workspaces', 'Publishing and Sign-in']) {
        expect(screen.getByRole('heading', { name })).toBeInTheDocument()
      }
      // The old separate Bots section is gone: its switch is a Crew and bots row.
      expect(screen.queryByRole('heading', { name: 'Bots' })).toBeNull()
      expect(screen.getByRole('switch', { name: 'Artifact Deploy' })).toHaveAttribute('aria-checked', 'false')
      expect(screen.queryByRole('switch', { name: 'Bots' })).toBeNull()
      expect(screen.getByRole('switch', { name: 'Chat on a crew' })).toHaveAttribute('aria-checked', 'false')
    })

    it('orders the preview groups first, then Developer Tools', () => {
      // The desktop-only Gateway switch (when present) comes last.
      renderPanel()
      const headings = screen.getAllByRole('heading').map(h => h.textContent)
      expect(headings.indexOf('Crew and bots')).toBeGreaterThanOrEqual(0)
      // Channels and integrations sits right after Crew and bots, before Chats and Dashboards.
      expect(headings.indexOf('Channels and integrations')).toBe(headings.indexOf('Crew and bots') + 1)
      expect(headings.indexOf('Channels and integrations')).toBeLessThan(headings.indexOf('Chats and Dashboards'))
      expect(headings.indexOf('Publishing and Sign-in')).toBeLessThan(headings.indexOf('Developer Tools'))
    })

    it('flipping a preview writes its own flag and offers the hidden page', () => {
      renderPanel()
      fireEvent.click(screen.getByRole('switch', { name: 'Artifact Deploy' }))
      expect(localStorage.getItem('mc-preview-artifact-deploy')).toBe('1')
      fireEvent.click(screen.getByText('Open Artifact Deploy'))
      expect(screen.getByTestId('loc').textContent).toBe('/deploy')
    })
  })

  describe('Automatic cards', () => {
    it('has its own card outside Feature Previews, off by default', async () => {
      renderPanel()
      const sw = await screen.findByRole('switch', { name: /automatic cards for all sessions/i })
      expect(screen.getByTestId('developer-automatic-cards')).toContainElement(sw)
      expect(sw).toHaveAttribute('aria-checked', 'false')
      const previews = document.querySelector('[data-setting-key="feature-previews-section"]')
      expect(previews).not.toBeNull()
      expect(previews!.contains(sw)).toBe(false)
    })
  })

  describe('Gateway section', () => {
    type LocalGatewayAPI = { get(): Promise<boolean>; set(enabled: boolean): Promise<boolean> }
    const installBridge = (api: LocalGatewayAPI) => {
      ;(window as unknown as { localGatewayAPI?: LocalGatewayAPI }).localGatewayAPI = api
    }
    afterEach(() => {
      delete (window as unknown as { localGatewayAPI?: LocalGatewayAPI }).localGatewayAPI
    })

    it('is absent without the desktop bridge', () => {
      // A browser tab and the PWA have no gateway of their own to start, so the
      // control must not appear at all rather than appear and do nothing.
      renderPanel()
      expect(screen.queryByText('Gateway')).not.toBeInTheDocument()
      expect(screen.queryByRole('switch', { name: 'Run a local gateway' })).not.toBeInTheDocument()
    })

    it('renders the toggle in the desktop app and writes the flip through', async () => {
      const set = vi.fn(() => Promise.resolve(false))
      installBridge({ get: () => Promise.resolve(true), set })
      renderPanel()

      const toggle = await screen.findByRole('switch', { name: 'Run a local gateway' })
      await waitFor(() => expect(toggle).toBeChecked())
      fireEvent.click(toggle)
      expect(set).toHaveBeenCalledWith(false)
      await waitFor(() => expect(toggle).not.toBeChecked())
    })

    it('names the tunnel prerequisite and links the guide that sets it up (#3810)', async () => {
      // "Off" only works when something else already answers on this app's
      // port; the app never opens that forward, so the row must say so before
      // the user flips it, not after the next launch fails.
      installBridge({ get: () => Promise.resolve(true), set: vi.fn(() => Promise.resolve(false)) })
      renderPanel()
      await screen.findByRole('switch', { name: 'Run a local gateway' })
      // The visible line names the prerequisite and the cost of skipping it. A
      // Remote Crew connection is "a crew on another machine" too, so a line
      // that only says that reads as permission to turn this off.
      expect(
        screen.getByText(
          'Leave it on unless “Set Remote Host…” and a tunnel already reach a crew. Otherwise the app cannot connect.',
        ),
      ).toBeInTheDocument()
      expect(screen.queryByText(/connects to a crew on another machine/)).not.toBeInTheDocument()
      expect(screen.getByTitle(/^Starts a gateway on this machine when the app opens\./)).toBeInTheDocument()
      // A hand-run tunnel alone is refused as a foreign holder (#3810 review),
      // so the copy must say the crew is saved for the port AND name where
      // the app-held tunnel is switched on.
      expect(screen.getByTitle(/“Set Remote Host…” in the Connection menu/)).toBeInTheDocument()
      expect(screen.getByTitle(/Keep an SSH tunnel to this crew open/)).toBeInTheDocument()
      expect(screen.getByTitle(/Settings → Remote Crew connections stop when this is off/)).toBeInTheDocument()
      const link = screen.getByRole('link', { name: /How to set up an SSH tunnel/ })
      expect(link).toHaveAttribute(
        'href',
        'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/remote-and-mobile.md#ssh-tunnel-laptop',
      )
      expect(link).toHaveAttribute('target', '_blank')
    })
  })
})
