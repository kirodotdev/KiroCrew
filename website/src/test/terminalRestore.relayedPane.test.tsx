/**
 * A relayed remote pane has no terminal: the relay refuses the terminal routes,
 * so the shell's terminal probe reports it off there even when the remote's own
 * answer says enabled. A direct pane keeps the remote's answer.
 */
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const relay = vi.hoisted(() => ({ on: false }))

vi.mock('../lib/basePath', async importOriginal => ({
  ...(await importOriginal<typeof import('../lib/basePath')>()),
  isRelayedPane: () => relay.on,
}))

import { useTerminalRestoreProbe } from '../shell/boot/terminalRestore'
import { isTerminalEnabled, setTerminalEnabledFlag } from '../utils/terminalRegistry'

// The flag is set after the terminal probe query settles; an explicit budget
// rather than the default 1 s.
const PROBE_WAIT = { timeout: 5000 }

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe('the terminal probe in a relayed pane', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    setTerminalEnabledFlag(false)
  })

  it.each([
    [true, false],
    [false, true],
  ])('relayed=%s reports the terminal enabled=%s', async (relayed, enabled) => {
    relay.on = relayed
    // Start from the opposite value, so the probe's own write is what is seen.
    setTerminalEnabledFlag(!enabled)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ enabled: true, sessions: [] }))))
    renderHook(() => useTerminalRestoreProbe(), { wrapper })
    await waitFor(() => expect(isTerminalEnabled()).toBe(enabled), PROBE_WAIT)
  })
})
