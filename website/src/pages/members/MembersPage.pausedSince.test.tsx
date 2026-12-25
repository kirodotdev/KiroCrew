import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { fmtDateTime } from '../../i18n/format'

/* The Usage card's Paused since comes from the page's one pause read, the read
 * it keeps to the owner: an owner's paused Bot shows it, a Pause press brings it,
 * a changed pause read brings it to an open Credits used page with no second
 * usage read, and a teammate never gets it. Same api mock shape as
 * MembersPage.copyDoor.test.tsx, plus the goal and usage reads the Profile
 * tab's Credits used page makes. */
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
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
    autonudgeForSlot: vi.fn(() => Promise.resolve({ enabled: true, loop: null })),
    monitorForSlot: vi.fn(() => Promise.resolve({ enabled: true, monitor: null })),
    kirocrewAgents: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
    memberProjections: vi.fn(() => Promise.resolve({ asOfSeq: 0, values: {} })),
    memberBriefing: vi.fn(() => Promise.resolve({ slug: '', member: '', supported: true, text: '', updated_ts: null, redacted: false, truncated: false })),
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    crewWorkers: vi.fn(() => Promise.resolve({ workers: [] })),
    crewPause: vi.fn(() => Promise.resolve({ ok: true, paused: true, stopped: [] })),
    memberGoals: {
      get: vi.fn(() => Promise.resolve({
        slug: 'alpha', member: 'alpha', goals: [],
        key_results: [], reports: [], removed_key_result: null, removed_goal: null,
        schedules: { time: '09:00', timezone: '', daily: false, weekly: false, weekday: 1, monthly: false, month_day: 1, heartbeat: false, interval: 60 },
        limits: { goal_text_max_chars: 2000, key_result_text_max_chars: 200, key_result_value_max_chars: 40, key_result_reading_max_chars: 120 },
      })),
      usage: vi.fn(() => Promise.resolve({
        slug: 'alpha', member: 'alpha', days: 7,
        usage: { status: 'reported', partial: false, credits: 2, cost: null, model_calls: null, input_tokens: null, output_tokens: null, last_used: LAST_USED, models: [], by_day: [] },
      })),
    },
  },
}))

vi.mock('../../components/ChatPane', () => ({
  default: ({ slotKey }: { slotKey: string }) => <div data-testid="chat-pane-stub">{slotKey}</div>,
}))

const confirm = vi.hoisted(() => ({ answer: true }))
vi.mock('../../components/ConfirmDialog', async (orig) => ({
  ...await orig<typeof import('../../components/ConfirmDialog')>(),
  useConfirm: () => ({ confirm: async () => confirm.answer, confirmDialog: null, cancel: () => {}, confirmOpen: false }),
}))

import { api } from '../../api/client'
import { crewWorkersQueryKey } from '../chat/command-center/CrewWorkerList'
import MembersPage from './MembersPage'

const THREAD_OPEN_TIMEOUT_MS = 5000
const LAST_USED = vi.hoisted(() => '2026-12-02T14:05:00+00:00')
const PAUSED_AT = '2026-12-02T15:40:00+00:00'
const PAUSED = { workers: [], paused: { stopped: [], paused_at: PAUSED_AT } }

function row(name: string) {
  return {
    name, slug: name, slot_key: `member-${name}`, running: false, kiro_agent: name,
    workspace: 'default', memory_store: 'default', model: '', source: 'kirocrew', starred: false,
  }
}

/** Open alpha's Profile card on its Profile tab. */
async function openProfileTab() {
  ;(api.members as ReturnType<typeof vi.fn>).mockResolvedValue({ members: [row('alpha')] })
  const { queryClient } = renderWithProviders(<MembersPage />, { route: '/members?member=alpha' })
  await waitFor(() => expect(screen.getByTestId('chat-pane-stub').textContent).toBe('member-alpha'), { timeout: THREAD_OPEN_TIMEOUT_MS })
  await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
  fireEvent.click(await screen.findByTestId('member-identity-pill'))
  const card = await screen.findByTestId('crew-profile-panel')
  fireEvent.click(within(card).getByRole('tab', { name: 'Profile' }))
  return { card, queryClient }
}

