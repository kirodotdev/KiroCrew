import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import WidgetFrame from '../components/WidgetFrame'
import { WidgetFrameProfileContext, type WidgetFrameProfile } from '../components/widgetFrameProfile'
import { ThemeProvider } from '../hooks/useTheme'
import { api, ApiError } from '../api/client'
import { effectiveWidgetSlug } from '../lib/widgetSlug'
import { i18nT } from '../i18n/t'
import { openPopout } from '../utils/artifactPopout'

// A Remote Crew's pane inside the desktop app.
vi.mock('../lib/hostRelay', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/hostRelay')>()),
  isDesktopAppPane: () => true,
}))
vi.mock('../utils/artifactPopout', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/artifactPopout')>()),
  openPopout: vi.fn(),
}))

const TS = '1779995123.456789'
const HTML = '<p>zzq</p>'
const SLUG = effectiveWidgetSlug({ messageTs: TS, body: HTML })
const NOT_FOUND = new ApiError(404, 'zzq missing')

let queryClient: QueryClient

function renderWidget(props: { slug?: string } = {}, profile: WidgetFrameProfile = 'chat') {
  const ui: ReactNode = (
    <WidgetFrameProfileContext.Provider value={profile}>
      <WidgetFrame html={HTML} title="zzq widget" messageTs={TS} {...props} />
    </WidgetFrameProfileContext.Provider>
  )
  return render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>{ui}</ThemeProvider>
    </QueryClientProvider>,
  )
}

const popoutButton = () => screen.getByRole('button', { name: i18nT('components.widgetFrame.open_in_new_tab') })

beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(openPopout).mockClear()
  vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/test/tok' })
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:http://localhost:7780/zzq')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
})

afterEach(() => {
  vi.restoreAllMocks()
  queryClient.clear()
})

describe('WidgetFrame Open in new tab in a desktop app crew pane', () => {
  it("opens the widget's artifact in the artifact pop-out instead of a blob window", async () => {
    vi.spyOn(api, 'artifact').mockResolvedValue({ slug: SLUG, name: 'zzq widget', pinned: false } as never)
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    const { container } = renderWidget()
    await waitFor(() => expect(container.querySelector(`a[href="/artifacts/${SLUG}"]`)).not.toBeNull())

    fireEvent.click(popoutButton())

    await waitFor(() => expect(openPopout).toHaveBeenCalledWith(SLUG))
    expect(open).not.toHaveBeenCalled()
    expect(screen.queryByText(i18nT('components.widgetFrame.popout_blocked'))).toBeNull()
  })

  it('probes again on click when the cached answer predates the artifact', async () => {
    const probe = vi.spyOn(api, 'artifact').mockRejectedValueOnce(NOT_FOUND)
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    renderWidget()
    await waitFor(() => expect(queryClient.getQueryData(['artifact-saved', SLUG])).toEqual({ exists: false, pinned: false }))
    expect(probe).toHaveBeenCalledTimes(1)
    probe.mockResolvedValue({ slug: SLUG, name: 'zzq widget', pinned: false } as never)

    fireEvent.click(popoutButton())

    await waitFor(() => expect(openPopout).toHaveBeenCalledWith(SLUG))
    expect(open).not.toHaveBeenCalled()
  })

  it.each([
    ['has no artifact', {}, 'chat'],
    ['names an artifact the agent chose', { slug: 'zzq-named' }, 'chat'],
    ['is in a welcome brief', {}, 'welcome'],
  ] as const)('keeps the blob pop-out and its refusal notice when the widget %s', async (_case, props, profile) => {
    const probe = vi.spyOn(api, 'artifact')
    if (props.slug || profile === 'welcome') probe.mockResolvedValue({ slug: SLUG, name: 'zzq widget', pinned: false } as never)
    else probe.mockRejectedValue(NOT_FOUND)
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    renderWidget(props, profile)
    await waitFor(() => expect(probe).toHaveBeenCalled())

    fireEvent.click(popoutButton())

    await waitFor(() => expect(open).toHaveBeenCalledWith('blob:http://localhost:7780/zzq', '_blank'))
    expect(openPopout).not.toHaveBeenCalled()
    expect(await screen.findByText(i18nT('components.widgetFrame.popout_blocked'))).toBeInTheDocument()
  })
})
