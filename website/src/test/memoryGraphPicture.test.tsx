/**
 * The memory graph's stored picture: the record kept in the browser (its check,
 * its bounds, who it belongs to), the one bar's value, and the hook's refresh
 * (one at a time, once when a page first shows a stored picture and on Refresh,
 * never on a timer or a store change).
 *
 * IndexedDB is the small in-memory stand-in customSoundFiles.test.ts uses, with
 * the async request / transaction-complete shape the module relies on.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

vi.mock('../api/client', () => ({ api: { memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphDots: vi.fn() } }))

import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'
import { fakeIndexedDb } from './fakeIndexedDb'
import { ApiError } from '../api/apiError'
import { PICTURE_VERSION, barValue, boxHoldsDot, checkPicture, discsMoved, readDetails, readPicture, type Picture } from '../pages/overview/memoryGraph/graphPicture'
import { PAGE_ROWS } from '../pages/overview/memoryGraph/nodeCache'
import { MAX_BYTES, MAX_PICTURES, __resetPictureStoreForTests, loadPicture, pictureKey, savePicture } from '../pages/overview/memoryGraph/pictureStore'
import { REFRESH_EVERY_MS, __resetGraphPicturesForTests, useGraphPicture } from '../pages/overview/memoryGraph/useGraphPicture'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

const original = globalThis.indexedDB
let idb: ReturnType<typeof fakeIndexedDb>
// First of this file's hooks: every later one sets its answers on clean api mocks.
beforeEach(() => { restoreApi() })
beforeEach(() => {
  idb = fakeIndexedDb()
  ;(globalThis as { indexedDB?: unknown }).indexedDB = idb.factory
  __resetPictureStoreForTests()
  __resetGraphPicturesForTests()
  vi.clearAllMocks()
})
afterEach(() => {
  ;(globalThis as { indexedDB?: unknown }).indexedDB = original
  vi.useRealTimers()
})

/** The server's opaque graph ids (`_graph_id`): "m" and sixteen hex digits. */
const gid = (i: number) => `m${i.toString(16).padStart(16, '0')}`
const A = gid(1), B = gid(2)
const picture = (store: string, over: Partial<Picture> = {}): Picture => ({
  v: PICTURE_VERSION, store, savedAt: 1000, layout: 'B1.0', revision: 'R1', goneAt: '', bounds: [-1, -1, 1, 1],
  totals: { fact: 2 }, topics: [{ id: 0, x: 0, y: 0, r: 1, count: 2 }], ids: [A, B],
  kinds: Uint8Array.from([1, 1]), xs: Float64Array.from([0, 0.5]), ys: Float64Array.from([0, 0.5]),
  clusters: Int32Array.from([0, 0]), weights: Float64Array.from([1, 1]), shifts: Float64Array.from([0, 0]), ...over,
})

describe('whether a swap moved the discs a box names', () => {
  const two = (shifts: number[]) => picture('s', { topics: [{ id: 0, x: 0, y: 0, r: 1, count: 1 }, { id: 7, x: 4, y: 0, r: 1, count: 1 }], shifts: Float64Array.from(shifts) })
  const a = two([0, 0, 0, 0])
  it('says so when a named disc is drawn at another shift', () => {
    expect(discsMoved(a, two([0, 0, 2, 0]), [[7, 3, -1, 5, 1]])).toBe(true)
  })
  it('keeps a box whose own discs stayed, whatever another disc did', () => {
    expect(discsMoved(a, two([0, 0, 2, 0]), [[0, -1, -1, 1, 1]])).toBe(false)
    expect(discsMoved(a, two([0, 0, 0, 0]), [[0, -1, -1, 1, 1], [7, 3, -1, 5, 1]])).toBe(false)
  })
  it('counts a disc one picture lacks as unshifted there', () => {
    expect(discsMoved(a, picture('s', { shifts: Float64Array.from([0, 0]) }), [[7, 3, -1, 5, 1]])).toBe(false)
    expect(discsMoved(two([0, 0, 1, 1]), picture('s', { shifts: Float64Array.from([0, 0]) }), [[7, 3, -1, 5, 1]])).toBe(true)
  })
})

describe('whether a box took a drawn memory', () => {
  // A at (0, 0) and B at (0.5, 0.5), both facts.
  const p = picture('s')
  it('takes a memory on the box edge and none outside it', () => {
    expect(boxHoldsDot(p, [0.5, 0.5, 1, 1])).toBe(true)
    expect(boxHoldsDot(p, [0.51, 0.51, 1, 1])).toBe(false)
    expect(boxHoldsDot(p, [-1, -1, -0.01, 1])).toBe(false)
    expect(boxHoldsDot(p, [-1, 0.6, 1, 1])).toBe(false)
    expect(boxHoldsDot(p, [NaN, NaN, NaN, NaN])).toBe(false)
    expect(boxHoldsDot({ ...p, ids: [], kinds: new Uint8Array(0), xs: new Float64Array(0), ys: new Float64Array(0) }, [-1, -1, 1, 1])).toBe(false)
  })
  it('takes a memory where its disc is drawn, shift included, not where the layout placed it', () => {
    // The disc is drawn 3 to the right: A shows at (3, 0) and B at (3.5, 0.5).
    const moved = picture('s', { shifts: Float64Array.from([3, 0]) })
    expect(boxHoldsDot(moved, [2.9, -0.1, 3.1, 0.1])).toBe(true)
    expect(boxHoldsDot(moved, [-0.1, -0.1, 0.6, 0.6])).toBe(false)
  })
  it('takes only the kinds asked for, and with a search only what it lit', () => {
    expect(boxHoldsDot(p, [-1, -1, 1, 1], ['fact'])).toBe(true)
    expect(boxHoldsDot(p, [-1, -1, 1, 1], ['lesson'])).toBe(false)
    expect(boxHoldsDot(p, [-0.1, -0.1, 0.1, 0.1], undefined, new Set([B]))).toBe(false)
    expect(boxHoldsDot(p, [0.4, 0.4, 0.6, 0.6], undefined, new Set([B]))).toBe(true)
    expect(boxHoldsDot(p, [-1, -1, 1, 1], ['lesson'], new Set([B]))).toBe(false)
  })
})

describe('what is read back from the browser is checked', () => {
  it('takes a well-formed record of the same store and version', () => {
    const p = picture('s')
    expect(checkPicture(structuredClone(p), 's')).not.toBeNull()
  })
  it.each([
    ['another store', (p: Picture) => p, 't'],
    ['another version', (p: Picture) => ({ ...p, v: 99 }), 's'],
    ['a short place column', (p: Picture) => ({ ...p, xs: Float64Array.from([0]) }), 's'],
    ['a kind out of range', (p: Picture) => ({ ...p, kinds: Uint8Array.from([1, 7]) }), 's'],
    ['a topic with text where a number goes', (p: Picture) => ({ ...p, topics: [{ id: 0, x: 0, y: 0, r: 1, count: 'x' }] }), 's'],
    ['not an object', () => 'picture', 's'],
    ['a readable id (a version-1 fact key)', (p: Picture) => ({ ...p, ids: [A, 'user.prefers_tea'] }), 's'],
    ['the same id twice', (p: Picture) => ({ ...p, ids: [A, A] }), 's'],
    ['bounds out of order', (p: Picture) => ({ ...p, bounds: [1, -1, -1, 1] }), 's'],
    ['a place that is not a number', (p: Picture) => ({ ...p, xs: Float64Array.from([0, NaN]) }), 's'],
    ['a weight that is not finite', (p: Picture) => ({ ...p, weights: Float64Array.from([1, Infinity]) }), 's'],
    ['no shift for its one topic', (p: Picture) => ({ ...p, shifts: new Float64Array(0) }), 's'],
    ['a shift that is not finite', (p: Picture) => ({ ...p, shifts: Float64Array.from([0, NaN]) }), 's'],
    ['shifts as a plain list', (p: Picture) => ({ ...p, shifts: [0, 0] }), 's'],
    ['two discs drawn on each other', (p: Picture) => ({ ...p, topics: [...p.topics, { id: 1, x: 0.5, y: 0, r: 1, count: 0 }], shifts: Float64Array.from([0, 0, 0, 0]) }), 's'],
    ['two discs whose rims meet', (p: Picture) => ({ ...p, topics: [...p.topics, { id: 1, x: 2, y: 0, r: 1, count: 0 }], shifts: Float64Array.from([0, 0, 0, 0]) }), 's'],
    ['a radius below zero', (p: Picture) => ({ ...p, topics: [{ ...p.topics[0], r: -1 }] }), 's'],
    ['a topic place that is not a number', (p: Picture) => ({ ...p, topics: [{ ...p.topics[0], x: NaN }] }), 's'],
  ])('drops %s', (_what, mangle, store) => {
    expect(checkPicture(mangle(picture('s')) as never, store)).toBeNull()
  })
  it('stores no memory text and no topic name', () => {
    const fields = Object.keys(picture('s')).sort()
    expect(fields).toEqual(['bounds', 'clusters', 'goneAt', 'ids', 'kinds', 'layout', 'revision', 'savedAt', 'shifts', 'store', 'topics', 'totals', 'v', 'weights', 'xs', 'ys'])
    expect(Object.keys(picture('s').topics[0]).sort()).toEqual(['count', 'id', 'r', 'x', 'y'])
  })
})

