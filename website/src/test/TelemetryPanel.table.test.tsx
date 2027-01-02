/**
 * Telemetry panel: the sortable-table rewrite.
 *
 * The page used to be six stacked sections, four of which were the same
 * "label + horizontal bar + right-aligned numbers" shape over different
 * groupings. This suite pins the properties that made replacing them with one
 * sortable table safe, each of which regresses SILENTLY:
 *
 *  1. `context.sessions[]` reaches the screen. The backend has always computed,
 *     serialised and shipped a per-session occupancy list, and the page never
 *     rendered it — a payload that costs a scan of every usage row on every
 *     poll and answered nobody. If the Context tab loses its table, the payload
 *     goes back to being dead and nothing else fails.
 *  2. Nulls sort last in BOTH directions. "No growth measured yet" is not a
 *     small growth rate, so flipping a column must not promote unmeasured rows
 *     over measured ones. The shared `useSortableTable` direction model cannot
 *     express this (it negates by swapping arguments), which is exactly why the
 *     comparison is local — and why it needs a test.
 *  3. Peak occupancy is NOT painted in the danger colour. A peak is a
 *     high-water mark over a session's whole life, so on a real window six of
 *     eight rows sat above 90% and the danger colour marked "this row exists"
 *     rather than "act on this row".
 *  4. Turns-to-compaction IS painted, because it is the actionable companion:
 *     it can still be acted on when it is small.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import TelemetryPanel from '../pages/TelemetryPanel'

const convo = (over: Record<string, unknown> = {}) => ({
  slot: 'chat-1-1700000000',
  category: 'dashboard',
  title: 'A named conversation',
  credits: 100,
  turns: 10,
  peak_pct: 50,
  span_days: 1,
  first_ts: 1700000000,
  growth_pct_per_turn: 2,
  turns_to_compaction: 20,
  ...over,
})

const cost = (over: Record<string, unknown> = {}) => ({
  window_days: 7,
  credits: 1000,
  turns: 100,
  per_turn: 10,
  prior_credits: 500,
  prior_turns: 50,
  prior_per_turn: 10,
  delta_pct: 100,
  priciest: { credits: 90, slot: 'chat-1-1700000000', ts: '2026-08-05' },
  by_model: [{ name: 'opus-5', credits: 800, turns: 80, per_turn: 10, share_pct: 80, delta_pct: 12 }],
  by_channel: [{ name: 'dashboard', credits: 900, turns: 90, per_turn: 10, share_pct: 90, delta_pct: 8 }],
  by_category: [{ name: 'bg', credits: 900, turns: 90, per_turn: 10, share_pct: 90, delta_pct: 8 }],
  context_bands: [],
  conversations: [convo()],
  conversation_count: 1,
  ...over,
})

/** Only the named surface carries data, so its tab renders without navigation. */
const only = (over: Record<string, unknown>) => ({
  enabled: true,
  window_days: 7,
  shard_count: 1,
  metrics_dir: '/tmp/metrics',
  startup: null,
  turn: null,
  context: null,
  cost: null,
  other: [],
  ...over,
})

vi.mock('../api/client', () => ({ api: { telemetryStartup: vi.fn() } }))

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const Wrapper = ({ children }: { children: React.ReactNode }) => (
  <QueryClientProvider client={qc}>
    <MemoryRouter>{children}</MemoryRouter>
  </QueryClientProvider>
)

async function mount(payload: Record<string, unknown>) {
  const { api } = await import('../api/client')
  vi.mocked(api.telemetryStartup).mockResolvedValue(payload as never)
  render(<TelemetryPanel />, { wrapper: Wrapper })
}

/** Row labels in document order for one column, identified by its header. A
 *  `hidden` description copy (`TruncatedText`) is not part of a shown label. */
function columnOrder(header: string): string[] {
  const ths = Array.from(document.querySelectorAll('thead th'))
  const idx = ths.findIndex(th => th.textContent?.startsWith(header))
  expect(idx).toBeGreaterThanOrEqual(0)
  return Array.from(document.querySelectorAll('tbody tr')).map(tr => {
    const cell = tr.children[idx]?.cloneNode(true) as Element | undefined
    cell?.querySelectorAll('[hidden]').forEach(n => n.remove())
    return cell?.textContent?.trim() ?? ''
  })
}

/**
 * Scope a query to the mounted table.
 *
 * The Spend tab plots the same names above the table as bars — a session title,
 * an origin, a model id each appear twice on one screen — so an unscoped
 * `getByText` for a row label matches two elements and a `queryByText` cannot
 * say whether the TABLE holds the row.
 */
