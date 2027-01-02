/**
 * What each manifest `permissions` family lets the app do in your Crew, in plain
 * lines: one sentence for most families; one line per Crew API scope, saved-data
 * entry and desktop capability, as the trust prompt lists them; one line per thing
 * your chats may do to its sessions; the chats a chat launch opens. A family the
 * trust prompt, the update prompt or the app page already explains reads that
 * sentence, so one grant is explained the same way everywhere; the others have
 * their own sentence here. A family whose entries are names (API paths, event
 * types, tools, commands, workflows, AWS operations) also lists them as written
 * (`permissionEntries`), as does an entry this build has no sentence for. The app
 * card's grant rows (`cards/AppToolsBody`) read both. `null` for a family nothing
 * here explains; the caller then shows its manifest name.
 */
import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { appHostCost } from '../../utils/appHostCost'
import { chatLaunchLine, chatLaunchScopeLine, knownChatLaunch } from './chatLaunch'
import { crewApiInstallEntries, crewApiScopeLine, makesOwnBots, runsToolsUnasked } from './crewApiScopes'
import { DESKTOP_CAPABILITIES, desktopCapabilityLine, knownDesktopCapabilities } from './desktopCapabilities'
import { HOST_DATA_ENTRIES, hostDataLine, knownHostData } from './hostData'

function entries(value: unknown): string[] {
  if (Array.isArray(value)) return value.filter((v): v is string => typeof v === 'string')
  return typeof value === 'string' && value ? [value] : []
}

/** A list family's entries: a list, or a card row's ", "-joined text of one
 *  (`change_card_app_plans._grant_text`). */
function listed(value: unknown): string[] {
  if (typeof value === 'string') return value.split(', ').filter(Boolean)
  return entries(value)
}

/** What your chats may do to the app's sessions, one line per verb it lists; the
 *  host ignores any other entry, so it gets no line. */
function sessionReachLines(value: unknown): string[] {
  const verbs = new Set(listed(value))
  return [
    ...(verbs.has('read') ? [i18nT('pages.appDetailPage.user_session_reach_read')] : []),
    ...(verbs.has('send') ? [i18nT('pages.appDetailPage.user_session_reach_send')] : []),
  ]
}

/** A chat launch grant's declaration: the card's JSON text of it
 *  (`change_card_app_plans._grant_text`), or the object itself. */
function chatLaunchOf(value: unknown) {
  if (typeof value !== 'string') return knownChatLaunch(value)
  try { return knownChatLaunch(JSON.parse(value)) } catch { return undefined }
}

function memoryDescription(value: unknown): string {
  switch (String(value)) {
    case 'app-scoped': return i18nT('components.appstore.permissionDescriptions.memory_app_scoped')
    case 'shared': return i18nT('components.appstore.permissionDescriptions.memory_shared')
  }
  return i18nT('components.appstore.permissionDescriptions.memory_other')
}

/**
 * The lines for *family*. *appName* fills the trust prompt's webhook sentence, which
 * names the source a security policy controls the app under. *members*: the app also
 * asks for Bots of its own, so an install approves each tool its Crew API turns run
 * unasked for those Bots' work too, and the Crew API lines say so.
 */
export function permissionLines(family: string, value: unknown, appName: string, { members = false } = {}): string[] | null {
  if (family === 'crewApi') {
    const scopes = crewApiInstallEntries(listed(value), members)
    const unasked = runsToolsUnasked(scopes)
    const ownBots = makesOwnBots(scopes)
    return scopes.map(scope => crewApiScopeLine(scope, unasked, ownBots))
  }
  if (family === 'reachableByUserSessions') return sessionReachLines(value)
  const each = entryLines(family, value)
  if (each && each.length > 0) return each
  const line = permissionDescription(family, value, appName)
  return line === null ? null : [line]
}

/** One line per entry the trust prompt words one by one, in its order; `null` for a
 *  family it words as a whole, and none for an entry it has no sentence for. */
function entryLines(family: string, value: unknown): string[] | null {
  switch (family) {
    case 'hostData': return knownHostData(listed(value)).map(hostDataLine)
    case 'desktopCapabilities': return knownDesktopCapabilities(listed(value)).map(desktopCapabilityLine)
    case 'chatLaunch': {
      const launch = chatLaunchOf(value)
      return launch ? [chatLaunchLine(launch, 'trust'), chatLaunchScopeLine(launch)] : []
    }
  }
  return null
}

/**
 * The entries of *family* a row lists as written under its lines: the names the
 * family's sentence points at ("the paths it lists"), which the press approves one
 * by one, and any entry this build has no sentence for. None for a family whose
 * lines already say every entry.
 */
