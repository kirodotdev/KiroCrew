import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { unregisteredMarkers } from '../../test/guideTargets'
import { cleanup, render, screen, fireEvent, within, act, waitFor } from '@testing-library/react'
import type { MemberRosterRow } from '../../api/client'
import type { CronJob } from '../../types'

/* The crewmate's profile card (crewmate-panel IA), in isolation from the page
 * that feeds it. What is pinned here:
 *
 *   - The rail is the shared `Tablist` with `labels="active"`: every tab keeps
 *     its accessible name, but only the SELECTED one shows its word — the rest
 *     are their icon alone. A rail in a column a third of the row wide cannot
 *     carry five words.
 *   - Profile is a summary with doors, Schedules is the readable list, and
 *     "New schedule" PUSHES the host's create form as a page over the card with
 *     one back control pointing at the crewmate — the card never grows a second
 *     schedules editor of its own.
 *   - Escape pops a pushed page first and closes the card second.
 */

vi.mock('../../components/crew/CrewMonitoredAvatar', () => ({
  default: ({ seed, automation }: { seed: string; automation?: unknown }) => (
    <span data-testid="avatar-stub" data-monitor-active={automation ? 'true' : 'false'}>{seed}</span>
  ),
}))

vi.mock('./CrewHeldLimits', () => ({
  default: ({ member }: { member: { name: string } }) => <section data-testid="held-limits-stub">{member.name}</section>,
}))

vi.mock('./CrewExportView', () => ({
  default: ({ slug, member, name, mode, onDirtyChange }: { slug: string; member: string; name?: string; mode?: string; onDirtyChange?: (d: boolean) => void }) => (
    <div data-testid="export-view-stub" data-mode={mode ?? 'export'} data-name={name ?? ''}>
      {slug}/{member}
      <button type="button" data-testid="export-stub-type" onClick={() => onDirtyChange?.(true)}>type</button>
    </div>
  ),
}))

import { useContext, useState } from 'react'
import { createPortal } from 'react-dom'
import { i18nT } from '../../i18n/t'
import CrewProfilePanel, { PROFILE_TABS, ProfilePagePushContext } from './CrewProfilePanel'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'

/** The export view is `React.lazy`: the first open waits on its import. */
const EXPORT_VIEW_WAIT_MS = 5000

const member = (overrides: Partial<MemberRosterRow> = {}): MemberRosterRow => ({
  name: 'oncall', slug: 'oncall', bound: true, slot_key: 'member-oncall', running: false,
  // `workspace` is the configured workspace's NAME, the way the roster carries it.
  kiro_agent: 'kirocrew', workspace: 'oncall-desk', memory_store: 'default', model: '',
  ...overrides,
} as MemberRosterRow)

const NOW = 1_800_000_000
const JOBS: CronJob[] = [
  { id: 'j1', name: 'triage new issues', message: 'go', enabled: true, schedule: '0 9 * * *', last_status: 'ok', next_run_ts: NOW + 600 } as CronJob,
  { id: 'j2', name: 'weekly digest', message: 'go', enabled: false, schedule: 'every 7d', last_status: '' } as CronJob,
]

type Handlers = {
  onClose: ReturnType<typeof vi.fn>
  onEdit: ReturnType<typeof vi.fn>
  onOpenFiles: ReturnType<typeof vi.fn>
  onOpenSchedule: ReturnType<typeof vi.fn>
  /** The host's draft guard for a pushed page's back action. The default here lets
   *  every back through; the guard case below replaces it with one that refuses. */
  onRequestBack: ReturnType<typeof vi.fn>
}

function setup(overrides: Partial<Parameters<typeof CrewProfilePanel>[0]> = {}): Handlers {
  const h: Handlers = {
    onClose: vi.fn(), onEdit: vi.fn(), onOpenFiles: vi.fn(), onOpenSchedule: vi.fn(),
    onRequestBack: vi.fn((proceed: () => void) => proceed()),
  }
  render(
    <CrewProfilePanel
      member={member()}
      running={false}
      automation={null}
      description="Watches the on-call queue and files what it finds. Escalates only when a page has gone unanswered."
      memoryLabel="Private to this bot"
      schedules={JOBS}
      schedulesLoading={false}
      nowTs={NOW}
      newScheduleBody={<div data-testid="host-create-form">host form</div>}
      sessionsBody={<div data-testid="host-sessions">host sessions</div>}
      notesBody={<div data-testid="host-notes">host notes</div>}
      goalsBody={<div data-testid="host-goals">host goals</div>}
      // Most cases read the Profile tab's body; the card's own default is the
      // strip's first tab (Sessions), which the rail cases assert explicitly.
      initialTab="profile"
      {...h}
      {...overrides}
    />,
  )
  return h
}

