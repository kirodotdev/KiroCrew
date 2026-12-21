/**
 * A global memory file that is not valid UTF-8 is named under the Memory page
 * header, including with semantic memory on, where the text documents are
 * hidden and nothing else on the page would show that a file is skipped.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'

const { api } = vi.hoisted(() => ({
  api: {
    lessons: vi.fn(),
    memoryPreferences: vi.fn(),
    memoryProjects: vi.fn(),
    memoryHistory: vi.fn(),
    memorySettings: vi.fn(),
    sessions: vi.fn(),
    memoryStores: vi.fn(),
    memoryRetired: vi.fn(),
    memoryBackups: vi.fn(),
    memoryCarve: vi.fn(),
    vectorContextPreview: vi.fn(),
    vectorStats: vi.fn(),
  },
}))
vi.mock('../api/client', () => ({ api }))
vi.mock('../pages/overview/useVectorMemoryState', async importOriginal => ({
  ...await importOriginal<typeof import('../pages/overview/useVectorMemoryState')>(),
  useVectorMemoryState: () => ({ active: true, migrated: true, settled: true }),
}))
vi.mock('../pages/overview/EmbeddingModelCard', () => ({ default: () => <div /> }))
vi.mock('../pages/overview/memoryPage/MemoryEmbeddedLine', () => ({ MemoryEmbeddedLine: () => null }))
vi.mock('../pages/overview/memoryPage/MemoryList', () => ({ default: () => <div data-testid="memory-list" /> }))
vi.mock('../pages/overview/memoryPage/MemoryGraphPanel', () => ({ MemoryGraphPanel: () => <div data-testid="memory-graph" /> }))
vi.mock('../pages/overview/MemoryFailuresCard', () => ({ default: () => <div data-testid="memory-failures" /> }))
const { default: MemoryTab } = await import('../pages/overview/MemoryTab')
const { VECTOR_STATS_KEY } = await import('../pages/overview/useVectorMemoryState')

beforeEach(() => {
  vi.clearAllMocks()
  api.lessons.mockResolvedValue({ lessons: [] })
  api.memoryPreferences.mockResolvedValue({ content: '' })
  api.memoryProjects.mockResolvedValue({ content: '' })
  api.memoryHistory.mockResolvedValue({ content: '' })
  api.memorySettings.mockResolvedValue({ history_idle_hours: 3, history_max_days: 90, migrated: true, pinned_memory: 'off' })
  api.sessions.mockResolvedValue({ sessions: [] })
  api.memoryStores.mockResolvedValue({ stores: [{ name: 'default', is_default: true, lineage: 'v1', exists: true }] })
  api.memoryRetired.mockResolvedValue({ retired: [] })
  api.memoryBackups.mockResolvedValue({ backups: [] })
  api.memoryCarve.mockResolvedValue({ counts: {} })
  api.vectorContextPreview.mockResolvedValue({ session_start: { parts: [] } })
})

describe('the global Memory page with a damaged memory file', () => {
  it('names the files with semantic memory on', async () => {
    api.vectorStats.mockResolvedValue({ semantic_active: 4, migrated: true, undecodable_files: ['preferences.md', 'history/2026-01-01.md'] })
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    const notice = await screen.findByTestId('memory-undecodable-files')
    expect(notice).toBeVisible()
    expect(notice).toHaveTextContent('Save each file in the memory folder as UTF-8 text: preferences.md, history/2026-01-01.md')
    expect(notice).not.toHaveTextContent('migrate')
  })

  it('shows no notice when every file reads', async () => {
    api.vectorStats.mockResolvedValue({ semantic_active: 4, migrated: true, undecodable_files: [] })
    const { queryClient } = renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await waitFor(() => expect(queryClient.getQueryState(VECTOR_STATS_KEY)?.status).toBe('success'))
    expect(screen.getByTestId('memory-list')).toBeVisible()
    expect(screen.queryByTestId('memory-undecodable-files')).toBeNull()
  })
})
