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

const NOW = new Date('2026-12-29T12:00:00Z')

const loop: LegacyGoalLoop = {
  kind: 'legacy_goal_loop', id: 'loop-1', slotKey: 'chat-1', message: 'Finish the release notes\nthen open the PR',
  idleSecs: 60, maxCycles: 24, cycleCount: 3, active: true, lastFireAt: 0,
  nextDueAt: NOW.getTime() / 1000 + 42, stoppedReason: '', monitorOutcome: '', monitorKind: '',
}

function schedule(over: Partial<ChatSchedule> = {}): ChatSchedule {
  return {
    id: 'sch-1', kind: 'once', text: 'Check that the deploy finished', at_ts: NOW.getTime() / 1000 + 3600,
    every_secs: null, cron_expr: null, next_ts: NOW.getTime() / 1000 + 3600, active: true,
    paused_by_user: false, running: false, last_run_ts: null, failed: false, ...over,
  }
}

function renderPopover(automation: AutomationRecord | null, schedules: ChatSchedule[], onChange = vi.fn()) {
  vi.mocked(api.chatSchedules).mockResolvedValue({ enabled: true, schedules })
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

describe('SessionAutomationPopover wake-up list', () => {
  beforeEach(() => {
    vi.resetAllMocks()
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
    // A chat holds one loop, so there is nothing to add beside it.
    expect(screen.queryByRole('button', { name: 'Add a wake-up' })).not.toBeInTheDocument()
  })

  it('lists the loop and every schedule from the reads, and counts them on the chip', async () => {
    renderPopover(loop, [schedule(), schedule({ id: 'sch-2', kind: 'repeat', text: 'Summarize the day', at_ts: null })])
    await waitFor(() => expect(rows()).toHaveLength(3))
    expect(screen.getByRole('heading', { name: '3 wake-ups in this chat' })).toBeInTheDocument()
    expect(screen.getByTestId('wakeups-count')).toHaveTextContent('3')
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

    fireEvent.click(within(row).getByRole('button', { name: 'Pause' }))
    await waitFor(() => expect(api.chatScheduleSetActive).toHaveBeenCalledWith('chat-1', 'sch-1', false))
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
    fireEvent.click(within(rowOf('goal_loop')).getByRole('button', { name: 'Pause' }))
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
    vi.mocked(api.monitorForSlot).mockResolvedValue({ enabled: true, monitor: { id: 'mon-1' } })
    renderPopover(watch, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    const row = rowOf('pull_request_watch')
    expect(within(row).queryByRole('button', { name: 'Run now' })).not.toBeInTheDocument()
    fireEvent.click(within(row).getByRole('button', { name: 'Pause' }))
    await waitFor(() => expect(api.monitorStop).toHaveBeenCalledWith('mon-1'))

    openMenu(within(rowOf('pull_request_watch')).getByRole('button', { name: /^More actions for/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Stop and remove' }))
    const dialog = await screen.findByRole('dialog', { name: 'Stop and remove this wake-up?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop and remove' }))
    await waitFor(() => expect(api.monitorClear).toHaveBeenCalledWith('mon-1'))
    expect(api.chatScheduleRemove).not.toHaveBeenCalled()
  })

  it('words a refused press in place, on its row', async () => {
    vi.mocked(api.chatScheduleRun).mockRejectedValue(new Error('HTTP 503'))
    renderPopover(loop, [schedule()])
    await waitFor(() => expect(rows()).toHaveLength(2))
    fireEvent.click(within(rowOf('schedule')).getByRole('button', { name: 'Run now' }))
    expect(await within(rowOf('schedule')).findByTestId('wakeup-row-error')).toHaveTextContent('That did not work. Try again.')
    expect(within(rowOf('goal_loop')).queryByTestId('wakeup-row-error')).not.toBeInTheDocument()
  })
})
