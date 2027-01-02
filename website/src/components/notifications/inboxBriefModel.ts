/**
 * The decision brief an open inbox row shows above its answer: what led here,
 * why the person is needed and, for an approval, what each choice leads to. A
 * person opening the bell usually has no context, so each part is drawn
 * whenever there is something true to show, and never invented.
 *
 * Sources, best first:
 * - what the asker wrote: an `ask_question` card's `brief`;
 * - what the gateway read from the chat (`context` on the items of
 *   `GET /api/notifications/inbox`), joined onto the live client list by the
 *   identifiers both sides carry (`serverIdsFor`);
 * - what the client already holds: an approval's stated purpose, the reply that
 *   offered `[OPTIONS:]`.
 *
 * The recommendation and each option's consequence are the answer control's to
 * draw (`QuestionCard`). An approval never carries a recommendation: a
 * recommendation there could be steered by text the agent read, and the
 * person's decision is the control.
 */
import type { ChatSlot } from '../../types'
import { stripMd } from './notifMeta'
import { approvalWaitId } from './notificationInboxCount'
import type { NotificationInboxServerItem } from '../../api/client/notifications'
import type { InboxItemContext, InboxServerBrief, InboxText, QuestionCardBrief } from '../../types/questionBrief'
import { stripOptionMarkers } from '../../app-sdk/protocol/optionMarker'
import { showInvisible } from '../../utils/invisibleText'
import { spawnHoldReason } from '../../utils/spawnApprovalText'
import { askWaitIds } from '../../pages/chat/command-center/model'
import type { InboxItem } from './notificationInboxModel'
import { remoteWaitNames, type RemoteWait } from './remoteInboxModel'
import { crewRootOf } from '../../lib/crewMode'

/** What the server says about one client item. */
export interface InboxItemExtra {
  brief?: InboxServerBrief
  context?: InboxItemContext
  /** True only when the gateway's read offers this caller an `ack` for the note, or a
   *  reminder's `dismiss`; absent while that read has not answered, so the button waits
   *  for it. */
  ackable?: boolean
}

/** The ids the server gives the item(s) a client item stands for, most specific
 *  first: a coordinator approval by id and instance, a native one by slot,
 *  request id and row mid, a question card by slot and ask or card id, an
 *  `[OPTIONS:]` reply by slot and the reply's stamp, a note by its ts, a
 *  conductor's waiting workers by the conductor, and a chat that waits only in
 *  the chat by its slot, which no other item's is. */
export function serverIdsFor(item: InboxItem, slotByKey: ReadonlyMap<string, ChatSlot>): string[] {
  // Another crew's wait is named by ids of its own gateway.
  if (item.kind === 'remote') return []
  if (item.kind === 'note') return [`note:${item.note.ts}`]
  if (item.kind === 'approval_row') return [approvalWaitId(item.note)]
  const a = item.attention
  const ids: string[] = a.crewCount !== undefined ? [`crew-approval:${a.slot}`] : []
  // A crew worker's item has lost `native`, which offers the buttons; its row mid still says it.
  if (a.approval && (a.native || a.approval.request_mid)) ids.push(`native:${a.slot}:${a.approval.id}:${a.approval.request_mid ?? ''}`)
  else if (a.approval) ids.push(`approval:${a.approval.id}:${a.approval.instance ?? ''}`)
  const q = a.question
  if (q?.ledger_ask) ids.push(q.ledger_ask.id)
  else if (q?.followUp) ids.push(`options:${a.slot}:${slotByKey.get(a.slot)?.options_ts ?? ''}`)
  else if (q && (q.ask_id || q.card_id)) ids.push(`question:${q.slot}:${q.ask_id || q.card_id}`)
  const chat = ids.length ? [] : [`chat:${a.slot}`]
  return [...ids, ...item.noteTs.map(ts => `note:${ts}`), ...chat]
}

/** The text of the reply a follow-up item comes from: the chat's last message, or, once
 *  something was written after that reply (a posted note), the chat's own preview of it,
 *  in plain text as the last message is; empty when the reply is only its options line
 *  (the last message skips that reply for an older one). The gateway's `offering_text` is
 *  the same rule. */
export function offeringText(slot: ChatSlot | undefined): string {
  const { last_message = '', prompt_preview = last_message, last_activity_ts, options_ts } = slot ?? {}
  if (!prompt_preview) return ''
  return !last_activity_ts || last_activity_ts === options_ts ? last_message : stripMd(prompt_preview)
}

