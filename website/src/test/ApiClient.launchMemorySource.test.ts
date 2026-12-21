import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../api/client'

afterEach(() => vi.unstubAllGlobals())

it('queries only the account source list for launch', async () => {
  const fetch = vi.fn(async (_url: string) => new Response('{}'))
  vi.stubGlobal('fetch', fetch)
  await api.memoryCloudRestoreInstances()
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/memory/cloud-restore/instances?for_launch=1',
  ])
})
