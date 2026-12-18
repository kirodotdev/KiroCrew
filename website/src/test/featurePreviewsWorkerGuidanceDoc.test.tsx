/**
 * Settings > Developer > Feature previews: the "Worker guidance for conductor
 * chats" row links the user doc on conductor.md and the workers/ folder.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../api/client'
import { __resetPreviewFlagServerSyncForTests, usePreviewFlagServerSync } from '../hooks/usePreviewFlagServerSync'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { applyLockedControls } from '../utils/editionLocks'
import { WORKER_GUIDANCE_DOC } from '../lib/workerGuidance'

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

describe('Feature previews: Worker guidance for conductor chats', () => {
  it('links the doc that explains conductor.md and the workers/ folder', async () => {
    renderSection()
    const link = await screen.findByRole('link', { name: 'How conductor.md and the workers/ folder work' })
    expect(link).toHaveAttribute('href', WORKER_GUIDANCE_DOC)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(WORKER_GUIDANCE_DOC).toMatch(/\/src\/kiro_crew\/docs\/conductor-rules-and-worker-guidance\.md$/)
  })
})
