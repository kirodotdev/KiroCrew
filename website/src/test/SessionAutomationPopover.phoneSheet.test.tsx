/**
 * On a phone the nudge popover's views draw in one modal bottom sheet (wakeups/WakeupsSurface):
 * it opens from the chip, closes by its X and Escape (a tap on the dimmed page is checked in
 * a real browser: jsdom has no layout for Radix's outside press), gives focus back to the chip, and its row menu works above it. A wide screen keeps the popover.
 */
import { useState } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SessionAutomationPopover from '../components/SessionAutomationPopover'
import { api } from '../api/client'
import type { ChatSchedule } from '../api/client/monitors'
import type { LegacyGoalLoop } from '../monitoring/automation'

vi.mock('../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../api/client')>(),
  api: {
    monitorForSlot: vi.fn(),
    chatSchedules: vi.fn(),
    chatScheduleSetActive: vi.fn(),
    chatScheduleRun: vi.fn(),
    chatScheduleRemove: vi.fn(),
    autonudgeSetActive: vi.fn(),
    autonudgeClear: vi.fn(),
    autonudgeFire: vi.fn(),
  },
}))

const viewport = vi.hoisted(() => ({ phone: true }))
vi.mock('../hooks/useIsMobile', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/useIsMobile')>(),
  useIsMobile: () => viewport.phone,
}))

const NOW = new Date('2026-12-29T12:00:00Z')

const loop: LegacyGoalLoop = {
  kind: 'legacy_goal_loop', id: 'loop-1', slotKey: 'chat-1', message: 'Finish the release notes',
  idleSecs: 60, maxCycles: 24, cycleCount: 3, active: true, lastFireAt: 0,
  nextDueAt: NOW.getTime() / 1000 + 42, stoppedReason: '', monitorOutcome: '', monitorKind: '',
}

function schedule(over: Partial<ChatSchedule> = {}): ChatSchedule {
  return {
    id: 'sch-1', kind: 'once', text: 'Check that the deploy finished', at_ts: NOW.getTime() / 1000 + 3600,
    every_secs: null, cron_expr: null, next_ts: NOW.getTime() / 1000 + 3600, active: true,
    paused_by_user: false, running: false, last_run_ts: null, failed: false, pending: false, ...over,
  }
}

function Harness() {
  const [open, setOpen] = useState(false)
  return (
    <SessionAutomationPopover
      slotKey="chat-1"
      automation={loop}
      open={open}
      onOpenChange={setOpen}
      onChange={vi.fn()}
      creationReady
      sessionMode=""
    />
  )
}

function renderChip() {
  vi.mocked(api.chatSchedules).mockResolvedValue({ enabled: true, schedules: [schedule(), schedule({ id: 'sch-2', text: 'Ping the reviewer' })] })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(<QueryClientProvider client={client}><Harness /></QueryClientProvider>)
}

const chip = () => screen.getByRole('button', { name: '3 wake-ups in this chat' })

async function openSheet() {
  renderChip()
  await waitFor(() => expect(chip()).toBeInTheDocument())
  fireEvent.click(chip())
  const sheet = await screen.findByRole('dialog', { name: '3 wake-ups in this chat' })
  await waitFor(() => expect(within(sheet).getAllByTestId('wakeup-row')).toHaveLength(3))
  return sheet
}

describe('the nudge popover on a phone', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    viewport.phone = true
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(NOW)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('opens as a modal sheet and gives focus back to the chip when its X closes it', async () => {
    const sheet = await openSheet()
    expect(sheet).toHaveAttribute('data-wakeups-sheet')
    // The side and bottom insets stay and the top one is dropped: jsdom has no layout, so the
    // class pair is what can be pinned here (the cascade was measured in a browser).
    expect(sheet).toHaveClass('p-safe', 'pt-0')
    await waitFor(() => expect(sheet.contains(document.activeElement)).toBe(true))
    fireEvent.click(within(sheet).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(chip()).toHaveFocus()
  })

  it('closes on Escape', async () => {
    await openSheet()
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(chip()).toHaveFocus()
  })

  it('opens a row menu above the sheet, and Escape there closes only the menu', async () => {
    const sheet = await openSheet()
    const row = within(sheet).getAllByTestId('wakeup-row')[1]
    act(() => {
      fireEvent.pointerDown(within(row).getByRole('button', { name: /^More actions for/ }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    })
    const remove = await screen.findByRole('menuitem', { name: 'Stop and remove' })
    fireEvent.keyDown(remove, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('menuitem')).not.toBeInTheDocument())
    expect(document.querySelector('[data-wakeups-sheet]')).toBeInTheDocument()
    expect(await screen.findByRole('dialog', { name: '3 wake-ups in this chat' })).toBeInTheDocument()
  })

  it('acts on a row menu item and keeps the sheet open', async () => {
    vi.mocked(api.chatScheduleSetActive).mockResolvedValue({ ok: true } as never)
    const sheet = await openSheet()
    const row = within(sheet).getAllByTestId('wakeup-row')[1]
    act(() => {
      fireEvent.pointerDown(within(row).getByRole('button', { name: /^More actions for/ }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Pause' }))
    await waitFor(() => expect(api.chatScheduleSetActive).toHaveBeenCalledWith('chat-1', 'sch-1', false))
    expect(document.querySelector('[data-wakeups-sheet]')).toBeInTheDocument()
  })

  it('keeps one sheet when a row opens the goal editor', async () => {
    const sheet = await openSheet()
    fireEvent.click(within(sheet).getByRole('button', { name: /^Open Finish the release notes/ }))
    await waitFor(() => expect(screen.getByRole('textbox', { name: 'Goal description' })).toBeInTheDocument())
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(screen.getByRole('dialog')).toHaveAttribute('data-wakeups-sheet')
  })

  it('keeps the popover on a wide screen', async () => {
    viewport.phone = false
    renderChip()
    await waitFor(() => expect(chip()).toBeInTheDocument())
    fireEvent.click(chip())
    await screen.findByTestId('wakeups-list')
    expect(document.querySelector('[data-wakeups-sheet]')).not.toBeInTheDocument()
  })
})
