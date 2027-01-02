/**
 * The tray's left block: how many decisions wait, with the waiting Bots' faces, or,
 * while a card is open, which Bot's card it is. The block never scrolls with the row,
 * and it is where an answered card lands. The two faces swap without overlapping: the
 * old one is gone by the motion's half and the new one starts there.
 */
import { forwardRef, useRef, type Ref } from 'react'
import { useTranslation } from 'react-i18next'
import { BotFace, type Bot } from '../BotFace'
import { motion } from 'framer-motion'
import { Check } from 'lucide-react'
import { fmtNumber } from '../../i18n/format'
import { COUNT_OUT_MS, COUNT_TICK_IN_MS, PILL_H, SMALL_H } from './constants'
import { computerPace } from './pace'

export function FaceStack({ faces, size, ring }: { faces: readonly Bot[]; size: number; ring: number }) {
  return (
    <span className="inline-flex items-center flex-none" aria-hidden>
      {faces.map((f, i) => (
        <span
          key={f.seed}
          className="relative flex-none rounded-full"
          style={{ width: size, height: size, marginLeft: i ? -Math.round(size / 4) : 0, boxShadow: `0 0 0 ${ring}px var(--bg-elevated)` }}
        >
          <BotFace bot={f} size={size} className="w-full h-full" />
        </span>
      ))}
    </span>
  )
}

/** The minimized tray: the waiting Bots' faces and how many cards. */
export const PILL = 'relative flex items-center gap-2 px-2 whitespace-nowrap rounded-[16px]'
/** *h* is the pill's height: what is in it keeps its share of that. */
export function PillFace({ faces, count, digits, allDone = false, h = PILL_H }: { faces: readonly Bot[]; count: string; digits?: Ref<HTMLSpanElement>; allDone?: boolean; h?: number }) {
  const share = h / PILL_H
  // Even, so each stands in the middle on whole pixels.
  const even = (px: number) => 2 * Math.round(px * share / 2)
  return (
    <>
      <span data-pill-faces="" data-fly="faces" className="relative flex"><FaceStack faces={faces} size={even(20)} ring={1.5} /></span>
      <span data-testid="decision-pill-count" data-fly="n" className="relative inline-grid place-items-center rounded-[11px] px-[7px] bg-accent-subtle font-bold tabular-nums" style={{ minWidth: even(22), height: even(22), fontSize: Math.round(12 * share), color: 'var(--count-fg)' }}>
        <span ref={digits}>{allDone ? <Check size={Math.round(13 * share)} strokeWidth={2.75} aria-hidden data-testid="decision-pill-done" /> : count}</span>
      </span>
    </>
  )
}

export interface TrayCountProps {
  count: number
  faces: readonly Bot[]
  /** The Bot whose card is open, or null. */
  front: Bot | null
  width: number
  reduced: boolean
  /** The last card has landed: a tick and "All answered" stand where the count was. */
  allDone?: boolean
  /** A finger on it moves the row (`pullRow`), so no side drawer takes that one. */
  pulls?: boolean
  /** How it goes out of sight under a phone's open card. */
  style?: React.CSSProperties
}

/** *ref* is the number the flight lands on. */
export const TrayCount = forwardRef<HTMLSpanElement, TrayCountProps>(function TrayCount({ count, faces, front, width, reduced, allDone = false, pulls = false, style }, ref) {
  const { t } = useTranslation()
  // A phone's is out of sight under its open card.
  const half = computerPace(front !== null).ms / 2
  // The last front face stays drawn while it fades out.
  const last = useRef<Bot | null>(null)
  if (front) last.current = front
  const drawn = front ?? last.current
  const swap = (shown: boolean) => ({
    opacity: shown ? 1 : 0,
    transition: reduced ? 'none' : `opacity ${half}ms ease-out ${shown ? half : 0}ms`,
  })
  return (
    <div className="relative flex-none text-muted" style={{ width, height: SMALL_H, ...style }} data-testid="decision-tray-count" data-owns-swipe={pulls ? 'left right' : undefined}>
      <div className="absolute inset-0 flex flex-col justify-center items-start gap-1.5 pl-1.5 pr-1" style={swap(front === null)} aria-hidden={front !== null}>
        <span className="flex items-center gap-[7px] whitespace-nowrap">
          <span data-fly="faces" className="relative flex"><FaceStack faces={faces} size={28} ring={2} /></span>
          <span className="inline-grid" style={{ transformOrigin: '50% 55%' }}>
            <span
              ref={ref}
              data-testid="decision-tray-count-n"
              data-fly="n"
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
            <span className="text-[12px]">{t('decisionCards.viewing')}</span>
            <b className="text-[12px] font-semibold text-text leading-[1.2] max-w-full line-clamp-2 break-words">{drawn.name}</b>
          </>
        )}
      </div>
    </div>
  )
})
