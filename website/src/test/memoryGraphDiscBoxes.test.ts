/**
 * The picture draws each disc at its build place plus its shift (discShifts),
 * and asks the server about a region on screen one disc at a time, in the
 * build's frame (discBoxes). These pin what a person sees against what the
 * server is asked, across two pictures of one build whose discs grew.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', () => ({ api: { memoryGraphNodes: vi.fn(), memoryGraphOverview: vi.fn(), memoryGraphDots: vi.fn() } }))

import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'
import shared from './fixtures/discBoxes.json'
import type { GraphBbox } from '../api/client/memory'
import { discShifts, touching } from '../pages/overview/memoryGraph/discPack'
import { PAGE_ROWS } from '../pages/overview/memoryGraph/nodeCache'
import {
  NotDrawable, PICTURE_VERSION, applyDetails, buildPlace, checkReply, drawable, discBoxes, dotsInBox, dotsInDiscBoxes, drawnTouching, pictureOverview, reach, pictureRows, picturedMatches, readDetails, readDrawnDetails, readPicture, withoutDot,
  type Picture,
} from '../pages/overview/memoryGraph/graphPicture'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

const gid = (i: number) => `m${i.toString(16).padStart(16, '0')}`

/** Two discs side by side in the build's frame, each with dots on a little grid.
 *  `grow` widens their radii as a store that grew since its build would. */
function picture(grow: number): Picture {
  const topics = [{ id: 0, x: -10, y: 0, r: 9 * grow, count: 9 }, { id: 1, x: 10, y: 0, r: 9 * grow, count: 9 }]
  const ids: string[] = [], xs: number[] = [], ys: number[] = [], clusters: number[] = []
  topics.forEach((t, k) => {
    for (let i = 0; i < 9; i++) {
      ids.push(gid(k * 9 + i)); clusters.push(t.id)
      xs.push(t.x + ((i % 3) - 1) * 4); ys.push(Math.floor(i / 3) * 4 - 4)
    }
  })
  return {
    v: PICTURE_VERSION, user: 'u', store: 's', savedAt: 0, layout: 'B1.0', revision: 'R1', bounds: [-14, -4, 14, 4],
    totals: { fact: ids.length }, topics, ids, kinds: new Uint8Array(ids.length).fill(1), xs: Float64Array.from(xs), ys: Float64Array.from(ys),
    clusters: Int32Array.from(clusters), weights: new Float64Array(ids.length).fill(1), shifts: discShifts(topics),
  }
}


// Each test starts from its own answers: a test that reads `mock.calls` whole would
// otherwise see the calls of every test before it, so its verdict hung on the order.
beforeEach(() => { restoreApi() })

