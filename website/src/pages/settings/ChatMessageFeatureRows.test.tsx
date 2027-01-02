/**
 * Settings > Chat > Transcript -- the `dashboard.feature_previews.link_peeks` and
 * `dashboard.crewmate_threads` rows, and the hook the Members page reads the
 * reply-threads flag through.
 *
 * Each switch shows the gateway's value, PATCHes its key and the shared config
 * query is refetched so the readers move with it; a refused save says so.
 */
import { describe, it, expect, beforeEach, afterEach, vi, onTestFinished } from 'vitest'
import { render, screen, fireEvent, waitFor, within, renderHook, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

vi.mock('../../api/client', () => ({
  api: {
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
  },
}))

import { LOCKED_FEATURE_PREVIEWS, applyLockedControls, __resetLockedControlsForTests, __setFeaturePreviewLockKnownForTests } from '../../utils/editionLocks'
import { i18nT } from '../../i18n/t'
import { api } from '../../api/client'
import { ChatMessageFeatureRows } from './ChatMessageFeatureRows'
import { useCrewmateThreadsFlag } from '../../hooks/useCrewmateThreadsFlag'

let qc: QueryClient
const wrapper = ({ children }: { children: React.ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
const wrap = (ui: React.ReactElement) => render(ui, { wrapper })

afterEach(() => {
  cleanup()
  __resetLockedControlsForTests()
})

beforeEach(() => {
  __setFeaturePreviewLockKnownForTests(true)
  vi.resetAllMocks()
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  vi.mocked(api.kirocrewConfig).mockResolvedValue({})
  vi.mocked(api.patchConfig).mockResolvedValue({ ok: true })
})

describe('useCrewmateThreadsFlag', () => {
  it('is off until the config says otherwise, and only for an explicit true', async () => {
    const { result } = renderHook(() => useCrewmateThreadsFlag(), { wrapper })
    expect(result.current.on).toBe(false)
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    expect(result.current.on).toBe(false)
    expect(result.current.failed).toBe(false)

    qc.clear()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { crewmate_threads: true } })
    const on = renderHook(() => useCrewmateThreadsFlag(), { wrapper })
    await waitFor(() => expect(on.result.current.on).toBe(true))
  })

  it('a failed read is reported as failed, not as off, and retry re-reads', async () => {
    vi.mocked(api.kirocrewConfig).mockRejectedValueOnce(new Error('boom'))
    const { result } = renderHook(() => useCrewmateThreadsFlag(), { wrapper })
    await waitFor(() => expect(result.current.failed).toBe(true))
    // Nothing cached: not known to be on, so no control is offered.
    expect(result.current.on).toBe(false)
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { crewmate_threads: true } })
    result.current.retry()
    await waitFor(() => expect(result.current.on).toBe(true))
    expect(result.current.failed).toBe(false)
  })

  it('a refetch that fails keeps the last known value', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({ dashboard: { crewmate_threads: true } })
    const { result } = renderHook(() => useCrewmateThreadsFlag(), { wrapper })
    await waitFor(() => expect(result.current.on).toBe(true))
    vi.mocked(api.kirocrewConfig).mockRejectedValueOnce(new Error('blip'))
    result.current.retry()
    await waitFor(() => expect(result.current.failed).toBe(true))
    // The flag was on; a blip does not turn it off under the user.
    expect(result.current.on).toBe(true)
  })
})

describe('ChatMessageFeatureRows', () => {
  const ROWS = [
    { name: /Link peeks/, key: 'dashboard.feature_previews.link_peeks', field: 'link_peeks' },
    { name: /Reply threads on bot chat messages/, key: 'dashboard.crewmate_threads', field: 'crewmate_threads' },
  ]

  it.each(ROWS)('$key shows a saved off and saves a turn-on', async ({ name, key, field }) => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: field === 'link_peeks' ? { feature_previews: { link_peeks: false } } : { [field]: false } })
    wrap(<ChatMessageFeatureRows />)
    const toggle = await screen.findByRole('switch', { name })
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith(key, true))
    // The shared config query is refetched, so the readers see the new value.
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalledTimes(2))
  })

  it.each(ROWS)('$key shows on and saves a turn-off', async ({ name, key, field }) => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: field === 'link_peeks' ? { feature_previews: { link_peeks: true } } : { [field]: true } })
    wrap(<ChatMessageFeatureRows />)
    const toggle = await screen.findByRole('switch', { name })
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
    fireEvent.click(toggle)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith(key, false))
  })

  it('holds both switches while the config read has not answered', () => {
    vi.mocked(api.kirocrewConfig).mockReturnValue(new Promise(() => {}))
    wrap(<ChatMessageFeatureRows />)
    for (const { name } of ROWS) {
      expect(screen.getByRole('switch', { name })).toHaveAttribute('aria-disabled', 'true')
    }
  })

  it('holds Link peeks until the edition is known and explains an LTS lock', async () => {
    __setFeaturePreviewLockKnownForTests(false)
    wrap(<ChatMessageFeatureRows />)
    await waitFor(() => expect(screen.getByRole('switch', { name: /Reply threads/ })).not.toHaveAttribute('aria-disabled'))
    expect(screen.getByRole('switch', { name: /Link peeks/ })).toHaveAttribute('aria-disabled', 'true')
    cleanup()
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    __setFeaturePreviewLockKnownForTests(true)
    wrap(<ChatMessageFeatureRows />)
    fireEvent.click(screen.getByRole('switch', { name: /Link peeks/ }))
    expect(api.patchConfig).not.toHaveBeenCalled()
    expect(screen.getByText(i18nT('pages.settings.devSwitchesSection.lts_unavailable'))).toBeInTheDocument()
  })

  it('says why Link peeks is held when the edition cannot be read', async () => {
    __setFeaturePreviewLockKnownForTests(false)
    const read = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('', { status: 500 }))
    onTestFinished(() => read.mockRestore())
    wrap(<ChatMessageFeatureRows />)
    const notice = await screen.findByTestId('preview-lock-read-error')
    expect(within(notice).queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeNull()
    expect(screen.getByTestId('preview-lock-read-retry')).toBeInTheDocument()
  })

  it('a refused save is said in plain words and the switch stays where the server has it', async () => {
    vi.mocked(api.patchConfig).mockRejectedValue(new Error('boom'))
    wrap(<ChatMessageFeatureRows />)
    const toggle = await screen.findByRole('switch', { name: /Link peeks/ })
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(toggle)
    await screen.findByTestId('chat-message-feature-save-error')
    expect(toggle).toHaveAttribute('aria-checked', 'false')
  })
})
