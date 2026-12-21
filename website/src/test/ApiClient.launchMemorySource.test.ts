import { afterEach, expect, it, vi } from 'vitest'
import { api } from '../api/client'

afterEach(() => vi.unstubAllGlobals())

it('opts into launch discovery without changing first-run discovery', async () => {
  const fetch = vi.fn(async (_url: string) => new Response('{}'))
  vi.stubGlobal('fetch', fetch)
  await api.memoryCloudRestoreInstances()
  await api.memoryCloudRestoreInstances({ forLaunch: true })
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/memory/cloud-restore/instances', '/api/memory/cloud-restore/instances?for_launch=1',
  ])
})
