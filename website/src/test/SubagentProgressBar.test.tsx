import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import chatReducer, { setActiveSlot, sseSubagentSpawn, sseSubagentPending, sseSubagentQueued, reconcileSubagentQueuedFromSlots, sseSubagentDone, sseSubagentTool, sseSubagentStalled, subagentReplayTruncated, clearTerminalSubagents } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

vi.mock('../api/client', () => ({
  api: {
    spawnDelete: vi.fn().mockResolvedValue({}),
    spawnStopAll: vi.fn().mockResolvedValue({}),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
  },
}))

import SubagentProgressBar from '../pages/chat/SubagentProgressBar'
import { api } from '../api/client'
import { OVERLAY_Z_MAX } from '../lib/themeDecorLayer'

const SLOT = 'test-slot'

/** Build a store with `running` running agents + optionally one pending agent, all in SLOT. */
function makeStore(running: string[], pending?: string) {
  const store = configureStore({
    reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer },
  })
  store.dispatch(setActiveSlot(SLOT))
  running.forEach(id => store.dispatch(sseSubagentSpawn({ slot: SLOT, id, task: `task ${id}`, agent: `agent-${id}` })))
  if (pending) store.dispatch(sseSubagentPending({ slot: SLOT, id: pending, task: `task ${pending}`, approval_id: `appr-${pending}` }))
  return store
}

function renderBar(store: ReturnType<typeof makeStore>) {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={store}>
        <SubagentProgressBar slot={SLOT} />
      </Provider>
    </QueryClientProvider>,
  )
}

describe('SubagentProgressBar — in-chat stop controls', () => {
  beforeEach(() => vi.clearAllMocks())

  it('stops a single running agent from its per-row button (excludes pending from stop-all)', () => {
    // 1 running + 1 pending: only the running agent is stoppable.
    renderBar(makeStore(['a1'], 'p1'))
    // Header reflects the total active count (running + pending).
    // Exactly one per-row stop button (the running agent, not the pending one).
    const rowStops = screen.getAllByLabelText(/^Stop subagent/)
    expect(rowStops).toHaveLength(1)
    fireEvent.click(rowStops[0])
    expect(api.spawnDelete).toHaveBeenCalledTimes(1)
    expect(api.spawnDelete).toHaveBeenCalledWith('a1')
  })

  it('"Stop all" sends one session-scoped bulk stop for running work', async () => {
    renderBar(makeStore(['a1', 'a2'], 'p1'))
    fireEvent.click(screen.getByLabelText('Stop all'))
    await waitFor(() => expect(api.spawnStopAll).toHaveBeenCalledTimes(1))
    expect(api.spawnStopAll).toHaveBeenCalledWith(SLOT)
    expect(api.spawnDelete).not.toHaveBeenCalled()
  })

  it('labels the header stop control "Stop" (not "Stop all") when exactly one agent is stoppable', () => {
    renderBar(makeStore(['a1']))
    expect(screen.getByLabelText('Stop running subagent')).toBeInTheDocument()
    expect(screen.queryByLabelText('Stop all running subagents')).not.toBeInTheDocument()
  })

  it('offers no Stop control when the only sub-agents are engine-run (native) children', () => {
    // KAS engine sub-agents stop with the turn's Stop; stop-all reaches only
    // Kiro Crew's own, so a control here would answer "stopped 0".
    renderBar(makeStore(['native:sess-x', 'native:sess-y']))
    expect(screen.queryByRole('button', { name: /stop/i })).not.toBeInTheDocument()
    expect(api.spawnStopAll).not.toHaveBeenCalled()
  })

  it('excludes native (nested) kiro-cli subagents from the count and rows so it matches "spawned N"', async () => {
    // 2 top-level managed agents + 2 native:* nested agents surfaced from the
    // kiro-cli list_update. The chip must show only the 2 managed ones.
    renderBar(makeStore(['a1', 'a2', 'native:sess-x', 'native:sess-y']))
    // Running histogram counts managed only.
    expect(screen.getByTestId('subagent-running-count')).toHaveTextContent('2')
    // Exactly two rows, both managed; no native task rows.
    const rows = screen.getAllByTestId('subagent-row')
    expect(rows).toHaveLength(2)
    // "Stop all" delegates the managed running/queue scope to the backend;
    // native nested cards are not part of SubagentManager.
    fireEvent.click(screen.getByLabelText('Stop all'))
    await waitFor(() => expect(api.spawnStopAll).toHaveBeenCalledTimes(1))
    expect(api.spawnStopAll).toHaveBeenCalledWith(SLOT)
    expect(api.spawnDelete).not.toHaveBeenCalled()
  })

  it('renders no stop controls when every active agent is pending (stoppableCount === 0)', () => {
    renderBar(makeStore([], 'p1'))
    // The pending agent still shows in the header, but offers no stop affordance.
    expect(screen.queryByLabelText(/^Stop/)).toBeNull()
    expect(api.spawnDelete).not.toHaveBeenCalled()
  })
})

