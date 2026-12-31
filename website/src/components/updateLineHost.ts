/**
 * Whether a page shows the update status as its own line under the phone bar.
 *
 * The phone Bots page puts a Bot's identity stack in the shell's bar, and the
 * update pill beside the bell then pushed the search and panel openers under
 * the stack's name chip (#63366). While a Bot's header is in the bar, that
 * header shows the update as a full line below the stack instead
 * (`UpdatePill variant="line"`), and the shell leaves its pill out, so the
 * update is on screen once.
 */
import { useEffect, useSyncExternalStore } from 'react'

let hosts = 0
const listeners = new Set<() => void>()
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } }
const tell = () => { for (const listener of [...listeners]) listener() }

/** True while some page hosts the update line: the shell's phone pill stands down. */
export function useUpdateLineHosted(): boolean {
  return useSyncExternalStore(subscribe, () => hosts > 0, () => false)
}

/** Host the update line while `on`. */
export function useHostUpdateLine(on: boolean): void {
  useEffect(() => {
    if (!on) return
    hosts++
    tell()
    return () => { hosts--; tell() }
  }, [on])
}