describe('a picture of discs that grew', () => {
  const p = picture(1.6)

  it('draws each dot at its build place plus its disc\'s shift, and each topic and the bounds with them', () => {
    // The discs grew into each other in the build's frame: they are drawn apart.
    expect(p.shifts[0]).toBeLessThan(0)
    expect(p.shifts[2]).toBeGreaterThan(0)
    const rows = pictureRows(p)
    rows.forEach((r, i) => {
      const t = p.topics.findIndex(c => c.id === p.clusters[i])
      expect(r.x).toBe(p.xs[i] + p.shifts[2 * t])
      expect(r.y).toBe(p.ys[i] + p.shifts[2 * t + 1])
    })
    const o = pictureOverview(p, null)
    expect(o.clusters!.map(c => c.x)).toEqual(p.topics.map((t, i) => t.x + p.shifts[2 * i]))
    const [x0, , x1] = o.bounds!
    expect(rows.every(r => r.x >= x0 && r.x <= x1)).toBe(true)
    expect(x0).toBeLessThan(p.bounds[0])
    expect(x1).toBeGreaterThan(p.bounds[2])
  })

  it('keeps a dot\'s own build place for a tap and the read of one dot', () => {
    expect(buildPlace(p, gid(4))).toEqual([p.xs[4], p.ys[4]])
    expect(buildPlace(p, gid(99))).toBeNull()
  })

  it('asks the server, one disc at a time in the build\'s frame, for exactly the dots drawn in a box', () => {
    for (const box of [[-30, -10, 0, 10], [-5, -3, 5, 3], [-100, -100, 100, 100], [0, -1, 3, 1]] as GraphBbox[]) {
      const shown = dotsInBox(p, box).map(r => r.id).sort()
      const asked = discBoxes(p, box)
      // What the server's box select counts (each disc's rows inside its own box).
      expect(dotsInDiscBoxes(p, asked).sort()).toEqual(shown)
      expect(new Set(asked.map(b => b[0])).size).toBe(asked.length)
    }
    // A box over empty canvas asks for nothing.
    expect(discBoxes(p, [500, 500, 600, 600])).toEqual([])
  })

  it('takes a box\'s corners in either order', () => {
    expect(discBoxes(p, [5, 3, -5, -3])).toEqual(discBoxes(p, [-5, -3, 5, 3]))
  })

  it('keeps a box drawn on one picture meaning the same memories after a swap to a picture whose discs grew more', () => {
    const before = picture(1.2), after = picture(1.9)
    expect([...before.shifts]).not.toEqual([...after.shifts])
    const box: GraphBbox = [-12, -6, 0, 6]
    const kept = discBoxes(before, box)
    const meant = dotsInDiscBoxes(before, kept).sort()
    expect(meant).toEqual(dotsInBox(before, box).map(r => r.id).sort())
    expect(meant.length).toBeGreaterThan(0)
    // The boxes are in the build's frame: the new shifts change nothing they hold.
    expect(dotsInDiscBoxes(after, kept).sort()).toEqual(meant)
  })

  it('lights and fits only the search hits the picture holds, each where it is drawn', () => {
    const rows = pictureRows(p)
    const hits = [{ id: gid(1), x: 0, y: 0, cluster: 0, score: 1 }, { id: gid(77), x: 3, y: 3, cluster: 0, score: 1 }]
    expect(picturedMatches(p, hits)).toEqual([{ ...hits[0], x: rows[1].x, y: rows[1].y }])
  })

  it('keeps the shifts when a memory is forgotten', () => {
    const left = withoutDot(p, gid(3))
    expect(left.shifts).toBe(p.shifts)
    expect(pictureRows(left).find(r => r.id === gid(4))!.x).toBe(pictureRows(p).find(r => r.id === gid(4))!.x)
  })

  it('reads the titles of a view one disc at a time, keeping each disc\'s own rows', async () => {
    const row = (i: number, cluster: number) => ({ id: gid(i), kind: 'fact', x: 0, y: 0, cluster, weight: 1, label: `t${i}`, ref: '', record: { kind: 'fact', id: '' } })
    vi.mocked(api.memoryGraphNodes).mockImplementation((async () => ({ status: 'ready', layout: 'B1.0', cursor: null, nodes: [row(1, 0), row(10, 1)] })) as never)
    const box: GraphBbox = [-100, -100, 100, 100]
    const { rows } = await readDrawnDetails('s', p, box)
    const calls = vi.mocked(api.memoryGraphNodes).mock.calls
    expect(calls.map(c => c[1])).toEqual(discBoxes(p, box).map(b => b.slice(1)))
    // Each read kept its own disc's row: no row twice, none from the other disc's box.
    expect(rows!.map(r => r.id).sort()).toEqual([gid(1), gid(10)])
  })

  it('a read works out the shifts from the radii it read, and keeps them with the picture', async () => {
    const topics = [{ id: 0, x: -10, y: 0, r: 14, count: 1 }, { id: 1, x: 10, y: 0, r: 14, count: 1 }]
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ status: 'ready', layout: 'B1.0', revision: 'R1', bounds: [-10, 0, 10, 0], totals: { fact: 2 },
      clusters: topics.map(t => ({ ...t, label: null })) } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', cursor: null, nodes: [
      { id: gid(1), kind: 'fact', x: -10, y: 0, cluster: 0, weight: 1, label: '', ref: '', record: { kind: 'fact', id: '' } },
      { id: gid(2), kind: 'fact', x: 10, y: 0, cluster: 1, weight: 1, label: '', ref: '', record: { kind: 'fact', id: '' } },
    ] } as never)
    const { picture: read } = await readPicture('s', 'u')
    expect([...read.shifts]).toEqual([...discShifts(topics)])
    expect(read.shifts[0]).toBeLessThan(0)
  })

  it('leaves out at the read a topic whose radius or place is not a number', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ status: 'ready', layout: 'B1.0', revision: 'R1', bounds: [-10, 0, 10, 0], totals: { fact: 1 },
      clusters: [{ id: 0, x: 0, y: 0, r: 4, count: 1, label: null }, { id: 1, x: 3, y: 0, r: null, count: 0, label: null }, { id: 2, x: NaN, y: 0, r: 2, count: 0, label: null }] } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', cursor: null, nodes: [
      { id: gid(1), kind: 'fact', x: 0, y: 0, cluster: 0, weight: 1, label: '', ref: '', record: { kind: 'fact', id: '' } },
    ] } as never)
    const { picture: read } = await readPicture('s', 'u')
    expect(read.topics.map(t => t.id)).toEqual([0])
    expect([...read.shifts].every(Number.isFinite)).toBe(true)
  })

  it('a read that spans a placement draws every dot inside its disc, and no two rims touch', async () => {
    // The overview names the radii before a row placed on a grown slot of disc 0 (6
    // from its centre, past its radius 4) arrives with the tiles.
    // The first overview names the placement before; the tiles come back at the next one, so
    // the read starts again (a read is of one placement) and takes the next one whole.
    const first = { status: 'ready', layout: 'B1.0', revision: 'R1', bounds: [-10, -5, 10, 5], totals: { fact: 3 },
      clusters: [{ id: 0, x: -5, y: 0, r: 4, count: 1, label: null }, { id: 1, x: 5, y: 0, r: 4, count: 1, label: null }] }
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(first as never).mockResolvedValue({ ...first, layout: 'B1.1' } as never)
    const dot = (i: number, x: number, cluster: number) => ({ id: gid(i), kind: 'fact', x, y: 0, cluster, weight: 1, label: '', ref: '', record: { kind: 'fact', id: '' } })
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.1', cursor: null, nodes: [dot(1, -5, 0), dot(2, 1, 0), dot(3, 5, 1)] } as never)
    const { picture: read } = await readPicture('s', { wait: () => Promise.resolve() })
    expect(read.layout).toBe('B1.1')
    const rows = pictureRows(read), o = pictureOverview(read, null), radii = reach(read)
    // Packed and asked for as wide as its farthest dot; named and inked at the server's radius.
    expect([...radii]).toEqual([6, 4])
    expect(o.clusters!.map(c => c.r)).toEqual([4, 4])
    rows.forEach(r => {
      const k = o.clusters!.findIndex(c => c.id === r.cluster)
      expect(Math.hypot(r.x - o.clusters![k].x, r.y - o.clusters![k].y)).toBeLessThanOrEqual(radii[k])
    })
    expect(drawnTouching(read)).toBe(false)
    // A box over that dot where it is drawn asks for its disc and holds it.
    const at = rows.find(r => r.id === gid(2))!
    const box: GraphBbox = [at.x - 0.1, at.y - 0.1, at.x + 0.1, at.y + 0.1]
    expect(dotsInDiscBoxes(read, discBoxes(read, box))).toEqual([gid(2)])
  })

  it('clips each disc\'s box to that disc\'s own square, widened by the rounding of the places', () => {
    const asked = discBoxes(p, [-100, -100, 100, 100])
    expect(asked.length).toBe(2)
    const radii = reach(p)
    for (const [id, x0, y0, x1, y1] of asked) {
      const k = p.topics.findIndex(c => c.id === id), t = p.topics[k], r = radii[k] + 0.01
      expect([x0, y0, x1, y1]).toEqual([t.x - r, t.y - r, t.x + r, t.y + r])
    }
  })

  it('never takes a dot of the neighbouring disc that lies inside a widened cut', () => {
    // Disc 0 reaches 10 from (0, 0); disc 1's dot sits 0.004 past disc 0's rim, inside the widened cut.
    const two: Picture = { ...p, topics: [{ id: 0, x: 0, y: 0, r: 10, count: 1 }, { id: 1, x: 20.004, y: 0, r: 10, count: 1 }], ids: [gid(1), gid(2)],
      kinds: Uint8Array.from([1, 1]), xs: Float64Array.from([10, 10.004]), ys: Float64Array.from([0, 0]), clusters: Int32Array.from([0, 1]),
      weights: Float64Array.from([1, 1]), shifts: new Float64Array(4) }
    const boxes = discBoxes(two, [-11, -11, 10.006, 11]).filter(b => b[0] === 0)
    expect(boxes[0][3]).toBeGreaterThan(10.004)
    expect(dotsInDiscBoxes(two, boxes)).toEqual([gid(1)])
  })

  it('keeps inside the box a rim dot whose drawn place the dots route rounded inward', () => {
    // The server holds the rim dot at y = -118.413867; the page drew it at -118.41,
    // so the disc's reach is 118.41 and an unwidened cut ends at -118.41.
    const server = -118.413867
    const one: Picture = { ...p, topics: [{ id: 0, x: 0, y: 0, r: 100, count: 1 }], ids: [gid(1)], kinds: Uint8Array.from([1]),
      xs: Float64Array.from([-0.18]), ys: Float64Array.from([-118.41]), clusters: Int32Array.from([0]), weights: Float64Array.from([1]), shifts: new Float64Array(2) }
    const [[, , y0]] = discBoxes(one, [-200, -200, 200, 200])
    expect(y0).toBeLessThanOrEqual(server)
  })
})

