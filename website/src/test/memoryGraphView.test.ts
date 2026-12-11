import { describe, expect, it } from 'vitest'
import { LINK_DIM_SHARE, LINK_LIT_ALPHA, LINK_MAX_ALPHA, LINK_OVERVIEW_ALPHA, drawnLinks, linkAlpha, linksInView, LABEL_GAP, LABEL_PAD, MARK_GAP, MAX_LABELS, NODE_MAX_PX, NODE_MIN_PX, canvasLabel, memoryLines, dotPxAt, MIN_INK_ALPHA, APART_POWER, DARK_PEAK_INK, OVERVIEW_LABELS, inkAlpha, labelBudget, placeLabels, PHI, LEVEL_STEP, linkLevel, linkRule, panBy, topicLinks, topicLines, topicOrder, TOPIC_LINE_PX, labelGrid, topicLinePx, drawnInBox, DRAW_MARGIN, visibleBox, holdsName, topicLinesFor, scanOnScreen, viewInk } from '../pages/overview/memoryGraph/graphView'
import { KIND_SIZE, oklchToRgb, topicColors } from '../pages/overview/memoryGraph/graphColors'

const size = { width: 800, height: 600 }

describe('memory graph labels', () => {
  it('stands a topic name on its home, else keeps the one it stood on while it is on screen, and skips a topic with none', () => {
    const at = (x: number, y: number) => ({ x, y })
    // An identity camera on an 800 x 600 canvas: layout (x, y) is screen (400 + x, 300 - y).
    const view = { cx: 0, cy: 0, k: 1 }
    const mem = (id: string, cluster: number, p: { x: number; y: number }) => ({ id, cluster, x: p.x - 400, y: 300 - p.y })
    // Topic 2's memories lie just past each edge; topic 9 has a memory on screen but no centre.
    const off = [at(-5, 300), at(805, 300), at(400, -5), at(400, 605)].map((p, i) => mem(`off${i}`, 2, p))
    const items = [mem('a', 0, at(130, 100)), mem('b', 0, at(110, 100)), mem('c', 1, at(400, 300)), ...off, mem('lone', 9, at(500, 500))]
    const centres = new Map([[0, at(100, 100)], [1, at(390, 300)], [2, at(600, 300)]])
    const fresh = scanOnScreen(items, view, size, centres, new Map(), 10)
    expect([...fresh.anchors.keys()].sort()).toEqual([0, 1])
    expect(fresh.anchors.get(0)).toEqual({ id: 'b', at: at(110, 100) })
    expect(fresh.count).toBe(4)
    expect(fresh.seen.map(s => s.n.id)).toEqual(['a', 'b', 'c', 'lone'])
    for (const p of [at(0, 0), at(800, 600)]) expect(scanOnScreen([mem('edge', 0, p)], view, size, centres, new Map(), 10).count).toBe(1)
    // Topic 3's home 'h' (its memory nearest the centre) is past the left edge: the
    // memory the name stood on stays while on screen, else the nearest on screen.
    const edge = [mem('h', 3, at(-10, 100)), mem('p', 3, at(10, 100)), mem('q', 3, at(30, 100))]
    const offCentre = new Map([...centres, [3, at(-50, 100)]])
    expect(scanOnScreen(edge, view, size, offCentre, new Map(), 10).anchors.get(3)).toMatchObject({ id: 'p' })
    expect(scanOnScreen(edge, view, size, offCentre, new Map([[3, 'q']]), 10).anchors.get(3)).toEqual({ id: 'q', at: at(30, 100) })
    expect(scanOnScreen(edge.slice(0, 2), view, size, offCentre, new Map([[3, 'q']]), 10).anchors.get(3)).toMatchObject({ id: 'p' })
    // Its home on screen wins over the last one, even with the centre off screen.
    expect(scanOnScreen(edge.slice(1), view, size, offCentre, new Map([[3, 'q']]), 10).anchors.get(3)).toMatchObject({ id: 'p' })
    // Topic 0's home 'b' is on screen: it wins over the last one.
    expect(scanOnScreen(items, view, size, centres, new Map([[0, 'a']]), 10).anchors.get(0)).toEqual({ id: 'b', at: at(110, 100) })
    // The nearest so far is what a later memory is compared with: 30, 10, then 20 px from the centre keeps the one at 10.
    const three = [mem('far', 0, at(130, 100)), mem('nearest', 0, at(110, 100)), mem('mid', 0, at(120, 100))]
    expect(scanOnScreen(three, view, size, centres, new Map(), 10).anchors.get(0)?.id).toBe('nearest')
    // Only the first `keep` are listed; all are counted and anchored; a skipped one is neither.
    const few = scanOnScreen(items, view, size, centres, new Map(), 1, n => n.id === 'b')
    expect([few.count, few.seen.map(s => s.n.id), few.anchors.get(0)?.id, few.anchors.get(1)?.id]).toEqual([3, ['a'], 'a', 'c'])
  })

  it('brings a topic name back to its disc centre once its home is on screen, whatever its last anchor was', () => {
    // One disc of 400 memories on a sunflower, radius 50 layout units, centre (0, 0).
    const disc = (ids: (i: number) => number = i => i) => Array.from({ length: 400 }, (_, i) => {
      const a = i * 2.399963, d = 50 * Math.sqrt((i + 0.5) / 400)
      return { id: `m${ids(i)}`, cluster: 0, x: d * Math.cos(a), y: d * Math.sin(a) }
    })
    const phone = { width: 390, height: 700 }
    const onScreen = (v: { cx: number; cy: number; k: number }) => ({ x: phone.width / 2 - v.cx * v.k, y: phone.height / 2 + v.cy * v.k })
    // How far the anchor stands from the centre, in px, and the anchor's id.
    const scan = (items: ReturnType<typeof disc>, v: { cx: number; cy: number; k: number }, last: Map<number, string>) => {
      const c = onScreen(v), a = scanOnScreen(items, v, phone, new Map([[0, c]]), last, 0).anchors.get(0)!
      return { id: a.id, off: Math.hypot(a.at.x - c.x, a.at.y - c.y) }
    }
    const whole = { cx: 0, cy: 0, k: 2 }
    // One dot step on screen: the sunflower's spacing, about r * sqrt(pi / n), at k 2.
    const step = 2 * 50 * Math.sqrt(Math.PI / 400)
    const best = scan(disc(), whole, new Map())
    expect(best.off).toBeLessThan(step)
    // Panned so the centre is past the right edge: the name stands at the edge, by design.
    const out = scan(disc(), { cx: -130, cy: 0, k: 2 }, new Map())
    expect(out.off).toBeGreaterThan(50)
    // Panned back, and zoomed in: on the centre again, not on the edge memory.
    expect(scan(disc(), whole, new Map([[0, out.id]]))).toEqual(best)
    expect(scan(disc(), { cx: 0, cy: 0, k: 4 }, new Map([[0, out.id]])).off).toBeLessThan(2 * step)
    // First placed while only the memories left of x = -20 were read, then the rest arrives.
    const part = scan(disc().filter(m => m.x < -20), whole, new Map())
    expect(part.off).toBeGreaterThan(30)
    expect(scan(disc(), whole, new Map([[0, part.id]]))).toEqual(best)
    // A new build lays the same ids out again: the last id now sits near the rim.
    const relaid = disc(i => (i * 211 + 200) % 400)
    const fresh = scan(relaid, whole, new Map())
    expect(scan(relaid, whole, new Map([[0, best.id]]))).toEqual(fresh)
    expect(fresh.off).toBeLessThan(step)
  })

  const width = () => 120
  it('never draws two labels that touch, nor the same text twice', () => {
    const cands = [
      { id: 'a', at: { x: 200, y: 100 }, text: 'mutation-testing', rank: 9 },
      { id: 'b', at: { x: 200, y: 118 }, text: 'ci · flaky', rank: 8 },
      { id: 'c', at: { x: 600, y: 300 }, text: 'mutation-testing', rank: 7 },
      { id: 'd', at: { x: 600, y: 400 }, text: 'release', rank: 6 },
    ]
    const out = placeLabels(cands, size, 10, width)
    expect(out.map(l => l.id)).toEqual(['a', 'd'])
    const [p, q] = out.map(l => l.box)
    const apart = p.x + p.width + LABEL_GAP <= q.x || q.x + q.width + LABEL_GAP <= p.x || p.y + p.height + LABEL_GAP <= q.y || q.y + q.height + LABEL_GAP <= p.y
    expect(apart).toBe(true)
  })

  it.each([{ width: 316, height: 418 }, size])('keeps every placed box inside all edges and out of control corners at $width px', viewport => {
    const avoid = [
      { x: viewport.width - 60, y: viewport.height - 160, width: 60, height: 160 },
      { x: 0, y: viewport.height - 44, width: 200, height: 44 },
    ]
    const edges = [
      { x: 0, y: 0 }, { x: viewport.width, y: 0 },
      { x: 0, y: viewport.height }, { x: viewport.width, y: viewport.height },
      { x: 1, y: viewport.height / 2 }, { x: viewport.width - 1, y: viewport.height / 2 },
      { x: viewport.width / 2, y: 1 }, { x: viewport.width / 2, y: viewport.height - 1 },
    ]
    let placed = 0, omitted = 0
    for (const at of edges) for (const shape of [{ centred: true }, { mark: 12 }, {}]) {
      const labels = placeLabels([{ id: 'a', at, text: 'whole title', lines: ['whole', 'title'], rank: 1, ...shape }], viewport, 1, () => 90, [], undefined, avoid)
      if (!labels.length) omitted++
      for (const { box: b } of labels) {
        placed++
        expect(b.x).toBeGreaterThanOrEqual(0)
        expect(b.y).toBeGreaterThanOrEqual(0)
        expect(b.x + b.width).toBeLessThanOrEqual(viewport.width)
        expect(b.y + b.height).toBeLessThanOrEqual(viewport.height)
        for (const a of avoid) expect(b.x < a.x + a.width && a.x < b.x + b.width && b.y < a.y + a.height && a.y < b.y + b.height).toBe(false)
      }
    }
    expect(placed).toBeGreaterThan(0)
    expect(omitted).toBeGreaterThan(0)
  })

  it('does not place ellipsized text, including a shortened individual line', () => {
    const at = { x: 200, y: 100 }
    for (const candidate of [
      { text: 'After the ACP repai…' },
      { text: 'After the ACP repair', lines: ['After the ACP repai…'] },
    ]) expect(placeLabels([{ id: 'a', at, rank: 1, ...candidate }], size, 1, width)).toEqual([])
  })

  it('names a few topics with the whole store in view and more as the view zooms in', () => {
    expect(labelBudget(1)).toBe(OVERVIEW_LABELS)
    expect(labelBudget(4)).toBeGreaterThan(OVERVIEW_LABELS)
    expect(labelBudget(1e6)).toBe(MAX_LABELS)
  })
})

