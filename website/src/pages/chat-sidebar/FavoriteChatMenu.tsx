/** "New chat with favorite": the create menu's flyout of saved favorites
 *  (`dashboard.session_favorites`). Same shape as "New chat in folder" — a
 *  submenu on desktop, an inline captioned list at phone width, where a Radix
 *  flyout has nowhere to open. Always shown, so the feature can be found: with
 *  no favorite saved its one row is "Add a favorite…", and both that row and
 *  "Manage favorites…" open the favorites window over the sidebar. */
import { ChevronRight, Plus, Settings2, Star } from 'lucide-react'
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubTrigger, DropdownMenuSubContent } from '../../components/ui/dropdown-menu'
import { i18nT } from '../../i18n/t'
import { offlineMenuRow } from '../../utils/offline'
import { uiLocation } from '../../uiLocations/uiLocation'
import { favoriteHarnessMismatch, favoriteRowLabel, favoriteSummary, useSessionFavorites, type SessionFavorite } from '../../lib/sessionFavorites'

export function FavoriteChatMenu({ connected, disabled, isMobile, onPick, onManage, onAdd }: {
  connected: boolean
  disabled: boolean
  isMobile: boolean
  onPick: (favorite: SessionFavorite) => void
  /** Open the favorites window on its list. */
  onManage: () => void
  /** Open the favorites window with a new favorite's form showing. */
  onAdd: () => void
}) {
  const { favorites, activeHarness } = useSessionFavorites()
  const rows = favorites.map((favorite, i) => {
    const label = favoriteRowLabel(favorite)
    // A label of its own hides what the favorite starts, so the summary rides
    // under it; a summary row already says it.
    const subline = favorite.label ? favoriteSummary(favorite) : ''
    const otherHarness = favoriteHarnessMismatch(favorite, activeHarness)
    return (
      <DropdownMenuItem
        // Position, not content: two favorites may read the same.
        key={i}
        className="items-start"
        data-testid={`new-chat-with-favorite-${i}`}
        disabled={disabled || otherHarness}
        {...offlineMenuRow(connected, i18nT('utils.offline.create_sessions'), label, () => { onPick(favorite) })}
      >
        <Star size={14} className="text-muted mt-0.5 shrink-0" />
        <span className="flex flex-col min-w-0">
          <span className="truncate">{label}</span>
          {subline && <span className="text-[11px] text-muted truncate">{subline}</span>}
          {otherHarness && (
            <span className="text-[11px] text-muted whitespace-normal" data-testid={`new-chat-with-favorite-${i}-harness`}>
              {i18nT('pages.chatSidebar.favorite_other_harness', { harness: favorite.backend })}
            </span>
          )}
        </span>
      </DropdownMenuItem>
    )
  })
  // One row, two forms: "Add a favorite…" (the form already open) while none
  // is saved, "Manage favorites…" once there is a list. The window saves the
  // list, so offline the row says why it cannot open.
  const empty = favorites.length === 0
  const manageLabel = empty ? i18nT('pages.chatSidebar.add_favorite') : i18nT('pages.chatSidebar.manage_favorites')
  const manage = (
    <DropdownMenuItem
      data-testid={empty ? 'add-session-favorite' : 'manage-session-favorites'}
      {...offlineMenuRow(connected, i18nT('utils.offline.change_session_favorites'), manageLabel, empty ? onAdd : onManage)}
      {...uiLocation('sessions.create-menu.manage-favorites')}
    >
      {empty ? <Plus size={14} className="text-muted" /> : <Settings2 size={14} className="text-muted" />} {empty ? i18nT('pages.chatSidebar.add_favorite') : i18nT('pages.chatSidebar.manage_favorites')}
    </DropdownMenuItem>
  )
  // The list and its divider only when there is a list: with none, "Add a
  // favorite…" is the whole flyout.
  const list = rows.length > 0 && <><div className="max-h-[240px] overflow-y-auto">{rows}</div><DropdownMenuSeparator /></>
  if (isMobile) {
    return (
      <>
        <DropdownMenuSeparator />
        <DropdownMenuLabel data-testid="new-chat-with-favorite-caption" className="text-[11px] uppercase tracking-[.04em]">
          {i18nT('pages.chatSidebar.new_chat_with_favorite')}
        </DropdownMenuLabel>
        {list}
        {manage}
        <DropdownMenuSeparator />
      </>
    )
  }
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger data-testid="new-chat-with-favorite" className="data-[disabled]:pointer-events-none data-[disabled]:opacity-50" {...uiLocation('sessions.create-menu.favorites')}>
        <Star size={14} className="text-muted" /> {i18nT('pages.chatSidebar.new_chat_with_favorite')}
        <ChevronRight size={13} className="ml-auto text-muted" />
      </DropdownMenuSubTrigger>
      {/* Same bounded height as the folder flyout, composed with the
          primitive's available-height var so it never clips the viewport. */}
      <DropdownMenuSubContent className="max-h-[min(300px,var(--radix-dropdown-menu-content-available-height))] max-w-[300px]">
        {rows}
        {rows.length > 0 && <DropdownMenuSeparator />}
        {manage}
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  )
}