describe('reading the titles of a view', () => {
  /** Six discs in a row, each with one dot at its centre. */
  function row6(): Picture {
    const topics = Array.from({ length: 6 }, (_, i) => ({ id: i, x: i * 30, y: 0, r: 5, count: 1 }))
    const ids = topics.map((_t, i) => gid(i))
    return {
      v: PICTURE_VERSION, user: 'u', store: 's', savedAt: 0, layout: 'B1.0', revision: 'R1', bounds: [0, 0, 150, 0],
      totals: { fact: 6 }, topics, ids, kinds: new Uint8Array(6).fill(1), xs: Float64Array.from(topics, t => t.x), ys: new Float64Array(6),
      clusters: Int32Array.from(topics, t => t.id), weights: new Float64Array(6).fill(1), shifts: discShifts(topics),
    }
  }
  const page = (layout: string, nodes: unknown[] = []) => ({ status: 'ready', layout, cursor: null, nodes })

  it('reads at most four discs at a time', async () => {
    let open = 0, most = 0
    const before = vi.mocked(api.memoryGraphNodes).mock.calls.length
    vi.mocked(api.memoryGraphNodes).mockImplementation((async () => {
      open++; most = Math.max(most, open)
      await Promise.resolve()
      open--
      return page('B1.0')
    }) as never)
    await readDrawnDetails('s', row6(), [-100, -100, 400, 100])
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length - before).toBe(6)
    expect(most).toBeLessThanOrEqual(4)
  })

  it.each([
    ['a first page read across a change, then one of the picture\'s build', ['changed', 'B1.0'], undefined],
    // The rebuild lands in the middle of the read: the next build is named, so Refresh is marked due.
    ['pages of two builds', ['B1.0', 'B2.0'], 'B2.0'],
  ] as const)('reads %s as one unit: no rows, nothing marked read', async (_what, layouts, other) => {
    vi.mocked(api.memoryGraphNodes).mockImplementation((async (_s: string, _b: number[], o: { cursor?: string | null }) =>
      ({ ...page(o.cursor ? layouts[1] : layouts[0]), cursor: o.cursor ? null : 'next' })) as never)
    const read = await readDrawnDetails('s', row6(), [-100, -100, 400, 100])
    expect([read.rows, read.other]).toEqual([null, other])
  })

  it('reads pages of two placements of the build as one read of it, its rows used', async () => {
    vi.mocked(api.memoryGraphNodes).mockImplementation((async (_s: string, box: number[], o: { cursor?: string | null }) => {
      const k = Math.round((box[0] + box[2]) / 60)
      const row = (n: number) => ({ id: gid(n), kind: 'fact', x: box[0], y: box[1], cluster: k, weight: 1 })
      return o.cursor ? page('B1.1', [row(10 + k)]) : { ...page('B1.0', [row(k)]), cursor: 'next' }
    }) as never)
    const read = await readDrawnDetails('s', row6(), [-100, -100, 400, 100])
    expect(read.other).toBeUndefined()
    expect(read.rows).toHaveLength(12)
    expect((await readDetails('s', [0, 0, 1, 1])).layouts).toEqual(['B1.0', 'B1.1'])
  })

  it('a one-dot read whose pages are of two builds yields no row, and names the next build', async () => {
    vi.mocked(api.memoryGraphNodes).mockImplementation((async (_s: string, _b: number[], o: { cursor?: string | null }) =>
      ({ ...page(o.cursor ? 'B2.0' : 'B1.0', [{ id: gid(1), kind: 'fact', x: 0, y: 0, cluster: 0, weight: 1 }]), cursor: o.cursor ? null : 'next' })) as never)
    const read = await readDetails('s', [0, 0, 1, 1])
    expect(checkReply('B1.0', read.layouts, read.rows)).toEqual({ rows: null, other: 'B2.0', placed: false })
  })

  it.each(['titles', 'picture'] as const)('a failed %s read ends every lane before it fails, and starts no more reads', async what => {
    let open = 0, started = 0, openAtEnd = -1
    const slow = async (box: number[]) => {
      started++; open++
      try {
        // The first read fails at once; the others are still on their way.
        if (started === 1) throw new Error('down')
        await Promise.resolve()
        return { status: 'ready', layout: 'B1.0', cursor: null, nodes: [{ id: gid(Math.round(box[0])), kind: 'fact', x: box[0], y: box[1], cluster: 0, weight: 1 }] }
      } finally { open-- }
    }
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => slow(box)) as never)
    vi.mocked(api.memoryGraphDots).mockImplementation(((_s: string, box: number[]) => slow(box)) as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ status: 'ready', layout: 'B1.0', revision: 'R1', bounds: [0, 0, 100, 100], totals: { fact: 3 * PAGE_ROWS }, clusters: [] } as never)
    const read = what === 'titles' ? readDrawnDetails('s', row6(), [-100, -100, 400, 100]) : readPicture('s', 'u')
    await read.then(() => {}, () => { openAtEnd = open })
    expect(openAtEnd).toBe(0)
    // The lanes running when the first failed finish theirs; none takes another.
    expect(started).toBeLessThanOrEqual(4)
  })

  it('says a reply of another build is stale, so nothing is marked read', async () => {
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page('B2.0') as never)
    expect((await readDrawnDetails('s', row6(), [-100, -100, 400, 100])).rows).toBeNull()
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page('B1.3') as never)
    expect((await readDrawnDetails('s', row6(), [-100, -100, 400, 100])).rows).toEqual([])
  })
})

