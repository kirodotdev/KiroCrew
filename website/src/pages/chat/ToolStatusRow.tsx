import { type ReactNode } from 'react'
import { motion, AnimatePresence, useReducedMotion } from 'framer-motion'
import { useSecondClock } from '../../hooks/useSecondClock'
import { fmtDuration as fmtDurationParts, fmtUnit } from '../../i18n/format'
import { i18nT } from '../../i18n/t'

// ── Row slide (height easing) ──
// The transcript is pinned to the bottom, and the virtualizer's pin is
// deliberately INSTANT (a smooth pin chases the moving bottom while output
// streams, so it never converges). Every height change therefore lands in a
// single frame: a tool row mounting at its full height, or its status line
// unmounting, teleports everything above it by that many pixels.
//
// Easing the ROW's height instead of the scroll leaves the pin instant and
// spreads the same movement over ~13 frames, which reads as the content sliding.
// It rides the path streaming growth already uses — the ResizeObserver reports
// each frame's height and re-pins — so no new scroll machinery is involved.
//
// Kept short and cheap: this fires on every tool call, and each animated frame
// costs one scrollTop write.
export const SLIDE_DURATION = 0.22
export const SLIDE_EASE = [0.4, 0, 0.2, 1] as const

/**
 * A tool row's secondary status line (shell elapsed time, `wait` countdown).
 *
 * Appears and disappears by easing its own height rather than mounting at full
 * height, so the transcript above slides instead of stepping. The clip is only
 * needed while the height is mid-animation, but it is harmless at rest: the box
 * settles at its content height, so nothing is ever cut off.
 *
 * `children` are constructed by the caller even while hidden (ordinary JSX
 * evaluation) — they must therefore stay cheap and side-effect free, which the
 * two status lines are.
 *
 * `snap` disables the ease while the transcript is streaming at high
 * frequency (see the `transcriptHot` prop): each animated frame costs a
 * scrollTop re-pin, and during a hot stream those stack across rows. The ease
 * stays for quiet-transcript transitions.
 */
export function StatusRow({ show, snap = false, children }: { show: boolean; snap?: boolean; children: ReactNode }) {
  const reduce = useReducedMotion()
  return (
    <AnimatePresence initial={false}>
      {show && (
        <motion.div
          initial={{ height: 0, opacity: 0 }}
          animate={{ height: 'auto', opacity: 1 }}
          exit={{ height: 0, opacity: 0 }}
          transition={reduce || snap
            ? { duration: 0 }
            : { height: { duration: SLIDE_DURATION, ease: SLIDE_EASE }, opacity: { duration: 0.15 } }}
          style={{ overflow: 'hidden' }}
        >
          {children}
        </motion.div>
      )}
    </AnimatePresence>
  )
}

/** The live shell line's "Ns" figure. Its own component so the 1 Hz clock
 *  repaints this text, not the whole tool row. */
export function ShellElapsedLabel({ anchor }: { anchor: number }) {
  const secs = useSecondClock(now => Math.max(0, Math.floor((now - anchor) / 1000)))
  return <>{fmtDurationParts([[Math.floor(secs / 60), 'minute'], [secs % 60, 'second']], { dropZero: true })}</>
}

/** Remaining time on a sleeping `wait`, ticking in its own leaf.
 *
 *  Ceil so the label reads "1s" for the final fractional second instead of
 *  flashing "0s" while the tool is still asleep, and clamp at zero: the sleep
 *  can outlast its own deadline by up to one poll interval, and a negative
 *  countdown is worse than a parked "0s". Minutes are dropped below 60s but
 *  the seconds place is NEVER dropped above it, so the label steps 2m 1s →
 *  2m 0s → 59s instead of collapsing to a bare "2m" for one tick. Same
 *  reasoning as fmtTurnElapsed's "2m 0s" comment. */
export function WaitRemainingLabel({ deadlineTs }: { deadlineTs: number }) {
  const secs = useSecondClock(now => Math.max(0, Math.ceil((deadlineTs * 1000 - now) / 1000)))
  const label = secs < 60
    ? fmtUnit(secs, 'second', { maximumFractionDigits: 0 })
    : fmtDurationParts([[Math.floor(secs / 60), 'minute'], [secs % 60, 'second']])
  return <>{i18nT('pages.chat.toolCallLine.wait_remaining', { time: label })}</>
}
