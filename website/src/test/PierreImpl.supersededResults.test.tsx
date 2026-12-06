// @vitest-environment happy-dom
import { act, cleanup, render, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { FileContents } from '@pierre/diffs'
import { getFiletypeFromFileName, getSharedHighlighter, renderDiffWithHighlighter, renderFileWithHighlighter } from '@pierre/diffs'
import type * as PierreModule from '../pierre/PierreImpl'
import { PLAIN_DIFF_KEY } from '../hooks/usePlainDiff'
import { SYNC_EVENT } from '../hooks/usePersistedBool'

// The pool's real main-thread caches, filled through a fake Worker that answers
// with the library's own in-process renderer, as a browser worker would.

interface Request {
  type: string
  id: string
  renderOptions?: Record<string, unknown>
  file?: FileContents
  diff?: Parameters<typeof renderDiffWithHighlighter>[0]
}

/** The pool never reads a reply's `sentAt`; a fixed value keeps the fake clock-free. */
const SENT_AT = 0
const counts = { requests: 0, answered: 0 }
/** While set, render answers wait in `held` until the test releases them, so
 *  a version can be replaced while its highlight is still on a worker. */
const gate = { holding: false, held: [] as Array<() => void> }

class FakeWorker {
  private listeners = new Set<(event: { data: unknown }) => void>()
  private renderOptions: Record<string, unknown> = {}

  constructor(readonly url: unknown, readonly options: unknown) {}

  addEventListener(type: string, listener: (event: { data: unknown }) => void) {
    if (type === 'message') this.listeners.add(listener)
  }

  terminate() {}

  postMessage(request: Request) {
    void this.handle(request)
  }

  private reply(data: unknown, isRender = true) {
    const cloned = structuredClone(data)
    const deliver = () => {
      for (const listener of this.listeners) listener({ data: cloned })
      if (isRender) counts.answered++
    }
    if (isRender && gate.holding) gate.held.push(deliver)
    else queueMicrotask(deliver)
  }

  private async handle(request: Request) {
    if (request.type === 'initialize' || request.type === 'set-render-options') {
      this.renderOptions = request.renderOptions ?? {}
      this.reply({ type: 'success', id: request.id, requestType: request.type, sentAt: SENT_AT }, false)
      return
    }
    counts.requests++
    const themes = Object.values(this.renderOptions.theme as Record<string, string>)
    // A parsed patch carries no `lang`, so the language comes from the file
    // name: the shared highlighter must not depend on which test ran first.
    const item = (request.type === 'file' ? request.file : request.diff) as { lang?: string; name: string }
    const highlighter = await getSharedHighlighter({
      themes: themes as never,
      langs: [item.lang ?? getFiletypeFromFileName(item.name)] as never,
      preferredHighlighter: 'shiki-js' as never,
    })
    if (request.type === 'file') {
      const options = {
        theme: this.renderOptions.theme,
        useTokenTransformer: this.renderOptions.useTokenTransformer,
        tokenizeMaxLineLength: this.renderOptions.tokenizeMaxLineLength,
      }
      const result = renderFileWithHighlighter(request.file as FileContents, highlighter, options as never)
      this.reply({ type: 'success', requestType: 'file', id: request.id, result, options, sentAt: SENT_AT })
    } else {
      const result = renderDiffWithHighlighter(request.diff as NonNullable<Request['diff']>, highlighter, this.renderOptions as never)
      this.reply({ type: 'success', requestType: 'diff', id: request.id, result, options: this.renderOptions, sentAt: SENT_AT })
    }
  }
}

let Impl: typeof PierreModule
let pool: ReturnType<typeof PierreModule.activeWorkerPool>
let phase = ''

function Probe() {
  const state = Impl.usePierreWorkerPool()
  pool = Impl.activeWorkerPool(state)
  phase = state.phase
  return null
}

function cachedKeys() {
  const { fileCache, diffCache } = pool!.inspectCaches()
  return { files: [...fileCache.keys()].sort(), diffs: [...diffCache.keys()].sort() }
}

/** Resolves once every request the pool sent has been answered and the pool
 *  holds no task, so its caches are final for the renders made so far. */
async function idle() {
  await waitFor(() => {
    const stats = pool!.getStats()
    expect({ queued: stats.queuedTasks, active: stats.activeTasks, answered: counts.answered })
      .toEqual({ queued: 0, active: 0, answered: counts.requests })
  }, { timeout: 20_000 })
}

const SOURCE = Array.from({ length: 40 }, (_, i) => `export const value${i} = compute(${i}, 'item ${i}')`)
const versionOf = (v: number) => SOURCE.map((line, i) => (i === v % SOURCE.length ? `${line} // edit ${v}` : line)).join('\n')
const VERSIONS = 8
const ts = (name: string, contents: string) => ({ name, contents, lang: 'typescript' as const })

beforeEach(async () => {
  counts.requests = 0
  counts.answered = 0
  gate.holding = false
  gate.held = []
  phase = ''
  pool = undefined
  vi.resetModules()
  vi.stubGlobal('Worker', FakeWorker)
  Impl = await import('../pierre/PierreImpl')
  render(<Probe />)
  await waitFor(() => expect(phase).toBe('ready'), { timeout: 10_000 })
})

afterEach(() => {
  cleanup()
  pool?.terminate()
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('pool results for text a surface no longer shows', () => {
  it('keeps only the shown version of a file view re-rendered with each new version', async () => {
    const view = render(<Impl.PierreCodeImpl file={ts('live.ts', versionOf(0))} />)
    await idle()
    for (let v = 1; v <= VERSIONS; v++) {
      view.rerender(<Impl.PierreCodeImpl file={ts('live.ts', versionOf(v))} />)
      await idle()
    }
    expect(cachedKeys().files).toEqual([Impl.contentCacheKey('live.ts', versionOf(VERSIONS))])
  })

  it('keeps only the shown version of a file pair diff re-rendered with each new version', async () => {
    const before = ts('live.ts', SOURCE.join('\n'))
    const pair = (v: number) => <Impl.PierreFilePairImpl oldFile={before} newFile={ts('live.ts', versionOf(v))} />
    const view = render(pair(0))
    await idle()
    for (let v = 1; v <= VERSIONS; v++) {
      view.rerender(pair(v))
      await idle()
    }
    const shown = `${Impl.contentCacheKey('live.ts', before.contents)}:${Impl.contentCacheKey('live.ts', versionOf(VERSIONS))}`
    expect(cachedKeys().diffs).toEqual([shown])
  })

  it('evicts the version a file pair showed before an edit made in plain-diff mode', async () => {
    const before = ts('live.ts', SOURCE.join('\n'))
    const pair = (v: number) => <Impl.PierreFilePairImpl oldFile={before} newFile={ts('live.ts', versionOf(v))} />
    const setPlain = (value: boolean) => act(() => {
      window.dispatchEvent(new CustomEvent(SYNC_EVENT, { detail: { key: PLAIN_DIFF_KEY, value } }))
    })
    const view = render(pair(0))
    await idle()
    setPlain(true)
    view.rerender(pair(1))
    setPlain(false)
    await idle()
    const shown = `${Impl.contentCacheKey('live.ts', before.contents)}:${Impl.contentCacheKey('live.ts', versionOf(1))}`
    expect(cachedKeys().diffs).toEqual([shown])
  })

  it('keeps only the shown version of a patch re-rendered with each new version', async () => {
    const patch = (v: number) => `--- a/live.ts\n+++ b/live.ts\n@@ -1,3 +1,3 @@\n keep()\n-old(${v})\n+fresh(${v})\n`
    const view = render(<Impl.PierrePatchImpl patch={patch(0)} />)
    await idle()
    for (let v = 1; v <= VERSIONS; v++) {
      view.rerender(<Impl.PierrePatchImpl patch={patch(v)} />)
      await idle()
    }
    expect(cachedKeys().diffs).toEqual([Impl.contentCacheKey('live.ts', patch(VERSIONS))])
  })

  it('keeps only the shown version when versions arrive faster than the worker answers', async () => {
    const view = render(<Impl.PierreCodeImpl file={ts('d.ts', versionOf(0))} />)
    for (let v = 1; v <= VERSIONS; v++) view.rerender(<Impl.PierreCodeImpl file={ts('d.ts', versionOf(v))} />)
    await idle()
    expect(cachedKeys().files).toEqual([Impl.contentCacheKey('d.ts', versionOf(VERSIONS))])
  })

  it('keeps only the shown version when each version is replaced while its highlight is on a worker', async () => {
    gate.holding = true
    const view = render(<Impl.PierreCodeImpl file={ts('f.ts', versionOf(0))} />)
    for (let v = 1; v <= VERSIONS; v++) {
      // Version v - 1 is on a worker: replace it, then let its answer land.
      await waitFor(() => expect(gate.held.length).toBe(1), { timeout: 20_000 })
      view.rerender(<Impl.PierreCodeImpl file={ts('f.ts', versionOf(v))} />)
      act(() => { for (const deliver of gate.held.splice(0)) deliver() })
    }
    await waitFor(() => expect(gate.held.length).toBe(1), { timeout: 20_000 })
    gate.holding = false
    act(() => { for (const deliver of gate.held.splice(0)) deliver() })
    await idle()
    await waitFor(() => expect(cachedKeys().files).toEqual([Impl.contentCacheKey('f.ts', versionOf(VERSIONS))]))
  })

  it('keeps the result of a surface whose text does not change, with no new highlight', async () => {
    const view = render(<Impl.PierreCodeImpl file={ts('same.ts', versionOf(2))} />)
    await idle()
    const held = cachedKeys()
    const requests = counts.requests
    view.rerender(<Impl.PierreCodeImpl file={ts('same.ts', versionOf(2))} />)
    await idle()
    expect(cachedKeys()).toEqual(held)
    expect(counts.requests).toBe(requests)
  })

  it('shares one entry between two surfaces that show the same text', async () => {
    render(<Impl.PierreCodeImpl file={ts('a.ts', versionOf(0))} />)
    await idle()
    const held = cachedKeys()
    const requests = counts.requests
    render(<Impl.PierreCodeImpl file={ts('a.ts', versionOf(0))} />)
    await idle()
    expect(cachedKeys()).toEqual(held)
    expect(counts.requests).toBe(requests)
  })

  it('does not re-highlight a surface that still shows text another surface moved off', async () => {
    const other = render(<Impl.PierreCodeImpl file={ts('a.ts', versionOf(0))} />)
    const moving = render(<Impl.PierreCodeImpl file={ts('a.ts', versionOf(0))} />)
    await idle()
    moving.rerender(<Impl.PierreCodeImpl file={ts('a.ts', versionOf(1))} />)
    await idle()
    const requests = counts.requests
    other.rerender(<Impl.PierreCodeImpl file={ts('a.ts', versionOf(0))} />)
    await idle()
    expect(counts.requests).toBe(requests)
  })

  it('keeps the result when a surface unmounts, for the surfaces still showing it and the next mount', async () => {
    const leaving = render(<Impl.PierreCodeImpl file={ts('b.ts', versionOf(3))} />)
    render(<Impl.PierreCodeImpl file={ts('b.ts', versionOf(3))} />)
    await idle()
    const held = cachedKeys()
    const requests = counts.requests
    leaving.unmount()
    expect(cachedKeys()).toEqual(held)
    render(<Impl.PierreCodeImpl file={ts('b.ts', versionOf(3))} />)
    await idle()
    expect(counts.requests).toBe(requests)
  })
})
