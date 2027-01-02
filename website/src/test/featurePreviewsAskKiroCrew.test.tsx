/**
 * Settings > Developer > Feature Previews: "Ask Kiro Crew", the desktop agent on
 * macOS. Off by default; its switch is `dashboard.feature_previews.ask_kiro_crew`.
 * The desktop app holds the shortcut and the menu bar item itself, so it is asked
 * to read the switch again once the gateway has saved a change, never before.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../api/client'
import { DESKTOP_AGENT_CONFIG_QUERY_KEY } from '../api/desktopAgentStateQuery'
import { useDesktopAgentOffered } from '../hooks/useDesktopAgent'
import { __resetPreviewFlagServerSyncForTests, usePreviewFlagServerSync } from '../hooks/usePreviewFlagServerSync'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { PREVIEW_ASK_KIRO_CREW, previewFlagConfigPath } from '../utils/previewFlags'
import { applyLockedControls } from '../utils/editionLocks'

const PATH = previewFlagConfigPath(PREVIEW_ASK_KIRO_CREW)
/** A wait on the whole chain: the config read, the saved value's effect, the app's answer. */
const CHAIN = { timeout: 10_000 }

/** The gateway's saved switch, and the app's answer from it, as the shell reads it. */
let saved: unknown
/** What the app answers instead, for an app that does not read the switch. */
let appOffers: boolean | null
/** Holds the gateway's answer to a write until the test lets it save. */
let write: Promise<void> | null
/** Whether the app spawned the gateway; undefined for an app that does not say. */
let owned: boolean | undefined
let getConfig: ReturnType<typeof vi.fn>

function Offered() {
  return <output data-testid="offered">{useDesktopAgentOffered() ? 'yes' : 'no'}</output>
}

function WithSync() {
  usePreviewFlagServerSync()
  return <><FeaturePreviewsSection /><Offered /></>
}

function renderSection() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/settings']}>
        <WithSync />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return qc
}

const row = () => screen.getByRole('switch', { name: 'Ask Kiro Crew' })
const offered = () => screen.getByTestId('offered').textContent

beforeEach(() => {
  localStorage.clear()
  applyLockedControls([])
  __resetPreviewFlagServerSyncForTests()
  saved = undefined
  appOffers = null
  write = null
  owned = true
  getConfig = vi.fn(async () => ({ enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: appOffers ?? (owned !== false && saved === true), ...(owned === undefined ? {} : { owned }) }))
  window.desktopAgentAPI = { getConfig } as unknown as DesktopAgentAPI
  vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
  vi.spyOn(api, 'kirocrewConfig').mockImplementation(async () => ({ dashboard: { feature_previews: { ask_kiro_crew: saved } } }) as never)
  vi.spyOn(api, 'patchConfig').mockImplementation(async (path: string, value: unknown) => {
    if (write) await write
    if (path === PATH) saved = value
    return {} as never
  })
  vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue({
    enabled: false, endpoint: '', configured_endpoint: 'https://api.typesafe.ai/v1/systemone', permits: false,
  })
})

afterEach(() => {
  cleanup()
  act(() => { __resetPreviewFlagServerSyncForTests() })
  applyLockedControls([])
  localStorage.clear()
  delete window.desktopAgentAPI
  vi.restoreAllMocks()
})

