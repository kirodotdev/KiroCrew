import { describe, expect, it } from 'vitest'
import { cubicBezier } from 'framer-motion'
import { EASE_GROW, SMALL_H, WITHDRAW_MS } from './constants'
import { LAST_WITHDRAW } from './dockReserve'
import { withdrawFrame, withdrawLastFrame, type CardParts } from './trayMotion'

const easeGrow = cubicBezier(...EASE_GROW)

/** A card *h* tall (an open one stands over the page above the row) with its parts. */
function parts(h: number): CardParts {
  const el = (tag = 'div') => document.createElement(tag)
  const tray = el(), strip = el(), slot = el(), card = el('article'), small = el(), large = el(), rider = el(), title = el()
  Object.defineProperty(card, 'offsetHeight', { get: () => h })
  card.append(el(), rider, el())
  return { tray, strip, slot, card, small, large, rider, title }
}

/** Its text as drawn (the content layer in its frame in the tray) and its frame's own opacity. */
const drawn = (p: CardParts) => {
  const v = (s: string) => (s === '' ? 1 : parseFloat(s))
  const frame = v(p.card.style.opacity) * v(p.tray.style.opacity)
  return { text: v(p.card.style.getPropertyValue('--dc-leave-text')) * frame, frame }
}

describe('a card leaving from over the page above the row', () => {
  it.each([['the last card', true], ['a card of several', false]] as const)('%s never draws its text see-through over the page', (_n, last) => {
    const p = parts(206), bad: string[] = []
    for (let T = 0; T <= WITHDRAW_MS + 17; T += 1000 / 60) {
      const u = Math.min(1, T / WITHDRAW_MS), e = easeGrow(u)
      if (last) withdrawLastFrame(p, 335, 10, e, LAST_WITHDRAW.ease(u))
      else withdrawFrame(p, 335, 10, e)
      const d = drawn(p)
      // Its text shows only over its frame still whole; once the frame turns see-through its text has gone.
      if (d.text > 0.05 && d.frame < 0.95) bad.push(`t${Math.round(T)} text ${d.text.toFixed(2)} frame ${d.frame.toFixed(2)}`)
    }
    expect(bad).toEqual([])
    expect(drawn(p).frame).toBeLessThan(0.01)
  })

  it('a small card in the row fades whole, as before', () => {
    const p = parts(SMALL_H)
    withdrawFrame(p, 164, 10, 0.5)
    expect(p.card.style.getPropertyValue('--dc-leave-text')).toBe('')
    expect(parseFloat(p.card.style.opacity)).toBeCloseTo(0.5, 2)
  })
})
