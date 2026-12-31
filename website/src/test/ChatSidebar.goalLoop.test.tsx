/**
 * Chat sidebar goal-loop ("Loop N/M") subtitle:
 * a session in an active auto-nudge loop shows its cycle progress composed with
 * whatever the row would otherwise have said, and gives up the blue "your turn"
 * dot — a loop appends a turn every cycle, so that dot would light permanently
 * and stop meaning anything.
 *
 * Progress comes from chat.goalLoops, keyed by the BARE slot key (autonudge.py
 * `binding_key_for` strips the `dashboard:` prefix). Presence in the map IS
 * "looping": inactive loops are dropped on the way into the store, so a loop
 * that hit max_cycles leaves no residue here. An actively-looping slot also
 * counts as "In progress" for the session filter, like a live workflow run.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { StructuredMonitor } from '../monitoring/automation'

// Render framer-motion elements as plain DOM (jsdom can't run projection).
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children') continue
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  // One component per tag: a fresh type on every read would remount the subtree.
  const byTag = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!byTag.has(tag)) byTag.set(tag, make(tag))
      return byTag.get(tag)
    },
  })
  return {
    motion,
    useReducedMotion: () => false,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
  }
})

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
// Legacy single-lane list (no tag columns) keeps the rows flat + easy to query.
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: () => vi.fn().mockResolvedValue([]),
  }),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import type { RootState } from '../store'
import type { ChatSlot, SubagentActivity } from '../types'
import { expectLoopIcon } from './GoalLoopIconTestUtils'

const UNREAD_DOT_TITLE = 'Agent finished — your turn'

/** Minimal SubagentActivity — subagentCounts only reads `.status`. */
const sa = (status: string) => ({ id: `id-${status}-${Math.random()}`, status } as unknown as SubagentActivity)

