/**
 * `api.artifacts` and `api.artifactComments` behind the Crew API data preview
 * (`crew_api_data`).
 *
 * Off (the default): the library list is read from `GET /api/artifacts` and the
 * comments from `GET /api/artifacts/{slug}/comments` alone, as before the preview
 * covered them. On: each is read from its Crew API Owner route, which serves the same
 * handler with the same query, and falls back to the `/api` route only when the Owner
 * route refuses the caller `owner_only` (a Shared Crew teammate).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'
import { PREVIEW_CREW_API_DATA, setPreviewFlag } from '../utils/previewFlags'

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

/** One read, with the path each route answers it on. */
const READS = [
  {
    name: 'api.artifacts',
    call: () => api.artifacts(FILTERS),
    body: LIST,
    legacy: `/api/artifacts${QUERY}`,
    owner: `/v1/crew/owner/artifacts${QUERY}`,
  },
  {
    name: 'api.artifacts with no filter',
    call: () => api.artifacts(),
    body: LIST,
    legacy: '/api/artifacts',
    owner: '/v1/crew/owner/artifacts',
  },
  {
    name: 'api.artifactComments',
    call: () => api.artifactComments('a b/c'),
    body: COMMENTS,
    legacy: '/api/artifacts/a%20b%2Fc/comments?include_app_comments=1',
    owner: '/v1/crew/owner/artifacts/a%20b%2Fc/comments?include_app_comments=1',
  },
]

beforeEach(() => {
  __resetAuthRecoveryStateForTests()
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  localStorage.clear()
})

afterEach(() => {
  localStorage.clear()
})

describe.each(READS)('$name with the Crew API data preview off', ({ call, body, legacy }) => {
  it('reads /api only, the way it did before the preview', async () => {
    fetchMock.mockImplementation(async () => ok(body))
    await expect(call()).resolves.toEqual(body)
    expect(urls()).toEqual([legacy])
  })

  it('never calls the Owner route, even when /api fails', async () => {
    fetchMock.mockImplementation(async () => refused(404, 'not_found'))
    await expect(call()).rejects.toBeInstanceOf(ApiError)
    expect(urls()).toEqual([legacy])
  })
})

describe.each(READS)('$name with the Crew API data preview on', ({ call, body, legacy, owner }) => {
  beforeEach(() => {
    setPreviewFlag(PREVIEW_CREW_API_DATA, true)
  })

  it('reads the Crew API Owner route, with the same query, and gets the same body', async () => {
    fetchMock.mockImplementation(async () => ok(body))
    await expect(call()).resolves.toEqual(body)
    expect(urls()).toEqual([owner])
  })

  it('falls back to /api when the Owner route refuses owner_only (a Shared Crew teammate)', async () => {
    fetchMock.mockImplementation(async (url: string) => (url === owner ? refused(403, 'owner_only') : ok(body)))
    await expect(call()).resolves.toEqual(body)
    expect(urls()).toEqual([owner, legacy])
  })

  it('does not fall back on any other error', async () => {
    fetchMock.mockImplementation(async () => refused(404, 'not_found'))
    await expect(call()).rejects.toBeInstanceOf(ApiError)
    expect(urls()).toEqual([owner])
  })
})
