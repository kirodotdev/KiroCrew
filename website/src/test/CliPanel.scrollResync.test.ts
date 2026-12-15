import { describe, it, expect, vi } from 'vitest'
import type { Terminal } from '@xterm/xterm'
import { resyncViewportScroll } from '../components/CliPanel'

function fakeTerm(scrollTop: number, viewportY: number) {
  const el = document.createElement('div')
  const vp = document.createElement('div')
  vp.className = 'xterm-viewport'
  Object.defineProperty(vp, "scrollTop", { value: scrollTop, writable: true })
  el.appendChild(vp)
  const calls: string[] = []
  const term = {
    element: el,
    buffer: { active: { viewportY } },
    scrollToTop: vi.fn(() => calls.push('top')),
    scrollToLine: vi.fn((n: number) => calls.push(`line${n}`)),
  }
  return { term: term as unknown as Terminal, calls, vp }
}

describe('resyncViewportScroll', () => {
  it('re-applies the line when the DOM was reset to the top but xterm sits at line 400', () => {
    const { term, calls } = fakeTerm(0, 400)
    resyncViewportScroll(term)
    expect(calls).toEqual(['top', 'line400'])
  })
  it('does nothing when the viewport scrollTop already matches (not reset)', () => {
    const { term, calls } = fakeTerm(5000, 400)
    resyncViewportScroll(term)
    expect(calls).toEqual([])
  })
  it('does nothing at line 0', () => {
    const { term, calls } = fakeTerm(0, 0)
    resyncViewportScroll(term)
    expect(calls).toEqual([])
  })
})
