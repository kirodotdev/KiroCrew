/**
 * A `member_projection` frame for one Bot's `roster` view renders that Bot's
 * row and no other, at every list size, and its new preview shows in exactly
 * one row. Frames for a Bot's other views render no row at all, and a re-sort
 * still renders every row it moves. Rows are counted around the real
 * `CrewmateRowBody`, the body every roster row draws.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, act, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'

vi.mock('../api/client', () => ({
  api: {
    members: vi.fn(),
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })) },
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    memberThread: vi.fn((slug: string) => Promise.resolve({ slot_key: 'member-' + slug, slug, member: slug, created: true })),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
    webhooks: vi.fn(() => Promise.resolve({ tokens: [] })),
    defaultAgent: vi.fn(() => Promise.resolve({ default_agent: '' })),
    updateKirocrewAgent: vi.fn(() => Promise.resolve({ ok: true })),
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
    autonudgeForSlot: vi.fn(() => Promise.resolve({ enabled: true, loop: null })),
    monitorForSlot: vi.fn(() => Promise.resolve({ enabled: true, monitor: null })),
  },
}))
vi.mock('../components/ChatPane', () => ({ default: () => null }))

const rowRenders = vi.hoisted(() => new Map<string, number>())
vi.mock('../pages/members/CrewmateRowBody', async (orig) => {
  const actual = await orig<typeof import('../pages/members/CrewmateRowBody')>()
  const Real = actual.default
  return {
    ...actual,
    default: (p: Parameters<typeof Real>[0]) => {
      rowRenders.set(p.m.name, (rowRenders.get(p.m.name) ?? 0) + 1)
      return Real(p)
    },
  }
})

import { api } from '../api/client'
import { memberThreadQueryKey } from '../api/membersQuery'
import MembersPage from '../pages/members/MembersPage'
import { memberProjectionStore } from '../state/memberProjectionStore'

function bot(i: number, starred = true) {
  const name = `bot${i}`
  const roster = {
    name, slug: name, kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', model: '',
    slot_key: '', last_active_ts: 1000 + i, starred,
  }
  return {
    ...roster, running: false, source: 'kirocrew', has_dm_message: true,
    projections: { asOfSeq: 1, values: { roster } },
  }
}

/** Row renders per Bot caused by `frame` alone: a synchronous act, so no
 *  query answer or timer can land inside the window. */
function rendersFrom(frame: () => void): Record<string, number> {
  rowRenders.clear()
  act(frame)
  return Object.fromEntries(rowRenders)
}

const rosterFrame = (slug: string, seq: number, last_message: string) =>
  memberProjectionStore.apply(slug, 'roster', { name: slug, slug, starred: true, last_message }, seq)

/** The roster's rows top to bottom, by the slug each star button names. */
const drawnOrder = () =>
  [...document.querySelectorAll('[data-testid^="member-star-"]')].map((el) =>
    (el.getAttribute('data-testid') ?? '').slice('member-star-'.length),
  )

/** The page with `n` Bots drawn and the open Bot's thread answer in the cache. */
async function renderRoster(n: number, starred = true) {
  const members = Array.from({ length: n }, (_, i) => bot(i, starred))
  vi.mocked(api.members).mockResolvedValue({ members } as unknown as Awaited<ReturnType<typeof api.members>>)
  const { queryClient } = renderWithProviders(<MembersPage />)
  await waitFor(() => expect(drawnOrder()).toHaveLength(n))
  await waitFor(() => expect(api.memberThread).toHaveBeenCalled())
  const open = vi.mocked(api.memberThread).mock.calls[0][0] as string
  await waitFor(() => expect(queryClient.getQueryData(memberThreadQueryKey(open))).toBeDefined())
}

describe.each([5, 20, 50])('roster frames with %i Bots', (n) => {
  beforeEach(() => {
    memberProjectionStore.clear()
    rowRenders.clear()
    localStorage.clear()
    vi.mocked(api.members).mockReset()
    vi.mocked(api.memberThread).mockClear()
  })

  it('renders only the framed Bot row', async () => {
    await renderRoster(n)
    // The page draws the open Bot's thread answer on its next render, whichever
    // frame causes it, so a first frame renders every row once for that. The
    // counted frame follows it with no await between the two, so nothing else
    // can reach the page in between.
    let seq = 10
    act(() => rosterFrame('bot2', ++seq, 'first-frame-text'))
    const roster = rendersFrom(() => rosterFrame('bot1', ++seq, 'frame-preview-text'))
    expect(Object.keys(roster)).toEqual(['bot1'])
    expect(screen.getAllByText('frame-preview-text')).toHaveLength(1)

    for (const [key, value] of [
      ['activity', { entries: [] }],
      ['wake', { patrol: 'none' }],
      ['driving', { open: [] }],
    ] as const) {
      expect(rendersFrom(() => memberProjectionStore.apply('bot1', key, value, ++seq))).toEqual({})
    }
  })

  // A row framer has to slide must render: a memoized row that skips the
  // render is never measured, so it would jump to its new place. Unstarred:
  // the starred rows keep the dock's order under either sort.
  it('renders every row a re-sort moves', async () => {
    // The sort is in the full list's filter menu.
    localStorage.setItem('mc-members-roster-pinned', '1')
    await renderRoster(n, false)
    fireEvent.keyDown(screen.getByTestId('member-filter-menu'), { key: 'Enter' })
    const byName = await screen.findByTestId('member-sort-name')
    const before = drawnOrder()
    const renders = rendersFrom(() => fireEvent.click(byName))
    const after = drawnOrder()
    const moved = after.filter((slug, i) => before[i] !== slug)
    expect(moved.length).toBeGreaterThan(0)
    expect(moved.filter((slug) => !renders[slug])).toEqual([])
  })
})
