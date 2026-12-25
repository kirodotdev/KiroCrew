import { useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAppDispatch, useAppStore } from '../../store'
import { switchOrResumeLinkedSession } from '../../lib/openClosedSession'
import { sessionShortNameFrom } from '../../utils/sessionKeys'
import { chatDeepLinkSlot } from '../../utils/navIntent'

/** The local session a note's `/chat?sid=` link names, or '' for any other
 *  link. A crew address (`/chat?crew=`) names a remote crew's session, which the
 *  chat page opens in the crew window, so it names no local session here. A
 *  short name (`?sid=chat-7`) is not a slot key either: the chat page resolves
 *  it against the roster and the transcripts on disk, so it is left to the page.
 *  shortcut: from an already-open chat a short-name link is not re-resolved (the
 *  page resolves `?sid=` only while it mounts); upgrade if notes carry short names. */
export function noteLinkLocalSlot(url: string): string {
  const slotKey = chatDeepLinkSlot(url)
  if (!slotKey || sessionShortNameFrom(slotKey) !== null) return ''
  try {
    return new URL(url, 'http://dashboard.invalid').searchParams.has('crew') ? '' : slotKey
  } catch {
    return ''
  }
}

/**
 * Open a note's dashboard link, as the bell feed and inbox, the banner and the
 * detail panel do. The link is navigated to as written, so the rest of its query (a
 * session link's `prefill`, a crew address's `crewSid`) reaches the page it
 * names. A local session link first opens that session the way an in-app link
 * does (`switchOrResumeLinkedSession`), because ChatPage reads `?sid=` only while
 * it mounts: it leaves Split View, and a chat closed since the note was posted is
 * resumed rather than announced as deleted. The click is the person's own, so
 * it opens as a gesture. The caller runs this inside `useGuardedLeave`, which
 * asks the page on screen.
 */
export function useOpenNoteLink(): (url: string) => void {
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  const appStore = useAppStore()
  return useCallback((url: string) => {
    const slotKey = noteLinkLocalSlot(url)
    if (slotKey) switchOrResumeLinkedSession(slotKey, dispatch, appStore.getState, { gesture: true })
    navigate(url)
  }, [navigate, dispatch, appStore])
}