const hasText = (s: string | undefined | null): s is string => typeof s === 'string' && !!s.trim()

/** A text of the gateway's `{text, truncated}` shape with something in it. A
 *  value of any other shape is left out, never drawn as an object. */
function usableText(v: unknown): InboxText | undefined {
  if (!v || typeof v !== 'object') return undefined
  const { text, truncated, link_blocks } = v as { text?: unknown; truncated?: unknown; link_blocks?: unknown }
  return hasText(text as string) ? { text: (text as string).trim(), truncated: truncated === true, ...(link_blocks ? { link_blocks } : {}) } : undefined
}

function usableContext(c: InboxItemContext | undefined): InboxItemContext | undefined {
  if (!c || typeof c !== 'object') return undefined
  const raw = c.intent && typeof c.intent === 'object' ? c.intent : undefined
  const intentFields = raw ? { title: usableText(raw.title), initial_intent: usableText(raw.initial_intent), progress: usableText(raw.progress) } : undefined
  const intent = intentFields && (intentFields.title || intentFields.initial_intent || intentFields.progress) ? intentFields : undefined
  const request = usableText(c.request)
  const lastReply = usableText(c.last_reply)
  if (!request && !lastReply && !intent) return undefined
  return { ...(request ? { request } : {}), ...(lastReply ? { last_reply: lastReply } : {}), ...(intent ? { intent } : {}) }
}

/** An Open chat item, a session's approval or input, a Crew conductor's roll-up. */
const namesOnlyItsChat = (item: InboxItem): item is Extract<InboxItem, { kind: 'attention' }> =>
  item.kind === 'attention' && !item.attention.approval && !item.attention.question

/** The workers conductor *root*'s one item counts. One that waits on nothing but a card its
 *  own chat draws (an MCP question is `pending_approval` too, with no request) is that chat's
 *  item instead. The gateway's `_crew_waits`. */
export const crewWaiters = (root: string, slots: Iterable<ChatSlot>): ChatSlot[] =>
  [...slots].filter(s => s.pending_approval && crewRootOf(s) === root && !(s.needs_full_chat && !s.pending_approval_info))

/** The ids of the requests conductor *root*'s workers wait on, as items of their own would
 *  have them; a worker's chat with its activity when its row names none. The gateway's
 *  `_request_ids`. */
function crewWaitIds(root: string, slotByKey: ReadonlyMap<string, ChatSlot>): string[] {
  return crewWaiters(root, slotByKey.values()).flatMap(s => {
    const first = s.pending_approval_info
    const ids = (first ? [first, ...(first.more ?? [])] : []).filter(r => r.request_id).map(r => r.origin === 'native'
      ? `native:${s.key}:${r.request_id}:${r.request_mid || ''}` : `approval:${r.request_id}:${r.request_instance || ''}`)
    return ids.length ? ids : [`chat:${s.key}@${s.last_activity_ts || s.last_turn_ts || ''}`]
  })
}

/** The identity of the wait *item* stands for, for anything kept about it: its id,
 *  plus, for a wait that names nothing but its chat (an Open chat item, a
 *  session's approval or input, a Crew conductor's roll-up), the chat's last
 *  settled activity, so the next wait in the same chat is never read as the
 *  last one. A roll-up adds its workers' requests, which begin and end while the
 *  conductor rests. Settled fields only (`last_activity_ts`, else `last_turn_ts`, the
 *  time `attentionAt` reads too): `last_ts` takes every streamed row, so a key
 *  on it would move mid-turn, and its true value lives in `store/slotLastTs`. */
export function waitKey(item: InboxItem, slotByKey: ReadonlyMap<string, ChatSlot>): string {
  if (!namesOnlyItsChat(item)) return item.id
  const s = slotByKey.get(item.slot)
  const key = `${item.id}@${s?.last_activity_ts || s?.last_turn_ts || ''}`
  return item.attention.crewCount === undefined ? key : [key, ...crewWaitIds(item.slot, slotByKey).sort()].join(' ')
}

/** The ids that take *item* off the inbox when the person dismisses it: the ids the server
 *  gives the wait itself, a chat's with its activity (`waitKey`'s rule and the gateway's
 *  `chat_wait_id`), so the next wait in that chat is listed. The first names the wait; a
 *  recorded question adds the reply that passes it on (`askWaitIds`). A conductor's roll-up
 *  names each request it counts, so the next one of any worker lists it again. None for a
 *  stored note: that one is deleted (`dismissedNotes`). */
