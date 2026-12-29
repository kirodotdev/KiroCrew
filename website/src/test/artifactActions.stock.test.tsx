import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, within } from '@testing-library/react'
import ArtifactsPage from '../pages/ArtifactsPage'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import type { Artifact } from '../types'

vi.mock('../api/client')
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
vi.mock('../pages/ChatPage', () => ({ default: () => <div />, PREFILL_STORAGE_KEY: 'kirocrew_prefill' }))

/**
 * With no artifact actions registered (the stock build), the library entries
 * keep their own controls: the bare pop-out button, and no extra "More
 * actions" menu on a Home row. `artifactActions.test.tsx` covers a build that
 * registers some.
 */

const mk = (): Artifact => ({
  slug: 'launch-notes',
  name: 'Launch Notes',
  kind: 'markdown',
  source: 'chat',
  pinned: false,
  description: '',
  content: '# Notes',
  tags: [],
  version: 1,
  created_at: '2026-11-01T10:00:00.000000+00:00',
  updated_at: '2026-11-01T10:00:00.000000+00:00',
})

function seed() {
  const m = vi.mocked(api)
  m.artifacts = vi.fn().mockResolvedValue({ artifacts: [mk()] })
  m.artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
  m.artifactSessionDocs = vi.fn().mockResolvedValue({ docs: [] })
  m.themeBoot = vi.fn().mockResolvedValue({})
  m.publishProviders = vi.fn().mockResolvedValue({ providers: [] })
  m.getArtifactPublishProviders = vi.fn().mockResolvedValue({ providers: [], kind: 'markdown' })
}

describe('Artifact action seam, stock build', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    localStorage.setItem('mc-artifacts-view', 'table')
    seed()
  })

  it('adds no menu to a Home row', async () => {
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts' })
    const row = (await screen.findByText('Launch Notes', {}, { timeout: 5000 })).closest('li') as HTMLElement
    expect(within(row).queryByRole('button', { name: 'More actions' })).toBeNull()
  })

  it('keeps the bare pop-out on an All artifacts table row', async () => {
    renderWithProviders(<ArtifactsPage />, { route: '/artifacts?scope=all' })
    const row = (await screen.findByText('Launch Notes', {}, { timeout: 5000 })).closest('tr') as HTMLElement
    expect(within(row).getByRole('button', { name: 'Pop out to window' })).toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'More actions' })).toBeNull()
  })
})
