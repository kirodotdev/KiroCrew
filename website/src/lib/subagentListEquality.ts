import type { SubagentActivity } from '../types'

/**
 * An equality for a selected list of sub-agents that ignores the given fields.
 * Every streamed sub-agent chunk replaces the slot's map and the streaming agent's
 * entry, so a component that compares its list by reference re-renders on every
 * frame while nothing it draws has moved. Pass the fields the component never draws.
 */
export function sameSubagentsApartFrom(ignored: ReadonlySet<string>) {
  return (a: SubagentActivity[], b: SubagentActivity[]): boolean =>
    a.length === b.length && a.every((x, i) => {
      const y = b[i]
      if (x === y) return true
      for (const k of new Set([...Object.keys(x), ...Object.keys(y)])) {
        if (!ignored.has(k) && x[k as keyof SubagentActivity] !== y[k as keyof SubagentActivity]) return false
      }
      return true
    })
}
