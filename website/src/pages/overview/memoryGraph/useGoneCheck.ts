/**
 * The Graph tab's check for memories forgotten anywhere (the Memories tab, an
 * agent, another tab or device): once as soon as each new picture is drawn, then every
 * MEMORY_PAGE_POLL_MS while the page is shown. A check reads one overview, never
 * the picture (`useGraphPicture`'s `checkGone`, which takes each id out).
 */
import { useEffect, useRef } from 'react'
import { pollWhileVisible } from '../../../lib/pollWhileVisible'
import { MEMORY_PAGE_POLL_MS } from '../memoryPage/useReturnCount'

export function useGoneCheck(
  drawn: boolean,
  store: string,
  /** Moves with each new picture (a swap, a drop): the check runs at once on it. */
  checks: number,
  check: () => Promise<string[] | null | undefined>,
  onGone: (ids: string[]) => void,
): void {
  const calls = useRef({ check, onGone })
  calls.current = { check, onGone }
  useEffect(() => {
    if (!drawn) return
    const run = () => {
      void calls.current.check().then(ids => { if (ids?.length) calls.current.onGone(ids) })
    }
    run()
    return pollWhileVisible(run, MEMORY_PAGE_POLL_MS)
  }, [drawn, store, checks])
}
