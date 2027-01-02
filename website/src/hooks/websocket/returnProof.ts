/**
 * A page that comes back proves its socket at once.
 *
 * A phone that leaves the page (an approval in another app, a locked screen)
 * often loses the socket without a close, and one that did close may be waiting
 * out a backoff. Frames sent once are lost meanwhile: a browser sign-in sheet
 * showed up to 20 s late, and one already finished stayed as long. The silence
 * watchdog alone waits that window out again after each return, because a quiet
 * socket is no proof by itself. So ask: the gateway answers a live socket within
 * one round trip, and no answer means it is gone.
 */
import { onPageReturn } from './paneResync'

/** How long a live socket may take to answer after the return. */
export const RETURN_PROOF_MS = 3_000

export interface ReturnProofHost {
  isOpen: () => boolean
  /** Send something the gateway always answers. */
  ask: () => void
  /** The socket is open and did not answer. */
  onDead: () => void
  /** No socket is open: bring its pending reconnect forward. */
  onClosed: () => void
  now?: () => number
}

export interface ReturnProof {
  /** Any frame on the live socket is an answer, and so is a new socket. */
  noteFrame(): void
  /** The gateway answered the very question. One that never does (an older one, or the
   *  capability switched off) is not taken for dead when it stays quiet. */
  noteAnswer(): void
  /** A new socket, perhaps of another gateway: what the last one could do says nothing. */
  noteOpen(): void
  detach(): void
}

/** Listen for the page coming back after a hide long enough to have lost a frame. */
export function attachReturnProof(host: ReturnProofHost): ReturnProof {
  let timer: ReturnType<typeof setTimeout> | undefined
  let answers = false
  const noteFrame = () => { clearTimeout(timer); timer = undefined }

  const prove = () => {
    noteFrame()
    if (!host.isOpen()) { host.onClosed(); return }
    if (answers) timer = setTimeout(() => {
      timer = undefined
      // Hidden again: the next return asks afresh.
      if (!document.hidden && host.isOpen()) host.onDead()
    }, RETURN_PROOF_MS)
    host.ask()
  }
  const stop = onPageReturn(prove, host.now)
  return {
    noteFrame,
    noteAnswer: () => { answers = true },
    noteOpen: () => { answers = false; noteFrame() },
    detach() {
      noteFrame()
      stop()
    },
  }
}
