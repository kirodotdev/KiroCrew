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
import type { MemoryCopyReason } from '../types/memoryEditing'
import { reportForError } from '../utils/errorReport'
import { useCardAuthor } from './cardAuthor'
import { memoryRows } from './MemoryChangesBody'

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
      report={reportForError(jobs.error)}
      onDismiss={() => notices.close(readKey, 1)}
      actions={(
        <button type="button" aria-disabled={jobs.isFetching || undefined} data-testid="change-card-send-read-retry"
          onClick={() => { if (!jobs.isFetching) void jobs.refetch() }}>
          {i18nT('components.changeCards.send_outcome_retry')}
        </button>
      )} />
  )
  if (!ref) {
    // Undo was withdrawn (the receiving bot is gone), so no job is named to read:
    // the stop the card stored is what Details can still say.
    const gone = card.result?.copy_outcome?.reason as MemoryCopyReason | null | undefined
    const target = card.scope?.members?.[0] || String(card.params.to ?? '')
    const goneKey = `${card.id}:stored:${gone ?? ''}`
    return gone ? (
      <div className="pt-2 text-[12px] text-muted" data-testid="change-card-send-outcome">
        {/* No hand-off: the card sits beside the chat's unsent draft, which a hand-off would leave. */}
        <ErrorNotice variant="inline" className="mt-1" testId="change-card-send-stopped"
          message={notices.isClosed(goneKey, 1) ? '' : i18nT(SEND_REASON_KEYS[gone] ?? REASON_KEYS[gone], { target, store: target })}
          onDismiss={() => notices.close(goneKey, 1)} />
      </div>
    ) : null
  }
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
  // A copy's end and an undo's end say different things: a short copy names its
  // failed rows and why it stopped; an undo that stopped names the copies it did
  // not reach. Undo stays on the card for those (the card re-arms it).
  const undoPhase = job.phase === 'undone' || job.phase === 'undo_ended'
  const copyEnded = job.phase === 'done' || job.phase === 'ended'
  const why = (job.phase === 'ended' || job.phase === 'undo_ended') && job.reason
    ? i18nT(SEND_REASON_KEYS[job.reason] ?? REASON_KEYS[job.reason], { target, store: job.reason.startsWith('source_') ? source : target })
    : ''
  const failedKey = `${card.id}:${job.job_id}:${job.run}:failed`
  const whyKey = `${card.id}:${job.job_id}:${job.run}:reason:${job.reason ?? ''}`
  const undoKey = `${card.id}:${job.job_id}:${job.run}:undo`
  // On an undo's end the reason is a clause of the undo sentence, not a notice
  // of its own; a deleted receiver still stands alone (it is not a clause).
  const undoWhyKey = undoPhase && job.reason && job.reason !== 'bot_deleted' ? SEND_UNDO_WHY_KEYS[job.reason] : undefined
  const shownWhy = why && !undoWhyKey && !notices.isClosed(whyKey, 1) ? why : ''
  // More failed rows than when it was closed is a new failure: shown again.
  const failed = copyEnded && job.failed > 0 && !notices.isClosed(failedKey, job.failed)
    ? i18nT('components.changeCards.send_failed_rows', { count: job.failed, formatted: fmtNumber(job.failed) })
    : ''
  const notReached = undoPhase ? job.undo.left + job.undo.unchecked : 0
  const undoStopped = notReached > 0 && !notices.isClosed(undoKey, notReached)
    ? i18nT(undoWhyKey ?? 'components.changeCards.send_undo_stopped', { count: notReached, formatted: fmtNumber(notReached), store: target, target })
    : ''
  // The one way forward this chat really has: a second send adds only the rows
  // that are missing. Not when the receiver is gone, nor while a provider holds
  // its memory (a new send is refused then). shortcut: a "Copy again" control
  // replaces this sentence in a follow-up PR.
  const short = copyEnded && (job.failed > 0 || !!job.reason)
  // The rows this copy did not bring over: the job copies exactly the card's
  // ticked rows, and each row it reached is copied, already there, kept own,
  // deleted at the source or failed; the rest it never reached.
  const ticked = memoryRows(card).filter(r => r.included !== false).length
  const remaining = ticked - job.copied - job.existing - job.kept_own - job.deleted
  const askAgain = short && remaining > 0 && job.reason !== 'bot_deleted' && job.reason !== 'provider_active' && (failed || shownWhy)
    ? i18nT('components.changeCards.send_ask_again', { bot: author, formatted: fmtNumber(remaining) })
    : ''
  return (
    <div className="pt-2 text-[12px] text-muted" data-testid="change-card-send-outcome">
      <p className="m-0" role="status">{line}</p>
      {readError}
      {/* One notice per line: inline notices flow side by side otherwise. */}
      <div className="flex flex-col items-start">
      {/* No hand-off: the card sits beside the chat's unsent draft, which a hand-off would leave. */}
      <ErrorNotice variant="inline" className="mt-1" testId="change-card-send-undo-stopped" message={undoStopped}
        onDismiss={() => notices.close(undoKey, notReached)} />
      {/* No hand-off: the card sits beside the chat's unsent draft, which a hand-off would leave. */}
      <ErrorNotice variant="inline" className="mt-1" testId="change-card-send-failed" message={failed}
        onDismiss={() => notices.close(failedKey, job.failed)} />
      {/* No hand-off: the card sits beside the chat's unsent draft, which a hand-off would leave. */}
      <ErrorNotice variant="inline" className="mt-1" testId="change-card-send-stopped" message={shownWhy}
        onDismiss={() => notices.close(whyKey, 1)} />
      </div>
      {askAgain && <p className="m-0 mt-1 text-text" data-testid="change-card-send-ask-again">{askAgain}</p>}
    </div>
  )
}

/** The card's own stop sentences on a copy's end: the Memory page's, without
 *  its "Copy again" tail (the card has no such control), named as the copy's. */
const SEND_REASON_KEYS: Partial<Record<MemoryCopyReason, string>> = {
  source_gone: 'components.changeCards.send_reason_unreadable',
  source_unavailable: 'components.changeCards.send_reason_unreadable',
  target_unavailable: 'components.changeCards.send_reason_unreadable',
  source_restored: 'components.changeCards.send_reason_restored',
  restored: 'components.changeCards.send_reason_restored',
  disk_full: 'components.changeCards.send_reason_disk_full',
  repeated_error: 'components.changeCards.send_reason_repeated_error',
  // The page's sentence also says how to undo; beside the card's "Undo isn't
  // available" that would say both, so the card names only the deletion.
  bot_deleted: 'components.changeCards.send_reason_bot_deleted',
  provider_active: 'components.changeCards.send_reason_provider_active',
}

/** An undo that stopped, with why as a clause of the one sentence (a whole
 *  sentence per reason, so each language words the join itself). */
const SEND_UNDO_WHY_KEYS: Partial<Record<MemoryCopyReason, string>> = {
  source_gone: 'components.changeCards.send_undo_stopped_unreadable',
  source_unavailable: 'components.changeCards.send_undo_stopped_unreadable',
  target_unavailable: 'components.changeCards.send_undo_stopped_unreadable',
  source_restored: 'components.changeCards.send_undo_stopped_restored',
  restored: 'components.changeCards.send_undo_stopped_restored',
  disk_full: 'components.changeCards.send_undo_stopped_disk_full',
  repeated_error: 'components.changeCards.send_undo_stopped_repeated_error',
  provider_active: 'components.changeCards.send_undo_stopped_provider_active',
}
