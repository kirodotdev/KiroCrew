import { CrewApiError } from '@aws/kiro-crew';

/**
 * Guards a stalled response keeping a recovery or follow loop waiting forever.
 * The kit chose 30 seconds; no gateway setting asks for it. A gateway on the same machine
 * answered 200 reads of one turn in 5 ms (median) and 24 ms (slowest), so only a stalled
 * connection should reach it.
 * shortcut: no slow network was measured; revisit with real response times.
 */
export const REQUEST_TIMEOUT_MS = 30_000;

/** Bounds the whole SDK call, including an app's token callback that ignores abort. */
export async function bounded<T>(
  caller: AbortSignal,
  run: (signal: AbortSignal) => Promise<T>,
  ms = REQUEST_TIMEOUT_MS,
): Promise<T> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let onAbort = () => {};
  try {
    return await new Promise<T>((resolve, reject) => {
      onAbort = () => {
        reject(caller.reason);
        controller.abort(caller.reason);
      };
      if (caller.aborted) return onAbort();
      caller.addEventListener('abort', onAbort, { once: true });
      timer = setTimeout(() => {
        const error = new TypeError('the request timed out');
        reject(error);
        controller.abort(error);
      }, ms);
      Promise.resolve().then(() => {
        controller.signal.throwIfAborted();
        return run(controller.signal);
      }).then(resolve, reject);
    });
  } finally {
    clearTimeout(timer);
    caller.removeEventListener('abort', onAbort);
  }
}

/**
 * Guards streams with no visible events; the SDK hides the gateway's 15-second keepalive.
 * shortcut: 60 seconds is a proposal; revisit with measured stream idle intervals.
 */
export const STREAM_IDLE_MS = 60_000;

/** Yields idle ticks without starting a second read or leaving the underlying stream. */
export async function* idleAware<T>(
  source: AsyncIterable<T>,
  idleMs: number | (() => number),
  signal: AbortSignal,
): AsyncGenerator<{ value: T } | { idle: true }> {
  const iterator = source[Symbol.asyncIterator]();
  let reading = false;
  let result: IteratorResult<T> | undefined;
  let failure: { error: unknown } | undefined;
  let wake = () => {};
  try {
    while (!signal.aborted) {
      if (!reading) {
        reading = true;
        // One handler per read, even if that read outlasts many idle ticks.
        Promise.resolve().then(() => iterator.next()).then(
          (value) => { result = value; wake(); },
          (error: unknown) => { failure = { error }; wake(); },
        );
      }
      await new Promise<void>((resolve) => {
        const done = () => {
          clearTimeout(timer);
          signal.removeEventListener('abort', done);
          wake = () => {};
          resolve();
        };
        const timer = setTimeout(done, typeof idleMs === 'number' ? idleMs : idleMs());
        wake = done;
        signal.addEventListener('abort', done, { once: true });
        if (signal.aborted || result || failure) done();
      });
      if (signal.aborted) return;
      if (failure) throw failure.error;
      if (!result) {
        yield { idle: true };
      } else {
        const next = result;
        result = undefined;
        reading = false;
        if (next.done) return;
        yield { value: next.value };
      }
    }
  } finally {
    // A stuck token callback can also stall return(); cleanup must not wait for it.
    void iterator.return?.().catch(() => undefined);
  }
}

/**
 * Whether asking again can get another answer: fetch or a successful response's body
 * failed, or the gateway cannot answer (429, or 5xx such as 503 instance_unavailable).
 * Any other refusal (401, 403, 404, 410, 4xx) stays the same however often it is asked.
 */
export function retryable(error: unknown): boolean {
  if (error instanceof CrewApiError) return error.response.ok || error.status === 429 || error.status >= 500;
  return error instanceof TypeError;
}

/** Waits that start at half a second and double up to ten seconds; `reset` after a success. */
export function backoff(first = 500, most = 10_000) {
  let wait = first;
  return {
    next(): number {
      const now = wait;
      wait = Math.min(wait * 2, most);
      return now;
    },
    reset(): void {
      wait = first;
    },
  };
}

/** Resolves after `ms`, or at once when `signal` aborts. */
export function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) return resolve();
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    // The listener goes with the wait, so a long run of waits on one signal keeps none.
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}
