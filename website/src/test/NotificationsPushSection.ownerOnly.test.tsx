import { describe, it, expect, vi, onTestFinished } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { api } from '../api/client'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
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