describe('the page and the server count the same box (fixtures/discBoxes.json)', () => {
  type Shared = { topics: { id: number; x: number; y: number; r: number; count: number }[]; dots: { id: string; x: number; y: number; cluster: number }[]
    shifts: number[]; boxes: { screen: GraphBbox; asked: number[][]; inside: string[] }[] }
  const data = shared as unknown as Shared
  const p: Picture = {
    v: PICTURE_VERSION, user: 'u', store: 's', savedAt: 0, layout: 'B1.0', revision: 'R1', bounds: [-14, -4, 14, 4],
    totals: { fact: data.dots.length }, topics: data.topics, ids: data.dots.map(d => d.id), kinds: new Uint8Array(data.dots.length).fill(1),
    xs: Float64Array.from(data.dots, d => d.x), ys: Float64Array.from(data.dots, d => d.y), clusters: Int32Array.from(data.dots, d => d.cluster),
    weights: new Float64Array(data.dots.length).fill(1), shifts: discShifts(data.topics),
  }

  it('draws the discs with the shifts the file holds (the server test packs them the same way)', () => {
    expect([...p.shifts].every((v, i) => Object.is(v, data.shifts[i]))).toBe(true)
  })

  it.each(data.boxes.map(b => [b.screen.join(','), b] as const))('box %s: the disc boxes asked for, and the dots drawn inside', (_name, b) => {
    // The pytest runs these disc boxes through LayoutSidecar.ids_in_discs and gets `inside`.
    expect(discBoxes(p, b.screen)).toEqual(b.asked)
    expect(dotsInBox(p, b.screen).map(r => r.id).sort()).toEqual(b.inside)
    expect(dotsInDiscBoxes(p, discBoxes(p, b.screen)).sort()).toEqual(b.inside)
  })
})

