/**
 * The minimized tray in the top bar: a small icon with how many cards wait, and the thin line that
 * sets it apart from the bar's own buttons. Both are there only while the tray is minimized to the
 * bar and something waits. Pressed, the row of cards opens again at the bottom of the page.
 */
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { AnimatePresence, motion } from 'framer-motion'
import { GalleryHorizontalEnd } from 'lucide-react'
import Clickable from '../../components/Clickable'
import { fmtNumber } from '../../i18n/format'
import { barRoom, type BarRoom } from './barRoom'
import { COUNT_IN_MS, EASE_GROW, ROW_FADE_MS, TO_BAR_MS, TRAY_OUT_MS } from './constants'

/** How much of its room the icon has, 0 to 1: moved with the icon's own motion, so a press on the way takes it from where it is. */
const ROOM = '--bar-room'

export interface TrayBarIconProps {
  slot: HTMLElement | null
  shown: boolean
  count: number
  reduced: boolean
  /** The tray is on its way here (`iconFlight`): the icon holds its place and is drawn as that lands. */
  coming: boolean
  onOpen: () => void
}

export function TrayBarIcon({ slot, shown, count, reduced, coming, onOpen }: TrayBarIconProps) {
  const { t } = useTranslation()
  const digits = useRef<HTMLSpanElement>(null)
  // A count that changes fades in at once, on a dot that stays: nothing in the bar moves or goes for it.
  const was = useRef(count)
  useEffect(() => {
    if (was.current === count) return
    was.current = count
    if (!reduced) digits.current?.animate?.([{ opacity: 0.2 }, { opacity: 1 }], { duration: COUNT_IN_MS, easing: 'ease-out' })
  }, [count, reduced])
  // The search box beside it gives up the icon's room as the tray comes, and takes it back as it goes (`barRoom`).
  const room = useRef<BarRoom | null>(null)
  useLayoutEffect(() => {
    if (!slot || !shown || reduced || room.current) return
    room.current = barRoom(slot)
    room.current?.give(0)
  }, [slot, shown, reduced])
  const roomDone = useCallback(() => { room.current?.give(1); room.current = null }, [])
  useLayoutEffect(() => roomDone, [slot, reduced, roomDone])
  if (!slot) return null
  const roomMove = { duration: TO_BAR_MS / 1000, ease: EASE_GROW }
  // Only where there is room to give: on a phone it would keep the faded icon in the bar, and the title cut, for longer.
  const gives = slot.dataset.place === 'focus'
  const roomAt = (u: number): Record<`--${string}`, number> => (gives ? { [ROOM]: u } : {})
  return createPortal(
    <AnimatePresence onExitComplete={roomDone}>
      {shown && (
        <motion.span
          key="icon"
          data-testid="decision-bar-group"
          className="flex items-center gap-[7px]"
          // With reduced motion nothing travels: it only fades in, its room there at once.
          initial={{ opacity: coming ? 1 : 0, ...roomAt(reduced ? 1 : 0) }}
          animate={{ opacity: 1, ...roomAt(1), transition: reduced ? { duration: ROW_FADE_MS / 1000 } : { duration: COUNT_IN_MS / 1000, [ROOM]: roomMove } }}
          exit={reduced ? undefined : { opacity: 0, ...roomAt(0), transition: { duration: TRAY_OUT_MS / 2000, [ROOM]: roomMove } }}
          onUpdate={v => room.current?.give(Number(v[ROOM]))}
        >
          <Clickable
            data-testid="decision-bar-icon"
            data-tray-toggle=""
            aria-label={t('decisionCards.tray_count', { n: fmtNumber(count) })}
            aria-expanded={false}
            title={t('decisionCards.tray_count', { n: fmtNumber(count) })}
            onClick={onOpen}
            className="relative flex items-center justify-center w-7 h-7 rounded-md text-muted hover:text-text hover:bg-bg-hover transition-colors cursor-pointer"
            style={{ visibility: coming ? 'hidden' : undefined }}
          >
            <GalleryHorizontalEnd size={15} aria-hidden />
            <span aria-hidden data-testid="decision-bar-count" className="absolute -top-1 -right-1 min-w-[16px] h-[16px] px-1 rounded-full bg-accent text-accent-fg text-[10px] font-bold flex items-center justify-center tabular-nums">
              <span ref={digits}>{count > 99 ? `${fmtNumber(99)}+` : fmtNumber(count)}</span>
            </span>
          </Clickable>
          {/* It comes in over the end of the flight, so it is there as the icon lands and not before. */}
          <motion.span
            aria-hidden
            data-testid="decision-bar-line"
            className="w-px h-4 bg-border-strong"
            initial={coming && !reduced ? { opacity: 0 } : false}
            animate={{ opacity: 1 }}
            transition={{ delay: TO_BAR_MS * 0.6 / 1000, duration: TO_BAR_MS * 0.4 / 1000 }}
          />
        </motion.span>
      )}
    </AnimatePresence>,
    slot,
  )
}
