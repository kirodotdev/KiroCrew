/**
 * Settings > Developer > Feature previews: "Pause agent work until your usage limit
 * resets". Off by default; its switch is the gateway's
 * `dashboard.feature_previews.usage_limit_pause` (`kiro_crew/usage_limit_pause.py`).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../api/client'
import { __resetPreviewFlagServerSyncForTests, usePreviewFlagServerSync } from '../hooks/usePreviewFlagServerSync'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { PREVIEW_USAGE_LIMIT_PAUSE, previewFlagConfigPath } from '../utils/previewFlags'
import { applyLockedControls } from '../utils/editionLocks'

const LABEL = 'Pause agent work until your usage limit resets'

function WithSync() {
  usePreviewFlagServerSync()
  return <FeaturePreviewsSection />
}

function renderSection() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })}>
      <MemoryRouter initialEntries={['/settings']}>
        <WithSync />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  localStorage.clear()
  applyLockedControls([])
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
  applyLockedControls([])
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('Feature previews: pause agent work until the usage limit resets', () => {
  it('reads off by default and sends a toggle to the gateway as the stored setting', async () => {
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    const toggle = screen.getByRole('switch', { name: LABEL })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    await act(async () => { toggle.click() })
    await waitFor(() => expect(patch).toHaveBeenCalledWith(previewFlagConfigPath(PREVIEW_USAGE_LIMIT_PAUSE), true))
    expect(previewFlagConfigPath(PREVIEW_USAGE_LIMIT_PAUSE)).toBe('dashboard.feature_previews.usage_limit_pause')
  })
})
