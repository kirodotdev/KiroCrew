/**
 * The Bots, asked for before the bundle loads, and the chat to ask for beside them.
 *
 * `index.html` asks for both on the Bots page. The list is the one the gateway built last
 * (`GET /api/members?last=1`): a new one reads files for every Bot, which takes seconds
 * while the gateway is busy, and no chat opens before the page has the rows. An answer
 * marked `last` is read again once the first screen is over (`membersQuery`).
 */
import { safeSetItem } from '../utils/safeStorage'
import type { MemberRosterRow } from './client'

/** The Bot whose chat this browser opened last, and that chat's key: what `index.html` asks
 *  for ahead. The key is a hint. A chat is mounted only on the gateway's own answer. */
const LAST_THREAD_KEY = 'mc-members-last-thread'

type EarlyWindow = Window & { __mcEarlyBots?: Promise<Response> }

export interface EarlyBots {
  members: MemberRosterRow[]
  /** The gateway built this list before the page asked. */
  last?: boolean
}

/** The early list, once. Null when none was asked for or it was not answered with one. */
export async function takeEarlyBots(): Promise<EarlyBots | null> {
  const page = window as EarlyWindow
  const early = page.__mcEarlyBots
  if (!early) return null
  page.__mcEarlyBots = undefined
  try {
    const answer = await early
    const body = answer.ok ? await answer.json() as Partial<EarlyBots> | null : null
    return body && Array.isArray(body.members) ? body as EarlyBots : null
  } catch {
    return null
  }
}

/** The gateway confirmed *slot* as the chat of *member*, which is on screen. */
export function rememberBotChat(member: string, slot: string): void {
  safeSetItem(LAST_THREAD_KEY, JSON.stringify({ member, slot }))
}
