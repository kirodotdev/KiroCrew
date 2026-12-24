import { useState, useSyncExternalStore } from 'react'

import {
  getAnnouncedOutage,
  getQuietOutage,
  isOutageMessage,
  isQueryReadMessage,
  outageInProgress,
  subscribeTransportOutage,
} from '../api/transportHealth'

/**
 * What a notice does while the ConnectionBanner says the gateway cannot be reached:
 *
 * - `hidden`: it is known to be a page's own read (`read`, or a query's failure
 *   marked by `markQueryRead`) and it appeared during this outage. The banner
 *   says it, so nothing is drawn, until OUTAGE_SETTLE_MS after the return.
 * - `waits`: its message is a read's that the outage recorded, but nothing says
 *   whether a person asked for it, so the notice becomes the quiet wait line.
 * - `shown`: everything else. `read={false}` always lands here.
 *
 * "Appeared" counts from when this message first showed, so a failure from
 * before the outage, or from after it, keeps its card.
 */
export function useOutageStand(message: string | null | undefined, read?: boolean): 'shown' | 'waits' | 'hidden' {
  const quiet = useSyncExternalStore(subscribeTransportOutage, getQuietOutage)
  const announced = useSyncExternalStore(subscribeTransportOutage, getAnnouncedOutage)
  const [seen, setSeen] = useState(() => ({ message, during: outageInProgress() }))
  let { during } = seen
  if (seen.message !== message) {
    during = outageInProgress()
    setSeen({ message, during })
  }
  if (!message || read === false) return 'shown'
  if (quiet !== 0 && during === quiet && (read || isQueryReadMessage(message))) return 'hidden'
  return isOutageMessage(announced, message) ? 'waits' : 'shown'
}

/**
 * For a frame, a row or a stand-in that exists only for one notice: true while
 * that notice is hidden. Pass the notice's own `message` (falsy when it has none)
 * and `read`.
 */
export const useNoticeHidden = (message: string | null | undefined, read?: boolean): boolean =>
  useOutageStand(message, read) === 'hidden'
