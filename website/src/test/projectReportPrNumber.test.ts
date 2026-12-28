// @vitest-environment jsdom
/**
 * project-report draws a task's pull request as the `workstreams` fold writes it: an
 * int (`work_report`'s `pr` is an integer), beside the `ci` value whose `pr` is the
 * string the Bot passed the helper. The harness is `projectReportPage.test.ts`'s: the
 * page's real script run over its own markup in jsdom.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const TEMPLATE = resolve(
  __dirname,
  '../../../src/kiro_crew/dashboard_templates/builtin/project-report/template.html',
)
const RAW = readFileSync(TEMPLATE, 'utf-8')
const SCRIPT = (RAW.match(/<script\b[^>]*>([\s\S]*?)<\/script\b[^>]*>/i) || [])[1]
function stripScripts(html: string): string {
  let out = html
  for (let prev = ''; prev !== out; ) {
    prev = out
    out = out.replace(/<script\b[^>]*>[\s\S]*?<\/script\b[^>]*>/gi, '')
  }
  return out
}
const MARKUP = stripScripts(RAW)

const NOW = Date.parse('2026-10-04T17:12:00Z')
const iso = (minutesAgo: number) => new Date(NOW - minutesAgo * 60_000).toISOString()

/** A task row with the keys the real fold writes (`projection_workstreams.py`). */
const task = (over: Record<string, unknown> = {}) => ({
  item_id: 'it_1', title: 'fix the fold', state: 'open', status: 'progress', awaits_person: false,
  summary: 'opened the PR', verdict: null, pr: 123, round: 1, spender: 'w1', credits: 1,
  credits_reported: true, duration_ms: 60_000, last_report_at: iso(2), created_at: iso(30),
  closed_at: null, decision: '', events: [], events_seen: 0, ...over,
})

const board = (tasks: Array<Record<string, unknown>>) => ({
  id: 'b1', goal: 'ship the report', round: 1, parent: null, total: tasks.length, accepted: 0,
  open: tasks.length, needs_you: 0, credits: 1, credits_reported: true, last_activity_at: iso(3),
  tasks, tasks_omitted: 0, series: [],
})

const LANES = [
  { name: 'Backend tests', state: 'fail', owner: 'yours' },
  { name: 'Lint', state: 'pass', owner: 'yours' },
]

/** The page's fields: one task, and the `ci` value `project_report_ci.py` prints. */
const page = (t: Record<string, unknown>, ciPr = '123', checks = { pass: 88, fail: 1, running: 0 }) => ({
  items: [board([t])], omitted: 0, series: [], last_entry_at: iso(3), for_you: [],
  ci: { pr: ciPr, head: 'f44a4e5600', lanes: LANES, checks: { it_1: checks } },
})

const added: [string, EventListenerOrEventListenerObject][] = []
function mount(fields: Record<string, unknown>) {
  ;(window as unknown as { kirocrew: unknown }).kirocrew = {
    fields, agentic: ['ci', 'for_you', 'verdict'], seq: 412, missing: [], written_at: {},
  }
  document.body.replaceChildren(
    ...new DOMParser().parseFromString(MARKUP, 'text/html').body.childNodes,
  )
  const spy = vi.spyOn(window, 'addEventListener')
  try {
    new Function(SCRIPT as string)()
  } finally {
    for (const [type, listener] of spy.mock.calls) if (listener) added.push([type, listener])
    spy.mockRestore()
  }
}
function refresh(fields: Record<string, unknown>) {
  ;(window as unknown as { kirocrew: Record<string, unknown> }).kirocrew.fields = fields
  window.dispatchEvent(new Event('kirocrew-dashboard'))
}
afterEach(() => {
  for (const [type, listener] of added.splice(0)) window.removeEventListener(type, listener)
  vi.useRealTimers()
})
beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(NOW)
})

