import { describe, it, expect, vi, beforeEach } from 'vitest'
import { cleanup, screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SessionsTab, { groupingFor, heatClass, UNAVAILABLE_GROUPINGS } from '../pages/system/SessionsTab'
import type { PlaneState } from '../pages/SystemPage'
import { createRef } from 'react'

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

// The footer's retention chip resolves its key against the config schema; a real
// fetch has no server here, so hand it the one entry it asks for.
vi.mock('../components/settingRef/useConfigSchema', () => ({
  useConfigSchema: () =>
    new Map([
      [
        'session.archive_retention_days',
        { path: 'session.archive_retention_days', type: 'integer', label: 'Archive Retention (days)' },
      ],
    ]),
}))

function defaultPayload() {
  return {
    sessions: [
      {
        key: 'dashboard:chat-1',
        title: 'Debugging session',
        slot_key: 'chat-1',
        untitled: false,
        agent: 'kirocrew',
        channel: 'dashboard',
        pid: 1001,
        owns_runtime: true,
        prompts: 5,
        rss_mb: 512,
        procs: 2,
        mcp: 1,
        cpu_cores: 0.3,
        uptime_s: 3600,
        credits: 18.4,
        turns: 7,
      },
      {
        key: 'cron:daily-check',
        title: 'Daily check',
        slot_key: '',
        untitled: false,
        agent: 'oracle',
        channel: 'cron',
        pid: 1002,
        owns_runtime: true,
        prompts: 1,
        rss_mb: 128,
        procs: 1,
        mcp: 0,
        cpu_cores: 0.1,
        uptime_s: 600,
        credits: null,
        turns: null,
      },
    ],
    tasks: [
      {
        id: 'task-1',
        task: 'Research subtask',
        agent: 'kirocrew-research',
        parent: 'dashboard:chat-1',
        rss_mb: 64,
        peak_rss_mb: 80,
        cpu_cores: 0.05,
        started_at: Date.now() / 1000 - 30,
        shared: false,
        pid: 1003,
        sampled: true,
      },
    ],
    totals: { rss_mb: 704, runtimes: 2, host_mb: 16384, host_pct: 4.3, rss_is_upper_bound: false, lineage_over_cap: false, lineage_cap: 4096 },
    history: [{ t: 1, mb: 600 }, { t: 2, mb: 700 }],
  }
}

function makePlaneStateRef() {
  const ref = createRef<PlaneState>() as { current: PlaneState }
  ref.current = {}
  return ref
}

beforeEach(() => {
  mockSessionsMemory.mockReset()
  mockSessionsMemory.mockResolvedValue(defaultPayload())
})

// ── exported helpers ──

describe('groupingFor', () => {
  it('returns an empty array for "none" (flat ranking)', () => {
    expect(groupingFor('none')).toEqual([])
  })

  it('returns the attribute name for a fold choice', () => {
    expect(groupingFor('agent')).toEqual(['agent'])
    expect(groupingFor('channel')).toEqual(['channel'])
  })
})

describe('heatClass', () => {
  it('returns a class for a hot value', () => {
    const cls = heatClass(100, 100)
    expect(cls).not.toBe('')
    expect(cls).toContain('bg-accent')
  })

  it('returns an empty string for a cold value', () => {
    expect(heatClass(1, 100)).toBe('')
  })

  it('returns an empty string when value is null', () => {
    expect(heatClass(null, 100)).toBe('')
  })

  it('returns an empty string when max is null', () => {
    expect(heatClass(50, null)).toBe('')
  })
})

// ── render tests ──

describe('SessionsTab render', () => {
  it('renders one row per session', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    expect(screen.getByText('Daily check')).toBeInTheDocument()
  })

  it('renders a task row nested under its parent', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Research subtask')).toBeInTheDocument()
    })
  })

  it('re-sorts when clicking a column header', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const headers = screen.getAllByRole('columnheader')
    const sorted = headers.find(h => h.getAttribute('aria-sort') === 'descending')
    expect(sorted).toBeDefined()
    fireEvent.click(sorted!.querySelector('button')!)
    await waitFor(() => {
      expect(sorted!.getAttribute('aria-sort')).toBe('ascending')
    })
    expect(
      screen.getAllByRole('columnheader').filter(h => h.getAttribute('aria-sort') !== 'none'),
    ).toHaveLength(1)
  })

  it('shows a session with no chat window as non-link text', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Daily check')).toBeInTheDocument()
    })
    const dailyText = screen.getByText('Daily check')
    const btn = dailyText.closest('button')
    expect(btn).toBeNull()
  })

  it('shows an empty state when there are no sessions', async () => {
    mockSessionsMemory.mockResolvedValue({
      sessions: [],
      tasks: [],
      totals: { rss_mb: 0, runtimes: 0, host_mb: 16384, host_pct: 0, rss_is_upper_bound: false, lineage_over_cap: false, lineage_cap: 4096 },
      history: [],
    })
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByTestId('empty-state')).toBeInTheDocument()
    })
  })
})

