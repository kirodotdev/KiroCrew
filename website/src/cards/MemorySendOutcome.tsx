/**
 * What an applied `memory.send` card's copy did, under its Details: the copy
 * job's own counts and, when it stopped early or rows failed, why. Every failure
 * here shows through `ErrorNotice`: a failed read (also over counts a cache still
 * holds), failed rows, and a stop reason naming the memory that failed, the
 * sender's for a `source_` reason as the Memory page's copy row names it. Read live
 * from the job the Send started (the undo step names it) each time Details
 * opens, and read again while it still copies, because Send only starts the
 * copy and the gateway runs it after.
 *
 * shortcut: the job keeps counts, not each row's outcome, so this says how many
 * rows were copied, already there or failed, not which; a per-row record in
 * `memory_copy_job` is what would let it name them.
 */
import { useEffect, useReducer } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import ErrorNotice from '../components/ErrorNotice'
import { fmtNumber } from '../i18n/format'
import { i18nT } from '../i18n/t'
import type { Card } from '../api/cards'
import { REASON_KEYS } from '../lib/memoryCopyReasons'
import { useCardAuthor } from './cardAuthor'

/** Read again this often while the copy runs (the Memory page's own watch). */
const WATCH_MS = 2000

/** Closed notices, by key, with the count each was closed at; the Memory page's
 *  copy row keeps the same map. Kept outside the component so closing Details,
 *  which unmounts it and reads the job again on the next open, keeps them closed.
 *  shortcut: kept for this page load only and for the newest CLOSED_MAX keys; a
 *  reload shows a closed notice again. Persist it if people ask. */
const closedNotices = new Map<string, number>()
const CLOSED_MAX = 200

/** Forget every closed notice (tests). */
export function resetClosedSendNotices(): void {
  closedNotices.clear()
}

function useClosedNotices() {
  const [, changed] = useReducer((n: number) => n + 1, 0)
  return {
    /** Closed at *count* or more: shown again only when the count grows. */
    isClosed: (key: string, count: number) => (closedNotices.get(key) ?? -1) >= count,
    close: (key: string, count: number) => {
      closedNotices.delete(key)
      closedNotices.set(key, count)
      for (const old of closedNotices.keys()) {
        if (closedNotices.size <= CLOSED_MAX) break
        closedNotices.delete(old)
      }
      changed()
    },
    reopen: (key: string) => {
      if (closedNotices.delete(key)) changed()
    },
  }
}

/** The `{store, job_id}` the card's undo step names, else `null`. */
export function sendJob(card: Pick<Card, 'kind' | 'plan'>): { store: string; job_id: string } | null {
  if (card.kind !== 'memory.send') return null
  const body = card.plan.undo?.[0]?.body as { store?: unknown; job_id?: unknown } | undefined
  return typeof body?.store === 'string' && typeof body.job_id === 'string' ? { store: body.store, job_id: body.job_id } : null
}

export function MemorySendOutcome({ card }: { card: Card }) {
  const ref = sendJob(card)
  const author = useCardAuthor()
  const jobs = useQuery({
    queryKey: ['memory-copy-jobs', ref?.store],
    queryFn: () => api.memoryCopyJobs(ref!.store),
    enabled: !!ref,
    // The shared client never refetches on its own, and a later send to the same
    // bot starts a job a cached list does not hold: read afresh on every open.
    refetchOnMount: 'always',
    refetchInterval: query => (query.state.data?.jobs.find(j => j.job_id === ref?.job_id)?.state === 'copying' ? WATCH_MS : false),
  })
  const job = jobs.data?.jobs.find(j => j.job_id === ref?.job_id)
  const notices = useClosedNotices()
  const readKey = `${card.id}:read`
  // A closed read notice comes back only after a read has worked and a later one failed.
  const readOk = jobs.isSuccess && !jobs.isError
  useEffect(() => {
    if (readOk) notices.reopen(readKey)
  })
  // No hand-off: the card sits beside the chat's unsent draft, which a hand-off would leave.
  // It says what failed, the read, not the copy (which may have gone through), and
  // Retry reads again where it is said.
  const readError = (
    <ErrorNotice impact="partial" className="mt-2" testId="change-card-send-read-error"
      message={jobs.isError && !notices.isClosed(readKey, 1) ? i18nT('components.changeCards.send_outcome_unread') : ''}
      onDismiss={() => notices.close(readKey, 1)}
      actions={(
        <button type="button" aria-disabled={jobs.isFetching || undefined} data-testid="change-card-send-read-retry"
          onClick={() => { if (!jobs.isFetching) void jobs.refetch() }}>
          {i18nT('components.changeCards.send_outcome_retry')}
        </button>
      )} />
  )
  if (!job) return readError
  const n = (value: number) => ({ n: fmtNumber(value) })
  const target = card.scope?.members?.[0] || String(card.params.to ?? '')
  const source = card.params.sender ? author : i18nT('memoryPage.global_memory')
  const line = [
    i18nT('memoryPage.copy_copied', n(job.copied)),
    job.existing > 0 ? i18nT('memoryPage.copy_existing', n(job.existing)) : '',
    job.kept_own > 0 ? i18nT('memoryPage.copy_kept_own', { store: target, ...n(job.kept_own) }) : '',
    job.deleted > 0 ? i18nT('memoryPage.copy_deleted_source', n(job.deleted)) : '',
  ].filter(Boolean).join(', ')
  const why = job.state === 'ended' && job.reason
    ? i18nT(REASON_KEYS[job.reason], { target, store: job.reason.startsWith('source_') ? source : target })
    : ''
  const failedKey = `${card.id}:${job.job_id}:${job.run}:failed`
  const whyKey = `${card.id}:${job.job_id}:${job.run}:reason:${job.reason ?? ''}`
  const shownWhy = why && !notices.isClosed(whyKey, 1) ? why : ''
  // More failed rows than when it was closed is a new failure: shown again.
  const failed = job.failed > 0 && job.state !== 'copying' && !notices.isClosed(failedKey, job.failed)
    ? i18nT('memoryPage.copy_failed_rows', { count: job.failed, formatted: fmtNumber(job.failed) })
    : ''
  return (
    <div className="pt-2 text-[12px] text-muted" data-testid="change-card-send-outcome">
      <p className="m-0" role="status">{line}</p>
      {readError}
      {/* No hand-off: the card sits beside the chat's unsent draft, which a hand-off would leave. */}
      <ErrorNotice variant="inline" className="mt-1" testId="change-card-send-failed" message={failed}
        onDismiss={() => notices.close(failedKey, job.failed)} />
      {/* No hand-off: the card sits beside the chat's unsent draft, which a hand-off would leave. */}
      <ErrorNotice variant="inline" className="mt-1" testId="change-card-send-stopped" message={shownWhy}
        onDismiss={() => notices.close(whyKey, 1)} />
    </div>
  )
}
