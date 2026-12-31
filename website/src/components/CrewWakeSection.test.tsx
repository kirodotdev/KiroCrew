import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, cleanup, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

/**
 * Tests for the crew editor's "what wakes this crew" section.
 *
 * The attribution rule is the part worth pinning: a cron carries the crew it
 * runs as in `agent`, and an EMPTY `agent` means the default crew — so the
 * default crew's section must claim those or they would appear under no crew at
 * all. Both directions are asserted, because getting the empty case wrong is
 * silent (a job simply vanishes from every crew).
 */

const H = vi.hoisted(() => ({
  crons: vi.fn(),
  toggleCron: vi.fn(),
  runCron: vi.fn(),
  navigate: vi.fn(),
  createCron: vi.fn(),
  models: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    crons: H.crons,
    toggleCron: H.toggleCron,
    runCron: H.runCron,
    cancelCron: vi.fn(),
    cronToChat: vi.fn(),
    createCron: H.createCron,
    updateCron: vi.fn(),
    models: H.models,
  },
}))

vi.mock('react-router-dom', () => ({ useNavigate: () => H.navigate }))

import CrewWakeSection from './CrewWakeSection'
import { createTestStore } from '../test/helpers'

// `useCronActions` reads the store's dispatch (its open-in-chat lists the tab),
// so the section renders inside a Provider as it does in the app.
function wrap(node: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}><Provider store={createTestStore()}>{node}</Provider></QueryClientProvider>)
}

const JOB = {
  id: 'j1', name: 'gh-autofix-dispatcher', message: 'go', enabled: true,
  schedule: 'every 15m', last_status: 'ok', agent: 'shared-template', member_id: 'kirocrew-autofix',
  last_run_ts: Math.floor(Date.now() / 1000) - 240,
  next_run_ts: Math.floor(Date.now() / 1000) + 660,
}

beforeEach(() => {
  H.crons.mockReset(); H.toggleCron.mockReset(); H.runCron.mockReset(); H.navigate.mockReset()
  H.createCron.mockReset(); H.models.mockReset()
  H.toggleCron.mockResolvedValue({})
  H.runCron.mockResolvedValue({})
  H.createCron.mockResolvedValue({})
  H.models.mockResolvedValue([])
})
afterEach(cleanup)

