import { useCallback, useEffect, useState } from 'react';

export interface Loaded<T> {
  data: T | undefined;
  error: unknown;
  loading: boolean;
  /** Read again. The data shown stays until the new read lands. */
  refresh: () => void;
}

/** Starts reading; calls `show` with each value read and `fail` with each error, until `signal` aborts. */
export type Source<T> = (signal: AbortSignal, show: (data: T) => void, fail: (error: unknown) => void) => void;

interface State<T> {
  /** The source this state belongs to. */
  of: unknown;
  data: T | undefined;
  error: unknown;
  loading: boolean;
}

/**
 * Runs `source` on mount, again when `source` changes (callers memoize it on what it
 * reads, the client included) and on `refresh`. A value from a run that a newer one
 * replaced, or that comes after unmount, changes nothing: its signal is aborted. A refresh
 * keeps the data shown until the new run shows a value. A new `source` reads another
 * thing: from its first render on, the hook shows no data of the old one.
 */
export function useSource<T>(source: Source<T>): Loaded<T> {
  const [state, setState] = useState<State<T>>({ of: source, data: undefined, error: undefined, loading: true });
  const [round, setRound] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setState((s) => (s.of === source ? { ...s, loading: true } : { of: source, data: undefined, error: undefined, loading: true }));
    source(
      controller.signal,
      (data) => {
        if (!controller.signal.aborted) setState({ of: source, data, error: undefined, loading: false });
      },
      (error) => {
        if (!controller.signal.aborted) setState((s) => ({ ...s, of: source, error, loading: false }));
      },
    );
    return () => controller.abort();
  }, [source, round]);

  const refresh = useCallback(() => setRound((r) => r + 1), []);
  const shown = state.of === source ? state : { data: undefined, error: undefined, loading: true };
  return { data: shown.data, error: shown.error, loading: shown.loading, refresh };
}

/** One read per run of the source: `load` on mount, on a new `load` and on `refresh`. */
export function useLoad<T>(load: (signal: AbortSignal) => Promise<T>): Loaded<T> {
  const source = useCallback<Source<T>>((signal, show, fail) => void load(signal).then(show, fail), [load]);
  return useSource(source);
}
