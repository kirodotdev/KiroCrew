/** The favorites editor in a window over the Sessions sidebar, opened from the
 *  create menu's "New chat with favorite" flyout ("Manage favorites…", or
 *  "Add a favorite…" with the form already open). The same editor Settings ▸
 *  Chat ▸ Favorite sessions mounts, writing the same `dashboard.session_favorites`, so
 *  managing favorites never means leaving the chat to find a settings page. */
import { useQueryClient } from '@tanstack/react-query'
import Modal from '../../components/Modal'
import { api } from '../../api/client'
import { useSessionFavorites, type SessionFavorite } from '../../lib/sessionFavorites'
import { SessionFavoritesEditor } from '../settings/ChatPanelSessionFavoritesEditor'
import { i18nT } from '../../i18n/t'

/** What the window opens on: the list, or the list with a new favorite's form open. */
export type SessionFavoritesDialogMode = 'manage' | 'add'

export function SessionFavoritesDialog({ mode, onClose }: { mode: SessionFavoritesDialogMode; onClose: () => void }) {
  const queryClient = useQueryClient()
  const { favorites, loaded } = useSessionFavorites()
  const save = async (next: SessionFavorite[]) => {
    await api.updateDashboardConfig({ session_favorites: next })
    // The menu, Settings and this window all read the one shared query.
    queryClient.setQueryData(['dashboardConfig'], (prev: Record<string, unknown> | undefined) => ({ ...(prev ?? {}), session_favorites: next }))
    void queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] })
  }
  const label = i18nT('pages.settings.chatPanel.session_favorites')
  return (
    <Modal open onClose={onClose} title={label} maxWidth={520}>
      <div data-testid="session-favorites-dialog">
        <SessionFavoritesEditor
          label={label}
          hint={i18nT('pages.settings.chatPanel.session_favorites_hint')}
          favorites={favorites}
          onSave={save}
          disabled={!loaded}
          startAdding={mode === 'add'}
          framed={false}
        />
      </div>
    </Modal>
  )
}
