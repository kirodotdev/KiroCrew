/**
 * One system notification for a request the person was not watching: it is done, it did
 * not finish, or it waits for them.
 *
 * A request is all of the panel's live span: its turn, the asks that joined it and its
 * helpers. It tells of one that has gone on for RUN_NOTICE_MS, never of the person's own
 * Stop, and only while no window of the app is in front. A request that ended is not told
 * where its opened run shows. The words are always the same three lines: the title of a
 * request, its reply and what was typed can all be private, and a notification can show on
 * a locked or a shared screen. Its tag keeps one on the screen, so a later word of the same
 * request takes the place of the one before. Do Not Disturb holds back only "done". A
 * click brings the panel up on that run. Nothing here asks for the permission.
 */
import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { NOTIFICATION_DND_KEY, dndActive, type NotificationDnd } from '../../hooks/useNotificationDnd'
import { isWindowAway } from '../../hooks/windowAway'
import { nativeNotificationPermitted, postNativeNotification } from '../../lib/nativeNotify'
import { i18nT } from '../../i18n/t'
import type { IslandEnding } from './useIslandView'

/** How long a request goes on before its end is worth a notification. */
export const RUN_NOTICE_MS = 30_000
export const RUN_NOTICE_TAG = 'kirocrew-desktop-agent'

type Notice = Exclude<IslandEnding, 'stopped'>

const said = (notice: Notice): string => {
  switch (notice) {
    case 'done': return i18nT('desktopAgent.panel.notice_done')
    case 'not-done': return i18nT('desktopAgent.panel.notice_not_done')
    case 'needs-you': return i18nT('desktopAgent.panel.notice_needs_you')
  }
}

/** No window of the app has the keys. An app from before `appInFront` tells only of this one. */
async function appAway(): Promise<boolean> {
  const inFront = desktopAgentBridge()?.appInFront
  try {
    return inFront ? !(await inFront()) : isWindowAway()
  } catch {
    return isWindowAway()
  }
}

export interface RunNoticeInputs {
  live: boolean
  /** A card or a question waits for the person. */
  waits: boolean
  /** How the run on the panel ended, while the person has not seen it. */
  unread: IslandEnding | null
}

export function useRunNotice({ live, waits, unread }: RunNoticeInputs): void {
  const queryClient = useQueryClient()
  const began = useRef<number | null>(null)
  const told = useRef<Notice | null>(null)
  useEffect(() => { if (live) began.current = Date.now() }, [live])

  // What waits comes first, also once the turn is over: a question can end it.
  const notice: Notice | null = waits ? 'needs-you' : live || unread === 'stopped' ? null : unread
  useEffect(() => {
    if (!notice) {
      told.current = null
      return
    }
    const start = began.current
    if (start === null) return
    const left = start + RUN_NOTICE_MS - Date.now()
    // A request that waits is told of once it has gone on long enough; a short one that is over, never.
    if (left > 0 && !live) return
    let over = false
    const timer = setTimeout(async () => {
      if (told.current === notice || !nativeNotificationPermitted()) return
      if (notice === 'done' && dndActive(queryClient.getQueryData<NotificationDnd>(NOTIFICATION_DND_KEY), Date.now())) return
      if (!(await appAway()) || over) return
      told.current = notice
      postNativeNotification(i18nT('desktopAgent.ask'), {
        body: said(notice),
        tag: RUN_NOTICE_TAG,
        onClick: () => { desktopAgentBridge()?.showPanel?.() },
      })
    }, Math.max(0, left))
    return () => { over = true; clearTimeout(timer) }
  }, [notice, live, queryClient])
}
