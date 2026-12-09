/**
 * Notices hide ONLY while the offline band is drawn (#34355).
 *
 * `isOutageCovered()` is what `ErrorNotice`, `OnlineOnly` and the phone Bot
 * identity stack read. It must be true exactly when the band's element is on
 * screen. Here the socket is down in every case (the connection mirror is
 * false), and each state in which `OfflineBand` draws no band must leave it
 * false; drawing the band makes it true, and unmounting clears it.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { BACK_ONLINE_MS, OfflineBand, RESTART_SHOWN_MS } from '../shell/OfflineBand'
import { clearGatewayRestart, noteGatewayRestart } from '../lib/gatewayRestart'
import { __resetGatewayConnectedForTests, isOutageCovered, setGatewayConnected } from '../utils/errorReport'
import en from '../i18n/locales/en.manual.json'

describe('OfflineBand covers the outage only while it is drawn', () => {
  beforeEach(() => {
    __resetGatewayConnectedForTests()
    setGatewayConnected(false)
  })
  afterEach(() => { __resetGatewayConnectedForTests() })

  // `offline` is App's `!connected && !gatewayConnecting && !authRequired`.
  it.each([
    ['the session-expired banner has taken over (authRequired)', { offline: false, connected: false }],
    ['the first socket is still opening (connecting)', { offline: false, connected: false }],
    ['the gateway is back (connected)', { offline: false, connected: true }],
  ])('%s: no band, nothing covered', (_name, state) => {
    render(<OfflineBand {...state} cause={null} relayCrewWindow={false} announce />)
    expect(screen.queryByTestId('offline-band')).toBeNull()
    expect(isOutageCovered()).toBe(false)
  })

  it('a window with no band (popout, embed): nothing covered', () => {
    expect(isOutageCovered()).toBe(false)
  })

  it('"Back online." is spoken only, with no band: nothing covered while it is spoken', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    const { rerender } = render(<OfflineBand offline connected={false} cause={null} relayCrewWindow={false} announce />)
    expect(isOutageCovered()).toBe(true)
    rerender(<OfflineBand offline={false} connected cause={null} relayCrewWindow={false} announce />)
    expect(screen.getByTestId('offline-band-live')).toHaveTextContent(en.app.offline_band_back_online)
    expect(screen.queryByTestId('offline-band')).toBeNull()
    expect(screen.queryByTestId('offline-band-back')).toBeNull()
    // The screen-reader region is the only place that says it.
    expect(screen.getAllByText(en.app.offline_band_back_online)).toEqual([screen.getByTestId('offline-band-live')])
    expect(isOutageCovered()).toBe(false)
    act(() => { vi.advanceTimersByTime(BACK_ONLINE_MS + 1_000) })
    expect(screen.getByTestId('offline-band-live')).toBeEmptyDOMElement()
  })

  it.each([
    ['a plain drop', null],
    ['a relay session that ended', 'session_ended'],
    ['Remote Control turned off', 'remote_off'],
  ] as const)('%s: the band is drawn and covers; unmounting clears it', (_name, cause) => {
    const { unmount } = render(<OfflineBand offline connected={false} cause={cause} relayCrewWindow={false} announce={false} />)
    expect(screen.getByTestId('offline-band')).toBeInTheDocument()
    expect(isOutageCovered()).toBe(true)
    unmount()
    expect(isOutageCovered()).toBe(false)
  })

  it("draws its own notice while the outage it covers hides gateway notices", () => {
    render(<OfflineBand offline connected={false} cause={null} relayCrewWindow={false} announce={false} />)
    expect(isOutageCovered()).toBe(true)
    expect(screen.getByTestId('offline-band-notice')).toHaveTextContent(en.app.offline_band_title)
  })

  it('names who can turn Remote Control back on, in one detail line', () => {
    render(<OfflineBand offline connected={false} cause="remote_off" relayCrewWindow={false} announce={false} />)
    expect(screen.getByTestId('offline-band-detail')).toHaveTextContent(en.app.relay_remote_control_off_detail)
  })

  it('draws one line: no countdown, no check count and no Try now', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    render(<OfflineBand offline connected={false} cause={null} relayCrewWindow={false} announce={false} />)
    act(() => { vi.advanceTimersByTime(5_000) })
    expect(screen.getByTestId('offline-band')).toHaveTextContent(en.app.offline_band_title)
    expect(screen.queryByTestId('offline-band-try-now')).toBeNull()
    expect(screen.queryByTestId('offline-band-detail')).toBeNull()
    expect(screen.getByTestId('offline-band')).not.toHaveTextContent(/\d+\s?s\b/)
  })

  it('a restart that never comes back stops saying "Restarting…" and reads plain offline', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers(); clearGatewayRestart() })
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    noteGatewayRestart(Date.now())
    render(<OfflineBand offline connected={false} cause={null} relayCrewWindow={false} announce={false} />)
    expect(screen.getByTestId('offline-band')).toHaveTextContent(en.app.offline_band_restarting)
    expect(screen.getByTestId('offline-band')).not.toHaveTextContent(/\d+\s?s\b/)
    act(() => { vi.advanceTimersByTime(RESTART_SHOWN_MS + 1_000) })
    expect(screen.getByTestId('offline-band')).toHaveTextContent(en.app.offline_band_title)
    expect(screen.getByTestId('offline-band')).not.toHaveTextContent(en.app.offline_band_restarting)
  })
})