describe('SubagentProgressBar — queued / waiting count', () => {
  beforeEach(() => vi.clearAllMocks())

  it('mounts on a queued-only wave (no running agents yet) and shows the waiting count', () => {
    // Nothing has started (no subagent_spawn) — the wave is only queued.
    // The chip must still appear so the user gets an immediate signal.
    const store = makeStore([])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 5 }))
    renderBar(store)
    const queued = screen.getByTestId('subagent-queued-count')
    expect(queued).toBeInTheDocument()
    expect(queued.textContent).toContain('5')
    // running count is present and zero
    expect(screen.getByTestId('subagent-running-count').textContent).toContain('0')
  })

  it('stays mounted across the staggered ramp when running momentarily hits zero but agents remain queued', () => {
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 3 }))
    // The only running agent finishes, but 3 are still queued.
    store.dispatch(sseSubagentDone({ slot: SLOT, id: 'a1', elapsed: 2, outcome: 'completed' }))
    renderBar(store)
    // Chip is still present (did not unmount) and shows the waiting count.
    expect(screen.getByTestId('subagent-histogram')).toBeInTheDocument()
    expect(screen.getByTestId('subagent-queued-count').textContent).toContain('3')
  })

  it('offers Stop all for a queued-only wave and stops the queue by slot', async () => {
    const store = makeStore([])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 3 }))
    renderBar(store)
    fireEvent.click(screen.getByLabelText('Stop all'))
    await waitFor(() => expect(api.spawnStopAll).toHaveBeenCalledTimes(1))
    expect(api.spawnStopAll).toHaveBeenCalledWith(SLOT)
  })

  it('hides the waiting segment once the queue drains to zero', () => {
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 2 }))
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 0 }))
    renderBar(store)
    expect(screen.queryByTestId('subagent-queued-count')).toBeNull()
  })

  it('unmounts entirely when nothing is running and nothing is queued', () => {
    const store = makeStore([])
    const { container } = renderBar(store)
    expect(container).toBeEmptyDOMElement()
  })
})

