import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import EmbeddingSetupStatus from '../pages/overview/EmbeddingSetupStatus'
import { EMBEDDING_STATUS_KEY } from '../pages/overview/useVectorMemoryState'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'

// The setup state follows a running model download with its own 2 s poll. The
// Memory page reads the same status on its own as well: its 30 s re-read and a
// return to the tab invalidate every `member-memory` query, and a remount
// refetches the cached status. When one of those reads is the first to see the
// download end, the card must still leave the progress view: a failed download
// offers Retry, a finished one names its model.
//
// Fixtures: the JSON `api_memory_embedding_status` returns for the download
// manager's own status values.

vi.mock('../api/client', () => ({
  api: {
    vectorStats: vi.fn(),
    vectorEmbeddingStatus: vi.fn(),
    vectorEnableEmbeddings: vi.fn(),
  },
}))

const IDLE_STATS = { semantic_active: 0, episodic_active: 0, embedded_count: 0, migrated: false }
const DOWNLOADING = { bytes_downloaded: 305000000, bytes_total: 610000000, can_retry: false, download_step: 'downloading', model_active: false, model_available: false, model_dim: 1024, model_id: 'qwen3-embedding:0.6b', model_path: '', model_source: 'default', provider: 'ollama', setup_error: '', setup_error_code: '', setup_step: 'downloading' }
const FAILED = { bytes_downloaded: 0, bytes_total: 0, can_retry: true, download_step: 'failed', model_active: false, model_available: false, model_dim: 1024, model_id: 'qwen3-embedding:0.6b', model_path: '', model_source: 'default', provider: 'ollama', setup_error: '<urlopen error [Errno -3] Temporary failure in name resolution>', setup_error_code: 'model_download_failed', setup_step: 'error' }
const DONE = { ...DOWNLOADING, bytes_downloaded: 0, bytes_total: 0, download_step: 'ready', model_available: true, setup_step: 'done' }

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.vectorStats).mockResolvedValue(IDLE_STATS as never)
})

/** Hold the card's 2 s poll so only the outside read can see the end; the pending tick count tells whether the poll still runs. */
function holdThePoll() {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  onTestFinished(() => { vi.useRealTimers() })
}

/** Render while the download runs, then end it and let the page's own re-read see that first. */
async function endSeenByPageRead(end: object) {
  holdThePoll()
  vi.mocked(api.vectorEmbeddingStatus).mockResolvedValue(DOWNLOADING as never)
  const view = renderWithProviders(<EmbeddingSetupStatus />)
  await screen.findByTestId('embedding-setup-progress')
  expect(vi.getTimerCount()).toBe(1)
  const readsBefore = vi.mocked(api.vectorEmbeddingStatus).mock.calls.length
  vi.mocked(api.vectorEmbeddingStatus).mockResolvedValue(end as never)
  // What MemoryTab does on its 30 s re-read and on a return to the tab.
  await act(async () => { await view.queryClient.invalidateQueries({ queryKey: ['member-memory'] }) })
  expect(vi.mocked(api.vectorEmbeddingStatus).mock.calls.length).toBe(readsBefore + 1)
  return view
}

describe('a status read outside the setup poll sees the download end', () => {
  it('a failed download leaves the progress view and offers Retry', async () => {
    await endSeenByPageRead(FAILED)
    // The signal is the card's own redraw; the bound is generous so a loaded runner still sees it.
    await waitFor(() => expect(screen.queryByTestId('embedding-setup-progress')).not.toBeInTheDocument(), { timeout: 30_000 })
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
    expect(vi.getTimerCount()).toBe(0)
  }, 60_000)

  it('a finished download leaves the progress view and names the model', async () => {
    await endSeenByPageRead(DONE)
    // The signal is the card's own redraw; the bound is generous so a loaded runner still sees it.
    await waitFor(() => expect(screen.queryByTestId('embedding-setup-progress')).not.toBeInTheDocument(), { timeout: 30_000 })
    expect(screen.getByText(/Qwen3-Embedding-0\.6B/)).toBeInTheDocument()
    expect(vi.getTimerCount()).toBe(0)
  }, 60_000)

  it('coming back to the card after the download failed offers Retry (cached status said downloading)', async () => {
    // Left and opened again inside gcTime: the cache still holds the running download.
    holdThePoll()
    vi.mocked(api.vectorEmbeddingStatus).mockResolvedValue(FAILED as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(EMBEDDING_STATUS_KEY, DOWNLOADING)
    render(<QueryClientProvider client={client}><MemoryRouter><EmbeddingSetupStatus /></MemoryRouter></QueryClientProvider>)
    await waitFor(() => expect(client.getQueryData(EMBEDDING_STATUS_KEY)).toEqual(FAILED))
    // The signal is the card's own redraw; the bound is generous so a loaded runner still sees it.
    await waitFor(() => expect(screen.queryByTestId('embedding-setup-progress')).not.toBeInTheDocument(), { timeout: 30_000 })
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
  }, 60_000)
})

describe('a setup end the poll sees itself, and a download still running', () => {
  it('the setup poll seeing the end itself still leaves the progress view', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    vi.mocked(api.vectorEmbeddingStatus).mockResolvedValue(DOWNLOADING as never)
    renderWithProviders(<EmbeddingSetupStatus />)
    await screen.findByTestId('embedding-setup-progress')
    vi.mocked(api.vectorEmbeddingStatus).mockResolvedValue(FAILED as never)
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    await waitFor(() => expect(screen.queryByTestId('embedding-setup-progress')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
  })

  it('a running download read from outside keeps the progress view', async () => {
    holdThePoll()
    vi.mocked(api.vectorEmbeddingStatus).mockResolvedValue(DOWNLOADING as never)
    const view = renderWithProviders(<EmbeddingSetupStatus />)
    await screen.findByTestId('embedding-setup-progress')
    await act(async () => { await view.queryClient.invalidateQueries({ queryKey: ['member-memory'] }) })
    expect(screen.getByTestId('embedding-setup-progress')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Retry/i })).not.toBeInTheDocument()
    expect(vi.getTimerCount()).toBe(1)
  })
})