describe('the browser store', () => {
  it('keeps one record per store, and a malformed one is deleted, never drawn', async () => {
    await savePicture(picture('s'))
    await savePicture(picture('t', { savedAt: 2000 }))
    expect((await loadPicture('s'))?.store).toBe('s')
    expect((await loadPicture('t'))?.store).toBe('t')
    idb.data.set(pictureKey('s'), { ...picture('s'), v: 0 })
    expect(await loadPicture('s')).toBeNull()
    expect(idb.data.has(pictureKey('s'))).toBe(false)
  })
  it('drops a version-4 record, which keeps no shifts, on the first read', async () => {
    const key = pictureKey('s')
    const { shifts: _none, ...old } = picture('s')
    idb.data.set('__index__', { v: 4, entries: [{ key, savedAt: 1, bytes: 1 }] })
    idb.data.set(key, { ...old, v: 4 })
    expect(await loadPicture('s')).toBeNull()
    expect(idb.data.has(key)).toBe(false)
  })
  it('drops every version-1 record (readable fact keys) on the first read', async () => {
    const key = pictureKey('s')
    idb.data.set('__index__', { v: 1, entries: [{ key, savedAt: 1, bytes: 1 }] })
    idb.data.set(key, { ...picture('s'), v: 1, ids: ['user.prefers_tea', 'user.b'] })
    expect(await loadPicture('s')).toBeNull()
    expect(idb.data.has(key)).toBe(false)
  })
  it('drops every version-2 record (it named a person) on the first read', async () => {
    const key = pictureKey('s')
    idb.data.set('__index__', { v: 2, owner: 'u1', entries: [{ key, savedAt: 1, bytes: 1 }] })
    idb.data.set(key, { ...picture('s'), v: 2, user: 'u1' })
    expect(await loadPicture('s')).toBeNull()
    expect(idb.data.has(key)).toBe(false)
  })
  it('two saves at once (two browser tabs) both keep their index entry', async () => {
    await Promise.all([savePicture(picture('s')), savePicture(picture('t', { savedAt: 2000 }))])
    expect((await loadPicture('s'))?.store).toBe('s')
    expect((await loadPicture('t'))?.store).toBe('t')
  })
  it('keeps at most MAX_PICTURES stores, the oldest going first', async () => {
    for (let i = 0; i <= MAX_PICTURES; i++) await savePicture(picture(`s${i}`, { savedAt: 1000 + i }))
    expect(await loadPicture('s0')).toBeNull()
    expect((await loadPicture('s1'))?.store).toBe('s1')
    expect((await loadPicture(`s${MAX_PICTURES}`))?.store).toBe(`s${MAX_PICTURES}`)
  })
  it('keeps the total under MAX_BYTES, the oldest going first', async () => {
    // Each record a little over half of MAX_BYTES (pictureBytes: 63 bytes an id).
    const ids = Array.from({ length: Math.floor(MAX_BYTES / 110) }, (_, i) => gid(i))
    const big = (store: string, savedAt: number) => picture(store, {
      savedAt, ids, kinds: new Uint8Array(ids.length), xs: new Float64Array(ids.length), ys: new Float64Array(ids.length),
      clusters: new Int32Array(ids.length), weights: new Float64Array(ids.length), shifts: new Float64Array(2),
    })
    await savePicture(big('a', 1)); await savePicture(big('b', 2)); await savePicture(big('c', 3))
    expect(await loadPicture('a')).toBeNull()
    expect((await loadPicture('c'))?.store).toBe('c')
  })
})

describe('nothing a person wrote reaches the browser store', () => {
  // Planted in a fact's key, its title, its topic's name and its body: none may be stored.
  const WORDS = ['wombat', 'lantern', 'quokka', 'meadow', 'zebras', 'user.']
  const row = (i: number, id: string) => ({
    id, kind: 'fact', x: i / 10, y: 0, cluster: 0, weight: 1,
    label: `quokka title ${i}`, ref: `user.wombat_lantern_${i}`,
    record: { kind: 'fact', id: `user.wombat_lantern_${i}`, body: 'zebras graze here' },
    links: [[gid(9), 0.5]],
  })
  const overview = (count: number) => ({
    status: 'ready', layout: 'B1.0', revision: 'R1', bounds: [0, 0, 1, 1], totals: { fact: count },
    clusters: [{ id: 0, x: 0, y: 0, r: 1, count, label: 'meadow topic' }],
  })
  const stored = () => JSON.stringify([...idb.data.entries()], (_k, v) => (ArrayBuffer.isView(v) ? Array.from(v as Uint8Array) : v))

  it.each([
    ['a one-page store, read with its titles', 2, 'memoryGraphNodes'],
    ['a store of many tiles, read as dots', PAGE_ROWS + 1, 'memoryGraphDots'],
  ] as const)('%s: the stored record holds only opaque ids and numbers', async (_what, count) => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(count) as never)
    // Both page routes give the same rows: the store's size picks the one the read uses.
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [row(0, A), row(1, B)], cursor: null } as never)
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [row(0, A), row(1, B)], cursor: null } as never)
    const { picture: read } = await readPicture('s')
    await savePicture(read)
    expect(idb.data.has(pictureKey('s'))).toBe(true)
    const blob = stored()
    for (const w of WORDS) expect(blob).not.toContain(w)
  })

  it("an older gateway's readable ids are never written", async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(2) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [row(0, 'user.wombat_lantern_0'), row(1, B)], cursor: null } as never)
    const { picture: read } = await readPicture('s')
    await savePicture(read)
    expect(idb.data.has(pictureKey('s'))).toBe(false)
    expect(stored()).not.toContain('wombat')
  })
})

describe('a read whose first build fails', () => {
  it('stops waiting and says the build failed, instead of building forever', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building' } as never).mockResolvedValue({ status: 'failed' } as never)
    await expect(readPicture('s', { wait: () => Promise.resolve() })).rejects.toThrow('The graph could not be built.')
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2)
  })
})