function renderSidebar(
  slots: ChatSlot[],
  chat: Record<string, unknown>,
  { activeSlotProp = null, unreadSlots = [] }: { activeSlotProp?: string | null; unreadSlots?: string[] } = {},
) {
  const legacyFixtures = chat.goalLoops as Record<string, { cycle_count: number; max_cycles: number }> | undefined
  const { goalLoops: _legacyFixtures, ...chatState } = chat
  const migratedLegacy = Object.fromEntries(Object.entries(legacyFixtures ?? {}).map(([slotKey, loop]) => [
    slotKey,
    {
      kind: 'legacy_goal_loop', id: `loop-${slotKey}`, slotKey, message: '', idleSecs: 60,
      maxCycles: loop.max_cycles, cycleCount: loop.cycle_count, active: true,
      lastFireAt: 0, stoppedReason: '',
    },
  ]))
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots, updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {},
      ...chatState,
      automations: { ...migratedLegacy, ...((chatState.automations as object) ?? {}) },
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={activeSlotProp} unreadSlots={unreadSlots}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

const structuredMonitor = (overrides: Partial<StructuredMonitor> = {}): StructuredMonitor => ({
  kind: 'structured_monitor', id: 'monitor-1', slotKey: 'k', active: true,
  actionable: true, version: 1, monitorKind: 'github_pull_request', objective: 'review_ready',
  target: 'https://github.com/kirodotdev/KiroCrew/pull/42', cadenceSecs: 300,
  nextProbeAt: 1_800_000_300, wakeInstructions: '',
  budgets: { maxRuntimeSecs: 14_400, maxAgentTurns: 8, maxTokens: 250_000, maxProviderErrors: 3 },
  latest: { classification: 'actionable', reasonCode: 'review_feedback', observedAt: 1_800_000_000, decision: 'wake_actionable' },
  usage: { probes: 5, wakes: 2, agentTurns: 1, inputTokens: 100, outputTokens: 20, providerErrors: 0, tokenUsageKnown: true },
  action: { wakeInFlight: true, wakeDelivery: 'dispatched' }, terminal: null,
  ...overrides,
})

beforeEach(() => localStorage.clear())
afterEach(() => vi.clearAllMocks())

describe('chat sidebar — goal-loop progress subtitle', () => {
  it('shows bounded cycle progress composed with the last message', () => {
    const slots = [{ key: 'k', title: 'loop', running: false, messages: 5, last_message: 'pulled 24/24 halves' }]
    const { container, getByText } = renderSidebar(slots, { goalLoops: { k: { cycle_count: 7, max_cycles: 24 } } })
    expectLoopIcon(container, 7, 24)
    // Composed, not replaced — the last message survives beside the progress.
    expect(getByText(/pulled 24\/24 halves/)).toBeTruthy()
  })

  it('drops the denominator for an unlimited loop (max_cycles === 0)', () => {
    const slots = [{ key: 'k', title: 'loop', running: false, messages: 5 }]
    const { container, queryByText } = renderSidebar(slots, { goalLoops: { k: { cycle_count: 31, max_cycles: 0 } } })
    const icon = container.querySelector('[data-testid="goal-loop-icon"]')
    expect(icon!.getAttribute('aria-label')).toBe('Goal loop · cycle 31 (no cap)')
    expect(icon!.getAttribute('title')).toBe('Goal loop · cycle 31 (no cap)')
    // The count is not visible text any more, with or without a cap.
    expect(queryByText(/Loop · 31/)).toBeNull()
    expect(queryByText(/Loop 31\/0/)).toBeNull()
  })

  it('groups a long-running loop cycle count in the app number format', () => {
    const slots = [{ key: 'k', title: 'loop', running: false, messages: 5 }]
    const { container } = renderSidebar(slots, { goalLoops: { k: { cycle_count: 1234, max_cycles: 0 } } })
    const icon = container.querySelector('[data-testid="goal-loop-icon"]')
    expect(icon!.getAttribute('aria-label')).toBe('Goal loop · cycle 1,234 (no cap)')
  })

  it('is NOT gated on running — a mid-turn loop still shows progress, carrying the live tool status', () => {
    // The case the feature exists for: a looping session is mid-turn most of the
    // time, so gating on !running would hide the indicator almost always.
    const slots = [{ key: 'k', title: 'loop', running: true, messages: 5, last_message: 'stale' }]
    const { container, getByText, queryByText } = renderSidebar(
      slots,
      { activeSlot: 'k', goalLoops: { k: { cycle_count: 3, max_cycles: 24 } }, slotStatusDetail: { k: { kind: 'tool', purpose: 'Reading gateway.log' } } },
      { activeSlotProp: 'k' },
    )
    expectLoopIcon(container, 3, 24)
    expect(getByText(/Reading gateway\.log/)).toBeTruthy()
    expect(queryByText(/stale/)).toBeNull() // live detail wins over last_message
  })

  it('carries the subagent label as its detail when a wave is running', () => {
    const slots = [{ key: 'k', title: 'loop', running: false, messages: 5 }]
    const { container, getByText } = renderSidebar(slots, {
      goalLoops: { k: { cycle_count: 9, max_cycles: 24 } },
      slotActivity: { k: { toolLog: [], subagents: { a: sa('running'), b: sa('running') } } },
    })
    expectLoopIcon(container, 9, 24)
    expect(getByText(/2 agents running/)).toBeTruthy()
  })

  it('is outranked by a pending approval — an owed decision must not read as unattended progress', () => {
    const slots = [{ key: 'k', title: 'loop', running: false, messages: 5, pending_approval: true }]
    const { getByText, queryByText } = renderSidebar(slots, { goalLoops: { k: { cycle_count: 7, max_cycles: 24 } } })
    expect(getByText('Needs approval')).toBeTruthy()
    expect(queryByText('Loop 7/24')).toBeNull()
  })

  it('suppresses the blue "your turn" dot while looping', () => {
    const slots = [{ key: 'k', title: 'loop', running: false, messages: 5, last_message: 'cycle output' }]
    const { queryByTitle } = renderSidebar(
      slots,
      { goalLoops: { k: { cycle_count: 7, max_cycles: 24 } } },
      { unreadSlots: ['k'] },
    )
    expect(queryByTitle(UNREAD_DOT_TITLE)).toBeNull()
  })

  it('keeps the dot and the plain last message when no loop is active', () => {
    // Guards the suppression against over-reach: an unread, idle, loop-free row
    // is exactly the case the dot was built for.
    const slots = [{ key: 'k', title: 'plain', running: false, messages: 5, last_message: 'final answer' }]
    const { getByText, queryByTitle, queryByText } = renderSidebar(slots, {}, { unreadSlots: ['k'] })
    expect(queryByTitle(UNREAD_DOT_TITLE)).toBeTruthy()
    expect(getByText('final answer')).toBeTruthy()
    expect(queryByText(/^Loop/)).toBeNull()
  })

  it('a looping slot passes the "In progress" session filter despite running=false', () => {
    // A loop spends its idle gaps with running=false (turn ended, waiting for
    // the next nudge). The row still says "Loop N/M", so the filter — and its
    // count — must keep surfacing it, mirroring the dynamic-workflow rule.
    // Pre-activate the filter via its persisted toggle (read at mount).
    localStorage.setItem('mc-session-running-only', '1')
    const slots = [
      { key: 'k-loop', title: 'loop session', running: false, messages: 5 },
      { key: 'k-idle', title: 'idle session', running: false, messages: 2 },
    ]
    const { getByText, queryByText } = renderSidebar(
      slots,
      { goalLoops: { 'k-loop': { cycle_count: 10, max_cycles: 40 } } },
    )
    expect(getByText('loop session')).toBeTruthy() // kept: active loop counts as in-progress
    expect(queryByText('idle session')).toBeNull() // filtered out: genuinely idle
  })
})

describe('chat sidebar — structured monitor status', () => {
  it('action-running outranks foreground work and uses the motion pulse path', () => {
    const slots = [{ key: 'k', title: 'monitor', running: true, messages: 5 }]
    const { getByText, queryByText, container } = renderSidebar(slots, {
      automations: { k: structuredMonitor() },
      slotStatusDetail: { k: { kind: 'tool', purpose: 'Reading gateway.log' } },
    }, { activeSlotProp: 'k' })

    expect(getByText('Monitor · action running')).toBeTruthy()
    expect(queryByText(/Reading gateway\.log/)).toBeNull()
    expect(container.querySelector('[data-monitor-action-pulse="true"]')).toBeTruthy()
    expect(container.querySelector('.lucide-radar.animate-pulse')).toBeNull()
  })

  it('lets a retained terminal monitor yield the row to its last message', () => {
    const slots = [{
      key: 'k', title: 'monitor', running: false, messages: 5, last_message: 'final answer',
    }]
    const { getByText, queryByText, container } = renderSidebar(slots, {
      automations: { k: structuredMonitor({
        active: false,
        action: { wakeInFlight: false, wakeDelivery: '' },
        terminal: { outcome: 'budget', reason: 'token_budget', stoppedAt: 1_800_000_100 },
      }) },
    })

    expect(getByText('final answer')).toBeTruthy()
    expect(queryByText(/Monitor/)).toBeNull()
    expect(container.querySelector('.lucide-radar.animate-pulse')).toBeNull()
  })

  it('ranks a scheduled monitor below a foreground turn', () => {
    const slots = [{ key: 'k', title: 'monitor', running: true, messages: 5 }]
    const { getByText, queryByText } = renderSidebar(slots, {
      automations: { k: structuredMonitor({
        action: { wakeInFlight: false, wakeDelivery: '' },
        latest: { classification: 'stable', reasonCode: 'no_change', observedAt: 1_800_000_000, decision: 'continue' },
      }) },
      slotStatusDetail: { k: { kind: 'tool', purpose: 'Reading gateway.log' } },
    }, { activeSlotProp: 'k' })

    expect(getByText(/Reading gateway\.log/)).toBeTruthy()
    expect(queryByText(/Monitor/)).toBeNull()
  })

  it('ranks a scheduled monitor below live subagents', () => {
    const slots = [{ key: 'k', title: 'monitor', running: false, messages: 5 }]
    const { getByText, queryByText } = renderSidebar(slots, {
      automations: { k: structuredMonitor({
        action: { wakeInFlight: false, wakeDelivery: '' },
        latest: { classification: 'stable', reasonCode: 'no_change', observedAt: 1_800_000_000, decision: 'continue' },
      }) },
      slotActivity: { k: { toolLog: [], subagents: { a: sa('running') } } },
    })

    expect(getByText('1 agent running')).toBeTruthy()
    expect(queryByText(/Monitor/)).toBeNull()
  })

  it('ranks a terminal monitor below a live workflow', () => {
    const slots = [{ key: 'k', title: 'monitor', running: false, messages: 5 }]
    const { getByText, queryByText } = renderSidebar(slots, {
      automations: { k: structuredMonitor({
        active: false,
        action: { wakeInFlight: false, wakeDelivery: '' },
        terminal: { outcome: 'success', reason: 'review_ready', stoppedAt: 1_800_000_100 },
      }) },
      workflowRuns: {
        wf_1: {
          run_id: 'wf_1', name: 'review-fixes', phase: 'verify', lastLog: '',
          status: 'running', sessionKey: 'dashboard:k',
        },
      },
    })

    expect(getByText('review-fixes · verify')).toBeTruthy()
    expect(queryByText(/Monitor/)).toBeNull()
  })

  it('lets unread reclaim a terminal row instead of suppressing the inbox marker', () => {
    const slots = [{
      key: 'k', title: 'monitor', running: false, messages: 5, last_message: 'final answer',
    }]
    const chat = {
      automations: { k: structuredMonitor({
        active: false,
        action: { wakeInFlight: false, wakeDelivery: '' },
        terminal: { outcome: 'success', reason: 'review_ready', stoppedAt: 1_800_000_100 },
      }) },
    }
    const unread = renderSidebar(slots, chat, { unreadSlots: ['k'] })

    expect(unread.queryByTitle(UNREAD_DOT_TITLE)).toBeTruthy()
    expect(unread.getByText('final answer')).toBeTruthy()
    expect(unread.queryByText(/Monitor/)).toBeNull()
  })
})

describe('chat sidebar — interrupted goal loop', () => {
  const STALLED_TITLE = 'Goal loop armed — last turn was interrupted; resume the chat or wait for the next cycle'

  it('flashes the whole card danger-red and reads "interrupted" when the loop session sits behind Resume', () => {
    // The reported bug: the turn died on a transient model error (trailing
    // error row → summary interrupted=true) and the pill kept pulsing as if a
    // cycle were executing — for up to idle_secs, until the next fire.
    const slots = [{ key: 'k', title: 'loop', running: false, messages: 5, interrupted: true, last_message: 'cycle output' }]
    const { getByText, queryByText, getByTitle, container } = renderSidebar(
      slots,
      { goalLoops: { k: { cycle_count: 47, max_cycles: 72 } } },
    )
    expect(getByText('interrupted')).toBeTruthy()
    expect(queryByText(/Loop 47\/72/)).toBeNull()
    const pill = getByTitle(STALLED_TITLE)
    expect(pill).toBeTruthy()
    // The pulse MEANS "work is happening" — the stalled glyph is STATIC danger
    // ink; the flashing lives on the row container (`session-loop-stalled`,
    // index.css), which pulses the WHOLE card red until the user resumes.
    const glyph = container.querySelector('.lucide-goal')
    expect(glyph).toBeTruthy()
    expect(glyph!.classList.contains('animate-pulse')).toBe(false)
    expect(glyph!.classList.contains('text-danger')).toBe(true)
    const row = container.querySelector('[data-session-row="k"]')
    expect(row).toBeTruthy()
    expect(row!.classList.contains('session-loop-stalled')).toBe(true)
    // The stalled title owns the line; the count stays on the glyph's own tooltip.
    expect(container.querySelector('[data-testid="goal-loop-icon"]')!.getAttribute('aria-label')).toBe('Goal loop · cycle 47 of 72')
  })

  it('keeps the pulse mid-turn — a trailing error row is superseded once a new turn runs', () => {
    const slots = [{ key: 'k', title: 'loop', running: true, messages: 5, interrupted: false }]
    const { getByTitle, container } = renderSidebar(
      slots,
      { activeSlot: 'k', goalLoops: { k: { cycle_count: 47, max_cycles: 72 } }, slotStatusDetail: { k: { kind: 'tool', purpose: 'Reading gateway.log' } } },
      { activeSlotProp: 'k' },
    )
    expectLoopIcon(container, 47, 72)
    expect(getByTitle('Goal loop · cycle 47 of 72')).toBeTruthy()
    // Pulse lives on the gutter Goal glyph now (moved off the inline subtitle dot).
    expect(container.querySelector('.lucide-goal.animate-pulse')).toBeTruthy()
  })

  it('keeps the pulse while a subagent wave is executing on the loop\'s behalf', () => {
    // interrupted only describes the parent turn; children still working means
    // the loop IS working.
    const slots = [{ key: 'k', title: 'loop', running: false, messages: 5, interrupted: true }]
    const { getByText, container } = renderSidebar(slots, {
      goalLoops: { k: { cycle_count: 9, max_cycles: 24 } },
      slotActivity: { k: { toolLog: [], subagents: { a: sa('running') } } },
    })
    expect(getByText(/1 agent running/)).toBeTruthy()
    // The loop outranks the sub-agent count in the gutter, and a running child
    // means the loop is working — so the gutter Goal glyph pulses.
    expect(container.querySelector('.lucide-goal.animate-pulse')).toBeTruthy()
  })
})

describe('chat sidebar — interrupted ordinary session', () => {
  it('flags an idle interrupted turn as needing manual attention', () => {
    const slots = [{
      key: 'k', title: 'deployment follow-up', running: false, messages: 5,
      interrupted: true, last_message: 'Checking the deployment',
    }]
    const { getByTitle, queryByTitle, container } = renderSidebar(
      slots,
      {},
      { unreadSlots: ['k'] },
    )

    const row = container.querySelector('[data-session-row="k"]')
    expect(row?.textContent).toContain('Message interrupted')
    expect(getByTitle('Message interrupted')).toBeTruthy()
    expect(container.querySelector('.lucide-triangle-alert.text-danger')).toBeTruthy()
    // The specific attention state replaces the generic unread marker.
    expect(queryByTitle(UNREAD_DOT_TITLE)).toBeNull()
  })

  it('drops the Resume instruction on a crew-bound row', () => {
    // A relay archive has no Continue (`relay_archive_read_only`),
    // so the composer offers no Resume control — the row must not tell the user to
    // press one. The interruption marker itself still belongs there.
    const slots = [{
      key: 'k', title: 'peer follow-up', running: false, messages: 5,
      interrupted: true, executor: 'remote' as const, instance_id: 'chick',
    }]
    const { container } = renderSidebar(slots, {})

    const row = container.querySelector('[data-session-row="k"]')
    expect(row?.textContent).toContain('Message interrupted')
    expect(row?.textContent).not.toContain('Resume')
    expect(container.querySelector('.lucide-triangle-alert.text-danger')).toBeTruthy()
  })

  it('keeps live subagent activity above stale parent-turn interruption', () => {
    const slots = [{ key: 'k', title: 'delegated work', running: false, messages: 5, interrupted: true }]
    const { getByText, queryByText } = renderSidebar(slots, {
      slotActivity: { k: { toolLog: [], subagents: { a: sa('running') } } },
    })

    expect(getByText(/1 agent running/)).toBeTruthy()
    expect(queryByText('Message interrupted')).toBeNull()
  })

  it('trusts snapshot child activity before reconnect details hydrate', () => {
    const slots = [
      {
        key: 'plain', title: 'delegated work', running: false, messages: 5,
        interrupted: true, subagents_running: true, last_message: 'Delegating',
      },
      {
        key: 'loop', title: 'loop work', running: false, messages: 5,
        interrupted: true, subagents_running: true, last_message: 'Delegating',
      },
      {
        key: 'legacy-orchestrating', title: 'planning', running: false, messages: 5,
        interrupted: true, orchestrating: true, last_message: 'Planning',
      },
      {
        key: 'queued', title: 'queued turn', running: false, messages: 5,
        interrupted: true, queue_depth: 1, last_message: 'Queued',
      },
    ]
    const { container } = renderSidebar(slots, {
      goalLoops: { loop: { cycle_count: 9, max_cycles: 24 } },
    })

    expect(container.querySelector('[data-session-row="plain"]')?.textContent).not.toContain('Message interrupted')
    expect(container.querySelector('[data-session-row="plain"]')?.textContent).toContain('In progress')
    expect(container.querySelector('[data-session-row="loop"]')?.textContent).not.toContain('interrupted')
    expect(container.querySelector('[data-session-row="loop"]')?.textContent).toContain('In progress')
    // A legacy orchestrating flag is not live work: the interruption still shows.
    expect(container.querySelector('[data-session-row="legacy-orchestrating"]')?.textContent).toContain('Message interrupted')
    expect(container.querySelector('[data-session-row="queued"]')?.textContent).not.toContain('Message interrupted')
    expect(container.querySelector('[data-session-row="queued"]')?.textContent).toContain('In progress')
  })

  it('leaves completed ordinary sessions unflagged', () => {
    const slots = [{ key: 'k', title: 'complete', running: false, messages: 5, interrupted: false, last_message: 'Done' }]
    const { getByText, queryByText } = renderSidebar(slots, {})

    expect(getByText('Done')).toBeTruthy()
    expect(queryByText('Message interrupted')).toBeNull()
  })
})