/** Push the Credits used page from the Profile tab and wait for the Usage figures. */
async function openUsageCard(card?: HTMLElement) {
  const panel = card ?? (await openProfileTab()).card
  fireEvent.click(await within(panel).findByTestId('crew-profile-spend'))
  const usage = await within(await screen.findByTestId('crew-profile-page-spend')).findByTestId('crew-goals-usage')
  await within(usage).findByTestId('crew-goals-usage-last-used')
  return usage
}

beforeEach(() => {
  // Reset, not clear: one test's colliding thread answer would reach the next test.
  vi.resetAllMocks()
  localStorage.clear()
  confirm.answer = true
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  vi.mocked(api.crewWorkers).mockResolvedValue({ workers: [] } as never)
})

describe('MembersPage — Paused since on the Usage card', () => {
  it("shows the owner's paused Bot's pause time beside Last used", async () => {
    vi.mocked(api.crewWorkers).mockResolvedValue(PAUSED as never)
    const usage = await openUsageCard()
    const since = await within(usage).findByTestId('crew-goals-usage-paused-since')
    expect(since.textContent).toBe(`Paused since${fmtDateTime(PAUSED_AT)}`)
    expect(within(usage).getByTestId('crew-goals-usage-last-used').textContent).toBe(`Last used${fmtDateTime(LAST_USED)}`)
  })

  it('brings Paused since after a Pause press on the Profile tab', async () => {
    const { card } = await openProfileTab()
    vi.mocked(api.crewWorkers).mockResolvedValue(PAUSED as never)
    fireEvent.click(await within(card).findByTestId('crew-profile-pause-button'))
    await waitFor(() => expect(api.crewPause).toHaveBeenCalledWith('member-alpha'))
    const usage = await openUsageCard(card)
    expect((await within(usage).findByTestId('crew-goals-usage-paused-since')).textContent).toBe(`Paused since${fmtDateTime(PAUSED_AT)}`)
  })

  it('brings Paused since into an open Credits used page when the pause read changes, with no second usage read', async () => {
    const { card, queryClient } = await openProfileTab()
    const usage = await openUsageCard(card)
    expect(within(usage).queryByTestId('crew-goals-usage-paused-since')).toBeNull()
    const reads = vi.mocked(api.memberGoals.usage).mock.calls.length
    vi.mocked(api.crewWorkers).mockResolvedValue(PAUSED as never)
    // What the worker-list push or poll does when the Bot is paused while the page is open.
    await act(async () => { await queryClient.invalidateQueries({ queryKey: crewWorkersQueryKey('member-alpha') }) })
    expect((await within(usage).findByTestId('crew-goals-usage-paused-since')).textContent).toBe(`Paused since${fmtDateTime(PAUSED_AT)}`)
    expect(vi.mocked(api.memberGoals.usage).mock.calls.length).toBe(reads)
  })

  it('shows no Paused since before the Bot is paused', async () => {
    const usage = await openUsageCard()
    expect(within(usage).queryByTestId('crew-goals-usage-paused-since')).toBeNull()
  })

  it('shows a teammate no Paused since, though the read says paused', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.crewWorkers).mockResolvedValue(PAUSED as never)
    const usage = await openUsageCard()
    // The copy door gone is the owner answer reaching the card.
    await waitFor(() => expect(screen.queryByTestId('crew-profile-copy')).toBeNull())
    expect(screen.queryByTestId('crew-profile-pause')).toBeNull()
    expect(within(usage).queryByTestId('crew-goals-usage-paused-since')).toBeNull()
  })

  it("shows no Paused since when the slug's thread is another Bot's", async () => {
    vi.mocked(api.crewWorkers).mockResolvedValue(PAUSED as never)
    vi.mocked(api.memberThread).mockResolvedValue({ slot_key: 'member-alpha', slug: 'alpha', member: 'Alpha!', created: false } as never)
    ;(api.members as ReturnType<typeof vi.fn>).mockResolvedValue({ members: [row('alpha')] })
    renderWithProviders(<MembersPage />, { route: '/members?member=alpha' })
    await screen.findByTestId('member-thread-collision', undefined, { timeout: THREAD_OPEN_TIMEOUT_MS })
    fireEvent.click(await screen.findByTestId('member-identity-pill'))
    const card = await screen.findByTestId('crew-profile-panel')
    fireEvent.click(within(card).getByRole('tab', { name: 'Profile' }))
    const usage = await openUsageCard(card)
    expect(within(usage).queryByTestId('crew-goals-usage-paused-since')).toBeNull()
  })
})
