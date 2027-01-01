/**
 * TrustAppModal — the consent gate for third-party app code execution.
 *
 * A third-party app is refused execution until the user grants it trust, so both
 * `POST /api/apps/{name}/enable` and the registry INSTALL path (which checks the
 * gate before cloning, so the refusal arrives before anything is on disk) answer
 * with `code: "app_execution_denied"`. Surfacing that raw backend string left the
 * user with no way forward; this modal turns the refusal into an informed
 * decision and, on confirm, grants trust for THIS APP ONLY and retries whichever
 * action was refused.
 *
 * The trust check keys off the machine-readable CODE, never the English
 * message: `isTrustDeniedError` reads the structured error body, so a reworded
 * backend message can never silently turn the consent flow back into a raw
 * error card. It reads the body STRUCTURALLY (duck-typed `body` / `code`
 * fields) rather than via `instanceof ApiError`, so it keeps working both for
 * the ApiError-shaped rejections that page tests stub in AND for a RESOLVED
 * install result — the SSE stream reports a refused install as a `done` payload
 * carrying the code, not as a rejection.
 */
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import StatusNotice from '../StatusNotice'
import { useQueryClient } from '@tanstack/react-query'
import { Bot, Cloud, Code2, Cpu, EyeOff, GitBranch, GitPullRequest, Globe, KeyRound, Loader2, MessagesSquare, Monitor, MousePointerClick, Plug, RotateCcw, Server, ShieldAlert, Terminal, Webhook, Workflow, Wrench } from 'lucide-react'
import { recipeLines } from './browserRecipes'
import { BrowserRecipeList } from './BrowserRecipeList'

import { connectionCallLabel } from './connectionCallLabel'
import { api } from '../../api/client'
import { queryClient } from '../../api/queryClient'
import { isNotFoundError } from '../../api/apiError'
import Modal from '../Modal'
import ErrorNotice from '../ErrorNotice'
import { Badge, Btn } from '../ui'
import SessionApprovalModes from './SessionApprovalModes'
import { chatLaunchLine, chatLaunchScopeLine, type ChatLaunchDeclaration } from './chatLaunch'
import AddedPermissions from './AddedPermissions'
import type { UpdateAsk } from './updateAsk'
import TrustAppDesktopBox from './TrustAppDesktopBox'
import TrustAppHostDataBox from './TrustAppHostDataBox'
import type { DesktopRequest } from './desktopRequest'
import { i18nT } from '../../i18n/t'
import { CrewApiScopeList, crewApiInstallEntries, reachesTickedBots } from './crewApiScopes'
import BotMemoryChoice, { asksBotMemory } from './BotMemoryChoice'
import type { AppBotMemory } from '../../api/client/apps'
import { findReport, isGatewayConnected, subscribeGatewayConnected } from '../../utils/errorReport'
import { safeHref } from '../../utils/safeHref'
import { appHostCost } from '../../utils/appHostCost'
import { sourceLabel, type RegistryApp } from './types'
import { desktopCapabilityLine, knownDesktopCapabilities } from './desktopCapabilities'
import type { DeclaredAgentTool } from './agentTools'
import { declaredOwnerActions, type DeclaredOwnerAction } from './ownerActions'
import { OwnerActionList } from './OwnerActionList'
import { browserVerbLine, knownBrowserVerbs } from './browserVerbs'
import { knownHarnessRequirements } from './harnessRequirements'
import { PODS_GRANT_ENTRIES } from './stagedGrants'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { PREVIEW_APP_BROWSER_SDK } from '../../utils/previewFlags'

/** Machine-readable code the enable and registry-install paths return when trust is missing. */
export const APP_EXECUTION_DENIED = 'app_execution_denied'
/** Machine-readable code returned when enable needs the detail disclosure. */
export const SESSION_APPROVAL_CONSENT_REQUIRED = 'session_approval_consent_required'
/**
 * Machine-readable code the registry install returns when the gateway is the
 * desktop app's bundled interpreter and the app's Python layout needs a build
 * step it cannot run. A PERMANENT condition for this gateway: retrying cannot
 * change it, which is why the consent modal keys its copy on this code rather
 * than on the sentence beside it.
 */
export const DESKTOP_BUILD_STEP_UNSUPPORTED = 'desktop_build_step_unsupported'
/**
 * Machine-readable code of a registry update refused because the app's grant
 * covers only the copy installed from a local folder. Granting through this
 * dialog's normal path would record that local grant again, so the refusal
 * carries the repository the update installs (`trustRepository`) and the update
 * route takes it back as consent to switch the grant (`switchesLocalSource`).
 */
export const APP_TRUST_LOCAL_ONLY = 'app_trust_local_only'

/**
 * The subset of an app row the consent modal needs: identity for the grant,
 * display name for the title, provenance (clone target + source label), and the
 * session approval grant so the user can see WHO and WHAT they are about to trust.
 */
export type TrustAppTarget = Pick<RegistryApp, 'name' | '_registry' | 'origin'> & {
  displayName?: string
  trustRepository?: string
  sessionApproval?: boolean
  /** The app declares `permissions.workerAutoApprove`: its own background sessions may auto-approve. */
  workerAutoApprove?: boolean
  /** The app declares `permissions.chatSlots`: it runs chat sessions of its own. */
  chatSlots?: boolean
  /** The app declares `permissions.hiddenSessions`: its own chats stay out of the session lists. */
  hiddenSessions?: boolean
  /** The app declares `permissions.chatLaunch`: the person's chats its page may open. */
  chatLaunch?: ChatLaunchDeclaration
  /** The `permissions.reachableByUserSessions` verbs: what your chats may do to the sessions it runs. */
  reachableByUserSessions?: string[]
  /** What the update adds at once. Listed here, so the yes to trust is the yes to it too. */
  adds?: UpdateAsk
  /** The windows and shortcuts its manifest `desktop` block asks the desktop shell for. */
  desktop?: DesktopRequest
  /** The `permissions.desktopCapabilities`: what its desktop windows may ask the desktop app for. */
  desktopCapabilities?: string[]
  /** The `permissions.browser` verbs: what it may do on its own slots' browser tabs. Install approves none. */
  browser?: string[]
  /** The `permissions.kiroOperations` names: the Kiro operations the gateway calls for it as you. */
  kiroOperations?: string[]
  /** The `permissions.connectionCalls` entries as `<connection>/<tool>`: the Connection tools the gateway calls for it with your sign-in. */
  connectionCalls?: string[]
  /** The `permissions.harnessRequirements` names: the guarantees its runs may require. Install approves none. */
  harnessRequirements?: string[]
  /** The `permissions.browserRecipes`: the fixed clicks Crew makes on its agent's browser tab. Install approves none. */
  browserRecipes?: unknown[]
  /** The tools its manifest `agentTools` block gives agents. Installing approves them. */
  agentTools?: DeclaredAgentTool[]
  /** The owner actions its manifest `ownerActions` block lets its tools ask you for. Installing approves them. */
  ownerActions?: DeclaredOwnerAction[]
  /** The app declares `permissions.webhookSource`: it takes inbound webhooks under its own name. */
  webhookSource?: boolean
  /** The app declares `permissions.mcpInventory`: it sees your MCP server and tool names and may probe one you turned on. */
  mcpInventory?: boolean
  /** The app declares `permissions.sandboxedChildren`: it runs long-lived sandboxed programs of its own. */
  sandboxedChildren?: boolean
  /** The `permissions.githubCli` commands: the `gh` commands the gateway runs for it with your gh login. */
  githubCli?: string[]
  /** The `permissions.crewApi` scopes: what its installed grant may call on the Crew API. */
  crewApi?: string[]
  /** The `permissions.awsCli` operations: the AWS commands it runs with the person's AWS profiles. */
  awsCli?: string[]
  /** The `permissions.workflows` ids: the workflows it ships and runs as itself. */
  workflows?: string[]
  /** The app declares `permissions.members`: it creates, runs and retires Bots of its own. */
  members?: boolean
  /** The app declares `permissions.unattended`: its own agents run tasks with nobody watching. */
  unattended?: boolean
  /** The app declares `permissions.slack`: its own messages in the Slack channels you set up. */
  slack?: boolean
  /** The app declares `permissions.pods`: a pod's API, and its sign-in link, for a checkout it names; on a Linux host without systemd also pod start, restart and delete. */
  pods?: boolean
  /** The app declares `permissions.pullRequests`: reads of a pull request and its checks under the owner's code site sign-in. */
  pullRequests?: boolean
  /** The app declares `permissions.hosts`: it launches and removes its own remote hosts, inside the owner's limits. */
  hosts?: boolean
  /** The app declares `permissions.webhookConnections`: it makes webhook tokens for its own Bots and chats. */
  webhookConnections?: boolean
  /** The `permissions.hostData` entries: the person's own records the gateway reads or edits for it. */
  hostData?: string[]
  /**
   * The manifest's `permissions.api` entries. The dialog lists the ones outside
   * the app's own namespace (`hostApiPaths`): the Kiro Crew endpoints it calls.
   */
  api?: string[]
  /**
   * True when the manifest widens `sessionApproval` to the owner's member
   * threads (`permissions.memberThreads`). Shown only inside the session
   * approval box: the scope grants nothing on its own.
   */
  memberThreads?: boolean
  /**
   * True when confirming re-runs the registry INSTALL rather than the enable.
   * An install lands the app switched off (enabling is its own step), so the
   * confirm button must not promise "and enable" on that path, and the outcome,
   * Cancel and failure sentences use their `install_*` keys.
   */
  retryInstalls?: boolean
  /**
   * True when that install REPLACES an app that is already installed (an
   * Update). The `install_*` sentences say nothing is installed yet, which is
   * false there, and the enable path's say trusting "turns it on" and that the
   * app is "switched off", which may be false too (the app may be on). So an
   * update uses its own `update_*` Cancel and failure sentences.
   */
  replacesInstalled?: boolean
  /**
   * True when the app's grant covers only its local-folder copy and confirming
   * runs the update that moves it to `trustRepository`. The retry itself carries
   * the consent proof and the server writes the grant, putting the local one
   * back if the update fails, so confirm writes no trust of its own here.
   */
  switchesLocalSource?: boolean
  /**
   * `community` when the registry that LISTED this app is a community one
   * (`registryTierFor`): a negative claim, the listing was not vetted, which is
   * the fact the user needs at the moment they say yes. No other tier is
   * carried: a `curated` listing review is not a code review, and an
   * endorsement beside `not_reviewed` would contradict that sentence. Display
   * only: it never selects the grant, the retry or any consent step.
   */
  registryReview?: 'community'
  /**
   * That registry's credential posture (`trust`). The not-vetted sentence names
   * whether apps clone with the user's Git credentials, and that fact is read
   * from here, never inferred from `registryReview`.
   */
  registryTrust?: string
}

