/**
 * Settings > Developer > Feature previews: MCP events and the previews that need it.
 *
 * MCP events is a plain switch. A dependent (Slack v2, Bot messaging) is disabled while MCP events is off, says so, and links to the MCP events
 * row; a dependent saved on reads as off without its saved value being touched.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../../api/client'
import { FeaturePreviewsSection, resetSlackV2AtLoadForTests } from './FeaturePreviewsSection'
import { applyLockedControls } from '../../utils/editionLocks'
import { registerGuideLinkOpener } from '../../guide/guideLinkEvents'
import { SETTINGS_REGISTRY } from '../../components/commandPalette/settingsRegistry.gen'
import { PREVIEW_BOT_MESSAGING, PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, previewMissing } from '../../utils/previewFlags'

const SLACK = 'Give each bot its own Slack app and full Slack tools'
const BOT_MESSAGING = 'Bot messaging'
const BASE = 'MCP events'

function renderSection() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })}>
      <MemoryRouter initialEntries={['/settings/developer/feature-previews']}>
        <FeaturePreviewsSection />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function serverPreviews(previews: Record<string, boolean>) {
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { feature_previews: previews } } as never)
}

beforeEach(() => {
  localStorage.clear()
  applyLockedControls([])
  resetSlackV2AtLoadForTests()
  vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: false } as never)
  serverPreviews({})
  vi.spyOn(api, 'sharedCrewPreview').mockResolvedValue(null as never)
  vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
  vi.spyOn(api, 'status').mockResolvedValue({ slack_v2_configured: true } as never)
  vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue({
    enabled: false, endpoint: '', configured_endpoint: '', permits: false,
  })
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('Feature previews: MCP events and its dependents', () => {
  it('with MCP events off, Slack v2 is disabled and says what it needs', async () => {
    renderSection()
    const slack = await screen.findByRole('switch', { name: SLACK })
    expect(slack).toHaveAttribute('aria-disabled', 'true')
    expect(slack).toHaveAttribute('aria-checked', 'false')
    const line = screen.getByTestId('slack-v2-needs-mcp-events')
    expect(line).toHaveTextContent('Needs MCP events. Turn that on first.')
    const bm = screen.getByRole('switch', { name: BOT_MESSAGING })
    expect(bm).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId('bot-messaging-needs-mcp-events')).toHaveTextContent('Needs MCP events. Turn that on first.')
    expect(screen.getAllByRole('link', { name: 'Go to MCP events' })).toHaveLength(2)
    // The base is a normal switch: it says nothing about its dependents.
    expect(screen.getByRole('switch', { name: BASE })).not.toHaveAttribute('aria-disabled', 'true')
  })

  it('a flip of MCP events the gateway has not applied asks for a restart', async () => {
    vi.spyOn(api, 'status').mockResolvedValue({ mcp_events_at_start: false, slack_v2_configured: true } as never)
    const restart = vi.spyOn(api, 'restartGateway').mockResolvedValue({} as never)
    renderSection()
    const base = await screen.findByRole('switch', { name: BASE })
    expect(screen.queryByTestId('mcp-events-restart')).toBeNull()
    await act(async () => { base.click() })
    expect(await screen.findByTestId('mcp-events-restart')).toHaveTextContent('If chats are running, you are asked before they stop.')
    await act(async () => { screen.getByTestId('mcp-events-restart-button').click() })
    await waitFor(() => expect(screen.queryByTestId('mcp-events-restart')).toBeNull())
    expect(restart).toHaveBeenCalledTimes(1)
    // The confirmation is under the row that asked, never under Slack v2.
    expect(await screen.findByTestId('mcp-events-restarted')).toHaveTextContent('Restarted.')
    expect(screen.queryByTestId('slack-v2-restarted')).toBeNull()
  })

  it('turning MCP events on enables Slack v2', async () => {
    renderSection()
    const base = await screen.findByRole('switch', { name: BASE })
    await act(async () => { base.click() })
    expect(base).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('switch', { name: SLACK })).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByTestId('slack-v2-needs-mcp-events')).toBeNull()
    expect(screen.getByRole('switch', { name: BOT_MESSAGING })).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByTestId('bot-messaging-needs-mcp-events')).toBeNull()
  })

  it('turning Bot messaging on shows that it needs a restart', async () => {
    localStorage.setItem(PREVIEW_MCP_EVENTS, '1')
    serverPreviews({ mcp_events: true })
    renderSection()
    const bm = await screen.findByRole('switch', { name: BOT_MESSAGING })
    const row = () => bm.closest('[data-setting-row], label, div')?.parentElement ?? document.body
    expect(within(row()).queryByTestId('restart-required-badge')).toBeNull()
    await act(async () => { bm.click() })
    expect(within(row()).getByTestId('restart-required-badge')).toBeInTheDocument()
  })

  it('a reload after an unapplied Bot messaging flip still asks for a restart', async () => {
    // Saved on, but the gateway started without it: the badge comes from the
    // gateway's answer, not from this page's first read.
    localStorage.setItem(PREVIEW_MCP_EVENTS, '1')
    localStorage.setItem(PREVIEW_BOT_MESSAGING, '1')
    serverPreviews({ mcp_events: true, bot_messaging: true })
    vi.spyOn(api, 'status').mockResolvedValue({ slack_v2_configured: true, mcp_events_at_start: true, bot_messaging_at_start: false } as never)
    renderSection()
    const bm = await screen.findByRole('switch', { name: BOT_MESSAGING })
    expect(bm).toHaveAttribute('aria-checked', 'true')
    const row = () => bm.closest('[data-setting-row], label, div')?.parentElement ?? document.body
    await waitFor(() => expect(within(row()).getByTestId('restart-required-badge')).toBeInTheDocument())
  })

  it('a Bot messaging saved on with MCP events off reads as off and keeps its saved value', async () => {
    localStorage.setItem(PREVIEW_BOT_MESSAGING, '1')
    serverPreviews({ bot_messaging: true })
    renderSection()
    const bm = await screen.findByRole('switch', { name: BOT_MESSAGING })
    expect(bm).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByTestId('bot-messaging-needs-mcp-events')).toHaveTextContent('Saved on, but off until MCP events is on.')
    expect(localStorage.getItem(PREVIEW_BOT_MESSAGING)).toBe('1')
    await act(async () => { screen.getByRole('switch', { name: BASE }).click() })
    await waitFor(() => expect(screen.getByRole('switch', { name: BOT_MESSAGING })).toHaveAttribute('aria-checked', 'true'))
  })

  it('a Slack v2 saved on with MCP events off reads as off and keeps its saved value', async () => {
    localStorage.setItem(PREVIEW_SLACK_V2, '1')
    serverPreviews({ slack_v2: true })
    const patch = vi.spyOn(api, 'patchConfig')
    renderSection()
    const slack = await screen.findByRole('switch', { name: SLACK })
    expect(slack).toHaveAttribute('aria-disabled', 'true')
    expect(slack).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByTestId('slack-v2-needs-mcp-events')).toHaveTextContent('Saved on, but off until MCP events is on.')
    // Nothing flips the stored switch for the person.
    expect(localStorage.getItem(PREVIEW_SLACK_V2)).toBe('1')
    expect(patch).not.toHaveBeenCalled()
    // Turning the base back on puts the saved value back in force.
    await act(async () => { screen.getByRole('switch', { name: BASE }).click() })
    await waitFor(() => expect(screen.getByRole('switch', { name: SLACK })).toHaveAttribute('aria-checked', 'true'))
  })

  it('the link is a guide link to the MCP events setting', async () => {
    const opened: string[] = []
    const unregister = registerGuideLinkOpener(href => { opened.push(href) })
    try {
      renderSection()
      const [link] = await screen.findAllByRole('link', { name: 'Go to MCP events' })
      expect(link).toHaveAttribute('href', '/go/setting/developer.mcp-events')
      await act(async () => { link.click() })
      // The guide takes the press: its spotlight scrolls, focuses and highlights.
      expect(opened).toEqual(['/go/setting/developer.mcp-events'])
    } finally {
      unregister()
    }
  })

  it('the MCP events row is a guidable setting the link can name', () => {
    const entry = SETTINGS_REGISTRY.find(e => e.id === 'developer.mcp-events')
    expect(entry?.settingId).toBe('developer.mcp-events')
    expect(entry?.labelKey).toBe('pages.developer.featurePreviewsTab.mcp_events')
  })
})

describe('previewMissing: the prerequisite table', () => {
  it.each([
    [false, false, false],
    [false, true, false],
    [false, true, true],
    [true, false, true],
    [true, true, true],
    [true, false, false],
  ])('base %s, slack %s, bot messaging %s', (base, slack, bm) => {
    const saved: Record<string, boolean> = { [PREVIEW_MCP_EVENTS]: base, [PREVIEW_SLACK_V2]: slack, [PREVIEW_BOT_MESSAGING]: bm }
    const on = (flag: string) => saved[flag] === true && previewMissing(flag, f => saved[f] === true).length === 0
    expect(on(PREVIEW_MCP_EVENTS)).toBe(base)
    expect(on(PREVIEW_SLACK_V2)).toBe(slack && base)
    expect(on(PREVIEW_BOT_MESSAGING)).toBe(bm && base)
    expect(previewMissing(PREVIEW_SLACK_V2, f => saved[f] === true)).toEqual(base ? [] : [PREVIEW_MCP_EVENTS])
  })
})
