import backendPhrases from '../lib/backendPhrases.json'
import type { CronJob } from '../types'

/** The whole reason a cron run carries when the user cancelled it and the
 *  cancel stopped everything (`cancel()` in
 *  `cron_service/service/run_teardown.py`, backend): "Cancelled by user after
 *  4s". A cancel whose kill failed appends "; kill failed: ..." and does not
 *  match, so that run keeps "Error".
 *
 *  It lives in `lib/backendPhrases.json` because it is backend prose this UI
 *  MATCHES rather than copy it renders.
 *  `test_the_schedule_page_reads_a_user_cancel_from_its_reason` pins it
 *  against the reason the backend writes. */
const CANCELLED_BY_USER = new RegExp(backendPhrases.cronCancelledByUserPattern)

/** Whether a job's last run ended cleanly because the user cancelled it.
 *
 *  The gateway records that run as `last_status: "error"` (it did not finish,
 *  so it must not read as `ok`), but it counts no failure: the user asked for
 *  it. Showing it as "Error" would report the cancel as a failure, so the
 *  Schedule page and the health signals read this instead. */
export function isCancelledByUser(job: Pick<CronJob, 'last_status' | 'last_error'>): boolean {
  if (job.last_status !== 'error') return false
  return typeof job.last_error === 'string' && CANCELLED_BY_USER.test(job.last_error)
}
