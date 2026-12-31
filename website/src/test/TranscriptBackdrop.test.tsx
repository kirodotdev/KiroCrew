// A new chat's welcome screen carries the transcript scroller's themed box
// (TranscriptBackdrop), so a theme pack's `.chat-container` art paints the
// empty chat in the same place it paints the transcript.
//
// Box geometry cannot be measured in jsdom (no layout engine), so the tokens
// that place a background are pinned where they are written, against the
// scroller's own (the scrollShell recipe suite's technique).

import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { render } from '@testing-library/react'
import TranscriptBackdrop, { WELCOME_BACKDROP_CLASS } from '../pages/chat/TranscriptBackdrop'
import { scopeOverridesCss } from '../hooks/themeCss'

const read = (f: string) => readFileSync(resolve(__dirname, f), 'utf8')
const VIEW = read('../pages/chat/page/ChatTranscriptView.tsx')
const SHELL = read('../pages/chat/TranscriptScrollShell.tsx')
const BACKDROP = read('../pages/chat/TranscriptBackdrop.tsx')
const DOCK_METRICS = read('../pages/chat/composerDockMetrics.ts')

describe('TranscriptBackdrop', () => {
  it('carries the stable theming hook plus the welcome-only class', () => {
    const { getByTestId } = render(<TranscriptBackdrop paddingBottom={120} />)
    const el = getByTestId('transcript-backdrop')
    expect(el.classList.contains('chat-container')).toBe(true)
    expect(el.classList.contains(WELCOME_BACKDROP_CLASS)).toBe(true)
  })

  it('is decoration: hidden from assistive tech, not focusable, not a hit target', () => {
    const { getByTestId } = render(<TranscriptBackdrop paddingBottom={0} />)
    const el = getByTestId('transcript-backdrop')
    expect(el.getAttribute('aria-hidden')).toBe('true')
    expect(el.hasAttribute('tabindex')).toBe(false)
    expect(el.style.pointerEvents).toBe('none')
    expect(el.childElementCount).toBe(0)
  })

  it('fills the chat viewport with the dock clearance the host passes', () => {
    const { getByTestId } = render(<TranscriptBackdrop paddingBottom={137} />)
    const el = getByTestId('transcript-backdrop')
    expect(el.style.position).toBe('absolute')
    expect(parseFloat(el.style.inset)).toBe(0)
    expect(el.style.paddingBottom).toBe('137px')
  })

  it('shares the scroller tokens that move where a background lands', () => {
    // A centred background on the scroller is offset by half the reserved
    // gutter; a backdrop without the same gutter and overflow axes would put
    // the art 3px off and jump when the first message lands.
    for (const token of ["overflowY: 'auto'", "overflowX: 'hidden'", "scrollbarGutter: 'stable'"]) {
      expect(SHELL).toContain(token)
      expect(BACKDROP).toContain(token)
    }
  })

  it('mounts under the welcome hero with the scroller clearance, before the hero in tree order', () => {
    const backdrop = VIEW.indexOf('<TranscriptBackdrop paddingBottom={dockH + DOCK_CLEARANCE_PX} />')
    const hero = VIEW.indexOf('key="welcome-hero"')
    expect(backdrop).toBeGreaterThan(0)
    expect(hero).toBeGreaterThan(backdrop)
    expect(VIEW.slice(VIEW.lastIndexOf('isWelcomeState ? (', backdrop), backdrop)).not.toContain('</motion.div>')
  })

  it('is reachable by a pack rule, alone or chained with the welcome class', () => {
    const css = [
      '[data-theme="custom-x-dark"] .chat-container { background: red; }',
      `[data-theme="custom-x-dark"] .chat-container.${WELCOME_BACKDROP_CLASS} { background: blue; }`,
    ].join('\n')
    const scoped = scopeOverridesCss(css)
    expect(scoped.dropped).toBe(0)
    expect(scoped.kept).toBe(2)
    expect(scoped.css).toContain('background: red')
    expect(scoped.css).toContain('background: blue')
  })

  it('insets the dock by the backdrop gutter while no transcript exists', () => {
    // The art is laid out against the gutter-reserving box; a dock measured
    // with no scroller sat half a gutter off it until the first message.
    const { getByTestId } = render(<TranscriptBackdrop paddingBottom={0} />)
    expect(getByTestId('transcript-backdrop').hasAttribute('data-transcript-backdrop')).toBe(true)
    expect(DOCK_METRICS).toContain('const sc = scrollerRef.current ?? transcriptBackdropOf(el)')
  })
})
