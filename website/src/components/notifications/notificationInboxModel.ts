/**
 * The bell's inbox while Smart notification is on: what
 * waits on the person, across every chat, as one list. Pure; the hook that
 * feeds it is `useNotificationInbox`, and the list is drawn by `NotificationInbox`.
 *
 * Three sources, deduplicated:
 * 1. the Command Center's attention items at fleet scope (approvals, questions,
 *    `[OPTIONS:]` follow-ups, sessions that wait), each answered by `AttentionCard`.
 *    Read with `botSessions`, so each waiting session of a Bot is an item of its
 *    own rather than one "open the Bot's chat" item for the Bot;
 * 2. live approval rows this tab raised (`_local`) that no attention item names:
 *    the Command Center leaves out a coordinator approval whose slot is not in
 *    its scope, and a slotless one (a scheduled job's) has no slot at all. Each
 *    is decided by `decideApprovalRow`;
 * 3. stored notes that wait (`noteWaits`) and are not read, one that Do Not Disturb
 *    or a mute silenced included. A held note, and an ordinary one stored while the
 *    setting was off, is never listed (`noteShown`).
 */
import type { ChatSlot, Notification } from '../../types'
import { addOnce, decidedInItsChat, offeredReplyOptions, sameAsk, slotKey, type AttentionItem } from '../../pages/chat/command-center/model'
import { rowPhase } from '../../store/notificationsSlice'
import { isLiveApprovalRow, isWaitingNote } from './notificationInboxCount'
import { parseTs } from './notifMeta'
import { crewWaiters, waitNames } from './inboxBriefModel'
import { memberSlugOfSlot } from '../../hooks/unreadOnAttention'
import { mateRootOf } from '../../lib/crewMode'
import { noteMember, type NoteMember } from './CrewmateNoteFace'
import type { RemoteInboxItem } from './remoteInboxModel'

type Marks = Parameters<typeof rowPhase>[0]

/** `bot`: the Bot the item comes from, when it is the Bot's own thread or one
 *  of its sessions (or a note the Bot published), so the row can show which. */
export type InboxItem =
  | { id: string; kind: 'attention'; at: number | null; slot: string; bot?: NoteMember; attention: AttentionItem
      /** The stored notes and approval rows this item stands for. The client never reads
       *  them when the item leaves: the gateway settles them where the answer lands, and
       *  until then a note shows on its own. */
      noteTs: readonly string[] }
  | { id: string; kind: 'approval_row'; at: number | null; slot?: string; bot?: NoteMember; note: Notification }
  | { id: string; kind: 'note'; at: number | null; slot?: string; bot?: NoteMember; note: Notification }
  /** One of another crew's own waits, answered over there (`remoteInboxModel.ts`). */
  | RemoteInboxItem

export interface InboxSources {
  attention: readonly AttentionItem[]
  notes: readonly Notification[]
  marks: Marks
  slots: readonly ChatSlot[]
  /** The waits taken off the list without an answer (`waitNames`). */
  dismissed?: readonly string[]
}

/** The Bot whose thread *slot* is, or whose thread dispatched it (`mate_root`),
 *  directly or through another session; undefined off every Bot's tree. */
export function botOfSlot(slot: string | undefined, slotByKey: ReadonlyMap<string, ChatSlot>): NoteMember | undefined {
  if (!slot) return undefined
  const row = slotByKey.get(slot)
  const thread = row?.mode === 'member' ? row : slotByKey.get(mateRootOf(row))
  const slug = thread ? memberSlugOfSlot(thread.key) : null
  return slug && thread?.agent ? { slug, name: thread.agent } : undefined
}

/** Whether an app published *n*: a Bot's chat it names is what it is about, not its sender. */
const isAppNote = (n: Notification): boolean => typeof n.source === 'string' && /^(app|crew-api):/.test(n.source)

function epochMs(value: unknown): number | null {
  if (value === undefined || value === null || value === '') return null
  if (typeof value !== 'string' && typeof value !== 'number') return null
  const ms = parseTs(value).getTime()
  return Number.isFinite(ms) && ms > 0 ? ms : null
}

/** When an attention item started waiting, as far as its source says. A
 *  question and a coordinator approval carry their own time; an item built from
 *  the slot list carries the slot's (its `[OPTIONS:]` reply, else its last
 *  activity, which is when the turn stopped to wait). A worker group carries its
 *  oldest counted worker's activity, else its settled turn stamp (`last_turn_ts`). */
