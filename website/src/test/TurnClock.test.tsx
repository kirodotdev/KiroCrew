import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import TurnClock from '../pages/chat/TurnClock'
import dashboardReducer from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import { __resetSecondClockForTests } from '../hooks/useSecondClock'
import { CHAT_COMPLETE_NOTIFY_KEY, CHAT_COMPLETE_MIN_SECONDS_KEY } from '../hooks/chatCompleteNotify'
import { CHAT_COMPLETE_OFFER_DISMISSED_KEY, CHAT_COMPLETE_OFFER_MIN_SECONDS } from '../hooks/chatCompleteOffer'
import { noteServerNow, resetServerClock } from '../utils/serverClock'
import '../i18n/all'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
import { isEmbeddedPane } from '../lib/embedded'

// Epoch seconds the turn started; the clock reads now - this.
const T0_SECS = 1_800_000_000

/** A run of one turn that started at *ts*: the run and the turn share the start. */
const startedAt = (ts: number | null): Partial<ChatSlot> => ({ run_started_ts: ts, turn_started_ts: ts })

const slot = (over: Partial<ChatSlot>): ChatSlot =>
  ({ key: 'slot-1', messages: 1, running: true, ...startedAt(T0_SECS), ...over }) as ChatSlot

function storeWith(slots: ChatSlot[]) {
  return configureStore({ reducer: { dashboard: dashboardReducer }, preloadedState: { dashboard: { slots } } as never })
}

function renderWith(ui: React.ReactElement, slots: ChatSlot[]) {
  return render(<Provider store={storeWith(slots)}>{ui}</Provider>)
}

function advance(secs: number) {
  act(() => { vi.advanceTimersByTime(secs * 1000) })
}

const grantable = { permission: 'default', requestPermission: vi.fn().mockResolvedValue('default') }
const originalReferrer = document.referrer

