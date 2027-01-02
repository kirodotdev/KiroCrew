/** The session list the gateway pushes: full `slots` frames with their side
 *  channels (yolo, channel trust, the folder tree and three process-local
 *  generations), and one-row `slot_patch` frames. */
import { useMemo, useRef } from 'react'
import type { QueryClient } from '@tanstack/react-query'
import { store, type AppDispatch } from '../../store'
import { sseSlots, sseSlotsPartial, sseSlotsRestoring, sseSlotListHolds, sseYolo, setChannelTrusted, sseSlotPatch, fetchSlots, readUnlistedMembers, omitsUnlistedMember, type SlotPatchFrame } from '../../store/dashboardSlice'
import { reconcileSubagentQueuedFromSlots, refreshSlot, warmSlotCache, wireTurnIdentity } from '../../store/chatSlice'
import { slotRowByKey } from '../../store/slotIndex'
import type { ChatSlot, ChatFolder } from '../../types'
import type { FrameData } from './frames'
import type { StreamBuffers } from './streamBuffers'
import { clearIdleRowRefreshes, idleRowReadTaken, recordIdleRowRefresh, settleIdleRowRefresh, type WireIdentity } from './idleRowRefresh'
import { clearBehindReads, readAfterReconnect, relayLandedRead, reReadPanesBehindServer, settleStatusOfIdleRows } from './paneResync'
import { CHAT_FOLDERS_WRITE_KEY } from '../../api/chatFoldersWrite'
import { observedPaneSlots } from '../../api/slotMessagesQuery'
import { autoBatched } from '../../lib/streamBatch'
import { noteAppSlotRows } from '../../utils/appSlotPush'
import { createSlotStorageSweep } from '../../utils/slotStorageSweep'
import { applyServerReads } from './serverReads'
import { resendKeptReads } from '../../lib/readOutbox'
import { resendSlotRead } from '../../lib/slotReadRelay'
import { awaitsShortList } from '../../store/dashboard/shortList'
import { badgeShortListWith, boundHeldList } from '../../store/shortList'

// A short list is badged as the socket's own lists are.
badgeShortListWith(applyServerReads)

export interface SlotListSync {
  /** A new connection: forget the last-seen generations and raw frame. */
  resetForConnection(): void
  onSlots(msg: FrameData, data: ChatSlot[], raw: string): void
  onSlotPatch(frame: SlotPatchFrame): void
  /** A `slots_diff` frame; `requestResync` asks the gateway for a full list. */
  onSlotsDiff(frame: SlotsDiffFrame, raw: string, requestResync: () => void): void
  dispose(): void
}

/** One changed row of a `slots_diff` frame: the whole row as the full list would carry it. */
export interface SlotsDiffRow {
  key: string
  row: ChatSlot
}

/** Payload of the `slots_diff` frame: what changed in the slot list since list
 *  `base`, the one this tab last received. Rebuilt from that list, it is the list
 *  a full `slots` frame numbered `seq` would have carried. */
export interface SlotsDiffFrame {
  base?: number
  seq?: number
  rows?: SlotsDiffRow[]
  removed?: string[]
  envelope?: Record<string, unknown>
  /** Rows the list gained at its end, in order (`slot_diff.2`). */
  added?: SlotsDiffRow[]
  /** Envelope fields that went away (`slot_diff.2`). */
  envelopeGone?: string[]
}

/** The last slot list the gateway sent this tab, as sent, and its sequence. */
export interface ServerSlotList {
  seq: number
  rows: ChatSlot[]
  envelope: FrameData
}

