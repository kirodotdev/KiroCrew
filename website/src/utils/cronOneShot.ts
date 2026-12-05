import type { CronJob } from '../types'

/**
 * A one-shot (`at`) job that is not enabled. It has no next run, whether its
 * own run parked it, a failure paused it or the user paused it before its time,
 * so a manual run is the way it runs again: Run stays on for it.
 */
export function isPausedOneShot(job: CronJob): boolean {
  return !job.enabled && typeof job.at === 'number'
}
