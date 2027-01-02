import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { act } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import type { CronJob } from '../types'
import { JobWhen } from './ScheduleJobWhen'
import LogEntry from '../components/LogEntry'
import { JobRunText } from './SchedulePageJobRunText'

// A scheduled job whose last run met a spent usage limit waits for the reset:
// its row shows the wait in muted text, never the red "Failed" badge.
const RESET = 1_797_400_000
const job = (over: Partial<CronJob>) =>
  ({ id: 'j1', name: 'digest', enabled: true, last_run_ts: RESET - 3_600, last_status: 'error', ...over }) as CronJob
const WAIT = '[data-testid="cron-usage-limit-wait"]'
const FAILED = '[data-testid="cron-failed-note"]'

describe('JobWhen for a run held by the usage limit', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime((RESET - 60) * 1000)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('shows the wait with the reset time, not Failed, and clears it once the reset passes', () => {
    const { container } = renderWithProviders(<JobWhen job={job({ usage_limit_held: true, usage_limit_held_until: RESET })} />)
    expect(container.querySelector(WAIT)?.textContent).toMatch(/^Waiting for your usage limit, runs after /)
    expect(container.querySelector(FAILED)).toBeNull()
    act(() => { vi.advanceTimersByTime(61_000) })
    expect(container.querySelector(WAIT)).toBeNull()
    expect(container.querySelector(FAILED)).toBeNull()
  })

  it('after the reset, before the next run, reads as a plain last run, not Failed', () => {
    const { container } = renderWithProviders(<JobWhen job={job({ usage_limit_held: true, usage_limit_held_until: null })} />)
    expect(container.querySelector(WAIT)).toBeNull()
    expect(container.querySelector(FAILED)).toBeNull()
  })

  it('a failed run that did not hold still reads Failed', () => {
    const { container } = renderWithProviders(<JobWhen job={job({ usage_limit_held: false, usage_limit_held_until: null })} />)
    expect(container.querySelector(FAILED)).not.toBeNull()
    expect(container.querySelector(WAIT)).toBeNull()
  })
})

describe('JobRunText for a held run', () => {
  it('shows the run text muted under the usage-limit label, not as Last Error', () => {
    const { container } = renderWithProviders(<JobRunText job={job({ usage_limit_held: true, last_error: 'Usage limit reached' })} />)
    expect(container.querySelector('[data-testid="schedule-job-usage-limit-held"]')?.textContent).toContain('Usage limit reached')
    expect(container.textContent).not.toContain('Last Error')
  })
})

describe('JobRunText for a routine that a change paused', () => {
  it.each([
    ['output', { last_status: 'ok', last_result: 'Wrote the summary.' }],
    ['error', { last_error: 'no app' }],
  ])('says so, with the last %s under it', (what, run) => {
    const { container } = renderWithProviders(<JobRunText job={job({ ...run, routine_ended: true })} />)
    expect(container.querySelector('[data-testid="schedule-job-routine-ended"]')?.textContent).toContain('Ask for it again in “Ask Kiro Crew”')
    expect(container.querySelector(`[data-testid="schedule-job-last-${what}"]`)?.textContent).toContain(Object.values(run).at(-1))
  })
})

describe('LogEntry for a held run', () => {
  it('shows the muted usage-limit badge, not Timeout', () => {
    const entry = { run_id: 'r1', job_id: 'j1', job_name: 'digest', trigger: 'schedule', started_at: RESET - 3_600, finished_at: RESET - 3_590, duration_ms: 10_000, status: 'held', summary: '', error: '' }
    const { container } = renderWithProviders(<LogEntry entry={entry as never} jobId="j1" />)
    expect(container.querySelector('[data-testid="log-entry-usage-limit-held"]')?.textContent).toBe('Usage limit')
    expect(container.textContent).not.toContain('Timeout')
  })
})
