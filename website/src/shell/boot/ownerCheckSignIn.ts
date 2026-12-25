import { useEffect, useRef, useState } from 'react'

/**
 * Who refused a read, and so which banner says it: the gateway, whose
 * session-expired banner asks for a sign-in (`sign-in`), or a proxy in front of
 * it, whose banner asks for a reload (`proxy`). The two share one element and
 * one latch in `api/client`, so being up is not enough to tell which is shown.
 */
export type AuthRefusal = 'sign-in' | 'proxy'

/** The owner check's read, as `useViewerIsNotOwner` answers it. */
interface OwnerCheckRead {
  /** Who refused the read, when it failed on a refusal (`AuthRefusal`). */
  refusal: AuthRefusal | null
  /** A read of the check is in flight. */
  fetching: boolean
  /** Read the check again (react-query's `refetch`, stable across renders). */
  retry: (options?: { cancelRefetch?: boolean }) => Promise<unknown>
}

/**
 * The auth banner on screen and the refusal it says, or null with none up.
 * Read off the element, as `KiroPrerequisiteGate` does, so a suite that mocks
 * `api/client` wholesale is read the same way. The client puts the element in
 * place before the refused read rejects, so a render of that failure sees it.
 */
export function shownAuthBanner(): AuthRefusal | null {
  if (typeof document === 'undefined') return null
  const el = document.getElementById('mc-session-expired')
  if (!el) return null
  return el.dataset.variant === 'edge-challenge' ? 'proxy' : 'sign-in'
}

/**
 * Whether the auth banner already says why the first-run owner check failed,
 * so first run's on-hold notice stays away; and the re-read that follows a
 * sign-in.
 *
 * One refusal lasts until the check settles without one. A read again in
 * flight does not end it: react-query clears a failed read's error while it
 * refetches, and the refusal is still there when that read is refused too.
 *
 * A banner covers a refusal of its own kind once it has been up during it, or
 * during the read it answers, and keeps covering it after the reader closes it
 * with its X, since the session is as broken as it was. Every other failure keeps the notice and its Try again,
 * since nothing else says it:
 * - a refusal no banner covered (its renewal failed for a cause that raises
 *   none, such as a 429 or a gateway restart);
 * - a check that failed for another cause (a proxy's 502, say) while a banner
 *   is up for some other read;
 * - a gateway sign-in refusal while the proxy's reload banner is up: that
 *   banner names neither the cause nor a way to sign in.
 *
 * The check is read again when the sign-in works:
 * - A sign-in or token through the banner (`mc-auth-recovered`) during a
 *   refusal reads it afresh. A read still out then was sent under the old
 *   sign-in, and react-query joins it rather than send a second while the
 *   check has no answer, so its refusal can land after the sign-in worked:
 *   the sign-in is owed a read, and a refusal from that read is read again.
 * - During a refusal, a rotation of the session, reactive or scheduled
 *   (`mc-auth-renewed`, from `refreshOnce`), wakes it once, and joins a read in flight,
 *   which already waits for that renewal (`readQueryAfterRenewal`). A rotation
 *   by a renewal the read stopped waiting on is the query's own to follow, since
 *   it can land before this listener is in place. A woken read
 *   the gateway refuses again starts a renewal of its own, so a gateway that
 *   keeps refusing after accepted renewals would otherwise keep the two going
 *   for as long as the page is open.
 */
export function useOwnerCheckSignIn(check: OwnerCheckRead, banner: AuthRefusal | null): boolean {
  const { refusal, fetching, retry } = check
  const [held, setHeld] = useState<{ kind: AuthRefusal | null; covered: boolean; seen: AuthRefusal | null }>(
    { kind: null, covered: false, seen: null },
  )
  const kind = refusal ?? (fetching ? held.kind : null)
  // The banner on screen while the read was out. The client starts no renewal
  // under it and hands the refusal back once the body is read, by which time
  // the reader may have closed it: it still said the cause.
  const seen = fetching ? (banner ?? held.seen) : refusal !== null ? held.seen : null
  const covered = kind !== null && ((held.kind === kind && held.covered) || banner === kind || seen === kind)
  if (kind !== held.kind || covered !== held.covered || seen !== held.seen) setHeld({ kind, covered, seen })
  const refused = kind !== null
  // What the check's read is doing at the last render, for the sign-in
  // listener, which stays in place from mount: a sign-in can land while the
  // first read is out, before any refusal is held.
  const now = useRef({ refused, fetching })
  useEffect(() => { now.current = { refused, fetching } })
  const signInOwed = useRef(false)
  useEffect(() => {
    const onRecovered = () => {
      if (now.current.fetching) signInOwed.current = true
      else if (now.current.refused) void retry()
    }
    window.addEventListener('mc-auth-recovered', onRecovered)
    return () => window.removeEventListener('mc-auth-recovered', onRecovered)
  }, [retry])
  useEffect(() => {
    if (fetching || !signInOwed.current) return
    signInOwed.current = false
    if (refusal !== null) void retry()
  }, [fetching, refusal, retry])
  useEffect(() => {
    if (!refused) return
    let renewalSpent = false
    const onRenewed = () => {
      if (renewalSpent) return
      renewalSpent = true
      void retry({ cancelRefetch: false })
    }
    window.addEventListener('mc-auth-renewed', onRenewed)
    return () => window.removeEventListener('mc-auth-renewed', onRenewed)
  }, [refused, retry])
  return covered
}
