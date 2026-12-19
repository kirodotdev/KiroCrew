/** Side Chat state per parent slot (`slotSide`, `slotSideClosed`): the
 *  `chat.side_result` and `chat.side_queue` reducers, the optimistic bubble and
 *  its rollback, released-text hand-off to the composer, and the client-local
 *  record of queue-edit broadcasts. Isolated from the main transcript by
 *  event type and state key; see side.md. */
import type { PayloadAction } from '@reduxjs/toolkit'
import { current, isDraft } from '@reduxjs/toolkit'
import type { SideSnapshot } from '../../types'
import { mergeIntoDraft } from '../../utils/chatDrafts'
import { isToolCallRow, isToolRefusedRow } from '../../lib/toolRowContract'
import type { ChatState, SideMessage, SideQueueEntry, SideSendStatus, SideStandingNotice, SideState } from './state'
import { isUnsafeKey, safeKey } from './wire'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

const MAX_RETIRED_QUEUE_IDS = 50
const MAX_SUBMITTED_STEER_TEXT = 50

const sideSteerSubmittedText = new Map<string, Map<string, string>>()

/** Keep this tab's submitted steer text outside the panel that sent it. */
export function recordSideSteerSubmittedText(slot: string, steerId: string, content: string): void {
  let perSlot = sideSteerSubmittedText.get(slot)
  if (!perSlot) {
    perSlot = new Map<string, string>()
    sideSteerSubmittedText.set(slot, perSlot)
  }
  perSlot.delete(steerId)
  perSlot.set(steerId, content)
  while (perSlot.size > MAX_SUBMITTED_STEER_TEXT) {
    const oldest = perSlot.keys().next().value
    if (oldest === undefined) break
    perSlot.delete(oldest)
  }
}

/** Read this tab's submitted text without consuming its ownership record. */
export function readSideSteerSubmittedText(slot: string, steerId: string): string | undefined {
  return sideSteerSubmittedText.get(slot)?.get(steerId)
}

/** Forget submitted text once the steer's queue card has been handled. */
export function forgetSideSteerSubmittedText(slot: string, steerId: string): void {
  const perSlot = sideSteerSubmittedText.get(slot)
  if (!perSlot) return
  perSlot.delete(steerId)
  if (perSlot.size === 0) sideSteerSubmittedText.delete(slot)
}

/** Non-raw queue entries a close dropped, retained independently of the slot
 *  state so a delayed receipt can identify its conversation after a reopen.
 *  A requeued steer's demoted receipt carries only its steer id, while an
 *  ordinary queued receipt carries its queue id, so each card keeps both. */
type SideQueueCardDroppedByClose = { queueId: string; steerId?: string }
const sideQueueCardsDroppedByClose = new Map<string, SideQueueCardDroppedByClose[]>()

/** Record queue entries named by a close frame for delayed receipt handling. */
export function noteSideQueueDroppedByClose(
  slot: string,
  entries: readonly { queueId: string; steerId?: string }[],
): void {
  if (entries.length === 0) return
  const dropped = sideQueueCardsDroppedByClose.get(slot) ?? []
  for (const entry of entries) {
    const existing = dropped.findIndex(card =>
      card.queueId === entry.queueId || (!!entry.steerId && card.steerId === entry.steerId)
    )
    if (existing >= 0) dropped.splice(existing, 1)
    dropped.push({ queueId: entry.queueId, ...(entry.steerId ? { steerId: entry.steerId } : {}) })
  }
  sideQueueCardsDroppedByClose.set(slot, dropped.slice(-MAX_RETIRED_QUEUE_IDS))
}

function noteSideQueueCardsDroppedByClose(slot: string, entries: readonly SideQueueEntry[]): void {
  noteSideQueueDroppedByClose(slot, entries.map(entry => ({
    queueId: entry.id,
    ...(entry.steerId ? { steerId: entry.steerId } : {}),
  })))
}

/** A new side conversation begins in the slot, so neither the closed sentinel nor
 *  the mark that another tab closed the last one applies any more. */
function reopenClosedSide(state: ChatState, slot: string): void {
  if (state.slotSideClosed) delete state.slotSideClosed[slot]
  if (state.slotSideClosedElsewhere) delete state.slotSideClosedElsewhere[slot]
}

function takeSideQueueCardDroppedByClose(
  slot: string,
  matches: (card: SideQueueCardDroppedByClose) => boolean,
): boolean {
  const dropped = sideQueueCardsDroppedByClose.get(slot)
  const at = dropped?.findIndex(matches) ?? -1
  if (!dropped || at < 0) return false
  dropped.splice(at, 1)
  if (dropped.length === 0) sideQueueCardsDroppedByClose.delete(slot)
  return true
}

/** Consume the record that a close dropped this queue entry. */
export function takeSideQueueDroppedByClose(slot: string, queueId: string): boolean {
  return takeSideQueueCardDroppedByClose(slot, card => card.queueId === queueId)
}

/** Consume the record that a close dropped this requeued steer. */
export function takeSideSteerDroppedByClose(slot: string, steerId: string): boolean {
  return takeSideQueueCardDroppedByClose(slot, card => card.steerId === steerId)
}

/** Queue cards a socket-open re-read dropped because the gateway did not hold
 *  them. The read cannot say whether a card ran or was cancelled, so its text is
 *  kept here until a cancel for it arrives: this tab's own cancel can be answered
 *  after the read landed, and its text must still reach the composer once. */
type SideQueueCardDroppedByResync = { content: string; raw: boolean }
const sideQueueCardsDroppedByResync = new Map<string, Map<string, SideQueueCardDroppedByResync>>()

/** How many cancels this tab sent for each queue id and has not heard back on. That
 *  answer is the only thing left to hand a dropped card's text back, so until it
 *  lands the card's record is neither evicted nor dropped by a later close. A count,
 *  because a remounted panel can send a second cancel while the first still waits. */
const sideQueueCancelsWaiting = new Map<string, Map<string, number>>()

/** Mark this tab's cancel of a queue card as waiting for its answer, or settled. */
export function noteSideQueueCancelWaiting(slot: string, queueId: string, waiting: boolean): void {
  const perSlot = sideQueueCancelsWaiting.get(slot) ?? new Map<string, number>()
  const count = (perSlot.get(queueId) ?? 0) + (waiting ? 1 : -1)
  if (count > 0) perSlot.set(queueId, count)
  else perSlot.delete(queueId)
  if (perSlot.size) sideQueueCancelsWaiting.set(slot, perSlot)
  else sideQueueCancelsWaiting.delete(slot)
}

function cancelWaits(slot: string, queueId: string): boolean {
  return !!sideQueueCancelsWaiting.get(slot)?.has(queueId)
}

function noteSideQueueDroppedByResync(slot: string, entries: readonly SideQueueEntry[]): void {
  if (entries.length === 0) return
  const dropped = sideQueueCardsDroppedByResync.get(slot) ?? new Map<string, SideQueueCardDroppedByResync>()
  for (const entry of entries) {
    dropped.delete(entry.id)
    dropped.set(entry.id, { content: entry.content, raw: entry.raw === true })
  }
  for (const id of dropped.keys()) {
    if (dropped.size <= MAX_RETIRED_QUEUE_IDS) break
    if (!cancelWaits(slot, id)) dropped.delete(id)
  }
  sideQueueCardsDroppedByResync.set(slot, dropped)
}

