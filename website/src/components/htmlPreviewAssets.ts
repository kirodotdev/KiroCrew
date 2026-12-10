/**
 * Inline a previewed HTML file's relative images so the sandboxed preview can
 * show them.
 *
 * `HtmlViewer` renders a file through `<iframe sandbox="" srcDoc>`. Two facts
 * about that frame decide the shape of this module:
 *
 *  1. A srcdoc document's base URL is the DASHBOARD page's URL, not the file's
 *     folder, so `<img src="img/x.png">` requests `/img/x.png` from the
 *     gateway and 404s. `../figma/x.png` likewise. The file's own folder is
 *     known only to the parent (`filePath`).
 *  2. `sandbox=""` gives the frame an opaque origin, which the browser treats
 *     as cross-site for cookies: a `SameSite=Lax` auth cookie is NOT sent on
 *     the frame's `<img>` requests, so rewriting `src` to
 *     `/api/file-raw?path=…` (what the markdown preview does from the
 *     same-origin parent) cannot authenticate. A `blob:` URL minted by the
 *     parent does not load there either. A `data:` URL does.
 *
 * So the PARENT fetches each relative image over `/api/file-raw` (owner cookie
 * attached, same sensitive-path and type gates as the markdown preview) and
 * swaps the `src` for a data URL before the document reaches `srcDoc`.
 *
 * Only a RELATIVE `src` (`a.png`, `img/a.png`, `../a.png`) is rewritten. In
 * HTML a leading `/` names the site root and `~` is an ordinary path segment,
 * so neither is read from the disk root or the home directory: the file the
 * author meant is not knowable, and the fix stays as narrow as the bug. A
 * `src` with a scheme (`http:`, `data:`, `blob:`, `file:`), a protocol-relative
 * `//host/…`, a drive path, or a gateway route is left alone. An image the
 * gateway refuses keeps its original `src`, exactly as before.
 *
 * The HTML is untrusted, so what it can make the owner's browser fetch and
 * hold is bounded: a per-image ceiling, a per-document byte budget spent while
 * fetching (no fetch starts once it is gone, and concurrent fetches share the
 * room left), a cap on the number of requests, a parallelism cap and a
 * timeout per request. Past any of them the image keeps its `src`.
 *
 * Only `<img src>` is rewritten. Stylesheets, `srcset`, CSS `url()` and media
 * posters are out of scope: the sandbox already blocks scripts, and a
 * stylesheet's own relative `url()` references would need a second pass.
 */
import { parentDirOf } from './markdown/ImgWithFallback'
import { WINDOWS_ABS_PATH_RE, decodeLocalPath } from '../utils/urlTransform'

const SCHEME_RE = /^[a-zA-Z][a-zA-Z0-9+.-]*:/

/** Largest single image inlined. Matches the upload cap the gateway applies
 *  to `/api/file-raw` (`_MAX_UPLOAD_BYTES`), so the ceiling that binds in
 *  practice is the document budget below. */
export const IMAGE_MAX_BYTES = 50 * 1024 * 1024
/** Most image bytes one document may inline, counted per `<img>` occurrence
 *  (a repeated image costs its size each time it appears in the output).
 *  Base64 adds a third on top; the serialized string is held in React state
 *  and copied into the frame's DOM, so this bounds roughly three copies. */
export const DOCUMENT_BUDGET_BYTES = 32 * 1024 * 1024
/** Requests in flight at once. `/api/file-raw` runs on a bounded probe pool
 *  and answers 503 when it is busy; a page with hundreds of images must not
 *  stampede it. */
export const FETCH_PARALLELISM = 6
/** Per-request deadline. A single wedged mount must not hold the whole
 *  preview blank; the image stays broken and the rest renders. */
export const FETCH_TIMEOUT_MS = 10_000
/** Most distinct image paths one document may ask the gateway for. Each
 *  request is a file probe on the gateway's bounded transfer pool whether or
 *  not the file exists, so a page naming thousands of missing images is cut
 *  off here; the rest are reported as not loaded. */
export const FETCH_MAX_REQUESTS = 200

/** Is `src` a path relative to the previewed file? Mirrors a browser's URL
 *  classification: anything with a scheme, a `//host`, a site-root `/`, or a
 *  Windows drive is not. `src` arrives trimmed. */
export function isRelativeImageSrc(src: string): boolean {
  if (!src) return false
  if (src.startsWith('/') || src.startsWith('#') || src.startsWith('?')) return false
  if (WINDOWS_ABS_PATH_RE.test(src)) return false
  return !SCHEME_RE.test(src)
}

/** The on-disk path for a relative `src` written in a file at `filePath`
 *  (any relative `<base href>` already prepended). Strips a query or fragment
 *  (`x.png?v=2`) and percent-decodes, since an HTML `src` is a URL and
 *  `my%20file.png` names `my file.png` (decodeLocalPath keeps the raw form on
 *  a malformed escape or a decoded control character). Leading `./` segments
 *  are dropped so `./a.png` and `a.png` share one fetch. `..` is kept: the
 *  gateway canonicalizes the path itself. Returns '' when nothing is left to
 *  read (`src="?v=1"`). */