describe('CrewWakeSection', () => {
  it('lists a cron bound to this crew', async () => {
    H.crons.mockResolvedValue({ jobs: [JOB] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText('gh-autofix-dispatcher')).toBeTruthy()
    expect(screen.getByText('every 15m')).toBeTruthy()
    expect(screen.getAllByTestId('wake-row')).toHaveLength(1)
    expect(screen.queryByText('Uses Global memory')).toBeNull()
  })

  it('rounds a next run to the nearest unit from an hour up and keeps the number', async () => {
    const T0 = Date.UTC(2026, 0, 15, 12)
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(T0)
    onTestFinished(() => vi.useRealTimers())
    const now = T0 / 1000
    H.crons.mockResolvedValue({ jobs: [
      { ...JOB, id: 'j3', name: 'three days', last_run_ts: null, next_run_ts: now + 2 * 86400 + 23 * 3600 },
      { ...JOB, id: 'j4', name: 'one day', last_run_ts: null, next_run_ts: now + 86400 + 5 * 3600 },
    ] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    const row = async (name: string) => (await screen.findByText(name)).closest('[data-testid="wake-row"]')?.textContent
    expect(await row('three days')).toContain('in 3d')
    expect(await row('one day')).toContain('in 1d')
  })

  it('shows a cut-off schedule in the tip on keyboard focus, never in a native title', async () => {
    const schedule = 'At 09:00 AM, Monday through Friday'
    H.crons.mockResolvedValue({ jobs: [{ ...JOB, schedule }] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    const line = await screen.findByText(schedule)
    expect(line.getAttribute('title')).toBe('')
    expect(line.getAttribute('tabindex')).toBe('0')
    fireEvent.focus(line)
    expect(screen.getByRole('tooltip').textContent).toBe(schedule)
    fireEvent.blur(line)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('shows the empty state when nothing is bound to this crew', async () => {
    H.crons.mockResolvedValue({ jobs: [JOB] })
    wrap(<CrewWakeSection crew="kirocrew-research" memberId="kirocrew-research" isDefaultCrew={false} />)
    expect(await screen.findByText(/No schedules run this agent automatically/i)).toBeTruthy()
    expect(screen.queryAllByTestId('wake-row')).toHaveLength(0)
  })

  it('keeps a legacy schedule visible and identifies its Global V1 memory', async () => {
    H.crons.mockResolvedValue({ jobs: [{ ...JOB, member_id: '', agent: 'kirocrew-autofix' }] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText('gh-autofix-dispatcher')).toBeTruthy()
    expect(screen.getByText('Uses Global memory')).toBeTruthy()
  })

  it('keeps legacy sequence attribution without granting private member identity', async () => {
    H.crons.mockResolvedValue({ jobs: [{
      ...JOB, member_id: '', agent: '', agent_sequence: ['ops-triage', 'kirocrew-autofix'],
    }] })
    wrap(<CrewWakeSection crew="ops-triage" memberId="ops-triage" isDefaultCrew={false} />)
    expect(await screen.findByText('gh-autofix-dispatcher')).toBeTruthy()
    expect(screen.getByText('Uses Global memory')).toBeTruthy()
  })

  it('keeps an unnamed legacy schedule on a configured non-reserved default crew', async () => {
    H.crons.mockResolvedValue({ jobs: [{ ...JOB, member_id: '', agent: '' }] })
    wrap(<CrewWakeSection crew="my-assistant" memberId="my-assistant" isDefaultCrew />)
    expect(await screen.findByText('gh-autofix-dispatcher')).toBeTruthy()
    expect(screen.getByText('Uses Global memory')).toBeTruthy()
  })

  it("claims an agent-less cron for the default crew only", async () => {
    H.crons.mockResolvedValue({ jobs: [{ ...JOB, id: 'j2', name: 'start a day', agent: '', member_id: '' }] })
    wrap(<CrewWakeSection crew="default" memberId="default" isDefaultCrew />)
    expect(await screen.findByText('start a day')).toBeTruthy()

    cleanup()
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    await screen.findByText(/No schedules run this agent automatically/i)
    expect(screen.queryAllByTestId('wake-row')).toHaveLength(0)
  })

  it('pauses a running job through the cron API', async () => {
    H.crons.mockResolvedValue({ jobs: [JOB] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByLabelText(/Pause gh-autofix-dispatcher/))
    await waitFor(() => expect(H.toggleCron).toHaveBeenCalledWith('j1', false))
  })

  it('resumes a paused job and reports it as paused', async () => {
    H.crons.mockResolvedValue({ jobs: [{ ...JOB, enabled: false, next_run_ts: null }] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText('paused')).toBeTruthy()
    fireEvent.click(screen.getByLabelText(/Resume gh-autofix-dispatcher/))
    await waitFor(() => expect(H.toggleCron).toHaveBeenCalledWith('j1', true))
  })

  it('runs a job now', async () => {
    H.crons.mockResolvedValue({ jobs: [JOB] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByLabelText(/Run gh-autofix-dispatcher now/))
    await waitFor(() => expect(H.runCron).toHaveBeenCalledWith('j1'))
  })

  it('refuses to run a paused job, matching the Schedule page', async () => {
    H.crons.mockResolvedValue({ jobs: [{ ...JOB, enabled: false, next_run_ts: null }] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    const run = await screen.findByLabelText(/Run gh-autofix-dispatcher now/)
    expect((run as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(run)
    expect(H.runCron).not.toHaveBeenCalled()
  })

  it('sends the reader to the Schedule page, which owns creation and editing', async () => {
    H.crons.mockResolvedValue({ jobs: [JOB] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open Schedule' }))
    expect(H.navigate).toHaveBeenCalledWith('/schedule')
  })

  // A script or command cron opens no session, so it runs as no crew at all and
  // an empty `agent` on it must not be read as "the default crew".
  it('does not let the default crew claim script or command crons', async () => {
    H.crons.mockResolvedValue({ jobs: [
      { ...JOB, id: 's1', name: 'nightly-cleanup', agent: '', command: 'echo hi' },
      { ...JOB, id: 's2', name: 'poller', agent: '', script: '~/.kiro/crew/crons/p.py:run' },
    ] })
    wrap(<CrewWakeSection crew="default" memberId="default" isDefaultCrew />)
    expect(await screen.findByText(/No schedules run this agent automatically/i)).toBeTruthy()
    expect(screen.queryAllByTestId('wake-row')).toHaveLength(0)
  })

  it('surfaces a failed pause instead of swallowing it', async () => {
    H.crons.mockResolvedValue({ jobs: [JOB] })
    H.toggleCron.mockResolvedValue({ error: 'cron store busy, please retry' })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByLabelText(/Pause gh-autofix-dispatcher/))
    expect(await screen.findByRole('alert')).toHaveTextContent(/cron store busy/)
  })

  // `agent_sequence` wins over `agent` at run time, so the crews it names own the
  // job and an empty `agent` on it must not read as "the default crew".
  it('attributes a sequence job through its explicit member identity', async () => {
    const seq = { ...JOB, id: 'q1', name: 'nightly-chain', agent: '', agent_sequence: ['ops-triage', 'kirocrew-autofix'] }
    H.crons.mockResolvedValue({ jobs: [seq] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText('nightly-chain')).toBeTruthy()

    cleanup()
    wrap(<CrewWakeSection crew="default" memberId="default" isDefaultCrew />)
    expect(await screen.findByText(/No schedules run this agent automatically/i)).toBeTruthy()
  })

  // The gateway takes the sequence path only at `len(agents) > 1`, so a
  // one-element sequence resolves through `agent_id` like any other job.
  it('resolves a one-element sequence through the bound agent, not the sequence', async () => {
    const one = { ...JOB, id: 'q2', name: 'single-chain', agent: 'kirocrew-autofix', agent_sequence: ['ops-triage'] }
    H.crons.mockResolvedValue({ jobs: [one] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText('single-chain')).toBeTruthy()

    cleanup()
    wrap(<CrewWakeSection crew="ops-triage" memberId="ops-triage" isDefaultCrew={false} />)
    expect(await screen.findByText(/No schedules run this agent automatically/i)).toBeTruthy()
  })

  it('never lists a script job, even when it carries a stale agent', async () => {
    H.crons.mockResolvedValue({ jobs: [
      { ...JOB, id: 'x1', name: 'stale-script', member_id: '', agent: 'kirocrew-autofix', script: '~/.kiro/crew/crons/p.py:run' },
    ] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText(/No schedules run this agent automatically/i)).toBeTruthy()
  })

  // A crewmate that creates a script or command cron gets `member_id` stamped on
  // it by the server, so the job is that crewmate's and belongs on its profile.
  it('lists a script or command job owned through member_id', async () => {
    H.crons.mockResolvedValue({ jobs: [
      { ...JOB, id: 'm1', name: 'owned-poller', agent: '', member_id: 'kirocrew-autofix', script: '~/.kiro/crew/crons/p.py:run' },
      { ...JOB, id: 'm2', name: 'owned-cleanup', agent: '', member_id: 'kirocrew-autofix', command: 'echo hi' },
      { ...JOB, id: 'm3', name: 'other-poller', agent: '', member_id: 'ops-triage', script: '~/.kiro/crew/crons/p.py:run' },
    ] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText('owned-poller')).toBeTruthy()
    expect(screen.getByText('owned-cleanup')).toBeTruthy()
    expect(screen.queryByText('other-poller')).toBeNull()
  })

  // Absence of an answer and an answer of "none" must not render the same.
  it('says the answer is unknown when the fetch fails, not that nothing wakes it', async () => {
    H.crons.mockRejectedValue(new Error('gateway down'))
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(/Could not load this agent's schedules\. Press Retry to see what wakes it/i)
    expect(screen.queryByText(/No schedules run this agent automatically/i)).toBeNull()
  })

  it('reports a job that is running right now', async () => {
    H.crons.mockResolvedValue({ jobs: [{ ...JOB, is_running: true }] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText('running')).toBeTruthy()
    expect((await screen.findByLabelText(/Run gh-autofix-dispatcher now/) as HTMLButtonElement).disabled).toBe(true)
  })

  it('marks a job whose cron matches no calendar date as never running, off the row field', async () => {
    H.crons.mockResolvedValue({ jobs: [
      { ...JOB, never_runs: true, next_run_ts: null },
      { ...JOB, id: 'j2', name: 'daily', never_runs: false },
      // An older gateway sends no field, which reads as a job that runs.
      { ...JOB, id: 'j3', name: 'old gateway' },
    ] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    const badge = await screen.findByTestId('wake-never-runs-badge')
    expect(badge).toHaveTextContent('Never runs')
    expect(badge).toHaveAttribute('title', expect.stringMatching(/matches no calendar date/))
    expect(screen.getAllByTestId('wake-never-runs-badge')).toHaveLength(1)
    // The reason sits in the row text too, where the next run would read.
    expect(screen.getByTestId('wake-never-runs-note')).toHaveTextContent('No date matches · edit the schedule')
    expect(screen.getAllByText('active')).toHaveLength(2)
    // Pause and run stay available: the job is enabled, only its date is wrong.
    expect((screen.getByLabelText(/Run gh-autofix-dispatcher now/) as HTMLButtonElement).disabled).toBe(false)
  })

  it('a paused job whose cron matches no date still reads as paused', async () => {
    H.crons.mockResolvedValue({ jobs: [{ ...JOB, enabled: false, never_runs: true, next_run_ts: null }] })
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    expect(await screen.findByText('paused')).toBeTruthy()
    expect(screen.queryByTestId('wake-never-runs-badge')).toBeNull()
    expect(screen.queryByTestId('wake-never-runs-note')).toBeNull()
  })

  it('surfaces a thrown pause failure too', async () => {
    H.crons.mockResolvedValue({ jobs: [JOB] })
    H.toggleCron.mockRejectedValue(new Error('network down'))
    wrap(<CrewWakeSection crew="kirocrew-autofix" memberId="kirocrew-autofix" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByLabelText(/Pause gh-autofix-dispatcher/))
    expect(await screen.findByRole('alert')).toHaveTextContent(/network down/)
  })
})

describe('CrewWakeSection — inline schedule creation', () => {
  async function openForm(crew = 'kirocrew-autofix') {
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew={crew} memberId={crew} agentTemplate="shared-template" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    return screen.getByTestId('crew-wake-create')
  }

  it('expands an inline create form pinned to THIS crew', async () => {
    await openForm('kirocrew-autofix')
    // The crew is a rendered fact, not a picker: filing the job on another
    // crew from inside this crew's editor would be the mistake, not a choice.
    const chip = screen.getByTestId('jobform-locked-agent')
    expect(chip.textContent).toBe('kirocrew-autofix')
    expect(screen.queryByRole('combobox', { name: 'Agent' })).toBeNull()
    // The pinned-value hint keeps THIS surface's noun. The crew editor binds
    // every crew through `memberId`, so a hint derived from that binding once
    // called plain agents "members" here — the noun is a host choice, and this
    // host's is "crew".
    expect(screen.getByText("Created from this crew's editor. The job runs as this crew.")).toBeTruthy()
    expect(screen.queryByText(/runs as that member/i)).toBeNull()
    // A long crew name must wrap inside the pane instead of running past its
    // clipped edge at 320px: the chip is width-bounded and breaks anywhere,
    // because identifier-like names have no natural break points.
    expect(chip.className).toContain('max-w-full')
    expect(chip.className).toContain('break-all')
  })

  it('a host with its own noun hands in the pinned hint, and only that host sees it', async () => {
    // The crewmate Profile card's pushed New schedule page says "crewmate"; the
    // editor's sentence names a surface that reader is not on. The sentence is
    // the host's (like `heading` / `blurb` / `emptyLine`), so the editor's own
    // copy is untouched by the override existing.
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(
      <CrewWakeSection
        crew="radar" memberId="radar" agentTemplate="shared-template" ownedOnly initialAdding
        pinnedHint="Created from this bot's profile, so the job runs as this bot."
      />,
    )
    await screen.findByTestId('crew-wake-create')
    expect(screen.getByText("Created from this bot's profile, so the job runs as this bot.")).toBeTruthy()
    expect(screen.queryByText(/this crew's editor/)).toBeNull()
  })

  it('creates the job carrying member identity separately from its template', async () => {
    await openForm('kirocrew-autofix')
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'morning digest' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'summarize open work' } })
    fireEvent.click(screen.getByRole('button', { name: /Create/ }))
    await waitFor(() => expect(H.createCron).toHaveBeenCalledTimes(1))
    const body = H.createCron.mock.calls[0][0]
    expect(body.member_id).toBe('kirocrew-autofix')
    expect(body.agent).toBe('shared-template')
    expect(body.name).toBe('morning digest')
    expect(body.message).toBe('summarize open work')
  })

  it('collapses the form and refreshes the list after a save', async () => {
    await openForm()
    const callsBefore = H.crons.mock.calls.length
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'm' } })
    fireEvent.click(screen.getByRole('button', { name: /Create/ }))
    // The saved job's evidence is the refreshed list, not a lingering form.
    await waitFor(() => expect(screen.queryByTestId('crew-wake-create')).toBeNull())
    expect(H.crons.mock.calls.length).toBeGreaterThan(callsBefore)
  })

  it('the toggle collapses an open form without saving anything', async () => {
    await openForm()
    fireEvent.click(screen.getByTestId('crew-wake-add'))
    expect(screen.queryByTestId('crew-wake-create')).toBeNull()
    expect(H.createCron).not.toHaveBeenCalled()
  })
})

describe('CrewWakeSection — draft accounting and the visible Create', () => {
  it('submits through the always-visible header Create button', async () => {
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'm' } })
    // The header button, not JobForm's own below-the-fold submit.
    fireEvent.click(screen.getByTestId('crew-wake-create-submit'))
    await waitFor(() => expect(H.createCron).toHaveBeenCalledTimes(1))
    expect(H.createCron.mock.calls[0][0].member_id).toBe('oncall')
  })

  it('reports TYPED work, not open-ness — and clears on close and unmount', async () => {
    H.crons.mockResolvedValue({ jobs: [] })
    const onDraftChange = vi.fn()
    const { unmount } = wrap(
      <CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} onDraftChange={onDraftChange} />,
    )
    // Opening the form is not work: whoever opens it to look and backs out
    // must never meet a "what you typed will be lost" confirm.
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    expect(onDraftChange).not.toHaveBeenCalledWith(true)
    // Typing is work; typing it back away un-works it.
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    expect(onDraftChange).toHaveBeenLastCalledWith(true)
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: '' } })
    expect(onDraftChange).toHaveBeenLastCalledWith(false)
    // The toggle collapses a dirty form: the accounting clears with it (a
    // stale true would leave the host's Save disabled with nothing to finish).
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n2' } })
    expect(onDraftChange).toHaveBeenLastCalledWith(true)
    fireEvent.click(screen.getByTestId('crew-wake-add'))
    expect(onDraftChange).toHaveBeenLastCalledWith(false)
    // Unmount (a pane switch) with typed work: same clearing rule.
    fireEvent.click(screen.getByTestId('crew-wake-add'))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n3' } })
    expect(onDraftChange).toHaveBeenLastCalledWith(true)
    unmount()
    expect(onDraftChange).toHaveBeenLastCalledWith(false)
  })

  it('a new job whose sign-in wait is turned off and back on holds no typed work', async () => {
    H.crons.mockResolvedValue({ jobs: [], host_sign_in: true })
    const onDraftChange = vi.fn()
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} onDraftChange={onDraftChange} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    const sw = await screen.findByRole('switch', { name: "Wait for this computer's sign-in" })
    fireEvent.click(sw)
    await waitFor(() => expect(onDraftChange).toHaveBeenLastCalledWith(true))
    fireEvent.click(sw)
    await waitFor(() => expect(onDraftChange).toHaveBeenLastCalledWith(false))
  })

  it('hides the Schedule-page jump while the form is open — it would discard the draft', async () => {
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} />)
    expect(await screen.findByText('Open Schedule')).toBeTruthy()
    fireEvent.click(screen.getByTestId('crew-wake-add'))
    expect(screen.queryByText('Open Schedule')).toBeNull()
  })

  it('names WHICH cancel this is for assistive tech', async () => {
    // The dialog footer's own Cancel (close the whole editor) can be on screen
    // at the same time; two controls announced identically with different
    // blast radii is the trap this name exists to avoid.
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    expect(screen.getByRole('button', { name: 'Cancel new schedule' })).toBeTruthy()
  })
})

describe('CrewWakeSection — a second create works after the first', () => {
  it('re-enables the header Create after a successful save collapses the form', async () => {
    // The form unmounts on save before it can report saving=false; the
    // section must clear the flag itself or the SECOND create in the same
    // pane visit renders a permanently disabled "Saving…" button.
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'first' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'm' } })
    fireEvent.click(screen.getByTestId('crew-wake-create-submit'))
    await waitFor(() => expect(screen.queryByTestId('crew-wake-create')).toBeNull())

    fireEvent.click(screen.getByTestId('crew-wake-add'))
    const again = screen.getByTestId('crew-wake-create-submit')
    expect(again).not.toBeDisabled()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'second' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'm2' } })
    fireEvent.click(again)
    await waitFor(() => expect(H.createCron).toHaveBeenCalledTimes(2))
    expect(H.createCron.mock.calls[1][0].name).toBe('second')
  })
})

describe('CrewWakeSection — chromeless host', () => {
  it('withholds its header row and, after a save, lands focus on the section rather than the body', async () => {
    // The Profile card's pushed New schedule page draws its own title and Back,
    // so the section renders no heading, no New / Cancel toggle and no Open
    // Schedule. That toggle is also where focus went after a save collapsed
    // the form; with it absent the restore must still land somewhere on the
    // page the host drew — the section itself — not fall to document.body.
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="radar" memberId="radar" agentTemplate="shared-template" ownedOnly initialAdding chromeless />)
    await screen.findByTestId('crew-wake-create')
    expect(screen.queryByTestId('crew-wake-add')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Open Schedule' })).toBeNull()
    const section = screen.getByTestId('crew-wake-section')
    expect(section).toHaveAttribute('data-chromeless', 'true')
    expect(section).toHaveAttribute('tabindex', '-1')
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'm' } })
    fireEvent.click(screen.getByTestId('crew-wake-create-submit'))
    await waitFor(() => expect(screen.queryByTestId('crew-wake-create')).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(section))
  })

  it('with its own header, the collapse-after-save still returns focus to the toggle', async () => {
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'm' } })
    fireEvent.click(screen.getByTestId('crew-wake-create-submit'))
    await waitFor(() => expect(screen.queryByTestId('crew-wake-create')).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('crew-wake-add')))
    expect(screen.getByTestId('crew-wake-section')).not.toHaveAttribute('tabindex')
  })
})

