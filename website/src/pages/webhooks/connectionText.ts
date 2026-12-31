import { apiErrorCode } from '../../api/apiError'
import type { WebhookTarget } from '../../api/client'
import { i18nT } from '../../i18n/t'

/** The name people see for the place a connection sends to. A Bot's `label` is its config
 *  name, which can be a derived id. */
export function targetName(target: WebhookTarget): string {
  return (target.kind === 'bot' && target.display_name) || target.label || target.id
}

/** Why an action on a connection failed, or null: the reasons a person can act on in the
 *  reader's language, any other as the gateway gave it. */
export function connectionErrorText(error: unknown): string | null {
  if (!error) return null
  switch (apiErrorCode(error)) {
    case 'chat_unavailable': return i18nT('pages.settings.webhooksPanel.error_chat_gone')
    case 'bot_unavailable': return i18nT('pages.settings.webhooksPanel.error_bot_gone')
    case 'agent_unavailable': return i18nT('pages.settings.webhooksPanel.error_agent_gone')
    case 'expired': return i18nT('pages.settings.webhooksPanel.error_expired')
    case 'credential_not_found': return i18nT('pages.settings.webhooksPanel.error_removed')
    default: return error instanceof Error ? error.message : String(error)
  }
}
