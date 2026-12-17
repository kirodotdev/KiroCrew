import { createSlice, createAsyncThunk, isDraft, original, type PayloadAction } from '@reduxjs/toolkit'
import { api } from '../api/client'
import { ApiError, isTerminalApprovalRefusal } from '../api/apiError'
import { isNoteAnswer } from '../api/noteFeedback'
import type { CoordinatorApprovalTarget, Notification } from '../types'
import { coordinatorTarget, approvalTargetKey, sameApprovalTarget } from '../types/approvalTarget'
import { jsonEqual } from '../utils/structuralEqual'
import { registerModuleStateReset } from '../lib/moduleStateReset'

interface NotificationsState {
  items: Notification[]
  /** Bumped by every clear-all (local thunk or the `notifications_clear` WS
   *  frame from another view). A fetch stamps the generation it started under,
   *  so a response rendered BEFORE a clear is recognised as stale and dropped
   *  instead of replacing the emptied list — which would resurrect the rows
   *  and the bell badge with them. */
  clearSeq: number
  /** Monotonic counter of LOCAL ack-state changes (optimistic ack/unack
   *  thunks, their confirmations, and ack/unack WS frames from any view) and
   *  of answers stored on a note (`setNotificationFeedback`). A
   *  fetch snapshots it at request start; the fulfilled reducer keeps any local
   *  ack flag or answer stamped after that snapshot, because the response was rendered
   *  before the change and applying it verbatim would revert the newer local
   *  state. Optional because state persisted before these fields existed
   *  rehydrates without them, and every read must stay defensive. */
  ackSeq?: number
  /** ts → the `ackSeq` at which that item's ack flag last changed locally.
   *  Read by the fetch-merge to decide, per item, whether the local flag is
   *  newer than the response. An entry is dropped whenever its item leaves
   *  `items` — deleted, cleared, or evicted by the ring cap — so the map is
   *  bounded by the same cap and cannot retain stamps for rows the list no
   *  longer holds. */
  ackSeqByTs?: Record<string, number>
  /** ts → the `ackSeq` at which the owner's answer on that item last reached
   *  this view, read by the fetch merge as `ackSeqByTs` is for the ack flag,
   *  and dropped with its item the same way. */
  feedbackSeqByTs?: Record<string, number>
  /** requestId of an ack-all in flight → the ts of the rows it flipped to read,
   *  so a refused ack-all puts back only those (`ackAllNotifications.rejected`). */
  ackAllFlipped?: Record<string, string[]>
  /** The ts of every approval row that can no longer be decided although it
   *  is still listed: a decide this tab sent was refused as no longer pending
   *  (`isTerminalApprovalRefusal`), and the row says so as status, not an
   *  error. An
   *  `approval_resolved` frame removes a live row instead: only a refused
   *  press keeps one, to say why. A retired row is also read: it no longer
   *  asks for anything, so `approvalDecisionSettled` marks it read in this tab and
   *  it leaves the unread badge. Its Approve/Reject are withdrawn. A dismiss that succeeds
   *  removes it, and so does a reload or reconnect, whose refetch does not list
   *  this tab's own rows.
   *  An approval row is this tab's copy of a pending request (the `approval`
   *  frame and the reconnect reconcile add it; the notification store holds
   *  none), so a reload drops every one and the reconcile adds back only
   *  what `/api/approvals` still lists as pending.
   *  Held here rather than in a component so the page feed, the bell popover
   *  (which remounts on every open) and the detail panel agree.
   *  The value is `true` for a refusal. A press that failed retryably on a
   *  request a frame ended meanwhile retires the row the same way, holding
   *  `{ failed }`, the reason the row quotes (`''` when there is none to
   *  quote): nothing is left to retry, and the failure must still be said. */
  retiredApprovals?: Record<string, RetiredApproval>
  /** ts → the decision this tab has in flight on that approval row. A row's
   *  decision lifecycle is idle (no entry) -> deciding (an entry) -> settled
   *  (the entry is gone and the row has left, is retired, or is in
   *  `dismissFailed`). `inFlight` counts the presses still awaiting a
   *  response. `ended` records that a frame (resolved, decided on
   *  another surface) ended the request while it was deciding: the row stays
   *  until the response settles, because a refusal must still be shown on
   *  it, and leaves then if nothing else claimed it. `dismissed` records that
   *  this tab's user closed the row or cleared the list meanwhile: the request
   *  may still be pending, so a retryable failure removes the row, as asked,
   *  rather than retire it as no longer pending. */
  approvalDecisions?: Record<string, { inFlight: number; ended: boolean; dismissed?: boolean }>
  /** ts → a stored note whose decision landed but whose DELETE the server
   *  refused (`decided`), so it is still listed. The row stays with that
   *  notice, its Approve/Reject are withdrawn, and its close X (always
   *  shown) tries again. */
  dismissFailed?: Record<string, 'decided'>
  /** Monotonic counter of membership changes: a keyed note arriving (it
   *  replaces any note held under its key), `notification_dismiss`, and a
   *  confirmed delete. A fetch snapshots it at request start, as it does
   *  `ackSeq`. Optional for the same rehydration reason. */
  membershipSeq?: number
  /** ts → the `membershipSeq` at which a keyed note arrived. The fetch merge keeps
   *  a note that arrived after its request began: the response predates it. */
  keyedAtByTs?: Record<string, number>
  /** ts → the `membershipSeq` at which a note was replaced, dismissed or
   *  deleted. The fetch merge drops a row withdrawn after its request began, so
   *  a stale snapshot cannot bring it back. Bounded to the newest
   *  `NOTIFICATIONS_RING_CAP` entries. */
  withdrawnAtByTs?: Record<string, number>
  /** True once a fetch has landed in this tab. Until then `items` holds only
   *  live arrivals, not the notes the server already has, so it cannot say
   *  which of a chat's cron notes are unread (`useAckCronNotesInView`, #24080).
   *  A failed fetch leaves it as it was. */
  loaded?: boolean
}

