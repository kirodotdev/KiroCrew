/**
 * The Explore memory card counts a store's rows per group, and a click lists that
 * group's rows. `GET /api/memory/carve` answers one page and takes an offset, as
 * `kirocrew memory carve --offset` does. The list must reach every row of a group
 * larger than one page, as the Replaced experiences card beside it does with Show
 * more, instead of stopping at the first 50 under a count that says more.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { namedCeiling } from '../../test/namedCeiling'
import MemoryCarveCard, { CARVE_PAGE as PAGE } from './MemoryCarveCard'

const { api } = vi.hoisted(() => ({
  api: {
    memoryStores: vi.fn(),
    memoryCarve: vi.fn(),
    themes: vi.fn(),
    themeDetail: vi.fn(),
    themeBoot: vi.fn(),
  },
}))
vi.mock('../../api/client', () => ({ api }))

const CREW_STORE = 'finance'
/** Two full pages and a part page. */
const LONG_GROUP = PAGE * 2 + 20

const row = (n: number) => ({ id: `episode:${n}`, kind: 'episode', text: `memory number ${n}`, crew: 'a-crew', surface: 'chat' })

/** The route's paging: the newest first, `limit` rows from `offset`. */
function serveGroup(size: number) {
  api.memoryCarve.mockImplementation((request: { countBy?: string; limit?: number; offset?: number }) => {
    if (request.countBy) return Promise.resolve({ counts: { chat: size } })
    const start = request.offset ?? 0
    const end = Math.min(size, start + (request.limit ?? PAGE))
    return Promise.resolve({ entries: Array.from({ length: Math.max(end - start, 0) }, (_, i) => row(start + i)) })
  })
}

/** Distinct rows on screen: each renders in the phone list and in the table. */
const rowsShown = () => new Set(screen.queryAllByText(/^memory number \d+$/).map(el => el.textContent)).size
const offsetsAsked = () => api.memoryCarve.mock.calls.filter(([r]) => !r.countBy).map(([r]) => r.offset ?? 0)

async function openGroup(size: number) {
  renderWithProviders(<MemoryCarveCard store={CREW_STORE} />)
  // The memoryStores query, then the counts query it enables.
  fireEvent.click(await screen.findByRole('button', { name: new RegExp(`chat.*${size}`, 'i') }, namedCeiling('CARVE_COUNTS_READY', 5000)))
  // The entries query the click starts.
  await screen.findAllByText('memory number 0', undefined, namedCeiling('CARVE_FIRST_PAGE_READY', 5000))
}

beforeEach(() => {
  vi.clearAllMocks()
  window.history.replaceState({}, '', '/')
  localStorage.clear()
  api.memoryStores.mockResolvedValue({
    stores: [{
      name: CREW_STORE, is_default: false, lineage: 'crew', exists: true,
      semantic_count: 5, episodic_count: 120, lessons_count: 0,
      facets_supported: true, backup_count: 0, newest_backup: null,
    }],
    active: 'default',
  })
  api.themes.mockResolvedValue({ themes: [] })
  api.themeDetail.mockResolvedValue({ slug: 'zzq-theme' })
  api.themeBoot.mockResolvedValue({})
})

describe('MemoryCarveCard paging', () => {
  it('reaches every row of a group counted past one page', async () => {
    serveGroup(LONG_GROUP)
    await openGroup(LONG_GROUP)
    const pages = Math.ceil(LONG_GROUP / PAGE)
    for (let page = 1; page < pages; page++) {
      fireEvent.click(screen.getByRole('button', { name: /show more/i }))
      await waitFor(() => expect(rowsShown()).toBe(Math.min(LONG_GROUP, (page + 1) * PAGE)), namedCeiling('CARVE_NEXT_PAGE_READY', 5000))
    }
    expect(screen.queryByRole('button', { name: /show more/i })).toBeNull()
    expect(offsetsAsked()).toEqual(Array.from({ length: pages }, (_, i) => i * PAGE))
  })

  it('keeps the rows already read when the next page fails, under the notice', async () => {
    serveGroup(LONG_GROUP)
    const served = api.memoryCarve.getMockImplementation()!
    // A 403 is a settled refusal, so the query does not retry on its own.
    api.memoryCarve.mockImplementation((request: { countBy?: string; offset?: number }) => request.offset
      ? Promise.reject(Object.assign(new Error('refused'), { status: 403 }))
      : served(request))
    await openGroup(LONG_GROUP)
    fireEvent.click(screen.getByRole('button', { name: /show more/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent('refused')
    expect(rowsShown()).toBe(PAGE)
    expect(offsetsAsked()).toEqual([0, PAGE])
  })

  it.each([['smaller than one page', 12], ['of exactly one page', PAGE]])('lists a group %s in one read, with no Show more', async (_, size) => {
    serveGroup(size)
    await openGroup(size)
    expect(rowsShown()).toBe(size)
    expect(screen.queryByRole('button', { name: /show more/i })).toBeNull()
    expect(offsetsAsked()).toEqual([0])
  })
})
