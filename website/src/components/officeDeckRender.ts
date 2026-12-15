/**
 * Draws a .pptx / .ppt deck's slides in the browser with @silurus/ooxml
 * (MIT; a Rust/WASM parser and a Canvas renderer), one PNG per slide.
 *
 * `OfficeSlidesRenderer` loads this module on demand (a dynamic import), so the
 * parser, its WASM and the fonts are fetched only when a deck is opened. The
 * bytes it draws come from /api/file-office-deck, which hands them over only
 * after the deck's text passed the credential and exfiltration-URL screens.
 * Anything this module cannot draw throws, and the caller falls back to the
 * gateway's LibreOffice path (/api/file-office-slides).
 *
 * Fonts: the Carlito and Caladea stand-ins for Calibri and Cambria, declared in
 * officeFonts.ts and shared with the workbook and document render.
 */
import { officeFontFaceDeclarations as fontFaces } from './officeFonts'

/** Same width and slide cap as the LibreOffice path (SLIDE_WIDTH_PX, MAX_SLIDES
 *  in dashboard/handlers/office_slides.py), so both draw the same pager. */
const SLIDE_WIDTH_PX = 1280
const MAX_SLIDES = 500

export type BrowserDeck = {
  count: number
  truncated: boolean
  slides: { n: number; width: number; height: number; blob: Blob }[]
}

function canvasPng(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob(blob => (blob ? resolve(blob) : reject(new Error('slide could not be encoded'))), 'image/png')
  })
}

/** Draw every shown slide of *bytes* (hidden slides are skipped, as LibreOffice's
 *  PDF export skips them). Throws when ooxml cannot open the deck. */
export async function renderDeckInBrowser(bytes: ArrayBuffer, legacy: boolean, signal?: AbortSignal): Promise<BrowserDeck> {
  const { PptxPresentation, fontFiles, officeFontSubstitutions } = await import('@silurus/ooxml/pptx')
  const legacyPpt = legacy ? (await import('@silurus/ooxml-legacy-office/ppt')).legacyPpt : undefined
  signal?.throwIfAborted()
  const fonts = [fontFiles({ faces: fontFaces, substitutions: officeFontSubstitutions })]
  const pres = await PptxPresentation.load(bytes, legacyPpt ? { fonts, legacyPpt } : { fonts })
  try {
    const canvas = document.createElement('canvas')
    const slides: BrowserDeck['slides'] = []
    let truncated = false
    for (let i = 0; i < pres.slideCount; i++) {
      signal?.throwIfAborted()
      if (pres.isHidden(i)) continue
      if (slides.length >= MAX_SLIDES) { truncated = true; break }
      await pres.renderSlide(canvas, i, { width: SLIDE_WIDTH_PX, dpr: 1 })
      slides.push({ n: slides.length + 1, width: canvas.width, height: canvas.height, blob: await canvasPng(canvas) })
    }
    if (slides.length === 0) throw new Error('deck has no slides to show')
    return { count: slides.length, truncated, slides }
  } finally {
    pres.destroy()
  }
}
