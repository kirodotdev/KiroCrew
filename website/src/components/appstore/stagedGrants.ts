/**
 * What an app's approved-grants set holds back, as the App Store detail page shows it.
 *
 * An update that widens a declared grant waits for the owner's approval on the
 * app's page: each family's entries outside the approved set are "staged". Pure,
 * and never imports the page.
 */
import { connectionCallSelectable } from './connectionCallGrant'
import type {
  ComposerActionGrantRow,
  LinkOpenGrantRow,
  LinkPreviewGrantRow,
  MessageActionGrantRow,
  SelectionActionGrantRow,
  StagedGrantRows,
} from './types'
import { knownDesktopCapabilities } from './desktopCapabilities'
import { knownBrowserVerbs } from './browserVerbs'

/**
 * The `pods` grant family's entries (`pods_grant.GRANT_ENTRIES`): the pinned pod's reads
 * and sign-in link, and the pod CLI's start, restart and delete where pods are detached
 * processes. A declaration declares both; an approval sends both back.
 */
export const PODS_GRANT_ENTRIES = ['pinnedCheckouts', 'detachedLifecycle'] as const

/** An unattended tool approved for the work an App gives its own Bots: this, then the
 * tool. The gateway derives it from an unattended entry of an App that declares
 * `permissions.members` (`apps/crew_api_grant.py` `OWN_BOTS_ENTRY_PREFIX`); no manifest
 * writes it, so one can wait with no new version of the App. */
export const OWN_BOTS_PREFIX = 'turns.unattended.bots:'

/** What the reads below take from an app: the detail page's view and a `GET /api/apps` row both carry it. */
type StagedGrantSource = StagedGrantRows
  & {
    approvedGrants?: { api?: string[]; events?: string[]; bots?: string[] }
    linkPreviewGrant?: LinkPreviewGrantRow
    messageActionGrant?: MessageActionGrantRow
    linkOpenGrant?: LinkOpenGrantRow
    composerActionGrant?: ComposerActionGrantRow
    selectionActionGrant?: SelectionActionGrantRow
  }
  & { manifest?: { permissions?: { api?: string[]; events?: string[]; bots?: string[] } } }

/** The declared Bot scopes outside the approved set (`approvedGrants.bots` is omitted while empty). */
export function stagedBotScopes(app: StagedGrantSource | null | undefined): string[] {
  if (!app?.approvedGrants) return []
  const approved = app.approvedGrants.bots || []
  return (app.manifest?.permissions?.bots || []).filter(s => !approved.includes(s))
}

/**
 * Whether the detail page shows its approval banner (the approve button, or the
 * turn-it-on notice while disabled).
 */
export function hasApprovalBanner(app: StagedGrantSource): boolean {
  return stagedGrantsOf(app).hasStagedGrants || stagedBotScopes(app).length > 0
}

/**
 * Whether the Library tile, the sidebar row and the Updates list mark *app*: the
 * banner's test, and also while its Crew API approval cannot be read, when the
 * page says so instead of offering an approval.
 */
export function hasPermissionsWaiting(app: StagedGrantSource): boolean {
  return hasApprovalBanner(app) || app.crewApiGrant?.unknown === true
}

/** Whether the owner approved anything for *app*, in any grant row (`*Grant`) it carries. An app
 *  with no stored set (`approvedGrants` absent) runs with all it declared at install. */
export function hasAnyApproval(app: StagedGrantSource): boolean {
  const some = (value: unknown) => value === true || (Array.isArray(value) && value.length > 0)
  if (!app.approvedGrants || Object.values(app.approvedGrants).some(some)) return true
  return Object.entries(app).some(([key, grant]) => key.endsWith('Grant') && !!grant && typeof grant === 'object'
    // The link and message families name what is approved by its own field, never `approved`.
    && ['approved', 'hosts', 'textPatterns', 'fullUrl', 'actions'].some(field => some((grant as Record<string, unknown>)[field])))
}

