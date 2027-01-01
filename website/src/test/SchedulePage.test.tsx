import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { triggerCronRefresh } from '../store/dashboardSlice'
import SchedulePage from '../pages/SchedulePage'
import { SCHEDULE_PRESETS, PRESET_CATEGORIES } from '../utils/schedulePresets'
import type { CronJob } from '../types'
import { i18next } from '../i18n/all'

// Covers the row delete: ⋯ menu -> confirm dialog -> delete. This is a
// destructive, irreversible action: nothing may be deleted before the dialog's
// confirm, and a failed delete must release the row's in-flight lock.

const mkJob = (overrides: Partial<CronJob> = {}): CronJob => ({
  id: 'job-1',
  name: 'Nightly report',
  schedule: 'every 1d',
  message: 'send report',
  enabled: true,
  ...overrides,
} as CronJob)

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    cron: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    deleteCron: vi.fn(),
    batchDeleteCron: vi.fn(),
    createCron: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    updateCron: vi.fn().mockResolvedValue({}),
    toggleCron: vi.fn().mockResolvedValue({}),
    runCron: vi.fn().mockResolvedValue({}),
    cronToChat: vi.fn().mockResolvedValue({}),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    // The page now SAYS when the default-agent read fails; an unmocked
    // `api.defaultAgent` would surface that notice in every case here.
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))

/**
 * Open the template gallery. It is no longer its own toolbar button: it is the
 * second half of the Add Job split button — one intent ("make a job") with two
 * starting points — so reaching it takes a menu open. Radix needs
 * keyboard-open in jsdom.
 */
const openGallery = async () => {
  fireEvent.keyDown(screen.getByLabelText('Browse schedule templates'), { key: 'Enter' })
  fireEvent.click(await screen.findByText('Browse all templates'))
}

// Bulk Delete lives in the batch bar's Actions menu (Radix needs keyboard-open in jsdom).
const openBatchMenu = () =>
  fireEvent.keyDown(screen.getByLabelText('Actions for the checked jobs'), { key: 'Enter' })
const clickBulkDelete = async (name: RegExp) => {
  openBatchMenu()
  fireEvent.click(await screen.findByRole('menuitem', { name }))
}

// A row's Delete is the last item of its ⋯ menu (Radix needs keyboard-open in
// jsdom) and confirms in a dialog named after the job.
const openRowMenu = (name: string) => {
  const row = screen.getByText(name).closest('tr')!
  fireEvent.keyDown(within(row).getByRole('button', { name: 'Actions' }), { key: 'Enter' })
}
const chooseRowDelete = async (name: string) => {
  openRowMenu(name)
  fireEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }))
  return screen.findByRole('dialog', { name: `Delete “${name}”?` })
}

describe('SchedulePage next-run ordering', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.removeItem('sort:cron-schedule')
  })

  afterEach(() => localStorage.removeItem('sort:cron-schedule'))

  it.each([null, undefined])('sorts upcoming jobs before a paused job with next_run_ts=%s', async nextRun => {
    const { api } = await import('../api/client')
    const now = Date.now() / 1000
    vi.mocked(api).crons.mockReset().mockResolvedValue({
      jobs: [
        mkJob({ id: 'paused', name: 'Paused job', enabled: false, next_run_ts: nextRun }),
        mkJob({ id: 'later', name: 'Later job', next_run_ts: now + 7200 }),
        mkJob({ id: 'soon', name: 'Soon job', next_run_ts: now + 3600 }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await screen.findByRole('checkbox', { name: 'Select Paused job' })
    const rowNames = () => screen.getAllByRole('row').slice(1).map(row =>
      within(row).getByRole('checkbox').getAttribute('aria-label'))
    const expected = ['Select Soon job', 'Select Later job', 'Select Paused job']

    expect(screen.getByRole('columnheader', { name: 'Next Run' })).toHaveAttribute('aria-sort', 'ascending')
    expect(rowNames()).toEqual(expected)

    fireEvent.click(screen.getByRole('button', { name: 'Name', exact: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Next Run', exact: true }))
    expect(screen.getByRole('columnheader', { name: 'Next Run' })).toHaveAttribute('aria-sort', 'ascending')
    expect(rowNames()).toEqual(expected)
  })
})

describe('SchedulePage row delete', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('asks in a confirm dialog and deletes only on its confirm', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })
    vi.mocked(api).deleteCron.mockResolvedValue({})

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    // No inline row Delete: it is the last item of the ⋯ menu.
    expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument()

    const dialog = await chooseRowDelete('Nightly report')
    expect(within(dialog).getByText(
      'This will permanently remove the scheduled job. This action cannot be undone.',
    )).toBeInTheDocument()
    expect(api.deleteCron).not.toHaveBeenCalled()

    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete job' }))
    await waitFor(() => expect(api.deleteCron).toHaveBeenCalledWith('job-1'))
    expect(api.deleteCron).toHaveBeenCalledTimes(1)
  })

  it('a failed delete shows the row error and leaves the row deletable', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })
    vi.mocked(api).deleteCron.mockRejectedValue(new Error('boom'))

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())

    const dialog = await chooseRowDelete('Nightly report')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete job' }))

    await waitFor(() => expect(api.deleteCron).toHaveBeenCalledWith('job-1'))
    expect(await screen.findByTestId('schedule-job-action-error')).toHaveTextContent('boom')
    // The in-flight lock is released, or the row stays stuck with no way to retry.
    const row = screen.getByText('Nightly report').closest('tr')!
    await waitFor(() => expect(row).not.toHaveAttribute('aria-busy'))
    openRowMenu('Nightly report')
    expect(await screen.findByRole('menuitem', { name: 'Delete' })).not.toHaveAttribute('aria-disabled', 'true')
  })

  it('cancelling the confirm dialog deletes nothing', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())

    const dialog = await chooseRowDelete('Nightly report')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.deleteCron).not.toHaveBeenCalled()
  })

  it('the confirm dialog names, and deletes, the row it was opened from', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ id: 'job-1', name: 'Nightly report' }), mkJob({ id: 'job-2', name: 'Weekly digest' })],
    })
    vi.mocked(api).deleteCron.mockResolvedValue({})

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())

    const dialog = await chooseRowDelete('Weekly digest')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete job' }))
    await waitFor(() => expect(api.deleteCron).toHaveBeenCalledWith('job-2'))
    expect(api.deleteCron).not.toHaveBeenCalledWith('job-1')
  })
})