const inTable = () => within(document.querySelector('table') as HTMLElement)

beforeEach(() => {
  vi.clearAllMocks()
  qc.clear()
  localStorage.clear()
  // The spend table ships inside a collapsible that is closed on first paint.
  // These cases are about the table itself, so they open it the way a returning
  // reader does: through the persisted preference.
  localStorage.setItem('telemetry:spend-table-open', '1')
})

describe('TelemetryPanel — context sessions', () => {
  it('renders the per-session occupancy payload the page used to discard', async () => {
    await mount(
      only({
        context: {
          turns: 40,
          p50_pct: 40,
          p90_pct: 80,
          max_pct: 95,
          window_days: 14,
          sessions: [
            {
              slot: 'chat-7-1700000700',
              turns: 12,
              peak_pct: 95,
              used: 152341,
              window: 200000,
              agent: 'kirocrew',
              model: 'opus-5',
              surface: 'dashboard',
              ts: '2026-08-05T00:00:00Z',
            },
          ],
        },
      }),
    )
    await waitFor(() => expect(screen.getByText('chat-7-1700000700')).toBeInTheDocument())
    // The occupancy numbers, not just the slot: a row that renders an id and
    // drops its measurements would still satisfy a slot-only assertion.
    expect(screen.getByText('152,341')).toBeInTheDocument()
    expect(screen.getByText('200,000')).toBeInTheDocument()
  })

  it('states the unit for the two token counts', async () => {
    await mount(
      only({
        context: {
          turns: 1,
          p50_pct: 10,
          p90_pct: 10,
          max_pct: 10,
          window_days: 14,
          sessions: [
            {
              slot: 'chat-8-1700000800',
              turns: 1,
              peak_pct: 10,
              used: 100,
              window: 1000,
              agent: 'a',
              model: 'm',
              surface: 's',
              ts: '2026-08-05T00:00:00Z',
            },
          ],
        },
      }),
    )
    // A bare "Used" beside a bare "Window" was the reported defect: neither
    // number said what it counted.
    await waitFor(() => expect(screen.getByRole('columnheader', { name: /Used/ })).toBeInTheDocument())
    expect(screen.getByRole('columnheader', { name: /Used \(tokens\)/ })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: /Window \(tokens\)/ })).toBeInTheDocument()
  })
})

describe('TelemetryPanel — sorting', () => {
  it('keeps an unmeasured row last when the column is flipped', async () => {
    await mount(
      only({
        cost: cost({
          conversations: [
            convo({ slot: 'a', title: 'slow growth', growth_pct_per_turn: 1 }),
            convo({ slot: 'b', title: 'unmeasured', growth_pct_per_turn: null, turns_to_compaction: null }),
            convo({ slot: 'c', title: 'fast growth', growth_pct_per_turn: 9 }),
          ],
          conversation_count: 3,
        }),
      }),
    )
    await waitFor(() => expect(inTable().getByText('fast growth')).toBeInTheDocument())

    const growth = screen.getByRole('button', { name: /Growth/ })
    await userEvent.click(growth)
    const first = columnOrder('Session')
    expect(first[first.length - 1]).toBe('unmeasured')

    await userEvent.click(growth)
    const flipped = columnOrder('Session')
    // The measured rows must have reversed — otherwise this asserts nothing.
    expect(flipped[0]).not.toBe(first[0])
    expect(flipped[flipped.length - 1]).toBe('unmeasured')
  })

  it('marks the sorted column for assistive technology', async () => {
    await mount(only({ cost: cost() }))
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())
    const credits = screen.getByRole('columnheader', { name: /Credits/ })
    expect(credits).toHaveAttribute('aria-sort', 'descending')
    await userEvent.click(screen.getByRole('button', { name: /Credits/ }))
    expect(credits).toHaveAttribute('aria-sort', 'ascending')
  })
})

describe('TelemetryPanel — group by', () => {
  it('re-keys the same table instead of stacking a second one', async () => {
    await mount(only({ cost: cost() }))
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())
    // One table, not one per grouping: the old page drew by-model and
    // by-channel as separate always-visible sections.
    expect(document.querySelectorAll('table')).toHaveLength(1)

    await userEvent.click(screen.getByRole('radio', { name: 'Model' }))
    await waitFor(() => expect(inTable().getByText('opus-5')).toBeInTheDocument())
    expect(inTable().queryByText('A named conversation')).not.toBeInTheDocument()
    expect(document.querySelectorAll('table')).toHaveLength(1)

    await userEvent.click(screen.getByRole('radio', { name: 'Origin' }))
    await waitFor(() => expect(inTable().getByText('all background')).toBeInTheDocument())
    expect(inTable().queryByText('opus-5')).not.toBeInTheDocument()
  })
})

