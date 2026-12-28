import backendPhrases from '../lib/backendPhrases.json'
import type { CronJob } from '../types'

/** The opening of each reason a cron run carries when it was stopped at the
 *  job's time limit (`timeout_secs`, the form's Time limit; backend): "Timed out
 *  after 120s" from the run's own deadline
 *  (`cron_service/service/run_execution.py`, which may add who was waiting for
 *  approval) and "Reaped after 130s (exceeded 120s deadline)" from the reaper
 *  (`run_teardown.py`, which may add "; kill failed: ...").
 *
 *  It lives in `lib/backendPhrases.json` because it is backend prose this UI
 *  MATCHES rather than copy it renders. `test_cron_timeout_status_phrase.py`
 *  pins it against the reason each of those writes. */
const TIMED_OUT = new RegExp(backendPhrases.cronTimedOutPattern)

/** Whether a job's last run failed because it reached its time limit, so the
 *  Schedule page can name that cause instead of a bare "Failed". */
export function isTimedOut(job: Pick<CronJob, 'last_status' | 'last_error'>): boolean {
  if (job.last_status !== 'error') return false
  return typeof job.last_error === 'string' && TIMED_OUT.test(job.last_error)
}
