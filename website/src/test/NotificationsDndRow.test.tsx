import { describe, it, expect, beforeEach, onTestFinished, vi } from 'vitest'
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))
import { render, fireEvent, screen, act, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const dnd = vi.hoisted(() => ({ until: null as number | null, manual: false, fail: false }))
vi.mock('../api/client', () => ({
  api: {
    notificationDnd: vi.fn(async () => ({ until: dnd.until, manual: dnd.manual })),
    setNotificationDnd: vi.fn(async (body: { until: number | null } | { manual: true }) => {
      if (dnd.fail) throw new Error('500')
      dnd.manual = 'manual' in body
      dnd.until = 'until' in body ? body.until : null
      return { until: dnd.until, manual: dnd.manual }
    }),
  },
}))

import { api } from '../api/client'
import { DoNotDisturbRow } from '../pages/settings/NotificationsDndRow'
import { dndActive, dndEndMs, NOTIFICATION_DND_KEY, parseNotificationDnd, type NotificationDnd } from '../hooks/useNotificationDnd'

function renderRow() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const view = render(<QueryClientProvider client={qc}><DoNotDisturbRow /></QueryClientProvider>)
  onTestFinished(() => { view.unmount(); qc.clear() })
  return { ...view, qc }
}

const select = () => screen.getByRole('combobox', { name: 'Do not disturb' })
const lastSaved = () => vi.mocked(api.setNotificationDnd).mock.calls.at(-1)?.[0]
const lastSavedUntil = () => {
  const body = lastSaved()
  return body && 'until' in body ? body.until : undefined
}
const choose = (name: RegExp) => { fireEvent.click(select()); fireEvent.click(screen.getByRole('option', { name })) }

beforeEach(() => {
  dnd.until = null
  dnd.manual = false
  dnd.fail = false
  vi.mocked(api.notificationDnd).mockReset()
  vi.mocked(api.setNotificationDnd).mockReset()
})

