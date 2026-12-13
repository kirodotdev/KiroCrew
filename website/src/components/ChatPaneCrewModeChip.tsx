import { useId, type ReactNode } from 'react'
import { CrewModeChip } from './CrewModeChip'
import { MemoryModeChip } from './MemoryModeChip'
import { useCrewModeSwitch } from '../pages/chat/page/crewModeSwitch'
import { i18nT } from '../i18n/t'
import type { ChatSlot } from '../types'
import type { useChatPaneMemorySwitch } from './useChatPaneMemorySwitch'

/**
 * The chip row a Split View pane draws above its composer on a new session: the
 * main chat's Memory mode and Conductor Mode chips (ComposerDockView's
 * welcome-state row), for the pane's own slot. The Conductor Mode chip goes
 * through the pane's own agent switch, with no `openView`: the side panel shows
 * the main chat's session, so the pane's switch opens no Board. The Memory mode
 * chip shows only when the host can put a replacement session in the pane's
 * place (`memory`), since a memory-mode switch replaces the session.
 */
export function useChatPaneCrewModeChip({ paneSlot, defaultAgent, switchAgent, newSession, hasUserMessage, memory }: {
  paneSlot: ChatSlot | undefined
  defaultAgent: string
  /** The pane's agent switch: resolves `false` on a refusal it reported itself. */
  switchAgent: (name: string, kind?: 'member' | 'template') => Promise<boolean>
  /** The pane's page is loaded and holds no row, with nothing older on the
   *  server, no turn running and no question waiting. */
  newSession: boolean
  /** Unknown counts as sent, as on the main chat. */
  hasUserMessage: boolean
  /** The pane's memory-mode switch; absent when its host cannot replace the session. */
  memory?: ReturnType<typeof useChatPaneMemorySwitch>
}): {
  row: ReactNode
  /** The pressed chip stands for the conductor mode bolt in the agent spot. */
  pressed: boolean
  /** The agent picker is hidden while the chip turns conductor mode on. */
  turningOn: boolean
  /** Set while a switch is in flight: the composer is held, this its placeholder. */
  hold: string | undefined
} {
  const crew = useCrewModeSwitch({ currentSlot: paneSlot, defaultAgent, hasUserMessage, switchAgent, autoOpenBoard: false })
  const noteId = useId()
  const shown = crew.crewModeEligible && newSession
  const pressed = shown && crew.crewModeChosen
  // As on the main chat: a conductor mode chat shows no memory chip, except
  // beside the pressed chip that can still turn it off.
  const memoryShown = !!memory && newSession && (!crew.crewModeChosen || pressed)
  const memorySwitching = !!memory?.switching
  const busy = !!paneSlot?.running
  const note = shown && !pressed && busy ? i18nT('components.crewMode.chip_hint_busy') : null
  const row = shown || memoryShown ? (
    <div className="mx-auto w-fit max-w-full px-4 pt-2 pb-2 flex flex-wrap items-center justify-center gap-x-2 gap-y-1" data-testid="chat-pane-chip-row">
      {memory && memoryShown && (
        <MemoryModeChip memoryMode={paneSlot?.memory_mode ?? 'persistent'} onSwitchMode={memory.switchMode}
          switching={memorySwitching} disabled={memory.optimizing} />
      )}
      {shown && (
        <CrewModeChip onTurnOn={crew.turnOnCrewMode} pressed={pressed} onTurnOff={crew.turnOffCrewMode} busy={busy}
          disabled={memorySwitching || !!crew.crewModeSwitching} describedBy={note ? noteId : undefined} />
      )}
      {note && <span id={noteId} data-testid="crew-mode-note" className="text-[12px] text-muted text-center">{note}</span>}
      {/* Announces why the composer is locked, as the main chat's row does. */}
      {memoryShown && <span role="status" className="sr-only" data-testid="chat-pane-memory-switch-status">{memorySwitching ? i18nT('components.welcomeView.switching_memory_mode') : ''}</span>}
    </div>
  ) : null
  const hold = memorySwitching ? i18nT('components.welcomeView.switching_memory_mode')
    : !crew.crewModeSwitching ? undefined
      : crew.crewModeSwitching === 'on' ? i18nT('components.crewMode.switching_on') : i18nT('components.crewMode.switching_off')
  return { row, pressed, turningOn: crew.crewModeSwitching === 'on', hold }
}
