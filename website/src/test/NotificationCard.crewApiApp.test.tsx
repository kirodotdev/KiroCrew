/**
 * A note an app sent through `POST /v1/crew/notifications` names the app the owner
 * consented to (`crew_api_app`, set by the gateway). The card shows it above the
 * title, so an app cannot pose as Kiro Crew or as another app.
 */
import { describe, it, expect } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import NotificationCard from '../components/notifications/NotificationCard'
import type { Notification } from '../types'

const note = (over: Partial<Notification> = {}): Notification => ({
  kind: 'crew_api',
  ts: '2026-12-15T10:00:00Z',
  channel: 'system.crew_api',
  source: 'crew-api:grt_abc',
  title: 'Build done',
  body: 'All green',
  ...over,
})

describe('a Crew API note', () => {
  it('names the app it came from above the title', () => {
    renderWithProviders(<NotificationCard n={note({ crew_api_app: 'Notely' })} />)
    expect(screen.getByText('From Notely')).toBeInTheDocument()
    expect(screen.getByText('Build done')).toBeInTheDocument()
  })

  it('shows no app line on a note without one, or with a value that is not text', () => {
    renderWithProviders(<NotificationCard n={note({ crew_api_app: 7 as unknown as string })} />)
    expect(screen.queryByText(/^From /)).not.toBeInTheDocument()
  })

  // Any producer's meta can carry the field: an installed App's push does.
  it.each([
    ['another channel', { channel: 'notely.builds', source: 'app:notely' }],
    ['another source on the channel', { source: 'system' }],
  ])('ignores the field on a note from %s', (_case, over) => {
    renderWithProviders(<NotificationCard n={note({ crew_api_app: 'Kiro Crew', ...over })} />)
    expect(screen.queryByText(/^From /)).not.toBeInTheDocument()
  })
})
