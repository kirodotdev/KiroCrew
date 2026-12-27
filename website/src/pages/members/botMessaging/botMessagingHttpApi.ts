/**
 * The real `BotMessagingApi`: the gateway's owner-only `/v1/crew/bot-messaging/*` routes
 * (`dashboard/crew_api_bot_messaging.py`), through the blessed transport so every
 * call carries the dashboard session and its auth recovery.
 *
 * `subscribe` polls: the routes have no event stream yet, so a change another
 * member made (a Bot's reply) shows within `POLL_MS`.
 */
import { apiTransport as t } from '../../../api/apiTransport'
import { ApiError } from '../../../api/apiError'
import type { Conversation, BotMessagingApi, BotMessagingStatus, BotMessagingUsers, ListenMode, Msg, NewChannel } from './botMessagingApi'

const BASE = '/v1/crew/bot-messaging'
// shortcut: polling stands in for the dashboard event stream; switch subscribe to
// it once bot messaging changes are published there.
const POLL_MS = 2000

const conv = (id: string) => `${BASE}/conversations/${encodeURIComponent(id)}`
const msg = (id: string, messageId: number) => `${conv(id)}/messages/${messageId}`

/** The error code of a Crew API refusal, or ''. */
function codeOf(e: unknown): string {
  if (!(e instanceof ApiError)) return ''
  try {
    const parsed = JSON.parse(e.body) as { error?: { code?: unknown }; code?: unknown }
    const code = parsed.error && typeof parsed.error === 'object' ? parsed.error.code : parsed.code
    return typeof code === 'string' ? code : ''
  } catch {
    return ''
  }
}

const read = async <T>(r: Promise<Response>): Promise<T> => (await t.j(await r)) as T
const done = async (r: Promise<Response>): Promise<void> => { await t.jNullable(await r) }

export function createHttpBotMessagingApi(): BotMessagingApi {
  return {
    listUsers: () => read<BotMessagingUsers>(t.get(`${BASE}/users`)),
    listConversations: () => read<Conversation[]>(t.get(`${BASE}/conversations`)),
    // A gateway older than `?limit=` sends its whole 200-row page: only the newest
    // *limit* rows are kept, so a page longer than asked never reads as history's end
    // and the rows left out come with the next page above.
    listMessages: async (id, before, limit) =>
      (await read<Msg[]>(t.get(`${conv(id)}/messages?limit=${limit}${before ? `&before=${encodeURIComponent(String(before))}` : ''}`))).slice(-limit),
    postMessage: (id, text) => read<Msg>(t.post(`${conv(id)}/messages`, { text })),
    markRead: (id, through) => done(t.post(`${conv(id)}/read?through=${encodeURIComponent(String(through))}`)),
    addReaction: (id, messageId, name) => done(t.put(`${msg(id, messageId)}/reactions/${encodeURIComponent(name)}`, {})),
    removeReaction: (id, messageId, name) => done(t.del(`${msg(id, messageId)}/reactions/${encodeURIComponent(name)}`)),
    createChannel: async (channel: NewChannel) => {
      try {
        return await read<Conversation>(t.post(`${BASE}/channels`, channel))
      } catch (e) {
        const code = codeOf(e)
        throw code === 'name_taken' ? new Error('name_taken') : code === 'invalid_request' ? new Error('bad_name') : e
      }
    },
    addMember: (id, who) => done(t.put(`${conv(id)}/members/${encodeURIComponent(who)}`, {})),
    removeMember: (id, who) => done(t.del(`${conv(id)}/members/${encodeURIComponent(who)}`)),
    setListenMode: (id, bot, mode: ListenMode) => done(t.put(`${conv(id)}/bots/${encodeURIComponent(bot)}/listen`, { mode })),
    getStatus: () => read<BotMessagingStatus>(t.get(`${BASE}/status`)),
    openHome: (bot) => read<Conversation>(t.put(`${BASE}/bots/${encodeURIComponent(bot)}/home`, {})),
    subscribe(onChange) {
      const timer = window.setInterval(onChange, POLL_MS)
      return () => { window.clearInterval(timer) }
    },
  }
}
