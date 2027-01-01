/**
 * A cron run's and a sub-agent run's background jobs (`/api/crons/{id}/background-jobs`,
 * `/api/spawn/{id}/background-jobs`): the list while the run goes, and a Stop for one
 * job.
 *
 * Each job is the chat panel's own wire form (`BackgroundTask`), with an empty `slot`
 * (a run is not a chat) and `can_read_output` false.
 */

import type { BackgroundTask } from './backgroundTasks'
import type { ClientTransport } from './transport'
import { attachReport, attachedReport, recordError } from '../../utils/errorReport'
import { withDeadline } from '../../lib/withDeadline'

/** Whose run: a cron job's or a sub-agent's. */
export type RunJobsSource = 'cron' | 'spawn'

export interface RunBackgroundJobList {
  enabled: boolean
  jobs: BackgroundTask[]
}

const base = (source: RunJobsSource, id: string) =>
  (source === 'cron' ? '/api/crons/' : '/api/spawn/') + encodeURIComponent(id) + '/background-jobs'

/** Longest one list read may take, its body included: a stalled read fails (journaled,
 *  with this endpoint) and the list's next read starts. */
export const RUN_JOBS_READ_DEADLINE_MS = 15_000
/** Longest a Stop may take, its answer included: past the 60 s the server waits on the
 *  engine and its notes to the agent, so a slow engine still answers; a stalled answer
 *  frees the row for a retry. */
export const RUN_JOB_STOP_DEADLINE_MS = 80_000

export function createRunBackgroundJobsEndpoints({ get, jfetch, jAccepted, jRunBackgroundJobs, sessionKeyHeader, withJournaledDeadline }: ClientTransport) {
  const runBackgroundJobs = {
    runBackgroundJobs: (source: RunJobsSource, id: string, signal?: AbortSignal): Promise<RunBackgroundJobList> => {
      const url = base(source, id)
      // A refusal whose body the deadline cut stays that refusal, journaled once.
      return withJournaledDeadline(RUN_JOBS_READ_DEADLINE_MS, signal, url, s => get(url, undefined, s).then(jRunBackgroundJobs), { keepRefusal: true })
    },
    runBackgroundJobStop: (source: RunJobsSource, id: string, taskId: string): Promise<{ task_id?: string; confirmed?: boolean; left_running?: { pid: number; cmd: string }[]; left_running_total?: number; left_unchecked?: boolean }> => {
      const url = base(source, id) + '/' + encodeURIComponent(taskId) + '/stop'
      // `post` takes no signal, so the Stop is sent raw with the deadline's: expiry
      // aborts the request and its body read. Sent once, never again. A 202 whose
      // body cannot be read is a receipt lost, not a refusal (`jAccepted`).
      let status: number | undefined
      return withDeadline(RUN_JOB_STOP_DEADLINE_MS, undefined, signal => jfetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...sessionKeyHeader },
        body: '{}',
        signal,
      }).then(r => { status = r.status; return jAccepted(r) }), { keepRefusal: true }).catch((e: unknown) => {
        // One journal entry per Stop, pinned to the rejection its notice receives: a
        // failure `jfetch` or `jAccepted` already journaled keeps its own. A deadline
        // that cut the receipt, or a receipt lost before it, is journaled here with the
        // Stop's endpoint, method and the status its headers gave.
        const lost = e instanceof Error && (e.name === 'TimeoutError' || e.name === 'AcceptedBodyUnreadable')
        if (lost && !attachedReport(e)) {
          attachReport(e, recordError({
            source: 'api',
            message: e.message,
            ...(status !== undefined ? { status } : {}),
            endpoint: url,
            method: 'POST',
            code: e.name === 'TimeoutError' ? 'timeout' : 'receipt_unreadable',
          }))
        }
        throw e
      })
    },
  }
  return { runBackgroundJobs }
}