describe('memory graph topic colours and ink', () => {
  const cluster = (id: number, x: number, y: number) => ({ id, x, y, r: 5, count: 50, label: `t${id}` })
  const dist = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2])

  it('gives neighbouring topics related colours and opposite topics different ones', () => {
    const { dot } = topicColors([cluster(0, 100, 0), cluster(1, 100, 10), cluster(2, -100, 0), cluster(-1, 0, 120)], [-100, -100, 100, 100], false)
    expect(dist(dot.get(0)!, dot.get(1)!)).toBeLessThan(dist(dot.get(0)!, dot.get(2)!) / 3)
    expect(dot.has(-1)).toBe(false)
  })

  it('draws dark-theme dots lighter than light-theme dots', () => {
    const c = [cluster(0, 50, 50)]
    const lum = (rgb: number[]) => rgb[0] + rgb[1] + rgb[2]
    expect(lum(topicColors(c, [-100, -100, 100, 100], true).dot.get(0)!)).toBeGreaterThan(lum(topicColors(c, [-100, -100, 100, 100], false).dot.get(0)!))
  })

  it('converts OKLCH to sRGB', () => {
    expect(oklchToRgb(1, 0, 0).map(x => Math.round(x * 255))).toEqual([255, 255, 255])
    expect(oklchToRgb(0, 0, 0)).toEqual([0, 0, 0])
  })

  it('lightens dots that pile up and keeps spread-out dots solid', () => {
    expect(inkAlpha(5000, 3, 20)).toBe(MIN_INK_ALPHA)
    expect(inkAlpha(10, 3, 200)).toBe(1)
    const mid = inkAlpha(1000, 3, 40)
    expect(mid).toBeGreaterThan(MIN_INK_ALPHA)
    expect(mid).toBeLessThan(1)
  })

  it("inks the whole view as inkAlpha inks each topic, up to both clamps", () => {
    // The server's discs: r proportional to sqrt(count), whatever the unit.
    const unit = 1.7
    const topics = [1, 40, 900].map(count => ({ r: unit * Math.sqrt(count), count }))
    for (const [px, k] of [[3, 0.05], [3, 0.8], [6, 2], [12, 40]]) {
      const ink = viewInk(topics, px, k)
      for (const c of topics) expect(ink).toBeCloseTo(Math.min(DARK_PEAK_INK, inkAlpha(c.count, px, c.r * k)), 12)
    }
    expect(viewInk(topics, 3, 0.8)).toBeGreaterThan(MIN_INK_ALPHA)
    expect(viewInk(topics, 3, 0.8)).toBeLessThan(DARK_PEAK_INK)
    expect(viewInk(topics, 3, 0.05)).toBe(MIN_INK_ALPHA)
    expect(viewInk(topics, 12, 40)).toBe(DARK_PEAK_INK)
    expect(viewInk(topics, 12, 40, 40, false)).toBe(1)
    // A disc left larger after a forget does not lighten the rest; no topic inks fully.
    expect(viewInk([...topics, { r: 50, count: 2 }], 3, 0.8)).toBe(viewInk(topics, 3, 0.8))
    expect(viewInk([{ r: 5, count: 0 }], 3, 0.05)).toBe(DARK_PEAK_INK)
    expect(viewInk([{ r: 5, count: 0 }], 3, 0.05, 0.05, false)).toBe(1)
    expect(viewInk([{ r: 0, count: 4 }], 6, 2, 0.5)).toBe(DARK_PEAK_INK)
  })

  describe('zoomed in past the fit view, the dots keep its brightness', () => {
    // A large store's topics: r² / count = 6.25, so at fit scale 0.4 the 3 px dots
    // pile 2.25 layers deep and ink 0.27, near the 30,000-memory store's 2.57 and 0.23.
    const R = 2.5
    const topics = [400, 900, 2500].map(count => ({ r: R * Math.sqrt(count), count }))
    const FIT_K = 0.4
    /** The dots' summed cover of their disc at dot size `px` and scale `k`. */
    const cover = (px: number, k: number) => (px / 2) ** 2 / (R * k) ** 2
    const fit = inkAlpha(1, NODE_MIN_PX, R * FIT_K)
    const fill = 1 - (1 - fit) ** cover(NODE_MIN_PX, FIT_K)

    it('is the fit view itself at the fit, and inkAlpha zoomed out from it', () => {
      expect(cover(NODE_MIN_PX, FIT_K)).toBeGreaterThan(1)
      expect(viewInk(topics, NODE_MIN_PX, FIT_K, FIT_K)).toBe(fit)
      expect(viewInk(topics, NODE_MIN_PX, FIT_K / 2, FIT_K)).toBe(inkAlpha(1, NODE_MIN_PX, R * FIT_K / 2))
      expect(viewInk(topics, 6, 2, 2, false)).toBe(inkAlpha(1, 6, R * 2))
      expect(viewInk(topics, 6, 2)).toBe(Math.min(DARK_PEAK_INK, inkAlpha(1, 6, R * 2)))
    })

    it('lights the same share of each disc while the dots still pile up', () => {
      for (const [px, k] of [[3.8, 0.64], [4.8, 0.9]] as const) {
        const c = cover(px, k)
        expect(c).toBeGreaterThan(1)
        const ink = viewInk(topics, px, k, FIT_K)
        expect(1 - (1 - ink) ** c).toBeCloseTo(fill, 12)
        expect(ink).toBeLessThan(inkAlpha(1, px, R * k))
      }
    })

    it('meets the two halves at a cover of 1, and lets the ink rise as the dots stand apart', () => {
      const px = 6
      const at = px / (2 * R) // the scale where the cover is exactly 1
      expect(viewInk(topics, px, at, FIT_K)).toBeCloseTo(fill, 12)
      expect(viewInk(topics, px, at * (1 - 1e-9), FIT_K)).toBeCloseTo(viewInk(topics, px, at * (1 + 1e-9), FIT_K), 6)
      const near = viewInk(topics, px, at * 1.2, FIT_K), far = viewInk(topics, px, at * 1.6, FIT_K)
      expect(near).toBeGreaterThan(fill)
      expect(far).toBeGreaterThan(near)
    })

    it('grows the ink of spread-apart dots by each canvas\'s power of their thinning', () => {
      const px = 6, k1 = 1.3, k2 = 1.5
      const c1 = cover(px, k1), c2 = cover(px, k2)
      expect(c2).toBeLessThan(c1)
      expect(c1).toBeLessThan(1)
      expect(viewInk(topics, px, k1, FIT_K, true)).toBeCloseTo(fill / c1 ** APART_POWER.dark, 12)
      expect(viewInk(topics, px, k1, FIT_K, false)).toBeCloseTo(fill / c1 ** APART_POWER.light, 12)
      expect(viewInk(topics, px, k2, FIT_K, true)).toBeLessThan(DARK_PEAK_INK)
      expect(viewInk(topics, px, k2, FIT_K, true) / viewInk(topics, px, k1, FIT_K, true)).toBeCloseTo((c1 / c2) ** APART_POWER.dark, 12)
      expect(viewInk(topics, px, k2, FIT_K, false) / viewInk(topics, px, k1, FIT_K, false)).toBeCloseTo(c1 / c2, 12)
      // Piled dots composite the same way on both canvases.
      expect(viewInk(topics, 3.8, 0.64, FIT_K, false)).toBe(viewInk(topics, 3.8, 0.64, FIT_K, true))
    })

    it('reaches the most ink where dots stand far apart, and never goes under the floor', () => {
      expect(viewInk(topics, NODE_MAX_PX, 40, FIT_K)).toBe(DARK_PEAK_INK)
      expect(viewInk(topics, NODE_MAX_PX, 40, FIT_K, false)).toBe(1)
      // A fit already at the floor: one step in keeps the ink on it, not under.
      const floored = 0.05
      expect(inkAlpha(1, NODE_MIN_PX, R * floored)).toBe(MIN_INK_ALPHA)
      expect(viewInk(topics, NODE_MIN_PX, floored * 1.01, floored)).toBeGreaterThanOrEqual(MIN_INK_ALPHA)
      expect(viewInk(topics, 3.8, floored * 1.6, floored)).toBeGreaterThan(MIN_INK_ALPHA)
    })

    it('stays near the fit view one frame in, even for a fit piled hundreds of layers deep', () => {
      // A cover of 250 at the fit: (1 - 0.18) ** 250 is under 2 ** -53, so the fill would round to 1.
      const dense = Math.sqrt((NODE_MIN_PX / 2) ** 2 / 250) / R
      expect(cover(NODE_MIN_PX, dense)).toBeCloseTo(250, 9)
      const ink = viewInk(topics, NODE_MIN_PX, dense * 1.01, dense)
      expect(ink).toBeGreaterThanOrEqual(MIN_INK_ALPHA)
      expect(ink).toBeLessThan(0.2)
    })

    it('holds a store whose fit view is at full ink at the most ink, at the fit and zoomed in', () => {
      // A small store's topics: dots far apart even at the fit.
      const small = [10, 20, 40].map(count => ({ r: 20 * Math.sqrt(count), count }))
      expect(inkAlpha(1, NODE_MIN_PX, 20 * FIT_K)).toBe(1)
      expect(viewInk(small, NODE_MIN_PX, FIT_K, FIT_K)).toBe(DARK_PEAK_INK)
      expect(viewInk(small, NODE_MIN_PX, FIT_K, FIT_K, false)).toBe(1)
      for (const [px, k] of [[3.8, 0.64], [6, 1.6], [NODE_MAX_PX, 40]] as const) {
        expect(viewInk(small, px, k, FIT_K)).toBe(DARK_PEAK_INK)
        expect(viewInk(small, px, k, FIT_K, false)).toBe(1)
      }
    })
  })

  it('keeps the shared ink where it was when one topic grew and one shrank since the build', () => {
    const built = (count: number) => ({ r: 1.7 * Math.sqrt(count), count })
    const topics = [built(20000), ...[40, 60, 80, 100, 120].map(built)]
    const drifted = [...topics, { ...built(100), count: 200 }, { ...built(100), count: 50 }]
    for (const [px, k] of [[3, 0.05], [3, 0.8], [6, 2]]) expect(viewInk(drifted, px, k)).toBeCloseTo(viewInk(topics, px, k), 12)
  })
})

