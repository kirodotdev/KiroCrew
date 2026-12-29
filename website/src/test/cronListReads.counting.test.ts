import { describe, it, expect, vi, afterEach } from 'vitest'
import { api } from '../api/client'

// A refresh frame per write of a batch asks for the job list (and the folders) again while
// the last read is still out. Those callers need a read sent after the one in flight, and
// one such read answers all of them.

const reply = (body: unknown) => ({
  ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
  headers: new Headers({ 'content-type': 'application/json' }),
})

/** `fetch` that holds the first request until `release`, and answers every later one with *later*. */
function fetchHoldingTheFirstRead(later: unknown) {
  let calls = 0
  let release: (body: unknown) => void = () => {}
  const stub = vi.fn((_url: unknown) => {
    calls += 1
    if (calls === 1) return new Promise(resolve => { release = body => resolve(reply(body)) })
    return Promise.resolve(reply(later))
  })
  return { stub, release: (body: unknown) => release(body) }
}

afterEach(() => { vi.unstubAllGlobals() })

const reads = [
  { name: 'api.crons', read: () => api.crons() as Promise<unknown>, body: (id: string) => ({ jobs: [{ id }] }) },
  { name: 'api.cronFolders', read: () => api.cronFolders() as Promise<unknown>, body: (id: string) => [{ id }] },
] as const

describe.each(reads)('$name', ({ name, read, body }) => {
  it.each([10, 50, 200])('answers %i callers that ask while a read is out with one read sent after it', async (callers) => {
    const { stub, release } = fetchHoldingTheFirstRead(body('after'))
    vi.stubGlobal('fetch', stub)
    const first = read()
    const later = Array.from({ length: callers }, () => read())
    await vi.waitFor(() => expect(stub).toHaveBeenCalled())
    release(body('before'))
    expect(await first).toEqual(body('before'))
    for (const answered of await Promise.all(later)) expect(answered).toEqual(body('after'))
    expect(
      stub.mock.calls.length,
      `${stub.mock.calls.length} ${name}() requests for ${callers + 1} callers while one read was out; one read sent after it answers the ${callers} later ones`,
    ).toBe(2)
  })
})
