import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { Pencil, Circle, Pin, Locate, Link2, Hash, Check, MessagesSquare, Tag as TagIcon, X, Unlink, ExternalLink, Monitor, Undo2, RotateCw, PanelTop, Sparkles, Split, BellOff, Volume2, VolumeX, Eye, Download, ChevronRight } from 'lucide-react'
import type { ChatFolder } from '../types'
import FolderMoveSubmenu from './FolderMoveSubmenu'
import ErrorNotice, { ErrorNoticeMenuItem } from './ErrorNotice'
import { useFolderSortMode } from '../hooks/useFolderSortMode'
import SendToInstanceSubmenu from './SendToInstanceSubmenu'
import ExportSessionItem from './ExportSessionItem'
import ImportSessionItem from './ImportSessionItem'
import CrewBoardMenuItem from './CrewBoardMenuItem'
import SessionColorSwatches from './SessionColorSwatches'
import SessionMenuSubgroup from './SessionMenuSubgroup'
import { SessionTurnLimitSubmenu } from './SessionTurnLimitMenu'
import OfflineMenuReason from './OfflineMenuReason'
import LinkedSurfacesSection from './LinkedSurfacesSection'
import { DropdownMenuItem, DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubContent, DropdownMenuSubTrigger } from './ui/dropdown-menu'
import { ContextMenuItem, ContextMenuSeparator, ContextMenuSub, ContextMenuSubContent, ContextMenuSubTrigger } from './ui/context-menu'
import { muteFlagErrorKey } from '../store/dashboardSlice'
import { useAppSelector } from '../store'
import { selectSlotSubagentsActive } from '../store/chatSlice'
import { useConnected, useGatewayConnecting } from '../hooks/useConnected'
import { offlineMenuRow } from '../utils/offline'
import { useTagPopover } from '../hooks/useTagPopover'
import { useNewFolderMove } from '../hooks/useNewFolderMove'
import { api } from '../api/client'
import { useSessionActions } from '../hooks/useSessionActions'
import { useCopyAck } from './FilePathMenu'
import { useChatPopouts } from '../hooks/useChatPopouts'
import { SessionRefStageContext } from './sessionRefStage'

import { uiLocation } from '../uiLocations/uiLocation'
import SaveAsFavoriteItem from './SaveAsFavoriteItem'
import { useInRouterContext } from 'react-router-dom'
import { i18nT } from '../i18n/t'
import { isHostedDesktopWindow } from '../desktopWindow/desktopWindowTarget'
import { slotRowByKey } from '../store/slotIndex'
import { isMateManaged } from '../utils/mateFolders'
export interface SessionActionsMenuProps {
  /** Chooses the Radix primitive family; must match the enclosing menu. */
  variant: 'dropdown' | 'context'
  /**
   * The session this menu acts on. This is a *connected* component: every
   * store-derived fact (unread / pinned / folder / colour) and every generic
   * action (mark read/unread · pin · move · copy link · close) is keyed on this
   * slot and wired straight to the store internally. A surface therefore opts
   * into the full menu simply by rendering it with a `slotKey` — no wall of
   * handlers or data props to plumb.
   */
  slotKey: string
  /** Surface mode — forwarded to useSessionActions (scopes the copy-link URL). */
  mode?: string
  // ── The "absolutely necessary" bubble props: surface-specific UI-state or
  //    async ownership that genuinely can't (and shouldn't) be internalised. ──
  /** Header only: scrolls the sidebar to reveal this session. */
  onReveal?: () => void
  /** Rename entry point — differs per surface (sidebar inline row-edit vs header title editor). */
  onRename?: () => void
  /** Auto-title entry point for a surface whose title row cannot host the
   *  hover-revealed button (the phone's single top bar): the LLM rename lands
   *  here as a menu item so the capability keeps a touch-reachable home. */
  onAutoTitle?: () => void
  /**
   * Open this session as a tab on the calling surface. Present only where a tab
   * strip exists (the dashboard chat surface), which is why it is a bubble prop
   * and not internalised: there is no store-wide "tabs" the menu could reach.
   */
  onOpenInNewTab?: () => void
  /**
   * Fork this chat (labelled "Fork chat"). Passed by every sidebar row menu --
   * the phone's single menu, the desktop ⋯ menu and the right-click menu -- so
   * the action is where people look for it, not only on the hover glyph. The
   * chat header menu does not pass it.
   */
  onDuplicate?: () => void
  /**
   * Stage a reference to THIS session in the active chat's composer — the
   * discoverable form of the drag-a-session-into-the-composer gesture, matching
   * exactly what that drop stages (a link, resolved by the agent on demand).
   *
   * Passed only by the sidebar row's menu, where "this session" is a DIFFERENT
   * session than the open one. The header menu omits it: it acts on the active
   * session itself, which `sessionRefBlockReason` refuses as a self-reference.
   * Omitted (or undefined) means the row cannot stage one right now — no
   * composer to land in, or an incognito/temporary/self target — and the item
   * is not rendered, the same self-hiding other conditional rows use.
   */
  onReferenceInChat?: () => void
  /** A second, muted line under Close that says what the press reaches. It wraps,
   *  so on a phone, where this menu is the only close, nothing is cut off. */
  closeHint?: string
  /** Overrides the close item's label (default "Close session"). An adopted
   *  remote-crew row passes "Remove from this machine" here, because its ✕ removes
   *  only this machine's copy — the session stays live on its peer — and the
   *  default label would promise a durable close it never performs (#19958). */
  closeLabel?: string
  /** Render the close item in NEUTRAL colours instead of the destructive red.
   *  Default false (a real close is destructive and reads red). An adopted
   *  remote-crew row passes true: removing the local copy is NOT destructive —
   *  the session keeps running on its peer — so the red danger styling would
   *  signal an irreversible loss the action does not cause (#19958). */
  closeNeutral?: boolean
  /** Extra items rendered in the top "informational" group (header-only today:
   *  the MCP-servers submenu). Generic so the shared menu stays surface-agnostic. */
  infoSlots?: React.ReactNode[]
  /** One extra item rendered in the navigation group, directly after the pop-out rows
   *  (header-only today: Split down). It changes the window layout the way pop-out
   *  does, so it sits beside it, and no row above it moves. */
  layoutSlot?: React.ReactNode
  /** Called after a colour pick; lets a caller that controls its own menu close it (the header does). */
  onColorPicked?: () => void
  /**
   * Whether the chat sidebar -- and with it the banner that says a failed
   * folder-order read -- is on screen while this menu is open. The sidebar's
   * own row menus pass `true`; the chat header passes the drawer's state, which
   * is `false` on mobile with the drawer closed and on desktop with the sidebar
   * collapsed. When it is `false` and the read has failed, the **Move to
   * folder** row carries the plain subline the banner would have shown (what
   * is listed, and that the read retries on its own) -- the one place the
   * person can see it before acting on the folder list. Not a second banner:
   * one screen says a failure once, and here the banner is not on the screen.
   * Omitted means "not on screen", the direction that never hides the fact.
   */
  sidebarOnScreen?: boolean
  /**
   * Leave out the "Pop out to window" / "Focus popped-out window" rows. The
   * phone chat page's single top bar has its own window menu (the trailing ⋯)
   * carrying exactly those two, and the same row in two adjacent menus read
   * as two different actions. "Bring back to main" stays: it has no other home.
   */
  omitPopout?: boolean
}

