/** `api.artifactVersions` reads the version list from `GET /api/artifacts/{slug}/versions`. */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'

const fetchMock = vi.fn()
const BODY = { slug: 'notes', versions: [1, 2, 3] }
const API = '/api/artifacts/notes/versions'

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
})

describe('api.artifactVersions', () => {
  it('reads /api only', async () => {
    fetchMock.mockImplementation(async () => ok())
    await expect(api.artifactVersions('notes')).resolves.toEqual(BODY)
    expect(urls()).toEqual([API])
  })

  it('tries no other route when /api fails', async () => {
    fetchMock.mockImplementation(async () => refused(404, 'not_found'))
    await expect(api.artifactVersions('notes')).rejects.toBeInstanceOf(ApiError)
    expect(urls()).toEqual([API])
  })
})