/** Why a listed approval row can no longer be decided (`retiredApprovals`). */
export type RetiredApproval = true | { failed: string }

/** Where a listed row stands in its approval decision. Every reader of
 *  `retiredApprovals` and `dismissFailed` goes through `rowPhase`, so no
 *  reader can consult one mark and miss the other. */
export interface ApprovalRowPhase {
  /** `live`: nothing settled it, so it can still be decided (a decision may
   *  be in flight). `retired`: it can no longer be decided. `decided`: a
   *  decision on it landed and only its DELETE failed. */
  phase: 'live' | 'retired' | 'decided'
  /** On a retired row whose press failed after its request ended, the reason
   *  to quote (`''` if none); otherwise `null`. */
  endedFailure: string | null
  /** A DELETE after a landed decision failed, so the row is still listed. */
  dismissFailed: boolean
}

type ApprovalMarks = Pick<NotificationsState, 'retiredApprovals' | 'dismissFailed'>

/** The marks `rowPhase` reads, for a view that subscribes to them alone
 *  (select it with `shallowEqual`). */
export const approvalMarks = (notifications: NotificationsState): ApprovalMarks =>
  ({ retiredApprovals: notifications.retiredApprovals, dismissFailed: notifications.dismissFailed })

export const rowPhase = (notifications: ApprovalMarks, ts: string): ApprovalRowPhase => {
  const retired = notifications.retiredApprovals ?? {}
  const dismissFailed = Object.hasOwn(notifications.dismissFailed ?? {}, ts)
  if (!Object.hasOwn(retired, ts)) return { phase: dismissFailed ? 'decided' : 'live', endedFailure: null, dismissFailed }
  const mark = retired[ts]
  return { phase: 'retired', endedFailure: typeof mark === 'object' ? mark.failed : null, dismissFailed }
}

const initialState: NotificationsState = {
  items: [], clearSeq: 0, ackSeq: 0, ackSeqByTs: {}, feedbackSeqByTs: {}, retiredApprovals: {}, approvalDecisions: {}, dismissFailed: {},
  membershipSeq: 0, keyedAtByTs: {}, withdrawnAtByTs: {},
}

/** Ring-buffer cap on the notifications list. Without it, `items` grows
 *  monotonically for the tab's lifetime (ack only flips a flag) — part of
 *  the long-lived-tab heap retention class. Applied on both the
 *  live SSE path and the fetch path so the page and the bell see one
 *  consistent bounded list; oldest entries drop first. Older history stays
 *  in the backend notification log. */
export const NOTIFICATIONS_RING_CAP = 200


/** True when an attention surface must skip *n*.
 *
 *  The backend stamps both halves and states the contract in
 *  `kiro_crew/notifications/settings.py`: muting a channel keeps the note in
 *  history but sets `silenced: true` and forces `priority: "passive"`, "so every
 *  attention surface (badge count, sound, native banner, feed styling) skips
 *  it". `notification_coordinator.unread_count()` applies both halves to the
 *  `unread` number `GET /api/notifications` returns.
 *
 *  Both halves are checked, not just `silenced`: a channel default or a
 *  producer-requested `passive` (a subagent completion, say) is never muted and
 *  so carries no `silenced` flag, yet the backend already leaves it out of the
 *  unread count. It lives beside the notifications state rather than inside one
 *  consumer, so the attention surfaces that read it cannot drift apart: two of
 *  them disagreeing about what "silenced" means is the class of defect this
 *  predicate exists to close. */
export function isSilencedNote(n: Pick<Notification, 'silenced' | 'priority'>): boolean {
  return !!n.silenced || n.priority === 'passive'
}

/** Stamp a local ack-state change on `ts`. Called for EVERY ack/unack signal
 *  that reaches an item, including one whose flag already matches: the backend
 *  broadcasts an ack to every socket with no originator exclusion, so the view
 *  that acked receives its own echo, and that echo is recency evidence even
 *  though it changes no pixel. Skipping it would leave the stamp equal to the
 *  snapshot of a fetch already in flight, and the merge below would then adopt
 *  that fetch's stale copy. The `?? 0` / `??=` guards keep the reducer safe on
 *  state rehydrated before these fields existed. */
const markAck = (state: NotificationsState, ts: string) => {
  state.ackSeq = (state.ackSeq ?? 0) + 1
  ;(state.ackSeqByTs ??= {})[ts] = state.ackSeq
}

/** Drop stamps for items `items` no longer holds. The one chokepoint for it,
 *  called from every path that shrinks the list — delete, WS remove, clear, a
 *  ring-cap eviction, and the fetch merge — because a stamp outliving its item
 *  is unreachable state that would accumulate for the tab's lifetime, which is
 *  the retention class `NOTIFICATIONS_RING_CAP` exists to close. */
const pruneAckStamps = (state: NotificationsState) => {
  const live = new Set(state.items.map(n => n.ts))
  // The per-row marks go with their row, so a refetch that no longer lists a
  // row drops its retired mark with it.
  for (const map of [state.ackSeqByTs, state.feedbackSeqByTs, state.retiredApprovals, state.approvalDecisions, state.dismissFailed]) {
    if (!map) continue
    for (const ts of Object.keys(map)) {
      if (!live.has(ts)) delete map[ts]
    }
  }
}

/** The one ring cap, used by every path that grows the list. It evicts the
 *  oldest rows, except a row with a decision in flight: that decision's
 *  response must still land on it, the same rule `replaceRows` keeps for a
 *  snapshot. A settled row (retired, or a failed DELETE) is evicted like any
 *  other note. The list can exceed the cap only by rows this tab is deciding,
 *  and an evicted row's marks leave with it. */
