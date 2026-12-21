import { registerModuleStateReset } from '../lib/moduleStateReset'
import { isGatewayConnected, subscribeGatewayConnected } from '../utils/errorReport'

/**
 * Reads that went out and have no answer yet, each with the function that sends it again.
 *
 * A phone that loses signal leaves its reads hanging on connections that are gone. They
 * never answer, and each one keeps its place in the read gate, so the reads after them
 * never go out either. When the socket reconnects, `resendReadsAfterReconnect` gives up
 * each such read and sends it again, inside the same call: the caller gets the new answer
 * and never sees the first one end. A read counts as answered once its headers arrive.
 *
 * The browser may hand a read sent again to an idle connection that died in the same
 * drop, where it hangs too. So a read sent again that has no answer in
 * `RESENT_READ_ANSWER_MS` is sent once more (giving it up closes that connection), and
 * the last of `RESENT_READ_SENDS` sends waits as long as it takes. A resent read that
 * fails to reach the gateway waits for it to be back if it is offline, and is otherwise
 * sent again within the same budget.
 * shortcut: a body that stops halfway is not sent again; it holds its gate place until
 * the browser drops it. Upgrade if a measurement shows bodies stalling mid-way.
 */
const readsOut = new Set<() => void>()
/** A page answers in well under 1 s on a live link, and a busy gateway stalls 1-2 s. */
const RESENT_READ_ANSWER_MS = 3_000
const RESENT_READ_SENDS = 3
registerModuleStateReset(() => readsOut.clear())

/** The socket reconnected: send again every read that went out before and has not answered. */
export function resendReadsAfterReconnect(): void {
  const out = [...readsOut]
  readsOut.clear()
  for (const giveUp of out) giveUp()
}

/** Send a read that `resendReadsAfterReconnect` can send again. The caller's own abort still
 *  ends it. *sendsLeft* counts the sends still allowed after this one since the last
 *  reconnect; while it is above 0, this send is given up when it has no answer in time.
 *  A send that a reconnect made (*resent*) and that fails to reach the gateway at all
 *  waits for the gateway to be back while it is offline (the link dropped again), and
 *  while it is up is sent again until *sendsLeft* runs out, then fails its caller. */
export function sendResendable(input: string, init: RequestInit | undefined, send: (input: string, init?: RequestInit) => Promise<Response>, sendsLeft = 0, resent = false): Promise<Response> {
  // Only a real signal is relayed (a test may pass a placeholder in its place).
  const outer = typeof init?.signal?.addEventListener === 'function' ? init.signal : undefined
  const ac = new AbortController()
  const relay = () => ac.abort(outer?.reason)
  if (outer?.aborted) ac.abort(outer.reason)
  else outer?.addEventListener('abort', relay, { once: true })
  let next: number | null = null
  const giveUp = (left: number) => {
    next = left
    ac.abort(new DOMException('sent again', 'AbortError'))
  }
  const reconnected = () => giveUp(RESENT_READ_SENDS - 1)
  readsOut.add(reconnected)
  const timer = sendsLeft > 0 ? setTimeout(() => giveUp(sendsLeft - 1), RESENT_READ_ANSWER_MS) : undefined
  // Once the headers arrive the read is no longer sent again, but the caller's abort
  // (a deadline, a switch) must still reach the body, so `relay` stays on until then.
  const answered = () => {
    clearTimeout(timer)
    readsOut.delete(reconnected)
  }
  return send(input, { ...(init ?? {}), signal: ac.signal }).then(
    (r) => { answered(); return r },
    (error: unknown) => {
      answered()
      outer?.removeEventListener('abort', relay)
      if (outer?.aborted) throw error
      if (next !== null) return sendResendable(input, init, send, next, true)
      // fetch rejects with a TypeError when the request never reached the server. While
      // the gateway is offline the read waits for it to be back; while it is up (a dead
      // pooled connection reset at once) it is sent again within the same budget, and
      // past that the caller gets the failure as before.
      if (resent && error instanceof TypeError) {
        if (!isGatewayConnected()) return untilGatewayBack(input, init, send, outer)
        if (sendsLeft > 0) return sendResendable(input, init, send, sendsLeft - 1, true)
      }
      throw error
    },
  )
}

/** A resent read the link dropped again: sent once more at the next reconnect, or when
 *  the gateway is marked connected again, whichever comes first. */
function untilGatewayBack(input: string, init: RequestInit | undefined, send: (input: string, init?: RequestInit) => Promise<Response>, outer: AbortSignal | undefined): Promise<Response> {
  return new Promise<Response>((resolve, reject) => {
    let unsubscribe = () => {}
    const done = () => { readsOut.delete(wake); unsubscribe(); outer?.removeEventListener('abort', stop) }
    const stop = () => { done(); reject(outer?.reason) }
    const wake = () => {
      done()
      sendResendable(input, init, send, RESENT_READ_SENDS - 1, true).then(resolve, reject)
    }
    readsOut.add(wake)
    unsubscribe = subscribeGatewayConnected(() => { if (isGatewayConnected()) wake() })
    outer?.addEventListener('abort', stop, { once: true })
  })
}
