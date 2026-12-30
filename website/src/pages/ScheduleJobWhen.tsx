import type { ReactNode } from 'react'

import { JobApprovalLink, useJobApproval } from '../components/JobApproval'
import { NextRunIn } from '../components/NextRunIn'
import { useSecondClock } from '../hooks/useSecondClock'
import { Badge } from '../components/ui'
import { TableCell } from '../components/ui/table'
import { HostSignInHeldBadge } from './ScheduleHostSignInHeld'
import { isAutoPaused } from '../appRunState'
import { fmtDateTimeNumeric, fmtRelative, fmtTime } from '../i18n/format'
import { i18nT } from '../i18n/t'
import type { CronJob } from '../types'
import { isCancelledByUser } from '../utils/cronCancelled'
import { isPartlyBlocked } from '../utils/cronPartlyBlocked'
import { isPausedOneShot } from '../utils/cronOneShot'
import { runWaitingUntil } from '../utils/cronRunWait'
import { isTimedOut } from '../utils/cronTimedOut'
import { FailedRunReason } from './SchedulePageFailedRunReason'
import { pausedOneShotNote } from './scheduleOneShot'

/** A state pill: the shared Badge, one line (its own whitespace-nowrap); the
 *  Next Run column's width is set so the longest English pill fits, and a
 *  longer translation is cut, with the whole text on hover. */
function OneLinePill({ variant, text, title, testId }: { variant: 'err' | 'warn'; text: string; title?: string; testId?: string }) {
  return <Badge variant={variant} className="max-w-full min-w-0" title={title ?? text} data-testid={testId}><span className="truncate">{text}</span></Badge>
}

/** A past time as the row words it: "just now", else the locale's own
 *  relative form in the largest unit that fits ("9h ago", "1y ago"), which
 *  matches how the next run reads. */
function fmtAgo(ts: number, nowMs: number): string {
  if (Math.floor(nowMs / 1000 - ts) < 60) return i18nT('pages.schedulePage.just_now')
  return fmtRelative(ts * 1000, { numeric: 'always', now: nowMs })
}

/** A past time that keeps its wording current on a page left open, the way
 *  `NextRunIn` does for the next run: it reads the shared clock and re-renders
 *  only when its own label changes. */
function Ago({ ts, word = t => t }: { ts: number; word?: (time: string) => string }) {
  return <>{useSecondClock(nowMs => word(fmtAgo(ts, nowMs)))}</>
}

/** A run that met a spent usage limit: the wait for its reset while the reset is
 *  ahead, read against the shared clock so the line clears on a page left open,
 *  then the plain last-ran line. Never the red Failed badge. */
function UsageLimitWait({ until, ranAt }: { until?: number | null; ranAt: number }) {
  const at = typeof until === 'number' && until > 0 ? until : 0
  const waiting = useSecondClock(nowMs => at * 1000 > nowMs, at > 0)
  return waiting && at > 0
    ? <span className="block whitespace-normal text-[11px] leading-tight" data-testid="cron-usage-limit-wait">{i18nT('pages.schedulePage.usage_limit_wait', { time: fmtDateTimeNumeric(at) })}</span>
    : <span className="block truncate text-[11px]"><Ago ts={ranAt} word={time => i18nT('pages.schedulePage.last_ran_at', { time })} /></span>
}

/** `pausedOneShotNote` read against the shared clock, so the line appears when
 *  the job's time passes on a page left open. */
export function PausedOneShotNote({ job }: { job: CronJob }) {
  const note = useSecondClock(nowMs => pausedOneShotNote(job, nowMs / 1000), isPausedOneShot(job))
  return note ? <span className="block whitespace-normal text-[11px] leading-tight text-muted" data-testid="cron-one-shot-note">{note}</span> : null
}

/** Why the next run sits later than the schedule says: a job with auto-pause
 *  off (or a raised limit) that keeps failing backs off, and `next_run_ts`
 *  already carries the shift. The gateway sends `failure_backoff_until` only
 *  when the backoff moved the next run; a past value has elapsed and explains
 *  nothing. Read against the shared clock, so the note clears on a page left
 *  open. */
