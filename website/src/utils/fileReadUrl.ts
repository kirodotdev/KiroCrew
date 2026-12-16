import { i18nT } from '../i18n/t'
import { downloadBlob, downloadUrl, isAndroidWebView } from './download'
import { pathBasename } from './pathBasename'

/** Largest download held in page memory: the gateway's own in-memory cap for
 *  `/api/file-download` (`_DOWNLOAD_SCAN_MAX_BYTES`, 50 MB). Bigger files go
 *  straight to the browser's own download. */
const IN_MEMORY_DOWNLOAD_MAX_BYTES = 50 * 1024 * 1024

/** Append resolve=1 for relative paths. The backend resolves such paths
 * against KIROCREW_PROJECT_DIR; absolute and ~-paths pass through unchanged. */
function withResolve(url: string, filePath: string): string {
  return isAbsolutePath(filePath) ? url : url + '&resolve=1'
}

/** Is this path already absolute, i.e. NOT to be resolved against the project dir?
 *
 * Covers the Windows shapes as well as the POSIX ones: a drive-qualified path
 * (`C:\x`, `C:/x`) and a UNC path (`\\host\share\x`) are absolute, and marking
 * them `resolve=1` mislabels them. The backend currently passes drive and UNC
 * shapes through its resolver untouched, so the flag is inert today — but the
 * classification is what the caller is asserting, so it should be true.
 *
 * Exported because it is also a SECURITY predicate: `resolve=1` resolves a
 * relative path against the gateway's CURRENT project directory at request
 * time, not against whatever project the path was recorded under. A caller
 * showing a stored path from another context (e.g. the session-doc preview)
 * must refuse a relative path outright rather than send it with `resolve=1`,
 * or a project switch turns the read into a same-named file in the newly
 * active project — silent cross-project disclosure.
 *
 * Tilde forms are split, not blanket-accepted: `~` and `~/...` expand
 * deterministically to the gateway user's OWN home (project-independent, so
 * absolute in the sense this predicate asserts), but `~name/...` expands only
 * if `name` is a real account — the backend's `expanduser` leaves an unknown
 * `~name` UNCHANGED and its resolver then anchors it to the process CWD,
 * which re-opens the exact cross-project disclosure above. `~name` (and the
 * POSIX-ambiguous `~\`) are therefore classified NOT absolute: the preview
 * refuses them, and resolve=1 callers get the backend's project-dir
 * resolution, which is bounded (it errors on escape) rather than CWD-anchored.
 * This mirrors the backend materialize allowlist, which trusts only paths
 * that are absolute AFTER expansion. */
export function isAbsolutePath(filePath: string): boolean {
  return /^(?:\/|~(?:$|\/)|[A-Za-z]:[\\/]|\\\\)/.test(filePath)
}

/** `&slot=<chat>` for a read made on behalf of one chat, so the gateway can
 *  refuse a chat that runs on a remote environment; empty otherwise. */
export function chatSlotParam(slot?: string | null): string {
  return slot ? '&slot=' + encodeURIComponent(slot) : ''
}

/** Build the /api/file-read URL, appending resolve=1 for relative paths. */
export function fileReadUrl(filePath: string, slot?: string | null): string {
  return withResolve('/api/file-read?path=' + encodeURIComponent(filePath) + chatSlotParam(slot), filePath)
}

/** Build the /api/file-download URL — streams raw bytes for binary downloads.
 *
 * Use this instead of fileReadUrl when saving a file to disk. fileReadUrl
 * decodes content as UTF-8 with errors='replace', which corrupts binary
 * files (.docx, .pdf, images) by replacing non-text bytes with U+FFFD. */
export function fileDownloadUrl(filePath: string): string {
  return withResolve('/api/file-download?path=' + encodeURIComponent(filePath), filePath)
}

/** Fetch a file's raw bytes through /api/file-download and hand them to the
 * browser as a save-to-disk. THE ONE transport for retrieving a project file
 * onto the machine running the dashboard: the markdown panel's Download and
 * the file-tree row's Download both call it, so the browser-download dance has
 * one owner.
 *
 * The failure copy lives HERE, not in each caller: both passed the identical
 * string, so the helper owns it. Any non-2xx answer (an invalid or
 * out-of-project path, a missing file) and any transport failure is reported
 * through `onError` with the generic "Download failed" the user may retry,
 * rather than saving the error body as the file.
 *
 * A file over `IN_MEMORY_DOWNLOAD_MAX_BYTES` is not buffered in the page: the
 * fetch only reads its status and length, then the browser downloads the same
 * URL to disk itself, so a multi-GB file never sits in memory. The length comes
 * from the gateway's `X-File-Size` header first, because a proxy that re-frames
 * the body, such as an HTTP/2 tunnel, drops `Content-Length` but keeps it.
 */