// Ported from kyleseaman's #13921 (the REST-poll reconcile), re-pointed at the
// `slots` push that now carries the gateway's published depth.
describe('SubagentProgressBar — a slots push reconciles a stale queued count', () => {
  beforeEach(() => vi.clearAllMocks())

  it('clears a stale queued count and unmounts the chip when the push says 0', () => {
    // The symptom: "running 0, queued 1" with Stop all, while the gateway holds
    // nothing for this parent. The count comes from subagent_queued frames, so
    // one left non-zero stays until something corrects it.
    const store = makeStore([])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 1 }))
    const { container } = renderBar(store)
    expect(screen.getByTestId('subagent-queued-count').textContent).toContain('1')

    act(() => { store.dispatch(reconcileSubagentQueuedFromSlots([{ key: SLOT, subagents_queued: 0 }])) })

    expect(store.getState().chat.subagentQueued[SLOT]).toBeUndefined()
    expect(container).toBeEmptyDOMElement()
  })

  it('leaves the queued count alone when the row does not report one', () => {
    // A `slot_patch` row, or an older gateway: no field is not a 0.
    const store = makeStore([])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 2 }))
    renderBar(store)
    act(() => { store.dispatch(reconcileSubagentQueuedFromSlots([{ key: SLOT }])) })
    expect(store.getState().chat.subagentQueued[SLOT]).toBe(2)
  })

  it('keeps a cron-born tab\'s real queued count across a push', () => {
    // A cron-born tab is named `cron-<id>` while its runs publish under
    // `cron:<id>[:<run>]`. The gateway routes each published depth to the tab its
    // frames reach (test_published_queue_depth.py pins that half), so the row
    // carries the real depth under the TAB key and the chip keeps it.
    const CRON_SLOT = 'cron-job-7'
    const store = configureStore({
      reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer },
    })
    store.dispatch(setActiveSlot(CRON_SLOT))
    store.dispatch(sseSubagentQueued({ slot: CRON_SLOT, queued: 2 }))
    const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <Provider store={store}>
          <SubagentProgressBar slot={CRON_SLOT} />
        </Provider>
      </QueryClientProvider>,
    )
    act(() => {
      store.dispatch(reconcileSubagentQueuedFromSlots([
        { key: CRON_SLOT, subagents_queued: 2 },
        { key: 'dashboard-other', subagents_queued: 0 },
      ]))
    })
    expect(store.getState().chat.subagentQueued[CRON_SLOT]).toBe(2)
    expect(screen.getByTestId('subagent-queued-count').textContent).toContain('2')
  })
})

describe('SubagentProgressBar — overlay stacking', () => {
  beforeEach(() => vi.clearAllMocks())

  // Theme-experience overlays portal into the shell's decor slot, pinned at
  // OVERLAY_Z_MAX (lib/themeDecorLayer.ts) — the chip shares that stacking
  // context, so its z must sit strictly above the ceiling for no theme to paint
  // over an active wave. Read the constant rather than restating it: a restated
  // number is exactly the drift #7377 was about.
  it('elevates the wave chip above the theme-overlay ceiling (relative + z-[46])', () => {
    const { container } = renderBar(makeStore(['a1']))
    const wrapper = container.firstChild as HTMLElement
    expect(wrapper).toHaveClass('relative')
    const z = Number(/\bz-\[(\d+)\]/.exec(wrapper.className)?.[1])
    expect(z).toBe(46)
    expect(z).toBeGreaterThan(OVERLAY_Z_MAX)
  })
})

