/**
 * What waits on the person on their other crews (`GET /api/notifications/inbox` of each
 * connected crew, read as `remoteInboxWire.ts` says), as items of this bell's list.
 * Pure; the polls are `useRemoteInbox` and the answers `RemoteInboxAnswer`.
 *
 * Every field comes from another machine, so each is checked here before anything draws
 * it, and no path a crew sends is ever requested: an answer's route is built from the
 * item's own ids (`remoteAnswerOf`), and an id the proxy would refuse leaves the item to
 * be answered in its chat.
 */
import type { Question } from '../useQuestionCard'
import { noteRepeat } from './noteRepeat'
import type { NotificationInboxServerItem } from '../../api/client/notifications'
import type { Notification } from '../../types'
import { dispatchIsCommandShaped } from '../../app-sdk/protocol/dispatchShape'

/** The crew an item comes from, by its row in Settings > Remote Crew, or for a relay Crew
 *  (`relay`) by its endpoint ID, which names its tab in this window. */
export interface RemoteCrew { id: string; name: string; relay?: true }

export interface RemoteInboxItem {
  id: string
  kind: 'remote'
  at: number | null
  /** Never set: a key of the crew's own chats names nothing in this gateway's. */
  slot?: undefined
  bot?: undefined
  crew: RemoteCrew
  /** What the crew listed, with every field drawn already checked. */
  remote: RemoteWait
}

export interface RemoteApproval {
  tool: string
  tool_input: string
  tool_purpose: string
  session_allow?: string
  safety_flagged?: string
}

export interface RemoteWait {
  id: string
  title: string
  summary: string
  chatTitle: string
  botName: string
  /** The chat on that crew to open, empty for a wait that names none. */
  open: string
  silenced: boolean
  dismissId: string
  /** What a dismissal names: `dismissId`, and for a recorded question the reply that passes
   *  it on (`askWaitIds`), so that reply does not come back as an item of its own. For a
   *  conductor's item, each request it counts. */
  dismissIds: string[]
  /** On a conductor's one item: how many of its workers wait on a tool approval. */
  crewCount?: number
  /** On that item, which shows no request: Kiro's safety check flagged one it counts. */
  safetyFlagged?: string
  brief: NotificationInboxServerItem['brief']
  context: NotificationInboxServerItem['context']
  what: 'approval' | 'question' | 'choice' | 'note'
  approval?: RemoteApproval
  questions: Question[]
  /** A choice's options left to the chat: sent bare they would run as a command, or the proxy
   *  redacted them. */
  chatOnlyOptions: number
  note?: Notification
  answer: RemoteAnswer | null
}

/** How the crew takes the answer, by ids this page checked. */
export type RemoteAnswer =
  | { via: 'native'; slot: string; request_id: string; request_mid: string }
  | { via: 'coordinator'; approval: string; slot: string; instance: string }
  | { via: 'ask'; ask: string }
  /** A message to the chat: a choice, a card that blocks no call (*answers* names the
   *  wait) or a work item's recorded question (*workItem*). */
  | { via: 'chat'; slot: string; answers: string; form: 'bare' | 'pairs'; workItem?: { id: string; title: string } }
  | { via: 'note'; ts: string; job: string; done: boolean; summary: string }

const text = (v: unknown): string => typeof v === 'string' ? v : ''
const record = (v: unknown): Record<string, unknown> => v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : {}

