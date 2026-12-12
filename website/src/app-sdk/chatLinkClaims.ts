/**
 * `useClaimChatLinks`: an app's routed page, while it is on screen, handles a
 * dashboard chat link a hover card opens (`/chat?sid=<key>`) itself, for example
 * by showing that chat in its own `ChatEmbed`, instead of the window moving to
 * `/chat`.
 *
 * The card's link bridge (`useFrameLinkBridge` in `LinkPreviewLayer`) runs its
 * gesture and tie checks first and skips every claim for a click that asks for a
 * new tab. Only then does `claimChatLink` parse the URL the way the in-app
 * navigator does (`chatLinkSessionKey`) and hand a claimant the session key,
 * never the URL.
 */
import { createContext, useContext, useEffect, useState } from 'react'

import { registerModuleStateReset } from '../lib/moduleStateReset'
import { chatLinkSessionKey } from '../utils/internalNav'

/** Return `true` when the page handled the chat; anything else opens the link as usual. */
export type ChatLinkClaim = (sessionKey: string) => boolean

/** Whether the surface may claim chat links: AppHost sets it for a routed page on screen. Host-side. */
export const ChatLinkClaimContext = createContext<boolean>(false)

const claimants: Array<{ current: ChatLinkClaim | null | undefined }> = []

/**
 * Handle chat links opened from a hover card while this page is on screen.
 * Pass `null` to stop. Returns whether the claim is registered: false on a
 * side-panel tab, a desktop window, a startup module or a hidden page.
 */
export function useClaimChatLinks(claim: ChatLinkClaim | null | undefined): boolean {
  const allowed = useContext(ChatLinkClaimContext)
  const [holder] = useState<{ current: ChatLinkClaim | null | undefined }>(() => ({ current: claim }))
  holder.current = claim
  const on = allowed && typeof claim === 'function'
  useEffect(() => {
    if (!on) return
    claimants.push(holder)
    return () => {
      const at = claimants.lastIndexOf(holder)
      if (at >= 0) claimants.splice(at, 1)
    }
  }, [on, holder])
  return on
}

/**
 * Offer `url` to the registered claimants, newest first. True when one took it.
 * A URL that is not an in-app chat link, a claimant that throws and a claimant
 * that returns anything but `true` all leave the link to the bridge's next step.
 */
export function claimChatLink(url: string): boolean {
  if (claimants.length === 0) return false
  const sessionKey = chatLinkSessionKey(url)
  if (!sessionKey) return false
  for (const holder of [...claimants].reverse()) {
    const claim = holder.current
    if (typeof claim !== 'function') continue
    try {
      if (claim(sessionKey) === true) return true
    } catch (error) {
      // eslint-disable-next-line no-console -- an app's claim failing is otherwise silent; the link opens as usual
      console.warn('[app-sdk] a chat-link claim threw; the link opens as usual', error)
    }
  }
  return false
}

/** Test seam: no page claims, as at load. */
function __resetChatLinkClaimsForTests(): void {
  claimants.length = 0
}
registerModuleStateReset(__resetChatLinkClaimsForTests)
