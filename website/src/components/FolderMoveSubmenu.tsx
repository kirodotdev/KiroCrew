import type React from 'react'
import { Folder, FolderPlus, Check, ChevronRight } from 'lucide-react'
import type { ChatFolder } from '../types'
import FolderGlyph from './FolderGlyph'
import { orderFoldersWithPaths, type FolderSortMode } from '../utils/folderTree'
import { offlineMenuRow, offlineProps } from '../utils/offline'
import { useConnected, useGatewayConnecting } from '../hooks/useConnected'
import OfflineMenuReason, { OfflineReasonRow, REASON_ROW_WIDTH } from './OfflineMenuReason'
import { i18nT } from '../i18n/t'
import {
  DropdownMenuSub, DropdownMenuSubTrigger, DropdownMenuSubContent, DropdownMenuItem, DropdownMenuSeparator,
} from './ui/dropdown-menu'
import {
  ContextMenuSub, ContextMenuSubTrigger, ContextMenuSubContent, ContextMenuItem, ContextMenuSeparator,
} from './ui/context-menu'

interface FolderMoveSubmenuProps {
  readonly folders: readonly ChatFolder[]
  /** Invoked with the chosen folder id, or null for the root entry. */
  readonly onPick: (folderId: string | null) => void
  /** When set, the matching entry shows a checkmark. null/'' marks the root entry. */
  readonly currentFolderId?: string | null
  /** Which menu family this submenu nests inside — chooses Radix Dropdown vs Context primitives. */
  readonly variant: 'dropdown' | 'context'
  /** Trigger label (defaults to "Move to folder"). */
  readonly label?: string
  /** Label for the "no folder (root)" entry. */
  readonly rootLabel?: string
  /**
   * Sibling order of the listed folders. A CHAT-folder caller passes the
   * person's `dashboard.folder_sort` (`useFolderSortMode`) so the picker lists
   * the tree in the order the sidebar beside it draws. The artifact-library
   * callers leave the default: that preference is the chat sidebar's, and
   * artifact folders keep their own stored order.
   */
  readonly sortMode?: FolderSortMode
  /**
   * Dim the trigger and announce it as unavailable, for a caller whose `onPick`
   * refuses while the gateway is down.
   *
   * Opt-in, defaulting to off, because the refusal is the CALLER's: the sidebar
   * session menus and the artifact-library pickers reach different sinks and are
   * not this PR's to judge. Only the chat-folder re-parent callers pass it.
   *
   * The trigger is dimmed rather than Radix-`disabled`: the submenu still opens,
   * so a reader can see which folders exist and read the offline tooltip, and the
   * pick is refused at the sink with a notice that names moving. Disabling it
   * would take the trigger out of the focus order and drop the tooltip with
   * `pointer-events-none`, leaving a screen-reader user no way to learn why.
   */
  /** Localized verb for the trigger tooltip and the destination rows' offline
   *  tooltip and name. Defaults to the folder-move verb. */
  readonly offlineVerb?: string
  /**
   * When set, the list ends with a "New folder…" entry that calls this, for a
   * caller that can create a folder and move the item into it in one step.
   * Absent, the submenu lists existing folders only.
   */
  readonly onNewFolder?: () => void
  /** Label for the "New folder…" entry; required in substance when `onNewFolder` is set. */
  readonly newFolderLabel?: string
}

/**
 * "Move to folder" as a native Radix submenu, shared by the sidebar session
 * menus (dropdown + right-click context) and the session-header dropdown so all
 * three behave identically. Rendering through the real Radix Sub primitives
 * (rather than a bespoke anchored popover) gives roving-focus keyboard nav,
 * collision handling, and focus management for free.
 *
 * Folders render in pre-order tree sequence (orderFoldersWithPaths), each row
 * indented by depth (12 + depth*16 px, matching the sidebar folder tree). The
 * full ancestry path is the row's title (hover tooltip + accessible name) so
 * same-named subfolders under different parents stay unambiguous.
 *
 * `variant` selects the primitive family: a submenu must use the same menu
 * family as its parent (a DropdownMenuSub can only live inside a DropdownMenu,
 * a ContextMenuSub inside a ContextMenu).
 */
/**
 * The picker's item list, shared between the nested submenu below and
 * root-level menu surfaces (e.g. the artifact detail page's folder chip,
 *). `Item` is the Radix menu-item primitive of the hosting menu
 * family — items must match their parent menu's family.
 */
