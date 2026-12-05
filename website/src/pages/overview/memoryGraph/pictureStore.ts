/**
 * The memory graph's stored pictures, in the browser's IndexedDB: one record per
 * signed-in person and store, so opening the Graph tab paints at once with no
 * network wait (`useGraphPicture`).
 *
 * A record holds nothing a person wrote: opaque ids (the server's keyed digests),
 * places, kinds, topics and weights, and per topic its id, place, radius and count
 * (`graphPicture.ts`, `Picture`). What is read back is checked (`checkPicture`) and
 * a record that does not check is dropped, never drawn. A different signed-in
 * person, or records of an older version, drop every record. The records are
 * bounded: at most `MAX_PICTURES` stores and `MAX_BYTES` in all; past either, the
 * oldest record goes first, quietly. Every change runs in ONE read-write
 * transaction with the index, so two browser tabs saving at once cannot lose an
 * index entry.
 */
import { PICTURE_VERSION, checkPicture, pictureBytes, type Picture } from './graphPicture'

const DB_NAME = 'kirocrew-memory-graph'
const STORE = 'pictures'
/** The record that names the person the records belong to and lists them, oldest first. */
const INDEX = '__index__'
/** Most stores kept: an owner with ten bots' stores and Global keeps them all. */
export const MAX_PICTURES = 12
/** Most bytes kept in all: about twenty stores of 25,000 memories (about 2.4 MB each). */
export const MAX_BYTES = 48 * 1024 * 1024

type IndexEntry = { key: string; savedAt: number; bytes: number }
type Index = { v: number; owner: string; entries: IndexEntry[] }

let dbPromise: Promise<IDBDatabase | null> | null = null

/** Tests: open the (fake) database again. */
export function __resetPictureStoreForTests(): void { dbPromise = null }

function openDb(): Promise<IDBDatabase | null> {
  if (dbPromise) return dbPromise
  dbPromise = new Promise<IDBDatabase | null>(resolve => {
    try {
      if (typeof indexedDB === 'undefined') { resolve(null); return }
      const req = indexedDB.open(DB_NAME, 1)
      let answered = false
      const answer = (db: IDBDatabase | null) => { answered = true; resolve(db) }
      req.onupgradeneeded = () => { req.result.createObjectStore(STORE) }
      req.onsuccess = () => {
        const db = req.result
        if (answered) { db.close(); return }
        db.onversionchange = () => { db.close(); dbPromise = null }
        db.onclose = () => { dbPromise = null }
        answer(db)
      }
      req.onerror = () => answer(null)
      req.onblocked = () => answer(null)
    } catch {
      resolve(null)
    }
  }).then(db => {
    if (!db) dbPromise = null
    return db
  })
  return dbPromise
}

/** Run `work` in one transaction: it issues requests through `get`, `put`,
 *  `del` and `clear`, chaining on their answers, and names its result with
 *  `done`. Resolves once the transaction commits; null when it cannot run or aborts. */
async function transact<T>(mode: IDBTransactionMode, work: (ops: Ops, done: (v: T) => void) => void): Promise<T | null> {
  const db = await openDb()
  if (!db) return null
  return new Promise<T | null>(resolve => {
    try {
      const tx = db.transaction(STORE, mode)
      const s = tx.objectStore(STORE)
      let value: T | null = null
      const then = <R>(req: IDBRequest<R>, next?: (r: R) => void) => { req.onsuccess = () => next?.(req.result) }
      const ops: Ops = {
        get: (k, next) => then(s.get(k) as IDBRequest<unknown>, next),
        put: (v, k, next) => then(s.put(v, k), () => next?.()),
        del: (k, next) => then(s.delete(k), () => next?.()),
        clear: next => then(s.clear(), () => next?.()),
      }
      tx.oncomplete = () => resolve(value)
      tx.onerror = () => resolve(null)
      tx.onabort = () => resolve(null)
      work(ops, v => { value = v })
    } catch {
      resolve(null)
    }
  })
}
type Ops = {
  get: (key: IDBValidKey, next: (v: unknown) => void) => void
  put: (value: unknown, key: IDBValidKey, next?: () => void) => void
  del: (key: IDBValidKey, next?: () => void) => void
  clear: (next?: () => void) => void
}

/** The record's key: the person and the store, joined by a character neither holds. */
export const pictureKey = (user: string, store: string) => [user, store].join(String.fromCharCode(0))

