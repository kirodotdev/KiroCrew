/* A gateway answers before its loop store has loaded. Those reads say
   `starting: true`; until absence is proven the goal popover must not offer the
   create form, and once the store is up a loop it held stopped must appear with
   its reason and Play, with no reload. */
import { useEffect, type ReactNode } from 'react'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { useQueryClient } from '@tanstack/react-query'
import { useDispatch } from 'react-redux'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/client')>(),
  api: {
    autonudgeForSlot: vi.fn(),
    monitorForSlot: vi.fn(),
    autonudgeList: vi.fn(),
    monitorsList: vi.fn(),
    crons: vi.fn(() => Promise.resolve({ jobs: [] })),
  },
}))

import { api } from '../../api/client'
import SessionAutomationPopover from '../../components/SessionAutomationPopover'
import { useAutomationSeed, type AutomationSeed } from './automationSeed'
import { SERVICE_STARTING_MAX_RETRIES, SERVICE_STARTING_RETRY_MS } from '../../monitoring/sessionAutomationSnapshot'
import { useSessionAutomation } from '../../pages/chat/page/sessionAutomation'
import type { AppDispatch } from '../../store'
import { renderWithProviders } from '../../test/helpers'

const SLOT = 'chat-1'
const loop = (patch: Record<string, unknown> = {}) => ({
  id: 'loop-1', slot_key: SLOT, message: 'Keep the work moving.', created_ts: 1_799_000_000,
  idle_secs: 3600, max_cycles: 0, cycle_count: 2, active: true, last_fire_ts: 1_799_000_100,
  next_due_ts: 1_799_003_700, max_runtime_secs: 0, stopped_reason: '', ...patch,
})
// The load holds the row for review and keeps the gateway's own copy of its goal.
const held = loop({ active: false, stopped_reason: 'unverified_row', message: 'The goal the gateway loaded.' })

/** The gateway as the page sees it: `starting` until `load()`, then `stored`. */
let phase: 'starting' | 'off' | 'ready' = 'ready'
let stored: Record<string, unknown> | null = null
function mockGateway() {
  const starting = () => (phase === 'starting' ? { starting: true } : {})
  const enabled = phase === 'ready'
  vi.mocked(api.autonudgeForSlot).mockImplementation(async () => (
    phase === 'ready' ? { enabled: true, loop: stored } : { enabled: false, loop: null, ...starting() }
  ))
  vi.mocked(api.monitorForSlot).mockImplementation(async () => ({ enabled, monitor: null, ...starting() }))
  vi.mocked(api.autonudgeList).mockImplementation((async () => (
    phase === 'ready'
      ? { enabled: true, loops: stored ? [stored] : [] }
      : { enabled: false, loops: [], ...starting() }
  )) as never)
  vi.mocked(api.monitorsList).mockImplementation(async () => ({ enabled, monitors: [], ...starting() }))
}
function setGateway(next: typeof phase, record: Record<string, unknown> | null = stored) {
  phase = next
  stored = record
  mockGateway()
}

let seed: AutomationSeed | null = null
function SeedBridge({ children }: { children: ReactNode }) {
  const client = useQueryClient()
  const dispatch = useDispatch<AppDispatch>()
  const s = useAutomationSeed(dispatch, client)
  useEffect(() => { seed = s }, [s])
  return <>{children}</>
}

/** The chat page's composer wiring: the same hook, the same popover, held open. */
function Composer() {
  const client = useQueryClient()
  const dispatch = useDispatch<AppDispatch>()
  const a = useSessionAutomation({ activeSlot: SLOT, queryClient: client, dispatch })
  return (
    <SessionAutomationPopover
      slotKey={SLOT}
      automation={a.automation}
      open
      onOpenChange={() => {}}
      onChange={a.applyAutomationChange}
      creationReady={a.automationCreationReady}
      snapshotFailed={a.automationSnapshotFailed}
      absenceUnproven={a.automationAbsenceUnproven}
    />
  )
}

const createForm = () => screen.queryByRole('textbox', { name: 'Goal description' })
const heldLine = /its saved record was changed outside the gateway/

