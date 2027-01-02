import { describe, it, expect, vi, onTestFinished } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { api } from '../api/client'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { i18nT } from '../i18n/t'
import { PushSection } from '../pages/settings/NotificationsPushSection'

// The gateway keeps storing a Web Push subscription for the Crew's owner
// (`web_push.subscribe`). A teammate's toggle is held only while it is off:
// turning it off is still theirs.

const mockPush = vi.hoisted(() => ({
  supported: true,
  needsInstall: false,
  subscribed: false,
  busy: false,
  error: null as string | null,
  subscribe: vi.fn(() => Promise.resolve()),
  unsubscribe: vi.fn(() => Promise.resolve()),
}))
vi.mock('../hooks/usePushSubscription', () => ({ usePushSubscription: () => mockPush }))

const held = vi.hoisted(() => ({ actions: new Set<string>() }))
vi.mock('../hooks/sharedCrew/useOwnerOnlyAction', () => ({
  useOwnerOnlyAction: (action: string) => held.actions.has(action),
}))

const TOGGLE = /Notify me even when .* is closed/i

function mount({ teammate, subscribed }: { teammate: boolean; subscribed: boolean }) {
  held.actions = new Set(teammate ? ['web_push.subscribe'] : [])
  mockPush.subscribed = subscribed
  mockPush.subscribe.mockClear()
  mockPush.unsubscribe.mockClear()
  const owner = vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(!teammate)
  onTestFinished(() => {
    held.actions = new Set()
    mockPush.subscribed = false
    owner.mockRestore()
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // The who-is-looking read has answered before the first render, so a notice the
  // page draws is there at once and a test can assert that there is none.
  qc.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], !teammate)
  render(<QueryClientProvider client={qc}><PushSection /></QueryClientProvider>)
  return screen.getByRole('switch', { name: TOGGLE })
}

describe('the Web Push toggle for a teammate', () => {
  it('cannot be turned on, and says why', async () => {
    const toggle = mount({ teammate: true, subscribed: false })
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    expect(mockPush.subscribe).not.toHaveBeenCalled()
    expect(await screen.findAllByTestId('owner-only-notice')).toHaveLength(1)
  })

  it('can still be turned off', () => {
    const toggle = mount({ teammate: true, subscribed: true })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(toggle).not.toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(toggle)
    expect(mockPush.unsubscribe).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('owner-only-notice')).toBeNull()
  })
})

// Where the browser has no Push API the page draws a hint and no toggle. On an
// iOS Safari tab that hint says to install the app, which would show a teammate
// whose turn-on is held the same held toggle.
const INSTALL_HINT = i18nT('pages.settings.notificationsPanel.push_install_hint')
const UNSUPPORTED = i18nT('pages.settings.notificationsPanel.push_unsupported')

function mountWithoutPush({ viewer, needsInstall, turnOnHeld = viewer !== 'owner' }: { viewer: 'owner' | 'teammate' | 'unanswered'; needsInstall: boolean; turnOnHeld?: boolean }) {
  held.actions = new Set(turnOnHeld ? ['web_push.subscribe'] : [])
  mockPush.supported = false
  mockPush.needsInstall = needsInstall
  const owner = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(
    () => (viewer === 'unanswered' ? new Promise<never>(() => {}) : Promise.resolve(viewer === 'owner')),
  )
  onTestFinished(() => {
    held.actions = new Set()
    mockPush.supported = true
    mockPush.needsInstall = false
    owner.mockRestore()
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  if (viewer !== 'unanswered') qc.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], viewer === 'owner')
  render(<QueryClientProvider client={qc}><PushSection /></QueryClientProvider>)
  expect(screen.queryByRole('switch', { name: TOGGLE })).toBeNull()
}

describe('the Web Push section where the browser has no Push API', () => {
  it('tells a teammate on an iOS Safari tab that the owner turns push on, not to install the app', async () => {
    mountWithoutPush({ viewer: 'teammate', needsInstall: true })
    expect(await screen.findAllByTestId('owner-only-notice')).toHaveLength(1)
    expect(screen.queryByText(INSTALL_HINT)).toBeNull()
  })

  it('tells the owner on an iOS Safari tab to install the app, as before', () => {
    mountWithoutPush({ viewer: 'owner', needsInstall: true })
    expect(screen.getByText(INSTALL_HINT)).toBeInTheDocument()
    expect(screen.queryByTestId('owner-only-notice')).toBeNull()
  })

  it('keeps the install hint on an iOS Safari tab while the gateway has not said who is looking', () => {
    mountWithoutPush({ viewer: 'unanswered', needsInstall: true })
    expect(screen.getByText(INSTALL_HINT)).toBeInTheDocument()
    expect(screen.queryByTestId('owner-only-notice')).toBeNull()
  })

  it('keeps the install hint on an iOS Safari tab for a teammate whose turn-on is not held', () => {
    mountWithoutPush({ viewer: 'teammate', needsInstall: true, turnOnHeld: false })
    expect(screen.getByText(INSTALL_HINT)).toBeInTheDocument()
    expect(screen.queryByTestId('owner-only-notice')).toBeNull()
  })

  it('tells a teammate whose browser cannot push at all just that, as before', () => {
    mountWithoutPush({ viewer: 'teammate', needsInstall: false })
    expect(screen.getByText(UNSUPPORTED)).toBeInTheDocument()
    expect(screen.queryByTestId('owner-only-notice')).toBeNull()
  })
})

describe('the Web Push toggle for the owner', () => {
  it('turns on as before, with no notice', () => {
    const toggle = mount({ teammate: false, subscribed: false })
    expect(toggle).not.toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(toggle)
    expect(mockPush.subscribe).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('owner-only-notice')).toBeNull()
  })

  it('turns off as before', () => {
    const toggle = mount({ teammate: false, subscribed: true })
    fireEvent.click(toggle)
    expect(mockPush.unsubscribe).toHaveBeenCalledTimes(1)
  })
})