describe('memory graph dot size', () => {
  it('keeps overview dots small and grows them to a readable shape zoomed in', () => {
    expect(dotPxAt(1)).toBe(NODE_MIN_PX)
    expect(dotPxAt(16)).toBeGreaterThanOrEqual(8)
    expect(dotPxAt(64)).toBe(NODE_MAX_PX)
    expect(NODE_MAX_PX).toBeGreaterThanOrEqual(10)
    expect(dotPxAt(1e6)).toBe(NODE_MAX_PX)
  })
})

describe('memory names on the canvas', () => {
  // 7 px a character: a 160 px line holds 22 characters.
  const w = (line: string) => line.length * 7
  it('names a fact by its key and an experience by its first clause, never cut', () => {
    expect(canvasLabel({ kind: 'fact', label: 'pref.kirocrew.cli_help_probe_is_policy_blocked = true', record: { id: 'pref.kirocrew.cli_help_probe_is_policy_blocked' } }))
      .toBe('cli help probe is policy blocked')
    expect(canvasLabel({ kind: 'episode', label: 'Inside the sandbox, a curl upload is blocked by the exfil rule', record: { id: 'e1' } }))
      .toBe('Inside the sandbox')
    expect(canvasLabel({ kind: 'directive', label: 'Run the gate first. Then push.', record: { id: 'l1' } })).toBe('Run the gate first')
    expect(canvasLabel({ kind: 'episode', label: '2026-08-07: rebased the PR onto main', record: { id: 'e3' } })).toBe('rebased the PR onto main')
    expect(canvasLabel({ kind: 'episode', label: '2026-08-13 14:05 PDT: blocker on the release pick', record: { id: 'e4' } })).toBe('blocker on the release pick')
    expect(canvasLabel({ kind: 'episode', label: 'SessionMap. It keys by chat', record: { id: 'e5' } })).toBe('SessionMap')
    expect(canvasLabel({ kind: 'episode', label: 'pr3519 status: green', record: { id: 'e6' } })).toBe('pr3519 status')
    expect(canvasLabel({ kind: 'episode', label: 'A shell command blocked with "unresolved shell variable"', record: { id: 'e2' } }))
      .toBe('A shell command blocked with "unresolved shell variable"')
  })

  it.each([
    ['a danda', 'Deploy हो गया। Rollback owner is Priya', 'Deploy हो गया'],
    ['a double danda', 'रिलीज़ तैयार है॥ Rollback owner is Priya', 'रिलीज़ तैयार है'],
    ['the Urdu full stop', 'ریلیز تیار ہے۔ Rollback owner is Priya', 'ریلیز تیار ہے'],
    ['the Arabic question mark', 'هل الإصدار جاهز؟ Rollback owner is Priya', 'هل الإصدار جاهز؟'],
  ])('ends an experience\'s first clause at %s', (_mark, label, title) => {
    expect(canvasLabel({ kind: 'episode', label, record: { id: 'e7' } })).toBe(title)
  })

  it('wraps a title over two lines of whole words, or leaves it unnamed rather than cut it', () => {
    expect(memoryLines('cli help probe is policy blocked', w)).toEqual(['cli help probe is', 'policy blocked'])
    expect(memoryLines('Inside the sandbox', w)).toEqual(['Inside the sandbox'])
    expect(memoryLines('A shell command blocked with "unresolved shell variable"', w)).toBeNull()
    for (const t of ['cli help probe is policy blocked', 'Inside the sandbox']) expect(memoryLines(t, w)!.join(' ')).toBe(t)
  })

  it('does not disguise an already cut source as a whole title', () => {
    expect(memoryLines(canvasLabel({ kind: 'episode', label: 'After the ACP repai…' }), w)).toBeNull()
    // A complete clause before the shortened remainder is still usable.
    expect(memoryLines(canvasLabel({ kind: 'episode', label: 'After the ACP repair, the rest…' }), w)).toEqual(['After the ACP repair'])
  })

  it('breaks text with no spaces between characters', () => {
    expect(memoryLines('记'.repeat(30), w)).toEqual(['记'.repeat(22), '记'.repeat(8)])
    expect(memoryLines('记'.repeat(50), w)).toBeNull()
  })
})

