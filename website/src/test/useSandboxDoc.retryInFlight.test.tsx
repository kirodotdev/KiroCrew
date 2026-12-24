/**
 * `retry` mints again even while a mint is out: the URL is single-use, so a frame that
 * reloaded a spent one stays on its 404 until a fresh mint lands.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'

vi.mock('../api/client', () => ({ api: { sandboxDocUrl: vi.fn() } }))
import { api } from '../api/client'
import { useSandboxDoc } from '../hooks/useSandboxDoc'

describe('useSandboxDoc while a mint is out', () => {
  it('mints again for a spent-URL recovery during a theme-change mint that never settles', async () => {
    const mint = vi.mocked(api.sandboxDocUrl)
      .mockResolvedValueOnce({ url: '/sandbox-doc/light' })
      .mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValueOnce({ url: '/sandbox-doc/recovered' })
    const { result, rerender } = renderHook(({ html }) => useSandboxDoc(html), { initialProps: { html: '<p>light</p>' } })
    await waitFor(() => expect(result.current.url).toBe('/sandbox-doc/light'))
    // A theme change rebuilds the document; its mint does not settle.
    rerender({ html: '<p>dark</p>' })
    expect(mint).toHaveBeenCalledTimes(2)
    // The frame reloaded its spent URL and did not answer the ping.
    act(() => result.current.retry())
    expect(mint).toHaveBeenCalledTimes(3)
    await waitFor(() => expect(result.current.url).toBe('/sandbox-doc/recovered'))
  })
})
