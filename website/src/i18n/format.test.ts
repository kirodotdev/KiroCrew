/**
 * Behaviour tests for the locale-aware formatting seam.
 *
 * ## Two kinds of assertion here, on purpose
 *
 * **Derived** assertions compute the expected string from the same `Intl` the
 * module uses. They prove *wiring* — that the formatter ran with the app's
 * language rather than the host's — and they degrade to a vacuous pass on a
 * small-icu Node instead of hard-failing, which is the precedent
 * `formatter.test.ts` sets and the reason it is safe to assert cross-locale at
 * all. Official Node 20+ builds are full-icu (verified `icu_small=false`), so in
 * CI these are real comparisons.
 *
 * **Golden** assertions hardcode a literal, and are used only where the phase's
 * own acceptance gate names an exact string ("a zh-CN UI renders 2026年7月30日")
 * or where an English output must be pinned because ~4000 existing assertions
 * depend on it. Each one is marked.
 *
 * ## Timezone
 *
 * The vitest setup pins no `TZ`, so every date assertion passes an explicit
 * `timeZone`. Without that these tests pass in UTC CI and fail on a developer
 * machine in Asia/Shanghai — a class of flake this file must not introduce.
 *
 * ## Language restoration
 *
 * i18next is a module-level singleton shared by the whole suite, so a file that
 * switches language must switch back or it silently breaks every later file.
 * Same `afterEach` discipline as `formatter.test.ts`.
 */

import { describe, it, expect, afterEach } from 'vitest'

// `./all` for the non-English catalogs: `./index` registers English only, and
// `activeLocale()` reads i18next's RESOLVED language — an unregistered language
// resolves to `en`, so every locale case below would format in English.
import { i18next } from './all'
import { SUPPORTED_LANGUAGES } from './languages'
import {
  activeLocale,
  collator,
  compactPluralCount,
  compareText,
  fmtBytes,
  fmtCompact,
  fmtCurrency,
  fmtDate,
  fmtDateFields,
  fmtDateTime,
  fmtDateNumeric,
  fmtDateTimeNumeric,
  fmtTimeNumeric,
  fmtDuration,
  fmtElapsed,
  fmtLanguageName,
  fmtList,
  fmtNumber,
  fmtPercent,
  fmtPercentFloor,
  fmtRelative,
  fmtTime,
  fmtUnit,
  fmtWeekday,
  toDate,
  __resetFormatterCache,
} from './format'

/** 2026-07-30T15:04:05Z — a Thursday, mid-afternoon UTC. */
const INSTANT = new Date('2026-07-30T15:04:05Z')
const UTC = { timeZone: 'UTC' } as const

async function withLanguage(code: string, run: () => void | Promise<void>): Promise<void> {
  await i18next.changeLanguage(code)
  await run()
}

afterEach(async () => {
  await i18next.changeLanguage('en')
  __resetFormatterCache()
})

describe('activeLocale', () => {
  it('follows the app language, not the host', async () => {
    await withLanguage('zh-CN', () => {
      expect(activeLocale()).toBe('zh-CN')
    })
  })

  it('reports the RESOLVED language when an unsupported tag is requested', async () => {
    // `zz` is not in supportedLngs, so i18next falls back. Formatting must
    // follow the language actually in use, not the rejected request.
    await withLanguage('zz', () => {
      expect(activeLocale()).toBe('en')
    })
  })
})

describe('toDate', () => {
  it('accepts ISO strings, epoch seconds, epoch milliseconds and Date', () => {
    const ms = INSTANT.getTime()
    expect(toDate(INSTANT)?.getTime()).toBe(ms)
    expect(toDate('2026-07-30T15:04:05Z')?.getTime()).toBe(ms)
    expect(toDate(ms)?.getTime()).toBe(ms)
    expect(toDate(Math.floor(ms / 1000))?.getTime()).toBe(ms)
  })

  it('rejects the values that previously rendered as garbage ages', () => {
    // ts=0 rendered as ~20602d; NaN/undefined rendered "Invalid Date".
    for (const bad of [0, -1, NaN, Infinity, null, undefined, '', 'not a date']) {
      expect(toDate(bad as never)).toBeNull()
    }
  })
})

