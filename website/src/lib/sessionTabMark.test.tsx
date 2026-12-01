/**
 * A tab's status mark: the shared attention glyph for an owed action, the dot
 * for everything else. These pin which status becomes which, so a later change
 * that drops the glyph for `permission`/`question` (back to a colour-only dot,
 * the bug this fixes) fails here.
 */
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { sessionTabStatusMark, tabAttentionKind } from './sessionTabMark'

describe('tabAttentionKind', () => {
  it('maps owed-action statuses to attention kinds and leaves the rest', () => {
    expect(tabAttentionKind('permission')).toBe('approval')
    expect(tabAttentionKind('question')).toBe('question')
    expect(tabAttentionKind('running')).toBeNull()
    expect(tabAttentionKind('unread')).toBeNull()
    expect(tabAttentionKind('idle')).toBeNull()
  })
})

describe('sessionTabStatusMark', () => {
  it('draws the warn shield glyph for an owed approval, not a dot', () => {
    const { container } = render(<>{sessionTabStatusMark('permission')}</>)
    const svg = container.querySelector('svg')
    expect(svg).toBeTruthy()
    expect(svg!.getAttribute('aria-hidden')).toBe('true')
    expect(svg!.getAttribute('style')).toContain('var(--warn)')
    expect(container.querySelector('span.rounded-full')).toBeNull()
  })

  it('draws the info question glyph for an unanswered question, not a dot', () => {
    const { container } = render(<>{sessionTabStatusMark('question')}</>)
    const svg = container.querySelector('svg')
    expect(svg).toBeTruthy()
    expect(svg!.getAttribute('style')).toContain('var(--info)')
    expect(container.querySelector('span.rounded-full')).toBeNull()
  })

  it('keeps the pulse contract on the glyph: an owed approval pulses, a question does not', () => {
    // Both follow tabStatusPulses, as the dot did on main: the glyph changes
    // the mark's shape, not whether the tab pulses.
    const approval = render(<>{sessionTabStatusMark('permission')}</>).container
    const approvalWrap = approval.querySelector('svg')!.parentElement!
    expect(approvalWrap.className).toContain('animate-pulse')
    expect(approvalWrap.getAttribute('aria-hidden')).toBe('true')
    const question = render(<>{sessionTabStatusMark('question')}</>).container
    expect(question.querySelector('svg')!.parentElement!.className).not.toContain('animate-pulse')
  })

  it('keeps a pulsing accent dot for a running tab', () => {
    const { container } = render(<>{sessionTabStatusMark('running')}</>)
    expect(container.querySelector('svg')).toBeNull()
    const dot = container.querySelector('span.rounded-full')
    expect(dot).toBeTruthy()
    expect(dot!.className).toContain('animate-pulse')
    expect(dot!.getAttribute('style')).toContain('var(--accent)')
  })

  it('keeps a steady dot for unread and idle', () => {
    for (const status of ['unread', 'idle'] as const) {
      const { container } = render(<>{sessionTabStatusMark(status)}</>)
      const dot = container.querySelector('span.rounded-full')
      expect(dot).toBeTruthy()
      expect(dot!.className).not.toContain('animate-pulse')
    }
  })
})
