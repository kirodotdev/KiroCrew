/**
 * Settings > Display: how a Bot's avatar shows what it is doing.
 *
 * Moving dot (the default, and what every existing user keeps) is today's
 * accent ring with one dot circling it while the Bot is on watch. Colored dot
 * is one still dot on the face's corner whose colour names the state
 * (`CrewStatusDot`), for a reader who finds the motion uncomfortable. Either
 * way prefers-reduced-motion still stops the orbit. Per browser, live on every
 * avatar the moment it flips (`useCrewStatusDot`).
 */
import { SettingsButtonGroup, SettingsCard, SettingsSection } from '../../components/settings'
import { useCrewStatusDot } from '../../hooks/useCrewStatusDot'
import { i18nT } from '../../i18n/t'

export function CrewIndicatorSetting() {
  const [statusDot, setStatusDot] = useCrewStatusDot()
  return (
    <SettingsSection title={i18nT('pages.settings.displayPanel.bot_indicator_section')}>
      <SettingsCard>
        <SettingsButtonGroup
          label={i18nT('pages.settings.displayPanel.bot_indicator')}
          hint={i18nT('pages.settings.displayPanel.bot_indicator_desc')}
          value={statusDot ? 'dot' : 'orbit'}
          options={[
            { value: 'orbit', label: i18nT('pages.settings.displayPanel.bot_indicator_orbit') },
            { value: 'dot', label: i18nT('pages.settings.displayPanel.bot_indicator_dot') },
          ]}
          onChange={v => setStatusDot(v === 'dot')}
        />
      </SettingsCard>
    </SettingsSection>
  )
}
