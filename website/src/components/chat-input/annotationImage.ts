import type { SketchBackground } from '../SketchDialog'
import { fetchImageBlob } from '../../utils/clipboard'

/** Where a staged image's bytes are served: the tile's thumbnail and the
 *  annotator read the same address. */
export function stagedImageSrc(path: string): string {
  return `/api/file-raw?path=${encodeURIComponent(path)}`
}

function readAsDataURL(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error ?? new Error('read failed'))
    reader.readAsDataURL(blob)
  })
}

function naturalSize(src: string): Promise<{ width: number; height: number }> {
  return new Promise((resolve, reject) => {
    const img = new Image()
    img.onload = () => {
      // An SVG with no size of its own decodes at 0×0: nothing to draw on.
      if (!img.naturalWidth || !img.naturalHeight) reject(new Error('image has no size of its own'))
      else resolve({ width: img.naturalWidth, height: img.naturalHeight })
    }
    img.onerror = () => reject(new Error('not a decodable image'))
    img.src = src
  })
}

/** A staged image as the annotator's background: the bytes the tile shows,
 *  embedded as a data URL, at the picture's own pixel size so the annotated
 *  export keeps its resolution. Rejects on a file the gateway no longer
 *  serves, bytes that do not decode, or an image with no size of its own. */
export async function loadAnnotationImage(src: string): Promise<SketchBackground> {
  const blob = await fetchImageBlob(src)
  const dataURL = await readAsDataURL(blob)
  const { width, height } = await naturalSize(dataURL)
  return { dataURL, mimeType: blob.type || 'image/png', width, height }
}
