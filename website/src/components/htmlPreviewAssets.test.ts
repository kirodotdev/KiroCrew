import { describe, it, expect, vi } from 'vitest'
import {
  hasRelativeImages,
  inlineRelativeImages,
  isRelativeImageSrc,
  relativeImagePath,
} from './htmlPreviewAssets'

// A 1x1 PNG; what /api/file-raw would serve for a real image.
const PNG = Uint8Array.from(atob(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==',
), c => c.charCodeAt(0))

type Served = { type: string; status?: number; bytes?: Uint8Array; hang?: boolean; declaredLength?: number }

/** A fake /api/file-raw keyed by the decoded `path` query. Records the order
 *  of calls and how many were in flight at once. */
function fakeFetch(served: Record<string, Served>) {
  const calls: string[] = []
  let inFlight = 0
  let peak = 0
  let bodyReads = 0
  const f = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = decodeURIComponent(String(input).replace('/api/file-raw?path=', ''))
    calls.push(path)
    inFlight++
    peak = Math.max(peak, inFlight)
    try {
      const hit = served[path]
      if (hit?.hang) {
        await new Promise<void>((_, reject) => init?.signal?.addEventListener('abort', () => reject(new Error('aborted'))))
      }
      // Yield once so concurrent lanes overlap in the peak count: every lane
      // starts synchronously, so a microtask is enough.
      await Promise.resolve()
      if (!hit) return new Response(null, { status: 404 })
      const headers: Record<string, string> = { 'Content-Type': hit.type }
      if (hit.declaredLength != null) headers['Content-Length'] = String(hit.declaredLength)
      // The body is a stream whose first pull counts as a read, so a test can
      // tell a request turned away by its headers from one whose body was taken.
      const bytes = hit.bytes ?? PNG
      const body = new ReadableStream<Uint8Array>({
        pull(c) { bodyReads++; c.enqueue(bytes); c.close() },
      }, { highWaterMark: 0 }) // no eager pull: a read counts only when the body is taken
      return new Response(body, { status: hit.status ?? 200, headers })
    } finally {
      inFlight--
    }
  }) as unknown as typeof fetch
  return { f, calls, peak: () => peak, bodyReads: () => bodyReads }
}

function srcsOf(html: string): (string | null)[] {
  return Array.from(new DOMParser().parseFromString(html, 'text/html').querySelectorAll('img')).map(i => i.getAttribute('src'))
}

describe('isRelativeImageSrc', () => {
  it('accepts only a path relative to the file', () => {
    expect(isRelativeImageSrc('img/x.png')).toBe(true)
    expect(isRelativeImageSrc('../figma/x.png')).toBe(true)
    expect(isRelativeImageSrc('./x.png')).toBe(true)
    expect(isRelativeImageSrc('x.png?v=1')).toBe(true)
  })
  it('rejects what a browser would not resolve against the folder', () => {
    for (const src of [
      '/abs/x.png', '//cdn.example.com/x.png', 'https://example.com/x.png', 'data:image/png;base64,AAAA',
      'blob:http://x/y', 'file:///x.png', 'C:\\pics\\x.png', 'C:/pics/x.png', '#', '?v=1', '',
    ]) expect(isRelativeImageSrc(src), src).toBe(false)
  })
})

describe('relativeImagePath', () => {
  it('joins onto the file folder, keeping .. for the gateway', () => {
    expect(relativeImagePath('../figma/a.png', '/w/html/page.html')).toBe('/w/html/../figma/a.png')
    expect(relativeImagePath('img/a.png', '/w/page.html')).toBe('/w/img/a.png')
  })
  it('strips query and fragment, drops ./ and percent-decodes', () => {
    expect(relativeImagePath('./my%20pic.png?v=2#frag', '/w/page.html')).toBe('/w/my pic.png')
  })
  it('keeps a malformed escape or a decoded control character verbatim', () => {
    expect(relativeImagePath('bad%zz.png', '/w/page.html')).toBe('/w/bad%zz.png')
    expect(relativeImagePath('nul%00.png', '/w/page.html')).toBe('/w/nul%00.png')
  })
  it('is empty when only a query or fragment remains', () => {
    expect(relativeImagePath('?v=1', '/w/page.html')).toBe('')
  })
})

