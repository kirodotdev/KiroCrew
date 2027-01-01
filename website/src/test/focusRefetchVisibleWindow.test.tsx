/**
 * Two windows side by side both stay visible, so moving between them fires the
 * window's `focus` and no `visibilitychange`. Each read here must go out again on
 * that `focus`, or this window keeps showing what the other one changed.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider, focusManager } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import { api, type SlackSharedAccessData } from '../api/client'
import { newQueryClient } from '../api/queryClient'
import { resetMarketAccountsForTests, useMarketRegistries } from '../components/appstore/marketAccount'
import { useSlotEnvironmentPlacement } from '../components/sessionEnvironmentHooks'
import { useGatewayAutoUpdate } from '../hooks/useGatewayAutoUpdate'
import { SlackSharedAccess } from '../pages/settings/SlackSharedAccess'
import { renderWithProviders } from './helpers'

/** The dashboard's own client, so its `staleTime: Infinity` default applies. */
function wrapper() {
  const qc = newQueryClient()
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

const focusWindow = () => act(() => { fireEvent.focus(window) })

beforeEach(() => { resetMarketAccountsForTests() })
afterEach(() => {
  focusManager.setFocused(undefined)
  vi.restoreAllMocks()
})

describe('a visible window that takes focus reads again', () => {
  it('whether Slack access is shared', async () => {
    let enabled = true
    vi.spyOn(api, 'getSlackSharedAccess')
      .mockImplementation(async (): Promise<SlackSharedAccessData> => ({ enabled, users: [], read_only: false }))
    renderWithProviders(<SlackSharedAccess />)
    const access = await screen.findByRole('switch', { name: 'Share Slack access' })
    await waitFor(() => expect(access).toHaveAttribute('aria-checked', 'true'))
    enabled = false
    focusWindow()
    await waitFor(() => expect(access).toHaveAttribute('aria-checked', 'false'))
  })

  it('where a chat runs', async () => {
    let profile: string | null = null
    vi.spyOn(api, 'chatSlotEnvironment').mockImplementation(async () => ({ profile, profiles: [] }))
    const { result } = renderHook(() => useSlotEnvironmentPlacement('chat-1'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.remote).toBeNull())
    profile = 'dev'
    focusWindow()
    await waitFor(() => expect(result.current.remote?.profile).toBe('dev'))
  })

  it('which account each app store is signed in to', async () => {
    let account = ''
    vi.spyOn(api, 'getMarketRegistries').mockImplementation(async () => ({
      offers: [], added: [], status: { store: { state: account ? 'signed_in' : 'unknown', account } },
    }))
    const { result } = renderHook(() => useMarketRegistries(), { wrapper: wrapper() })
    await waitFor(() => expect(result.current?.status?.store?.account).toBe(''))
    account = 'alice'
    focusWindow()
    await waitFor(() => expect(result.current?.status?.store?.account).toBe('alice'))
  })

  it('whether config.local.json pins the overnight update', async () => {
    let pinned = true
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ overnight_update: false })
    vi.spyOn(api, 'autoUpdatePin').mockImplementation(async () => ({ overlay_override: pinned }))
    const { result } = renderHook(() => useGatewayAutoUpdate(), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.overlayPinned).toBe(true))
    pinned = false
    focusWindow()
    await waitFor(() => expect(result.current.overlayPinned).toBe(false))
  })
})

describe('what a focus read leaves alone', () => {
  it('sends nothing while there is no chat to read', () => {
    const read = vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] })
    renderHook(() => useSlotEnvironmentPlacement(null), { wrapper: wrapper() })
    focusWindow()
    expect(read).not.toHaveBeenCalled()
  })

  it('sends one read when a tab is shown and focused at once, however many components read it', async () => {
    const read = vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] })
    const { result } = renderHook(
      () => [useSlotEnvironmentPlacement('chat-1'), useSlotEnvironmentPlacement('chat-1')],
      { wrapper: wrapper() },
    )
    await waitFor(() => expect(result.current[0].remote).toBeNull())
    expect(read).toHaveBeenCalledTimes(1)
    let answer: () => void = () => {}
    read.mockImplementation(() => new Promise(resolve => { answer = () => resolve({ profile: 'dev', profiles: [] }) }))
    act(() => {
      focusManager.setFocused(false)
      focusManager.setFocused(true)
      fireEvent.focus(window)
    })
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    await act(async () => { answer() })
    await waitFor(() => expect(result.current[0].remote?.profile).toBe('dev'))
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('stops reading once the component is gone', async () => {
    const read = vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] })
    const { result, unmount } = renderHook(() => useSlotEnvironmentPlacement('chat-1'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.remote).toBeNull())
    unmount()
    focusWindow()
    expect(read).toHaveBeenCalledTimes(1)
  })
})
