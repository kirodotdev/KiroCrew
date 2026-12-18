import { useEffect, useRef } from 'react'
import { usePanelToggleShortcuts } from '../../hooks/usePanelToggleShortcuts'
import { STOP_TURN_EVENT, type StopTurnRequest } from '../../lib/panelToggleShortcuts'
import { chordReachable, formatChordKeys } from '../../lib/quickSearchShortcut'
import { isMac } from '../../utils/platform'
import { stopControlPresses, type StopControlKind } from './stopControl'

/**
 * The message box's half of the user's `stop-turn` chord (Settings → Shortcuts,
 * unbound by default). The keydown handler asks through `requestStopTurn`; this
 * answers while `stop`, the stop control on screen (`composerSendSlot`), is not
 * `none`, so the chord is claimed only then. A real press calls `press`, the
 * Stop control's own handler, exactly where a click on that control would
 * (`stopControlPresses`): a second press escalates as a second click does, and
 * the disabled spinner of a running force kill presses nothing. A held key's
 * auto-repeat is claimed but presses nothing.
 *
 * Only the main chat's message box passes `owner`; a side chat, a crew window
 * or an app embed never answers.
 *
 * Returns the bound chord for the armed Stop's tooltip, or `null` when this box
 * does not answer the chord, none is bound, or the armed Stop is not shown.
 */
export function useStopTurnShortcut(owner: boolean, stop: StopControlKind, press: () => void): string | null {
  const latest = useRef({ stop, press })
  latest.current = { stop, press }
  const answering = owner && stop !== 'none'
  useEffect(() => {
    if (!answering) return
    const onStopTurn = (e: Event) => {
      e.preventDefault()
      const { repeat } = (e as CustomEvent<StopTurnRequest>).detail
      if (!repeat && stopControlPresses(latest.current.stop)) latest.current.press()
    }
    window.addEventListener(STOP_TURN_EVENT, onStopTurn)
    return () => window.removeEventListener(STOP_TURN_EVENT, onStopTurn)
  }, [answering])
  const chord = usePanelToggleShortcuts().bindings['stop-turn']
  return owner && stop === 'stop' && chord && chordReachable(chord) ? formatChordKeys(chord).join(isMac ? '' : '+') : null
}
