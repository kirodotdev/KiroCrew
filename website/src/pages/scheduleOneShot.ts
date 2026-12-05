import { fmtTime } from '../i18n/format'
import { i18nT } from '../i18n/t'
import type { CronJob } from '../types'
import { isPausedOneShot } from '../utils/cronOneShot'

/**
 * Whether a paused one-shot has run, or missed its time, in plain words; '' when
 * neither. A failed run's outcome stays with the status badge and Last result.
 */
export function pausedOneShotNote(job: CronJob, nowSecs: number): string {
  if (!isPausedOneShot(job) || job.is_running) return ''
  if (job.last_run_ts) return i18nT('pages.schedulePage.one_shot_last_ran', { time: fmtTime(job.last_run_ts) })
  return (job.at as number) <= nowSecs ? i18nT('pages.schedulePage.one_shot_missed_while_paused') : ''
}