export function relativeImagePath(src: string, filePath: string): string {
  const bare = src.replace(/[?#].*$/, '').replace(/^(\.\/)+/, '')
  if (!bare) return ''
  return parentDirOf(filePath) + '/' + decodeLocalPath(bare)
}

/** One `<img>` to rewrite: `src` as written in the file (what a notice
 *  names), `path` with any relative `<base href>` folder in front of it. */
type Target = { el: HTMLImageElement; src: string; path: string }

/** The document's `<base href>`: `null` when it points somewhere the frame
 *  resolves on its own (a URL with a scheme or host, or the site root), ''
 *  when absent or when it only sets a query or fragment (`#top`, which a
 *  browser resolves against the document's own location), else the relative
 *  folder prefix to put in front of each src. */
function relativeBase(doc: Document): string | null {
  const href = doc.querySelector('base[href]')?.getAttribute('href')?.trim() ?? ''
  if (!href || href.startsWith('#') || href.startsWith('?')) return ''
  if (!isRelativeImageSrc(href)) return null
  const bare = href.replace(/[?#].*$/, '')
  // A last segment of `.` or `..` (also spelled `%2e`) names a folder, as in
  // URL resolution, so `<base href="..">` is the parent folder.
  if (/(^|\/)(\.|%2e){1,2}$/i.test(bare)) return bare + '/'
  return bare.replace(/[^/]*$/, '')
}

/** Bytes the document has retained or has in flight, against its budget.
 *  Every concurrent request checks and reserves here before it reads a body,
 *  so one batch cannot download more than the room left between them. */
type Allowance = { budget: number; spent: number; inflight: number }

/** Parse `html` and list the `<img>` elements this module would rewrite. One
 *  parser pass, shared by the synchronous "anything to do?" check and the
 *  inline pass, so the two can never disagree about a document. */
function collectTargets(html: string): { doc: Document; targets: Target[] } {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  const base = relativeBase(doc)
  if (base === null) return { doc, targets: [] }
  const targets: Target[] = []
  for (const el of Array.from(doc.querySelectorAll('img'))) {
    const src = (el.getAttribute('src') ?? '').trim()
    if (isRelativeImageSrc(src)) targets.push({ el, src, path: base + src })
  }
  return { doc, targets }
}

/** True when `html` holds at least one `<img>` this module would rewrite, so
 *  a caller can render synchronously when there is nothing to inline. */
export function hasRelativeImages(html: string): boolean {
  return collectTargets(html).targets.length > 0
}

async function toDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(blob)
  })
}

/** Fetch one image through the gateway: `null` when it refuses, the body is
 *  not an image (file-raw serves other types as a download), the image is
 *  over `maxBytes` or over what is left of the document's allowance, or the
 *  request outlives its deadline. The body is read only after its declared
 *  size (the whole `maxBytes` when the server declares none) has been
 *  reserved in `allowance.inflight`, so concurrent requests share the room
 *  left instead of each taking all of it. */
async function fetchImage(
  path: string, maxBytes: number, fetchImpl: typeof fetch, timeoutMs: number,
  allowance: Allowance, signal?: AbortSignal,
): Promise<Blob | null> {
  const ctl = new AbortController()
  const timer = setTimeout(() => ctl.abort(), timeoutMs)
  const onAbort = () => ctl.abort()
  signal?.addEventListener('abort', onAbort)
  let reserved = 0
  try {
    if (signal?.aborted) return null
    const res = await fetchImpl('/api/file-raw?path=' + encodeURIComponent(path), { signal: ctl.signal })
    if (!res.ok) return null
    if (!(res.headers.get('Content-Type') ?? '').startsWith('image/')) return null
    const declared = Number(res.headers.get('Content-Length'))
    if (declared > maxBytes) return null
    const need = declared > 0 ? declared : maxBytes
    if (allowance.spent + allowance.inflight + need > allowance.budget) return null
    reserved = need
    allowance.inflight += need
    const blob = await res.blob()
    if (blob.size > maxBytes) return null
    // A body that will be inlined keeps its reservation until the caller
    // accounts it as spent, so a sibling request finishing in between cannot
    // take the room it holds. The caller zeroes `inflight` after the batch.
    reserved = 0
    return blob
  } catch {
    return null
  } finally {
    allowance.inflight -= reserved
    clearTimeout(timer)
    signal?.removeEventListener('abort', onAbort)
  }
}

/** Run `work` over `items` with at most `limit` promises in flight. Once
 *  `signal` aborts, no further item is started; the result slots of items
 *  never started stay empty (`undefined`). */
async function mapLimited<T, R>(items: T[], limit: number, work: (item: T) => Promise<R>, signal?: AbortSignal): Promise<(R | undefined)[]> {
  const out: (R | undefined)[] = new Array(items.length)
  let next = 0
  const lane = async () => {
    while (next < items.length && !signal?.aborted) {
      const i = next++
      out[i] = await work(items[i])
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, lane))
  return out
}

export type InlineOptions = {
  fetchImpl?: typeof fetch
  imageMaxBytes?: number
  documentBudgetBytes?: number
  parallelism?: number
  timeoutMs?: number
  maxRequests?: number
  /** Aborting it starts no further request and cancels those in flight: the
   *  caller that unmounted or moved to another file no longer wants the
   *  answer, and the gateway's bounded transfer pool is shared. */
  signal?: AbortSignal
}

export type InlineResult = {
  /** The document to show. */
  html: string
  /** Each relative image, as written in the file, that was NOT inlined: the
   *  gateway refused it, it was not an image, it was over a bound, or the
   *  request timed out or was aborted. Document order, each spelling once.
   *  Empty when every relative image is in `html`. */
  failed: string[]
}

/**
 * Return `html` with every relative `<img src>` replaced by a data URL of the
 * bytes the gateway serves for it, within the budgets above, plus the list of
 * images that could not be inlined. Identical paths are fetched once. With
 * nothing to rewrite the input is returned as-is; otherwise the document is
 * re-serialized from the parser tree (its own doctype kept), so markup the
 * parser normalizes comes out normalized, as the sandboxed frame would have
 * parsed it anyway.
 */
export async function inlineRelativeImages(html: string, filePath: string, opts: InlineOptions = {}): Promise<InlineResult> {
  const {
    fetchImpl = fetch,
    imageMaxBytes = IMAGE_MAX_BYTES,
    documentBudgetBytes = DOCUMENT_BUDGET_BYTES,
    parallelism = FETCH_PARALLELISM,
    timeoutMs = FETCH_TIMEOUT_MS,
    maxRequests = FETCH_MAX_REQUESTS,
    signal,
  } = opts
  const { doc, targets } = collectTargets(html)
  if (targets.length === 0) return { html, failed: [] }
  const resolved = targets
    .map(t => ({ el: t.el, src: t.src, path: relativeImagePath(t.path, filePath) }))
    .filter(t => t.path !== '')
  // The budget is spent WHILE fetching, in document order: a fetch is never
  // started once it is gone, and concurrent fetches reserve their declared
  // size out of the room left before reading a body, so a page naming
  // hundreds of large images (or one large image under many spellings, which
  // the string dedupe cannot fold) downloads at most the budget, not the sum
  // of every image. Requests are capped as well, so a page naming thousands
  // of images that do not exist cannot keep the gateway's transfer pool busy
  // for nothing. The first images on the page are the ones that show when it
  // is too heavy to inline whole. `fetched` holds every path already decided,
  // `null` for one that yielded nothing or was never fetched.
  const fetched = new Map<string, Blob | null>()
  const dataUrlByPath = new Map<string, string>()
  const failed: string[] = []
  const allowance: Allowance = { budget: documentBudgetBytes, spent: 0, inflight: 0 }
  let requests = 0
  let i = 0
  const mayFetch = () => allowance.spent < documentBudgetBytes && requests < maxRequests && !signal?.aborted
  while (i < resolved.length) {
    if (mayFetch()) {
      const batch: string[] = []
      for (let j = i; j < resolved.length && batch.length < Math.min(parallelism, maxRequests - requests); j++) {
        const p = resolved[j].path
        if (!fetched.has(p) && !batch.includes(p)) batch.push(p)
      }
      if (batch.length > 0) {
        requests += batch.length
        const room = Math.min(imageMaxBytes, documentBudgetBytes - allowance.spent)
        const got = await mapLimited(batch, parallelism, p => fetchImage(p, room, fetchImpl, timeoutMs, allowance, signal), signal)
        batch.forEach((p, k) => fetched.set(p, got[k] ?? null))
        allowance.inflight = 0 // the batch is over; what it kept is spent below
      }
    }
    for (; i < resolved.length; i++) {
      const { el, src, path } = resolved[i]
      if (!fetched.has(path)) {
        if (mayFetch()) break // the next batch starts here
        fetched.set(path, null)
      }
      const blob = fetched.get(path)
      if (!blob || allowance.spent + blob.size > documentBudgetBytes) {
        if (!failed.includes(src)) failed.push(src)
        continue
      }
      allowance.spent += blob.size
      let dataUrl = dataUrlByPath.get(path)
      if (!dataUrl) {
        dataUrl = await toDataUrl(blob)
        dataUrlByPath.set(path, dataUrl)
      }
      el.setAttribute('src', dataUrl)
    }
  }
  // Inlined bytes come from the owner's disk. `sandbox=""` stops scripts but
  // not CSS, so a page could match `img[src^="data:…"]` and load a remote
  // `background:url(…)` to leak what it read. Once anything is inlined, the
  // frame may load nothing from outside: remote images on such a page no
  // longer show. Same policy as the static report export
  // (`publish_sync.STATIC_REPORT_PREFIX`), first in <head> so it governs
  // every element after it.
  if (dataUrlByPath.size > 0) {
    const csp = doc.createElement('meta')
    csp.setAttribute('http-equiv', 'Content-Security-Policy')
    csp.setAttribute('content', "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'")
    doc.head.prepend(csp)
  }
  const doctype = doc.doctype ? new XMLSerializer().serializeToString(doc.doctype) : ''
  return { html: doctype + doc.documentElement.outerHTML, failed }
}