/**
 * Drop falsy items within each group, then drop groups that became empty.
 * This is what makes separators auto-collapse: the caller renders a divider
 * only *between* surviving groups, so an absent section never leaves a stray
 * divider behind. Exported (and generic) so the visibility logic can be
 * unit-tested with plain values, dodging jsdom's Radix-submenu flakiness.
 */
export function collapseGroups<T>(groups: (T | false | null | undefined)[][]): T[][] {
  return groups
    .map(g => g.filter((n): n is T => Boolean(n)))
    .filter(g => g.length > 0)
}

/**
 * Whether a copy item still says its copy was refused. The notice stays on
 * screen through retries and past the copy-ack window, and clears only once a
 * copy succeeds: a retry that fails again re-sets the same `failed` status, so
 * clearing before each press would hide the second failure.
 */
function useFailedUntilCopied(status: 'idle' | 'copied' | 'failed'): boolean {
  const [failed, setFailed] = React.useState(false)
  React.useEffect(() => {
    if (status === 'failed') setFailed(true)
    else if (status === 'copied') setFailed(false)
  }, [status])
  return failed
}

/**
 * One session menu, shared by all four surfaces — the sidebar row's mobile
 * dropdown, desktop dropdown, and right-click context menu, plus the session
 * header dropdown. Renders the *item list only* (not the Root/Trigger/Content
 * shell) in one canonical order; each caller keeps its own trigger + Content
 * wrapper (they differ in alignment, width, and open-state control).
 *
 * It connects to the store itself (useSessionActions + selectors keyed on
 * `slotKey`) and renders the colour row inline, so callers bubble in only the
 * surface-specific residue (rename/reveal + the MCP node slot + the
 * colour-pick close hook). Connected surfaces are themselves a connected
 * sub-section (keyed on `slotKey`), so they render on every surface, not just
 * the header. The generic actions read their live state at call time, so the
 * labels never drift from what the handlers do.
 *
 * Canonical order, by what the person came to do (each group renders only if
 * it has surviving items, with dividers auto-collapsing between them):
 *   [informational]  MCP servers ▸  (header only)
 *   [organize]       Pin · Mark read/unread · Move to folder ▸ · Tags… · colour swatches
 *   [settings]       Title ▸ (rename, generate title; a lone Rename when the surface has no generate) · Mute ▸ (this session, sessions it opens) · Turn time limit ▸
 *   [open]           Reveal in sidebar (header only) · Open in tab · Fork · Crew board (conductors only) · Pop out · Split down (header only) · Reference in chat (sidebar rows only)
 *   [take out]       Copy ▸ (link, session ID) · Send a copy ▸ · Export and import ▸ (JSON, Markdown, import file) · Connected surfaces · Show PR and Issue chips (only while this session's chips are off)
 *   [runtime]        Reload session
 *   [close]          Close session
 */
