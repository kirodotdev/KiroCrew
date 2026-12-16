import { type RefObject, useLayoutEffect, useRef } from 'react'
import { ChevronDown } from 'lucide-react'

import { Glass } from './Glass'
import { useNextPromptBelow, type NextPromptBelowOptions } from '../hooks/useNextPromptBelow'
import { i18nT } from '../i18n/t'
import { stepTurn } from '../pages/chat/turnStep'

export interface NextPromptButtonProps extends NextPromptBelowOptions {
  /** Whether the turn minimap is drawn, as the minimap itself reports it
   *  (`TurnNavigationMinimap`'s `onDrawnChange`); false where no minimap is mounted. */
  railDrawn: boolean
}

/**
 * "Next prompt" above the chat page's composer while the turn stepper has a next
 * step down; its tooltip is that step's prompt label. A click is Alt+Down (the
 * registered turn stepper), and the button's `data-turn-step` mark lets a press
 * on it continue a run of steps as the chord does. It sits at the composer
 * column's left edge, on the jump-to-bottom pill's row, and one row higher on a
 * pane under 42rem, so it never meets the centred pill at either of its widths.
 *
 * It shows only where the turn minimap is not drawn (a coarse pointer, a window
 * under the `md` width, a narrow pane, or no gutter on the minimap's side). It
 * does not measure that itself: it reads the minimap's own report of the
 * decision, so the two cannot disagree on any trigger.
 */
export default function NextPromptButton({ railDrawn, ...props }: NextPromptButtonProps) {
  // While the rail is drawn the control cannot show, so the hook sits idle:
  // no scroll listener and no per-frame peek. It reads once, in the layout
  // effect of the commit that turns the rail off, so the control is in that paint.
  const next = useNextPromptBelow({ ...props, active: props.active && !railDrawn })
  if (!next || railDrawn) return null
  return <NextPromptChip label={next.label} scrollerRef={props.scrollerRef} />
}

function NextPromptChip({ label, scrollerRef }: { label: string; scrollerRef: RefObject<HTMLElement | null> }) {
  const holderRef = useRef<HTMLDivElement | null>(null)
  // Leaving while it holds keyboard focus (no pointer press) hands focus to the
  // transcript, so a keyboard reader is not dropped on <body> and one more Enter
  // never sends the composer's draft. Never to the jump-to-bottom pill: when the
  // pill then leaves at the bottom, its own cleanup moves focus to the composer.
  const pointerPressedRef = useRef(false)
  useLayoutEffect(() => {
    const holder = holderRef.current
    const scroller = scrollerRef.current
    return () => {
      if (pointerPressedRef.current || !holder?.contains(document.activeElement)) return
      scroller?.focus()
    }
  }, [scrollerRef])
  return (
    <div ref={holderRef} className="@container absolute -top-10 inset-x-0 z-10 pointer-events-none">
      <div className="px-4 mx-auto w-full flex -translate-y-10 @2xl:translate-y-0" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
        <Glass
          as="button"
          variant="chip"
          radius={16}
          className="h-8 pl-2.5 pr-3 gap-1.5 text-[12px] font-medium whitespace-nowrap rounded-full flex items-center cursor-pointer pointer-events-auto transition-all duration-200 glass-hover text-text active:scale-95 active:duration-75 shadow-md"
          onPointerDown={() => { pointerPressedRef.current = true }}
          onKeyDown={() => { pointerPressedRef.current = false }}
          onBlur={() => { pointerPressedRef.current = false }}
          onClick={() => { stepTurn(1) }}
          title={label}
          data-turn-step=""
          data-testid="next-prompt"
        ><ChevronDown size={14} strokeWidth={2.5} aria-hidden /><span>{i18nT('pages.chatPage.next_prompt')}</span></Glass>
      </div>
    </div>
  )
}