describe('a read whose layout is placed anew while it runs', () => {
  const totals = { fact: PAGE_ROWS * 3 }
  const at = (layout: string) => ({ status: 'ready', layout, revision: 'R1', bounds: [0, 0, 100, 100], totals, clusters: [] })
  const dot = (id: string, box: number[]) => ({ id, kind: 'fact', x: box[0], y: box[1], cluster: 0, weight: 1 })
  /** Each tile holds one memory of its own; `m` lives in the second tile read at the
   *  old placement and in the first at the new one, so a read that mixes them misses it. */
  function placedAnew(settlesAt: number) {
    const layouts: string[] = [], pages: number[] = []
    let read = -1, tile = 0
    vi.mocked(api.memoryGraphOverview).mockImplementation((async () => {
      read++
      tile = 0
      pages.push(0)
      const layout = `B1.${Math.min(read, settlesAt)}`
      layouts.push(layout)
      return at(layout)
    }) as never)
    vi.mocked(api.memoryGraphDots).mockImplementation((async (_s: string, box: number[]) => {
      const n = tile++
      pages[read]++
      // Until the placement settles, the server moves on after the first page of each read.
      const layout = read < settlesAt && n > 0 ? `B1.${read + 1}` : `B1.${Math.min(read, settlesAt)}`
      const newest = layout === `B1.${settlesAt}`
      const nodes = [dot(`t${box.join()}`, box)]
      if ((newest && n === 0) || (!newest && n === 1)) nodes.push(dot('m', box))
      return { status: 'ready', layout, cursor: null, nodes }
    }) as never)
    return { layouts, pages }
  }
  const noWait = { wait: () => Promise.resolve() }

  it('starts again when two pages of one build are of different placements, and the picture holds every memory', async () => {
    const { layouts, pages } = placedAnew(1)
    const { picture } = await readPicture('s', noWait)
    expect(layouts).toEqual(['B1.0', 'B1.1'])
    expect(picture.layout).toBe('B1.1')
    // One memory per tile of the read that held, and the one that moved.
    expect(picture.ids).toContain('m')
    expect(picture.ids).toHaveLength(pages[pages.length - 1] + 1)
  })

  it('waits out a placement that moves for two reads, then gives the picture with no error', async () => {
    const { layouts } = placedAnew(2)
    const { picture } = await readPicture('s', noWait)
    expect(layouts).toEqual(['B1.0', 'B1.1', 'B1.2'])
    expect(picture.layout).toBe('B1.2')
    expect(picture.ids).toContain('m')
  })

  it("reads a box's titles again when its pages are of two placements", async () => {
    let call = 0
    vi.mocked(api.memoryGraphNodes).mockImplementation((async (_s: string, _b: number[], o: { cursor?: string | null }) => {
      call++
      // The first read's second page is of the newer placement; the read after it holds.
      const layout = call === 2 ? 'B1.1' : call === 1 ? 'B1.0' : 'B1.1'
      return { status: 'ready', layout, cursor: o.cursor ? null : 'more', nodes: [NODE(`${call}`, 0)] }
    }) as never)
    const { rows, layouts } = await readDetails('s', [0, 0, 1, 1])
    expect(layouts).toEqual(['B1.1', 'B1.1'])
    expect(rows.map(r => r.id)).toEqual(['3', '4'])
  })

  it('fails only after a placement has kept moving for a minute', async () => {
    placedAnew(Number.MAX_SAFE_INTEGER)
    let clock = 0
    const waits: number[] = []
    const read = readPicture('s', { now: () => clock, wait: async ms => { waits.push(ms); clock += ms } })
    await expect(read).rejects.toBeInstanceOf(Error)
    expect(clock).toBeGreaterThanOrEqual(60_000)
    expect(waits.every(ms => ms === waits[0])).toBe(true)
  })
})

describe('the one bar', () => {
  it('counts tiles read whole of the tiles known, never an estimate of pages', async () => {
    const totals = { fact: PAGE_ROWS * 3 }
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ status: 'ready', layout: 'B1.0', revision: 'R1', bounds: [0, 0, 100, 100], totals, clusters: [] } as never)
    // Every tile takes two pages: a count of pages would pass the tiles known.
    vi.mocked(api.memoryGraphDots).mockImplementation((async (_s: string, box: number[], o: { cursor?: string | null }) => ({
      status: 'ready', layout: 'B1.0', cursor: o.cursor ? null : 'more', nodes: [{ id: `${box.join()}/${o.cursor}`, kind: 'fact', x: box[0], y: box[1], cluster: 0, weight: 1 }],
    })) as never)
    const seen: { pages: number; total: number }[] = []
    await readPicture('s', { onProgress: p => seen.push({ pages: p.pages, total: p.total }) })
    const tiles = seen[0].total
    expect(tiles).toBeGreaterThan(1)
    expect(seen.every(p => p.total === tiles && p.pages <= tiles)).toBe(true)
    expect([...new Set(seen.map(p => p.pages))]).toEqual(Array.from({ length: tiles + 1 }, (_, i) => i))
  })
  it('fills with pages read when no build ran, and never full', () => {
    expect(barValue({ build: null, built: false, pages: 0, total: 4 })).toBe(0)
    expect(barValue({ build: null, built: false, pages: 2, total: 4 })).toBe(0.5)
    expect(barValue({ build: null, built: false, pages: 4, total: 4 })).toBeLessThan(1)
  })
  it('gives the build the first half and the pages the rest when a build ran', () => {
    expect(barValue({ build: null, built: true, pages: 0, total: 0 })).toBeNull()
    expect(barValue({ build: 0.6, built: true, pages: 0, total: 0 })).toBeCloseTo(0.3)
    expect(barValue({ build: 0.6, built: true, pages: 2, total: 4 })).toBeCloseTo(0.75)
  })
})

