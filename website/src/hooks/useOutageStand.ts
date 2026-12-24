import { useState, useSyncExternalStore } from 'react'

import {
  getAnnouncedOutage,
  getQuietOutage,
  isOutageMessage,
  outageInProgress,
  subscribeTransportOutage,
} from '../api/transportHealth'

/**
 * What a notice does while the ConnectionBanner says the gateway cannot be reached:
 *
 * - `hidden`: it says `read` (a page's own read) and it appeared during this
 *   outage. The banner says it, so nothing is drawn, until OUTAGE_SETTLE_MS after
 *   the return.
 * - `waits`: its message is a read's that the outage recorded, but nothing says
 *   whether a person asked for it, so the notice becomes the quiet wait line.
 * - `shown`: everything else. `read={false}` always lands here.
 *
 * "Appeared" counts from when this message first showed, so a failure from after
 * the outage keeps its card, and so does one from before it, also when its read
 * is tried again meanwhile.
 *
 * shortcut: that memory is the mounted notice's own. One mounted again during the
 * outage counts as new, so it hides until the return; keep it per message in a
 * module if that is ever reported.
 */
export function useOutageStand(message: string | null | undefined, read?: boolean): 'shown' | 'waits' | 'hidden' {
  const quiet = useSyncExternalStore(subscribeTransportOutage, getQuietOutage)
  const announced = useSyncExternalStore(subscribeTransportOutage, getAnnouncedOutage)
  // `keeps`: the outage this notice was already on screen for when it began.
  const [seen, setSeen] = useState(() => ({ message, during: outageInProgress(), keeps: 0 }))
  let { during } = seen
  if (seen.message !== message) {
    const now = outageInProgress()
    // Back in reach, so the next failure is a new one.
    const keeps = seen.message && seen.during !== now ? now : now && seen.keeps
    during = keeps === now ? 0 : now
    setSeen({ message, during, keeps })
  }
  if (!message || read === false) return 'shown'
  if (read && quiet !== 0 && during === quiet) return 'hidden'
  return isOutageMessage(announced, message) ? 'waits' : 'shown'
}

/**
 * For a frame, a row or a stand-in that exists only for one notice: true while
 * that notice is hidden. Pass the notice's own `message` (falsy when it has none)
 * and `read`.
 */
export const useNoticeHidden = (message: string | null | undefined, read?: boolean): boolean =>
  useOutageStand(message, read) === 'hidden'
