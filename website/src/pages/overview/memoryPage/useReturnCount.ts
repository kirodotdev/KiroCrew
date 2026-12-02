import { useEffect, useState } from 'react'
import { pollWhileVisible } from '../../../lib/pollWhileVisible'

/** How often an open, shown Memory page re-reads its whole view for a change
 *  made elsewhere while the user stays on it. */
export const MEMORY_PAGE_POLL_MS = 30_000

/** Moves each time the page should re-read: every `ms` while the tab is shown,
 *  once when the tab is shown again (`pollWhileVisible`), and when the window is
 *  focused again after it lost focus.
 *
 *  Memory written outside the dashboard (`kirocrew learn remove`, `kirocrew
 *  memory backup`) sends the page no event, and the dashboard's queries never go
 *  stale on their own, so coming back, or a page left open, is the cue to
 *  re-read. A return counts once however many of the two events announce it. */
export function useReturnCount(ms: number = MEMORY_PAGE_POLL_MS): number {
  const [cues, setCues] = useState(0)
  useEffect(() => {
    let away = false
    let hidden = document.visibilityState === 'hidden'
    const cue = () => setCues(n => n + 1)
    const leave = () => { away = true }
    const back = () => {
      if (!away || document.visibilityState === 'hidden') return
      away = false
      cue()
    }
    // The tab shown again is a return `pollWhileVisible` already cues; a timer
    // tick is not, so only the reveal settles a blur's pending focus return.
    const seen = () => {
      const now = document.visibilityState === 'hidden'
      if (hidden && !now) away = false
      hidden = now
    }
    window.addEventListener('blur', leave)
    window.addEventListener('focus', back)
    document.addEventListener('visibilitychange', seen)
    const stop = pollWhileVisible(cue, ms)
    return () => {
      stop()
      window.removeEventListener('blur', leave)
      window.removeEventListener('focus', back)
      document.removeEventListener('visibilitychange', seen)
    }
  }, [ms])
  return cues
}