describe('a memory name beside its mark', () => {
  const width = () => 100
  const at = { x: 300, y: 200 }
  it('sits right of its mark, a gap from its edge, centred on it', () => {
    const [l] = placeLabels([{ id: 'a', at, text: 'a', rank: 1, mark: 10 }], size, 5, width, [{ id: 'a', at, px: 10 }])
    expect(l.box.x + LABEL_PAD).toBe(at.x + 5 + MARK_GAP)
    expect(l.box.y + l.box.height / 2).toBe(at.y)
  })

  it('moves left when the right side covers other marks, and is left out when both do', () => {
    const right = [0, 1, 2].map(i => ({ id: `r${i}`, at: { x: 340 + i * 25, y: 200 }, px: 10 }))
    const [l] = placeLabels([{ id: 'a', at, text: 'a', rank: 1, mark: 10 }], size, 5, width, right)
    expect(l.box.x + l.box.width).toBeLessThanOrEqual(at.x)
    const left = [0, 1, 2].map(i => ({ id: `l${i}`, at: { x: 260 - i * 25, y: 200 }, px: 10 }))
    expect(placeLabels([{ id: 'a', at, text: 'a', rank: 1, mark: 10 }], size, 5, width, [...right, ...left])).toEqual([])
  })
})

describe('mark sizes by kind', () => {
  it('gives a square and a triangle about the area of a circle', () => {
    const circle = Math.PI / 4
    const square = (0.8 * KIND_SIZE.lesson) ** 2
    const triangle = (Math.sqrt(3) / 4) * (0.9 * KIND_SIZE.episode) ** 2
    for (const area of [square, triangle]) expect(Math.abs(area - circle) / circle).toBeLessThan(0.15)
    expect(KIND_SIZE.fact).toBe(1)
  })
})

