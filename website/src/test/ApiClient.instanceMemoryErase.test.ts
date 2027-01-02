import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../api/client'

afterEach(() => vi.unstubAllGlobals())

it('asks this gateway for one erase step of the named crew and sends nothing else', async () => {
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) =>
    new Response('{"state":"done","deleted":0,"remaining":0,"reason":""}'))
  vi.stubGlobal('fetch', fetch)

  const answer = await api.eraseInstanceMemory('a b')

  expect(answer.state).toBe('done')
  expect(fetch.mock.calls).toHaveLength(1)
  const [url, init] = fetch.mock.calls[0]
  expect(url).toBe('/api/instances/a%20b/memory-erase')
  expect(init?.method).toBe('POST')
  expect(init?.body).toBe('{}')
})
