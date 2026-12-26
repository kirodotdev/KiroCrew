/**
 * The tray's left block: how many decisions wait, with the waiting Bots' faces, or,
 * while a card is open, which Bot's card it is. The block never scrolls with the row,
 * and it is where an answered card lands. The two faces swap without overlapping: the
 * old one is gone by the motion's half and the new one starts there.
 */
import { forwardRef, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import CrewAvatar from '../../components/CrewAvatar'
import { motion } from 'framer-motion'
import { Check } from 'lucide-react'
import { fmtNumber } from '../../i18n/format'
import { COUNT_OUT_MS, COUNT_TICK_IN_MS, OPEN_MS, SMALL_H } from './constants'

export interface Face { name: string; avatar?: unknown }

export function FaceStack({ faces, size, ring }: { faces: readonly Face[]; size: number; ring: number }) {
  return (
    <span className="inline-flex items-center flex-none" aria-hidden>
      {faces.map((f, i) => (
        <span
          key={f.name}
          className="relative flex-none rounded-full"
          style={{ width: size, height: size, marginLeft: i ? -Math.round(size / 4) : 0, boxShadow: `0 0 0 ${ring}px var(--bg-elevated)` }}
        >
          <CrewAvatar seed={f.name} avatar={f.avatar} size={size} className="w-full h-full" />
        </span>
      ))}
    </span>
  )
}

export interface TrayCountProps {
  count: number
  faces: readonly Face[]
  /** The Bot whose card is open, or null. */
  front: Face | null
  width: number
  reduced: boolean
  /** The last card has landed: a tick and "All answered" stand where the count was. */
  allDone?: boolean
  /** A finger on it moves the row (`pullRow`), so no side drawer takes that one. */
  pulls?: boolean
}

/** *ref* is the number the flight lands on. */
export const TrayCount = forwardRef<HTMLSpanElement, TrayCountProps>(function TrayCount({ count, faces, front, width, reduced, allDone = false, pulls = false }, ref) {
  const { t } = useTranslation()
  const half = OPEN_MS / 2
  // The last front face stays drawn while it fades out.
  const last = useRef<Face | null>(null)
  if (front) last.current = front
  const drawn = front ?? last.current
  const swap = (shown: boolean) => ({
    opacity: shown ? 1 : 0,
    transition: reduced ? 'none' : `opacity ${half}ms ease-out ${shown ? half : 0}ms`,
  })
  return (
    <div className="relative flex-none text-muted" style={{ width, height: SMALL_H }} data-testid="decision-tray-count" data-owns-swipe={pulls ? 'left right' : undefined}>
      <div className="absolute inset-0 flex flex-col justify-center items-start gap-1.5 pl-1.5 pr-1" style={swap(front === null)} aria-hidden={front !== null}>
        <span className="flex items-center gap-[7px] whitespace-nowrap">
          <FaceStack faces={faces} size={28} ring={2} />
          <span className="inline-grid" style={{ transformOrigin: '50% 55%' }}>
            <span
              ref={ref}
              data-testid="decision-tray-count-n"
              className="inline-block text-[22px] font-[650] leading-none tabular-nums [grid-area:1/1]"
              style={{
                color: 'var(--count-fg, var(--accent))', transformOrigin: '50% 55%',
                opacity: allDone ? 0 : 1, transition: reduced ? 'none' : `opacity ${COUNT_OUT_MS}ms ease-in`,
              }}
            >
              {fmtNumber(count)}
            </span>
            {allDone && (
              <motion.span
                data-testid="decision-tray-count-done"
                className="[grid-area:1/1] inline-flex items-center"
                style={{ color: 'var(--count-fg, var(--accent))' }}
                initial={reduced ? false : { opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ duration: COUNT_TICK_IN_MS / 1000 }}
              >
                <Check size={22} strokeWidth={2.5} aria-hidden />
              </motion.span>
            )}
          </span>
        </span>
        <span className="text-[12px] whitespace-nowrap">{allDone ? t('decisionCards.all_answered') : t('decisionCards.count_label')}</span>
      </div>
      <div className="absolute inset-0 flex flex-col justify-center items-center text-center gap-0.5 px-1" style={swap(front !== null)} aria-hidden={front === null}>
        {drawn && (
          <>
            <FaceStack faces={[drawn]} size={22} ring={0} />
            <span className="text-[12px]">{t('decisionCards.in_front')}</span>
            <b className="text-[12px] font-semibold text-text leading-[1.2] line-clamp-2 break-words">{drawn.name}</b>
          </>
        )}
      </div>
    </div>
  )
})