function takeSideQueueDroppedByResync(slot: string, queueId: string): SideQueueCardDroppedByResync | undefined {
  const dropped = sideQueueCardsDroppedByResync.get(slot)
  const card = dropped?.get(queueId)
  if (!dropped || !card) return undefined
  dropped.delete(queueId)
  if (dropped.size === 0) sideQueueCardsDroppedByResync.delete(slot)
  return card
}

/** Cards a re-read dropped from a conversation that was then closed. A close
 *  ends the reducer's handling of the slot, so this tab's own cancel answered
 *  after the close reads the text from here instead, once. Kept apart from the
 *  live record so a later conversation's frames never consult it. */
const sideQueueCardsDroppedByResyncThenClosed = new Map<string, Map<string, SideQueueCardDroppedByResync>>()

/** Each close keeps only the cards whose cancel from this tab still waits for its
 *  answer, the one reader of this record. The gateway mints queue ids at random, so
 *  a card kept from an earlier conversation cannot match one of a later one. */
function keepSideQueueDroppedByResyncAcrossClose(slot: string): void {
  const kept = new Map<string, SideQueueCardDroppedByResync>()
  for (const record of [sideQueueCardsDroppedByResyncThenClosed.get(slot), sideQueueCardsDroppedByResync.get(slot)]) {
    for (const [id, card] of record ?? []) {
      if (cancelWaits(slot, id)) kept.set(id, card)
    }
  }
  sideQueueCardsDroppedByResync.delete(slot)
  if (kept.size) sideQueueCardsDroppedByResyncThenClosed.set(slot, kept)
  else sideQueueCardsDroppedByResyncThenClosed.delete(slot)
}

/** Consume the text of a card a re-read dropped before its conversation closed. */
export function takeSideQueueDroppedByResyncThenClose(slot: string, queueId: string): SideQueueCardDroppedByResync | undefined {
  const kept = sideQueueCardsDroppedByResyncThenClosed.get(slot)
  const card = kept?.get(queueId)
  if (!kept || !card) return undefined
  kept.delete(queueId)
  if (kept.size === 0) sideQueueCardsDroppedByResyncThenClosed.delete(slot)
  return card
}

/** Monotonic tick, so an observation can be ordered against a request already in flight.
 *  A bare boolean cannot: it could have been set by an earlier, unrelated edit. */
let queueEditBroadcastSeq = 0
/** Nested per slot rather than keyed on a joined string: queue ids are unique only within
 *  their own sidecar, and a joined key would need a separator literal. */
const queueEditBroadcasts = new Map<string, Map<string, number>>()

type PendingQueueEdit = { content: string; handedBack: boolean }
const pendingQueueEdits = new Map<string, Map<string, PendingQueueEdit>>()
const liveQueueEditDrafts = new Map<string, Map<string, string>>()
/** Test seam: no steer, queue card, cancel or queue edit recorded, as at load. */
function __resetSideRecordsForTests(): void {
  sideSteerSubmittedText.clear()
  sideQueueCardsDroppedByClose.clear()
  sideQueueCardsDroppedByResync.clear()
  sideQueueCancelsWaiting.clear()
  sideQueueCardsDroppedByResyncThenClosed.clear()
  queueEditBroadcasts.clear()
  pendingQueueEdits.clear()
  liveQueueEditDrafts.clear()
}
registerModuleStateReset(__resetSideRecordsForTests)

/** Keep an open side queue editor's local text available until that editor exits. */
export function setSideQueueEditDraft(slot: string, queueId: string, content: string | undefined): void {
  const perSlot = liveQueueEditDrafts.get(slot)
  if (content === undefined) {
    perSlot?.delete(queueId)
    if (perSlot?.size === 0) liveQueueEditDrafts.delete(slot)
    return
  }
  if (perSlot) perSlot.set(queueId, content)
  else liveQueueEditDrafts.set(slot, new Map([[queueId, content]]))
}

/** Record the latest text submitted for a queue card while its edit request is in flight. */
export function beginSideQueueEdit(slot: string, queueId: string, content: string): void {
  let perSlot = pendingQueueEdits.get(slot)
  if (!perSlot) {
    perSlot = new Map<string, PendingQueueEdit>()
    pendingQueueEdits.set(slot, perSlot)
  }
  perSlot.set(queueId, { content, handedBack: false })
}

/** Return the newest local edit to a closing composer and remember that hand-back. */
export function takeSideQueueEditForClose(slot: string, queueId: string): string | undefined {
  const livePerSlot = liveQueueEditDrafts.get(slot)
  const liveDraft = livePerSlot?.get(queueId)
  // QueueStack refuses a blank commit. Treat the same value as no live draft
  // here so closing the card returns its pending edit or saved wording.
  const hasLiveDraft = liveDraft !== undefined && liveDraft.trim().length > 0
  if (livePerSlot?.delete(queueId) && livePerSlot.size === 0) {
    liveQueueEditDrafts.delete(slot)
  }
  const edit = pendingQueueEdits.get(slot)?.get(queueId)
  if (edit) edit.handedBack = true
  return hasLiveDraft ? liveDraft : edit?.content
}

/** Retire a settled edit and report whether closure already returned its text. */
export function finishSideQueueEdit(slot: string, queueId: string): boolean {
  const perSlot = pendingQueueEdits.get(slot)
  const edit = perSlot?.get(queueId)
  if (!edit || !perSlot) return false
  perSlot.delete(queueId)
  if (perSlot.size === 0) pendingQueueEdits.delete(slot)
  return edit.handedBack
}

function noteQueueEditBroadcast(slot: string, queueId: string): void {
  let perSlot = queueEditBroadcasts.get(slot)
  if (!perSlot) {
    perSlot = new Map<string, number>()
    queueEditBroadcasts.set(slot, perSlot)
  }
  perSlot.set(queueId, ++queueEditBroadcastSeq)
}

/** The tick at which the server was last seen broadcasting an edit for this card, or 0.
 *  Client-local: it is evidence about a request, not state worth persisting or syncing. */
export function queueEditBroadcastAt(slot: string, queueId: string): number {
  return queueEditBroadcasts.get(slot)?.get(queueId) ?? 0
}

/** A side state that a frame, a send status or a question this tab sends makes.
 *  Its banner baseline is the main chat's turn count this tab holds now, but only
 *  when that count is the slot's: while another slot is shown, or while this slot's
 *  own switch is still loading its transcript, `state.messages` is not this slot's
 *  history, and a count taken then (0 for an uncached slot) makes the banner count
 *  every turn that loads later as newer. Such a state counts the parent turns newer
 *  than its start instead, as a restored conversation does. */
function newSideState(state: ChatState, slot: string, createdAt: string): SideState {
  const loading = state.slotSwitchRequestId != null && state.slotSwitchTarget === slot
  if (slot !== state.activeSlot || loading) {
    return { messages: [], openedAtTurnCount: 0, createdAt, countsTurnsSinceCreated: true }
  }
  const openedAtTurnCount = (state.messages ?? []).filter(m => m.role === 'user' || m.role === 'assistant').length
  return { messages: [], openedAtTurnCount, createdAt }
}

