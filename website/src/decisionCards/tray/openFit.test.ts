import { describe, expect, it } from 'vitest'
import { OPEN_TOP_ROOM, OPEN_W, PEEK_SCALE, RIDER, TRAY_PAD, TRAY_SIDE } from './constants'
import { openGeometry, openness, phoneRow, pinOffset, restScroll, type PageRead } from './openFit'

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
    ['a tall window: up to the title bar, past the most a card that opens may take', page({ mainTop: 42, faceH: 640 }), 640],
    ['longer than the page: it stops under the title bar', page({ mainTop: 42, faceH: 2000 }), null],
    ['the keyboard is up: the room shrinks with the window', page({ mainTop: 42, viewH: 420, trayBottom: 410, faceH: 2000 }), null],
  ])('all its evidence shown, %s', (_name, p, H) => {
    const g = openGeometry({ ...p, all: true }, { W: OPEN_W, narrow: false }), folded = openGeometry(p, { W: OPEN_W, narrow: false })
    expect(g.H).toBe(H ?? g.roomAll)
    expect(p.trayBottom - TRAY_PAD.bottom - g.roomAll).toBe(42 + OPEN_TOP_ROOM - RIDER.openTop)
    // A chat's title row and pinned prompt over the page's top: it stops under them instead.
    expect(openGeometry({ ...p, all: true, titleBottom: 90 }, null).roomAll).toBe(Math.max(folded.room, g.roomAll - 48))
    expect(folded.H).toBe(folded.room)
    expect(g.room).toBe(folded.room)
  })

  it('stays under a pinned prompt opened out over the page, folded or not', () => {
    const p = page({ mainTop: 42, viewH: 600, trayBottom: 580, faceH: 2000, titleBottom: 320 })
    for (const all of [false, true]) {
      const { H } = openGeometry({ ...p, all }, null)
      expect(p.trayBottom - TRAY_PAD.bottom - H).toBeGreaterThanOrEqual(320)
    }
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

  it.each([
    ['close then reopen mid-animation: the reopen starts from how far open the card stands', 164 + 0.4 * (OPEN_W - 164), 0.4],
    ['a card at rest', 164, 0],
    ['a card fully open', OPEN_W, 1],
  ])('%s', (_name, slotW, k) => {
    expect(openness(slotW, 164, OPEN_W)).toBeCloseTo(k, 6)
  })

  it.each([
    ['inside the row\'s range: unchanged', 120, 400, 120],
    ['past the row\'s end now: the end', 600, 400, 400],
    ['a row that no longer scrolls: 0', 300, -10, 0],
  ])('the scroll a closing card goes back to, %s', (_name, back, max, want) => {
    expect(restScroll(back, max)).toBe(want)
  })

  describe('on a phone, every size a share of the screen (REGRESSIONS.md R2)', () => {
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
  })
})
