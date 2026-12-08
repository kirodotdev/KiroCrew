/**
 * `api.sourceTitle`'s one benign denial: the 403 `owner_only` a caller that is not the
 * dashboard owner gets. A chip reads the title when its hover bubble opens, so a guest's
 * refusal must not reach the error journal.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'
import { recentErrors, __resetErrorJournalForTests } from '../utils/errorReport'

const fetchMock = vi.fn()

beforeEach(() => {
  __resetAuthRecoveryStateForTests()
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  __resetErrorJournalForTests()
})

const failing = (status: number, body: Record<string, unknown>) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

describe('api.sourceTitle', () => {
  it('keeps a non-owner refusal out of the error journal', async () => {
    fetchMock.mockResolvedValue(failing(403, { error: 'forbidden', code: 'owner_only' }))
    await expect(api.sourceTitle('https://github.com/o/r/pull/12')).rejects.toBeInstanceOf(ApiError)
    expect(recentErrors()).toHaveLength(0)
  })

  it('journals a refusal without that code', async () => {
    fetchMock.mockResolvedValue(failing(403, { error: 'forbidden' }))
    await expect(api.sourceTitle('https://github.com/o/r/pull/12')).rejects.toBeInstanceOf(ApiError)
    expect(recentErrors()).toHaveLength(1)
  })
})
