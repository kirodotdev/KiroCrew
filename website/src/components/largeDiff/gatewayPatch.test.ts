import { beforeEach, describe, expect, it, vi } from 'vitest'

const pollFileDiffSummary = vi.fn()
const fetchWholePatch = vi.fn()
vi.mock('../../api/fileDiff', () => ({
  pollFileDiffSummary: (...args: unknown[]) => pollFileDiffSummary(...args),
  fetchWholePatch: (...args: unknown[]) => fetchWholePatch(...args),
}))

import { computeGatewayPatch } from './gatewayPatch'

beforeEach(() => {
  pollFileDiffSummary.mockReset()
  fetchWholePatch.mockReset()
})

describe('computeGatewayPatch', () => {
  it('fetches the whole patch of a modified text diff, against HEAD by default', async () => {
    pollFileDiffSummary.mockResolvedValue({ status: 'modified', view: 'text', diff_id: 'd1' })
    fetchWholePatch.mockResolvedValue('@@ -1 +1 @@\n-a\n+b\n')
    const ac = new AbortController()

    await expect(computeGatewayPatch({ path: '/r/a.txt', slot: 's1' }, 'a.txt', ac.signal)).resolves.toBe('@@ -1 +1 @@\n-a\n+b\n')

    expect(pollFileDiffSummary).toHaveBeenCalledWith({ path: '/r/a.txt', base: 'head', slot: 's1', view: 'text' }, { signal: ac.signal })
    expect(fetchWholePatch).toHaveBeenCalledWith('d1', 'a.txt', ac.signal)
  })

  it('uses the given base and accepts an untracked file', async () => {
    pollFileDiffSummary.mockResolvedValue({ status: 'untracked', view: 'text', diff_id: 'd2' })
    fetchWholePatch.mockResolvedValue('patch')
    await computeGatewayPatch({ path: '/r/b.txt', base: 'index' }, 'b.txt', new AbortController().signal)
    expect(pollFileDiffSummary.mock.calls[0][0]).toMatchObject({ base: 'index' })
  })

  it.each([
    [{ status: 'error', reason: 'too_large', view: 'text' }, 'gateway diff unavailable: too_large'],
    [{ status: 'clean', view: 'text' }, 'gateway diff unavailable: clean'],
    [{ status: 'modified', view: 'media' }, 'gateway diff unavailable: modified'],
  ])('rejects when the gateway has no text patch (%o)', async (summary, message) => {
    pollFileDiffSummary.mockResolvedValue(summary)
    await expect(computeGatewayPatch({ path: '/r/c.png' }, 'c.png', new AbortController().signal)).rejects.toThrow(message)
    expect(fetchWholePatch).not.toHaveBeenCalled()
  })
})
