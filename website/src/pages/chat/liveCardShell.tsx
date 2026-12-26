import type { ReactNode } from 'react'
import { motion, useReducedMotion } from 'framer-motion'

/**
 * The shell the chat's live cards share: the agent's browser (`BrowserLiveCard`) and
 * the window Computer Use drives (`ComputerUseLiveCard`). The row at the message
 * column's width, the card's frame, its spring, and the header's live badge live here
 * once, so the two cards sit in the transcript the same way and cannot drift apart.
 */

/** The card's row in the transcript: the width of the message column. */
export function LiveCardRow({ children }: { children: ReactNode }) {
  return (
    <div className="px-4 mx-auto w-full py-1" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      {children}
    </div>
  )
}

/** The card's frame. `held` is the accent ring of a card the person drives. `clip`
 *  clips like `hidden` without making the card a scroll container, so a sticky header
 *  inside it sticks in the chat's scroller; under `hidden` it would stick in the card. */
export function liveCardClass(held = false, overflow: 'hidden' | 'clip' = 'hidden'): string {
  return `relative ${overflow === 'clip' ? 'overflow-clip' : 'overflow-hidden'} rounded-xl border bg-card text-text ${
    held
      ? 'border-accent ring-2 ring-accent/40 shadow-[0_0_28px_var(--accent-glow)]'
      : 'border-border shadow-sm'
  }`
}

/** The card's layout spring; none under reduced motion, which keeps the continuity. */
export function liveCardTransition(reduce: boolean | null) {
  return reduce ? { duration: 0 } : { type: 'spring' as const, stiffness: 420, damping: 38 }
}

/** The header's live badge: a pulsing dot and its label. The dot holds still under
 *  reduced motion, and the badge shows only while the picture is live. */
export function LiveBadge({ label, testId }: { label: string; testId?: string }) {
  const reduce = useReducedMotion()
  return (
    <span className="flex items-center gap-1.5 text-[12px] font-semibold text-ok whitespace-nowrap" role="status" data-testid={testId}>
      <motion.span
        aria-hidden="true"
        className="inline-block size-2 rounded-full bg-ok"
        animate={reduce ? undefined : { opacity: [1, 0.35, 1] }}
        transition={reduce ? undefined : { duration: 1.6, repeat: Infinity, ease: 'easeInOut' }}
      />
      {label}
    </span>
  )
}
