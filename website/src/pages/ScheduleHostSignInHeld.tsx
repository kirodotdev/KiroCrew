/**
 * What a job whose last scheduled run waited for the host's own sign-in offers.
 *
 * Only an edition with a host sign-in sends `host_sign_in_waiting` (the gateway's
 * `GET /api/crons`: the last run was held, the wait is on and the sign-in still
 * reads expired), so this draws nothing anywhere else. On a desktop the
 * Next Run cell shows the "Waiting for sign-in" `Badge` in place of the next
 * run (`ScheduleJobWhen.tsx`), and this draws the note and the button under it
 * in that same cell. On a phone, where that column is off screen, it is its own
 * full-width table row under the job, like the row's action error. That row
 * also carries every state pill the Next Run cell would show (`jobStatePill`:
 * Paused after N failures, Never runs and the rest), once and in full: beside
 * the pinned Actions column the cell has no room for a long one. The note is the one consequence, the same line the job
 * form's switch shows ("Without the sign-in, steps that use it fail."), and the
 * row's own `Btn` "Never wait for sign-in" turns the wait off for this job (`wait_for_host_sign_in: false`
 * through `PATCH /api/crons/{id}`); the form switch turns it back on. Once the
 * wait is off or the sign-in is back this draws nothing and the Next Run cell
 * shows the next run again.
 * Nothing closes it: the note is one line and the state ends when a run starts,
 * the wait is turned off or the sign-in is back.
 */
import { useState, type ReactNode } from 'react'
import { api } from '../api/client'
import ErrorNotice from '../components/ErrorNotice'
import { Badge, Btn } from '../components/ui'
import { TableCell, TableRow } from '../components/ui/table'
import { i18nT } from '../i18n/t'
import type { CronJob } from '../types'

/** The held state's badge, one line; a longer translation is cut, with the whole text on hover. */
export function HostSignInHeldBadge() {
  const word = i18nT('pages.schedulePage.host_sign_in_waits')
  return <Badge variant="warn" className="max-w-full min-w-0" title={word} data-testid="cron-host-sign-in-held"><span className="truncate">{word}</span></Badge>
}

export default function ScheduleHostSignInHeld({ job, onChanged, colSpan, pill = null }: { job: CronJob; onChanged: () => void; colSpan?: number; pill?: ReactNode }) {
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState<string | null>(null)
  const waiting = job.host_sign_in_waiting === true
  if (!waiting && (colSpan === undefined || !pill)) return null
  const stopWaiting = async () => {
    setSaving(true)
    setFailed(null)
    try {
      await api.updateCron(job.id, { wait_for_host_sign_in: false })
      onChanged()
    } catch (e: unknown) {
      setFailed(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed'))
    } finally {
      setSaving(false)
    }
  }
  const note = (
    <div className="flex flex-col items-start gap-1.5 text-[12px] text-muted whitespace-normal" role="note" data-testid="schedule-host-sign-in-held">
      <span>{i18nT('components.jobForm.wait_for_host_sign_in_hint')}</span>
      <Btn
        // The row opens the job on a press; this press is the button's own.
        onClick={e => { e.stopPropagation(); if (!saving) void stopWaiting() }}
        aria-disabled={saving || undefined}
        aria-busy={saving || undefined}
        data-testid="schedule-host-sign-in-dont-wait"
        title={i18nT('pages.schedulePage.host_sign_in_dont_wait')}
        className="max-w-full"
      >
        <span className="truncate">{i18nT('pages.schedulePage.host_sign_in_dont_wait')}</span>
      </Btn>
      <ErrorNotice message={failed} askAgent testId="schedule-host-sign-in-held-error" />
    </div>
  )
  // Desktop: under the badge in the Next Run cell. A paused job's cell shows
  // Paused instead, so the held badge comes along with the button there.
  if (colSpan === undefined) {
    return <div className="mt-1.5 flex flex-col items-start gap-1.5">{job.enabled === false && <HostSignInHeldBadge />}{note}</div>
  }
  return (
    <TableRow>
      <TableCell colSpan={colSpan}>
        {/* Above the page's scroll cue (an absolute gradient at the pinned
            column's edge), so the note's end is never faded under it. */}
        <div className="sticky left-4 z-[1] bg-card flex flex-col items-start gap-1.5 max-w-[calc(100cqw-2rem)] whitespace-normal">
          {pill}
          {/* A paused job's pill is Paused, so the held badge comes along. */}
          {waiting && job.enabled === false && <HostSignInHeldBadge />}
          {waiting && note}
        </div>
      </TableCell>
    </TableRow>
  )
}
