import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

/**
 * Start in Focus Mode (`dashboard.focus_mode_default`, #58072). Off by default, so
 * a page load keeps focus mode off as before; on, the page turns it on once where
 * focus mode is offered, and never in an embedded pane, a popout or a phone/touch
 * window.
 */

const { kirocrewConfigMock, embedded } = vi.hoisted(() => ({
  kirocrewConfigMock: vi.fn((): Promise<unknown> => Promise.resolve({})),
  embedded: { pane: false },
}))
vi.mock('../../api/client', () => ({ api: { kirocrewConfig: kirocrewConfigMock } }))
vi.mock('../../lib/embedded', async importOriginal => ({
  ...(await importOriginal<typeof import('../../lib/embedded')>()),
  isEmbeddedPane: () => embedded.pane,
}))

import { useFocusModeDefault, __resetFocusModeDefault } from './useFocusModeDefault'
import { focusModeEnabled, setFocusModeEnabled, __resetFocusMode } from '../../hooks/useFocusMode'

function wrapper() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

function seed(dashboard: Record<string, unknown> | undefined) {
  kirocrewConfigMock.mockImplementation(() => Promise.resolve(dashboard === undefined ? {} : { dashboard }))
}

async function loadPage(opts: { offered?: boolean; skip?: boolean } = {}) {
  const props = { offered: opts.offered ?? true, skip: opts.skip ?? false }
  const view = renderHook(p => useFocusModeDefault(p), { wrapper: wrapper(), initialProps: props })
  // Let the config query settle and the effect run, inside act.
  for (let i = 0; i < 3; i++) await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  expect(kirocrewConfigMock).toHaveBeenCalled()
  return view
}

describe('useFocusModeDefault', () => {
  beforeEach(() => {
    __resetFocusMode()
    __resetFocusModeDefault()
    kirocrewConfigMock.mockReset()
    seed(undefined)
    embedded.pane = false
  })

  it('leaves focus mode off when the key is absent (the default is unchanged)', async () => {
    await loadPage()
    expect(focusModeEnabled()).toBe(false)
  })

  it('leaves focus mode off for a non-boolean value', async () => {
    seed({ focus_mode_default: 'true' })
    await loadPage()
    expect(focusModeEnabled()).toBe(false)
  })

  it('leaves focus mode off when the config read fails', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.reject(new Error('down')))
    await loadPage()
    expect(focusModeEnabled()).toBe(false)
  })

  it('turns focus mode on at load when the setting is on', async () => {
    seed({ focus_mode_default: true })
    await loadPage()
    await waitFor(() => expect(focusModeEnabled()).toBe(true))
  })

  it('decides once per page load, so the user turning it off sticks across remounts', async () => {
    seed({ focus_mode_default: true })
    const first = await loadPage()
    await waitFor(() => expect(focusModeEnabled()).toBe(true))
    act(() => setFocusModeEnabled(false))
    first.unmount()
    await loadPage()
    expect(focusModeEnabled()).toBe(false)
  })

  it('keeps the choice of a person who toggled before the config answered', async () => {
    let answer: (v: unknown) => void = () => {}
    kirocrewConfigMock.mockImplementation(() => new Promise(r => { answer = r }))
    renderHook(p => useFocusModeDefault(p), { wrapper: wrapper(), initialProps: { offered: true, skip: false } })
    act(() => setFocusModeEnabled(true))
    act(() => setFocusModeEnabled(false))
    await act(async () => { answer({ dashboard: { focus_mode_default: true } }) })
    for (let i = 0; i < 3; i++) await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(focusModeEnabled()).toBe(false)
  })

  it('does nothing where focus mode is not offered (phone or touch screen)', async () => {
    seed({ focus_mode_default: true })
    await loadPage({ offered: false })
    expect(focusModeEnabled()).toBe(false)
  })

  it('does nothing in a popout or embed window', async () => {
    seed({ focus_mode_default: true })
    await loadPage({ skip: true })
    expect(focusModeEnabled()).toBe(false)
  })

  it('does nothing in an embedded pane, which follows the host window', async () => {
    seed({ focus_mode_default: true })
    embedded.pane = true
    await loadPage()
    expect(focusModeEnabled()).toBe(false)
  })
})
