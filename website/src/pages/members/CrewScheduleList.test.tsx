import { describe, it, expect, vi, onTestFinished } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
// `/all` for the Japanese catalog: `../../i18n` registers English only.
import { i18next } from '../../i18n/all'
import CrewScheduleList from './CrewScheduleList'
import type { CronJob } from '../../types'

/* The profile card's Schedules tab (crewmate-panel IA) is a READABLE list, not
 * the crew editor's pane: one row per schedule that wakes this crewmate, with
 * the two facts a person asks — when it last ran and when it runs next — and a
 * state pill. Nothing here edits; a row opens the Schedule page and the footer
 * pushes the create form. These cases pin the row's facts and its state
 * vocabulary against the job record, in isolation from the page that feeds it.
 */

const NOW = 1_800_000_000 // epoch seconds; `nowTs` is seconds on the page too

function job(overrides: Partial<CronJob> & { id: string; name: string }): CronJob {
  return {
    message: 'go', enabled: true, schedule: '0 9 * * *', last_status: '',
    ...overrides,
  } as CronJob
}

const setup = (jobs: CronJob[], loading = false, error = false) => {
  const onOpenAll = vi.fn()
  const onOpenJob = vi.fn()
  const onCreate = vi.fn()
  render(<CrewScheduleList jobs={jobs} loading={loading} error={error} nowTs={NOW} onOpenAll={onOpenAll} onOpenJob={onOpenJob} onCreate={onCreate} />)
  return { onOpenAll, onOpenJob, onCreate }
}

const rows = () => screen.getAllByTestId('crew-schedule-row')
const rowByName = (name: string) => rows().find((row) => within(row).queryByText(name))!

