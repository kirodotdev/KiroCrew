import { useEffect } from 'react'
import type { QueryObserverResult, RefetchOptions } from '@tanstack/react-query'

/**
 * Reads a query again when this window takes focus, beside its `refetchOnWindowFocus: 'always'`.
 *
 * That option follows `visibilitychange` alone, which two windows side by side never fire.
 * For a query that must show a change made in another window and that no push refreshes.
 *
 * Showing a tab fires both events: the second joins the read in flight, as does every other
 * component that reads the same query. `refetch` ignores a query's `enabled`, so pass the
 * same condition here.
 */
export function useWindowFocusRefetch(
  refetch: (options?: RefetchOptions) => Promise<QueryObserverResult<unknown, unknown>>,
  enabled = true,
): void {
  useEffect(() => {
    if (!enabled) return
    const onFocus = () => { void refetch({ cancelRefetch: false }) }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [refetch, enabled])
}
