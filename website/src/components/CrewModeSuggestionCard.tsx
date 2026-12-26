import { X } from 'lucide-react'
import { CrewModeChip } from './CrewModeChip'
import { i18nT } from '../i18n/t'
import { useAppDispatch, useAppSelector } from '../store'
import { dismissCrewModeSuggestion } from '../store/chatSlice'
import { isUnsafeKey } from '../store/chat/wire'

interface CrewModeSuggestionCardProps {
  slot: string
  onTurnOn: () => void | Promise<boolean>
  busy: boolean
  disabled: boolean
}

export function CrewModeSuggestionCard({ slot, onTurnOn, busy, disabled }: CrewModeSuggestionCardProps) {
  const dispatch = useAppDispatch()
  const suggested = useAppSelector(s => !isUnsafeKey(slot) && Object.prototype.hasOwnProperty.call(s.chat.crewModeSuggestions ?? {}, slot))
  if (!suggested) return null
  return (
    <div className="px-4 pb-2 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      <div
        role="region"
        aria-label={i18nT('components.crewMode.chip_off')}
        data-testid="crew-mode-suggestion"
        className="flex flex-wrap items-center gap-3 border border-accent/30 rounded-xl bg-card shadow-md px-4 py-3 animate-scale-in"
      >
        <p className="m-0 flex-1 min-w-[12rem] text-[13px] text-text">{i18nT('components.crewMode.suggestion_body')}</p>
        <CrewModeChip testId="crew-mode-suggestion-switch" onTurnOn={onTurnOn} busy={busy} disabled={disabled} />
        <button
          type="button"
          data-testid="crew-mode-suggestion-dismiss"
          aria-label={i18nT('components.crewMode.suggestion_dismiss')}
          title={i18nT('components.crewMode.suggestion_dismiss')}
          onClick={() => dispatch(dismissCrewModeSuggestion({ slot }))}
          className="h-7 w-7 inline-flex items-center justify-center rounded-lg text-muted bg-transparent border-none cursor-pointer hover:text-text hover:bg-bg-hover"
        >
          <X size={14} aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}
