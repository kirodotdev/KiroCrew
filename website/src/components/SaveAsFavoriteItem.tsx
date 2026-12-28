/** "Save as favorite" in a session's menu: opens Settings ▸ Chat ▸ Favorite sessions
 *  with the favorites form prefilled from this session's agent, model, effort
 *  and memory mode. Nothing is saved until the person presses Save there. */
import type { ComponentType, ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { Star } from 'lucide-react'
import { i18nT } from '../i18n/t'
import { isRelayedPane } from '../lib/basePath'
import { isFramedOrEmbeddedPath } from '../lib/framedWindow'
import { FAVORITE_FROM_PARAM, SESSION_FAVORITES_SETTINGS_PATH } from '../lib/sessionFavoritesWire'

type MenuItem = ComponentType<{ onSelect?: (event: Event) => void; children?: ReactNode }>

/** Rendered only inside a router: the menu also mounts in hosts without one.
 *  Left out of an embedded or framed pane, whose router sends the full
 *  dashboard's Settings page back into the pane's own view. */
export default function SaveAsFavoriteItem({ Item, slotKey }: { Item: MenuItem; slotKey: string }) {
  const navigate = useNavigate()
  const { pathname } = useLocation()
  if (isRelayedPane() || isFramedOrEmbeddedPath(pathname)) return null
  return (
    <Item
      onSelect={() => { navigate(`${SESSION_FAVORITES_SETTINGS_PATH}&${FAVORITE_FROM_PARAM}=${encodeURIComponent(slotKey)}`) }}
    >
      <Star size={13} className="shrink-0 text-muted" /> {i18nT('components.sessionActionsMenu.save_as_favorite')}
    </Item>
  )
}
