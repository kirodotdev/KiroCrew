/**
 * The real bot messaging adapter: each method's route and body over the blessed
 * transport, a refused channel name read from the Crew API's error code, and the
 * polling `subscribe`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const transport = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
  j: vi.fn((r: unknown) => r),
  jNullable: vi.fn((r: unknown) => r),
}))
vi.mock('../../../api/apiTransport', () => ({ apiTransport: transport }))

import { ApiError } from '../../../api/apiError'
import { createHttpBotMessagingApi } from './botMessagingHttpApi'

const BASE = '/v1/crew/bot-messaging'

beforeEach(() => {
  for (const fn of [transport.get, transport.post, transport.put, transport.del]) {
    fn.mockReset().mockResolvedValue({ ok: true })
  }
  transport.j.mockReset().mockImplementation((r: unknown) => r)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('createHttpBotMessagingApi', () => {
  it('reads from the owner routes, with each id encoded', async () => {
    // The timeline reads need a list to cut.
    transport.j.mockImplementation(() => [])
    const api = createHttpBotMessagingApi()
    await api.listUsers()
    await api.listConversations()
    await api.listMessages('a b', undefined, 50)
    await api.listMessages('a b', 7, 20)
    await api.getStatus()
    expect(transport.get.mock.calls.map(c => c[0])).toEqual([
      `${BASE}/users`,
      `${BASE}/conversations`,
      `${BASE}/conversations/a%20b/messages?limit=50`,
      `${BASE}/conversations/a%20b/messages?limit=20&before=7`,
      `${BASE}/status`,
    ])
  })

  it('keeps only the newest rows asked for when an older gateway sends its whole page', async () => {
    const page = Array.from({ length: 200 }, (_, k) => ({ id: k + 1 }))
    transport.j.mockImplementation(() => page)
    const rows = await createHttpBotMessagingApi().listMessages('team', undefined, 50)
    expect(rows.map(r => r.id)).toEqual(page.slice(150).map(r => r.id))
  })

  it('writes each change to its route with its body', async () => {
    const api = createHttpBotMessagingApi()
    await api.postMessage('team', 'hi')
    await api.markRead('team', 7)
    await api.addReaction('team', 7, 'eyes')
    await api.removeReaction('team', 7, 'eyes')
    await api.addMember('team', 'momo')
    await api.removeMember('team', 'momo')
    await api.setListenMode('team', 'momo', 'mentions')
    expect(transport.post.mock.calls).toEqual([
      [`${BASE}/conversations/team/messages`, { text: 'hi' }],
      [`${BASE}/conversations/team/read?through=7`],
    ])
    expect(transport.put.mock.calls).toEqual([
      [`${BASE}/conversations/team/messages/7/reactions/eyes`, {}],
      [`${BASE}/conversations/team/members/momo`, {}],
      [`${BASE}/conversations/team/bots/momo/listen`, { mode: 'mentions' }],
    ])
    expect(transport.del.mock.calls).toEqual([
      [`${BASE}/conversations/team/messages/7/reactions/eyes`],
      [`${BASE}/conversations/team/members/momo`],
    ])
  })

  it('names a refused channel name by its error code, and passes any other error on', async () => {
    const api = createHttpBotMessagingApi()
    const channel = { name: 'launch', members: ['momo'], private: false }
    await api.createChannel(channel)
    expect(transport.post).toHaveBeenLastCalledWith(`${BASE}/channels`, channel)
    const refuse = (body: string) => transport.j.mockRejectedValueOnce(new ApiError(400, 'refused', body))
    refuse(JSON.stringify({ error: { code: 'name_taken' } }))
    await expect(api.createChannel(channel)).rejects.toThrow('name_taken')
    refuse(JSON.stringify({ code: 'invalid_request' }))
    await expect(api.createChannel(channel)).rejects.toThrow('bad_name')
    refuse('not json')
    await expect(api.createChannel(channel)).rejects.toThrow('refused')
    transport.j.mockRejectedValueOnce(new Error('offline'))
    await expect(api.createChannel(channel)).rejects.toThrow('offline')
  })

  it('polls for changes until unsubscribed', () => {
    vi.useFakeTimers()
    const api = createHttpBotMessagingApi()
    const onChange = vi.fn()
    const stop = api.subscribe(onChange)
    vi.advanceTimersByTime(2000)
    expect(onChange).toHaveBeenCalledTimes(1)
    stop()
    vi.advanceTimersByTime(4000)
    expect(onChange).toHaveBeenCalledTimes(1)
  })
})
