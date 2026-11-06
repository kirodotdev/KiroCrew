/**
 * `useTerminalHostOwner({ fetch: false })`, the Command Bar root's read: it sends no
 * request and rules from the cached answers only, so a teammate is never treated as the
 * owner there, while the owner still is.
 */
import { createElement, type ReactNode } from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { api } from '../api/client'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { useTerminalHostOwner } from '../components/TerminalOffNotice'

// So the harness's owner default cannot mask the fetch:false rule.
vi.unmock('../hooks/sharedCrew/useOwnerOnlyAction')

const OWNER_OK = [...sharedCrewKeys.viewer, 'owner-ok']
const OWNER_ONLY = [...sharedCrewKeys.viewer, 'owner-only-actions']

function cacheOnly(seed: (client: QueryClient) => void) {
  const ownerOk = vi.spyOn(api, 'viewerOwnerOk')
  const list = vi.spyOn(api, 'viewerOwnerOnlyActions')
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  seed(client)
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children)
  const { result } = renderHook(() => useTerminalHostOwner({ fetch: false }), { wrapper })
  expect([ownerOk.mock.calls.length, list.mock.calls.length]).toEqual([0, 0])
  return result.current
}

describe('useTerminalHostOwner from the cache only', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('is false for a teammate whose cached list keeps config.security', () => {
    expect(cacheOnly(c => { c.setQueryData(OWNER_OK, false); c.setQueryData(OWNER_ONLY, ['config.security']) })).toBe(false)
  })

  it('is false for a teammate before the owner-only list is cached', () => {
    expect(cacheOnly(c => { c.setQueryData(OWNER_OK, false) })).toBe(false)
  })

  it('is false before anything says who the viewer is', () => {
    expect(cacheOnly(() => {})).toBe(false)
  })

  it('is true for the owner', () => {
    expect(cacheOnly(c => { c.setQueryData(OWNER_OK, true) })).toBe(true)
  })

  it('follows the list when it lands in the cache after the first render', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(OWNER_OK, false)
    const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children)
    const { result } = renderHook(() => useTerminalHostOwner({ fetch: false }), { wrapper })
    expect(result.current).toBe(false)
    act(() => { client.setQueryData(OWNER_ONLY, ['bot.delete']) })
    await waitFor(() => expect(result.current).toBe(true))
  })

  it('is true for a teammate whose cached list leaves config.security out', () => {
    expect(cacheOnly(c => { c.setQueryData(OWNER_OK, false); c.setQueryData(OWNER_ONLY, ['bot.delete']) })).toBe(true)
  })
})

describe('useTerminalHostOwner leaves the owner-only list read as useOwnerOnlyAction set it', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('a failed list read is asked again once per invalidate, with no retry', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(false)
    const list = vi.spyOn(api, 'viewerOwnerOnlyActions').mockRejectedValue(new Error('list read failed'))
    // A client that retries by default, as the dashboard's does.
    const client = new QueryClient({ defaultOptions: { queries: { retry: 1, retryDelay: 0 } } })
    const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children)
    renderHook(() => useTerminalHostOwner(), { wrapper })
    await waitFor(() => expect(client.getQueryState(OWNER_ONLY)?.status).toBe('error'))
    list.mockClear()
    await client.invalidateQueries({ queryKey: sharedCrewKeys.all })
    await waitFor(() => expect(client.getQueryState(OWNER_ONLY)?.fetchStatus).toBe('idle'))
    expect(list).toHaveBeenCalledTimes(1)
  })
})
