import { describe, expect, it } from 'vitest'
import { parseCronSlots } from '../components/WeekGrid'

const days = (expr: string) => {
  const job = { id: 'a', name: 'a', schedule: expr, cron_expr: expr, enabled: true, tz: 'UTC' }
  const slots = parseCronSlots(job as never, 'UTC', new Date(Date.UTC(2026, 5, 10, 12)))
  return [...new Set(slots.map(s => s.day))].sort()
}

describe('day-of-week range ending on Sunday', () => {
  it('reads 5-0 as Fri, Sat, Sun', () => {
    expect(days('0 9 * * 5-0')).toEqual([4, 5, 6])
    expect(days('0 9 * * 5-7')).toEqual([4, 5, 6])
    expect(days('0 9 * * 6-0')).toEqual([5, 6])
    expect(days('0 9 * * 1-0')).toEqual([0, 1, 2, 3, 4, 5, 6])
    expect(days('0 9 * * 5-0/2')).toEqual([4, 6])
    expect(days('0 9 * * 7-0')).toEqual([6])
  })

  it('keeps reversed ranges and 0-0 as croniter reads them', () => {
    expect(days('0 9 * * 5-1')).toEqual([])
    expect(days('0 9 * * 0-0')).toEqual([6])
    expect(days('0 9 * * monday')).toEqual([])
  })
})