const tab = (name: string) => screen.getByRole('tab', { name })
/** The label text a sighted user can see on a tab: anything not screen-reader-only. */
const visibleLabel = (el: HTMLElement) =>
  Array.from(el.querySelectorAll('span'))
    .filter((s) => !s.classList.contains('sr-only') && s.getAttribute('aria-hidden') !== 'true' && s.textContent?.trim())
    .map((s) => s.textContent?.trim())
    .join('')

beforeEach(() => {
  localStorage.clear()
})

// The forwarding proof: every marker the render drew is registered by its ref.
afterEach(() => { expect(unregisteredMarkers()).toEqual([]) })

describe('CrewProfilePanel rail (Tablist labels="active")', () => {
  it('has the four tabs in strip order, every one named for assistive tech', () => {
    setup()
    const rail = screen.getByRole('tablist', { name: 'Profile' })
    expect(within(rail).getAllByRole('tab').map((t) => t.getAttribute('title')))
      .toEqual(['Sessions', 'Schedules', 'Goals', 'Profile'])
    expect(PROFILE_TABS).toEqual(['sessions', 'schedule', 'goals', 'recommendations', 'profile'])
    for (const name of ['Profile', 'Schedules', 'Sessions', 'Goals']) {
      expect(tab(name)).toBeInTheDocument()
    }
  })

  it('adds Recommendations after Goals only while the host passes its body', () => {
    setup({ recommendationsBody: <div data-testid="host-recommendations">host recommendations</div>, initialTab: 'recommendations' })
    const rail = screen.getByRole('tablist', { name: 'Profile' })
    expect(within(rail).getAllByRole('tab').map((t) => t.getAttribute('title')))
      .toEqual(['Sessions', 'Schedules', 'Goals', 'Recommendations', 'Profile'])
    expect(screen.getByTestId('host-recommendations')).toBeInTheDocument()
  })

  it('opens on the first tab when asked for Recommendations without its body', () => {
    setup({ initialTab: 'recommendations' })
    expect(screen.getByTestId('crew-profile-panel')).toHaveAttribute('data-tab', 'sessions')
  })

  it('shows the word on the SELECTED tab only; the others are icon-only with a hidden name', () => {
    setup({ initialTab: undefined })
    // Opens on the first tab of the strip: Sessions.
    expect(tab('Sessions')).toHaveAttribute('aria-selected', 'true')
    expect(visibleLabel(tab('Sessions'))).toBe('Sessions')
    for (const name of ['Schedules', 'Goals', 'Profile']) {
      expect(visibleLabel(tab(name))).toBe('')
      // Still named: the label rides an sr-only span, and the tooltip carries it too.
      expect(tab(name)).toHaveAccessibleName(name)
      expect(tab(name)).toHaveAttribute('title', name)
    }
    // The word travels with the selection.
    fireEvent.click(tab('Goals'))
    expect(visibleLabel(tab('Goals'))).toBe('Goals')
    expect(visibleLabel(tab('Sessions'))).toBe('')
    expect(screen.getByTestId('crew-profile-panel')).toHaveAttribute('data-tab', 'goals')
  })

  it('opens on the tab the host asked for', () => {
    setup({ initialTab: 'schedule' })
    expect(tab('Schedules')).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('crew-profile-pane-schedule')).toBeInTheDocument()
  })
})

