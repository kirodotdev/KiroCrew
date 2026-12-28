/**
 * The artifact page reads the session list for two things: the sessions bound
 * to its artifact, and the ten its "Send to a session" menu lists while that
 * menu is open. A row write or a message of any other session must not
 * re-render the page; a write to a bound session's row still reaches it.
 */
import { Profiler } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, act } from '@testing-library/react'
import { Routes, Route } from 'react-router-dom'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { renderWithProviders, createTestStore } from './helpers'
import { api } from '../api/client'
import { sseSlotPatch, sseSlots } from '../store/dashboardSlice'
import { streamFlush } from '../store/streamFlush'
import type { Artifact, ChatSlot } from '../types'

vi.mock('../api/client')
vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page" />, PREFILL_STORAGE_KEY: 'kirocrew_prefill' }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false, useIsNarrowViewport: () => false, MOBILE_BREAKPOINT: 768 }))

const ARTIFACT: Artifact = {
  slug: 'cr-queue', name: 'CR Queue', kind: 'markdown', source: 'chat', description: '', tags: [], version: 2,
  created_at: '2026-05-21T22:00:00.000000+00:00', updated_at: '2026-05-21T22:30:00.000000+00:00', content: '# CR Queue\n\nSome text.',
}
const mkSlot = (overrides: Partial<ChatSlot>): ChatSlot => ({ key: 'chat-1', title: 'A session', messages: 0, running: false, ...overrides } as ChatSlot)
const WRITES = 20

function renderPage(store: ReturnType<typeof createTestStore>) {
  let commits = 0
  renderWithProviders(
    <Profiler id="artifact-page" onRender={() => { commits++ }}>
      <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>
    </Profiler>,
    { route: '/artifacts/cr-queue', store },
  )
  return { commits: () => commits }
}

async function loaded() {
  await waitFor(() => expect(screen.getByLabelText('Toggle agent chat')).toBeInTheDocument())
  await act(async () => {})
}

function seed(sessions: number) {
  const store = createTestStore()
  // A session that has run a turn carries `last_turn_ts`, so its mid-turn recency goes to the live overlay, not the row.
  const others = Array.from({ length: sessions - 1 }, (_, i) => mkSlot({ key: `slot-${i}`, title: `Session ${i}`, last_turn_ts: '2026-12-04T09:00:00.000000Z' }))
  act(() => { store.dispatch(sseSlots([mkSlot({ key: 'chat-bound', artifact: 'cr-queue' }), ...others])) })
  return store
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  vi.mocked(api).artifact = vi.fn().mockResolvedValue(ARTIFACT)
  vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'cr-queue', versions: [1, 2] })
  vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'cr-queue', events: [] })
  vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [] })
  vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
})

describe('the artifact page and other sessions\' row writes', () => {
  it.each([20, 100, 300])('a row write of another session does not re-render the page (%i sessions)', async (sessions) => {
    const store = seed(sessions)
    const { commits } = renderPage(store)
    await loaded()
    const c0 = commits()
    for (let f = 0; f < WRITES; f++) {
      act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'slot-3', running: f % 2 === 0, last_message: `m${f}` } as ChatSlot] })) })
    }
    expect(commits() - c0).toBe(0)
  })

  it.each([20, 300])('a streamed recency bump of another session does not re-render the page (%i sessions)', async (sessions) => {
    const store = seed(sessions)
    const { commits } = renderPage(store)
    await loaded()
    const c0 = commits()
    for (let f = 0; f < WRITES; f++) {
      const ts = `2026-12-04T10:00:${String(f).padStart(2, '0')}.000000Z`
      act(() => { store.dispatch(streamFlush({ slots: [], subagents: [], recency: [{ key: 'slot-3', ts, settled: false }] })) })
    }
    expect(commits() - c0).toBe(0)
  })

  it('still re-renders for a write to the bound session\'s row', async () => {
    const store = seed(20)
    const { commits } = renderPage(store)
    await loaded()
    const c0 = commits()
    act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'chat-bound', running: true } as ChatSlot] })) })
    expect(commits() - c0).toBeGreaterThan(0)
  })
})
