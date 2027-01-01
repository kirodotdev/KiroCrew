/** The on-demand icon registry loads only for a widget that names an icon. */
import { beforeEach, describe, it, expect, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { icons } from 'lucide-react'

const registry = vi.hoisted(() => ({ load: vi.fn<() => Promise<Record<string, unknown>>>() }))
vi.mock('../app-sdk/shared-modules', () => registry.load())

// Warm the transform cache before each test imports a fresh module graph.
import '../hooks/useWidgetIconInliner'

type Hook = typeof import('../hooks/useWidgetIconInliner')
type Registry = typeof import('../components/appRegistryPrefetch')
let useWidgetIconInliner: Hook['useWidgetIconInliner']
let htmlNamesIcons: Hook['htmlNamesIcons']
let prefetch: Registry

beforeEach(async () => {
  vi.resetModules()
  registry.load.mockReset().mockImplementation(async () => {
    ;(window as unknown as { __kirocrew_modules: unknown }).__kirocrew_modules = { 'lucide-react': { icons } }
    return {}
  })
  vi.doMock('../app-sdk/shared-modules', () => registry.load())
  ;({ useWidgetIconInliner, htmlNamesIcons } = await import('../hooks/useWidgetIconInliner'))
  prefetch = await import('../components/appRegistryPrefetch')
  // main.tsx registers this loader in the dashboard.
  const { setWidgetIconRegistryLoader } = await import('../lib/widgetIconRegistry')
  setWidgetIconRegistryLoader(() => prefetch.loadAppRegistry({ demanded: false }))
})

// Every wait below rides the hook's load, which goes through the registered
// loader to `import('../app-sdk/shared-modules')`; a dynamic import can take
// seconds on a loaded runner under coverage.
const LAZY_IMPORT_TIMEOUT = { timeout: 5000 }

const chunkError = new Error('Failed to fetch dynamically imported module: http://x/assets/shared-modules-AbC123.js')

describe('useWidgetIconInliner', () => {
  it('is ready at once, with no inliner or registry load, for a widget that names no icon', () => {
    const { result } = renderHook(() => useWidgetIconInliner(false))
    expect(result.current).toEqual({ ready: true })
    expect(registry.load).not.toHaveBeenCalled()
  })

  it('waits for the icon registry, then hands back an inliner shared by mounts', async () => {
    const { result } = renderHook(() => useWidgetIconInliner(true))
    expect(result.current.ready).toBe(false)
    await waitFor(() => expect(result.current.ready).toBe(true), LAZY_IMPORT_TIMEOUT)
    expect(typeof result.current.inline).toBe('function')
    const doc = document.implementation.createHTMLDocument('')
    const root = doc.createElement('div')
    root.appendChild(doc.createRange().createContextualFragment('<i data-lucide="check"></i>'))
    result.current.inline!(root, doc)
    expect(root.querySelector('svg.lucide-check')).not.toBeNull()
    const next = renderHook(() => useWidgetIconInliner(true))
    expect(next.result.current.inline).toBe(result.current.inline)
    expect(registry.load).toHaveBeenCalledTimes(1)
  })

  it('suppresses stale registry reloads, renders without icons on failure, and retries on another mount', async () => {
    let reject!: (error: Error) => void
    const pending = new Promise<Record<string, unknown>>((_, fail) => { reject = fail })
    registry.load.mockImplementationOnce(() => pending)
    const first = renderHook(() => useWidgetIconInliner(true))
    await waitFor(() => expect(registry.load).toHaveBeenCalledTimes(1), LAZY_IMPORT_TIMEOUT)
    // main.tsx cancels preload errors matching this predicate instead of reloading.
    expect(prefetch.isSpeculativeAppRegistryChunkError(chunkError)).toBe(true)
    expect(prefetch.isSpeculativeAppRegistryChunkError(new TypeError('Importing a module script failed.'))).toBe(true)
    expect(prefetch.isSpeculativeAppRegistryChunkError(new Error('Failed to fetch /assets/Other-123.js'))).toBe(false)
    await act(async () => { reject(chunkError) })
    await waitFor(() => expect(first.result.current).toEqual({ ready: true }), LAZY_IMPORT_TIMEOUT)
    first.rerender()
    expect(registry.load).toHaveBeenCalledTimes(1)
    expect(prefetch.isSpeculativeAppRegistryChunkError(chunkError)).toBe(false)

    let resolveRetry!: (value: Record<string, unknown>) => void
    registry.load.mockImplementationOnce(() => new Promise(resolve => { resolveRetry = resolve }))
    // Vitest caches a failed mock factory independently of the loader's cache.
    vi.doMock('../app-sdk/shared-modules', () => registry.load())
    const next = renderHook(() => useWidgetIconInliner(true))
    const concurrent = renderHook(() => useWidgetIconInliner(true))
    await waitFor(() => expect(registry.load).toHaveBeenCalledTimes(2), LAZY_IMPORT_TIMEOUT)
    expect(first.result.current).toEqual({ ready: true })
    expect(next.result.current.ready).toBe(false)
    expect(concurrent.result.current.ready).toBe(false)
    await act(async () => {
      ;(window as unknown as { __kirocrew_modules: unknown }).__kirocrew_modules = { 'lucide-react': { icons } }
      resolveRetry({})
    })
    await waitFor(() => expect(next.result.current.inline).toBeTypeOf('function'), LAZY_IMPORT_TIMEOUT)
    expect(concurrent.result.current.inline).toBe(next.result.current.inline)
    expect(first.result.current).toEqual({ ready: true })
    expect(registry.load).toHaveBeenCalledTimes(2)
  })

  it('treats a cancelled empty load as failure and lets a later mount retry', async () => {
    const load = vi.spyOn(prefetch, 'loadAppRegistry').mockResolvedValueOnce(undefined)
    try {
      const first = renderHook(() => useWidgetIconInliner(true))
      await waitFor(() => expect(first.result.current).toEqual({ ready: true }), LAZY_IMPORT_TIMEOUT)
      first.rerender()
      expect(load).toHaveBeenCalledTimes(1)
      const next = renderHook(() => useWidgetIconInliner(true))
      await waitFor(() => expect(next.result.current.inline).toBeTypeOf('function'), LAZY_IMPORT_TIMEOUT)
      expect(load).toHaveBeenCalledTimes(2)
      expect(load).toHaveBeenNthCalledWith(1, { demanded: false })
      expect(load).toHaveBeenNthCalledWith(2, { demanded: false })
    } finally {
      load.mockRestore()
    }
  })

  it('recognizes ASCII-case-insensitive icon attributes', () => {
    for (const name of ['data-lucide', 'DATA-LUCIDE', 'Data-Lucide']) {
      expect(htmlNamesIcons(`<i ${name}="check"></i>`)).toBe(true)
    }
    expect(htmlNamesIcons('<p>no icons</p>')).toBe(false)
  })
})

describe('useWidgetIconInliner without a registered loader', () => {
  it('builds without icons in a window whose entry registered no loader', async () => {
    const { setWidgetIconRegistryLoader } = await import('../lib/widgetIconRegistry')
    setWidgetIconRegistryLoader(null)
    const { result } = renderHook(() => useWidgetIconInliner(true))
    await waitFor(() => expect(result.current.ready).toBe(true), LAZY_IMPORT_TIMEOUT)
    expect(result.current.inline).toBeUndefined()
    expect(registry.load).not.toHaveBeenCalled()
  })
})
