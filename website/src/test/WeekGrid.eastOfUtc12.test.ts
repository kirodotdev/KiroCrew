/**
 * A job in a zone 12 or more hours ahead of UTC (Auckland, Fiji, Tonga, Samoa,
 * Kiritimati) must land on its real day in the grid when the grid is drawn in
 * another zone. The week anchor is a noon-UTC instant; read back through such a
 * zone it is already the next calendar day, which shifts the whole week a day.
 *
 * Each expectation comes from a brute-force scan of real instants read through
 * Intl, so no case pins a weekday or an offset by hand.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { parseCronSlots } from '../components/WeekGrid'
import { convertCronTime } from '../utils/tz'
import type { CronJob } from '../types'

const job = (cron_expr: string, timezone: string): CronJob => ({
  id: 'j1',
  name: 'report',
  message: 'run it',
  enabled: true,
  schedule: cron_expr,
  last_status: 'ok',
  cron_expr,
  timezone,
})

// Grid days run 0 = Monday .. 6 = Sunday.
const GRID_WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const DAY_MS = 86_400_000
const STEP_MS = 15 * 60_000

const formatters = new Map<string, Intl.DateTimeFormat>()
function wallClock(at: Date, tz: string) {
  let fmt = formatters.get(tz)
  if (!fmt) {
    fmt = new Intl.DateTimeFormat('en-US', {
      timeZone: tz,
      weekday: 'short',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    })
    formatters.set(tz, fmt)
  }
  const p = Object.fromEntries(fmt.formatToParts(at).map(x => [x.type, x.value]))
  return {
    day: GRID_WEEKDAYS.indexOf(p.weekday),
    hour: Number(p.hour),
    minute: Number(p.minute),
    date: `${p.year}-${p.month}-${p.day}`,
  }
}

/** Where the job's run this week (the job zone's Monday..Sunday holding `now`)
 *  falls in `renderTz`, found by scanning real instants around `now`. */
function realSlots(now: Date, jobTz: string, gridDay: number, hour: number, renderTz: string) {
  const today = wallClock(now, jobTz)
  const [y, m, d] = today.date.split('-').map(Number)
  const week = new Set(
    GRID_WEEKDAYS.map((_, i) => new Date(Date.UTC(y, m - 1, d - today.day + i)).toISOString().slice(0, 10)),
  )
  const found: { day: number; hour: number; minute: number }[] = []
  for (let ms = now.getTime() - 8 * DAY_MS; ms <= now.getTime() + 8 * DAY_MS; ms += STEP_MS) {
    const at = new Date(ms)
    const w = wallClock(at, jobTz)
    if (w.day === gridDay && w.hour === hour && w.minute === 0 && week.has(w.date)) {
      const r = wallClock(at, renderTz)
      found.push({ day: r.day, hour: r.hour, minute: r.minute })
    }
  }
  return found
}

afterEach(() => vi.useRealTimers())

describe('WeekGrid slots for a job in a zone 12 or more hours ahead of UTC', () => {
  it.each([
    // [label, now, job zone, cron weekday (0 = Sun), render zone]
    ['Auckland NZST, Mon 09:00 in UTC', '2026-07-15T12:00:00Z', 'Pacific/Auckland', 1, 'UTC'],
    ['Auckland NZST, Mon 09:00 in New York (EDT)', '2026-07-15T12:00:00Z', 'Pacific/Auckland', 1, 'America/New_York'],
    ['Auckland NZDT, Mon 09:00 in UTC', '2026-12-02T12:00:00Z', 'Pacific/Auckland', 1, 'UTC'],
    ['Auckland NZDT, Mon 09:00 in Melbourne (AEDT)', '2026-12-02T12:00:00Z', 'Pacific/Auckland', 1, 'Australia/Melbourne'],
    ['Auckland, Mon 09:00 before the 5 Apr change, in UTC', '2026-04-05T10:00:00Z', 'Pacific/Auckland', 1, 'UTC'],
    ['Auckland, Sun 09:00 after the 5 Apr change, in UTC', '2026-04-05T10:00:00Z', 'Pacific/Auckland', 0, 'UTC'],
    ['Fiji (+12), Wed 09:00 in UTC', '2026-07-15T12:00:00Z', 'Pacific/Fiji', 3, 'UTC'],
    ['Tonga (+13), Fri 09:00 in UTC', '2026-07-15T12:00:00Z', 'Pacific/Tongatapu', 5, 'UTC'],
    ['Samoa (+13), Mon 09:00 in UTC', '2026-07-15T12:00:00Z', 'Pacific/Apia', 1, 'UTC'],
    ['Kiritimati (+14), Mon 09:00 in UTC', '2026-07-15T12:00:00Z', 'Pacific/Kiritimati', 1, 'UTC'],
    // Zones the anchor already read back on the right day.
    ['Melbourne AEST (+10), Mon 09:00 in UTC', '2026-07-15T12:00:00Z', 'Australia/Melbourne', 1, 'UTC'],
    ['Tokyo (+9), Mon 09:00 in UTC', '2026-07-15T12:00:00Z', 'Asia/Tokyo', 1, 'UTC'],
  ])('%s', (_label, now, zone, cronDow, renderTz) => {
    vi.setSystemTime(new Date(now))
    const expected = realSlots(new Date(now), zone, (cronDow + 6) % 7, 9, renderTz)
    expect(expected).toHaveLength(1)
    const slots = parseCronSlots(job(`0 9 * * ${cronDow}`, zone), renderTz)
    expect(slots.map(s => ({ day: s.day, hour: s.hour, minute: s.minute }))).toEqual(expected)
  })

  it('convertCronTime names the real weekday for an Auckland Monday 09:00', () => {
    const now = new Date('2026-07-15T12:00:00Z')
    const [real] = realSlots(now, 'Pacific/Auckland', 0, 9, 'UTC')
    const out = convertCronTime(1, 9, 0, 'Pacific/Auckland', 'UTC', now)
    expect(out).toEqual({ dow: (real.day + 1) % 7, hour: real.hour, minute: real.minute })
  })
})
