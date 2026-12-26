/**
 * Settings > Developer > Feature previews: "Summarize long Kiro Agent chats ahead of time". Off by
 * default; its switch is the gateway's
 * `dashboard.feature_previews.background_compaction`, read through
 * `edition_locks.preview_on("background_compaction")`.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../api/client'
import { __resetPreviewFlagServerSyncForTests, usePreviewFlagServerSync } from '../hooks/usePreviewFlagServerSync'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { PREVIEW_BACKGROUND_COMPACTION, previewFlagConfigPath } from '../utils/previewFlags'
import { applyLockedControls } from '../utils/editionLocks'

const LABEL = 'Summarize long Kiro Agent chats ahead of time'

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

describe('Feature previews: background compaction', () => {
  it('reads off by default and sends a toggle to the gateway as the stored setting', async () => {
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    const toggle = screen.getByRole('switch', { name: LABEL })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    await act(async () => { toggle.click() })
    await waitFor(() => expect(patch).toHaveBeenCalledWith(previewFlagConfigPath(PREVIEW_BACKGROUND_COMPACTION), true))
    expect(previewFlagConfigPath(PREVIEW_BACKGROUND_COMPACTION)).toBe('dashboard.feature_previews.background_compaction')
  })
})
