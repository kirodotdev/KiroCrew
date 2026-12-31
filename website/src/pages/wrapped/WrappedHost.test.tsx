import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { WrappedUsageCard } from './WrappedHost'
import { LazyWrappedHost, WrappedBanner } from './WrappedBanner'
import { openWrapped, type WrappedData } from './wrappedData'
import { sendErrorToChat } from '../../utils/errorReport'
import { i18nT } from '../../i18n/t'

// html-to-image needs a canvas jsdom does not have; the export is stood in for.
const toBlobMock = vi.fn(async () => new Blob(['png-bytes'], { type: 'image/png' }))
vi.mock('html-to-image', () => ({ toBlob: (...args: unknown[]) => toBlobMock(...args) }))

// Export-dependent waits: opening the sheet runs a 300 ms preparation timer, then
// shareFiles() -> nodeToBlob() -> a dynamic import('html-to-image'), so a loaded
// worker can pass the 1,000 ms default. Every wait behind that chain takes this.
const EXPORT_CHAIN = { timeout: 5000 }
const DATA: WrappedData = {
  year: 2026,
  turns: 120,
  hours: 48.4,
  credits: 900,
  on_their_own: 30,
  on_their_own_share: 0.25,
  models: [
    { model: 'claude-opus-4.5', turns: 90, share: 0.75 },
    { model: '', turns: 30, share: 0.25 },
  ],
  busiest_day: '2026-03-03',
  busiest_sessions: 12,
  usual_sessions: 4,
  weekly_hours: Array.from({ length: 53 }, (_, i) => (i % 5)),
}

const usageWrapped = vi.fn(async (): Promise<WrappedData> => DATA)
/** Every destination permitted, as a policy without a `sites` list answers. */
const ALL_SITES = ['x', 'linkedin', 'instagram', 'native']
const dashboardConfig = vi.fn(async (): Promise<Record<string, unknown>> => ({
  social_share_enabled: true,
  social_share_sites: ALL_SITES,
}))
const kirocrewConfig = vi.fn(async (): Promise<Record<string, unknown>> => ({ agent: { acp_backend: 'kas' } }))
vi.mock('../../api/client', async (orig) => {
  const real = await orig<typeof import('../../api/client')>()
  return {
    ...real,
    api: {
      ...real.api,
      usageWrapped: () => usageWrapped(),
      dashboardConfig: () => dashboardConfig(),
      kirocrewConfig: () => kirocrewConfig(),
    },
  }
})

// The hand-off's navigation to /chat is stood in for; it reports a staged prompt.
vi.mock('../../utils/errorReport', async (orig) => {
  const real = await orig<typeof import('../../utils/errorReport')>()
  return { ...real, sendErrorToChat: vi.fn(() => true) }
})

// Whether the page runs in the desktop shell, read at each tap: a browser
// unless a test says otherwise.
const electronEnv = vi.hoisted(() => ({ isElectron: false }))
vi.mock('../../lib/electron', async (orig) => {
  const real = await orig<typeof import('../../lib/electron')>()
  return { ...real, get isElectron() { return electronEnv.isElectron } }
})

/** A stand-in for the tab `window.open` reserves inside the tap. */
const fakeTab = () => ({ close: vi.fn(), opener: {} as unknown, location: { href: '' } })

// The host as the shell mounts it: loaded on the first open, which it then shows.
const renderAll = () => renderWithProviders(
  <>
    <LazyWrappedHost />
    <WrappedBanner />
    <WrappedUsageCard />
  </>,
)

