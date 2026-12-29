/** Image shapes: the pure geometry the editor needs to keep a picture's proportions. */

import type { Shape } from './canvasModel'

type Size = Pick<Shape, 'w' | 'h'>

/**
 * A resized image box with the original's aspect ratio. *w* and *h* are what the
 * drag asked for; a corner (both axes) follows whichever side grew more, an edge
 * drives the other side from the one it moved.
 */
export function lockAspect(box0: Size, w: number, h: number, movesX: boolean, movesY: boolean): Size {
  const ratio = box0.w / box0.h
  let next: Size
  if (movesX && movesY) {
    const scale = Math.max(w / box0.w, h / box0.h)
    next = { w: box0.w * scale, h: box0.h * scale }
  } else {
    next = movesX ? { w, h: w / ratio } : { w: h * ratio, h }
  }
  // Keep the smaller side at 24 (one scale for both), as readImage does on reload.
  const grow = Math.max(1, MIN_SIDE / Math.min(next.w, next.h))
  return { w: next.w * grow, h: next.h * grow }
}

/** The smallest a picture's shorter side may be, in canvas units. */
const MIN_SIDE = 24

/** How a store-owned canvas's document names one of its pictures. */
const STORED_IMAGE = /^assets\/[0-9a-f]{64}\.(?:png|jpg|webp|gif)$/

/** The address the server serves canvas *slug*'s stored picture *file* from; undefined for any other `file`. */
export function storedImageSrc(slug: string, file: string): string | undefined {
  return STORED_IMAGE.test(file) ? `/api/artifacts/${encodeURIComponent(slug)}/${file}` : undefined
}

/** The types a canvas takes. SVG is markup, which the artifact store refuses. */
export const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'] as const
/** One picture's size limit, in bytes; the server enforces the same. */
export const MAX_IMAGE_BYTES = 10 * 1024 * 1024
/** The size a new picture is fitted into, in canvas units. */
const FIT = { w: 480, h: 360 }

export type ImageProblem = 'type' | 'size'

/** Why *file* cannot be added, or null when it can. */
export function checkImage(file: Pick<File, 'type' | 'size'>): ImageProblem | null {
  if (!(IMAGE_TYPES as readonly string[]).includes(file.type)) return 'type'
  return file.size > MAX_IMAGE_BYTES ? 'size' : null
}

/** The files of *list* that are pictures by type, size aside. */
export const imageFilesOf = (list: File[]): File[] => list.filter(f => (IMAGE_TYPES as readonly string[]).includes(f.type))

/**
 * The size the browser draws *file* at, EXIF rotation included (a portrait phone photo is
 * stored landscape with an orientation tag, and the server reads the stored frame). Null
 * when the browser cannot decode it or lacks `createImageBitmap` or its orientation option;
 * the caller falls back to the server's size.
 */
export async function decodedImageSize(file: Blob): Promise<Size | null> {
  // Only JPEG and WebP carry an orientation tag; a PNG or GIF is drawn as the server read it.
  if (!/^image\/(?:jpeg|webp)$/.test(file.type) || typeof createImageBitmap !== 'function') return null
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' })
    const size = bitmap.width && bitmap.height ? { w: bitmap.width, h: bitmap.height } : null
    bitmap.close()
    return size
  } catch {
    return null
  }
}

/** Fit without enlarging, except to keep the smaller side at least 24; both sides share one scale. */
export function fitImage(w: number, h: number): Size {
  const scale = Math.max(Math.min(1, FIT.w / w, FIT.h / h), MIN_SIDE / Math.min(w, h))
  return { w: Math.round(w * scale), h: Math.round(h * scale) }
}