const capRows = (state: NotificationsState, items: Notification[]): Notification[] => {
  let excess = items.length - NOTIFICATIONS_RING_CAP
  if (excess <= 0) return items
  const deciding = state.approvalDecisions ?? {}
  return items.filter(n => {
    if (excess > 0 && !Object.hasOwn(deciding, n.ts)) { excess -= 1; return false }
    return true
  })
}

const removeRow = (state: NotificationsState, ts: string) => {
  // A row already gone keeps the list itself, as `replaceRows` does: a note this
  // tab deletes is removed twice, by its `notification_dismiss` frame and by its
  // DELETE confirmation, and the second must not hand every list reader a new array.
  const rows = state.items.filter(n => n.ts !== ts)
  if (rows.length !== state.items.length) state.items = rows
  pruneAckStamps(state)
}

/** The one way a snapshot or a clear replaces the whole list. A row with a
 *  decision still in flight survives it, together with its marks, so that
 *  decision's response can still land on it: a refusal is rendered on the
 *  row, a landed decision removes it. A clear marks such a row dismissed
 *  (`dismissed`), so it leaves once its response settles unless a refusal or
 *  a failed DELETE claims it. Each kept row goes back right
 *  after the nearest earlier row the incoming list still holds (ts formats
 *  differ between stored notes and this tab's own rows, so position, not ts,
 *  places it). `keepHeld` keeps every held row the snapshot does not list,
 *  except a keyed note it lists a replacement for. The list is then held to
 *  the ring cap by `capRows`. */
const replaceRows = (
  state: NotificationsState,
  incoming: Notification[],
  { endDeciding, keepHeld = false }: { endDeciding: boolean; keepHeld?: boolean },
) => {
  const deciding = state.approvalDecisions ?? {}
  const listed = new Set(incoming.map(n => n.ts))
  // The held (non-draft) rows, so a snapshot that repeats them keeps both
  // the row objects and the list itself.
  const prior = (isDraft(state.items) ? original(state.items) : undefined) ?? state.items
  const replaced = (n: Notification) => !!n.key && incoming.some(m => m.key === n.key && m.source === n.source)
  const held = (n: Notification) => keepHeld && !replaced(n)
  const keptAt = prior.flatMap((n, i) => ((held(n) || Object.hasOwn(deciding, n.ts)) && !listed.has(n.ts) ? [i] : []))
  if (endDeciding) for (const i of keptAt) deciding[prior[i].ts].dismissed = true
  const next = [...incoming]
  for (const i of keptAt) {
    let at = 0
    for (let j = i - 1; j >= 0; j--) {
      const anchor = next.findIndex(m => m.ts === prior[j].ts)
      if (anchor >= 0) { at = anchor + 1; break }
    }
    next.splice(at, 0, prior[i])
  }
  const rows = capRows(state, next)
  if (rows.length !== prior.length || rows.some((n, i) => n !== prior[i])) state.items = rows
  pruneAckStamps(state)
}

/** The same bound for keyed-arrival stamps: one per held item at most. */
const pruneKeyedStamps = (state: NotificationsState) => {
  const stamps = state.keyedAtByTs
  if (!stamps) return
  const live = new Set(state.items.map(n => n.ts))
  for (const ts of Object.keys(stamps)) {
    if (!live.has(ts)) delete stamps[ts]
  }
}

const nextMembershipSeq = (state: NotificationsState): number => {
  state.membershipSeq = (state.membershipSeq ?? 0) + 1
  return state.membershipSeq
}

const markWithdrawn = (state: NotificationsState, ts: string, seq: number) => {
  const withdrawn = (state.withdrawnAtByTs ??= {})
  withdrawn[ts] = seq
  const entries = Object.entries(withdrawn)
  if (entries.length > NOTIFICATIONS_RING_CAP) {
    entries.sort((a, b) => a[1] - b[1])
    for (const [old] of entries.slice(0, entries.length - NOTIFICATIONS_RING_CAP)) delete withdrawn[old]
  }
}

/** A fetch response's membership with the changes this view saw after the
 *  request began laid over it: rows replaced, dismissed or deleted since are
 *  dropped, and keyed notes that arrived since are kept, each replacing
 *  whatever the response holds under its key. `since` is undefined only for a response
 *  built without the stamp, which is applied as the server sent it. */
function withMembershipSince(
  state: NotificationsState,
  items: Notification[],
  since: number | undefined,
): Notification[] {
  if (since === undefined) return items
  const withdrawn = state.withdrawnAtByTs ?? {}
  const keyedAt = state.keyedAtByTs ?? {}
  let merged = items.filter(item => !((withdrawn[item.ts] ?? -1) > since))
  for (const local of state.items) {
    if (!((keyedAt[local.ts] ?? -1) > since) || merged.some(item => item.ts === local.ts)) continue
    merged = merged.filter(item => !(item.key === local.key && item.source === local.source))
    merged.push(local)
  }
  return merged
}

/**
 * Boot-time notifications dedupe (#765). App's mount effect and the
 * WebSocket's FIRST-connect handler used to each dispatch `fetchNotifications`
 * -- two identical round-trips on every boot. The first-connect copy is the
 * one that must stay authoritative: its HTTP snapshot is taken AFTER the
 * socket is registered, so a notification created after the snapshot is
 * guaranteed to arrive as a WS push. A mount-time snapshot has no such
 * guarantee -- a notification created between it and socket registration is
 * pushed to nobody and would be invisible until a reconnect. So the mount
 * effect no longer fetches; it arms this fallback instead, which fires only
 * when no boot fetch has happened within the window (a socket that never
 * connects, e.g. a proxy that strips Upgrade) so the inbox still populates
 * over plain HTTP. First-connect marks the flag before dispatching; the
 * fallback marks it too, so the two can never double-fire.
 */