/** A side state with no rows and no queue holds no conversation yet, even when a
 *  queue frame, a send status or a read with no rows made it earlier. Its first row
 *  starts one: its age starts at that row, and the banner counts the main chat's
 *  turns newer than the row, as for a restored conversation. The turns this tab
 *  holds when the row lands cannot be the baseline, because the tab can be showing
 *  another slot or still loading this one. A state its first row makes is stamped
 *  when it is made, by `newSideState`. */
function startConversationIfEmpty(side: SideState, ts: string): void {
  if (side.messages.length || side.queue?.length) return
  side.createdAt = ts
  side.countsTurnsSinceCreated = true
}

/** Place `row` after the last row of its run, so a frame or a kept row that lands
 *  late sits with the turn it belongs to rather than under a later one. A row of a
 *  run with no rows yet goes at the end. */
function insertAfterRun(messages: SideMessage[], row: SideMessage): void {
  if (row.run_id) {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].run_id === row.run_id) {
        messages.splice(i + 1, 0, row)
        return
      }
    }
  }
  messages.push(row)
}

/** The runs a panel shows a row of, holds a question accepted into, or last saw begin. */
function runsShownIn(side: SideState): Set<string> {
  const runs = new Set(side.messages.map(row => row.run_id ?? row.acceptedRunId).filter((runId): runId is string => !!runId))
  if (side.lastRunId) runs.add(side.lastRunId)
  return runs
}

/** Whether `snapshot` holds a different side conversation from the one `readFor`
 *  shows: the gateway knows none of the runs this tab saw in it, so this one was
 *  closed while the tab could not hear it. A panel that saw no run cannot tell. */
function isAnotherConversation(readFor: SideState, snapshot: SideSnapshot): boolean {
  const runsAtRead = runsShownIn(readFor)
  if (runsAtRead.size === 0) return false

  const snapshotRuns = new Set((snapshot.messages ?? []).map(row => row.run_id).filter((runId): runId is string => !!runId))
  if (snapshot.last_run_id) snapshotRuns.add(snapshot.last_run_id)
  return [...runsAtRead].every(runId => !snapshotRuns.has(runId))
}

/** Remove optimistic questions whose accepted runs the gateway already stores,
 *  so the stored rows replace them when a socket-open resync merges the same
 *  conversation. Matching is one-to-one in row order; questions without a
 *  receipt-provided run stay optimistic even when the read holds the same text. */
function settleStoredOptimisticRows(local: SideState, snapshot: SideSnapshot): SideState {
  const localIds = new Set(local.messages.map(row => row.id).filter((id): id is string => !!id))
  const storedQuestions = (snapshot.messages ?? []).filter(
    row => row.role === 'user' && !row.steer && !localIds.has(row.id),
  )
  const settled = new Set<SideMessage>()
  for (const row of local.messages) {
    if (!row.optimistic || row.role !== 'user' || !row.acceptedRunId) continue
    const storedIndex = storedQuestions.findIndex(stored => stored.run_id === row.acceptedRunId)
    if (storedIndex < 0) continue
    storedQuestions.splice(storedIndex, 1)
    settled.add(row)
  }
  if (!settled.size) return local
  return { ...local, messages: local.messages.filter(row => !settled.has(row)) }
}

/** The text of an edit this tab kept while its read was in flight, when that edit
 *  is newer than the read's copy of the entry. The gateway bumps an entry's `rev`
 *  on every edit and sends it with both, so the read's copy wins when it already
 *  carries that edit or a later one this tab missed. Without a `rev` on either
 *  side the edit counts as newer, since the read may have been answered before it. */
function newerKeptText(edit: { content: string; rev?: number } | undefined, entry: { rev?: number }): string | undefined {
  if (!edit) return undefined
  if (edit.rev === undefined || entry.rev === undefined) return edit.content
  return edit.rev > entry.rev ? edit.content : undefined
}

/** Mark the run's tool calls over, on its terminal frame.
 *
 *  The side wire carries no tool results, and the shared pill reads a call done
 *  from its row's `meta.output` or from the panel being idle. The panel is busy
 *  again as soon as the next question is sent, so without a mark every earlier
 *  tool row went back to spinning. Each `🔧` row of the run takes the empty
 *  `output` a finished main chat call with nothing to show carries; a refused
 *  call keeps its hidden `🚫` sibling as its terminal state and takes none. */
function settleToolRows(messages: SideMessage[], runId: string): void {
  const refused = new Set<string>()
  for (const m of messages) {
    if (m.role === 'tool' && m.run_id === runId && isToolRefusedRow(m.content) && m.meta?.tool_call_id) refused.add(m.meta.tool_call_id)
  }
  for (const m of messages) {
    if (m.role !== 'tool' || m.run_id !== runId || !isToolCallRow(m.content)) continue
    const id = m.meta?.tool_call_id
    if ((id && refused.has(id)) || m.meta?.output !== undefined) continue
    m.meta = { ...(m.meta ?? {}), output: '' }
  }
}

/** The records a stored answer's bubble draws from, as the frame or read sent them. */
function answerRecords(src: { link_blocks?: unknown; redactions?: unknown }): Pick<SideMessage, 'link_blocks' | 'redactions'> {
  return {
    ...(src.link_blocks !== undefined ? { link_blocks: src.link_blocks } : {}),
    ...(src.redactions !== undefined ? { redactions: src.redactions } : {}),
  }
}

/** The side state a panel restored from `GET .../side` shows, merged with what
 *  frames already drew in this tab (`local`).
 *
 *  The read and the frames travel separately, so either can be ahead of the
 *  other. A row the gateway stored arrives under one id on both, and is drawn
 *  once; a settled answer takes the read's text and records, so a read after
 *  an Allow or its Undo shows the link as the gateway now serves it. A row it
 *  never stores (an error notice) or had not stored when it answered (a later
 *  turn) exists only in `local`, and is kept beside its run.
 *  A question this tab has not sent yet (an optimistic row) cannot be in the
 *  read, since every send waits for it, so it is kept until its receipt or its
 *  user frame settles it.
 *  A streamed answer is kept only for a run the gateway does not know, or one
 *  this tab saw begin. Otherwise its deltas started part-way through, so the
 *  run waits for its final frame (`awaitingFinalRunId`). Every row is copied out,
 *  so no draft of the old state ends up inside the new one. */