/**
 * Which refused action the dialog's confirm re-runs. Each path owns its exit
 * (Cancel) sentence and its failure headlines, because what confirming does and
 * what Cancel leaves behind differ: enabling turns an installed app on; a first
 * install lands an app switched off; an update replaces an app that is already
 * there, possibly running.
 */
type TrustPath = 'enable' | 'install' | 'update'

/** The path a target's flags describe: an Update is an install over an installed app. */
function trustPath(app: Pick<TrustAppTarget, 'retryInstalls' | 'replacesInstalled'> | null): TrustPath {
  if (!app?.retryInstalls) return 'enable'
  return app.replacesInstalled ? 'update' : 'install'
}

/** Mirror the backend's credential-free Git coordinate projection. */
export function credentialFreeRepository(raw?: string): string | undefined {
  if (!raw) return raw
  const schemeAt = raw.indexOf('://')
  if (schemeAt >= 0) {
    const scheme = raw.slice(0, schemeAt).toLowerCase()
    const authorityAt = schemeAt + 3
    const suffixCandidates = ['/', '?', '#']
      .map(delimiter => raw.indexOf(delimiter, authorityAt))
      .filter(index => index >= 0)
    const suffixAt = suffixCandidates.length ? Math.min(...suffixCandidates) : raw.length
    const authority = raw.slice(authorityAt, suffixAt)
    const pathAndSuffix = raw.slice(suffixAt)
    const secretSuffixAt = ['?', '#']
      .map(delimiter => pathAndSuffix.indexOf(delimiter))
      .filter(index => index >= 0)
    const publicPath = pathAndSuffix.slice(
      0,
      secretSuffixAt.length ? Math.min(...secretSuffixAt) : pathAndSuffix.length,
    )
    const userinfoAt = authority.lastIndexOf('@')
    if (userinfoAt < 0) return raw.slice(0, suffixAt) + publicPath

    const userinfo = authority.slice(0, userinfoAt)
    const hostport = authority.slice(userinfoAt + 1)
    if (scheme === 'ssh' || scheme === 'git+ssh') {
      const passwordAt = userinfo.indexOf(':')
      const username = passwordAt >= 0 ? userinfo.slice(0, passwordAt) : userinfo
      const safeAuthority = username ? `${username}@${hostport}` : hostport
      return raw.slice(0, authorityAt) + safeAuthority + publicPath
    }
    return raw.slice(0, authorityAt) + hostport + publicPath
  }
  // A standard SCP username is routing identity and must remain byte-exact.
  // For a remote-only proof, any colon before the first @ is the backend's
  // unsupported/ambiguous SCP shape, regardless of the suffix Git may parse.
  const firstColon = raw.indexOf(':')
  const firstAt = raw.indexOf('@')
  if (firstAt > 0 && firstColon >= 0 && firstColon < firstAt) return undefined
  return raw
}

/** Pull a machine-readable `code` out of an API rejection, if it carries one. */
function errorCode(e: unknown): string | null {
  if (!e || typeof e !== 'object') return null
  const direct = (e as { code?: unknown }).code
  if (typeof direct === 'string') return direct
  const body = (e as { body?: unknown }).body
  if (typeof body !== 'string' || !body.trim().startsWith('{')) return null
  try {
    const code = (JSON.parse(body) as { code?: unknown }).code
    return typeof code === 'string' ? code : null
  } catch {
    return null
  }
}

/**
 * True when a failure is the missing-trust gate rather than a real error.
 *
 * Accepts a rejection OR a resolved payload: a refused registry install comes
 * back as `{ ok: false, code: "app_execution_denied" }` on the SSE `done` event,
 * while a refused enable (and the non-streaming install route) rejects with the
 * code inside the response body.
 */
export function isTrustDeniedError(e: unknown): boolean {
  return errorCode(e) === APP_EXECUTION_DENIED
}

/** True when an update was refused because the new version's app.json does not
 *  pass validation (`app_update_invalid`): only the app's maker can fix that. */
export function isInvalidUpdateError(e: unknown): boolean {
  return errorCode(e) === 'app_update_invalid'
}

/**
 * The repository an `app_trust_local_only` refusal names, or `''` for any other
 * failure. Read like `errorCode`: a direct property on a resolved stream result,
 * or the JSON body of a rejected `/update` call. A value that is not already
 * credential-free is dropped, the same validation `useTrustGate().open` applies.
 */
export function localOnlyTrustRepository(e: unknown): string {
  if (errorCode(e) !== APP_TRUST_LOCAL_ONLY || !e || typeof e !== 'object') return ''
  let repository: unknown = (e as { trustRepository?: unknown }).trustRepository
  const body = (e as { body?: unknown }).body
  if (repository === undefined && typeof body === 'string' && body.trim().startsWith('{')) {
    try {
      repository = (JSON.parse(body) as { trustRepository?: unknown }).trustRepository
    } catch {
      repository = undefined
    }
  }
  if (typeof repository !== 'string' || !repository) return ''
  return credentialFreeRepository(repository) === repository ? repository : ''
}

/** True when enable must continue from the detail disclosure surface. */
export function isSessionApprovalConsentRequiredError(e: unknown): boolean {
  return errorCode(e) === SESSION_APPROVAL_CONSENT_REQUIRED
}

/**
 * The server's own account of why the retried action failed, or `''`.
 *
 * A build refusal or a clone failure arrives on the failure the retry throws;
 * this lifts that string so the modal renders the reason beside its own copy
 * instead of leaving it readable only in `security_events.jsonl`.
 *
 * Deliberately the Error's OWN `message`, not a field re-parsed out of the
 * response body: `ApiError.message` is already the unwrapped `{"error": …}`
 * sentence AND the key the error journal recorded the request under, so
 * handing it to `ErrorNotice` as the message keeps the structured report
 * (endpoint, status, backend code) reachable for the ask-the-agent hand-off.
 *
 * A trust refusal returns `''`: `APP_EXECUTION_DENIED` is a machine code the
 * retry throws as a sentinel, not user-facing text, and the modal's own copy
 * already explains a grant that did not take effect.
 */
export function retryFailureDetail(e: unknown): string {
  if (isTrustDeniedError(e)) return ''
  const message = e instanceof Error ? e.message : typeof e === 'string' ? e : ''
  const trimmed = message.trim()
  if (!trimmed || trimmed === APP_EXECUTION_DENIED) return ''
  return trimmed
}

/**
 * The machine code the failure carried beside its reason, or `''`.
 *
 * Only a failure that also has a reason to show (`retryFailureDetail`) yields
 * one: the code selects HOW that reason is presented (a permanent condition
 * gets copy without a retry instruction), and a sentinel refusal with nothing
 * to show has nothing for a code to select.
 */
export function retryFailureCode(e: unknown): string {
  if (!retryFailureDetail(e)) return ''
  return errorCode(e) ?? ''
}

