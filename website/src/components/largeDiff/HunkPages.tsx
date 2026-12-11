/**
 * The paging frame every paged body of a diff shares (the hunk list and the
 * table view): a loading state while the first page is read, a blocking
 * notice with a retry when it fails, and after the content the next-page
 * control, or an inline notice with a retry when a later page fails. A failed
 * read is never shown as an empty diff. A `diff_expired` failure retries
 * through the summary (`diffRecovery.ts`).
 */
import { useEffect } from 'react'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../ErrorNotice'
import { Btn, ContentSkeleton } from '../ui'
import { useExpiredAwareRetry } from './diffRecovery'
import type { useFileDiffHunks } from './fileDiffQueries'
import { useNearViewport } from './useNearViewport'

export type FileDiffHunksQuery = ReturnType<typeof useFileDiffHunks>

/** Loads the next page when it nears the viewport; the button does the same
 *  for a keyboard or a browser with no IntersectionObserver. Mounted only
 *  while a next page exists, so its element is there when the observer arms. */
function NextPage({ hunks }: { hunks: FileDiffHunksQuery }) {
  const [ref, near] = useNearViewport<HTMLDivElement>()
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = hunks
  const auto = typeof IntersectionObserver !== 'undefined'
  useEffect(() => {
    if (auto && near && hasNextPage && !isFetchingNextPage) void fetchNextPage()
  }, [auto, near, hasNextPage, isFetchingNextPage, fetchNextPage])
  return (
    <div ref={ref} className="flex justify-center py-3" aria-live="polite">
      <Btn busy={isFetchingNextPage} onClick={() => { void fetchNextPage() }} data-testid="large-diff-load-more">
        {isFetchingNextPage ? i18nT('components.largeDiff.loading_more') : i18nT('components.largeDiff.load_more')}
      </Btn>
    </div>
  )
}

export default function HunkPages({ hunks, children }: { hunks: FileDiffHunksQuery; children: React.ReactNode }) {
  const loaded = hunks.hunks.length > 0
  const retry = useExpiredAwareRetry(hunks.error, () => { void (loaded ? hunks.fetchNextPage() : hunks.refetch()) })
  if (hunks.isPending) {
    return (
      <div role="status" aria-live="polite" className="p-3 flex flex-col gap-2" data-testid="large-diff-hunks-loading">
        <span className="text-[12px] text-muted">{i18nT('components.largeDiff.loading_changes')}</span>
        <ContentSkeleton rows={4} />
      </div>
    )
  }
  if (hunks.error && !loaded) {
    return (
      <div className="p-3">
        {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
        <ErrorNotice message={i18nT('components.largeDiff.hunks_failed')} testId="large-diff-hunks-error"
          actions={<Btn onClick={retry}>{i18nT('components.largeDiff.retry')}</Btn>} />
      </div>
    )
  }
  return (
    <>
      {children}
      {hunks.error && (
        <div className="p-3">
          {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
          <ErrorNotice variant="inline" message={i18nT('components.largeDiff.hunks_failed')} testId="large-diff-hunks-page-error"
            actions={<Btn onClick={retry}>{i18nT('components.largeDiff.retry')}</Btn>} />
        </div>
      )}
      {!hunks.error && hunks.hasNextPage && <NextPage hunks={hunks} />}
    </>
  )
}
