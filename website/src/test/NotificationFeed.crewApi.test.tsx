/**
 * Notes apps send through `POST /v1/crew/notifications` share one channel,
 * `system.crew_api`, under a per-grant source id. The first-notification prompt
 * names that channel, never the id, and the gateway's per-sender `group_key`
 * keeps two apps' notes in two stacks.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import { stackKeyOf } from '../components/notifications/notificationStacks'
import { crewApiAppOf } from '../components/notifications/crewApiNote'
import type { RootState } from '../store'
import type { Notification } from '../types'

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
    updateNotificationChannelSettings: vi.fn().mockResolvedValue({}),
  },
}))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const GRANT_A = 'crew-api:grt_0jW4GCw7ZncOlQCd'
const GRANT_B = 'crew-api:grt_9xQ2LmP4RsT6UvWx'

const mkN = (over: Partial<Notification>): Notification => ({
  kind: 'crew_api', ts: '2026-12-15T10:00:00Z', title: 'Note', body: 'body', acked: false,
  channel: 'system.crew_api', priority: 'default', ...over,
})

function renderFeed(notifs: Notification[]) {
  const store = createTestStore({ notifications: { items: notifs } as RootState['notifications'] })
  return renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} />, { store })
}

beforeEach(() => { localStorage.clear() })

describe('Crew API notes in the feed', () => {
  it('names the channel in the first-notification prompt, never the grant id', () => {
    renderFeed([mkN({ ts: '1', source: GRANT_A, group_key: GRANT_A, crew_api_app: 'Notely' })])
    expect(screen.getByText(/Keep receiving these\?/)).toBeTruthy()
    expect(screen.getByText('Apps through the Crew API')).toBeTruthy()
    expect(screen.queryByText(/grt_/)).toBeNull()
  })

  it("keeps two apps' notes in two stacks", () => {
    const a = mkN({ ts: '1', title: 'From A', source: GRANT_A, group_key: GRANT_A, crew_api_app: 'Notely' })
    const b = mkN({ ts: '2', title: 'From B', source: GRANT_B, group_key: GRANT_B, crew_api_app: 'Planner' })
    expect(stackKeyOf(a)).not.toBe(stackKeyOf(b))
    renderFeed([a, b])
    expect(screen.getByText('From A')).toBeTruthy()
    expect(screen.getByText('From B')).toBeTruthy()
    expect(screen.getByText('From Notely')).toBeTruthy()
    expect(screen.getByText('From Planner')).toBeTruthy()
  })

  // The one reader every surface (card, inbox row, detail panel) uses.
  it('reads the app name only from a Crew API note', () => {
    expect(crewApiAppOf(mkN({ source: GRANT_A, crew_api_app: 'Notely' }))).toBe('Notely')
    expect(crewApiAppOf(mkN({ source: 'app:notely', crew_api_app: 'Kiro Crew' }))).toBe('')
    expect(crewApiAppOf(mkN({ source: GRANT_A, channel: 'notely.builds', crew_api_app: 'Notely' }))).toBe('')
    expect(crewApiAppOf(mkN({ source: GRANT_A, crew_api_app: 3 as unknown as string }))).toBe('')
  })
})
