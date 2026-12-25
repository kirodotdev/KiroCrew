import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { __resetFormatterCache, fmtDateTime } from '../../i18n/format'
import type { MemberGoals, MemberUsage } from '../../api/client'

const memberGoals = vi.hoisted(() => ({
  get: vi.fn(),
  setGoal: vi.fn(),
  removeGoal: vi.fn(),
  restoreGoal: vi.fn(),
  setKeyResults: vi.fn(),
  removeKeyResult: vi.fn(),
  restoreKeyResult: vi.fn(),
  setSchedules: vi.fn(),
  usage: vi.fn(),
}))

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return { ...actual, api: { memberGoals } }
})

const touch = vi.hoisted(() => ({ on: false }))
vi.mock('../../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => touch.on }))

import CrewGoalsPane, { CrewSpendSections, GOAL_COLORS, goalColor, keyResultProgress } from './CrewGoals'
import CrewHeartbeatRow from './CrewHeartbeat'
import { ProfilePagePushContext, ProfileTabSwitchContext } from './CrewProfilePanel'

const NEW_GOAL_MESSAGE = 'I want to set a goal for you. Ask me what matters, then write it down for me to approve.'

const NOW = 1_800_000_000

const goal = (n: number, text: string) => ({
  id: `g0000000${n}`, number: n, text, created_at: NOW, updated_at: NOW, updated_by: 'user' as const,
})

const record = (over: Partial<MemberGoals> = {}): MemberGoals => ({
  slug: 'scout',
  member: 'scout',
  goals: [goal(1, 'Keep the release notes current')],
  key_results: [
    {
      id: 'k00000001',
      text: 'PRs with a description',
      target: '27',
      current: '19, the rest wait on the template change',
      updated_at: NOW - 3600,
      readings: [{ value: '12', at: NOW - 7200 }, { value: '19, the rest wait on the template change', at: NOW - 3600 }],
      goal_ids: ['g00000001'],
    },
    { id: 'k00000002', text: 'Notes published', target: 'yes', current: '', updated_at: 0, readings: [], goal_ids: [] },
  ],
  schedules: { time: '09:00', timezone: '', daily: false, weekly: false, weekday: 1, monthly: false, month_day: 1, heartbeat: false, interval: 60, active_from: 0, active_to: 24 },
  reports: [{ kind: 'weekly', slug: 'week-41', title: 'Week 41', at: NOW - 86400 }],
  removed_key_result: null,
  removed_goal: null,
  limits: {
    goal_text_max_chars: 2000,
    key_result_text_max_chars: 200,
    key_result_value_max_chars: 40,
    key_result_reading_max_chars: 120,
  },
  ...over,
})

beforeEach(() => {
  for (const fn of Object.values(memberGoals)) fn.mockReset()
})

describe('keyResultProgress', () => {
  it('reads numbers as a fraction of the target and a word target as reached or not', () => {
    expect(keyResultProgress({ current: '19', target: '27' })).toBeCloseTo(19 / 27)
    expect(keyResultProgress({ current: '40', target: '27' })).toBe(1)
    expect(keyResultProgress({ current: 'yes', target: 'Yes' })).toBe(1)
    expect(keyResultProgress({ current: 'no', target: 'yes' })).toBe(0)
    expect(keyResultProgress({ current: '', target: '27' })).toBeNull()
  })
})

describe('CrewGoalsPane', () => {
  it('shows the goal, each milestone with its latest reading in words, and the reports', async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    expect(await screen.findByTestId('crew-goals-long-term-text')).toHaveTextContent('Keep the release notes current')
    const section = screen.getByTestId('crew-goals-key-results')
    // The title is the card's first row, a heading inside it.
    expect(within(section).getByRole('heading', { name: 'Milestones' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Goals' })).toBeInTheDocument()
    expect(within(section).getAllByTestId('goal-key-result')).toHaveLength(2)
    // A reading is free text, never a bar the record does not hold.
    expect(within(section).getByText('19, the rest wait on the template change')).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(within(section).getAllByText(/^Aiming for · /).length).toBeGreaterThan(0)
    const report = within(screen.getByTestId('crew-goals-reports')).getByRole('link', { name: /^Week 41/ })
    expect(report).toHaveAttribute('href', '/artifacts/week-41')
    // The row names the report the same way its switch does.
    expect(report).toHaveTextContent(/Weekly report · /)
  })

  it('offers Retry beside Ask the agent on a failed goal-record read, and Retry reads it again', async () => {
    memberGoals.get.mockRejectedValueOnce(new Error('read failed')).mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    const notice = await screen.findByTestId('crew-goals-error')
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
    const callsBefore = memberGoals.get.mock.calls.length
    fireEvent.click(within(notice).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(memberGoals.get.mock.calls.length).toBe(callsBefore + 1))
    expect(await screen.findByTestId('crew-goals-long-term-text')).toHaveTextContent('Keep the release notes current')
  })

  it('shows no short-term goals: the work ledger says what the mate is doing now', async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    await screen.findByTestId('crew-goals-key-results')
    expect(screen.queryByTestId('crew-goals-short-term')).toBeNull()
    expect(screen.queryByTestId('crew-goals-undo')).toBeNull()
  })

  it('keeps the first page to state: no switches, editors or milestone actions', async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    await screen.findByTestId('crew-goals-key-results')
    expect(screen.queryAllByRole('switch')).toHaveLength(0)
    expect(screen.queryByTestId('crew-goals-long-term-input')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Edit milestone' })).toBeNull()
    expect(screen.queryByTestId('crew-goals-kr-remove')).toBeNull()
    // Every section's header carries its icon: Goals, Milestones, Reports.
    const icons = screen.getAllByTestId('goal-section-icon')
    expect(icons).toHaveLength(3)
    // Each header leads with a tinted icon tile, followed by its title.
    for (const icon of icons) {
      expect(icon.nextElementSibling?.textContent).toMatch(/\S/)
      expect(icon.className).toMatch(/bg-/)
    }
    expect(icons.map(icon => icon.nextElementSibling?.textContent)).toEqual(['Goals', 'Milestones', 'Reports'])
    // The header is each card's FIRST row, inside it, with the rows below.
    for (const id of ['crew-goals-long-term', 'crew-goals-key-results', 'crew-goals-reports']) {
      const card = screen.getByTestId(id)
      expect(card.tagName).toBe('SECTION')
      expect(card.firstElementChild).toContainElement(within(card).getByTestId('goal-section-icon'))
      expect(within(card).getByRole('heading')).toBe(within(card).getByTestId('goal-section-icon').nextElementSibling)
    }
  })

  it('has no Check-ins card or page: the check-ins are on the Schedules tab', async () => {
    const base = record()
    memberGoals.get.mockResolvedValue(record({ schedules: { ...base.schedules, daily: true } }))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    await screen.findByTestId('crew-goals-key-results')
    expect(screen.queryByTestId('crew-goals-checkins')).toBeNull()
    expect(screen.queryByText('Check-ins')).toBeNull()
    expect(screen.queryByText('Daily Goal Reminder')).toBeNull()
  })

  it('shows the Check-ins card under the Heartbeat: three tiles in one button, each on or off', async () => {
    const base = record()
    memberGoals.get.mockResolvedValue(record({ schedules: { ...base.schedules, daily: true, monthly: true, month_day: 3 } }))
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    const card = await screen.findByTestId('crew-checkins')
    expect(card.tagName).toBe('SECTION')
    expect(within(card).getByRole('heading', { name: 'Check-ins' })).toBeInTheDocument()
    // The tiles carry no switches: they are the door to the Check-ins page.
    expect(within(card).queryAllByRole('switch')).toHaveLength(0)
    const door = within(card).getByTestId('crew-checkins-open')
    expect(door.tagName).toBe('BUTTON')
    for (const id of ['crew-checkin-daily', 'crew-checkin-weekly', 'crew-checkin-monthly']) expect(door).toContainElement(screen.getByTestId(id))
    expect(screen.getByTestId('crew-checkin-daily')).toHaveAttribute('data-on', 'true')
    expect(screen.getByTestId('crew-checkin-daily')).toHaveTextContent('09:00')
    expect(screen.getByTestId('crew-checkin-monthly')).toHaveTextContent('Day 3 · 09:00')
    expect(screen.getByTestId('crew-checkin-weekly')).toHaveAttribute('data-on', 'false')
    expect(screen.getByTestId('crew-checkin-weekly')).toHaveTextContent('Off')
    expect(door).toHaveAccessibleName(/Weekly report Off/)
  })

  it('opens the Check-ins page from the tiles, where the switches and the time are', async () => {
    const base = record()
    memberGoals.get.mockResolvedValue(record({ schedules: { ...base.schedules, daily: true } }))
    const { page, tiles } = await openCheckInsWithTiles()
    // The page has one switch per tile, named as the tile is.
    expect(tiles.every(Boolean)).toBe(true)
    expect(within(page).getAllByRole('switch').map(sw => sw.getAttribute('aria-label'))).toEqual(tiles)
    expect(within(page).getByRole('switch', { name: 'Daily Goal Reminder' })).toHaveAttribute('aria-checked', 'true')
    expect(within(page).getByTestId('crew-checkins-time')).toHaveValue('09:00')
    fireEvent.click(screen.getByTestId('crew-checkins-back'))
    expect(screen.queryByTestId('crew-checkins-page')).toBeNull()
    expect(screen.getByTestId('crew-checkins')).toBeInTheDocument()
  })

  it('links the check-ins and the reports they write both ways between Schedules and Goals', async () => {
    memberGoals.get.mockResolvedValue(record({ reports: [] }))
    const switchTab = vi.fn()
    const { unmount } = renderWithProviders(
      <ProfileTabSwitchContext.Provider value={switchTab}>
        <CrewHeartbeatRow slug="scout" member="scout" />
      </ProfileTabSwitchContext.Provider>,
    )
    const toGoals = await screen.findByTestId('crew-checkins-reports')
    expect(toGoals).toHaveTextContent('Reports appear on the Goals tab')
    fireEvent.click(toGoals)
    expect(switchTab).toHaveBeenLastCalledWith('goals')
    unmount()
    renderWithProviders(
      <ProfileTabSwitchContext.Provider value={switchTab}>
        <CrewGoalsPane slug="scout" member="scout" name="Scout" />
      </ProfileTabSwitchContext.Provider>,
    )
    const none = await screen.findByTestId('crew-goals-reports-none')
    expect(none).toHaveTextContent('No reports yet. Turn on Weekly report or Monthly review in Schedules.')
    fireEvent.click(within(none).getByRole('button', { name: 'Schedules' }))
    expect(switchTab).toHaveBeenLastCalledWith('schedule')
  })

  it('opens a milestone page with its earlier updates and its actions, and comes back', async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    const section = await screen.findByTestId('crew-goals-key-results')
    fireEvent.click(within(section).getAllByTestId('goal-key-result-open')[0])
    const page = screen.getByTestId('crew-goals-kr-page')
    expect(within(page).getByTestId('crew-goals-kr-current')).toHaveTextContent('19, the rest wait on the template change')
    const history = within(page).getByRole('list', { name: 'Earlier updates' })
    expect(within(history).getByText('12')).toBeInTheDocument()
    // The list carries a visible heading, not only an accessible name.
    expect(within(page).getByText('Earlier updates', { selector: 'div' })).toBeInTheDocument()
    // The actions are labelled text buttons, not bare icons.
    expect(screen.getByRole('button', { name: 'Edit milestone' })).toHaveTextContent('Edit milestone')
    expect(screen.getByTestId('crew-goals-kr-remove')).toHaveTextContent('Remove milestone')
    fireEvent.click(screen.getByTestId('crew-goals-back'))
    expect(screen.queryByTestId('crew-goals-kr-page')).toBeNull()
    expect(screen.getByTestId('crew-goals-key-results')).toBeInTheDocument()
  })

  it('removes a milestone from its page, returns to the first page and offers an Undo', async () => {
    const full = record()
    const removed = record({
      key_results: full.key_results.slice(1),
      removed_key_result: { id: 'k00000001', text: 'PRs with a description', at: NOW },
    })
    memberGoals.get.mockResolvedValue(full)
    memberGoals.removeKeyResult.mockResolvedValue(removed)
    memberGoals.restoreKeyResult.mockResolvedValue(full)
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click((await screen.findAllByTestId('goal-key-result-open'))[0])
    fireEvent.click(screen.getByTestId('crew-goals-kr-remove'))
    await waitFor(() => expect(memberGoals.removeKeyResult).toHaveBeenCalledWith('scout', 'scout', 'k00000001'))
    expect(memberGoals.setKeyResults).not.toHaveBeenCalled()
    const section = await screen.findByTestId('crew-goals-key-results')
    expect(await within(section).findByText('Milestone removed')).toBeInTheDocument()
    fireEvent.click(within(section).getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(memberGoals.restoreKeyResult).toHaveBeenCalledWith('scout', 'scout', 'k00000001'))
    await waitFor(() => expect(within(section).queryByTestId('crew-goals-kr-undo')).toBeNull())
    expect(within(section).getAllByTestId('goal-key-result')).toHaveLength(2)
  })

  it('shows only the title and aim for a milestone with no reading', async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    const section = await screen.findByTestId('crew-goals-key-results')
    expect(within(section).queryByText('Not checked yet')).toBeNull()
    expect(within(section).getAllByText(/^Aiming for · /).length).toBeGreaterThan(0)
  })

  /** The name each tile shows, read from the rendered card. */
  const tileLabels = () => Array.from(screen.getByTestId('crew-checkins-open').children).map(tile => tile.children[1]?.textContent ?? '')

  /** Any check-in tile is a door to the Check-ins page (outside the card it
   *  replaces the Check-ins card, with its own back control). Returns the page
   *  and the tile names read before it opened. */
  const openCheckInsWithTiles = async () => {
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    await screen.findByTestId('crew-checkins-open')
    const tiles = tileLabels()
    fireEvent.click(screen.getByTestId('crew-checkins-open').children[0])
    return { page: screen.getByTestId('crew-checkins-page'), tiles }
  }
  const openCheckIns = async () => (await openCheckInsWithTiles()).page

  it('keeps every check-in switch disabled while there is no goal', async () => {
    memberGoals.get.mockResolvedValue(record({ goals: [], key_results: [] }))
    const { page, tiles } = await openCheckInsWithTiles()
    const switches = within(page).getAllByRole('switch')
    // One switch per check-in tile: the Heartbeat is its own row above.
    expect(switches.map(sw => sw.getAttribute('aria-label'))).toEqual(tiles)
    expect(switches.map(sw => sw.getAttribute('aria-label'))).not.toContain('Heartbeat')
    for (const sw of switches) expect(sw).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(switches[0])
    expect(memberGoals.setSchedules).not.toHaveBeenCalled()
    expect(page).toHaveTextContent('Set a goal to turn these on.')
  })

  it('shows the heartbeat row off by default, with what it would do', async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    const row = await screen.findByTestId('crew-heartbeat-row')
    expect(row).toHaveAttribute('data-on', 'false')
    expect(row).toHaveTextContent('Heartbeat')
    expect(row).toHaveTextContent('Every 1 hr, finds work on its own')
    expect(row).not.toHaveTextContent('Each run uses credits.')
    expect(row).not.toHaveTextContent('runs a day')
    expect(within(row).getByRole('switch', { name: 'Heartbeat' })).toHaveAttribute('aria-checked', 'false')
    expect(within(row).queryByRole('combobox', { name: 'How often' })).toBeNull()
    expect(screen.getByTestId('crew-heartbeat')).toContainElement(row)
    // With a goal set, no hint asks for one.
    expect(row).not.toHaveTextContent('Set a goal to turn these on.')
  })

  it('shows an on heartbeat with its interval, its cost and its daily bound', async () => {
    const base = record()
    memberGoals.get.mockResolvedValue(record({ schedules: { ...base.schedules, heartbeat: true, interval: 120 } }))
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    const row = await screen.findByTestId('crew-heartbeat-row')
    expect(row).toHaveAttribute('data-on', 'true')
    // One short line under the name: the cost. The picker says how often and how many.
    expect(within(row).getByTestId('crew-heartbeat-sub').textContent).toBe('Each run uses credits.')
    expect(within(row).getByRole('combobox', { name: 'How often' })).toHaveTextContent(/Every 2 hr · up to 12 runs a day/)
    expect(within(row).getByRole('switch', { name: 'Heartbeat' })).toHaveAttribute('aria-checked', 'true')
    expect(within(row).getByRole('combobox', { name: 'How often' })).toBeEnabled()
  })

  it('turns the heartbeat on from its switch, which reveals the interval picker', async () => {
    const base = record()
    memberGoals.get.mockResolvedValue(base)
    memberGoals.setSchedules.mockResolvedValue(record({ schedules: { ...base.schedules, heartbeat: true } }))
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    const row = await screen.findByTestId('crew-heartbeat-row')
    expect(within(row).queryByRole('combobox', { name: 'How often' })).toBeNull()
    fireEvent.click(within(row).getByRole('switch', { name: 'Heartbeat' }))
    await waitFor(() => expect(memberGoals.setSchedules).toHaveBeenCalledWith('scout', 'scout', { heartbeat: true }))
    expect(await within(row).findByRole('combobox', { name: 'How often' })).toBeEnabled()
    expect(within(row).getByTestId('crew-heartbeat-sub').textContent).toBe('Each run uses credits.')
  })

  it('changes the heartbeat interval through its picker', async () => {
    touch.on = true
    try {
      const base = record()
      const on = record({ schedules: { ...base.schedules, heartbeat: true } })
      memberGoals.get.mockResolvedValue(on)
      memberGoals.setSchedules.mockResolvedValue(record({ schedules: { ...on.schedules, interval: 60 } }))
      renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
      const row = await screen.findByTestId('crew-heartbeat-row')
      const picker = within(row).getByRole('combobox', { name: 'How often' })
      expect(Array.from((picker as HTMLSelectElement).options).map(o => o.value)).toEqual(['10', '30', '60', '120', '240'])
      // Each option names its own daily bound, so the user can size the spend before choosing.
      // Intl puts a no-break space between number and unit; compare the words.
      expect(Array.from((picker as HTMLSelectElement).options).map(o => (o.textContent ?? '').replace(/\s/g, ' '))).toEqual([
        'Every 10 min · up to 144 runs a day',
        'Every 30 min · up to 48 runs a day',
        'Every 1 hr · up to 24 runs a day',
        'Every 2 hr · up to 12 runs a day',
        'Every 4 hr · up to 6 runs a day',
      ])
      fireEvent.change(picker, { target: { value: '60' } })
      await waitFor(() => expect(memberGoals.setSchedules).toHaveBeenCalledWith('scout', 'scout', { interval: 60 }))
    } finally {
      touch.on = false
    }
  })

  it('keeps the heartbeat to its active hours, counting only the wakes inside them', async () => {
    touch.on = true
    try {
      const base = record()
      const on = record({ schedules: { ...base.schedules, heartbeat: true, active_from: 8, active_to: 20 } })
      memberGoals.get.mockResolvedValue(on)
      memberGoals.setSchedules.mockResolvedValue(on)
      renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
      const row = await screen.findByTestId('crew-heartbeat-row')
      expect(within(row).getByTestId('crew-heartbeat-hours')).toHaveTextContent('Only between')
      // Start, dash and end wrap as one group, so the end never sits alone.
      const range = within(row).getByTestId('crew-heartbeat-hours-range')
      expect(range.className).toMatch(/\bwhitespace-nowrap\b/)
      expect(range.querySelectorAll('select')).toHaveLength(2)
      // Twelve hours at the hourly default make twelve wakes, not twenty-four.
      expect(within(row).getByRole('combobox', { name: 'How often' })).toHaveTextContent(/Every 1 hr · up to 12 runs a day/)
      const from = within(row).getByRole('combobox', { name: 'Active from' }) as HTMLSelectElement
      const until = within(row).getByRole('combobox', { name: 'Active until' }) as HTMLSelectElement
      expect(from.value).toBe('8')
      expect(Array.from(from.options).map(o => o.textContent)).toHaveLength(24)
      // The end offers only the hours after the start, up to the end of the day.
      expect(Array.from(until.options).map(o => o.value)).toEqual(Array.from({ length: 16 }, (_, i) => String(i + 9)))
      expect(until.options[until.options.length - 1].textContent).toBe('24:00')
      // A start past the end moves the end to the hour after it.
      fireEvent.change(from, { target: { value: '21' } })
      await waitFor(() => expect(memberGoals.setSchedules).toHaveBeenCalledWith('scout', 'scout', { active_from: 21, active_to: 22 }))
    } finally {
      touch.on = false
    }
  })

  it('keeps the heartbeat switch disabled while there is no goal, and says why', async () => {
    memberGoals.get.mockResolvedValue(record({ goals: [], key_results: [] }))
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    const row = await screen.findByTestId('crew-heartbeat-row')
    expect(within(row).getByRole('switch', { name: 'Heartbeat' })).toHaveAttribute('aria-disabled', 'true')
    expect(row).toHaveTextContent('Set a goal to turn these on.')
    fireEvent.click(within(row).getByRole('switch', { name: 'Heartbeat' }))
    expect(memberGoals.setSchedules).not.toHaveBeenCalled()
  })

  it('reports a failed heartbeat save with a hand-off', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.setSchedules.mockRejectedValue(new Error('save failed'))
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    const row = await screen.findByTestId('crew-heartbeat-row')
    fireEvent.click(within(row).getByRole('switch', { name: 'Heartbeat' }))
    const notice = await screen.findByTestId('crew-heartbeat-error')
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
    expect(within(row).getByRole('switch', { name: 'Heartbeat' })).toHaveAttribute('aria-checked', 'false')
  })

  it('reports a failed goal-record read where the heartbeat row would be', async () => {
    memberGoals.get.mockRejectedValueOnce(new Error('read failed')).mockResolvedValue(record())
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    const notice = await screen.findByTestId('crew-heartbeat-load-error')
    expect(notice).toHaveTextContent("Couldn't load the goals.")
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
    expect(screen.queryByTestId('crew-heartbeat-row')).toBeNull()
    fireEvent.click(within(notice).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByTestId('crew-heartbeat-row')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-heartbeat-load-error')).toBeNull()
  })

  it('publishes a heartbeat write as busy to the host guard until it settles', async () => {
    let finish: (value: MemberGoals) => void = () => {}
    const base = record()
    memberGoals.get.mockResolvedValue(base)
    memberGoals.setSchedules.mockReturnValue(new Promise<MemberGoals>(resolve => { finish = resolve }))
    const onBusyChange = vi.fn()
    renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" onBusyChange={onBusyChange} />)
    const row = await screen.findByTestId('crew-heartbeat-row')
    fireEvent.click(within(row).getByRole('switch', { name: 'Heartbeat' }))
    await waitFor(() => expect(onBusyChange).toHaveBeenLastCalledWith(false, true))
    expect(within(row).getByRole('switch', { name: 'Heartbeat' })).toHaveAttribute('aria-disabled', 'true')
    await act(async () => { finish(record({ schedules: { ...base.schedules, heartbeat: true } })) })
    await waitFor(() => expect(onBusyChange).toHaveBeenLastCalledWith(false, false))
  })

  it('shows the weekday and day-of-month pickers only under their switch while it is on', async () => {
    const off = record()
    memberGoals.get.mockResolvedValue(off)
    const { unmount } = renderWithProviders(<CrewHeartbeatRow slug="scout" member="scout" />)
    fireEvent.click(await screen.findByTestId('crew-checkin-daily'))
    expect(screen.queryByRole('combobox', { name: 'Day of the week' })).toBeNull()
    expect(screen.queryByRole('combobox', { name: 'Day of the month' })).toBeNull()
    unmount()
    memberGoals.get.mockResolvedValue(record({ schedules: { ...off.schedules, weekly: true } }))
    await openCheckIns()
    expect(await screen.findByRole('combobox', { name: 'Day of the week' })).toBeEnabled()
    expect(screen.queryByRole('combobox', { name: 'Day of the month' })).toBeNull()
  })

  it('disables both pickers when there is no goal, whatever the switches say', async () => {
    const base = record()
    memberGoals.get.mockResolvedValue(record({ goals: [], schedules: { ...base.schedules, weekly: true, monthly: true } }))
    await openCheckIns()
    expect(await screen.findByRole('combobox', { name: 'Day of the week' })).toBeDisabled()
    expect(screen.getByRole('combobox', { name: 'Day of the month' })).toBeDisabled()
  })

  it('keeps the goal draft when its save fails and returns to the first page once a save lands', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.setGoal.mockRejectedValueOnce(new Error('boom'))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click(await screen.findByTestId('crew-goals-goal'))
    fireEvent.change(screen.getByTestId('crew-goals-long-term-input'), { target: { value: 'A new goal' } })
    fireEvent.click(screen.getByTestId('crew-goals-long-term-save'))
    expect(await screen.findByTestId('crew-goals-save-error')).toBeInTheDocument()
    expect(screen.getByTestId('crew-goals-long-term-input')).toHaveValue('A new goal')
    memberGoals.setGoal.mockResolvedValueOnce(record({ goals: [goal(1, 'A new goal')] }))
    fireEvent.click(screen.getByTestId('crew-goals-long-term-save'))
    await waitFor(() => expect(screen.queryByTestId('crew-goals-long-term-input')).toBeNull())
    expect(await screen.findByTestId('crew-goals-long-term-text')).toHaveTextContent('A new goal')
  })

  it('keeps an unsaved draft when its goal is removed elsewhere, until Discard', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.setGoal.mockRejectedValueOnce(new Error('missing'))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click(await screen.findByTestId('crew-goals-goal'))
    fireEvent.change(screen.getByTestId('crew-goals-long-term-input'), { target: { value: 'My unsaved words' } })
    // Another tab removed the goal: the refused save refetches a record without it.
    memberGoals.get.mockResolvedValue(record({ goals: [], removed_goal: { id: 'g00000001', text: 'Keep the release notes current', at: NOW } }))
    fireEvent.click(screen.getByTestId('crew-goals-long-term-save'))
    expect(await screen.findByTestId('crew-goals-page-gone')).toBeInTheDocument()
    expect(screen.getByTestId('crew-goals-gone-draft')).toHaveValue('My unsaved words')
    fireEvent.click(screen.getByTestId('crew-goals-gone-discard'))
    await waitFor(() => expect(screen.queryByTestId('crew-goals-page-gone')).toBeNull())
  })

  it('saves a goal by its id against the text it started editing from', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.setGoal.mockResolvedValue(record({ goals: [goal(1, 'Mine')] }))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click(await screen.findByTestId('crew-goals-goal'))
    fireEvent.change(screen.getByTestId('crew-goals-long-term-input'), { target: { value: 'Mine' } })
    fireEvent.click(screen.getByTestId('crew-goals-long-term-save'))
    await waitFor(() => expect(memberGoals.setGoal).toHaveBeenCalledWith('scout', 'scout', 'Mine', 'g00000001', 'Keep the release notes current'))
  })

  it('names the invisible characters a save took out where it leaves the user, and none for a clean save', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.setGoal.mockResolvedValue({ ...record({ goals: [goal(1, 'Ship the badge')] }), dropped_characters: ['U+200D', 'U+202E'] })
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click(await screen.findByTestId('crew-goals-goal'))
    fireEvent.change(screen.getByTestId('crew-goals-long-term-input'), { target: { value: 'Ship\u200d the badge\u202e' } })
    fireEvent.click(screen.getByTestId('crew-goals-long-term-save'))
    // A goal's page closes on its save, so the note is on the first page.
    expect(await screen.findByTestId('crew-goals-dropped-characters')).toHaveTextContent(
      'Saved without an invisible character (U+200D) and an invisible character (U+202E).',
    )
    expect(screen.queryByTestId('crew-goals-long-term-input')).toBeNull()
    // A milestone's editor closes on the milestone's page, which shows it.
    memberGoals.setKeyResults.mockResolvedValueOnce({ ...record(), dropped_characters: ['U+2066'] })
    fireEvent.click((await screen.findAllByTestId('goal-key-result-open'))[1])
    expect(screen.queryByTestId('crew-goals-dropped-characters')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Edit milestone' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByTestId('crew-goals-dropped-characters')).toHaveTextContent('Saved without an invisible character (U+2066).')
    memberGoals.setKeyResults.mockResolvedValueOnce(record())
    fireEvent.click(screen.getByRole('button', { name: 'Edit milestone' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(memberGoals.setKeyResults).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('crew-goals-dropped-characters')).toBeNull())
  })

  it('saves a milestone edit against the set it started from, keyed by id', async () => {
    const a = { id: 'k0000000a', text: 'A', target: '1', current: '', updated_at: 0, readings: [], goal_ids: [] }
    const b = { id: 'k0000000b', text: 'B', target: '2', current: '', updated_at: 0, readings: [], goal_ids: [] }
    const c = { id: 'k0000000c', text: 'C', target: '3', current: '', updated_at: 0, readings: [], goal_ids: [] }
    memberGoals.get.mockResolvedValue(record({ key_results: [a, b, c] }))
    memberGoals.setKeyResults.mockRejectedValue(new Error('changed_meanwhile'))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click((await screen.findAllByTestId('goal-key-result-open'))[1])
    fireEvent.click(screen.getByRole('button', { name: 'Edit milestone' }))
    fireEvent.change(screen.getByDisplayValue('B'), { target: { value: 'B2' } })
    const getsBeforeSave = memberGoals.get.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(memberGoals.setKeyResults).toHaveBeenCalledTimes(1))
    const [, , items, expected] = memberGoals.setKeyResults.mock.calls[0]
    // Each item names its milestone by id, so the reworded B keeps its readings.
    expect(items).toEqual([
      { id: 'k0000000a', text: 'A', target: '1' },
      { id: 'k0000000b', text: 'B2', target: '2' },
      { id: 'k0000000c', text: 'C', target: '3' },
    ])
    expect(expected).toEqual([{ text: 'A', target: '1' }, { text: 'B', target: '2' }, { text: 'C', target: '3' }])
    // The refused save re-reads the record, so the next try compares against
    // what is stored now; the draft is kept on its page.
    await waitFor(() => expect(memberGoals.get.mock.calls.length).toBeGreaterThan(getsBeforeSave))
    expect(screen.getByDisplayValue('B2')).toBeInTheDocument()
    expect(screen.getByTestId('crew-goals-save-error')).toBeInTheDocument()
  })

  it('turns on one check-in at a time', async () => {
    memberGoals.get.mockResolvedValue(record())
    const base = record()
    memberGoals.setSchedules.mockResolvedValue(record({ schedules: { ...base.schedules, weekly: true } }))
    const page = await openCheckIns()
    fireEvent.click(within(page).getByRole('switch', { name: 'Weekly report' }))
    await waitFor(() => expect(memberGoals.setSchedules).toHaveBeenCalledWith('scout', 'scout', { weekly: true }))
    // The saved record is what the switch shows next.
    await waitFor(() => expect(within(page).getByRole('switch', { name: 'Weekly report' })).toHaveAttribute('aria-checked', 'true'))
    expect(memberGoals.setSchedules).toHaveBeenCalledTimes(1)
  })

  it('sizes the touch day pickers on their wrapper, so the chevron sits inside the box', async () => {
    touch.on = true
    try {
      const base = record()
      memberGoals.get.mockResolvedValue(record({ schedules: { ...base.schedules, weekly: true, monthly: true } }))
      const page = await openCheckIns()
      const pickers = Array.from(page.querySelectorAll('select'))
      expect(pickers).toHaveLength(2)
      for (const sel of pickers) {
        expect(sel.parentElement?.style.width).toBe('11rem')
        expect(sel.className).not.toMatch(/\bh-8\b/)
        expect(sel.className).not.toMatch(/\bw-44\b/)
      }
    } finally {
      touch.on = false
    }
  })

  it('pushes its pages onto the profile card through the card host', async () => {
    memberGoals.get.mockResolvedValue(record())
    const host = document.createElement('div')
    document.body.appendChild(host)
    const open = vi.fn()
    const close = vi.fn()
    renderWithProviders(
      <ProfilePagePushContext.Provider value={{ open, close, host }}>
        <CrewGoalsPane slug="scout" member="scout" name="Scout" />
      </ProfilePagePushContext.Provider>,
    )
    fireEvent.click((await screen.findAllByTestId('goal-key-result-open'))[0])
    await waitFor(() => expect(open).toHaveBeenCalledWith('PRs with a description', expect.any(Function)))
    // The page renders into the card's host; the first page stays under it.
    expect(within(host).getByTestId('crew-goals-kr-page')).toBeInTheDocument()
    expect(screen.getByTestId('crew-goals-pane')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-goals-back')).toBeNull()
    host.remove()
  })

  it('closes a pushed goal page once its goal is removed, without re-pushing it as a new goal', async () => {
    const full = record()
    memberGoals.get.mockResolvedValue(full)
    memberGoals.removeGoal.mockResolvedValue(record({ goals: [], removed_goal: { id: 'g00000001', text: 'Keep the release notes current', at: NOW } }))
    const host = document.createElement('div')
    document.body.appendChild(host)
    const open = vi.fn()
    const close = vi.fn()
    renderWithProviders(
      <ProfilePagePushContext.Provider value={{ open, close, host }}>
        <CrewGoalsPane slug="scout" member="scout" name="Scout" />
      </ProfilePagePushContext.Provider>,
    )
    fireEvent.click(await screen.findByTestId('crew-goals-goal'))
    await waitFor(() => expect(open).toHaveBeenCalledTimes(1))
    fireEvent.click(within(host).getByTestId('crew-goals-goal-remove'))
    await waitFor(() => expect(close).toHaveBeenCalled())
    expect(open).toHaveBeenCalledTimes(1)
    expect(await screen.findByTestId('crew-goals-goal-undo-row')).toBeInTheDocument()
    host.remove()
  })

  it('lists every goal with a coloured dot that cycles past five', async () => {
    const goals = Array.from({ length: 7 }, (_, i) => goal(i + 1, `Goal text ${i + 1}`))
    memberGoals.get.mockResolvedValue(record({ goals }))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    const list = await screen.findByTestId('crew-goals-goal-list')
    const rows = within(list).getAllByTestId('crew-goals-goal')
    expect(rows).toHaveLength(7)
    const circles = within(list).getAllByTestId('goal-number')
    expect(circles.map(c => c.dataset.goalNumber)).toEqual(['1', '2', '3', '4', '5', '6', '7'])
    // A dot only: no numeral drawn.
    expect(circles.every(c => c.textContent === '')).toBe(true)
    expect(circles[0]).toHaveAccessibleName('Goal 1')
    expect(circles[0].style.background).toBe(GOAL_COLORS[0])
    // Goal 6 reuses goal 1's colour.
    expect(circles[5].style.background).toBe(GOAL_COLORS[0])
    expect(goalColor(5)).toBe(GOAL_COLORS[0])
    // No ok/warn hue among the goal colours.
    expect(GOAL_COLORS.join(' ')).not.toMatch(/--(ok|warn|tile-green|tile-orange)/)
    // The card itself is not a button; the list's last row is, and there is no cap hiding it.
    expect(screen.getByTestId('crew-goals-long-term').tagName).toBe('SECTION')
    const add = screen.getByRole('button', { name: 'Create a goal' })
    expect(add).toBe(screen.getByTestId('crew-goals-add'))
    expect(within(list).getAllByRole('listitem').at(-1)).toContainElement(add)
  })

  it("shows each milestone's linked goals as their dots, and nothing when none is linked", async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    const [first, second] = await screen.findAllByTestId('goal-key-result')
    const linked = within(first).getByTestId('goal-key-result-goals')
    const circle = within(linked).getByTestId('goal-number')
    expect(circle).toHaveAccessibleName('Goal 1')
    expect(circle.style.background).toBe(GOAL_COLORS[0])
    expect(circle).toHaveAttribute('title', 'Keep the release notes current')
    expect(within(second).queryByTestId('goal-key-result-goals')).toBeNull()
  })

  it('shows the Create a goal row with no goal, under the empty line, with no editor or header button', async () => {
    memberGoals.get.mockResolvedValue(record({ goals: [], key_results: [] }))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    const card = await screen.findByTestId('crew-goals-long-term')
    expect(card).toHaveTextContent('No goal yet.')
    expect(within(card).getByTestId('crew-goals-add')).toHaveTextContent('Create a goal')
    // One button in the card, and it is the row: no "+" in the header, no "Write a goal".
    expect(within(card).getAllByRole('button')).toHaveLength(1)
    expect(screen.queryByTestId('crew-goals-edit')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Add a goal' })).toBeNull()
    expect(screen.queryByTestId('crew-goals-long-term-input')).toBeNull()
  })

  it('opens the New goal modal from Create a goal and starts the goal in the chat', async () => {
    memberGoals.get.mockResolvedValue(record())
    const onSendToChat = vi.fn().mockResolvedValueOnce('refused').mockResolvedValueOnce('dispatched')
    const onSent = vi.fn()
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" onSendToChat={onSendToChat} onSent={onSent} />)
    expect(screen.queryByRole('dialog')).toBeNull()
    fireEvent.click(await screen.findByTestId('crew-goals-add'))
    // Opening the modal sends nothing and opens no editor.
    expect(onSendToChat).not.toHaveBeenCalled()
    expect(screen.queryByTestId('crew-goals-long-term-input')).toBeNull()
    expect(screen.queryByTestId('crew-goals-goal-page')).toBeNull()
    const dialog = screen.getByRole('dialog', { name: 'New goal' })
    const body = within(dialog).getByTestId('crew-goals-new-goal')
    expect(body).toHaveTextContent('A goal is the big thing you want Scout to make happen.')
    expect(body).toHaveTextContent('You say it.')
    expect(body).toHaveTextContent('Scout writes it down.')
    expect(body).toHaveTextContent('Scout keeps at it.')
    const send = within(body).getByTestId('crew-goals-new-goal-send')
    expect(send).toHaveTextContent('Tell Scout what to aim for')
    expect(within(body).getAllByRole('button')).toEqual([send])
    expect(send).toBeEnabled()
    // A refused send says so, hands off (nothing typed to lose) and keeps the modal open.
    fireEvent.click(send)
    const notice = await screen.findByTestId('crew-goals-new-goal-error')
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
    expect(screen.getByRole('dialog', { name: 'New goal' })).toBeInTheDocument()
    expect(onSent).not.toHaveBeenCalled()
    expect(memberGoals.setGoal).not.toHaveBeenCalled()
    // A dispatched send closes the modal and tells the host.
    fireEvent.click(screen.getByTestId('crew-goals-new-goal-send'))
    await waitFor(() => expect(onSendToChat).toHaveBeenCalledTimes(2))
    expect(onSendToChat).toHaveBeenLastCalledWith(NEW_GOAL_MESSAGE)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(onSent).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('crew-goals-new-goal')).toBeNull()
  })

  it.each(['unknown', 'response-late', 'transport-error'] as const)('on a %s receipt says the delivery is unconfirmed and offers the chat, never a second send', async status => {
    memberGoals.get.mockResolvedValue(record())
    const onSendToChat = vi.fn().mockResolvedValue(status)
    const onSent = vi.fn()
    const { rerender } = renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" onSendToChat={onSendToChat} onSent={onSent} />)
    fireEvent.click(await screen.findByTestId('crew-goals-add'))
    fireEvent.click(screen.getByTestId('crew-goals-new-goal-send'))
    const notice = await screen.findByTestId('crew-goals-new-goal-unconfirmed')
    // The dialog has no composer, so the notice claims none.
    expect(notice).toHaveTextContent('Delivery not confirmed — open the chat and check the conversation before sending it again.')
    expect(screen.queryByTestId('crew-goals-new-goal-error')).toBeNull()
    const dialog = screen.getByRole('dialog', { name: 'New goal' })
    expect(onSent).not.toHaveBeenCalled()
    // The thread re-confirming after the reset withdraws the send callback;
    // Open chat sends nothing, so it stays live.
    rerender(<CrewGoalsPane slug="scout" member="scout" name="Scout" onSent={onSent} />)
    // No Send while unconfirmed: the one button opens the chat instead.
    expect(within(dialog).queryByTestId('crew-goals-new-goal-send')).toBeNull()
    const open = within(dialog).getByTestId('crew-goals-new-goal-open-chat')
    expect(open).toHaveTextContent('Open chat')
    expect(open).toBeEnabled()
    fireEvent.click(open)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(onSent).toHaveBeenCalledTimes(1)
    expect(onSendToChat).toHaveBeenCalledTimes(1)
  })

  it('treats a rejected send callback as an unconfirmed delivery', async () => {
    memberGoals.get.mockResolvedValue(record())
    const onSendToChat = vi.fn().mockRejectedValue(new Error('connection lost'))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" onSendToChat={onSendToChat} />)
    fireEvent.click(await screen.findByTestId('crew-goals-add'))
    fireEvent.click(screen.getByTestId('crew-goals-new-goal-send'))
    expect(await screen.findByTestId('crew-goals-new-goal-unconfirmed')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'New goal' })).toBeInTheDocument()
  })

  it('edits an existing goal only from its row: the new-goal intro is not on its page', async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click(await screen.findByTestId('crew-goals-goal'))
    const page = screen.getByTestId('crew-goals-goal-page')
    expect(within(page).getByTestId('crew-goals-long-term-input')).toHaveValue('Keep the release notes current')
    expect(within(page).getByTestId('crew-goals-goal-remove')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-goals-new-goal-intro')).toBeNull()
    expect(screen.queryByTestId('crew-goals-new-goal')).toBeNull()
    // The goal's page carries one more header: its milestones.
    expect(screen.getAllByTestId('goal-section-icon').at(-1)?.nextElementSibling).toHaveTextContent('Milestones for this goal')
  })

  it("opens a goal's page with its linked milestones, removes it and offers an Undo", async () => {
    const full = record()
    const removed = record({
      goals: [],
      key_results: full.key_results.map(k => ({ ...k, goal_ids: [] })),
      removed_goal: { id: 'g00000001', text: 'Keep the release notes current', at: NOW },
    })
    memberGoals.get.mockResolvedValue(full)
    memberGoals.removeGoal.mockResolvedValue(removed)
    memberGoals.restoreGoal.mockResolvedValue(full)
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click(await screen.findByTestId('crew-goals-goal'))
    const page = screen.getByTestId('crew-goals-goal-page')
    expect(within(page).queryByTestId('crew-goals-new-goal-intro')).toBeNull()
    const milestones = within(page).getByTestId('crew-goals-goal-milestones')
    expect(within(milestones).getAllByTestId('crew-goals-goal-milestone')).toHaveLength(1)
    expect(within(milestones).getByText('PRs with a description')).toBeInTheDocument()
    fireEvent.click(within(page).getByTestId('crew-goals-goal-remove'))
    await waitFor(() => expect(memberGoals.removeGoal).toHaveBeenCalledWith('scout', 'scout', 'g00000001'))
    const card = await screen.findByTestId('crew-goals-long-term')
    await waitFor(() => expect(screen.queryByTestId('crew-goals-goal-page')).toBeNull())
    expect(await within(card).findByText('Goal removed')).toBeInTheDocument()
    fireEvent.click(within(card).getByTestId('crew-goals-goal-undo'))
    await waitFor(() => expect(memberGoals.restoreGoal).toHaveBeenCalledWith('scout', 'scout', 'g00000001'))
    expect(await screen.findAllByTestId('crew-goals-goal')).toHaveLength(1)
  })

  it('shows no Undo for a removal made before the tab was opened', async () => {
    memberGoals.get.mockResolvedValue(record({
      removed_goal: { id: 'g00000009', text: 'Old goal', at: NOW },
      removed_key_result: { id: 'k00000009', text: 'Old milestone', at: NOW },
    }))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    await screen.findAllByTestId('crew-goals-goal')
    expect(screen.queryByTestId('crew-goals-goal-undo-row')).toBeNull()
    expect(screen.queryByTestId('crew-goals-kr-undo-row')).toBeNull()
  })

  it('has no track row: the New goal modal is the one door into the chat', async () => {
    memberGoals.get.mockResolvedValue(record())
    const onSendToChat = vi.fn().mockResolvedValue('dispatched')
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" onSendToChat={onSendToChat} />)
    await screen.findByTestId('crew-goals-key-results')
    expect(screen.queryByTestId('crew-goals-track')).toBeNull()
    expect(screen.queryByText(/should track/)).toBeNull()
    expect(screen.getByTestId('crew-goals-add')).toBeInTheDocument()
  })

  it.each(['goal', 'milestone'] as const)('keeps the %s draft without offering an error hand-off', async (kind) => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.setGoal.mockRejectedValue(new Error('save failed'))
    memberGoals.setKeyResults.mockRejectedValue(new Error('save failed'))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    let input: HTMLElement
    if (kind === 'goal') {
      fireEvent.click(await screen.findByTestId('crew-goals-goal'))
      input = screen.getByTestId('crew-goals-long-term-input')
    } else {
      fireEvent.click((await screen.findAllByTestId('goal-key-result-open'))[0])
      fireEvent.click(screen.getByRole('button', { name: 'Edit milestone' }))
      input = screen.getByLabelText('Milestone')
      fireEvent.change(screen.getByLabelText('Aiming for'), { target: { value: '31' } })
    }
    fireEvent.change(input, { target: { value: 'Keep this unsaved text' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    const notice = await screen.findByTestId('crew-goals-save-error')
    expect(within(notice).queryByRole('button', { name: 'Ask the agent' })).toBeNull()
    expect(input).toHaveValue('Keep this unsaved text')
    if (kind === 'milestone') expect(screen.getByLabelText('Aiming for')).toHaveValue('31')
  })

  it('offers an error hand-off for a failed check-in change', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.setSchedules.mockRejectedValue(new Error('save failed'))
    const page = await openCheckIns()
    fireEvent.click(within(page).getByRole('switch', { name: 'Weekly report' }))
    // The page is over the card, so the failure is said on the page itself.
    const notice = await within(page).findByTestId('crew-checkins-error')
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
    expect(within(page).getByRole('switch', { name: 'Weekly report' })).toHaveAttribute('aria-checked', 'false')
  })

  it.each(['goal', 'kr'] as const)('offers an error hand-off for a failed %s Undo', async (kind) => {
    const full = record()
    const removed = kind === 'goal'
      ? record({ goals: [], removed_goal: { id: 'g00000001', text: full.goals[0].text, at: NOW } })
      : record({ key_results: full.key_results.slice(1), removed_key_result: { id: 'k00000001', text: full.key_results[0].text, at: NOW } })
    memberGoals.get.mockResolvedValueOnce(full).mockResolvedValue(removed)
    memberGoals.removeGoal.mockResolvedValue(removed)
    memberGoals.removeKeyResult.mockResolvedValue(removed)
    memberGoals.restoreGoal.mockRejectedValue(new Error('undo failed'))
    memberGoals.restoreKeyResult.mockRejectedValue(new Error('undo failed'))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click(kind === 'goal' ? await screen.findByTestId('crew-goals-goal') : (await screen.findAllByTestId('goal-key-result-open'))[0])
    fireEvent.click(screen.getByTestId(`crew-goals-${kind}-remove`))
    fireEvent.click(await screen.findByTestId(`crew-goals-${kind}-undo`))
    const notice = await screen.findByTestId('crew-goals-save-error')
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
  })

  it('offers a hand-off for milestone removal but not while its editor holds a draft', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.removeKeyResult.mockRejectedValue(new Error('remove failed'))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    fireEvent.click((await screen.findAllByTestId('goal-key-result-open'))[0])
    fireEvent.click(screen.getByTestId('crew-goals-kr-remove'))
    const notice = await screen.findByTestId('crew-goals-save-error')
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Edit milestone' }))
    fireEvent.change(screen.getByLabelText('Milestone'), { target: { value: 'Keep this unsaved milestone' } })
    expect(within(notice).queryByRole('button', { name: 'Ask the agent' })).toBeNull()
    expect(screen.getByLabelText('Milestone')).toHaveValue('Keep this unsaved milestone')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
  })

  it('still offers Create a goal without a thread to send to, but the modal cannot send', async () => {
    memberGoals.get.mockResolvedValue(record())
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    const add = await screen.findByTestId('crew-goals-add')
    expect(add).toHaveTextContent('Create a goal')
    fireEvent.click(add)
    const dialog = screen.getByRole('dialog', { name: 'New goal' })
    expect(within(dialog).getByTestId('crew-goals-new-goal')).toHaveTextContent('A goal is the big thing you want Scout to make happen.')
    expect(within(dialog).getByTestId('crew-goals-new-goal-send')).toBeDisabled()
  })
})

