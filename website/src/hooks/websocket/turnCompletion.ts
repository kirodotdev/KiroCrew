/** What a finished turn (`chat_done`) means once its row has been finalized:
 *  the turn-done chime, the opt-in native toast, the unread badge or read
 *  relay, the run status, the slot refresh, the pull-request refresh and the
 *  session-control status refresh. */
import { useMemo, type MutableRefObject } from 'react'
import type { QueryClient } from '@tanstack/react-query'
import { store, type AppDispatch } from '../../store'
import { markSlotUnread } from '../../store/dashboardSlice'
import { setSlotStatusDetail, refreshSlot, warmSlotCache, selectSidebarSubagentCounts, selectSidebarWorkflowActive, selectSidebarAutomationRunningKeys } from '../../store/chatSlice'
import { APPROVAL_KIND, TURN_DONE_KIND, shouldChimeOnTurnDone } from '../notificationEvent'
import { ringTurnDone, smartSoundOn, whenTurnWaits } from '../smartSound'
import { shouldNotifyOnChatComplete } from '../chatCompleteNotify'
import { panelTells } from '../desktopAgentNotice'
import { appsMutingSessions, isSlotMuted } from '../sessionMute'
import { dndActive, NOTIFICATION_DND_KEY, type NotificationDnd } from '../useNotificationDnd'
import { quietsWorkerChat } from '../quietWorkerChats'
import { hostDndActive } from '../hostDnd'
import { takeTurnErrored, turnErrorRowTs } from '../turnError'
import { isMemberThreadSlot, takeMemberThreadSpoke } from '../unreadOnAttention'
import { postNativeNotification } from '../../lib/nativeNotify'
import { selectAnnouncingNotes } from '../useNativeNotification'
import { STOPPED_CHAT_CHANNEL } from '../notificationBanner'
import { isSoundMuted, loadSoundSettings, presetForKind } from '../useNotificationSound'
import { normalizeRunSessionKey } from '../../components/workflows/runModel'
import { dashboardAutomationSlotKey } from '../../monitoring/automation'
import { i18nT } from '../../i18n/t'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { attendArrival, isSlotOnScreen } from './attention'
import { takeIdleRowRefresh } from './idleRowRefresh'
import { crewRootOf, mateRootOf } from '../../lib/crewMode'
import { refreshPullRequestsAfterTurn, refreshSessionControlStatusesAfterTurn } from './serverState'
import type { FrameData } from './frames'

export interface TurnCompletionDeps {
  dispatch: AppDispatch
  queryClient: QueryClient
  reconnectingRef: MutableRefObject<boolean>
}

export interface TurnCompletion {
  /** A `chat_done`'s attention and refresh work, after its `_done` row. */
  afterDone(data: FrameData): void
}