// ── Session lineage: who opened whom ──

describe('Created-by citation', () => {
  function withLineage() {
    const payload = defaultPayload()
    const base = payload.sessions[0]
    payload.sessions.push(
      {
        ...base,
        key: 'dashboard:chat-2',
        title: 'Worker opened by debugging',
        slot_key: 'chat-2',
        pid: 1004,
        parent: { slot: 'chat-1', key: 'dashboard:chat-1' },
      },
      {
        ...base,
        key: 'dashboard:chat-3',
        title: 'Worker whose conductor closed',
        slot_key: 'chat-3',
        pid: 1005,
        parent: { slot: 'chat-99-gone', key: null },
      },
    )
    return payload
  }

  it('names the creator in visible text on a created row that is not nested under it', async () => {
    // Visible text, not a title attribute: a keyboard or touch reader never sees
    // a native tooltip, and on the top-level row whose creator is not running
    // this is the only place the citation can be read at all.
    mockSessionsMemory.mockResolvedValue(withLineage())
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Worker whose conductor closed')).toBeInTheDocument()
    })
    // The creator (chat-99-gone) is CLOSED and has no row in this payload, so no name
    // resolves. The line names it with a graceful label, never the raw slot id -- an
    // id nobody recognises explains the nesting no better than silence (#18153).
    expect(screen.getByText('Created by a closed session')).toBeInTheDocument()
    expect(screen.queryByText(/chat-99-gone/)).toBeNull()
    // Rows start expanded, so the nested row is on screen under its creator,
    // whose expander says what it hides: that place IS the citation, so the
    // nested row does not repeat its creator's name beside its own.
    expect(screen.getByRole('button', { name: /Collapse sessions under Debugging session/ })).toBeInTheDocument()
    expect(screen.getByText('Worker opened by debugging')).toBeInTheDocument()
    expect(screen.queryByText('Created by Debugging session')).toBeNull()
    expect(screen.getAllByText(/^Created by /)).toHaveLength(1)
    // Nothing cites the tooltip: no name cell carries a "Created by" title.
    expect(document.querySelector('[title*="Created by"]')).toBeNull()
  })

  it('names the MCP servers a runtime starts from its own config in visible text under its row', async () => {
    const payload = defaultPayload()
    const sessions = payload.sessions.map((row, i) => (i === 0 ? { ...row, config_mcp: ['github', 'fetch'] } : row))
    mockSessionsMemory.mockResolvedValue({ ...payload, sessions })
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Also starts MCP servers from its own config: github, fetch')).toBeInTheDocument()
    })
    // Only the row whose runtime reported servers carries the line.
    expect(screen.getAllByText(/^Also starts MCP servers/)).toHaveLength(1)
  })

  it('counts the servers past the name list as one more item of that line', async () => {
    const payload = defaultPayload()
    const sessions = payload.sessions.map((row, i) =>
      i === 0 ? { ...row, config_mcp: ['github', 'fetch'], config_mcp_more: 3 } : row,
    )
    mockSessionsMemory.mockResolvedValue({ ...payload, sessions })
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Also starts MCP servers from its own config: github, fetch, 3 more')).toBeInTheDocument()
    })
  })

  it('keeps the citation on a row re-parented onto an open ancestor, and names the closed creator', async () => {
    // The one nested row that still needs the line. Its place in the tree is NOT its
    // creator -- it hangs from the nearest open ancestor -- so the expander above it
    // names a session that did not open it, and without this line nothing says the
    // creator closed. The name must be the creator's, never the ancestor's.
    const payload = defaultPayload()
    payload.sessions.push({
      ...payload.sessions[0],
      key: 'dashboard:chat-4',
      title: 'Worker whose conductor closed under a live lead',
      slot_key: 'chat-4',
      pid: 1006,
      parent: { slot: 'chat-99-gone', key: 'dashboard:chat-1', ancestor: true },
    })
    mockSessionsMemory.mockResolvedValue(payload)
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Worker whose conductor closed under a live lead')).toBeInTheDocument()
    })
    // The closed creator has no row in this payload, so the line uses the graceful
    // closed label rather than the raw slot id (#18153).
    expect(screen.getByText('Created by a closed session')).toBeInTheDocument()
    expect(screen.queryByText(/chat-99-gone/)).toBeNull()
    // The ancestor it nests under is named by its own expander, not by this row.
    expect(screen.queryByText(/Created by Debugging session/)).toBeNull()
  })

  it('names a closed creator by its last-known title when the payload carries one', async () => {
    // Two rows whose DIFFERENT closed creators both resolve to no live row used to
    // read the same generic line. The backend now sends the creator's last-known
    // `parent.title` for a creator with no live row, and the line names it -- on the
    // top-level orphan and on the row re-parented onto an open ancestor alike.
    const payload = defaultPayload()
    const base = payload.sessions[0]
    payload.sessions.push(
      {
        ...base,
        key: 'dashboard:chat-5',
        title: 'Orphan of the release conductor',
        slot_key: 'chat-5',
        pid: 1007,
        parent: { slot: 'chat-98-gone', key: null, title: 'Release conductor' },
      },
      {
        ...base,
        key: 'dashboard:chat-6',
        title: 'Worker of the triage conductor',
        slot_key: 'chat-6',
        pid: 1008,
        parent: { slot: 'chat-99-gone', key: 'dashboard:chat-1', ancestor: true, title: 'Triage conductor' },
      },
    )
    mockSessionsMemory.mockResolvedValue(payload)
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Worker of the triage conductor')).toBeInTheDocument()
    })
    expect(screen.getByText('Created by Release conductor (closed)')).toBeInTheDocument()
    expect(screen.getByText('Created by Triage conductor (closed)')).toBeInTheDocument()
    expect(screen.queryByText('Created by a closed session')).toBeNull()
    expect(screen.queryByText(/chat-9[89]-gone/)).toBeNull()
  })

  it('keeps the orphan citation under a fold, where the parent row is a group row', async () => {
    // Under Group by, a top-level row's parent row is the synthetic group row,
    // so nesting cannot be read off the row tree; the row's own `nested` flag
    // from buildTree is what decides, and the orphan still says who opened it.
    mockSessionsMemory.mockResolvedValue(withLineage())
    const ref = makePlaneStateRef()
    ref.current = { sessions: { sorting: [], groupBy: 'agent', filter: '', visibility: {} } }
    renderWithProviders(<SessionsTab planeStateRef={ref} />)
    await waitFor(() => {
      expect(screen.getByText('Worker whose conductor closed')).toBeInTheDocument()
    })
    expect(screen.getByText('Created by a closed session')).toBeInTheDocument()
    expect(screen.getAllByText(/^Created by /)).toHaveLength(1)
  })

  it('counts the rows a folded session hides beside its name', async () => {
    mockSessionsMemory.mockResolvedValue(withLineage())
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Worker opened by debugging')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /Collapse sessions under Debugging session/ }))
    await waitFor(() => {
      expect(screen.queryByText('Worker opened by debugging')).toBeNull()
    })
    // The worker and the task under Debugging session: two hidden rows, said
    // beside the folded name so the parent's own figures are not read as a sum.
    // The unit is in the visible text: "2 hidden rows" counts sessions and
    // tasks, which is not what the footer's "nested" (sessions only) or the
    // group-row count (direct children) counts, and a bare numeral beside
    // those reads as any of them.
    const debugging = screen.getByText('Debugging session').closest('td')!
    // ...and what they hold, bound to them in the words: the worker (512 MB)
    // and the task (64 MB), so neither the parent's own 512.0MB nor the badge
    // is read as the other.
    expect(debugging.textContent).toContain('576.0MB in 2 hidden rows')
  })

  it('draws one guide line per ancestor level, so depth reads off lines and not indent alone', async () => {
    // Sorting orders each parent's children by the sorted column, so a depth-1
    // row can render below a depth-2 one and, with indent as the only cue, read
    // as deeper still. The lines under the ancestors' expanders say what a row
    // hangs from, whatever sits above it on screen.
    const payload = withLineage()
    payload.sessions.push({
      ...payload.sessions[0],
      key: 'dashboard:chat-4',
      title: 'Worker of the worker',
      slot_key: 'chat-4',
      pid: 1006,
      parent: { slot: 'chat-2', key: 'dashboard:chat-2' },
    })
    mockSessionsMemory.mockResolvedValue(payload)
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Worker of the worker')).toBeInTheDocument()
    })
    const guides = (name: string) =>
      screen.getByText(name).closest('td')!.querySelectorAll('[data-depth-guide]').length
    expect(guides('Debugging session')).toBe(0)
    expect(guides('Worker opened by debugging')).toBe(1)
    expect(guides('Worker of the worker')).toBe(2)
    // The orphan is top-level: its citation, not a line, says who opened it.
    expect(guides('Worker whose conductor closed')).toBe(0)
  })

  it('says nothing about a creator on a session nobody created', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    expect(screen.queryByText(/^Created by /)).toBeNull()
  })

  it('shows no session-logs stat while the store fits the scan', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    expect(screen.queryByText('Stored session logs')).toBeNull()
  })

  it('says the store holds more session logs than the scan admits, as N+, when it does', async () => {
    // The backend caps how many session logs one scan reads and counts the
    // rest; a session whose log went unread shows no creator, which would read
    // exactly like one nobody created. The count is the difference.
    const payload = defaultPayload()
    mockSessionsMemory.mockResolvedValue({
      ...payload,
      totals: { ...payload.totals, lineage_over_cap: true },
    })
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Stored session logs')).toBeInTheDocument()
    })
    const value = screen.getByText('4,096+')
    expect(value).toBeInTheDocument()
    // Informational, not an alarm: the unread logs change nothing on this page,
    // so the count is not the page's warn colour. Its "?" hint leads with what
    // the count means and what to check.
    expect(value.className).not.toContain('text-warn')
    // The hint names the cap it explains ("more than 4,096 exist"), since it
    // opens away from the value and a "this many" would point at nothing.
    expect(document.querySelector('[title*="more than 4,096 exist"]')).not.toBeNull()
    expect(document.querySelector('[title*="this many"]')).toBeNull()
    // The remedy is prose here: it names the retention period and what a number of
    // days does. The command itself is not in the tooltip (see the next test).
    const tip = document.querySelector('[title*="more than 4,096 exist"]')
    expect(tip?.getAttribute('title')).toMatch(
      /To expire them sooner, change the retention period; if retention was turned off, setting a number of days turns it back on\./,
    )
  })

  it('keeps the retention command out of the tooltip and next to the stat, with sample 7', async () => {
    // A tooltip cannot hold a control a reader has to reach and copy from. The command
    // moved to the normal file-setting chip beside the stat, on the same page.
    const payload = defaultPayload()
    mockSessionsMemory.mockResolvedValue({
      ...payload,
      totals: { ...payload.totals, lineage_over_cap: true },
    })
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    const chip = await screen.findByRole('button', {
      name: 'File-only setting session.archive_retention_days',
    })

    const tip = document.querySelector('[title*="more than 4,096 exist"]')
    expect(tip?.getAttribute('title')).not.toMatch(/kirocrew config set|in a terminal/)
    expect(tip?.contains(chip)).toBe(false)
    expect(chip.parentElement).toHaveTextContent('Stored session logs')

    fireEvent.click(chip)
    expect(
      await screen.findByText('kirocrew config set session.archive_retention_days 7'),
    ).toBeInTheDocument()
  })

  it('offers the retention value as an editor starting at 7 when the gateway sent launcher hints', async () => {
    const payload = defaultPayload()
    mockSessionsMemory.mockResolvedValue({
      ...payload,
      totals: { ...payload.totals, lineage_over_cap: true },
    })
    const { queryClient } = renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    queryClient.setQueryData(['kiro-prerequisite'], {
      platform: 'Linux',
      config_set_hints: {
        version: 1,
        encoding: 'utf-8-base64',
        shells: [{ id: 'posix', prefix: '/usr/local/bin/kirocrew' }],
      },
    })
    const chip = await screen.findByRole('button', {
      name: 'File-only setting session.archive_retention_days',
    })

    fireEvent.click(chip)

    expect(((await screen.findByLabelText('Value for the command')) as HTMLInputElement).value).toBe('7')
    // `7` encodes to `Nw==`.
    expect(
      screen.getByText('/usr/local/bin/kirocrew config set session.archive_retention_days --value-base64=Nw=='),
    ).toBeInTheDocument()
  })

  it('says on the Memory header that a parent figure does not include its nested rows', async () => {
    // Nesting invites reading the parent's figure as a sum of the rows under
    // it; the column's own "?" hint is where that reading is corrected.
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    expect(document.querySelector('[title*="does not include the sessions or tasks nested under it"]')).not.toBeNull()
    // ...and the one row kind that DOES total: a group's header under Group by.
    expect(document.querySelector('[title*="a group\'s header row totals its members"]')).not.toBeNull()
  })

  it('marks task rows with their kind, since indent alone no longer says task', async () => {
    // With created sessions nesting too, an indented row may be either kind;
    // the task rows say so in muted text before their name.
    mockSessionsMemory.mockResolvedValue(withLineage())
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Worker opened by debugging')).toBeInTheDocument()
    })
    const markers = screen.getAllByText('task', { exact: true })
    expect(markers.length).toBeGreaterThan(0)
    // A session row carries no such marker.
    const worker = screen.getByText('Worker opened by debugging').closest('td')!
    expect(worker.textContent).not.toMatch(/^task/)
  })

  it('says how many sessions are top-level once one nests under another', async () => {
    // "Sessions 3" over a table that shows two top-level rows reads as a
    // contradiction; the value reconciles the two counts only when they differ.
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    expect(screen.queryByText(/top-level/)).toBeNull()
    cleanup()

    mockSessionsMemory.mockResolvedValue(withLineage())
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Worker whose conductor closed')).toBeInTheDocument()
    })
    // Four sessions, one nested under its creator: three top-level.
    expect(screen.getByText('4 (3 top-level, 1 nested)')).toBeInTheDocument()
    // The value names the nested count itself, so "Task sessions" beside it is
    // not read as the other half of the sum.
    // ...and says outright that the task sessions are a separate count, with
    // their number, so "Task sessions" beside it is not read as part of the 4.
    expect(document.querySelector('[title*="task sessions are a separate count, not part of this one"]')).not.toBeNull()
    expect(document.querySelector('[title*="A task row is a session run as a task"]')).not.toBeNull()
  })
})

