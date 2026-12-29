import { useEffect } from 'react'
import { useQueryClient, type QueryClient } from '@tanstack/react-query'

const CAPABILITIES = 'slot-selection-capabilities'

/** Per query cache: the session a composer last saw per slot, and the one a read on its way was left to answer. */
const lastSeen = new WeakMap<QueryClient, { seen: Map<string, string>; waiting: Map<string, string> }>()

function sessionsSeen(queryClient: QueryClient) {
  const found = lastSeen.get(queryClient)
  if (found) return found
  const created = { seen: new Map<string, string>(), waiting: new Map<string, string>() }
  queryClient.getQueryCache().subscribe(({ type, query: { queryKey, state } }) => {
    const [kind, slot] = queryKey
    if (kind !== CAPABILITIES || typeof slot !== 'string') return
    if (type === 'removed') created.seen.delete(slot)
    const session = created.waiting.get(slot)
    if (session === undefined || state.fetchStatus === 'fetching') return
    created.waiting.delete(slot)
    if (session === created.seen.get(slot) && !state.data?.known) void queryClient.invalidateQueries({ queryKey })
  })
  lastSeen.set(queryClient, created)
  return created
}

/**
 * Re-read a slot's selection capabilities when the cached answer cannot describe its session,
 * so the composer does not show the slot's previous state (its Default level) until the 30 s
 * poll: the answer predates the session, none is cached, or the session is not the one a composer
 * last saw (another model or incarnation, or back after serving none, as after a switch or a
 * reopen elsewhere). A read on its way is left to answer, and read once more if it answered without the session.
 */
export function useRereadCapabilitiesWhenServed(slot: string | null, servedModel?: string, incarnation?: string): void {
  const queryClient = useQueryClient()
  useEffect(() => {
    if (!slot) return
    const { seen, waiting } = sessionsSeen(queryClient)
    const previous = seen.get(slot)
    if (!servedModel) { if (previous) seen.set(slot, ''); return }
    const session = `${incarnation ?? ''} ${servedModel}`
    seen.set(slot, session)
    const queryKey = [CAPABILITIES, slot]
    const state = queryClient.getQueryState<{ known?: boolean }>(queryKey)
    const changed = previous !== undefined && previous !== session
    if (!changed && state?.data?.known) return
    if (!changed && state?.fetchStatus === 'fetching') waiting.set(slot, session)
    else void queryClient.invalidateQueries({ queryKey })
  }, [queryClient, slot, servedModel, incarnation])
}
