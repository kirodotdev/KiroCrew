/** The conductor mode workers filed in a folder that the list leaves out
 *  (`crewModeView`): their conductor's Board lists them, so a line under the folder row
 *  says how many there are and links to the session that has them. */
import { Trans } from 'react-i18next'
import Clickable from '../../components/Clickable'
import OfflineMenuReason from '../../components/OfflineMenuReason'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import { Btn } from '../../components/ui'
import { fmtListParts, fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { workersUnderListedRoots } from '../../lib/crewMode'
import { switchSlot } from '../../store/chatSlice'
import type { ChatFolder } from '../../types'
import { offlineMenuRow, offlineProps } from '../../utils/offline'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import type { SidebarScope } from './scope'
import type { Slot } from './types'

/** Folder id -> the conductor of each left-out worker filed directly in it, one entry
 *  per worker, so a conductor repeats and the length is the number of workers. */
export type FolderWorkers = ReadonlyMap<string, readonly Slot[]>
export const NO_FOLDER_WORKERS: FolderWorkers = new Map()

export function indexFolderWorkers(rows: readonly Slot[], listed: readonly Slot[]): FolderWorkers {
  const index = new Map<string, Slot[]>()
  for (const { worker, root } of workersUnderListedRoots(rows, listed)) {
    if (!worker.folder_id) continue
    index.set(worker.folder_id, [...(index.get(worker.folder_id) ?? []), root])
  }
  return index
}

/** The entries of `folder`, plus those of every folder `childrenOf` reaches when it is
 *  given. `seen` guards against a `parent_id` cycle on disk. */
export function conductorsOfFolder(
  folder: ChatFolder, workers: FolderWorkers, childrenOf?: (f: ChatFolder) => readonly ChatFolder[], seen = new Set<string>(),
): readonly Slot[] {
  if (workers.size === 0 || seen.has(folder.id)) return []
  seen.add(folder.id)
  const own = workers.get(folder.id) ?? []
  return childrenOf ? [...own, ...childrenOf(folder).flatMap(f => conductorsOfFolder(f, workers, childrenOf, seen))] : own
}

/** The line under a folder row, or nothing when no worker is left out. A line of its own,
 *  wrapped and never cut: a board column has no room for it beside the folder's name.
 *  `className` is the left pad that starts it under that name. */
export function FolderWorkersNote({ conductors, className, shell }: {
  conductors: readonly Slot[]; className: string; shell: Pick<SidebarScope, 'connected' | 'gatewayConnecting' | 'dispatch' | 'onSelectSlot'>
}) {
  if (conductors.length === 0) return null
  const { connected, gatewayConnecting, dispatch, onSelectSlot } = shell
  // One entry per conductor, however many of its workers are here.
  const roots = [...new Map(conductors.map(c => [c.key, c])).values()]
  // At most two controls on the line: with three or more, a menu holds all but the first.
  const linked = roots.length > 2 ? roots.slice(0, 1) : roots
  const rest = roots.slice(linked.length)
  const verb = i18nT('utils.offline.switch_sessions')
  const open = (key: string) => {
    // The gate every session row has: offline, the switch would open an empty pane.
    if (!connected) return
    dispatch(switchSlot({ key, announceOnMissing: true, gesture: true }))
    onSelectSlot?.(key)
  }
  let next = 0
  const names = fmtListParts([...linked.map(sessionDisplayTitle), ...(rest.length > 0 ? [i18nT('app.n_more', { count: rest.length })] : [])]).map(part => {
    if (part.type === 'literal') return part.value
    const root = linked[next++]
    if (root) return (
      <Clickable key={root.key} className="inline text-accent hover:underline cursor-pointer aria-disabled:cursor-not-allowed"
        {...offlineProps(connected, verb, part.value, gatewayConnecting)} onClick={() => open(root.key)}>{part.value}</Clickable>
    )
    return (
      <DropdownMenu key="more">
        <DropdownMenuTrigger asChild>
          <Btn type="button" className="inline p-0 border-none text-[11px] text-accent hover:bg-transparent hover:underline">{part.value}</Btn>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="max-w-[280px]">
          {rest.map(c => {
            const title = sessionDisplayTitle(c)
            return <DropdownMenuItem key={c.key} {...offlineMenuRow(connected, verb, title, () => open(c.key), gatewayConnecting)}><span className="min-w-0 break-words">{title}</span></DropdownMenuItem>
          })}
          <OfflineMenuReason connecting={gatewayConnecting} />
        </DropdownMenuContent>
      </DropdownMenu>
    )
  })
  return (
    <div data-testid="folder-workers-note" className={`pr-2 pb-1 text-[11px] text-muted break-words ${className}`}>
      <Trans i18nKey="pages.chatSidebar.folder_workers_elsewhere" count={conductors.length} values={{ n: fmtNumber(conductors.length) }} components={{ names: <>{names}</> }} />
    </div>
  )
}
