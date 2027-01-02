import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, waitFor, act } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// Mock api.branding at module level. Tests drive it per-case; the provider
// fetches through React Query and reads again on its own interval, so a failed
// first fetch followed by a success must still land directLocal true. We mock at
// the api layer, not the hook, so the provider path (and that interval) is
// genuinely exercised.
const brandingMock = vi.fn()

vi.mock('../api/client', () => ({
  api: { branding: (...args: unknown[]) => brandingMock(...args) },
}))

// Import the real provider + hook (after the mock is installed).
import { BrandingProvider, useBranding } from '../hooks/useBranding'

// In production BrandingProvider runs on the app-wide QueryClient; tests supply
// their own so the ambient client the provider relies on is present. It needs no
// retry settings: the branding query turns React Query's own retry off.
function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient()
  return (
    <QueryClientProvider client={client}>
      <BrandingProvider>{children}</BrandingProvider>
    </QueryClientProvider>
  )
}

describe('useBranding — directLocal mapping', () => {
  beforeEach(() => {
    // Each wrapper mount builds its own test client, so cases stay cache
    // isolated; only the shared api mock needs resetting between them.
    vi.clearAllMocks()
  })

  it('maps direct_local: true from the branding response to directLocal === true', async () => {
    brandingMock.mockResolvedValue({ bot_name: 'Bot', avatar: '/a.png', direct_local: true })
    const { result } = renderHook(() => useBranding(), { wrapper })

    await waitFor(() => expect(result.current.directLocal).toBe(true))
    expect(result.current.botName).toBe('Bot')
    expect(result.current.avatar).toBe('/a.png')
  })

  it('defaults directLocal to false when the response omits direct_local', async () => {
    brandingMock.mockResolvedValue({ bot_name: 'Remote', avatar: '/b.png' })
    const { result } = renderHook(() => useBranding(), { wrapper })

    await waitFor(() => expect(result.current.botName).toBe('Remote'))
    expect(result.current.directLocal).toBe(false)
  })

  // The other half of the OS-desktop gate: whether the gateway host can open a
  // file manager right now. Absent reads as false, so a gateway that did not
  // say offers no file manager rather than one that can only copy.
  it('maps desktop_launcher, and reads its absence as false', async () => {
    brandingMock.mockResolvedValueOnce({ bot_name: 'Host', avatar: '/a.png', direct_local: true, desktop_launcher: true })
    const withLauncher = renderHook(() => useBranding(), { wrapper })
    await waitFor(() => expect(withLauncher.result.current.desktopLauncher).toBe(true))

    brandingMock.mockResolvedValueOnce({ bot_name: 'Headless', avatar: '/a.png', direct_local: true })
    const without = renderHook(() => useBranding(), { wrapper })
    await waitFor(() => expect(without.result.current.botName).toBe('Headless'))
    expect(without.result.current.directLocal).toBe(true)
    expect(without.result.current.desktopLauncher).toBe(false)
  })

  it('holds desktopLauncher false while the branding has not loaded', () => {
    brandingMock.mockImplementation(() => new Promise(() => {}))
    const { result } = renderHook(() => useBranding(), { wrapper })
    expect(result.current.desktopLauncher).toBe(false)
  })

  it('holds the defaults (directLocal false) while every fetch fails', async () => {
    brandingMock.mockRejectedValue(new Error('network'))
    const { result } = renderHook(() => useBranding(), { wrapper })

    // Nothing resolved yet, so the provider keeps its defaults.
    expect(result.current.directLocal).toBe(false)
    expect(result.current.botName).toBe('Kiro Crew')
  })

  it('recovers directLocal true when a failed first fetch is followed by a successful retry', async () => {
    // First attempt rejects, the retry resolves with direct_local true. The
    // one-shot useEffect fetch this replaced would have stayed false forever.
    brandingMock
      .mockRejectedValueOnce(new Error('startup blip'))
      .mockResolvedValue({ bot_name: 'Local', avatar: '/c.png', direct_local: true })
    const { result } = renderHook(() => useBranding(), { wrapper })

    await waitFor(() => expect(result.current.directLocal).toBe(true), { timeout: 5000 })
    expect(brandingMock.mock.calls.length).toBeGreaterThan(1)
  })

  describe('after the quick retries have failed', () => {
    afterEach(() => { vi.useRealTimers() })

    it('keeps trying and picks up the branding once the gateway answers', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      // The first read and its three quick retries (1s, 2s and 4s apart) fail;
      // the gateway only answers on a later read, 30s after them.
      brandingMock
        .mockRejectedValueOnce(new Error('down'))
        .mockRejectedValueOnce(new Error('down'))
        .mockRejectedValueOnce(new Error('down'))
        .mockRejectedValueOnce(new Error('down'))
        .mockResolvedValue({ bot_name: 'Back', avatar: '/d.png', direct_local: false })
      const { result } = renderHook(() => useBranding(), { wrapper })

      await act(async () => { await vi.advanceTimersByTimeAsync(20_000) })
      expect(brandingMock).toHaveBeenCalledTimes(4)
      expect(result.current.botName).toBe('Kiro Crew')

      await act(async () => { await vi.advanceTimersByTimeAsync(40_000) })
      await waitFor(() => expect(result.current.botName).toBe('Back'))
    })
  })
})