describe('TurnClock', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: false })
    vi.setSystemTime(T0_SECS * 1000)
    __resetSecondClockForTests()
    resetServerClock()
    localStorage.clear()
    grantable.requestPermission.mockClear()
    vi.mocked(isEmbeddedPane).mockReturnValue(false)
    Object.defineProperty(document, 'referrer', { configurable: true, value: originalReferrer })
    vi.stubGlobal('Notification', grantable)
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.mocked(isEmbeddedPane).mockReturnValue(false)
    Object.defineProperty(document, 'referrer', { configurable: true, value: originalReferrer })
    __resetSecondClockForTests()
    resetServerClock()
    localStorage.clear()
  })

  it('shows no clock while the turn still waits in fair admission', () => {
    renderWith(<TurnClock slot="slot-1" />, [slot({ admission_queued: true })])
    expect(screen.queryByTestId('turn-clock')).toBeNull()
  })

  it("counts on the gateway's clock, so a browser running behind it shows no skew", () => {
    // The gateway's clock is 90 s ahead of this browser's: the run began 90 s ago.
    noteServerNow(T0_SECS + 90)
    renderWith(<TurnClock slot="slot-1" />, [slot({})])
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 1m 30s')
  })

  it.each([
    ['off', null],
    ['on', '1'],
  ])('shows no clock on a short turn, then shows it past the threshold, with the toast %s', (_label, notify) => {
    if (notify) localStorage.setItem(CHAT_COMPLETE_NOTIFY_KEY, notify)
    renderWith(<TurnClock slot="slot-1" />, [slot({})])
    expect(screen.queryByTestId('turn-clock')).toBeNull()
    advance(CHAT_COMPLETE_OFFER_MIN_SECONDS - 1)
    expect(screen.queryByTestId('turn-clock')).toBeNull()
    advance(1)
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 1m 0s')
    expect(screen.queryByTestId('turn-clock-notify') !== null).toBe(notify === null)
  })

  it("hides the clock again when a person's message starts its own turn", () => {
    const { rerender } = renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(T0_SECS - 120))])
    expect(screen.getByTestId('turn-clock')).toBeTruthy()
    rerender(<Provider store={storeWith([slot({})])}><TurnClock slot="slot-1" /></Provider>)
    expect(screen.queryByTestId('turn-clock')).toBeNull()
    advance(CHAT_COMPLETE_OFFER_MIN_SECONDS)
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 1m 0s')
  })

  it("counts from the running turn's own start, not the run's, as a loop's wake turn has it", () => {
    // The run began an hour ago; this turn, the loop's next wake, has just started.
    renderWith(<TurnClock slot="slot-1" />, [slot({ run_started_ts: T0_SECS - 3600 })])
    expect(screen.queryByTestId('turn-clock')).toBeNull()
    advance(CHAT_COMPLETE_OFFER_MIN_SECONDS + 15)
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 1m 15s')
  })

  it("counts from the run's start only on an older gateway's row, which has no turn start", () => {
    // A current gateway's null (no turn task runs) hides the clock, whatever the run's stamp.
    const { rerender } = renderWith(<TurnClock slot="slot-1" />, [slot({ run_started_ts: T0_SECS - 120, turn_started_ts: null })])
    expect(screen.queryByTestId('turn-clock')).toBeNull()
    // The row JSON of a gateway from before `turn_started_ts` has no such key.
    rerender(<Provider store={storeWith([slot({ run_started_ts: T0_SECS - 120, turn_started_ts: undefined })])}><TurnClock slot="slot-1" /></Provider>)
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 2m 0s')
  })

  it('hides the offer when another window of this browser dismisses it', () => {
    renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(T0_SECS - 120))])
    expect(screen.getByTestId('turn-clock-notify')).toBeTruthy()
    localStorage.setItem(CHAT_COMPLETE_OFFER_DISMISSED_KEY, '1')
    act(() => { window.dispatchEvent(new StorageEvent('storage', { key: CHAT_COMPLETE_OFFER_DISMISSED_KEY })) })
    expect(screen.queryByTestId('turn-clock-notify')).toBeNull()
  })

  it('counts the running turn up from the gateway stamp, every second', () => {
    renderWith(<TurnClock slot="slot-1" />, [slot({})])
    advance(65)
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 1m 5s')
    advance(1)
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 1m 6s')
  })

  it('reads a stamp from before this view opened, as a reload would', () => {
    renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(T0_SECS - 600))])
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 10m 0s')
  })

  it('renders nothing while no turn runs, or with no stamp', () => {
    const { unmount } = renderWith(<TurnClock slot="slot-1" />, [slot({ running: false })])
    expect(screen.queryByTestId('turn-clock')).toBeNull()
    unmount()
    renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(null))])
    expect(screen.queryByTestId('turn-clock')).toBeNull()
  })

  it('offers the turn-done toast once the turn passes the threshold, and turns it on', () => {
    renderWith(<TurnClock slot="slot-1" />, [slot({})])
    advance(CHAT_COMPLETE_OFFER_MIN_SECONDS - 1)
    expect(screen.queryByTestId('turn-clock-notify')).toBeNull()
    advance(1)
    fireEvent.click(screen.getByTestId('turn-clock-notify'))
    expect(localStorage.getItem(CHAT_COMPLETE_NOTIFY_KEY)).toBe('1')
    expect(grantable.requestPermission).toHaveBeenCalled()
    expect(screen.queryByTestId('turn-clock-notify')).toBeNull()
    expect(screen.getByTestId('turn-clock')).toBeTruthy()
  })

  it('offers in an embedded pane with a relay target despite denied local permission', () => {
    vi.mocked(isEmbeddedPane).mockReturnValue(true)
    Object.defineProperty(document, 'referrer', { configurable: true, value: 'http://127.0.0.1:8787/' })
    const requestPermission = vi.fn()
    vi.stubGlobal('Notification', { permission: 'denied', requestPermission })

    renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(T0_SECS - 120))])
    fireEvent.click(screen.getByTestId('turn-clock-notify'))

    expect(localStorage.getItem(CHAT_COMPLETE_NOTIFY_KEY)).toBe('1')
    expect(requestPermission).not.toHaveBeenCalled()
    expect(screen.queryByTestId('turn-clock-notify')).toBeNull()
  })

  it('waits for a longer minimum-turn-length setting, which the toast itself obeys', () => {
    localStorage.setItem(CHAT_COMPLETE_MIN_SECONDS_KEY, '300')
    renderWith(<TurnClock slot="slot-1" />, [slot({})])
    advance(CHAT_COMPLETE_OFFER_MIN_SECONDS)
    expect(screen.queryByTestId('turn-clock')).toBeNull()
    advance(300 - CHAT_COMPLETE_OFFER_MIN_SECONDS)
    expect(screen.getByTestId('turn-clock-notify')).toBeTruthy()
  })

  it('stops offering once dismissed, in later turns too', () => {
    const { unmount } = renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(T0_SECS - 120))])
    fireEvent.click(screen.getByTestId('turn-clock-dismiss'))
    expect(screen.queryByTestId('turn-clock-notify')).toBeNull()
    expect(localStorage.getItem(CHAT_COMPLETE_OFFER_DISMISSED_KEY)).toBe('1')
    expect(localStorage.getItem(CHAT_COMPLETE_NOTIFY_KEY)).toBeNull()
    unmount()
    renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(T0_SECS - 120))])
    expect(screen.queryByTestId('turn-clock-notify')).toBeNull()
  })

  it('makes no offer while the toast is on', () => {
    localStorage.setItem(CHAT_COMPLETE_NOTIFY_KEY, '1')
    renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(T0_SECS - 120))])
    expect(screen.queryByTestId('turn-clock-notify')).toBeNull()
    expect(screen.getByTestId('turn-clock').textContent).toBe('Running for 2m 0s')
  })

  it('hides the offer in a standalone dashboard where notifications are denied', () => {
    vi.stubGlobal('Notification', { permission: 'denied', requestPermission: vi.fn() })
    renderWith(<TurnClock slot="slot-1" />, [slot(startedAt(T0_SECS - 120))])
    expect(screen.queryByTestId('turn-clock-notify')).toBeNull()
  })
})