describe('one rule decides whether a picture may be drawn', () => {
  const dot = (i: number, x: number | null, cluster: number) => ({ id: gid(i), kind: 'fact', x, y: 0, cluster, weight: 1, label: '', ref: '', record: { kind: 'fact', id: '' } })
  const overviewOf = (clusters: unknown[]) => ({ status: 'ready', layout: 'B1.0', revision: 'R1', bounds: [-10, 0, 10, 0], totals: { fact: 2 }, clusters })

  it('counts rims that meet as touching', () => {
    expect(touching(Float64Array.from([0, 0, 2, 0]), Float64Array.from([1, 1]))).toBe(true)
    expect(touching(Float64Array.from([0, 0, 2.000001, 0]), Float64Array.from([1, 1]))).toBe(false)
  })

  it('a fresh read whose picture breaks the rule is not published', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overviewOf([{ id: 0, x: 0, y: 0, r: 4, count: 2, label: null }]) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', cursor: null, nodes: [dot(1, 0, 0), dot(2, NaN, 0)] } as never)
    await expect(readPicture('s', 'u')).rejects.toBeInstanceOf(NotDrawable)
  })

  it.each([
    ['a fresh read', (q: Picture) => q],
    ['a forget', (q: Picture) => withoutDot(q, q.ids[0])],
    ['titles merged', (q: Picture) => { applyDetails(q, pictureRows(q).map(r => ({ ...r, label: 'x', x: r.x + 99 }))); return q }],
  ] as const)('%s leaves a picture that meets it, with the same shifts', async (_site, after) => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overviewOf([{ id: 0, x: -5, y: 0, r: 4, count: 1, label: null }, { id: 1, x: 5, y: 0, r: 4, count: 1, label: null }]) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', cursor: null, nodes: [dot(1, -5, 0), dot(2, 2, 1)] } as never)
    const { picture: read } = await readPicture('s', 'u')
    const xs = [...pictureRows(read)].map(r => r.x)
    const q = after(read)
    expect(drawable(q)).toBe(true)
    expect([...q.shifts]).toEqual([...read.shifts])
    if (q === read) expect(pictureRows(q).map(r => r.x)).toEqual(xs)
  })
})