describe('sseSubagentQueued reducer', () => {
  function freshStore() {
    const store = configureStore({
      reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer },
    })
    store.dispatch(setActiveSlot(SLOT))
    return store
  }

  it('stores the queued count keyed by slot', () => {
    const store = freshStore()
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 4 }))
    expect(store.getState().chat.subagentQueued[SLOT]).toBe(4)
  })

  it('deletes the entry when count reaches zero (keeps the map clean)', () => {
    const store = freshStore()
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 4 }))
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 0 }))
    expect(store.getState().chat.subagentQueued[SLOT]).toBeUndefined()
  })

  it('a slots push keeps the wait label while rows still wait, and clears it at 0', () => {
    const store = freshStore()
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 3, reason: 'low_memory' }))
    store.dispatch(reconcileSubagentQueuedFromSlots([{ key: SLOT, subagents_queued: 2 }]))
    expect(store.getState().chat.subagentQueued[SLOT]).toBe(2)
    expect(store.getState().chat.subagentQueuedReason[SLOT]?.reason).toBe('low_memory')
    store.dispatch(reconcileSubagentQueuedFromSlots([{ key: SLOT, subagents_queued: 0 }]))
    expect(store.getState().chat.subagentQueued[SLOT]).toBeUndefined()
    expect(store.getState().chat.subagentQueuedReason[SLOT]).toBeUndefined()
  })

  it('a slots push restores a count the client never heard, and ignores garbage', () => {
    const store = freshStore()
    store.dispatch(reconcileSubagentQueuedFromSlots([{ key: SLOT, subagents_queued: 2.9 }]))
    expect(store.getState().chat.subagentQueued[SLOT]).toBe(2)
    store.dispatch(reconcileSubagentQueuedFromSlots([
      { key: SLOT, subagents_queued: 'x' as unknown as number },
      { key: '__proto__', subagents_queued: 5 },
    ]))
    expect(store.getState().chat.subagentQueued[SLOT]).toBe(2)
    expect(Object.prototype.hasOwnProperty.call(store.getState().chat.subagentQueued, '__proto__')).toBe(false)
  })

  it('clamps negative / garbage payloads to a non-negative integer', () => {
    const store = freshStore()
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: -3 as unknown as number }))
    expect(store.getState().chat.subagentQueued[SLOT]).toBeUndefined()
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 2.9 }))
    expect(store.getState().chat.subagentQueued[SLOT]).toBe(2)
  })
})

/** The wave chip is CHROME: prose and labels must follow the user's Font Family
 *  choice (`--font-body`), while the code-shaped fragments keep monospace
 *  explicitly. Tailwind's `font-mono` resolves to `var(--mono)`, which the Font
 *  Family setting never writes — so any `font-mono` on a prose element pins
 *  JetBrains Mono regardless of the setting, and that is what these assert
 *  against. The class is the observable here (jsdom applies no stylesheet), so
 *  each case checks the class on the SPECIFIC element that renders the text. */