export function FolderPickerItems({ folders, onPick, currentFolderId, rootLabel = 'No folder (root)', Item, sortMode = 'custom', offlineVerb, onNewFolder, newFolderLabel, Separator }: {
  readonly folders: readonly ChatFolder[]
  /** The sidebar's folder sort mode, so a CHAT-folder picker lists the tree in
   *  the order the sidebar draws. A prop rather than a hook read here because
   *  the artifact detail page reuses these rows for ARTIFACT folders, which have
   *  their own ordering and must not follow the chat sidebar's mode; only the
   *  chat-folder callers pass it. */
  readonly sortMode?: FolderSortMode
  readonly onPick: (folderId: string | null) => void
  readonly currentFolderId?: string | null
  readonly rootLabel?: string
  readonly offlineVerb?: string
  readonly Item: MenuItemComponent
  /** Ends the list with a "New folder…" entry that calls this (see
   *  `FolderMoveSubmenu`'s prop of the same name). */
  readonly onNewFolder?: () => void
  readonly newFolderLabel?: string
  /** The hosting menu family's separator, drawn above the "New folder…" entry
   *  so it reads as an action rather than one more destination. */
  readonly Separator?: React.ComponentType
}) {
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  const verb = offlineVerb ?? i18nT('utils.offline.move_folders')
  const atRoot = currentFolderId == null || currentFolderId === ''
  const ordered = orderFoldersWithPaths(folders, sortMode)
  return (
    <>
      <Item title={rootLabel} {...offlineMenuRow(connected, verb, rootLabel, () => onPick(null), connecting)}>
        <Folder size={13} className="text-muted shrink-0" />
        <span className="truncate">{rootLabel}</span>
        {atRoot && <Check size={13} className="ml-auto text-accent shrink-0" />}
      </Item>
      {ordered.map(({ folder: f, depth, path }) => (
        <Item key={f.id} title={path} style={depth > 0 ? { paddingLeft: `${12 + depth * 16}px` } : undefined} {...offlineMenuRow(connected, verb, path, () => onPick(f.id), connecting)}>
          {/* The folder's own mark, as the sidebar row draws it: its emoji icon
              when it has one, else the lucide folder tinted by its palette
              color. A plain accent glyph here made every destination look the
              same and broke the visual match with the sidebar beside it. */}
          <FolderGlyph color={f.color} icon={f.icon} size={13} className="shrink-0 text-muted" />
          {/* Two nested folders can share a name, and the indent that tells them
              apart is visual only. `title` shows the full path on pointer hover,
              which no browser opens on keyboard focus, so the path rides along
              as visually-hidden text and becomes part of the item's name. Only
              when it says something the name does not -- and then the visible
              name is aria-hidden, so the item is spoken as its path once rather
              than as the leaf name followed by a path ending in that same name.
              `select-none` keeps the hidden path out of a copied selection. */}
          <span className="truncate" aria-hidden={path !== f.name || undefined}>{f.name}</span>
          {path !== f.name && <span className="sr-only select-none">{path}</span>}
          {currentFolderId === f.id && <Check size={13} className="ml-auto text-accent shrink-0" />}
        </Item>
      ))}
      {/* The New folder entry carries its own standing reason below it. */}
      {!connected && !onNewFolder && <OfflineReasonRow testId="folder-move-offline-reason" className={`${REASON_ROW_WIDTH} px-2 py-1`} message={connecting ? i18nT('app.gateway_connecting') : i18nT('utils.offline.gateway_offline_reconnect', { action: verb })} />}
      {onNewFolder && <NewFolderEntry Item={Item} Separator={Separator} onNewFolder={onNewFolder} label={newFolderLabel ?? ''} />}
    </>
  )
}

type MenuItemComponent = React.ComponentType<{
  title?: string
  style?: React.CSSProperties
  onSelect?: (event: Event) => void
  children?: React.ReactNode
  offline?: boolean
  'aria-disabled'?: React.AriaAttributes['aria-disabled']
  'aria-label'?: string
}>

/**
 * The list's closing "New folder…" action. The entry creates a folder, a gateway
 * write, so offline it is gated the way the sidebar's own New folder row is:
 * dimmed, named why, and refused on select with the submenu left open over the
 * standing reason.
 */
function NewFolderEntry({ Item, Separator, onNewFolder, label }: {
  readonly Item: MenuItemComponent
  readonly Separator?: React.ComponentType
  readonly onNewFolder: () => void
  readonly label: string
}) {
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  return (
    <>
      {Separator && <Separator />}
      <Item title={label} {...offlineMenuRow(connected, i18nT('utils.offline.create_folders'), label, onNewFolder, connecting)}>
        <FolderPlus size={13} className="text-accent shrink-0" />
        <span className="truncate font-medium">{label}</span>
      </Item>
      <OfflineMenuReason testId="folder-move-new-folder-offline" connecting={connecting} />
    </>
  )
}

export default function FolderMoveSubmenu({
  folders,
  onPick,
  currentFolderId,
  variant,
  label = 'Move to folder',
  rootLabel = 'No folder (root)',
  sortMode = 'custom',
  offlineVerb,
  onNewFolder,
  newFolderLabel,
}: FolderMoveSubmenuProps) {
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  const gated = !connected
  // Pick the primitive family for this surface. Both families share the same
  // props shape, so the body below is identical regardless of variant.
  const Sub = variant === 'context' ? ContextMenuSub : DropdownMenuSub
  const SubTrigger = variant === 'context' ? ContextMenuSubTrigger : DropdownMenuSubTrigger
  const SubContent = variant === 'context' ? ContextMenuSubContent : DropdownMenuSubContent
  const Item = variant === 'context' ? ContextMenuItem : DropdownMenuItem
  const Separator = variant === 'context' ? ContextMenuSeparator : DropdownMenuSeparator
  const verb = offlineVerb ?? i18nT('utils.offline.move_folders')

  return (
    <Sub>
      <SubTrigger
        className={gated ? 'text-muted opacity-40' : undefined}
        {...offlineProps(connected, verb, label, connecting)}
      >
        <Folder size={13} className="shrink-0 text-muted" />
        <span className="flex-1">{label}</span>
        <ChevronRight size={12} className="text-muted" />
      </SubTrigger>
      <SubContent className="min-w-[170px] max-h-[280px] overflow-y-auto">
        <FolderPickerItems folders={folders} onPick={onPick} currentFolderId={currentFolderId} rootLabel={rootLabel} Item={Item} sortMode={sortMode} offlineVerb={offlineVerb} onNewFolder={onNewFolder} newFolderLabel={newFolderLabel} Separator={Separator} />
      </SubContent>
    </Sub>
  )
}
