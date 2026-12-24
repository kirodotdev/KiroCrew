import ErrorNotice from '../components/ErrorNotice'
import { Btn } from '../components/ui'
import type { CronJob } from '../types'
import { i18nT } from '../i18n/t'

/** A script cron's failure as `cron_script._script_exit_error` words it:
 *  "Script exited with code N." and then the end of the script's stderr. */
const SCRIPT_EXIT = /^Script exited with code -?\d+\./

/** The line of a failed run's `last_error` that names the failure. The
 *  runner's closing "Next: ..." hint names no failure, so it is skipped. A
 *  Python traceback opens with "Traceback (most recent call last):", which
 *  says nothing, and ends with the exception, so it reads the last line there.
 *  A script's exit header is followed by the end of its stderr, which ends
 *  with what it raised, so that last line is read; with no stderr kept, the
 *  header itself. */
export function failedRunReasonLine(lastError: string): string {
  const lines = lastError.split('\n').map(l => l.trim()).filter(l => l && !l.startsWith('Next: '))
  if (lines.length === 0) return ''
  if (SCRIPT_EXIT.test(lines[0])) return lines.length > 1 ? lines[lines.length - 1] : lines[0]
  return lines.some(l => /^Traceback \(/.test(l)) ? lines[lines.length - 1] : lines[0]
}

/** Under a failed job's status badge: why its last run failed, and the way to
 *  that run's log, so the row does not end at a bare "Error". The whole text
 *  stays in the job dialog's Last Error.
 *
 *  `partial`, not `blocking`: the list itself works and the red badge already
 *  marks the job, so each failed row is a status line rather than an alert
 *  announced on every load. The row holds no draft, so the hand-off loses
 *  nothing. Clicks stop here: the row's own click opens the Details tab. */
export function FailedRunReason({ job, onOpenLog }: { job: CronJob; onOpenLog: () => void }) {
  // A run that failed without a recorded reason still gets the way to its log.
  const reason = failedRunReasonLine(job.last_error || '')
  return (
    <span role="presentation" className="block whitespace-normal" onClick={e => e.stopPropagation()}>
      {reason && <ErrorNotice
        message={reason}
        variant="inline"
        impact="partial"
        showIcon={false}
        askAgent
        actionPlacement="below"
        className="flex-wrap text-[11px] leading-tight"
        messageClassName="line-clamp-2"
        testId="cron-failed-reason"
      />}
      <Btn
        type="button"
        className="mt-1 px-1.5 py-0.5 text-[11px] leading-tight"
        onClick={onOpenLog}
        data-testid="cron-failed-open-log"
      >
        {i18nT('pages.membersPage.schedule_open_run_log')}
      </Btn>
    </span>
  )
}
