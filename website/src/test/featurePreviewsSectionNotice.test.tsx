/**
 * The Feature previews section with the gateway sync mounted, as the app shell
 * mounts it: every card's switch hands its toggle to the gateway, a refused
 * write shows one notice that names the switch that went back, and each
 * ingress link opens its page.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'

import { api } from '../api/client'
import { __resetPreviewFlagServerSyncForTests, usePreviewFlagServerSync } from '../hooks/usePreviewFlagServerSync'
import { crewModeEnabled } from '../lib/crewMode'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { PREVIEW_ARTIFACT_DEPLOY } from '../utils/previewFlags'

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>
}

function WithSync() {
  usePreviewFlagServerSync()
  return <FeaturePreviewsSection />
}

function renderSection() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })}>
      <MemoryRouter initialEntries={['/settings']}>
        <Routes>
          <Route path="/settings" element={<WithSync />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const notice = () => screen.getByTestId('feature-previews-save-error').textContent ?? ''

beforeEach(() => {
  localStorage.clear()
  __resetPreviewFlagServerSyncForTests()
  vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { feature_previews: {} } } as never)
  vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue({
    enabled: false, endpoint: '', configured_endpoint: 'https://api.typesafe.ai/v1/systemone', permits: false,
  })
})

afterEach(() => {
  cleanup()
  act(() => { __resetPreviewFlagServerSyncForTests() })
  vi.restoreAllMocks()
})

describe('Feature previews section, refused toggles', () => {
  it.each([
    [/artifact deploy/i, 'Artifact Deploy'],
    [/chat on a crew/i, 'Chat on a crew'],
    [/folder conductor/i, 'Folder conductor'],
    [/session environments/i, 'Session Environments'],
    [/app tools in bot chats/i, 'App tools in bot chats'],
    [/^explore/i, 'Explore'],
    [/visual refresh/i, 'Visual refresh'],
    [/phone widgets/i, 'Phone widgets'],
  ])('names the %s switch when the owner-only write is refused', async (name, label) => {
    vi.spyOn(api, 'patchConfig').mockRejectedValue(Object.assign(new Error('owner only'), { status: 403 }))
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    await act(async () => { screen.getAllByRole('switch', { name })[0].click() })
    await waitFor(() => expect(notice()).toContain(`“${label}” was switched back`))
    expect(notice()).toMatch(/only the owner of this Kiro Crew/i)
    // The refetch the refused write ends with has landed, so nothing is still
    // in flight when the next test resets the sync state.
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalledTimes(2))
  })

  it('says the save failed for any other refusal', async () => {
    vi.spyOn(api, 'patchConfig').mockRejectedValue(Object.assign(new Error('boom'), { status: 500 }))
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    await act(async () => { screen.getAllByRole('switch', { name: /artifact deploy/i })[0].click() })
    await waitFor(() => expect(notice()).toMatch(/couldn’t confirm the change to “artifact deploy”\. check its switch before pressing it again/i))
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalledTimes(2))
  })
})

describe('Feature previews section, ingress links', () => {
  it.each([
    [PREVIEW_ARTIFACT_DEPLOY, /open artifact deploy/i, '/deploy'],
  ])('opens the page %s reveals', async (flag, link, path) => {
    localStorage.setItem(flag, '1')
    vi.mocked(api.kirocrewConfig).mockResolvedValue(
      { dashboard: { feature_previews: { artifact_deploy: true } } } as never,
    )
    renderSection()
    await act(async () => { screen.getByRole('button', { name: link }).click() })
    expect(screen.getByTestId('where').textContent).toBe(path)
  })
})

describe('Feature previews section, switches that moved away', () => {
  it('lists neither the KAS engine nor conductor mode, which is on with no preview', () => {
    renderSection()
    expect(screen.queryByTestId('kas-bundle-card')).toBeNull()
    expect(screen.queryByRole('switch', { name: 'Conductor mode' })).toBeNull()
    expect(crewModeEnabled()).toBe(true)
  })
})

describe('Feature previews section, App tools in bot chats', () => {
  it('says each call follows the bot\'s own approval setting, never that the bot always asks', async () => {
    // At a Trust posture a call runs without a prompt, so "the bot still asks"
    // would be a false safety claim on the switch that turns this on.
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { feature_previews: {} } } as never)
    renderSection()
    const row = (await screen.findByText('App tools in bot chats')).closest('[data-setting-label]')
    const card = row?.querySelector('[data-settings-hint] [title]')?.getAttribute('title') ?? ''
    expect(card).toMatch(/each call follows the bot's approval setting\./)
    expect(card).not.toMatch(/asks before/i)
  })
})
