import { i18nT } from '../i18n/t'
import { useUpdateSwitchesShown } from '../utils/updateSwitches'
import { AppAutoDownloadSwitch, GatewayAutoUpdateSwitch } from '../pages/settings/AboutPanelUpdateSwitches'

/**
 * The update controls at the foot of the post-update "What's new" modal: the
 * same rows Settings → About draws, under the same rule
 * (`utils/updateSwitches`), so the two surfaces cannot offer different
 * switches for one window. Drawn without highlight anchors, so a Settings deep
 * link can only land on About's rows, and reading the saved gateway value
 * each time the modal opens. Only the rows: what an operator's update policy
 * means is said on Settings → About, where the update itself is offered.
 */
export default function WhatsNewAutoUpdateToggle({ onHandoff }: { onHandoff: () => void }) {
  const shown = useUpdateSwitchesShown()
  if (!shown.app && !shown.gateway) return null
  return (
    <div className="mt-4" data-testid="whats-new-update-switches">
      {shown.app && (
        <AppAutoDownloadSwitch anchor={false} onHandoff={onHandoff}
          unreadable={i18nT('pages.settings.aboutPanel.auto_download_unreadable')} />
      )}
      {shown.gateway && <GatewayAutoUpdateSwitch anchor={false} readOnMount onHandoff={onHandoff} />}
    </div>
  )
}
