/**
 * A page-close guard that the desktop app can also see before it quits.
 *
 * In a browser a `beforeunload` guard is all the platform offers, and that is
 * all this does there: `setUnloadGuard(listener, true)` adds `listener` exactly
 * as `window.addEventListener('beforeunload', listener)` would, and `false`
 * removes it. The desktop app quits without ever running a dashboard window's
 * `beforeunload` (#59548), so this also tells the shell one yes/no for the
 * whole window: whether any guard here holds an unsaved edit. No text, nothing
 * stored. A Quit a person starts then asks first.
 *
 * `unsaved` defaults to `armed`, the shape of every guard that is added only
 * while its edit is unsaved. A guard that stays added and decides inside its
 * listener passes the yes/no on its own.
 */
type UnsavedEditBridge = { set?: (unsaved: boolean) => void }

const armed = new Set<EventListener>()
const unsavedOwners = new Set<EventListener>()
let told = false

function tellShell(): void {
  const next = unsavedOwners.size > 0
  if (next === told) return
  told = next
  try {
    ;(window as unknown as { unsavedEditAPI?: UnsavedEditBridge }).unsavedEditAPI?.set?.(next)
  } catch {
    // No bridge answer is the same as no bridge: the quit runs as before.
  }
}

export function setUnloadGuard(
  listener: (event: BeforeUnloadEvent) => void,
  on: boolean,
  unsaved: boolean = on,
): void {
  if (typeof window === 'undefined') return
  const key = listener as EventListener
  if (on && !armed.has(key)) {
    armed.add(key)
    window.addEventListener('beforeunload', listener)
  } else if (!on && armed.has(key)) {
    armed.delete(key)
    window.removeEventListener('beforeunload', listener)
  }
  if (on && unsaved) unsavedOwners.add(key)
  else unsavedOwners.delete(key)
  tellShell()
}
