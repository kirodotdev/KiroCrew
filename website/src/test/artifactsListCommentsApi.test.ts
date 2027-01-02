/**
 * `api.artifacts` reads the library list from `GET /api/artifacts` and `api.artifactComments`
 * reads the comments from `GET /api/artifacts/{slug}/comments`.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'

const fetchMock = vi.fn()
const ok = (body: unknown) =>
  new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
const refused = (status: number, code: string) =>
  new Response(
    JSON.stringify({ error: { type: 'permission_error', code, message: 'refused', param: null, request_id: 'req_1' } }),
    { status, headers: { 'content-type': 'application/json' } },
  )
const urls = () => fetchMock.mock.calls.map(([url]) => String(url))

const LIST = { artifacts: [{ slug: 'notes', kind: 'markdown' }], output_cap: 50 }
const COMMENTS = { comments: [{ id: 'c1', body: 'hi', from_app: false }], remote_sync_error: null }
const FILTERS = { tag: 'cr', q: 'x y', snippet: true, contentMatch: true, pinned: false }
const QUERY = '?tag=cr&q=x+y&snippet=1&content=1&pinned=0'

/** One read, with the path that answers it. */
const READS = [
  {
    name: 'api.artifacts',
    call: () => api.artifacts(FILTERS),
    body: LIST,
    path: `/api/artifacts${QUERY}`,
  },
  {
    name: 'api.artifacts with no filter',
    call: () => api.artifacts(),
    body: LIST,
    path: '/api/artifacts',
  },
  {
    name: 'api.artifactComments',
    call: () => api.artifactComments('a b/c'),
    body: COMMENTS,
    path: '/api/artifacts/a%20b%2Fc/comments?include_app_comments=1',
  },
]

beforeEach(() => {
  __resetAuthRecoveryStateForTests()
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

describe.each(READS)('$name', ({ call, body, path }) => {
  it('reads /api only', async () => {
    fetchMock.mockImplementation(async () => ok(body))
    await expect(call()).resolves.toEqual(body)
    expect(urls()).toEqual([path])
  })

  it('tries no other route when /api fails', async () => {
    fetchMock.mockImplementation(async () => refused(404, 'not_found'))
    await expect(call()).rejects.toBeInstanceOf(ApiError)
    expect(urls()).toEqual([path])
  })
})
