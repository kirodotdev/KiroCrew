import { useState } from 'react'

/** A read failed and has not succeeded since. A retry without cached data
 *  stays visibly failed while pending, rather than blinking out the notice:
 *  React Query clears `error` and returns to `pending` when a query with no
 *  data refetches, so a surface keyed on `error` alone unmounts its own Retry
 *  button, and the focus on it, for the whole retry. */
export function queryReadFailed(q: { isError: boolean; isPending: boolean; errorUpdateCount: number }): boolean {
  return q.isError || (q.isPending && q.errorUpdateCount > 0)
}

/** `queryReadFailed`, with the error the read last failed with held through
 *  the re-read that clears `error`, so a notice keyed on it keeps its text
 *  until a read succeeds. `error` is null when the read has not failed, and
 *  also when the surface mounted mid-re-read before it saw an error. */
export function useHeldReadError(q: { isError: boolean; isPending: boolean; errorUpdateCount: number; error: unknown }): { failed: boolean; error: unknown } {
  const [lastError, setLastError] = useState<unknown>(null)
  if (q.error && q.error !== lastError) setLastError(q.error)
  const failed = queryReadFailed(q)
  return { failed, error: failed ? (q.error ?? lastError) : null }
}
