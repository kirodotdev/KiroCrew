// An enabled app whose detail page asks the owner to approve permissions wears
// a mark on its sidebar row.
//
// Contract under test:
// - the rail reads the waiting apps from the `['apps']` rows with the detail
//   page's banner test plus an unread approval (`hasPermissionsWaiting`): an
//   approved, disabled or unavailable app is not among them.
// - the row draws a mark that says what is waiting, in both rail modes, and none
//   without one. It is not a count, so the count badges are untouched.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { cleanup, renderHook, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

const mockApi = vi.hoisted(() => ({ mcpGatewayStatus: vi.fn(async () => ({ enabled: false })) }))
vi.mock('../api/client', () => ({ api: mockApi }))
// The rail's other reads are not under test; each resolves empty.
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
import { NavBadge } from '../shell/nav/navRow'
import '../surfaces/builtins'
import { createTestStore, renderWithProviders } from './helpers'

const LABEL = 'Permissions waiting for approval'

const row = (name: string, enabled: boolean, approved: string[]) => ({
  name, displayName: name, version: '2.0.0', enabled, lifecycle: 'app',
  approvedGrants: { api: approved, events: [] },
  manifest: { permissions: { api: ['/api/apps/x/*', '/api/sessions'] } },
})

afterEach(cleanup)

describe('the sidebar mark for an app with permissions waiting', () => {
  it('lists only the enabled apps whose detail page asks for approval', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    qc.setQueryData(['apps'], [
      row('waiting', true, ['/api/apps/x/*']),
      row('approved', true, ['/api/apps/x/*', '/api/sessions']),
      row('disabled', false, ['/api/apps/x/*']),
      { ...row('unread', true, ['/api/apps/x/*', '/api/sessions']), crewApiGrant: { approved: [], staged: [], unknown: true } },
      { ...row('unavailable', true, ['/api/apps/x/*']), unavailable: { reason: 'OSError: unreadable' } },
    ])
    const store = createTestStore()
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={qc}><Provider store={store}>{children}</Provider></QueryClientProvider>
    )
    const { result } = renderHook(() => useRailBadges(0), { wrapper })
    expect([...result.current.railAppPermissionsWaiting]).toEqual(['waiting', 'unread'])
  })

  it.each([true, false])('draws a mark that says what waits (collapsed: %s)', collapsed => {
    renderWithProviders(<NavBadge navId="app-waiting" collapsed={collapsed} appBadges={{}} permissionsWaiting />)
    expect(screen.getByRole('status', { name: LABEL })).toHaveAttribute('title', LABEL)
  })

  it('draws nothing for a row with nothing waiting', () => {
    renderWithProviders(<NavBadge navId="app-approved" collapsed={false} appBadges={{}} />)
    expect(screen.queryByRole('status')).toBeNull()
  })

  // Collapsed, each mark is placed absolutely on the icon. jsdom has no layout,
  // so this reads each mark's anchor classes. Two marks with the same anchor
  // cover each other, so a row with every mark must give each its own place.
  it('collapsed, shares no place on the icon with the row\'s other marks', () => {
    renderWithProviders(
      <NavBadge
        navId="app-waiting"
        collapsed
        appBadges={{ waiting: 3 }}
        runState="error"
        permissionsWaiting
        appStatus={{ lifecycle: 'gateway', newVersion: '2.1.0', attention: 'backend' }}
      />,
    )
    const marks = screen.getAllByRole('status')
    expect(marks).toHaveLength(5)
    const placeOf = (el: HTMLElement) => {
      const cls = el.className.split(/\s+/)
      const v = cls.includes('top-1/2') ? 'middle' : cls.some(c => c.startsWith('top-')) ? 'top' : cls.some(c => c.startsWith('bottom-')) ? 'bottom' : '?'
      const h = cls.some(c => c.startsWith('left-')) ? 'left' : cls.some(c => c.startsWith('right-')) ? 'right' : '?'
      return `${v} ${h}`
    }
    const places = marks.map(placeOf)
    expect(places.filter(p => p.includes('?'))).toEqual([])
    expect(new Set(places).size).toBe(places.length)
    expect(placeOf(screen.getByRole('status', { name: LABEL }))).toBe('middle left')
  })
})