// ── Credits / Turns columns ──

describe('Credits and Turns columns', () => {
  it('renders credits value for a session that has one', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    expect(screen.getByText('18.4')).toBeInTheDocument()
  })

  it('renders turns value for a session that has one', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    expect(screen.getByText('7')).toBeInTheDocument()
  })

  it('draws each figure a bar of its share, and none on a task its session already counts', async () => {
    const p = defaultPayload()
    mockSessionsMemory.mockResolvedValue({
      ...p,
      sessions: [{ ...p.sessions[0], credits: 10 }, { ...p.sessions[1], credits: 30 }],
      tasks: [{ ...p.tasks[0], credits: 10 }],
    })
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const bar = (name: string) =>
      screen.getByText(name).closest('tr')!.querySelector<HTMLElement>('[data-testid="credit-bar"] > div')
    // The session's figure holds its task's: 20 of the 50 measured. The task row
    // under it draws no bar, so the bars add up to 100%, not 120%.
    expect(bar('Debugging session')!.style.width).toBe('40%')
    expect(bar('Research subtask')).toBeNull()
    expect(bar('Daily check')!.style.width).toBe('60%')
  })

  it('sorts by credits, tasks included, most first on one click of the Credits header', async () => {
    const p = defaultPayload()
    mockSessionsMemory.mockResolvedValue({
      ...p,
      sessions: [{ ...p.sessions[0], credits: 1 }, { ...p.sessions[1], credits: 8, rss_mb: 1024 }],
      tasks: [{ ...p.tasks[0], credits: 10 }],
    })
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const firstRow = () => document.querySelector('tbody tr')?.textContent
    // Memory order first: the cron's 1024 MB leads.
    expect(firstRow()).toContain('Daily check')
    fireEvent.click(screen.getByRole('button', { name: 'Credits' }))
    // 1 own + 10 from its task outranks the cron's 8.
    expect(firstRow()).toContain('Debugging session')
  })

  it('counts each credit once under Group by, in the header figure and in the bars', async () => {
    const p = defaultPayload()
    mockSessionsMemory.mockResolvedValue({
      ...p,
      sessions: [{ ...p.sessions[0], credits: 5 }, p.sessions[1]],
      tasks: [{ ...p.tasks[0], credits: 10 }],
    })
    const ref = makePlaneStateRef()
    ref.current = { sessions: { sorting: [], groupBy: 'agent', filter: '', visibility: {} } }
    renderWithProviders(<SessionsTab planeStateRef={ref} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const col = screen.getAllByRole('columnheader').findIndex(h => h.textContent === 'Credits')
    const credits = (tr: Element) => tr.querySelectorAll('td')[col]?.textContent
    const header = screen.getAllByRole('row').find(tr => tr.querySelector('td')?.textContent === 'kirocrew')!
    // 5 own + 10 from the task: the header adds the session's total, not the task again.
    expect(credits(screen.getByText('Debugging session').closest('tr')!)).toBe('15.0')
    expect(credits(header)).toBe('15.0')
    const bar = (tr: Element) => tr.querySelector<HTMLElement>('[data-testid="credit-bar"] > div')
    // Open, the session's bar draws those 15, so the header draws none; folded,
    // the header stands in for its hidden rows and draws them.
    expect(bar(screen.getByText('Debugging session').closest('tr')!)!.style.width).toBe('100%')
    expect(bar(header)).toBeNull()
    fireEvent.click(header.querySelector('button')!)
    expect(screen.queryByText('Debugging session')).toBeNull()
    expect(bar(header)!.style.width).toBe('100%')
  })

  it('adds a created session nested in a group to the group figure, once', async () => {
    const p = defaultPayload()
    const created = {
      ...p.sessions[0],
      key: 'dashboard:chat-2',
      title: 'Worker opened by debugging',
      slot_key: 'chat-2',
      pid: 1004,
      credits: 7,
      parent: { slot: 'chat-1', key: 'dashboard:chat-1' },
    }
    mockSessionsMemory.mockResolvedValue({
      ...p,
      sessions: [{ ...p.sessions[0], credits: 5 }, p.sessions[1], created],
      tasks: [{ ...p.tasks[0], credits: 10 }],
    })
    const ref = makePlaneStateRef()
    ref.current = { sessions: { sorting: [], groupBy: 'agent', filter: '', visibility: {} } }
    renderWithProviders(<SessionsTab planeStateRef={ref} />)
    await waitFor(() => {
      expect(screen.getByText('Worker opened by debugging')).toBeInTheDocument()
    })
    const col = screen.getAllByRole('columnheader').findIndex(h => h.textContent === 'Credits')
    const credits = (tr: Element) => tr.querySelectorAll('td')[col]?.textContent
    const header = screen.getAllByRole('row').find(tr => tr.querySelector('td')?.textContent === 'kirocrew')!
    // The creator's own figure keeps the created session out (5 + its task's 10),
    // and the group adds the created session's 7 on top: 22, not 15 and not 29.
    expect(credits(screen.getByText('Debugging session').closest('tr')!)).toBe('15.0')
    expect(credits(header)).toBe('22.0')
    fireEvent.click(header.querySelector('button')!)
    expect(screen.queryByText('Worker opened by debugging')).toBeNull()
    expect(header.querySelector<HTMLElement>('[data-testid="credit-bar"] > div')!.style.width).toBe('100%')
  })

  it('leaves a created session the filter hides out of the group figure', async () => {
    const p = defaultPayload()
    const created = {
      ...p.sessions[0],
      key: 'dashboard:chat-2',
      title: 'Worker opened by debugging',
      slot_key: 'chat-2',
      pid: 1004,
      credits: 7,
      parent: { slot: 'chat-1', key: 'dashboard:chat-1' },
    }
    mockSessionsMemory.mockResolvedValue({
      ...p,
      sessions: [{ ...p.sessions[0], credits: 5 }, p.sessions[1], created],
      tasks: [{ ...p.tasks[0], credits: 10 }],
    })
    const ref = makePlaneStateRef()
    ref.current = { sessions: { sorting: [], groupBy: 'agent', filter: 'Debugging session', visibility: {} } }
    renderWithProviders(<SessionsTab planeStateRef={ref} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    expect(screen.queryByText('Worker opened by debugging')).toBeNull()
    const col = screen.getAllByRole('columnheader').findIndex(h => h.textContent === 'Credits')
    const header = screen.getAllByRole('row').find(tr => tr.querySelector('td')?.textContent === 'kirocrew')!
    // The creator's own figure (15) is what the group still shows; the hidden 7 is not.
    expect(header.querySelectorAll('td')[col]?.textContent).toBe('15.0')
  })

  it('renders em dash for null credits (not measured, NOT zero)', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Daily check')).toBeInTheDocument()
    })
    const row = screen.getByText('Daily check').closest('tr')!
    const cells = Array.from(row.querySelectorAll('td'))
    const dashes = cells.filter(c => c.textContent === '—')
    expect(dashes.length).toBeGreaterThan(0)
  })
})

