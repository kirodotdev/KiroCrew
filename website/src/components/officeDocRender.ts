/**
 * Draws a .xlsx / .xlsm workbook or a .docx document in the browser with the
 * read-only @silurus/ooxml viewers (MIT; a Rust/WASM parser and a Canvas
 * renderer): a workbook in `XlsxViewer`, which draws its own sheet tabs, and a
 * document in `DocxScrollViewer`, which lays the pages out in one scroll.
 *
 * `OfficeDocPreview` loads this module on demand (a dynamic import), and this
 * module loads only the engine the file needs, so neither parser, its WASM nor
 * the fonts are on the first load. The bytes come from /api/file-office-deck,
 * which hands them over only after the file's text passed the credential and
 * exfiltration-URL screens. Anything this module cannot open throws, and the
 * caller shows the panel's own grid or text preview instead.
 *
 * Links in the file are not followed: the preview is for reading what the
 * agent wrote, and a click on a canvas must not open a page the file names.
 */
import { officeFontFaceDeclarations } from './officeFonts'

export type OfficeDocKind = 'xlsx' | 'docx'

/** The live viewer. A workbook draws its own zoom slider; a document has
 *  none, so the panel draws one from these. */
export type MountedOfficeDoc = {
  destroy(): void
  setScale(scale: number): void | Promise<void>
  fitWidth(): void | Promise<void>
  getScale(): number
}

/** Draw *bytes* into *container* and answer the live viewer; the caller
 *  destroys it. Throws (and leaves nothing mounted) when the viewer cannot
 *  open the file or *signal* aborts first. *onScaleChange* hears every zoom. */
export async function mountOfficeDoc(
  container: HTMLElement,
  bytes: ArrayBuffer,
  kind: OfficeDocKind,
  signal: AbortSignal,
  onScaleChange?: (scale: number) => void,
): Promise<MountedOfficeDoc> {
  let viewer: MountedOfficeDoc & { load(source: ArrayBuffer): Promise<void> }
  if (kind === 'xlsx') {
    const { XlsxViewer, fontFiles, officeFontSubstitutions } = await import('@silurus/ooxml/xlsx')
    signal.throwIfAborted()
    const fonts = [fontFiles({ faces: officeFontFaceDeclarations, substitutions: officeFontSubstitutions })]
    viewer = new XlsxViewer(container, { fonts, enableHyperlinks: false, onScaleChange })
  } else {
    const { DocxScrollViewer, fontFiles, officeFontSubstitutions } = await import('@silurus/ooxml/docx')
    signal.throwIfAborted()
    const fonts = [fontFiles({ faces: officeFontFaceDeclarations, substitutions: officeFontSubstitutions })]
    // The viewer fits the page to the panel's width; OfficeDocPreview raises a
    // fit too small to read to DOC_MIN_SCALE.
    viewer = new DocxScrollViewer(container, { fonts, enableHyperlinks: false, onScaleChange })
  }
  try {
    await viewer.load(bytes)
    signal.throwIfAborted()
  } catch (err) {
    viewer.destroy()
    throw err
  }
  return viewer
}
