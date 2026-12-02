import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import type { AppDispatch, RootState } from '../store'
import { resumeFromHistory } from '../store/chatSlice'

/** Recheck a closed session on a click. A failed lookup is not proof of deletion.
 *  `superseded`: a later pick owns the pane (`stillCurrent`), so nothing was
 *  resumed and nothing failed. */
export async function openClosedSession(
  { key, title, leaveSplit }: { key: string; title: string; leaveSplit?: boolean },
  dispatch: AppDispatch,
  showActionError: (message: string) => void,
  stillCurrent?: () => boolean,
): Promise<'opened' | 'gone' | 'failed' | 'superseded'> {
  let row: Awaited<ReturnType<typeof api.sessionMeta>> | undefined
  try {
    row = await api.sessionMeta(key)
  } catch {
    row = undefined
  }
  if (stillCurrent?.() === false) return 'superseded'
  if (row === undefined) return 'failed'
  if (!row) {
    showActionError(i18nT('store.chatSlice.session_gone_open_failed_named', { name: title }))
    return 'gone'
  }
  // The resume payload keeps its raw title (the key when untitled), never the label.
  void dispatch(resumeFromHistory({ key: row.key, title: row.title || row.key, ...(leaveSplit !== undefined ? { leaveSplit } : {}) }))
  return 'opened'
}

/** True while the person has picked nothing since this call: no switch of
 *  theirs (`activeSlotMoves`), no open of theirs, the active session's
 *  included (`userOpen`), no session they asked for by a link or from another
 *  window and no foreground create they started (`pickedOpens`), no resume
 *  or fork (`requestBurst`), and no request made since that opened
 *  (`activatedRequestSeq`). A background create is not a pick, and neither
 *  is a move the chat page makes on its own: dropping a session its list
 *  lacks and its automatic switch (`activeSlotAutoMoves`), a re-read of the
 *  session on screen, or its automatic create. */
export function noLaterPick(getState: () => RootState): () => boolean {
  const at = getState().chat
  const seq = at.requestSeq ?? 0
  const moves = at.activeSlotMoves ?? 0
  const picks = at.pickedOpens ?? 0
  const burst = at.requestBurst ?? 0
  const opens = at.userOpen?.seq ?? 0
  return () => {
    const now = getState().chat
    return (now.activeSlotMoves ?? 0) === moves && (now.pickedOpens ?? 0) === picks
      && (now.requestBurst ?? 0) === burst
      && (now.userOpen?.seq ?? 0) === opens
      && (now.activatedRequestSeq ?? 0) <= seq
  }
}
