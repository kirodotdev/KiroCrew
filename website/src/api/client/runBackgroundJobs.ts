/**
 * A cron run's and a sub-agent run's background jobs (`/api/crons/{id}/background-jobs`,
 * `/api/spawn/{id}/background-jobs`): the list while the run goes, and a Stop for one
 * job. Behind the `kas_background_jobs` Feature Preview; off, the list is empty.
 *
 * Each job is the chat panel's own wire form (`BackgroundTask`), with an empty `slot`
 * (a run is not a chat) and `can_read_output` false.
 */

import type { BackgroundTask } from './backgroundTasks'
import type { ClientTransport } from './transport'

/** Whose run: a cron job's or a sub-agent's. */
export type RunJobsSource = 'cron' | 'spawn'

export interface RunBackgroundJobList {
  enabled: boolean
  jobs: BackgroundTask[]
}

const base = (source: RunJobsSource, id: string) =>
  (source === 'cron' ? '/api/crons/' : '/api/spawn/') + encodeURIComponent(id) + '/background-jobs'

export function createRunBackgroundJobsEndpoints({ get, post, j }: ClientTransport) {
  const runBackgroundJobs = {
    runBackgroundJobs: (source: RunJobsSource, id: string, signal?: AbortSignal): Promise<RunBackgroundJobList> =>
      get(base(source, id), undefined, signal).then(j),
    runBackgroundJobStop: (source: RunJobsSource, id: string, taskId: string): Promise<{ task_id?: string; confirmed?: boolean }> =>
      post(base(source, id) + '/' + encodeURIComponent(taskId) + '/stop', {}).then(j),
  }
  return { runBackgroundJobs }
}