/** Rebuild the list `frame` describes from `held`, or `null` when it does not apply. */
export function applySlotsDiff(held: ServerSlotList, frame: SlotsDiffFrame): ChatSlot[] | null {
  if (typeof frame.seq !== 'number' || frame.base !== held.seq) return null
  const removed = new Set(frame.removed ?? [])
  const changed = new Map((frame.rows ?? []).map(row => [row.key, row.row]))
  const rows: ChatSlot[] = []
  for (const row of held.rows) {
    if (removed.has(row.key)) continue
    const next = changed.get(row.key)
    changed.delete(row.key)
    rows.push(next ?? row)
  }
  // A delta for a row the held list does not have means the two disagree.
  if (changed.size) return null
  if (!frame.added?.length) return rows
  // So does one that adds a row the list holds.
  const here = new Set(rows.map(row => row.key))
  if (frame.added.some(row => here.has(row.key))) return null
  return [...rows, ...frame.added.map(row => row.row)]
}

/** What a row says about its transcript: the row count and the last line. */
function rowActivity(row: ChatSlot): string {
  return [row.messages ?? '', row.last_message ?? ''].join('\u0000')
}

/** The `[done, total]` a restoring gateway puts on its list (total 0: no count), or
 *  null when the list names no restore. */
export function restoringCount(raw: unknown): [number, number] | null {
  if (!Array.isArray(raw)) return null
  const [done, total] = raw as unknown[]
  return typeof done === 'number' && typeof total === 'number' && done >= 0 && total >= 0 ? [done, total] : null
}

/** Tell AppHost apps (`useAppEvents('slots')`) the session list changed.
 *  No payload: an app re-reads through its own scoped API client, so the
 *  owner's full slot list never crosses into app code. */
function notifyAppsSlotsChanged(): void {
  window.dispatchEvent(new CustomEvent('mc:app:slots', { detail: null }))
}

