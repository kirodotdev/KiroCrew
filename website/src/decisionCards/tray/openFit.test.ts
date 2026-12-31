import { describe, expect, it, onTestFinished } from 'vitest'
import { GAP, OPEN_ANSWERS_H, OPEN_MAX_H, OPEN_TOP_ROOM, OPEN_W, PEEK_SCALE, RIDER, TRAY_PAD, TRAY_SIDE } from './constants'
import { openGeometry, phoneCentre, phoneRow, pinOffset, readPage, refusedBox, type PageRead } from './openFit'

// Every size the open card derives from the tray's area, one row per page change. The page
// here is a 1280 px window whose area is 920 px wide at x 360; the numbers follow the tray's
// constants rather than repeating them.
const pads = TRAY_PAD.left + TRAY_PAD.right
const page = (over: Partial<PageRead> = {}): PageRead => ({
  areaLeft: 360, areaRight: 1280, areaInner: 920 - 2 * TRAY_SIDE, trayLeft: 500, trayWidth: 640, trayBottom: 790, pin: 0,
  mainTop: 0, viewH: 800, faceH: 400, narrow: false, viewW: 1280, ...over,
})

describe('the open card\'s geometry, derived from the tray\'s area', () => {
  it.each([
    ['wide page, a card opens now: the open width', page(), null, { W: OPEN_W }],
    ['wide page, the card stays open: its width and its content\'s height', page(), { W: OPEN_W, narrow: false }, { W: OPEN_W, H: 400 }],
    ['600 to 520 px, the card stays open: no wider than the tray can hold', page({ areaInner: 400, trayWidth: 400 }), { W: OPEN_W, narrow: false }, { W: 400 - pads }],
    ['across the phone breakpoint: the width a card that opens now gets', page({ areaInner: 488, trayWidth: 488, narrow: true }), { W: OPEN_W, narrow: false }, { W: openGeometry(page({ areaInner: 488, trayWidth: 488, narrow: true }), null).W }],
    ['back from a phone: the width a card that opens now gets', page(), { W: 326, narrow: true }, { W: openGeometry(page(), null).W }],
    ['short window: the room above the row and the height shrink to it', page({ viewH: 400, trayBottom: 390 }), { W: OPEN_W, narrow: false }, { H: Math.min(400, openGeometry(page({ viewH: 400, trayBottom: 390 }), null).room) }],
  ])('%s', (_name, p, opened, want) => {
    expect(openGeometry(p, opened)).toMatchObject(want)
  })

  it('a short window gives a room no taller than the window allows', () => {
    const short = openGeometry(page({ viewH: 400, trayBottom: 390 }), null), tall = openGeometry(page(), null)
    expect(short.room).toBeLessThan(tall.room)
    expect(short.H).toBe(short.room)
  })

  it.each([
    ['a tall window', page({ mainTop: 42, viewH: 1200, trayBottom: 1190, faceH: 2000 })],
    ['the keyboard is up', page({ mainTop: 42, viewH: 420, trayBottom: 410, faceH: 2000 })],
  ])('a card with more than it has room for is as tall as the room, and scrolls: %s', (_name, p) => {
    const g = openGeometry(p, { W: OPEN_W, narrow: false })
    expect(g.H).toBe(g.room)
    expect(g.room).toBeLessThanOrEqual(OPEN_MAX_H)
  })

  // A phone's window, its browser's bars taken off, and the tray's place in it; the card holds more than fits.
  const phoneOf = (viewW: number, viewH: number) => page({ areaLeft: 0, areaRight: viewW, areaInner: viewW - 2 * TRAY_SIDE, trayLeft: TRAY_SIDE, trayWidth: viewW - 2 * TRAY_SIDE, narrow: true, viewW, viewH, trayBottom: viewH - 40, mainTop: 0, titleBottom: 42, faceH: 2000 })
  it.each([
    ['a low phone: as before, the page stays in sight', 359, 460, 336],
    ['a phone with large text: as before', 466, 597, 597 * 0.62],
    ['the last low window', 390, 640, 640 * 0.62],
    ['390x844 without its browser\'s bars', 390, 664, 664 * 0.6545],
    ['between', 430, 740, 740 * 0.76375],
    ['360x800', 360, 800, 680],
    ['430x932', 430, 932, 680],
  ])('its height follows the window\'s: %s', (_name, w, h, want) => {
    const p = phoneOf(w, h), g = openGeometry(p, null)
    const under = p.trayBottom - TRAY_PAD.bottom - 42 - OPEN_TOP_ROOM + RIDER.openTop
    expect(g.H).toBeCloseTo(Math.min(want, under), 6)
  })

  it('no height of the window makes the card jump', () => {
    const at = (h: number) => openGeometry(phoneOf(390, h), null).H
    for (let h = 400; h < 900; h++) {
      const grew = at(h + 1) - at(h)
      expect(grew).toBeGreaterThanOrEqual(0)
      expect(grew).toBeLessThan(2.5)
    }
  })

  it('stays under a pinned prompt opened out over the page', () => {
    const p = page({ mainTop: 42, viewH: 600, trayBottom: 580, faceH: 2000, titleBottom: 320 })
    expect(p.trayBottom - TRAY_PAD.bottom - openGeometry(p, null).H).toBeGreaterThanOrEqual(320)
  })

  it('stays under the line about another card\'s refused answer, in a short window too', () => {
    const line = document.body.appendChild(document.createElement('div'))
    onTestFinished(() => { line.remove() })
    line.dataset.refusedNotice = ''
    line.getBoundingClientRect = () => new DOMRect(0, 52, 320, 83)
    const short = (notice?: HTMLElement) => ({ ...readPage(document.body, false, null, notice), mainTop: 42, viewH: 390, trayBottom: 376, faceH: 2000 })
    const g = openGeometry(short(line), null)
    expect(376 - TRAY_PAD.bottom - g.H + RIDER.openTop).toBeGreaterThanOrEqual(135)
    expect(g.room).toBe(g.H)
    // Only the tray's own line counts, whatever an element on the page calls itself.
    expect(readPage(document.body, false)).toMatchObject({ titleBottom: null, noticeBottom: undefined })
    expect(openGeometry(short(), null).H).toBe(OPEN_ANSWERS_H)
  })

  it.each([390, 430, 479, 480, 560, 640])('a window %i px high: under that line at its tallest an open card keeps the room a long question and its answers need', viewH => {
    const box = refusedBox(viewH)
    expect(openGeometry(page({ mainTop: 42, viewH, trayBottom: viewH - 26, faceH: 2000, noticeBottom: box.top + box.maxHeight }), null).H).toBeGreaterThanOrEqual(260)
  })

  it('a phone on its side: a card has the height its answers need, over the page\'s title, and no more than the window has', () => {
    const side = page({ mainTop: 42, titleBottom: 90, viewH: 390, trayBottom: 376, faceH: 2000 })
    expect(openGeometry(side, null).H).toBe(OPEN_ANSWERS_H)
    // With the keyboard up less is left: the Bot's face stays on the screen.
    const typed = { ...side, trayBottom: 290 }
    expect(typed.trayBottom - TRAY_PAD.bottom - openGeometry(typed, null).H + RIDER.openTop).toBe(OPEN_TOP_ROOM)
  })

  it('withdraw a neighbour while a card is open: the tray may stay pinned anywhere inside the area', () => {
    // The tray, 640 wide at x 500 with no pin, may move left to the area's inner edge and right
    // until its right side meets the area's inner edge.
    const g = openGeometry(page(), { W: OPEN_W, narrow: false })
    expect(g.pinLo).toBe(360 + TRAY_SIDE - 500)
    expect(g.pinHi).toBe(1280 - TRAY_SIDE - 640 - 500)
    // The open card's place held: the tray shifts 87 px as a neighbour and its gap go.
    expect(pinOffset(87, g)).toBe(87)
    expect(pinOffset(-400, g)).toBe(g.pinLo)
    expect(pinOffset(400, g)).toBe(g.pinHi)
  })

  it('an area too narrow to hold the tray off centre: the pin is 0', () => {
    expect(pinOffset(40, openGeometry(page({ areaLeft: 484, areaRight: 1156 }), null))).toBe(0)
  })

  it('the tray is full only when it is as wide as the area allows', () => {
    expect(openGeometry(page(), null).full).toBe(false)
    expect(openGeometry(page({ trayWidth: 920 - 2 * TRAY_SIDE }), null).full).toBe(true)
  })

  describe('on a phone, every size a share of the screen', () => {
    const phone = (w: number) => page({ areaLeft: 0, areaRight: w, areaInner: w - 2 * TRAY_SIDE, trayLeft: TRAY_SIDE, trayWidth: w - 2 * TRAY_SIDE, narrow: true, viewW: w })

    it.each([[360, 309.6, 11, 14.2], [390, 335.4, 11, 16.3], [430, 369.8, 13, 17.1]])('at %i px: card %f, gap %i, edge %f', (w, card, gap, peek) => {
      const r = phoneRow(w)
      expect(r.card).toBeCloseTo(card, 1)
      expect(r.gap).toBe(gap)
      expect(r.peek).toBeCloseTo(peek, 1)
      // Both sides: edge + gap + card + gap + edge is the whole screen.
      expect(2 * r.peek + 2 * r.gap + r.card).toBeCloseTo(w, 6)
      const g = openGeometry(phone(w), null)
      expect(g.W).toBeCloseTo(card, 1)
      expect(g.phoneLeft + g.W / 2).toBeCloseTo(w / 2, 6)
    })

    it('a neighbour drawn at 0.94 about its bottom centre shows the edge and stands one gap off', () => {
      const r = phoneRow(390), left = (390 - r.card) / 2
      const right = left + r.card + r.gap + r.card * PEEK_SCALE
      expect(390 - (left + r.card + r.gap)).toBeCloseTo(r.peek, 6)
      expect(right).toBeGreaterThan(390)
    })

    it.each([[390, 1], [668, 1], [844, 1], [960, 2]])('at %i px the open card is never wider than a computer\'s, and %i card(s) on each side may show', (w, reach) => {
      const r = phoneRow(w)
      expect(r.card).toBeLessThanOrEqual(OPEN_W)
      expect(r.reach).toBe(reach)
      if (w > 489) expect([r.card, r.gap]).toEqual([OPEN_W, GAP])
    })

    /** Each card's left and right edge with card *i* of *n* open. */
    const edges = (w: number, i: number, n: number) => {
      const { card: W, gap } = phoneRow(w), c = phoneCentre(w, W, i, n), s = W * PEEK_SCALE
      return Array.from({ length: n }, (_, j) => {
        if (j === i) return [c - W / 2, c + W / 2]
        const near = j < i ? c - W / 2 - gap - (i - j - 1) * (s + gap) : c + W / 2 + gap + (j - i - 1) * (s + gap)
        return j < i ? [near - s, near] : [near, near + s]
      })
    }
    const whole = (w: number, i: number, n: number) => edges(w, i, n).map(([l, r]) => l >= -0.5 && r <= w + 0.5)

    it('stands in the middle of a narrow phone wherever it is in the row', () => {
      for (const i of [0, 1, 2]) expect(phoneCentre(390, phoneRow(390).card, i, 3)).toBeCloseTo(195, 0)
    })

    it('shows the next card whole on a phone wide enough for two, and the one before the last card', () => {
      expect(whole(844, 0, 5)).toEqual([true, true, false, false, false])
      expect(whole(844, 2, 5)).toEqual([false, false, true, true, false])
      expect(whole(844, 4, 5)).toEqual([false, false, false, true, true])
    })

    it('puts a row that fits whole in the middle', () => {
      const [[l], [, r]] = edges(900, 0, 2)
      expect(l).toBeCloseTo(900 - r, 6)
    })
  })
})
