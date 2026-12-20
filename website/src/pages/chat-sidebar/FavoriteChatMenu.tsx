/** "New chat with favorite": the create menu's flyout of saved favorites
 *  (`dashboard.session_favorites`). Same shape as "New chat in folder" — a
 *  submenu on desktop, an inline captioned list at phone width, where a Radix
 *  flyout has nowhere to open. Like "New chat in folder" with no folder, it is
 *  left out until a favorite is saved (Save as favorite, or Settings), so the
 *  menu stays as it was for anyone who never saves one; a failed read still
 *  shows it, with Retry. "Manage favorites…" opens Settings ▸ Chat ▸ Favorite
 *  sessions. */
import { useEffect, useId, useRef, type MouseEvent } from 'react'
import { ChevronRight, RotateCw, Settings2, Star } from 'lucide-react'
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubTrigger, DropdownMenuSubContent } from '../../components/ui/dropdown-menu'
import ErrorNotice, { ErrorNoticeMenuItem } from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { offlineMenuRow } from '../../utils/offline'
import { MORE_BELOW_MASK } from '../../components/ModelEffortDropdown'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { uiLocation } from '../../uiLocations/uiLocation'
import { isRelayedPane } from '../../lib/basePath'
import { favoriteClashes, favoriteRowLabel, favoriteRowLines, useSessionFavorites, type SessionFavorite } from '../../lib/sessionFavorites'

export function FavoriteChatMenu({ connected, gatewayConnecting, disabled, isMobile, onPick, onManage }: {
  connected: boolean
  /** The first socket is still opening: rows say so rather than "offline",
   *  as the other create rows do. */
  gatewayConnecting: boolean
  disabled: boolean
  isMobile: boolean
  /** `click` is the pointer click that chose the row, so the caller can read a
   *  tab-opening modifier from it; null for a keyboard pick. */
  onPick: (favorite: SessionFavorite, click: MouseEvent | null) => void
  /** Open Settings ▸ Chat ▸ Favorite sessions on its list. Absent where this
   *  window cannot open that page (an embedded or framed pane): no Manage row. */
  onManage?: () => void
}) {
  const { favorites: saved, loadFailure } = useSessionFavorites()
  // A relayed pane may not choose a chat's project (the create route skips it
  // there), so a favorite that starts in one is not offered: it could only be refused.
  const favorites = isRelayedPane() ? saved.filter(f => !f.project) : saved
  const loadErrorId = useId()
  const clashes = favoriteClashes(favorites)
  // Radix hands onSelect a plain Event, so the click's modifier keys are kept
  // from the item's onClick, which runs just before it. A keyboard pick
  // clicks with no modifiers, so it still opens in place.
  const lastClick = useRef<MouseEvent | null>(null)
  // Up to 20 rows overflow the list's box, and its scrollbar is hidden at
  // rest, so a bottom fade says more favorites sit below the fold. The fade is
  // on the rows' own box, never the bordered flyout, and Manage stays outside
  // it, always in view. Only one of the two layouts renders, so one measured
  // box serves both.
  const [attachList, listEdges, remeasureList] = useScrollEdgesY<HTMLDivElement>()
  const loadFailed = loadFailure != null
  useEffect(() => { remeasureList() }, [favorites.length, loadFailed, remeasureList])
  const moreBelow = listEdges.bottom ? ` ${MORE_BELOW_MASK}` : ''
  const rows = favorites.map((favorite, i) => {
    const label = favoriteRowLabel(favorite, clashes)
    const { title, detail } = favoriteRowLines(favorite, undefined, clashes)
    return (
      <DropdownMenuItem
        // Position, not content: two favorites may read the same.
        key={i}
        className="items-start"
        data-testid={`new-chat-with-favorite-${i}`}
        disabled={disabled}
        onClick={e => { lastClick.current = e }}
        {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), label, () => {
          const click = lastClick.current
          lastClick.current = null
          onPick(favorite, click)
        }, gatewayConnecting)}
      >
        <Star size={14} className="text-muted mt-0.5 shrink-0" />
        {/* Wrapped, not truncated: in a 300px flyout a cut-off line can make two
            favorites look the same. */}
        <span className="flex flex-col min-w-0 break-words">
          <span>{title}</span>
          {detail && <span className="text-[11px] text-muted">{detail}</span>}
        </span>
      </DropdownMenuItem>
    )
  })
  // The page it opens saves the list, so offline the row says why it cannot open.
  const manage = onManage && (
    <DropdownMenuItem
      data-testid="manage-session-favorites"
      {...offlineMenuRow(connected, i18nT('utils.offline.change_session_favorites'), i18nT('pages.chatSidebar.manage_favorites'), onManage, gatewayConnecting)}
      {...uiLocation('sessions.create-menu.manage-favorites')}
    >
      <Settings2 size={14} className="text-muted" /> {i18nT('pages.chatSidebar.manage_favorites')}
    </DropdownMenuItem>
  )
  // Retry keeps the menu open so the refreshed favorites appear in place.
  const loadMessage = i18nT('pages.settings.chatPanel.failed_to_load_dashboard_config')
  const failed = loadFailure ? (
    <>
      <ErrorNotice id={loadErrorId} variant="inline" className="px-3 py-1.5" testId="new-chat-with-favorite-load-error" message={loadMessage} />
      <DropdownMenuItem
        data-testid="retry-session-favorites"
        disabled={loadFailure.retrying}
        aria-describedby={loadErrorId}
        onSelect={e => { e.preventDefault(); loadFailure.retry() }}
      >
        <RotateCw size={14} className="text-muted" /> {i18nT('pages.settings.chatPanel.retry')}
      </DropdownMenuItem>
      {/* The notice is the generic translation, so the hand-off carries the
          read's own report (endpoint, status, code) rather than that text. */}
      <ErrorNoticeMenuItem Item={DropdownMenuItem} message={loadMessage} describedBy={loadErrorId} report={loadFailure.report} />
    </>
  ) : null
  const empty = favorites.length === 0
  if (empty && !loadFailure) return null
  const footer = (
    <>
      {failed}
      {!empty && manage}
    </>
  )
  const list = rows.length > 0 && <><div ref={attachList} data-testid="new-chat-with-favorite-list" className={`max-h-[240px] overflow-y-auto${moreBelow}`}>{rows}</div><DropdownMenuSeparator /></>
  if (isMobile) {
    return (
      <>
        <DropdownMenuSeparator />
        <DropdownMenuLabel data-testid="new-chat-with-favorite-caption">
          {i18nT('pages.chatSidebar.new_chat_with_favorite')}
        </DropdownMenuLabel>
        {list}
        {footer}
        <DropdownMenuSeparator />
      </>
    )
  }
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger data-testid="new-chat-with-favorite" {...uiLocation('sessions.create-menu.favorites')}>
        <Star size={14} className="text-muted" /> {i18nT('pages.chatSidebar.new_chat_with_favorite')}
        <ChevronRight size={13} className="ml-auto text-muted" />
      </DropdownMenuSubTrigger>
      {/* Same bounded height as the folder flyout, composed with the
          primitive's available-height var so it never clips the viewport. */}
      <DropdownMenuSubContent className="max-h-[min(300px,var(--radix-dropdown-menu-content-available-height))] max-w-[300px]">
        {list}
        {footer}
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  )
}