export function useTurnCompletion({ dispatch, queryClient, reconnectingRef }: TurnCompletionDeps): TurnCompletion {
  return useMemo<TurnCompletion>(() => ({
    afterDone(data) {
      // This frame's own state: a socket that drops later makes no replay of it.
      const reconnecting = reconnectingRef.current
      let completionNeedsAttention = false
      let completionNeedsInput = false
      let questionPending = false
      // Muted-by-creator short-circuits every attention signal below
      // (chime, toast, unread). Function-scoped so the unread dispatch after
      // the attention block can read it too.
      let muted = false
      // Taken for EVERY chat_done (take-and-clear), muted or not, so a
      // failure never carries into the next turn's completion. The error row's
      // `ts` is read first, since the take clears it.
      const errorRowTs = data.slot ? turnErrorRowTs(data.slot) : undefined
      const turnErrored = !!data.slot && takeTurnErrored(data.slot)
      // The run's length, for the minimum-turn-length rule on the toast. The
      // gateway measures it from the run's first turn to the frame that ends it,
      // so a window that reloaded or opened mid-run reads the whole run. Absent
      // (an older gateway, a run it did not see start) is unknown.
      const runSeconds = typeof data.run_seconds === 'number' && Number.isFinite(data.run_seconds) && data.run_seconds >= 0
        ? data.run_seconds
        : null
      // Keep transcript finalization independent from attention: a parent
      // can finish a turn while its children or workflow still owe work.
      // A frame's activity hint wins over coalesced snapshots; older
      // frames fall back to the existing per-session activity selectors.
      if (data.slot) {
        const soundState = store.getState()
        const soundSlot = soundState.dashboard.slots.find(s => s.key === data.slot)
        // A session muted from its own row, by the user muting the app that
        // opened it, or by its creator's "mute sessions it opens" rule, produces
        // no turn-done chime, no background-finished toast and no
        // unread badge, from its first turn. A tool-approval prompt is NOT this
        // path (it flows through approvals.ts) and stays exempt, as criterion 2
        // requires. The creator keeps all of its own signals.
        muted = isSlotMuted(
          soundState.dashboard.slots,
          data.slot,
          appsMutingSessions(queryClient.getQueryData(['kirocrewConfig'])),
        )
        const workflows = selectSidebarWorkflowActive(soundState)
        const workflowActive = !!(
          workflows[normalizeRunSessionKey(data.slot)]
          || (soundSlot?.linked_session_key && workflows[normalizeRunSessionKey(soundSlot.linked_session_key)])
        )
        const continuing = data.continuing ?? !!(
          workflowActive
          || selectSidebarSubagentCounts(soundState)[data.slot]
          || soundSlot?.subagents_running
          || (soundSlot?.queue_depth ?? 0) > 0
          || selectSidebarAutomationRunningKeys(soundState).includes(dashboardAutomationSlotKey(data.slot))
        )
        questionPending = !!soundState.chat.pendingQuestions?.[data.slot]
        // An authoritative frame hint (explicit question) or a
        // live question card both mean the conversation paused for the
        // user rather than finished; the toast wording reads this too.
        completionNeedsInput = data.needs_input === true || questionPending
        // Criterion 2: a completion that pauses for the USER (needs_input or a
        // live question card) still raises the turn-done chime and toast even
        // on a muted session -- the mute silences a routine "turn finished",
        // not a session that is actually waiting on the user. A turn that
        // ended in a terminal error row is the third exemption (tool-approval
        // prompts, via approvals.ts, are the first): the worker has stopped,
        // and a silenced failure stalls it unseen. The unread badge is a
        // separate axis (criterion 7), exempt only for that failure.
        const muteSuppresses = muted && !completionNeedsInput && !turnErrored
        // The gateway's Do Not Disturb (timed or manual) quiets a routine finish
        // the same way, on every session, with the same two exemptions. It
        // silences the alert only; the unread badge below is history and still marks.
        // In a crew pane the hub's own Do Not Disturb quiets it too: the sound plays there.
        // Both quiet a reply that ended in `[OPTIONS:]` too, Smart notification on or off.
        const dndSuppresses = (dndActive(queryClient.getQueryData<NotificationDnd>(NOTIFICATION_DND_KEY), Date.now()) || hostDndActive())
          && !completionNeedsInput && !turnErrored
        // A Crew Mode worker's finished turn is its conductor's to read: no chime
        // and no toast for the person. Gated like the mute above: a worker that
        // paused on a question or errored has stopped, and until the conductor's
        // own routing lands nothing else would say so, so those still sound.
        const crewWorkerQuiet = !!crewRootOf(soundSlot) && !completionNeedsInput && !turnErrored
        // A session a Bot dispatched (`mate_root`) is the Bot's to read the same
        // way, under the same gate. Read outside the conductor mode flag, as
        // `mateRootOf` is everywhere: a Bot's sessions are not a Crew Mode crew.
        const mateWorkerQuiet = !!mateRootOf(soundSlot) && !completionNeedsInput && !turnErrored
        // With "Silence chats opened by Bots and scheduled jobs"
        // on, every chat another session opened is quiet the same way, under
        // the same gate.
        const workerChatQuiet = quietsWorkerChat(soundState.dashboard.slots, data.slot) && !completionNeedsInput && !turnErrored
        completionNeedsAttention = shouldChimeOnTurnDone({
          slot: data.slot,
          automationStarted: data.automation_started,
          errored: turnErrored,
          reconnecting,
          continuing,
          needsInput: completionNeedsInput,
        }) && !muteSuppresses && !dndSuppresses && !crewWorkerQuiet && !mateWorkerQuiet && !workerChatQuiet
        // A live question card already requested audio. Keep its named
        // desktop toast eligible, but do not request a second chime. A turn
        // that stopped for the user (a question with no card here, or a
        // terminal error) plays the approval sound: the user has to act. Only
        // a routine finish plays the turn sound.
        if (completionNeedsAttention && !questionPending) {
          // Smart sound: only a turn that ended waiting on the person rings.
          ringTurnDone(completionNeedsInput || turnErrored ? APPROVAL_KIND : TURN_DONE_KIND, { slot: data.slot, waiting: completionNeedsInput || turnErrored, done: data })
        }
      }
      // Native notifications can carry an OS sound too, so they share
      // the attention gate before applying the opt-in and away checks.
      // A turn that stopped on a question or an error is announced whatever
      // its length: the minimum only quiets routine finishes, as the mute does.
      // A turn that stopped on an error the user must act on also rings a
      // `system.turn` bell note, which `useNativeNotification` toasts under its
      // own tag. The gateway publishes that note after the turn's error row and
      // broadcasts it before this frame, both stamped by the gateway clock, so
      // an unread note for the slot stamped at or after this turn's error row is
      // the one toast for this stop. An older unread note belongs to an earlier
      // stop and does not quiet this one; nor does any note when the row had no
      // `ts` to compare.
      const errorRowMs = errorRowTs ? Date.parse(errorRowTs) : NaN
      const bellAnnouncesStop = turnErrored && Number.isFinite(errorRowMs) && selectAnnouncingNotes(store.getState())
        .some(n => n.channel === STOPPED_CHAT_CHANNEL && n.slot === data.slot && Date.parse(n.ts) >= errorRowMs)
      const mayToast = (turnSeconds: number | null) => shouldNotifyOnChatComplete({ slot: data.slot, reconnecting, turnSeconds })
      // The desktop agent's panel tells how its own request went, once for all of it.
      if (completionNeedsAttention && !bellAnnouncesStop && !panelTells(store.getState().dashboard.slots, data.slot)) {
        const doneSlot = data.slot as string
        // A session missing from the slot list keeps its key: its title is
        // unknown, not absent.
        const doneRow = store.getState().dashboard.slots.find(s => s.key === doneSlot)
        const doneTitle = doneRow ? sessionDisplayTitle(doneRow) : doneSlot
        // A toast that reads "Response ready" while the agent is waiting
        // on the user misdescribes the handoff, and over a turn that ended in
        // a terminal error it reports a stopped worker as finished. The
        // failure wins: the worker has stopped whatever the frame hinted.
        // Literal keys keep the reference statically checkable (see
        // check-i18n-keys.mjs).
        const doneBody = (waits: boolean) => turnErrored
          ? i18nT('hooks.useWebSocket.turn_failed')
          : waits
            ? i18nT('hooks.useWebSocket.waiting_for_input')
            : i18nT('hooks.useWebSocket.response_ready')
        // Best-effort (same as approval): the helper swallows Android
        // Chrome's "Illegal constructor" and relays to the parent frame
        // when this dashboard is an embedded instance pane. A timed mute or
        // the time being outside the sound hours keeps its OS sound off too,
        // and so does the in-app sound this finish just requested: the OS
        // sound plays only when that sound is off, never on top of it.
        const post = (waits: boolean, inAppKind: string) => {
          const sound = loadSoundSettings()
          const silent = questionPending || isSoundMuted(sound)
            || (presetForKind(inAppKind, sound) !== 'none' && sound.volume > 0)
          const tag = `kirocrew-chat-done:${doneSlot}`
          // A Bot's choice note takes this tag too (`native_notification_tag`), so this toast
          // may replace its banner: the click then still opens what that note opens.
          const url = store.getState().notifications.items.find(n => n.tag === tag)?.url
          postNativeNotification(doneTitle, { body: doneBody(waits), tag, silent, ...(url ? { data: { url } } : {}) })
        }
        const inAppKind = completionNeedsInput || turnErrored ? APPROVAL_KIND : TURN_DONE_KIND
        // Smart notification: a finish that needs nothing from the person posts no toast at all.
        // A turn the row found waiting rang the turn sound (`ringTurnDone`), so that is the in-app sound.
        // The gate is read as it posts: only then is it known that the turn waits (so no minimum
        // applies) and whether the person is still away.
        if (smartSoundOn()) {
          whenTurnWaits({ slot: doneSlot, waiting: completionNeedsInput || turnErrored, done: data }, byRow => {
            if (mayToast(null)) post(completionNeedsInput || byRow, byRow ? TURN_DONE_KIND : inAppKind)
          })
        } else if (mayToast(completionNeedsInput || turnErrored ? null : runSeconds)) post(completionNeedsInput, inAppKind)
      }
      // Off screen: badge the session, and warm its cache so switching to
      // it renders the finished answer instantly (no on-switch fetch). In
      // this window's visible active slot: relay the read, like an arriving
      // message (a hidden window relays on reveal instead).
      // A member DM thread's finished turn badges only if the turn said
      // something to the user (an assistant or permission row, recorded by
      // chatStream) or paused for input. A patrol that only ran tools and
      // ended quietly has nothing to show, so it must not light the
      // Crewmates rail. The record is taken for EVERY member chat_done, on
      // screen or not, so a turn watched to its end leaves no stale flag.
      const memberThread = !!data.slot && isMemberThreadSlot(data.slot, store.getState().dashboard.slots)
      const memberSpoke = memberThread && (takeMemberThreadSpoke(data.slot as string) || completionNeedsInput)
      // The idle `slots` row that ended this same turn already dispatched the
      // read (`useSlotListSync`): the refresh for the active slot, the warm for
      // a pane on screen (a split pane warms through the off-screen callback
      // below, a Crew Members thread through the on-screen warm). Taken once,
      // for all three.
      const idleRowRead = !!data.slot && takeIdleRowRefresh(data.slot, data)
      attendArrival(data.slot, (data as { ts?: string }).ts, reconnectingRef.current, slot => {
        // Criterion 7: a muted session never becomes unread from its own
        // activity -- no row dot, no folder rollup, nothing in the nav/tab/relay
        // counts -- except a turn that ended in a terminal error, which the
        // user must see. Cache is still warmed so switching to the row renders
        // the finished answer instantly (criterion 5: rows stay readable).
        if ((!muted || turnErrored) && (!memberThread || memberSpoke)) dispatch(markSlotUnread({ slot, ts: (data as { ts?: string }).ts || undefined }))
        if (!idleRowRead) dispatch(warmSlotCache(slot))
      })
      // A pane on screen that is not the Redux active slot -- the Crew Members
      // DM thread is the standing case -- is reached by neither the off-screen
      // warm above nor `refreshSlot` below, which declines any non-active slot.
      // A reply row that never reduced live would stay missing until a page
      // reload, so the turn end reconciles it to the server transcript the same
      // way a reconnect does. Reconnect replays are skipped: catch-up warms them.
      if (data.slot && !idleRowRead && !reconnectingRef.current && data.slot !== store.getState().chat.activeSlot && isSlotOnScreen(data.slot)) {
        dispatch(warmSlotCache(data.slot))
      }
      if (data.slot) {
        dispatch(setSlotStatusDetail({ slot: data.slot, kind: 'idle' }))
      }
      if (data.slot && !idleRowRead) dispatch(refreshSlot(data.slot))
      if (data.slot) {
        const isActive = data.slot === store.getState().chat.activeSlot
        refreshPullRequestsAfterTurn(
          queryClient,
          store.getState().dashboard.slots,
          data.slot,
          isActive,
        )
        // A Bot thread's composer on the Bots page shows its chips too, and
        // that page never moves `chat.activeSlot`: refetch for any slot on
        // screen, not only the active one, or its chip keeps pre-turn state.
        refreshSessionControlStatusesAfterTurn(queryClient, data.slot, isActive || isSlotOnScreen(data.slot))
        // Milestones are counted at turn start and when a feature happens, so
        // the end of the turn in view is when a new one can be due (RFC 4.3).
        // Only when something has read them: with no milestones query in the
        // cache (Explore off, or never mounted) there is nothing to refresh.
        // "In view" includes a thread a non-chat page shows (the Mate DM on
        // Members), not only the active chat (`isSlotOnScreen`).
        if (isSlotOnScreen(data.slot) && !reconnectingRef.current && queryClient.getQueryCache().find({ queryKey: ['milestones'], exact: false })) {
          void queryClient.invalidateQueries({ queryKey: ['milestones'] })
        }
      }
    },
  }), [dispatch, queryClient, reconnectingRef])
}
