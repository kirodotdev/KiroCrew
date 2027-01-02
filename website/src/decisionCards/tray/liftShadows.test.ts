import { afterEach, describe, expect, it, vi } from 'vitest'
import { drawRowMask } from './rowFade'

afterEach(() => { vi.restoreAllMocks(); document.body.replaceChildren() })

const OPEN = 'absolute inset-0 bg-card rounded-[14px] shadow-[0_0_0_1px_var(--border),0_14px_36px_rgba(0,0,0,.18)]'
const rect = (l: number, t: number, w: number, h: number) => ({ left: l, right: l + w, top: t, bottom: t + h, width: w, height: h, x: l, y: t, toJSON: () => ({}) }) as DOMRect

/** A row in its mask box (drawn at 100, 0, 800 by 700) and the box's parent, with cards whose cover and Bot are drawn at the rects given. */
function row(cards: { style: Partial<CSSStyleDeclaration>; cover: DOMRect; rider: DOMRect; shadow?: string }[]) {
  const wrap = document.createElement('div'), box = document.createElement('div'), strip = document.createElement('div')
  wrap.dataset.rowWrap = ''
  box.style.paddingTop = '464px'
  box.style.setProperty('--mask-side', '48px')
  box.appendChild(strip); wrap.appendChild(box); document.body.appendChild(wrap)
  const at = new Map<Element, DOMRect>([[box, rect(100, 0, 800, 700)]])
  const made = cards.map(c => {
    const card = document.createElement('article'), cover = document.createElement('div'), rider = document.createElement('div')
    card.dataset.testid = 'decision-card'; cover.dataset.cardCover = ''; rider.dataset.testid = 'decision-card-rider'
    cover.className = OPEN
    if (c.shadow) cover.style.boxShadow = c.shadow
    Object.assign(card.style, c.style)
    card.append(cover, rider); strip.appendChild(card)
    at.set(cover, c.cover); at.set(rider, c.rider); at.set(card, c.cover)
    return { card, cover, rider }
  })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) { return at.get(this) ?? rect(0, 0, 0, 0) })
  return { wrap, box, strip, made }
}

const layerOf = (wrap: HTMLElement) => wrap.querySelector<HTMLElement>(':scope > [data-lift-shadows]')
const lifted = (left: string, z: string): Partial<CSSStyleDeclaration> => ({ position: 'absolute', left, top: '100px', width: '300px', height: '400px', zIndex: z, transform: 'translateX(4.00px)' })

describe('drawLiftShadows', () => {
  it('draws a lifted card\'s ring and shadow once, outside the row\'s mask, and cuts them from its cover', () => {
    const shadow = 'rgb(0, 0, 0) 0px 0px 0px 1px, rgba(0, 0, 0, 0.18) 0px 14px 36px 0px'
    const { wrap, box, strip, made } = row([{ style: lifted('200px', '3'), cover: rect(300, 100, 300, 400), rider: rect(312, 87, 30, 30), shadow }])
    drawRowMask(box, strip)
    const layer = layerOf(wrap)
    expect(layer).not.toBeNull()
    expect(box.contains(layer)).toBe(false)
    expect(layer?.getAttribute('aria-hidden')).toBe('true')
    expect(layer?.style.pointerEvents).toBe('none')
    // Laid over the mask box: its top-left corner is the box's.
    expect([layer?.style.left, layer?.style.top]).toEqual(['-48px', '-464px'])
    const copies = layer?.querySelectorAll<HTMLElement>('[class*="rounded-"]') ?? []
    expect(copies).toHaveLength(1)
    const copy = copies[0], card = copy.parentElement as HTMLElement
    expect(copy.style.boxShadow).toBe(shadow)
    expect(copy.style.background).toContain('none')
    expect([card.style.left, card.style.width, card.style.transform]).toEqual(['200px', '300px', 'translateX(4.00px)'])
    // The cover's own shadow is cut away: one is drawn. Its ring stays under the copy's, so no line of the page shows between them.
    expect(made[0].cover.style.clipPath).toBe('inset(-1px round 15px)')
    // Its Bot stands over its shadow.
    expect((copy.closest('[data-lift-shadows] > div') as HTMLElement).style.getPropertyValue('mask-image')).toMatch(/^linear-gradient\(black, black\), radial-gradient\(/)
    // What it writes lays out only itself, and a frame that changed nothing writes nothing.
    expect(layer?.style.contain).toBe('strict')
    const seen = new MutationObserver(() => {})
    seen.observe(wrap, { attributes: true, subtree: true, childList: true })
    drawRowMask(box, strip)
    expect(seen.takeRecords()).toEqual([])
    seen.disconnect()
  })

  it('draws a switch\'s two cards each with its own shadow, the lower first and cut where the card above it stands', () => {
    const { wrap, box, strip } = row([
      { style: lifted('400px', '3'), cover: rect(500, 100, 300, 400), rider: rect(512, 87, 30, 30) },
      { style: lifted('80px', '2'), cover: rect(180, 150, 310, 350), rider: rect(192, 137, 30, 30) },
    ])
    drawRowMask(box, strip)
    const clips = [...(layerOf(wrap)?.children ?? [])] as HTMLElement[]
    expect(clips).toHaveLength(2)
    const cardOf = (c: HTMLElement) => (c.firstElementChild?.firstElementChild as HTMLElement).style.left
    expect(clips.map(cardOf)).toEqual(['80px', '400px'])
    const layersIn = (c: HTMLElement) => c.style.getPropertyValue('mask-image').split(/, (?=linear|radial)/).length
    // The lower: all of it, less its Bot, the card above (two bands and four corners) and that card's Bot.
    expect(layersIn(clips[0])).toBe(1 + 1 + 6 + 1)
    // The upper: all of it, less its own Bot.
    expect(layersIn(clips[1])).toBe(2)
  })

  it('takes the shadows and the covers\' cuts away when the cards set down, and the layer with them', () => {
    const { wrap, box, strip, made } = row([{ style: lifted('200px', '3'), cover: rect(300, 100, 300, 400), rider: rect(312, 87, 30, 30) }])
    drawRowMask(box, strip)
    expect(layerOf(wrap)).not.toBeNull()
    made[0].card.style.position = ''
    made[0].card.style.zIndex = ''
    drawRowMask(box, strip)
    expect(layerOf(wrap)).toBeNull()
    expect(made[0].cover.style.clipPath).toBe('')
  })
})
