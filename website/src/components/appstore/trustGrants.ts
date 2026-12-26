import type { TrustAppTarget } from './TrustAppModal'
import { knownChatLaunch } from './chatLaunch'
import { declaredAgentTools } from './agentTools'
import { declaredOwnerActions } from './ownerActions'

// The install retry sends back the entries `trustGrants` put on the card.
export { agentToolEntries } from './agentTools'

/** The manifest `permissions` fields the trust prompt discloses. */
export interface DisclosedPermissions {
  api?: string[]
  sessionApproval?: boolean
  memberThreads?: boolean
  workerAutoApprove?: boolean
  chatSlots?: boolean
  hiddenSessions?: boolean
  chatLaunch?: unknown
  reachableByUserSessions?: string[]
  desktopCapabilities?: string[]
  browser?: string[]
  kiroOperations?: string[]
  harnessRequirements?: string[]
  browserRecipes?: unknown[]
  webhookSource?: boolean
  mcpInventory?: boolean
  sandboxedChildren?: boolean
  githubCli?: string[]
  crewApi?: string[]
  awsCli?: string[]
  workflows?: string[]
  members?: boolean
  unattended?: boolean
  slack?: boolean
  pods?: boolean
  pullRequests?: boolean
  hosts?: boolean
  webhookConnections?: boolean
  hostData?: string[]
}

type TrustGrants = Pick<
  TrustAppTarget,
  'sessionApproval' | 'memberThreads' | 'workerAutoApprove' | 'chatSlots' | 'hiddenSessions' | 'chatLaunch' | 'reachableByUserSessions' | 'desktopCapabilities' | 'browser' | 'kiroOperations' | 'harnessRequirements' | 'browserRecipes' | 'api' | 'webhookSource' | 'mcpInventory' | 'sandboxedChildren' | 'agentTools' | 'ownerActions' | 'githubCli' | 'crewApi' | 'awsCli' | 'workflows' | 'members' | 'unattended' | 'slack' | 'pods' | 'pullRequests' | 'hosts' | 'webhookConnections' | 'hostData'
>

/**
 * The declared grants a trust prompt shows, read off an app's manifest
 * `permissions`. Every caller that opens the prompt reads them here, so a grant
 * the prompt learns to show reaches every entry point at once. A flag counts
 * only as the literal `true`, as the gateway reads it. `agentTools` is the
 * manifest's top-level block of that name, not a `permissions` field, and
 * `ownerActions` the rows the gateway disclosed for that block.
 */
export function trustGrants(permissions: DisclosedPermissions | undefined, agentTools?: unknown, ownerActions?: unknown): TrustGrants {
  const tools = declaredAgentTools(agentTools)
  const actions = declaredOwnerActions(ownerActions)
  return {
    sessionApproval: permissions?.sessionApproval === true,
    memberThreads: permissions?.memberThreads === true,
    workerAutoApprove: permissions?.workerAutoApprove === true,
    chatSlots: permissions?.chatSlots === true,
    hiddenSessions: permissions?.hiddenSessions === true,
    chatLaunch: knownChatLaunch(permissions?.chatLaunch),
    reachableByUserSessions: permissions?.reachableByUserSessions,
    desktopCapabilities: permissions?.desktopCapabilities,
    browser: permissions?.browser,
    kiroOperations: permissions?.kiroOperations,
    harnessRequirements: permissions?.harnessRequirements,
    browserRecipes: permissions?.browserRecipes,
    api: permissions?.api,
    webhookSource: permissions?.webhookSource === true,
    mcpInventory: permissions?.mcpInventory === true,
    sandboxedChildren: permissions?.sandboxedChildren === true,
    members: permissions?.members === true,
    unattended: permissions?.unattended === true,
    slack: permissions?.slack === true,
    pods: permissions?.pods === true,
    pullRequests: permissions?.pullRequests === true,
    hosts: permissions?.hosts === true,
    webhookConnections: permissions?.webhookConnections === true,
    ...(tools.length ? { agentTools: tools } : {}),
    ...(actions.length ? { ownerActions: actions } : {}),
    githubCli: permissions?.githubCli,
    crewApi: permissions?.crewApi,
    awsCli: permissions?.awsCli,
    workflows: permissions?.workflows,
    hostData: permissions?.hostData,
  }
}