describe('CrewScheduleList rows', () => {
  it('names each schedule, says when it runs, and carries no edit controls', () => {
    setup([
      job({ id: 'j1', name: 'triage new issues', schedule: '0 9 * * *' }),
      job({ id: 'j2', name: 'weekly digest', schedule: 'every 7d', enabled: false }),
    ])
    const [first, second] = rows()
    expect(first).toHaveTextContent('triage new issues')
    expect(first).toHaveTextContent('0 9 * * *')
    expect(second).toHaveTextContent('weekly digest')
    expect(second).toHaveTextContent('every 7d')
    // Readable, not editable: the editor's row controls (pause / run / open) are
    // not here, and neither is the editor's section.
    expect(screen.queryByTestId('wake-row')).toBeNull()
    expect(screen.queryByTestId('crew-wake-section')).toBeNull()
  })

  it('reads on / paused / running off `enabled` and `is_running`, running first', () => {
    setup([
      job({ id: 'on', name: 'on', enabled: true }),
      job({ id: 'paused', name: 'paused', enabled: false }),
      // Running wins over the enabled flag: the pill says what is happening now.
      job({ id: 'run', name: 'run', enabled: true, is_running: true }),
    ])
    const byName = rowByName
    expect(byName('on')).toHaveAttribute('data-state', 'on')
    expect(within(byName('on')).getByTestId('crew-schedule-state')).toHaveTextContent('Active')
    expect(byName('paused')).toHaveAttribute('data-state', 'paused')
    expect(within(byName('paused')).getByTestId('crew-schedule-state')).toHaveTextContent('Paused')
    expect(byName('run')).toHaveAttribute('data-state', 'running')
    expect(within(byName('run')).getByTestId('crew-schedule-state')).toHaveTextContent('Running')
  })

  it('says a schedule has not run yet rather than inventing a last run', () => {
    setup([job({ id: 'j1', name: 'fresh' })])
    expect(rows()[0]).toHaveTextContent('Has not run yet')
    expect(rows()[0]).not.toHaveTextContent(/Last run/)
  })

  it('reports failed runs inline and once through an actionable notice below the list', () => {
    setup([
      job({ id: 'ok', name: 'ok', last_run_ts: NOW - 3600, last_status: 'ok' }),
      job({ id: 'bad', name: 'bad', last_run_ts: NOW - 3600, last_status: 'error' }),
      job({ id: 'bad-two', name: 'bad-two', last_run_ts: NOW - 7200, last_status: 'failed' }),
      job({ id: 'pending', name: 'pending', last_run_ts: NOW - 3600, last_status: 'pending' }),
    ])
    const byName = rowByName
    expect(byName('ok')).toHaveTextContent(/Last run/)
    expect(byName('ok')).not.toHaveTextContent('failed')
    expect(byName('bad')).toHaveTextContent('failed')
    expect(byName('bad-two')).toHaveTextContent('failed')
    expect(byName('pending')).not.toHaveTextContent('failed')

    const notice = screen.getByTestId('crew-schedule-run-error')
    expect(screen.getAllByTestId('crew-schedule-run-error')).toHaveLength(1)
    expect(notice).toHaveAttribute('role', 'alert')
    // Names the first failed job (list order) and counts the rest.
    expect(notice).toHaveTextContent('“bad” and 1 other schedule failed on their last run.')
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(notice.closest('button')).toBeNull()
    const list = rows()[0].closest('ul')!
    expect(list.compareDocumentPosition(notice) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('marks a job whose cron matches no calendar date as never running, off the row field', () => {
    setup([
      // The gateway's `never_runs`: the expression saves but has no next run.
      job({ id: 'feb31', name: 'Feb 31 job', schedule: 'At 12:00 AM, on day 31 of the month, only in February', never_runs: true, next_run_ts: null }),
      job({ id: 'daily', name: 'daily', never_runs: false, next_run_ts: NOW + 600 }),
      // An older gateway sends no field, which reads as a job that runs.
      job({ id: 'old', name: 'old gateway', next_run_ts: NOW + 900 }),
    ])
    const row = rowByName('Feb 31 job')
    expect(row).toHaveAttribute('data-state', 'never-runs')
    const pill = within(row).getByTestId('crew-schedule-state')
    expect(pill).toHaveTextContent('Never runs')
    expect(pill).toHaveAttribute('title', expect.stringMatching(/matches no calendar date/))
    expect(row).not.toHaveTextContent('Next run')
    // The reason sits in the row text too, where the next run would read.
    expect(within(row).getByTestId('crew-schedule-never-runs-note')).toHaveTextContent('No date matches · edit the schedule')
    expect(screen.getAllByTestId('crew-schedule-never-runs-note')).toHaveLength(1)
    // Up next skips it: a job with no next run is not the next thing to happen.
    expect(screen.getByTestId('crew-schedule-next')).toHaveTextContent('daily')
    for (const name of ['daily', 'old gateway']) {
      expect(rowByName(name)).toHaveAttribute('data-state', 'on')
      expect(within(rowByName(name)).getByTestId('crew-schedule-state')).toHaveTextContent(/^Active$/)
    }
  })

  it('keeps a paused job paused even when its cron matches no date', () => {
    setup([job({ id: 'p', name: 'paused feb31', enabled: false, never_runs: true, next_run_ts: null })])
    expect(rowByName('paused feb31')).toHaveAttribute('data-state', 'paused')
    expect(within(rowByName('paused feb31')).getByTestId('crew-schedule-state')).toHaveTextContent(/^Paused$/)
  })

  it('names a single failed job and opens its run log from the notice', () => {
    const { onOpenJob } = setup([
      job({ id: 'ok', name: 'ok', last_run_ts: NOW - 3600, last_status: 'ok' }),
      job({ id: 'bad', name: 'nightly digest', last_run_ts: NOW - 3600, last_status: 'error' }),
    ])
    const notice = screen.getByTestId('crew-schedule-run-error')
    expect(notice).toHaveTextContent('“nightly digest” failed on its last run.')
    fireEvent.click(within(notice).getByRole('button', { name: 'Open run log' }))
    expect(onOpenJob).toHaveBeenCalledWith('bad', 'logs')
  })

  it('raises no notice for a job the user paused, but keeps its row mark', () => {
    setup([
      job({ id: 'p', name: 'paused by me', enabled: false, user_paused: true, last_run_ts: NOW - 86400, last_status: 'error', consecutive_failures: 1 }),
    ])
    expect(rowByName('paused by me')).toHaveTextContent('failed')
    expect(within(rowByName('paused by me')).getByTestId('crew-schedule-state')).toHaveTextContent(/^Paused$/)
    expect(screen.queryByTestId('crew-schedule-run-error')).toBeNull()
  })

  it('says why an auto-paused job stopped and names it first, with the log and the hand-off', () => {
    const { onOpenJob } = setup([
      job({ id: 'a', name: 'board sync', enabled: false, user_paused: false, last_run_ts: NOW - 86400, last_status: 'error', consecutive_failures: 5 }),
      job({ id: 'b', name: 'active one', enabled: true, next_run_ts: NOW + 60, last_run_ts: NOW - 60, last_status: 'error' }),
    ])
    const row = rowByName('board sync')
    expect(row).toHaveAttribute('data-state', 'auto-paused')
    expect(within(row).getByTestId('crew-schedule-state')).toHaveTextContent('Paused after 5 failures')
    // The stopped job is named first, even though it sorts last in the list.
    const notice = screen.getByTestId('crew-schedule-run-error')
    expect(notice).toHaveTextContent('“board sync” and 1 other schedule failed on their last run.')
    // Two controls: the run log (whose dialog carries Resume) and the hand-off.
    expect(within(notice).getAllByRole('button').map((b) => b.textContent)).toEqual(['Open run log', 'Ask the agent'])
    fireEvent.click(within(notice).getByRole('button', { name: 'Open run log' }))
    expect(onOpenJob).toHaveBeenCalledWith('a', 'logs')
  })

  it('keeps a fired one-shot that failed in the notice', () => {
    setup([
      job({ id: 'o', name: 'one shot', enabled: false, user_paused: true, parked_after_run: true, last_run_ts: NOW - 60, last_status: 'error', consecutive_failures: 1 }),
    ])
    expect(screen.getByTestId('crew-schedule-run-error')).toHaveTextContent('“one shot” failed on its last run.')
  })

  it('raises no notice when a later run succeeded', () => {
    // `last_status` is the latest run's; an older failure is gone once one passes.
    setup([job({ id: 'r', name: 'recovered', last_run_ts: NOW - 60, last_status: 'ok', consecutive_failures: 0 })])
    expect(screen.queryByTestId('crew-schedule-run-error')).toBeNull()
  })

  it('does not report a run held by the usage limit as failed', () => {
    setup([job({ id: 'h', name: 'held one', last_run_ts: NOW - 60, last_status: 'error', last_error: 'Usage limit reached', usage_limit_held: true })])
    expect(rowByName('held one')).not.toHaveTextContent('failed')
    expect(screen.queryByTestId('crew-schedule-run-error')).toBeNull()
  })

  it('does not report a run the user cancelled as failed', () => {
    setup([job({ id: 'c', name: 'cancelled one', last_run_ts: NOW - 60, last_status: 'error', last_error: 'Cancelled by user after 4s' })])
    expect(rowByName('cancelled one')).not.toHaveTextContent('failed')
    expect(screen.queryByTestId('crew-schedule-run-error')).toBeNull()
  })

  it('names a run stopped at its time limit as timed out, not failed', () => {
    setup([
      job({ id: 't', name: 'hanger', enabled: false, user_paused: false, last_run_ts: NOW - 60, last_status: 'error', last_error: 'Timed out after 120s', consecutive_failures: 5 }),
      job({ id: 'f', name: 'crasher', last_run_ts: NOW - 60, last_status: 'error', last_error: 'command failed (exit_code=1)' }),
    ])
    expect(rowByName('hanger')).toHaveTextContent('· timed out')
    expect(rowByName('hanger')).not.toHaveTextContent('· failed')
    expect(rowByName('crasher')).toHaveTextContent('· failed')
  })

  it('shows the next run only for an enabled schedule with a future time', () => {
    setup([
      job({ id: 'soon', name: 'soon', next_run_ts: NOW + 90 * 60 }),
      // Paused: a stale next_run_ts must not promise a run that will not happen.
      job({ id: 'paused', name: 'paused', enabled: false, next_run_ts: NOW + 90 * 60 }),
      // Past: the scheduler has not re-armed yet; saying "next in -5m" is wrong.
      job({ id: 'late', name: 'late', next_run_ts: NOW - 300 }),
    ])
    const byName = rowByName
    expect(byName('soon')).toHaveTextContent(/Next in 1 hr.*30 min/)
    expect(byName('paused')).not.toHaveTextContent(/Next in/)
    expect(byName('late')).not.toHaveTextContent(/Next in/)
  })

  it('orders rows by next run and names the soonest enabled one as Up next', () => {
    setup([
      job({ id: 'b', name: 'later', next_run_ts: NOW + 7200 }),
      job({ id: 'a', name: 'sooner', next_run_ts: NOW + 600 }),
      // An earlier time on a PAUSED job is not up next: it will not fire.
      job({ id: 'c', name: 'paused-first', enabled: false, next_run_ts: NOW + 60 }),
      job({ id: 'd', name: 'never', next_run_ts: null }),
    ])
    expect(rows().map((r) => r.textContent).map((text) => ['paused-first', 'sooner', 'later', 'never'].find((name) => text?.includes(name)))).toEqual(['paused-first', 'sooner', 'later', 'never'])
    const next = screen.getByTestId('crew-schedule-next')
    expect(next).toHaveTextContent('Up next')
    expect(next).toHaveTextContent('sooner')
    expect(next).toHaveTextContent('Runs in 10 min')
  })

  it('says the countdowns in unit words inside the Japanese sentences (#35442)', async () => {
    onTestFinished(() => i18next.changeLanguage('en'))
    await i18next.changeLanguage('ja')
    setup([
      job({ id: 'a', name: 'sooner', next_run_ts: NOW + 13 * 60 }),
      job({ id: 'b', name: 'later', next_run_ts: NOW + 90 * 60 }),
    ])
    expect(screen.getByTestId('crew-schedule-next')).toHaveTextContent('13 分後に実行')
    expect(rowByName('sooner')).toHaveTextContent('次回は13 分後')
    expect(rowByName('later')).toHaveTextContent('次回は1 時間30 分後')
  })

  it('has no Up next card when nothing enabled is due', () => {
    setup([job({ id: 'p', name: 'paused', enabled: false, next_run_ts: NOW + 60 })])
    expect(screen.queryByTestId('crew-schedule-next')).toBeNull()
  })

  it('reads a schedule a paused Bot skips as Paused, while one that runs several agents still runs', () => {
    render(<CrewScheduleList botPaused nowTs={NOW} loading={false} onOpenAll={vi.fn()} onOpenJob={vi.fn()} onCreate={vi.fn()} jobs={[
      job({ id: 'own', name: 'own', member_id: 'ada', next_run_ts: NOW + 600 }),
      job({ id: 'seq', name: 'seq', agent_sequence: ['ada', 'bo'], next_run_ts: NOW + 7200 }),
    ]} />)
    expect(rowByName('own')).toHaveAttribute('data-state', 'paused')
    expect(within(rowByName('own')).getByTestId('crew-schedule-state')).toHaveTextContent('Paused')
    expect(rowByName('own')).not.toHaveTextContent(/Next in/)
    expect(within(rowByName('seq')).getByTestId('crew-schedule-state')).toHaveTextContent('Active')
    expect(screen.getByTestId('crew-schedule-next')).toHaveTextContent('seq')
    expect(screen.getByTestId('crew-schedule-next')).not.toHaveTextContent('own')
  })

  it('keeps a member-bound schedule that runs several agents running while its Bot is paused', () => {
    render(<CrewScheduleList botPaused nowTs={NOW} loading={false} onOpenAll={vi.fn()} onOpenJob={vi.fn()} onCreate={vi.fn()} jobs={[
      job({ id: 'bound', name: 'bound', member_id: 'ada', agent_sequence: ['ada', 'bo'], next_run_ts: NOW + 600 }),
    ]} />)
    expect(rowByName('bound')).toHaveAttribute('data-state', 'on')
    expect(within(rowByName('bound')).getByTestId('crew-schedule-state')).toHaveTextContent('Active')
    expect(rowByName('bound')).toHaveTextContent(/Next in/)
    expect(screen.getByTestId('crew-schedule-next')).toHaveTextContent('bound')
  })
})

describe('CrewScheduleList states and doors', () => {
  it('a row opens that job; the footer opens the Schedule page and the create form', () => {
    const j = job({ id: 'j1', name: 'triage new issues' })
    const { onOpenAll, onOpenJob, onCreate } = setup([j])
    fireEvent.click(screen.getByRole('button', { name: /triage new issues/ }))
    expect(onOpenJob).toHaveBeenCalledWith('j1')
    expect(onOpenAll).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('crew-schedule-open-all'))
    expect(onOpenAll).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByTestId('crew-schedule-create'))
    expect(onCreate).toHaveBeenCalledTimes(1)
  })

  it('says only that there are no schedules when the mate already wakes on its own', () => {
    // The Heartbeat row above the list says the mate wakes on its own; the
    // empty line must not say the opposite.
    render(<CrewScheduleList jobs={[]} loading={false} nowTs={NOW} onOpenAll={vi.fn()} onOpenJob={vi.fn()} onCreate={vi.fn()} selfWaking />)
    expect(screen.getByTestId('crew-schedule-empty')).toHaveTextContent('No schedules yet.')
    expect(screen.getByTestId('crew-schedule-empty')).not.toHaveTextContent(/Nothing wakes/)
  })

  it('says in words that nothing wakes the mate, with the create door still offered', () => {
    setup([])
    expect(screen.getByTestId('crew-schedule-empty')).toHaveTextContent(/Nothing wakes this bot on its own yet/)
    expect(screen.getByTestId('crew-schedule-create')).toHaveTextContent('New schedule')
    // No `0` anywhere: a count of none is the empty line's job.
    expect(screen.queryByText('0')).toBeNull()
  })

  it('shows a skeleton, not the empty line, while the first read is in flight', () => {
    setup([], true)
    expect(screen.queryByTestId('crew-schedule-empty')).toBeNull()
    expect(screen.queryByTestId('crew-schedule-row')).toBeNull()
    // The create door stays: a list that is still loading can still be added to.
    expect(screen.getByTestId('crew-schedule-create')).toBeInTheDocument()
  })

  it('uses the shared actionable error when the first read fails', () => {
    setup([], false, true)
    const notice = screen.getByTestId('crew-schedule-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(screen.queryByTestId('crew-schedule-empty')).toBeNull()
  })

  it('keeps showing retained rows below the actionable error after a refetch fails', () => {
    setup([job({ id: 'j1', name: 'triage new issues' })], false, true)
    const notice = screen.getByTestId('crew-schedule-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(rows()).toHaveLength(1)
    expect(rows()[0]).toHaveTextContent('triage new issues')
    expect(notice.compareDocumentPosition(rows()[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('keeps showing the rows it has while a refetch is in flight', () => {
    setup([job({ id: 'j1', name: 'triage new issues' })], true)
    expect(rows()).toHaveLength(1)
  })
})
