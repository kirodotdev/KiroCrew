/**
 * Recovery from a 404 `diff_expired` on a hunks or lines read: the gateway's
 * cache entry for the `diff_id` is gone, so asking for the same page again
 * fails forever. Recovery refetches the summary (which recomputes the entry)
 * and then resets the hunk pages and context-line queries of the old id, so
 * they read again from the first page. When the new summary names a different
 * `diff_id` the queries move to the new keys by themselves; when it names the
 * same one (ids are content-addressed), the reset is what makes them read again.
 *
 * `PagedFileDiff` provides it; `HunkPages` and `ContextGap` consume it. Each
 * failed read runs it at most once by itself per `diff_id`; after that the
 * notice's retry button runs it, so an entry that keeps vanishing cannot loop.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { isFileDiffExpired } from '../../api/fileDiff'
import type { FileDiffSummary } from '../../api/fileDiffTypes'
import { fileDiffHunksKey, fileDiffLinesKey } from './fileDiffQueries'

export interface DiffRecovery {
  /** Refetch the summary, then reset this diff's page and context queries. */
  recover: () => Promise<void>
  /** `recover`, at most once per `diff_id` for this view; true when it ran. */
  recoverOnce: () => Promise<boolean>
  /** Counts the automatic recoveries that have finished. A view that shows what the
   *  entry holds (the media of a pair) mounts it again when this moves. */
  generation: number
}

export const DiffRecoveryContext = createContext<DiffRecovery | null>(null)

export function useDiffRecovery(diffId: string | null, refetchSummary: () => Promise<{ data?: FileDiffSummary }>): DiffRecovery {
  const qc = useQueryClient()
  const tried = useRef(new Set<string>())
  const [generation, setGeneration] = useState(0)
  const recover = useCallback(async () => {
    if (!diffId) return
    const { data } = await refetchSummary()
    if (data && data.diff_id !== diffId) return
    await Promise.all([
      qc.resetQueries({ queryKey: fileDiffHunksKey(diffId) }),
      qc.resetQueries({ queryKey: fileDiffLinesKey(diffId) }),
    ])
  }, [diffId, qc, refetchSummary])
  const recoverOnce = useCallback(async () => {
    if (!diffId || tried.current.has(diffId)) return false
    tried.current.add(diffId)
    await recover()
    setGeneration(g => g + 1)
    return true
  }, [diffId, recover])
  return useMemo(() => ({ recover, recoverOnce, generation }), [recover, recoverOnce, generation])
}

/**
 * The retry action for a failed read: recovery when the failure is
 * `diff_expired`, the read's own retry otherwise. Also starts the one
 * automatic recovery when such a failure first appears.
 */
export function useExpiredAwareRetry(error: unknown, retry: () => void): () => void {
  const recovery = useContext(DiffRecoveryContext)
  const expired = isFileDiffExpired(error)
  const seen = useRef<unknown>(null)
  useEffect(() => {
    if (!expired || !recovery || seen.current === error) return
    seen.current = error
    void recovery.recoverOnce()
  }, [expired, error, recovery])
  return () => {
    if (expired && recovery) void recovery.recover()
    else retry()
  }
}