const all = (sel: string) => Array.from(document.querySelectorAll(sel))
const rowChips = () => all('.pr-n-task .pr-chip').map((c) => (c.textContent ?? '').trim())
function openDrawer(title = 'fix the fold') {
  const row = all('.pr-n-task > .pr-n-h').find((r) => (r.textContent ?? '').includes(title)) as HTMLElement
  expect(row, 'no task row to click').toBeTruthy()
  row.click()
}
const drawerSec = (label: string) =>
  all('.pr-dr-sec').find((s) => (s.textContent ?? '').startsWith(label))

const lanesText = () => drawerSec('Lanes')?.textContent ?? ''

describe('project-report: a task whose worker reported a PR number', () => {
  it('draws the PR chip with its check counts, and the drawer\'s PR line', () => {
    mount(page(task()))
    const chip = all('.pr-n-task .pr-chip').find((c) => (c.textContent ?? '').includes('PR 123'))
    expect(chip, `row chips: ${JSON.stringify(rowChips())}`).toBeTruthy()
    expect(chip?.textContent).toContain('\u2717 1')
    expect(chip?.className).toContain('pr-chip-fail')
    openDrawer()
    expect(drawerSec('Result / handoff')?.textContent).toContain('Pull request 123')
  })

  it.each(['123', '#123', 'https://github.com/o/r/pull/123'])('lists the drawer lanes for a ci pr of %s', (ciPr) => {
    mount(page(task(), ciPr))
    openDrawer()
    expect(lanesText()).toContain('Backend tests')
    expect(lanesText()).not.toContain('No lane board for this task')
  })

  it('flashes the row when a PR is attached', () => {
    mount(page(task({ pr: null })))
    refresh(page(task()))
    expect(all('.pr-flash')).toHaveLength(1)
  })

  it('flashes the row when its PR chip turns from red to green', () => {
    mount(page(task()))
    refresh(page(task(), '123', { pass: 89, fail: 0, running: 0 }))
    expect(rowChips().some((c) => c.includes('PR 123') && c.includes('\u2713 89'))).toBe(true)
    expect(all('.pr-flash')).toHaveLength(1)
  })
})

describe('project-report: inputs drawn as on main', () => {
  it('reads a string PR (the template fixture\'s spelling)', () => {
    mount(page(task({ pr: '14982' }), '14982'))
    expect(rowChips().some((c) => c.startsWith('PR 14982') && c.includes('\u2717 1'))).toBe(true)
    openDrawer()
    expect(drawerSec('Result / handoff')?.textContent).toContain('Pull request 14982')
    expect(lanesText()).toContain('Backend tests')
  })

  it.each([[null], [0], [-4], [true], [1.5], ['']])('draws no PR for %o', (pr) => {
    // 0 is what the fold writes for a `pr` it could not read as an int.
    mount(page(task({ pr })))
    expect(rowChips().filter((c) => c.startsWith('PR'))).toEqual([])
    openDrawer()
    expect(drawerSec('Result / handoff')?.textContent).not.toContain('Pull request')
    expect(lanesText()).toContain('No lane board for this task')
  })

  it.each(['99', 'https://github.com/o/r/pull/1234'])('keeps the lanes of ci pr %s out of PR 123\'s drawer', (ciPr) => {
    mount(page(task(), ciPr))
    openDrawer()
    expect(lanesText()).toContain('No lane board for this task')
  })

  it('does not flash when a count the chip does not draw moves', () => {
    mount(page(task()))
    refresh(page(task(), '123', { pass: 90, fail: 1, running: 0 }))
    expect(all('.pr-flash')).toHaveLength(0)
  })
})

