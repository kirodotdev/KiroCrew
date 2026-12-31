/**
 * A request to bring one chat's "Steering in this chat" list into view the next
 * time it shows (the worker guidance popover's link). The list sits at the foot
 * of the Context breakdown tab, which loads on its own, so the request waits here
 * until the list has its rows. Kept out of ChatSteeringList so the side panel can
 * ask without loading that lazy chunk.
 */

let pending: string | null = null
const listeners = new Set<() => void>()

export function requestSteeringReveal(slot: string): void {
  pending = slot
  listeners.forEach(listener => listener())
}

/** The slot whose list was asked for, or null. */
export function pendingSteeringReveal(): string | null {
  return pending
}

/** Clear the request once *slot*'s list has answered it. */
export function takeSteeringReveal(slot: string): void {
  if (pending !== slot) return
  pending = null
  listeners.forEach(listener => listener())
}

export function subscribeSteeringReveal(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
