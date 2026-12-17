import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, screen } from '@testing-library/react'
import '../i18n/all'
import { renderWithProviders } from './helpers'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

// The computer-use live view and the composer's app boxes are mounted by an
// agent's frame or a startup app, not by a click. A chunk of theirs that fails
// to load must not reload the page (main.tsx asks isUnpromptedChunkError); the
// part shows its own failure notice instead.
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
vi.mock('../components/ComputerUseLiveView', () => chunk.factory({ default: () => <div>live view</div> }))
vi.mock('../components/chat-input/AppComposerSpots', () => chunk.factory({ default: () => <div>app boxes</div> }))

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
  vi.doMock('../components/ComputerUseLiveView', () => chunk.factory({ default: () => <div>live view</div> }))
  vi.doMock('../components/chat-input/AppComposerSpots', () => chunk.factory({ default: () => <div>app boxes</div> }))
  chunk.fail = false
  chunk.onFail = null
  load = await import('../components/unpromptedChunkLoads')
})

const viewError = new Error('Failed to fetch dynamically imported module: http://x/assets/ComputerUseLiveView-AbC123.js')
const spotsError = new Error('Failed to fetch dynamically imported module: http://x/assets/AppComposerSpots-AbC123.js')
const otherError = new Error('Failed to fetch dynamically imported module: http://x/assets/AppPage-Zz9.js')

describe('parts mounted unasked', () => {
  it('a failed chunk of either is one main.tsx does not reload for', async () => {
    chunk.fail = true
    const seen: boolean[] = []
    chunk.onFail = () => { seen.push(load.isUnpromptedChunkError(viewError), load.isUnpromptedChunkError(spotsError), load.isUnpromptedChunkError(otherError)) }
    await expect(load.loadComputerUseLiveView()).rejects.toThrow()
    expect(seen).toEqual([true, false, false])
    seen.length = 0
    await expect(load.loadAppComposerSpots()).rejects.toThrow()
    expect(seen).toEqual([false, true, false])
    expect(load.isUnpromptedChunkError(viewError)).toBe(false) // settled
  })

  it('registers each chunk by its own file name, with an error that names it', () => {
    const [view, spots] = registered
    expect(view.chunk.test(viewError.message)).toBe(true)
    expect(view.chunk.test(spotsError.message)).toBe(false)
    expect(spots.chunk.test(spotsError.message)).toBe(true)
    expect(view.loadError().message).toMatch(/computer-use/)
    expect(spots.loadError().message).toMatch(/composer/)
  })

  it('loads each part once it is asked for', async () => {
    await expect(load.loadComputerUseLiveView()).resolves.toHaveProperty('default')
    await expect(load.loadAppComposerSpots()).resolves.toHaveProperty('default')
  })

  it('a computer-use frame whose view fails to load shows the view\'s own notice, with Try Again', async () => {
    chunk.fail = true
    const { default: LazyComputerUseLiveView } = await import('../components/LazyComputerUseLiveView')
    renderWithProviders(<LazyComputerUseLiveView />)
    await act(async () => {
      window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data: 'QUJD', format: 'jpeg' } }))
    })
    expect(await screen.findByText("Couldn't load this preview.", {}, LAZY_ROUTE_CHUNK)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try Again' })).toBeInTheDocument()
  })
})
