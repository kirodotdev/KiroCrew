/**
 * The Office metric-compatible font stand-ins every @silurus/ooxml render in
 * the file panel uses (officeDeckRender.ts for decks, officeDocRender.ts for
 * workbooks and documents).
 *
 * Office files name fonts no browser has. Without a substitute the canvas
 * falls back to a wider face and text overflows its boxes (a dense table
 * wraps mid-word). Carlito and Caladea are the metric-compatible substitutes
 * for Calibri and Cambria (SIL OFL 1.1, vendored under src/assets/fonts/),
 * served from the dashboard's own origin; ooxml asks for a face only when a
 * file uses it, and never contacts a font host. Latin and Latin Extended
 * cover the Office fonts' own character sets.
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

function faces(family: string, latin: string[], ext: string[]): FontFaceDeclaration[] {
  const styles: Array<[string, string]> = [['400', 'normal'], ['400', 'italic'], ['700', 'normal'], ['700', 'italic']]
  return styles.flatMap(([weight, style], i) => [
    { family, url: latin[i], weight, style, unicodeRange: officeFontFaces.unicodeRange.latin },
    { family, url: ext[i], weight, style, unicodeRange: officeFontFaces.unicodeRange.latinExt },
  ])
}

// The family names and the subsets' unicode ranges live in officeFontFaces.json:
// they are font metadata, not copy.
export const officeFontFaceDeclarations: FontFaceDeclaration[] = [
  ...faces(officeFontFaces.families.carlito, [carlitoLatin400, carlitoLatin400i, carlitoLatin700, carlitoLatin700i], [carlitoExt400, carlitoExt400i, carlitoExt700, carlitoExt700i]),
  ...faces(officeFontFaces.families.caladea, [caladeaLatin400, caladeaLatin400i, caladeaLatin700, caladeaLatin700i], [caladeaExt400, caladeaExt400i, caladeaExt700, caladeaExt700i]),
].map(face => ({ ...face, url: new URL(face.url as string, window.location.href).href }))
