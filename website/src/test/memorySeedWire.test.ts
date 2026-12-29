/**
 * `POST /api/memory/seed` takes a "select all matching" selection the way the bulk
 * edit does: the list's display-only `box_count` is not part of the server's filter.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'

const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  fetchMock.mockResolvedValue({
    ok: true, status: 200, url: 'http://localhost/api/memory/seed',
    headers: { get: () => null },
    json: async () => ({ results: [] }), text: async () => '{"results":[]}',
    clone() { return this },
  } as unknown as Response)
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => vi.unstubAllGlobals())

describe('memoryCopyJobStart', () => {
  it('sends a query selection without the list chip’s box_count, with the press’s action id', async () => {
    const filters = { box: '0,0,1,1', box_layout: 'L1', box_kinds: ['fact'], box_count: 12 }
    await api.memoryCopyJobStart('member-a', 'member-b', 'press-0001', 'e'.repeat(32), { selection: { query: { q: '', kind: 'all', filters }, exclude: [] } })
    const [url, init] = fetchMock.mock.calls.at(-1)!
    expect(String(url)).toContain('/api/memory/copy-jobs/start')
    const body = JSON.parse(String(init.body))
    expect(body.selection.query.filters).toEqual({ box: '0,0,1,1', box_layout: 'L1', box_kinds: ['fact'] })
    expect(body).toMatchObject({ source_store: 'member-a', store: 'member-b', action_id: 'press-0001', epoch: 'e'.repeat(32) })
  })
})

describe('memoryCopyJobUndo', () => {
  it('names the run the page showed, not the version every step moves', async () => {
    const job = { job_id: 'f'.repeat(32), target_store: 'member-b', run: 2, version: 41, store_epoch: 'e'.repeat(32) }
    await api.memoryCopyJobUndo(job as never)
    const [url, init] = fetchMock.mock.calls.at(-1)!
    expect(String(url)).toContain('/api/memory/copy-jobs/undo')
    expect(JSON.parse(String(init.body))).toEqual({ store: 'member-b', job_id: 'f'.repeat(32), run: 2, epoch: 'e'.repeat(32) })
  })
})