// ── Column visibility ──

describe('Column visibility defaults', () => {
  it('hides Host share and Channel columns on first paint', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const headers = screen.getAllByRole('columnheader')
    const headerTexts = headers.map(h => h.textContent)
    expect(headerTexts.join(' ')).not.toContain('Host share')
    expect(headerTexts.join(' ')).not.toContain('Channel')
  })

  it('offers hidden columns in the Columns picker menu', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const btns = screen.getAllByRole('button')
    const colsBtn = btns.find(b => b.getAttribute('aria-haspopup') !== null)
    expect(colsBtn).toBeDefined()
    fireEvent.click(colsBtn!)
    const checkboxes = screen.getAllByRole('checkbox')
    expect(checkboxes.length).toBeGreaterThan(0)
  })
})

describe('groupingFor guards the unavailable folds', () => {
  it('folds on nothing for an unavailable attribute', () => {
    expect(groupingFor('app')).toEqual([])
    expect(UNAVAILABLE_GROUPINGS.has('app')).toBe(true)
  })

  it('keeps App out of the set once sessions carry the attribute', () => {
    for (const key of ['none', 'agent', 'channel'] as const) {
      expect(UNAVAILABLE_GROUPINGS.has(key)).toBe(false)
    }
  })
})

// ── Finding 1: State persistence across plane flips ──

