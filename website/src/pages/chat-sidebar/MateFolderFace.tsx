/**
 * A mate's home folder wears the mate's face instead of the folder
 * glyph. The gateway marks the folder `mate_home` and owns it as
 * `member:<store>`; the face is the roster row on that memory store. A folder
 * the roster does not match (the read is loading or failed, the mate was
 * deleted) draws the plain glyph. The same roster row names the Bot its menu
 * opens (`MateFolderOpenItem`).
 */
import { useQuery } from '@tanstack/react-query'
import { Users } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router-dom'

import { membersRosterQuery } from '../../api/membersQuery'
import { crewDisplayName } from '../../components/AgentSelector'
import CrewAvatar from '../../components/CrewAvatar'
import FolderGlyph from '../../components/FolderGlyph'
import { useGuardedLeave, useIsCurrentUrl } from '../../components/NavigationLeaveGuard'
import { ContextMenuItem } from '../../components/ui/context-menu'
import { DropdownMenuItem } from '../../components/ui/dropdown-menu'
import { i18nT } from '../../i18n/t'
import { busySlotKeys, type OpenMateSessionsState } from '../../lib/crewMode'
import { isFramedOrEmbeddedPath } from '../../lib/framedWindow'
import { useAppSelector } from '../../store'
import type { ChatFolder } from '../../types'

const MEMBER_PREFIX = 'member:'

/** The memory store of the mate whose home folder this is, else ''. */
export const mateStoreOfFolder = (folder: ChatFolder): string =>
  folder.mate_home && folder.owner_app?.startsWith(MEMBER_PREFIX) ? folder.owner_app.slice(MEMBER_PREFIX.length) : ''

function PlainGlyph({ folder, open, className, testId }: FaceProps) {
  return <FolderGlyph color={folder.color} icon={folder.icon} size={14} open={open} className={className} testId={testId} />
}

interface FaceProps {
  folder: ChatFolder
  open: boolean
  className?: string
  testId?: string
}

function MateFace(props: FaceProps & { store: string }) {
  const { data } = useQuery(membersRosterQuery)
  const row = Array.isArray(data) ? data.find(r => r.memory_store === props.store) ?? null : null
  // Live like the Mates page: the mate thread or a session it dispatched is busy.
  const slotKey = row?.slot_key || ''
  const liveBusy = useAppSelector(s => !!slotKey && busySlotKeys(s.dashboard.slots, s.chat.subagentQueued).has(slotKey))
  if (!row) return <PlainGlyph {...props} />
  return (
    <span data-testid={props.testId} data-mate-folder={row.name} aria-hidden="true" className="shrink-0 inline-flex">
      <CrewAvatar seed={row.name} avatar={row.avatar} size={14} working={row.running || liveBusy ? 'subtle' : undefined} />
    </span>
  )
}

/** The item a Bot's folder menu holds in place of the folder writes the
 *  gateway refuses: open that Bot's card on the Bots page, on Sessions, where
 *  the person turns its sessions out of their list or deletes the Bot (which
 *  hands the folder back). The way the sidebar's Bot row menu opens a Bot
 *  (`MateRowMenu`), without its `tab`. With no roster row on *home*'s memory
 *  store (the read is loading or failed), or on a frame's own route
 *  (`isFramedOrEmbeddedPath`: the IDE's embedded Sessions pane, whose routes
 *  hold no Bots page), the item is drawn disabled, so the menu is still this
 *  one and never the browser's. */
export function MateFolderOpenItem({ home, ctx, testId }: { home: ChatFolder; ctx: boolean; testId: string }) {
  const { data } = useQuery(membersRosterQuery)
  const navigate = useNavigate()
  const guardedLeave = useGuardedLeave()
  const isCurrentUrl = useIsCurrentUrl()
  const { pathname } = useLocation()
  const store = mateStoreOfFolder(home)
  const row = Array.isArray(data) ? data.find(r => r.memory_store === store) : undefined
  const target = isFramedOrEmbeddedPath(pathname) ? undefined : row
  const Item = ctx ? ContextMenuItem : DropdownMenuItem
  const open = (name: string) => {
    const path = `/members?member=${encodeURIComponent(name)}`
    const here = isCurrentUrl(path)
    guardedLeave(() => {
      const state: OpenMateSessionsState & { leaveGranted?: true } = { openMateSessions: true, ...(here ? {} : { leaveGranted: true }) }
      navigate(path, { replace: here, state })
    }, path)
  }
  return (
    <Item data-testid={testId} disabled={!target} onSelect={() => { if (target) open(target.name) }}>
      <Users size={13} /> {i18nT('pages.chatSidebar.open_bot_of_folder', { name: row ? crewDisplayName(row) : home.name })}
    </Item>
  )
}

export { isMateManaged } from '../../utils/mateFolders'

export function MateFolderFace(props: FaceProps) {
  const store = mateStoreOfFolder(props.folder)
  // The roster query registers only on a mate's folder row.
  return store ? <MateFace {...props} store={store} /> : <PlainGlyph {...props} />
}
