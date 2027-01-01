import { useId, useLayoutEffect, useState } from 'react'
import { i18nT } from '../i18n/t'
import { cn } from '../lib/utils'
import { showInvisible } from '../utils/invisibleText'
import { Btn } from './ui'

const LINE = 'text-[12px] leading-4 break-words text-warn-text'

/** Why Kiro's own safety check left a call to the person, in the check's words
 *  (`safety_flag_reason` of the card's meta). A *flagged* call that came with no reason, as a
 *  sub-agent's does, says only that it was; '' for any other call. */
export function safetyFlagText(reason: unknown, flagged: unknown): string {
  if (typeof reason === 'string' && reason) return i18nT('components.safetyFlag.reason', { reason: showInvisible(reason) })
  return flagged ? i18nT('components.safetyFlag.flagged') : ''
}

/** That the check flagged the call (`safety_flagged`), on a card outside the chat and on the
 *  main chat's card, under the row that says why. The check's own words quote the call, so
 *  only the chat's own cards show them. */
export function SafetyFlagLine({ flagged, className }: { flagged: unknown; className?: string }) {
  return flagged ? <p className={cn(LINE, className)} data-testid="safety-flag">{i18nT('components.safetyFlag.flagged')}</p> : null
}

/** The reason on a small card: two lines, or what *clamp* says where it stands first, so the
 *  answers stay in view, and a button that opens it in place when more is hidden. Measured on every
 *  resize. */
export function SafetyFlagReason({ reason, flagged, className, clamp = 'line-clamp-2' }: { reason: unknown; flagged: unknown; className?: string; clamp?: string }) {
  const [open, setOpen] = useState(false)
  const [cut, setCut] = useState(false)
  const [box, setBox] = useState<HTMLParagraphElement | null>(null)
  const id = useId()
  const text = safetyFlagText(reason, flagged)
  useLayoutEffect(() => {
    if (!box || open) return
    const measure = () => setCut(box.scrollHeight > box.clientHeight + 1)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const sizes = new ResizeObserver(measure)
    sizes.observe(box)
    return () => sizes.disconnect()
  }, [box, open, text])
  if (!text) return null
  return (
    <div className={className}>
      <p ref={setBox} id={id} className={cn(LINE, !open && clamp)} data-testid="safety-flag">{text}</p>
      {(cut || open) && (
        <Btn type="button" data-testid="safety-flag-toggle" data-offline-local="" aria-expanded={open} aria-controls={id} onClick={() => setOpen(on => !on)} className="p-0 bg-transparent border-0 text-[12px] leading-4 text-accent cursor-pointer hover:underline">
          {i18nT(open ? 'components.chatInput.approval_title_less' : 'components.chatInput.approval_title_more')}
        </Btn>
      )}
    </div>
  )
}