describe('State persistence via planeStateRef', () => {
  it('persists sorting state to planeStateRef', async () => {
    const ref = makePlaneStateRef()
    renderWithProviders(<SessionsTab planeStateRef={ref} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    // Default sort state should be written to the ref
    expect(ref.current.sessions).toBeDefined()
    expect(ref.current.sessions!.sorting).toEqual([{ id: 'rssMb', desc: true }])
  })

  it('restores state from planeStateRef on mount', async () => {
    const ref = makePlaneStateRef()
    ref.current.sessions = {
      sorting: [{ id: 'cpuCores', desc: false }],
      groupBy: 'none',
      filter: 'debug',
      visibility: { share: false, channel: false },
    }
    renderWithProviders(<SessionsTab planeStateRef={ref} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    // The filter input should reflect the saved filter
    const filterInput = screen.getByPlaceholderText(/filter/i)
    expect(filterInput).toHaveValue('debug')
  })
})

// ── Finding 4: Columns popover dismissal ──

describe('Columns popover dismissal', () => {
  it('closes on Escape and returns focus to trigger', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    // Open the picker
    const colsBtn = screen.getAllByRole('button').find(b => b.getAttribute('aria-haspopup') !== null)!
    fireEvent.click(colsBtn)
    expect(colsBtn.getAttribute('aria-expanded')).toBe('true')
    // Press Escape
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => {
      expect(colsBtn.getAttribute('aria-expanded')).toBe('false')
    })
    expect(document.activeElement).toBe(colsBtn)
  })

  it('closes on outside press', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    // Open the picker
    const colsBtn = screen.getAllByRole('button').find(b => b.getAttribute('aria-haspopup') !== null)!
    fireEvent.click(colsBtn)
    // Await the panel, then flush a macrotask: Radix attaches its outside-press
    // listener in a setTimeout(0) after open, so a synchronous press would land
    // before the listener exists and be silently ignored.
    await screen.findByRole('dialog')
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(colsBtn.getAttribute('aria-expanded')).toBe('true')
    // A real outside press is pointerdown followed by click; Radix defers the
    // dismissal of a button-0 press until the click lands.
    fireEvent.pointerDown(document.body)
    fireEvent.click(document.body)
    await waitFor(() => {
      expect(colsBtn.getAttribute('aria-expanded')).toBe('false')
    })
  })

  it('has aria-haspopup on the trigger button', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const colsBtn = screen.getAllByRole('button').find(b => b.getAttribute('aria-haspopup') !== null)!
    expect(colsBtn.getAttribute('aria-haspopup')).toBe('dialog')
  })
})

