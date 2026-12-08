import { useEffect, type ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor, within } from '@testing-library/react'
import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useDispatch } from 'react-redux'
import { renderWithProviders } from '../../test/helpers'

vi.mock('../../api/client', () => ({
  api: {
    members: vi.fn(),
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })) },
    memberThread: vi.fn((slug: string) =>
      Promise.resolve({ slot_key: 'member-' + slug, slug, member: slug, created: true }),
    ),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    webhooks: vi.fn(() => Promise.resolve({ tokens: [] })),
    defaultAgent: vi.fn(() => Promise.resolve({ default_agent: '' })),
    autonudgeList: vi.fn(),
    autonudgeForSlot: vi.fn(() => Promise.resolve({ enabled: true, loop: null })),
    monitorForSlot: vi.fn(() => Promise.resolve({ enabled: true, monitor: null })),
    monitorsList: vi.fn(() => Promise.resolve({ enabled: true, monitors: [] })),
    autonudgeSetActive: vi.fn(),
    crewBoard: vi.fn(),
  },
}))

vi.mock('../../components/ChatPane', () => ({
  default: ({ slotKey }: { slotKey: string }) => <div data-testid="chat-pane-stub">{slotKey}</div>,
}))

import { api } from '../../api/client'
import MembersPage from '../../pages/members/MembersPage'
import { AUTONUDGE_LOOPS_QUERY_KEY } from '../../components/autoNudgeLoop'
import { useAutomationSeed, type AutomationSeed } from './automationSeed'
import type { AppDispatch } from '../../store'

const T0 = 1_799_000_000
const BOTS = 5
const LOOPS = 10

/** One full registry row, as `GET /api/autonudge` ships it. */
const loop = (slot: string, patch: Record<string, unknown> = {}) => ({
  id: `loop-${slot}`, slot_key: slot, message: 'patrol the board',
  created_ts: T0, idle_secs: 900, max_cycles: 1000, cycle_count: 175, active: true,
  last_fire_ts: T0 + 100, next_due_ts: T0 + 900, max_runtime_secs: 604_800,
  stopped_reason: '', monitor_outcome: '', monitor_kind: 'work-ledger',
  banner: 'banner text', ...patch,
})

const frame = (slot: string, event: string, patch: Record<string, unknown> = {}) => ({
  event, slot, loop: loop(slot, patch),
})

const SLOTS = Array.from({ length: LOOPS }, (_, i) => (i < BOTS ? `member-bot${i}` : `chat-other-${i}`))
let registryActive = true
let registryFail = false
let tick = 0

function mockRegistry() {
  vi.mocked(api.autonudgeList).mockImplementation((() => {
    if (registryFail) return Promise.reject(new Error('registry read failed'))
    tick += 1
    // The server moves next_due_ts on every quiet tick, so each answer differs.
    return Promise.resolve({
      enabled: true,
      loops: SLOTS.map((s, i) => loop(s, {
        next_due_ts: T0 + 900 + tick,
        ...(i === 0 ? { active: registryActive } : {}),
      })),
    })
  }) as never)
}

function row(name: string) {
  return {
    name, slug: name, slot_key: `member-${name}`, running: false, kiro_agent: name,
    workspace: 'default', memory_store: 'default', model: '', source: 'kirocrew',
    starred: false,
  }
}

let seed: AutomationSeed | null = null
function SeedBridge({ children }: { children: ReactNode }) {
  const client = useQueryClient()
  const dispatch = useDispatch<AppDispatch>()
  const s = useAutomationSeed(dispatch, client)
  useEffect(() => { seed = s }, [s])
  return <>{children}</>
}

const reads = () => vi.mocked(api.autonudgeList).mock.calls.length
const indicators = () => document.querySelectorAll('[data-testid="member-loop-indicator"]').length

/** Every registry read the frames started has landed. */
async function registryIdle(client: QueryClient) {
  await waitFor(() => expect(client.isFetching({ queryKey: AUTONUDGE_LOOPS_QUERY_KEY })).toBe(0))
}