describe('fmtNumber', () => {
  it('groups per the active language', async () => {
    // Golden (en): the app's baseline rendering.
    expect(fmtNumber(1234567.891)).toBe('1,234,567.891')

    // Derived: de inverts separators, hi uses Indian grouping, bn uses Bengali
    // digits. Deriving keeps this honest on a small-icu runtime.
    for (const lng of ['de', 'hi', 'bn', 'ru']) {
      await withLanguage(lng, () => {
        expect(fmtNumber(1234567.891)).toBe(new Intl.NumberFormat(lng).format(1234567.891))
      })
    }
  })

  it('renders a non-finite input as an em dash rather than NaN', () => {
    expect(fmtNumber(NaN)).toBe('—')
    expect(fmtNumber(Infinity)).toBe('—')
  })
})

describe('fmtPercent', () => {
  it('takes a ratio and lets the locale place the sign', async () => {
    expect(fmtPercent(0.4567)).toBe('46%') // golden (en)
    await withLanguage('de', () => {
      // de separates the % with a non-breaking space; derived so the exact
      // space codepoint comes from CLDR rather than being guessed here.
      expect(fmtPercent(0.4567)).toBe(
        new Intl.NumberFormat('de', { style: 'percent', maximumFractionDigits: 0 }).format(0.4567),
      )
    })
  })
})

describe('fmtPercentFloor', () => {
  it('cuts down to a tenth without float noise pulling an exact tenth under', () => {
    expect(fmtPercentFloor(0.9996)).toBe('99.9%')
    expect(fmtPercentFloor(0.8996)).toBe('89.9%')
    // 167 / 1000 is 0.16699999… as a double; a bare trunc prints 16.6%.
    expect(fmtPercentFloor(167 / 1000 * 100 / 100)).toBe('16.7%')
    for (let used = 0; used <= 10_000; used++) {
      const exact = new Intl.NumberFormat('en', { style: 'percent', maximumFractionDigits: 1 })
        .format(Math.floor(used * 1000 / 10_000) / 1000)
      expect(fmtPercentFloor(used / 10_000 * 100 / 100)).toBe(exact)
    }
    expect(fmtPercentFloor(NaN)).toBe('—')
  })
})

describe('fmtCurrency', () => {
  it('places the symbol per locale', async () => {
    expect(fmtCurrency(12.5)).toBe('$12.50') // golden (en)
    await withLanguage('de', () => {
      expect(fmtCurrency(12.5)).toBe(
        new Intl.NumberFormat('de', { style: 'currency', currency: 'USD' }).format(12.5),
      )
    })
  })
})

describe('fmtUnit', () => {
  it('formats durations and sizes without Intl.DurationFormat', () => {
    // DurationFormat may or may not exist depending on the Node version;
    // fmtUnit uses NumberFormat's `unit` style regardless, so the golden
    // outputs must hold either way.
    expect(fmtUnit(1.5, 'second', { maximumFractionDigits: 1 })).toBe('1.5s') // golden (en)
    expect(fmtUnit(90, 'minute')).toBe('90m') // golden (en)
    expect(fmtUnit(512, 'megabyte')).toBe('512MB') // golden (en)
  })

  it('translates the unit itself', async () => {
    await withLanguage('de', () => {
      // Byte-identical to Intl except for one documented deviation: a plain
      // U+0020 inside the quantity is promoted to U+00A0 so a line can never
      // break between the number and its unit. Which unit name and which
      // separator STYLE still come entirely from CLDR — nothing is hardcoded,
      // which is what this test exists to protect.
      expect(fmtUnit(90, 'minute')).toBe(
        new Intl.NumberFormat('de', { style: 'unit', unit: 'minute', unitDisplay: 'narrow' })
          .format(90).replace(/ /g, '\u00A0'),
      )
    })
  })

  it('spaces a zh-CN digit from its Han unit in the sentence forms (#52750)', async () => {
    // Golden (zh-CN): CLDR writes `6小时`; the zh-CN style guide wants one space
    // between a digit and a Chinese character, as zh-TW and ja already have.
    await withLanguage('zh-CN', () => {
      expect(fmtUnit(6, 'hour', { unitDisplay: 'short' })).toBe('6\u00A0小时')
      expect(fmtUnit(30, 'minute', { unitDisplay: 'long' })).toBe('30\u00A0分钟')
      expect(fmtUnit(1280, 'day', { unitDisplay: 'short' })).toBe('1,280\u00A0天')
      // The narrow form is CLDR's own: fmtDuration's compound `6分钟38秒` rests on it.
      expect(fmtUnit(6, 'hour')).toBe(
        new Intl.NumberFormat('zh-CN', { style: 'unit', unit: 'hour', unitDisplay: 'narrow' }).format(6),
      )
    })
  })

  it('keeps the zh-CN catalog line that takes a sentence-width duration spaced on the left', async () => {
    // The one zh-CN line that welded a Chinese character to the duration it is
    // filled with (`超过{{duration}}`) would read `超过15 秒钟` once the quantity
    // is spaced inside, so the line itself carries the space.
    await withLanguage('zh-CN', () => {
      expect(i18next.t('pages.settings.notificationsPanel.notify_min_turn_longer_than', {
        duration: fmtUnit(15, 'second', { unitDisplay: 'long' }),
      })).toBe('超过 15\u00A0秒钟')
    })
  })

  it('leaves locales whose sentence forms are already spaced unchanged', async () => {
    for (const lng of ['ja', 'ko', 'de']) {
      await withLanguage(lng, () => {
        expect(fmtUnit(6, 'hour', { unitDisplay: 'short' })).toBe(
          new Intl.NumberFormat(lng, { style: 'unit', unit: 'hour', unitDisplay: 'short' })
            .format(6).replace(/ /g, '\u00A0'),
        )
      })
    }
  })
})