// ── Issue 2843: focus management and scroll anchoring ──

describe('Columns popover focus and anchoring', () => {
  /** Rect helper: the trigger button anchored at a given viewport top. */
  function rectAt(top: number): DOMRect {
    return {
      x: 500, y: top, top, bottom: top + 24, left: 500, right: 580,
      width: 80, height: 24, toJSON: () => ({}),
    } as DOMRect
  }

  it('moves focus inside the dialog on open', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const colsBtn = screen.getAllByRole('button').find(b => b.getAttribute('aria-haspopup') !== null)!
    fireEvent.click(colsBtn)
    const dialog = await screen.findByRole('dialog')
    await waitFor(() => {
      expect(dialog.contains(document.activeElement)).toBe(true)
    })
  })

  it('repositions the panel when the page scrolls while open', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const colsBtn = screen.getAllByRole('button').find(b => b.getAttribute('aria-haspopup') !== null)!
    // Anchor the trigger at a known viewport position before opening.
    let top = 100
    colsBtn.getBoundingClientRect = () => rectAt(top)
    fireEvent.click(colsBtn)
    await screen.findByRole('dialog')
    const wrapper = document.querySelector('[data-radix-popper-content-wrapper]') as HTMLElement
    expect(wrapper).not.toBeNull()
    // Wait for the initial position pass to land.
    await waitFor(() => {
      expect(wrapper.style.transform).toContain('translate')
    })
    // Coupling note: this parses Floating UI's transform serialization
    // (translate/translate3d). Assert parseability ONCE here so a dependency
    // bump that changes the format fails loudly, not as a waitFor timeout.
    const parseY = (transform: string) => {
      const m = /translate(?:3d)?\(([^,]+),\s*(-?[\d.]+)px/.exec(transform)
      return m ? Number(m[2]) : null
    }
    const yBefore = parseY(wrapper.style.transform)
    expect(yBefore, `unparseable popper transform: ${wrapper.style.transform}`).not.toBeNull()
    // A 40px scroll moves the anchor up; the panel must follow, not float away.
    // The exact y depends on which side Floating UI placed the panel, so assert
    // the delta: it must track the anchor's 40px shift.
    top = 60
    fireEvent.scroll(window)
    await waitFor(() => {
      expect(parseY(wrapper.style.transform)).toBe(yBefore! - 40)
    })
  })
})

