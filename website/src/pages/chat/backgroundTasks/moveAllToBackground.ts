/**
 * The `move-to-background` shortcut: move every running shell call of the
 * open chat's turn to the background at once, as kiro-cli's Ctrl+B with an
 * empty prompt does. Each call goes through the same route as a tool row's
 * Move to background (`backgroundTaskMove`); the tasks arrive on the live
 * channel, and the shell notice says what happened.
 *
 * The keyboard handler asks through `requestMoveToBackground`
 * (`lib/moveToBackgroundShortcut.ts`); the main chat's message box answers
 * through {@link useMoveToBackgroundShortcut} only
 * while the chat's engine can move a call, so with the Feature Preview off (or
 * on any other engine) the chord is not claimed and does what it does on main.
 */
import { useEffect, useRef } from 'react'
import { api } from '../../../api/client'
import type { BackgroundTask } from '../../../api/client/backgroundTasks'
import { useAppDispatch, useAppStore, type RootState } from '../../../store'
import { setAgentSwitchNotice } from '../../../store/chatSlice'
import type { AgentSwitchNotice } from '../../../utils/agentSwitchFeedback'
import { i18nT } from '../../../i18n/t'
import type { ToolActivity } from '../../../types'
import { toolReturned } from '../../../utils/toolReturned'
import { answerMoveToBackground } from '../../../lib/moveToBackgroundShortcut'
import { useBackgroundTasks } from './backgroundTasksData'

/** The tool-log entries of *log* that are a running shell call no task holds yet,
 *  newest entry per call, in log order. A call waiting for its approval is
 *  left out: the engine cannot move it (`not_movable`). */
export function runningShellCallIds(log: readonly ToolActivity[], tasks: readonly BackgroundTask[]): string[] {
  const moved = new Set(tasks.map(t => t.tool_call_id).filter((id): id is string => !!id))
  const latest = new Map<string, ToolActivity>()
  for (const e of log) if (e.tool_call_id) latest.set(e.tool_call_id, e)
  const out: string[] = []
  for (const [id, e] of latest) {
    const shell = e.is_shell === true || e.kind === 'execute'
    if (!shell || moved.has(id) || e.rejected || e.turn_ended || e.approval_id || toolReturned(e)) continue
    out.push(id)
  }
  return out
}

/** Move each of *ids* in *slot* through the tool row's route; the notice that
 *  says what happened. A failure is an error notice, with the hand-off to the
 *  agent, and is told even when another call moved: it can still hold the turn. */
export async function moveCalls(slot: string, ids: readonly string[]): Promise<string | AgentSwitchNotice> {
  const results = await Promise.allSettled(ids.map(id => api.backgroundTaskMove(slot, id)))
  const moved = results.some(r => r.status === 'fulfilled' && r.value?.outcome === 'moved')
  // A call the engine refused to move (`not_movable`) still holds the turn; one that
  // `ended` first does not.
  const failed = results.some(r => r.status === 'rejected' || r.value?.outcome === 'move_failed' || r.value?.outcome === 'not_movable')
  const notice = moved && failed
    ? i18nT('pages.chat.backgroundTasks.move_all_partial')
    : moved ? i18nT('pages.chat.backgroundTasks.move_all_moved')
      : failed ? i18nT('pages.chat.backgroundTasks.move_all_failed') : i18nT('pages.chat.backgroundTasks.move_all_none')
  return failed ? { message: notice, error: true } : notice
}

function toolLogOf(s: RootState, slot: string): readonly ToolActivity[] {
  return slot === s.chat.activeSlot ? s.chat.toolLog : (s.chat.slotActivity[slot]?.toolLog ?? [])
}

/** Answer the shortcut for *slot* while its engine can move a call; `null`
 *  answers nothing. Called by the one composer that owns the chord: the main
 *  chat's, or in split view the grid's focused pane (`ChatPane`). */
export function useMoveToBackgroundShortcut(slot: string | null): void {
  const list = useBackgroundTasks(slot)
  const store = useAppStore()
  const dispatch = useAppDispatch()
  const tasks = useRef<readonly BackgroundTask[]>([])
  tasks.current = list?.tasks ?? []
  const canMove = !!slot && !!list?.enabled && !!list.actions.move
  useEffect(() => {
    if (!canMove || !slot) return
    // The banner is shared: a closed chat's Undo on it keeps its place, since a
    // move's feedback must not take away a button the person can still press.
    const publish = (notice: string | AgentSwitchNotice) => {
      if (store.getState().chat.agentSwitchNotice?.undoClose) return
      dispatch(setAgentSwitchNotice(notice))
    }
    const answer = () => {
      const ids = runningShellCallIds(toolLogOf(store.getState(), slot), tasks.current)
      if (ids.length === 0) {
        publish(i18nT('pages.chat.backgroundTasks.move_all_none'))
        return
      }
      // A newer notice published while the moves run keeps its place; one that
      // was only cleared meanwhile (its timer, Dismiss) does not hide the result.
      const before = store.getState().chat.agentSwitchNotice
      void moveCalls(slot, ids).then(notice => {
        const now = store.getState().chat.agentSwitchNotice
        if (now !== null && now !== before) return
        publish(notice)
      })
    }
    return answerMoveToBackground(answer)
  }, [canMove, slot, store, dispatch])
}