/**
 * Owns the consent-modal state and the grant-then-retry sequence, so the page
 * that owns the refused mutation drives one modal instead of each button
 * duplicating the flow.
 *
 * `retryEnable` is the DEFAULT action re-run once the grant lands (the page's own
 * enable path, including its cache invalidation). Two different gates now open
 * this same modal — enable, and the registry install, which checks the execution
 * gate before cloning — so `open()` takes an optional per-refusal retry: which
 * action to resume is a property of the refusal, not of the hook. The retry
 * travels WITH the target in one state object, so a confirm can never pair an
 * app with the wrong action.
 */
/** What the owner chose on the consent modal beside the trust itself. */
export interface TrustChoices {
  /** The Bot memory of the app's Crew API `bots:chat` grant (`BotMemoryChoice`). */
  botMemory?: AppBotMemory
}

/** The action a confirm resumes. It rejects on failure, and answers `false` when it
 * ended without completing (declined, or handed off to another consent). */
export type TrustRetry = (name: string) => Promise<void | boolean>

export function useTrustGate(retryEnable: TrustRetry) {
  // This hook mutates trust through `api.trustApp` / `api.untrustApp` directly
  // rather than a `useMutation`, so nothing invalidates the queries that render
  // the resulting state. Without this the Security panel's trusted-apps list and
  // the App Store's own rows keep serving a cached snapshot from before the
  // grant — a settings surface showing a stale answer about who may run code.
  // Invalidated (not hand-patched) because the authoritative post-grant shape is
  // whatever the server returns, including the `ineffective` split.
  const qc = useQueryClient()
  const refreshTrustViews = useCallback(() => {
    qc.invalidateQueries({ queryKey: ['trusted-apps'] })
    qc.invalidateQueries({ queryKey: ['apps'] })
  }, [qc])

  const [gate, setGate] = useState<{
    app: TrustAppTarget
    retry: TrustRetry
  } | null>(null)
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)
  // The server's reason for the failure, shown under the generic headline. Reset
  // wherever `failed` is, so a second attempt never displays the first one's
  // cause beside a newer outcome.
  const [detail, setDetail] = useState('')
  // The machine code beside that reason (`retryFailureCode`), which selects how
  // the reason is presented: a permanent condition gets copy without a retry
  // instruction. Reset in step with `detail`, for the same reason.
  const [detailCode, setDetailCode] = useState('')
  // Whether `trustApp` SUCCEEDED before a failure. The two failure cases need
  // different advice: a landed grant leaves state the user should know about and
  // may want to remove; a failed grant changed nothing, and sending them to
  // Settings to "check and remove it" would send them after nothing.
  const [granted, setGranted] = useState(false)
  // A Bot memory choice the approved action landed without: Try again saves it alone.
  const [memoryUnsaved, setMemoryUnsaved] = useState<AppBotMemory | null>(null)

  const open = useCallback((app: TrustAppTarget, retry?: TrustRetry) => {
    const credentialFree = credentialFreeRepository(app.trustRepository)
    // `trustRepository` is a server-owned opaque consent proof.  A client-side
    // rewrite would authorize a coordinate the user was not shown and the server
    // did not issue.  Use the sanitizer only as a defensive validator: if a
    // compromised/stale response is not already credential-free, fail closed
    // without rendering or submitting either the secret or a transformed proof.
    if (credentialFree !== app.trustRepository) {
      setGate(null)
      setPending(false)
      setFailed(false)
      setDetail('')
      setDetailCode('')
      setGranted(false)
      setMemoryUnsaved(null)
      return
    }
    setGate({
      app: { ...app, trustRepository: credentialFree },
      retry: retry ?? retryEnable,
    })
    setPending(false)
    setFailed(false)
    setDetail('')
    setDetailCode('')
    setGranted(false)
    setMemoryUnsaved(null)
  }, [retryEnable])

  const cancel = useCallback(() => {
    // Cancel grants nothing — it only drops the pending action.
    setGate(null)
    setPending(false)
    setFailed(false)
    setDetail('')
    setDetailCode('')
    setGranted(false)
    setMemoryUnsaved(null)
  }, [])

  const confirm = useCallback(async (choices?: TrustChoices) => {
    if (!gate || pending) return
    setPending(true)
    setFailed(false)
    setDetail('')
    setDetailCode('')
    // In the trust-saved state the button reads "Try again", so this click only
    // retries the action: it writes no trust. The grant from the earlier click
    // stands unless it was removed elsewhere (Settings in another window), and
    // re-writing it here would put back a trust the user just took away under a
    // label that does not say so (#21459).
    const grantStood = granted
    // Local, not the `granted` state: state updates are not readable in this same
    // closure, and the catch below has to know whether a grant stands.
    let grantLanded = grantStood
    try {
      // A local-source switch writes its grant inside the retried update and
      // undoes it there on failure, so there is no grant here to land, stand or
      // roll back: a failure leaves the not-saved state.
      if (!grantStood && !gate.app.switchesLocalSource) {
        await api.trustApp(gate.app.name, gate.app.trustRepository)
        grantLanded = true
        setGranted(true)
      }
      // An unsaved Bot memory choice from the last try: the action already landed,
      // so only the choice is saved again.
      const done = memoryUnsaved ? true : await gate.retry(gate.app.name)
      // The Bot memory the owner confirmed, written only once the approved action
      // completed (a retry that hands off or is declined answers `false`). Both
      // choices are written, so a re-approval as read only narrows a stored
      // read and write. A save that fails is said, and Try again saves it alone.
      const memory = choices?.botMemory ?? memoryUnsaved
      if (done !== false && memory) {
        try {
          await api.setAppBotMemory(gate.app.name, memory)
          setMemoryUnsaved(null)
        } catch {
          setMemoryUnsaved(memory)
          grantLanded = true
          setGranted(true)
          setFailed(true)
          refreshTrustViews()
          return
        }
      }
      refreshTrustViews()
      setGate(null)
    } catch (failure) {
      // A retry refused for missing trust means the earlier grant no longer
      // stands. Nothing is left to roll back, and the dialog returns to the
      // not-saved state, whose button names the trust it writes.
      if (grantStood && isTrustDeniedError(failure)) grantLanded = false
      // Keep the modal open and report inline: the grant may have landed while
      // the retried action failed for an unrelated reason, and closing here
      // would strand the user back on the raw-error path this modal replaces.
      //
      // But a landed grant over a name NO app occupies is an orphan, and grants
      // are keyed on the name alone: whatever is installed under it next would
      // run its own code with no consent prompt. That is the exact state the
      // uninstall path refuses to create (`trust_grant_not_removed`), so this
      // flow must not create it either — the grant is rolled back when the app
      // it was for is not there.
      //
      // OBSERVED, not inferred from which retry ran. The install retry leaves
      // nothing on disk when it fails, the enable retry leaves the app installed,
      // and only the first produces an orphan — but asking the server which is
      // true beats trusting a caller to pass the right flag. When the check
      // itself fails we KEEP the grant: revoking on a guess would switch off an
      // app that exists and works, and the copy below already points the user at
      // Settings to review it.
      let rolledBack = false
      if (grantLanded) {
        try {
          const installed = await api.getApp(gate.app.name)
          if (installed == null) {
            await api.untrustApp(gate.app.name)
            rolledBack = true
          }
        } catch (probe) {
          // `GET /api/apps/{name}` answers 404 for a name no app occupies, and
          // `j()` turns that into a rejection — so "not installed" arrives HERE,
          // not as a null. Only a 404 is proof of absence; a network error or a
          // 500 is not, and revoking on those would switch off an app that
          // exists and works. Status read structurally, matching
          // `isTrustDeniedError` above: page tests stub ApiError-SHAPED objects
          // rather than real instances.
          if (isNotFoundError(probe)) {
            try {
              await api.untrustApp(gate.app.name)
              rolledBack = true
            } catch {
              // The rollback itself failed; the grant stands and the copy below
              // sends the user to Settings to remove it by hand.
              rolledBack = false
            }
          }
        }
      }
      // Server-side trust state may differ from what the views show: the grant
      // landed, it landed and was rolled back, or a grant this dialog held as
      // standing was found removed elsewhere. So the views are refreshed even on
      // the failure path, which is exactly where a stale list is most confusing.
      if (grantLanded || grantStood) refreshTrustViews()
      // A rolled-back grant means nothing was left behind, which is what the
      // `failed_generic` copy says; `granted` is what selects between the two.
      setGranted(grantLanded && !rolledBack)
      setFailed(true)
      // The reason the grant or the retry failed, straight from the failure it
      // threw (the catch covers both, and a failed grant's message is worth
      // showing too), and the code that says how to present it. Without the
      // reason the user sees the generic copy alone while the cause lives only
      // in the security event log — a dead end, since Try again fails identically.
      setDetail(retryFailureDetail(failure))
      setDetailCode(retryFailureCode(failure))
    } finally {
      setPending(false)
    }
  }, [gate, pending, granted, memoryUnsaved, refreshTrustViews])

  return {
    target: gate?.app ?? null,
    pending,
    failed,
    detail,
    detailCode,
    granted,
    /** The approved action landed and only the Bot memory choice is left to save. */
    memoryUnsaved: memoryUnsaved !== null,
    open,
    cancel,
    confirm,
  }
}

