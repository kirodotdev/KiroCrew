// Source of truth for ui/perf_state.mjs. Same in-memory-only snapshot semantics.
// A remount paints the previous view immediately; authoritative reads are separate.
// This cache is not an authorization authority and is never browser-persisted.
const REENTRY_MS = 60 * 60 * 1000;
type PreferenceRow = {value?: string; reasoning_language?: string; [key: string]: unknown};
export type PreferenceKey = 'ui_language' | 'response_language' | 'reasoning_language';
export type Status = Partial<Record<PreferenceKey, PreferenceRow | null>> & { [key: string]: unknown };
let snapshot: Status | null = null;
let capturedAt = 0;

export function rememberStatus(status: Status | null | undefined, now = Date.now()): void {
  if (!status || typeof status !== 'object') return;
  snapshot = status;
  capturedAt = now;
}
export function recentStatus(now = Date.now()): Status | null {
  return snapshot && now >= capturedAt && now - capturedAt <= REENTRY_MS ? snapshot : null;
}
// The session snapshot is display-only. Freshness of authoritative reads is
// tracked separately, so even a long absence need not paint a blank page.
export function sessionStatus(): Status | null { return snapshot; }
export function clearStatusSnapshot(): void { snapshot = null; capturedAt = 0; }

export const PREFERENCE_PATHS = Object.freeze({
  ui_language: '/preferences/ui-language',
  response_language: '/preferences/response-language',
  reasoning_language: '/preferences/reasoning-language',
} as const);

export function preferenceValue(status: Status | null | undefined, key: PreferenceKey): string {
  if (!Object.hasOwn(PREFERENCE_PATHS, key)) throw Error('unknown preference');
  return key === 'reasoning_language'
    ? status?.reasoning_language?.reasoning_language || 'auto'
    : status?.[key]?.value || 'auto';
}

export function patchPreference(status: Status | null | undefined, key: PreferenceKey, value: string): Status {
  if (!status || !Object.hasOwn(PREFERENCE_PATHS, key)) throw Error('unknown preference');
  const old = status[key] || {};
  return {...status, [key]: key === 'reasoning_language'
    ? {...old, reasoning_language: value}
    : {...old, value}};
}

// Fixed slots; one latest value per slot, never retain component trees or
// accumulate history. No timers, requests, or browser persistence at import.
export function createWarmReads<const K extends string>(keys: readonly K[]) {
  type Slot = {epoch: number; at: number; value: unknown; pending?: Promise<unknown>};
  const slots = new Map<K, Slot>(keys.map(k => [k, {epoch: 0, at: 0, value: undefined}]));
  function slot(key: K): Slot {
    const entry = slots.get(key);
    if (!entry) throw Error('unknown warm read slot');
    return entry;
  }
  function value<T>(key: K): T | undefined { return slot(key).value as T | undefined; }
  function stamp(key: K): number { return slot(key).at; }
  function epoch(key: K): number { return slot(key).epoch; }
  function fresh(key: K, maxAge: number, now = Date.now()): boolean {
    const at = stamp(key);
    return at > 0 && now >= at && now - at < maxAge;
  }
  function mark(key: K, now = Date.now()): void { slot(key).at = now; }
  function invalidate(key: K, drop = true): void {
    const entry = slot(key);
    entry.epoch++; entry.at = 0; entry.pending = undefined;
    if (drop) entry.value = undefined;
  }
  function read<T>(key: K, fetcher: () => Promise<T>, keep = true): Promise<T> {
    const entry = slot(key);
    if (entry.pending) return entry.pending as Promise<T>;
    const generation = entry.epoch;
    const pending = Promise.resolve().then(fetcher).then(result => {
      if (entry.epoch === generation) {
        if (keep) { entry.value = result; entry.at = Date.now(); }
      }
      return result;
    });
    entry.pending = pending;
    const finish = () => { if (entry.pending === pending) entry.pending = undefined; };
    pending.then(finish, finish);
    return pending;
  }
  return {value, stamp, epoch, fresh, mark, invalidate, read};
}

// Only active network work drives this counter. No synthetic progress or
// animation timers; subscribers are mounted UI indicators only.
export function createActivity() {
  let pending = 0;
  const listeners = new Set<(count: number) => void>();
  const publish = () => { for (const listener of listeners) listener(pending); };
  return {
    count: () => pending,
    subscribe(listener: (count: number) => void) {
      listeners.add(listener); listener(pending);
      return () => { listeners.delete(listener); };
    },
    begin() {
      pending++; publish();
      let ended = false;
      return () => { if (!ended) { ended = true; pending--; publish(); } };
    },
  };
}