describe('SchedulePage batch select + bulk delete', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  const twoJobs = [
    mkJob({ id: 'job-1', name: 'Nightly report' }),
    mkJob({ id: 'job-2', name: 'Weekly digest' }),
  ]

  it('selecting rows shows the batch bar and deleting requires typing delete', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: twoJobs })
    vi.mocked(api).batchDeleteCron.mockResolvedValue({ ok: true, deleted: ['job-1', 'job-2'], failed: [] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())

    // Select both rows via their per-row checkboxes.
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select Nightly report' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select Weekly digest' }))
    expect(screen.getByText('2 selected')).toBeInTheDocument()

    // Open the confirm modal — the delete button is disarmed until "delete" is typed.
    await clickBulkDelete(/Delete 2 selected/)
    const modal = await screen.findByRole('dialog')
    expect(modal).toBeInTheDocument()
    const armBtn = screen.getByRole('button', { name: 'Delete 2' })
    expect(armBtn).toBeDisabled()
    expect(api.batchDeleteCron).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText(/Type/, { selector: 'input' }), { target: { value: 'delete' } })
    expect(armBtn).not.toBeDisabled()

    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })
    fireEvent.click(armBtn)
    await waitFor(() => expect(api.batchDeleteCron).toHaveBeenCalledWith(['job-1', 'job-2']))
    // Modal closes and selection clears on full success.
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('keeps failed ids selected and surfaces the failure count', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: twoJobs })
    vi.mocked(api).batchDeleteCron.mockResolvedValue({ ok: false, deleted: ['job-1'], failed: ['job-2'] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())

    fireEvent.click(screen.getByRole('checkbox', { name: 'Select Nightly report' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select Weekly digest' }))
    await clickBulkDelete(/Delete 2 selected/)
    await screen.findByRole('dialog')
    fireEvent.change(screen.getByLabelText(/Type/, { selector: 'input' }), { target: { value: 'delete' } })

    // job-1 deletes; job-2 fails and stays behind after reload.
    vi.mocked(api).crons.mockResolvedValue({ jobs: [twoJobs[1]] })
    fireEvent.click(screen.getByRole('button', { name: 'Delete 2' }))

    await waitFor(() => expect(api.batchDeleteCron).toHaveBeenCalledWith(['job-1', 'job-2']))
    // Modal stays open with the error; the failed job remains selected for retry.
    expect(await screen.findByText('1 of 2 jobs could not be deleted')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    // The retry scope narrowed to the one failure — the confirm button counts
    // the still-selected ids. Asserted from INSIDE the dialog: it is modal, so
    // Radix marks the table behind it aria-hidden and the row checkbox is not
    // reachable by role while it is open.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Delete 1' })).toBeInTheDocument())

    // Dismiss the dialog: the failed row is still checked, ready for a retry.
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: 'Select Weekly digest' })).toBeChecked())
  })
})