export const BOOT_NOTIFICATIONS_FALLBACK_MS = 5000
let bootNotificationsFetched = false
// In-flight fallback fetch, held so a late first connect can SERIALIZE its own
// fetch after it. Without this, a connect landing just after the fallback
// fired could resolve its (newer) snapshot first and then have the older
// fallback response replace membership wholesale -- notifications gone until
// a reconnect. fetchNotifications.fulfilled has generation guards for clears
// and acks, not for two overlapping boot fetches.
let inflightFallbackFetch: Promise<unknown> | null = null
/**
 * Marks the boot fetch as owned by the caller (the first-connect handler).
 * Returns the in-flight fallback fetch when one already fired, so the caller
 * can chain its own fetch after it settles -- guaranteeing the newest
 * (post-registration) snapshot always lands last. Null when no fallback fired.
 */
export function markBootNotificationsFetched(): Promise<unknown> | null {
  bootNotificationsFetched = true
  const p = inflightFallbackFetch
  inflightFallbackFetch = null
  return p
}
/** Arms the no-WS fallback; returns the disarm function for effect cleanup. */
export function armBootNotificationsFallback(run: () => unknown, ms: number = BOOT_NOTIFICATIONS_FALLBACK_MS): () => void {
  const t = setTimeout(() => {
    if (bootNotificationsFetched) return
    bootNotificationsFetched = true
    // Redux thunk dispatch promises settle with the action (never reject);
    // Promise.resolve covers a non-promise return defensively.
    inflightFallbackFetch = Promise.resolve(run()).catch(() => undefined)
  }, ms)
  return () => clearTimeout(t)
}
/** Test-only: restores the pristine boot state between cases. */
export function resetBootNotificationsForTest(): void {
  bootNotificationsFetched = false
  inflightFallbackFetch = null
}
registerModuleStateReset(resetBootNotificationsForTest)

/** `keepHeld`: a row this view holds that the response does not list stays,
 *  such as a local approval row, which the server never stores, or a note that
 *  arrived while the request was out. A held keyed note whose replacement the
 *  response lists still goes. */
export const fetchNotifications = createAsyncThunk(
  'notifications/fetch',
  async (arg: { keepHeld?: boolean } | undefined, { getState }) => {
    // Captured BEFORE the request so a clear landing mid-flight changes the
    // generation and marks this payload stale. ackSeq is captured for the
    // same reason at item granularity: an ack landing mid-flight outranks
    // this payload's copy of that item.
    const notif = (getState() as { notifications: NotificationsState }).notifications
    const seq = notif.clearSeq
    const ackSeq = notif.ackSeq ?? 0
    const membershipSeq = notif.membershipSeq ?? 0
    const d = await api.notifications()
    return { items: (d.notifications || []) as Notification[], seq, ackSeq, membershipSeq, keepHeld: arg?.keepHeld }
  },
)

export const clearNotifications = createAsyncThunk(
  'notifications/clear',
  async (_arg: void, { getState }) => {
    // Captured BEFORE the request: if the generation has moved by the time
    // this resolves, the `notifications_clear` frame for this very clear
    // already emptied the list and the reducer must not empty it again.
    const seq = (getState() as { notifications: NotificationsState }).notifications.clearSeq
    await api.clearNotifications()
    return { seq }
  },
)

export const deleteNotification = createAsyncThunk(
  'notifications/delete',
  async (ts: string) => { await api.deleteNotification(ts); return ts },
)

// One rule governs every write to an item's ack flag, whatever produced it:
// a response may only apply to an item whose local ack stamp has not advanced
// since that request began. The fetch merge below is one instance (its snapshot
// is the whole-state `ackSeq`); these confirmations are the other (their
// snapshot is the item's own stamp, read after the optimistic `pending` wrote
// it). Without the rule a confirmation is stale evidence: tab A's slow ack can
// land after tab B's unack has already arrived by WS, and re-asserting read
// would contradict the backend the confirmation supposedly proves.
const ackStampOf = (state: NotificationsState, ts: string): number | undefined =>
  (state.ackSeqByTs ?? {})[ts]

const stampUnchangedSince = (
  state: NotificationsState,
  ts: string,
  since: number | undefined,
): boolean =>
  // `undefined` since means the item carried no stamp when the request began —
  // it was absent then, so this response says nothing about the row now present.
  since !== undefined && ackStampOf(state, ts) === since

export const ackNotification = createAsyncThunk<
  { ts: string; stamp: number | undefined },
  string,
  { rejectValue: { ts: string; stamp: number | undefined } }
>(
  'notifications/ack',
  async (ts: string, { getState, rejectWithValue }) => {
    // Read AFTER `pending` has stamped: this is our own optimistic stamp, so a
    // later value means something newer than this request moved the flag.
    const stamp = ackStampOf((getState() as { notifications: NotificationsState }).notifications, ts)
    try {
      await api.ackNotification(ts)
    } catch {
      // The rejection carries the same stamp the fulfilment would, so the
      // rollback below can be held to the same one-rule-per-write check.
      return rejectWithValue({ ts, stamp })
    }
    return { ts, stamp }
  },
)

export const unackNotification = createAsyncThunk<
  { ts: string; stamp: number | undefined },
  string,
  { rejectValue: { ts: string; stamp: number | undefined } }
>(
  'notifications/unack',
  async (ts: string, { getState, rejectWithValue }) => {
    const stamp = ackStampOf((getState() as { notifications: NotificationsState }).notifications, ts)
    try {
      await api.unackNotification(ts)
    } catch {
      return rejectWithValue({ ts, stamp })
    }
    return { ts, stamp }
  },
)

export const ackAllNotifications = createAsyncThunk<
  { stamps: Record<string, number | undefined> },
  void,
  { rejectValue: { stamps: Record<string, number | undefined> } }