describe('links between related memories', () => {
  it('stay faint with the whole store in view and fade in as the view zooms', () => {
    expect(linkAlpha(1, 1)).toBeCloseTo(LINK_OVERVIEW_ALPHA)
    expect(linkAlpha(4, 1)).toBeGreaterThan(linkAlpha(1, 1))
    expect(linkAlpha(16, 1)).toBeCloseTo(LINK_MAX_ALPHA)
    expect(linkAlpha(1000, 1)).toBeCloseTo(LINK_MAX_ALPHA)
  })

  it('show a closer pair stronger, light a hovered memory\'s own and dim the rest', () => {
    expect(linkAlpha(16, 0.95)).toBeGreaterThan(linkAlpha(16, 0.6))
    expect(linkAlpha(1, 0.6, 'lit')).toBe(LINK_LIT_ALPHA)
    expect(linkAlpha(16, 1, 'dim')).toBeCloseTo(LINK_MAX_ALPHA * LINK_DIM_SHARE)
  })

  it('pairs each drawn link once and skips memories not drawn', () => {
    const items = [
      { id: 'a', cluster: 1, links: [['b', 0.8], ['c', 0.7]] as [string, number][] },
      { id: 'b', cluster: 1, links: [['a', 0.8], ['gone', 0.9]] as [string, number][] },
      { id: 'c', cluster: 2, links: [['a', 0.7]] as [string, number][] },
    ]
    expect(drawnLinks(items)).toEqual([{ a: 0, b: 1, sim: 0.8, cluster: 1 }, { a: 0, b: 2, sim: 0.7, cluster: 1 }])
  })
})

