import { describe, it, expect } from 'vitest'
import { buildBody, parseJobDefaults, unroundedInterval } from '../components/JobForm'
import type { CronJob } from '../types'

function makeJob(every_secs: number): CronJob {
  return { id: 'test', name: 'test', message: 'test', schedule: '', every_secs, enabled: true } as CronJob
}

const noopError = () => {}

/** The interval stored once an edit saves `moved` over the job as it opened.
 *  The PATCH keeps the stored interval when `every` is left out. */
function storedAfterEdit(job: CronJob, moved: object = { name: 'renamed' }): number | undefined {
  const opened = parseJobDefaults(job)
  const body = buildBody({ ...opened, ...moved }, 'UTC', noopError, { ...opened, tz: null })
  return (body?.every ?? job.every_secs) as number | undefined
}
const roundTrip = (every_secs: number) => storedAfterEdit(makeJob(every_secs))

describe('parseJobDefaults interval unit selection', () => {
  it('keeps a 90-minute job in minutes instead of rounding it to 2 hours', () => {
    // 5400 is >= 3600, so the magnitude test chose 'hours' and Math.round(1.5)
    // produced 2. The schedule is exactly representable as 90 minutes.
    const parsed = parseJobDefaults(makeJob(5400))
    expect(parsed.intUnit).toBe('minutes')
    expect(parsed.intVal).toBe(90)
  })

  it('keeps a 36-hour job in hours instead of rounding it to 2 days', () => {
    // The same defect one unit up: 129600 >= 86400 chose 'days', round(1.5) = 2.
    const parsed = parseJobDefaults(makeJob(129600))
    expect(parsed.intUnit).toBe('hours')
    expect(parsed.intVal).toBe(36)
  })

  it.each([
    ['90 minutes', 5400],
    ['36 hours', 129600],
    ['150 minutes', 9000],
    ['1 hour', 3600],
    ['2 hours', 7200],
    ['1 day', 86400],
    ['30 minutes', 1800],
    ['1 week', 604800],
    ['90 seconds', 90],
    ['1 hour 30 seconds', 3630],
  ])('round-trips %s unchanged through the editor', (_label, secs) => {
    // This is the whole defect: opening a job and saving an unrelated field
    // must not rewrite its schedule.
    expect(roundTrip(secs)).toBe(secs)
  })

  it('still prefers the largest EXACT unit, not merely the smallest one', () => {
    // A minutes-only rule would round-trip correctly too, but would show a
    // daily job as "1440 minutes". Exactness is necessary, not sufficient.
    expect(parseJobDefaults(makeJob(86400)).intUnit).toBe('days')
    expect(parseJobDefaults(makeJob(7200)).intUnit).toBe('hours')
  })

  it('leaves a sub-minute schedule on the pre-existing nearest-unit behaviour', () => {
    // 90s divides into no unit this form offers. Widening the unit set is a
    // separate question from this defect, so the old choice is deliberately
    // preserved rather than quietly changed under cover of the fix.
    const parsed = parseJobDefaults(makeJob(90))
    expect(parsed.intUnit).toBe('minutes')
    expect(parsed.intVal).toBe(2)
  })

  it('never produces an interval below the input control minimum of 1', () => {
    const parsed = parseJobDefaults(makeJob(10))
    expect(parsed.intVal).toBeGreaterThanOrEqual(1)
  })
})

describe.each([undefined, null])('interval schedule fallback with every_secs=%s', every_secs => {
  it.each([
    ['every 90m', 5400],
    ['every 5m', 300],
    ['every 900s', 900],
    ['every 2h', 7200],
  ])('reads %s, and an unchanged edit keeps it', (schedule, seconds) => {
    const job = { ...makeJob(seconds), schedule, every_secs }
    const parsed = parseJobDefaults(job)
    expect(parsed.savedEverySecs).toBe(seconds)
    expect(storedAfterEdit(job)).toBe(every_secs)
  })
})

it('prefers every_secs over the displayed interval', () => {
  const parsed = parseJobDefaults({ ...makeJob(7200), schedule: 'every 90m' })
  expect(parsed).toMatchObject({ savedEverySecs: 7200, intVal: 2, intUnit: 'hours' })
})

describe('an interval the fields can only show rounded', () => {
  it('is left as stored when something else is edited', () => {
    // 90 s shows as 2 minutes; saving a rename must not store 120 s.
    expect(parseJobDefaults(makeJob(90)).intVal).toBe(2)
    expect(storedAfterEdit(makeJob(90))).toBe(90)
  })

  it('is replaced once the count or the unit is changed', () => {
    expect(storedAfterEdit(makeJob(90), { intVal: 3 })).toBe(180)
    expect(storedAfterEdit(makeJob(90), { intUnit: 'hours' })).toBe(7200)
  })

  it('is named as written, and a whole number of minutes is not', () => {
    expect(unroundedInterval(90)).toBe('1m 30s')
    expect(unroundedInterval(5430)).toBe('1h 30m 30s')
    expect(unroundedInterval(5400)).toBeNull()
  })
})
