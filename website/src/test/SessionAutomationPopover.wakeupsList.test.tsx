import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SessionAutomationPopover from '../components/SessionAutomationPopover'
import { api } from '../api/client'
import type { ChatSchedule } from '../api/client/monitors'
import type { AutomationRecord, LegacyGoalLoop } from '../monitoring/automation'

vi.mock('../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../api/client')>(),
  api: {
    monitorForSlot: vi.fn(),
    monitorCreate: vi.fn(),
    monitorUpdate: vi.fn(),
    monitorStop: vi.fn(),
    monitorClear: vi.fn(),
    monitorRestart: vi.fn(),
    chatSchedules: vi.fn(),
    chatScheduleSetActive: vi.fn(),
    chatScheduleRun: vi.fn(),
    chatScheduleRemove: vi.fn(),
    autonudgeSetActive: vi.fn(),
    autonudgeClear: vi.fn(),
    autonudgeFire: vi.fn(),
  },
}))

const guideState = vi.hoisted(() => ({ view: null as unknown }))
vi.mock('../guide/GuideContext', async importOriginal => ({
  ...await importOriginal<typeof import('../guide/GuideContext')>(),
  useGuide: () => (guideState.view ? { view: guideState.view } : null),
}))

const NOW = new Date('2026-12-29T12:00:00Z')

const loop: LegacyGoalLoop = {
  kind: 'legacy_goal_loop', id: 'loop-1', slotKey: 'chat-1', message: 'Finish the release notes\nthen open the PR',
  idleSecs: 60, maxCycles: 24, cycleCount: 3, active: true, lastFireAt: 0,
  nextDueAt: NOW.getTime() / 1000 + 42, stoppedReason: '', monitorOutcome: '', monitorKind: '',
}

function watchRecord(target: string): AutomationRecord {
  return {
    kind: 'structured_monitor', id: 'mon-1', slotKey: 'chat-1', active: true, actionable: true, version: 1,
    monitorKind: 'github_pull_request', objective: 'review_ready', target,
    cadenceSecs: 300, nextProbeAt: 0, wakeInstructions: '',
    budgets: { maxRuntimeSecs: 3600, maxAgentTurns: 4, maxTokens: 1000, maxProviderErrors: 3 },
    latest: { classification: '', reasonCode: '', observedAt: 0, decision: '' },
    usage: { probes: 0, wakes: 0, agentTurns: 0, inputTokens: 0, outputTokens: 0, providerErrors: 0, tokenUsageKnown: true },
    action: { wakeInFlight: false, wakeDelivery: '' }, terminal: null,
  } as AutomationRecord
}

/** The slot read's wire row of a running watch on *target*. */
function monitorWire(target: string): unknown {
  return {
    id: 'mon-1', slot_key: 'chat-1', active: true, message: '', idle_secs: 300, max_cycles: 0,
    cycle_count: 0, last_fire_ts: 0, next_due_ts: 0, stopped_reason: '',
    monitor: {
      version: 1, kind: 'github_pull_request', objective: 'review_ready', target, cadence_secs: 300,
      next_probe_at: 0, wake_instructions: '', actionable: true,
      budgets: { max_runtime_secs: 3600, max_agent_turns: 4, max_tokens: 1000, max_provider_errors: 3 },
      latest: {}, usage: {}, action: {}, outcome: null,
    },
  }
}

function schedule(over: Partial<ChatSchedule> = {}): ChatSchedule {
  return {
    id: 'sch-1', kind: 'once', text: 'Check that the deploy finished', at_ts: NOW.getTime() / 1000 + 3600,
    every_secs: null, cron_expr: null, next_ts: NOW.getTime() / 1000 + 3600, active: true,
    paused_by_user: false, running: false, last_run_ts: null, failed: false, pending: false, ...over,
  }
}

function renderPopover(
  automation: AutomationRecord | null,
  schedules: ChatSchedule[] | Error,
  onChange = vi.fn(),
  sessionMode = '',
) {
  if (schedules instanceof Error) vi.mocked(api.chatSchedules).mockRejectedValue(schedules)
  else vi.mocked(api.chatSchedules).mockResolvedValue({ enabled: true, schedules })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const view = render(
    <QueryClientProvider client={client}>
      <SessionAutomationPopover
        slotKey="chat-1"
        automation={automation}
        open
        onOpenChange={vi.fn()}
        onChange={onChange}
        creationReady
        sessionMode={sessionMode}
      />
    </QueryClientProvider>,
  )
  return { ...view, onChange }
}

const rows = () => screen.getAllByTestId('wakeup-row')
const rowOf = (kind: string) => rows().find(row => row.dataset.kind === kind)!