describe('DoNotDisturbRow', () => {
  it('starts Do Not Disturb on the gateway in epoch seconds, shows when it ends, and ends it', async () => {
    const start = new Date(2026, 10, 6, 21, 0).getTime()
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(start)
    renderRow()
    await waitFor(() => expect(select().textContent).toBe('Off'))

    choose(/^For 2 hours$/)
    await waitFor(() => expect(select().textContent).toMatch(/^On until /))
    expect(lastSavedUntil()).toBe(start / 1000 + 7200)

    choose(/^Until \d/)
    await waitFor(() => expect(lastSavedUntil()).toBe(new Date(2026, 10, 7, 8, 0).getTime() / 1000))

    choose(/^Off$/)
    await waitFor(() => expect(select().textContent).toBe('Off'))
    expect(api.setNotificationDnd).toHaveBeenLastCalledWith({ until: null })
  })

  it('offers Until I turn it off beside the timed choices', async () => {
    renderRow()
    await waitFor(() => expect(select().textContent).toBe('Off'))
    fireEvent.click(select())
    const names = screen.getAllByRole('option').map(o => o.textContent)
    expect(names).toEqual(['Off', 'For 1 hour', 'For 2 hours', expect.stringMatching(/^Until \d/), 'Until I turn it off'])
  })

  it('shows whom it covers and what still comes through on the row itself, with no info tip', async () => {
    renderRow()
    await waitFor(() => expect(select().textContent).toBe('Off'))
    expect(screen.getByText('For everyone on this install. Critical alerts, approvals, and a chat’s questions and failures still come through.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'More information' })).toBeNull()
  })

  it('turns it on with no end time and shows that it waits for Off', async () => {
    const { qc } = renderRow()
    await waitFor(() => expect(select().textContent).toBe('Off'))
    choose(/^Until I turn it off$/)
    await waitFor(() => expect(select().textContent).toBe('On until you turn it off'))
    expect(lastSaved()).toEqual({ manual: true })
    expect(qc.getQueryData(NOTIFICATION_DND_KEY)).toEqual({ until: null, manual: true })

    choose(/^Off$/)
    await waitFor(() => expect(select().textContent).toBe('Off'))
    expect(lastSaved()).toEqual({ until: null })
  })

  it('shows the manual state the gateway reports as on', async () => {
    dnd.manual = true
    renderRow()
    await waitFor(() => expect(select().textContent).toBe('On until you turn it off'))
    expect(select().hasAttribute('data-disabled')).toBe(false)
  })

  it('reads Off when a refetch says the manual state ended', async () => {
    dnd.manual = true
    const { qc } = renderRow()
    await waitFor(() => expect(select().textContent).toBe('On until you turn it off'))
    dnd.manual = false
    await act(async () => { await qc.invalidateQueries({ queryKey: NOTIFICATION_DND_KEY }) })
    await waitFor(() => expect(select().textContent).toBe('Off'))
  })

  it('keeps a saved value when the initial read finishes later', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-11-06T21:00:00Z'))
    let finishRead!: (value: NotificationDnd) => void
    const initialRead = new Promise<NotificationDnd>(resolve => { finishRead = resolve })
    vi.mocked(api.notificationDnd).mockReturnValueOnce(initialRead)
    const { qc } = renderRow()
    expect(qc.getQueryState(NOTIFICATION_DND_KEY)?.fetchStatus).toBe('fetching')
    const fetching = qc.getQueryCache().find({ queryKey: NOTIFICATION_DND_KEY })!.promise

    choose(/^For 1 hour$/)
    await waitFor(() => expect(select().textContent).toMatch(/^On until /))
    const saved = { until: new Date('2026-11-06T22:00:00Z').getTime() / 1000, manual: false }
    expect(qc.getQueryData(NOTIFICATION_DND_KEY)).toEqual(saved)

    await act(async () => {
      finishRead({ until: null, manual: false })
      await initialRead
      await Promise.allSettled([fetching])
    })
    expect(qc.getQueryData(NOTIFICATION_DND_KEY)).toEqual(saved)
    expect(select().textContent).toMatch(/^On until /)
  })

  it('keeps the newer state another tab set when its own save answers late', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-11-06T21:00:00Z'))
    const { qc } = renderRow()
    await waitFor(() => expect(select().textContent).toBe('Off'))
    let answerSave!: (value: NotificationDnd) => void
    vi.mocked(api.setNotificationDnd).mockReturnValueOnce(new Promise<NotificationDnd>(resolve => { answerSave = resolve }))

    choose(/^For 1 hour$/)
    await waitFor(() => expect(api.setNotificationDnd).toHaveBeenCalledTimes(1))
    // The gateway stored this save, then another tab's Off, which `dnd` still holds.
    const on = { until: new Date('2026-11-06T22:00:00Z').getTime() / 1000, manual: false }
    act(() => {
      qc.setQueryData(NOTIFICATION_DND_KEY, on)
      qc.setQueryData(NOTIFICATION_DND_KEY, { until: null, manual: false })
    })
    await act(async () => { answerSave(on) })

    await waitFor(() => expect(qc.isMutating()).toBe(0))
    expect(qc.isFetching()).toBe(0)
    expect(qc.getQueryData(NOTIFICATION_DND_KEY)).toEqual({ until: null, manual: false })
    expect(select().textContent).toBe('Off')
  })

  it('reads Off again by itself once the end time passes', async () => {
    const start = new Date(2026, 10, 6, 21, 0).getTime()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(start)
    dnd.until = start / 1000 + 3600
    renderRow()
    await waitFor(() => expect(select().textContent).toMatch(/^On until /))
    act(() => { vi.advanceTimersByTime(3_600_000) })
    expect(select().textContent).toBe('Off')
  })

  it('says the state is unknown and offers no choice when the read fails', async () => {
    vi.mocked(api.notificationDnd).mockRejectedValueOnce(new Error('500'))
    renderRow()
    expect(await screen.findByText(/Couldn't read whether Do not disturb is on/)).toBeTruthy()
    expect(select().hasAttribute('data-disabled')).toBe(true)
    expect(select().textContent).toBe('Unknown')
  })

  it('shows an unknown state and disables the select when a refetch fails with cached Off', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-11-06T21:00:00Z'))
    const { qc } = renderRow()
    await waitFor(() => expect(qc.getQueryState(NOTIFICATION_DND_KEY)?.status).toBe('success'))
    expect(select().textContent).toBe('Off')
    expect(select().hasAttribute('data-disabled')).toBe(false)

    vi.mocked(api.notificationDnd).mockRejectedValueOnce(new Error('500'))
    await act(async () => { await qc.invalidateQueries({ queryKey: NOTIFICATION_DND_KEY }) })

    expect(await screen.findByText(/Couldn't read whether Do not disturb is on/)).toBeTruthy()
    expect(select().hasAttribute('data-disabled')).toBe(true)
    expect(select().textContent).toBe('Unknown')
    expect(qc.getQueryData(NOTIFICATION_DND_KEY)).toEqual({ until: null, manual: false })
  })

  it('shows an error and keeps the gateway state when the save fails', async () => {
    dnd.fail = true
    renderRow()
    await waitFor(() => expect(select().textContent).toBe('Off'))
    choose(/^For 1 hour$/)
    expect(await screen.findByText(/Couldn't change Do not disturb/)).toBeTruthy()
    expect(select().textContent).toBe('Off')
  })
})

describe('dndEndMs', () => {
  it('reads only a future, finite end time', () => {
    expect(dndEndMs({ until: 100, manual: false }, 99_000)).toBe(100_000)
    expect(dndEndMs({ until: 100, manual: false }, 100_000)).toBeNull()
    expect(dndEndMs({ until: null, manual: false }, 0)).toBeNull()
    expect(dndEndMs({ until: Number.NaN, manual: false }, 0)).toBeNull()
    expect(dndEndMs({ until: null, manual: true }, 0)).toBeNull()
    expect(dndEndMs(undefined, 0)).toBeNull()
  })
})

describe('dndActive', () => {
  it('is on for the manual state and a running end time, off otherwise', () => {
    expect(dndActive({ until: null, manual: true }, 10_000_000)).toBe(true)
    expect(dndActive({ until: 100, manual: false }, 99_000)).toBe(true)
    expect(dndActive({ until: 100, manual: false }, 100_000)).toBe(false)
    expect(dndActive({ until: null, manual: false }, 0)).toBe(false)
    expect(dndActive(undefined, 0)).toBe(false)
  })
})

describe('parseNotificationDnd', () => {
  it('reads anything but a lone true manual and a finite until as off', () => {
    expect(parseNotificationDnd({ until: null, manual: true })).toEqual({ until: null, manual: true })
    expect(parseNotificationDnd({ until: 5, manual: false })).toEqual({ until: 5, manual: false })
    expect(parseNotificationDnd({ until: 'soon', manual: 'true' })).toEqual({ until: null, manual: false })
    expect(parseNotificationDnd({ until: 5 })).toEqual({ until: 5, manual: false })
    expect(parseNotificationDnd(null)).toEqual({ until: null, manual: false })
  })
})
