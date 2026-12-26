/**
 * `api.memberGoals` (a Bot's Goals tab) behind the Crew API data preview (`crew_api_data`).
 *
 * Off (the default): the goal record and its goal and key-result writes go to
 * `/api/members/{slug}/goals` and the routes under it alone, each with the method,
 * query and body it had before the preview existed. On: they go to the Crew API Owner
 * routes under `/v1/crew/owner/bots/{slug}/goals`, which serve the same handlers, and
 * fall back to the `/api` route only when the Owner route refuses the caller
 * `owner_only` (a Shared Crew teammate). The Heartbeat switches and the Usage card stay
 * on `/api` either way.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'
import { PREVIEW_CREW_API_DATA, setPreviewFlag } from '../utils/previewFlags'

const fetchMock = vi.fn()
const BODY = { slug: 'scout', member: 'Scout', goals: [], key_results: [], schedules: {}, reports: [], removed_key_result: null, removed_goal: null, limits: {} }
const API = '/api/members/scout/goals'
const OWNER = '/v1/crew/owner/bots/scout/goals'
const Q = '?member=Scout'

const ok = () => new Response(JSON.stringify(BODY), { status: 200, headers: { 'content-type': 'application/json' } })
const refused = (status: number, code: string) =>
  new Response(
    JSON.stringify({ error: { type: 'permission_error', code, message: 'refused', param: null, request_id: 'req_1' } }),
    { status, headers: { 'content-type': 'application/json' } },
  )

/** Each call as sent: URL, method, body, and the headers. */
const sent = () =>
  fetchMock.mock.calls.map(([url, init]) => ({
    url: String(url),
    method: (init as RequestInit | undefined)?.method ?? 'GET',
    body: (init as RequestInit | undefined)?.body ?? null,
    headers: JSON.stringify((init as RequestInit | undefined)?.headers ?? {}),
  }))
const urls = () => sent().map((c) => c.url)

const items = [{ id: 'k1', text: 'Endpoints live', target: '31', current: '19' }]
const expected = [{ text: 'Endpoints live', target: '31' }]

/** Each call the Goals tab makes, and what it sends, under a root of `/api` or the Owner tier. */
const CALLS: { name: string; run: () => Promise<unknown>; method: string; path: string; body: object | null }[] = [
  { name: 'get', run: () => api.memberGoals.get('scout', 'Scout'), method: 'GET', path: Q, body: null },
  { name: 'setGoal (add)', run: () => api.memberGoals.setGoal('scout', 'Scout', 'Ship'), method: 'PUT', path: '/long-term', body: { member: 'Scout', long_term: 'Ship' } },
  { name: 'setGoal (change)', run: () => api.memberGoals.setGoal('scout', 'Scout', 'Ship it', 'g1', 'Ship'), method: 'PUT', path: '/long-term', body: { member: 'Scout', long_term: 'Ship it', goal_id: 'g1', expected: 'Ship' } },
  { name: 'removeGoal', run: () => api.memberGoals.removeGoal('scout', 'Scout', 'g1'), method: 'DELETE', path: '/items/g1' + Q, body: null },
  { name: 'restoreGoal', run: () => api.memberGoals.restoreGoal('scout', 'Scout', 'g1'), method: 'POST', path: '/items/g1/restore', body: { member: 'Scout' } },
  { name: 'setKeyResults', run: () => api.memberGoals.setKeyResults('scout', 'Scout', items, expected), method: 'PUT', path: '/key-results', body: { member: 'Scout', items, expected } },
  { name: 'removeKeyResult', run: () => api.memberGoals.removeKeyResult('scout', 'Scout', 'k1'), method: 'DELETE', path: '/key-results/k1' + Q, body: null },
  { name: 'restoreKeyResult', run: () => api.memberGoals.restoreKeyResult('scout', 'Scout', 'k1'), method: 'POST', path: '/key-results/k1/restore', body: { member: 'Scout' } },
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

describe('api.memberGoals with the Crew API data preview off', () => {
  for (const call of CALLS) {
    it(`${call.name} sends its /api call alone, as before the preview`, async () => {
      fetchMock.mockImplementation(async () => ok())
      await expect(call.run()).resolves.toEqual(BODY)
      const [only, ...rest] = sent()
      expect(rest).toEqual([])
      expect(only.url).toBe(API + call.path)
      expect(only.method).toBe(call.method)
      expect(only.body === null ? null : JSON.parse(String(only.body))).toEqual(call.body)
    })
  }

  it('never calls an Owner route, even when /api refuses owner_only', async () => {
    fetchMock.mockImplementation(async () => refused(403, 'owner_only'))
    await expect(api.memberGoals.get('scout', 'Scout')).rejects.toBeInstanceOf(ApiError)
    expect(urls()).toEqual([API + Q])
  })

  it('leaves the Heartbeat switches and the Usage card on /api', async () => {
    fetchMock.mockImplementation(async () => ok())
    await api.memberGoals.setSchedules('scout', 'Scout', { daily: true })
    await api.memberGoals.usage('scout', 'Scout', 7)
    expect(urls()).toEqual([API + '/schedules', '/api/members/scout/usage?member=Scout&days=7'])
  })
})

describe('api.memberGoals with the Crew API data preview on', () => {
  beforeEach(() => {
    setPreviewFlag(PREVIEW_CREW_API_DATA, true)
  })

  for (const call of CALLS) {
    it(`${call.name} goes to its Owner route with the same method, query, body and headers`, async () => {
      fetchMock.mockImplementation(async () => ok())
      await expect(call.run()).resolves.toEqual(BODY)
      const owner = sent()
      expect(owner.map((c) => c.url)).toEqual([OWNER + call.path])
      // The same call the off path sends, on the other root.
      setPreviewFlag(PREVIEW_CREW_API_DATA, false)
      fetchMock.mockClear()
      await call.run()
      const legacy = sent()
      expect({ ...owner[0], url: '' }).toEqual({ ...legacy[0], url: '' })
    })

    it(`${call.name} falls back to /api when the Owner route refuses owner_only`, async () => {
      fetchMock.mockImplementation(async (url: string) => (url.startsWith(OWNER) ? refused(403, 'owner_only') : ok()))
      await expect(call.run()).resolves.toEqual(BODY)
      expect(urls()).toEqual([OWNER + call.path, API + call.path])
    })
  }

  it('does not fall back on any other refusal, so a stale edit still reads changed_meanwhile', async () => {
    fetchMock.mockImplementation(async () => refused(409, 'changed_meanwhile'))
    const err = await api.memberGoals.setGoal('scout', 'Scout', 'x', 'g1', 'old').catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(String((err as ApiError).body)).toContain('changed_meanwhile')
    expect(urls()).toEqual([OWNER + '/long-term'])
  })

  it('encodes the slug in the Owner path', async () => {
    fetchMock.mockImplementation(async () => ok())
    await api.memberGoals.get('a b/c', 'Scout')
    expect(urls()).toEqual(['/v1/crew/owner/bots/a%20b%2Fc/goals' + Q])
  })

  it('leaves the Heartbeat switches and the Usage card on /api', async () => {
    fetchMock.mockImplementation(async () => ok())
    await api.memberGoals.setSchedules('scout', 'Scout', { daily: true })
    await api.memberGoals.usage('scout', 'Scout', 7)
    expect(urls()).toEqual([API + '/schedules', '/api/members/scout/usage?member=Scout&days=7'])
  })
})
