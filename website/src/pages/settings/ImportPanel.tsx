import { ArrowRight } from 'lucide-react'
import { SettingsCard, SettingsSection } from '../../components/settings'
import { Btn } from '../../components/ui'
import InfoTip from '../../components/InfoTip'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import PortabilityTab from '../overview/PortabilityTab'

import { i18nT } from '../../i18n/t'
export function ImportPanel() {
  const held = useOwnerOnlyAction('crew_backup.transfer')
  return (
    <>
      <SettingsSection title={i18nT('pages.settings.importPanel.agent_data')}>
        {/* The anchor wraps the card, not its one row: the card's box clips
            overflow, so a highlight ring drawn round the row would not show. */}
        <div data-setting-label={i18nT('pages.settings.importPanel.import_from_another_agent')}>
        <SettingsCard>
          <div className="flex items-center gap-1.5 py-1.5">
            <Btn
              type="button"
              className="shrink-0 whitespace-nowrap"
              onClick={() => window.dispatchEvent(new Event('mc-start-import'))}
            >
              {i18nT('pages.settings.importPanel.import_from_another_agent')}
              <ArrowRight className="lucide-inline" />
            </Btn>
            <InfoTip text={i18nT('pages.settings.importPanel.review_supported_sessions_memories_workspaces_mc')} />
          </div>
        </SettingsCard>
        </div>
      </SettingsSection>

      {/* Configuration backup — this tab is the one home for getting data in
          and out. */}
      <SettingsSection title={i18nT('pages.settings.importPanel.back_up_restore_configuration')}>
        <div data-setting-label={i18nT('pages.settings.importPanel.back_up_restore_configuration')}>
          <PortabilityTab held={held} />
        </div>
      </SettingsSection>
    </>
  )
}
