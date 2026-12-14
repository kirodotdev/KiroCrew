/**
 * The file panel's artifact state: Snapshot brings the file's new text into the
 * artifact, and deleting the artifact flips the panel back to "Add to artifacts".
 *
 * A file outside a git repo is promoted as a COPY (`source_copy_only`), and the
 * server's snapshot of a copy re-reads only the stored copy. So the panel's
 * Snapshot of a copy re-promotes the file instead (the source_path dedup bumps
 * the same artifact), while a linked (git) artifact keeps the server snapshot.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'

vi.mock('../../api/client', () => ({
  api: {
    artifacts: vi.fn(),
    artifact: vi.fn(),
    createArtifact: vi.fn(),
    updateArtifact: vi.fn(),
    setArtifactPinned: vi.fn(),
  },
}))
vi.mock('../../store', () => ({ store: { getState: () => ({ chat: { activeSlot: 'slot-1' } }) } }))
vi.mock('../../utils/filePopout', () => ({ filePopoutSlot: () => null }))

import { api } from '../../api/client'
import { newQueryClient } from '../../api/queryClient'
import { handleArtifactUpdate } from './serverState'
import { useFileArtifactState } from '../../components/useMarkdownPanelFileState'

const FILE = '/home/u/notes/plan.md'
const ART = { slug: 'plan', name: 'My Plan', kind: 'markdown' }

let library: (typeof ART)[] = []
let copyOnly = true
let liveDirty = false
let artName = ART.name
const TOKEN = 'a'.repeat(64)
let fileText = 'v2 text'
let fileHeaders: Record<string, string> = {}
let qc: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

function renderState(onError = vi.fn()) {
  return { onError, ...renderHook(() => useFileArtifactState(FILE, 'stale panel text', onError), { wrapper }) }
}

describe('useFileArtifactState snapshot and delete', () => {
  beforeEach(() => {
    qc = newQueryClient()
    library = [ART]
    copyOnly = true
    liveDirty = false
    artName = ART.name
    fileText = 'v2 text'
    fileHeaders = {}
    vi.mocked(api.artifacts).mockReset().mockImplementation(async () => ({ artifacts: library }) as never)
    vi.mocked(api.artifact).mockReset().mockImplementation(
      async () => ({
        ...ART, name: artName, live_dirty: liveDirty, pinned: false, source_copy_only: copyOnly, content_token: TOKEN,
      }) as never,
    )
    vi.mocked(api.createArtifact).mockReset().mockResolvedValue({ slug: 'plan', version: 2 } as never)
    vi.mocked(api.updateArtifact).mockReset().mockResolvedValue({} as never)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(fileText, { status: 200, headers: fileHeaders })))
  })
  afterEach(() => {
    qc.clear()
    vi.unstubAllGlobals()
  })

  it('snapshots a copied (non-git) file by re-promoting its current text', async () => {
    const { result } = renderState()
    await waitFor(() => expect(result.current.existing?.slug).toBe('plan'))
    // Renamed in another window after the panel's read: no name is sent, so
    // the dedup keeps whatever the artifact is called now.
    artName = 'Renamed Plan'
    act(() => result.current.snapshot())
    await waitFor(() => expect(result.current.snapshotted).toBe(true))
    expect(api.updateArtifact).not.toHaveBeenCalled()
    expect(api.createArtifact).toHaveBeenCalledTimes(1)
    const [body] = vi.mocked(api.createArtifact).mock.calls[0]
    // No name, kind or description rides along (the dedup writes any name it
    // is sent; a differing kind is a 409; a description edit would be
    // overwritten), and the read's token fences a save landing after it.
    expect(body).toEqual({ content: 'v2 text', expected_token: TOKEN, source_path: FILE, origin_session_key: 'slot-1' })
  })

  it('versions unsnapshotted artifact edits before re-promoting a copy', async () => {
    const { result } = renderState()
    await waitFor(() => expect(result.current.existing?.slug).toBe('plan'))
    // The artifact page autosaved an edit without a version after the panel read.
    liveDirty = true
    act(() => result.current.snapshot())
    await waitFor(() => expect(result.current.snapshotted).toBe(true))
    expect(api.updateArtifact).toHaveBeenCalledWith('plan', { snapshot: true })
    expect(vi.mocked(api.updateArtifact).mock.invocationCallOrder[0])
      .toBeLessThan(vi.mocked(api.createArtifact).mock.invocationCallOrder[0])
  })

  it('writes nothing when the artifact cannot be read at snapshot time', async () => {
    const { result, onError } = renderState()
    await waitFor(() => expect(result.current.existing?.slug).toBe('plan'))
    vi.mocked(api.artifact).mockRejectedValue(new Error('502'))
    act(() => result.current.snapshot())
    await waitFor(() => expect(onError).toHaveBeenCalledWith('502'))
    expect(api.createArtifact).not.toHaveBeenCalled()
    expect(api.updateArtifact).not.toHaveBeenCalled()
  })

  it('snapshots a linked (git) file through the server snapshot', async () => {
    copyOnly = false
    const { result } = renderState()
    await waitFor(() => expect(result.current.existing?.slug).toBe('plan'))
    act(() => result.current.snapshot())
    await waitFor(() => expect(result.current.snapshotted).toBe(true))
    expect(api.updateArtifact).toHaveBeenCalledWith('plan', { snapshot: true })
    expect(api.createArtifact).not.toHaveBeenCalled()
  })

  it('refuses to snapshot a copy from a truncated read', async () => {
    fileHeaders = { 'X-Truncated': 'true' }
    const { result, onError } = renderState()
    await waitFor(() => expect(result.current.existing?.slug).toBe('plan'))
    act(() => result.current.snapshot())
    await waitFor(() => expect(onError).toHaveBeenCalled())
    expect(api.createArtifact).not.toHaveBeenCalled()
    expect(api.updateArtifact).not.toHaveBeenCalled()
  })

  it('flips back to Add on the deleted frame, and re-adding creates a fresh artifact', async () => {
    const { result } = renderState()
    await waitFor(() => expect(result.current.existing?.slug).toBe('plan'))
    library = []
    act(() => handleArtifactUpdate(qc, { slug: 'plan', deleted: true }))
    await waitFor(() => expect(result.current.existing).toBeNull())

    vi.mocked(api.createArtifact).mockResolvedValue({ slug: 'plan-2', version: 1 } as never)
    act(() => result.current.add())
    await waitFor(() => expect(result.current.added).toBe(true))
    const [body] = vi.mocked(api.createArtifact).mock.calls[0]
    expect(body).toMatchObject({ name: 'plan.md', content: 'v2 text', kind: 'markdown', source_path: FILE })
  })
})
