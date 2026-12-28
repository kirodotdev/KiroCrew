import { useRef } from 'react'
import { offlineProps } from '../utils/offline'
import { usePaneOnline } from '../lib/offlineReading'
import { Glass } from './Glass'
import { Zap } from 'lucide-react'

import { i18nT } from '../i18n/t'
import { fireConductorModeEffect } from '../lib/conductorModeEffect'

interface CrewModeChipProps {
  /** Turns this chat into a conductor mode chat. A promise is a switch that asks
   *  first: it resolves `true` once the person confirmed and the switch started. */
  onTurnOn: () => void | Promise<boolean>
  /** the chip is a toggle. While conductor mode is on and no message is
   *  sent yet it shows pressed, and a click turns it off again. */
  pressed?: boolean
  onTurnOff?: () => void
  /** Greyed out while the chip cannot be pressed (a memory-mode switch, or a
   *  switch in flight). */
  disabled?: boolean
  /** A reply is running: the agent switch refuses mid-turn. */
  busy?: boolean
  /** Id of a visible line that says more about the chip. */
  describedBy?: string
  /** The mid-chat switch (right of the permission button) has its own id. */
  testId?: string
  /** The bolt alone, drawn like the permission button it sits beside. */
  iconOnly?: boolean
}

/** The composer's conductor mode switch. On a NEW chat (before its first message)
 *  it toggles in place -- pressed is on -- and the first message locks it. In a
 *  plain chat that already has messages the same chip, unpressed, sits right of
 *  the permission button and turns the chat on one way. */
export function CrewModeChip({ onTurnOn, pressed = false, onTurnOff, disabled = false, busy = false, describedBy, testId = 'crew-mode-chip', iconOnly = false }: CrewModeChipProps) {
  const paneOnline = usePaneOnline()
  const ref = useRef<HTMLElement | null>(null)
  const hint = busy
    ? i18nT('components.crewMode.chip_hint_busy')
    : pressed ? i18nT('components.crewMode.chip_hint_pressed') : i18nT('components.crewMode.chip_hint_off')
  const state = busy
    ? 'aria-disabled:cursor-not-allowed aria-disabled:opacity-60'
    : 'disabled:cursor-default disabled:opacity-60'
  const click = () => {
    if (busy) return
    if (pressed) { onTurnOff?.(); return }
    // The effect announces a switch that started: after a confirm, only once
    // the person said yes, from where the chip was when it was pressed.
    const rect = ref.current?.getBoundingClientRect() ?? null
    const started = onTurnOn()
    if (started) void started.then(ok => { if (ok) fireConductorModeEffect(rect) })
    else fireConductorModeEffect(rect)
  }
  const button = {
    type: 'button' as const,
    ref: ref as never,
    'data-testid': testId,
    'aria-label': i18nT('components.crewMode.chip_off'),
    'aria-pressed': pressed,
    'aria-describedby': describedBy,
    'aria-disabled': busy || undefined,
    title: hint,
    disabled: disabled || (pressed && !onTurnOff),
    onClick: click,
  }
  // Off is grey like the composer's other chips; only on wears the accent.
  const bolt = <Zap size={13} aria-hidden="true" fill={pressed ? 'currentColor' : 'none'} className={`inline-block shrink-0 ${pressed ? 'conductor-mode-accent' : ''}`} />
  if (iconOnly) {
    // The permission button's own box (ApprovalModePicker's trigger), so the two read as a pair.
    return (
      <button {...button} {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.change_conductor_mode')))} className={`h-7 px-2 rounded-lg text-muted flex items-center cursor-pointer transition-all bg-transparent border-none shrink-0 outline-hidden focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-accent/50 focus-visible:-outline-offset-2 ${busy ? '' : 'enabled:hover:text-text enabled:hover:bg-bg-hover'} ${state}`}>
        {bolt}
      </button>
    )
  }
  return (
    <Glass
      as="button"
      variant="chip"
      radius={8}
      {...button}
      {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.change_conductor_mode')))}
      className={`crew-chip inline-flex items-center gap-1.5 rounded-lg border border-transparent px-3 py-1 text-[12px] font-semibold transition-colors cursor-pointer text-muted hover:text-text ${state}`}
    >
      {bolt}
      <span className="crew-chip-text">{i18nT('components.crewMode.chip_off')}</span>
    </Glass>
  )
}