describe('SubagentProgressBar — chrome follows the Font Family setting', () => {
  beforeEach(() => vi.clearAllMocks())

  it('keeps prose chrome off font-mono while the tree glyph and counter keep it', () => {
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentTool({ slot: SLOT, id: 'a1', tool: 'gh pr list --state all', tool_count: 5 }))
    const { container } = renderBar(store)

    // The task-preview row: prose, must inherit --font-body.
    const row = screen.getByLabelText(/^Open task a1 in subagents sidebar$/)
    expect(row.className).not.toContain('font-mono')

    // The histogram header's own container is prose/labels too.
    const header = screen.getByTestId('subagent-histogram').parentElement!
    expect(header.className).not.toContain('font-mono')

    // Box-drawing glyph: mono, so `├─` and `└─` keep one advance width.
    const glyph = [...container.querySelectorAll('span')].find(s => s.textContent === '└─')
    expect(glyph).toBeTruthy()
    expect(glyph!.className).toContain('font-mono')

    // Elapsed / tool counter: mono + tabular-nums so the column does not jitter.
    // Anchored match — the enclosing flex row's textContent also ENDS with this,
    // so an unanchored regex picks up the wrapper instead of the counter itself.
    const counter = [...container.querySelectorAll('span')].find(s => /^\d+s · 5 tools$/.test(s.textContent || ''))
    expect(counter).toBeTruthy()
    expect(counter!.className).toContain('font-mono')

    // The tool command IS code.
    const cmd = [...container.querySelectorAll('span')].find(s => s.textContent === '→ gh pr list --state all')
    expect(cmd).toBeTruthy()
    expect(cmd!.className).toContain('font-mono')
  })

  it('monospaces the tool name on the STALLED path too, matching the running path', () => {
    // Regression guard: the stalled line interpolates the same `lastTool` value
    // as the running line. Each path must monospace it itself, since the row
    // does not supply mono.
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentTool({ slot: SLOT, id: 'a1', tool: 'npx vitest run', tool_count: 3 }))
    store.dispatch(sseSubagentStalled({ slot: SLOT, id: 'a1', stalled: true }))
    const { container } = renderBar(store)

    // The tool name is now its OWN span, interpolated into a single translated
    // sentence rather than glued together with a hardcoded English " at " --
    // so the fragment holds the bare value, not the value plus its preposition.
    // The requirement being guarded is unchanged: this value renders mono.
    const toolFragment = [...container.querySelectorAll('span')]
      .find(s => s.textContent === 'npx vitest run')
    expect(toolFragment).toBeTruthy()
    expect(toolFragment!.className).toContain('font-mono')

    // The surrounding stalled prose is NOT monospaced.
    expect(toolFragment!.parentElement!.className).not.toContain('font-mono')
    // And the sanitised value is still what gets rendered — the whole line reads
    // as one sentence with exactly one space before `at`.
    expect(toolFragment!.parentElement!.textContent).toContain('at npx vitest run')
  })

  it('hedges the stalled copy and shows the IDLE span, not total elapsed', () => {
    // The watchdog observes an ABSENCE of stream events, which a slow silent
    // tool also produces — so the row must not assert a stall, and the number
    // beside the warning must be the idle span that justifies it (the row's
    // other figure, `elapsed`, is total runtime and is a different number).
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentTool({ slot: SLOT, id: 'a1', tool: 'Reading retrieval.py:1', tool_count: 7 }))
    store.dispatch(sseSubagentStalled({
      slot: SLOT, id: 'a1', stalled: true, idle_secs: 196,
    }))
    const { container } = renderBar(store)

    const warn = [...container.querySelectorAll('span.text-warn')]
      .find(s => s.textContent?.includes('possibly stalled') && !s.closest('[data-testid="subagent-histogram"]'))
    expect(warn).toBeTruthy()
    expect(warn!.textContent).toContain('no activity for 196s')
    // Hedged, not asserted: the bare "stalled ... — no activity" wording is gone.
    expect(warn!.textContent).not.toMatch(/(^|[^y] )stalled at/)
  })

  it('advances the idle figure while stalled instead of freezing it', async () => {
    // The backend emits `idle_secs` ONCE on the stalled transition. Rendering it
    // verbatim would freeze at that value beside the live elapsed counter, so a
    // subagent wedged for 20 minutes would still read "no activity for 196s" —
    // a milder form of the contradiction this row exists to remove.
    vi.useFakeTimers()
    try {
      const store = makeStore(['a1'])
      store.dispatch(sseSubagentTool({ slot: SLOT, id: 'a1', tool: 'sleep 600', tool_count: 1 }))
      store.dispatch(sseSubagentStalled({ slot: SLOT, id: 'a1', stalled: true, idle_secs: 196 }))
      const { container } = renderBar(store)

      const idleText = () => [...container.querySelectorAll('span.text-warn')]
        .find(s => s.textContent?.includes('possibly stalled') && !s.closest('[data-testid="subagent-histogram"]'))?.textContent ?? ''
      expect(idleText()).toContain('no activity for 196s')

      // Two 1Hz ticks later the figure has moved with the clock.
      // Advance ONE tick per act() flush. The component's 1Hz tick is a toggle
      // (`setTick(n => 1 - n)`), so jumping two intervals inside a single flush
      // lands back on the original value and React bails out of the re-render —
      // an artifact of batching, not a product bug (real ticks arrive singly).
      await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      expect(idleText()).toContain('no activity for 197s')
      await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      expect(idleText()).toContain('no activity for 198s')
    } finally {
      vi.useRealTimers()
    }
  })

  it('falls back to the plain no-activity wording when no idle span was sent', () => {
    // Reconnect replays from a pre-upgrade gateway carry no idle_secs; the row
    // must still render hedged copy rather than a bare "196s"-shaped gap.
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentStalled({ slot: SLOT, id: 'a1', stalled: true }))
    const { container } = renderBar(store)
    const warn = [...container.querySelectorAll('span.text-warn')]
      .find(s => s.textContent?.includes('possibly stalled') && !s.closest('[data-testid="subagent-histogram"]'))
    expect(warn).toBeTruthy()
    expect(warn!.textContent).toContain('no activity')
    expect(warn!.textContent).not.toContain('no activity for')
  })
})

