import { useLayoutEffect, useRef } from 'react'
import { ChevronDown } from 'lucide-react'

import { Glass } from './Glass'
import { useNextPromptBelow, type NextPromptBelowOptions } from '../hooks/useNextPromptBelow'
import { i18nT } from '../i18n/t'
import { queryComposer } from '../pages/chat/composerFocus'
import { stepTurn } from '../pages/chat/turnStep'

/**
 * "Next prompt" above the chat page's composer while a later prompt is below the
 * reading line; its tooltip is that prompt's label. A click is Alt+Down (the
 * registered turn stepper). It sits at the composer column's left edge, on the
 * jump-to-bottom pill's row, and one row higher on a pane under 42rem, so it
 * never meets the centred pill at either of its widths.
 */
export default function NextPromptButton(props: NextPromptBelowOptions) {
  const next = useNextPromptBelow(props)
  if (!next) return null
  return <NextPromptChip label={next.label} />
}

function NextPromptChip({ label }: { label: string }) {
  const holderRef = useRef<HTMLDivElement | null>(null)
  // Leaving while it holds keyboard focus (no pointer press) hands focus to the
  // composer, as the jump pill does, so a keyboard reader is not dropped on <body>.
  const pointerPressedRef = useRef(false)
  useLayoutEffect(() => {
    const holder = holderRef.current
    return () => {
      if (!pointerPressedRef.current && holder?.contains(document.activeElement)) queryComposer()?.focus()
    }
  }, [])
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
          data-testid="next-prompt"
        ><ChevronDown size={14} strokeWidth={2.5} aria-hidden /><span>{i18nT('pages.chatPage.next_prompt')}</span></Glass>
      </div>
    </div>
  )
}
