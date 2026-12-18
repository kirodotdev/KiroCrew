/**
 * Bot messaging data seam: every read and write the bot messaging UI makes goes
 * through `botMessagingApi`. Each method is named for the Crew API route it
 * calls (`botMessagingHttpApi.ts`). The in-memory mock answers instead only in a
 * dev build opened with `?bot-messaging=1`, which the capture script uses. The chat service owns the data; the Crew API carries
 * the person's actions and a status view (crew-chat-prfaq, "API split").
 *
 *   method            route
 *   listUsers         GET    /v1/crew/bot-messaging/users
 *   listConversations GET    /v1/crew/bot-messaging/conversations
 *   listMessages      GET    /v1/crew/bot-messaging/conversations/{id}/messages
 *   postMessage       POST   /v1/crew/bot-messaging/conversations/{id}/messages
 *   markRead          POST   /v1/crew/bot-messaging/conversations/{id}/read
 *   addReaction       PUT    /v1/crew/bot-messaging/conversations/{id}/messages/{msg}/reactions/{name}
 *   removeReaction    DELETE /v1/crew/bot-messaging/conversations/{id}/messages/{msg}/reactions/{name}
 *   createChannel     POST   /v1/crew/bot-messaging/channels
 *   addMember         PUT    /v1/crew/bot-messaging/conversations/{id}/members/{who}
 *   removeMember      DELETE /v1/crew/bot-messaging/conversations/{id}/members/{who}
 *   setListenMode     PUT    /v1/crew/bot-messaging/conversations/{id}/bots/{bot}/listen
 *   getStatus         GET    /v1/crew/bot-messaging/status
 *   subscribe         the dashboard event stream (a change in any of the above)
 */
import { safeGetItem } from '../../../utils/safeStorage'
import { createHttpBotMessagingApi } from './botMessagingHttpApi'
import { createMockBotMessagingApi } from './botMessagingMockApi'

export type WhoKind = 'person' | 'bot'
export interface Who { name: string; kind: WhoKind }
export interface BotMessagingUsers { me: string; users: Record<string, Who> }

export interface Msg {
  id: number
  by: string
  ts: number
  text: string
  reacts: Record<string, string[]>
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
}

export interface BotMessagingStatus {
  server: string
  connected: boolean
  /** The delivery cursor: the last event sequence number. */
  seq: number
  /** The last delivery's delay from queued to taken by the Bot's session. */
  lastDeliveryMs: number | null
  lastError: string | null
}

export interface NewChannel { name: string; members: string[]; private: boolean }

export interface BotMessagingApi {
  listUsers(): Promise<BotMessagingUsers>
  listConversations(): Promise<Conversation[]>
  listMessages(conversationId: string): Promise<Msg[]>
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
  /** Calls `onChange` after any change, ours or another member's. */
  subscribe(onChange: () => void): () => void
}

export const BOT_MESSAGING_MOCK_KEY = 'kc-bot-messaging-mock'

/** The dev-only mock: `?bot-messaging=1` (or localStorage `kc-bot-messaging-mock` = `1`).
 *  False in every release build, so the mock never ships live. */
export const BOT_MESSAGING_MOCK = import.meta.env.DEV
  && (new URLSearchParams(window.location.search).get('bot-messaging') ?? safeGetItem(BOT_MESSAGING_MOCK_KEY)) === '1'

export const botMessagingApi: BotMessagingApi = BOT_MESSAGING_MOCK ? createMockBotMessagingApi() : createHttpBotMessagingApi()