const NODE = (id: string, x: number) => ({ id, kind: 'fact', x, y: 0, cluster: 0, weight: 1, label: `${id} text`, ref: id, record: { kind: 'fact', id } })
const OVERVIEW = { status: 'ready', layout: 'B1.0', revision: 'R1', clusters: [{ id: 0, x: 0, y: 0, r: 1, count: 2, label: 'topic' }], totals: { fact: 2 }, bounds: [-1, -1, 1, 1] }

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe('the picture hook', () => {
  beforeEach(() => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null } as never)
  })

  it('paints a stored record before any answer, then reads it once, unseen, and the names arrive with one overview', async () => {
    await savePicture(picture('s', { savedAt: 5000 }))
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(r => { answer = r }) as never)
    const { result } = renderHook(() => useGraphPicture('s', { now: () => 6000 }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    // Drawn from the browser's store; the one read a page makes of it runs with no bar.
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1))
    expect(result.current.refreshing).toBe(false)
    await waitFor(() => expect(result.current.overview?.clusters?.[0].label).toBe('topic'))
    await act(async () => { answer({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0.25), NODE(B, 0.5)], cursor: null }) })
    expect([...result.current.picture!.xs]).toEqual([0.25, 0.5])
    expect(result.current.picture?.savedAt).toBe(6000)
  })

  it('a remount in the same page reads nothing: the page read its picture once', async () => {
    await savePicture(picture('s', { savedAt: 5000 }))
    const now = () => 5000
    const first = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
    await waitFor(() => expect(first.result.current.overview?.clusters?.[0].label).toBe('topic'))
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(first.result.current.picture?.savedAt).toBe(5000))
    const asked = vi.mocked(api.memoryGraphOverview).mock.calls.length
    first.unmount()
    const again = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
    // One whole round of the browser's store: anything the remount started has run.
    await act(async () => { await loadPicture('s') })
    expect(again.result.current.overview?.clusters?.[0].label).toBe('topic')
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(asked)
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('reads, draws and keeps the picture with no signed-in person in the query cache', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const Wrap = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: Wrap })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    expect(client.getQueryData(['auth-me'])).toBeUndefined()
    await waitFor(async () => expect((await loadPicture('s'))?.ids).toEqual([A, B]))
  })

  it("a session the server refuses: the kept picture goes, nothing is drawn from it, and the refusal shows; a later allowed session reads from the server", async () => {
    await savePicture(picture('s', { savedAt: 5000 }))
    // The owner gate refuses this session: the names' overview is its first read.
    const refusal = new ApiError(403, 'owner authorization required', '{"code":"owner_only"}')
    vi.mocked(api.memoryGraphOverview).mockRejectedValue(refusal)
    const { result, unmount } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.error).toBe(refusal))
    expect(result.current.picture).toBeNull()
    expect(result.current.overview).toBeUndefined()
    await waitFor(async () => expect(await loadPicture('s')).toBeNull())
    unmount()
    // A later page, signed in as a session the server lets in: it starts from the server.
    __resetGraphPicturesForTests()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockClear()
    const later = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
    await waitFor(() => expect(later.result.current.picture?.ids).toEqual([A, B]))
    expect(api.memoryGraphNodes).toHaveBeenCalled()
  })

  it('a refused timed read over a kept picture drops it the same way', async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture).not.toBeNull())
    await waitFor(async () => expect(await loadPicture('s')).not.toBeNull())
    const refusal = new ApiError(403, 'owner authorization required', '{"code":"owner_only"}')
    vi.mocked(api.memoryGraphOverview).mockRejectedValue(refusal)
    act(() => { result.current.refresh() })
    await waitFor(() => expect(result.current.error).toBe(refusal))
    expect(result.current.picture).toBeNull()
    await waitFor(async () => expect(await loadPicture('s')).toBeNull())
  })

  it('a refusal ends a read still in flight: its late answer draws and keeps nothing', async () => {
    await savePicture(picture('s', { savedAt: 5000 }))
    // The names' overview is refused; a Refresh read already started is answered late.
    let answer: (v: unknown) => void = () => {}
    let refuse: (e: unknown) => void = () => {}
    vi.mocked(api.memoryGraphOverview).mockReturnValueOnce(new Promise((_, r) => { refuse = r }) as never)
    const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture).not.toBeNull())
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(r => { answer = r }) as never)
    act(() => { result.current.refresh() })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalled())
    const refusal = new ApiError(403, 'owner authorization required', '{"code":"owner_only"}')
    await act(async () => { refuse(refusal) })
    await waitFor(() => expect(result.current.error).toBe(refusal))
    await act(async () => { answer({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null }) })
    await act(async () => { await loadPicture('s') })
    expect(result.current.picture).toBeNull()
    expect(result.current.error).toBe(refusal)
    expect(await loadPicture('s')).toBeNull()
  })

  it('a lapsed sign-in (403 asking for auth) keeps the picture: a refresh recovers it', async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture).not.toBeNull())
    vi.mocked(api.memoryGraphOverview).mockRejectedValue(new ApiError(403, 'sign in again', '', true))
    act(() => { result.current.refresh() })
    await waitFor(() => expect(result.current.error).toBeTruthy())
    expect(result.current.picture?.ids).toEqual([A, B])
  })

  it('a title read for a picture a Refresh replaced is not taken into the new one', async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture).not.toBeNull())
    // A hover read starts on this picture; a Refresh swaps in a new one with the newer title.
    const old = result.current.picture, stamp = result.current.forgetStamp(), swap = result.current.swapStamp()
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [{ ...NODE(A, 0), label: 'new title' }, NODE(B, 0.5)], cursor: null } as never)
    act(() => { result.current.refresh() })
    await waitFor(() => expect(result.current.picture).not.toBe(old))
    // The hover read answers late, with the title from before.
    let took: boolean | null = false
    act(() => { took = result.current.addDetails([{ ...NODE(A, 0), label: 'old title' }], stamp, swap) })
    expect(took).toBeNull()
    expect(result.current.liveDetails()?.get(A)?.label).toBe('new title')
  })

  it('starts one read on refresh, a second press while it runs starts none, and swaps it in whole', async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture).not.toBeNull())
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(r => { answer = r }) as never)
    act(() => { result.current.refresh(); result.current.refresh() })
    expect(result.current.refreshing).toBe(true)
    const before = result.current.picture
    await act(async () => {})
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
    expect(result.current.picture).toBe(before)
    await act(async () => { answer({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0.25), NODE(B, 0.5)], cursor: null }) })
    expect(result.current.refreshing).toBe(false)
    expect([...result.current.picture!.xs]).toEqual([0.25, 0.5])
  })

  describe('coming back to the Graph tab is an open', () => {
    const reads = () => vi.mocked(api.memoryGraphNodes).mock.calls.length
    const reconciles = () => vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => (c[1] as { reconcile?: boolean } | undefined)?.reconcile).length
    async function opened(clock: { t: number }) {
      const now = () => clock.t
      const hook = renderHook(({ shown }) => useGraphPicture('s', { now, shown }), { wrapper: wrapper(), initialProps: { shown: true } })
      await waitFor(() => expect(hook.result.current.picture?.savedAt).toBe(0))
      return hook
    }

    it('hidden, then shown past the age bound: one reconciled read, unseen', async () => {
      const clock = { t: 0 }
      const hook = await opened(clock)
      const read0 = reads(), rec0 = reconciles()
      hook.rerender({ shown: false })
      clock.t = REFRESH_EVERY_MS + 60_000
      hook.rerender({ shown: true })
      await waitFor(() => expect(reads()).toBe(read0 + 1))
      expect(reconciles()).toBe(rec0 + 1)
      expect(hook.result.current.refreshing).toBe(false)
      await waitFor(() => expect(hook.result.current.picture?.savedAt).toBe(clock.t))
      hook.rerender({ shown: true })
      await act(async () => { await loadPicture('u1', 's') })
      expect(reads()).toBe(read0 + 1)
    })

    it('hidden, then shown within the age bound: no read', async () => {
      const clock = { t: 0 }
      const hook = await opened(clock)
      const read0 = reads()
      hook.rerender({ shown: false })
      clock.t = REFRESH_EVERY_MS / 2
      hook.rerender({ shown: true })
      hook.rerender({ shown: false })
      hook.rerender({ shown: true })
      await act(async () => { await loadPicture('u1', 's') })
      expect(reads()).toBe(read0)
    })

    it('while hidden, never: leaving past the bound, or staying hidden, reads nothing', async () => {
      const clock = { t: 0 }
      const hook = await opened(clock)
      const read0 = reads()
      clock.t = REFRESH_EVERY_MS * 2
      hook.rerender({ shown: false })
      clock.t = REFRESH_EVERY_MS * 3
      hook.rerender({ shown: false })
      await act(async () => { await loadPicture('u1', 's') })
      expect(reads()).toBe(read0)
    })
  })

  it('entering the tab with a kept picture older than ten minutes reads it once; a younger one, or staying, reads nothing', async () => {
    let clock = 0
    const now = () => clock
    const first = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
    await waitFor(() => expect(first.result.current.picture?.savedAt).toBe(0))
    first.unmount()
    const reads = () => vi.mocked(api.memoryGraphNodes).mock.calls.length
    const read0 = reads()
    // Back to the tab after five minutes: the kept picture is drawn, nothing is read.
    clock = REFRESH_EVERY_MS / 2
    const young = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
    await act(async () => { await loadPicture('u1', 's') })
    expect(reads()).toBe(read0)
    young.unmount()
    // Back after eleven minutes: one read, unseen, over the kept picture.
    clock = REFRESH_EVERY_MS + 60_000
    const old = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
    await waitFor(() => expect(reads()).toBe(read0 + 1))
    expect(old.result.current.refreshing).toBe(false)
    await waitFor(() => expect(old.result.current.picture?.savedAt).toBe(clock))
    // Staying on the tab: however long, nothing more.
    clock += 24 * 3_600_000
    old.rerender()
    await act(async () => { await loadPicture('u1', 's') })
    expect(reads()).toBe(read0 + 1)
  })

  it('keeps Refresh due for the store through a forget and a remount, until a read lands', async () => {
    const first = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(first.result.current.picture?.ids).toEqual([A, B]))
    expect(first.result.current.due).toBe(false)
    act(() => { first.result.current.noteLayout('B9.0') })
    expect(first.result.current.due).toBe(true)
    act(() => { first.result.current.forget(A) })
    expect(first.result.current.due).toBe(true)
    first.unmount()
    const again = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    expect(again.result.current.due).toBe(true)
    // Another store's Refresh is not due.
    const other = renderHook(() => useGraphPicture('t'), { wrapper: wrapper() })
    expect(other.result.current.due).toBe(false)
    act(() => { again.result.current.refresh({ reconcile: true }) })
    await waitFor(() => expect(again.result.current.refreshing).toBe(false))
    expect(again.result.current.due).toBe(false)
  })

  it('marks Refresh due when the names overview of a kept picture names another build', async () => {
    await savePicture(picture('s', { savedAt: 5000 }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...OVERVIEW, layout: 'B2.0' } as never)
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.due).toBe(true))
  })

  it('reads nothing by itself once its picture is in: no timer, however long the page stays open', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    let clock = 0
    const { result } = renderHook(() => useGraphPicture('s', { now: () => clock }), { wrapper: wrapper() })
    for (let i = 0; i < 20 && !result.current.picture; i++) await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(result.current.picture).not.toBeNull()
    const reads = vi.mocked(api.memoryGraphOverview).mock.calls.length
    clock = 24 * 3_600_000
    await act(async () => { await vi.advanceTimersByTimeAsync(24 * 3_600_000) })
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(reads)
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('a Refresh during the unseen read of a stored picture shows its bar, or replaces it to reconcile', async () => {
    await savePicture(picture('s', { savedAt: 5000 }))
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1))
    expect(result.current.refreshing).toBe(false)
    // Refresh asks the server to reconcile, which the unseen read does not: it replaces it.
    act(() => { result.current.refresh({ reconcile: true }) })
    expect(result.current.refreshing).toBe(true)
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2))
    expect(api.memoryGraphOverview).toHaveBeenLastCalledWith('s', { reconcile: true })
  })

  it('a press that asks for no reconcile during the unseen read shows its bar and starts no second read', async () => {
    await savePicture(picture('s', { savedAt: 5000 }))
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1))
    act(() => { result.current.refresh() })
    expect(result.current.refreshing).toBe(true)
    await act(async () => {})
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('a Refresh during a read that does not reconcile replaces it with one that does', async () => {
    // The first read of a store with nothing stored does not reconcile.
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1))
    expect(api.memoryGraphOverview).toHaveBeenLastCalledWith('s')
    act(() => { result.current.refresh({ reconcile: true }) })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2))
    expect(api.memoryGraphOverview).toHaveBeenLastCalledWith('s', { reconcile: true })
  })

  it('a failed read over a drawn picture keeps it and reports its error, with no bar', async () => {
    await savePicture(picture('s', { savedAt: 0 }))
    vi.mocked(api.memoryGraphNodes).mockRejectedValue(new Error('down'))
    const { result } = renderHook(() => useGraphPicture('s', { now: () => 0 }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.error).toBeTruthy())
    expect(result.current.picture?.ids).toEqual([A, B])
    expect(result.current.refreshing).toBe(false)
    expect(result.current.bar).toBeNull()
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['the unseen read of a stored picture, at the same revision, keeps them', false, 'R1', true],
    ['the unseen read of a stored picture, whose revision moved, drops them', false, 'R2', false],
    ['a Refresh drops them', true, 'R1', false],
  ] as const)('titles read for views: %s', async (_what, asked, revision, kept) => {
    // A store of more than a page: its picture comes from dots pages, with no titles.
    const big = { ...OVERVIEW, totals: { fact: PAGE_ROWS + 1 } }
    const dot = (id: string, x: number) => ({ id, kind: 'fact', x, y: 0, cluster: 0, weight: 1 })
    let answer: (v: unknown) => void = () => {}
    const page = { status: 'ready', layout: 'B1.0', nodes: [dot(A, 0), dot(B, 0.5)], cursor: null }
    const deferred = () => vi.mocked(api.memoryGraphDots).mockReturnValue(new Promise(r => { answer = r }) as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...big, revision } as never)
    // A Refresh over a picture its first read made; the unseen read over a stored one.
    if (asked) vi.mocked(api.memoryGraphDots).mockResolvedValue(page as never)
    else { deferred(); await savePicture(picture('s', { totals: big.totals })) }
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    act(() => { result.current.addDetails([{ ...NODE(A, 0), label: 'read for a view' }], result.current.forgetStamp(), result.current.swapStamp()) })
    const calls = vi.mocked(api.memoryGraphDots).mock.calls.length
    if (asked) { deferred(); act(() => { result.current.refresh() }) }
    await waitFor(() => expect(vi.mocked(api.memoryGraphDots).mock.calls.length).toBeGreaterThan(asked ? calls : 0))
    const before = result.current.picture
    await act(async () => { answer({ status: 'ready', layout: 'B1.0', nodes: [dot(A, 0), dot(B, 0.5)], cursor: null }) })
    await waitFor(() => expect(result.current.picture).not.toBe(before))
    expect(result.current.liveDetails()?.get(A)?.label === 'read for a view').toBe(kept)
  })

  it("leaves a forgotten memory's topic unnamed until the next read", async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.overview?.clusters?.[0].label).toBe('topic'))
    // The name may carry the forgotten memory's words; the server clears it too.
    act(() => { result.current.forget(A) })
    expect(result.current.overview?.clusters?.[0].label).toBeNull()
  })

  describe('a forget makes every answer started before it go whole (one counter per store)', () => {
    /** The server after the forget of A: A gone, the topic's name cleared. */
    const afterForget = () => {
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...OVERVIEW, clusters: [{ ...OVERVIEW.clusters[0], count: 1, label: null }], totals: { fact: 1 } } as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [NODE(B, 0.5)], cursor: null } as never)
    }

    it('path 1, a picture read: started before the forget, landing after it, is not drawn and is read again', async () => {
      const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
      await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
      let answer: (v: unknown) => void = () => {}
      vi.mocked(api.memoryGraphNodes).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
      act(() => { result.current.refresh() })
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2))
      act(() => { result.current.forget(A) })
      afterForget()
      // The read's overview named the topic before the forget, and its page still holds A.
      await act(async () => { answer({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null }) })
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(3))
      await waitFor(() => expect(result.current.refreshing).toBe(false))
      expect(result.current.picture?.ids).toEqual([B])
      expect(result.current.overview?.clusters?.[0].label).toBeNull()
    })

    it('an edit: a Refresh started before it does not write the old title over the edit; it is read again', async () => {
      const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
      await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
      let answer: (v: unknown) => void = () => {}
      vi.mocked(api.memoryGraphNodes).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
      act(() => { result.current.refresh() })
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2))
      // A is edited in the detail and its new row read; the Refresh still holds the old one.
      act(() => { result.current.edited() })
      const edited = { ...NODE(A, 0), label: 'A edited' }
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [edited, NODE(B, 0.5)], cursor: null } as never)
      await act(async () => { answer({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null }) })
      // The answer from before the edit is dropped, and the picture is read again.
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(3))
      await waitFor(() => expect(result.current.refreshing).toBe(false))
      expect(result.current.liveDetails()?.get(A)?.label).toBe('A edited')
    })

    it("path 2, the names for a kept picture: asked before the forget, they are not taken; the read in flight brings them", async () => {
      await savePicture(picture('s', { savedAt: 5000 }))
      let answer: (v: unknown) => void = () => {}
      vi.mocked(api.memoryGraphOverview).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
      // The one unseen read a stored picture gets at open asks its own overview, then holds.
      vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
      const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
      await waitFor(() => expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2))
      act(() => { result.current.forget(A) })
      afterForget()
      await act(async () => { answer(OVERVIEW) })
      await act(async () => {})
      // Not taken, and not asked again while the open's read runs: that read brings them.
      expect(result.current.overview?.clusters?.[0].label).toBeNull()
      expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2)
    })

    it("a kept picture's names that cannot be read say so, and the picture stays", async () => {
      await savePicture(picture('s', { savedAt: 5000 }))
      vi.mocked(api.memoryGraphOverview).mockRejectedValueOnce(new Error('names refused'))
      // The one unseen read a stored picture gets at open holds: it neither lands nor clears the error.
      vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
      // One clock for every render, as the tab has: the names are asked once.
      const now = () => 5000
      const { result } = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
      await waitFor(() => expect((result.current.error as Error | null)?.message).toBe('names refused'))
      expect(result.current.picture?.ids).toEqual([A, B])
    })

    it("a names read that succeeds after one failed takes the names and clears that failure", async () => {
      await savePicture(picture('s', { savedAt: 5000 }))
      vi.mocked(api.memoryGraphOverview).mockRejectedValueOnce(new Error('names refused'))
      // The one unseen read a stored picture gets at open is held until the tab is left.
      let land: (v: unknown) => void = () => {}
      vi.mocked(api.memoryGraphNodes).mockReturnValueOnce(new Promise(r => { land = r }) as never)
      const now = () => 5000
      const first = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
      await waitFor(() => expect((first.result.current.error as Error | null)?.message).toBe('names refused'))
      first.unmount()
      await act(async () => { land({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null }) })
      // Back on the tab: the names come this time, and the failure is gone.
      const again = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
      await waitFor(() => expect(again.result.current.overview?.clusters?.[0].label).toBe('topic'))
      expect(again.result.current.error).toBeNull()
    })

    it('path 3, the kept picture: looked up before the forget, it is not drawn, and the forget drops what was kept', async () => {
      await savePicture(picture('s', { savedAt: 5000 }))
      afterForget()
      const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
      // The look at the browser's store has started; the forget lands before it answers.
      act(() => { result.current.forget(A) })
      await waitFor(() => expect(result.current.picture?.ids).toEqual([B]))
      expect(result.current.overview?.clusters?.[0].label).toBeNull()
      expect(await loadPicture('s')).not.toHaveProperty('ids', [A, B])
    })
  })

  it('takes a forgotten memory out of the picture, and drops what the browser kept for the store', async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    act(() => { result.current.forget(A) })
    expect(result.current.picture?.ids).toEqual([B])
    expect(result.current.overview?.totals?.fact).toBe(1)
    // What the browser kept for this store goes with the forget; the next read keeps the store anew.
    await waitFor(async () => expect(await loadPicture('s')).toBeNull())
  })

  it('the loading card waits for the browser store: looking until it answers, then the first read', async () => {
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    expect(result.current.looking).toBe(true)
    expect(api.memoryGraphOverview).not.toHaveBeenCalled()
    await waitFor(() => expect(result.current.looking).toBe(false))
    expect(result.current.refreshing).toBe(true)
  })

})

