/**
 * `useSandboxDoc` hands an MCP App's policy to the stash, so the stashed
 * document's CSP keeps what the app's frame grants; with none it mints exactly as before.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'

vi.mock('../api/client', () => ({
  api: { sandboxDocUrl: vi.fn().mockResolvedValue({ url: '/sandbox-doc/d1/t1' }) },
}))
import { api } from '../api/client'
import { useSandboxDoc } from '../hooks/useSandboxDoc'

// The url lands after the mocked mint promise settles; an explicit budget.
const MINT_WAIT = { timeout: 5000 }

describe('useSandboxDoc connect origins', () => {
  beforeEach(() => vi.mocked(api.sandboxDocUrl).mockClear())

  it('passes an MCP App policy to the stash', async () => {
    const { result } = renderHook(() => useSandboxDoc('<p>app</p>', { connect: ['https://api.example.com'], resource: ['https://cdn.example.com'], frame: [], base_uri: [] }))
    await waitFor(() => expect(result.current.url).toBe('/sandbox-doc/d1/t1'), MINT_WAIT)
    expect(api.sandboxDocUrl).toHaveBeenCalledWith('<p>app</p>', { connect: ['https://api.example.com'], resource: ['https://cdn.example.com'], frame: [], base_uri: [] })
  })

  it('mints with the html alone when there are none', async () => {
    const { result } = renderHook(() => useSandboxDoc('<p>widget</p>'))
    await waitFor(() => expect(result.current.url).toBe('/sandbox-doc/d1/t1'), MINT_WAIT)
    expect(api.sandboxDocUrl).toHaveBeenCalledWith('<p>widget</p>')
  })

  it('mints once for an equal policy passed afresh each render', async () => {
    const { result, rerender } = renderHook(() => useSandboxDoc('<p>app</p>', { connect: ['https://api.example.com'], resource: ['https://cdn.example.com'], frame: [], base_uri: [] }))
    await waitFor(() => expect(result.current.url).toBe('/sandbox-doc/d1/t1'), MINT_WAIT)
    rerender()
    expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1)
  })
})