describe('hasRelativeImages', () => {
  it('is true only for a relative img src', () => {
    expect(hasRelativeImages('<p>no pictures</p>')).toBe(false)
    expect(hasRelativeImages('<img src="https://e.com/a.png">')).toBe(false)
    expect(hasRelativeImages('<img src="/site/a.png">')).toBe(false)
    expect(hasRelativeImages("<img alt='x' src='../a.png'>")).toBe(true)
    expect(hasRelativeImages('<IMG SRC=img/a.png>')).toBe(true)
  })
  it('parses like the frame does, so a > inside an attribute does not hide an image', () => {
    expect(hasRelativeImages('<img alt="1 > 0" src="x.png">')).toBe(true)
  })
  it('ignores an img written inside a comment', () => {
    expect(hasRelativeImages('<!-- <img src="x.png"> --><p>t</p>')).toBe(false)
  })
  it('is false under a remote <base href>, which the frame resolves itself', () => {
    expect(hasRelativeImages('<base href="https://cdn.example/"><img src="x.png">')).toBe(false)
  })
})

describe('inlineRelativeImages', () => {
  it('fetches each relative image through file-raw once and swaps in a data URL', async () => {
    const { f, calls } = fakeFetch({ '/w/html/../figma/a.png': { type: 'image/png' } })
    const html = '<!DOCTYPE html><html><body><img src="../figma/a.png"><img src=" ../figma/a.png " alt="again"><img src="https://e.com/r.png"><img src="/site/root.png"></body></html>'
    const { html: out } = await inlineRelativeImages(html, '/w/html/page.html', { fetchImpl: f })
    expect(calls).toEqual(['/w/html/../figma/a.png'])
    const srcs = srcsOf(out)
    expect(srcs[0]).toMatch(/^data:image\/png;base64,/)
    expect(srcs[1]).toBe(srcs[0])
    expect(srcs[2]).toBe('https://e.com/r.png')
    expect(srcs[3]).toBe('/site/root.png')
    expect(out.startsWith('<!DOCTYPE html>')).toBe(true)
  })

  it('leaves the original src when the gateway refuses or serves a non-image, and names each once', async () => {
    const { f } = fakeFetch({
      '/w/secret.png': { type: 'image/png', status: 403 },
      '/w/notes.txt': { type: 'application/octet-stream' },
    })
    const { html: out, failed } = await inlineRelativeImages('<img src="secret.png"><img src="notes.txt"><img src="missing.png"><img src="secret.png">', '/w/page.html', { fetchImpl: f })
    expect(srcsOf(out)).toEqual(['secret.png', 'notes.txt', 'missing.png', 'secret.png'])
    expect(failed).toEqual(['secret.png', 'notes.txt', 'missing.png'])
  })

  it('starts no further request once aborted and reports the rest as not loaded', async () => {
    const served: Record<string, Served> = {}
    let html = ''
    for (let i = 0; i < 6; i++) { served[`/w/i${i}.png`] = { type: 'image/png', hang: i === 0 }; html += `<img src="i${i}.png">` }
    const { f, calls } = fakeFetch(served)
    const ctl = new AbortController()
    const pending = inlineRelativeImages(html, '/w/page.html', { fetchImpl: f, parallelism: 2, signal: ctl.signal })
    // Abort while the first batch's hanging request is in flight.
    await vi.waitFor(() => expect(calls).toHaveLength(2))
    ctl.abort()
    const { failed } = await pending
    // Only the first batch (two lanes) was ever requested.
    expect(calls.length).toBeLessThanOrEqual(3)
    expect(failed).toContain('i0.png')
    expect(failed).toContain('i5.png')
  })

  it('returns the input untouched when nothing is relative', async () => {
    const { f, calls } = fakeFetch({})
    const html = '<p>plain</p><img src="https://e.com/r.png">'
    expect(await inlineRelativeImages(html, '/w/page.html', { fetchImpl: f })).toEqual({ html, failed: [] })
    expect(calls).toEqual([])
  })

  it('blocks every outside request once host bytes are inlined, and adds no policy otherwise', async () => {
    const { f } = fakeFetch({ '/w/a.png': { type: 'image/png' } })
    const html = '<head><link rel="stylesheet" href="https://e.com/s.css"></head><img id="a" src="a.png">'
    const { html: out } = await inlineRelativeImages(html, '/w/page.html', { fetchImpl: f })
    const doc = new DOMParser().parseFromString(out, 'text/html')
    const first = doc.head.firstElementChild
    // First in <head>, so it governs every element after it.
    expect(first?.getAttribute('http-equiv')).toBe('Content-Security-Policy')
    expect(first?.getAttribute('content')).toBe("default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'")
    const { html: none } = await inlineRelativeImages('<img src="missing.png">', '/w/page.html', { fetchImpl: f })
    expect(none).not.toContain('Content-Security-Policy')
  })

  it('keeps a legacy doctype as written and adds none where there was none', async () => {
    const { f } = fakeFetch({ '/w/a.png': { type: 'image/png' } })
    const legacy = '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN" "http://www.w3.org/TR/html4/loose.dtd"><img src="a.png">'
    const { html: out } = await inlineRelativeImages(legacy, '/w/page.html', { fetchImpl: f })
    // The serializer lowercases the name, as a browser does; the public id is what keeps the rendering mode.
    expect(out.startsWith('<!DOCTYPE html PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN"')).toBe(true)
    expect((await inlineRelativeImages('<img src="a.png">', '/w/page.html', { fetchImpl: f })).html.startsWith('<!DOCTYPE')).toBe(false)
  })

  it('resolves a relative <base href> against the file folder', async () => {
    const { f, calls } = fakeFetch({ '/w/html/../assets/a.png': { type: 'image/png' } })
    const { html: out } = await inlineRelativeImages('<base href="../assets/index.html"><img src="a.png">', '/w/html/page.html', { fetchImpl: f })
    expect(calls).toEqual(['/w/html/../assets/a.png'])
    expect(srcsOf(out)[0]).toMatch(/^data:/)
  })

  it('treats a <base href> ending in . or .. as a folder, not a file name', async () => {
    for (const [href, want] of [
      ['..', '/w/html/../a.png'],
      ['images/..', '/w/html/images/../a.png'],
      ['../..?v=1', '/w/html/../../a.png'],
      ['%2E%2E', '/w/html/../a.png'],
    ]) {
      const { f, calls } = fakeFetch({ [want]: { type: 'image/png' } })
      const { html: out } = await inlineRelativeImages(`<base href="${href}"><img src="a.png">`, '/w/html/page.html', { fetchImpl: f })
      expect(calls, href).toEqual([want])
      expect(srcsOf(out)[0], href).toMatch(/^data:/)
    }
  })

  it('leaves everything alone under a remote <base href>', async () => {
    const { f, calls } = fakeFetch({})
    const html = '<base href="https://cdn.example/"><img src="a.png">'
    expect(await inlineRelativeImages(html, '/w/page.html', { fetchImpl: f })).toEqual({ html, failed: [] })
    expect(calls).toEqual([])
  })

  it('skips an image over the per-image ceiling, by header or by body', async () => {
    const { f } = fakeFetch({
      '/w/big.png': { type: 'image/png', bytes: new Uint8Array(200) },
      '/w/declared.png': { type: 'image/png', declaredLength: 5000 },
      '/w/ok.png': { type: 'image/png' },
    })
    const { html: out } = await inlineRelativeImages('<img src="big.png"><img src="declared.png"><img src="ok.png">', '/w/page.html', { fetchImpl: f, imageMaxBytes: 100 })
    const srcs = srcsOf(out)
    expect(srcs[0]).toBe('big.png')
    expect(srcs[1]).toBe('declared.png')
    expect(srcs[2]).toMatch(/^data:/)
  })

  it('spends the document budget per occurrence in page order and leaves the rest as written', async () => {
    const { f, calls } = fakeFetch({ '/w/a.png': { type: 'image/png' } })
    // PNG is 70 bytes; a budget of 150 fits two occurrences, not three.
    const { html: out } = await inlineRelativeImages('<img src="a.png"><img src="a.png"><img src="a.png">', '/w/page.html', { fetchImpl: f, documentBudgetBytes: 150 })
    expect(calls).toEqual(['/w/a.png'])
    const srcs = srcsOf(out)
    expect(srcs[0]).toMatch(/^data:/)
    expect(srcs[1]).toMatch(/^data:/)
    expect(srcs[2]).toBe('a.png')
  })

  it('starts no fetch once the budget is spent, and caps a fetch at the room left', async () => {
    const { f, calls } = fakeFetch({
      '/w/a.png': { type: 'image/png' },
      '/w/b.png': { type: 'image/png', declaredLength: 60 },
      '/w/c.png': { type: 'image/png' },
    })
    // PNG is 70 bytes. Budget 100: a is inlined (spent 70); b declares 60 > the
    // 30 bytes of room, so it is skipped by header; c's 70-byte body is over
    // the room as well. Both are still requested, since budget remains.
    const html = '<img src="a.png"><img src="b.png"><img src="c.png">'
    const { html: out } = await inlineRelativeImages(html, '/w/page.html', { fetchImpl: f, documentBudgetBytes: 100, parallelism: 1 })
    expect(calls).toEqual(['/w/a.png', '/w/b.png', '/w/c.png'])
    const srcs = srcsOf(out)
    expect(srcs[0]).toMatch(/^data:/)
    expect(srcs[1]).toBe('b.png')
    expect(srcs[2]).toBe('c.png')

    // Budget exactly one image: the second path is never requested.
    const two = fakeFetch({ '/w/a.png': { type: 'image/png' }, '/w/z.png': { type: 'image/png' } })
    const { html: out2 } = await inlineRelativeImages('<img src="a.png"><img src="z.png">', '/w/page.html', { fetchImpl: two.f, documentBudgetBytes: 70, parallelism: 1 })
    expect(two.calls).toEqual(['/w/a.png'])
    expect(srcsOf(out2)).toEqual([expect.stringMatching(/^data:/), 'z.png'])
  })

  it('shares the room left between concurrent requests, reading no body past it', async () => {
    // Three 70-byte images declared up front, budget 150, all in one batch:
    // only two bodies may be read; the third is turned away by its header.
    const { f, calls, bodyReads } = fakeFetch({
      '/w/a.png': { type: 'image/png', declaredLength: 70 },
      '/w/b.png': { type: 'image/png', declaredLength: 70 },
      '/w/c.png': { type: 'image/png', declaredLength: 70 },
    })
    const { html: out, failed } = await inlineRelativeImages('<img src="a.png"><img src="b.png"><img src="c.png">', '/w/page.html', { fetchImpl: f, documentBudgetBytes: 150, parallelism: 3 })
    expect(calls.length).toBe(3)
    expect(bodyReads()).toBe(2)
    expect(srcsOf(out).filter(s => s?.startsWith('data:')).length).toBe(2)
    expect(failed.length).toBe(1)
  })

  it('stops asking the gateway after the request cap and reports the rest as not loaded', async () => {
    let html = ''
    for (let i = 0; i < 8; i++) html += `<img src="missing${i}.png">`
    const { f, calls } = fakeFetch({})
    const { failed } = await inlineRelativeImages(html, '/w/page.html', { fetchImpl: f, maxRequests: 3, parallelism: 2 })
    expect(calls.length).toBe(3)
    expect(failed.length).toBe(8)
  })

  it('names a failed image as written even under a relative <base href>', async () => {
    const { f } = fakeFetch({})
    const { failed } = await inlineRelativeImages('<base href="../assets/"><img src="a.png">', '/w/html/page.html', { fetchImpl: f })
    expect(failed).toEqual(['a.png'])
  })

  it('treats a fragment-only <base href> as no base', async () => {
    const { f, calls } = fakeFetch({ '/w/a.png': { type: 'image/png' } })
    const { html: out } = await inlineRelativeImages('<base href="#top"><img src="a.png">', '/w/page.html', { fetchImpl: f })
    expect(calls).toEqual(['/w/a.png'])
    expect(srcsOf(out)[0]).toMatch(/^data:/)
  })

  it('bounds how many requests are in flight at once', async () => {
    const served: Record<string, Served> = {}
    let html = ''
    for (let i = 0; i < 12; i++) { served[`/w/i${i}.png`] = { type: 'image/png' }; html += `<img src="i${i}.png">` }
    const { f, peak } = fakeFetch(served)
    await inlineRelativeImages(html, '/w/page.html', { fetchImpl: f, parallelism: 3 })
    expect(peak()).toBeLessThanOrEqual(3)
  })

  it('gives up on a request that outlives its deadline and renders the rest', async () => {
    const { f } = fakeFetch({ '/w/slow.png': { type: 'image/png', hang: true }, '/w/ok.png': { type: 'image/png' } })
    const { html: out } = await inlineRelativeImages('<img src="slow.png"><img src="ok.png">', '/w/page.html', { fetchImpl: f, timeoutMs: 20 })
    const srcs = srcsOf(out)
    expect(srcs[0]).toBe('slow.png')
    expect(srcs[1]).toMatch(/^data:/)
  })
})