export default function SessionActionsMenu({
  variant, slotKey, mode, onReveal, onRename, onAutoTitle, onOpenInNewTab, onDuplicate, onReferenceInChat, closeHint, closeLabel, closeNeutral = false, infoSlots, layoutSlot, onColorPicked, sidebarOnScreen = false, omitPopout = false,
}: SessionActionsMenuProps) {
  const Item = variant === 'context' ? ContextMenuItem : DropdownMenuItem
  const Separator = variant === 'context' ? ContextMenuSeparator : DropdownMenuSeparator
  const Sub = variant === 'context' ? ContextMenuSub : DropdownMenuSub
  const SubTrigger = variant === 'context' ? ContextMenuSubTrigger : DropdownMenuSubTrigger
  const SubContent = variant === 'context' ? ContextMenuSubContent : DropdownMenuSubContent

  // Generic, surface-agnostic actions — one definition, wired straight to the store.
  const { toggleRead, togglePin, toggleMutesOpened, toggleMuted, toggleSourceLinksOff, copyLink, move, reload, close } = useSessionActions(mode)
  // Popped-out window coordination (shared singleton — one channel for all menus).
  const { isPoppedOut, isSelfPopout, open: openPopout, focus: focusPopout, bringBack, returnSelfToMain } = useChatPopouts()
  // This menu also renders INSIDE a popout window (via the header). There the
  // map never contains the window's own slot (no channel self-delivery), so we
  // must key off isSelfPopout: offering "Pop out" would window.open into the
  // popout's own window name and reload it in place.
  const selfPopout = isSelfPopout(slotKey)
  const poppedOut = !selfPopout && isPoppedOut(slotKey)
  const { open: openTagPopover } = useTagPopover()
  const newFolderMove = useNewFolderMove()
  const canStageSessionRef = React.useContext(SessionRefStageContext)
  // "Save as favorite" navigates to Settings, which needs a router; a host
  // without one (an embedded pane) leaves the row out.
  const inRouter = useInRouterContext()

  // Store-derived per-slot state: the canonical live source, matching exactly
  // what the action handlers read at call time (so a label never drifts from
  // its behaviour). `unread` comes from dashboard.unreadSlots — the same source
  // toggleRead reads — and pin/folder/colour from the slot itself.
  const isUnread = useAppSelector(s => s.dashboard.unreadSlots.includes(slotKey))
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  const slot = useAppSelector(s => slotRowByKey(s.dashboard.slots, slotKey))
  const isPinned = !!slot?.pinned
  const isMutesOpened = !!slot?.mutes_opened
  const isMuted = !!slot?.muted
  // Same store-backed failure notice as the opened-sessions toggle below.
  const mutedError = useAppSelector(s => s.dashboard.slotMuteFlagError?.[muteFlagErrorKey('muted', slotKey)])
  const mutedErrorId = React.useId()
  // A persisted mute-toggle failure for THIS row (set after rollback by the
  // mutation's onError). Store-backed so the notice survives the kebab closing
  // and reopening -- the row's state and what the user clicked now disagree,
  // and this is the only place that disagreement is said.
  const mutesOpenedError = useAppSelector(s => s.dashboard.slotMuteFlagError?.[muteFlagErrorKey('mutes_opened', slotKey)])
  const mutesOpenedErrorId = React.useId()
  // The per-session chip switch, with the same store-backed failure notice.
  const isSourceLinksOff = !!slot?.source_links_off
  const sourceLinksOffError = useAppSelector(s => s.dashboard.slotMuteFlagError?.[muteFlagErrorKey('source_links_off', slotKey)])
  const sourceLinksOffErrorId = React.useId()
  // "Copy Kiro Crew session ID" acknowledges a successful copy in place through
  // the shared copy-ack hook (the same one the file-path menu's Copy path uses):
  // the item reads "Copied" with a check, then returns to its label. A stale
  // resolution from an earlier press is dropped by the hook's attempt guard.
  const { copyStatus: idCopyStatus, copyPath: copySessionId } = useCopyAck(slotKey)
  // A refused copy (both clipboard layers) is said through ErrorNotice plus its
  // menu hand-off, not only by the transient label (see useFailedUntilCopied).
  const copyIdFailed = useFailedUntilCopied(idCopyStatus)
  const copyIdErrorId = React.useId()
  const onCopySessionId = () => { void copySessionId() }
  const copyIdLabel = idCopyStatus === 'copied'
    ? i18nT('components.sessionActionsMenu.copy_session_id_copied')
    : i18nT('components.sessionActionsMenu.copy_session_id')
  // "Copy link" reports its result the same way, through the same hook and the
  // same failure rule: copyLink resolves whether the share URL reached the
  // clipboard, so a landed copy reads "Copied" and a refused one (a pane whose
  // embedder blocks clipboard access) is said instead of passing in silence.
  const { copyStatus: linkCopyStatus, copyPath: copyLinkWithAck } = useCopyAck(slotKey, () => copyLink(slotKey))
  const copyLinkFailed = useFailedUntilCopied(linkCopyStatus)
  const copyLinkErrorId = React.useId()
  const copyLinkLabel = linkCopyStatus === 'copied'
    ? i18nT('components.sessionActionsMenu.copy_link_copied')
    : i18nT('components.sessionActionsMenu.copy_link')
  // The in-menu form of a refused copy, shared by both copy items: a passive
  // notice plus a hand-off item the roving focus reaches, described by its id.
  const copyFailedNotice = (key: string, id: string, title: string, detail: string, testId: string) => (
    <React.Fragment key={key}>
      <div className="max-w-[300px] px-2 py-1.5">
        <ErrorNotice
          id={id}
          variant="inline"
          className="flex-wrap"
          title={title}
          message={detail}
          messagePlacement="below"
          testId={testId}
        />
      </div>
      <ErrorNoticeMenuItem
        Item={Item}
        message={detail}
        describedBy={id}
      />
      <Separator />
    </React.Fragment>
  )
  const isRunning = !!slot?.running
  // The move-to submenu lists chat folders in the order the sidebar draws them.
  // A failed read (no body to draw from) is said once per screen, by the
  // sidebar's banner over the tree -- so while that banner is on screen this
  // menu says nothing. When it is not (mobile with the drawer closed, desktop
  // with the sidebar collapsed), the fact would be invisible exactly where the
  // folder list is acted on, so the row carries the banner's plain subline.
  const { mode: folderSortMode, error: folderSortError } = useFolderSortMode()
  const folderOrderUnsaid = folderSortError !== null && !sidebarOnScreen
  const folderOrderErrorId = React.useId()
  // Reload is also refused while sub-agent children are attached (the reset
  // would tear down their shared runtime) — mirror that in the disable so a
  // slot whose turn ended but whose children still run doesn't offer a click
  // the backend will 409.
  const hasActiveSubagents = useAppSelector(s => selectSlotSubagentsActive(s, slotKey))
  const reloadBlocked = isRunning || hasActiveSubagents
  const currentFolderId = slot?.folder_id
  const colorIndex = slot?.color_index
  const colorHex = slot?.color_hex

  // Folders drive the Move submenu. A menu's Content only mounts while it's open
  // (Radix), so this keyed query effectively runs only while a menu is open and
  // dedupes against the sidebar's own ['chat-folders'] cache — no extra fetch.
  const { data: folders = [] } = useQuery<ChatFolder[]>({ queryKey: ['chat-folders'], queryFn: () => api.chatFolders() })
  const inMateFolder = isMateManaged(folders.find(f => f.id === currentFolderId), folders)
  const movableFolders = folders.filter(f => !isMateManaged(f, folders))

  const groups = collapseGroups<React.ReactNode>([
    // Informational (header only) — generic slots injected by the caller.
    infoSlots ?? [],
    // Organizing: where the row sits in the sidebar and how it is found.
    [
      <Item key="pin" {...offlineMenuRow(connected, i18nT('utils.offline.change_pin'), isPinned ? i18nT('components.sessionActionsMenu.unpin') : i18nT('components.sessionActionsMenu.pin'), () => togglePin(slotKey), connecting)} {...uiLocation('sessions.row-menu.pin')}>
        <Pin size={13} className="shrink-0 text-muted" /> {isPinned ? i18nT('components.sessionActionsMenu.unpin') : i18nT('components.sessionActionsMenu.pin')}
      </Item>,
      <Item key="read" onSelect={() => toggleRead(slotKey)}>
        <Circle size={13} className="shrink-0 text-muted" /> {isUnread ? i18nT('components.sessionActionsMenu.mark_as_read') : i18nT('components.sessionActionsMenu.mark_as_unread')}
      </Item>,
      // A chat inside a mate's folder stays there, and no chat moves into one.
      movableFolders.length > 0 && !inMateFolder && (
        <FolderMoveSubmenu
          key="move"
          variant={variant}
          folders={movableFolders}
          currentFolderId={currentFolderId}
          onPick={(folderId) => { if (!connected) return; move(slotKey, folderId) }}
          offlineVerb={i18nT('utils.offline.move_sessions')}
          label={i18nT('components.sessionActionsMenu.move_to_folder')}
          sortMode={folderSortMode}
          onNewFolder={newFolderMove ? () => newFolderMove.open(slotKey) : undefined}
          newFolderLabel={i18nT('components.sessionActionsMenu.new_folder')}
        />
      ),
      // Under the row whose list it describes, and only with folders to list,
      // and ONLY while the sidebar's banner is off screen -- on screen the banner
      // says it once and this menu stays quiet. The rule's in-menu form
      // (`errors-use-error-notice`): a PASSIVE notice carrying the server's own
      // words, an `id`, and the hand-off as a sibling menu item the roving focus
      // reaches (a button nested in an item is skipped), described by that id;
      // the plain line under the notice says what the list is showing and that
      // the read retries on its own.
      movableFolders.length > 0 && !inMateFolder && folderOrderUnsaid && (
        <React.Fragment key="folder-order-error">
          {/* Bounded width: the notice is the menu's widest child when the
              server string is long, and an unbounded inline-flex would stretch
              the whole menu past the viewport. Inside a bounded block the
              notice wraps onto lines (`flex-wrap`; the message span itself wraps
              through `min-w-0` + `overflow-wrap: anywhere`). */}
          <div className="max-w-[300px] px-2 py-1.5">
            <ErrorNotice
              id={folderOrderErrorId}
              variant="inline"
              className="flex-wrap"
              title={i18nT('pages.chatSidebar.folder_order_unavailable')}
              message={folderSortError}
              messagePlacement="below"
              testId="session-menu-folder-order-unavailable"
            />
            {/* The ONE line every notice of this failure carries (sidebar, pickers,
                card alike -- two phrasings for one failure read as two failures);
                without the sidebar pointer the job form and the Command Bar add,
                because the hand-off is the very next item. */}
            <p className="mt-0.5 text-[11px] text-muted italic whitespace-normal" data-testid="session-menu-folder-order-detail">
              {i18nT('pages.chatSidebar.folder_order_unavailable_detail')}
            </p>
          </div>
          <ErrorNoticeMenuItem
            Item={Item}
            message={folderSortError}
            describedBy={folderOrderErrorId}
          />
          {/* Closes the error block: without a rule here "Ask the agent" and the
              regular items below it read as one run, and the reader cannot tell
              where the failure's reach ends. The notice stays attached to the
              Move to folder row above it, whose list it explains. */}
          <Separator />
        </React.Fragment>
      ),
      <Item key="tags" onSelect={() => openTagPopover(slotKey)}>
        <TagIcon size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.tags')}
      </Item>,
      // Colour sits beside Tags: both are ways to tell sessions apart.
      <SessionColorSwatches key="color" slotKey={slotKey} colorIndex={colorIndex} colorHex={colorHex} onPicked={onColorPicked} />,
    ],
    // This session's own settings: its title, its sounds, its turn limit.
    [
      // Rename and the generated title both change the title, so with both
      // present they share one second-level menu. The guide's rename location
      // then sits on that menu's row: a guide points at it and the person
      // finds Rename one step in.
      onRename && onAutoTitle ? (
        <Sub key="title">
          <SubTrigger data-testid="session-menu-title" {...uiLocation('sessions.row-menu.rename')}>
            <Pencil size={13} className="shrink-0 text-muted" />
            <span className="flex-1">{i18nT('components.sessionActionsMenu.title_menu')}</span>
            <ChevronRight size={12} className="text-muted" />
          </SubTrigger>
          <SubContent className="min-w-[220px]">
            <Item key="rename" {...offlineMenuRow(connected, i18nT('utils.offline.rename_sessions'), i18nT('components.sessionActionsMenu.rename'), onRename, connecting)}>
              <Pencil size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.rename')}
            </Item>
            <Item key="auto-title" {...offlineMenuRow(connected, i18nT('utils.offline.rename_sessions'), i18nT('pages.chatPage.auto_title'), onAutoTitle, connecting)}>
              <Sparkles size={13} className="shrink-0 text-muted" /> {i18nT('pages.chatPage.auto_title')}
            </Item>
          </SubContent>
        </Sub>
      ) : onRename ? (
        // A surface with no generate entry keeps Rename as a plain row. The
        // guide's location is the sidebar's Title row above.
        <Item key="rename" {...offlineMenuRow(connected, i18nT('utils.offline.rename_sessions'), i18nT('components.sessionActionsMenu.rename'), onRename, connecting)}>
          <Pencil size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.rename')}
        </Item>
      ) : onAutoTitle && (
        <Item key="auto-title" {...offlineMenuRow(connected, i18nT('utils.offline.rename_sessions'), i18nT('pages.chatPage.auto_title'), onAutoTitle, connecting)}>
          <Sparkles size={13} className="shrink-0 text-muted" /> {i18nT('pages.chatPage.auto_title')}
        </Item>
      ),
      // The two mute toggles share one second-level menu: they are set rarely,
      // and two top-level rows for them made the menu too long to scan.
      <SessionMenuSubgroup key="notifications" variant={variant} icon={VolumeX} label={i18nT('components.sessionActionsMenu.mute_menu')} testId="session-menu-mute">{[
      // Per-row mute, keyed to THIS row's slotKey (not the active tab), so a
      // background session can be silenced while the user works elsewhere.
      <Item key="mute" {...offlineMenuRow(connected, i18nT('utils.offline.change_mute'), isMuted ? i18nT('components.sessionActionsMenu.unmute') : i18nT('components.sessionActionsMenu.mute'), () => toggleMuted(slotKey), connecting)}>
        {/* A speaker, not the bell: the bell belongs to "Mute sessions this one
         *  opens" just below, and the two must not read as one control. */}
        {isMuted
          ? <Volume2 size={13} className="shrink-0 text-muted" />
          : <VolumeX size={13} className="shrink-0 text-muted" />}
        {' '}{isMuted ? i18nT('components.sessionActionsMenu.unmute') : i18nT('components.sessionActionsMenu.mute')}
      </Item>,
      mutedError && (
        <React.Fragment key="mute-error">
          <div className="max-w-[300px] px-2 py-1.5">
            <ErrorNotice
              id={mutedErrorId}
              variant="inline"
              className="flex-wrap"
              title={isMuted
                // The row has rolled back, so its current state names the
                // action that failed: still muted means the unmute failed.
                ? i18nT('components.sessionActionsMenu.unmute_failed')
                : i18nT('components.sessionActionsMenu.mute_failed')}
              message={mutedError}
              messagePlacement="below"
              testId="session-menu-mute-error"
            />
          </div>
          <ErrorNoticeMenuItem
            Item={Item}
            message={mutedError}
            describedBy={mutedErrorId}
          />
          <Separator />
        </React.Fragment>
      ),
      <Item key="mute-opened" {...offlineMenuRow(connected, i18nT('utils.offline.change_mute'), isMutesOpened ? i18nT('components.sessionActionsMenu.unmute_sessions_it_opens') : i18nT('components.sessionActionsMenu.mute_sessions_it_opens'), () => toggleMutesOpened(slotKey), connecting)}>
        <BellOff size={13} className="shrink-0 text-muted" /> {isMutesOpened ? i18nT('components.sessionActionsMenu.unmute_sessions_it_opens') : i18nT('components.sessionActionsMenu.mute_sessions_it_opens')}
      </Item>,
      // The mute toggle has no server re-read; a failed PATCH leaves the row on
      // its prior value while the user clicked the other way. Say so through
      // ErrorNotice (the rule's in-menu form: a passive notice carrying the
      // server's words plus a hand-off item that re-runs the toggle), so the
      // failure is never swallowed into a silent no-op.
      mutesOpenedError && (
        <React.Fragment key="mute-opened-error">
          <div className="max-w-[300px] px-2 py-1.5">
            <ErrorNotice
              id={mutesOpenedErrorId}
              variant="inline"
              className="flex-wrap"
              title={i18nT('components.sessionActionsMenu.mute_sessions_it_opens_failed')}
              message={mutesOpenedError}
              messagePlacement="below"
              testId="session-menu-mute-opened-error"
            />
          </div>
          <ErrorNoticeMenuItem
            Item={Item}
            message={mutesOpenedError}
            describedBy={mutesOpenedErrorId}
          />
          <Separator />
        </React.Fragment>
      ),
      ]}</SessionMenuSubgroup>,
      // This session's own turn time limit: how long one of its turns may run
      // before it is stopped, instead of the global Settings value.
      <SessionTurnLimitSubmenu key="turn-limit" slotKey={slotKey} variant={variant} />,
      // Keeps this session's agent, model, effort and memory mode as a favorite.
      inRouter && <SaveAsFavoriteItem key="save-favorite" Item={Item} slotKey={slotKey} />,
    ],
    // Opening this session somewhere else
    [
      onReveal && (
        <Item key="reveal" onSelect={onReveal}>
          <Locate size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.reveal_in_sidebar')}
        </Item>
      ),
      // Open as a session TAB on the surface this menu was opened from — the
      // discoverable form of the middle-click/modifier-click gesture. Offered
      // only where a caller passes the handler, because only the dashboard
      // chat surface has a tab strip to open into; the popped-out window and
      // the embed shell would have nowhere to put it.
      onOpenInNewTab && (
        <Item key="open-in-tab" onSelect={onOpenInNewTab}>
          <PanelTop size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.open_in_new_tab')}
        </Item>
      ),
      onDuplicate && (
        <Item key="duplicate" {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), i18nT('pages.chatSidebar.duplicate'), onDuplicate, connecting)}>
          <Split size={13} className="shrink-0 text-muted" /> {i18nT('pages.chatSidebar.duplicate')}
        </Item>
      ),
      // This session's work-item board, when it conducts one. Sits with the
      // other "show me this session somewhere" entries because that is what it
      // is: the same session viewed as the items it dispatched. Self-hiding —
      // a session that owns no work ledger gets no entry, which is most of them.
      <CrewBoardMenuItem key="crew-board" slotKey={slotKey} Item={Item} />,
      // Pop out to a dedicated browser window — or, if already out, focus /
      // bring it back. Lets you keep typing to one session while looking at an
      // artifact or another view in the main window. Inside the popout window
      // itself, the only meaningful action is returning to the main dashboard.
      selfPopout ? (
        <Item key="bring-back-self" onSelect={returnSelfToMain}>
          <Undo2 size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.bring_back_to_main')}
        </Item>
      ) : omitPopout ? null : poppedOut ? (
        <Item key="focus-popout" onSelect={() => focusPopout(slotKey)}>
          <Monitor size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.focus_popped_out_window')}
        </Item>
      ) : isHostedDesktopWindow() ? null : (
        <Item key="popout" onSelect={() => openPopout(slotKey, slot?.title)}>
          <ExternalLink size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.pop_out_to_window')}
        </Item>
      ),
      poppedOut && (
        <Item key="bring-back" onSelect={() => bringBack(slotKey)}>
          <Undo2 size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.bring_back_to_main')}
        </Item>
      ),
      layoutSlot,
      // Stage a reference to this session in the open chat's composer — the
      // menu form of dragging the row into the composer. Self-hiding: the
      // caller passes the handler only when this session may be referenced
      // (not an incognito/temporary/self target), and SessionRefStageContext
      // says whether a composer exists to stage into.
      onReferenceInChat && canStageSessionRef && (
        <Item key="reference-in-chat" onSelect={onReferenceInChat}>
          <MessagesSquare size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.reference_in_chat')}
        </Item>
      ),
    ],
    // Taking this session out: copy, send, export, linked surfaces.
    [
      // Copy link and Copy session ID share one second-level menu.
      <SessionMenuSubgroup key="copy-group" variant={variant} icon={Link2} label={i18nT('components.sessionActionsMenu.copy')} testId="session-menu-copy">{[
      <Item
        key="copy"
        // Kept open on select, like the session-ID item below, so "Copied" or
        // the failure notice is seen where the press was made.
        onSelect={(e?: Event) => { e?.preventDefault?.(); void copyLinkWithAck() }}
      >
        {linkCopyStatus === 'copied'
          ? <Check size={13} className="shrink-0 text-ok" aria-hidden="true" />
          : <Link2 size={13} className="shrink-0 text-muted" />}
        {' '}
        <span aria-live="polite" data-testid="session-menu-copy-link-label">{copyLinkLabel}</span>
      </Item>,
      copyLinkFailed && copyFailedNotice(
        'copy-link-error',
        copyLinkErrorId,
        i18nT('components.sessionActionsMenu.copy_link_failed'),
        i18nT('components.sessionActionsMenu.copy_link_failed_detail'),
        'session-menu-copy-link-error',
      ),
      // The bare session ID (the `sid` hidden inside Copy link's URL), for
      // pasting into a prompt or an issue. Its own `#` glyph, not another Copy
      // glyph: the copy glyph already means Duplicate on this row and Copy text
      // in the message footer, so a third overload would read as either. The
      // label names the product: this is not the id `kiro-cli --resume-id` takes.
      <Item
        key="copy-id"
        // Keep the menu open on select so the acknowledgment is not taken off
        // screen the instant it is earned, and a failure notice renders in
        // place with its hand-off reachable; the label is announced politely.
        onSelect={(e?: Event) => { e?.preventDefault?.(); onCopySessionId() }}
      >
        {idCopyStatus === 'copied'
          ? <Check size={13} className="shrink-0 text-ok" aria-hidden="true" />
          : <Hash size={13} className="shrink-0 text-muted" />}
        {' '}
        <span aria-live="polite" data-testid="session-menu-copy-id-label">{copyIdLabel}</span>
      </Item>,
      // Both clipboard layers refused, so the key never reached the clipboard:
      // say so through ErrorNotice (the rule's in-menu form: a passive notice
      // plus a hand-off item the roving focus reaches).
      copyIdFailed && copyFailedNotice(
        'copy-id-error',
        copyIdErrorId,
        i18nT('components.sessionActionsMenu.copy_session_id_failed'),
        i18nT('components.sessionActionsMenu.copy_session_id_failed_detail'),
        'session-menu-copy-id-error',
      ),
      ]}</SessionMenuSubgroup>,
      // Copy this session to another Kiro Crew instance. Sits in nav/access
      // rather than the tab-modifier group above because it changes nothing
      // about this tab — the peer gets its own copy under its own key.
      // Self-hiding when no instances are configured.
      <SendToInstanceSubmenu
        key="send-instance"
        slotKey={slotKey}
        variant={variant}
        folderDefault={folders.find(f => f.id === currentFolderId)?.default_destination_crew}
      />,
      // The same act with the live hop removed: a tunnel needs both machines up
      // and reachable at once, a file does not. Adjacent to the submenu above
      // so the two read as one choice about where the copy goes.
      //
      // Two rows, one per format. The JSON row keeps its original position as
      // the established export: this change adds a format, it does not re-rank
      // the existing one, and the Markdown row sits directly below it and
      // directly above the Install row that reads the JSON file back.
      <SessionMenuSubgroup key="export-group" variant={variant} icon={Download} label={i18nT('components.sessionActionsMenu.export_and_import')} testId="session-menu-export">{[
      <ExportSessionItem
        key="export-file"
        slotKey={slotKey}
        Item={Item}
        memoryMode={slot?.memory_mode}
      />,
      <ExportSessionItem
        key="export-file-md"
        slotKey={slotKey}
        Item={Item}
        memoryMode={slot?.memory_mode}
        format="md"
      />,
      // The reverse direction, and the reason it is here rather than in a global
      // menu: the file this reads is the file the row above writes, and a user
      // looking for "how do I get that file back in" looks where it came out.
      // Acts on no session -- it creates one -- so it takes no slotKey.
      <ImportSessionItem key="install-file" Item={Item} />,
      ]}</SessionMenuSubgroup>,
      // Channel-neutral link state and actions — connected origins are read-only,
      // explicit mirrors can be reminded/stopped, and an otherwise-unlinked
      // dashboard session retains the existing Slack channel picker.
      <LinkedSurfacesSection key="links" slotKey={slotKey} variant={variant} />,
      // The menu no longer offers hiding PR and Issue chips. A session already
      // switched off keeps this one row, so its chips can still come back.
      isSourceLinksOff && (
        <Item key="source-links-off" {...offlineMenuRow(connected, i18nT('utils.offline.change_source_chips'), i18nT('components.sessionActionsMenu.show_source_chips'), () => toggleSourceLinksOff(slotKey), connecting)}>
          <Eye size={13} className="shrink-0 text-muted" />
          {' '}{i18nT('components.sessionActionsMenu.show_source_chips')}
        </Item>
      ),
      sourceLinksOffError && (
        <React.Fragment key="source-links-off-error">
          <div className="max-w-[300px] px-2 py-1.5">
            <ErrorNotice
              id={sourceLinksOffErrorId}
              variant="inline"
              className="flex-wrap"
              title={i18nT('components.sessionActionsMenu.show_source_chips_failed')}
              message={sourceLinksOffError}
              messagePlacement="below"
              testId="session-menu-source-links-off-error"
            />
          </div>
          <ErrorNoticeMenuItem
            Item={Item}
            message={sourceLinksOffError}
            describedBy={sourceLinksOffErrorId}
          />
        </React.Fragment>
      ),
    ],
    // Session runtime — relaunch the agent process in place so it picks up
    // MCP servers / agent-spec / env changes made after the session started.
    // Conversation preserved (resume via session/load). Disabled while a turn
    // runs OR sub-agent children are attached: the backend answers 409 for
    // both, so the disable makes the refusal visible instead of a dead click.
    // The reason renders INLINE when blocked — a disabled Radix item carries
    // data-[disabled]:pointer-events-none, so a hover `title` can never fire
    // there and the grey row would otherwise explain nothing.
    [
      <Item
        key="reload"
        disabled={reloadBlocked}
        title={i18nT('components.sessionActionsMenu.reload_session_tooltip')}
        {...offlineMenuRow(connected, i18nT('utils.offline.reload_sessions'), i18nT('components.sessionActionsMenu.reload_session'), () => reload(slotKey), connecting)}
      >
        <RotateCw size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.reload_session')}
        {reloadBlocked && (
          <span className="ml-auto text-[10px] text-muted">
            {isRunning
              ? i18nT('components.sessionActionsMenu.reload_blocked_running')
              : i18nT('components.sessionActionsMenu.reload_blocked_subagents')}
          </span>
        )}
      </Item>,
    ],
    // Close session — terminal, destructive (red). An adopted remote-crew row
    // passes closeNeutral: removing the local copy is reversible (the session
    // stays live on its peer), so it renders in the menu's neutral colour AND
    // with the Unlink glyph (not the ✕) — the glyph that reads "detach this
    // machine's copy", distinct from the destructive close ✕ every other row
    // shows, so the two actions never look like the same thing (#19958).
    [
      (() => {
        const CloseGlyph = closeNeutral ? Unlink : X
        const closeText = closeLabel ?? i18nT('components.sessionActionsMenu.close_session')
        return (
          <Item
            key="close"
            {...offlineMenuRow(connected, i18nT('utils.offline.close_sessions'), closeText, () => close(slotKey), connecting)}
            className={connected && !closeNeutral ? 'text-danger focus:text-danger' : undefined}
          >
            {closeHint ? (
              <>
                <CloseGlyph size={13} className="self-start mt-0.5 shrink-0" />
                <span className="flex min-w-0 flex-col">
                  <span>{closeText}</span>
                  <span className="max-w-[15rem] whitespace-normal text-[11px] leading-snug text-muted" data-testid="close-item-hint">{closeHint}</span>
                </span>
              </>
            ) : (
              <><CloseGlyph size={13} /> {closeText}</>
            )}
          </Item>
        )
      })(),
    ],
    // LAST on purpose: a gateway drop while the menu is open mounts this row, and
    // anywhere above the items it would shift them under a mid-aim pointer.
    !connected ? [<OfflineMenuReason key="offline-reason" connecting={connecting} />] : [],
  ])

  return (
    <>
      {groups.map((group, i) => (
        <React.Fragment key={i}>
          {i > 0 && <Separator />}
          {group}
        </React.Fragment>
      ))}
    </>
  )
}