// Repository text still reaches this dialog from a remote source, so its
// provenance link goes through the shared scheme allowlist.
export { safeHref }

/**
 * The `permissions.api` entries that reach past the app's own namespace: the Kiro
 * Crew endpoints the app calls. `/apps/<name>/...` (its own backend) and
 * `/api/apps/<name>/...` (its own routes) are left out, because the gateway's
 * app-token check admits them without any declaration (`_app_owns_path`), so
 * listing them would name nothing the user is asked to allow. Blank and
 * non-string entries grant nothing and are dropped; a repeat is shown once.
 */
export function hostApiPaths(name: string, api: unknown): string[] {
  if (!Array.isArray(api)) return []
  const own = [`/apps/${name}`, `/api/apps/${name}`]
  const owned = (entry: string) => own.some(base => entry === base || entry.startsWith(base + '/'))
  const entries = api
    .filter((entry): entry is string => typeof entry === 'string')
    .map(entry => entry.trim())
    .filter(entry => entry && !owned(entry))
  return [...new Set(entries)]
}

/**
 * The `pods`, `api`, `hosts`, `crewApi` and `ownerActions` entries this dialog lists for
 * *permissions* and the disclosed *ownerActions* rows, as an install it precedes sends
 * them back (`grantsConsent`). The gateway counts a built-in's owner-held entry approved
 * only where the row's dialog lists it and this names it, and on a fresh install
 * approves `permissions.hosts`, `permissions.crewApi` and each owner action only where
 * this names it.
 */
export function listedGrantsConsent(name: string, permissions: { pods?: unknown; api?: unknown; hosts?: unknown; crewApi?: unknown; members?: unknown } | undefined, ownerActions?: unknown): Record<string, string[]> {
  const crewApi = Array.isArray(permissions?.crewApi) ? permissions.crewApi.filter((s): s is string => typeof s === 'string') : []
  return {
    pods: permissions?.pods === true ? [...PODS_GRANT_ENTRIES] : [],
    api: hostApiPaths(name, permissions?.api),
    hosts: permissions?.hosts === true ? ['ownLaunches'] : [],
    crewApi: crewApiInstallEntries(crewApi, permissions?.members === true),
    ownerActions: declaredOwnerActions(ownerActions).map(action => action.entry),
  }
}

/**
 * Whether a listed host path names the chat endpoints (`/api/chat` or a path below
 * it, plain or `=` exact), so the box can say in plain words what that reach is.
 */
export function callsChat(paths: string[]): boolean {
  return paths.some(entry => {
    const path = entry.startsWith('=') ? entry.slice(1) : entry
    return path === '/api/chat' || path.startsWith('/api/chat/')
  })
}

/**
 * Whether a listed host path names the attached-host endpoints (`/api/hosts/attached`
 * or a path below it, plain or `=` exact), so the box can say in plain words that
 * the app may attach a machine the owner already has and run pods there.
 */
export function callsHostsAttach(paths: string[]): boolean {
  // A POST to `/api/hosts/attached` attaches a machine; the paths below it act on one
  // already attached.
  return paths.some(entry => admitsApiPath(entry, '/api/hosts/attached'))
}

/** Whether host-API *entry* admits *path*, read as the gateway reads it
 *  (`token_auth_app_scope._api_pattern_matches`): `=` exact; a `*` part before the last
 *  one is one segment; a trailing `/*` or `*` is a prefix; else the path or one below it. */
function admitsApiPath(entry: string, path: string): boolean {
  let pattern = entry.trim()
  if (!pattern) return false
  if (pattern.startsWith('=')) return pattern.length > 1 && path === pattern.slice(1)
  const parts = pattern.split('/')
  const segments = path.split('/')
  for (let i = 0; i < parts.length - 1; i++) {
    if (parts[i] !== '*') continue
    if (i >= segments.length || !segments[i]) return false
    parts[i] = segments[i]
  }
  pattern = parts.join('/')
  if (pattern.endsWith('/*')) {
    const base = pattern.slice(0, -2)
    return path === base || path.startsWith(`${base}/`)
  }
  if (pattern.endsWith('*')) return path.startsWith(pattern.slice(0, -1))
  return path === pattern || path.startsWith(`${pattern}/`)
}

/** The channel agent approve route, its two ids left open: `/api/channels/<id>/agents/<aid>/approve`. */
const CHANNEL_APPROVE_ROUTE = ['', 'api', 'channels', null, 'agents', null, 'approve'] as const

/** Whether the gateway's `strip()` takes *ch* off an entry's end. JS `trim()` differs:
 *  it keeps U+001C to U+001F and U+0085, and only it removes U+FEFF. */
const gatewayStrips = (ch: string) =>
  ch !== '\uFEFF' && (ch.trim() === '' || (ch >= '\u001c' && ch <= '\u001f') || ch === '\u0085')

/** The form of the ids the gateway issues for a channel and for an agent (`uuid4().hex[:8]`). */
const ISSUED_ID = /^[0-9a-f]{8}$/

/**
 * Whether a declared `permissions.api` entry admits the channel agent approve route for
 * a channel and an agent the gateway can have, so the grant's box can say what the app
 * may do in Channels. One path is tried per entry: the route with, in each id's place,
 * the entry's own part when it is an issued id, the stem of a `*` that ends the entry
 * filled up to one, else a placeholder of that form. An entry that admits the route only
 * for another id, such as `/api/channels/presets`, reaches no channel and is not counted.
 */
export function callsChannelApprove(paths: unknown): boolean {
  // The app's page passes the manifest's list as it reads it: only a string entry of a list counts.
  return Array.isArray(paths) && paths.some(entry => {
    if (typeof entry !== 'string') return false
    let start = 0
    let end = entry.length
    while (start < end && gatewayStrips(entry[start])) start++
    while (end > start && gatewayStrips(entry[end - 1])) end--
    const pattern = entry.slice(start, end)
    // `admitsApiPath` trims as JS does. The gateway keeps an end only JS trims, and no
    // path with issued ids holds one.
    if (pattern !== pattern.trim()) return false
    const exact = pattern.startsWith('=')
    const parts = (exact ? pattern.slice(1) : pattern).split('/')
    const path = CHANNEL_APPROVE_ROUTE.map((fixed, i) => {
      if (fixed !== null) return fixed
      let part = parts[i] ?? ''
      if (!exact && i === parts.length - 1 && part.endsWith('*')) part = part.slice(0, -1).padEnd(8, '0')
      return ISSUED_ID.test(part) ? part : '00000000'
    }).join('/')
    return admitsApiPath(pattern, path)
  })
}

/**
 * Whether a listed host path has a `*` part before its last one, which the gateway
 * reads as exactly one segment of the path there (never inside an `=` exact entry),
 * so the box can say in plain words what that `*` stands for.
 */
export function hasOneSegmentWildcard(paths: string[]): boolean {
  return paths.some(entry => !entry.startsWith('=') && entry.split('/').slice(0, -1).includes('*'))
}

/**
 * The three capabilities a trust grant confers, each paired with its icon.
 *
 * The label is a RESOLVED STRING, not a key: `check-i18n-keys.mjs` can only
 * verify a key it sees as a literal at the `i18nT()` call site, so mapping over
 * a list of key strings and calling `i18nT(key)` in the row makes the reference
 * invisible to the gate (it reports the file as a dynamic-key site) and a typo
 * would reach users as a raw key. A function, not a module constant, because the
 * strings must re-resolve on a language switch rather than freeze at import.
 */
function capabilities(): { label: string; Icon: typeof Code2 }[] {
  return [
    { label: i18nT('components.appstore.trustAppModal.capability_python'), Icon: Code2 },
    { label: i18nT('components.appstore.trustAppModal.capability_backend'), Icon: Server },
    { label: i18nT('components.appstore.trustAppModal.capability_shell'), Icon: Terminal },
  ]
}

/**
 * The dialog's terminal states. Each owns its headline, its help line and its
 * EXIT sentence together, in one row of `terminalCopy`, so no state can inherit
 * another state's exit line through a missing guard -- the defect this table
 * replaced: the granted failure rendered the consent state's "Cancel changes
 * nothing … switched off" beside a notice saying the app is now trusted, because
 * the one guard on that sentence knew only the permanent refusal.
 *
 * - `consent`: the question itself (also while the grant and retry are running).
 * - `failed_generic`: the retry failed and nothing stayed -- the grant never
 *   landed, or landed over a name no app occupies and was rolled back.
 * - `granted`: the grant landed and stands (the app is there), only the retry
 *   failed -- the state the user may want to undo.
 * - `permanent`: the desktop build-step refusal, only while the grant did NOT
 *   stay: a grant left behind is the more urgent fact and `granted` names it, so
 *   that case keeps the generic rendering.
 */
