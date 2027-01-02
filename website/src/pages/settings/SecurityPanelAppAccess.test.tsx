/** Settings > Security > Third-party apps > App access: the two app access switches. */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { AppAccessCard } from './SecurityPanelAppAccess'
import { LOCKED_FEATURE_PREVIEWS, __resetLockedControlsForTests, __setFeaturePreviewLockKnownForTests, applyLockedControls } from '../../utils/editionLocks'

const K = 'pages.settings.securityPanel.appAccess'
const toggle = (key: string) => screen.getByRole('switch', { name: i18nT(`${K}.${key}`) })

function renderCard(previews: Record<string, unknown>) {
  const read = vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { feature_previews: previews } })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={qc}><AppAccessCard /></QueryClientProvider>)
  return read
}

beforeEach(() => __setFeaturePreviewLockKnownForTests(true))

afterEach(() => {
  cleanup()
  __resetLockedControlsForTests()
  vi.restoreAllMocks()
})

describe('AppAccessCard', () => {
  it('shows each switch as the gateway reports it and writes its own config path', async () => {
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    renderCard({ app_browser_sdk: true, installed_app_crew_api: false })
    await waitFor(() => expect(toggle('browser_access').getAttribute('aria-checked')).toBe('true'))
    expect(toggle('crew_api').getAttribute('aria-checked')).toBe('false')

    fireEvent.click(toggle('browser_access'))
    await waitFor(() => expect(patch).toHaveBeenCalledWith('dashboard.feature_previews.app_browser_sdk', false))
    fireEvent.click(toggle('crew_api'))
    await waitFor(() => expect(patch).toHaveBeenCalledWith('dashboard.feature_previews.installed_app_crew_api', true))
  })

  it('reports a refused save without changing the saved switch', async () => {
    vi.spyOn(api, 'patchConfig').mockRejectedValue(new Error('refused'))
    renderCard({ app_browser_sdk: true })
    await waitFor(() => expect(toggle('browser_access')).toHaveAttribute('aria-checked', 'true'))
    fireEvent.click(toggle('browser_access'))
    expect(await screen.findByTestId('app-access-error')).toHaveTextContent(i18nT(`${K}.save_failed`))
    await waitFor(() => expect(toggle('browser_access')).toHaveAttribute('aria-checked', 'true'))
  })

  it('shows both off and says so when the config cannot be read', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('unavailable'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><AppAccessCard /></QueryClientProvider>)
    expect(await screen.findByTestId('app-access-error')).toHaveTextContent(i18nT(`${K}.load_failed`))
    expect(toggle('browser_access').getAttribute('aria-checked')).toBe('false')
    expect(toggle('crew_api').getAttribute('aria-checked')).toBe('false')
  })

  it('takes no click until the edition is known', async () => {
    __setFeaturePreviewLockKnownForTests(false)
    renderCard({ app_browser_sdk: true, installed_app_crew_api: true })
    await waitFor(() => expect(toggle('browser_access').getAttribute('aria-checked')).toBe('true'))
    expect(toggle('browser_access')).toHaveAttribute('aria-disabled', 'true')
    expect(toggle('crew_api')).toHaveAttribute('aria-disabled', 'true')
  })

  it('says why when the edition cannot be read, and Retry reads it again', async () => {
    __setFeaturePreviewLockKnownForTests(false)
    const schema = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('', { status: 500 }))
    renderCard({ app_browser_sdk: true, installed_app_crew_api: true })
    const notice = await screen.findByTestId('preview-lock-read-error')
    expect(within(notice).getByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeInTheDocument()
    expect(toggle('browser_access')).toHaveAttribute('aria-disabled', 'true')
    const before = schema.mock.calls.length
    fireEvent.click(screen.getByTestId('preview-lock-read-retry'))
    await waitFor(() => expect(schema.mock.calls.length).toBeGreaterThan(before))
    act(() => __setFeaturePreviewLockKnownForTests(true))
    await waitFor(() => expect(screen.queryByTestId('preview-lock-read-error')).toBeNull())
    expect(toggle('browser_access')).not.toHaveAttribute('aria-disabled')
  })

  it('takes no click in an LTS build, and says why', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    renderCard({ app_browser_sdk: false, installed_app_crew_api: false })
    await waitFor(() => expect(screen.getAllByText(i18nT('pages.settings.devSwitchesSection.lts_unavailable'))).toHaveLength(2))
    fireEvent.click(toggle('browser_access'))
    fireEvent.click(toggle('crew_api'))
    expect(patch).not.toHaveBeenCalled()
  })
})