function checkIndex(raw: unknown): Index | null {
  if (!raw || typeof raw !== 'object') return null
  const { v, owner, entries } = raw as Partial<Index>
  if (v !== PICTURE_VERSION || typeof owner !== 'string' || !Array.isArray(entries)) return null
  const ok = entries.filter((e): e is IndexEntry => !!e && typeof e.key === 'string' && Number.isFinite(e.savedAt) && Number.isFinite(e.bytes))
  return { v, owner, entries: ok }
}

/** In one transaction: the index for `user`, every record dropped first when the
 *  index belongs to another person or an older version (or is missing or broken). */
function withIndex(ops: Ops, user: string, next: (index: Index) => void): void {
  ops.get(INDEX, raw => {
    const index = checkIndex(raw)
    if (index && index.owner === user) { next(index); return }
    ops.clear(() => next({ v: PICTURE_VERSION, owner: user, entries: [] }))
  })
}

/** Every stored picture goes (sign-out, another person signed in, or the tests). */
export async function dropAllPictures(): Promise<void> {
  await transact<true>('readwrite', (ops, done) => ops.clear(() => done(true)))
}

/** `user` signed in: every record of another person goes (the dashboard calls
 *  this when it learns who is signed in, with the graph open or not). */
export async function keepPicturesOf(user: string): Promise<void> {
  await transact<true>('readwrite', (ops, done) => withIndex(ops, user, () => done(true)))
}

/** `user`'s stored picture of `store`, checked, or null. A record that does not
 *  check (another version, a broken shape, another person or store) is deleted. */
export async function loadPicture(user: string, store: string): Promise<Picture | null> {
  const key = pictureKey(user, store)
  return transact<Picture | null>('readwrite', (ops, done) => withIndex(ops, user, index => {
    if (!index.entries.some(e => e.key === key)) { ops.put(index, INDEX, () => done(null)); return }
    ops.get(key, raw => {
      const picture = checkPicture(raw, user, store)
      if (picture) { done(picture); return }
      ops.del(key, () => ops.put({ ...index, entries: index.entries.filter(e => e.key !== key) }, INDEX, () => done(null)))
    })
  }))
}

/** Keep `picture` as its person's record of its store; past the bounds the
 *  oldest records go, this one last. One transaction for all of it. */
export async function savePicture(picture: Picture): Promise<void> {
  const key = pictureKey(picture.user, picture.store)
  const bytes = pictureBytes(picture)
  // Never write what would not be read back: an older gateway's readable ids among them.
  if (bytes > MAX_BYTES || !checkPicture(picture, picture.user, picture.store)) return
  await transact<true>('readwrite', (ops, done) => withIndex(ops, picture.user, index => {
    const entries = [...index.entries.filter(e => e.key !== key), { key, savedAt: picture.savedAt, bytes }].sort((a, b) => a.savedAt - b.savedAt)
    let total = entries.reduce((n, e) => n + e.bytes, 0)
    const gone: string[] = []
    while (entries.length > MAX_PICTURES || total > MAX_BYTES) {
      const old = entries.shift()!
      total -= old.bytes
      gone.push(old.key)
    }
    const step = () => {
      const k = gone.shift()
      if (k !== undefined) { ops.del(k, step); return }
      // An older clock than every kept record: this one went first; keep the index true.
      if (!entries.some(e => e.key === key)) { ops.put({ v: PICTURE_VERSION, owner: picture.user, entries }, INDEX, () => done(true)); return }
      ops.put(picture, key, () => ops.put({ v: PICTURE_VERSION, owner: picture.user, entries }, INDEX, () => done(true)))
    }
    step()
  }))
}

/** `user`'s stored picture of `store` goes (a memory of it was forgotten on this
 *  page: what was kept may hold its place and its topic's count). */
export async function dropPicture(user: string, store: string): Promise<void> {
  const key = pictureKey(user, store)
  await transact<true>('readwrite', (ops, done) => withIndex(ops, user, index => {
    ops.del(key, () => ops.put({ ...index, entries: index.entries.filter(e => e.key !== key) }, INDEX, () => done(true)))
  }))
}

/** The stored picture's size in the browser's store for `store`, in bytes (an estimate). */
export async function storedBytes(user: string, store: string): Promise<number | null> {
  const index = checkIndex(await transact<unknown>('readonly', (ops, done) => ops.get(INDEX, done)))
  return index?.entries.find(e => e.key === pictureKey(user, store))?.bytes ?? null
}