type TerminalState = 'consent' | 'failed_generic' | 'granted' | 'permanent'

function terminalState({ failed, granted, detail, detailCode }: {
  failed: boolean
  granted: boolean
  detail: string
  detailCode: string
}): TerminalState {
  if (!failed) return 'consent'
  if (granted) return 'granted'
  if (detail && detailCode === DESKTOP_BUILD_STEP_UNSUPPORTED) return 'permanent'
  return 'failed_generic'
}

/**
 * One row per terminal state: headline (the notice's message, or its title on the
 * permanent refusal), help (the permanent refusal's plain sentence) and the exit
 * sentence. Every key is a LITERAL at its `i18nT()` call: `check-i18n-keys.mjs`
 * verifies only a key it can read at the call site, so the table resolves
 * strings rather than carrying key names.
 *
 * The exit sentence describes the footer control this state offers and the state
 * it leaves behind, so only the states where that is not obvious have one: on
 * `consent` and `failed_generic` Cancel changes nothing (the failure headline
 * already says trust was not saved), so there is no sentence; on `granted`
 * Cancel keeps the grant, so the sentence names both facts the reader leaves with
 * -- trusted, and switched off -- and promises nothing about the retry; on
 * `permanent` the footer is Close alone and no trust decision is left to make, so
 * the sentence says that instead of describing a Cancel button the reader
 * cannot find.
 */
function terminalCopy(state: TerminalState, app: string, path: TrustPath): {
  headline: string | null
  help: string | null
  exit: string | null
} {
  // Each path has its own headline and exit sentences. The enable path's say
  // trusting "turns it on" and that the app "stays in place, switched off":
  // before a first install nothing is in place, and on an update the app may be
  // on. `permanent` is already install-only copy, so it needs no second row.
  switch (state) {
    case 'granted':
      switch (path) {
        case 'install':
          return {
            headline: i18nT('components.appstore.trustAppModal.install_failed', { app }),
            help: null,
            exit: i18nT('components.appstore.trustAppModal.install_on_cancel_granted', { app }),
          }
        case 'update':
          return {
            headline: i18nT('components.appstore.trustAppModal.update_failed', { app }),
            help: null,
            exit: i18nT('components.appstore.trustAppModal.update_on_cancel_granted', { app }),
          }
        case 'enable':
          return {
            headline: i18nT('components.appstore.trustAppModal.failed', { app }),
            help: null,
            exit: i18nT('components.appstore.trustAppModal.on_cancel_granted', { app }),
          }
      }
    case 'permanent':
      return {
        headline: i18nT('components.appstore.trustAppModal.failed_desktop_unsupported', { app }),
        help: i18nT('components.appstore.trustAppModal.failed_desktop_unsupported_help'),
        exit: i18nT('components.appstore.trustAppModal.on_close_desktop_unsupported', { app }),
      }
    case 'failed_generic':
      switch (path) {
        case 'install':
          return {
            headline: i18nT('components.appstore.trustAppModal.install_failed_generic', { app }),
            help: null,
            exit: null,
          }
        case 'update':
          return {
            headline: i18nT('components.appstore.trustAppModal.update_failed_generic', { app }),
            help: null,
            exit: null,
          }
        case 'enable':
          return {
            headline: i18nT('components.appstore.trustAppModal.failed_generic', { app }),
            help: null,
            exit: null,
          }
      }
    case 'consent':
      return { headline: null, help: null, exit: null }
  }
}

