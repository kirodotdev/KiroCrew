import { describe, it, expect, vi, afterEach } from 'vitest'
import { api } from '../api/client'

// A job list asked for while another list read is out must not be answered by that read:
// it may have been sent before the change the caller was told about. Callers behind a
// read share one follow-up read, sent after the read in flight ends.

function deferredFetch() {
  const pending: Array<(body: unknown) => void> = []
  const stub = vi.fn((_url: unknown) => new Promise(resolve => {
    pending.push(body => resolve({
      ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
      headers: new Headers({ 'content-type': 'application/json' }),
    }))
  }))
  return { stub, answer: (i: number, body: unknown) => pending[i](body) }
}

afterEach(() => { vi.unstubAllGlobals() })

describe('api.crons with reads in flight', () => {
  it('answers a caller that arrives mid-read from a read sent after it, shared by every such caller', async () => {
    const { stub, answer } = deferredFetch()
    vi.stubGlobal('fetch', stub)
    const first = api.crons()
    const second = api.crons()
    const third = api.crons()
    expect(stub).toHaveBeenCalledTimes(1)
    answer(0, { jobs: [{ id: 'old' }] })
    expect((await first).jobs).toEqual([{ id: 'old' }])
    await vi.waitFor(() => expect(stub).toHaveBeenCalledTimes(2))
    answer(1, { jobs: [{ id: 'new' }] })
    expect((await second).jobs).toEqual([{ id: 'new' }])
    expect((await third).jobs).toEqual([{ id: 'new' }])
    expect(stub).toHaveBeenCalledTimes(2)
  })

  it('shares a read sent from the first read\'s own continuation with the callers behind it', async () => {
    const { stub, answer } = deferredFetch()
    vi.stubGlobal('fetch', stub)
    let chained: ReturnType<typeof api.crons> | undefined
    const first = api.crons().then(r => { chained = api.crons(); return r })
    const behind = api.crons()
    answer(0, { jobs: [{ id: 'old' }] })
    await first
    await vi.waitFor(() => expect(stub).toHaveBeenCalledTimes(2))
    answer(1, { jobs: [{ id: 'new' }] })
    expect((await behind).jobs).toEqual([{ id: 'new' }])
    expect((await chained!).jobs).toEqual([{ id: 'new' }])
    expect(stub).toHaveBeenCalledTimes(2)
  })

  it('reads again for a caller that arrives after the read ended', async () => {
    const { stub, answer } = deferredFetch()
    vi.stubGlobal('fetch', stub)
    const first = api.crons()
    answer(0, { jobs: [] })
    await first
    const again = api.crons()
    expect(stub).toHaveBeenCalledTimes(2)
    answer(1, { jobs: [{ id: 'x' }] })
    expect((await again).jobs).toEqual([{ id: 'x' }])
  })

  it('a failed read fails only its own caller; the follow-up read still runs', async () => {
    const ok = { ok: true, status: 200, json: async () => ({ jobs: [{ id: 'a' }] }), headers: new Headers({ 'content-type': 'application/json' }) }
    const stub = vi.fn()
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce(ok)
    vi.stubGlobal('fetch', stub)
    const first = api.crons()
    const second = api.crons()
    await expect(first).rejects.toThrow('down')
    expect((await second).jobs).toEqual([{ id: 'a' }])
    expect(stub).toHaveBeenCalledTimes(2)
  })
})
