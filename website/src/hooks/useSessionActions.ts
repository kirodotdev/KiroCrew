import { useCallback, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { api, ApiError } from '../api/client'
import { apiErrorCode, isSlotCapError, slotAttachedDetail } from '../api/apiError'
import { store, useAppDispatch, useAppStore, type AppDispatch } from '../store'
import type { MuteFlag } from '../store/dashboardSlice'
import { captureForkOrigin, forkMayOpen, forkOpenSettled, forkOpenStarted, forkSourceSettled, forkSourceStarted, listForkedSlot, requestSlotFolderOpen, setAgentSwitchNotice, switchSlot } from '../store/chatSlice'
import { setSlotMuteFlagError, markSlotRead, confirmOrphanUnread, markSlotUnread } from '../store/dashboardSlice'
import { slotLastTsOf } from '../store/slotLastTs'
import { emitSlotRead } from '../lib/slotReadRelay'
import { copySessionLink } from '../utils/shareUrl'
import { useMoveSlotToFolder } from './useMoveSlotToFolder'
import { slotWritesSettled, useSlotPick } from './useSlotPick'
import { loadChatConfig } from '../pages/chat/ChatSettings'
import { decideClosePrompt } from '../lib/closeConfirmPrompt'
import { cachedViewerIds } from './sharedCrew/cachedViewer'
import { askAppConfirm } from '../lib/appConfirm'
import { closeSessionForUndo } from '../lib/closedSessionUndo'
import { i18nT } from '../i18n/t'
import { forkFailureNoticeOffsite } from '../utils/forkFailure'
import type { ForkFailureNotice } from '../utils/forkFailure'
import { errMessage } from '../utils/thunkError'
import { sessionDisplayTitle } from '../utils/sessionDisplayTitle'

/** Chats with a pin write on its way. */
export function pinMutationKeysInFlight(): string[] {
  return (store.getState().dashboard.slotPicks ?? [])
    .filter(pick => pick.id !== undefined && 'pinned' in pick.value)
    .map(pick => pick.key)
}

// The PATCH that writes each flag. Looked up on `api` at call time, so a test spy on it applies.
const MUTE_FLAG_WRITES: Record<MuteFlag, (key: string, value: boolean) => Promise<unknown>> = {
  muted: (key, value) => api.setSlotMuted(key, value),
  mutes_opened: (key, value) => api.setSlotMutesOpened(key, value),
  source_links_off: (key, value) => api.setSlotSourceLinksOff(key, value),
}

/** Resolves once every pin write already sent has settled, whatever its outcome.
 *  The pinned-order queue waits on it, so a reorder never reaches the gateway
 *  ahead of a pin the person made first: the reorder names that session, and
 *  the gateway refuses an order naming a session it has not seen pinned. */
export function pinWritesSettled(): Promise<void> {
  return slotWritesSettled('pinned')
}

/**
 * The surface-agnostic session actions — the ones that need only a slot key and
 * shared mutations/dispatch, with no per-surface UI state. Centralising them
 * here means every menu (and the sidebar's non-menu buttons) shares one
 * definition instead of re-declaring a lambda apiece, and callers no longer
 * hand the menu a wall of handlers.
 *
 * The toggles read the value they flip from the store at call time, so they stay
 * self-contained — the same pattern as useMoveSlotToFolder.
 *
 * Surface-specific actions are intentionally NOT here: the sidebar's Rename
 * (drives inline row-edit state) and Tags (opens a per-row popover) stay owned
 * by ChatSidebar; the header's Reveal/MCP/Slack/colour stay in ChatHeaderMenu.
 */
export interface SessionActions {
  /** Fork/duplicate a session. */
  duplicate: (slotKey: string) => void
  /** A refused duplicate: the localized line PLUS the structured report, which the
   * caller passes to `ErrorNotice` so the endpoint/status/code survive the
   * localization. This hook deliberately raises no dialog of its own. */
  forkError: (ForkFailureNotice & { slotKey: string }) | null
  /** Dismiss the refusal above. */
  clearForkError: () => void
  /** Toggle read/unread. */
  toggleRead: (slotKey: string) => void
  /** Toggle pinned. */
  togglePin: (slotKey: string) => void
  /** Pin a session. Settles once the gateway has answered the pin: a caller
   *  that writes the pinned order after it waits on this, because the gateway
   *  refuses an order naming a session it has not pinned. */
  pin: (slotKey: string) => Promise<unknown>
  /** Toggle the "mute sessions it opens" rule on a creating session. */
  toggleMutesOpened: (slotKey: string) => void
  /** Toggle the per-row mute of this session. */
  toggleMuted: (slotKey: string) => void
  /** Turn this session's PR and Issue chips off, or back on. */
  toggleSourceLinksOff: (slotKey: string) => void
  /** Copy the session's share link. Resolves whether the link reached the
   *  clipboard, so the menu can confirm it or say that it did not. */
  copyLink: (slotKey: string) => Promise<boolean>
  /** Move to a folder (or root for null) — shared optimistic move + rollback. */
  move: (slotKey: string, folderId: string | null) => void
  /** Relaunch the slot's agent process in place (fresh MCP servers/env, conversation preserved). */
  reload: (slotKey: string) => void
  /** Close (delete) a session, honouring the confirm-close preference. */
  close: (slotKey: string) => void
}

/** Mark as read, the deliberate gesture: clears this window's badge (a manual
 *  reminder and its marked reply included) and relays the read to other
 *  windows (a deliberate "I've seen this"), watermarked at the slot's newest
 *  known message ts. Shared by the session menu's Mark as read and a reply's. */
export function markSlotReadHere(dispatch: AppDispatch, slotKey: string): void {
  dispatch(markSlotRead(slotKey))
  void dispatch(confirmOrphanUnread(slotKey))
  emitSlotRead(slotKey, slotLastTsOf(store.getState().dashboard, slotKey))
}

export function useSessionActions(mode?: string, opts?: {
  /** The host's "a session was opened from here" callback (ChatSidebar's
   *  `onSelectSlot`). Duplicate reports the fork through it after switching, the
   *  way a row click does, so ChatPage leaves Split View instead of keeping the
   *  old panes over the newly active fork. */
  onOpened?: (key: string) => void
}): SessionActions {
  const onOpenedRef = useRef(opts?.onOpened)
  onOpenedRef.current = opts?.onOpened
  const dispatch = useAppDispatch()
  const moveSlotToFolder = useMoveSlotToFolder()
  const { mutate: pickMutate, mutateAsync: pickMutateAsync } = useSlotPick()

  // Surfaced by the caller through ErrorNotice, not a native dialog: one refusal
  // rendered three ways teaches three different recoveries for one cause.
  const [forkError, setForkError] = useState<(ForkFailureNotice & { slotKey: string }) | null>(
    null,
  )
  // The Provider's store, the one `dispatch` writes, for the repeat-fork guard.
  const reduxStore = useAppStore()
  const forkMutation = useMutation({
    mutationFn: (slot: string) => api.forkChatSlot(slot),
    // The fork is pending until onSettled, which runs after onSuccess has
    // switched to the child, so the chat page does not open another session
    // if its own leaves the list meanwhile.
    onMutate: () => { dispatch(forkOpenStarted()); return { origin: captureForkOrigin(store.getState()) } },
    onSuccess: (data, _slot, started) => {
      if (data?.ok && data.key) {
        // A refusal describes a condition that no longer holds: leaving it under the row
        // contradicts the tab this success just opened.
        setForkError(null)
        // List the fork before activating it. The chat page clears an active
        // session its slot list lacks and then auto-opens the remembered chat,
        // so switching first lands the user in an unrelated chat.
        dispatch(listForkedSlot(data))
        // The user opened another session while the fork ran: the fork stays
        // listed, and the view and its chrome (Split View) stay as they are.
        if (!forkMayOpen(store.getState(), started.origin)) return
        dispatch(switchSlot({ key: data.key, requestSeq: started.origin.seq }))
        // The child inherits the source's folder, which can be collapsed (the
        // source row sits in the pinned group or a board lane, or another tab
        // collapsed the folder meanwhile): open that path so the active row shows.
        dispatch(requestSlotFolderOpen({ key: data.key, folder_id: data.folder_id }))
        // switchSlot.pending has already made the fork the active slot.
        onOpenedRef.current?.(data.key)
      }
    },
    // Duplicate goes through this mutation with no per-call handler, so this is
    // the only place its failure becomes visible -- surfaced the same way
    // reloadMutation does (alert(); the dashboard has no global toast). Every
    // message shares one shape: "Couldn't duplicate this session. <cause>.
    // <next step>." A non-ApiError means fetch itself rejected (nothing was
    // reached). An ApiError carries the human reason on err.message (apiFailure
    // sets it to friendlyErrText(status, body) in api/client.ts). Three reasons
    // are shared guidance that is already a cause plus a next step: a gateway
    // sign-in denial carries the shared sign-in text (the stale-owner wording
    // for a stale-owner denial, the no-longer-valid sign-in wording otherwise), the
    // slot-cap refusal (409, or 429 from an older gateway) carries the shared
    // slot-cap guidance, and an access-proxy challenge names the proxy and its
    // own remedy. Each follows the subject
    // unchanged, so the alert reads the same remedy every other surface shows
    // for that denial, and no retry sentence is added that cannot succeed
    // before the user acts. The slot_not_found 404 is matched on the
    // body's `code` and gets its own keyed copy, because its raw reason ("not
    // found") says neither what is wrong nor what to do.
    // Any other reason has its end punctuation (Latin, CJK or Devanagari) dropped
    // so the template's own full stop follows it.
    //
    // The over-capacity refusal (`fork_corpus_too_large`) is the exception: it
    // has a recovery the user can take right away (fork AT a message), so it
    // renders through the caller's ErrorNotice with that advice instead of an
    // alert that ends the conversation.
    onError: (err, slotKey) => {
      if (err instanceof ApiError && apiErrorCode(err) === 'fork_corpus_too_large') {
        const notice = forkFailureNoticeOffsite(
          err.body,
          errMessage(err),
          // Compact and named: the panel is the narrowest surface, and the notice renders at
          // its root rather than beside the pressed row, so the copy must say which session.
          true,
          // A session missing from the slot list has an unknown title, not
          // none: it keeps its key rather than reading "Untitled session".
          (() => {
            const forkSlot = store.getState().dashboard.slots.find(s => s.key === slotKey)
            return forkSlot ? sessionDisplayTitle(forkSlot) : slotKey
          })(),
        )
        setForkError({ ...notice, slotKey })
        return
      }
      if (!(err instanceof ApiError)) {
        alert(i18nT('hooks.useSessionActions.duplicate_unreachable'))
      } else if (err.authRequired || isSlotCapError(err.status, err.body)) {
        alert(i18nT('hooks.useSessionActions.duplicate_guided_reason', { reason: err.message }))
      } else if (err.status === 404 && apiErrorCode(err) === 'slot_not_found') {
        alert(i18nT('hooks.useSessionActions.duplicate_not_found'))
      } else {
        const reason = err.message.trim().replace(/[.。!！।]+$/u, '')
        alert(i18nT('hooks.useSessionActions.duplicate_failed_reason', { reason }))
      }
    },
    // Mutation-level, not a per-call `mutate` option: TanStack fires per-call
    // callbacks only for the latest call, so a fork of A followed by a fork of B
    // would leave A marked in flight for good. It also ends the fork's pending
    // open (see onMutate). One callback: a second onSettled key would replace
    // this one.
    onSettled: (_data, _err, slotKey) => {
      dispatch(forkSourceSettled(slotKey))
      dispatch(forkOpenSettled())
    },
  })

  const clearForkError = useCallback(() => setForkError(null), [])

  // Session reload (relaunch the agent process in place). No optimistic state:
  // the success confirmation is the feed notice the backend appends, arriving
  // over the websocket (and lighting the row's unread indicator for a
  // non-active slot). Failure must NOT be silent -- the user would proceed
  // believing their stale MCP config was refreshed, the exact confusion the
  // feature exists to fix. alert() is the always-available surface (the
  // dashboard has no global toast); the copy branches on the backend's
  // machine-readable code, because "try again when the session is idle" is a
  // dead end for a slot that LOOKS idle but has sub-agents still working, and the
  // sub-agent copy names the runs and queued spawns keeping it attached.
  const reloadMutation = useMutation({
    mutationFn: (slot: string) => api.chatSlotReload(slot),
    onError: (err) => {
      const body = err instanceof ApiError ? err.body : ''
      alert(body.includes('slot_subagents_running')
        ? [i18nT('hooks.useSessionActions.reload_failed_subagents'), slotAttachedDetail(body)].filter(Boolean).join('\n')
        : i18nT('hooks.useSessionActions.reload_failed'))
    },
  })

  // Destructure the stable `mutate` fns so the action callbacks below aren't
  // recreated on every render (the mutation result objects are new each render).
  const { mutate: forkMutate } = forkMutation
  const { mutate: reloadMutate } = reloadMutation

  // A second Fork of the same session while its first fork is in flight is
  // dropped, so a double click makes one fork. The same rule as the header New
  // button (`disabled={creatingSlot}`) and the Split View Fork, which disables
  // itself while its fork is pending. Read from the store rather than
  // `isPending`, because both clicks of a double click arrive before React
  // re-renders, while a dispatch lands at once. The store is also what the row
  // renders, so a remounted sidebar shows and enforces the same in-flight set.
  // Keyed by source, so forking another session meanwhile still goes through.
  const duplicate = useCallback((slotKey: string) => {
    if (reduxStore.getState().chat.forkingSources?.includes(slotKey)) return
    dispatch(forkSourceStarted(slotKey))
    forkMutate(slotKey)
  }, [dispatch, forkMutate, reduxStore])

  const toggleRead = useCallback((slotKey: string) => {
    // The unread direction stays window-local — markSlotUnread's string form
    // records the manual sentinel, so no other window's relayed read can clear
    // the reminder.
    if (store.getState().dashboard.unreadSlots.includes(slotKey)) markSlotReadHere(dispatch, slotKey)
    else dispatch(markSlotUnread(slotKey))
  }, [dispatch])

  const setPinned = useCallback((slotKey: string, pinned: boolean) => pickMutateAsync({
    key: slotKey, patch: { pinned }, send: () => api.setSlotPin(slotKey, pinned),
  }), [pickMutateAsync])
  const togglePin = useCallback((slotKey: string) => {
    const isPinned = store.getState().dashboard.slots.find(s => s.key === slotKey)?.pinned ?? false
    // The row goes back once the write is refused: say why, or the person takes the pin
    // they saw for a saved one. A pin made by a drag is reported by the drag's own caller.
    setPinned(slotKey, !isPinned).catch((err: unknown) => {
      dispatch(setAgentSwitchNotice({ title: i18nT(isPinned ? 'hooks.useSessionActions.unpin_failed' : 'hooks.useSessionActions.pin_failed'), message: errMessage(err), error: true }))
    })
  }, [dispatch, setPinned])
  const pin = useCallback((slotKey: string) => setPinned(slotKey, true), [setPinned])

  const toggleMuteFlag = useCallback((slotKey: string, flag: MuteFlag) => {
    const value = !store.getState().dashboard.slots.find(s => s.key === slotKey)?.[flag]
    // A fresh attempt supersedes any prior failure for this flag on this row.
    dispatch(setSlotMuteFlagError({ key: slotKey, flag, message: '' }))
    pickMutate({
      key: slotKey,
      patch: { [flag]: value },
      send: () => MUTE_FLAG_WRITES[flag](slotKey, value),
      // The row's state disagrees with what the user clicked, and the menu says so through
      // ErrorNotice (store-backed, so it survives the kebab closing).
      onRefused: err => dispatch(setSlotMuteFlagError({ key: slotKey, flag, message: err instanceof Error ? err.message : String(err) })),
    })
  }, [dispatch, pickMutate])
  const toggleMutesOpened = useCallback((slotKey: string) => toggleMuteFlag(slotKey, 'mutes_opened'), [toggleMuteFlag])
  const toggleMuted = useCallback((slotKey: string) => toggleMuteFlag(slotKey, 'muted'), [toggleMuteFlag])
  const toggleSourceLinksOff = useCallback((slotKey: string) => toggleMuteFlag(slotKey, 'source_links_off'), [toggleMuteFlag])

  const copyLink = useCallback((slotKey: string) => {
    const slot = store.getState().dashboard.slots.find(s => s.key === slotKey)
    return copySessionLink(slotKey, slot?.title, undefined, mode)
  }, [mode])

  const move = useCallback((slotKey: string, folderId: string | null) => {
    moveSlotToFolder(slotKey, folderId)
  }, [moveSlotToFolder])

  const reload = useCallback((slotKey: string) => { reloadMutate(slotKey) }, [reloadMutate])

  const close = useCallback((slotKey: string) => closeSessionAsking(dispatch, slotKey), [dispatch])

  return { duplicate, forkError, clearForkError, toggleRead, togglePin, pin, toggleMutesOpened, toggleMuted, toggleSourceLinksOff, copyLink, move, reload, close }
}

/**
 * Close (delete) a session, asking first where the rules say so. The sidebar row ✕
 * and every session menu close land here. A busy session
 * always asks, on the same rule as Cmd+W (`closeBusyReasons`); an idle one keeps the
 * user's `confirmCloseSession` setting, and a chat another person in a shared Crew
 * started always asks, as does a conductor whose close takes open workers
 * (`decideClosePrompt`). The prompt names what made it ask (`closeConfirmPrompt`). The
 * question is the in-app dialog, never the browser's native confirm(): in the desktop
 * app that one can leave the window unable to take input once it closes.
 */
export function closeSessionAsking(dispatch: AppDispatch, slotKey: string): void {
  const closeSlot = () => closeSessionForUndo(dispatch, store.getState, slotKey)
  // A conductor with workers asks the server how many its close takes first.
  decideClosePrompt(store.getState, slotKey, { settingOn: loadChatConfig().confirmCloseSession, viewerIds: cachedViewerIds() }, ask => {
    if (ask === null) { closeSlot(); return }
    void askAppConfirm(ask).then(ok => { if (ok) closeSlot() })
  })
}