export default function TrustAppModal({
  app, pending, failed, detail = '', detailCode = '', granted, memoryUnsaved = false, onCancel, onConfirm,
}: {
  /** The app awaiting consent; `null` keeps the modal closed. */
  app: TrustAppTarget | null
  pending: boolean
  failed: boolean
  /**
   * The server's reason for the failure, from `useTrustGate().detail`. Empty
   * when the failure carried none (or carried only a machine code), which keeps
   * the generic copy as the whole message rather than showing an empty detail.
   */
  detail?: string
  /**
   * The machine code beside that reason, from `useTrustGate().detailCode`. Only
   * `DESKTOP_BUILD_STEP_UNSUPPORTED` changes the rendering: it names a permanent
   * condition, so the notice drops the retry instruction and explains the reason
   * in plain words above the server's own sentence.
   */
  detailCode?: string
  /** True when the grant was written and only the retried action failed. */
  granted: boolean
  /** The approved action went through and only the Bot memory choice failed to save
   * (`useTrustGate().memoryUnsaved`): the notice says that, and Try again saves it alone. */
  memoryUnsaved?: boolean
  onCancel: () => void
  onConfirm: (choices?: TrustChoices) => void
}) {
  const name = app ? (app.displayName || app.name) : ''
  // Only the verbs the gateway knows; anything else in a manifest grants nothing.
  const hostApi = app ? hostApiPaths(app.name, app.api) : []
  // The Channels lines read the declared entries as written, as the app's page and the enable dialog do.
  const declaredApi = (Array.isArray(app?.api) ? app.api : []).filter((entry): entry is string => typeof entry === 'string')
  const reachVerbs = (Array.isArray(app?.reachableByUserSessions) ? app.reachableByUserSessions : [])
    .filter(verb => verb === 'read' || verb === 'send')
  const desktopCaps = knownDesktopCapabilities(app?.desktopCapabilities)
  const browserVerbs = knownBrowserVerbs(app?.browser)
  const kiroOperations = Array.isArray(app?.kiroOperations) ? app.kiroOperations.filter(op => typeof op === 'string') : []
  const connectionCalls = Array.isArray(app?.connectionCalls) ? app.connectionCalls.filter(e => typeof e === 'string') : []
  const harnessRequirements = knownHarnessRequirements(app?.harnessRequirements)
  const githubCli = Array.isArray(app?.githubCli) ? app.githubCli.filter(cmd => typeof cmd === 'string') : []
  const crewApi = crewApiInstallEntries(Array.isArray(app?.crewApi) ? app.crewApi.filter(scope => typeof scope === 'string') : [], app?.members === true)
  // Read unless the owner picks read and write here. An app already installed starts at
  // the choice it holds, so confirming "Read only" over it narrows it; a fresh install
  // (no record yet) starts at read.
  const choosesBotMemory = asksBotMemory(crewApi)
  const [botMemory, setBotMemory] = useState<AppBotMemory>('read')
  // Until the read answers, the choice and the confirm wait: a late answer must not
  // replace the owner's pick, and an unread setting is not shown as read.
  const [memoryRead, setMemoryRead] = useState<'loading' | 'known' | 'unreadable'>('known')
  const [memoryReadError, setMemoryReadError] = useState('')
  const appName = app?.name
  useEffect(() => {
    setBotMemory('read')
    setMemoryReadError('')
    if (!appName || !choosesBotMemory) { setMemoryRead('known'); return }
    setMemoryRead('loading')
    let live = true
    api.getAppBotMemory(appName).then(r => {
      if (!live) return
      setBotMemory(r.memory)
      setMemoryRead('known')
    }).catch((e: unknown) => {
      if (!live) return
      // Not installed yet: a fresh install, which starts at read.
      if (errorCode(e) === 'app_not_installed') { setMemoryRead('known'); return }
      setMemoryRead('unreadable')
      setMemoryReadError(e instanceof Error ? e.message : String(e))
    })
    return () => { live = false }
  }, [appName, choosesBotMemory])
  const memoryWaits = choosesBotMemory && memoryRead !== 'known'
  const awsCli = Array.isArray(app?.awsCli) ? app.awsCli.filter(op => typeof op === 'string') : []
  const workflows = Array.isArray(app?.workflows) ? app.workflows.filter(id => typeof id === 'string') : []
  const browserRecipes = recipeLines(app?.browserRecipes)
  const browserPreview = usePreviewFlag(PREVIEW_APP_BROWSER_SDK)
  // The badge's own rule (`sourceLabel`): a listing tag outranks the origin.
  const localInstall = !app?._registry && app?.origin === 'local'
  const state = terminalState({ failed, granted, detail, detailCode })
  const path = trustPath(app)
  const copy = terminalCopy(state, name, path)
  const permanentRefusal = state === 'permanent'
  // The not-saved state's next step, shared by every path. It names the retry
  // and the notice's Ask the agent hand-off only while both can be used: the
  // hand-off reads the same gateway-connection store and hides while the
  // gateway is unreachable, the retry is off then (below), and a sentence
  // pointing at a control the reader cannot use is a dead end. So the
  // headline above it names no control.
  const gatewayConnected = useSyncExternalStore(subscribeGatewayConnected, isGatewayConnected)
  const nextStep = state !== 'failed_generic'
    ? null
    : gatewayConnected
      ? i18nT('components.appstore.trustAppModal.failed_generic_next_ask')
      : i18nT('components.appstore.trustAppModal.failed_generic_next_offline')
  // That offline next step says the retry stays off until the gateway is back,
  // so the button is off for exactly that long: a retry while unreachable can
  // only fail the same way. Cancel stays on. Only the not-saved state: it is the
  // one whose copy names the wait.
  const trustHeld = useOwnerOnlyAction('security_policy.write', queryClient)
  const retryWaitsForGateway = state === 'failed_generic' && !gatewayConnected
  // When the refusal turns permanent the footer swaps Cancel + confirm for Close.
  // The user's focus was on the confirm button they just pressed; unmounting it
  // drops focus to the document, so a keyboard user's next Tab starts from
  // nowhere and Escape is the only way out they can find. Move focus to the one
  // control left as it mounts, so the dialog keeps a focus position.
  const closeRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (permanentRefusal) closeRef.current?.focus()
  }, [permanentRefusal])
  return (
    <Modal
      open={!!app}
      onClose={onCancel}
      // Cancel is off while the grant and its install run; Escape, the backdrop
      // and the X must be too, or the dialog a late failure renders in is gone.
      dismissDisabled={pending}
      maxWidth={560}
      guideTrustRoot
      title={i18nT('components.appstore.trustAppModal.title', { app: name })}
      footer={
        permanentRefusal ? (
          // Retrying cannot change what the bundled interpreter can install, and
          // the retry is a full clone/build that ends in the identical refusal and
          // then leans on the rollback probe to revoke the grant it just re-wrote.
          // So the one action left is to close; `app.close` is the shared label.
          <Btn primary onClick={onCancel} ref={closeRef}>
            {i18nT('app.close')}
          </Btn>
        ) : (
          <>
            <Btn onClick={onCancel} disabled={pending}>
              {i18nT('components.appstore.trustAppModal.cancel')}
            </Btn>
            <Btn primary onClick={() => onConfirm(choosesBotMemory ? { botMemory } : undefined)} disabled={pending || retryWaitsForGateway || trustHeld || memoryWaits}>
              {/* Each path names what confirming runs. A first install only
                  installs (the app lands switched off), so its labels name the
                  trust alone, never "and enable"; an Update names the update.
                  After a failure the retry label follows the state: with trust
                  already saved it just tries again, so it does not say "Trust". */}
              {pending
                ? <><Loader2 size={14} className="animate-spin" /> {path === 'update'
                    ? i18nT('components.appstore.trustAppModal.working_update')
                    : path === 'install'
                      ? i18nT('components.appstore.trustAppModal.working_install')
                      : i18nT('components.appstore.trustAppModal.working')}</>
                : failed
                  ? state === 'granted'
                    // No new trust is asked here, so no trust (shield) icon either.
                    ? <><RotateCcw size={14} /> {i18nT('components.appstore.trustAppModal.confirm_retry_granted')}</>
                    : <><ShieldAlert size={14} /> {i18nT('components.appstore.trustAppModal.confirm_after_failure')}</>
                  : <><ShieldAlert size={14} /> {app?.switchesLocalSource
                      ? i18nT('components.appstore.trustAppModal.confirm_switch_local_source')
                      : path === 'update'
                      ? i18nT('components.appstore.trustAppModal.confirm_update')
                      : path === 'install'
                        ? i18nT('components.appstore.trustAppModal.confirm_install')
                        : i18nT('components.appstore.trustAppModal.confirm')}</>}
            </Btn>
          </>
        )
      }
    >
      {app && (
        <div className="flex flex-col gap-3.5 text-[13px]">
          {trustHeld && <StatusNotice tone="info" message={i18nT('sharedCrew.owner_only')} />}
          {/* The switch changes where the app comes from: the local-folder copy
              is replaced by the repository's, and its trust follows the
              repository. Above the list so a phone shows it without scrolling. */}
          {path === 'update' && app.switchesLocalSource && !permanentRefusal && (
            <p className="text-text leading-relaxed">
              {i18nT('components.appstore.trustAppModal.local_source_switch', { app: name })}
            </p>
          )}
          {app.adds && <AddedPermissions app={app.name} added={app.adds.added} />}
          <p className="text-text leading-relaxed">
            {i18nT('components.appstore.trustAppModal.can_heading')}
          </p>
          {/* Explicit color-mix rather than a `bg-card/88` opacity modifier:
              theme colors are raw `var(--x)`, so the translucency depends on
              the config's opacity shim rather than on Tailwind's own alpha
              path. Verified to emit
              `background-color: color-mix(in srgb,var(--card) 88%,transparent)`. */}
          <ul className="flex flex-col gap-2.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3">
            {capabilities().map(({ label, Icon }) => (
              <li key={label} className="flex items-start gap-2.5 text-text leading-relaxed">
                <Icon size={14} className="mt-[3px] shrink-0 text-warn" />
                <span>{label}</span>
              </li>
            ))}
          </ul>
          {/* The ceiling: the grant is all three or nothing, which the list alone does not say. */}
          <p className="text-muted leading-relaxed" data-testid="trust-app-ceiling">
            {i18nT('components.appstore.trustAppModal.capability_note')}
          </p>
          {/* The sessionApproval grant is NOT part of that ceiling: it is a separate,
              manifest-declared request enforced for app-token calls, so it lives in
              its own box under its own heading. Folding it into the list above made
              "all three" miscount the rows the user was consenting to. */}
          {app.sessionApproval && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-warn/30 bg-warn-subtle px-3.5 py-3">
              <div className="flex items-center gap-2 font-semibold text-warn">
                <ShieldAlert size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.session_approval_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.session_approval_desc')}
              </p>
              {app.memberThreads && (
                <p className="text-text leading-relaxed">
                  {i18nT('components.appstore.trustAppModal.session_approval_member_threads')}
                </p>
              )}
              {callsChannelApprove(declaredApi) && (
                <>
                  <p className="text-text leading-relaxed">{i18nT('components.appstore.trustAppModal.session_approval_channels')}</p>
                  <p className="text-text leading-relaxed">{i18nT('components.appstore.trustAppModal.session_approval_channels_lasting')}</p>
                </>
              )}
              <SessionApprovalModes label={i18nT('components.appstore.trustAppModal.session_approval_modes')} />
            </div>
          )}
          {/* Its own box for the same reason: a manifest-declared request, not part of
              the ceiling above, and the one that lets work run with nobody approving. */}
          {app.workerAutoApprove && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-warn/30 bg-warn-subtle px-3.5 py-3">
              <div className="flex items-center gap-2 font-semibold text-warn">
                <ShieldAlert size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.worker_auto_approve_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.worker_auto_approve_desc')}
              </p>
            </div>
          )}
          {/* A manifest-declared request too: the app opens and drives chats of its
              own, which a person sees in the sidebar under it. */}
          {app.chatSlots && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-chat-slots">
              <div className="flex items-center gap-2 font-semibold text-text">
                <MessagesSquare size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.chat_slots_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.chat_slots_desc')}
              </p>
            </div>
          )}
          {/* A manifest-declared request: the app keeps programs of its own running in
              the sandbox, which outlive one request but never the app itself. */}
          {app.sandboxedChildren && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-sandboxed-children">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Cpu size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.sandboxed_children_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.sandboxed_children_desc')}
              </p>
            </div>
          )}
          {/* A manifest-declared request: the AWS CLI with the person's own profiles,
              for a fixed set of operations, and a paid call only after they confirm
              that service for the account. */}
          {awsCli.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-aws-cli">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Cloud size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.aws_cli_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.aws_cli_desc')}
              </p>
              <div className="flex flex-wrap gap-1">
                {awsCli.map(op => (
                  <code key={op} className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">aws {op}</code>
                ))}
              </div>
            </div>
          )}
          <TrustAppHostDataBox declared={app.hostData} />
          {app.hiddenSessions && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-hidden-sessions">
              <div className="flex items-center gap-2 font-semibold text-text">
                <EyeOff size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.hidden_sessions_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.hidden_sessions_desc')}
              </p>
            </div>
          )}
          {/* The person's own chats its page may open: which agents, which folder,
              under which key prefix and with which memory modes. */}
          {app.chatLaunch && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-chat-launch">
              <div className="flex items-center gap-2 font-semibold text-text">
                <MessagesSquare size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.chat_launch_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {chatLaunchLine(app.chatLaunch, 'trust')}
              </p>
              <p className="text-muted leading-relaxed">
                {chatLaunchScopeLine(app.chatLaunch)}
              </p>
            </div>
          )}
          {/* The other direction from session approval: the owner's chats reaching the
              app's sessions, not the app reaching the owner's chats. */}
          {reachVerbs.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3">
              <div className="flex items-center gap-2 font-semibold text-text">
                <MessagesSquare size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.user_session_reach_heading')}</span>
              </div>
              {reachVerbs.includes('read') && (
                <p className="text-text leading-relaxed">{i18nT('components.appstore.trustAppModal.user_session_reach_read')}</p>
              )}
              {reachVerbs.includes('send') && (
                <p className="text-text leading-relaxed">{i18nT('components.appstore.trustAppModal.user_session_reach_send')}</p>
              )}
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.user_session_reach_note')}</p>
            </div>
          )}
          {/* Shown with the grants because the windows run the app's own code on the
              desktop, over every other program, while the app is on. */}
          <TrustAppDesktopBox request={app.desktop} />
          {desktopCaps.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-desktop-capabilities">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Monitor size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.desktop_capabilities_heading')}</span>
              </div>
              {desktopCaps.map(cap => (
                <p key={cap} className="text-text leading-relaxed">{desktopCapabilityLine(cap)}</p>
              ))}
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.desktop_capabilities_note')}</p>
            </div>
          )}
          {/* `permissions.browser` (rfc-app-sdk-browser.md): listed so the owner knows what the app
              will ask for. Installing approves none of it; the app's page does. */}
          {browserVerbs.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-browser-verbs">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Globe size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.browser_heading')}</span>
              </div>
              {browserVerbs.map(verb => (
                <p key={verb} className="text-text leading-relaxed">{browserVerbLine(verb)}</p>
              ))}
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.browser_note')}</p>
              {!browserPreview && (
                <p className="text-muted leading-relaxed" data-testid="trust-browser-preview-off">{i18nT('components.appstore.trustAppModal.browser_preview_off')}</p>
              )}
            </div>
          )}
          {/* `permissions.kiroOperations`: listed so the owner knows what the app will ask for. Installing approves none of it; the app's page does. */}
          {kiroOperations.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-kiro-operations">
              <div className="flex items-center gap-2 font-semibold text-text">
                <KeyRound size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.kiro_operations_heading')}</span>
              </div>
              <div className="flex flex-wrap gap-1">
                {kiroOperations.map(op => (
                  <code key={op} className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{op}</code>
                ))}
              </div>
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.kiro_operations_note')}</p>
            </div>
          )}
          {/* `permissions.connectionCalls`: listed so the owner knows which Connection tools the app will ask for. Installing approves none of them; the app's page does. */}
          {connectionCalls.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-connection-calls">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Plug size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.connection_calls_heading')}</span>
              </div>
              <div className="flex flex-wrap gap-1">
                {connectionCalls.map(e => (
                  <code key={e} className="max-w-full break-words bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{connectionCallLabel(e)}</code>
                ))}
              </div>
              <p className="text-text leading-relaxed">{i18nT('components.appstore.trustAppModal.connection_calls_note_standing')}</p>
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.connection_calls_note')}</p>
            </div>
          )}
          {/* `permissions.harnessRequirements`: the install screen line (RFC app-run tool enforcement, section 3). Installing approves none of it; the app's page does. */}
          {harnessRequirements.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-harness-requirements">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Wrench size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.harness_requirements_heading')}</span>
              </div>
              <div className="flex flex-wrap gap-1">
                {harnessRequirements.map(req => (
                  <code key={req} className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{req}</code>
                ))}
              </div>
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.harness_requirements_note')}</p>
            </div>
          )}
          {/* `permissions.githubCli`: every gh command the gateway will run for the app, as written. The app gets only the redacted output. */}
          {githubCli.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-github-cli">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Terminal size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.github_cli_heading')}</span>
              </div>
              <div className="flex flex-wrap gap-1">
                {githubCli.map(cmd => (
                  <code key={cmd} className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{cmd}</code>
                ))}
              </div>
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.github_cli_note')}</p>
            </div>
          )}
          {/* `permissions.crewApi`: every Crew API scope its installed grant gets, in plain words. */}
          {crewApi.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-crew-api">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Terminal size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.crew_api_heading')}</span>
              </div>
              <CrewApiScopeList scopes={crewApi} testId="trust-crew-api-scopes" memoryWrites={choosesBotMemory && botMemory === 'read_write'} />
              {choosesBotMemory && (
                <BotMemoryChoice name="trust-bot-memory" value={memoryRead === 'known' ? botMemory : null} onChange={setBotMemory} disabled={pending || memoryWaits} testId="trust-bot-memory" />
              )}
              {choosesBotMemory && memoryRead === 'unreadable' && (
                <ErrorNotice message={memoryReadError} variant="inline" askAgent />
              )}
              <p className="text-muted leading-relaxed">{i18nT(reachesTickedBots(crewApi) ? 'components.appstore.trustAppModal.crew_api_note' : 'components.appstore.trustAppModal.crew_api_note_own')}</p>
            </div>
          )}
          {/* `permissions.workflows`: every workflow the app ships and runs as itself, by id. */}
          {workflows.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-workflows">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Workflow size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.workflows_heading')}</span>
              </div>
              <div className="flex flex-wrap gap-1">
                {workflows.map(id => (
                  <code key={id} className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{id}</code>
                ))}
              </div>
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.workflows_note')}</p>
            </div>
          )}
          {/* `permissions.browserRecipes`: every click in words, as it will run. Installing approves none of it; the app's page does. */}
          {browserRecipes.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-browser-recipes">
              <div className="flex items-center gap-2 font-semibold text-text">
                <MousePointerClick size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.browser_recipes_heading')}</span>
              </div>
              <BrowserRecipeList items={browserRecipes.map(line => ({ key: line.name, line }))} />
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.browser_recipes_note')}</p>
              {!browserPreview && (
                <p className="text-muted leading-relaxed" data-testid="trust-browser-recipes-preview-off">{i18nT('components.appstore.trustAppModal.browser_preview_off')}</p>
              )}
            </div>
          )}
          {/* The manifest `agentTools`: installing approves these, and agents then call them
              unasked. An update that adds or changes one waits on the app's page. */}
          {(app.agentTools?.length ?? 0) > 0 && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-agent-tools">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Wrench size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.agent_tools_heading')}</span>
              </div>
              <ul className="flex flex-col gap-1">
                {app.agentTools?.map(tool => (
                  <li key={tool.name} className="text-text leading-relaxed">
                    <code className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text break-all">{tool.name}</code>
                    {tool.description && <span className="text-muted"> {tool.description}</span>}
                  </li>
                ))}
              </ul>
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.agent_tools_note')}</p>
            </div>
          )}
          {/* The manifest `ownerActions`: what its tools may ask you to do, and who may answer. */}
          <OwnerActionList actions={app.ownerActions ?? []} testId="trust-owner-actions" />
          {/* The Kiro Crew endpoints the manifest declares beyond the app's own
              namespace, listed as declared: the reach a page or backend of this
              app has into the host's API. */}
          {hostApi.length > 0 && (
            <div
              data-testid="trust-app-host-api"
              className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3"
            >
              <div className="flex items-center gap-2 font-semibold text-text">
                <Plug size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.host_api_heading')}</span>
              </div>
              {callsChat(hostApi) && (
                <p className="text-text leading-relaxed">{i18nT('components.appstore.trustAppModal.host_api_chat')}</p>
              )}
              {callsHostsAttach(hostApi) && (
                <p className="text-text leading-relaxed">{i18nT('components.appstore.trustAppModal.host_api_hosts_attach')}</p>
              )}
              <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.host_api_paths')}</p>
              <ul className="flex flex-wrap gap-1">
                {hostApi.map(path => (
                  <li key={path}>
                    <code className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text break-all">{path}</code>
                  </li>
                ))}
              </ul>
              {hasOneSegmentWildcard(hostApi) && (
                <p className="text-muted leading-relaxed">{i18nT('components.appstore.trustAppModal.host_api_one_segment')}</p>
              )}
            </div>
          )}
          {app.webhookSource && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Webhook size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.webhook_source_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.webhook_source_desc', { source: app.name })}
              </p>
            </div>
          )}
          {/* Declared too: the names of the person's MCP servers and tools, and a probe of
              one they turned on. Never a server's command or settings. */}
          {app.mcpInventory && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-mcp-inventory">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Plug size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.mcp_inventory_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.mcp_inventory_desc')}
              </p>
            </div>
          )}
          {/* Declared too: Bots the app adds to the crew, runs and removes, only its own. */}
          {app.members && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-members">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Bot size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.members_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.members_desc')}
              </p>
            </div>
          )}
          {/* Declared too: its own agents' tasks approved within their limits, never asked. */}
          {app.unattended && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-unattended">
              <div className="flex items-center gap-2 font-semibold text-text">
                <ShieldAlert size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.unattended_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.unattended_desc')}
              </p>
            </div>
          )}
          {/* Declared too: its own messages in the Slack channels the owner set up. */}
          {app.slack && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-slack">
              <div className="flex items-center gap-2 font-semibold text-text">
                <MessagesSquare size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.slack_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.slack_desc')}
              </p>
            </div>
          )}
          {/* Declared too: a running pod's API, and its sign-in link for the owner; where pods are detached, their start, restart and delete. */}
          {app.pods && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-pods">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Server size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.pods_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.pods_desc')}
              </p>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.pods_lifecycle_desc')}
              </p>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.pods_lifecycle_files')}
              </p>
            </div>
          )}
          {/* Declared too: reads of a pull request and its checks under the owner's sign-in. */}
          {app.pullRequests && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-pull-requests">
              <div className="flex items-center gap-2 font-semibold text-text">
                <GitPullRequest size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.pull_requests_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.pull_requests_desc')}
              </p>
            </div>
          )}
          {/* Declared too: remote hosts it launches in the owner's AWS account, within the owner's limits. */}
          {app.hosts && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-hosts">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Cloud size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.hosts_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.hosts_desc', appHostCost())}
              </p>
            </div>
          )}
          {/* Declared too: webhook tokens it makes for its own Bots and chats. */}
          {app.webhookConnections && (
            <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3" data-testid="trust-webhook-connections">
              <div className="flex items-center gap-2 font-semibold text-text">
                <Webhook size={14} className="shrink-0" />
                <span>{i18nT('components.appstore.trustAppModal.webhook_connections_heading')}</span>
              </div>
              <p className="text-text leading-relaxed">
                {i18nT('components.appstore.trustAppModal.webhook_connections_desc')}
              </p>
            </div>
          )}
          {/* One row: the link truncates (full URL in `title`) and never splits
              mid-word; the chip wraps to its own line only when the row is too
              narrow for the label, a useful part of the link and the chip. */}
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-muted">
            <div className="flex min-w-0 grow shrink basis-64 items-center gap-2">
            <GitBranch size={14} className="shrink-0" />
            <span className="shrink-0">
              {localInstall ? i18nT('appStoreSources.source') : i18nT('components.appstore.trustAppModal.source')}
            </span>
            {app.trustRepository && (
              /* Provenance is shown as a LINK only when the URL is one the user can
                 safely be handed: the clone target is remote content, and
                 rendering it into `href` unchecked makes `javascript:...` a
                 one-click script-execution vector in the dashboard's own origin —
                 on the very dialog whose job is to gate code execution. So the
                 scheme is allowlisted, and anything else degrades to plain text
                 (still visible, still copyable, just not clickable) rather than
                 being hidden, because a weird URL is exactly what the user should
                 see before granting trust. `noreferrer` also keeps the dashboard
                 URL, which carries a session, out of the referrer header. */
              safeHref(app.trustRepository)
                ? (
                  <a
                    href={safeHref(app.trustRepository) ?? undefined}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={app.trustRepository}
                    className="min-w-0 truncate font-mono text-[12px] text-accent underline hover:text-accent-hover"
                  >
                    {app.trustRepository}
                  </a>
                )
                : (
                  <span title={app.trustRepository} className="min-w-0 truncate font-mono text-[12px] text-text">{app.trustRepository}</span>
                )
            )}
            </div>
            <Badge variant="muted" className="shrink-0">{sourceLabel(app)}</Badge>
          </div>
          {/* The registry badge above reads as an endorsement. It is not one. */}
          <p className="text-muted leading-relaxed">
            {i18nT('components.appstore.trustAppModal.not_reviewed')}
          </p>
          {/* A community registry's listing was not vetted by the team. Below the
              not-an-endorsement line, so that line stays next to the badge it
              explains and the two review statements read in order. Said on the
              gate itself, because this is where the user decides; the
              credential clause is chosen by the registry's `trust`, never by
              its review tier (the same whole-sentence rule as `reviewTip` in
              RegistryManager), and both sentences name this one app, in plain
              words, because the user is judging it and not the registry.
              Display only: no consent step depends on it. */}
          {app.registryReview === 'community' && (
            <div
              data-testid="trust-app-registry-community"
              className="flex flex-col gap-1.5 rounded-lg border border-warn/30 bg-warn-subtle px-3.5 py-3"
            >
              {/* A plain bold label, not a pill: inside the box a rounded chip
                  read as a button or a filter tag (UX review), and nothing here
                  is clickable. */}
              <strong data-testid="trust-app-registry-community-label" className="font-semibold text-warn-text">
                {i18nT('components.appstore.registryTier.community')}
              </strong>
              <p className="text-text leading-relaxed">
                {app.registryTrust === 'owner'
                  ? i18nT('components.appstore.trustAppModal.registry_community_credentialed', { app: name })
                  : i18nT('components.appstore.trustAppModal.registry_community', { app: name })}
              </p>
            </div>
          )}
          {/* Consent needs an exit: what leaving does, and that this is reversible
              plus where. Without these the dialog is a one-way door. The exit
              sentence comes from the state's own row of `terminalCopy`, never
              from a guard on another state's sentence: it describes the control
              this state's footer actually offers (Cancel, or Close on the
              permanent refusal) and the state that control LEAVES, which differs
              per state -- see the table. */}
          {/* The Update path's own outcome line, so the dialog says this is an
              update and not a first install: the title reads the same on every
              path. It stays after a retryable failure, because
              the footer's retry label is shared by every path and this line is
              what says the retry still runs the update. A permanent refusal
              offers Close alone and nothing was changed, so the line goes. */}
          {path === 'update' && !permanentRefusal && (
            <p className="text-text leading-relaxed">
              {i18nT('components.appstore.trustAppModal.update_outcome', { app: name })}
            </p>
          )}
          {/* A first install lands switched off, and the confirm label does not say
              so. Only before an attempt: a failure headline then says what happened. */}
          {path === 'install' && !failed && (
            <p className="text-text leading-relaxed" data-testid="trust-app-install-outcome">
              {i18nT('components.appstore.trustAppModal.install_outcome')}
            </p>
          )}
          {copy.exit && <p className="text-muted leading-relaxed">{copy.exit}</p>}
          {/* The last line, the same on every path: Trust adds a per-app grant
              (`POST /api/security/trusted-apps/{name}`), removed in Settings →
              Security → Third-party apps. A failure that saved no trust has
              nothing to remove, and its notice says so, so the line goes. */}
          {!(failed && !granted) && (
            <p className="text-muted leading-relaxed">
              {i18nT('components.appstore.trustAppModal.revocable')}
            </p>
          )}
          {/* Two failure strings, because the two cases need different advice: if
              the grant landed and only the enable failed, the user has state to
              clean up; if nothing was written, telling them to go check Settings
              sends them after something that isn't there. askAgent on: a trust
              decision dialog holds no draft.

              When the failure carried a server reason, the copy is the notice's
              message and the raw string sits BENEATH it on its own line, as the
              notice's footer -- the same block the permanent refusal uses -- so the
              developer-vocabulary sentence does not run on inline after "check
              the logs". The raw string is still the error journal's key, so the
              report is looked up from it explicitly and handed to the notice
              (`report={findReport(detail)}`): a localized message in its place
              would otherwise cost the ask-the-agent hand-off the endpoint, status
              and backend code in every non-English locale. With no reason to
              show, the copy stays the message exactly as before.

              A PERMANENT refusal (the desktop code) is the one shape where the
              generic headline is wrong: "Choose Try again" cannot help, and the
              server's sentence is developer vocabulary. So the title says what
              is true in the words of the action the user pressed -- the app
              could not be INSTALLED: the build step this code names runs at
              install and nowhere else, so this dialog only ever shows it on the
              way from the detail page's Install button, and that page's own
              banner behind the dialog says "installed" too; one verb on the one
              path, so a reader is never left wondering whether installing and
              turning on are two steps -- and nothing was changed, the same
              assurance `failed_generic` gives for the `!granted` state in its
              own words (trust was not saved) -- the message
              is one plain sentence about what the app needs and where it can
              install, and the server's sentence stays beneath in the same notice
              (this dialog has no log panel to carry it). That sentence is still
              the journal key, so the report is looked up from it explicitly and
              handed to the notice -- the hand-off keeps the endpoint, the
              install log and this code. */}
          {permanentRefusal && copy.headline && (
            <ErrorNotice
              title={copy.headline}
              message={copy.help ?? ''}
              report={findReport(detail)}
              footer={<span className="font-mono text-[12px]">{detail}</span>}
              askAgent
            />
          )}
          {failed && memoryUnsaved && (
            <ErrorNotice message={i18nT('components.appstore.botMemoryChoice.not_saved')} askAgent />
          )}
          {failed && !memoryUnsaved && !permanentRefusal && copy.headline && (
            <ErrorNotice
              message={copy.headline}
              report={detail ? findReport(detail) : undefined}
              footer={nextStep || detail ? (
                <>
                  {nextStep && <div>{nextStep}</div>}
                  {detail && <div className="font-mono text-[12px]">{detail}</div>}
                </>
              ) : undefined}
              askAgent
            />
          )}
        </div>
      )}
    </Modal>
  )
}
