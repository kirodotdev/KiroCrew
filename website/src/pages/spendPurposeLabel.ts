/** The Spend tab's Purpose names in words, shared with the chat's spend section. */
import { i18nT } from '../i18n/t'

/**
 * The Purpose rows are the backend's fixed names, so each gets a translated
 * label; a name this build does not know renders as itself.
 */
export function purposeLabel(name: string): string {
  switch (name) {
    case 'turn':
      return i18nT('pages.telemetryPanel.purpose_turn')
    case 'helper':
      return i18nT('pages.telemetryPanel.purpose_helper')
    case 'helper_title':
      return i18nT('pages.telemetryPanel.purpose_helper_title')
    case 'helper_summary':
      return i18nT('pages.telemetryPanel.purpose_helper_summary')
    case 'helper_memory':
      return i18nT('pages.telemetryPanel.purpose_helper_memory')
    case 'automation':
      return i18nT('pages.telemetryPanel.purpose_automation')
    case 'unknown':
      return i18nT('pages.telemetryPanel.purpose_unknown')
    default:
      return name
  }
}