describe('Feature previews: Ask Kiro Crew', () => {
  it('in the Mac desktop app reads off by default, can be turned on, and carries the id the desktop app links to', async () => {
    renderSection()
    await waitFor(() => expect(getConfig).toHaveBeenCalled(), CHAIN)
    expect(PATH).toBe('dashboard.feature_previews.ask_kiro_crew')
    expect(row()).toHaveAttribute('aria-checked', 'false')
    const anchor = row().closest('[data-setting-id="developer.ask-kiro-crew"]')
    expect(anchor).not.toBeNull()
    expect(screen.queryByText('Mac desktop app only')).toBeNull()
    await waitFor(() => expect(row()).not.toHaveAttribute('aria-disabled', 'true'), CHAIN)
    expect(offered()).toBe('no')
    expect(screen.queryByTestId('ask-kiro-crew-setup-link')).toBeNull()
  })

  it('cannot be turned on before the app has said whose gateway this is, and says nothing yet', async () => {
    let answer = (_config: unknown) => {}
    getConfig.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    renderSection()
    await waitFor(() => expect(getConfig).toHaveBeenCalled(), CHAIN)
    expect(row()).toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByText('Mac desktop app only')).toBeNull()
    await act(async () => { row().click() })
    expect(api.patchConfig).not.toHaveBeenCalled()
    await act(async () => { answer({ enabled: false, hotkey: '', suggested: 'Alt+Space', offered: false, owned: true }) })
    await waitFor(() => expect(row()).not.toHaveAttribute('aria-disabled', 'true'), CHAIN)
  })

  it('an app from before the preview says it with offered', async () => {
    owned = undefined
    appOffers = true
    renderSection()
    await waitFor(() => expect(offered()).toBe('no'), CHAIN)
    await waitFor(() => expect(row()).not.toHaveAttribute('aria-disabled', 'true'), CHAIN)
    expect(screen.queryByText('Mac desktop app only')).toBeNull()
  })

  it.each([
    ['in a browser', () => { delete window.desktopAgentAPI }],
    ['in the Mac app on a gateway it did not start', () => { owned = false }],
  ])('%s says Mac desktop app only and cannot be turned on; one that is on says where, and can be turned off', async (_where, there) => {
    there()
    saved = true
    renderSection()
    await waitFor(() => expect(row()).toHaveAttribute('aria-checked', 'true'), CHAIN)
    await waitFor(() => expect(row()).toHaveAccessibleDescription('On in the Mac desktop app'), CHAIN)
    expect(row()).not.toHaveAttribute('aria-disabled', 'true')
    await act(async () => { row().click() })
    await waitFor(() => expect(api.patchConfig).toHaveBeenLastCalledWith(PATH, false), CHAIN)
    expect(row()).toHaveAttribute('aria-checked', 'false')
    expect(row()).toHaveAttribute('aria-disabled', 'true')
    expect(row()).toHaveAccessibleDescription('Mac desktop app only')
    await act(async () => { row().click() })
    expect(row()).toHaveAttribute('aria-checked', 'false')
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
  })

  it('links to its setup in Computer Use once this window may draw it, and not in a browser', async () => {
    saved = true
    renderSection()
    const link = await screen.findByRole('link', { name: 'Open Computer Use' }, CHAIN)
    expect(link).toHaveAttribute('href', '/settings/computer-use')
    cleanup()
    delete window.desktopAgentAPI
    renderSection()
    await waitFor(() => expect(row()).toHaveAttribute('aria-checked', 'true'), CHAIN)
    expect(screen.queryByTestId('ask-kiro-crew-setup-link')).toBeNull()
  })

  it('turned on and off, the app reads the switch again after each save and the page follows', async () => {
    renderSection()
    await waitFor(() => expect(row()).not.toHaveAttribute('aria-disabled', 'true'), CHAIN)
    await act(async () => { row().click() })
    await waitFor(() => expect(offered()).toBe('yes'), CHAIN)
    expect(api.patchConfig).toHaveBeenLastCalledWith(PATH, true)
    await act(async () => { row().click() })
    await waitFor(async () => expect((await getConfig.mock.results.at(-1)!.value).offered).toBe(false), CHAIN)
    expect(api.patchConfig).toHaveBeenLastCalledWith(PATH, false)
    expect(offered()).toBe('no')
  })

  it('the app is not asked before the gateway saved the switch', async () => {
    let accept = () => {}
    write = new Promise(resolve => { accept = resolve })
    renderSection()
    // The page's own read, then the one for the saved value first seen.
    await waitFor(() => expect(getConfig).toHaveBeenCalledTimes(2), CHAIN)
    await act(async () => { row().click() })
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalled(), CHAIN)
    expect(row()).toHaveAttribute('aria-checked', 'true')
    expect(getConfig).toHaveBeenCalledTimes(2)
    await act(async () => { accept() })
    await waitFor(() => expect(offered()).toBe('yes'), CHAIN)
  })

  it('a change made elsewhere reaches the app when the config is read again', async () => {
    saved = true
    const qc = renderSection()
    await waitFor(() => expect(offered()).toBe('yes'), CHAIN)
    saved = false
    await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    await waitFor(() => expect(qc.getQueryData(DESKTOP_AGENT_CONFIG_QUERY_KEY)).toMatchObject({ offered: false }), CHAIN)
    expect(offered()).toBe('no')
  })

  it('an answer of not offered is read again by the next page that asks', async () => {
    saved = true
    appOffers = false
    const qc = renderSection()
    await waitFor(() => expect(qc.getQueryData(DESKTOP_AGENT_CONFIG_QUERY_KEY)).toMatchObject({ offered: false }), CHAIN)
    appOffers = true
    render(<QueryClientProvider client={qc}><Offered /></QueryClientProvider>)
    await waitFor(() => expect(screen.getAllByTestId('offered').map(el => el.textContent)).toEqual(['yes', 'yes']), CHAIN)
  })

  it.each([undefined, 'true', 1])('a saved %s is off, whatever this browser kept', async value => {
    saved = value
    localStorage.setItem(PREVIEW_ASK_KIRO_CREW, '1')
    appOffers = true
    renderSection()
    await waitFor(() => expect(row()).toHaveAttribute('aria-checked', 'false'), CHAIN)
    expect(offered()).toBe('no')
  })
})
