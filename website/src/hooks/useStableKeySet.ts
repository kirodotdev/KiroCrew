import { useRef } from 'react'

const NONE: ReadonlySet<string> = new Set()

/** `keys` as a set that keeps its identity while its members do not change, so a
 *  new array with the same keys (the caller recomputes it on every chat switch)
 *  does not reach the rows as a change. */
export function useStableKeySet(keys: readonly string[]): ReadonlySet<string> {
  const ref = useRef<ReadonlySet<string>>(NONE)
  const prev = ref.current
  if (keys.some(k => !prev.has(k)) || new Set(keys).size !== prev.size) ref.current = new Set(keys)
  return ref.current
}
