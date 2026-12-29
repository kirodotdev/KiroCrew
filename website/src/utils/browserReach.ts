import type { KasLoginLoopbackSession } from '../api/client'

// A port that swallows the request must not hold the sign-in up. A refused one, the
// usual case behind an SSH forward, answers at once.
const REACH_TIMEOUT_MS = 3_000

/** This browser cannot reach the gateway's callback listener: they are on different computers. */
export class BrowserNotLocalError extends Error {}

/**
 * True when this browser reaches the listener the sign-in page will send it back to.
 * The gateway names the address, the redirect's own: `localhost` and `127.0.0.1` can
 * lead to different places. Only that gateway knows the value it answers, so another
 * program on that port of the user's own computer does not count (`auth/login/reach.py`).
 */
export async function browserReaches({ reach_url, reach_check }: KasLoginLoopbackSession): Promise<boolean> {
  if (!reach_check) return false
  try {
    const answer = await fetch(reach_url, {
      credentials: 'omit',
      cache: 'no-store',
      signal: AbortSignal.timeout(REACH_TIMEOUT_MS),
    })
    return answer.ok && (await answer.text()) === reach_check
  } catch {
    return false
  }
}
