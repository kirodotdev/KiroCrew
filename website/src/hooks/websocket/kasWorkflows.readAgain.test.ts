/**
 * `readKasAgain`: what a change that arrives while a read is out leads to. Each
 * read is held until the test answers or fails it, so every order of answers
 * and changes is the test's own.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { CancelledError, QueryClient, QueryObserver } from '@tanstack/react-query'

import { ApiError } from '../../api/apiError'
import { refreshKasWorkflowReads } from './kasWorkflows'
import { KAS_STATE_KEY, kasRecipesKey, kasStepTranscriptKey, kasStepTranscriptPrefix, readKasAgain } from '../../components/workflows/kas/useKasWorkflows'

const PLAN = kasStepTranscriptKey('wf-1', 'plan')
const BUILD = kasStepTranscriptKey('wf-1', 'build')

const clients: QueryClient[] = []
const closes: (() => void)[] = []

afterEach(() => {
  for (const close of closes.splice(0)) close()
  for (const client of clients.splice(0)) client.clear()
})

/** A client on the dashboard's rule that data never goes stale by age, so only a mark makes a view read again. */
function newClient(): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  clients.push(client)
  return client
}

/** One query. `reads` holds its requests in the order they went out; `open` shows it in a view. */
function heldQuery(client: QueryClient, queryKey: readonly unknown[], options: { retry?: number; retryDelay?: number } = {}) {
  const reads: { answer: (value: string) => void; fail: (error?: Error) => void }[] = []
  const queryFn = () =>
    new Promise<string>((resolve, reject) => {
      reads.push({ answer: resolve, fail: (error = new Error('the read failed')) => reject(error) })
    })
  const open = () => {
    const observer = new QueryObserver<string>(client, { queryKey, queryFn, ...options })
    const close = observer.subscribe(() => {})
    closes.push(close)
    return { observer, close, shown: () => observer.getCurrentResult() }
  }
  return { reads, open, cached: () => client.getQueryData(queryKey) }
}

type HeldQuery = ReturnType<typeof heldQuery>

const sent = (query: HeldQuery, count: number) => vi.waitFor(() => expect(query.reads.length).toBe(count))
const cached = (query: HeldQuery, value: string) => vi.waitFor(() => expect(query.cached()).toBe(value))
/** No read is out. A read nobody answered keeps this waiting, so it also proves that none was sent. */
const settled = (client: QueryClient) => vi.waitFor(() => expect(client.isFetching()).toBe(0))

