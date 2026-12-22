/**
 * The desktop drawer's width beside a reported fold. The shell's rail track
 * snaps there (App.tsx), so a list already open must take its new width at
 * once: a spring would carry the transcript away from the hinge while it ran.
 * Mount and every other width change keep their motion.
 */
import { describe, it, expect, vi } from 'vitest'
import { render } from '@testing-library/react'

const captured = vi.hoisted(() => ({ transition: null as unknown }))
vi.mock('framer-motion', () => ({
  AnimatePresence: ({ children }: { children: unknown }) => <>{children}</>,
  useReducedMotion: () => false,
  motion: {
    div: ({ children, animate, transition }: { children?: unknown; animate?: { width?: number }; transition?: unknown }) => {
      if (animate && typeof animate.width === 'number') captured.transition = transition
      return <div>{children}</div>
    },
  },
}))
vi.mock('../hooks/paneVisibility', () => ({ coversPaneProps: () => ({}) }))
vi.mock('../lib/layoutFormTransition', () => ({ layoutMorphActive: () => false }))

import OverlayDrawer from '../components/OverlayDrawer'

const SPRING = { type: 'spring', bounce: 0, duration: 0.35 }

describe('OverlayDrawer width beside a fold', () => {
  it('takes a new width at once while the fold owns it', () => {
    const { rerender } = render(<OverlayDrawer open width={401.5} widthInstant><div /></OverlayDrawer>)
    rerender(<OverlayDrawer open width={239.5} widthInstant><div /></OverlayDrawer>)
    expect(captured.transition).toEqual({ duration: 0 })
  })

  it('keeps the spring for a width change with no fold', () => {
    const { rerender } = render(<OverlayDrawer open width={401.5}><div /></OverlayDrawer>)
    rerender(<OverlayDrawer open width={239.5}><div /></OverlayDrawer>)
    expect(captured.transition).toEqual(SPRING)
  })

  it('a drag still takes the width at once, as before', () => {
    render(<OverlayDrawer open width={300} dragging><div /></OverlayDrawer>)
    expect(captured.transition).toEqual({ duration: 0 })
  })
})
