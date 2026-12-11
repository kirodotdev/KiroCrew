/**
 * A small in-memory IndexedDB with the async request / transaction-complete
 * shape `pictureStore.ts` relies on (the stand-in customSoundFiles.test.ts uses).
 */
type Handler = (() => void) | null
export function fakeIndexedDb() {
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
