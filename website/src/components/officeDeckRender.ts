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
 * Fonts: decks name Office fonts no browser has. Without a substitute the
 * canvas falls back to a wider face and text overflows its boxes (a dense
 * table wraps mid-word). Carlito and Caladea are the metric-compatible
 * substitutes for Calibri and Cambria (SIL OFL 1.1, vendored under src/assets/fonts/), served
 * from the dashboard's own origin; ooxml asks for a face only when a deck uses
 * it, and never contacts a font host. Latin and Latin Extended cover the
 * Office fonts' own character sets.
 */
import type { FontFaceDeclaration } from '@silurus/ooxml/pptx'
import carlitoLatin400 from '../assets/fonts/carlito/carlito-latin-400-normal.woff2?url'
import carlitoLatin400i from '../assets/fonts/carlito/carlito-latin-400-italic.woff2?url'
import carlitoLatin700 from '../assets/fonts/carlito/carlito-latin-700-normal.woff2?url'
import carlitoLatin700i from '../assets/fonts/carlito/carlito-latin-700-italic.woff2?url'
import carlitoExt400 from '../assets/fonts/carlito/carlito-latin-ext-400-normal.woff2?url'
import carlitoExt400i from '../assets/fonts/carlito/carlito-latin-ext-400-italic.woff2?url'
import carlitoExt700 from '../assets/fonts/carlito/carlito-latin-ext-700-normal.woff2?url'
import carlitoExt700i from '../assets/fonts/carlito/carlito-latin-ext-700-italic.woff2?url'
import caladeaLatin400 from '../assets/fonts/caladea/caladea-latin-400-normal.woff2?url'
import caladeaLatin400i from '../assets/fonts/caladea/caladea-latin-400-italic.woff2?url'
import caladeaLatin700 from '../assets/fonts/caladea/caladea-latin-700-normal.woff2?url'
import caladeaLatin700i from '../assets/fonts/caladea/caladea-latin-700-italic.woff2?url'
import caladeaExt400 from '../assets/fonts/caladea/caladea-latin-ext-400-normal.woff2?url'
import caladeaExt400i from '../assets/fonts/caladea/caladea-latin-ext-400-italic.woff2?url'
import caladeaExt700 from '../assets/fonts/caladea/caladea-latin-ext-700-normal.woff2?url'
import caladeaExt700i from '../assets/fonts/caladea/caladea-latin-ext-700-italic.woff2?url'
import officeFontFaces from '../assets/fonts/officeFontFaces.json'

/** Same width and slide cap as the LibreOffice path (SLIDE_WIDTH_PX, MAX_SLIDES
 *  in dashboard/handlers/office_slides.py), so both draw the same pager. */
const SLIDE_WIDTH_PX = 1280
const MAX_SLIDES = 500

function faces(family: string, latin: string[], ext: string[]): FontFaceDeclaration[] {
  const styles: Array<[string, string]> = [['400', 'normal'], ['400', 'italic'], ['700', 'normal'], ['700', 'italic']]
  return styles.flatMap(([weight, style], i) => [
    { family, url: latin[i], weight, style, unicodeRange: officeFontFaces.unicodeRange.latin },
    { family, url: ext[i], weight, style, unicodeRange: officeFontFaces.unicodeRange.latinExt },
  ])
}

// The family names and the subsets' unicode ranges live in officeFontFaces.json:
// they are font metadata, not copy.
const fontFaces: FontFaceDeclaration[] = [
  ...faces(officeFontFaces.families.carlito, [carlitoLatin400, carlitoLatin400i, carlitoLatin700, carlitoLatin700i], [carlitoExt400, carlitoExt400i, carlitoExt700, carlitoExt700i]),
  ...faces(officeFontFaces.families.caladea, [caladeaLatin400, caladeaLatin400i, caladeaLatin700, caladeaLatin700i], [caladeaExt400, caladeaExt400i, caladeaExt700, caladeaExt700i]),
].map(face => ({ ...face, url: new URL(face.url as string, window.location.href).href }))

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