function openMenu(trigger: HTMLElement) {
  act(() => {
    fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
  })
}

/** Pick *name* from a row's More menu. */
function pickFromMore(row: HTMLElement, name: string) {
  openMenu(within(row).getByRole('button', { name: /^More actions for/ }))
  fireEvent.click(screen.getByRole('menuitem', { name }))
}

describe('SessionAutomationPopover wake-up list', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    guideState.view = null
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(NOW)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('keeps today\'s editor for a chat with only its goal loop', async () => {
    renderPopover(loop, [])
    await waitFor(() => expect(api.chatSchedules).toHaveBeenCalledWith('chat-1'))
    expect(screen.getByRole('textbox', { name: 'Goal description' })).toBeInTheDocument()
    expect(screen.queryByTestId('wakeups-list')).not.toBeInTheDocument()
    expect(screen.queryByTestId('wakeups-read-failed')).not.toBeInTheDocument()
    // A chat holds one loop, so there is nothing to add beside it.
    expect(screen.queryByRole('button', { name: 'Add a wake-up' })).not.toBeInTheDocument()
  })

  it('lists the loop and every schedule from the reads, and counts them on the chip', async () => {
    renderPopover(loop, [schedule(), schedule({ id: 'sch-2', kind: 'repeat', text: 'Summarize the day', at_ts: null })])
    await waitFor(() => expect(rows()).toHaveLength(3))
    expect(screen.getByRole('heading', { name: '3 wake-ups in this chat' })).toBeInTheDocument()
    expect(screen.getByTestId('wakeups-count')).toHaveTextContent(/^3 wake-ups$/)
    expect(rowOf('goal_loop')).toHaveTextContent('Finish the release notes')
    expect(rowOf('goal_loop')).toHaveTextContent('Goal loop')
    expect(rows()[1]).toHaveTextContent('One time')
    expect(rows()[2]).toHaveTextContent('Repeats')
    expect(screen.queryByRole('button', { name: 'Add a wake-up' })).not.toBeInTheDocument()
  })

  it('pauses, runs and removes only the chosen schedule', async () => {
    vi.mocked(api.chatScheduleSetActive).mockResolvedValue({ ok: true, schedule: null })
    vi.mocked(api.chatScheduleRun).mockResolvedValue({ ok: true })
    vi.mocked(api.chatScheduleRemove).mockResolvedValue({ ok: true })
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    const row = rowOf('schedule')

    pickFromMore(row, 'Pause')
    await waitFor(() => expect(api.chatScheduleSetActive).toHaveBeenCalledWith('chat-1', 'sch-1', false))
    // Run now is a worded button beside More: one action and More per row.
    expect(within(row).getAllByRole('button').map(b => b.textContent?.trim() || b.getAttribute('aria-label'))).toEqual([
      'Run now', expect.stringMatching(/^More actions for/),
    ])
    fireEvent.click(within(row).getByRole('button', { name: 'Run now' }))
    await waitFor(() => expect(api.chatScheduleRun).toHaveBeenCalledWith('chat-1', 'sch-1'))
    expect(api.autonudgeSetActive).not.toHaveBeenCalled()

    openMenu(within(row).getByRole('button', { name: /^More actions for/ }))
    // A schedule's text and time cannot be edited from here.
    expect(screen.queryByRole('menuitem', { name: 'Edit' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Stop and remove' }))
    const dialog = await screen.findByRole('dialog', { name: 'Stop and remove this wake-up?' })
    expect(dialog).toHaveTextContent('Check that the deploy finished')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop and remove' }))
    await waitFor(() => expect(api.chatScheduleRemove).toHaveBeenCalledWith('chat-1', 'sch-1'))
    expect(api.autonudgeClear).not.toHaveBeenCalled()
  })

  it('pauses the loop row through the loop route', async () => {
    vi.mocked(api.autonudgeSetActive).mockResolvedValue({ loop: { id: 'loop-1', slot_key: 'chat-1', active: false } })
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    pickFromMore(rowOf('goal_loop'), 'Pause')
    await waitFor(() => expect(api.autonudgeSetActive).toHaveBeenCalledWith('loop-1', false))
    expect(api.chatScheduleSetActive).not.toHaveBeenCalled()
  })

  it('opens the loop in today\'s editor and goes back to the list', async () => {
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    fireEvent.click(screen.getByRole('button', { name: /^Open Finish the release notes/ }))
    expect(screen.getByRole('textbox', { name: 'Goal description' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'All wake-ups' }))
    expect(screen.getByTestId('wakeups-list')).toBeInTheDocument()
  })

  it('offers both kinds under Add a wake-up when only schedules are set', async () => {
    renderPopover(null, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(1))
    openMenu(screen.getByRole('button', { name: 'Add a wake-up' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Goal loop' }))
    expect(screen.getByRole('textbox', { name: 'Goal description' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'All wake-ups' })).toBeInTheDocument()
  })

  it('shows a paused schedule with Resume and a failed one in the error box', async () => {
    renderPopover(loop, [
      schedule({ active: false, paused_by_user: true }),
      schedule({ id: 'sch-2', text: 'Ping the reviewer', failed: true }),
    ])
    await waitFor(() => expect(rows()).toHaveLength(3))
    const [, paused, failed] = rows()
    expect(paused).toHaveTextContent('paused by you')
    expect(within(paused).getByRole('button', { name: 'Resume' })).toBeInTheDocument()
    expect(within(paused).queryByRole('button', { name: 'Run now' })).not.toBeInTheDocument()
    expect(within(failed).getByTestId('wakeup-row-failed')).toHaveTextContent('did not run last time')
  })

  it('acts on a pull request watch row through the monitor routes, with no Run now', async () => {
    const watch = {
      kind: 'structured_monitor', id: 'mon-1', slotKey: 'chat-1', active: true, actionable: true, version: 1,
      monitorKind: 'github_pull_request', objective: 'review_ready', target: 'https://github.com/o/r/pull/7',
      cadenceSecs: 300, nextProbeAt: 0, wakeInstructions: '',
      budgets: { maxRuntimeSecs: 3600, maxAgentTurns: 4, maxTokens: 1000, maxProviderErrors: 3 },
      latest: { classification: '', reasonCode: '', observedAt: 0, decision: '' },
      usage: { probes: 0, wakes: 0, agentTurns: 0, inputTokens: 0, outputTokens: 0, providerErrors: 0, tokenUsageKnown: true },
      action: { wakeInFlight: false, wakeDelivery: '' }, terminal: null,
    } as AutomationRecord
    vi.mocked(api.monitorStop).mockResolvedValue({ ok: true, monitor: null })
    vi.mocked(api.monitorClear).mockResolvedValue({ ok: true, monitor: null })
    vi.mocked(api.monitorForSlot).mockResolvedValue({ enabled: true, monitor: null })
    renderPopover(watch, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    const row = rowOf('pull_request_watch')
    expect(within(row).queryByRole('button', { name: 'Run now' })).not.toBeInTheDocument()
    pickFromMore(row, 'Pause')
    await waitFor(() => expect(api.monitorStop).toHaveBeenCalledWith('mon-1'))

    openMenu(within(rowOf('pull_request_watch')).getByRole('button', { name: /^More actions for/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Stop and remove' }))
    const dialog = await screen.findByRole('dialog', { name: 'Stop and remove this wake-up?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop and remove' }))
    // The slot no longer reads a watch: nothing is left to clear.
    await waitFor(() => expect(api.monitorForSlot).toHaveBeenCalledWith('chat-1'))
    expect(api.monitorClear).not.toHaveBeenCalled()
    expect(api.chatScheduleRemove).not.toHaveBeenCalled()
  })

  it('does not remove a watch that moved to another pull request after the dialog opened', async () => {
    const watch = watchRecord('https://github.com/o/r/pull/7')
    vi.mocked(api.monitorForSlot).mockResolvedValue({
      enabled: true,
      monitor: monitorWire('https://github.com/o/r/pull/8'),
    })
    renderPopover(watch, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    pickFromMore(rowOf('pull_request_watch'), 'Stop and remove')
    const dialog = await screen.findByRole('dialog', { name: 'Stop and remove this wake-up?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop and remove' }))
    expect(await within(rowOf('pull_request_watch')).findByTestId('wakeup-row-error')).toHaveTextContent('moved to another pull request')
    expect(api.monitorStop).not.toHaveBeenCalled()
    expect(api.monitorClear).not.toHaveBeenCalled()
  })

  it('lets a crew chat stop its schedules while its loop writes stay off', async () => {
    vi.mocked(api.chatScheduleRemove).mockResolvedValue({ ok: true })
    renderPopover(loop, [schedule()], vi.fn(), 'crew')
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(within(rowOf('goal_loop')).getByRole('button', { name: 'Run now' })).toBeDisabled()
    expect(within(rowOf('schedule')).getByRole('button', { name: 'Run now' })).toBeEnabled()
    pickFromMore(rowOf('schedule'), 'Stop and remove')
    const dialog = await screen.findByRole('dialog', { name: 'Stop and remove this wake-up?' })
    // Nothing of it is on its way, so the dialog does not warn of one.
    expect(within(dialog).queryByTestId('wakeup-on-its-way')).not.toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop and remove' }))
    await waitFor(() => expect(api.chatScheduleRemove).toHaveBeenCalledWith('chat-1', 'sch-1'))
  })

  it('says in today\'s editor when the schedules could not be read, with Retry', async () => {
    renderPopover(loop, new Error('HTTP 500'))
    // The read is tried twice (retry: 1) before it counts as failed.
    const notice = await screen.findByTestId('wakeups-read-failed', {}, { timeout: 5000 })
    expect(notice).toHaveTextContent("Couldn't load this chat's latest wake-ups.")
    // Beside an editable goal it offers no hand-off, which would leave the edit behind.
    expect(within(notice).queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Goal description' })).toBeInTheDocument()
    vi.mocked(api.chatSchedules).mockResolvedValue({ enabled: true, schedules: [schedule()] })
    fireEvent.click(within(screen.getByTestId('wakeups-read-failed')).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(api.chatSchedules).toHaveBeenCalledTimes(3))
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(screen.queryByTestId('wakeups-read-failed')).not.toBeInTheDocument()
  })

  it('names a held goal loop\'s hold under its row, and resumes a changed record in the editor', async () => {
    renderPopover({ ...loop, active: false, stoppedReason: 'unverified_row' }, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(within(rowOf('goal_loop')).getByTestId('wakeup-row-note')).toHaveTextContent('changed outside the gateway')
    fireEvent.click(within(rowOf('goal_loop')).getByRole('button', { name: 'Resume' }))
    expect(screen.getByRole('textbox', { name: 'Goal description' })).toBeInTheDocument()
    expect(api.autonudgeSetActive).not.toHaveBeenCalled()
  })

  it('words a refused press in place, on its row', async () => {
    vi.mocked(api.chatScheduleRun).mockRejectedValue(new Error('HTTP 503'))
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    fireEvent.click(within(rowOf('schedule')).getByRole('button', { name: 'Run now' }))
    expect(await within(rowOf('schedule')).findByTestId('wakeup-row-error')).toHaveTextContent('That did not work. Try again.')
    expect(within(rowOf('goal_loop')).queryByTestId('wakeup-row-error')).not.toBeInTheDocument()
  })

  it('warns in the removal dialog only of a wake-up really on its way', async () => {
    renderPopover(loop, [schedule({ pending: true }), schedule({ id: 'sch-2', kind: 'quiet', text: 'Quiet', every_secs: 600, pending: true })])
    await waitFor(() => expect(rows()).toHaveLength(3))
    pickFromMore(rows()[1], 'Stop and remove')
    let dialog = await screen.findByRole('dialog', { name: 'Stop and remove this wake-up?' })
    expect(within(dialog).getByTestId('wakeup-on-its-way')).toHaveTextContent('already on its way')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    // A quiet-time schedule's sent wake-up goes with it.
    pickFromMore(rows()[2], 'Stop and remove')
    dialog = await screen.findByRole('dialog', { name: 'Stop and remove this wake-up?' })
    expect(within(dialog).queryByTestId('wakeup-on-its-way')).not.toBeInTheDocument()
  })

  it('refuses a watch removal while the store still loads', async () => {
    vi.mocked(api.monitorForSlot).mockResolvedValue({ enabled: true, monitor: null, starting: true })
    renderPopover(watchRecord('https://github.com/o/r/pull/7'), [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    pickFromMore(rowOf('pull_request_watch'), 'Stop and remove')
    const dialog = await screen.findByRole('dialog', { name: 'Stop and remove this wake-up?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop and remove' }))
    expect(await within(rowOf('pull_request_watch')).findByTestId('wakeup-row-error')).toHaveTextContent('Try again')
    expect(api.monitorStop).not.toHaveBeenCalled()
    expect(api.monitorClear).not.toHaveBeenCalled()
  })

  it('shows no countdown for a goal loop waiting on a person', async () => {
    renderPopover({ ...loop, waitingOnPerson: true }, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(rowOf('goal_loop')).not.toHaveTextContent('Next cycle')
    expect(within(rowOf('goal_loop')).getByTestId('wakeup-row-note')).toHaveTextContent('Waiting on you')
  })

  it('titles the chip with what its number counts', async () => {
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(screen.getByTestId('wakeups-count').closest('button')).toHaveAttribute('title', '2 wake-ups in this chat')
  })

  it('says on the chip that its number counts wake-ups, for one and for many', async () => {
    const { unmount } = renderPopover(null, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(screen.getByTestId('wakeups-count')).toHaveTextContent(/^1 wake-up$/)
    unmount()
    renderPopover(null, [schedule(), schedule({ id: 'sch-2' })])
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(screen.getByTestId('wakeups-count')).toHaveTextContent(/^2 wake-ups$/)
  })

  it('opens on the editor for a running guide to Pause, and lets All wake-ups reach the list', async () => {
    guideState.view = { guide: { status: 'active' }, step: { target: { kind: 'none' }, requires: ['goal_loop_running'] } }
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(screen.getByRole('button', { name: 'All wake-ups' })).toBeInTheDocument())
    expect(screen.getByRole('textbox', { name: 'Goal description' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'All wake-ups' }))
    expect(screen.getByTestId('wakeups-list')).toBeInTheDocument()
  })

  it('keeps the editor on the guide step that points at Pause itself', async () => {
    guideState.view = { guide: { status: 'active' }, step: { target: { kind: 'location', id: 'composer.automation.pause' } } }
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(screen.getByRole('button', { name: 'All wake-ups' })).toBeInTheDocument())
    expect(screen.queryByTestId('wakeups-list')).not.toBeInTheDocument()
  })

  it('keeps the list for a guide that is only offered', async () => {
    guideState.view = { guide: { status: 'offered' }, step: { target: { kind: 'none' }, requires: ['goal_loop_running'] } }
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
  })
  describe('text a row cuts', () => {
    const LONG = 'Read every open review comment on the release branch, answer each one, and push the fixes'
    beforeEach(() => {
      // jsdom lays nothing out: a long name inside its two-line clamp reads as cut.
      const clamped = (el: HTMLElement) => el.dataset.testid === 'wakeup-row-name' && el.classList.contains('line-clamp-2')
        && (el.textContent ?? '').length > 60
      Object.defineProperty(HTMLElement.prototype, 'scrollHeight', { configurable: true, get(this: HTMLElement) { return clamped(this) ? 60 : 0 } })
      Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get(this: HTMLElement) { return clamped(this) ? 30 : 0 } })
    })
    afterEach(() => {
      // The real getters live on Element.prototype; dropping these overrides brings them back.
      Reflect.deleteProperty(HTMLElement.prototype, 'scrollHeight')
      Reflect.deleteProperty(HTMLElement.prototype, 'clientHeight')
    })

    it('opens a cut schedule name in place and folds it again, by press and by key', async () => {
      renderPopover(null, [schedule({ text: LONG }), schedule({ id: 'sch-2', text: 'Ping the reviewer' })])
      await waitFor(() => expect(rows()).toHaveLength(2))
      const fold = within(rows()[0]).getByTestId('wakeup-row-fold')
      expect(fold).toHaveRole('button')
      expect(fold).toHaveAccessibleName(new RegExp(LONG))
      expect(fold).toHaveAttribute('aria-expanded', 'false')
      expect(within(rows()[0]).getByTestId('wakeup-row-name')).toHaveClass('line-clamp-2')
      fireEvent.click(fold)
      expect(fold).toHaveAttribute('aria-expanded', 'true')
      expect(within(rows()[0]).getByTestId('wakeup-row-name')).not.toHaveClass('line-clamp-2')
      fireEvent.keyDown(fold, { key: 'Enter' })
      expect(fold).toHaveAttribute('aria-expanded', 'false')
      expect(within(rows()[0]).getByTestId('wakeup-row-name')).toHaveClass('line-clamp-2')
      // A name that fits has nothing to press.
      expect(within(rows()[1]).queryByTestId('wakeup-row-fold')).not.toBeInTheDocument()
    })

    it('keeps opening the goal loop in its editor, and wraps every status line', async () => {
      renderPopover({ ...loop, message: LONG }, [schedule()])
      await waitFor(() => expect(rows()).toHaveLength(2))
      expect(within(rowOf('goal_loop')).queryByTestId('wakeup-row-fold')).not.toBeInTheDocument()
      for (const detail of screen.getAllByTestId('wakeup-row-detail')) {
        expect(detail).not.toHaveClass('truncate')
        expect(detail).toHaveClass('break-words')
      }
      fireEvent.click(screen.getByRole('button', { name: /^Open Read every open review comment/ }))
      expect(screen.getByRole('textbox', { name: 'Goal description' })).toBeInTheDocument()
    })
  })

  it('says under Pull request watch in the Add menu what it does', async () => {
    renderPopover(null, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(1))
    openMenu(screen.getByRole('button', { name: 'Add a wake-up' }))
    expect(screen.getByRole('menuitem', { name: 'Pull request watch' })).toHaveAccessibleDescription(
      "Wakes the agent when a pull request's checks or reviews change.",
    )
  })
})