describe('CrewWakeSection — a discard cannot outrun an in-flight create', () => {
  it('locks the cancel toggle while the create request is in flight', async () => {
    // Cancelling mid-flight unmounts the form but does NOT cancel the POST:
    // the schedule the user watched being "discarded" would persist. The
    // toggle stays locked until the request settles, then the collapse path
    // takes over.
    let resolveCreate!: (v: unknown) => void
    H.createCron.mockReturnValue(new Promise(res => { resolveCreate = res }))
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'm' } })
    fireEvent.click(screen.getByTestId('crew-wake-create-submit'))
    const toggle = screen.getByTestId('crew-wake-add')
    await waitFor(() => expect(toggle).toBeDisabled())
    // Clicking the locked toggle destroys nothing.
    fireEvent.click(toggle)
    expect(screen.getByTestId('crew-wake-create')).toBeTruthy()
    resolveCreate({})
    await waitFor(() => expect(screen.queryByTestId('crew-wake-create')).toBeNull())
    expect(screen.getByTestId('crew-wake-add')).not.toBeDisabled()
  })

  it('reports the in-flight state up so the host can lock its discard paths', async () => {
    let resolveCreate!: (v: unknown) => void
    H.createCron.mockReturnValue(new Promise(res => { resolveCreate = res }))
    H.crons.mockResolvedValue({ jobs: [] })
    const onSavingChange = vi.fn()
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} onSavingChange={onSavingChange} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'm' } })
    fireEvent.click(screen.getByTestId('crew-wake-create-submit'))
    await waitFor(() => expect(onSavingChange).toHaveBeenLastCalledWith(true))
    resolveCreate({})
    await waitFor(() => expect(onSavingChange).toHaveBeenLastCalledWith(false))
  })
})

