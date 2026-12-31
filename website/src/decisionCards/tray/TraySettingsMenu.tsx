/**
 * The tray's settings button and the small panel it opens over the tray's right end (`traySettings`).
 * Every choice takes effect as it is made.
 */
import { useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Settings } from 'lucide-react'
import { Btn, Toggle } from '../../components/ui'
import { Popover, PopoverContent, PopoverTrigger } from '../../components/ui/popover'
import { CARD_GLYPH_PX } from './constants'
import { CARD_BUTTON, TRAY_BUTTON } from './trayPaint'
import { NEW_CARD_ENDS, opensNewCards, setTraySettings, type NewCardEnd, type TraySettings } from './traySettings'

const NEW_KEY: Record<NewCardEnd, string> = { first: 'decisionCards.settings_new_first', last: 'decisionCards.settings_new_last' }

/** The panel stands this far over the tray, its right edge on the tray's. */
const OVER_TRAY_PX = 8
/** From the button's top and right to the tray's own (`TRAY_PAD`, the column's rise and the button over it). */
const TO_TRAY_TOP = 38
const TO_TRAY_RIGHT = 8
const OUT_MS = 120
const OUT_EASE = [0.3, 0, 0.8, 0.15] as const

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

/** The panel's still copy fades as it closes; the panel itself is gone at once, so the next press is never its. */
function fadeCopy(el: HTMLElement | null): void {
  const at = el?.getBoundingClientRect()
  if (!el || !at || !el.animate) return
  const c = el.cloneNode(true) as HTMLElement
  for (const e of [c, ...c.querySelectorAll('*')]) for (const a of ['id', 'data-testid', 'name', 'data-state']) e.removeAttribute(a)
  c.setAttribute('aria-hidden', 'true')
  c.setAttribute('inert', '')
  Object.assign(c.style, { position: 'fixed', left: `${at.left}px`, top: `${at.top}px`, width: `${at.width}px`, height: `${at.height}px`, margin: '0', pointerEvents: 'none', animation: 'none' })
  document.body.appendChild(c)
  const gone = () => c.remove()
  c.animate([{ opacity: 1, transform: 'scale(1)' }, { opacity: 0, transform: 'scale(.98)' }], { duration: OUT_MS, easing: `cubic-bezier(${OUT_EASE.join(',')})`, fill: 'forwards' }).finished.then(gone, gone)
}

export interface TraySettingsMenuProps {
  settings: TraySettings
  reduced: boolean
  /** It stands under the open cards, a phone's or a tablet's, not in the tray. */
  onCard?: 'phone' | 'card'
}

export function TraySettingsMenu({ settings, reduced, onCard }: TraySettingsMenuProps) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const panel = useRef<HTMLDivElement>(null)
  const autoId = useId()
  const change = (v: boolean) => {
    if (!v && !reduced) fadeCopy(panel.current)
    setOpen(v)
  }
  return (
    <Popover open={open} onOpenChange={change}>
      <PopoverTrigger asChild>
        <Btn
          aria-label={t('decisionCards.settings')}
          title={t('decisionCards.settings')}
          data-testid={onCard ? 'decision-card-settings' : 'decision-tray-settings'}
          data-tray-control=""
          className={onCard === 'phone' ? CARD_BUTTON : TRAY_BUTTON}
        >
          <Settings size={onCard === 'phone' ? CARD_GLYPH_PX : 14} aria-hidden />
        </Btn>
      </PopoverTrigger>
      <PopoverContent
        ref={panel}
        side="top"
        align="end"
        sideOffset={onCard ? OVER_TRAY_PX : TO_TRAY_TOP + OVER_TRAY_PX}
        alignOffset={onCard ? 0 : -TO_TRAY_RIGHT}
        collisionPadding={8}
        aria-label={t('decisionCards.settings')}
        data-testid="decision-settings-panel"
        data-tray-panel={onCard ?? ''}
        variant="list"
        className="w-[252px] overflow-y-auto"
        style={{ maxHeight: 'var(--radix-popover-content-available-height)' }}
      >
        <div className="flex flex-col gap-2.5 px-1 pb-1 pt-1.5 text-[12.5px] leading-[1.3]">
        <Choice legend={t('decisionCards.settings_new_cards')} value={settings.newCards} onPick={v => setTraySettings({ newCards: v })} options={NEW_CARD_ENDS.map(v => ({ value: v, label: t(NEW_KEY[v]) }))} />
        <div className="flex min-h-[30px] items-center gap-3 px-1 pointer-coarse:min-h-[44px]">
          <label htmlFor={autoId} className="min-w-0 flex-1 cursor-pointer py-1">{t('decisionCards.settings_auto_open')}</label>
          <Toggle id={autoId} checked={opensNewCards(settings, onCard === 'phone')} onChange={v => setTraySettings({ autoOpen: v })} />
        </div>
        </div>
      </PopoverContent>
    </Popover>
  )
}
