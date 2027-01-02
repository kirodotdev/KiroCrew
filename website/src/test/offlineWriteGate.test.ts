/**
 * In an embedded pane that is offline the API client sends no write: it fails
 * at once, as an unreachable gateway would, and the query client runs
 * mutations instead of pausing them, so nothing waits and lands on reconnect
 * with no new press. Reads still go out.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

import { api } from '../api/client'
import { newQueryClient } from '../api/queryClient'
import { noteConnection, resetOfflineClock } from '../lib/offlineReading'

const ok = () => new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'Content-Type': 'application/json' } })

afterEach(() => { resetOfflineClock(); vi.unstubAllGlobals() })

describe('offline write gate', () => {
  it('refuses a write while the pane is offline and sends it once it is back', async () => {
    const fetchSpy = vi.fn(async () => ok())
    vi.stubGlobal('fetch', fetchSpy)
    noteConnection(true)
    await expect(api.setSlotFolder('chat-1-100', 'work')).rejects.toBeInstanceOf(TypeError)
    expect(fetchSpy).not.toHaveBeenCalled()

    noteConnection(false)
    await api.setSlotFolder('chat-1-100', 'work')
    expect(fetchSpy).toHaveBeenCalledTimes(1)
    const init = (fetchSpy.mock.calls[0] as unknown as [string, RequestInit])[1]
    expect(init?.method).not.toBe('GET')
  })

  it('runs mutations instead of pausing them in an embedded pane', () => {
    expect(newQueryClient().getDefaultOptions().mutations?.networkMode).toBe('always')
  })
})
