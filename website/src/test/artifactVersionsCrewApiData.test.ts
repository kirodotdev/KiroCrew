/**
 * `api.artifactVersions` behind the Crew API data preview (`crew_api_data`).
 *
 * Off (the default): the version list is read from `GET /api/artifacts/{slug}/versions`
 * alone, as before the preview existed. On: it is read from the Crew API Owner route,
 * which serves the same handler, and falls back to the `/api` route only when the Owner
 * route refuses the caller `owner_only` (a Shared Crew teammate).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'
import { PREVIEW_CREW_API_DATA, setPreviewFlag } from '../utils/previewFlags'

const fetchMock = vi.fn()
const BODY = { slug: 'notes', versions: [1, 2, 3] }
const OWNER = '/v1/crew/owner/artifacts/notes/versions'
const LEGACY = '/api/artifacts/notes/versions'

const ok = () => new Response(JSON.stringify(BODY), { status: 200, headers: { 'content-type': 'application/json' } })
const refused = (status: number, code: string) =>
  new Response(
    JSON.stringify({ error: { type: 'permission_error', code, message: 'refused', param: null, request_id: 'req_1' } }),
    { status, headers: { 'content-type': 'application/json' } },
  )
const urls = () => fetchMock.mock.calls.map(([url]) => String(url))

beforeEach(() => {
  __resetAuthRecoveryStateForTests()
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  localStorage.clear()
})

afterEach(() => {
  localStorage.clear()
})

describe('api.artifactVersions with the Crew API data preview off', () => {
  it('reads /api only, the way it did before the preview', async () => {
    fetchMock.mockImplementation(async () => ok())
    await expect(api.artifactVersions('notes')).resolves.toEqual(BODY)
    expect(urls()).toEqual([LEGACY])
  })

  it('never calls the Owner route, even when /api fails', async () => {
    fetchMock.mockImplementation(async () => refused(404, 'not_found'))
    await expect(api.artifactVersions('notes')).rejects.toBeInstanceOf(ApiError)
    expect(urls()).toEqual([LEGACY])
  })
})

describe('api.artifactVersions with the Crew API data preview on', () => {
  beforeEach(() => {
    setPreviewFlag(PREVIEW_CREW_API_DATA, true)
  })

  it('reads the Crew API Owner route and gets the same body', async () => {
    fetchMock.mockImplementation(async () => ok())
    await expect(api.artifactVersions('notes')).resolves.toEqual(BODY)
    expect(urls()).toEqual([OWNER])
  })

  it('falls back to /api when the Owner route refuses owner_only (a Shared Crew teammate)', async () => {
    fetchMock.mockImplementation(async (url: string) => (url === OWNER ? refused(403, 'owner_only') : ok()))
    await expect(api.artifactVersions('notes')).resolves.toEqual(BODY)
    expect(urls()).toEqual([OWNER, LEGACY])
  })

  it('does not fall back on any other error', async () => {
    fetchMock.mockImplementation(async () => refused(404, 'not_found'))
    await expect(api.artifactVersions('notes')).rejects.toBeInstanceOf(ApiError)
    expect(urls()).toEqual([OWNER])
  })

  it('encodes the slug in the Owner path', async () => {
    fetchMock.mockImplementation(async () => ok())
    await api.artifactVersions('a b/c')
    expect(urls()).toEqual(['/v1/crew/owner/artifacts/a%20b%2Fc/versions'])
  })
})
