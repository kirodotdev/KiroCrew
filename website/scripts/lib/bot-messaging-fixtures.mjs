/**
 * Bot messaging's `/v1/crew/bot-messaging/*` routes for gateway-free captures,
 * served through Playwright's `page.route` like every other fixture: seeded
 * channels and DMs, each Bot's home channel (`homeOf: <bot>`, opened by
 * `PUT bots/{bot}/home`), and Bots that answer an
 * @mention (or any DM or home post) with a canned reply. The bodies are the Crew
 * API's own shapes (botMessagingHttpApi.ts).
 */

const ME = 'zezhen'
const USERS = {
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
const isBot = id => USERS.users[id]?.kind === 'bot'

/** Fixed clock for the seed rows so every capture renders the same times. */
const DAY = Date.UTC(2026, 11, 16, 0, 0)
const at = (h, m) => DAY + (h * 60 + m) * 60_000
const REPLY_DELAY_MS = 900
const DELIVERY_MS = 400
const BASE = '/v1/crew/bot-messaging'

/** One page's bot messaging state, and the `page.route` handler that serves it. */
export function botMessagingFixture() {
  let msgId = 0
  let seq = 41
  const msg = (by, ts, text, reacts = {}, extra = {}) => ({ id: ++msgId, by, ts, text, reacts, ...extra })
  const conv = c => ({ listen: Object.fromEntries(c.members.filter(isBot).map(b => [b, 'all'])), ...c })
  const store = [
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
    // radar's home, a team chat: the owner and two Shared Crew teammates
    // (Joe, Ana) talk to it in one conversation.
    conv({ id: 'home-radar', kind: 'channel', name: 'home-radar', homeOf: 'radar', members: ['zezhen', 'joe', 'ana', 'radar'], names: { joe: 'Joe', ana: 'Ana' }, unread: 0, msgs: [
      msg('zezhen', at(9, 12), 'Can you fix the flaky login test?'),
      msg('radar', at(9, 14), 'Started a worker for the flaky login test. I will post here when it reports.'),
      msg('radar', at(10, 2), 'The login test is fixed in PR #56501. CI is green.'),
      msg('joe', at(10, 4), 'Does it cover the Safari path too?'),
      msg('radar', at(10, 5), 'Yes. The Safari case now runs in the same suite.'),
      msg('ana', at(10, 19), 'Nice. I will update the release notes.'),
      msg('joe', at(10, 20), '@radar once it lands, can you bump the version too?'),
      msg('radar', at(10, 21), 'Will do right after the merge.'),
      msg('zezhen', at(10, 40), 'Great. Merged. Bump the version and push.'),
    ] }),
    // fixer's home, a solo chat: only the owner talks to it, so it reads as today's Bot chat.
    conv({ id: 'home-fixer', kind: 'channel', name: 'home-fixer', homeOf: 'fixer', members: ['zezhen', 'fixer'], unread: 2, msgs: [
      msg('zezhen', at(9, 40), 'Can you open PRs for the two queue bugs?'),
      msg('fixer', at(9, 41), 'On it.'),
      msg('fixer', at(9, 50), 'Two PRs opened for the queue.'),
      msg('fixer', at(9, 58), 'Both are green. Ready for review.'),
      msg('zezhen', at(10, 3), 'Thanks, reviewing now.'),
    ] }),
    conv({ id: 'dm-scribe-radar', kind: 'dm', name: 'scribe', members: ['scribe', 'radar'], unread: 1, msgs: [
      msg('scribe', at(9, 12), 'Notes from yesterday are in the PR/FAQ thread.'),
    ] }),
  ]
  const find = id => store.find(s => s.id === id)
  const listed = ({ msgs: _msgs, ...c }) => c
  const changed = () => { seq += 1 }

  const answer = (method, parts, body, query) => {
    const [head, id, sub, mid, sub2, name] = parts
    if (method === 'GET' && head === 'users') return [200, USERS]
    if (method === 'GET' && head === 'status') return [200, { server: 'bot-messaging', connected: true, seq, lastDeliveryMs: DELIVERY_MS, lastError: null }]
    if (method === 'GET' && head === 'conversations' && !id) return [200, store.map(listed)]
    if (method === 'PUT' && head === 'bots' && sub === 'home') {
      // `id` is the Bot: its home channel, made on first ask.
      let h = store.find(s => s.homeOf === id)
      if (!h) {
        h = conv({ id: `home-${id}`, kind: 'channel', name: `home-${id}`, homeOf: id, members: [ME, id], unread: 0, msgs: [] })
        store.push(h)
        changed()
      }
      return [200, listed(h)]
    }
    if (method === 'POST' && head === 'channels') {
      const cid = String(body.name || '').toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^[-_]+|[-_]+$/g, '')
      if (!cid) return [400, { error: { code: 'invalid_request' } }]
      if (find(cid)) return [409, { error: { code: 'name_taken' } }]
      const c = conv({ id: cid, kind: 'channel', name: cid, private: !!body.private, members: [...new Set([ME, ...(body.members || [])])], unread: 0, msgs: [
        msg('system', Date.now(), '', {}, { system: true, event: { type: 'channel.created', member: '', by: ME } }),
      ] })
      store.splice(store.filter(s => s.kind === 'channel').length, 0, c)
      changed()
      return [201, listed(c)]
    }
    const c = head === 'conversations' ? find(id) : undefined
    if (!c) return [404, { error: { code: 'not_found' } }]
    if (sub === 'messages' && !mid && method === 'GET') return [200, c.msgs]
    if (sub === 'messages' && !mid && method === 'POST') {
      const m = msg(ME, Date.now(), body.text)
      c.msgs.push(m)
      const mentioned = [...String(body.text).matchAll(/@([a-z0-9_-]+)/gi)].map(x => x[1].toLowerCase()).filter(n => isBot(n) && c.members.includes(n))
      const responders = c.kind === 'dm' || c.homeOf ? c.members.filter(isBot) : mentioned
      responders.slice(0, 2).forEach((bot, k) => setTimeout(() => {
        c.msgs.push(msg(bot, Date.now(), `On it. (mock reply from ${bot})`))
        c.unread += 1
        changed()
      }, REPLY_DELAY_MS + k * 700))
      changed()
      return [200, m]
    }
    if (sub === 'read') {
      const through = Number(query.get('through'))
      c.unread = c.msgs.filter(m => !m.system && m.id > through).length
      changed()
      return [204, null]
    }
    if (sub === 'messages' && sub2 === 'reactions') {
      const m = c.msgs.find(x => x.id === Number(mid))
      if (!m) return [404, { error: { code: 'not_found' } }]
      const users = m.reacts[name] ?? []
      m.reacts[name] = method === 'PUT' ? [...new Set([...users, ME])] : users.filter(u => u !== ME)
      changed()
      return [204, null]
    }
    if (sub === 'members') {
      const who = mid
      if (method === 'PUT' && !c.members.includes(who)) {
        c.members.push(who)
        if (isBot(who)) c.listen[who] = 'all'
        c.msgs.push(msg('system', Date.now(), '', {}, { system: true, event: { type: 'member.added', member: who, by: ME } }))
      } else if (method === 'DELETE' && c.members.includes(who)) {
        c.members = c.members.filter(m => m !== who)
        delete c.listen[who]
        c.msgs.push(msg('system', Date.now(), '', {}, { system: true, event: { type: 'member.removed', member: who, by: ME } }))
      }
      changed()
      return [204, null]
    }
    if (sub === 'bots' && sub2 === 'listen') {
      c.listen[mid] = body.mode
      changed()
      return [204, null]
    }
    return [404, { error: { code: 'not_found' } }]
  }

  /** Fulfil *route* when it is a bot messaging route; false otherwise. */
  return async function serve(route) {
    const req = route.request()
    const url = new URL(req.url())
    if (!url.pathname.startsWith(`${BASE}/`)) return false
    const parts = url.pathname.slice(BASE.length + 1).split('/').map(decodeURIComponent)
    let body = {}
    try { body = req.postDataJSON() ?? {} } catch { body = {} }
    const [status, payload] = answer(req.method(), parts, body, url.searchParams)
    await route.fulfill(payload === null
      ? { status }
      : { status, contentType: 'application/json', body: JSON.stringify(payload) })
    return true
  }
}