describe('a change during a first read', () => {
  it.each([1, 3])('%i change(s) lead to one follow-up, whose answer is kept', async changes => {
    // Given: a step's first transcript read out
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    plan.open()
    // When: the step changes that many times, then the read answers from before the changes
    for (let i = 0; i < changes; i++) readKasAgain(client, PLAN)
    plan.reads[0].answer('before')
    // Then: one read follows, and its answer is the one kept
    await sent(plan, 2)
    plan.reads[1].answer('after')
    await cached(plan, 'after')
    await settled(client)
    expect(plan.reads.length).toBe(2)
  })

  it('no change leads to no follow-up', async () => {
    // Given: a step's first transcript read out
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    plan.open()
    // When: it answers, and nothing changed meanwhile
    plan.reads[0].answer('only')
    await cached(plan, 'only')
    await settled(client)
    // Then: it was the only read
    expect(plan.reads.length).toBe(1)
  })

  it("a quick read's follow-up does not wait for a slow read under the same prefix", async () => {
    // Given: the first reads of two steps of one run out
    const client = newClient()
    const quick = heldQuery(client, PLAN)
    const slow = heldQuery(client, BUILD)
    quick.open()
    slow.open()
    // When: the run's steps change, and only the quick read answers
    readKasAgain(client, kasStepTranscriptPrefix('wf-1'))
    quick.reads[0].answer('quick before')
    // Then: its follow-up goes out while the slow first read is still out
    await sent(quick, 2)
    expect(slow.reads.length).toBe(1)
    quick.reads[1].answer('quick after')
    await cached(quick, 'quick after')
    // And: the slow read gets its own follow-up, which leaves the quick step alone
    slow.reads[0].answer('slow before')
    await sent(slow, 2)
    slow.reads[1].answer('slow after')
    await cached(slow, 'slow after')
    await settled(client)
    expect(quick.reads.length).toBe(2)
  })

  it('a query a newer read already covers is not read again when a slower one answers', async () => {
    // Given: a change to two steps whose first reads are out, and the quick one answered
    const client = newClient()
    const quick = heldQuery(client, PLAN)
    const slow = heldQuery(client, BUILD)
    quick.open()
    slow.open()
    readKasAgain(client, kasStepTranscriptPrefix('wf-1'))
    quick.reads[0].answer('before')
    await cached(quick, 'before')
    // And: a newer change to the quick step, whose read has answered
    readKasAgain(client, PLAN)
    quick.reads[quick.reads.length - 1].answer('newest')
    await cached(quick, 'newest')
    const quickReads = quick.reads.length
    // When: the slow first read answers and its follow-up goes out
    slow.reads[0].answer('before')
    await sent(slow, 2)
    // Then: the quick step was not read again
    expect(quick.reads.length).toBe(quickReads)
  })

  it('a first read that failed is read once more, and the error shows when that fails too', async () => {
    // Given: a step's first transcript read out when the step changes
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const view = plan.open()
    readKasAgain(client, PLAN)
    // When: that read fails, and so does the one that follows
    plan.reads[0].fail()
    await sent(plan, 2)
    plan.reads[1].fail()
    await settled(client)
    // Then: the view shows the error, and nothing reads on
    expect(view.shown()).toMatchObject({ data: undefined, isError: true })
    expect(plan.reads.length).toBe(2)
  })

  it('a query that left the cache is not read or made again', async () => {
    // Given: a first read out for a step whose view closed after a change
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const { close } = plan.open()
    readKasAgain(client, PLAN)
    close()
    const read = client.getQueryCache().find({ queryKey: PLAN })?.promise
    // When: the run is gone and its query with it, then the read answers
    client.removeQueries({ queryKey: PLAN })
    plan.reads[0].answer('before')
    await expect(read).rejects.toBeInstanceOf(CancelledError)
    // Then: no read follows, and the query stays gone
    await settled(client)
    expect(plan.reads.length).toBe(1)
    expect(client.getQueryCache().getAll()).toEqual([])
  })

  it('Workflows switched off before the read answers: no follow-up, and the answer stays', async () => {
    // Given: the first live-state read out when a change arrives
    const client = newClient()
    const state = heldQuery(client, KAS_STATE_KEY)
    const view = state.open()
    readKasAgain(client, KAS_STATE_KEY)
    // When: the views stop reading, then the read answers
    view.observer.setOptions({ ...view.observer.options, enabled: false })
    state.reads[0].answer('before')
    await cached(state, 'before')
    await settled(client)
    // Then: nothing more was read, and no error shows
    expect(state.reads.length).toBe(1)
    expect(view.shown()).toMatchObject({ data: 'before', isError: false })
  })

  it('a reconnect during the first reads of the state, a transcript and a recipe list reads each once more', async () => {
    // Given: the three first reads out
    const client = newClient()
    const queries = [KAS_STATE_KEY, PLAN, kasRecipesKey('/work/a')].map(key => heldQuery(client, key))
    for (const query of queries) query.open()
    // When: the socket opens again, then each read answers
    refreshKasWorkflowReads(client)
    for (const query of queries) query.reads[0].answer('before')
    // Then: each is read once more, once, and keeps that answer
    for (const query of queries) {
      await sent(query, 2)
      query.reads[1].answer('after')
      await cached(query, 'after')
    }
    await settled(client)
    expect(queries.map(query => query.reads.length)).toEqual([2, 2, 2])
  })
})