// ── Finding 5: Column header InfoTips ──

describe('Column header InfoTips for CPU and MCP stubs', () => {
  it('renders MCP stubs header with the full label', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const headers = screen.getAllByRole('columnheader')
    const headerTexts = headers.map(h => h.textContent)
    // Should say "MCP stubs" not just "Stubs"
    expect(headerTexts.join(' ')).toContain('MCP stubs')
  })

  it('renders CPU (cores) header clarifying the unit', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('Debugging session')).toBeInTheDocument()
    })
    const headers = screen.getAllByRole('columnheader')
    const headerTexts = headers.map(h => h.textContent)
    expect(headerTexts.join(' ')).toContain('CPU (cores)')
  })
})

// ── Finding 7: Empty state hint text ──

describe('Empty state description (finding 7b)', () => {
  it('provides guidance on what populates the table', async () => {
    mockSessionsMemory.mockResolvedValue({
      sessions: [],
      tasks: [],
      totals: { rss_mb: 0, runtimes: 0, host_mb: 16384, host_pct: 0, rss_is_upper_bound: false, lineage_over_cap: false, lineage_cap: 4096 },
      history: [],
    })
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByTestId('empty-state')).toBeInTheDocument()
    })
    // The description prop renders additional text in the empty state
    const state = screen.getByTestId('empty-state')
    expect(state.textContent).toContain('chat')
  })
})

