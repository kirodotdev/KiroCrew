/**
 * The done face of an answered card: a tick, the answer at title size, and the
 * 'sent to <Bot>' line, centred a little above the middle.
 *
 * Its entrance, from the approved mock (`doneIn`): the tick draws itself along its
 * stroke, short leg first, once the old content has faded (`TICK_DELAY_MS`), and is
 * hidden until its drawn length is above zero, since a round cap would show a dot at
 * length zero; the answer and the line rise in over the tick's last 60 ms. Under
 * reduced motion everything is simply there. Hidden from assistive tech: the tray says
 * the answer once in its live region.
 */
import { useLayoutEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { motion } from 'framer-motion'
import { Check, Trash2 } from 'lucide-react'
import { ANSWER_DELAY_MS, SENT_LINE_DELAY_MS, TEXT_IN_MS, TEXT_RISE_PX } from './constants'

/** *declined*: the owner will not answer, so a grey bin comes in where the tick would draw itself. */
export function DoneFace({ answer, botName, reduced, declined = false }: { answer: string; botName: string; reduced: boolean; declined?: boolean }) {
  const { t } = useTranslation()
  const tick = useRef<HTMLSpanElement>(null)
  // Drawn by the card (`TrayCard`), on the same clock as the old content's fade-out, so
  // no frame shows both and none shows neither; here it only starts undrawn.
  useLayoutEffect(() => {
    const path = tick.current?.querySelector('path')
    if (!path) return
    path.setAttribute('pathLength', '1')
    path.setAttribute('stroke-dasharray', '1')
    if (reduced) return
    // Offset -1 to 0 draws from the path's end, which is the tick's short leg.
    path.setAttribute('stroke-dashoffset', '-1')
    path.setAttribute('opacity', '0')
  }, [reduced])
  const rise = (delay: number) => reduced
    ? {}
    : {
      initial: { opacity: 0, y: TEXT_RISE_PX },
      animate: { opacity: 1, y: 0 },
      transition: { duration: TEXT_IN_MS / 1000, delay: delay / 1000, ease: 'easeOut' as const },
    }
  return (
    <div aria-hidden data-testid="decision-done-face" className="absolute inset-0 flex items-center justify-center px-6 pointer-events-none">
      <div className="grid justify-items-center text-center max-w-full" style={{ translate: '0 -6%' }}>
        {declined ? (
          <span data-testid="decision-done-bin" className="mb-2 text-muted inline-flex" style={{ opacity: reduced ? 1 : 0 }}>
            <Trash2 size={28} strokeWidth={2} aria-hidden />
          </span>
        ) : (
          <span ref={tick} data-testid="decision-done-tick" className="mb-2 text-ok-text inline-flex">
            <Check size={28} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden />
          </span>
        )}
        <motion.b {...rise(ANSWER_DELAY_MS)} className="text-[20px] font-semibold leading-[1.25] text-text line-clamp-2 [overflow-wrap:anywhere]">
          {answer}
        </motion.b>
        <motion.span {...rise(SENT_LINE_DELAY_MS)} className="mt-[3px] text-[13px] text-muted">
          {t('decisionCards.sent_to', { name: botName })}
        </motion.span>
      </div>
    </div>
  )
}
