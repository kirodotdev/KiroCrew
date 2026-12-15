import { describe, expect, it } from 'vitest'
import { parseCronSlots } from '../components/WeekGrid'

const days = (expr: string) => {
  const job = { id: 'a', name: 'a', schedule: expr, cron_expr: expr, enabled: true, tz: 'UTC' }
  const slots = parseCronSlots(job as never, 'UTC', new Date(Date.UTC(2026, 5, 10, 12)))
  return [...new Set(slots.map(s => s.day))].sort()
}

describe('cron weekday names', () => {
  it('reads names like numbers', () => {
    expect(days('0 9 * * MON-FRI')).toEqual(days('0 9 * * 1-5'))
    expect(days('0 9 * * mon,wed')).toEqual([0, 2])
    expect(days('0 9 * * sun')).toEqual([6])
  })

  it('reads mixed case, names beside numbers, and a name with a day of month', () => {
    expect(days('0 9 * * Sat,Sun')).toEqual([5, 6])
    expect(days('0 9 * * mon,5')).toEqual([0, 4])
    expect(days('0 9 10 * wed')).toEqual(days('0 9 10 * 3'))
  })

  it('draws ranges that end on sunday like croniter', () => {
    expect(days('0 9 * * sat-sun')).toEqual([5, 6])
    expect(days('0 9 * * fri-sun')).toEqual([4, 5, 6])
  })

  it('draws name#k and nameL forms like their numeric tokens', () => {
    for (const [name, num] of [['fri#2', '5#2'], ['FRI#L', '5#L'], ['mon,fri#2', '1,5#2']]) {
      expect(days(`0 9 * * ${name}`)).toEqual(days(`0 9 * * ${num}`))
    }
    expect(days('0 9 * * fri#2')).toEqual([4])
    expect(days('0 9 * * 1,5#2')).toEqual([0, 4])
  })

  it('draws nothing for a name croniter rejects', () => {
    expect(days('0 9 * * monday')).toEqual([])
  })
})
