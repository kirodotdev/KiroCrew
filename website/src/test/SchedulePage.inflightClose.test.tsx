import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useState } from 'react'
import { screen, fireEvent, createEvent, waitFor, within, act } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation, useNavigationStakeNow } from '../components/NavigationLeaveGuard'
import { ApiError } from '../api/apiError'
import { ERROR_HANDOFF_KEY, attachReport, buildErrorReport } from '../utils/errorReport'
import { triggerCronRefresh } from '../store/dashboardSlice'
import type { CronJob } from '../types'

// The Schedule page's job dialog while a save is in flight (#10307). A POST
// cannot be un-sent, so dismissal is never refused: the dialog says the save
// may still go through, a late answer refreshes the list without touching the
// dialog open by then, a late failure is reported on the page, and a page leave
// is refused while the dialog holds typed work.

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
    cronFolders: vi.fn().mockResolvedValue([]),
    createCron: vi.fn(),
    updateCron: vi.fn(),
    toggleCron: vi.fn().mockResolvedValue({ ok: true }),
    runCron: vi.fn().mockResolvedValue({ ok: true }),
    cancelCron: vi.fn().mockResolvedValue({ ok: true }),
    cronScript: vi.fn().mockResolvedValue({ source: 'pass', reviewable: true, sha256: 'a' }),
    cronSecretsGrant: vi.fn(),
    models: vi.fn().mockResolvedValue([]),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))

/** A create whose answer the test releases by hand. */
function deferCreate(api: { createCron: ReturnType<typeof vi.fn> }) {
  let settle!: { resolve: (v: unknown) => void; reject: (e: unknown) => void }
  api.createCron.mockImplementationOnce(() => new Promise((resolve, reject) => { settle = { resolve, reject } }))
  return () => settle
}

/** Open a blank create, type a job and press Create. */
async function startCreate(name: string) {
  fireEvent.click(await screen.findByRole('button', { name: /Add Job/ }))
  const dialog = await screen.findByRole('dialog')
  fireEvent.change(within(dialog).getByLabelText('Name', { selector: 'input' }), { target: { value: name } })
  fireEvent.change(within(dialog).getByLabelText('Message', { selector: 'textarea' }), { target: { value: 'do it' } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))
  return dialog
}

/** Reads the published stake (what arms browser Back) and the leave guard's answer. */
function LeaveProbe() {
  const mayLeave = useMayLeaveForNavigation()
  const stakeNow = useNavigationStakeNow()
  const [answer, setAnswer] = useState('')
  return <button type="button" data-testid="leave-probe" onClick={() => setAnswer(`stake=${stakeNow()} leave=${mayLeave()}`)}>{answer}</button>
}