describe('SchedulePage empty-state preset cards', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders only the featured preset cards when there are no jobs', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)

    const featured = SCHEDULE_PRESETS.filter(p => p.featured)
    const nonFeatured = SCHEDULE_PRESETS.filter(p => !p.featured)

    // Every featured preset surfaces on the empty state (derived — no counts).
    await waitFor(() => expect(screen.getByText(featured[0].title)).toBeInTheDocument())
    for (const p of featured) {
      expect(screen.getByText(p.title)).toBeInTheDocument()
    }
    // Non-featured presets stay in the gallery, not the empty state.
    for (const p of nonFeatured) {
      // A non-featured title must never collide with a featured one.
      if (!featured.some(f => f.title === p.title)) {
        expect(screen.queryByText(p.title)).not.toBeInTheDocument()
      }
    }
  })

  it('"Browse all templates" opens the gallery with its header', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    const browse = await screen.findByRole('button', { name: /Browse all templates/ })
    fireEvent.click(browse)

    // The gallery modal renders its header + subtitle.
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('Schedule templates')).toBeInTheDocument()
    expect(screen.getByText(/you review and save before anything runs/i)).toBeInTheDocument()
  })

  it('gallery renders a section label for every non-empty category', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByRole('button', { name: /Browse all templates/ }))
    await screen.findByRole('dialog')

    // Derived from the data: only categories that actually have presets show.
    const nonEmpty = PRESET_CATEGORIES.filter(c => SCHEDULE_PRESETS.some(p => p.category === c.id))
    expect(nonEmpty.length).toBeGreaterThan(0)
    for (const cat of nonEmpty) {
      expect(screen.getByRole('region', { name: cat.label })).toBeInTheDocument()
    }
    // Empty categories must not render a section.
    const empty = PRESET_CATEGORIES.filter(c => !SCHEDULE_PRESETS.some(p => p.category === c.id))
    for (const cat of empty) {
      expect(screen.queryByRole('region', { name: cat.label })).not.toBeInTheDocument()
    }
  })

  it('clicking a gallery card closes the gallery and opens the create panel prefilled', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByRole('button', { name: /Browse all templates/ }))
    await screen.findByRole('dialog')

    // Pick any preset; the gallery card carries a unique aria-label so the
    // click can't collide with an empty-state featured card of the same title.
    const preset = SCHEDULE_PRESETS[0]
    fireEvent.click(screen.getByRole('button', { name: `Use the ${preset.title} template` }))

    // Gallery closes and the seeded create dialog opens. Asserted by the
    // gallery's own card disappearing, NOT by "no dialog remains": the create
    // view is itself a dialog now, so a `queryByRole('dialog')` check here
    // would be satisfied only if the thing under test had failed to open.
    await waitFor(() => expect(screen.queryByRole('button', { name: `Use the ${preset.title} template` })).not.toBeInTheDocument())
    const nameInput = (await screen.findByLabelText('Name', { selector: 'input' })) as HTMLInputElement
    expect(nameInput.value).toBe(preset.prefill.name)
    const msgInput = screen.getByLabelText('Message') as HTMLTextAreaElement
    expect(msgInput.value).toContain(preset.prefill.message)
  })
})

describe('SchedulePage template gallery (non-empty state)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('the Add Job split button opens the template gallery', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ id: 'job-1', name: 'Nightly report' })],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())

    // Blank-create stays a one-click primary; only the ▾ half is a menu.
    expect(screen.getByRole('button', { name: /Add Job/ })).toBeInTheDocument()
    await openGallery()

    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('Schedule templates')).toBeInTheDocument()
  })

  it('clicking a preset card opens the create panel with the prompt + name prefilled', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Error Digest')).toBeInTheDocument())

    fireEvent.click(screen.getByText('Error Digest'))

    const nameInput = (await screen.findByLabelText('Name', { selector: 'input' })) as HTMLInputElement
    expect(nameInput.value).toBe('Error Digest')
    const msgInput = screen.getByLabelText('Message') as HTMLTextAreaElement
    expect(msgInput.value).toContain('production errors')
  })

  it('a Monday weekly preset creates a Monday cron (pins the Mon=1 grid convention)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })
    vi.mocked(api).createCron.mockResolvedValue({})

    // Derived from data, not a hardcoded title: any weekly preset scheduled on
    // Monday at a fixed time. Reached through the gallery, since write-capable
    // presets are deliberately absent from the featured empty-state row.
    const weekly = SCHEDULE_PRESETS.find(
      p => p.prefill.schedMode === 'weekly' &&
        p.prefill.weekDays?.length === 1 &&
        p.prefill.weekDays[0] === 1 &&
        !!p.prefill.weekTime,
    )!
    expect(weekly).toBeDefined()
    const [hh, mm] = weekly.prefill.weekTime!.split(':').map(Number)

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByRole('button', { name: /Browse all templates/ }))
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: `Use the ${weekly.title} template` }))

    const createBtn = await screen.findByRole('button', { name: 'Create' })
    fireEvent.click(createBtn)

    await waitFor(() => expect(api.createCron).toHaveBeenCalled())
    const body = vi.mocked(api).createCron.mock.calls[0][0] as Record<string, unknown>
    // Pins JobForm's grid weekday convention (Mon=1): a weekDays:[1] preset must
    // map to a Monday cron. If JobForm's day-numbering changes, this fails
    // loudly instead of silently shifting every weekly preset by a day.
    expect(body.cron).toBe(`${mm} ${hh} * * 1`)
  })
})

