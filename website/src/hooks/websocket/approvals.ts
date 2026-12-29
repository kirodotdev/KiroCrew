/** Coordinator-registry approvals as the socket sees them.
 *
 *  Every approval here is handled as the request its target names
 *  (types/approvalTarget), never by its id: the coordinator's id is the
 *  caller's and recurs, and a chat runner's request id can collide with it.
 *  This module owns the targets of the coordinator approvals this tab shows,
 *  their retirement (from `approval_resolved`, or as stale when the authority
 *  no longer lists them), the attention and feed half of a live `approval`
 *  frame, and the snapshot rules the boot and reconnect reconcile applies.
 *  The permission row an approval injects into its owning chat is
 *  synthesized by `useWebSocket` beside the frame routing. */
import { useMemo, useRef } from 'react'
import type { QueryClient } from '@tanstack/react-query'
import { store, type AppDispatch } from '../../store'
import { markSlotUnread } from '../../store/dashboardSlice'
import { addNotification, endApprovalRow, isLocalApprovalRow, liveApprovalRows, approvalDecideTarget } from '../../store/notificationsSlice'
import { resolveApprovalRow, resolveNativeApprovalRows, sseActivityEvent, sseSubagentSpawn, sseSubagentDone, markSubagentApprovalGone, reconcileGoneSubagent } from '../../store/chatSlice'
import { dispatchMcNotification, dispatchLiveNotification, APPROVAL_KIND } from '../notificationEvent'
import { loadUnreadOnAttention } from '../unreadOnAttention'
import { approvalContextLine, approvalNotificationBody } from '../../lib/approvalNotificationBody'
import { i18nT } from '../../i18n/t'
import { api } from '../../api/client'
import { closeNativeNotifications } from '../../lib/nativeNotify'
import type { ApprovalTarget, ChatMessage, CoordinatorApprovalTarget, Notification } from '../../types'
import {
  approvalBannerKey, approvalTargetKey, coordinatorTarget, nativeTarget, permissionRowTarget, sameApprovalTarget,
} from '../../types/approvalTarget'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { attendArrival, crewWorkerRoot, isSlotOnScreen } from './attention'
import { recordInBoundedLog, resolvedSince } from './retiredIds'
import { spawnHoldReason, spawnPromptLabel } from '../../utils/spawnApprovalText'
import { showInvisible } from '../../utils/invisibleText'
import type { FrameData } from './frames'

type AuthorityApproval = Awaited<ReturnType<typeof api.approvals>>[number]

/** Where a crew member's approval note points: its live conductor (`slot`), whose
 *  approval card decides it, titled with the crew member's name. Undefined for
 *  any other slot, whose note keeps its own slot and the tool line. */
function crewApprovalTarget(slot: string): { slot: string; crew_member: string; title: string } | undefined {
  const root = crewWorkerRoot(slot)
  if (!root) return undefined
  const member = store.getState().dashboard.slots.find(s => s.key === slot)
  const name = member ? sessionDisplayTitle(member) : slot
  return { slot: root, crew_member: slot, title: i18nT('components.crewMode.approval_title', { name }) }
}

/** What a note's title names: the prompt, without a spawn approval's reason
 *  (`spawnPromptLabel`), which the note's body carries, with hidden characters
 *  as their code (`showInvisible`), as in the body. */
function promptLabel(id: unknown, tool: unknown): string {
  return typeof tool === 'string' ? showInvisible(spawnPromptLabel(id, tool)) : ''
}

/** A spawn approval's reason for its note, when it carries one (`spawnHoldReason`). */
function withReason(id: unknown, tool: unknown): { approval_reason?: string } {
  const reason = spawnHoldReason(id, typeof tool === 'string' ? tool : '')
  return reason ? { approval_reason: reason } : {}
}