describe('TelemetryPanel — origin filter', () => {
  it("narrows the session table to one app's sessions", async () => {
    await mount(
      only({
        cost: cost({
          conversations: [convo(), convo({ slot: 'radar-item-7', category: 'app:radar', title: 'Radar item' })],
          conversation_count: 2,
          by_category: [
            { name: 'dashboard', credits: 100, turns: 10, per_turn: 10, share_pct: 50, delta_pct: null },
            { name: 'app:radar', credits: 100, turns: 10, per_turn: 10, share_pct: 50, delta_pct: null },
          ],
        }),
      }),
    )
    await waitFor(() => expect(inTable().getByText('Radar item')).toBeInTheDocument())
    expect(inTable().getByText('A named conversation')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('combobox', { name: 'Filter sessions by origin' }))
    fireEvent.click(await screen.findByRole('option', { name: 'app:radar' }))
    await waitFor(() => expect(inTable().queryByText('A named conversation')).not.toBeInTheDocument())
    expect(inTable().getByText('Radar item')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('combobox', { name: 'Filter sessions by origin' }))
    fireEvent.click(await screen.findByRole('option', { name: 'All origins' }))
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())
  })

  it("keeps an app-owned dashboard chat a link to the chat", async () => {
    // The app stamp changes the origin, not the route: a `chat-N-<ts>` slot an app
    // opened is still a dashboard chat that /chat can open.
    await mount(
      only({
        cost: cost({
          navigable_category: 'dashboard',
          conversations: [
            convo({ slot: 'chat-3-1700000000', category: 'app:radar', channel: 'dashboard', title: 'App chat' }),
            convo({ slot: 'radar-item-7', category: 'app:radar', channel: 'other', title: 'App worker' }),
          ],
          conversation_count: 2,
        }),
      }),
    )
    await waitFor(() => expect(inTable().getByText('App chat')).toBeInTheDocument())
    expect(inTable().getByRole('link', { name: 'App chat' })).toHaveAttribute(
      'href',
      '/chat?sid=chat-3-1700000000',
    )
    expect(inTable().queryByRole('link', { name: 'App worker' })).not.toBeInTheDocument()
  })

  it('offers no filter when the window has one origin', async () => {
    await mount(only({ cost: cost() }))
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())
    expect(screen.queryByRole('combobox', { name: 'Filter sessions by origin' })).not.toBeInTheDocument()
  })
})

describe('TelemetryPanel — where the alarm colour goes', () => {
  it('does not paint a high peak occupancy as a fault', async () => {
    await mount(
      only({ cost: cost({ conversations: [convo({ peak_pct: 95, turns_to_compaction: 40 })] }) }),
    )
    await waitFor(() => expect(screen.getByText('95%')).toBeInTheDocument())
    // A peak is history. Painting it red put six of eight measured rows in the
    // danger colour, at which point the colour stopped meaning anything.
    const cell = screen.getByText('95%').closest('td') as HTMLElement
    expect(cell.style.color).not.toBe('var(--danger)')
    expect(cell.style.color).not.toBe('var(--warn)')
  })

  it('paints the turns remaining before compaction, which can still be acted on', async () => {
    await mount(
      only({ cost: cost({ conversations: [convo({ peak_pct: 95, turns_to_compaction: 1 })] }) }),
    )
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())
    const ths = Array.from(document.querySelectorAll('thead th'))
    const idx = ths.findIndex(th => th.textContent?.startsWith('To 90%'))
    const cell = document.querySelectorAll('tbody tr')[0].children[idx] as HTMLElement
    // The cell spells out its unit, and 1 takes the SINGULAR form — the column
    // header alone ("To 90%") says nothing about what the bare number counts,
    // and a plural key regressing to a lone `_other` would render "1 turns".
    expect(cell.textContent).toBe('1 turn')
    expect(cell.style.color).toBe('var(--danger)')
  })

  it('spells out the turn unit in the To 90% cell for plural counts', async () => {
    await mount(
      only({ cost: cost({ conversations: [convo({ peak_pct: 95, turns_to_compaction: 40 })] }) }),
    )
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())
    const ths = Array.from(document.querySelectorAll('thead th'))
    const idx = ths.findIndex(th => th.textContent?.startsWith('To 90%'))
    const cell = document.querySelectorAll('tbody tr')[0].children[idx] as HTMLElement
    expect(cell.textContent).toBe('40 turns')
  })
})

