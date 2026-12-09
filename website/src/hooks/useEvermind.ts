/**
 * The Evermind session: one chat (the slot keyed exactly `evermind`) whose
 * memory is a summary tree that never fills up. The backend owns it: enabling
 * creates and pins the slot server-side, and while it is enabled the slot
 * refuses close / archive / delete with 409 `evermind_protected`.
 *
 * One query key for every reader (the Sessions sidebar decorates the row from
 * it, Settings > Evermind shows the stats), so a toggle or a clear on the
 * Settings page refreshes the sidebar too.
 */
import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useAppDispatch, useAppSelector } from '../store'
import { setEvermindEnabledState } from '../store/dashboardSlice'
import { api, type EvermindInfo } from '../api/client'
import { EVERMIND_SLOT_KEY } from '../lib/evermind'

export { EVERMIND_SLOT_KEY, isEvermindProtected } from '../lib/evermind'

/** Shared react-query key for `GET /api/evermind`. */
export const EVERMIND_QUERY_KEY = ['evermind'] as const

/** Shared react-query key prefix for the memory view and its zooms. */
export const EVERMIND_VIEW_QUERY_KEY = ['evermind', 'view'] as const

/**
 * `GET /api/evermind`, polled every `refreshMs`. React Query pauses the poll
 * while the tab is hidden. `enabled: false` reads nothing (and returns no data).
 */
export function useEvermindInfo({ enabled = true, refreshMs }: { enabled?: boolean; refreshMs: number }) {
  const query = useQuery<EvermindInfo>({
    queryKey: EVERMIND_QUERY_KEY,
    queryFn: () => api.evermind(),
    enabled,
    staleTime: Math.min(refreshMs, 30_000) / 2,
    refetchInterval: refreshMs,
  })
  // Mirrored into the store, where the close thunk and the session menus read it.
  // Only a definite answer is mirrored: an unanswered read keeps the last one.
  const dispatch = useAppDispatch()
  const known = typeof query.data?.enabled === 'boolean' ? query.data.enabled : null
  useEffect(() => {
    if (known !== null) dispatch(setEvermindEnabledState(known))
  }, [known, dispatch])
  return query
}

/** Is `slotKey` the Evermind session while it is enabled (the store's mirror of
 *  the last status read)? Fetches nothing, so a per-row menu can call it. */
export function useEvermindLocked(slotKey: string): boolean {
  const enabled = useAppSelector(s => s.dashboard.evermindEnabled === true)
  return slotKey === EVERMIND_SLOT_KEY && enabled
}
