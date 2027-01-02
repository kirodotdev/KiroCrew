/** The sidebar header: the Sessions title, the list menu (dashboards, board
 *  toggle, cleanup, model switch, tags, PR status refresh) and the split New
 *  button with its create menu (folders, private chats, import, chat in a folder
 *  or on a crew), then, on a team Crew, the identity row (`SidebarIdentityRow`). */
import { readsOffline } from '../../lib/offlineReading'
import { Plus, Monitor, FolderPlus, FolderX, MessageSquarePlus, Folder, ChevronRight, ChevronDown, ChevronsDownUp, BrushCleaning, MoreVertical, Tag as TagIcon, Columns3, Loader2, Cpu, Server, Megaphone, RefreshCw, Settings2, Zap, ZapOff, Sparkles } from 'lucide-react'
import { useId } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import { useCrewMode } from '../../hooks/usePreviewFlag'
import { memoryModeAllowsCrewMode, newChatCrewModeOffered } from '../../lib/crewMode'
import { isPermissionRefusal } from '../../api/apiError'
import ErrorNotice, { ErrorNoticeMenuItem } from '../../components/ErrorNotice'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubTrigger, DropdownMenuSubContent } from '../../components/ui/dropdown-menu'
import { LIST_HEADER_CLS, LIST_TITLE_CLS } from '../../components/listShell'
import ImportSessionItem from '../../components/ImportSessionItem'
import type { ChatFolder } from '../../types'
import { loadChatConfig, saveChatConfig } from '../chat/ChatSettings'
import { i18nT } from '../../i18n/t'
import { uiLocation } from '../../uiLocations/uiLocation'
import { PrivateChatRow } from './PrivateChatRow'
import { FavoriteChatMenu } from './FavoriteChatMenu'
import { SESSION_FAVORITES_SETTINGS_PATH } from '../../lib/sessionFavoritesWire'
import { isFramedOrEmbeddedPath } from '../../lib/framedWindow'
import { appPathname, isRelayedPane } from '../../lib/basePath'
import { createTabModeForClick } from './chrome'
import type { SidebarScope } from './scope'
import OfflineMenuReason from '../../components/OfflineMenuReason'
import { offlineMenuRow, offlineProps } from '../../utils/offline'
import { isMateManaged } from '../../utils/mateFolders'
import { errMessage } from '../../utils/thunkError'
import { reportForError } from '../../utils/errorReport'
import { SidebarIdentityRow } from './SidebarIdentityRow'
import { SessionCreateItemLabel, useSessionCreateItems, type SessionCreateItem } from '../../apps/sessionCreateContributions'
import InfoTip from '../../components/InfoTip'

/** The New menu rows enabled apps contribute; renders nothing when none do. */
function AppSessionCreateRows({ connected, gatewayConnecting, disabled, onPick }: { connected: boolean; gatewayConnecting: boolean; disabled: boolean; onPick: (item: SessionCreateItem) => void }) {
  const items = useSessionCreateItems()
  return (
    <>
      {items.map(item => (
        <DropdownMenuItem className="items-start" key={`${item.app}:${item.id}`} data-testid={`new-app-session-${item.app}-${item.id}`} disabled={disabled} {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), item.label, () => { onPick(item) }, gatewayConnecting)}>
          <SessionCreateItemLabel item={item} />
        </DropdownMenuItem>
      ))}
    </>
  )
}

/** The New menu row that makes, in one click, the chat type a plain New does not:
 *  a conductor mode chat when New chats start plain, a plain chat when they start
 *  in conductor mode (`dashboard.new_chat_crew_mode`). The label and the create
 *  both read the same render's setting, so the row makes what it names. Absent
 *  while the setting is unread, in a build or gateway without conductor mode,
 *  under a conductor default agent, and when New chats are Incognito or
 *  Temporary, where conductor mode cannot run. A failed read says so in its
 *  place, with the agent hand-off as a sibling menu item. */
