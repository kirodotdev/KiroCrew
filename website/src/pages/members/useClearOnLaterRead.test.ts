import { describe, it, expect, vi, onTestFinished } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider, defaultScheduler, notifyManager, type QueryKey } from '@tanstack/react-query'
import { useClearOnLaterRead } from './useClearOnLaterRead'

const KEY = ['member-dashboard', 'atlas', 'Atlas', 'en', 'live']

/** A query client, the hook mounted on it, and reads the test starts and ends by hand. */
const setup = () => {
  // The clear rides React Query's scheduler; as microtasks, one awaited act settles it.
  notifyManager.setScheduler(queueMicrotask)
  onTestFinished(() => notifyManager.setScheduler(defaultScheduler))
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  onTestFinished(() => queryClient.clear())
  const clear = vi.fn()
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: queryClient }, children)
  const hook = renderHook(({ failure, queryKey }: { failure: number; queryKey: QueryKey }) => useClearOnLaterRead(failure, queryKey, clear), {
    wrapper,
    initialProps: { failure: 0, queryKey: KEY },
  })
  let reads = 0
  /** Start a read on `queryKey`; returns its outcome promise and the functions that end it. */
  const start = (queryKey: QueryKey = KEY) => {
    reads += 1
    const n = reads
    let succeed: () => void = () => {}
    let fail: () => void = () => {}
    const done = queryClient.fetchQuery({
      queryKey,
      staleTime: 0,
      queryFn: () =>
        new Promise<{ n: number }>((resolve, reject) => {
          succeed = () => resolve({ n })
          fail = () => reject(new Error('offline'))
        }),
    }).catch(() => undefined)
    return { done, succeed: () => succeed(), fail: () => fail() }
  }
  /** Put the notice up for failed ask number `failure` (default the first), on `queryKey`. */
  const raise = (failure = 1, queryKey: QueryKey = KEY) => hook.rerender({ failure, queryKey })
  return { queryClient, clear, start, raise }
}

describe('useClearOnLaterRead', () => {
  it('clears when a read that started after the notice succeeds', async () => {
    const { clear, start, raise } = setup()
    raise()
    const read = start()
    expect(clear).not.toHaveBeenCalled()
    await act(async () => {
      read.succeed()
      await read.done
    })
    expect(clear).toHaveBeenCalledWith(null)
  })

  it('does not clear when the later read fails, and clears on the good one after it', async () => {
    const { clear, start, raise } = setup()
    raise()
    const bad = start()
    await act(async () => {
      bad.fail()
      await bad.done
    })
    expect(clear).not.toHaveBeenCalled()
    const good = start()
    await act(async () => {
      good.succeed()
      await good.done
    })
    expect(clear).toHaveBeenCalledTimes(1)
  })

  it('does not count a read that was already out when the notice went up', async () => {
    const { clear, start, raise } = setup()
    const old = start()
    raise()
    await act(async () => {
      old.succeed()
      await old.done
    })
    expect(clear).not.toHaveBeenCalled()
    const next = start()
    await act(async () => {
      next.succeed()
      await next.done
    })
    expect(clear).toHaveBeenCalledTimes(1)
  })

  it('counts the next read when the one out at the notice fails', async () => {
    const { clear, start, raise } = setup()
    const old = start()
    raise()
    await act(async () => {
      old.fail()
      await old.done
    })
    const next = start()
    await act(async () => {
      next.succeed()
      await next.done
    })
    expect(clear).toHaveBeenCalledTimes(1)
  })

  it('counts reads that run back to back with no idle state between them', async () => {
    const { clear, start, raise } = setup()
    // Out when the notice goes up, and followed at once by the next read, as a write
    // frame's re-read is queued behind the read in flight.
    const old = start()
    raise()
    let next: ReturnType<typeof start> | null = null
    const queued = old.done.then(() => { next = start() })
    await act(async () => {
      old.succeed()
      await queued
    })
    expect(clear).not.toHaveBeenCalled()
    await act(async () => {
      next!.succeed()
      await next!.done
    })
    expect(clear).toHaveBeenCalledTimes(1)
  })

  it('starts again when another ask fails while a read is out', async () => {
    const { clear, start, raise } = setup()
    raise(1)
    // Started after the first failure, but still out when the second one comes.
    const read = start()
    raise(2)
    await act(async () => {
      read.succeed()
      await read.done
    })
    expect(clear).not.toHaveBeenCalled()
    const next = start()
    await act(async () => {
      next.succeed()
      await next.done
    })
    expect(clear).toHaveBeenCalledTimes(1)
  })

  it('counts a read already out on a new query key', async () => {
    const { clear, start, raise } = setup()
    raise(1)
    // The language changes: the new key's read starts before the hook moves to it.
    const other = [...KEY.slice(0, 3), 'de', 'live']
    const read = start(other)
    raise(1, other)
    await act(async () => {
      read.succeed()
      await read.done
    })
    expect(clear).toHaveBeenCalledTimes(1)
  })

  it('does nothing while no notice is up', async () => {
    const { clear, start } = setup()
    const read = start()
    await act(async () => {
      read.succeed()
      await read.done
    })
    expect(clear).not.toHaveBeenCalled()
  })

  it('ignores an answer written into the cache by hand', () => {
    const { queryClient, clear, raise } = setup()
    raise()
    act(() => { queryClient.setQueryData(KEY, { n: 1 }) })
    expect(clear).not.toHaveBeenCalled()
  })
})
