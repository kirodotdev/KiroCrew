import { SETTINGS_REGISTRY } from '../../components/commandPalette/settingsRegistry.gen'
import { resolveLegacyHighlightId } from '../../hooks/useSettingHighlight'

/**
 * Where an address of a Settings page that moved now lands.
 *
 * Overview was split up: its status went to About, and its Usage and WakaTime
 * drill-ins to the Usage tab. Import / Export joined General. Display's
 * Theme and Zoom & Font pages became Display > Appearance, its View page split
 * into General (language, top bar, command bar, desktop window), Display >
 * Sidebar (which pages the sidebar lists) and Chat > Transcript (chat or CLI),
 * and its Sidebar colors page moved to Chat > Sessions. A row that left
 * Developer > Feature previews keeps its old links working the same way.
 *
 * Bookmarks, tips, docs and the desktop shell still carry these addresses, so
 * each is forwarded instead of opening the first tab. A `?highlight=` of a row
 * that changed tab takes the row's new id (`resolveLegacyHighlightId`, which
 * owns every renamed id) and lands on the page that row is on now. Null for an
 * address that did not move.
 */
export interface SettingsMove {
  path: string
  /** The drill-in to open on the new page, when the old one named one. */
  view?: string
  /** The row's current id, when the old link highlighted a row that moved. */
  highlight?: string
}

const GENERAL = '/settings/general'
const FEATURE_PREVIEWS_SUB = 'feature-previews'
const DISPLAY_MOVES = new Map([
  ['theme', '/settings/display/appearance'],
  ['zoom', '/settings/display/appearance'],
  ['sidebar', '/settings/chat/sessions'],
  ['view', GENERAL],
])

/** The page a moved row is on now, from its current registry entry. */
function movedRow(highlight: string | null, retiredPage: boolean): SettingsMove | null {
  if (!highlight) return null
  const id = resolveLegacyHighlightId(highlight)
  // Current pages handle their own highlights. Only a retired page needs a
  // new destination for an unchanged id (including a stable config key).
  if (!retiredPage && id === highlight) return null
  const entry = id.startsWith('key:')
    ? SETTINGS_REGISTRY.find(e => e.configKey === id.slice(4))
    : SETTINGS_REGISTRY.find(e => e.id === id)
  if (!entry) return null
  const sub = entry.params?.sub
  return { path: sub ? `/settings/${entry.tab}/${sub}` : `/settings/${entry.tab}`, highlight: id }
}

export function legacySettingsMove(
  tab: string | undefined,
  sub: string | undefined,
  view: string | null,
  highlight: string | null = null,
): SettingsMove | null {
  const usageView = view === 'usage' || view === 'wakatime'
  if (tab === 'overview') {
    if (usageView) return { path: '/settings/usage', view }
    return { path: '/settings/about' }
  }
  // Overview was the first tab, so its drill-ins also wrote `?view=` onto a
  // bare `/settings`.
  if (tab === undefined && usageView) return { path: '/settings/usage', view }
  if (tab === 'imports') return { path: GENERAL }
  // A row that left Feature previews (Auto background went to Chat > Advanced
  // when background jobs graduated) is forwarded to where it is drawn now.
  if (tab === 'developer' && sub === FEATURE_PREVIEWS_SUB) {
    const moved = movedRow(highlight, true)
    return moved && moved.path !== `/settings/developer/${FEATURE_PREVIEWS_SUB}` ? moved : null
  }
  if (tab !== undefined && tab !== 'display') return null
  const fallback = tab === 'display' && sub ? DISPLAY_MOVES.get(sub) : undefined
  return movedRow(highlight, fallback !== undefined) ?? (fallback ? { path: fallback } : null)
}