function InverseChatRow({ connected, gatewayConnecting, disabled, onPick }: { connected: boolean; gatewayConnecting: boolean; disabled: boolean; onPick: (conductor: boolean) => void }) {
  const crewMode = useCrewMode()
  const { data: cfg, error: cfgError } = useQuery<{ new_chat_crew_mode?: boolean; default_memory_mode?: string }>({ queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000 })
  // shortcut: the agent catalog is a module read with no subscription, so a menu
  // opened before the first catalog lands shows no row until the next render;
  // subscribe to it if a first-second open ever needs the row.
  const tipId = useId()
  const hintId = useId()
  const errorId = useId()
  if (!crewMode || !newChatCrewModeOffered()) return null
  if (!cfg) {
    if (!cfgError) return null
    const message = i18nT('pages.chatSidebar.new_chat_type_read_failed')
    const report = reportForError(cfgError)
    return (
      <>
        <div className="px-2 py-1.5">
          <ErrorNotice id={errorId} message={message} report={report} variant="inline" testId="new-inverse-chat-error" />
        </div>
        <ErrorNoticeMenuItem Item={DropdownMenuItem} message={message} report={report} describedBy={errorId} />
      </>
    )
  }
  if (!memoryModeAllowsCrewMode(cfg.default_memory_mode || undefined)) return null
  const conductor = cfg.new_chat_crew_mode !== true
  const label = conductor ? i18nT('pages.chatSidebar.new_conductor_mode_chat') : i18nT('pages.chatSidebar.new_plain_chat')
  const tip = i18nT('pages.chatSidebar.new_chat_conductor_mode_tip')
  // The label names the type, and the bolt (the composer's Conductor mode chip)
  // or the struck-out bolt shows it, never New chat's plus. What conductor mode
  // does is the InfoTip. The lock its first message sets (`409 crew_mode_locked`)
  // is a consequence the reader needs before the click, so the conductor row
  // shows it as a visible hint line, in the private-mode rows' layout
  // (PrivateChatRow); a plain chat locks nothing and has none. A menu keeps Tab
  // from reaching the tip's glyph, so the hint and the tip are also the row's
  // description, read when the arrow keys reach the row; the row's name is its
  // label alone, not the glyph's. Offline, `offlineMenuRow`'s own name replaces it.
  return (
    <DropdownMenuItem className={conductor ? 'items-start' : undefined} data-testid="new-inverse-chat" data-chat-type={conductor ? 'conductor' : 'plain'} disabled={disabled} aria-label={label} aria-describedby={conductor ? `${hintId} ${tipId}` : tipId} {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), label, () => { onPick(conductor) }, gatewayConnecting)}>
      {conductor
        ? <>
          <Zap size={13} className="text-muted mt-[3px] shrink-0" aria-hidden="true" />
          <span className="flex min-w-0 flex-1 flex-col gap-px">
            <span>{label}</span>
            <span id={hintId} data-testid="new-inverse-chat-hint" className="whitespace-normal text-[11px] leading-snug text-muted">{i18nT('pages.chatSidebar.new_conductor_mode_chat_hint')}</span>
          </span>
        </>
        : <>
          <ZapOff size={14} className="text-muted" aria-hidden="true" />
          <span className="min-w-0 flex-1">{label}</span>
        </>}
      <InfoTip text={tip} />
      <span id={tipId} hidden>{tip}</span>
    </DropdownMenuItem>
  )
}