export interface ApprovalRegistry {
  /** Reconcile against `GET /api/approvals`, the authority on which requests
   *  are still pending. Every coordinator request this tab shows (a feed row,
   *  a chat row, or one it tracks) that the answer does not list is retired as
   *  stale, unless a live frame raised it while the read was in flight. Rows
   *  that name no request at all are retired too: nothing can decide them.
   *  Each listed request this tab lacks (no chat row bound to it in its slot)
   *  is adopted: its feed note is added unless the feed holds one, and
   *  `writeRow` writes its transcript row. When reconciles overlap, only the
   *  newest one started applies its answer; an older one resolves without
   *  effect. Rejects when the read does; the caller swallows. */
  reconcilePending(writeRow: (approval: AuthorityApproval, slot: string, target: CoordinatorApprovalTarget) => void): Promise<void>
  /** A live `approval` frame's attention and feed half. Returns the owning
   *  slot ('' when the approval has none) and the request's target, null
   *  when the frame names no request. */
  onApprovalFrame(data: FrameData, reconnecting: boolean): { slot: string; target: CoordinatorApprovalTarget | null }
  onApprovalResolved(data: FrameData): void
}

/** The permission rows a slot holds, wherever the store keeps them. */
function slotRows(slot: string): ChatMessage[] {
  const chat = store.getState().chat
  if (!slot) return []
  if (slot === chat.activeSlot) return chat.messages
  return Object.hasOwn(chat.slotMessages, slot) ? chat.slotMessages[slot] ?? [] : []
}

/** Every coordinator request a pending chat row names, across loaded slots. */
function pendingChatTargets(): CoordinatorApprovalTarget[] {
  const chat = store.getState().chat
  const out: CoordinatorApprovalTarget[] = []
  const scan = (slot: string, rows: ChatMessage[]) => {
    for (const m of rows) {
      if (m.role !== 'permission' || m.meta?.resolved) continue
      const t = permissionRowTarget(m.meta, slot)
      if (t?.origin === 'coordinator') out.push(t)
    }
  }
  if (chat.activeSlot) scan(chat.activeSlot, chat.messages)
  for (const slot of Object.keys(chat.slotMessages)) {
    if (slot !== chat.activeSlot) scan(slot, chat.slotMessages[slot] ?? [])
  }
  return out
}

