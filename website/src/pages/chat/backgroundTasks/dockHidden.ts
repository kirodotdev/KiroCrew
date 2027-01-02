/**
 * Whether the person hid the Background tasks bar above the composer, per chat.
 *
 * Kept in localStorage under one key per chat, like the web preview's per-chat
 * URL (`webPreviewPanelUrl.ts`), so a reload keeps the bar hidden. The value is
 * the ids of the chat's tasks at the moment it was hidden: a task that is not
 * among them is a new one, and it brings the bar back. A task that only ends
 * keeps its id, so it does not. Hiding changes no task: the side panel's
 * Background tasks list still shows and controls every one.
 */
import { useCallback, useEffect, useState } from 'react'
import type { BackgroundTask } from '../../../api/client/backgroundTasks'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../../../utils/safeStorage'

const DOCK_HIDDEN_KEY_PREFIX = 'mc.backgroundTasksDock.hidden'

/** The localStorage key that holds *slot*'s hidden state. */
export function dockHiddenKey(slot: string): string {
  return `${DOCK_HIDDEN_KEY_PREFIX}.${slot}`
}

/** The task ids saved when the bar was hidden in *slot*, or null while it is shown. */
export function readDockHidden(slot: string): ReadonlySet<string> | null {
  const raw = safeGetItem(dockHiddenKey(slot))
  if (raw === null) return null
  try {
    const ids: unknown = JSON.parse(raw)
    // A value this code did not write reads as hidden with no known task, so
    // the next task read brings the bar back.
    return new Set(Array.isArray(ids) ? ids.filter((id): id is string => typeof id === 'string') : [])
  } catch {
    return new Set()
  }
}

/** Told when a chat's saved state changes, so the dock and the side panel's
 *  Show in chat control read it again. */
const listeners = new Set<(slot: string) => void>()

/** Returns false when the write was dropped (storage full): the bar then stays shown. */
function writeDockHidden(slot: string, ids: readonly string[] | null): boolean {
  let saved = true
  if (ids === null) safeRemoveItem(dockHiddenKey(slot))
  else saved = safeSetItem(dockHiddenKey(slot), JSON.stringify(ids))
  for (const l of listeners) l(slot)
  return saved
}

/** Calls *onChange* when *slot*'s saved state changes, in this tab or another. */
function useDockHiddenChanges(slot: string, onChange: () => void): void {
  useEffect(() => {
    const l = (changed: string) => { if (changed === slot) onChange() }
    const onStorage = (e: StorageEvent) => { if (e.key === null || e.key === dockHiddenKey(slot)) onChange() }
    listeners.add(l)
    window.addEventListener('storage', onStorage)
    return () => { listeners.delete(l); window.removeEventListener('storage', onStorage) }
  }, [slot, onChange])
}

/** For the side panel: whether *slot*'s bar is hidden now, and the way to show
 *  it again (the undo of Hide). */
export function useDockRestore(slot: string): { hidden: boolean; show: () => void } {
  const [hidden, setHidden] = useState(() => readDockHidden(slot) !== null)
  const reread = useCallback(() => setHidden(readDockHidden(slot) !== null), [slot])
  useEffect(reread, [reread])
  useDockHiddenChanges(slot, reread)
  return { hidden, show: () => writeDockHidden(slot, null) }
}

/**
 * The bar's hidden state for *slot*. *tasks* is every task record of the chat;
 * *approval* is true while one of its tasks waits for the person's approval.
 * Either a task not seen when the bar was hidden or an approval shows the bar
 * again, and clears the saved state so it stays shown.
 */
export function useDockHidden(slot: string, tasks: readonly BackgroundTask[], approval: boolean): { hidden: boolean; hide: () => void } {
  const [state, setState] = useState(() => ({ slot, ids: readDockHidden(slot) }))
  // The dock is not remounted when the active chat changes: read the new chat's state.
  const ids = state.slot === slot ? state.ids : readDockHidden(slot)
  if (state.slot !== slot) setState({ slot, ids })
  // Show in chat in the side panel clears the saved state: read it again.
  const reread = useCallback(() => setState({ slot, ids: readDockHidden(slot) }), [slot])
  useDockHiddenChanges(slot, reread)
  const reshow = ids !== null && (approval || tasks.some(t => !ids.has(t.id)))
  useEffect(() => {
    if (!reshow) return
    writeDockHidden(slot, null)
    setState({ slot, ids: null })
  }, [reshow, slot])
  const hide = () => {
    const known = tasks.map(t => t.id)
    // A dropped write would hide the bar with no Show in chat to undo it.
    if (writeDockHidden(slot, known)) setState({ slot, ids: new Set(known) })
  }
  return { hidden: ids !== null && !reshow, hide }
}
