import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import type { AppDispatch, RootState } from '../store'
import { resumeFromHistory } from '../store/chatSlice'

/** A closed-session chip's background lookup of one key (`ClosedSessionCtx.lookup`):
 *  null when no such session exists. A failed read rejects and shows nothing here,
 *  since the reader asked for nothing yet; the chip stays live and its click shows
 *  the inline notice. The title stays raw ('' when untitled): the chip caches the
 *  row for the page's life and localizes the label at render. */
export async function lookupClosedSession(key: string): Promise<{ key: string; title: string } | null> {
  const row = await api.sessionMeta(key)
  return row ? { key: row.key, title: row.title || '' } : null
}

/** Recheck a closed session on a click. A failed lookup is not proof of deletion.
 *  `confirm` is asked only once the session is known to exist, right before the
 *  resume. `superseded`: a later pick owns the pane (`stillCurrent`) or `confirm`
 *  said no, so nothing was resumed and nothing failed. */
export async function openClosedSession(
  { key, title, leaveSplit }: { key: string; title: string; leaveSplit?: boolean },
  dispatch: AppDispatch,
  showActionError: (message: string) => void,
  stillCurrent?: () => boolean,
  confirm?: () => Promise<boolean>,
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
  if (confirm && (!(await confirm()) || stillCurrent?.() === false)) return 'superseded'
  // The resume payload keeps its raw title (the key when untitled), never the label.
  void dispatch(resumeFromHistory({ key: row.key, title: row.title || row.key, ...(leaveSplit !== undefined ? { leaveSplit } : {}) }))
  return 'opened'
}

/** True while the person has picked nothing since this call: no switch of
 *  theirs (`activeSlotMoves`), no open of theirs, the active session's
 *  included (`userOpen`), no session they asked for by a link or from another
 *  window and no foreground create they started (`pickedOpens`), no resume
 *  or fork (`requestBurst`), no Crew tab (`instances.pickSeq`), and no
 *  request made since that opened (`activatedRequestSeq`). A background create is not a pick, and neither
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
  const crews = getState().instances.pickSeq ?? 0
  return () => {
    const now = getState().chat
    return (now.activeSlotMoves ?? 0) === moves && (now.pickedOpens ?? 0) === picks
      && (now.requestBurst ?? 0) === burst
      && (now.userOpen?.seq ?? 0) === opens
      && (getState().instances.pickSeq ?? 0) === crews
      && (now.activatedRequestSeq ?? 0) <= seq
  }
}
