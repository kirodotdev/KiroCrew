import { i18nT } from '../i18n/t'
import type { CronJob } from '../types'
import { isPausedOneShot } from '../utils/cronOneShot'

/**
 * "Missed its time while paused" for a paused one-shot that never ran and whose
 * time has passed; '' otherwise. A one-shot that ran gets none: the Next Run
 * cell's last-run line (`JobWhen`) says when it ran and how it ended.
 */
export function pausedOneShotNote(job: CronJob, nowSecs: number): string {
  if (!isPausedOneShot(job) || job.is_running || job.last_run_ts) return ''
  return (job.at as number) <= nowSecs ? i18nT('pages.schedulePage.one_shot_missed_while_paused') : ''
}