describe('SchedulePage job dialog while a save is in flight', () => {
  beforeEach(async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockReset().mockResolvedValue({ jobs: [mkJob()] })
    vi.mocked(api).createCron.mockReset()
  })

  it('offers Close with the may-still-be-created line, and a late success leaves the dialog open now alone', async () => {
    const { api } = await import('../api/client')
    const settle = deferCreate(vi.mocked(api))
    renderWithProviders(<SchedulePage />)
    const dialog = await startCreate('Morning digest')

    await within(dialog).findByText("Closing won't cancel this — the schedule may still be created.")
    expect(within(dialog).queryByRole('button', { name: 'Cancel' })).toBeNull()
    // By its text: the dialog's corner X is also named Close.
    fireEvent.click(within(dialog).getByText('Close', { selector: 'button' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    // Another dialog is open when the first create answers.
    fireEvent.click(await screen.findByText('Nightly report'))
    await screen.findByRole('dialog', { name: 'Nightly report' })
    const reads = vi.mocked(api).crons.mock.calls.length
    await act(async () => { settle().resolve({}) })

    await waitFor(() => expect(vi.mocked(api).crons.mock.calls.length).toBeGreaterThan(reads))
    expect(screen.getByRole('dialog', { name: 'Nightly report' })).toBeInTheDocument()
  })

  it('reports each create that fails after its dialog closed, saying which and whether it was decided', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).createCron.mockRejectedValueOnce(new ApiError(400, 'Name taken'))
    const refused = deferCreate(vi.mocked(api))
    const unanswered = deferCreate(vi.mocked(api))
    renderWithProviders(<SchedulePage />)

    // A failure while its dialog is open stays in the dialog.
    const open = await startCreate('Inline')
    await within(open).findByText('Name taken')
    expect(screen.queryByTestId('schedule-late-save-error')).toBeNull()
    fireEvent.click(within(open).getByRole('button', { name: 'Cancel' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Discard schedule' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    for (const name of ['Morning digest', 'Evening digest']) {
      const dialog = await startCreate(name)
      fireEvent.click(await within(dialog).findByText('Close', { selector: 'button' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    }
    await act(async () => { refused().reject(new ApiError(400, 'Bad schedule')) })
    await act(async () => { unanswered().reject(new TypeError('Failed to fetch')) })

    const notices = await screen.findAllByTestId('schedule-late-save-error')
    expect(notices).toHaveLength(2)
    expect(notices[0]).toHaveTextContent('“Morning digest” wasn\'t saved.')
    expect(notices[0]).toHaveTextContent('Bad schedule')
    expect(notices[1]).toHaveTextContent('“Evening digest” may or may not have been saved — the server didn\'t confirm it.')
    expect(notices[1]).toHaveTextContent('Failed to fetch')

    fireEvent.click(within(notices[0]).getByRole('button', { name: /Dismiss/ }))
    await waitFor(() => expect(screen.getAllByTestId('schedule-late-save-error')).toHaveLength(1))
  })

  it('refuses a page leave only while the dialog holds typed work', async () => {
    renderWithProviders(<NavigationLeaveGuardProvider><SchedulePage /><LeaveProbe /></NavigationLeaveGuardProvider>)
    fireEvent.click(await screen.findByRole('button', { name: /Add Job/ }))
    const dialog = await screen.findByRole('dialog')

    fireEvent.click(screen.getByTestId('leave-probe'))
    expect(screen.getByTestId('leave-probe')).toHaveTextContent('stake=false leave=true')

    fireEvent.change(within(dialog).getByLabelText('Name', { selector: 'input' }), { target: { value: 'Draft' } })
    fireEvent.click(screen.getByTestId('leave-probe'))
    expect(screen.getByTestId('leave-probe')).toHaveTextContent('stake=true leave=false')
  })

  it.each(['Escape', 'a press outside', 'Close', 'Cancel'])('asks before %s drops a typed job, and closes an untouched one at once', async way => {
    renderWithProviders(<SchedulePage />)
    const openForm = async () => {
      fireEvent.click(await screen.findByRole('button', { name: /Add Job/ }))
      const dialog = await screen.findByRole('dialog', { name: 'New Job' })
      const name = within(dialog).getByLabelText('Name', { selector: 'input' })
      // Radix hears a press outside from the task after its mount on.
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
      const leave = () => {
        if (way === 'Escape') fireEvent.keyDown(name, { key: 'Escape' })
        else if (way === 'a press outside') { fireEvent.pointerDown(document.body); fireEvent.click(document.body) }
        else fireEvent.click(within(dialog).getByRole('button', { name: way }))
      }
      return { name, leave }
    }
    const { leave } = await openForm()
    leave()
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    const typed = await openForm()
    typed.name.focus()
    fireEvent.change(typed.name, { target: { value: 'Draft' } })
    typed.leave()
    expect(await screen.findByRole('dialog', { name: 'Discard the new schedule?' })).toHaveAccessibleDescription('The schedule you typed has not been saved and will be lost.')
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }))
    await waitFor(() => expect(screen.queryByText('Discard the new schedule?')).toBeNull())
    expect(typed.name).toHaveValue('Draft')
    if (way === 'Escape') expect(typed.name).toHaveFocus()
    typed.leave()
    fireEvent.click(await screen.findByRole('button', { name: 'Discard schedule' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('asks nothing when only somebody else changed the job under an untouched form', async () => {
    const { api } = await import('../api/client')
    const { store } = renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    await screen.findByRole('dialog', { name: 'Nightly report' })
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ name: 'Renamed', message: 'other words' })] })
    act(() => { store.dispatch(triggerCronRefresh()) })
    const dialog = await screen.findByRole('dialog', { name: 'Renamed' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('asks before an edit is dropped, and asks nothing while its save is in flight', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).updateCron.mockImplementationOnce(() => new Promise(() => {}))
    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    const dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
    const name = within(dialog).getByLabelText('Name', { selector: 'input' })
    fireEvent.change(name, { target: { value: 'Nightly digest' } })
    fireEvent.keyDown(name, { key: 'Escape' })
    expect(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).toHaveAccessibleDescription('Your changes to this schedule have not been saved and will be lost.')
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }))

    fireEvent.click(await within(dialog).findByRole('button', { name: 'Save' }))
    await within(dialog).findByText("Closing won't cancel this — your changes may still be saved.")
    fireEvent.keyDown(name, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('keeps an edit on its form while the save is in flight, so its failure is shown there', async () => {
    const { api } = await import('../api/client')
    let fail!: (e: unknown) => void
    vi.mocked(api).updateCron.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    const dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
    // The tab row may collapse to a menu at this width; open it if it did.
    const pickTab = async (current: string, next: string) => {
      const toggle = within(dialog).queryByRole('button', { name: current, expanded: false })
      if (toggle) fireEvent.click(toggle)
      fireEvent.click(await within(dialog).findByRole('radio', { name: next }))
    }
    // No form on Logs, so nothing there could report a save.
    await pickTab('Details', 'Logs')
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()
    await pickTab('Logs', 'Details')

    fireEvent.change(within(dialog).getByLabelText('Name', { selector: 'input' }), { target: { value: 'Nightly digest' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    await within(dialog).findByText("Closing won't cancel this — your changes may still be saved.")

    await pickTab('Details', 'Logs')
    expect(within(dialog).getByLabelText('Name', { selector: 'input' })).toBeInTheDocument()
    await act(async () => { fail(new ApiError(500, 'Gateway error')) })
    await within(dialog).findByText('Failed to save')
  })

  it('asks before Logs takes a typed edit away', async () => {
    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    const dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
    const name = within(dialog).getByLabelText('Name', { selector: 'input' })
    const pickLogs = async () => {
      const toggle = within(dialog).queryByRole('button', { name: 'Details', expanded: false })
      if (toggle) fireEvent.click(toggle)
      fireEvent.click(await within(dialog).findByRole('radio', { name: 'Logs' }))
    }
    fireEvent.change(name, { target: { value: 'Nightly digest' } })
    await pickLogs()
    await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }))
    expect(name).toHaveValue('Nightly digest')

    const { api } = await import('../api/client')
    let answer!: (v: { ok: boolean }) => void
    vi.mocked(api).toggleCron.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Pause' }))
    await pickLogs()
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(within(dialog).queryByLabelText('Name', { selector: 'input' })).toBeNull())
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull()
    // The answer to a press from before does not close the logs.
    await act(async () => { answer({ ok: true }) })
    expect(screen.getByRole('dialog', { name: 'Nightly report' })).toBeInTheDocument()
  })

  it.each([
    ['Pause', 'toggleCron', {}, { enabled: false }, 'Resume'],
    ['Run Now', 'runCron', {}, { is_running: true }, 'Cancel Run'],
    ['Cancel Run', 'cancelCron', { is_running: true }, {}, 'Run Now'],
  ] as const)('%s closes the dialog only when nothing is typed in it', async (button, call, before, after, then) => {
    const { api } = await import('../api/client')
    const crons = vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob(before)] })
    vi.mocked(api)[call].mockImplementation(async () => { crons.mockResolvedValue({ jobs: [mkJob(after)] }); return { ok: true } })
    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    const dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
    const name = within(dialog).getByLabelText('Name', { selector: 'input' })
    fireEvent.change(name, { target: { value: 'Nightly digest' } })
    const sent = vi.mocked(api)[call].mock.calls.length
    fireEvent.click(within(dialog).getByRole('button', { name: button }), { detail: 1 })
    // The second half of a double press can land before the button has changed.
    fireEvent.click(within(dialog).getByRole('button', { name: button }), { detail: 2 })
    expect(vi.mocked(api)[call].mock.calls.length).toBe(sent + 1)
    const changed = await within(dialog).findByRole('button', { name: then })
    expect(name).toHaveValue('Nightly digest')
    // Or on the button that took the first one's place.
    const pressed = () => [vi.mocked(api).toggleCron, vi.mocked(api).runCron, vi.mocked(api).cancelCron].map(one => one.mock.calls.length)
    const once = pressed()
    fireEvent.click(changed, { detail: 2 })
    expect(pressed()).toEqual(once)
    // A browser clicks on each Enter keydown that is not prevented: a held key's repeats are, a fresh press is not.
    expect(fireEvent.keyDown(changed, { key: 'Enter', repeat: true })).toBe(false)
    expect(fireEvent.keyDown(changed, { key: 'Enter' })).toBe(true)

    crons.mockResolvedValue({ jobs: [mkJob(before)] })
    fireEvent.change(name, { target: { value: 'Nightly report' } })
    fireEvent.click(await within(dialog).findByRole('button', { name: then }), { detail: 1 })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('takes one press at a time, and starts the next from what the last ones did, before the list has refreshed', async () => {
    const { api } = await import('../api/client')
    const { store } = renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    const dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
    fireEvent.change(within(dialog).getByLabelText('Name', { selector: 'input' }), { target: { value: 'Nightly digest' } })
    let older!: (v: { jobs: CronJob[] }) => void
    vi.mocked(api).crons.mockImplementationOnce(() => new Promise(resolve => { older = resolve }))
    act(() => { store.dispatch(triggerCronRefresh()) }) // a read from before the press
    let answer!: (v: { ok: boolean }) => void
    const toggle = vi.mocked(api).toggleCron.mockReset().mockResolvedValue({ ok: true }).mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    vi.mocked(api).runCron.mockReset().mockResolvedValue({ ok: true })
    vi.mocked(api).crons.mockReturnValue(new Promise(() => {})) // the refreshed list never comes
    const pause = within(dialog).getByRole('button', { name: 'Pause' })
    pause.focus()
    fireEvent.click(pause)
    fireEvent.click(pause)
    expect(toggle.mock.calls).toEqual([['job-1', false]])
    expect(pause).toHaveFocus()
    await act(async () => { answer({ ok: true }) })
    // Neither that older read nor a run started in between makes the job look unpaused.
    await act(async () => { older({ jobs: [mkJob()] }) })
    const run = within(dialog).getByRole('button', { name: 'Run Now' })
    run.focus()
    const enterAt = (button: HTMLElement, ms: number) => {
      const click = createEvent.click(button)
      Object.defineProperty(click, 'timeStamp', { value: ms })
      fireEvent(button, click)
    }
    enterAt(run, 1000)
    const cancelRun = await within(dialog).findByRole('button', { name: 'Cancel Run' })
    expect(cancelRun).toHaveFocus()
    const cancels = vi.mocked(api).cancelCron.mock.calls.length
    enterAt(cancelRun, 1400) // a second quick Enter does not cancel the run it started
    expect(vi.mocked(api).cancelCron.mock.calls.length).toBe(cancels)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Resume' }))
    expect(toggle.mock.calls).toEqual([['job-1', false], ['job-1', true]])
    await within(dialog).findByRole('button', { name: 'Pause' })
  })

  it("leaves typed work open after an answer about a script's secrets", async () => {
    const { api } = await import('../api/client')
    const script = '/crons/sync.py:run'
    const crons = vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ script, secret_env_pending: { KEY: 'key' } })] })
    vi.mocked(api).cronSecretsGrant.mockImplementationOnce(async () => { crons.mockResolvedValue({ jobs: [mkJob({ script })] }); return { ok: true } })
    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    const dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
    const name = within(dialog).getByLabelText('Name', { selector: 'input' })
    fireEvent.change(name, { target: { value: 'Nightly digest' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Deny' }))
    await waitFor(() => expect(within(dialog).queryByRole('button', { name: 'Deny' })).toBeNull())
    expect(name).toHaveValue('Nightly digest')
  })

  it("keeps a button's error when an earlier answer about secrets comes after it, until the next press", async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ script: '/crons/sync.py:run', secret_env_pending: { KEY: 'key' }, is_running: true })] })
    let answer!: (v: { ok: boolean }) => void
    const deny = vi.mocked(api).cronSecretsGrant.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    vi.mocked(api).cancelCron.mockRejectedValueOnce(new Error('job is not running'))
    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    const dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
    fireEvent.change(within(dialog).getByLabelText('Name', { selector: 'input' }), { target: { value: 'Nightly digest' } })
    const asked = deny.mock.calls.length
    fireEvent.click(within(dialog).getByRole('button', { name: 'Deny' }))
    await waitFor(() => expect(deny.mock.calls.length).toBe(asked + 1))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel Run' }))
    await within(dialog).findByText('job is not running')
    await act(async () => { answer({ ok: true }) })
    expect(within(dialog).getByText('job is not running')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Pause' }))
    await waitFor(() => expect(within(dialog).queryByText('job is not running')).toBeNull())
  })

  it("puts the server's reason on the page when an edit fails after its dialog closed", async () => {
    const { api } = await import('../api/client')
    let fail!: (e: unknown) => void
    vi.mocked(api).updateCron.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
    renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report'))
    const dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
    fireEvent.change(within(dialog).getByLabelText('Name', { selector: 'input' }), { target: { value: 'Nightly digest' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    fireEvent.click(await within(dialog).findByText('Close', { selector: 'button' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    await act(async () => { fail(new ApiError(400, 'Bad schedule')) })

    const notice = await screen.findByTestId('schedule-late-save-error')
    expect(notice).toHaveTextContent('“Nightly digest” wasn\'t saved.')
    expect(notice).toHaveTextContent('Bad schedule')
  })

  it.each(['create', 'edit'])('hands the agent the failed request when a late %s refusal is shown localized', async kind => {
    const { api } = await import('../api/client')
    sessionStorage.clear()
    const call = kind === 'create' ? vi.mocked(api).createCron : vi.mocked(api).updateCron
    let fail!: (e: unknown) => void
    call.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
    renderWithProviders(<SchedulePage />)
    let dialog: HTMLElement
    if (kind === 'create') dialog = await startCreate('Morning digest')
    else {
      fireEvent.click(await screen.findByText('Nightly report'))
      dialog = await screen.findByRole('dialog', { name: 'Nightly report' })
      // An edit that moves nothing sends no request, so the name is changed.
      fireEvent.change(within(dialog).getByLabelText('Name', { selector: 'input' }), { target: { value: 'Nightly digest' } })
      fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    }
    fireEvent.click(await within(dialog).findByText('Close', { selector: 'button' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    const message = 'name: exceeds max length 500'
    const detail = JSON.stringify({ error: message, code: 'invalid_name' })
    const report = buildErrorReport({ source: 'api', message, status: 400, code: 'invalid_name', endpoint: '/api/crons', detail })
    await act(async () => { fail(attachReport(new ApiError(400, message, detail), report)) })

    const notice = await screen.findByTestId('schedule-late-save-error')
    expect(notice).toHaveTextContent('The value for “Name” is too long or isn\'t valid.')
    expect(within(notice).getByText(message)).toHaveClass('text-muted')
    fireEvent.click(within(notice).getByText('Ask the agent'))
    const staged = sessionStorage.getItem(ERROR_HANDOFF_KEY) ?? ''
    for (const part of ['/api/crons -> HTTP 400', 'Code: invalid_name', message]) expect(staged).toContain(part)
  })
})
