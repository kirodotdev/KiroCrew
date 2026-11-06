import { useQuery, type QueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { withDeadline } from '../lib/withDeadline'

/** Deadline on each look at `GET /api/terminal/sessions` during hydrate. The
 *  restored terminal tabs stay gated until both looks have settled, so a probe
 *  that never answers must be made to answer: past this bound it reads as a
 *  failed probe, which keeps every tab. Well above the route's normal
 *  round-trip (it reads an in-memory registry) and far below any wait a user
 *  would sit through for an empty panel. */
export const TERMINAL_PROBE_TIMEOUT_MS = 10_000

export type TerminalEnabledAnswer = { enabled?: boolean; locked_by_policy?: boolean; sessions?: unknown[] }

/**
 * The Settings switch's write of the `terminal-enabled` cache: a read still in
 * flight was taken before the PATCH and must not land on top of it.
 */
export async function publishTerminalEnabled(qc: QueryClient, answer: TerminalEnabledAnswer): Promise<void> {
  await qc.cancelQueries({ queryKey: ['terminal-enabled'] })
  qc.setQueryData(['terminal-enabled'], answer)
}

/**
 * The `terminal-enabled` cache without a fetch: a surface that mounts right
 * after a cache write (the Settings row, the off strip) reads what was written
 * and never issues the mount refetch that could land inside the gateway's gate
 * cache before the config watcher has applied a flip.
 */
export function useTerminalEnabledCache() {
  return useQuery<TerminalEnabledAnswer>({ queryKey: ['terminal-enabled'], enabled: false })
}

/** The cached answer only while its last read succeeded: a failed read keeps an
 *  older answer, which may predate a policy lock or its removal. */
export function useTrustedTerminalAnswer() {
  const { data, status, fetchStatus } = useTerminalEnabledCache()
  return { answer: status === 'success' ? data : undefined, fetching: fetchStatus !== 'idle' }
}

/**
 * `GET /api/terminal/sessions` as the `terminal-enabled` query. Besides the
 * refetches React Query schedules for it (mount, focus or reconnect after
 * `staleTime`), the Settings switch writes its accepted PATCH value through
 * `publishTerminalEnabled`, and the registry asks for a refetch on a
 * `terminal_disabled` refusal, so the gateway's answer is the only other writer.
 */
export function useTerminalEnabledQuery() {
  return useQuery<TerminalEnabledAnswer>({
    queryKey: ['terminal-enabled'],
    // Bounded because the restored terminal tabs stay gated until this query
    // settles one way or the other: a request that hangs would otherwise hold
    // a blank panel open for as long as the socket did. Same bound as the
    // confirm look in the probe. The body is read inside the bound too, since
    // the headers can arrive and the body stall.
    queryFn: ({ signal }) => withDeadline(TERMINAL_PROBE_TIMEOUT_MS, signal, async s => {
      const r = await api.terminalSessions(s)
      // Only a successful answer is written. A failed read throws, so the cache
      // keeps the last successful answer (none at first, which reads as
      // enabled) and a failure can neither hide the Terminal nor rearm a
      // parked tab. The relay's host-offline answer fails the same way and is
      // taken again when the Crew reconnects.
      if (!r.ok) throw new Error(`terminal sessions ${r.status}`)
      return r.json()
    }),
    // A failed read waits for the next refetch instead of retrying at once.
    retry: false,
    // Every answer is a new object, so the shell's mirror re-asserts the flag
    // even when the body is unchanged, which is what redials a parked tab.
    structuralSharing: false,
    staleTime: 60_000,
  })
}
