import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, screen, waitFor } from '@testing-library/react'
import { chooseMore } from './artifactMoreMenu'
import { PUBLISH_CHUNK_SETTLE, publishChunkDoc as doc, renderPublishChunkPage, stubPublishChunkApi } from './artifactPublishChunk'

/**
 * The artifact page fetches the publish panel's chunk at idle once it mounts,
 * so a Publish click renders the panel with no module load of its own. The
 * failed-fetch path is ArtifactDetailPage.publishChunk.test.tsx.
 */

const chunk = vi.hoisted(() => ({ imports: 0 }))
vi.mock('../components/PublishHub', () => {
  chunk.imports += 1
  return { PublishHub: () => <div data-testid="publish-hub" /> }
})
const idle = vi.hoisted(() => ({ pending: [] as Array<() => void> }))
vi.mock('../lib/whenIdle', () => ({
  whenIdle: (fn: () => void) => { idle.pending.push(fn); return () => { idle.pending = idle.pending.filter(f => f !== fn) } },
}))
vi.mock('../api/client')
// The embedded companion chat page: its own suites cover it.
vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page" />, PREFILL_STORAGE_KEY: 'kirocrew_prefill' }))

import ArtifactDetailPage from '../pages/ArtifactDetailPage'

beforeEach(stubPublishChunkApi)
afterEach(() => { cleanup(); vi.restoreAllMocks(); idle.pending = [] })

describe('the publish panel chunk, warmed at idle', () => {
  it('loads once the page is idle, and Publish then renders the panel without loading it again', async () => {
    renderPublishChunkPage(ArtifactDetailPage)
    expect(await screen.findByText(doc.name, undefined, PUBLISH_CHUNK_SETTLE)).toBeInTheDocument()
    await waitFor(() => expect(idle.pending.length).toBeGreaterThan(0), PUBLISH_CHUNK_SETTLE)
    expect(chunk.imports).toBe(0)
    idle.pending.forEach(run => run())
    await waitFor(() => expect(chunk.imports).toBe(1), PUBLISH_CHUNK_SETTLE)
    await chooseMore('Publish')
    expect(await screen.findByTestId('publish-hub', undefined, PUBLISH_CHUNK_SETTLE)).toBeInTheDocument()
    expect(chunk.imports).toBe(1)
  })
})
