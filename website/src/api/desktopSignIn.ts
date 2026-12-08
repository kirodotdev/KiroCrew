/**
 * Signing the dashboard back in through the desktop app before the session
 * banner asks the person to run a command and paste a link.
 *
 * The desktop app runs the gateway, so it can mint a token for it and exchange
 * it in this window's own session (`electron/sign-in-again.js`): the gateway
 * sets the session cookie on that exchange and the page's next request is
 * signed in, with nothing reloaded. The page never sees the token; the bridge
 * answers two facts about the exchange. In a plain browser, and in a desktop
 * window on another machine's gateway, the bridge is absent and every caller
 * falls back at once to what it did before.
 *
 * One automatic try per expiry: the try is spent when it starts, and re-armed
 * only by a request that proves auth works again or by the person dismissing
 * the banner. Neither happens on its own while the session stays broken, so
 * repeated 403s reach the banner instead of minting again and again.
 *
 * Every caller that arrives while a try is out joins it, and the try owns its
 * one success step, so a burst of failures refetches once. A caller's fallback
 * runs only if the try failed AND nothing re-armed meanwhile: a refusal that
 * lands after another request already proved recovery changes nothing.
 */

import { registerModuleStateReset } from '../lib/moduleStateReset'

let attempt: Promise<boolean> | null = null
let spent = false
/** Bumped on every re-arm, so a caller can tell its expiry was superseded. */
let generation = 0
let onSignedIn: () => void = () => {}

function bridge(): Window['desktopSignInAPI'] | undefined {
  return typeof window === 'undefined' ? undefined : window.desktopSignInAPI
}

/**
 * What an accepted automatic sign-in does: `api/client.ts` installs the same
 * recovery a successful paste runs, minus the banner it never raised.
 */
export function installDesktopSignInRecovery(fn: () => void): void {
  onSignedIn = fn
}

/** The running try, a new one, or null when there is no app or the try is spent. */
function joinOrStart(): Promise<boolean> | null {
  const api = bridge()
  if (!api) return null
  if (attempt) return attempt
  if (spent) return null
  spent = true
  attempt = api
    .signInAgain()
    .then((r) => r?.tokenAccepted === true, () => false)
    .then((ok) => {
      if (ok) onSignedIn()
      return ok
    })
    .finally(() => {
      attempt = null
    })
  return attempt
}

/**
 * A request proved auth works again, or the person dismissed the banner: the
 * next expiry gets its own automatic try. An automatic sign-in does not count by
 * itself; only the 2xx its refetch brings does, so an exchange that is accepted
 * without restoring requests reaches the banner on the next 403.
 */
export function rearmDesktopSignIn(): void {
  spent = false
  generation += 1
}

/**
 * Let the desktop app sign this page in, once per expiry, and run *fallback*
 * only if it cannot. Without the app, or with this expiry's try spent,
 * *fallback* runs at once. *signedIn* runs for this caller after an accepted
 * try, beside the shared recovery.
 */
export function signInOrElse(fallback: () => void, signedIn?: () => void): void {
  const pending = joinOrStart()
  if (!pending) {
    fallback()
    return
  }
  const at = generation
  void pending.then((ok) => {
    if (ok) signedIn?.()
    else if (generation === at) fallback()
  })
}

/** Test-only: forget this module's per-expiry state between cases. */
export function __resetDesktopSignInForTests(): void {
  attempt = null
  spent = false
  generation += 1
}
registerModuleStateReset(__resetDesktopSignInForTests)
