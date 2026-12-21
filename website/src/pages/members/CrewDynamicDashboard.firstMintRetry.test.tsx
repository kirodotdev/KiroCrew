// @vitest-environment jsdom
/**
 * A FIRST DOCUMENT THAT FAILED TO MINT IS MINTED AGAIN BY THE NEXT GOOD READ.
 *
 * When the tab's first sandbox-doc POST fails there is no document to keep, so the
 * tab shows "This dashboard could not be drawn." A later read of the same page builds
 * no new srcdoc, so that read, which shows the gateway answers, must mint again by
 * itself rather than wait for Try again (#56493). The real `useSandboxDoc` runs
 * here; only the api calls are stubbed.
 */
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { defaultScheduler, notifyManager, type QueryClient } from '@tanstack/react-query'
import { api, type DashboardManifest } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { MINT_PENDING_CEILING_MS } from '../../hooks/useSandboxDoc'
import { renderWithProviders } from '../../test/helpers'
import CrewDynamicDashboard from './CrewDynamicDashboard'

vi.mock('../../hooks/websocket/dashboardFields', () => ({
  subscribeDashboardFields: () => () => {},
}))

const MANIFEST = { id: 'atlas-tree', version: 1, title: 'Tree', fields: [] } as unknown as DashboardManifest
const TARGET = { kind: 'member', slug: 'atlas', member: 'Atlas' } as const
const DASHBOARD_KEY = ['member-dashboard', 'atlas']
const BAND_TEXT = 'This dashboard could not be drawn.'

const PAGE = {
  instance_version: 1,
  template: { id: 'atlas-tree', version: 1 },
  html: '<!doctype html><p>stored</p>',
  rendered_html: '<!doctype html><p>page</p>',
  manifest: MANIFEST,
  state: 'live' as const,
}

/** Mount the tab on a page that reads fine. */
function mountTab() {
  // The re-mint rides React Query's scheduler; as microtasks, the read's own act settles it.
  notifyManager.setScheduler(queueMicrotask)
  const read = vi.spyOn(api, 'memberDashboard').mockResolvedValue(PAGE)
  const { queryClient } = renderWithProviders(<CrewDynamicDashboard target={TARGET} displayName="Atlas" />)
  return { read, queryClient }
}

/** One later read of the same page, as the tab's fallback poll makes, landed. */
async function laterRead(queryClient: QueryClient, read: ReturnType<typeof mountTab>['read']) {
  // On a busy machine the band can show before React runs the effects of the render that
  // drew it, and this read settles in microtasks. One task first lets those effects run,
  // so the hook that waits for a later read has subscribed.
  await act(async () => { await new Promise<void>((resolve) => { setTimeout(resolve, 0) }) })
  const before = read.mock.calls.length
  await act(async () => {
    await queryClient.invalidateQueries({ queryKey: DASHBOARD_KEY })
  })
  expect(read.mock.calls.length).toBeGreaterThan(before)
}

describe('a Dashboard tab whose first document did not mint', () => {
  afterEach(() => {
    notifyManager.setScheduler(defaultScheduler)
    vi.restoreAllMocks()
  })

  it('mints it again once a later read succeeds, and draws the page', async () => {
    const mint = vi.spyOn(api, 'sandboxDocUrl')
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValue({ url: '/sandbox-doc/after' })
    const { read, queryClient } = mountTab()
    expect(await screen.findByTestId('crew-dashboard-mint-error')).toHaveTextContent(BAND_TEXT)
    await laterRead(queryClient, read)
    await waitFor(() => expect(mint).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('crew-dashboard-mint-error-band')).toBeNull())
    expect(screen.getByTestId('crew-dashboard-iframe')).toHaveAttribute('src', '/sandbox-doc/after')
  })

  it('does not mint a too-large document again, since the same document cannot pass', async () => {
    const mint = vi.spyOn(api, 'sandboxDocUrl')
      .mockRejectedValue(new ApiError(413, 'document too large', '{"error": "document too large", "code": "too_large"}'))
    const { read, queryClient } = mountTab()
    expect(await screen.findByTestId('crew-dashboard-mint-error')).toHaveTextContent(BAND_TEXT)
    await laterRead(queryClient, read)
    expect(mint).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('crew-dashboard-mint-error-band')).toBeInTheDocument()
  })

  it('leaves a mint that outlived its wait in flight, and mints again only once it has failed', async () => {
    // Only the hook's ceiling is a setTimeout this case waits out.
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    let fail: () => void = () => {}
    const mint = vi.spyOn(api, 'sandboxDocUrl')
      .mockImplementationOnce(() => new Promise<{ url: string }>((_resolve, reject) => {
        fail = () => reject(new TypeError('Failed to fetch'))
      }))
      .mockResolvedValue({ url: '/sandbox-doc/after' })
    const { read, queryClient } = mountTab()
    await waitFor(() => expect(mint).toHaveBeenCalledTimes(1))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MINT_PENDING_CEILING_MS)
    })
    expect(screen.getByTestId('crew-dashboard-mint-error')).toHaveTextContent(BAND_TEXT)
    // Still out: a read now must not throw away a document that may yet land.
    await laterRead(queryClient, read)
    expect(mint).toHaveBeenCalledTimes(1)
    await act(async () => fail())
    await laterRead(queryClient, read)
    await waitFor(() => expect(mint).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('crew-dashboard-mint-error-band')).toBeNull())
  })

  it('keeps the mint a Try again started when a read queued its re-mint before the press', async () => {
    let land: (value: { url: string }) => void = () => {}
    const mint = vi.spyOn(api, 'sandboxDocUrl')
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockImplementationOnce(() => new Promise<{ url: string }>((resolve) => { land = resolve }))
      .mockResolvedValue({ url: '/sandbox-doc/duplicate' })
    const { read, queryClient } = mountTab()
    expect(await screen.findByTestId('crew-dashboard-mint-error')).toHaveTextContent(BAND_TEXT)
    // Held, so the re-mint the later read queues has not run when the reader presses.
    const held: Array<() => void> = []
    notifyManager.setScheduler((callback) => { held.push(callback) })
    await laterRead(queryClient, read)
    const band = screen.getByTestId('crew-dashboard-mint-error-band')
    fireEvent.click(within(band).getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(mint).toHaveBeenCalledTimes(2))
    notifyManager.setScheduler(queueMicrotask)
    await act(async () => { held.splice(0).forEach((callback) => callback()) })
    await act(async () => land({ url: '/sandbox-doc/manual' }))
    await waitFor(() => expect(screen.queryByTestId('crew-dashboard-mint-error-band')).toBeNull())
    expect(mint).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('crew-dashboard-iframe')).toHaveAttribute('src', '/sandbox-doc/manual')
  })
})