function restoredSide(local: SideState | undefined, snapshot: SideSnapshot): SideState {
  const localRows = (local?.messages ?? []).map(row => ({ ...row }))
  const localById = new Map(localRows.filter(row => row.id).map(row => [row.id as string, row]))
  const restoredIds = new Set<string>()
  // The gateway stores a run's answer as one row and never stores its tool
  // rows. A run this tab drew with tool rows is several rows here (text, tool,
  // text), so the stored answer gives way to this tab's rows for that run, in
  // the order they were drawn. A tab that never saw the run draws the stored text.
  // Only once this tab drew the run's terminal frame, which put the stored row's
  // id on one of its rows: a tab whose socket dropped mid-run holds a partial
  // split, and the stored answer is the whole of it.
  const localSplit = (runId: string | undefined, storedId: string): SideMessage[] => {
    if (!runId || !localRows.some(r => r.run_id === runId && r.role === 'tool')) return []
    const rows = localRows.filter(r => r.run_id === runId && (r.role === 'tool' || (r.role === 'assistant' && !r.is_error)))
    return rows.some(r => r.id === storedId) ? rows : []
  }
  const placed = new Set<SideMessage>()
  const messages: SideMessage[] = (snapshot.messages ?? []).flatMap(m => {
    restoredIds.add(m.id)
    if (m.role === 'assistant' && !m.is_error) {
      const split = localSplit(m.run_id, m.id).filter(r => !placed.has(r))
      if (split.length) {
        split.forEach(r => placed.add(r))
        return split
      }
    }
    const held = localById.get(m.id)
    if (held?.role === 'assistant' && !held.is_error) {
      const { link_blocks: _links, redactions: _redactions, ...rest } = held
      return [{ ...rest, content: m.content, ...answerRecords(m) }]
    }
    return [held ?? {
      id: m.id, role: m.role, content: m.content, ts: m.ts,
      ...(m.run_id ? { run_id: m.run_id } : {}),
      ...(m.steer ? { steer: true } : {}),
      ...(m.is_error ? { is_error: true } : {}),
      ...answerRecords(m),
    }]
  })
  const knownRuns = new Set(messages.map(m => m.run_id).filter((r): r is string => !!r))
  if (snapshot.last_run_id) knownRuns.add(snapshot.last_run_id)
  const sawStart = (runId: string) => localRows.some(m => m.run_id === runId && m.role === 'user' && !m.steer && !m.optimistic)
  // Read off the snapshot, not `messages`: a run's stored answer can stand in
  // `messages` as this tab's split rows, which carry no id until the final frame.
  const storedAnswer = (runId: string) => (snapshot.messages ?? []).some(m => m.run_id === runId && m.role === 'assistant' && !m.is_error)
  let keptOptimistic = false
  for (const row of localRows) {
    if (placed.has(row)) continue
    if (row.id && restoredIds.has(row.id)) continue
    if (row.optimistic) {
      keptOptimistic = true
      messages.push(row)
      continue
    }
    const streamedAnswer = row.role === 'assistant' && !row.is_error && !row.id
    if (streamedAnswer && row.run_id && knownRuns.has(row.run_id) && (storedAnswer(row.run_id) || !sawStart(row.run_id))) continue
    // A tool row of a run whose stored answer stands in its place (not this
    // tab's split, placed above) would land under that answer.
    if (row.role === 'tool' && row.run_id && storedAnswer(row.run_id)) continue
    insertAfterRun(messages, row)
  }

  let lastRunId = snapshot.last_run_id || local?.lastRunId
  let pending = false
  let streaming = false
  let awaitingFinalRunId: string | undefined
  if (local?.lastRunId && !knownRuns.has(local.lastRunId)) {
    // A turn this tab saw begin after the gateway answered the read: its own frames describe it.
    lastRunId = local.lastRunId
    pending = !!local.pending
    streaming = !!local.streaming
  } else if (snapshot.running && snapshot.last_run_id) {
    const runId = snapshot.last_run_id
    const settled = storedAnswer(runId) || messages.some(m => m.run_id === runId && m.role === 'assistant' && (!!m.id || !!m.is_error))
    if (!settled && sawStart(runId)) {
      pending = !!local?.pending
      streaming = !!local?.streaming
    } else if (!settled) {
      pending = true
      awaitingFinalRunId = runId
    }
  }
  // A question this tab just sent and the gateway has not announced yet keeps the
  // panel busy, as it did before the read landed.
  if (keptOptimistic) pending = true

  const removed = new Set(local?.removedQueueIds ?? [])
  const keptEdits = new Map((local?.editedBeforeRestore ?? []).map(edit => [edit.id, edit]))
  const localQueue = (local?.queue ?? []).map(entry => ({ ...entry }))
  const localEntry = new Map(localQueue.map(entry => [entry.id, entry]))
  const restoredQueueIds = new Set((snapshot.queue ?? []).map(entry => entry.id))
  const localOnlyQueue = localQueue.filter(entry => !restoredQueueIds.has(entry.id))
  // A local head-insert stays ahead of the snapshot it overtook. Ordinary local
  // pushes follow the gateway's older entries, preserving both insertion rules.
  const queue: SideQueueEntry[] = [
    ...localOnlyQueue.filter(entry => entry.front),
    ...(snapshot.queue ?? [])
      .filter(entry => !removed.has(entry.id))
      .map(entry => localEntry.get(entry.id) ?? { id: entry.id, content: newerKeptText(keptEdits.get(entry.id), entry) ?? entry.content, ts: entry.ts }),
    ...localOnlyQueue.filter(entry => !entry.front),
  ]

  const createdAt = snapshot.created_at || local?.createdAt || new Date().toISOString()

  return {
    ...(local?.releasedText ? { releasedText: local.releasedText } : {}),
    ...(local?.sendStatus ? { sendStatus: { ...local.sendStatus } } : {}),
    ...(local?.removedQueueIds ? { removedQueueIds: [...local.removedQueueIds] } : {}),
    messages,
    ...(queue.length || local?.queue ? { queue } : {}),
    ...(lastRunId ? { lastRunId } : {}),
    pending,
    streaming,
    openedAtTurnCount: local?.openedAtTurnCount ?? 0,
    createdAt,
    countsTurnsSinceCreated: true,
    ...(awaitingFinalRunId ? { awaitingFinalRunId } : {}),
  }
}