export function dismissIdsFor(item: InboxItem, slotByKey: ReadonlyMap<string, ChatSlot>): string[] {
  const q = item.kind === 'attention' ? item.attention.question : undefined
  if (q?.ledger_ask) return askWaitIds({ ...q, ledger_ask: q.ledger_ask }, slotByKey.get(item.slot ?? ''))
  if (item.kind === 'attention' && item.attention.crewCount !== undefined) return crewWaitIds(item.slot, slotByKey)
  return serverIdsFor(item, slotByKey).filter(id => !id.startsWith('note:')).map(id => {
    if (!id.startsWith('chat:')) return id
    const s = slotByKey.get(item.slot ?? '')
    return `${id}@${s?.last_activity_ts || s?.last_turn_ts || ''}`
  })
}

/** The names of the wait *item* shows: it is off the list while every one of them is. One
 *  name, but for a conductor's roll-up, here or on another crew, which has one per request. */
export function waitNames(item: InboxItem, slotByKey: ReadonlyMap<string, ChatSlot>): string[] {
  if (item.kind === 'remote') return remoteWaitNames(item)
  const ids = dismissIdsFor(item, slotByKey)
  return item.kind === 'attention' && item.attention.crewCount !== undefined && ids.length ? ids : [ids[0] ?? item.id]
}

/** The rows of the notification store *item* stands for, which leave with it. */
export const dismissedNotes = (item: InboxItem): readonly string[] => item.kind === 'remote' ? [] : item.kind === 'attention' ? item.noteTs : [item.note.ts]

/** Whether a server id names what its chat waits for now. A note, a coordinator approval
 *  and a work ledger's question can outlive the turn they came from, so the gateway gives
 *  each the chat as it was then: that context is no other item's. */
const isChatsOwnWait = (id: string) => !/^(note|approval|ledger-ask):/.test(id)

/**
 * The server's brief and context for each client item, keyed by the client
 * item's id. A brief is taken only on an exact match, and so is the context,
 * except that an item that names nothing but its chat takes the context of
 * another wait of that chat (`isChatsOwnWait`). One that names its question,
 * reply or approval takes no other's: the read may be of the one after it.
 */
export function joinInboxExtras(
  items: readonly InboxItem[],
  server: readonly NotificationInboxServerItem[] | undefined,
  slotByKey: ReadonlyMap<string, ChatSlot>,
): Map<string, InboxItemExtra> {
  const out = new Map<string, InboxItemExtra>()
  if (!Array.isArray(server) || !server.length) return out
  const byId = new Map(server.map(s => [s.id, s]))
  const contextBySlot = new Map<string, InboxItemContext>()
  for (const s of server) {
    const c = usableContext(s.context)
    if (s.slot && c && isChatsOwnWait(s.id) && !contextBySlot.has(s.slot)) contextBySlot.set(s.slot, c)
  }
  for (const item of items) {
    const exact = serverIdsFor(item, slotByKey).map(id => byId.get(id)).find(Boolean)
    const read = usableContext(exact?.context) ?? (namesOnlyItsChat(item) ? contextBySlot.get(item.slot) : undefined)
    // A choice's own reply is its brief: one the read calls the chat's last reply is an
    // earlier reply, so it never stands above this choice.
    const isChoice = item.kind === 'attention' && !!item.attention.question?.followUp
    const context = isChoice ? usableContext(read && { ...read, last_reply: undefined }) : read
    const brief = exact?.brief && typeof exact.brief === 'object' ? exact.brief : undefined
    const ackable = item.kind === 'note' && Array.isArray(exact?.answer)
      && exact.answer.some((a: unknown) => !!a && typeof a === 'object' && ['ack', 'dismiss'].includes((a as { action?: string }).action ?? ''))
    if (context || brief || ackable) {
      out.set(item.id, { ...(context ? { context } : {}), ...(brief ? { brief } : {}), ...(ackable ? { ackable } : {}) })
    }
  }
  return out
}

/** The parts an open row draws, each only when it has something to say. */
export interface InboxBriefParts {
  /** The asker's own account of what led here. */
  background?: string
  /** What the gateway read from the chat, when the asker gave no account. */
  context?: InboxItemContext
  /** The reply that offered `[OPTIONS:]`, whole, without its tag line (markdown). */
  reply?: InboxText
  whyYou?: string
  /** An approval whose agent gave no reason: the Reason given part says so. */
  whyMissing?: boolean
  /** Why you is the reason an agent stated for the action it wants approved, and is
   *  labelled as that: it says why the action, not why this person. */
  statedReason?: boolean
  /** An approval decided with Approve once and Reject once: say what each leads to. */
  approvalConsequences: boolean
}

