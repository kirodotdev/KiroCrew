/** Edits to a transcript array outside the live `chat_message` frame: the
 *  optimistic send and its confirmation, steer bubbles, streaming and final
 *  assistant text, approval rows, reasoning chunks, in-place patches by
 *  tool-call id / `mid` / `ts`, a background pane's one-time hydrate, and
 *  clears. */
import type { PayloadAction } from '@reduxjs/toolkit'
import type { ApprovalTarget, ChatMessage } from '../../types'
import { isRejectedDecision } from '../../utils/approvalDecision'
import { toolReturned } from '../../utils/toolReturned'
import { permissionRowTarget, sameApprovalTarget } from '../../types/approvalTarget'
import { SEND_ATTEMPTS_PER_SLOT_MAX, type ChatState, type SendAttempt } from './state'
import { isUnsafeKey, normalizeQueueEntries, safeKey } from './wire'
import { hydrateQueuedBubbles } from './queue'
import { isResourceSteerNudge } from '../../pages/chat/groupDisplayItems'
import { ensureMsgId, finalizeTrailingStreaming, floorForGen, isRedeliveredMessage, mintMsgId, raiseChunkSeq, rowIdentities, snapshotChunkGen, snapshotChunkSeq, tailNotInPage, withoutFinalizedFold } from './transcript'
import { isOutOfBandRow, isTurnBoundaryUser, mergePreservedThinking, reinsertThinkingOrphans } from './thinking'
import { retainServerTotal, setPagingCursor, writeSlotPage } from './slotCache'
import { evictMcpApps } from './mcpApps'
import { mergePreservedPastes } from '../../utils/pasteTokens'
import { persistedSendIds, pruneDeliveredAttempts } from './sendAttempts'
import { isPendingCoordinatorApproval } from './coordinatorApprovals'
import { adoptWindow, closeWindow, patchWindowRows } from './historyWindow'

