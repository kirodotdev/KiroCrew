/**
 * The title-prompt preview (`TITLE_PROMPT_QUERY_KEY`) is read once with
 * `staleTime: Infinity` and worded in `dashboard.language`. A language saved in
 * any tab reaches every open one only through the `config` refresh frame the
 * gateway pushes once the new value is in force, and a frame sent while the
 * socket was down only through the reconnect re-read.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'

vi.mock('../../api/client', () => ({
  api: { getCredentialRedaction: () => new Promise(() => {}) },
}))

import { TITLE_PROMPT_QUERY_KEY } from '../../api/client/chat'
import { invalidateRefreshQueries, refreshServerStateAfterReconnect } from './serverState'

let qc: QueryClient
let unsubscribe: () => void = () => {}
const settle = () => new Promise(resolve => setTimeout(resolve, 0))

afterEach(() => {
  unsubscribe()
  qc.clear()
})

async function observeTitlePrompt(): Promise<{ reads: () => number }> {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  let reads = 0
  const observer = new QueryObserver(qc, {
    queryKey: TITLE_PROMPT_QUERY_KEY,
    queryFn: async () => { reads += 1; return { default_instructions: '', max_chars: 1, prompts: [] } },
  })
  unsubscribe = observer.subscribe(() => {})
  await settle()
  reads = 0
  return { reads: () => reads }
}

describe('title-prompt cache', () => {
  it('re-reads on the config refresh frame a language change sends', async () => {
    const { reads } = await observeTitlePrompt()
    invalidateRefreshQueries(qc, ['config'])
    await settle()
    expect(reads()).toBe(1)
  })

  it('re-reads after a reconnect, which may have missed that frame', async () => {
    const { reads } = await observeTitlePrompt()
    refreshServerStateAfterReconnect(qc)
    await settle()
    expect(reads()).toBe(1)
  })
})