/** The brief of another crew's wait: what its own list says of it. */
function remoteBriefParts({ what, brief, context: read, approval }: RemoteWait): InboxBriefParts {
  const context = usableContext(read)
  // `RemoteInboxAnswer` says what each button leads to, beside them.
  if (what === 'approval') {
    const whyYou = hasText(approval?.tool_purpose) ? showInvisible(approval.tool_purpose.trim()) : undefined
    return { context, whyYou, whyMissing: (!!approval && !whyYou) || undefined, statedReason: true, approvalConsequences: false }
  }
  if (what === 'choice') {
    const whole = usableText(brief?.reply)
    const reply = whole ? { ...whole, text: stripOptionMarkers(whole.text).trim() } : undefined
    return { reply: reply?.text ? reply : undefined, context, approvalConsequences: false }
  }
  if (what === 'note') return { context, approvalConsequences: false }
  const background = hasText(brief?.background) ? brief.background.trim() : undefined
  return { background, context: background ? undefined : context, whyYou: hasText(brief?.why_you) ? brief.why_you.trim() : undefined, approvalConsequences: false }
}

export function inboxBriefParts(item: InboxItem, extra: InboxItemExtra | undefined): InboxBriefParts {
  if (item.kind === 'remote') return remoteBriefParts(item.remote)
  const context = extra?.context
  if (item.kind === 'approval_row') {
    // Its buttons are the feed's Approve and Reject, not the once-only pair the
    // fixed sentences describe, so they are not drawn for it. A row adopted from
    // the approvals list holds no stated purpose (its body names only the source
    // and the request), so the gateway's, the request's `tool_purpose`, says why
    // the person is needed; a body that already says it is not repeated.
    // Drawn as the row's body draws its purpose (`approvalNotificationBody`): hidden
    // and reordering characters as their code, since it sits beside Approve.
    const why = extra?.brief?.why_you
    const shown = hasText(why) ? showInvisible(why.trim()) : ''
    const whyYou = shown && !(item.note.body || '').includes(shown) ? shown : undefined
    // Only a brief the gateway sent can say there is none.
    const whyMissing = (!!extra?.brief && !shown && !item.note.approval_reason) || undefined
    return { context, whyYou, whyMissing, statedReason: true, approvalConsequences: false }
  }
  if (item.kind === 'note') {
    // A note's own body is drawn by its answer; the brief adds the chat it names.
    return { context, approvalConsequences: false }
  }
  const a = item.attention
  if (a.kind === 'approval') {
    // Decided here only when the card draws Approve and Reject (not a Crew Mode
    // worker's request, not one only its chat can show). The server's brief is
    // not read: why you is the purpose the client already holds, and the
    // consequences are the dashboard's own translated sentences.
    const decidable = !!a.approval && !a.crewCard
    // Hidden and reordering characters are shown, as every other approval view
    // shows them (`showInvisible`): the purpose sits beside Approve.
    const whyYou = hasText(a.approval?.tool_purpose) ? showInvisible(a.approval!.tool_purpose!.trim()) : undefined
    // A spawn held with a reason has it on its card, as in the Command Center.
    const whyMissing = (!!a.approval && !whyYou && !(!a.native && spawnHoldReason(a.approval.id, a.approval.tool || ''))) || undefined
    return { context, whyYou, whyMissing, statedReason: true, approvalConsequences: decidable }
  }
  const q = a.question
  if (q?.followUp) {
    // The reply is the brief, its one home (`brief.reply`), read whole by the
    // gateway. The slot row holds only a preview of it, which is the row's title.
    const whole = usableText(extra?.brief?.reply)
    const reply = whole ? { ...whole, text: stripOptionMarkers(whole.text).trim() } : undefined
    return { reply: reply?.text ? reply : undefined, context, approvalConsequences: false }
  }
  const brief: QuestionCardBrief | undefined = q?.brief ?? extra?.brief
  const background = hasText(brief?.background) ? brief!.background.trim() : undefined
  return { background, context: background ? undefined : context, whyYou: hasText(brief?.why_you) ? brief!.why_you.trim() : undefined, approvalConsequences: false }
}