>(
  'notifications/ackAll',
  async (_arg: void, { getState, rejectWithValue }) => {
    // Per-item snapshot, so one row moved by another tab does not veto the rest
    // and a notification that ARRIVES during the request is never marked read
    // (it carries no entry here, so the rule refuses it).
    const notif = (getState() as { notifications: NotificationsState }).notifications
    const stamps: Record<string, number | undefined> = {}
    for (const n of notif.items) stamps[n.ts] = ackStampOf(notif, n.ts)
    try {
      await api.ackAllNotifications()
    } catch {
      return rejectWithValue({ stamps })
    }
    return { stamps }
  },
)

const notificationsSlice = createSlice({
  name: 'notifications',
  initialState,
  reducers: {
    addNotification(state, action: PayloadAction<Notification>) {
      const note = action.payload
      // Read the rows as plain objects, not through the draft: touching each
      // row through the draft makes a proxy per row on every pass, which made a
      // burst that fills the ring cost the cap squared in proxies.
      const prior = (isDraft(state.items) ? original(state.items) : undefined) ?? state.items
      if (!prior.some(n => n.ts === note.ts)) {
        let rows = prior
        // The bell holds one note per (source, key), as the backend does: a
        // keyed note replaces the one this view already shows for that key.
        if (note.key) {
          const seq = nextMembershipSeq(state)
          for (const n of prior) {
            if (n.key === note.key && n.source === note.source) markWithdrawn(state, n.ts, seq)
          }
          rows = prior.filter(n => !(n.key === note.key && n.source === note.source))
          ;(state.keyedAtByTs ??= {})[note.ts] = seq
        }
        state.items = capRows(state, [...rows, note])
        pruneAckStamps(state)
        pruneKeyedStamps(state)
      }
    },
    ackNotificationByTs(state, action: PayloadAction<string>) {
      if (action.payload === '*') {
        // A wildcard broadcast names no item: it says "what the server acked is
        // read", not "this row is read". Deliberately does NOT stamp, and the
        // asymmetry with the named branch below is the point — a notification
        // that arrived while the ack-all was being applied server-side is not
        // covered by it, so stamping here would mint authority for a flag the
        // backend never set and pin it against the fetch that would correct it.
        // Local ack-all keeps its protection through the per-item snapshots on
        // its own pending/fulfilled, which exclude exactly those late arrivals.
        for (const n of state.items) n.acked = true
        // Every row an ack-all in flight flipped was listed before it was sent,
        // so the server now holds it read even if that request's response is
        // lost: nothing is left for its rollback to put back.
        state.ackAllFlipped = {}
      } else {
        const n = state.items.find(i => i.ts === action.payload)
        if (n) {
          n.acked = true
          markAck(state, n.ts)
        }
      }
    },
    /** The owner's answer on a note was stored (the `notification_feedback`
     *  frame, or this view's own answer): the row shows it pressed, and a fetch
     *  that began before it keeps it. Stamped even when the row already shows
     *  it, for the reason `markAck` gives. An unknown ts or a value that is not
     *  an answer changes nothing. */
    setNotificationFeedback(state, action: PayloadAction<{ ts: unknown; feedback: unknown }>) {
      const { ts, feedback } = action.payload
      if (typeof ts !== 'string' || !isNoteAnswer(feedback)) return
      const n = state.items.find(i => i.ts === ts)
      if (!n) return
      if (n.feedback !== feedback) n.feedback = feedback
      state.ackSeq = (state.ackSeq ?? 0) + 1
      ;(state.feedbackSeqByTs ??= {})[ts] = state.ackSeq
    },
    unackNotificationByTs(state, action: PayloadAction<string>) {
      // A settled approval row is read in this tab and asks for nothing, so an
      // unread broadcast from another view leaves it read; the fetch merge
      // keeps that local state as well.
      if (rowPhase(state, action.payload).phase !== 'live') return
      const n = state.items.find(i => i.ts === action.payload)
      if (n) {
        n.acked = false
        markAck(state, n.ts)
      }
    },
    /** A chat-card decision landed: its feed row goes with it. The row is the
     *  tab's own copy of the approval (the server keeps no approval note), so
     *  nothing is sent. */
    removeNotificationByTs(state, action: PayloadAction<string>) {
      removeRow(state, action.payload)
    },
    /** A frame ended this approval row's request: it was resolved, replaced
     *  under the same id, or decided on another surface. An idle row leaves.
     *  A row whose decision is still in flight is only marked, so the
     *  response can still land on it (`approvalDecisionSettled`). */
    endApprovalRow(state, action: PayloadAction<string>) {
      const decision = state.approvalDecisions?.[action.payload]
      if (decision) decision.ended = true
      else removeRow(state, action.payload)
    },
    /** This tab's user closed the approval row. An idle row leaves. A row whose
     *  decision is still in flight is only marked dismissed: its request may
     *  still be pending, so the response decides (`approvalDecisionSettled`). */
    dismissApprovalRow(state, action: PayloadAction<string>) {
      const decision = state.approvalDecisions?.[action.payload]
      if (decision) decision.dismissed = true
      else removeRow(state, action.payload)
    },
    approvalDecisionBegan(state, action: PayloadAction<string>) {
      const ts = action.payload
      if (!state.items.some(n => n.ts === ts)) return
      const map = (state.approvalDecisions ??= {})
      const d = map[ts]
      if (d) d.inFlight += 1
      else map[ts] = { inFlight: 1, ended: false }
    },
    /** One press's response settled. `refused` retires the row (the error is
     *  rendered on it), `dismiss_failed` keeps a decided stored note with its
     *  controls withdrawn, `failed` (retryable) leaves the row as it was.
     *  When the last press settles on a row a frame ended meanwhile, a
     *  `failed` press retires the row with its `reason`, as a refusal does,
     *  because that failure is still owed to the user. Otherwise the row
     *  leaves unless a refusal or a failed DELETE claimed it.
     *  A landed decision whose row was removed needs no settle: removal
     *  prunes the entry. */
    approvalDecisionSettled(state, action: PayloadAction<{ ts: string; outcome: 'refused' | 'failed' | 'dismiss_failed'; reason?: string }>) {
      const { ts, outcome } = action.payload
      const map = state.approvalDecisions ?? {}
      const d = map[ts]
      // The record settles with the last press in flight, so a frame that
      // lands between two responses still finds the row deciding.
      if (d && --d.inFlight <= 0) delete map[ts]
      const row = state.items.find(n => n.ts === ts)
      if (!row) return
      if (outcome === 'refused') {
        ;(state.retiredApprovals ??= {})[ts] = true
        row.acked = true
        markAck(state, ts)
      } else if (outcome === 'dismiss_failed') {
        // The decision landed; only the clean-up failed. The row is settled
        // like a retired one, so it leaves the unread count (a local ack).
        ;(state.dismissFailed ??= {})[ts] = 'decided'
        row.acked = true
        markAck(state, ts)
      } else if (d?.ended && !Object.hasOwn(map, ts) && rowPhase(state, ts).phase === 'live') {
        ;(state.retiredApprovals ??= {})[ts] = { failed: action.payload.reason ?? '' }
        row.acked = true
        markAck(state, ts)
      }
      const claimed = rowPhase(state, ts).phase !== 'live'
      if (d?.ended && !Object.hasOwn(map, ts) && !claimed) removeRow(state, ts)
      // Closed or cleared by this tab's user, and no frame ended the request:
      // a retryable failure leaves it pending, so the row goes, as asked.
      else if (d?.dismissed && !Object.hasOwn(map, ts) && !claimed) removeRow(state, ts)
    },
    /** WS `notification_dismiss`: the publisher withdrew the note, so every view
     *  drops it, and a fetch already in flight must not bring it back. */
    dismissNotificationByTs(state, action: PayloadAction<string>) {
      markWithdrawn(state, action.payload, nextMembershipSeq(state))
      removeRow(state, action.payload)
      pruneKeyedStamps(state)
    },
    /** WS `notifications_clear` sync: another view cleared the inbox, so this
     *  view drops its copy too (the bell badge derives from `items`).
     *  Idempotent — clearing an already-empty list is a no-op. */
    clearAllNotifications(state) {
      state.clearSeq += 1
      replaceRows(state, [], { endDeciding: true })
      state.keyedAtByTs = {}
    },
  },
  extraReducers: (builder) => {
    builder
      .addCase(fetchNotifications.fulfilled, (state, action) => {
        // Also when stale: the clear that made it stale emptied the server's list too.
        state.loaded = true
        // Stale response: a clear landed while this fetch was in flight, so
        // its payload predates the clear. Applying it would restore the rows
        // and the badge with them.
        if (action.payload.seq !== state.clearSeq) return
        // Merge rather than replace. The payload is the server's view as of
        // request start, so an ack stamped after that snapshot is NEWER than
        // the payload's copy of that item and must survive — otherwise an item
        // the user already acked reappears as unread, and two overlapping
        // fetches resolving out of order make it flip back and forth.
        // Membership, ordering, and every other field come from the server,
        // except for the membership changes this view saw after the request
        // began (`withMembershipSince`): a keyed replacement, a dismissal or a
        // delete the response predates.
        const requestAckSeq = action.payload.ackSeq ?? 0
        const stamps = state.ackSeqByTs ?? {}
        const answered = state.feedbackSeqByTs ?? {}
        const prev = original(state.items) ?? []
        const prevByTs = new Map<string, Notification>()
        for (const n of prev) if (!prevByTs.has(n.ts)) prevByTs.set(n.ts, n)
        const membership = withMembershipSince(state, action.payload.items, action.payload.membershipSeq)
        replaceRows(state, membership.map(item => {
          const stamped = stamps[item.ts]
          const local = prevByTs.get(item.ts)
          // A settled approval row (retired, or decided with a failed DELETE)
          // was marked read in this tab only (`approvalDecisionSettled`); the
          // server still holds it unread, so its copy must not relight the badge.
          const keepLocalAck = !!local
            && (rowPhase(state, item.ts).phase !== 'live' || (stamped !== undefined && stamped > requestAckSeq))
          let merged = keepLocalAck ? { ...item, acked: local.acked } : item
          const answeredAt = answered[item.ts]
          if (local && answeredAt !== undefined && answeredAt > requestAckSeq && local.feedback !== merged.feedback) {
            merged = { ...merged, feedback: local.feedback }
          }
          // A reconnect refetch mostly repeats what the socket already
          // delivered. Keeping the held object for an equal item keeps every
          // row keyed on it, and every memo over the list, from re-rendering.
          return local && jsonEqual(local, merged) ? local : merged
        }), { endDeciding: false, keepHeld: action.payload.keepHeld })
        pruneKeyedStamps(state)
      })
      .addCase(clearNotifications.fulfilled, (state, action) => {
        // The generation moved while the request was in flight, so the
        // `notifications_clear` frame for this clear already emptied the list.
        // Anything present now was delivered AFTER the clear and is still held
        // by the backend — emptying again would delete a live notification.
        // This reducer remains the fallback for a view whose socket is down;
        // such a view converges here, and on reconnect via the refetch.
        if (action.payload.seq !== state.clearSeq) return
        state.clearSeq += 1
        replaceRows(state, [], { endDeciding: true })
        state.keyedAtByTs = {}
      })
      .addCase(deleteNotification.fulfilled, (state, action) => {
        // The server removed it, so a fetch already in flight must not bring it back.
        markWithdrawn(state, action.payload, nextMembershipSeq(state))
        removeRow(state, action.payload)
      })
      // Optimistic: update Redux immediately. The confirmation then re-asserts
      // the value — which matters because a stale fetch can install the
      // server's pre-write value in between, and a stamp alone would mark that
      // wrong value fresh — but ONLY under the rule above, so a confirmation
      // never overwrites a change newer than its own request.
      .addCase(ackNotification.pending, (state, action) => {
        const n = state.items.find(i => i.ts === action.meta.arg)
        if (n) {
          n.acked = true
          markAck(state, n.ts)
        }
      })
      .addCase(ackNotification.fulfilled, (state, action) => {
        const { ts, stamp } = action.payload
        if (!stampUnchangedSince(state, ts, stamp)) return
        const n = state.items.find(i => i.ts === ts)
        if (n) {
          n.acked = true
          markAck(state, ts)
        }
      })
      // The server refused or never heard the ack, so it still holds the note
      // unread: undo the optimistic flip rather than leave a read row the next
      // fetch (or another tab) will flip back -- but ONLY under the same rule
      // as the confirmation: a rollback is evidence about the request it
      // belongs to, and a newer ack that already moved the stamp (a second
      // press that succeeded while the first was still in flight) outranks it.
      // Stamped like every other local ack change so an in-flight fetch cannot
      // resurrect the optimistic value.
      .addCase(ackNotification.rejected, (state, action) => {
        const ts = action.meta.arg
        // A throw before the stamp was read (no payload) carries no evidence
        // about the flag, so it rolls nothing back.
        if (!action.payload) return
        if (!stampUnchangedSince(state, ts, action.payload.stamp)) return
        const n = state.items.find(i => i.ts === ts)
        if (n) {
          n.acked = false
          markAck(state, ts)
        }
      })
      .addCase(unackNotification.pending, (state, action) => {
        const n = state.items.find(i => i.ts === action.meta.arg)
        if (n) {
          n.acked = false
          markAck(state, n.ts)
        }
      })
      .addCase(unackNotification.fulfilled, (state, action) => {
        const { ts, stamp } = action.payload
        if (!stampUnchangedSince(state, ts, stamp)) return
        const n = state.items.find(i => i.ts === ts)
        if (n) {
          n.acked = false
          markAck(state, ts)
        }
      })
      // The same rollback as `ackNotification.rejected`, mirrored.
      .addCase(unackNotification.rejected, (state, action) => {
        const ts = action.meta.arg
        if (!action.payload) return
        if (!stampUnchangedSince(state, ts, action.payload.stamp)) return
        const n = state.items.find(i => i.ts === ts)
        if (n) {
          n.acked = true
          markAck(state, ts)
        }
      })
      .addCase(ackAllNotifications.pending, (state, action) => {
        ;(state.ackAllFlipped ??= {})[action.meta.requestId] = state.items.filter(n => !n.acked).map(n => n.ts)
        for (const n of state.items) {
          n.acked = true
          markAck(state, n.ts)
        }
      })
      // The same rollback as `ackNotification.rejected`, for each row this
      // press flipped and nothing has moved since.
      .addCase(ackAllNotifications.rejected, (state, action) => {
        const flipped = state.ackAllFlipped?.[action.meta.requestId] ?? []
        delete state.ackAllFlipped?.[action.meta.requestId]
        if (!action.payload) return
        const stamps = action.payload.stamps
        for (const ts of flipped) {
          if (!stampUnchangedSince(state, ts, stamps[ts])) continue
          const n = state.items.find(i => i.ts === ts)
          if (n) {
            n.acked = false
            markAck(state, ts)
          }
        }
      })
      .addCase(ackAllNotifications.fulfilled, (state, action) => {
        delete state.ackAllFlipped?.[action.meta.requestId]
        const stamps = action.payload?.stamps ?? {}
        for (const n of state.items) {
          if (!stampUnchangedSince(state, n.ts, stamps[n.ts])) continue
          n.acked = true
          markAck(state, n.ts)
        }
      })
  },
})

