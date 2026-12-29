/**
 * Which task the Background tasks panel opens the output of. The dock's Output
 * button and the tool row's View output set it before they open the panel; the
 * panel reads it, opens that task's output and clears it. Per chat, in memory.
 */
import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from '../../../lib/moduleStateReset'

const focus = new Map<string, string>()
const listeners = new Set<() => void>()

function emit() { for (const l of listeners) l() }

export function focusTaskOutput(slot: string, taskId: string): void {
  focus.set(slot, taskId)
  emit()
}

export function clearTaskFocus(slot: string): void {
  if (focus.delete(slot)) emit()
}

function subscribe(l: () => void) {
  listeners.add(l)
  return () => { listeners.delete(l) }
}

export function useTaskFocus(slot: string | null): string | null {
  return useSyncExternalStore(subscribe, () => (slot ? focus.get(slot) ?? null : null))
}

registerModuleStateReset(() => { focus.clear(); emit() })
