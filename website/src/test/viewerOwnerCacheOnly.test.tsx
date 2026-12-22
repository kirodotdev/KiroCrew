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

afterEach(() => { vi.restoreAllMocks() })

describe('useViewerIsNotOwner, cache only', () => {
  it('reads the cached verdict and sends no request', async () => {
    const read = vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    const client = new QueryClient()
    client.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], true)
    const { result } = renderHook(() => useViewerIsNotOwner(client, false))
    expect(result.current.owner).toBe(true)
    await new Promise(r => setTimeout(r, 20))
    expect(read).not.toHaveBeenCalled()
  })

  it('sends nothing and stays closed with no cached verdict', async () => {
    const read = vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    const { result } = renderHook(() => useViewerIsNotOwner(new QueryClient(), false))
    await new Promise(r => setTimeout(r, 20))
    expect(result.current.owner).toBe(false)
    expect(read).not.toHaveBeenCalled()
  })

  it('still asks the gateway by default', async () => {
    const read = vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    const { result } = renderHook(() => useViewerIsNotOwner(new QueryClient({ defaultOptions: { queries: { retry: false } } })))
    await waitFor(() => expect(result.current.owner).toBe(true))
    expect(read).toHaveBeenCalledTimes(1)
  })
})