export const { addNotification, ackNotificationByTs, setNotificationFeedback, unackNotificationByTs, removeNotificationByTs, dismissNotificationByTs, endApprovalRow, dismissApprovalRow, clearAllNotifications, approvalDecisionBegan, approvalDecisionSettled } = notificationsSlice.actions
export default notificationsSlice.reducer

/** True for an approval row this tab raised itself, from an `approval` frame
 *  or the reconnect reconcile: those carry `_local`, and the notification
 *  store holds no copy of them. A stored note can carry `kind: "approval"`
 *  (an app channel named `approval`) and even an `approval_id` from its meta,
 *  but never `_local` (the bus drops underscore-prefixed meta keys), so it is
 *  deleted on the server like any other note. */
export const isLocalApprovalRow = (n: Pick<Notification, 'kind' | '_local'>): boolean =>
  n.kind === 'approval' && n._local === true

/** The action that takes a row out of the feed: a local approval row leaves
 *  this tab only, and every other row is deleted on the server. */
const dropNotificationRow = (n: Pick<Notification, 'kind' | '_local' | 'ts'>) =>
  isLocalApprovalRow(n) ? removeNotificationByTs(n.ts) : deleteNotification(n.ts)

/** Takes an approval row this tab raised (`_local`) out of the feed through
 *  its close X (`dismissApprovalRow`). While its decision is in flight it
 *  stays until the response settles, so a refusal still shows on it. Resolves true when the row left. A stored
 *  note's close X is a one-note clear through the feed's `clearNotes`. */