beforeEach(() => {
  vi.resetAllMocks()
  setGateway('ready', null)
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({ loop: null }) })))
  seed = null
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('loop reads while the loop store is still loading', () => {
  it('keeps the loop through a reconnect and shows it held stopped once the store loads', async () => {
    setGateway('ready', loop())
    renderWithProviders(<SeedBridge><Composer /></SeedBridge>)
    await waitFor(() => expect(seed).not.toBeNull())
    act(() => { seed!.seedAutomations() })
    expect(await screen.findByDisplayValue('Keep the work moving.')).toBeInTheDocument()

    vi.useFakeTimers({ shouldAdvanceTime: true })
    setGateway('starting', null)
    act(() => { seed!.seedAutomations() })
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_STARTING_RETRY_MS * 3) })
    // The record it held is kept: no "nothing is armed" from a loading store.
    expect(screen.getByDisplayValue('Keep the work moving.')).toBeInTheDocument()
    expect(screen.queryByRole('status')).toBeNull()

    setGateway('ready', held)
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_STARTING_RETRY_MS * 2) })
    await waitFor(() => expect(screen.getByText(heldLine)).toBeInTheDocument())
    // The open editor shows the goal under review, not the one from before.
    expect(screen.getByDisplayValue('The goal the gateway loaded.')).toBeInTheDocument()
  })

  it('keeps polling through a failed list read until both lists are complete', async () => {
    setGateway('ready', loop())
    renderWithProviders(<SeedBridge><Composer /></SeedBridge>)
    await waitFor(() => expect(seed).not.toBeNull())
    act(() => { seed!.seedAutomations() })
    expect(await screen.findByDisplayValue('Keep the work moving.')).toBeInTheDocument()

    vi.useFakeTimers({ shouldAdvanceTime: true })
    setGateway('starting', null)
    act(() => { seed!.seedAutomations() })
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_STARTING_RETRY_MS) })
    setGateway('ready', held)
    vi.mocked(api.autonudgeList).mockRejectedValueOnce(new Error('blip'))
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_STARTING_RETRY_MS * 4) })
    await waitFor(() => expect(screen.getByText(heldLine)).toBeInTheDocument())
  })

  it('keeps the create form while a proven empty answer is re-read', async () => {
    setGateway('ready', null)
    const { queryClient } = renderWithProviders(<Composer />)
    const form = await screen.findByRole('textbox', { name: 'Goal description' })
    let finish!: () => void
    vi.mocked(api.autonudgeForSlot).mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve({ enabled: true, loop: null })
    }))
    act(() => { void queryClient.invalidateQueries({ queryKey: ['session-automation', SLOT] }) })
    await waitFor(() => expect(api.autonudgeForSlot).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('textbox', { name: 'Goal description' })).toBe(form)
    // Start waits for the re-read, which could find a loop made meanwhile.
    expect(screen.getByTestId('auto-nudge-controls').querySelector('button')).toBeDisabled()
    await act(async () => { finish() })
    await waitFor(() => expect(screen.getByTestId('auto-nudge-controls').querySelector('button')).toBeEnabled())
  })

  it('a hold refreshes the fields the owner left alone and keeps an edit', async () => {
    setGateway('ready', loop())
    const { queryClient } = renderWithProviders(<Composer />)
    const interval = await screen.findByRole('spinbutton', { name: 'Seconds between nudges' })
    fireEvent.change(interval, { target: { value: '120' } })
    setGateway('ready', held)
    act(() => { void queryClient.invalidateQueries({ queryKey: ['session-automation', SLOT] }) })
    await waitFor(() => expect(screen.getByText(heldLine)).toBeInTheDocument())
    expect(screen.getByDisplayValue('The goal the gateway loaded.')).toBeInTheDocument()
    expect(screen.getByRole('spinbutton', { name: 'Seconds between nudges' })).toHaveValue(120)
  })

  it('refuses a save of a goal edited over a goal the hold changed', async () => {
    const writes: Array<Record<string, unknown>> = []
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (init?.method === 'PATCH') writes.push(JSON.parse(String(init.body)))
      return Promise.resolve(new Response(JSON.stringify(init?.method === 'PATCH' ? { loop: held } : { loop: null }), { status: 200 }))
    }))
    setGateway('ready', loop())
    const { queryClient } = renderWithProviders(<Composer />)
    fireEvent.change(await screen.findByDisplayValue('Keep the work moving.'), { target: { value: 'My own goal.' } })
    setGateway('ready', held)
    act(() => { void queryClient.invalidateQueries({ queryKey: ['session-automation', SLOT] }) })
    await waitFor(() => expect(screen.getByText(heldLine)).toBeInTheDocument())
    expect(screen.getByDisplayValue('My own goal.')).toBeInTheDocument()
    const controls = screen.getByTestId('auto-nudge-controls').querySelectorAll('button')
    fireEvent.click(controls[controls.length - 1])
    await waitFor(() => expect(writes.length).toBeGreaterThan(0))
    expect(writes[0]).toMatchObject({ message: 'My own goal.', expect_fingerprint: '' })
  })

  it('opens on "loading", never the create form, then shows the held loop', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    setGateway('starting', null)
    renderWithProviders(<Composer />)
    expect(await screen.findByRole('status')).toHaveTextContent("Loading this chat's goal loop")
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_STARTING_RETRY_MS * 5) })
    expect(createForm()).toBeNull()

    setGateway('ready', held)
    await act(async () => { await vi.advanceTimersByTimeAsync(SERVICE_STARTING_RETRY_MS * 2) })
    await waitFor(() => expect(screen.getByText(heldLine)).toBeInTheDocument())
  })

  it('offers the create form at once when the service is turned off', async () => {
    setGateway('off', null)
    renderWithProviders(<Composer />)
    expect(await screen.findByRole('textbox', { name: 'Goal description' })).toBeInTheDocument()
    expect(api.autonudgeForSlot).toHaveBeenCalledTimes(1)
  })

  it('says the read failed, with Retry, when the store never finishes loading', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    setGateway('starting', null)
    renderWithProviders(<Composer />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SERVICE_STARTING_RETRY_MS * (SERVICE_STARTING_MAX_RETRIES + 2))
    })
    await waitFor(() => expect(screen.getByTestId('auto-nudge-read-error')).toBeInTheDocument())
    expect(screen.getByTestId('auto-nudge-read-error')).toHaveTextContent("Couldn't load this chat's goal loop")
    expect(screen.getByRole('button', { name: 'Retry loading' })).toBeEnabled()
    expect(createForm()).toBeNull()

    setGateway('ready', held)
    act(() => { screen.getByRole('button', { name: 'Retry loading' }).click() })
    await waitFor(() => expect(screen.getByText(heldLine)).toBeInTheDocument())
  })
})
