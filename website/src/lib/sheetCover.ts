/** Whether the bell sheet covers the chat transcript (its detail card; on a phone, the whole
 *  sheet), as the sheet's own `sheetCovers` reports it, and whether it holds a read: a banner
 *  tap that brings Local forward from under a remote Crew opens the card over the chat it
 *  uncovers, and the read rule waits for that card's close. With Local already in front the
 *  sheet holds no read. */
import { registerModuleStateReset } from './moduleStateReset'
let covers = false
let holds = false
const listeners = new Set<() => void>()
export const sheetCoversTranscript = (): boolean => covers
export const sheetHoldsRead = (): boolean => holds
/** *holdRead* marks the cover a remote-Crew uncover opened; the hold lasts until the cover goes. */
export function setSheetCoversTranscript(next: boolean, holdRead = false): void {
  const nextHolds = next && (holdRead || holds)
  if (next === covers && nextHolds === holds) return
  covers = next
  holds = nextHolds
  listeners.forEach(l => l())
}
export const subscribeSheetCover = (l: () => void): (() => void) => { listeners.add(l); return () => { listeners.delete(l) } }
registerModuleStateReset(() => { covers = false; holds = false })
