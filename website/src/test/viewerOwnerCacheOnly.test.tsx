/**
 * The owner check read from cache only (`enabled = false`): the Command Bar's
 * root reads the cached verdict and sends no `GET /api/auth/me`.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'

const KEY = [...sharedCrewKeys.viewer, 'owner-ok']

afterEach(() => { vi.restoreAllMocks() })

describe('useViewerIsNotOwner, cache only', () => {
  it('reads the cached verdict and sends no request', () => {
    const read = vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    const client = new QueryClient()
    client.setQueryData(KEY, true)
    const { result } = renderHook(() => useViewerIsNotOwner(client, false))
    expect(result.current.owner).toBe(true)
    expect(client.getQueryCache().find({ queryKey: KEY })?.isDisabled()).toBe(true)
    expect(client.isFetching()).toBe(0)
    expect(read).not.toHaveBeenCalled()
  })

  it('sends nothing and stays closed with no cached verdict', () => {
    const read = vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    const client = new QueryClient()
    const { result } = renderHook(() => useViewerIsNotOwner(client, false))
    expect(result.current.owner).toBe(false)
    expect(client.getQueryCache().find({ queryKey: KEY })?.isDisabled()).toBe(true)
    expect(client.isFetching()).toBe(0)
    expect(read).not.toHaveBeenCalled()
  })

  it('still asks the gateway by default', async () => {
    const read = vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    const { result } = renderHook(() => useViewerIsNotOwner(new QueryClient({ defaultOptions: { queries: { retry: false } } })))
    await waitFor(() => expect(result.current.owner).toBe(true))
    expect(read).toHaveBeenCalledTimes(1)
  })
})