describe('a memory forgotten anywhere leaves the picture at the next gone check', () => {
  // A read in this block answers the picture's two memories unless a test says otherwise.
  beforeEach(() => {
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null } as never)
  })
  const ready = (over: Record<string, unknown> = {}) => ({ status: 'ready', layout: 'B1.0', revision: 'R1', bounds: [-1, -1, 1, 1], totals: { fact: 2 }, clusters: [{ id: 0, x: 0, y: 0, r: 1, count: 2, label: 'topic' }], gone_at: 'G1', ...over })
  /** Holds every tile read of this test open, and only of this test. */
  function holdTiles() {
    const before = vi.mocked(api.memoryGraphNodes).getMockImplementation()
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    onTestFinished(() => { vi.mocked(api.memoryGraphNodes).mockImplementation(before ?? (() => undefined as never)) })
  }
  /** The stored copy drawn. It is read once, unseen, at open: `hold` keeps that read
   *  from landing, so the stored copy and its token stay drawn. */
  async function drawn(hold = true) {
    await savePicture(picture('s', { savedAt: 5000, goneAt: 'G0' }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready() as never)
    if (hold) vi.mocked(api.memoryGraphNodes).mockReturnValueOnce(new Promise(() => {}) as never)
    const hook = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
    await waitFor(() => expect(hook.result.current.picture?.ids).toEqual([A, B]))
    return hook
  }

  it('asks with the stored token and takes each named memory out, however many revisions came', async () => {
    const { result } = await drawn()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ revision: 'R9', gone: [B], gone_at: 'G2' }) as never)
    let ids: string[] | null | undefined
    await act(async () => { ids = await result.current.checkGone() })
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.at(-1)).toEqual(['s', { goneSince: 'G0' }])
    expect(ids).toEqual([B])
    expect(result.current.picture?.ids).toEqual([A])
    // The next check asks from the new token, and finds nothing more.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: [], gone_at: 'G2' }) as never)
    await act(async () => { ids = await result.current.checkGone() })
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.at(-1)).toEqual(['s', { goneSince: 'G2' }])
    expect(ids).toEqual([])
  })

  it('moves the forget count, so an answer begun before the check is dropped whole', async () => {
    const { result } = await drawn()
    const stamp = result.current.forgetStamp()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: [B], gone_at: 'G2' }) as never)
    await act(async () => { await result.current.checkGone() })
    expect(result.current.startedBeforeForget(stamp)).toBe(true)
    expect(result.current.addDetails([{ id: B, kind: 'fact', x: 0.5, y: 0.5, cluster: 0, weight: 1, label: 'b', ref: 'r', record: { kind: 'fact', id: 'b' } } as never], stamp, result.current.swapStamp())).toBeNull()
  })

  it('takes out only memories the picture holds: one the file still holds after a forget is named every check', async () => {
    const { result } = await drawn()
    const stamp = result.current.forgetStamp()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: [gid(99)], gone_at: 'G0' }) as never)
    let ids: string[] | null | undefined
    await act(async () => { ids = await result.current.checkGone() })
    expect(ids).toEqual([])
    expect(result.current.startedBeforeForget(stamp)).toBe(false)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: [gid(99), B], gone_at: 'G0' }) as never)
    await act(async () => { ids = await result.current.checkGone() })
    expect(ids).toEqual([B])
    expect(result.current.picture?.ids).toEqual([A])
  })

  it('keeps the drawn picture, as a stored copy, and reads it again unseen when the server cannot say what left (gone: null)', async () => {
    const { result } = await drawn()
    // Answered once, so the picture took input and held titles before the check.
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(ready({ gone: [], gone_at: 'G1' }) as never)
    await act(async () => { await result.current.checkGone() })
    expect(result.current.answering?.ids).toEqual([A, B])
    const forgets = result.current.forgets
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: null, gone_at: 'G2' }) as never)
    holdTiles()
    let ids: string[] | null | undefined = []
    await act(async () => { ids = await result.current.checkGone() })
    expect(ids).toBeNull()
    // Still drawn: dots only, no titles, no topic names, no input, until the fresh read swaps in.
    expect(result.current.picture?.ids).toEqual([A, B])
    expect(result.current.answering).toBeNull()
    expect(result.current.liveDetails()?.size).toBe(0)
    expect((result.current.overview?.clusters ?? []).every(c => c.label == null)).toBe(true)
    expect(result.current.forgets).toBe(forgets + 1)
    expect(result.current.drops).toBe(0)
    // The read nobody asked for shows no bar.
    expect(result.current.refreshing).toBe(false)
    expect(await loadPicture('s')).toBeNull()
  })

  it('a later check that cannot answer lets the fresh read it started run on: no restart, however long it takes', async () => {
    const { result } = await drawn()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: null }) as never)
    holdTiles()
    await act(async () => { await result.current.checkGone() })
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    const forgets = result.current.forgets
    // The page's 30 s poll asks again while the fresh read still runs.
    await act(async () => { expect(await result.current.checkGone()).toBeNull() })
    await act(async () => { expect(await result.current.checkGone()).toBeNull() })
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(reads)
    expect(result.current.forgets).toBe(forgets)
    expect(result.current.untrusts).toBe(1)
  })

  it('a fresh read after a failed check that fails holds: later checks start no read until Retry', async () => {
    await savePicture(picture('s', { savedAt: 5000, goneAt: 'G0' }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready() as never)
    vi.mocked(api.memoryGraphNodes).mockReturnValueOnce(new Promise(() => {}) as never)
    const now = () => 5000
    const { result } = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    vi.mocked(api.memoryGraphNodes).mockRejectedValue(new ApiError(503, 'unavailable', '{}'))
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
      o?.goneSince ? Promise.resolve(ready({ gone: null })) : Promise.resolve(ready())) as never)
    await act(async () => { await result.current.checkGone() })
    await waitFor(() => expect(result.current.error).toBeTruthy())
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    await act(async () => { await result.current.checkGone() })
    await act(async () => { await result.current.checkGone() })
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(reads)
    expect(result.current.picture?.ids).toEqual([A, B])
    // Retry reads again.
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null } as never)
    act(() => { result.current.refresh({ reconcile: true }) })
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(reads))
  })

  it('swaps the fresh read after a failed check in place, and it takes input again', async () => {
    const { result } = await drawn()
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(ready({ gone: null }) as never).mockResolvedValue(ready() as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0)], cursor: null } as never)
    const swaps = result.current.swapStamp()
    await act(async () => { await result.current.checkGone() })
    await waitFor(() => expect(result.current.swapStamp()).toBe(swaps + 1))
    expect(result.current.picture?.ids).toEqual([A])
    expect(result.current.answering?.ids).toEqual([A])
    expect(result.current.drops).toBe(0)
  })

  it.each([
    ['a network error or a timeout', () => Promise.reject(new TypeError('Failed to fetch'))],
    ['a reply that is not a success (503)', () => Promise.reject(new ApiError(503, 'unavailable', '{}'))],
    ['a sign-in that lapsed (401)', () => Promise.reject(new ApiError(401, 'sign in', '{}'))],
  ])('keeps the picture on %s: nothing dropped, nothing read, no notice; the next check asks again', async (_what, answer) => {
    const { result } = await drawn()
    const plain = vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => !(c[1] as { goneSince?: string } | undefined)?.goneSince).length
    vi.mocked(api.memoryGraphOverview).mockImplementationOnce((() => answer()) as never)
    let ids: string[] | null | undefined = []
    await act(async () => { ids = await result.current.checkGone() })
    expect(ids).toBeUndefined()
    expect(result.current.picture?.ids).toEqual([A, B])
    expect(result.current.drops).toBe(0)
    expect(result.current.error).toBeNull()
    expect(await loadPicture('s').then(p => p?.ids)).toEqual([A, B])
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => !(c[1] as { goneSince?: string } | undefined)?.goneSince).length).toBe(plain)
    // The next check asks again, from the same token, and its answer is taken.
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(ready({ gone: [B], gone_at: 'G2' }) as never)
    await act(async () => { ids = await result.current.checkGone() })
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.at(-1)).toEqual(['s', { goneSince: 'G0' }])
    expect(result.current.picture?.ids).toEqual([A])
  })

  it.each([
    ['a reply with no gone list', () => Promise.resolve(ready())],
    ['a gone list that is not a list of ids', () => Promise.resolve(ready({ gone: [1, 2] }))],
    ['a layout being rebuilt (building)', () => Promise.resolve({ status: 'building' })],
    ['a token older than the kept removals, or another build (gone: null)', () => Promise.resolve(ready({ gone: null }))],
  ])('fails closed on %s: the drawn picture takes no input and holds no text, the stored copy goes, and a fresh read starts', async (_what, answer) => {
    const { result } = await drawn()
    const plain = vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => !(c[1] as { goneSince?: string } | undefined)?.goneSince).length
    vi.mocked(api.memoryGraphOverview).mockImplementationOnce((() => answer()) as never).mockReturnValue(new Promise(() => {}) as never)
    let ids: string[] | null | undefined = []
    await act(async () => { ids = await result.current.checkGone() })
    expect(ids).toBeNull()
    expect(result.current.picture?.ids).toEqual([A, B])
    expect(result.current.answering).toBeNull()
    expect(result.current.liveDetails()?.size).toBe(0)
    expect(result.current.drops).toBe(0)
    expect(await loadPicture('s')).toBeNull()
    // The fresh read asked its own overview, with no token.
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => !(c[1] as { goneSince?: string } | undefined)?.goneSince).length).toBe(plain + 1)
  })

  it('a check the server cannot answer while a read runs stops that read and starts a fresh one; the old answer draws nothing', async () => {
    // A read begun before the check (the unseen read at open): its overview came before
    // the check, so its answer is not trusted either.
    let land: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphNodes).mockReset().mockReturnValueOnce(new Promise(r => { land = r }) as never)
    const { result } = await drawn()
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1))
    holdTiles()
    const plain = () => vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => !(c[1] as { goneSince?: string } | undefined)?.goneSince).length
    const before = plain()
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(ready({ gone: null }) as never)
    await act(async () => { expect(await result.current.checkGone()).toBeNull() })
    expect(plain()).toBe(before + 1)
    const swaps = result.current.swapStamp()
    await act(async () => { land({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null }) })
    // The old read's answer swaps nothing in: the drawn picture stays as it was, taking no input.
    expect(result.current.swapStamp()).toBe(swaps)
    expect(result.current.answering).toBeNull()
  })

  it('a person\'s Refresh stopped by a check the server cannot answer goes on as theirs: reconciled first, its bar shown', async () => {
    const { result } = await drawn()
    holdTiles()
    act(() => { result.current.refresh({ reconcile: true }) })
    await waitFor(() => expect(result.current.refreshing).toBe(true))
    const reconciles = () => vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => (c[1] as { reconcile?: boolean } | undefined)?.reconcile).length
    const before = reconciles()
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(ready({ gone: null }) as never)
    await act(async () => { expect(await result.current.checkGone()).toBeNull() })
    expect(result.current.picture?.ids).toEqual([A, B])
    expect(result.current.refreshing).toBe(true)
    await waitFor(() => expect(reconciles()).toBe(before + 1))
  })

  it('a memory a check names that the picture does not hold is kept out of a read begun before the check', async () => {
    const C = gid(3)
    // A read begun before the check (the unseen read at open), whose answer holds C.
    let land: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphNodes).mockReset().mockReturnValueOnce(new Promise(r => { land = r }) as never)
    const { result } = await drawn()
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1))
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(ready({ gone: [C], gone_at: 'G2' }) as never)
    await act(async () => { await result.current.checkGone() })
    // The read started after the check is the server's answer, which no longer holds C.
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null } as never)
    await act(async () => { land({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5), NODE(C, 0.7)], cursor: null }) })
    await waitFor(() => expect(result.current.swapStamp()).toBeGreaterThan(0))
    expect(result.current.picture?.ids).toEqual([A, B])
    expect(await loadPicture('s').then(p => p?.ids)).toEqual([A, B])
  })

  it('a memory written again under the key of one a check named is drawn by the next read', async () => {
    // The read at open lands first, so the Refresh below starts a read of its own.
    const { result } = await drawn(false)
    await waitFor(() => expect(result.current.swapStamp()).toBeGreaterThan(0))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: [B], gone_at: 'G2' }) as never)
    await act(async () => { await result.current.checkGone() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A]))
    // B is set again: same key, so the same graph id. A read started after the check returns it.
    await waitFor(() => expect(result.current.refreshing).toBe(false))
    act(() => { result.current.refresh() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    // Forgotten again: hidden again, and the next read that still returns it
    // (begun before this check) does not draw it.
    let land: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphNodes).mockReturnValueOnce(new Promise(r => { land = r }) as never)
    const asked = vi.mocked(api.memoryGraphNodes).mock.calls.length
    act(() => { result.current.refresh() })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(asked + 1))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: [B], gone_at: 'G3' }) as never)
    holdTiles()
    await act(async () => { await result.current.checkGone() })
    expect(result.current.picture?.ids).toEqual([A])
    await act(async () => { land({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null }) })
    expect(result.current.picture?.ids).toEqual([A])
  })

  it('takes a gone list of many memories out in one pass and one redraw', async () => {
    const { result } = await drawn()
    const before = result.current.forgets
    // The two the picture holds, and a thousand more the store forgot.
    const many = [A, B, ...Array.from({ length: 1000 }, (_v, i) => gid(100 + i))]
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: many, gone_at: 'G2' }) as never)
    holdTiles()
    const pictures = new Set<unknown>()
    const seen = renderHook(() => { const p = useGraphPicture('s', { now: () => 5000 }); pictures.add(p.picture); return p }, { wrapper: wrapper() })
    pictures.clear()
    await act(async () => { await result.current.checkGone() })
    expect(result.current.picture?.ids).toEqual([])
    expect(result.current.forgets).toBe(before + 1)
    // One new picture, not one per memory.
    expect(pictures.size).toBe(1)
    seen.unmount()
  })

  it('a stored copy is drawn but answers no input until its first check answers', async () => {
    await savePicture(picture('s', { savedAt: 5000, goneAt: 'G0' }))
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphOverview).mockReturnValue(new Promise(r => { answer = r }) as never)
    const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    expect(result.current.answering).toBeNull()
    const check = act(async () => { await result.current.checkGone() })
    await act(async () => { answer(ready({ gone: [], gone_at: 'G1' })) })
    await check
    expect(result.current.answering?.ids).toEqual([A, B])
  })

  it('a second check in a row the server cannot answer, on the fresh read a drop started, ends with the load error: no third read', async () => {
    const { result } = await drawn()
    const plain = () => vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => !(c[1] as { goneSince?: string } | undefined)?.goneSince).length
    const before = plain()
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
      o?.goneSince ? Promise.resolve(ready({ gone: null })) : Promise.resolve(ready())) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null } as never)
    await act(async () => { expect(await result.current.checkGone()).toBeNull() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    expect(plain()).toBe(before + 1)
    await act(async () => { expect(await result.current.checkGone()).toBeNull() })
    expect(result.current.picture).toBeNull()
    expect(result.current.error).toBeTruthy()
    expect(result.current.refreshing).toBe(false)
    expect(plain()).toBe(before + 1)
  })

  it('moves `checks` on each picture a read swaps in, so the tab checks it at once', async () => {
    const { result } = await drawn(false)
    const checks = result.current.checks
    act(() => { result.current.refresh() })
    await waitFor(() => expect(result.current.checks).toBe(checks + 1))
  })

  it('shows the load error with Retry only when the fresh read after a failed check fails too; the picture stays drawn', async () => {
    await savePicture(picture('s', { savedAt: 5000, goneAt: 'G0' }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready() as never)
    vi.mocked(api.memoryGraphNodes).mockReturnValueOnce(new Promise(() => {}) as never)
    // One clock for every render, as the page's own (Date.now): the open's effect runs once.
    const now = () => 5000
    const { result } = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
      o?.goneSince ? Promise.resolve(ready({ gone: null })) : Promise.reject(new TypeError('Failed to fetch'))) as never)
    await act(async () => { await result.current.checkGone() })
    await waitFor(() => expect(result.current.error).toBeTruthy())
    expect(result.current.picture?.ids).toEqual([A, B])
    expect(result.current.answering).toBeNull()
  })

  it('a refusal (403) ends as any refused read does: nothing kept, the refusal shown', async () => {
    const { result } = await drawn()
    vi.mocked(api.memoryGraphOverview).mockRejectedValue(new ApiError(403, 'owner authorization required', '{"code":"owner_only"}'))
    await act(async () => { expect(await result.current.checkGone()).toBeNull() })
    expect(result.current.picture).toBeNull()
    expect(result.current.error).toBeTruthy()
    expect(await loadPicture('s')).toBeNull()
  })

  it('a reply that lands after a read swapped in a new picture checks that picture again, from its own token', async () => {
    const { result } = await drawn(false)
    await waitFor(() => expect(result.current.picture?.goneAt).toBe('G1'))
    let late: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphOverview).mockImplementationOnce((() => new Promise(r => { late = r })) as never)
    let checked: Promise<string[] | null | undefined> = Promise.resolve(undefined)
    act(() => { checked = result.current.checkGone() })
    // A Refresh brings a new picture (token G5) while the check waits.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ totals: { fact: 2 }, gone_at: 'G5' }) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', cursor: null, nodes: [{ id: A, kind: 'fact', x: 0, y: 0, cluster: 0, weight: 1 }, { id: B, kind: 'fact', x: 0.5, y: 0.5, cluster: 0, weight: 1 }] } as never)
    act(() => result.current.refresh())
    await waitFor(() => expect(result.current.picture?.goneAt).toBe('G5'))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ gone: [B], gone_at: 'G6' }) as never)
    await act(async () => { late(ready({ gone: [], gone_at: 'G1' })); await checked })
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.at(-1)).toEqual(['s', { goneSince: 'G5' }])
    expect(result.current.picture?.ids).toEqual([A])
  })

  it('asks nothing for a picture an older gateway sent with no token', async () => {
    await savePicture(picture('s', { savedAt: 5000 }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready() as never)
    // The unseen read at open is held: the picture stays the stored one, with no token.
    vi.mocked(api.memoryGraphNodes).mockReturnValueOnce(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture).not.toBeNull())
    const calls = vi.mocked(api.memoryGraphOverview).mock.calls.length
    await act(async () => { expect(await result.current.checkGone()).toBeUndefined() })
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.length).toBe(calls)
  })

  it('a read records the overview token with its picture', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(ready({ totals: { fact: 1 }, gone_at: 'G7' }) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', cursor: null, nodes: [{ id: A, kind: 'fact', x: 0, y: 0, cluster: 0, weight: 1 }] } as never)
    expect((await readPicture('s')).picture.goneAt).toBe('G7')
  })
})

describe('one writer of what is drawn', () => {
  it('sets and deletes a picture only in commit and invalidate (the test reset aside)', () => {
    const src = readFileSync(join(process.cwd(), 'src', 'pages', 'overview', 'memoryGraph', 'useGraphPicture.ts'), 'utf8')
    const body = (name: string) => {
      const at = src.indexOf(`function ${name}(`)
      expect(at).toBeGreaterThan(-1)
      return src.slice(at, src.indexOf('\n}\n', at))
    }
    const writes = (text: string) => (text.match(/\bpictures\s*\.\s*(set|delete)\s*\(/g) ?? []).length
    expect(writes(src)).toBe(writes(body('commit')) + writes(body('invalidate')))
    expect(writes(body('commit'))).toBe(1)
    expect(writes(body('invalidate'))).toBe(1)
    // No other name for the map, and no clear outside the test reset.
    expect(src.match(/=\s*pictures\b(?!\.)/g)).toBeNull()
    expect((src.match(/\bpictures\s*\.\s*clear\s*\(/g) ?? []).length).toBe((body('__resetGraphPicturesForTests').match(/pictures\.clear\(/g) ?? []).length)
  })
})
