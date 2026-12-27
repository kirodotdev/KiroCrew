/**
 * Bot messaging data seam: every read and write the bot messaging UI makes goes
 * through `botMessagingApi`. Each method is named for the Crew API route it
 * calls (`botMessagingHttpApi.ts`); gateway-free captures serve those routes
 * with `page.route` (scripts/lib/bot-messaging-fixtures.mjs). The chat service owns the data; the Crew API carries
 * the person's actions and a status view (crew-chat-prfaq, "API split").
 *
 *   method            route
 *   listUsers         GET    /v1/crew/bot-messaging/users
 *   listConversations GET    /v1/crew/bot-messaging/conversations
 *   listMessages      GET    /v1/crew/bot-messaging/conversations/{id}/messages[?before={msg}]
 *   postMessage       POST   /v1/crew/bot-messaging/conversations/{id}/messages
 *   markRead          POST   /v1/crew/bot-messaging/conversations/{id}/read
 *   addReaction       PUT    /v1/crew/bot-messaging/conversations/{id}/messages/{msg}/reactions/{name}
 *   removeReaction    DELETE /v1/crew/bot-messaging/conversations/{id}/messages/{msg}/reactions/{name}
 *   createChannel     POST   /v1/crew/bot-messaging/channels
 *   addMember         PUT    /v1/crew/bot-messaging/conversations/{id}/members/{who}
 *   removeMember      DELETE /v1/crew/bot-messaging/conversations/{id}/members/{who}
 *   setListenMode     PUT    /v1/crew/bot-messaging/conversations/{id}/bots/{bot}/listen
 *   getStatus         GET    /v1/crew/bot-messaging/status
 *   openHome          PUT    /v1/crew/bot-messaging/bots/{bot}/home
 *   subscribe         the dashboard event stream (a change in any of the above)
 */
import { createHttpBotMessagingApi } from './botMessagingHttpApi'

export type WhoKind = 'person' | 'bot'
export interface Who { name: string; kind: WhoKind }
export interface BotMessagingUsers { me: string; users: Record<string, Who> }

export interface Msg {
  id: number
  by: string
  ts: number
  text: string
  reacts: Record<string, string[]>
  /** On a message row: whether it is another member's message the signed-in person
   *  had not read, as of the read that returned this row. A server older than
   *  this field sends none. */
  unread?: boolean
  system?: boolean
  /** On a system row: what happened, who did it, and to whom. The page words it. */
  event?: { type: string; member: string; by?: string }
}

export type ListenMode = 'all' | 'mentions'
export interface Conversation {
  id: string
  kind: 'channel' | 'dm'
  name: string
  topic?: string
  private?: boolean
  members: string[]
  /** Unread for the signed-in person. */
  unread: number
  /** Per Bot member: does it watch every message, or only mentions. */
  listen: Record<string, ListenMode>
  /** Set on a Bot's home channel: that Bot's slug. Its messages are what the
   *  Bot's page shows, and the roster's Channels list leaves it out. */
  homeOf?: string
  /** On a home channel: its people's names by id, as they joined (a Shared Crew
   *  teammate is in no user list). */
  names?: Record<string, string>
}

export interface BotMessagingStatus {
  server: string
  connected: boolean
  /** The delivery cursor: the last event sequence number. */
  seq: number
  /** The last delivery's delay from queued to taken by the Bot's session. */
  lastDeliveryMs: number | null
  lastError: string | null
  /** One row per Bot session a channel is delivered to (`GET /status`). */
  sessions?: BotMessagingSessionStatus[]
}

export interface BotMessagingSessionStatus {
  bot: string
  channel: string
  session: string
  pending: number
  lastDeliveryMs: number | null
  lastDeliveryAt: number | null
  lastError: string | null
}

export interface NewChannel { name: string; members: string[]; private: boolean }

export interface BotMessagingApi {
  listUsers(): Promise<BotMessagingUsers>
  listConversations(): Promise<Conversation[]>
  /** The latest *limit* rows, or with *before* the *limit* rows above that row. */
  listMessages(conversationId: string, before: number | undefined, limit: number): Promise<Msg[]>
  postMessage(conversationId: string, text: string): Promise<Msg>
  /** Read up to message *through*, the newest one the reader has on screen. */
  markRead(conversationId: string, through: number): Promise<void>
  addReaction(conversationId: string, messageId: number, name: string): Promise<void>
  removeReaction(conversationId: string, messageId: number, name: string): Promise<void>
  /** Rejects with `name_taken` or `bad_name`. */
  createChannel(channel: NewChannel): Promise<Conversation>
  addMember(conversationId: string, who: string): Promise<void>
  removeMember(conversationId: string, who: string): Promise<void>
  setListenMode(conversationId: string, bot: string, mode: ListenMode): Promise<void>
  getStatus(): Promise<BotMessagingStatus>
  /** Bot *bot*'s home channel, made on first ask; the same one each time. */
  openHome(bot: string): Promise<Conversation>
  /** Calls `onChange` after any change, ours or another member's. */
  subscribe(onChange: () => void): () => void
}

/** Rows one timeline read asks for (`?limit=`; the route's most is 200): a full
 *  page means older rows may be left. A page is what opening a channel loads and
 *  each scroll to the top adds, so it stays a few screens, not the whole history. */
export const TIMELINE_PAGE = 50

export const botMessagingApi: BotMessagingApi = createHttpBotMessagingApi()