describe('SchedulePage write-capable preset indicator', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('never features a write-capable preset (first-run surface stays read-only)', () => {
    // Invariant, not a snapshot: a one-click unattended automation that pushes
    // branches / opens PRs / edits issues must not sit in the empty-state row a
    // brand-new user sees first, while its guardrails are prompt text rather
    // than an enforced deny rule. Write-capable presets live in the gallery.
    const featuredWrites = SCHEDULE_PRESETS.filter(p => p.featured && p.writes)
    expect(featuredWrites.map(p => p.id)).toEqual([])
    // Guard: the row is not empty and write-capable presets do exist.
    expect(SCHEDULE_PRESETS.filter(p => p.featured).length).toBeGreaterThan(0)
    expect(SCHEDULE_PRESETS.filter(p => p.writes).length).toBeGreaterThan(0)
  })

  it('gallery shows the "Writes to your repos" badge on exactly the writes-tagged presets', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByRole('button', { name: /Browse all templates/ }))
    await screen.findByRole('dialog')

    // Derived from data — no hardcoded counts: one badge per writes preset in
    // the gallery, plus any that also appear on the featured empty-state row
    // (currently none, by the invariant above).
    const writesCount = SCHEDULE_PRESETS.filter(p => p.writes).length
    const featuredWritesCount = SCHEDULE_PRESETS.filter(p => p.writes && p.featured).length
    const badges = screen.getAllByText('Writes to your repos')
    expect(badges.length).toBe(writesCount + featuredWritesCount)
    expect(writesCount).toBeGreaterThan(0)
  })

  it('picking a writes preset shows the advisory notice in the create panel', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    const writesPreset = SCHEDULE_PRESETS.find(p => p.writes)!

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByRole('button', { name: /Browse all templates/ }))
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: `Use the ${writesPreset.title} template` }))

    // Addressed by test id rather than by role: the create dialog can carry a
    // SECOND advisory note (the cheaper-execution-mode hint), and a bare
    // `role="note"` query cannot tell the two apart. The contract here is about
    // the writes notice specifically.
    const writesNotice = await screen.findByTestId('schedule-writes-notice')
    expect(writesNotice).toHaveTextContent(/not enforced policy/i)
    // The warn hue meant for a `bg-warn-subtle` wash, not `text-warn-fg`: that
    // token is black in the dark themes and vanishes over the 12% tint
    // (dark-on-dark, #21450 / #21335).
    expect(writesNotice).toHaveClass('bg-warn-subtle', 'text-warn-text')
    expect(writesNotice).not.toHaveClass('text-warn-fg')
  })

  it('re-selecting the SAME preset resets the form (pins the selection-nonce remount)', async () => {
    // Without the nonce in JobDetailDialog's key, React keeps JobForm mounted
    // across a second pick of the same preset, so edits from the first pick
    // survive into the "fresh" form and can be saved unnoticed.
    // The create view is a modal, so the Templates button behind it is
    // aria-hidden while it is open — the re-pick path dismisses the create
    // dialog first, which is also what a user has to do.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })

    const preset = SCHEDULE_PRESETS[0]

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByLabelText('Browse schedule templates')).toBeInTheDocument())
    await openGallery()
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: `Use the ${preset.title} template` }))

    const nameInput = await screen.findByDisplayValue(preset.prefill.name)
    fireEvent.change(nameInput, { target: { value: 'EDITED BY USER' } })
    expect(screen.getByDisplayValue('EDITED BY USER')).toBeInTheDocument()

    // Dismiss the create dialog, then re-open the gallery and pick the SAME
    // preset again.
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Discard schedule' }))
    await waitFor(() => expect(screen.getByLabelText('Browse schedule templates')).toBeInTheDocument())
    await openGallery()
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: `Use the ${preset.title} template` }))

    // Must be a fresh mount seeded from the preset, not the edited state.
    await waitFor(() => expect(screen.getByDisplayValue(preset.prefill.name)).toBeInTheDocument())
    expect(screen.queryByDisplayValue('EDITED BY USER')).not.toBeInTheDocument()
  })

  it('saving a silence-promising preset sends silent=true in the create body', async () => {
    // Data-only assertions are not enough: an earlier revision seeded
    // prefill.silent into JobForm's defaults object while the state initializer
    // still read defaults.silent, so the flag never reached the API and every
    // quiet run still delivered "_No response._". This asserts the wire format,
    // which is what actually governs delivery.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })
    vi.mocked(api).createCron.mockResolvedValue({})

    const silentPreset = SCHEDULE_PRESETS.find(p => p.prefill.silent)!

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByLabelText('Browse schedule templates')).toBeInTheDocument())
    await openGallery()
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: `Use the ${silentPreset.title} template` }))
    fireEvent.click(await screen.findByRole('button', { name: 'Create' }))

    await waitFor(() => expect(api.createCron).toHaveBeenCalled())
    const body = vi.mocked(api).createCron.mock.calls[0][0] as Record<string, unknown>
    expect(body.silent).toBe(true)
  })

  it('a report-only preset is never tagged writes', () => {
    // Guards the badge against drifting from the prompt: two presets were made
    // report-only because acting on untrusted comment/issue text would let a
    // commenter drive writes with the owner's credentials. The card must not
    // then claim the job pushes branches.
    for (const p of SCHEDULE_PRESETS) {
      if (/REPORT-ONLY/i.test(p.prefill.message)) {
        expect(p.writes, `${p.id} is report-only but tagged writes`).not.toBe(true)
      }
    }
  })

  it('presets that promise silence set prefill.silent', () => {
    // The "end silently" clause only holds if the saved job has silent=true;
    // otherwise every no-signal run delivers "_No response._".
    const silentPresets = SCHEDULE_PRESETS.filter(p => /end silently/i.test(p.prefill.message))
    expect(silentPresets.length).toBeGreaterThan(0)
    for (const p of silentPresets) {
      expect(p.prefill.silent, `${p.id} promises silence but omits silent`).toBe(true)
    }
  })

  it('picking a read-only preset shows no advisory notice', async () => {
    // Deliberately a SEPARATE render rather than closing and re-opening the
    // panel in one test: the close affordance is shared page chrome whose
    // accessible name is not this feature's contract (a second /Close/i button
    // on the page once made the combined test ambiguous). Two clean renders
    // assert the same behavioural pair without coupling to that chrome.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    const readOnlyPreset = SCHEDULE_PRESETS.find(p => !p.writes)!

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByRole('button', { name: /Browse all templates/ }))
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: `Use the ${readOnlyPreset.title} template` }))

    await waitFor(() => expect(screen.getByDisplayValue(readOnlyPreset.prefill.name)).toBeInTheDocument())
    expect(screen.queryByTestId('schedule-writes-notice')).not.toBeInTheDocument()
  })
})

