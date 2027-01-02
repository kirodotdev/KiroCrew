import type { AppDispatch, RootState } from '../store'
import { deleteSlot, resumeFromHistory, setAgentSwitchNotice } from '../store/chatSlice'
import { focusComposerForResumedSession } from '../pages/chat/composerFocus'
import { i18nT } from '../i18n/t'
import {
  forgetClosedSessionRef, hasRecentlyClosedSession, isClosedSessionOpenIn, rememberClosedSession, restoreClosedSession,
  takeClosedSession, takeRecentlyClosedSession, trackClosedSessionClose, waitForClosedSession,
} from './recentlyClosedSessions'
import type { ClosedSessionRef } from './recentlyClosedSessions'

/**
 * Close a session the USER chose to close, recording it for reopening and
 * offering Undo in the shell notice. Every user close comes through here once
 * its confirm, if any, was accepted.
 *
 * Recorded as the close is dispatched, not on `fulfilled`: the thunk's
 * `fulfilled` trails the peer session's transcript load, so recording there
 * would leave ⌘⇧T with nothing to reopen right after ⌘W and would order rapid
 * closes by finish time. A refused close drops its record and its Undo. A
 * close that records nothing withdraws an older close's Undo, so the notice
 * never offers to reopen a session other than the one just closed.
 *
 * The close stops the background tasks that still run in the session. The
 * server's answer counts them, and the notice then says how many.
 */
export function closeSessionForUndo(dispatch: AppDispatch, getState: () => RootState, slotKey: string): void {
  const ref = rememberClosedSession(getState().dashboard.slots.find(s => s.key === slotKey))
  const close = dispatch(deleteSlot(slotKey))
  trackClosedSessionClose(ref, close.then(action => deleteSlot.fulfilled.match(action)))
  // A session the chat page cannot reopen is not recorded, so it gets no Undo.
  if (ref) dispatch(setAgentSwitchNotice({ message: i18nT('utils.agentSwitchFeedback.session_closed'), undoClose: ref }))
  else if (getState().chat.agentSwitchNotice?.undoClose) dispatch(setAgentSwitchNotice(null))
  void close.then(action => {
    if (deleteSlot.fulfilled.match(action)) nameStoppedTasks(dispatch, getState, ref, action.meta.tasksStopped)
    if (!deleteSlot.rejected.match(action)) return
    forgetClosedSessionRef(ref)
    if (ref) clearUndoNotice(dispatch, getState, ref)
  })
}

/** Say in the close's notice that it stopped `count` running tasks. A notice about
 *  something else that came up meanwhile stays, and a dismissed one stays gone. */
function nameStoppedTasks(dispatch: AppDispatch, getState: () => RootState, ref: ClosedSessionRef | null, count: number): void {
  const shown = getState().chat.agentSwitchNotice
  if (!count || (ref ? shown?.undoClose !== ref : shown)) return
  dispatch(setAgentSwitchNotice({
    message: i18nT('utils.agentSwitchFeedback.session_closed_tasks_stopped', { count }),
    ...(ref ? { undoClose: ref } : {}),
  }))
}

/**
 * Close several sessions the user confirmed in one dialog (the sidebar's
 * "Close all" on a sleeping-sessions row). Each is recorded for ⌘⇧T as a single
 * close is, so repeated presses reopen them newest first, up to the
 * MAX_RECENTLY_CLOSED most recent closes. None gets the
 * single-session Undo: the notice would offer to reopen one session out of the
 * batch. An older close's Undo is withdrawn for the same reason, so the notice
 * never offers a session other than the ones just closed.
 */
export function closeSessionsForReopen(dispatch: AppDispatch, getState: () => RootState, slotKeys: readonly string[]): void {
  if (getState().chat.agentSwitchNotice?.undoClose) dispatch(setAgentSwitchNotice(null))
  for (const slotKey of slotKeys) {
    const ref = rememberClosedSession(getState().dashboard.slots.find(s => s.key === slotKey))
    const close = dispatch(deleteSlot(slotKey))
    trackClosedSessionClose(ref, close.then(action => deleteSlot.fulfilled.match(action)))
    void close.then(action => { if (deleteSlot.rejected.match(action)) forgetClosedSessionRef(ref) })
  }
}

