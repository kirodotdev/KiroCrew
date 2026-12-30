/**
 * The names the "work is still running" question shows. The gateway names a chat by
 * its slot key, an internal id: these reads turn it into the chat's title or its Bot's
 * name, both of which the person who is asked already sees in the chat list.
 */
import { i18nT } from '../i18n/t'
import { isAssistantMember } from '../lib/assistantMember'
import { sessionDisplayTitle } from './sessionDisplayTitle'
import type { WorkHolder } from './workInFlight'

export interface ChatRow {
  key: string
  title?: string | null
  mode?: string
  agent?: string
}

export interface BotRow {
  name: string
  slot_key?: string
  display_name?: string
}

/** Kinds whose name is not a chat's: a scheduled job's own name, a source's label. */
const NOT_A_CHAT = new Set(['script', 'unreadable'])

/** The question waits this long for a list, then asks with the kinds alone. */
const LIST_WAIT_MS = 3000

/** What the gateway ends a name with when it had to shorten it (`work_holders.NAME_MAX_CHARS`). */
const CUT = '...'

function namesAChat(h: WorkHolder): boolean {
  return h.name !== '' && !NOT_A_CHAT.has(h.kind)
}

/** The one chat *name* stands for; none when a shortened name fits more than one. */
function chatOf(name: string, chats: readonly ChatRow[]): ChatRow | undefined {
  const exact = chats.find(c => c.key === name)
  if (exact || !name.endsWith(CUT)) return exact
  const start = name.slice(0, -CUT.length)
  const fits = chats.filter(c => c.key.startsWith(start))
  return fits.length === 1 ? fits[0] : undefined
}

function botName(chat: ChatRow, bots: readonly BotRow[]): string {
  const bot = bots.find(b => b.slot_key === chat.key) ?? bots.find(b => b.name === chat.agent)
  const name = bot?.name ?? chat.agent ?? ''
  return bot?.display_name?.trim()
    || (isAssistantMember({ name }) ? i18nT('components.assistantWelcome.default_name') : name)
}

/** What *list* answers, or null when it fails or takes too long. */
async function soon<T>(list: Promise<T>): Promise<T | null> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), LIST_WAIT_MS) })
  return Promise.race([list.catch(() => null), late]).finally(() => clearTimeout(timer))
}

/**
 * *holders* with each chat's slot key replaced by what the chat is called. A chat no
 * list answers for keeps its kind alone ("chat turn"), never the key.
 */
export async function withChatTitles(
  holders: WorkHolder[],
  read: { chats: () => Promise<unknown>; bots: () => Promise<{ members?: BotRow[] }> },
): Promise<WorkHolder[]> {
  if (!holders.some(namesAChat)) return holders
  const answer = await soon(read.chats())
  const chats: ChatRow[] = Array.isArray(answer) ? answer : []
  const found = new Map(holders.filter(namesAChat).map(h => [h.name, chatOf(h.name, chats)]))
  const bots = [...found.values()].some(c => c?.mode === 'member')
    ? (await soon(read.bots()))?.members ?? []
    : []
  return holders.map(h => {
    if (!namesAChat(h)) return h
    const chat = found.get(h.name)
    if (!chat) return { ...h, name: '' }
    return { ...h, name: chat.mode === 'member' ? botName(chat, bots) : sessionDisplayTitle(chat) }
  })
}
