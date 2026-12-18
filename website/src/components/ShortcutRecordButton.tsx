import { Btn } from './ui'
import { KeyCapSequence } from './ShortcutsModal'
import { i18nT } from '../i18n/t'

/**
 * The button every shortcut editor records with: the bound chord's caps, or the
 * record prompt when nothing is bound and while recording (then with a pulsing
 * dot). Clicking starts recording, or cancels it while recording.
 */
export function ShortcutRecordButton({ recording, caps, onClick }: { recording: boolean; caps: string[]; onClick: () => void }) {
  return (
    <Btn
      onClick={onClick}
      aria-label={i18nT('pages.settings.shortcutsPanel.record_prompt')}
      className={recording ? 'border-accent text-accent' : ''}
    >
      {recording ? (
        <span className="flex items-center gap-1.5">
          <span className="w-2 h-2 rounded-full bg-accent animate-pulse" aria-hidden="true" />
          {i18nT('pages.settings.shortcutsPanel.record_prompt')}
        </span>
      ) : caps.length > 0 ? (
        <span className="flex items-center gap-1"><KeyCapSequence caps={caps} plus /></span>
      ) : (
        i18nT('pages.settings.shortcutsPanel.record_prompt')
      )}
    </Btn>
  )
}
