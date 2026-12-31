import { beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n/all'

// The composer's app boxes are mounted by a startup app, not by a click. A
// chunk of theirs that fails to load must not reload the page (main.tsx asks
// isUnpromptedChunkError); the part shows its own failure notice instead.
const chunk = vi.hoisted(() => {
  const state = {
    fail: false,
    /** Runs as the failing import fails, while main.tsx would ask whether to reload. */
    onFail: null as null | (() => void),
    factory: (mod: Record<string, unknown>) => {
      if (state.fail) { state.onFail?.(); throw new TypeError('Importing a module script failed.') }
      return mod
    },
  }
  return state
})
vi.mock('../components/chat-input/AppComposerSpots', () => chunk.factory({ default: () => <div>app boxes</div> }))
// An app page's guide loads beside what the person typed in the app.
vi.mock('../guide/PageGuide', () => chunk.factory({ default: () => <div>page guide</div> }))

// The real loader, with the options each chunk is registered with kept for a test below.
const registered = vi.hoisted(() => [] as { chunk: RegExp; loadError: () => Error }[])
vi.mock('../lib/speculativeChunkLoad', async importOriginal => {
  const real = await importOriginal<typeof import('../lib/speculativeChunkLoad')>()
  return {
    speculativeChunkLoad: (importChunk: () => Promise<unknown>, opts: { chunk: RegExp; loadError: () => Error }) => {
      registered.push(opts)
      return real.speculativeChunkLoad(importChunk, opts)
    },
  }
})

type Load = typeof import('../components/unpromptedChunkLoads')
let load: Load

beforeEach(async () => {
  vi.resetModules()
  registered.length = 0
  vi.doMock('../components/chat-input/AppComposerSpots', () => chunk.factory({ default: () => <div>app boxes</div> }))
  vi.doMock('../guide/PageGuide', () => chunk.factory({ default: () => <div>page guide</div> }))
  chunk.fail = false
  chunk.onFail = null
  load = await import('../components/unpromptedChunkLoads')
})

const spotsError = new Error('Failed to fetch dynamically imported module: http://x/assets/AppComposerSpots-AbC123.js')
const otherError = new Error('Failed to fetch dynamically imported module: http://x/assets/AppPage-Zz9.js')

describe('parts mounted unasked', () => {
  it('a failed chunk of it is one main.tsx does not reload for', async () => {
    chunk.fail = true
    const seen: boolean[] = []
    chunk.onFail = () => { seen.push(load.isUnpromptedChunkError(spotsError), load.isUnpromptedChunkError(otherError)) }
    await expect(load.loadAppComposerSpots()).rejects.toThrow()
    expect(seen).toEqual([true, false])
    expect(load.isUnpromptedChunkError(spotsError)).toBe(false) // settled
  })

  it('registers the chunk by its own file name, with an error that names it', () => {
    expect(registered.length).toBeGreaterThan(0)
    const spots = registered.find(opts => opts.chunk.test(spotsError.message))
    expect(spots).toBeDefined()
    expect(spots?.chunk.test(otherError.message)).toBe(false)
    expect(spots?.loadError().message).toMatch(/composer/)
  })

  it('loads the part once it is asked for', async () => {
    await expect(load.loadAppComposerSpots()).resolves.toHaveProperty('default')
  })
})

const guideError = new Error('Failed to fetch dynamically imported module: http://x/assets/PageGuide-AbC123.js')
const guideCssError = new Error('Unable to preload CSS for /assets/PageGuide-AbC123.css')
const urlLessError = new TypeError('Importing a module script failed.')

describe("an app page's guide", () => {
  it('a failed chunk of it is one main.tsx does not reload for, with or without a URL', async () => {
    chunk.fail = true
    const seen: boolean[] = []
    chunk.onFail = () => {
      seen.push(load.isUnpromptedChunkError(guideError), load.isUnpromptedChunkError(urlLessError), load.isUnpromptedChunkError(otherError))
    }
    await expect(load.loadPageGuide()).rejects.toThrow()
    expect(seen).toEqual([true, true, false])
    expect(load.isUnpromptedChunkError(guideError)).toBe(false) // settled
    expect(load.isUnpromptedChunkError(urlLessError)).toBe(false)
  })

  it('registers the chunk by its own file name only', () => {
    const guide = registered.find(opts => opts.chunk.test(guideError.message))
    expect(guide).toBeDefined()
    expect(guide?.chunk.test(guideCssError.message)).toBe(true)
    expect(guide?.chunk.test('Failed to fetch dynamically imported module: http://x/assets/PermissionGuidePage-AbC123.js')).toBe(false)
    expect(guide?.chunk.test(spotsError.message)).toBe(false)
    expect(guide?.loadError().message).toMatch(/guide/)
  })

  it('loads the guide once it is started, and the load after a failure tries again', async () => {
    chunk.fail = true
    await expect(load.loadPageGuide()).rejects.toThrow()
    chunk.fail = false
    await expect(load.loadPageGuide()).resolves.toHaveProperty('default')
  })
})