describe('CrewGoalsPane without spend', () => {
  it('carries no Credits used or Usage card: the Profile tab has them', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: { status: 'reported', credits: 3.75, partial: false } }))
    renderWithProviders(<CrewGoalsPane slug="scout" member="scout" name="Scout" />)
    await screen.findByTestId('crew-goals-key-results')
    expect(screen.queryByTestId('crew-goals-spend')).toBeNull()
    expect(screen.queryByTestId('crew-goals-usage')).toBeNull()
    expect(memberGoals.usage).not.toHaveBeenCalled()
  })
})

describe('CrewSpendSections credits used', () => {
  const spendCard = async () => screen.findByTestId('crew-goals-spend')

  it('shows the credits the work used, before the usage', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: { status: 'reported', credits: 3.75, partial: false } }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await spendCard()
    expect(within(card).getByRole('heading', { name: 'Credits used' })).toBeInTheDocument()
    expect(within(card).getByTestId('crew-goals-spend-value')).toHaveTextContent('3.75 credits')
    expect(card).toHaveTextContent("Credits reported by the sessions doing Scout's tasks.")
    expect(screen.getAllByRole('heading', { level: 3 })[0]).toHaveTextContent('Credits used')
  })

  it('says the credits could not be loaded when the goal read fails, and keeps Usage', async () => {
    memberGoals.get.mockRejectedValueOnce(new Error('boom')).mockResolvedValue(record({ spend: { status: 'reported', credits: 3.75, partial: false } }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const notice = await screen.findByTestId('crew-spend-error')
    expect(notice).toHaveTextContent("Couldn't load the credits used.")
    expect(screen.queryByTestId('crew-goals-spend')).toBeNull()
    await waitFor(() => expect(memberGoals.usage).toHaveBeenCalled())
    fireEvent.click(within(notice).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByTestId('crew-goals-spend')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-spend-error')).toBeNull()
  })

  it('says "at least" when the fold could not carry all the work', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: { status: 'reported', credits: 12.5, partial: true } }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    expect(within(await spendCard()).getByTestId('crew-goals-spend-value')).toHaveTextContent('At least 12.5 credits')
  })

  it('says not reported, never zero, when nothing was metered', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: { status: 'not_reported', partial: false } }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const value = within(await spendCard()).getByTestId('crew-goals-spend-value')
    expect(value).toHaveTextContent('Not reported')
    expect(value).not.toHaveTextContent('0')
  })

  it('says it is still counting while the gateway reads the work for the first time', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: { status: 'pending' } }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    expect(within(await spendCard()).getByTestId('crew-goals-spend-value')).toHaveTextContent('Still counting')
  })

  it('shows no spend card when the gateway could not read it', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: null }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    await waitFor(() => expect(memberGoals.get).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByTestId('crew-goals-spend')).toBeNull()
  })

  it('keeps the spend line across a save, whose answer carries none', async () => {
    const full = record({ spend: { status: 'reported', credits: 3.75, partial: false } })
    memberGoals.get.mockResolvedValue(full)
    memberGoals.removeKeyResult.mockResolvedValue(record({
      key_results: full.key_results.slice(1),
      removed_key_result: { id: 'k00000001', text: 'PRs with a description', at: NOW },
    }))
    renderWithProviders(<><CrewGoalsPane slug="scout" member="scout" name="Scout" /><CrewSpendSections slug="scout" member="scout" name="Scout" /></>)
    fireEvent.click((await screen.findAllByTestId('goal-key-result-open'))[0])
    fireEvent.click(screen.getByTestId('crew-goals-kr-remove'))
    const section = await screen.findByTestId('crew-goals-key-results')
    expect(await within(section).findByText('Milestone removed')).toBeInTheDocument()
    expect(within(screen.getByTestId('crew-goals-spend')).getByTestId('crew-goals-spend-value')).toHaveTextContent('3.75 credits')
  })

  it('keeps the spend line across a heartbeat save, which writes the same record', async () => {
    const full = record({ spend: { status: 'reported', credits: 3.75, partial: false } })
    memberGoals.get.mockResolvedValue(full)
    memberGoals.setSchedules.mockResolvedValue(record({ schedules: { ...full.schedules, heartbeat: true } }))
    renderWithProviders(<><CrewSpendSections slug="scout" member="scout" name="Scout" /><CrewHeartbeatRow slug="scout" member="scout" /></>)
    const row = await screen.findByTestId('crew-heartbeat-row')
    await spendCard()
    fireEvent.click(within(row).getByRole('switch', { name: 'Heartbeat' }))
    expect(await within(row).findByRole('combobox', { name: 'How often' })).toBeEnabled()
    expect(within(screen.getByTestId('crew-goals-spend')).getByTestId('crew-goals-spend-value')).toHaveTextContent('3.75 credits')
  })
})

