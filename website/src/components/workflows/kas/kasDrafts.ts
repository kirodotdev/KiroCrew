import { useCallback, useSyncExternalStore } from 'react'

/**
 * What a person began for a workflow step and did not send: a step's reply, and a
 * question card's picks. Kept for the life of the page, outside the component, since an
 * ordinary move (another panel tab, the panel closed, the card scrolled out of the
 * transcript) unmounts the box that holds it. In memory only, as the Side Chat's drafts
 * are (`chat-core/composer/sideChatDrafts.ts`). Subscribable, so the run's card and its
 * view show one question with the same picks.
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

/** Clear the draft under `key` once `sent` went through, unless the person has edited it since. */
export function clearSentKasDraft(key: string, sent: string): void {
  if (drafts.get(key) === sent) write(key, null)
}

/** Test seam: forget every draft. */
export function clearKasDrafts(): void {
  drafts.clear()
}
