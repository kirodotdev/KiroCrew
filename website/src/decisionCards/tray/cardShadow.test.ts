import { describe, expect, it } from 'vitest'
import { correctShadows, drawCard, parseShadows, shadowReach, shadowShare, type CardDraw, type CardFrame } from './cardFrame'
import type { CardParts } from './trayMotion'

// The open card's cover: a 1px ring and a drop shadow 14px down with a 36px blur (`TrayCard`).
const OPEN = parseShadows('rgb(0 0 0 / 0.1) 0px 0px 0px 1px, rgba(0, 0, 0, 0.18) 0px 14px 36px 0px')!

describe('a card the row\u2019s end cuts shows no hard edge of its shadow', () => {
  it('reads how far the drop shadow reaches', () => {
    expect(shadowReach(OPEN)).toEqual({ up: 22, down: 50, blur: 36 })
    expect(shadowReach(null)).toEqual({ up: 0, down: 0, blur: 0 })
  })

  it('draws no drop shadow while the cut is wider than its blur, all of it once uncut', () => {
    expect(shadowShare(0, 36)).toBe(1)
    expect(shadowShare(0.4, 36)).toBe(1)
    expect(shadowShare(18, 36)).toBeCloseTo(0.5, 9)
    expect(shadowShare(36, 36)).toBe(0)
    expect(shadowShare(120, 36)).toBe(0)
  })

  it('shrinks only the drop shadow; the ring keeps its width', () => {
    expect(correctShadows(OPEN, 1, 1, 0)).toBe('rgb(0 0 0 / 0.1) 0.00px 0.00px 0.00px 1.00px, rgba(0, 0, 0, 0.18) 0.00px 0.00px 0.00px 0.00px')
    expect(correctShadows(OPEN, 1, 1)).toBe('rgb(0 0 0 / 0.1) 0.00px 0.00px 0.00px 1.00px, rgba(0, 0, 0, 0.18) 0.00px 14.00px 36.00px 0.00px')
  })

  it('trims above and below as far as the shadow reaches, and draws the shadow by how much is cut', () => {
    const card = document.createElement('div'), cover = document.createElement('div')
    card.appendChild(cover)
    const p = { card, cover } as unknown as CardParts
    const f: CardFrame = { pl: 0, pt: 0, bottom: 300, left: 0, W: 400, H: 300, radius: 14, shadows: OPEN, title: null, later: false, color: '', dpr: 1 }
    const d = (cutR: number): CardDraw => ({ l: 0, w: 400, h: 300, pl: 0, cutL: 0, cutR, v: 1, s: 1, content: 1, face: 0, opening: true, w0: 164, W: 400 })
    drawCard(p, f, d(18), null)
    expect(card.style.clipPath).toBe('inset(-22.00px 18.00px -50.00px 0.00px)')
    expect(cover.style.boxShadow).toContain('7.00px 18.00px')
    drawCard(p, f, d(80), null)
    expect(cover.style.boxShadow).toContain('0.00px 0.00px 0.00px 0.00px')
    drawCard(p, f, d(0), null)
    expect(card.style.clipPath).toBe('')
    expect(cover.style.boxShadow).toBe('')
  })

  it('draws the bin\u2019s red line where the card is drawn, only while it shows', () => {
    const card = document.createElement('div'), asked = document.createElement('div')
    const p = { card, asked } as unknown as CardParts
    const f: CardFrame = { pl: 0, pt: 0, bottom: 300, left: 0, W: 400, H: 300, radius: 14, shadows: OPEN, title: null, later: false, color: '', dpr: 1 }
    const d = (w: number, h: number): CardDraw => ({ l: 0, w, h, pl: 0, cutL: 0, cutR: 0, v: 1, s: 1, content: 1, face: 0, opening: false, w0: 164, W: 400 })
    drawCard(p, f, d(250, 200), null)
    expect([asked.style.top, asked.style.right]).toEqual(['', ''])
    asked.dataset.lit = '1'
    drawCard(p, f, d(250, 200), null)
    expect([asked.style.top, asked.style.right]).toEqual(['100px', '150px'])
    drawCard(p, f, d(400, 300), null)
    expect([asked.style.top, asked.style.right]).toEqual(['', ''])
  })
})
