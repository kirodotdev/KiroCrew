/* The Bots page under live loop and monitor frames. The gateway sends such a
 * frame on every quiet tick of every running loop and monitor of every session,
 * so a frame about a session that is not on the roster must render nothing on
 * the page, while a roster Bot's own frames still show, keep and drop its
 * on-watch mark. The counts wrap the real thread column, roster column and
 * `MemberRow` and render each through createElement, so a component that is
 * memoized keeps its own bail-out and is counted only when it really renders. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, screen, waitFor } from '@testing-library/react'

vi.mock('../api/client', () => ({
  api: {
    members: vi.fn(),
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })) },
    memberThread: vi.fn(),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    webhooks: vi.fn(() => Promise.resolve({ tokens: [] })),
    defaultAgent: vi.fn(() => Promise.resolve({ default_agent: 'kirocrew' })),
    kirocrewConfig: vi.fn(() => Promise.resolve({})),
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
    autonudgeForSlot: vi.fn(() => Promise.resolve({ enabled: true, loop: null })),
    monitorForSlot: vi.fn(() => Promise.resolve({ enabled: true, monitor: null })),
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    chatSlotEnvironment: vi.fn(() => Promise.resolve({ profile: null, profiles: [] })),
    // The theme provider's catalog read: unanswered, it retries on a backoff
    // and the page would never be idle.
    themes: vi.fn(() => Promise.resolve({ themes: [] })),
  },
}))

const counts = vi.hoisted(() => ({ page: 0, rosterCol: 0, row: 0 }))
vi.mock('../components/ChatPane', () => ({
  default: ({ slotKey }: { slotKey: string }) => <div data-testid="chat-pane-stub">{slotKey}</div>,
}))
// The page renders its thread column on every render of its own, so this
// count is the page's.
vi.mock('../pages/members/MembersPageThread', async (orig) => {
  const actual = await orig<typeof import('../pages/members/MembersPageThread')>()
  const { createElement } = await import('react')
  return {
    ...actual,
    MembersPageThreadColumn: (p: Parameters<typeof actual.MembersPageThreadColumn>[0]) => {
      counts.page += 1
      return createElement(actual.MembersPageThreadColumn, p)
    },
  }
})
vi.mock('../pages/members/MembersPageRoster', async (orig) => {
  const actual = await orig<typeof import('../pages/members/MembersPageRoster')>()
  const { createElement } = await import('react')
  return {
    ...actual,
    MembersPageRosterColumn: (p: Parameters<typeof actual.MembersPageRosterColumn>[0]) => {
      counts.rosterCol += 1
      return createElement(actual.MembersPageRosterColumn, p)
    },
  }
})
vi.mock('../pages/members/MembersPageRosterRows', async (orig) => {
  const actual = await orig<typeof import('../pages/members/MembersPageRosterRows')>()
  const { createElement } = await import('react')
  return {
    ...actual,
    MemberRow: (p: Parameters<typeof actual.MemberRow>[0]) => {
      counts.row += 1
      return createElement(actual.MemberRow, p)
    },
  }
})

import { defaultScheduler, notifyManager, type QueryClient } from '@tanstack/react-query'
import { memberProjectionStore } from '../state/memberProjectionStore'
import { removeAutomation, sseAutomation } from '../store/chatSlice'
import { normalizeAutomationRecord } from '../monitoring/automation'
import { structuredMonitorLoop } from './monitorFixtures'
import { WIDE_WINDOW, setWindowWidth, row, renderPage, resetApiMocks } from './MembersPageTestUtils'

beforeEach(() => {
  resetApiMocks()
  localStorage.clear()
  sessionStorage.clear()
  memberProjectionStore.clear()
  setWindowWidth(WIDE_WINDOW)
  // React Query hands its results to React on a setTimeout(0). As microtasks
  // they land inside the act() that settles the page, before a frame is counted.
  notifyManager.setScheduler(queueMicrotask)
})
afterEach(() => {
  cleanup()
  notifyManager.setScheduler(defaultScheduler)
})

type Counts = { page: number; rosterCol: number; row: number }
const NONE: Counts = { page: 0, rosterCol: 0, row: 0 }
const snap = (): Counts => ({ ...counts })
const since = (a: Counts): Counts => ({ page: counts.page - a.page, rosterCol: counts.rosterCol - a.rosterCol, row: counts.row - a.row })
const onWatchMarks = () => document.querySelectorAll('[data-testid="member-loop-indicator"]').length
const idle = (qc: QueryClient) => qc.isFetching() + qc.isMutating() === 0

/** *n* bound Bots, each on its own `member-bot<i>` slot. */
const bots = (n: number) =>
  Array.from({ length: n }, (_, i) => row({ name: `bot${i}`, slug: `bot${i}`, slot_key: `member-bot${i}`, bound: true }))