/** Whether the proxy forwards *v* as one path segment. */
export const isSegment = (v: unknown): v is string =>
  typeof v === 'string' && /^[A-Za-z0-9._~:@!$&'()*+,;=-]+$/.test(v) && !/^\.+$/.test(v)

function questionsOf(raw: unknown): Question[] | null {
  if (!Array.isArray(raw) || !raw.length) return null
  const out: Question[] = []
  for (const entry of raw) {
    const q = record(entry)
    if (!text(q.question) || (q.options !== undefined && !Array.isArray(q.options))) return null
    const options = ((q.options ?? []) as unknown[]).map(record).filter(o => text(o.label))
    out.push({
      question: text(q.question),
      ...(text(q.header) ? { header: text(q.header) } : {}),
      options: options.map(o => ({
        label: text(o.label),
        ...(text(o.description) ? { description: text(o.description) } : {}),
        ...(text(o.consequence) ? { consequence: text(o.consequence) } : {}),
      })),
      ...(q.multiSelect === true ? { multiSelect: true } : {}),
      ...(q.choicesOnly === true ? { choicesOnly: true } : {}),
      ...(text(q.recommended) ? { recommended: text(q.recommended) } : {}),
      ...(text(q.recommended_reason) ? { recommended_reason: text(q.recommended_reason) } : {}),
    } as Question)
  }
  return out
}

/** Whether the proxy took a secret or a link out of *v*: sent back, it would not be what the
 *  crew asked or offered. */
const isRedacted = (v: string) => v.includes('[REDACTED')
/** Whether an answer to *questions* would send only text the crew wrote. *asked*: the
 *  question's own text goes with it. */
const sendsAsWritten = (questions: readonly Question[], asked: boolean) =>
  !questions.some(q => (asked && isRedacted(q.question)) || q.options.some(o => isRedacted(o.label)))

/** One item of a crew's list, or null for one this page cannot read. */
export function remoteItem(crew: RemoteCrew, raw: unknown): RemoteInboxItem | null {
  const item = record(raw)
  const id = text(item.id)
  const what = item.kind
  if (!id || (what !== 'approval' && what !== 'question' && what !== 'choice' && what !== 'note')) return null
  const payload = record(item.payload)
  const slot = text(item.slot)
  const chat = isSegment(slot) ? slot : ''
  // Null is the crew's own word that this wait is decided in its chat.
  const answerable = Array.isArray(item.answer) && item.answer.length > 0
  const wait: RemoteWait = {
    id, what,
    title: text(item.title), summary: text(item.summary), chatTitle: text(item.chat_title),
    botName: text(record(item.member).name), open: isSegment(item.open) ? item.open : '',
    silenced: false, dismissId: text(item.dismiss_id), dismissIds: [],
    brief: record(item.brief) as RemoteWait['brief'], context: record(item.context) as RemoteWait['context'],
    questions: [], chatOnlyOptions: 0, answer: null,
  }
  if (wait.dismissId) wait.dismissIds = [wait.dismissId]
  if (what === 'approval') {
    const a = record(payload.approval)
    const input = a.tool_input
    if (Number.isSafeInteger(item.crew_count) && (item.crew_count as number) > 0) {
      wait.crewCount = item.crew_count as number
      wait.safetyFlagged = text(item.safety_flagged) || undefined
      const requests = (Array.isArray(item.dismiss_ids) ? item.dismiss_ids : []).filter((i): i is string => !!text(i))
      if (wait.dismissId && requests.length) wait.dismissIds = requests
    }
    // A wait that names no request is only its chat's to show.
    if (Object.keys(a).length) wait.approval = {
      tool: text(a.tool), tool_purpose: text(a.tool_purpose), ...(text(a.session_allow) ? { session_allow: text(a.session_allow) } : {}),
      ...(text(a.safety_flagged) ? { safety_flagged: text(a.safety_flagged) } : {}),
      tool_input: typeof input === 'string' ? input : input === undefined || input === null ? '' : JSON.stringify(input, null, 2),
    }
    if (answerable && payload.origin === 'native' && chat && text(item.request_id) && text(item.request_mid)) {
      wait.answer = { via: 'native', slot: chat, request_id: text(item.request_id), request_mid: text(item.request_mid) }
    } else if (answerable && payload.origin === 'coordinator' && isSegment(item.approval_id) && text(item.instance)) {
      wait.answer = { via: 'coordinator', approval: item.approval_id, slot, instance: text(item.instance) }
    }
  } else if (what === 'question') {
    const questions = questionsOf(payload.questions)
    const work = record(payload.work_item)
    if (questions) {
      wait.questions = questions
      if (isSegment(item.ask_id)) wait.answer = answerable ? { via: 'ask', ask: item.ask_id } : null
      else if (chat && text(item.card_id)) wait.answer = { via: 'chat', slot: chat, answers: text(item.card_id), form: 'pairs' }
      else if (chat && id.startsWith('ledger-ask:') && text(work.item_id)) {
        wait.answer = { via: 'chat', slot: chat, answers: text(item.options_ts), form: 'bare', workItem: { id: text(work.item_id), title: text(work.title) } }
        if (wait.dismissId && text(item.options_ts)) wait.dismissIds.push(`options:${chat}:${text(item.options_ts)}`)
      }
      // The desktop app sends no answer that names no wait: its chat could have closed since.
      if (crew.relay && wait.answer?.via === 'chat' && !wait.answer.answers) wait.answer = null
      if (!sendsAsWritten(questions, !work.item_id) || isRedacted(text(work.title))) wait.answer = null
    }
  } else if (what === 'choice') {
    const offered = (Array.isArray(payload.options) ? payload.options : []).filter((o): o is string => typeof o === 'string' && !!o)
    const labels = offered.filter(label => !dispatchIsCommandShaped(label) && !isRedacted(label))
    wait.chatOnlyOptions = offered.length - labels.length
    if (chat && text(item.options_ts)) {
      wait.questions = [{ question: '', options: labels.map(label => ({ label })) } as Question]
      wait.answer = { via: 'chat', slot: chat, answers: text(item.options_ts), form: 'bare' }
    }
  } else {
    const n = record(payload.note)
    const ts = text(item.note_ts)
    wait.silenced = n.silenced === true || !!text(n.silenced)
    wait.note = { ts, kind: text(n.kind), title: text(n.title), body: text(n.body), channel: text(n.channel), priority: text(n.priority), source: text(n.source), crew_api_app: text(n.crew_api_app), asks_now: n.asks_now === true, kas_ask: text(n.kas_ask), approval_id: text(n.approval_id), offers_choices: n.offers_choices === true, ...noteRepeat(n.repeats, n.repeated_at ?? ts) } as unknown as Notification
    const does = (action: string) => answerable && (item.answer as unknown[]).some(a => record(a).action === action)
    if (ts && answerable) wait.answer = {
      via: 'note', ts, done: does('dismiss'),
      job: does('acknowledge') && isSegment(n.job_id) ? n.job_id : '', summary: text(n.body).slice(0, 200),
    }
  }
  const at = typeof item.ts === 'number' && item.ts > 0 ? item.ts * 1000 : null
  // A chat that waits again is another wait, which its dismissal id tells and its id does not.
  return { id: `crew:${crew.id}:${wait.dismissId || id}`, kind: 'remote', at, crew, remote: wait }
}

/** A crew's whole list. Smart notification off on that crew is `enabled: false`. */
export function remoteItems(crew: RemoteCrew, body: unknown): { enabled: boolean; items: RemoteInboxItem[] } {
  const read = record(body)
  if (read.enabled !== true) return { enabled: false, items: [] }
  const seen = new Set<string>()
  const items = (Array.isArray(read.items) ? read.items : []).flatMap(raw => remoteItem(crew, raw) ?? [])
    .filter(item => !seen.has(item.id) && !!seen.add(item.id))
  return { enabled: true, items }
}

/** The names of the wait *item* shows, as the bell tells it from the last one: its own id, and
 *  for a conductor's item one per request it counts, so a new request is news and an
 *  answered one is not. */
export const remoteWaitNames = ({ id, crew, remote }: RemoteInboxItem): string[] =>
  remote.crewCount === undefined || !remote.dismissIds.length ? [id] : remote.dismissIds.map(one => `crew:${crew.id}:${one}`)

/** Whether *item* can be taken off its crew's list: an older crew names no id to do it by. */
export const remoteRemovable = ({ remote }: RemoteInboxItem): boolean =>
  remote.what === 'note' ? remote.answer !== null : !!remote.dismissId

/** Oldest wait first, one with no time last, as `buildInboxItems` sorts this gateway's own. */
export function mergeRemote<T extends { at: number | null }>(own: readonly T[], remote: readonly RemoteInboxItem[]): (T | RemoteInboxItem)[] {
  if (!remote.length) return own as T[]
  return [...own, ...remote].map((item, index) => ({ item, index }))
    .sort((a, b) => a.item.at === null || b.item.at === null
      ? (a.item.at === null ? 1 : 0) - (b.item.at === null ? 1 : 0) || a.index - b.index
      : a.item.at - b.item.at || a.index - b.index)
    .map(({ item }) => item)
}
