import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SessionAutomationPopover from '../components/SessionAutomationPopover'
import { normalizeAutomationRecord, type StructuredMonitor } from '../monitoring/automation'
import { api } from '../api/client'
import { fmtDateTimeNumeric } from '../i18n/format'
import { structuredMonitorLoop } from './monitorFixtures'

vi.mock('../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../api/client')>(),
  api: {
    monitorForSlot: vi.fn(),
    monitorCreate: vi.fn(),
    monitorUpdate: vi.fn(),
    monitorStop: vi.fn(),
    monitorClear: vi.fn(),
    monitorRestart: vi.fn(),
  },
}))

const PR_B = 'https://github.com/owner/repo/pull/102'
const PR_C = 'https://github.com/owner/repo/pull/103'
const PR_D = 'https://github.com/owner/repo/pull/104'
const MERGED_AT = 1_800_000_120
const UNREADABLE_AT = 1_800_000_240
const RESTART_SENTENCE = 'Restart does not watch the other pull requests listed above.'
const EXITS = 'Restart watches the same pull request again. Clear stopped monitor removes this monitor for good and lets this session watch something else.'

const entry = (state: string, at: number, wakeClaimed: boolean) => ({
  state, at, read_errors: 0, wake_claimed: wakeClaimed,
})

const stoppedPatch = {
  active: false,
  outcome: 'success',
  stopped_reason: 'merged',
  stopped_at: 1_800_000_600,
  next_probe_at: 0,
}

function served(patch: Record<string, unknown>): StructuredMonitor {
  const record = normalizeAutomationRecord(structuredMonitorLoop(patch))
  expect(record?.kind).toBe('structured_monitor')
  return record as StructuredMonitor
}

function renderPopover(monitor: StructuredMonitor) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <SessionAutomationPopover
        slotKey="chat-1"
        automation={monitor}
        open
        onOpenChange={vi.fn()}
        onChange={vi.fn()}
        creationReady
      />
    </QueryClientProvider>,
  )
}

function extraRow(target: string): HTMLElement {
  const row = screen.getByText(target).closest('li')
  expect(row).not.toBeNull()
  return row as HTMLElement
}