describe('SchedulePage job detail dialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('opens the detail dialog on a row click, titled with the job name', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('Nightly report'))

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toBeInTheDocument()
    // The form is the detail view's payload, not just a titled shell.
    expect(await screen.findByDisplayValue('Nightly report')).toBeInTheDocument()
  })

  it('?job=<id> opens that job\'s detail once the list loads (the Mate Profile link)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ id: 'job-7', name: 'Linked job' })] })

    renderWithProviders(<SchedulePage />, { route: '/schedule?job=job-7' })
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(await screen.findByDisplayValue('Linked job')).toBeInTheDocument()
  })

  it('keeps ?job=<id> through a failed first load so Retry can still open it', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons
      .mockReset()
      .mockRejectedValueOnce(new Error('first load failed'))
      .mockResolvedValue({ jobs: [mkJob({ id: 'job-7', name: 'Linked job' })] })

    renderWithProviders(<SchedulePage />, { route: '/schedule?job=job-7' })
    expect(await screen.findByText('first load failed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(await screen.findByDisplayValue('Linked job')).toBeInTheDocument()
  })

  it('?job=<id>&tab=logs opens that job on its run log', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ id: 'job-7', name: 'Linked job' })] })

    renderWithProviders(<SchedulePage />, { route: '/schedule?job=job-7&tab=logs' })
    const dialog = await screen.findByRole('dialog')
    // The Logs view replaces the form, so the name field is not on screen.
    await waitFor(() => expect(within(dialog).queryByDisplayValue('Linked job')).not.toBeInTheDocument())
    expect(within(dialog).getByRole('button', { name: /Save/ })).toBeDisabled()
  })

  it('labels a job Kiro Crew paused after failures apart from one the user paused', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [
      mkJob({ id: 'auto', name: 'Auto stopped', enabled: false, user_paused: false, last_status: 'error', consecutive_failures: 5 }),
      mkJob({ id: 'mine', name: 'Paused by me', enabled: false, user_paused: true, last_status: 'error', consecutive_failures: 1 }),
    ] })

    renderWithProviders(<SchedulePage />)
    const autoRow = (await screen.findByText('Auto stopped')).closest('tr')!
    // One line: a longer translation is cut, with the whole text on hover.
    const autoPill = within(autoRow).getByText('Paused after 5 failures')
    expect(autoPill.tagName).toBe('SPAN')
    expect(autoPill.className).toMatch(/\btruncate\b/)
    expect(autoPill.parentElement).toHaveAttribute('title', 'Paused after 5 failures')
    expect(autoPill.parentElement?.className).toMatch(/\bmin-w-0\b/)
    const mineRow = screen.getByText('Paused by me').closest('tr')!
    expect(within(mineRow).getByText('Paused')).toBeInTheDocument()
    expect(within(mineRow).queryByText(/Paused after/)).not.toBeInTheDocument()
  })

  it('says a paused one-shot missed its time, and keeps its Run on', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-11-30T04:01:00Z'))
    const now = Date.now() / 1000
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [
      // It ran: its last-run line already says when, so the row adds no note.
      mkJob({ id: 'ran', name: 'Ran once', enabled: false, user_paused: false, at: now - 3600, last_run_ts: now - 500, last_status: 'error', consecutive_failures: 2 }),
      mkJob({ id: 'failing', name: 'Failing loop', enabled: false, user_paused: false, last_run_ts: now - 500, last_status: 'error', consecutive_failures: 2 }),
      mkJob({ id: 'missed', name: 'Missed one', enabled: false, user_paused: true, at: now - 120, last_run_ts: undefined, last_status: '' }),
      mkJob({ id: 'later', name: 'Later one', enabled: false, user_paused: true, at: now + 600, last_run_ts: undefined, last_status: '' }),
      mkJob({ id: 'loop', name: 'Paused loop', enabled: false, user_paused: true }),
    ] })

    renderWithProviders(<SchedulePage />)
    const ranRow = (await screen.findByText('Ran once')).closest('tr')!
    expect(within(ranRow).queryByTestId('cron-one-shot-note')).not.toBeInTheDocument()
    expect(within(ranRow).getByRole('button', { name: 'Run' })).toBeEnabled()
    // Only a recurring job that paused itself has Resume in Run's place.
    expect(within(ranRow).queryByTestId('schedule-row-resume')).not.toBeInTheDocument()
    const failingRow = screen.getByText('Failing loop').closest('tr')!
    expect(within(failingRow).getByTestId('schedule-row-resume')).toBeEnabled()
    const missedRow = screen.getByText('Missed one').closest('tr')!
    expect(within(missedRow).getByTestId('cron-one-shot-note')).toHaveTextContent(/^Missed its time while paused$/)
    expect(within(missedRow).getByRole('button', { name: 'Run' })).toBeEnabled()
    const laterRow = screen.getByText('Later one').closest('tr')!
    expect(within(laterRow).queryByTestId('cron-one-shot-note')).not.toBeInTheDocument()
    // A paused recurring job still resumes to run.
    const loopRow = screen.getByText('Paused loop').closest('tr')!
    expect(within(loopRow).queryByTestId('cron-one-shot-note')).not.toBeInTheDocument()
    expect(within(loopRow).getByRole('button', { name: 'Run' })).toBeDisabled()
  })

  it('says a paused one-shot missed its time when that time passes on a page left open', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    const start = Date.UTC(2026, 10, 30, 4, 1, 0)
    vi.setSystemTime(start)
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [
      mkJob({ id: 'soon', name: 'Soon one', enabled: false, user_paused: true, at: start / 1000 + 5, last_run_ts: undefined, last_status: '' }),
    ] })

    renderWithProviders(<SchedulePage />)
    const row = (await screen.findByText('Soon one')).closest('tr')!
    expect(within(row).queryByTestId('cron-one-shot-note')).not.toBeInTheDocument()
    const reads = vi.mocked(api).crons.mock.calls.length

    // The shared clock re-reads the wall clock at once when the tab becomes visible.
    act(() => {
      vi.setSystemTime(start + 5000)
      document.dispatchEvent(new Event('visibilitychange'))
    })
    expect(within(row).getByTestId('cron-one-shot-note')).toHaveTextContent(/^Missed its time while paused$/)
    expect(vi.mocked(api).crons.mock.calls.length).toBe(reads)
  })

  it('?job=<unknown id> lands on the list with no dialog', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })

    renderWithProviders(<SchedulePage />, { route: '/schedule?job=gone' })
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('keeps the job selected after the dialog is dismissed, so the Executions filter survives', async () => {
    // The detail view was a side panel that could stay open beside the
    // Executions table; as a modal it cannot, so the job selection is held in
    // state SEPARATE from the dialog's open flag. Without that split, closing
    // the modal to look at the executions it was filtering would clear the
    // filter — this asserts the jobId still reaches the history query.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())

    fireEvent.click(screen.getByText('Nightly report'))
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    // The view switcher is a collapsing SegmentedControl: jsdom reports a 0px
    // container, so it renders in its dropdown mode showing only the active
    // segment. Open it, then pick Executions.
    fireEvent.click(screen.getByText('List'))
    fireEvent.click(await screen.findByText('Executions'))

    await waitFor(() => expect(api.cronHistoryAll).toHaveBeenCalledWith(
      expect.objectContaining({ jobId: 'job-1' }),
    ))
  })

  it.each([
    ['with runs', ['job-1', 'job-2']],
    ['with no run of its own', ['job-2']],
  ])('names the job Executions is filtered to, %s, and lists every job again on one press', async (_, ranJobs) => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob(), mkJob({ id: 'job-2', name: 'Weekly backup' })] })
    const runs = ranJobs.map(id => ({
      job_id: id, job_name: `run of ${id}`, run_id: `r-${id}`, started_at: 1_770_000_000, duration_ms: 1000, status: 'success', trigger: 'manual',
    }))
    vi.mocked(api).cronHistoryAll.mockImplementation(async ({ jobId }: { jobId?: string } = {}) => (
      { runs: runs.filter(r => !jobId || r.job_id === jobId) }
    ) as never)
    onTestFinished(() => { vi.mocked(api).cronHistoryAll.mockReset().mockResolvedValue({ runs: [] } as never) })

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    fireEvent.click(screen.getByText('List'))
    fireEvent.click(await screen.findByText('Executions'))

    await screen.findByText(ranJobs.includes('job-1') ? 'run of job-1' : 'No execution history yet')
    expect(screen.queryByText('run of job-2')).not.toBeInTheDocument()

    const clear = screen.getByRole('button', { name: 'Clear filter: Nightly report' })
    // A long name wraps: a cut one could not be read on a touch screen.
    expect(within(clear).getByText('Clear filter: Nightly report')).toHaveClass('[overflow-wrap:anywhere]')
    expect(clear.querySelector('.truncate')).toBeNull()
    clear.focus()
    fireEvent.click(clear)

    expect(await screen.findByText('run of job-2')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Clear filter/ })).not.toBeInTheDocument()
    // The pressed button is gone; focus stays in the view, not on the body.
    expect(document.activeElement).toContainElement(screen.getByText('run of job-2'))
    expect(document.body).not.toHaveFocus()
  })
})

