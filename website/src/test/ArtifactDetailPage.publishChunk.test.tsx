import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { i18nT } from '../i18n/t'
import { chooseMore } from './artifactMoreMenu'
import { PUBLISH_CHUNK_SETTLE, publishChunkDoc as doc, renderPublishChunkPage, stubPublishChunkApi } from './artifactPublishChunk'

/**
 * The artifact page's publish panel is its own chunk, so the dashboard's first
 * load does not carry it. The page fetches it at idle once it mounts. When that
 * fetch fails and the page is not reloaded, Publish loads the chunk again and a
 * chunk that will not load shows a notice in the panel's place with Try Again.
 * The loaded path is ArtifactDetailPage.publishChunkWarm.test.tsx.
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
const idle = vi.hoisted(() => ({ pending: [] as Array<() => void> }))
vi.mock('../lib/whenIdle', () => ({
  whenIdle: (fn: () => void) => { idle.pending.push(fn); return () => { idle.pending = idle.pending.filter(f => f !== fn) } },
}))
vi.mock('../api/client')
// The embedded companion chat page: its own suites cover it.
vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page" />, PREFILL_STORAGE_KEY: 'kirocrew_prefill' }))

import ArtifactDetailPage from '../pages/ArtifactDetailPage'

/** How many times the panel's module was evaluated by importing the page. */
const importsWithThePage = chunk.imports

beforeEach(stubPublishChunkApi)
afterEach(() => { cleanup(); vi.restoreAllMocks(); chunk.fail = false; idle.pending = [] })

describe('the publish panel chunk', () => {
  it('is not loaded by importing the artifact page', () => {
    expect(importsWithThePage, `importing ArtifactDetailPage evaluated PublishHub ${importsWithThePage} time(s); it belongs in its own chunk`).toBe(0)
  })

  it('is fetched at idle once the page mounts; a failed fetch shows the notice on Publish, and Try Again renders the panel', async () => {
    // React logs the render error the boundary catches; the boundary handling it is the point.
    vi.spyOn(console, 'error').mockImplementation(() => {})
    chunk.fail = true
    renderPublishChunkPage(ArtifactDetailPage)
    expect(await screen.findByText(doc.name, undefined, PUBLISH_CHUNK_SETTLE)).toBeInTheDocument()
    await waitFor(() => expect(idle.pending.length).toBeGreaterThan(0), PUBLISH_CHUNK_SETTLE)
    expect(chunk.imports).toBe(0)
    idle.pending.forEach(run => run())
    await waitFor(() => expect(chunk.imports).toBe(1), PUBLISH_CHUNK_SETTLE)
    // A failed warm-up shows nothing by itself.
    expect(screen.queryByText(i18nT('components.publishHub.panel_load_failed'))).toBeNull()
    await chooseMore('Publish')
    expect(await screen.findByText(i18nT('components.publishHub.panel_load_failed'), undefined, PUBLISH_CHUNK_SETTLE)).toBeInTheDocument()
    expect(screen.getByText(doc.name)).toBeInTheDocument()
    chunk.fail = false
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') }))
    expect(await screen.findByTestId('publish-hub', undefined, PUBLISH_CHUNK_SETTLE)).toBeInTheDocument()
    fireEvent.click(screen.getByText('close hub'))
    await waitFor(() => expect(screen.queryByTestId('publish-hub')).toBeNull())
  })
})
