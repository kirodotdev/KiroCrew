import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import {
  ImageViewer,
  SvgViewer,
  CsvViewer,
  JsonViewer,
  JsonlViewer,
  HtmlViewer,
  PdfViewer,
} from './FileRenderers'
import { i18nT } from '../i18n/t'
import { fmtNumber } from '../i18n/format'
import { svgShadow } from '../test/svgShadow'

describe('ImageViewer', () => {
  it('fetches the raw bytes by encoded path and names the image by basename', () => {
    render(<ImageViewer filePath="/zzq dir/pic name.png" />)
    const img = screen.getByAltText('pic name.png') as HTMLImageElement
    expect(img.getAttribute('src')).toBe('/api/file-raw?path=%2Fzzq%20dir%2Fpic%20name.png')
    expect(img.getAttribute('draggable')).toBe('false')
  })
})

describe('SvgViewer', () => {
  it('keeps ordinary SVG markup and strips a script element', () => {
    const { container } = render(
      <SvgViewer content={'<svg><circle r="4" /><script>zzqPwn()</script></svg>'} />,
    )
    const shadow = svgShadow(container)
    expect(shadow?.querySelector('circle')).toBeTruthy()
    expect(shadow?.querySelector('script')).toBeNull()
    expect(shadow?.innerHTML).not.toContain('zzqPwn')
  })
})