describe('SubagentProgressBar — collapse toggle', () => {
  beforeEach(() => { vi.clearAllMocks(); try { localStorage.clear() } catch { /* not available in this env */ } })

  it('defaults to expanded, showing the agent list', () => {
    renderBar(makeStore(['a1', 'a2']))
    // Open state offers the collapse affordance.
    expect(screen.getByLabelText('Collapse subagent list')).toBeInTheDocument()
    // The list container is not hidden.
    const listContainer = screen.getAllByTestId('subagent-row')[0].parentElement!
    expect(listContainer.className).not.toContain('hidden')
  })

  it('collapsing hides the list while keeping the count + Stop all in the header', () => {
    renderBar(makeStore(['a1', 'a2']))
    fireEvent.click(screen.getByLabelText('Collapse subagent list'))
    // Affordance flips to expand.
    expect(screen.getByLabelText('Expand subagent list')).toBeInTheDocument()
    // The list container is now hidden (rows stay in the DOM, just not shown).
    const listContainer = screen.getAllByTestId('subagent-row')[0].parentElement!
    expect(listContainer.className).toContain('hidden')
    // Header still carries the running count and the stop-all control.
    expect(screen.getByTestId('subagent-running-count')).toHaveTextContent('2')
    expect(screen.getByLabelText('Stop all')).toBeInTheDocument()
  })

  it('lets "Stop all" work while collapsed', async () => {
    renderBar(makeStore(['a1', 'a2']))
    fireEvent.click(screen.getByLabelText('Collapse subagent list'))
    fireEvent.click(screen.getByLabelText('Stop all'))
    await waitFor(() => expect(api.spawnStopAll).toHaveBeenCalledTimes(1))
    expect(api.spawnStopAll).toHaveBeenCalledWith(SLOT)
  })
})

describe('SubagentProgressBar — why the queued agents wait', () => {
  it('renders the deferral sentence as visible text, not only in the tooltip', () => {
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 1, reason: 'low_memory', available_gb: 3.2, required_gb: 4.5 }))
    renderBar(store)
    const line = screen.getByTestId('subagent-wait-reason')
    expect(line.textContent).toContain('free up memory to continue')
    expect(line.className).toContain('text-warn')
    expect(screen.getByTestId('subagent-queued-count').getAttribute('title')).toBe(line.textContent)
  })

  it('says free memory is unknown, not "0 free", when the cgroup usage is unreadable', () => {
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentQueued({
      slot: SLOT, queued: 1, reason: 'low_memory', required_gb: 4.5, cause: 'cgroup_usage_unreadable',
    }))
    renderBar(store)
    const line = screen.getByTestId('subagent-wait-reason')
    expect(line.textContent).toContain('free memory is unknown')
    expect(line.textContent).not.toMatch(/free now|not enough free memory/)
  })

  it('says the free-memory check did not answer, not that memory is short, when the read timed out', () => {
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentQueued({
      slot: SLOT, queued: 1, reason: 'low_memory', required_gb: 8.3, cause: 'host_read_unanswered',
    }))
    renderBar(store)
    const line = screen.getByTestId('subagent-wait-reason')
    expect(line.textContent).toContain('the free-memory check did not answer in time')
    expect(line.textContent).not.toMatch(/free now|not enough free memory|free up memory/)
  })

  it('renders no extra line for a bare count (older gateway) or the capacity wait', () => {
    const store = makeStore(['a1'])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 2 }))
    renderBar(store)
    expect(screen.queryByTestId('subagent-wait-reason')).toBeNull()
    expect(screen.getByTestId('subagent-queued-count').getAttribute('title'))
      .toBe('Waiting to start — queued behind the concurrency limit')
  })
})

