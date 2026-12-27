import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import type { AppDispatch, RootState } from '../store'
import { resumeFromHistory, setAgentSwitchNotice, switchSlot } from '../store/chatSlice'
import { localCovered, setActiveId } from '../store/instancesSlice'
import { sessionKeyFrom, sessionShortNameFrom } from '../utils/sessionKeys'
import { isMissingSlotError } from '../utils/thunkError'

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

/**
 * Open the session a link names, leaving Split View so it is the one on screen.
 * Switch first: the roster can lag a session that was just opened (the Crew
 * Companion's "Open session"), so only the server's 404 says the slot is not
 * open. A full key that 404s may still be a closed session on disk, so it is
 * resumed as a closed-session chip does: probe the one key and tell a failed
 * lookup from a confirmed deletion. `gesture`: the person clicked the link in
 * this window (a note's link); otherwise it is a pick, a session they asked for
 * by a link or from another window (`useOpenInAppPath`).
 */
export function switchOrResumeLinkedSession(
  key: string,
  dispatch: AppDispatch,
  getState: () => RootState,
  { gesture = false, identity = '' }: { gesture?: boolean; identity?: string } = {},
): void {
  // Not every slot key is `chat-<n>-<ts>`: a cron job's tab (`cron-<job id>`, or a
  // per-run `cron-<job id>-<run>`) is a closed session on disk too, and the
  // session lookup resolves any exact slot name to its transcript. Only a short
  // name (`chat-7`) is not an exact key, so only it is not probed.
  const exact = key.trim()
  const closedKey = sessionKeyFrom(exact) ?? (exact && sessionShortNameFrom(exact) === null ? exact : null)
  const switching = dispatch(switchSlot({ key, announceOnMissing: true, quietOnMissing: closedKey !== null || identity !== '', leaveSplit: true, ...(gesture ? { gesture: true } : { pick: true }), ...(identity ? { identity } : {}) }))
  // Taken once the link's own switch has started, so that pick is the baseline.
  const noLater = noLaterPick(getState)
  void switching.then(action => {
    if ((!closedKey && !identity) || !switchSlot.rejected.match(action) || !action.payload || !isMissingSlotError(action.payload)) return
    // A later pick supersedes the link. The chat page's own moves do not.
    if (!noLater()) return
    const showActionError = (message: string) => {
      // The notice is drawn in the local Crew, which a Remote Crew pane covers.
      if (localCovered(getState())) dispatch(setActiveId(null))
      dispatch(setAgentSwitchNotice({ message, error: true }))
    }
    // A link to one live conversation (`identity`) is never brought back once closed.
    if (identity || !closedKey) { showActionError(i18nT('store.chatSlice.session_closed_find_in_older_sessions')); return }
    void openClosedSession({ key: closedKey, title: closedKey, leaveSplit: true }, dispatch, showActionError, noLater).then(outcome => {
      if (outcome === 'failed' && noLater()) {
        showActionError(i18nT('components.markdownRenderer.closed_session_open_failed', { name: closedKey }))
      }
    })
  })
}
