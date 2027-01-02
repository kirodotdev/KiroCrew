/**
 * `api.sourceTitle`'s one benign denial: the 403 `owner_only` a caller that is not the
 * dashboard owner gets. A chip reads the title when its hover bubble opens, so a guest's
 * refusal must not reach the error journal. The read is a POST that still takes its
 * turn at the read gate, so slow hovers cannot hold every connection a send needs.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'
import { READ_GATE_WIDTH, __resetReadGateForTests } from '../api/readGate'
import { recentErrors, __resetErrorJournalForTests } from '../utils/errorReport'

const fetchMock = vi.fn()

beforeEach(() => {
  __resetAuthRecoveryStateForTests()
  __resetReadGateForTests()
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

  it('takes its turn at the read gate', async () => {
    const answers: Array<(r: Response) => void> = []
    fetchMock.mockImplementation(() => new Promise<Response>(answer => { answers.push(answer) }))
    const title = () => new Response(JSON.stringify({ title: 'Fix' }), { status: 200, headers: { 'content-type': 'application/json' } })
    /** Let the promise chains between an answer and the next read's start run. */
    const settle = () => new Promise(resolve => setTimeout(resolve, 0))

    const reads = Array.from({ length: READ_GATE_WIDTH + 2 }, (_, n) => api.sourceTitle(`https://github.com/o/r/pull/${n}`))
    expect(fetchMock).toHaveBeenCalledTimes(READ_GATE_WIDTH)

    answers[0](title())
    await settle()
    expect(fetchMock).toHaveBeenCalledTimes(READ_GATE_WIDTH + 1)

    for (const answer of answers) answer(title())
    await settle()
    for (const answer of answers) answer(title())
    await expect(Promise.all(reads)).resolves.toEqual(Array(READ_GATE_WIDTH + 2).fill({ title: 'Fix' }))
  })
})
