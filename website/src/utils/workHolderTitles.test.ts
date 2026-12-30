import { afterEach, describe, expect, it, vi } from 'vitest'
import { i18nT } from '../i18n/t'
import { withChatTitles } from './workHolderTitles'
import type { WorkHolder } from './workInFlight'

const BOT_KEY = 'member-gardener.memory-member-gardener-41cfc0a5b7e94d21a6c3f58b90d2e714'
const CHATS = [
  { key: 'chat-9-1798650808', title: 'Plan the trip' },
  { key: 'chat-10-1798650900', title: 'New Session…' },
  { key: BOT_KEY, title: 'an old topic', mode: 'member', agent: 'gardener' },
]
const BOTS = [{ name: 'gardener', slot_key: BOT_KEY, display_name: 'Rose' }]

const holder = (kind: string, name: string, count = 1): WorkHolder => ({ kind, name, count, sinceSecs: null })
const lists = (chats: unknown = CHATS, members = BOTS) => ({
  chats: vi.fn(async () => chats),
  bots: vi.fn(async () => ({ members })),
})
const names = async (holders: WorkHolder[], read = lists()) => (await withChatTitles(holders, read)).map(h => h.name)

afterEach(() => { vi.useRealTimers() })

describe('withChatTitles', () => {
  it.each(['turn', 'queued', 'approval', 'background_job'])('shows the title of the chat a %s belongs to', async kind => {
    expect(await names([holder(kind, 'chat-9-1798650808')])).toEqual(['Plan the trip'])
  })

  it('says an untitled chat is untitled', async () => {
    expect(await names([holder('turn', 'chat-10-1798650900')]))
      .toEqual([i18nT('pages.artifactDetailPage.untitled_session')])
  })

  it("shows the Bot's name for its own chat, from a key the gateway shortened too", async () => {
    const cut = BOT_KEY.slice(0, 61) + '...'
    expect(await names([holder('turn', BOT_KEY), holder('queued', cut)])).toEqual(['Rose', 'Rose'])
  })

  it("falls back to the Bot's own name when the roster does not list it", async () => {
    expect(await names([holder('turn', BOT_KEY)], lists(CHATS, []))).toEqual(['gardener'])
  })

  it('never shows a key: a chat no list answers for keeps its kind alone', async () => {
    const failing = { chats: vi.fn(async () => { throw new Error('gone') }), bots: vi.fn() }
    expect(await names([holder('turn', 'chat-404')])).toEqual([''])
    expect(await names([holder('turn', 'chat-9-1798650808')], failing)).toEqual([''])
    // A shortened key two chats fit says neither.
    const twins = lists([{ key: 'a-long-key-1', title: 'One' }, { key: 'a-long-key-2', title: 'Two' }])
    expect(await names([holder('turn', 'a-long-key...')], twins)).toEqual([''])
  })

  it('leaves the names that are not chats, and reads no list for them', async () => {
    const read = lists()
    const work = [holder('script', 'nightly-sync'), holder('unreadable', 'provider'), holder('subagent', '', 3)]
    expect(await withChatTitles(work, read)).toEqual(work)
    expect(read.chats).not.toHaveBeenCalled()
  })

  it('asks with the kinds alone when the list never answers', async () => {
    vi.useFakeTimers()
    const read = { chats: () => new Promise<never>(() => undefined), bots: vi.fn() }
    const asked = names([holder('turn', 'chat-9-1798650808')], read)
    await vi.advanceTimersByTimeAsync(3000)
    expect(await asked).toEqual([''])
  })

  it('waits for both lists together no longer than for one', async () => {
    vi.useFakeTimers()
    const read = {
      chats: () => new Promise<unknown>(resolve => { setTimeout(() => resolve(CHATS), 2900) }),
      bots: () => new Promise<never>(() => undefined),
    }
    const asked = names([holder('turn', BOT_KEY)], read)
    await vi.advanceTimersByTimeAsync(3000)
    expect(await asked).toEqual(['gardener'])
  })
})
