/**
 * Turning live frames into pixels: the JPEG decode and the newest-wins paint
 * pump every live canvas shares.
 *
 * The pump runs one draw at a time. A frame offered while a draw is in flight
 * waits, and a newer offer replaces it, so a slow machine shows the latest
 * picture rather than falling behind: every frame between two draws is
 * dropped, never queued. Nothing here holds more than the one waiting frame.
 */

/** A frame's JPEG as something a 2D context can draw. */
export async function decodeJpeg(jpeg: Uint8Array): Promise<ImageBitmap | HTMLImageElement> {
  const blob = new Blob([jpeg as BlobPart], { type: 'image/jpeg' })
  if (typeof createImageBitmap === 'function') return createImageBitmap(blob)
  // A host without createImageBitmap (an old shim, the test DOM): the Image route.
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob)
    const img = new Image()
    img.onload = () => { URL.revokeObjectURL(url); resolve(img) }
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('decode')) }
    // An image, not a script: url is a blob: URL made from the frame bytes above.
    // nosemgrep: semgrep.kirocrew.frontend-external-script-inject
    img.src = url
  })
}

export interface PaintPump<F> {
  /** Paint `frame` as soon as no draw is in flight; it replaces any frame still waiting. */
  offer: (frame: F) => void
}

/** A newest-wins pump over `draw`, which paints one frame and settles when it is on screen. */
export function newestWinsPump<F>(draw: (frame: F) => Promise<void>): PaintPump<F> {
  let waiting: { frame: F } | null = null
  let drawing = false
  const run = async () => {
    if (drawing) return
    drawing = true
    try {
      while (waiting) {
        const next = waiting.frame
        waiting = null
        // A frame that fails to paint is dropped; the next offer still paints.
        try { await draw(next) } catch { /* dropped */ }
      }
    } finally {
      drawing = false
    }
  }
  return {
    offer: (frame) => {
      waiting = { frame }
      void run()
    },
  }
}
