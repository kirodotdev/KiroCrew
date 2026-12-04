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

/** The `src` of every `<img>` in the frame's document, in order. */
function frameImageSrcs(): string[] {
  const doc = new DOMParser().parseFromString(frame().getAttribute('srcdoc') ?? '', 'text/html')
  return Array.from(doc.querySelectorAll('img')).map((img) => img.getAttribute('src') ?? '')
}

async function frameLoaded() {
  await waitFor(() => expect(frame().getAttribute('srcdoc')).not.toBe(''))
}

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
    expect(frame().getAttribute('srcdoc')).toMatch(/^<!DOCTYPE html>/)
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
    const doc = new DOMParser().parseFromString(frame().getAttribute('srcdoc') ?? '', 'text/html')
    const first = doc.head.firstElementChild
    expect(first?.getAttribute('http-equiv')).toBe('Content-Security-Policy')
    expect(first?.getAttribute('content')).toBe(INLINED_CSP)
  })

  it('decodes the reference and drops its query and fragment, reading a shared file once', async () => {
    const requested = serveFiles({ '/home/u/site/pages/my pic.png': PNG })
    renderViewer(<HtmlViewer filePath={FILE} content={'<img src="my%20pic.png?v=2#x"><img src="./my%20pic.png">'} />)
    await waitFor(() => expect(frameImageSrcs()).toEqual([PNG_DATA_URL, PNG_DATA_URL]))
    expect(requested).toEqual(['/home/u/site/pages/my pic.png'])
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

  it('leaves a refused, missing or non-image file broken, with no error shown', async () => {
    const requested = serveFiles({}, (path) => {
      if (path.endsWith('refused.png')) return HttpResponse.json({ error: 'denied' }, { status: 403 })
      if (path.endsWith('text.png')) return new HttpResponse('zzq', { headers: { 'Content-Type': 'text/plain' } })
      return HttpResponse.json({ error: 'not found' }, { status: 404 })
    })
    const content = '<p>zzq body</p><img src="refused.png"><img src="missing.png"><img src="text.png">'
    renderViewer(<HtmlViewer filePath={FILE} content={content} />)
    await waitFor(() => expect(requested).toHaveLength(3))
    await frameLoaded()
    expect(frame().getAttribute('srcdoc')).toBe(content)
    expect(screen.queryByRole('alert')).toBeNull()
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
  it('leaves an image that would pass the document budget as written', async () => {
    serveFiles({
      '/home/u/site/pages/a.png': PNG,
      '/home/u/site/pages/b.png': PNG,
    })
    const content = '<img src="a.png"><img src="b.png">'
    const html = await inlineRelativeImages(content, FILE, undefined, {
      ...INLINE_LIMITS,
      parallel: 1,
      documentBytes: PNG.byteLength + 1,
    })
    const doc = new DOMParser().parseFromString(html, 'text/html')
    expect(Array.from(doc.querySelectorAll('img')).map((img) => img.getAttribute('src'))).toEqual([PNG_DATA_URL, 'b.png'])
  })
})
