// An app's rail badge counts its unread notes. With Smart notification on it
// counts only the notes the dashboard lists (`noteShown`): a held note, or one
// stored with no `inbox` field, raises no badge. Off, every unread note counts.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { cleanup, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'
import type { RootState } from '../store'
import type { Notification } from '../types'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'

const mockApi = vi.hoisted(() => ({ mcpGatewayStatus: vi.fn(async () => ({ enabled: false })) }))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../api/cronJobsQuery', () => ({
  cronJobsQuery: { queryKey: ['cron-jobs'], queryFn: async () => [] },
}))
vi.mock('../pages/apps/useAppsData', () => ({
  buildUpdateMap: () => new Map<string, string>(),
  countUpdatables: () => 0,
  isUpdatable: () => false,
  registryQueryFn: async () => ({}),
}))

import { useRailBadges } from '../shell/nav/railBadges'
import '../surfaces/builtins'
import { createTestStore } from './helpers'

const fromApp = (ts: string, inbox?: 'waiting' | 'held'): Notification =>
  ({ kind: 'app', source: 'app:pager', title: ts, body: '', ts, ...(inbox ? { inbox } : {}) })

afterEach(() => { cleanup(); localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY) })

describe.each([false, true])('the app rail badge, Smart notification %s', (on) => {
  it('counts only the notes the dashboard lists', () => {
    if (on) localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ notifications: { items: [fromApp('1', 'held'), fromApp('2'), fromApp('3', 'waiting')] } as RootState['notifications'] })
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={qc}><Provider store={store}>{children}</Provider></QueryClientProvider>
    )
    const { result } = renderHook(() => useRailBadges(0), { wrapper })
    expect(result.current.railAppBadges.pager).toBe(on ? 1 : 3)
  })
})
