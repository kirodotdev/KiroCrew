import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from './apiError'
import { readThroughRestart } from './queryClient'

describe('readThroughRestart', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('rides out the 503 a route answers while the gateway boots', async () => {
    const read = vi.fn<() => Promise<string>>()
      .mockRejectedValueOnce(new ApiError(503, 'Channels are not ready yet; retry shortly'))
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValue('channels')

    const result = readThroughRestart(read)
    await vi.runAllTimersAsync()

    await expect(result).resolves.toBe('channels')
    expect(read).toHaveBeenCalledTimes(3)
  })

  it('throws an answered failure at once', async () => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(new ApiError(500, 'boom'))

    await expect(readThroughRestart(read)).rejects.toMatchObject({ status: 500 })
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('gives up after its retries and throws the last unanswered failure', async () => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(new ApiError(503, 'still booting'))

    const result = readThroughRestart(read)
    const settled = expect(result).rejects.toMatchObject({ status: 503 })
    await vi.runAllTimersAsync()

    await settled
    expect(read).toHaveBeenCalledTimes(7)
  })
})