describe('CrewWakeSection — the header survives a 216px pane', () => {
  it('both actions keep their full names when the text collapses to icon-only', async () => {
    // Below `md` the visible words hide (the pane runs as narrow as ~216px
    // and two intrinsic-width buttons overflow its clipped header), so the
    // full name must ride aria-label — otherwise the collapse would rename
    // both controls to nothing. The class pins the collapse mechanism; the
    // role queries pin that the names survive it.
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} />)
    const add = await screen.findByRole('button', { name: 'New schedule' })
    const open = screen.getByRole('button', { name: 'Open Schedule' })
    for (const btn of [add, open]) {
      const label = btn.querySelector('span.hidden.md\\:inline')
      expect(label, 'visible text must collapse below md').toBeTruthy()
    }
    fireEvent.click(add)
    expect(screen.getByRole('button', { name: 'Cancel new schedule' })).toBeTruthy()
  })

  it('a failed submit scrolls the below-the-fold error notice into view', async () => {
    // Create lives in the card header while the notice renders at the form's
    // BOTTOM — on a pane shorter than the form, a validation failure would
    // otherwise happen entirely off-screen and read as a dead button.
    const scrolled = vi.fn()
    Element.prototype.scrollIntoView = scrolled
    H.crons.mockResolvedValue({ jobs: [] })
    wrap(<CrewWakeSection crew="oncall" memberId="oncall" isDefaultCrew={false} />)
    fireEvent.click(await screen.findByTestId('crew-wake-add'))
    fireEvent.click(screen.getByTestId('crew-wake-create-submit'))
    expect(await screen.findByText('Name is required')).toBeTruthy()
    expect(scrolled).toHaveBeenCalled()
    // A REPEATED identical failure scrolls again: the user may have scrolled
    // back up, and batching must not swallow the second signal.
    scrolled.mockClear()
    fireEvent.click(screen.getByTestId('crew-wake-create-submit'))
    await waitFor(() => expect(scrolled).toHaveBeenCalled())
  })
})
