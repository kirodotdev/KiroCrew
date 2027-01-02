/**
 * A button of the tray and the small panel it opens over the tray's right end: the settings
 * (`TraySettingsMenu`) and the cards answered last (`RecentAnswers`).
 */
import { useRef, type ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { Btn } from '../../components/ui'
import { Popover, PopoverContent, PopoverTrigger } from '../../components/ui/popover'
import { CARD_GLYPH_PX } from './constants'
import { CARD_BUTTON, TRAY_BUTTON } from './trayPaint'

/** The panel stands this far over the tray, its right edge on the tray's. */
const OVER_TRAY_PX = 8
/** From the top button's top and right to the tray's own (`TRAY_PAD`, the column's rise), and from one button to the next. */
const TO_TRAY_TOP = 8
const TO_TRAY_RIGHT = 8
const BUTTON_STEP = 30
const OUT_MS = 120
const OUT_EASE = [0.3, 0, 0.8, 0.15] as const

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

/** Where it stands: under the open cards, a phone's or a tablet's, or in the tray. */
export type PanelPlace = 'phone' | 'card' | undefined

export interface TrayPanelProps {
  open: boolean
  onOpenChange: (v: boolean) => void
  reduced: boolean
  onCard: PanelPlace
  /** Its button's place in the tray, from the top. */
  nth: number
  name: string
  icon: LucideIcon
  /** The test ids' last word. */
  id: string
  /** The list's wider panel. */
  wide?: boolean
  children: ReactNode
}

export function TrayPanel({ open, onOpenChange, reduced, onCard, nth, name, icon: Icon, id, wide = false, children }: TrayPanelProps) {
  const panel = useRef<HTMLDivElement>(null)
  const change = (v: boolean) => {
    if (!v && !reduced) fadeCopy(panel.current)
    onOpenChange(v)
  }
  return (
    <Popover open={open} onOpenChange={change}>
      <PopoverTrigger asChild>
        <Btn aria-label={name} title={name} data-testid={`decision-${onCard ? 'card' : 'tray'}-${id}`} data-tray-control="" className={onCard === 'phone' ? CARD_BUTTON : TRAY_BUTTON}>
          <Icon size={onCard === 'phone' ? CARD_GLYPH_PX : 14} aria-hidden />
        </Btn>
      </PopoverTrigger>
      <PopoverContent
        ref={panel}
        side="top"
        align="end"
        sideOffset={onCard ? OVER_TRAY_PX : TO_TRAY_TOP + nth * BUTTON_STEP + OVER_TRAY_PX}
        alignOffset={onCard ? 0 : -TO_TRAY_RIGHT}
        collisionPadding={8}
        aria-label={name}
        data-testid={`decision-${id}-panel`}
        data-tray-panel={onCard ?? ''}
        variant="list"
        className={wide ? 'w-[340px] max-w-[calc(100vw-16px)] overflow-y-auto' : 'w-[252px] overflow-y-auto'}
        style={{ maxHeight: 'var(--radix-popover-content-available-height)' }}
      >
        {children}
      </PopoverContent>
    </Popover>
  )
}
