import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import EmbeddingSetupStatus from '../pages/overview/EmbeddingSetupStatus'
import { api } from '../api/client'

// The setup poll (every 2 s while the model downloads) and the repair poll
// (every 30 s while stored vectors are re-embedded) read the gateway only while
// the document is on screen, and read once when it is shown again.

vi.mock('../api/client', () => ({
  api: {
    vectorStats: vi.fn(),
    vectorEmbeddingStatus: vi.fn(),
    vectorEnableEmbeddings: vi.fn(),
  },
}))

function setHidden(hidden: boolean) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (hidden ? 'hidden' : 'visible') })
  document.dispatchEvent(new Event('visibilitychange', { bubbles: true }))
}

const DOWNLOADING = { provider: 'none', setup_step: 'downloading', bytes_downloaded: 1, bytes_total: 100 }
const REPAIRING = { provider: 'local', setup_step: 'done', repair: { generation: 1, pending_vectors: 3 } }

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

async function mount(status: object) {
  vi.mocked(api.vectorStats).mockResolvedValue({ semantic_active: 0, episodic_active: 0 } as never)
  vi.mocked(api.vectorEmbeddingStatus).mockResolvedValue(status as never)
  const view = render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })}>
      <EmbeddingSetupStatus />
    </QueryClientProvider>,
  )
  await advance(10)
  vi.mocked(api.vectorEmbeddingStatus).mockClear()
  return view
}

describe('EmbeddingSetupStatus polls in a hidden tab', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    setHidden(false)
  })
  afterEach(() => {
    vi.useRealTimers()
    setHidden(false)
  })

  it('reads no setup status while the document is hidden', async () => {
    const view = await mount(DOWNLOADING)
    setHidden(true)
    await advance(60_000)
    expect(api.vectorEmbeddingStatus).not.toHaveBeenCalled()
    view.unmount()
  })

  it('reads no repair status while the document is hidden', async () => {
    const view = await mount(REPAIRING)
    setHidden(true)
    await advance(5 * 60_000)
    expect(api.vectorEmbeddingStatus).not.toHaveBeenCalled()
    view.unmount()
  })

  it('reads again at once when the hidden document is shown, then keeps the 2 s cadence', async () => {
    const view = await mount(DOWNLOADING)
    setHidden(true)
    await advance(60_000)
    setHidden(false)
    await advance(0)
    expect(vi.mocked(api.vectorEmbeddingStatus).mock.calls.length).toBeGreaterThan(0)
    vi.mocked(api.vectorEmbeddingStatus).mockClear()
    await advance(10_000)
    expect(api.vectorEmbeddingStatus).toHaveBeenCalledTimes(5)
    view.unmount()
  })

  it('still reads every 2 s while setup runs and the document is shown', async () => {
    const view = await mount(DOWNLOADING)
    await advance(10_000)
    expect(api.vectorEmbeddingStatus).toHaveBeenCalledTimes(5)
    view.unmount()
  })

  it('still reads every 30 s while a repair is pending and the document is shown', async () => {
    const view = await mount(REPAIRING)
    await advance(90_000)
    expect(api.vectorEmbeddingStatus).toHaveBeenCalledTimes(3)
    view.unmount()
  })
})