export const dismissLocalApprovalRow = createAsyncThunk(
  'notifications/dismissLocalApprovalRow',
  (ts: string, { dispatch, getState }) => {
    dispatch(dismissApprovalRow(ts))
    const { items } = (getState() as { notifications: NotificationsState }).notifications
    return !items.some(i => i.ts === ts)
  },
)

/** WS `notification_dismiss`. While the server writes a dismissal it holds an
 *  unkeyed arrival untrimmed and keeps its oldest note, which a view at the ring
 *  cap evicted for that arrival, so such a view refetches the list, keeping the
 *  rows it holds.
 *  A keyed replacement needs no refetch: the server's commit and the view's cap
 *  leave both with the same notes. */
export const applyNotificationDismiss = createAsyncThunk(
  'notifications/applyDismiss',
  (ts: string, { dispatch, getState }) => {
    const { items } = (getState() as { notifications: NotificationsState }).notifications
    const atCap = items.length >= NOTIFICATIONS_RING_CAP
    dispatch(dismissNotificationByTs(ts))
    if (atCap) void dispatch(fetchNotifications({ keepHeld: true }))
  },
)

/** The request an approval row was raised for, or null when the row cannot
 *  name one. Feed rows are only ever raised by the coordinator, so the target
 *  is the row's id, its owning slot ('' for a slotless approval, such as a cron
 *  job's) and the server-issued instance. A row with no instance (written by an
 *  older build) names no request, and nothing decides it. */
