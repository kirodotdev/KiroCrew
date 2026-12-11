/**
 * "Open in <editor>" for the paged diff view: the link that opens the CURRENT
 * file at a line in the viewer's editor. It builds no link of its own; it picks
 * between the two the dashboard already has:
 *
 * - `remoteEditorUrl` when `dashboard.remote_editor` names an editor and a host
 *   (the viewer's editor over the viewer's own SSH, as the panel's ⋯ menu);
 * - else `editorFileUrl`, the local `<editor>://file` link a modifier-click in
 *   a diff opens (`DiffBlock.tsx`), offered only once the desktop shell says
 *   this window's gateway runs on this machine, the same gate that click uses.
 *   Its editor is the setting's, `kiro` when unset.
 *
 * null when neither link can be built: the caller then shows no action.
 */
import { useQuery } from '@tanstack/react-query'
import { useBranding } from '../../hooks/useBranding'
import { canPickFolderNatively } from '../../lib/electron'
import { REMOTE_EDITORS, remoteEditorUrl } from '../../utils/remoteEditorUrl'
import { WINDOWS_ABS_PATH_RE } from '../../utils/urlTransform'
import { editorFileUrl, type LocalEditorScheme } from '../DiffBlock'

export interface OpenInEditor {
  /** The editor's brand name, for the action's label. */
  editorName: string
  /** The link that opens the file at `line` (1 when omitted), or null when this
   *  line cannot be linked. */
  hrefAt: (line?: number) => string | null
  /** True for the SSH remote link. */
  remote: boolean
}

/** A local path the `<editor>://file` link check accepts: absolute, with no
 *  `.`/`..` segment and no control character or (POSIX) backslash. */
function localPathLinkable(path: string): boolean {
  const drive = WINDOWS_ABS_PATH_RE.test(path)
  if (!drive && !path.startsWith('/')) return false
  const rest = drive ? path.slice(2).replace(/\\/g, '/') : path
  if (/[\u0000-\u001f]/.test(rest) || (!drive && rest.includes('\\'))) return false
  return !rest.split('/').some(s => s === '.' || s === '..')
}

function validLine(line: number | undefined): number | null {
  if (line === undefined) return 1
  return Number.isInteger(line) && line >= 1 ? line : null
}

export function useOpenInEditor(path: string | null | undefined): OpenInEditor | null {
  const { remoteEditor, remoteEditorHost } = useBranding()
  const remoteReady = !!path && Object.hasOwn(REMOTE_EDITORS, remoteEditor) && !!remoteEditorHost
    && remoteEditorUrl(remoteEditor, remoteEditorHost, path) != null
  const { data: here = false } = useQuery({
    queryKey: ['can-pick-folder-natively'],
    queryFn: canPickFolderNatively,
    enabled: !!path && !remoteReady,
    staleTime: Infinity,
  })
  if (!path) return null
  if (remoteReady) {
    return {
      editorName: REMOTE_EDITORS[remoteEditor],
      remote: true,
      hrefAt: line => remoteEditorUrl(remoteEditor, remoteEditorHost, path, 'file', line),
    }
  }
  if (!here || !localPathLinkable(path)) return null
  const scheme: LocalEditorScheme = remoteEditor === 'vscode' ? 'vscode' : 'kiro'
  return {
    editorName: REMOTE_EDITORS[scheme],
    remote: false,
    hrefAt: line => {
      const n = validLine(line)
      return n == null ? null : editorFileUrl(scheme, path, n)
    },
  }
}
