/** Per-tab fold watch: tell the gateway which work boards this tab shows.
 *
 *  The socket declares `fold_delta.1` in `?caps=` (see `connection.ts`). A
 *  gateway that routes slot-fold frames by watch set answers with one
 *  `fold_hello` frame; only then does this tab send `fold_watch`, and again
 *  whenever the set of shown boards changes. A gateway that predates the
 *  capability sends no hello, so the tab sends nothing and keeps receiving
 *  every board's frames, as before. */
import type { QueryClient } from '@tanstack/react-query'
import { memberSlugOfSlot } from '../unreadOnAttention'
import { MEMBER_DASHBOARD_QUERY_PREFIX, SESSION_DASHBOARD_QUERY_PREFIX } from './serverState'

/** The frame a capable gateway sends right after connect. */
export const FOLD_HELLO_FRAME = 'fold_hello'

/** The roots of every mounted `['command-center', root, 'work']` query and of
 *  every mounted root session page (`[SESSION_DASHBOARD_QUERY_PREFIX, slot, ...]`):
 *  the boards this tab shows. A session page is composed from its slot's folds, so
 *  an open Overview with no work board beside it still needs that slot's frames
 *  to know when to re-read. A mounted Bot page (`[MEMBER_DASHBOARD_QUERY_PREFIX,
 *  slug, ...]`) reads its Bot's thread the same way: its roots are the *slotKeys*
 *  of that Bot's thread (`member-<slug>`, or `member-<slug>.memory-<store>`).
 *  Sorted, so two equal sets compare equal. */
export function watchedBoards(queryClient: QueryClient, slotKeys: readonly string[] = []): string[] {
  const roots = new Set<string>()
  for (const query of queryClient.getQueryCache().getAll()) {
    const key = query.queryKey
    const board = key.length === 3 && key[0] === 'command-center' && key[2] === 'work'
    const bot = key[0] === MEMBER_DASHBOARD_QUERY_PREFIX
    if (!board && !bot && key[0] !== SESSION_DASHBOARD_QUERY_PREFIX) continue
    if (typeof key[1] !== 'string' || !key[1]) continue
    if (query.getObserversCount() === 0) continue
    if (!bot) roots.add(key[1])
    else for (const slot of slotKeys) if (memberSlugOfSlot(slot) === key[1]) roots.add(slot)
  }
  return [...roots].sort()
}

export interface FoldWatch {
  /** A new socket opened: no hello yet, nothing sent on it yet. */
  reset(): void
  /** The gateway said hello: send the current set. */
  onHello(): void
  /** The slot list changed: send the set again if a Bot page's roots moved. */
  sync(): void
  /** Stop following the query cache. */
  dispose(): void
}

/** Follow *queryClient*'s mounted work boards and send `fold_watch` through
 *  *send* once the gateway said hello, and on each change after that. *slotKeys*
 *  reads the tab's current slot keys, for the Bot pages' roots. */
export function createFoldWatch(
  queryClient: QueryClient,
  send: (payload: object) => void,
  slotKeys: () => readonly string[] = () => [],
): FoldWatch {
  let helloed = false
  let lastSent: string | null = null

  const sync = () => {
    if (!helloed) return
    const slots = watchedBoards(queryClient, slotKeys())
    const signature = JSON.stringify(slots)
    if (signature === lastSent) return
    lastSent = signature
    send({ type: 'fold_watch', slots })
  }

  const unsubscribe = queryClient.getQueryCache().subscribe((event) => {
    if (!helloed) return
    // Only these key roots can change `watchedBoards`.
    const root = event.query.queryKey[0]
    if (root !== 'command-center' && root !== SESSION_DASHBOARD_QUERY_PREFIX && root !== MEMBER_DASHBOARD_QUERY_PREFIX) return
    if (event.type === 'observerAdded' || event.type === 'observerRemoved' || event.type === 'removed') sync()
  })

  return {
    reset() {
      helloed = false
      lastSent = null
    },
    onHello() {
      helloed = true
      lastSent = null
      sync()
    },
    sync,
    dispose() {
      unsubscribe()
    },
  }
}