describe('a change after the view closed', () => {
  it.each(['after', 'before'])('a view opened again %s the first read answers shows the change', async opened => {
    // Given: a step's view closed while its first read is out, then a change to the step
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    plan.open().close()
    readKasAgain(client, PLAN)
    // When: the view opens again, and the first read answers from before the change
    if (opened === 'before') plan.open()
    plan.reads[0].answer('before')
    await cached(plan, 'before')
    if (opened === 'after') plan.open()
    // Then: the step is read again, and the newer answer is the one kept
    await sent(plan, 2)
    plan.reads[1].answer('after')
    await cached(plan, 'after')
  })

  it.each(['during', 'after'])('a re-read for a change %s the first read, out when its view closed, does not hide the next change', async first => {
    // Given: a step with an answer, and the re-read for a change to it out
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const { close } = plan.open()
    if (first === 'during') readKasAgain(client, PLAN)
    plan.reads[0].answer('v1')
    await cached(plan, 'v1')
    if (first === 'after') readKasAgain(client, PLAN)
    await sent(plan, 2)
    // When: the view closes, the step changes again, and the re-read answers from before that
    close()
    readKasAgain(client, PLAN)
    plan.reads[1].answer('v2')
    await cached(plan, 'v2')
    plan.open()
    // Then: the view that opens next reads the newest change
    await sent(plan, 3)
    plan.reads[2].answer('v3')
    await cached(plan, 'v3')
  })
})

describe('a change or a refresh during a re-read', () => {
  it.each([1, 3])('%i change(s) during a re-read of a shown answer let it show, then lead to one more read', async changes => {
    // Given: a step shown with an answer, and the re-read for a change to it out
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const view = plan.open()
    plan.reads[0].answer('v1')
    await cached(plan, 'v1')
    readKasAgain(client, PLAN)
    await sent(plan, 2)
    // When: the step changes that many times, then the re-read answers
    for (let i = 0; i < changes; i++) readKasAgain(client, PLAN)
    plan.reads[1].answer('v2')
    // Then: its answer shows, and one read follows it
    await vi.waitFor(() => expect(view.shown().data).toBe('v2'))
    await sent(plan, 3)
    plan.reads[2].answer('v3')
    await vi.waitFor(() => expect(view.shown()).toMatchObject({ data: 'v3', isStale: false }))
    await settled(client)
    expect(plan.reads.length).toBe(3)
  })

  it('changes that keep arriving faster than a read answers still show each answer', async () => {
    // Given: a step shown with an answer
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const view = plan.open()
    plan.reads[0].answer('v0')
    await cached(plan, 'v0')
    readKasAgain(client, PLAN)
    for (let n = 1; n <= 3; n++) {
      // When: the step changes twice more while each read is out, then that read answers
      await sent(plan, n + 1)
      readKasAgain(client, PLAN)
      readKasAgain(client, PLAN)
      plan.reads[n].answer(`v${n}`)
      // Then: the answer shows while the changes go on
      await vi.waitFor(() => expect(view.shown().data).toBe(`v${n}`))
    }
    // And: the last change is read once, with one read out at a time throughout
    await sent(plan, 5)
    plan.reads[4].answer('last')
    await vi.waitFor(() => expect(view.shown()).toMatchObject({ data: 'last', isStale: false }))
    await settled(client)
    expect(plan.reads.length).toBe(5)
  })

  it('Refresh after the change replaces the read, and no follow-up goes out on top of it', async () => {
    // Given: a re-read out when its view closed, a change, and the view open again
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const { close } = plan.open()
    plan.reads[0].answer('v1')
    await cached(plan, 'v1')
    readKasAgain(client, PLAN)
    await sent(plan, 2)
    close()
    readKasAgain(client, PLAN)
    plan.open()
    // When: the person presses Refresh, and the read it sends answers
    void client.invalidateQueries({ queryKey: PLAN })
    await sent(plan, 3)
    plan.reads[2].answer('v3')
    await cached(plan, 'v3')
    await settled(client)
    // Then: that was the last read
    expect(plan.reads.length).toBe(3)
  })
})

