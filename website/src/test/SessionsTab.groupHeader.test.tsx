import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { createRef } from 'react'
import { renderWithProviders } from './helpers'
import SessionsTab from '../pages/system/SessionsTab'
import type { PlaneState } from '../pages/SystemPage'

// ResizeObserver stub for jsdom (SegmentedControl uses it)
globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as typeof ResizeObserver

const mockSessionsMemory = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    sessionsMemory: (...args: unknown[]) => mockSessionsMemory(...args),
  },
}))

vi.mock('../components/settingRef/useConfigSchema', () => ({
  useConfigSchema: () => new Map(),
}))

type Row = Record<string, unknown>

function session(slot: string, over: Row = {}): Row {
  return {
    key: `dashboard:${slot}`,
    title: slot,
    slot_key: slot,
    untitled: false,
    agent: 'kirocrew',
    channel: 'dashboard',
    pid: null,
    owns_runtime: true,
    sharers: 1,
    prompts: 1,
    rss_mb: 0,
    procs: 1,
    mcp: 0,
    cpu_cores: 0,
    uptime_s: 600,
    credits: null,
    turns: null,
    parent: null,
    ...over,
  }
}

const conductor = (over: Row = {}) =>
  session('conductor', { title: 'Release Bot', pid: 2001, rss_mb: 500, procs: 4, mcp: 3, cpu_cores: 0.5, credits: 10, turns: 7, ...over })

/** A session the conductor opened through `session_create`: its crew log names the conductor. */
const worker = (n: number, over: Row = {}) =>
  session(`worker-${n}`, {
    title: `Worker ${n}`,
    pid: 2001 + n,
    rss_mb: 400,
    procs: 3,
    mcp: 2,
    cpu_cores: 0.25,
    credits: 4,
    turns: 3,
    parent: { slot: 'conductor', key: 'dashboard:conductor' },
    ...over,
  })

const cron = session('daily', { key: 'cron:daily', title: 'Daily check', slot_key: '', agent: 'oracle', channel: 'cron', pid: 2100, rss_mb: 100, cpu_cores: 0.1 })

function payload(sessions: Row[], tasks: Row[] = []) {
  // The payload's own sessions total: every session row's figure once.
  const rss = sessions.reduce((sum, s) => sum + (s.rss_mb as number), 0)
  return {
    sessions,
    tasks,
    totals: { rss_mb: rss, runtimes: sessions.length, host_mb: 16384, host_pct: 0, rss_is_upper_bound: true, lineage_over_cap: false, lineage_cap: 4096 },
    history: [],
  }
}

function renderGrouped(groupBy: 'none' | 'agent' | 'channel', { filter = '', sorting = [] as { id: string; desc: boolean }[] } = {}) {
  const ref = createRef<PlaneState>() as { current: PlaneState }
  ref.current = { sessions: { sorting, groupBy, filter, visibility: {} } }
  renderWithProviders(<SessionsTab planeStateRef={ref} />)
}

function columnOf(label: string): number {
  return screen.getAllByRole('columnheader').findIndex(h => h.textContent === label)
}

/** Every group header row on the page, by its label. */
function groupHeaders(): Map<string, Element> {
  const rows = screen.getAllByRole('row').filter(tr => tr.className.includes('bg-bg-elevated') && tr.querySelector('td'))
  return new Map(rows.map(tr => [tr.querySelector('td span.truncate')!.textContent!, tr]))
}

const cell = (tr: Element, label: string) => tr.querySelectorAll('td')[columnOf(label)]?.textContent
const rowOf = (name: string) => screen.getByText(name).closest('tr')!

beforeEach(() => {
  mockSessionsMemory.mockReset()
})