describe('SessionAutomationPopover: a watch\'s extra pull requests', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.monitorForSlot as ReturnType<typeof vi.fn>).mockResolvedValue({
      enabled: true, monitor: null, max_runtime_ceiling_secs: 2_592_000,
    })
  })

  it('lists an active watch\'s extras in order with their state and end time', () => {
    renderPopover(served({
      also_wake_on: [PR_B, PR_C, PR_D],
      also_wake_state: {
        [PR_B]: entry('open', 0, false),
        [PR_C]: entry('merged', MERGED_AT, true),
        [PR_D]: entry('unreadable', UNREADABLE_AT, false),
      },
    }))

    const list = screen.getByTestId('monitor-also-wake')
    expect(within(list).getByText('Also wakes on')).toBeInTheDocument()
    expect(within(list).getAllByRole('listitem').map(item => item.querySelector('[translate="no"]')?.textContent))
      .toEqual([PR_B, PR_C, PR_D])
    expect(within(extraRow(PR_B)).getByText('Waiting')).toBeInTheDocument()
    expect(within(extraRow(PR_C)).getByText('Merged')).toBeInTheDocument()
    expect(within(extraRow(PR_C)).getByText(fmtDateTimeNumeric(MERGED_AT))).toBeInTheDocument()
    expect(within(extraRow(PR_D)).getByText('Can\'t be read')).toBeInTheDocument()
    expect(within(extraRow(PR_D)).getByText(fmtDateTimeNumeric(UNREADABLE_AT))).toBeInTheDocument()
    expect(within(extraRow(PR_D)).getByRole('status')).toBe(within(extraRow(PR_D)).getByTestId('monitor-also-wake-unreadable'))
    expect(within(extraRow(PR_D)).getByRole('status')).toHaveTextContent('Can\'t be read')
    expect(within(extraRow(PR_B)).queryByRole('status')).toBeNull()
    expect(within(extraRow(PR_C)).queryByRole('status')).toBeNull()
    expect(screen.queryByText('Not delivered')).toBeNull()
    expect(screen.queryByText(RESTART_SENTENCE)).toBeNull()
    expect(within(list).queryByRole('button')).toBeNull()
    expect(within(list).queryByRole('link')).toBeNull()
  })

  it('words a stopped watch\'s extras and says Restart does not watch them', () => {
    renderPopover(served({
      ...stoppedPatch,
      also_wake_on: [PR_B, PR_C, PR_D],
      also_wake_state: {
        [PR_B]: entry('merged', MERGED_AT, false),
        [PR_C]: entry('open', 0, false),
        [PR_D]: entry('closed', UNREADABLE_AT, true),
      },
    }))

    expect(within(extraRow(PR_B)).getByText('Merged')).toBeInTheDocument()
    expect(within(extraRow(PR_B)).getByText(fmtDateTimeNumeric(MERGED_AT))).toBeInTheDocument()
    expect(within(extraRow(PR_B)).getByText('Not delivered')).toBeInTheDocument()
    expect(within(extraRow(PR_C)).getByText('Stopped with the watch')).toBeInTheDocument()
    expect(within(extraRow(PR_D)).getByText('Closed')).toBeInTheDocument()
    expect(within(extraRow(PR_D)).queryByText('Not delivered')).toBeNull()

    const exits = screen.getByTestId('monitor-terminal-exits')
    expect(exits).toHaveTextContent(EXITS)
    const sentence = screen.getByText(RESTART_SENTENCE)
    expect(exits.contains(sentence)).toBe(false)
    expect(exits.nextElementSibling).toBe(sentence)
    expect(screen.getByRole('button', { name: 'Restart monitor' })).toBeEnabled()
  })

  it('hides the restart sentence while Clear is being confirmed', () => {
    renderPopover(served({
      ...stoppedPatch,
      also_wake_on: [PR_B],
      also_wake_state: { [PR_B]: entry('open', 0, false) },
    }))
    expect(screen.getByText(RESTART_SENTENCE)).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('monitor-clear'))

    expect(screen.getByTestId('monitor-terminal-exits')).toHaveTextContent('Remove this monitor for good?')
    expect(screen.queryByText(RESTART_SENTENCE)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByText(RESTART_SENTENCE)).toBeInTheDocument()
  })

  it.each([
    ['absent', {}],
    ['empty', { also_wake_on: [] }],
    ['malformed', { also_wake_on: 'https://github.com/owner/repo/pull/102', also_wake_state: [] }],
  ])('renders a stopped watch with %s extras exactly as before', (_label, extras) => {
    renderPopover(served({ ...stoppedPatch, ...extras }))

    expect(screen.queryByText('Also wakes on')).toBeNull()
    expect(screen.queryByTestId('monitor-also-wake')).toBeNull()
    expect(screen.queryByText(RESTART_SENTENCE)).toBeNull()
    expect(screen.getByTestId('monitor-terminal-exits')).toHaveTextContent(EXITS)
    expect(screen.getByRole('button', { name: 'Restart monitor' })).toBeEnabled()
  })
})

describe('normalizeAutomationRecord: also_wake_on', () => {
  it('keeps a record without extras actionable and in today\'s shape', () => {
    const record = served({})
    expect(record.actionable).toBe(true)
    expect('alsoWakeOn' in record).toBe(false)
  })

  it('never lets malformed extras fall to the inert fallback', () => {
    for (const patch of [{ also_wake_on: 7 }, { also_wake_on: [3, null, ''] }]) {
      const record = served(patch)
      expect(record.actionable).toBe(true)
      expect(record.alsoWakeOn).toBeUndefined()
    }
    for (const patch of [
      { also_wake_on: [PR_B], also_wake_state: 'broken' },
      { also_wake_on: [PR_B], also_wake_state: { [PR_B]: { state: 'exploded', at: 'soon' } } },
    ]) {
      const record = served(patch)
      expect(record.actionable).toBe(true)
      expect(record.alsoWakeOn).toEqual([{ target: PR_B, state: 'open', at: 0, wakeClaimed: false }])
    }
  })

  it('maps each listed extra in configured order, and nothing else', () => {
    const record = served({
      also_wake_on: [PR_C, PR_B],
      also_wake_state: {
        [PR_B]: entry('merged', MERGED_AT, true),
        [PR_C]: entry('open', 0, false),
      },
      also_wake_claim: { target: PR_B, state: 'merged', reason_code: 'also_wake_merged' },
    })
    expect(record.actionable).toBe(true)
    expect(record.alsoWakeOn).toEqual([
      { target: PR_C, state: 'open', at: 0, wakeClaimed: false },
      { target: PR_B, state: 'merged', at: MERGED_AT, wakeClaimed: true },
    ])
  })
})
