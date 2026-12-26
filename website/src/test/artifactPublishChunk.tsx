/**
 * Shared setup for the publish panel chunk suites (ArtifactDetailPage.publishChunk*).
 *
 * Each suite mocks `../components/PublishHub` and `../lib/whenIdle` itself:
 * vitest caches a module that loaded once, so the case where the chunk fails
 * and the case where it loads need a module registry each, which is one file each.
 */
import type { ComponentType } from 'react'
import { vi } from 'vitest'
import { Route, Routes } from 'react-router-dom'
import type { Artifact } from '../types'
import { api } from '../api/client'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'

/** The artifact query, the lazy import, its rejection and the boundary's commit on a loaded worker. */
export const PUBLISH_CHUNK_SETTLE = namedCeiling('PUBLISH_CHUNK_SETTLE', 5000)

export const publishChunkDoc: Artifact = {
  slug: 'notes', name: 'Release notes', kind: 'markdown', source: 'manual', description: '', tags: [],
  version: 1, content: '# Notes', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
}

/** Answers every read the artifact page makes on open. Call from `beforeEach`. */
export function stubPublishChunkApi(): void {
  const doc = publishChunkDoc
  vi.mocked(api).sandboxDocUrl = vi.fn().mockResolvedValue({ url: '/sandbox-doc/test/tok' })
  vi.mocked(api).artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
  vi.mocked(api).artifact = vi.fn().mockResolvedValue(doc)
  vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: doc.slug, versions: [1] })
  vi.mocked(api).artifactVersion = vi.fn().mockResolvedValue(doc)
  vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: doc.slug, events: [] })
  vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
  vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
}

export function renderPublishChunkPage(Page: ComponentType): void {
  renderWithProviders(
    <Routes><Route path="/artifacts/:slug" element={<Page />} /></Routes>,
    { route: `/artifacts/${publishChunkDoc.slug}` },
  )
}