function attentionAt(item: AttentionItem, slot: ChatSlot | undefined, slots: readonly ChatSlot[]): number | null {
  if (item.crewCount !== undefined) {
    const times = crewWaiters(item.slot, slots).map(w => epochMs(w.last_activity_ts || w.last_turn_ts)).filter((at): at is number => at !== null)
    return times.length ? Math.min(...times) : null
  }
  const own = (item.approval as { ts?: unknown } | undefined)?.ts ?? (item.question as { ts?: unknown } | undefined)?.ts
  if (own !== undefined) return epochMs(own)
  if (item.question?.followUp && slot?.options_ts) return epochMs(slot.options_ts)
  return epochMs(slot?.last_activity_ts)
}

/** Whether *item* is the very coordinator request stored row *n* names: id and instance. */
function isRequestOf(item: AttentionItem, n: Notification): boolean {
  const a = item.approval
  return !!a && !item.native && a.id === n.approval_id && (a.instance || '') === (n.approval_instance || '')
}

/** Whether an attention item already stands for local approval row *n*: the
 *  same coordinator request (id and instance), or, for a row that offers no
 *  decision of its own (one only its chat decides, `decidedInItsChat`; a Crew
 *  Mode worker's request), an approval item on the row's slot. */
function covers(item: AttentionItem, n: Notification): boolean {
  if (item.kind !== 'approval') return false
  if (isRequestOf(item, n)) return true
  return (decidedInItsChat(n, n.slot) || !!n.crew_member) && !!n.slot && item.slot === slotKey(n.slot)
}

/** Whether stored note *n* is the same wait as *slot*'s live `[OPTIONS:]` reply:
 *  the reply it was cut from (`reply_ts`). A note that names none is another wait,
 *  whatever choices it lists. The gateway's inbox route reads the same identity
 *  (`inbox.same_wait`), so both list the wait once; both are pinned to one case
 *  table (`test/fixtures/inbox_same_wait_cases.json`). */
export function sameWait(n: Notification, slot: ChatSlot | undefined): boolean {
  if (!slot || !n.slot || slotKey(n.slot) !== slot.key) return false
  // A queued message hides the offer, for it may be the answer; the wait is still that reply's.
  return offeredReplyOptions({ ...slot, queue_depth: 0 }).length > 0 && !!n.reply_ts && n.reply_ts === slot.options_ts
}

/** Whether stored note *n* stands for the wait chat *slot* is listed by with Open
 *  chat: a KAS workflow step's ask (`kas_ask`) in that chat. The route's
 *  `inbox.mirrors_chat_wait`; both are pinned to one case table
 *  (`test/fixtures/inbox_same_wait_cases.json`). */
export function mirrorsChatWait(n: Notification, slot: string): boolean {
  return !!slot && !!n.slot && slotKey(n.slot) === slot && typeof n.kas_ask === 'string' && !!n.kas_ask
}

/**
 * The inbox, oldest wait first. Oldest first because each row is a request in
 * a queue the person works through, and the one waiting longest has held its
 * agent longest; it also keeps the order still while new requests arrive at
 * the bottom. Items whose source names no time follow the timed ones, in the
 * order their sources list them; ties keep source order (the sort is stable).
 */
/** Whether Do Not Disturb or a mute silenced *item*'s note: the sheet lists it under
 *  Show muted, and nothing counts it. */
export const isMutedItem = (item: InboxItem): boolean => item.kind === 'remote' ? item.remote.silenced : item.kind === 'note' && !!item.note.silenced

/** How many items count as waiting: every item but a muted one (`isMutedItem`). The
 *  bell's badge and the sheet's own count read this one rule. */
export function waitingItemCount(items: readonly InboxItem[]): number {
  return items.filter(i => !isMutedItem(i)).length
}

/** The attention items as the bell lists them: an approval only its chat decides
 *  (`decidedInItsChat`) becomes that chat's one Open chat item, the item the Command
 *  Center gives a deny-rule override. The Command Center itself keeps its buttons. A
 *  conductor's item counts its `crewWaiters`, and goes when it has none. */
function bellAttention(attention: readonly AttentionItem[], slots: readonly ChatSlot[]): AttentionItem[] {
  const out: AttentionItem[] = []
  for (const item of attention) if (item.crewCount !== undefined) {
    const crewCount = crewWaiters(item.slot, slots).length
    if (crewCount) out.push({ ...item, crewCount })
  } else addOnce(out, item.kind === 'approval' && item.approval && decidedInItsChat(item.approval, item.slot)
    // A Crew Mode worker's keeps its conductor (`crewCard`), whose chat holds the card.
    ? { id: `session-approval:${item.slot}`, slot: item.slot, kind: item.kind, approvalMode: item.approvalMode, safety_flagged: item.approval.safety_flagged, ...(item.crewCard ? { crewCard: item.crewCard } : {}) }
    : item)
  return out
}

