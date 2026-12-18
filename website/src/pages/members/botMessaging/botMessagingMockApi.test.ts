/**
 * The dev-only in-memory bot messaging: its seed, each change it keeps, the canned
 * replies a mention or a DM gets, and that every answer is a copy.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'

import { createMockBotMessagingApi } from './botMessagingMockApi'

afterEach(() => {
  vi.useRealTimers()
})

describe('createMockBotMessagingApi', () => {
  it('serves its seed as copies the caller cannot change', async () => {
    const api = createMockBotMessagingApi()
    const users = await api.listUsers()
    expect(users.me).toBe('zezhen')
    const list = await api.listConversations()
    expect(list.map(c => c.id)).toContain('launch')
    // Channels lead, DMs follow.
    const kinds = list.map(c => c.kind)
    expect(kinds.indexOf('dm')).toBeGreaterThan(kinds.lastIndexOf('channel'))
    list[0].members.push('intruder')
    expect((await api.listConversations())[0].members).not.toContain('intruder')
    await expect(api.listMessages('nowhere')).rejects.toThrow('not_found')
    expect((await api.getStatus()).connected).toBe(true)
  })

  it('posts, and a mentioned Bot in the channel answers', async () => {
    vi.useFakeTimers()
    const api = createMockBotMessagingApi()
    const onChange = vi.fn()
    const stop = api.subscribe(onChange)
    const sent = await api.postMessage('launch', '@radar ship it')
    expect(sent.by).toBe('zezhen')
    expect(onChange).toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(2000)
    const msgs = await api.listMessages('launch')
    expect(msgs.at(-1)?.text).toBe('On it. (mock reply from radar)')
    stop()
    const calls = onChange.mock.calls.length
    await api.postMessage('launch', 'no mention')
    await vi.advanceTimersByTimeAsync(2000)
    expect(onChange.mock.calls.length).toBe(calls)
  })

  it('marks read only through the message shown', async () => {
    const api = createMockBotMessagingApi()
    const review = (await api.listConversations()).find(c => c.id === 'review')
    expect(review?.unread).toBeGreaterThan(0)
    const msgs = await api.listMessages('review')
    await api.markRead('review', msgs[0].id)
    const after = (await api.listConversations()).find(c => c.id === 'review')
    expect(after?.unread).toBe(msgs.filter(m => !m.system && m.id > msgs[0].id).length)
    await api.markRead('review', msgs[msgs.length - 1].id)
    expect((await api.listConversations()).find(c => c.id === 'review')?.unread).toBe(0)
    await api.markRead('review', 0) // nothing unread: no change
  })

  it('adds and removes a reaction once each', async () => {
    const api = createMockBotMessagingApi()
    const [first] = await api.listMessages('launch')
    await api.addReaction('launch', first.id, 'eyes')
    await api.addReaction('launch', first.id, 'eyes')
    expect((await api.listMessages('launch'))[0].reacts.eyes).toEqual(['zezhen'])
    await api.removeReaction('launch', first.id, 'eyes')
    expect((await api.listMessages('launch'))[0].reacts.eyes).toEqual([])
    await expect(api.addReaction('launch', 99_999, 'eyes')).rejects.toThrow('not_found')
  })

  it('makes a channel, refusing a taken or empty name', async () => {
    const api = createMockBotMessagingApi()
    const made = await api.createChannel({ name: 'New Room!', members: ['radar'], private: true })
    expect(made).toMatchObject({ id: 'new-room', private: true, members: ['zezhen', 'radar'], listen: { radar: 'all' } })
    await expect(api.createChannel({ name: 'new room', members: [], private: false })).rejects.toThrow('name_taken')
    await expect(api.createChannel({ name: '!!!', members: [], private: false })).rejects.toThrow('bad_name')
    const list = await api.listConversations()
    expect(list.findIndex(c => c.id === 'new-room')).toBeLessThan(list.findIndex(c => c.kind === 'dm'))
  })

  it('adds and removes members, each once, and sets a listen mode', async () => {
    const api = createMockBotMessagingApi()
    await api.addMember('launch', 'scout')
    await api.addMember('launch', 'scout')
    const launchOf = async () => (await api.listConversations()).find(c => c.id === 'launch')
    let launch = await launchOf()
    expect(launch?.members.filter(m => m === 'scout')).toHaveLength(1)
    expect(launch?.listen.scout).toBe('all')
    await api.setListenMode('launch', 'scout', 'mentions')
    launch = await launchOf()
    expect(launch?.listen.scout).toBe('mentions')
    await api.removeMember('launch', 'scout')
    await api.removeMember('launch', 'scout')
    launch = await launchOf()
    expect(launch?.members).not.toContain('scout')
    expect(launch?.listen.scout).toBeUndefined()
    const lines = (await api.listMessages('launch')).filter(m => m.system).map(m => m.event?.type)
    expect(lines.slice(-2)).toEqual(['member.added', 'member.removed'])
  })

  it('answers in a DM without a mention', async () => {
    vi.useFakeTimers()
    const api = createMockBotMessagingApi()
    await api.postMessage('dm-joe-radar', 'hello')
    await vi.advanceTimersByTimeAsync(2000)
    expect((await api.listMessages('dm-joe-radar')).at(-1)?.by).toBe('radar')
  })
})
