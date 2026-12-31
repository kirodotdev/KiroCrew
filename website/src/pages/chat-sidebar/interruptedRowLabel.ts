/** The words on an interrupted session's sidebar line. */
import { i18nT } from '../../i18n/t'
import { useResumeAllWaiting } from '../../lib/resumeAllWaiting'
import { slotIsRemoteBound } from '../../store/dashboardSlice'
import type { Slot } from './types'

/** The interrupted line's label for *s*: "Message failed" when the turn ended in
 *  an error, "Message interrupted" when a restart or a close cut it off.
 *
 *  A turn that ended on a sign-in error names the sign-in first, then Resume, as
 *  the composer's hint does; it stays true once the sign-in lands. A crew-bound row must not name Resume: the composer offers no such control
 *  there (`selectContinuable` mirrors the server's `relay_archive_read_only`
 *  refusal), so the instruction would point at a button that is not on screen.
 *  The interruption is still real and still needs the marker; only the
 *  instruction is dropped. This shares `slotIsRemoteBound` with the composer
 *  deliberately: the row and that gate answer the SAME question, so one
 *  spelling keeps the label from drifting if the server's refusal is ever keyed
 *  elsewhere.
 *
 *  While a Resume-all run this tab waits on has not reached the session yet,
 *  the line says it is waiting. */
export function useInterruptedRowLabel(s: Slot): string {
  // The gateway's flag (`resume_waiting`) never hides the sign-in instruction: a
  // chat that ended on a sign-in error keeps naming the sign-in first (decision
  // 2026-11-11), as it does in a tab with no wait of its own.
  const waiting = useResumeAllWaiting(s.key) || (s.resume_waiting === true && !s.interrupted_by_sign_in)
  const what = s.interrupted_by_sign_in
    ? i18nT('pages.chat.recoveryCard.turn_interrupted')
    : i18nT(s.interrupted_by_error ? 'pages.chatSidebar.message_failed' : 'pages.chatSidebar.message_interrupted')
  const next = waiting
    ? i18nT('pages.chatSidebar.resume_all_waiting')
    : s.interrupted_by_sign_in ? i18nT('pages.chatSidebar.sign_in_then_resume') : ''
  const label = slotIsRemoteBound(s) || !next ? what : `${what} · ${next}`
  return label
}
