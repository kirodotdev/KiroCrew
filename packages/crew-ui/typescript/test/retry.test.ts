import { expect, it, vi } from 'vitest';

import { bounded, idleAware, sleep } from '../src/retry.js';

it('cleans up bounded calls on completion, timeout and caller abort', async () => {
  vi.useFakeTimers();
  try {
    const caller = new AbortController();
    const removed = vi.spyOn(caller.signal, 'removeEventListener');
    let finishedSignal: AbortSignal | undefined;
    await expect(bounded(caller.signal, async (signal) => {
      finishedSignal = signal;
      return 42;
    }, 100)).resolves.toBe(42);
    expect(vi.getTimerCount()).toBe(0);

    let expiredSignal: AbortSignal | undefined;
    const expired = bounded(caller.signal, (signal) => {
      expiredSignal = signal;
      return new Promise(() => {});
    }, 100);
    const timeout = expect(expired).rejects.toThrow(TypeError);
    await vi.advanceTimersByTimeAsync(100);
    await timeout;
    expect(expiredSignal?.aborted).toBe(true);

    let cancelledSignal: AbortSignal | undefined;
    const cancelled = bounded(caller.signal, (signal) => {
      cancelledSignal = signal;
      return new Promise(() => {});
    }, 100);
    const cancellation = expect(cancelled).rejects.toThrow('aborted');
    await Promise.resolve();
    caller.abort();
    await cancellation;
    expect(finishedSignal?.aborted).toBe(false);
    expect(cancelledSignal?.aborted).toBe(true);
    expect(removed).toHaveBeenCalledTimes(3);
    expect(vi.getTimerCount()).toBe(0);

    const run = vi.fn();
    await expect(bounded(caller.signal, run, 100)).rejects.toThrow('aborted');
    expect(run).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    vi.useRealTimers();
  }
});

it.each(['return', 'abort'])('idle reads retain one pending next, re-arm, and clean up on %s', async (ending) => {
  vi.useFakeTimers();
  const caller = new AbortController();
  let deliver: ((value: IteratorResult<number>) => void) | undefined;
  const next = vi.fn(() => new Promise<IteratorResult<number>>((resolve) => { deliver = resolve; }));
  const close = vi.fn(() => new Promise<IteratorResult<number>>(() => {}));
  const source = { [Symbol.asyncIterator]: () => ({ next, return: close }) };
  const stream = idleAware(source, 100, caller.signal);
  try {
    for (let i = 0; i < 2; i++) {
      const tick = stream.next();
      await vi.advanceTimersByTimeAsync(100);
      await expect(tick).resolves.toEqual({ done: false, value: { idle: true } });
    }
    expect(next).toHaveBeenCalledTimes(1);
    deliver!({ done: false, value: 7 });
    await expect(stream.next()).resolves.toEqual({ done: false, value: { value: 7 } });
    const tick = stream.next();
    await vi.advanceTimersByTimeAsync(100);
    await expect(tick).resolves.toEqual({ done: false, value: { idle: true } });
    expect(next).toHaveBeenCalledTimes(2);
    if (ending === 'abort') {
      const waiting = stream.next();
      caller.abort();
      await expect(waiting).resolves.toMatchObject({ done: true });
    } else {
      await stream.return(undefined);
    }
    expect(close).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    caller.abort();
    vi.useRealTimers();
  }
});

it('a finished wait leaves no listener on the signal, and an abort ends a wait at once', async () => {
  const controller = new AbortController();
  const removed = vi.spyOn(controller.signal, 'removeEventListener');
  await sleep(0, controller.signal);
  await sleep(0, controller.signal);
  expect(removed).toHaveBeenCalledTimes(2);

  const waiting = sleep(60_000, controller.signal);
  controller.abort();
  await expect(waiting).resolves.toBeUndefined();
});
