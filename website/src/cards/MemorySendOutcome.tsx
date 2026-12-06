/**
 * What an applied `memory.send` card's copy did, under its Details: the copy
 * job's own counts and, when it stopped early, why. Read live from the job the
 * Send started (the undo step names it), and read again while it still copies,
 * because Send only starts the copy and the gateway runs it after.
 *
 * shortcut: the job keeps counts, not each row's outcome, so this says how many
 * rows were copied, already there or failed, not which; a per-row record in
 * `memory_copy_job` is what would let it name them.
 */
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { fmtNumber } from '../i18n/format'
import { i18nT } from '../i18n/t'
import type { Card } from '../api/cards'
import { REASON_KEYS } from '../pages/overview/memoryPage/memoryCopyReasons'

/** Read again this often while the copy runs (the Memory page's own watch). */
const WATCH_MS = 2000

/** The `{store, job_id}` the card's undo step names, else `null`. */
export function sendJob(card: Pick<Card, 'kind' | 'plan'>): { store: string; job_id: string } | null {
  if (card.kind !== 'memory.send') return null
  const body = card.plan.undo?.[0]?.body as { store?: unknown; job_id?: unknown } | undefined
  return typeof body?.store === 'string' && typeof body.job_id === 'string' ? { store: body.store, job_id: body.job_id } : null
}

export function MemorySendOutcome({ card }: { card: Card }) {
  const ref = sendJob(card)
  const jobs = useQuery({
    queryKey: ['memory-copy-jobs', ref?.store],
    queryFn: () => api.memoryCopyJobs(ref!.store),
    enabled: !!ref,
    refetchInterval: query => (query.state.data?.jobs.find(j => j.job_id === ref?.job_id)?.state === 'copying' ? WATCH_MS : false),
  })
  const job = jobs.data?.jobs.find(j => j.job_id === ref?.job_id)
  if (!job) return null
  const n = (value: number) => ({ n: fmtNumber(value) })
  const target = card.scope?.members?.[0] || String(card.params.to ?? '')
  const line = [
    i18nT('memoryPage.copy_copied', n(job.copied)),
    job.existing > 0 ? i18nT('memoryPage.copy_existing', n(job.existing)) : '',
    job.kept_own > 0 ? i18nT('memoryPage.copy_kept_own', { store: target, ...n(job.kept_own) }) : '',
    job.deleted > 0 ? i18nT('memoryPage.copy_deleted_source', n(job.deleted)) : '',
  ].filter(Boolean).join(', ')
  const why = job.state === 'ended' && job.reason ? i18nT(REASON_KEYS[job.reason], { target, store: target }) : ''
  return (
    <div className="pt-2 text-[12px] text-muted" data-testid="change-card-send-outcome">
      <p className="m-0" role="status">{line}</p>
      {job.failed > 0 && job.state !== 'copying' && (
        <p className="m-0 text-text" data-testid="change-card-send-failed">
          {i18nT('memoryPage.copy_failed_rows', { count: job.failed, formatted: fmtNumber(job.failed) })}
        </p>
      )}
      {why && <p className="m-0 text-text">{why}</p>}
    </div>
  )
}