export function buildInboxItems({ attention, notes, marks, slots, dismissed = [] }: InboxSources): InboxItem[] {
  const gone = new Set(dismissed)
  const slotByKey = new Map(slots.map(s => [s.key, s]))
  const out: InboxItem[] = []
  const attentionItems = bellAttention(attention, slots).map(item => ({
    id: item.id, kind: 'attention' as const, slot: item.slot, attention: item, bot: botOfSlot(item.slot, slotByKey),
    at: attentionAt(item, slotByKey.get(item.slot), slots), noteTs: [] as string[],
  }))
  out.push(...attentionItems)
  // A wait only the chat can answer (a change card, a guide offer, a browser ask,
  // an MCP elicitation: `needs_full_chat`) has no attention row of its own, so it is
  // listed here with Open chat, as the gateway's route lists it (`chat:<slot>`).
  // A question of the work ledger is another wait: answering it leaves the chat's own.
  const covered = new Set(attentionItems.filter(a => a.attention.crewCount === undefined && !a.attention.question?.ledger_ask).map(a => a.slot))
  for (const s of slots) {
    if (!s.needs_full_chat || covered.has(s.key)) continue
    const attention: AttentionItem = { id: `full-chat:${s.key}`, slot: s.key, kind: 'open_session' }
    out.push({ id: attention.id, kind: 'attention', slot: s.key, attention, bot: botOfSlot(s.key, slotByKey),
      at: epochMs(s.last_activity_ts), noteTs: [] })
  }
  for (const row of notes) {
    // A stored row is untrusted: an app's note may carry a `slot` that names no chat.
    const n = row.slot === undefined || typeof row.slot === 'string' ? row : { ...row, slot: undefined }
    if (isLiveApprovalRow(n, marks)) {
      // Its own request first: the chat may hold another one that is also decided there.
      const owner = attentionItems.find(a => isRequestOf(a.attention, n)) ?? attentionItems.find(a => covers(a.attention, n))
      if (owner) { owner.noteTs.push(n.ts); continue }
      out.push({ id: `approval-row:${n.ts}`, kind: 'approval_row', at: epochMs(n.ts), slot: n.slot || undefined, bot: botOfSlot(n.crew_member ?? n.slot, slotByKey), note: n })
    } else if (isWaitingNote(n)) {
      // A note that is the same wait as the session's live reply (`sameWait`) is
      // that reply's: the live item answers it in place, and it is read when that
      // item leaves. Any other note is another wait and stays an item of its own.
      const chatRow = n.slot ? slotByKey.get(slotKey(n.slot)) : undefined
      if (chatRow && sameWait(n, chatRow)) {
        const live = attentionItems.find(a => a.slot === chatRow.key && a.attention.question && (a.attention.question.followUp
          // The reply passes on a question of the work ledger, which is the item then.
          || (a.attention.question.ledger_ask && sameAsk(a.attention.question, offeredReplyOptions({ ...chatRow, queue_depth: 0 })))))
        if (live) { live.noteTs.push(n.ts); continue }
        // With a message queued the chat offers no choice, for that message may be the
        // answer, so its note is no wait of its own either, as the route reads it.
        if ((chatRow.queue_depth ?? 0) > 0) continue
      }
      // A KAS workflow step's ask note is the chat's own needs-input wait, answered
      // in the chat (`mirrorsChatWait`, the route's `inbox.mirrors_chat_wait`); the
      // gateway reads the note once the ask is gone.
      const chat = attentionItems.find(a => a.attention.kind === 'open_session' && mirrorsChatWait(n, a.slot))
      if (chat) { chat.noteTs.push(n.ts); continue }
      out.push({ id: `note:${n.ts}`, kind: 'note', at: epochMs(n.ts), slot: n.slot || undefined, bot: noteMember(n) ?? (isAppNote(n) ? undefined : botOfSlot(n.slot, slotByKey)), note: n })
    }
  }
  // Left out last, so a note folded into a dismissed wait goes with it.
  return out
    .filter(item => !gone.size || !waitNames(item, slotByKey).every(name => gone.has(name)))
    .map((item, index) => ({ item, index }))
    .sort((a, b) => a.item.at === null || b.item.at === null
      ? (a.item.at === null ? 1 : 0) - (b.item.at === null ? 1 : 0) || a.index - b.index
      : a.item.at - b.item.at || a.index - b.index)
    .map(({ item }) => item)
}

/** The inbox row a note opened from the banner or the approval toast stands for. */
export function inboxItemForNote(items: readonly InboxItem[], ts: string): InboxItem | undefined {
  return items.find(item => item.kind === 'remote' ? false : item.kind === 'attention' ? item.noteTs.includes(ts) : item.note.ts === ts)
}
