import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen } from '@testing-library/react'
import WeekGrid, { parseCronSlots } from '../components/WeekGrid'
import { renderWithProviders } from './helpers'
import type { CronJob } from '../types'

/** Wednesday 2 Dec 2026, 12:00 UTC. The shown week runs from Monday 30 Nov to
 *  Sunday 6 Dec, so it holds the 1st of the month. */
const WEEK_WITH_THE_FIRST = new Date('2026-12-02T12:00:00Z')
/** Wednesday 9 Dec 2026, 12:00 UTC. The shown week, 7 to 13 Dec, holds no 1st. */
const WEEK_WITHOUT_THE_FIRST = new Date('2026-12-09T12:00:00Z')

const job = (cron_expr: string, overrides: Partial<CronJob> = {}): CronJob => ({
  id: 'j1',
  name: 'invoice run',
  message: 'run it',
  enabled: true,
  schedule: cron_expr,
  last_status: 'ok',
  cron_expr,
  timezone: 'UTC',
  ...overrides,
})

/** The grid columns (0 = Monday … 6 = Sunday) a job is drawn on. */
const columns = (j: CronJob, renderTz = 'UTC') =>
  [...new Set(parseCronSlots(j, renderTz).map(s => s.day))].sort((a, b) => a - b)

/** The grid columns of the UTC week holding `now` whose date passes `runs`. */
const columnsWhere = (now: Date, runs: (date: Date) => boolean) => {
  const mondayOffset = (now.getUTCDay() + 6) % 7
  return Array.from({ length: 7 }, (_, i) => i).filter(i =>
    runs(new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - mondayOffset + i))))
}

const isTheFirst = (d: Date) => d.getUTCDate() === 1
const ALL_COLUMNS = columnsWhere(WEEK_WITH_THE_FIRST, () => true)

describe('WeekGrid — jobs limited to days of the month or months of the year', () => {
  beforeEach(() => {
    vi.useFakeTimers({ now: WEEK_WITH_THE_FIRST })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('draws a monthly job (09:00 on the 1st) on the 1st only', () => {
    const expected = columnsWhere(WEEK_WITH_THE_FIRST, isTheFirst)
    expect(expected).not.toEqual([])
    const slots = parseCronSlots(job('0 9 1 * *'), 'UTC')
    expect(slots.map(s => [s.day, s.hour, s.minute])).toEqual(expected.map(day => [day, 9, 0]))
  })

  it('does not draw a monthly job in a week without the 1st', () => {
    vi.setSystemTime(WEEK_WITHOUT_THE_FIRST)
    expect(columnsWhere(WEEK_WITHOUT_THE_FIRST, isTheFirst)).toEqual([])
    expect(columns(job('0 9 1 * *'))).toEqual([])
  })

  it.each([
    ['0 9 1 * 5', 'the 1st or any Friday, as cron ORs the two day fields', (d: Date) => isTheFirst(d) || d.getUTCDay() === 5],
    ['0 9 */2 * *', 'odd dates', (d: Date) => d.getUTCDate() % 2 === 1],
    ['0 9 2/3 * *', 'every third date from the 2nd', (d: Date) => d.getUTCDate() >= 2 && (d.getUTCDate() - 2) % 3 === 0],
    ['0 9 1,3 * *', 'a list of dates', (d: Date) => [1, 3].includes(d.getUTCDate())],
    ['0 9 1-3 * *', 'a range of dates', (d: Date) => d.getUTCDate() <= 3],
    ['0 9 * * 1/2', 'every other weekday from Monday', (d: Date) => [1, 3, 5, 0].includes(d.getUTCDay())],
    ['0 9 1 1 *', '1 January', (d: Date) => d.getUTCMonth() === 0 && isTheFirst(d)],
    ['0 9 * 12 1', 'Mondays in December', (d: Date) => d.getUTCMonth() === 11 && d.getUTCDay() === 1],
    ['0 9 1-31 * 1', 'every date, as a day-of-month range is not "*"', () => true],
  ])('draws %s on %s', (expr, _what, runs) => {
    expect(columns(job(expr))).toEqual(columnsWhere(WEEK_WITH_THE_FIRST, runs))
    vi.setSystemTime(WEEK_WITHOUT_THE_FIRST)
    expect(columns(job(expr))).toEqual(columnsWhere(WEEK_WITHOUT_THE_FIRST, runs))
  })

  it.each(['0 9 L * *', '0 9 1 jan *', '0 9 1,L * *'])(
    'keeps drawing %s, a field the grid cannot read, on every day as before',
    (expr) => {
      expect(columns(job(expr))).toEqual(ALL_COLUMNS)
    },
  )

  it('draws a monthly job in another zone on the shown date it runs', () => {
    // 09:00 on the 1st in Melbourne (UTC+11 in December) is 22:00 the day before in UTC.
    const expected = columnsWhere(WEEK_WITH_THE_FIRST, d => isTheFirst(new Date(d.getTime() + 86_400_000)))
    expect(expected).not.toEqual([])
    const slots = parseCronSlots(job('0 9 1 * *', { timezone: 'Australia/Melbourne' }), 'UTC')
    expect(slots.map(s => [s.day, s.hour, s.minute])).toEqual(expected.map(day => [day, 22, 0]))
  })

  it('keeps drawing a weekly job on its weekday every week', () => {
    const onMonday = (d: Date) => d.getUTCDay() === 1
    expect(columns(job('0 9 * * 1'))).toEqual(columnsWhere(WEEK_WITH_THE_FIRST, onMonday))
    vi.setSystemTime(WEEK_WITHOUT_THE_FIRST)
    expect(columns(job('0 9 * * 1'))).toEqual(columnsWhere(WEEK_WITHOUT_THE_FIRST, onMonday))
  })

  it('draws the new week when one starts while the Calendar is open', () => {
    const sundayNight = new Date('2026-11-29T23:59:30Z')
    const monday = new Date(sundayNight.getTime() + 60_000)
    vi.setSystemTime(sundayNight)
    renderWithProviders(<WeekGrid jobs={[job('0 9 1 * *')]} onSelect={vi.fn()} renderTz="UTC" />)
    const dots = () => screen.queryAllByRole('button', { name: 'invoice run at 09:00 UTC' })
    expect(dots()).toHaveLength(columnsWhere(sundayNight, isTheFirst).length)
    act(() => { vi.advanceTimersByTime(60_000) })
    expect(dots()).toHaveLength(columnsWhere(monday, isTheFirst).length)
    expect(dots()).not.toHaveLength(columnsWhere(sundayNight, isTheFirst).length)
  })

  it('shows one dot per run of a monthly job in the Calendar view, not one per day', () => {
    renderWithProviders(<WeekGrid jobs={[job('0 9 1 * *')]} onSelect={vi.fn()} renderTz="UTC" />)
    expect(screen.getAllByRole('button', { name: 'invoice run at 09:00 UTC' }))
      .toHaveLength(columnsWhere(WEEK_WITH_THE_FIRST, isTheFirst).length)
  })
})