export async function downloadFileToDisk(
  filePath: string,
  onError: (message: string) => void,
): Promise<void> {
  const url = fileDownloadUrl(filePath)
  const controller = new AbortController()
  try {
    const res = await fetch(url, { signal: controller.signal })
    const length = Number(res.headers?.get('x-file-size') ?? res.headers?.get('content-length') ?? 0)
    // An Android in-app browser drops a blob: download, so there the browser
    // downloads this same attachment URL itself, whatever the size.
    if (res.ok && (length > IN_MEMORY_DOWNLOAD_MAX_BYTES || isAndroidWebView())) {
      controller.abort()
      downloadUrl(url, downloadFileName(filePath))
      return
    }
    if (!res.ok) {
      // eslint-disable-next-line no-console -- surface download failures for diagnostics
      console.error('downloadFileToDisk failed', res.status, res.statusText)
      onError(i18nT('components.markdownPanel.download_failed'))
      return
    }
    const blob = await res.blob()
    downloadBlob(blob, downloadFileName(filePath))
  } catch (err) {
    // eslint-disable-next-line no-console -- surface download failures for diagnostics
    console.error('downloadFileToDisk failed', err)
    onError(i18nT('components.markdownPanel.download_failed'))
  }
}

/** The name a download of `filePath` lands under: its last segment. Shared by
 *  the fetch above and by the side panel's last-copy download, which hands the
 *  buffer of a file no longer on disk to `downloadBlob` under the same name. */
export function downloadFileName(filePath: string): string {
  return pathBasename(filePath) || 'download'
}

/** The name a download of a PARTIAL buffer lands under: `.partial` sits BEFORE
 *  the extension (`release-checklist.partial.md`), not after it
 *  (`release-checklist.md.partial`), so the OS still reads the file by its real
 *  type instead of an unknown `.partial` one. A name with no extension to
 *  preserve -- `Makefile`, a dotfile like `.env`, a trailing-dot name -- just
 *  takes the suffix appended, since there is no `stem.ext` to split. */
export function partialDownloadName(filePath: string): string {
  const name = downloadFileName(filePath)
  // The LAST dot that is not the name's first character (a leading dot is a
  // dotfile marker, not an extension separator) and is not trailing.
  const dot = name.lastIndexOf('.')
  if (dot <= 0 || dot === name.length - 1) return name + '.partial'
  return name.slice(0, dot) + '.partial' + name.slice(dot)
}

/** Build the /api/file-stream URL — Range-capable audio/video serving.
 *
 * Media elements need 206 Partial Content for seeking; file-read and
 * file-download cannot serve that. Only audio/video paths belong here. */
export function fileStreamUrl(filePath: string): string {
  return withResolve('/api/file-stream?path=' + encodeURIComponent(filePath), filePath)
}

/** Build the /api/file-office-preview URL — extracts plaintext from a
 * .docx / .pptx for inline preview in the file viewer.
 *
 * The backend uses `kiro_crew.doc_parser.extract_text` (defusedxml-hardened
 * ZIP+XML parser, no python-docx / python-pptx dep). Returns 415 when the
 * extension isn't previewable (.xls/.xlsx/.doc/.ppt/ODF) so the caller can
 * fall back to the download card. See `api_file_office_preview` in
 * `src/kiro_crew/dashboard/handlers/files.py`.
 *
 * Derived from fileDownloadUrl rather than restated: the two endpoints take
 * the identical query shape (path + optional resolve=1), so swapping the
 * endpoint segment keeps one owner for the construction. The swap cannot
 * collide with the encoded path value — encodeURIComponent turns its
 * slashes into %2F, so the raw endpoint string appears exactly once. */
export function fileOfficePreviewUrl(filePath: string, format?: 'blocks'): string {
  const url = fileDownloadUrl(filePath).replace('/api/file-download', '/api/file-office-preview')
  return format ? url + '&format=' + format : url
}

/** Build the /api/file-office-slides URL — the rendered-slides manifest for a
 * .pptx / .ppt (LibreOffice → PDF → PNG on the gateway host, cached by content).
 *
 * Same query shape as the other file endpoints, so it is derived from
 * fileDownloadUrl like fileOfficePreviewUrl above. The response is either
 * `{status: 'ready', count, slides}` or `{status: 'unavailable', hint}` when the
 * host has no LibreOffice; see `api_file_office_slides` in
 * `src/kiro_crew/dashboard/handlers/office_slides.py`. */
export function fileOfficeSlidesUrl(filePath: string): string {
  return fileDownloadUrl(filePath).replace('/api/file-download', '/api/file-office-slides')
}

/** Build the /api/file-office-deck URL — a .pptx / .ppt's bytes, served only
 * after the deck's text passed the credential and exfiltration-URL screens, for
 * the panel to draw in the browser. 403 `content_redacted` when a screen would
 * change the text; see `src/kiro_crew/dashboard/handlers/office_deck.py`. */
export function fileOfficeDeckUrl(filePath: string): string {
  return fileDownloadUrl(filePath).replace('/api/file-download', '/api/file-office-deck')
}

/** Build the /api/file-office-slide URL — one rendered slide (PNG), 1-based.
 *
 * `n` and the deck's content `digest` (from the manifest) are appended AFTER
 * the encoded path (and after `resolve=1` for a relative path), so the path
 * value is never split by the extra parameters. The digest is what makes the
 * URL safe to cache: an edited deck has a new digest, hence a new URL, so the
 * browser can never answer a stale slide for the new file — and the server
 * refuses a digest that no longer matches the file (409). */
export function fileOfficeSlideUrl(filePath: string, n: number, digest?: string): string {
  const base = fileDownloadUrl(filePath).replace('/api/file-download', '/api/file-office-slide') + '&n=' + String(n)
  return digest ? base + '&digest=' + encodeURIComponent(digest) : base
}
