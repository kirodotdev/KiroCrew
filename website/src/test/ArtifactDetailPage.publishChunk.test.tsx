import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { Route, Routes } from 'react-router-dom'
import { i18nT } from '../i18n/t'
import type { Artifact } from '../types'
import { chooseMore } from './artifactMoreMenu'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'

/**
 * The artifact page's publish panel is its own chunk. The page loads it when a
 * person opens the panel from the toolbar's Publish item, so the dashboard's first
 * load does not carry it. While the chunk loads the panel's place stays empty; a
 * chunk that will not load shows a notice there with Try Again.
 */

const chunk = vi.hoisted(() => ({ imports: 0, fail: false }))
vi.mock('../components/PublishHub', () => {
  chunk.imports += 1
  if (chunk.fail) throw new TypeError('Importing a module script failed.')
  return {
    PublishHub: ({ onClose }: { onClose: () => void }) => (
      <div data-testid="publish-hub"><button type="button" onClick={onClose}>close hub</button></div>
    ),
  }
})
vi.mock('../api/client')
// The embedded companion chat page: its own suites cover it.
vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page" />, PREFILL_STORAGE_KEY: 'kirocrew_prefill' }))

import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { api } from '../api/client'

/** How many times the panel's module was evaluated by importing the page. */
const importsWithThePage = chunk.imports

/** The artifact query, the lazy import, its rejection and the boundary's commit on a loaded worker. */
const PAGE_SETTLE = namedCeiling('PUBLISH_CHUNK_SETTLE', 5000)

const doc: Artifact = {
  slug: 'notes', name: 'Release notes', kind: 'markdown', source: 'manual', description: '', tags: [],
  version: 1, content: '# Notes', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
}

beforeEach(() => {
  vi.mocked(api).sandboxDocUrl = vi.fn().mockResolvedValue({ url: '/sandbox-doc/test/tok' })
  vi.mocked(api).artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
  vi.mocked(api).artifact = vi.fn().mockResolvedValue(doc)
  vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: doc.slug, versions: [1] })
  vi.mocked(api).artifactVersion = vi.fn().mockResolvedValue(doc)
  vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: doc.slug, events: [] })
  vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
  vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); chunk.fail = false })

describe('the publish panel chunk', () => {
  it('is not loaded by importing the artifact page', () => {
    expect(importsWithThePage, `importing ArtifactDetailPage evaluated PublishHub ${importsWithThePage} time(s); it belongs in its own chunk`).toBe(0)
  })

  it('loads when Publish opens the panel; a failed load stays in the panel\'s place and retries', async () => {
    // React logs the render error the boundary catches; the boundary handling it is the point.
    vi.spyOn(console, 'error').mockImplementation(() => {})
    chunk.fail = true
    renderWithProviders(
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
      { route: `/artifacts/${doc.slug}` },
    )
    expect(await screen.findByText(doc.name, undefined, PAGE_SETTLE)).toBeInTheDocument()
    expect(chunk.imports).toBe(0)
    await chooseMore('Publish')
    // While the chunk loads the panel is not there yet.
    expect(screen.queryByTestId('publish-hub')).toBeNull()
    expect(await screen.findByText(i18nT('components.publishHub.panel_load_failed'), undefined, PAGE_SETTLE)).toBeInTheDocument()
    expect(screen.getByText(doc.name)).toBeInTheDocument()
    chunk.fail = false
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') }))
    expect(await screen.findByTestId('publish-hub', undefined, PAGE_SETTLE)).toBeInTheDocument()
    expect(chunk.imports).toBe(2)
    fireEvent.click(screen.getByText('close hub'))
    await waitFor(() => expect(screen.queryByTestId('publish-hub')).toBeNull())
  })
})