describe('TelemetryPanel — share of spend', () => {
  const shareOf = (name: string) => {
    const ths = Array.from(document.querySelectorAll('thead th'))
    const idx = ths.findIndex(th => th.textContent?.startsWith('Share'))
    const row = Array.from(document.querySelectorAll('tbody tr')).find(
      tr => tr.children[0]?.textContent?.trim() === name,
    )
    return row?.children[idx]?.textContent?.trim()
  }

  /** A payload with one row per model: its name, its rounded credits, and its `share_ratio`,
   *  or a rounded `share_pct` alone, as an older gateway sends it. Each test passes it to
   *  `mount()` itself: the carried-mock ratchet does not credit a test with an answer that a
   *  helper of a helper sets. */
  const modelsPayload = (
    credits: number,
    rows: [string, number, { ratio: number } | { pct: number }][],
  ) =>
    only({
      cost: cost({
        credits,
        by_model: rows.map(([name, c, share]) => ({
          name,
          credits: c,
          turns: 1,
          per_turn: c,
          ...('ratio' in share
            ? { share_pct: Math.round(share.ratio * 1000) / 10, share_ratio: share.ratio }
            : { share_pct: share.pct }),
          delta_pct: null,
        })),
      }),
    })

  /** Group the mounted table by model, then wait for the row named `last`. */
  async function showModels(last: string) {
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('radio', { name: 'Model' }))
    await waitFor(() => expect(inTable().getByText(last)).toBeInTheDocument())
  }

  it('reads a part as a part when the rounded amounts equal the total', async () => {
    // 10.06 and 0.06 credits, as the gateway sends them: each amount and the 10.12
    // total rounded to 0.1, beside the ratios it measured before rounding.
    await mount(modelsPayload(10.1, [
      ['big', 10.1, { ratio: 10.06 / 10.12 }],
      ['small', 0.1, { ratio: 0.06 / 10.12 }],
    ]))
    await showModels('small')
    expect(shareOf('big')).toBe('99%')
    expect(shareOf('small')).toBe('1%')
  })

  it('reads a part that rounds up to the whole as 99%, and a sliver as <1%', async () => {
    // 999.96 and 0.04 credits: the second amount arrives as 0, its ratio does not.
    await mount(modelsPayload(1000, [
      ['big', 1000, { ratio: 0.99996 }],
      ['small', 0, { ratio: 0.00004 }],
    ]))
    await showModels('small')
    expect(shareOf('big')).toBe('99%')
    expect(shareOf('small')).toBe('<1%')
  })

  it('reads an older gateway, which sends no ratio, from its amounts', async () => {
    // Its share_pct is rounded to one decimal; rounding it again would read 13% and 1%.
    await mount(modelsPayload(1000, [
      ['a', 870.8, { pct: 87.1 }],
      ['b', 124.6, { pct: 12.5 }],
      ['c', 4.6, { pct: 0.5 }],
    ]))
    await showModels('c')
    expect([shareOf('a'), shareOf('b'), shareOf('c')]).toEqual(['87%', '12%', '<1%'])
  })

  it('sorts the Share column by the share it shows', async () => {
    // 0.14 and 0.11 credits: both amounts arrive as 0.1, the ratios as 0.56 and 0.44.
    await mount(modelsPayload(0.2, [
      ['larger', 0.1, { ratio: 0.56 }],
      ['smaller', 0.1, { ratio: 0.44 }],
    ]))
    await showModels('smaller')
    const share = screen.getByRole('button', { name: /Share/ })
    await userEvent.click(share)
    const first = columnOrder('Model')
    await userEvent.click(share)
    expect(columnOrder('Model')).toEqual([...first].reverse())
  })

  it('reads the shares of a window whose total rounds to 0', async () => {
    // 0.01 credits on each of two models and an unbilled turn on a third: every amount
    // and the 0.02 total arrive as 0.
    await mount(modelsPayload(0, [
      ['big', 0, { ratio: 0.5 }],
      ['small', 0, { ratio: 0.5 }],
      ['unbilled', 0, { ratio: 0 }],
    ]))
    await showModels('unbilled')
    expect([shareOf('big'), shareOf('small'), shareOf('unbilled')]).toEqual(['50%', '50%', '0%'])
  })

  it('reads two equal parts as halves when each rounds to the whole', async () => {
    // 0.06 and 0.06 credits: both rows and the total arrive as 0.1.
    await mount(modelsPayload(0.1, [
      ['big', 0.1, { ratio: 0.5 }],
      ['small', 0.1, { ratio: 0.5 }],
    ]))
    await showModels('small')
    expect(shareOf('big')).toBe('50%')
    expect(shareOf('small')).toBe('50%')
  })

  it('does not report a real share as a flat zero', async () => {
    // Measured shape: the backend had already rounded share_pct, so a 7-credit
    // model arrived as 0 and rendered "0%" while its 9.5-credit neighbour
    // arrived as 0.05 and rendered "<1%". Two claims for one magnitude, and the
    // smaller one was false — the same rounding erasure the fault-rate tile was
    // fixed for.
    await mount(
      only({
        cost: cost({
          credits: 17279,
          by_model: [
            { name: 'big', credits: 17262.5, turns: 900, per_turn: 19, share_pct: 99, delta_pct: 5 },
            { name: 'nine-point-five', credits: 9.5, turns: 1, per_turn: 9.5, share_pct: 0.05, delta_pct: null },
            { name: 'seven', credits: 7, turns: 1, per_turn: 7, share_pct: 0, delta_pct: null },
          ],
        }),
      }),
    )
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())
    await userEvent.click(screen.getByRole('radio', { name: 'Model' }))
    await waitFor(() => expect(inTable().getByText('seven')).toBeInTheDocument())

    // Both are real spend below half a percent, so both must say so the same way.
    expect(shareOf('seven')).toBe(shareOf('nine-point-five'))
    expect(shareOf('seven')).not.toBe('0%')
    // 17262.5 of 17279 is part of the spend: it rounds up to the whole, but must not read it.
    expect(shareOf('big')).toBe('99%')
  })
})

