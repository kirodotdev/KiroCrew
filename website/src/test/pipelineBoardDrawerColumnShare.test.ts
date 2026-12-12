/**
 * The pipeline board DRAWER (`kirocrew-pipeline-conductor.html`) heads each column with
 * the column's whole share of the board, as the dashboard card does.
 *
 * The `work` fold keeps every open item but only the newest 32 closed ones; older closed
 * items leave `columns[].cards` and are counted in `progress.segments` instead. The card
 * flattener already reads its column heads from the segments ("accepted · 40 of 43") and
 * adds a "+N closed earlier, not listed" line. These tests run the real drawer
 * script in jsdom over the payload the provider builds for such a board and COUNT what
 * the drawer prints for each column.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const TEMPLATE = join(
  __dirname,
  '../../../src/kiro_crew/agent_panel_templates/kirocrew-pipeline-conductor.html',
)

function templateScript(): string {
  const html = readFileSync(TEMPLATE, 'utf8')
  const parsed = new DOMParser().parseFromString(html, 'text/html')
  const scripts = [...parsed.querySelectorAll('script')]
    .map(s => s.textContent || '')
    .filter(src => src.trim() !== '')
  expect(scripts).toHaveLength(1)
  return scripts[0]
}

function render(data: unknown): void {
  const holder = document.createElement('script')
  holder.type = 'application/json'
  holder.id = 'kirocrew-panel-data'
  holder.textContent = JSON.stringify(data)
  const page = document.createElement('div')
  page.id = 'page'
  document.body.replaceChildren(holder, page)
  new Function(templateScript())()
}

function card(id: string) {
  return { id, sub: 'chat-12', of: null, you: null }
}

/**
 * The provider's payload shape (`panel_payload(build_pipeline_board(...))`): `held` is how
 * many cards the fold still holds per column, `segments` the column's whole share (held
 * plus the closed items the fold let go, `forgotten[<state>]`).
 */
function board(held: Record<string, number>, segments: Record<string, number>) {
  const names = ['open', 'accepted', 'rejected', 'abandoned']
  const total = names.reduce((n, s) => n + segments[s], 0)
  return {
    contract_version: 1,
    lede: 'round 4',
    since: '2026-12-09T08:00:00+00:00',
    meta: {
      name: 'Fleet',
      captured_at: '2026-12-09T09:00:00+00:00',
      age_seconds: 30,
      stale_after_seconds: 900,
      revision: 4,
    },
    columns: names.map(name => ({
      name,
      cards: Array.from({ length: held[name] }, (_, i) => card(`it_${name}_${i}`)),
    })),
    progress: {
      total,
      added_since: 0,
      segments: names.map(name => ({ name, n: segments[name] })),
    },
    stats: [
      { k: 'items', v: String(total), note: null },
      { k: 'entries', v: '200', note: null },
      { k: 'round', v: '4', note: null },
    ],
    omitted: 0,
  }
}

function column(name: string): { badge: string; rows: number; body: string } {
  const sections = [...document.querySelectorAll('#page section.card')]
  const found = sections.find(s => s.querySelector('header h2')?.textContent === name)
  expect(found, `no ${name} column`).toBeTruthy()
  return {
    badge: found!.querySelector('header .badge')?.textContent ?? '',
    rows: found!.querySelectorAll('.body .row').length,
    body: found!.querySelector('.body')?.textContent ?? '',
  }
}

beforeEach(() => {
  document.body.replaceChildren()
})

describe('the pipeline board drawer counts a column the way its own legend does', () => {
  it('heads a column with its whole share, not only the cards the fold still holds', () => {
    render(board({ open: 3, accepted: 27, rejected: 5, abandoned: 0 },
                 { open: 3, accepted: 40, rejected: 5, abandoned: 0 }))
    const legend = document.querySelector('#page p.legend')?.textContent ?? ''
    expect(legend).toContain('40 of 48 accepted')
    const accepted = column('accepted')
    expect(accepted.rows).toBe(27)
    // The legend under the board says 40 accepted; the column head must not say 27.
    expect(accepted.badge).toBe('40')
    expect(accepted.body).toContain('+13 closed earlier, not listed')
  })

  it('does not call a column "empty" when its items were only let go by the fold', () => {
    render(board({ open: 3, accepted: 32, rejected: 0, abandoned: 0 },
                 { open: 3, accepted: 60, rejected: 7, abandoned: 0 }))
    const rejected = column('rejected')
    expect(rejected.rows).toBe(0)
    expect(rejected.badge).toBe('7')
    expect(rejected.body).not.toContain('empty')
    expect(rejected.body).toContain('+7 closed earlier, not listed')
  })

  it('heads a column with its share even when it holds more cards, as the card does', () => {
    render(board({ open: 3, accepted: 5, rejected: 0, abandoned: 0 },
                 { open: 3, accepted: 4, rejected: 0, abandoned: 0 }))
    expect(column('accepted').badge).toBe('4')
    expect(column('accepted').body).not.toContain('closed earlier')
  })

  it('leaves a board whose fold holds every item exactly as it was', () => {
    render(board({ open: 2, accepted: 3, rejected: 0, abandoned: 0 },
                 { open: 2, accepted: 3, rejected: 0, abandoned: 0 }))
    expect(column('accepted').badge).toBe('3')
    expect(column('accepted').body).not.toContain('closed earlier')
    expect(column('rejected').badge).toBe('0')
    expect(column('rejected').body).toBe('empty')
  })
})
