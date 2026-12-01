import { registerModuleStateReset } from './moduleStateReset'

/** Split view's own pane focus, as last reported through `emitSlotFocused`
 *  (`hooks/websocket/attention.ts`, its only writer): `undefined` while no
 *  split view reports one, `null` while the focused pane holds no session.
 *  A module of its own so the store can read it without importing the socket. */
let splitPaneFocus: string | null | undefined

export const getSplitPaneFocus = (): string | null | undefined => splitPaneFocus

export function setSplitPaneFocus(slot: string | null | undefined): void {
  splitPaneFocus = slot
}

export function __resetSplitPaneFocusForTests(): void {
  splitPaneFocus = undefined
}
registerModuleStateReset(__resetSplitPaneFocusForTests)
