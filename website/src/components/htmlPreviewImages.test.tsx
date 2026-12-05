import type { ReactNode } from 'react'
import { render, screen, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse, delay } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../integration/mocks/server'
import { HtmlViewer } from './FileRenderers'
import { INLINED_CSP, INLINE_LIMITS, inlineRelativeImages } from './htmlPreviewImages'
import { i18nT } from '../i18n/t'

const FILE = '/home/u/site/pages/page.html'
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3])
const PNG_DATA_URL = `data:image/png;base64,${btoa(String.fromCharCode(...PNG))}`

type Reply = (path: string) => Response | Promise<Response>

/** Serve `/api/file-raw` from `files` (path -> bytes); anything else is 404. */
function serveFiles(files: Record<string, Uint8Array>, reply?: Reply) {
  const requested: string[] = []
  server.use(http.get('/api/file-raw', ({ request }) => {
    const path = new URL(request.url).searchParams.get('path') ?? ''
    requested.push(path)
    if (reply) return reply(path)
    const bytes = files[path]
    return bytes
      ? new HttpResponse(bytes, { headers: { 'Content-Type': 'image/png' } })
      : HttpResponse.json({ error: 'not found' }, { status: 404 })
  }))
  return requested
}

function renderViewer(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

function frame(): HTMLIFrameElement {
  return screen.getByTitle(i18nT('components.fileRenderers.html_preview')) as HTMLIFrameElement
}

/** The `src` of every `<img>` in serialized HTML, in order. Read as text, never
 *  parsed back into a document: the serializer always double-quotes attributes. */
function imageSrcs(html: string): string[] {
  return Array.from(html.matchAll(/<img\b[^>]*?\ssrc="([^"]*)"/g), (m) => m[1])
}

function frameImageSrcs(): string[] {
  return imageSrcs(frame().getAttribute('srcdoc') ?? '')
}

/** What every inlined document starts with: the fixed doctype, then the CSP as
 *  the first element of `<head>`. */
const INLINED_PREFIX = `<!DOCTYPE html>\n<html><head><meta http-equiv="Content-Security-Policy" content="${INLINED_CSP}">`

afterEach(() => {
  vi.useRealTimers()
})

describe('HtmlViewer relative images', () => {
  it('inlines an image beside, below and above the file from its own folder', async () => {
    const requested = serveFiles({
      '/home/u/site/pages/a.png': PNG,
      '/home/u/site/pages/img/b.png': PNG,
      '/home/u/site/img/c.png': PNG,
    })
    renderViewer(<HtmlViewer filePath={FILE} content={
      '<!DOCTYPE html><p>zzq text</p><img src="a.png"><img src="img/b.png"><img src="../img/c.png">'
    } />)
    await waitFor(() => expect(frameImageSrcs()).toEqual([PNG_DATA_URL, PNG_DATA_URL, PNG_DATA_URL]))
    expect(frame().getAttribute('srcdoc')?.startsWith(INLINED_PREFIX)).toBe(true)
    expect(frame().getAttribute('srcdoc')).toContain('zzq text')
    expect(requested.sort()).toEqual([
      '/home/u/site/img/c.png',
      '/home/u/site/pages/a.png',
      '/home/u/site/pages/img/b.png',
    ])
  })

  it('keeps the frame sandboxed and keeps every load of an inlined document on data:', async () => {
    serveFiles({ '/home/u/site/pages/a.png': PNG })
    renderViewer(<HtmlViewer filePath={FILE} content={'<head><style>p{}</style></head><img src="a.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual([PNG_DATA_URL]))
    expect(frame().getAttribute('sandbox')).toBe('')
    expect(frame().getAttribute('srcdoc')?.startsWith(INLINED_PREFIX)).toBe(true)
  })

  it('decodes the reference and drops its query and fragment, reading a shared file once', async () => {
    const requested = serveFiles({ '/home/u/site/pages/my pic.png': PNG })
    renderViewer(<HtmlViewer filePath={FILE} content={'<img src="my%20pic.png?v=2#x"><img src="./my%20pic.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual([PNG_DATA_URL, PNG_DATA_URL]))
    expect(requested).toEqual(['/home/u/site/pages/my pic.png'])
  })

  it('reads a path spelled with doubled slashes once', async () => {
    const requested = serveFiles({ '/home/u/site/pages/a.png': PNG })
    renderViewer(<HtmlViewer filePath={FILE} content={'<img src="a.png"><img src=".//a.png"><img src=".///a.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual([PNG_DATA_URL, PNG_DATA_URL, PNG_DATA_URL]))
    expect(requested).toEqual(['/home/u/site/pages/a.png'])
  })

  it('leaves scheme, protocol-relative, site-root and drive sources as written and reads nothing', () => {
    const requested = serveFiles({})
    const content = [
      '<img src="https://example.com/a.png">',
      '<img src="//example.com/b.png">',
      '<img src="/img/c.png">',
      '<img src="C:/img/d.png">',
      '<img src="data:image/png;base64,AAAA">',
      '<img src="#frag">',
    ].join('')
    renderViewer(<HtmlViewer filePath={FILE} content={content} />)
    expect(frame().getAttribute('srcdoc')).toBe(content)
    expect(requested).toEqual([])
  })

  it('sends no request and renders at once when the file has no relative image', () => {
    const requested = serveFiles({})
    renderViewer(<HtmlViewer filePath={FILE} content={'<p>zzq plain</p>'} />)
    expect(frame().getAttribute('srcdoc')).toBe('<p>zzq plain</p>')
    expect(requested).toEqual([])
  })

  it('leaves a refused or missing file broken and names the refusal above the frame', async () => {
    const requested = serveFiles({}, (path) => (path.endsWith('refused.png')
      ? HttpResponse.json({ error: 'zzq path is sensitive' }, { status: 403 })
      : HttpResponse.json({ error: 'not found' }, { status: 404 })))
    const content = '<p>zzq body</p><img src="refused.png"><img src="missing.png">'
    renderViewer(<HtmlViewer filePath={FILE} content={content} />)
    await waitFor(() => expect(screen.getByTestId('html-preview-image-error')).toHaveTextContent(
      i18nT('components.fileRenderers.html_preview_images_failed'),
    ))
    // Either refusal may land first; the notice names one of them.
    expect(screen.getByTestId('html-preview-image-error').textContent).toMatch(/zzq path is sensitive|not found/)
    expect(requested).toHaveLength(2)
    expect(frame().getAttribute('srcdoc')).toBe(content)
  })

  it('leaves a non-image file broken and shows the gateway refusing it', async () => {
    // The route's own answer for a file whose bytes are not an image.
    serveFiles({}, () => HttpResponse.json({ error: 'file content is not a recognized format' }, { status: 403 }))
    const content = '<p>zzq body</p><img src="notes.txt">'
    renderViewer(<HtmlViewer filePath={FILE} content={content} />)
    await waitFor(() => expect(screen.getByTestId('html-preview-image-error')).toHaveTextContent('file content is not a recognized format'))
    expect(frame().getAttribute('srcdoc')).toBe(content)
  })

  it("replaces the file's own CSP so it cannot block the inlined images", async () => {
    serveFiles({ '/home/u/site/pages/a.png': PNG })
    renderViewer(<HtmlViewer filePath={FILE} content={'<head><meta http-equiv="content-security-policy" content="img-src https:"></head><img src="a.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual([PNG_DATA_URL]))
    const html = frame().getAttribute('srcdoc') ?? ''
    expect(html.startsWith(INLINED_PREFIX)).toBe(true)
    expect(html.toLowerCase().split('http-equiv="content-security-policy"')).toHaveLength(2)
  })

  it('shows a dropped read above the frame and still inlines the rest', async () => {
    serveFiles({}, (path) => (path.endsWith('drop.png')
      ? HttpResponse.error()
      : new HttpResponse(PNG, { headers: { 'Content-Type': 'image/png' } })))
    renderViewer(<HtmlViewer filePath={FILE} content={'<img src="drop.png"><img src="a.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual(['drop.png', PNG_DATA_URL]))
    expect(screen.getByTestId('html-preview-image-error')).toBeInTheDocument()
  })

  it('keeps the CSP first and every image on data: whatever the source doctype and head hold', async () => {
    serveFiles({ '/home/u/site/pages/a.png': PNG, '/home/u/site/pages/b.png': PNG })
    const content = `<!DOCTYPE html PUBLIC '"><!--'><html><head><meta http-equiv="Content-Security-Policy" content="img-src https:"><title><!--</title></head><style>img{background:url(https://example.com/x)}</style></head><body><img src="a.png"><p>--></p><img src="b.png"><!--`
    renderViewer(<HtmlViewer filePath={FILE} content={content} />)
    // How much of the crafted source survives as elements is the parser's call;
    // what must hold is that every image that does is a data: URL under the CSP.
    await waitFor(() => expect(frameImageSrcs()).toContain(PNG_DATA_URL))
    expect(frameImageSrcs().every((src) => src === PNG_DATA_URL)).toBe(true)
    expect(frame().getAttribute('srcdoc')?.startsWith(INLINED_PREFIX)).toBe(true)
  })

  it('leaves an image over the per-image ceiling as written', async () => {
    serveFiles({
      '/home/u/site/pages/big.png': new Uint8Array(INLINE_LIMITS.imageBytes + 1),
      '/home/u/site/pages/a.png': PNG,
    })
    renderViewer(<HtmlViewer filePath={FILE} content={'<img src="big.png"><img src="a.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual(['big.png', PNG_DATA_URL]))
  })

  it('renders the text at the timeout with a slow image left as written', async () => {
    // shouldAdvanceTime keeps React Query's own zero-delay notify timers running.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true })
    const requested = serveFiles({}, async () => {
      await delay('infinite')
      return HttpResponse.json({ error: 'unreachable' }, { status: 500 })
    })
    const content = '<p>zzq text</p><img src="slow.png">'
    renderViewer(<HtmlViewer filePath={FILE} content={content} />)
    await waitFor(() => expect(requested).toEqual(['/home/u/site/pages/slow.png']))
    expect(frame().getAttribute('srcdoc')).toBe('')
    await act(() => vi.advanceTimersByTimeAsync(INLINE_LIMITS.timeoutMs))
    await waitFor(() => expect(frame().getAttribute('srcdoc')).toBe(content))
  })

  it('honours a relative <base href>', async () => {
    const requested = serveFiles({ '/home/u/site/assets/a.png': PNG })
    renderViewer(<HtmlViewer filePath={FILE} content={'<base href="../assets/"><img src="a.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual([PNG_DATA_URL]))
    expect(requested).toEqual(['/home/u/site/assets/a.png'])
  })

  it('turns the pass off for a remote <base href>', () => {
    const requested = serveFiles({})
    const content = '<base href="https://example.com/"><img src="a.png">'
    renderViewer(<HtmlViewer filePath={FILE} content={content} />)
    expect(frame().getAttribute('srcdoc')).toBe(content)
    expect(requested).toEqual([])
  })

  it('resolves against a Windows file folder', async () => {
    const requested = serveFiles({ 'C:/site/img/a.png': PNG })
    renderViewer(<HtmlViewer filePath={'C:\\site\\pages\\page.html'} content={'<img src="../img/a.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual([PNG_DATA_URL]))
    expect(requested).toEqual(['C:/site/img/a.png'])
  })
})

describe('inlineRelativeImages document budget', () => {
  it('charges each of 100 references to one large image, leaving the rest as written', async () => {
    const big = new Uint8Array(1024 * 1024)
    big.set(PNG)
    const requested = serveFiles({ '/home/u/site/pages/big.png': big })
    const content = '<img src="big.png">'.repeat(100)
    // The budget is under test, not the deadline: give the read all the time it needs.
    const { html } = await inlineRelativeImages(content, FILE, undefined, { ...INLINE_LIMITS, timeoutMs: 60_000 })
    const urlLength = 'data:image/png;base64,'.length + Math.ceil(big.byteLength / 3) * 4
    const fits = Math.floor(INLINE_LIMITS.documentBytes / urlLength)
    const srcs = imageSrcs(html)
    expect(requested).toEqual(['/home/u/site/pages/big.png'])
    expect(srcs.filter((src) => src.startsWith('data:'))).toHaveLength(fits)
    expect(srcs.slice(fits)).toEqual(Array(100 - fits).fill('big.png'))
    expect(html.length).toBeLessThan(INLINE_LIMITS.documentBytes + content.length + INLINED_PREFIX.length)
  })

  it('keeps files in document order however the parallel reads come back', async () => {
    // Large enough that the data: prefix is small beside the base64 text, so the
    // budget can hold exactly two of the three files.
    const img = new Uint8Array(3000)
    img.set(PNG)
    const url = `data:image/png;base64,${btoa(String.fromCharCode(...img))}`
    // shouldAdvanceTime keeps the reads' own zero-delay timers running.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true })
    const events: string[] = []
    let cRequested!: () => void
    const c = new Promise<void>((resolve) => { cRequested = resolve })
    serveFiles({}, async (path) => {
      if (path.endsWith('c.png')) { events.push('c requested'); cRequested() }
      // The first image answers last: once the third is asked for, or a fake second later.
      if (path.endsWith('a.png')) { await Promise.race([c, delay(1000)]); events.push('a answered') }
      if (path.endsWith('b.png')) events.push('b answered')
      return new HttpResponse(img, { headers: { 'Content-Type': 'image/png' } })
    })
    const content = '<img src="a.png"><img src="b.png"><img src="c.png">'
    const pass = inlineRelativeImages(content, FILE, undefined, {
      ...INLINE_LIMITS,
      parallel: 2,
      documentBytes: url.length * 2,
    })
    await vi.waitFor(() => expect(events).toContain('b answered'))
    await vi.advanceTimersByTimeAsync(1000)
    const { html } = await pass
    // The third file is not asked for while the first is still out.
    expect(events.indexOf('c requested') === -1 || events.indexOf('c requested') > events.indexOf('a answered')).toBe(true)
    expect(imageSrcs(html)).toEqual([url, url, 'c.png'])
  })

  it.each([
    ['the failure answers first', 'missing.png', 'a.png'],
    ['the image answers first', 'a.png', 'missing.png'],
  ])('reports a failure and keeps the image whichever settles first: %s', async (_, first, second) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true })
    serveFiles({}, async (path) => {
      if (path.endsWith(second)) await delay(1000)
      return path.endsWith('missing.png')
        ? HttpResponse.json({ error: 'not found' }, { status: 404 })
        : new HttpResponse(PNG, { headers: { 'Content-Type': 'image/png' } })
    })
    const content = '<img src="missing.png"><img src="a.png">'
    const pass = inlineRelativeImages(content, FILE, undefined)
    await vi.advanceTimersByTimeAsync(1000)
    const { html, failure } = await pass
    expect(failure).toEqual({ message: 'not found', status: 404 })
    expect(imageSrcs(html)).toEqual(['missing.png', PNG_DATA_URL])
  })

  it('counts a read still out at the deadline as timed out, even if it later fails', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true })
    const requested = serveFiles({}, async () => {
      await delay(INLINE_LIMITS.timeoutMs * 2)
      return HttpResponse.json({ error: 'not found' }, { status: 404 })
    })
    const pass = inlineRelativeImages('<img src="late.png">', FILE, undefined)
    await vi.waitFor(() => expect(requested).toHaveLength(1))
    await vi.advanceTimersByTimeAsync(INLINE_LIMITS.timeoutMs)
    const result = await pass
    await vi.advanceTimersByTimeAsync(INLINE_LIMITS.timeoutMs)
    expect(result).toEqual({ html: '<img src="late.png">', failure: null })
  })

  it('keeps a failure that came back even when its batch peer is cut off by the deadline', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true })
    const requested = serveFiles({}, async (path) => {
      if (path.endsWith('slow.png')) await delay('infinite')
      return HttpResponse.json({ error: 'not found' }, { status: 404 })
    })
    const pass = inlineRelativeImages('<img src="missing.png"><img src="slow.png">', FILE, undefined)
    await vi.waitFor(() => expect(requested).toHaveLength(2))
    await vi.advanceTimersByTimeAsync(INLINE_LIMITS.timeoutMs)
    const { failure } = await pass
    expect(failure).toEqual({ message: 'not found', status: 404 })
  })

  it('charges two repeated images in document order', async () => {
    serveFiles({ '/home/u/site/pages/a.png': PNG, '/home/u/site/pages/b.png': PNG })
    const content = '<img src="a.png"><img src="b.png"><img src="a.png"><img src="b.png">'
    const { html } = await inlineRelativeImages(content, FILE, undefined, {
      ...INLINE_LIMITS,
      documentBytes: PNG_DATA_URL.length * 3,
    })
    expect(imageSrcs(html)).toEqual([PNG_DATA_URL, PNG_DATA_URL, PNG_DATA_URL, 'b.png'])
  })

  it('inlines an occurrence that fills the budget exactly, and not one past it', async () => {
    serveFiles({ '/home/u/site/pages/a.png': PNG })
    const content = '<img src="a.png"><img src="a.png">'
    const exact = await inlineRelativeImages(content, FILE, undefined, {
      ...INLINE_LIMITS,
      documentBytes: PNG_DATA_URL.length * 2,
    })
    expect(imageSrcs(exact.html)).toEqual([PNG_DATA_URL, PNG_DATA_URL])
    const short = await inlineRelativeImages(content, FILE, undefined, {
      ...INLINE_LIMITS,
      documentBytes: PNG_DATA_URL.length * 2 - 1,
    })
    expect(imageSrcs(short.html)).toEqual([PNG_DATA_URL, 'a.png'])
  })
})