export function stagedGrantsOf(app: StagedGrantSource | null) {
  // Declared api/events entries outside the approved set (`approvedGrants`) are
  // held back: the app runs without them until the owner approves them here.
  const stagedApi = app?.approvedGrants
    ? (app.manifest?.permissions?.api || []).filter(p => !(app.approvedGrants?.api || []).includes(p))
    : []
  const stagedEvents = app?.approvedGrants
    ? (app.manifest?.permissions?.events || []).filter(e => !(app.approvedGrants?.events || []).includes(e))
    : []
  // Link-preview hosts and text patterns an update widened wait the same way.
  const stagedLinkHosts = app?.linkPreviewGrant?.stagedHosts || []
  const stagedLinkPatterns = app?.linkPreviewGrant?.stagedTextPatterns || []
  const stagedFullUrl = app?.linkPreviewGrant?.stagedFullUrl === true
  // Message-action reach an update widened (the user role, markdown, a new action).
  const stagedMessageActions = app?.messageActionGrant?.staged || []
  const declaredMessageActions = (app?.manifest as { contributes?: { messageActions?: unknown } } | undefined)?.contributes?.messageActions
  // So do link-open hosts and whole URLs for opened links.
  const stagedOpenHosts = app?.linkOpenGrant?.stagedHosts || []
  const stagedOpenFullUrl = app?.linkOpenGrant?.stagedFullUrl === true
  // A composer button an update added waits the same way.
  const stagedComposerActions = app?.composerActionGrant?.staged || []
  // Selection actions an update added or changed (a new source, more text, a new effect).
  const stagedSelection = app?.selectionActionGrant?.staged || []
  const declaredSelectionActions = (app?.manifest as { contributes?: { selectionActions?: unknown } } | undefined)?.contributes?.selectionActions
  // An update that added `permissions.workerAutoApprove` waits the same way.
  const stagedWorkerAutoApprove = app?.workerAutoApproveGrant?.staged === true
  // So does one that added `permissions.members` (Bots of the app's own).
  const stagedMembers = app?.membersGrant?.staged === true
  // And one that added `permissions.unattended` (its own agents' unattended tasks).
  const stagedUnattended = app?.unattendedGrant?.staged === true
  // And one that added `permissions.slack` (its own messages in configured channels).
  const stagedSlack = app?.slackGrant?.staged === true
  // And one that added `permissions.pods` (a pinned pod's API, its sign-in link and, where
  // pods are detached processes, start, restart and delete), or an approval from before
  // the lifecycle entry (`PODS_GRANT_ENTRIES`) that holds only the first entry.
  const stagedPods = app?.podsGrant?.staged === true
  // And one that added `permissions.pullRequests` (reads of a pull request and its checks).
  const stagedPullRequests = app?.pullRequestsGrant?.staged === true
  // And one that added `permissions.hosts` (its own remote hosts, inside the owner's limits).
  const stagedHosts = app?.hostsGrant?.staged === true
  // And one that added `permissions.webhookConnections` (webhook tokens for its own Bots and chats).
  const stagedWebhookConnections = app?.webhookConnectionsGrant?.staged === true
  const stagedUserSessionReach = app?.userSessionReachGrant?.staged || []
  const stagedDesktopCapabilities = knownDesktopCapabilities(app?.desktopCapabilitiesGrant?.staged)
  // Framed sites (`ui.frameSources`) an update or an edit added wait the same way.
  const stagedFrameSources = app?.frameSourcesGrant?.staged || []
  // Pages the app's own agent may browse unasked: an install never approves them.
  const stagedBrowserSites = app?.browserSitesGrant?.staged || []
  // Kiro operations an install did not show, or an update added.
  const stagedKiroOperations = app?.kiroOperationsGrant?.staged || []
  // Connection tools (`<connection>/<tool>`): an install never approves them either. Only
  // a tool whose Connection's sign-in Crew holds can be approved; the card links the rest
  // to Connect.
  const stagedConnectionCalls = (app?.connectionCallsGrant?.staged || []).filter(e => connectionCallSelectable(app?.connectionCallsGrant, e))
  // Harness guarantees the app's runs may require: an install approves none of them either.
  const stagedHarnessRequirements = app?.harnessRequirementsGrant?.staged || []
  // gh commands an install did not approve, or an update added.
  const stagedGithubCli = app?.githubCliGrant?.staged || []
  const stagedCrewApi = app?.crewApiGrant?.staged || []
  // AWS CLI operations an update added, or that a set stored before the key holds back.
  const stagedAwsCli = app?.awsCliGrant?.staged || []
  // Workflows an install did not approve, or an update added.
  const stagedWorkflows = app?.workflowsGrant?.staged || []
  // KAS modes and settings keys an update added.
  const stagedKasSession = app?.kasSessionGrant?.staged || []
  // `permissions.hostData` entries an update added, or that a set stored before the key holds back.
  const stagedHostData = app?.hostDataGrant?.staged || []
  const stagedBrowserRecipes = app?.browserRecipesGrant?.staged || []
  // `permissions.browser` verbs: an install never approves them either.
  const stagedBrowser = knownBrowserVerbs(app?.browserGrant?.staged)
  // Agent tools an install or update holds back; the ones the owner turned off are not here.
  const stagedAgentTools = app?.agentToolsGrant?.staged || []
  // Owner actions an install did not approve, or an update added or changed.
  const stagedOwnerActions = app?.ownerActionsGrant?.staged || []
  const stagedCount = stagedApi.length + stagedEvents.length + stagedLinkHosts.length + stagedLinkPatterns.length + stagedMessageActions.length + stagedOpenHosts.length + stagedComposerActions.length + stagedSelection.length + stagedUserSessionReach.length + stagedDesktopCapabilities.length + stagedFrameSources.length + stagedBrowserSites.length + stagedKiroOperations.length + stagedConnectionCalls.length + stagedHarnessRequirements.length + stagedGithubCli.length + stagedCrewApi.length + stagedAwsCli.length + stagedWorkflows.length + stagedKasSession.length + stagedHostData.length + stagedBrowserRecipes.length + stagedBrowser.length + stagedAgentTools.length + stagedOwnerActions.length
  const stagedFlag = stagedFullUrl || stagedOpenFullUrl || stagedWorkerAutoApprove || stagedMembers || stagedUnattended || stagedSlack || stagedPods || stagedPullRequests || stagedHosts || stagedWebhookConnections
  const hasStagedGrants = stagedCount > 0 || stagedFlag
  // Only Kiro operations wait, and none was ever approved: this is the first approval
  // (an install approves none), not an update asking for more.
  const firstKiroApproval = stagedKiroOperations.length > 0 && !(app?.kiroOperationsGrant?.approved || []).length
    && stagedKiroOperations.length === stagedCount && !stagedFlag
  // The same for the families an install leaves to the owner (the gateway's
  // `_OWNER_APPROVED_FAMILIES`; a `browserRecipeWatch` recipe is approved in its own box,
  // not in this banner): while only they wait and none of the entries they declare is
  // approved, the page asks for them as first-time permissions. That is every fresh install,
  // and an update that adds such a family while none is approved. An install approves the
  // agent tools its card listed, so approved tools, and ones the owner turned off since,
  // count only while another tool waits.
  const stagedBots = stagedBotScopes(app)
  const ownerStaged = stagedBots.length + stagedBrowserSites.length + stagedKiroOperations.length + stagedConnectionCalls.length + stagedHarnessRequirements.length + stagedBrowserRecipes.length + stagedBrowser.length + stagedAgentTools.length
  // The gateway's own entries for the Bots' part are no request of the App's version either,
  // so beside those families they change the button, never who is said to ask.
  const ownBotsStaged = stagedCrewApi.filter(s => s.startsWith(OWN_BOTS_PREFIX)).length
  // Only Connection tools wait. The owner approves some of them and leaves the rest, so a
  // tool that waits here is not news from an update: the page asks for it in the same words
  // as the first time, whatever was approved before.
  const onlyConnectionCalls = stagedConnectionCalls.length > 0 && stagedConnectionCalls.length === stagedCount + stagedBots.length && !stagedFlag
  const firstFamilies = ownerStaged > 0 && ownerStaged === stagedCount - ownBotsStaged + stagedBots.length && !stagedFlag
    && ![app?.approvedGrants?.bots, app?.browserSitesGrant?.approved, app?.kiroOperationsGrant?.approved, app?.connectionCallsGrant?.approved, app?.harnessRequirementsGrant?.approved, app?.browserRecipesGrant?.approved, app?.browserGrant?.approved,
      ...(stagedAgentTools.length ? [app?.agentToolsGrant?.approved, app?.agentToolsGrant?.revoked] : [])].some(a => (a || []).length > 0)
  const firstApproval = onlyConnectionCalls || firstFamilies && !ownBotsStaged
  const firstBesideOwnBots = firstFamilies && ownBotsStaged > 0
  // Only the gateway's own entries wait: the App's version need not have asked for anything.
  const onlyOwnBots = ownBotsStaged > 0 && ownBotsStaged === stagedCount && !stagedBots.length && !stagedFlag
  return {
    onlyOwnBots, firstBesideOwnBots, stagedApi, stagedEvents, stagedLinkHosts, stagedLinkPatterns, stagedFullUrl,
    stagedMessageActions, declaredMessageActions, stagedOpenHosts, stagedOpenFullUrl,
    stagedComposerActions, stagedSelection, declaredSelectionActions, stagedWorkerAutoApprove, stagedMembers, stagedUnattended, stagedSlack, stagedPods, stagedPullRequests, stagedHosts, stagedWebhookConnections,
    stagedUserSessionReach, stagedDesktopCapabilities, stagedFrameSources, stagedBrowserSites, stagedKiroOperations, stagedConnectionCalls, stagedHarnessRequirements, stagedGithubCli, stagedCrewApi, stagedAwsCli, stagedWorkflows, stagedKasSession, stagedHostData, stagedBrowserRecipes, stagedBrowser, stagedAgentTools, stagedOwnerActions, hasStagedGrants, firstKiroApproval, firstApproval, onlyConnectionCalls,
  }
}