/** Renders *n* Bots and waits until the page's own first reads have landed:
 *  no query in flight after the renders the last ones caused. */
async function renderSettled(n: number) {
  const utils = await renderPage(bots(n))
  await screen.findByText('bot0', undefined, { timeout: 5000 })
  await waitFor(async () => {
    await act(async () => {})
    expect(idle(utils.queryClient)).toBe(true)
  })
  return utils
}

/** A running goal loop on *slot*, as an `autonudge_state` frame carries it. */
const goalLoop = (slot: string, patch: Record<string, unknown> = {}) => normalizeAutomationRecord({
  event: 'updated', slot,
  loop: {
    id: `loop-${slot}`, slot_key: slot, message: 'patrol the board', created_ts: 1_799_000_000, idle_secs: 900,
    max_cycles: 1000, cycle_count: 3, active: true, last_fire_ts: 1_799_000_100, next_due_ts: 1_799_000_900,
    max_runtime_secs: 604_800, stopped_reason: '', ...patch,
  },
})!

describe.each([5, 20, 50])('Bots page with %i Bots', (n) => {
  it('a loop or monitor frame about a session not on the roster renders nothing', async () => {
    const { store } = await renderSettled(n)
    const monitor = normalizeAutomationRecord({ ...structuredMonitorLoop(), id: 'monitor-other', slot_key: 'some-other-session' })!

    let before = snap()
    act(() => { store.dispatch(sseAutomation(monitor)) })
    const upsert = since(before)
    before = snap()
    act(() => { store.dispatch(sseAutomation({ ...monitor, cycleCount: 2 } as typeof monitor)) })
    const tick = since(before)
    before = snap()
    act(() => { store.dispatch(sseAutomation(goalLoop('chat-elsewhere'))) })
    const goal = since(before)

    expect({ upsert, tick, goal }).toEqual({ upsert: NONE, tick: NONE, goal: NONE })
  })
})

describe('Bots page: a roster Bot\'s own frames', () => {
  it('show, keep and drop its on-watch mark', async () => {
    const { store } = await renderSettled(5)
    const before = onWatchMarks()
    act(() => { store.dispatch(sseAutomation(goalLoop('member-bot1'))) })
    await waitFor(() => expect(onWatchMarks()).toBe(before + 1))
    act(() => { store.dispatch(sseAutomation(goalLoop('member-bot1', { cycle_count: 4 }))) })
    await waitFor(() => expect(onWatchMarks()).toBe(before + 1))
    act(() => { store.dispatch(removeAutomation('member-bot1')) })
    await waitFor(() => expect(onWatchMarks()).toBe(before))
  })

  it('reach a Bot whose thread slot is confirmed under a new key', async () => {
    const thread = { slot_key: 'member-bot1-confirmed', slug: 'bot1', member: 'bot1', created: false }
    const { store } = await renderPage(bots(5), 'kirocrew', { route: '/members?member=bot1', thread })
    await screen.findByTestId('chat-pane-stub', undefined, { timeout: 5000 })
    expect(screen.getByTestId('chat-pane-stub').textContent).toBe('member-bot1-confirmed')
    const before = onWatchMarks()
    act(() => { store.dispatch(sseAutomation(goalLoop('member-bot1-confirmed'))) })
    await waitFor(() => expect(onWatchMarks()).toBe(before + 1))
    act(() => { store.dispatch(removeAutomation('member-bot1-confirmed')) })
    await waitFor(() => expect(onWatchMarks()).toBe(before))
  })
})