describe('Group by: a group header totals every session row it shows', () => {
  it('adds the sessions nested under a conductor to its group header, as Credits does', async () => {
    mockSessionsMemory.mockResolvedValue(payload([conductor(), worker(1), worker(2), cron]))
    renderGrouped('agent')
    await waitFor(() => expect(screen.getByText('Worker 2')).toBeInTheDocument())
    const header = groupHeaders().get('kirocrew')!
    expect(cell(header, 'Credits')).toBe('18.0') // 10 + 4 + 4, as on main
    expect(cell(header, 'Memory')).toBe('1,300.0MB') // 500 + 400 + 400
    expect(cell(header, 'CPU (cores)')).toBe('1.00')
    expect(cell(header, 'Turns')).toBe('13')
    expect(cell(header, 'Procs')).toBe('10') // three runtimes
    expect(cell(header, 'MCP stubs')).toBe('7')
    expect(cell(header, 'Host share')).toBe('7.93%') // 1,300 of 16,384 MB
    // Each row keeps its own figure: the conductor's does not take in its workers.
    expect(cell(rowOf('Release Bot'), 'Memory')).toBe('500.0MB')
    expect(cell(rowOf('Worker 1'), 'Memory')).toBe('400.0MB')
    // A sort orders the rows and leaves the totals as they are.
    fireEvent.click(screen.getByRole('button', { name: 'CPU (cores)' }))
    expect(cell(groupHeaders().get('kirocrew')!, 'Memory')).toBe('1,300.0MB')
  })

  it('makes the group headers add up to the session rows, a group of one included', async () => {
    const p = payload([conductor(), worker(1), worker(2), cron])
    mockSessionsMemory.mockResolvedValue(p)
    renderGrouped('channel')
    await waitFor(() => expect(screen.getByText('Worker 2')).toBeInTheDocument())
    const headers = groupHeaders()
    expect([...headers.keys()].sort()).toEqual(['Cron', 'Dashboard'])
    expect(cell(headers.get('Dashboard')!, 'Memory')).toBe('1,300.0MB')
    expect(cell(headers.get('Cron')!, 'Memory')).toBe('100.0MB')
    expect(cell(headers.get('Cron')!, 'Procs')).toBe('1')
    const mb = [...headers.values()].map(tr => Number(cell(tr, 'Memory')!.replace(/[^0-9.]/g, '')))
    // 1,400 MB: the payload's sessions total, which the memory breakdown's Sessions line shows.
    expect(mb.reduce((a, b) => a + b, 0)).toBe(p.totals.rss_mb)
  })

  it('counts a shared runtime once', async () => {
    // The worker runs on its conductor's runtime: each row carries half its memory
    // and CPU, and the whole runtime's process and stub counts.
    const shared = { pid: 2001, sharers: 2, rss_mb: 250, cpu_cores: 0.25, procs: 4, mcp: 3 }
    mockSessionsMemory.mockResolvedValue(payload([conductor(shared), worker(1, shared)]))
    renderGrouped('agent')
    await waitFor(() => expect(screen.getByText('Worker 1')).toBeInTheDocument())
    const header = groupHeaders().get('kirocrew')!
    expect(cell(header, 'Memory')).toBe('500.0MB')
    expect(cell(header, 'CPU (cores)')).toBe('0.50')
    expect(cell(header, 'Procs')).toBe('4')
    expect(cell(header, 'MCP stubs')).toBe('3')
  })

  it('adds a session nested two deep, and leaves out the task under it', async () => {
    // Worker 1 opened a worker of its own, which runs a task on a runtime of its own.
    const sub = session('worker-1-sub', {
      title: 'Sub-worker', pid: 2010, rss_mb: 300, procs: 2, mcp: 1, cpu_cores: 0.2, credits: 3, turns: 2,
      parent: { slot: 'worker-1', key: 'dashboard:worker-1' },
    })
    const probe = {
      id: 'probe', task: 'probe', agent: 'kirocrew', parent: 'dashboard:worker-1-sub', session_key: 'subagent:probe',
      rss_mb: 64, peak_rss_mb: 64, cpu_cores: 0.1, procs: 2, mcp: 1, started_at: null, shared: false, pid: 2050, sampled: true,
    }
    mockSessionsMemory.mockResolvedValue(payload([conductor(), worker(1), sub], [probe]))
    renderGrouped('agent')
    await waitFor(() => expect(screen.getByText('probe')).toBeInTheDocument())
    const header = groupHeaders().get('kirocrew')!
    expect(cell(header, 'Memory')).toBe('1,200.0MB') // 500 + 400 + 300
    expect(cell(header, 'CPU (cores)')).toBe('0.95')
    expect(cell(header, 'Turns')).toBe('12')
    expect(cell(header, 'Procs')).toBe('9')
    expect(cell(header, 'MCP stubs')).toBe('6')
    expect(cell(header, 'Credits')).toBe('17.0') // 10 + 4 + 3
  })

  it.each([
    ['agent', 'oracle', 'reviewer'],
    ['channel', 'Cron', 'Dashboard'],
  ] as const)('counts a created session of another %s in its creator\'s group', async (groupBy, creatorGroup, ownGroup) => {
    // A cron session opened a dashboard chat of another agent: the chat nests under
    // the cron row, so it is drawn in the cron's group and counted there.
    const opened = worker(1, { agent: 'reviewer', parent: { slot: 'cron:daily', key: 'cron:daily' } })
    mockSessionsMemory.mockResolvedValue(payload([cron, opened]))
    renderGrouped(groupBy)
    await waitFor(() => expect(screen.getByText('Worker 1')).toBeInTheDocument())
    const headers = groupHeaders()
    expect(headers.has(ownGroup)).toBe(false)
    expect(cell(headers.get(creatorGroup)!, 'Memory')).toBe('500.0MB')
    expect(cell(headers.get(creatorGroup)!, 'Credits')).toBe('4.0')
  })

  it('leaves out a nested session the filter hides', async () => {
    mockSessionsMemory.mockResolvedValue(payload([conductor(), worker(1), worker(2)]))
    renderGrouped('agent', { filter: 'Release Bot' })
    await waitFor(() => expect(screen.getByText('Release Bot')).toBeInTheDocument())
    expect(screen.queryByText('Worker 1')).toBeNull()
    const header = groupHeaders().get('kirocrew')!
    expect(cell(header, 'Credits')).toBe('10.0')
    expect(cell(header, 'Memory')).toBe('500.0MB')
    expect(cell(header, 'Procs')).toBe('4')
  })

  it('leaves out a nested task, whose figure can be a share of a session row\'s runtime, as on main', async () => {
    const task = (id: string, parent: string, rss: number) => ({
      id, task: id, agent: 'kirocrew', parent, session_key: `subagent:${id}`, rss_mb: rss, peak_rss_mb: rss,
      cpu_cores: 0.1, procs: 2, mcp: 1, started_at: null, shared: true, pid: 2001, sampled: true,
    })
    // One task under the conductor, and one whose session is gone, which stays a top-level row.
    mockSessionsMemory.mockResolvedValue(payload([conductor(), worker(1)], [task('nested', 'dashboard:conductor', 64), task('orphan', 'dashboard:gone', 32)]))
    renderGrouped('agent')
    await waitFor(() => expect(screen.getByText('orphan')).toBeInTheDocument())
    expect(screen.getByText('nested')).toBeInTheDocument()
    expect(cell(groupHeaders().get('kirocrew')!, 'Memory')).toBe('932.0MB') // 500 + 400 + the top-level 32
  })
})