export const messageReducers = {
  appendMessage(state: ChatState, action: PayloadAction<ChatMessage>) {
    // Finalize-on-steer: a mid-turn steer bubble (ChatPage steer(), meta.steer)
    // must freeze the live streaming message BEFORE it is pushed, or the
    // chunk reducer keeps appending the rest of the segment into the stranded
    // streaming message ABOVE the bubble (stuck streaming marker at the steer
    // point). The backend cuts the segment at the same boundary (see
    // _run_chat's steer segment cut), so the frozen order matches the
    // persisted transcript and the chat_done refresh doesn't reorder it.
    const m = action.payload
    // Retiring the slot's stateless question card on this OPTIMISTIC append
    // is deliberately NOT done here: the send can still fail (offline, 5xx),
    // and the card must survive a failed send. The server retires the card
    // when the user row actually lands and announces it with
    // `question_card_resolved`, which every window — this one included —
    // applies through resolveQuestionCard.
    if (m.role === 'user' && m.meta?.steer) finalizeTrailingStreaming(state.messages)
    // Non-steer user bubbles carry a `sendId` in meta (set by ChatPage at
    // send time) that serves as both the optimistic marker and the correlation
    // ID for reconciliation. The `optimistic` flag is kept as a simple boolean
    // so the reconcile scan knows this bubble is pending confirmation.
    if (m.role === 'user' && !m.meta?.steer && m.meta?.sendId) {
      m.meta = { ...(m.meta || {}), optimistic: true }
    }
    state.messages.push(ensureMsgId(m))
  },
  /** Optimistically append a message to a specific slot's store — global
   *  `messages` when it's the active slot, else `slotMessages[slot]`. Lets a
   *  grid pane show a just-sent user message immediately in the right place. */
  appendSlotMessage(state: ChatState, action: PayloadAction<{ slot: string; message: ChatMessage }>) {
    const { slot, message } = action.payload
    if (isUnsafeKey(slot)) return
    // Same reasoning as appendMessage: no card retirement on an optimistic
    // append — the server announces the retirement once the user row lands.
    const msgs = slot === state.activeSlot ? state.messages : (state.slotMessages[safeKey(slot)] ??= [])
    // Reconcile a steer echo (server 'steer_push', meta.steer, no optimistic
    // flag) against the optimistic bubble that steer() added client-side
    // (meta.optimistic). Update it in place rather than pushing a duplicate
    // user message — mirrors the user-frame reconcile in applyMessageToArray.
    //
    // The optimistic bubble is NOT necessarily the last message: a steer is
    // by definition sent mid-turn, so streaming/thinking/tool messages keep
    // landing between the optimistic append and the WS echo. A tail-only
    // check loses that race and renders a duplicate "Steered into the
    // running turn" card. Resolution (#6075) pairs strictly by id CLASS:
    // an echo carrying a `sendId` matches by id ONLY, and an ID-LESS echo
    // pairs only with ID-LESS bubbles. The gateway serves this SPA bundle,
    // so client and gateway do not skew: an id-less echo does not mean "an
    // old gateway stripped the id" — it means the POST carried none (a
    // scene-interaction steer, a non-minting caller), i.e. a DIFFERENT send
    // whose echo can never name this tab's id-bearing bubble. Consuming
    // across classes shows the wrong message twice over: the id-bearing
    // bubble adopts the foreign echo's text, and its own later exact-id
    // echo is then suppressed by the redelivery guard. An unmatched echo
    // inserts instead — over-insert is the recoverable direction. A
    // NON-optimistic user row already carrying an id-bearing echo's id
    // means the row was ALREADY installed (the chat_done refresh can
    // replace the bubble with the persisted row before a delayed echo is
    // processed) — that echo is a redelivery and inserts nothing. Within
    // the id-less pairing, prefer exactly matching content, else the most
    // recent id-less optimistic STEER bubble (a plain optimistic user
    // message with coincidentally identical text must never be consumed;
    // server-side redaction can alter the echoed content, so an exact match
    // isn't guaranteed).
    if (message.role === 'user' && message.meta?.steer && !message.meta?.optimistic) {
      // An echo whose row this list already holds (`meta.mid`, the one row
      // identity; see `isRedeliveredMessage`) is a redelivery: a frame the
      // gateway held behind a new socket's snapshot while the re-read already
      // brought the row. An echo with no `sendId` has no other identity.
      if (isRedeliveredMessage(msgs, message.meta)) return
      const echoSid = typeof message.meta?.sendId === 'string' && message.meta.sendId ? message.meta.sendId : ''
      // An id-bearing echo scans the whole transcript, like every sendId
      // reconcile: any number of rows can land before it. Only the id-less
      // text/fallback guess stays on the recent tail, so it cannot consume a
      // stale bubble from far back.
      const floor = echoSid ? 0 : Math.max(0, msgs.length - 50)
      let target: ChatMessage | undefined
      let fallback: ChatMessage | undefined
      for (let i = msgs.length - 1; i >= floor; i--) {
        const m = msgs[i]
        if (m.role !== 'user') continue
        const rowSid = typeof m.meta?.sendId === 'string' && m.meta.sendId ? m.meta.sendId : ''
        if (echoSid && rowSid === echoSid && !m.meta?.optimistic) return
        if (!m.meta?.optimistic || (!m.meta?.steer && !(echoSid && m.meta?.responsiveSend))) continue
        if (echoSid) {
          // Id-bearing echo: the match is exact or there is no match.
          if (rowSid === echoSid) { target = m; break }
          continue
        }
        // Id-less echo: an id-bearing bubble belongs to a send whose own
        // exact-id echo is still coming — never consume it here.
        if (rowSid) continue
        if (message.content && m.content === message.content) { target = m; break }
        if (!fallback) fallback = m
      }
      const bubble = target ?? fallback
      if (bubble) {
        if (message.content) bubble.content = message.content
        // Preserve the optimistic (client-generated) ts as meta.clientTs
        // BEFORE overwriting with the server ts. The chat renderer keys
        // rows by `meta.clientTs ?? ts`; without this stash the ts change
        // would change the React key, remounting the bubble and replaying
        // the one-shot steer entrance animation (visible flicker).
        if (message.ts && bubble.ts && message.ts !== bubble.ts) {
          bubble.meta = { ...(bubble.meta || {}), clientTs: bubble.ts }
        }
        if (message.ts) bubble.ts = message.ts
        bubble.meta = { ...(bubble.meta || {}), ...(message.meta || {}) }
        delete (bubble.meta as Record<string, unknown>).optimistic
        return
      }
      // No optimistic bubble to reconcile — this tab did not initiate the
      // steer (another tab / a scene-interaction steer). Finalize-on-steer
      // before pushing, same as appendMessage: inserting the bubble below a
      // live streaming message strands the streaming marker above it. Only
      // done on the insert path — after a reconcile a NEW post-steer
      // streaming message may already be live below the bubble, and freezing
      // it here would wrongly finalize the in-flight stream.
      finalizeTrailingStreaming(msgs)
    }
    // Optimistic steer bubble from a pane-scoped composer: same freeze as the
    // appendMessage (active-slot) path.
    if (message.role === 'user' && ((message.meta?.steer && message.meta?.optimistic) || message.meta?.responsiveSend)) {
      finalizeTrailingStreaming(msgs)
    }
    // Mark non-steer user bubbles as optimistic so the sseChatMessage
    // reconcile can distinguish them from channel-replayed messages (#2845).
    if (message.role === 'user' && !message.meta?.steer && message.meta?.sendId) {
      message.meta = { ...(message.meta || {}), optimistic: true }
    }
    msgs.push(ensureMsgId(message))
  },
  updateStreamingMessage(state: ChatState, action: PayloadAction<string>) {
    const last = state.messages[state.messages.length - 1]
    if (last?.role === 'streaming') { last.content = action.payload }
    else { state.messages.push({ role: 'streaming', content: action.payload, cls: 'msg msg-a', meta: { clientTs: mintMsgId() } }) }
  },
  finalizeAssistant(state: ChatState, action: PayloadAction<string | { content: string; ts?: string }>) {
    const payload = typeof action.payload === 'string' ? { content: action.payload } : action.payload
    const last = state.messages[state.messages.length - 1]
    if (last?.role === 'streaming') { last.role = 'assistant'; last.content = payload.content; if (payload.ts) last.ts = payload.ts }
    else { state.messages.push({ role: 'assistant', content: payload.content, cls: 'msg msg-a', ts: payload.ts }) }
  },
  removeThinking(state: ChatState) { state.messages = state.messages.filter(m => m.role !== 'thinking') },
  /** Retire a bubble's "pending confirmation" state once the send's own HTTP
   *  response accepted it as an immediate turn. A correlated user echo can
   *  also confirm it; the receipt remains useful if that echo was missed.
   *  Never insert here: the user echo supplies a skipped bubble before the
   *  reply, independently of receipt timing.
   *
   *  Clears only the pending-confirmation flags and deliberately KEEPS
   *  `sendId`: a later echo needs that id to update this row in place
   *  instead of pushing a duplicate bubble.
   *
   *  Scans BOTH arrays rather than resolving the slot's own: `appendMessage`
   *  pushes into the active `messages` while `appendSlotMessage` may have used
   *  `slotMessages[slot]`, and the user can switch sessions while the POST is
   *  in flight. `sendId` is unique per send, so scanning both cannot mis-hit. */
  confirmOptimisticSend(state: ChatState, action: PayloadAction<{ slot: string; sendId: string; mid?: string }>) {
    const { slot, sendId, mid } = action.payload
    if (isUnsafeKey(slot)) return
    const confirm = (msgs: ChatMessage[] | undefined): boolean => {
      if (!msgs) return false
      for (let i = msgs.length - 1; i >= 0; i--) {
        const m = msgs[i]
        if (m.role !== 'user' || m.meta?.sendId !== sendId) continue
        const meta = { ...(m.meta || {}) }
        delete meta.optimistic
        // A receipt that arrives after all is the confirmation the deadline
        // mark said was missing.
        delete meta.deliveryUnconfirmed
        // Stamp the server-minted row id the receipt carried back. The bubble
        // was appended client-side with only a `sendId` (no server identity),
        // so either the user echo or this receipt can supply its identity.
        // The message-pin control is gated on `meta.mid`, so without it the
        // just-sent message cannot be pinned for the whole turn. Only set when
        // the row has none yet — never overwrite a `mid` a refresh already
        // reconciled (identity must not change once assigned).
        if (mid && !meta.mid) meta.mid = mid
        m.meta = meta
        return true
      }
      return false
    }
    if (!confirm(state.messages)) confirm(state.slotMessages[safeKey(slot)])
    // The receipt proves delivery, so this send (and every older one) is no
    // longer a lost prompt even if another tab later rewinds its row away.
    pruneDeliveredAttempts(state, slot, [sendId])
  },
  /** Record that a send's own receipt never came: the transport deadline
   *  fired (`response-late`) and no correlated echo has confirmed the row, so
   *  the bubble stays `optimistic` and only a late echo can still clear it.
   *  Stamps `meta.deliveryUnconfirmed` on that bubble; the row's pending line
   *  is drawn from THIS mark, never from `optimistic` alone, because the flag
   *  also survives a `refused` or `transport-error` send (whose error row and
   *  restored composer already say what happened) and a `queued` receipt
   *  (whose card owns the text), so a line keyed on it would claim a wait on
   *  rows nobody is waiting for. Client-minted like `optimistic`, never sent,
   *  and cleared by the same two doors (`confirmOptimisticSend`, the echo
   *  reconcile). Scans BOTH arrays as `confirmOptimisticSend` does; a row an
   *  echo already confirmed is left alone. */
  markSendUnconfirmed(state: ChatState, action: PayloadAction<{ slot: string; sendId: string }>) {
    const { slot, sendId } = action.payload
    if (isUnsafeKey(slot)) return
    const mark = (msgs: ChatMessage[] | undefined): boolean => {
      if (!msgs) return false
      for (let i = msgs.length - 1; i >= 0; i--) {
        const m = msgs[i]
        if (m.role !== 'user' || m.meta?.sendId !== sendId) continue
        if (m.meta?.optimistic) m.meta = { ...m.meta, deliveryUnconfirmed: true }
        return true
      }
      return false
    }
    if (!mark(state.messages)) mark(state.slotMessages[safeKey(slot)])
  },
  /** Remove a row nothing proves landed, as the user's own explicit outcome.
   *
   *  Guarded on the absence of proof rather than on the caller: a row confirmation has cleared
   *  `optimistic` on is the transcript's, and splicing it out would delete a delivered message
   *  while the server's copy comes straight back on the next fetched page. Scans BOTH arrays as
   *  `confirmOptimisticSend` does, for the same in-flight slot switch. */
  dropUnconfirmedRow(state: ChatState, action: PayloadAction<{ slot: string; sendId: string }>) {
    const { slot, sendId } = action.payload
    if (isUnsafeKey(slot)) return
    const drop = (msgs: ChatMessage[] | undefined, active = false): boolean => {
      if (!msgs) return false
      const splice = (at: number) => {
        msgs.splice(at, 1)
        if (active && state._switchLiveFrom !== undefined && at < state._switchLiveFrom) state._switchLiveFrom -= 1
      }
      for (let i = msgs.length - 1; i >= 0; i--) {
        const m = msgs[i]
        if (m.role !== 'user' || m.meta?.sendId !== sendId) continue
        if (!m.meta?.optimistic) return false
        splice(i)
        for (let j = msgs.length - 1; j >= 0; j--) {
          if (msgs[j].role === 'notice' && msgs[j].meta?.deliveryNoticeFor === sendId) splice(j)
        }
        return true
      }
      return false
    }
    drop(state.messages, true)
    drop(state.slotMessages[safeKey(slot)])
  },
  /** A handed-back send that turned out delivered is no longer "never confirmed": take its id group
   *  off the reload notice's `recoveredNoticeFor`, and drop the notice once no send it names is left. */
  retireRecoveredNotice(state: ChatState, action: PayloadAction<{ slot: string; sendId: string }>) {
    const { slot, sendId } = action.payload
    if (isUnsafeKey(slot)) return
    const retire = (msgs: ChatMessage[] | undefined, active = false) => {
      if (!msgs) return
      for (let i = msgs.length - 1; i >= 0; i--) {
        const groups = msgs[i].role === 'notice' ? msgs[i].meta?.recoveredNoticeFor : undefined
        if (!Array.isArray(groups) || !groups.some(g => Array.isArray(g) && g.includes(sendId))) continue
        const left = groups.filter(g => !(Array.isArray(g) && g.includes(sendId)))
        if (left.length) { msgs[i].meta = { ...msgs[i].meta, recoveredNoticeFor: left }; continue }
        msgs.splice(i, 1)
        if (active && state._switchLiveFrom !== undefined && i < state._switchLiveFrom) state._switchLiveFrom -= 1
      }
    }
    retire(state.messages, true)
    retire(state.slotMessages[safeKey(slot)])
  },
  /** Resolve an optimistic steer bubble against the steer POST's own receipt.
   *
   *  `meta.steer` draws the "Steered into the running turn" badge, so it is an
   *  affirmative claim, and only `steered: true` makes it true. `queued: true`
   *  means the text sits in the slot queue, and EVERY arm reporting it has
   *  already broadcast a `queue_push` — including the turn teardown, which is
   *  why the requeued arm does not re-broadcast. That card owns the text, so
   *  the bubble is REMOVED or the same message renders twice. A receipt with
   *  neither flag raced `chat_done` onto a new turn: only the flag drops. No
   *  receipt in time: the caller takes the `queued` (drop) arm -- see below.
   *
   *  Both modes need the bubble still `optimistic` — once an echo or
   *  `confirmOptimisticSend` cleared that, the server owns the row. Scans BOTH
   *  arrays as `confirmOptimisticSend` does; `sendId` is unique per send. */
  resolveOptimisticSteer(state: ChatState, action: PayloadAction<{ slot: string; sendId: string; outcome: 'queued' | 'turn' }>) {
    const { slot, sendId, outcome } = action.payload
    if (isUnsafeKey(slot)) return
    const resolve = (msgs: ChatMessage[] | undefined): boolean => {
      if (!msgs) return false
      for (let i = msgs.length - 1; i >= 0; i--) {
        const m = msgs[i]
        if (m.role !== 'user' || m.meta?.sendId !== sendId) continue
        if (!m.meta?.optimistic) return true
        // The drop arm. Also taken for a steer whose receipt never came (the
        // transport's deadline aborted the POST and the text went back to the
        // composer): a bubble left standing would read as delivered, and a
        // late `steer_push` echo that does arrive re-creates the row from the
        // server's copy (reconcileOptimisticEcho appends when no row carries
        // the sendId). A NON-steer optimistic bubble (the pane's question-card
        // answer sent as an ordinary next turn) is dropped the same way, so a
        // queued/failed answer never leaves an orphan row beside its
        // QueueStack card or the restored composer text.
        if (outcome === 'queued') { msgs.splice(i, 1); return true }
        // The `turn` arm: the answer landed on a fresh turn. A STEER bubble
        // sheds only its `steer` badge and stays `optimistic` so its later
        // `steer_push` echo still reconciles it (unchanged). A NON-steer
        // bubble (the pane's question-card answer sent as an ordinary next
        // turn) sheds `optimistic` too -- the same effect as
        // confirmOptimisticSend, marking the row server-owned.
        const meta = { ...(m.meta || {}) }
        const wasSteer = !!meta.steer
        delete meta.steer
        if (!wasSteer) delete meta.optimistic
        m.meta = meta
        return true
      }
      return false
    }
    if (!resolve(state.messages)) resolve(state.slotMessages[safeKey(slot)])
  },
  removeByApprovalId(state: ChatState, action: PayloadAction<string>) { state.messages = state.messages.filter(m => m.meta?.approval_id !== action.payload) },
  /** Drop the rows a committed Regenerate swap retired, before the refetch the
   *  swap triggers. That refetch re-seats decided rows (permissions,
   *  elicitations) from the client's own copies, so a decided card of the
   *  replaced turn would otherwise come back beside the new reply. A row is
   *  retired when its `mid` is named, or, for a decided row, its approval id. */
  retireSwappedRows(state: ChatState, action: PayloadAction<{ slot: string; mids?: unknown; approvalIds?: unknown }>) {
    const { slot } = action.payload
    if (!slot || isUnsafeKey(slot)) return
    const strings = (v: unknown) => new Set(Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string' && x !== '') : [])
    const mids = strings(action.payload.mids)
    const approvalIds = strings(action.payload.approvalIds)
    if (mids.size === 0 && approvalIds.size === 0) return
    const retired = (m: ChatMessage) => {
      const mid = m.meta?.mid
      if (typeof mid === 'string' && mids.has(mid)) return true
      const aid = m.meta?.approval_id
      return (m.role === 'permission' || m.role === 'elicitation') && typeof aid === 'string' && approvalIds.has(aid)
    }
    if (slot === state.activeSlot) state.messages = state.messages.filter(m => !retired(m))
    const cached = state.slotMessages[safeKey(slot)]
    if (cached) state.slotMessages[safeKey(slot)] = cached.filter(m => !retired(m))
  },
  /** Settle the permission row raised for *target* (types/approvalTarget):
   *  only a row naming that exact request, so a coordinator resolution never
   *  lands on a chat runner's row under the same id, nor the reverse, nor on
   *  an earlier request's row under a recurring id.
   *
   *  A 'stale' retirement carries no outcome (an expired wait, a 404, or a
   *  reconcile snapshot that no longer lists the request), so it settles only
   *  a row that is still pending, the same only-if-pending rule as the
   *  switchSlot sweep and the backend marker: a reconcile can retire a card
   *  decided while its read was in flight, and a second 'stale' write must not
   *  downgrade that decision. A real decision landing after 'stale' is new
   *  information and overwrites it. A rejection also marks the matching tool
   *  pill, for every rejection token, so a human refusal never reads as a
   *  policy block. */
  resolveApprovalRow(state: ChatState, action: PayloadAction<{ target: ApprovalTarget; decision: string }>) {
    const { target, decision } = action.payload
    const slot = target.slot
    if (!slot || isUnsafeKey(slot)) return
    const messages = slot === state.activeSlot ? state.messages : state.slotMessages[safeKey(slot)]
    const m = messages?.find(message => message.role === 'permission'
      && sameApprovalTarget(permissionRowTarget(message.meta, slot), target))
    if (!m?.meta) return
    if (!(decision === 'stale' && m.meta.resolved)) m.meta.resolved = decision
    const toolCallId = m.meta.tool_call_id as string | undefined
    if (isRejectedDecision(decision) && toolCallId) {
      const log = slot === state.activeSlot
        ? state.toolLog
        : state.slotActivity[safeKey(slot)]?.toolLog ?? []
      for (let i = log.length - 1; i >= 0; i--) {
        if (log[i].type === 'tool' && log[i].tool_call_id === toolCallId) {
          log[i].rejected = true; break
        }
      }
    }
  },
  /** Settle the one row the composer bar shows when that row names no
   *  request, so there is no target to match it by. The row is addressed by
   *  identity: its position, checked against its stable row key
   *  (`meta.clientTs ?? ts`) and its approval id. A bare id would match the
   *  FIRST row carrying it, which under a recurring id is an earlier request
   *  that is already settled. If the row at *index* is no longer that row, the
   *  key finds it; with no key, nothing is settled. Decision rules as in
   *  `resolveApprovalRow`. */
  resolveShownApprovalRow(state: ChatState, action: PayloadAction<{ slot: string | null; index: number; key?: string; id: string; decision: string }>) {
    const { slot, index, key, id, decision } = action.payload
    if (slot && isUnsafeKey(slot)) return
    const messages = !slot || slot === state.activeSlot ? state.messages : state.slotMessages[safeKey(slot)]
    const rowKey = (m: ChatMessage) => (m.meta?.clientTs as string | undefined) ?? m.ts
    const shown = (m: ChatMessage | undefined) => !!m && m.role === 'permission' && m.meta?.approval_id === id
      && (key === undefined || rowKey(m) === key)
    let m: ChatMessage | undefined = messages?.[index]
    if (!shown(m)) m = key === undefined ? undefined : messages?.find(shown)
    if (!m?.meta) return
    if (!(decision === 'stale' && m.meta.resolved)) m.meta.resolved = decision
  },
  /** Settle a chat runner's pending rows under *id* in *slot*, for a
   *  resolution that names no row (a frame without a mid). Only the runner's
   *  own rows: a coordinator row under the same id is never touched, and a
   *  decided row is never rewritten. An ACP request id is connection-scoped
   *  and recurs, and only one request under it is live at a time, so the
   *  NEWEST pending row takes the decision. An older pending row is an
   *  earlier request whose own frame this tab missed: it has ended with an
   *  outcome this tab does not know, so it is retired as 'stale'. */
  resolveNativeApprovalRows(state: ChatState, action: PayloadAction<{ id: string; slot: string; decision: string }>) {
    const { id, slot, decision } = action.payload
    if (!slot || isUnsafeKey(slot)) return
    const messages = slot === state.activeSlot ? state.messages : state.slotMessages[safeKey(slot)]
    let newest = true
    for (let i = (messages?.length ?? 0) - 1; i >= 0; i--) {
      const m = messages![i]
      if (m.role !== 'permission' || m.meta?.registry === 'coordinator' || m.meta?.approval_id !== id || m.meta.resolved) continue
      m.meta.resolved = newest ? decision : 'stale'
      newest = false
    }
  },
  /** Settle the MCP elicitation row a resolution names: an
   *  `elicitation_resolved` frame, or the card's own accepted answer. An
   *  elicitation is the server's question to a person, answered through its own
   *  route and never an approval, so only an `elicitation` row is touched; a
   *  permission row under the same id is settled by its own target.
   *  `mid` names the exact row the server stamped. An ACP request id is
   *  connection-scoped and a backend may reuse it, so by id alone the OLDEST
   *  row would win and a later card with the same id would stay pending. A
   *  resolution that NAMES a mid therefore never falls back to another row: a
   *  miss means the row is not in this store (not loaded yet), and stamping a
   *  sibling would resolve the wrong card. A 'stale' write settles only a
   *  pending row, as in `resolveApprovalRow`. The accepted answer rides the
   *  same frame; the card reads `meta.answer` for its summary, which a
   *  transcript reload would otherwise be the first to supply. */
  resolveElicitationRow(state: ChatState, action: PayloadAction<{ id: string; slot: string; decision: string; mid?: string; answer?: Record<string, unknown> }>) {
    const { id, slot, decision, mid, answer } = action.payload
    if (!slot || isUnsafeKey(slot)) return
    const messages = slot === state.activeSlot ? state.messages : state.slotMessages[safeKey(slot)]
    const matches = messages?.filter(message => message.role === 'elicitation' && message.meta?.approval_id === id)
    const m = mid ? matches?.find(message => message.meta?.mid === mid) : matches?.[0]
    if (!m?.meta) return
    if (!(decision === 'stale' && m.meta.resolved)) m.meta.resolved = decision
    if (answer && decision !== 'stale') m.meta.answer = answer
  },
  /** Reject the turn's unresolved permission messages (a Stop that landed).
   *  A coordinator card is not the turn's: it waits on the registry. */
  clearPendingPermissions(state: ChatState) {
    for (const m of state.messages) {
      if (m.role === 'permission' && !m.meta?.resolved && !isPendingCoordinatorApproval(m)) {
        if (m.meta) m.meta.resolved = 'rejected'
        else m.meta = { resolved: 'rejected' }
      }
    }
    // Mark all incomplete toolLog entries as rejected so pills show the right icon
    for (const e of state.toolLog) {
      if (e.type === 'tool' && !toolReturned(e) && !e.rejected) e.rejected = true
    }
  },
  clearMessages(state: ChatState) {
    closeWindow(state)
    state.messages = []; setPagingCursor(state, false, 0); state.voiceAudio = null; state.voicePlaying = false
    // An idle /clear discards the closed turn and any chunk the hook buffered
    // for it, so the next seq is not a gap; the floor kept past `_done` would
    // otherwise flag those discarded chunks as missed.
    if (state.slotState === 'idle') state.lastChunkSeq = undefined
    if (state.activeSlot) delete state.thinkingOrphans?.[safeKey(state.activeSlot)]; if (state.activeSlot) evictMcpApps(state, state.activeSlot); if (state.activeSlot) writeSlotPage(state, state.activeSlot, [], false)
    // A cleared conversation offers none of its old prompts on ↑.
    if (state.activeSlot) delete state.sendAttempts?.[safeKey(state.activeSlot)]
  },
  /** Remember a prompt at the moment its optimistic bubble is minted, so ↑
   *  can still recall it if that bubble later leaves the transcript. Kept
   *  until the slot is cleared or evicted; recall skips it while a row
   *  carries its `sendId` (see `promptHistoryWithAttempts`). */
  recordSendAttempt(state: ChatState, action: PayloadAction<SendAttempt & { slot: string }>) {
    const { slot, text, sendId, pastes } = action.payload
    if (isUnsafeKey(slot) || !text || !sendId) return
    const map = (state.sendAttempts ??= {})
    const list = (map[safeKey(slot)] ??= [])
    list.push(pastes?.length ? { text, sendId, pastes } : { text, sendId })
    if (list.length > SEND_ATTEMPTS_PER_SLOT_MAX) list.splice(0, list.length - SEND_ATTEMPTS_PER_SLOT_MAX)
  },
  /** A server-confirmed clear for a slot that is NOT the active view. The
   *  active-slot case routes through `clearMessages`; this one exists so a
   *  background slot's cached page cannot outlive its authoritative clear --
   *  the failed-switch restore re-hydrates from that cache, and a grid pane
   *  reads it directly, so a survivor resurrects a transcript the backend
   *  already discarded (#6364 review). */
  clearSlotCache(state: ChatState, action: PayloadAction<string>) {
    const slot = action.payload
    if (isUnsafeKey(slot)) return
    writeSlotPage(state, slot, [], false)
    // Same idle-clear floor reset as `clearMessages`.
    const run = state.slotRun[safeKey(slot)]
    if (run && run.state === 'idle') run.lastChunkSeq = undefined
    delete state.thinkingOrphans?.[safeKey(slot)]
    delete state.sendAttempts?.[safeKey(slot)]
    evictMcpApps(state, slot)
  },
  truncateAfterIndex(state: ChatState, action: PayloadAction<number>) {
    // The index counts the rows on screen, which a history window can hold.
    const below = adoptWindow(state)
    const removed = [...state.messages.slice(action.payload), ...below]
    state.messages = state.messages.slice(0, action.payload)
    // An edit-and-resend or regenerate removed these prompts on purpose; ↑
    // must not offer them back as lost sends. Every record older than the
    // newest removed one goes too: the user has moved past those sends, so
    // none of them can be a lost newest prompt (and a rollback that restores
    // the removed rows must not bring an old lost prompt back ahead of them).
    const map = state.sendAttempts
    const key = state.activeSlot ? safeKey(state.activeSlot) : null
    const list = map && key ? map[key] : undefined
    if (map && key && list?.length) {
      const gone = new Set(removed.map(m => m.meta?.sendId).filter((id): id is string => typeof id === 'string' && !!id))
      let cut = -1
      for (let i = list.length - 1; i >= 0; i--) if (gone.has(list[i].sendId)) { cut = i; break }
      if (cut >= 0) map[key] = list.slice(cut + 1)
    }
  },
  replaceMessages(state: ChatState, action: PayloadAction<ChatMessage[]>) { state.messages = action.payload },
  /** Path B: seed a non-active slot's message history into the per-slot store
   *  (one-time hydrate on pane mount). Prepends the server history BEFORE any
   *  frames that already arrived live: applyNonActiveFrame seeds slotMessages
   *  via `??= []` on the first WS frame, so `cur` can be non-empty before this
   *  hydrate fetch resolves. A dedicated `slotHydrated` flag makes it fire
   *  exactly once, so a racing frame can't make us silently drop history.
   *
   *  One exception to "exactly once": a pane that mounts idle fetches a BOUNDED
   *  page, and the slot can start a turn before that page lands. The pane then
   *  refetches unbounded, and a flat one-shot would discard the wider result and
   *  strand the pane on 50 rows. So a bounded page may be superseded once by an
   *  unbounded one. The reverse is refused, and a superseded slot cannot upgrade
   *  again, so this cannot loop. A held window that says older rows exist but
   *  records no bounded page (a trim, park or warm wrote it) is superseded by an
   *  unbounded page the same way: the whole history replaces it, so the
   *  crewmate pane that refetches unbounded is not left on the trimmed window.
   *  No-op for the active slot (its mirror is already live). */
  hydrateSlotMessages(state: ChatState, action: PayloadAction<{ slot: string; messages: ChatMessage[]; queue?: unknown; hasMore?: boolean; bounded?: boolean; total?: number; running?: boolean; nextBefore?: number }>) {
    const { slot, messages: serverPage, queue, hasMore, bounded, total, running, nextBefore } = action.payload
    if (isUnsafeKey(slot)) return
    if (slot === state.activeSlot) return
    // A persisted row carrying a send's id proves that send was delivered.
    pruneDeliveredAttempts(state, slot, persistedSendIds(serverPage))
    const k = safeKey(slot)
    // The backend never stores `meta.pastes`, so re-collapse the page's sent pastes first.
    const messages = mergePreservedPastes(state.slotMessages[k] ?? [], serverPage)
    // Only retainer that can seed a BACKGROUND slot -- the others sit behind an
    // activeSlot guard. Accept paths only: a declined page is not evidence.
    if (state.slotHydrated?.[slot]) {
      // Keep the rows the bounded page never fetched: it was written as
      // [page, ...priorRows], so everything past its length is a live tail.
      const boundedLen = state.slotPaneBounded?.[k]
      if (bounded) return
      const prior = state.slotMessages[k] ?? []
      if (boundedLen === undefined) {
        // A held window with older rows behind it and no bounded page to
        // supersede: `boundSlotWindow` cut its head, or a park or warm wrote it.
        // A whole-history page covers every durable row the window holds, so it
        // takes the window's place. The rows it cannot carry (an unacked send, a
        // queued bubble) stay as the live tail, the window's reasoning is placed
        // by anchor, and a block the trim parked is seated once the page loads
        // its anchor again.
        if (state.slotPaneHasMore?.[k] !== true) return
        const tail = tailNotInPage(prior.filter(m => m.role !== 'thinking'), messages)
        const placed = mergePreservedThinking(prior, [...withoutFinalizedFold(messages, tail), ...tail], messages)
        const parked = (state.thinkingOrphans ??= {})
        const seated = reinsertThinkingOrphans(placed, parked[k] ?? [], !hasMore)
        parked[k] = seated.remaining
        writeSlotPage(state, slot, seated.list, hasMore, undefined, nextBefore)
        retainServerTotal(state, slot, total, running)
        return
      }
      // The wider page is a fresh server snapshot, so it can already carry rows
      // that tail holds -- a just-sent row persists before its send is acked.
      const tail = tailNotInPage(prior.slice(boundedLen), messages)
      // Reasoning is broadcast-only so the wider page never carries it back.
      // Scoped to the REPLACED region: `tail` already keeps the live tail's own.
      writeSlotPage(state, slot, mergePreservedThinking(prior.slice(0, boundedLen), [...withoutFinalizedFold(messages, tail), ...tail], messages), hasMore, undefined, nextBefore)
      retainServerTotal(state, slot, total, running)
      return
    }
    const cur = state.slotMessages[slot] ?? []
    if (!state.slotHydrated) state.slotHydrated = {}
    state.slotHydrated[k] = true
    const removedQueueIds = new Set(state.slotPaneRemovedQueueIds?.[k])
    delete state.slotPaneRemovedQueueIds?.[k]
    // Only a page write records a marker, so its presence means `cur` is a
    // loaded transcript, and prepending a bounded tail onto that reorders it.
    if (state.slotPaneHasMore?.[k] !== undefined) return
    // Seeded frames are NEWER rows appended after the page, so the page's
    // has-more still describes what precedes it; dropping it hid the marker.
    const queued = normalizeQueueEntries(queue).filter(q => !removedQueueIds.has(q.queueId))
    // A page read mid-turn ends in the reply as a `streaming` row folded up to
    // `seq`. When that reaches as far as the live chunks already applied here,
    // the live streaming row is a copy of it: the live row keeps its place
    // (reasoning sits above it) and takes the page's text, the page's row
    // goes, and the replay floor rises to the page, as in the other snapshot
    // readers.
    const pageSeq = running ? snapshotChunkSeq(messages) : undefined
    const pageGen = snapshotChunkGen(messages)
    const run = state.slotRun[k]
    const liveSeq = floorForGen(run?.lastChunkSeq, run?.lastChunkGen, pageGen)
    const pageRow = pageSeq !== undefined && (liveSeq === undefined || pageSeq >= liveSeq)
      ? messages.findLast(m => m.role === 'streaming')
      : undefined
    const tail = tailNotInPage(cur, messages)
    const liveRow = pageRow ? tail.findLast(m => m.role === 'streaming' && rowIdentities(m).length === 0) : undefined
    if (pageRow && liveRow) {
      liveRow.content = pageRow.content
      liveRow.rawText = pageRow.content
    }
    // A fold no live row stands in for can be an older read of a segment the
    // pane has since finalized (that segment rides in `tail`): it goes too.
    const page = liveRow ? messages.filter(m => m !== pageRow) : withoutFinalizedFold(messages, tail)
    const hydrated = hydrateQueuedBubbles([...page, ...tail], queued, true)
    writeSlotPage(state, slot, hydrated, hasMore, bounded ? page.length : undefined, nextBefore)
    retainServerTotal(state, slot, total, running)
    if (pageSeq !== undefined) {
      const r = (state.slotRun[k] ??= { state: 'idle' })
      r.lastChunkSeq = raiseChunkSeq(floorForGen(r.lastChunkSeq, r.lastChunkGen, pageGen), pageSeq)
      if (pageGen !== undefined) r.lastChunkGen = pageGen
    }
  },
  /** The last pane showing `slot` has unmounted, so `slotHydrated` no longer
   *  names a transcript a reader is looking at. Clearing it re-opens
   *  `boundSlotWindow` for the slot: a monitor pane opened once and then left
   *  in the background is bounded like any other background slot.
   *
   *  The page markers stay. They still describe the array (a trim moves them
   *  with the head it drops), and a remount's hydrate returns early on a
   *  defined marker, so the pane resumes from the held window and its cursor
   *  instead of stacking a newest-N page above older retained rows. */
  clearSlotHydrated(state: ChatState, action: PayloadAction<string>) {
    const slot = action.payload
    if (isUnsafeKey(slot)) return
    delete state.slotHydrated?.[safeKey(slot)]
  },
  /** A pane mounted `slot` again. When a page marker already describes the held
   *  array, the pane's hydrate would only record the flag and return, so it is
   *  recorded now, at mount. Waiting for the hydrate fetch would leave a window
   *  in which the slot is on screen yet unflagged, and a background `_done` in
   *  that window would trim the transcript the reader is looking at. An
   *  undescribed slot is left to the hydrate, which still has a page to place. */
  holdHydratedSlotPane(state: ChatState, action: PayloadAction<string>) {
    const slot = action.payload
    if (isUnsafeKey(slot) || slot === state.activeSlot) return
    const k = safeKey(slot)
    if (state.slotPaneHasMore?.[k] === undefined) return
    ;(state.slotHydrated ??= {})[k] = true
    delete state.slotPaneRemovedQueueIds?.[k]
  },
  sseChatMessageUpdate(state: ChatState, action: PayloadAction<{ slot: string; tool_call_id?: string; ts?: string; content?: string; meta?: Record<string, unknown> }>) {
    const { slot, tool_call_id: tcid, ts, content, meta } = action.payload
    if (!slot) return

    if (tcid) {
      const updateByTcid = (msgs: ChatMessage[]) => {
        for (let i = msgs.length - 1; i >= 0; i--) {
          const m = msgs[i]
          const mMeta = m.meta as Record<string, unknown> | undefined
          if (m.role === 'tool' && mMeta?.tool_call_id === tcid) {
            if (content !== undefined) m.content = content
            if (meta) m.meta = { ...(mMeta || {}), ...meta }
            break
          }
        }
      }
      if (slot === state.activeSlot) updateByTcid(state.messages)
      patchWindowRows(state, slot, m => m.role === 'tool' && m.meta?.tool_call_id === tcid, updateByTcid)
      const cached = state.slotMessages[slot]
      if (cached) updateByTcid(cached)
    } else if (ts) {
      const apply = (msgs: ChatMessage[]) => {
        const idx = msgs.findIndex(m => m.ts === ts)
        if (idx < 0) return
        const target = msgs[idx]
        if (meta) target.meta = { ...(target.meta || {}), ...meta }
        if (content !== undefined) target.content = content
      }
      if (slot === state.activeSlot) apply(state.messages)
      patchWindowRows(state, slot, m => m.ts === ts, apply)
      const cached = state.slotMessages[slot]
      if (cached) apply(cached)
    }
  },
  /** Patch an existing message, identified by `mid` when the server sends one and
   * by `ts` otherwise. Used by the `chat_message_update` server event to flip an
   * mcp_oauth banner from "needs auth" to "authenticated" after kiro-cli emits
   * server_initialized, and to retire a banner a newer request superseded.
   * Patches both the active messages array and the slotMessages cache so a slot
   * the user isn't currently viewing still shows the correct banner state on
   * switch-back.
   *
   * `ts` is NOT a row identity — two restored rows can carry the same one (see
   * `meta.mid`, which exists for exactly this reason) — so a ts-keyed lookup
   * resolves the first match and two patches for two colliding rows would both
   * land on one of them, leaving the other stale. `mid` is preferred where
   * present; `ts` stays as the fallback for legacy rows written before the id
   * existed and for callers that do not send one. */
  sseChatMessagePatchByTs(state: ChatState, action: PayloadAction<{ slot: string; ts: string; mid?: string; meta?: Record<string, unknown>; content?: string }>) {
    const { slot, ts, mid, meta, content } = action.payload
    if (!slot || (!ts && !mid)) return
    const apply = (msgs: ChatMessage[]) => {
      const idx = mid
        ? msgs.findIndex(m => m.meta?.mid === mid)
        : msgs.findIndex(m => m.ts === ts)
      // The reply a turn ended at may be one this page built from chunks, with no id yet. That
      // turn sends no other sign of its end while a queued message waits. It is the newest row
      // but for the ones that wait; any other row there is not the one that is named.
      const last = idx < 0 && meta?.turn_end === true ? msgs.findLastIndex(m => m.role !== 'queued' && !m.meta?.queuedEntryId) : -1
      const at = last >= 0 && (msgs[last].role === 'streaming' || msgs[last].role === 'assistant') && !msgs[last].meta?.mid ? last : idx
      if (at < 0) return
      const target = msgs[at]
      if (meta) target.meta = { ...(target.meta || {}), ...meta }
      if (content !== undefined) target.content = content
      // Client-only, never from the frame: a resource steer the turn left stays
      // drawn while its wake drains, until its `inject` row lands and the row is
      // superseded, so the row becomes that `inject` row as one element
      // (`resourceWakeLayoutId`) and its queue card is not drawn meanwhile
      // (`appendQueuedMessage`). A reload has no mark, so a requeued row whose
      // wake was then dropped stays hidden there.
      // shortcut: a wake that never drains leaves the row drawn until a reload; a
      // server-sent drop on the patch would end the wait without the mark.
      if (meta?.steerState === 'requeued' && target.role === 'nudge' && target.meta?.steer === true && isResourceSteerNudge(target)) {
        target.meta = { ...target.meta, awaitingInject: true }
      }
    }
    if (slot === state.activeSlot) apply(state.messages)
    patchWindowRows(state, slot, m => (mid ? m.meta?.mid === mid : m.ts === ts), apply)
    const cached = state.slotMessages[slot]
    if (cached) apply(cached)
  },
  /** Accumulate streamed model reasoning (`chat_thinking` WS event) into a
   *  content-bearing `thinking`-role message — ONE BLOCK PER REASONING BURST.
   *  A turn that reasons, calls a tool, then reasons again therefore renders
   *  two blocks, each above the step it explains. Scanning back to the turn
   *  boundary instead appends every later burst into the FIRST burst's block,
   *  so a multi-tool turn collapsed all of its reasoning under the opening one.
   *
   *  Placement is anchored on the turn's open `streaming` row, located
   *  directly rather than inferred from the array tail: a turn's visible text
   *  accumulates into ONE row that stays open across tool calls (the backend
   *  flushes each segment without broadcasting), and reasoning belongs ABOVE
   *  it, exactly as the `tool` branch inserts ahead of it. The tail is NOT the
   *  end of the turn — an approval row, a queued bubble, a stop event, an
   *  error card and a `file` card are all appended BELOW that open row, so
   *  measuring from `length` would drop the block beneath the answer it
   *  explains. With no open row (reasoning before any text) the block appends,
   *  which is also correct: it lands after whatever opened the turn.
   *
   *  A CONFIRMED steer is injected into the running turn, so reasoning after
   *  it continues the burst it interrupted; an unconfirmed (optimistic) steer
   *  is a raced real turn and does close the burst — see isTurnBoundaryUser.
   *
   *  A `tool` row BELOW that open text row means the rows are already out of
   *  emission order: the `tool` branch steps back over a trailing `streaming`
   *  row but not over an approval row, so an approval-gated call lands beneath
   *  the text. The tool is then the turn's latest step, so the burst that
   *  preceded it is closed and the new one belongs after it — appending is the
   *  only placement that satisfies both, and it is what stops a post-tool
   *  burst being concatenated into the pre-tool block.
   *
   *  A NON-active slot accumulates into `slotMessages[slot]`, the array a pane
   *  rendering that slot reads (a split-view or session-grid pane): those hosts never move `activeSlot`, and their
   *  answer text already streams there via the non-active chunk path, so
   *  reasoning must land beside it. A crewmate's chat still drops these rows
   *  at render time (`filterCrewmateChat`, #18238). */
  sseThinkingChunk(state: ChatState, action: PayloadAction<{ slot: string; content: string }>) {
    const { slot, content } = action.payload
    if (!slot || !content || isUnsafeKey(slot)) return
    const msgs = slot === state.activeSlot ? state.messages : (state.slotMessages[safeKey(slot)] ??= [])
    let at = msgs.length
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === 'streaming') { at = i; break }
    }
    for (let i = at; i < msgs.length; i++) {
      if (msgs[i].role === 'tool') { at = msgs.length; break }
    }
    // Extend the burst the model is still emitting: an out-of-band row (an
    // approval, a queued bubble) and a confirmed steer both interrupt it
    // without ending it, so look through them for the open block.
    let prev = at
    while (prev > 0) {
      const m = msgs[prev - 1]
      if (isOutOfBandRow(m) || (m.role === 'user' && !isTurnBoundaryUser(m))) { prev--; continue }
      break
    }
    const open = prev > 0 ? msgs[prev - 1] : undefined
    if (open?.role === 'thinking') { open.content += content; return }
    msgs.splice(at, 0, { role: 'thinking', content, cls: '', meta: { clientTs: mintMsgId() } })
  },
}
