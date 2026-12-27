/**
 * Smart notification is an ordinary setting on Settings > Notifications
 * (`dashboard.smart_notification`), not a Feature Preview: the toggle writes the
 * config key, every reader follows the shared config query (a refetch after a
 * flip elsewhere redraws them with no reload), the last value read is kept for
 * synchronous readers, and settings search lists it under Notifications.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import { SmartNotificationSetting } from '../pages/settings/SmartNotificationSetting'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { SETTINGS_KEYWORDS } from '../components/commandPalette/settingsKeywords'
import { PREVIEW_FLAGS } from '../utils/previewFlags'
import {
  SMART_NOTIFICATION_CACHE_KEY, SMART_NOTIFICATION_KEY, SMART_NOTIFICATION_REMOTE_KEY, keepSmartNotification, smartNotificationIn, smartNotificationOn,
  useSmartNotification, useSmartNotificationKept,
} from '../utils/smartNotification'

vi.mock('../api/client', () => ({
  api: {
    kirocrewConfig: vi.fn(async () => ({})),
    patchConfig: vi.fn(async () => ({ ok: true })),
  },
}))

// Each test's answers end with it: a reset keeps the `vi.fn(impl)` defaults above.
beforeEach(() => { vi.resetAllMocks() })
afterEach(() => { localStorage.clear(); vi.clearAllMocks() })

describe('the Smart notification setting', () => {
  it('reads only an exact true as on', () => {
    expect(smartNotificationIn({ dashboard: { smart_notification: true } })).toBe(true)
    for (const body of [{ dashboard: { smart_notification: 'true' } }, { dashboard: {} }, {}, null, undefined]) {
      expect(smartNotificationIn(body)).toBe(false)
    }
  })

  it('the toggle writes the config key and the readers follow it', async () => {
    // The gateway answers with what was last written, as the real config route does.
    let stored = false
    vi.mocked(api.kirocrewConfig).mockImplementation(async () => ({ dashboard: { smart_notification: stored } }) as never)
    vi.mocked(api.patchConfig).mockImplementation(async (_path: string, value: unknown) => { stored = value === true; return { ok: true } as never })
    const { queryClient } = renderWithProviders(<SmartNotificationSetting />)
    const toggle = await screen.findByRole('switch', { name: /Smart notification/ })
    await waitFor(() => expect(toggle).not.toBeChecked())
    await act(async () => { fireEvent.click(toggle) })
    expect(api.patchConfig).toHaveBeenCalledWith(SMART_NOTIFICATION_KEY, true)
    await waitFor(() => expect(screen.getByRole('switch', { name: /Smart notification/ })).toBeChecked())
    expect((queryClient.getQueryData(['kirocrewConfig']) as { dashboard: { smart_notification: boolean } }).dashboard.smart_notification).toBe(true)
    await waitFor(() => expect(smartNotificationOn()).toBe(true))
  })

  it('says on its row what turning it on hides, before anyone turns it on', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { smart_notification: false } } as never)
    renderWithProviders(<SmartNotificationSetting />)
    await screen.findByRole('switch', { name: /Smart notification/ })
    expect(screen.getByRole('switch', { name: /Smart notification/ })).toHaveAccessibleDescription(/^Hides and silences everything that needs nothing from you, including failed scheduled jobs and failed tasks\. Failures still show on the Schedule and Task Runner pages, and turning this off shows the hidden notifications again\.$/)
    expect(document.querySelector('[data-settings-hint] button')).toHaveAccessibleDescription(/lists only what waits on you.*What a scheduled job itself sends to a chat app still arrives\./)
  })

  it('the switch for other crews shows only while Smart notification is on, is on by default, and writes its own key', async () => {
    let stored: Record<string, unknown> = { smart_notification: false }
    vi.mocked(api.kirocrewConfig).mockImplementation(async () => ({ dashboard: stored }) as never)
    vi.mocked(api.patchConfig).mockImplementation(async (path: string, value: unknown) => {
      stored = { ...stored, [path.replace('dashboard.', '')]: value }
      return { ok: true } as never
    })
    renderWithProviders(<SmartNotificationSetting />)
    const smart = await screen.findByRole('switch')
    await waitFor(() => expect(smart).not.toBeChecked())
    await act(async () => { fireEvent.click(smart) })
    await waitFor(() => expect(screen.getAllByRole('switch')).toHaveLength(2))
    const crews = screen.getAllByRole('switch')[1]
    expect(crews).toBeChecked()
    await act(async () => { fireEvent.click(crews) })
    expect(api.patchConfig).toHaveBeenLastCalledWith(SMART_NOTIFICATION_REMOTE_KEY, false)
    await waitFor(() => expect(screen.getAllByRole('switch')[1]).not.toBeChecked())
    expect(screen.getAllByRole('switch')[0]).toBeChecked()
  })

  it('a failed save says so under the toggle in its own words, and the toggle stays as saved', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { smart_notification: false } } as never)
    vi.mocked(api.patchConfig).mockRejectedValue(new Error('500'))
    renderWithProviders(<SmartNotificationSetting />)
    const toggle = await screen.findByRole('switch', { name: /Smart notification/ })
    await act(async () => { fireEvent.click(toggle) })
    const notice = await screen.findByText("Couldn't change Smart notification. Try again.")
    expect(notice.closest('[role="alert"], [role="status"]') ?? notice).toBeInTheDocument()
    // The failed save can be handed to the agent with its context.
    expect(screen.getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('switch', { name: /Smart notification/ })).not.toBeChecked())
  })

  it('a flip made elsewhere reaches the bell through the config refetch, with no reload', async () => {
    let body = { dashboard: { smart_notification: false } }
    vi.mocked(api.kirocrewConfig).mockImplementation(async () => body as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)
    const { result } = renderHook(() => useSmartNotification(), { wrapper })
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    expect(result.current).toBe(false)
    body = { dashboard: { smart_notification: true } }
    await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    await waitFor(() => expect(result.current).toBe(true))
    expect(localStorage.getItem(SMART_NOTIFICATION_CACHE_KEY)).toBe('1')
    body = { dashboard: { smart_notification: false } }
    await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    await waitFor(() => expect(result.current).toBe(false))
    expect(smartNotificationOn()).toBe(false)
  })

  it('a value storage refuses still reaches every synchronous reader in this window', () => {
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    const { result } = renderHook(() => useSmartNotificationKept())
    act(() => keepSmartNotification(true))
    expect(localStorage.getItem(SMART_NOTIFICATION_CACHE_KEY)).toBeNull()
    expect(smartNotificationOn()).toBe(true)
    expect(result.current).toBe(true)
    refuse.mockRestore()
    act(() => keepSmartNotification(false))
    expect(localStorage.getItem(SMART_NOTIFICATION_CACHE_KEY)).not.toBe('1')
    expect(smartNotificationOn()).toBe(false)
    expect(result.current).toBe(false)
  })

  it("keeps its own gateway's value when another gateway on this origin writes the shared copy", () => {
    const { result } = renderHook(() => useSmartNotificationKept())
    act(() => keepSmartNotification(true))
    act(() => {
      localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '0')
      window.dispatchEvent(new StorageEvent('storage', { key: SMART_NOTIFICATION_CACHE_KEY }))
    })
    expect(smartNotificationOn()).toBe(true)
    expect(result.current).toBe(true)
  })

  it('draws the kept value before the config read lands', () => {
    localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    vi.mocked(api.kirocrewConfig).mockReturnValue(new Promise(() => {}) as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)
    const { result } = renderHook(() => useSmartNotification(), { wrapper })
    expect(result.current).toBe(true)
  })

  it('settings search lists it under Notifications, and it is not a Feature Preview', () => {
    const entry = SETTINGS_REGISTRY.find(e => e.id === 'notifications.smart-notification')
    expect(entry).toMatchObject({ tab: 'notifications', configKey: SMART_NOTIFICATION_KEY })
    expect(SETTINGS_KEYWORDS['notifications.smart-notification']?.length).toBeGreaterThan(0)
    expect(PREVIEW_FLAGS.some(f => f.includes('smart'))).toBe(false)
  })
})