/** The header row. */
export function renderSidebarHeader(shell: SidebarScope): React.ReactNode {
  const { boardColumnsLoading, boardLaneActive, cleanupOpen, columnsError, columnsReady, collapseAllFolders, collapsible, connected, gatewayConnecting, createAppSessionMutation, createChatInFolder, createChatMutation, createEphemeralChatMutation, createFavoriteChatMutation,
    createRemoteChatMutation, creatingSlot, folderCleanupOpen, folderModeCompare, folderRowsDrawn, folders, isMobile,
    missingLanes, navigate, newChatMenuOpen, onMenuCloseAutoFocus, onOpenSlotInNewTab,
    paintedSidebarWidth, rawColumns, refuseCreateOffline, remoteCrewChatPreview, remoteCrewError, remoteCrewErrorId,
    restorePreBoardWidth, seedStateLanesMutation, setCleanupOpen, setFolderCleanupOpen, setFolderModal,
    setBroadcastOpen, setManageTagsOpen, setNewChatMenuOpen, setPrStatusRefreshError, setRemoteCrewError, setSeedError, setToggleSaveFailed,
    tagColumnsEnabled, warmCrews } = shell
  const { setCleanupError, setCleanupExpanded } = shell.sessionCleanup
  const { resetBulkPanel, setBulkModelOpen, setBulkSkipRunning } = shell.bulkModel
  const { openBulkTitles } = shell.bulkTitles
  // Narrow-sidebar header responsiveness: below ~256px the full "New chat"
  // label no longer fits next to the label + kebab, so collapse the create
  // button to icon-only; below ~200px also drop the "Sessions" label.
  const compactHeader = paintedSidebarWidth < 256
  const tinyHeader = paintedSidebarWidth < 200
  // A board user is still in board view while the columns load, so the toggle
  // offers the way out. Turning the board ON reads the columns to decide whether
  // to seed lanes, so it waits until they have loaded.
  const boardOn = tagColumnsEnabled && (rawColumns.length > 0 || boardColumnsLoading)
  const boardToggleBlocked = seedStateLanesMutation.isPending || (!boardOn && !columnsReady)
  // A reader refused the columns can never turn the board on, so the toggle is
  // hidden rather than left disabled with no reason.
  const boardToggleShown = boardOn || !isPermissionRefusal(columnsError)
  // The Sessions menu's trigger is held offline, and its rows write to the
  // gateway (board lanes, PR status), so a menu left open closes on the drop:
  // a row picked now would queue its write and run it on reconnect. Keyed on
  // the state, so the drop remounts the menu closed (this is a render
  // function, with no hooks of its own).
  const heldOffline = readsOffline() && !connected && !gatewayConnecting

  return (
    <>
      <div className={LIST_HEADER_CLS}>
        <div className={`flex items-center gap-1.5 min-w-0 flex-1 ${collapsible && !isMobile ? 'pl-9' : 'pl-1.5'}`}>
          {!tinyHeader && <span className={LIST_TITLE_CLS}>{i18nT('pages.chatSidebar.sessions')}</span>}
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <DropdownMenu key={heldOffline ? 'held' : 'live'} guideScope="menu:sessions.list-menu">
            <DropdownMenuTrigger asChild>
              <button className="mc-touch-hit w-7 h-7 rounded-md border border-border bg-transparent text-muted cursor-pointer flex items-center justify-center hover:border-border-strong hover:text-text transition-all" title={i18nT('pages.chatSidebar.more_options')} aria-label={i18nT('pages.chatSidebar.more_options')} {...(readsOffline() && !connected && !gatewayConnecting ? offlineProps(false, i18nT('utils.offline.use_session_menus')) : {})} {...uiLocation('sessions.list-menu')}><MoreVertical size={14} /></button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="min-w-[180px]">
              <DropdownMenuItem onSelect={() => navigate('/session-dashboards')} {...uiLocation('sessions.list-menu.dashboards')}>
                <Monitor size={14} className="text-muted" />
                {i18nT('commandCenter.all_title')}
              </DropdownMenuItem>
              {boardToggleShown && <DropdownMenuItem disabled={boardToggleBlocked} onClick={() => {
                if (boardToggleBlocked) return
                const next = !boardOn
                const cfg = loadChatConfig()
                // The toggle persists `tagColumnsEnabled` through saveChatConfig,
                // which returns false and rolls back when the write (or its dirty
                // marker) cannot be stored. Surface that failure and STOP before
                // clearing the error, seeding lanes or restoring widths — none of
                // which should happen for a preference that was not saved (GPT 6.1
                // F1, errors-use-error-notice).
                if (!saveChatConfig({ ...cfg, tagColumnsEnabled: next })) {
                  setToggleSaveFailed(true)
                  setSeedError(i18nT('pages.chatSidebar.failed_to_save_board_toggle'))
                  return
                }
                setToggleSaveFailed(false)
                setSeedError('')
                if (!next) {
                  // Leaving board view: give back the width the user chose before
                  // the lanes were auto-widened, rather than stranding a ~900px
                  // sidebar in list view.
                  restorePreBoardWidth()
                }
                // Seed when the board has no lanes and nothing configured worth
                // keeping. Seeding is additive and idempotent, so a repeat click
                // cannot duplicate lanes; the pending guard above only stops a
                // second request racing the first before the cache refreshes.
                if (next && !rawColumns.some(c => c.source === 'state' || c.name || (c.tag_ids || []).length || c.include_untagged)) {
                  seedStateLanesMutation.mutate()
                }
              }} {...uiLocation('sessions.list-menu.view')}>
                <Columns3 size={14} className={boardOn ? 'text-accent' : 'text-muted'} />
                {boardOn ? i18nT('pages.chatSidebar.switch_to_list_view') : i18nT('pages.chatSidebar.switch_to_board_view')}
              </DropdownMenuItem>}
              {tagColumnsEnabled && rawColumns.length > 0 && missingLanes.length > 0 && (
                <DropdownMenuItem
                  data-testid="add-state-lanes"
                  {...uiLocation('sessions.list-menu.add-lanes')}
                  disabled={seedStateLanesMutation.isPending}
                  onClick={() => { if (!seedStateLanesMutation.isPending) seedStateLanesMutation.mutate() }}
                >
                  <Columns3 size={14} className="text-muted" />
                  {i18nT('pages.chatSidebar.add_state_lanes')}
                </DropdownMenuItem>
              )}
              <DropdownMenuItem onClick={() => { setCleanupOpen(!cleanupOpen); setCleanupExpanded(false); setCleanupError('') }} {...uiLocation('sessions.list-menu.clean-up')}>
                <BrushCleaning size={14} className="text-muted" />
                {i18nT('pages.chatSidebar.clean_up_sessions')}
              </DropdownMenuItem>
              <DropdownMenuItem data-testid="clean-up-empty-folders" onClick={() => setFolderCleanupOpen(!folderCleanupOpen)}>
                <FolderX size={14} className="text-muted" />
                {i18nT('pages.chatSidebar.clean_up_empty_folders_menu')}
              </DropdownMenuItem>
              {/* Tree view only: board columns keep per-column collapse overrides this write does not clear. */}
              {folderRowsDrawn && !boardLaneActive && folders.some(f => !f.collapsed) && (
                <DropdownMenuItem data-testid="collapse-all-folders" onClick={collapseAllFolders}>
                  <ChevronsDownUp size={14} className="text-muted" />
                  {i18nT('pages.chatSidebar.collapse_all_folders')}
                </DropdownMenuItem>
              )}
              <DropdownMenuItem onClick={() => { setBulkModelOpen(true); resetBulkPanel(); setBulkSkipRunning(true) }} {...uiLocation('sessions.list-menu.switch-model')}>
                <Cpu size={14} className="text-muted" />
                {i18nT('pages.chatSidebar.switch_all_to_model')}
              </DropdownMenuItem>
              <DropdownMenuItem data-testid="regenerate-all-titles-menu-item" onClick={openBulkTitles}>
                <Sparkles size={14} className="text-muted" />
                {i18nT('pages.chatSidebar.regenerate_all_titles_menu')}
              </DropdownMenuItem>
              <DropdownMenuItem data-testid="broadcast-menu-item" onClick={() => setBroadcastOpen(true)}>
                <Megaphone size={14} className="text-muted" />
                {i18nT('pages.chatSidebar.broadcast_menu')}
              </DropdownMenuItem>
              <DropdownMenuItem onClick={() => setManageTagsOpen(o => !o)} {...uiLocation('sessions.list-menu.manage-tags')}>
                <TagIcon size={14} className="text-muted" />
                {i18nT('pages.chatSidebar.manage_tags')}
              </DropdownMenuItem>
              {/* Re-reads the session cards' PR chips now instead of at the next
               *  background read; the new states arrive over the websocket. A
               *  repeat click needs no pending guard: the gateway floors forced
               *  reads per chip. */}
              <DropdownMenuItem data-testid="refresh-pr-status" onClick={() => {
                setPrStatusRefreshError('')
                api.refreshPullRequestStatuses().catch((err: unknown) => setPrStatusRefreshError(errMessage(err) || i18nT('pages.chatSidebar.refresh_pr_status_failed')))
              }}>
                <RefreshCw size={14} className="text-muted" />
                {i18nT('pages.chatSidebar.refresh_pr_status')}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => navigate('/settings/chat/sessions')} data-testid="sessions-settings">
                <Settings2 size={14} className="text-muted" />
                {i18nT('pages.chatSidebar.sessions_settings')}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          {/* Split create-button: main segment = one-click New chat; caret
           *  opens a menu grouping New folder + New chat in folder (flat
           *  folder flyout). Replaces the old standalone New-folder + New-chat
           *  header buttons. Menu is portaled to the body-level overlay root so the right-side
           *  folder flyout escapes the sidebar's overflow clip. */}
          <div className="relative flex items-center rounded-md bg-accent text-accent-fg overflow-hidden [@media(pointer:coarse)]:overflow-visible shrink-0" data-create-menu>
            <button
              disabled={creatingSlot}
              // Offline the PRESS affordances come off (`active:scale-95`, the
              // hover fill), so a create that will refuse does not animate as
              // accepted. No opacity dim: the accent fill is the wrapper's, so a
              // dim here would fade only the label, and dimming the wrapper would
              // drag down the caret, whose menu still opens offline.
              className={`mc-touch-hit-y flex items-center h-7 rounded-s-md cursor-pointer bg-transparent border-none text-accent-fg transition-all focus-visible:outline-offset-[-2px] focus-visible:outline-accent-fg disabled:opacity-70 disabled:cursor-wait disabled:active:scale-100 ${connected ? 'hover:bg-accent-hover active:scale-95' : ''} ${compactHeader ? 'justify-center w-7' : 'gap-1.5 pl-2 pr-2.5 text-[12px] font-semibold'}`}
              // Same gesture contract as a session row: plain click creates and
              // switches; Cmd/Ctrl-click and middle-click create the session as
              // a background TAB and leave the user where they are. Create
              // controls add Cmd/Ctrl+Shift-click, which opens the new session
              // in a new tab and switches to it (createTabModeForClick).
              // Both tab gestures are gated on `onOpenSlotInNewTab` — without a
              // tab strip (embedded hosts) there is nothing to open into, so the
              // modifier is ignored and the click stays an ordinary create.
              // Middle-press autoscroll is cancelled on mousedown, as on rows.
              onMouseDownCapture={onOpenSlotInNewTab ? (e => { if (e.button === 1) e.preventDefault() }) : undefined}
              onAuxClick={onOpenSlotInNewTab ? (e => {
                if (e.button !== 1 || creatingSlot) return
                e.preventDefault()
                // The same create as the caret menu's New chat row, which dims
                // and refuses offline; refused on both gestures, with the reason.
                if (!connected) { refuseCreateOffline(); return }
                createChatMutation.mutate({ inNewTab: 'background' })
              }) : undefined}
              onClick={e => { if (!connected) { refuseCreateOffline(); return } createChatMutation.mutate({ inNewTab: onOpenSlotInNewTab ? createTabModeForClick(e) : false }) }}
              title={i18nT('pages.chatSidebar.new_chat')}
              aria-label={i18nT('pages.chatSidebar.new_chat_session')}
              // Spread only while offline: this button also carries
              // `disabled={creatingSlot}`, and `aria-disabled="false"` would contradict it.
              {...(connected ? {} : offlineProps(connected, i18nT('utils.offline.create_sessions'), i18nT('pages.chatSidebar.new_chat_session'), gatewayConnecting))}
              aria-busy={creatingSlot}
              {...uiLocation('chat.new-session')}
            >{creatingSlot ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />}{!compactHeader && <span className="whitespace-nowrap">{creatingSlot ? i18nT('pages.chatSidebar.creating') : i18nT('pages.chatSidebar.new')}</span>}</button>
            <span className="w-px h-4 bg-accent-fg opacity-30" aria-hidden="true" />
            <DropdownMenu guideScope="menu:sessions.create-menu" open={newChatMenuOpen} onOpenChange={o => { setNewChatMenuOpen(o); if (!o) setRemoteCrewError('') }}>
              <DropdownMenuTrigger asChild>
                <button
                  className="mc-touch-hit-end flex items-center justify-center w-6 h-7 rounded-e-md cursor-pointer bg-transparent border-none text-accent-fg hover:bg-black/10 active:scale-95 transition-all focus-visible:outline-offset-[-2px] focus-visible:outline-accent-fg"
                  title={i18nT('pages.chatSidebar.create')} aria-label={i18nT('pages.chatSidebar.more_create_options')} {...(readsOffline() && !connected && !gatewayConnecting ? offlineProps(false, i18nT('utils.offline.create_sessions')) : {})} {...uiLocation('sessions.create-menu')}><ChevronDown size={13} /></button>
              </DropdownMenuTrigger>
              {/* max-w bounds the menu: the mode descriptions below are full
               *  sentences, and without an upper bound a flex item's automatic
               *  min-width lets the longest one stretch the menu across the
               *  session list instead of wrapping. */}
              <DropdownMenuContent align="end" className="min-w-[200px] max-w-[264px]" onCloseAutoFocus={onMenuCloseAutoFocus}>
                {/* The plain chat is what the button's main segment does, but a
                 *  menu that lists every OTHER way to create and omits the
                 *  ordinary one reads as if the other kinds were the only ones
                 *  the caret can make. Listed first so the default stays the
                 *  default. */}
                <DropdownMenuItem data-testid="new-plain-chat" disabled={creatingSlot} {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), i18nT('pages.chatSidebar.new_chat'), () => { createChatMutation.mutate({ inNewTab: false }) }, gatewayConnecting)}>
                  <MessageSquarePlus size={14} className="text-muted" /> {i18nT('pages.chatSidebar.new_chat')}
                </DropdownMenuItem>
                {/* The other chat type, one click, right under the default one. */}
                <InverseChatRow connected={connected} gatewayConnecting={gatewayConnecting} disabled={creatingSlot} onPick={conductor => { createChatMutation.mutate({ inNewTab: false, conductor }) }} />
                {/* New folder follows the chat rows: the everyday create
                 *  actions come first, then a divider, then the less common
                 *  kinds of session. */}
                <DropdownMenuItem data-testid="new-folder" {...offlineMenuRow(connected, i18nT('utils.offline.create_folders'), i18nT('pages.chatSidebar.new_folder'), () => { setFolderModal({ mode: 'create', parentId: '' }) }, gatewayConnecting)} {...uiLocation('sessions.create-menu.new-folder')}>
                  <FolderPlus size={14} className="text-muted" /> {i18nT('pages.chatSidebar.new_folder')}
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                {/* The two private modes are top-level rows, each naming its own
                 *  action and what it does with memory. They used to share a
                 *  submenu named for a word no other surface uses, which at phone
                 *  width collapsed into a caption that read as a button. */}
                <DropdownMenuItem className="items-start" data-testid="new-incognito-chat" disabled={creatingSlot} {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), i18nT('pages.chatSidebar.new_incognito_chat'), () => { createEphemeralChatMutation.mutate('incognito') }, gatewayConnecting)} {...uiLocation('sessions.create-menu.incognito')}>
                  <PrivateChatRow kind="incognito">{i18nT('pages.chatSidebar.new_incognito_chat')}</PrivateChatRow>
                </DropdownMenuItem>
                <DropdownMenuItem className="items-start" data-testid="new-temporary-chat" disabled={creatingSlot} {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), i18nT('pages.chatSidebar.new_temporary_chat'), () => { createEphemeralChatMutation.mutate('temporary') }, gatewayConnecting)} {...uiLocation('sessions.create-menu.temporary')}>
                  <PrivateChatRow kind="temporary">{i18nT('pages.chatSidebar.new_temporary_chat')}</PrivateChatRow>
                </DropdownMenuItem>
                {/* Saved favorites, below the divider with the other kinds of
                 *  session: each is a New chat that starts on its own agent,
                 *  model, effort and mode. New chat and New folder stay the two
                 *  everyday rows above it. Absent until a favorite is saved. */}
                {!isRelayedPane() && <FavoriteChatMenu
                  connected={connected}
                  gatewayConnecting={gatewayConnecting}
                  disabled={creatingSlot}
                  isMobile={isMobile}
                  // Cmd/Ctrl-click opens it as a tab, as on the New button.
                  onPick={(favorite, click) => { createFavoriteChatMutation.mutate({ favorite, inNewTab: onOpenSlotInNewTab && click ? createTabModeForClick(click) : false }) }}
                  // An embedded or framed pane's router sends the full Settings
                  // page back into the pane, so there it offers no Manage row.
                  onManage={isFramedOrEmbeddedPath(appPathname()) ? undefined : () => { navigate(SESSION_FAVORITES_SETTINGS_PATH) }}
                />}
                {/* Rows enabled apps contribute (`contributes.sessionCreateItems`):
                 *  host-rendered, each naming its app. */}
                <AppSessionCreateRows connected={connected} gatewayConnecting={gatewayConnecting} disabled={creatingSlot || createAppSessionMutation.isPending} onPick={item => { createAppSessionMutation.mutate(item) }} />
                {/* Import creates a session too, so it sits with the create rows
                 *  rather than only in a per-session ⋯ menu that has to be opened
                 *  on some unrelated session first. */}
                <ImportSessionItem Item={DropdownMenuItem} />
                {/* A mate's folder (its home and everything under it) takes no
                 *  chat a person starts, so the picker does not offer it. */}
                {(() => {
                  const pickable = folders.filter(f => !isMateManaged(f, folders))
                  if (pickable.length === 0) return null
                  const folderRows = (() => {
                    const roots = pickable.filter(f => !f.parent_id).sort(folderModeCompare)
                    const childrenOf = (pid: string) => pickable.filter(f => f.parent_id === pid).sort(folderModeCompare)
                    const items: { f: ChatFolder; depth: number }[] = []
                    const walk = (list: ChatFolder[], depth: number) => { for (const f of list) { items.push({ f, depth }); walk(childrenOf(f.id), depth + 1) } }
                    walk(roots, 0)
                    return items.map(({ f, depth }) => (
                      <DropdownMenuItem key={f.id} style={{ paddingLeft: `${12 + depth * 16}px` }} {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), f.name, () => { createChatInFolder(f.id, { focus: true }) }, gatewayConnecting)}>
                        <Folder size={14} className={depth === 0 ? 'text-muted' : 'text-muted/60'} /> {f.name}
                      </DropdownMenuItem>
                    ))
                  })()
                  // A flyout has nowhere to open at phone width (Radix pins a
                  // submenu to the trigger's side and only shifts it vertically),
                  // so on a phone the folders are listed inline under a caption.
                  // The caption carries no icon: drawn with the same Folder glyph
                  // as the rows under it, it read as one more tappable row. Text
                  // alone, in the FILTER / SORT BY caption style, marks a heading.
                  if (isMobile) {
                    return (
                      <>
                        <DropdownMenuSeparator />
                        <DropdownMenuLabel data-testid="new-chat-in-folder-caption" className="text-[11px] uppercase tracking-[.04em]">
                          {i18nT('pages.chatSidebar.new_chat_in_folder')}
                        </DropdownMenuLabel>
                        <div className="max-h-[240px] overflow-y-auto">{folderRows}</div>
                      </>
                    )
                  }
                  return (
                  <DropdownMenuSub>
                    <DropdownMenuSubTrigger className="data-[disabled]:pointer-events-none data-[disabled]:opacity-50">
                      <Folder size={14} className="text-muted" /> {i18nT('pages.chatSidebar.new_chat_in_folder')}
                      <ChevronRight size={13} className="ml-auto text-muted" />
                    </DropdownMenuSubTrigger>
                    {/* Intentional tighter cap composed via min() with the
                        primitive's available-height var: 300px keeps the folder
                        list submenu compact while preserving the viewport
                        never-clip floor (a bare max-h would override the
                        primitive, since cn()'s tailwind-merge dedupes max-h-*).
                        overflow is left to the primitive. */}
                    <DropdownMenuSubContent className="max-h-[min(300px,var(--radix-dropdown-menu-content-available-height))]">
                      {folderRows}
                    </DropdownMenuSubContent>
                  </DropdownMenuSub>
                  )
                })()}
                {/* "New chat on crew" — the same shape as "New chat in folder"
                 *  above (dynamic rows behind one submenu, listed inline at phone
                 *  width where a Radix flyout has nowhere to open), because it
                 *  answers the same kind of question. The row is absent, not
                 *  disabled, when no crew holds a live tunnel: a disabled row
                 *  would advertise a capability the install may never have. It
                 *  sits AFTER the folder rows so the local ways to create keep
                 *  their position.
                 *
                 *  Preview-gated on its OWN flag (`utils/previewFlags.ts`), not
                 *  the Crew Members page's: the landing is what is unfinished, since the
                 *  created session opens in that crew's pane and the local list
                 *  does not yet show live remote sessions. Toggle lives in
                 *  Settings > Remote Crew. */}
                {remoteCrewChatPreview && warmCrews.length > 0 && (() => {
                  // The picked row swaps its icon for a spinner and its label for
                  // "Starting chat on <crew>…": the create opens a session on the peer
                  // before the local one exists, so it takes seconds, and the menu
                  // stays open (onSelect preventDefault) the whole time, so the row
                  // is where the eye already is.
                  const crewRows = warmCrews.map(c => {
                    const pendingHere = createRemoteChatMutation.isPending && createRemoteChatMutation.variables === c.id
                    return (
                      <DropdownMenuItem key={c.id} data-testid={`new-chat-on-crew-${c.id}`}
                        // The picked row is the progress cue, so it is not disabled
                        // (a disabled row is drawn faded); the guard in onSelect is
                        // what refuses a second pick while the create runs.
                        disabled={createRemoteChatMutation.isPending && !pendingHere}
                        aria-busy={pendingHere || undefined}
                        onSelect={e => {
                          e.preventDefault()
                          if (createRemoteChatMutation.isPending) return
                          createRemoteChatMutation.mutate(c.id)
                        }}>
                        {pendingHere
                          ? <Loader2 size={14} className="text-info animate-spin" aria-hidden="true" data-testid={`new-chat-on-crew-spinner-${c.id}`} />
                          : <Server size={14} className="text-info" />}{' '}
                        {pendingHere ? i18nT('pages.chatSidebar.creating_on_crew', { name: c.name }) : c.name}
                      </DropdownMenuItem>
                    )
                  })
                  // Inline failure reason (version mismatch, tunnel down), shown
                  // through the shared ErrorNotice (website AGENTS.md forbids a
                  // hand-written text-danger div for a rejected mutation). Kept in
                  // the menu because the create leaves nothing behind on failure —
                  // closing would erase the only signal; `onSelect preventDefault`
                  // on the rows keeps a failed create from auto-closing over it.
                  // The sibling menu item is the keyboard-reachable hand-off in
                  // both the mobile inline list and the desktop submenu.
                  const errRow = remoteCrewError
                    ? (
                      <>
                        <div className="px-2 py-1.5">
                          <ErrorNotice
                            id={remoteCrewErrorId}
                            message={remoteCrewError}
                            variant="inline"
                            testId="new-chat-on-crew-error"
                          />
                        </div>
                        <ErrorNoticeMenuItem
                          Item={DropdownMenuItem}
                          message={remoteCrewError}
                          describedBy={remoteCrewErrorId}
                        />
                      </>
                    )
                    : null
                  if (isMobile) {
                    return (
                      <>
                        <DropdownMenuLabel className="text-[11px] uppercase tracking-[.04em] flex items-center gap-2">
                          <Server size={13} className="text-info" /> {i18nT('pages.chatSidebar.new_chat_on_crew')}
                        </DropdownMenuLabel>
                        <div className="max-h-[240px] overflow-y-auto">{crewRows}{errRow}</div>
                      </>
                    )
                  }
                  return (
                    <DropdownMenuSub>
                      <DropdownMenuSubTrigger data-testid="new-chat-on-crew" className="data-[disabled]:pointer-events-none data-[disabled]:opacity-50">
                        <Server size={14} className="text-info" /> {i18nT('pages.chatSidebar.new_chat_on_crew')}
                        <ChevronRight size={13} className="ml-auto text-muted" />
                      </DropdownMenuSubTrigger>
                      {/* Intentional tighter cap composed via min() with the
                          primitive's available-height var: 300px keeps the crew
                          list submenu compact while preserving the viewport
                          never-clip floor (a bare max-h would override the
                          primitive, since cn()'s tailwind-merge dedupes max-h-*).
                          overflow is left to the primitive. */}
                      <DropdownMenuSubContent className="max-h-[min(300px,var(--radix-dropdown-menu-content-available-height))]">
                        {crewRows}{errRow}
                      </DropdownMenuSubContent>
                    </DropdownMenuSub>
                  )
                })()}
                {/* Last, like every gated menu: the dimmed rows say something is
                    unavailable, this says why. */}
                <OfflineMenuReason testId="new-menu-offline-reason" connecting={gatewayConnecting} />
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
      </div>
      <SidebarIdentityRow />
    </>
  )
}