describe('links drawn for a view', () => {
  const items = [{ x: 0, y: 0 }, { x: 1, y: 1 }, { x: 2, y: 2 }, { x: 50, y: 50 }]
  const l = (a: number, b: number, sim: number) => ({ a, b, sim, cluster: 0 })
  it('keeps links with both memories in view, the closest pairs first, up to the budget', () => {
    // Closest first, as drawnLinks hands them over.
    const links = [l(2, 3, 0.99), l(1, 2, 0.9), l(0, 2, 0.7), l(0, 1, 0.6)]
    expect(linksInView(links, items, [-1, -1, 3, 3])).toEqual([l(1, 2, 0.9), l(0, 2, 0.7), l(0, 1, 0.6)])
    expect(linksInView(links, items, [-1, -1, 3, 3], 2)).toEqual([l(1, 2, 0.9), l(0, 2, 0.7)])
  })

  it('hands links over closest first', () => {
    const items = [
      { id: 'a', cluster: 0, links: [['b', 0.6], ['c', 0.9]] as [string, number][] },
      { id: 'b', cluster: 0, links: [['c', 0.95]] as [string, number][] },
      { id: 'c', cluster: 0 },
    ]
    expect(drawnLinks(items).map(x => x.sim)).toEqual([0.95, 0.9, 0.6])
  })
})

describe('the golden-ratio levels', () => {
  it('steps the links at PHI ** 2 of zoom and grows a dot PHI times a level', () => {
    expect(LEVEL_STEP).toBeCloseTo(2.618, 3)
    expect(linkLevel(1)).toBe('topics')
    expect(linkLevel(LEVEL_STEP * 0.99)).toBe('topics')
    expect(linkLevel(LEVEL_STEP)).toBe('within')
    expect(linkLevel(LEVEL_STEP ** 2 * 0.99)).toBe('within')
    expect(linkLevel(LEVEL_STEP ** 2)).toBe('near')
    expect(dotPxAt(LEVEL_STEP) / dotPxAt(1)).toBeCloseTo(PHI, 5)
  })

  it('keeps each memory to its two closest links, inside its topic until the last level', () => {
    const items = [
      { x: 0, y: 0, cluster: 0 }, { x: 1, y: 0, cluster: 0 }, { x: 0, y: 1, cluster: 0 }, { x: 1, y: 1, cluster: 0 },
      { x: 3, y: 0, cluster: 1 }, { x: 90, y: 0, cluster: 1 },
    ]
    const l = (a: number, b: number, sim: number) => ({ a, b, sim, cluster: 0 })
    // Closest first, as drawnLinks hands them over.
    const links = [l(0, 1, 0.99), l(0, 2, 0.98), l(0, 3, 0.97), l(1, 4, 0.96), l(1, 5, 0.95), l(2, 3, 0.9)]
    const box = [-1, -1, 100, 100] as [number, number, number, number]
    // Inside a topic: 0 keeps its two closest (0-1, 0-2), never a third (0-3).
    expect(linksInView(links, items, box, 99, linkRule('within', 1, 10))).toEqual([l(0, 1, 0.99), l(0, 2, 0.98), l(2, 3, 0.9)])
    // The last level adds a short link to the next topic (1-4), not a long one (1-5).
    expect(linksInView(links, items, box, 99, linkRule('near', 1, 10))).toEqual([l(0, 1, 0.99), l(0, 2, 0.98), l(1, 4, 0.96), l(2, 3, 0.9)])
  })

  it('joins only topics that sit side by side, each to its two busiest neighbours', () => {
    const clusters = [
      { id: 0, x: 0, y: 0, r: 5, count: 1 }, { id: 1, x: 12, y: 0, r: 5, count: 1 },
      { id: 2, x: 0, y: 12, r: 5, count: 1 }, { id: 3, x: 200, y: 0, r: 5, count: 1 },
    ]
    const items = clusters.map(c => ({ x: c.x, y: c.y, cluster: c.id }))
    const l = (a: number, b: number) => ({ a, b, sim: 0.9, cluster: 0 })
    const out = topicLinks([l(0, 1), l(0, 1), l(0, 2), l(0, 3), l(0, 3), l(0, 3)], items, clusters)
    // 0-3 shares the most links but sits far away; 0-1 is the busiest neighbour.
    expect(out.map(x => [x.a, x.b, x.sim])).toEqual([[0, 1, 1], [0, 2, 0.5]])
    expect(out.every(x => x.hub)).toBe(true)
  })

  it('keeps a pan over the layout', () => {
    const v = panBy({ cx: 0, cy: 0, k: 1 }, { x: 1000, y: -1000 }, [-10, -10, 10, 10])
    expect([v.cx, v.cy]).toEqual([10, 10])
  })
})