/** Drop the shell notice when it still offers to undo `ref`; a newer notice stays. */
function clearUndoNotice(dispatch: AppDispatch, getState: () => RootState, ref: ClosedSessionRef): void {
  if (getState().chat.agentSwitchNotice?.undoClose === ref) dispatch(setAgentSwitchNotice(null))
}

export interface ReopenClosedSessionDeps {
  dispatch: AppDispatch
  getState: () => RootState
  /** Runs `perform` only when the page on screen may be left for `to`. Called
   *  after pending closes settle, so it must judge the page on screen at the
   *  call, not the page the reopen started on. */
  guardedLeave: (perform: () => void, to: string) => void
  navigate: (route: string) => void
}

/** How an Undo ended: the session is coming back, the page on screen refused
 *  to be left (the close stays reopenable), or that close is not reopenable. */
export type UndoCloseOutcome = 'reopened' | 'declined' | 'nothing'

const isOpenIn = (getState: () => RootState) =>
  // Read the slots at each check, not once: the checks run after awaiting
  // pending closes.
  (ref: ClosedSessionRef) => isClosedSessionOpenIn(getState().dashboard.slots)(ref)

const showNothingToReopen = (dispatch: AppDispatch) =>
  dispatch(setAgentSwitchNotice(i18nT('hooks.useKeyboardShortcuts.no_recently_closed_session')))

/**
 * Resume `ref` through the History resume behind the leave guard, so the
 * transcript and state come back exactly as History and the command palette
 * restore them. A declined ask or a failed resume puts the entry back, so the
 * next reopen retries this session instead of skipping to an older one.
 * Returns whether the page was left.
 */
function resumeClosedSession(deps: ReopenClosedSessionDeps, ref: ClosedSessionRef): boolean {
  const { dispatch, getState } = deps
  let left = false
  deps.guardedLeave(() => {
    left = true
    clearUndoNotice(dispatch, getState, ref)
    const resumed = dispatch(resumeFromHistory({ key: ref.historyKey, title: ref.title, leaveSplit: true })).unwrap()
    resumed.catch(() => restoreClosedSession(ref))
    focusComposerForResumedSession(resumed, { getState })
    // resumeFromHistory only activates the slot in the store; land on the
    // chat surface that renders it, from whichever page fired.
    deps.navigate('/chat')
  }, '/chat')
  if (!left) restoreClosedSession(ref)
  return left
}

/**
 * ⌘⇧T: reopen the newest close that is not open again; repeated calls walk
 * further back. Pending closes are awaited first and the leave guard is asked
 * once, after them, so it judges the page that is actually left. A refused
 * close has already dropped its record, so the next older entry is tried.
 * "Open again" is judged by slot key OR history_key (`isClosedSessionOpenIn`),
 * so a session reopened another way is never resumed a second time.
 */
export function reopenClosedSession(deps: ReopenClosedSessionDeps): void {
  const isOpen = isOpenIn(deps.getState)
  if (!hasRecentlyClosedSession(isOpen)) {
    showNothingToReopen(deps.dispatch)
    return
  }
  void (async () => {
    let ref = takeRecentlyClosedSession(isOpen)
    while (ref && !((await waitForClosedSession(ref)) && !isOpen(ref))) {
      ref = takeRecentlyClosedSession(isOpen)
    }
    if (!ref) showNothingToReopen(deps.dispatch)
    else resumeClosedSession(deps, ref)
  })()
}

/**
 * A notice's Undo: reopen exactly the close `target` names, after its close
 * settles, never an older one. A close the server refused, or a session that
 * is open again, reopens nothing.
 */
export async function undoClosedSession(deps: ReopenClosedSessionDeps, target: ClosedSessionRef): Promise<UndoCloseOutcome> {
  const isOpen = isOpenIn(deps.getState)
  const ref = takeClosedSession(target, isOpen)
  if (!ref || !(await waitForClosedSession(ref)) || isOpen(ref)) return 'nothing'
  return resumeClosedSession(deps, ref) ? 'reopened' : 'declined'
}