describe('CrewSpendSections usage', () => {
  const kiroStyle: MemberUsage = { status: 'reported', partial: false, credits: 3.75, cost: null, model_calls: null, input_tokens: null, output_tokens: null, last_used: null, models: [], by_day: [] }
  const answer = (usage: MemberUsage | null, days = 7) => ({ slug: 'scout', member: 'scout', days, usage })
  const usageCard = async () => screen.findByTestId('crew-goals-usage')
  const figure = (card: HTMLElement, key: string) => within(card).getByTestId(`crew-goals-usage-${key}`)

  it('shows the 7-day usage right after Credits used, which keeps its own line', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: { status: 'reported', credits: 3.75, partial: false } }))
    memberGoals.usage.mockResolvedValue(answer(kiroStyle))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(memberGoals.usage).toHaveBeenCalledWith('scout', 'scout', 7)
    expect(within(card).getByRole('heading', { name: 'Usage' })).toBeInTheDocument()
    expect(within(card).getByRole('radio', { name: '7 days' })).toHaveAttribute('aria-checked', 'true')
    expect(within(card).getByTestId('crew-goals-usage-body')).toContainElement(within(card).getByRole('radiogroup', { name: 'Usage period' }))
    await screen.findByTestId('crew-goals-spend')
    const sections = screen.getAllByRole('heading', { level: 3 }).map(h => h.textContent)
    expect(sections.indexOf('Credits used')).toBeGreaterThanOrEqual(0)
    expect(sections.indexOf('Credits used')).toBeLessThan(sections.indexOf('Usage'))
    expect(within(screen.getByTestId('crew-goals-spend')).getByTestId('crew-goals-spend-value')).toHaveTextContent('3.75 credits')
    expect(screen.getByTestId('crew-goals-spend')).toHaveTextContent("Credits reported by the sessions doing Scout's tasks.")
    expect(figure(card, 'credits')).toHaveTextContent(/^Chat, task and schedule credits3\.75$/)
    expect(card).toHaveTextContent(
      "Over this period: Scout's chat, with its heartbeat and check-ins, the sessions doing its tasks, and its scheduled jobs' runs and chats. "
      + 'Tokens and model calls count only turns whose agent reports them. '
      + "Not counted: a removed job's runs (a one-time job removes itself after a run that succeeds), workers its scheduled runs start, channel threads and sub-agent turns.",
    )
  })

  it('says not reported, never zero, for a figure no harness reported', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer(kiroStyle))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    for (const key of ['cost', 'model-calls', 'input-tokens', 'output-tokens']) {
      expect(figure(card, key)).toHaveTextContent(/Not reported$/)
      expect(figure(card, key)).not.toHaveTextContent('0')
    }
  })

  it('shows a dollar-billed period in dollars, with its credits not reported', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ status: 'reported', partial: false, credits: null, cost: 0.42, model_calls: 3, input_tokens: 1200, output_tokens: 300, last_used: null, models: [], by_day: [] }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(figure(card, 'credits')).toHaveTextContent(/Not reported$/)
    expect(figure(card, 'cost')).toHaveTextContent(/\$0\.42$/)
    expect(figure(card, 'model-calls')).toHaveTextContent(/^Model calls3$/)
    expect(figure(card, 'input-tokens')).toHaveTextContent(/1,200$/)
    expect(figure(card, 'output-tokens')).toHaveTextContent(/300$/)
  })

  it('reads each period again when the period changes', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockImplementation(async (_slug: string, _member: string, days: number) =>
      answer({ ...kiroStyle, credits: days === 1 ? 1.25 : days === 30 ? 3.25 : 1.75 }, days))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    await waitFor(() => expect(figure(card, 'credits')).toHaveTextContent('1.75'))
    fireEvent.click(within(card).getByRole('radio', { name: 'Today' }))
    await waitFor(() => expect(figure(screen.getByTestId('crew-goals-usage'), 'credits')).toHaveTextContent('1.25'))
    expect(memberGoals.usage).toHaveBeenLastCalledWith('scout', 'scout', 1)
    fireEvent.click(within(screen.getByTestId('crew-goals-usage')).getByRole('radio', { name: '30 days' }))
    await waitFor(() => expect(figure(screen.getByTestId('crew-goals-usage'), 'credits')).toHaveTextContent('3.25'))
    expect(memberGoals.usage).toHaveBeenLastCalledWith('scout', 'scout', 30)
  })

  it('says "at least" when some worker sessions may be missing', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...kiroStyle, partial: true }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(figure(card, 'credits')).toHaveTextContent(/At least 3\.75$/)
    expect(figure(card, 'cost')).toHaveTextContent(/Not reported$/)
  })

  it('says it is still counting while the gateway reads the work for the first time', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ status: 'pending' }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    expect(within(await usageCard()).getByTestId('crew-goals-usage-pending')).toHaveTextContent('Still counting')
  })

  it('says it is still counting, never the last period, while another period is read', async () => {
    memberGoals.get.mockResolvedValue(record())
    let finishToday: (value: ReturnType<typeof answer>) => void = () => {}
    memberGoals.usage.mockImplementation((_slug: string, _member: string, days: number) => days === 1
      ? new Promise<ReturnType<typeof answer>>(resolve => { finishToday = resolve })
      : Promise.resolve(answer({ ...kiroStyle, credits: 1.75 }, days)))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    await waitFor(() => expect(figure(card, 'credits')).toHaveTextContent('1.75'))
    fireEvent.click(within(card).getByRole('radio', { name: 'Today' }))
    await waitFor(() => expect(memberGoals.usage).toHaveBeenLastCalledWith('scout', 'scout', 1))
    const reading = screen.getByTestId('crew-goals-usage')
    expect(await within(reading).findByTestId('crew-goals-usage-pending')).toHaveTextContent('Still counting')
    expect(within(reading).queryByTestId('crew-goals-usage-credits')).toBeNull()
    expect(within(reading).getByRole('radio', { name: 'Today' })).toHaveAttribute('aria-checked', 'true')
    await act(async () => { finishToday(answer({ ...kiroStyle, credits: 1.25 }, 1)) })
    await waitFor(() => expect(figure(screen.getByTestId('crew-goals-usage'), 'credits')).toHaveTextContent('1.25'))
    expect(screen.queryByTestId('crew-goals-usage-pending')).toBeNull()
  })

  it('shows no usage section when the route answers no figures', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: { status: 'reported', credits: 3.75, partial: false } }))
    memberGoals.usage.mockResolvedValue(answer(null))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    await screen.findByTestId('crew-goals-spend')
    await waitFor(() => expect(memberGoals.usage).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByTestId('crew-goals-usage')).toBeNull()
    expect(within(screen.getByTestId('crew-goals-spend')).getByTestId('crew-goals-spend-value')).toHaveTextContent('3.75 credits')
  })

  const LAST_USED = '2026-12-02T14:05:00+00:00'
  const PAUSED_AT = '2026-12-02T15:40:00+00:00'

  it('shows when the Bot last used the model, as a date and time', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...kiroStyle, last_used: LAST_USED }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(figure(card, 'last-used').textContent).toBe(`Last used${fmtDateTime(LAST_USED)}`)
    expect(within(card).queryByTestId('crew-goals-usage-paused-since')).toBeNull()
  })

  it('shows no Last used row when the period counts no row', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer(kiroStyle))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(figure(card, 'credits')).toBeInTheDocument()
    expect(within(card).queryByTestId('crew-goals-usage-last-used')).toBeNull()
  })

  it('shows no Last used row while the figures read At least', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...kiroStyle, partial: true, last_used: LAST_USED }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(figure(card, 'credits')).toHaveTextContent(/At least 3\.75$/)
    expect(within(card).queryByTestId('crew-goals-usage-last-used')).toBeNull()
  })

  it('shows Paused since beside Last used when the page passes a pause time', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...kiroStyle, last_used: LAST_USED }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" pausedAt={PAUSED_AT} />)
    const card = await usageCard()
    expect(figure(card, 'paused-since').textContent).toBe(`Paused since${fmtDateTime(PAUSED_AT)}`)
    expect(figure(card, 'last-used').nextElementSibling).toBe(figure(card, 'paused-since'))
  })

  it('shows no Paused since row with no pause time', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer(kiroStyle))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" pausedAt="" />)
    const card = await usageCard()
    expect(figure(card, 'credits')).toBeInTheDocument()
    expect(within(card).queryByTestId('crew-goals-usage-paused-since')).toBeNull()
  })

  it('shows no Paused since while the card reads Still counting or failed', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ status: 'pending' }))
    const view = renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" pausedAt={PAUSED_AT} />)
    expect(await within(await usageCard()).findByTestId('crew-goals-usage-pending')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-goals-usage-paused-since')).toBeNull()
    view.unmount()
    memberGoals.usage.mockRejectedValue(new Error('boom'))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" pausedAt={PAUSED_AT} />)
    expect(await within(await usageCard()).findByTestId('crew-goals-usage-error')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-goals-usage-paused-since')).toBeNull()
  })

  it('reports a failed read in the card, under the period control', async () => {
    memberGoals.get.mockResolvedValue(record({ spend: { status: 'reported', credits: 3.75, partial: false } }))
    memberGoals.usage.mockRejectedValue(new Error('boom'))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(within(card).getByTestId('crew-goals-usage-error')).toHaveTextContent("Couldn't load the usage.")
    expect(within(card).getByRole('radiogroup', { name: 'Usage period' })).toBeInTheDocument()
    expect(within(card).queryByTestId('crew-goals-usage-figures')).toBeNull()
    expect(within(screen.getByTestId('crew-goals-spend')).getByTestId('crew-goals-spend-value')).toHaveTextContent('3.75 credits')
  })

  const MODELS: MemberUsage = {
    ...kiroStyle,
    credits: 5.25,
    cost: 0.0462,
    models: [
      { model: 'model-b', credits: 3, cost: null },
      { model: 'model-a', credits: 2, cost: null },
      { model: '', credits: 0.25, cost: 0.0042 },
      { model: 'model-c', credits: null, cost: 0.042 },
    ],
  }
  const byModel = (card: HTMLElement) => within(card).queryByTestId('crew-goals-usage-by-model')
  const modelRows = (card: HTMLElement) => within(card).getAllByTestId('crew-goals-usage-model')

  it('lists one row per model with its value, in the order the gateway sent', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer(MODELS))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(within(card).getByLabelText('By model')).toBeInTheDocument()
    expect(modelRows(card).map(r => r.textContent)).toEqual([
      'model-b3.00 credits', 'model-a2.00 credits', 'Model not reported0.25 credits · $0.0042', 'model-c$0.042',
    ])
  })

  it('reads a credits row in credits, with the unit', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...kiroStyle, models: [{ model: 'model-a', credits: 12.5, cost: null }] }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const [row] = modelRows(await usageCard())
    expect(row.querySelector('dd')).toHaveTextContent(/^12\.5 credits$/)
  })

  it('names a blank model Model not reported', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...kiroStyle, models: [{ model: '', credits: 1, cost: null }] }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const [row] = modelRows(await usageCard())
    expect(row.querySelector('dt')).toHaveTextContent(/^Model not reported$/)
  })

  it('shows a dollar-billed model in dollars', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...kiroStyle, models: [{ model: 'model-c', credits: null, cost: 0.42 }] }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const [row] = modelRows(await usageCard())
    expect(row.querySelector('dd')).toHaveTextContent(/^\$0\.42$/)
  })

  it('shows both units for a model fed by a credits row and a dollar row', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...kiroStyle, models: [{ model: '', credits: 12.5, cost: 0.42 }] }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const [row] = modelRows(await usageCard())
    expect(row.querySelector('dd')).toHaveTextContent(/^12\.5 credits · \$0\.42$/)
  })

  it('lists no model while the figures read At least', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ ...MODELS, partial: true }))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(figure(card, 'credits')).toHaveTextContent(/At least 5\.25$/)
    expect(byModel(card)).toBeNull()
  })

  it('lists no model for a period that counts none, nor while Still counting or failed', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer(kiroStyle))
    let view = renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    const card = await usageCard()
    expect(figure(card, 'credits')).toBeInTheDocument()
    expect(byModel(card)).toBeNull()
    view.unmount()
    memberGoals.usage.mockResolvedValue(answer({ status: 'pending' }))
    view = renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    expect(await within(await usageCard()).findByTestId('crew-goals-usage-pending')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-goals-usage-by-model')).toBeNull()
    view.unmount()
    memberGoals.usage.mockRejectedValue(new Error('boom'))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    expect(await within(await usageCard()).findByTestId('crew-goals-usage-error')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-goals-usage-by-model')).toBeNull()
  })

  const BY_DAY: MemberUsage = {
    ...kiroStyle,
    credits: 3.8,
    cost: 0.0462,
    by_day: [
      { day: '2026-01-10', credits: 0.5, cost: null },
      { day: '2026-01-11', credits: 0, cost: null },
      { day: '2026-01-12', credits: null, cost: 0.042 },
      { day: '2026-01-13', credits: 3, cost: 0.0042 },
      { day: '2026-01-14', credits: 0.3, cost: null },
    ],
  }
  const byDay = (card: HTMLElement) => within(card).queryByTestId('crew-goals-usage-by-day')
  const dayRows = (card: HTMLElement) => within(card).getAllByTestId('crew-goals-usage-day')
  const renderUsage = async (usage: MemberUsage) => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer(usage))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    return usageCard()
  }

  it('lists one row per date, oldest first, with its date and value under Credits by day', async () => {
    const card = await renderUsage(BY_DAY)
    expect(within(card).getByLabelText('Credits by day')).toBeInTheDocument()
    expect(dayRows(card).map(r => r.querySelector('dt')?.textContent)).toEqual(['Jan 10', 'Jan 11', 'Jan 12', 'Jan 13', 'Today'])
    expect(dayRows(card).map(r => r.querySelector('dd')?.textContent)).toEqual([
      '0.50 credits', '0.00 credits', '$0.042', '3.00 credits · $0.0042', '0.30 credits',
    ])
  })

  it("keeps each date's label when the device changes time zone without a reload", async () => {
    const before = process.env.TZ
    onTestFinished(() => {
      if (before === undefined) delete process.env.TZ
      else process.env.TZ = before
      __resetFormatterCache()
    })
    __resetFormatterCache()
    const labels = (card: HTMLElement) => dayRows(card).map(r => r.querySelector('dt')?.textContent)
    process.env.TZ = 'Pacific/Pago_Pago'
    const card = await renderUsage(BY_DAY)
    expect(labels(card)).toEqual(['Jan 10', 'Jan 11', 'Jan 12', 'Jan 13', 'Today'])
    process.env.TZ = 'Pacific/Kiritimati'
    fireEvent.click(within(card).getByRole('radio', { name: '30 days' }))
    await waitFor(() => expect(memberGoals.usage).toHaveBeenLastCalledWith('scout', 'scout', 30))
    await waitFor(() => expect(screen.getByTestId('crew-goals-usage-body')).toHaveAttribute('data-fetching', 'false'))
    const again = screen.getByTestId('crew-goals-usage')
    expect(within(again).getByRole('radio', { name: '30 days' })).toHaveAttribute('aria-checked', 'true')
    expect(labels(again)).toEqual(['Jan 10', 'Jan 11', 'Jan 12', 'Jan 13', 'Today'])
  })

  it('reads the last date Today', async () => {
    const rows = dayRows(await renderUsage(BY_DAY))
    expect(rows[rows.length - 1].querySelector('dt')).toHaveTextContent(/^Today$/)
  })

  it('says the first and last days count only part of a day', async () => {
    const card = await renderUsage(BY_DAY)
    expect(within(byDay(card)!).getByText('The first and last days count only part of a day.')).toBeInTheDocument()
  })

  it('reads a dollar-only date in a credits period in dollars, never 0.00 credits', async () => {
    const [, , dollarOnly] = dayRows(await renderUsage(BY_DAY))
    expect(dollarOnly.querySelector('dd')).toHaveTextContent(/^\$0\.042$/)
  })

  it('lists a dollar-only period as Cost by day, a quiet date reading $0.00', async () => {
    const card = await renderUsage({
      ...kiroStyle,
      credits: null,
      cost: 0.35,
      by_day: [
        { day: '2026-01-12', credits: null, cost: 0.1 },
        { day: '2026-01-13', credits: 0, cost: null },
        { day: '2026-01-14', credits: null, cost: 0.25 },
      ],
    })
    expect(within(card).getByLabelText('Cost by day')).toBeInTheDocument()
    expect(within(card).queryByLabelText('Credits by day')).toBeNull()
    expect(dayRows(card).map(r => r.querySelector('dd')?.textContent)).toEqual(['$0.10', '$0.00', '$0.25'])
    expect(byDay(card)).not.toHaveTextContent('credits')
  })

  it('lists no date for a period of one date (Today, or a Bot bound today)', async () => {
    const card = await renderUsage({ ...BY_DAY, by_day: [{ day: '2026-01-14', credits: 0.3, cost: null }] })
    expect(figure(card, 'credits')).toBeInTheDocument()
    expect(byDay(card)).toBeNull()
  })

  it('lists no date while the figures read At least', async () => {
    const card = await renderUsage({ ...BY_DAY, partial: true })
    expect(figure(card, 'credits')).toHaveTextContent(/At least 3\.80$/)
    expect(byDay(card)).toBeNull()
  })

  it('lists no date when the period used nothing', async () => {
    const card = await renderUsage({ ...kiroStyle, credits: 0, by_day: BY_DAY.by_day.map(d => ({ ...d, credits: 0, cost: null })) })
    expect(figure(card, 'credits')).toBeInTheDocument()
    expect(byDay(card)).toBeNull()
  })

  it('keeps the figures and By model of an older gateway that sends no dates, listing none', async () => {
    const older: Record<string, unknown> = { ...MODELS }
    delete older.by_day
    const card = await renderUsage(older as MemberUsage)
    expect(figure(card, 'credits')).toHaveTextContent(/5\.25$/)
    expect(modelRows(card).map(r => r.textContent)).toEqual([
      'model-b3.00 credits', 'model-a2.00 credits', 'Model not reported0.25 credits · $0.0042', 'model-c$0.042',
    ])
    expect(byDay(card)).toBeNull()
  })

  it('lists no date while Still counting or failed', async () => {
    memberGoals.get.mockResolvedValue(record())
    memberGoals.usage.mockResolvedValue(answer({ status: 'pending' }))
    const view = renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    expect(await within(await usageCard()).findByTestId('crew-goals-usage-pending')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-goals-usage-by-day')).toBeNull()
    view.unmount()
    memberGoals.usage.mockRejectedValue(new Error('boom'))
    renderWithProviders(<CrewSpendSections slug="scout" member="scout" name="Scout" />)
    expect(await within(await usageCard()).findByTestId('crew-goals-usage-error')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-goals-usage-by-day')).toBeNull()
  })
})
