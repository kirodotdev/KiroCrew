/**
 * The one title of each manifest `permissions` family: what it lets the app do, in
 * everyday words, never its manifest name. Every place that titles a grant reads it
 * here: an app card's grant rows (`cards/AppToolsBody`), the app's page
 * (`pages/AppDetailContent`), the trust prompt (`TrustAppModal`) and an update's new
 * permissions (`AddedPermissions`). `null` for a family with no title; the caller then
 * shows its sentence (`permissionDescriptions`), or its manifest name.
 */
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { memoryAccessLabel } from './memoryAccessLabel'

/** The entries of a list value; a card's value is already joined into one text. */
function entries(value: unknown): string[] {
  if (Array.isArray(value)) return value.filter((v): v is string => typeof v === 'string')
  return typeof value === 'string' && value ? [value] : []
}

export function permissionTitle(family: string, value: unknown): string | null {
  switch (family) {
    case 'api': return i18nT('components.appstore.permissionTitles.api')
    case 'events': return i18nT('components.appstore.permissionTitles.events')
    case 'chatLaunch': return i18nT('components.appstore.trustAppModal.chat_launch_heading')
    case 'chatSlots': return i18nT('components.appstore.trustAppModal.chat_slots_heading')
    case 'hiddenSessions': return i18nT('components.appstore.trustAppModal.hidden_sessions_heading')
    case 'sandboxedChildren': return i18nT('components.appstore.trustAppModal.sandboxed_children_heading')
    case 'webhookSource': return i18nT('components.appstore.trustAppModal.webhook_source_heading')
    case 'mcpInventory': return i18nT('components.appstore.trustAppModal.mcp_inventory_heading')
    case 'mcpTools':
      return entries(value).length > 0
        ? i18nT('components.appstore.permissionTitles.mcp_tools')
        : i18nT('components.appstore.updateAsk.mcp_tools_all')
    case 'spawn': return i18nT('components.appstore.updateAsk.spawn')
    case 'jobs': return i18nT('components.appstore.updateAsk.jobs')
    case 'agentTurns': return i18nT('components.appstore.updateAsk.agent_turns')
    case 'proposeCrewmate': return i18nT('components.appstore.updateAsk.propose_crewmate')
    case 'exposeToApps': return i18nT('components.appstore.updateAsk.expose_to_apps', { apps: fmtList(entries(value)) })
    case 'storage': return i18nT('pages.appDetailPage.storage_yes')
    case 'cron': return i18nT('pages.appDetailPage.cron_yes')
    case 'network': return i18nT('pages.appDetailPage.network_yes')
    case 'memory': return memoryAccessLabel(String(value))
  }
  return null
}