export function permissionEntries(family: string, value: unknown): string[] {
  const names = [...new Set(listed(value).map(entry => entry.trim()).filter(Boolean))]
  switch (family) {
    case 'api':
    case 'events':
    case 'mcpTools':
    case 'githubCli':
    case 'workflows':
      return names
    case 'awsCli': return names.map(op => `aws ${op}`)
    case 'hostData': return names.filter(entry => !(HOST_DATA_ENTRIES as readonly string[]).includes(entry))
    case 'desktopCapabilities': return names.filter(entry => !(DESKTOP_CAPABILITIES as readonly string[]).includes(entry))
  }
  return []
}

function permissionDescription(family: string, value: unknown, appName: string): string | null {
  switch (family) {
    case 'api': return i18nT('components.appstore.permissionDescriptions.api')
    case 'events': return i18nT('components.appstore.permissionDescriptions.events')
    case 'mcpTools':
      return entries(value).length > 0
        ? i18nT('components.appstore.permissionDescriptions.mcp_tools')
        : i18nT('components.appstore.updateAsk.mcp_tools_all')
    case 'storage': return i18nT('components.appstore.permissionDescriptions.storage')
    case 'cron': return i18nT('components.appstore.permissionDescriptions.cron')
    case 'memory': return memoryDescription(value)
    case 'network': return i18nT('components.appstore.permissionDescriptions.network')
    case 'sessionApproval': return i18nT('components.appstore.trustAppModal.session_approval_desc')
    case 'memberThreads': return i18nT('components.appstore.permissionDescriptions.member_threads')
    case 'spawn': return i18nT('components.appstore.updateAsk.spawn')
    case 'harnessRequirements': return i18nT('pages.appDetailPage.grants_reconsent_harness_requirements')
    case 'jobs': return i18nT('components.appstore.updateAsk.jobs')
    case 'bots': return i18nT('components.appstore.permissionDescriptions.bots')
    case 'proposeCrewmate': return i18nT('components.appstore.updateAsk.propose_crewmate')
    case 'agentTurns': return i18nT('components.appstore.updateAsk.agent_turns')
    case 'chatSlots': return i18nT('components.appstore.trustAppModal.chat_slots_desc')
    case 'sandboxedChildren': return i18nT('components.appstore.trustAppModal.sandboxed_children_desc')
    case 'githubCli': return i18nT('components.appstore.permissionDescriptions.github_cli')
    case 'workflows': return i18nT('components.appstore.permissionDescriptions.workflows')
    case 'hiddenSessions': return i18nT('components.appstore.trustAppModal.hidden_sessions_desc')
    case 'chatLaunch': return i18nT('components.appstore.permissionDescriptions.chat_launch')
    case 'workerAutoApprove': return i18nT('components.appstore.trustAppModal.worker_auto_approve_desc')
    case 'desktopCapabilities': return i18nT('components.appstore.permissionDescriptions.desktop_capabilities')
    case 'browserSites': return i18nT('components.appstore.permissionDescriptions.browser_sites')
    case 'browserReadOnly': return i18nT('components.appstore.permissionDescriptions.browser_read_only')
    case 'browserRecipes': return i18nT('components.appstore.permissionDescriptions.browser_recipes')
    case 'kiroOperations': return i18nT('components.appstore.permissionDescriptions.kiro_operations')
    case 'connectionCalls': return i18nT('components.appstore.permissionDescriptions.connection_calls')
    case 'browser': return i18nT('components.appstore.permissionDescriptions.browser')
    case 'webhookSource': return i18nT('components.appstore.trustAppModal.webhook_source_desc', { source: appName })
    case 'mcpInventory': return i18nT('components.appstore.trustAppModal.mcp_inventory_desc')
    case 'awsCli': return i18nT('components.appstore.trustAppModal.aws_cli_desc')
    case 'members': return i18nT('components.appstore.trustAppModal.members_desc')
    case 'unattended': return i18nT('components.appstore.trustAppModal.unattended_desc')
    case 'slack': return i18nT('components.appstore.trustAppModal.slack_desc')
    case 'pods': return i18nT('components.appstore.trustAppModal.pods_desc')
    case 'pullRequests': return i18nT('components.appstore.trustAppModal.pull_requests_desc')
    case 'hosts': return i18nT('components.appstore.trustAppModal.hosts_desc', appHostCost())
    case 'webhookConnections': return i18nT('components.appstore.trustAppModal.webhook_connections_desc')
    case 'hostData': return i18nT('components.appstore.permissionDescriptions.host_data')
    case 'exposeToApps': return i18nT('components.appstore.updateAsk.expose_to_apps', { apps: fmtList(entries(value)) })
  }
  return null
}