function useBackoffNote(j: CronJob): string {
  const until = j.failure_backoff_until ?? 0
  const delayed = useSecondClock(nowMs => until * 1000 > nowMs, until > 0)
  return delayed
    ? i18nT('pages.schedulePage.backing_off_after_n_failures', {
      count: j.consecutive_failures ?? 0,
      time: fmtTime(until),
    })
    : ''
}

/** The When column's table cell around `JobWhen`. Its hover text is the next
 *  run's full date, and the backoff that moved it while that lasts. `children`
 *  follow the job's state in the cell. */
export function JobWhenCell({ job: j, pillInRow, onOpenLog, children }: { job: CronJob; pillInRow?: boolean; onOpenLog?: () => void; children?: ReactNode }) {
  const next = j.next_run_ts ? fmtDateTimeNumeric(j.next_run_ts) : ''
  const note = useBackoffNote(j)
  const title = note ? `${next}\n${note}\n${i18nT('pages.schedulePage.backoff_ends_on_success')}` : next
  return <TableCell title={title}><div className="text-muted"><JobWhen job={j} pillInRow={pillInRow} onOpenLog={onOpenLog} />{children}</div></TableCell>
}

/** A run in flight. An open request stands beside it: the run may wait for the answer or go on. */
function RunningPill({ jobId }: { jobId: string }) {
  const request = useJobApproval(jobId, true)
  const running = <Badge variant="ok"><span aria-hidden="true" className="inline-block w-1.5 h-1.5 shrink-0 rounded-full bg-ok motion-safe:animate-pulse" />{i18nT('pages.schedulePage.running')}</Badge>
  if (!request) return running
  return <span className="flex flex-wrap items-center gap-1.5">{running}<OneLinePill variant="warn" text={i18nT('pages.chat.backgroundTasks.waiting_for_approval')} /><JobApprovalLink to={request} /></span>
}

/** The state that stands in for the next run (Waiting, Running, Paused, Paused
 *  after N failures, Waiting for sign-in, Never runs) as its `Badge`, or null
 *  when the next run itself shows. */
export function jobStatePill(j: CronJob): ReactNode {
  if (runWaitingUntil(j) !== null) {
    return <Badge variant="muted" title={i18nT('pages.schedulePage.waiting_to_start_hint')} data-testid="cron-waiting-badge">{i18nT('pages.schedulePage.waiting_to_start')}</Badge>
  } else if (j.is_running) {
    return <RunningPill jobId={j.id} />
  } else if (!j.enabled) {
    return isAutoPaused(j)
      ? <OneLinePill variant="err" text={i18nT('pages.membersPage.schedule_state_auto_paused', { count: j.consecutive_failures })} />
      : <Badge variant="warn">{i18nT('pages.schedulePage.paused')}</Badge>
  } else if (j.host_sign_in_waiting) {
    // Waiting for the host sign-in: no next run is coming until the sign-in is
    // back, so the badge stands in for "in 2s". The note and button follow it
    // (SchedulePage: in this cell, or on a phone the job's own line). Once the wait is off or the sign-in is back
    // the next run shows again, and the held attempt stays as "Last run ..."
    // below.
    return <HostSignInHeldBadge />
  } else if (j.never_runs) {
    return <OneLinePill variant="warn" text={i18nT('pages.schedulePage.never_runs')} title={i18nT('pages.schedulePage.never_runs_hint')} testId="cron-never-runs-badge" />
  }
  return null
}

/**
 * The When cell: when the job runs next and how its last run went, which is
 * also the job's status, so the list needs no Status column.
 *
 * Line 1 is the next run, or the state that replaces it: Waiting (a claimed run
 * in its start delay, with "Starts by" under it), Running, Paused (or paused
 * after N failures), Waiting for sign-in, Never runs; with `pillInRow` (a
 * phone) that state is drawn on the job's own line instead and line 1 is empty.
 * Line 2 is the last run, worded by how it
 * ended: a run stopped at its time limit reads Timeout, not Failed. A
 * healthy job reads "in 3h / Last run 2h ago" in the muted colour; only a
 * state the user may act on takes a colour, and its reason is the hover text.
 * A failed or timed-out run also shows, under its badge, the line of its error
 * that names the failure and a button to its run log (`onOpenLog`).
 */
