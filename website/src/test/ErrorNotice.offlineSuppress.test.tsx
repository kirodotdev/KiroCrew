/**
 * ErrorNotice while the gateway is offline (#34355).
 *
 * Online, every notice shows at once, whatever its kind. While the existing
 * offline state is on and the offline band is on the page, a notice whose
 * failure came from a gateway call draws nothing: the band speaks for the
 * outage that caused it. A local failure (clipboard, picker, the person's own
 * input) records nothing and stays. A window with no band (a popout, an embed)
 * keeps its notices. When the gateway is back, a notice the outage hid is not
 * replayed; it shows again only when its failure is recorded again after the
 * reconnect, its message changes, or the re-read window ends.
 *
 * A gateway notice is modelled as `api/client.ts` makes it: the failure is
 * recorded (`recordError({ source: 'api', ... })`) before the notice renders.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import ErrorNotice, { OnlineOnly, OUTAGE_REREAD_MS } from '../components/ErrorNotice'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
  type ErrorReport,
} from '../utils/errorReport'

const notice = (message: string, impact?: 'blocking' | 'partial' | 'minor') => (
  <ErrorNotice message={message} impact={impact} testId="n" noHandoffReason="unit test" />
)

/** Record `message` as a failed gateway call, as the api client does. */
const gatewayFailed = (message: string) =>
  recordError({ source: 'api', message, status: 500, endpoint: '/api/x' })

