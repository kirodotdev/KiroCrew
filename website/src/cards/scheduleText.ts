/**
 * A recurring schedule in words: the compact label (`fmtCron`) plus the
 * recurrence it leaves implicit.
 *
 * A bare clock reads as a single run, so neither a change card nor the
 * Schedule list shows one: both add the recurrence (`Every day`), and name the
 * interval, weekly, monthly and yearly shapes `fmtCron` declines or leaves
 * ambiguous. The card leads with the clock (`fmtCardCron`), the list with the
 * recurrence (`fmtListSchedule`); both come from one `cronWords`, and clock,
 * weekday and month words still come from `fmtCron`, so the surfaces cannot
 * drift apart. A shape none of them knows stays the raw expression, which is
 * exact.
 */
import { i18nT } from '../i18n/t'
import { fmtNumber } from '../i18n/format'
import { expandDow, fmtCron } from '../utils/cronUtils'

const SEP = ' · '
const PLAIN = /^\d{1,2}$/
const STEP = /^\*\/(\d{1,2})$/

type IntervalUnit = 'second' | 'minute' | 'hour' | 'day'

/** "Every 15 minutes" / "Every 2 hours", the unit's plural chosen by Intl. */
function fmtEvery(n: number, unit: IntervalUnit): string {
  if (n === 1 && unit !== 'second') {
    return unit === 'minute' ? i18nT('components.changeCards.cron_every_minute')
      : unit === 'hour' ? i18nT('components.changeCards.cron_every_hour')
      : i18nT('components.changeCards.cron_every_day')
  }
  return i18nT('components.changeCards.cron_every_interval', { interval: fmtNumber(n, { style: 'unit', unit, unitDisplay: 'long' }) })
}

/** An interval in seconds in the largest whole unit: 3600 is "Every hour",
 *  900 "Every 15 minutes", 90 "Every 90 seconds". */
function fmtEverySecs(secs: number): string {
  for (const [unit, size] of [['day', 86400], ['hour', 3600], ['minute', 60]] as const) {
    if (secs >= size && secs % size === 0) return fmtEvery(secs / size, unit)
  }
  return fmtEvery(secs, 'second')
}

/** A cron expression as its two parts: the clock it fires at (null for an
 *  interval, which has none) and how it repeats. Null when there is no honest
 *  wording, so the caller shows the raw expression, which is exact. */
function cronWords(expr: string): { clock: string | null; recurrence: string } | null {
  const raw = expr.trim()
  const p = raw.split(/\s+/)
  if (p.length !== 5) return null
  const [min, hr, dom, month, dow] = p
  const everyDate = dom === '*' && month === '*' && dow === '*'
  const interval = (n: number, unit: IntervalUnit) => ({ clock: null, recurrence: fmtEvery(n, unit) })

  // Interval shapes have no clock for `fmtCron` to print. A step is an even
  // interval only when it divides the hour (or the day): cron restarts the
  // count each hour and each day, so `*/45` fires at :00 and :45 and
  // `0 */23` at 00:00 and 23:00. Those are not "every 45 minutes" and
  // "every 23 hours", so they keep the raw expression.
  if (everyDate && hr === '*') {
    if (min === '*') return interval(1, 'minute')
    const step = STEP.exec(min)
    if (step && +step[1] >= 1 && 60 % +step[1] === 0) return interval(+step[1], 'minute')
    if (min === '0') return interval(1, 'hour')
    return null
  }
  if (everyDate && min === '0') {
    const step = STEP.exec(hr)
    if (step && +step[1] >= 1 && 24 % +step[1] === 0) return interval(+step[1], 'hour')
  }

  // A bare day-of-month repeats monthly; `fmtCron` declines it for lack of a
  // translatable "day N", which the card has.
  if (dow === '*' && month === '*' && PLAIN.test(dom) && +dom >= 1 && +dom <= 31) {
    const clock = fmtCron(`${min} ${hr} * * *`)
    if (clock === `${min} ${hr} * * *`) return null
    return { clock, recurrence: i18nT('components.changeCards.cron_monthly_on', { day: fmtNumber(+dom, { useGrouping: false }) }) }
  }

  const label = fmtCron(raw)
  if (label === raw) return null
  const cut = label.indexOf(SEP)
  const clock = cut < 0 ? label : label.slice(0, cut)
  const qualifier = cut < 0 ? '' : label.slice(cut + SEP.length)
  // No qualifier: the expression restricts no day, so it runs daily.
  if (!qualifier) return { clock, recurrence: i18nT('components.changeCards.cron_every_day') }
  if (dow !== '*') {
    // One weekday alone ("Mon") reads like a single date; a set of them
    // ("Mon-Fri", "Mon,Wed,Fri") already reads as repeating.
    return {
      clock,
      recurrence: expandDow(dow).length === 1 ? i18nT('components.changeCards.cron_weekly_on', { days: qualifier }) : qualifier,
    }
  }
  // A month (with or without its day) is every year, not one date.
  const yearly = dom === '*'
    ? i18nT('components.changeCards.cron_every_day_in', { month: qualifier })
    : i18nT('components.changeCards.cron_yearly_on', { date: qualifier })
  return { clock, recurrence: yearly }
}

export function fmtCardCron(expr: string): string {
  const words = cronWords(expr)
  if (!words) return expr.trim().split(/\s+/).length !== 5 ? fmtCron(expr) : expr.trim()
  return words.clock === null ? words.recurrence : `${words.clock}${SEP}${words.recurrence}`
}

/** A job's schedule for the Schedule list, repeat first: "Every hour",
 *  "Mon-Fri · 9:00 AM", "Monthly on day 1 · 10:00 AM". A list of jobs is
 *  scanned for how often each runs, so that leads; a card states one proposal
 *  and leads with its time (`fmtCardCron`). A shape with no wording keeps the
 *  raw cron expression, and a one-shot keeps the backend's own string. */
export function fmtListSchedule(job: { cron_expr?: string | null; every_secs?: number | null; schedule?: string }): string {
  if (job.cron_expr) {
    const words = cronWords(job.cron_expr)
    if (!words) return fmtCron(job.cron_expr)
    return words.clock === null ? words.recurrence : `${words.recurrence}${SEP}${words.clock}`
  }
  if (job.every_secs && job.every_secs > 0) return fmtEverySecs(job.every_secs)
  return job.schedule || ''
}
