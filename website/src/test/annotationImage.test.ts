/**
 * Reading a staged image for the annotator: the bytes the tile already shows
 * (same-origin `/api/file-raw`), as a data URL the pad embeds, with the
 * picture's own pixel size so the annotated export keeps its resolution.
 * An image the gateway no longer serves, or bytes that do not decode, reject:
 * the pad then says it could not open the image instead of a blank canvas.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { loadAnnotationImage } from '../components/chat-input/annotationImage'

/** happy-dom never decodes pixels, so the element's load is driven by hand. */
function stubImage(result: { width: number; height: number } | 'error') {
  class FakeImage {
    naturalWidth = 0
    naturalHeight = 0
    onload: (() => void) | null = null
    onerror: (() => void) | null = null
    set src(_v: string) {
      queueMicrotask(() => {
        if (result === 'error') { this.onerror?.(); return }
        this.naturalWidth = result.width
        this.naturalHeight = result.height
        this.onload?.()
      })
    }
  }
  vi.stubGlobal('Image', FakeImage)
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('loadAnnotationImage', () => {
  it('returns the image as a data URL with its type and natural size', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['png-bytes'], { type: 'image/png' }), { status: 200 })))
    stubImage({ width: 1200, height: 800 })
    const img = await loadAnnotationImage('/api/file-raw?path=%2Fx%2Fshot.png')
    expect(fetch).toHaveBeenCalledWith('/api/file-raw?path=%2Fx%2Fshot.png')
    expect(img.mimeType).toBe('image/png')
    expect(img.dataURL).toMatch(/^data:image\/png;base64,/)
    expect(img).toMatchObject({ width: 1200, height: 800 })
  })

  it('rejects when the gateway no longer serves the file', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('gone', { status: 404 })))
    stubImage({ width: 1, height: 1 })
    await expect(loadAnnotationImage('/api/file-raw?path=%2Fx%2Fgone.png')).rejects.toThrow()
  })

  it('rejects bytes that do not decode as an image', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['nope'], { type: 'image/png' }), { status: 200 })))
    stubImage('error')
    await expect(loadAnnotationImage('/api/file-raw?path=%2Fx%2Fbad.png')).rejects.toThrow()
  })

  // An SVG with no width/height of its own decodes at 0×0: a background of no
  // size would export the strokes alone and replace the picture with them.
  it('rejects an image that has no size of its own', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['<svg/>'], { type: 'image/svg+xml' }), { status: 200 })))
    stubImage({ width: 0, height: 0 })
    await expect(loadAnnotationImage('/api/file-raw?path=%2Fx%2Ficon.svg')).rejects.toThrow()
  })
})