// ── Footer total: everything the product runs, and its breakdown ──

function withBreakdown() {
  const payload = defaultPayload()
  return {
    ...payload,
    totals: {
      ...payload.totals,
      breakdown: {
        total_mb: 6930,
        host_pct: 14.1,
        partial: false,
        categories: [
          { id: 'sessions', mb: 704, procs: 23, top: [{ name: 'node', procs: 1, mb: 235 }] },
          { id: 'warm_pool', mb: 1430, procs: 46, top: [{ name: 'node', procs: 2, mb: 470 }, { name: 'python3.12', procs: 12, mb: 360 }] },
          { id: 'gateway', mb: 1360, procs: 1, top: [] },
          { id: 'desktop', mb: 3436, procs: 6, top: [] },
        ],
      },
    },
  }
}

describe('Footer memory total', () => {
  it('totals everything the product runs, not only the sessions, and says its share of the host', async () => {
    mockSessionsMemory.mockResolvedValue(withBreakdown())
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    const trigger = await screen.findByRole('button', { name: '6.77 GB. Show the parts of this total' })
    expect(trigger.textContent).toBe('6.77')
    // The share follows the whole-product total, not the sessions' 4.3%.
    expect(screen.getByText('14.1%')).toBeInTheDocument()
  })

  it('opens the breakdown by part from the total', async () => {
    mockSessionsMemory.mockResolvedValue(withBreakdown())
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    fireEvent.click(await screen.findByRole('button', { name: '6.77 GB. Show the parts of this total' }))
    const pool = await screen.findByTestId('memory-breakdown-warm_pool')
    expect(pool.textContent).toContain('Warm pool')
    expect(pool.textContent).toContain('1,430.0MB')
    expect(pool.textContent).toContain('python3.12 ×12')
    expect(screen.getByTestId('memory-breakdown-desktop').textContent).toContain('Desktop app')
    expect(screen.getByText('6.77 GB in total')).toBeInTheDocument()
  })

  it('falls back to the sessions total, as plain text, for a gateway that sends no breakdown', async () => {
    renderWithProviders(<SessionsTab planeStateRef={makePlaneStateRef()} />)
    await waitFor(() => {
      expect(screen.getByText('0.69')).toBeInTheDocument()
    })
    expect(screen.queryByRole('button', { name: /Show the parts of this total/ })).toBeNull()
    expect(screen.getByText('4.3%')).toBeInTheDocument()
  })
})

describe('channel labels', () => {
  it('names the channel groups instead of printing the raw channel ids', async () => {
    mockSessionsMemory.mockResolvedValue(defaultPayload())
    const ref = makePlaneStateRef()
    ref.current = { sessions: { sorting: [], groupBy: 'channel', filter: '', visibility: {} } }
    renderWithProviders(<SessionsTab planeStateRef={ref} />)
    expect((await screen.findAllByText(/^Dashboard/)).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/^Cron/).length).toBeGreaterThan(0)
    expect(screen.queryByText(/^dashboard/)).toBeNull()
  })
})