describe('CrewProfilePanel Profile tab', () => {
  it('has one Credits used row, in its own box under the tiles, that pushes the spend page', () => {
    setup({ spendBody: <div data-testid="host-spend">host spend</div>, spendValue: '42.4 credits' })
    const row = screen.getByTestId('crew-profile-spend')
    expect(row).toHaveTextContent('Credits used')
    expect(row).toHaveTextContent('42.4 credits')
    expect(screen.getByTestId('crew-profile-workspace').compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // Its own box: the Notes group is a different one.
    expect(row.parentElement).not.toContainElement(screen.getByTestId('crew-profile-notes'))
    expect(screen.queryByTestId('host-spend')).toBeNull()
    fireEvent.click(row)
    expect(within(screen.getByTestId('crew-profile-page-spend')).getByTestId('host-spend')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Credits used')
  })

  it('shows no Credits used row without a spend page', () => {
    setup()
    expect(screen.queryByTestId('crew-profile-spend')).toBeNull()
  })

  it('is a summary with doors: description, memory, workspace folder, notes', () => {
    const h = setup()
    expect(screen.getByTestId('crew-profile-name')).toHaveTextContent('oncall')
    expect(screen.getByTestId('crew-profile-description')).toHaveTextContent(/Watches the on-call queue/)
    expect(screen.getByTestId('crew-profile-memory')).toHaveTextContent('Private to this bot')
    // The workspace tile names a named workspace as-is: the value is a NAME,
    // not a path, so nothing is taken off it.
    expect(screen.getByTestId('crew-profile-workspace')).toHaveTextContent('oncall-desk')
    expect(within(screen.getByTestId('crew-profile-workspace')).getByTitle('oncall-desk')).toBeInTheDocument()

    const memory = screen.getByTestId('crew-profile-memory')
    const workspace = screen.getByTestId('crew-profile-workspace')
    expect(memory.tagName).toBe('DIV')
    // A readout: solid hairline, no fill, no hover, no pointer. Never dashed —
    // dashed is this card's empty / coming-soon language.
    expect(memory).toHaveClass('border-border', 'bg-transparent')
    expect(memory).not.toHaveClass('border-dashed')
    expect(memory).not.toHaveClass('hover:bg-bg-hover')
    expect(memory).not.toHaveClass('cursor-pointer')
    expect(workspace).toHaveClass('bg-bg', 'hover:bg-bg-hover', 'cursor-pointer')
    expect(workspace).not.toHaveClass('border-dashed')
    fireEvent.click(workspace)
    expect(h.onOpenFiles).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Edit bot' }))
    expect(h.onEdit).toHaveBeenCalledTimes(1)
  })

  // A renamed bot keeps the `member-<slug>` workspace it was made with, so the
  // tile names exactly that one by the bot's current name. The key differs
  // from the slug here, so a key-based or prefix match would fail a row.
  it.each([
    ['its own workspace, by its current name', 'member-research-writer', 'Blog Writer'],
    ['a numbered copy of its own, as stored', 'member-research-writer-2', 'member-research-writer-2'],
    ["another bot's workspace, as stored", 'member-atlas', 'member-atlas'],
    ['default, as stored', 'default', 'default'],
  ])('the Workspace tile names %s', (_case, workspace, shown) => {
    setup({ member: member({ name: 'Research Writer', slug: 'research-writer', display_name: 'Blog Writer', workspace }) })
    const tile = screen.getByTestId('crew-profile-workspace')
    expect(within(tile).getByTitle(workspace)).toHaveTextContent(new RegExp(`^${shown}$`))
  })

  it('the Memory tile is a door, by click and by keyboard, once the host hands it one', () => {
    const onOpenMemory = vi.fn()
    setup({ onOpenMemory })
    const memory = screen.getByTestId('crew-profile-memory')
    expect(memory.tagName).toBe('BUTTON')
    expect(memory).toHaveAccessibleName(/Memory/)
    fireEvent.click(memory)
    expect(onOpenMemory).toHaveBeenCalledTimes(1)
    // A native button with no tabindex override: Tab reaches it, Enter/Space press it.
    expect(memory).toHaveAttribute('type', 'button')
    expect(memory).not.toHaveAttribute('tabindex')
    memory.focus()
    expect(memory).toHaveFocus()
  })

  it('draws the host settings (permission, model, effort) in place of editor doors', () => {
    setup({ settingsBody: <div data-testid="host-settings">host settings</div> })
    expect(within(screen.getByTestId('crew-profile-pane-profile')).getByTestId('host-settings')).toBeInTheDocument()
    // Changed right here now, so the card no longer sends them to the editor.
    expect(screen.queryByTestId('crew-profile-permissions')).toBeNull()
    expect(screen.queryByTestId('crew-profile-model')).toBeNull()
  })

  it('carries a guide marker on its Sessions, Schedules, Goals and Profile tabs and nowhere else', () => {
    // Schedules and Goals are where a mate's welcome tour points; Profile is also
    // the step a guide to the Settings row takes first, and Sessions the step to
    // the bot's own Sessions-list switch. The permission picker the
    // card holds is answered in words, not guided (it is a trust root); the
    // settings body is a slot here, so its row is absent.
    setup()
    const marked = Array.from(document.querySelectorAll('[data-ui-location]'))
    expect(marked.map(el => el.getAttribute('data-ui-location'))).toEqual([
      'members.sessions-tab',
      'members.schedule-tab',
      'members.goals-tab',
      'members.profile-tab',
    ])
    for (const el of marked) expect(el).toHaveAttribute('role', 'tab')
    expect(marked[3]).toBe(screen.getByRole('tab', { name: 'Profile' }))
  })

  it('puts the bot\'s held limits directly under About', () => {
    setup()
    const held = screen.getByTestId('held-limits-stub')
    expect(screen.getByTestId('crew-profile-about').nextElementSibling).toBe(held)
  })

  it('says there is no description instead of rendering an empty card', () => {
    setup({ description: '' })
    expect(screen.getByTestId('crew-profile-about')).toHaveTextContent(/No description yet/)
    expect(screen.queryByTestId('crew-profile-read-more')).toBeNull()
  })

  it('shows the long-term goal under About when there is no description', () => {
    setup({ description: '', goal: 'Keep the release notes current' })
    const about = screen.getByTestId('crew-profile-about')
    expect(screen.getByTestId('crew-profile-goal-fallback')).toHaveTextContent('Keep the release notes current')
    expect(about).toHaveTextContent('From the goal')
    expect(about).not.toHaveTextContent(/No description yet/)
  })

  it('says the goal could not be loaded instead of claiming there is no description', () => {
    setup({ description: '', goal: '', goalError: true })
    const notice = screen.getByTestId('crew-profile-goal-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent("Couldn't load the goals.")
    expect(screen.queryByText('No description yet')).toBeNull()
  })

  it('prefers the description over the goal when both exist', () => {
    setup({ description: 'Watches the on-call queue', goal: 'Keep the release notes current' })
    expect(screen.getByTestId('crew-profile-description')).toHaveTextContent('Watches the on-call queue')
    expect(screen.queryByTestId('crew-profile-goal-fallback')).toBeNull()
  })

  it('shows the shared actionable error when the initial description read fails', () => {
    setup({ description: '', descriptionError: true })
    const notice = screen.getByTestId('crew-profile-description-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent(/could not load/i)
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(screen.queryByText('No description yet')).toBeNull()
  })

  it('shows the shared actionable error above a retained description after a refetch fails', () => {
    setup({
      description: 'Cached description remains readable.',
      descriptionError: true,
    })
    const notice = screen.getByTestId('crew-profile-description-error')
    const description = screen.getByTestId('crew-profile-description')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent(/could not load/i)
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(description).toHaveTextContent('Cached description remains readable.')
    expect(notice.compareDocumentPosition(description) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.queryByText('No description yet')).toBeNull()
  })

  it('Read more and Notes push a page over the card with one back control naming the mate', async () => {
    setup()
    fireEvent.click(screen.getByTestId('crew-profile-read-more'))
    expect(screen.getByTestId('crew-profile-page-about')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-about-full')).toHaveTextContent(/Escalates only when/)
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('About')
    expect(screen.getByTestId('crew-profile-back')).toHaveTextContent('oncall')
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    // The page leaves after its exit animation (AnimatePresence), so wait for it.
    await waitFor(() => expect(screen.queryByTestId('crew-profile-page-about')).toBeNull())

    fireEvent.click(screen.getByTestId('crew-profile-notes'))
    expect(screen.getByTestId('crew-profile-page-notes')).toBeInTheDocument()
    expect(screen.getByTestId('host-notes')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Notes')
  })

  it('Export as file sits under Notes and pushes the confirm view for this crewmate', async () => {
    setup()
    const notes = screen.getByTestId('crew-profile-notes')
    const exportRow = screen.getByTestId('crew-profile-export')
    expect(notes.parentElement).toBe(exportRow.parentElement)
    expect(notes.compareDocumentPosition(exportRow) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(exportRow).toHaveTextContent('Export as file')
    fireEvent.click(exportRow)
    expect(screen.getByTestId('crew-profile-page-export')).toBeInTheDocument()
    // The view is a lazy import loaded on first open; an explicit budget keeps a
    // loaded shard from timing out while that import settles.
    expect(await screen.findByTestId('export-view-stub', {}, { timeout: EXPORT_VIEW_WAIT_MS })).toHaveTextContent('oncall/oncall')
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Export as file')
    expect(document.activeElement).toBe(screen.getByTestId('crew-profile-back'))
  })

  it('Make a copy sits directly under Export as file and pushes the view in its copy mode', async () => {
    setup({ canCopy: true, member: member({ display_name: 'On-call desk' }) })
    const exportRow = screen.getByTestId('crew-profile-export')
    const copyRow = screen.getByTestId('crew-profile-copy')
    expect(exportRow.nextElementSibling).toBe(copyRow)
    expect(copyRow).toHaveTextContent('Make a copy')
    expect(copyRow).toHaveTextContent('A new bot set up like this one')
    fireEvent.click(copyRow)
    expect(screen.getByTestId('crew-profile-page-copy')).toBeInTheDocument()
    const stub = await screen.findByTestId('export-view-stub', {}, { timeout: EXPORT_VIEW_WAIT_MS })
    expect(stub).toHaveAttribute('data-mode', 'copy')
    expect(stub).toHaveTextContent('oncall/oncall')
    // The name the file carries is the display name, for the too-long line.
    expect(stub).toHaveAttribute('data-name', 'On-call desk')
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Make a copy')
    expect(document.activeElement).toBe(screen.getByTestId('crew-profile-back'))
  })

  it('hands the copy view the first Bot by the name the roster shows, not its key', async () => {
    setup({ canCopy: true, member: member({ name: 'mate', slug: 'mate', slot_key: 'member-mate' }) })
    fireEvent.click(screen.getByTestId('crew-profile-copy'))
    const stub = await screen.findByTestId('export-view-stub', {}, { timeout: EXPORT_VIEW_WAIT_MS })
    expect(stub).toHaveAttribute('data-name', i18nT('components.assistantWelcome.default_name'))
  })

  it('shows Make a copy only where the host passes the copy door', () => {
    setup({ canCopy: true })
    expect(screen.getByTestId('crew-profile-copy')).toBeInTheDocument()
    cleanup()
    // Held (a teammate, a failed owner check, a held create): Export stays, Make a copy goes.
    setup({ canCopy: false })
    expect(screen.getByTestId('crew-profile-export')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-profile-copy')).toBeNull()
  })

  it('hands the Export view\'s typed lessons to the host, whose guard asks on every exit', async () => {
    const onExportDraftChange = vi.fn()
    const h = setup({ onExportDraftChange })
    fireEvent.click(screen.getByTestId('crew-profile-export'))
    fireEvent.click(await screen.findByTestId('export-stub-type', {}, { timeout: EXPORT_VIEW_WAIT_MS }))
    expect(onExportDraftChange).toHaveBeenCalledWith(true)
    // Back goes through the host's guard, not around it.
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    expect(h.onRequestBack).toHaveBeenCalledTimes(1)
  })
})

describe('CrewProfilePanel Schedules tab', () => {
  it('lists the host\'s schedules as readable rows — no count badge, no editor section', () => {
    setup({ initialTab: 'schedule' })
    const pane = screen.getByTestId('crew-profile-pane-schedule')
    expect(within(pane).getAllByTestId('crew-schedule-row').map((r) => r.textContent))
      .toEqual([expect.stringContaining('triage new issues'), expect.stringContaining('weekly digest')])
    expect(within(pane).getByTestId('crew-schedule-next')).toHaveTextContent('triage new issues')
    expect(within(pane).queryByTestId('crew-wake-section')).toBeNull()
    expect(within(pane).queryByTestId('host-create-form')).toBeNull()
    // The rail carries no count: the Schedules tab is its icon (and its word when selected).
    expect(tab('Schedules')).toHaveTextContent(/^Schedules$/)
    // Nothing wakes this mate on its own: the list stands alone, no headers
    // naming a split the reader cannot see.
    expect(within(pane).queryByTestId('crew-schedule-heading-self')).toBeNull()
    expect(within(pane).queryByTestId('crew-schedule-heading-yours')).toBeNull()
  })

  it('puts what the host says wakes the mate on its own ABOVE the list, under two headers, Heartbeat first', () => {
    setup({ initialTab: 'schedule', schedules: [], heartbeatBody: <div data-testid="host-heartbeat-row">host heartbeat row</div>, selfBody: <div data-testid="host-self-row">host patrol row</div> })
    const pane = screen.getByTestId('crew-profile-pane-schedule')
    const order = Array.from(pane.querySelectorAll('[data-testid]')).map((el) => el.getAttribute('data-testid'))
    const at = (id: string) => order.indexOf(id)
    expect(at('crew-schedule-heading-self')).toBeGreaterThanOrEqual(0)
    // The Heartbeat and check-ins lead the Proactive section (decided 2026-12-02); the patrol follows.
    expect(at('crew-schedule-heading-self')).toBeLessThan(at('host-heartbeat-row'))
    expect(at('host-heartbeat-row')).toBeLessThan(at('host-self-row'))
    expect(at('host-self-row')).toBeLessThan(at('crew-schedule-heading-yours'))
    // With a patrol running, the empty list never claims nothing wakes the mate.
    expect(within(pane).getByTestId('crew-schedule-empty')).toHaveTextContent('No schedules yet.')
    expect(within(pane).getByTestId('crew-schedule-empty')).not.toHaveTextContent('Nothing wakes')
    expect(at('crew-schedule-heading-yours')).toBeLessThan(at('crew-schedule-list'))
    expect(within(pane).getByTestId('crew-schedule-heading-self')).toHaveTextContent('Proactive')
    expect(within(pane).getByTestId('crew-schedule-heading-yours')).toHaveTextContent('Your schedules')
  })

  it('the Profile tab carries no monitor readout: the watch is the Schedules tab\'s business', () => {
    setup({ initialTab: 'profile', selfBody: <div data-testid="host-self-row">host patrol row</div> })
    const pane = screen.getByTestId('crew-profile-pane-profile')
    expect(within(pane).queryByTestId('host-self-row')).toBeNull()
    expect(pane).not.toHaveTextContent(/Monitor|Checks|Runtime started|Time used|Stopped because/)
  })

  it('a row hands the job to the host; New schedule pushes the host\'s create form as a page', async () => {
    const h = setup({ initialTab: 'schedule' })
    expect(screen.queryByRole('button', { name: 'weekly digest' })).toBeNull()
    fireEvent.click(screen.getByTestId('crew-schedule-open-all'))
    expect(h.onOpenSchedule).toHaveBeenCalledOnce()

    fireEvent.click(screen.getByTestId('crew-schedule-create'))
    const page = screen.getByTestId('crew-profile-page-new-schedule')
    expect(within(page).getByTestId('host-create-form')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('New schedule')
    expect(screen.getByTestId('crew-profile-back')).toHaveTextContent('oncall')
    // The card title is replaced by the back control while a page is up.
    expect(screen.queryByTestId('crew-profile-title')).toBeNull()
    // Back pops to the Schedules tab, not to Profile.
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await waitFor(() => expect(screen.queryByTestId('crew-profile-page-new-schedule')).toBeNull())
    expect(screen.getByTestId('crew-profile-pane-schedule')).toBeInTheDocument()
  })
})

describe('CrewProfilePanel other tabs', () => {
  it('Sessions shows the host\'s driving list; Goals shows the host\'s goals; there is no Computer tab', () => {
    setup()
    fireEvent.click(tab('Sessions'))
    expect(screen.getByTestId('host-sessions')).toBeInTheDocument()
    fireEvent.click(tab('Goals'))
    expect(screen.getByTestId('host-goals')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-profile-goals-soon')).toBeNull()
    expect(screen.queryByRole('tab', { name: 'Computer' })).toBeNull()
  })
})

describe('CrewProfilePanel closing', () => {
  it('makes covered tab content inert only while a pushed page is open', () => {
    setup()
    const covered = screen.getByTestId('crew-profile-pane-profile').parentElement as HTMLElement
    expect(covered).toHaveAttribute('aria-hidden', 'false')
    expect(covered).not.toHaveAttribute('inert')

    fireEvent.click(screen.getByTestId('crew-profile-read-more'))
    expect(covered).toHaveAttribute('aria-hidden', 'true')
    expect(covered).toHaveAttribute('inert', '')

    fireEvent.click(screen.getByTestId('crew-profile-back'))
    expect(covered).toHaveAttribute('aria-hidden', 'false')
    expect(covered).not.toHaveAttribute('inert')
  })

  it('the close control closes; Escape pops a pushed page first and closes second', async () => {
    const h = setup()
    fireEvent.click(screen.getByTestId('crew-profile-read-more'))
    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('crew-profile-page-about')).toBeNull())
    expect(h.onClose).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    expect(h.onClose).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(h.onClose).toHaveBeenCalledTimes(2)
  })

  it('one Escape inside the card pops or closes only the card, not a layer under it (#25202)', async () => {
    const below: string[] = []
    // A lower layer on the Escape stack, as the sidebar flyout registers one.
    function Below() {
      useEscapeLayer(true, () => { below.push('flyout'); return 'take' }, ESCAPE_PRIORITY.flyout)
      return null
    }
    render(<Below />)
    const h = setup()
    fireEvent.click(screen.getByTestId('crew-profile-read-more'))
    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('crew-profile-page-about')).toBeNull())
    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    expect(h.onClose).toHaveBeenCalledTimes(1)
    expect(below).toEqual([])
    // A press outside the card is not the card's: it reaches the layer below.
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(below).toEqual(['flyout'])
    expect(h.onClose).toHaveBeenCalledTimes(1)
  })

  it('pushing Notes lands focus on the back control, so Escape still pops; popping returns focus to the opener', async () => {
    // The covered tabs go `inert`, which would otherwise drop the opener's focus
    // onto the body — outside the card, where its Escape handler cannot see it.
    const h = setup()
    const notes = screen.getByTestId('crew-profile-notes')
    notes.focus()
    fireEvent.click(notes)
    expect(screen.getByTestId('crew-profile-page-notes')).toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByTestId('crew-profile-back'))

    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('crew-profile-page-notes')).toBeNull())
    expect(h.onClose).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(notes)
  })

  it('a pushed page pops only through the host\'s guard — back and Escape both ask, and a refusal keeps the page', async () => {
    // The pushed create form can hold a typed schedule; the card cannot see that, so
    // every pop is handed to the host with the pop as a continuation. A host that
    // never calls it leaves the page exactly where it is.
    const guard = vi.fn()
    const h = setup({ initialTab: 'schedule', onRequestBack: guard })
    fireEvent.click(screen.getByTestId('crew-schedule-create'))
    expect(screen.getByTestId('crew-profile-page-new-schedule')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('crew-profile-back'))
    expect(guard).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('crew-profile-page-new-schedule')).toBeInTheDocument()
    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    expect(guard).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('crew-profile-page-new-schedule')).toBeInTheDocument()
    // Escape over a pushed page never reaches the card's close.
    expect(h.onClose).not.toHaveBeenCalled()

    // The host decides later: running the continuation it was handed pops the page.
    const proceed = (guard.mock.calls[1] as [() => void])[0]
    act(() => { proceed() })
    await waitFor(() => expect(screen.queryByTestId('crew-profile-page-new-schedule')).toBeNull())
    expect(screen.getByTestId('crew-profile-pane-schedule')).toBeInTheDocument()
  })
})

describe('CrewProfilePanel tab pages', () => {
  function GoalsStub({ onPop }: { onPop: () => void }) {
    const push = useContext(ProfilePagePushContext)
    return (
      <>
        <button type="button" onClick={() => push?.open('Milestone A', onPop)}>open page</button>
        {push?.host ? createPortal(<div data-testid="stub-page">page body</div>, push.host) : null}
      </>
    )
  }

  /** A tab whose opener leaves while its page is open: the page's own pick
   *  folds the row that opened it (a settings row clearing a stale level). */
  function FoldingStub() {
    const push = useContext(ProfilePagePushContext)
    const [row, setRow] = useState(true)
    return (
      <>
        {row && <button type="button" onClick={() => push?.open('Effort', () => {})}>open page</button>}
        {push?.host ? createPortal(
          <button type="button" data-testid="stub-pick" onClick={() => { setRow(false); push.close() }}>clear</button>,
          push.host,
        ) : null}
      </>
    )
  }

  it('lands focus on the card itself when a page pops and its opener is gone, so Escape still closes', async () => {
    const h = setup({ initialTab: 'goals', goalsBody: <FoldingStub /> })
    const opener = screen.getByRole('button', { name: 'open page' })
    opener.focus()
    fireEvent.click(opener)
    const pick = await screen.findByTestId('stub-pick')
    pick.focus()
    fireEvent.click(pick)
    await waitFor(() => expect(screen.queryByTestId('crew-profile-pushed-title')).toBeNull())
    // The opener unmounted, so focus cannot go back to it; the body would take
    // it, outside the card. The card takes it instead.
    expect(screen.queryByRole('button', { name: 'open page' })).toBeNull()
    expect(document.activeElement).toBe(screen.getByTestId('crew-profile-panel'))
    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' })
    expect(h.onClose).toHaveBeenCalledTimes(1)
  })

  it('opening the card never pulls focus onto it', () => {
    // The fallback above runs only after a pop; a freshly opened card leaves
    // focus where it was (the composer, usually).
    const before = document.createElement('button')
    document.body.appendChild(before)
    before.focus()
    setup()
    expect(document.activeElement).toBe(before)
    before.remove()
  })

  /** A tab with two levels: a first page, and a second pushed from it (the
   *  Profile tab's Settings page and a picker over it). */
  function StackStub({ onPop0, onPop1 }: { onPop0: () => void; onPop1: () => void }) {
    const push = useContext(ProfilePagePushContext)
    return (
      <>
        <button type="button" onClick={() => push?.open('Settings', onPop0, 0)}>open settings</button>
        {push?.hosts[0] ? createPortal(
          <div data-testid="stub-level-0">
            <button type="button" onClick={() => push.open('Permissions', onPop1, 1)}>open permissions</button>
          </div>,
          push.hosts[0],
        ) : null}
        {push?.hosts[1] ? createPortal(<div data-testid="stub-level-1">picker</div>, push.hosts[1]) : null}
      </>
    )
  }

  it('stacks a second page over the first: the title and the back control name each level, and back pops one', async () => {
    const onPop0 = vi.fn(); const onPop1 = vi.fn()
    setup({ initialTab: 'goals', goalsBody: <StackStub onPop0={onPop0} onPop1={onPop1} /> })
    fireEvent.click(screen.getByRole('button', { name: 'open settings' }))
    expect(await screen.findByTestId('stub-level-0')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Settings')
    expect(screen.getByTestId('crew-profile-back')).toHaveTextContent('oncall')

    const openPermissions = screen.getByRole('button', { name: 'open permissions' })
    openPermissions.focus()
    fireEvent.click(openPermissions)
    expect(await screen.findByTestId('stub-level-1')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Permissions')
    // One back control, naming the page under this one, not the crewmate.
    expect(screen.getAllByTestId('crew-profile-back')).toHaveLength(1)
    expect(screen.getByTestId('crew-profile-back')).toHaveTextContent('Settings')
    // The first level goes inert under the second, like the card under the first.
    expect(screen.getByTestId('crew-profile-page-tab-page')).toHaveAttribute('inert', '')
    expect(screen.getByTestId('crew-profile-page-tab-page-1')).not.toHaveAttribute('inert')

    // Back pops the picker only: the Settings page is current again.
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    expect(onPop1).toHaveBeenCalledTimes(1)
    expect(onPop0).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByTestId('stub-level-1')).toBeNull())
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Settings')
    expect(screen.getByTestId('crew-profile-back')).toHaveTextContent('oncall')
    expect(screen.getByTestId('crew-profile-page-tab-page')).not.toHaveAttribute('inert')
    // Focus goes back to the row that pushed the picker, on the page now on top.
    expect(document.activeElement).toBe(openPermissions)

    // Back again pops the Settings page and lands on the card.
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    expect(onPop0).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.queryByTestId('crew-profile-pushed-title')).toBeNull())
    expect(screen.getByTestId('crew-profile-pane-goals')).toBeInTheDocument()
  })

  it('re-opening the level under an open page keeps that page and its opener', async () => {
    // A tab's effect may call `open(..., 0)` again while level 1 is up (its
    // dependencies moved). That must retitle in place, not rebuild level 1 with
    // the back control, where focus just landed, as its opener.
    function Reopener() {
      const push = useContext(ProfilePagePushContext)
      return (
        <>
          <button type="button" onClick={() => push?.open('Settings', () => {}, 0)}>open settings</button>
          {push?.hosts[0] ? createPortal(
            <button type="button" onClick={() => push.open('Permissions', () => {}, 1)}>open permissions</button>,
            push.hosts[0],
          ) : null}
          {push?.hosts[1] ? createPortal(<div data-testid="stub-level-1">picker</div>, push.hosts[1]) : null}
          <button type="button" onClick={() => push?.open('Settings', () => {}, 0)}>reopen settings</button>
        </>
      )
    }
    setup({ initialTab: 'goals', goalsBody: <Reopener /> })
    fireEvent.click(screen.getByRole('button', { name: 'open settings' }))
    const row = await screen.findByRole('button', { name: 'open permissions' })
    row.focus()
    fireEvent.click(row)
    await screen.findByTestId('stub-level-1')
    expect(document.activeElement).toBe(screen.getByTestId('crew-profile-back'))
    // The re-run, with focus on the back control.
    fireEvent.click(screen.getByRole('button', { name: 'reopen settings', hidden: true }))
    expect(screen.getByTestId('stub-level-1')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Permissions')
    // Back still hands focus to the row that opened the picker.
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    await waitFor(() => expect(screen.queryByTestId('stub-level-1')).toBeNull())
    expect(document.activeElement).toBe(row)
  })

  it('Escape pops one level at a time', async () => {
    const h = setup({ initialTab: 'goals', goalsBody: <StackStub onPop0={vi.fn()} onPop1={vi.fn()} /> })
    fireEvent.click(screen.getByRole('button', { name: 'open settings' }))
    await screen.findByTestId('stub-level-0')
    fireEvent.click(screen.getByRole('button', { name: 'open permissions' }))
    await screen.findByTestId('stub-level-1')
    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('stub-level-1')).toBeNull())
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Settings')
    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('crew-profile-pushed-title')).toBeNull())
    expect(h.onClose).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByTestId('crew-profile-panel'), { key: 'Escape' })
    expect(h.onClose).toHaveBeenCalledTimes(1)
  })

  it('a tab closing from a depth drops that level and everything over it', async () => {
    function Closer() {
      const push = useContext(ProfilePagePushContext)
      return (
        <>
          <button type="button" onClick={() => { push?.open('A', () => {}, 0); push?.open('B', () => {}, 1) }}>open two</button>
          <button type="button" onClick={() => push?.close(0)}>close all</button>
        </>
      )
    }
    setup({ initialTab: 'goals', goalsBody: <Closer /> })
    fireEvent.click(screen.getByRole('button', { name: 'open two' }))
    expect(await screen.findByTestId('crew-profile-page-tab-page-1')).toBeInTheDocument()
    // The tab's body is inert under the pages; the close comes from the tab's own code path.
    fireEvent.click(screen.getByRole('button', { name: 'close all', hidden: true }))
    await waitFor(() => expect(screen.queryByTestId('crew-profile-pushed-title')).toBeNull())
  })

  it('pushes a tab page over the card with its title, and back hands it back to the tab', async () => {
    const onPop = vi.fn()
    const h = setup({ initialTab: 'goals', goalsBody: <GoalsStub onPop={onPop} /> })
    fireEvent.click(screen.getByRole('button', { name: 'open page' }))
    expect(await screen.findByTestId('stub-page')).toBeInTheDocument()
    expect(screen.getByTestId('crew-profile-pushed-title')).toHaveTextContent('Milestone A')
    expect(screen.getByTestId('crew-profile-back')).toHaveTextContent('oncall')
    fireEvent.click(screen.getByTestId('crew-profile-back'))
    expect(h.onRequestBack).toHaveBeenCalledTimes(1)
    expect(onPop).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.queryByTestId('crew-profile-pushed-title')).toBeNull())
  })
})

describe('CrewProfilePanel pause control', () => {
  afterEach(() => cleanup())

  it("puts the Bot's Pause control in the head beside Fresh start", () => {
    setup({ onFreshStart: vi.fn(), pauseControl: <button type="button" data-testid="host-pause">Pause</button> })
    const pills = screen.getByTestId('crew-profile-head-pills')
    expect(within(pills).getByTestId('crew-profile-fresh-start')).toBeTruthy()
    expect(within(pills).getByTestId('host-pause')).toBeTruthy()
  })

  it('shows the Schedules notice above the lists on the Schedules tab only', () => {
    setup({ initialTab: 'schedule', schedulesNotice: <p data-testid="host-paused-line">paused</p> })
    expect(screen.getByTestId('host-paused-line')).toBeTruthy()
    cleanup()
    setup({ initialTab: 'profile', schedulesNotice: <p data-testid="host-paused-line">paused</p> })
    expect(screen.queryByTestId('host-paused-line')).toBeNull()
  })
})
