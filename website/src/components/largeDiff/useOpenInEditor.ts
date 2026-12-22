/**
 * "Open in <editor>" for a file: the link that opens it at a line in the
 * viewer's editor. It builds no link of its own; it picks between the two the
 * dashboard already has:
 *
 * - `remoteEditorUrl` when `dashboard.remote_editor.host` is set (the viewer's
 *   editor over the viewer's own SSH, as the panel's ⋯ menu);
 * - else `editorFileUrl`, the local `<editor>://file` link a modifier-click in
 *   a diff opens (`DiffBlock.tsx`), offered only once the desktop shell says
 *   this window's gateway runs on this machine, the same gate that click uses.
 *
 * The SSH link needs the setting to name an editor. The local link uses it too and
 * is Kiro IDE when it names none. `remote: false` skips the SSH link, for a path a
 * transcript names, which may live on a machine other than the gateway's. Neither
 * link is offered in the desktop agent's own windows, whose open handler refuses
 * an editor link.
 *
 * null when neither link can be built: the caller then shows no action.
 */
import { useEffect, useState } from 'react'
import { useBranding } from '../../hooks/useBranding'
import { appPathname } from '../../lib/basePath'
import { isDesktopAgentWindowPath } from '../../lib/framedWindow'
import { canPickFolderNatively } from '../../lib/electron'
import {
  REMOTE_EDITORS, editorFileUrl, localEditorPathLinkable, remoteEditorUrl, type LocalEditorScheme,
} from '../../utils/remoteEditorUrl'

export interface OpenInEditor {
  /** The editor's brand name, for the action's label. */
  editorName: string
  /** The link that opens the file at `line` (1 when omitted), or null when this
   *  line cannot be linked. */
  hrefAt: (line?: number) => string | null
  /** True for the SSH remote link. */
  remote: boolean
}

function validLine(line: number | undefined): number | null {
  if (line === undefined) return 1
  return Number.isInteger(line) && line >= 1 ? line : null
}

/** Whether the desktop shell confirms this window's gateway runs on this computer.
 *  Asked once per mount, and only while a local link could be offered, so a menu
 *  that never opens asks nothing. The answer is false until the shell has replied. */
function useGatewayIsHere(enabled: boolean): boolean {
  const [here, setHere] = useState(false)
  useEffect(() => {
    if (!enabled) return
    let live = true
    void canPickFolderNatively().then(answer => { if (live) setHere(answer) })
    return () => { live = false }
  }, [enabled])
  return enabled && here
}

export function useOpenInEditor(
  path: string | null | undefined,
  { remote = true }: { remote?: boolean } = {},
): OpenInEditor | null {
  const { remoteEditor, remoteEditorHost } = useBranding()
  const agentWindow = isDesktopAgentWindowPath(appPathname())
  const remoteReady = remote && !agentWindow && !!path && Object.hasOwn(REMOTE_EDITORS, remoteEditor) && !!remoteEditorHost
    && remoteEditorUrl(remoteEditor, remoteEditorHost, path) != null
  const here = useGatewayIsHere(!!path && !remoteReady && !agentWindow)
  if (!path || agentWindow) return null
  if (remoteReady) {
    return {
      editorName: REMOTE_EDITORS[remoteEditor],
      remote: true,
      hrefAt: line => remoteEditorUrl(remoteEditor, remoteEditorHost, path, 'file', line),
    }
  }
  if (!here || !localEditorPathLinkable(path)) return null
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
