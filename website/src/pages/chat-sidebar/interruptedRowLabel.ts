/** The words on an interrupted session's sidebar line. */
import { i18nT } from '../../i18n/t'
import { useResumeAllWaiting } from '../../lib/resumeAllWaiting'
import { slotIsRemoteBound } from '../../store/dashboardSlice'
import type { Slot } from './types'

/** The interrupted line's label for *s*: "Sign-in needed" when the turn ended on
 *  a sign-in error, "Message failed" when it ended in another error, "Message
 *  interrupted" when a restart or a close cut it off.
 *
 *  A crew-bound row says only that the message failed: the sign-in is the other
 *  computer's, and the composer here offers no Resume (`selectContinuable` mirrors
 *  the server's `relay_archive_read_only` refusal). This shares `slotIsRemoteBound`
 *  with the composer, so the row and that gate give one answer.
 *
 *  While a Resume-all run this tab waits on has not reached the session yet,
 *  the line says it is waiting. */
export function useInterruptedRowLabel(s: Slot): string {
  // The gateway's flag (`resume_waiting`) never hides the sign-in: a chat that ended
  // on a sign-in error keeps naming it, as it does in a tab with no wait of its own.
  const waiting = useResumeAllWaiting(s.key) || (s.resume_waiting === true && !s.interrupted_by_sign_in)
  const remote = slotIsRemoteBound(s)
  const what = i18nT(s.interrupted_by_sign_in && !remote
    ? 'pages.chatSidebar.sign_in_needed'
    : s.interrupted_by_error || s.interrupted_by_sign_in ? 'pages.chatSidebar.message_failed' : 'pages.chatSidebar.message_interrupted')
  return waiting && !remote ? `${what} · ${i18nT('pages.chatSidebar.resume_all_waiting')}` : what
}
