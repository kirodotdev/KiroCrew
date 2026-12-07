import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

// The app registry is a 126 KB gz chunk. Hovering an app entry point starts it
// so the first open does not wait on it, and repeat hovers must not refetch.
const loads = vi.hoisted(() => {
  const counter = {
    count: 0,
    sharedModules: () => {
      counter.count += 1
      return {}
    },
  }
  return counter
})
vi.mock('../app-sdk/shared-modules', () => loads.sharedModules())
vi.mock('../components/AppIcon', () => ({ default: () => null }))

// Loaded once while the file is collected, so each test's fresh graph below
// re-runs these modules from the transform cache instead of transforming them
// inside beforeEach's timeout. Neither import loads the registry chunk.
import '../components/chat-input/ContextShelf'
import '../components/appRegistryPrefetch'

type Prefetch = typeof import('../components/appRegistryPrefetch')

let SessionControlChips: typeof import('../components/chat-input/ContextShelf').SessionControlChips
let isSpeculativeAppRegistryChunkError: Prefetch['isSpeculativeAppRegistryChunkError']
let loadAppRegistry: Prefetch['loadAppRegistry']

// The registry promise lives once per module graph, and vi.resetModules() keeps
// a mock factory's result. Each test gets a fresh graph with the registry mock
// registered again, so it starts with nothing loaded or in flight.
beforeEach(async () => {
  vi.resetModules()
  vi.doMock('../app-sdk/shared-modules', () => loads.sharedModules())
  loads.count = 0
  ;({ SessionControlChips } = await import('../components/chat-input/ContextShelf'))
  ;({ isSpeculativeAppRegistryChunkError, loadAppRegistry } = await import('../components/appRegistryPrefetch'))
})

const chunkError = new Error('Failed to fetch dynamically imported module: http://x/assets/shared-modules-AbC123.js')

// A dynamic import can take seconds on a loaded runner under coverage.
const LAZY_IMPORT_TIMEOUT = { timeout: 5000 }

describe('app registry prefetch', () => {
  it('starts on hover of a session-control chip, exactly once', async () => {
    render(
      <SessionControlChips
        sessionControls={[{ key: 'demo:ctl', label: 'Demo control' }]}
        shelfCompact={false}
        onSessionControlClick={() => {}}
      />,
    )
    expect(loads.count).toBe(0)
    const chip = screen.getByRole('button', { name: 'Demo control' })
    expect(isSpeculativeAppRegistryChunkError(chunkError)).toBe(false) // nothing in flight
    fireEvent.pointerEnter(chip)
    // While only the hover wants the chunk, its failure must not reload the
    // page (main.tsx skips the stale-chunk reload); another chunk still does.
    expect(isSpeculativeAppRegistryChunkError(chunkError)).toBe(true)
    expect(isSpeculativeAppRegistryChunkError(new Error('Failed to fetch dynamically imported module: http://x/assets/AppPage-Zz9.js'))).toBe(false)
    // The hover alone starts the dynamic import('../app-sdk/shared-modules');
    // nothing else has asked yet. The mocked factory runs once it resolves.
    await vi.waitFor(() => expect(loads.count).toBe(1), LAZY_IMPORT_TIMEOUT)
    const first = loadAppRegistry()
    // Once an open is waiting, or nothing is in flight, a failure reloads as usual.
    expect(isSpeculativeAppRegistryChunkError(chunkError)).toBe(false)
    fireEvent.pointerEnter(chip)
    fireEvent.focus(chip)
    fireEvent.pointerDown(chip)
    // Every later hover, focus, press and open joins the same load.
    expect(loadAppRegistry()).toBe(first)
    await first
    expect(loads.count).toBe(1)
  })

  it('treats a startup mount (demanded: false) as speculative, like a hover', async () => {
    const p = loadAppRegistry({ demanded: false })
    expect(isSpeculativeAppRegistryChunkError(chunkError)).toBe(true)
    loadAppRegistry() // an app the user opens joins it and may reload
    expect(isSpeculativeAppRegistryChunkError(chunkError)).toBe(false)
    await p
  })
})
