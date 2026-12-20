/**
 * The desktop shell's purge of the dashboard origin's HTTP cache, which the
 * page's own reloads onto a newer build ask for first. A reload reads the HTTP
 * cache, so without it a stale entry there can bring the window back blank.
 */
import { afterEach, describe, it, expect, vi } from 'vitest'

import { SHELL_CACHE_CLEAR_TIMEOUT_MS, clearShellHttpCache } from '../lib/shellHttpCache'

type Bridge = { clearShellHttpCache?: () => Promise<unknown> }

function withBridge(bridge: Bridge | undefined) {
  ;(window as unknown as { electronAPI?: Bridge }).electronAPI = bridge
}

describe('clearShellHttpCache', () => {
  afterEach(() => {
    delete (window as unknown as { electronAPI?: Bridge }).electronAPI
    vi.useRealTimers()
  })

  it('answers null with no desktop bridge, so a browser keeps its synchronous reload', () => {
    withBridge(undefined)
    expect(clearShellHttpCache()).toBeNull()
    withBridge({})
    expect(clearShellHttpCache()).toBeNull()
  })

  it("resolves the shell's answer: true only for a purge that ran", async () => {
    const clear = vi.fn().mockResolvedValue(true)
    withBridge({ clearShellHttpCache: clear })
    await expect(clearShellHttpCache()).resolves.toBe(true)
    expect(clear).toHaveBeenCalledWith()

    withBridge({ clearShellHttpCache: vi.fn().mockResolvedValue(false) })
    await expect(clearShellHttpCache()).resolves.toBe(false)
    withBridge({ clearShellHttpCache: vi.fn().mockResolvedValue('yes') })
    await expect(clearShellHttpCache()).resolves.toBe(false)
  })

  it('never rejects: a refused or throwing bridge resolves false', async () => {
    withBridge({ clearShellHttpCache: vi.fn().mockRejectedValue(new Error('restricted to the local dashboard')) })
    await expect(clearShellHttpCache()).resolves.toBe(false)
    withBridge({ clearShellHttpCache: () => { throw new Error('gone') } })
    await expect(clearShellHttpCache()).resolves.toBe(false)
  })

  it('gives up after its timeout, so a shell that never answers cannot hold the reload', async () => {
    vi.useFakeTimers()
    withBridge({ clearShellHttpCache: () => new Promise(() => {}) })
    const pending = clearShellHttpCache()
    let settled: boolean | null = null
    void pending?.then((v) => { settled = v })
    await vi.advanceTimersByTimeAsync(SHELL_CACHE_CLEAR_TIMEOUT_MS - 1)
    expect(settled).toBeNull()
    await vi.advanceTimersByTimeAsync(1)
    expect(settled).toBe(false)
  })
})
