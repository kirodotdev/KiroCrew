import { useEffect, useRef, type ReactNode } from 'react'

/**
 * Wraps a notice that appears after a press on a screen that scrolls inside a
 * fixed panel (the Kiro prerequisite gate, Harness setup), and brings it whole
 * into view each time `when` turns to a new truthy value.
 *
 * The panel's scroll region ends in a 32px fade (`gate-scroll-cue-bottom`) above
 * the footer, so `block: 'nearest'` alone stops the notice's lower edge under
 * that fade. `scroll-mb-12` (48px) makes the scroll stop with clear space below
 * the notice, past the fade. The jump is instant (no smooth scroll), so it adds
 * no motion for a person who asked for reduced motion.
 */
export default function RevealOnShow({ when, children }: { when: unknown; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (when) ref.current?.scrollIntoView({ block: 'nearest' })
  }, [when])
  return <div ref={ref} className="scroll-mb-12">{children}</div>
}
