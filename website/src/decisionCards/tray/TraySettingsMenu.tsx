/**
 * The tray's settings button and the small panel it opens over the tray's right end (`traySettings`).
 * Every choice takes effect as it is made.
 */
import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Settings } from 'lucide-react'
import InfoTip from '../../components/InfoTip'
import { Toggle } from '../../components/ui'
import { TrayPanel, type PanelPlace } from './TrayPanel'
import { NEW_CARD_ENDS, opensNewCards, setTraySettings, type NewCardEnd, type TraySettings } from './traySettings'

const NEW_KEY: Record<NewCardEnd, string> = { first: 'decisionCards.settings_new_first', last: 'decisionCards.settings_new_last' }

interface ChoiceProps<T extends string> { legend: string; options: readonly { value: T; label: string }[]; value: T; onPick: (v: T) => void }

/** One choice of a few, all of them on screen: a group of radio buttons drawn side by side. */
function Choice<T extends string>({ legend, options, value, onPick }: ChoiceProps<T>) {
  const name = useId()
  return (
    <fieldset className="m-0 min-w-0 border-0 p-0">
      <legend className="mb-[5px] p-0 pl-1 text-[11.5px] font-medium text-muted">{legend}</legend>
      <div className="grid gap-0.5 rounded-[11px] bg-bg-hover p-[3px] grid-flow-col auto-cols-fr">
        {options.map(o => (
          <label
            key={o.value}
            className={`relative flex min-h-[30px] cursor-pointer items-center gap-2 rounded-[8px] px-[9px] py-[5px] pointer-coarse:min-h-[44px] has-focus-visible:outline-2 has-focus-visible:outline-accent justify-center ${o.value === value ? 'bg-bg-elevated font-semibold shadow-[0_0_0_1px_var(--border),0_1px_2px_rgba(0,0,0,.06)]' : ''}`}
          >
            <input type="radio" aria-label={o.label} className="sr-only" name={name} value={o.value} checked={o.value === value} onChange={() => onPick(o.value)} />
            <span className="min-w-0">{o.label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  )
}

export interface TraySettingsMenuProps {
  settings: TraySettings
  reduced: boolean
  /** It stands under the open cards, a phone's or a tablet's, not in the tray. */
  onCard?: PanelPlace
}

export function TraySettingsMenu({ settings, reduced, onCard }: TraySettingsMenuProps) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const autoId = useId()
  return (
    <TrayPanel open={open} onOpenChange={setOpen} reduced={reduced} onCard={onCard} nth={1} name={t('decisionCards.settings')} icon={Settings} id="settings">
        <div className="flex flex-col gap-2.5 px-1 pb-1 pt-1.5 text-[12.5px] leading-[1.3]">
        <Choice legend={t('decisionCards.settings_new_cards')} value={settings.newCards} onPick={v => setTraySettings({ newCards: v })} options={NEW_CARD_ENDS.map(v => ({ value: v, label: t(NEW_KEY[v]) }))} />
        <div className="flex min-h-[30px] items-center gap-3 px-1 pointer-coarse:min-h-[44px]">
          <div className="flex min-w-0 flex-1 items-center gap-1.5">
            <label htmlFor={autoId} className="min-w-0 cursor-pointer py-1">{t('decisionCards.settings_auto_open')}</label>
            {/* What opens differs: a computer's tray, or on a phone, which has none, the card. */}
            <InfoTip text={t(onCard === 'phone' ? 'decisionCards.settings_auto_open_hint_phone' : 'decisionCards.settings_auto_open_hint')} placement="top" />
          </div>
          <Toggle id={autoId} checked={opensNewCards(settings, onCard === 'phone')} onChange={v => setTraySettings({ autoOpen: v })} />
        </div>
        </div>
    </TrayPanel>
  )
}