describe('a read that fails over an answer', () => {
  it('a follow-up that fails after its retries keeps the first answer without an error, and the next change reads again', async () => {
    // Given: a first read answered after a change, and its follow-up out with one retry
    const client = newClient()
    const plan = heldQuery(client, PLAN, { retry: 1, retryDelay: 0 })
    const view = plan.open()
    readKasAgain(client, PLAN)
    plan.reads[0].answer('v1')
    await sent(plan, 2)
    // When: the follow-up fails, and its retry too
    plan.reads[1].fail()
    await sent(plan, 3)
    plan.reads[2].fail()
    await settled(client)
    // Then: the answer is shown with no error, and is still marked out of date
    expect(view.shown()).toMatchObject({ data: 'v1', isError: false, error: null, isStale: true })
    // And: the next change reads again
    readKasAgain(client, PLAN)
    await sent(plan, 4)
    plan.reads[3].answer('v2')
    await vi.waitFor(() => expect(view.shown()).toMatchObject({ data: 'v2', isStale: false }))
  })

  it.each([
    ['the gateway does not answer', new TypeError('Failed to fetch')],
    ['the gateway fails', new ApiError(503, 'unavailable')],
  ])('a follow-up while %s leaves the answer with no error and no further read', async (_, error) => {
    // Given: the first live-state read out when the last change arrives
    const client = newClient()
    const state = heldQuery(client, KAS_STATE_KEY)
    const view = state.open()
    readKasAgain(client, KAS_STATE_KEY)
    // When: it answers, and the follow-up fails
    state.reads[0].answer('before')
    await sent(state, 2)
    state.reads[1].fail(error)
    await settled(client)
    // Then: the answer is shown with no error, and nothing reads on
    expect(view.shown()).toMatchObject({ data: 'before', isError: false })
    expect(state.reads.length).toBe(2)
  })

  it.each([
    ['a step the restarted gateway does not know', PLAN, new ApiError(404, 'step_unknown')],
    ['the live state once Kiro Agent is not the selected agent', KAS_STATE_KEY, new ApiError(409, 'engine_not_kas')],
  ])("a follow-up the gateway refuses, for %s, shows the refusal beside the answer", async (_, key, refusal) => {
    // Given: a read out when a change arrives
    const client = newClient()
    const query = heldQuery(client, key)
    const view = query.open()
    readKasAgain(client, key)
    // When: it answers, and the gateway refuses the follow-up
    query.reads[0].answer('before')
    await sent(query, 2)
    query.reads[1].fail(refusal)
    await settled(client)
    // Then: the refusal shows, the answer stays readable, and nothing reads on
    expect(view.shown()).toMatchObject({ data: 'before', isError: true, error: refusal })
    expect(query.reads.length).toBe(2)
  })

  it('an ordinary re-read that fails shows its error', async () => {
    // Given: a step with an answer
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const view = plan.open()
    plan.reads[0].answer('v1')
    await cached(plan, 'v1')
    // When: the step changes, and the re-read fails
    readKasAgain(client, PLAN)
    await sent(plan, 2)
    plan.reads[1].fail()
    await settled(client)
    // Then: the view keeps the answer and shows the error
    expect(view.shown()).toMatchObject({ data: 'v1', isError: true })
  })

  it("a re-read's answer stays without an error when the follow-ups of later changes fail", async () => {
    // Given: a step shown with an answer, its re-read out, and a change during that read
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const view = plan.open()
    plan.reads[0].answer('v1')
    await cached(plan, 'v1')
    readKasAgain(client, PLAN)
    await sent(plan, 2)
    readKasAgain(client, PLAN)
    // When: the re-read answers, its follow-up fails after one more change, and so does the read for that one
    plan.reads[1].answer('v2')
    await sent(plan, 3)
    readKasAgain(client, PLAN)
    plan.reads[2].fail()
    await sent(plan, 4)
    plan.reads[3].fail()
    await settled(client)
    // Then: the answer is shown with no error, and is still marked out of date
    expect(view.shown()).toMatchObject({ data: 'v2', isError: false, error: null, isStale: true })
    expect(plan.reads.length).toBe(4)
  })

  it("an ordinary re-read's error stays when its follow-up fails too", async () => {
    // Given: a re-read out when its view closed, a change, and the view open again
    const client = newClient()
    const plan = heldQuery(client, PLAN)
    const { close } = plan.open()
    plan.reads[0].answer('v1')
    await cached(plan, 'v1')
    readKasAgain(client, PLAN)
    await sent(plan, 2)
    close()
    readKasAgain(client, PLAN)
    const view = plan.open()
    // When: the re-read fails, and so does its follow-up
    plan.reads[1].fail()
    await sent(plan, 3)
    plan.reads[2].fail()
    await settled(client)
    // Then: the view still shows the error
    expect(view.shown()).toMatchObject({ data: 'v1', isError: true })
  })
})