export function useSlotListSync(
  dispatch: AppDispatch,
  queryClient: QueryClient,
  buffers: StreamBuffers,
): SlotListSync {
  const lastGitlabHostsGenRef = useRef<number | null>(null)
  const lastFoldersGenRef = useRef<number | null>(null)
  const lastTagsGenRef = useRef<number | null>(null)
  const lastGovernanceGenRef = useRef<number | null>(null)
  const lastSlotsRawRef = useRef<string | null>(null)
  const lastSlotsArrayRef = useRef<ChatSlot[] | null>(null)
  const serverListRef = useRef<ServerSlotList | null>(null)
  // True from a `slots_resync` request until the numbered list answering it
  // arrives; the deltas in between cannot apply and must not ask again.
  const resyncPendingRef = useRef(false)
  // True once this connection has applied a list. The first list warms every
  // observed non-active pane once; later lists warm only on a turn end.
  const listSeenRef = useRef(false)
  // True once any connection of this page has: the first list after that is a reconnect's.
  const hadListRef = useRef(false)

  return useMemo<SlotListSync>(() => {
    const sweepSlotStorage = createSlotStorageSweep()
    // Warm an on-screen pane that is not the active slot. A failed warm drops
    // the idle-row record, so a `_done` that follows warms as before; when that
    // `_done` came first and skipped its read for this warm, read again (#39620).
    const warmOtherPane = (slot: string, identity: WireIdentity | null = null): void => {
      void dispatch(warmSlotCache(slot)).then((result) => {
        const failed = warmSlotCache.rejected.match(result)
        if (!identity) { if (failed) recordIdleRowRefresh(slot, null); return }
        if (settleIdleRowRefresh(slot, identity, failed)) void dispatch(warmSlotCache(slot))
      })
    }
    // The same rule for the active slot's completion refresh: a failed read
    // drops the record, so a `_done` that follows refreshes as before, and a
    // `_done` that already skipped its refresh for this read gets one again.
    // A read that lands with no `_done` taken for its turn relays the read
    // that `_done` would have relayed.
    const refreshActiveForIdleRow = (slot: string, identity: WireIdentity | null): void => {
      void dispatch(refreshSlot(slot)).then((result) => {
        const failed = refreshSlot.rejected.match(result)
        if (!identity) { if (failed) recordIdleRowRefresh(slot, null); return }
        const doneRelayed = idleRowReadTaken(slot, identity)
        if (settleIdleRowRefresh(slot, identity, failed)) void dispatch(refreshSlot(slot))
        else if (!doneRelayed && refreshSlot.fulfilled.match(result) && result.payload !== null) relayLandedRead(slot)
      })
    }
    let stopConfigWait = (): void => {}
    const runServerReads = (rows: readonly ChatSlot[]): void => {
      stopConfigWait()
      if (applyServerReads(rows, { dispatch, queryClient })) return
      // Held app badges get one more pass, on the current rows, once the config first loads.
      stopConfigWait = queryClient.getQueryCache().subscribe(() => {
        if (queryClient.getQueryData(['kirocrewConfig']) !== undefined) runServerReads(store.getState().dashboard.slots)
      })
    }
    const resetForConnection = (): void => {
      // Forget the last-seen allowlist generation: it is process-local to the
      // gateway, so after a restart an equal number can mean a different
      // allowlist. Clearing it makes the next generation frame refetch.
      lastGitlabHostsGenRef.current = null
      // Same process-local reasoning for the folder-tree generation.
      lastFoldersGenRef.current = null
      // …and for the tag-vocabulary / board-column generation.
      lastTagsGenRef.current = null
      // …and for the governance-ceiling generation.
      lastGovernanceGenRef.current = null
      // Forget the last raw slots frame too, so a reconnect whose first frame
      // repeats the last one before it cannot swallow that first frame.
      lastSlotsRawRef.current = null
      // The diff base belongs to the old socket.
      serverListRef.current = null
      resyncPendingRef.current = false
      listSeenRef.current = false
      // A `_done` the old socket never delivered will not arrive on this one.
      clearIdleRowRefreshes()
      clearBehindReads()
      resendKeptReads(resendSlotRead)
    }
    const onSlots = (msg: FrameData, data: ChatSlot[], raw: string): void => {
      // A numbered list is the base the next `slots_diff` is built on. Reducers
      // never mutate a frame's rows, so the base holds them as sent.
      if (typeof msg.slotsSeq === 'number' && Array.isArray(data)) {
        serverListRef.current = { seq: msg.slotsSeq, rows: data, envelope: msg }
        resyncPendingRef.current = false
      } else {
        serverListRef.current = null
      }
      // The queued-depth reconcile rides this frame only, never `fetchSlots`: a
      // pushed frame is ordered with the `subagent_queued` frames on this one
      // socket, while a GET answer can land after a newer frame and undo it.
      // It runs ahead of the repeat check below: a push identical to the last
      // one still corrects a count a `subagent_queued` frame moved in between,
      // which is the very case the reconcile exists for.
      //
      // Every side dispatch of this frame is `autoBatched`: its reducer runs
      // now, but subscribers hear of it with the `sseSlots` notification below,
      // which is untagged and so flushes the held ones. A frame that stops at
      // the repeat check notifies once, on the next animation frame, instead of
      // once per dispatch; each notification re-runs every mounted selector.
      if (Array.isArray(data)) dispatch(autoBatched(reconcileSubagentQueuedFromSlots(data)))
      // The gateway labels the lists it pushes while a restart is still
      // restoring sessions; `reconcileSlots` must not drain unread entries
      // against one of those. Set before the list is applied so the frame's
      // own reconcile reads it, and before the repeat check: a frame that
      // flips the label differs in `raw`, but the hold must also be re-read
      // from a frame this socket repeats. Absent on an older gateway, which
      // means complete and keeps the base behaviour.
      dispatch(autoBatched(sseSlotListHolds({
        heldKeys: Array.isArray(msg.slotsHeldKeys)
          ? msg.slotsHeldKeys.filter((key: unknown): key is string => typeof key === 'string')
          : [],
        holdChannels: msg.slotsHoldChannels === true,
      })))
      dispatch(autoBatched(sseSlotsPartial(msg.slotsPartial === true)))
      dispatch(autoBatched(sseSlotsRestoring(restoringCount(msg.slotsRestoring))))
      // An identical repeat carries identical values for every arm below, but
      // only while no other writer (fetchSlots) has since replaced the list.
      // Current history replies carry turn identity and cannot restore busy
      // for this ended turn. Keep the bypass for an identity-less older
      // reply, whose pre-existing behavior still relies on the next repeated
      // idle frame to heal it; a pending local send remains protected.
      const chat = store.getState().chat
      const activeKey = chat.activeSlot
      const activeSlotEnded = !!activeKey && Array.isArray(data)
        && data.some(s => s.key === activeKey && s.running === false)
      const mustResettleActiveSlot = activeSlotEnded
        && (chat.slotState !== 'idle' || chat.slotRunning)
        && chat.pendingTurnSlot !== activeKey
      // A repeat that still omits a kept session must reach `sseSlots`, which
      // enforces its time cap and re-asks for a read a failed GET left open.
      const dashboard = store.getState().dashboard
      if (raw === lastSlotsRawRef.current
          && dashboard.slots === lastSlotsArrayRef.current
          && !mustResettleActiveSlot
          && !omitsUnlistedMember(dashboard, data)) {
        // A failed pane read must retry even when the list has not changed.
        // Per-row records suppress reads that already succeeded or are pending.
        const otherPanes = Array.isArray(data)
          ? observedPaneSlots(queryClient).filter(slot => slot !== activeKey)
          : []
        const openPanes = activeKey ? [activeKey, ...otherPanes] : otherPanes
        if (Array.isArray(data)) reReadPanesBehindServer(dispatch, openPanes, data, new Set<string>())
        return
      }
      lastSlotsRawRef.current = raw
      // The common server path clears a task and pushes its idle slots row
      // before broadcasting chat_done; leading/trailing coalescing can also
      // make either frame observable first. In both orders, text already
      // received for any slot this frame settles must land before settlement.
      // Otherwise a still-buffered tail would be dispatched afterwards and
      // open a second, stranded streaming row.
      if (Array.isArray(data)
          && data.some(s => s.running === false && buffers.hasPendingChunks(s.key))) {
        buffers.flushChunks()
      }
      // Query keys this frame has made stale; flushed once at the end.
      const staleKeys = new Set<
        'chat-folders' | 'dashboardConfig' | 'chat-tags' | 'tag-columns' | 'decisionsProvider' | 'decisionsConsent'
      >()
      const beforeSettle = store.getState().chat
      // Ahead of `sseSlots` so its notification covers them too. Neither
      // reducer reads the slot list, nor does `sseSlots` read either flag.
      if (msg.yolo !== undefined) dispatch(autoBatched(sseYolo(msg.yolo)))
      if (msg.channelTrusted !== undefined) dispatch(autoBatched(setChannelTrusted(msg.channelTrusted)))
      const snapshotSeenBefore = beforeSettle.slotsSnapshotSeen === true
      // Rows this tab held for the other on-screen panes, read before the frame
      // replaces them (see the member-pane warm below).
      const firstList = Array.isArray(data) && !listSeenRef.current
      const otherPanes = Array.isArray(data)
        ? observedPaneSlots(queryClient).filter(slot => slot !== activeKey)
        : []
      const prevPaneRows = new Map(otherPanes.map(slot =>
        [slot, store.getState().dashboard.slots.find(s => s.key === slot)] as const))
      // Held depth per open pane, read before the frame replaces the rows: a
      // change means an entry's held verdict moved (the startup drain released
      // its acceptance, say), and the per-entry flag rides only the queue a
      // slot read returns.
      const openPanes = activeKey ? [activeKey, ...otherPanes] : otherPanes
      const prevHeldDepth = new Map(openPanes.map(slot =>
        [slot, store.getState().dashboard.slots.find(s => s.key === slot)?.queue_held_depth ?? 0] as const))
      dispatch(sseSlots(data))
      boundHeldList(dispatch)
      lastSlotsArrayRef.current = store.getState().dashboard.slots
      runServerReads(lastSlotsArrayRef.current)
      // localStorage is a side effect, so the orphan sweep runs here, after the
      // reducers have applied this frame's hold fields and rows.
      if (Array.isArray(data)) {
        const { chat: applied, dashboard: list } = store.getState()
        try {
          sweepSlotStorage({
            rows: data,
            keptKeys: list.slots.map(slot => slot.key),
            activeSlot: applied.activeSlot,
            hold: {
              partial: applied.slotListPartial,
              heldKeys: applied.slotListHeldKeys ?? [],
              holdChannels: applied.slotListHoldChannels,
            },
            snapshotSeenBefore,
          })
        } catch { /* best-effort: storage may be unavailable */ }
      }
      // The frame may predate a create or fork this tab just made; if the
      // reducer kept that session, one list read settles it.
      dispatch(readUnlistedMembers())
      // When this frame idled the active pane (`settleEndedActiveTurn`), it
      // ended the turn without a `_done`. `_done` leaves the pane idle AND
      // re-hydrated: its refresh recovers frames the socket lost. So this end
      // dispatches the same refresh, and the `_done` that usually follows for
      // the same turn skips its own (`takeIdleRowRefresh`): one refresh per
      // turn end. The state is read on both sides of the dispatch because
      // `mustResettleActiveSlot` misses two such ends: text the flush above
      // just landed, and a pending send this row itself ends.
      const afterSettle = store.getState().chat
      const endedIdentity = activeSlotEnded && activeKey
        ? wireTurnIdentity(data.find(s => s.key === activeKey) ?? {})
        : null
      // An idle pane can miss a whole server-started turn (run, rows and `_done`
      // all lost); the row then names a newer ended turn of the same generation.
      const knownEnded = activeKey && Object.prototype.hasOwnProperty.call(beforeSettle.endedTurn ?? {}, activeKey)
        ? beforeSettle.endedTurn[activeKey]
        : undefined
      const missedWholeTurn = !!endedIdentity && !!knownEnded
        && knownEnded.gen === endedIdentity.gen && endedIdentity.turn > knownEnded.turn
      let refreshedActive = false
      // The panes this frame re-read, so the behind-the-server check below
      // does not read one of them twice.
      const readThisFrame = new Set<string>()
      const warmPane = (slot: string, identity: WireIdentity | null = null): void => {
        readThisFrame.add(slot)
        warmOtherPane(slot, identity)
      }
      if (activeSlotEnded && activeKey && afterSettle.activeSlot === activeKey
          && (beforeSettle.slotState !== 'idle' || beforeSettle.slotRunning || missedWholeTurn)
          && afterSettle.slotState === 'idle' && !afterSettle.slotRunning) {
        recordIdleRowRefresh(activeKey, endedIdentity)
        refreshActiveForIdleRow(activeKey, endedIdentity)
        refreshedActive = true
      }
      // The active pane's held depth moved (an entry's held verdict changed,
      // which only a slot read carries) and no refresh above re-read it. Other
      // panes are warmed by the turn-end loop below, once per frame.
      const activeRow = Array.isArray(data) && activeKey ? data.find(s => s.key === activeKey) : undefined
      if (activeRow && !refreshedActive && (activeRow.queue_held_depth ?? 0) !== prevHeldDepth.get(activeKey!)) {
        void dispatch(refreshSlot(activeKey!)).then((result) => {
          if (refreshSlot.fulfilled.match(result) && result.payload !== null) relayLandedRead(activeKey!)
        })
      }
      // Seed the ['chat-folders'] query cache from the folder tree carried
      // on this frame so the sidebar groups sessions correctly on the FIRST
      // paint. Sessions arrive on this WS frame the instant the socket
      // connects; the folders otherwise come only from a separate HTTP GET,
      // so without this the sidebar renders every session ungrouped (Unfiled)
      // until that GET resolves, then visibly re-shuffles them into folders.
      //
      // Seed ONLY when the cache has no folder data yet (first paint). Two
      // reasons this must not run on later frames, both from the shipped
      // staleTime: Infinity on this query:
      //   1. A `slots` frame fires on routine session activity, so a frame
      //      landing inside an in-flight folder mutation's optimistic window
      //      (collapse / reorder / rename / move) would overwrite the
      //      optimistic cache value with backend state via a direct
      //      setQueryData — which the mutation's cancelQueries cannot cancel
      //      — snapping the folder back to its pre-action state until
      //      onSettled refetches.
      //   2. The WS payload omits per-folder `history_count` (the backend
      //      computes it via a synchronous session scan that must not run on
      //      this hot path). Seeding count-less data marks the query fresh,
      //      so a mount-time query would skip GET /api/chat/folders and the
      //      counts (the "hide when empty" filter's input) would never load.
      // So seed the tree once, then invalidate to let the HTTP GET backfill
      // counts; after the cache is populated, live frames leave it alone and
      // folder create/rename/move propagate through their own mutation +
      // invalidate path as before.
      //
      // Guard on `existing === undefined` (cache NEVER populated), NOT on
      // `!existing || length === 0`: a user with genuinely zero folders has
      // the HTTP GET cache the empty array `[]`, and `[].length === 0` would
      // then re-match on EVERY subsequent slots frame — re-seeding `[]` and
      // re-invalidating in a loop, hammering the session-scanning
      // GET /api/chat/folders. `undefined` fires exactly once, on first paint.
      if (Array.isArray(msg.folders)) {
        const existing = queryClient.getQueryData<ChatFolder[]>(['chat-folders'])
        if (existing === undefined) {
          queryClient.setQueryData<ChatFolder[]>(['chat-folders'], msg.folders as ChatFolder[])
          // Backfill history_count (omitted from the WS payload) — the seed
          // marked the query fresh, so nudge the real GET to run.
          staleKeys.add('chat-folders')
        }
      }
      // Refetch the folder tree when the STORE changed, for every source of
      // change — an agent, another tab, another device — not just this tab's
      // own mutation. The seed above deliberately fires once, so without
      // this a folder created anywhere else stays invisible until a reload:
      // ['chat-folders'] carries the app-wide staleTime: Infinity, and the
      // sessions do arrive (their folder_id points at a folder this tab has
      // never heard of, so they render as Unfiled and the folder looks like
      // it was never created).
      //
      // invalidate, never setQueryData: a refetch is what brings back the
      // `history_count` the WS payload omits, and the generation only moves
      // on a real store write, so the value a refetch resolves to already
      // includes the mutation whose optimistic window it might land in.
      //
      // Same process-local trap as gitlabHostsGeneration below: the counter
      // resets with the gateway, so a restart can hand back a number equal
      // to the one this client last saw over a different tree. The first
      // generation frame of each connection is therefore "unknown, refetch",
      // and comparison only happens within one connection.
      if (typeof msg.foldersGeneration === 'number') {
        const prevFoldersGen = lastFoldersGenRef.current
        lastFoldersGenRef.current = msg.foldersGeneration
        if (prevFoldersGen === null || prevFoldersGen !== msg.foldersGeneration) {
          staleKeys.add('chat-folders')
        }
      }
      // The tag vocabulary and the board columns have the same problem as the
      // folder tree: `['chat-tags']` / `['tag-columns']` never go stale on their
      // own, so a write an agent made through the dashboard MCP tools stayed
      // invisible until a reload. One generation covers both stores;
      // same first-frame-of-a-connection rule as the folder generation above.
      if (typeof msg.tagsGeneration === 'number') {
        const prevTagsGen = lastTagsGenRef.current
        lastTagsGenRef.current = msg.tagsGeneration
        if (prevTagsGen === null || prevTagsGen !== msg.tagsGeneration) {
          staleKeys.add('chat-tags')
          staleKeys.add('tag-columns')
        }
      }
      // Refresh the cached GitLab-hosts allowlist when it may have changed.
      // The generation is PROCESS-local, so a gateway restart can hand out a
      // number equal to the one this client last saw even though the
      // allowlist on disk changed. Treat the first generation frame of each
      // connection as "unknown, refetch" and only compare within a
      // connection — one extra fetch per connect, never a stale allowlist.
      if (typeof msg.gitlabHostsGeneration === 'number') {
        const prevGen = lastGitlabHostsGenRef.current
        lastGitlabHostsGenRef.current = msg.gitlabHostsGeneration
        if (prevGen === null || prevGen !== msg.gitlabHostsGeneration) {
          staleKeys.add('dashboardConfig')
        }
      }
      // Same contract for the governance ceiling: a centrally pushed policy
      // swaps it mid-session and bumps this generation, and the config
      // endpoint derives `social_share_enabled` from that ceiling. Without
      // this the cached answer would keep offering the Share entry for the
      // rest of its stale window after the fleet withdrew it. The decision-model
      // picker and the Decisions card read the same ceiling through their own
      // answers (`provider_permitted` on the provider read, `permits` on the
      // consent read), so a model the administrator just allowed or refused is
      // read again too rather than kept for the provider read's unbounded window.
      if (typeof msg.governanceGeneration === 'number') {
        const prevGovGen = lastGovernanceGenRef.current
        lastGovernanceGenRef.current = msg.governanceGeneration
        if (prevGovGen === null || prevGovGen !== msg.governanceGeneration) {
          staleKeys.add('dashboardConfig')
          staleKeys.add('decisionsProvider')
          staleKeys.add('decisionsConsent')
        }
      }
      // One invalidation per key per frame. Several arms above can each
      // ask for the same key on one frame (the first frame of a connection
      // trips both generation arms, and the folder seed plus its generation),
      // and every invalidate cancels the refetch the previous one started
      // and issues another, so separate calls put two identical GETs on the
      // wire where one answers them all.
      //
      // A folder refetch is deferred while an optimistic folder write is
      // pending: its reply would be serialized before that write lands and
      // would snap the folder back (see CHAT_FOLDERS_WRITE_KEY). The write's
      // own settle refetches, and by then the store holds both the write and
      // whatever change moved the generation, so nothing is lost by waiting.
      if (staleKeys.has('chat-folders') && queryClient.isMutating({ mutationKey: CHAT_FOLDERS_WRITE_KEY }) > 0) {
        staleKeys.delete('chat-folders')
      }
      for (const key of staleKeys) queryClient.invalidateQueries({ queryKey: [key] })
      // An on-screen pane that is not the active slot (a split member, a Crew
      // Members thread) is otherwise re-read only by its turn's `_done`
      // (`turnCompletion`), so a lost `_done` left it without the turn. Warm it
      // from the idle row that ends a turn this tab has not seen end: the row
      // was running before this frame, or its activity moved. A `_done` that
      // already ended the same turn wrote `endedTurn` first and needs nothing
      // more; a `_done` that follows skips its own warm (`takeIdleRowRefresh`).
      for (const slot of otherPanes) {
        // The first list of a connection is the first point this socket is
        // known to be registered, so it warms every such pane once: a turn
        // that ended between the pane's hydrate read and registration sent its
        // `_done` to no socket of this tab, and no row diff can see that.
        if (firstList && hadListRef.current) {
          readThisFrame.add(slot)
          void readAfterReconnect(dispatch, queryClient, slot).then(result => { if ('error' in result) recordIdleRowRefresh(slot, null) })
          continue
        }
        if (firstList) { warmPane(slot); continue }
        const row = data.find(s => s.key === slot)
        const prev = prevPaneRows.get(slot)
        // A moved held depth means an entry's held verdict changed, which only
        // a slot read carries; it warms the pane whether or not a turn ended.
        const heldMoved = !!row && (row.queue_held_depth ?? 0) !== prevHeldDepth.get(slot)
        const identity = row ? wireTurnIdentity(row) : null
        if (!row || !prev || row.running !== false || !identity) { if (heldMoved) warmPane(slot); continue }
        // A turn ended here if the row was running, its activity moved, or it
        // names a newer turn than the row before it: a regenerated reply can
        // keep the same row count and preview.
        const prevIdentity = wireTurnIdentity(prev)
        const newerTurn = !!prevIdentity && (prevIdentity.gen !== identity.gen || prevIdentity.turn !== identity.turn)
        const ended = beforeSettle.endedTurn?.[slot]
        if ((!prev.running && !newerTurn && rowActivity(prev) === rowActivity(row))
            || (ended && ended.gen === identity.gen && ended.turn === identity.turn)) {
          if (heldMoved) warmPane(slot)
          continue
        }
        recordIdleRowRefresh(slot, identity)
        warmPane(slot, identity)
      }
      if (Array.isArray(data)) {
        // A turn whose `_done` this tab never got leaves its live status
        // where the last frame put it; the idle row stands in for that reset.
        settleStatusOfIdleRows(dispatch, data)
        // A pane whose transcript ends on an interruption the gateway's idle
        // row does not report missed the rows that answered it: read it again.
        if (refreshedActive && activeKey) readThisFrame.add(activeKey)
        reReadPanesBehindServer(dispatch, openPanes, data, readThisFrame)
        listSeenRef.current = true
        hadListRef.current = true
      }
      // App embeds re-read a watched slot whose row moved (utils/appSlotPush.ts).
      noteAppSlotRows(data)
      notifyAppsSlotsChanged()
    }
    const onSlotsDiff = (frame: SlotsDiffFrame, raw: string, requestResync: () => void): void => {
      // A resync is outstanding: every delta before its numbered list is moot.
      if (resyncPendingRef.current) return
      const held = serverListRef.current
      const rows = held ? applySlotsDiff(held, frame) : null
      if (!held || !rows) {
        // Not built on the list this tab holds: drop it and ask, once, for the whole list.
        serverListRef.current = null
        resyncPendingRef.current = true
        requestResync()
        return
      }
      const envelope = frame.envelope ?? {}
      const unchanged = !frame.rows?.length && !frame.removed?.length && !Object.keys(envelope).length
        && !frame.added?.length && !frame.envelopeGone?.length
      const kept = { ...held.envelope }
      for (const field of frame.envelopeGone ?? []) delete kept[field]
      // The list goes through the full-frame handler, as the full frame would.
      // An empty delta is that frame's repeat, so it carries the repeat's raw text.
      onSlots(
        { ...kept, ...envelope, data: rows, slotsSeq: frame.seq },
        rows,
        unchanged ? (lastSlotsRawRef.current ?? raw) : raw,
      )
    }
    const onSlotPatch = (frame: SlotPatchFrame): void => {
      const dashboard = store.getState().dashboard
      const removed = new Set(frame.removed ?? [])
      for (const slot of removed) queryClient.resetQueries({ queryKey: ['dashboard-card', slot] })
      const hasUnknownRow = (frame.slots ?? []).some(row =>
        typeof row?.key === 'string'
        && !removed.has(row.key)
        && !Object.prototype.hasOwnProperty.call(dashboard.closingSlots ?? {}, row.key)
        && !slotRowByKey(dashboard.slots, row.key))
      // A stale list can remove a newly created row; its later patch cannot
      // restore that row, so the authoritative list repairs the omission. Not while the
      // list is still kept back for the short one, which has the row.
      if (hasUnknownRow && !awaitsShortList(dashboard)) dispatch(fetchSlots())
      // A sub-agent patch row carries `subagents_queued` and is ordered with the
      // `subagent_queued` frames on this socket, so it heals a missed depth frame
      // exactly as a full `slots` push does (see onSlots). A metadata patch (pin,
      // rename, folder, lineage) carries no depth and dispatches nothing.
      const patchRows = frame.slots ?? []
      if (patchRows.some(row => row && 'subagents_queued' in row)) {
        dispatch(reconcileSubagentQueuedFromSlots(patchRows))
      }
      dispatch(sseSlotPatch(frame))
      noteAppSlotRows(frame.slots)
      notifyAppsSlotsChanged()
    }
    return { resetForConnection, onSlots, onSlotPatch, onSlotsDiff, dispose: () => stopConfigWait() }
  }, [buffers, dispatch, queryClient])
}
