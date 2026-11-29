import { useId, type ReactNode } from 'react'
import { CrewModeChip } from './CrewModeChip'
import { useCrewModeSwitch } from '../pages/chat/page/crewModeSwitch'
import { i18nT } from '../i18n/t'
import type { ChatSlot } from '../types'

/**
 * The Conductor Mode chip a Split View pane draws above its composer on a new
 * session: the main chat's chip (ComposerDockView's welcome-state row), for the
 * pane's own slot, through the pane's own agent switch. No `openView`: the side
 * panel shows the main chat's session, so the pane's switch opens no Board. The
 * row holds that chip only: a memory-mode switch replaces the session, which
 * only the main chat's active slot can do.
 */
export function useChatPaneCrewModeChip({ paneSlot, defaultAgent, switchAgent, newSession, hasUserMessage }: {
  paneSlot: ChatSlot | undefined
  defaultAgent: string
  /** The pane's agent switch: resolves `false` on a refusal it reported itself. */
  switchAgent: (name: string, kind?: 'member' | 'template') => Promise<boolean>
  /** The pane's page is loaded and holds no row, with nothing older on the
   *  server, no turn running and no question waiting. */
  newSession: boolean
  /** Unknown counts as sent, as on the main chat. */
  hasUserMessage: boolean
}): {
  row: ReactNode
  /** The pressed chip stands for the conductor mode bolt in the agent spot. */
  pressed: boolean
  /** The agent picker is hidden while the chip turns conductor mode on. */
  turningOn: boolean
  /** Set while the switch is in flight: the composer is held, this its placeholder. */
  hold: string | undefined
} {
  const crew = useCrewModeSwitch({ currentSlot: paneSlot, defaultAgent, hasUserMessage, switchAgent, autoOpenBoard: false })
  const noteId = useId()
  const shown = crew.crewModeEligible && newSession
  const pressed = shown && crew.crewModeChosen
  const busy = !!paneSlot?.running
  const note = shown && !pressed && busy ? i18nT('components.crewMode.chip_hint_busy') : null
  const row = shown ? (
    <div className="mx-auto w-fit max-w-full px-4 pt-2 pb-2 flex flex-wrap items-center justify-center gap-x-2 gap-y-1" data-testid="chat-pane-chip-row">
      <CrewModeChip onTurnOn={crew.turnOnCrewMode} pressed={pressed} onTurnOff={crew.turnOffCrewMode} busy={busy}
        disabled={!!crew.crewModeSwitching} describedBy={note ? noteId : undefined} />
      {note && <span id={noteId} data-testid="crew-mode-note" className="text-[12px] text-muted text-center">{note}</span>}
    </div>
  ) : null
  const hold = !crew.crewModeSwitching ? undefined
    : crew.crewModeSwitching === 'on' ? i18nT('components.crewMode.switching_on') : i18nT('components.crewMode.switching_off')
  return { row, pressed, turningOn: crew.crewModeSwitching === 'on', hold }
}
