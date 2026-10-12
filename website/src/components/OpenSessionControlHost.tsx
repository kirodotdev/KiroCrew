import { openedSessionControl } from '../hooks/composerSessionControls'
import type { ResolvedSessionControl } from '../hooks/useSessionControls'
import SessionControlHost from './LazySessionControlHost'
import type { SessionControlContext } from './SessionControlHost'

/**
 * The open session control's popover, mounted only while a control is open in
 * `activeSlot` (`openedSessionControl`'s gate). Only the open one is mounted,
 * so an app's control costs nothing while closed. Shared by the chat page's
 * dock and a ChatPane.
 */
export function OpenSessionControlHost({
  sessionControls, openSessionControl, activeSlot, anchorRect, openBelow = false, session, onClose,
}: {
  sessionControls: readonly ResolvedSessionControl[]
  openSessionControl: { key: string; slot: string } | null
  activeSlot: string | null
  anchorRect: DOMRect | null
  /** Open under the trigger: the top-down layout's composer sits at the top. */
  openBelow?: boolean
  /** Built only when a control mounts. */
  session: () => SessionControlContext
  onClose: () => void
}) {
  const sc = openedSessionControl(sessionControls, openSessionControl, activeSlot)
  if (!sc) return null
  return (
    <SessionControlHost
      /* Keyed on the control, and load-bearing: the host's error
         boundary holds `state.error`, and nothing clears it on a
         prop change. Unkeyed, React reuses the one instance across
         controls, so opening B after A crashed would show B the
         stale error and never mount it. The key makes switching
         controls a remount, which is the only thing that resets the
         boundary. Do not remove it. */
      key={sc.key}
      control={sc}
      anchorRect={anchorRect}
      openBelow={openBelow}
      onClose={onClose}
      session={session()}
    />
  )
}
