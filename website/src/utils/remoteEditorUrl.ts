import { WINDOWS_ABS_PATH_RE } from './urlTransform'

/**
 * The local editors the ⋯ menu's "Open in <editor>" row can target, by
 * `dashboard.remote_editor.editor` id (`REMOTE_EDITOR_IDS` in
 * config/sections_dashboard.py). The id is the editor's URL scheme; the value is
 * its brand name, shown as is in every language.
 */
export const REMOTE_EDITORS: Readonly<Record<string, string>> = { vscode: 'VS Code', kiro: 'Kiro IDE' }

/** What follows `<editor>:` in a remote-editor link, up to the host. */
const sshRemoteAuthority = '//vscode-remote/ssh-remote+'

/**
 * The link that opens `absPath` in the viewer's local `editor`, which connects to
 * `host` over the viewer's own SSH: `<editor>://vscode-remote/ssh-remote+<host><path>`,
 * ending in `:1` for a file and in `?windowId=_blank` for a folder.
 *
 * The `:1` line suffix is what makes the editor open a FILE: without it, VS Code
 * and Kiro both treat an `ssh-remote` path as a folder and open it as a remote
 * workspace. So a `kind: 'dir'` link carries no suffix and opens the folder, and
 * a file link carries it and shows the file. The editor strips the suffix
 * before opening the file.
 *
 * A folder opens as a workspace in the window that has focus, which replaces the
 * workspace already open there; `windowId=_blank` makes the editor open it in a
 * new window instead. A file stays in the current window, as a tab.
 *
 * null when the editor or host is unset, or the path is not absolute or has a
 * `.`/`..` segment: URL parsing drops dot segments before the editor reads the
 * `ssh-remote+<host>` segment, so `/a/../../ssh-remote+other/x` would connect to
 * another host. The host arrives as a DNS name or SSH alias (the branding
 * endpoint drops any other). Each path segment is percent-encoded, `!'()*`
 * included, so a `#`, `?` or space in a name stays part of the path and the
 * desktop app's editor-link check accepts it; a name that check refuses (a
 * backslash or control character) or that cannot be encoded (a lone surrogate
 * from a non-UTF-8 file name) gets no link.
 *
 * `line` (a positive integer) replaces the `:1` of a file link, so the editor
 * opens the file at that line; it is ignored for a folder and refused (no
 * link) when it is not a positive integer.
 */
export function remoteEditorUrl(
  editor: string,
  host: string,
  absPath: string,
  kind: 'file' | 'dir' = 'file',
  line?: number,
): string | null {
  if (!Object.hasOwn(REMOTE_EDITORS, editor) || !host || !absPath.startsWith('/')) return null
  if (line !== undefined && !(Number.isInteger(line) && line >= 1)) return null
  const segments = absPath.split('/')
  if (segments.some(s => s === '.' || s === '..')) return null
  // The desktop app's editor-link check refuses these, so its link would do nothing.
  if (/[\u0000-\u001f\\]/.test(absPath)) return null
  const encode = (segment: string) =>
    encodeURIComponent(segment).replace(/[!'()*]/g, c => `%${c.charCodeAt(0).toString(16).toUpperCase()}`)
  try {
    return `${editor}:${sshRemoteAuthority}${host}${segments.map(encode).join('/')}${kind === 'file' ? `:${line ?? 1}` : `?${new URLSearchParams({ windowId: '_blank' })}`}`
  } catch {
    return null
  }
}

/** The local editors a `<scheme>://file` link can open: the same ids as
 *  `dashboard.remote_editor.editor`, each its own URL scheme. */
export type LocalEditorScheme = 'vscode' | 'kiro'

/** `path` as the `<scheme>://file` link the desktop app opens after asking
 *  (`electron/external-scheme.js`, which takes `vscode` and `kiro`). Each
 *  segment is percent-encoded, `!'()*` included, so a space or `(` stays inside
 *  that link's path characters. A drive path goes as `/C:/<path>`,
 *  `/`-separated with the drive bare: the only drive form that link check takes. */
export function editorFileUrl(scheme: LocalEditorScheme, path: string, line?: number): string {
  const drive = WINDOWS_ABS_PATH_RE.test(path) ? `/${path.slice(0, 2)}` : ''
  const rest = drive ? path.slice(2).replace(/\\/g, '/') : path
  const encoded = rest.split('/')
    .map(segment => encodeURIComponent(segment).replace(/[!'()*]/g, c => `%${c.charCodeAt(0).toString(16).toUpperCase()}`))
    .join('/')
  return `${scheme}://file${drive}${encoded}${line === undefined ? '' : `:${line}`}`
}

/** A local path the `<editor>://file` link check accepts: absolute, with no
 *  `.`/`..` segment, no control character or (POSIX) backslash, and nothing
 *  `encodeURIComponent` refuses (a lone surrogate from a non-UTF-8 file name),
 *  so `editorFileUrl` never throws while a menu renders. */
export function localEditorPathLinkable(path: string): boolean {
  const drive = WINDOWS_ABS_PATH_RE.test(path)
  if (!drive && !path.startsWith('/')) return false
  const rest = drive ? path.slice(2).replace(/\\/g, '/') : path
  if (/[\u0000-\u001f]/.test(rest) || (!drive && rest.includes('\\'))) return false
  try {
    encodeURIComponent(rest)
  } catch {
    return false
  }
  return !rest.split('/').some(s => s === '.' || s === '..')
}
