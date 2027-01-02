/**
 * The open chat's newest page, asked for before the bundle loads.
 *
 * `index.html` asks for it beside the session list, so the chat a load opens is on its
 * way while the scripts still are. It is the same request `newestSlotDetail`
 * (`client/chat.ts`) makes for a chat this page holds nothing of, on the same route and
 * with the same cookie, and that read takes this answer in place of its own.
 */
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { sessionRotations } from './refreshOnce'
import { saysSessionExpired } from './sessionExpirySignal'

export interface EarlyChat {
  key: string
  /** The query it was asked with. An answer to any other question is not used. */
  query: string
  answer: Promise<Response>
  /** Ends the request and the read of its body. */
  stop?: () => void
}

type EarlyWindow = Window & { __mcFirstChat?: EarlyChat }

/** The chat whose early page was taken and has not been read again since. */
let taken: string | null = null
/** How often the sign-in had been renewed when this page began. */
let renewedBefore = sessionRotations()
registerModuleStateReset(() => { taken = null; renewedBefore = sessionRotations() })

/** The early request itself, while nobody has taken its answer. */
export const earlyChat = (): EarlyChat | undefined => (window as EarlyWindow).__mcFirstChat

/** The early request for *query* about *slot*, once, or null. The first chat asked for
 *  settles it: an early page of another chat is dropped, never kept for later. */
export function takeEarlyChat(slot: string, query: string): EarlyChat | null {
  const early = earlyChat()
  if (!early) return null
  ;(window as EarlyWindow).__mcFirstChat = undefined
  if (early.key !== slot || early.query !== query) return null
  taken = slot
  return early
}

/** Whether *answer* refuses the early request over a sign-in that ran out and that this page
 *  has not renewed yet. One renewed since is good for the next request. */
export const earlyNeedsRenewal = (answer: Response): boolean =>
  saysSessionExpired(answer) && sessionRotations() === renewedBefore

/** Whether *slot* shows its early page still. That page is older than this page's
 *  socket, so a row written in between reached nobody here. */
export const showsEarlyChat = (slot: string): boolean => taken === slot

/** `showsEarlyChat`, true once: the check of *slot* is done. */
export function spendEarlyChat(slot: string): boolean {
  if (taken !== slot) return false
  taken = null
  return true
}