describe('SubagentProgressBar — expand renders no empty body', () => {
  beforeEach(() => { vi.clearAllMocks(); try { localStorage.clear() } catch { /* not available in this env */ } })

  it('renders no rows body when the chip is mounted only on a queued count', () => {
    // The second bug in the report: expanding the chip while running===0 (only a
    // queued tally) added vertical whitespace with nothing in it, because the
    // rows body carried its px-3 pb-2 padding around an empty list. There must be
    // no such body — the header (count + Stop all) stands alone.
    const store = makeStore([])
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 1 }))
    renderBar(store)
    // Header is present…
    expect(screen.getByTestId('subagent-queued-count')).toBeInTheDocument()
    // …but no row exists and no empty padded body is rendered.
    expect(screen.queryAllByTestId('subagent-row')).toHaveLength(0)
    expect(screen.queryByTestId('subagent-overflow-row')).toBeNull()
  })

  it('still renders the rows body when there is a running agent to show', () => {
    renderBar(makeStore(['a1']))
    expect(screen.getAllByTestId('subagent-row')).toHaveLength(1)
  })
})

describe('SubagentProgressBar — elapsed figure (#19930)', () => {
  beforeEach(() => vi.clearAllMocks())

  it.each([
    [4_000, '4s'],
    [909_000, '15m 9s'],
    [4_031_000, '1h 7m 11s'],
  ])('renders %i ms of runtime as %s, not raw seconds', (runMs, shown) => {
    const t0 = 1_700_000_000_000
    const now = vi.spyOn(Date, 'now').mockReturnValue(t0)
    try {
      const store = makeStore(['a1'])
      now.mockReturnValue(t0 + runMs)
      renderBar(store)
      const row = screen.getByTestId('subagent-row')
      expect(row.textContent).toContain(shown)
      if (runMs >= 60_000) expect(row.textContent).not.toContain(`${Math.round(runMs / 1000)}s`)
    } finally {
      now.mockRestore()
    }
  })
})

describe('SubagentProgressBar — overflow row', () => {
  beforeEach(() => { vi.clearAllMocks(); try { localStorage.clear() } catch { /* not available in this env */ } })

  // The row's accessible name comes from the catalog with a plural count, so a
  // translated UI does not announce it in English and one extra agent reads as one.
  it('names the hidden agents with a plural-aware catalog string', () => {
    renderBar(makeStore(Array.from({ length: 10 }, (_, i) => `a${i}`)))
    expect(screen.getByTestId('subagent-overflow-row'))
      .toHaveAttribute('aria-label', 'Show 2 more running subagents in the sidebar')
  })

  it('says subagent, not subagents, for one hidden agent', () => {
    renderBar(makeStore(Array.from({ length: 9 }, (_, i) => `a${i}`)))
    expect(screen.getByTestId('subagent-overflow-row'))
      .toHaveAttribute('aria-label', 'Show 1 more running subagent in the sidebar')
  })
})

/**
 * The histogram icons are aria-hidden, so a screen reader heard "1 1 1 1" with no
 * meaning. Each count hides its bare digit and carries sr-only words instead.
 */
