/**
 * The memory graph's stored picture: the record kept in the browser (its check,
 * its bounds, who it belongs to), the one bar's value, and the hook's refresh
 * (one at a time, on a timer, never on a store change).
 *
 * IndexedDB is the small in-memory stand-in customSoundFiles.test.ts uses, with
 * the async request / transaction-complete shape the module relies on.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', () => ({ api: { memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphDots: vi.fn() } }))

import { api } from '../api/client'
import { PICTURE_VERSION, barValue, checkPicture, readPicture, type Picture } from '../pages/overview/memoryGraph/graphPicture'
import { PAGE_ROWS } from '../pages/overview/memoryGraph/nodeCache'
import { MAX_BYTES, MAX_PICTURES, __resetPictureStoreForTests, keepPicturesOf, loadPicture, pictureKey, savePicture } from '../pages/overview/memoryGraph/pictureStore'
import { __resetGraphPicturesForTests, __startTimedForTests, useGraphPicture } from '../pages/overview/memoryGraph/useGraphPicture'

type Handler = (() => void) | null
function fakeIndexedDb() {
  const data = new Map<IDBValidKey, unknown>()
  const later = (fn: () => void) => setTimeout(fn, 0)
  // As IndexedDB does, transactions on the store run one after another: a
  // transaction's requests wait until the one before it has completed.
  let queue: Promise<void> = Promise.resolve()
  const db = {
    createObjectStore: vi.fn(),
    transaction: () => {
      const tx = { oncomplete: null as Handler, onerror: null as Handler, onabort: null as Handler, objectStore: null as unknown }
      const turn = queue
      let finished!: () => void
      const mine = new Promise<void>(r => { finished = r })
      queue = turn.then(() => mine)
      // The transaction completes once no request is pending after the last
      // answer, so requests chained in success handlers share it.
      let pending = 0
      let done = false
      const settle = () => later(() => { if (!pending && !done) { done = true; tx.oncomplete?.(); finished() } })
      const request = (apply: () => unknown) => {
        const req = { result: undefined as unknown, onsuccess: null as Handler, onerror: null as Handler }
        pending++
        void turn.then(() => later(() => { req.result = apply(); pending--; req.onsuccess?.(); settle() }))
        return req
      }
      void turn.then(settle)
      tx.objectStore = () => ({
        put: (v: unknown, k: IDBValidKey) => request(() => { data.set(k, structuredClone(v)); return k }),
        get: (k: IDBValidKey) => request(() => structuredClone(data.get(k))),
        delete: (k: IDBValidKey) => request(() => { data.delete(k) }),
        clear: () => request(() => { data.clear() }),
      })
      return tx
    },
  }
  const factory = {
    open: () => {
      const req = { result: db, onsuccess: null as Handler, onerror: null as Handler, onupgradeneeded: null as Handler, onblocked: null as Handler }
      later(() => { req.onupgradeneeded?.(); req.onsuccess?.() })
      return req
    },
  }
  return { factory, data }
}

const original = globalThis.indexedDB
let idb: ReturnType<typeof fakeIndexedDb>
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
const picture = (user: string, store: string, over: Partial<Picture> = {}): Picture => ({
  v: PICTURE_VERSION, user, store, savedAt: 1000, layout: 'B1.0', revision: 'R1', bounds: [-1, -1, 1, 1],
  totals: { fact: 2 }, topics: [{ id: 0, x: 0, y: 0, r: 1, count: 2 }], ids: [A, B],
  kinds: Uint8Array.from([1, 1]), xs: Float64Array.from([0, 0.5]), ys: Float64Array.from([0, 0.5]),
  clusters: Int32Array.from([0, 0]), weights: Float64Array.from([1, 1]), ...over,
})

describe('what is read back from the browser is checked', () => {
  it('takes a well-formed record of the same person, store and version', () => {
    const p = picture('u1', 's')
    expect(checkPicture(structuredClone(p), 'u1', 's')).not.toBeNull()
  })
  it.each([
    ['another person', (p: Picture) => p, 'u2', 's'],
    ['another store', (p: Picture) => p, 'u1', 't'],
    ['another version', (p: Picture) => ({ ...p, v: 99 }), 'u1', 's'],
    ['a short place column', (p: Picture) => ({ ...p, xs: Float64Array.from([0]) }), 'u1', 's'],
    ['a kind out of range', (p: Picture) => ({ ...p, kinds: Uint8Array.from([1, 7]) }), 'u1', 's'],
    ['a topic with text where a number goes', (p: Picture) => ({ ...p, topics: [{ id: 0, x: 0, y: 0, r: 1, count: 'x' }] }), 'u1', 's'],
    ['not an object', () => 'picture', 'u1', 's'],
    ['a readable id (a version-1 fact key)', (p: Picture) => ({ ...p, ids: [A, 'user.prefers_tea'] }), 'u1', 's'],
    ['the same id twice', (p: Picture) => ({ ...p, ids: [A, A] }), 'u1', 's'],
    ['bounds out of order', (p: Picture) => ({ ...p, bounds: [1, -1, -1, 1] }), 'u1', 's'],
    ['a place that is not a number', (p: Picture) => ({ ...p, xs: Float64Array.from([0, NaN]) }), 'u1', 's'],
    ['a weight that is not finite', (p: Picture) => ({ ...p, weights: Float64Array.from([1, Infinity]) }), 'u1', 's'],
  ])('drops %s', (_what, mangle, user, store) => {
    expect(checkPicture(mangle(picture('u1', 's')) as never, user, store)).toBeNull()
  })
  it('stores no memory text and no topic name', () => {
    const fields = Object.keys(picture('u1', 's')).sort()
    expect(fields).toEqual(['bounds', 'clusters', 'ids', 'kinds', 'layout', 'revision', 'savedAt', 'store', 'topics', 'totals', 'user', 'v', 'weights', 'xs', 'ys'])
    expect(Object.keys(picture('u1', 's').topics[0]).sort()).toEqual(['count', 'id', 'r', 'x', 'y'])
  })
})

describe('the browser store', () => {
  it('keeps one record per person and store, and a malformed one is deleted, never drawn', async () => {
    await savePicture(picture('u1', 's'))
    await savePicture(picture('u1', 't', { savedAt: 2000 }))
    expect((await loadPicture('u1', 's'))?.store).toBe('s')
    expect((await loadPicture('u1', 't'))?.store).toBe('t')
    idb.data.set(pictureKey('u1', 's'), { ...picture('u1', 's'), v: 0 })
    expect(await loadPicture('u1', 's')).toBeNull()
    expect(idb.data.has(pictureKey('u1', 's'))).toBe(false)
  })
  it('drops every record when another person reads or writes', async () => {
    await savePicture(picture('u1', 's'))
    await savePicture(picture('u1', 't'))
    expect(await loadPicture('u2', 's')).toBeNull()
    expect([...idb.data.keys()].filter(k => k !== '__index__')).toEqual([])
  })
  it('drops every version-1 record (readable fact keys) on the first read', async () => {
    const key = pictureKey('u1', 's')
    idb.data.set('__index__', { owner: 'u1', entries: [{ key, savedAt: 1, bytes: 1 }] })
    idb.data.set(key, { ...picture('u1', 's'), v: 1, ids: ['user.prefers_tea', 'user.b'] })
    expect(await loadPicture('u1', 's')).toBeNull()
    expect(idb.data.has(key)).toBe(false)
  })
  it('when the dashboard learns who is signed in, only another person\'s records go', async () => {
    await savePicture(picture('u1', 's'))
    await keepPicturesOf('u1')
    expect((await loadPicture('u1', 's'))?.store).toBe('s')
    await keepPicturesOf('u2')
    expect([...idb.data.keys()].filter(k => k !== '__index__')).toEqual([])
  })
  it('two saves at once (two browser tabs) both keep their index entry', async () => {
    await Promise.all([savePicture(picture('u1', 's')), savePicture(picture('u1', 't', { savedAt: 2000 }))])
    expect((await loadPicture('u1', 's'))?.store).toBe('s')
    expect((await loadPicture('u1', 't'))?.store).toBe('t')
  })
  it('keeps at most MAX_PICTURES stores, the oldest going first', async () => {
    for (let i = 0; i <= MAX_PICTURES; i++) await savePicture(picture('u1', `s${i}`, { savedAt: 1000 + i }))
    expect(await loadPicture('u1', 's0')).toBeNull()
    expect((await loadPicture('u1', 's1'))?.store).toBe('s1')
    expect((await loadPicture('u1', `s${MAX_PICTURES}`))?.store).toBe(`s${MAX_PICTURES}`)
  })
  it('keeps the total under MAX_BYTES, the oldest going first', async () => {
    // Each record a little over half of MAX_BYTES (pictureBytes: 63 bytes an id).
    const ids = Array.from({ length: Math.floor(MAX_BYTES / 110) }, (_, i) => gid(i))
    const big = (store: string, savedAt: number) => picture('u1', store, {
      savedAt, ids, kinds: new Uint8Array(ids.length), xs: new Float64Array(ids.length), ys: new Float64Array(ids.length),
      clusters: new Int32Array(ids.length), weights: new Float64Array(ids.length),
    })
    await savePicture(big('a', 1)); await savePicture(big('b', 2)); await savePicture(big('c', 3))
    expect(await loadPicture('u1', 'a')).toBeNull()
    expect((await loadPicture('u1', 'c'))?.store).toBe('c')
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
  ] as const)('%s: the stored record holds only opaque ids and numbers', async (_what, count, route) => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(count) as never)
    vi.mocked(api[route]).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [row(0, A), row(1, B)], cursor: null } as never)
    const { picture: read } = await readPicture('s', 'u1')
    await savePicture(read)
    expect(idb.data.has(pictureKey('u1', 's'))).toBe(true)
    const blob = stored()
    for (const w of WORDS) expect(blob).not.toContain(w)
  })

  it("an older gateway's readable ids are never written", async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(2) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [row(0, 'user.wombat_lantern_0'), row(1, B)], cursor: null } as never)
    const { picture: read } = await readPicture('s', 'u1')
    await savePicture(read)
    expect(idb.data.has(pictureKey('u1', 's'))).toBe(false)
    expect(stored()).not.toContain('wombat')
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
    await readPicture('s', 'u1', { onProgress: p => seen.push({ pages: p.pages, total: p.total }) })
    const tiles = seen[0].total
    expect(tiles).toBeGreaterThan(1)
    expect(seen.every(p => p.total === tiles && p.pages <= tiles)).toBe(true)
    expect(seen.map(p => p.pages)).toEqual(Array.from({ length: tiles + 1 }, (_, i) => i))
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

/** `undefined`: /api/auth/me has not answered; `null`: it answered naming nobody (a 5xx). */
function wrapper(user: string | null | undefined) {
  // Kept as the refresh scheduler keeps it in the app (gcTime Infinity): the graph's read adds no observer.
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
  if (user !== undefined) client.setQueryData(['auth-me'], user ? { user_id: user } : null)
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe('the picture hook', () => {
  beforeEach(() => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [NODE(A, 0), NODE(B, 0.5)], cursor: null } as never)
  })

  it('paints a stored record with no request made, and the names arrive with one overview', async () => {
    // Read just now: no refresh is due yet (an older record starts one at once).
    await savePicture(picture('u1', 's', { savedAt: 5000 }))
    vi.mocked(api.memoryGraphOverview).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper('u1') })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    expect(api.memoryGraphNodes).not.toHaveBeenCalled()
    expect(api.memoryGraphDots).not.toHaveBeenCalled()
    // The topic has no name until the overview answers: names are never stored.
    expect(result.current.overview?.clusters?.[0].label).toBeNull()
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(1)
  })

  it('asks for the names once: a remount with the names in reads nothing', async () => {
    await savePicture(picture('u1', 's', { savedAt: 5000 }))
    const now = () => 5000
    const first = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper('u1') })
    await waitFor(() => expect(first.result.current.overview?.clusters?.[0].label).toBe('topic'))
    first.unmount()
    const again = renderHook(() => useGraphPicture('s', { now }), { wrapper: wrapper('u1') })
    // One whole round of the browser's store: anything the remount started has run.
    await act(async () => { await loadPicture('u1', 's') })
    expect(again.result.current.overview?.clusters?.[0].label).toBe('topic')
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(1)
    expect(api.memoryGraphNodes).not.toHaveBeenCalled()
  })

  it("never draws another person's record of the same store", async () => {
    await savePicture(picture('u1', 's'))
    vi.mocked(api.memoryGraphOverview).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u2') })
    await waitFor(() => expect(result.current.looking).toBe(false))
    expect(result.current.picture).toBeNull()
    expect(result.current.waiting).toBe(true)
  })

  it("reads who is signed in without taking over the scheduler's /api/auth/me read", async () => {
    await savePicture(picture('u1', 's', { savedAt: 5000 }))
    vi.mocked(api.memoryGraphOverview).mockReturnValue(new Promise(() => {}) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const askMe = vi.fn(async () => ({ user_id: 'u1' }))
    const Wrap = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    // The scheduler's read mounts first, as it does in the app; the graph's comes after.
    const { result } = renderHook(() => {
      useQuery({ queryKey: ['auth-me'], queryFn: askMe, staleTime: Infinity })
      return useGraphPicture('s', { now: () => 5000 })
    }, { wrapper: Wrap })
    // The person the scheduler's read names reaches the graph.
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    // An invalidation (after a refresh) still runs the scheduler's own read.
    await act(async () => { await client.invalidateQueries({ queryKey: ['auth-me'] }) })
    expect(askMe).toHaveBeenCalledTimes(2)
    expect(client.getQueryState(['auth-me'])?.status).toBe('success')
  })

  it('starts one read on refresh, a second press while it runs starts none, and swaps it in whole', async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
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

  it('reads again when its timer comes due on the injected clock, not before', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    let clock = 0
    const now = () => clock
    const { result } = renderHook(() => useGraphPicture('s', { now, every: 600_000 }), { wrapper: wrapper('u1') })
    for (let i = 0; i < 20 && !result.current.picture; i++) await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(result.current.picture?.savedAt).toBe(0)
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    clock = 599_000
    await act(async () => { await vi.advanceTimersByTimeAsync(599_000) })
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(reads)
    clock = 600_001
    await act(async () => { await vi.advanceTimersByTimeAsync(1_001) })
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(reads + 1)
  })

  /** The hook over a stored picture read at 0, on an injected clock: its timed read comes due at `every`. */
  async function timedRead(answer: () => void = () => { vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never) }) {
    await savePicture(picture('u1', 's', { savedAt: 0 }))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const clock = { now: 0 }
    const view = renderHook(() => useGraphPicture('s', { now: () => clock.now, every: 600_000 }), { wrapper: wrapper('u1') })
    for (let i = 0; i < 20 && !view.result.current.picture; i++) await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    answer()
    clock.now = 600_001
    await act(async () => { await vi.advanceTimersByTimeAsync(600_001) })
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
    return { ...view, clock }
  }

  it('a timed read over a drawn picture shows no bar; a press during it shows it and starts no second read', async () => {
    const { result } = await timedRead()
    expect(result.current.refreshing).toBe(false)
    expect(result.current.bar).toBeNull()
    act(() => { result.current.refresh() })
    expect(result.current.refreshing).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('a failed timed read keeps the picture and reports its error, with no bar', async () => {
    const { result } = await timedRead(() => { vi.mocked(api.memoryGraphNodes).mockRejectedValue(new Error('offline')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    expect(result.current.picture).not.toBeNull()
    expect(result.current.error).toBeTruthy()
    expect(result.current.refreshing).toBe(false)
    expect(result.current.bar).toBeNull()
  })

  it('a timed read asks the server to reconcile, so a Refresh during it starts no second read', async () => {
    const { result } = await timedRead()
    expect(api.memoryGraphOverview).toHaveBeenLastCalledWith('s', { reconcile: true })
    act(() => { result.current.refresh({ reconcile: true }) })
    expect(result.current.refreshing).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('a Refresh during a read that does not reconcile replaces it with one that does', async () => {
    // The first read of a store with nothing stored does not reconcile.
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1))
    expect(api.memoryGraphOverview).toHaveBeenLastCalledWith('s')
    act(() => { result.current.refresh({ reconcile: true }) })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2))
    expect(api.memoryGraphOverview).toHaveBeenLastCalledWith('s', { reconcile: true })
  })

  it('a timed read that failed keeps the picture, and the timer reads again `every` later', async () => {
    const { result, clock } = await timedRead(() => { vi.mocked(api.memoryGraphNodes).mockRejectedValueOnce(new Error('down')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(result.current.error).toBeTruthy()
    expect(result.current.picture?.ids).toEqual([A, B])
    clock.now = 1_200_000
    await act(async () => { await vi.advanceTimersByTimeAsync(599_000) })
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
    clock.now = 1_200_002
    await act(async () => { await vi.advanceTimersByTimeAsync(1_002) })
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['a timed read of the same revision keeps them', false, 'R1', true],
    ['a timed read whose revision moved drops them', false, 'R2', false],
    ['a Refresh drops them', true, 'R1', false],
  ] as const)('titles read for views: %s', async (_what, asked, revision, kept) => {
    // A store of more than a page: its picture comes from dots pages, with no titles.
    const big = { ...OVERVIEW, totals: { fact: PAGE_ROWS + 1 } }
    const dot = (id: string, x: number) => ({ id, kind: 'fact', x, y: 0, cluster: 0, weight: 1 })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...big, revision: 'R1' } as never)
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: [dot(A, 0), dot(B, 0.5)], cursor: null } as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    act(() => { result.current.addDetails([{ ...NODE(A, 0), label: 'read for a view' }], result.current.forgetStamp()) })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...big, revision } as never)
    const before = result.current.picture
    act(() => { if (asked) result.current.refresh(); else __startTimedForTests('s', 'u1') })
    await waitFor(() => expect(result.current.picture).not.toBe(before))
    expect(result.current.details?.get(A)?.label === 'read for a view').toBe(kept)
  })

  it("leaves a forgotten memory's topic unnamed until the next read", async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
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
      const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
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
      const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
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
      expect(result.current.details?.get(A)?.label).toBe('A edited')
    })

    it("path 2, the names for a kept picture: asked before the forget, they are not taken and are asked again", async () => {
      await savePicture(picture('u1', 's', { savedAt: 5000 }))
      let answer: (v: unknown) => void = () => {}
      vi.mocked(api.memoryGraphOverview).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
      const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper('u1') })
      await waitFor(() => expect(api.memoryGraphOverview).toHaveBeenCalledTimes(1))
      act(() => { result.current.forget(A) })
      afterForget()
      await act(async () => { answer(OVERVIEW) })
      await waitFor(() => expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2))
      await act(async () => {})
      expect(result.current.overview?.clusters?.[0].label).toBeNull()
    })

    it("a kept picture's names that cannot be read say so, and the picture stays", async () => {
      await savePicture(picture('u1', 's', { savedAt: 5000 }))
      vi.mocked(api.memoryGraphOverview).mockRejectedValueOnce(new Error('names refused'))
      const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper('u1') })
      await waitFor(() => expect((result.current.error as Error | null)?.message).toBe('names refused'))
      expect(result.current.picture?.ids).toEqual([A, B])
    })

    it('path 3, the kept picture: looked up before the forget, it is not drawn, and the forget drops what was kept', async () => {
      await savePicture(picture('u1', 's', { savedAt: 5000 }))
      afterForget()
      const { result } = renderHook(() => useGraphPicture('s', { now: () => 5000 }), { wrapper: wrapper('u1') })
      // The look at the browser's store has started; the forget lands before it answers.
      act(() => { result.current.forget(A) })
      await waitFor(() => expect(result.current.picture?.ids).toEqual([B]))
      expect(result.current.overview?.clusters?.[0].label).toBeNull()
      expect(await loadPicture('u1', 's')).not.toHaveProperty('ids', [A, B])
    })
  })

  it('takes a forgotten memory out of the picture, and drops what the browser kept for the store', async () => {
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    act(() => { result.current.forget(A) })
    expect(result.current.picture?.ids).toEqual([B])
    expect(result.current.overview?.totals?.fact).toBe(1)
    // What the browser kept for this store goes with the forget; the next read keeps the store anew.
    await waitFor(async () => expect(await loadPicture('u1', 's')).toBeNull())
  })

  it.each([
    ['has not answered', undefined],
    ['answered naming nobody (a 5xx, a refresh that failed)', null],
  ] as const)('while who is signed in %s: nothing is read, dropped or shown as loading', async (_what, user) => {
    await savePicture(picture('u1', 's'))
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper(user) })
    // One whole round of the browser's store: a look the hook started would have answered.
    await act(async () => { expect((await loadPicture('u1', 's'))?.store).toBe('s') })
    expect(api.memoryGraphOverview).not.toHaveBeenCalled()
    expect(api.memoryGraphNodes).not.toHaveBeenCalled()
    expect(result.current.looking).toBe(true)
    expect(result.current.refreshing).toBe(false)
    act(() => { result.current.refresh() })
    expect(api.memoryGraphNodes).not.toHaveBeenCalled()
  })

  it('the loading card waits for the browser store: looking until it answers, then the first read', async () => {
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
    expect(result.current.looking).toBe(true)
    expect(api.memoryGraphOverview).not.toHaveBeenCalled()
    await waitFor(() => expect(result.current.looking).toBe(false))
    expect(result.current.refreshing).toBe(true)
  })

  it('drops every stored record when another person signs in', async () => {
    await savePicture(picture('u1', 's'))
    const first = renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u1') })
    await waitFor(() => expect(first.result.current.picture).not.toBeNull())
    first.unmount()
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    renderHook(() => useGraphPicture('s'), { wrapper: wrapper('u2') })
    await waitFor(() => expect([...idb.data.keys()].filter(k => k !== '__index__')).toEqual([]))
  })
})