export const approvalDecideTarget = (
  n: Pick<Notification, 'approval_id' | 'approval_instance' | 'slot'>,
): CoordinatorApprovalTarget | null => coordinatorTarget(n.approval_id, n.slot || '', n.approval_instance)

/** The key a decide is claimed under: the request the row names, so a claim
 *  for one request under a recurring id never holds back another's (the row's
 *  ts when it names none). */
export const approvalDecisionKey = (n: Pick<Notification, 'approval_id' | 'approval_instance' | 'slot' | 'ts'>): string => {
  const target = approvalDecideTarget(n)
  return target ? approvalTargetKey(target) : n.ts
}

/** Every listed row raised for *target*, retired or not. */
export const approvalRowsFor = (notifications: NotificationsState, target: CoordinatorApprovalTarget): Notification[] =>
  notifications.items.filter(n => sameApprovalTarget(approvalDecideTarget(n), target))

/** The listed rows raised for *target* that can still be decided. */
export const liveApprovalRows = (notifications: NotificationsState, target: CoordinatorApprovalTarget): Notification[] =>
  notifications.items.filter(n => rowPhase(notifications, n.ts).phase === 'live' && sameApprovalTarget(approvalDecideTarget(n), target))

/** What one Approve/Reject press on a feed row or the detail panel came to. */
export type ApprovalDecisionOutcome =
  | { kind: 'landed' }
  | { kind: 'refused' }
  | { kind: 'failed'; reason: string }
  /** A retryable failure on a request a frame ended meanwhile: the slice
   *  retired the row with the failure, so its controls are gone. Returned
   *  instead of `failed` so callers do not record a retryable failure for a
   *  row that has none left. */
  | { kind: 'ended_failed' }
  | { kind: 'dismiss_failed' }

/** The reason a failed decide quotes on the row. The decide route's own
 *  refusals (4xx) carry a sentence written for the user, so it is quoted. A
 *  5xx comes from whatever sits between the tab and the route, in that
 *  layer's words, so it gets `''` and the row says it in plain words. */
const plainDecisionReason = (e: unknown): string =>
  e instanceof ApiError && e.status < 500 && e.message ? e.message : ''

/** Sends a decision for an approval row and settles that row's decision
 *  lifecycle (`approvalDecisions`) on the response, so a frame that ends the
 *  request meanwhile cannot remove the row the refusal belongs to. A decision
 *  that lands removes the row, awaiting the server DELETE for a stored note;
 *  a DELETE that fails settles as `dismiss_failed`, and a retryable failure
 *  on a request a frame ended meanwhile as `ended_failed`. The one decide path for
 *  the feed and the detail panel. */
export const decideApprovalRow = createAsyncThunk<
  ApprovalDecisionOutcome,
  { n: Notification; action: 'approve' | 'reject' }
>(
  'notifications/decideApprovalRow',
  async ({ n, action }, { dispatch, getState }) => {
    // Bound to the request this row showed: the id recurs, so only the row's
    // own target may be decided. A row that names none has nothing to decide,
    // and settles as refused with nothing sent.
    const target = approvalDecideTarget(n)
    dispatch(approvalDecisionBegan(n.ts))
    if (!target) {
      dispatch(approvalDecisionSettled({ ts: n.ts, outcome: 'refused' }))
      return { kind: 'refused' }
    }
    try {
      await api.decideApproval(target, action)
    } catch (e) {
      if (isTerminalApprovalRefusal(e)) {
        dispatch(approvalDecisionSettled({ ts: n.ts, outcome: 'refused' }))
        return { kind: 'refused' }
      }
      // eslint-disable-next-line no-console -- keep the raw failure for diagnosis
      console.error(`Approval ${action} failed`, e)
      const reason = plainDecisionReason(e)
      dispatch(approvalDecisionSettled({ ts: n.ts, outcome: 'failed', reason }))
      const { notifications } = getState() as { notifications: NotificationsState }
      // Callers must not record a retryable failure for a row that has none
      // left. Focus is not this value's job: the feed's rescue effect already
      // ran on the render that retired the row.
      if (rowPhase(notifications, n.ts).endedFailure !== null) return { kind: 'ended_failed' }
      return { kind: 'failed', reason }
    }
    const result = await dispatch(dropNotificationRow(n))
    if (deleteNotification.rejected.match(result)) {
      dispatch(approvalDecisionSettled({ ts: n.ts, outcome: 'dismiss_failed' }))
      return { kind: 'dismiss_failed' }
    }
    return { kind: 'landed' }
  },
)