describe('topic names', () => {
  // 8 px a character: a 150 px line holds 18 characters.
  const w = (line: string) => line.length * 8
  it('wraps a name to two lines of whole words, never cut or marked with an ellipsis', () => {
    expect(topicLines('Rebase & Conflict Resolution', w)).toEqual(['Rebase & Conflict', 'Resolution'])
    expect(topicLines('Git & Rebase', w)).toEqual(['Git & Rebase'])
    for (const name of ['Recovery & Tool Cancellation', 'Verification & Inherited Red', 'A B C D E F G H I J K L M N O P Q R S T']) {
      const lines = topicLines(name, w)
      expect(lines.length).toBeLessThanOrEqual(2)
      expect(lines.join(' ')).not.toContain('…')
      expect(name.startsWith(lines.join(' '))).toBe(true)
      for (const line of lines) expect(w(line) <= TOPIC_LINE_PX || !line.includes(' ')).toBe(true)
    }
  })

  it('shows the shorter name when the whole one does not fit, dropping a dangling "&"', () => {
    expect(topicLines('Userscriptkit & Kirocrewteamcapabilities', w)).toEqual(['Userscriptkit'])
    expect(topicLines('Supercalifragilisticexpialidocious', w)).toEqual(['Supercalifragilisticexpialidocious'])
  })

  it('names topics in spiral order: from the middle of the map at the overview, from the one in view zoomed in', () => {
    const size = { width: 400, height: 400 }
    const clusters = [{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: -20, y: 0 }, { x: 40, y: 0 }]
    const bounds = [-50, -50, 50, 50] as [number, number, number, number]
    // Overview: walking out from the layout's middle.
    expect(topicOrder(clusters, { cx: 0, cy: 0, k: 4 }, size, bounds, 1)).toEqual([0, 1, 2, 3])
    // Zoomed in over x = 40: that topic first, then outward from it.
    expect(topicOrder(clusters, { cx: 38, cy: 0, k: 40 }, size, bounds, LEVEL_STEP)).toEqual([2, 1, 3, 0])
  })

  it('spreads names over the whole phone view, one per grid cell, each on its own disc', () => {
    const size = { width: 316, height: 418 }
    // A 7 x 9 lattice of discs over the view, walked from the middle outward.
    const discs = Array.from({ length: 63 }, (_, i) => ({ x: 20 + (i % 7) * 46, y: 20 + Math.floor(i / 7) * 47 }))
    const order = topicOrder(discs, { cx: 158, cy: -209, k: 1 }, size, [0, -418, 316, 0], 1)
    const w = (line: string) => line.length * 8
    const cands = discs.map((at, i) => {
      const lines = topicLines(`Topic ${i} & More`, w, topicLinePx(size.width))
      return { id: `c${i}`, at, text: lines.join(' '), lines, rank: -order[i], centred: true }
    })
    const grid = labelGrid(size, topicLinePx(size.width), 37)
    const placed = placeLabels(cands, size, 12, w, [], grid)
    const cell = (p: { x: number; y: number }) => Math.floor(p.y / (size.height / grid.rows)) * grid.cols + Math.floor(p.x / (size.width / grid.cols))
    expect(new Set(placed.map(l => cell(l.at))).size).toBe(placed.length)
    expect(placed.some(l => l.at.x < size.width / 3)).toBe(true)
    expect(placed.some(l => l.at.x > (2 * size.width) / 3)).toBe(true)
    // No name under the zoom controls' corner.
    const controls = { x: 256, y: 258, width: 60, height: 160 }
    const under = placeLabels(cands, size, 12, w, [], grid, [controls])
    expect(under.some(l => l.box.x + l.box.width > controls.x && l.box.y + l.box.height > controls.y)).toBe(false)
    // Each name sits on its own disc: the box holds its anchor.
    for (const l of placed) expect(l.at.x >= l.box.x && l.at.x <= l.box.x + l.box.width).toBe(true)
  })

  it('skips a name that would touch one placed before it, keeping the walk order', () => {
    const size = { width: 400, height: 400 }
    const cands = [200, 210, 330].map((x, i) => ({ id: `c${i}`, at: { x, y: 200 }, text: `T${i}`, lines: [`T${i}`], rank: -i, centred: true }))
    expect(placeLabels(cands, size, 12, () => 60).map(l => l.id)).toEqual(['c0', 'c2'])
  })
})

