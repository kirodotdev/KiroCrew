/**
 * `GET /api/memory/copy-jobs/outgoing` answers one page of stores at a time;
 * the client reads every page by its `cursor`, so the Sent list misses no target.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'

const fetchMock = vi.fn()

const page = (body: unknown) => ({
  ok: true, status: 200, url: 'http://localhost/api/memory/copy-jobs/outgoing',
  headers: { get: () => null },
  json: async () => body, text: async () => JSON.stringify(body),
  clone() { return this },
}) as unknown as Response

const target = (store: string) => ({ store, jobs: [], epoch: '' })

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => vi.unstubAllGlobals())

describe('memoryCopyJobsOutgoing', () => {
  it('follows the cursor and returns every page’s targets in one list', async () => {
    fetchMock
      .mockResolvedValueOnce(page({ store: 'member-a', targets: [target('member-b')], cursor: 'member-b' }))
      .mockResolvedValueOnce(page({ store: 'member-a', targets: [target('member-d')], cursor: 'member-d' }))
      .mockResolvedValueOnce(page({ store: 'member-a', targets: [], cursor: null }))
    const got = await api.memoryCopyJobsOutgoing('member-a')
    expect(got).toEqual({ store: 'member-a', targets: [target('member-b'), target('member-d')] })
    const urls = fetchMock.mock.calls.map(([url]) => new URL(String(url), 'http://localhost').searchParams)
    expect(urls.map(q => q.get('store'))).toEqual(['member-a', 'member-a', 'member-a'])
    expect(urls.map(q => q.get('cursor'))).toEqual([null, 'member-b', 'member-d'])
  })

  it('reads once when the first page has no cursor', async () => {
    fetchMock.mockResolvedValueOnce(page({ store: 'member-a', targets: [target('member-b')], cursor: null }))
    expect(await api.memoryCopyJobsOutgoing('member-a')).toEqual({ store: 'member-a', targets: [target('member-b')], cursor: null })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('stops when a cursor does not move forward', async () => {
    fetchMock
      .mockResolvedValueOnce(page({ store: 'member-a', targets: [], cursor: 'member-b' }))
      .mockResolvedValue(page({ store: 'member-a', targets: [], cursor: 'member-b' }))
    await api.memoryCopyJobsOutgoing('member-a')
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
