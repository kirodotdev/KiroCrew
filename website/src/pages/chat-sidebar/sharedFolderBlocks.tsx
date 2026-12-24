/** The tree lane's blocks for the folders other people shared with you: a folder
 *  like any other, with its owner and the shared mark. It is the owner's folder, so
 *  it has no menu, rename or drag, and nothing is dropped on it. */
import { Plus } from 'lucide-react'
import Clickable from '../../components/Clickable'
import ErrorNotice from '../../components/ErrorNotice'
import { FolderBody } from '../../components/FolderBody'
import FolderGlyph from '../../components/FolderGlyph'
import SharedMark from '../../components/SharedMark'
import { IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { offlineProps } from '../../utils/offline'
import { FOLDER_BODY_CLS, FOLDER_BODY_OPEN_PADDING, FOLDER_ROW_STICKY_Z } from './chrome'
import type { LaneRows } from './laneRows'
import type { SidebarScope } from './scope'
import type { SharedFolderRow } from './sharedRows'

export function createSharedFolderBlocks(shell: SidebarScope & LaneRows) {
  const { connected, gatewayConnecting, heldLane, listNarrowed, renderSessionRow, renderStaleSection, shared, sidebarRows, splitStale } = shell

  const renderBlock = (row: SharedFolderRow) => {
    const { id, folder, failure } = row
    const all = sidebarRows.folderTree.rowsIn(id)
    if (listNarrowed && all.length === 0) return null
    const open = !shared.collapsed.has(id)
    const { fresh, stale } = splitStale(all)
    const { rows, navScope, container } = heldLane(fresh, 'list', `tree:folder:${id}`)
    const newChat = i18nT('pages.chatSidebar.new_chat_in_name', { name: folder.name })
    const hasBody = all.length > 0 || failure !== null
    return (
      <div key={id} data-testid="shared-folder" data-shared-folder={id} className="mb-0.5"
        style={{ '--folder-pin-stack': 'var(--folder-row-sticky-h)' } as React.CSSProperties}>
        <div role="group" aria-label={i18nT('pages.chatSidebar.folder_2', { name: folder.name })}
          style={{ top: 'calc(-1 * var(--folder-row-sticky-inset))', zIndex: FOLDER_ROW_STICKY_Z }}
          className="folder-row folder-row-sticky group sticky flex items-center gap-2 px-3.5 py-1.5 rounded-md text-sm text-muted transition-all hover:text-text hover:bg-bg-hover">
          <Clickable className="flex items-center gap-[5px] flex-1 min-w-0 cursor-pointer rounded focus-ring"
            aria-expanded={open}
            aria-label={i18nT(open ? 'pages.chatSidebar.collapse_folder_name' : 'pages.chatSidebar.expand_folder_name', { name: folder.name })}
            onClick={() => shared.toggleCollapsed(id)}>
            <FolderGlyph size={14} open={open} />
            <span className="text-[13px] font-medium text-text truncate" title={folder.name}>{folder.name}</span>
            <span className="flex-1 min-w-0 text-[12px] truncate">{folder.owner.name || folder.owner.email}</span>
            <SharedMark testId="folder-shared" />
            <span className="text-[11px] tabular-nums shrink-0">{all.length}</span>
          </Clickable>
          {folder.can_open && (
            <div className="absolute top-1/2 -translate-y-1/2 right-1.5 flex items-center rounded-md p-1 bg-card border border-border shadow-sm transition-all opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 group-has-[:focus-visible]:opacity-100 [@media(hover:none)]:opacity-100 [@media(hover:none)]:static [@media(hover:none)]:translate-y-0 [@media(hover:none)]:shrink-0 [@media(hover:none)]:-my-1 [@media(hover:none)]:p-0 [@media(hover:none)]:bg-transparent [@media(hover:none)]:border-transparent [@media(hover:none)]:shadow-none">
              <IconButton data-testid="shared-folder-new-chat" aria-label={newChat} aria-busy={shared.opening}
                className="p-[4px] rounded text-muted hover:text-accent hover:bg-bg-hover"
                {...offlineProps(connected, i18nT('utils.offline.create_sessions'), newChat, gatewayConnecting)}
                onClick={() => { if (connected) shared.newChatIn(row) }}><Plus size={12} /></IconButton>
            </div>
          )}
        </div>
        {hasBody && (
          <FolderBody padding={FOLDER_BODY_OPEN_PADDING} open={open}>
            <div className={FOLDER_BODY_CLS}>
              {failure !== null && <ErrorNotice variant="inline" impact="partial" message={failure} testId="shared-folder-failed" askAgent />}
              {rows.map((s, i) => renderSessionRow(s, 1, rows[i + 1] ?? null, navScope, navScope, container))}
              {renderStaleSection(id, stale, 1, folder.name)}
            </div>
          </FolderBody>
        )}
      </div>
    )
  }
  return { renderSharedFolders: (): React.ReactNode => shared.sharedFolders.map(renderBlock) }
}

export type SharedFolderBlocks = ReturnType<typeof createSharedFolderBlocks>
