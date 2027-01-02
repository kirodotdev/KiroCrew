/**
 * The branding answer carries `dashboard.instance_label`. Its query never goes
 * stale on its own, so the `instance_label` refresh frame the gateway pushes when the
 * label changes is what brings a new label to an open dashboard without a
 * reload, including one that lands while the page's first read is still out.
 * Each socket's first frame (`useWebSocket`), a reconnect's included, reads it
 * again, for a frame sent while no socket of this tab was registered.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor, act } from '@testing-library/react'
import { Provider } from 'react-redux'
import { focusManager, onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'

const { brandingMock } = vi.hoisted(() => ({ brandingMock: vi.fn() }))
vi.mock('../../api/client', () => ({
  api: { branding: brandingMock, getCredentialRedaction: () => new Promise(() => {}) },
}))

import { registerRecoverableQueryClient, refetchQueriesThatNeverLoaded } from '../../api/queryClient'
import { claimOutageBanner, noteTransportRejection, outageInProgress } from '../../api/transportHealth'
import BrandingRefreshNotice from '../../components/BrandingRefreshNotice'
import { parseHostModel } from '../../components/EmbeddedHostBridge'
import { setHostModel } from '../../store/instancesSlice'
import { createTestStore } from '../../test/helpers'
import { BrandingProvider, useBranding } from '../useBranding'
import { invalidateRefreshQueries, refreshBranding, TURN_END_CRON_REFRESH_MS } from './serverState'

const answer = (instance_label: string) => ({ bot_name: 'Kiro Crew', instance_label, avatar: '/logo.png' })

function Label() {
  const { instanceLabel, localName } = useBranding()
  return (
    <>
      <span data-testid="label">{instanceLabel || '(none)'}</span>
      <span data-testid="local-name">{localName || '(none)'}</span>
    </>
  )
}

let qc: QueryClient
let store: ReturnType<typeof createTestStore>
afterEach(() => {
  qc.clear()
  localStorage.clear()
  brandingMock.mockReset()
})

function mount() {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  store = createTestStore()
  render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <BrandingProvider><Label /><BrandingRefreshNotice /></BrandingProvider>
      </QueryClientProvider>
    </Provider>,
  )
}

describe('the label this origin cached', () => {
  it('titles the tab before the read answers, but names no destination', async () => {
    // A forwarded address another gateway served before, under its own label.
    localStorage.setItem('mc-instance-label', 'Old box')
    let answerFirst: (v: ReturnType<typeof answer>) => void = () => {}
    brandingMock.mockReturnValueOnce(new Promise(resolve => { answerFirst = resolve }))
    mount()
    expect(screen.getByTestId('label')).toHaveTextContent('Old box')
    expect(screen.getByTestId('local-name')).toHaveTextContent('(none)')
    await act(async () => { answerFirst(answer('Mac')) })
    await waitFor(() => expect(screen.getByTestId('local-name')).toHaveTextContent('Mac'))
    expect(screen.getByTestId('label')).toHaveTextContent('Mac')
  })
})

describe('the notice for a failed re-read', () => {
  const notice = () => screen.queryByTestId('branding-refresh-notice')
  const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
  const fakeTimers = () => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] })
  afterEach(() => { vi.useRealTimers() })

  it('shows once per run of failures, stays dismissed through the retries and leaves on success', async () => {
    brandingMock.mockResolvedValueOnce(answer('Mac'))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
    expect(notice()).toBeNull()
    fakeTimers()
    brandingMock.mockRejectedValue(new Error('502 Bad Gateway'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await pass(1_000)
    const first = notice()
    expect(first).toHaveAttribute('role', 'status')
    expect(first).toHaveTextContent('Couldn\'t refresh the name "Mac". Retrying.')
    // The label read last stays. A retry that fails too leaves the same element,
    // so a screen reader is not told again.
    expect(screen.getByTestId('label')).toHaveTextContent('Mac')
    const reads = brandingMock.mock.calls.length
    await pass(30_000)
    expect(brandingMock.mock.calls.length).toBeGreaterThan(reads)
    expect(notice()).toBe(first)

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(notice()).toBeNull()
    await pass(60_000)
    expect(notice()).toBeNull()

    // A success ends the run, so the next failure is told, and its success clears it.
    brandingMock.mockResolvedValue(answer('Mac'))
    await pass(30_000)
    brandingMock.mockRejectedValue(new Error('502 Bad Gateway'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await pass(1_000)
    expect(notice()).not.toBeNull()
    brandingMock.mockResolvedValue(answer('Studio'))
    await pass(30_000)
    expect(notice()).toBeNull()
    expect(screen.getByTestId('label')).toHaveTextContent('Studio')
  })

  it.each([['a label', 'Mac'], ['no label', '']])(
    'leaves a failed re-read to the 30s poll when an outage ends, with %s', async (_label, label) => {
    brandingMock.mockResolvedValueOnce(answer(label))
    mount()
    await waitFor(() => expect(qc.getQueryData(['branding'])).toBeDefined())
    fakeTimers()
    registerRecoverableQueryClient(qc)
    brandingMock.mockRejectedValue(new Error('502 Bad Gateway'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await pass(1_000)
    expect(qc.getQueryState(['branding'])?.status).toBe('error')
    expect(brandingMock).toHaveBeenCalledTimes(2)
    // What the ConnectionBanner runs each time a health probe gets through. A re-read
    // here, refused again, would bring the banner back every two seconds.
    for (let probe = 0; probe < 5; probe += 1) {
      act(() => refetchQueriesThatNeverLoaded())
      await pass(2_000)
    }
    expect(brandingMock).toHaveBeenCalledTimes(2)
    brandingMock.mockResolvedValue(answer('Studio'))
    await pass(20_000)
    expect(brandingMock).toHaveBeenCalledTimes(3)
    expect(screen.getByTestId('label')).toHaveTextContent('Studio')
    expect(notice()).toBeNull()
  })

  it('shows for a new run even when the success before it was never drawn', async () => {
    brandingMock.mockResolvedValueOnce(answer('Mac')).mockRejectedValueOnce(new Error('502 Bad Gateway'))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await waitFor(() => expect(notice()).not.toBeNull())
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(notice()).toBeNull()
    // Answered and failed again inside one `act`, so React draws only the failure.
    brandingMock.mockResolvedValueOnce(answer('Mac')).mockRejectedValueOnce(new Error('502 Bad Gateway'))
    await act(async () => {
      await qc.refetchQueries({ queryKey: ['branding'] })
      await qc.refetchQueries({ queryKey: ['branding'] })
    })
    // React Query tells its readers on a timer, which can fire after the `act`.
    await waitFor(() => expect(notice()).not.toBeNull())
  })

  it('stays silent with no label set, however often the re-read fails', async () => {
    brandingMock.mockResolvedValueOnce(answer(''))
    mount()
    await waitFor(() => expect(qc.getQueryData(['branding'])).toBeDefined())
    fakeTimers()
    brandingMock.mockRejectedValue(new Error('502 Bad Gateway'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await pass(100_000)
    expect(brandingMock.mock.calls.length).toBeGreaterThan(3)
    expect(qc.getQueryState(['branding'])?.status).toBe('error')
    expect(notice()).toBeNull()
    // The label is still picked up, and from then on a failure is told.
    brandingMock.mockResolvedValue(answer('Mac'))
    await pass(30_000)
    expect(screen.getByTestId('label')).toHaveTextContent('Mac')
    brandingMock.mockRejectedValue(new Error('502 Bad Gateway'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await pass(1_000)
    expect(notice()).toHaveTextContent('Couldn\'t refresh the name "Mac". Retrying.')
  })

  it('tells a label that was removed while the re-read fails, since the old name is still on screen', async () => {
    brandingMock.mockResolvedValueOnce(answer('Mac')).mockRejectedValueOnce(new Error('502 Bad Gateway')).mockResolvedValue(answer(''))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await waitFor(() => expect(notice()).toHaveTextContent('"Mac"'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await waitFor(() => expect(notice()).toBeNull())
    expect(screen.getByTestId('label')).toHaveTextContent('(none)')
  })

  it("says so for the hub in a remote crew's pane, once per run of the hub's failures", async () => {
    brandingMock.mockResolvedValue(answer('Studio box'))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Studio box'))
    const hub = () => screen.queryByTestId('hub-branding-refresh-notice')
    const relay = (localLabelStaleSince: number, localLabel = 'Mac') => act(() => {
      store.dispatch(setHostModel(parseHostModel({ type: 'mc-host-model', v: 1, tabs: [], localLabel, localLabelStaleSince })))
    })
    relay(0)
    expect(hub()).toBeNull()
    relay(1_000)
    expect(hub()).toHaveTextContent('Couldn\'t refresh the name "Mac". Retrying.')
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    relay(1_000)
    expect(hub()).toBeNull()
    // The hub read it and failed again.
    relay(2_000)
    expect(hub()).not.toBeNull()
    // A hub with no label has no name to doubt.
    relay(3_000, '')
    expect(hub()).toBeNull()
    relay(4_000)
    expect(hub()).not.toBeNull()
    relay(0)
    expect(hub()).toBeNull()
    expect(notice()).toBeNull()
  })

  it.each([['never served a label', ''], ['served one before, maybe for another gateway', 'Old box']])(
    'stays silent while a first read keeps failing, on an address that %s', async (_address, cached) => {
    if (cached) localStorage.setItem('mc-instance-label', cached)
    fakeTimers()
    brandingMock.mockRejectedValue(new Error('504 Gateway Timeout'))
    mount()
    // The first read, its quick retries after 1s, 2s and 4s, then one every 30s.
    await pass(8_000)
    expect(brandingMock).toHaveBeenCalledTimes(4)
    await pass(60_000)
    expect(brandingMock).toHaveBeenCalledTimes(6)
    expect(notice()).toBeNull()
    brandingMock.mockResolvedValue(answer('Mac'))
    await pass(30_000)
    expect(screen.getByTestId('local-name')).toHaveTextContent('Mac')
    expect(notice()).toBeNull()
  })

  it('leaves a re-read that fails with the whole gateway down to the connection banner', async () => {
    brandingMock.mockResolvedValueOnce(answer('Mac'))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
    fakeTimers()
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    const release = claimOutageBanner()
    try {
      brandingMock.mockImplementation(async () => {
        const down = new TypeError('Failed to fetch')
        noteTransportRejection('/api/dashboard/branding', down, Date.now())
        throw down
      })
      act(() => invalidateRefreshQueries(qc, ['instance_label']))
      await pass(40_000)
      expect(brandingMock.mock.calls.length).toBeGreaterThan(2)
      expect(qc.getQueryState(['branding'])?.status).toBe('error')
      expect(outageInProgress()).not.toBe(0)
      expect(notice()).toBeNull()
    } finally {
      act(() => release())
    }
  })
})

describe('the instance label on an open dashboard', () => {
  it('follows an instance_label refresh frame', async () => {
    brandingMock.mockResolvedValueOnce(answer('')).mockResolvedValueOnce(answer('Mac'))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('(none)'))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
  })

  it('follows a frame that lands while the first read is still out', async () => {
    // The first read began before the label was written, so it answers the old one.
    let answerFirst: (v: ReturnType<typeof answer>) => void = () => {}
    brandingMock
      .mockReturnValueOnce(new Promise(resolve => { answerFirst = resolve }))
      .mockResolvedValueOnce(answer('Mac'))
    mount()
    await waitFor(() => expect(brandingMock).toHaveBeenCalledTimes(1))
    act(() => invalidateRefreshQueries(qc, ['instance_label']))
    await act(async () => { answerFirst(answer('')) })
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
    expect(brandingMock).toHaveBeenCalledTimes(2)
  })

  it('is not re-read by a turn-end frame, which cannot carry a label change', async () => {
    // Every label write is announced with an `instance_label` frame of its own.
    brandingMock.mockResolvedValue(answer('Mac'))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
    // No read is out, so a re-read would call the query function inside the
    // frame's own synchronous `act`: the count is read right after it.
    // Two turn ends: the second is held, so the window's closing re-read is owed
    // and runs when the timer below fires.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    try {
      act(() => invalidateRefreshQueries(qc, ['turn_end']))
      act(() => invalidateRefreshQueries(qc, ['turn_end']))
      act(() => invalidateRefreshQueries(qc, ['crons']))
      const windowEnd = vi.spyOn(qc, 'invalidateQueries')
      act(() => { vi.advanceTimersByTime(TURN_END_CRON_REFRESH_MS + 1) })
      expect(windowEnd).toHaveBeenCalled()
      windowEnd.mockRestore()
    } finally {
      vi.useRealTimers()
    }
    expect(brandingMock).toHaveBeenCalledTimes(1)
    // The control: the same synchronous read sees the re-read a full refresh makes.
    act(() => invalidateRefreshQueries(qc, []))
    expect(brandingMock).toHaveBeenCalledTimes(2)
  })

  it.each([['shown', true], ['hidden', false]])(
    'follows an instance_label frame whose re-read failed in a %s tab, once the gateway answers again', async (_tab, focused) => {
    // The socket stays up through an HTTP outage, so no reconnect re-reads it.
    brandingMock.mockResolvedValueOnce(answer(''))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('(none)'))
    focusManager.setFocused(focused)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] })
    try {
      brandingMock.mockReset()
      // The read fails once and settles: a retry of its own would pause in a hidden tab.
      brandingMock.mockRejectedValue(new Error('502 Bad Gateway'))
      act(() => invalidateRefreshQueries(qc, ['instance_label']))
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
      expect(brandingMock).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('label')).toHaveTextContent('(none)')
      brandingMock.mockResolvedValue(answer('Mac'))
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
      expect(screen.getByTestId('label')).toHaveTextContent('Mac')
      // Answered, the poll stops.
      const reads = brandingMock.mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(120_000) })
      expect(brandingMock).toHaveBeenCalledTimes(reads)
    } finally {
      focusManager.setFocused(undefined)
      vi.useRealTimers()
    }
  })

  it('recovers a first read that failed in a hidden tab, without the tab being shown', async () => {
    focusManager.setFocused(false)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] })
    try {
      brandingMock.mockRejectedValueOnce(new Error('502 Bad Gateway')).mockResolvedValue(answer('Mac'))
      mount()
      await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
      expect(screen.getByTestId('label')).toHaveTextContent('Mac')
      expect(brandingMock).toHaveBeenCalledTimes(2)
    } finally {
      focusManager.setFocused(undefined)
      vi.useRealTimers()
    }
  })

  it('follows a label set while the browser says it is offline, without the tab being shown', async () => {
    // The browser can say so while a gateway on this computer still answers.
    brandingMock.mockResolvedValueOnce(answer('')).mockResolvedValue(answer('Mac'))
    mount()
    await waitFor(() => expect(qc.getQueryData(['branding'])).toBeDefined())
    focusManager.setFocused(false)
    onlineManager.setOnline(false)
    try {
      act(() => invalidateRefreshQueries(qc, ['instance_label']))
      await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
    } finally {
      onlineManager.setOnline(true)
      focusManager.setFocused(undefined)
    }
  })

  it("follows the re-read a socket's first frame makes", async () => {
    // The page read the old label; the socket registered after the new one was written.
    brandingMock.mockResolvedValueOnce(answer('')).mockResolvedValueOnce(answer('Mac'))
    mount()
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('(none)'))
    act(() => refreshBranding(qc))
    await waitFor(() => expect(screen.getByTestId('label')).toHaveTextContent('Mac'))
  })
})
