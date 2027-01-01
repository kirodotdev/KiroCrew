import { afterEach, describe, expect, it, vi } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'

import { KAS_ENGINE_KEY, KAS_STATE_KEY, kasRecipesKey, kasStepTranscriptKey } from '../../components/workflows/kas/useKasWorkflows'
import { refreshKasStepTranscript, refreshKasWorkflowReads, refreshKasWorkflowState } from './kasWorkflows'

const clients: QueryClient[] = []
const stops: (() => void)[] = []

afterEach(() => {
  for (const stop of stops.splice(0)) stop()
  for (const client of clients.splice(0)) client.clear()
})

/** A query client whose `queryKey` is read by `queryFn` and watched by one observer, so a read goes out for it. */
function watched(queryKey: readonly unknown[], queryFn: () => Promise<unknown>, seed?: unknown): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  clients.push(client)
  if (seed !== undefined) client.setQueryData(queryKey, seed)
  const observer = new QueryObserver(client, { queryKey, queryFn })
  stops.push(observer.subscribe(() => {}))
  return client
}

/** A read that answers `value` once `answer` is called. */
function held<T>(value: T): { promise: Promise<T>; answer: () => void } {
  let answer!: () => void
  const promise = new Promise<T>(resolve => {
    answer = () => resolve(value)
  })
  return { promise, answer }
}

describe('refreshKasWorkflowState', () => {
  it('a revision frame while the first live-state read is out reads the state again once that read answers', async () => {
    // Given: the tab's first live-state read out, its answer from before a change
    const first = held({ runs: ['before'] })
    const queryFn = vi.fn().mockReturnValueOnce(first.promise).mockResolvedValue({ runs: ['after'] })
    const client = watched(KAS_STATE_KEY, queryFn)
    await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(1))
    // When: the change's frame arrives, then the first read answers
    refreshKasWorkflowState(client)
    first.answer()
    // Then: a second read follows, and its answer is the one kept
    await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(2))
    await vi.waitFor(() => expect(client.getQueryData(KAS_STATE_KEY)).toEqual({ runs: ['after'] }))
  })

  it('revision frames while a read with data is out let it answer, then read the state once more', async () => {
    // Given: a cached live state, and a read of it out
    const out = held({ runs: ['before'] })
    const after = held({ runs: ['after'] })
    const queryFn = vi.fn().mockReturnValueOnce(out.promise).mockReturnValue(after.promise)
    const client = watched(KAS_STATE_KEY, queryFn, { runs: ['cached'] })
    await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(1))
    // When: two frames arrive, and the read answers after them
    refreshKasWorkflowState(client)
    refreshKasWorkflowState(client)
    out.answer()
    // Then: its answer is kept until the one read the frames made answers
    await vi.waitFor(() => expect(client.getQueryData(KAS_STATE_KEY)).toEqual({ runs: ['before'] }))
    after.answer()
    await vi.waitFor(() => expect(client.getQueryData(KAS_STATE_KEY)).toEqual({ runs: ['after'] }))
    await vi.waitFor(() => expect(client.isFetching()).toBe(0))
    expect(queryFn).toHaveBeenCalledTimes(2)
  })
})

describe('refreshKasStepTranscript', () => {
  it("a step transcript frame while the step's first transcript read is out reads it again once that read answers", async () => {
    // Given: the step's first transcript read out, its answer from before the step changed
    const key = kasStepTranscriptKey('wf-1', 'plan')
    const first = held({ entries: ['before'] })
    const queryFn = vi.fn().mockReturnValueOnce(first.promise).mockResolvedValue({ entries: ['after'] })
    const client = watched(key, queryFn)
    await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(1))
    // When: the step's frame arrives, then the first read answers
    refreshKasStepTranscript(client, { workflowId: 'wf-1', nodeId: 'plan' })
    first.answer()
    // Then: a second read follows, and its answer is the one kept
    await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(2))
    await vi.waitFor(() => expect(client.getQueryData(key)).toEqual({ entries: ['after'] }))
  })
})

describe('refreshKasWorkflowReads', () => {
  it("a socket open while a project's first recipe list read is out reads the list again once that read answers", async () => {
    // Given: a project's first recipe list read out, its answer from before a gateway restart
    const key = kasRecipesKey('/work/a')
    const first = held({ recipes: ['before'] })
    const queryFn = vi.fn().mockReturnValueOnce(first.promise).mockResolvedValue({ recipes: ['after'] })
    const client = watched(key, queryFn)
    await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(1))
    // When: the socket opens again, then the first read answers
    refreshKasWorkflowReads(client)
    first.answer()
    // Then: a second read follows, and its answer is the one kept
    await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(2))
    await vi.waitFor(() => expect(client.getQueryData(key)).toEqual({ recipes: ['after'] }))
  })

  it('a socket open reads the engine probe again for a view that shows it', async () => {
    // Given: a view on a gateway that answered with Crew's engine
    const queryFn = vi.fn().mockResolvedValueOnce({ engine: 'crew' }).mockResolvedValue({ engine: 'kas' })
    const client = watched(KAS_ENGINE_KEY, queryFn)
    await vi.waitFor(() => expect(client.getQueryData(KAS_ENGINE_KEY)).toEqual({ engine: 'crew' }))
    // When: the gateway restarts on Kiro Agent, and the socket opens again
    refreshKasWorkflowReads(client)
    // Then: the view follows the new answer
    await vi.waitFor(() => expect(client.getQueryData(KAS_ENGINE_KEY)).toEqual({ engine: 'kas' }))
    expect(queryFn).toHaveBeenCalledTimes(2)
  })

  it('a socket open sends no probe where no view shows it', async () => {
    // Given: a probe whose view has closed, and a tab that never had one
    const queryFn = vi.fn().mockResolvedValue({ engine: 'crew' })
    const closed = watched(KAS_ENGINE_KEY, queryFn)
    await vi.waitFor(() => expect(closed.getQueryData(KAS_ENGINE_KEY)).toEqual({ engine: 'crew' }))
    for (const stop of stops.splice(0)) stop()
    const never = new QueryClient()
    clients.push(never)
    // When: the socket opens again in both
    refreshKasWorkflowReads(closed)
    refreshKasWorkflowReads(never)
    // Then: no request goes out; the next view that opens reads again
    expect(queryFn).toHaveBeenCalledTimes(1)
    expect(closed.isFetching()).toBe(0)
    expect(closed.getQueryState(KAS_ENGINE_KEY)?.isInvalidated).toBe(true)
    expect(never.getQueryCache().getAll()).toEqual([])
  })
})
