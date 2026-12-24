/**
 * Gives a capture page its own `localStorage`, held in memory, so the preferences it
 * seeds never replace the ones a dashboard on the same origin saved. Import it before
 * anything else: the modules after it may use storage as they load.
 */
const kept = new Map<string, string>()
const memory: Storage = {
  get length() { return kept.size },
  clear: () => kept.clear(),
  getItem: (key) => kept.get(key) ?? null,
  key: (index) => [...kept.keys()][index] ?? null,
  removeItem: (key) => { kept.delete(key) },
  setItem: (key, value) => { kept.set(key, String(value)) },
}
Object.defineProperty(window, 'localStorage', { configurable: true, value: memory })
