/**
 * The one ['update-info'] query and the helpers around it: what the query
 * reads from the bridge, how a bridge write's answer is stored, and when a
 * bridge counts as able to read and write the auto-download preference.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { QueryClient } from '@tanstack/react-query'

import { hasAutoDownload, storeAnsweredUpdateInfo, updateInfoQuery } from './updateInfoQuery'

const original = window.updateAPI

afterEach(() => {
  window.updateAPI = original
})

describe('updateInfoQuery', () => {
  it('reads the bridge info, and null when the bridge has no getInfo', async () => {
    window.updateAPI = { getInfo: vi.fn().mockResolvedValue({ version: '1.2.3' }) } as unknown as UpdateAPI
    await expect(updateInfoQuery.queryFn()).resolves.toEqual({ version: '1.2.3' })
    window.updateAPI = {} as unknown as UpdateAPI
    await expect(updateInfoQuery.queryFn()).resolves.toBeNull()
  })
})

describe('storeAnsweredUpdateInfo', () => {
  it('merges an answer that carries info over the cached entry', () => {
    const qc = new QueryClient()
    qc.setQueryData(updateInfoQuery.queryKey, { version: '1.0.0', lastState: 'idle' })
    storeAnsweredUpdateInfo(qc, { ok: true, info: { version: '1.0.0', autoDownload: false } } as unknown as UpdateResult)
    expect(qc.getQueryData(updateInfoQuery.queryKey)).toEqual({ version: '1.0.0', lastState: 'idle', autoDownload: false })
  })

  it('re-reads when the answer has no info or was refused', () => {
    const qc = new QueryClient()
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    storeAnsweredUpdateInfo(qc, { ok: false } as unknown as UpdateResult)
    storeAnsweredUpdateInfo(qc, undefined)
    expect(invalidate).toHaveBeenCalledTimes(2)
    expect(invalidate).toHaveBeenCalledWith({ queryKey: updateInfoQuery.queryKey })
  })
})

describe('hasAutoDownload', () => {
  it('needs both getInfo and setAutoDownload', () => {
    expect(hasAutoDownload(undefined)).toBe(false)
    expect(hasAutoDownload({ getInfo: vi.fn() } as unknown as UpdateAPI)).toBe(false)
    expect(hasAutoDownload({ getInfo: vi.fn(), setAutoDownload: vi.fn() } as unknown as UpdateAPI)).toBe(true)
  })
})
