import { useCallback, useSyncExternalStore } from 'react'

/**
 * The picks a person made on a workflow question card and did not send. Kept for the
 * life of the page, outside the component, since an ordinary move (another panel tab,
 * the panel closed, the card scrolled out of the transcript) unmounts the card. In
 * memory only, as the Side Chat's drafts are (`chat-core/composer/sideChatDrafts.ts`).
 * Subscribable, so the run's card and its view show one question with the same picks.
 * A step's reply has its own store (`kasStepDrafts.ts`).
 */
const drafts = new Map<string, unknown>()
const listeners = new Set<() => void>()

function subscribe(cb: () => void): () => void {
  listeners.add(cb)
  return () => { listeners.delete(cb) }
}

function write(key: string, next: unknown): void {
  if (next === null) drafts.delete(key)
  else drafts.set(key, next)
  for (const cb of listeners) cb()
}

/** The draft under `key`, or null with none; null clears it. One key holds one `T`. */
export function useKasDraft<T>(key: string): [T | null, (next: T | null) => void] {
  const draft = useSyncExternalStore(subscribe, () => (drafts.get(key) as T | undefined) ?? null)
  return [draft, useCallback((next: T | null) => write(key, next), [key])]
}

/** Test seam: forget every draft. */
export function clearKasDrafts(): void {
  drafts.clear()
}
