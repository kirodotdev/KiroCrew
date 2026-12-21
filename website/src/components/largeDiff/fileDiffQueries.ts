/**
 * React Query hooks of the paged diff view. Keys:
 * `['file-diff-summary', path, base, slot, view, change]`, `['file-diff-hunks', diffId]`
 * and `['file-diff-lines', diffId, side, start, count]`. A `diff_id` names one
 * computed diff in the gateway's content-addressed cache, so its pages never
 * change and are never stale.
 */
import { useLayoutEffect, useMemo } from 'react'
import { useInfiniteQuery, useQueries, useQuery, type QueryClient } from '@tanstack/react-query'
import { fetchFileDiffHunks, fetchFileDiffLines, pollFileDiffSummary, type FileDiffSummaryParams } from '../../api/fileDiff'
import type { FileDiffHunk, FileDiffHunksPage } from '../../api/fileDiffTypes'

/** Hunks one page request asks for. */
export const HUNKS_PAGE_SIZE = 100

export function fileDiffSummaryKey({ path, base = 'head', slot, view, change }: FileDiffSummaryParams) {
  return ['file-diff-summary', path, base, slot ?? '', view ?? '', change ?? ''] as const
}

/** Every hunk page of one diff. */
export function fileDiffHunksKey(diffId: string) {
  return ['file-diff-hunks', diffId] as const
}

/** Prefix of every lines query of one diff. */
export function fileDiffLinesKey(diffId: string) {
  return ['file-diff-lines', diffId] as const
}

/** The query families above. Each holds file text (a small pair, hunk patches,
 *  context lines), so the credential-redaction purge resets every one of them
 *  beside `['file-diff']` (`purgeDocumentBodiesForRedactionChange`). */
export const FILE_DIFF_PAGED_QUERY_FAMILIES = ['file-diff-summary', 'file-diff-hunks', 'file-diff-lines'] as const

/** Mark every diff of one file stale after its disk bytes changed (a save, a
 *  watched write): the in-panel pair's `['file-diff', path]` and each paged
 *  summary of the path, whatever its base, chat or view. A refetched summary of
 *  changed bytes names a new `diff_id`, so its hunk and line pages move to new
 *  keys by themselves; the old id's pages stay valid for that old diff. */
export function invalidateFileDiffs(qc: Pick<QueryClient, 'invalidateQueries'>, path: string): void {
  void qc.invalidateQueries({ queryKey: ['file-diff', path] })
  invalidateFileDiffSummaries(qc, path)
}

/** Only the paged summaries of one file: a watched re-read found new bytes,
 *  which the in-panel pair (HEAD against the live buffer) does not need. */
export function invalidateFileDiffSummaries(qc: Pick<QueryClient, 'invalidateQueries'>, path: string): void {
  void qc.invalidateQueries({ queryKey: ['file-diff-summary', path] })
}

/** The summaries of one file against one chat's recorded edits (`base=snapshot`):
 *  the lookup said the stored sides are gone, and a tab on that same change id
 *  would keep the summary it cached before. */
export function invalidateSnapshotSummaries(qc: Pick<QueryClient, 'invalidateQueries'>, path: string, slot: string): void {
  void qc.invalidateQueries({ queryKey: ['file-diff-summary', path, 'snapshot', slot] })
}

/**
 * How many mounted views of each summary query are on screen. Two views of one
 * file (its ordinary tab and its working-tree diff tab) share one query and one
 * in-flight poll, so the poll asks while ANY of them is visible, never on the
 * word of the view that happened to start it.
 */
const visibleViews = new Map<string, number>()

/**
 * *visible*: whether this view is on screen. While no view of the query is, its
 * poll waits without asking, so a hidden tab never refreshes the gateway's
 * "asked for most recently" order or takes a worker ahead of the visible one.
 */
export function useFileDiffSummary(params: FileDiffSummaryParams, enabled = true, visible = true) {
  const queryKey = fileDiffSummaryKey(params)
  const registry = JSON.stringify(queryKey)
  // A layout effect, ahead of the query's own subscription: the first request of
  // a view that opens on screen must not find itself hidden and wait a turn.
  useLayoutEffect(() => {
    if (!visible) return undefined
    visibleViews.set(registry, (visibleViews.get(registry) ?? 0) + 1)
    return () => {
      const left = (visibleViews.get(registry) ?? 1) - 1
      if (left > 0) visibleViews.set(registry, left)
      else visibleViews.delete(registry)
    }
  }, [registry, visible])
  return useQuery({
    queryKey,
    queryFn: ({ signal }) => pollFileDiffSummary(params, { signal, visible: () => (visibleViews.get(registry) ?? 0) > 0 }),
    enabled: enabled && !!params.path,
    retry: false,
    staleTime: 10_000,
  })
}

export function useFileDiffHunks(diffId: string | null, enabled: boolean) {
  const query = useInfiniteQuery({
    queryKey: fileDiffHunksKey(diffId ?? ''),
    queryFn: ({ pageParam, signal }) => fetchFileDiffHunks(diffId ?? '', pageParam, HUNKS_PAGE_SIZE, signal),
    initialPageParam: 0,
    getNextPageParam: (last: FileDiffHunksPage, all: FileDiffHunksPage[]) => {
      const loaded = all.reduce((n, page) => n + page.hunks.length, 0)
      return last.hunks.length > 0 && loaded < last.total ? loaded : undefined
    },
    enabled: enabled && !!diffId,
    retry: false,
    staleTime: Infinity,
  })
  // One array per loaded set of pages, so a view memoized on it rebuilds when
  // a page arrives, not on every render.
  const pages = query.data?.pages
  const hunks: FileDiffHunk[] = useMemo(() => pages?.flatMap(page => page.hunks) ?? [], [pages])
  const total = query.data?.pages[query.data.pages.length - 1]?.total ?? 0
  return { ...query, hunks, total }
}

export interface LinesChunk { start: number; count: number }

/** The new side's lines for each requested chunk of one gap. */
export function useContextChunks(diffId: string, chunks: readonly LinesChunk[]) {
  return useQueries({
    queries: chunks.map(chunk => ({
      queryKey: [...fileDiffLinesKey(diffId), 'new', chunk.start, chunk.count] as const,
      queryFn: ({ signal }: { signal: AbortSignal }) => fetchFileDiffLines(diffId, 'new', chunk.start, chunk.count, signal),
      retry: false,
      staleTime: Infinity,
    })),
  })
}