describe('ErrorNotice offline suppression', () => {
  let unmountBand: () => void
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-08T12:00:00Z'))
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
    unmountBand = registerOfflineBand()
  })
  afterEach(() => {
    unmountBand()
    vi.useRealTimers()
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
  })

  it.each(['Failed to fetch', 'Save failed: name taken', 'Could not load sharing status.'])(
    'shows %s at once while online',
    (message) => {
      gatewayFailed(message)
      render(notice(message))
      expect(screen.getByTestId('n')).toHaveTextContent(message)
    },
  )

  it.each(['blocking', 'partial', 'minor'] as const)('hides a %s gateway notice while offline', (impact) => {
    gatewayFailed('Save failed: name taken')
    render(notice('Save failed: name taken', impact))
    expect(screen.getByTestId('n')).toBeInTheDocument()
    act(() => { setGatewayConnected(false) })
    expect(screen.queryByTestId('n')).toBeNull()
  })

  it('keeps a local notice and hides a gateway notice while offline with a band', () => {
    gatewayFailed('Could not load folders')
    render(<>
      {notice('Could not load folders')}
      <ErrorNotice message="Could not copy to the clipboard." testId="local" noHandoffReason="unit test" />
    </>)
    act(() => { setGatewayConnected(false) })
    expect(screen.queryByTestId('n')).toBeNull()
    expect(screen.getByTestId('local')).toHaveTextContent('Could not copy to the clipboard.')
  })

  it('hides a notice in its own translated words when its pinned report came from the gateway', () => {
    // Not recorded: the pinned report alone says where the failure came from.
    const pinned: ErrorReport = {
      id: 'err-pinned', at: Date.now(), source: 'api', message: 'HTTP 502', status: 502, endpoint: '/api/folders', route: '/',
    }
    const local: ErrorReport = { ...pinned, id: 'err-local', source: 'render', message: 'boom' }
    render(<>
      <ErrorNotice message="Die Ordner konnten nicht geladen werden." report={pinned} testId="n" noHandoffReason="unit test" />
      <ErrorNotice message="Die Ordner konnten nicht geladen werden." report={local} testId="local" noHandoffReason="unit test" />
    </>)
    act(() => { setGatewayConnected(false) })
    expect(screen.queryByTestId('n')).toBeNull()
    expect(screen.getByTestId('local')).toBeInTheDocument()
  })

  it('keeps notices while offline in a window with no band (a popout or embed)', () => {
    unmountBand()
    gatewayFailed('Could not load the artifact library')
    render(notice('Could not load the artifact library'))
    act(() => { setGatewayConnected(false) })
    expect(screen.getByTestId('n')).toHaveTextContent('Could not load the artifact library')
    act(() => { unmountBand = registerOfflineBand() })
    expect(screen.queryByTestId('n')).toBeNull()
  })

  it('draws nothing for a gateway notice that mounts while offline', () => {
    act(() => { setGatewayConnected(false) })
    gatewayFailed('Could not load folders')
    render(notice('Could not load folders'))
    expect(screen.queryByTestId('n')).toBeNull()
  })

  it('does not replay a hidden notice on reconnect, and shows it when its failure is recorded again', () => {
    gatewayFailed('Could not load folders')
    render(notice('Could not load folders'))
    act(() => { setGatewayConnected(false) })
    act(() => { setGatewayConnected(true) })
    expect(screen.queryByTestId('n')).toBeNull()
    act(() => { vi.advanceTimersByTime(1_000) })
    act(() => { recordError({ source: 'api', message: 'Could not load folders', status: 500, endpoint: '/api/folders' }) })
    expect(screen.getByTestId('n')).toHaveTextContent('Could not load folders')
  })

  it('shows a hidden notice at once when its fresh report arrives with the re-render', () => {
    gatewayFailed('Git status failed')
    const { rerender } = render(<ErrorNotice message="Git status failed" testId="n" noHandoffReason="unit test" />)
    act(() => { setGatewayConnected(false) })
    expect(screen.queryByTestId('n')).toBeNull()
    act(() => { setGatewayConnected(true) })
    act(() => { vi.advanceTimersByTime(1_000) })
    // Recorded before the host re-renders with it: the subscription saw the old prop.
    const fresh = recordError({ source: 'api', message: 'Git status failed', status: 500, endpoint: '/api/git/status' })
    rerender(<ErrorNotice message="Git status failed" report={fresh} testId="n" noHandoffReason="unit test" />)
    expect(screen.getByTestId('n')).toHaveTextContent('Git status failed')
  })

  it('shows a hidden notice still mounted when the re-read window ends', () => {
    gatewayFailed('Could not load folders')
    render(notice('Could not load folders'))
    act(() => { setGatewayConnected(false) })
    act(() => { setGatewayConnected(true) })
    act(() => { vi.advanceTimersByTime(OUTAGE_REREAD_MS - 1) })
    expect(screen.queryByTestId('n')).toBeNull()
    act(() => { vi.advanceTimersByTime(1) })
    expect(screen.getByTestId('n')).toBeInTheDocument()
  })

  it('hides a retry drawn beside a gateway notice exactly as long as the notice', () => {
    gatewayFailed('Could not load folders')
    render(<>{notice('Could not load folders')}<OnlineOnly message="Could not load folders"><button type="button">Retry</button></OnlineOnly></>)
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    act(() => { setGatewayConnected(false) })
    expect(screen.queryByTestId('n')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    // Back online, the notice waits for its re-read; so does its Retry.
    act(() => { setGatewayConnected(true) })
    expect(screen.queryByTestId('n')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    act(() => { vi.advanceTimersByTime(1) })
    act(() => { recordError({ source: 'api', message: 'Could not load folders', status: 500, endpoint: '/api/folders' }) })
    expect(screen.getByTestId('n')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('keeps a retry beside a local notice while offline, as the notice stays', () => {
    render(<>
      <ErrorNotice message="Pick a file first." testId="local" noHandoffReason="unit test" />
      <OnlineOnly message="Pick a file first."><button type="button">Retry</button></OnlineOnly>
    </>)
    act(() => { setGatewayConnected(false) })
    expect(screen.getByTestId('local')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('shows a new failure after the reconnect at once', () => {
    gatewayFailed('Could not load folders')
    const { rerender } = render(notice('Could not load folders'))
    act(() => { setGatewayConnected(false) })
    expect(screen.queryByTestId('n')).toBeNull()
    act(() => { setGatewayConnected(true) })
    rerender(notice('Folder name already taken'))
    expect(screen.getByTestId('n')).toHaveTextContent('Folder name already taken')
  })
})
