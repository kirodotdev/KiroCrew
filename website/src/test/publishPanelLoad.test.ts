import { beforeEach, describe, expect, it, vi } from 'vitest'

// The artifact page warms the publish panel's chunk at idle. A failed warm-up
// must not reload the page (main.tsx asks isSpeculativePublishPanelChunkError)
// and must not stop a later Publish from loading the panel.
const chunk = vi.hoisted(() => {
  const state = {
    imports: 0,
    fail: false,
    /** Runs as the failing import fails, while main.tsx would ask whether to reload. */
    onFail: null as null | (() => void),
    factory: () => {
      state.imports += 1
      if (state.fail) { state.onFail?.(); throw new TypeError('Importing a module script failed.') }
      return { PublishHub: () => null }
    },
  }
  return state
})
vi.mock('../components/PublishHub', () => chunk.factory())

// Loaded once while the file is collected, so each test's fresh graph below
// re-runs it from the transform cache. Importing it loads no panel chunk.
import '../components/publishPanelLoad'

type Load = typeof import('../components/publishPanelLoad')
let loadPublishPanel: Load['loadPublishPanel']
let isSpeculativePublishPanelChunkError: Load['isSpeculativePublishPanelChunkError']

// The load promise lives once per module graph; each test starts with nothing
// loaded or in flight.
beforeEach(async () => {
  vi.resetModules()
  vi.doMock('../components/PublishHub', () => chunk.factory())
  chunk.imports = 0
  chunk.fail = false
  chunk.onFail = null
  ;({ loadPublishPanel, isSpeculativePublishPanelChunkError } = await import('../components/publishPanelLoad'))
})

const chunkError = new Error('Failed to fetch dynamically imported module: http://x/assets/PublishHub-AbC123.js')

describe('publish panel load', () => {
  it('treats the idle warm-up as speculative until Publish joins it', async () => {
    expect(isSpeculativePublishPanelChunkError(chunkError)).toBe(false) // nothing in flight
    const warm = loadPublishPanel({ demanded: false })
    expect(isSpeculativePublishPanelChunkError(chunkError)).toBe(true)
    expect(isSpeculativePublishPanelChunkError(new Error('Failed to fetch dynamically imported module: http://x/assets/AppPage-Zz9.js'))).toBe(false)
    const opened = loadPublishPanel()
    expect(isSpeculativePublishPanelChunkError(chunkError)).toBe(false)
    await expect(warm).resolves.toHaveProperty('default')
    await expect(opened).resolves.toHaveProperty('default')
    expect(chunk.imports).toBe(1)
    expect(isSpeculativePublishPanelChunkError(chunkError)).toBe(false) // settled
  })

  it('a failed warm-up is not reloaded over and does not stop a later Publish from loading the panel', async () => {
    chunk.fail = true
    let speculativeAtFailure: boolean | null = null
    chunk.onFail = () => { speculativeAtFailure = isSpeculativePublishPanelChunkError(chunkError) }
    await expect(loadPublishPanel({ demanded: false })).rejects.toThrow()
    expect(speculativeAtFailure).toBe(true) // main.tsx skips its reload for it
    expect(isSpeculativePublishPanelChunkError(chunkError)).toBe(false) // settled
    chunk.fail = false
    await expect(loadPublishPanel()).resolves.toHaveProperty('default')
    expect(chunk.imports).toBe(2)
  })
})
