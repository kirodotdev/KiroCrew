/**
 * Settings > Display > Sidebar: "Keep the roster open on the Bots page".
 *
 * Kept per browser, like the Discover switch beside it, because it changes only
 * how this browser lays out one page. Off (the default), opening a bot's chat
 * folds the roster, and "Show the full roster" pins it back for that tab only.
 * On, the Bots page pins it at every visit (`useMembersPageLayout`). The
 * switcher's "Always keep it open" turns it on from the Bots page as well.
 */
import { useTranslation } from 'react-i18next'
import { SettingsToggle } from '../../components/settings'
import { usePersistedBool } from '../../hooks/usePersistedBool'
import { ROSTER_KEEP_OPEN_KEY } from '../members/rosterKeepOpen'

export function KeepBotsRosterOpenSetting() {
  const { t } = useTranslation()
  const [keepOpen, setKeepOpen] = usePersistedBool(ROSTER_KEEP_OPEN_KEY, false)
  return (
    <SettingsToggle
      /* no-config-key: browser-local preference */
      label={t('pages.settings.displayPanel.keep_bots_roster_open')}
      hint={t('pages.settings.displayPanel.keep_bots_roster_open_hint')}
      checked={keepOpen}
      onChange={setKeepOpen}
    />
  )
}
