import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// The real parser is WASM and draws to a canvas jsdom cannot paint, so the
// presentation is a fake that records what the renderer asks of it.
const ooxml = vi.hoisted(() => ({
  load: vi.fn(),
  fontFiles: vi.fn((opts: unknown) => ({ source: opts })),
  legacyPpt: { kind: 'legacy-ppt' },
}))

vi.mock('@silurus/ooxml/pptx', () => ({
  PptxPresentation: { load: ooxml.load },
  fontFiles: ooxml.fontFiles,
  officeFontSubstitutions: [{ for: 'Calibri', use: 'Carlito' }],
}))
vi.mock('@silurus/ooxml-legacy-office/ppt', () => ({ legacyPpt: ooxml.legacyPpt }))

import { renderDeckInBrowser } from './officeDeckRender'

function fakePresentation(count: number, hidden: number[] = []) {
  return {
    slideCount: count,
    isHidden: (i: number) => hidden.includes(i),
    renderSlide: vi.fn(async (canvas: HTMLCanvasElement) => { canvas.width = 1280; canvas.height = 720 }),
    destroy: vi.fn(),
  }
}

describe('renderDeckInBrowser', () => {
  beforeEach(() => {
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(function (this: HTMLCanvasElement, cb: BlobCallback) {
      cb(new Blob(['png'], { type: 'image/png' }))
    })
  })
  afterEach(() => { vi.restoreAllMocks(); ooxml.load.mockReset(); ooxml.fontFiles.mockClear() })

  it('draws every shown slide as a 1280 px PNG and frees the presentation', async () => {
    const pres = fakePresentation(3, [1])
    ooxml.load.mockResolvedValue(pres)
    const deck = await renderDeckInBrowser(new ArrayBuffer(4), false)
    expect(deck.count).toBe(2)
    expect(deck.truncated).toBe(false)
    expect(deck.slides.map(s => [s.n, s.width, s.height])).toEqual([[1, 1280, 720], [2, 1280, 720]])
    expect(pres.renderSlide).toHaveBeenCalledWith(expect.any(HTMLCanvasElement), 0, { width: 1280, dpr: 1 })
    expect(pres.renderSlide).not.toHaveBeenCalledWith(expect.anything(), 1, expect.anything())
    expect(pres.destroy).toHaveBeenCalledOnce()
    // The bundled Carlito/Caladea faces reach ooxml from this origin, no legacy reader.
    const opts = ooxml.load.mock.calls[0][1] as { fonts: unknown[]; legacyPpt?: unknown }
    expect(opts.legacyPpt).toBeUndefined()
    const faces = (ooxml.fontFiles.mock.calls[0][0] as { faces: { family: string; url: string }[] }).faces
    expect(new Set(faces.map(f => f.family))).toEqual(new Set(['Carlito', 'Caladea']))
    expect(faces.every(f => f.url.startsWith(window.location.origin))).toBe(true)
  })

  it('passes the legacy reader for a .ppt', async () => {
    ooxml.load.mockResolvedValue(fakePresentation(1))
    await renderDeckInBrowser(new ArrayBuffer(4), true)
    expect((ooxml.load.mock.calls[0][1] as { legacyPpt: unknown }).legacyPpt).toBe(ooxml.legacyPpt)
  })

  it('caps the deck at 500 slides and says so', async () => {
    ooxml.load.mockResolvedValue(fakePresentation(502))
    const deck = await renderDeckInBrowser(new ArrayBuffer(4), false)
    expect(deck.count).toBe(500)
    expect(deck.truncated).toBe(true)
  })

  it('throws for a deck with nothing to show, still freeing it', async () => {
    const pres = fakePresentation(1, [0])
    ooxml.load.mockResolvedValue(pres)
    await expect(renderDeckInBrowser(new ArrayBuffer(4), false)).rejects.toThrow('no slides')
    expect(pres.destroy).toHaveBeenCalledOnce()
  })

  it('stops when the panel aborts', async () => {
    ooxml.load.mockResolvedValue(fakePresentation(2))
    const ctl = new AbortController()
    ctl.abort()
    await expect(renderDeckInBrowser(new ArrayBuffer(4), false, ctl.signal)).rejects.toThrow()
    expect(ooxml.load).not.toHaveBeenCalled()
  })

  it('rejects when a slide cannot be encoded', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((cb: BlobCallback) => { cb(null) })
    ooxml.load.mockResolvedValue(fakePresentation(1))
    await expect(renderDeckInBrowser(new ArrayBuffer(4), false)).rejects.toThrow('encoded')
  })
})