describe('TelemetryPanel — one mounted table per persisted sort', () => {

  it('marks the header that actually orders the rows, even from a stale saved sort', async () => {
    // A sort persisted by an older column layout names a column this set no
    // longer has. The lookup falls back to the first column, so the rows ARE
    // ordered — by a header carrying no caret, with every aria-sort reading
    // "none". A table sorted by nothing visible is worse than an unsorted one.
    localStorage.setItem('sort:telemetry-spend-conversation', JSON.stringify({ key: 'retired_column', dir: 'desc' }))
    await mount(only({ cost: cost() }))
    await waitFor(() => expect(inTable().getByText('A named conversation')).toBeInTheDocument())

    const marked = Array.from(document.querySelectorAll('thead th')).filter(
      th => th.getAttribute('aria-sort') !== 'none',
    )
    expect(marked).toHaveLength(1)
    expect(marked[0].textContent).toMatch(/Session/)
  })
})

describe('TelemetryPanel — latency distribution order', () => {
  const stat = (over: Record<string, number> = {}) => ({
    count: 10, mean_ms: 100, p50_ms: 90, p90_ms: 200, min_ms: 10, max_ms: 300,
    other_generations: 0, total_count: 10, ...over,
  })

  it('labels bg the same way in the session column and in the category grouping', async () => {
    // `category_bg` is applied in the Session table's column AND in the
    // Group-by-Origin table, which renders through the shared share-columns —
    // mapping it in only one view makes ONE field read its label in one place
    // and the raw "bg" in the other.
    await mount(only({
      cost: cost({
        conversations: [convo({ slot: 'cron:default:nightly', category: 'bg', channel: 'cron' })],
        by_category: [{ name: 'bg', credits: 900, turns: 90, per_turn: 10, share_pct: 100 }],
      }),
    }))
    await waitFor(() => expect(screen.getAllByText('all background').length).toBeGreaterThan(0))
    // The session view must not show the raw enum. A `hidden` description copy
    // of it is not shown.
    expect(screen.queryByText('bg', { ignore: 'script, style, [hidden]' })).toBeNull()

    // The category grouping must agree rather than drift back to the enum.
    await userEvent.click(screen.getAllByRole('radio', { name: 'Origin' })[0])
    await waitFor(() => expect(screen.getAllByText('all background').length).toBeGreaterThan(0))
    expect(screen.queryByText('bg', { ignore: 'script, style, [hidden]' })).toBeNull()
  })

  it('gives each trend day a resolvable height so the bars are visible', async () => {
    // The columns shipped without a height, so `height: N%` on each bar resolved
    // against an auto-height parent and every column collapsed to zero: the
    // section rendered as a heading over blank space no matter what the data said.
    // A percentage height is only meaningful if an ancestor supplies one, so that
    // is what this asserts — not the class name, but that the chain from the fixed
    // 52px container down to the bar is unbroken.
    await mount(
      only({
        startup: {
          overall: stat({ count: 128 }), cold: stat(), warm: stat(),
          outcome: { ready: 128 },
          daily: [
            { date: '2026-07-01', count: 4, cold_p50_ms: 4000, warm_p50_ms: 2000 },
            { date: '2026-07-02', count: 6, cold_p50_ms: 8000, warm_p50_ms: 3000 },
          ],
          distribution: { buckets: [], bounds: [] },
          phases: [],
          by_channel: [],
        },
      }),
    )
    const day = await waitFor(() => {
      const el = document.querySelector('[title*="2026-07-02"]')
      if (!el) throw new Error('trend day not rendered')
      return el as HTMLElement
    })
    // The day column must not be the thing that breaks the chain.
    expect(day.className).toContain('h-full')
    const bars = Array.from(day.querySelectorAll('span')) as HTMLElement[]
    const heights = bars.map(b => b.style.height).filter(h => h.endsWith('%'))
    expect(heights).toHaveLength(2)
    // The tallest sample in the fixture defines the peak, so its bar is full height.
    expect(heights[0]).toBe('100%')
    expect(heights.every(h => parseFloat(h) > 0)).toBe(true)
  })

  it('labels a trend day with no cold start as a dash, not as an instant start', async () => {
    // A day with no cold start reports 0 and its column is drawn empty; its label
    // must say the same absence instead of "cold 0 ms".
    await mount(
      only({
        startup: {
          overall: stat({ count: 3 }), cold: stat(), warm: stat(),
          outcome: { ready: 3 },
          daily: [
            { date: '2026-07-02', count: 2, cold_p50_ms: 6000, warm_p50_ms: 2000 },
            { date: '2026-07-03', count: 3, cold_p50_ms: 0, warm_p50_ms: 2500 },
          ],
          distribution: { buckets: [], bounds: [] },
          phases: [],
          by_channel: [],
        },
      }),
    )
    const day = await screen.findByRole('img', { name: /2026-07-03/ })
    expect(day.getAttribute('aria-label')).toContain('cold —')
    expect(day.getAttribute('title')).toBe(day.getAttribute('aria-label'))
  })

  it('renders buckets in bound order, not by sample count', async () => {
    // The one thing a distribution exists to show is its shape, so the bars must
    // follow the bounds. This was a sortable table whose label column sorted by
    // COUNT, which scrambled the shape and gave no click that could restore it;
    // it is now a histogram, where the order is the rendering order. The counts
    // below are deliberately not monotonic with the bounds, so a count-ordered
    // regression cannot pass.
    await mount(
      only({
        startup: {
          overall: stat({ count: 128 }), cold: stat(), warm: stat(),
          outcome: { ready: 128 },
          daily: [],
          distribution: { buckets: [5, 100, 20, 3], bounds: [500, 1000, 3000] },
          phases: [],
          by_channel: [],
        },
      }),
    )
    await waitFor(() => expect(screen.getByRole('radio', { name: /Distribution/ })).toBeInTheDocument())
    await userEvent.click(screen.getByRole('radio', { name: /Distribution/ }))

    await waitFor(() => expect(screen.getByText('≤ 500ms')).toBeInTheDocument())
    const labels = ['≤ 500ms', '≤ 1.0s', '≤ 3.0s', '> 3.0s']
    const rendered = labels.map(l => screen.getByText(l))
    // Document order must match bound order.
    for (let i = 1; i < rendered.length; i++) {
      expect(
        rendered[i - 1].compareDocumentPosition(rendered[i]) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy()
    }
    // The widths themselves, as values. This renderer is shared with the Spend
    // tab's credit blocks, so the scale is reachable from two surfaces and a
    // change made for one of them can silently rescale the other. Peak is the
    // largest count in the fixture (100), and every bar is its own count over
    // that peak.
    const widthOf = (label: string) => {
      const row = screen.getByText(label).parentElement as HTMLElement
      const fill = row.querySelector('span[style*="width"]') as HTMLElement
      return fill.style.width
    }
    expect(widthOf('≤ 1.0s')).toBe('100%')
    expect(widthOf('≤ 500ms')).toBe('5%')
    expect(widthOf('≤ 3.0s')).toBe('20%')
    expect(widthOf('> 3.0s')).toBe('3%')
  })
})