async function mountPage(): Promise<QueryClient> {
  vi.mocked(api.members).mockResolvedValue({
    members: Array.from({ length: BOTS }, (_, i) => row(`bot${i}`)),
  } as never)
  const { queryClient } = renderWithProviders(
    <SeedBridge><MembersPage /></SeedBridge>,
    { route: '/members' },
  )
  await within(await screen.findByTestId('member-roster')).findByText('bot0')
  await waitFor(() => expect(reads()).toBeGreaterThan(0))
  await waitFor(() => expect(seed).not.toBeNull())
  await registryIdle(queryClient)
  return queryClient
}

function send(data: unknown) {
  act(() => { seed!.onAutonudgeState(data as never) })
}

/** Registry reads caused by `frames`. A frame with no slot always re-reads,
 *  so it closes the batch: once its read lands, every read the batch
 *  started has been counted, and the barrier's own read is taken off. */
async function readsCausedBy(client: QueryClient, frames: unknown[]) {
  const before = reads()
  for (const f of frames) send(f)
  send({ event: 'updated' })
  await registryIdle(client)
  return reads() - before - 1
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  tick = 0
  registryActive = true
  registryFail = false
  seed = null
  mockRegistry()
})

describe('autonudge_state frame vs loop registry re-read (Bots page open)', () => {
  it('a running loop frame for a roster Bot slot does not re-read the registry', async () => {
    const client = await mountPage()
    expect(await readsCausedBy(client, [frame('member-bot0', 'updated')])).toBe(0)
  })

  it('a running loop frame for a slot off the roster does not re-read the registry', async () => {
    const client = await mountPage()
    expect(await readsCausedBy(client, [frame(SLOTS[LOOPS - 1], 'updated')])).toBe(0)
  })

  it('a burst of running loop frames does not re-read the registry', async () => {
    const client = await mountPage()
    const burst = [0, 1, 2].map((i) => frame('member-bot0', 'updated', { next_due_ts: T0 + 1000 + i }))
    expect(await readsCausedBy(client, burst)).toBe(0)
  })

  it('a paused legacy loop frame re-reads and the row drops its on-watch mark', async () => {
    const client = await mountPage()
    await waitFor(() => expect(indicators()).toBe(BOTS))
    registryActive = false
    const paused = frame('member-bot0', 'updated', { active: false, stopped_reason: 'manual' })
    expect(await readsCausedBy(client, [paused])).toBe(1)
    await waitFor(() => expect(indicators()).toBe(BOTS - 1))
  })

  it('a removed frame re-reads', async () => {
    const client = await mountPage()
    expect(await readsCausedBy(client, [frame('member-bot0', 'removed')])).toBe(1)
  })

  it('a frame whose record does not normalize re-reads', async () => {
    const client = await mountPage()
    expect(await readsCausedBy(client, [frame('member-bot0', 'updated', { id: '' })])).toBe(1)
  })

  it('a skipped frame still shows its running loop over a stale registry row', async () => {
    registryActive = false
    const client = await mountPage()
    await waitFor(() => expect(indicators()).toBe(BOTS - 1))
    expect(await readsCausedBy(client, [frame('member-bot0', 'updated')])).toBe(0)
    await waitFor(() => expect(indicators()).toBe(BOTS))
  })

  it('a reconnect re-reads the registry, so a loop paused while the socket was down loses its mark', async () => {
    const client = await mountPage()
    send(frame('member-bot0', 'updated'))
    await waitFor(() => expect(indicators()).toBe(BOTS))
    // bot0 was paused during the gap: the reconnect seed drops it from the
    // live store, and only running loops' frames follow.
    registryActive = false
    act(() => { seed!.seedAutomations() })
    send(frame('member-bot1', 'updated'))
    await waitFor(() => expect(indicators()).toBe(BOTS - 1))
    await registryIdle(client)
  })

  it('a failed registry read is retried on the next running loop frame, then skipped again', async () => {
    registryFail = true
    const client = await mountPage()
    await waitFor(() => expect(client.getQueryState(AUTONUDGE_LOOPS_QUERY_KEY)?.status).toBe('error'))
    registryFail = false
    const before = reads()
    send(frame('member-bot0', 'updated'))
    await registryIdle(client)
    expect(reads() - before).toBe(1)
    expect(client.getQueryState(AUTONUDGE_LOOPS_QUERY_KEY)?.status).toBe('success')
    expect(await readsCausedBy(client, [frame('member-bot0', 'updated')])).toBe(0)
  })
})
