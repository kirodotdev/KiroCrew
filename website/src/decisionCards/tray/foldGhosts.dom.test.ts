import { afterEach, describe, expect, it } from 'vitest'
import { FoldGhosts } from './foldGhosts'
import { FOLD_FACE_OUT, foldCoverOpacity, foldOutOpacity } from './foldMotion'
import trayCss from './tray.css?raw'

const plate = { left: 0, top: 0, width: 100, height: 40 }
const size = { w: 100, h: 40 }

/** One small card: its cover, its title and, when given, a button. */
function card(stage: string, title: string, large: boolean, button?: string): HTMLElement {
  const c = document.createElement('div')
  c.setAttribute('data-testid', 'decision-card')
  c.setAttribute('data-stage', stage)
  if (large) c.setAttribute('data-card-large', '')
  const cover = document.createElement('div')
  cover.setAttribute('data-card-cover', '')
  cover.style.boxShadow = '0 0 0 1px gray'
  const b = document.createElement('b')
  b.textContent = title
  c.append(cover, b)
  if (button) {
    const btn = document.createElement('button')
    btn.textContent = button
    c.append(btn)
  }
  return c
}

/** A row of a resting card and a second one: open, answered (still large) or resting. */
function row(open: boolean, stage = open ? 'open' : 'rest'): HTMLElement {
  const face = document.createElement('div')
  face.setAttribute('data-tray-face', '')
  face.append(card('rest', 'Next', false), card(stage, 'Which page?', open, 'Send'))
  return face
}

describe('the face a fold leaves', () => {
  afterEach(() => { document.body.replaceChildren() })

  it('copies a row with a card at its open size twice, its background under the whole face, and lets the whole face go first', () => {
    const host = document.createElement('div'); document.body.append(host)
    const g = new FoldGhosts()
    g.take(host, row(true), size, true)
    const parts = [...host.children].map(e => e.getAttribute('data-tray-face-out'))
    expect(parts).toEqual(['surface', 'ink'])
    const [surface, ink] = [...host.children] as HTMLElement[]
    for (const u of [0, 0.1, 0.2, 0.3, FOLD_FACE_OUT, 0.6, 0.8, 1]) {
      g.draw(plate, u)
      const s = Number(surface.style.opacity), w = Number(ink.style.opacity)
      expect(s).toBeCloseTo(foldCoverOpacity(u), 3)
      expect(w).toBeCloseTo(foldOutOpacity(u), 3)
      // Any of the words still drawn stand over backgrounds that wholly cover what is under the card.
      if (w > 0) expect(s).toBe(1)
    }
    g.draw(plate, 1)
    expect(Number(surface.style.opacity)).toBe(0)
  })

  it('takes the background away a little each frame, to none as the fold ends', () => {
    let last = foldCoverOpacity(0)
    for (let u = 0.02; u <= 1.0001; u += 0.02) { const o = foldCoverOpacity(u); expect(last - o).toBeLessThan(0.05); last = o }
    expect(last).toBeCloseTo(0, 5)
  })

  it('copies an answered card still drawn at its open size twice, as an open one', () => {
    const host = document.createElement('div'); document.body.append(host)
    new FoldGhosts().take(host, row(true, 'done'), size, true)
    expect([...host.children].map(e => e.getAttribute('data-tray-face-out'))).toEqual(['surface', 'ink'])
  })

  it('keeps one copy of a row with no card open, and of the pill', () => {
    for (const [face, big] of [[row(false), true], [row(true), false]] as const) {
      const host = document.createElement('div'); document.body.append(host)
      new FoldGhosts().take(host, face, size, big)
      expect([...host.children].map(e => e.getAttribute('data-tray-face-out'))).toEqual([''])
    }
  })

  it('leaves only the open card\'s own background in the lower copy: no neighbour, no word, no button', () => {
    const style = document.createElement('style'); style.textContent = trayCss; document.head.append(style)
    const host = document.createElement('div'); document.body.append(host)
    new FoldGhosts().take(host, row(true), size, true)
    const [surface, ink] = [...host.children] as HTMLElement[]
    const shown = (root: HTMLElement) => [...root.querySelectorAll<HTMLElement>('*')].filter(e => getComputedStyle(e).visibility !== 'hidden')
    expect(shown(surface)).toEqual([surface.querySelector('[data-card-large] > [data-card-cover]')])
    expect(shown(ink)).toHaveLength(ink.querySelectorAll('*').length)
    // Only the large card's shadow moves to the lower copy: the resting card keeps its ring in the whole face.
    const rings = [...ink.querySelectorAll<HTMLElement>('[data-card-cover]')].map(e => getComputedStyle(e).boxShadow)
    expect(rings[0]).not.toBe('none')
    expect(rings[1]).toBe('none')
    style.remove()
  })
})
