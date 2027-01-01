/**
 * The desktop drawer's width beside a reported fold. The shell's rail track
 * snaps there (App.tsx), so a list already open must take its new width at
 * once: a spring would carry the transcript away from the hinge while it ran.
 * Mount, close and every other width change keep their motion, so the
 * transcript never reflows ahead of the list's clip (GPT review of 84a22bfb6a).
 */
import { describe, it, expect, vi } from 'vitest'
import { render } from '@testing-library/react'

const captured = vi.hoisted(() => ({ transition: null as unknown, gone: null as null | ((now: boolean) => unknown) }))
vi.mock('framer-motion', () => ({
  AnimatePresence: ({ children }: { children: unknown }) => <>{children}</>,
  useReducedMotion: () => false,
  motion: {
    div: ({ children, animate, transition, variants }: { children?: unknown; animate?: { width?: number }; transition?: unknown; variants?: { gone?: (now: boolean) => unknown } }) => {
      if (animate && typeof animate.width === 'number') {
        captured.transition = transition
        captured.gone = variants?.gone ?? null
      }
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

  it('grows from 0 with the spring when it opens beside a fold', () => {
    render(<OverlayDrawer open width={239.5} widthInstant><div /></OverlayDrawer>)
    expect(captured.transition).toEqual(SPRING)
  })

  it('closes with the spring beside a fold, not the snap', () => {
    const { rerender } = render(<OverlayDrawer open width={401.5} widthInstant><div /></OverlayDrawer>)
    rerender(<OverlayDrawer open width={239.5} widthInstant><div /></OverlayDrawer>)
    expect(captured.gone?.(false)).toEqual({ width: 0, transition: SPRING })
    // A form switch still leaves at once.
    expect(captured.gone?.(true)).toEqual({ width: 0, transition: { duration: 0 } })
  })

  it('a drag still takes the width at once, as before', () => {
    render(<OverlayDrawer open width={300} dragging><div /></OverlayDrawer>)
    expect(captured.transition).toEqual({ duration: 0 })
  })
})