export const sideReducers = {
  sseSideResult(state: ChatState, action: PayloadAction<{ slot: string; run_id: string; role: 'user' | 'assistant' | 'tool'; content: string; ts?: number; is_error?: boolean; final?: boolean; steer?: boolean; message_id?: string; link_blocks?: unknown; redactions?: unknown; settle?: boolean; meta?: Record<string, string>; reply?: string }>) {
    const { slot, run_id, role, ts, is_error, final, steer, message_id, settle, meta, reply } = action.payload
    let { content } = action.payload
    // The final frame's records describe its whole text, so they travel with it.
    const records = final ? answerRecords(action.payload) : {}
    if (isUnsafeKey(slot)) return
    const tsIso = typeof ts === 'number' ? new Date(ts * 1000).toISOString() : new Date().toISOString()
    // A steer is an echo of the conversation being closed, never a request to re-open it,
    // so it is dropped for a tombstoned slot. Checked BEFORE the re-open branch below:
    // a steer carries `role === 'user'`, so that branch would clear the tombstone and
    // make the late-frame guard unreachable, filing the old steer into the next
    // conversation.
    if (steer && state.slotSideClosed[slot]) return
    // Intentional re-open (new user frame) clears the closed sentinel
    if (role === 'user' && state.slotSideClosed[slot]) {
      reopenClosedSide(state, slot)
    }
    // Block late assistant chunks after sideClose
    if (!state.slotSide[slot] && state.slotSideClosed[slot]) return
    const madeEarlier = !!state.slotSide[slot]
    if (!state.slotSide[slot]) {
      state.slotSide[safeKey(slot)] = newSideState(state, slot, tsIso)
    }
    const side: SideState = state.slotSide[slot]
    // A row this panel already holds: the restore read it after this frame left
    // the gateway. Nothing to draw, and the busy state now belongs to whatever
    // came after it.
    if (message_id && side.messages.some(m => m.id === message_id)) return
    // Every path below adds a row, except a delta held back or dropped, and only
    // a side that already has rows does that.
    if (madeEarlier) startConversationIfEmpty(side, tsIso)
    // A frame for a turn that has already given way to a later one, which only a
    // restore can make arrive (it raced the read). It still adds its row, but it
    // must not clear the later turn's busy state.
    const earlierRun = run_id !== side.lastRunId && !!side.lastRunId
      && side.messages.some(m => m.run_id === run_id && m.role === 'user' && !m.steer)
    if (role === 'user') {
      if (steer) {
        // A steer joins a turn whose answer is already streaming. Land the chip
        // ABOVE that answer: the terminal frame replaces the whole assistant
        // text, so it must still match that row — putting the user bubble after
        // it would strand the reply and make the terminal frame append the full
        // text a second time.
        //
        // Locate the row by run, not by position. The steer RPC can settle after
        // the NEXT queued turn has already started, so this run's answer may no
        // longer be the tail; appending then would file an older steer below a
        // newer turn and scramble the transcript.
        const entry: SideMessage = { role: 'user', content, ts: tsIso, run_id, steer: true, ...(message_id ? { id: message_id } : {}) }
        let answerIdx = -1
        for (let i = side.messages.length - 1; i >= 0; i--) {
          const row = side.messages[i]
          if (row.role === 'assistant' && row.run_id === run_id) {
            answerIdx = i
            break
          }
        }
        if (answerIdx >= 0) {
          side.messages.splice(answerIdx, 0, entry)
        } else {
          // No answer for this run yet — the chip legitimately precedes it.
          side.messages.push(entry)
        }
        // Deliberately touches NEITHER pending/streaming NOR lastRunId. A steer
        // frame can arrive after its turn's terminal frame, or after a later turn
        // has begun; reviving busy state strands the panel (no later frame would
        // clear it) and rewriting lastRunId regresses run identity to a turn that
        // already ended. A steer never STARTS a turn, so it owns neither.
        return
      }
      // An empty conversation is dated from a question this tab sent until that
      // question's frame lands, and the frame's clock then takes over. It is found as
      // "no confirmed question yet", not by content (the gateway's copy can be
      // redacted) nor by the start stamp (a read of the empty conversation can land
      // first and rewrite it).
      const unconfirmedStart = side.countsTurnsSinceCreated
        && side.messages.some(m => m.optimistic && m.role === 'user')
        && !side.messages.some(m => m.role === 'user' && !m.steer && !m.optimistic)
      if (unconfirmedStart) side.createdAt = tsIso
      // Reconcile with the optimistic bubble appended in sideOptimisticAppend,
      // found by its MARKER rather than by position. This frame can arrive after
      // the in-flight turn has already streamed assistant text, so the bubble is
      // often no longer the tail — and a positional check then pushes a second
      // bubble for the same question.
      const pendingIdx = side.messages.findIndex(
        m => m.optimistic && m.role === 'user'
          && (m.acceptedRunId === run_id || (!m.acceptedRunId && m.content === content)),
      )
      if (pendingIdx >= 0) {
        const row = side.messages[pendingIdx]
        row.run_id = run_id
        row.ts = tsIso
        if (message_id) row.id = message_id
        delete row.optimistic
        delete row.acceptedRunId
      } else {
        side.messages.push({ role: 'user', content, ts: tsIso, run_id, ...(message_id ? { id: message_id } : {}) })
      }
      side.lastRunId = run_id
      side.pending = true
      side.streaming = true
      return
    }
    if (!is_error && !final) {
      // This run's answer began before this tab joined it, so its deltas start
      // part-way through. The final frame carries the whole text; wait for it.
      // Its tool and settle frames too: the rows above them never reached this tab.
      if (side.awaitingFinalRunId === run_id) return
      // A settled answer takes no more deltas. One arriving now was overtaken by
      // the restore, which already holds the stored answer.
      if (side.messages.some(m => m.role === 'assistant' && m.run_id === run_id && !m.is_error && m.id)) return
    }
    if (final && side.awaitingFinalRunId === run_id) {
      delete side.awaitingFinalRunId
      // A terminal frame after tool rows carries only the text below the last
      // one; `reply` is the whole answer, which is the one row this tab draws.
      if (reply) content = reply
    } else if (final && reply && !is_error) {
      // The rows of a split answer add up to exactly the stored reply, so a
      // tab that missed some of this run's frames (its socket dropped
      // mid-run) finds that its rows plus this frame do not. It then drops
      // the run's partial rows and draws `reply` as the run's one answer row.
      const isRunRow = (m: SideMessage) => m.run_id === run_id && (m.role === 'tool' || (m.role === 'assistant' && !m.is_error))
      const tail = side.messages[side.messages.length - 1]
      const tailIsAnswer = tail?.role === 'assistant' && tail.run_id === run_id && !tail.is_error
      const above = side.messages.slice(0, tailIsAnswer ? -1 : undefined)
        .filter(m => m.role === 'assistant' && isRunRow(m)).map(m => m.content).join('')
      if (above + content !== reply) {
        side.messages = side.messages.filter(m => !isRunRow(m))
        content = reply
      }
    }
    // An empty terminal frame leaves no row of its own, so the stored row's id
    // goes on the run's last answer row: a later restore keeps this tab's
    // rows only when one of them carries it.
    const keepId = () => {
      if (!final || !message_id) return
      for (let i = side.messages.length - 1; i >= 0; i--) {
        const m = side.messages[i]
        if (m.run_id === run_id && m.role === 'assistant' && !m.is_error) {
          m.id = message_id
          return
        }
      }
    }
    if (role === 'tool' && meta?.update && meta.tool_call_id) {
      // A refinement of a row already drawn (claude names what a call reads
      // only in its update): replace that row in place. It is not a new
      // attempt, so the text row below it stays open and no row is added.
      const { update: _update, ...fields } = meta
      const row = side.messages.find(m => m.run_id === run_id && m.role === 'tool'
        && m.meta?.tool_call_id === meta.tool_call_id && !m.content.startsWith('🚫'))
      if (row) {
        row.content = content
        row.meta = { ...(row.meta || {}), ...fields }
      }
      return
    }
    if (role === 'tool') {
      // A tool attempt, drawn where it happened: the row lands at the tail, so
      // the next text delta starts a NEW assistant row under it instead of
      // growing the one above (see the tail check below). The turn is at work,
      // not waiting: a tool row is output, so the thinking dots give way to the
      // row's own spinner.
      side.messages.push({ role: 'tool', content, ts: tsIso, run_id, ...(meta ? { meta } : {}) })
      if (!earlierRun) {
        side.pending = false
        side.streaming = true
      }
      return
    }
    // The terminal frame, an error notice's included, is the only word that the
    // run's tool calls are over.
    if (final) settleToolRows(side.messages, run_id)
    if (!earlierRun) {
      side.pending = false
      side.streaming = !final
    }
    if (is_error) {
      insertAfterRun(side.messages, { role: 'assistant', content, ts: tsIso, run_id, is_error: true, ...(message_id ? { id: message_id } : {}), ...records })
      if (!earlierRun) side.lastRunId = run_id
      return
    }
    const last = side.messages[side.messages.length - 1]
    if (last?.role === 'assistant' && last.run_id === run_id && !last.is_error) {
      if (message_id) last.id = message_id
      if (settle || final) {
        // A settle frame and the terminal frame each carry the row's whole
        // text as one redaction pass over the reply has it, and replace what
        // was streamed for it even when the pass rewrote that text (so the row
        // never shows the raw deltas and the redacted copy both). An empty one
        // says the pass left the row no text of its own: no row.
        if (!content) {
          side.messages.pop()
          keepId()
          return
        }
        last.content = content
        if (final) {
          delete last.link_blocks
          delete last.redactions
          Object.assign(last, records)
        }
      } else {
        // A delta extends the row, always: the server settles the row against
        // exactly the deltas it sent, so two equal deltas are two, and one that
        // happens to start with the row's text is not a replacement.
        last.content += content
      }
      last.ts = tsIso
      return
    }
    // The tail is not this run's answer row: a tool row, or nothing yet.
    // A terminal frame carries the text written after the last tool row, so
    // an empty one says the turn ended on that tool call and has no text row
    // to settle; a delta or a non-empty terminal frame starts the row below.
    if ((final || settle) && !content) {
      keepId()
      return
    }
    side.messages.push({ role: 'assistant', content, ts: tsIso, run_id, ...(message_id ? { id: message_id } : {}), ...records })
    if (!earlierRun) side.lastRunId = run_id
  },
  sseSideQueue(state: ChatState, action: PayloadAction<{ slot: string; action: 'push' | 'edit' | 'cancel' | 'drain'; queue_id: string; content?: string; ts?: number; front?: boolean; steer_id?: string; raw?: boolean; suppressRelease?: boolean; rev?: number }>) {
    const { slot, action: kind, queue_id, content, ts, front, steer_id, raw, suppressRelease, rev } = action.payload
    if (isUnsafeKey(slot)) return
    // A queue mutation is never a reason to resurrect a closed side.
    if (!state.slotSide[slot]) {
      // An edit for an entry this tab has no card for matters only while the
      // restore read is in flight: see the `at < 0` branch below.
      if (state.slotSideClosed[slot] || (kind === 'edit' && !state.slotSideReading?.[slot])) return
      // A terminal frame or an edit can beat the restore read. Keep only the same
      // empty shell SideChat already renders for absent state, plus what it said.
      state.slotSide[safeKey(slot)] = newSideState(state, slot, new Date().toISOString())
    }
    const side: SideState = state.slotSide[slot]
    const queue = side.queue
    const at = queue?.findIndex(e => e.id === queue_id) ?? -1
    const retireQueueId = () => {
      const retired = side.removedQueueIds ?? []
      if (!retired.includes(queue_id)) {
        side.removedQueueIds = [...retired, queue_id].slice(-MAX_RETIRED_QUEUE_IDS)
      }
      // A retired entry is left out of the restore, so an edit kept for it is moot.
      if (side.editedBeforeRestore?.some(edit => edit.id === queue_id)) {
        side.editedBeforeRestore = side.editedBeforeRestore.filter(edit => edit.id !== queue_id)
      }
    }
    if (kind === 'push') {
      // Already drained or cancelled: this push lost the race to the frame that
      // retired it, so materialising a card would show a phantom.
      if (side.removedQueueIds?.includes(queue_id)) return
      const tsIso = typeof ts === 'number' ? new Date(ts * 1000).toISOString() : new Date().toISOString()
      // Replay-safe: a redelivered push must not double the card. It must also
      // not REWRITE it — broadcasts are redacted on the wire, so a late duplicate
      // push carries a scrubbed rendering of text already stored raw from the
      // HTTP response, and overwriting corrupts what a later cancel restores.
      // Content changes arrive as `edit`, never as a second `push`, so ignoring
      // the duplicate's content loses nothing.
      if (at >= 0) return
      // `front` mirrors the backend's own head-insert (a requeued steer, or an
      // entry whose dispatch failed). Appending it instead would show a
      // different next question than the backend will actually run.
      // `steer_id`, when present, says this card is a steer the backend could not
      // confirm and requeued. Kept on the entry because the card's id is new to
      // the client, so this is its only handle for matching the raw text it holds.
      const targetQueue = side.queue ?? (side.queue = [])
      if (front) targetQueue.unshift({ id: queue_id, content: content ?? '', ts: tsIso, front: true, ...(steer_id ? { steerId: steer_id } : {}), ...(raw ? { raw: true } : {}) })
      else targetQueue.push({ id: queue_id, content: content ?? '', ts: tsIso, ...(steer_id ? { steerId: steer_id } : {}), ...(raw ? { raw: true } : {}) })
      return
    }
    if (at < 0) {
      if (kind === 'cancel' || kind === 'drain') {
        // A card a socket-open re-read dropped: a cancel for it releases its text
        // as the card would have, so a cancel answered after the read is not lost.
        const dropped = takeSideQueueDroppedByResync(slot, queue_id)
        const released = dropped && kind === 'cancel' ? (raw ? content : '') || dropped.content || content || '' : ''
        if (released && (!suppressRelease || dropped?.raw)) {
          side.releasedText = mergeIntoDraft(side.releasedText, released)
        }
        retireQueueId()
      }
      // Another tab edited an entry this tab has no card for, while this tab's
      // restore read is in flight. The read may have been answered before the
      // edit, so its copy would show the old text. The frame's `rev` lets the
      // restore keep the read's copy instead when it is at least as new. With no
      // read in flight the edit is not kept: a read issued later is answered
      // after it, so it already carries the new text.
      if (kind === 'edit' && content !== undefined && state.slotSideReading?.[slot]) {
        side.editedBeforeRestore = [
          ...(side.editedBeforeRestore ?? []).filter(edit => edit.id !== queue_id),
          { id: queue_id, content, ...(rev !== undefined ? { rev } : {}) },
        ].slice(-MAX_RETIRED_QUEUE_IDS)
      }
      return
    }
    if (!queue) return
    if (kind === 'edit') {
      // A broadcast edit arrives scrubbed (`ws.py` redacts before sending) and carries no
      // `raw` marker. Applying it over content this client typed would replace the
      // question with `[REDACTED: credential]`, which every reader of the card — a
      // WS-driven cancel, or an HTTP cancel whose cached copy was evicted — would then
      // release into the composer. Raw content is therefore a one-way ratchet.
      if (raw) {
        queue[at].content = content ?? queue[at].content
        queue[at].raw = true
      } else if (!queue[at].raw) {
        queue[at].content = content ?? queue[at].content
      } else {
        // Swallowed on purpose — but this frame is the only proof the server applied an
        // edit to a card this client owns. Recorded so an editor whose HTTP response never
        // arrived can tell "the edit landed" from "the edit failed": restoring the text in
        // the first case leaves the question both queued and in the composer.
        noteQueueEditBroadcast(slot, queue_id)
      }
    }
    else {
      // A cancel releases the entry's text: it is gone from the queue and gone
      // from the server, so the composer is the only place left to hold it.
      // Stashed here rather than restored by the caller because BOTH
      // convergence paths land in this reducer — the HTTP response and the
      // `chat.side_queue` frame — and a lost HTTP response must not mean lost
      // text. The panel drains and clears it, so it releases exactly once.
      if (kind === 'cancel') {
        // Prefer the card's OWN content over the frame's. Broadcast payloads are
        // redacted on the wire (`ws.py` scrubs credentials before sending), while
        // the card was populated from the raw text the user typed via the HTTP
        // response. Taking the frame first handed the composer a permanently
        // redacted question — the user would have to retype the secret, or not
        // notice and send `[REDACTED: credential]` as their prompt.
        //
        // The frame remains the fallback: if its push never populated a card
        // (HTTP lost and only the WS frame arrived) a redacted release still
        // beats losing the question entirely.
        // `raw` marks content the SUBMITTING client vouches for as unredacted. It
        // outranks the card because the card can itself be a redacted broadcast: the
        // edit endpoint broadcasts through the scrubber, and the edit action sets
        // content unconditionally, so an edited credential-bearing card holds the
        // scrubbed copy. Card next (it is raw whenever an HTTP response populated it),
        // frame last so a lost HTTP response still beats losing the question.
        const released = (raw ? content : '') || queue[at].content || content || ''
        // ACCUMULATE, never assign. Two cancellations can both settle before the
        // panel's effect consumes this field, and an assignment would drop the
        // first one's text for good — the exact loss this whole feature exists to
        // prevent. The panel merges the accumulated value into the composer as a
        // unit and clears it, so the user edits both questions rather than
        // silently losing one.
        // Another tab's cancel: drop the card here and normally leave the question to the
        // tab that cancelled, so one cancellation does not paste the same question into
        // every open dashboard.
        //
        // EXCEPT when this tab holds the unredacted copy. `raw` means the content came from
        // what the user typed here, and the cancelling tab only ever has the scrubbed
        // broadcast — so staying quiet would drop the only good copy of the question and
        // leave a redacted one behind. Owning the text outranks owning the click.
        const ownsRawCopy = queue[at].raw === true
        if (released && (!suppressRelease || ownsRawCopy)) {
          side.releasedText = mergeIntoDraft(side.releasedText, released)
        }
      }
      queue.splice(at, 1)
      // Retire the id so a slower HTTP callback cannot bring it back.
      retireQueueId()
    }
  },
  /** Set or clear (`null`) parts of the slot's send status. */
  sideSendStatus(state: ChatState, action: PayloadAction<{ slot: string; error?: string | null; notice?: SideStandingNotice | null }>) {
    const { slot, error, notice } = action.payload
    if (isUnsafeKey(slot)) return
    // A status is the outcome of a send the user just made, so a panel that
    // has no state yet (a FIRST send into a fresh side panel, whose transcript
    // is only ever created lazily by the first SSE frame) gets one here --
    // otherwise the very first send's "not confirmed" notice would be dropped
    // on the floor, and that is exactly the send with no row to fall back on.
    // Clearing nothing is fine when there is nothing to clear.
    // Optional chaining on purpose: this is dispatched from ChatPage's slash
    // path too, whose test stores seed only the fields they exercise.
    if (!state.slotSide?.[slot]) {
      if (error == null && notice == null) return
      reopenClosedSide(state, slot)
      state.slotSide ??= {}
      state.slotSide[safeKey(slot)] = newSideState(state, slot, new Date().toISOString())
    }
    const side = state.slotSide[slot]
    const next: SideSendStatus = { ...side.sendStatus }
    if (error !== undefined) { if (error === null) delete next.error; else next.error = error }
    if (notice !== undefined) { if (notice === null) delete next.notice; else next.notice = notice }
    if (next.error === undefined && next.notice === undefined) delete side.sendStatus
    else side.sendStatus = next
  },
  sideReleaseConsumed(state: ChatState, action: PayloadAction<{ slot: string; consumed: string }>) {
    const { slot, consumed } = action.payload
    const side = state.slotSide[slot]
    if (!side) return
    const current = side.releasedText ?? ''
    // Compare-and-clear, never a blind delete. A cancel can append to this
    // buffer between the consumer's render and its effect, and deleting the
    // whole field then discards text the consumer never saw. Keep whatever was
    // appended after the snapshot it actually drained.
    if (current === consumed || !current.startsWith(consumed)) {
      delete side.releasedText
      return
    }
    side.releasedText = current.slice(consumed.length).replace(/^\s+/, '')
  },
  sideClose(state: ChatState, action: PayloadAction<string>) {
    const slot = action.payload
    if (isUnsafeKey(slot)) return
    noteSideQueueCardsDroppedByClose(slot, state.slotSide[slot]?.queue?.filter(entry => !entry.raw) ?? [])
    // What a re-read dropped from this conversation moves to a record only this
    // tab's own cancel answer reads. A close of a slot already closed (the
    // gateway's frame for a close this tab made) leaves that record as it is.
    if (!state.slotSideClosed[slot]) keepSideQueueDroppedByResyncAcrossClose(slot)
    delete state.slotSide[slot]
    state.slotSideClosed[safeKey(slot)] = true
    if (state.slotSideClosedElsewhere) delete state.slotSideClosedElsewhere[slot]
    // Closed here, so this page knows the gateway holds nothing for the slot: a
    // restore read still in flight describes the conversation just closed.
    state.slotSideRestored ??= {}
    state.slotSideRestored[safeKey(slot)] = true
    if (state.slotSideReading) delete state.slotSideReading[slot]
  },
  /** Another tab closed the slot's side conversation while this tab showed it or held
   *  one of its questions, so the panel says why it emptied. Applies only to a slot
   *  `sideClose` closed, which is why it is dispatched after it. */
  sideClosedElsewhere(state: ChatState, action: PayloadAction<string>) {
    const slot = action.payload
    if (isUnsafeKey(slot) || !state.slotSideClosed?.[slot]) return
    state.slotSideClosedElsewhere ??= {}
    state.slotSideClosedElsewhere[safeKey(slot)] = true
  },
  /** A restore read of the slot's side conversation started (`reading: true`), or
   *  failed (`reading: false`). Only while one is in flight does the panel keep an
   *  edit for a queued question it has no card for; a failed read drops them,
   *  since the next read is answered after them. `sideRestore` ends a read that landed. */
  sideRestoreReading(state: ChatState, action: PayloadAction<{ slot: string; reading: boolean }>) {
    const { slot, reading } = action.payload
    if (isUnsafeKey(slot)) return
    if (reading) {
      state.slotSideReading ??= {}
      state.slotSideReading[safeKey(slot)] = true
      return
    }
    if (state.slotSideReading) delete state.slotSideReading[slot]
    if (state.slotSide[slot]) delete state.slotSide[slot].editedBeforeRestore
  },
  /** Settle a slot's panel against the gateway's own copy of its side
   *  conversation (`GET .../side`), once per page: what a reload had dropped
   *  comes back, merged with any frames that reached this tab first. */
  sideRestore(state: ChatState, action: PayloadAction<{ slot: string; snapshot: SideSnapshot }>) {
    const { slot, snapshot } = action.payload
    if (isUnsafeKey(slot)) return
    if (state.slotSideReading) delete state.slotSideReading[slot]
    state.slotSideRestored ??= {}
    if (state.slotSideRestored[slot]) return
    state.slotSideRestored[safeKey(slot)] = true
    if (!snapshot.open || state.slotSideClosed?.[slot]) return
    const draft = state.slotSide[slot]
    const local = draft && isDraft(draft) ? current(draft) : draft
    state.slotSide[safeKey(slot)] = restoredSide(local, snapshot)
  },
  /** Correct a restored panel from a socket-open read of the gateway's copy
   *  (`resyncWaitingSideConversations`), so it shows what happened while the tab
   *  could not hear its frames. The read speaks only
   *  for the panel as it was when the read was sent (`readFor`). A read that finds
   *  no open conversation, or another conversation (it shares none of the runs
   *  `readFor` shows), stops the wait for the turns the read covers, settles the
   *  questions accepted into them, and otherwise leaves the rows alone. A read
   *  that shares one of those runs settles optimistic questions already stored by
   *  the gateway, then is merged as a restore merges it, queue included: a queued
   *  card the read lacks goes if the panel showed it when the read was sent, and
   *  stays if it was added after. A read
   *  whose conversation this tab closed and replaced while the read was
   *  out (the panel carries another `createdAt`) changes nothing. */
  sideResync(state: ChatState, action: PayloadAction<{ slot: string; snapshot: SideSnapshot; readFor: SideState }>) {
    const { slot, snapshot, readFor } = action.payload
    if (isUnsafeKey(slot) || state.slotSideClosed?.[slot]) return
    const side = state.slotSide[slot]
    if (!side || side.createdAt !== readFor.createdAt) return
    if (!snapshot.open || isAnotherConversation(readFor, snapshot)) {
      // The conversation the read was made for is gone, so no turn the read covers
      // can still run, and a question accepted into one of them is no longer being
      // sent. A turn begun after the read was sent is newer than the read, and so is
      // a question still unaccepted when it was sent: either keeps the panel busy.
      const runsAtRead = runsShownIn(readFor)
      for (const row of side.messages) {
        if (!row.optimistic || !row.acceptedRunId || !runsAtRead.has(row.acceptedRunId)) continue
        row.run_id = row.acceptedRunId
        delete row.optimistic
        delete row.acceptedRunId
      }
      delete side.awaitingFinalRunId
      if (side.lastRunId && !runsAtRead.has(side.lastRunId)) return
      side.pending = side.messages.some(row => row.optimistic)
      side.streaming = false
      return
    }
    const local = isDraft(side) ? current(side) : side
    // A queued question the read lacks but the panel already showed when the read
    // was sent ran or was cancelled before the gateway answered, so its card goes.
    // One added after the read was sent is newer than the read, so it stays.
    const readIds = new Set((snapshot.queue ?? []).map(entry => entry.id))
    const shownAtRead = new Set((readFor.queue ?? []).map(entry => entry.id))
    const goneIds = (local.queue ?? []).filter(entry => shownAtRead.has(entry.id) && !readIds.has(entry.id)).map(entry => entry.id)
    const kept = goneIds.length ? { ...local, queue: local.queue?.filter(entry => !goneIds.includes(entry.id)) } : local
    const merged = restoredSide(settleStoredOptimisticRows(kept, snapshot), snapshot)
    side.messages = merged.messages
    if (merged.queue) side.queue = merged.queue
    if (goneIds.length) {
      // Retired like a drain or cancel frame retires it, so a late push for the
      // entry cannot bring the card back.
      const retired = (side.removedQueueIds ?? []).filter(id => !goneIds.includes(id))
      side.removedQueueIds = [...retired, ...goneIds].slice(-MAX_RETIRED_QUEUE_IDS)
      noteSideQueueDroppedByResync(slot, (local.queue ?? []).filter(entry => goneIds.includes(entry.id)))
    }
    side.pending = merged.pending
    side.streaming = merged.streaming
    if (merged.lastRunId) side.lastRunId = merged.lastRunId
    // A restored turn's rows read as one this tab saw begin, so the merge alone
    // would stop holding its deltas back. It keeps waiting while the gateway
    // still runs it and has stored no answer for it.
    const awaited = local.awaitingFinalRunId
    const stillAwaited = !!awaited && snapshot.running === true && snapshot.last_run_id === awaited
      && !merged.messages.some(m => m.run_id === awaited && m.role === 'assistant' && (!!m.id || !!m.is_error))
    const awaiting = merged.awaitingFinalRunId ?? (stillAwaited ? awaited : undefined)
    if (awaiting) side.awaitingFinalRunId = awaiting
    else delete side.awaitingFinalRunId
  },
  sideOptimisticAppend(state: ChatState, action: PayloadAction<{ slot: string; message: SideMessage }>) {
    const { slot, message } = action.payload
    if (isUnsafeKey(slot)) return
    reopenClosedSide(state, slot)
    const madeEarlier = !!state.slotSide[slot]
    if (!state.slotSide[slot]) {
      state.slotSide[safeKey(slot)] = newSideState(state, slot, message.ts)
    }
    const side = state.slotSide[slot]
    if (madeEarlier) startConversationIfEmpty(side, message.ts)
    side.messages.push({ ...message, optimistic: true })
    side.pending = true
  },
  sideOptimisticAccepted(state: ChatState, action: PayloadAction<{ slot: string; content: string; runId: string }>) {
    const { slot, content, runId } = action.payload
    if (isUnsafeKey(slot)) return
    const side = state.slotSide[slot]
    if (!side) return
    const storedFrameArrived = side.messages.some(
      row => !row.optimistic && row.role === 'user' && !row.steer && row.run_id === runId,
    )
    for (let i = side.messages.length - 1; i >= 0; i--) {
      const row = side.messages[i]
      if (!row.optimistic || row.role !== 'user' || row.content !== content) continue
      if (storedFrameArrived) {
        side.messages.splice(i, 1)
        // The duplicate may be all that still keeps the panel busy: a resync that
        // found this turn over keeps an unsettled question busy. Removing a row
        // never starts a turn, so this only ever ends the busy state, and only when
        // no turn streams and no final frame is still awaited.
        const stillUnsettled = side.messages.some(message => message.optimistic && message.role === 'user')
        if (!stillUnsettled && !side.streaming && side.awaitingFinalRunId !== side.lastRunId) side.pending = false
        return
      }
      if (!row.acceptedRunId) {
        row.acceptedRunId = runId
        return
      }
    }
  },
  sideOptimisticRollback(state: ChatState, action: PayloadAction<string>) {
    const side = state.slotSide[action.payload]
    if (!side) return
    // By marker, not position: popping "whatever is last" removed a real frame
    // once an in-flight turn's assistant text had landed on top of the bubble.
    const idx = side.messages.findIndex(m => m.optimistic && m.role === 'user')
    if (idx >= 0) side.messages.splice(idx, 1)
    // A restored run still waiting for its final frame keeps the busy state,
    // unless a later turn has begun since: turns run one at a time, so it ended.
    if (!side.awaitingFinalRunId || side.awaitingFinalRunId !== side.lastRunId) side.pending = false
  },
}