describe('SchedulePage failed-job error surface', () => {
  beforeEach(() => vi.clearAllMocks())

  // A job's `last_error` is an error by origin, and AUTOSDE names `title=`-only
  // error text as no surface at all: invisible on touch, unreadable to a screen
  // reader, no hand-off. These pin both halves of that -- the row must not be
  // the only place it appears, and the dialog must show it for EVERY job type,
  // not just the `script` ones the guard used to allow.

  it('a failed row carries NEITHER the error nor a stale earlier success in its title', async () => {
    // Dropping last_error from the title is only half of it. last_result is the
    // PREVIOUS run's output, so leaving it on a failed row makes a red Error
    // badge read "ran ok" on hover -- stale success contradicting the very
    // state the badge flags.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      // A last run, so the row renders its "Failed" line: the line must not
      // carry the error either.
      jobs: [mkJob({ last_status: 'error', last_error: 'boom: exit 1', last_result: 'ran ok', last_run_ts: 1_700_000_000 })],
    })

    renderWithProviders(<SchedulePage />)
    await screen.findByText('Nightly report')

    const titles = (Array.from(document.querySelectorAll('[title]')) as HTMLElement[]).map(el => el.title)
    expect(titles.some(t => t.includes('boom: exit 1'))).toBe(false)
    expect(titles.some(t => t.includes('ran ok'))).toBe(false)
  })

  it('a row that did NOT fail still carries its output in the title', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ last_status: 'ok', last_result: 'ran ok', last_run_ts: 1_700_000_000 })],
    })

    renderWithProviders(<SchedulePage />)
    await screen.findByText('Nightly report')

    expect(screen.getByText(/^Last run /)).toHaveAttribute('title', 'ran ok')
  })

  it('a failed COMMAND job shows its error in the detail dialog, not only on hover', async () => {
    // The guard used to be `job?.script && job.last_error`, so a command job --
    // which has no `script` -- reached this dialog with no error surface at all.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ command: 'backup.sh', last_status: 'error', last_error: 'disk full' })],
    })

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))

    expect(await screen.findByTestId('schedule-job-last-error')).toHaveTextContent('disk full')
  })

  it('a COMMAND job that succeeded shows its output in the detail dialog', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ command: 'backup.sh', last_status: 'ok', last_result: '12 files copied' })],
    })

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))

    expect(await screen.findByText('12 files copied')).toBeInTheDocument()
  })

  it('the detail dialog shows the whole last output, read for the job, not the list preview', async () => {
    // GET /api/crons cuts a long result to a preview; GET /api/crons/{id} carries it whole.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ last_status: 'ok', last_result: 'first lines' })],
    })
    vi.mocked(api).cron.mockResolvedValueOnce(mkJob({ last_status: 'ok', last_result: 'first lines and the rest' }))

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))

    expect(await screen.findByText('first lines and the rest')).toBeInTheDocument()
    expect(api.cron).toHaveBeenCalledWith('job-1')
  })

  it('a failed read of the whole text says so and keeps the preview', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ last_status: 'ok', last_result: 'first lines' })],
    })
    vi.mocked(api).cron.mockRejectedValueOnce(new Error('job not found'))

    const { queryClient } = renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))

    const notice = await screen.findByTestId('schedule-job-full-text-error')
    expect(notice).toHaveTextContent('The full text of the last run did not load, and the text below may be cut short.')
    expect(notice).not.toHaveTextContent('job not found')
    expect(screen.getByTestId('schedule-job-last-output')).toHaveTextContent('first lines')

    vi.mocked(api).cron.mockResolvedValueOnce(mkJob({ last_status: 'ok', last_result: 'first lines and the rest' }))
    await act(() => queryClient.invalidateQueries({ queryKey: ['crons'] }))
    expect(await screen.findByText('first lines and the rest')).toBeInTheDocument()
    expect(screen.queryByTestId('schedule-job-full-text-error')).not.toBeInTheDocument()
  })

  it("a failed re-read after a new run shows that run's output, not the earlier run kept in the cache", async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ last_status: 'error', last_error: 'boom', last_run_ts: 100 })],
    })
    vi.mocked(api).cron.mockResolvedValueOnce(mkJob({ last_status: 'error', last_error: 'boom, whole traceback', last_run_ts: 100 }))
    const { store, queryClient } = renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    await waitFor(() => expect(screen.getByTestId('schedule-job-last-error')).toHaveTextContent('boom, whole traceback'))

    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ last_status: 'ok', last_result: 'ran fine', last_run_ts: 200 })],
    })
    vi.mocked(api).cron.mockRejectedValueOnce(new Error('read failed'))
    act(() => { store.dispatch(triggerCronRefresh()) })
    await act(() => queryClient.invalidateQueries({ queryKey: ['crons'] }))

    await screen.findByTestId('schedule-job-full-text-error')
    expect(screen.getByTestId('schedule-job-last-output')).toHaveTextContent('ran fine')
    expect(screen.queryByTestId('schedule-job-last-error')).not.toBeInTheDocument()
  })

  it('the failed-run traceback surface is not clipped to the 200px sliver', async () => {
    // #21061: the detail dialog is `max-h-[86vh]` with its own scrolling body,
    // and the Last Error notice sat under a fixed `max-h-[200px]`, so a
    // multi-line traceback rendered as a ~200px window that collapsed to a
    // one- or two-line sliver when the dialog scrolled -- exactly the line
    // naming the failure fell off. Both run surfaces carry the taller
    // viewport-relative cap instead.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({
        command: 'backup.sh',
        last_status: 'error',
        last_error: 'Traceback (most recent call last):\n  File "daily_report.py", line 42, in run\nConnectionError: Max retries exceeded',
      })],
    })

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))

    const notice = await screen.findByTestId('schedule-job-last-error')
    expect(notice.className).toContain('max-h-[min(45vh,420px)]')
    expect(notice.className).not.toContain('max-h-[200px]')
  })

  it('the successful-run output surface is not clipped to the 200px sliver', async () => {
    // Same cap as the Last Error notice (#21061): a long `last_result` on a
    // succeeded job lost all but ~200px to the inner scrollbar too.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ command: 'backup.sh', last_status: 'ok', last_result: '12 files copied' })],
    })

    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))

    const pre = (await screen.findByText('12 files copied')).closest('pre')
    expect(pre).not.toBeNull()
    expect(pre!.className).toContain('max-h-[min(45vh,420px)]')
    expect(pre!.className).toContain('shrink-0')
    expect(pre!.className).not.toContain('max-h-[200px]')
  })

})