describe('CsvViewer', () => {
  it('renders a header row plus body cells', () => {
    render(<CsvViewer filePath="/zzq.csv" content={'a,b\n1,2\n3,4\n'} />)
    expect(screen.getByRole('columnheader', { name: 'a' })).toBeInTheDocument()
    expect(screen.getAllByRole('row')).toHaveLength(3)
    expect(screen.getByRole('cell', { name: '4' })).toBeInTheDocument()
  })

  it('splits on tabs for a .tsv file', () => {
    render(<CsvViewer filePath="/zzq.tsv" content={'h1\th2\nv1\tv2'} />)
    expect(screen.getByRole('columnheader', { name: 'h2' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: 'v2' })).toBeInTheDocument()
  })

  it('honours quoting: a quoted delimiter stays in the cell and "" is one quote', () => {
    render(<CsvViewer filePath="/zzq.csv" content={'h\n"a,b"\n"say ""hi"""'} />)
    expect(screen.getByRole('cell', { name: 'a,b' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: 'say "hi"' })).toBeInTheDocument()
  })

  it('reports an empty file instead of an empty table', () => {
    render(<CsvViewer filePath="/zzq.csv" content={'\n  \n'} />)
    expect(screen.getByText(i18nT('components.fileRenderers.empty_file'))).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('caps the body at 500 rows and says how many there really are', () => {
    const content = ['h', ...Array.from({ length: 512 }, (_, i) => `r${i}`)].join('\n')
    render(<CsvViewer filePath="/zzq.csv" content={content} />)
    // 500 body rows + the header row
    expect(screen.getAllByRole('row')).toHaveLength(501)
    expect(screen.getByText(/512/)).toBeInTheDocument()
    expect(screen.queryByRole('cell', { name: 'r511' })).not.toBeInTheDocument()
  })
})

describe('JsonViewer', () => {
  it('renders every scalar leaf type', () => {
    render(<JsonViewer content={'{"n":null,"b":true,"i":42,"s":"zzq"}'} />)
    expect(screen.getByText(i18nT('components.fileRenderers.null'))).toBeInTheDocument()
    expect(screen.getByText('true')).toBeInTheDocument()
    expect(screen.getByText('42')).toBeInTheDocument()
    expect(screen.getByText('"zzq"')).toBeInTheDocument()
  })

  it('truncates a long string leaf and marks it with an ellipsis outside the quotes', () => {
    render(<JsonViewer content={JSON.stringify({ s: 'z'.repeat(240) })} />)
    // the ellipsis sits OUTSIDE the quotes, in the same span as the value
    const leaf = screen.getByText(/^"z{200}"…$/)
    expect(leaf).toBeInTheDocument()
  })

  it('collapses and re-expands a nested node', () => {
    render(<JsonViewer content={'{"deep":{"deeper":{"leaf":1}}}'} />)
    // depth >= 2 starts collapsed, so the leaf is hidden behind a count summary
    expect(screen.queryByText('1')).not.toBeInTheDocument()
    const collapsed = screen.getByText(new RegExp(i18nT('components.fileRenderers.items_count', { count: 1, n: '1' })))
    fireEvent.click(collapsed.closest('button')!)
    expect(screen.getByText('1')).toBeInTheDocument()
  })

  it('caps an array at 200 entries and reports the remainder', () => {
    render(<JsonViewer content={JSON.stringify(Array.from({ length: 231 }, (_, i) => i))} />)
    expect(screen.getByText('199')).toBeInTheDocument()
    expect(screen.queryByText('200')).not.toBeInTheDocument()
    expect(
      screen.getByText(new RegExp(i18nT('components.fileRenderers.more_count', { count: 31, n: '31' }))),
    ).toBeInTheDocument()
  })

  it('surfaces the parse error with a raw preview for invalid JSON', () => {
    render(<JsonViewer content={'{zzq'} />)
    expect(
      screen.getByText(new RegExp(i18nT('components.fileRenderers.invalid_json'))),
    ).toBeInTheDocument()
    expect(screen.getByText(/\{zzq/)).toBeInTheDocument()
  })

  it('marks the preview as truncated past 2000 characters', () => {
    render(<JsonViewer content={'{'.repeat(2400)} />)
    const shown = screen.getByText(
      i18nT('components.fileRenderers.showing_raw_content_truncated_count', {
        count: fmtNumber(2400),
        shown: fmtNumber(2000),
      }),
    )
    expect(shown).toBeInTheDocument()
  })
})

describe('JsonlViewer', () => {
  function jsonl(n: number) {
    return Array.from({ length: n }, (_, i) => JSON.stringify({ i })).join('\n')
  }

  it('pages in the next 100 lines when the scroll reaches the bottom', () => {
    const { container } = render(<JsonlViewer content={jsonl(150)} />)
    const scroller = container.firstChild as HTMLDivElement

    expect(
      screen.getByText(i18nT('components.fileRenderers.scroll_for_more_count', { count: 50 })),
    ).toBeInTheDocument()

    Object.defineProperty(scroller, 'scrollHeight', { value: 1000, configurable: true })
    Object.defineProperty(scroller, 'clientHeight', { value: 400, configurable: true })
    scroller.scrollTop = 600
    fireEvent.scroll(scroller)

    expect(
      screen.queryByText(i18nT('components.fileRenderers.scroll_for_more_count', { count: 50 })),
    ).not.toBeInTheDocument()
  })

  it('ignores a scroll that has not reached the bottom', () => {
    const { container } = render(<JsonlViewer content={jsonl(150)} />)
    const scroller = container.firstChild as HTMLDivElement
    Object.defineProperty(scroller, 'scrollHeight', { value: 1000, configurable: true })
    Object.defineProperty(scroller, 'clientHeight', { value: 100, configurable: true })
    scroller.scrollTop = 10
    fireEvent.scroll(scroller)

    expect(
      screen.getByText(i18nT('components.fileRenderers.scroll_for_more_count', { count: 50 })),
    ).toBeInTheDocument()
  })

  it('does not offer paging when everything already fits', () => {
    const { container } = render(<JsonlViewer content={jsonl(3)} />)
    const scroller = container.firstChild as HTMLDivElement
    fireEvent.scroll(scroller)
    expect(screen.getByText(i18nT('components.fileRenderers.lines_count', { count: 3, n: '3' }))).toBeInTheDocument()
  })
})

describe('HtmlViewer', () => {
  it('sandboxes the preview iframe with no allowances', () => {
    render(<HtmlViewer content={'<p>zzq body</p>'} />)
    const frame = screen.getByTitle(
      i18nT('components.fileRenderers.html_preview'),
    ) as HTMLIFrameElement
    expect(frame.getAttribute('sandbox')).toBe('')
    expect(frame.getAttribute('srcdoc')).toBe('<p>zzq body</p>')
  })

  const PNG_B64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
  const pngResponse = () => new Response(
    Uint8Array.from(atob(PNG_B64), c => c.charCodeAt(0)),
    { status: 200, headers: { 'Content-Type': 'image/png' } },
  )
  const title = () => i18nT('components.fileRenderers.html_preview')

  it('renders a document with a relative image only after inlining it from file-raw', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => pngResponse())
    try {
      render(<HtmlViewer content={'<img src="../figma/zzq.png">'} filePath="/w/html/page.html" />)
      // Held back, never shown once with a broken image.
      expect(screen.queryByTitle(title())).toBeNull()
      const frame = await screen.findByTitle(title()) as HTMLIFrameElement
      expect(fetchSpy.mock.calls[0][0]).toBe('/api/file-raw?path=' + encodeURIComponent('/w/html/../figma/zzq.png'))
      expect(frame.getAttribute('sandbox')).toBe('')
      expect(frame.getAttribute('srcdoc')).toMatch(/<img src="data:image\/png;base64,/)
    } finally {
      fetchSpy.mockRestore()
    }
  })

  it('names the images the gateway would not serve in an ErrorNotice above the frame', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => (
      String(input).includes('ok.png') ? pngResponse() : new Response(null, { status: 403 })
    ))
    try {
      render(<HtmlViewer content={'<img src="ok.png"><img src="../zzq-secret.png">'} filePath="/w/page.html" />)
      const frame = await screen.findByTitle(title()) as HTMLIFrameElement
      expect(frame.getAttribute('srcdoc')).toMatch(/data:image\/png/)
      expect(frame.getAttribute('srcdoc')).toContain('src="../zzq-secret.png"')
      const notice = screen.getByTestId('html-viewer-images-error')
      expect(notice.textContent).toContain(i18nT('components.fileRenderers.images_not_loaded_count', { count: 1, n: '1' }))
      expect(notice.textContent).toContain('../zzq-secret.png')
    } finally {
      fetchSpy.mockRestore()
    }
  })

  it('aborts the in-flight pass when the file changes', async () => {
    const seen: (AbortSignal | undefined)[] = []
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((_input, init) => {
      seen.push(init?.signal ?? undefined)
      return new Promise<Response>((_, reject) => init?.signal?.addEventListener('abort', () => reject(new Error('aborted'))))
    })
    try {
      const { rerender } = render(<HtmlViewer content={'<img src="slow.png">'} filePath="/w/a.html" />)
      await waitFor(() => expect(seen.length).toBe(1))
      expect(seen[0]?.aborted).toBe(false)
      rerender(<HtmlViewer content={'<p>no images</p>'} filePath="/w/b.html" />)
      expect(seen[0]?.aborted).toBe(true)
    } finally {
      fetchSpy.mockRestore()
    }
  })

  it('renders a document without relative images synchronously and fetches nothing', () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    try {
      render(<HtmlViewer content={'<img src="https://e.com/zzq.png">'} filePath="/w/page.html" />)
      const frame = screen.getByTitle(title()) as HTMLIFrameElement
      expect(frame.getAttribute('srcdoc')).toBe('<img src="https://e.com/zzq.png">')
      expect(fetchSpy).not.toHaveBeenCalled()
    } finally {
      fetchSpy.mockRestore()
    }
  })

  it('keeps the previous frame while an update of the same file is inlined, and never shows another file\'s', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => pngResponse())
    try {
      const { rerender } = render(<HtmlViewer content={'<p>v1</p><img src="a.png">'} filePath="/w/page.html" />)
      const first = await screen.findByTitle(title()) as HTMLIFrameElement
      expect(first.getAttribute('srcdoc')).toContain('v1')

      // Same file, new content: the old document stays up until the new one is ready.
      rerender(<HtmlViewer content={'<p>v2</p><img src="a.png">'} filePath="/w/page.html" />)
      expect((screen.getByTitle(title()) as HTMLIFrameElement).getAttribute('srcdoc')).toContain('v1')
      await waitFor(() => expect((screen.getByTitle(title()) as HTMLIFrameElement).getAttribute('srcdoc')).toContain('v2'))

      // Different file: held back, the previous file's document is not shown.
      rerender(<HtmlViewer content={'<p>other</p><img src="b.png">'} filePath="/w/other.html" />)
      expect(screen.queryByTitle(title())).toBeNull()
      await waitFor(() => expect((screen.getByTitle(title()) as HTMLIFrameElement).getAttribute('srcdoc')).toContain('other'))
    } finally {
      fetchSpy.mockRestore()
    }
  })
})

describe('PdfViewer', () => {
  it('embeds the raw url and opens the same url in a new tab on request', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    render(<PdfViewer filePath="/zzq dir/a.pdf" />)

    const url = '/api/file-raw?path=%2Fzzq%20dir%2Fa.pdf'
    expect(
      screen.getByTitle(i18nT('components.fileRenderers.pdf_preview')).getAttribute('src'),
    ).toBe(url)

    fireEvent.click(
      screen.getByRole('button', { name: i18nT('components.fileRenderers.open_in_new_tab') }),
    )
    expect(open).toHaveBeenCalledWith(url, '_blank')
    open.mockRestore()
  })
})
