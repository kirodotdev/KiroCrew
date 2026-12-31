import { fireEvent, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { lazyRetry } from '../components/lazyRetry'
import { renderWithProviders } from '../test/helpers'
import { failedModuleUrl, freshChunkImport } from './freshChunkImport'

const origin = window.location.origin
const fetchFailed = (url: string) => new TypeError(`Failed to fetch dynamically imported module: ${url}`)

describe('failedModuleUrl', () => {
  it('reads the module URL a failed import names, without its query', () => {
    expect(failedModuleUrl(fetchFailed(`${origin}/assets/ErrorCard-AbC1.js`), window.location.href)).toBe(`${origin}/assets/ErrorCard-AbC1.js`)
    expect(failedModuleUrl(fetchFailed(`${origin}/assets/ErrorCard-AbC1.js?retry=2`), window.location.href)).toBe(`${origin}/assets/ErrorCard-AbC1.js`)
    expect(failedModuleUrl(fetchFailed(`${origin}/src/pages/chat/ErrorCard.tsx`), window.location.href)).toBe(`${origin}/src/pages/chat/ErrorCard.tsx`)
  })

  it('names nothing for another origin or a message with no URL (WebKit)', () => {
    expect(failedModuleUrl(fetchFailed('https://elsewhere.example/assets/ErrorCard-AbC1.js'), window.location.href)).toBeNull()
    expect(failedModuleUrl(new TypeError('Importing a module script failed.'), window.location.href)).toBeNull()
    expect(failedModuleUrl('not an error', window.location.href)).toBeNull()
  })
})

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

  it('keeps the plain import when the failure names no URL', async () => {
    const importChunk = vi.fn<() => Promise<{ ok: number }>>()
      .mockRejectedValueOnce(new TypeError('Importing a module script failed.'))
      .mockResolvedValueOnce({ ok: 1 })
    const importUrl = vi.fn()
    const load = freshChunkImport(importChunk, importUrl)
    await expect(load()).rejects.toThrow()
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
})
