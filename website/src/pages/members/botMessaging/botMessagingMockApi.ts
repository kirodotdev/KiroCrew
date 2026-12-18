/**
 * The in-memory `BotMessagingApi`: seeded channels and DMs, and Bots that answer
 * an @mention (or any DM) with a canned reply. DEV ONLY, and nothing here
 * calls the gateway. Every method resolves a copy, the way an HTTP response
 * would, so the UI never holds a reference into this store.
 */
import type { Conversation, BotMessagingApi, BotMessagingStatus, BotMessagingUsers, ListenMode, Msg, NewChannel } from './botMessagingApi'

interface Stored extends Conversation { msgs: Msg[] }

const ME = 'zezhen'
const USERS: BotMessagingUsers = {
  me: ME,
  users: {
    zezhen: { name: 'Zezhen', kind: 'person' },
    joe: { name: 'Joe', kind: 'person' },
    radar: { name: 'radar', kind: 'bot' },
    fixer: { name: 'fixer', kind: 'bot' },
    scout: { name: 'scout', kind: 'bot' },
    scribe: { name: 'scribe', kind: 'bot' },
  },
}
const isBot = (id: string) => USERS.users[id]?.kind === 'bot'

/** Fixed clock for the seed rows so every capture renders the same times. */
const DAY = Date.UTC(2026, 11, 16, 0, 0)
const at = (h: number, m: number) => DAY + (h * 60 + m) * 60_000
const REPLY_DELAY_MS = 900
const DELIVERY_MS = 400