describe('the memories handed to the canvas', () => {
  const clusters = [{ id: 0, x: -1000, y: 0, r: 10, count: 2, label: null }, { id: 1, x: 0, y: 0, r: 10, count: 2, label: null }, { id: 2, x: 1000, y: 0, r: 10, count: 1, label: null }]
  const items = [{ id: 'a', x: -1000, y: 0, cluster: 0 }, { id: 'b', x: -995, y: 0, cluster: 0 }, { id: 'c', x: 0, y: 0, cluster: 1 }, { id: 'd', x: 8, y: 2, cluster: 1 }, { id: 'e', x: 1000, y: 0, cluster: 2 }, { id: 'loose', x: 3, y: 1, cluster: -1 }, { id: 'far', x: 5000, y: 0, cluster: -1 }]

  it('keeps the very same array while every cluster touches the box, so indices stay put', () => {
    const whole = items.slice(0, 5)
    expect(drawnInBox(whole, clusters, [-2000, -10, 2000, 10])).toBe(whole)
  })

  it('keeps token-placed memories inside the box even outside their assigned cluster disc', () => {
    const token = { id: 'token', x: -500, y: 0, cluster: 0 }
    const box: [number, number, number, number] = [-501, -1, -499, 1]
    expect(drawnInBox([...items, token], clusters, box)).toEqual([token])
    const alone = [token]
    expect(drawnInBox(alone, clusters, box)).toBe(alone)
    expect(drawnInBox(alone, clusters, [-400, -1, -300, 1])).toEqual([])
  })

  it('keeps whole clusters around the view, and memories outside a cluster only inside the box', () => {
    const box = visibleBox({ cx: 0, cy: 0, k: 1 }, { width: 400, height: 400 }, DRAW_MARGIN)
    expect(box).toEqual([-600, -600, 600, 600])
    expect(drawnInBox(items, clusters, box).map(n => n.id)).toEqual(['c', 'd', 'loose'])
    // A cluster whose disc only reaches into the box is kept whole.
    expect(drawnInBox(items, clusters, [-995, -1, -500, 1]).map(n => n.id)).toEqual(['a', 'b'])
  })

  describe('topic names by the room their disc has on screen', () => {
    const size = { width: 400, height: 300 }
    const w = (t: string) => t.length * 7 + 12
    // A 4 by 3 grid of discs, each 90 px across, named one or two words.
    const discs = (diameter: number) => Array.from({ length: 12 }, (_, i) => {
      const text = i % 2 ? `Topic ${i}` : `T${i}`
      return { id: `c${i}`, at: { x: 50 + (i % 4) * 100, y: 50 + Math.floor(i / 4) * 100 }, text, lines: [text], rank: -i, px: 13, centred: true, room: diameter }
    })
    const grid = labelGrid(size, 96, 38)

    it('names every disc that holds its name, past the label count and the grid', () => {
      const placed = placeLabels(discs(90), size, 2, w, [], grid)
      expect(placed.map(l => l.id).sort()).toEqual(discs(90).map(c => c.id).sort())
    })

    it('leaves discs too small for their names to the count and the grid', () => {
      const placed = placeLabels(discs(20), size, 2, w, [], grid)
      expect(placed.length).toBe(2)
    })

    it('names the discs that hold their names first, then smaller ones where there is room', () => {
      const mixed = discs(90).map((c, i) => (i < 4 ? c : { ...c, room: 20 }))
      const placed = placeLabels(mixed, size, 1, w, [], grid).map(l => l.id)
      expect(placed.slice(0, 4).sort()).toEqual(['c0', 'c1', 'c2', 'c3'])
      expect(placed.length).toBe(5)
    })

    it('keeps the same names through a pan that keeps their discs on screen', () => {
      const before = placeLabels(discs(90), size, 2, w, [], grid).map(l => l.id).sort()
      const panned = discs(90).map(c => ({ ...c, at: { x: c.at.x - 30, y: c.at.y + 20 } }))
      const after = placeLabels(panned, size, 2, w, [], grid)
      // A disc whose centre the pan took off screen is no longer named; every other one stays.
      const onScreen = panned.filter(c => c.at.x >= 0 && c.at.y <= size.height).map(c => c.id).sort()
      expect(after.map(l => l.id).sort()).toEqual(onScreen)
      expect(onScreen.every(id => before.includes(id))).toBe(true)
    })

    it('holds a name only inside its disc', () => {
      expect(holdsName(90, 90, 40)).toBe(true)
      expect(holdsName(90, 91, 40)).toBe(false)
      expect(holdsName(90, 60, 80)).toBe(false)
    })

    it('wraps a name narrower to fit its disc, and never drops a word to do it', () => {
      const width = (t: string) => t.length * 7 + 12
      // One line of 18 letters is 138 px; a 90 px disc takes it over two lines.
      expect(topicLinesFor('Keep Patrol Checks', width, 150, 90)).toEqual(['Keep Patrol', 'Checks'])
      // Three lines would be needed: the name keeps its usual wrap instead.
      expect(topicLinesFor('Keep Patrol Checks', width, 150, 50)).toEqual(['Keep Patrol Checks'])
      // A disc wider than a line changes nothing.
      expect(topicLinesFor('Keep Patrol Checks', width, 150, 400)).toEqual(['Keep Patrol Checks'])
    })
  })
})