describe('fmtDate / fmtTime / fmtDateTime / the numeric widths', () => {
  it('renders the phase gate\'s named example for zh-CN', async () => {
    // Golden — the exact literal a zh-CN UI on an en-US browser must render:
    // "2026年7月30日".
    await withLanguage('zh-CN', () => {
      expect(fmtDate(INSTANT, UTC)).toBe('2026年7月30日')
    })
  })

  it('renders the English baseline', () => {
    expect(fmtDate(INSTANT, UTC)).toBe('Jul 30, 2026') // golden (en)
    expect(fmtTime(INSTANT, UTC)).toBe('3:04 PM') // golden (en)
  })

  it('switches 12h/24h per locale rather than per browser', async () => {
    // The defect being fixed: a Chinese UI on an en-US host showed "3:04 PM".
    await withLanguage('zh-CN', () => {
      expect(fmtTime(INSTANT, UTC)).toBe(
        new Intl.DateTimeFormat('zh-CN', { timeStyle: 'short', timeZone: 'UTC' }).format(INSTANT),
      )
    })
  })

  it('combines date and time', () => {
    expect(fmtDateTime(INSTANT, UTC)).toContain('Jul 30, 2026')
    expect(fmtDateTime(INSTANT, UTC)).toContain('3:04')
  })

  it('reproduces every bare toLocale* default byte for byte, in every shipped locale', async () => {
    // The contract these three helpers hold: a call site that passes NO options
    // renders the locale's own all-numeric width, seconds included. These helpers
    // are that width, so using `fmtDateTimeNumeric(d)` in place of
    // `d.toLocaleString()` changes WHICH locale is read and nothing else —
    // English output is unchanged.
    //
    // Asserted against the platform call itself rather than a golden literal, so
    // a CLDR data change moves both sides together instead of turning this red.
    for (const code of SUPPORTED_LANGUAGES.filter(l => !l.devOnly).map(l => l.code)) {
      await withLanguage(code, () => {
        const tag = activeLocale()
        expect(fmtDateNumeric(INSTANT), `${code} date`)
          .toBe(INSTANT.toLocaleDateString(tag, UTC))
        expect(fmtTimeNumeric(INSTANT), `${code} time`)
          .toBe(INSTANT.toLocaleTimeString(tag, UTC))
        expect(fmtDateTimeNumeric(INSTANT), `${code} date+time`)
          .toBe(INSTANT.toLocaleString(tag, UTC))
      })
      __resetFormatterCache()
    }
  })

  it('keeps the second that the numeric widths carry and the style presets drop', () => {
    // `fmtTime`/`fmtDateTime` use `timeStyle: 'short'`, which has no second. Log
    // rows, cron execution lists and the next-run tooltip use the second to tell
    // two runs apart, so they use the numeric helpers rather than the presets.
    expect(fmtTimeNumeric(INSTANT)).toMatch(/:05/)
    expect(fmtDateTimeNumeric(INSTANT)).toMatch(/:05/)
    expect(fmtTime(INSTANT, UTC)).not.toMatch(/:05/)
    expect(fmtDateTime(INSTANT, UTC)).not.toMatch(/:05/)
  })

  it('renders a missing value as an em dash in the numeric widths too', () => {
    expect(fmtDateNumeric(null)).toBe('—')
    expect(fmtTimeNumeric(undefined)).toBe('—')
    expect(fmtDateTimeNumeric('')).toBe('—')
  })

  it('renders a missing date as an em dash', () => {
    expect(fmtDate(null)).toBe('—')
    expect(fmtTime(undefined)).toBe('—')
  })

  it('builds a time from explicit components without hitting the style conflict', () => {
    // Regression: `fmtTime(d, { hour, minute })` threw TypeError, because
    // `fmtTime` injects `timeStyle` and ECMA-402 CreateDateTimeFormat step 37
    // forbids combining a style with a component. The option types now make that
    // spelling a compile error; this asserts the correct entry point works at
    // runtime.
    expect(fmtDateFields(INSTANT, { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' }))
      .toMatch(/15|3/)
    expect(() =>
      fmtDateFields(INSTANT, { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' }),
    ).not.toThrow()
  })

  it('proves the conflict this split avoids is real', () => {
    // The raw Intl call that merging the two option types would produce. If a
    // future refactor merges them back together, this documents what breaks.
    expect(() =>
      new Intl.DateTimeFormat('en', { timeStyle: 'short', hour: '2-digit' }).format(INSTANT),
    ).toThrow(TypeError)
  })
})

describe('fmtWeekday', () => {
  it('maps ISO 1..7 onto Monday..Sunday', () => {
    // Golden (en). The index is the cron contract; only the label is localized.
    expect([1, 2, 3, 4, 5, 6, 7].map((d) => fmtWeekday(d))).toEqual([
      'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun',
    ])
  })

  it('keeps the index → weekday mapping stable regardless of language', async () => {
    await withLanguage('de', () => {
      expect(fmtWeekday(1)).toBe(
        new Intl.DateTimeFormat('de', { weekday: 'short', timeZone: 'UTC' })
          .format(new Date(Date.UTC(2024, 0, 1))),
      )
    })
  })

  it('supports long and narrow styles', () => {
    expect(fmtWeekday(1, 'long')).toBe('Monday')
    expect(fmtWeekday(1, 'narrow')).toBe('M')
  })

  it('rejects an out-of-range index instead of inventing a day', () => {
    expect(fmtWeekday(0)).toBe('—')
    expect(fmtWeekday(8)).toBe('—')
  })
})

describe('fmtRelative', () => {
  const now = INSTANT.getTime()
  const at = (secondsAgo: number) => new Date(now - secondsAgo * 1000)

  it('preserves the compact English output the app already rendered', () => {
    // Golden (en) — these four are byte-identical to the hand-rolled ladder
    // that this replaces, which is what keeps the migration reviewable.
    expect(fmtRelative(at(45), { now })).toBe('45s ago')
    expect(fmtRelative(at(120), { now })).toBe('2m ago')
    expect(fmtRelative(at(7200), { now })).toBe('2h ago')
    expect(fmtRelative(at(5 * 86400), { now })).toBe('5d ago')
  })

  it('applies the two reviewed English deltas', () => {
    // Documented in format.ts: CLDR words these idiomatically instead of
    // mechanically, which is the reason to use the platform at all.
    expect(fmtRelative(at(0), { now })).toBe('now')
    expect(fmtRelative(at(86400), { now })).toBe('yesterday')
  })

  it('words the same instant idiomatically per language', async () => {
    // Derived. zh says 昨天, de vorgestern for two days — output CLDR produces
    // and a template-literal ladder structurally cannot.
    for (const lng of ['zh-CN', 'de', 'ru', 'bn']) {
      await withLanguage(lng, () => {
        const rtf = new Intl.RelativeTimeFormat(lng, { numeric: 'auto', style: 'narrow' })
        expect(fmtRelative(at(86400), { now })).toBe(rtf.format(-1, 'day'))
        expect(fmtRelative(at(120), { now })).toBe(rtf.format(-2, 'minute'))
      })
    }
  })

  it('truncates toward zero so an age never rounds into the future', () => {
    // 119s elapsed is "1m ago"; rounding would claim 2m had passed.
    expect(fmtRelative(at(119), { now })).toBe('1m ago')
  })

  it('formats a future timestamp forwards instead of clamping it', () => {
    // Clock skew should be visible, not laundered into "now".
    expect(fmtRelative(new Date(now + 300_000), { now })).toBe('in 5m')
  })

  it('keeps the number when asked, so a countdown never reads "tomorrow"', () => {
    const in47h = new Date(now + 47 * 3600 * 1000)
    expect(fmtRelative(in47h, { now })).toBe('tomorrow')
    expect(fmtRelative(in47h, { now, numeric: 'always' })).toBe('in 1d')
    expect(fmtRelative(at(86400), { now, numeric: 'always' })).toBe('1d ago')
  })

  it('renders a missing timestamp as an em dash', () => {
    expect(fmtRelative(null)).toBe('—')
    expect(fmtRelative(0)).toBe('—')
  })

  it('pins the unit when asked, so a zero calendar-day delta reads "today"', async () => {
    // Regression: a caller that has already reduced its input to whole calendar
    // days got "now" for anything earlier the same day, because a zero delta
    // means "under one second" to the auto unit picker. Issue Radar's
    // `relativeDate` is that caller.
    expect(fmtRelative(INSTANT, { now, unit: 'day', style: 'long' })).toBe('today')
    expect(fmtRelative(at(86400), { now, unit: 'day', style: 'long' })).toBe('yesterday')
    expect(fmtRelative(at(5 * 86400), { now, unit: 'day', style: 'long' })).toBe('5 days ago')

    await withLanguage('zh-CN', () => {
      const rtf = new Intl.RelativeTimeFormat('zh-CN', { numeric: 'auto', style: 'long' })
      expect(fmtRelative(INSTANT, { now, unit: 'day', style: 'long' })).toBe(rtf.format(0, 'day'))
    })
  })
})

describe('fmtDuration', () => {
  it('preserves the compact English compound the app already rendered', () => {
    // Golden (en). These match the compact compounds the app renders —
    // `${m}m ${s}s` (useUptime), `${h}h ${m}m` (InstanceTabBar).
    expect(fmtDuration([[6, 'minute'], [38, 'second']])).toBe('6m 38s')
    expect(fmtDuration([[1, 'hour'], [2, 'minute'], [3, 'second']])).toBe('1h 2m 3s')
    expect(fmtDuration([[2, 'hour'], [15, 'minute']])).toBe('2h 15m')
  })

  it('joins with ListFormat, not a literal space', async () => {
    // The reason this matters: zh joins unit lists with NOTHING, so a hardcoded
    // space would leave a stray gap in `6分钟38秒`.
    await withLanguage('zh-CN', () => {
      expect(fmtDuration([[6, 'minute'], [38, 'second']])).toBe(
        new Intl.ListFormat('zh-CN', { type: 'unit', style: 'narrow' }).format([
          new Intl.NumberFormat('zh-CN', { style: 'unit', unit: 'minute', unitDisplay: 'narrow' }).format(6),
          new Intl.NumberFormat('zh-CN', { style: 'unit', unit: 'second', unitDisplay: 'narrow' }).format(38),
        ]),
      )
      expect(fmtDuration([[6, 'minute'], [38, 'second']])).not.toContain(' ')
    })
  })

  it('spaces the joint of a zh-CN sentence-width compound like its parts (#52750)', async () => {
    // Golden (zh-CN): ListFormat joins zh parts with nothing, so after fmtUnit
    // spaced each part the next digit sat welded to the previous unit
    // (`6 小时15 分钟`). The joint is a plain space; the inner gap stays U+00A0.
    await withLanguage('zh-CN', () => {
      expect(fmtDuration([[6, 'hour'], [15, 'minute']], { unitDisplay: 'short' })).toBe('6\u00A0小时 15\u00A0分钟')
      expect(fmtDuration([[1, 'hour'], [30, 'minute']], { unitDisplay: 'long' })).toBe('1\u00A0小时 30\u00A0分钟')
      expect(fmtDuration([[0, 'hour'], [30, 'minute']], { unitDisplay: 'short', dropZero: true })).toBe('30\u00A0分钟')
    })
  })

  it('leaves a ja sentence-width compound as CLDR joins it', async () => {
    // ja's style guide has no digit-to-kanji spacing rule, so its joint is not touched.
    await withLanguage('ja', () => {
      const part = (value: number, unit: 'hour' | 'minute') =>
        new Intl.NumberFormat('ja', { style: 'unit', unit, unitDisplay: 'short' }).format(value).replace(/ /g, '\u00A0')
      expect(fmtDuration([[6, 'hour'], [15, 'minute']], { unitDisplay: 'short' })).toBe(
        new Intl.ListFormat('ja', { type: 'unit', style: 'narrow' }).format([part(6, 'hour'), part(15, 'minute')]),
      )
    })
  })

  it('renders zero parts by default, because callers depend on it', () => {
    // `fmtTurnElapsed` rounds to whole seconds BEFORE splitting precisely so
    // 119.6s reads `2m 0s` and never the invalid `1m 60s`. Dropping the zero by
    // default would silently undo that fix, which is why it is opt-in.
    expect(fmtDuration([[2, 'minute'], [0, 'second']])).toBe('2m 0s')
    expect(fmtDuration([[0, 'minute'], [38, 'second']])).toBe('0m 38s')
  })

  it('drops zero parts on request, for callers that used to branch', () => {
    expect(fmtDuration([[0, 'hour'], [15, 'minute']], { dropZero: true })).toBe('15m')
  })

  it('keeps a unit when every part is zero, rather than rendering empty', () => {
    // `0s` is a real reading; '' would silently blank the surface.
    expect(fmtDuration([[0, 'minute'], [0, 'second']], { dropZero: true })).toBe('0s')
  })

  it('renders an em dash when no part is finite', () => {
    expect(fmtDuration([[NaN, 'second']])).toBe('—')
    expect(fmtDuration([])).toBe('—')
  })
})

describe('fmtElapsed', () => {
  it('shows a tenth under ten seconds and drops it above', () => {
    // Golden (en). The bands exist because useful precision changes with
    // magnitude: a tenth matters on a 4-second step and is noise on a 37-second
    // one.
    expect(fmtElapsed(4_200)).toBe('4.2s')
    expect(fmtElapsed(9_900)).toBe('9.9s')
    expect(fmtElapsed(37_400)).toBe('37s')
  })

  it('never prints a band\'s own ceiling', () => {
    // #24758. Each band used to be chosen by the raw value and then printed
    // rounded, so a span just under a ceiling rendered AS that ceiling: `60s`
    // inside the sub-minute band, `10.0s` inside the tenths band. Both are a
    // unit the band it came from cannot express.
    expect(fmtElapsed(59_500)).toBe('1m 0s')
    expect(fmtElapsed(59_600)).toBe('1m 0s') // the issue's own repro
    expect(fmtElapsed(59_990)).toBe('1m 0s')
    expect(fmtElapsed(9_950)).toBe('10s')
    expect(fmtElapsed(9_960)).toBe('10s') // the issue's own repro
    expect(fmtElapsed(9_990)).toBe('10s')
  })

  it('leaves a span just below each ceiling in its own band', () => {
    // The other half of the fix: rounding to the displayed precision must move
    // only the values that would have printed the ceiling, not the band edge.
    expect(fmtElapsed(59_490)).toBe('59s')
    expect(fmtElapsed(9_940)).toBe('9.9s')
  })

  it('rolls a whole-second counter over the minute too', () => {
    // `wholeSeconds` skips the tenths band, so the minute test is the only one
    // left to get wrong.
    expect(fmtElapsed(59_990, { wholeSeconds: true })).toBe('1m 0s')
    expect(fmtElapsed(59_490, { wholeSeconds: true })).toBe('59s')
  })

  it('rounds the tenth up at the midpoint', () => {
    // 4.25s has no exact tenth, and Intl rounds half away from zero. Pinned
    // because a reader comparing two adjacent rows should know the last digit
    // can move by one rather than truncating.
    expect(fmtElapsed(4_250)).toBe('4.3s')
  })

  it('keeps a trailing zero under ten seconds, so the width does not jump', () => {
    expect(fmtElapsed(3_000)).toBe('3.0s')
    expect(fmtElapsed(0)).toBe('0.0s')
  })

  it('rounds to whole seconds before splitting, so 119.6s is never 1m 60s', () => {
    // The invalid form is reachable by flooring minutes before rounding the
    // remainder, which is the bug this ordering exists to prevent.
    expect(fmtElapsed(119_600)).toBe('2m 0s')
    expect(fmtElapsed(398_000)).toBe('6m 38s')
  })

  it('keeps the seconds place above a minute rather than collapsing to 2m', () => {
    // A series must step 2m 1s -> 2m 0s -> 59s. A bare `2m` for one tick reads
    // as a different magnitude.
    expect(fmtElapsed(121_000)).toBe('2m 1s')
    expect(fmtElapsed(59_000)).toBe('59s')
  })

  it('adds an hours band past an hour, so a long run never reads 67m 11s', () => {
    // #19930: a subagent run of 4031s read `4031s` on the chip and `67m 11s`
    // in the sidebar. The boundary steps 59m 59s -> 1h 0m 0s.
    expect(fmtElapsed(4_031_000)).toBe('1h 7m 11s')
    expect(fmtElapsed(3_599_000)).toBe('59m 59s')
    expect(fmtElapsed(3_600_000)).toBe('1h 0m 0s')
    expect(fmtElapsed(3_599_600)).toBe('1h 0m 0s')
  })

  it('drops the tenths band for a whole-second live counter', () => {
    // A 1 Hz counter's input is already whole seconds; `4.0s` there is noise.
    expect(fmtElapsed(4_000, { wholeSeconds: true })).toBe('4s')
    expect(fmtElapsed(0, { wholeSeconds: true })).toBe('0s')
    expect(fmtElapsed(37_000, { wholeSeconds: true })).toBe('37s')
    expect(fmtElapsed(4_031_000, { wholeSeconds: true })).toBe('1h 7m 11s')
  })

  it('formats in the app language, not the host default', async () => {
    // Derived, not golden: proves the wiring rather than pinning a zh literal.
    // zh joins unit lists with nothing, so a hardcoded space would leave a gap.
    await withLanguage('zh-CN', () => {
      expect(fmtElapsed(398_000)).toBe(
        new Intl.ListFormat('zh-CN', { type: 'unit', style: 'narrow' }).format([
          new Intl.NumberFormat('zh-CN', { style: 'unit', unit: 'minute', unitDisplay: 'narrow' }).format(6),
          new Intl.NumberFormat('zh-CN', { style: 'unit', unit: 'second', unitDisplay: 'narrow' }).format(38),
        ]),
      )
    })
  })

  it('renders an em dash for a span that cannot be measured', () => {
    // Same sentinel fmtDuration uses, so a caller can hand over an unmeasurable
    // span without branching.
    expect(fmtElapsed(NaN)).toBe('—')
    expect(fmtElapsed(Infinity)).toBe('—')
  })
})

describe('fmtCompact', () => {
  it('abbreviates per the language, not with a hardcoded K', async () => {
    expect(fmtCompact(1234)).toBe('1.2K') // golden (en)
    expect(fmtCompact(999)).toBe('999')

    // zh abbreviates on 万 (10^4), so 15300 is 1.5万 and 1234 does not
    // abbreviate at all — a `K` suffix is an English fact, not a numeric one.
    await withLanguage('zh-CN', () => {
      expect(fmtCompact(15300)).toBe(
        new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 }).format(15300),
      )
    })
  })
})

describe('compactPluralCount', () => {
  it('is the quantity fmtCompact shows, so a plural form agrees with the screen', async () => {
    expect(compactPluralCount(999)).toBe(999)
    expect(compactPluralCount(1001)).toBe(1000)
    expect(compactPluralCount(1234)).toBe(1200)
    expect(compactPluralCount(2_400_000)).toBe(2_400_000)
    await withLanguage('ru', () => {
      // 1001 alone selects `one`; shown as `1 тыс.` it must select `many`.
      const rules = new Intl.PluralRules('ru')
      expect(rules.select(1001)).toBe('one')
      expect(rules.select(compactPluralCount(1001))).toBe('many')
      expect(rules.select(compactPluralCount(21_001))).toBe('many')
      expect(rules.select(compactPluralCount(1_000_001))).toBe('many')
    })
    await withLanguage('zh-CN', () => {
      expect(compactPluralCount(15_300)).toBe(15_000)
    })
    await withLanguage('bn', () => {
      expect(compactPluralCount(1_234_567)).toBe(1_230_000)
    })
  })
})

describe('fmtBytes', () => {
  it('formats each magnitude with one shared implementation', () => {
    // Golden (en). `kB` is the SI spelling CLDR uses.
    expect(fmtBytes(512)).toBe('512B')
    expect(fmtBytes(1500)).toBe('1.5kB')
    expect(fmtBytes(2_400_000)).toBe('2.4MB')
    expect(fmtBytes(3_100_000_000)).toBe('3.1GB')
  })

  it('divides by 1000 so the SI unit label is honest', () => {
    // `kB` is the DECIMAL SI unit, so dividing by 1000 keeps the label honest —
    // 1000 bytes is `1kB`, not 1024. Intl offers no binary (kibibyte) unit, so
    // the divisor is 1000.
    expect(fmtBytes(1000)).toBe('1kB')
  })

  it('never prints a band\'s own ceiling', () => {
    // Same class as #24758's `60s`: the band was chosen by the raw count and
    // then printed to one decimal, so a size just under the next unit rendered
    // as `1,000kB` — a quantity the kilobyte band cannot mean.
    expect(fmtBytes(999_950)).toBe('1MB')
    expect(fmtBytes(999_950_000)).toBe('1GB')
    expect(fmtBytes(999_950_000_000)).toBe('1TB')
    // The byte band prints no decimal at all, so its ceiling needs a fraction.
    expect(fmtBytes(999.6)).toBe('1kB')
  })

  it('leaves a size just below each ceiling in its own band', () => {
    expect(fmtBytes(999_940)).toBe('999.9kB')
    expect(fmtBytes(999_940_000)).toBe('999.9MB')
    expect(fmtBytes(999)).toBe('999B')
  })

  it('still honours a caller-supplied precision', () => {
    // The band test reads `maximumFractionDigits`, so an override must move the
    // ceiling with it rather than being ignored or double-rounded.
    expect(fmtBytes(999_500, { maximumFractionDigits: 0 })).toBe('1MB')
    expect(fmtBytes(999_400, { maximumFractionDigits: 0 })).toBe('999kB')
    expect(fmtBytes(999_994, { maximumFractionDigits: 2 })).toBe('999.99kB')
  })

  it('localizes the unit and the separator', async () => {
    await withLanguage('ru', () => {
      // ru's separator is CLDR's, not ours. The one deviation is that a plain
      // U+0020 is promoted to U+00A0 — see `fmtUnit`. ru already uses U+00A0
      // here, so this locale is unchanged by that; the normalization is applied
      // to both sides so the test states the rule rather than the locale's luck.
      expect(fmtBytes(1500)).toBe(
        new Intl.NumberFormat('ru', {
          style: 'unit', unit: 'kilobyte', unitDisplay: 'narrow', maximumFractionDigits: 1,
        }).format(1.5).replace(/ /g, '\u00A0'),
      )
    })
  })

  it('renders a non-finite size as an em dash', () => {
    expect(fmtBytes(NaN)).toBe('—')
  })
})

describe('fmtList', () => {
  it('uses the language\'s own separator and conjunction', async () => {
    expect(fmtList(['A', 'B', 'C'])).toBe('A, B, and C') // golden (en)

    // Golden (zh-CN): the ideographic comma is the specific defect a
    // `join(', ')` plus a translated " and " cannot express.
    await withLanguage('zh-CN', () => {
      expect(fmtList(['A', 'B', 'C'])).toBe('A、B和C')
    })
  })

  it('supports disjunction', () => {
    expect(fmtList(['A', 'B'], { type: 'disjunction' })).toBe('A or B')
  })

  it('drops empty entries so a filtered array cannot leave a dangling separator', () => {
    expect(fmtList(['A', '', 'B'])).toBe('A and B')
  })
})

describe('collator / compareText', () => {
  it('sorts digits naturally instead of by byte', () => {
    // The defect: byte order puts reviewer-10 before reviewer-2.
    expect(['reviewer-10', 'reviewer-2'].sort(compareText)).toEqual(['reviewer-2', 'reviewer-10'])
  })

  it('ignores case so one list has one ordering', () => {
    expect(compareText('apple', 'Apple')).toBe(0)
  })

  it('sorts per the active language', async () => {
    // Derived: de and sv disagree about ä; asserting against the language's own
    // collator proves the app language reached Intl.
    await withLanguage('de', () => {
      const words = ['zeta', 'ärger', 'apfel']
      expect([...words].sort(compareText)).toEqual(
        [...words].sort(new Intl.Collator('de', { numeric: true, sensitivity: 'base' }).compare),
      )
    })
  })

  it('exposes the raw collator for callers needing other options', () => {
    expect(collator({ sensitivity: 'variant' }).compare('apple', 'Apple')).not.toBe(0)
  })
})

describe('fmtLanguageName', () => {
  it('names a language in the active language', async () => {
    expect(fmtLanguageName('vi')).toBe(
      new Intl.DisplayNames('en', { type: 'language' }).of('vi'),
    )
    await withLanguage('de', () => {
      // Derived from the language's own Intl data, so ICU updates cannot break it.
      expect(fmtLanguageName('vi')).toBe(new Intl.DisplayNames('de', { type: 'language' }).of('vi'))
      expect(fmtLanguageName('vi')).not.toBe(new Intl.DisplayNames('en', { type: 'language' }).of('vi'))
    })
  })

  it('shows the code itself when Intl cannot name it', () => {
    expect(fmtLanguageName('not a code')).toBe('not a code')
    expect(fmtLanguageName('')).toBe('')
  })
})
