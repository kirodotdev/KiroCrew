import type { DeadlineClock, DeadlineClocks } from './withDeadline'
import { registerModuleStateReset } from './moduleStateReset'

/** The deadlines of the older pages in flight. While the gateway is offline a page
 *  cannot arrive, and the offline banner already says so, so their counts are held.
 *  The reconnect sends their reads again (`resendReadsAfterReconnect`) and each count
 *  starts over: the time the link was down is not the page being slow. */
export const olderPageDeadlines: DeadlineClocks = new Set<DeadlineClock>()
export function holdOlderPageDeadlines(): void {
  olderPageDeadlines.held = true
  for (const clock of [...olderPageDeadlines]) clock.hold()
}
export function restartOlderPageDeadlines(): void {
  olderPageDeadlines.held = false
  for (const clock of [...olderPageDeadlines]) clock.restart()
}
registerModuleStateReset(() => { olderPageDeadlines.clear(); olderPageDeadlines.held = false })