describe('project-report: a lane board is a task\'s only when it is that task\'s PR', () => {
  const ci = (pr: string, checks?: Record<string, unknown>) =>
    ({ pr, head: 'f44a4e5600', lanes: LANES, ...(checks ? { checks } : {}) })
  const fieldsOf = (tasks: Array<Record<string, unknown>>, c: Record<string, unknown>) =>
    ({ ...page(tasks[0]), items: [board(tasks)], ci: c })
  const other = task({ item_id: 'it_2', title: 'the other repo' })

  it.each([
    ['names another task', [task(), other], ci('https://github.com/x/y/pull/123', { it_2: { pass: 1, fail: 1, running: 0 } })],
    ['is another repo\'s pull URL', [task({ pr: 'https://github.com/o/r/pull/123' })], ci('https://github.com/x/y/pull/123')],
    ['carries a number two tasks have', [task(), other], ci('123')],
  ])('keeps the lanes out of the drawer when the board %s', (_why, tasks, c) => {
    mount(fieldsOf(tasks, c))
    openDrawer()
    expect(lanesText()).toContain('No lane board for this task')
  })

  it('lists the lanes for a number only this task carries', () => {
    mount(fieldsOf([task(), task({ item_id: 'it_2', title: 'the other repo', pr: 77 })], ci('123')))
    openDrawer()
    expect(lanesText()).toContain('Backend tests')
  })

  it.each([
    ['a task', { items: [{ ...board([task()]), tasks_omitted: 1 }] }],
    ['a board', { omitted: 1 }],
  ])('keeps a bare number\'s lanes out when the page left %s out', (_what, over) => {
    mount({ ...fieldsOf([task()], ci('123')), ...over })
    openDrawer()
    expect(lanesText()).toContain('No lane board for this task')
  })

  it('lists the lanes of a board that names the task on a page that left a task out', () => {
    mount({ ...fieldsOf([task()], ci('123', { it_1: { pass: 1, fail: 1, running: 0 } })), items: [{ ...board([task()]), tasks_omitted: 1 }] })
    openDrawer()
    expect(lanesText()).toContain('Backend tests')
  })
})

describe('project-report: a task whose worker reported a new PR', () => {
  it('draws no counts or lanes from the old PR\'s board, and keeps a no-PR board\'s counts', () => {
    mount(page(task({ pr: 456 }), '123', { pass: 0, fail: 3, running: 0 }))
    expect(rowChips().filter((c) => c.startsWith('PR'))).toEqual(['PR 456'])
    openDrawer()
    expect(lanesText()).toContain('No lane board for this task')
    mount(page(task({ pr: 456 }), '', { pass: 0, fail: 3, running: 0 }))
    expect(rowChips()).toContain('PR 456  \u2717 3')
  })
})

describe('project-report: an item id two boards carry', () => {
  const two = (a: Record<string, unknown>, b: Record<string, unknown>, ciPr: string) => ({
    ...page(a), items: [board([a]), { ...board([b]), id: 'b2' }],
    ci: { pr: ciPr, head: 'f44a4e5600', lanes: LANES, checks: { it_1: { pass: 88, fail: 1, running: 0 } } },
  })
  const theirs = (over: Record<string, unknown>) => task({ title: 'the other board', ...over })
  const url = 'https://github.com/o/r/pull/123'

  it('draws the counts only on the task whose PR the board is', () => {
    mount(two(task(), theirs({ pr: 456 }), '123'))
    expect(rowChips().filter((c) => c.includes('\u2717'))).toEqual(['PR 123  \u2717 1'])
    openDrawer('the other board')
    expect(lanesText()).toContain('No lane board for this task')
  })

  it('draws both when a rebuilt board carries the same PR', () => {
    mount(two(task(), theirs({}), '123'))
    expect(rowChips().filter((c) => c.includes('\u2717 1'))).toHaveLength(2)
    openDrawer('the other board')
    expect(lanesText()).toContain('Backend tests')
  })

  it('draws only the task whose repo the board\'s pull URL names', () => {
    mount(two(task({ pr: url }), theirs({ pr: 'https://github.com/x/y/pull/123' }), url))
    expect(rowChips().filter((c) => c.includes('\u2717'))).toEqual([`${url}  \u2717 1`])
    openDrawer('the other board')
    expect(lanesText()).toContain('No lane board for this task')
  })

  it('draws both when the board names their shared pull URL', () => {
    mount(two(task({ pr: url }), theirs({ pr: url }), url))
    expect(rowChips().filter((c) => c.includes('\u2717 1'))).toHaveLength(2)
    openDrawer('the other board')
    expect(lanesText()).toContain('Backend tests')
  })
})