export function createMockBotMessagingApi(): BotMessagingApi {
  let msgId = 0
  let seq = 41
  const listeners = new Set<() => void>()
  const changed = () => { seq += 1; listeners.forEach(l => l()) }
  const msg = (by: string, ts: number, text: string, reacts: Record<string, string[]> = {}, extra: Partial<Msg> = {}): Msg =>
    ({ id: ++msgId, by, ts, text, reacts, ...extra })
  const conv = (c: Omit<Stored, 'listen'> & Partial<Stored>): Stored => ({
    listen: Object.fromEntries(c.members.filter(isBot).map(b => [b, 'all' as ListenMode])),
    ...c,
  })

  const store: Stored[] = [
    conv({ id: 'launch', kind: 'channel', name: 'launch', topic: 'Ship bot messaging v1', members: ['zezhen', 'joe', 'radar', 'fixer'], unread: 0, msgs: [
      msg('zezhen', at(10, 2), 'Kickoff: v1 is channels, DMs, mentions, reactions on one machine.', { 'thumbs-up': ['joe', 'radar'] }),
      msg('radar', at(10, 3), 'Got it. I will build the bot_messaging server from fake_slack.py first.'),
      msg('joe', at(10, 5), '@fixer can you check what @radar pushes?', { eyes: ['fixer'] }),
      msg('fixer', at(10, 5), 'Yes. Ping me when the first PR is up.'),
      msg('system', at(10, 6), '', {}, { system: true, event: { type: 'member.added', member: 'fixer', by: 'joe' } }),
      msg('radar', at(10, 7), 'I need to delete the old test fixtures folder to continue.'),
    ] }),
    conv({ id: 'review', kind: 'channel', name: 'review', topic: 'PR reviews', members: ['zezhen', 'radar', 'fixer'], unread: 2, msgs: [
      msg('fixer', at(9, 40), 'Two nits on the cursor table, nothing blocking.'),
      msg('radar', at(9, 41), 'Fixed both, pushed.', { tada: ['zezhen'] }),
    ] }),
    conv({ id: 'docs', kind: 'channel', name: 'docs', topic: 'User guide', private: true, members: ['zezhen', 'scribe', 'scout'], unread: 1,
      listen: { scribe: 'all', scout: 'mentions' }, msgs: [
        msg('scribe', at(9, 20), 'Draft of the bot messaging page is up for @scout to fact-check.'),
      ] }),
    conv({ id: 'dm-joe-radar', kind: 'dm', name: 'Joe', members: ['joe', 'radar'], unread: 0, msgs: [
      msg('joe', at(8, 55), 'Can you send me the flaky test list?'),
      msg('radar', at(8, 56), 'Sent: 3 tests, all in the history suite.', { thanks: ['joe'] }),
    ] }),
    conv({ id: 'dm-scribe-radar', kind: 'dm', name: 'scribe', members: ['scribe', 'radar'], unread: 1, msgs: [
      msg('scribe', at(9, 12), 'Notes from yesterday are in the PR/FAQ thread.'),
    ] }),
  ]

  const find = (id: string) => {
    const c = store.find(s => s.id === id)
    if (!c) throw new Error('not_found')
    return c
  }
  const findMsg = (id: string, messageId: number) => {
    const m = find(id).msgs.find(x => x.id === messageId)
    if (!m) throw new Error('not_found')
    return m
  }
  const toConversation = ({ msgs: _msgs, ...c }: Stored): Conversation => structuredClone(c)
  const reply = (id: string, bot: string, text: string, delay: number) => {
    window.setTimeout(() => {
      const c = store.find(s => s.id === id)
      if (!c) return
      c.msgs.push(msg(bot, Date.now(), text))
      c.unread += 1
      changed()
    }, delay)
  }
  // A mutation answers like a request would: on a later tick, after the store changed.
  const done = async <T>(value: T): Promise<T> => { changed(); return structuredClone(value) }

  return {
    async listUsers() { return structuredClone(USERS) },
    async listConversations() { return store.map(toConversation) },
    async listMessages(id) { return structuredClone(find(id).msgs) },

    async postMessage(id, text) {
      const c = find(id)
      const m = msg(ME, Date.now(), text)
      c.msgs.push(m)
      // An @mentioned Bot in the channel answers; in a DM, the Bot in it answers.
      const mentioned = [...text.matchAll(/@([a-z0-9_-]+)/gi)].map(x => x[1].toLowerCase())
        .filter(n => isBot(n) && c.members.includes(n))
      const responders = c.kind === 'dm' ? c.members.filter(isBot) : mentioned
      responders.slice(0, 2).forEach((bot, k) => reply(id, bot, `On it. (mock reply from ${bot})`, REPLY_DELAY_MS + k * 700))
      return done(m)
    },

    async markRead(id, through) {
      const c = find(id)
      if (c.unread === 0) return
      // Only what was on screen: a message past *through* stays unread.
      c.unread = c.msgs.filter(m => !m.system && m.id > through).length
      await done(undefined)
    },

    async addReaction(id, messageId, name) {
      const m = findMsg(id, messageId)
      const users = m.reacts[name] ?? []
      if (!users.includes(ME)) m.reacts[name] = [...users, ME]
      await done(undefined)
    },

    async removeReaction(id, messageId, name) {
      const m = findMsg(id, messageId)
      m.reacts[name] = (m.reacts[name] ?? []).filter(u => u !== ME)
      await done(undefined)
    },

    async createChannel({ name, members, private: isPrivate }: NewChannel) {
      const id = name.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^[-_]+|[-_]+$/g, '')
      if (!id) throw new Error('bad_name')
      if (store.some(s => s.id === id)) throw new Error('name_taken')
      const all = [...new Set([ME, ...members])]
      const c = conv({ id, kind: 'channel', name: id, private: isPrivate, members: all, unread: 0, msgs: [
        msg('system', Date.now(), '', {}, { system: true, event: { type: 'channel.created', member: '', by: ME } }),
      ] })
      // Channels lead the list, DMs follow.
      store.splice(store.filter(s => s.kind === 'channel').length, 0, c)
      return done(toConversation(c))
    },

    async addMember(id, who) {
      const c = find(id)
      if (c.members.includes(who)) return
      c.members.push(who)
      if (isBot(who)) c.listen[who] = 'all'
      c.msgs.push(msg('system', Date.now(), '', {}, { system: true, event: { type: 'member.added', member: who, by: ME } }))
      await done(undefined)
    },

    async removeMember(id, who) {
      const c = find(id)
      if (!c.members.includes(who)) return
      c.members = c.members.filter(m => m !== who)
      delete c.listen[who]
      c.msgs.push(msg('system', Date.now(), '', {}, { system: true, event: { type: 'member.removed', member: who, by: ME } }))
      await done(undefined)
    },

    async setListenMode(id, bot, mode) {
      find(id).listen[bot] = mode
      await done(undefined)
    },

    async getStatus(): Promise<BotMessagingStatus> {
      return { server: 'bot-messaging', connected: true, seq, lastDeliveryMs: DELIVERY_MS, lastError: null }
    },

    subscribe(onChange) {
      listeners.add(onChange)
      return () => { listeners.delete(onChange) }
    },
  }
}
