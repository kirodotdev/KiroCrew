import { fireEvent, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { lazyRetry } from '../components/lazyRetry'
import { renderWithProviders } from '../test/helpers'
import { freshChunkImport } from './freshChunkImport'
import { speculativeChunkLoad } from './speculativeChunkLoad'

const origin = window.location.origin
const fetchFailed = (url: string) => new TypeError(`Failed to fetch dynamically imported module: ${url}`)

describe('freshChunkImport', () => {
  it('imports the failed URL again with a fresh query on the next call', async () => {
    const url = `${origin}/assets/BrowserLiveCard-AbC1.js`
    const importChunk = vi.fn(() => Promise.reject(fetchFailed(url)))
    const importUrl = vi.fn<(u: string) => Promise<{ ok: number }>>()
      .mockRejectedValueOnce(fetchFailed(`${url}?retry=1`))
      .mockResolvedValueOnce({ ok: 1 })
    const load = freshChunkImport(importChunk, importUrl)
    await expect(load()).rejects.toThrow(url)
    await expect(load()).rejects.toThrow()
    await expect(load()).resolves.toEqual({ ok: 1 })
    expect(importChunk).toHaveBeenCalledTimes(1)
    expect(importUrl.mock.calls.map(c => c[0])).toEqual([`${url}?retry=1`, `${url}?retry=2`])
  })

  it('drops the query a failed URL already carries', async () => {
    const url = new URL('/assets/ErrorCard-AbC1.js', origin).href
    const importChunk = vi.fn(() => Promise.reject(fetchFailed(`${url}?retry=7`)))
    const importUrl = vi.fn((_u: string) => Promise.resolve({ ok: 1 }))
    const load = freshChunkImport(importChunk, importUrl)
    await expect(load()).rejects.toThrow()
    await expect(load()).resolves.toEqual({ ok: 1 })
    expect(importUrl).toHaveBeenCalledWith(`${url}?retry=1`)
  })

  it.each([
    ['no URL (WebKit)', new TypeError('Importing a module script failed.')],
    ['another origin', fetchFailed('https://elsewhere.example/assets/ErrorCard-AbC1.js')],
    ['a stylesheet', fetchFailed(`${origin}/assets/ErrorCard-AbC1.css`)],
    ['a dev-server module', fetchFailed(`${origin}/src/pages/chat/ErrorCard.tsx`)],
    ['no error object', 'not an error'],
  ])('keeps the plain import when the failure names %s', async (_name, failure) => {
    const importChunk = vi.fn<() => Promise<{ ok: number }>>()
      .mockRejectedValueOnce(failure)
      .mockResolvedValueOnce({ ok: 1 })
    const importUrl = vi.fn()
    const load = freshChunkImport(importChunk, importUrl)
    await expect(load()).rejects.toBe(failure)
    await expect(load()).resolves.toEqual({ ok: 1 })
    expect(importChunk).toHaveBeenCalledTimes(2)
    expect(importUrl).not.toHaveBeenCalled()
  })

  it("makes lazyRetry's Try Again send a second import request that loads the part", async () => {
    const url = `${origin}/assets/ErrorCard-AbC1.js`
    const Part = () => <p>part loaded</p>
    const importChunk = vi.fn(() => Promise.reject(fetchFailed(url)))
    const importUrl = vi.fn((_u: string) => Promise.resolve({ default: Part }))
    const Lazy = lazyRetry(freshChunkImport(importChunk, importUrl), { layout: 'block', title: () => 'Part failed', scope: 'fresh-chunk-test', askAgent: false })
    renderWithProviders(<Lazy />)
    fireEvent.click(await screen.findByRole('button', { name: /try again/i }, { timeout: 5_000 }))
    expect(await screen.findByText('part loaded', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(importChunk).toHaveBeenCalledTimes(1)
    expect(importUrl).toHaveBeenCalledWith(`${url}?retry=1`)
  })

  it("hands a failed retry to main.tsx's stale-chunk reload, and only a retry", async () => {
    // A chunk the part imports is still failed in the module map: only a reload clears it.
    const url = `${origin}/assets/ErrorCard-AbC1.js`
    const seen: unknown[] = []
    const onPreloadError = (event: Event) => { seen.push((event as Event & { payload?: unknown }).payload) }
    window.addEventListener('vite:preloadError', onPreloadError)
    try {
      const retryFailed = fetchFailed(`${url}?retry=1`)
      const load = freshChunkImport(() => Promise.reject(fetchFailed(url)), vi.fn(() => Promise.reject(retryFailed)))
      await expect(load()).rejects.toThrow(url)
      expect(seen).toEqual([])
      await expect(load()).rejects.toBe(retryFailed)
      expect(seen).toEqual([retryFailed])
    } finally {
      window.removeEventListener('vite:preloadError', onPreloadError)
    }
  })

  it('refetches a speculative load whose first import resolves undefined, as a production build does', async () => {
    // Production: the failed chunk fires vite:preloadError, main.tsx asks
    // isSpeculativeChunkError and cancels it, and Vite's preload helper then
    // resolves the import to undefined instead of rejecting.
    const url = `${origin}/assets/ErrorCard-AbC1.js`
    const spec = speculativeChunkLoad<{ ok: number }>(
      () => {
        expect(spec.isSpeculativeChunkError(fetchFailed(url))).toBe(true)
        return Promise.resolve(undefined as unknown as { ok: number })
      },
      { chunk: /\/assets\/ErrorCard-[^/\s]*\.(?:js|css)\b/, loadError: () => new Error('ErrorCard chunk failed to load') },
    )
    const importUrl = vi.fn((_u: string) => Promise.resolve({ ok: 1 }))
    const load = freshChunkImport(() => spec.load({ demanded: false }), importUrl)
    await expect(load()).rejects.toThrow(url)
    await expect(load()).resolves.toEqual({ ok: 1 })
    // Loaded: later calls keep that chunk and send no further request.
    await expect(load()).resolves.toEqual({ ok: 1 })
    expect(importUrl.mock.calls.map(c => c[0])).toEqual([`${url}?retry=1`])
  })
})