export function useApprovalRegistry(dispatch: AppDispatch, queryClient: QueryClient): ApprovalRegistry {
  // The coordinator requests this tab shows, by target key. A decided frame
  // names no slot, so this is where the owning slot is found again.
  const targetsRef = useRef<Map<string, CoordinatorApprovalTarget>>(new Map())
  // Targets retired, and targets raised, by live frames, keyed by monotonic
  // sequence. A reconcile consults both from its watermark on: an authority
  // answer cannot revive a request retired while it was in flight, nor
  // retire one raised after it was taken.
  const retiredRef = useRef<Map<string, number>>(new Map())
  const raisedRef = useRef<Map<string, number>>(new Map())
  // The ids those raised targets carry, on the same sequence. The id recurs:
  // a listing read before a live frame raised a request under it can name
  // the earlier request the frame's one replaced on the server.
  const raisedIdsRef = useRef<Map<string, number>>(new Map())
  const seqRef = useRef(0)
  // The generation of the newest reconcile started. Reconnects can overlap,
  // and their reads can answer out of order: only the newest read's answer is
  // applied, so an older one cannot retire a request a newer one adopted.
  const reconcileGenRef = useRef(0)

  return useMemo<ApprovalRegistry>(() => {
    /** Side effects a settled request has beyond its own rows: the activity
     *  log entry and a spawn card. Keyed by the target, in the slot that
     *  raised it; guessing activeSlot writes into an unrelated conversation. */
    const settleActivity = (target: ApprovalTarget, approved: boolean, decision?: string) => {
      const slot = target.slot
      if (!slot) return
      const id = target.id
      // A stale retirement carries no outcome: the approval may have been
      // answered either way where this client could not see it (another window,
      // a channel, or auto-approve). An explicit expiry is known to be denied,
      // but keeps the stale chat vocabulary while terminating a spawn card.
      const outcomeKnown = decision !== 'stale'
      const resolvedType = id.startsWith('spawn:') ? 'spawn' : 'chat'
      const chatState = store.getState().chat
      const log = slot === chatState.activeSlot
        ? chatState.toolLog
        : chatState.slotActivity[slot]?.toolLog ?? []
      const hasMatchingApproval = log.some(e => e.type === 'approval' && sameApprovalTarget(e.approval_target, target))
      if (hasMatchingApproval || resolvedType === 'spawn') {
        dispatch(sseActivityEvent({
          slot,
          kind: 'approval_resolved',
          text: '',
          approval_id: id,
          approval_type: resolvedType,
          approval_target: target,
        }))
      }
      if (target.origin === 'coordinator' && id.startsWith('spawn:') && outcomeKnown) {
        const agentId = id.replace('spawn:', '')
        if (approved) {
          dispatch(sseSubagentSpawn({ slot, id: agentId, task: '', agent: '' }))
        } else {
          // The spawn card renders this value verbatim under its error label,
          // so both denials have to arrive as a sentence: the raw `expired` or
          // `rejected` token read as a subagent crash when it was a decision.
          dispatch(sseSubagentDone({
            slot,
            id: agentId,
            elapsed: 0,
            error: decision === 'expired'
              ? i18nT('hooks.useWebSocket.approval_wait_expired')
              : i18nT('hooks.useWebSocket.approval_rejected'),
          }))
        }
      }
      if (target.origin === 'coordinator' && id.startsWith('spawn:') && !outcomeKnown) {
        // Retired with no known outcome (a reconnect found it gone): the
        // same gone verdict a refused press records, so no surface keeps
        // asking for the decision, settled by the spawn inventory.
        const agentId = id.replace('spawn:', '')
        dispatch(markSubagentApprovalGone({ id: agentId, approval_id: id, target }))
        void dispatch(reconcileGoneSubagent({ slot, id: agentId, approval_id: id }))
      }
    }

    /** Retire the coordinator request *target* names, and only it. */
    const retireCoordinator = (target: CoordinatorApprovalTarget, approved: boolean, decision?: string) => {
      queryClient.invalidateQueries({ queryKey: ['global-approvals'] })
      // The request ended, so its live row leaves the feed, as a chat-owned
      // row always has. A row with a decision still in flight stays until that
      // response settles (`endApprovalRow`), so a refusal can still say why.
      for (const row of liveApprovalRows(store.getState().notifications, target)) {
        dispatch(endApprovalRow(row.ts))
      }
      const displayDecision = decision === 'expired' ? 'stale' : decision
      if (target.slot) {
        dispatch(resolveApprovalRow({ target, decision: displayDecision ?? (approved ? 'approved' : 'rejected') }))
      }
      settleActivity(target, approved, decision)
      // The bell note's OS banner (useNativeNotification) names a request that
      // is no longer waiting.
      closeNativeNotifications(approvalBannerKey(target))
      const key = approvalTargetKey(target)
      recordInBoundedLog(retiredRef.current, seqRef, key)
      targetsRef.current.delete(key)
    }

    /** The tracked target for a frame's id and instance: its slot is the one
     *  the request was raised in, which a decided frame does not repeat. */
    const trackedTarget = (id: string, instance: string, frameSlot: string | undefined): CoordinatorApprovalTarget | null => {
      const probe = coordinatorTarget(id, frameSlot ?? '', instance)
      if (!probe) return null
      return targetsRef.current.get(approvalTargetKey(probe)) ?? probe
    }

    return {
      async reconcilePending(writeRow) {
        const gen = ++reconcileGenRef.current
        const watermark = seqRef.current
        const approvals = await api.approvals()
        // A newer reconcile started while this read was in flight: its answer
        // is the later one, so this one is dropped unapplied.
        if (gen !== reconcileGenRef.current) return
        // A request this tab has retired is gone for good (an instance is never
        // reissued), whether the retirement landed before this read or during
        // it, so the answer can neither revive nor retire it again.
        const retiredHere = retiredRef.current
        const raisedDuringFetch = new Set(resolvedSince(raisedRef.current, watermark))
        const idsRaisedDuringFetch = new Set(resolvedSince(raisedIdsRef.current, watermark))
        const pending = new Map<string, { approval: AuthorityApproval; target: CoordinatorApprovalTarget }>()
        for (const a of approvals) {
          const target = coordinatorTarget(a.id, a.slot || '', a.instance)
          if (target) pending.set(approvalTargetKey(target), { approval: a, target })
        }
        const stillPending = (t: CoordinatorApprovalTarget) => {
          const key = approvalTargetKey(t)
          return pending.has(key) || raisedDuringFetch.has(key)
        }
        // Retire what this tab shows that the authority no longer lists:
        // tracked requests, chat rows, and feed rows. The feed is the case a
        // fresh tab needs: its rows come from the stored notifications, and an
        // approval that expired before the tab opened is not pending.
        const shown = new Map<string, CoordinatorApprovalTarget>()
        for (const t of targetsRef.current.values()) shown.set(approvalTargetKey(t), t)
        for (const t of pendingChatTargets()) shown.set(approvalTargetKey(t), t)
        const notifications = store.getState().notifications
        const retired = notifications.retiredApprovals ?? {}
        for (const n of notifications.items) {
          // Only this tab's own approval rows are the authority's to settle. A
          // stored note can carry the `approval` kind (an app channel named
          // `approval`) but names no approval id, and is never deleted here.
          if (!isLocalApprovalRow(n) || Object.hasOwn(retired, n.ts)) continue
          const t = approvalDecideTarget(n)
          if (!t) {
            // A row from an older build names no request, so it cannot be
            // decided. When the authority still lists its id in its slot, the
            // adoption below raises a live row for that request: this one
            // would only duplicate it, and when it does not the request has
            // ended: either way the row leaves this tab. The server holds no
            // copy of it, so nothing is sent.
            dispatch(endApprovalRow(n.ts))
            continue
          }
          const key = approvalTargetKey(t)
          if (!shown.has(key)) shown.set(key, t)
        }
        for (const [key, t] of shown) {
          if (stillPending(t) || retiredHere.has(key)) continue
          // The slot this tab tracked it under, when it did.
          retireCoordinator(targetsRef.current.get(key) ?? t, false, 'stale')
        }
        // Adopt each listed request this tab lacks.
        const items = store.getState().notifications.items
        for (const [key, { approval: a, target }] of pending) {
          if (retiredHere.has(key)) continue
          // A live frame raised another request under this id after the read
          // began: this listing names the one it replaced, so it is not adopted.
          if (idsRaisedDuringFetch.has(target.id) && !raisedDuringFetch.has(key)) continue
          targetsRef.current.set(key, target)
          // Recorded as raised, as a live frame records one: a reconcile whose
          // read began before this adoption keeps the request.
          recordInBoundedLog(raisedRef.current, seqRef, key)
          // A chat row bound to this request already shows it here, so it is
          // not adopted again: a feed row the reader dismissed stays dismissed.
          const chatRowShown = slotRows(target.slot).some(m => m.role === 'permission'
            && sameApprovalTarget(permissionRowTarget(m.meta, target.slot), target))
          if (chatRowShown) continue
          if (!items.some((n: Notification) => sameApprovalTarget(approvalDecideTarget(n), target))) {
            dispatch(addNotification({
              kind: 'approval',
              title: i18nT('hooks.useWebSocket.tool_approval', { name: promptLabel(a.id, a.tool) || i18nT('hooks.useWebSocket.unknown') }),
              body: approvalNotificationBody(a.source, a.tool_input),
              ...(a.reading_id ? { approval_context: approvalContextLine(a.source, a.tool_purpose) } : {}),
              ts: String(a.ts || Date.now() / 1000),
              approval_id: a.id,
              approval_instance: target.instance,
              ...withReason(a.id, a.tool),
              _local: true,
              ...(a.deny_override_rule ? { deny_override: true } : {}),
              ...(a.session_allow ? { session_allow: a.session_allow } : {}),
              ...(a.soft_confirm ? { soft_confirm: a.soft_confirm } : {}),
              ...(a.reading_id ? { reading_id: a.reading_id } : {}),
              ...(a.aws_first_use ? { aws_first_use: a.aws_first_use } : {}),
              ...(target.slot ? { slot: target.slot } : {}),
              ...crewApprovalTarget(target.slot),
            } as Notification))
          }
          writeRow(a, target.slot, target)
        }
      },
      onApprovalFrame(data, reconnecting) {
        queryClient.invalidateQueries({ queryKey: ['global-approvals'] })
        const approvalSlot = typeof data.slot === 'string' && data.slot ? data.slot : ''
        const target = coordinatorTarget(data.id, approvalSlot, data.instance)
        if (target) {
          const key = approvalTargetKey(target)
          // A request that takes over a live request's id raises no frame for
          // the one it replaced: that request's card is retired by the refusal
          // its press gets (it names the old instance), or by the next
          // reconcile, which no longer lists it.
          targetsRef.current.set(key, target)
          recordInBoundedLog(raisedRef.current, seqRef, key)
          recordInBoundedLog(raisedIdsRef.current, seqRef, target.id)
        }
        // A Crew Mode crew member's approval is decided on its conductor's
        // approval card, so every signal below points at the conductor: the
        // unread mark lands on the conductor's row, and the note names the
        // conductor as its slot (the banner stays quiet while it is on screen,
        // `targetsCurrentView`) under the crew member's name.
        const crewTarget = crewApprovalTarget(approvalSlot)
        const noteSlot = crewTarget?.slot ?? approvalSlot
        // Approval-blocked chime: the agent is stuck until the user acts.
        // Suppressed during reconnect catch-up (same policy as turn-done).
        if (!reconnecting) {
          dispatchMcNotification(APPROVAL_KIND)
          // Blocked on the user: badge it under the done-or-waiting opt-in.
          // A crew member's wait goes through the arrival rule on its conductor,
          // so a window showing the conductor relays it as read to the others.
          if (crewTarget && loadUnreadOnAttention()) {
            attendArrival(noteSlot, undefined, reconnecting, slot => { dispatch(markSlotUnread({ slot })) })
          } else if (noteSlot && loadUnreadOnAttention() && !isSlotOnScreen(noteSlot)) {
            dispatch(markSlotUnread({ slot: noteSlot }))
          }
        }
        // A frame that names no request raises no row: nothing could decide it.
        if (!target) return { slot: approvalSlot, target: null }
        // No OS toast here. The addNotification below is what reaches the
        // OS: useNativeNotification watches the unacked count and posts ONE
        // toast per new note, tagged with its approval_id, only while the
        // user is away from the window. A second constructor on this path
        // carried a different tag, so the OS showed two banners for one
        // approval.
        //
        // The owning slot rides on the note so the in-app banner's
        // `targetsCurrentView` gate can tell "this chat is on screen" (the
        // inline permission card already shows it there) from "the user is
        // on another surface" (the banner is the interrupt).
        const approvalNote = {
          kind: 'approval',
          title: i18nT('hooks.useWebSocket.tool_approval', { name: promptLabel(target.id, data.tool) || i18nT('hooks.useWebSocket.unknown') }),
          body: approvalNotificationBody(data.source, data.tool_input, data.tool_purpose),
          ...(typeof data.reading_id === 'string' && data.reading_id ? { approval_context: approvalContextLine(data.source, data.tool_purpose) } : {}),
          ts: String(data.ts || Date.now() / 1000),
          approval_id: target.id,
          approval_instance: target.instance,
          ...withReason(target.id, data.tool),
          _local: true,
          ...(typeof data.deny_override_rule === 'string' && data.deny_override_rule ? { deny_override: true } : {}),
          ...(typeof data.session_allow === 'string' && data.session_allow ? { session_allow: data.session_allow } : {}),
          ...(typeof data.soft_confirm === 'string' && data.soft_confirm ? { soft_confirm: data.soft_confirm } : {}),
          ...(typeof data.reading_id === 'string' && data.reading_id ? { reading_id: data.reading_id } : {}),
          ...(typeof data.aws_first_use === 'string' && data.aws_first_use ? { aws_first_use: data.aws_first_use } : {}),
          ...(approvalSlot ? { slot: approvalSlot } : {}),
          ...crewTarget,
        } as Notification
        // A request that takes over the id ends the one it replaced, which
        // gets no frame of its own: a live feed row bound to another instance
        // under this id in this slot is that ended request's, so it leaves the
        // feed. A crew member's note points `slot` at its conductor and keeps
        // the raising slot in `crew_member`, which is the slot to compare.
        const { retiredApprovals: retired = {}, dismissFailed: decided = {} } = store.getState().notifications
        for (const row of store.getState().notifications.items) {
          const rowSlot = row.crew_member ?? row.slot ?? ''
          if (row.kind !== 'approval' || row.approval_id !== target.id || rowSlot !== target.slot) continue
          if (!row.approval_instance || row.approval_instance === target.instance) continue
          if (Object.hasOwn(retired, row.ts) || Object.hasOwn(decided, row.ts)) continue
          dispatch(endApprovalRow(row.ts))
          closeNativeNotifications(approvalBannerKey({ origin: 'coordinator', id: target.id, slot: '', instance: row.approval_instance }))
        }
        dispatch(addNotification(approvalNote))
        // The in-app banner hears LIVE arrivals only, same as the
        // `notification` frame: a reconnect catch-up replays approvals the
        // bell already holds. While the window is focused this banner is the
        // visible interrupt for a blocking approval (the OS toast stays
        // quiet for a focused window); away from the window the toast takes
        // over and `shouldBannerNote` skips it.
        if (!reconnecting) dispatchLiveNotification(approvalNote)
        return { slot: approvalSlot, target }
      },
      onApprovalResolved(data) {
        const id = typeof data.id === 'string' ? data.id : ''
        const frameSlot = typeof data.slot === 'string' ? data.slot : undefined
        const instance = typeof data.instance === 'string' ? data.instance : ''
        const target = data.origin === 'coordinator' || instance ? trackedTarget(id, instance, frameSlot) : null
        // Whatever the frame settles, the shared inventory the command center
        // reads is out of date (a coordinator retirement refreshes it itself).
        if (!target) queryClient.invalidateQueries({ queryKey: ['global-approvals'] })
        if (!id) return
        if (data.origin === 'coordinator' || instance) {
          // A coordinator frame that names no request settles nothing.
          if (!target) return
          // A decided frame carries no decision: approved/rejected derives
          // from `approved`. An explicit expiry is a known auto-denial, but
          // its chat row keeps the `stale` display token.
          const decision = data.decision === 'expired' ? 'expired' : undefined
          retireCoordinator(target, !!data.approved, decision)
          return
        }
        // A chat runner's resolution. It never touches a coordinator row or a
        // feed note (the runner raises none), whatever their id.
        if (!frameSlot) return
        // The permission row's OS banner (chatStream) names a prompt nobody
        // waits on, unless the frame's mid is another row's that reused the id.
        closeNativeNotifications(
          approvalBannerKey({ origin: 'native', slot: frameSlot, id }),
          typeof data.mid === 'string' ? data.mid : undefined,
        )
        const decision = data.approved ? 'approved' : 'rejected'
        const named = nativeTarget(id, frameSlot, data.mid)
        if (named) {
          dispatch(resolveApprovalRow({ target: named, decision }))
          settleActivity(named, !!data.approved)
        } else {
          // A frame without the row's mid: the runner's own pending rows under
          // the id in that slot, never a coordinator row.
          dispatch(resolveNativeApprovalRows({ id, slot: frameSlot, decision }))
        }
      },
    }
  }, [dispatch, queryClient])
}
