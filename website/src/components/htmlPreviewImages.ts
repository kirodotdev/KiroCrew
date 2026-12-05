import { api } from '../api/client'
import { parentDirOf } from './markdown/ImgWithFallback'
import { WINDOWS_ABS_PATH_RE, decodeLocalPath } from '../utils/urlTransform'
import { withDeadline } from '../lib/withDeadline'

/**
 * Relative `<img src>` inlining for the HTML file preview (`HtmlViewer`).
 *
 * The preview frame is `sandbox=""` with a `srcDoc`, so its document has an
 * opaque origin and its base URL is the dashboard page's: `img/a.png` resolves
 * against the dashboard route, and a request from the frame carries no gateway
 * credential anyway. The parent therefore reads each relative image through the
 * same `/api/file-raw` route the markdown preview's images use, resolved against
 * the file's own folder, and hands the frame the bytes as a `data:` URL, which
 * an opaque-origin document can load. The sandbox is untouched.
 *
 * Anything the gateway refuses, anything that is not an image, and anything
 * over a limit below keeps the `src` as written, which is the broken image the
 * preview showed before. A read the gateway refused or the network dropped is
 * also returned as `failure`, for the viewer to show.
 *
 * Once the file's own markup holds those bytes, its CSS could test them with
 * attribute selectors and report the answer through a remote `url()`. A
 * document that had an image inlined therefore also gets `INLINED_CSP`, which
 * keeps every load it makes on `data:`.
 */

export interface InlineLimits {
  /** Largest single image inlined, in bytes. */
  imageBytes: number
  /** Total length of the `data:` URLs written into one document, in characters,
   *  counted once per `<img>` that carries one. */
  documentBytes: number
  /** Image reads in flight at once. */
  parallel: number
  /** The whole pass, every read included, ends by this; the text then renders
   *  with whatever has arrived. */
  timeoutMs: number
}

export const INLINE_LIMITS: InlineLimits = {
  imageBytes: 4 * 1024 * 1024,
  documentBytes: 16 * 1024 * 1024,
  // Half the read gate's width, so a preview cannot hold every dashboard read.
  parallel: 2,
  timeoutMs: 5000,
}

/** The parsed document and, per on-disk path, the `<img>` elements naming it. */
interface InlinePlan {
  doc: Document
  targets: Map<string, HTMLImageElement[]>
}

export const INLINED_CSP = "default-src 'none'; img-src data:; media-src data:; font-src data:; style-src 'unsafe-inline'"

const SCHEME_RE = /^[A-Za-z][A-Za-z0-9+.-]*:/
const ORIGIN = 'https://html-preview.invalid'

/** What the URL parser does to an attribute value before reading it. */
function urlText(value: string): string {
  return value.replace(/[\t\n\r]/g, '').trim()
}

/** A path relative to the document: no scheme (a drive letter reads as one),
 *  no `//host`, no site-root `/`, not a bare fragment or query. */
function isRelativeRef(ref: string): boolean {
  return ref !== '' && !SCHEME_RE.test(ref) && !/^[\\/]/.test(ref) && !/^[#?]/.test(ref)
}

/** The previewed file's folder as a URL directory, so `..`, `%20`, `?query`
 *  and `#frag` in an image reference resolve the way a browser would. */
function folderUrl(filePath: string): { url: URL; windows: boolean; rooted: boolean } | null {
  const windows = WINDOWS_ABS_PATH_RE.test(filePath)
  const dir = parentDirOf(filePath)
  if (dir === filePath || dir === '') return null
  const slashed = windows ? dir.replace(/\\/g, '/') : dir
  const rooted = slashed.startsWith('/')
  const segments = (rooted ? slashed.slice(1) : slashed).split('/').map(encodeURIComponent)
  return { url: new URL(`/${segments.join('/')}/`, ORIGIN), windows, rooted }
}

/**
 * Parse `content` and list the relative images to read, or `null` when there
 * are none (or a non-relative `<base href>` makes their target unknowable),
 * in which case the preview renders `content` untouched and sends nothing.
 */
export function planRelativeImages(content: string, filePath: string): InlinePlan | null {
  if (!/<img\b/i.test(content)) return null
  const folder = folderUrl(filePath)
  if (!folder) return null
  const doc = new DOMParser().parseFromString(content, 'text/html')
  // Every element costs at least three characters of source (`<b>`), so a tree
  // larger than that is the parser rebuilding unclosed formatting elements, which
  // grows with the square of the text. Such a file is left to the frame as before:
  // serializing it here could take the dashboard tab down.
  if (doc.getElementsByTagName('*').length > content.length / 3 + 8) return null
  let base = folder.url
  const baseHref = doc.querySelector('base[href]')?.getAttribute('href')
  if (baseHref != null && urlText(baseHref) !== '') {
    const href = urlText(baseHref)
    if (!isRelativeRef(href)) return null
    base = new URL(href, folder.url)
  }
  const targets = new Map<string, HTMLImageElement[]>()
  for (const img of Array.from(doc.querySelectorAll('img[src]'))) {
    const ref = urlText(img.getAttribute('src') ?? '')
    if (!isRelativeRef(ref)) continue
    const resolved = new URL(ref, base)
    if (resolved.origin !== ORIGIN) continue
    // `a//b` and `a/b` open the same file; one key keeps it to one read.
    let path = decodeLocalPath(resolved.pathname.replace(/\/{2,}/g, '/'))
    if (!folder.rooted || folder.windows) path = path.slice(1)
    if (folder.windows && !WINDOWS_ABS_PATH_RE.test(path)) continue
    const list = targets.get(path)
    if (list) list.push(img as HTMLImageElement)
    else targets.set(path, [img as HTMLImageElement])
  }
  return targets.size ? { doc, targets } : null
}

/** A read that failed: the gateway's refusal (its `error` text and status) or a
 *  dropped request (its error message, the transport journal's key). */
export interface InlineFailure {
  message: string | null
  status: number | null
}

export interface InlineResult {
  html: string
  failure: InlineFailure | null
}

/** The image's bytes; a failure when the gateway refused it; `null` when it is
 *  not an image or is larger than `maxBytes`. The request is aborted once this
 *  returns, so a refused or oversized body stops downloading there. */
async function readImage(path: string, maxBytes: number, outer: AbortSignal): Promise<Blob | InlineFailure | null> {
  const ac = new AbortController()
  const relay = () => ac.abort()
  outer.addEventListener('abort', relay, { once: true })
  try {
    const res = await api.fileRaw(path, ac.signal)
    if (!res.ok) {
      const body = await res.json().catch(() => null) as { error?: unknown } | null
      return { message: typeof body?.error === 'string' ? body.error : null, status: res.status }
    }
    const type = (res.headers.get('content-type') ?? '').split(';')[0].trim().toLowerCase()
    if (!/^image\/[a-z0-9.+-]+$/.test(type) || !res.body || Number(res.headers.get('content-length')) > maxBytes) return null
    const reader = res.body.getReader()
    const chunks: Uint8Array[] = []
    let size = 0
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      size += value.byteLength
      if (size > maxBytes) return null
      chunks.push(value)
    }
    return new Blob(chunks as BlobPart[], { type })
  } finally {
    outer.removeEventListener('abort', relay)
    ac.abort()
  }
}