describe('SchedulePage translated labels', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  afterEach(async () => {
    // The test's tree is still mounted here, and a dialog's ErrorNotice
    // subscribes to language switches, so the reset re-renders it: run it in act.
    await act(async () => { await i18next.changeLanguage('en') })
  })

  it('names the job dialog tabs in the active language', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })
    await i18next.changeLanguage('de')

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Nightly report'))
    const dialog = await screen.findByRole('dialog')

    // The tab row may collapse to a menu at this width; open it if it did.
    const toggle = within(dialog).queryByRole('button', { name: 'Details', expanded: false })
    if (toggle) fireEvent.click(toggle)
    expect(within(dialog).getByRole('radio', { name: 'Protokolle' })).toBeInTheDocument()
    expect(within(dialog).queryByRole('radio', { name: 'Logs' })).not.toBeInTheDocument()
  })

  it.each([
    [1, 'Delete 1 selected job'],
    [2, 'Delete 2 selected jobs'],
  ])('titles the bulk Delete button with a real plural for %i selected', async (n, title) => {
    const { api } = await import('../api/client')
    const jobs = [mkJob({ id: 'job-1', name: 'Nightly report' }), mkJob({ id: 'job-2', name: 'Weekly digest' })]
    vi.mocked(api).crons.mockResolvedValue({ jobs })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    for (const job of jobs.slice(0, n)) {
      fireEvent.click(screen.getByRole('checkbox', { name: `Select ${job.name}` }))
    }

    openBatchMenu()
    expect(await screen.findByTitle(title)).toBeInTheDocument()
  })

  it('titles the bulk Delete button in the active language', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })
    await i18next.changeLanguage('de')

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    const row = screen.getByText('Nightly report').closest('tr')!
    fireEvent.click(within(row).getByRole('checkbox'))

    fireEvent.keyDown(screen.getByRole('button', { name: i18next.t('pages.schedulePage.batchActions.actions_for_selected') }), { key: 'Enter' })
    expect(await screen.findByTitle('1 ausgewählten Job löschen')).toBeInTheDocument()
  })

  // Japanese puts the count and the verb in a different order from English, so
  // gluing translated fragments around the number read wrong ("2 選択済み",
  // "選択されたジョブと その実行履歴…"). Each line must be one whole sentence.
  it('renders the bulk-delete copy as whole sentences in Japanese', async () => {
    const { api } = await import('../api/client')
    const jobs = [mkJob({ id: 'job-1', name: 'Nightly report' }), mkJob({ id: 'job-2', name: 'Weekly digest' })]
    vi.mocked(api).crons.mockResolvedValue({ jobs })
    await i18next.changeLanguage('ja')

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    for (const name of ['Nightly report', 'Weekly digest']) {
      fireEvent.click(within(screen.getByText(name).closest('tr')!).getByRole('checkbox'))
    }

    expect(screen.getByText('2 件選択済み')).toBeInTheDocument()
    fireEvent.keyDown(screen.getByRole('button', { name: i18next.t('pages.schedulePage.batchActions.actions_for_selected') }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: '選択した 2 件を削除' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('heading', { name: '2 件のスケジュール済みジョブを削除しますか？' })).toBeInTheDocument()
    expect(within(dialog).getByText('選択したジョブとその実行履歴を完全に削除します。この操作は取り消せません。')).toBeInTheDocument()
    const label = dialog.querySelector('label[for="batch-delete-confirm"]')!
    expect(label.textContent).toBe('確認するには delete と入力します')
    expect(within(label as HTMLElement).getByText('delete').tagName).toBe('CODE')
  })

  it('describes one selected job in the singular, in English', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    fireEvent.click(within(screen.getByText('Nightly report').closest('tr')!).getByRole('checkbox'))
    await clickBulkDelete(/^Delete 1 selected$/)
    const dialog = await screen.findByRole('dialog')

    expect(within(dialog).getByRole('heading', { name: 'Delete 1 scheduled job?' })).toBeInTheDocument()
    expect(within(dialog).getByText(
      'This permanently removes the selected job and its run history. This action cannot be undone.',
    )).toBeInTheDocument()
  })
})

describe('SchedulePage strict-schedule marker', () => {
  beforeEach(() => { vi.clearAllMocks() })

  it('marks a strict job row and leaves a non-strict row unmarked', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [
      mkJob({ id: 'strict', name: 'Strict job', strict_schedule: true }),
      mkJob({ id: 'loose', name: 'Loose job' }),
    ] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Strict job')).toBeInTheDocument())

    const strictRow = screen.getByText('Strict job').closest('tr') as HTMLElement
    const looseRow = screen.getByText('Loose job').closest('tr') as HTMLElement
    const badge = within(strictRow).getByTestId('schedule-strict-badge')
    expect(badge).toHaveTextContent('Exact time')
    expect(within(looseRow).queryByTestId('schedule-strict-badge')).toBeNull()
  })
})