const tint = (td: Element | undefined) => td?.className.match(/bg-accent\/\[[0-9.]+\]/)?.[0] ?? ''
const tintOf = (tr: Element, label: string) => tint(tr.querySelectorAll('td')[columnOf(label)])

describe('Group by: a group header wears no member\'s heat', () => {
  // Two agents' chats with near-equal totals: kirocrew's first row is the largest
  // session on the page, oracle's first row is a small one.
  const chats = () => payload([
    session('a', { title: 'Big kirocrew chat', pid: 3001, rss_mb: 2000, cpu_cores: 1.5 }),
    session('b', { title: 'Small kirocrew chat', pid: 3002, rss_mb: 10, cpu_cores: 0.01 }),
    session('c', { title: 'Small oracle chat', agent: 'oracle', pid: 3003, rss_mb: 50, cpu_cores: 0.02 }),
    session('d', { title: 'Big oracle chat', agent: 'oracle', pid: 3004, rss_mb: 1900, cpu_cores: 1.4 }),
  ])

  it.each([
    ['payload order', []],
    ['Memory, most first', [{ id: 'rssMb', desc: true }]],
  ])('tints no header and keeps each member row\'s tint, sorted by %s', async (_order, sorting) => {
    mockSessionsMemory.mockResolvedValue(chats())
    renderGrouped('agent', { sorting })
    await waitFor(() => expect(screen.getByText('Big oracle chat')).toBeInTheDocument())
    const headers = groupHeaders()
    expect(cell(headers.get('kirocrew')!, 'Memory')).toBe('2,010.0MB')
    expect(cell(headers.get('oracle')!, 'Memory')).toBe('1,950.0MB')
    // A group row's own figures are its first member's, whatever the sort: 2,000 MB
    // for kirocrew, 50 MB for oracle. The header is not tinted by either.
    for (const tr of headers.values()) {
      expect(tintOf(tr, 'Memory')).toBe('')
      expect(tintOf(tr, 'CPU (cores)')).toBe('')
    }
    expect(tintOf(rowOf('Big kirocrew chat'), 'Memory')).toBe('bg-accent/[0.22]')
    expect(tintOf(rowOf('Big oracle chat'), 'CPU (cores)')).toBe('bg-accent/[0.22]')
    expect(tintOf(rowOf('Small oracle chat'), 'Memory')).toBe('')
  })

  it.each(['agent', 'none'] as const)('keeps every row\'s own tint, a nested session\'s included (Group by %s)', async groupBy => {
    mockSessionsMemory.mockResolvedValue(payload([conductor(), worker(1, { rss_mb: 100, cpu_cores: 0.05 })]))
    renderGrouped(groupBy)
    await waitFor(() => expect(screen.getByText('Worker 1')).toBeInTheDocument())
    expect(tintOf(rowOf('Release Bot'), 'Memory')).toBe('bg-accent/[0.22]') // 500 of 500 MB
    expect(tintOf(rowOf('Worker 1'), 'Memory')).toBe('bg-accent/[0.05]') // 100 of 500 MB
    expect([...groupHeaders().values()].map(tr => tintOf(tr, 'Memory'))).toEqual(groupBy === 'none' ? [] : [''])
  })
})
