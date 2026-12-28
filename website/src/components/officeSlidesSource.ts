/**
 * Where a deck's slide pictures come from, for `OfficeSlidesRenderer` in
 * FileRenderers.tsx: drawn in the browser (officeDeckRender.ts, bytes from
 * /api/file-office-deck), or rendered by LibreOffice on the gateway
 * (/api/file-office-slides). Both answer one manifest, so the pager draws
 * either the same way.
 */
import { useCallback, useEffect, useState } from 'react'
import { fileOfficeDeckUrl, fileOfficeSlideUrl } from '../utils/fileReadUrl'

/** `blobs` is set when the browser drew the deck (slide n is `blobs[n - 1]`);
 *  without it the slides are the gateway's PNGs. */
export type SlideManifest =
  | { status: 'ready'; digest: string; count: number; truncated?: boolean; slides: { n: number; width: number; height: number }[]; blobs?: Blob[] }
  | { status: 'unavailable'; reason: 'soffice_unavailable' | 'content_redacted' | 'platform_unsupported' | string; hint?: string }

export type ReadySlideManifest = Extract<SlideManifest, { status: 'ready' }>

let browserDeckSeq = 0

/** Draw the deck in the browser. Answers the redacted state when the gateway's
 *  text screen refused the bytes, and null whenever the browser cannot draw it,
 *  so the caller asks the gateway's LibreOffice path. */
export async function drawDeckInBrowser(filePath: string, legacy: boolean, signal: AbortSignal): Promise<SlideManifest | null> {
  let res: Response
  try {
    res = await fetch(fileOfficeDeckUrl(filePath), { signal })
  } catch (err) {
    if (signal.aborted) throw err
    return null
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null) as { code?: string } | null
    return res.status === 403 && body?.code === 'content_redacted'
      ? { status: 'unavailable', reason: 'content_redacted' }
      : null
  }
  try {
    const bytes = await res.arrayBuffer()
    const { renderDeckInBrowser } = await import('./officeDeckRender')
    const deck = await renderDeckInBrowser(bytes, legacy, signal)
    return {
      status: 'ready',
      digest: `browser-${++browserDeckSeq}`,
      count: deck.count,
      truncated: deck.truncated,
      slides: deck.slides.map(({ n, width, height }) => ({ n, width, height })),
      blobs: deck.slides.map(s => s.blob),
    }
  } catch (err) {
    if (signal.aborted) throw err
    return null
  }
}

/** The src of slide n: an object URL over the browser-drawn PNG, made and
 *  revoked with the calling component, or the gateway's slide URL. */
export function useSlideSrc(filePath: string, manifest: ReadySlideManifest): (n: number) => string | undefined {
  const { blobs, digest } = manifest
  const [urls, setUrls] = useState<string[] | null>(null)
  useEffect(() => {
    if (!blobs) { setUrls(null); return }
    const made = blobs.map(b => URL.createObjectURL(b))
    setUrls(made)
    return () => { made.forEach(u => URL.revokeObjectURL(u)) }
  }, [blobs])
  return useCallback(
    (n: number) => (blobs ? urls?.[n - 1] : fileOfficeSlideUrl(filePath, n, digest)),
    [blobs, urls, filePath, digest],
  )
}
