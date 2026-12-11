/** Separator-aware file-name helpers for gateway paths shown in the UI.
 *
 *  A Windows gateway reports native paths (`C:\repo\src\a.ts`,
 *  `\\host\share\a.ts`), so splitting on `/` alone shows the whole path where a
 *  file name belongs. Splitting on `\` everywhere is wrong too: on POSIX a
 *  backslash is a legal file-name character, so `/tmp/we\ird.md` is ONE name.
 *  The rule here is the one `breadcrumbSegments` (MarkdownPanelHeader.tsx) uses: `\`
 *  is a separator only when the path itself is Windows-shaped -- drive-rooted
 *  (`C:\`, `C:/`) or a backslash UNC path (`\\host\`).
 *
 *  This module is display-only: it decides which characters to SHOW, never
 *  which paths may be read. The security-relevant predicate stays
 *  `WINDOWS_ABS_PATH_RE` in urlTransform.ts, which deliberately excludes UNC.
 *  The regex below is the one definition of that shape: fileTokens.ts imports
 *  it for `normalizeWindowsPath` rather than keeping its own copy. */

/** Drive-rooted (`C:\…`, `C:/…`) or backslash-UNC (`\\host\…`) path. */
export const WINDOWS_SHAPED_PATH_RE = /^(?:[A-Za-z]:|\\\\[^\\/]+)[\\/]/

/** Whether `\` separates segments in `p` (see the module comment). */
export function backslashIsSeparator(p: string): boolean {
  return WINDOWS_SHAPED_PATH_RE.test(p)
}

/** The text after the last separator of `p`; `''` when `p` ends with one.
 *  For a POSIX path this is exactly `p.split('/').pop()`. */
export function pathBasename(p: string): string {
  const cut = backslashIsSeparator(p)
    ? Math.max(p.lastIndexOf('/'), p.lastIndexOf('\\'))
    : p.lastIndexOf('/')
  return p.slice(cut + 1)
}

// How `dashboard/file_api/uploads.py` stores a dashboard upload: `uuid4().hex`
// (32 hex characters), `_`, then the name it was attached as.
const STORED_UPLOAD_NAME_RE = /^[0-9a-f]{32}_(.+)$/

/** The name a dashboard upload was attached as, for DISPLAY only:
 *  `…/uploads/<32 hex>_notes.txt` → `notes.txt`. Null for every other path,
 *  a `<32 hex>_name` outside an `uploads` folder included. */
export function uploadDisplayName(p: string): string | null {
  const parts = p.split(backslashIsSeparator(p) ? /[\\/]/ : '/')
  if (parts.length < 2 || parts[parts.length - 2] !== 'uploads') return null
  return STORED_UPLOAD_NAME_RE.exec(parts[parts.length - 1])?.[1] ?? null
}

/** `pathBasename(p)`, except that a dashboard upload reads as the name it was
 *  attached as (`uploadDisplayName`). DISPLAY only. */
export function displayBasename(p: string): string {
  return uploadDisplayName(p) ?? pathBasename(p)
}

/** What a tooltip or accessible name calls the file at `p`, whose chip reads
 *  `label`: the whole path, except for a dashboard upload, which is called by
 *  its label since its stored path on the host means nothing to the reader. */
export function shownPath(p: string, label: string): string {
  return uploadDisplayName(p) === null ? p : label
}

/** `p` without its trailing separators. For a POSIX path this is exactly
 *  `p.replace(/\/+$/, '')`; a Windows-shaped path also drops trailing `\`. */
export function stripTrailingSeparators(p: string): string {
  return p.replace(backslashIsSeparator(p) ? /[\\/]+$/ : /\/+$/, '')
}

/** `p` as a label relative to `root`, for DISPLAY only: `C:\proj\src\a.py`
 *  under `C:\proj` → `src\a.py`. A Windows-shaped `p` matches `root` with
 *  either separator and without case, since the backend prints native paths
 *  while a root may carry another spelling; a POSIX path matches byte for
 *  byte. `p` comes back whole when it is not under `root`, and `''` when it
 *  IS `root`. */
export function relativeToRoot(p: string, root: string): string {
  if (!root) return p
  const r = stripTrailingSeparators(root)
  const win = backslashIsSeparator(p)
  const fold = (x: string) => (win ? x.replace(/\\/g, '/').toLowerCase() : x)
  // Folding equal-length slices keeps the cut at `r.length` in `p`'s own text.
  if (p.length < r.length || fold(p.slice(0, r.length)) !== fold(r)) return p
  const rest = p.slice(r.length)
  const sep = win ? /^[\\/]+/ : /^\/+/
  if (rest !== '' && r !== '' && !sep.test(rest)) return p
  return rest.replace(sep, '')
}

// Characters a decoded segment must not gain: controls and bidi overrides would
// let an encoded name render as something it is not, and a separator would
// split one name into two.
const UNSAFE_DECODED_RE = /[\u0000-\u001f\u007f\u200e\u200f\u202a-\u202e\u2066-\u2069/\\]/

/** `p` with its percent-escapes decoded, for DISPLAY only (`a%20b.md` →
 *  `a b.md`). Some transports name a file by its URL-encoded spelling; shown
 *  raw, every space reads as `%20`. Each segment decodes on its own and keeps
 *  its encoded form when decoding fails or would yield a separator, a control
 *  or a bidi character. Never use the result to open or probe a file: a name
 *  can genuinely contain `%20`. */
export function decodePathForDisplay(p: string): string {
  if (!/%[0-9A-Fa-f]{2}/.test(p)) return p
  return p.split('/').map(seg => {
    if (!seg.includes('%')) return seg
    try {
      const d = decodeURIComponent(seg)
      return UNSAFE_DECODED_RE.test(d) ? seg : d
    } catch {
      return seg
    }
  }).join('/')
}
