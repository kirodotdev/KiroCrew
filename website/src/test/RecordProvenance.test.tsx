import { beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { RecordProvenance } from '../pages/overview/memoryRecordParts'
import type { MemoryStoreSummary } from '../types'

const { api } = vi.hoisted(() => ({ api: { memoryStores: vi.fn() } }))
vi.mock('../api/client', () => ({ api }))

const base = { exists: true, lineage: 'crew', semantic_count: 0, episodic_count: 0, lessons_count: 0, facets_supported: true, backup_count: 0, newest_backup: null, is_default: false, memory_version: 2 }
const bot = (name: string, owner: string, display: string): MemoryStoreSummary => ({ ...base, name, owner_member: owner, owner_display_name: display })
const copied = { source: 'user_seed', derived_from: { store: 'member-a', item_id: 'key:x' } }

beforeEach(() => api.memoryStores.mockReset())

describe('the copied-from line', () => {
  it('carries the config key when two bots share the display name of the source store', async () => {
    api.memoryStores.mockResolvedValue({ stores: [bot('member-a', 'reviewer-1', 'Reviewer'), bot('member-b', 'reviewer-2', 'Reviewer')], active: 'default' })
    renderWithProviders(<RecordProvenance row={copied} source={false} />)
    const line = await screen.findByTestId('record-copy-origin')
    await waitFor(() => expect(line).toHaveTextContent('Reviewer'))
    expect(line).toHaveTextContent('reviewer-1')
  })

  it('names the source store without a key when the names differ', async () => {
    api.memoryStores.mockResolvedValue({ stores: [bot('member-a', 'reviewer-1', 'Reviewer'), bot('member-b', 'writer', 'Writer')], active: 'default' })
    renderWithProviders(<RecordProvenance row={copied} source={false} />)
    const line = await screen.findByTestId('record-copy-origin')
    await waitFor(() => expect(line).toHaveTextContent('Reviewer'))
    expect(line).not.toHaveTextContent('reviewer-1')
  })
})