export function JobWhen({ job: j, pillInRow = false, onOpenLog }: { job: CronJob; pillInRow?: boolean; onOpenLog?: () => void }) {
  const waitingUntil = runWaitingUntil(j)
  const note = useBackoffNote(j)
  // On a phone the state pill is drawn on the job's own line under it
  // (`ScheduleHostSignInHeld`, given `jobStatePill`), where it has the row's
  // width: beside the pinned Actions column the cell cannot show a long one.
  const pill = jobStatePill(j)
  const now: ReactNode = pill ? (pillInRow ? null : pill) : <span className="text-text"><NextRunIn ts={j.next_run_ts} /></span>

  let last: ReactNode = null
  if (waitingUntil !== null) {
    last = <span className="block whitespace-normal text-[11px] leading-tight" data-testid="cron-waiting-starts-by">{i18nT('pages.schedulePage.starts_by', { time: fmtTime(waitingUntil) })}</span>
  } else if (j.never_runs && j.enabled) {
    last = <span className="block whitespace-normal text-[11px] leading-tight text-warn-text" data-testid="cron-never-runs-note">{i18nT('pages.schedulePage.never_runs_note')}</span>
  } else if (j.is_running) {
    if (j.running_since) last = <span className="block truncate text-[11px]"><Ago ts={j.running_since} word={time => i18nT('pages.schedulePage.started_at', { time })} /></span>
  } else if (j.last_run_ts) {
    const ranAt = j.last_run_ts
    // A run that ended well is plain muted text. One that did not is a status:
    // a one-word `Badge` with the time beside it, which wraps under it when
    // the narrow column has no room for both. Its hover text never carries
    // `last_error`: that is error text, and a hover-only error is no surface
    // at all. The job's panel shows it with its hand-off (`ErrorNotice`).
    const ended = (variant: 'err' | 'warn', word: string, testId: string, title?: string) => (
      <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5" title={title} data-testid={testId}>
        <Badge variant={variant}>{word}</Badge>
        <span className="text-[11px]"><Ago ts={ranAt} /></span>
      </div>
    )
    last = j.last_status !== 'error'
      ? <span className="block truncate text-[11px]" title={j.last_result || ''}><Ago ts={ranAt} word={time => i18nT('pages.schedulePage.last_ran_at', { time })} /></span>
      : isPartlyBlocked(j)
        ? ended('warn', i18nT('pages.schedulePage.partial'), 'cron-partly-blocked-note', i18nT('pages.schedulePage.partial_hint'))
        : isCancelledByUser(j)
          ? ended('warn', i18nT('components.executionsView.cancelled'), 'cron-cancelled-badge')
          // Held for the host sign-in: the job did nothing wrong, so no red,
          // whether it still waits (the badge above) or not.
          : j.host_sign_in_held
            ? <span className="block truncate text-[11px]"><Ago ts={ranAt} word={time => i18nT('pages.schedulePage.last_ran_at', { time })} /></span>
          // Met a spent usage limit: a wait for the reset, never red, and after
          // the reset the plain last-ran line until the next run.
          : j.usage_limit_held
            ? <UsageLimitWait until={j.usage_limit_held_until} ranAt={ranAt} />
            : <>
              {isTimedOut(j)
                ? ended('err', i18nT('components.executionsView.timeout'), 'cron-timed-out-note')
                : ended('err', i18nT('pages.schedulePage.last_run_failed'), 'cron-failed-note')}
              {onOpenLog && <FailedRunReason job={j} onOpenLog={onOpenLog} />}
            </>
  }

  return (
    <>
      {now}
      {last}
      {/* Retry telemetry for the LAST run only, and only when
          `last_retry_run_ts` matches the run this row reports: a cancelled run
          advances `last_run_ts` without overwriting the count, so without the
          comparison a completed run's retries would read as the cancelled
          run's. The note wraps: "Retried 3 ti..." carries nothing. */}
      {!j.is_running && !!j.last_retry_count && j.last_retry_run_ts === j.last_run_ts && (
        <span className="block whitespace-normal text-[11px] leading-tight">
          {i18nT('pages.schedulePage.retried_n_times', { count: j.last_retry_count })}
        </span>
      )}
      {note && <span className="block whitespace-normal text-[11px] leading-tight text-warn-text">{note}</span>}
    </>
  )
}
