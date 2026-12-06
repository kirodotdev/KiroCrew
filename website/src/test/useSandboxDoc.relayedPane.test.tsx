/**
 * In a relayed pane the runtime base is `/instance-pane/<capability>`, a live
 * bearer credential. A frame document built from model content leaves the pane
 * through `useSandboxDoc`, which scrubs that base first, so no document a
 * widget or MCP App script can read carries the capability.
 */
import { describe, it, expect, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'

const PANE = '/instance-pane/LIVE-cap_123'

vi.mock('../lib/basePath', async importOriginal => {
  const real = await importOriginal<typeof import('../lib/basePath')>()
  return { ...real, withoutPaneBase: (html: string) => real.withoutPaneBase(html, PANE, '') }
})
vi.mock('../api/client', () => ({
  api: { sandboxDocUrl: vi.fn().mockResolvedValue({ url: '/sandbox-doc/d1/t1' }) },
}))
import { api } from '../api/client'
import { useSandboxDoc } from '../hooks/useSandboxDoc'

// The url lands after the mocked mint promise settles; an explicit budget.
const MINT_WAIT = { timeout: 5000 }

describe('useSandboxDoc in a relayed pane', () => {
  it('stashes the document with the pane base scrubbed', async () => {
    const html = `<script src="${PANE}/vendor/tw.js"></script>`
    const { result } = renderHook(() => useSandboxDoc(html))
    await waitFor(() => expect(result.current.url).toBe('/sandbox-doc/d1/t1'), MINT_WAIT)
    const sent = vi.mocked(api.sandboxDocUrl).mock.calls[0][0]
    expect(sent).not.toContain('LIVE-cap_123')
    expect(sent).toBe('<script src="/vendor/tw.js"></script>')
  })
})