function dataUrlOf(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(blob)
  })
}

/**
 * Read the relative images and return the document with each one that arrived
 * in time, within the limits, swapped for a `data:` URL (`content` itself when
 * none did), and the first read that failed. Never rejects: a failed read
 * leaves its image as written.
 */
export async function inlineRelativeImages(
  content: string,
  filePath: string,
  outer: AbortSignal | undefined,
  limits: InlineLimits = INLINE_LIMITS,
): Promise<InlineResult> {
  const plan = planRelativeImages(content, filePath)
  if (!plan) return { html: content, failure: null }
  const paths = Array.from(plan.targets.keys())
  const ready = new Map<string, string>()
  let failure: InlineFailure | null = null
  let used = 0
  // Reads go out `parallel` at a time, and each batch is admitted in document
  // order once all of it has answered, so which files are kept never depends on
  // which response came back first. Held in memory: the kept URLs (at most the
  // budget), one batch of reads, and the one data: URL being checked.
  const step = Math.max(1, limits.parallel)
  const readAll = async (signal: AbortSignal) => {
    for (let i = 0; i < paths.length && used < limits.documentBytes && !signal.aborted; i += step) {
      const batch = paths.slice(i, i + step)
      const blobs = await Promise.all(batch.map((path) => readImage(path, limits.imageBytes, signal).catch((e: unknown) => (
        signal.aborted ? null : { message: e instanceof Error ? e.message : String(e), status: null }
      )).then((blob) => {
        // Recorded as each read settles, so a slow peer held past the deadline
        // cannot hide a failure that already came back. A read still out at the
        // deadline counts as timed out, and a timeout shows nothing.
        if (blob && !(blob instanceof Blob) && !signal.aborted) failure ??= blob
        return blob
      })))
      for (const [k, blob] of blobs.entries()) {
        if (!(blob instanceof Blob) || signal.aborted) continue
        const url = await dataUrlOf(blob).catch(() => null)
        // A file whose URL cannot fit once is not kept.
        if (!url || signal.aborted || used + url.length > limits.documentBytes) continue
        used += url.length
        ready.set(batch[k], url)
      }
    }
  }
  await withDeadline(limits.timeoutMs, outer, (signal) => Promise.race([
    readAll(signal),
    // A read that ignores its abort must not hold the text past the deadline.
    new Promise<void>((resolve) => signal.addEventListener('abort', () => resolve(), { once: true })),
  ])).catch(() => {})
  // Every <img> carries its own copy of the data: URL, so the output budget is
  // charged per occurrence, in document order. One that does not fit keeps its
  // src as written, like a file over the limit.
  const pathOf = new Map<Element, string>()
  for (const [path, imgs] of plan.targets) for (const img of imgs) pathOf.set(img, path)
  let written = 0
  for (const img of Array.from(plan.doc.querySelectorAll('img'))) {
    const path = pathOf.get(img)
    const url = path === undefined ? undefined : ready.get(path)
    if (url === undefined || written + url.length > limits.documentBytes) continue
    written += url.length
    img.setAttribute('src', url)
  }
  if (!written) return { html: content, failure }
  // The file's own policy would intersect with this one, and one that leaves out
  // `data:` would block the very images inlined here. Dropping it opens no load
  // this one blocks, and the frame still runs no script.
  for (const own of Array.from(plan.doc.querySelectorAll('meta[http-equiv]'))) {
    if (own.getAttribute('http-equiv')?.trim().toLowerCase() === 'content-security-policy') own.remove()
  }
  const csp = plan.doc.createElement('meta')
  csp.setAttribute('http-equiv', 'Content-Security-Policy')
  csp.setAttribute('content', INLINED_CSP)
  plan.doc.head.prepend(csp)
  // A fixed doctype, as `widgetSrcdoc.ts` writes: the source's own doctype text
  // is never re-serialized, so nothing it holds can reopen markup around the CSP.
  return { html: `<!DOCTYPE html>\n${plan.doc.documentElement.outerHTML}`, failure }
}