describe('Wrapped', () => {
  const origShare = Object.getOwnPropertyDescriptor(navigator, 'share')
  const origCanShare = Object.getOwnPropertyDescriptor(navigator, 'canShare')

  beforeEach(() => {
    localStorage.clear()
    // A reset, not a clear: a test's leftover `...Once` answer must not reach
    // the next one. The reset keeps the vi.fn(impl) default PNG.
    toBlobMock.mockReset()
    vi.mocked(sendErrorToChat).mockClear()
    electronEnv.isElectron = false
    usageWrapped.mockReset().mockResolvedValue(DATA)
    dashboardConfig.mockReset()
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ALL_SITES })
    kirocrewConfig.mockReset().mockResolvedValue({ agent: { acp_backend: 'kas' } })
    URL.createObjectURL = vi.fn(() => 'blob:mock')
    URL.revokeObjectURL = vi.fn()
  })
  afterEach(() => {
    vi.restoreAllMocks()
    for (const [name, desc] of [['share', origShare], ['canShare', origCanShare]] as const) {
      if (desc) Object.defineProperty(navigator, name, desc)
      else delete (navigator as unknown as Record<string, unknown>)[name]
    }
  })

  it('shows the banner once, and opening it starts the story', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))

    expect(screen.queryByTestId('wrapped-open')).toBeNull()
    expect(await screen.findByRole('dialog')).toHaveTextContent('2026')
    // The host marks the banner seen in its mount effect, which can run after the
    // dialog is drawn: wait for the write, not for the next tick.
    await waitFor(() => expect(localStorage.getItem('kirocrew.wrapped.seen')).toBe('2026'))
  })

  it('does not show the banner again once it was seen', async () => {
    localStorage.setItem('kirocrew.wrapped.seen', '2026')
    renderAll()
    await screen.findByTestId('wrapped-usage-share')

    expect(screen.queryByTestId('wrapped-open')).toBeNull()
  })

  it('reads no totals on a page whose banner was already seen and where Wrapped is closed', async () => {
    localStorage.setItem('kirocrew.wrapped.seen', '2026')
    const { queryClient } = renderWithProviders(<><LazyWrappedHost /><WrappedBanner /></>)
    // Flush the mount effects, where a query that is enabled starts its fetch.
    await act(async () => {})

    expect(queryClient.getQueryState(['wrapped', 2026])?.fetchStatus ?? 'idle').toBe('idle')
    expect(usageWrapped).not.toHaveBeenCalled()
    expect(screen.queryByTestId('wrapped-open')).toBeNull()
  })

  it('reads the totals once Wrapped is opened on a page whose banner was already seen', async () => {
    localStorage.setItem('kirocrew.wrapped.seen', '2026')
    renderWithProviders(<><LazyWrappedHost /><WrappedBanner /></>)
    await act(async () => { openWrapped({ view: 'story' }) })

    expect(await screen.findByRole('dialog')).toHaveTextContent('2026')
    expect(usageWrapped).toHaveBeenCalledTimes(1)
  })

  it('draws no share control while the share policy is off', async () => {
    dashboardConfig.mockResolvedValue({ social_share_enabled: false, social_share_sites: [] })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    await screen.findByRole('dialog')
    await act(async () => { await dashboardConfig.mock.results.at(-1)?.value })

    expect(screen.queryByTestId('wrapped-card-share')).toBeNull()
    expect(screen.queryByTestId('wrapped-usage-share')).toBeNull()
  })

  it('unticking a stat takes it off the summary image', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    const sheet = await screen.findByRole('dialog', { name: /2026/ })

    expect(sheet).toHaveTextContent('Claude Opus 4.5')
    fireEvent.click(within(sheet).getByRole('checkbox', { name: /top model/i }))

    expect(sheet).not.toHaveTextContent('Claude Opus 4.5')
  })

  it('with a share panel and a restricted policy, Share offers only permitted intents and local copy', async () => {
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    const share = vi.fn()
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    expect(screen.queryByTestId('wrapped-copy')).toBeNull()
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))

    const menu = await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)
    expect(within(menu).getByText('X')).toBeInTheDocument()
    expect(within(menu).queryByText('LinkedIn')).toBeNull()
    expect(within(menu).queryByText('Instagram')).toBeNull()
    expect(within(menu).getByTestId('wrapped-copy')).toHaveRole('menuitem')
    expect(share).not.toHaveBeenCalled()
  })

  it('keeps the device panel shut while the policy lists every site but native', async () => {
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x', 'linkedin', 'instagram'] })
    const share = vi.fn()
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))

    const menu = await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)
    expect(within(menu).getByText('X')).toBeInTheDocument()
    expect(within(menu).getByText('LinkedIn')).toBeInTheDocument()
    expect(within(menu).getByText('Instagram')).toBeInTheDocument()
    expect(share).not.toHaveBeenCalled()
  })

  it('keeps the device panel shut when native is listed but X and LinkedIn are not', async () => {
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['instagram', 'native'] })
    const share = vi.fn(async () => {})
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))

    const menu = await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)
    expect(within(menu).queryByText('X')).toBeNull()
    expect(within(menu).getByText('Instagram')).toBeInTheDocument()
    expect(share).not.toHaveBeenCalled()
  })

  it('opens the device panel when the policy lists every site', async () => {
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ALL_SITES })
    const share = vi.fn(async () => {})
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))

    expect(share).toHaveBeenCalledOnce()
  })

  it('omits hours from the shared caption when Hours is unticked', async () => {
    const share = vi.fn()
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    fireEvent.click(await screen.findByRole('checkbox', { name: /hours worked/i }))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    await waitFor(() => expect(share).toHaveBeenCalledOnce(), EXPORT_CHAIN)
    expect(share.mock.calls[0][0].text).toContain('2026')
    expect(share.mock.calls[0][0].text).not.toMatch(/48|hours?/i)
  })

  it('on a share-panel device, the tap reaches navigator.share with no network read in between', async () => {
    const share = vi.fn(async () => {})
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    const readsBefore = dashboardConfig.mock.calls.length
    fireEvent.click(screen.getByTestId('wrapped-share'))

    // Called in the same task as the tap, not after an await.
    expect(share).toHaveBeenCalledOnce()
    expect((share.mock.calls[0] as unknown as [{ files: File[] }])[0].files).toHaveLength(1)
    expect(await screen.findByRole('status', {}, EXPORT_CHAIN)).toBeInTheDocument()
    expect(dashboardConfig.mock.calls.length).toBe(readsBefore)
  })

  it('re-reads the policy on a mode change, and a restricted one keeps the device panel shut', async () => {
    const share = vi.fn()
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    fireEvent.click(screen.getByRole('button', { name: /all 5 cards/i }))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))

    expect(await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)).toBeInTheDocument()
    expect(share).not.toHaveBeenCalled()
  })

  it('does not open a site revoked during export', async () => {
    const tab = fakeTab()
    const open = vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    const site = await screen.findByRole('menuitem', { name: 'X' })
    await waitFor(() => expect(site).toBeEnabled(), EXPORT_CHAIN)
    toBlobMock.mockImplementationOnce(async () => {
      dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: [] })
      return new Blob(['png'], { type: 'image/png' })
    })
    fireEvent.click(site)
    // The tab is reserved inside the tap, then closed once the policy says no.
    expect(open).toHaveBeenCalledWith('about:blank', '_blank')
    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(/policy/i)
    expect(tab.close).toHaveBeenCalledOnce()
    expect(tab.location.href).toBe('')
  })

  it('sends a permitted site to its post box in the tab reserved by the tap', async () => {
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    const site = await screen.findByRole('menuitem', { name: 'X' })
    await waitFor(() => expect(site).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(site)

    expect(await screen.findByRole('status', {}, EXPORT_CHAIN)).toHaveTextContent(/X opened/)
    expect(tab.opener).toBeNull()
    expect(tab.location.href).toMatch(/^https:\/\/x\.com\/intent\/post\?text=/)
  })

  it('reports a blocked popup as an error, never as opened', async () => {
    vi.spyOn(window, 'open').mockReturnValue(null)
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    const site = await screen.findByRole('menuitem', { name: 'X' })
    await waitFor(() => expect(site).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(site)

    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(/blocked/i)
    expect(screen.queryByRole('status')).toBeNull()
    expect(toBlobMock).not.toHaveBeenCalled()
  })

  // The desktop shell's main process denies every blank target, so its
  // window.open answers null for a tab no pop-up blocker refused.
  it('in the desktop shell, reserves no blank tab and hands the post box URL to the shell', async () => {
    electronEnv.isElectron = true
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    const site = await screen.findByRole('menuitem', { name: 'X' })
    await waitFor(() => expect(site).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(site)

    expect(await screen.findByRole('status', {}, EXPORT_CHAIN)).toHaveTextContent(/X opened/)
    expect(screen.queryByRole('alert')).toBeNull()
    expect(open).toHaveBeenCalledOnce()
    expect(open).toHaveBeenCalledWith(expect.stringMatching(/^https:\/\/x\.com\/intent\/post\?text=/), '_blank', 'noopener,noreferrer')
  })

  it('in the desktop shell, opens nothing for a site revoked during export', async () => {
    electronEnv.isElectron = true
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    const site = await screen.findByRole('menuitem', { name: 'X' })
    await waitFor(() => expect(site).toBeEnabled(), EXPORT_CHAIN)
    toBlobMock.mockImplementationOnce(async () => {
      dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: [] })
      return new Blob(['png'], { type: 'image/png' })
    })
    fireEvent.click(site)

    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(/policy/i)
    expect(open).not.toHaveBeenCalled()
  })

  it('moves focus into the share sheet on open and back to its trigger on close', async () => {
    renderAll()
    const trigger = await screen.findByTestId('wrapped-usage-share')
    trigger.focus()
    fireEvent.click(trigger)
    const sheet = await screen.findByRole('dialog', { name: /2026/ })
    expect(sheet).toContainElement(document.activeElement as HTMLElement)

    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull(), EXPORT_CHAIN)
    expect(document.activeElement).toBe(trigger)
  })

  it('leaves the credits clause off the hours card on a harness that does not bill in credits', async () => {
    kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    await act(async () => { await kirocrewConfig.mock.results.at(-1)?.value })
    fireEvent.click(await screen.findByTestId('wrapped-next'))

    const story = screen.getByRole('dialog')
    expect(story).toHaveTextContent("That's 2 full days.")
    expect(story).not.toHaveTextContent(/credits/i)
  })

  it('keeps the credits clause on a harness that bills in credits', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    fireEvent.click(await screen.findByTestId('wrapped-next'))

    expect(await screen.findByText(/on 900 Kiro credits/)).toBeInTheDocument()
  })

  it('claims no full day for 5 hours: a credits harness shows only the credits line', async () => {
    usageWrapped.mockResolvedValue({ ...DATA, hours: 5 })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    fireEvent.click(await screen.findByTestId('wrapped-next'))

    const line = await screen.findByText('On 900 Kiro credits.')
    expect(line).toHaveClass('kw-sub')
    expect(screen.getByRole('dialog')).not.toHaveTextContent(/full day/i)
  })

  it('draws no sub line for 5 hours on a harness that does not bill in credits', async () => {
    usageWrapped.mockResolvedValue({ ...DATA, hours: 5 })
    kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    await act(async () => { await kirocrewConfig.mock.results.at(-1)?.value })
    fireEvent.click(await screen.findByTestId('wrapped-next'))

    const story = screen.getByRole('dialog')
    expect(story).not.toHaveTextContent(/full day|credits/i)
    expect(story.querySelector('.kw-sub')).toBeNull()
  })

  it('shows a failed config read inside the story and draws no final-looking sub line on the hours card', async () => {
    kirocrewConfig.mockRejectedValue(new Error('config unreachable'))
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    const story = await screen.findByRole('dialog')

    expect(await within(story).findByRole('alert')).toHaveTextContent('config unreachable')
    fireEvent.click(screen.getByTestId('wrapped-next'))
    expect(story).not.toHaveTextContent("That's 2 full days.")
    expect(story).not.toHaveTextContent(/credits/i)
    expect(story.querySelector('.kw-sub')).toBeNull()
  })

  it('a retry after a failed config read restores the credits clause', async () => {
    kirocrewConfig.mockRejectedValueOnce(new Error('config unreachable'))
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    const story = await screen.findByRole('dialog')
    const alert = await within(story).findByRole('alert')
    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }))
    fireEvent.click(screen.getByTestId('wrapped-next'))

    expect(await screen.findByText(/on 900 Kiro credits/)).toBeInTheDocument()
    expect(within(story).queryByRole('alert')).toBeNull()
  })

  it('says so inside the story and the sheet when a totals refresh fails over cached totals', async () => {
    const { queryClient } = renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    const story = await screen.findByRole('dialog')
    usageWrapped.mockRejectedValue(new Error('totals refresh failed'))
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['wrapped'] }) })

    expect(await within(story).findByRole('alert')).toHaveTextContent('totals refresh failed')
    fireEvent.click(screen.getByTestId('wrapped-card-share'))
    const sheet = await screen.findByRole('dialog', { name: /2026/ })
    expect(await within(sheet).findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent('totals refresh failed')
  })

  it('holds every export that carries the hours card while the config read has failed', async () => {
    kirocrewConfig.mockRejectedValue(new Error('config unreachable'))
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    const sheet = await screen.findByRole('dialog', { name: /2026/ })
    fireEvent.click(within(sheet).getByRole('button', { name: /all 5/i }))

    expect(await within(sheet).findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent('config unreachable')
    expect(screen.getByTestId('wrapped-save-all')).toBeDisabled()
    expect(screen.getByTestId('wrapped-save-row')).toBeDisabled()
    expect(screen.getByTestId('wrapped-share')).toBeDisabled()
    expect(toBlobMock).not.toHaveBeenCalled()
  })

  it('counts 36 hours as 1 full day, not 2', async () => {
    usageWrapped.mockResolvedValue({ ...DATA, hours: 36 })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    fireEvent.click(await screen.findByTestId('wrapped-next'))

    expect(await screen.findByText("That's 1 full day, on 900 Kiro credits.")).toBeInTheDocument()
  })

  it('stops native sharing once the live policy drops native', async () => {
    const share = vi.fn()
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    const { queryClient } = renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    // The governance WebSocket invalidates this query when the policy changes.
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))

    const menu = await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)
    await waitFor(() => expect(within(menu).queryByText('LinkedIn')).toBeNull(), EXPORT_CHAIN)
    expect(share).not.toHaveBeenCalled()
  })

  it('closes the share sheet and hides both entry points after a failed policy refresh', async () => {
    const share = vi.fn()
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    const { queryClient, container } = renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    fireEvent.click(await screen.findByTestId('wrapped-card-share'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)

    dashboardConfig.mockRejectedValue(new Error('Policy unavailable'))
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    expect(queryClient.getQueryState(['dashboardConfig'])?.status).toBe('error')
    await waitFor(() => expect(screen.queryByTestId('wrapped-sheet-close')).toBeNull(), EXPORT_CHAIN)
    expect(screen.queryByTestId('wrapped-card-share')).toBeNull()
    expect(screen.queryByTestId('wrapped-usage-share')).toBeNull()
    expect(share).not.toHaveBeenCalled()
    const storyAlert = within(screen.getByRole('dialog')).getByRole('alert')
    expect(storyAlert).toHaveTextContent('Policy unavailable')
    const usageAlert = within(container).getByRole('alert')
    expect(usageAlert).toHaveTextContent('Policy unavailable')
    expect(within(usageAlert).getByRole('button', { name: 'Ask the agent' })).toBeEnabled()
    fireEvent.click(within(storyAlert).getByRole('button', { name: 'Ask the agent' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  /** Holds every policy read until the test settles it. */
  const holdPolicyReads = () => {
    const held: { resolve: (v: Record<string, unknown>) => void; reject: (e: Error) => void }[] = []
    dashboardConfig.mockImplementation(() => new Promise((resolve, reject) => { held.push({ resolve, reject }) }))
    return {
      resolve: (v: Record<string, unknown>) => { for (const h of held.splice(0)) h.resolve(v) },
      reject: (e: Error) => { for (const h of held.splice(0)) h.reject(e) },
    }
  }

  it('a background policy re-read keeps the sheet and its choices, and Share opens the menu until it settles', async () => {
    const share = vi.fn(async () => {})
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    const { queryClient } = renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    const model = await screen.findByRole('checkbox', { name: /top model/i })
    fireEvent.click(model)
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)

    const reads = holdPolicyReads()
    act(() => { void queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(() => expect(queryClient.getQueryState(['dashboardConfig'])?.fetchStatus).toBe('fetching'))

    expect(screen.getByTestId('wrapped-sheet-close')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: /top model/i })).not.toBeChecked()
    expect(screen.getByRole('dialog', { name: /2026/ })).not.toHaveTextContent('Claude Opus 4.5')
    fireEvent.click(screen.getByTestId('wrapped-share'))
    expect(await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)).toBeInTheDocument()
    expect(share).not.toHaveBeenCalled()

    await act(async () => { reads.resolve({ social_share_enabled: true, social_share_sites: ALL_SITES }) })
    await waitFor(() => expect(queryClient.getQueryState(['dashboardConfig'])?.fetchStatus).toBe('idle'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    expect(screen.queryByTestId('wrapped-share-menu')).toBeNull()
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))

    expect(share).toHaveBeenCalledOnce()
    expect(await screen.findByRole('status', {}, EXPORT_CHAIN)).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: /top model/i })).not.toBeChecked()
  })

  it.each([
    ['settles with sharing off', (r: ReturnType<typeof holdPolicyReads>) => r.resolve({ social_share_enabled: false, social_share_sites: [] })],
    ['fails', (r: ReturnType<typeof holdPolicyReads>) => r.reject(new Error('Policy unavailable'))],
  ])('closes the open sheet once a background policy re-read %s', async (_name, settle) => {
    const { queryClient } = renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    await screen.findByTestId('wrapped-sheet-close')

    const reads = holdPolicyReads()
    act(() => { void queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(() => expect(queryClient.getQueryState(['dashboardConfig'])?.fetchStatus).toBe('fetching'))
    expect(screen.getByTestId('wrapped-sheet-close')).toBeInTheDocument()

    await act(async () => { settle(reads) })
    await waitFor(() => expect(screen.queryByTestId('wrapped-sheet-close')).toBeNull(), EXPORT_CHAIN)
    expect(screen.queryByTestId('wrapped-usage-share')).toBeNull()
  })

  it('reports a failed preparation and lets Share open the menu', async () => {
    const share = vi.fn()
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    toBlobMock.mockRejectedValueOnce(new Error('chunk failed'))
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))

    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent('chunk failed')
    expect(screen.getByTestId('wrapped-share')).toBeEnabled()
    fireEvent.click(screen.getByTestId('wrapped-share'))

    expect(await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)).toBeInTheDocument()
    expect(share).not.toHaveBeenCalled()
  })

  it('reports an export failure without a success toast', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    toBlobMock.mockRejectedValueOnce(new Error('PNG failed'))
    fireEvent.click(screen.getByTestId('wrapped-download'))
    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent('PNG failed')
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('reports a failed usage read on the usage card only', async () => {
    usageWrapped.mockRejectedValue(new Error('Usage unavailable'))
    renderAll()
    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent('Usage unavailable')
    expect(screen.queryByTestId('wrapped-open')).toBeNull()
  })

  it('closes the sheet for good when sharing is withdrawn, and Escape still closes the story', async () => {
    const { queryClient } = renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    fireEvent.click(await screen.findByTestId('wrapped-card-share'))
    await screen.findByTestId('wrapped-sheet-close')

    // The governance WebSocket invalidates this query when the policy changes.
    dashboardConfig.mockResolvedValue({ social_share_enabled: false, social_share_sites: [] })
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(() => expect(screen.queryByTestId('wrapped-sheet-close')).toBeNull(), EXPORT_CHAIN)

    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull(), EXPORT_CHAIN)

    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ALL_SITES })
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await screen.findByTestId('wrapped-usage-share')
    expect(screen.queryByTestId('wrapped-sheet-close')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('an export error handed to the agent closes both the sheet and the story', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    fireEvent.click(await screen.findByTestId('wrapped-card-share'))
    await screen.findByTestId('wrapped-sheet-close')
    toBlobMock.mockRejectedValueOnce(new Error('PNG failed'))
    fireEvent.click(screen.getByTestId('wrapped-download'))
    const alert = await screen.findByRole('alert', {}, EXPORT_CHAIN)
    expect(alert).toHaveTextContent('PNG failed')

    fireEvent.click(within(alert).getByRole('button', { name: 'Ask the agent' }))

    expect(sendErrorToChat).toHaveBeenCalledOnce()
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull(), EXPORT_CHAIN)
    expect(screen.queryByTestId('wrapped-sheet-close')).toBeNull()
  })

  it('with a share panel, Share hands it all five card images', async () => {
    const share = vi.fn(async () => {})
    Object.defineProperty(navigator, 'canShare', { value: () => true, configurable: true })
    Object.defineProperty(navigator, 'share', { value: share, configurable: true })
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-open'))
    for (let i = 0; i < 4; i++) fireEvent.click(await screen.findByTestId('wrapped-next'))
    fireEvent.click(await screen.findByTestId('wrapped-share-all'))
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))

    await waitFor(() => expect(share).toHaveBeenCalledTimes(1), EXPORT_CHAIN)
    const arg = (share.mock.calls[0] as unknown as [{ files: File[] }])[0]
    expect(arg.files.map(f => f.name)).toEqual([1, 2, 3, 4, 5].map(n => `kiro-crew-wrapped-2026-${n}.png`))
    expect(screen.queryByTestId('wrapped-share-menu')).toBeNull()
    // Share never opens the menu here, so both saves stay in the row.
    expect(screen.getByTestId('wrapped-save-all')).toBeEnabled()
    expect(screen.getByTestId('wrapped-save-row')).toBeEnabled()
  })

  /** Opens the sheet on "All 5 cards" with no device share panel. */
  const openAllCards = async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    const sheet = await screen.findByRole('dialog', { name: /2026/ })
    fireEvent.click(within(sheet).getByRole('button', { name: /all 5/i }))
    return sheet
  }
  /** The blob and file name of each download the page started. */
  const downloads = () => {
    const blobs = vi.mocked(URL.createObjectURL).mock.calls.map(c => c[0] as Blob)
    return { blobs, names: clicked.map(a => a.download) }
  }
  let clicked: HTMLAnchorElement[] = []
  beforeEach(() => {
    clicked = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { clicked.push(this) })
  })

  it('saves all five cards as ONE zip download, in order', async () => {
    await openAllCards()
    const save = screen.getByTestId('wrapped-save-all')
    expect(save).toHaveTextContent('Save all 5')
    expect(save).toHaveClass('kw-primary')
    await waitFor(() => expect(save).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(save)

    expect(await screen.findByRole('status', {}, EXPORT_CHAIN)).toHaveTextContent('Saved 5 cards (kiro-crew-wrapped-2026.zip)')
    const { blobs, names } = downloads()
    expect(names).toEqual(['kiro-crew-wrapped-2026.zip'])
    expect(blobs[0].type).toBe('application/zip')
    const text = new TextDecoder('latin1').decode(await blobs[0].arrayBuffer())
    const order = [1, 2, 3, 4, 5].map(n => text.indexOf(`kiro-crew-wrapped-2026-${n}.png`))
    expect(order.every(i => i >= 0)).toBe(true)
    expect([...order].sort((a, b) => a - b)).toEqual(order)
  })

  it('keeps both saves in the row: the Share menu on all 5 cards holds only the sites', async () => {
    await openAllCards()
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    const menu = await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)

    expect(within(menu).getAllByRole('menuitem').map(b => b.textContent)).toEqual(['X', 'LinkedIn', 'Instagram'])
    expect(screen.getAllByTestId('wrapped-save-all')).toHaveLength(1)
  })

  it('draws no Share on all 5 cards when no site is allowed', async () => {
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: [] })
    await openAllCards()
    await waitFor(() => expect(screen.getByTestId('wrapped-save-all')).toBeEnabled(), EXPORT_CHAIN)

    await waitFor(() => expect(screen.queryByTestId('wrapped-share')).toBeNull(), EXPORT_CHAIN)
    expect(screen.getByTestId('wrapped-save-row')).toBeEnabled()
  })

  it('brings Share back on all 5 cards when the live policy permits a site', async () => {
    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: [] })
    const { queryClient } = renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    const sheet = await screen.findByRole('dialog', { name: /2026/ })
    fireEvent.click(within(sheet).getByRole('button', { name: /all 5/i }))
    await waitFor(() => expect(screen.queryByTestId('wrapped-share')).toBeNull(), EXPORT_CHAIN)

    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: ['x'] })
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
  })

  it('on all 5 cards, a failed site read at the tap says why and leaves no menu open', async () => {
    await openAllCards()
    const share = screen.getByTestId('wrapped-share')
    await waitFor(() => expect(share).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(share)

    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))
    expect(screen.queryByTestId('wrapped-share-menu')).toBeNull()
    expect(share).toHaveAttribute('aria-expanded', 'false')
    // One more tap reads again and opens the menu.
    await waitFor(() => expect(share).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(share)
    expect(await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)).toBeInTheDocument()
  })

  it('closes the site-list line, and the next failed site read shows it again', async () => {
    await openAllCards()
    const share = screen.getByTestId('wrapped-share')
    await waitFor(() => expect(share).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(share)
    const alert = await screen.findByRole('alert', {}, EXPORT_CHAIN)
    expect(alert).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))

    fireEvent.click(within(alert).getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
    expect(screen.queryByRole('alert')).toBeNull()

    await waitFor(() => expect(share).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(share)
    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))
  })

  it('on one card, a failed site read at the tap opens the menu, says to close it first, then to press Share again', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    // The sheet mounts behind a lazy import, so this wait gets the export chain's timeout.
    await screen.findByRole('dialog', { name: /2026/ }, EXPORT_CHAIN)
    const share = screen.getByTestId('wrapped-share')
    await waitFor(() => expect(share).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(share)

    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable'))
    expect(screen.getByTestId('wrapped-share-menu')).toBeInTheDocument()
    // Share closes the menu; the line then has no menu to name.
    fireEvent.click(share)
    expect(screen.queryByTestId('wrapped-share-menu')).toBeNull()
    expect(screen.getByRole('alert')).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))
  })

  it('a failed site read when the choice changes says to press Share again and keeps Share', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    // The sheet mounts behind a lazy import, so this wait gets the export chain's timeout.
    const sheet = await screen.findByRole('dialog', { name: /2026/ }, EXPORT_CHAIN)
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(within(sheet).getByRole('button', { name: /all 5/i }))

    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))
    expect(screen.getByTestId('wrapped-share')).toBeEnabled()
  })

  it('a download after a failed site read keeps the site-list line', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    // The sheet mounts behind a lazy import, so this wait gets the export chain's timeout.
    const sheet = await screen.findByRole('dialog', { name: /2026/ }, EXPORT_CHAIN)
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(within(sheet).getByRole('button', { name: /all 5/i }))
    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))

    fireEvent.click(screen.getByTestId('wrapped-save-all'))
    expect(await screen.findByRole('status', {}, EXPORT_CHAIN)).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))
  })

  it('clears a failed site read once All 5 cards reads a policy that allows no site', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    // The sheet mounts behind a lazy import, so this wait gets the export chain's timeout.
    const sheet = await screen.findByRole('dialog', { name: /2026/ }, EXPORT_CHAIN)
    const share = screen.getByTestId('wrapped-share')
    await waitFor(() => expect(share).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(share)
    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable'))

    dashboardConfig.mockResolvedValue({ social_share_enabled: true, social_share_sites: [] })
    fireEvent.click(within(sheet).getByRole('button', { name: /all 5/i }))
    await waitFor(() => expect(screen.queryByTestId('wrapped-share')).toBeNull(), EXPORT_CHAIN)
    expect(screen.queryByText(i18nT('pages.wrapped.share_sites_unavailable_all'))).toBeNull()
  })

  it('an export error and a failed site read show as two alerts, neither hiding the other', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    // The sheet mounts behind a lazy import, so this wait gets the export chain's timeout.
    const sheet = await screen.findByRole('dialog', { name: /2026/ }, EXPORT_CHAIN)
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(within(sheet).getByRole('button', { name: /all 5/i }))
    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))

    toBlobMock.mockRejectedValueOnce(new Error('PNG failed'))
    fireEvent.click(screen.getByTestId('wrapped-save-all'))
    await waitFor(() => expect(within(sheet).getAllByRole('alert')).toHaveLength(2), EXPORT_CHAIN)
    const alerts = within(sheet).getAllByRole('alert')
    expect(alerts[0]).toHaveTextContent('PNG failed')
    expect(alerts[1]).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))
  })

  it('while exports are held, a failed site read says only that the list did not load', async () => {
    kirocrewConfig.mockRejectedValue(new Error('config unreachable'))
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    const sheet = await screen.findByRole('dialog', { name: /2026/ }, EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(within(sheet).getByRole('button', { name: /all 5/i }))

    expect(await within(sheet).findByText(i18nT('pages.wrapped.share_sites_unavailable_held'), {}, EXPORT_CHAIN)).toBeInTheDocument()
    expect(screen.getByTestId('wrapped-share')).toBeDisabled()
    expect(sheet).not.toHaveTextContent(/Press Share/)
  })

  it('shows no site-list line while a Share tap reads the list again', async () => {
    renderAll()
    fireEvent.click(await screen.findByTestId('wrapped-usage-share'))
    // The sheet mounts behind a lazy import, so this wait gets the export chain's timeout.
    const sheet = await screen.findByRole('dialog', { name: /2026/ }, EXPORT_CHAIN)
    const share = screen.getByTestId('wrapped-share')
    await waitFor(() => expect(share).toBeEnabled(), EXPORT_CHAIN)
    dashboardConfig.mockRejectedValueOnce(new Error('Policy unavailable'))
    fireEvent.click(share)
    expect(await screen.findByRole('alert', {}, EXPORT_CHAIN)).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable'))
    fireEvent.click(share)
    expect(screen.getByRole('alert')).toHaveTextContent(i18nT('pages.wrapped.share_sites_unavailable_all'))

    // The tap's read waits on this promise until the test answers it.
    let answer: ((v: Record<string, unknown>) => void) | null = null
    dashboardConfig.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    fireEvent.click(share)
    await waitFor(() => expect(answer).not.toBeNull(), EXPORT_CHAIN)
    const menu = await screen.findByTestId('wrapped-share-menu', {}, EXPORT_CHAIN)
    expect(menu.querySelector('[data-site]')).toBeNull()
    expect(within(sheet).queryByRole('alert')).toBeNull()

    await act(async () => { answer!({ social_share_enabled: true, social_share_sites: ALL_SITES }) })
    expect(await within(menu).findByRole('menuitem', { name: 'X' }, EXPORT_CHAIN)).toBeInTheDocument()
    expect(within(sheet).queryByRole('alert')).toBeNull()
  })

  it('a site post on all 5 cards saves the same zip as Save all 5, never the row image', async () => {
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    await openAllCards()
    await waitFor(() => expect(screen.getByTestId('wrapped-share')).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(screen.getByTestId('wrapped-share'))
    const site = await screen.findByRole('menuitem', { name: 'X' })
    await waitFor(() => expect(site).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(site)

    expect(await screen.findByRole('status', {}, EXPORT_CHAIN)).toHaveTextContent('add the images to your post')
    expect(downloads().names).toEqual(['kiro-crew-wrapped-2026.zip'])
    expect(tab.location.href).toMatch(/^https:\/\/x\.com\/intent\/post\?text=/)
  })

  it('saves all five cards side by side as one image', async () => {
    await openAllCards()
    const save = screen.getByTestId('wrapped-save-row')
    expect(save).toHaveTextContent('Save as a row')
    // Its own line: the button row keeps two buttons, Save all 5 and Share.
    const acts = screen.getByTestId('wrapped-save-all').parentElement!
    expect(acts).not.toContainElement(save)
    expect(within(acts).getAllByRole('button').map(b => b.textContent)).toEqual(['Save all 5', 'Share'])
    await waitFor(() => expect(save).toBeEnabled(), EXPORT_CHAIN)
    fireEvent.click(save)

    expect(await screen.findByRole('status', {}, EXPORT_CHAIN)).toHaveTextContent('Saved kiro-crew-wrapped-2026-row.png')
    expect(downloads().names).toEqual(['kiro-crew-wrapped-2026-row.png'])
    const row = screen.getByTestId('wrapped-row')
    expect(toBlobMock).toHaveBeenLastCalledWith(row, expect.anything())
    expect(row.children).toHaveLength(5)
  })
})
