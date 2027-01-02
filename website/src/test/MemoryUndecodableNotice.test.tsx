import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'

/**
 * A memory file that is not valid UTF-8 is skipped by every reader with only a
 * gateway log line, so the Memory page names it from the stats and says how to
 * fix it.
 */
const { api } = vi.hoisted(() => ({ api: { vectorStats: vi.fn() } }))
vi.mock('../api/client', () => ({ api }))
const { MemoryUndecodableNotice } = await import('../pages/overview/memoryPage/MemoryUndecodableNotice')
const { VECTOR_STATS_KEY } = await import('../pages/overview/useVectorMemoryState')

beforeEach(() => {
  vi.clearAllMocks()
})

describe('the undecodable memory files notice', () => {
  it('names every file the stats list and says how to fix them', async () => {
    api.vectorStats.mockResolvedValue({ semantic_active: 1, undecodable_files: ['preferences.md', 'history/2026-01-01.md'] })
    renderWithProviders(<MemoryUndecodableNotice gate={vi.fn()} />)
    const notice = await screen.findByTestId('memory-undecodable-files')
    expect(notice).toHaveTextContent('Left out of memory: not valid UTF-8')
    expect(notice).toHaveTextContent('Save each file in the memory folder as UTF-8 text: preferences.md, history/2026-01-01.md')
    expect(notice).toHaveAttribute('role', 'status')
  })

  it('counts the files the capped list leaves out', async () => {
    api.vectorStats.mockResolvedValue({ undecodable_files: ['preferences.md', 'history/2026-01-01.md'], undecodable_files_more: 3 })
    renderWithProviders(<MemoryUndecodableNotice gate={vi.fn()} />)
    const notice = await screen.findByTestId('memory-undecodable-files')
    expect(notice).toHaveTextContent('Save each file in the memory folder as UTF-8 text: preferences.md, history/2026-01-01.md, +3 more')
  })

  it('gives the same fix once memory has migrated and never suggests the migration', async () => {
    api.vectorStats.mockResolvedValue({ migrated: true, undecodable_files: ['projects.md'], undecodable_files_more: 0 })
    renderWithProviders(<MemoryUndecodableNotice gate={vi.fn()} />)
    const notice = await screen.findByTestId('memory-undecodable-files')
    expect(notice).toHaveTextContent('Save each file in the memory folder as UTF-8 text: projects.md')
    expect(notice).not.toHaveTextContent('migrate')
    expect(notice).not.toHaveTextContent('more')
  })

  it('shows nothing when every file reads', async () => {
    api.vectorStats.mockResolvedValue({ semantic_active: 1, undecodable_files: [] })
    const { queryClient } = renderWithProviders(<MemoryUndecodableNotice gate={vi.fn()} />)
    await waitFor(() => expect(queryClient.getQueryState(VECTOR_STATS_KEY)?.status).toBe('success'))
    expect(screen.queryByTestId('memory-undecodable-files')).toBeNull()
  })

  it('shows nothing for a gateway that does not report the files', async () => {
    api.vectorStats.mockResolvedValue({ semantic_active: 1 })
    const { queryClient } = renderWithProviders(<MemoryUndecodableNotice gate={vi.fn()} />)
    await waitFor(() => expect(queryClient.getQueryState(VECTOR_STATS_KEY)?.status).toBe('success'))
    expect(screen.queryByTestId('memory-undecodable-files')).toBeNull()
  })

  it('hands off to the agent through the page leave guard', async () => {
    api.vectorStats.mockResolvedValue({ undecodable_files: ['projects.md'] })
    const gate = vi.fn<(proceed: () => void) => void>()
    renderWithProviders(<MemoryUndecodableNotice gate={gate} />)
    const notice = await screen.findByTestId('memory-undecodable-files')
    fireEvent.click(notice.querySelector('button')!)
    expect(gate).toHaveBeenCalledTimes(1)
  })
})
