import { useState, useRef, useEffect, useLayoutEffect } from 'react'
import { OverlayPortal } from './overlayRoot'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { EyeOff, Ghost, Loader2, Undo2, VenetianMask } from 'lucide-react'
import { Glass } from './Glass'
import { anchoredPopupBox, type AnchoredPopupBox } from '../lib/pickerMenu'

import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'

export type MemoryMode = 'persistent' | 'incognito' | 'temporary'

interface MemoryModeChipProps {
  memoryMode?: string
  onSwitchMode: (mode: MemoryMode) => void
  /** A switch is in flight: the chip is disabled and says so. */
  switching?: boolean
  /** An optimize must settle first: the chip is inert and says why. */
  disabled?: boolean
  /** Open the popover below the chip, capped to the room below: the top-down
   *  chat layout puts the composer at the top of the window, where there is
   *  no room above. Defaults to false. */
  openBelow?: boolean
}

const GAP = 6
const EDGE = 8

/** Memory-mode chooser chip: opens an incognito/temporary popover, or offers the way back when one is active. */
export function MemoryModeChip({ memoryMode, onSwitchMode, switching = false, disabled = false, openBelow = false }: MemoryModeChipProps) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState<(AnchoredPopupBox & { left: number }) | null>(null)
  const btnRef = useRef<HTMLButtonElement>(null)
  const popRef = useRef<HTMLDivElement>(null)

  // Close on outside click
  useEffect(() => {
    if (!open) return
    const handler = (e: MouseEvent) => {
      const t = e.target as Node
      if (popRef.current?.contains(t) || btnRef.current?.contains(t)) return
      setOpen(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [open])

  // Escape closes the popover through the page-wide Escape stack (#25202), so
  // one press closes only it, and hands focus back to the chip.
  useEscapeLayer(open, e => {
    if (e.isComposing) return 'yield'
    setOpen(false)
    btnRef.current?.focus()
    return 'take'
  }, ESCAPE_PRIORITY.menu)

  // Opens UPWARD (never over the composer): bottom edge GAP above the chip, centred and clamped to the viewport.
  // With `openBelow`, GAP under the chip instead, capped to the room below.
  useLayoutEffect(() => {
    if (!open) { setPos(null); return }
    const b = btnRef.current?.getBoundingClientRect()
    const p = popRef.current
    if (!b || !p) return
    const w = p.offsetWidth
    const vw = window.innerWidth
    const left = Math.min(Math.max(EDGE, b.left + b.width / 2 - w / 2), Math.max(EDGE, vw - EDGE - w))
    setPos({ ...anchoredPopupBox(b, openBelow, GAP), left })
  }, [open, openBelow])

  const currentMode = (memoryMode ?? 'persistent') as MemoryMode
  // A non-persistent memory mode is the ephemeral state; the trigger
  // then offers the way back instead of the chooser.
  const ephemeralActive = currentMode !== 'persistent'
  const label = switching
    ? i18nT('components.welcomeView.switching_memory_mode')
    : disabled
    ? i18nT('components.welcomeView.memory_mode_wait_for_optimize')
    : !ephemeralActive
    ? i18nT('components.welcomeView.choose_memory_mode')
    : currentMode === 'incognito'
      ? i18nT('components.welcomeView.incognito_active_switch_to_persistent')
      : i18nT('components.welcomeView.temporary_active_switch_to_persistent')

  return (
    <>
      {/* The chip IS a glass pane (components/Glass.tsx, chip variant): the
          same primitive as the composer, rendered as the button. `glass-warn`
          mixes the warn hue INTO the tint while a non-persistent mode is on. */}
      <Glass
        as="button"
        variant="chip"
        radius={8}
        type="button"
        data-testid="memory-mode-chip"
        disabled={switching || disabled}
        aria-busy={switching || disabled}
        {...uiLocation('chat.memory-mode', btnRef)}
        className={`inline-flex items-center gap-1.5 rounded-lg border border-transparent px-3 py-1 text-[12px] transition-colors cursor-pointer disabled:cursor-wait ${
          ephemeralActive
            ? 'glass-warn glass-warn-fg'
            : 'glass-hover text-muted hover:text-text'
        }`}
        onClick={() => {
          if (!ephemeralActive) setOpen(!open)
          else onSwitchMode('persistent')
        }}
      >
        {switching ? <Loader2 size={13} className="animate-spin" /> : !ephemeralActive ? <Ghost size={13} /> : <Undo2 size={13} />}
        <span>{label}</span>
      </Glass>
      {open && !switching && !disabled && <OverlayPortal>
        <div
          ref={popRef}
          data-testid="memory-mode-popover"
          className={`fixed z-[9999] bg-bg-elevated border border-border rounded-xl shadow-xl p-2 flex flex-col sm:flex-row gap-2 max-w-[calc(100vw-16px)]${openBelow ? ' overflow-y-auto' : ''}`}
          // Hidden for the one layout pass before it is measured, so it never flashes at 0,0.
          style={pos ?? { bottom: 0, left: 0, visibility: 'hidden' }}
        >
          {([
            { key: 'incognito' as const, Icon: EyeOff, label: i18nT('components.welcomeView.incognito'), desc: i18nT('components.welcomeView.incognito_desc'), tile: 'bg-warn-subtle text-warn-text' },
            { key: 'temporary' as const, Icon: VenetianMask, label: i18nT('components.welcomeView.temporary'), desc: i18nT('components.welcomeView.temporary_desc'), tile: 'bg-aim-subtle text-aim' },
          ] as const).map(t => (
            <button
              key={t.key}
              type="button"
              className="w-[240px] max-w-full min-w-0 p-3 rounded-xl border border-border bg-card hover:border-accent transition-colors text-left grid grid-cols-[30px_1fr] gap-x-2.5 gap-y-1 items-start cursor-pointer"
              onClick={() => { onSwitchMode(t.key); setOpen(false) }}
            >
              <span aria-hidden="true" className={`row-span-2 w-[30px] h-[30px] rounded-lg flex items-center justify-center ${t.tile}`}>
                <t.Icon size={15} />
              </span>
              <span className="text-[13px] font-semibold text-text min-w-0">{t.label}</span>
              <span className="text-[11px] text-muted leading-snug min-w-0">{t.desc}</span>
            </button>
          ))}
        </div>
      </OverlayPortal>}
    </>
  )
}
