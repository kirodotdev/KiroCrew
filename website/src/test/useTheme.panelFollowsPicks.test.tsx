/**
 * The desktop agent's panel window is a second document the desktop app keeps
 * beside the main window, so it follows the theme the main window picks as it
 * is picked (`hooks/themeFollowsStorage.ts`): the main window writes
 * `mc-theme` / `mc-color-theme`, and `storage` delivers each write to the
 * panel. An ordinary tab keeps the gateway as its source of truth.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../api/client', () => ({
  api: {
    themes: () => Promise.resolve({ themes: [] }),
    themeDetail: () => Promise.resolve(null),
    themeBoot: () => Promise.resolve({ mode: 'light', color: 'kiro' }),
    updateThemeConfig: () => Promise.resolve({}),
  },
}))

import { ThemeProvider, useTheme } from '../hooks/useTheme'
import { DESKTOP_AGENT_PANEL_PATH } from '../lib/framedWindow'

function wrapper({ children }: { children: ReactNode }) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>{children}</ThemeProvider>
    </QueryClientProvider>
  )
}

/** Another document of the dashboard picks *value* for *key*. */
function picked(key: string, value: string) {
  localStorage.setItem(key, value)
  act(() => { window.dispatchEvent(new StorageEvent('storage', { key, newValue: value })) })
}

async function mountedAt(path: string) {
  window.history.replaceState({}, '', path)
  const view = renderHook(() => useTheme(), { wrapper })
  await waitFor(() => expect(view.result.current.preference).toBe('light'))
  return view
}

const start = window.location.pathname

beforeEach(() => {
  localStorage.clear()
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }) as unknown as typeof window.matchMedia
})

afterEach(() => {
  window.history.replaceState({}, '', start)
})

describe('the desktop agent panel follows the theme the main window picks', () => {
  it('repaints in the mode and the theme picked, as each is picked', async () => {
    const { result } = await mountedAt(DESKTOP_AGENT_PANEL_PATH)
    expect(document.documentElement.dataset.mode).toBe('light')
    picked('mc-theme', 'dark')
    expect(result.current.preference).toBe('dark')
    expect(result.current.theme).toBe('dark')
    expect(document.documentElement.dataset.mode).toBe('dark')
    picked('mc-color-theme', 'nord')
    expect(result.current.colorTheme).toBe('nord')
  })

  it('an ordinary tab keeps its own until the gateway says otherwise', async () => {
    const { result } = await mountedAt('/chat')
    picked('mc-theme', 'dark')
    picked('mc-color-theme', 'nord')
    expect(result.current.preference).toBe('light')
    expect(result.current.colorTheme).toBe('kiro')
  })
})
