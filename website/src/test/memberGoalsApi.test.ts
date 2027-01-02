/**
 * `api.memberGoals` (a Bot's Goals tab): the goal record and its goal and key-result
 * writes go to `/api/members/{slug}/goals` and the routes under it.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'

const fetchMock = vi.fn()
const BODY = { slug: 'scout', member: 'Scout', goals: [], key_results: [], schedules: {}, reports: [], removed_key_result: null, removed_goal: null, limits: {} }
const API = '/api/members/scout/goals'
const Q = '?member=Scout'

const ok = () => new Response(JSON.stringify(BODY), { status: 200, headers: { 'content-type': 'application/json' } })
const refused = (status: number, code: string) =>
  new Response(
    JSON.stringify({ error: { type: 'permission_error', code, message: 'refused', param: null, request_id: 'req_1' } }),
    { status, headers: { 'content-type': 'application/json' } },
  )

/** Each call as sent: URL, method and body. */
const sent = () =>
  fetchMock.mock.calls.map(([url, init]) => ({
    url: String(url),
    method: (init as RequestInit | undefined)?.method ?? 'GET',
    body: (init as RequestInit | undefined)?.body ?? null,
  }))
const urls = () => sent().map((c) => c.url)

const items = [{ id: 'k1', text: 'Endpoints live', target: '31', current: '19' }]
const expected = [{ text: 'Endpoints live', target: '31' }]

/** Each call the Goals tab makes, and what it sends. */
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
})

describe('api.memberGoals', () => {
  for (const call of CALLS) {
    it(`${call.name} sends its /api call alone`, async () => {
      fetchMock.mockImplementation(async () => ok())
      await expect(call.run()).resolves.toEqual(BODY)
      const [only, ...rest] = sent()
      expect(rest).toEqual([])
      expect(only.url).toBe(API + call.path)
      expect(only.method).toBe(call.method)
      expect(only.body === null ? null : JSON.parse(String(only.body))).toEqual(call.body)
    })
  }

  it('tries no other route when /api refuses owner_only', async () => {
    fetchMock.mockImplementation(async () => refused(403, 'owner_only'))
    await expect(api.memberGoals.get('scout', 'Scout')).rejects.toBeInstanceOf(ApiError)
    expect(urls()).toEqual([API + Q])
  })

  it('sends the Heartbeat switches and the Usage card to /api', async () => {
    fetchMock.mockImplementation(async () => ok())
    await api.memberGoals.setSchedules('scout', 'Scout', { daily: true })
    await api.memberGoals.usage('scout', 'Scout', 7)
    expect(urls()).toEqual([API + '/schedules', '/api/members/scout/usage?member=Scout&days=7'])
  })
})