describe('SubagentProgressBar — histogram counts speak in words', () => {
  it('labels each count and hides the bare digit', () => {
    const store = makeStore(['a1', 'a2', 'a3', 'a4'])
    store.dispatch(sseSubagentDone({ slot: SLOT, id: 'a2', elapsed: 1, outcome: 'completed' }))
    store.dispatch(sseSubagentDone({ slot: SLOT, id: 'a3', elapsed: 1, outcome: 'failed' }))
    store.dispatch(sseSubagentDone({ slot: SLOT, id: 'a4', elapsed: 1, outcome: 'stopped' }))
    store.dispatch(sseSubagentQueued({ slot: SLOT, queued: 2 }))
    renderBar(store)
    const words: Record<string, string> = {
      'subagent-running-count': '1 agent running',
      'subagent-queued-count': '2 agents queued',
      'subagent-done-count': '1 agent done',
      'subagent-failed-count': '1 agent failed',
      'subagent-stopped-count': '1 agent stopped',
    }
    for (const [id, text] of Object.entries(words)) {
      const chip = screen.getByTestId(id)
      expect(chip.querySelector('.sr-only')?.textContent).toBe(text)
      expect(chip.querySelector('span[aria-hidden="true"]')?.textContent).toMatch(/^\d+$/)
    }
  })

  it('counts a rejected start as rejected, not as stopped', () => {
    const store = makeStore(['a1', 'a2'])
    store.dispatch(sseSubagentDone({ slot: SLOT, id: 'a2', elapsed: 0, outcome: 'stopped', start_rejected: true }))
    renderBar(store)
    expect(screen.getByTestId('subagent-rejected-count').textContent).toBe(' 1 Rejected')
    expect(screen.queryByTestId('subagent-stopped-count')).toBeNull()
  })

  it('labels the awaiting count', () => {
    renderBar(makeStore(['a1'], 'p1'))
    expect(screen.getByTestId('subagent-awaiting-count').querySelector('.sr-only')?.textContent)
      .toBe('1 agent waiting for approval')
  })
})

describe('SubagentProgressBar — finished runs the reload left out', () => {
  /** One running agent keeps the chip mounted; two finished ones give it a done count. */
  function cutStore() {
    const store = makeStore(['a1'])
    for (const id of ['d1', 'd2']) {
      store.dispatch(sseSubagentSpawn({ slot: SLOT, id, task: `task ${id}`, agent: 'kirocrew' }))
      store.dispatch(sseSubagentDone({ slot: SLOT, id, elapsed: 1, outcome: 'completed' }))
    }
    return store
  }
  const header = () => screen.getByTestId('subagent-histogram')

  it('says how many older runs are not shown, right after the done count', () => {
    const store = cutStore()
    store.dispatch(subagentReplayTruncated({ slots: { [SLOT]: { n: 61, at_least: false } } }))
    renderBar(store)
    const note = screen.getByTestId('subagent-replay-cut')
    expect(note).toHaveTextContent('+61 older not shown')
    expect(note.previousElementSibling).toBe(screen.getByTestId('subagent-done-count'))
    expect(screen.getByTestId('subagent-done-count')).toHaveTextContent('2')
  })

  it('states a floor without a number and without calling the runs older', () => {
    const store = cutStore()
    store.dispatch(subagentReplayTruncated({ slots: { [SLOT]: { n: 7, at_least: true } } }))
    renderBar(store)
    const note = screen.getByTestId('subagent-replay-cut')
    expect(note).toHaveTextContent('Some finished runs not shown')
    expect(note.textContent).not.toMatch(/\d|older/)
  })

  it('renders the header as it does today when nothing was cut', () => {
    const plain = renderBar(cutStore())
    const before = header().outerHTML
    plain.unmount()
    // A cut for another slot, and a zero count for this one, change nothing here.
    const store = cutStore()
    store.dispatch(subagentReplayTruncated({ slots: { [SLOT]: { n: 0, at_least: false }, other: { n: 5, at_least: false } } }))
    renderBar(store)
    expect(screen.queryByTestId('subagent-replay-cut')).not.toBeInTheDocument()
    expect(header().outerHTML).toBe(before)
  })

  it('drops the note on Dismiss done', () => {
    const store = cutStore()
    store.dispatch(subagentReplayTruncated({ slots: { [SLOT]: { n: 61, at_least: false } } }))
    renderBar(store)
    expect(screen.getByTestId('subagent-replay-cut')).toBeInTheDocument()
    act(() => { store.dispatch(clearTerminalSubagents({ slot: SLOT })) })
    expect(screen.queryByTestId('subagent-replay-cut')).not.toBeInTheDocument()
  })
})
