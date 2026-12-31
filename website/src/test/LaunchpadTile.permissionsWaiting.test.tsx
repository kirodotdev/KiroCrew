/**
 * A Library tile marks an enabled app whose detail page asks the owner to
 * approve permissions (`hasPermissionsWaiting`: that page's banner test,
 * or an unread approval). The mark only says so: approving stays on the detail page. Once
 * every declared entry is approved, or while the app is disabled, there is none.
 */
import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { hasApprovalBanner } from '../components/appstore/stagedGrants'
import LaunchpadTile from '../pages/apps/LaunchpadTile'
import type { LibraryApp } from '../pages/apps/useAppsData'

const LABEL = 'Permissions waiting for approval'

const WAITING = {
  name: 'widgets', displayName: 'Widgets', version: '2.0.0',
  enabled: true, lifecycle: 'app',
  approvedGrants: { api: ['/api/apps/widgets/*'], events: [] },
  manifest: { permissions: { api: ['/api/apps/widgets/*', '/api/sessions'] } },
} as unknown as LibraryApp

const APPROVED = {
  ...WAITING, approvedGrants: { api: ['/api/apps/widgets/*', '/api/sessions'], events: [] },
} as LibraryApp

// Nothing is listed as waiting while the Crew API approval cannot be read.
const UNREAD = { ...APPROVED, crewApiGrant: { approved: [], staged: [], unknown: true } } as LibraryApp

const DISABLED = { ...WAITING, enabled: false } as LibraryApp

function renderTile(app: LibraryApp) {
  render(
    <LaunchpadTile
      app={app}
      pinned
      connected
      actionLoading={null}
      onTogglePin={() => {}}
      onAction={() => {}}
      onOpen={() => {}}
      onDetail={() => {}}
    />,
  )
  return screen.getByRole('button', { name: 'Widgets' })
}

afterEach(cleanup)

it('marks an enabled app with permissions waiting, and says so to a screen reader', () => {
  const face = renderTile(WAITING)
  expect(screen.getByRole('img', { name: LABEL })).toHaveAttribute('title', LABEL)
  expect(face).toHaveAccessibleDescription(LABEL)
})

it('marks an app whose approval cannot be read, and its page shows no approval banner', () => {
  renderTile(UNREAD)
  expect(screen.getByRole('img', { name: LABEL })).toBeInTheDocument()
  expect(hasApprovalBanner(UNREAD)).toBe(false)
})

it.each([
  ['every declared entry is approved', APPROVED],
  ['the app is disabled', DISABLED],
])('shows no mark when %s', (_, app) => {
  const face = renderTile(app)
  expect(screen.queryByRole('img', { name: LABEL })).toBeNull()
  expect(face).not.toHaveAttribute('aria-describedby')
})
