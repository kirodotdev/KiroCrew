/**
 * The hub's Do Not Disturb inside a loaded crew pane.
 *
 * A remote crew's pane plays its sounds on the hub's computer, but its own
 * gateway knows only its own Do Not Disturb. The hub relays its state in the
 * host model (`HostModel.dnd`), and while it is on, a routine note or finished
 * turn in the pane plays no sound and raises no banner or OS toast. The note
 * still lands in the pane's bell and counts there: the crew's own gateway did
 * not silence it, and another browser on that crew still announces it.
 *
 * What the gateway's own Do Not Disturb exempts stays loud: an approval, a
 * question, a critical note, a stopped chat and a note that asks now.
 */
import { registerModuleStateReset } from '../lib/moduleStateReset'
import type { Notification } from '../types'
import { dndActive, parseNotificationDnd, type NotificationDnd } from './useNotificationDnd'

// A relay Crew's page, in its pane or popped out, is its own window's top page, so no host model reaches it: the
// desktop app writes the value here (`HOST_DND_GLOBAL`, electron/relay-crew-window.js).
// It can only quiet this page's own routine sounds, so any page may hold it.
const readShellDnd = (): NotificationDnd | undefined => {
  const told = (window as { __kiroCrewHostDnd?: unknown }).__kiroCrewHostDnd
  return told && typeof told === 'object' ? parseNotificationDnd(told) : undefined
}

// EmbeddedHostBridge injects the read, as for `chatCompleteNotify`, so the
// value lives only in Redux. A standalone dashboard has no host and reads off.
let readHostDnd: () => NotificationDnd | undefined = readShellDnd

/** Install the reader for the hub's state; `null` restores the default. */
export function setHostDndReader(reader: (() => NotificationDnd | undefined) | null): void {
  readHostDnd = reader ?? readShellDnd
}
registerModuleStateReset(() => setHostDndReader(null))

/** Whether the hub showing this pane has Do Not Disturb on now. */
export function hostDndActive(): boolean {
  return dndActive(readHostDnd(), Date.now())
}

/** Whether the hub's Do Not Disturb keeps this note's sound, banner and OS toast off.
 *  The crew's gateway says which notes its own Do Not Disturb spares (`asks_now`). */
export function hostDndQuietsNote(
  note: Pick<Notification, 'kind' | 'priority' | 'asks_now'>,
): boolean {
  return note.kind !== 'approval' && note.priority !== 'critical' && note.asks_now !== true && hostDndActive()
}
